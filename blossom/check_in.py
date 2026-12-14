# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The rules of the daily homework check-in: what is on today's list and which rule put it
there, what a row shows, what a card of the update page says, which of a card's two
answers are hers and how they are drawn over a row, how a page is compared with the
record, and when a reminder is sent.

Everything here is worked out from one reading of the record, the household's day, and
plain values handed in. Nothing here reads a store, a request or a clock, so a page, a Save
and a reminder all decide by the same functions.

Today's list is every assignment on record that one of three rules lists, in the record's
order. The first rule lists work in the planning week from today, or earlier work she chose
for today's plan, that is not Done. The second lists anything that stands at still to turn
in, of any age. The third lists work that is Done with no turn-in report, or with not sure,
through the next school day after the day of the Done report. Only the first two rules can
cause a reminder. Work whose updates or hand-in record cannot be read is on no list and is
named apart. Saturday and Sunday have no check-in.
"""

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Final

from blossom.clock import spoken_day
from blossom.grades.wording import spelled
from blossom.hand_in import NEEDS_HAND_IN, NOT_REQUIRED, TURNED_IN, UNKNOWN
from blossom.noticing import Everything, planning_week
from blossom.stores.project_state import DONE, NOT_YET, Assignment

SEND: Final = "send"
"""The reminder decision that sends: a school day, a device, a check-in pending with a row
that can cause a reminder, and nothing sent."""
NO_DEVICE: Final = "no_device"
"""The reminder decision for a day with no device enrolled."""
WEEKEND: Final = "weekend"
"""The reminder decision for a Saturday or a Sunday."""
UP_TO_DATE: Final = "up_to_date"
"""The reminder decision for a day with no row that can cause a reminder."""
CHECKED_IN: Final = "checked_in"
"""The reminder decision for a day she has checked in on."""
ALREADY_REMINDED: Final = "already_reminded"
"""The reminder decision for a day a reminder was sent on."""

IN_THE_PLAN: Final = "plan"
"""The rule that lists work in today's plan that is not Done."""
STILL_TO_TURN_IN: Final = "turn_in"
"""The rule that lists work standing at still to turn in, of any age."""
FINISHED: Final = "finished"
"""The rule that lists work Done with no turn-in report, or with not sure, through the next
school day after the Done report."""
REMINDING: Final = frozenset({IN_THE_PLAN, STILL_TO_TURN_IN})
"""The rules whose rows can cause a reminder."""

UNTOUCHED: Final = "untouched"
"""Why a Save is refused for a card that says nothing."""
TWO_FINISHED: Final = "two_finished"
"""Why a Save is refused for a card that says finished and not finished."""
TWO_TURN_INS: Final = "two_turn_ins"
"""Why a Save is refused for a card with two different turn-in answers that both count."""

HAND_IN_STATES: Final = (TURNED_IN, NEEDS_HAND_IN, NOT_REQUIRED, UNKNOWN)
"""The four turn-in answers a card may carry."""
WORK_STATES: Final = (DONE, NOT_YET)
"""The two answers about the work a card may carry."""
SCHOOL_DAYS: Final = 5
"""Monday to Friday: the weekdays, counted from Monday, that have a check-in."""
SEEN_LENGTH: Final = 32
"""How many hex characters of a row's digest a form carries."""
WORDS_UP_TO: Final = 12
"""The largest count said as a word; a larger one is said in digits."""

NO_DUE_DATE: Final = "No due date"
DUE_TODAY: Final = "Due today"
DUE_TOMORROW: Final = "Due tomorrow"
DUE_ON: Final = "Due {day}"
WAS_DUE: Final = "Was due {day}"
NO_UPDATE: Final = "No update yet"
"""The work status of work she has said nothing about."""
WORK_WORDS: Final = {DONE: "Done", NOT_YET: "Not yet"}
"""Her two work statuses as a row says them."""
HAND_IN_WORDS: Final = {
    TURNED_IN: "Turned in",
    NEEDS_HAND_IN: "Still to turn in",
    NOT_REQUIRED: "Nothing to turn in",
    UNKNOWN: "Not sure",
}
"""Her four turn-in statuses as a row says them."""


