# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that the check-in keeps a save for exactly seven days on the household's
calendar, whether or not the hourly cleanup has run.

A save whose day is on or after the cutoff, seven days before today, shows its receipt and
its line, offers its Undo, accepts it and answers Check again; one older than that is
absent from every path, and a card older than the cutoff is drawn again with nothing
written and no key settled. The hourly cleanup removes the check-in's days, records, saves
and rows older than the cutoff, under the decision lock and on a worker thread, and with
the check-in off touches none of its tables. A store error from the check-in's sweep is
logged by its kind alone, and the four sweeps after it still run that hour. A cleanup canceled
while the check-in's sweep is writing, as a server that stops does, holds the decision lock
until that sweep's worker ends, and the store is closed only after it. A list pressed
for another day says that day's check-in saved only while that day is kept, the same
before and after the cleanup.

One server with the check-in on serves the whole module. Each test makes its own saves on
homework of its own and moves the one clock the server reads.
"""

import asyncio
import logging
import pathlib
import re
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from functools import partial

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom import dependencies
from blossom.app import create_app
from blossom.dependencies import ApplicationState, sweep_aged
from blossom.routes import check_in as routes
from blossom.settings import Settings
from blossom.stores import check_in as check_in_store
from blossom.stores import check_in_saves
from blossom.stores.check_in_saves import (
    CheckInRecord,
    CheckInSaves,
    NotTakenBack,
    SavedAlready,
    TakenBack,
)
from blossom.stores.project_state import Assignment
from tests.support import (
    FIXTURE_TIMEZONE,
    HERS,
    THEIRS,
    SetClock,
    fixture_clock,
    signed_in,
    state_of,
    store_of,
    with_clock,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where the server's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 12, 15)
"""A Tuesday: a school day."""
SEVEN_AGO = TODAY - timedelta(days=7)
"""The Tuesday before: the oldest day that is kept."""
EIGHT_AGO = TODAY - timedelta(days=8)
"""The Monday before that: the newest day that is not kept."""
TOMORROW = TODAY + timedelta(days=1)
HOME = "/student/check-in"
SAVE = f"{HOME}/save"
CHECK_AGAIN = f"{HOME}/outcome"
STOP_THAT_SAVE = f"{HOME}/stop-save"
UNDO = f"{HOME}/undo"
FINISH = f"{HOME}/finish"
STARTED_ON_MONDAY = routes.STARTED_ON.format(day="Monday")
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "check_in_sends",
    "check_in_device",
    "check_in_keys",
    "check_in_switches",
    "check_in_enrollment",
    "check_in_restore",
    "student_reports",
    "hand_in_events",
)
"""Every check-in table and her two chains. The restore counter's one row is among them:
no sweep and no retention rule removes or changes it."""
NEW_KEY = re.compile(r'(<input type="hidden" name="key" value=")[A-Za-z0-9_-]{43}(")')
"""A card's key as its form carries it."""
FUTURE_DUE = date(2026, 12, 31)


def work(name: str, title: str, course: str) -> Assignment:
    """One made-up assignment of Wren's."""
    return Assignment(
        assignment_id=f"assignment-made-up-{name}",
        course=course,
        title=title,
        due_date=FUTURE_DUE,
        dependencies=[],
        reported_submission_status="not_started",
    )


KEPT_A = work("river-map", "Map of the river", "Geography")
KEPT_B = work("leaf-chart", "Leaf chart", "Science")
EXPIRED = work("fractions", "Fractions sheet", "Math")
STOPPED_LATER = work("lab", "Lab write-up", "Science")
LEFT_OPEN = work("reading-log", "Reading log", "English")
STORE_KEPT = work("spelling", "Spelling list", "English")
STORE_EXPIRED = work("vocabulary", "Vocabulary cards", "Spanish")
EVERY = (KEPT_A, KEPT_B, EXPIRED, STOPPED_LATER, LEFT_OPEN, STORE_KEPT, STORE_EXPIRED)


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One server with the check-in on, its files in a folder of the module's own, her
    signed in, the made-up homework above, and one clock that serves as both the
    household's and the real one."""
    folder = tmp_path_factory.mktemp("check-in-retention")
    settings = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
        }
    )
    running = TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    with running:
        signed_in(running, HERS)
        store_of(running).upsert_assignments(list(EVERY))
        clock = SetClock(TODAY, moment(TODAY))
        with_clock(running, clock)
        with_real_clock(running, clock)
        yield running


