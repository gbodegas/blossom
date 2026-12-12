# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""What the homework check-in trial keeps, in tables of its own.

The trial runs on a sample week with ``BLOSSOM_CHECK_IN_TRIAL`` on, and only then is this
store opened, on the sample's database file. It keeps the key reminders are signed with, the
one device she enrolled, the rows she reviewed each day, each day's reminder and completion,
the last sends and their answers, and the time before which her sign-ins have ended. Every
table's name starts ``check_in_``, and nothing here reads or writes any other table: a
review is an acknowledgment kept beside her reports, never a report of hers.

An acknowledgment names a day, an assignment and the report whose words stood when she
reviewed it, with the empty text for work she has never reported. Acknowledgments are only
added: a second review the same day adds what is new, and the same rows sent twice add
nothing. Acknowledgments and days are kept for seven days.

Times are handed in by the caller as aware datetimes and kept as ISO text in UTC; days are
the household's, handed in as dates. Which devices asked for the check-in's status, and the
switch that drops one response, are held in memory and are empty at every start.
"""

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

from blossom.clock import Clock, require_aware
from blossom.stores.paths import refuse_unsafe_path

KEPT_DAYS: Final = 7
"""How many days back an acknowledgment or a day's marks are kept: a row for a day is
removed once the household's day is more than this many days past it."""
SENDS_KEPT: Final = 20
"""How many sends are kept, the newest."""
REFRESHES_KEPT: Final = 8
"""How many status refreshes are remembered, the newest."""
TEST_EVERY: Final = timedelta(minutes=1)
"""The least time between two test messages."""
UNKNOWN: Final = "unknown"
"""A send's answer before the push service has given one, and when it never does."""
NEVER_REPORTED: Final = ""
"""What an acknowledgment holds in place of a report id for work she has never reported."""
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
    CREATE TABLE IF NOT EXISTS check_in_acknowledgments (
        day TEXT NOT NULL,
        assignment_id TEXT NOT NULL,
        report_id TEXT NOT NULL,
        acknowledged_at TEXT NOT NULL,
        PRIMARY KEY (day, assignment_id, report_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS check_in_days (
        day TEXT PRIMARY KEY,
        reminded_at TEXT,
        completed_at TEXT,
        listed TEXT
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
)
"""The store's tables, each made at open when it is not there."""
SIGNING_KEY: Final = "push"
"""The name the one signing key is kept under."""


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


@dataclass(frozen=True)
class DayRecord:
    """What is kept about one household day's check-in."""

    reminded_at: datetime | None = None
    """When the day's reminder was sent, or ``None`` when none has been."""
    completed_at: datetime | None = None
    """When the day's check-in was first found complete, or ``None``."""
    listed_at_completion: frozenset[str] | None = None
    """The ids of the assignments on the list when it was completed, or ``None``."""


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


def device_id_of(endpoint: str) -> str:
    """The id of the device a push endpoint belongs to: the endpoint's SHA-256, in hex."""
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def kept_time(moment: datetime) -> str:
    """An aware time as the tables keep it: ISO text in UTC."""
    return require_aware(moment, "a check-in time").astimezone(UTC).isoformat()


def read_time(text: object) -> datetime | None:
    """A time read back from a table, or ``None`` where none is kept."""
    return None if text is None else datetime.fromisoformat(str(text))


class CheckInStore:
    """SQLite-backed check-in state on a connection of its own, shared across threads behind
    a lock. Every write is one transaction."""

    name = "check_in"
    retention_policy = (
        "Keep each day's acknowledgments, reminder mark and completion for seven days, the "
        "newest twenty sends, and the one enrolled device until she stops reminders or "
        "enrolls another. Nothing kept holds an assignment's words."
    )

    def __init__(self, connection: sqlite3.Connection, clock: Clock) -> None:
        self._connection = connection
        self._connection.row_factory = sqlite3.Row
        self._clock = clock
        self._lock = threading.Lock()
        self._refreshes: list[tuple[str | None, datetime]] = []
        self._drop = False
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            for table in TABLES:
                self._connection.execute(table)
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
        is rolled back whole."""
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                result = work()
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        return result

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
            enrolled_at=datetime.fromisoformat(str(row["enrolled_at"])),
            last_test_at=read_time(row["last_test_at"]),
        )

    def enroll(self, endpoint: str, p256dh: str, auth: str, now: datetime) -> Device:
        """Keep this device as the one enrolled, in place of any other."""
        device = Device(device_id_of(endpoint), endpoint, p256dh, auth, now, None)

        def work() -> None:
            self._connection.execute("DELETE FROM check_in_device")
            self._connection.execute(
                "INSERT INTO check_in_device VALUES (1, ?, ?, ?, ?, ?, NULL)",
                (device.device_id, endpoint, p256dh, auth, kept_time(now)),
            )

        self._write(work)
        return device

    def stop(self) -> bool:
        """Remove the enrolled device. False when there was none."""
        return self._write(
            lambda: self._connection.execute("DELETE FROM check_in_device").rowcount > 0
        )

    def stop_if(self, device_id: str) -> bool:
        """Remove the enrolled device only if it is still the one named. False otherwise."""
        return self._write(
            lambda: (
                self._connection.execute(
                    "DELETE FROM check_in_device WHERE device_id=?", (device_id,)
                ).rowcount
                > 0
            )
        )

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

    def acknowledge(self, day: date, rows: Iterable[tuple[str, str | None]], now: datetime) -> int:
        """Add the rows she reviewed on ``day``, each an assignment id and the id of the report
        that stood, ``None`` for never reported. Returns how many were not already kept. No
        acknowledgment is removed or rewritten, but those older than ``day`` keeps are swept."""
        given = [(name, NEVER_REPORTED if report is None else report) for name, report in rows]
        when = kept_time(now)

        def work() -> int:
            self._sweep(day)
            return sum(
                self._connection.execute(
                    "INSERT OR IGNORE INTO check_in_acknowledgments VALUES (?, ?, ?, ?)",
                    (day.isoformat(), name, report, when),
                ).rowcount
                for name, report in given
            )

        return self._write(work)

    def acknowledged(self, day: date) -> frozenset[tuple[str, str | None]]:
        """Every row acknowledged on ``day``: the assignment's id and the id of the report
        that stood, ``None`` for never reported."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT assignment_id, report_id FROM check_in_acknowledgments WHERE day=?",
                (day.isoformat(),),
            ).fetchall()
        return frozenset(
            (
                str(row["assignment_id"]),
                None if row["report_id"] == NEVER_REPORTED else str(row["report_id"]),
            )
            for row in rows
        )

    def clear_day(self, day: date) -> None:
        """Remove one day's acknowledgments, its reminder mark and its completion: the
        trial page's press, never hers."""

        def work() -> None:
            self._connection.execute(
                "DELETE FROM check_in_acknowledgments WHERE day=?", (day.isoformat(),)
            )
            self._connection.execute("DELETE FROM check_in_days WHERE day=?", (day.isoformat(),))

        self._write(work)

    def day(self, day: date) -> DayRecord:
        """What is kept about ``day``; a day with nothing kept reads as blank."""
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM check_in_days WHERE day=?", (day.isoformat(),)
            ).fetchone()
        if row is None:
            return DayRecord()
        listed = row["listed"]
        return DayRecord(
            reminded_at=read_time(row["reminded_at"]),
            completed_at=read_time(row["completed_at"]),
            listed_at_completion=(
                None if listed is None else frozenset(str(name) for name in json.loads(listed))
            ),
        )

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
        """Take back the reminder mark of ``day``, for a reminder the push service refused."""
        self._write(
            lambda: self._connection.execute(
                "UPDATE check_in_days SET reminded_at=NULL WHERE day=?", (day.isoformat(),)
            )
        )

    def mark_completed(self, day: date, now: datetime, listed: Iterable[str]) -> bool:
        """Mark ``day`` completed at ``now``, with the ids on the list at that moment. Only
        the first call for a day writes; a later one changes nothing and returns False."""
        names = json.dumps(sorted(set(listed)))

        def work() -> bool:
            self._connection.execute(
                "INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),)
            )
            return (
                self._connection.execute(
                    "UPDATE check_in_days SET completed_at=?, listed=? "
                    "WHERE day=? AND completed_at IS NULL",
                    (kept_time(now), names, day.isoformat()),
                ).rowcount
                > 0
            )

        return self._write(work)

    def record_send(self, kind: str, via: str, now: datetime, expires_at: datetime) -> int:
        """Keep one send and what carries it, its answer ``unknown`` until one is recorded,
        and return its id. Only the newest ``SENDS_KEPT`` stay."""

        def work() -> int:
            self._connection.execute(
                "INSERT INTO check_in_sends (sent_at, kind, via, answer, reason, expires_at) "
                "VALUES (?, ?, ?, ?, NULL, ?)",
                (kept_time(now), kind, via, UNKNOWN, kept_time(expires_at)),
            )
            made = self._connection.execute("SELECT MAX(send_id) FROM check_in_sends").fetchone()
            self._connection.execute(
                "DELETE FROM check_in_sends WHERE send_id NOT IN "
                "(SELECT send_id FROM check_in_sends ORDER BY send_id DESC LIMIT ?)",
                (SENDS_KEPT,),
            )
            return int(made[0])

        return self._write(work)

    def record_answer(self, send_id: int, outcome: str, reason: str | None) -> None:
        """Keep what came back for one send: the outcome, and the push service's reason."""
        self._write(
            lambda: self._connection.execute(
                "UPDATE check_in_sends SET answer=?, reason=? WHERE send_id=?",
                (outcome, reason, send_id),
            )
        )

    def sends(self) -> list[Send]:
        """The sends kept, newest first."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM check_in_sends ORDER BY send_id DESC LIMIT ?", (SENDS_KEPT,)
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
        """Arm the switch that drops the response to her next review press, once."""
        with self._lock:
            self._drop = True

    def take_drop(self) -> bool:
        """Whether the switch was armed; reading it disarms it, so it is True once."""
        with self._lock:
            armed, self._drop = self._drop, False
        return armed

    def sweep(self, today: date) -> None:
        """Remove every acknowledgment and day more than ``KEPT_DAYS`` days before ``today``."""
        self._write(lambda: self._sweep(today))

    def _sweep(self, today: date) -> None:
        """The sweep's two statements, inside the caller's transaction."""
        oldest = (today - timedelta(days=KEPT_DAYS)).isoformat()
        self._connection.execute("DELETE FROM check_in_acknowledgments WHERE day < ?", (oldest,))
        self._connection.execute("DELETE FROM check_in_days WHERE day < ?", (oldest,))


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
