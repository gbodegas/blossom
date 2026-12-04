# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Saving homework from a screenshot review.

A press of "Save selected homework" writes in this order, each step its own commit:

1. the press's answers, through the draft store (``ImportDraftsStore.keep_answers``);
2. the homework transaction, here: one ``comparing_and_writing`` block on the record store's
   connection that checks the press, writes the homework, the earlier-pick decisions, the
   acceptance with its ``[piece name, id]`` pairs, and deletes the saved pieces' answers;
3. closing the review when the save finished it.

"Nothing was saved" is true only when the homework transaction never committed. Once it has, a
failure closing the review, or any later step, leaves the save whole and is reported beside
it, and a resent press replays the save by its acceptance id.
"""

import contextlib
import dataclasses
import hashlib
import itertools
import json
import logging
import pathlib
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Final, cast

from blossom import intake
from blossom.candidates import readings_for
from blossom.captures import candidate_basis
from blossom.clock import Clock, day_at
from blossom.intake import (
    KNOWN,
    UPDATE,
    Change,
    IdentityAnswer,
    Kept,
    Reading,
    changes_for,
    keep,
)
from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.school_instructions import InstructionChoice
from blossom.screenshot_review import (
    DATE_FIELDS,
    JOINED,
    KINDS,
    PIECE_DATES,
    Corrections,
    DateQuestion,
    Destination,
    EarlierPick,
    ListEntry,
    Piece,
    PreviewEntry,
    SavedRow,
    SavedRows,
    Validation,
    answer_names,
    assignment_of,
    chosen_among,
    date_target,
    date_values,
    dates_key,
    defaults,
    destination_kind,
    drawn_from,
    entries,
    holds_words,
    instruction_field,
    instruction_index,
    joined_of,
    joined_subject,
    keeps_no_due,
    keeps_note_words,
    notes_landing,
    piece_as_read,
    pieces_from,
    preview,
    proposed_title,
    saved_notes,
    saved_under_another_title,
    set_offered,
    shared_due,
    slot_id,
    slot_occurrence,
    subject_for,
    subject_now,
    title_key,
    typed_day,
    typed_rename,
    undated_landing,
    unit_name,
    usable_correction,
    validate,
    value_json,
    value_of,
    wordless_card,
    wordless_field,
    written_dates,
)
from blossom.screenshots import (
    CardPlace,
    HomeworkReading,
    JoinedSource,
    PlacedCard,
    ScreenshotRow,
    cards_placed,
    homework_rows,
    note_tag,
)
from blossom.stores.failures import busy_file, failure_named
from blossom.stores.gradebook import (
    AnswerNotAsked,
    ConfirmedBy,
    GradeTransactionLost,
    NameFormNotSaved,
)
from blossom.stores.homework_saves import DraftForSave, HomeworkAcceptance, TransactionLeftOpen
from blossom.stores.import_drafts import ImportDraftsStore, StoredReading
from blossom.stores.intake_decisions import DecisionToKeep
from blossom.stores.project_state import Assignment, AssignmentKind, ProjectStateStore

# ------------------------------------------------------------------ the seam for crash tests


logger = logging.getLogger(__name__)

PACKAGE: Final = pathlib.Path(__file__).resolve().parent
"""Blossom's own code, whose lines an unexpected error's record names."""


def where_it_failed(error: BaseException) -> str:
    """The deepest line of Blossom's own code in ``error``'s traceback, as " at <file>:<line> in
    <function>"; empty when there is none. Only code's names, never what it was working on."""
    found = ""
    step = error.__traceback__
    while step is not None:
        ran = step.tb_frame.f_code
        file = pathlib.Path(ran.co_filename).resolve()
        if file.is_relative_to(PACKAGE):
            found = f" at {file.relative_to(PACKAGE).as_posix()}:{step.tb_lineno} in {ran.co_name}"
        step = step.tb_next
    return found


class SaveHooks:
    """A test-only seam: each method runs at a named point of a save and does nothing. It holds
    no state and decides nothing; production never passes one."""

    def after_keep(self, assignment_id: str) -> None:
        """After one destination's homework is written, inside the transaction."""

    def after_renamed(self, assignment_id: str) -> None:
        """After an earlier-pick decision is written, inside the transaction."""

    def before_acceptance(self) -> None:
        """Before the acceptance and the answer deletes, inside the transaction."""

    def after_commit(self) -> None:
        """After the homework transaction commits, before the review is closed."""


NO_HOOKS = SaveHooks()


# ------------------------------------------------------------------ a press and its outcome


@dataclasses.dataclass(frozen=True)
class SavePress:
    """A "Save selected homework" press, after its answers are kept: the review, its version
    after them, the page's acceptance id, the pressed units and their signed digests, the
    defaults the page showed, the typed corrections, and what each read screenshot's student
    line is against her record. The answers to the name question are read from the review's
    own stored answers, inside the save."""

    student_id: str
    draft_id: str
    version: int
    acceptance_id: str
    units: tuple[str, ...]
    digests: Mapping[str, tuple[str, ...]]
    defaults_posted: Mapping[str, str]
    corrections: Corrections
    names: Mapping[str, tuple[str, str | None]]
    """Each read image's student line, by its SHA-256: its status against her record
    (``matches``, ``first_use``, ``not_confirmed``, ``confirm_again`` or ``missing``) and its
    keyed form, which keys the stored answer to the name question."""
    name_key: bytes
    """The key name forms are made under, for "Yes, this is her name" to add the keyed form."""
    progress_revision: int
    """The review's progress revision the page's post was typed against; a save compares it with
    the stored one."""
    role: str = "parent"
    screenshot_answers: Mapping[tuple[str, str], tuple[str, str]] = dataclasses.field(
        default_factory=dict
    )
    """The press's name and split answers, (kind, subject) to (value, digest). They describe the
    screenshots, none is stored before the transaction, and the transaction stores them only
    beside homework it adds or updates (``_answers_kept``)."""
    screenshot_answers_withdrawn: frozenset[tuple[str, str]] = frozenset()
    """The name and split answers the press left blank, by kind and subject, taken back on the same
    terms."""


@dataclasses.dataclass(frozen=True)
class Saved:
    """The homework transaction committed: what it saved, which pressed units it didn't, and
    what after it didn't complete."""

    acceptance_id: str
    pairs: tuple[tuple[str, str], ...]
    saved_units: tuple[str, ...]
    progress_revision: int
    """The review's progress revision this save's own transaction raised it to."""
    changed_units: tuple[str, ...] = ()
    already_units: tuple[str, ...] = ()
    closed: bool = False
    incomplete: tuple[str, ...] = ()
    counts: tuple[int, int, int, int] = (0, 0, 0, 0)
    """Assignments added, updated and already saved by this save, and what is left to check:
    open pieces, rows waiting on their split question and "couldn't read" items."""
    stored: tuple[tuple[str, str, str], ...] = ()
    """The corrections this save can show it stored, and the dates and the class, title and
    instructions boxes left as read that it can show the assignments it saved them to hold, each
    by its key, field and text (``stored_corrections``). ``pairs`` says where pieces landed, not
    what they kept: a choice among dates or instructions can leave what was typed off an
    assignment it names."""
    consumed: frozenset[tuple[str, str]] = frozenset()
    """The answers, by kind and subject, this save's own transaction took off the review with the
    pieces it saved: none of them stays stored."""
    screenshot_answers_kept: frozenset[tuple[str, str]] = frozenset()
    """The name and split answers, by kind and subject, this save's own transaction stored: each
    one that differed from the answer the review held."""
    screenshot_answers_withdrawn: frozenset[tuple[str, str]] = frozenset()
    """The name and split answers, by kind and subject, this save's own transaction took back."""


@dataclasses.dataclass(frozen=True)
class Replayed:
    """The acceptance id was recorded already: the earlier save's outcome, and nothing written."""

    acceptance_id: str
    pairs: tuple[tuple[str, str], ...]


@dataclasses.dataclass(frozen=True)
class AlreadySaved:
    """Every pressed unit was saved by another press of this review; nothing written."""

    units: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class NotSaved:
    """The homework transaction didn't commit, so nothing of the homework was written."""

    reason: str
    """``absent``, ``closed``, ``expired``, ``behind`` (the review's progress revision isn't the
    page's), ``stale``, ``gate``, ``open`` (a pressed unit still
    has a question, a field to confirm or the name question to answer), ``names`` (pressed units
    from screenshots whose names need different answers), ``changed``, ``busy`` or
    ``failed``."""
    changed_units: tuple[str, ...] = ()
    already_units: tuple[str, ...] = ()


SaveOutcome = Saved | Replayed | AlreadySaved | NotSaved


class _Changed(Exception):
    """Inside the transaction: the record answered a write differently from the preview."""


# ------------------------------------------------------------------ the record as read


class OneTarget:
    """The record with every assignment but one hidden, so a reading lands on that one, or on a
    new row when none is shown. Everything else is the store's own."""

    def __init__(self, store: ProjectStateStore, shown: str | None) -> None:
        self._store = store
        self._shown = shown

    def all_assignments(self) -> list[Assignment]:
        """The shown assignment alone, or nothing."""
        return [a for a in self._store.all_assignments() if a.assignment_id == self._shown]

    def record_intake_decision(self, *_: object, **__: object) -> None:
        """Nothing: the parent's choice of the shown assignment answers the record's question of
        which homework a card is about only to land the card there. A review of screenshots
        keeps no such answer as a decision; its only decisions are the ``renamed`` ones the
        save writes itself."""

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - the store's own members
        return getattr(self._store, name)


def _view(store: ProjectStateStore, shown: str | None) -> ProjectStateStore:
    """The record as ``keep`` and ``changes_for`` read it, with one assignment shown."""
    return cast("ProjectStateStore", OneTarget(store, shown))


class ReadOnce:
    """The record as one working out of a review reads it. While ``reading`` is open, every
    assignment is read from the record once, at the first ask, and that read answers each ask
    after it; before and after, each ask reads the record. Everything else is the store's own."""

    def __init__(self, store: ProjectStateStore) -> None:
        self._store = store
        self._open = False
        self._read: list[Assignment] | None = None

    @contextlib.contextmanager
    def reading(self) -> Iterator[ProjectStateStore]:
        """One working out of the review, which writes nothing: the record its reads go through.
        The read it keeps ends with it."""
        self._open = True
        try:
            yield cast("ProjectStateStore", self)
        finally:
            self._open = False
            self._read = None

    def all_assignments(self) -> list[Assignment]:
        """Every assignment on record: the one read while ``reading`` is open, else a read of its
        own."""
        if not self._open:
            return self._store.all_assignments()
        if self._read is None:
            self._read = self._store.all_assignments()
        return list(self._read)

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 - the store's own members
        return getattr(self._store, name)


def chosen_answers(
    readings: tuple[Reading, ...],
    view: ProjectStateStore,
    target: str | None,
    kinds: Mapping[int, AssignmentKind] | None = None,
) -> dict[int, IdentityAnswer]:
    """The parent's choice of ``target`` as the answer to each card's question of which
    homework it is about, where the record asks one that lists it, as it asks before landing a
    card on homework made from her note."""
    if target is None:
        return {}
    return {
        change.key: IdentityAnswer(target, change.identity_shown, change.identity_basis)
        for change in changes_for(readings, view, kinds=kinds, chosen=(target,))
        if change.identity_asked and target in change.identity_shown
    }