def moment(day: date) -> datetime:
    """4:03 PM of ``day`` in the fixtures' zone."""
    return datetime(day.year, day.month, day.day, 21, 3, tzinfo=UTC)


def on(client: TestClient, day: date) -> None:
    """Turn the server's one clock to 4:03 PM of ``day``."""
    clock = state_of(client).clock
    assert isinstance(clock, SetClock)
    clock.day = day
    clock.at = moment(day)


def card_form(client: TestClient, item: Assignment, day: date) -> dict[str, str]:
    """The form one homework's card drawn on ``day`` sends with "Finished" checked."""
    on(client, day)
    page = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.text)
    return {**dict(found), "f": "1"}


def saved_on(client: TestClient, item: Assignment, day: date) -> dict[str, str]:
    """Save one homework's card drawn on ``day``, on that day; the form it sent. The clock
    is left on ``TODAY``."""
    sent = card_form(client, item, day)
    stored = client.post(SAVE, data=sent, headers=PAGE)
    assert stored.status_code == 303, stored.text
    assert stored.headers["location"] == f"{HOME}?saved={sent['key']}"
    on(client, TODAY)
    return sent


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every check-in table and of her two chains."""
    raw = store_of(client)._connection
    return {
        table: [tuple(row) for row in raw.execute(f"SELECT * FROM {table} ORDER BY rowid")]  # noqa: S608
        for table in TABLES
    }


def line_of(client: TestClient, key: str) -> str:
    """The list asked about one save, as served."""
    page = client.get(HOME, params={"saved": key}, headers=PAGE)
    assert page.status_code == 200, page.text
    return page.text


def offers_undo(text: str, item: Assignment) -> bool:
    """Whether a page offers the Undo of a save of ``item``: a button named for it."""
    return f'aria-label="{routes.UNDO_NAMED.format(title=item.title)}"' in text


def sweep(state: ApplicationState) -> None:
    """One hourly cleanup, run to its end."""
    asyncio.run(sweep_aged(state))


def masked(page: Response) -> tuple[int, str | None, str]:
    """An answer with only a new card's key masked."""
    body = NEW_KEY.sub(r"\1KEY\2", page.text)
    return page.status_code, page.headers.get("location"), body


def saves_of(client: TestClient) -> CheckInSaves:
    """The check-in's saves on the server's record store."""
    return CheckInSaves(store_of(client))


def kept_key(client: TestClient, key: str) -> tuple[object, ...] | None:
    """What is kept under one key, or ``None``."""
    raw = store_of(client)._connection
    found = raw.execute("SELECT * FROM check_in_saves WHERE save_key = ?", (key,)).fetchone()
    return None if found is None else tuple(found)


def test_a_save_exactly_seven_days_old_is_kept_before_and_after_the_cleanup(
    client: TestClient,
) -> None:
    """A save of seven days ago shows its line with its Undo, answers Check again with that
    line, and accepts its Undo, both before and after the hourly cleanup, which keeps it."""
    first = saved_on(client, KEPT_A, SEVEN_AGO)
    second = saved_on(client, KEPT_B, SEVEN_AGO)
    seen: list[tuple[bool, bool, tuple[int, str | None]]] = []

    def looked() -> None:
        said = line_of(client, first["key"])
        again = client.post(CHECK_AGAIN, data=first, headers=PAGE)
        seen.append(
            (
                routes.SAVED_LINE.format(title=KEPT_A.title) in words(said),
                offers_undo(said, KEPT_A),
                (again.status_code, again.headers.get("location")),
            )
        )

    looked()
    undone_before = client.post(
        UNDO, data={"key": second["key"], "assignment": KEPT_B.assignment_id}, headers=PAGE
    )
    sweep(state_of(client))
    looked()
    undone_after = client.post(
        UNDO, data={"key": first["key"], "assignment": KEPT_A.assignment_id}, headers=PAGE
    )
    raw = store_of(client)._connection
    taken_back = [
        raw.execute(
            "SELECT undone_at IS NOT NULL FROM check_in_saved_rows WHERE save_key = ?", (key,)
        ).fetchone()
        for key in (second["key"], first["key"])
    ]

    expected = (True, True, (303, f"{HOME}?saved={first['key']}"))
    assert seen == [expected, expected]
    assert undone_before.status_code == 303
    assert undone_after.status_code == 303
    assert taken_back == [(1,), (1,)]


