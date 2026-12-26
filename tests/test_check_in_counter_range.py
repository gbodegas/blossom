# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the ends of the check-in's restore counter and of its enrollment version.

On temporary databases opened as a start with the check-in on opens them, and with no
application: the counter's growth stops at ``FULL``, for every form of enrollment and for
a reminder's reservation, with nothing changed; a test message adds nothing and is kept
at any counter; a removal still removes above ``FULL`` and at ``LAST``, where the counter
stays; an enrollment version at ``VMAX`` keeps its device and its Stop and refuses the
next enrollment; and a stored version this store cannot have written, found by a running
process, shows no enrollment, refuses a Stop and an enrollment, inserts nothing, and
leaves the removal a parent presses working.
"""

import pathlib
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Final

import pytest

from blossom.stores.check_in import (
    FULL,
    LAST,
    VMAX,
    CheckInStore,
    CounterExhausted,
    Enrolled,
    StartState,
    device_id_of,
)
from tests.support import fixture_clock

DAY: Final = date(2026, 12, 14)
"""A Monday: the household's day at every start here."""
NOW: Final = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
LATER: Final = NOW + timedelta(hours=3)
DATABASE: Final = "blossom.sqlite3"
MARK: Final = "check-in.mark"
BASE: Final = 2**40 + 17
"""The enrollment base every draw here returns."""
PHONE: Final = "https://web.push.apple.com/MadeUpCounterRangeSentinel"
OTHER_PHONE: Final = "https://web.push.apple.com/MadeUpSecondCounterRangeSentinel"
"""Two made-up addresses. Nothing is ever sent to either."""
MISSING: Final = "missing"
"""A stored version that is not there: the row removed."""


def started(folder: pathlib.Path) -> CheckInStore:
    """One start with the check-in on, which must suspend nothing."""
    store, state = CheckInStore.open_checked(
        folder / DATABASE,
        fixture_clock(NOW),
        sample=lambda: (DAY, NOW),
        draw=lambda: BASE,
        event_id=lambda: "0" * 32,
    )
    assert state == StartState("nothing suspended")
    return store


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


def household_at(
    folder: pathlib.Path, counter: int, *, version: object = None, device: bool = True
) -> CheckInStore:
    """A settled household whose database and mark both hold ``counter``, with ``PHONE``
    enrolled unless told otherwise and, when given, the stored enrollment version set as
    an SQLite value; started again, so the store is one a start just opened."""
    store = started(folder)
    if device:
        store.enroll(PHONE, "key", "auth", NOW, replace=False)
    store.close()
    stored(folder, "UPDATE check_in_restore SET counter=?", counter)
    (folder / MARK).write_bytes(b"%d\n" % counter)
    if version is not None:
        stored(folder, "UPDATE check_in_enrollment SET version=?", version)
    return started(folder)


def mark(folder: pathlib.Path) -> bytes:
    """The mark file's bytes."""
    return (folder / MARK).read_bytes()


ENROLLMENTS: Final[dict[str, Callable[[CheckInStore], object]]] = {
    "the same device and keys": lambda store: store.enroll(
        PHONE, "key", "auth", LATER, replace=False
    ),
    "the same device with new keys": lambda store: store.enroll(
        PHONE, "other key", "other auth", LATER, replace=False
    ),
    "a replacement": lambda store: store.enroll(OTHER_PHONE, "key", "auth", LATER, replace=True),
}
"""Each form an enrollment takes beside an enrolled device."""


@pytest.mark.parametrize("counter", [FULL, FULL + 1, LAST - 1, LAST])
@pytest.mark.parametrize("form", list(ENROLLMENTS))
def test_no_enrollment_grows_the_counter_past_full(
    tmp_path: pathlib.Path, form: str, counter: int
) -> None:
    """Every form is refused before anything is written: no row, version, device or mark
    changes."""
    store = household_at(tmp_path, counter)
    before = dump(tmp_path)

    with pytest.raises(CounterExhausted):
        ENROLLMENTS[form](store)

    assert dump(tmp_path) == before
    assert mark(tmp_path) == b"%d\n" % counter
    assert store.counter() == counter
    store.close()


