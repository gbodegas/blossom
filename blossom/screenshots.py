# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""What a homework screenshot's reading may hold, checked in code before any of it is kept.

The reader answers in JSON by instruction alone, so every answer is checked against the
answer schema, ``screenshot-reading/1``, with closed models: frozen, refusing an unknown
field, hiding their input from any error, with closed choices and bounded text. An answer
that doesn't fit is a failed read, never repaired.

The image's kind is read first. A homework list keeps its day headings, its cards and the
selected student's name as read, with the reader's note on it, inside the reading only. Any
other kind keeps its kind alone. A card that doesn't fit stays at its place as one that
couldn't be read. One thing is done to a card before its check: with no label and no due
line, a title past a title's limit is read as the card's instruction, whole, when it fits
there (``_long_first_line``). A report's cells, the teacher's among them, are declared so
that a report fits, and none is kept. Dates are kept as the text shown and read as dates here.

A draft's readings are put together into rows by their content alone, never by the order
the screenshots came in, and read as today's portal claims through ``intake.read_cards``. A
card is dated only by its own due line or by a day heading above it in its own screenshot; no
heading carries from one screenshot to another. Different dates stay separate: a row holds the
cards of one layer, one name and one effective due date, so two cards of one screenshot are two
rows unless one is an assigned card and the other the due card of its due date. A row can hold
cards that aren't copies of one card, such as two assigned cards due on one date under
different days in different screenshots; such a row keeps every assigned date with the cards
that show it and, when they disagree, settles on none, keeping its instructions once for each
day. Every card that is clipped or can't be dated or read stays a visible item with its
reason, keyed by its screenshot, its reading's digest and its place. A decoded reading's digest
leaves out the selected student, name and note, so a reading that differs only there keeps its
items' keys; a reading that doesn't decode is digested whole, text that can hold a name
included. A digest is a hash of that text, not an anonymized form of it.
``homework_rows`` gives the draft store each row's key from the same assembly, so the rows
the parent sees and the keys the store keeps can't disagree.

A card with a course and words, no label and no due line, under a readable day heading in its
own screenshot, is a teacher's note. Its words are its title, its instruction, or both, and it
is read by the rules ``teacher_notes`` holds for a pasted note, with the note cards of one
layer read together. A note's row takes its day from the heading above it in its own
screenshot, as any card does, with one exception: the same words of the same class listed
under several days, in this screenshot or another, are one task read from the earliest of
those days, so another screenshot can change the day a note's weekday is read from. A task
that joins exactly one card with a label in the same screenshots, as a pasted note joins a
card (``intake.joins``), is that card's row; a task two such cards could take joins neither.
The row keeps the task among its reading's joined notes, and its reading, key, cards and marks
as its own cards give them: the claim of a deadline the note settles and, when they say more
than the name and the deadline statement, the task's words as an instruction are added only
for a joined note the family selects.
"""

import dataclasses
import functools
import hashlib
import json
import re
from collections.abc import Collection, Sequence
from datetime import UTC, date, datetime
from typing import Annotated, Final, Literal, NamedTuple, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StrictBool,
    StrictInt,
    model_validator,
)

from blossom.grades.draft import folded
from blossom.intake import (
    ANOTHER_OCCURRENCE,
    DAY_LINE,
    LOOKS_STRUCTURAL,
    PORTAL_CONFIDENCE,
    SUMMARY_DAY_LINE,
    TEACHER_NOTE,
    PortalCard,
    Reading,
    a_date,
    claim,
    deadline_in_reach,
    is_shaped_as_structure,
    joins,
    note_reading,
    read_cards,
    says_more,
    the_one,
)
from blossom.reconciliation import SourceChannel
from blossom.school_instructions import InstructionSeen, instruction_words
from blossom.screenshot_prompt import SCHEMA_VERSION
from blossom.stores.import_drafts import DraftRow, StoredReading
from blossom.teacher_notes import NoteBlock, NoteTask, read_notes

NAME_MOST: Final = 100
"""The most characters of a student's name as read."""
NOTE_MOST: Final = 300
"""The most characters of a note the reader gives on why a field is uncertain."""
LINE_MOST: Final = 200
"""The most characters of a day heading, a card's course or its due line."""
TITLE_MOST: Final = 300
"""The most characters of an assignment's title."""
INSTRUCTION_MOST: Final = 4_000
"""The most characters of a teacher's instruction under a card."""
CELL_MOST: Final = 300
"""The most characters of one cell of a grade report."""
MOST_HEADINGS: Final = 40
POSITION_MOST: Final = 1_000
"""The bottom edge of the image, in the thousandths of its height positions are given in."""
MOST_CARDS: Final = 60
MOST_MARKS: Final = 20
"""The most uncertain fields one item may list."""
MOST_CATEGORIES: Final = 30
MOST_ROWS: Final = 200

PROMPT_VERSIONS: Final = frozenset({"v1b", "v1c", "v1d"})
"""Every prompt version whose answers have this schema's shape: the closed set a stored
reading may carry and still decode. The prompt in use is one of them."""

PRINTED_DAY_VERSIONS: Final = frozenset({"v1c", "v1d"})
"""The prompt versions that name a printed homework list, so a reading made under one names
a day by a printed list's dated day line as well as by the portal's heading. A reading stored
under any other version names a day by the portal's heading alone, so the rows of a review
saved with it keep their keys."""

PRINTED_CARD_VERSIONS: Final = frozenset({"v1d"})
"""The prompt versions that name a printed list's card lines, so a card of a reading made
under one reads its due line in the printed form too, and has an instruction line shaped like
a day, a card or a due date set apart under a printed day line (``_set_apart``). A card of a
reading stored under any other version reads the portal's due line alone and keeps its
instruction whole, so the rows of a review saved with it keep their keys."""

ImageKind = Literal["homework_list", "grade_report", "unsupported"]
Badge = Literal["DUE", "ASSIGNED"]
CardField = Literal["badge", "course", "title", "instruction", "footer"]
ReportField = Literal[
    "school_year", "term", "class_code", "class_name", "teacher", "term_percent", "term_letter"
]
CategoryField = Literal["name", "weight", "average"]
RowField = Literal[
    "title", "due", "points", "max", "average", "status", "curve", "bonus", "penalty", "note"
]
ReadingFailure = Literal["not_valid"]
"""How a checked answer can fail, named as the import drafts store keeps failures."""


