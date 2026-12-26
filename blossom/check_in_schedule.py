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
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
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
HELD_LINE: Final = "check-in reminders are held because the launch mode is missing or unrecognized"
"""What a start says once when the check-in is on and neither launch mode was given."""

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


@dataclass(frozen=True)
class Window:
    """One evening as three instants, each an aware time. An attempt keeps the evening it
    was started in: every later reading is compared with these same instants, whatever the
    zone setting or the date is by then."""

    opens_at: datetime
    """The first instant a reminder goes."""
    closes_at: datetime
    """At this instant and after, nothing is handed over."""
    expires_at: datetime
    """When a push service stops holding a reminder it could not deliver."""


def window_on(day: date, zone: tzinfo) -> Window:
    """The evening of ``day`` in ``zone``: ``OPENS``, ``CLOSES`` and ``EXPIRES`` on that
    date's wall clock, as instants."""
    opens_at, closes_at, expires_at = (
        datetime.combine(day, clock, tzinfo=zone).astimezone(UTC)
        for clock in (OPENS, CLOSES, EXPIRES)
    )
    return Window(opens_at, closes_at, expires_at)


@dataclass(frozen=True)
class Reading:
    """What one read of the real clock gives the schedule."""

    instant: datetime
    """The real clock's time, aware."""
    day: date
    """The household day at that instant: a pinned clock's own day, otherwise the instant's
    date in the household's zone."""
    window: Window
    """The evening of the instant's real local date, used when no kept reminder of the day
    carries an evening of its own."""


def reading_at(instant: datetime, zone: tzinfo, *, day: date | None = None) -> Reading:
    """The reading of ``instant`` for a household in ``zone``. ``day`` is the household day
    when the clock is pinned to one; the evening is the one of the instant's real local
    date either way. A time without a zone raises ``ValueError``."""
    if instant.utcoffset() is None:
        msg = "the schedule needs times with a zone"
        raise ValueError(msg)
    real = instant.astimezone(zone).date()
    return Reading(instant, real if day is None else day, window_on(real, zone))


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
    day: date | None = None
    """The household day asked about, when it is not the date of the time ``step`` is
    given: a pinned day, or the day an attempt was started on."""
    window: Window | None = None
    """The evening the answer is for, when it is not the evening of the date of the time
    ``step`` is given: the one a kept reminder carries, or the one an attempt was started
    in."""


def _evening(now: datetime, facts: DayFacts) -> Window:
    """The evening ``step`` compares ``now`` with: the one in ``facts``, otherwise the
    evening of ``now``'s own date in its own zone."""
    if facts.window is not None:
        return facts.window
    return window_on(now.date(), now.tzinfo or UTC)


def step(now: datetime, facts: DayFacts) -> Step:
    """What the schedule does at ``now``, the household's local time, given ``facts``.

    ``now`` is an aware time already in the household's zone. The household
    day is the one in ``facts``, otherwise ``now``'s date, and ``now`` is
    compared as an instant with the evening in ``facts``, otherwise with the
    evening of its own date. The first rule that fits decides:

    1. the check-in off: ``OFF``;
    2. any launch mode but the household's own: ``HELD``;
    3. a Saturday or a Sunday: ``WEEKEND``; a day off: ``DAY_OFF``;
    4. before the evening opens: ``WAIT``;
    5. at its close or after: ``WINDOW_MISSED`` when this process settled
       nothing and nothing was handed over today, ``DONE`` otherwise;
    6. inside the window with ``MOST_HAND_OVERS`` made: ``DONE``;
    7. inside the window with one made and refused: ``RETRY`` once
       ``RETRY_WAIT_SECONDS`` have passed since the refusal and this process
       has not tried again, ``WAIT`` until then, ``DONE`` after its try;
    8. inside the window with one made and not refused: ``HANDED_OVER`` for a
       process that has not settled the day, ``DONE`` for one that has;
    9. inside the window with none made: ``EVALUATE`` for a process that has
       not evaluated today, ``DONE`` for one that has.

    So ``EVALUATE`` and ``RETRY`` are answered only from the evening's opening
    up to its close, only on the household's own start, and never with two
    hand-overs made. The close is asked before the wait after a refusal, so a
    refusal too close to it is never tried again. A time without a zone raises
    ``ValueError``.
    """
    times = [now, facts.last_refusal]
    if facts.window is not None:
        times += [facts.window.opens_at, facts.window.closes_at, facts.window.expires_at]
    if any(one is not None and one.utcoffset() is None for one in times):
        msg = "the schedule needs times with a zone"
        raise ValueError(msg)
    if not facts.feature_on:
        return Step.OFF
    if facts.launch != HOUSEHOLD:
        return Step.HELD
    day = now.date() if facts.day is None else facts.day
    if day.weekday() >= _SATURDAY:
        return Step.WEEKEND
    if facts.days_off.holds(day):
        return Step.DAY_OFF
    window = _evening(now, facts)
    if now < window.opens_at:
        return Step.WAIT
    if now >= window.closes_at:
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
    window: Window | None = None
    """The evening a scheduled reminder was kept with; ``None`` for one that was not
    scheduled, or that was kept without an evening."""
    handed_at: datetime | None = None
    """The instant read just before the transport was called, kept with the answer;
    ``None`` while no answer is kept, and for a reminder kept without it."""


