# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The rules of the daily homework check-in: what is on today's list, when an item is
settled, what a review press may acknowledge, and the sentences the pages say.

Everything here is worked out from one reading of the record, the household's day, and
plain values handed in. Nothing here reads a store, a request or a clock, so the page, the
status answer, the review press and a reminder all decide by the same functions.

Today's list is the planning week from today plus any earlier work she chose for today's
plan, so chosen work she finishes today stays on the list as done. An item is settled when
her standing update is Done, or the report whose words stand is dated today, or today's
review acknowledged the report that stands. An acknowledgment counts exactly while the
report it named still stands, and an item whose updates cannot be read is never settled.
Saturday and Sunday have no check-in.
"""

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

from blossom.clock import spoken_day
from blossom.noticing import Everything, planning_week
from blossom.stores.project_state import DONE, Assignment

SEND: Final = "send"
"""The reminder decision that sends: a school day, a device, something open, nothing sent."""
NO_DEVICE: Final = "no_device"
"""The reminder decision for a day with no device enrolled."""
WEEKEND: Final = "weekend"
"""The reminder decision for a Saturday or a Sunday."""
UP_TO_DATE: Final = "up_to_date"
"""The reminder decision for a day with nothing open."""
COMPLETED: Final = "completed"
"""The reminder decision for a day whose check-in is completed."""
ALREADY_REMINDED: Final = "already_reminded"
"""The reminder decision for a day a reminder was sent on."""

SETTLED_DONE: Final = "done"
"""How a row is settled when her standing update is Done."""
SETTLED_UPDATED: Final = "updated"
"""How a row is settled when the report whose words stand is dated today."""
SETTLED_REVIEWED: Final = "reviewed"
"""How a row is settled when today's review acknowledged the report that stands."""

STALE_YESTERDAY: Final = "yesterday"
"""A review form drawn the day before today."""
STALE_EARLIER: Final = "earlier"
"""A review form drawn on any other day that is not today."""

SCHOOL_DAYS: Final = 5
"""Monday to Friday: the weekdays, counted from Monday, that have a check-in."""
WEEKDAY_NAMED: Final = timedelta(days=6)
"""How far back an update is said by its weekday; an older one is said by its date."""
SEEN_LENGTH: Final = 16
"""How many hex characters of a row's digest a form carries."""

NO_DUE_DATE: Final = "No due date"
DUE_TODAY: Final = "Due today"
DUE_TOMORROW: Final = "Due tomorrow"
DUE_ON: Final = "Due {day}"
WAS_DUE: Final = "Was due {day}"
NO_UPDATE: Final = "No update yet."
"""The update line of work she has said nothing about."""
UNREADABLE: Final = "Your updates on this can't be read right now."
"""The update line of work whose updates cannot be read."""
UPDATE_FROM: Final = "{status}, from {day}."
"""The update line of work she has reported: what she said and the day she said it."""
STATUS_WORDS: Final = {"done": "Done", "not_yet": "Not yet"}
"""Her two statuses as a row says them."""
FROM_TODAY: Final = "today"

FOLDED: Final = "Today's check-in: {count} to look at."
"""The folded line while something is open."""
FOLDED_DONE: Final = "Today's check-in: done."
"""The folded line once nothing is open and she updated or reviewed something today."""
FOLDED_NOTHING: Final = "Today's check-in: nothing to look at."
"""The folded line for a day with nothing open and nothing updated or reviewed by her."""
ADDED_SINCE: Final = "{count} added since your check-in."
"""Said after the folded line for open items that came onto the list after completion."""
CHANGED_SINCE: Final = "{count} changed since your check-in."
"""Said after the folded line for items on the list at completion that are open again."""
DONE_LINE: Final = "Check-in done for today. You updated {updated} and reviewed {reviewed}."
STALE_LINES: Final = {
    STALE_YESTERDAY: "That page was from yesterday. Here is today's check-in.",
    STALE_EARLIER: "That page was from an earlier day. Here is today's check-in.",
}
"""What a review press from a page of another day is answered with."""
CHANGED_WHILE: Final = "{count} changed while you were looking."
ADDED_WHILE_ONE: Final = "1 was added while you were looking."
ADDED_WHILE: Final = "{count} were added while you were looking."
STILL_OPEN: Final = "Your check-in is still open."
"""Said where an update or a review could not be saved."""


@dataclass(frozen=True)
class Row:
    """One assignment on today's check-in, with what stands about it."""

    assignment: Assignment
    head_id: str | None
    """The id of the last event in her chain: what her update form expects to follow."""
    standing_id: str | None
    """The id of the report whose words stand, which a review acknowledges; ``None`` when
    nothing stands."""
    status: str | None
    """What stands: ``done``, ``not_yet``, or ``None`` for no report."""
    note: str | None
    """The note that stands with her report, if any."""
    reported_on: date | None
    """The day of the report whose words stand."""
    unreadable: bool
    """Whether her updates on it cannot be read. Such a row is open and stays open."""
    settled: str | None
    """``done``, ``updated`` or ``reviewed``, or ``None`` for a row still open."""
    today: bool
    """Whether the report whose words stand is dated today, however the row is settled."""