Name = Annotated[str, Field(strict=True, max_length=NAME_MOST)]
Note = Annotated[str, Field(strict=True, max_length=NOTE_MOST)]
Line = Annotated[str, Field(strict=True, max_length=LINE_MOST)]
Title = Annotated[str, Field(strict=True, max_length=TITLE_MOST)]
Instruction = Annotated[str, Field(strict=True, max_length=INSTRUCTION_MOST)]
Cell = Annotated[str, Field(strict=True, max_length=CELL_MOST)]
Position = Annotated[int, Field(strict=True, ge=0, le=POSITION_MOST)]

FOOTER: Final = re.compile(
    r"^Due\s*\(\s*(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})\s*\)$", re.IGNORECASE
)
"""A card's due line as the portal shows it, such as "Due (10/8/2026)"."""
PRINTED_FOOTER: Final = re.compile(
    r"^\(Due:\s*(?P<month>\d{1,2})/(?P<day>\d{1,2})/(?P<year>\d{4})\)$"
)
"""A printed card line's due text, such as "(Due:10/8/2026)", in the form School text reads
it on the same line (``intake.ASSIGNED_LINE``): spaces after the colon and nowhere else."""


class _Closed(BaseModel):
    """A model that refuses an unknown field, can't change, and keeps input out of errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class CardMark(_Closed):
    """A card field the reader marked uncertain, and its reason."""

    field: CardField
    reason: Note


class Card(_Closed):
    """One course card as read: each field as shown, or ``None`` where it isn't visible."""

    badge: Badge | None
    course: Line | None
    title: Title | None
    instruction: Instruction | None
    footer: Line | None
    y_top: Position
    y_bottom: Position
    clipped: StrictBool
    uncertain: Annotated[tuple[CardMark, ...], Field(max_length=MOST_MARKS)]
    _portal_card_alone: bool = PrivateAttr(default=False)
    """Whether only the portal's card is read here: the due line in the portal's form alone,
    and the instruction whole. It is no field: no answer and no stored text can carry it, and
    no dump holds it. The decoder sets it on the cards of a reading stored under a prompt
    version outside ``PRINTED_CARD_VERSIONS``, and a copy of the card or of its reading keeps
    it."""

    @model_validator(mode="before")
    @classmethod
    def _clipped_into_the_image(cls, data: object) -> object:
        """A clipped card partly in the image, its top above the image's bottom and its bottom
        below the image's top, has its edges past the image brought to the image's edges, where
        it runs off. An unclipped card is never moved. A card wholly outside the image, even one
        that only touches an edge, or with its edges reversed, is left as given, so it stays a
        card that couldn't be read."""
        if not isinstance(data, dict) or data.get("clipped") is not True:
            return data
        top, bottom = data.get("y_top"), data.get("y_bottom")
        if not (isinstance(top, int) and isinstance(bottom, int)):
            return data
        if isinstance(top, bool) or isinstance(bottom, bool):
            return data
        if not (top < POSITION_MOST and bottom > 0):
            return data
        return {**data, "y_top": max(0, top), "y_bottom": min(POSITION_MOST, bottom)}

    @model_validator(mode="after")
    def _edges_in_order(self) -> Self:
        if self.y_bottom <= self.y_top:
            message = "a card's bottom edge is not below its top"
            raise ValueError(message)
        return self

    @property
    def due(self) -> date | None:
        """The date the due line names, read here from its text, or ``None``: the portal's
        form, such as "Due (10/8/2026)", or a printed card line's due text, such as
        "(Due:10/8/2026)". On a card of a reading stored under a prompt version outside
        ``PRINTED_CARD_VERSIONS``, only the portal's form names a date."""
        if self.footer is None:
            return None
        text = self.footer.strip()
        found = FOOTER.match(text)
        if found is None and not self._portal_card_alone:
            found = PRINTED_FOOTER.match(text)
        return None if found is None else a_date(found["year"], found["month"], found["day"])

    @property
    def uncertain_fields(self) -> frozenset[str]:
        """The fields the reader marked uncertain."""
        return frozenset(mark.field for mark in self.uncertain)

    @property
    def complete(self) -> bool:
        """Whether its label, course and title were all read, the course and title with words."""
        return self.badge is not None and _words(self.course) and _words(self.title)


class Heading(_Closed):
    """One day heading as read, with the reader's note when it is uncertain."""

    text: Line
    y: Position
    uncertain: Note | None
    _portal_form_alone: bool = PrivateAttr(default=False)
    """Whether only the portal's form names a day here. It is no field: no answer and no
    stored text can carry it, and no dump holds it. The decoder sets it on the headings of a
    reading stored under a prompt version outside ``PRINTED_DAY_VERSIONS``, and a copy of the
    heading or of its reading keeps it."""

    @property
    def day(self) -> date | None:
        """The day the heading names, read here from its text, or ``None``: the portal's
        form, such as "Monday 11/16/2026", or a printed list's dated day line, such as
        "11/16/2026 - Monday", with or without the bullet the print view can put before it.
        In a reading stored under a prompt version outside ``PRINTED_DAY_VERSIONS``, only the
        portal's form names a day."""
        text = self.text.strip()
        found = DAY_LINE.match(text)
        if found is None and not self._portal_form_alone:
            found = SUMMARY_DAY_LINE.match(text)
        return None if found is None else a_date(found["year"], found["month"], found["day"])


class Student(_Closed):
    """The selected student's name as read, and the reader's note on it; never logged."""

    name: Name | None
    uncertain: Note | None


class _ReportMark(_Closed):
    field: ReportField
    reason: Note


class _CategoryMark(_Closed):
    field: CategoryField
    reason: Note


class _RowMark(_Closed):
    field: RowField
    reason: Note


class _Row(_Closed):
    title: Cell | None
    due: Cell | None
    points: Cell | None
    max: Cell | None
    average: Cell | None
    status: Cell | None
    curve: Cell | None
    bonus: Cell | None
    penalty: Cell | None
    note: Cell | None
    y_top: StrictInt
    y_bottom: StrictInt
    uncertain: Annotated[tuple[_RowMark, ...], Field(max_length=MOST_MARKS)]


