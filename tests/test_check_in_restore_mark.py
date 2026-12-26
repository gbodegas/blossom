# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of the one transition a start with the check-in on runs before anything reads
the check-in store.

The store keeps a counter in a table of its own and, beside the database, in the file
``check-in.mark``. These tests pin, on temporary databases and with no application: each
row of the transition by the database and the mark it finds, with what it commits, the
mark it leaves and what it reports; a first initialization; each refusal, with nothing
written; a failure at each step of the mark write, at the commit and at the rollback,
with the files that are left and what the next start does from them; a draw and a day
that fail; the counters near their limits; a mark behind its database; that the day a
suspension holds is read as reminded by the store calls a send makes; and which writes
raise the counter and write the mark.
"""

import os
import pathlib
import shutil
import sqlite3
import stat
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import ClassVar, Final

import pytest

from blossom.stores import check_in, paths
from blossom.stores.check_in import CheckInStore, Enrolled
from blossom.stores.paths import MARK_NAME, flush_to_disk, write_mark_durably
from tests.support import fixture_clock

DAY: Final = date(2026, 12, 14)
"""A Monday: the household's day at every start here."""
NOW: Final = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
"""When every start here happens."""
LATER: Final = NOW + timedelta(hours=7)
"""A time later the same household day, when a reminder would be handed over."""
PHONE: Final = "https://web.push.apple.com/MadeUpRestoreMarkSentinel"
OTHER_PHONE: Final = "https://web.push.apple.com/MadeUpSecondRestoreMarkSentinel"
"""Two made-up addresses. Nothing is ever sent to either."""
DATABASE: Final = "blossom.sqlite3"
TEMPORARY: Final = "check-in.mark.tmp"
"""The file a mark is written to before it takes the mark's name."""


def opened(folder: pathlib.Path) -> CheckInStore:
    """The check-in store on the folder's database, opened with no check as the trial
    opens it."""
    return CheckInStore.open(folder / DATABASE, fixture_clock(NOW))


def enrolled(store: CheckInStore, endpoint: str = PHONE) -> str:
    """Enroll a made-up device and return its id."""
    came_to = store.enroll(endpoint, "key", "auth", NOW, replace=True)
    assert came_to.result in {Enrolled.ENROLLED, Enrolled.REPLACED}
    return came_to.device.device_id


def mark_bytes(folder: pathlib.Path) -> bytes | None:
    """The mark file's bytes, or ``None`` when there is no such file."""
    file = folder / MARK_NAME
    return file.read_bytes() if file.is_file() else None


def day_row(folder: pathlib.Path) -> tuple[object, ...] | None:
    """The reminder mark of ``DAY`` and its owner, read through a connection of its own."""
    with sqlite3.connect(folder / DATABASE) as raw:
        found: tuple[object, ...] | None = raw.execute(
            "SELECT reminded_at, reminded_by FROM check_in_days WHERE day=?", (DAY.isoformat(),)
        ).fetchone()
    raw.close()
    return found


def assert_suspended(store: CheckInStore, folder: pathlib.Path, counter: int) -> None:
    """No device, the day reminded at the start's time with no owner, the counter as named."""
    assert store.device() is None
    assert day_row(folder) == (check_in.kept_time(NOW), None)
    assert store.day(DAY).reminded_at == NOW
    assert store.counter() == counter


def assert_no_reminder_that_day(store: CheckInStore, folder: pathlib.Path) -> None:
    """The store calls a send makes leave the day's mark as the suspension set it, so the
    rule a send applies reads the day as reminded, with a device enrolled later too."""
    enrolled(store, OTHER_PHONE)
    assert store.day(DAY).reminded_at == NOW
    assert store.mark_reminded(DAY, LATER) is False
    store.begin_send("reminder", "simulated", LATER, LATER + timedelta(minutes=30), day=DAY)
    assert day_row(folder) == (check_in.kept_time(NOW), None)


@pytest.mark.parametrize("device", [True, False], ids=["a device", "no device"])
def test_the_day_a_suspension_holds_is_read_as_reminded_by_the_calls_a_send_makes(
    tmp_path: pathlib.Path, *, device: bool
) -> None:
    """With a device enrolled and with none, a suspension marks its day with no owner,
    and a device enrolled afterward gets no reminder kept for that day."""
    household(tmp_path, "settled", 5)
    if not device:
        stored(tmp_path, "DELETE FROM check_in_device")

    store, state, _ = checked(tmp_path)

    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, DRAWN)
    assert_suspended(store, tmp_path, 6)
    assert store.enrollment() == BASE
    assert mark_bytes(tmp_path) == number(6)
    assert_no_reminder_that_day(store, tmp_path)
    store.close()


def test_a_suspension_takes_the_owner_from_a_mark_the_day_already_had(
    tmp_path: pathlib.Path,
) -> None:
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(number(5))
    store, _, _ = checked(tmp_path)
    earlier = NOW - timedelta(hours=1)
    send_id = store.begin_send("reminder", "simulated", earlier, NOW, day=DAY)
    store.close()
    assert day_row(tmp_path) == (check_in.kept_time(earlier), send_id)
    (tmp_path / MARK_NAME).unlink()

    store, state, _ = checked(tmp_path)
    store.keep_answer(send_id, "refused", None, unmark=DAY, gone=None)

    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, DRAWN)
    assert day_row(tmp_path) == (check_in.kept_time(earlier), None)
    store.close()


def test_a_suspension_refuses_a_stop_pressed_against_the_enrollment_before_it(
    tmp_path: pathlib.Path,
) -> None:
    """The suspension sets the enrollment version to a drawn base, so a Stop naming the
    version before it, or any number near that one, removes nothing."""
    household(tmp_path, "settled", 5, 3)
    store, _, _ = checked(tmp_path)
    device = enrolled(store, OTHER_PHONE)

    assert store.enrollment() == BASE + 1
    assert store.stop_at(device, 3) is False
    assert store.stop_at(device, 4) is False
    assert store.stop_at(device, BASE) is False
    assert store.device() is not None
    store.close()


def test_the_counter_rises_by_one_with_each_enrollment_stop_and_reminder(
    tmp_path: pathlib.Path,
) -> None:
    store, _, _ = checked(tmp_path)
    seen: list[tuple[int, bytes | None]] = []

    def after(write: Callable[[], object]) -> None:
        write()
        seen.append((store.counter(), mark_bytes(tmp_path)))

    after(lambda: store.enroll(PHONE, "key", "auth", NOW, replace=False))
    after(lambda: store.enroll(PHONE, "key", "auth", NOW, replace=False))
    after(lambda: store.enroll(OTHER_PHONE, "key", "auth", NOW, replace=False))
    after(lambda: store.enroll(OTHER_PHONE, "key", "auth", NOW, replace=True))
    after(store.stop)
    after(store.stop)
    first = enrolled(store)
    after(lambda: store.stop_if("not the device"))
    after(lambda: store.stop_if(first))
    second = enrolled(store)
    after(lambda: store.stop_at(second, (store.enrollment() or 0) - 1))
    after(lambda: store.stop_at(second, store.enrollment() or 0))
    third = enrolled(store)
    after(lambda: store.begin_send("test", "simulated", NOW, LATER, day=None))
    sent: list[int] = []
    after(lambda: sent.append(store.begin_send("reminder", "simulated", NOW, LATER, day=DAY)))
    after(lambda: store.keep_answer(sent[0], "refused", None, unmark=DAY, gone=None))
    after(lambda: store.keep_answer(sent[0], "refused", None, unmark=None, gone=third))
    after(lambda: store.keep_answer(sent[0], "refused", None, unmark=None, gone=third))
    after(lambda: store.mark_reminded(DAY, NOW))
    after(lambda: store.sweep(DAY))
    store.close()

    counters = [counter for counter, _ in seen]
    assert counters == [1, 2, 2, 3, 4, 4, 5, 6, 7, 8, 9, 10, 10, 11, 11, 11, 11]
    assert [kept for _, kept in seen] == [f"{counter}\n".encode() for counter in counters]


