# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""What the homework check-in keeps, in tables of its own.

This store is opened only where the check-in is served: with ``BLOSSOM_CHECK_IN`` on, on
the household's database file, or with ``BLOSSOM_CHECK_IN_TRIAL`` on, on the database file
of the trial's sample week. It keeps the key reminders are signed with, the
one device she enrolled, the enrollment version, a number that every enrollment raises,
every suspension sets to a newly drawn base and no stop changes, each day's reminder
mark and check-in version, the
day's check-in record, each save's key with a digest of the answers its card held, the one
row a save wrote with the two statuses that stood after it and whether it keeps its homework on that
day's list, the last sends and their answers, and the time before which her sign-ins have
ended, which only a trial copy sets or reads, and the restore counter. Every table's name
starts ``check_in_``, and nothing here reads or writes any other table.

The restore counter is how a database put back from a backup is found. It rises by one in
the transaction of every enrollment, every removal of the device and every reminder kept
before its hand-over, and a suspension sets it. The same number is kept beside the database
in its mark file, the one ``blossom.stores.paths.check_in_mark_paths`` names, written
after the commit by a store that ``CheckInStore.open_checked`` opened; a store opened any
other way looks at no mark and writes none. No backup holds the mark, and a restore leaves
a signal at the mark's path, the word ``restored``, so a start with the check-in on, which
opens the store through ``open_checked``, finds a signal, no mark, a damaged mark or a
database behind its mark, and suspends once: the device is removed, the enrollment version is set
to a newly drawn base, the household's day is marked reminded, the counter is set, and the
day and an identifier of the suspension are kept as its receipt, the mark written before
the commit. A start that cannot do so safely is refused with ``UnsafeCheckInStart``.

The store makes each table that is not there when it opens. The one table it alters is a
days table made without the column that names the send a day's reminder mark belongs to:
the column is added, empty, so every mark already kept names no send and is kept.
The four a check-in is kept in, the days, the records, the
saves and the saved rows, are written through the record store's connection by
``blossom.stores.check_in_saves``, so a save's row lands in the transaction that writes
her homework reports. Through its own connection this store writes them in three ways
only: a day's reminder mark, the trial page's clearing of one day, and the sweep. None of
the four holds a title, a note or an answer's text: a saved row holds the ids of the
reports its save wrote and the two statuses that stood after it, by the words the record
keeps them under, and a save's digest is a hash. All are kept for seven days.

Times are handed in by the caller as aware datetimes and kept as ISO text in UTC; days are
the household's, handed in as dates. Which devices asked for the check-in's status, and the
switch that drops one response, are held in memory and are empty at every start.
"""

import contextlib
import hashlib
import re
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from enum import StrEnum
from pathlib import Path
from typing import Final

from blossom.clock import Clock, require_aware
from blossom.settings import DATABASE_PATH_VARIABLE
from blossom.stores.paths import (
    MARK_MAXIMUM,
    MARK_UNREADABLE,
    MARK_UNSAFE,
    MarkClass,
    MarkKind,
    check_in_mark_paths,
    classify_mark,
    not_plain,
    refuse_unsafe_path,
    said_mark,
    sync_folder,
    write_mark_durably,
)

KEPT_DAYS: Final = 7
"""How many days back a day's marks, its check-in record, its saves and their rows are kept:
a row for a day is removed once the household's day is more than this many days past it."""
SENDS_KEPT: Final = 20
"""How many sends of each kind are kept, the newest: reminders and test messages apart."""
REFRESHES_KEPT: Final = 8
"""How many status refreshes are remembered, the newest."""
TEST_EVERY: Final = timedelta(minutes=1)
"""The least time between two test messages."""
UNKNOWN: Final = "unknown"
"""A send's answer before the push service has given one, and when it never does."""
SAVED: Final = "saved"
"""The state of a save key whose save was written."""
STOPPED: Final = "stopped"
"""The state of a save key that was stopped before any save under it was written."""
LIST: Final = "list"
"""How a day's check-in is made: by the button under the list, whichever word it carries."""
ENDED_BEFORE: Final = "her_sign_ins_end_before"
"""The switch that holds the time before which her sign-ins have ended."""