@dataclass(frozen=True)
class Row:
    """One assignment as a check-in reads it, with what stands on both of her chains."""

    assignment: Assignment
    rule: str | None
    """The rule that put it on today's list, or ``None`` for work that is off the list."""
    work: str | None
    """What stands about the work: ``done``, ``not_yet``, or ``None`` for no report."""
    work_head: str | None
    """The id of the last event in her work chain, or ``None`` when it has none."""
    note: str | None
    """The note that stands with her work report, if any."""
    hand_in: str | None
    """The turn-in state that stands, one of the four, or ``None`` for no report."""
    hand_in_head: str | None
    """The id of the last event in her hand-in chain, or ``None`` when it has none."""
    next_step: str | None
    """The next step that stands with still to turn in, if any."""

    @property
    def assignment_id(self) -> str:
        """The assignment's id."""
        return self.assignment.assignment_id

    @property
    def reminds(self) -> bool:
        """Whether the row can cause a reminder: only the first two rules' rows can."""
        return self.rule in REMINDING


@dataclass(frozen=True)
class CheckIn:
    """Today's check-in at one reading of the record."""

    day: date
    school_day: bool
    """Whether the day has a check-in at all: Monday to Friday."""
    rows: tuple[Row, ...]
    """Every readable assignment on today's list, in the record's order; none on a weekend."""
    unreadable: tuple[Assignment, ...] = ()
    """The work left out because her updates or her hand-in record cannot be read."""

    @property
    def listed(self) -> frozenset[str]:
        """The ids of the assignments on the list."""
        return frozenset(row.assignment_id for row in self.rows)

    @property
    def reminds(self) -> bool:
        """Whether any row on the list can cause a reminder."""
        return any(row.reminds for row in self.rows)


@dataclass(frozen=True)
class RowWords:
    """The five things a row shows, and a digest of them."""

    title: str
    course: str
    """The class."""
    due: str
    """When the record says it is due."""
    work: str
    """The work status: Done, Not yet, or No update yet."""
    hand_in: str | None
    """The turn-in status, or ``None`` when she has reported none."""
    seen: str
    """A digest of all five, carried by a form, so a row whose words changed since the page
    was drawn is told from the row she read."""


@dataclass(frozen=True)
class CardInputs:
    """What one card of the update page carried, each input apart."""

    drawn: bool
    """The mark that the card was drawn, so an empty square on a saved Done is an untick."""
    finished: bool
    """The square: "I finished this"."""
    not_finished: bool
    """The "Not finished yet" answer, inside More."""
    quick: str | None
    """The turn-in answer under the square, or ``None`` for none."""
    more: str | None
    """The turn-in answer given inside More, or ``None`` for none."""
    next_step: str | None = None
    """The next step typed beside a still to turn in answer, if any."""


@dataclass(frozen=True)
class Untouched:
    """A card that says nothing: every answer is absent, dropped, or what is saved already."""


@dataclass(frozen=True)
class Intent:
    """What a card asks to be written: at most one report on each chain."""

    work: str | None
    """``done`` or ``not_yet`` for a work report, or ``None`` for none."""
    hand_in: str | None
    """One of the four states for a hand-in report, or ``None`` for none."""
    next_step: str | None
    """The next step that goes with a still to turn in report, if any."""


@dataclass(frozen=True)
class Refused:
    """A card that contradicts itself, which refuses the whole Save."""

    reason: str
    """``two_finished`` or ``two_turn_ins``."""


@dataclass(frozen=True)
class Answers:
    """Her two answers on one card, each a statement of its own. A part she has not
    answered, or has put back to what is saved, is not hers."""

    work: str | None = None
    """``done`` or ``not_yet``, or ``None`` when the work part is not hers."""
    hand_in: str | None = None
    """One of the four turn-in states, or ``None`` when the turn-in part is not hers."""

    @property
    def any(self) -> bool:
        """Whether either part is hers."""
        return self.work is not None or self.hand_in is not None


@dataclass(frozen=True)
class ShownRow:
    """What a page carries for one row: its id, both chains' heads, and the words' digest."""

    assignment_id: str
    work_head: str | None
    hand_in_head: str | None
    seen: str