def test_a_store_opened_with_no_check_writes_no_mark(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    enrolled(store)
    store.stop()

    assert store.counter() == 2
    assert sorted(file.name for file in tmp_path.iterdir()) == [DATABASE]
    store.close()


LAST: Final = 9_223_372_036_854_775_807
FULL: Final = LAST - 4_294_967_296
TRUSTED: Final = LAST - 8_589_934_592
VMAX: Final = 9_007_199_254_740_991
"""The counter's last value, where its growth stops, where a mark's number stops being
used, and the enrollment version's bound, written out so a changed constant fails here."""
BASE: Final = 2**40 + 17
"""The enrollment base every draw here returns."""
SIGNALED: Final = "0123456789abcdef0123456789abcdef"
"""The event identifier a signal here carries."""
DRAWN: Final = "fedcba9876543210fedcba9876543210"
"""The event identifier every draw here returns."""
SIGNAL: Final = b"restored " + SIGNALED.encode() + b"\n"
SHORT_SIGNAL: Final = b"restored\n"
MISSING: Final = "missing"
"""A stored value that is not there: the row removed."""


def test_the_range_constants_are_the_stated_numbers() -> None:
    assert (check_in.LAST, check_in.FULL, check_in.TRUSTED, check_in.VMAX) == (
        LAST,
        FULL,
        TRUSTED,
        VMAX,
    )


class Sampled:
    """The day and instant a checked open is handed, counting each reading and noting
    whether the database's writer was held by someone when it was read."""

    def __init__(self, database: pathlib.Path) -> None:
        self.database = database
        self.reserved: list[bool] = []

    def __call__(self) -> tuple[date, datetime]:
        probe = sqlite3.connect(self.database, timeout=0, isolation_level=None)
        try:
            probe.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            self.reserved.append(True)
        else:
            probe.execute("ROLLBACK")
            self.reserved.append(False)
        finally:
            probe.close()
        return DAY, NOW


def no_draw() -> str:
    """An event draw that must not be made."""
    raise AssertionError


def checked(
    folder: pathlib.Path, *, event: Callable[[], str] = lambda: DRAWN
) -> tuple[CheckInStore, object, Sampled]:
    """One start with the check-in on: the store opened through its transition. The
    clock it is handed reads a day later than the sample, as it would when the sample is
    taken just before midnight and the commit lands after it."""
    sampled = Sampled(folder / DATABASE)
    store, state = check_in.CheckInStore.open_checked(
        folder / DATABASE,
        fixture_clock(NOW + timedelta(days=1)),
        sample=sampled,
        draw=lambda: BASE,
        event_id=event,
    )
    return store, state, sampled


def stored(folder: pathlib.Path, statement: str, *values: object) -> None:
    """Run one statement on the folder's database through a connection of its own."""
    raw = sqlite3.connect(folder / DATABASE, isolation_level=None)
    raw.execute(statement, values)
    raw.close()


def dump(folder: pathlib.Path) -> list[str]:
    """Every table and row of the folder's database, as statements."""
    raw = sqlite3.connect(folder / DATABASE)
    lines = list(raw.iterdump())
    raw.close()
    return lines


def household(folder: pathlib.Path, kind: str, counter: object = 5, version: object = 3) -> None:
    """A database of one kind with an enrolled device, closed, and no mark beside it.
    ``none``: no file. ``homework``: a table that is not the check-in's. ``unsettled``:
    check-in tables as the trial's open makes them. ``settled``: as a first start with the
    check-in on leaves them. The stored counter and enrollment version are then set as
    SQLite values, or their rows removed for ``MISSING``."""
    if kind == "none":
        return
    if kind == "homework":
        stored(folder, "CREATE TABLE homework (title TEXT)")
        stored(folder, "INSERT INTO homework VALUES ('made up')")
        return
    if kind == "unsettled":
        store = opened(folder)
    else:
        store, _, _ = checked(folder)
    enrolled(store)
    store.close()
    (folder / MARK_NAME).unlink(missing_ok=True)
    if counter == MISSING:
        stored(folder, "DELETE FROM check_in_restore")
    else:
        stored(folder, "UPDATE check_in_restore SET counter=?", counter)
    if version == MISSING:
        stored(folder, "DELETE FROM check_in_enrollment")
    else:
        stored(folder, "UPDATE check_in_enrollment SET version=?", version)


def receipt(folder: pathlib.Path) -> tuple[object, ...] | None:
    """The settled flag and the receipt as the restore row holds them."""
    raw = sqlite3.connect(folder / DATABASE)
    found: tuple[object, ...] | None = raw.execute(
        "SELECT settled, suspended_day, suspended_event FROM check_in_restore"
    ).fetchone()
    raw.close()
    return found


def number(value: int) -> bytes:
    """A counter in the mark's form."""
    return b"%d\n" % value


SUSPENDED_ROWS: Final[list[tuple[str, str, object, object, bytes | None, int, str]]] = [
    ("6 signal", "homework", 5, 3, SIGNAL, 1, SIGNALED),
    ("6 short signal", "homework", 5, 3, SHORT_SIGNAL, 1, DRAWN),
    ("6 trusted mark", "homework", 5, 3, number(7), 8, DRAWN),
    ("6 last trusted mark", "homework", 5, 3, number(TRUSTED - 1), TRUSTED, DRAWN),
    ("6 mark beyond", "homework", 5, 3, number(TRUSTED), 1, DRAWN),
    ("6 malformed", "homework", 5, 3, b"not a mark", 1, DRAWN),
    ("7 no mark", "unsettled", 5, 3, None, 6, DRAWN),
    ("7 no counter row", "unsettled", MISSING, MISSING, None, 1, DRAWN),
    ("7 signal", "unsettled", 5, 3, SIGNAL, 6, SIGNALED),
    ("7 higher mark", "unsettled", 5, 3, number(7), 8, DRAWN),
    ("7 lower mark", "unsettled", 5, 3, number(3), 6, DRAWN),
    ("7 equal mark", "unsettled", 5, 3, number(5), 6, DRAWN),
    ("7 mark beyond", "unsettled", 5, 3, number(TRUSTED), 6, DRAWN),
    ("7 malformed", "unsettled", 5, 3, b"5", 6, DRAWN),
    ("7 below last", "unsettled", LAST - 1, 3, None, LAST, DRAWN),
    ("8 signal", "settled", 5, 3, SIGNAL, 6, SIGNALED),
    ("8 short signal", "settled", 5, 3, SHORT_SIGNAL, 6, DRAWN),
    ("8 below full", "settled", FULL - 1, 3, SIGNAL, FULL, SIGNALED),
    ("9 no mark", "settled", 5, 3, None, 6, DRAWN),
    ("9 malformed", "settled", 5, 3, b"05\n", 6, DRAWN),
    ("9 mark at trusted", "settled", 5, 3, number(TRUSTED), 6, DRAWN),
    ("9 mark at last", "settled", 5, 3, number(LAST), 6, DRAWN),
    ("9 into the reserve", "settled", FULL, 3, None, FULL + 1, DRAWN),
    ("9 below last", "settled", LAST - 1, 3, None, LAST, DRAWN),
    ("9v text", "settled", 5, "three", number(5), 6, DRAWN),
    ("9v real", "settled", 5, 3.5, number(5), 6, DRAWN),
    ("9v negative", "settled", 5, -1, number(5), 6, DRAWN),
    ("9v above the bound", "settled", 5, VMAX + 1, number(5), 6, DRAWN),
    ("9v no row", "settled", 5, MISSING, number(5), 6, DRAWN),
    ("9v ahead of the mark", "settled", 5, "three", number(3), 6, DRAWN),
    ("9v below last", "settled", LAST - 1, -1, number(LAST - 1), LAST, DRAWN),
    ("10 higher mark", "settled", 5, 3, number(7), 8, DRAWN),
    ("10 last trusted mark", "settled", 5, 3, number(TRUSTED - 1), TRUSTED, DRAWN),
    ("10 invalid version", "settled", 5, "three", number(7), 8, DRAWN),
]
"""Each start that suspends: the row and its case, the database's kind, its stored counter
and enrollment version, the mark's bytes, then the target and the event identifier."""


@pytest.mark.parametrize(
    ("kind", "counter", "version", "mark", "target", "event"),
    [case[1:] for case in SUSPENDED_ROWS],
    ids=[case[0] for case in SUSPENDED_ROWS],
)
def test_a_start_that_suspends_commits_one_whole_suspension_with_its_mark(
    tmp_path: pathlib.Path,
    kind: str,
    counter: object,
    version: object,
    mark: bytes | None,
    target: int,
    event: str,
) -> None:
    """The device removed, the version a drawn base, the sampled day reminded with no
    owner, the counter and the mark at the row's target, the database settled, and the
    receipt holding the day and the event: the signal's identifier where it carries one,
    with no draw made, and a drawn one otherwise. The day is sampled once, with the
    writer reserved."""
    household(tmp_path, kind, counter, version)
    if mark is not None:
        (tmp_path / MARK_NAME).write_bytes(mark)

    store, state, sampled = checked(tmp_path, event=no_draw if event == SIGNALED else lambda: DRAWN)

    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, event)
    assert sampled.reserved == [True]
    assert store.device() is None
    assert store.counter() == target
    assert mark_bytes(tmp_path) == number(target)
    assert not (tmp_path / TEMPORARY).exists()
    assert store.enrollment() == BASE
    assert day_row(tmp_path) == (check_in.kept_time(NOW), None)
    assert store.day(DAY + timedelta(days=1)).reminded_at is None
    assert receipt(tmp_path) == (1, DAY.isoformat(), event)
    assert store.recovery_on_record() == check_in.RecoveryReceipt(DAY, event)
    store.close()

    again, state, sampled = checked(tmp_path, event=no_draw)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert again.counter() == target
    assert again.recovery_on_record() == check_in.RecoveryReceipt(DAY, event)
    again.close()


@pytest.mark.parametrize(
    ("kind", "mark"),
    [("none", None), ("homework", None), ("none", number(0)), ("homework", number(0))],
)
def test_a_first_start_initializes_at_zero_and_holds_no_day(
    tmp_path: pathlib.Path, kind: str, mark: bytes | None
) -> None:
    """With no check-in table and no mark, or the mark of a first start that did not
    commit: the tables, the counter and the mark at 0, a drawn base, the database
    settled, and no device, day or receipt."""
    household(tmp_path, kind)
    if mark is not None:
        (tmp_path / MARK_NAME).write_bytes(mark)

    store, state, sampled = checked(tmp_path, event=no_draw)

    assert state == check_in.StartState(check_in.QUIET_START)
    assert sampled.reserved == [True]
    assert store.counter() == 0
    assert mark_bytes(tmp_path) == number(0)
    assert store.enrollment() == BASE
    assert day_row(tmp_path) is None
    assert receipt(tmp_path) == (1, None, None)
    assert store.recovery_on_record() is None
    store.close()


QUIET: Final[list[tuple[str, object, object, bytes, bytes]]] = [
    ("11 equal", 5, 3, number(5), number(5)),
    ("11 version at its bound", 5, VMAX, number(5), number(5)),
    ("11 at full", FULL, 3, number(FULL), number(FULL)),
    ("11 at last", LAST, 3, number(LAST), number(LAST)),
    ("12 behind", 5, 3, number(3), number(5)),
    ("12 at zero", 5, 3, number(0), number(5)),
    ("12 at last", LAST, 3, number(3), number(LAST)),
]
"""Each settled start that suspends nothing: the stored counter and version, the mark
before, and the mark after."""


@pytest.mark.parametrize(
    ("counter", "version", "mark", "after"),
    [case[1:] for case in QUIET],
    ids=[case[0] for case in QUIET],
)
def test_a_settled_start_with_nothing_since_changes_no_row_and_repairs_a_mark_behind(
    tmp_path: pathlib.Path, counter: int, version: int, mark: bytes, after: bytes
) -> None:
    """Equal counters write nothing anywhere. A database ahead of its mark has the mark
    written and no row changed. The device stays in both."""
    household(tmp_path, "settled", counter, version)
    (tmp_path / MARK_NAME).write_bytes(mark)
    before = dump(tmp_path)

    store, state, sampled = checked(tmp_path, event=no_draw)

    assert state == check_in.StartState(check_in.QUIET_START)
    assert sampled.reserved == [True]
    assert store.device() is not None
    assert store.recovery_on_record() is None
    store.close()
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == after
    assert not (tmp_path / TEMPORARY).exists()