class _Category(_Closed):
    name: Cell | None
    weight: Cell | None
    average: Cell | None
    rows: Annotated[tuple[_Row, ...], Field(max_length=MOST_ROWS)]
    uncertain: Annotated[tuple[_CategoryMark, ...], Field(max_length=MOST_MARKS)]


class ReportAnswer(_Closed):
    """A grade report as the schema shapes it. Checked so that a report fits; never kept here,
    so its teacher cell and that cell's note go with it."""

    header_visible: StrictBool
    school_year: Cell | None
    term: Cell | None
    class_code: Cell | None
    class_name: Cell | None
    teacher: Cell | None
    categories: Annotated[tuple[_Category, ...], Field(max_length=MOST_CATEGORIES)]
    term_grade_visible: StrictBool
    term_percent: Cell | None
    term_letter: Cell | None
    uncertain: Annotated[tuple[_ReportMark, ...], Field(max_length=MOST_MARKS)]


class _Answer(_Closed):
    """The whole answer. Each card is checked on its own, so one that doesn't fit fails alone."""

    image_kind: ImageKind
    active_student: Student
    headings: Annotated[tuple[Heading, ...], Field(max_length=MOST_HEADINGS)]
    cards: Annotated[tuple[object, ...], Field(max_length=MOST_CARDS)]
    report: ReportAnswer | None


class HomeworkReading(_Closed):
    """What one screenshot's reading keeps: its kind, and for a homework list the selected
    student, the headings and the cards in the order read. ``None`` among the cards is a card
    that couldn't be read, at its place. Its JSON is the stored reading."""

    image_kind: ImageKind
    student: Student
    headings: tuple[Heading, ...]
    cards: tuple[Card | None, ...]

    @property
    def wrong_kind(self) -> bool:
        """Whether the image isn't a homework list, so the reading has no cards."""
        return self.image_kind != "homework_list"


class Checked(NamedTuple):
    """A checked answer: the reading kept from it, or why there is none."""

    reading: HomeworkReading | None
    failure: ReadingFailure | None


def homework_reading(answer: object) -> Checked:
    """Check a parsed answer and keep what a homework draft may hold of it.

    An answer that doesn't fit the schema is ``not_valid``. Nothing is logged, and no error
    leaves here, so nothing of the answer reaches a log or a traceback.
    """
    checked: _Answer | None = None
    try:
        checked = _Answer.model_validate(answer)
    except (ValueError, RecursionError):
        checked = None
    if checked is None:
        return Checked(None, "not_valid")
    if checked.image_kind != "homework_list":
        nobody = Student(name=None, uncertain=None)
        return Checked(
            HomeworkReading(image_kind=checked.image_kind, student=nobody, headings=(), cards=()),
            None,
        )
    return Checked(
        HomeworkReading(
            image_kind=checked.image_kind,
            student=checked.active_student,
            headings=checked.headings,
            cards=tuple(_card(value) for value in checked.cards),
        ),
        None,
    )


def _card(value: object) -> Card | None:
    """One card as read, or ``None`` when it doesn't fit, so it shows as one not read. A long
    first line on an unlabeled card is read as its instruction (``_long_first_line``), and the
    card is then checked as every card is."""
    try:
        return Card.model_validate(_long_first_line(value))
    except (ValueError, RecursionError):
        return None


def _long_first_line(value: object) -> object:
    """A card of an answer, with a first line too long for a title read as its instruction.

    A printed list's subject is answered with its whole first line as its title, and a title
    holds 300 characters at most (``TITLE_MOST``). A card with no label and no due line, its
    label null and its due line null or a text with no words, as a note's due line is read
    (``_is_note``), whose title is a text longer than that is given back with no title and
    with the title's text as its instruction, followed, when the card has an instruction, by
    one line break and that instruction, so the first line and its continuation stay lines of
    their own for every later check of a note's lines. This is done only when the card has
    its instruction as a property, null or a text, when no line of the title or of the
    instruction, as given, is shaped as a day, a card or another line the note rule refuses
    (``_structure_among``), and when the whole text fits an instruction's limit
    (``INSTRUCTION_MOST``). Both texts are kept exactly as given: nothing is cut, folded,
    trimmed or reworded. A mark of uncertainty that names the title goes with its words and
    names the instruction, its reason as given.

    Any other value is given back as it is, a labeled card, a card whose due line has words
    and a card with no instruction property among them. A card that lacks another property
    is not excused: moved or not, the card's own check refuses it. The value given is never
    changed, and the card's own check decides what is kept.
    """
    if not isinstance(value, dict) or value.get("badge") is not None:
        return value
    if "instruction" not in value:
        return value
    footer = value.get("footer")
    if footer is not None and not (isinstance(footer, str) and not footer.strip()):
        return value
    title, more = value.get("title"), value.get("instruction")
    if not isinstance(title, str) or len(title) <= TITLE_MOST:
        return value
    if more is not None and not isinstance(more, str):
        return value
    if _structure_among(title, more):
        return value
    whole = title if more is None else f"{title}\n{more}"
    if len(whole) > INSTRUCTION_MOST:
        return value
    moved = {**value, "title": None, "instruction": whole}
    marks = value.get("uncertain")
    if isinstance(marks, list):
        moved["uncertain"] = [
            {**mark, "field": "instruction"}
            if isinstance(mark, dict) and mark.get("field") == "title"
            else mark
            for mark in marks
        ]
    return moved


# ------------------------------------------------------------------ from readings to rows

KEY_INSTANT: Final = datetime(1970, 1, 1, tzinfo=UTC)
"""The instant the rows function stamps its claims with. No key includes a claim's instant,
so the keys never read the clock."""


class CardPlace(NamedTuple):
    """Where a card was read: its image's SHA-256 and its place in that image's reading."""

    sha256: str
    place: int


class AssignedDay(NamedTuple):
    """One assigned date a row's assigned cards were read under, and every card that shows it."""

    day: date
    sources: tuple[CardPlace, ...]


class JoinedSource(NamedTuple):
    """Where a row's joined note was read: its ``note_tag``, the fields marked uncertain on its
    note cards and day headings, and the places of those cards."""

    tag: str
    marks: frozenset[str]
    places: tuple[CardPlace, ...]