def test_a_save_eight_days_old_is_absent_the_same_way_before_and_after_the_cleanup(
    client: TestClient,
) -> None:
    """A save of eight days ago has no line and no Undo; an Undo of it is refused; Check
    again, Stop that save and Save of a card of that day never saved draw the card again
    naming its day, and of the saved card, whose answers Blossom has, go to the list that
    says so. Nothing is written and no key is settled, and every answer is the same, byte
    for byte but the new key, before and after the cleanup."""
    sent = saved_on(client, EXPIRED, EIGHT_AGO)
    unsent = card_form(client, EXPIRED, EIGHT_AGO)
    on(client, TODAY)
    undo = {"key": sent["key"], "assignment": EXPIRED.assignment_id}

    def answers() -> tuple[list[tuple[int, str | None, str]], bool]:
        before = dump(client)
        found = [
            masked(client.get(HOME, params={"saved": sent["key"]}, headers=PAGE)),
            masked(client.get(f"{HOME}/homework/{EXPIRED.assignment_id}", headers=PAGE)),
            masked(client.post(UNDO, data=undo, headers=PAGE)),
            masked(client.post(CHECK_AGAIN, data=sent, headers=PAGE)),
            masked(client.post(CHECK_AGAIN, data=unsent, headers=PAGE)),
            masked(client.post(STOP_THAT_SAVE, data=sent, headers=PAGE)),
            masked(client.post(STOP_THAT_SAVE, data=unsent, headers=PAGE)),
            masked(client.post(SAVE, data=sent, headers=PAGE)),
            masked(client.post(SAVE, data=unsent, headers=PAGE)),
        ]
        return found, dump(client) == before

    before, unchanged_before = answers()
    sweep(state_of(client))
    after, unchanged_after = answers()
    listed, carded, undone = before[0], before[1], before[2]

    assert routes.SAVED_LINE.format(title=EXPIRED.title) not in words(listed[2])
    assert not offers_undo(listed[2], EXPIRED)
    assert not offers_undo(carded[2], EXPIRED)
    assert undone[:2] == (303, f"{HOME}?saved={sent['key']}")
    for status, place, _ in before[3::2]:
        assert status == 303
        assert place is not None
        assert place.startswith(f"{HOME}?has={EXPIRED.assignment_id}&key={sent['key']}&d=")
    for status, _, body in before[4::2]:
        assert status == 409
        assert STARTED_ON_MONDAY in words(body)
    assert unchanged_before
    assert unchanged_after
    assert kept_key(client, unsent["key"]) is None
    assert after == before


def test_a_card_older_than_the_cutoff_is_drawn_again_before_its_key_is_read(
    client: TestClient,
) -> None:
    """A card of eight days ago whose key was stopped seven days ago, a key that is still
    kept, is drawn again by Save, Check again and Stop that save as a card of another day,
    never as a stopped one, and nothing is written."""
    sent = card_form(client, STOPPED_LATER, EIGHT_AGO)
    on(client, SEVEN_AGO)
    stopped = client.post(STOP_THAT_SAVE, data=sent, headers=PAGE)
    on(client, TODAY)
    before = dump(client)

    found = [client.post(place, data=sent, headers=PAGE) for place in (SAVE, CHECK_AGAIN)]
    found.append(client.post(STOP_THAT_SAVE, data=sent, headers=PAGE))
    unchanged = dump(client) == before

    assert stopped.status_code == 409
    assert routes.STOPPED_SAID in words(stopped.text)
    assert [page.status_code for page in found] == [409, 409, 409]
    for page in found:
        assert STARTED_ON_MONDAY in words(page.text)
        assert routes.STOPPED_SAID not in words(page.text)
    assert unchanged