@pytest.mark.parametrize(("mark", "stays"), [(b"5\r\n", False), (b"5\n", True)], ids=["CRLF", "LF"])
def test_a_mark_is_judged_by_its_exact_bytes_where_files_open_as_text(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, mark: bytes, *, stays: bool
) -> None:
    """Windows gives a file opened without ``O_BINARY`` with each CRLF as LF. That is
    modeled where the system has no such flag, and left to the system where it has one. A
    counter that ends in CRLF is no mark there either and suspends once; the same counter
    with its own line end keeps the device."""
    household(tmp_path, "settled", 5, 3)
    (tmp_path / MARK_NAME).write_bytes(mark)
    if not hasattr(os, "O_BINARY"):
        opens_files_as_text(monkeypatch)
    counter = 5 if stays else 6

    store, state, _ = checked(tmp_path)

    suspended = check_in.StartState(check_in.SUSPENDED_START, DAY, DRAWN)
    quiet = check_in.StartState(check_in.QUIET_START)
    assert state == (quiet if stays else suspended)
    assert (store.device() is not None) is stays
    assert store.counter() == counter
    store.close()

    again, state, _ = checked(tmp_path, event=no_draw)
    assert state == quiet
    assert (again.device() is not None) is stays
    assert again.counter() == counter
    again.close()


def opens_files_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give this system an ``O_BINARY``, and read a file opened without it as Windows does."""
    binary = 1 << 30
    as_text: set[int] = set()
    real_open, real_read = os.open, os.read

    def opening(path: str | pathlib.Path, flags: int, mode: int = 0o777) -> int:
        descriptor = real_open(path, flags & ~binary, mode)
        as_text.discard(descriptor)
        if not flags & binary:
            as_text.add(descriptor)
        return descriptor

    def reading(descriptor: int, length: int) -> bytes:
        found = real_read(descriptor, length)
        return found.replace(b"\r\n", b"\n") if descriptor in as_text else found

    monkeypatch.setattr(os, "O_BINARY", binary, raising=False)
    monkeypatch.setattr(os, "open", opening)
    monkeypatch.setattr(os, "read", reading)


REFUSING: Final[list[tuple[str, str, object, bytes | None, str]]] = [
    ("2 text", "settled", "five", None, "counter-unreadable"),
    ("2 real", "settled", 5.5, number(5), "counter-unreadable"),
    ("2 negative", "settled", -1, number(3), "counter-unreadable"),
    ("2 unsettled text", "unsettled", "five", b"not a mark", "counter-unreadable"),
    ("3s text", "settled", "five", SIGNAL, "restore-waiting-on-counter"),
    ("3s at full", "settled", FULL, SIGNAL, "restore-waiting-on-counter"),
    ("3s short signal at last", "settled", LAST, SHORT_SIGNAL, "restore-waiting-on-counter"),
    ("3s unsettled at full", "unsettled", FULL, SIGNAL, "restore-waiting-on-counter"),
    ("3 no mark", "settled", LAST, None, "counter-exhausted"),
    ("3 malformed", "settled", LAST, b"\n", "counter-exhausted"),
    ("3 unsettled", "unsettled", LAST, number(LAST), "counter-exhausted"),
]
"""Each start a stored counter refuses: the row and its case, the database's kind, the
stored counter, the mark's bytes, and the refusal's word."""


@pytest.mark.parametrize(
    ("kind", "counter", "mark", "word"),
    [case[1:] for case in REFUSING],
    ids=[case[0] for case in REFUSING],
)
def test_a_counter_that_cannot_carry_a_suspension_refuses_the_start_with_nothing_written(
    tmp_path: pathlib.Path, kind: str, counter: object, mark: bytes | None, word: str
) -> None:
    """A refusal decided from what was read: dated with the sampled day, no draw made,
    and no row, mark or temporary file written. A signal keeps its bytes."""
    household(tmp_path, kind, counter)
    if mark is not None:
        (tmp_path / MARK_NAME).write_bytes(mark)
    before = dump(tmp_path)
    sampled = Sampled(tmp_path / DATABASE)

    def never() -> int:
        raise AssertionError

    with pytest.raises(check_in.UnsafeCheckInStart) as refused:
        check_in.CheckInStore.open_checked(
            tmp_path / DATABASE,
            fixture_clock(NOW),
            sample=sampled,
            draw=never,
            event_id=no_draw,
        )

    assert (refused.value.kind, refused.value.day, refused.value.detail) == (
        "start refused",
        DAY,
        word,
    )
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__
    assert str(tmp_path) not in str(refused.value)
    assert sampled.reserved == [True]
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == mark
    assert not (tmp_path / TEMPORARY).exists()


@pytest.mark.parametrize(
    ("planted", "word"),
    [("folder", "mark-unsafe"), ("link", "mark-unsafe"), ("temporary link", "mark-unsafe")],
)
def test_a_mark_path_that_is_not_plain_refuses_before_anything_is_opened(
    tmp_path: pathlib.Path, planted: str, word: str
) -> None:
    """Decided before any transaction: no date, no sample, no database file made."""
    other = tmp_path / "other"
    other.write_bytes(b"7\n")
    if planted == "folder":
        (tmp_path / MARK_NAME).mkdir()
    elif planted == "link":
        (tmp_path / MARK_NAME).symlink_to(other)
    else:
        (tmp_path / TEMPORARY).symlink_to(other)
    sampled = Sampled(tmp_path / DATABASE)

    with pytest.raises(check_in.UnsafeCheckInStart) as refused:
        check_in.CheckInStore.open_checked(
            tmp_path / DATABASE,
            fixture_clock(NOW),
            sample=sampled,
            draw=lambda: BASE,
            event_id=no_draw,
        )

    assert (refused.value.kind, refused.value.day, refused.value.detail) == (
        "start refused",
        None,
        word,
    )
    assert sampled.reserved == []
    assert not (tmp_path / DATABASE).exists()
    assert other.read_bytes() == b"7\n"


TUESDAY: Final = DAY + timedelta(days=1)
"""The household day of a start made the day after a failed one."""
ERROR_WORDS: Final = "made-up words of an error that no refusal may repeat"
MARK_STEPS: Final = ("write", "sync", "rename", "sync-folder")
"""The steps of a mark write, each failed in turn."""
COMMIT_FAILS: Final = "the commit fails"
COMMIT_LANDS_THEN_RAISES: Final = "the commit takes effect and then raises"
ROLLBACK_RAISES: Final = "the commit fails and the rollback raises"
ROLLBACK_LEAVES_OPEN: Final = "the commit fails and the rollback returns with it still open"
CANNOT_BE_ASKED: Final = "the commit fails and the connection cannot be asked"
ROLLED_BACK_THEN_NOT_ASKED: Final = "the commit fails and after the rollback it cannot be asked"
ROLLED_BACK_THEN_CLOSED: Final = "the commit fails and the rollback leaves the connection closed"
COMMIT_LANDS_NO_ROLLBACK: Final = "the commit takes effect, raises, and any rollback raises"
COMMIT_LANDS_NOT_ASKED: Final = "the commit takes effect, raises, and it cannot be asked"
"""The nine ways a commit goes wrong here."""
LANDED: Final = (COMMIT_LANDS_THEN_RAISES, COMMIT_LANDS_NO_ROLLBACK, COMMIT_LANDS_NOT_ASKED)
"""Those whose commit took effect before its error. SQLite then has no transaction open,
so a start that asks learns that and has nothing to roll back."""
NOT_COMMITTED: Final = "The check-in recovery did not commit. The mark file is as it was."
MARK_MOVED: Final = (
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
NOT_STARTED: Final = (
    "No check-in recovery was started. The check-in tables and the mark file are as they were."
)
"""The one sentence a refusal carries for what is established at its fault."""


class Faulty(sqlite3.Connection):
    """A connection whose commit goes wrong in the way ``mode`` names, once armed."""

    mode: ClassVar[str] = ""
    rolled_back = False

    def commit(self) -> None:
        if Faulty.mode in LANDED:
            super().commit()
        if Faulty.mode:
            raise sqlite3.OperationalError(ERROR_WORDS)
        super().commit()

    def rollback(self) -> None:
        if Faulty.mode in (ROLLBACK_RAISES, COMMIT_LANDS_NO_ROLLBACK):
            raise sqlite3.OperationalError(ERROR_WORDS)
        if Faulty.mode == ROLLBACK_LEAVES_OPEN:
            return
        super().rollback()
        self.rolled_back = True
        if Faulty.mode == ROLLED_BACK_THEN_CLOSED:
            self.close()

    @property
    def in_transaction(self) -> bool:
        """The connection's own report, or an error where ``mode`` says it cannot be
        asked: at all, or once a real rollback returned."""
        if Faulty.mode in (CANNOT_BE_ASKED, COMMIT_LANDS_NOT_ASKED) or (
            Faulty.mode == ROLLED_BACK_THEN_NOT_ASKED and self.rolled_back
        ):
            raise sqlite3.OperationalError(ERROR_WORDS)
        return super().in_transaction


def refused_start(
    folder: pathlib.Path,
    fault: str,
    *,
    draw: Callable[[], object] = lambda: BASE,
    event: Callable[[], object] = lambda: DRAWN,
    sample: Callable[[], tuple[date, datetime]] = lambda: (DAY, NOW),
) -> tuple[str, date | None, str, str]:
    """One start that a fault refuses: at a step of the mark write, at the commit, or by
    what the callables handed in do. Its kind, day and label, and its whole message, which
    repeats neither the error's words nor the folder."""
    real_write = write_mark_durably
    real_connect = sqlite3.connect

    def failing_write(
        path: pathlib.Path, value: int, *, fault: Callable[[str], None] | None = None
    ) -> None:
        def at(step: str) -> None:
            if fault is not None:
                fault(step)
            if step == at_step:
                raise PermissionError(13, ERROR_WORDS)

        real_write(path, value, fault=at)

    def connect(
        database: pathlib.Path, *, check_same_thread: bool, isolation_level: None
    ) -> sqlite3.Connection:
        return real_connect(
            database,
            check_same_thread=check_same_thread,
            isolation_level=isolation_level,
            factory=Faulty,
        )

    at_step = fault if fault in MARK_STEPS else ""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(check_in, "write_mark_durably", failing_write)
        if fault and not at_step:
            patch.setattr(sqlite3, "connect", connect)
            patch.setattr(Faulty, "mode", fault)
        with pytest.raises(check_in.UnsafeCheckInStart) as refused:
            check_in.CheckInStore.open_checked(
                folder / DATABASE,
                fixture_clock(NOW),
                sample=sample,
                draw=draw,  # type: ignore[arg-type]
                event_id=event,  # type: ignore[arg-type]
            )
    said = str(refused.value)
    assert ERROR_WORDS not in said
    assert str(folder) not in said
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__
    return refused.value.kind, refused.value.day, refused.value.detail, said