class ScreenshotRow(NamedTuple):
    """One row the screenshots read as: its key (what its own cards would write and its
    layer), the reading it would write, the fields marked uncertain on any card it came from,
    the day heading among them, and every distinct assigned date its assigned cards were read
    under.
    ``layer`` and ``sources`` say which copy it is and where its cards were read; neither is
    in the key."""

    key: str
    reading: Reading
    marks: frozenset[str]
    assigned: tuple[AssignedDay, ...]
    layer: int
    """How many matching cards are above this row's cards in their screenshots: 0 for the
    first copy, 1 for the second. For telling copies apart on the page, never for an id."""
    sources: tuple[CardPlace, ...]
    """Every card the row came from, by its image's SHA-256 and its place there, in order."""
    joined: tuple["JoinedSource", ...] = ()
    """Where each of its reading's joined notes was read, in their order, and the fields marked
    uncertain on its cards; neither is in the key nor among ``sources`` and ``marks``."""

    @property
    def assigned_dates_disagree(self) -> bool:
        """Whether its assigned cards were read under more than one date, so that its reading
        settles on none of them."""
        return len(self.assigned) > 1


ItemReason = Literal[
    "reading_unreadable",
    "card_unreadable",
    "incomplete",
    "clipped",
    "no_day",
    "repeated",
    "instruction_set_aside",
]
"""Why an item couldn't be read as a row. The first three say text couldn't be read: a whole
reading, a card, or a card's label, course or title. A teacher's note card with a line shaped
as a day, a Missing line, a card or a mail program's date line is ``card_unreadable`` too.
``clipped`` is a card partly cut off,
whether or not a whole copy is read elsewhere. ``no_day`` is a card read whole whose date
can't be told: no due line of its own and no day heading above it in its screenshot, or a
teacher's note card with no readable day heading above it.
``repeated`` is a later row of one layer that would write what another row of that layer
does. ``instruction_set_aside`` is the end of a printed card's instruction set apart from a
card that is a row (``_set_apart``): its first line shaped like a day, a card or a due date,
and every line after it, held as the instruction of the item's card, with the card's class and
title."""


class UnreadCard(NamedTuple):
    """A card that couldn't be read as a row, keyed by its image's SHA-256, its reading's
    digest (``_digest``), its place and what was read of it; a stored reading that couldn't be
    decoded (``place`` and ``card`` then ``None``), keyed by its image's SHA-256 and its
    digest; or a later row of one layer that would write what another row of that layer does
    (``sha256`` empty), keyed by that row's key, its layer and how many came before it. Each
    with its reason."""

    key: str
    sha256: str
    place: int | None
    card: Card | None
    reason: ItemReason


class Assembly(NamedTuple):
    """What a draft's stored readings read as: its rows, and what couldn't be read."""

    rows: tuple[ScreenshotRow, ...]
    unread: tuple[UnreadCard, ...]


class _Seen(NamedTuple):
    """A card at its place in its image's stored reading, with the day heading it sits under,
    if one is known."""

    sha256: str
    stored: str
    place: int
    card: Card | None
    heading: Heading | None


_Unit = tuple[tuple[object, ...], PortalCard, frozenset[str], CardPlace]
"""A dated whole card as the assembly walks it: its place in the content-fixed order, the card
as a portal card, its marks, and where it was read."""


class _NoteSeen(NamedTuple):
    """A teacher's note card under a readable day heading: the note as a block of its words
    under that day, the card's marks, and where it was read."""

    block: NoteBlock
    marks: frozenset[str]
    place: CardPlace


def homework_rows(readings: Sequence[StoredReading]) -> tuple[DraftRow, ...]:
    """The homework rows function: every row key a draft's readings give, each a row or a
    "couldn't read" item. It reads nothing but the readings, and gives the same keys for the
    same readings in any order."""
    assembly = homework_assembly(readings, now=KEY_INSTANT)
    keys = [DraftRow(row.key, True) for row in assembly.rows]
    keys += [DraftRow(item.key, False) for item in assembly.unread]
    return tuple(sorted(keys))