@dataclass(frozen=True)
class Page:
    """What a page carried about the record it was drawn from."""

    day: date
    """The household day the page was drawn on."""
    version: int
    """The day's check-in version when the page was drawn."""
    rows: tuple[ShownRow, ...]
    """Every row of the list the page showed."""
    picked: tuple[str, ...] = ()
    """The ids she picked, on the list or off it."""
    off_list: tuple[ShownRow, ...] = ()
    """Each picked row that was not on the list."""


@dataclass(frozen=True)
class Difference:
    """What differs between a page and the record, by row."""

    day: bool = False
    """Whether the page was drawn on another day; no row is compared then."""
    version: bool = False
    """Whether the day's check-in version moved since the page was drawn."""
    changed: tuple[str, ...] = ()
    """The rows whose heads or words are not the ones the page showed."""
    new: tuple[str, ...] = ()
    """The rows on the list that the page did not show as on it."""
    gone: tuple[str, ...] = ()
    """The rows the page showed that are on no list, or cannot be read."""

    @property
    def same(self) -> bool:
        """Whether nothing differs: the page is of this day, this version and this record."""
        return not (self.day or self.version or self.changed or self.new or self.gone)


def is_school_day(day: date) -> bool:
    """Whether ``day`` has a check-in: Monday to Friday."""
    return day.weekday() < SCHOOL_DAYS


def next_school_day(day: date) -> date:
    """The first Monday to Friday after ``day``. There is no holiday list."""
    following = day + timedelta(days=1)
    while not is_school_day(following):
        following += timedelta(days=1)
    return following


def todays_list(everything: Everything, today: date) -> list[Assignment]:
    """The assignments in today's plan: the planning week from today, then any earlier work
    she chose for today's plan that is on record and not already there."""
    listed = list(planning_week(everything, today).assignments)
    there = {item.assignment_id for item in listed}
    chosen = everything.catch_up.get(today, frozenset())
    listed.extend(
        item
        for item in everything.assignments
        if item.assignment_id in chosen and item.assignment_id not in there
    )
    return listed


def _readable(everything: Everything, assignment_id: str) -> bool:
    """Whether both of her chains under the assignment can be read."""
    status = everything.statuses.get(assignment_id)
    return (
        status is not None
        and not status.updates_unavailable
        and assignment_id not in everything.hand_ins_unavailable
        and assignment_id in everything.hand_ins
    )


def _rule(row: Row, planned: bool, reported_on: date | None, today: date) -> str | None:
    """The first of the three rules that lists a readable row, or ``None`` for none."""
    if planned and row.work != DONE:
        return IN_THE_PLAN
    if row.hand_in == NEEDS_HAND_IN:
        return STILL_TO_TURN_IN
    if (
        row.work == DONE
        and row.hand_in in (None, UNKNOWN)
        and reported_on is not None
        and today <= next_school_day(reported_on)
    ):
        return FINISHED
    return None


def _row(everything: Everything, item: Assignment, planned: bool, today: date) -> Row:
    """The row of a readable assignment, with the rule that lists it today, if one does."""
    status = everything.statuses[item.assignment_id]
    hand_in = everything.hand_ins[item.assignment_id]
    bare = Row(
        assignment=item,
        rule=None,
        work=status.status,
        work_head=None if status.head is None else status.head.report_id,
        note=status.note,
        hand_in=hand_in.state,
        hand_in_head=None if hand_in.head is None else hand_in.head.event_id,
        next_step=hand_in.next_action,
    )
    if not is_school_day(today):
        return bare
    return replace(bare, rule=_rule(bare, planned, status.reported_on, today))


def _named_apart(everything: Everything, item: Assignment, planned: bool) -> bool:
    """Whether unreadable work is named under the list: work in today's plan, work whose
    hand-in record cannot be read, and work whose updates cannot be read unless its hand-in
    record says turned in or nothing to turn in, which no rule would list outside the plan."""
    name = item.assignment_id
    if planned or name in everything.hand_ins_unavailable or name not in everything.hand_ins:
        return True
    return everything.hand_ins[name].state not in (TURNED_IN, NOT_REQUIRED)