@dataclass(frozen=True)
class CheckIn:
    """Today's check-in at one reading of the record."""

    day: date
    school_day: bool
    """Whether the day has a check-in at all: Monday to Friday."""
    rows: tuple[Row, ...]
    """Every assignment on today's list, in the list's order; none on a weekend."""

    @property
    def open(self) -> tuple[Row, ...]:
        """The rows not settled, in the list's order."""
        return tuple(row for row in self.rows if row.settled is None)

    @property
    def updated(self) -> int:
        """How many rows are settled by a report of hers dated today, a Done among them."""
        return sum(1 for row in self.rows if row.settled is not None and row.today)

    @property
    def reviewed(self) -> int:
        """How many rows are settled by today's review alone."""
        return sum(1 for row in self.rows if row.settled == SETTLED_REVIEWED)

    @property
    def listed(self) -> frozenset[str]:
        """The ids of the assignments on the list."""
        return frozenset(row.assignment.assignment_id for row in self.rows)


@dataclass(frozen=True)
class RowWords:
    """The three lines a row shows, and a digest of them."""

    title: str
    """The class and the title: ``Math: Fractions sheet``."""
    due: str
    """When the record says it is due."""
    update: str
    """Her update as it stands."""
    seen: str
    """A short digest of the three lines, carried by the review form, so a row whose words
    changed since the page was drawn is told from the row she read."""


@dataclass(frozen=True)
class Reviewed:
    """What one review press comes to, before anything is written."""

    stale: str | None
    """``None`` for a form drawn today; ``yesterday`` or ``earlier`` for one that was not,
    which acknowledges nothing."""
    acknowledge: tuple[tuple[str, str | None], ...] = ()
    """The rows to acknowledge: each assignment's id and the id of the report that stands."""
    changed: tuple[str, ...] = ()
    """The assignments the form showed that are open and differ from what it showed."""
    added: tuple[str, ...] = ()
    """The open assignments the form did not show."""


def is_school_day(day: date) -> bool:
    """Whether ``day`` has a check-in: Monday to Friday."""
    return day.weekday() < SCHOOL_DAYS


def todays_list(everything: Everything, today: date) -> list[Assignment]:
    """The assignments on today's check-in: the planning week from today, then any earlier
    work she chose for today's plan that is on record and not already there, in the
    record's order."""
    listed = list(planning_week(everything, today).assignments)
    there = {item.assignment_id for item in listed}
    chosen = everything.catch_up.get(today, frozenset())
    listed.extend(
        item
        for item in everything.assignments
        if item.assignment_id in chosen and item.assignment_id not in there
    )
    return listed


def todays_check_in(
    everything: Everything, today: date, acknowledged: Iterable[tuple[str, str | None]]
) -> CheckIn:
    """Today's check-in from one reading of the record and today's acknowledgments, each an
    assignment's id and the id of the report that stood, ``None`` for never reported."""
    if not is_school_day(today):
        return CheckIn(day=today, school_day=False, rows=())
    kept = frozenset(acknowledged)
    rows = []
    for item in todays_list(everything, today):
        status = everything.statuses[item.assignment_id]
        standing_id = None if status.asserted is None else status.asserted.report_id
        dated_today = status.reported_on == today
        settled: str | None = None
        if status.updates_unavailable:
            settled = None
        elif status.status == DONE:
            settled = SETTLED_DONE
        elif dated_today:
            settled = SETTLED_UPDATED
        elif (item.assignment_id, standing_id) in kept:
            settled = SETTLED_REVIEWED
        rows.append(
            Row(
                assignment=item,
                head_id=None if status.head is None else status.head.report_id,
                standing_id=standing_id,
                status=status.status,
                note=status.note,
                reported_on=status.reported_on,
                unreadable=status.updates_unavailable,
                settled=settled,
                today=dated_today and not status.updates_unavailable,
            )
        )
    return CheckIn(day=today, school_day=True, rows=tuple(rows))


def due_words(due: date | None, today: date) -> str:
    """The due line of a row, from the record's own date."""
    if due is None:
        return NO_DUE_DATE
    if due == today:
        return DUE_TODAY
    if due == today + timedelta(days=1):
        return DUE_TOMORROW
    return (DUE_ON if due > today else WAS_DUE).format(day=spoken_day(due, today))


def update_words(row: Row, today: date) -> str:
    """The update line of a row: what she said and the day she said it, by its weekday
    within the last six days and by its date before that."""
    if row.unreadable:
        return UNREADABLE
    if row.status is None or row.reported_on is None:
        return NO_UPDATE
    said = row.reported_on
    if said == today:
        day = FROM_TODAY
    elif today - WEEKDAY_NAMED <= said < today:
        day = f"{said:%A}"
    else:
        day = f"{said:%B} {said.day}"
    return UPDATE_FROM.format(status=STATUS_WORDS[row.status], day=day)


