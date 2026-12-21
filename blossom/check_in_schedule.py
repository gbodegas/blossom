# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""When the evening check-in reminder is due: the schedule's constants, its one rule, and
the task that asks the rule.

On a school day the household's server evaluates the reminder once, between
17:30 and 18:30 household time. The rule, ``step``, is a function of what it is
given: the household's local time and a few facts about the day. It reads no
clock, setting, database or environment, logs nothing and hands nothing to a
transport, so it can be asked every few seconds and answers the same before
and after a restart.

``Reminders`` is the task around it. It is handed everything it uses: a clock,
a way to read the reminders already handed over, a way to evaluate the day's
reminder, and a way to wait. It reads no setting and no database of its own,
and the one thing it writes is a log line for each outcome.

Two things hold a reminder back before the clock is read at all. The check-in
has to be on, and the start has to be the household's own: a start made to
check a deployment in private, and a start that cannot show which of the two
it is, are held however long they run.

A household names its days off, the school holidays, as dates and ranges.
``days_off`` reads them once into a ``DaysOff`` value that answers for any
date.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, tzinfo
from enum import Enum
from typing import Final

logger = logging.getLogger(__name__)

OPENS: Final = time(17, 30)
"""When the evening's window opens, household time: the first instant a reminder goes."""
CLOSES: Final = time(18, 30)
"""When the window closes, household time: at this instant and after, nothing is handed
over."""
EXPIRES: Final = time(19, 0)
"""When a push service stops holding a reminder it could not deliver, household time."""
TICK_SECONDS: Final = 30
"""How often the schedule asks ``step`` what to do."""
RETRY_WAIT_SECONDS: Final = 300
"""The least time between a refused reminder and the one try that follows it."""
MOST_HAND_OVERS: Final = 2
"""The most reminders handed to a transport on one household day: the first, and one more
only when the first was refused."""
MOST_DAYS_OFF_PARTS: Final = 200
"""The most dates and ranges a household's days off may name."""
HOUSEHOLD: Final = "household"
"""The launch mode of the household's own start, the only one that schedules or sends."""
PRIVATE_CHECK: Final = "private-check"
"""The launch mode of a start made to check a deployment before the household is served."""
HELD_LINE: Final = "check-in reminders are held: the launch mode was not given"
"""What a start says once when the check-in is on and neither launch mode was given."""

RESTORED: Final = "restored"
"""The outcome a start writes when it found a restored database and suspended reminders."""

_ISO_DATE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SATURDAY: Final = 5
_STATUS: Final = re.compile(r"([0-9]{3})(?: .*)?")
_SEND: Final = "send"
_ALREADY_REMINDED: Final = "already_reminded"
_NOT_SENT: Final = {
    "no_device": "not sent: no device",
    "checked_in": "not sent: checked in",
    "up_to_date": "not sent: up to date",
    _ALREADY_REMINDED: "not sent: already reminded",
    "not_made": "not sent: could not be made",
    "weekend": "weekend",
}
_APPLE: Final = "apple"
_SIMULATED: Final = "simulated"
_ACCEPTED: Final = "accepted"
_REFUSED: Final = "refused"
_UNKNOWN: Final = "unknown"


@dataclass(frozen=True)
class DaysOff:
    """The days a household said no reminder is due, as ranges with both ends included."""

    spans: tuple[tuple[date, date], ...] = ()
    """Each range as its first and its last day. A single day is a range of one."""

    def holds(self, day: date) -> bool:
        """Whether ``day`` is one of the days off."""
        return any(first <= day <= last for first, last in self.spans)


def _iso_date(text: str) -> date | None:
    """The date ``text`` writes as ``YYYY-MM-DD``, or ``None`` for any other text."""
    if _ISO_DATE.fullmatch(text) is None:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def days_off(text: str) -> DaysOff:
    """The days off ``text`` names: ISO dates and ``first:last`` ranges, joined by commas.

    ``2026-12-21:2027-01-01,2027-01-18`` is a range and a single day. Empty
    text names none. Nothing is trimmed and nothing is guessed: a space, an
    empty part, a date written any other way, a range whose first day is after
    its last, and more than ``MOST_DAYS_OFF_PARTS`` parts each raise
    ``ValueError`` in words that name the rule and the place of the part, and
    never repeat it.
    """
    if not text:
        return DaysOff()
    parts = text.split(",")
    if len(parts) > MOST_DAYS_OFF_PARTS:
        msg = f"days off are at most {MOST_DAYS_OFF_PARTS} dates and ranges joined by commas"
        raise ValueError(msg)
    spans: list[tuple[date, date]] = []
    for place, part in enumerate(parts, start=1):
        first_text, colon, last_text = part.partition(":")
        first = _iso_date(first_text)
        last = _iso_date(last_text) if colon else first
        if first is None or last is None or first > last:
            msg = (
                f"part {place} of the days off is not an ISO date such as 2026-12-21 or a "
                "first:last range of two with the first on or before the last"
            )
            raise ValueError(msg)
        spans.append((first, last))
    return DaysOff(tuple(spans))