def saved_rows(record: ProjectStateStore, *, claims: bool = False) -> dict[str, SavedRow]:
    """Every saved assignment as the review compares pieces with it; with ``claims``, the
    due-date claims the record keeps under it as well, which a joined note and a card's
    school dates are compared with."""
    return rows_and_due_origins(record, claims=claims)[0]


def rows_and_due_origins(
    record: ProjectStateStore, *, claims: bool = False, strict: bool = True
) -> tuple[SavedRows, dict[str, SourceChannel]]:
    """The saved rows ``saved_rows`` gives and, from the same read of the record, the channel
    each one's due date came from, where the record keeps one. Each call reads the record and
    gives rows of its own (``SavedRows``), with no card's list kept from a read before it: a
    page's load, a press and the read inside a Save's own transaction each compare the cards
    with the rows they read. With ``strict``, a claim that
    can't be read refuses the read (``UnreadableClaim``), as a joined note's comparison needs;
    without it, such a claim is read around and logged, and its row is compared by the claims
    that can be read."""
    everything = record.all_assignments()
    origins = {
        item.assignment_id: channel
        for item in everything
        if (channel := item.origins.get("due_date")) is not None
    }
    names = [a.assignment_id for a in everything]
    found = record.school_instruction_readings(names)
    readable = found.readable
    if not claims:
        claimed: Mapping[str, Sequence[SourceRecord]] = {}
    elif strict:
        claimed = record.deadline_records_by_assignment(names)
    else:
        claimed = record.read_claims(names).records
    out = {}
    for item in everything:
        standing = readable.get(item.assignment_id)
        kept = () if standing is None else standing.kept
        further = () if standing is None else found.further.get(item.assignment_id, ())
        words = frozenset(i.text for i in kept)
        current = () if standing is None else standing.texts
        out[item.assignment_id] = SavedRow(
            item.assignment_id,
            item.course,
            item.title,
            item.due_date,
            item.assigned_on,
            words,
            current[0] if current else None,
            max(0, len(current) - 1),
            str(item.kind.value),
            frozenset((" ".join(i.text.split()), i.card_day) for i in kept)
            | frozenset((" ".join(text.split()), day) for text, day in further),
            frozenset(
                (said.channel, said.asserted_value, said.seen_in)
                for said in claimed.get(item.assignment_id, [])
            ),
            frozenset(
                (" ".join(text.split()), day, course)
                for text, day, course in found.read_in.get(item.assignment_id, ())
            ),
        )
    return SavedRows(out), origins


def earlier_picks(record: ProjectStateStore, pieces: Sequence[Piece]) -> list[EarlierPick]:
    """The record's ``renamed`` decisions for the pieces' names, as they stand and as read."""
    as_read = (piece_as_read(p) for p in pieces)
    decided = record.intake_decisions(
        {p.pair for p in pieces} | {read.pair for read in as_read if read is not None}
    )
    return [
        EarlierPick(item.course, item.title, item.lands_on, item.sequence)
        for answers in decided.values()
        for item in answers
        if item.kind == "renamed"
    ]


def landing(record: ProjectStateStore, reading: Reading, target: str) -> Reading:
    """The reading as it lands on ``target``: under the target's class and title when they
    differ, as for a linked or found row. A teacher's note it was read from takes the class its
    card has, the one the record recognizes it by (``intake.noted_as``), whatever class it was
    read under and whatever the target's is."""
    note = reading.teacher_note
    if note is not None and intake.class_read(note) != reading.pair[0]:
        corrected = dataclasses.replace(note, subject=reading.course)
        reading = dataclasses.replace(reading, teacher_note=corrected)
    row = next((a for a in record.all_assignments() if a.assignment_id == target), None)
    if row is not None and intake.pair(row.course, row.title) != reading.pair:
        return dataclasses.replace(reading, course=row.course, title=row.title)
    return reading


def writes_nothing_test(
    record: ProjectStateStore, kinds: Mapping[str, str]
) -> Callable[[Piece, str], bool]:
    """The record's own test of whether landing a piece on an assignment writes nothing: every
    claim, report and instruction kept there already, and no kind or date to change."""

    def check(piece: Piece, target: str) -> bool:
        if piece.reading is None or not any(
            a.assignment_id == target for a in record.all_assignments()
        ):
            return False
        chosen = {0: AssignmentKind(kinds[piece.name])} if piece.name in kinds else None
        view = _view(record, target)
        readings = (landing(record, piece.reading, target),)
        answers = chosen_answers(readings, view, target, chosen)
        [change] = changes_for(
            readings, view, kinds=chosen, identities=answers or None, chosen=(target,)
        )
        return (
            change.on_record is not None
            and change.on_record.assignment_id == target
            and change.state == KNOWN
        )

    return check


def instruction_question(
    record: ProjectStateStore, dest: tuple[str, ...], members: Sequence[Piece]
) -> Change | None:
    """The change carrying the record's question about which instructions apply, for every
    piece going to an existing destination; None when nothing is asked."""
    if dest[0] == "new" or not members:
        return None
    readings = tuple(
        landing(record, p.reading, dest[1])
        for p in sorted(members, key=lambda q: q.name)
        if p.reading
    )
    view = _view(record, dest[1])
    changes = changes_for(
        readings,
        view,
        occurrences=dict.fromkeys(range(len(readings)), UPDATE),
        identities=chosen_answers(readings, view, dest[1]) or None,
        chosen=(dest[1],),
    )
    return next((c for c in changes if c.instructions_asked), None)


def instruction_subject(dest: tuple[str, ...], names: Sequence[str], revision: int) -> str:
    """The instruction answer's subject: the destination, its sorted pieces and the revision
    shown."""
    return json.dumps([list(dest), sorted(names), revision], separators=(",", ":"))


CONFIRMABLE: Final = frozenset({"badge", "course", "title", "instruction", "footer", "heading"})
"""The fields a reader can mark uncertain that the parent confirms as read or corrects."""
UNCONFIRMED: Final = ("first_use", "not_confirmed", "confirm_again")
"""The statuses of a student line whose name question asks "Yes, this is her name"."""


CORRECTABLE: Final = (CONFIRMABLE - {"badge"}) | frozenset(PIECE_DATES)
"""The fields a parent may type a correction for: class and title, dates, and an instruction,
besides each instruction text by its index (``correctable``). The due or assigned label is
confirmed as read, never typed."""
MANY_LINES: Final = frozenset({"instruction"})
"""The fields whose correction is typed in a box of several lines, each instruction text's
among them."""


def correctable(field: str) -> bool:
    """Whether a field takes a typed correction."""
    return field in CORRECTABLE or instruction_field(field)


def correction_text(field: str, value: str) -> str:
    """A typed correction as it is kept: in a box of several lines, which a browser posts with
    a carriage return and a line feed, every line ending made one line feed, as a paste's are;
    otherwise as typed."""
    if field not in MANY_LINES and not instruction_field(field):
        return value
    return value.replace("\r\n", "\n").replace("\r", "\n")


def canonical(text: str) -> str:
    """A text as a box and its value with no correction are compared: line endings made line
    feeds, then stripped."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def read_digest(text: str) -> str:
    """The digest a box carries beside it of its value with no correction, which a box posted
    unchanged matches once canonical: read only to give typing back from a review that has
    gone."""
    return hashlib.sha256(canonical(text).encode()).hexdigest()[:16]


def confirm_fields(piece: Piece) -> frozenset[str]:
    """The fields of a piece the parent confirms or corrects. An unsure day heading names the
    date of the card it is over: its due date over a due card, which the due line names too, so
    one due-date field (``footer``) stands for both; its assigned date over an assigned card
    (``heading``)."""
    fields = {f for f in piece.uncertain if f in CONFIRMABLE}
    if "heading" not in fields:
        return frozenset(fields)
    unsure = [one for one in piece.seen if one.heading_unsure]
    if not unsure:
        if date_target(piece.reading, "heading") == "due":
            fields = (fields - {"heading"}) | {"footer"}
        return frozenset(fields)
    fields.discard("heading")
    if any(one.card == "due" for one in unsure):
        fields.add("footer")
    if any(one.card == "assigned" for one in unsure):
        fields.add("heading")
    return frozenset(fields)


def asked_as(piece: Piece, marks: Collection[str]) -> frozenset[str]:
    """These marks under the names the piece's questions ask them by, as ``confirm_fields``
    names its uncertain fields: an unsure day heading is its due date or its assigned date."""
    return confirm_fields(dataclasses.replace(piece, uncertain=frozenset(marks)))


def noting(piece: Piece, field: str) -> tuple[JoinedSource, ...]:
    """The piece's selected joined notes that mark this field, under the name its question
    asks it by, in tag order. Where there is one, only "Confirm as read" answers the field,
    under a subject that names them (``confirm_of``), and no correction does."""
    marking = [source for source in piece.noted if field in asked_as(piece, source.marks)]
    return tuple(sorted(marking, key=lambda source: source.tag))


def words_kept_as_read(piece: Piece) -> bool:
    """Whether a piece was read from a teacher's note, whose words have no Instructions box: an
    instruction correction of its row is another card's and changes nothing of it."""
    return piece.reading is not None and piece.reading.teacher_note is not None


def split_note(piece: Piece) -> bool:
    """Whether a piece is the teacher's note of a row answered "These are different assignments",
    a card of its own beside the row's school cards. The row's boxes are theirs, so nothing typed
    in one answers what the reader was unsure of in the note."""
    return words_kept_as_read(piece) and piece.name != piece.key


def box_texts(piece: Piece) -> tuple[str, ...]:
    """The instruction texts of the piece's row that an Instructions box each corrects, as read,
    in the boxes' order: none for a piece whose words have no box (``words_kept_as_read``)."""
    return () if piece.as_read is None or words_kept_as_read(piece) else piece.as_read.texts


def box_answers(piece: Piece, field: str) -> bool:
    """Whether an unsure field has a box, on the card that asks of it, whose correction answers it.
    One a selected joined note marks (``noting``) and the due or assigned label (``badge``) have
    none. A date has its piece's own box. Any other field has its row's, apart from those of a
    split row's note (``split_note``) and the instructions of any teacher's note
    (``words_kept_as_read``). Only "Confirm as read" answers a field with none."""
    if noting(piece, field) or field == "badge":
        return False
    if field in PIECE_FIELDS:
        return True
    return not (split_note(piece) or (field == "instruction" and words_kept_as_read(piece)))