def test_an_undo_from_a_list_left_open_over_the_day_change_is_refused(
    client: TestClient,
) -> None:
    """The list drawn today offers the Undo of a save of seven days ago; once the day turns
    over, that Undo is refused with nothing written and the list has no line for it."""
    sent = saved_on(client, LEFT_OPEN, SEVEN_AGO)
    drawn = line_of(client, sent["key"])
    on(client, TOMORROW)
    before = dump(client)

    pressed = client.post(
        UNDO, data={"key": sent["key"], "assignment": LEFT_OPEN.assignment_id}, headers=PAGE
    )
    unchanged = dump(client) == before
    redrawn = line_of(client, sent["key"])
    on(client, TODAY)

    assert offers_undo(drawn, LEFT_OPEN)
    assert pressed.status_code == 303
    assert unchanged
    assert routes.SAVED_LINE.format(title=LEFT_OPEN.title) not in words(redrawn)
    assert not offers_undo(redrawn, LEFT_OPEN)


def test_the_store_reads_a_save_older_than_the_cutoff_as_absent(client: TestClient) -> None:
    """With ``today`` handed in, a save of seven days ago has its receipt, its Undo, its
    outcome and an accepted Undo; one of eight days ago has no receipt, no Undo, an expired
    outcome and an Undo refused with nothing written."""
    kept = saved_on(client, STORE_KEPT, SEVEN_AGO)
    gone = saved_on(client, STORE_EXPIRED, EIGHT_AGO)
    saves = saves_of(client)
    raw = store_of(client)._connection
    digests = {
        key: str(raw.execute(check_in_saves.SETTLED, (key,)).fetchone()[3])
        for key in (kept["key"], gone["key"])
    }
    now = moment(TODAY)

    receipts = (saves.receipt(kept["key"], TODAY), saves.receipt(gone["key"], TODAY))
    parts = (
        saves.undo_parts(kept["key"], STORE_KEPT.assignment_id, TODAY),
        saves.undo_parts(gone["key"], STORE_EXPIRED.assignment_id, TODAY),
    )
    outcomes = (
        saves.outcome(kept["key"], digests[kept["key"]], TODAY),
        saves.outcome(gone["key"], digests[gone["key"]], TODAY),
    )
    before = dump(client)
    refused = saves.undo(gone["key"], STORE_EXPIRED.assignment_id, now=now, today=TODAY)
    unchanged = dump(client) == before
    accepted = saves.undo(kept["key"], STORE_KEPT.assignment_id, now=now, today=TODAY)

    assert check_in_store.kept_from(TODAY) == SEVEN_AGO
    assert receipts[0] is not None
    assert receipts[1] is None
    assert parts == (1, 0)
    assert isinstance(outcomes[0], SavedAlready)
    assert isinstance(outcomes[1], check_in_saves.SaveExpired)
    assert isinstance(refused, NotTakenBack)
    assert unchanged
    assert accepted == TakenBack(1)