def homework_assembly(
    readings: Sequence[StoredReading],
    *,
    now: datetime,
    only: Collection[CardPlace] | None = None,
) -> Assembly:
    """Put a draft's readings together, by their content alone, never their order.

    The cards of every reading are one set. A card takes a day only from its own due line or
    from a day heading above it in its own screenshot; no heading carries to another
    screenshot, and no card's text is evidence of where another card is, so no card, a clipped
    one included, is set aside for a copy read elsewhere.

    The cards read whole and dated are read as today's portal claims, and different dates stay
    separate. A card's layer is how many such cards above it in its screenshot, by top edge and
    then place, have its course and title, folded, its kind and its date. A row is the cards of
    one layer, one name and one effective date, read on their own: copies of one card in
    several screenshots, one assigned card with the due card of its due date, and any other
    cards of that layer, name and date, such as assigned cards due on one date under different
    days in different screenshots. Which row a card lands in depends on it and its own
    screenshot alone, so no other screenshot joins two cards one screenshot keeps apart; the
    row's content and key can depend on the other cards in its group. A row's key holds its
    layer, and its occurrence follows a paste's rounds over the name's rows, met in the order
    of each row's first card's walk, then layer. A row keeps every date its assigned cards were
    read under, with their places; when the dates disagree it settles on none, keeps its
    instructions once for each day, and its key holds the dates. A teacher's note card with a
    line of its title or instruction shaped as a day, a Missing line, a card or a mail
    program's date line is read as no task and is a card that couldn't be read. Any other
    teacher's note card under a
    readable day heading is read with the other note cards of its layer, its layer being how
    many note cards above it in its screenshot have its class, words and day; each task they
    read as is a row whose key holds its standing, unless it joins the one row read from cards
    that ``_named_card`` finds: that row keeps the task among its reading's joined notes, with
    the note's places and marks among its ``joined``, and keeps its reading, key, cards and
    marks as read, so what the note adds waits until the family selects the note. A labeled
    card of a reading made under a version in ``PRINTED_CARD_VERSIONS``, under a printed day
    line, is read with its instruction ended at its first line shaped like a day, a card or a
    due date, and the lines set apart are an item of their own beside its row (``_set_apart``).
    Every other card stays a visible item with its reason, never merged into another. ``now``
    stamps the claims and is in no key. With ``only``, the cards at those places alone are read,
    each at its place and under its own heading, and no other card adds words, marks or a date.
    """
    images: dict[str, tuple[str, HomeworkReading | None]] = {}
    for stored in readings:
        decoded = _decoded(stored)
        images[stored.sha256] = (_digest(stored, decoded), decoded)
    unread: dict[str, UnreadCard] = {}
    seen: list[_Seen] = []
    for sha, (digest, reading) in sorted(images.items(), key=lambda image: image[0]):
        if reading is None:
            key = _key({"reading": "undecodable", "image": sha, "stored": digest})
            unread[key] = UnreadCard(key, sha, None, None, "reading_unreadable")
        elif not reading.wrong_kind:
            seen += [
                item
                for item in _placed(sha, digest, reading)
                if only is None or CardPlace(sha, item.place) in only
            ]
    layers: dict[int, list[_Unit]] = {}
    noted: dict[int, list[_NoteSeen]] = {}
    matching: dict[tuple[object, ...], int] = {}
    matching_notes: dict[tuple[object, ...], int] = {}
    for item in sorted(seen, key=_top_down):
        card = item.card
        day = None if item.heading is None else item.heading.day
        if card is not None and day is not None and _is_note(card):
            words = _note_words(card) or ""
            block = NoteBlock(
                subject=card.course or "",
                day=day,
                paragraphs=(words,),
                line=0,
                suspect=_has_structure(card),
            )
            if block.suspect:
                found = _unread(item, "card_unreadable")
                unread[found.key] = found
                continue
            same_note = (item.sha256, _fold(card.course), words, day)
            note_layer = matching_notes.get(same_note, 0)
            matching_notes[same_note] = note_layer + 1
            noted.setdefault(note_layer, []).append(
                _NoteSeen(block, _marks(card, item.heading), CardPlace(item.sha256, item.place))
            )
            continue
        trimmed, aside = (
            (None, None) if card is None or card.clipped else _set_apart(card, item.heading)
        )
        portal = None if trimmed is None else _portal(trimmed, item.heading)
        if card is None or trimmed is None or portal is None:
            found = _unread(item, _reason(card))
            unread[found.key] = found
            continue
        if aside is not None:
            found = _set_aside(item, card, aside)
            unread[found.key] = found
        card = trimmed
        marks = _marks(card, item.heading)
        same = (item.sha256, _fold(portal.course), _fold(portal.title), portal.card, portal.when)
        layer = matching.get(same, 0)
        matching[same] = layer + 1
        place = CardPlace(item.sha256, item.place)
        unit = (_walk_order(portal, card, item.heading, marks), portal, marks, place)
        layers.setdefault(layer, []).append(unit)
    groups: list[tuple[tuple[object, ...], int, list[_Unit]]] = []
    for layer, units in sorted(layers.items()):
        by_card: dict[tuple[object, ...], list[_Unit]] = {}
        for unit in units:
            portal = unit[1]
            by_card.setdefault((_fold(portal.course), _fold(portal.title), portal.when), []).append(
                unit
            )
        for members in by_card.values():
            members.sort(key=lambda unit: unit[0])
            groups.append((members[0][0], layer, members))
    groups.sort(key=lambda group: (group[0], group[1]))
    rows: list[ScreenshotRow] = []
    rounds: dict[tuple[str, str], list[tuple[date, str | None]]] = {}
    taken: dict[int, dict[str, int]] = {}

    def keep(row: ScreenshotRow) -> None:
        in_layer = taken.setdefault(row.layer, {})
        if row.key in in_layer:
            # Two rows of one layer that would write the same: each later one shown as not
            # read, never merged.
            in_layer[row.key] += 1
            count = in_layer[row.key]
            repeat = _key({"repeated": row.key, "layer": row.layer, "count": count})
            unread[repeat] = UnreadCard(repeat, "", None, None, "repeated")
            return
        in_layer[row.key] = 0
        rows.append(row)

    read_under: dict[str, frozenset[date]] = {}
    for _, layer, members in groups:
        assigned = _assigned_days(members)
        cards_read = read_cards([portal for _, portal, _, _ in members], now=now)
        marks_of: list[set[str]] = [set() for _ in cards_read.readings]
        places_of: list[set[CardPlace]] = [set() for _ in cards_read.readings]
        days_of: list[set[date]] = [set() for _ in cards_read.readings]
        for (_, portal, marks, place), joined in zip(members, cards_read.joined, strict=True):
            marks_of[joined] |= marks
            places_of[joined].add(place)
            if portal.day is not None:
                days_of[joined].add(portal.day)
        for read, marked, places, days in zip(
            cards_read.readings, marks_of, places_of, days_of, strict=True
        ):
            written = _in_round(_unsettled(read, assigned, members), rounds)
            key = _key(_written(written, frozenset(marked), layer, assigned))
            read_under.setdefault(key, frozenset(days))
            keep(
                ScreenshotRow(
                    key, written, frozenset(marked), assigned, layer, tuple(sorted(places))
                )
            )
    for layer, sightings in sorted(noted.items()):
        for task, note_marks, note_places in _note_tasks(sightings):
            named = _named_card(rows, read_under, task)
            if named is not None:
                as_read = rows[named].reading
                kept = dataclasses.replace(as_read, joined_notes=(*as_read.joined_notes, task))
                source = JoinedSource(note_tag(task), note_marks, note_places)
                rows[named] = rows[named]._replace(
                    reading=kept, joined=(*rows[named].joined, source)
                )
                continue
            noted_reading = _in_round(note_reading(task, now=now), rounds)
            key = _key(_written(noted_reading, note_marks, layer, (), note=str(task.standing)))
            keep(ScreenshotRow(key, noted_reading, note_marks, (), layer, note_places))
    return Assembly(
        rows=tuple(sorted(rows, key=lambda row: row.key)),
        unread=tuple(sorted(unread.values(), key=lambda item: item.key)),
    )


def _digest(stored: StoredReading, decoded: HomeworkReading | None) -> str:
    """A stored reading's SHA-256 for its items' keys. Decoded, it is taken over the prompt
    and schema versions and the decoded reading with the selected student field left out, name
    and note. Not decoded, it is taken over the versions and the whole stored text, which can
    hold a name: a hash of it, not an anonymized form."""
    versions = [stored.prompt_version, stored.schema_version]
    if decoded is None:
        return _key([*versions, stored.body])
    return _key([*versions, decoded.model_dump(mode="json", exclude={"student"})])


