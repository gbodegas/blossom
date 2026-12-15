# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The rules of the daily homework check-in: what is on today's list and why, in what order,
what a row shows, what a homework's card says, which of a card's two answers are hers and
how they are drawn over a row, how the list a page showed is compared with the record, and
when a reminder is sent.

Everything here is worked out from one reading of the record, the household's day, and
plain values handed in. Nothing here reads a store, a request or a clock, so a page, a Save
and a reminder all decide by the same functions.

Today's list is every assignment on record that one of three rules lists, and every
assignment a save of today keeps on it. The first rule lists work in the planning week from
today, or earlier work she chose for today's plan, that is not Done. The second lists
anything that stands at still to turn in, of any age. The third lists work that is Done
with no turn-in report, or with not sure, through the next school day after the day of the
Done report. Kept work is named by the caller, which reads it from the day's saves; it stays
listed whatever stands about it, while it is on record and readable. Only the first two
rules can cause a reminder, and a row that is only kept never does. Every row has one
place: work with no due date last, then by due date, class, title and id, so nothing she
answers moves a row. Work whose updates or hand-in record cannot be read is on no list and
is named apart. Saturday and Sunday have no check-in.
"""

import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Final

from blossom.clock import spoken_day
from blossom.hand_in import NEEDS_HAND_IN, NOT_REQUIRED, TURNED_IN, UNKNOWN
from blossom.noticing import Everything, Noticing, noticings_of, planning_week, reconcile_dates
from blossom.reconciliation import SourceConfidence, classify_confidence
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

NO_DUE_DATE: Final = "No due date"
DUE_TODAY: Final = "Due today"
DUE_TOMORROW: Final = "Due tomorrow"
DUE_ON: Final = "Due {day}"
WAS_DUE: Final = "Was due {day}"
RECORDED_DATE: Final = "Recorded date {day}"
"""The due words of a date in doubt: the record's date, said as no more than that."""
NEAR_TODAY: Final = "today"
"""The mark of a row that is due today, by a date that is not in doubt."""
NEAR_TOMORROW: Final = "tomorrow"
"""The mark of a row that is due tomorrow, by a date that is not in doubt."""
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
    """The rule that lists it today, or ``None`` for work no rule lists: work that is off the
    list, or on it only because it is kept."""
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
    kept: bool = False
    """Whether a save of today keeps it on today's list. A row with no rule that is kept is
    listed only because it is kept."""
    in_doubt: bool = False
    """Whether its due date is in doubt, as My week's card of it decides."""

    @property
    def assignment_id(self) -> str:
        """The assignment's id."""
        return self.assignment.assignment_id

    @property
    def reminds(self) -> bool:
        """Whether the row can cause a reminder: only the first two rules' rows can."""
        return self.rule in REMINDING

    @property
    def only_kept(self) -> bool:
        """Whether the row is listed only because it is kept."""
        return self.rule is None and self.kept


@dataclass(frozen=True)
class CheckIn:
    """Today's check-in at one reading of the record."""

    day: date
    school_day: bool
    """Whether the day has a check-in at all: Monday to Friday."""
    rows: tuple[Row, ...]
    """Every readable assignment on today's list, by a rule or kept, in the list's one
    order; none on a weekend."""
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

    @property
    def any_kept(self) -> bool:
        """Whether any row on the list is kept by a save of the day."""
        return any(row.kept for row in self.rows)

    @property
    def only_kept(self) -> bool:
        """Whether the list has a row and every row is listed only because it is kept."""
        return bool(self.rows) and all(row.only_kept for row in self.rows)