def fold_answers(piece: Piece, field: str, corrections: Corrections) -> bool:
    """Whether a correction Blossom can use answers an unsure field: the row's box for its
    class, title or instructions, and the piece's own box for its due date (``footer``) or
    assigned date (``heading``), an assigned date given as none among them. The instructions
    are answered card by card: each of the piece's cards whose instructions the reader wasn't
    sure of only by its own correction, a card that read words by a replacement or removal of
    the text it read (one text read by two cards answers for both), a card read with none by
    words typed in its own empty box; nothing typed for another card stands for it. Where no
    card of the piece is marked so, an instruction correction answers where it takes effect:
    for a text the row has, or for one of the row's cards read with no words. In saved
    progress of shape 3, the field's own correction answers it. A field with no box of its own
    (``box_answers``) is answered by no correction."""
    if not box_answers(piece, field):
        return False
    row = corrections.get(piece.key, {})
    dates = corrections.get(dates_key(piece.name), {})
    if usable_correction(field, row.get(field)):
        return True
    if field == "instruction":
        own = own_wordless(piece)
        read_words = own_unsure_texts(piece)
        if own or read_words:
            boxes = [f"instruction:{index}" for index in read_words]
            return all(
                name in row and (row[name] is None or usable_correction(name, row[name]))
                for name in boxes
            ) and all(usable_correction(f, row.get(f)) for f in map(wordless_field, own))
        read = piece.as_read
        texts = 0 if read is None else len(read.texts)
        cards = () if read is None else read.wordless
        for name, value in row.items():
            index = instruction_index(name)
            if index is not None and index < texts:
                if value is None or usable_correction(name, value):
                    return True
            elif wordless_card(name) in cards and usable_correction(name, value):
                return True
        return False
    if field == "footer":
        return usable_correction("due", dates.get("due"))
    if field == "heading":
        given = dates.get("assigned")
        return "assigned" in dates and (given is None or usable_correction("assigned", given))
    return False


def own_unsure_texts(piece: Piece) -> tuple[int, ...]:
    """The indexes of the texts the piece's own cards read whose instructions the reader wasn't
    sure of, each once."""
    read = piece.as_read
    if read is None:
        return ()
    return tuple(dict.fromkeys(index for card, index in read.unsure_texts if card in piece.cards))


def own_carried(piece: Piece) -> tuple[CardPlace, ...]:
    """The piece's own cards read with no words, the reader sure of them, whose own field
    holds words converted from saved progress of shape 3: each offers its box, holding them. A
    teacher's note's card offers none (``words_kept_as_read``)."""
    read = piece.as_read
    if read is None or words_kept_as_read(piece):
        return ()
    return tuple(c for c in read.carried if c in piece.cards)


def own_wordless(piece: Piece) -> tuple[CardPlace, ...]:
    """The piece's own cards read with no instruction words whose instructions the reader
    wasn't sure of: each offers one empty Instructions box, among its row's boxes, whose words
    go to this piece. A teacher's note's card offers none (``words_kept_as_read``)."""
    read = piece.as_read
    if read is None or words_kept_as_read(piece):
        return ()
    return tuple(c for c in read.wordless if c in piece.cards)


def fold_reads(state: "ReviewState") -> dict[tuple[str, str], str | None]:
    """Each box the review's open cards offer, by key and field, with its value with no
    correction as a box is compared with it: a row's class, title and each instruction text,
    canonical, the empty box of each open card read with no words it wasn't sure of, and the
    box of each open card read with no words that holds converted words (``own_carried``); a
    piece's due date (none while which due date waits) and assigned date, as ISO dates or
    None."""
    out: dict[tuple[str, str], str | None] = {}
    for piece in state.open:
        read = piece.as_read
        if read is None:
            continue
        out[(piece.key, "course")] = canonical(read.course)
        out[(piece.key, "title")] = canonical(read.title)
        for index, text in enumerate(box_texts(piece)):
            out[(piece.key, f"instruction:{index}")] = canonical(text)
        for card in (*own_wordless(piece), *own_carried(piece)):
            out[(piece.key, wordless_field(card))] = ""
        key = dates_key(piece.name)
        out[(key, "due")] = None if read.due is None else read.due.isoformat()
        out[(key, "assigned")] = None if read.assigned is None else read.assigned.isoformat()
    return out


def unreadable_dates(piece: Piece, corrections: Corrections) -> tuple[str, ...]:
    """The piece's own dates typed as text Blossom can't read as a date: kept as typed, they
    leave the piece open, so nothing of them is saved."""
    dates = corrections.get(dates_key(piece.name), {})
    return tuple(
        field
        for field in PIECE_DATES
        if isinstance(dates.get(field), str) and not usable_correction(field, dates.get(field))
    )


def confirm_subject(key: str, field: str) -> str:
    """A confirmation's subject: the row key and the field, or for a date or any field of a split
    row's note, the piece name and the field (``asked_apart``, ``confirm_of``)."""
    return json.dumps([key, field], separators=(",", ":"))


PIECE_FIELDS: Final = frozenset({"footer", "heading"})
"""The unsure fields each piece confirms or corrects on its own: its due date and its assigned
date, which its own date boxes set. Every other field is its row's, apart from those of a split
row's note (``asked_apart``)."""


def asked_apart(piece: Piece, field: str) -> bool:
    """Whether an unsure field is the piece's own to confirm, on its own card: a date
    (``PIECE_FIELDS``), or any field of a split row's note (``split_note``)."""
    return field in PIECE_FIELDS or split_note(piece)


def confirm_owner(piece: Piece, field: str) -> str:
    """Whose confirmation answers a piece's unsure field: the piece's own for a date and for any
    field of a split row's note (``asked_apart``), its row's for any other. A piece of a row that
    isn't split is named by its row key, so both are the same there."""
    return piece.name if asked_apart(piece, field) else piece.key


def confirm_of(piece: Piece, field: str) -> str:
    """The subject of the confirmation that answers a piece's unsure field: its owner and the
    field and, where selected joined notes of the piece mark the field (``noting``), their
    tags in order as a third element. A confirmation given with other notes ticked, or with
    none, is another subject's, so it answers nothing of these; with their ticks taken off,
    the subject is the earlier one, whose answer stands."""
    owner = confirm_owner(piece, field)
    tags = sorted({source.tag for source in noting(piece, field)})
    if not tags:
        return confirm_subject(owner, field)
    return json.dumps([owner, field, tags], separators=(",", ":"))


def confirm_posted(subjects: Iterable[str], owner: str, field: str) -> str:
    """The subject under which a post confirms this owner's field, among the subjects of the
    confirmations it holds: the one that names joined notes where it holds one, as a page
    that asks of them offers no other box for the field, else the owner's own
    (``confirm_subject``), which is also given where the post holds neither."""
    found = []
    for subject in subjects:
        try:
            parts = json.loads(subject)
        except ValueError:
            continue
        if isinstance(parts, list) and parts[:2] == [owner, field]:
            found.append((len(parts), subject))
    return max(found)[1] if found else confirm_subject(owner, field)


def student_line(body: str) -> str | None:
    """The selected student's name as a stored homework reading holds it; it is passed to the
    record only to make its keyed form, and never kept elsewhere."""
    try:
        return HomeworkReading.model_validate_json(body).student.name
    except ValueError:
        return None


def _confirmed_by(role: str) -> ConfirmedBy:
    """Who answered "Yes, this is her name": a parent, or the household with the sign-in off."""
    return "household" if role == "household" else "parent"


def correction_digest(
    fields: Mapping[str, str | None] | None, dates: Mapping[str, str | None] | None = None
) -> str:
    """The digest of the corrections an answer was stored with: its row's, and for a
    destination its piece's own dates under ``date``. With none it is the digest of nothing."""
    merged: dict[str, object] = dict(sorted((fields or {}).items()))
    if dates:
        merged["date"] = dict(sorted(dates.items()))
    text = json.dumps(merged, separators=(",", ":")) if merged else ""
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def piece_digest(piece: Piece, corrections: Corrections) -> str:
    """The digest a piece's destination answer is stored with: its row's corrections and its
    own dates, so an edit of another piece's date, or words typed for another piece's card read
    with none, leaves it."""
    row = {
        field: value
        for field, value in (corrections.get(piece.key) or {}).items()
        if (card := wordless_card(field)) is None or card in piece.cards
    }
    return correction_digest(row, corrections.get(dates_key(piece.name)))


# ------------------------------------------------------------------ the review's state


Rework = Callable[[Mapping[str, Destination]], tuple[Validation, tuple[PreviewEntry, ...]]]
"""Another mapping's checks and preview, against the same record and answers."""


@dataclasses.dataclass(frozen=True)
class ReviewState:
    """Everything a review page and a save work from, built from the draft's tables and the
    record as one read sees them."""

    pieces: tuple[Piece, ...]
    asking: tuple[ScreenshotRow, ...]
    saved: Mapping[str, str]
    rows: Mapping[str, SavedRow]
    picks: tuple[EarlierPick, ...]
    stored: Mapping[str, Destination]
    lost: frozenset[str]
    defaults: Mapping[str, Destination]
    defaulted: frozenset[str]
    mapping: Mapping[str, Destination]
    kinds: Mapping[str, str]
    values: Mapping[tuple[str, str], str]
    validation: Validation
    entries: Mapping[str, list[ListEntry]]
    preview: tuple[PreviewEntry, ...]
    asked: Mapping[tuple[str, ...], Change | None]
    held: Mapping[tuple[str, str], str]
    """The draft's kept answers by kind and subject, each as its tables store it."""
    rework: "Rework" = dataclasses.field(default=lambda _: (Validation((), {}), ()), compare=False)
    """The checks and preview another mapping of these pieces would have, as an offer shows it,
    against the same record and answers."""
    every_row: tuple[ScreenshotRow, ...] = dataclasses.field(default=(), compare=False)
    """Every row of the review, those set aside included, read only to name what a press typed and
    to compare a box it sent with the row's text as read."""
    proven: frozenset[tuple[str, str]] = frozenset()
    """Each joined note, by piece name and note tag, that the record shows saved on the row its
    piece lands on (``saved_notes``): it starts ticked with no answer kept, and a press that
    leaves it unticked keeps that as an answer."""
    joined_previews: tuple[tuple[PreviewEntry, ...], ...] = ()
    """Where a piece has a joined note, the preview with every joined note unticked, with every
    one ticked, and with each one ticked alone and unticked alone, at the same destinations and
    answers, so the group's check covers each joined note's selected and unselected effects
    alike, alone or beside the others (``unit_digests``)."""
    due_origins: Mapping[str, SourceChannel] = dataclasses.field(default_factory=dict)
    """The channel each saved row's due date came from, by row, where the record keeps one,
    read with ``rows``: the page names a saved date by it."""
    answered_ways: Mapping[str, tuple[tuple[PreviewEntry, ...], ...]] = dataclasses.field(
        default_factory=dict
    )
    """By unit name, where its destinations ask which due or assigned date applies, whether it is
    homework or a task, or which instructions apply, the preview of the pieces its check reads
    (``checked_beside``) with each combination of the answers its date and kind questions sign
    (``signed_values``), the instruction question counted as answered with no choice held, at the
    joined notes' ticks the check covers too: every answer of a question a Save answers and
    writes in one press, answered or not, and for a due-date question whose answer a Save
    writes only after a page has shown it, the answer held alone, or the question left open
    where none is held (``waiting``). The unit's check is those previews' digests
    (``unit_digests``), so each date typed for one of the options previewed is in them."""
    waiting: Mapping[str, tuple[str, ...]] = dataclasses.field(default_factory=dict)
    """By unit name, a mark for each due-date question of its check that signs the held answer
    alone (``signed_values``) and has none held: the question's subject and the answers it
    offers. The unit's check holds each mark in place of the question's effects
    (``unit_digests``). No answer's effect equals a mark, so the check of a unit whose question is
    open equals none of the same unit answered, keeping no due date included, though the preview
    with the question open and the one keeping no due date say the same."""
    ready_answered: frozenset[str] = frozenset()
    """The units of ``answered_ways`` ready to save under each of those previews: the page offers
    each one's tick beside its questions. A unit with a due-date question left open in them
    (``waiting``) is not ready and not here, whichever answer it would be ready under."""
    pieces_with: Callable[[Corrections], tuple[Piece, ...]] = dataclasses.field(
        default=lambda _: (), compare=False
    )
    """These pieces worked out with other corrections, from the tables this state was read from,
    with no further read of the record."""
    asked_again: frozenset[tuple[str, str]] = frozenset()
    """The due-date answers, by kind and subject, held for other answers than their questions
    offer as the cards and the record stand (``offered_digest``): each question is asked again
    with nothing chosen, and a press's own choice of one is not drawn as chosen."""
    due_offered: Mapping[tuple[str, str], str] = dataclasses.field(default_factory=dict)
    """Each due-date question asked as the cards and the record stand, by kind and subject, with
    the digest of the answers it offers (``set_offered``), answered or not."""
    due_kept: Mapping[tuple[str, str], str] = dataclasses.field(default_factory=dict)
    """Each due-date answer held, by kind and subject as stored, with the digest it was kept
    with: it stands only where its question is asked with that digest (``due_offered``)."""
    cleared: Mapping[str, str] = dataclasses.field(default_factory=dict)
    """How often each due-date question's answer was cleared (``DraftForSave.cleared``)."""

    @property
    def by_name(self) -> dict[str, Piece]:
        """The pieces by name."""
        return {p.name: p for p in self.pieces}

    @property
    def open(self) -> list[Piece]:
        """The pieces this review hasn't saved."""
        return [p for p in self.pieces if p.name not in self.saved]


