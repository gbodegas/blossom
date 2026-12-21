# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""What the homework check-in keeps, in tables of its own.

This store is opened only where the check-in is served: with ``BLOSSOM_CHECK_IN`` on, on
the household's database file, or with ``BLOSSOM_CHECK_IN_TRIAL`` on, on the database file
of the trial's sample week. It keeps the key reminders are signed with, the
one device she enrolled, the enrollment version, a number that every enrollment and every
suspension raises and no stop lowers, each day's reminder mark and check-in version, the
day's check-in record, each save's key with a digest of the answers its card held, the one
row a save wrote with the two statuses that stood after it and whether it keeps its homework on that
day's list, the last sends and their answers, and the time before which her sign-ins have
ended, which only a trial copy sets or reads, and the restore counter. Every table's name
starts ``check_in_``, and nothing here reads or writes any other table.

The restore counter is how a database put back from a backup is found. It rises by one in
the transaction of every enrollment, every removal of the device and every reminder kept
before its hand-over, and a suspension sets it. The same number is kept beside the database
in the file ``check-in.mark``, written after the commit, once a start has run
``CheckInStore.restore_check``; a store whose check never ran writes no file. A restore
removes that file before it copies a database into place, and no backup holds it, so the
next start's check finds a database with no mark, or one behind its mark, and suspends:
the device is removed, the enrollment version rises, the household's day is marked
reminded, and the counter is set.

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
import os
import re
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final

from blossom.clock import Clock, require_aware
from blossom.stores.paths import refuse_unsafe_path

KEPT_DAYS: Final = 7
"""How many days back a day's marks, its check-in record, its saves and their rows are kept:
a row for a day is removed once the household's day is more than this many days past it."""
SENDS_KEPT: Final = 20
"""How many sends are kept, the newest."""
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
        expires_at TEXT NOT NULL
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
        counter INTEGER NOT NULL
    )
    """,
)
"""The store's tables, each made at open when it is not there."""
OWNER_COLUMN: Final = "ALTER TABLE check_in_days ADD COLUMN reminded_by INTEGER"
"""What a days table made without the mark's owner gains at open: the column, last, empty in
every row, so each mark it holds names no send and no refusal clears it."""
SIGNING_KEY: Final = "push"
"""The name the one signing key is kept under."""
MARK_NAME: Final = "check-in.mark"
"""The file beside the database that holds the restore counter as of the last write."""
MARK_TEMPORARY: Final = "check-in.mark.tmp"
"""The file a mark is written to, in the same folder, before it takes the mark's name. One
left behind by a write that stopped is never read and is written over by the next."""
MARK_FORM: Final = re.compile(rb"(?:0|[1-9][0-9]{0,17})\n")
"""The exact form of a mark: the counter in ASCII decimal digits, at most eighteen, with no
leading zero, then one line end, and nothing else."""
UNREADABLE: Final = -1
"""What ``read_mark`` answers for a mark that is there and is not in its form, or cannot be
read at all. No counter is negative."""
RAISE_COUNTER: Final = (
    "INSERT INTO check_in_restore (slot, counter) VALUES (1, 1) "
    "ON CONFLICT (slot) DO UPDATE SET counter = counter + 1"
)
"""Add one to the restore counter. Its row is made at 1 the first time."""
SET_COUNTER: Final = (
    "INSERT INTO check_in_restore (slot, counter) VALUES (1, ?) "
    "ON CONFLICT (slot) DO UPDATE SET counter = excluded.counter"
)
"""Set the restore counter to the number handed in."""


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


class RestoreCheck(StrEnum):
    """What a start's restore check found and did, one member for each row of its rule."""

    FIRST_START = "first start"
    """No mark, and the database held no check-in table before this open: the mark was
    written and nothing else changed."""
    UNCHANGED = "unchanged"
    """The mark and the database hold the same counter: nothing was changed."""
    MARK_WRITTEN = "mark written"
    """The database is ahead of its mark, as after a stop between a commit and the write
    of the mark: the mark was written and nothing else changed."""
    NO_MARK = "restored: no mark"
    """No mark beside a database that already held check-in tables: suspended."""
    MARK_UNREADABLE = "restored: mark unreadable"
    """A mark that is not in its form or cannot be read: suspended."""
    BEHIND = "restored: behind the mark"
    """The database's counter is behind its mark: suspended."""