@dataclass(frozen=True)
class RowWords:
    """The five things a row shows, and a digest of them."""

    title: str
    course: str
    """The class."""
    due: str
    """When the record says it is due, or its recorded date when that date is in doubt."""
    near: str | None
    """``today`` or ``tomorrow`` for a row due then by a date that is not in doubt, which a
    page may tint, or ``None``. The due words say the same without it."""
    work: str
    """The work status: Done, Not yet, or No update yet."""
    hand_in: str | None
    """The turn-in status, or ``None`` when she has reported none."""
    seen: str
    """A digest of all five, carried by a form, so a row whose words changed since the page
    was drawn is told from the row she read."""


@dataclass(frozen=True)
class Named:
    """How the record names one assignment, whatever stands on her two chains."""

    title: str
    course: str
    """The class."""
    due: str
    """When the record says it is due, or its recorded date when that date is in doubt."""
    near: str | None
    """``today`` or ``tomorrow`` for work due then by a date that is not in doubt, or
    ``None``."""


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
    """What the list's page carried about the record it was drawn from."""

    day: date
    """The household day the page was drawn on."""
    rows: tuple[ShownRow, ...]
    """Every row of the list the page showed."""


@dataclass(frozen=True)
class Difference:
    """What differs between the list a page showed and today's list, by row."""

    day: bool = False
    """Whether the page was drawn on another day; no row is compared then."""
    changed: tuple[str, ...] = ()
    """The rows whose heads or words are not the ones the page showed."""
    new: tuple[str, ...] = ()
    """The rows on the list that the page did not show."""
    gone: tuple[str, ...] = ()
    """The rows the page showed that are not on the list."""

    @property
    def same(self) -> bool:
        """Whether nothing differs: the page is of this day and shows exactly this list."""
        return not (self.day or self.changed or self.new or self.gone)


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


def _in_doubt(everything: Everything, noticed: Mapping[str, Noticing], assignment_id: str) -> bool:
    """Whether an assignment's due date is in doubt, by the two things My week's card reads:
    the sources contradict the record, or they disagree with each other."""
    disagree = classify_confidence(reconcile_dates(everything.records[assignment_id]))
    return noticed[assignment_id].contradicted or disagree is SourceConfidence.SOURCES_DISAGREE


def order_key(row: Row) -> tuple[bool, date, str, str, str]:
    """A row's one place on the list: work with no due date last, then by the record's due
    date, the class, the title and the assignment's id, each as stored. Nothing she answers
    is read, so a Save or an Undo moves no row."""
    item = row.assignment
    undated = item.due_date is None
    return (undated, item.due_date or date.min, item.course, item.title, item.assignment_id)


def _row(
    everything: Everything,
    item: Assignment,
    planned: bool,
    today: date,
    *,
    kept: bool,
    noticed: Mapping[str, Noticing],
) -> Row:
    """The row of a readable assignment, with the rule that lists it today, if one does,
    and whether a save of today keeps it. A weekend has no rule and keeps nothing."""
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
        in_doubt=_in_doubt(everything, noticed, item.assignment_id),
    )
    if not is_school_day(today):
        return bare
    return replace(bare, rule=_rule(bare, planned, status.reported_on, today), kept=kept)


def _named_apart(everything: Everything, item: Assignment, planned: bool) -> bool:
    """Whether unreadable work is named under the list: work in today's plan, work whose
    hand-in record cannot be read, and work whose updates cannot be read unless its hand-in
    record says turned in or nothing to turn in, which no rule would list outside the plan."""
    name = item.assignment_id
    if planned or name in everything.hand_ins_unavailable or name not in everything.hand_ins:
        return True
    return everything.hand_ins[name].state not in (TURNED_IN, NOT_REQUIRED)


def row_of(
    everything: Everything,
    assignment_id: str,
    today: date,
    kept: frozenset[str] = frozenset(),
) -> Row | None:
    """The row of one assignment on ``today``, on the list or off it, or ``None`` for work
    that is not on record or whose updates or hand-in record cannot be read. ``kept`` is
    the work the day's saves keep on its list."""
    item = next((one for one in everything.assignments if one.assignment_id == assignment_id), None)
    if item is None or not _readable(everything, assignment_id):
        return None
    planned = assignment_id in {one.assignment_id for one in todays_list(everything, today)}
    return _row(
        everything,
        item,
        planned,
        today,
        kept=assignment_id in kept,
        noticed=noticings_of(everything),
    )