class Step(Enum):
    """What one tick of the schedule does, a closed list."""

    OFF = "off"
    """The check-in is off: there is no schedule."""
    HELD = "held"
    """The start is not the household's own: nothing is evaluated, kept or handed over."""
    WEEKEND = "weekend"
    """A Saturday or a Sunday: nothing is due."""
    DAY_OFF = "day off"
    """One of the household's days off: nothing is due."""
    WAIT = "wait"
    """Nothing to do at this tick; a later one may evaluate or try again."""
    EVALUATE = "evaluate"
    """Evaluate the day's reminder, once."""
    RETRY = "retry"
    """Evaluate once more: the one reminder handed over today was refused long enough ago."""
    WINDOW_MISSED = "window missed"
    """The window closed with nothing evaluated and nothing handed over today."""
    HANDED_OVER = "handed over"
    """A reminder handed over before this process started counts as sent: nothing is
    evaluated, and the process may say so once."""
    DONE = "done"
    """The day is settled for this process: nothing to do and nothing to say."""


@dataclass(frozen=True)
class DayFacts:
    """What ``step`` is told about the process and the household day beside the time.

    The first three come from the settings. The two the process keeps for
    itself start false at every start and on every new household day. The
    hand-overs and the refusal are read from the sends the check-in keeps, so
    they are the same before and after a restart.
    """

    feature_on: bool
    """Whether the check-in is on."""
    launch: str | None
    """The launch mode the start was given: ``HOUSEHOLD``, ``PRIVATE_CHECK``, or anything
    else, ``None`` included, for one that was not established."""
    days_off: DaysOff
    """The household's days off."""
    evaluated_today: bool
    """Whether this process has settled the household day: it evaluated the reminder, or it
    found the window missed or a reminder handed over before it started."""
    hand_overs_today: int
    """How many reminders were handed to a transport on the household day, by any process."""
    last_refusal: datetime | None
    """When the last of those hand-overs was made, if it was refused; ``None`` if it was
    accepted, if its answer is unknown, or if there was none. An aware time in any zone."""
    retried_today: bool
    """Whether this process has evaluated the day once more after a refusal."""


def step(now: datetime, facts: DayFacts) -> Step:
    """What the schedule does at ``now``, the household's local time, given ``facts``.

    ``now`` is an aware time already in the household's zone: its date is the
    household day and its wall clock is compared with the window. The first
    rule that fits decides:

    1. the check-in off: ``OFF``;
    2. any launch mode but the household's own: ``HELD``;
    3. a Saturday or a Sunday: ``WEEKEND``; a day off: ``DAY_OFF``;
    4. before ``OPENS``: ``WAIT``;
    5. at ``CLOSES`` or after: ``WINDOW_MISSED`` when this process settled
       nothing and nothing was handed over today, ``DONE`` otherwise;
    6. inside the window with ``MOST_HAND_OVERS`` made: ``DONE``;
    7. inside the window with one made and refused: ``RETRY`` once
       ``RETRY_WAIT_SECONDS`` have passed since the refusal and this process
       has not tried again, ``WAIT`` until then, ``DONE`` after its try;
    8. inside the window with one made and not refused: ``HANDED_OVER`` for a
       process that has not settled the day, ``DONE`` for one that has;
    9. inside the window with none made: ``EVALUATE`` for a process that has
       not evaluated today, ``DONE`` for one that has.

    So ``EVALUATE`` and ``RETRY`` are answered only from ``OPENS`` up to
    ``CLOSES``, only on the household's own start, and never with two
    hand-overs made. A time without a zone raises ``ValueError``.
    """
    if now.utcoffset() is None or (
        facts.last_refusal is not None and facts.last_refusal.utcoffset() is None
    ):
        msg = "the schedule needs times with a zone"
        raise ValueError(msg)
    if not facts.feature_on:
        return Step.OFF
    if facts.launch != HOUSEHOLD:
        return Step.HELD
    day = now.date()
    if day.weekday() >= _SATURDAY:
        return Step.WEEKEND
    if facts.days_off.holds(day):
        return Step.DAY_OFF
    clock = now.time()
    if clock < OPENS:
        return Step.WAIT
    if clock >= CLOSES:
        missed = not facts.evaluated_today and facts.hand_overs_today <= 0
        return Step.WINDOW_MISSED if missed else Step.DONE
    if facts.hand_overs_today >= MOST_HAND_OVERS:
        return Step.DONE
    if facts.hand_overs_today <= 0:
        return Step.DONE if facts.evaluated_today else Step.EVALUATE
    if facts.last_refusal is None:
        return Step.DONE if facts.evaluated_today else Step.HANDED_OVER
    if facts.retried_today:
        return Step.DONE
    waited = (now - facts.last_refusal).total_seconds()
    return Step.RETRY if waited >= RETRY_WAIT_SECONDS else Step.WAIT