TABLES: Final = (
    """
    CREATE TABLE IF NOT EXISTS check_in_keys (
        name TEXT PRIMARY KEY,
        key TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_device (
        slot INTEGER PRIMARY KEY CHECK (slot = 1),
        device_id TEXT NOT NULL,
        endpoint TEXT NOT NULL,
        p256dh TEXT NOT NULL,
        auth TEXT NOT NULL,
        enrolled_at TEXT NOT NULL,
        last_test_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_days (
        day TEXT PRIMARY KEY,
        reminded_at TEXT,
        version INTEGER NOT NULL DEFAULT 0,
        reminded_by INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_records (
        day TEXT PRIMARY KEY,
        checked_in_at TEXT NOT NULL,
        how TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_saves (
        save_key TEXT PRIMARY KEY,
        state TEXT NOT NULL,
        day TEXT NOT NULL,
        at TEXT NOT NULL,
        digest TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_saved_rows (
        save_key TEXT PRIMARY KEY,
        assignment_id TEXT NOT NULL,
        work_report_id TEXT,
        hand_in_event_id TEXT,
        undone_at TEXT,
        work_after TEXT,
        hand_in_after TEXT,
        kept INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_sends (
        send_id INTEGER PRIMARY KEY,
        sent_at TEXT NOT NULL,
        kind TEXT NOT NULL,
        via TEXT NOT NULL,
        answer TEXT NOT NULL,
        reason TEXT,
        expires_at TEXT NOT NULL,
        day TEXT,
        opens_at TEXT,
        closes_at TEXT,
        handed_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_switches (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_enrollment (
        slot INTEGER PRIMARY KEY CHECK (slot = 1),
        version INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_restore (
        slot INTEGER PRIMARY KEY CHECK (slot = 1),
        counter INTEGER NOT NULL,
        settled INTEGER,
        suspended_day TEXT,
        suspended_event TEXT
    )
    """,
)
"""The store's tables, each made at open when it is not there."""
OWNER_COLUMN: Final = "ALTER TABLE check_in_days ADD COLUMN reminded_by INTEGER"
"""What a days table made without the mark's owner gains at open: the column, last, empty in
every row, so each mark it holds names no send and no refusal clears it."""
ADDED_COLUMNS: Final = (
    ("check_in_days", "reminded_by", OWNER_COLUMN),
    ("check_in_sends", "day", "ALTER TABLE check_in_sends ADD COLUMN day TEXT"),
    ("check_in_sends", "opens_at", "ALTER TABLE check_in_sends ADD COLUMN opens_at TEXT"),
    ("check_in_sends", "closes_at", "ALTER TABLE check_in_sends ADD COLUMN closes_at TEXT"),
    ("check_in_sends", "handed_at", "ALTER TABLE check_in_sends ADD COLUMN handed_at TEXT"),
    ("check_in_restore", "settled", "ALTER TABLE check_in_restore ADD COLUMN settled INTEGER"),
    (
        "check_in_restore",
        "suspended_day",
        "ALTER TABLE check_in_restore ADD COLUMN suspended_day TEXT",
    ),
    (
        "check_in_restore",
        "suspended_event",
        "ALTER TABLE check_in_restore ADD COLUMN suspended_event TEXT",
    ),
)
"""Each column a table made without it gains: the table, the column, and the statement
that adds it, last and empty in every row. A send's ``day``, ``opens_at``, ``closes_at``
and ``handed_at`` are empty for a send kept without them; ``settled`` is empty for a
database no start with the check-in on has completed its check on; the two ``suspended``
columns, the receipt of the latest suspension, are empty where none is on record."""
LAST: Final = MARK_MAXIMUM
"""The largest restore counter there is."""
FULL: Final = LAST - 4_294_967_296
"""Where the restore counter's growth stops: no enrollment and no reminder is kept that
would raise it past this. Removals and suspensions use the numbers above it."""
TRUSTED: Final = LAST - 8_589_934_592
"""A mark's number is used as a number only below this. A mark at or above it beside a
lower database is treated as a damaged mark."""
VMAX: Final = 9_007_199_254_740_991
"""The largest enrollment version: the largest whole number a page's script holds
exactly."""
BASE_FROM: Final = 2**32
"""The least enrollment base a draw may give."""
BASE_BELOW: Final = 2**52
"""Every enrollment base a draw may give is below this."""
EVENT_FORM: Final = re.compile(r"[0-9a-f]{32}")
"""An event identifier: 32 lowercase hexadecimal digits."""
SETTLE: Final = (
    "INSERT INTO check_in_restore (slot, counter, settled, suspended_day, suspended_event) "
    "VALUES (1, ?, 1, ?, ?) ON CONFLICT (slot) DO UPDATE SET counter=excluded.counter, "
    "settled=1, suspended_day=excluded.suspended_day, suspended_event=excluded.suspended_event"
)
"""Set the restore counter, mark the database settled, and keep a suspension's receipt."""
INITIALIZE: Final = (
    "INSERT INTO check_in_restore (slot, counter, settled) VALUES (1, 0, 1) "
    "ON CONFLICT (slot) DO UPDATE SET counter=0, settled=1"
)
"""Set the restore counter to 0 and mark the database settled, with no receipt."""
SET_VERSION: Final = (
    "INSERT INTO check_in_enrollment (slot, version) VALUES (1, ?) "
    "ON CONFLICT (slot) DO UPDATE SET version=excluded.version"
)
"""Set the enrollment version to the number handed in, whatever was stored."""
SUSPENDED_START: Final = "suspended"
"""The kind of a start that committed a suspension."""
QUIET_START: Final = "nothing suspended"
"""The kind of a start that suspended nothing."""
START_REFUSED: Final = "start refused"
"""The kind of a refusal decided from what was read, before any write."""
NOT_COMPLETED: Final = "not completed"
"""The kind of a refusal after a required step failed and the rollback is established."""
OUTCOME_UNKNOWN: Final = "outcome unknown"
"""The kind of a refusal where it is not established whether the transition committed."""
COUNTER_UNREADABLE: Final = "counter-unreadable"
COUNTER_EXHAUSTED: Final = "counter-exhausted"
RESTORE_WAITING: Final = "restore-waiting-on-counter"
"""The words of the refusals a checked open decides from the database. The two it decides
from the mark's path are ``MARK_UNSAFE`` and ``MARK_UNREADABLE`` of
``blossom.stores.paths``."""
NOT_STARTED: Final = (
    "No check-in recovery was started. The check-in tables and the mark file are as they were."
)
NOT_COMMITTED: Final = "The check-in recovery did not commit. The mark file is as it was."
NOT_COMMITTED_MARK_MOVED: Final = (
    "The check-in recovery did not commit. The mark file may already hold its new value. "
    "The next start reads both and continues from what it finds."
)
NOT_ESTABLISHED: Final = (
    "Blossom could not establish whether the check-in recovery committed. The next start "
    "reads the database and the mark file and continues from what it finds."
)
NOT_BEGUN: Final = (
    "The check-in recovery could not begin. Nothing of the check-in was written by this start."
)
"""The one fixed sentence each refusal of a checked open carries, saying only what is
established about the check-in's own tables and mark."""
BOTH_OFF: Final = (
    "To serve homework without the check-in, switch both BLOSSOM_CHECK_IN and "
    "BLOSSOM_CHECK_IN_TRIAL off and start again."
)
"""What every refusal of a checked open ends with."""
SIGNING_KEY: Final = "push"
"""The name the one signing key is kept under."""
RAISE_COUNTER: Final = (
    "INSERT INTO check_in_restore (slot, counter) VALUES (1, 1) "
    "ON CONFLICT (slot) DO UPDATE SET counter = counter + 1 "
    "WHERE counter < 9223372036854775807"
)
"""Add one to the restore counter. Its row is made at 1 the first time, and a counter at
``LAST``, the number written out here, stays there."""


@dataclass(frozen=True)
class Subscription:
    """The enrollment a message was made for: the device's address and keys, and the
    enrollment version they stood at, ``None`` where that version cannot be read. The
    address and the keys are secret, so none is shown when one is printed."""

    endpoint: str = field(repr=False)
    p256dh: str = field(repr=False)
    auth: str = field(repr=False)
    version: int | None


@dataclass(frozen=True)
class Device:
    """The one device she enrolled for reminders."""

    device_id: str
    """The SHA-256 of the push endpoint, in hex: what a page may say about a device."""
    endpoint: str
    p256dh: str
    auth: str
    enrolled_at: datetime
    last_test_at: datetime | None
    """When a test message was last sent to it, or ``None`` for never."""

    def subscription(self, version: int | None) -> Subscription:
        """What a message to this device is made for, at this enrollment version. The two
        times are left out: neither changes who is enrolled."""
        return Subscription(self.endpoint, self.p256dh, self.auth, version)


class Enrolled(StrEnum):
    """What an enrollment came to, by the row it read in its own transaction."""

    ENROLLED = "enrolled"
    """None was enrolled, and this device is kept."""
    KEPT = "kept"
    """This device was the one enrolled, and stays, with only its keys written if they
    changed."""
    OTHER = "other"
    """Another device is enrolled and the enrollment did not ask to replace it: nothing
    was written."""
    REPLACED = "replaced"
    """Another device was enrolled and the enrollment asked to replace it: that one was
    removed and this one kept."""


@dataclass(frozen=True)
class Enrollment:
    """What an enrollment came to, and the device enrolled once it was decided: this one,
    or for ``OTHER`` the one that stays."""

    result: Enrolled
    device: Device