ENDED: Final = "ended"
"""In place of a refusal's kind: the process stopped, so nothing was refused or said."""
STOPS_AFTER_RENAME: Final = "the process stops after the rename"
STOPS_AFTER_COMMIT: Final = "the process stops after the commit"
"""The two points where a process that stops leaves files of its own kind."""


def died(folder: pathlib.Path, at: str) -> None:
    """One start whose process stops at ``at``, leaving ``folder`` with the files as that
    instant had them. After the rename: every file is copied once the mark is renamed and
    before the folder is synced, with the transaction open, neither committed nor rolled
    back, and that copy takes the folder's place. After the commit: the files of a start
    that completed, which at this level says nothing."""
    if at == STOPS_AFTER_COMMIT:
        store, _, _ = checked(folder)
        store.close()
        return
    assert at == STOPS_AFTER_RENAME
    real_write = write_mark_durably
    image = folder.with_name(folder.name + " at the stop")

    def stopping_write(
        path: pathlib.Path, value: int, *, fault: Callable[[str], None] | None = None
    ) -> None:
        def at_step(step: str) -> None:
            if fault is not None:
                fault(step)
            if step == "sync-folder":
                shutil.copytree(folder, image)
                raise PermissionError(13, ERROR_WORDS)

        real_write(path, value, fault=at_step)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(check_in, "write_mark_durably", stopping_write)
        with pytest.raises(check_in.UnsafeCheckInStart):
            checked(folder)
    assert (image / f"{DATABASE}-journal").exists(), "the copy was taken with no transaction open"
    shutil.rmtree(folder)
    image.rename(folder)


def started_on_tuesday(folder: pathlib.Path) -> tuple[CheckInStore, object]:
    """The next start, a day later, with nothing failing."""
    store, state = check_in.CheckInStore.open_checked(
        folder / DATABASE,
        fixture_clock(NOW + timedelta(days=1)),
        sample=lambda: (TUESDAY, NOW + timedelta(days=1)),
        draw=lambda: BASE,
        event_id=lambda: DRAWN,
    )
    return store, state


SIGNALED_FAULTS: Final[list[tuple[str, str, str, str, bytes, bool, int, str]]] = [
    ("write", "not completed", "PermissionError", NOT_COMMITTED, SIGNAL, False, 6, SIGNALED),
    ("sync", "not completed", "PermissionError", NOT_COMMITTED, SIGNAL, False, 6, SIGNALED),
    ("rename", "not completed", "PermissionError", NOT_COMMITTED, SIGNAL, False, 6, SIGNALED),
    ("sync-folder", "not completed", "PermissionError", MARK_MOVED, number(6), False, 7, DRAWN),
    ("sync-folder", "not completed", "PermissionError", MARK_MOVED, number(6), True, 6, SIGNALED),
    (COMMIT_FAILS, "not completed", "OperationalError", MARK_MOVED, number(6), False, 7, DRAWN),
    (COMMIT_FAILS, "not completed", "OperationalError", MARK_MOVED, number(6), True, 6, SIGNALED),
    (
        ROLLBACK_RAISES,
        "outcome unknown",
        "OperationalError",
        NOT_ESTABLISHED,
        number(6),
        False,
        7,
        DRAWN,
    ),
    *(
        (fault, "outcome unknown", "OperationalError", NOT_ESTABLISHED, number(6), False, 7, DRAWN)
        for fault in (
            ROLLBACK_LEAVES_OPEN,
            CANNOT_BE_ASKED,
            ROLLED_BACK_THEN_NOT_ASKED,
            ROLLED_BACK_THEN_CLOSED,
        )
    ),
    (STOPS_AFTER_RENAME, ENDED, "", "", number(6), False, 7, DRAWN),
    (STOPS_AFTER_RENAME, ENDED, "", "", number(6), True, 6, SIGNALED),
]
"""A settled database at 5 beside a signal, failed at each point: the fault, the refusal's
kind, label and sentence, the mark's bytes afterward, whether the old whole file is then
put back as a loss of power can, and the next start's target and event identifier. A
process that stops is a case apart from a failure the start catches: nothing is refused
and nothing rolled back by it, and the next start opens the files as the stop left them."""


@pytest.mark.parametrize(
    ("fault", "kind", "label", "sentence", "left", "old_file_back", "target", "event"),
    SIGNALED_FAULTS,
    ids=[f"{case[0]}{', old file back' if case[5] else ''}" for case in SIGNALED_FAULTS],
)
def test_a_signaled_suspension_that_fails_holds_no_day_and_the_next_start_suspends_once(
    tmp_path: pathlib.Path,
    fault: str,
    kind: str,
    label: str,
    sentence: str,
    left: bytes,
    old_file_back: bool,
    target: int,
    event: str,
) -> None:
    """The failed start is refused, dated with its own sampled day, and leaves every row
    as it found it; the mark is the signal, or the new counter once the rename happened.
    The next start reads the files that are there: the signal again with its identifier,
    or the mark ahead of the database with a drawn one. One suspension commits, and it
    holds the day its own attempt sampled, not the failed attempt's. "Did not commit" is
    said only where the rollback is established; a refusal that could not establish it
    says so, and says nothing of what the mark holds."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    before = dump(tmp_path)

    if kind == ENDED:
        died(tmp_path, fault)
    else:
        found = refused_start(tmp_path, fault)
        assert found[:3] == (kind, DAY, label)
        assert sentence in found[3]
        assert ("did not commit" in found[3]) is (kind == "not completed")
        assert ("its new value" in found[3]) is (sentence == MARK_MOVED)
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == left
    assert not (tmp_path / TEMPORARY).exists()
    if old_file_back:
        (tmp_path / MARK_NAME).write_bytes(SIGNAL)

    store, state = started_on_tuesday(tmp_path)

    assert state == check_in.StartState(check_in.SUSPENDED_START, TUESDAY, event)
    assert store.counter() == target
    assert mark_bytes(tmp_path) == number(target)
    assert store.device() is None
    assert store.recovery_on_record() == check_in.RecoveryReceipt(TUESDAY, event)
    assert store.day(DAY).reminded_at is None
    assert store.day(TUESDAY).reminded_at == NOW + timedelta(days=1)
    store.close()
    again, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert again.counter() == target
    again.close()


@pytest.mark.parametrize(
    ("counter", "kind", "detail", "sentence"),
    [
        (5, "outcome unknown", "Error", NOT_ESTABLISHED),
        (FULL, "start refused", "restore-waiting-on-counter", NOT_STARTED),
    ],
    ids=["the draw fails", "the counter is full"],
)
@pytest.mark.parametrize("fault", [ROLLBACK_RAISES, ROLLED_BACK_THEN_NOT_ASKED])
def test_a_rollback_not_established_before_any_write_leaves_the_signal_and_says_no_more(
    tmp_path: pathlib.Path, fault: str, counter: int, kind: str, detail: str, sentence: str
) -> None:
    """The mark was not written yet. A failure there is an unknown outcome that says
    nothing of a new mark. A refusal decided from what was read keeps its own word and
    sentence whatever the rollback after it did, since nothing was written. Every row
    and the signal are as they were once the files are opened again."""
    household(tmp_path, "settled", counter)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    before = dump(tmp_path)

    found = refused_start(tmp_path, fault, draw=raising)

    assert found[:3] == (kind, DAY, detail)
    assert sentence in found[3]
    assert "did not commit" not in found[3]
    assert "its new value" not in found[3]
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == SIGNAL


def test_a_rollback_is_established_only_where_a_transaction_was_open_and_is_ended(
    tmp_path: pathlib.Path,
) -> None:
    """On a real connection with nothing failing: true for an open transaction, whose
    row is gone, and false where none is open."""
    household(tmp_path, "homework")
    before = dump(tmp_path)
    raw = sqlite3.connect(tmp_path / DATABASE, isolation_level=None)
    raw.execute("BEGIN IMMEDIATE")
    raw.execute("INSERT INTO homework VALUES ('not kept')")

    assert check_in.rolled_back(raw) is True
    assert check_in.rolled_back(raw) is False
    raw.close()
    assert dump(tmp_path) == before


@pytest.mark.parametrize("how", [*LANDED, STOPS_AFTER_COMMIT])
def test_a_commit_that_took_effect_before_its_error_is_never_called_not_committed(
    tmp_path: pathlib.Path, how: str
) -> None:
    """The refusal says the outcome is unknown, also where a rollback would raise or the
    connection cannot be asked; a process that stops after the commit says nothing at
    all. Either way the next start finds the committed suspension whole,
    suspends nothing more, holds no further day, and the receipt is the first attempt's,
    with the signal's identifier."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)

    if how == STOPS_AFTER_COMMIT:
        died(tmp_path, how)
    else:
        found = refused_start(tmp_path, how)
        assert found[:3] == ("outcome unknown", DAY, "OperationalError")
        assert NOT_ESTABLISHED in found[3]
        assert "did not commit" not in found[3]
    assert mark_bytes(tmp_path) == number(6)

    store, state = started_on_tuesday(tmp_path)

    assert state == check_in.StartState(check_in.QUIET_START)
    assert store.counter() == 6
    assert store.device() is None
    assert store.recovery_on_record() == check_in.RecoveryReceipt(DAY, SIGNALED)
    assert store.day(DAY).reminded_at == NOW
    assert store.day(TUESDAY).reminded_at is None
    store.close()