@dataclass(frozen=True)
class HandOver:
    """One reminder handed to a transport, as the sends the check-in keeps tell it."""

    at: datetime
    """When it was handed over, an aware time in any zone."""
    answer: str
    """What came back: ``accepted``, ``refused``, or ``unknown``."""


@dataclass(frozen=True)
class Evaluated:
    """What one evaluation of the day's reminder came to."""

    decision: str
    """``send`` when a reminder was handed to a transport; otherwise why none was."""
    answer: str | None
    """``accepted``, ``refused`` or ``unknown`` for a reminder handed over."""
    via: str = ""
    """The name the transport gives itself. Only ``apple`` is told apart: any other name is a
    transport that sends nothing."""
    reason: str | None = None
    """A refusal's reason as the push service gave it, starting with its status code. Only
    the status is read from it."""


def hand_overs_on(
    day: date, zone: tzinfo, hand_overs: Iterable[HandOver]
) -> tuple[int, datetime | None]:
    """How many of ``hand_overs``, listed newest first, were made on the household ``day``,
    and when the newest of those was made if it was refused, ``None`` otherwise.

    These are the two facts ``step`` takes from the kept sends. A time is counted on the
    day it falls on in ``zone``, the household's.
    """
    made = [one for one in hand_overs if one.at.astimezone(zone).date() == day]
    refused = made[0].at if made and made[0].answer == _REFUSED else None
    return len(made), refused


def outcome_of(evaluated: Evaluated) -> str:
    """The words of one evaluation's outcome line, from a closed list.

    A reminder handed over is ``sent``, ``refused`` with its three-digit status, or
    ``unknown``, each with what carried it, ``apple`` or ``simulated``. One that was not
    handed over says why. Nothing else of the evaluation is repeated: a refusal's reason
    gives its status and no more, and one that does not start with a status gives ``no
    status``. A decision or an answer outside the list raises ``ValueError``.
    """
    if evaluated.decision != _SEND:
        words = _NOT_SENT.get(evaluated.decision)
        if words is None:
            msg = "an evaluation's decision is outside the schedule's list"
            raise ValueError(msg)
        return words
    via = _APPLE if evaluated.via == _APPLE else _SIMULATED
    if evaluated.answer == _ACCEPTED:
        return f"sent ({via})"
    if evaluated.answer == _UNKNOWN:
        return f"unknown ({via})"
    if evaluated.answer == _REFUSED:
        found = _STATUS.fullmatch(evaluated.reason or "")
        return f"refused ({via}, {'no status' if found is None else found.group(1)})"
    msg = "an evaluation's answer is outside the schedule's list"
    raise ValueError(msg)


def outcome_line(day: date, outcome: str) -> str:
    """One outcome line whole: the household day and what the schedule came to on it."""
    return f"check-in reminder {day.isoformat()}: {outcome}"


def _failed(error: Exception) -> str:
    """The outcome of a tick that raised ``error``, by its kind alone: an error's words can
    hold an address or a title."""
    return f"failed: {type(error).__name__}"