def answer_values(
    answers: Mapping[tuple[str, str], tuple[str, str]],
) -> dict[tuple[str, str], str]:
    """A draft's stored answers by kind and subject in the form ``subject_for`` gives. An answer
    stored in that form wins over any naming the same new slot by its class and title. Answers
    naming it by class and title answer where they agree; where two of them disagree, as a
    review kept before its title was corrected can hold, which one is hers can't be told, so
    the question is asked again."""
    named: dict[tuple[str, str], str] = {}
    by_name: dict[tuple[str, str], set[str]] = {}
    for (kind, subject), (value, _) in answers.items():
        slot_form = subject_now(subject)
        if slot_form == subject:
            named[(kind, subject)] = value
        else:
            by_name.setdefault((kind, slot_form), set()).add(value)
    out = {key: next(iter(values)) for key, values in by_name.items() if len(values) == 1}
    out.update(named)
    return out


def review_state(
    record: ProjectStateStore,
    tables: DraftForSave,
    *,
    now: datetime,
    corrections: Corrections,
    defaults_posted: Mapping[str, str] | None = None,
    defaults_shown: Mapping[str, str] | None = None,
    withheld: frozenset[str] = frozenset(),
) -> ReviewState:
    """The review's pieces, destinations, checks and preview from its tables and the record.
    A default the press posted, and its answers kept, still counts as the default it was. A
    piece a change of screenshots marked, or whose answer depended on a correction that wasn't
    kept, is given no default: it waits for an answer. A joined note with no answer kept that
    the record shows saved where its piece lands (``ReviewState.proven``) starts ticked, as
    selecting it adds nothing; where ticking it would move its piece elsewhere, it starts
    unticked. For a page that stores nothing, a destination its post sent as the page's default
    (``defaults_shown``, by piece) where the corrections withdraw that default is worked out as
    sent, and still a default: every question it raises is asked there, and it never becomes a
    family answer. A piece in ``withheld``, whose page asked with nothing chosen, never starts on
    a new slot; a title typed to name a saved assignment keeps that assignment's exact match."""
    first = _review_state(
        record,
        tables,
        now=now,
        corrections=corrections,
        defaults_posted=defaults_posted,
        defaults_shown=defaults_shown,
        withheld=withheld,
    )
    unanswered = frozenset(
        found for found in first.proven if ("joined", joined_subject(*found)) not in first.values
    )
    if not unanswered:
        return first
    again = _review_state(
        record,
        tables,
        now=now,
        corrections=corrections,
        defaults_posted=defaults_posted,
        defaults_shown=defaults_shown,
        ticked=unanswered,
        withheld=withheld,
    )
    return again if unanswered <= again.proven else first


def _answers_for_pieces(
    values: Mapping[tuple[str, str], str],
) -> tuple[dict[str, Any], dict[str, str], set[tuple[str, str]]]:
    """The answers a review's pieces are worked out from: each split, each due date read and each
    joined note ticked."""
    split = {
        subject: json.loads(value) for (kind, subject), value in values.items() if kind == "split"
    }
    due_read = {subject: value for (kind, subject), value in values.items() if kind == "due_read"}
    joined = {
        found
        for (kind, subject), value in values.items()
        if kind == "joined" and value == JOINED and (found := joined_of(subject)) is not None
    }
    return split, due_read, joined


def checked_beside(
    unit: Sequence[str],
    pieces: Sequence[Piece],
    checked: Validation,
    mapping: Mapping[str, Destination],
    rows: Mapping[str, SavedRow],
    saved: Mapping[str, str],
) -> tuple[Piece, ...]:
    """The pieces a group's check and preview read, among ``pieces`` as ``checked`` groups them:
    the group's own, and those of each other group its checks against other cards compare it
    with, each group whole, so each destination keeps every card going there. A title typed to
    rename a saved assignment is compared with every other title typed to rename one, and with
    every new assignment, under the same class and title (``titles_given_twice``,
    ``renames_beside_new``); a card bringing words its saved assignment lacks is compared with the
    words of the cards saved or going to every other saved assignment of its name (``holders``).
    No other card changes what the group's check or preview says."""
    by_name = {p.name: p for p in pieces}
    own = set(unit)
    group_of = {name: found.unit for found in checked.units for name in found.unit}
    renamed: set[tuple[str, str]] = set()
    named: set[tuple[str, str]] = set()
    for dest, names in checked.destinations.items():
        if names[0] not in own or dest[0] == "new" or (row := rows.get(dest[1])) is None:
            continue
        members = [by_name[n] for n in names]
        typed = typed_rename(members, row)
        if typed is not None:
            renamed.add(title_key(row.course, typed))
        for member in members:
            if not holds_words(member.words, row.words):
                named.add(member.pair)
    wanted = set(own)
    for dest, names in checked.destinations.items():
        members = [by_name[n] for n in names]
        row = rows.get(dest[1]) if dest[0] != "new" else None
        if renamed and (
            (row is None and any(title_key(m.course, m.title) in renamed for m in members))
            or (
                row is not None
                and (typed := typed_rename(members, row)) is not None
                and title_key(row.course, typed) in renamed
            )
        ):
            wanted.update(n for name in names for n in group_of[name])
    for piece in pieces:
        target = (
            saved.get(piece.name)
            if piece.name in saved
            else assignment_of(mapping[piece.name])
            if piece.name in mapping
            else None
        )
        row = rows.get(target or "")
        if row is not None and row.pair in named:
            wanted.update(group_of.get(piece.name, (piece.name,)))
    return tuple(p for p in pieces if p.name in wanted)