def raising() -> object:
    """A callable handed to a start that fails with words no refusal may repeat."""
    raise RuntimeError(ERROR_WORDS)


DRAWS: Final[dict[str, tuple[Callable[[], object], Callable[[], object]]]] = {
    "the base draw raises": (raising, lambda: DRAWN),
    "a base at the top of its range": (lambda: 2**52, lambda: DRAWN),
    "a base below its range": (lambda: 2**32 - 1, lambda: DRAWN),
    "a base that is no whole number": (lambda: 4294967296.5, lambda: DRAWN),
    "a base that is a truth value": (lambda: True, lambda: DRAWN),
    "the event draw raises": (lambda: BASE, raising),
    "an event in capitals": (lambda: BASE, lambda: DRAWN.upper()),
    "an event one digit short": (lambda: BASE, lambda: DRAWN[:31]),
    "an event that is no text": (lambda: BASE, lambda: 7),
}
"""Each way a draw fails: the base draw and the event draw a start is handed."""


@pytest.mark.parametrize("case", list(DRAWS))
def test_a_draw_that_fails_or_is_out_of_form_writes_nothing_and_no_number_stands_in(
    tmp_path: pathlib.Path, case: str
) -> None:
    """A settled database with no mark, which a start suspends with a drawn base and a
    drawn event: the failed start changes no row and writes no mark, and the next start
    suspends once."""
    household(tmp_path, "settled", 5)
    before = dump(tmp_path)
    draw, event = DRAWS[case]

    found = refused_start(tmp_path, "", draw=draw, event=event)

    assert found[:3] == ("not completed", DAY, "Error")
    assert NOT_COMMITTED in found[3]
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) is None
    assert not (tmp_path / TEMPORARY).exists()
    store, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.SUSPENDED_START, TUESDAY, DRAWN)
    assert store.counter() == 6
    store.close()


def test_a_day_that_cannot_be_sampled_refuses_with_no_date_and_nothing_written(
    tmp_path: pathlib.Path,
) -> None:
    """The writer was reserved and nothing more: the refusal has no day to carry."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    before = dump(tmp_path)

    def unsampled() -> tuple[date, datetime]:
        raise RuntimeError(ERROR_WORDS)

    found = refused_start(tmp_path, "", sample=unsampled, draw=raising, event=raising)

    assert found[:3] == ("not completed", None, "Error")
    assert NOT_BEGUN in found[3]
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == SIGNAL


FIRST_FAULTS: Final[list[tuple[str, str, str, bool, bool]]] = [
    ("write", "not completed", NOT_COMMITTED, False, False),
    ("sync", "not completed", NOT_COMMITTED, False, False),
    ("rename", "not completed", NOT_COMMITTED, False, False),
    ("sync-folder", "not completed", MARK_MOVED, True, False),
    ("sync-folder", "not completed", MARK_MOVED, True, True),
    (COMMIT_FAILS, "not completed", MARK_MOVED, True, False),
    (ROLLBACK_RAISES, "outcome unknown", NOT_ESTABLISHED, True, False),
    (COMMIT_LANDS_THEN_RAISES, "outcome unknown", NOT_ESTABLISHED, True, False),
    (STOPS_AFTER_RENAME, ENDED, "", True, False),
    (STOPS_AFTER_RENAME, ENDED, "", True, True),
    (STOPS_AFTER_COMMIT, ENDED, "", True, False),
]
"""A first initialization failed at each point: the fault, the refusal's kind and
sentence, whether the mark at 0 was renamed into place, and whether the old whole file,
or none, is then back as after a loss of power. A process that stops is a case apart
from a failure the start catches."""


@pytest.mark.parametrize("prior", [None, number(0)], ids=["no mark", "a prior mark at 0"])
@pytest.mark.parametrize("database", ["none", "homework"])
@pytest.mark.parametrize(
    ("fault", "kind", "sentence", "moved", "old_file_back"),
    FIRST_FAULTS,
    ids=[f"{case[0]}{', old file back' if case[4] else ''}" for case in FIRST_FAULTS],
)
def test_a_first_initialization_that_fails_is_retried_and_holds_no_day(
    tmp_path: pathlib.Path,
    fault: str,
    kind: str,
    sentence: str,
    moved: bool,
    old_file_back: bool,
    database: str,
    prior: bytes | None,
) -> None:
    """No file, or a homework database with no check-in table; no mark, or the mark at 0
    of an initialization that did not commit. Whatever the fault or the stop left, the
    mark as it was found, the mark at 0, or the committed tables, the next start opens
    those files and ends at counter 0 and mark 0 with the homework as it was, no device,
    no day held and no receipt."""
    household(tmp_path, database)
    if prior is not None:
        (tmp_path / MARK_NAME).write_bytes(prior)

    if kind == ENDED:
        died(tmp_path, fault)
    else:
        found = refused_start(tmp_path, fault)
        assert found[:2] == (kind, DAY)
        assert sentence in found[3]
    assert mark_bytes(tmp_path) == (number(0) if moved else prior)
    assert not (tmp_path / TEMPORARY).exists()
    committed = fault in (COMMIT_LANDS_THEN_RAISES, STOPS_AFTER_COMMIT)
    assert any("check_in_" in line for line in dump(tmp_path)) is committed
    if old_file_back and prior is None:
        (tmp_path / MARK_NAME).unlink()

    store, state = started_on_tuesday(tmp_path)

    assert state == check_in.StartState(check_in.QUIET_START)
    assert store.counter() == 0
    assert mark_bytes(tmp_path) == number(0)
    assert store.enrollment() == BASE
    assert store.recovery_on_record() is None
    assert store.day(DAY).reminded_at is None
    assert store.day(TUESDAY).reminded_at is None
    assert ("INSERT INTO \"homework\" VALUES('made up');" in dump(tmp_path)) is (
        database == "homework"
    )
    store.close()


SECOND_SIGNAL: Final = "11111111111111112222222222222222"
"""The event identifier of a second restore's signal."""
WEDNESDAY: Final = DAY + timedelta(days=2)


@pytest.mark.parametrize(
    ("backup_again", "counters"), [(True, (6, 7, 8)), (False, (7, 8, 9))], ids=["1", "2"]
)
def test_a_second_signaled_restore_holds_its_own_day_and_takes_the_next_numbers(
    tmp_path: pathlib.Path, backup_again: bool, counters: tuple[int, int, int]
) -> None:
    """Monday: a database at 5 is restored with a signal and suspended to 6. Tuesday, a
    second signal with its own identifier: beside the same backup put back again, or
    beside Monday's resulting database. The counter at the suspension, after she enrolls
    again, and at Wednesday's reservation; Monday and Tuesday are each held once, and the
    receipt is the second restore's."""
    household(tmp_path, "settled", 5)
    backup = tmp_path / "backup"
    shutil.copyfile(tmp_path / DATABASE, backup)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    store, state, _ = checked(tmp_path, event=no_draw)
    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, SIGNALED)
    store.close()
    if backup_again:
        shutil.copyfile(backup, tmp_path / DATABASE)
    backup.unlink()
    (tmp_path / MARK_NAME).write_bytes(b"restored " + SECOND_SIGNAL.encode() + b"\n")

    store, state = started_on_tuesday(tmp_path)

    assert state == check_in.StartState(check_in.SUSPENDED_START, TUESDAY, SECOND_SIGNAL)
    assert store.counter() == counters[0]
    assert store.recovery_on_record() == check_in.RecoveryReceipt(TUESDAY, SECOND_SIGNAL)
    assert store.day(TUESDAY).reminded_at is not None
    assert (store.day(DAY).reminded_at is not None) is not backup_again
    enrolled(store)
    assert store.counter() == counters[1]
    wednesday = NOW + timedelta(days=2)
    store.begin_send("reminder", "simulated", wednesday, wednesday, day=WEDNESDAY)
    assert store.counter() == counters[2]
    assert mark_bytes(tmp_path) == number(counters[2])
    assert store.day(WEDNESDAY).reminded_at == wednesday
    store.close()


@pytest.mark.parametrize(
    ("counter", "mark", "left", "target"),
    [
        (5, number(TRUSTED - 1), number(TRUSTED), 6),
        (5, number(LAST), number(6), 7),
        (LAST - 1, None, number(LAST), LAST),
        (LAST - 2, None, number(LAST - 1), LAST - 1),
        (FULL - 1, SIGNAL, number(FULL), FULL),
    ],
    ids=["trusted edge", "beyond", "below last", "two below last", "signal below full"],
)
def test_after_a_fault_the_next_target_comes_from_the_files_that_are_there(
    tmp_path: pathlib.Path, counter: int, mark: bytes | None, left: bytes, target: int
) -> None:
    """The folder's sync fails after the rename, so the new mark is visible beside the
    database as it was. Nothing remembers the first target: a mark that reads at or
    beyond the trusted range is a damaged mark, and no start computes a number past
    the last."""
    household(tmp_path, "settled", counter)
    if mark is not None:
        (tmp_path / MARK_NAME).write_bytes(mark)
    before = dump(tmp_path)

    found = refused_start(tmp_path, "sync-folder")

    assert found[:3] == ("not completed", DAY, "PermissionError")
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == left
    store, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.SUSPENDED_START, TUESDAY, DRAWN)
    assert store.counter() == target
    assert mark_bytes(tmp_path) == number(target)
    store.close()


OTHER_ROWS: Final[dict[str, tuple[str, object, bytes | None, int, int, str]]] = {
    "6": ("homework", 3, SIGNAL, 1, 2, SIGNALED),
    "7": ("unsettled", 3, None, 6, 7, DRAWN),
    "9": ("settled", 3, None, 6, 7, DRAWN),
    "9v": ("settled", "three", number(5), 6, 7, DRAWN),
    "10": ("settled", 3, number(7), 8, 9, DRAWN),
}
"""The rows that suspend, apart from a signal beside a settled database, each at counter 5
where it has one: the database's kind, its stored version, the mark as found, the row's
target, the target of the next start once that first target is the visible mark, and the
event identifier of a next start that finds the mark as it was."""
POINTS: Final[list[tuple[str, str, bool, bool]]] = [
    ("write", "not completed", False, False),
    ("sync", "not completed", False, False),
    ("rename", "not completed", False, False),
    ("sync-folder", "not completed", True, False),
    ("sync-folder", "not completed", True, True),
    (COMMIT_FAILS, "not completed", True, False),
    (ROLLBACK_RAISES, "outcome unknown", True, False),
    (STOPS_AFTER_RENAME, ENDED, True, False),
    (STOPS_AFTER_RENAME, ENDED, True, True),
]
"""Each point a suspension fails or stops at: the fault, the refusal's kind, whether the
new mark was renamed into place, and whether the old whole file, or none, is then back
as after a loss of power."""