class NotBegun(StrEnum):
    """Why a send was not begun, a closed list."""

    CLOSED = "closed"
    """The application is shutting down and begins no send."""
    REVOKED = "revoked"
    """The enrollment the message was made for is not the current one."""


@dataclass(frozen=True)
class DayRecord:
    """What is kept about one household day's check-in."""

    reminded_at: datetime | None = None
    """When the day's reminder was sent, or ``None`` when none has been."""
    version: int = 0
    """The day's check-in version: 0 with nothing kept, raised by one by every accepted
    Save and Undo of the day and by the press that makes the day's check-in. It is a
    counter only: no page is compared with it."""


@dataclass(frozen=True)
class Send:
    """One message handed to the push transport, and what came back."""

    send_id: int
    sent_at: datetime
    kind: str
    """``reminder`` or ``test``."""
    via: str
    """What carried it: the name its transport gives itself, ``apple`` or ``simulated``."""
    answer: str
    """``accepted``, ``refused``, or ``unknown`` while no answer has come."""
    reason: str | None
    """The push service's reason for a refusal, when it gave one."""
    expires_at: datetime
    """When an undelivered message stops being kept by the push service."""
    day: date | None = None
    """The household day a reminder was kept for; ``None`` for a test message and for a
    send kept without the column."""
    opens_at: datetime | None = None
    """For a scheduled reminder, when its evening's window opened; ``None`` otherwise."""
    closes_at: datetime | None = None
    """For a scheduled reminder, when its evening's window closes; ``None`` otherwise."""
    handed_at: datetime | None = None
    """The instant read immediately before the transport was called, kept with the
    answer; ``None`` while no answer is kept."""


class CounterExhausted(RuntimeError):
    """Raised, with nothing changed, by an enrollment or a reminder's reservation that the
    restore counter or the enrollment version has no room for, and by an enrollment that
    finds a stored enrollment version this store cannot have written."""


class UnsafeCheckInStart(RuntimeError):
    """Raised by ``CheckInStore.open_checked`` when a start with the check-in on cannot
    go on safely. Its message names a variable and never a path, and carries one fixed
    sentence saying what is established about the check-in's tables and mark."""

    def __init__(self, kind: str, day: date | None, detail: str, message: str) -> None:
        super().__init__(message)
        self.kind: Final = kind
        """``START_REFUSED``, ``NOT_COMPLETED`` or ``OUTCOME_UNKNOWN``."""
        self.day: Final = day
        """The household day the attempt sampled, or ``None`` when it sampled none."""
        self.detail: Final = detail
        """The refusal's word for ``START_REFUSED``; otherwise the failure's label, one of
        a closed list of class names."""


@dataclass(frozen=True)
class StartState:
    """What a checked open did, for the one line a start reports."""

    kind: str
    """``SUSPENDED_START`` or ``QUIET_START``."""
    day: date | None = None
    """The day a suspension held; ``None`` for a start that suspended nothing."""
    event: str | None = None
    """The event identifier of the suspension; ``None`` for a start that suspended
    nothing."""
    mark_fault: str | None = None
    """The label of the failure that kept a mark behind its database from being written,
    or ``None``. The start goes on either way."""
    flush_fault: str | None = None
    """The label of the failure that kept a committed suspension from being flushed to the
    disk, or ``None``. The start goes on either way."""


@dataclass(frozen=True)
class RecoveryReceipt:
    """The latest suspension on record in a database: evidence of what happened, read by
    the start's report alone. Nothing is decided from it."""

    day: date
    """The household day the suspension held."""
    event: str
    """The suspension's event identifier."""


def label_of(error: BaseException) -> str:
    """The one word of a closed list that stands for a failure in a line or a refusal:
    a class name, never the failure's own message."""
    for kind in (
        PermissionError,
        FileNotFoundError,
        FileExistsError,
        IsADirectoryError,
        NotADirectoryError,
    ):
        if isinstance(error, kind):
            return kind.__name__
    if isinstance(error, OSError):
        return "OSError"
    if isinstance(error, sqlite3.OperationalError):
        return "OperationalError"
    if isinstance(error, sqlite3.Error):
        return "DatabaseError"
    if isinstance(error, CounterExhausted):
        return "CounterExhausted"
    return "Error"


def unsafe_start(
    database: Path, kind: str, day: date | None, detail: str, sentence: str
) -> UnsafeCheckInStart:
    """The refusal of a checked open: the variable, the mark as a refusal may name it,
    the word or label, the one sentence, and the way to serve homework meanwhile."""
    return UnsafeCheckInStart(
        kind,
        day,
        detail,
        f"The check-in on the database {DATABASE_PATH_VARIABLE} names, with "
        f"{said_mark(database)} beside it, cannot start ({detail}). {sentence} {BOTH_OFF}",
    )


class _Refused(Exception):
    """A checked open's refusal decided from what was read; its one argument is the
    refusal's word."""