def row_of(everything: Everything, assignment_id: str, today: date) -> Row | None:
    """The row of one assignment on ``today``, on the list or off it, or ``None`` for work
    that is not on record or whose updates or hand-in record cannot be read."""
    item = next((one for one in everything.assignments if one.assignment_id == assignment_id), None)
    if item is None or not _readable(everything, assignment_id):
        return None
    planned = assignment_id in {one.assignment_id for one in todays_list(everything, today)}
    return _row(everything, item, planned, today)


def todays_check_in(everything: Everything, today: date) -> CheckIn:
    """Today's check-in from one reading of the record: the rows the three rules list, in the
    record's order, and the unreadable work named apart. A weekend has neither."""
    if not is_school_day(today):
        return CheckIn(day=today, school_day=False, rows=())
    planned = {item.assignment_id for item in todays_list(everything, today)}
    rows: list[Row] = []
    unreadable: list[Assignment] = []
    for item in everything.assignments:
        name = item.assignment_id
        if not _readable(everything, name):
            if _named_apart(everything, item, name in planned):
                unreadable.append(item)
            continue
        row = _row(everything, item, name in planned, today)
        if row.rule is not None:
            rows.append(row)
    return CheckIn(day=today, school_day=True, rows=tuple(rows), unreadable=tuple(unreadable))


def due_words(due: date | None, today: date) -> str:
    """The due words of a row, from the record's own date."""
    if due is None:
        return NO_DUE_DATE
    if due == today:
        return DUE_TODAY
    if due == today + timedelta(days=1):
        return DUE_TOMORROW
    return (DUE_ON if due > today else WAS_DUE).format(day=spoken_day(due, today))


def row_words(row: Row, today: date) -> RowWords:
    """The five things a row shows on ``today``, and the digest of them a form carries."""
    title = row.assignment.title
    course = row.assignment.course
    due = due_words(row.assignment.due_date, today)
    work = NO_UPDATE if row.work is None else WORK_WORDS[row.work]
    hand_in = None if row.hand_in is None else HAND_IN_WORDS[row.hand_in]
    shown = json.dumps([title, course, due, work, hand_in], ensure_ascii=True)
    digest = hashlib.sha256(shown.encode("utf-8")).hexdigest()
    return RowWords(
        title=title, course=course, due=due, work=work, hand_in=hand_in, seen=digest[:SEEN_LENGTH]
    )


def shown_row(row: Row, today: date) -> ShownRow:
    """What a page drawn on ``today`` carries for a row."""
    return ShownRow(
        assignment_id=row.assignment_id,
        work_head=row.work_head,
        hand_in_head=row.hand_in_head,
        seen=row_words(row, today).seen,
    )


def card_says(
    saved_work: str | None, saved_hand_in: str | None, inputs: CardInputs
) -> Untouched | Intent | Refused:
    """What one card says, from what is saved and the card's inputs, each read apart.

    An answer equal to the saved one is no answer. The square answers Done when it is ticked
    over work not saved as Done, and Not yet when a drawn card leaves it empty over a saved
    Done; "Not finished yet" answers Not yet over anything but a saved Not yet. A tick and a
    "Not finished yet" that both answer refuse the card. The quick turn-in answer counts only
    when the work is Done by this card or saved as Done, and is dropped otherwise; the answer
    inside More counts whatever the work says. Two turn-in answers that both count and differ
    refuse the card. A next step goes only with a still to turn in answer that counts. A
    turn-in answer that is none of the four states is no form of this page: ``ValueError``.
    """
    for answer in (inputs.quick, inputs.more):
        if answer is not None and answer not in HAND_IN_STATES:
            msg = "a turn-in answer is one of the four states"
            raise ValueError(msg)
    ticked = inputs.finished and saved_work != DONE
    unticked = inputs.drawn and not inputs.finished and saved_work == DONE
    not_finished = inputs.not_finished and saved_work != NOT_YET
    if ticked and not_finished:
        return Refused(TWO_FINISHED)
    work: str | None = None
    if ticked:
        work = DONE
    elif unticked or not_finished:
        work = NOT_YET
    quick = inputs.quick if inputs.quick != saved_hand_in else None
    if work != DONE and saved_work != DONE:
        quick = None
    more = inputs.more if inputs.more != saved_hand_in else None
    if quick is not None and more is not None and quick != more:
        return Refused(TWO_TURN_INS)
    hand_in = quick if quick is not None else more
    if work is None and hand_in is None:
        return Untouched()
    next_step = inputs.next_step if hand_in == NEEDS_HAND_IN else None
    return Intent(work=work, hand_in=hand_in, next_step=next_step)