def _review_state(
    record: ProjectStateStore,
    tables: DraftForSave,
    *,
    now: datetime,
    corrections: Corrections,
    defaults_posted: Mapping[str, str] | None = None,
    defaults_shown: Mapping[str, str] | None = None,
    ticked: frozenset[tuple[str, str]] = frozenset(),
    withheld: frozenset[str] = frozenset(),
) -> ReviewState:
    """``review_state`` with each joined note in ``ticked``, by piece name and note tag, ticked
    where no answer is kept for it."""
    values = answer_values(tables.answers)
    for name, tag in ticked:
        values.setdefault(("joined", joined_subject(name, tag)), JOINED)
    split, due_read, joined = _answers_for_pieces(values)
    pieces, asking, every_row = pieces_from(
        tables.readings, split, tables.discards, now, corrections, due_read, joined
    )
    by_name = {p.name: p for p in pieces}
    saved = {name: target for name, target in tables.saved.items() if name in by_name}
    rows, due_origins = rows_and_due_origins(
        record,
        claims=True,
        strict=any(p.reading is not None and p.reading.joined_notes for p in pieces),
    )
    picks = earlier_picks(record, pieces)
    stored: dict[str, Destination] = {}
    lost: set[str] = set()
    for (kind, subject), (value, digest) in tables.answers.items():
        if kind != "destination" or subject in saved or subject not in by_name:
            continue
        if digest != piece_digest(by_name[subject], corrections):
            lost.add(subject)
            continue
        stored[subject] = value_of(value)
    open_pieces = [p for p in pieces if p.name not in saved]
    groups: dict[tuple[str, str], list[Piece]] = {}
    for piece in open_pieces:
        groups.setdefault(piece.pair, []).append(piece)
    by_row = {s: v for (k, s), v in values.items() if k == "kind" and v in KINDS}
    kinds = {p.name: by_row[p.key] for p in pieces if p.key in by_row}
    check = writes_nothing_test(record, kinds)
    asks = tables.marks | lost
    chosen = {
        name: value
        for name, value in defaults(open_pieces, groups, rows, picks, stored, check).items()
        if name not in asks and not (name in withheld and "new" in value)
    }
    for name, value in (defaults_shown or {}).items():
        if (
            name in by_name
            and name not in saved
            and name not in asks
            and name not in stored
            and name not in withheld
        ):
            with contextlib.suppress(ValueError):
                chosen.setdefault(name, value_of(value))
    mapping: dict[str, Destination] = {**chosen, **stored}
    defaulted = set(chosen)
    for name, value in (defaults_posted or {}).items():
        if name in stored and value_json(stored[name]) == value:
            defaulted.add(name)
    # A due-date answer stands only for the answers it was chosen among: its stored digest is
    # compared with the answers its question offers as the cards and the record stand.
    # One stored under a new slot's class and title was kept with no such digest.
    asked_again: set[tuple[str, str]] = set()
    due_offered: dict[tuple[str, str], str] = {}
    for unit in validate(pieces, mapping, rows, picks, saved, {}).units:
        for question in unit.questions:
            if question.kind != "due":
                continue
            key = (question.kind, question.subject)
            due_offered[key] = set_offered(question, tables.cleared)
            held = tables.answers.get(key)
            if key in values and (
                held is None or not chosen_among(held[1], question, tables.cleared)
            ):
                values.pop(key)
                asked_again.add(key)
    dates = {
        key: value
        for key, value in values.items()
        if key[0] in ("due", "assigned") or (key[0] == "kind" and key[1].startswith("["))
    }
    listed = {p.name: entries(p, groups[p.pair], rows, picks, stored) for p in open_pieces}
    entry_ids = {
        name: [e.stands_for for e in found if e.kind in ("listed", "linked") and e.stands_for]
        for name, found in listed.items()
    }

    def work(
        chosen: Mapping[str, Destination],
        chosen_defaulted: Iterable[str],
        asked: dict[tuple[str, ...], Change | None],
        pieces: Sequence[Piece] = pieces,
        dated: Mapping[tuple[str, str], str] | None = None,
        instructed: bool = False,
    ) -> tuple[Validation, tuple[PreviewEntry, ...]]:
        """The checks and preview at these destinations and answers, with ``dated`` answering
        date and kind questions; with ``instructed``, each question about which instructions
        apply counts as answered and its preview holds no choice, whatever the answer."""
        these_dates = {**dates, **(dated or {})}

        def instruction_ready(dest: tuple[str, ...], members: Sequence[Piece]) -> bool:
            change = instruction_question(record, dest, members)
            asked[dest] = change
            if change is None or instructed:
                return True
            names = [m.name for m in members]
            return (
                "instructions",
                instruction_subject(dest, names, change.instructions_revision),
            ) in values

        def instructions(
            dest: tuple[str, ...], members: Sequence[Piece]
        ) -> tuple[int | None, tuple[str, ...] | None]:
            change = asked.get(dest)
            if change is None:
                return None, None
            if instructed:
                return change.instructions_revision, None
            names = [m.name for m in members]
            subject = instruction_subject(dest, names, change.instructions_revision)
            got = values.get(("instructions", subject))
            return change.instructions_revision, None if got is None else tuple(json.loads(got))

        found = validate(pieces, chosen, rows, picks, saved, these_dates, instruction_ready, kinds)
        return found, tuple(
            preview(
                found,
                pieces,
                chosen,
                rows,
                these_dates,
                chosen_defaulted,
                entry_ids,
                instructions,
                picks,
                kinds,
                check,
            )
        )

    asked: dict[tuple[str, ...], Change | None] = {}
    validation, shown = work(mapping, defaulted, asked)
    every_note = frozenset(
        (piece.name, note_tag(task))
        for piece in pieces
        if piece.reading is not None
        for task in piece.reading.joined_notes
    )

    def previewed(
        ticks: frozenset[tuple[str, str]],
    ) -> tuple[Sequence[Piece], Validation, tuple[PreviewEntry, ...]]:
        """The pieces, checks and preview at the same destinations and answers with exactly the
        joined notes in ``ticks`` ticked."""
        these, _, _ = pieces_from(
            tables.readings, split, tables.discards, now, corrections, due_read, ticks
        )
        return (these, *work(mapping, defaulted, {}, these))

    # A joined note's tick changed and pressed with Save keeps the check the page signed when
    # saving does what the page showed either way: the check covers each note selected alone
    # and unselected alone, as well as none and every one.
    tick_sets = {frozenset(), every_note} if every_note else set()
    for found in every_note:
        tick_sets |= {frozenset({found}), every_note - {found}}
    joined_worked = tuple(
        previewed(ticks) for ticks in sorted(tick_sets, key=lambda ticks: sorted(ticks))
    )
    joined_previews = tuple(shown_there for _, _, shown_there in joined_worked)

    def signed_values(question: DateQuestion) -> tuple[str | None, ...]:
        """The answers of a date question whose effects a page signs: each one it offers, so
        an answer and a tick save in one press. Two questions sign only the answer held, or, with
        none held, that the question is open (``None``), so a Save press carrying an answer its
        page didn't show is not what the page signed, and holds this group and no other: one
        that offers keeping no due date, whose answer decides whether saving writes anything, and
        the due date of a destination of two or more cards (``shared_due``). Such a question
        adds one preview to its group's check however many answers it offers; one card choosing
        between two dates, an assigned date and "Homework or task?" sign every answer."""
        key = (question.kind, question.subject)
        if question.no_date or shared_due(*key):
            held = dates.get(key)
            return (held if held in date_values(question) else None,)
        return date_values(question)

    waiting: dict[str, set[str]] = {}

    def ways(
        these: Sequence[Piece], checked: Validation, shown_there: tuple[PreviewEntry, ...]
    ) -> dict[str, tuple[list[tuple[PreviewEntry, ...]], bool, bool]]:
        """By unit name: the previews of these pieces with each combination of the answers its
        date and kind questions sign (``signed_values``) where it asks any of those or which
        instructions apply, that question counted as answered with no choice held
        (``instructed``), or as they stand where it asks none; whether it is ready under each;
        and whether it asks any. A due-date question that signs no answer while it is open is
        left open in every combination and marked in ``waiting``. Each combination's preview is
        worked out over the pieces the unit's check and preview read (``checked_beside``): its
        answers are the unit's own, so no other unit's entry is read from it."""
        out: dict[str, tuple[list[tuple[PreviewEntry, ...]], bool, bool]] = {}
        for unit in checked.units:
            name = unit_name(unit.unit)
            instructs = any(
                entry.instruction_revision is not None
                for entry in shown_there
                if unit_name(entry.unit) == name
            )
            if not unit.questions and not unit.kind_questions and not instructs:
                out[name] = ([shown_there], unit.ready, False)
                continue
            beside = checked_beside(unit.unit, these, checked, mapping, rows, saved)
            found: list[tuple[PreviewEntry, ...]] = []
            ready_each = True
            signed = [signed_values(q) for q in unit.questions]
            for q, values in zip(unit.questions, signed, strict=True):
                if values == (None,):
                    mark = json.dumps(["open", q.kind, q.subject, *date_values(q)])
                    waiting.setdefault(name, set()).add(mark)
            for days in itertools.product(*signed):
                for kinds_given in itertools.product(*(KINDS for _ in unit.kind_questions)):
                    dated = {
                        (q.kind, q.subject): day
                        for q, day in zip(unit.questions, days, strict=True)
                        if day is not None
                    } | {
                        ("kind", q.subject): kind
                        for q, kind in zip(unit.kind_questions, kinds_given, strict=True)
                    }
                    checked_way, shown_way = work(
                        mapping, defaulted, {}, beside, dated, instructed=True
                    )
                    found.append(shown_way)
                    ready_each = ready_each and checked_way.of(unit.unit[0]).ready
            out[name] = (found, ready_each, True)
        return out

    # A group whose destinations ask which due or assigned date applies, whether it is homework
    # or a task, or which instructions apply, is checked by the preview with each answer its date
    # and kind questions sign (``signed_values``), the instruction question counted as answered
    # with no choice held (its answer writes exactly the instructions ticked among those it
    # shows), at each joined note's ticks the check covers too. For a question a Save answers and
    # writes in one press, the page that asks and the Save that answers sign and compare the same
    # digests. A due-date question that signs the held answer alone is signed as open while none
    # is held (``waiting``), so a Save that answers it first matches nothing its page signed and
    # its group waits for Review changes. A date or words typed for the group are in each
    # preview, so a Save carrying a value no review showed never matches what its page signed.
    # Previews per group: the product of the option counts of its date questions that sign every
    # answer (one for each that signs the held answer alone or that it is open), times two per
    # kind question, times the joined notes' tick sets; signed: one SHA-256 per group.
    every_way = [ways(pieces, validation, shown), *(ways(*each) for each in joined_worked)]
    asking_units = {name for each in every_way for name, (_, _, asks) in each.items() if asks}
    answered_ways = {
        name: tuple(way for each in every_way if name in each for way in each[name][0])
        for name in sorted(asking_units)
    }
    ready_answered = frozenset(
        name for name in asking_units if name in every_way[0] and every_way[0][name][1]
    )

    def rework(other: Mapping[str, Destination]) -> tuple[Validation, tuple[PreviewEntry, ...]]:
        kept = {n for n in defaulted if n in other and other[n] == mapping.get(n)}
        return work(other, kept, {})

    proven = frozenset(
        (piece.name, tag)
        for piece in pieces
        if piece.reading is not None
        and piece.reading.joined_notes
        and piece.name in mapping
        and (row := rows.get(assignment_of(mapping[piece.name]) or "")) is not None
        for tag in saved_notes(piece.reading.joined_notes, row, piece.pair[0])
    )
    return ReviewState(
        tuple(pieces),
        tuple(asking),
        saved,
        rows,
        tuple(picks),
        stored,
        frozenset(lost),
        chosen,
        frozenset(defaulted),
        mapping,
        kinds,
        values,
        validation,
        listed,
        shown,
        asked,
        {key: value for key, (value, _) in tables.answers.items()},
        rework,
        tuple(every_row),
        proven,
        joined_previews,
        due_origins,
        answered_ways,
        {name: tuple(sorted(marks)) for name, marks in waiting.items()},
        ready_answered,
        lambda typed: tuple(
            pieces_from(tables.readings, split, tables.discards, now, typed, due_read, joined)[0]
        ),
        frozenset(asked_again),
        due_offered,
        {key: digest for key, (_, digest) in tables.answers.items() if key[0] == "due"},
        tables.cleared,
    )


def unit_digests(state: ReviewState) -> dict[str, tuple[str, ...]]:
    """Each unit's preview digests, as a page signs them and a save compares them. Where a
    piece has a joined note, a unit's digests also hold those of its ``joined_previews``, each
    once, so a joined note's tick changed, alone or beside another, leaves them as they were
    while saving does what the page showed for each. Where a unit's destinations ask which due or
    assigned date applies, its digest is one SHA-256 of the digests of the preview with each
    answer signed, at those joined notes' ticks too (``answered_ways``), each once, so the page
    signs one value however many answers it offers. A due-date question signed as open adds its
    mark after them (``ReviewState.waiting``): a unit with none open signs the digests alone,
    and a mark is no digest, so the value signed for an open question is never the value signed
    for an answer to it."""
    out: dict[str, list[str]] = {}
    for entry in state.preview:
        out.setdefault(unit_name(entry.unit), []).append(entry.digest)
    for name, found_ways in state.answered_ways.items():
        if name in out:
            each = sorted(
                {
                    entry.digest
                    for way in found_ways
                    for entry in way
                    if unit_name(entry.unit) == name
                }
            )
            each += state.waiting.get(name, ())
            out[name] = [hashlib.sha256(json.dumps(each).encode()).hexdigest()]
    if not state.joined_previews and not state.answered_ways:
        return {name: tuple(sorted(found)) for name, found in out.items()}
    for entry in (each for other in state.joined_previews for each in other):
        if unit_name(entry.unit) in out and unit_name(entry.unit) not in state.answered_ways:
            out[unit_name(entry.unit)].append(entry.digest)
    return {name: tuple(sorted(set(found))) for name, found in out.items()}


# ------------------------------------------------------------------ the save


TRANSACTION_NOT_ITS_OWN: Final = "a transaction was already open on the record's connection"
TRANSACTION_ENDED: Final = "SQLite ended its transaction before its commit"
"""Why a save can't be called saved, for its log line. They name no homework."""


