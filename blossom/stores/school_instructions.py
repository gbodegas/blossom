# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The part of the record's store that keeps the school's instructions.

Mixed into the store of the record, which supplies the connection, the lock,
the clock, and the transaction that reserves the writer before it reads. The
rule of ``blossom.school_instructions`` is enforced here, inside that
transaction, for every writer: the paste review, a family's correction, a seed,
and any caller that writes an assignment with a school note.

The table replaces the old note field for the school's words. Every school
note that field held is moved here once, at startup, in one transaction with
the table itself: the words and the school channel its mark named are kept, no
moment or person is made up for it, the move is checked, and only then is the
old field cleared. Her notes and a parent's stay where they are.
"""

import json
import logging
import sqlite3
import threading
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Final, NoReturn, cast

from blossom.captures import Author
from blossom.clock import Clock
from blossom.reconciliation import SourceChannel
from blossom.school_instructions import (
    CARDS,
    STATES,
    Card,
    InstructionChoice,
    InstructionSeen,
    InstructionsNeedAChoice,
    InstructionsOutcome,
    InstructionsSettled,
    InstructionsStanding,
    InstructionState,
    SchoolInstruction,
    carried_state,
    instruction_words,
    revision_of,
    settle,
    standing_of,
)

logger = logging.getLogger(__name__)

CREATE_SCHOOL_INSTRUCTIONS: Final = """
    CREATE TABLE IF NOT EXISTS school_instructions (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
        assignment_id TEXT NOT NULL,
        text TEXT NOT NULL,
        channel TEXT,
        card TEXT,
        card_day TEXT,
        first_seen_at_utc TEXT,
        first_seen_on TEXT,
        imported_by TEXT,
        state TEXT NOT NULL,
        settled_by TEXT,
        settled_at_utc TEXT,
        settled_on TEXT,
        revision INTEGER NOT NULL,
        UNIQUE (assignment_id, text)
    )
"""
INSTRUCTIONS_NAMED: Final = """
    SELECT sequence, assignment_id, text, channel, card, card_day, first_seen_at_utc,
        first_seen_on, imported_by, state, settled_by, settled_at_utc, settled_on, revision,
        (
            SELECT json_group_array(json_array(further.card_day, further.read_class))
            FROM school_instruction_days AS further
            WHERE further.instruction = school_instructions.sequence
        )
    FROM school_instructions
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY sequence
"""
INSTRUCTIONS_OF: Final = """
    SELECT sequence, assignment_id, text, channel, card, card_day, first_seen_at_utc,
        first_seen_on, imported_by, state, settled_by, settled_at_utc, settled_on, revision
    FROM school_instructions
    WHERE assignment_id = ? ORDER BY sequence
"""
CREATE_INSTRUCTION_DAYS: Final = """
    CREATE TABLE IF NOT EXISTS school_instruction_days (
        instruction INTEGER NOT NULL REFERENCES school_instructions (sequence),
        card_day TEXT NOT NULL,
        read_class TEXT NOT NULL,
        PRIMARY KEY (instruction, card_day, read_class)
    )
"""
"""The school days a kept instruction was listed under beside its own, each with the class of
the note that listed it, as it was read or as the family corrected it, and empty for the
assignment's own. A note with two classes has a row for each."""
INSERT_INSTRUCTION: Final = """
    INSERT INTO school_instructions (
        assignment_id, text, channel, card, card_day, first_seen_at_utc, first_seen_on,
        imported_by, state, settled_by, settled_at_utc, settled_on, revision
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
AUTHORED_MARKS: Final = frozenset(
    {SourceChannel.PARENT_ENTRY.value, SourceChannel.STUDENT_REPORT.value}
)
"""The marks that say a note is someone's own: a parent's entry, or her report. Any other
mark, and no mark at all, says the note is the school's, as the ``note_by`` rule reads it."""
SCHOOL_MARKS: Final = frozenset({SourceChannel.LMS.value, SourceChannel.EMAIL.value})
AUTHORS: Final = frozenset({"student", "parent", "household"})
COLUMNS: Final = (
    "sequence",
    "assignment_id",
    "text",
    "channel",
    "card",
    "card_day",
    "first_seen_at_utc",
    "first_seen_on",
    "imported_by",
    "state",
    "settled_by",
    "settled_at_utc",
    "settled_on",
    "revision",
)
"""The columns a row is read in, for saying which one cannot be read without saying what
it holds."""


