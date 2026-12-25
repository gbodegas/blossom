# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in store: what it keeps across a restart, what a later write may
change, and that it stays inside its own tables."""

import hashlib
import pathlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from blossom.clock import FrozenClock
from blossom.stores.check_in import (
    KEPT_DAYS,
    LIST,
    SAVED,
    SENDS_KEPT,
    STOPPED,
    TEST_EVERY,
    CheckInStore,
    DayRecord,
    NotBegun,
    Subscription,
)
from blossom.stores.project_state import ProjectStateStore

NOW = datetime(2026, 12, 10, 23, 30, tzinfo=UTC)
DAY = date(2026, 12, 10)
ENDPOINT = "https://web.push.apple.com/made-up-one"
OTHER_ENDPOINT = "https://web.push.apple.com/made-up-two"


def opened(tmp_path: pathlib.Path) -> CheckInStore:
    """The store on a file under the test's own folder."""
    return CheckInStore.open(tmp_path / "state.sqlite3", FrozenClock(NOW, ZoneInfo("UTC")))


CHECK_IN_TABLES = ("check_in_days", "check_in_records", "check_in_saves", "check_in_saved_rows")
"""The four tables a check-in is kept in."""


def a_day_of_everything(path: pathlib.Path, day: date, key: str) -> None:
    """Put one row for ``day`` in each of the four tables, as a save of that day leaves them."""
    with sqlite3.connect(path) as raw:
        raw.execute(
            "INSERT INTO check_in_days (day, reminded_at, version) VALUES (?, ?, 2)",
            (day.isoformat(), NOW.isoformat()),
        )
        raw.execute(
            "INSERT INTO check_in_records VALUES (?, ?, 'list')", (day.isoformat(), NOW.isoformat())
        )
        raw.execute(
            "INSERT INTO check_in_saves VALUES (?, 'saved', ?, ?, 'digest')",
            (key, day.isoformat(), NOW.isoformat()),
        )
        raw.execute(
            "INSERT INTO check_in_saved_rows VALUES (?, 'a', 'r1', NULL, NULL, 'done', NULL, 1)",
            (key,),
        )


def kept_in(path: pathlib.Path) -> dict[str, list[str]]:
    """The first column of every row in each of the four tables: a day or a save key."""
    with sqlite3.connect(path) as raw:
        return {
            table: sorted(
                str(first)
                for (first, *_) in raw.execute(f"SELECT * FROM {table}")  # noqa: S608
            )
            for table in CHECK_IN_TABLES
        }