def save_homework(
    record: ProjectStateStore,
    drafts: ImportDraftsStore,
    press: SavePress,
    *,
    clock: Clock,
    household: Clock,
    hooks: SaveHooks = NO_HOOKS,
) -> SaveOutcome:
    """The homework transaction, then closing the review when the save finished it. The real
    clock is read once, after the store's lock and the file's writer are held, and that one
    instant, with the household's date at it, serves every check and write of the
    transaction: a save that waited past the review's expiry is refused, and one whose checks
    passed completes even if the review expires before it commits. A failure after the commit
    is reported in ``incomplete`` and never undoes or hides the save.

    This save begins and commits its own transaction, and nothing inside it commits early, so a
    transaction open at the start isn't its own, and none open before its commit can only mean
    SQLite has ended it. Either way nothing it wrote can be said to be saved, whatever the block
    returned: only leaving the block commits, and a commit with no transaction open says nothing."""
    try:
        with record.exclusively():
            if record.transaction_open():
                raise GradeTransactionLost(TRANSACTION_NOT_ITS_OWN)
            with record.comparing_and_writing():
                now = clock.now()
                outcome = _homework_transaction(record, press, now, day_at(household, now), hooks)
                if isinstance(outcome, Saved) and not record.transaction_open():
                    raise GradeTransactionLost(TRANSACTION_ENDED)
    except (_Changed, AnswerNotAsked):
        return NotSaved("changed")
    except NameFormNotSaved as error:
        # The grade store's refusal of her name's write, with nothing of that write left. The
        # SQLite error it was raised from tells busy from failed as one of the save's own does.
        # Raised from none, it says failed and logs nothing, as it did.
        cause = error.__cause__
        return _refused(cause) if isinstance(cause, sqlite3.Error) else NotSaved("failed")
    except GradeTransactionLost as error:
        # Lost is not a refusal, so never busy, whatever code the error behind it carries. A
        # SQLite error behind it is named by its kind. A transaction left open, which its store
        # has logged, and a loss with no SQLite error behind it keep the sentence they had.
        cause = error.__cause__
        if isinstance(cause, sqlite3.Error) and not isinstance(cause, TransactionLeftOpen):
            logger.warning(
                "A screenshot save couldn't finish: its transaction was lost: %s",
                failure_named(cause),
            )
        else:
            logger.warning("A screenshot save couldn't finish: %s", error)
        return NotSaved("failed")
    except sqlite3.Error as error:
        return _refused(error)
    if not isinstance(outcome, Saved):
        return outcome
    closed = False
    incomplete: list[str] = []
    try:
        hooks.after_commit()
        if drafts.snapshot(press.student_id, press.draft_id).finished:
            closed = drafts.clean_up(press.student_id, press.draft_id)
    except Exception:
        incomplete.append("close")
    return dataclasses.replace(outcome, closed=closed, incomplete=tuple(incomplete))


def _refused(error: sqlite3.Error) -> NotSaved:
    """What the save answers when SQLite refused inside its transaction. Busy is the file held
    by another program, told by the error's primary code, and is not logged. Any other failure
    goes on record once by its kind alone, except a transaction left open, which the store that
    raised it has logged."""
    if busy_file(error):
        return NotSaved("busy")
    if not isinstance(error, TransactionLeftOpen):
        logger.warning("A screenshot save's transaction failed: %s", failure_named(error))
    return NotSaved("failed")


def _homework_transaction(
    record: ProjectStateStore, press: SavePress, now: datetime, today: date, hooks: SaveHooks
) -> SaveOutcome:
    """Inside the writer's transaction: a recorded acceptance id first, the draft's checks, its
    revision and version against the page's, the comparison, then the homework, its decisions, the
    acceptance, one raise of the review's progress revision and the answer deletes."""
    recorded = record.homework_acceptance(press.student_id, press.draft_id, press.acceptance_id)
    if recorded is not None:
        return Replayed(press.acceptance_id, recorded)
    tables = record.draft_for_save(press.student_id, press.draft_id)
    if tables is None:
        return NotSaved("absent")
    if tables.closed_at is not None:
        return NotSaved("closed")
    if now >= tables.expires_at:
        return NotSaved("expired")
    if tables.progress_revision != press.progress_revision:
        return NotSaved("behind")
    if tables.version != press.version:
        return NotSaved("stale")
    if tables.unread:
        return NotSaved("gate")
    state = review_state(
        record,
        tables,
        now=now,
        corrections=press.corrections,
        defaults_posted=press.defaults_posted,
    )
    digests = unit_digests(state)
    ready: list[tuple[str, ...]] = []
    changed: list[str] = []
    already: list[str] = []
    still_open: list[str] = []
    for name in press.units:
        if all(n in state.saved for n in name.split("+")):
            already.append(name)
            continue
        unit = next((u for u in state.validation.units if unit_name(u.unit) == name), None)
        if (
            unit is None
            or unit.refusals
            or unit.stale
            or tuple(sorted(press.digests.get(name, ()))) != digests.get(name, ())
        ):
            changed.append(name)
            continue
        if not unit.ready or _unconfirmed(state, unit.unit, tables.answers, press.corrections):
            still_open.append(name)
            continue
        ready.append(unit.unit)
    if still_open:
        return NotSaved("open", tuple(still_open), tuple(already))
    identity = _identity(state, ready, press.names, _names_held(tables.answers, press))
    if isinstance(identity, NotSaved):
        return identity
    if not ready:
        if already and not changed:
            return AlreadySaved(tuple(already))
        return NotSaved("changed", tuple(changed), tuple(already))
    pairs: list[tuple[str, str]] = []
    by_entry = {entry.dest: entry for entry in state.preview}
    added = updated = unchanged = 0
    written: list[str] = []
    for chosen in ready:
        for dest, names in sorted(state.validation.destinations.items()):
            if not set(names) <= set(chosen):
                continue
            target = _write(record, state, dest, names, now, today, hooks)
            pairs += [(n, target) for n in sorted(names)]
            entry = by_entry[dest]
            if dest[0] == "new":
                added += 1
            elif entry.writes_nothing:
                unchanged += 1
            else:
                updated += 1
            if dest[0] == "new" or not entry.writes_nothing:
                written += names
    status, answer, form = identity
    if answer == "hers":
        line = next(
            (
                student_line(r.body)
                for r in tables.readings
                if press.names.get(r.sha256, ("", None)) == (status, form)
            ),
            None,
        )
        if line is None:
            raise _Changed
        if status == "confirm_again":
            record.confirm_name_again(press.name_key, line, _confirmed_by(press.role))
        else:
            record.add_name_form(press.name_key, line, _confirmed_by(press.role))
    hooks.before_acceptance()
    saved_now = {name for name, _ in pairs} | set(state.saved)
    whole_rows = {
        p.key
        for p in state.pieces
        if all(q.name in saved_now for q in state.pieces if q.key == p.key)
    }
    done = saved_now | whole_rows

    def saved_with(kind: str, subject: str) -> bool:
        """Whether an answer goes with this save: every answer about the saved pieces, their
        rows' confirmations among them; never the split, nor the name answer, which stays."""
        if kind in ("split", "name"):
            return False
        if kind == "confirm":
            return str(json.loads(subject)[0]) in done
        about = answer_names(kind, subject)
        return bool(about) and set(about) <= done

    consumed = [(kind, subject) for kind, subject in tables.answers if saved_with(kind, subject)]
    kept, withdrawn = _answers_kept(
        press, tables.answers, _names_read(state, ready, press.names), bool(added or updated)
    )
    left = _open_units(
        _with_splits_kept(state, tables, kept, now, press.corrections),
        saved_now,
        tables.readings,
        tables.discards,
    )
    corrected, confirmed = _correction_counts(
        state, written, tables.answers, press.corrections, tables.readings
    )
    record.add_homework_acceptance(
        HomeworkAcceptance(
            acceptance_id=press.acceptance_id,
            student_id=press.student_id,
            draft_id=press.draft_id,
            pairs=tuple(pairs),
            identity_status=status,
            identity_answer=answer,
            identity_form=form,
            added=added,
            updated=updated,
            already_saved=unchanged,
            left_to_check=left,
            shown=_open_units(state, state.saved, tables.readings, tables.discards),
            answers_kept=len(consumed),
            complete=left == 0,
            corrected=corrected,
            confirmed=confirmed,
            role=press.role,
        ),
        now,
    )
    # Before the last write, and only inside the transaction: a write with none open would begin
    # another, which would commit the raise alone.
    if not record.transaction_open():
        raise GradeTransactionLost(TRANSACTION_ENDED)
    record.raise_progress_revision(press.draft_id)
    record.keep_screenshot_answers(press.draft_id, kept, withdrawn)
    record.drop_saved_answers(press.draft_id, consumed)
    return Saved(
        press.acceptance_id,
        tuple(pairs),
        tuple(unit_name(u) for u in ready),
        progress_revision=tables.progress_revision + 1,
        changed_units=tuple(changed),
        already_units=tuple(already),
        counts=(added, updated, unchanged, left),
        stored=stored_corrections(record, state, pairs, press.corrections, as_read=True),
        consumed=frozenset(consumed),
        screenshot_answers_kept=frozenset(kept),
        screenshot_answers_withdrawn=withdrawn,
    )


def _names_held(
    answers: Mapping[tuple[str, str], tuple[str, str]], press: SavePress
) -> dict[tuple[str, str], tuple[str, str]]:
    """The stored answers with the press's name answers held over them, in memory, for the check of
    whose screenshots these are. A posted split isn't held: the page signed its groups with no
    posted split applied."""
    posted = {key: got for key, got in press.screenshot_answers.items() if key[0] == "name"}
    left = {
        key: got
        for key, got in answers.items()
        if key not in press.screenshot_answers_withdrawn or key in posted
    }
    return {**left, **posted}


def _answers_kept(
    press: SavePress,
    answers: Mapping[tuple[str, str], tuple[str, str]],
    names_read: Collection[tuple[str, str]],
    homework_written: bool,
) -> tuple[dict[tuple[str, str], tuple[str, str]], frozenset[tuple[str, str]]]:
    """The name and split answers this transaction stores, each one that differs from the answer
    stored, and those it takes back. Where it adds or updates an assignment (``homework_written``),
    that is every one the press posted. Otherwise it is only the name answers the groups it accepts
    read (``names_read``), which are those groups' own."""
    kept = {
        key: got
        for key, got in press.screenshot_answers.items()
        if (homework_written or key in names_read) and answers.get(key) != got
    }
    withdrawn = frozenset(
        key
        for key in press.screenshot_answers_withdrawn
        if homework_written and key in answers and key not in press.screenshot_answers
    )
    return kept, withdrawn


def _with_splits_kept(
    state: ReviewState,
    tables: DraftForSave,
    kept: Mapping[tuple[str, str], tuple[str, str]],
    now: datetime,
    corrections: Corrections,
) -> ReviewState:
    """The review's pieces and rows waiting on a split, as they stand once these answers are
    stored: ``state`` itself where none of them is a split."""
    if not any(kind == "split" for kind, _ in kept):
        return state
    split, due_read, joined = _answers_for_pieces(answer_values({**tables.answers, **kept}))
    pieces, asking, _ = pieces_from(
        tables.readings, split, tables.discards, now, corrections, due_read, joined
    )
    return dataclasses.replace(state, pieces=tuple(pieces), asking=tuple(asking))


def values_on_record(
    record: ProjectStateStore, targets: Collection[str]
) -> dict[str, dict[str, set[str]]]:
    """What these assignments hold now, as a correction's text says it, by the field it corrects:
    class, title, due and assigned dates, and the school instructions that apply."""
    rows = [a for a in record.all_assignments() if a.assignment_id in targets]
    kept = record.school_instruction_readings(a.assignment_id for a in rows).readable
    return {
        a.assignment_id: {
            "course": {a.course},
            "title": {a.title},
            "due": {a.due_date.isoformat()} if a.due_date else set(),
            "assigned": {a.assigned_on.isoformat()} if a.assigned_on else set(),
            "instruction": (
                {seen.text for seen in kept[a.assignment_id].current}
                if a.assignment_id in kept
                else set()
            ),
        }
        for a in rows
    }