def complete_schema(connection: sqlite3.Connection) -> None:
    """Make each table that is not there and add each column a table was made without,
    inside the caller's transaction."""
    for table in TABLES:
        connection.execute(table)
    for table, column, statement in ADDED_COLUMNS:
        columns = {str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            connection.execute(statement)


def rolled_back(connection: sqlite3.Connection) -> bool:
    """Roll back the transaction this connection reports open, and say whether that is
    established: one was open, the rollback returned, and none is open afterward."""
    try:
        if not connection.in_transaction:
            return False
        connection.rollback()
        return not connection.in_transaction
    except sqlite3.Error:
        return False


def transition(
    connection: sqlite3.Connection,
    database: Path,
    mark: Path,
    found: MarkClass,
    sample: Callable[[], tuple[date, datetime]],
    draw: Callable[[], int],
    event_id: Callable[[], str],
) -> tuple[StartState, int | None]:
    """Run a start's one transition on ``connection`` and return what it did, with the
    counter a mark behind its database is to be written with, or ``None``.

    The writer is reserved first; then the household day and the instant are sampled,
    once; then the tables, the stored counter and the stored enrollment version are
    read, and the first row that fits decides. A first initialization and a suspension
    write the mark durably before they commit. Every refusal raises
    ``UnsafeCheckInStart``; "did not commit" is said only when a transaction was open,
    its rollback returned and none is open afterward."""
    try:
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.Error as error:
        raise unsafe_start(database, NOT_COMPLETED, None, label_of(error), NOT_BEGUN) from None
    day: date | None = None
    renamed = False

    def reached(step: str) -> None:
        nonlocal renamed
        if step == "sync-folder":
            renamed = True

    try:
        day, now = sample()
        names = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name LIKE 'check!_in!_%' ESCAPE '!'"
            )
        }
        settled = False
        counter: int | None = 0
        if "check_in_restore" in names:
            columns = {
                str(row[1]) for row in connection.execute("PRAGMA table_info(check_in_restore)")
            }
            row = connection.execute(
                "SELECT typeof(counter), counter, settled FROM check_in_restore"
                if "settled" in columns
                else "SELECT typeof(counter), counter, NULL FROM check_in_restore"
            ).fetchone()
            if row is not None:
                settled = row[2] == 1
                counter = row[1] if row[0] == "integer" and 0 <= row[1] <= LAST else None
        version_valid = not settled
        if "check_in_enrollment" in names:
            row = connection.execute(
                "SELECT typeof(version), version FROM check_in_enrollment"
            ).fetchone()
            if row is not None:
                version_valid = row[0] == "integer" and 0 <= row[1] <= VMAX
        signal = found.kind is MarkKind.SIGNAL
        marked = found.counter if found.kind is MarkKind.COUNTER else None
        trusted = marked if marked is not None and marked < TRUSTED else None
        if counter is None:
            raise _Refused(RESTORE_WAITING if signal else COUNTER_UNREADABLE)
        if names and signal and counter >= FULL:
            raise _Refused(RESTORE_WAITING)
        target: int | None = None
        repair: int | None = None
        if not names:
            if found.kind is not MarkKind.ABSENT and marked != 0:
                target = 1 if trusted is None else trusted + 1
        elif not settled:
            target = max(counter, -1 if trusted is None else trusted) + 1
        elif (
            signal
            or marked is None
            or (marked >= TRUSTED and marked > counter)
            or (not version_valid and counter >= marked)
        ):
            target = counter + 1
        elif counter < marked:
            target = marked + 1
        elif counter > marked:
            repair = counter
        if target is not None and target > LAST:
            raise _Refused(COUNTER_EXHAUSTED)
        if names and target is None:
            connection.rollback()
            return StartState(QUIET_START), repair
        base = draw()
        if isinstance(base, bool) or not isinstance(base, int):
            msg = "an enrollment base is a whole number"
            raise TypeError(msg)
        if not BASE_FROM <= base < BASE_BELOW:
            msg = "an enrollment base is outside its range"
            raise ValueError(msg)
        event: str | None = None
        if target is not None:
            event = found.event if found.event is not None else event_id()
            if not isinstance(event, str) or EVENT_FORM.fullmatch(event) is None:
                msg = "an event identifier is 32 lowercase hexadecimal digits"
                raise ValueError(msg)
        complete_schema(connection)
        connection.execute(SET_VERSION, (base,))
        if target is None or event is None:
            connection.execute(INITIALIZE)
            write_mark_durably(mark, 0, fault=reached)
            connection.commit()
            return StartState(QUIET_START), None
        connection.execute("DELETE FROM check_in_device")
        connection.execute(
            "INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),)
        )
        connection.execute(
            "UPDATE check_in_days SET reminded_at=COALESCE(reminded_at, ?), "
            "reminded_by=NULL WHERE day=?",
            (kept_time(now), day.isoformat()),
        )
        connection.execute(SETTLE, (target, day.isoformat(), event))
        write_mark_durably(mark, target, fault=reached)
        connection.commit()
    except _Refused as refused:
        rolled_back(connection)
        raise unsafe_start(
            database, START_REFUSED, day, str(refused.args[0]), NOT_STARTED
        ) from None
    except Exception as error:
        label = label_of(error)
        if not rolled_back(connection):
            raise unsafe_start(database, OUTCOME_UNKNOWN, day, label, NOT_ESTABLISHED) from None
        if day is None:
            raise unsafe_start(database, NOT_COMPLETED, None, label, NOT_BEGUN) from None
        sentence = NOT_COMMITTED_MARK_MOVED if renamed else NOT_COMMITTED
        raise unsafe_start(database, NOT_COMPLETED, day, label, sentence) from None
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            connection.rollback()
        raise
    return StartState(SUSPENDED_START, day, event), None


class StoredValueUnreadable(ValueError):
    """A time or the signing key the check-in keeps that cannot be read back. It is a
    ``ValueError``, so every caller that meets one answers as it answers any value it
    cannot read; only the check-in's part that a page works out for itself, rather than
    one its caller hands in, tells it apart, to leave that part out."""


def device_id_of(endpoint: str) -> str:
    """The id of the device a push endpoint belongs to: the endpoint's SHA-256, in hex."""
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def kept_time(moment: datetime) -> str:
    """An aware time as the tables keep it: ISO text in UTC."""
    return require_aware(moment, "a check-in time").astimezone(UTC).isoformat()


def read_time(text: object) -> datetime | None:
    """A time read back from a table, or ``None`` where none is kept. Text that is no time
    raises ``StoredValueUnreadable``."""
    return None if text is None else stored_time(text)


def stored_time(text: object) -> datetime:
    """A kept time read back from a table. Text that is no time raises
    ``StoredValueUnreadable``, raised from the error that said so."""
    try:
        return datetime.fromisoformat(str(text))
    except ValueError as error:
        msg = "a kept time cannot be read back"
        raise StoredValueUnreadable(msg) from error