def _assigned_days(members: list[_Unit]) -> tuple[AssignedDay, ...]:
    """Every distinct date a group's assigned cards were read under, earliest first, each with
    the places of the cards that show it, so no date is lost to the order the cards are read."""
    days: dict[date, set[CardPlace]] = {}
    for _, portal, _, place in members:
        if portal.card == "assigned" and portal.day is not None:
            days.setdefault(portal.day, set()).add(place)
    return tuple(AssignedDay(day, tuple(sorted(days[day]))) for day in sorted(days))


def _unsettled(
    reading: Reading, assigned: tuple[AssignedDay, ...], members: list[_Unit]
) -> Reading:
    """The reading as the row writes it: with assigned cards read under more than one date, it
    settles on none, so its assigned date is left empty, never the date read first, and its
    instructions are kept once for each day, so no day is chosen by the order cards are read."""
    if len(assigned) < 2:
        return reading
    origins = {name: by for name, by in reading.field_origins.items() if name != "assigned_on"}
    return dataclasses.replace(
        reading, assigned_on=None, field_origins=origins, instructions=_each_day(members)
    )


def _each_day(members: list[_Unit]) -> tuple[InstructionSeen, ...]:
    """A group's instructions once for each words and day they were read under, as the paste
    writes them (an assigned card's day is its heading's, a due card's its date), by day."""
    found: dict[tuple[str, date | None], InstructionSeen] = {}
    for _, portal, _, _ in members:
        if portal.instruction is None:
            continue
        day = portal.when if portal.card == "due" else portal.day
        seen = InstructionSeen(portal.instruction, SourceChannel.LMS, portal.card, day)
        found.setdefault((portal.instruction, day), seen)
    order = sorted(found, key=lambda words_day: (words_day[1] or date.min, words_day[0]))
    return tuple(found[words_day] for words_day in order)


def _in_round(
    reading: Reading, rounds: dict[tuple[str, str], list[tuple[date, str | None]]]
) -> Reading:
    """The reading with the occurrence a paste's rounds give it, its name's rows met in the
    order of each row's first card's walk, then layer: within a week of a round already met,
    that round's; otherwise a new round, ``None`` for the name's first, its due date after."""
    held = rounds.setdefault(reading.pair, [])
    day = reading.due_date
    if day is None:
        return reading
    for start, occurrence in held:
        if abs(start - day) < ANOTHER_OCCURRENCE:
            return dataclasses.replace(reading, occurrence=occurrence)
    occurrence = None if not held else day.isoformat()
    held.append((day, occurrence))
    return dataclasses.replace(reading, occurrence=occurrence)


class PlacedCard(NamedTuple):
    """A card as the assembly places it: where it was read, the card as the assembly reads it,
    and the day heading the assembly reads it under, if any. The card is the one read; for a card
    that becomes a row, with its instruction ended where the assembly ends it (``_set_apart``),
    so no line set apart from it is read as its words."""

    place: CardPlace
    card: Card | None
    heading: Heading | None


def cards_placed(readings: Sequence[StoredReading]) -> dict[CardPlace, PlacedCard]:
    """Every card of a draft's readings at its place, decoded and placed under its day heading
    exactly as ``homework_assembly`` places it, so a page can show what a row was read from.
    An unclipped card that becomes a row is given with its instruction ended where the assembly
    ends it, and a card that can't be a row is given whole, as the assembly keeps it, so the
    review reads a card's words as the assembly does. A reading that can't be decoded, or isn't
    a homework list, places no card."""
    out: dict[CardPlace, PlacedCard] = {}
    for stored in readings:
        reading = _decoded(stored)
        if reading is None or reading.wrong_kind:
            continue
        for item in _placed(stored.sha256, _digest(stored, reading), reading):
            place = CardPlace(item.sha256, item.place)
            card = item.card
            if card is not None and not card.clipped:
                trimmed = _set_apart(card, item.heading)[0]
                if _portal(trimmed, item.heading) is not None:
                    card = trimmed
            out[place] = PlacedCard(place, card, item.heading)
    return out


def _decoded(stored: StoredReading) -> HomeworkReading | None:
    """A stored reading as its model, or ``None`` when it can't be decoded as this schema's:
    its schema version is another, its prompt version is none of ``PROMPT_VERSIONS``, or its
    text doesn't fit the model. A reading made with any prompt of this schema decodes, and
    keeps the prompt version it was made with in its digest. Its headings name a day as that
    version reads one: stored under a version outside ``PRINTED_DAY_VERSIONS``, by the
    portal's form alone, which every reader of a heading's day then follows. Its cards are
    read as that version reads them: stored under a version outside
    ``PRINTED_CARD_VERSIONS``, as the portal's alone, a due line in the portal's form and the
    instruction whole. Both choices are made here from the stored version and are in neither
    the stored text nor the digest."""
    if stored.schema_version != SCHEMA_VERSION or stored.prompt_version not in PROMPT_VERSIONS:
        return None
    try:
        reading = HomeworkReading.model_validate_json(stored.body)
    except (ValueError, RecursionError):
        return None
    if stored.prompt_version not in PRINTED_DAY_VERSIONS:
        for heading in reading.headings:
            heading._portal_form_alone = True
    if stored.prompt_version not in PRINTED_CARD_VERSIONS:
        for card in reading.cards:
            if card is not None:
                card._portal_card_alone = True
    return reading


def _placed(sha: str, stored: str, reading: HomeworkReading) -> list[_Seen]:
    """Each card of a reading at its place, under the last heading above its top edge."""
    headings = sorted(reading.headings, key=lambda heading: heading.y)
    seen: list[_Seen] = []
    for place, card in enumerate(reading.cards):
        above = None
        if card is not None:
            above = next((h for h in reversed(headings) if h.y <= card.y_top), None)
        seen.append(_Seen(sha, stored, place, card, above))
    return seen


def _top_down(item: _Seen) -> tuple[str, int, int]:
    """A card's place in its screenshot from top to bottom: its image, its top edge, then its
    place in the reading, so copies are numbered alike however a reading lists them."""
    return item.sha256, -1 if item.card is None else item.card.y_top, item.place


def _as_read(card: Card) -> tuple[object, ...]:
    """A card's fields as read, text folded."""
    return (
        card.badge,
        _fold(card.course),
        _fold(card.title),
        _fold(card.instruction),
        _fold(card.footer),
    )