@dataclass(frozen=True)
class Selected:
    """What the reminders kept for a household day come to for the schedule."""

    window: Window
    """The evening in force for the day."""
    made: int
    """How many reminders were handed over on the day."""
    refused_at: datetime | None
    """When the newest was handed over, if it can be tried again: a scheduled reminder that
    was refused and has its hand-over time. ``None`` otherwise."""


def selected(rows: Sequence[HandOver], fallback: Window) -> Selected:
    """The evening and the facts of a household day, from the reminders kept for it, listed
    newest first.

    The evening is the one the first scheduled reminder of the day was kept with, whatever
    the zone setting is when this is asked, and ``fallback`` when none carries one. Every
    kept reminder counts as a hand-over. Only the newest can give a refusal's time, and
    only when it was scheduled, was refused and has the instant it was handed over: a
    reminder kept any other way is never the start of another try.
    """
    windows = [one.window for one in rows if one.window is not None]
    refused_at = None
    if rows and rows[0].window is not None and rows[0].answer == _REFUSED:
        refused_at = rows[0].handed_at
    return Selected(windows[-1] if windows else fallback, len(rows), refused_at)


@dataclass(frozen=True)
class Before:
    """What the process had kept for itself about the day before a tick set anything, so the
    attempt is judged under the lock by the flags it was started on, and so they can be put
    back."""

    settled: bool
    """Whether the process had settled the household day."""
    retried: bool
    """Whether the process had tried again after a refusal."""


class Attempt(Enum):
    """Which of a day's two tries an attempt is, a closed list."""

    FIRST = "first"
    """The day's first evaluation."""
    RETRY = "retry"
    """The one try after a refused reminder."""


@dataclass(frozen=True)
class Scheduled:
    """One attempt of the schedule, as the tick hands it to the send."""

    day: date
    """The household day the attempt is for."""
    window: Window
    """The evening the attempt was started in. No later reading supplies another."""
    attempt: Attempt
    """Whether it is the day's first evaluation or the try after a refusal."""
    before: Before
    """The process's flags as they were before the tick set them."""
    refused_at: datetime | None = None
    """For a retry, when the refused reminder was handed over."""

    @property
    def not_before(self) -> datetime | None:
        """The first instant a retry may be handed over: ``RETRY_WAIT_SECONDS`` after the
        refused reminder was. ``None`` for a first attempt."""
        if self.refused_at is None:
            return None
        return self.refused_at + timedelta(seconds=RETRY_WAIT_SECONDS)


@dataclass(frozen=True)
class Unhanded:
    """A scheduled attempt that kept nothing and handed nothing over, with the answer of
    ``step`` that ended it."""

    step: Step
    """``WINDOW_MISSED``, ``DONE``, ``HANDED_OVER``, or one of ``WAIT``, ``EVALUATE`` and
    ``RETRY``, which leave the decision to a later tick."""
    unread: str | None = None
    """The name of the error's class when the attempt ended because the kept reminders
    could not be read again before anything was kept; ``None`` otherwise."""