def test_with_no_device_an_enrollment_at_full_is_refused(tmp_path: pathlib.Path) -> None:
    store = household_at(tmp_path, FULL, device=False)
    before = dump(tmp_path)

    with pytest.raises(CounterExhausted):
        store.enroll(PHONE, "key", "auth", LATER, replace=False)

    assert dump(tmp_path) == before
    assert store.device() is None
    store.close()


def test_one_below_full_one_enrollment_succeeds_and_the_next_is_refused(
    tmp_path: pathlib.Path,
) -> None:
    """Growth ends at ``FULL`` exactly, with the mark there."""
    store = household_at(tmp_path, FULL - 1)

    assert store.enroll(PHONE, "key", "auth", LATER, replace=False).result is Enrolled.KEPT
    assert store.counter() == FULL
    assert mark(tmp_path) == b"%d\n" % FULL
    with pytest.raises(CounterExhausted):
        store.enroll(PHONE, "key", "auth", LATER, replace=False)
    assert store.counter() == FULL
    store.close()


@pytest.mark.parametrize("counter", [FULL, LAST])
def test_a_reminder_is_not_kept_past_full_and_a_test_message_is(
    tmp_path: pathlib.Path, counter: int
) -> None:
    """The reminder's reservation is refused with no send, no day mark and no counter
    change. A test message is kept, adds nothing to the counter and marks no day."""
    store = household_at(tmp_path, counter)
    before = dump(tmp_path)

    with pytest.raises(CounterExhausted):
        store.begin_send("reminder", "simulated", LATER, LATER + timedelta(hours=1), day=DAY)

    assert dump(tmp_path) == before
    send_id = store.begin_send("test", "simulated", LATER, LATER + timedelta(minutes=30), day=None)
    assert [send.send_id for send in store.sends()] == [send_id]
    assert store.counter() == counter
    assert mark(tmp_path) == b"%d\n" % counter
    assert store.day(DAY).reminded_at is None
    store.close()


def test_one_below_full_a_reminder_is_kept_and_reaches_full(tmp_path: pathlib.Path) -> None:
    store = household_at(tmp_path, FULL - 1)

    store.begin_send("reminder", "simulated", LATER, LATER + timedelta(hours=1), day=DAY)

    assert store.counter() == FULL
    assert mark(tmp_path) == b"%d\n" % FULL
    assert store.day(DAY).reminded_at == LATER
    store.close()


REMOVALS: Final[dict[str, Callable[[CheckInStore], object]]] = {
    "a stop": lambda store: store.stop(),
    "a stop of the device named": lambda store: store.stop_if(device_id_of(PHONE)),
    "a stop at the current version": lambda store: store.stop_at(
        device_id_of(PHONE), store.enrollment() or 0
    ),
}
"""Each removal a person can press for."""


@pytest.mark.parametrize(("counter", "after"), [(FULL, FULL + 1), (LAST - 1, LAST), (LAST, LAST)])
@pytest.mark.parametrize("removal", list(REMOVALS))
def test_a_removal_still_removes_above_full_and_at_last(
    tmp_path: pathlib.Path, removal: str, counter: int, after: int
) -> None:
    """A removal takes the next number up to ``LAST``; at ``LAST`` the device is removed
    and the counter stays."""
    store = household_at(tmp_path, counter)

    assert REMOVALS[removal](store) is True

    assert store.device() is None
    assert store.counter() == after
    assert mark(tmp_path) == b"%d\n" % after
    store.close()


def test_a_gone_device_is_removed_with_its_answer_above_full(tmp_path: pathlib.Path) -> None:
    """From two below ``FULL``: a reminder kept, a same-device enrollment, then the push
    service's answer that the subscription is gone lands one above ``FULL``, with the
    answer and its hand-over time kept."""
    store = household_at(tmp_path, FULL - 2)

    send_id = store.begin_send("reminder", "simulated", LATER, LATER + timedelta(hours=1), day=DAY)
    assert store.counter() == FULL - 1
    store.enroll(PHONE, "key", "auth", LATER, replace=False)
    assert store.counter() == FULL
    store.keep_answer(
        send_id, "refused", "410", handed_at=LATER, unmark=DAY, gone=device_id_of(PHONE)
    )

    assert store.counter() == FULL + 1
    assert mark(tmp_path) == b"%d\n" % (FULL + 1)
    assert store.device() is None
    (kept,) = store.sends()
    assert (kept.answer, kept.reason, kept.handed_at) == ("refused", "410", LATER)
    store.close()