def _portal(card: Card, heading: Heading | None) -> PortalCard | None:
    """A whole card as a portal card, or ``None`` when it has no date or an unread name."""
    if not card.complete or card.course is None or card.title is None:
        return None
    day = None if heading is None else heading.day
    when = card.due if card.badge == "ASSIGNED" else day
    if when is None:
        return None
    return PortalCard(
        course=card.course,
        title=card.title,
        card="assigned" if card.badge == "ASSIGNED" else "due",
        when=when,
        day=day,
        instruction=card.instruction if instruction_words(card.instruction) else None,
    )


def _set_apart(card: Card, heading: Heading | None) -> tuple[Card, str | None]:
    """A card with its instruction ended at its first line shaped like a day, a card or a due
    date, and the lines set apart from it, if any.

    Only a labeled card read under a prompt version in ``PRINTED_CARD_VERSIONS``, under a
    heading that names its day by a printed list's dated day line rather than the portal's
    heading (``_printed_day``), is ended this way. Its first instruction line shaped like a day,
    a card or a due date (``intake.LOOKS_STRUCTURAL``, matched once the line is stripped), the
    shapes School text sets aside when a line doesn't read as one, and every line after it, as
    given, are set apart; the card keeps the lines before that one as its instruction, or none
    when they have no words. Any other card is given back as it is, with nothing set apart."""
    if (
        card._portal_card_alone
        or card.badge is None
        or card.instruction is None
        or not _printed_day(heading)
    ):
        return card, None
    lines = card.instruction.splitlines()
    first = next(
        (at for at, line in enumerate(lines) if LOOKS_STRUCTURAL.match(line.strip())), None
    )
    if first is None:
        return card, None
    before = "\n".join(lines[:first])
    kept = card.model_copy(update={"instruction": before if instruction_words(before) else None})
    return kept, "\n".join(lines[first:])


def _printed_day(heading: Heading | None) -> bool:
    """Whether a heading names its day by a printed list's dated day line, and not by the
    portal's heading."""
    if heading is None or heading.day is None:
        return False
    return DAY_LINE.match(heading.text.strip()) is None


def _set_aside(item: _Seen, card: Card, lines: str) -> UnreadCard:
    """The lines set apart from a card that is a row, as an item of their own: the card's class
    and title with those lines as its instruction and no due line, keyed by the card's item key
    (``_as_item``) and those lines."""
    shown = card.model_copy(update={"instruction": lines, "footer": None})
    key = _key({**_as_item(item), "set_aside": lines})
    return UnreadCard(key, item.sha256, item.place, shown, "instruction_set_aside")


def _marks(card: Card, heading: Heading | None) -> frozenset[str]:
    """The fields marked uncertain on a card, and its day heading when that was."""
    heading_mark = {"heading"} if heading is not None and heading.uncertain is not None else set()
    return card.uncertain_fields | heading_mark


def _walk_order(
    portal: PortalCard, card: Card, heading: Heading | None, marks: frozenset[str]
) -> tuple[object, ...]:
    """The content-fixed order: the card's date, class, title, assigned before due, then its
    own fields as read (instruction, footer, heading text, each field's presence and mark)."""
    return (
        portal.when,
        _fold(portal.course),
        _fold(portal.title),
        0 if portal.card == "assigned" else 1,
        _fold(card.instruction) or "",
        _fold(card.footer) or "",
        # A card under a heading comes before an equal one with none, so the day it was read
        # under is the one its words keep.
        heading is None,
        _text(heading) or "",
        (card.instruction is None, card.footer is None, heading is None),
        tuple(sorted(marks)),
        # Spacing alone, which folding reads as one, still decides between two copies.
        (portal.course, portal.title, card.instruction or "", card.footer or ""),
        "" if heading is None else heading.text,
    )


def _reason(card: Card | None) -> ItemReason:
    """Why a card couldn't be read as a row. A card shaped as a teacher's note is one with no
    readable day heading above it."""
    if card is None:
        return "card_unreadable"
    if card.clipped:
        return "clipped"
    if _is_note(card):
        return "no_day"
    if not card.complete:
        return "incomplete"
    return "no_day"


def _note_words(card: Card) -> str | None:
    """The words of a teacher's note on a card: its title, then its instruction, each
    single-spaced, joined by one space, as the reader may put a note in either field or split
    it across both. When one equals the other or begins it at a word boundary, only the longer
    is kept: "Essay" begins "Essay due Friday.", but "Study chapter 1" does not begin "Study
    chapter 10.", so both of those are kept. ``None`` when neither has words."""
    parts = [
        folded(text) for text in (card.title, card.instruction) if text is not None and _words(text)
    ]
    if len(parts) == 2 and _begins(parts[0], parts[1]):
        parts = [parts[1]]
    elif len(parts) == 2 and _begins(parts[1], parts[0]):
        parts = [parts[0]]
    return " ".join(parts) or None


def _begins(start: str, text: str) -> bool:
    """Whether ``start`` is ``text`` or begins it at a word boundary: what follows it in
    ``text`` is not a letter or a digit."""
    return text.startswith(start) and not text[len(start) : len(start) + 1].isalnum()


def _has_structure(card: Card) -> bool:
    """Whether a line of a note card's title or instruction, as read, before its words are
    single-spaced, is shaped as a day, a Missing line, a card or a mail program's date line,
    as a line of a pasted note that makes it suspect is."""
    return _structure_among(card.title, card.instruction)


def _structure_among(*texts: str | None) -> bool:
    """Whether a line of any of the texts, as given, before its words are single-spaced, is
    shaped as a day, a Missing line, a card or a mail program's date line."""
    return any(
        is_shaped_as_structure(line.strip())
        for text in texts
        if text is not None
        for line in text.splitlines()
    )


def _is_note(card: Card) -> bool:
    """Whether a card is shaped as a teacher's note: not clipped, no label and no due line, a
    course with words, its label not marked uncertain, and words of a note."""
    return (
        not card.clipped
        and card.badge is None
        and not _words(card.footer)
        and _words(card.course)
        and "badge" not in card.uncertain_fields
        and instruction_words(_note_words(card))
    )


