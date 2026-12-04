# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The homework screenshot review's rules, as pure functions of what one request reads.

A review's pieces come from its stored readings: one per row, or one per assigned day of a row
answered "These are different assignments", plus one for that row's undated cards. Each piece
gets one destination: a saved assignment of its class and title, a row an earlier pick linked
to its name, a row found under another name, or a numbered new slot. Pieces with the same
destination, and the pieces of one split row, are a unit, which saves whole or not at all.

Nothing here reads or writes a store. The record's own writes-nothing test, the instruction
question and the review's stored answers come in as arguments, so every function is a function
of its inputs alone.
"""

import dataclasses
import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Final, NamedTuple

import blossom.intake as intake
from blossom.grades.draft import folded
from blossom.intake import Reading
from blossom.reconciliation import SCHOOL_CHANNELS, SourceChannel
from blossom.school_instructions import InstructionSeen, instruction_words
from blossom.screenshots import (
    INSTRUCTION_MOST,
    KEY_INSTANT,
    LINE_MOST,
    TITLE_MOST,
    CardPlace,
    HomeworkReading,
    JoinedSource,
    PlacedCard,
    ScreenshotRow,
    cards_placed,
    homework_assembly,
    note_tag,
    with_joined,
)
from blossom.stores.import_drafts import Carry, StoredReading
from blossom.teacher_notes import NoteTask

WINDOW_DAYS: Final = 7
"""A saved assignment is listed for a piece when due within this many days of it, either side."""
MOST_OFFERS: Final = 5
"""The most offers a refusal shows, the move to new slots always among them."""
KINDS: Final = ("HOMEWORK", "TASK")
"""The kinds a destination's kind question chooses between."""

Destination = Mapping[str, Any]
"""A stored destination: ``{"existing": id}``, ``{"linked": id}``, ``{"found": id, "offer":
basis}`` or ``{"new": slot}``. On a teacher's note card that lists or links saved assignments it
also names them, ``"beside": [ids]``, and those of them that hold the note under the card's own
school day, ``"held": [ids]`` (``beside_listed``)."""
LIST_KEYS: Final = frozenset({"beside", "held"})
"""The keys of a destination that tell what its card listed, apart from where it goes."""


# ------------------------------------------------------------------ what the rules read


@dataclasses.dataclass(frozen=True)
class SavedRow:
    """One saved assignment as the review compares pieces with it."""

    assignment_id: str
    course: str
    title: str
    due: date | None
    assigned: date | None
    words: frozenset[str]
    """Every school instruction kept under it, in any state, compared as whole texts."""
    first_words: str | None = None
    more_words: int = 0
    kind: str | None = None
    noted: frozenset[tuple[str, date | None]] = frozenset()
    """Every school instruction kept under it, by its words, single-spaced, and the school
    day it was first read under, as the record recognizes a teacher's note; and again with
    each further school day the record remembers for those words in its own class."""
    claims: frozenset[tuple[SourceChannel, str, str | None]] = frozenset()
    """Every due-date claim the record keeps under it, by its channel, the date it asserts and
    where it was seen."""
    read_in: frozenset[tuple[str, date, str]] = frozenset()
    """Each school day the record remembers for a note of another class, read under it or given
    it on its card: the note's words, single-spaced, the day and that class."""

    @property
    def pair(self) -> tuple[str, str]:
        """The class and title, folded as the record matches names."""
        return intake.pair(self.course, self.title)

    def noted_in(self, course: str) -> frozenset[tuple[str, date | None]]:
        """The words and school days the record recognizes a teacher's note of this class by
        here: for its own class, those it keeps (``noted``), and for any class, those
        remembered for a note of that class."""
        read = frozenset((words, day) for words, day, under in self.read_in if under == course)
        return self.noted | read if course == self.pair[0] else read

    def records(self, noted: tuple[str, date, str]) -> bool:
        """Whether the record has a teacher's note here for one of its classes
        (``intake.noted_as``), so saving it for that class writes nothing more."""
        words, day, course = noted
        return (words, day) in self.noted_in(course)


@dataclasses.dataclass(frozen=True)
class AsRead:
    """What a piece's fields are with no correction: its row's class, title and distinct
    instruction texts as read, in reading order, and its own due and assigned dates after the
    split answer and the stored "which due date" answer (no due date while that waits); its
    row's cards read with no instruction words whose instructions the reader wasn't sure of,
    each of which offers one empty Instructions box; and its row's cards read with words whose
    instructions the reader wasn't sure of, each with the index among ``texts`` of the words
    it read. Its row's cards read with no words whose instructions the reader was sure of
    offer no box, except one holding words that an instruction correction of saved progress of
    shape 3 added to its piece (``carried``)."""

    course: str
    title: str
    texts: tuple[str, ...]
    due: date | None
    assigned: date | None
    wordless: tuple[CardPlace, ...] = ()
    unsure_texts: tuple[tuple[CardPlace, int], ...] = ()
    bare: tuple[CardPlace, ...] = ()
    """The row's cards read with no instruction words whose instructions the reader was sure
    of."""
    carried: tuple[CardPlace, ...] = ()
    """Those of ``bare`` whose own field holds words Blossom can use: words converted there
    from saved progress of shape 3, each of which offers that card's box holding them."""


@dataclasses.dataclass(frozen=True)
class Piece:
    """One piece of the review: its name, row key, class, title, dates and instruction words, and
    the reading and cards it came from."""

    name: str
    key: str
    course: str
    title: str
    due: date | None
    assigned: date | None
    words: frozenset[str]
    split: bool = False
    """Whether it is one assigned day of a row answered "These are different assignments"."""
    reading: Reading | None = dataclasses.field(default=None, compare=False, repr=False)
    cards: tuple[CardPlace, ...] = dataclasses.field(default=(), compare=False)
    uncertain: frozenset[str] = dataclasses.field(default=frozenset(), compare=False)
    seen: tuple["DatesSeen", ...] = dataclasses.field(default=(), compare=False)
    """What each of its cards said of its dates: the due line and the day heading as read."""
    due_resolved: bool = dataclasses.field(default=True, compare=False)
    """False while its due card's due line and day heading name different dates and nothing
    the parent gave settles which one Blossom uses."""
    as_read: AsRead | None = dataclasses.field(default=None, compare=False, repr=False)
    """Its fields with no correction, which a box is compared with."""
    noted_cards: tuple[CardPlace, ...] = dataclasses.field(default=(), compare=False)
    """The note cards of each joined note the family selected, whose screenshots count in the
    name check beside its own cards'; their uncertain fields are among ``uncertain``."""
    noted: tuple[JoinedSource, ...] = dataclasses.field(default=(), compare=False)
    """Each joined note the family selected, as its row holds it: its tag, the fields marked
    uncertain on its cards and day headings, and its cards' places. Only "Confirm as read"
    answers a field one of them marks, never a correction, under a subject that names them
    (``screenshot_save.noting``, ``screenshot_save.confirm_of``)."""
    own_uncertain: frozenset[str] = dataclasses.field(default=frozenset(), compare=False)
    """Beside ``noted``: the fields its own cards mark uncertain, which ``uncertain`` holds
    together with the notes'. Empty where no joined note is selected."""

    @property
    def due_choices(self) -> tuple[date, ...]:
        """The dates its due cards' due lines and day headings name, when they disagree."""
        days = {
            day
            for one in self.seen
            if one.card == "due"
            and one.line_day
            and one.heading_day
            and one.line_day != one.heading_day
            for day in (one.line_day, one.heading_day)
        }
        return tuple(sorted(days))

    @property
    def pair(self) -> tuple[str, str]:
        """The class and title, folded as the record matches names."""
        return intake.pair(self.course, self.title)


class DatesSeen(NamedTuple):
    """One card's dates as the screenshot showed them: which kind of card it is, its due line
    and its day heading as read, and the dates each names, if any."""

    place: CardPlace
    card: str
    """``due`` or ``assigned``."""
    line: str | None
    line_day: date | None
    heading: str | None
    heading_day: date | None
    heading_unsure: bool = False
    """Whether the reader wasn't sure of the day heading it was read under."""


def dates_seen(
    readings: Sequence[StoredReading], cards: Sequence[CardPlace]
) -> tuple[DatesSeen, ...]:
    """What each card said of its dates, from the stored readings: its due line, and the day
    heading the assembly read it under. Both are kept whatever date the row uses."""
    placed = cards_placed(readings)
    out = []
    for place in cards:
        found = placed.get(place)
        if found is None or found.card is None:
            continue
        card, heading = found.card, found.heading
        out.append(
            DatesSeen(
                place,
                "assigned" if card.badge == "ASSIGNED" else "due",
                card.footer,
                card.due,
                None if heading is None else heading.text,
                None if heading is None else heading.day,
                heading is not None and heading.uncertain is not None,
            )
        )
    return tuple(out)


@dataclasses.dataclass(frozen=True)
class EarlierPick:
    """A ``renamed`` intake decision: cards of this class and title were saved to that row."""

    course: str
    title: str
    assignment_id: str
    sequence: int

    @property
    def pair(self) -> tuple[str, str]:
        """The class and title, folded as the record matches names."""
        return intake.pair(self.course, self.title)


# ------------------------------------------------------------------ destination values


def value_json(value: Destination) -> str:
    """The canonical JSON the answers table stores for a destination."""
    return json.dumps(dict(value), sort_keys=True, separators=(",", ":"))


def value_of(text: str) -> dict[str, Any]:
    """A stored destination read back; anything else is ``ValueError``."""
    out = json.loads(text)
    if not isinstance(out, dict) or len({"existing", "linked", "found", "new"} & set(out)) != 1:
        msg = "not a destination"
        raise ValueError(msg)
    return out


def dest_kind(value: Destination) -> str:
    """Which of the four kinds a destination is."""
    for kind in ("existing", "linked", "found", "new"):
        if kind in value:
            return kind
    msg = "not a destination"
    raise ValueError(msg)


def dest_key(piece: Piece, value: Destination) -> tuple[str, ...]:
    """What makes two destinations one: one assignment id, or one slot of one name group."""
    kind = dest_kind(value)
    if kind == "new":
        return ("new", piece.course, piece.title, str(int(value["new"])))
    return ("id", str(value[kind]))


def assignment_of(value: Destination) -> str | None:
    """The assignment a destination names, or None for a new slot."""
    kind = dest_kind(value)
    return None if kind == "new" else str(value[kind])


# ------------------------------------------------------------------ the reference


def reference(assignment_id: str, others: Iterable[str]) -> str:
    """ "ref" and the last four characters after the id's last hyphen, two more at a time while
    another entry's agree, then the whole id, bare."""
    tail = assignment_id.rsplit("-", 1)[-1]
    rivals = [other.rsplit("-", 1)[-1] for other in others if other != assignment_id]
    size = 4
    while size < len(tail):
        mine = tail[-size:]
        if not any(rival[-size:] == mine for rival in rivals):
            return f"ref {mine}"
        size += 2
    if not any(rival == tail for rival in rivals):
        return f"ref {tail}"
    return assignment_id


# ------------------------------------------------------------------ the destination list


def in_window(piece_due: date | None, row_due: date | None) -> bool:
    """Due within the window of the piece's due date; a piece with no due date lists the
    same-name rows with none."""
    if piece_due is None or row_due is None:
        return piece_due is None and row_due is None
    return abs((row_due - piece_due).days) <= WINDOW_DAYS


@dataclasses.dataclass(frozen=True)
class ListEntry:
    """One line of a piece's destination list."""

    kind: str
    """``listed``, ``linked``, ``found_for_another``, ``find`` or ``new_slot``."""
    value: str
    stands_for: str | None = None
    slot: int | None = None


def note_of(piece: Piece) -> tuple[str, date | None] | None:
    """The words, single-spaced, and the first school day of the teacher's note task a piece
    was read from, as the record recognizes it; ``None`` for a piece read from cards."""
    task = None if piece.reading is None else piece.reading.teacher_note
    return None if task is None else (" ".join(task.words.split()), task.first_day)


def own_note(piece: Piece) -> tuple[tuple[str, date, str], ...]:
    """The teacher's note a piece was read from as the record knows it, for the class its card
    has and then for the class it was read under where that is another (``intake.noted_as``);
    none for a piece read from cards."""
    task = None if piece.reading is None else piece.reading.teacher_note
    return () if task is None else intake.noted_as(task, piece.pair[0])


def known_as_read_alone(noted: Sequence[tuple[str, date, str]], row: SavedRow) -> bool:
    """Whether the record has a teacher's note here for the class it was read under and not for
    the class its card has (``intake.noted_as``): what a page chose by itself for the first says
    nothing of the second."""
    return any(row.records(each) for each in noted[1:]) and not row.records(noted[0])


