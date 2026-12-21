# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that a restored check-in database is found at the next start and suspended.

The check-in store keeps a counter in a table of its own and, beside the database, in the
file ``check-in.mark``. These tests pin, on temporary databases and with no application:
every row of the start's decision, the three that suspend among them; a restored database
whose counter equals the one the removed mark held; a mark write interrupted at each step;
a suspension with and without an enrolled device, in one transaction; that every suspension
adds one to the enrollment version and no other start does; that the day a
suspension marks holds off a reminder by the store calls a send makes; every form of a mark
that is not read; and which writes raise the counter.
"""

import os
import pathlib
import shutil
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Final

import pytest

from blossom.stores import check_in
from blossom.stores.check_in import (
    MARK_NAME,
    SUSPENDED,
    CheckInStore,
    Enrolled,
    RestoreCheck,
    read_mark,
    write_mark,
)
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
    """The check-in store on the folder's database, as a start opens it."""
    return CheckInStore.open(folder / DATABASE, fixture_clock(NOW))


def started(folder: pathlib.Path) -> tuple[CheckInStore, RestoreCheck]:
    """One start: the store opened, and what its restore check came to."""
    store = opened(folder)
    return store, store.restore_check(folder, DAY, NOW)


def enrolled(store: CheckInStore, endpoint: str = PHONE) -> str:
    """Enroll a made-up device and return its id."""
    came_to = store.enroll(endpoint, "key", "auth", NOW, replace=True)
    assert came_to.result in {Enrolled.ENROLLED, Enrolled.REPLACED}
    return came_to.device.device_id


def running(folder: pathlib.Path) -> None:
    """A household that started once and enrolled a device: counter 1, mark 1, closed."""
    store, found = started(folder)
    assert found is RestoreCheck.FIRST_START
    enrolled(store)
    assert store.counter() == 1
    store.close()
    assert mark_bytes(folder) == b"1\n"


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


def test_a_first_start_writes_the_mark_and_changes_nothing_else(tmp_path: pathlib.Path) -> None:
    store, found = started(tmp_path)

    assert found is RestoreCheck.FIRST_START
    assert found not in SUSPENDED
    assert mark_bytes(tmp_path) == b"0\n"
    assert store.counter() == 0
    assert store.enrollment() == 0
    assert day_row(tmp_path) is None
    store.close()


def test_equal_counters_change_nothing(tmp_path: pathlib.Path) -> None:
    running(tmp_path)

    store, found = started(tmp_path)

    assert found is RestoreCheck.UNCHANGED
    assert store.device() is not None
    assert day_row(tmp_path) is None
    assert store.counter() == 1
    assert mark_bytes(tmp_path) == b"1\n"
    store.close()


def test_a_database_ahead_of_its_mark_only_has_the_mark_written(tmp_path: pathlib.Path) -> None:
    running(tmp_path)
    write_mark(tmp_path, 0)

    store, found = started(tmp_path)

    assert found is RestoreCheck.MARK_WRITTEN
    assert found not in SUSPENDED
    assert store.device() is not None
    assert day_row(tmp_path) is None
    assert store.counter() == 1
    assert mark_bytes(tmp_path) == b"1\n"
    store.close()


def no_mark(folder: pathlib.Path) -> None:
    """What the operations restore does first: the mark is removed."""
    (folder / MARK_NAME).unlink()


def a_directory(folder: pathlib.Path) -> None:
    """A directory where the mark file belongs."""
    no_mark(folder)
    (folder / MARK_NAME).mkdir()


def holding(text: bytes) -> Callable[[pathlib.Path], None]:
    """A change that leaves the mark file holding exactly ``text``."""

    def change(folder: pathlib.Path) -> None:
        (folder / MARK_NAME).write_bytes(text)

    return change