def at_the_lock(
    scheduled: Scheduled, instant: datetime, day: date, rows: Sequence[HandOver]
) -> Step | None:
    """Whether ``scheduled`` goes on under the decision lock: ``None`` when it does,
    otherwise the answer it ends with.

    ``instant`` and ``day`` are a fresh reading and ``rows`` the reminders kept for the
    attempt's day, read again, newest first. The first rule that fits decides:

    1. a day before the attempt's: ``WAIT``. A day after it: ``WINDOW_MISSED`` for a first
       attempt of a process that had not settled the day and with nothing handed over,
       ``DONE`` otherwise, even while the attempt's evening is open;
    2. a retry that finds one refused reminder with another hand-over time or another
       evening than it was started on: ``WAIT``, before any evening is asked, so a close
       that belongs to replaced facts settles nothing;
    3. ``step`` on ``instant``, with the flags the attempt was started on, the kept
       reminders as read here and their evening: ``None`` when it answers ``EVALUATE``
       for a first attempt or ``RETRY`` for a retry, and its answer otherwise. An attempt
       is never switched to the other kind.
    """
    retry = scheduled.attempt is Attempt.RETRY
    if day < scheduled.day:
        return Step.WAIT
    if day > scheduled.day:
        missed = not retry and not scheduled.before.settled and not rows
        return Step.WINDOW_MISSED if missed else Step.DONE
    chosen = selected(rows, scheduled.window)
    if retry and chosen.made == 1 and chosen.refused_at is not None:
        same = chosen.refused_at == scheduled.refused_at and chosen.window == scheduled.window
        if not same:
            return Step.WAIT
    found = step(
        instant,
        DayFacts(
            feature_on=True,
            launch=HOUSEHOLD,
            days_off=DaysOff(),
            evaluated_today=scheduled.before.settled,
            hand_overs_today=chosen.made,
            last_refusal=chosen.refused_at,
            retried_today=scheduled.before.retried,
            day=scheduled.day,
            window=chosen.window,
        ),
    )
    return None if found is (Step.RETRY if retry else Step.EVALUATE) else found


def at_the_call(scheduled: Scheduled, instant: datetime, day: date) -> Step | None:
    """Whether the transport may be called for ``scheduled`` at the last reading before the
    call: ``None`` when it may, otherwise why it is not called.

    The close is asked before any wait. A day after the attempt's, and an instant at the
    evening's close or after it: ``WINDOW_MISSED`` for a first attempt, ``DONE`` for a
    retry. A day before the attempt's, an instant before the evening opens, and for a
    retry an instant before ``not_before``: ``WAIT``.
    """
    closed = Step.DONE if scheduled.attempt is Attempt.RETRY else Step.WINDOW_MISSED
    if day != scheduled.day:
        return Step.WAIT if day < scheduled.day else closed
    if instant >= scheduled.window.closes_at:
        return closed
    not_before = scheduled.not_before
    if instant < scheduled.window.opens_at or (not_before is not None and instant < not_before):
        return Step.WAIT
    return None


def held_seconds(window: Window, instant: datetime) -> int:
    """How long a push service is asked to hold a scheduled reminder handed over at
    ``instant``: the whole seconds from then to the evening's expiry, rounded down."""
    return (window.expires_at - instant) // timedelta(seconds=1)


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


SUSPENDED: Final = "suspended"
"""The recovery kind of a start that committed a suspension of reminders."""
ON_RECORD: Final = "on record"
"""The recovery kind of a start that suspended nothing and found an earlier suspension
kept."""
NONE_ON_RECORD: Final = "none on record"
"""The recovery kind of a start that suspended nothing and found none kept."""
NOT_COMPLETED: Final = "not completed"
"""The recovery kind of a start whose recovery failed and did not commit."""
OUTCOME_UNKNOWN: Final = "outcome unknown"
"""The recovery kind of a start that could not establish whether its recovery committed."""
START_REFUSED: Final = "start refused"
"""The recovery kind of a start refused before any recovery began."""
MARK_NOT_REPAIRED: Final = "mark not repaired"
"""The recovery kind of a start that went on with its mark file behind the database."""
SUSPENSION_NOT_FLUSHED: Final = "suspension not flushed"
"""The recovery kind of a start that went on with a suspension the disk may not hold yet."""
RECOVERY_KINDS: Final = frozenset(
    {
        SUSPENDED,
        ON_RECORD,
        NONE_ON_RECORD,
        NOT_COMPLETED,
        OUTCOME_UNKNOWN,
        START_REFUSED,
        MARK_NOT_REPAIRED,
        SUSPENSION_NOT_FLUSHED,
    }
)
"""Every kind of recovery line, a closed list."""
REFUSAL_WORDS: Final = frozenset(
    {
        "mark-unsafe",
        "mark-unreadable",
        "database-missing",
        "counter-unreadable",
        "counter-exhausted",
        "name-reserved",
        "restore-waiting-on-counter",
    }
)
"""Why a start was refused, a closed list."""
RECOVERY_LABELS: Final = frozenset(
    {
        "PermissionError",
        "FileNotFoundError",
        "FileExistsError",
        "IsADirectoryError",
        "NotADirectoryError",
        "OSError",
        "OperationalError",
        "DatabaseError",
        "CounterExhausted",
        "Error",
    }
)
"""What a recovery line says of an error, a closed list: never the error's own words."""