class UnreadableInstruction(ValueError):
    """Raised for a kept instruction held as nothing this store writes. The assignment's
    instructions are then unavailable, which a page says; nothing is guessed in their
    place."""


class SchoolInstructionsNeedAChoice(ValueError):
    """Raised when a write of an assignment with a school note brings a new instruction that
    no rule may place. Nothing of that write is kept; the outcome says what needs a choice."""

    def __init__(self, assignment_id: str, outcome: InstructionsNeedAChoice) -> None:
        super().__init__(
            f"the school's instructions for {assignment_id!r} need a choice before a new one "
            "is kept"
        )
        self.assignment_id = assignment_id
        self.outcome = outcome


@dataclass(frozen=True)
class InstructionsForNoAssignment:
    """A write about an assignment that is not on record: nothing is kept for it."""

    assignment_id: str


@dataclass(frozen=True)
class InstructionReadings:
    """The kept instructions of the assignments asked about, from one statement: each one's
    standing, and the assignments with a row that cannot be read."""

    readable: dict[str, InstructionsStanding]
    unreadable: frozenset[str]
    further: dict[str, frozenset[tuple[str, date]]] = field(default_factory=dict)
    """By assignment, each kept text with a further school day it was listed under in the
    assignment's own class: a day remembered beside the one its row was first read under
    (``remember_instruction_day``)."""
    read_in: dict[str, frozenset[tuple[str, date, str]]] = field(default_factory=dict)
    """By assignment, each kept text with a school day it was listed under in another class,
    and that class."""


def written_moment(moment: datetime) -> str:
    """A moment as this store writes it: in UTC, with its offset."""
    return moment.astimezone(UTC).isoformat()


def _day(value: object) -> date | None:
    """A day this store wrote, as ``YYYY-MM-DD``, or ``None`` for anything else."""
    if type(value) is not str:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if day.isoformat() == value else None


def _moment(value: object) -> datetime | None:
    """A moment this store wrote, in UTC with its offset, or ``None`` for anything else."""
    if type(value) is not str:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.utcoffset() != timedelta(0) or moment.isoformat() != value:
        return None
    return moment


def instruction_from(row: Sequence[object]) -> SchoolInstruction:
    """One kept instruction from a row in the order the store reads it, or
    ``UnreadableInstruction`` for a row this store never writes.

    Every value is taken as the type the store wrote, and nothing is made to
    fit: a count that is not a whole number, a row id or revision below one, words that
    are blank or bytes, a source that is not the school's, a day or a moment
    in another spelling, each makes the row unreadable rather than a fact. What
    is said names the row and the column, never the words it holds.
    """
    if len(row) != len(COLUMNS):
        msg = "an instruction row has another shape than the store writes"
        raise UnreadableInstruction(msg)
    values = dict(zip(COLUMNS, row, strict=True))
    sequence = values["sequence"]
    where = f"instruction {sequence}" if type(sequence) is int else "an instruction"

    def refuse(column: str) -> NoReturn:
        msg = f"{where} holds a {column} this store never writes"
        raise UnreadableInstruction(msg)

    if type(sequence) is not int or sequence < 1:
        refuse("sequence")
    if type(values["assignment_id"]) is not str or not values["assignment_id"]:
        refuse("assignment_id")
    if not instruction_words(values["text"]):
        refuse("text")
    channel = values["channel"]
    if channel is not None and (type(channel) is not str or channel not in SCHOOL_MARKS):
        refuse("channel")
    card = values["card"]
    if card is not None and (type(card) is not str or card not in CARDS):
        refuse("card")
    state = values["state"]
    if type(state) is not str or state not in STATES:
        refuse("state")
    for column in ("imported_by", "settled_by"):
        who = values[column]
        if who is not None and (type(who) is not str or who not in AUTHORS):
            refuse(column)
    days: dict[str, date | None] = {}
    for column in ("card_day", "first_seen_on", "settled_on"):
        days[column] = None if values[column] is None else _day(values[column])
        if values[column] is not None and days[column] is None:
            refuse(column)
    moments: dict[str, datetime | None] = {}
    for column in ("first_seen_at_utc", "settled_at_utc"):
        moments[column] = None if values[column] is None else _moment(values[column])
        if values[column] is not None and moments[column] is None:
            refuse(column)
    revision = values["revision"]
    if type(revision) is not int or revision < 1:
        refuse("revision")
    return SchoolInstruction(
        sequence=sequence,
        assignment_id=values["assignment_id"],
        text=cast(str, values["text"]),
        channel=None if channel is None else SourceChannel(channel),
        card=cast(Card | None, card),
        card_day=days["card_day"],
        first_seen_at=moments["first_seen_at_utc"],
        first_seen_on=days["first_seen_on"],
        imported_by=cast(Author | None, values["imported_by"]),
        state=cast(InstructionState, state),
        settled_by=cast(Author | None, values["settled_by"]),
        settled_at=moments["settled_at_utc"],
        settled_on=days["settled_on"],
        revision=revision,
    )


