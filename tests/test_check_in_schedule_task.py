# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the evening reminder's schedule as a running task: what each tick does, the one
line it writes for each outcome, what a restart keeps, the starts that are held, the
evenings after a database is put back from a backup, and how a start wires the task, the
restore check and the sender tokens.

No test sleeps. The clock is set by hand, the task's sleep is handed in, and a restart is a
second task, or a second application, over the same database. Every reminder goes to a
stand-in or to a scripted transport made here; nothing is sent anywhere.
"""

import asyncio
import base64
import dataclasses
import logging
import pathlib
import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from blossom import check_in as rules
from blossom import check_in_schedule as schedule
from blossom import dependencies
from blossom.app import create_app
from blossom.check_in_schedule import (
    Attempt,
    Before,
    DaysOff,
    Evaluated,
    HandOver,
    Reminders,
    Scheduled,
    Step,
    Unhanded,
)
from blossom.dependencies import STATE_ATTRIBUTE, ApplicationState
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.check_in import FULL, CheckInStore, CounterExhausted
from blossom.stores.paths import MARK_NAME
from blossom.stores.project_state import Assignment
from blossom.web_push import (
    APPLE,
    SIMULATED,
    PushAnswer,
    PushRequest,
    PushTransport,
    StandInTransport,
)
from tests.support import (
    FIXTURE_TIMEZONE,
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    state_of,
    store_of,
)

SECURE = "https://testserver"
ZONE = ZoneInfo(FIXTURE_TIMEZONE)
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
SATURDAY = date(2026, 12, 19)
ENDPOINT = "https://web.push.apple.com/MadeUpScheduleSentinel7"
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
MATH = Assignment(
    assignment_id="assignment-made-up-decimals",
    course="Math",
    title="Decimals sheet sentinel",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)
LINE = re.compile(
    r"check-in reminder [0-9]{4}-[0-9]{2}-[0-9]{2}: (?:"
    r"sent \((?:apple|simulated)\)|refused \((?:apple|simulated), (?:[0-9]{3}|no status)\)|"
    r"unknown \((?:apple|simulated)\)|not sent: no device|not sent: checked in|"
    r"not sent: up to date|not sent: already reminded|not sent: could not be made|"
    r"weekend|day off|window missed|failed: [A-Za-z]+)"
)
"""Every line the schedule may write, whole: a day and one outcome of the closed list."""
NONE_ON_RECORD = schedule.recovery_line(schedule.NONE_ON_RECORD)
"""What a start with the check-in on says of its recovery when it suspended nothing and
keeps no earlier suspension."""
SUSPENDED_LINE = re.compile(r"check-in recovery 2026-12-14: suspended ([0-9a-f]{32})")
"""What a start that suspended reminders on the school day says, with its event."""
REFUSED = PushAnswer("refused", "403 BadJwtToken", gone=False)
ACCEPTED = PushAnswer("accepted", None, gone=False)
KEEP_REMINDING = routes.keep_reminding
"""The task a household start runs, as the application has it."""


def local(clock: str, day: date = TODAY) -> datetime:
    """A wall-clock time of ``day`` in the fixtures' zone."""
    return datetime.combine(day, time.fromisoformat(clock), tzinfo=ZONE)


def refused_at(clock: str) -> HandOver:
    """A scheduled reminder of the school day's evening, handed over at ``clock`` and
    refused."""
    return HandOver(local(clock), "refused", schedule.window_on(TODAY, ZONE), local(clock))


def lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The outcome lines logged so far, each checked against the closed list and its level."""
    found = [record for record in caplog.records if "check-in reminder " in record.getMessage()]
    for record in found:
        assert record.levelno == logging.WARNING
        assert LINE.fullmatch(record.getMessage()), record.getMessage()
    return [record.getMessage().removeprefix("check-in reminder ") for record in found]


def recovery(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The recovery lines logged so far, whole, each checked for its level."""
    found = [record for record in caplog.records if "check-in recovery" in record.getMessage()]
    assert all(record.levelno == logging.WARNING for record in found)
    return [record.getMessage() for record in found]


class Scripted:
    """A transport that sends nothing and names itself as Apple's, so the lines a real
    answer brings can be read. Each answer is given once, in order; an error is raised."""

    via: str = APPLE

    def __init__(self, *answers: PushAnswer | Exception) -> None:
        self.sent: list[PushRequest] = []
        self._answers = list(answers)

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        begun()
        self.sent.append(request)
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Faked:
    """A schedule over made-up parts: a clock set by hand, hand-overs listed by hand, and an
    evaluation that counts its calls, keeps the attempts it was handed and answers from a
    script."""

    def __init__(
        self,
        clock: str,
        *,
        day: date = TODAY,
        launch: str | None = schedule.HOUSEHOLD,
        feature_on: bool = True,
        days_off: DaysOff | None = None,
        answers: Sequence[Evaluated | Unhanded | Exception] = (),
    ) -> None:
        self.at = local(clock, day)
        self.kept: list[HandOver] = []
        self.reads = 0
        self.evaluations = 0
        self.attempts: list[Scheduled] = []
        self.slept: list[float] = []
        self._answers = list(answers)
        self.reminders = Reminders(
            feature_on=feature_on,
            launch=launch,
            days_off=DaysOff() if days_off is None else days_off,
            read=self._read,
            rows=self._rows,
            evaluate=self._evaluate,
            sleep=self._sleep,
        )

    unreadable: Exception | None = None
    stopped_clock: Exception | None = None
    read_takes = timedelta(0)
    """How far the clock moves while the hand-overs are read."""
    pinned: date | None = None
    """The household day when it is pinned, whatever the real clock reads."""

    def _read(self) -> schedule.Reading:
        if self.stopped_clock is not None:
            raise self.stopped_clock
        return schedule.reading_at(self.at, ZONE, day=self.pinned)

    async def _rows(self, reading: schedule.Reading) -> Sequence[HandOver]:
        """The hand-overs listed for the reading's day, as the store gives them."""
        self.reads += 1
        self.at += self.read_takes
        if self.unreadable is not None:
            raise self.unreadable
        return [one for one in self.kept if one.at.astimezone(ZONE).date() == reading.day]

    def evening(self, first: str, last: str) -> int:
        """Tick every ``TICK_SECONDS`` from ``first`` through ``last``; how many ticks."""

        async def ticked() -> int:
            ticks = 0
            self.at = local(first)
            while self.at <= local(last):
                await self.reminders.tick()
                ticks += 1
                self.at += timedelta(seconds=schedule.TICK_SECONDS)
            return ticks

        return asyncio.run(ticked())

    async def _evaluate(self, scheduled: Scheduled) -> Evaluated | Unhanded:
        self.evaluations += 1
        self.attempts.append(scheduled)
        answer = self._answers.pop(0) if self._answers else Evaluated(rules.NO_DEVICE, None)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.at += timedelta(seconds=seconds)
        if len(self.slept) >= self.stop_after:
            raise Stopped

    stop_after = 3

    def tick(self, clock: str | None = None, day: date = TODAY) -> None:
        """One tick, at ``clock`` when given."""
        if clock is not None:
            self.at = local(clock, day)
        asyncio.run(self.reminders.tick())


class Stopped(BaseException):
    """What the handed-in sleep raises to end a run of the task, as a stop would."""


# The words of each outcome.