def _note_tasks(
    sightings: Sequence[_NoteSeen],
) -> list[tuple[NoteTask, frozenset[str], tuple[CardPlace, ...]]]:
    """The tasks one layer's note cards read as, in one reading of all of them, so a task is
    read from the earliest school day it is listed under; each with the marks and places of
    the cards it was read from. The cards are given in an order fixed by their content. A
    deadline outside a school year of the task's first school day is named, not kept, as on a
    pasted note (``deadline_in_reach``)."""
    ordered = sorted(
        sightings,
        key=lambda seen: (
            seen.block.day,
            folded(seen.block.subject),
            seen.block.paragraphs,
            seen.block.subject,
            seen.place,
            tuple(sorted(seen.marks)),
        ),
    )
    own = [{folded(task.words) for task in read_notes([seen.block])} for seen in ordered]
    out: list[tuple[NoteTask, frozenset[str], tuple[CardPlace, ...]]] = []
    for task in map(deadline_in_reach, read_notes([seen.block for seen in ordered])):
        sources = [
            seen
            for seen, words in zip(ordered, own, strict=True)
            if folded(seen.block.subject) == folded(task.subject)
            and seen.block.day in task.seen_on
            and folded(task.words) in words
        ]
        marks = frozenset(mark for seen in sources for mark in seen.marks)
        out.append((task, marks, tuple(sorted(seen.place for seen in sources))))
    return out


def _named_card(
    rows: Sequence[ScreenshotRow], read_under: dict[str, frozenset[date]], task: NoteTask
) -> int | None:
    """Where the row of the card a note's task joins is among ``rows``: the one row read from
    cards that the task ``joins``, as a pasted note joins a card. ``read_under`` holds the
    school days each card row's cards were read under, by row key, for card rows alone.
    ``None`` when no row qualifies, or when several do."""
    return the_one(
        [
            index
            for index, row in enumerate(rows)
            if row.key in read_under
            and joins(row.reading, task, functools.partial(_under_any, read_under[row.key]))
        ]
    )


def _under_any(read: frozenset[date], days: Collection[date]) -> bool:
    """Whether one of the school days a card row's cards were read under is among ``days``."""
    return not read.isdisjoint(days)


def note_tag(task: NoteTask) -> str:
    """A joined note's tag among its card's joined notes: the digest of its first school day
    and its words, so a tick stays with its note whatever other notes join the card."""
    return _key([task.first_day.isoformat(), task.words])[:16]


def with_joined(reading: Reading, tags: Collection[str], now: datetime) -> Reading:
    """The reading with what each joined note the family selected adds, by its ``note_tag``;
    a tag none of its joined notes has is passed over. Its due date is never changed."""
    for task in reading.joined_notes:
        if note_tag(task) in tags:
            reading = _with_note(reading, task, now)
    return reading


def _with_note(reading: Reading, task: NoteTask, now: datetime) -> Reading:
    """A card's reading with what a note naming it adds, as a pasted note adds it: the claim of
    a deadline the note settles, seen in the teacher's note, and the task's words as one more
    instruction when they say more than the name and the deadline statement. A claim or an
    instruction the reading has is not added twice."""
    claims, instructions = reading.claims, reading.instructions
    if task.deadline is not None:
        noted = claim(SourceChannel.LMS, task.deadline, TEACHER_NOTE, now, PORTAL_CONFIDENCE)
        if noted not in claims:
            claims += (noted,)
    if says_more(task) and all(seen.text != task.words for seen in instructions):
        instructions += (InstructionSeen(task.words, SourceChannel.LMS, None, task.first_day),)
    return dataclasses.replace(reading, claims=claims, instructions=instructions)


def _as_item(item: _Seen) -> dict[str, object]:
    """What an item's key is made of: what was read of the card, its image's SHA-256, its
    reading's digest and its place there. No two cards share it, a recapture as new bytes
    included; a changed reading of the same image gives a new one, unless only the selected
    student changed, which the digest leaves out."""
    card = item.card
    return {
        "unread": None if card is None else [*_as_read(card), card.clipped, _text(item.heading)],
        "marks": [] if card is None else sorted(_marks(card, item.heading)),
        "image": item.sha256,
        "stored": item.stored,
        "place": item.place,
    }


def _unread(item: _Seen, reason: ItemReason) -> UnreadCard:
    """A card that couldn't be read as a row, keyed by what ``_as_item`` makes of it."""
    return UnreadCard(_key(_as_item(item)), item.sha256, item.place, item.card, reason)


def _written(
    reading: Reading,
    marks: frozenset[str],
    layer: int,
    assigned: tuple[AssignedDay, ...],
    *,
    note: str | None = None,
) -> dict[str, object]:
    """Everything a row would write, as read, with its marks and its layer: never a name, a
    position, a correction or an instant. A round of a recurring name is told by its own
    dates; its occurrence, which changes when an earlier round's screenshot arrives, is left
    out. Rows of one round share an occurrence, and the new-row id drawn from it, so nothing
    may tell rows apart by either; rows a week or more apart are never in one round.
    Its layer, how many matching cards are above its own in their screenshot, is kept, and no
    other screenshot changes it. Assigned dates that disagree are kept as their set of dates,
    never their cards' places, so a new date gives a new key and a recapture doesn't. A row
    read from a teacher's note keeps its standing as ``note``; a row read from cards has no
    such entry."""
    written: dict[str, object] = {
        "course": _fold(reading.course),
        "title": _fold(reading.title),
        "due_date": _day(reading.due_date),
        "assigned_on": _day(reading.assigned_on),
        "claims": sorted(
            [str(claim.channel), claim.asserted_value, claim.seen_in or ""]
            for claim in reading.claims
        ),
        "instructions": sorted(
            [_fold(seen.text) or "", seen.card or "", _day(seen.card_day)]
            for seen in reading.instructions
        ),
        "reports": sorted([report.status, _day(report.reported_on)] for report in reading.reports),
        "marks": sorted(marks),
        "layer": layer,
    }
    if len(assigned) > 1:
        written["assigned_dates"] = [_day(found.day) for found in assigned]
    if note is not None:
        written["note"] = note
    return written


def _key(payload: object) -> str:
    """The SHA-256 of one fixed serialization."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def _fold(text: str | None) -> str | None:
    return None if text is None else folded(text)


def _words(text: str | None) -> bool:
    return text is not None and bool(text.strip())


def _text(heading: Heading | None) -> str | None:
    return None if heading is None else folded(heading.text)


def _day(day: date | None) -> str:
    return "" if day is None else day.isoformat()