def held_to_the_reader(values: Sequence[object]) -> None:
    """Refuse, before it is written, a row the reader would refuse: ``values`` are a row's
    columns after its sequence, as the store is about to write them."""
    try:
        instruction_from((1, *values))
    except UnreadableInstruction as refused:
        msg = f"a school instruction is not written as it could not be read back: {refused}"
        raise ValueError(msg) from refused


def check_moment(now: object, today: object) -> None:
    """Refuse a moment without its offset, or a day that is not a day, before anything is
    written with them."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        msg = "a school instruction is written with a moment that carries its offset"
        raise ValueError(msg)
    if not isinstance(today, date) or isinstance(today, datetime):
        msg = "a school instruction is written with a household day"
        raise ValueError(msg)


class SchoolInstructionRecords:
    """The part of the record's store that keeps the school's instructions."""

    _connection: sqlite3.Connection
    _lock: "threading.RLock"
    _clock: Clock

    def _writing(self) -> AbstractContextManager[None]:
        raise NotImplementedError

    # ------------------------------------------------------------------ the table and the move

    def _create_instruction_table(self) -> None:
        """The table, in the caller's transaction. One row per text for each assignment, so
        the same words read again are the same row. Beside it, the further school days a
        kept row was listed under: one row per kept instruction, day and class."""
        self._connection.execute(CREATE_SCHOOL_INSTRUCTIONS)
        self._connection.execute(CREATE_INSTRUCTION_DAYS)

    def _carry_school_notes(self) -> int:
        """Move every school note out of the old note field, in the caller's transaction, and
        say how many were moved.

        A note is the school's when its mark is not a parent's entry or her
        report, no mark included, as the ``note_by`` rule has always read it. A
        blank note is no instruction and stays where it is.
        Each is placed by the startup rule: nothing new when its text is kept,
        applying when nothing is kept, and awaiting a parent's review beside
        what is kept otherwise. Its words and the school channel its mark names
        are kept, with no moment or person made up. The move is checked, every
        note kept exactly once, before the old field and its mark are cleared;
        any failure undoes the whole of it with the caller's transaction. A row
        whose origins cannot be read, or whose note mark is not text, is left as
        it was, and so is a note beside a kept instruction that cannot be read,
        so a start is never refused over it.
        """
        rows = self._connection.execute(
            "SELECT assignment_id, note, origins FROM assignments WHERE note IS NOT NULL"
        ).fetchall()
        moving: list[tuple[str, str, dict[str, object]]] = []
        unmoved = 0
        for assignment_id, note, raw in rows:
            if type(note) is not str or not note.strip():
                # A blank note says nothing, so it is no instruction: it stays in the field as
                # it was, and nothing is made up from it.
                continue
            try:
                origins = {} if raw is None else json.loads(str(raw))
            except ValueError:
                continue
            if not isinstance(origins, dict):
                continue
            mark = origins.get("note")
            if mark is not None and type(mark) is not str:
                # A mark that is not text says nothing that can be read, so the note stays
                # where it is, as a row whose origins cannot be read does.
                continue
            if mark in AUTHORED_MARKS:
                continue
            if mark is not None and mark not in SCHOOL_MARKS:
                continue
            name, text = str(assignment_id), str(note)
            try:
                kept = self._kept_instructions_locked(name)
            except UnreadableInstruction:
                # Never a start refused over a row it cannot read: the note stays where it
                # is, shown as it always was, and moves at a start that can read the rows.
                unmoved += 1
                continue
            state = carried_state(kept, text)
            if state != "nothing":
                self._insert_instruction_locked(
                    name,
                    InstructionSeen(text, None if mark is None else SourceChannel(str(mark))),
                    state,
                    revision_of(kept) + 1,
                    imported_by=None,
                    settled_by=None,
                    now=None,
                    today=None,
                )
            moving.append(
                (name, text, {key: value for key, value in origins.items() if key != "note"})
            )
        self._verify_carried(moving)
        self._clear_moved_notes(moving)
        if moving:
            logger.info("moved %d school notes out of the old note field", len(moving))
        if unmoved:
            logger.warning(
                "left %d school notes in the old note field: a kept instruction beside each "
                "cannot be read",
                unmoved,
            )
        return len(moving)

    def _verify_carried(self, moving: Sequence[tuple[str, str, dict[str, object]]]) -> None:
        """Every note about to be cleared is kept exactly once for its assignment."""
        for assignment_id, text, _ in moving:
            found = self._connection.execute(
                "SELECT COUNT(*) FROM school_instructions WHERE assignment_id = ? AND text = ?",
                (assignment_id, text),
            ).fetchone()[0]
            if int(found) != 1:
                msg = f"a school note of {assignment_id!r} is not kept once, so none is cleared"
                raise RuntimeError(msg)

    def _clear_moved_notes(self, moving: Sequence[tuple[str, str, dict[str, object]]]) -> None:
        """Clear the old field and its mark for each moved note, and nothing else."""
        for assignment_id, text, rest in moving:
            self._connection.execute(
                "UPDATE assignments SET note = NULL, origins = ? "
                "WHERE assignment_id = ? AND note = ?",
                (json.dumps(rest) if rest else None, assignment_id, text),
            )

    # ------------------------------------------------------------------ reading

    def _kept_instructions_locked(self, assignment_id: str) -> list[SchoolInstruction]:
        rows = self._connection.execute(INSTRUCTIONS_OF, (assignment_id,)).fetchall()
        return [instruction_from(row) for row in rows]

    def school_instruction_readings(self, assignment_ids: Iterable[str]) -> InstructionReadings:
        """The kept instructions of these assignments, in one statement however many are asked
        about, and only theirs. An assignment with a row that cannot be read is named as
        unavailable, and one with nothing kept is not among the readable."""
        wanted = set(assignment_ids)
        if not wanted:
            return InstructionReadings({}, frozenset())
        with self._lock:
            rows = self._connection.execute(
                INSTRUCTIONS_NAMED, (json.dumps(sorted(wanted)),)
            ).fetchall()
        kept: dict[str, list[SchoolInstruction]] = {}
        unreadable: set[str] = set()
        further: dict[str, set[tuple[str, date]]] = {}
        read_in: dict[str, set[tuple[str, date, str]]] = {}
        for row in rows:
            # The statement names the assignments asked about, so every row is one of them.
            name = cast(str, row[1])
            try:
                kept.setdefault(name, []).append(instruction_from(row[:-1]))
            except UnreadableInstruction:
                unreadable.add(name)
                continue
            text = cast(str, row[2])
            for written, course in json.loads(row[-1]):
                day = _day(written)
                if day is None or type(course) is not str:
                    continue
                if course:
                    read_in.setdefault(name, set()).add((text, day, course))
                else:
                    further.setdefault(name, set()).add((text, day))
        return InstructionReadings(
            {name: standing_of(items) for name, items in kept.items() if name not in unreadable},
            frozenset(unreadable),
            {name: frozenset(found) for name, found in further.items() if name not in unreadable},
            {name: frozenset(found) for name, found in read_in.items() if name not in unreadable},
        )

    def assignments_read_in(self, courses: Iterable[str]) -> set[str]:
        """The assignments that remember a school day for a note of one of these classes, where
        that class is not their own."""
        wanted = sorted({course for course in courses if course})
        with self._lock:
            rows = self._connection.execute(
                "SELECT DISTINCT kept.assignment_id FROM school_instruction_days AS days"
                " JOIN school_instructions AS kept ON kept.sequence = days.instruction"
                " WHERE days.read_class IN (SELECT value FROM json_each(?))",
                (json.dumps(wanted),),
            ).fetchall()
        return {str(row[0]) for row in rows}

    def remember_instruction_day(
        self, assignment_id: str, words: str, day: date, read_class: str = ""
    ) -> bool:
        """Remember that the kept instruction of this assignment with these words, compared
        single-spaced, was listed under ``day`` as well, and say whether a day was written.
        ``read_class`` is the note's class, or one of its two where the family corrected it, if
        that is not the assignment's own, and empty if it is. Nothing is written where no kept
        instruction has the words, where the class is the assignment's own and one was first
        read under ``day``, where ``day`` is remembered for one with the same class already, or
        where a kept row of the assignment cannot be read. The write joins a transaction the
        store has open, so a Save's remembered day is kept or undone with the rest of that
        Save."""
        if not isinstance(day, date) or isinstance(day, datetime):
            msg = "a school instruction is remembered under a school day"
            raise ValueError(msg)
        sought = " ".join(words.split())
        with self._lock, self._writing():
            try:
                rows = self._kept_instructions_locked(assignment_id)
            except UnreadableInstruction:
                return False
            kept = [item for item in rows if " ".join(item.text.split()) == sought]
            if not kept or (not read_class and any(item.card_day == day for item in kept)):
                return False
            written = day.isoformat()
            held = self._connection.execute(
                "SELECT COUNT(*) FROM school_instruction_days WHERE card_day = ? AND read_class = ?"
                " AND instruction IN (SELECT value FROM json_each(?))",
                (written, read_class, json.dumps([item.sequence for item in kept])),
            ).fetchone()[0]
            if held:
                return False
            self._connection.execute(
                "INSERT INTO school_instruction_days (instruction, card_day, read_class)"
                " VALUES (?, ?, ?)",
                (kept[0].sequence, written, read_class),
            )
            return True

    # ------------------------------------------------------------------ writing

    def instruction_moment(self) -> tuple[datetime, date]:
        """The store's own moment and household day, for a caller that brings none."""
        return self._clock.now(), self._clock.today()

    def settle_school_instructions(
        self,
        assignment_id: str,
        seen: Sequence[InstructionSeen],
        choice: InstructionChoice | None,
        *,
        authored_by: Author | None,
        now: datetime,
        today: date,
    ) -> InstructionsOutcome | InstructionsForNoAssignment:
        """Keep these readings for one assignment, with this choice or none, in one
        transaction that reserves the writer before it reads. A moment without its offset,
        a day that is not a day, or someone the store does not know is refused before the
        transaction begins, and nothing is written."""
        check_moment(now, today)
        if authored_by is not None and authored_by not in AUTHORS:
            msg = "a school instruction is written by a parent, the household, or her"
            raise ValueError(msg)
        with self._lock, self._writing():
            return self._settle_instructions_locked(
                assignment_id, seen, choice, authored_by=authored_by, now=now, today=today
            )

    def _settle_instructions_locked(
        self,
        assignment_id: str,
        seen: Sequence[InstructionSeen],
        choice: InstructionChoice | None,
        *,
        authored_by: Author | None,
        now: datetime,
        today: date,
    ) -> InstructionsOutcome | InstructionsForNoAssignment:
        """The rule, applied and written inside the caller's transaction: what stands is read
        here, the outcome is decided against it, and only a settled outcome writes. A new
        row keeps who pasted it and when; a state chosen keeps who chose it and when."""
        on_record = self._connection.execute(
            "SELECT 1 FROM assignments WHERE assignment_id = ?", (assignment_id,)
        ).fetchone()
        if on_record is None:
            return InstructionsForNoAssignment(assignment_id)
        kept = self._kept_instructions_locked(assignment_id)
        outcome = settle(kept, seen, choice)
        if isinstance(outcome, InstructionsSettled):
            chooser = authored_by if choice is not None else None
            for item, state in outcome.inserted:
                self._insert_instruction_locked(
                    assignment_id,
                    item,
                    state,
                    outcome.revision,
                    imported_by=authored_by,
                    settled_by=chooser,
                    now=now,
                    today=today,
                )
            for row, state in outcome.changed:
                settled = (
                    state,
                    chooser,
                    written_moment(now),
                    today.isoformat(),
                    outcome.revision,
                )
                held_to_the_reader(
                    (
                        row.assignment_id,
                        row.text,
                        None if row.channel is None else row.channel.value,
                        row.card,
                        None if row.card_day is None else row.card_day.isoformat(),
                        None if row.first_seen_at is None else written_moment(row.first_seen_at),
                        None if row.first_seen_on is None else row.first_seen_on.isoformat(),
                        row.imported_by,
                        *settled,
                    )
                )
                self._connection.execute(
                    """
                    UPDATE school_instructions
                    SET state = ?, settled_by = ?, settled_at_utc = ?, settled_on = ?, revision = ?
                    WHERE sequence = ?
                    """,
                    (*settled, row.sequence),
                )
        return outcome

    def _insert_instruction_locked(
        self,
        assignment_id: str,
        item: InstructionSeen,
        state: InstructionState,
        revision: int,
        *,
        imported_by: Author | None,
        settled_by: Author | None,
        now: datetime | None,
        today: date | None,
    ) -> None:
        values = (
            assignment_id,
            item.text,
            None if item.channel is None else item.channel.value,
            item.card,
            None if item.card_day is None else item.card_day.isoformat(),
            None if now is None else written_moment(now),
            None if today is None else today.isoformat(),
            imported_by,
            state,
            settled_by,
            None if settled_by is None or now is None else written_moment(now),
            None if settled_by is None or today is None else today.isoformat(),
            revision,
        )
        # Nothing is written that the reader would refuse; the caller's transaction is
        # rolled back whole when a row is refused here.
        held_to_the_reader(values)
        self._connection.execute(INSERT_INSTRUCTION, values)

    def _keep_note_as_instruction_locked(
        self,
        assignment_id: str,
        note: str,
        mark: object,
        *,
        initial: bool,
    ) -> None:
        """A school note written with an assignment, kept as the school's instruction: by the
        startup rule when a blank file is seeded, and by the ordinary rule otherwise, which
        refuses the whole write when a new text needs a choice."""
        channel = SourceChannel(mark) if isinstance(mark, str) and mark in SCHOOL_MARKS else None
        if initial:
            kept = self._kept_instructions_locked(assignment_id)
            state = carried_state(kept, note)
            if state != "nothing":
                self._insert_instruction_locked(
                    assignment_id,
                    InstructionSeen(note, channel),
                    state,
                    revision_of(kept) + 1,
                    imported_by=None,
                    settled_by=None,
                    now=None,
                    today=None,
                )
            return
        outcome = self._settle_instructions_locked(
            assignment_id,
            [InstructionSeen(note, channel)],
            None,
            authored_by=None,
            now=self._clock.now(),
            today=self._clock.today(),
        )
        if isinstance(outcome, InstructionsNeedAChoice):
            raise SchoolInstructionsNeedAChoice(assignment_id, outcome)


def school_note(note: str | None, origins: Mapping[str, object]) -> bool:
    """Whether an assignment's note is the school's instruction, by the ``note_by`` rule: a
    note with words in it whose mark, read as none when it is not text, is neither a parent's
    entry nor her report. A blank note is no instruction, and is written as it was given."""
    mark = origins.get("note")
    authored = isinstance(mark, str) and mark in AUTHORED_MARKS
    return note is not None and bool(note.strip()) and not authored