def stored_corrections(
    record: ProjectStateStore,
    state: ReviewState,
    pairs: Sequence[tuple[str, str]],
    corrections: Corrections,
    *,
    as_read: bool = False,
) -> tuple[tuple[str, str, str], ...]:
    """The corrections this save can show it stored, read back from the record inside its
    transaction: those whose text an assignment it wrote now holds in that field. A date
    correction speaks for its own piece, as does, with ``as_read``, a date left as read on a piece
    it wrote (``dates_left_as_read``). Any other speaks for its row, so every piece of the row must
    have been written and hold it, as must, with ``as_read``, a class, title or instructions box
    left as read (``texts_left_as_read``). An instruction correction speaks for the row's pieces
    it can change, which one read from a teacher's note never is (``words_kept_as_read``). Nothing
    else is claimed, so what a choice left off, what an earlier press wrote and a field with no
    match aren't here. A failure of the file is raised, as any in this transaction is, since SQLite
    may have ended it: the save fails and rolls back. Any other error here costs only the evidence,
    on record by its type and place."""
    targets = dict(pairs)
    try:
        held = values_on_record(record, set(targets.values()))
    except sqlite3.Error:
        raise
    except Exception as error:
        logger.error(
            "What a save stored couldn't be read back: %s%s",
            type(error).__name__,
            where_it_failed(error),
        )
        return ()
    row_pieces: dict[str, list[Piece]] = {}
    for piece in state.pieces:
        row_pieces.setdefault(piece.key, []).append(piece)
    found = []
    for key, fields in corrections.items():
        for field, text in fields.items():
            kind = field.partition(":")[0]
            names = [
                piece.name
                for piece in row_pieces.get(key, [])
                if kind != "instruction" or not words_kept_as_read(piece)
            ]
            if key.startswith("date:"):
                names = [key.removeprefix("date:")]
            if not names or any(name not in targets for name in names):
                continue
            if text is not None and all(
                text in held.get(targets[name], {}).get(kind, ()) for name in names
            ):
                found.append((key, field, text))
    if as_read:
        found += dates_left_as_read(state, targets, corrections, held)
        found += texts_left_as_read(state, targets, corrections, held)
    return tuple(found)


def dates_left_as_read(
    state: ReviewState,
    targets: Mapping[str, str],
    corrections: Corrections,
    held: Mapping[str, Mapping[str, Collection[str]]],
) -> list[tuple[str, str, str]]:
    """Each date a piece this save wrote kept as read, with no correction posted for it, where the
    assignment it wrote (``targets``) holds it (``held``): by its dates key, field and the text a
    date box posts."""
    found = []
    for piece in state.pieces:
        key = dates_key(piece.name)
        if piece.name not in targets or piece.as_read is None:
            continue
        for field, day in (("due", piece.as_read.due), ("assigned", piece.as_read.assigned)):
            if day is None or field in corrections.get(key, {}):
                continue
            if day.isoformat() in held.get(targets[piece.name], {}).get(field, ()):
                found.append((key, field, day.isoformat()))
    return found


def texts_left_as_read(
    state: ReviewState,
    targets: Mapping[str, str],
    corrections: Corrections,
    held: Mapping[str, Mapping[str, Collection[str]]],
) -> list[tuple[str, str, str]]:
    """Each class, title and instruction text a row kept as read, with no correction posted for
    its box, where this save has a destination for every piece of the row (``targets``), every
    piece the box is for has that reading (``box_texts``), the text isn't empty and every one of
    those assignments holds exactly that text in that field (``held``): by its row key, field and
    the text as read. Being left as read claims nothing by itself, and a row with a piece that has
    no destination in this save claims nothing."""
    rows: dict[str, list[Piece]] = {}
    for piece in state.pieces:
        rows.setdefault(piece.key, []).append(piece)
    found = []
    for key, pieces in rows.items():
        boxes = [
            {
                "course": read.course,
                "title": read.title,
                **{f"instruction:{index}": text for index, text in enumerate(box_texts(piece))},
            }
            for piece in pieces
            if (read := piece.as_read) is not None
        ]
        if len(boxes) != len(pieces) or any(piece.name not in targets for piece in pieces):
            continue
        for field, text in boxes[0].items():
            if not text or field in corrections.get(key, {}):
                continue
            kind = field.partition(":")[0]
            if all(
                read.get(field) == text and text in held.get(targets[piece.name], {}).get(kind, ())
                for piece, read in zip(pieces, boxes, strict=True)
                if kind != "instruction" or not words_kept_as_read(piece)
            ):
                found.append((key, field, text))
    return found


def _open_units(
    state: ReviewState,
    saved: Collection[str],
    readings: Sequence[StoredReading],
    discards: Collection[str],
) -> int:
    """What still needs checking with the pieces named saved: each other piece, each row
    waiting on its split question, and each "couldn't read" item not set aside. It is 0
    exactly when the review has no open row."""
    pieces = sum(1 for piece in state.pieces if piece.name not in saved)
    items = sum(
        1 for row in homework_rows(readings) if not row.readable and row.key not in discards
    )
    return pieces + len(state.asking) + items


def _correction_counts(
    state: ReviewState,
    written: Collection[str],
    answers: Mapping[tuple[str, str], tuple[str, str]],
    corrections: Corrections,
    readings: Sequence[StoredReading],
) -> tuple[int, int]:
    """The two counts of the rows whose destination this save wrote, leaving out rows another
    save accepted: the boxes corrected, and the uncertain fields confirmed as read and not
    corrected. A box counts once, when Blossom can use its correction and it differs from
    every value the screenshot gave for its field, so a date chosen among the dates read is
    none; a removed instruction text or assigned date always counts."""
    taken = {state.by_name[name].key for name in state.saved if name in state.by_name}
    placed = cards_placed(readings)
    rows: dict[str, Piece] = {}
    pieces: list[Piece] = []
    unsure: dict[tuple[str, str], set[str]] = {}
    for name in sorted(written):
        piece = state.by_name[name]
        if piece.key in taken:
            continue
        rows.setdefault(piece.key, piece)
        pieces.append(piece)
        for field in sorted(confirm_fields(piece)):
            asked = unsure.setdefault((confirm_owner(piece, field), field), set())
            asked.add(confirm_of(piece, field))
    corrected = 0
    fixed: set[tuple[str, str]] = set()
    boxes = [
        (key, piece, field, value)
        for key, piece in rows.items()
        for field, value in sorted(corrections.get(key, {}).items())
    ]
    boxes += [
        (piece.name, piece, field, value)
        for piece in pieces
        for field, value in sorted(corrections.get(dates_key(piece.name), {}).items())
    ]
    for key, piece, field, value in boxes:
        if _corrects(piece, field, value, placed):
            corrected += 1
            fixed.add((key, CONFIRMED_BY.get(field, field.partition(":")[0])))
    confirmed = sum(
        1
        for (key, field), asked in unsure.items()
        if (key, field) not in fixed and any(("confirm", subject) in answers for subject in asked)
    )
    return corrected, confirmed


CONFIRMED_BY: Final = {"due": "footer", "assigned": "heading"}
"""The unsure field a piece's own date correction answers."""


def _corrects(
    piece: Piece, field: str, value: str | None, placed: Mapping[CardPlace, PlacedCard]
) -> bool:
    """Whether one box's correction counts as corrected: a removal always; else one Blossom
    can use whose value the screenshot gave nowhere for the field."""
    if value is None:
        return True
    if not usable_correction(field, value):
        return False
    got: object = typed_day(value) if field in DATE_FIELDS else value.strip()
    return got not in _values_read(piece, field, placed)


def _values_read(
    piece: Piece, field: str, placed: Mapping[CardPlace, PlacedCard]
) -> frozenset[object]:
    """Every value the screenshot gave for the date or words a piece's field sets: for the due
    date, every due line and each due card's day heading, since both name its due date; for
    the assigned date, each assigned card's day heading; for text, the card's own words."""
    target = date_target(piece.reading, field)
    if target == "due":
        days = {one.line_day for one in piece.seen}
        days |= {one.heading_day for one in piece.seen if one.card == "due"}
        return frozenset(days - {None})
    if target == "assigned":
        return frozenset({one.heading_day for one in piece.seen if one.card == "assigned"} - {None})
    attribute = "instruction" if instruction_field(field) else field
    cards = [placed[c].card for c in piece.cards if c in placed]
    return frozenset(getattr(card, attribute) for card in cards if card is not None)


def _unconfirmed(
    state: ReviewState,
    unit: Sequence[str],
    answers: Mapping[tuple[str, str], tuple[str, str]],
    corrections: Corrections,
) -> bool:
    """Whether a field the reader wasn't sure of, on a row of the unit, is neither confirmed as
    read nor answered by a correction Blossom can use in the fold's box, a piece's due date
    waits for which due date Blossom uses, or a piece's date was typed as text Blossom can't
    read."""
    pieces = [state.by_name[name] for name in unit]
    return (
        any(
            ("confirm", confirm_of(piece, field)) not in answers
            and not fold_answers(piece, field, corrections)
            for piece in pieces
            for field in confirm_fields(piece)
        )
        or any(not piece.due_resolved for piece in pieces)
        or any(unreadable_dates(piece, corrections) for piece in pieces)
    )


def name_scope(state: ReviewState) -> frozenset[str]:
    """The screenshots, by SHA-256, that the question for screenshots showing no name covers
    when they show none: each one a row the review offers (every row but those set aside) draws
    a card or a joined note from, whether or not the note is ticked or the row's split answered.
    Ticks and split answers never change it, and the units of a save draw on no other screenshot
    (``_screenshots_of``)."""
    offered = {p.key for p in state.pieces} | {r.key for r in state.asking}
    return drawn_from(r for r in state.every_row if r.key in offered)


def _screenshots_of(state: ReviewState, ready: Sequence[tuple[str, ...]]) -> dict[str, set[str]]:
    """Each screenshot the units came from, by its SHA-256, with the units that drew on it: each
    one is within ``name_scope``."""
    images: dict[str, set[str]] = {}
    for unit in ready:
        for name in unit:
            piece = state.by_name[name]
            for card in (*piece.cards, *piece.noted_cards):
                images.setdefault(card.sha256, set()).add(unit_name(unit))
    return images


def _names_read(
    state: ReviewState,
    ready: Sequence[tuple[str, ...]],
    names: Mapping[str, tuple[str, str | None]],
) -> frozenset[tuple[str, str]]:
    """The name answers, by kind and subject, ``_identity`` reads for these units: the one for each
    unconfirmed name on their screenshots, and the one for a screenshot showing no name."""
    seen = [names.get(sha, ("unknown", None)) for sha in _screenshots_of(state, ready)]
    forms = {("name", str(form)) for status, form in seen if status in UNCONFIRMED}
    missing = {("name", "missing")} if any(status == "missing" for status, _ in seen) else set()
    return frozenset(forms | missing)