_EVENT: Final = re.compile(r"[0-9a-f]{32}")


def recovery_line(kind: str, day: date | None = None, detail: str | None = None) -> str:
    """One line whole about a start's check-in recovery, in a family apart from the
    evening's outcome lines.

    ``suspended`` and ``on record`` take the household day and an event identifier of 32
    lowercase hexadecimal digits. ``none on record`` takes neither. ``not completed`` and
    ``outcome unknown`` take a label from ``RECOVERY_LABELS`` and ``start refused`` a
    word from ``REFUSAL_WORDS``, each with the day when one was read and without it
    otherwise. ``mark not repaired`` and ``suspension not flushed`` take a label and no
    day. Anything else raises ``ValueError`` in words that repeat nothing it was given.
    """
    if kind in (SUSPENDED, ON_RECORD):
        fits = day is not None and detail is not None and _EVENT.fullmatch(detail) is not None
        joined = " "
    elif kind == NONE_ON_RECORD:
        fits = day is None and detail is None
        joined = ""
    elif kind in (NOT_COMPLETED, OUTCOME_UNKNOWN):
        fits = detail in RECOVERY_LABELS
        joined = ": "
    elif kind == START_REFUSED:
        fits = detail in REFUSAL_WORDS
        joined = ": "
    else:
        without_day = kind in (MARK_NOT_REPAIRED, SUSPENSION_NOT_FLUSHED) and day is None
        fits = without_day and detail in RECOVERY_LABELS
        joined = ": "
    if not fits:
        msg = "a recovery line takes a kind, a day and words from its closed lists"
        raise ValueError(msg)
    dated = "" if day is None else f" {day.isoformat()}"
    return f"check-in recovery{dated}: {kind}{joined}{detail or ''}"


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

    What the process keeps for itself, that it settled the day, that it tried again and
    that nothing more can be due, starts false and is cleared on each new household day.
    The reminders kept for the day, the evening the first of them was kept with and
    whether the last was refused are read from the store at every tick of a school day,
    before the evening is asked about at all, so a restart forgets none of it and an
    evening kept under another zone setting stays the evening in force. With the
    check-in off, on any start but the household's own, on a weekend and on a day off,
    a tick reads nothing, evaluates nothing and hands nothing over.

    A tick reads the clock, reads the kept reminders, reads the clock again and asks
    ``step`` on that second reading, so a tick that began before the close and read
    across it evaluates nothing. An attempt is handed on with the day, the evening and
    the flags as they were before the tick set them; one that comes back having kept
    nothing either ends the day for this process or has its flags put back, so a later
    tick starts it again. The reads go on while a first reminder was refused and its
    one try is still possible, and stop for the day only when ``step`` finds nothing
    more can be due.

    Nothing is evaluated without a read of the kept reminders that succeeded. A read
    that fails is said once a household day, changes no flag and is tried again at each
    tick until it succeeds or the day changes, and no missed window is said for a day
    whose kept reminders were not read.
    """

    def __init__(
        self,
        *,
        feature_on: bool,
        launch: str | None,
        days_off: DaysOff,
        read: Callable[[], Reading],
        rows: Callable[[Reading], Awaitable[Sequence[HandOver]]],
        evaluate: Callable[[Scheduled], Awaitable[Evaluated | Unhanded]],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """``read`` reads the real clock once and gives the reading. ``rows`` reads the
        reminders kept for a reading's household day, newest first, and ``evaluate``
        carries out one attempt: it evaluates the day's reminder and hands it over when
        its rule says so, or says why it kept nothing. ``sleep`` waits between ticks; a
        test hands in its own."""
        self._feature_on = feature_on
        self._launch = launch
        self._days_off = days_off
        self._read = read
        self._rows = rows
        self._evaluate = evaluate
        self._sleep = sleep
        self._day: date | None = None
        self._settled = False
        self._retried = False
        self._ended = False
        self._said = False
        self._unread = False
        self._no_clock = False

    def _facts(self, day: date, chosen: Selected) -> DayFacts:
        """The facts of this tick for ``day``, with what its kept reminders come to."""
        return DayFacts(
            feature_on=self._feature_on,
            launch=self._launch,
            days_off=self._days_off,
            evaluated_today=self._settled,
            hand_overs_today=chosen.made,
            last_refusal=chosen.refused_at,
            retried_today=self._retried,
            day=day,
            window=chosen.window,
        )

    async def tick(self) -> None:
        """Do what the rule says at this instant. An ordinary error raised on the way is
        logged as ``failed`` with the name of its class alone, and is not raised.

        A clock that cannot be read ends the tick with one such line, under the last day
        this process read, or under none before it read any; while the clock stays
        unread the line is not written again."""
        try:
            reading = self._read()
        except Exception as error:
            if not self._no_clock:
                self._no_clock = True
                known = "" if self._day is None else f" {self._day.isoformat()}"
                line = f"check-in reminder{known}: {_failed(error)}"
                logger.warning(line)
            return
        self._no_clock = False
        if reading.day != self._day:
            self._day, self._settled, self._retried, self._ended = reading.day, False, False, False
            self._said, self._unread = False, False
        try:
            await self._act(reading)
        except Exception as error:
            logger.warning(outcome_line(reading.day, _failed(error)))

    def _say_unread(self, day: date, name: str) -> None:
        """Say once a household day that the kept reminders could not be read, by the
        name of the error's class alone."""
        if not self._unread:
            self._unread = True
            logger.warning(outcome_line(day, f"failed: {name}"))

    def _end(self, day: date, found: Step, before: Before, unread: str | None = None) -> None:
        """What follows an answer that evaluates nothing: a missed window and a reminder
        handed over before this process started are said and settle the day; ``DONE``
        settles it; each of the three ends the reads for the day. Any other answer
        leaves the decision to a later tick, with the flags as ``before`` has them."""
        if found in (Step.WINDOW_MISSED, Step.HANDED_OVER, Step.DONE):
            self._settled = self._ended = True
            if found is Step.WINDOW_MISSED:
                logger.warning(outcome_line(day, found.value))
            elif found is Step.HANDED_OVER:
                logger.warning(outcome_line(day, _NOT_SENT[_ALREADY_REMINDED]))
            return
        self._settled, self._retried = before.settled, before.retried
        if unread is not None:
            self._say_unread(day, unread)

    async def _act(self, reading: Reading) -> None:
        """One tick's work, for a day whose flags are current."""
        day = reading.day
        # Asked first with nothing kept, for the answers that need no read of the store
        # and cannot hide a kept reminder: a start that is held and a day with nothing
        # due.
        first = step(reading.instant, self._facts(day, Selected(reading.window, 0, None)))
        if first in (Step.WEEKEND, Step.DAY_OFF):
            if not self._said:
                self._said = True
                logger.warning(outcome_line(day, first.value))
            return
        if first in (Step.OFF, Step.HELD) or self._ended:
            return
        before = Before(self._settled, self._retried)
        try:
            rows = await self._rows(reading)
        except Exception as error:
            self._say_unread(day, type(error).__name__)
            return
        # Asked on the time as it is after the read, which may have waited: a tick that
        # began before the close and reads across it evaluates nothing.
        after = self._read()
        if after.day != day:
            # The day turned while the kept reminders were read. A first evaluation that
            # was still due is past its evening; anything else is left as it is.
            if after.day > day and not rows and not self._settled:
                self._end(day, Step.WINDOW_MISSED, before)
            return
        chosen = selected(rows, reading.window)
        found = step(after.instant, self._facts(day, chosen))
        if found is not Step.EVALUATE and found is not Step.RETRY:
            self._end(day, found, before)
            return
        retry = found is Step.RETRY
        # Settled before the evaluation, so one that fails is not asked for again.
        self._settled = True
        self._retried = self._retried or retry
        came = await self._evaluate(
            Scheduled(
                day,
                chosen.window,
                Attempt.RETRY if retry else Attempt.FIRST,
                before,
                chosen.refused_at if retry else None,
            )
        )
        if isinstance(came, Unhanded):
            self._end(day, came.step, before, came.unread)
        else:
            logger.warning(outcome_line(day, outcome_of(came)))

    async def run(self) -> None:
        """Tick at once, then every ``TICK_SECONDS``, until the task is stopped."""
        while True:
            await self.tick()
            await self._sleep(TICK_SECONDS)