def _counted(
    saved_work: str | None, saved_hand_in: str | None, inputs: CardInputs, marks: Answers
) -> Answers:
    """Her two answers on a card that does not contradict itself. A part the inputs give an
    answer for is hers with that answer. A part they give none for is hers only by its
    mark: the mark is the saved value the card was drawn over, and the input still shows
    it. The square shows Done ticked and Not yet empty, with "Not finished yet" not given.
    A turn-in answer shows inside More, or under the square where that row counts: over
    work that is Done by this card or saved as Done."""
    said = card_says(saved_work, saved_hand_in, inputs)
    work = said.work if isinstance(said, Intent) else None
    hand_in = said.hand_in if isinstance(said, Intent) else None
    if work is None and marks.work is not None and marks.work == saved_work:
        shows = inputs.finished == (marks.work == DONE) and not inputs.not_finished
        work = marks.work if shows else None
    if hand_in is None and marks.hand_in is not None and marks.hand_in == saved_hand_in:
        counts = work == DONE or saved_work == DONE
        if inputs.more == marks.hand_in or (inputs.quick == marks.hand_in and counts):
            hand_in = marks.hand_in
    return Answers(work=work, hand_in=hand_in)


def answers_read(
    saved_work: str | None, saved_hand_in: str | None, inputs: CardInputs, marks: Answers
) -> Answers | Refused:
    """Her two answers as one card's fields state them: the one reading of a form's card.

    ``saved_work`` and ``saved_hand_in`` are the saved statuses the card was drawn over, as
    its form carries them, never the record. The inputs are read by the rule of a Save,
    ``card_says``, and a part that says something is hers with that value. A part that
    says nothing is still hers when its mark in ``marks`` equals the saved value the card
    was drawn over and its input still shows it: the record had come to agree with her.
    Otherwise it is not hers: she never answered it, or she put it back to what is saved.
    A turn-in answer shown only under the square is given up with her own tick, since that
    row counts only over work that is Done. A card that contradicts itself is refused as a
    Save refuses it. A mark that is no answer is no form of this page: ``ValueError``.
    """
    if marks.work not in (None, *WORK_STATES) or marks.hand_in not in (None, *HAND_IN_STATES):
        msg = "a mark is an answer about the work or one of the four turn-in states"
        raise ValueError(msg)
    said = card_says(saved_work, saved_hand_in, inputs)
    if isinstance(said, Refused):
        return said
    return _counted(saved_work, saved_hand_in, inputs, marks)


def answer_apart(
    saved_work: str | None, saved_hand_in: str | None, inputs: CardInputs, marks: Answers
) -> Answers:
    """The one answer of hers that a refused card still states: the part its contradiction
    is not about, read by ``answers_read`` with the contradiction taken out. Two answers
    about the work leave the turn-in answer to read, over a square that is ticked, and two
    turn-in answers leave the work. The part they are about is none, and so are both parts
    of a card that contradicts itself twice."""
    ticked = replace(inputs, not_finished=False)
    read = answers_read(saved_work, saved_hand_in, ticked, marks)
    if not isinstance(read, Refused):
        return Answers(hand_in=read.hand_in)
    read = answers_read(saved_work, saved_hand_in, replace(inputs, quick=None, more=None), marks)
    return Answers() if isinstance(read, Refused) else Answers(work=read.work)