def test_a_restart_keeps_the_device_the_day_the_key_and_the_sign_in_cutoff(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    made: list[str] = []

    def make() -> str:
        made.append("made")
        return f"key-{len(made)}"

    assert store.signing_key(make) == "key-1"
    assert store.signing_key(make) == "key-1"
    device = store.enroll(ENDPOINT, "point", "secret", NOW, replace=False).device
    assert store.mark_reminded(DAY, NOW) is True
    store.end_her_sign_ins(NOW)
    store.note_refresh(device.device_id, NOW)
    store.drop_next_response()
    store.close()

    again = opened(tmp_path)
    assert again.signing_key(make) == "key-1"
    assert made == ["made"]
    assert again.device() == device
    kept = again.day(DAY)
    assert (kept.reminded_at, kept.version) == (NOW, 0)
    assert again.sign_ins_end_before() == int(NOW.timestamp())
    assert again.refreshes() == []
    assert again.take_drop() is False
    again.close()


def test_enrolling_replaces_the_device_and_its_id_is_the_endpoints_digest(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    assert store.device() is None
    first = store.enroll(ENDPOINT, "point", "secret", NOW, replace=False).device
    assert first.device_id == hashlib.sha256(ENDPOINT.encode()).hexdigest()
    assert (first.enrolled_at, first.last_test_at) == (NOW, None)
    later = NOW + timedelta(hours=1)
    second = store.enroll(OTHER_ENDPOINT, "point-2", "secret-2", later, replace=True).device
    assert store.device() == second
    assert second.endpoint == OTHER_ENDPOINT
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        assert raw.execute("SELECT COUNT(*) FROM check_in_device").fetchone() == (1,)
    store.close()


def test_stop_removes_the_device_and_stop_if_only_the_one_named(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    assert store.stop() is False
    first = store.enroll(ENDPOINT, "point", "secret", NOW, replace=False).device
    second = store.enroll(OTHER_ENDPOINT, "point", "secret", NOW, replace=True).device
    assert store.stop_if(first.device_id) is False
    assert store.device() == second
    assert store.stop_if(second.device_id) is True
    assert store.device() is None
    store.enroll(ENDPOINT, "point", "secret", NOW, replace=False)
    assert store.stop() is True
    assert store.device() is None
    store.close()


def test_a_test_is_allowed_once_a_minute_by_the_stored_time(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    assert store.test_allowed(NOW) is False
    store.enroll(ENDPOINT, "point", "secret", NOW, replace=False)
    assert store.test_allowed(NOW) is True
    store.note_test(NOW)
    assert store.test_allowed(NOW + TEST_EVERY - timedelta(seconds=1)) is False
    store.close()
    again = opened(tmp_path)
    assert again.test_allowed(NOW + TEST_EVERY - timedelta(seconds=1)) is False
    assert again.test_allowed(NOW + TEST_EVERY) is True
    again.close()


def test_a_day_is_reminded_once_and_a_reminder_leaves_its_version_alone(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    blank = store.day(DAY)
    assert (blank.reminded_at, blank.version) == (None, 0)
    assert store.mark_reminded(DAY, NOW) is True
    assert store.mark_reminded(DAY, NOW + timedelta(hours=1)) is False
    assert store.day(DAY).reminded_at == NOW
    store.clear_reminded(DAY)
    assert store.day(DAY).reminded_at is None
    assert store.mark_reminded(DAY, NOW + timedelta(hours=2)) is True
    assert store.day(DAY).version == 0
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        raw.execute("UPDATE check_in_days SET version = 4")
    store.clear_reminded(DAY)
    assert store.mark_reminded(DAY, NOW) is True
    assert store.day(DAY).version == 4
    store.close()


def test_clearing_a_day_removes_its_row_record_saves_and_saved_rows_only(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    before = DAY - timedelta(days=1)
    a_day_of_everything(path, before, "key-before")
    a_day_of_everything(path, DAY, "key-today")

    store.clear_day(DAY)

    assert kept_in(path) == {
        "check_in_days": [before.isoformat()],
        "check_in_records": [before.isoformat()],
        "check_in_saves": ["key-before"],
        "check_in_saved_rows": ["key-before"],
    }
    cleared = store.day(DAY)
    assert (cleared.reminded_at, cleared.version) == (None, 0)
    assert store.day(before).version == 2
    store.close()


def test_sends_keep_the_newest_twenty_and_their_answers(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    ids = [
        store.record_send(
            "reminder",
            "apple",
            NOW + timedelta(minutes=count),
            NOW + timedelta(minutes=count, hours=1),
        )
        for count in range(SENDS_KEPT + 3)
    ]
    store.record_answer(ids[-1], "refused", "410 gone")
    store.record_answer(ids[-2], "accepted", None)
    sends = store.sends()
    assert [send.send_id for send in sends] == list(reversed(ids))[:SENDS_KEPT]
    assert (sends[0].kind, sends[0].answer, sends[0].reason) == ("reminder", "refused", "410 gone")
    assert (sends[1].answer, sends[1].reason) == ("accepted", None)
    assert (sends[2].answer, sends[2].reason) == ("unknown", None)
    assert {send.via for send in sends} == {"apple"}
    store.record_send("test", "simulated", NOW, NOW)
    assert [send.via for send in store.sends()][:2] == ["simulated", "apple"]
    assert sends[0].sent_at == NOW + timedelta(minutes=SENDS_KEPT + 2)
    assert sends[0].expires_at == NOW + timedelta(minutes=SENDS_KEPT + 2, hours=1)
    store.close()


def kept_rows(tmp_path: pathlib.Path) -> list[tuple[int, str]]:
    """The id and the kind of every send row in the file, oldest first."""
    with closing(sqlite3.connect(tmp_path / "state.sqlite3")) as raw:
        return raw.execute("SELECT send_id, kind FROM check_in_sends ORDER BY send_id").fetchall()


@pytest.mark.parametrize("tests_after", [19, 40])
def test_test_sends_never_push_a_reminder_out_of_the_kept_reminders(
    tmp_path: pathlib.Path, tests_after: int
) -> None:
    """Two reminders, then more tests than are kept: the reading by kind still gives both
    reminders with their answers, and the reading the pages use is the newest of any kind."""
    store = opened(tmp_path)
    first = store.record_send("reminder", "apple", NOW, NOW + timedelta(hours=1))
    store.record_answer(first, "refused", "403 BadJwtToken")
    again = NOW + timedelta(minutes=5)
    second = store.record_send("reminder", "apple", again, again + timedelta(hours=1))
    store.record_answer(second, "accepted", None)
    tests = [
        store.record_send("test", "simulated", NOW + timedelta(minutes=6 + count), NOW)
        for count in range(tests_after)
    ]
    reminders = store.sends_of("reminder")
    assert [(send.send_id, send.kind, send.answer) for send in reminders] == [
        (second, "reminder", "accepted"),
        (first, "reminder", "refused"),
    ]
    assert (reminders[0].sent_at, reminders[1].reason) == (again, "403 BadJwtToken")
    newest = list(reversed([first, second, *tests]))[:SENDS_KEPT]
    assert [send.send_id for send in store.sends()] == newest
    assert [send.send_id for send in store.sends_of("test")] == list(reversed(tests))[:SENDS_KEPT]
    assert store.sends_of("neither") == []
    store.close()
    # Kept in the file too: a store opened afresh reads the same two reminders.
    store = opened(tmp_path)
    assert [send.send_id for send in store.sends_of("reminder")] == [second, first]
    store.close()


def test_each_kind_keeps_its_newest_twenty_and_no_more(tmp_path: pathlib.Path) -> None:
    """The file never holds more than ``SENDS_KEPT`` rows of a kind: the oldest reminder
    leaves when a newer one is kept, and the oldest test when a newer test is."""
    store = opened(tmp_path)
    reminders = [
        store.record_send("reminder", "apple", NOW + timedelta(minutes=count), NOW)
        for count in range(SENDS_KEPT + 2)
    ]
    tests = [
        store.record_send("test", "simulated", NOW + timedelta(hours=1, minutes=count), NOW)
        for count in range(SENDS_KEPT + 5)
    ]
    assert [send.send_id for send in store.sends_of("reminder")] == list(reversed(reminders[2:]))
    assert [send.send_id for send in store.sends_of("test")] == list(reversed(tests[5:]))
    assert kept_rows(tmp_path) == [
        *((send_id, "reminder") for send_id in reminders[2:]),
        *((send_id, "test") for send_id in tests[5:]),
    ]
    # Twenty-three more of each, a reminder and a test in turn: exactly the newest twenty
    # of each stay, and the reading of the two kinds together gives the newest twenty.
    mixed = [
        (store.record_send(kind, "simulated", NOW + timedelta(hours=2, minutes=count), NOW), kind)
        for count in range(SENDS_KEPT + 3)
        for kind in ("reminder", "test")
    ]
    newest = list(reversed(mixed[6:]))
    assert [send.send_id for send in store.sends_of("reminder")] == [
        send_id for send_id, kind in newest if kind == "reminder"
    ]
    assert [send.send_id for send in store.sends_of("test")] == [
        send_id for send_id, kind in newest if kind == "test"
    ]
    assert len(store.sends_of("reminder")) == len(store.sends_of("test")) == SENDS_KEPT
    assert [send.send_id for send in store.sends()] == [
        send_id for send_id, _ in newest[:SENDS_KEPT]
    ]
    store.close()
    assert kept_rows(tmp_path) == mixed[6:]


def test_the_sweep_keeps_seven_days_and_removes_the_eighth(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    edge = DAY - timedelta(days=KEPT_DAYS)
    past = edge - timedelta(days=1)
    a_day_of_everything(path, past, "key-past")
    a_day_of_everything(path, edge, "key-edge")

    store.sweep(DAY)

    assert kept_in(path) == {
        "check_in_days": [edge.isoformat()],
        "check_in_records": [edge.isoformat()],
        "check_in_saves": ["key-edge"],
        "check_in_saved_rows": ["key-edge"],
    }
    assert store.day(edge).reminded_at == NOW
    store.sweep(DAY + timedelta(days=1))
    assert kept_in(path) == {table: [] for table in CHECK_IN_TABLES}
    store.close()


def test_a_reminder_mark_sweeps_nothing_and_the_policy_names_what_is_kept(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    a_day_of_everything(path, DAY - timedelta(days=KEPT_DAYS + 1), "key-past")

    store.mark_reminded(DAY, NOW)

    assert kept_in(path)["check_in_saves"] == ["key-past"]
    assert "seven days" in CheckInStore.retention_policy
    assert "acknowledgment" not in CheckInStore.retention_policy
    store.close()


def test_refreshes_and_the_dropped_response_are_held_in_memory(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    for count in range(10):
        store.note_refresh(f"device-{count}" if count else None, NOW + timedelta(minutes=count))
    kept = store.refreshes()
    assert len(kept) == 8
    assert kept[0] == ("device-9", NOW + timedelta(minutes=9))
    assert kept[-1] == ("device-2", NOW + timedelta(minutes=2))
    assert store.take_drop() is False
    store.drop_next_response()
    assert store.take_drop() is True
    assert store.take_drop() is False
    store.close()


def test_the_store_makes_and_writes_only_its_own_tables(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "state.sqlite3"
    clock = FrozenClock(NOW, ZoneInfo("UTC"))
    record = ProjectStateStore.initialize(path, clock)
    record.close()

    def others() -> dict[str, int]:
        with sqlite3.connect(path) as raw:
            names = [
                str(name)
                for (name,) in raw.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'check!_in!_%' ESCAPE '!'"
                )
            ]
            return {
                name: int(raw.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])  # noqa: S608
                for name in names
            }

    before = others()
    assert before
    store = CheckInStore.open(path, clock)
    store.signing_key(lambda: "key")
    device = store.enroll(ENDPOINT, "point", "secret", NOW, replace=False).device
    store.note_test(NOW)
    store.mark_reminded(DAY, NOW)
    store.record_answer(store.record_send("test", "apple", NOW, NOW), "accepted", None)
    store.end_her_sign_ins(NOW)
    store.clear_reminded(DAY)
    store.clear_day(DAY)
    store.stop_if(device.device_id)
    store.sweep(DAY)
    store.close()
    assert others() == before
    with sqlite3.connect(path) as raw:
        made = {
            str(name)
            for (name,) in raw.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'check!_in!_%' ESCAPE '!'"
            )
        }
    assert {name for name in made if not name.startswith("sqlite_")} == {
        "check_in_keys",
        "check_in_device",
        "check_in_days",
        "check_in_records",
        "check_in_saves",
        "check_in_saved_rows",
        "check_in_sends",
        "check_in_switches",
        "check_in_enrollment",
        "check_in_restore",
    }
    with sqlite3.connect(path) as raw:
        columns = {
            table: [str(row[1]) for row in raw.execute(f"PRAGMA table_info({table})")]
            for table in CHECK_IN_TABLES
        }
    assert columns == {
        "check_in_days": ["day", "reminded_at", "version", "reminded_by"],
        "check_in_records": ["day", "checked_in_at", "how"],
        "check_in_saves": ["save_key", "state", "day", "at", "digest"],
        "check_in_saved_rows": [
            "save_key",
            "assignment_id",
            "work_report_id",
            "hand_in_event_id",
            "undone_at",
            "work_after",
            "hand_in_after",
            "kept",
        ],
    }


def test_a_saved_row_is_one_for_each_save_key_and_a_check_in_is_made_by_the_list(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    a_day_of_everything(path, DAY, "key-today")

    with sqlite3.connect(path) as raw, pytest.raises(sqlite3.IntegrityError):
        raw.execute(
            "INSERT INTO check_in_saved_rows VALUES ('key-today', 'b', NULL, 'h1', NULL, NULL, "
            "'turned_in', 0)"
        )

    assert LIST == "list"
    assert (SAVED, STOPPED) == ("saved", "stopped")
    store.close()


# ------------------------------------------------------------------ whose mark a refusal clears

KEPT_NOW = NOW.isoformat()
"""``NOW`` as the tables keep it."""
OLD_DAYS = (
    "CREATE TABLE check_in_days (day TEXT PRIMARY KEY, reminded_at TEXT, "
    "version INTEGER NOT NULL DEFAULT 0)"
)
"""The days table as a store file made without the mark's owner holds it."""


def begun(store: CheckInStore, day: date, at: datetime = NOW) -> int:
    """A reminder for ``day`` kept before its hand-over, as a press keeps it; its id."""
    return store.begin_send("reminder", "simulated", at, at + timedelta(hours=1), day=day)


def refused(store: CheckInStore, send_id: int, day: date, *, gone: str | None = None) -> None:
    """The push service's refusal of one reminder for ``day``, kept as the route keeps it."""
    store.keep_answer(send_id, "refused", "403 BadJwtToken", unmark=day, gone=gone)


def mark_of(path: pathlib.Path, day: date) -> tuple[str | None, int | None] | None:
    """The day row's mark and the send it names as the mark's owner, or ``None`` with no row."""
    with closing(sqlite3.connect(path)) as raw:
        row = raw.execute(
            "SELECT reminded_at, reminded_by FROM check_in_days WHERE day=?", (day.isoformat(),)
        ).fetchone()
    return None if row is None else (row[0], row[1])


def days_columns(path: pathlib.Path) -> list[str]:
    """The columns of the days table, in order."""
    with closing(sqlite3.connect(path)) as raw:
        return [str(row[1]) for row in raw.execute("PRAGMA table_info(check_in_days)")]


def test_a_refusal_for_one_day_clears_only_that_days_own_mark(tmp_path: pathlib.Path) -> None:
    """A's refusal for day D leaves D+1, marked by C, alone, and clears D's mark only while A
    is the send that set it."""
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    after = DAY + timedelta(days=1)
    a = begun(store, DAY)
    c = begun(store, after)
    refused(store, a, DAY)
    assert mark_of(path, DAY) == (None, None)
    assert mark_of(path, after) == (KEPT_NOW, c)

    a = begun(store, DAY)
    store.clear_day(DAY)
    b = begun(store, DAY)
    refused(store, a, DAY)
    assert mark_of(path, DAY) == (KEPT_NOW, b)
    assert mark_of(path, after) == (KEPT_NOW, c)
    store.close()


def test_whose_mark_it_is_is_read_from_the_day_row_after_the_sends_are_pruned(
    tmp_path: pathlib.Path,
) -> None:
    """More than ``SENDS_KEPT`` sends after A, B and C: none of the three is kept in the
    history, and each refusal still clears only the mark its own send set."""
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    after = DAY + timedelta(days=1)
    a = begun(store, DAY)
    store.clear_day(DAY)
    b = begun(store, DAY)
    c = begun(store, after)
    for _ in range(SENDS_KEPT + 1):
        store.record_send("reminder", "simulated", NOW, NOW + timedelta(minutes=1))
    assert {a, b, c}.isdisjoint(send.send_id for send in store.sends())
    assert {a, b, c}.isdisjoint(send.send_id for send in store.sends_of("reminder"))

    refused(store, a, DAY)
    assert mark_of(path, DAY) == (KEPT_NOW, b)
    refused(store, c, after)
    assert mark_of(path, after) == (None, None)
    refused(store, b, DAY)
    assert mark_of(path, DAY) == (None, None)
    store.close()


def test_a_mark_with_no_owner_is_kept_through_every_refusal(tmp_path: pathlib.Path) -> None:
    """A mark made by ``mark_reminded`` names no send. A reminder begun on that day takes
    nothing over, and no refusal clears the mark."""
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    assert store.mark_reminded(DAY, NOW) is True
    assert mark_of(path, DAY) == (KEPT_NOW, None)
    a = store.record_send("reminder", "simulated", NOW, NOW + timedelta(hours=1))
    refused(store, a, DAY)
    b = begun(store, DAY, NOW + timedelta(minutes=5))
    assert mark_of(path, DAY) == (KEPT_NOW, None)
    refused(store, b, DAY)
    assert mark_of(path, DAY) == (KEPT_NOW, None)
    assert store.day(DAY).reminded_at == NOW
    store.close()


def test_a_refusal_whose_answer_cannot_be_kept_changes_nothing(tmp_path: pathlib.Path) -> None:
    """The answer, the mark's clearing and the gone device's removal are one transaction: a
    store that fails partway keeps none of them, so A's mark and its owner stand."""
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    device = store.enroll(ENDPOINT, "point", "secret", NOW, replace=False).device
    a = begun(store, DAY)
    with closing(sqlite3.connect(path)) as raw:
        raw.execute(
            "CREATE TRIGGER made_up_failure BEFORE DELETE ON check_in_device "
            "BEGIN SELECT RAISE(ABORT, 'made-up failure'); END"
        )
        raw.commit()

    with pytest.raises(sqlite3.IntegrityError):
        refused(store, a, DAY, gone=device.device_id)

    assert mark_of(path, DAY) == (KEPT_NOW, a)
    assert [(send.send_id, send.answer) for send in store.sends()] == [(a, "unknown")]
    assert store.device() == device
    store.close()


def test_a_gone_device_is_removed_whoever_owns_the_mark(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    device = store.enroll(ENDPOINT, "point", "secret", NOW, replace=False).device
    a = begun(store, DAY)
    store.clear_day(DAY)
    b = begun(store, DAY)
    refused(store, a, DAY, gone=device.device_id)
    assert store.device() is None
    assert mark_of(path, DAY) == (KEPT_NOW, b)
    store.enroll(ENDPOINT, "point", "secret", NOW, replace=False)
    refused(store, b, DAY, gone=device.device_id)
    assert store.device() is None
    assert mark_of(path, DAY) == (None, None)
    store.close()


def test_an_old_store_file_gains_the_owner_column_and_keeps_its_marks(
    tmp_path: pathlib.Path,
) -> None:
    """A file whose days table has no owner column, with a mark: opening it adds the column
    last, the mark is kept with no owner, a refusal does not clear it, and a second opening
    changes nothing."""
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as raw:
        raw.execute(OLD_DAYS)
        raw.execute(
            "INSERT INTO check_in_days (day, reminded_at, version) VALUES (?, ?, 3)",
            (DAY.isoformat(), KEPT_NOW),
        )
        raw.commit()

    store = opened(tmp_path)
    assert days_columns(path) == ["day", "reminded_at", "version", "reminded_by"]
    assert mark_of(path, DAY) == (KEPT_NOW, None)
    assert store.day(DAY) == DayRecord(reminded_at=NOW, version=3)
    a = begun(store, DAY, NOW + timedelta(minutes=5))
    refused(store, a, DAY)
    assert mark_of(path, DAY) == (KEPT_NOW, None)
    store.close()

    again = opened(tmp_path)
    assert days_columns(path) == ["day", "reminded_at", "version", "reminded_by"]
    assert again.day(DAY) == DayRecord(reminded_at=NOW, version=3)
    again.close()


def test_clearing_a_day_and_the_sweep_take_the_owner_with_the_mark(
    tmp_path: pathlib.Path,
) -> None:
    """The first reminder of an unmarked day owns its mark and a later one takes nothing
    over; Clear today and the sweep remove the row, owner and all, and the next reminder
    after Clear today owns the new mark. A test names no day and touches none. Taking a
    mark back by hand takes its owner with it, so a mark made by hand afterwards has none."""
    store = opened(tmp_path)
    path = tmp_path / "state.sqlite3"
    a = begun(store, DAY)
    begun(store, DAY, NOW + timedelta(minutes=5))
    assert mark_of(path, DAY) == (KEPT_NOW, a)
    store.clear_day(DAY)
    assert mark_of(path, DAY) is None
    later = NOW + timedelta(hours=1)
    c = begun(store, DAY, later)
    store.begin_send("test", "simulated", later, later + timedelta(minutes=1), day=None)
    assert mark_of(path, DAY) == (later.isoformat(), c)
    old = DAY - timedelta(days=KEPT_DAYS + 1)
    begun(store, old)
    store.sweep(DAY)
    assert mark_of(path, old) is None
    assert mark_of(path, DAY) == (later.isoformat(), c)
    store.clear_reminded(DAY)
    assert mark_of(path, DAY) == (None, None)
    store.mark_reminded(DAY, later)
    assert mark_of(path, DAY) == (later.isoformat(), None)
    store.close()


OPENS = datetime(2026, 12, 11, 1, 30, tzinfo=UTC)
CLOSES = OPENS + timedelta(hours=1)
EXPIRES = OPENS + timedelta(minutes=90)
HANDED = OPENS + timedelta(seconds=4, microseconds=600_000)
"""An evening's three bounds as absolute instants, and a hand-over time with its fraction."""


def scheduled(store: CheckInStore, day: date = DAY, at: datetime = OPENS) -> int:
    """Keep one scheduled reminder for ``day`` with the evening's bounds; its id."""
    return store.begin_send(
        "reminder", "simulated", at, EXPIRES, day=day, opens_at=OPENS, closes_at=CLOSES
    )


def test_a_scheduled_reminder_keeps_its_day_and_bounds_and_its_answer_the_hand_over_time(
    tmp_path: pathlib.Path,
) -> None:
    """The day and the three bounds are kept with the reservation and read back across a
    restart; the hand-over time is empty until an answer is kept and then holds its
    fraction of a second. A manual reminder has its day and no bounds; a test has none of
    them."""
    store = opened(tmp_path)
    first = scheduled(store)
    manual = store.begin_send("reminder", "simulated", OPENS, EXPIRES, day=DAY)
    test = store.begin_send("test", "simulated", OPENS, EXPIRES, day=None)
    store.keep_answer(first, "refused", "403", handed_at=HANDED, unmark=DAY, gone=None)
    store.close()

    store = opened(tmp_path)
    by_id = {send.send_id: send for send in store.sends()}
    assert (
        by_id[first].day,
        by_id[first].opens_at,
        by_id[first].closes_at,
        by_id[first].expires_at,
        by_id[first].handed_at,
        by_id[first].answer,
    ) == (DAY, OPENS, CLOSES, EXPIRES, HANDED, "refused")
    assert (by_id[manual].day, by_id[manual].opens_at, by_id[manual].closes_at) == (
        DAY,
        None,
        None,
    )
    assert by_id[manual].handed_at is None
    assert (by_id[test].day, by_id[test].opens_at, by_id[test].closes_at) == (None, None, None)
    store.close()


def test_a_reservation_never_handed_over_is_withdrawn_with_its_own_mark_only(
    tmp_path: pathlib.Path,
) -> None:
    """The row leaves and the day's mark with it, since the row owned it. The counter is
    neither lowered nor raised, and a test kept in between stays."""
    store = opened(tmp_path)
    reserved = scheduled(store)
    test = store.begin_send("test", "simulated", OPENS, EXPIRES, day=None)
    counter = store.counter()

    assert store.withdraw_send(reserved, DAY) is True

    assert [send.send_id for send in store.sends()] == [test]
    assert store.day(DAY).reminded_at is None
    assert store.counter() == counter
    assert store.withdraw_send(reserved, DAY) is False
    store.close()


def test_a_withdrawal_keeps_a_mark_another_send_or_no_send_owns(tmp_path: pathlib.Path) -> None:
    """A mark set before the reservation names no send or another one, and stays."""
    store = opened(tmp_path)
    store.mark_reminded(DAY, NOW)
    reserved = scheduled(store)

    assert store.withdraw_send(reserved, DAY) is True

    assert store.day(DAY).reminded_at == NOW
    assert store.sends() == []
    store.close()


@pytest.mark.parametrize(
    "case", ["a wrong id", "an answered row", "a handed row", "another day", "a test row"]
)
def test_a_withdrawal_that_does_not_fit_changes_nothing_and_says_so(
    tmp_path: pathlib.Path, case: str
) -> None:
    """Only a reminder for that day, unanswered and never handed over, is withdrawn."""
    store = opened(tmp_path)
    reserved = scheduled(store)
    test = store.begin_send("test", "simulated", OPENS, EXPIRES, day=None)
    named, day = reserved, DAY
    if case == "a wrong id":
        named = reserved + 100
    elif case == "an answered row":
        store.keep_answer(reserved, "accepted", None, unmark=None, gone=None)
    elif case == "a handed row":
        store.keep_answer(reserved, "unknown", None, handed_at=HANDED, unmark=None, gone=None)
    elif case == "another day":
        day = DAY + timedelta(days=1)
    else:
        named = test
    before = (store.sends(), store.day(DAY), store.counter())

    assert store.withdraw_send(named, day) is False

    assert (store.sends(), store.day(DAY), store.counter()) == before
    store.close()


def test_the_reminders_that_count_for_a_day_are_its_own_and_undated_ones_sent_on_it(
    tmp_path: pathlib.Path,
) -> None:
    """Oldest first: each reminder kept for the day; and each kept with no day whose
    time, in the zone handed in, falls on the day or on the real date of the reading. A
    reminder of another day, an undated one of another date, and a test count for
    nothing."""
    path = tmp_path / "state.sqlite3"
    store = opened(tmp_path)
    eastern = ZoneInfo("America/New_York")
    monday, tuesday, wednesday = date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16)
    late_monday = datetime(2026, 12, 15, 4, 30, tzinfo=UTC)
    undated_monday = store.record_send("reminder", "simulated", late_monday, EXPIRES)
    first = scheduled(store, monday, late_monday)
    second = scheduled(store, monday, late_monday + timedelta(minutes=5))
    other_day = scheduled(store, tuesday, late_monday)
    store.begin_send("test", "simulated", late_monday, EXPIRES, day=None)
    with closing(sqlite3.connect(path)) as raw:
        assert raw.execute(
            "SELECT day FROM check_in_sends WHERE send_id=?", (undated_monday,)
        ).fetchone() == (None,)

    def counted(day: date, real: date, zone: ZoneInfo = eastern) -> list[int]:
        return [send.send_id for send in store.reminders_for(day, real, zone=zone)]

    assert counted(monday, monday) == [undated_monday, first, second]
    assert counted(monday, wednesday) == [undated_monday, first, second]
    assert counted(wednesday, monday) == [undated_monday]
    assert counted(tuesday, tuesday) == [other_day]
    assert counted(tuesday, tuesday, ZoneInfo("UTC")) == [undated_monday, other_day]
    assert counted(wednesday, wednesday) == []
    store.close()


def test_a_send_table_made_without_the_new_columns_gains_them_empty(
    tmp_path: pathlib.Path,
) -> None:
    """A store file whose sends and restore tables are the older shape: each added column
    arrives empty, the rows stay, and a second open adds nothing."""
    path = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute(
            "CREATE TABLE check_in_sends (send_id INTEGER PRIMARY KEY, sent_at TEXT NOT NULL, "
            "kind TEXT NOT NULL, via TEXT NOT NULL, answer TEXT NOT NULL, reason TEXT, "
            "expires_at TEXT NOT NULL)"
        )
        raw.execute(
            "INSERT INTO check_in_sends VALUES (1, ?, 'reminder', 'simulated', 'refused', "
            "'403', ?)",
            (OPENS.isoformat(), EXPIRES.isoformat()),
        )
        raw.execute(
            "CREATE TABLE check_in_restore (slot INTEGER PRIMARY KEY CHECK (slot = 1), "
            "counter INTEGER NOT NULL)"
        )
        raw.execute("INSERT INTO check_in_restore VALUES (1, 4)")

    def shape() -> tuple[list[str], list[tuple[object, ...]], list[tuple[object, ...]]]:
        with closing(sqlite3.connect(path)) as raw:
            return (
                [str(row[1]) for row in raw.execute("PRAGMA table_info(check_in_sends)")]
                + [str(row[1]) for row in raw.execute("PRAGMA table_info(check_in_restore)")],
                raw.execute("SELECT * FROM check_in_sends").fetchall(),
                raw.execute("SELECT * FROM check_in_restore").fetchall(),
            )

    store = opened(tmp_path)
    (kept,) = store.sends()
    assert (kept.day, kept.opens_at, kept.closes_at, kept.handed_at) == (None, None, None, None)
    assert store.recovery_on_record() is None
    assert store.counter() == 4
    store.close()
    once = shape()
    assert once[0][7:11] == ["day", "opens_at", "closes_at", "handed_at"]
    assert once[0][-3:] == ["settled", "suspended_day", "suspended_event"]
    assert once[1] == [
        (1, OPENS.isoformat(), "reminder", "simulated", "refused", "403", EXPIRES.isoformat())
        + (None,) * 4
    ]
    assert once[2] == [(1, 4, None, None, None)]
    opened(tmp_path).close()
    assert shape() == once


def enrolled_for(store: CheckInStore) -> Subscription:
    """Enroll the made-up device; what a message made for it now is made for."""
    device = store.enroll(ENDPOINT, "key", "auth", NOW, replace=False).device
    return device.subscription(store.enrollment())


@pytest.mark.parametrize("fails", ["before it began", "after it began", "not at all"])
def test_a_send_lets_go_only_of_the_lock_it_still_has(tmp_path: pathlib.Path, fails: str) -> None:
    """The call has the lock until it says the send began, and saying so again does nothing.
    Another writer that has the lock by the time the call ends, or fails, keeps it. A call
    that fails before the send began leaves the lock free."""
    store = opened(tmp_path)
    made_for = enrolled_for(store)
    lock = store._lock

    def call(begun: Callable[[], None]) -> str:
        assert lock.locked()
        if fails == "before it began":
            raise RuntimeError
        begun()
        assert not lock.locked()
        assert lock.acquire(blocking=False)
        begun()
        assert lock.locked()
        if fails == "after it began":
            raise RuntimeError
        return "sent"

    if fails == "not at all":
        assert store.begin_send_for(made_for, call) == "sent"
    else:
        with pytest.raises(RuntimeError):
            store.begin_send_for(made_for, call)

    assert lock.locked() == (fails != "before it began")
    if lock.locked():
        lock.release()
    store.close()


def test_a_closed_store_begins_no_send_and_is_not_touched(tmp_path: pathlib.Path) -> None:
    """Admission is closed and then the connection: the answer is that it is closed, where a
    look at the connection would raise. The lock is free afterward."""
    store = opened(tmp_path)
    made_for = enrolled_for(store)
    store.close_admission()
    store.close()

    assert store.begin_send_for(made_for, lambda _: pytest.fail("called")) is NotBegun.CLOSED

    assert not store._lock.locked()


@pytest.mark.parametrize("field", ["endpoint", "p256dh", "auth", "version"])
def test_a_send_begins_only_for_the_whole_enrollment_it_was_made_for(
    tmp_path: pathlib.Path, field: str
) -> None:
    """The address, each key and the version are each compared, and with none enrolled
    nothing matches."""
    store = opened(tmp_path)
    made_for = enrolled_for(store)
    other: dict[str, Any] = {field: 0 if field == "version" else "another"}

    def refused(_: Callable[[], None]) -> None:
        pytest.fail("called")

    assert store.begin_send_for(replace(made_for, **other), refused) is NotBegun.REVOKED
    assert store.begin_send_for(made_for, lambda _: "sent") == "sent"
    store.stop()
    assert store.begin_send_for(made_for, refused) is NotBegun.REVOKED
    assert not store._lock.locked()
    store.close()


def test_what_a_message_was_made_for_shows_no_address_and_no_key(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    made_for = enrolled_for(store)
    assert repr(made_for) == f"Subscription(version={store.enrollment()})"
    store.close()


@pytest.mark.parametrize("case", ["its own", "a reminder", "an answered test", "another test"])
def test_a_test_message_taken_back_leaves_everything_but_its_own_row(
    tmp_path: pathlib.Path, case: str
) -> None:
    """With no day named only an unanswered test with that id is taken back. The minute
    between tests, the counter, the day's mark and every other row stay."""
    store = opened(tmp_path)
    enrolled_for(store)
    reserved = scheduled(store)
    other = store.begin_send("test", "simulated", NOW, EXPIRES, day=None)
    test = store.begin_send("test", "simulated", NOW, EXPIRES, day=None)
    if case == "an answered test":
        store.keep_answer(test, "accepted", None, unmark=None, gone=None)
    named = {"a reminder": reserved, "another test": test + 100}.get(case, test)
    before = (store.sends(), store.day(DAY), store.counter(), store.device())
    assert not store.test_allowed(NOW)

    assert store.withdraw_send(named, None) is (case == "its own")

    left = [send for send in before[0] if case != "its own" or send.send_id != test]
    assert (store.sends(), store.day(DAY), store.counter(), store.device()) == (left, *before[1:])
    assert {reserved, other} <= {send.send_id for send in store.sends()}
    assert not store.test_allowed(NOW)
    store.close()
