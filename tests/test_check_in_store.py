# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in store: what it keeps across a restart, what a later write may
change, and that it stays inside its own tables."""

import hashlib
import pathlib
import sqlite3
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from blossom.clock import FrozenClock
from blossom.stores.check_in import KEPT_DAYS, SENDS_KEPT, TEST_EVERY, CheckInStore
from blossom.stores.project_state import ProjectStateStore

NOW = datetime(2026, 12, 10, 23, 30, tzinfo=UTC)
DAY = date(2026, 12, 10)
ENDPOINT = "https://web.push.apple.com/made-up-one"
OTHER_ENDPOINT = "https://web.push.apple.com/made-up-two"


def opened(tmp_path: pathlib.Path) -> CheckInStore:
    """The store on a file under the test's own folder."""
    return CheckInStore.open(tmp_path / "state.sqlite3", FrozenClock(NOW, ZoneInfo("UTC")))


def test_a_later_acknowledgment_adds_and_never_removes(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    assert store.acknowledge(DAY, [("a", "r1"), ("b", None)], NOW) == 2
    assert store.acknowledge(DAY, [("c", "r3")], NOW + timedelta(minutes=5)) == 1
    assert store.acknowledged(DAY) == frozenset({("a", "r1"), ("b", None), ("c", "r3")})
    store.close()


def test_the_same_rows_twice_insert_nothing_and_never_reported_is_one_row(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    rows = [("a", "r1"), ("b", None), ("b", None)]
    assert store.acknowledge(DAY, rows, NOW) == 2
    assert store.acknowledge(DAY, rows, NOW + timedelta(minutes=1)) == 0
    assert store.acknowledged(DAY) == frozenset({("a", "r1"), ("b", None)})
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        kept = raw.execute(
            "SELECT report_id, acknowledged_at FROM check_in_acknowledgments "
            "WHERE assignment_id='b'"
        ).fetchall()
    assert kept == [("", NOW.isoformat())]
    store.close()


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
    device = store.enroll(ENDPOINT, "point", "secret", NOW)
    store.acknowledge(DAY, [("a", "r1")], NOW)
    assert store.mark_reminded(DAY, NOW) is True
    assert store.mark_completed(DAY, NOW, ["a", "b"]) is True
    store.end_her_sign_ins(NOW)
    store.note_refresh(device.device_id, NOW)
    store.drop_next_response()
    store.close()

    again = opened(tmp_path)
    assert again.signing_key(make) == "key-1"
    assert made == ["made"]
    assert again.device() == device
    assert again.acknowledged(DAY) == frozenset({("a", "r1")})
    kept = again.day(DAY)
    assert (kept.reminded_at, kept.completed_at) == (NOW, NOW)
    assert kept.listed_at_completion == frozenset({"a", "b"})
    assert again.sign_ins_end_before() == int(NOW.timestamp())
    assert again.refreshes() == []
    assert again.take_drop() is False
    again.close()


def test_enrolling_replaces_the_device_and_its_id_is_the_endpoints_digest(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    assert store.device() is None
    first = store.enroll(ENDPOINT, "point", "secret", NOW)
    assert first.device_id == hashlib.sha256(ENDPOINT.encode()).hexdigest()
    assert (first.enrolled_at, first.last_test_at) == (NOW, None)
    second = store.enroll(OTHER_ENDPOINT, "point-2", "secret-2", NOW + timedelta(hours=1))
    assert store.device() == second
    assert second.endpoint == OTHER_ENDPOINT
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        assert raw.execute("SELECT COUNT(*) FROM check_in_device").fetchone() == (1,)
    store.close()


def test_stop_removes_the_device_and_stop_if_only_the_one_named(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    assert store.stop() is False
    first = store.enroll(ENDPOINT, "point", "secret", NOW)
    second = store.enroll(OTHER_ENDPOINT, "point", "secret", NOW)
    assert store.stop_if(first.device_id) is False
    assert store.device() == second
    assert store.stop_if(second.device_id) is True
    assert store.device() is None
    store.enroll(ENDPOINT, "point", "secret", NOW)
    assert store.stop() is True
    assert store.device() is None
    store.close()


def test_a_test_is_allowed_once_a_minute_by_the_stored_time(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    assert store.test_allowed(NOW) is False
    store.enroll(ENDPOINT, "point", "secret", NOW)
    assert store.test_allowed(NOW) is True
    store.note_test(NOW)
    assert store.test_allowed(NOW + TEST_EVERY - timedelta(seconds=1)) is False
    store.close()
    again = opened(tmp_path)
    assert again.test_allowed(NOW + TEST_EVERY - timedelta(seconds=1)) is False
    assert again.test_allowed(NOW + TEST_EVERY) is True
    again.close()


def test_a_day_is_completed_once_and_reminded_once(tmp_path: pathlib.Path) -> None:
    store = opened(tmp_path)
    blank = store.day(DAY)
    assert (blank.reminded_at, blank.completed_at, blank.listed_at_completion) == (
        None,
        None,
        None,
    )
    assert store.mark_completed(DAY, NOW, ["a"]) is True
    assert store.mark_completed(DAY, NOW + timedelta(hours=1), ["a", "b"]) is False
    kept = store.day(DAY)
    assert kept.completed_at == NOW
    assert kept.listed_at_completion == frozenset({"a"})
    assert store.mark_reminded(DAY, NOW) is True
    assert store.mark_reminded(DAY, NOW + timedelta(hours=1)) is False
    assert store.day(DAY).reminded_at == NOW
    store.clear_reminded(DAY)
    assert store.day(DAY).reminded_at is None
    assert store.day(DAY).completed_at == NOW
    assert store.mark_reminded(DAY, NOW + timedelta(hours=2)) is True
    store.close()


def test_clearing_a_day_removes_that_days_marks_and_acknowledgments_only(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    before = DAY - timedelta(days=1)
    for day in (before, DAY):
        store.acknowledge(day, [("a", "r1")], NOW)
        store.mark_reminded(day, NOW)
        store.mark_completed(day, NOW, ["a"])
    store.clear_day(DAY)
    assert store.acknowledged(DAY) == frozenset()
    cleared = store.day(DAY)
    assert (cleared.reminded_at, cleared.completed_at, cleared.listed_at_completion) == (
        None,
        None,
        None,
    )
    assert store.acknowledged(before) == frozenset({("a", "r1")})
    assert store.day(before).completed_at == NOW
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
    edge = DAY - timedelta(days=KEPT_DAYS)
    past = edge - timedelta(days=1)
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        for day in (past, edge):
            raw.execute(
                "INSERT INTO check_in_acknowledgments VALUES (?, 'a', 'r1', ?)",
                (day.isoformat(), NOW.isoformat()),
            )
            raw.execute(
                "INSERT INTO check_in_days (day, reminded_at) VALUES (?, ?)",
                (day.isoformat(), NOW.isoformat()),
            )
    store.sweep(DAY)
    assert store.acknowledged(edge) == frozenset({("a", "r1")})
    assert store.day(edge).reminded_at == NOW
    assert store.acknowledged(past) == frozenset()
    assert store.day(past).reminded_at is None
    store.sweep(DAY + timedelta(days=1))
    assert store.acknowledged(edge) == frozenset()
    store.close()


def test_an_acknowledgment_sweeps_what_is_older_than_its_day_keeps(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    past = DAY - timedelta(days=KEPT_DAYS + 1)
    store.acknowledge(past, [("a", "r1")], NOW - timedelta(days=KEPT_DAYS + 1))
    assert store.acknowledged(past) == frozenset({("a", "r1")})
    store.acknowledge(DAY, [("b", "r2")], NOW)
    assert store.acknowledged(past) == frozenset()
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
    device = store.enroll(ENDPOINT, "point", "secret", NOW)
    store.note_test(NOW)
    store.acknowledge(DAY, [("a", None)], NOW)
    store.mark_reminded(DAY, NOW)
    store.mark_completed(DAY, NOW, ["a"])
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
    assert {name for name in made if not name.startswith("sqlite_")} >= {
        "check_in_keys",
        "check_in_device",
        "check_in_acknowledgments",
        "check_in_days",
        "check_in_sends",
        "check_in_switches",
    }
    assert "check_in_refreshes" not in made