def answers_drawn(
    work: str | None, hand_in: str | None, answers: Answers, next_step: str | None = None
) -> CardInputs:
    """Her two answers as the inputs of a card drawn over a row that stands at ``work`` and
    ``hand_in``: the one drawing of them, in controls such a card has and shows.

    A part that is not hers is drawn as saved: the square ticked over Done, and the saved
    turn-in answer chosen under it. Her Done is the square ticked. Her Not yet is the
    square empty over a saved Done, "Not finished yet" over work with no update, and the
    square as saved over a saved Not yet. Her turn-in answer is drawn under the square
    when the square is ticked and that row has the answer: Yes, Not yet and No need
    always, Not sure only over a saved Not sure. Otherwise it is drawn inside More, which
    has all four but Not sure over a saved Done with a saved Not sure; there it stays
    under the square, which shows over a saved Done whatever the square says. Read back by
    ``answers_read`` over the same row, with the answers as marks, the inputs state the
    same answers, and a Save of them writes exactly the parts that are not what stands.
    """
    finished = answers.work == DONE or (answers.work is None and work == DONE)
    not_finished = answers.work == NOT_YET and work is None
    hers = answers.hand_in
    quick, more = hand_in, None
    if hers is not None:
        under = hers != UNKNOWN or hand_in == UNKNOWN
        inside = not (hers == UNKNOWN and work == DONE and hand_in == UNKNOWN)
        if (finished and under) or not inside:
            quick = hers
        else:
            more = hers
    return CardInputs(
        drawn=True,
        finished=finished,
        not_finished=not_finished,
        quick=quick,
        more=more,
        next_step=next_step,
    )


def still_to_save(work: str | None, hand_in: str | None, answers: Answers) -> Answers:
    """The parts of her answers that are not what stands: what a Save of them would write,
    and what a question about them is asked for. An answer equal to the record is none."""
    return Answers(
        work=answers.work if answers.work != work else None,
        hand_in=answers.hand_in if answers.hand_in != hand_in else None,
    )


def compare(page: Page, check_in: CheckIn, everything: Everything, *, version: int) -> Difference:
    """What differs between a page and the record: the day, the day's check-in version, the
    list as a set, and both heads and the words' digest of every row the page showed, the
    picked rows off the list among them.

    ``check_in`` and ``everything`` are one reading, and ``version`` is the day's version at
    that reading. A page of another day differs in its day and no row is compared, since a
    row's words are said for a day. Otherwise a row on the list that the page did not show
    as on it is ``new``; a row the page showed that is on no list, off the record or
    unreadable is ``gone``; a row in both whose heads or digest differ is ``changed``.
    """
    moved = page.version != version
    if page.day != check_in.day:
        return Difference(day=True, version=moved)
    today = check_in.day
    current = {row.assignment_id: shown_row(row, today) for row in check_in.rows}
    shown = {row.assignment_id: row for row in page.rows}
    changed = [name for name, row in shown.items() if name in current and current[name] != row]
    gone = [name for name in shown if name not in current]
    new = [name for name in current if name not in shown]
    for row in page.off_list:
        name = row.assignment_id
        if name in current or name in shown:
            continue
        standing = row_of(everything, name, today)
        if standing is None:
            gone.append(name)
        elif shown_row(standing, today) != row:
            changed.append(name)
    return Difference(version=moved, changed=tuple(changed), new=tuple(new), gone=tuple(gone))


def pending(check_in: CheckIn, *, checked_in: bool) -> bool:
    """Whether a check-in is pending: a school day, at least one readable row on the list,
    and no check-in record for the day."""
    return check_in.school_day and bool(check_in.rows) and not checked_in


def not_possible(check_in: CheckIn) -> bool:
    """Whether the day's check-in is not possible: a school day whose list has no readable
    row and at least one unreadable one."""
    return check_in.school_day and not check_in.rows and bool(check_in.unreadable)


def badge(check_in: CheckIn, *, enrolled: bool, reminded: bool, checked_in: bool) -> int:
    """The app badge: 1 only when a device is enrolled, a reminder was sent today and the
    check-in is pending; otherwise 0."""
    return int(enrolled and reminded and pending(check_in, checked_in=checked_in))


def reminder_decision(
    check_in: CheckIn, *, enrolled: bool, reminded: bool, checked_in: bool
) -> str:
    """Whether today's reminder is sent, or the first reason it is not. A list with no row
    of the first two rules, one of only unreadable work included, sends nothing."""
    if not enrolled:
        return NO_DEVICE
    if not check_in.school_day:
        return WEEKEND
    if checked_in:
        return CHECKED_IN
    if reminded:
        return ALREADY_REMINDED
    if not check_in.reminds:
        return UP_TO_DATE
    return SEND


def count_words(count: int) -> str:
    """A count as a page says it: a word from zero to twelve, digits after."""
    if count == 0:
        return "zero"
    if 0 < count <= WORDS_UP_TO:
        return spelled(count)
    return str(count)