@pytest.mark.parametrize(
    ("evaluated", "words"),
    [
        (Evaluated(rules.SEND, "accepted", APPLE), "sent (apple)"),
        (Evaluated(rules.SEND, "accepted", SIMULATED), "sent (simulated)"),
        (Evaluated(rules.SEND, "refused", APPLE, "403 BadJwtToken"), "refused (apple, 403)"),
        (Evaluated(rules.SEND, "refused", APPLE, "410"), "refused (apple, 410)"),
        (Evaluated(rules.SEND, "refused", SIMULATED, "404 Gone"), "refused (simulated, 404)"),
        (Evaluated(rules.SEND, "refused", APPLE, None), "refused (apple, no status)"),
        (
            Evaluated(rules.SEND, "refused", APPLE, "not a push address"),
            "refused (apple, no status)",
        ),
        (Evaluated(rules.SEND, "refused", APPLE, "4033 Odd"), "refused (apple, no status)"),
        (Evaluated(rules.SEND, "unknown", APPLE), "unknown (apple)"),
        (Evaluated(rules.SEND, "unknown", SIMULATED), "unknown (simulated)"),
        (Evaluated(rules.SEND, "unknown", "anything else"), "unknown (simulated)"),
        (Evaluated(rules.NO_DEVICE, None), "not sent: no device"),
        (Evaluated(rules.CHECKED_IN, None), "not sent: checked in"),
        (Evaluated(rules.UP_TO_DATE, None), "not sent: up to date"),
        (Evaluated(rules.ALREADY_REMINDED, None), "not sent: already reminded"),
        (Evaluated(routes.NOT_MADE, None), "not sent: could not be made"),
        (Evaluated(rules.WEEKEND, None), "weekend"),
    ],
)
def test_each_evaluation_has_one_outcome_of_the_closed_list(
    evaluated: Evaluated, words: str
) -> None:
    assert schedule.outcome_of(evaluated) == words
    assert LINE.fullmatch(schedule.outcome_line(TODAY, words))


def test_a_decision_or_an_answer_outside_the_list_is_an_error_and_not_a_line() -> None:
    for odd in (Evaluated("too_soon", None), Evaluated(rules.SEND, "arrived", APPLE)):
        with pytest.raises(ValueError, match="outside"):
            schedule.outcome_of(odd)


def test_an_outcome_line_is_the_day_and_the_outcome_and_nothing_else() -> None:
    assert schedule.outcome_line(TODAY, "weekend") == "check-in reminder 2026-12-14: weekend"


# The task over made-up parts.


def test_a_school_day_is_evaluated_once_from_the_opening_and_says_one_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The kept reminders are read before the evening is asked about, so a tick before the
    opening reads and waits; the first tick inside it is handed the day's first attempt
    with the evening of that day and the flags as they were before it."""
    faked = Faked("17:29:59", answers=[Evaluated(rules.SEND, "accepted", SIMULATED)])
    faked.tick()
    assert (faked.evaluations, faked.reads, lines(caplog)) == (0, 1, [])
    faked.tick("17:30:00")
    assert faked.attempts == [
        Scheduled(TODAY, schedule.window_on(TODAY, ZONE), Attempt.FIRST, Before(False, False))
    ]
    faked.kept = [HandOver(local("17:30:00"), "accepted")]
    for later in ("17:30:30", "18:00:00", "18:29:59", "18:30:00", "23:59:59"):
        faked.tick(later)
    assert faked.evaluations == 1
    # The tick after the evaluation finds the day finished, and none after it reads.
    assert faked.reads == 3
    assert lines(caplog) == ["2026-12-14: sent (simulated)"]


@pytest.mark.parametrize(
    ("day", "days_off", "words"),
    [
        (SATURDAY, DaysOff(), "weekend"),
        (TODAY, DaysOff(((TODAY, TODAY),)), "day off"),
    ],
)
def test_a_weekend_and_a_day_off_say_so_once_a_day_and_evaluate_nothing(
    caplog: pytest.LogCaptureFixture, day: date, days_off: DaysOff, words: str
) -> None:
    faked = Faked("09:00:00", day=day, days_off=days_off)
    for clock in ("09:00:00", "17:30:00", "18:00:00", "18:30:00"):
        faked.tick(clock, day)
    assert (faked.evaluations, faked.reads) == (0, 0)
    assert lines(caplog) == [f"{day.isoformat()}: {words}"]


def test_a_pinned_saturday_is_a_weekend_on_a_real_wednesday_evening(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The weekend is asked of the pinned day and said under it, and nothing is read."""
    wednesday = TODAY + timedelta(days=2)
    faked = Faked("17:30:00", day=wednesday)
    faked.pinned = SATURDAY
    faked.tick()
    faked.tick("17:30:30", wednesday)
    assert (faked.evaluations, faked.reads) == (0, 0)
    assert lines(caplog) == ["2026-12-19: weekend"]


def test_each_new_day_starts_afresh(caplog: pytest.LogCaptureFixture) -> None:
    sunday = SATURDAY + timedelta(days=1)
    faked = Faked("12:00:00", day=SATURDAY)
    faked.tick()
    faked.tick("12:00:00", sunday)
    faked.tick("12:00:30", sunday)
    faked.tick("17:30:00", TODAY + timedelta(days=7))
    faked.tick("17:30:00", TODAY + timedelta(days=8))
    assert faked.evaluations == 2
    assert lines(caplog) == [
        "2026-12-19: weekend",
        "2026-12-20: weekend",
        "2026-12-21: not sent: no device",
        "2026-12-22: not sent: no device",
    ]


@pytest.mark.parametrize("clock", ["18:30:00", "18:31:00", "22:00:00"])
def test_a_start_at_the_close_or_after_says_window_missed_once_and_evaluates_nothing(
    caplog: pytest.LogCaptureFixture, clock: str
) -> None:
    faked = Faked(clock)
    faked.tick()
    faked.tick()
    assert (faked.evaluations, faked.reads) == (0, 1)
    assert lines(caplog) == ["2026-12-14: window missed"]


def test_a_start_after_the_close_on_a_day_with_a_hand_over_says_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("18:40:00")
    faked.kept = [HandOver(local("17:30"), "accepted")]
    faked.tick()
    faked.tick()
    assert (faked.evaluations, faked.reads, lines(caplog)) == (0, 1, [])


@pytest.mark.parametrize("clock", ["17:30:00", "18:27:00", "18:29:59"])
def test_a_household_start_inside_the_window_evaluates_at_its_first_tick(
    caplog: pytest.LogCaptureFixture, clock: str
) -> None:
    faked = Faked(clock)
    faked.tick()
    assert faked.evaluations == 1
    assert lines(caplog) == ["2026-12-14: not sent: no device"]


@pytest.mark.parametrize("launch", [schedule.PRIVATE_CHECK, None, "Household", ""])
def test_a_start_that_is_not_the_households_own_does_nothing_however_long_it_runs(
    caplog: pytest.LogCaptureFixture, launch: str | None
) -> None:
    faked = Faked("17:25:00", launch=launch)
    for _ in range(41):
        faked.tick()
        faked.at += timedelta(seconds=30)
    assert faked.at == local("17:45:30")
    faked.tick("18:31:00")
    assert (faked.evaluations, faked.reads, lines(caplog), caplog.records) == (0, 0, [], [])


def test_with_the_check_in_off_a_tick_does_nothing(caplog: pytest.LogCaptureFixture) -> None:
    faked = Faked("17:30:00", feature_on=False)
    faked.tick()
    assert (faked.evaluations, faked.reads, caplog.records) == (0, 0, [])