def _identity(
    state: ReviewState,
    ready: Sequence[tuple[str, ...]],
    names: Mapping[str, tuple[str, str | None]],
    answers: Mapping[tuple[str, str], tuple[str, str]],
) -> tuple[str, str, str | None] | NotSaved:
    """The status, answer and keyed form the save carries for the screenshots its units came
    from, the answer read from the review's stored name answers: one unconfirmed name,
    answered, with its form; else screenshots with no name, confirmed, with none; else every
    name matching, with their form when they show one. A unit whose screenshot has no answer
    yet is open, and units needing two different answers are refused. A unit drawing on both
    one unconfirmed name and screenshots with no name needs both answers, and carries the
    name's status, answer and form; a unit of unnamed screenshots alone, pressed beside it,
    is still refused. Each screenshot with no name its units draw on is within ``name_scope``,
    which the question names and which no tick or split answer changes, and a change of
    screenshots that adds one to it clears the confirmation, so the confirmation read here was
    given for a question naming it."""
    images = _screenshots_of(state, ready)
    seen = {sha: names.get(sha, ("unknown", None)) for sha in images}

    def units_where(test: Callable[[tuple[str, str | None]], bool]) -> set[str]:
        return {u for sha, units in images.items() if test(seen[sha]) for u in units}

    waiting = units_where(lambda line: line[0] == "unknown")
    forms = {form for status, form in seen.values() if status in UNCONFIRMED}
    missing = any(status == "missing" for status, _ in seen.values())
    merged = units_where(lambda line: line[0] == "missing") <= units_where(
        lambda line: line[0] in UNCONFIRMED
    )
    if forms and (len(forms) > 1 or (missing and not merged)):
        return NotSaved("names", tuple(sorted(units_where(lambda _: True))))
    if forms:
        [form] = forms
        status = next(s for s, f in seen.values() if f == form and s in UNCONFIRMED)
        got = answers.get(("name", str(form)), ("", ""))[0]
        if got not in ("hers", "misread"):
            waiting |= units_where(lambda line: line[1] == form)
        if missing and answers.get(("name", "missing"), ("", ""))[0] != "confirmed":
            waiting |= units_where(lambda line: line[0] == "missing")
        if waiting:
            return NotSaved("open", tuple(sorted(waiting)))
        return status, got, str(form)
    if missing and answers.get(("name", "missing"), ("", ""))[0] != "confirmed":
        waiting |= units_where(lambda line: line[0] == "missing")
    if waiting:
        return NotSaved("open", tuple(sorted(waiting)))
    if missing:
        return "missing", "confirmed", None
    matched = {form for status, form in seen.values() if status == "matches" and form}
    return "matches", "shown", next(iter(matched)) if len(matched) == 1 else None


def _landed(
    record: ProjectStateStore,
    members: Sequence[Piece],
    target: str,
    course: str,
    hooks: SaveHooks,
) -> None:
    """The one tail of a destination's write, for a new row and a saved one: every teacher's
    note the cards land with (``notes_landing``), a joined one the family selected among them,
    has its school day remembered on the row it landed on for each of its classes, the row's own
    (``course``) as empty, then the after-keep step runs. The store writes nothing for a day it
    holds already for that class (``remember_instruction_day``), and joins the save's
    transaction."""
    for piece in members:
        for words, day, noted in notes_landing(piece):
            record.remember_instruction_day(target, words, day, "" if noted == course else noted)
    hooks.after_keep(target)


def _write(
    record: ProjectStateStore,
    state: ReviewState,
    dest: tuple[str, ...],
    names: Sequence[str],
    now: datetime,
    today: date,
    hooks: SaveHooks,
) -> str:
    """One destination's homework, through ``keep``: a new slot's row made under its id, or the
    existing row updated, with the chosen dates, kind and instructions, and the title the family
    typed for it (``proposed_title``); then, for each class and title of its cards that isn't the
    row's, the earlier-pick decision, unless one for that name already lands there, the row keeps
    the words of the teacher's note it was read from (``keeps_note_words``), the row is one saved
    under another title that the review asked about (``saved_under_another_title``), or the card's
    title is the one this save gave the row. Where the family keeps no due date for a teacher's
    note (``keeps_no_due``), the note lands without the deadline it settles. The due date is left
    with the source the cards and the row give it (``_due_source``). Every teacher's note the
    cards land with then has its school day remembered for each of its classes on the row it
    landed on, a new row or a saved one, in the save's transaction (``_landed``)."""
    by_name = state.by_name
    members = sorted((by_name[n] for n in names), key=lambda p: p.name)
    row = state.rows.get(dest[1]) if dest[0] != "new" else None
    unit = state.validation.of(names[0])
    asked = [q for q in unit.questions if q.subject == subject_for(dest, names)]
    due, assigned, _ = written_dates(members, row, asked, state.values)
    written_kind, _ = destination_kind(dest, members, row, state.kinds, state.values)

    def kinds(count: int) -> dict[int, AssignmentKind]:
        if written_kind is None:
            return {}
        return dict.fromkeys(range(count), AssignmentKind(written_kind))

    if dest[0] == "new":
        lead, rest = members[0], members[1:]
        on_record = {a.assignment_id for a in record.all_assignments()}
        target = slot_id(lead.course, lead.title, names, on_record)
        tag = slot_occurrence(lead.course, lead.title, names, on_record)
        if lead.reading is None:
            raise _Changed
        first = dataclasses.replace(lead.reading, occurrence=tag)
        _keep(record, None, (first,), None, {0: (due, assigned)}, kinds(1), now, today)
        if rest:
            readings = tuple(landing(record, p.reading, target) for p in rest if p.reading)
            dates = dict.fromkeys(range(len(readings)), (due, assigned))
            _keep(record, target, readings, None, dates, kinds(len(readings)), now, today)
        _due_source(record, target, members, due, None, None)
        _landed(record, members, target, lead.pair[0], hooks)
        return target
    target = dest[1]
    choice = None
    change = state.asked.get(dest)
    if change is not None:
        subject = instruction_subject(dest, names, change.instructions_revision)
        got = state.values.get(("instructions", subject))
        shown = tuple(s.text for s in change.instructions_shown)
        applies = frozenset(json.loads(got)) if got is not None else frozenset()
        choice = InstructionChoice(
            change.instructions_revision, shown, applies, none_applies=not applies
        )
    landed = [undated_landing(p) for p in members] if keeps_no_due(asked, state.values) else members
    readings = tuple(landing(record, p.reading, target) for p in landed if p.reading)
    dates = dict.fromkeys(range(len(readings)), (due, assigned))
    _keep(record, target, readings, choice, dates, kinds(len(readings)), now, today)
    if due is None and row is not None and row.due is not None:
        _cleared_due(record, target)
    _due_source(record, target, members, due, row, state.due_origins.get(target))
    new_title = proposed_title(members, row, state.rows)
    if new_title is not None:
        _titled(record, target, new_title)
    _landed(record, members, target, members[0].pair[0] if row is None else row.pair[0], hooks)
    named = {
        p.pair: p
        for p in members
        if p.reading is not None and (row is None or not keeps_note_words(p, row))
    }
    for pair, piece in sorted(named.items()):
        if (
            row is None
            or pair == row.pair
            or piece.title == new_title
            or saved_under_another_title(piece, row)
        ):
            continue
        if any(
            p.pair == pair and p.assignment_id == target for p in earlier_picks(record, [piece])
        ):
            continue
        current = next(a for a in record.all_assignments() if a.assignment_id == target)
        record.record_intake_decision(
            DecisionToKeep(
                kind="renamed",
                course=pair[0],
                title=pair[1],
                due_date=due,
                lands_on=target,
                shown=(target,),
                basis=candidate_basis(readings_for(record, [current])),
            ),
            authored_by="parent",
            channel=SourceChannel.PARENT_ENTRY,
            now=now,
            today=today,
        )
        hooks.after_renamed(target)
    return target


def _titled(record: ProjectStateStore, target: str, title: str) -> None:
    """The row ``target`` under the title the family typed for it, in the save's transaction."""
    current = next(a for a in record.all_assignments() if a.assignment_id == target)
    record.put_on_record([current.model_copy(update={"title": title})], {})


def _due_source(
    record: ProjectStateStore,
    target: str,
    members: Sequence[Piece],
    due: date | None,
    row: SavedRow | None,
    recorded: SourceChannel | None,
) -> None:
    """The row ``target`` with the source its due date has, in the save's transaction and
    whatever the order of its cards: where the save leaves the saved date, the channel the
    record kept for it (``recorded``), or none; where it writes one, the family's where any
    card giving that date has it as their entry, else the channel of a card that gives it. The
    claims kept under it stay as they are. Where every card has that one source the row has it
    already, and nothing is read or written."""
    if due is None:
        return
    given = [(p.due, p.reading.origin_of("due_date")) for p in members if p.reading]
    family = SourceChannel.PARENT_ENTRY
    source = recorded
    if row is None or row.due != due:
        giving = [channel for day, channel in given if day == due]
        if not giving:
            return
        source = family if family in giving else min(giving)
    if all(channel == source for _, channel in given):
        return
    current = next(a for a in record.all_assignments() if a.assignment_id == target)
    if current.due_date != due or current.origins.get("due_date") == source:
        return
    record.set_due_source(target, source)


def _cleared_due(record: ProjectStateStore, target: str) -> None:
    """The row ``target`` with no due date and no origin for one, in the save's transaction:
    the due date the family cleared on a teacher's note the row holds (``written_dates``).
    The claims kept under it stay as they are."""
    current = next(a for a in record.all_assignments() if a.assignment_id == target)
    if current.due_date is None:
        return
    record.put_on_record([current.model_copy(update={"due_date": None})], {})
    record.set_due_source(target, None)


def _keep(
    record: ProjectStateStore,
    target: str | None,
    readings: tuple[Reading, ...],
    choice: InstructionChoice | None,
    dates: Mapping[int, tuple[date | None, date | None]],
    kinds: Mapping[int, AssignmentKind],
    now: datetime,
    today: date,
) -> None:
    """``keep`` on the record with only ``target`` shown (or nothing, for a new slot), joined to
    the save's transaction, with the parent's choice of ``target`` as the answer where the
    record asks which homework a card is about: as written, then with each card's occurrence
    answered ``update`` and the instruction choice when the record asks. ``target`` is named
    to the record as the family's choice, so a teacher's note lands on it whatever its due
    date and school day. Anything but a save is a changed effect, and so is a save that
    adds an assignment where ``target`` was to take the cards."""
    view = _view(record, target)
    answers = chosen_answers(readings, view, target, kinds or None) or None
    named = () if target is None else (target,)
    kept = keep(
        readings,
        view,
        kinds=kinds or None,
        identities=answers,
        chosen=named,
        dates=dates,
        imported_by="parent",
        now=now,
        today=today,
    )
    if not isinstance(kept, Kept):
        occurrences = dict.fromkeys(range(len(readings)), UPDATE)
        changes = changes_for(
            readings,
            view,
            occurrences=occurrences,
            kinds=kinds or None,
            identities=answers,
            chosen=named,
        )
        chosen: dict[int, InstructionChoice] = {}
        carrier = next((c for c in changes if c.instructions_asked), None)
        if carrier is not None:
            shown = tuple(s.text for s in carrier.instructions_shown)
            chosen = {
                carrier.key: choice
                or InstructionChoice(carrier.instructions_revision, shown, frozenset(shown))
            }
        kept = keep(
            readings,
            view,
            occurrences=occurrences,
            kinds=kinds or None,
            instruction_answers=chosen,
            identities=answers,
            chosen=named,
            dates=dates,
            imported_by="parent",
            now=now,
            today=today,
        )
    if not isinstance(kept, Kept) or (target is not None and kept.added):
        raise _Changed