def cannot_be_read(everything: Everything, assignment_id: str) -> bool:
    """Whether an assignment is on record while her updates or her hand-in record cannot
    be read. Work that is not on record is gone, which is another thing."""
    on_record = any(one.assignment_id == assignment_id for one in everything.assignments)
    return on_record and not _readable(everything, assignment_id)


def unreadable_named(everything: Everything, assignment_id: str, today: date) -> Named | None:
    """How the record names one assignment that is on record while her updates or her
    hand-in record cannot be read: its title, its class and its due words on ``today``.
    ``None`` for work that is not on record, which is gone, and for work that can be read,
    which has a row."""
    item = next((one for one in everything.assignments if one.assignment_id == assignment_id), None)
    if item is None or not cannot_be_read(everything, assignment_id):
        return None
    in_doubt = _in_doubt(everything, noticings_of(everything), assignment_id)
    return Named(
        title=item.title,
        course=item.course,
        due=due_words(item.due_date, today, in_doubt=in_doubt),
        near=near(item.due_date, today, in_doubt=in_doubt),
    )


def todays_check_in(
    everything: Everything, today: date, kept: frozenset[str] = frozenset()
) -> CheckIn:
    """Today's check-in from one reading of the record: the rows the three rules list and
    the rows kept, in the list's one order, and the unreadable work named apart. A weekend
    has none of them.

    ``kept`` is the work the day's saves keep on its list, as the caller read it from them.
    Kept work that is on record and readable is a row whatever stands about it; an id that
    has left the record is no row. Kept work that cannot be read is named apart with the
    unreadable work the rules name.
    """
    if not is_school_day(today):
        return CheckIn(day=today, school_day=False, rows=())
    planned = {item.assignment_id for item in todays_list(everything, today)}
    noticed = noticings_of(everything)
    rows: list[Row] = []
    unreadable: list[Assignment] = []
    for item in everything.assignments:
        name = item.assignment_id
        if not _readable(everything, name):
            if name in kept or _named_apart(everything, item, name in planned):
                unreadable.append(item)
            continue
        row = _row(everything, item, name in planned, today, kept=name in kept, noticed=noticed)
        if row.rule is not None or row.kept:
            rows.append(row)
    rows.sort(key=order_key)
    return CheckIn(day=today, school_day=True, rows=tuple(rows), unreadable=tuple(unreadable))


def near(due: date | None, today: date, *, in_doubt: bool = False) -> str | None:
    """``today`` or ``tomorrow`` for a date that is then and is not in doubt, else ``None``."""
    if in_doubt or due is None:
        return None
    if due == today:
        return NEAR_TODAY
    return NEAR_TOMORROW if due == today + timedelta(days=1) else None


def due_words(due: date | None, today: date, *, in_doubt: bool = False) -> str:
    """The due words of a row, from the record's own date. A date in doubt is said as the
    recorded date and never as today or tomorrow."""
    if due is None:
        return NO_DUE_DATE
    if in_doubt:
        return RECORDED_DATE.format(day=spoken_day(due, today))
    if due == today:
        return DUE_TODAY
    if due == today + timedelta(days=1):
        return DUE_TOMORROW
    return (DUE_ON if due > today else WAS_DUE).format(day=spoken_day(due, today))