@pytest.mark.parametrize("row", list(OTHER_ROWS))
@pytest.mark.parametrize(
    ("fault", "kind", "moved", "old_file_back"),
    POINTS,
    ids=[f"{point[0]}{', old file back' if point[3] else ''}" for point in POINTS],
)
def test_each_row_that_suspends_failed_at_each_point_suspends_once_at_the_next_start(
    tmp_path: pathlib.Path, row: str, fault: str, kind: str, moved: bool, old_file_back: bool
) -> None:
    """The failed or stopped start changes no row and holds no day. The mark is as it was
    found before the rename and the row's target after it. The next start takes its row
    and its target from those files alone: the same row again where the mark is as it
    was, with the signal's identifier where a signal is still there, and one above the
    visible mark, with a drawn identifier, where the mark had moved. One suspension
    commits, holding the day of the start that committed it."""
    database, version, mark, first, second, event = OTHER_ROWS[row]
    household(tmp_path, database, 5, version)
    if mark is not None:
        (tmp_path / MARK_NAME).write_bytes(mark)
    before = dump(tmp_path)

    if kind == ENDED:
        died(tmp_path, fault)
    else:
        assert refused_start(tmp_path, fault)[:2] == (kind, DAY)
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == (number(first) if moved else mark)
    assert not (tmp_path / TEMPORARY).exists()
    if old_file_back and mark is None:
        (tmp_path / MARK_NAME).unlink()
    elif old_file_back:
        assert mark is not None
        (tmp_path / MARK_NAME).write_bytes(mark)
    as_found = old_file_back or not moved

    store, state = started_on_tuesday(tmp_path)

    target = first if as_found else second
    assert state == check_in.StartState(
        check_in.SUSPENDED_START, TUESDAY, event if as_found else DRAWN
    )
    assert store.counter() == target
    assert mark_bytes(tmp_path) == number(target)
    assert store.device() is None
    assert store.day(DAY).reminded_at is None
    assert store.day(TUESDAY).reminded_at == NOW + timedelta(days=1)
    store.close()
    again, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert again.counter() == target
    again.close()


def mark_write_refused(path: pathlib.Path, value: int, *, fault: object = None) -> None:
    """A mark write that fails before it touches a file."""
    raise PermissionError(13, ERROR_WORDS)


def test_a_mark_behind_its_database_that_cannot_be_written_is_reported_and_stops_nothing(
    tmp_path: pathlib.Path,
) -> None:
    """The start goes on with the old whole mark, says which kind of failure kept it,
    and the next start writes it."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(number(3))
    before = dump(tmp_path)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(check_in, "write_mark_durably", mark_write_refused)
        store, state, _ = checked(tmp_path, event=no_draw)

    assert state == check_in.StartState(check_in.QUIET_START, mark_fault="PermissionError")
    assert store.device() is not None
    store.close()
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == number(3)
    store, state, _ = checked(tmp_path, event=no_draw)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert mark_bytes(tmp_path) == number(5)
    store.close()


def test_an_event_whose_mark_write_fails_stands_and_the_next_start_writes_the_mark(
    tmp_path: pathlib.Path,
) -> None:
    """A Stop commits, its mark write fails, and the Stop is not reported as failed. The
    mark stays behind the database; the next start writes it and suspends nothing."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(number(5))
    store, _, _ = checked(tmp_path, event=no_draw)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(check_in, "write_mark_durably", mark_write_refused)
        assert store.stop() is True

    assert store.counter() == 6
    assert store.device() is None
    assert mark_bytes(tmp_path) == number(5)
    store.close()
    store, state, _ = checked(tmp_path, event=no_draw)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert mark_bytes(tmp_path) == number(6)
    assert store.recovery_on_record() is None
    store.close()


def test_a_suspension_is_flushed_to_the_disk_after_its_commit_and_a_quiet_start_flushes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    before = dump(tmp_path)
    seen: list[tuple[pathlib.Path, bool]] = []

    def flushed(folder: pathlib.Path) -> None:
        seen.append((folder, dump(tmp_path) != before))

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(check_in, "sync_folder", flushed)
        store, state, _ = checked(tmp_path, event=no_draw)
        store.close()
        assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, SIGNALED)
        assert seen == [(tmp_path, True)]
        store, state, _ = checked(tmp_path, event=no_draw)
        store.close()
    assert state == check_in.StartState(check_in.QUIET_START)
    assert len(seen) == 1


def test_a_suspension_whose_flush_fails_stands_is_reported_and_is_not_repeated(
    tmp_path: pathlib.Path,
) -> None:
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)

    def fails(folder: pathlib.Path) -> None:
        raise OSError(5, ERROR_WORDS)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(check_in, "sync_folder", fails)
        store, state, _ = checked(tmp_path, event=no_draw)
        store.close()
    assert state == check_in.StartState(
        check_in.SUSPENDED_START, DAY, SIGNALED, flush_fault="OSError"
    )
    store, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert store.day(TUESDAY).reminded_at is None
    store.close()


FULL_FLUSH: Final = 51
"""What macOS calls ``F_FULLFSYNC``."""
needs_folder_flush = pytest.mark.skipif(os.name == "nt", reason="Windows flushes no folder")


class Mac:
    """macOS as a mark write meets it, on any POSIX system. Its full flush can be missing,
    or fail for the file or for the folder. The ordinary flush succeeds and keeps nothing,
    so ``power_cut`` puts the mark back as the last full flush of its folder left it."""

    def __init__(self, patch: pytest.MonkeyPatch, folder: pathlib.Path, fails: str = "") -> None:
        self.mark = folder / MARK_NAME
        self.kept = self.mark.read_bytes()
        self.fails = fails
        patch.setattr(paths, "flush_to_disk", flush_to_disk)
        patch.setattr(sys, "platform", "darwin")
        patch.setattr("fcntl.F_FULLFSYNC", FULL_FLUSH, raising=False)
        if fails == "missing":
            patch.delattr("fcntl.F_FULLFSYNC")
        patch.setattr("fcntl.fcntl", self.full)
        patch.setattr(os, "fsync", lambda descriptor: None)

    def full(self, descriptor: int, asked: int) -> None:
        """The full flush of a file or a folder."""
        assert asked == FULL_FLUSH
        what = "folder" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file"
        if what == self.fails:
            raise OSError(5, ERROR_WORDS)
        if what == "folder":
            self.kept = self.mark.read_bytes()

    def power_cut(self) -> None:
        """The mark as the disk kept it."""
        self.mark.write_bytes(self.kept)


@needs_folder_flush
def test_after_a_completed_recovery_a_power_cut_brings_no_signal_back_for_another_evening(
    tmp_path: pathlib.Path,
) -> None:
    """Monday's start takes the signal and holds Monday. The power is cut. Tuesday's start
    finds the mark Monday wrote, suspends nothing and leaves Tuesday's reminder alone."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    with pytest.MonkeyPatch.context() as patch:
        mac = Mac(patch, tmp_path)
        store, state, _ = checked(tmp_path, event=no_draw)
        store.close()
    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, SIGNALED)

    mac.power_cut()
    store, state = started_on_tuesday(tmp_path)

    assert state == check_in.StartState(check_in.QUIET_START)
    assert store.recovery_on_record() == check_in.RecoveryReceipt(DAY, SIGNALED)
    assert store.day(TUESDAY).reminded_at is None
    store.close()


@needs_folder_flush
@pytest.mark.parametrize("fails", ["missing", "file", "folder"])
def test_a_recovery_whose_full_flush_fails_is_refused_and_the_next_start_suspends_once(
    tmp_path: pathlib.Path, fails: str
) -> None:
    """The start commits nothing and is refused as any failed mark write is. With the power
    cut then, the signal is there, and the next start takes it once, for its own day."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    before = dump(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        mac = Mac(patch, tmp_path, fails)
        found = refused_start(tmp_path, "")
    assert found[:3] == ("not completed", DAY, "OSError")
    assert (MARK_MOVED if fails == "folder" else NOT_COMMITTED) in found[3]
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == (number(6) if fails == "folder" else SIGNAL)
    assert not (tmp_path / TEMPORARY).exists()

    mac.power_cut()
    store, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.SUSPENDED_START, TUESDAY, SIGNALED)
    assert store.day(DAY).reminded_at is None
    store.close()
    store, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.QUIET_START)
    store.close()


@needs_folder_flush
@pytest.mark.parametrize("fails", ["missing", "file", "folder"])
def test_a_full_flush_that_fails_after_a_commit_stops_neither_the_start_nor_a_stop(
    tmp_path: pathlib.Path, fails: str
) -> None:
    """A mark behind its database is reported in the start's result, and a Stop stands,
    as with any mark write that fails after its commit."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(number(3))
    with pytest.MonkeyPatch.context() as patch:
        Mac(patch, tmp_path, fails)
        store, state, _ = checked(tmp_path, event=no_draw)
        assert state == check_in.StartState(check_in.QUIET_START, mark_fault="OSError")
        assert store.stop() is True
    assert store.counter() == 6
    assert store.device() is None
    store.close()


def test_a_mark_that_cannot_be_examined_refuses_before_anything_is_opened(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An error proves neither absence nor a first start: no date, no sample, no file."""
    real_lstat = os.lstat

    def refused_lstat(path: str | pathlib.Path, *, dir_fd: int | None = None) -> os.stat_result:
        if pathlib.Path(path).name == MARK_NAME:
            raise PermissionError(13, ERROR_WORDS)
        return real_lstat(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "lstat", refused_lstat)
    sampled = Sampled(tmp_path / DATABASE)

    with pytest.raises(check_in.UnsafeCheckInStart) as refused:
        check_in.CheckInStore.open_checked(
            tmp_path / DATABASE,
            fixture_clock(NOW),
            sample=sampled,
            draw=lambda: BASE,
            event_id=no_draw,
        )

    assert (refused.value.kind, refused.value.day, refused.value.detail) == (
        "start refused",
        None,
        "mark-unreadable",
    )
    assert ERROR_WORDS not in str(refused.value)
    assert sampled.reserved == []
    assert not (tmp_path / DATABASE).exists()