def test_an_evaluation_that_fails_says_its_kind_alone_and_the_day_is_done(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("17:30:00", answers=[RuntimeError(f"could not reach {ENDPOINT}")])
    faked.tick()
    faked.tick("17:31:00")
    assert faked.evaluations == 1
    assert lines(caplog) == ["2026-12-14: failed: RuntimeError"]
    assert ENDPOINT not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


def test_hand_overs_that_cannot_be_read_say_so_and_the_next_tick_reads_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("17:30:00")
    faked.unreadable = sqlite3.OperationalError(ENDPOINT)
    faked.tick()
    assert (faked.evaluations, lines(caplog)) == (0, ["2026-12-14: failed: OperationalError"])
    assert ENDPOINT not in caplog.text
    # Nothing was settled by the failure: with the read back, the day is evaluated.
    faked.unreadable = None
    faked.tick("17:30:30")
    assert faked.evaluations == 1


def test_the_task_ticks_at_once_then_every_thirty_seconds_and_outlives_a_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("17:29:30", answers=[KeyError("gone")])
    with pytest.raises(Stopped):
        asyncio.run(faked.reminders.run())
    assert faked.slept == [schedule.TICK_SECONDS] * 3
    # Ticks at 17:29:30, 17:30:00 and 17:30:30: the second evaluated and failed, and the
    # third still ran. Each read the kept reminders, the first of them before the opening.
    assert (faked.evaluations, faked.reads) == (1, 3)
    assert lines(caplog) == ["2026-12-14: failed: KeyError"]


def test_a_refusal_is_tried_once_more_after_300_seconds_and_never_a_third_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refused = Evaluated(rules.SEND, "refused", APPLE, "403 BadJwtToken")
    faked = Faked("17:30:00", answers=[refused, refused])
    faked.tick()
    faked.kept = [refused_at("17:30:00")]
    faked.tick("17:34:59.999000")
    assert (faked.evaluations, faked.reads) == (1, 2)
    faked.tick("17:35:00")
    # The one try after the refusal is handed on as a retry, in the evening the refused
    # reminder was kept with, with the flags as they were before this tick set them.
    assert faked.attempts[1] == Scheduled(
        TODAY,
        schedule.window_on(TODAY, ZONE),
        Attempt.RETRY,
        Before(settled=True, retried=False),
        local("17:30:00"),
    )
    faked.kept = [refused_at("17:35:00"), *faked.kept]
    for later in ("17:40:00", "17:45:00", "18:29:00"):
        faked.tick(later)
    assert faked.evaluations == 2
    assert lines(caplog) == ["2026-12-14: refused (apple, 403)"] * 2


@pytest.mark.parametrize(
    ("clock", "evaluated"),
    [("12:34:59.999000", 0), ("12:35:00", 1), ("13:29:59.999999", 1), ("13:30:00", 0)],
)
def test_a_retry_due_in_an_evening_kept_under_a_zone_to_the_east_is_made_before_the_local_one(
    caplog: pytest.LogCaptureFixture, clock: str, evaluated: int
) -> None:
    """A reminder refused at the opening of an evening kept under a zone five hours east.
    Read before the local evening is asked about, it gives the evening in force: the one
    retry is due from 300 seconds after the refusal up to the kept close, hours before
    the local opening, and is handed on with the kept evening. At the kept close nothing
    is due and nothing is said."""
    kept = schedule.window_on(TODAY, ZoneInfo("Europe/London"))
    assert kept.opens_at == local("12:30:00")
    faked = Faked(clock, answers=[Evaluated(rules.SEND, "accepted", SIMULATED)])
    faked.kept = [HandOver(kept.opens_at, "refused", kept, kept.opens_at)]
    faked.tick()
    assert faked.evaluations == evaluated
    assert [(attempt.window, attempt.attempt) for attempt in faked.attempts] == [
        (kept, Attempt.RETRY)
    ] * evaluated
    assert lines(caplog) == ["2026-12-14: sent (simulated)"] * evaluated


@pytest.mark.parametrize(
    ("ended", "words", "again"),
    [
        (Unhanded(Step.WINDOW_MISSED), ["2026-12-14: window missed"], 0),
        (Unhanded(Step.DONE), [], 0),
        (Unhanded(Step.HANDED_OVER), ["2026-12-14: not sent: already reminded"], 0),
        (Unhanded(Step.WAIT), [], 1),
        (Unhanded(Step.RETRY), [], 1),
        (Unhanded(Step.WAIT, "OperationalError"), ["2026-12-14: failed: OperationalError"], 1),
    ],
    ids=["missed", "done", "handed over", "wait", "other kind", "unread under the lock"],
)
def test_an_attempt_that_ends_under_the_lock_settles_the_day_or_leaves_it_to_a_later_tick(
    caplog: pytest.LogCaptureFixture, ended: Unhanded, words: list[str], again: int
) -> None:
    """An attempt that kept nothing ends the day for the process, with its one line when it
    has one, or puts the flags back so the next tick starts the same attempt again."""
    faked = Faked("17:30:00", answers=[ended, Unhanded(Step.DONE)])
    faked.tick()
    assert lines(caplog) == words
    for later in ("17:30:30", "17:31:00"):
        faked.tick(later)
    assert faked.evaluations == 1 + again
    assert [attempt.before for attempt in faked.attempts] == [Before(False, False)] * (1 + again)
    assert lines(caplog) == words


@pytest.mark.parametrize("unread", [None, "OperationalError"], ids=["wait", "unread"])
def test_a_retry_put_back_under_the_lock_is_made_once_at_a_later_tick_and_never_a_third(
    caplog: pytest.LogCaptureFixture, unread: str | None
) -> None:
    """Refused at 17:30:00 in the same process. The retry of 17:35:00 ends under the lock
    with nothing kept: the flags are as before, a failed read is said once, and the next
    tick makes the one retry. Nothing is evaluated a third time."""
    refused = Evaluated(rules.SEND, "refused", APPLE, "403 BadJwtToken")
    faked = Faked("17:30:00", answers=[refused, Unhanded(Step.WAIT, unread), refused])
    faked.tick()
    faked.kept = [refused_at("17:30:00")]
    faked.tick("17:34:59.999000")
    faked.tick("17:35:00")
    faked.tick("17:35:30")
    assert faked.evaluations == 3
    assert [attempt.attempt for attempt in faked.attempts[1:]] == [Attempt.RETRY] * 2
    assert [attempt.before for attempt in faked.attempts[1:]] == [Before(True, False)] * 2
    faked.kept = [refused_at("17:35:30"), *faked.kept]
    for later in ("17:40:30", "18:00:00", "18:29:59", "18:30:00"):
        faked.tick(later)
    assert faked.evaluations == 3
    said = [] if unread is None else ["2026-12-14: failed: OperationalError"]
    assert lines(caplog) == [
        "2026-12-14: refused (apple, 403)",
        *said,
        "2026-12-14: refused (apple, 403)",
    ]


def test_a_retry_that_hands_nothing_over_is_not_asked_for_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("17:36:00", answers=[Evaluated(rules.CHECKED_IN, None)])
    faked.kept = [refused_at("17:30:00")]
    for clock in ("17:36:00", "17:36:30", "17:37:00"):
        faked.tick(clock)
    assert faked.evaluations == 1
    assert lines(caplog) == ["2026-12-14: not sent: checked in"]


def test_a_retry_whose_evaluation_fails_is_not_asked_for_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("17:36:00", answers=[RuntimeError(ENDPOINT)])
    faked.kept = [refused_at("17:30:00")]
    for clock in ("17:36:00", "17:36:30", "17:41:00", "18:00:00", "18:29:59", "18:30:00"):
        faked.tick(clock)
    assert faked.evaluations == 1
    assert lines(caplog) == ["2026-12-14: failed: RuntimeError"]


@pytest.mark.parametrize(("first", "ticks"), [("17:00:00", 840), ("18:30:00", 660)])
def test_hand_overs_unreadable_all_evening_say_so_once_and_are_read_at_every_tick(
    caplog: pytest.LogCaptureFixture, first: str, ticks: int
) -> None:
    """An evening to midnight on a store that never answers: one line, a read at each tick,
    nothing evaluated, and no missed window said for a day whose reminders were not read.
    When the store answers, that tick reads and decides."""
    faked = Faked(first)
    faked.unreadable = sqlite3.OperationalError(ENDPOINT)
    assert faked.evening(first, "23:59:30") == ticks
    assert (faked.evaluations, faked.reads) == (0, ticks)
    assert lines(caplog) == ["2026-12-14: failed: OperationalError"]
    assert ENDPOINT not in caplog.text
    faked.unreadable = None
    faked.tick("23:59:59")
    faked.tick("23:59:59.500000")
    assert (faked.evaluations, faked.reads) == (0, ticks + 1)
    assert lines(caplog) == ["2026-12-14: failed: OperationalError", "2026-12-14: window missed"]


def test_a_later_failed_read_the_same_day_is_not_said_again_and_a_new_day_says_its_own(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refused = Evaluated(rules.SEND, "refused", APPLE, "403 BadJwtToken")
    faked = Faked("17:30:00", answers=[refused, Evaluated(rules.SEND, "accepted", APPLE)])
    faked.unreadable = sqlite3.OperationalError(ENDPOINT)
    faked.tick()
    faked.tick("17:30:30")
    assert (faked.evaluations, faked.reads) == (0, 2)
    # Read at last, the day is evaluated; a read that fails while the retry waits says
    # nothing more, and the retry is made when the store answers again.
    faked.unreadable = None
    faked.tick("17:31:00")
    faked.kept = [refused_at("17:31:00")]
    faked.unreadable = KeyError("gone")
    faked.tick("17:36:00")
    assert faked.evaluations == 1
    faked.unreadable = None
    faked.tick("17:36:30")
    assert faked.evaluations == 2
    tomorrow = TODAY + timedelta(days=1)
    faked.unreadable = KeyError("gone")
    faked.tick("17:30:00", tomorrow)
    faked.tick("17:30:30", tomorrow)
    assert lines(caplog) == [
        "2026-12-14: failed: OperationalError",
        "2026-12-14: refused (apple, 403)",
        "2026-12-14: sent (apple)",
        "2026-12-15: failed: KeyError",
    ]


@pytest.mark.parametrize(
    ("kept", "words"),
    [
        ([], ["2026-12-14: window missed"]),
        ([refused_at("18:20:00")], []),
    ],
    ids=["nothing handed over", "a retry due"],
)
def test_a_tick_that_reaches_the_close_while_it_reads_hands_nothing_over(
    caplog: pytest.LogCaptureFixture, kept: list[HandOver], words: list[str]
) -> None:
    """The window is asked again on the time read after the hand-overs are, so a tick that
    began before the close and read across it evaluates nothing."""
    faked = Faked("18:29:59.900000")
    faked.kept = kept
    faked.read_takes = timedelta(milliseconds=100)
    faked.tick()
    assert faked.at == local("18:30:00")
    assert (faked.evaluations, faked.reads, lines(caplog)) == (0, 1, words)
    faked.tick("18:30:30")
    assert (faked.evaluations, lines(caplog)) == (0, words)


def test_a_tick_that_ends_its_read_an_instant_before_the_close_still_evaluates(
    caplog: pytest.LogCaptureFixture,
) -> None:
    faked = Faked("18:29:59.800000")
    faked.read_takes = timedelta(microseconds=199999)
    faked.tick()
    assert faked.at == local("18:29:59.999999")
    assert (faked.evaluations, lines(caplog)) == (1, ["2026-12-14: not sent: no device"])


def test_a_clock_that_cannot_be_read_says_so_once_and_the_task_lives(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Before any day is known the line names none; after one is, it names the last day
    read. Either way it is said once until the clock answers again."""
    faked = Faked("17:29:00")
    faked.stopped_clock = OSError(ENDPOINT)
    faked.tick()
    faked.tick()
    assert [record.getMessage() for record in caplog.records] == [
        "check-in reminder: failed: OSError"
    ]
    assert caplog.records[0].levelno == logging.WARNING
    assert ENDPOINT not in caplog.text
    caplog.clear()
    # A tick at 17:29:00, then two with no clock, then one at 17:30:30, which evaluates:
    # no tick raised, so the task that makes them goes on.
    faked.stopped_clock = None
    faked.tick()
    faked.stopped_clock = OSError(ENDPOINT)
    faked.tick()
    faked.tick()
    faked.stopped_clock = None
    faked.tick("17:30:30")
    assert faked.evaluations == 1
    assert lines(caplog) == ["2026-12-14: failed: OSError", "2026-12-14: not sent: no device"]


# The task over a running household server and its real send path.


def household(folder: pathlib.Path, **more: str) -> Settings:
    """Settings read the way a household's server reads them, the check-in on, the sign-in
    on and its three files under ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    return Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
            **more,
        }
    )


@dataclasses.dataclass
class Server:
    """A running household server and the clock its real time is read from."""

    client: TestClient
    clock: SetClock

    @property
    def state(self) -> ApplicationState:
        return state_of(self.client)

    @property
    def store(self) -> CheckInStore:
        store = self.state.check_in
        assert store is not None
        return store

    def enroll(self) -> None:
        """Keep the made-up device and one homework that causes a reminder."""
        store_of(self.client).upsert_assignments([MATH])
        self.store.enroll(ENDPOINT, P256DH, AUTH, self.clock.at, replace=False)

    def carried_by(self, transport: PushTransport) -> None:
        """Give the server another transport."""
        state = dataclasses.replace(self.state, push_transport=transport)
        setattr(self.client.app.state, STATE_ATTRIBUTE, state)  # type: ignore[attr-defined]

    def restarted(self) -> Reminders:
        """The schedule as a start makes it: nothing remembered but what the store keeps."""
        return routes.reminders_of(self.state)

    def tick(self, reminders: Reminders, clock: str, day: date = TODAY) -> None:
        """One tick at ``clock`` of ``day``, on the server's own loop."""
        self.clock.at = local(clock, day)
        assert self.client.portal is not None
        self.client.portal.call(reminders.tick)

    def hand_overs(self) -> int:
        """How many reminders the store keeps as handed over."""
        return sum(send.kind == routes.REMINDER for send in self.store.sends())


@contextmanager
def started(
    folder: pathlib.Path, clock: str = "09:00:00", day: date = TODAY, **more: str
) -> Iterator[Server]:
    """A household server started at ``clock`` on ``day``, the school day unless it is
    named, in the household's own
    launch mode unless ``more`` says otherwise. The task a start would run is one that
    does nothing, unless the test put its own in that place: a tick reads the kept
    reminders on a worker thread before it asks about the evening, so the server's own
    first tick could still be on its way when a test sets the clock by hand. A test
    moves the clock and ticks a schedule of its own with nothing else evaluating."""
    at = SetClock(day, local(clock, day))
    settings = household(
        folder,
        **{
            "BLOSSOM_CHECK_IN_LAUNCH": schedule.HOUSEHOLD,
            "BLOSSOM_TODAY": day.isoformat(),
            **more,
        },
    )
    with pytest.MonkeyPatch.context() as patch:
        if routes.keep_reminding is KEEP_REMINDING:
            patch.setattr(routes, "keep_reminding", lambda state: asyncio.sleep(0))
        app = create_app(settings, real_clock=at)
    with TestClient(app, base_url=SECURE) as client:
        yield Server(client, at)


def check_in_rows(folder: pathlib.Path) -> dict[str, object]:
    """Every row of every check-in table of the database in ``folder``, and its mark."""
    with closing(sqlite3.connect(folder / "blossom.sqlite3")) as raw:
        names = [
            str(name)
            for (name,) in raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'check_in%'"
            )
        ]
        assert "check_in_sends" in names
        rows: dict[str, object] = {
            name: raw.execute(f'SELECT * FROM "{name}"').fetchall()  # noqa: S608
            for name in sorted(names)
        }
    return {**rows, MARK_NAME: (folder / MARK_NAME).read_bytes()}