def row_words(row: Row, today: date) -> RowWords:
    """The five things a row shows on ``today``, and the digest of them a form carries. The
    digest covers the due words, so a date that comes into doubt changes it."""
    title = row.assignment.title
    course = row.assignment.course
    due = due_words(row.assignment.due_date, today, in_doubt=row.in_doubt)
    work = NO_UPDATE if row.work is None else WORK_WORDS[row.work]
    hand_in = None if row.hand_in is None else HAND_IN_WORDS[row.hand_in]
    shown = json.dumps([title, course, due, work, hand_in], ensure_ascii=True)
    digest = hashlib.sha256(shown.encode("utf-8")).hexdigest()
    return RowWords(
        title=title,
        course=course,
        due=due,
        near=near(row.assignment.due_date, today, in_doubt=row.in_doubt),
        work=work,
        hand_in=hand_in,
        seen=digest[:SEEN_LENGTH],
    )


def answers_digest(
    assignment_id: str, work: str | None, hand_in: str | None, next_step: str | None
) -> str:
    """A digest of one card's answers: the homework, her answer about the work, her turn-in
    answer and the next step, hashed together. It holds none of them, and two cards that
    differ in any of the four have different digests."""
    said = json.dumps([assignment_id, work, hand_in, next_step], ensure_ascii=True)
    return hashlib.sha256(said.encode("utf-8")).hexdigest()


ALREADY_HAS_LABEL: Final = b"\xffblossom/check-in/already-has"
"""The label the key that signs "Blossom already has this" is drawn under, its own, so it
signs nothing else and nothing else signs with it. Its first byte is never valid UTF-8, and
a passphrase always is, so no sign-in key is drawn from the same input."""


def already_has_key(secret: bytes) -> bytes:
    """The key "Blossom already has this" is signed with: a keyed hash of its own label
    under the household secret, as the name forms' key is under theirs."""
    return hmac.new(secret, ALREADY_HAS_LABEL, "sha256").digest()


def already_has_digest(
    signing: bytes, assignment_id: str, work: str | None, hand_in: str | None, key: str
) -> str:
    """The signed digest of "Blossom already has this": the homework, the two statuses that
    stand and the card's key, under ``signing``. It holds none of them, and only a holder
    of the key can make one."""
    said = json.dumps([assignment_id, work, hand_in, key], ensure_ascii=True)
    return hmac.new(signing, said.encode("utf-8"), "sha256").hexdigest()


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


def compare(page: Page, check_in: CheckIn) -> Difference:
    """What differs between the list a page showed and today's list: the day, the list as a
    set, and both heads and the words' digest of every row, kept rows among them.

    A page of another day differs in its day and no row is compared, since a row's words
    are said for a day. Otherwise a row on the list that the page did not show is ``new``;
    a row the page showed that is not on the list is ``gone``; a row in both whose heads or
    digest differ is ``changed``.
    """
    if page.day != check_in.day:
        return Difference(day=True)
    today = check_in.day
    current = {row.assignment_id: shown_row(row, today) for row in check_in.rows}
    shown = {row.assignment_id: row for row in page.rows}
    changed = [name for name, row in shown.items() if name in current and current[name] != row]
    gone = [name for name in shown if name not in current]
    new = [name for name in current if name not in shown]
    return Difference(changed=tuple(changed), new=tuple(new), gone=tuple(gone))


def pending(check_in: CheckIn, *, checked_in: bool) -> bool:
    """Whether a check-in is pending: a school day, at least one readable row on the list,
    by a rule or kept, and no check-in record for the day."""
    return check_in.school_day and bool(check_in.rows) and not checked_in


def not_possible(check_in: CheckIn) -> bool:
    """Whether the day's check-in is not possible: a school day whose list has no readable
    row and at least one unreadable one."""
    return check_in.school_day and not check_in.rows and bool(check_in.unreadable)


def badge(check_in: CheckIn, *, enrolled: bool, reminded: bool, checked_in: bool) -> int:
    """The app badge: 1 only when a device is enrolled, a reminder was sent today, she has
    not checked in and the list has a row that one of the three rules lists; otherwise 0.
    A row that is only kept never counts."""
    listed = any(row.rule is not None for row in check_in.rows)
    return int(enrolled and reminded and not checked_in and check_in.school_day and listed)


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
