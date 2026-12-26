# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the hand-over of a scheduled check-in reminder: what is kept with it, the
reading under the decision lock, the last reading before the transport is called, the
withdrawal of a reminder that was kept and not called, the one try after a refusal,
reminders kept without a day, a counter with no room left, and whose contact a message
names.

No test sleeps. One household server runs for the module, with its own schedule task
left out, and each test starts from no kept reminder and the made-up device enrolled.
The real clock is set by hand, a schedule is ticked by hand as a start would make it,
and every message goes to a transport made here that sends nothing.
"""

import asyncio
import base64
import dataclasses
import functools
import logging
import pathlib
import sqlite3
import threading
from collections.abc import Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from blossom import check_in as rules
from blossom import check_in_schedule as schedule
from blossom.app import create_app
from blossom.check_in_schedule import Reminders, Step
from blossom.clock import clock_from
from blossom.dependencies import STATE_ATTRIBUTE, ApplicationState
from blossom.routes import check_in as routes
from blossom.routes import check_in_parent as parents
from blossom.settings import Settings
from blossom.stores.check_in import (
    FULL,
    VMAX,
    CheckInStore,
    CounterExhausted,
    Send,
    device_id_of,
)
from blossom.stores.household_claim import HouseholdClaim
from blossom.stores.paths import MARK_NAME
from blossom.stores.project_state import Assignment
from blossom.web_push import SIMULATED, PushAnswer, PushRequest, push_request, verified_token
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, SetClock, state_of, store_of

SECURE = "https://testserver"
ZONE = ZoneInfo(FIXTURE_TIMEZONE)
TODAY = date(2026, 12, 14)
"""A Monday: a school day, and the day the server's household clock is pinned to."""
ENDPOINT = "https://web.push.apple.com/MadeUpHandOverSentinel9"
"""A made-up address on the one push host accepted. Nothing is ever sent to it."""
P256DH = (
    base64.urlsafe_b64encode(
        b"\x04"
        + bytes.fromhex("6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296")
        + bytes.fromhex("4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5")
    )
    .rstrip(b"=")
    .decode("ascii")
)
"""The curve's own base point, a public value, standing for a made-up device's key."""
AUTH = base64.urlsafe_b64encode(bytes(range(16, 32))).rstrip(b"=").decode("ascii")
SPELLING = Assignment(
    assignment_id="assignment-made-up-spelling",
    course="English",
    title="Spelling list sentinel",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)
REFUSED = PushAnswer("refused", "403 BadJwtToken", gone=False)
ACCEPTED = PushAnswer("accepted", None, gone=False)
WINDOW = schedule.window_on(TODAY, ZONE)
"""The evening of the school day."""
SENT = "2026-12-14: sent (simulated)"
REFUSAL = "2026-12-14: refused (simulated, 403)"
MISSED = "2026-12-14: window missed"
ALREADY = "2026-12-14: not sent: already reminded"
WAITED = 10
"""The most seconds a test waits for a step on another thread to reach its place. A step
that gets there is not waited for at all; only a failure takes this long."""


def local(clock: str, day: date = TODAY) -> datetime:
    """A wall-clock time of ``day`` in the fixtures' zone."""
    return datetime.combine(day, time.fromisoformat(clock), tzinfo=ZONE)


def lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The schedule's outcome lines logged so far, without their first words."""
    found = [record for record in caplog.records if "check-in reminder " in record.getMessage()]
    assert all(record.levelno == logging.WARNING for record in found)
    return [record.getMessage().removeprefix("check-in reminder ") for record in found]


class Counted(SetClock):
    """A clock set by hand that counts how often it is read."""

    reads = 0

    def now(self) -> datetime:
        self.reads += 1
        return self.at


class Scripted:
    """A transport that sends nothing and says so. Each answer is given once, in order, and
    an accepted one after the last; an error is raised. It notes, at each call, whether the
    decision lock was held and how often the clock had been read, and then does what a
    test asked to have done while the call is on its way. ``entered`` is done before it
    says it has begun, so while the store's lock is still the call's."""

    via: str = SIMULATED

    def __init__(self, clock: Counted, lock: asyncio.Lock) -> None:
        self.sent: list[PushRequest] = []
        self.answers: list[PushAnswer | Exception] = []
        self.seen: list[tuple[bool, int]] = []
        self.entered: Callable[[], object] | None = None
        self.during: Callable[[], object] | None = None
        self._clock = clock
        self._lock = lock

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        if self.entered is not None:
            self.entered()
        begun()
        self.seen.append((self._lock.locked(), self._clock.reads))
        self.sent.append(request)
        if self.during is not None:
            self.during()
        answer = self.answers.pop(0) if self.answers else ACCEPTED
        if isinstance(answer, Exception):
            raise answer
        return answer

    def held_for(self) -> list[str]:
        """The lifetime each request handed over asked for, as its headers say it."""
        assert all([name for name, _ in sent.headers].count("TTL") == 1 for sent in self.sent)
        return [dict(sent.headers)["TTL"] for sent in self.sent]


@dataclasses.dataclass
class Server:
    """The module's household server, the clock its real time is read from, the transport
    its messages are handed to, and its database's folder."""

    client: TestClient
    clock: Counted
    transport: Scripted
    folder: pathlib.Path

    @property
    def state(self) -> ApplicationState:
        return state_of(self.client)

    @property
    def store(self) -> CheckInStore:
        store = self.state.check_in
        assert store is not None
        return store

    def kept(self) -> list[Send]:
        """The reminders kept for the school day, oldest first."""
        return self.store.reminders_for(TODAY, TODAY, zone=ZONE)

    def write(self, statement: str, *values: object) -> None:
        """One statement on the database through a connection of its own."""
        with closing(sqlite3.connect(self.folder / "blossom.sqlite3")) as raw:
            raw.execute(statement, values)
            raw.commit()

    def rows(self, statement: str) -> list[tuple[object, ...]]:
        """What one statement reads from the database through a connection of its own."""
        with closing(sqlite3.connect(self.folder / "blossom.sqlite3")) as raw:
            return [tuple(row) for row in raw.execute(statement)]

    def mark(self) -> int:
        """The counter the mark file beside the database holds."""
        return int((self.folder / MARK_NAME).read_text(encoding="ascii"))

    def refused_at(self, clock: str, *, scheduled: bool = True, day: date = TODAY) -> Send:
        """Keep one reminder for the school day as handed over at ``clock`` and refused: a
        scheduled one with its evening, or one a press made, kept with its day alone."""
        at = local(clock, day)
        bounds = {"closes_at": WINDOW.closes_at, "opens_at": WINDOW.opens_at} if scheduled else {}
        send_id = self.store.begin_send(
            routes.REMINDER, SIMULATED, at, WINDOW.expires_at, day=TODAY, **bounds
        )
        self.store.keep_answer(
            send_id,
            "refused",
            "403 BadJwtToken",
            handed_at=at if scheduled else None,
            unmark=TODAY,
            gone=None,
        )
        return self.kept()[-1]

    def undated(self, at: datetime, answer: str) -> None:
        """Keep one reminder the way code before the day was kept with it did: no day, no
        evening, no hand-over time, and no mark on any day."""
        send_id = self.store.record_send(routes.REMINDER, SIMULATED, at, at + timedelta(hours=1))
        self.store.record_answer(send_id, answer, None)

    def attempt(
        self, clock: str, *, refused_at: datetime | None = None
    ) -> routes.Sent | schedule.Unhanded:
        """One scheduled attempt at ``clock``, in the evening of the school day: a retry
        when ``refused_at`` says when the refused reminder was handed over."""
        self.clock.at = local(clock)
        retry = refused_at is not None
        scheduled = schedule.Scheduled(
            TODAY,
            WINDOW,
            schedule.Attempt.RETRY if retry else schedule.Attempt.FIRST,
            schedule.Before(settled=retry, retried=False),
            refused_at,
        )
        assert self.client.portal is not None
        came: routes.Sent | schedule.Unhanded = self.client.portal.call(
            functools.partial(routes.send_reminder, self.state, test=False, scheduled=scheduled)
        )
        return came

    def restarted(self) -> Reminders:
        """The schedule as a start makes it: nothing remembered but what the store keeps."""
        return routes.reminders_of(self.state)

    def tick(self, reminders: Reminders, clock: str, day: date = TODAY) -> None:
        """One tick at ``clock`` of the real ``day``, on the server's own loop."""
        self.clock.at = local(clock, day)
        assert self.client.portal is not None
        self.client.portal.call(reminders.tick)

    def moved(self, monkeypatch: pytest.MonkeyPatch, where: str, act: Callable[[], object]) -> None:
        """Have ``act`` run once at one place of the next send: ``read``, as the tick has
        read the kept reminders; ``lock``, as the attempt gets the decision lock;
        ``commit``, as its send has just been kept; ``queued``, as the step that calls the
        transport starts."""
        done: list[bool] = []

        def once() -> None:
            if not done:
                done.append(True)
                act()

        if where == "read":
            read = self.store.reminders_for

            def read_then(*given: object, **named: object) -> list[Send]:
                rows = read(*given, **named)  # type: ignore[arg-type]
                once()
                return rows

            monkeypatch.setattr(self.store, "reminders_for", read_then)
            return

        written = {"commit": "begin_send", "answered": "keep_answer", "withdrawn": "withdraw_send"}
        if where in written:
            write = getattr(self.store, written[where])

            def written_then(*given: object, **named: object) -> object:
                came = write(*given, **named)
                once()
                return came

            monkeypatch.setattr(self.store, written[where], written_then)
            return
        name = {"lock": "prepared", "queued": "handed"}[where]
        real = getattr(routes, name)

        def then(*given: object, **named: object) -> object:
            once()
            return real(*given, **named)

        monkeypatch.setattr(routes, name, then)

    def call(self, work: Callable[[], object]) -> None:
        """Run ``work`` on the server's own loop."""

        async def worked() -> None:
            work()

        assert self.client.portal is not None
        self.client.portal.call(worked)

    def settle(self) -> None:
        """Let the server's loop take the turns a task needs to reach its next wait."""

        async def turns() -> None:
            for _ in range(8):
                await asyncio.sleep(0)

        assert self.client.portal is not None
        self.client.portal.call(turns)

    def begun(self, reminders: Reminders, clock: str) -> "asyncio.Task[None]":
        """One tick at ``clock`` started as a task of its own, as a start runs the
        schedule, and not waited for."""
        self.clock.at = local(clock)

        async def start() -> "asyncio.Task[None]":
            return asyncio.ensure_future(reminders.tick())

        assert self.client.portal is not None
        task: asyncio.Task[None] = self.client.portal.call(start)
        return task

    def stopped(self, task: "asyncio.Task[None] | asyncio.Task[routes.Sent]") -> bool:
        """Wait for ``task`` to end; whether it ended as a stopped task does."""

        async def wait() -> bool:
            try:
                await task
            except BaseException as error:
                return type(error).__name__.startswith("Cancel")
            return False

        assert self.client.portal is not None
        ended: bool = self.client.portal.call(wait)
        return ended

    def set_to(self, clock: str, day: date = TODAY) -> Callable[[], None]:
        """Something that sets the real clock to ``clock`` when it is called."""

        def act() -> None:
            self.clock.at = local(clock, day)

        return act


def household(folder: pathlib.Path, *, pinned: bool) -> Settings:
    """Settings read the way a household's server reads them, the check-in on, in the
    household's own launch mode, the day pinned to the school day or not pinned."""
    return Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            **({"BLOSSOM_TODAY": TODAY.isoformat()} if pinned else {}),
            "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
            "BLOSSOM_CHECK_IN_LAUNCH": schedule.HOUSEHOLD,
        }
    )


Running = tuple[TestClient, Counted, ApplicationState]
"""A server for the module, its clock, and its state as the start made it."""