def ticks_as_read_alone(piece: Piece, row: SavedRow) -> frozenset[str]:
    """The ``note_tag`` of each teacher's note joined to a piece that a saved assignment has for
    the class the note was read under and not for the class the card has
    (``known_as_read_alone``)."""
    tasks = () if piece.reading is None else piece.reading.joined_notes
    return frozenset(
        note_tag(task)
        for task in tasks
        if known_as_read_alone(intake.noted_as(task, piece.pair[0]), row)
    )


def holds_note(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment holds the words of the teacher's note task the piece was read
    from, kept for the class its card has under the school day the task was first listed under
    (``SavedRow.records``), whatever the assignment's title or due date. The class the task was
    read under, where the family corrected it, recognizes nothing by itself."""
    return any(row.records(noted) for noted in own_note(piece)[:1])


def earlier_occurrence(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment keeps the words of the teacher's note task the piece was read
    from, for the piece's class (``SavedRow.noted_in``), under a school day other than the one
    the task was first listed under: another occurrence of the same words, which may be the same
    homework or new work, so the family is asked, whatever the two titles and due dates."""
    noted = note_of(piece)
    if noted is None:
        return False
    words, first_day = noted
    return any(text == words and day != first_day for text, day in row.noted_in(piece.pair[0]))


def same_name_in_window(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment is the piece's by class, title and due date: never for a
    piece read from a teacher's note, which only its words and school day recognize
    (``holds_note``); the same words kept under another school day are asked about
    (``earlier_occurrence``)."""
    return note_of(piece) is None and row.pair == piece.pair and in_window(piece.due, row.due)


def school_dated(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment keeps the piece's dates as read as the school gave them: a
    claim from the school's channels kept under it names the piece's due date as read, and its
    assigned date is the piece's as read. The record keeps no claim for an assigned date, so
    the row's own assigned date is the one compared."""
    read = piece.as_read
    due, assigned = (piece.due, piece.assigned) if read is None else (read.due, read.assigned)
    if due is None:
        return False
    return row.assigned == assigned and any(
        channel in SCHOOL_CHANNELS and asserted == due.isoformat()
        for channel, asserted, _ in row.claims
    )


def _due_days(row: SavedRow) -> set[date | None]:
    """A saved assignment's due date and each due date a claim from the school's channels kept
    under it names."""
    days: set[date | None] = {row.due}
    for channel, asserted, _ in row.claims:
        if channel in SCHOOL_CHANNELS:
            try:
                days.add(date.fromisoformat(asserted))
            except ValueError:
                continue
    return days


def near_as_read(piece: Piece, row: SavedRow) -> bool:
    """Whether one of a saved assignment's dates, its due date or a due date a claim from the
    school's channels kept under it names, is within the window of the piece's due date as read
    (``in_window``), so a date the family changed never hides the school's."""
    read = piece.as_read
    due = piece.due if read is None else read.due
    return any(in_window(due, day) for day in _due_days(row))


def due_matches_as_read(piece: Piece, row: SavedRow) -> bool:
    """Whether the piece's due date as read is a saved assignment's due date or a due date a claim
    from the school's channels kept under it names. Two missing dates are no match: a piece read
    with no due date matches no row."""
    read = piece.as_read
    due = piece.due if read is None else read.due
    return due is not None and due in _due_days(row)


def _another_card_title(piece: Piece, row: SavedRow) -> bool:
    """Whether a row is of a card piece's class under another title, the piece's class and
    title as read and the piece not read from a teacher's note."""
    read = piece.as_read
    if read is not None and intake.pair(read.course, read.title) != piece.pair:
        return False
    return note_of(piece) is None and row.pair[0] == piece.pair[0] and row.pair != piece.pair


def saved_under_another_title(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment of a card piece's class, under a title other than the one
    read, may be the piece's: it holds the piece's words, where the piece has any, and one of
    its dates is near the piece's due date as read (``near_as_read``), or it keeps the piece's
    dates as read as the school gave them (``school_dated``), whatever the window. Such a row is
    a candidate to ask about, never a match: it is listed and offered, never preselected. Only
    for a card piece whose class and title are as read: a card the family retitled is asked
    about such a row through the card as read (``piece_as_read``). Never for a piece read from a
    teacher's note, which only its words and school day recognize (``holds_note``)."""
    if not _another_card_title(piece, row):
        return False
    held = bool(piece.words and holds_words(piece.words, row.words))
    return (held and near_as_read(piece, row)) or school_dated(piece, row)


def piece_as_read(piece: Piece) -> Piece | None:
    """The card as it was read, with no correction of its class, title, words or dates; ``None``
    for a piece with no record of how it was read, or with none of those corrected."""
    read = piece.as_read
    if read is None:
        return None
    found = dataclasses.replace(
        piece,
        course=read.course,
        title=read.title,
        due=read.due,
        assigned=read.assigned,
        words=frozenset(read.texts),
    )
    same = (found.pair, found.due, found.assigned, found.words) == (
        piece.pair,
        piece.due,
        piece.assigned,
        piece.words,
    )
    return None if same else found


def unsure(piece: Piece, rows: Iterable[SavedRow]) -> bool:
    """Whether the evidence the record keeps is too thin to tell a card piece, as it stands or as
    it was read, from saved homework of its class under another title: a row holding the piece's
    non-empty words with no date near the piece's due date as read (``near_as_read``), or, for a
    piece read with no words, a row with that very due date (``due_matches_as_read``). Such a
    piece lists no row it doesn't otherwise list and never starts on a new slot: the family
    chooses."""
    found = list(rows)
    read = piece_as_read(piece)
    for card in (piece,) if read is None else (piece, read):
        for row in found:
            if not _another_card_title(card, row):
                continue
            if card.words:
                if holds_words(card.words, row.words) and not near_as_read(card, row):
                    return True
            elif due_matches_as_read(card, row):
                return True
    return False


def lists_row(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment is listed for the piece on its own fields: by class, title and
    due date, by a teacher's note's words and school day, as an earlier occurrence of a
    teacher's note, or as saved under another title."""
    return (
        same_name_in_window(piece, row)
        or holds_note(piece, row)
        or earlier_occurrence(piece, row)
        or saved_under_another_title(piece, row)
    )


def earlier_occurrences(piece: Piece, rows: Mapping[str, SavedRow]) -> list[SavedRow]:
    """The saved assignments the piece lists as an earlier occurrence of its teacher's note
    (``earlier_occurrence``), as it stands or as it was read, in the list's order."""
    read = piece_as_read(piece)
    return [
        row
        for row in listed_among(piece, rows)
        if earlier_occurrence(piece, row) or (read is not None and earlier_occurrence(read, row))
    ]


def listed(piece: Piece, rows: Iterable[SavedRow]) -> list[SavedRow]:
    """The saved assignments the piece lists as it stands or as it was read (``lists_row``), in a
    fixed order: typing on a card never takes away a row listed for the card as read. Each call
    compares the piece with every row given; a reader of one read's rows asks ``listed_among``."""
    read = piece_as_read(piece)
    found = [r for r in rows if lists_row(piece, r) or (read is not None and lists_row(read, r))]
    return sorted(
        found,
        key=lambda r: (
            r.due or date.max,
            r.title,
            r.assigned or date.max,
            r.first_words or "",
            r.assignment_id,
        ),
    )


class SavedRows(dict[str, SavedRow]):
    """The saved assignments one read of the record gives, by id, with each piece's list among
    them (``listed``) kept once it is worked out. Another read of the record gives another of
    these with no list kept, so a request never reads a list worked out before a change it could
    see. A list is kept under the piece object itself, which is held beside it: no other piece
    can have that identity while these rows live, a piece's fields never change, and a card with
    words typed in a press is another piece of the same name with a list of its own. Rows are
    never added, replaced or removed after the read that made them."""

    def __init__(self, rows: Mapping[str, SavedRow]) -> None:
        super().__init__(rows)
        self._lists: dict[int, tuple[Piece, tuple[SavedRow, ...]]] = {}

    def listed_for(self, piece: Piece) -> tuple[SavedRow, ...]:
        """What ``listed`` gives the piece of every row here, compared once."""
        kept = self._lists.get(id(piece))
        if kept is None or kept[0] is not piece:
            kept = (piece, tuple(listed(piece, self.values())))
            self._lists[id(piece)] = kept
        return kept[1]


def listed_among(piece: Piece, rows: Mapping[str, SavedRow]) -> tuple[SavedRow, ...]:
    """What ``listed`` gives the piece of every saved assignment in ``rows``: worked out once
    for each piece where they are one read's rows (``SavedRows``), and afresh for any other
    mapping."""
    if isinstance(rows, SavedRows):
        return rows.listed_for(piece)
    return tuple(listed(piece, rows.values()))


def linked_by_name(
    piece: Piece, picks: Iterable[EarlierPick], rows: Mapping[str, SavedRow]
) -> list[SavedRow]:
    """Each distinct row an earlier pick linked to the piece's own class and title, newest
    decision first."""
    out: list[SavedRow] = []
    seen: set[str] = set()
    for pick in sorted(picks, key=lambda p: -p.sequence):
        if (
            pick.pair == piece.pair
            and pick.assignment_id in rows
            and pick.assignment_id not in seen
        ):
            seen.add(pick.assignment_id)
            row = rows[pick.assignment_id]
            if row.pair != piece.pair:
                out.append(row)
    return out


def linked(
    piece: Piece, picks: Iterable[EarlierPick], rows: Mapping[str, SavedRow]
) -> list[SavedRow]:
    """Each distinct row an earlier pick linked to the piece's name as it stands, then to its name
    as it was read, so typing on a card never takes away a link the card as read lists."""
    picks = list(picks)
    read = piece_as_read(piece)
    out = linked_by_name(piece, picks, rows)
    if read is not None:
        seen = {row.assignment_id for row in out}
        out += [
            row
            for row in linked_by_name(read, picks, rows)
            if row.assignment_id not in seen and row.pair != piece.pair
        ]
    return out


def listed_for_note(
    piece: Piece, rows: Mapping[str, SavedRow], picks: Iterable[EarlierPick] = ()
) -> list[str] | None:
    """The saved assignments a teacher's note card offers, by id in order: those listed for it
    (``listed``) and those an earlier pick linked to its name (``linked``); ``None`` for a
    piece read from the school's own cards, whose destinations name no list."""
    if note_of(piece) is None:
        return None
    return [row.assignment_id for row in in_list(piece, rows, picks)]


def holding_for_note(piece: Piece, rows: Mapping[str, SavedRow]) -> list[str]:
    """The saved assignments listed for a teacher's note card that hold the note's words under
    the card's own school day, for the class the card has or the one it was read under
    (``own_note``), by id in order: each is this occurrence of the note, where any other listed
    for the note is an earlier one."""
    noted = own_note(piece)
    return sorted(
        row.assignment_id
        for row in listed_among(piece, rows)
        if any(row.records(each) for each in noted)
    )


def beside_listed(
    piece: Piece,
    value: Destination,
    rows: Mapping[str, SavedRow],
    picks: Iterable[EarlierPick] = (),
) -> dict[str, Any]:
    """A destination as the piece's card offers it, the one place such a value is made: for a
    teacher's note card it names the saved assignments the card lists or links (``beside``,
    ``listed_for_note``) and, where there are any, those of them that hold the note under the
    card's own school day (``held``, ``holding_for_note``), so the choice stands only beside that
    list with each assignment standing as it does (``stands_beside``); with nothing listed or
    linked it names none. A piece read from the school's own cards keeps the value as it is."""
    names = listed_for_note(piece, rows, picks)
    if names is None:
        return dict(value)
    out = {key: kept for key, kept in value.items() if key not in LIST_KEYS}
    if names:
        out["beside"] = names
    holding = holding_for_note(piece, rows)
    if holding:
        out["held"] = holding
    return out


def stands_beside(
    piece: Piece,
    value: Destination,
    rows: Mapping[str, SavedRow],
    picks: Iterable[EarlierPick] = (),
) -> bool:
    """Whether a destination names exactly the saved assignments the piece's card lists or
    links as it is, and exactly those of them that hold the note under the card's own school day
    (``beside_listed``): a choice made beside another list, kept with none where the card
    lists any, or made while a listed assignment was an earlier occurrence that holds this
    one since, does not stand and is asked again. Anything that is no list is unequal. Always
    true for a piece read from the school's own cards."""
    if note_of(piece) is None:
        return True
    as_it_is = beside_listed(piece, {}, rows, picks)
    given = {key: value.get(key, []) for key in LIST_KEYS}
    return all(
        isinstance(names, list) and names == as_it_is.get(key, []) for key, names in given.items()
    )


def slots_shown(
    group: Sequence[Piece],
    mapping: Mapping[str, Destination],
    rows: Mapping[str, SavedRow] | None = None,
    picks: Iterable[EarlierPick] = (),
) -> list[int]:
    """The slots the group's stored answers use, then one fresh slot per open piece after them.
    With ``rows``, an answer that does not stand beside its card's list (``stands_beside``)
    uses no slot."""
    picks = list(picks)
    used = sorted(
        {
            int(mapping[p.name]["new"])
            for p in group
            if p.name in mapping
            and "new" in mapping[p.name]
            and (rows is None or stands_beside(p, mapping[p.name], rows, picks))
        }
    )
    top = max(used, default=0)
    return used + [top + i for i in range(1, len(group) + 1)]


def entries(
    piece: Piece,
    group: Sequence[Piece],
    rows: Mapping[str, SavedRow],
    picks: Iterable[EarlierPick],
    mapping: Mapping[str, Destination],
) -> list[ListEntry]:
    """The destination list: listed rows (``listed_among``), linked rows, rows found for another
    piece of the group, "Find under another name", and the new slots, each value made by
    ``beside_listed``."""
    picks = list(picks)

    def offered(value: Destination) -> str:
        return value_json(beside_listed(piece, value, rows, picks))

    out: list[ListEntry] = []
    listed_rows = listed_among(piece, rows)
    out += [
        ListEntry("listed", offered({"existing": r.assignment_id}), r.assignment_id)
        for r in listed_rows
    ]
    shown = {r.assignment_id for r in listed_rows}
    for row in linked(piece, picks, rows):
        if row.assignment_id not in shown:
            out.append(
                ListEntry("linked", offered({"linked": row.assignment_id}), row.assignment_id)
            )
            shown.add(row.assignment_id)
    for other in sorted(group, key=lambda p: p.name):
        value = mapping.get(other.name)
        if other.name == piece.name or value is None or "found" not in value:
            continue
        target = str(value["found"])
        if target not in shown and target in rows:
            found = {key: kept for key, kept in value.items() if key not in LIST_KEYS}
            out.append(ListEntry("found_for_another", offered(found), target))
            shown.add(target)
    out.append(ListEntry("find", ""))
    out += [
        ListEntry("new_slot", offered({"new": k}), None, k)
        for k in slots_shown(group, mapping, rows, picks)
    ]
    return out


def offerable(
    piece: Piece, value: Destination, rows: Mapping[str, SavedRow], picks: Iterable[EarlierPick]
) -> bool:
    """Whether a stored destination can still be offered to the piece: for a teacher's note
    card, only beside the saved assignments the card offers as it is (``stands_beside``)."""
    kind = dest_kind(value)
    if not stands_beside(piece, value, rows, picks):
        return False
    if kind == "new":
        return True
    target = str(value[kind])
    if target not in rows:
        return False
    if kind == "existing":
        return any(r.assignment_id == target for r in listed_among(piece, rows))
    if kind == "linked":
        return any(r.assignment_id == target for r in linked(piece, picks, rows))
    return True


def offered_as_it_stands(
    piece: Piece, value: Destination, rows: Mapping[str, SavedRow], picks: Iterable[EarlierPick]
) -> bool:
    """Whether a destination can be offered to the piece on its fields as they stand, leaving out
    what only the card as read lists: a choice this holds for is unaffected by what was typed on
    the card, and any other is asked again before it is held."""
    kind = dest_kind(value)
    if kind not in ("existing", "linked"):
        return offerable(piece, value, rows, picks)
    target = str(value[kind])
    if target not in rows or not stands_beside(piece, value, rows, picks):
        return False
    if kind == "existing":
        return lists_row(piece, rows[target])
    return any(r.assignment_id == target for r in linked_by_name(piece, picks, rows))


# ------------------------------------------------------------------ facts beside each entry


@dataclasses.dataclass(frozen=True)
class EntryFact:
    """A fact shown beside an entry: whether it has the card's words, a differing date, or another
    listed assignment that also holds the card's words."""

    kind: str
    """``has_words``, ``lacks_words``, ``due_differs``, ``assigned_differs`` or
    ``also_saved_in``."""
    entry_date: date | None = None
    piece_date: date | None = None
    about: str | None = None


def holds_words(piece_words: frozenset[str], row_words: frozenset[str]) -> bool:
    """Whether every instruction text of the piece is among the row's; no words are always held."""
    return piece_words <= row_words


def in_list(
    piece: Piece, rows: Mapping[str, SavedRow], picks: Iterable[EarlierPick]
) -> list[SavedRow]:
    """The saved assignments the piece's list shows: listed rows and linked rows."""
    out = {r.assignment_id: r for r in listed_among(piece, rows)}
    for row in linked(piece, picks, rows):
        out.setdefault(row.assignment_id, row)
    return [out[key] for key in sorted(out)]


def facts(
    piece: Piece, row: SavedRow, rows: Mapping[str, SavedRow], picks: Iterable[EarlierPick] = ()
) -> list[EntryFact]:
    """The facts beside one entry: a card with no words says nothing of the entry's words. "Also
    saved in" names only assignments in the piece's list due on another date."""
    out: list[EntryFact] = []
    if piece.words:
        out.append(EntryFact("has_words" if holds_words(piece.words, row.words) else "lacks_words"))
    if row.due != piece.due:
        out.append(EntryFact("due_differs", row.due, piece.due))
    if row.assigned is not None and piece.assigned is not None and row.assigned != piece.assigned:
        out.append(EntryFact("assigned_differs", row.assigned, piece.assigned))
    if piece.words:
        for other in in_list(piece, rows, picks):
            if (
                other.assignment_id != row.assignment_id
                and other.due != row.due
                and holds_words(piece.words, other.words)
            ):
                out.append(EntryFact("also_saved_in", about=other.assignment_id))
    return out


# ------------------------------------------------------------------ the defaults


def defaults(
    pieces: Sequence[Piece],
    groups: Mapping[tuple[str, str], Sequence[Piece]],
    rows: Mapping[str, SavedRow],
    picks: Iterable[EarlierPick],
    stored: Mapping[str, Destination],
    writes_nothing: Callable[[Piece, str], bool],
) -> dict[str, dict[str, Any]]:
    """The two preselections for pieces with no stored destination: "Already saved" for one exact
    match landing on which writes nothing, and a lone piece with nothing listed or linked on new
    slot 1. Two pieces never start on one assignment. A piece read from a teacher's note is
    preselected "Already saved" only on the one assignment holding its words and school day;
    with none it is never preselected "Already saved": its class, title, due date and words
    don't tell one week's note from another's. An assignment listed only as saved under another
    title (``saved_under_another_title``), only as an earlier occurrence of a teacher's note
    (``earlier_occurrence``), or only for the card as it was read (``listed``), is never
    preselected, and a lone piece with one listed starts on no choice: the family answers same
    or new. A lone piece the evidence can't tell from saved homework (``unsure``) starts on
    no choice too."""
    picks = list(picks)
    candidates: dict[str, str] = {}
    for piece in pieces:
        if piece.name in stored:
            continue
        if note_of(piece) is not None:
            noted = sorted(
                r.assignment_id for r in listed_among(piece, rows) if holds_note(piece, r)
            )
            if len(noted) == 1 and writes_nothing(piece, noted[0]):
                candidates[piece.name] = noted[0]
            continue
        options = [
            r
            for r in listed_among(piece, rows)
            if same_name_in_window(piece, r) or holds_note(piece, r)
        ] + linked_by_name(piece, picks, rows)
        exact = sorted(
            {
                r.assignment_id
                for r in options
                if holds_words(piece.words, r.words)
                and r.due == piece.due
                and r.assigned == piece.assigned
            }
        )
        if len(exact) == 1 and writes_nothing(piece, exact[0]):
            candidates[piece.name] = exact[0]
    out: dict[str, dict[str, Any]] = {}
    by_target: dict[str, list[str]] = {}
    for name, target in candidates.items():
        by_target.setdefault(target, []).append(name)
    taken = {assignment_of(value) for value in stored.values()}
    for target, names in by_target.items():
        if len(names) == 1 and target not in taken:
            [name] = names
            piece = next(p for p in pieces if p.name == name)
            same = rows[target].pair == piece.pair or holds_note(piece, rows[target])
            kind = "existing" if same else "linked"
            out[name] = beside_listed(piece, {kind: target}, rows, picks)
    for group in groups.values():
        if len(group) != 1:
            continue
        [piece] = group
        if piece.name in stored or piece.name in out:
            continue
        if (
            not listed_among(piece, rows)
            and not linked(piece, picks, rows)
            and not unsure(piece, rows.values())
        ):
            out[piece.name] = {"new": 1}
    return out


# ------------------------------------------------------------------ units


def units(pieces: Sequence[Piece], mapping: Mapping[str, Destination]) -> list[tuple[str, ...]]:
    """The smallest sets closed under "same destination" and "one row's pieces"."""
    parent = {p.name: p.name for p in pieces}

    def find(name: str) -> str:
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    by_dest: dict[tuple[str, ...], str] = {}
    by_key: dict[str, str] = {}
    for piece in sorted(pieces, key=lambda p: p.name):
        if piece.name in mapping:
            key = dest_key(piece, mapping[piece.name])
            if key in by_dest:
                parent[find(piece.name)] = find(by_dest[key])
            else:
                by_dest[key] = piece.name
        if piece.key in by_key:
            parent[find(piece.name)] = find(by_key[piece.key])
        else:
            by_key[piece.key] = piece.name
    grouped: dict[str, list[str]] = {}
    for piece in pieces:
        grouped.setdefault(find(piece.name), []).append(piece.name)
    return sorted(tuple(sorted(names)) for names in grouped.values())


def unit_name(unit: Sequence[str]) -> str:
    """A unit's name: its sorted piece names joined by "+"."""
    return "+".join(sorted(unit))


# ------------------------------------------------------------------ dates and kind, per destination


@dataclasses.dataclass(frozen=True)
class DateQuestion:
    """A due or assigned date a destination asks for, with nothing preselected."""

    kind: str
    subject: str
    options: tuple[tuple[str, date], ...]
    """``(as_saved, day)`` for the saved date, ``(piece_date, day)`` for each piece's."""
    pieces: tuple[str, ...]
    no_date: bool = False
    """Whether the question also offers keeping no due date, answered ``NO_DUE``: asked where
    a teacher's note sets a date and the saved assignment chosen for it has none."""


NO_DUE: Final = "none"
"""The stored answer of a due-date question that keeps the saved assignment with no due date."""


DUE_OR_NONE: Final = "due_or_none"
"""How a due-date question that offers keeping no due date is named while it is open
(``open_name``): its answer decides whether saving writes anything, so a page shows the
answer before a Save applies it."""


def open_name(question: DateQuestion) -> str:
    """How a date question is named among a destination's open questions: by its kind, or
    ``DUE_OR_NONE`` where it offers keeping no due date."""
    return DUE_OR_NONE if question.no_date else question.kind


def date_values(question: DateQuestion) -> tuple[str, ...]:
    """Each answer a date question takes, as it is stored: ``NO_DUE`` first where it is
    offered, then each date it offers."""
    days = tuple(day.isoformat() for _, day in question.options)
    return (NO_DUE, *days) if question.no_date else days


def keeps_no_due(questions: Iterable[DateQuestion], answers: Mapping[tuple[str, str], Any]) -> bool:
    """Whether a due-date question among these is answered with keeping no due date."""
    return any(
        q.kind == "due" and q.no_date and answers.get((q.kind, q.subject)) == NO_DUE
        for q in questions
    )


def from_note_alone(piece: Piece) -> bool:
    """Whether a piece's due date is the deadline the teacher's note it was read from
    settles, with no date the family set in its place."""
    task = None if piece.reading is None else piece.reading.teacher_note
    return task is not None and piece.due is not None and piece.due == task.deadline


def undated_landing(piece: Piece) -> Piece:
    """A piece read from a teacher's note as it lands where the family keeps no due date:
    its reading without the deadline the note settles and without the note's claim of it."""
    if piece.reading is None or piece.reading.teacher_note is None:
        return piece
    return dataclasses.replace(piece, reading=intake.without_note_deadline(piece.reading))


def subject_for(dest: tuple[str, ...], names: Iterable[str]) -> str:
    """A destination's question subject: the destination and its sorted piece names. A new
    slot is named by its slot alone, its piece names telling it apart, so a correction of the
    class or title never orphans an answer about it."""
    return json.dumps([list(answer_dest(dest)), sorted(names)], separators=(",", ":"))


def answer_dest(dest: tuple[str, ...]) -> tuple[str, ...]:
    """A destination as an answer's subject names it: an assignment by its id, a new slot by
    its number."""
    return ("new", dest[3]) if dest[0] == "new" else dest


def subject_now(subject: str) -> str:
    """A stored subject in the form ``subject_for`` gives: a new slot's subject written with its
    class and title reads as its slot alone; any other is returned as it is."""
    try:
        dest, names = json.loads(subject)
    except (ValueError, TypeError):
        return subject
    if not isinstance(dest, list) or len(dest) != 4 or dest[0] != "new":
        return subject
    return json.dumps([["new", dest[3]], names], separators=(",", ":"))


def family_dated(piece: Piece) -> bool:
    """Whether a piece read from a teacher's note has a due date the family set or cleared:
    one other than the deadline the note settles, none where it settles one included."""
    task = None if piece.reading is None else piece.reading.teacher_note
    return task is not None and piece.due != task.deadline


def gives_a_date(piece: Piece, row: SavedRow | None) -> bool:
    """Whether a card's due date is in play where it goes: every date a card has, except the
    own, untouched date of a teacher's note the saved assignment already holds. A date the
    family set on a card is in play, held or not."""
    if piece.due is None:
        return False
    return row is None or not holds_note(piece, row) or family_dated(piece)


def lone_held_edit(members: Sequence[Piece], row: SavedRow | None) -> bool:
    """Whether the one card going to a saved assignment is a teacher's note it already holds
    with a due date the family set or cleared: that date is written with no question,
    whatever the saved one."""
    return (
        row is not None
        and len(members) == 1
        and holds_note(members[0], row)
        and family_dated(members[0])
    )


def dates_in_play(members: Sequence[Piece], row: SavedRow | None) -> tuple[tuple[str, date], ...]:
    """The due dates in play for a destination, the same in every order of its cards and for
    a saved assignment or a new one: the saved assignment's date where it has one
    (``as_saved``), then in order each other date a card gives (``piece_date``,
    ``gives_a_date``). The due-date question and the date written both read this one list."""
    saved = () if row is None or row.due is None else (row.due,)
    given = sorted({p.due for p in members if p.due is not None and gives_a_date(p, row)})
    return (
        *(("as_saved", day) for day in saved),
        *(("piece_date", day) for day in given if day not in saved),
    )


AMONG: Final = "among:"
"""How the digest of the answers a due-date answer was chosen among begins
(``offered_digest``), which tells it from a digest of corrections."""


def offered_digest(values: Iterable[str]) -> str:
    """The digest a due-date answer is stored with: of the set of answers it was chosen
    among, whatever their order, so the answer stands only while that set is offered."""
    text = json.dumps(sorted(set(values)), separators=(",", ":"))
    return AMONG + hashlib.sha256(text.encode()).hexdigest()[:12]


CLEARED_SHOWN: Final = "cleared:"
"""How a page names, before a due-date question's field, what it signs of the question's
clearings (``clearing_of``), and how that value itself begins, which tells it from a date."""


def clearing_key(subject: str) -> str:
    """What the clearings of a due-date question are counted under: the saved assignment it is
    about, whichever cards go there, or a new slot's whole subject."""
    now = subject_now(subject)
    try:
        dest = json.loads(now)[0]
    except (ValueError, TypeError, IndexError, KeyError):
        return now
    saved = isinstance(dest, list) and dest[:1] == ["id"]
    return json.dumps(dest, separators=(",", ":")) if saved else now


def clearing_of(subject: str, cleared: Mapping[str, str]) -> frozenset[str]:
    """The clearings counted for a due-date question (``clearing_key``), as one value beside the
    answers it offers; none where nothing of it was cleared. An answer is kept and signed with
    it, so one from a page drawn before a clearing never stands after it."""
    count = cleared.get(clearing_key(subject))
    return frozenset() if count is None else frozenset({CLEARED_SHOWN + count})


def set_offered(question: DateQuestion, cleared: Mapping[str, str]) -> str:
    """The digest of the answers a due-date question offers as it is asked, with its clearings
    so far (``clearing_of``): the one an answer to it is kept with."""
    return offered_digest([*date_values(question), *clearing_of(question.subject, cleared)])


def chosen_among(digest: str, question: DateQuestion, cleared: Mapping[str, str]) -> bool:
    """Whether a due-date answer stored with this digest stands for the question as it is
    offered: its digest is of exactly the answers the question offers, with no clearing of it
    since (``set_offered``). An answer stored with a digest that names no set of answers, as
    one kept before the sets were recorded, stands for none, so its question is asked."""
    return digest == set_offered(question, cleared)


def shared_due(kind: str, subject: str) -> bool:
    """Whether an answer is the due date of a destination of two or more cards."""
    return kind == "due" and len(answer_names(kind, subject)) > 1


def date_questions(
    dest: tuple[str, ...], members: Sequence[Piece], row: SavedRow | None
) -> list[DateQuestion]:
    """The due date asked where the dates in play differ (``dates_in_play``), and the assigned
    date asked where a saved one differs from a piece's or the pieces differ. A piece read from
    a teacher's note the saved one holds by its words and school day asks no due date for its
    own date: the saved one's stands; a date the family set on it is asked beside the others,
    except on a lone held card (``lone_held_edit``). Where the saved one has no due date and
    the one date in play is the deadline a teacher's note settles, the due date is asked with
    that date beside keeping no due date (``DateQuestion.no_date``); a card read from the
    school's list fills the date with no question."""
    out: list[DateQuestion] = []
    names = tuple(sorted(p.name for p in members))
    subject = subject_for(dest, names)
    play = dates_in_play(members, row)
    dues = [] if lone_held_edit(members, row) else [day for tag, day in play if tag != "as_saved"]
    giving = [p for p in members if gives_a_date(p, row)]
    if row is not None and row.due is not None and dues:
        out.append(DateQuestion("due", subject, play, names))
    elif row is not None and len(dues) == 1 and all(from_note_alone(p) for p in giving):
        out.append(DateQuestion("due", subject, play, names, no_date=True))
    elif len(dues) > 1:
        out.append(DateQuestion("due", subject, play, names))
    days = sorted({p.assigned for p in members if p.assigned is not None})
    if (
        row is not None
        and row.assigned is not None
        and days
        and (len(days) > 1 or days[0] != row.assigned)
    ):
        day_options = (
            ("as_saved", row.assigned),
            *(("piece_date", d) for d in days if d != row.assigned),
        )
        out.append(DateQuestion("assigned", subject, day_options, names))
    elif len(days) > 1:
        out.append(DateQuestion("assigned", subject, tuple(("piece_date", d) for d in days), names))
    return out


def date_answered(question: DateQuestion, answers: Mapping[tuple[str, str], Any]) -> bool:
    """Whether a date question's stored answer is one of the answers it offers; an answer
    given for options a correction changed is no answer."""
    return answers.get((question.kind, question.subject)) in date_values(question)


def written_dates(
    members: Sequence[Piece],
    row: SavedRow | None,
    questions: Sequence[DateQuestion],
    answers: Mapping[tuple[str, str], Any],
) -> tuple[date | None, date | None, bool]:
    """The due and assigned dates saving writes, and whether every date question is answered;
    an unanswered due date counts as the saved one, none where there is none. With no
    question the due date is the one date in play (``dates_in_play``), whichever card gives
    it; a lone held card's date the family set or cleared (``lone_held_edit``); and none
    where every card is a teacher's note the saved one holds, no card gives a date and the
    family cleared one. A due-date question that offers keeping no due date writes none
    while it is open and where that is its answer."""
    ready = True
    play = dates_in_play(members, row)
    cleared = (
        row is not None
        and all(holds_note(p, row) for p in members)
        and any(family_dated(p) for p in members)
        and not any(gives_a_date(p, row) for p in members)
    )
    due: date | None
    if lone_held_edit(members, row):
        due = members[0].due
    elif cleared:
        due = None
    elif row is not None and row.due is not None:
        due = row.due
    else:
        due = play[0][1] if len(play) == 1 else None
    assigned = (
        row.assigned
        if row is not None and row.assigned is not None
        else next((p.assigned for p in members if p.assigned), None)
    )
    for question in questions:
        got = answers.get((question.kind, question.subject))
        chosen = next((d for _, d in question.options if d.isoformat() == got), None)
        if question.no_date and chosen is None:
            due = None
            ready = ready and got == NO_DUE
        elif chosen is None:
            ready = False
        elif question.kind == "due":
            due = chosen
        else:
            assigned = chosen
    return due, assigned, ready


def typed_titles(members: Iterable[Piece]) -> tuple[str, ...]:
    """Each different title the family typed on these pieces: a piece's title where it isn't the
    title as read. A card matched with no title typed adds none."""
    return tuple(
        sorted(
            {
                piece.title
                for piece in members
                if piece.as_read is not None and piece.title != piece.as_read.title
            }
        )
    )


def title_key(course: str, title: str) -> tuple[str, str]:
    """A class and title as the title questions alone compare them: as the record matches names
    (``intake.pair``), the title's case set aside. Matching itself keeps the case."""
    named, words = intake.pair(course, title)
    return named, words.casefold()


def typed_rename(members: Sequence[Piece], row: SavedRow | None) -> str | None:
    """The one title typed on the cards going to the saved assignment ``row``, where saving would
    change that assignment's title, a change of case included. None for a new assignment, with no
    title or two titles typed, and for a typed title identical to ``row``'s own."""
    typed = typed_titles(members)
    if row is None or len(typed) != 1 or intake.pair(row.course, typed[0]) == row.pair:
        return None
    return typed[0]


def title_holder(
    members: Sequence[Piece], row: SavedRow | None, rows: Mapping[str, SavedRow]
) -> SavedRow | None:
    """The different saved assignment of its class that holds the title typed to rename the saved
    assignment ``row`` (``typed_rename``), whatever its dates and the title's case."""
    typed = typed_rename(members, row)
    if row is None or typed is None:
        return None
    named = title_key(row.course, typed)
    return next(
        (
            other
            for _, other in sorted(rows.items(), key=lambda item: item[0])
            if other.assignment_id != row.assignment_id
            and title_key(other.course, other.title) == named
        ),
        None,
    )


def title_taken(
    members: Sequence[Piece], row: SavedRow | None, rows: Mapping[str, SavedRow]
) -> bool:
    """Whether a different saved assignment of its class holds the title typed for ``row``
    (``title_holder``)."""
    return title_holder(members, row, rows) is not None


def titles_given_twice(
    destinations: Iterable[tuple[tuple[str, ...], Sequence[Piece]]], rows: Mapping[str, SavedRow]
) -> frozenset[str]:
    """The saved assignments, by id, that share a class and are each renamed to the same title by
    the cards going to them (``typed_rename``), the title's case set aside: saving both would leave
    two assignments under that title."""
    named: dict[tuple[str, str], set[str]] = {}
    for dest, members in destinations:
        row = rows.get(dest[1]) if dest[0] != "new" else None
        typed = typed_rename(members, row)
        if row is not None and typed is not None:
            named.setdefault(title_key(row.course, typed), set()).add(row.assignment_id)
    return frozenset(found for ids in named.values() if len(ids) > 1 for found in ids)


def renames_beside_new(
    destinations: Iterable[tuple[tuple[str, ...], Sequence[Piece]]],
    rows: Mapping[str, SavedRow],
    answers: Mapping[tuple[str, str], Any],
) -> frozenset[str]:
    """The saved assignments, by id, that the title typed to rename them (``typed_rename``) would
    leave with the class, title, due date and assigned date of a new assignment among these
    destinations, the title's case set aside."""
    given = list(destinations)

    def left(
        dest: tuple[str, ...], members: Sequence[Piece], row: SavedRow | None, title: str
    ) -> tuple[str, str, date | None, date | None]:
        asked = date_questions(dest, members, row)
        due, assigned, _ = written_dates(members, row, asked, answers)
        return (*title_key(members[0].course if row is None else row.course, title), due, assigned)

    new = {
        left(dest, members, None, members[0].title) for dest, members in given if dest[0] == "new"
    }
    found: set[str] = set()
    for dest, members in given:
        row = rows.get(dest[1]) if dest[0] != "new" else None
        typed = typed_rename(members, row)
        if row is not None and typed is not None and left(dest, members, row, typed) in new:
            found.add(row.assignment_id)
    return frozenset(found)


def proposed_title(
    members: Sequence[Piece],
    row: SavedRow | None,
    rows: Mapping[str, SavedRow],
    twice: frozenset[str] = frozenset(),
) -> str | None:
    """The title saving gives the saved assignment ``row``: the one title typed on the cards going
    there, where it names something other than the saved title (``typed_rename``). None for a new
    assignment, with no title typed, and for what is asked instead (``titles_asked``)."""
    typed = typed_rename(members, row)
    return None if typed is None or titles_asked(members, row, rows, twice) else typed


def titles_asked(
    members: Sequence[Piece],
    row: SavedRow | None,
    rows: Mapping[str, SavedRow],
    twice: frozenset[str] = frozenset(),
) -> bool:
    """Whether the title of the saved assignment ``row`` is asked, with nothing written: the cards
    going there carry two different typed titles, one that another saved assignment holds, or one
    ``twice`` names: the same post gives it another saved assignment of its class
    (``titles_given_twice``) or a new assignment of its dates (``renames_beside_new``)."""
    return row is not None and (
        len(typed_titles(members)) > 1
        or title_taken(members, row, rows)
        or row.assignment_id in twice
    )


@dataclasses.dataclass(frozen=True)
class KindQuestion:
    """ "Homework or task?" for one destination, with nothing preselected."""

    subject: str
    pieces: tuple[str, ...]
    kind: str = "kind"


def kind_question(
    dest: tuple[str, ...], members: Sequence[Piece], row: SavedRow | None, kinds: Mapping[str, str]
) -> KindQuestion | None:
    """Asked when the pieces' rows chose different kinds, or a chosen kind differs from the saved
    assignment's. A kind left unchosen is no choice."""
    names = [p.name for p in members]
    chosen = {kinds[n] for n in names if n in kinds}
    if len(chosen) > 1 or (
        row is not None and row.kind is not None and any(k != row.kind for k in chosen)
    ):
        return KindQuestion(subject_for(dest, names), tuple(sorted(names)))
    return None


def destination_kind(
    dest: tuple[str, ...],
    members: Sequence[Piece],
    row: SavedRow | None,
    kinds: Mapping[str, str],
    answers: Mapping[tuple[str, str], Any],
) -> tuple[str | None, bool]:
    """The kind saving writes there, and whether its question, if any, is answered."""
    question = kind_question(dest, members, row, kinds)
    if question is None:
        chosen = {kinds[p.name] for p in members if p.name in kinds}
        return (next(iter(chosen)) if chosen else None), True
    got = answers.get(("kind", question.subject))
    return (got if got in KINDS else None), got in KINDS


def kind_left(
    dest: tuple[str, ...],
    members: Sequence[Piece],
    row: SavedRow | None,
    kinds: Mapping[str, str],
    answers: Mapping[tuple[str, str], Any],
) -> str | None:
    """The kind the assignment has once saving there is done: the kind chosen, else the saved
    assignment's own, else on a new assignment the kind its lead card's title reads as. None while
    its kind question waits. An answer equal to the kind shown leaves it unchanged."""
    written, answered = destination_kind(dest, members, row, kinds, answers)
    if written is not None or not answered:
        return written
    if row is not None:
        return row.kind
    lead = min(members, key=lambda piece: piece.name)
    return None if lead.reading is None else lead.reading.kind.value


# ------------------------------------------------------------------ copies from another assignment


def words_left(
    row: SavedRow,
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    saved: Mapping[str, str],
) -> frozenset[str]:
    """The row's words less every word of this review's pieces saved or mapped to it."""
    brought: set[str] = set()
    for piece in pieces:
        if saved.get(piece.name) == row.assignment_id:
            brought |= piece.words
        value = mapping.get(piece.name)
        if value is not None and assignment_of(value) == row.assignment_id:
            brought |= piece.words
    return frozenset(row.words - brought)


def holders(
    piece: Piece,
    destination: str,
    dates: Iterable[date | None],
    rows: Mapping[str, SavedRow],
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    saved: Mapping[str, str],
) -> list[str]:
    """Other same-name assignments due on the destination's dates whose words, less this
    review's, hold the piece's words."""
    wanted = set(dates)
    out = []
    for row in sorted(rows.values(), key=lambda r: r.assignment_id):
        if row.assignment_id == destination or row.pair != piece.pair or row.due not in wanted:
            continue
        if holds_words(piece.words, words_left(row, pieces, mapping, saved)):
            out.append(row.assignment_id)
    return out


# ------------------------------------------------------------------ validation


@dataclasses.dataclass(frozen=True)
class Refusal:
    """Why a unit can't save: two split pieces in one destination, or a copy of another
    assignment's words."""

    kind: str
    """``split_siblings`` or ``copy``."""
    pieces: tuple[str, ...]
    named: tuple[str, ...]
    """For a copy: the destination and the assignment whose words it would copy."""


@dataclasses.dataclass(frozen=True)
class UnitCheck:
    """One unit's refusals, open questions and readiness."""

    unit: tuple[str, ...]
    refusals: tuple[Refusal, ...]
    questions: tuple[DateQuestion, ...]
    ready: bool
    unanswered: tuple[str, ...]
    stale: tuple[str, ...]
    kind_questions: tuple[KindQuestion, ...] = ()


@dataclasses.dataclass(frozen=True)
class Validation:
    """Every unit's check, and each destination's pieces."""

    units: tuple[UnitCheck, ...]
    destinations: dict[tuple[str, ...], tuple[str, ...]]

    def of(self, name: str) -> UnitCheck:
        """The check of the unit holding this piece."""
        return next(u for u in self.units if name in u.unit)


def validate(
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    rows: Mapping[str, SavedRow],
    picks: Iterable[EarlierPick],
    saved: Mapping[str, str],
    answers: Mapping[tuple[str, str], Any],
    instruction_ready: Callable[[tuple[str, ...], Sequence[Piece]], bool] = lambda d, m: True,
    kinds: Mapping[str, str] | None = None,
) -> Validation:
    """Each unit's refusals and open questions, as one pure function of the mapping and the
    record. Saved pieces aren't checked, but their words count when telling a copy."""
    picks = list(picks)
    kinds = dict(kinds or {})
    by_name = {p.name: p for p in pieces}
    open_pieces = [p for p in pieces if p.name not in saved]
    live: dict[str, Destination] = {}
    stale: set[str] = set()
    for piece in open_pieces:
        value = mapping.get(piece.name)
        if value is None:
            continue
        if offerable(piece, value, rows, picks):
            live[piece.name] = value
        else:
            stale.add(piece.name)
    dests: dict[tuple[str, ...], list[str]] = {}
    for name, value in sorted(live.items()):
        dests.setdefault(dest_key(by_name[name], value), []).append(name)
    given = [(dest, [by_name[n] for n in names]) for dest, names in dests.items()]
    twice = titles_given_twice(given, rows) | renames_beside_new(given, rows, answers)
    results = []
    for unit in units(open_pieces, live):
        refusals: list[Refusal] = []
        questions: list[DateQuestion] = []
        kind_questions: list[KindQuestion] = []
        unanswered = tuple(n for n in unit if n not in live)
        ready = not unanswered and not any(n in stale for n in unit)
        for dest in sorted({dest_key(by_name[n], live[n]) for n in unit if n in live}):
            members = [by_name[n] for n in dests[dest]]
            siblings: dict[str, list[str]] = {}
            for member in members:
                if member.split:
                    siblings.setdefault(member.key, []).append(member.name)
            for names in siblings.values():
                if len(names) > 1:
                    refusals.append(Refusal("split_siblings", tuple(sorted(names)), ()))
            row = rows.get(dest[1]) if dest[0] != "new" else None
            asked = date_questions(dest, members, row)
            questions += asked
            due, _, dates_ready = written_dates(members, row, asked, answers)
            ready = ready and dates_ready
            kind_asked = kind_question(dest, members, row, kinds)
            if kind_asked is not None:
                kind_questions.append(kind_asked)
                ready = ready and answers.get(("kind", kind_asked.subject)) in KINDS
            ready = ready and instruction_ready(dest, members)
            ready = ready and not titles_asked(members, row, rows, twice)
            if row is not None:
                for member in sorted(members, key=lambda p: p.name):
                    if holds_words(member.words, row.words):
                        continue
                    found = holders(
                        member, row.assignment_id, {row.due, due}, rows, pieces, live, saved
                    )
                    if found:
                        refusals.append(
                            Refusal("copy", (member.name,), (row.assignment_id, found[0]))
                        )
        results.append(
            UnitCheck(
                tuple(unit),
                tuple(refusals),
                tuple(questions),
                ready and not refusals,
                unanswered,
                tuple(sorted(stale & set(unit))),
                tuple(kind_questions),
            )
        )
    return Validation(tuple(results), {d: tuple(n) for d, n in dests.items()})


# ------------------------------------------------------------------ offers


def fresh_slots(
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    name: tuple[str, str],
    count: int,
    rows: Mapping[str, SavedRow] | None = None,
    picks: Iterable[EarlierPick] = (),
) -> list[int]:
    """New slots of a name group numbered after the highest the mapping uses. With ``rows``,
    an answer that does not stand beside its card's list (``stands_beside``) uses no slot."""
    picks = list(picks)
    by_name = {p.name: p for p in pieces}
    used = {
        int(v["new"])
        for n, v in mapping.items()
        if "new" in v
        and n in by_name
        and by_name[n].pair == name
        and (rows is None or stands_beside(by_name[n], v, rows, picks))
    }
    top = max(used, default=0)
    return [top + i for i in range(1, count + 1)]


@dataclasses.dataclass(frozen=True)
class Offer:
    """A change of destinations that clears a refusal, shown whole and stored only when posted."""

    changes: tuple[tuple[str, str], ...]
    """(piece name, destination JSON), sorted by piece name."""
    moved_from: tuple[tuple[str, str | None], ...]


def closure(
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    unit: UnitCheck,
    check: Callable[[Mapping[str, Destination]], Validation],
    rows: Mapping[str, SavedRow] | None = None,
    picks: Iterable[EarlierPick] = (),
) -> dict[str, Destination]:
    """Every piece a refusal names moved to a new slot of its own, again for any unit that
    becomes refused, until none is. With ``rows``, each new slot is made as its card offers it
    (``beside_listed``)."""
    picks = list(picks)
    by_name = {p.name: p for p in pieces}
    moved_mapping: dict[str, Destination] = {k: dict(v) for k, v in mapping.items()}
    todo = sorted({n for r in unit.refusals for n in r.pieces})
    moved: set[str] = set()
    for _ in range(len(pieces) + 1):
        for name in todo:
            if name not in moved:
                [slot] = fresh_slots(pieces, moved_mapping, by_name[name].pair, 1, rows, picks)
                moved_mapping[name] = (
                    {"new": slot}
                    if rows is None
                    else beside_listed(by_name[name], {"new": slot}, rows, picks)
                )
                moved.add(name)
        result = check(moved_mapping)
        todo = sorted({n for u in result.units for r in u.refusals for n in r.pieces} - moved)
        if not todo:
            return moved_mapping
    msg = "moving refused pieces to new slots didn't end"
    raise AssertionError(msg)


def offers(
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    unit: UnitCheck,
    entry_values: Mapping[str, Sequence[str]],
    check: Callable[[Mapping[str, Destination]], Validation],
    rows: Mapping[str, SavedRow] | None = None,
    picks: Iterable[EarlierPick] = (),
) -> list[Offer]:
    """Changes that clear the refused unit and refuse no other, the move to new slots always
    among them, fewest pieces changed first; at most ``MOST_OFFERS``. A piece counts as changed
    where its destination differs apart from the list it names, and the move's new slots are
    made as each card offers them (``rows``, ``picks``, ``closure``)."""
    refused_before = {u.unit for u in check(mapping).units if u.refusals}

    def good(changed: Mapping[str, Destination]) -> bool:
        return not any(
            u.refusals and (set(u.unit) & set(unit.unit) or u.unit not in refused_before)
            for u in check(changed).units
        )

    def place(value: Destination | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return {key: kept for key, kept in value.items() if key not in LIST_KEYS}

    def as_offer(changed: Mapping[str, Destination]) -> Offer:
        names = sorted(
            n for n in set(changed) | set(mapping) if place(changed.get(n)) != place(mapping.get(n))
        )
        return Offer(
            tuple((n, value_json(changed[n])) for n in names),
            tuple((n, value_json(mapping[n]) if n in mapping else None) for n in names),
        )

    out: list[Offer] = []
    for name in sorted({n for r in unit.refusals for n in r.pieces}):
        for value in entry_values.get(name, ()):
            if not value or (name in mapping and value == value_json(mapping[name])):
                continue
            changed: dict[str, Destination] = {k: dict(x) for k, x in mapping.items()}
            changed[name] = value_of(value)
            if good(changed):
                out.append(as_offer(changed))
    moved = as_offer(closure(pieces, mapping, unit, check, rows, picks))
    ranked = sorted({o for o in out if o != moved}, key=lambda o: (len(o.changes), o.changes))
    return sorted([*ranked[: MOST_OFFERS - 1], moved], key=lambda o: (len(o.changes), o.changes))


# ------------------------------------------------------------------ new-slot ids


def _slot_tag(course: str, title: str, names: Sequence[str], salt: int) -> str:
    digest = hashlib.sha256(json.dumps([course, title, sorted(names), salt]).encode()).hexdigest()
    return "s4:" + digest[:16]


def slot_occurrence(course: str, title: str, names: Iterable[str], on_record: Iterable[str]) -> str:
    """The occurrence tag of a new slot's assignment: over the class, the title and the sorted
    piece names, with the smallest salt whose id isn't on record."""
    taken = set(on_record)
    pieces = sorted(names)
    salt = 0
    while intake.identity(course, title, _slot_tag(course, title, pieces, salt)) in taken:
        salt += 1
    return _slot_tag(course, title, pieces, salt)


def slot_id(course: str, title: str, names: Iterable[str], on_record: Iterable[str]) -> str:
    """The id a new slot's assignment is saved under. No random value enters it."""
    return intake.identity(course, title, slot_occurrence(course, title, names, on_record))


# ------------------------------------------------------------------ the group preview


@dataclasses.dataclass(frozen=True)
class PreviewEntry:
    """One destination of the group preview, with the digest a save rechecks."""

    unit: tuple[str, ...]
    dest: tuple[str, ...]
    kind: str
    """``existing``, ``linked``, ``found`` or ``new``."""
    stands_for: str | None
    pieces: tuple[str, ...]
    due: date | None
    assigned: date | None
    adds: tuple[str, ...]
    nothing_new: bool
    open_questions: tuple[str, ...]
    overlap: tuple[str, ...]
    defaulted_entries: tuple[tuple[str, tuple[str, ...]], ...]
    instruction_revision: int | None
    instruction_choice: tuple[str, ...] | None
    digest: str
    written_kind: str | None = None
    kind_from: str | None = None
    new_title: str | None = None
    """The title saving gives the saved assignment (``proposed_title``); None where it keeps its
    own."""
    beside_new: bool = False
    """Whether its typed title is asked because a new assignment of this review would share it
    (``renames_beside_new``)."""
    links: tuple[date, ...] = ()
    """The school days saving links to the saved assignment (``linked_days``); empty where it
    links none."""

    @property
    def writes_nothing(self) -> bool:
        """Whether saving writes nothing at all there: no homework and no school day linked."""
        return self.nothing_new and not self.links


def notes_landing(piece: Piece) -> tuple[tuple[str, date, str], ...]:
    """Each teacher's note a card lands with, once for the class the card has and once for the
    class the note was read under where that is another (``intake.noted_as``): the note the card
    was read from, and each joined note the family selected. Both what a page says saving links
    (``linked_days``) and what a save remembers read it."""
    if piece.reading is None:
        return ()
    selected = {source.tag for source in piece.noted}
    joined = [task for task in piece.reading.joined_notes if note_tag(task) in selected]
    return (
        *own_note(piece),
        *(noted for task in joined for noted in intake.noted_as(task, piece.pair[0])),
    )


def linked_days(members: Sequence[Piece], row: SavedRow | None) -> tuple[date, ...]:
    """The school days saving links to a saved assignment, in date order: the day of each
    teacher's note the cards land with (``notes_landing``) that the record does not have there
    for each of the note's classes (``SavedRow.records``), once whatever the number of classes.
    Saving leaves each of those days on the assignment, with the words where it keeps them for
    the first time and remembered beside them otherwise, with each class that is not the
    assignment's own. Empty for a new assignment and for cards that land with no note."""
    if row is None:
        return ()
    landing = {noted for piece in members for noted in notes_landing(piece)}
    return tuple(sorted({noted[1] for noted in landing if not row.records(noted)}))


def keeps_note_words(piece: Piece, row: SavedRow) -> bool:
    """Whether a saved assignment keeps the words of the teacher's note a piece was read from,
    under any school day and whatever its class and title: choosing it for the note is about
    this occurrence of the note alone."""
    noted = note_of(piece)
    return noted is not None and any(words == noted[0] for words, _ in row.noted)


def digest_of(fields: Mapping[str, Any]) -> str:
    """The SHA-256 of a preview entry's fields in canonical JSON."""
    text = json.dumps(fields, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def preview(
    validation: Validation,
    pieces: Sequence[Piece],
    mapping: Mapping[str, Destination],
    rows: Mapping[str, SavedRow],
    answers: Mapping[tuple[str, str], Any],
    defaulted: Iterable[str],
    entry_ids: Mapping[str, Sequence[str]],
    instructions: Callable[
        [tuple[str, ...], Sequence[Piece]], tuple[int | None, tuple[str, ...] | None]
    ] = lambda d, m: (None, None),
    picks: Iterable[EarlierPick] = (),
    kinds: Mapping[str, str] | None = None,
    writes_nothing: Callable[[Piece, str], bool] = lambda p, t: True,
) -> list[PreviewEntry]:
    """One entry per chosen destination. "Nothing new" holds only when saving writes no
    homework there: no words, no date moved or filled, no kind, no title, no open question.
    The school days saving links to the saved assignment are named apart (``linked_days``)
    and enter the digest only where there are any, so saving writes nothing at all only
    where both say so (``PreviewEntry.writes_nothing``). Where
    the family keeps no due date for a teacher's note, the record's test reads the note as it
    lands then, without its deadline (``undated_landing``). Its digest
    holds everything its lines read: the dates, words and proposed title it writes, the kind the
    assignment is left with (``kind_left``), and of the saved row it lands on, the dates, words,
    kind, class and title its lines name, and whether
    saving writes nothing there, so a saved row changed elsewhere since the page makes the save
    ask again."""
    picks = list(picks)
    kinds = dict(kinds or {})
    by_name = {p.name: p for p in pieces}
    defaulted = set(defaulted)
    given = [(dest, [by_name[n] for n in names]) for dest, names in validation.destinations.items()]
    beside_new = renames_beside_new(given, rows, answers)
    twice = titles_given_twice(given, rows) | beside_new
    out = []
    for dest, names in sorted(validation.destinations.items()):
        members = [by_name[n] for n in names]
        unit = validation.of(names[0])
        target = None if dest[0] == "new" else dest[1]
        row = rows.get(target) if target else None
        asked = [q for q in unit.questions if q.subject == subject_for(dest, names)]
        due, assigned, _ = written_dates(members, row, asked, answers)
        words = frozenset().union(*(m.words for m in members))
        adds = tuple(sorted(words - (row.words if row else frozenset())))
        written_kind, _ = destination_kind(dest, members, row, kinds, answers)
        kind_asked = kind_question(dest, members, row, kinds)
        kind_change = row is not None and written_kind is not None and written_kind != row.kind
        revision, choice = instructions(dest, members)
        open_questions = tuple(open_name(q) for q in asked if not date_answered(q, answers))
        if kind_asked is not None and answers.get(("kind", kind_asked.subject)) not in KINDS:
            open_questions += ("kind",)
        if titles_asked(members, row, rows, twice):
            open_questions += ("title",)
        new_title = proposed_title(members, row, rows, twice)
        nothing_new = (
            row is not None
            and not adds
            and due == row.due
            and assigned == row.assigned
            and not kind_change
            and new_title is None
            and not open_questions
            and not (revision is not None and choice is None)
            and all(
                writes_nothing(
                    undated_landing(m) if keeps_no_due(asked, answers) else m, row.assignment_id
                )
                for m in members
            )
        )
        overlap = tuple(
            sorted(
                {
                    r.assignment_id
                    for m in members
                    if m.words
                    for r in in_list(m, rows, picks)
                    if r.assignment_id != target and holds_words(m.words, r.words)
                }
            )
        )
        defaults_here = tuple(
            (n, tuple(entry_ids.get(n, ()))) for n in sorted(names) if n in defaulted
        )
        fields = {
            "dest": list(dest),
            "pieces": sorted(names),
            "due": due,
            "assigned": assigned,
            "adds": list(adds),
            "row": None
            if row is None
            else [row.due, row.assigned, sorted(row.words), row.kind, row.course, row.title],
            "nothing_new": nothing_new,
            "revision": revision,
            "choice": None if choice is None else sorted(choice),
            "defaulted": [[n, list(ids)] for n, ids in defaults_here],
            "kind": kind_left(dest, members, row, kinds, answers),
            "kind_asked": kind_asked is not None,
        }
        if new_title is not None:
            fields["new_title"] = new_title
        links = linked_days(members, row)
        if links:
            fields["links"] = [day.isoformat() for day in links]
        out.append(
            PreviewEntry(
                unit.unit,
                dest,
                dest_kind(mapping[names[0]]),
                target,
                tuple(sorted(names)),
                due,
                assigned,
                adds,
                nothing_new,
                open_questions,
                overlap,
                defaults_here,
                revision,
                choice,
                digest_of(fields),
                written_kind,
                None if row is None else row.kind,
                new_title,
                row is not None and row.assignment_id in beside_new,
                links,
            )
        )
    return out


# ------------------------------------------------------------------ pieces from the readings

_DAY = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def typed_day(value: str) -> date | None:
    """A typed date, in ISO form or as the portal writes it (month/day/year); else None."""
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        found = _DAY.search(value)
        if found is None:
            return None
        try:
            return date(int(found.group(3)), int(found.group(1)), int(found.group(2)))
        except ValueError:
            return None


Corrections = Mapping[str, Mapping[str, str | None]]
"""Typed corrections by key and field. A row's key holds its class, title and instruction
texts, and the words typed for each of its cards read with none (``WORDLESS_FIELD``);
``date:{piece name}`` holds that piece's due and assigned dates. A text's removal, and an
assigned date given as none, are ``None``."""

ROW_FIELDS: Final = ("course", "title")
"""A row's corrected text fields besides its instruction texts."""
PIECE_DATES: Final = ("due", "assigned")
"""A piece's corrected dates, each setting exactly the date it names."""
OLD_DATES: Final = ("footer", "heading")
"""The date fields of saved progress of shape 3: the due line, and the day heading, which
``date_target`` maps."""
DATE_FIELDS: Final = frozenset({*OLD_DATES, *PIECE_DATES})
"""The fields a parent corrects with a date."""
INSTRUCTION_FIELD: Final = re.compile(r"instruction:(0|[1-9][0-9]{0,3})")
"""One instruction text's field: ``instruction:`` and the text's index among its row's
distinct texts as read."""
WORDLESS_FIELD: Final = re.compile(r"instruction:([0-9a-f]{64}):(0|[1-9][0-9]{0,3})")
"""The field of one card read with no instruction words whose instructions the reader wasn't
sure of: ``instruction:``, its screenshot's SHA-256 and its place in that screenshot's reading.
Its words are added to the piece holding that card, wherever its row's other cards and texts
fall."""


CORRECTION_MOST: Final = {
    "course": LINE_MOST,
    "title": TITLE_MOST,
    "instruction": INSTRUCTION_MOST,
    "footer": LINE_MOST,
    "heading": LINE_MOST,
    "due": LINE_MOST,
    "assigned": LINE_MOST,
}
"""The most characters of a typed correction, by field, counted in code points: as many as a
reading holds there, so any reading can be corrected whole. A posted correction, saved progress
and a reopened review hold to it; the page's boxes name no length, so a paste reaches Blossom
whole, and a longer correction is refused whole, never cut. Each instruction text takes the
instruction's limit."""


def dates_key(name: str) -> str:
    """The key a piece's own date corrections are kept under, apart from its row's fields."""
    return f"date:{name}"


def instruction_index(field: str) -> int | None:
    """The index of the instruction text a field corrects, or None for any other field."""
    found = INSTRUCTION_FIELD.fullmatch(field)
    return None if found is None else int(found.group(1))


def wordless_field(card: CardPlace) -> str:
    """The field of the Instructions box of a card read with no instruction words."""
    return f"instruction:{card.sha256}:{card.place}"


def wordless_card(field: str) -> CardPlace | None:
    """The card read with no instruction words a field adds words for, or None for any other
    field."""
    found = WORDLESS_FIELD.fullmatch(field)
    return None if found is None else CardPlace(found.group(1), int(found.group(2)))


def instruction_field(field: str) -> bool:
    """Whether a field is an Instructions box's: one text's, or one card's read with none."""
    return instruction_index(field) is not None or wordless_card(field) is not None


def field_most(field: str) -> int:
    """The most characters a field's correction takes; 0 for a field that takes none."""
    if instruction_field(field):
        return INSTRUCTION_MOST
    return CORRECTION_MOST.get(field, 0)


def row_texts(reading: Reading) -> tuple[str, ...]:
    """A reading's distinct instruction texts, in reading order, as its boxes index them."""
    return tuple(dict.fromkeys(i.text for i in reading.instructions))


def wordless_of(
    placed: Mapping[CardPlace, PlacedCard], cards: Iterable[CardPlace], *, unsure: bool = True
) -> tuple[CardPlace, ...]:
    """The cards among these read with no instruction words whose instructions the reader
    wasn't sure of, in their order; with ``unsure`` false, those it was sure of."""
    out = []
    for place in cards:
        found = placed.get(place)
        if found is None or found.card is None:
            continue
        card = found.card
        marked = "instruction" in card.uncertain_fields
        if not instruction_words(card.instruction) and marked == unsure:
            out.append(place)
    return tuple(out)


def unsure_texts_of(
    placed: Mapping[CardPlace, PlacedCard], cards: Iterable[CardPlace], texts: Sequence[str]
) -> tuple[tuple[CardPlace, int], ...]:
    """The cards among these read with instruction words whose instructions the reader wasn't
    sure of, in their order, each with the index among ``texts`` of the words it read (a card's
    instruction is its row's text as read, word for word)."""
    out = []
    for place in cards:
        found = placed.get(place)
        if found is None or found.card is None:
            continue
        card = found.card
        words = card.instruction
        if words in texts and "instruction" in card.uncertain_fields:
            out.append((place, texts.index(str(words))))
    return tuple(out)


def usable_correction(field: str, value: str | None) -> bool:
    """Whether a typed correction is one Blossom can use: text that isn't blank and fits
    within its field's limit, and for a date field, a date it can read. One it can't use
    answers nothing."""
    if value is None or not value.strip() or len(value) > field_most(field):
        return False
    return field not in DATE_FIELDS or typed_day(value) is not None


def date_target(reading: Reading | None, field: str) -> str | None:
    """Which date a date correction sets: the due date and the assigned date their own fields;
    the due line the due date; the day heading of saved progress of shape 3, the assigned date
    on a row read with one and the due date on a due card's row. None for a
    field that isn't a date."""
    if field in PIECE_DATES:
        return field
    if field == "footer":
        return "due"
    if field == "heading":
        return "assigned" if reading is not None and reading.assigned_on is not None else "due"
    return None


def settles_due(piece: "Piece", corrections: Corrections) -> bool:
    """Whether the piece has a correction Blossom can use that sets its due date, which
    answers which due date Blossom uses; one that sets the assigned date answers nothing of
    it."""
    typed = corrections.get(piece.key, {})
    own = corrections.get(dates_key(piece.name), {})
    return usable_correction("due", own.get("due")) or any(
        usable_correction(field, typed.get(field)) and date_target(piece.reading, field) == "due"
        for field in OLD_DATES
    )


def corrected(
    reading: Reading,
    fields: Mapping[str, str | None] | None,
    dates: Mapping[str, str | None] | None = None,
    texts: Sequence[str] = (),
    wordless: Sequence[CardPlace] = (),
    *,
    now: datetime,
) -> Reading:
    """The reading with the parent's corrections: its row's class and title, the kind its
    corrected title suggests, each instruction text replaced or removed by its index among
    ``texts``, the words typed for each of its own cards read with none (``wordless``) added,
    each text once, and its own due and assigned dates, the assigned date set to none where she
    said none was given. In saved progress of shape 3, an instruction correction replaces
    every text, or is added where none was read, and the due line and day heading set the
    dates ``date_target`` names. A correction Blossom can't use is passed over. A due date
    other than the one read is the family's entry, made at ``now``: on a reading made from a
    teacher's note through ``intake.with_family_deadline``, which also takes none where its
    own date is given as none; on any other reading through ``intake.family_due``, every
    claim the school gave kept at its own date and source. A due date given as none on a
    reading made from no note is passed over, and so is every instruction correction on one
    made from a teacher's note: a note's words have no box, so one kept for its row is another
    card's."""
    fields, dates = fields or {}, dates or {}
    if reading.teacher_note is not None:
        fields = {
            field: value
            for field, value in fields.items()
            if field != "instruction" and not instruction_field(field)
        }
    if not fields and not dates:
        return reading
    change: dict[str, Any] = {}
    for field in ROW_FIELDS:
        value = fields.get(field)
        if value is not None and usable_correction(field, value):
            change[field] = value.strip()
    if "title" in change:
        change["kind"] = intake.kind_of(change["title"])
    by_text = {
        texts[index]: value
        for field, value in fields.items()
        if (index := instruction_index(field)) is not None and index < len(texts)
    }
    old = fields.get("instruction")
    seen: list[InstructionSeen] | None = None
    if by_text:
        seen = []
        for one in reading.instructions:
            if one.text not in by_text:
                seen.append(one)
                continue
            value = by_text[one.text]
            if value is None:
                continue
            seen.append(
                dataclasses.replace(one, text=value.strip())
                if usable_correction("instruction", value)
                else one
            )
    elif old is not None and usable_correction("instruction", old):
        words = old.strip()
        seen = [dataclasses.replace(i, text=words) for i in reading.instructions]
        seen = seen or [InstructionSeen(words, SourceChannel.LMS)]
    added = [
        InstructionSeen(str(value).strip(), SourceChannel.LMS)
        for field in map(wordless_field, wordless)
        if usable_correction(field, value := fields.get(field))
    ]
    if added:
        seen = [*(reading.instructions if seen is None else seen), *added]
    if seen is not None:
        change["instructions"] = tuple({i.text: i for i in seen}.values())
    due = None
    for field in OLD_DATES:
        value = fields.get(field)
        if value is None or not usable_correction(field, value):
            continue
        if date_target(reading, field) == "assigned":
            change["assigned_on"] = typed_day(value)
        else:
            due = typed_day(value)
    own_due = dates.get("due")
    if own_due is not None and usable_correction("due", own_due):
        due = typed_day(own_due)
    if "assigned" in dates:
        own_assigned = dates["assigned"]
        if own_assigned is None:
            change["assigned_on"] = None
        elif usable_correction("assigned", own_assigned):
            change["assigned_on"] = typed_day(own_assigned)
    if reading.teacher_note is not None:
        cleared = "due" in dates and dates["due"] is None
        if cleared or (due is not None and due != reading.due_date):
            given = intake.with_family_deadline(reading, None if cleared else due, now=now)
            change["due_date"] = given.due_date
            change["claims"] = given.claims
            change["field_origins"] = given.field_origins
    elif due is not None and due != reading.due_date:
        given = intake.family_due(reading, due, now=now)
        change["due_date"] = given.due_date
        change["claims"] = given.claims
        change["field_origins"] = given.field_origins
    return dataclasses.replace(reading, **change) if change else reading


def _piece(
    name: str,
    key: str,
    reading: Reading,
    cards: Sequence[CardPlace],
    split: bool,
    uncertain: frozenset[str],
    as_read: AsRead,
) -> Piece:
    return Piece(
        name,
        key,
        reading.course,
        reading.title,
        reading.due_date,
        reading.assigned_on,
        frozenset(i.text for i in reading.instructions),
        split,
        reading,
        tuple(cards),
        frozenset(uncertain),
        as_read=as_read,
    )


def pieces_from(
    readings: Sequence[StoredReading],
    split: Mapping[str, Any],
    aside: frozenset[str],
    now: datetime,
    corrections: Corrections | None = None,
    due_read: Mapping[str, str] | None = None,
    joined: Collection[tuple[str, str]] = (),
) -> tuple[list[Piece], list[ScreenshotRow], list[ScreenshotRow]]:
    """The review's pieces, the rows still asking the split question, and every row. A row
    answered "These are different assignments" gives one piece per assigned day and one for its
    undated cards, each read from its own cards and dated by them alone. Each piece keeps its
    fields with no correction beside the corrected ones. A piece takes what each joined note
    the family selected adds, by piece name and note tag in ``joined`` (``with_joined``), after
    its corrections (``corrected``), so a correction changes the card's own words and never a
    note's, even where the two are the same, and the page, a refusal and the save read one
    reading; with it, the places of those notes' cards (``Piece.noted_cards``) and their
    uncertain fields, and the notes themselves beside its own cards' marks (``Piece.noted``,
    ``Piece.own_uncertain``)."""
    rows = list(homework_assembly(list(readings), now=now).rows)
    placed = cards_placed(readings)
    corrections = corrections or {}
    out: list[Piece] = []
    asking: list[ScreenshotRow] = []

    def made(
        row: ScreenshotRow,
        name: str,
        reading: Reading,
        cards: Sequence[CardPlace],
        is_split: bool,
        marks: frozenset[str],
    ) -> Piece:
        texts = row_texts(row.reading)
        wordless = wordless_of(placed, row.sources)
        bare = wordless_of(placed, row.sources, unsure=False)
        fields = corrections.get(row.key) or {}
        carried = tuple(c for c in bare if usable_correction(f := wordless_field(c), fields.get(f)))
        mine = [card for card in (*wordless, *carried) if card in cards]
        tags = {tag for piece_name, tag in joined if piece_name == name}
        fixed = corrected(
            reading,
            corrections.get(row.key),
            corrections.get(dates_key(name)),
            texts,
            mine,
            now=now,
        )
        fixed = with_joined(fixed, tags, now)
        read = AsRead(
            row.reading.course,
            row.reading.title,
            texts,
            reading.due_date,
            reading.assigned_on,
            wordless,
            unsure_texts_of(placed, row.sources, texts),
            bare,
            carried,
        )
        mine_noted = tags & {note_tag(task) for task in reading.joined_notes}
        selected = tuple(found for found in row.joined if found.tag in mine_noted)
        noted_marks = frozenset(mark for found in selected for mark in found.marks)
        piece = _piece(name, row.key, fixed, cards, is_split, marks | noted_marks, read)
        places = tuple(dict.fromkeys(place for found in selected for place in found.places))
        if not selected:
            return piece
        return dataclasses.replace(
            piece, noted_cards=places, noted=selected, own_uncertain=frozenset(marks)
        )

    def own(cards: Sequence[CardPlace], day: date | None) -> tuple[Reading, frozenset[str]]:
        mine = [r for r in readings if r.sha256 in {c.sha256 for c in cards}]
        found = [r for r in homework_assembly(mine, now=now).rows if set(cards) & set(r.sources)]
        best = max(found, key=lambda r: len(set(cards) & set(r.sources)))
        return dataclasses.replace(best.reading, assigned_on=day, joined_notes=()), best.marks

    def split_up(row: ScreenshotRow) -> list[Piece]:
        """The pieces of a row answered "These are different assignments": one per assigned
        day and one for its undated cards, each read from its own cards; each of the row's
        joined notes joins the one piece it ``joins`` under the school days that piece's cards
        were read under, and where none or several qualify it is a note reading of its own."""
        parts: list[tuple[str, tuple[CardPlace, ...], bool, date | None]] = [
            (f"{row.key}|{day.day.isoformat()}", day.sources, True, day.day) for day in row.assigned
        ]
        dated = {c for day in row.assigned for c in day.sources}
        undated = tuple(c for c in row.sources if c not in dated)
        if undated:
            parts.append((f"{row.key}|due", undated, False, None))
        read = [own(cards, day) for _, cards, _, day in parts]
        days = [
            frozenset(
                day
                for c in cards
                if (seen := placed.get(c)) is not None
                and seen.heading is not None
                and (day := seen.heading.day) is not None
            )
            for _, cards, _, _ in parts
        ]
        sources = {source.tag: source for source in row.joined}
        alone: list[NoteTask] = []
        for task in row.reading.joined_notes:
            index = intake.the_one(
                [
                    at
                    for at, (reading, _) in enumerate(read)
                    if intake.joins(reading, task, _read_under(days[at]))
                ]
            )
            if index is None:
                alone.append(task)
                continue
            reading, marks = read[index]
            read[index] = (
                dataclasses.replace(reading, joined_notes=(*reading.joined_notes, task)),
                marks,
            )
        out = [
            made(row, name, reading, cards, is_split, marks)
            for (name, cards, is_split, _), (reading, marks) in zip(parts, read, strict=True)
        ]
        for task in alone:
            source = sources.get(note_tag(task))
            places = () if source is None else source.places
            marks = frozenset() if source is None else source.marks
            noted = intake.note_reading(task, now=now)
            as_note = row._replace(reading=noted, marks=marks, assigned=(), sources=places)
            name = f"{row.key}|note-{note_tag(task)}"
            out.append(made(as_note, name, noted, places, False, marks))
        return out

    for row in rows:
        if row.key in aside:
            continue
        if not row.assigned_dates_disagree:
            out.append(made(row, row.key, row.reading, row.sources, False, row.marks))
            continue
        answer = split.get(row.key)
        if answer is None:
            asking.append(row)
        elif answer == "split":
            out += split_up(row)
        else:
            chosen = date.fromisoformat(answer[1])
            reading = dataclasses.replace(row.reading, assigned_on=chosen)
            out.append(made(row, row.key, reading, row.sources, False, row.marks))
    settled = [_settled(piece, readings, corrections, due_read or {}, now) for piece in out]
    return sorted(settled, key=lambda p: p.name), asking, rows


def _read_under(days: frozenset[date]) -> Callable[[Collection[date]], bool]:
    """Whether one of the school days a piece's cards were read under is among those given."""
    return lambda given: not days.isdisjoint(given)


def _settled(
    piece: Piece,
    readings: Sequence[StoredReading],
    corrections: Corrections,
    due_read: Mapping[str, str],
    now: datetime,
) -> Piece:
    """A piece with what its cards said of their dates. Where a due card's due line and day
    heading name different dates, the parent's answer of which one Blossom uses sets the due
    date as the family's entry, made at ``now`` (``intake.family_due``), as a correction that
    sets the due date does; the school's claims keep their dates. Until one of them is given
    the piece isn't settled, and with no correction it has no due date. A correction of the
    assigned date answers nothing of it. The row's key is never touched."""
    seen = dates_seen(readings, piece.cards)
    with_seen = dataclasses.replace(piece, seen=seen)
    choices = with_seen.due_choices
    if not choices:
        return with_seen
    chosen = next((d for d in choices if d.isoformat() == due_read.get(piece.name)), None)
    if piece.as_read is not None:
        read = dataclasses.replace(piece.as_read, due=chosen)
        with_seen = dataclasses.replace(with_seen, as_read=read)
    if settles_due(piece, corrections):
        return with_seen
    if chosen is None or piece.reading is None:
        return dataclasses.replace(with_seen, due_resolved=False)
    reading = intake.family_due(piece.reading, chosen, now=now)
    return dataclasses.replace(with_seen, due=chosen, reading=reading)


def piece_names(
    readings: Sequence[StoredReading], split: Mapping[str, str]
) -> dict[str, frozenset[str]]:
    """Each row key's piece names, for the draft store: split answers come as stored JSON."""
    answers = {key: json.loads(value) for key, value in split.items()}
    pieces, _, _ = pieces_from(readings, answers, frozenset(), KEY_INSTANT)
    out: dict[str, set[str]] = {}
    for piece in pieces:
        out.setdefault(piece.key, set()).add(piece.name)
    return {key: frozenset(names) for key, names in out.items()}


# ------------------------------------------------------------------ a change of readings


def copy_group(row: ScreenshotRow) -> str:
    """A row's identical-copy group: its reading without the occurrence, and its assigned days."""
    reading = dataclasses.replace(row.reading, occurrence=None)
    text = repr(reading) + repr([day.day for day in row.assigned])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclasses.dataclass(frozen=True)
class Cleared:
    """What a change of readings clears and carries, with a note per row it explains."""

    delete: frozenset[tuple[str, str]]
    marks: frozenset[str]
    aside_insert: frozenset[str]
    aside_delete: frozenset[str]
    notes: tuple[tuple[str, str], ...]
    """(row key, ``aside_carried`` or ``asks_again``)."""
    named: frozenset[str] = frozenset()
    """The piece names and row keys gone or touched whose answers it clears."""
    name_asked: bool = False
    """Whether it clears the confirmation that the screenshots showing no name are her
    homework."""


def answer_names(kind: str, subject: str) -> list[str]:
    """The piece names an answer is about; a split answer's row key for a split answer."""
    if kind == "kind" and subject.startswith("["):
        return list(json.loads(subject)[1])
    if kind in ("destination", "split", "kind", "due_read"):
        return [subject]
    if kind in ("due", "assigned", "instructions"):
        return list(json.loads(subject)[1])
    if kind == "joined":
        found = joined_of(subject)
        return [] if found is None else [found[0]]
    return []


JOINED: Final = "1"
"""The value of a ticked joined note: the one option of its question."""
UNJOINED: Final = "0"
"""The value kept for a joined note the family left unticked where it starts ticked as saved
(``saved_notes``), so it stays unticked; it adds nothing and removes nothing."""


def saved_notes(tasks: Iterable[NoteTask], row: SavedRow, course: str) -> frozenset[str]:
    """The ``note_tag`` of each joined note that ``row`` shows saved, so selecting it writes
    nothing there: the record has the note's words there under its first school day for the
    class its card has (``course``) and for the class it was read under (``intake.noted_as``)
    and, where the note settles a date, a claim of that date seen in a teacher's note. Changed
    words, another school day's occurrence, the same words and day of another teacher's note, a
    date the family changed or cleared when the note was saved, and a note whose words were
    never kept as an instruction are not shown saved. A tag is shown saved only when every note
    of it is."""
    shown: set[str] = set()
    unproven: set[str] = set()
    for task in tasks:
        held = all(row.records(noted) for noted in intake.noted_as(task, course)) and (
            task.deadline is None
            or (SourceChannel.LMS, task.deadline.isoformat(), intake.TEACHER_NOTE) in row.claims
        )
        (shown if held else unproven).add(note_tag(task))
    return frozenset(shown - unproven)


def joined_subject(name: str, tag: str) -> str:
    """The subject of a joined note's tick: its piece's name and the note's ``note_tag``."""
    return json.dumps([name, tag], separators=(",", ":"))


def joined_of(subject: str) -> tuple[str, str] | None:
    """A joined note's tick's piece name and note tag, or None for a subject no page writes."""
    try:
        found = json.loads(subject)
    except ValueError:
        return None
    if not isinstance(found, list) or len(found) != 2 or not all(isinstance(x, str) for x in found):
        return None
    return found[0], found[1]


def drawn_from(rows: Iterable[ScreenshotRow]) -> frozenset[str]:
    """Each screenshot, by SHA-256, that one of these rows draws a card or a joined note from,
    whether or not the note is ticked or the row's split answered: every screenshot a save of
    those rows can draw on."""
    return frozenset(
        place.sha256
        for row in rows
        for place in (*row.sources, *(p for found in row.joined for p in found.places))
    )


def unnamed(
    readings: Sequence[StoredReading], drawn: Collection[str]
) -> frozenset[tuple[str, str]]:
    """Each homework screenshot whose reading shows no student name and that a row the review
    offers draws on (``drawn``, by SHA-256, from ``drawn_from``), as the name question counts it,
    with that reading: what one confirmation that they are her homework covers. A screenshot
    with nothing to save is left out."""
    out: set[tuple[str, str]] = set()
    for reading in readings:
        if reading.kind != "homework_list" or reading.sha256 not in drawn:
            continue
        try:
            name = HomeworkReading.model_validate_json(reading.body).student.name
        except ValueError:
            name = None
        if name is None or not folded(name):
            out.add((reading.sha256, reading.body))
    return frozenset(out)


def cleared(
    old_rows: Sequence[ScreenshotRow],
    new_rows: Sequence[ScreenshotRow],
    answers: Mapping[tuple[str, str], Any],
    aside: frozenset[str],
    *,
    unnamed_added: bool = False,
) -> Cleared:
    """A piece's destination is cleared, and the piece marked, when its row is gone or its
    identical-copy group changes; so are the date, kind and instruction answers of any
    destination holding such a piece, and the split answer of such a row. Rows set aside carry
    to rows made of their cards alone, and rows with new cards ask again. The confirmation that
    the screenshots showing no name are her homework is cleared when the change adds one or
    reads one with other words, so a screenshot the parent hadn't seen never takes an answer
    given before it."""
    old_keys = {r.key for r in old_rows}
    gone = old_keys - {r.key for r in new_rows}

    def images(rows: Sequence[ScreenshotRow]) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for row in rows:
            out.setdefault(copy_group(row), set()).update(c.sha256 for c in row.sources)
        return out

    before, after = images(old_rows), images(new_rows)
    touched: set[str] = set()
    groups: dict[str, list[str]] = {}
    for row in new_rows:
        groups.setdefault(copy_group(row), []).append(row.key)
    for group, keys in groups.items():
        count = len([r for r in old_rows if copy_group(r) == group])
        if len(keys) + count > 1 and before.get(group) != after.get(group):
            touched |= set(keys)

    def hit(name: str) -> bool:
        return name.split("|")[0] in gone or name.split("|")[0] in touched

    delete: set[tuple[str, str]] = set()
    marks: set[str] = set()
    for kind, subject in sorted(answers):
        if kind == "split":
            if subject in gone or subject in touched:
                delete.add((kind, subject))
        elif kind == "destination":
            if hit(subject):
                delete.add((kind, subject))
                marks.add(subject)
        elif (
            kind in ("due", "assigned", "instructions", "joined")
            or (kind == "kind" and subject.startswith("["))
        ) and any(hit(name) for name in answer_names(kind, subject)):
            delete.add((kind, subject))
    if unnamed_added and ("name", "missing") in answers:
        delete.add(("name", "missing"))
    named = {name for kind, subject in delete for name in answer_names(kind, subject) if hit(name)}
    notes: list[tuple[str, str]] = []
    carried: set[str] = set()
    asked: set[str] = set()
    aside_cards = {c for r in old_rows if r.key in aside for c in r.sources}
    aside_notes = {_task_of(r) for r in old_rows if r.key in aside and _task_of(r) is not None}
    for row in new_rows:
        if row.key in old_keys and row.key not in touched:
            continue
        cards = set(row.sources)
        # One note card can read as several tasks: a set-aside task carries only to a row of
        # the same task, never to another task of its card.
        sibling = _task_of(row) is not None and _task_of(row) not in aside_notes
        if cards and cards <= aside_cards and not sibling:
            if row.key not in aside:
                carried.add(row.key)
            notes.append((row.key, "aside_carried"))
        elif aside_cards & cards or row.key in aside:
            if row.key in aside:
                asked.add(row.key)
            notes.append((row.key, "asks_again"))
    return Cleared(
        frozenset(delete),
        frozenset(marks),
        frozenset(carried),
        frozenset(asked),
        tuple(notes),
        frozenset(named),
        ("name", "missing") in delete,
    )


def _task_of(row: ScreenshotRow) -> tuple[str, str] | None:
    """The class and words, single-spaced, of the teacher's note task a row was read from, or
    ``None`` for a row read from cards."""
    task = row.reading.teacher_note
    return None if task is None else (folded(task.subject), folded(task.words))


def carry(
    before: Sequence[StoredReading],
    after: Sequence[StoredReading],
    answers: Mapping[tuple[str, str], str],
    aside: frozenset[str],
) -> Carry:
    """What a change of readings does to the review's answers and set-aside rows, for the draft
    store's change transaction."""
    old_rows = homework_assembly(list(before), now=KEY_INSTANT).rows
    new_rows = homework_assembly(list(after), now=KEY_INSTANT).rows
    result = _cleared_with_name(before, after, old_rows, new_rows, answers, aside)
    return Carry(
        result.delete,
        result.marks,
        result.aside_insert,
        result.aside_delete,
        frozenset(clearing_key(subject) for kind, subject in result.delete if kind == "due"),
    )


def _cleared_with_name(
    before: Sequence[StoredReading],
    after: Sequence[StoredReading],
    old_rows: Sequence[ScreenshotRow],
    new_rows: Sequence[ScreenshotRow],
    answers: Mapping[tuple[str, str], Any],
    aside: frozenset[str],
) -> Cleared:
    """What a change of readings clears (``cleared``), the confirmation that the screenshots
    showing no name are her homework among it only when the screenshots that question covers
    gain one: a screenshot showing no name that a row not set aside draws on after the change,
    or the same screenshot read with other words. Rows set aside after the change are those set
    aside before, with those the change keeps unsaved and without those it asks about again. A
    screenshot with nothing to save never clears it."""
    result = cleared(old_rows, new_rows, answers, aside)
    still_aside = (aside | result.aside_insert) - result.aside_delete
    covered = unnamed(before, drawn_from(r for r in old_rows if r.key not in aside))
    covered_after = unnamed(after, drawn_from(r for r in new_rows if r.key not in still_aside))
    if not covered_after - covered:
        return result
    return cleared(old_rows, new_rows, answers, aside, unnamed_added=True)


@dataclasses.dataclass(frozen=True)
class ClearedRow:
    """A row whose answers a change cleared, as the next page names it."""

    title: str
    day: date | None
    """The assigned day of a piece split by assigned day; None for any other."""
    copies: bool
    """Whether it is one of identical cards the review still shows after the change."""


@dataclasses.dataclass(frozen=True)
class ChangeTold:
    """What a change of readings did that the next page says. Each list holds one entry for each
    row it touched, rows sharing a title included, so the page counts rows, not titles."""

    cleared: tuple[ClearedRow, ...]
    """Each row, or piece split by assigned day, whose answers it cleared."""
    carried: tuple[str, ...]
    """The title of each row it keeps left unsaved."""
    asked: tuple[str, ...]
    """The title of each row it asks about again, though some of its cards were left
    unsaved."""
    name_asked: bool = False
    """Whether it cleared the confirmation that the screenshots showing no name are her
    homework, so the page asks for it again."""


def change_told(
    before: Sequence[StoredReading],
    after: Sequence[StoredReading],
    answers: Mapping[tuple[str, str], Any],
    aside: frozenset[str],
) -> ChangeTold:
    """What the next page says of a change of readings, worked out from the tables before it
    as the draft store's change transaction works it out: the rows whose answers it cleared,
    in the order the rows came before it, the rows left unsaved that it keeps or asks about
    again, and whether it cleared the confirmation that the screenshots showing no name are
    her homework. Every row is listed, rows sharing a title as well; the page names a title
    once and counts the rows."""
    old_rows = homework_assembly(list(before), now=KEY_INSTANT).rows
    new_rows = homework_assembly(list(after), now=KEY_INSTANT).rows
    result = _cleared_with_name(before, after, old_rows, new_rows, answers, aside)
    order = {row.key: index for index, row in enumerate(old_rows)}
    old = {row.key: row for row in old_rows}
    new = {row.key: row for row in new_rows}
    shown = {copy_group(row) for row in new_rows}
    rows: list[ClearedRow] = []
    for name in sorted(result.named, key=lambda n: (order.get(n.split("|")[0], 0), n)):
        key, _, part = name.partition("|")
        if key not in old or (part and key in result.named):
            continue
        day = date.fromisoformat(part) if part[:1].isdigit() else None
        rows.append(ClearedRow(old[key].reading.title, day, copy_group(old[key]) in shown))

    def titles(note: str) -> tuple[str, ...]:
        return tuple(new[key].reading.title for key, said in result.notes if said == note)

    return ChangeTold(tuple(rows), titles("aside_carried"), titles("asks_again"), result.name_asked)