SUSPENDING: Final[dict[str, tuple[Callable[[pathlib.Path], None], RestoreCheck, int]]] = {
    "no mark beside tables already there": (no_mark, RestoreCheck.NO_MARK, 2),
    "a mark ahead of the database": (holding(b"5\n"), RestoreCheck.BEHIND, 6),
    "a mark one ahead of the database": (holding(b"2\n"), RestoreCheck.BEHIND, 3),
    "an empty mark": (holding(b""), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark of letters": (holding(b"one\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a negative mark": (holding(b"-1\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark with something after it": (holding(b"1\nmore"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark cut short of its line end": (holding(b"1"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark with a leading zero": (holding(b"01\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark with a space": (holding(b" 1\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark with a Windows line end": (holding(b"1\r\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark of two lines": (holding(b"1\n1\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark of nineteen digits": (holding(b"1" * 19 + b"\n"), RestoreCheck.MARK_UNREADABLE, 2),
    "a mark of digits that are not ASCII": (
        holding(f"{chr(0x661)}\n".encode()),
        RestoreCheck.MARK_UNREADABLE,
        2,
    ),
    "a directory in the mark's place": (a_directory, RestoreCheck.MARK_UNREADABLE, 2),
}
"""Each start that suspends a household whose counter is 1: what was done to the mark, what
the check comes to, and the counter after, one above the larger of the two."""


@pytest.mark.parametrize("case", list(SUSPENDING))
def test_each_suspending_start_removes_the_device_and_marks_the_day(
    case: str, tmp_path: pathlib.Path
) -> None:
    change, expected, counter = SUSPENDING[case]
    running(tmp_path)
    change(tmp_path)

    store, found = started(tmp_path)

    assert found is expected
    assert found in SUSPENDED
    assert_suspended(store, tmp_path, counter)
    if change is not a_directory:
        assert mark_bytes(tmp_path) == f"{counter}\n".encode()
    assert store.enrollment() == 2
    assert_no_reminder_that_day(store, tmp_path)
    store.close()


def test_a_mark_that_may_not_be_read_suspends(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running(tmp_path)

    def refused(_self: pathlib.Path) -> bytes:
        raise PermissionError

    store = opened(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(pathlib.Path, "read_bytes", refused)
        found = store.restore_check(tmp_path, DAY, NOW)

    assert found is RestoreCheck.MARK_UNREADABLE
    assert_suspended(store, tmp_path, 2)
    store.close()


def test_a_restored_database_with_the_counter_the_removed_mark_held_is_suspended(
    tmp_path: pathlib.Path,
) -> None:
    running(tmp_path)
    backup = tmp_path / "backup.sqlite3"
    shutil.copyfile(tmp_path / DATABASE, backup)
    held = read_mark(tmp_path)
    no_mark(tmp_path)
    shutil.copyfile(backup, tmp_path / DATABASE)

    store = opened(tmp_path)
    assert store.counter() == held == 1
    found = store.restore_check(tmp_path, DAY, NOW)

    assert found is RestoreCheck.NO_MARK
    assert_suspended(store, tmp_path, 2)
    assert mark_bytes(tmp_path) == b"2\n"
    assert_no_reminder_that_day(store, tmp_path)
    store.close()


def test_a_restore_stopped_after_it_removed_the_mark_is_suspended(tmp_path: pathlib.Path) -> None:
    running(tmp_path)
    no_mark(tmp_path)

    store, found = started(tmp_path)

    assert found is RestoreCheck.NO_MARK
    assert_suspended(store, tmp_path, 2)
    store.close()


def test_an_older_restored_database_beside_a_newer_mark_is_suspended(
    tmp_path: pathlib.Path,
) -> None:
    running(tmp_path)
    backup = tmp_path / "backup.sqlite3"
    shutil.copyfile(tmp_path / DATABASE, backup)
    store, _ = started(tmp_path)
    assert store.stop() is True
    store.close()
    assert mark_bytes(tmp_path) == b"2\n"
    shutil.copyfile(backup, tmp_path / DATABASE)

    store, found = started(tmp_path)

    assert found is RestoreCheck.BEHIND
    assert_suspended(store, tmp_path, 3)
    assert mark_bytes(tmp_path) == b"3\n"
    store.close()


def test_a_suspension_with_no_device_still_marks_the_day(tmp_path: pathlib.Path) -> None:
    store, _ = started(tmp_path)
    store.close()
    no_mark(tmp_path)

    store, found = started(tmp_path)

    assert found is RestoreCheck.NO_MARK
    assert_suspended(store, tmp_path, 1)
    assert store.enrollment() == 1
    assert mark_bytes(tmp_path) == b"1\n"
    assert_no_reminder_that_day(store, tmp_path)
    store.close()


def test_a_suspension_takes_the_owner_from_a_mark_the_day_already_had(
    tmp_path: pathlib.Path,
) -> None:
    running(tmp_path)
    store = opened(tmp_path)
    earlier = NOW - timedelta(hours=1)
    send_id = store.begin_send("reminder", "simulated", earlier, NOW, day=DAY)
    store.close()
    assert day_row(tmp_path) == (check_in.kept_time(earlier), send_id)
    no_mark(tmp_path)

    store, found = started(tmp_path)
    store.keep_answer(send_id, "refused", None, unmark=DAY, gone=None)

    assert found is RestoreCheck.NO_MARK
    assert day_row(tmp_path) == (check_in.kept_time(earlier), None)
    store.close()


def never_enrolled(folder: pathlib.Path) -> None:
    """A household that started once and enrolled nothing: counter 0, mark 0, closed."""
    store, found = started(folder)
    assert found is RestoreCheck.FIRST_START
    store.close()
    assert mark_bytes(folder) == b"0\n"


def untouched(_folder: pathlib.Path) -> None:
    """Nothing is done: the folder, or its mark, stays as it is."""


ADVANCING: Final[
    dict[
        str,
        tuple[
            Callable[[pathlib.Path], None],
            Callable[[pathlib.Path], None],
            RestoreCheck,
            tuple[int, int],
            tuple[int, int],
        ],
    ]
] = {
    "no mark, a device": (running, no_mark, RestoreCheck.NO_MARK, (1, 2), (1, 2)),
    "no mark, no device": (never_enrolled, no_mark, RestoreCheck.NO_MARK, (0, 1), (0, 1)),
    "an unreadable mark, a device": (
        running,
        holding(b"one\n"),
        RestoreCheck.MARK_UNREADABLE,
        (1, 2),
        (1, 2),
    ),
    "an unreadable mark, no device": (
        never_enrolled,
        holding(b"one\n"),
        RestoreCheck.MARK_UNREADABLE,
        (0, 1),
        (0, 1),
    ),
    "behind the mark, a device": (running, holding(b"5\n"), RestoreCheck.BEHIND, (1, 2), (1, 6)),
    "behind the mark, no device": (
        never_enrolled,
        holding(b"5\n"),
        RestoreCheck.BEHIND,
        (0, 1),
        (0, 6),
    ),
    "a first start": (untouched, untouched, RestoreCheck.FIRST_START, (0, 0), (0, 0)),
    "equal counters": (running, untouched, RestoreCheck.UNCHANGED, (1, 1), (1, 1)),
    "a database ahead of its mark": (
        running,
        holding(b"0\n"),
        RestoreCheck.MARK_WRITTEN,
        (1, 1),
        (1, 1),
    ),
}
"""Each row of the start's decision: the household before it, what was done to the mark,
what the check comes to, the enrollment version before and after, and the counter before
and after. The three rows that suspend come with and without an enrolled device."""


@pytest.mark.parametrize("case", list(ADVANCING))
def test_a_suspension_adds_one_to_the_enrollment_version_and_no_other_start_does(
    case: str, tmp_path: pathlib.Path
) -> None:
    household, change, expected, versions, counters = ADVANCING[case]
    household(tmp_path)
    change(tmp_path)
    store = opened(tmp_path)
    before = (store.enrollment(), store.counter())

    found = store.restore_check(tmp_path, DAY, NOW)

    assert found is expected
    assert before == (versions[0], counters[0])
    assert (store.enrollment(), store.counter()) == (versions[1], counters[1])
    assert (found in SUSPENDED) is (versions[1] == versions[0] + 1)
    assert mark_bytes(tmp_path) == f"{counters[1]}\n".encode()
    store.close()


def test_a_suspension_refuses_a_stop_pressed_against_the_enrollment_before_it(
    tmp_path: pathlib.Path,
) -> None:
    running(tmp_path)
    store = opened(tmp_path)
    before = store.enrollment()
    no_mark(tmp_path)
    assert store.restore_check(tmp_path, DAY, NOW) is RestoreCheck.NO_MARK
    device = enrolled(store, OTHER_PHONE)

    assert store.enrollment() == before + 2
    assert store.stop_at(device, before) is False
    assert store.stop_at(device, before + 1) is False
    assert store.device() is not None
    store.close()


def test_a_second_start_after_a_suspension_changes_nothing(tmp_path: pathlib.Path) -> None:
    running(tmp_path)
    no_mark(tmp_path)
    store, found = started(tmp_path)
    assert found is RestoreCheck.NO_MARK
    device = enrolled(store)
    store.close()
    assert mark_bytes(tmp_path) == b"3\n"

    store, found = started(tmp_path)

    assert found is RestoreCheck.UNCHANGED
    kept = store.device()
    assert kept is not None
    assert kept.device_id == device
    assert store.counter() == 3
    assert day_row(tmp_path) == (check_in.kept_time(NOW), None)
    store.close()


def test_a_half_written_temporary_mark_beside_a_whole_one_is_ignored(
    tmp_path: pathlib.Path,
) -> None:
    running(tmp_path)
    (tmp_path / TEMPORARY).write_bytes(b"9")

    store, found = started(tmp_path)

    assert found is RestoreCheck.UNCHANGED
    assert store.device() is not None
    store.stop()
    assert mark_bytes(tmp_path) == b"2\n"
    store.close()


def test_a_mark_written_and_not_renamed_is_repaired_at_the_next_start(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = started(tmp_path)

    def stopped(_source: object, _target: object) -> None:
        raise OSError

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", stopped)
        device = enrolled(store)
    store.close()
    assert mark_bytes(tmp_path) == b"0\n"
    assert (tmp_path / TEMPORARY).read_bytes() == b"1\n"

    store, found = started(tmp_path)

    assert found is RestoreCheck.MARK_WRITTEN
    kept = store.device()
    assert kept is not None
    assert kept.device_id == device
    assert day_row(tmp_path) is None
    assert mark_bytes(tmp_path) == b"1\n"
    store.close()


def unwritable(_folder: pathlib.Path, _counter: int) -> None:
    """A mark write that fails before it writes anything, as a stop before it would."""
    raise OSError


def test_an_event_kept_and_its_mark_not_written_is_repaired_with_no_suspension(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = started(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(check_in, "write_mark", unwritable)
        enrolled(store)
    store.close()
    assert mark_bytes(tmp_path) == b"0\n"

    store, found = started(tmp_path)

    assert found is RestoreCheck.MARK_WRITTEN
    assert store.device() is not None
    assert day_row(tmp_path) is None
    assert mark_bytes(tmp_path) == b"1\n"
    store.close()


def test_a_suspension_kept_and_its_mark_not_written_stands_and_is_not_repeated(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running(tmp_path)
    write_mark(tmp_path, 5)
    store = opened(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(check_in, "write_mark", unwritable)
        found = store.restore_check(tmp_path, DAY, NOW)
    assert found is RestoreCheck.BEHIND
    assert_suspended(store, tmp_path, 6)
    store.close()
    assert mark_bytes(tmp_path) == b"5\n"

    store, found = started(tmp_path)

    assert found is RestoreCheck.MARK_WRITTEN
    assert_suspended(store, tmp_path, 6)
    assert mark_bytes(tmp_path) == b"6\n"
    store.close()


def test_a_first_mark_not_written_suspends_at_the_next_start(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = opened(tmp_path)
    with monkeypatch.context() as patched:
        patched.setattr(check_in, "write_mark", unwritable)
        assert store.restore_check(tmp_path, DAY, NOW) is RestoreCheck.FIRST_START
    store.close()
    assert mark_bytes(tmp_path) is None

    store, found = started(tmp_path)

    assert found is RestoreCheck.NO_MARK
    assert_suspended(store, tmp_path, 1)
    store.close()


class Refusing:
    """A connection that refuses the statement that sets the counter and hands every other
    call to the real one."""

    def __init__(self, real: sqlite3.Connection) -> None:
        self._real = real

    def execute(self, statement: str, values: tuple[str | int | None, ...] = ()) -> sqlite3.Cursor:
        """Run the statement, unless it writes the counter's table."""
        if "INTO check_in_restore" in statement:
            msg = "refused"
            raise sqlite3.OperationalError(msg)
        return self._real.execute(statement, values)

    def commit(self) -> None:
        """Commit on the real connection."""
        self._real.commit()

    def rollback(self) -> None:
        """Roll back on the real connection."""
        self._real.rollback()


def test_a_suspension_that_fails_keeps_none_of_its_parts(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running(tmp_path)
    no_mark(tmp_path)
    store = opened(tmp_path)
    real = store._connection

    with monkeypatch.context() as patched:
        patched.setattr(store, "_connection", Refusing(real))
        with pytest.raises(sqlite3.OperationalError, match="^refused$"):
            store.restore_check(tmp_path, DAY, NOW)

    assert not real.in_transaction
    assert store.device() is not None
    assert day_row(tmp_path) is None
    assert store.counter() == 1
    assert store.enrollment() == 1
    assert mark_bytes(tmp_path) is None
    assert store.restore_check(tmp_path, DAY, NOW) is RestoreCheck.NO_MARK
    assert_suspended(store, tmp_path, 2)
    store.close()


def test_the_counter_rises_by_one_with_each_enrollment_stop_and_reminder(
    tmp_path: pathlib.Path,
) -> None:
    store, _ = started(tmp_path)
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
    after(lambda: store.stop_at(second, store.enrollment() - 1))
    after(lambda: store.stop_at(second, store.enrollment()))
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


def test_a_store_whose_restore_check_never_ran_writes_no_mark(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    enrolled(store)
    store.stop()

    assert store.counter() == 2
    assert sorted(file.name for file in tmp_path.iterdir()) == [DATABASE]
    store.close()


READ: Final[dict[bytes, int]] = {b"0\n": 0, b"7\n": 7, b"9" * 18 + b"\n": 10**18 - 1}
"""Marks in the exact form, and the counter each holds."""


@pytest.mark.parametrize("text", list(READ))
def test_a_mark_in_its_form_is_read_and_written_back_the_same(
    text: bytes, tmp_path: pathlib.Path
) -> None:
    write_mark(tmp_path, READ[text])

    assert mark_bytes(tmp_path) == text
    assert read_mark(tmp_path) == READ[text]
    assert not (tmp_path / TEMPORARY).exists()


def test_no_mark_reads_as_none(tmp_path: pathlib.Path) -> None:
    assert read_mark(tmp_path) is None
