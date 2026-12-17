# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in store: what it keeps across a restart, what a later write may
change, and that it stays inside its own tables."""

import hashlib
import pathlib
import sqlite3
from datetime import UTC, date, datetime, timedelta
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
    }
    with sqlite3.connect(path) as raw:
        columns = {
            table: [str(row[1]) for row in raw.execute(f"PRAGMA table_info({table})")]
            for table in CHECK_IN_TABLES
        }
    assert columns == {
        "check_in_days": ["day", "reminded_at", "version"],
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