def test_a_test_message_adds_nothing_on_the_way_to_full(tmp_path: pathlib.Path) -> None:
    """From two below ``FULL``: a test adds zero, an enrollment one, a removal one."""
    store = household_at(tmp_path, FULL - 2)

    store.begin_send("test", "simulated", LATER, LATER + timedelta(minutes=30), day=None)
    assert store.counter() == FULL - 2
    store.enroll(PHONE, "key", "auth", LATER, replace=False)
    assert store.counter() == FULL - 1
    assert store.stop() is True
    assert store.counter() == FULL
    assert store.day(DAY).reminded_at is None
    store.close()


def test_a_version_at_its_bound_keeps_its_device_and_its_stop_and_refuses_an_enrollment(
    tmp_path: pathlib.Path,
) -> None:
    """The enrolled device stays through a refused re-enrollment and a refused
    replacement; its valid Stop succeeds; after it no enrollment does. The counter is
    nowhere near its own end and nothing about it changes on a refusal."""
    store = household_at(tmp_path, 5, version=VMAX)
    before = dump(tmp_path)

    assert store.enrollment() == VMAX
    for form in ENROLLMENTS:
        with pytest.raises(CounterExhausted):
            ENROLLMENTS[form](store)
    assert dump(tmp_path) == before
    assert store.stop_at(device_id_of(PHONE), VMAX) is True
    assert store.counter() == 6
    with pytest.raises(CounterExhausted):
        store.enroll(PHONE, "key", "auth", LATER, replace=False)
    assert store.device() is None
    assert store.enrollment() == VMAX
    store.close()


def test_one_below_its_bound_a_version_takes_one_more_enrollment(tmp_path: pathlib.Path) -> None:
    store = household_at(tmp_path, 5, version=VMAX - 1)

    assert store.enroll(PHONE, "key", "auth", LATER, replace=False).result is Enrolled.KEPT
    assert store.enrollment() == VMAX
    with pytest.raises(CounterExhausted):
        store.enroll(PHONE, "key", "auth", LATER, replace=False)
    assert store.stop_at(device_id_of(PHONE), VMAX) is True
    store.close()


def test_a_counter_at_full_changes_nothing_about_a_healthy_version(tmp_path: pathlib.Path) -> None:
    """The two bounds are apart: at ``FULL`` the version reads as stored and its Stop
    works."""
    store = household_at(tmp_path, FULL)

    assert store.enrollment() == BASE + 1
    assert store.stop_at(device_id_of(PHONE), BASE + 1) is True
    assert store.enrollment() == BASE + 1
    store.close()


@pytest.mark.parametrize("version", ["three", 3.5, -1, VMAX + 1, MISSING])
def test_a_version_the_store_cannot_have_written_found_while_running(
    tmp_path: pathlib.Path, version: object
) -> None:
    """Decided by the stored type and range, never by converting the value: no
    enrollment is shown, a Stop removes nothing, an enrollment is refused and inserts no
    version, and the removal a parent presses still works."""
    store = household_at(tmp_path, 5)
    if version == MISSING:
        stored(tmp_path, "DELETE FROM check_in_enrollment")
    else:
        stored(tmp_path, "UPDATE check_in_enrollment SET version=?", version)
    before = dump(tmp_path)

    assert store.enrollment() is None
    for named in (BASE + 1, 0, 1):
        assert store.stop_at(device_id_of(PHONE), named) is False
    for form in ENROLLMENTS:
        with pytest.raises(CounterExhausted):
            ENROLLMENTS[form](store)
    assert dump(tmp_path) == before
    assert store.device() is not None

    assert store.stop() is True
    assert store.device() is None
    assert store.counter() == 6
    with pytest.raises(CounterExhausted):
        store.enroll(PHONE, "key", "auth", LATER, replace=False)
    assert store.enrollment() is None
    store.close()