def test_an_open_without_the_check_unsettles_the_database_for_the_next_checked_start(
    tmp_path: pathlib.Path,
) -> None:
    """The open the trial uses examines and writes no mark and clears the settled flag;
    what it wrote is then suspended once by the next start with the check-in on, though
    the counters agree."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(number(5))

    store = opened(tmp_path)
    assert receipt(tmp_path) == (None, None, None)
    enrolled(store, OTHER_PHONE)
    assert store.counter() == 6
    store.close()
    assert mark_bytes(tmp_path) == number(5)

    store, state, _ = checked(tmp_path)
    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, DRAWN)
    assert store.counter() == 7
    assert store.device() is None
    store.close()


def test_a_database_under_another_name_has_a_mark_of_its_own_and_leaves_the_shared_one(
    tmp_path: pathlib.Path,
) -> None:
    """Tables an earlier open made in ``x.sqlite3`` beside the default database's mark:
    the start suspends once, writes ``x.sqlite3.check-in.mark``, and neither reads nor
    changes ``check-in.mark`` or another database's files, at the start and at every
    later write."""
    database = tmp_path / "x.sqlite3"
    CheckInStore.open(database, fixture_clock(NOW)).close()
    others = {
        MARK_NAME: number(9),
        TEMPORARY: b"left by another start\n",
        "b.sqlite3.check-in.mark": SIGNAL,
        "b.sqlite3.check-in.mark.tmp": b"7\n",
    }
    for name, content in others.items():
        (tmp_path / name).write_bytes(content)

    def start() -> tuple[CheckInStore, object]:
        return check_in.CheckInStore.open_checked(
            database,
            fixture_clock(NOW),
            sample=lambda: (DAY, NOW),
            draw=lambda: BASE,
            event_id=lambda: DRAWN,
        )

    store, state = start()
    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, DRAWN)
    assert (tmp_path / "x.sqlite3.check-in.mark").read_bytes() == number(1)
    enrolled(store)
    store.stop()
    assert (tmp_path / "x.sqlite3.check-in.mark").read_bytes() == number(3)
    store.close()
    store, state = start()
    assert state == check_in.StartState(check_in.QUIET_START)
    store.close()
    for name, content in others.items():
        assert (tmp_path / name).read_bytes() == content
    assert not (tmp_path / "x.sqlite3.check-in.mark.tmp").exists()


def test_a_version_the_store_cannot_have_written_does_not_suspend_at_the_last_counter(
    tmp_path: pathlib.Path,
) -> None:
    """The suspension that would replace the version has no successor: refused, with
    nothing written, like every other suspension there."""
    household(tmp_path, "settled", LAST, "three")
    (tmp_path / MARK_NAME).write_bytes(number(LAST))
    before = dump(tmp_path)

    with pytest.raises(check_in.UnsafeCheckInStart) as refused:
        checked(tmp_path, event=no_draw)

    assert (refused.value.kind, refused.value.day, refused.value.detail) == (
        "start refused",
        DAY,
        "counter-exhausted",
    )
    assert dump(tmp_path) == before
    assert mark_bytes(tmp_path) == number(LAST)


def test_near_full_a_signaled_restore_leaves_room_for_less_and_then_waits(
    tmp_path: pathlib.Path,
) -> None:
    """From two below full the suspension leaves room for one enrollment and no
    reminder; from one below, for no enrollment; and a restore signaled at full is
    refused with its signal left byte for byte."""
    household(tmp_path, "settled", FULL - 2)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    store, _, _ = checked(tmp_path, event=no_draw)
    assert store.counter() == FULL - 1
    enrolled(store)
    assert store.counter() == FULL
    with pytest.raises(check_in.CounterExhausted):
        store.begin_send("reminder", "simulated", LATER, LATER, day=TUESDAY)
    assert store.day(TUESDAY).reminded_at is None
    store.stop()
    store.close()
    stored(tmp_path, "UPDATE check_in_restore SET counter=?", FULL - 1)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)

    store, state = started_on_tuesday(tmp_path)

    assert state == check_in.StartState(check_in.SUSPENDED_START, TUESDAY, SIGNALED)
    assert store.counter() == FULL
    with pytest.raises(check_in.CounterExhausted):
        store.enroll(PHONE, "key", "auth", NOW, replace=True)
    assert store.device() is None
    store.close()
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    with pytest.raises(check_in.UnsafeCheckInStart) as refused:
        checked(tmp_path, event=no_draw)
    assert refused.value.detail == "restore-waiting-on-counter"
    assert mark_bytes(tmp_path) == SIGNAL


class Counted(sqlite3.Connection):
    """A connection whose statement numbered ``fail_at``, counted from 1, fails."""

    fail_at: ClassVar[int] = 0
    executed: ClassVar[int] = 0

    def execute(  # type: ignore[override]
        self, sql: str, parameters: Sequence[object] = (), /
    ) -> sqlite3.Cursor:
        Counted.executed += 1
        if Counted.executed == Counted.fail_at:
            raise sqlite3.OperationalError(ERROR_WORDS)
        return super().execute(sql, parameters)


def test_a_suspension_failed_at_each_of_its_statements_leaves_the_earlier_state_whole(
    tmp_path: pathlib.Path,
) -> None:
    """Every statement of a signaled start is failed in turn, the first ones before the
    writer is reserved. Each such start is refused as not completed, with no date until
    the day was sampled, no row changed and the signal's bytes as they were; the first
    start that nothing fails commits the one suspension."""
    household(tmp_path, "settled", 5)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    before = dump(tmp_path)
    real_connect = sqlite3.connect

    def connect(
        database: pathlib.Path, *, check_same_thread: bool, isolation_level: None
    ) -> sqlite3.Connection:
        return real_connect(
            database,
            check_same_thread=check_same_thread,
            isolation_level=isolation_level,
            factory=Counted,
        )

    def attempt(fail_at: int) -> check_in.UnsafeCheckInStart | None:
        """One start with that statement failing: its refusal, or ``None`` when the
        failure came at the store's own first read, after the suspension committed."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sqlite3, "connect", connect)
            patch.setattr(Counted, "fail_at", fail_at)
            patch.setattr(Counted, "executed", 0)
            try:
                store, _ = check_in.CheckInStore.open_checked(
                    tmp_path / DATABASE,
                    fixture_clock(NOW),
                    sample=lambda: (DAY, NOW),
                    draw=lambda: BASE,
                    event_id=no_draw,
                )
            except check_in.UnsafeCheckInStart as refused:
                return refused
            except sqlite3.OperationalError:
                return None
        store.close()
        raise AssertionError(fail_at)

    days: list[date | None] = []
    for fail_at in range(1, 60):
        refused = attempt(fail_at)
        if refused is None:
            break
        said = str(refused)
        assert (refused.kind, refused.detail) == ("not completed", "OperationalError")
        assert ERROR_WORDS not in said
        assert (NOT_BEGUN in said) is (refused.day is None)
        assert (NOT_COMMITTED in said) is (refused.day == DAY)
        days.append(refused.day)
        assert dump(tmp_path) == before
        assert mark_bytes(tmp_path) == SIGNAL
        assert not (tmp_path / TEMPORARY).exists()
    else:
        raise AssertionError

    assert days[:2] == [None, None]
    assert set(days[2:]) == {DAY}
    assert len(days) >= 10
    assert receipt(tmp_path) == (1, DAY.isoformat(), SIGNALED)
    assert mark_bytes(tmp_path) == number(6)
    store, state = started_on_tuesday(tmp_path)
    assert state == check_in.StartState(check_in.QUIET_START)
    assert store.counter() == 6
    assert store.recovery_on_record() == check_in.RecoveryReceipt(DAY, SIGNALED)
    store.close()


WRITES: Final[dict[str, Callable[[CheckInStore, int], object]]] = {
    "an enrollment": lambda store, _: store.enroll(OTHER_PHONE, "key", "auth", LATER, replace=True),
    "a stop": lambda store, _: store.stop(),
    "a stop against the enrollment": lambda store, _: store.stop_at(
        check_in.device_id_of(PHONE), BASE + 1
    ),
    "a reminder kept": lambda store, _: store.begin_send(
        "reminder", "simulated", LATER, LATER + timedelta(minutes=30), day=TUESDAY
    ),
    "a refusal kept, its device gone": lambda store, send: store.keep_answer(
        send,
        "refused",
        "made up",
        handed_at=LATER,
        unmark=WEDNESDAY,
        gone=check_in.device_id_of(PHONE),
    ),
    "a withdrawn send": lambda store, send: store.withdraw_send(send, WEDNESDAY),
}
"""One call of each write a running store makes after a checked open, given the store and
the id of a reminder it kept for ``WEDNESDAY`` and has not handed over."""