def row_words(row: Row, today: date) -> RowWords:
    """The three lines a row shows on ``today``, and the digest of them a form carries."""
    title = f"{row.assignment.course}: {row.assignment.title}"
    due = due_words(row.assignment.due_date, today)
    update = update_words(row, today)
    digest = hashlib.sha256("\n".join((title, due, update)).encode("utf-8")).hexdigest()
    return RowWords(title=title, due=due, update=update, seen=digest[:SEEN_LENGTH])


def reviewed_rows(
    check_in: CheckIn,
    *,
    form_day: date,
    today: date,
    shown: Sequence[tuple[str, str | None, str]],
) -> Reviewed:
    """What a review press acknowledges. ``shown`` is what the form carried for each row:
    the assignment's id, the id of the report that stood, and the row's digest.

    A form drawn on another day acknowledges nothing. Otherwise a row is acknowledged only
    when it is open, the form showed it, and the report that stands and the row's words are
    the ones the form showed. A shown row that is open but differs is ``changed``; an open
    row the form did not show is ``added``. A shown row that is settled or off the list is
    left alone, a row shown twice counts once by its first showing, and a row whose updates
    cannot be read is never acknowledged.
    """
    if form_day != today:
        yesterday = form_day == today - timedelta(days=1)
        return Reviewed(stale=STALE_YESTERDAY if yesterday else STALE_EARLIER)
    first: dict[str, tuple[str | None, str]] = {}
    for name, standing_id, seen in shown:
        first.setdefault(name, (standing_id, seen))
    acknowledge: list[tuple[str, str | None]] = []
    changed: list[str] = []
    added: list[str] = []
    for row in check_in.open:
        name = row.assignment.assignment_id
        if row.unreadable:
            continue
        if name not in first:
            added.append(name)
        elif first[name] == (row.standing_id, row_words(row, today).seen):
            acknowledge.append((name, row.standing_id))
        else:
            changed.append(name)
    return Reviewed(
        stale=None, acknowledge=tuple(acknowledge), changed=tuple(changed), added=tuple(added)
    )


def completes(check_in: CheckIn, *, enrolled: bool, already_completed: bool) -> bool:
    """Whether this evaluation is the one that completes the day: a school day, a device
    enrolled, not completed before, nothing open, and at least one item updated or reviewed
    today. A day whose list had nothing for her to do is up to date, not completed."""
    return (
        check_in.school_day
        and enrolled
        and not already_completed
        and not check_in.open
        and check_in.updated + check_in.reviewed >= 1
    )


def since_completion(
    check_in: CheckIn, listed_at_completion: frozenset[str] | None
) -> tuple[int, int]:
    """How many open items came onto the list after the day was completed, and how many
    that were on it then are open again; zeros for a day not completed."""
    if listed_at_completion is None:
        return 0, 0
    still = sum(1 for row in check_in.open if row.assignment.assignment_id in listed_at_completion)
    return len(check_in.open) - still, still


def badge(check_in: CheckIn, *, enrolled: bool, reminded: bool, completed: bool) -> int:
    """The app badge: 1 only when a device is enrolled, a reminder was sent today, something
    is open and the day is not completed; otherwise 0."""
    return int(enrolled and reminded and bool(check_in.open) and not completed)


def reminder_decision(check_in: CheckIn, *, enrolled: bool, reminded: bool, completed: bool) -> str:
    """Whether today's reminder is sent, or the first reason it is not."""
    if not enrolled:
        return NO_DEVICE
    if not check_in.school_day:
        return WEEKEND
    if completed:
        return COMPLETED
    if reminded:
        return ALREADY_REMINDED
    if not check_in.open:
        return UP_TO_DATE
    return SEND


def folded_line(
    check_in: CheckIn, *, completed: bool, listed_at_completion: frozenset[str] | None = None
) -> str:
    """The one line an ordinary visit shows for today's check-in."""
    if completed:
        added, changed = since_completion(check_in, listed_at_completion)
        said = [FOLDED_DONE]
        if added:
            said.append(ADDED_SINCE.format(count=added))
        if changed:
            said.append(CHANGED_SINCE.format(count=changed))
        return " ".join(said)
    if check_in.open:
        return FOLDED.format(count=len(check_in.open))
    if check_in.updated + check_in.reviewed >= 1:
        return FOLDED_DONE
    return FOLDED_NOTHING


def done_line(updated: int, reviewed: int) -> str:
    """What the unfolded check-in says once nothing is open."""
    return DONE_LINE.format(updated=updated, reviewed=reviewed)


def stale_line(stale: str) -> str:
    """What a review press from a page of another day is answered with."""
    return STALE_LINES[stale]


def changed_line(count: int) -> str:
    """What a review says about rows that changed after the page was drawn."""
    return CHANGED_WHILE.format(count=count)


def added_line(count: int) -> str:
    """What a review says about rows that came onto the list after the page was drawn."""
    return ADDED_WHILE_ONE if count == 1 else ADDED_WHILE.format(count=count)