def test_a_school_day_hands_one_reminder_to_the_stand_in_that_ends_at_seven(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert routes.REMINDERS_END is schedule.EXPIRES
    assert (schedule.EXPIRES.hour, schedule.EXPIRES.minute) == (19, 0)
    with started(tmp_path) as server:
        server.enroll()
        transport = server.state.push_transport
        assert type(transport) is StandInTransport
        reminders = server.restarted()
        server.tick(reminders, "17:29:59")
        assert transport.sent == []
        for clock in ("17:30:00", "17:30:30", "18:00:00", "18:29:59", "18:30:00"):
            server.tick(reminders, clock)
        assert [request.endpoint for request in transport.sent] == [ENDPOINT]
        assert dict(transport.sent[0].headers)["TTL"] == "5400"
        (kept,) = server.store.sends()
        assert kept.expires_at.astimezone(ZONE) == local("19:00:00")
        assert server.store.day(TODAY).reminded_at == local("17:30:00")
        # A restart inside the window says the day is done and hands nothing over.
        server.tick(server.restarted(), "17:50:00")
        assert len(transport.sent) == 1
    assert lines(caplog) == [
        "2026-12-14: sent (simulated)",
        "2026-12-14: not sent: already reminded",
    ]
    assert ENDPOINT not in caplog.text
    assert MATH.title not in caplog.text


def test_a_day_with_no_device_and_a_day_with_nothing_open_each_say_so(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with started(tmp_path) as server:
        server.tick(server.restarted(), "17:30:00")
        server.store.enroll(ENDPOINT, P256DH, AUTH, server.clock.at, replace=False)
        server.tick(server.restarted(), "17:31:00")
        assert server.hand_overs() == 0
    assert lines(caplog) == ["2026-12-14: not sent: no device", "2026-12-14: not sent: up to date"]


def test_a_second_server_on_the_same_database_does_not_send_again(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with started(tmp_path) as server:
        server.enroll()
        server.tick(server.restarted(), "18:27:00")
        assert server.hand_overs() == 1
    with started(tmp_path) as server:
        transport = server.state.push_transport
        assert type(transport) is StandInTransport
        server.tick(server.restarted(), "18:28:00")
        assert (transport.sent, server.hand_overs()) == ([], 1)
    assert lines(caplog) == [
        "2026-12-14: sent (simulated)",
        "2026-12-14: not sent: already reminded",
    ]


def test_a_refusal_is_retried_once_300_seconds_after_the_kept_time_across_restarts(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    transport = Scripted(REFUSED, ACCEPTED)
    with started(tmp_path) as server:
        server.enroll()
        server.carried_by(transport)
        first = server.restarted()
        server.tick(first, "17:30:00")
        assert len(transport.sent) == 1
        assert server.store.day(TODAY).reminded_at is None
        # Neither the process that was refused nor one started after it tries early.
        server.tick(first, "17:34:59")
        server.tick(server.restarted(), "17:34:59")
        assert len(transport.sent) == 1
        # A process started after the refusal makes the one retry, 300 seconds after it.
        server.tick(server.restarted(), "17:35:00")
        assert len(transport.sent) == 2
        # No third, from any of them or from a start after the retry.
        for clock in ("17:41:00", "18:00:00"):
            server.tick(first, clock)
            server.tick(server.restarted(), clock)
        assert (len(transport.sent), server.hand_overs()) == (2, 2)
    assert lines(caplog) == ["2026-12-14: refused (apple, 403)", "2026-12-14: sent (apple)"]
    assert "BadJwtToken" not in caplog.text


def test_two_refusals_are_the_days_last_word(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    transport = Scripted(REFUSED, PushAnswer("refused", "410 Unregistered", gone=False))
    with started(tmp_path) as server:
        server.enroll()
        server.carried_by(transport)
        reminders = server.restarted()
        for clock in ("17:30:00", "17:35:00", "17:40:00", "17:45:00"):
            server.tick(reminders, clock)
            server.tick(server.restarted(), clock)
        assert (len(transport.sent), server.hand_overs()) == (2, 2)
    assert lines(caplog) == ["2026-12-14: refused (apple, 403)", "2026-12-14: refused (apple, 410)"]


def keep_tests(server: Server, count: int, first: str) -> None:
    """Keep ``count`` test messages as accepted, a second apart from ``first`` on."""
    for place in range(count):
        at = local(first) + timedelta(seconds=place)
        send_id = server.store.begin_send(
            routes.TEST, SIMULATED, at, at + timedelta(minutes=1), day=None
        )
        server.store.record_answer(send_id, "accepted", None)


@pytest.mark.parametrize("tests_after", [19, 40])
def test_two_refusals_then_many_test_messages_then_a_restart_hand_nothing_more_over(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, tests_after: int
) -> None:
    """Test messages fill the sends the pages show; the day's two reminders are still
    read by a process started after them, so there is no third."""
    transport = Scripted(REFUSED, REFUSED, ACCEPTED)
    with started(tmp_path) as server:
        server.enroll()
        server.carried_by(transport)
        server.tick(server.restarted(), "17:30:00")
        server.tick(server.restarted(), "17:35:00")
        assert len(transport.sent) == 2
        assert server.store.day(TODAY).reminded_at is None
        keep_tests(server, tests_after, "17:36:00")
        assert server.hand_overs() == max(0, 20 - tests_after)
        for clock in ("17:56:00", "18:20:00", "18:29:59", "18:30:00"):
            server.tick(server.restarted(), clock)
        assert len(transport.sent) == 2
    assert lines(caplog) == ["2026-12-14: refused (apple, 403)"] * 2


def test_an_accepted_reminder_then_forty_test_messages_then_a_restart_is_already_reminded(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    transport = Scripted(ACCEPTED, ACCEPTED)
    with started(tmp_path) as server:
        server.enroll()
        server.carried_by(transport)
        server.tick(server.restarted(), "17:30:00")
        keep_tests(server, 40, "17:31:00")
        assert server.hand_overs() == 0
        for clock in ("18:00:00", "18:29:59", "18:30:00"):
            server.tick(server.restarted(), clock)
        assert len(transport.sent) == 1
    assert (
        lines(caplog)
        == ["2026-12-14: sent (apple)"] + ["2026-12-14: not sent: already reminded"] * 2
    )


def test_a_test_message_kept_earlier_that_day_is_not_the_days_reminder(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with started(tmp_path) as server:
        server.enroll()
        keep_tests(server, 1, "16:00:00")
        transport = server.state.push_transport
        assert type(transport) is StandInTransport
        server.tick(server.restarted(), "17:30:00")
        assert [request.endpoint for request in transport.sent] == [ENDPOINT]
        assert [send.kind for send in server.store.sends()] == [routes.REMINDER, routes.TEST]
    assert lines(caplog) == ["2026-12-14: sent (simulated)"]


def test_a_refusal_at_six_twenty_seven_leaves_no_room_for_a_retry(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    transport = Scripted(REFUSED)
    with started(tmp_path) as server:
        server.enroll()
        server.carried_by(transport)
        first = server.restarted()
        server.tick(first, "18:27:00")
        for clock in ("18:28:00", "18:29:59", "18:30:00", "18:32:00", "18:40:00"):
            server.tick(first, clock)
            server.tick(server.restarted(), clock)
        assert (len(transport.sent), server.hand_overs()) == (1, 1)
    assert lines(caplog) == ["2026-12-14: refused (apple, 403)"]


def test_an_answer_that_never_came_counts_as_sent_before_and_after_a_restart(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    transport = Scripted(OSError(ENDPOINT))
    with started(tmp_path) as server:
        server.enroll()
        server.carried_by(transport)
        first = server.restarted()
        server.tick(first, "17:30:00")
        for clock in ("17:36:00", "18:00:00"):
            server.tick(first, clock)
        server.tick(server.restarted(), "18:01:00")
        assert (len(transport.sent), server.hand_overs()) == (1, 1)
    assert lines(caplog) == [
        "2026-12-14: unknown (apple)",
        "2026-12-14: not sent: already reminded",
    ]
    assert ENDPOINT not in caplog.text


def test_a_start_at_six_thirty_one_says_window_missed_and_hands_nothing_over(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with started(tmp_path) as server:
        server.enroll()
        before = check_in_rows(tmp_path)
        reminders = server.restarted()
        server.tick(reminders, "18:31:00")
        server.tick(reminders, "18:31:30")
        assert check_in_rows(tmp_path) == before
    assert lines(caplog) == ["2026-12-14: window missed"]


@pytest.mark.parametrize(
    ("launch", "warned"),
    [
        ({"BLOSSOM_CHECK_IN_LAUNCH": schedule.PRIVATE_CHECK}, [NONE_ON_RECORD]),
        ({"BLOSSOM_CHECK_IN_LAUNCH": ""}, [NONE_ON_RECORD, schedule.HELD_LINE]),
        ({"BLOSSOM_CHECK_IN_LAUNCH": "Household"}, [NONE_ON_RECORD, schedule.HELD_LINE]),
    ],
    ids=["private check", "not given", "another word"],
)
def test_a_held_start_kept_an_hour_sends_nothing_writes_nothing_and_leaves_the_day(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    launch: dict[str, str],
    warned: list[str],
) -> None:
    with started(tmp_path) as server:
        server.enroll()
    caplog.clear()
    made: list[ApplicationState] = []
    monkeypatch.setattr(routes, "keep_reminding", lambda state: made.append(state))
    with started(tmp_path, "17:25:00", TODAY, **launch) as server:
        assert made == []
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == warned
        transport = server.state.push_transport
        assert type(transport) is StandInTransport
        before = check_in_rows(tmp_path)
        reminders = server.restarted()
        at = local("17:25:00")
        while at <= local("18:26:30"):
            server.tick(reminders, at.time().isoformat())
            at += timedelta(seconds=schedule.TICK_SECONDS)
        assert transport.sent == []
        assert check_in_rows(tmp_path) == before
        assert server.store.day(TODAY).reminded_at is None
    assert lines(caplog) == []
    monkeypatch.undo()
    # The household's own start on the same database, at 18:27, then sends once.
    with started(tmp_path) as server:
        transport = server.state.push_transport
        assert type(transport) is StandInTransport
        reminders = server.restarted()
        server.tick(reminders, "18:27:00")
        server.tick(reminders, "18:27:30")
        assert [request.endpoint for request in transport.sent] == [ENDPOINT]
    assert lines(caplog) == ["2026-12-14: sent (simulated)"]


# A database put back from a backup, and the evenings after it.

TUESDAY = TODAY + timedelta(days=1)
WEDNESDAY = TODAY + timedelta(days=2)
EVENTS = ("0123456789abcdef0123456789abcdef", "fedcba9876543210fedcba9876543210")
"""The identifiers two restores by a tool write into their signals."""
TOOL = "a signal with an identifier"
BY_HAND = "the short signal"
REMOVED = "the mark removed"
RECOVERY_LINE = re.compile(
    r"check-in recovery(?: ([0-9]{4}-[0-9]{2}-[0-9]{2}): (suspended|on record) ([0-9a-f]{32})"
    r"|: none on record)"
)
"""A start's recovery line where nothing failed, with its day, its kind and its event."""
OFF = {"BLOSSOM_CHECK_IN": "", "BLOSSOM_CHECK_IN_ADDRESS": "", "BLOSSOM_CHECK_IN_LAUNCH": ""}
"""What a household's settings gain to switch the check-in off, its trial being off."""


def put_back(folder: pathlib.Path, backup: bytes, path: str, event: str) -> None:
    """Put a backup of the database in place with the server stopped, the way ``path``
    names: a tool that leaves a signal with its identifier, a person who writes the short
    signal, or a tool that only removes the mark."""
    (folder / "blossom.sqlite3").write_bytes(backup)
    mark = folder / MARK_NAME
    if path == REMOVED:
        mark.unlink(missing_ok=True)
    else:
        mark.write_bytes(b"restored\n" if path == BY_HAND else f"restored {event}\n".encode())


def recovered(caplog: pytest.LogCaptureFixture) -> list[tuple[str | None, ...]]:
    """The day, the kind and the event of each recovery line logged so far, forgotten
    here with every other line."""
    found = [RECOVERY_LINE.fullmatch(line) for line in recovery(caplog)]
    caplog.clear()
    assert all(found)
    return [one.groups() for one in found if one is not None]


def due_on(day: date) -> Assignment:
    """One homework due on ``day``, which causes that day's reminder."""
    return MATH.model_copy(
        update={"assignment_id": f"assignment-made-up-{day.isoformat()}", "due_date": day}
    )


def sent_by(server: Server) -> int:
    """How many messages the server's stand-in transport was handed."""
    transport = server.state.push_transport
    assert type(transport) is StandInTransport
    return len(transport.sent)


def counted_at(folder: pathlib.Path, counter: int) -> None:
    """Set the restore counter and its mark to ``counter`` with the server stopped."""
    with closing(sqlite3.connect(folder / "blossom.sqlite3")) as raw:
        raw.execute("UPDATE check_in_restore SET counter=?", (counter,))
        raw.commit()
    (folder / MARK_NAME).write_bytes(f"{counter}\n".encode())


@pytest.mark.parametrize(
    ("path", "then"),
    [
        (TOOL, "one restore"),
        (TOOL, "the same backup again the next day"),
        (TOOL, "a backup with its mark behind"),
        (BY_HAND, "one restore"),
        (REMOVED, "the same backup again the next day"),
    ],
)
def test_a_restore_holds_its_day_once_and_the_next_school_day_she_is_enrolled_on_is_reminded(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, path: str, then: str
) -> None:
    """A backup made at counter 5 with a device, put back at 17:40 on a Monday whose
    reminder had gone at 17:30. The start after it suspends once, with the signal's
    identifier where the signal carries one, and nothing is handed over that day though
    she enrolls again and the server restarts inside the window. With no other restore
    the next school day's reminder goes, once. With the same backup put back again that
    next day, the day is held too, by a suspension of its own from the same counter, and
    the reminder goes the day after. The counter is 6 at each suspension, 7 once she has
    enrolled and 8 at the reminder kept. A backup made while its mark was one behind is
    put back the same way and is suspended the same."""
    folder = tmp_path / "state"
    with started(folder) as server:
        server.enroll()
    counted_at(folder, 5)
    if then == "a backup with its mark behind":
        (folder / MARK_NAME).write_bytes(b"4\n")
    backup = (folder / "blossom.sqlite3").read_bytes()
    with started(folder) as server:
        server.tick(server.restarted(), "17:30:00")
        assert (sent_by(server), server.store.counter()) == (1, 6)
    put_back(folder, backup, path, EVENTS[0])
    caplog.clear()

    events: list[str | None] = []
    for clock, kind in (("17:40:00", "suspended"), ("17:50:00", "on record")):
        with started(folder, clock) as server:
            ((day, said, event),) = recovered(caplog)
            assert (day, said) == (TODAY.isoformat(), kind)
            events.append(event)
            if kind == "suspended":
                assert (server.store.device(), server.store.counter()) == (None, 6)
                server.enroll()
            assert server.store.counter() == 7
            reminders = server.restarted()
            for at in (clock, "18:00:00", "18:29:59", "18:30:00"):
                server.tick(reminders, at)
            assert (sent_by(server), server.hand_overs()) == (0, 0)
        assert lines(caplog) == ["2026-12-14: not sent: already reminded"]
        assert recovered(caplog) == []
    assert events[0] == events[1]
    assert (events[0] == EVENTS[0]) == (path == TOOL)
    assert (folder / MARK_NAME).read_bytes() == b"7\n"

    last = TUESDAY
    if then == "the same backup again the next day":
        put_back(folder, backup, path, EVENTS[1])
        with started(folder, day=TUESDAY) as server:
            ((day, said, event),) = recovered(caplog)
            assert (day, said) == (TUESDAY.isoformat(), "suspended")
            assert event not in events
            assert (event == EVENTS[1]) == (path == TOOL)
            assert (server.store.device(), server.store.counter()) == (None, 6)
            server.enroll()
            assert server.store.counter() == 7
            server.tick(server.restarted(), "17:30:00", TUESDAY)
            assert (sent_by(server), server.hand_overs()) == (0, 0)
        assert lines(caplog) == ["2026-12-15: not sent: already reminded"]
        events, last = [event], WEDNESDAY
        caplog.clear()
    with started(folder, day=last) as server:
        assert recovered(caplog) == [
            ((last - timedelta(days=1)).isoformat(), "on record", events[0])
        ]
        store_of(server.client).upsert_assignments([due_on(last)])
        reminders = server.restarted()
        for at in ("17:29:59", "17:30:00", "17:30:30", "18:30:00"):
            server.tick(reminders, at, last)
        assert (sent_by(server), server.hand_overs()) == (1, 1)
        assert server.store.counter() == 8
    assert lines(caplog) == [f"{last.isoformat()}: sent (simulated)"]
    assert (folder / MARK_NAME).read_bytes() == b"8\n"


@pytest.mark.parametrize(("path", "calls"), [(TOOL, 0), (REMOVED, 1)])
def test_a_backup_with_no_check_in_table_put_back_after_the_days_reminder(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, path: str, calls: int
) -> None:
    """A household whose reminder went at 17:30, and at 17:40 a backup made before the
    check-in had any table. Put back beside a signal, the start suspends: the day is
    held, and she is handed nothing more that day though she enrolls at 17:50 and the
    server restarts at 18:00. Put back by a tool that only removes the mark, the start
    is a first one with nothing to go by: no day is held, and the restart hands her a
    second reminder that day. That second reminder is what the signal is for, and why
    a restore that leaves none is not one to run a household on. Both draw a base."""
    folder = tmp_path / "state"
    with TestClient(create_app(household(folder, **OFF)), base_url=SECURE) as client:
        store_of(client).upsert_assignments([MATH])
    backup = (folder / "blossom.sqlite3").read_bytes()
    with started(folder) as server:
        server.enroll()
        server.tick(server.restarted(), "17:30:00")
        assert sent_by(server) == 1
    put_back(folder, backup, path, EVENTS[0])
    caplog.clear()

    said: tuple[str | None, ...] = (None, None, None)
    if path == TOOL:
        said = (TODAY.isoformat(), "suspended", EVENTS[0])
    with started(folder, "17:40:00") as server:
        held = server.store.day(TODAY).reminded_at is not None
        assert recovered(caplog) == [said]
        assert (held, server.store.counter()) == ((True, 1) if path == TOOL else (False, 0))
        server.clock.at = local("17:50:00")
        server.enroll()
        version = server.store.enrollment()
        assert version is not None
        assert 2**32 < version <= 2**52
    with started(folder, "18:00:00") as server:
        reminders = server.restarted()
        for at in ("18:00:00", "18:15:00", "18:29:59", "18:30:00"):
            server.tick(reminders, at)
        assert sent_by(server) == calls
    assert lines(caplog) == [
        "2026-12-14: sent (simulated)" if calls else "2026-12-14: not sent: already reminded"
    ]


@pytest.mark.parametrize(
    ("kept", "day", "more", "said"),
    [
        ("no device", TODAY, {}, ["2026-12-14: not sent: no device"]),
        ("enrolled again", TODAY, {}, ["2026-12-14: not sent: already reminded"]),
        ("one accepted", TODAY, {}, ["2026-12-14: not sent: already reminded"]),
        ("one refused", TODAY, {}, ["2026-12-14: not sent: already reminded"]),
        ("two refused", TODAY, {}, []),
        ("a weekend", SATURDAY, {}, ["2026-12-19: weekend"]),
        ("a day off", TODAY, {"BLOSSOM_CHECK_IN_DAYS_OFF": "2026-12-14"}, ["2026-12-14: day off"]),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_the_evening_of_a_suspension_hands_nothing_over_and_says_what_its_rule_says(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    kept: str,
    day: date,
    more: dict[str, str],
    said: list[str],
) -> None:
    """A signaled restore at 17:40 of a database as it stood, with what it already kept
    for the day: nothing, or one reminder accepted, or one refused, or two. Whatever she
    does afterward, the ticks through the window and past its close hand nothing over,
    and the one line of the evening is the one the rule's own order gives: no device
    before a day already reminded, a weekend and a day off before either, and nothing at
    all once two reminders are kept."""
    folder = tmp_path / "state"
    answers = {"one accepted": [ACCEPTED], "one refused": [REFUSED], "two refused": [REFUSED] * 2}
    with started(folder) as server:
        server.enroll()
        transport = Scripted(*answers.get(kept, []))
        server.carried_by(transport)
        reminders = server.restarted()
        for clock in ("17:30:00", "17:35:00")[: len(answers.get(kept, []))]:
            server.tick(reminders, clock)
        assert len(transport.sent) == len(answers.get(kept, []))
    (folder / MARK_NAME).write_bytes(f"restored {EVENTS[0]}\n".encode())
    caplog.clear()

    with started(folder, "17:40:00", day, **more) as server:
        assert recovered(caplog) == [(day.isoformat(), "suspended", EVENTS[0])]
        assert server.store.device() is None
        if kept != "no device":
            server.enroll()
        reminders = server.restarted()
        at = local("17:40:00", day)
        while at <= local("18:31:00", day):
            server.tick(reminders, at.time().isoformat(), day)
            at += timedelta(seconds=schedule.TICK_SECONDS)
        assert sent_by(server) == 0
        assert server.hand_overs() == len(answers.get(kept, []))
    assert lines(caplog) == said


@pytest.mark.parametrize(
    ("room", "enrolls", "calls", "said"),
    [
        (2, True, 1, ["2026-12-15: sent (simulated)"]),
        (1, True, 0, ["2026-12-15: failed: CounterExhausted"]),
        (0, False, 0, ["2026-12-15: not sent: no device"]),
    ],
    ids=["two below the end", "one below", "at the end"],
)
def test_the_day_after_a_suspension_near_the_counters_end(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    room: int,
    enrolls: bool,
    calls: int,
    said: list[str],
) -> None:
    """A signaled restore whose suspension leaves the counter two below, one below, and
    at the number its growth stops at. The next day she enrolls and is reminded only
    with room for both; with room for one she enrolls and the reminder cannot be kept,
    which is said once by its kind; with none she cannot enroll. Then, with both switches
    off, the same folder serves homework with no check-in at all and nothing of it
    changes."""
    folder = tmp_path / "state"
    with started(folder):
        pass
    counted_at(folder, FULL - room - 1)
    (folder / MARK_NAME).write_bytes(b"restored\n")
    with started(folder) as server:
        assert server.store.counter() == FULL - room
    caplog.clear()

    with started(folder, day=TUESDAY) as server:
        store_of(server.client).upsert_assignments([due_on(TUESDAY)])
        if enrolls:
            server.store.enroll(ENDPOINT, P256DH, AUTH, server.clock.at, replace=False)
        else:
            with pytest.raises(CounterExhausted):
                server.store.enroll(ENDPOINT, P256DH, AUTH, server.clock.at, replace=False)
        reminders = server.restarted()
        for clock in ("17:30:00", "17:30:30", "17:35:00"):
            server.tick(reminders, clock, TUESDAY)
        assert (sent_by(server), server.hand_overs()) == (calls, calls)
        assert server.store.counter() == min(FULL, FULL - room + 2)
    assert lines(caplog) == said
    before = check_in_rows(folder)
    with TestClient(create_app(household(folder, **OFF)), base_url=SECURE) as client:
        assert state_of(client).check_in is None
        came_in = client.post(
            "/sign-in",
            data={"passphrase": HERS},
            headers={"Origin": SECURE},
            follow_redirects=False,
        )
        assert came_in.status_code == 303
        assert client.get("/student/check-in/status").status_code == 404
    assert check_in_rows(folder) == before


# What a start wires.


def test_only_the_households_own_start_with_the_check_in_on_starts_the_task(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[ApplicationState] = []
    ended: list[BaseException] = []

    def keep_reminding(state: ApplicationState) -> object:
        made.append(state)

        async def kept_until_stopped() -> None:
            try:
                await asyncio.Event().wait()
            except BaseException as error:
                ended.append(error)
                raise

        return kept_until_stopped()

    monkeypatch.setattr(routes, "keep_reminding", keep_reminding)
    off = household(tmp_path / "off", BLOSSOM_CHECK_IN="", BLOSSOM_CHECK_IN_ADDRESS="")
    trial = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
        }
    )
    assert (off.check_in, trial.check_in_trial) == (False, True)
    for settings in (off, trial, household(tmp_path / "held")):
        with TestClient(create_app(settings), base_url=SECURE):
            pass
    assert (made, ended) == ([], [])
    own = household(tmp_path / "own", BLOSSOM_CHECK_IN_LAUNCH=schedule.HOUSEHOLD)
    with TestClient(create_app(own), base_url=SECURE) as client:
        assert made == [state_of(client)]
        assert ended == []
    # Stopping the server stops the task and waits for it.
    assert len(ended) == 1
    assert type(ended[0]).__name__.startswith("Cancel")


def test_the_first_start_writes_the_mark_and_a_database_without_its_mark_is_suspended(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    mark = tmp_path / MARK_NAME
    with started(tmp_path) as server:
        assert mark.read_bytes() == b"0\n"
        server.enroll()
    with started(tmp_path) as server:
        assert server.store.device() is not None
    assert lines(caplog) == []
    assert recovery(caplog) == [NONE_ON_RECORD, NONE_ON_RECORD]
    # A database put in place without its mark, as a restore leaves it.
    mark.unlink()
    with started(tmp_path) as server:
        assert server.store.device() is None
        assert server.store.day(TODAY).reminded_at is not None
        assert mark.exists()
        assert lines(caplog) == []
        suspended = SUSPENDED_LINE.fullmatch(recovery(caplog)[-1])
        assert suspended is not None
        assert len(recovery(caplog)) == 3
        # Enrolled again the same day, she still gets no reminder that day.
        server.enroll()
        server.tick(server.restarted(), "17:30:00")
        assert server.hand_overs() == 0
    assert lines(caplog) == ["2026-12-14: not sent: already reminded"]
    # The start after it finds the mark, suspends nothing and says the suspension on record.
    with started(tmp_path) as server:
        assert server.store.device() is not None
    assert len(lines(caplog)) == 1
    assert recovery(caplog)[3:] == [
        schedule.recovery_line(schedule.ON_RECORD, TODAY, suspended.group(1))
    ]


def test_a_held_start_makes_the_restore_check_too(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with started(tmp_path, BLOSSOM_CHECK_IN_LAUNCH=schedule.PRIVATE_CHECK) as server:
        assert (tmp_path / MARK_NAME).read_bytes() == b"0\n"
        server.enroll()
    (tmp_path / MARK_NAME).unlink()
    with started(tmp_path, BLOSSOM_CHECK_IN_LAUNCH=schedule.PRIVATE_CHECK) as server:
        assert server.store.device() is None
    assert lines(caplog) == []
    assert recovery(caplog)[0] == NONE_ON_RECORD
    assert SUSPENDED_LINE.fullmatch(recovery(caplog)[1])
    assert len(recovery(caplog)) == 2


def test_with_the_check_in_off_and_under_the_trial_no_mark_is_written(
    tmp_path: pathlib.Path,
) -> None:
    off = household(tmp_path, BLOSSOM_CHECK_IN="", BLOSSOM_CHECK_IN_ADDRESS="")
    with TestClient(create_app(off), base_url=SECURE) as client:
        assert state_of(client).check_in is None
    assert not (tmp_path / MARK_NAME).exists()
    trial = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
        }
    )
    with TestClient(create_app(trial), base_url=SECURE) as client:
        assert state_of(client).check_in is not None
    assert not (trial.database_path.parent / MARK_NAME).exists()


def test_the_transport_that_reaches_apple_is_given_the_tokens_the_messages_are_signed_from(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[object] = []

    class Recorded(StandInTransport):
        """Stands where the transport that reaches Apple is made, and keeps what it got."""

        def __init__(self, *, tokens: object = None) -> None:
            super().__init__()
            given.append(tokens)

    monkeypatch.setattr(dependencies, "ApplePushTransport", Recorded)
    folder = tmp_path / "state"
    folder.mkdir()
    given_to_the_start = {
        "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
        "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
        "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
        "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
        "BLOSSOM_STUDENT_PASSPHRASE": HERS,
        "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
        "BLOSSOM_CHECK_IN": "yes",
        "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
        "BLOSSOM_CHECK_IN_SEND": "apple",
        "BLOSSOM_CHECK_IN_CONTACT": "mailto:wren@blossom.invalid",
    }
    held = Settings.from_environment(
        {**given_to_the_start, "BLOSSOM_CHECK_IN_LAUNCH": schedule.PRIVATE_CHECK}
    )
    with TestClient(create_app(held), base_url=SECURE) as client:
        assert type(state_of(client).push_transport) is StandInTransport
    assert given == []
    monkeypatch.setattr(routes, "keep_reminding", lambda state: asyncio.sleep(0))
    own = Settings.from_environment(
        {**given_to_the_start, "BLOSSOM_CHECK_IN_LAUNCH": schedule.HOUSEHOLD}
    )
    with TestClient(create_app(own), base_url=SECURE) as client:
        state = state_of(client)
        assert type(state.push_transport) is Recorded
        assert given == [state.push_tokens]
        assert given[0] is state.push_tokens