@pytest.mark.parametrize("write", list(WRITES))
def test_a_write_failed_at_each_of_its_statements_leaves_the_earlier_state_whole(
    tmp_path: pathlib.Path, write: str
) -> None:
    """Every statement of the write is failed in turn, the reservation of the writer
    first: each time no row has changed and the mark holds the bytes it held. The first
    call that nothing fails takes effect, and the mark is the counter then."""
    real_connect = sqlite3.connect

    def connect(
        database: pathlib.Path, *, check_same_thread: bool, isolation_level: None
    ) -> sqlite3.Connection:
        return real_connect(
            database,
            check_same_thread=check_same_thread,
            isolation_level=isolation_level,
            factory=Counted,
        )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Counted, "fail_at", 0)
        patch.setattr(Counted, "executed", 0)
        with pytest.MonkeyPatch.context() as opening:
            opening.setattr(sqlite3, "connect", connect)
            store, _ = check_in.CheckInStore.open_checked(
                tmp_path / DATABASE,
                fixture_clock(NOW),
                sample=lambda: (DAY, NOW),
                draw=lambda: BASE,
                event_id=no_draw,
            )
        enrolled(store)
        assert store.enrollment() == BASE + 1
        send = store.begin_send(
            "reminder", "simulated", NOW, NOW + timedelta(minutes=30), day=WEDNESDAY
        )
        before = dump(tmp_path)
        assert mark_bytes(tmp_path) == number(2)

        failed = 0
        for fail_at in range(1, 40):
            patch.setattr(Counted, "executed", 0)
            patch.setattr(Counted, "fail_at", fail_at)
            try:
                WRITES[write](store, send)
            except sqlite3.OperationalError:
                failed += 1
                assert dump(tmp_path) == before
                assert mark_bytes(tmp_path) == number(2)
                assert not (tmp_path / TEMPORARY).exists()
            else:
                break
        else:
            raise AssertionError
        patch.setattr(Counted, "fail_at", 0)
        assert failed >= 2
        assert dump(tmp_path) != before
        assert mark_bytes(tmp_path) == number(store.counter())
        store.close()


OLDER_TABLES: Final = (
    "CREATE TABLE check_in_keys (name TEXT PRIMARY KEY, key TEXT NOT NULL)",
    "CREATE TABLE check_in_device (slot INTEGER PRIMARY KEY CHECK (slot = 1), "
    "device_id TEXT NOT NULL, endpoint TEXT NOT NULL, p256dh TEXT NOT NULL, "
    "auth TEXT NOT NULL, enrolled_at TEXT NOT NULL, last_test_at TEXT)",
    "CREATE TABLE check_in_days (day TEXT PRIMARY KEY, reminded_at TEXT, "
    "version INTEGER NOT NULL DEFAULT 0, reminded_by INTEGER)",
    "CREATE TABLE check_in_records (day TEXT PRIMARY KEY, checked_in_at TEXT NOT NULL, "
    "how TEXT NOT NULL)",
    "CREATE TABLE check_in_saves (save_key TEXT PRIMARY KEY, state TEXT NOT NULL, "
    "day TEXT NOT NULL, at TEXT NOT NULL, digest TEXT)",
    "CREATE TABLE check_in_saved_rows (save_key TEXT PRIMARY KEY, "
    "assignment_id TEXT NOT NULL, work_report_id TEXT, hand_in_event_id TEXT, "
    "undone_at TEXT, work_after TEXT, hand_in_after TEXT, kept INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE check_in_sends (send_id INTEGER PRIMARY KEY, sent_at TEXT NOT NULL, "
    "kind TEXT NOT NULL, via TEXT NOT NULL, answer TEXT NOT NULL, reason TEXT, "
    "expires_at TEXT NOT NULL)",
    "CREATE TABLE check_in_switches (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE check_in_enrollment (slot INTEGER PRIMARY KEY CHECK (slot = 1), "
    "version INTEGER NOT NULL)",
)
"""The check-in's nine tables as a store with no restore counter makes them: no restore
table, and sends with no day, no window and no hand-over time."""
OLDER_RESTORE: Final = (
    "CREATE TABLE check_in_restore (slot INTEGER PRIMARY KEY CHECK (slot = 1), "
    "counter INTEGER NOT NULL)"
)
"""The restore table as a store that keeps a counter and nothing beside it makes it."""
NO_TABLE: Final = "no restore table"


def older(folder: pathlib.Path, version: int, counter: object = NO_TABLE) -> str:
    """A database of an older store, written by that store's own schema statements and
    by no code of it: a homework table, the nine check-in tables, one device enrolled at
    ``version`` and one refused reminder. ``counter`` is ``NO_TABLE`` for the nine tables
    alone, ``MISSING`` for a restore table with no row, or the number its row holds. The
    device's id."""
    stored(folder, "CREATE TABLE homework (title TEXT)")
    stored(folder, "INSERT INTO homework VALUES ('made up')")
    for statement in OLDER_TABLES:
        stored(folder, statement)
    device = check_in.device_id_of(PHONE)
    kept = check_in.kept_time(NOW - timedelta(days=1))
    stored(
        folder,
        "INSERT INTO check_in_device VALUES (1, ?, ?, 'key', 'auth', ?, NULL)",
        device,
        PHONE,
        kept,
    )
    stored(folder, "INSERT INTO check_in_enrollment VALUES (1, ?)", version)
    stored(
        folder,
        "INSERT INTO check_in_sends VALUES (1, ?, 'reminder', 'simulated', 'refused', '403', ?)",
        kept,
        kept,
    )
    if counter != NO_TABLE:
        stored(folder, OLDER_RESTORE)
        if counter != MISSING:
            stored(folder, "INSERT INTO check_in_restore VALUES (1, ?)", counter)
    return device


def columns(folder: pathlib.Path, table: str) -> list[str]:
    """The names of one table's columns, in their order."""
    raw = sqlite3.connect(folder / DATABASE)
    found = [str(row[1]) for row in raw.execute(f"PRAGMA table_info({table})")]
    raw.close()
    return found


OLDER: Final[dict[str, tuple[int, object, bytes | None, int, str]]] = {
    "nine tables, no mark": (3, NO_TABLE, None, 1, DRAWN),
    "nine tables at version 1, a signal": (1, NO_TABLE, SIGNAL, 1, SIGNALED),
    "a counter beside its equal mark": (3, 4, number(4), 5, DRAWN),
    "a counter and no mark": (3, 4, None, 5, DRAWN),
    "a restore table with no row, no mark": (3, MISSING, None, 1, DRAWN),
    "a counter beside a signal": (3, 4, SIGNAL, 5, SIGNALED),
}
"""Each database an older store leaves: its enrollment version, its restore counter, the
mark beside it, then the target and the event identifier of the one suspension."""


@pytest.mark.parametrize("case", list(OLDER))
def test_a_database_of_an_older_store_is_suspended_once_and_then_left_alone(
    tmp_path: pathlib.Path, case: str
) -> None:
    """Tables this store did not settle, whatever made them: the first start with the
    check-in on removes the device, holds the day, draws a base and keeps the receipt,
    adds the columns the older tables lack, and leaves the homework and the older
    reminder as they were. The second start changes nothing. A Stop kept from the older
    history, naming the device and any of its small version numbers, then removes
    nothing from the device she enrolled after the suspension; the Stop that names the
    current version does."""
    version, counter, mark, target, event = OLDER[case]
    device = older(tmp_path, version, counter)
    if mark is not None:
        (tmp_path / MARK_NAME).write_bytes(mark)

    store, state, _ = checked(tmp_path, event=no_draw if event == SIGNALED else lambda: DRAWN)

    assert state == check_in.StartState(check_in.SUSPENDED_START, DAY, event)
    assert store.device() is None
    assert store.counter() == target
    assert mark_bytes(tmp_path) == number(target)
    assert store.enrollment() == BASE
    assert day_row(tmp_path) == (check_in.kept_time(NOW), None)
    assert receipt(tmp_path) == (1, DAY.isoformat(), event)
    assert [(send.send_id, send.answer, send.day) for send in store.sends_of("reminder")] == [
        (1, "refused", None)
    ]
    store.close()
    assert columns(tmp_path, "check_in_restore") == [
        "slot",
        "counter",
        "settled",
        "suspended_day",
        "suspended_event",
    ]
    assert columns(tmp_path, "check_in_sends")[7:] == ["day", "opens_at", "closes_at", "handed_at"]
    after = dump(tmp_path)
    assert "INSERT INTO \"homework\" VALUES('made up');" in after

    again, state, _ = checked(tmp_path, event=no_draw)

    assert state == check_in.StartState(check_in.QUIET_START)
    assert dump(tmp_path) == after
    assert mark_bytes(tmp_path) == number(target)
    assert enrolled(again) == device
    assert again.enrollment() == BASE + 1
    enrolled_rows = dump(tmp_path)
    for kept_version in (1, 2, 3, version, version + 1):
        assert again.stop_at(device, kept_version) is False
    assert dump(tmp_path) == enrolled_rows
    assert again.device() is not None
    assert again.stop_at(device, BASE + 1) is True
    assert again.device() is None
    again.close()


def started_with(folder: pathlib.Path, base: int) -> CheckInStore:
    """One start with the check-in on whose enrollment base, where it draws one, is
    ``base``."""
    store, _ = check_in.CheckInStore.open_checked(
        folder / DATABASE,
        fixture_clock(NOW),
        sample=lambda: (DAY, NOW),
        draw=lambda: base,
        event_id=lambda: DRAWN,
    )
    return store


@pytest.mark.parametrize(
    ("second_base", "more"), [(BASE, 0), (BASE + 1, 1)], ids=["equal draws", "adjacent draws"]
)
def test_a_stop_kept_between_two_restores_is_accepted_where_the_drawn_bases_meet(
    tmp_path: pathlib.Path, second_base: int, more: int
) -> None:
    """The stated limit of a drawn base, kept visible: one backup of an older database
    restored twice, each time beside a signal. Where the second draw equals the first, or
    is one above it while the first history enrolled once more, the Stop kept from between
    the two names the device and the version the second history also reached, and it is
    accepted: the device is removed."""
    older(tmp_path, 1)
    backup = tmp_path / "backup"
    shutil.copyfile(tmp_path / DATABASE, backup)
    (tmp_path / MARK_NAME).write_bytes(SIGNAL)
    first = started_with(tmp_path, BASE)
    device = enrolled(first)
    for count in range(more):
        # The same device again with new keys, which an enrollment counts as one more.
        first.enroll(PHONE, f"key {count}", "auth", NOW, replace=True)
    kept = (device, first.enrollment())
    first.close()
    assert kept[1] == BASE + 1 + more
    shutil.copyfile(backup, tmp_path / DATABASE)
    backup.unlink()
    (tmp_path / MARK_NAME).write_bytes(b"restored " + SECOND_SIGNAL.encode() + b"\n")

    second = started_with(tmp_path, second_base)

    assert second.device() is None
    assert second.enrollment() == second_base
    assert enrolled(second) == device
    assert second.enrollment() == kept[1]
    assert second.stop_at(*kept) is True  # type: ignore[arg-type]
    assert second.device() is None
    second.close()