SUSPENDED: Final = frozenset(
    {RestoreCheck.NO_MARK, RestoreCheck.MARK_UNREADABLE, RestoreCheck.BEHIND}
)
"""The results of a restore check that suspended: the device removed, the day marked."""


def read_mark(folder: Path) -> int | None:
    """The counter the mark file in ``folder`` holds; ``None`` when there is no such file;
    ``UNREADABLE`` when something is there and is not exactly a mark, a directory and a
    file that may not be read among them."""
    try:
        text = (folder / MARK_NAME).read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return UNREADABLE
    return int(text) if MARK_FORM.fullmatch(text) else UNREADABLE


def write_mark(folder: Path, counter: int) -> None:
    """Write the mark file in ``folder`` whole or not at all: the counter goes to a
    temporary file in the same folder, which is flushed to the disk and then renamed over
    the mark. A failure raises ``OSError`` and leaves the mark that was there."""
    temporary = folder / MARK_TEMPORARY
    with temporary.open("wb") as file:
        file.write(f"{counter}\n".encode("ascii"))
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, folder / MARK_NAME)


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
        "on that day's list, for seven days, the newest twenty "
        "sends, and the one enrolled device until she stops reminders or enrolls another. "
        "Nothing kept holds an assignment's words, a note or an answer."
    )

    def __init__(self, connection: sqlite3.Connection, clock: Clock) -> None:
        self._connection = connection
        self._connection.row_factory = sqlite3.Row
        self._clock = clock
        self._lock = threading.Lock()
        self._refreshes: list[tuple[str | None, datetime]] = []
        self._drop = False
        self._mark_folder: Path | None = None
        self._raised: int | None = None
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            self._tables_were_there = (
                self._connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name LIKE 'check!_in!_%' ESCAPE '!' LIMIT 1"
                ).fetchone()
                is not None
            )
            for table in TABLES:
                self._connection.execute(table)
            columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(check_in_days)")
            }
            if "reminded_by" not in columns:
                self._connection.execute(OWNER_COLUMN)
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

    def close(self) -> None:
        """Close the underlying connection."""
        with self._lock:
            self._connection.close()

    def _write[T](self, work: Callable[[], T]) -> T:
        """Run ``work`` as one transaction that reserves the writer first; whatever it raises
        is rolled back whole. When the transaction changed the restore counter, or asked for
        its mark to be written, the mark is written after the commit, before the next
        writer starts, if a restore check has named its folder. A mark that cannot be
        written is left behind the database, which the next start's check repairs."""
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
            if raised is not None and self._mark_folder is not None:
                with contextlib.suppress(OSError):
                    write_mark(self._mark_folder, raised)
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
        mark written after its commit."""
        self._connection.execute(RAISE_COUNTER)
        self._raised = self._counter()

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

    def restore_check(self, folder: Path, day: date, now: datetime) -> RestoreCheck:
        """Compare the restore counter with the mark file in ``folder``, the folder of the
        database, and act on what is found, in one transaction. A start calls it once, on
        the store it just opened, before anything is served or sent. ``day`` is the
        household's day and ``now`` the time, both handed in.

        With no mark, when the database held no check-in table before this store opened
        it, the start is the first and the mark is written. With no mark beside tables that
        were there, with a mark that cannot be read, and with a counter behind the mark,
        the database was restored or copied, and the check suspends: the enrolled device,
        if any, is removed by the statement the "Turn off reminders" press runs, the
        enrollment version rises by one, with or without a device, so a request the phone
        made against the enrollment before it is refused, ``day`` is marked reminded with
        no send as the mark's owner, so no reminder is handed over that day, to a device
        enrolled later either, and the counter is set one above the larger of the two,
        whatever the version's rise added to it. Equal counters change nothing. A counter
        ahead of the mark has the mark written. Every mark is written after the commit; one
        that cannot be written is left for the next start, which repairs a mark behind the
        database and suspends again where it finds none or one it cannot read.

        From this call on, every write of this store that raises the counter writes the
        mark in ``folder`` after its commit. Nothing is logged here: the result says what
        was found, and ``SUSPENDED`` holds the three that suspended."""
        marked_at = kept_time(now)

        def work() -> RestoreCheck:
            self._mark_folder = folder
            mark = read_mark(folder)
            counter = self._counter()
            if mark is None and not self._tables_were_there:
                self._raised = counter
                return RestoreCheck.FIRST_START
            if mark is not None and mark != UNREADABLE and counter >= mark:
                if counter == mark:
                    return RestoreCheck.UNCHANGED
                self._raised = counter
                return RestoreCheck.MARK_WRITTEN
            self._remove(None)
            self._advance()
            self._connection.execute(
                "INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),)
            )
            self._connection.execute(
                "UPDATE check_in_days SET reminded_at=COALESCE(reminded_at, ?), "
                "reminded_by=NULL WHERE day=?",
                (marked_at, day.isoformat()),
            )
            self._raised = max(counter, 0 if mark is None else mark) + 1
            self._connection.execute(SET_COUNTER, (self._raised,))
            if mark is None:
                return RestoreCheck.NO_MARK
            return RestoreCheck.MARK_UNREADABLE if mark == UNREADABLE else RestoreCheck.BEHIND

        return self._write(work)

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

    def enrollment(self) -> int:
        """The enrollment version: 0 before any enrollment that kept a device, and one more
        after each and after each suspension by a restore check. A stop leaves it as it is,
        so no version is ever used twice."""
        with self._lock:
            return self._version()

    def stop_at(self, device_id: str, version: int) -> bool:
        """Remove the enrolled device only if it is the one named and ``version`` is the
        current enrollment version, both read in the transaction that removes it. False,
        with nothing removed, otherwise."""

        def work() -> bool:
            if self._version() != version:
                return False
            return self._stop(device_id)

        return self._write(work)

    def _version(self) -> int:
        """The enrollment version as its one row holds it, 0 when the row is not there."""
        row = self._connection.execute("SELECT version FROM check_in_enrollment").fetchone()
        return 0 if row is None else int(row["version"])

    def _advance(self) -> None:
        """Add one to the enrollment version inside the caller's transaction. The row is
        made at 1 the first time and never removed. The restore counter rises with it."""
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

    def _record_send(self, kind: str, via: str, now: datetime, expires_at: datetime) -> int:
        """The statements that keep one send, inside the caller's transaction; its id. The
        oldest sends of the same kind leave, and no send of another kind does: a test
        message never takes a reminder's place among the sends kept, nor a reminder a
        test's."""
        self._connection.execute(
            "INSERT INTO check_in_sends (sent_at, kind, via, answer, reason, expires_at) "
            "VALUES (?, ?, ?, ?, NULL, ?)",
            (kept_time(now), kind, via, UNKNOWN, kept_time(expires_at)),
        )
        made = self._connection.execute("SELECT MAX(send_id) FROM check_in_sends").fetchone()
        self._connection.execute(
            "DELETE FROM check_in_sends WHERE kind=? AND send_id NOT IN "
            "(SELECT send_id FROM check_in_sends WHERE kind=? ORDER BY send_id DESC LIMIT ?)",
            (kind, kind, SENDS_KEPT),
        )
        return int(made[0])

    def begin_send(
        self, kind: str, via: str, now: datetime, expires_at: datetime, *, day: date | None
    ) -> int:
        """Keep one send before it is handed over, with what holds off a second, in one
        transaction, and return the send's id. A reminder names its ``day``, which is
        marked reminded at ``now``, with this send as the mark's owner, unless it already
        is marked; a test names none, and ``now`` is kept as when the enrolled device was
        last sent a test. A failure keeps none of it."""

        def work() -> int:
            send_id = self._record_send(kind, via, now, expires_at)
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
        unmark: date | None,
        gone: str | None,
    ) -> None:
        """Keep what came back for one send and what follows from it, in one transaction:
        the outcome and the push service's reason; the reminder mark of ``unmark`` taken
        back, for a reminder that was refused, only when the day's own row names this send
        as the mark's owner, so a mark another send set, or one that names no send, is kept;
        and the enrolled device removed if it is still the one ``gone`` names, for a
        subscription the push service says is gone. A failure keeps none of it, so the send
        stays as it was kept before the hand-over."""

        def work() -> None:
            self._connection.execute(
                "UPDATE check_in_sends SET answer=?, reason=? WHERE send_id=?",
                (outcome, reason, send_id),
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

    def sends(self) -> list[Send]:
        """The newest ``SENDS_KEPT`` sends of any kind, newest first."""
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
    )