def old_rows(raw: sqlite3.Connection, prefix: str) -> None:
    """A day's mark, a check-in record, a save and its row for eight and for seven days ago,
    under keys of ``prefix``, written straight into the check-in's tables."""
    for day in (EIGHT_AGO, SEVEN_AGO):
        key = f"{prefix}-{day.isoformat()}"
        raw.execute("INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),))
        raw.execute(
            "INSERT OR IGNORE INTO check_in_records VALUES (?, ?, ?)",
            (day.isoformat(), moment(day).isoformat(), "list"),
        )
        raw.execute(
            "INSERT INTO check_in_saves VALUES (?, ?, ?, ?, ?)",
            (key, "saved", day.isoformat(), moment(day).isoformat(), "digest"),
        )
        raw.execute(
            "INSERT INTO check_in_saved_rows VALUES (?, ?, NULL, NULL, NULL, NULL, NULL, 0)",
            (key, "assignment-made-up-none"),
        )
    raw.commit()


def days_kept(raw: sqlite3.Connection, prefix: str) -> dict[str, list[str]]:
    """Which of the two days each check-in table holds, for keys of ``prefix``."""
    asked = (EIGHT_AGO.isoformat(), SEVEN_AGO.isoformat())
    marks = "SELECT day FROM {} WHERE day IN (?, ?) ORDER BY day"
    return {
        "check_in_days": [str(row[0]) for row in raw.execute(marks.format("check_in_days"), asked)],
        "check_in_records": [
            str(row[0]) for row in raw.execute(marks.format("check_in_records"), asked)
        ],
        "check_in_saves": [
            str(row[0])
            for row in raw.execute(
                "SELECT day FROM check_in_saves WHERE save_key LIKE ? ORDER BY day",
                (f"{prefix}-%",),
            )
        ],
        "check_in_saved_rows": [
            str(row[0])[len(prefix) + 1 :]
            for row in raw.execute(
                "SELECT save_key FROM check_in_saved_rows WHERE save_key LIKE ? ORDER BY save_key",
                (f"{prefix}-%",),
            )
        ],
    }


def test_the_cleanup_removes_what_is_older_than_the_cutoff_and_keeps_the_rest(
    client: TestClient,
) -> None:
    """The hourly cleanup removes the days, records, saves and rows of eight days ago, and
    keeps those of seven days ago."""
    on(client, TODAY)
    raw = store_of(client)._connection
    old_rows(raw, "cleanup")

    sweep(state_of(client))

    seven = [SEVEN_AGO.isoformat()]
    assert days_kept(raw, "cleanup") == {
        "check_in_days": seven,
        "check_in_records": seven,
        "check_in_saves": seven,
        "check_in_saved_rows": seven,
    }


def test_the_cleanup_with_the_check_in_off_touches_no_check_in_table(
    client: TestClient,
) -> None:
    """With no check-in store open, the hourly cleanup leaves every check-in table as it
    was, rows older than the cutoff among them."""
    on(client, TODAY)
    raw = store_of(client)._connection
    old_rows(raw, "off")
    before = dump(client)

    sweep(replace(state_of(client), check_in=None, decision_lock=asyncio.Lock()))

    assert dump(client) == before


def test_the_cleanup_sweeps_the_check_in_under_the_decision_lock_on_a_worker(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check-in's sweep is called once, for the household's today, while the decision
    lock is held and away from the thread that runs the loop."""
    on(client, TODAY)
    state = replace(state_of(client), decision_lock=asyncio.Lock())
    store = state.check_in
    assert store is not None
    calls: list[tuple[date, bool, bool]] = []
    real = store.sweep

    def watched(today: date) -> None:
        calls.append(
            (
                today,
                state.decision_lock.locked(),
                threading.current_thread() is threading.main_thread(),
            )
        )
        real(today)

    monkeypatch.setattr(store, "sweep", watched)
    sweep(state)

    assert calls == [(TODAY, True, False)]


def test_a_held_decision_lock_delays_the_cleanup(client: TestClient) -> None:
    """While the decision lock is held, the cleanup removes nothing; once it is let go, the
    cleanup removes what is older than the cutoff."""
    on(client, TODAY)
    raw = store_of(client)._connection
    old_rows(raw, "held")
    state = replace(state_of(client), decision_lock=asyncio.Lock())

    def eight_kept() -> bool:
        return EIGHT_AGO.isoformat() in days_kept(raw, "held")["check_in_saves"]

    async def held() -> tuple[bool, bool]:
        async with state.decision_lock:
            task = asyncio.create_task(sweep_aged(state))
            for _ in range(50):
                await asyncio.sleep(0)
            during = eight_kept()
        await task
        return during, eight_kept()

    assert asyncio.run(held()) == (True, False)


CHECK_IN_FAULT = "database is locked: /made-up/check-in.sqlite3"
"""A store error's words, with a made-up path in them that the log must not carry."""


def watched_sweeps(
    state: ApplicationState, monkeypatch: pytest.MonkeyPatch, fault: Exception
) -> list[str]:
    """Every sweep of one cleanup in the order it ran, the check-in's raising ``fault``."""
    ran: list[str] = []

    async def saved_state(*_: object) -> None:
        ran.append("saved state")

    def check_in(_: date) -> None:
        ran.append("check-in")
        raise fault

    monkeypatch.setattr(dependencies, "sweep_saved_state", saved_state)
    assert state.check_in is not None
    monkeypatch.setattr(state.check_in, "sweep", check_in)
    others = (
        ("traces", state.traces),
        ("signals", state.workload_signals),
        ("requests", state.help_requests),
        ("import drafts", state.import_drafts),
    )
    for name, store in others:
        monkeypatch.setattr(store, "sweep", partial(ran.append, name))
    return ran


def test_a_store_error_in_the_check_in_sweep_leaves_the_other_four_sweeps_run(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A check-in sweep that fails on its file, as a busy one does, ends the cleanup
    normally: the traces, signals, requests and import drafts sweeps run in that same
    call, after it, the decision lock is let go, and one warning names the error's kind
    alone, with none of its words and no traceback."""
    on(client, TODAY)
    state = replace(state_of(client), decision_lock=asyncio.Lock())
    ran = watched_sweeps(state, monkeypatch, sqlite3.OperationalError(CHECK_IN_FAULT))

    with caplog.at_level(logging.DEBUG, logger=dependencies.__name__):
        sweep(state)
    said = [record for record in caplog.records if record.name == dependencies.__name__]

    assert ran == ["saved state", "check-in", "traces", "signals", "requests", "import drafts"]
    assert not state.decision_lock.locked()
    assert [(record.levelno, record.args, record.exc_info) for record in said] == [
        (logging.WARNING, ("OperationalError",), None)
    ]
    assert "made-up" not in said[0].getMessage()


def test_a_check_in_sweep_failing_with_anything_but_a_store_error_is_not_caught(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a store error is held to the check-in's sweep: any other error ends the cleanup
    there, as it does for every other sweep, so the four sweeps after it do not run."""
    on(client, TODAY)
    state = replace(state_of(client), decision_lock=asyncio.Lock())
    ran = watched_sweeps(state, monkeypatch, RuntimeError(CHECK_IN_FAULT))

    with pytest.raises(RuntimeError):
        sweep(state)

    assert ran == ["saved state", "check-in"]


class HeldSweep:
    """A check-in store's own sweep, held inside its transaction, with the store's lock taken,
    from when it starts until ``release`` is set, or five seconds at most; ``ended`` is set once
    it has returned. With ``inside`` false it is held just before it takes the lock."""

    def __init__(
        self, store: check_in_store.CheckInStore, release: threading.Event, *, inside: bool = True
    ) -> None:
        self.store = store
        self.release = release
        self.inside = inside
        self.started = threading.Event()
        self.ended = threading.Event()

    def __call__(self, today: date) -> None:
        def work() -> None:
            if self.inside:
                self.started.set()
                self.release.wait(5)
            self.store._sweep(today)

        if not self.inside:
            self.started.set()
            self.release.wait(5)
        self.store._write(work)
        self.ended.set()


def test_a_canceled_cleanup_holds_the_lock_until_the_check_in_sweep_ends(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cleanup canceled while the check-in's sweep is writing keeps the decision lock, and
    is not done, until that sweep's worker has ended; the loop meanwhile goes on running other
    work. Then the cleanup ends canceled, the lock is let go, and the sweep has removed what is
    older than the cutoff and kept the rest."""
    on(client, TODAY)
    raw = store_of(client)._connection
    old_rows(raw, "canceled")
    state = replace(state_of(client), decision_lock=asyncio.Lock())
    assert state.check_in is not None
    release = threading.Event()
    held = HeldSweep(state.check_in, release)
    monkeypatch.setattr(state.check_in, "sweep", held)

    async def canceled() -> tuple[list[tuple[bool, bool, bool]], bool, bool]:
        task = asyncio.create_task(sweep_aged(state))
        turns = []
        try:
            for _ in range(1000):
                if held.started.is_set():
                    break
                await asyncio.sleep(0.005)
            task.cancel()
            for _ in range(5):
                await asyncio.sleep(0.005)
                turns.append((state.decision_lock.locked(), task.done(), held.ended.is_set()))
        finally:
            release.set()
        await asyncio.wait([task])
        return turns, task.cancelled(), state.decision_lock.locked()

    turns, ended_canceled, locked = asyncio.run(canceled())

    assert turns == [(True, False, False)] * 5
    assert (ended_canceled, locked, held.ended.is_set()) == (True, False, True)
    seven = [SEVEN_AGO.isoformat()]
    assert days_kept(raw, "canceled") == {
        "check_in_days": seven,
        "check_in_records": seven,
        "check_in_saves": seven,
        "check_in_saved_rows": seven,
    }


@pytest.mark.parametrize("inside", [False, True], ids=["before-the-lock", "with-the-lock"])
def test_shutdown_during_a_check_in_sweep_closes_the_store_after_it(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, inside: bool
) -> None:
    """A server stopped while its hourly check-in sweep is writing closes the check-in's store
    only once that sweep's worker has ended. The interval is shortened to show it. When the
    shutdown cancels the schedule, the schedule is still running one turn of the loop later,
    with the held sweep not ended; only then is the sweep let go. A sweep that already has the
    store's lock is waited for sooner: the shutdown's first act, which lets no more messages
    begin, takes that lock, so there the sweep is let go from outside once the shutdown asks.
    The store's sweep at startup runs before the patch, as it always does."""
    monkeypatch.setattr(dependencies, "SWEEP_INTERVAL_SECONDS", 0.01)
    settings = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
        }
    )
    release = threading.Event()
    sweeps: list[HeldSweep] = []
    pending: list[bool] = []
    closes: list[bool] = []
    real_close = check_in_store.CheckInStore.close
    real_close_admission = check_in_store.CheckInStore.close_admission
    shutting_down = threading.Event()
    waited: list[bool] = []
    real_repeat = dependencies.repeat

    async def schedule(interval: float, tick: Callable[[], Awaitable[None]]) -> None:
        running = asyncio.ensure_future(real_repeat(interval, tick))
        try:
            await asyncio.shield(running)
        except BaseException:
            running.cancel()
            await asyncio.sleep(0)
            pending.append(not running.done() and not any(held.ended.is_set() for held in sweeps))
            raise
        finally:
            release.set()
            await asyncio.wait([running])

    def sweep(store: check_in_store.CheckInStore, today: date) -> None:
        sweeps.append(HeldSweep(store, release, inside=inside))
        sweeps[-1](today)

    def close_admission(store: check_in_store.CheckInStore) -> None:
        waited.append(store._lock.locked())
        shutting_down.set()
        real_close_admission(store)

    def let_go() -> None:
        if shutting_down.wait(5):
            release.set()

    def close(store: check_in_store.CheckInStore) -> None:
        closes.append(all(held.ended.is_set() for held in sweeps))
        real_close(store)

    monkeypatch.setattr(dependencies, "repeat", schedule)
    with TestClient(create_app(settings), base_url=SECURE_ORIGIN):
        monkeypatch.setattr(check_in_store.CheckInStore, "sweep", sweep)
        monkeypatch.setattr(check_in_store.CheckInStore, "close", close)
        monkeypatch.setattr(check_in_store.CheckInStore, "close_admission", close_admission)
        if inside:
            threading.Thread(target=let_go, daemon=True).start()
        for _ in range(1000):
            if sweeps and sweeps[0].started.is_set():
                break
            time.sleep(0.005)

    assert len(sweeps) == 1
    assert sweeps[0].started.is_set()
    assert waited == [inside]
    assert inside or pending == [True]
    assert closes == [True]


TODAY_CHECKED_IN = datetime(2026, 12, 15, 20, 15, tzinfo=UTC)
"""When she checked in today, 3:15 PM in the fixtures' zone."""


@pytest.mark.parametrize("days_ago", [7, 8], ids=["seven-days-old", "eight-days-old"])
def test_a_list_pressed_for_another_day_answers_the_same_before_and_after_the_cleanup(
    client: TestClient, days_ago: int
) -> None:
    """The list drawn on a day seven or eight days ago and pressed today answers byte for
    byte the same before and after the cleanup: that day's check-in is said saved for the
    day seven days ago, which is kept, and never for the day eight days ago, which is not.
    Today's check-in, its record and its time on the page, is the same in every case."""
    on(client, TODAY)
    then = TODAY - timedelta(days=days_ago)
    raw = store_of(client)._connection
    for day, at in ((TODAY, TODAY_CHECKED_IN), (then, moment(then))):
        raw.execute(
            "INSERT OR REPLACE INTO check_in_records VALUES (?, ?, ?)",
            (day.isoformat(), at.isoformat(), check_in_store.LIST),
        )
    raw.commit()
    page = {"day": then.isoformat(), "rows": "[]"}
    try:
        kept_before = saves_of(client).record(TODAY)
        before = masked(client.post(FINISH, data=page, headers=PAGE))
        sweep(state_of(client))
        after = masked(client.post(FINISH, data=page, headers=PAGE))
        kept_after = saves_of(client).record(TODAY)
    finally:
        raw.execute("DELETE FROM check_in_records WHERE day = ?", (TODAY.isoformat(),))
        raw.commit()
    said = words(before[2])
    saved_then = routes.OTHER_DAY_SAVED.format(then=routes.WEEKDAYS[then.weekday()])
    checked_in = routes.CHECKED_IN_AT.format(
        time=routes.time_of(state_of(client), TODAY_CHECKED_IN)
    )

    assert before[0] == 409
    assert after == before
    assert (saved_then in said) is (days_ago == 7)
    assert checked_in in said
    assert kept_before == kept_after == CheckInRecord(TODAY, TODAY_CHECKED_IN, check_in_store.LIST)


def test_the_receipt_of_a_suspension_outlives_every_ordinary_write_and_the_sweep(
    tmp_path: pathlib.Path,
) -> None:
    """The latest suspension's day and identifier are kept with no day limit: an
    enrollment, a Stop, a second enrollment, a reminder kept and answered, a withdrawal, a
    sweep a month later and a restart each leave them byte for byte, and the store's
    retention policy says so. The same policy says how many sends are kept: at most
    twenty of each kind."""
    held = date(2026, 12, 14)
    at = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    event = "0123456789abcdef0123456789abcdef"
    path = tmp_path / "blossom.sqlite3"
    (tmp_path / "check-in.mark").write_bytes(f"restored {event}\n".encode())

    def started(day: date) -> check_in_store.CheckInStore:
        store, _ = check_in_store.CheckInStore.open_checked(
            path,
            fixture_clock(at),
            sample=lambda: (day, at),
            draw=lambda: 2**40,
            event_id=lambda: "f" * 32,
        )
        return store

    def receipt() -> tuple[object, ...]:
        raw = sqlite3.connect(path)
        row: tuple[object, ...] = raw.execute(
            "SELECT suspended_day, suspended_event FROM check_in_restore"
        ).fetchone()
        raw.close()
        return row

    started(held).close()
    assert receipt() == (held.isoformat(), event)
    later = held + timedelta(days=31)
    store = started(later)
    phone = "https://web.push.apple.com/MadeUpReceiptSentinel"
    writes: list[Callable[[], object]] = [
        lambda: store.enroll(phone, "key", "auth", at, replace=False),
        lambda: store.stop(),
        lambda: store.enroll(phone, "key", "auth", at, replace=False),
        lambda: store.begin_send("reminder", "simulated", at, at, day=later),
        lambda: store.keep_answer(1, "refused", "403", handed_at=at, unmark=later, gone=None),
        lambda: store.withdraw_send(
            store.begin_send("reminder", "simulated", at, at, day=later), later
        ),
        lambda: store.sweep(later),
    ]
    for write in writes:
        write()
        assert receipt() == (held.isoformat(), event)
        assert store.recovery_on_record() == check_in_store.RecoveryReceipt(held, event)
    assert store.day(held).reminded_at is None
    store.close()
    started(later).close()
    assert receipt() == (held.isoformat(), event)
    policy = check_in_store.CheckInStore.retention_policy
    assert "latest suspension" in policy
    assert "no day limit" in policy
    assert "at most the newest twenty reminders and the newest twenty test messages" in policy
    assert "twenty sends" not in policy
    assert "in every backup made after that suspension" in policy
    assert "A backup made before it holds what the database held then." in policy
    assert "every backup made of it" not in policy