class Reminders:
    """The evening reminder's schedule for one process.

    Every ``TICK_SECONDS`` it reads the time, asks ``step``, and does what the answer
    says. It evaluates the day's reminder at most once, and once more only after a
    refusal; it says ``weekend``, ``day off`` and ``window missed`` once a day; and
    every evaluation writes one outcome line, at WARNING so a server's log shows it with
    no logging set up. A line holds the household day and words from a closed list:
    never a title, an address, a key, a contact, a device or a push service's reason.

    What the process keeps for itself, that it settled the day and that it tried again,
    starts false and is cleared on each new household day. How many reminders were
    handed over today and whether the last was refused are read from the kept sends at
    every tick that could act on them, so a restart forgets neither. With the check-in
    off, or on any start but the household's own, a tick reads nothing, evaluates
    nothing and says nothing.

    Nothing is evaluated without a read of the kept sends that succeeded. A read that
    fails is said once a household day and tried again at each tick while the window is
    open; from the close on, a process whose reads failed reads no more that day. The
    window is asked once more on the time read after the kept sends are, so a tick that
    began before the close does not evaluate after it.
    """

    def __init__(
        self,
        *,
        feature_on: bool,
        launch: str | None,
        days_off: DaysOff,
        zone: tzinfo,
        clock: Callable[[], datetime],
        hand_overs: Callable[[], Awaitable[Sequence[HandOver]]],
        evaluate: Callable[[], Awaitable[Evaluated]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """``clock`` reads the real time, aware; ``zone`` is the household's.
        ``hand_overs`` reads the reminders kept as handed over, newest first, and
        ``evaluate`` evaluates the day's reminder once and hands it over when its rule
        says so. ``sleep`` waits between ticks; a test hands in its own."""
        self._feature_on = feature_on
        self._launch = launch
        self._days_off = days_off
        self._zone = zone
        self._clock = clock
        self._hand_overs = hand_overs
        self._evaluate = evaluate
        self._sleep = sleep
        self._day: date | None = None
        self._settled = False
        self._retried = False
        self._said = False
        self._unread = False
        self._no_clock = False

    def _facts(self, made: int, refused: datetime | None) -> DayFacts:
        """The facts of this tick, with the hand-overs as given."""
        return DayFacts(
            feature_on=self._feature_on,
            launch=self._launch,
            days_off=self._days_off,
            evaluated_today=self._settled,
            hand_overs_today=made,
            last_refusal=refused,
            retried_today=self._retried,
        )

    async def tick(self) -> None:
        """Do what the rule says at this instant. An ordinary error raised on the way is
        logged as ``failed`` with the name of its class alone, and is not raised.

        A clock that cannot be read ends the tick with one such line, under the last day
        this process read, or under none before it read any; while the clock stays
        unread the line is not written again."""
        try:
            now = self._clock().astimezone(self._zone)
        except Exception as error:
            if not self._no_clock:
                self._no_clock = True
                known = "" if self._day is None else f" {self._day.isoformat()}"
                line = f"check-in reminder{known}: {_failed(error)}"
                logger.warning(line)
            return
        self._no_clock = False
        day = now.date()
        if day != self._day:
            self._day, self._settled, self._retried, self._said = day, False, False, False
            self._unread = False
        try:
            await self._act(now, day)
        except Exception as error:
            logger.warning(outcome_line(day, _failed(error)))

    async def _read(self, day: date, *, closed: bool) -> Sequence[HandOver] | None:
        """The reminders kept as handed over, or ``None`` when they are not to be had.

        A read that fails is said once a household day, as ``failed``, and settles
        nothing while the window is open, so the next tick reads again. At the close
        and after it, a process whose reads have failed today reads no more: the day
        is settled, with the one line already written, or with that line when the
        first read it tries is after the close. Nothing is evaluated on a failed read.
        """
        if closed and self._unread:
            self._settled = True
            return None
        try:
            return await self._hand_overs()
        except Exception as error:
            self._settled = self._settled or closed
            if not self._unread:
                self._unread = True
                logger.warning(outcome_line(day, _failed(error)))
            return None

    async def _act(self, now: datetime, day: date) -> None:
        """One tick's work, for a day whose flags are current."""
        # Asked first with no hand-over counted, which settles every answer that needs no
        # read of the store: a start that is held, a day with nothing due, a time before
        # the window, and a time after it for a process that settled the day.
        first = step(now, self._facts(0, None))
        if first in (Step.WEEKEND, Step.DAY_OFF):
            if not self._said:
                self._said = True
                logger.warning(outcome_line(day, first.value))
            return
        if first in (Step.OFF, Step.HELD, Step.WAIT):
            return
        if first is Step.DONE and now.time() >= CLOSES:
            return
        kept = await self._read(day, closed=now.time() >= CLOSES)
        if kept is None:
            return
        made, refused = hand_overs_on(day, self._zone, kept)
        # Asked on the time as it is after the read, which may have waited: a tick that
        # began before the close and reads across it evaluates nothing.
        now = self._clock().astimezone(self._zone)
        found = step(now, self._facts(made, refused))
        if found is Step.EVALUATE or found is Step.RETRY:
            # Settled before the evaluation, so one that fails is not asked for again.
            self._settled = True
            self._retried = self._retried or found is Step.RETRY
            logger.warning(outcome_line(day, outcome_of(await self._evaluate())))
        elif found is Step.HANDED_OVER:
            self._settled = True
            logger.warning(outcome_line(day, _NOT_SENT[_ALREADY_REMINDED]))
        elif found is Step.WINDOW_MISSED:
            self._settled = True
            logger.warning(outcome_line(day, found.value))
        elif found is Step.DONE and now.time() >= CLOSES:
            self._settled = True

    async def run(self) -> None:
        """Tick at once, then every ``TICK_SECONDS``, until the task is stopped."""
        while True:
            await self.tick()
            await self._sleep(TICK_SECONDS)