def run(folder: pathlib.Path, *, pinned: bool) -> Iterator[Running]:
    """One running household server, her signed in, one homework that causes a reminder,
    and no schedule task of its own: each test ticks a schedule by hand."""
    at = Counted(TODAY, local("09:00:00"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(routes, "keep_reminding", lambda state: asyncio.sleep(0))
        app = create_app(household(folder, pinned=pinned), real_clock=at)
    with TestClient(
        app, base_url=SECURE, follow_redirects=False, headers={"Origin": SECURE}
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        assert came_in.status_code == 303, came_in.text
        store_of(client).upsert_assignments([SPELLING])
        yield client, at, state_of(client)


@pytest.fixture(scope="module")
def running(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Running]:
    """The module's server with its household day pinned to the school day."""
    yield from run(tmp_path_factory.mktemp("hand-over"), pinned=True)


@pytest.fixture(scope="module")
def running_unpinned(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Running]:
    """A second server for the module whose household day is the real clock's own."""
    yield from run(tmp_path_factory.mktemp("hand-over-unpinned"), pinned=False)


@pytest.fixture
def server(running: Running) -> Iterator[Server]:
    """The module's pinned server, made ready for one test."""
    yield from ready(running)


@pytest.fixture
def unpinned(running_unpinned: Running) -> Iterator[Server]:
    """The module's server with no pinned day, made ready for one test."""
    yield from ready(running_unpinned)


def ready(running: Running) -> Iterator[Server]:
    """A module's server with no reminder kept, no day marked, the made-up device
    enrolled, the counter as the test found it put back afterward, the clock at nine in
    the morning of the school day and a transport of the test's own."""
    client, at, state = running
    folder = state.settings.database_path.parent
    at.at, at.reads = local("09:00:00"), 0
    transport = Scripted(at, state.decision_lock)
    setattr(
        client.app.state,  # type: ignore[attr-defined]
        STATE_ATTRIBUTE,
        dataclasses.replace(state, push_transport=transport),
    )
    made = Server(client, at, transport, folder)
    made.write("DELETE FROM check_in_sends")
    made.write("DELETE FROM check_in_days")
    made.store.stop()
    made.store.enroll(ENDPOINT, P256DH, AUTH, at.at, replace=False)
    counter = made.store.counter()
    yield made
    made.write("UPDATE check_in_restore SET counter=?", counter)


# What is kept with a scheduled reminder, and how long it is held.


@pytest.mark.parametrize(
    ("clock", "held"), [("17:30:00", "5400"), ("18:29:59", "1801")], ids=["opening", "last"]
)
def test_a_scheduled_reminder_keeps_its_day_its_evening_and_when_it_was_handed_over(
    server: Server, caplog: pytest.LogCaptureFixture, clock: str, held: str
) -> None:
    """One tick inside the evening: one call, held for the whole seconds left to 19:00 at
    the last reading, and the kept reminder has the day, the evening's three instants and
    that instant. The clock is read four times, the last of them by the step that calls,
    and the decision lock is free during the call."""
    counter = server.store.counter()

    server.tick(server.restarted(), clock)

    assert server.transport.held_for() == [held]
    assert server.transport.seen == [(False, 4)]
    assert server.clock.reads == 4
    (row,) = server.kept()
    assert (row.day, row.answer, row.handed_at) == (TODAY, "accepted", local(clock))
    assert (row.opens_at, row.closes_at, row.expires_at) == (
        WINDOW.opens_at,
        WINDOW.closes_at,
        WINDOW.expires_at,
    )
    assert row.expires_at == local("19:00:00")
    assert int(held) == (row.expires_at - local(clock)) // timedelta(seconds=1)
    assert server.store.day(TODAY).reminded_at == local(clock)
    assert (server.store.counter(), server.mark()) == (counter + 1, counter + 1)
    assert lines(caplog) == [SENT]


def test_an_attempt_that_reaches_the_lock_at_the_close_keeps_nothing(server: Server) -> None:
    counter = server.store.counter()

    found = server.attempt("18:30:00")

    assert found == schedule.Unhanded(Step.WINDOW_MISSED)
    assert server.transport.sent == []
    assert server.kept() == []
    assert server.store.day(TODAY).reminded_at is None
    assert server.store.counter() == counter


# The close is reached while a first attempt is on its way.


def test_a_first_attempt_that_waits_for_the_lock_across_the_close_keeps_nothing(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    counter = server.store.counter()
    server.moved(monkeypatch, "lock", server.set_to("18:30:00"))
    reminders = server.restarted()

    server.tick(reminders, "18:29:59")
    server.tick(reminders, "18:30:30")

    assert server.transport.sent == []
    assert server.kept() == []
    assert server.store.day(TODAY).reminded_at is None
    assert server.store.counter() == counter
    assert lines(caplog) == [MISSED]


@pytest.mark.parametrize("where", ["commit", "queued"])
def test_a_reminder_kept_and_not_called_is_withdrawn_and_the_counter_stays_raised(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The clock reaches the close while the reminder is being kept, or while the step that
    calls waits its turn. The last reading before the call finds the evening closed:
    nothing is called, the kept reminder is taken back with the day's mark, and the
    counter and its mark file are one above their value before. A start after it says
    its own missed window."""
    counter = server.store.counter()
    withdrawn: list[tuple[int, date]] = []
    withdraw = server.store.withdraw_send

    def noted(send_id: int, day: date) -> bool:
        withdrawn.append((send_id, day))
        return withdraw(send_id, day)

    monkeypatch.setattr(server.store, "withdraw_send", noted)
    server.moved(monkeypatch, where, server.set_to("18:30:00"))
    reminders = server.restarted()

    server.tick(reminders, "18:29:59")
    server.tick(reminders, "18:30:30")

    assert server.transport.sent == []
    assert server.kept() == []
    assert server.store.day(TODAY).reminded_at is None
    assert (server.store.counter(), server.mark()) == (counter + 1, counter + 1)
    assert [day for _, day in withdrawn] == [TODAY]
    assert lines(caplog) == [MISSED]
    server.tick(server.restarted(), "18:31:00")
    assert server.transport.sent == []
    assert lines(caplog) == [MISSED, MISSED]


def test_a_withdrawal_that_fails_leaves_the_kept_reminder_whole_and_is_said_once(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*given: object) -> bool:
        raise sqlite3.OperationalError(ENDPOINT)

    monkeypatch.setattr(server.store, "withdraw_send", fails)
    server.moved(monkeypatch, "commit", server.set_to("18:30:00"))
    first = server.restarted()

    server.tick(first, "18:29:59")
    for later in ("18:30:00", "18:30:30"):
        server.tick(first, later)
    server.tick(server.restarted(), "18:31:00")

    assert server.transport.sent == []
    (row,) = server.kept()
    assert (row.answer, row.handed_at) == ("unknown", None)
    assert server.store.day(TODAY).reminded_at is not None
    assert lines(caplog) == ["2026-12-14: failed: OperationalError"]
    assert ENDPOINT not in caplog.text


def test_a_first_attempt_set_back_before_the_opening_is_withdrawn_and_made_again(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The clock is set back to before the opening after the reminder is kept: nothing is
    called, the kept reminder is taken back, nothing is said, and the next tick inside
    the evening hands it over."""
    server.moved(monkeypatch, "commit", server.set_to("17:29:59"))
    reminders = server.restarted()

    server.tick(reminders, "17:30:00")

    assert (server.transport.sent, server.kept(), lines(caplog)) == ([], [], [])
    server.tick(reminders, "17:30:00")
    assert len(server.transport.sent) == 1
    assert lines(caplog) == [SENT]


def test_a_call_that_cannot_be_reached_is_taken_back_and_said_by_its_kind(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step that calls cannot set how long the message is held: the transport is not
    called, the kept reminder is taken back, and the day's one line says what failed, by
    the name of its class alone. Nothing is tried again that day."""

    def fails(*given: object) -> PushRequest:
        raise ValueError(ENDPOINT)

    monkeypatch.setattr(routes, "held_for", fails)
    counter = server.store.counter()
    reminders = server.restarted()

    for clock in ("17:30:00", "17:30:30", "17:36:00"):
        server.tick(reminders, clock)

    assert (server.transport.sent, server.kept()) == ([], [])
    assert server.store.day(TODAY).reminded_at is None
    assert server.store.counter() == counter + 1
    assert lines(caplog) == ["2026-12-14: failed: ValueError"]
    assert ENDPOINT not in caplog.text


@pytest.mark.parametrize("where", ["read", "lock", "commit", "queued"])
@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("forward", [True, False], ids=["past the close", "set back"])
@pytest.mark.parametrize("restart", [False, True], ids=["same process", "restart"])
def test_a_clock_that_crosses_a_bound_while_an_attempt_is_on_its_way_ends_it_uncalled(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    retry: bool,
    forward: bool,
    restart: bool,
) -> None:
    """The clock passes the close, or is set back before the opening or before the 300
    seconds of a retry, while the tick reads, waits for the lock, keeps its send or waits
    to call. Nothing is called, and a send kept for the attempt is taken back, which
    leaves the counter one higher. Past the close a first attempt says its missed window
    once and a retry says nothing; neither is made later, by that process or by one
    started after it. Set back, nothing is said and the flags are put back, so the same
    process, or one started after it, makes the one attempt that was due and no other."""
    kept = [server.refused_at("17:30:00")] if retry else []
    counter = server.store.counter()
    back = "17:34:59.999999" if retry else "17:29:59"
    server.moved(monkeypatch, where, server.set_to("18:30:00" if forward else back))
    reminders = server.restarted()

    server.tick(reminders, "17:36:00")

    said = [MISSED] if forward and not retry else []
    assert (server.transport.sent, server.kept(), lines(caplog)) == ([], kept, said)
    assert server.store.day(TODAY).reminded_at is None
    assert server.store.counter() == counter + (where in ("commit", "queued"))
    after = server.restarted() if restart else reminders
    for clock in ("18:30:30", "18:31:00") if forward else ("17:36:30", "17:37:00"):
        server.tick(after, clock)
    if forward:
        # A process started after a missed window with nothing kept says its own.
        again = said if restart else []
        assert (server.transport.sent, lines(caplog)) == ([], [*said, *again])
        assert server.kept() == kept
    else:
        assert len(server.transport.sent) == 1
        assert len(server.kept()) == len(kept) + 1
        assert lines(caplog) == [SENT]


# The one try after a refusal.


def test_a_refused_reminder_is_tried_once_more_and_not_before_five_minutes(
    server: Server,
) -> None:
    """Refused at 17:30:00. A retry that reaches the lock a microsecond short of 17:35:00
    waits and keeps nothing; at 17:35:00 it is handed over; and with two kept for the day a
    further attempt of either kind ends under the lock with both as they were."""
    server.transport.answers = [REFUSED, REFUSED]
    first = server.attempt("17:30:00")
    assert isinstance(first, routes.Sent)
    assert first.outcome == "refused"
    (refused,) = server.kept()
    assert refused.handed_at == local("17:30:00")

    early = server.attempt("17:34:59.999999", refused_at=refused.handed_at)
    assert early == schedule.Unhanded(Step.WAIT)
    assert len(server.transport.sent) == 1
    assert server.kept() == [refused]

    second = server.attempt("17:35:00", refused_at=refused.handed_at)
    assert isinstance(second, routes.Sent)
    assert server.transport.held_for() == ["5400", "5100"]
    both = server.kept()
    assert [row.handed_at for row in both] == [local("17:30:00"), local("17:35:00")]

    for refused_at in (None, both[1].handed_at):
        ended = server.attempt("18:00:00", refused_at=refused_at)
        assert ended == schedule.Unhanded(Step.DONE)
    assert len(server.transport.sent) == 2
    assert server.kept() == both


@pytest.mark.parametrize("fails", [None, "read", "lock"])
def test_the_process_that_was_refused_tries_once_more_at_300_seconds_and_never_again(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    fails: str | None,
) -> None:
    """Refused at 17:30:00, with no restart. A tick 299.999 seconds later calls nothing;
    the tick at 300 seconds makes the one retry; no later tick calls again. When the kept
    reminders cannot be read at that tick, by the tick itself or again under the lock,
    nothing is kept, it is said once, and the next tick makes the retry."""
    server.transport.answers = [REFUSED, REFUSED]
    reminders = server.restarted()
    server.tick(reminders, "17:30:00")
    server.tick(reminders, "17:34:59.999000")
    assert len(server.transport.sent) == 1
    if fails is not None:
        read = server.store.reminders_for
        left = [1 if fails == "read" else 2]

        def unread(*given: object, **named: object) -> list[Send]:
            left[0] -= 1
            if left[0] == 0:
                raise sqlite3.OperationalError(ENDPOINT)
            return read(*given, **named)  # type: ignore[arg-type]

        monkeypatch.setattr(server.store, "reminders_for", unread)

    server.tick(reminders, "17:35:00")

    assert len(server.transport.sent) == (2 if fails is None else 1)
    assert len(server.kept()) == len(server.transport.sent)
    for later in ("17:35:30", "17:36:00", "18:00:00", "18:29:59", "18:30:00"):
        server.tick(reminders, later)
    assert len(server.transport.sent) == 2
    retried = "17:35:00" if fails is None else "17:35:30"
    assert [row.handed_at for row in server.kept()] == [local("17:30:00"), local(retried)]
    said = [] if fails is None else ["2026-12-14: failed: OperationalError"]
    assert lines(caplog) == [REFUSAL, *said, REFUSAL]
    assert ENDPOINT not in caplog.text


@pytest.mark.parametrize("fraction", ["04", "04.600000"])
def test_a_retry_waits_300_seconds_from_the_instant_the_refused_one_was_handed_over(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    fraction: str,
) -> None:
    """Kept at 17:30:00 and handed over four seconds later, with or without a fraction of
    a second: held for the whole seconds from that instant, and the one retry, by a
    process started after the refusal, is made no earlier than 300 seconds after it."""
    server.transport.answers = [REFUSED, REFUSED]
    server.moved(monkeypatch, "commit", server.set_to(f"17:30:{fraction}"))
    server.tick(server.restarted(), "17:30:00")
    (refused,) = server.kept()
    assert refused.handed_at == local(f"17:30:{fraction}")
    assert refused.sent_at == local("17:30:00")
    assert server.transport.held_for() == ["5395" if "." in fraction else "5396"]

    reminders = server.restarted()
    for early in ("17:35:00", "17:35:03.999999", "17:35:04"):
        if local(early) < local(f"17:35:{fraction}"):
            server.tick(reminders, early)
    assert len(server.transport.sent) == 1
    server.tick(reminders, f"17:35:{fraction}")
    assert len(server.transport.sent) == 2
    for later in ("17:40:30", "18:00:00", "18:29:59", "18:30:00"):
        server.tick(reminders, later)
        server.tick(server.restarted(), later)
    assert len(server.transport.sent) == 2
    assert len(server.kept()) == 2
    assert lines(caplog) == [REFUSAL, REFUSAL]


def test_a_refusal_set_back_in_time_is_not_tried_again_before_its_300_seconds(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    server.transport.answers = [REFUSED]
    reminders = server.restarted()
    server.tick(reminders, "17:30:04")
    for clock in ("17:20:00", "17:29:59", "17:30:04", "17:35:03.999999"):
        server.tick(reminders, clock)
    assert len(server.transport.sent) == 1
    server.tick(reminders, "17:35:04")
    assert len(server.transport.sent) == 2
    assert lines(caplog) == [REFUSAL, SENT]


@pytest.mark.parametrize("where", ["lock", "commit", "queued"])
def test_a_retry_that_reaches_the_close_on_its_way_is_not_made_and_says_nothing(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Refused at 18:24:59; the retry of 18:29:59 finds the evening closed under the lock,
    or at the last reading after its send was kept. Nothing more is called, a send kept
    for the retry is taken back, the refused reminder stays as it was, the day stays
    unmarked and nothing is said."""
    refused = server.refused_at("18:24:59")
    counter = server.store.counter()
    server.moved(monkeypatch, where, server.set_to("18:30:01"))
    reminders = server.restarted()

    server.tick(reminders, "18:29:59")
    server.tick(reminders, "18:30:30")

    assert server.transport.sent == []
    assert server.kept() == [refused]
    assert server.store.day(TODAY).reminded_at is None
    # Under the lock nothing was kept at all; after it, the send that was taken back.
    assert server.store.counter() == counter + (0 if where == "lock" else 1)
    assert lines(caplog) == []


def test_a_retry_a_second_before_the_close_is_handed_over(server: Server) -> None:
    server.refused_at("18:24:59")

    server.tick(server.restarted(), "18:29:59")

    assert server.transport.held_for() == ["1801"]
    assert len(server.kept()) == 2


def test_a_retry_set_back_while_it_waits_for_the_lock_keeps_nothing_and_is_made_later(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = server.refused_at("18:00:00")
    counter = server.store.counter()
    server.moved(monkeypatch, "lock", server.set_to("18:03:00"))
    reminders = server.restarted()

    server.tick(reminders, "18:05:00")

    assert (server.transport.sent, server.kept(), lines(caplog)) == ([], [refused], [])
    assert server.store.counter() == counter
    server.tick(reminders, "18:05:00")
    assert len(server.transport.sent) == 1
    assert lines(caplog) == [SENT]


# The kept reminders change while an attempt waits for the lock.


def test_a_retry_whose_refused_reminder_changed_while_it_waited_decides_from_the_new_one(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the retry waits for the lock the refused reminder gets another hand-over
    time. The retry keeps nothing and says nothing; the next ticks wait 300 seconds from
    the new time and then make the one retry."""
    refused = server.refused_at("17:30:00")

    def handed_later() -> None:
        server.store.keep_answer(
            refused.send_id,
            "refused",
            refused.reason,
            handed_at=local("17:33:00"),
            unmark=None,
            gone=None,
        )

    server.moved(monkeypatch, "lock", handed_later)
    reminders = server.restarted()

    server.tick(reminders, "17:35:00")
    server.tick(reminders, "17:37:59.999999")

    assert (server.transport.sent, lines(caplog)) == ([], [])
    assert len(server.kept()) == 1
    server.tick(reminders, "17:38:00")
    assert len(server.transport.sent) == 1
    assert [row.handed_at for row in server.kept()] == [local("17:33:00"), local("17:38:00")]
    assert lines(caplog) == [SENT]


def test_a_first_attempt_that_finds_a_reminder_kept_while_it_waited_says_already_reminded(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def accepted() -> None:
        send_id = server.store.begin_send(
            routes.REMINDER, SIMULATED, local("17:30:00"), WINDOW.expires_at, day=TODAY
        )
        server.store.keep_answer(send_id, "accepted", None, unmark=None, gone=None)

    server.moved(monkeypatch, "lock", accepted)
    reminders = server.restarted()

    for clock in ("17:30:00", "17:30:30", "17:31:00"):
        server.tick(reminders, clock)

    assert server.transport.sent == []
    assert len(server.kept()) == 1
    assert lines(caplog) == [ALREADY]


# Answers that are not known.


def test_a_reminder_kept_with_no_answer_counts_as_handed_over_after_a_restart(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    """A process stopped after the reminder was kept and before any answer: the kept
    reminder has no hand-over time, and a start after it calls nothing."""
    server.store.begin_send(
        routes.REMINDER,
        SIMULATED,
        local("17:30:00"),
        WINDOW.expires_at,
        day=TODAY,
        closes_at=WINDOW.closes_at,
        opens_at=WINDOW.opens_at,
    )

    for clock in ("17:40:00", "17:46:00", "18:30:00"):
        server.tick(server.restarted(), clock)

    (row,) = server.kept()
    assert (row.answer, row.handed_at) == ("unknown", None)
    assert server.transport.sent == []
    assert lines(caplog) == [ALREADY, ALREADY]


@pytest.mark.parametrize("failure", [sqlite3.OperationalError, CounterExhausted])
def test_a_refusal_whose_answer_cannot_be_kept_is_not_known_and_is_never_tried_again(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    failure: type[Exception],
) -> None:
    def fails(*given: object, **named: object) -> None:
        raise failure(ENDPOINT)

    withdrawn: list[object] = []
    monkeypatch.setattr(server.store, "keep_answer", fails)
    monkeypatch.setattr(server.store, "withdraw_send", lambda *given: withdrawn.append(given))
    server.transport.answers = [REFUSED]
    reminders = server.restarted()

    for clock in ("17:30:00", "17:35:00", "18:00:00", "18:30:00"):
        server.tick(reminders, clock)

    assert len(server.transport.sent) == 1
    (row,) = server.kept()
    assert (row.answer, row.handed_at) == ("unknown", None)
    assert server.store.device() is not None
    assert withdrawn == []
    assert lines(caplog) == ["2026-12-14: unknown (simulated)"]
    assert ENDPOINT not in caplog.text


class FailsAt:
    """The store's own connection with one statement made to fail: the one that is the
    ``at``-th from when this is put in its place. Everything else is the connection's."""

    def __init__(self, real: sqlite3.Connection, at: int) -> None:
        self._real = real
        self._left = at

    def execute(self, *given: object) -> sqlite3.Cursor:
        self._left -= 1
        if self._left == 0:
            raise sqlite3.OperationalError(ENDPOINT)
        return self._real.execute(*given)  # type: ignore[arg-type]

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


@pytest.mark.parametrize("at", [1, 2, 3, 4, 5, 6, None])
def test_an_answer_is_kept_whole_or_not_at_all_whichever_of_its_statements_fails(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    at: int | None,
) -> None:
    """A scheduled reminder is refused with its subscription gone. The store fails at the
    start of the answer's transaction or at one of the five statements it makes after it:
    none of the answer, the hand-over time, the day's mark taken back and the device
    removed is kept, and the line says the answer is not known. With no failure all four
    are kept together."""
    keep = server.store.keep_answer
    real = getattr(server.store, "_connection")  # noqa: B009

    def failing(*given: object, **named: object) -> None:
        setattr(server.store, "_connection", real if at is None else FailsAt(real, at))  # noqa: B010
        try:
            keep(*given, **named)  # type: ignore[arg-type]
        finally:
            setattr(server.store, "_connection", real)  # noqa: B010

    monkeypatch.setattr(server.store, "keep_answer", failing)
    server.transport.answers = [PushAnswer("refused", "410 Gone", gone=True)]
    counter = server.store.counter()

    server.tick(server.restarted(), "17:30:00")

    (row,) = server.kept()
    if at is None:
        assert (row.answer, row.reason, row.handed_at) == ("refused", "410 Gone", local("17:30:00"))
        assert server.store.day(TODAY).reminded_at is None
        assert (server.store.device(), server.store.counter()) == (None, counter + 2)
        assert lines(caplog) == ["2026-12-14: refused (simulated, 410)"]
    else:
        assert (row.answer, row.reason, row.handed_at) == ("unknown", None, None)
        assert server.store.day(TODAY).reminded_at == local("17:30:00")
        assert server.store.device() is not None
        assert server.store.counter() == counter + 1
        assert lines(caplog) == ["2026-12-14: unknown (simulated)"]
    assert ENDPOINT not in caplog.text


def test_a_transport_that_raises_leaves_an_answer_not_known_with_its_hand_over_time(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    withdrawn: list[object] = []
    monkeypatch.setattr(server.store, "withdraw_send", lambda *given: withdrawn.append(given))
    server.transport.answers = [OSError(ENDPOINT)]
    reminders = server.restarted()

    for clock in ("17:30:00", "17:35:00", "18:00:00"):
        server.tick(reminders, clock)

    (row,) = server.kept()
    assert (row.answer, row.handed_at) == ("unknown", local("17:30:00"))
    assert (len(server.transport.sent), withdrawn) == (1, [])
    assert lines(caplog) == ["2026-12-14: unknown (simulated)"]
    assert ENDPOINT not in caplog.text


# What taking a kept reminder back touches.


def reserved(server: Server, clock: str = "17:30:00") -> int:
    """Keep one scheduled reminder for the school day with no answer; its id."""
    return server.store.begin_send(
        routes.REMINDER,
        SIMULATED,
        local(clock),
        WINDOW.expires_at,
        day=TODAY,
        closes_at=WINDOW.closes_at,
        opens_at=WINDOW.opens_at,
    )


def test_only_an_unanswered_reminder_of_that_day_with_no_hand_over_time_is_taken_back(
    server: Server,
) -> None:
    answered = server.refused_at("17:30:00")
    called = reserved(server, "17:36:00")
    server.store.keep_answer(
        called, "unknown", None, handed_at=local("17:36:00"), unmark=None, gone=None
    )
    waiting = reserved(server, "17:37:00")
    test = server.store.begin_send(
        routes.TEST, SIMULATED, local("17:38:00"), local("17:39:00"), day=None
    )
    before = (server.store.sends(), server.store.day(TODAY), server.store.counter())

    refused = [
        server.store.withdraw_send(waiting + 100, TODAY),
        server.store.withdraw_send(answered.send_id, TODAY),
        server.store.withdraw_send(called, TODAY),
        server.store.withdraw_send(waiting, TODAY + timedelta(days=1)),
        server.store.withdraw_send(test, TODAY),
    ]

    assert refused == [False] * 5
    assert (server.store.sends(), server.store.day(TODAY), server.store.counter()) == before


def test_taking_back_the_twenty_first_reminder_leaves_nineteen_and_every_test_message(
    server: Server,
) -> None:
    """Keeping a reminder beyond the twenty kept lets the oldest go at once; taking the
    new one back does not bring it back. Test messages and the time of the last one, a
    mark another send owns and the counter are as they were."""
    for minute in range(20):
        server.undated(local("12:00:00") + timedelta(minutes=minute), "accepted")
    test = server.store.begin_send(
        routes.TEST, SIMULATED, local("16:00:00"), local("16:01:00"), day=None
    )
    old = server.store.sends_of(routes.REMINDER)
    counter = server.store.counter()

    kept = reserved(server)
    assert (server.store.counter(), server.mark()) == (counter + 1, counter + 1)
    assert server.store.sends_of(routes.REMINDER)[1:] == old[:-1]
    later = server.store.begin_send(
        routes.TEST, SIMULATED, local("17:31:00"), local("17:32:00"), day=None
    )
    device = server.store.device()

    assert server.store.withdraw_send(kept, TODAY) is True

    assert server.store.sends_of(routes.REMINDER) == old[:-1]
    assert [send.send_id for send in server.store.sends_of(routes.TEST)] == [later, test]
    assert server.store.device() == device
    assert server.store.day(TODAY).reminded_at is None
    assert (server.store.counter(), server.mark()) == (counter + 1, counter + 1)


@pytest.mark.parametrize("owner", ["another send", "no send"])
def test_taking_a_reminder_back_keeps_a_days_mark_it_does_not_own(
    server: Server, owner: str
) -> None:
    kept = reserved(server)
    server.write(
        "UPDATE check_in_days SET reminded_by=? WHERE day=?",
        kept + 7 if owner == "another send" else None,
        TODAY.isoformat(),
    )

    assert server.store.withdraw_send(kept, TODAY) is True

    assert server.kept() == []
    assert server.store.day(TODAY).reminded_at == local("17:30:00")


@pytest.mark.parametrize("owner", ["another send", "no send"])
def test_a_day_marked_by_another_send_or_by_none_is_still_not_reminded_again(
    server: Server, caplog: pytest.LogCaptureFixture, owner: str
) -> None:
    assert server.store.mark_reminded(TODAY, local("12:00:00")) is True
    if owner == "another send":
        server.write("UPDATE check_in_days SET reminded_by=41 WHERE day=?", TODAY.isoformat())
    reminders = server.restarted()

    for clock in ("17:30:00", "17:30:30", "18:00:00"):
        server.tick(reminders, clock)

    assert (server.transport.sent, server.kept()) == ([], [])
    assert server.store.day(TODAY).reminded_at == local("12:00:00")
    assert lines(caplog) == [ALREADY]


# A start that is held, and the check-in off.


@pytest.mark.parametrize("launch", [schedule.PRIVATE_CHECK, None])
def test_a_schedule_on_a_start_that_is_not_the_households_own_never_reads_the_store(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    launch: str | None,
) -> None:
    read: list[str] = []
    for name in ("reminders_for", "sends", "sends_of", "day", "device", "counter"):
        monkeypatch.setattr(server.store, name, lambda *given, _n=name, **named: read.append(_n))
    settings = dataclasses.replace(server.state.settings, check_in_launch=launch)
    reminders = routes.reminders_of(dataclasses.replace(server.state, settings=settings))

    for clock in ("17:25:00", "17:30:00", "17:30:30", "18:00:00", "18:29:59", "18:30:00"):
        server.tick(reminders, clock)

    assert (read, server.transport.sent, lines(caplog)) == ([], [], [])


# The schedule's task is stopped while an attempt is on its way.


class Held:
    """A place where a step waits until the test lets it go on, with no sleeping: the step
    says it got there, and the test says when to go."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.go = threading.Event()

    def __call__(self) -> None:
        self.reached.set()
        assert self.go.wait(WAITED)


@pytest.mark.parametrize(
    ("where", "calls", "answer", "handed", "later"),
    [
        ("before", 0, None, False, [REFUSAL]),
        ("keeping", 0, "unknown", False, [ALREADY]),
        ("never started", 0, "unknown", False, [ALREADY]),
        ("queued", 1, "unknown", False, [ALREADY]),
        ("calling", 1, "unknown", False, [ALREADY]),
        ("before the answer", 1, "unknown", False, [ALREADY]),
        ("answering", 1, "refused", True, [SENT]),
        ("answering and failing", 1, "unknown", False, [ALREADY]),
        ("before the withdrawal", 0, "unknown", False, []),
        ("withdrawing", 0, None, False, [MISSED]),
    ],
)
@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
def test_a_schedule_stopped_while_an_attempt_is_on_its_way_leaves_what_was_kept_by_then(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    calls: int,
    answer: str | None,
    handed: bool,
    later: list[str],
    retry: bool,
) -> None:
    """The task is stopped before the send is kept, while it is being kept, while the step
    that calls has not started and never does, while that step
    waits its turn, while the transport is being called, after the call and
    before its answer is kept, while the answer is being kept, while an answer is being
    kept that the store then fails to keep, after a last reading that
    said not to call and before the kept send is taken back, and while it is being taken
    back. A step under the lock that had started ends whole; nothing after it is done; the
    stopped process says nothing. A kept send with no answer stays, counts as handed over
    for a later start and is never taken back on a missing result: only the step that
    would have called takes one back. ``later`` is what a start after a stopped first
    attempt says. Stopped as the one retry after a refusal, the refused reminder stays as
    it was: a start after it makes that retry only where nothing was kept for it, and
    says nothing where a second reminder is kept, whatever its answer."""
    withdrawn: list[int] = []
    withdraw = server.store.withdraw_send

    def noted(send_id: int, day: date) -> bool:
        withdrawn.append(send_id)
        return withdraw(send_id, day)

    monkeypatch.setattr(server.store, "withdraw_send", noted)
    lock = server.state.decision_lock
    held = Held()
    finished = threading.Event()
    reached_call = routes.handed

    def handed_then(*given: object, **named: object) -> routes.Handed:
        try:
            return reached_call(*given, **named)  # type: ignore[arg-type]
        finally:
            finished.set()

    monkeypatch.setattr(routes, "handed", handed_then)
    closing_in = where in ("before the withdrawal", "withdrawing")
    first = [server.refused_at("18:24:00" if closing_in else "17:30:00")] if retry else []
    server.transport.answers = [REFUSED]
    by_lock = where in ("before", "before the answer", "before the withdrawal")
    assert server.client.portal is not None
    take = functools.partial(server.client.portal.call, lock.acquire)
    if where == "before":
        take()
    elif where == "keeping":
        server.moved(monkeypatch, "commit", held)
    elif where == "queued":
        server.moved(monkeypatch, "queued", held)
    elif where == "calling":
        server.transport.during = held
    elif where == "before the answer":
        server.transport.during = take
    elif where == "answering":
        server.moved(monkeypatch, "answered", held)
    elif where == "answering and failing":

        def fails(*given: object, **named: object) -> None:
            held()
            raise sqlite3.OperationalError

        monkeypatch.setattr(server.store, "keep_answer", fails)
    elif where == "never started":
        to_thread = asyncio.to_thread

        async def never(work: Callable[..., object], *given: object) -> object:
            if work is not routes.handed:
                return await to_thread(work, *given)
            held.reached.set()
            return await asyncio.Event().wait()

        monkeypatch.setattr(asyncio, "to_thread", never)
    elif where == "before the withdrawal":
        server.moved(monkeypatch, "commit", server.set_to("18:30:00"))
        server.moved(monkeypatch, "queued", take)
    else:
        server.moved(monkeypatch, "commit", server.set_to("18:30:00"))
        server.moved(monkeypatch, "withdrawn", held)
    counter = server.store.counter()
    old = server.restarted()
    began = "18:29:59" if closing_in else "17:36:00" if retry else "17:30:00"
    after = ("18:31:00",) if closing_in else ("17:37:00", "17:37:30", "17:42:30")
    if retry:
        later = [REFUSAL] if where == "before" else []
    elif not closing_in:
        after = ("17:31:00", "17:35:00", "17:35:30")

    task = server.begun(old, began)
    try:
        if by_lock:
            if where != "before":
                assert finished.wait(WAITED)
            server.settle()
        else:
            assert held.reached.wait(WAITED)
        server.call(task.cancel)
        server.settle()
        if where in ("queued", "calling"):
            # A start after it looks while the old call is still on its way: it calls
            # nothing, and while the step that calls has not started, nothing was called
            # at all and nothing is taken back.
            server.tick(server.restarted(), after[0])
            assert lines(caplog) == ([] if retry else [ALREADY])
            assert len(server.transport.sent) == (0 if where == "queued" else 1)
            assert withdrawn == []
            caplog.clear()
    finally:
        held.go.set()
        if by_lock:
            server.call(lock.release)
    assert server.stopped(task)
    if where in ("queued", "calling"):
        assert finished.wait(WAITED)
        server.settle()

    assert len(server.transport.sent) == calls
    assert [held for held, _ in server.transport.seen] == [False] * calls
    rows = server.kept()
    assert rows[: len(first)] == first
    assert [row.answer for row in rows[len(first) :]] == ([] if answer is None else [answer])
    assert [row.handed_at is not None for row in rows[len(first) :]] == [handed] * (
        len(rows) - len(first)
    )
    assert server.store.device() is not None
    marked = answer == "unknown"
    assert (server.store.day(TODAY).reminded_at is not None) == marked
    assert server.store.counter() == counter + (0 if where == "before" else 1)
    assert len(withdrawn) == (1 if where == "withdrawing" else 0)
    assert lines(caplog) == []

    # A start before the evening opens says nothing and calls nothing, whatever is kept.
    server.tick(server.restarted(), "17:00:00")
    assert (lines(caplog), len(server.transport.sent)) == ([], calls)
    new = server.restarted()
    for clock in after:
        server.tick(new, clock)
    assert lines(caplog) == later
    assert len(server.transport.sent) == calls + sum(line in (SENT, REFUSAL) for line in later)
    assert len(withdrawn) == (1 if where == "withdrawing" else 0)


# A pinned day keeps its own evening.


@pytest.mark.parametrize(
    ("answer", "said"), [(REFUSED, REFUSAL), (ACCEPTED, SENT)], ids=["refused", "accepted"]
)
def test_a_pinned_days_reminder_is_not_followed_by_anything_on_the_next_real_evening(
    server: Server, caplog: pytest.LogCaptureFixture, answer: PushAnswer, said: str
) -> None:
    """The household day is pinned to Monday. Handed over on the real Monday at 18:27, its
    kept evening is Monday's: on the real Tuesday at 17:30 that evening is closed, so
    nothing is called and nothing is said, before a restart or after one, and nothing
    kept or said carries Tuesday's date."""
    tuesday = TODAY + timedelta(days=1)
    server.transport.answers = [answer]
    reminders = server.restarted()
    server.tick(reminders, "18:27:00")
    (row,) = server.kept()
    assert (row.day, row.closes_at) == (TODAY, local("18:30:00"))

    server.tick(reminders, "17:30:00", tuesday)
    server.tick(server.restarted(), "17:30:00", tuesday)
    server.tick(server.restarted(), "17:36:00", tuesday)

    assert len(server.transport.sent) == 1
    assert server.kept() == [row]
    assert lines(caplog) == [said]
    assert tuesday.isoformat() not in caplog.text


def test_a_new_process_on_a_pinned_day_with_nothing_kept_uses_the_real_evening(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    """Pinned to Monday with no reminder kept for it, a process started on the real Tuesday
    evaluates once inside Tuesday's real evening: the kept reminder has the pinned day and
    Tuesday's instants."""
    tuesday = TODAY + timedelta(days=1)
    reminders = server.restarted()

    server.tick(reminders, "17:29:59", tuesday)
    server.tick(reminders, "17:31:00", tuesday)

    (row,) = server.kept()
    assert (row.day, row.opens_at, row.closes_at) == (
        TODAY,
        local("17:30:00", tuesday),
        local("18:30:00", tuesday),
    )
    assert lines(caplog) == [SENT]


@pytest.mark.parametrize("where", ["read", "lock"])
def test_a_pinned_first_attempt_held_into_the_next_real_evening_says_its_missed_window(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Pinned to Monday. A first attempt's tick of the real Monday 18:29:50 is held, while
    it reads or while it waits for the lock, until the real Tuesday 17:31: it is judged
    by the evening it was started in, calls nothing, keeps nothing and says Monday's
    missed window. The same process then does nothing; a new one evaluates once, in the
    real Tuesday's evening, for the pinned day."""
    tuesday = TODAY + timedelta(days=1)
    server.moved(monkeypatch, where, server.set_to("17:31:00", tuesday))
    reminders = server.restarted()

    server.tick(reminders, "18:29:50")
    server.tick(reminders, "17:31:30", tuesday)

    assert (server.transport.sent, server.kept(), lines(caplog)) == ([], [], [MISSED])
    server.tick(server.restarted(), "17:32:00", tuesday)
    (row,) = server.kept()
    assert (row.day, row.closes_at) == (TODAY, local("18:30:00", tuesday))
    assert lines(caplog) == [MISSED, SENT]


# With no pinned day, the day itself can change while an attempt is on its way.


def test_with_no_pinned_day_the_line_the_kept_reminder_and_the_days_mark_name_one_day(
    unpinned: Server, caplog: pytest.LogCaptureFixture
) -> None:
    unpinned.tick(unpinned.restarted(), "17:30:00")

    (row,) = unpinned.kept()
    assert row.day == TODAY
    assert unpinned.store.day(TODAY).reminded_at == local("17:30:00")
    assert lines(caplog) == [SENT]
    assert unpinned.clock.reads == 4


@pytest.mark.parametrize("where", ["read", "lock", "commit", "queued"])
@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("forward", [True, False], ids=["forward", "backward"])
def test_a_day_that_changes_while_an_attempt_is_on_its_way_ends_it_with_nothing_handed_over(
    unpinned: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    retry: bool,
    forward: bool,
) -> None:
    """The household day moves to the next day, or back to the day before, while the tick
    reads, waits for the lock, keeps its send or waits to call. Nothing is called and
    nothing stays kept for the attempt; a refused reminder stays as it was. Forward, a
    first attempt says its day's missed window once and a retry says nothing, and the
    next day is evaluated once on its own. Backward, nothing is said and the flags are
    put back: when the clock is in the evening again, the same process makes the one
    attempt that was due."""
    kept = [unpinned.refused_at("17:30:00")] if retry else []
    other = TODAY + timedelta(days=1 if forward else -1)
    unpinned.moved(monkeypatch, where, unpinned.set_to("09:00:00", other))
    reminders = unpinned.restarted()

    unpinned.tick(reminders, "17:36:00")

    said = [MISSED] if forward and not retry else []
    assert (unpinned.transport.sent, unpinned.kept(), lines(caplog)) == ([], kept, said)
    assert unpinned.store.day(TODAY).reminded_at is None
    if forward:
        unpinned.tick(reminders, "17:30:00", other)
        unpinned.tick(reminders, "17:30:30", other)
        assert unpinned.kept() == kept
        assert [line[:12] for line in lines(caplog)] == [*(s[:12] for s in said), "2026-12-15: "]
    else:
        unpinned.tick(reminders, "17:36:30")
        unpinned.tick(reminders, "17:37:00")
        assert len(unpinned.transport.sent) == 1
        assert len(unpinned.kept()) == len(kept) + 1
        assert lines(caplog) == [SENT]


# An evening kept under another zone setting stays the evening in force.


@pytest.mark.parametrize(
    ("clock", "calls"),
    [("20:34:59.999000", 0), ("20:35:00", 1), ("21:29:59.999999", 1), ("21:30:00", 0)],
    ids=["299.999 s", "300 s", "before its close", "at its close"],
)
@pytest.mark.parametrize("east", [False, True], ids=["kept to the west", "kept to the east"])
def test_a_retry_is_judged_by_the_instants_its_refused_reminder_was_kept_with(
    server: Server, caplog: pytest.LogCaptureFixture, clock: str, calls: int, east: bool
) -> None:
    """A reminder refused at 17:30 Pacific, kept with that evening's instants. A process
    whose household zone is the fixtures' own, three hours east, finds its own evening
    closed at those times: the one retry is still made from 300 seconds after the
    refusal up to the kept close, with the kept instants and a lifetime counted to the
    kept expiry, and not at the kept close. The other way round, a reminder refused at
    17:30 in the fixtures' zone and a process on Pacific time, whose own evening has
    not opened at any of those times: the same, three hours earlier."""
    west = ZoneInfo("America/Los_Angeles")
    pacific = schedule.window_on(TODAY, ZONE if east else west)
    back = timedelta(hours=3 if east else 0)
    assert pacific.opens_at == local("20:30:00") - back
    state = server.state
    if east:
        state = dataclasses.replace(state, clock=clock_from(TODAY, "America/Los_Angeles"))

    def tick(reminders: Reminders, wall: str) -> None:
        server.clock.at = local(wall) - back
        assert server.client.portal is not None
        server.client.portal.call(reminders.tick)

    send_id = server.store.begin_send(
        routes.REMINDER,
        SIMULATED,
        pacific.opens_at,
        pacific.expires_at,
        day=TODAY,
        closes_at=pacific.closes_at,
        opens_at=pacific.opens_at,
    )
    server.store.keep_answer(
        send_id, "refused", "403", handed_at=pacific.opens_at, unmark=TODAY, gone=None
    )
    reminders = routes.reminders_of(state)

    tick(reminders, clock)
    tick(reminders, "21:30:30")

    assert len(server.transport.sent) == calls
    assert lines(caplog) == [SENT] * calls
    rows = server.kept()
    assert len(rows) == 1 + calls
    assert {(row.opens_at, row.closes_at, row.expires_at) for row in rows} == {
        (pacific.opens_at, pacific.closes_at, pacific.expires_at)
    }
    if calls:
        left = (pacific.expires_at - (local(clock) - back)) // timedelta(seconds=1)
        assert server.transport.held_for() == [str(left)]


# A device that takes the enrolled one's place.


@pytest.mark.parametrize(
    ("answer", "calls"),
    [(REFUSED, 2), (ACCEPTED, 1), (None, 1)],
    ids=["refused", "accepted", "unknown"],
)
def test_a_device_enrolled_after_a_refusal_gets_the_one_retry_and_no_other_gets_a_second(
    server: Server, answer: PushAnswer | None, calls: int
) -> None:
    other = ENDPOINT + "Other"
    server.transport.answers = [OSError("no answer") if answer is None else answer]
    server.tick(server.restarted(), "17:30:00")
    server.store.enroll(other, P256DH, AUTH, local("17:33:00"), replace=True)
    reminders = server.restarted()

    for clock in ("17:34:00", "17:34:59.999999", "17:35:00", "17:40:30", "18:29:59", "18:30:00"):
        server.tick(reminders, clock)
        if clock == "17:34:59.999999":
            assert len(server.transport.sent) == 1

    assert [request.endpoint for request in server.transport.sent] == [ENDPOINT, other][:calls]


# Reminders kept without a day.


@pytest.mark.parametrize(
    ("rows", "calls", "said"),
    [
        ([("17:30:00", 0, "refused")], 0, [ALREADY]),
        ([("17:30:00", 0, "refused"), ("17:35:00", 0, "refused")], 0, []),
        ([("17:30:00", 0, "accepted")], 0, [ALREADY]),
        ([("17:30:00", 0, "unknown")], 0, [ALREADY]),
        ([("17:30:00", -1, "refused")], 1, [SENT]),
        ([("17:30:00", 1, "refused")], 1, [SENT]),
    ],
    ids=["refused", "two refused", "accepted", "unknown", "the day before", "another day"],
)
def test_a_reminder_kept_without_a_day_counts_for_its_own_date_and_is_never_tried_again(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    rows: list[tuple[str, int, str]],
    calls: int,
    said: list[str],
) -> None:
    for clock, days, answer in rows:
        server.undated(local(clock, TODAY + timedelta(days=days)), answer)
    reminders = server.restarted()

    for clock in ("17:40:00", "17:46:00", "18:00:00", "18:29:59", "18:30:00"):
        server.tick(reminders, clock)

    assert len(server.transport.sent) == calls
    assert lines(caplog) == said


@pytest.mark.parametrize(("sent_on", "calls"), [(1, 1), (2, 0)], ids=["neither", "real date"])
def test_under_a_pinned_day_a_reminder_kept_without_a_day_counts_on_the_real_date_too(
    server: Server, sent_on: int, calls: int
) -> None:
    """Pinned to Monday and ticked on the real Wednesday: a reminder kept without a day on
    the real Tuesday is not counted, and one kept on the real Wednesday is."""
    wednesday = TODAY + timedelta(days=2)
    server.undated(local("12:00:00", TODAY + timedelta(days=sent_on)), "accepted")

    server.tick(server.restarted(), "17:40:00", wednesday)

    assert len(server.transport.sent) == calls


@pytest.mark.parametrize("scheduled_too", [False, True])
def test_a_reminder_a_press_made_is_one_hand_over_and_never_the_start_of_a_retry(
    server: Server, caplog: pytest.LogCaptureFixture, scheduled_too: bool
) -> None:
    """A reminder kept with its day and no evening, refused: it counts and is not tried
    again. Beside a scheduled reminder that was refused, the two end the day."""
    server.refused_at("17:30:00", scheduled=False)
    if scheduled_too:
        server.refused_at("17:31:00")
    reminders = server.restarted()

    for clock in ("17:40:00", "17:46:00", "18:00:00"):
        server.tick(reminders, clock)

    assert server.transport.sent == []
    assert lines(caplog) == ([] if scheduled_too else [ALREADY])


# A counter with no room left.


def test_with_no_room_on_the_counter_a_scheduled_reminder_fails_once_and_a_test_is_sent(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    server.write("UPDATE check_in_restore SET counter=?", FULL)
    reminders = server.restarted()

    for clock in ("17:30:00", "17:30:30", "17:35:00"):
        server.tick(reminders, clock)

    assert server.transport.sent == []
    assert server.kept() == []
    assert server.store.day(TODAY).reminded_at is None
    assert lines(caplog) == ["2026-12-14: failed: CounterExhausted"]
    assert all(record.exc_info is None for record in caplog.records)
    assert server.client.portal is not None
    for test, decision in ((True, rules.SEND), (False, routes.NOT_MADE)):
        sent = server.client.portal.call(
            functools.partial(
                routes.send_reminder, server.state, test=test, asking=device_id_of(ENDPOINT)
            )
        )
        assert sent.decision == decision
    assert sent.said == routes.CANNOT_BE_MADE
    assert len(server.transport.sent) == 1
    assert server.store.day(TODAY).reminded_at is None
    assert server.store.counter() == FULL


def test_with_no_room_on_the_counter_an_enrollment_is_answered_503_and_changes_nothing(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    """Through the real handlers: the press is answered 503 with the sentence a device that
    could not be enrolled gets, the device and the counter are as they were, and one line
    says so by its kind alone. A test from the enrolled device is still sent, and its Stop
    still stops."""
    assert not isinstance(CounterExhausted(), routes.STORE_FAILED)
    server.write("UPDATE check_in_restore SET counter=?", FULL)
    device = server.store.device()
    body = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": AUTH}
    named = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}

    answered = server.client.post("/student/check-in/remind", json=body)

    assert (answered.status_code, answered.json()) == (503, {"said": routes.NOT_ENROLLED})
    assert (server.store.device(), server.store.counter()) == (device, FULL)
    said = [record for record in caplog.records if "enrollment" in record.getMessage()]
    assert [record.getMessage() for record in said] == [
        "a check-in enrollment was refused: CounterExhausted"
    ]
    assert said[0].exc_info is None
    server.clock.at = local("16:00:00")
    assert server.client.post("/student/check-in/test", headers=named).status_code == 200
    assert len(server.transport.sent) == 1
    version = server.store.enrollment()
    stopped = server.client.post(
        "/student/check-in/stop",
        headers={**named, routes.ENROLLMENT_HEADER: str(version)},
    )
    assert (stopped.status_code, server.store.device()) == (200, None)


@pytest.mark.parametrize(
    ("test", "room", "replacing", "enrolled", "after"),
    [
        (False, 2, False, 200, [-1, 0, 1]),
        (False, 1, False, 503, [0, 0, 1]),
        (False, 2, True, 200, [-1, 0, 0]),
        (True, 1, False, 200, [-1, 0, 1]),
        (True, 2, False, 200, [-2, -1, 0]),
    ],
    ids=["reminder", "reminder, no room to enroll", "another device", "test", "test, room"],
)
def test_an_enrollment_made_while_a_message_is_on_its_way_and_then_a_gone_subscription(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    test: bool,
    room: int,
    replacing: bool,
    enrolled: int,
    after: list[int],
) -> None:
    """The counter has room for ``room`` more. A message is kept; while it is with the
    transport, with the decision lock free, a press enrolls the same device again, or
    another in its place; then the push service says the first subscription is gone.
    ``after`` is the counter, counted from its last growing value, once the message is
    kept, once the press is answered and at the end. The answer is kept and removes the
    device only while it is still the one the message was made for; an enrollment with no
    room is answered 503 and changes nothing; a test marks no day."""
    server.write("UPDATE check_in_restore SET counter=?", FULL - room)
    other = ENDPOINT + "Other"
    body: dict[str, object] = {
        "endpoint": other if replacing else ENDPOINT,
        "p256dh": P256DH,
        "auth": AUTH,
        **({"replace": True} if replacing else {}),
    }
    met: list[tuple[int, int, int]] = []

    def press() -> None:
        kept = server.store.counter()
        answered = server.client.post("/student/check-in/remind", json=body)
        met.append((kept, answered.status_code, server.store.counter()))

    server.transport.during = press
    server.transport.answers = [PushAnswer("refused", "410 Gone", gone=True)]

    if test:
        server.clock.at = local("16:00:00")
        named = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}
        assert server.client.post("/student/check-in/test", headers=named).status_code == 200
    else:
        server.tick(server.restarted(), "17:30:00")

    ((kept, answered, pressed),) = met
    assert answered == enrolled
    assert [kept - FULL, pressed - FULL, server.store.counter() - FULL] == after
    assert [held for held, _ in server.transport.seen] == [False]
    device = server.store.device()
    assert (device and device.endpoint) == (other if replacing else None)
    (sent,) = [send for send in server.store.sends() if send.kind != "reminder"] or server.kept()
    assert (sent.answer, sent.reason) == ("refused", "410 Gone")
    assert server.store.day(TODAY).reminded_at is None
    assert lines(caplog) == ([] if test else ["2026-12-14: refused (simulated, 410)"])


def test_an_answer_that_cannot_be_kept_after_an_enrollment_on_the_way_changes_nothing_more(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Room for two more. The reminder is kept, the same device enrolls again while the
    message is on its way, the subscription is said to be gone, and the answer cannot be
    kept: the kept reminder stays unanswered, the device stays, the counter stays at its
    last growing value, the line says the answer is not known and nothing is tried again."""

    def fails(*given: object, **named: object) -> None:
        raise sqlite3.OperationalError(ENDPOINT)

    body = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": AUTH}
    pressed: list[int] = []
    server.write("UPDATE check_in_restore SET counter=?", FULL - 2)
    monkeypatch.setattr(server.store, "keep_answer", fails)
    server.transport.during = lambda: pressed.append(
        server.client.post("/student/check-in/remind", json=body).status_code
    )
    server.transport.answers = [PushAnswer("refused", "410 Gone", gone=True)]
    reminders = server.restarted()

    for clock in ("17:30:00", "17:35:00", "18:00:00"):
        server.tick(reminders, clock)

    assert pressed == [200]
    (row,) = server.kept()
    assert (row.answer, row.handed_at) == ("unknown", None)
    assert server.store.device() is not None
    assert server.store.counter() == FULL
    assert lines(caplog) == ["2026-12-14: unknown (simulated)"]


# A household in another zone, and a pinned weekend.


@pytest.mark.parametrize(
    ("clock", "moved_to", "held"),
    [
        ("17:30:00", None, "5400"),
        ("18:29:59", None, "1801"),
        ("17:30:00", "17:30:04", "5396"),
        ("18:30:00", None, None),
    ],
    ids=["opening", "last second", "four seconds to keep", "close"],
)
def test_a_household_three_hours_west_keeps_and_judges_by_its_own_evening(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    clock: str,
    moved_to: str | None,
    held: str | None,
) -> None:
    """The same server read as a household on Pacific time: nothing before 17:30 there,
    which is past the close further east; one call from the opening to the last second,
    held to 19:00 there from the instant of the hand-over; a missed window at the close."""
    west = ZoneInfo("America/Los_Angeles")
    window = schedule.window_on(TODAY, west)

    def at(wall: str) -> datetime:
        return datetime.combine(TODAY, time.fromisoformat(wall), tzinfo=west)

    def tick(reminders: Reminders, wall: str) -> None:
        server.clock.at = at(wall)
        assert server.client.portal is not None
        server.client.portal.call(reminders.tick)

    state = dataclasses.replace(server.state, clock=clock_from(TODAY, "America/Los_Angeles"))
    reminders = routes.reminders_of(state)
    if moved_to is not None:
        server.moved(monkeypatch, "commit", lambda: setattr(server.clock, "at", at(moved_to)))

    tick(reminders, "17:29:59")
    assert (server.transport.sent, lines(caplog)) == ([], [])
    tick(reminders, clock)
    tick(reminders, "18:30:30")

    if held is None:
        assert (server.transport.sent, server.kept(), lines(caplog)) == ([], [], [MISSED])
        return
    assert server.transport.held_for() == [held]
    (row,) = server.kept()
    assert (row.opens_at, row.closes_at, row.expires_at) == (
        window.opens_at,
        window.closes_at,
        window.expires_at,
    )
    assert (row.day, row.handed_at) == (TODAY, at(moved_to or clock))
    assert lines(caplog) == [SENT]


def test_a_pinned_saturday_says_weekend_on_a_real_weekday_evening_and_reads_nothing(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[object] = []
    monkeypatch.setattr(server.store, "reminders_for", lambda *given, **named: read.append(given))
    saturday = TODAY + timedelta(days=5)
    state = dataclasses.replace(server.state, clock=clock_from(saturday, FIXTURE_TIMEZONE))
    reminders = routes.reminders_of(state)

    for clock in ("17:30:00", "17:30:30", "18:30:00"):
        server.tick(reminders, clock)

    assert (read, server.transport.sent) == ([], [])
    assert lines(caplog) == ["2026-12-19: weekend"]


# An enrollment version the store cannot read, and one at its limit.


@pytest.mark.parametrize(
    "stored", ["words", 1.5, -1, VMAX + 1, None], ids=["text", "fraction", "below", "above", "none"]
)
def test_an_enrollment_version_that_cannot_be_read_shows_none_stops_nothing_and_enrolls_none(
    server: Server, stored: object
) -> None:
    """While the stored enrollment version is not a whole number in its range, or its row
    is not there, her status shows no enrollment version, a Stop from the enrolled device
    is answered 409 and removes nothing, an enrollment is answered 503, and no version is
    put in its place."""
    (original,) = server.rows("SELECT slot, version FROM check_in_enrollment")
    named = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}
    body = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": AUTH}
    if stored is None:
        server.write("DELETE FROM check_in_enrollment")
    else:
        server.write("UPDATE check_in_enrollment SET version=?", stored)
    kept = server.rows("SELECT typeof(version), version FROM check_in_enrollment")
    try:
        status = server.client.get("/student/check-in/status", headers=named).json()
        stopped = server.client.post(
            "/student/check-in/stop",
            headers={**named, routes.ENROLLMENT_HEADER: str(original[1])},
        )
        enrolled = server.client.post("/student/check-in/remind", json=body)

        assert (status["this_device"], status["enrollment"]) == (True, None)
        assert (stopped.status_code, stopped.json()) == (409, {"said": routes.ON})
        assert (enrolled.status_code, enrolled.json()) == (503, {"said": routes.NOT_ENROLLED})
        assert server.store.device() is not None
        assert server.rows("SELECT typeof(version), version FROM check_in_enrollment") == kept
    finally:
        server.write("DELETE FROM check_in_enrollment")
        server.write("INSERT INTO check_in_enrollment (slot, version) VALUES (?, ?)", *original)


def test_at_the_last_enrollment_version_the_device_keeps_its_reminder_its_test_and_its_stop(
    server: Server, caplog: pytest.LogCaptureFixture
) -> None:
    (original,) = server.rows("SELECT slot, version FROM check_in_enrollment")
    named = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}
    body = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": AUTH}
    server.write("UPDATE check_in_enrollment SET version=?", VMAX)
    try:
        status = server.client.get("/student/check-in/status", headers=named).json()
        assert status["enrollment"] == VMAX
        for more in ({}, {"endpoint": ENDPOINT + "Other", "replace": True}):
            refused = server.client.post("/student/check-in/remind", json={**body, **more})
            assert refused.status_code == 503
        device = server.store.device()
        assert (device and device.endpoint) == ENDPOINT
        server.tick(server.restarted(), "17:30:00")
        server.clock.at = local("17:40:00")
        assert server.client.post("/student/check-in/test", headers=named).status_code == 200
        assert len(server.transport.sent) == 2
        assert lines(caplog) == [SENT]
        stopped = server.client.post(
            "/student/check-in/stop", headers={**named, routes.ENROLLMENT_HEADER: str(VMAX)}
        )
        assert (stopped.status_code, server.store.device()) == (200, None)
    finally:
        server.write("DELETE FROM check_in_enrollment")
        server.write("INSERT INTO check_in_enrollment (slot, version) VALUES (?, ?)", *original)


# Whose contact a message names.


@pytest.mark.parametrize("contact", ["mailto:family@blossom.invalid", "not a contact"])
def test_a_contact_the_settings_do_not_read_is_never_named_in_a_message(
    server: Server, caplog: pytest.LogCaptureFixture, contact: str
) -> None:
    """A household start in stand-in mode does not read the contact: a scheduled reminder
    and a test message are made with the stand-in contact whatever the setting holds, and
    nothing logged holds it."""
    caplog.set_level(logging.DEBUG)
    settings = dataclasses.replace(server.state.settings, check_in_contact=contact)
    setattr(
        server.client.app.state,  # type: ignore[attr-defined]
        STATE_ATTRIBUTE,
        dataclasses.replace(server.state, settings=settings),
    )
    assert server.client.portal is not None

    server.tick(server.restarted(), "17:30:00")
    sent = server.client.portal.call(
        functools.partial(
            routes.send_reminder, server.state, test=True, asking=device_id_of(ENDPOINT)
        )
    )

    assert sent.decision == rules.SEND
    claims = [
        verified_token(dict(request.headers)["Authorization"]) for request in server.transport.sent
    ]
    assert [claim and claim["sub"] for claim in claims] == [routes.STAND_IN_CONTACT] * 2
    assert lines(caplog) == [SENT]
    assert contact not in caplog.text


# Her enrollment ends, or the server shuts down, while a kept send waits to be handed over.

OTHER = ENDPOINT + "Other"
NEW_AUTH = base64.urlsafe_b64encode(bytes(range(32, 48))).rstrip(b"=").decode("ascii")
NO_DEVICE = "2026-12-14: not sent: no device"


class Watched:
    """A store's lock that says when something has to wait for it, and waits only so long."""

    def __init__(self, real: threading.Lock) -> None:
        self.waited = threading.Event()
        self._real = real

    def acquire(self, blocking: bool = True) -> bool:
        if self._real.acquire(blocking=False):
            return True
        if blocking:
            self.waited.set()
            assert self._real.acquire(timeout=WAITED)
        return blocking

    def release(self) -> None:
        self._real.release()

    def locked(self) -> bool:
        return self._real.locked()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *given: object) -> None:
        self.release()


def watched(monkeypatch: pytest.MonkeyPatch, store: CheckInStore) -> Watched:
    """Put a watched lock in the place of ``store``'s own."""
    lock = Watched(store._lock)
    monkeypatch.setattr(store, "_lock", lock)
    return lock


def changed(server: Server, what: str, version: int | None = None) -> None:
    """One change of who is enrolled, made over HTTP as her page or a parent's makes it and
    answered before this returns; an enrollment already read can be named."""
    post = server.client.post
    if what == "stop, then the same phone again":
        changed(server, "stop", version)
        changed(server, "the same phone again")
        return
    if what == "stop":
        version = server.store.enrollment() if version is None else version
        named = {
            routes.DEVICE_HEADER: device_id_of(ENDPOINT),
            routes.ENROLLMENT_HEADER: str(version),
        }
        assert post("/student/check-in/stop", headers=named).json() == {"said": routes.OFF}
    elif what == "turn off":
        parent = TestClient(
            server.client.app,
            base_url=SECURE,
            follow_redirects=False,
            headers={"Origin": SECURE, "Accept": "text/html"},
        )
        parent.portal = server.client.portal
        assert parent.post("/sign-in", data={"passphrase": THEIRS}).status_code == 303
        assert parent.post(parents.TURN_OFF).status_code < 400
    elif what == "another message is told the phone is gone":
        server.store.keep_answer(0, "refused", "410", unmark=None, gone=device_id_of(ENDPOINT))
    else:
        body: dict[str, object] = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": AUTH}
        if what == "another phone":
            body |= {"endpoint": OTHER, "replace": True}
        elif what == "the same phone, new keys":
            body |= {"auth": NEW_AUTH}
        else:
            assert what == "the same phone again"
        assert post("/student/check-in/remind", json=body).status_code == 200


def nothing_kept(server: Server, first: list[Send]) -> None:
    """Only what was refused earlier is kept, no day is marked, and the store's lock is
    free."""
    assert server.kept() == first
    assert server.store.day(TODAY).reminded_at is None
    assert not server.store._lock.locked()


ENDS = {
    "stop": None,
    "turn off": None,
    "another message is told the phone is gone": None,
    "another phone": OTHER,
    "the same phone again": ENDPOINT,
    "the same phone, new keys": ENDPOINT,
    "stop, then the same phone again": ENDPOINT,
}
"""Each change that ends the enrollment a kept send was made for, and who is enrolled then."""


@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("what", ENDS)
@pytest.mark.parametrize("mark_fails", [False, True], ids=["", "mark not written"])
def test_a_reminder_that_waits_to_be_called_is_dropped_when_its_enrollment_ends_first(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    retry: bool,
    mark_fails: bool,
) -> None:
    """The change is answered while the step that calls waits its turn. Nothing goes to the
    enrollment that ended, the same phone's earlier one included, and only this kept send is
    taken back. The next tick decides again: one reminder to the enrollment there is by
    then, with its own keys, or no device. A mark file that could not be written after the
    change changes none of it."""
    first = [server.refused_at("17:30:00")] if retry else []
    made: list[object] = []

    def noted(**named: object) -> PushRequest:
        made.append(named["auth_secret"])
        return push_request(**named)  # type: ignore[arg-type]

    monkeypatch.setattr("blossom.routes.check_in.push_request", noted)
    if mark_fails:

        def fails(*given: object) -> None:
            raise OSError

        monkeypatch.setattr("blossom.stores.check_in.write_mark_durably", fails)
    server.moved(monkeypatch, "queued", lambda: changed(server, what))
    reminders = server.restarted()

    server.tick(reminders, "17:36:00")

    assert (server.transport.sent, lines(caplog)) == ([], [])
    nothing_kept(server, first)
    for clock in ("17:36:30", "17:37:00"):
        server.tick(reminders, clock)
    after = ENDS[what]
    assert [sent.endpoint for sent in server.transport.sent] == ([] if after is None else [after])
    if after is None:
        assert lines(caplog) == [NO_DEVICE]
        nothing_kept(server, first)
        return
    assert lines(caplog) == [SENT]
    keys = NEW_AUTH if what == "the same phone, new keys" else AUTH
    assert made[-1] == base64.urlsafe_b64decode(keys + "==")
    assert [row.answer for row in server.kept()[len(first) :]] == ["accepted"]


@pytest.mark.parametrize("kind", ["first", "retry", "press", "test"])
@pytest.mark.parametrize("what", ["stop", "turn off", "another phone"])
def test_a_change_that_arrives_as_the_call_begins_is_answered_only_once_it_has_begun(
    server: Server, monkeypatch: pytest.MonkeyPatch, what: str, kind: str
) -> None:
    """The transport is entered and has not yet said it has begun. The change waits, with
    the old phone still enrolled in the file; once the call has begun it is made and
    answered, while the exchange is still open. One call, to the old enrollment."""
    if kind == "retry":
        server.refused_at("17:30:00")
    entered, exchange = Held(), Held()
    order: list[object] = []
    server.transport.entered = entered
    server.transport.during = exchange
    version = server.store.enrollment()
    lock = watched(monkeypatch, server.store)

    def change() -> None:
        changed(server, what, version)
        order.append("answered")

    task: asyncio.Task[None] | asyncio.Task[routes.Sent]
    if kind in ("first", "retry"):
        task = server.begun(server.restarted(), "17:36:00")
    else:
        task = pressed(server, "16:00:00", test=kind == "test")
    changing = threading.Thread(target=change)
    try:
        assert entered.reached.wait(WAITED)
        assert lock.locked()
        changing.start()
        assert lock.waited.wait(WAITED)
        order.append(server.rows("SELECT endpoint FROM check_in_device"))
        entered.go.set()
        assert exchange.reached.wait(WAITED)
        order.append("begun")
        changing.join(WAITED)
        assert not changing.is_alive()
        assert not lock.locked()
    finally:
        entered.go.set()
        exchange.go.set()
    assert not server.stopped(task)

    assert order[0] == [(ENDPOINT,)]
    assert sorted(map(str, order[1:])) == ["answered", "begun"]
    assert [sent.endpoint for sent in server.transport.sent] == [ENDPOINT]
    device = server.store.device()
    assert (device and device.endpoint) == (OTHER if what == "another phone" else None)


def pressed(server: Server, clock: str, *, test: bool) -> "asyncio.Task[routes.Sent]":
    """One press for a reminder or a test message, started as a task of its own."""
    server.clock.at = local(clock)

    async def start() -> "asyncio.Task[routes.Sent]":
        return asyncio.ensure_future(
            routes.send_reminder(server.state, test=test, asking=device_id_of(ENDPOINT))
        )

    assert server.client.portal is not None
    task: asyncio.Task[routes.Sent] = server.client.portal.call(start)
    return task


@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("what", ["stop", "turn off", "another phone"])
@pytest.mark.parametrize("answer", ["accepted", "unknown", "refused", "gone"])
def test_a_change_made_during_the_exchange_is_answered_at_once_and_repeats_nothing(
    server: Server, what: str, answer: str, retry: bool
) -> None:
    """The store's lock is free while the message is on its way. The one call's answer is
    kept as it came: only a refusal gives the day back, and a phone said to be gone is
    removed only while it is the one enrolled."""
    if retry:
        server.refused_at("17:30:00")
    answers: dict[str, PushAnswer | Exception] = {
        "accepted": ACCEPTED,
        "unknown": RuntimeError(),
        "refused": REFUSED,
        "gone": PushAnswer("refused", "410 Gone", gone=True),
    }
    server.transport.answers = [answers[answer]]
    server.transport.during = lambda: changed(server, what)
    reminders = server.restarted()

    server.tick(reminders, "17:36:00")

    assert [sent.endpoint for sent in server.transport.sent] == [ENDPOINT]
    kept = {"gone": "refused"}.get(answer, answer)
    assert server.kept()[-1].answer == kept
    assert (server.store.day(TODAY).reminded_at is None) == (kept == "refused")
    device = server.store.device()
    assert (device and device.endpoint) == (OTHER if what == "another phone" else None)
    server.tick(reminders, "17:36:30")
    assert len(server.transport.sent) == 1


@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("what", ["another phone's", "for an older enrollment", "not written"])
def test_a_stop_that_changes_nothing_does_not_hold_the_reminder_back(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    retry: bool,
) -> None:
    if retry:
        server.refused_at("17:30:00")

    def stop() -> None:
        version = server.store.enrollment()
        assert version is not None
        if what == "not written":
            with pytest.MonkeyPatch.context() as patch:
                remove = server.store._stop

                def fails(device_id: str | None) -> bool:
                    assert remove(device_id)
                    raise sqlite3.OperationalError

                patch.setattr(server.store, "_stop", fails)
                with pytest.raises(sqlite3.OperationalError):
                    server.store.stop_at(device_id_of(ENDPOINT), version)
            return
        phone, version = (OTHER, version) if what == "another phone's" else (ENDPOINT, version - 1)
        named = {
            routes.DEVICE_HEADER: device_id_of(phone),
            routes.ENROLLMENT_HEADER: str(version),
        }
        answered = server.client.post("/student/check-in/stop", headers=named)
        assert answered.status_code == (403 if what == "another phone's" else 409)

    server.moved(monkeypatch, "queued", stop)

    server.tick(server.restarted(), "17:36:00")

    assert [sent.endpoint for sent in server.transport.sent] == [ENDPOINT]
    assert lines(caplog) == [SENT]


@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("fault", ["version unreadable", "check fails", "check fails, no undo"])
def test_a_check_that_fails_calls_nothing_and_an_unreadable_version_holds_nothing_back(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    retry: bool,
) -> None:
    """A version that cannot be read, before and at the check alike, is the same
    enrollment, and the reminder goes. A store that fails at the check calls nothing, says
    its kind in the one line and lets its lock go; where taking the kept send back fails
    too it stays, unknown, and nothing is called later that day."""
    first = [server.refused_at("17:30:00")] if retry else []
    reminders = server.restarted()
    if fault == "version unreadable":
        (original,) = server.rows("SELECT version FROM check_in_enrollment")
        server.write("UPDATE check_in_enrollment SET version='made up'")
        try:
            server.tick(reminders, "17:36:00")
        finally:
            server.write("UPDATE check_in_enrollment SET version=?", *original)
        assert (len(server.transport.sent), lines(caplog)) == (1, [SENT])
        return

    def fails(*given: object) -> None:
        raise sqlite3.OperationalError(ENDPOINT)

    def broken() -> None:
        monkeypatch.setattr(server.store, "_device", fails)
        if fault == "check fails, no undo":
            monkeypatch.setattr(server.store, "withdraw_send", fails)

    server.moved(monkeypatch, "queued", broken)
    server.tick(reminders, "17:36:00")
    monkeypatch.undo()

    assert server.transport.sent == []
    assert lines(caplog) == ["2026-12-14: failed: OperationalError"]
    assert ENDPOINT not in caplog.text
    assert not server.store._lock.locked()
    if fault == "check fails":
        nothing_kept(server, first)
        return
    assert [row.answer for row in server.kept()[len(first) :]] == ["unknown"]
    for clock in ("17:36:30", "17:42:30"):
        server.tick(reminders, clock)
        server.tick(server.restarted(), clock)
    assert server.transport.sent == []


def test_a_drop_that_cannot_be_taken_back_is_not_called_for_a_new_phone_either(
    server: Server, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept send stays unknown, so the day counts as reminded for the phone that took
    the place of the first."""

    def fails(*given: object) -> bool:
        raise sqlite3.OperationalError

    monkeypatch.setattr(server.store, "withdraw_send", fails)
    server.moved(monkeypatch, "queued", lambda: changed(server, "another phone"))
    server.tick(server.restarted(), "17:36:00")
    server.tick(server.restarted(), "17:36:30")

    assert server.transport.sent == []
    assert [row.answer for row in server.kept()] == ["unknown"]
    assert lines(caplog) == ["2026-12-14: failed: OperationalError", ALREADY]


@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("late", ["the lock", "the next tick"])
def test_the_close_that_passes_during_the_check_or_after_a_drop_ends_the_evening(
    server: Server,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    late: str,
    retry: bool,
) -> None:
    """The clock is read once the check has the store's lock, not before it waited for it.
    And a send dropped in the last seconds is not made again after the close."""
    first = [server.refused_at("18:20:00")] if retry else []
    reminders = server.restarted()
    if late == "the next tick":
        server.moved(monkeypatch, "queued", lambda: changed(server, "the same phone again"))
        server.tick(reminders, "18:29:45")
        assert lines(caplog) == []
    else:
        lock = watched(monkeypatch, server.store)
        server.moved(monkeypatch, "queued", lock.acquire)
        # Only the check has to wait: everything before it has let the lock go.
        task = server.begun(reminders, "18:29:59")
        try:
            assert lock.waited.wait(WAITED)
            server.clock.at = local("18:30:00")
        finally:
            if lock.locked():
                lock.release()
        assert not server.stopped(task)
    server.tick(reminders, "18:30:15")

    assert server.transport.sent == []
    assert lines(caplog) == ([] if retry else [MISSED])
    nothing_kept(server, first)


@pytest.mark.parametrize("what", ["stop", "another phone", "the same phone again"])
@pytest.mark.parametrize("test", [False, True], ids=["reminder", "test"])
def test_a_press_that_waits_to_be_called_is_dropped_when_its_enrollment_ends_first(
    server: Server, monkeypatch: pytest.MonkeyPatch, what: str, test: bool
) -> None:
    """Her own test and a reminder sent by hand are held to the same check. The kept send is
    taken back; the answer says reminders are off, or that the message could not be made.
    A test's minute stands, so the same phone's next one waits it out."""
    server.moved(monkeypatch, "queued", lambda: changed(server, what))

    sent = answered(server, pressed(server, "16:00:00", test=test))

    assert server.transport.sent == []
    assert server.store.sends() == []
    nothing_kept(server, [])
    off = routes.OFF if test else routes.NOT_SENT[rules.NO_DEVICE]
    assert sent == (
        routes.Sent(rules.NO_DEVICE, None, off)
        if what == "stop"
        else routes.Sent(routes.NOT_MADE, None, routes.CANNOT_BE_MADE)
    )
    if what == "the same phone again":
        again = answered(server, pressed(server, "16:00:30", test=test))
        assert again.decision == (routes.TOO_SOON if test else rules.SEND)
        assert len(server.transport.sent) == (0 if test else 1)
        if test:
            later = answered(server, pressed(server, "16:01:00", test=True))
            assert later.decision == rules.SEND


def answered(server: Server, task: "asyncio.Task[routes.Sent]") -> routes.Sent:
    """What a press came to."""

    async def wait() -> routes.Sent:
        return await task

    assert server.client.portal is not None
    came: routes.Sent = server.client.portal.call(wait)
    return came


# The server shuts down, by its own lifespan, while a kept send waits to be handed over.


class Untouched:
    """What a closed store's connection is replaced with: whatever is asked of it is noted."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def __getattr__(self, name: str) -> object:
        self.asked.append(name)
        raise sqlite3.ProgrammingError


def an_app(
    folder: pathlib.Path,
    at: Counted,
    work: Callable[[ApplicationState], Coroutine[None, None, None]],
) -> FastAPI:
    """A household's application whose schedule is ``work``."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(routes, "keep_reminding", work)
        return create_app(household(folder, pinned=True), real_clock=at)


def served(app: FastAPI, folder: pathlib.Path, at: Counted) -> Server:
    """The running application ``app``, its messages handed to a transport of the test's."""
    client = TestClient(app)
    state = state_of(client)
    transport = Scripted(at, state.decision_lock)
    setattr(app.state, STATE_ATTRIBUTE, dataclasses.replace(state, push_transport=transport))
    return Server(client, at, transport, folder)


@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize(
    ("where", "calls"),
    [
        ("queued", 0),
        ("queued, every thread busy", 0),
        ("never started", 0),
        ("as the call begins", 1),
        ("calling", 1),
    ],
)
@pytest.mark.parametrize("restored", [False, True], ids=["restart", "restore"])
def test_a_shutdown_lets_no_send_begin_and_the_next_process_sends_nothing_that_day(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
    calls: int,
    restored: bool,
    retry: bool,
) -> None:
    """The real shutdown of a server with an attempt on its way. It lets no send begin
    before it cancels the schedule and before it lets the household go, on its own thread,
    so also while every worker is busy. A call that is beginning is waited for until it has
    begun; one on its way is not. The kept send stays unknown, since a closed store is asked
    nothing. A second server then has the same household, after a restart or a restore,
    while the old step is still there: it sends nothing that day, and neither does the old
    step when it runs."""
    at = Counted(TODAY, local("09:00:00"))
    held, pool, finished = Held(), Held(), threading.Event()
    ticked = asyncio.Event()
    order: list[tuple[str, bool]] = []
    old: list[Server] = []
    exits: list[bool] = []
    scheduled: list[asyncio.Task[None]] = []
    release = HouseholdClaim.release
    close_admission = CheckInStore.close_admission

    def closed(store: CheckInStore) -> None:
        close_admission(store)
        if store is old[0].store:
            order.append(("closed, a cancel already asked for", scheduled[0].cancelling() > 0))

    def released(claim: HouseholdClaim) -> None:
        order.append(("released", admits(old[0])))
        release(claim)

    def admits(server: Server) -> bool:
        return getattr(server.store, "_admits", True)

    handed = routes.handed

    def handed_then(*given: object) -> routes.Handed:
        if where.startswith("queued"):
            held()
        try:
            return handed(*given)  # type: ignore[arg-type]
        finally:
            finished.set()

    async def schedule_once(state: ApplicationState) -> None:
        task = asyncio.current_task()
        assert task is not None
        scheduled.append(task)
        server = served(app, tmp_path, at)
        old.append(server)
        server.state.project_state.upsert_assignments([SPELLING])
        server.store.enroll(ENDPOINT, P256DH, AUTH, at.at, replace=False)
        if retry:
            server.refused_at("17:30:00")
        if where == "as the call begins":
            server.transport.entered = held
        elif where == "calling":
            server.transport.during = held
        at.at = local("17:36:00")
        try:
            await server.restarted().tick()
        except BaseException as error:
            if type(error).__name__.startswith("Cancel"):
                order.append(("canceled", admits(server)))
            raise

    async def second_schedule(state: ApplicationState) -> None:
        server = served(second, tmp_path, at)
        old.append(server)
        reminders = server.restarted()
        for clock in ("17:45:00", "17:45:30"):
            at.at = local(clock)
            await reminders.tick()
        ticked.set()

    def once_it_waits(lock: Watched) -> None:
        # The shutdown has the server's own thread, so the call is let go on from this one.
        exits.append(lock.waited.wait(WAITED))
        exits.append(admits(old[0]))
        held.go.set()

    async def whole() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=3))
        async with asyncio.timeout(3 * WAITED):
            running = app.router.lifespan_context(app)
            await running.__aenter__()
            assert await asyncio.to_thread(held.reached.wait, WAITED)
            helper = None
            if where == "queued, every thread busy":
                for _ in range(4):
                    loop.run_in_executor(None, pool)
            elif where == "as the call begins":
                lock = watched(monkeypatch, old[0].store)
                # The call has the lock already: a watched one stands in front of the same.
                helper = threading.Thread(target=once_it_waits, args=(lock,))
                helper.start()
            async with asyncio.timeout(WAITED):
                await running.__aexit__(None, None, None)
            assert held.go.is_set() == (where == "as the call begins")
            assert pool.reached.is_set() == (where == "queued, every thread busy")
            pool.go.set()
            if helper is not None:
                helper.join(WAITED)
                assert exits == [True, True]
            untouched = Untouched()
            monkeypatch.setattr(old[0].store, "_connection", untouched)
            if restored:
                (tmp_path / MARK_NAME).write_bytes(b"restored\n")
            async with second.router.lifespan_context(second):
                async with asyncio.timeout(WAITED):
                    await ticked.wait()
                held.go.set()
                if where != "never started":
                    assert await asyncio.to_thread(finished.wait, WAITED)
                assert old[1].transport.sent == []
                rows = old[1].kept()
                assert [row.answer for row in rows] == ["refused"] * retry + ["unknown"]
                assert rows[-1].handed_at is None
                assert (old[1].store.device() is None) == restored
                assert old[1].store.day(TODAY).reminded_at is not None
            assert untouched.asked == []
            assert len(old[0].transport.sent) == calls

    app = an_app(tmp_path, at, schedule_once)
    second = an_app(tmp_path, at, second_schedule)
    monkeypatch.setattr(routes, "handed", handed_then)
    monkeypatch.setattr(HouseholdClaim, "release", released)
    monkeypatch.setattr(CheckInStore, "close_admission", closed)
    if where == "never started":
        to_thread = asyncio.to_thread

        async def never(work: Callable[..., object], *given: object) -> object:
            if work is not routes.handed:
                return await to_thread(work, *given)
            held.reached.set()
            return await asyncio.Event().wait()

        monkeypatch.setattr(asyncio, "to_thread", never)
    try:
        asyncio.run(whole())
    finally:
        held.go.set()
        pool.go.set()

    assert order[:3] == [
        ("closed, a cancel already asked for", False),
        ("canceled", False),
        ("released", False),
    ]


@pytest.mark.parametrize("test", [False, True], ids=["reminder", "test"])
def test_a_press_still_waiting_when_the_server_shuts_down_is_not_called_and_asks_nothing_more(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, test: bool
) -> None:
    """The press's own task goes on after the stores are closed: nothing is called, the
    closed store is asked nothing, the kept send stays unknown, and the answer says only
    that the message could not be made."""
    at = Counted(TODAY, local("16:00:00"))
    held = Held()
    handed = routes.handed

    def handed_then(*given: object) -> routes.Handed:
        held()
        return handed(*given)  # type: ignore[arg-type]

    monkeypatch.setattr(routes, "handed", handed_then)

    async def whole() -> None:
        app = an_app(tmp_path, at, lambda state: asyncio.sleep(0))
        async with app.router.lifespan_context(app):
            server = served(app, tmp_path, at)
            server.state.project_state.upsert_assignments([SPELLING])
            server.store.enroll(ENDPOINT, P256DH, AUTH, at.at, replace=False)
            press = asyncio.ensure_future(
                routes.send_reminder(server.state, test=test, asking=device_id_of(ENDPOINT))
            )
            assert await asyncio.to_thread(held.reached.wait, WAITED)
        untouched = Untouched()
        monkeypatch.setattr(server.store, "_connection", untouched)
        held.go.set()
        sent = await press
        assert sent == routes.Sent(routes.NOT_MADE, None, routes.CANNOT_BE_MADE)
        assert (untouched.asked, server.transport.sent) == ([], [])
        assert server.rows("SELECT kind, answer, handed_at FROM check_in_sends") == [
            ("test" if test else "reminder", "unknown", None)
        ]

    try:
        asyncio.run(whole())
    finally:
        held.go.set()