class CheckInStore:
    """SQLite-backed check-in state on a connection of its own, shared across threads behind
    a lock. Every write is one transaction."""

    name = "check_in"
    retention_policy = (
        "Keep each day's reminder mark, check-in version and check-in record, and each "
        "save's key with the ids of the reports it wrote and whether it keeps its homework "
        "on that day's list, for seven days, at most the newest twenty reminders and the "
        "newest twenty test messages, and the one enrolled device until she stops reminders "
        "or enrolls another. "
        "Keep the day and the identifier of the latest suspension after a restore with no "
        "day limit, in the database and in every backup made after that suspension, until "
        "a later suspension in that database replaces them. A backup made before it holds "
        "what the database held then. "
        "Nothing kept holds an assignment's words, a note or an answer."
    )

    def __init__(
        self, connection: sqlite3.Connection, clock: Clock, *, checked: bool = False
    ) -> None:
        self._connection = connection
        self._connection.row_factory = sqlite3.Row
        self._clock = clock
        self._lock = threading.Lock()
        self._refreshes: list[tuple[str | None, datetime]] = []
        self._drop = False
        self._mark_path: Path | None = None
        self._raised: int | None = None
        self._admits = True
        self._checked = checked
        if not checked:
            # Without a checked open the tables and columns are made here, and a database
            # a checked open settled is unsettled again: what is written from here on is
            # kept with no mark, so the next checked open suspends once.
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                complete_schema(self._connection)
                self._connection.execute("UPDATE check_in_restore SET settled=NULL WHERE settled=1")
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        kept = self._connection.execute(
            "SELECT value FROM check_in_switches WHERE name=?", (ENDED_BEFORE,)
        ).fetchone()
        self._ended_before: int | None = None if kept is None else int(kept["value"])

    @classmethod
    def open(cls, path: Path, clock: Clock) -> "CheckInStore":
        """Open the file, refusing the places the saved-state store refuses. ``clock`` is the
        real clock, whatever day the household's is pinned to."""
        safe = refuse_unsafe_path(path)
        safe.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(safe, check_same_thread=False, isolation_level=None)
        connection.execute("PRAGMA secure_delete=ON")
        return cls(connection, clock)

    @classmethod
    def open_checked(
        cls,
        path: Path,
        clock: Clock,
        *,
        sample: Callable[[], tuple[date, datetime]],
        draw: Callable[[], int],
        event_id: Callable[[], str],
    ) -> "tuple[CheckInStore, StartState]":
        """Open the file for a start with the check-in on, running the start's one
        transition before anything else reads the store, and return the store with what
        the transition did.

        The mark of the database, named by ``check_in_mark_paths``, is classified once.
        ``sample`` gives the household day and the instant; it is called once, after the
        writer is reserved. ``draw`` gives an enrollment base, a whole number from
        ``BASE_FROM`` up to but not including ``BASE_BELOW``. ``event_id`` gives an event
        identifier in ``EVENT_FORM``; it is not called where the signal carries one.

        With no check-in table and no mark, or a mark holding 0, the database is
        initialized: the tables, the counter and the mark at 0, the enrollment version at
        a drawn base. A database this open has not settled, a signal, a missing or
        damaged mark, a mark ahead of the database, and a stored enrollment version this
        store cannot have written each suspend, once: the device is removed, the
        enrollment version is set to a drawn base, the sampled day is marked reminded with
        no owner, the counter is set to the row's target, and the day and the event are
        kept as the receipt, the mark written durably before the commit. Equal counters
        change nothing. A database ahead of its mark has the mark written after the
        transaction ended, and a suspension has the database's folder flushed to the disk
        after its commit; a failure of either is reported in the result and stops nothing.

        A start that cannot go on safely raises ``UnsafeCheckInStart`` and leaves the
        connection closed. Whether the file was blank when the start began is the
        caller's to check before this open: a database with no check-in table beside a
        signal is suspended here. From this call on, every write of this store that
        changes the counter writes the mark after its commit."""
        safe = refuse_unsafe_path(path)
        mark, temporary = check_in_mark_paths(safe)
        found = classify_mark(mark)
        try:
            unsafe = found.kind is MarkKind.NOT_PLAIN or not_plain(temporary) is not None
        except OSError:
            found = MarkClass(MarkKind.UNINSPECTABLE)
            unsafe = False
        if unsafe:
            raise unsafe_start(safe, START_REFUSED, None, MARK_UNSAFE, NOT_STARTED)
        if found.kind is MarkKind.UNINSPECTABLE:
            raise unsafe_start(safe, START_REFUSED, None, MARK_UNREADABLE, NOT_STARTED)
        try:
            safe.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(safe, check_same_thread=False, isolation_level=None)
        except (OSError, sqlite3.Error) as error:
            raise unsafe_start(safe, NOT_COMPLETED, None, label_of(error), NOT_BEGUN) from None
        try:
            try:
                connection.execute("PRAGMA secure_delete=ON")
            except sqlite3.Error as error:
                raise unsafe_start(safe, NOT_COMPLETED, None, label_of(error), NOT_BEGUN) from None
            state, repair = transition(connection, safe, mark, found, sample, draw, event_id)
            store = cls(connection, clock, checked=True)
        except BaseException:
            connection.close()
            raise
        store._mark_path = mark
        if repair is not None:
            try:
                write_mark_durably(mark, repair)
            except OSError as error:
                state = replace(state, mark_fault=label_of(error))
        if state.kind == SUSPENDED_START:
            # SQLite's own flush can leave the commit in the drive's memory, and a power cut
            # would then keep the new mark and lose the suspension it stands for.
            try:
                sync_folder(mark.parent)
            except OSError as error:
                state = replace(state, flush_fault=label_of(error))
        return store, state

    def recovery_on_record(self) -> RecoveryReceipt | None:
        """The latest suspension's receipt as the database holds it, or ``None`` where
        none is on record. Nothing is written."""
        with self._lock:
            row = self._connection.execute(
                "SELECT suspended_day, suspended_event FROM check_in_restore"
            ).fetchone()
        if row is None or row["suspended_day"] is None or row["suspended_event"] is None:
            return None
        return RecoveryReceipt(
            date.fromisoformat(str(row["suspended_day"])), str(row["suspended_event"])
        )

    def close_admission(self) -> None:
        """Let no send begin from here on: the first thing a shutdown does. One that is
        being begun is waited for until it has begun."""
        with self._lock:
            self._admits = False

    def begin_send_for[T](
        self, made_for: Subscription, call: Callable[[Callable[[], None]], T]
    ) -> T | NotBegun:
        """Run ``call``, which hands one message over, only while the enrollment it was made
        for is the current one and sends are still let begin; otherwise say which of the
        two it was, with ``call`` not run.

        The check and the start of the send are one step under the store's lock, which
        every change of the enrolled device commits under, so none comes between them.
        ``call`` is given what lets the lock go, for the transport to call as its first
        act; the network exchange then holds nothing. Where the transport is not reached
        the lock is let go here, and only if this call still has it: another writer may
        have it by then. A shutdown is asked about first, before the connection is touched,
        since it may be closed. ``call`` must ask nothing of this store before the lock is
        let go."""
        self._lock.acquire()
        has_it = True

        def begun() -> None:
            nonlocal has_it
            if has_it:
                has_it = False
                self._lock.release()

        try:
            if not self._admits:
                return NotBegun.CLOSED
            device = self._device()
            if device is None or device.subscription(self._version()) != made_for:
                return NotBegun.REVOKED
            return call(begun)
        finally:
            begun()

    def close(self) -> None:
        """Close the underlying connection."""
        with self._lock:
            self._connection.close()

    def _write[T](self, work: Callable[[], T]) -> T:
        """Run ``work`` as one transaction that reserves the writer first; whatever it raises
        is rolled back whole. When the transaction changed the restore counter, the mark is
        written durably after the commit, before the next writer starts, by a store that
        ``open_checked`` opened; any other store writes no mark. A mark that cannot be
        written is left behind the database, which stands as committed, and the next
        checked open writes it."""
        with self._lock:
            self._raised = None
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                result = work()
                self._connection.commit()
            except BaseException:
                self._raised = None
                self._connection.rollback()
                raise
            raised = self._take_raised()
            if raised is not None and self._mark_path is not None:
                with contextlib.suppress(OSError):
                    write_mark_durably(self._mark_path, raised)
        return result

    def _take_raised(self) -> int | None:
        """The counter the transaction that just ended asked to have written to the mark,
        or ``None`` when it asked for none; reading it forgets it."""
        raised, self._raised = self._raised, None
        return raised

    def counter(self) -> int:
        """The restore counter: 0 before anything raised it."""
        with self._lock:
            return self._counter()

    def _counter(self) -> int:
        """The restore counter as its one row holds it, 0 when the row is not there."""
        row = self._connection.execute("SELECT counter FROM check_in_restore").fetchone()
        return 0 if row is None else int(row["counter"])

    def _raise_counter(self) -> None:
        """Add one to the restore counter inside the caller's transaction, and have the
        mark written after its commit. A counter at ``LAST`` stays there: a removal is
        never refused for it."""
        self._connection.execute(RAISE_COUNTER)
        self._raised = self._counter()

    def _refuse_exhausted(self) -> None:
        """Raise ``CounterExhausted`` when one more would take the restore counter past
        ``FULL``. Only reads, so a caller that runs it first has changed nothing."""
        if self._counter() >= FULL:
            msg = "the check-in's restore counter has no room to grow"
            raise CounterExhausted(msg)

    def _remove(self, device_id: str | None) -> bool:
        """Remove the enrolled device inside the caller's transaction: whichever it is for
        ``None``, otherwise only the one named. The enrollment version stays as it is.
        False when no device matched."""
        if device_id is None:
            removed = self._connection.execute("DELETE FROM check_in_device")
        else:
            removed = self._connection.execute(
                "DELETE FROM check_in_device WHERE device_id=?", (device_id,)
            )
        return removed.rowcount > 0

    def _stop(self, device_id: str | None) -> bool:
        """Remove the enrolled device as ``_remove`` does and, when it removes one, add
        one to the restore counter, inside the caller's transaction."""
        removed = self._remove(device_id)
        if removed:
            self._raise_counter()
        return removed

    def signing_key(self, make: Callable[[], str]) -> str:
        """The key reminders are signed with, as text: made once by ``make`` and kept, so a
        later call returns the kept key and never calls ``make``."""

        def work() -> str:
            kept = self._connection.execute(
                "SELECT key FROM check_in_keys WHERE name=?", (SIGNING_KEY,)
            ).fetchone()
            if kept is not None:
                return str(kept["key"])
            made = make()
            self._connection.execute(
                "INSERT INTO check_in_keys (name, key) VALUES (?, ?)", (SIGNING_KEY, made)
            )
            return made

        return self._write(work)

    def device(self) -> Device | None:
        """The enrolled device, or ``None`` when there is none."""
        with self._lock:
            return self._device()

    def _device(self) -> Device | None:
        row = self._connection.execute("SELECT * FROM check_in_device").fetchone()
        if row is None:
            return None
        return Device(
            device_id=str(row["device_id"]),
            endpoint=str(row["endpoint"]),
            p256dh=str(row["p256dh"]),
            auth=str(row["auth"]),
            enrolled_at=stored_time(row["enrolled_at"]),
            last_test_at=read_time(row["last_test_at"]),
        )

    def enroll(
        self, endpoint: str, p256dh: str, auth: str, now: datetime, *, replace: bool
    ) -> Enrollment:
        """Enroll this device, decided by the row read in the same transaction that writes.

        With none enrolled it is kept, ``ENROLLED``. When it is the one enrolled already,
        ``KEPT``: nothing of the device is written when its keys are the same, and otherwise
        only its keys are, so its enrolled time and the time of its last test stay. When
        another device is enrolled and ``replace`` is false, ``OTHER``, and nothing is
        written. When another is enrolled and ``replace`` is true, that one is removed and
        this one kept with no test yet, ``REPLACED``. Every outcome but ``OTHER`` adds one
        to the enrollment version in the same transaction, ``KEPT`` with the same keys
        too."""
        device = Device(device_id_of(endpoint), endpoint, p256dh, auth, now, None)

        def work() -> Enrollment:
            standing = self._device()
            if standing is not None and standing.device_id == device.device_id:
                self._advance()
                if (standing.p256dh, standing.auth) == (p256dh, auth):
                    return Enrollment(Enrolled.KEPT, standing)
                self._connection.execute(
                    "UPDATE check_in_device SET p256dh=?, auth=?", (p256dh, auth)
                )
                rekeyed = Device(
                    standing.device_id,
                    standing.endpoint,
                    p256dh,
                    auth,
                    standing.enrolled_at,
                    standing.last_test_at,
                )
                return Enrollment(Enrolled.KEPT, rekeyed)
            if standing is not None and not replace:
                return Enrollment(Enrolled.OTHER, standing)
            self._advance()
            self._connection.execute("DELETE FROM check_in_device")
            self._connection.execute(
                "INSERT INTO check_in_device VALUES (1, ?, ?, ?, ?, ?, NULL)",
                (device.device_id, endpoint, p256dh, auth, kept_time(now)),
            )
            came_to = Enrolled.ENROLLED if standing is None else Enrolled.REPLACED
            return Enrollment(came_to, device)

        return self._write(work)

    def stop(self) -> bool:
        """Remove the enrolled device. False when there was none."""
        return self._write(lambda: self._stop(None))

    def stop_if(self, device_id: str) -> bool:
        """Remove the enrolled device only if it is still the one named. False otherwise."""
        return self._write(lambda: self._stop(device_id))

    def enrollment(self) -> int | None:
        """The enrollment version: a number every enrollment that kept a device adds one
        to and every suspension sets to a drawn base, which can be a lower number. A stop
        leaves it as it is. ``None`` when the stored value is not one this store
        writes: not a whole number from 0 to ``VMAX``, or, after a checked open, not
        there. Without a checked open a missing row reads as 0."""
        with self._lock:
            return self._version()

    def stop_at(self, device_id: str, version: int) -> bool:
        """Remove the enrolled device only if it is the one named and ``version`` is the
        current enrollment version, both read in the transaction that removes it. False,
        with nothing removed, otherwise, and whenever ``enrollment`` would answer
        ``None``."""

        def work() -> bool:
            current = self._version()
            if current is None or current != version:
                return False
            return self._stop(device_id)

        return self._write(work)

    def _version(self) -> int | None:
        """The enrollment version as its one row holds it, read by its stored type and
        never converted; ``None`` as ``enrollment`` says."""
        row = self._connection.execute(
            "SELECT typeof(version) AS stored, version FROM check_in_enrollment"
        ).fetchone()
        if row is None:
            return None if self._checked else 0
        if row["stored"] != "integer" or not 0 <= row["version"] <= VMAX:
            return None
        return int(row["version"])

    def _advance(self) -> None:
        """Add one to the enrollment version and to the restore counter inside the
        caller's transaction. Before any statement that writes, ``CounterExhausted`` is
        raised when the version is at ``VMAX`` or is not one this store writes, and when
        the counter has no room. Without a checked open the row is made at 1 the first
        time; after one it is always there."""
        version = self._version()
        if version is None or version >= VMAX:
            msg = "the check-in's enrollment version has no successor"
            raise CounterExhausted(msg)
        self._refuse_exhausted()
        self._connection.execute(
            "INSERT INTO check_in_enrollment (slot, version) VALUES (1, 1) "
            "ON CONFLICT (slot) DO UPDATE SET version = version + 1"
        )
        self._raise_counter()

    def test_allowed(self, now: datetime) -> bool:
        """Whether a test message may be sent at ``now``: a device is enrolled, and the last
        test, by the stored time, was at least ``TEST_EVERY`` ago."""
        with self._lock:
            device = self._device()
        if device is None:
            return False
        return device.last_test_at is None or now - device.last_test_at >= TEST_EVERY

    def note_test(self, now: datetime) -> None:
        """Keep ``now`` as when the enrolled device was last sent a test."""
        self._write(
            lambda: self._connection.execute(
                "UPDATE check_in_device SET last_test_at=?", (kept_time(now),)
            )
        )

    def clear_day(self, day: date) -> None:
        """Remove one day's row, its check-in record, its saves and their rows: the trial
        page's press, never hers."""
        named = (day.isoformat(),)

        def work() -> None:
            self._connection.execute(
                "DELETE FROM check_in_saved_rows WHERE save_key IN "
                "(SELECT save_key FROM check_in_saves WHERE day=?)",
                named,
            )
            self._connection.execute("DELETE FROM check_in_saves WHERE day=?", named)
            self._connection.execute("DELETE FROM check_in_records WHERE day=?", named)
            self._connection.execute("DELETE FROM check_in_days WHERE day=?", named)

        self._write(work)

    def day(self, day: date) -> DayRecord:
        """What is kept about ``day``; a day with nothing kept reads as blank."""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM check_in_days WHERE day=?", (day.isoformat(),)
            ).fetchone()
        if row is None:
            return DayRecord()
        return DayRecord(reminded_at=read_time(row["reminded_at"]), version=int(row["version"]))

    def mark_reminded(self, day: date, now: datetime) -> bool:
        """Mark ``day`` reminded at ``now``. False, with nothing changed, when it already is."""

        def work() -> bool:
            self._connection.execute(
                "INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),)
            )
            return (
                self._connection.execute(
                    "UPDATE check_in_days SET reminded_at=? WHERE day=? AND reminded_at IS NULL",
                    (kept_time(now), day.isoformat()),
                ).rowcount
                > 0
            )

        return self._write(work)

    def clear_reminded(self, day: date) -> None:
        """Take back the reminder mark of ``day`` and its owner together, whoever owns it."""
        self._write(
            lambda: self._connection.execute(
                "UPDATE check_in_days SET reminded_at=NULL, reminded_by=NULL WHERE day=?",
                (day.isoformat(),),
            )
        )

    def record_send(self, kind: str, via: str, now: datetime, expires_at: datetime) -> int:
        """Keep one send and what carries it, its answer ``unknown`` until one is recorded,
        and return its id. Only the newest ``SENDS_KEPT`` of its kind stay."""
        return self._write(lambda: self._record_send(kind, via, now, expires_at))

    def _record_send(
        self,
        kind: str,
        via: str,
        now: datetime,
        expires_at: datetime,
        day: date | None = None,
        opens_at: datetime | None = None,
        closes_at: datetime | None = None,
    ) -> int:
        """The statements that keep one send, inside the caller's transaction; its id. The
        oldest sends of the same kind leave, and no send of another kind does: a test
        message never takes a reminder's place among the sends kept, nor a reminder a
        test's."""
        self._connection.execute(
            "INSERT INTO check_in_sends "
            "(sent_at, kind, via, answer, reason, expires_at, day, opens_at, closes_at) "
            "VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?)",
            (
                kept_time(now),
                kind,
                via,
                UNKNOWN,
                kept_time(expires_at),
                None if day is None else day.isoformat(),
                None if opens_at is None else kept_time(opens_at),
                None if closes_at is None else kept_time(closes_at),
            ),
        )
        made = self._connection.execute("SELECT MAX(send_id) FROM check_in_sends").fetchone()
        self._connection.execute(
            "DELETE FROM check_in_sends WHERE kind=? AND send_id NOT IN "
            "(SELECT send_id FROM check_in_sends WHERE kind=? ORDER BY send_id DESC LIMIT ?)",
            (kind, kind, SENDS_KEPT),
        )
        return int(made[0])

    def begin_send(
        self,
        kind: str,
        via: str,
        now: datetime,
        expires_at: datetime,
        *,
        day: date | None,
        closes_at: datetime | None = None,
        opens_at: datetime | None = None,
    ) -> int:
        """Keep one send before it is handed over, with what holds off a second, in one
        transaction, and return the send's id. A reminder names its ``day``, which is kept
        with the send and marked reminded at ``now``, with this send as the mark's owner,
        unless it already is marked; a scheduled reminder also names the instants its
        evening's window opens and closes at, kept with it. A reminder adds one to the
        restore counter, and one the counter has no room for raises ``CounterExhausted``
        before anything is kept. A test names no day, adds nothing to the counter, and
        ``now`` is kept as when the enrolled device was last sent a test. A failure keeps
        none of it."""

        def work() -> int:
            if day is not None:
                self._refuse_exhausted()
            send_id = self._record_send(kind, via, now, expires_at, day, opens_at, closes_at)
            if day is None:
                self._connection.execute(
                    "UPDATE check_in_device SET last_test_at=?", (kept_time(now),)
                )
            else:
                self._connection.execute(
                    "INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),)
                )
                self._connection.execute(
                    "UPDATE check_in_days SET reminded_at=?, reminded_by=? "
                    "WHERE day=? AND reminded_at IS NULL",
                    (kept_time(now), send_id, day.isoformat()),
                )
                self._raise_counter()
            return send_id

        return self._write(work)

    def record_answer(self, send_id: int, outcome: str, reason: str | None) -> None:
        """Keep what came back for one send: the outcome, and the push service's reason."""
        self._write(
            lambda: self._connection.execute(
                "UPDATE check_in_sends SET answer=?, reason=? WHERE send_id=?",
                (outcome, reason, send_id),
            )
        )

    def keep_answer(
        self,
        send_id: int,
        outcome: str,
        reason: str | None,
        *,
        handed_at: datetime | None = None,
        unmark: date | None,
        gone: str | None,
    ) -> None:
        """Keep what came back for one send and what follows from it, in one transaction:
        the outcome and the push service's reason; ``handed_at``, the instant read
        immediately before the transport was called, when one is given; the reminder mark
        of ``unmark`` taken
        back, for a reminder that was refused, only when the day's own row names this send
        as the mark's owner, so a mark another send set, or one that names no send, is kept;
        and the enrolled device removed if it is still the one ``gone`` names, for a
        subscription the push service says is gone. A failure keeps none of it, so the send
        stays as it was kept before the hand-over."""

        def work() -> None:
            self._connection.execute(
                "UPDATE check_in_sends SET answer=?, reason=?, handed_at=? WHERE send_id=?",
                (outcome, reason, None if handed_at is None else kept_time(handed_at), send_id),
            )
            if unmark is not None:
                self._connection.execute(
                    "UPDATE check_in_days SET reminded_at=NULL, reminded_by=NULL "
                    "WHERE day=? AND reminded_by=?",
                    (unmark.isoformat(), send_id),
                )
            if gone is not None:
                self._stop(gone)

        self._write(work)

    def withdraw_send(self, send_id: int, day: date | None) -> bool:
        """Take back a reminder kept for ``day`` that was never handed over, in one
        transaction: only where the send with that id is a reminder for that day whose
        answer is ``unknown`` and that has no ``handed_at``. With no day it is a test
        message that is taken back, under the same rule, and nothing but its row changes:
        the minute between tests stands. The reminder's row is removed, and the
        day's reminder mark is taken back only where the day's own row names this send
        as the mark's owner. The restore counter stays as it is, and a send that left
        when this one was kept is not brought back. False, with nothing changed,
        otherwise."""

        def work() -> bool:
            if day is None:
                taken = self._connection.execute(
                    "DELETE FROM check_in_sends WHERE send_id=? AND kind='test' "
                    "AND day IS NULL AND answer=? AND handed_at IS NULL",
                    (send_id, UNKNOWN),
                )
                return taken.rowcount > 0
            removed = self._connection.execute(
                "DELETE FROM check_in_sends WHERE send_id=? AND kind='reminder' AND day=? "
                "AND answer=? AND handed_at IS NULL",
                (send_id, day.isoformat(), UNKNOWN),
            )
            if removed.rowcount == 0:
                return False
            self._connection.execute(
                "UPDATE check_in_days SET reminded_at=NULL, reminded_by=NULL "
                "WHERE day=? AND reminded_by=?",
                (day.isoformat(), send_id),
            )
            return True

        return self._write(work)

    def reminders_for(self, day: date, real_date: date, *, zone: tzinfo) -> list[Send]:
        """The reminders kept that count for the household day ``day``, oldest first:
        each one kept for that day, and each one kept without a day whose ``sent_at``, in
        ``zone``, falls on ``day`` or on ``real_date``, the real local date of the
        reading that asks."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM check_in_sends WHERE kind='reminder' "
                "AND (day=? OR day IS NULL) ORDER BY send_id",
                (day.isoformat(),),
            ).fetchall()
        sends = [send_from(row) for row in rows]
        return [
            send
            for send in sends
            if send.day is not None or send.sent_at.astimezone(zone).date() in {day, real_date}
        ]

    def sends(self) -> list[Send]:
        """The newest ``SENDS_KEPT`` sends of the two kinds together, newest first, which is
        what a page shows."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM check_in_sends ORDER BY send_id DESC LIMIT ?", (SENDS_KEPT,)
            ).fetchall()
        return [send_from(row) for row in rows]

    def sends_of(self, kind: str) -> list[Send]:
        """The sends of one ``kind`` that are kept, newest first: ``SENDS_KEPT`` at most,
        however many of another kind were kept after them."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM check_in_sends WHERE kind=? ORDER BY send_id DESC LIMIT ?",
                (kind, SENDS_KEPT),
            ).fetchall()
        return [send_from(row) for row in rows]

    def end_her_sign_ins(self, now: datetime) -> None:
        """End every sign-in of hers made before ``now``, to the whole second. One made in
        that second or later stands."""
        cutoff = int(require_aware(now, "the end of her sign-ins").timestamp())

        def work() -> None:
            self._connection.execute(
                "INSERT INTO check_in_switches (name, value) VALUES (?, ?) "
                "ON CONFLICT (name) DO UPDATE SET value=excluded.value",
                (ENDED_BEFORE, str(cutoff)),
            )

        self._write(work)
        self._ended_before = cutoff

    def sign_ins_end_before(self) -> int | None:
        """The time, in whole seconds since the epoch, before which her sign-ins have ended,
        or ``None`` when none has been ended. Read from memory, so it costs no query."""
        return self._ended_before

    def note_refresh(self, device_id: str | None, now: datetime) -> None:
        """Remember that a device asked for the check-in's status at ``now``; ``None`` is a
        device with no subscription. Held in memory, the newest ``REFRESHES_KEPT``."""
        with self._lock:
            self._refreshes.insert(0, (device_id, now))
            del self._refreshes[REFRESHES_KEPT:]

    def refreshes(self) -> list[tuple[str | None, datetime]]:
        """The status refreshes remembered since the start, newest first."""
        with self._lock:
            return list(self._refreshes)

    def drop_next_response(self) -> None:
        """Arm the switch that drops the response to her next Save or All good!, once."""
        with self._lock:
            self._drop = True

    def take_drop(self) -> bool:
        """Whether the switch was armed; reading it disarms it, so it is True once."""
        with self._lock:
            armed, self._drop = self._drop, False
        return armed

    def sweep(self, today: date) -> None:
        """Remove every day, check-in record and save, with its rows, whose day is before
        ``kept_from(today)``."""
        self._write(lambda: self._sweep(today))

    def _sweep(self, today: date) -> None:
        """The sweep's statements, inside the caller's transaction: a save's rows go with
        the save."""
        oldest = (kept_from(today).isoformat(),)
        self._connection.execute(
            "DELETE FROM check_in_saved_rows WHERE save_key IN "
            "(SELECT save_key FROM check_in_saves WHERE day < ?)",
            oldest,
        )
        self._connection.execute("DELETE FROM check_in_saves WHERE day < ?", oldest)
        self._connection.execute("DELETE FROM check_in_records WHERE day < ?", oldest)
        self._connection.execute("DELETE FROM check_in_days WHERE day < ?", oldest)


def kept_from(today: date) -> date:
    """The oldest day that is kept on ``today``: a day's marks, its check-in record and a
    save with its row are kept while their day is on or after it, ``KEPT_DAYS`` days
    before ``today`` on the household's calendar, whether or not the sweep has run."""
    return today - timedelta(days=KEPT_DAYS)


def send_from(row: sqlite3.Row) -> Send:
    """Build a send from a row read by column name."""
    reason = row["reason"]
    return Send(
        send_id=int(row["send_id"]),
        sent_at=datetime.fromisoformat(str(row["sent_at"])),
        kind=str(row["kind"]),
        via=str(row["via"]),
        answer=str(row["answer"]),
        reason=None if reason is None else str(reason),
        expires_at=datetime.fromisoformat(str(row["expires_at"])),
        day=None if row["day"] is None else date.fromisoformat(str(row["day"])),
        opens_at=read_time(row["opens_at"]),
        closes_at=read_time(row["closes_at"]),
        handed_at=read_time(row["handed_at"]),
    )
