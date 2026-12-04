# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Store one: structured project state, queried exactly.

Assignments, due dates, dependencies and reported submission status. Small,
structured, and always asked about by exact criteria, which is why this is
SQLite and not a vector index: retrieving a due date by similarity would return
the most similar assignment rather than the correct one.

Retention is the academic year, then archive. Noticing that a project entered
eleven days ago has no progress against it needs that history.

The store is the household's file at ``BLOSSOM_DATABASE_PATH``, shared with the
drafts, so what the family enters outlives a restart. Beside the assignments it
keeps every channel's claim about an assignment's due date, as the claim was
made, which is what the reconciliation reads. A fixture, when one is named,
is read only into a blank file, in one transaction with the file's own
tables, so a start cut short leaves nothing that the next start would take
for the household's record; a file with anything in it is that record,
whatever it holds, and is left alone.

The field is named ``reported_submission_status`` on purpose: a submission flag
confirms a file was uploaded, not that the assignment was finished, that the
right file went up, or that the teacher considers it done. Code reading it must
not treat it as completion.
"""

import json
import logging
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal, NamedTuple, Self, cast

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    ValidationError,
    field_validator,
    model_validator,
)

from blossom.authored_text import multiline, single_line
from blossom.captures import (
    CAPTURE_CLAIM_CONFIDENCE,
    HOMEWORK_NOTE,
    LINK,
    PROMOTE,
    UNLINK,
    Author,
    CandidateDecision,
    CandidateLike,
    CandidatesChanged,
    Capture,
    CaptureAlreadyPromoted,
    CaptureAlreadyUnlinked,
    CaptureConflict,
    CaptureDetails,
    CaptureHistoryReading,
    CaptureNotJoined,
    CaptureNotSaved,
    CapturePromoted,
    CaptureUnlinked,
    ChoiceNeeded,
    DetailsMissing,
    FieldSource,
    HomeworkGone,
    PromotionChoice,
    SearchPress,
    accepted_search_press,
    candidate_basis,
    capture_id_from,
    derived_assignment_id,
    same_press,
)
from blossom.clock import Clock
from blossom.hand_in import (
    HAND_IN_NOTE_MAX_LENGTH,
    NEEDS_HAND_IN,
    NEXT_ACTION_MAX_LENGTH,
    HandInAlreadySaved,
    HandInConflict,
    HandInEvent,
    HandInNotOffered,
    HandInProjection,
    HandInSaved,
    HandInState,
    HandInUndone,
    project,
)
from blossom.pairing import pair
from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.retrieval import RetrievalResult
from blossom.stores.captures import (
    CaptureRecords,
    held_count,
    held_flag,
    held_moment,
    held_text_or_nothing,
    with_details,
)
from blossom.stores.catch_up import CatchUpRecords
from blossom.stores.gradebook import GradebookRecords
from blossom.stores.homework_saves import (
    LEFT_OPEN_ON_THE_RECORD,
    HomeworkSaveRecords,
    TransactionLeftOpen,
)
from blossom.stores.intake_decisions import IntakeDecisionRecords
from blossom.stores.paths import refuse_unsafe_path
from blossom.stores.school_instructions import (
    AUTHORED_MARKS,
    SchoolInstructionRecords,
    school_note,
)
from blossom.unreadable import refusal_in_names, text_or_refusal

DUE_THIS_WEEK_KEY = "due_this_week"
logger = logging.getLogger(__name__)
LINKS_INDEX_NOT_MADE: Final = (
    "the homework links index was not made: two confirmed links name one result"
)
"""What a start logs when it goes on without that index: fixed, with nothing stored in it."""

DUE_THIS_WEEK_SPAN = timedelta(days=6)
EVERY_STUDENT_REPORT: Final = """
    SELECT report_id, assignment_id, operation, status, note, reported_at, reported_on,
        previous_report_id, undoes_report_id
    FROM student_reports
    ORDER BY rowid
"""
STUDENT_REPORTS_NAMED: Final = """
    SELECT report_id, assignment_id, operation, status, note, reported_at, reported_on,
        previous_report_id, undoes_report_id
    FROM student_reports
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY rowid
"""
EVERY_STATUS_REPORT: Final = """
    SELECT assignment_id, status, channel, reported_on, dated_by, observed_at, source_date_text
    FROM status_reports
    ORDER BY reported_on, rowid
"""
STATUS_REPORTS_NAMED: Final = """
    SELECT assignment_id, status, channel, reported_on, dated_by, observed_at, source_date_text
    FROM status_reports
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY reported_on, rowid
"""
EVERY_DATE_CLAIM: Final = """
    SELECT assignment_id, channel, asserted_value, observed_at, confidence, seen_in,
        capture_id, capture_revision, active, withdrawn_at
    FROM date_claims
    ORDER BY rowid
"""
DATE_CLAIMS_NAMED: Final = """
    SELECT assignment_id, channel, asserted_value, observed_at, confidence, seen_in,
        capture_id, capture_revision, active, withdrawn_at
    FROM date_claims
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY rowid
"""
"""Whether a claim counts is read from each row in the code, with the note and the moment
that say how it came not to count, and never decided by the statement: a row that holds
anything else would otherwise leave the reading in silence, as if it had never been made."""
"""What a week, a digest, a brief, and a card are made from is the claims that count. A
claim made from a homework note can be withdrawn later; it then stays in the table as
history and is read by ``CLAIM_HISTORY`` alone. The school's claims name no note and are
never withdrawn."""
CLAIM_HISTORY: Final = """
    SELECT channel, asserted_value, observed_at, confidence, seen_in,
        capture_id, capture_revision, active, withdrawn_at
    FROM date_claims
    WHERE assignment_id = ?
    ORDER BY rowid
"""
DATE_CLAIM_COLUMNS_ADDED: Final = (
    ("capture_id", "ALTER TABLE date_claims ADD COLUMN capture_id TEXT"),
    ("capture_revision", "ALTER TABLE date_claims ADD COLUMN capture_revision INTEGER"),
    ("active", "ALTER TABLE date_claims ADD COLUMN active INTEGER NOT NULL DEFAULT 1"),
    ("withdrawn_at", "ALTER TABLE date_claims ADD COLUMN withdrawn_at TEXT"),
)
"""The columns a file from before is given, each by a whole statement of its own."""
INSERT_DATE_CLAIM: Final = """
    INSERT INTO date_claims (
        assignment_id, channel, asserted_value, observed_at, confidence, seen_in
    ) VALUES (?, ?, ?, ?, ?, ?)
"""
INSERT_CAPTURE_DATE_CLAIM: Final = """
    INSERT INTO date_claims (
        assignment_id, channel, asserted_value, observed_at, confidence, seen_in,
        capture_id, capture_revision, active
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
    ON CONFLICT (assignment_id, capture_id, capture_revision)
        WHERE capture_id IS NOT NULL DO NOTHING
"""
WITHDRAW_CAPTURE_CLAIMS: Final = """
    UPDATE date_claims SET active = 0, withdrawn_at = ?
    WHERE assignment_id = ? AND capture_id = ? AND active = 1
"""
"""Only the named note's claims on the named homework, and only those that count: the
school's claims and another note's are never touched, and a claim withdrawn before keeps
the moment it was."""
"""Every claim is written by naming its columns, so adding a column can misfile nothing.
A claim from a note is one claim per assignment, note, and revision of the note: the same
one sent again, after a lost answer, adds nothing."""
EVERY_HAND_IN_EVENT: Final = """
    SELECT event_id, assignment_id, operation, state, next_action, note, cue_at_utc,
        reported_at_utc, reported_on, previous_event_id, undone_event_id, sequence
    FROM hand_in_events
    ORDER BY sequence
"""
HAND_IN_EVENTS_NAMED: Final = """
    SELECT event_id, assignment_id, operation, state, next_action, note, cue_at_utc,
        reported_at_utc, reported_on, previous_event_id, undone_event_id, sequence
    FROM hand_in_events
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY sequence
"""
HOMEWORK_NAMED: Final = """
    SELECT assignment_id, course, title, due_date
    FROM assignments
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY due_date IS NULL, due_date, course, title
"""
HAND_IN_CHAIN: Final = """
    SELECT event_id, assignment_id, operation, state, next_action, note, cue_at_utc,
        reported_at_utc, reported_on, previous_event_id, undone_event_id, sequence
    FROM hand_in_events
    WHERE assignment_id = ? ORDER BY sequence
"""
HAND_IN_HEAD: Final = """
    SELECT event_id, assignment_id, operation, state, next_action, note, cue_at_utc,
        reported_at_utc, reported_on, previous_event_id, undone_event_id, sequence
    FROM hand_in_events
    WHERE assignment_id = ? ORDER BY sequence DESC LIMIT 1
"""
HAND_IN_EVENT_NAMED: Final = """
    SELECT event_id, assignment_id, operation, state, next_action, note, cue_at_utc,
        reported_at_utc, reported_on, previous_event_id, undone_event_id, sequence
    FROM hand_in_events
    WHERE event_id = ?
"""
EVERY_FAMILY_CHECK: Final = """
    SELECT check_id, assignment_id, operation, basis, note, checked_at, checked_on,
        previous_check_id
    FROM family_checks
    ORDER BY rowid
"""
FAMILY_CHECKS_NAMED: Final = """
    SELECT check_id, assignment_id, operation, basis, note, checked_at, checked_on,
        previous_check_id
    FROM family_checks
    WHERE assignment_id IN (SELECT value FROM json_each(?))
    ORDER BY rowid
"""
"""The reads by assignment, each a statement written once and whole. The names go in as one
bound value, a JSON list the statement unpacks, so no statement is ever put together from
its pieces, however many names there are."""


StudentStatus = Literal["done", "not_yet"]
"""What she can say about her part of an assignment: finished, or not yet."""
DONE: Final = "done"
NOT_YET: Final = "not_yet"
REPORT: Final = "report"
UNDO: Final = "undo"
NOTE_MAX_LENGTH: Final = 500
"""How long her note may be, in code points, once its edges and line endings are normalized.
A parent's note with a check is held to the same length."""
CHECKED: Final = "checked"
REOPENED: Final = "reopened"


def normalize_note(text: str | None) -> str | None:
    """Her note as it is kept: line endings as one kind, edges trimmed, blank as none.

    The words inside stay as she typed them, line breaks included; the same
    note typed on two devices reads the same, so a repeat is a repeat. Every
    way a note comes to be kept goes through here: her page, the store's own
    callers, and a seed read from a file.
    """
    if text is None:
        return None
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return cleaned or None


NoteBy = Literal["teacher", "parent", "student"]
"""Whose words an assignment's note is."""


class AssignmentKind(StrEnum):
    """What sort of work an item is, so a planner can size it.

    A school portal lists a signed syllabus beside an essay. Both have to be
    accounted for, but one is minutes of paperwork and the other is a sitting,
    and a plan that gives each an hour is wrong about one of them.
    """

    HOMEWORK = "HOMEWORK"
    TASK = "TASK"


class Assignment(BaseModel):
    """One assignment as structured state, with dependencies and reported status.

    ``due_date`` may be ``None``. A source can list an item and give it no date,
    and an undated item still occupies the week; hiding it would be the system
    deciding it does not matter. ``assigned_on`` is when the work became
    available, which a portal shows as a separate row from the due date; the
    two are different facts about one item, and an item seen under both is
    one assignment, not two.
    """

    model_config = ConfigDict(extra="forbid")

    assignment_id: str
    course: str
    title: str
    due_date: date | None
    dependencies: list[str]
    reported_submission_status: str
    assigned_on: date | None = None
    kind: AssignmentKind = AssignmentKind.HOMEWORK
    note: str | None = None
    """What a parent typed with the assignment, or what she wrote on work she added;
    ``origins`` says which. The school's instructions are kept in their own table, and a
    school note still here is one not yet moved there."""
    origins: dict[str, SourceChannel] = {}
    """Where each of the row's facts came from, by field: ``record`` for the row
    itself, then ``note``, ``kind``, ``due_date``, and ``assigned_on`` when a channel
    supplied them. A parent's entry keeps its origin through a later paste, and a
    parent's correction of a type or a note is told from the school's text."""

    @property
    def note_by(self) -> NoteBy | None:
        """Whose words the note is, or ``None`` with no note, so that a mark left on a record
        with no note says nothing.

        A note marked as a parent's entry is a parent's, and one marked as her
        report is hers. Any other mark is the school's, and so is no mark at
        all: every note kept before notes carried a mark came from the
        school's own card, and reading those as anyone else's would put words
        in a mouth. Her note is her account of the work and never the
        teacher's instruction, which is why a page, a brief, and the
        fingerprint a plan is checked against all ask here and nowhere else.
        """
        if not self.note:
            return None
        mark = self.origins.get("note")
        if mark == SourceChannel.PARENT_ENTRY:
            return "parent"
        if mark == SourceChannel.STUDENT_REPORT:
            return "student"
        return "teacher"

    @field_validator("assignment_id")
    @classmethod
    def _can_be_named_in_an_address(cls, assignment_id: str) -> str:
        """An id of one dot or two is refused. A browser reads either as a step in a path
        and resolves it before it sends the address, escaped or not, so no page could link
        to the assignment or send a form about it. Any other id is kept as it is."""
        if assignment_id in {".", ".."}:
            msg = f"the id {assignment_id!r} reads as a step in a path, so no address can name it"
            raise ValueError(msg)
        return assignment_id


class StatusReport(BaseModel):
    """What a school channel reported about an assignment's status, as of a day.

    A fact of another kind than a date claim: not a value to reconcile but a
    statement the school made, kept with who made it and when, so that
    everyone reading it sees a fact reported by the school and the day it
    was reported. ``dated_by`` says where the day came from: the email's own
    date line when the paste carried one, or the day it was pasted.
    """

    model_config = ConfigDict(extra="forbid")

    status: str
    channel: SourceChannel
    reported_on: date
    dated_by: str
    observed_at: AwareDatetime
    source_date_text: str | None = None
    """The date as the source wrote it beside the assignment, ``09/09`` in the school's
    email, kept as text: what it means is not established, so it is shown, not read."""


def kept_note(note: str | None) -> str | None:
    """A note as every event holds it: normalized, and within the limit, or a ``ValueError``.

    An event made from a form, by a caller of the store, or from a seed file
    holds the same note for the same words, so the comparison that finds an
    update already saved never turns on a line ending, and nothing longer
    than the limit is ever kept, whoever made the event.
    """
    kept = normalize_note(note)
    if kept is not None and len(kept) > NOTE_MAX_LENGTH:
        msg = f"a note is at most {NOTE_MAX_LENGTH} characters; this one is {len(kept)}"
        raise ValueError(msg)
    return kept


class StudentReport(BaseModel):
    """One thing she said about an assignment, as of a moment: an event in a chain.

    Her reports are the record of her own account of her work, kept apart
    from what the school reports and from the record's dates. Each event
    carries the state that stands after it: for a report, the status and
    note she gave; for an undo, the status and note restored, or none. The
    chain runs through ``previous_report_id``, and the day is the
    household's day the event was accepted, not a claim about when the
    work was done.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    report_id: str
    assignment_id: str
    operation: Literal["report", "undo"]
    status: StudentStatus | None
    """What stands after this event: ``None`` only when an undo restores no report."""
    note: str | None = None
    reported_at: AwareDatetime
    reported_on: date
    previous_report_id: str | None = None
    """The event before this one under the same assignment; ``None`` for the first."""
    undoes_report_id: str | None = None
    """For an undo, the report it takes back; ``None`` for a report."""

    @field_validator("note")
    @classmethod
    def _is_kept_as_it_is_compared(cls, note: str | None) -> str | None:
        """The note as every event holds it: normalized, and within the limit."""
        return kept_note(note)

    @model_validator(mode="after")
    def _is_a_whole_event(self) -> Self:
        """An event has one of two shapes, and anything else is refused where it is read.

        A report says done or not yet and takes nothing back. An undo takes
        back the event before it, so it names that event twice, as what it
        follows and as what it undoes; it can never be first. A note stands
        only with a status. What the chain adds, that the event named is the
        head, is a report, and that an undo restores what stood before it,
        is the store's to check as it writes.
        """
        if self.operation == REPORT:
            if self.status is None:
                msg = f"report {self.report_id!r} says neither done nor not yet"
                raise ValueError(msg)
            if self.undoes_report_id is not None:
                msg = f"report {self.report_id!r} names a report to take back, as only an undo does"
                raise ValueError(msg)
        elif self.undoes_report_id is None or self.previous_report_id != self.undoes_report_id:
            msg = f"undo {self.report_id!r} must follow the report it takes back, and name it"
            raise ValueError(msg)
        if self.status is None and self.note is not None:
            msg = f"event {self.report_id!r} carries a note with no status for it to stand with"
            raise ValueError(msg)
        return self


class FamilyCheck(BaseModel):
    """One event of the family's about a discrepancy on an assignment: that a parent checked
    it with her, or that it is open to check again.

    A check is the household's own record, kept apart from her reports and
    the school's: it changes neither account and sets no status. Each check
    names what it was made against by its basis, the assignment, the report
    that began her Done, and each school statement of missing then current,
    so a row is checked only while those are the facts, and open again when
    they are not. The chain runs through ``previous_check_id``; a reopening
    follows the check it reopens and carries its basis. The day is the
    household's day the event was accepted.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    check_id: str
    assignment_id: str
    operation: Literal["checked", "reopened"]
    basis: str
    """What the check was made against, as the page carried it: the assignment id, the id of
    the report that began the Done standing, and each current statement of missing, sorted."""
    note: str | None = None
    """A parent's words with the check, which her card shows; none with a reopening."""
    checked_at: AwareDatetime
    checked_on: date
    previous_check_id: str | None = None
    """The check event before this one under the same assignment; ``None`` for the first."""

    @field_validator("note")
    @classmethod
    def _is_kept_as_it_is_shown(cls, note: str | None) -> str | None:
        """The note as every event holds it: normalized, and within the limit."""
        return kept_note(note)

    @model_validator(mode="after")
    def _is_a_whole_check(self) -> Self:
        """A check event has one of two shapes, and anything else is refused where it is read.

        Both name a basis. A check may carry a note. A reopening carries
        none and follows the check it reopens, so it is never first. What
        the chain adds, that the event followed is the head and that a
        reopening reopens a check, is the store's to check as it writes.
        """
        if not self.basis.strip():
            msg = f"check {self.check_id!r} names no basis"
            raise ValueError(msg)
        if self.operation == REOPENED:
            if self.note is not None:
                msg = f"reopening {self.check_id!r} carries a note, as only a check does"
                raise ValueError(msg)
            if self.previous_check_id is None:
                msg = f"reopening {self.check_id!r} must follow the check it reopens"
                raise ValueError(msg)
        return self


class Seed(NamedTuple):
    """What a blank file is seeded with: assignments, the claims about each one's date, and
    any reports she is taken to have made, which only the sample supplies."""

    assignments: Sequence[Assignment]
    claims: Mapping[str, Sequence[SourceRecord]]
    student_reports: Sequence[StudentReport] = ()


class UnknownReport(LookupError):
    """A form named an update that is not one of the assignment's: no such event, or an
    event under another assignment. Such a name proves nothing about the page it came
    from, so it is refused before anything is compared or written."""


@dataclass(frozen=True)
class HandInReadings:
    """What a page reads about turning work in: a reading for each assignment whose
    record can be read, and the ones whose record cannot, named apart. An assignment
    in the second is never shown as having said nothing."""

    readable: dict[str, HandInProjection]
    unreadable: frozenset[str]


@dataclass(frozen=True)
class ListedHomework:
    """One homework as a list of it shows it: its ID, its class name, its title and its due
    date, if it has one."""

    assignment_id: str
    course: str
    title: str
    due_date: date | None


@dataclass(frozen=True)
class HomeworkReadings:
    """The homework a read by ID finds, in the record's order, each row decoded by itself, and
    the IDs whose row can't be read, named apart. An ID not on record is in neither."""

    readable: tuple[ListedHomework, ...]
    unreadable: frozenset[str]


@dataclass(frozen=True)
class ChainReadings[T]:
    """What a page reads of one kind of event: the events under each assignment whose chain
    can be read, in stored order, and the assignments whose chain cannot, named apart. An
    assignment in the second has no events here, never some of them, and one with no
    events has no entry."""

    chains: dict[str, list[T]]
    unreadable: frozenset[str]


class UnknownHandIn(LookupError):
    """A form named a hand-in event that is not one of the assignment's: no such event, or
    one under another assignment. Such a name proves nothing about the page it came
    from, so it is refused before anything is compared or written."""


class UnknownCheck(LookupError):
    """A form named a check that is not one of the assignment's: no such event, or an event
    under another assignment. Such a name proves nothing about the page it came from, so
    it is refused before anything is compared or written."""


class NoteTooLong(ValueError):
    """A note past the limit reached the store. The pages say so before it gets this far;
    this is the same rule for every other caller, and nothing is written."""

    def __init__(self, length: int) -> None:
        super().__init__(f"a note is at most {NOTE_MAX_LENGTH} characters; this one is {length}")


EVENT_FIELDS: Final = frozenset(
    name for model in (StudentReport, HandInEvent, FamilyCheck) for name in model.model_fields
)
"""The fields her updates, her hand-in events and the family's checks hold. A refusal names a
place only by these."""
EVENT_ID_AS_WRITTEN: Final = re.compile(r"(?:report|hand-in|check)-[0-9a-f]{12}")
"""The one shape of the ids ``new_report_id``, ``new_hand_in_id`` and ``new_check_id`` draw."""


class UnreadableEvent(ValueError):
    """Raised for one of her updates, a hand-in event, or a check whose row can't be read.
    The message names the event when its id has the shape the store writes, and the refusal
    in names alone, so it holds none of the words the row keeps."""

    def __init__(self, held_id: object, why: str) -> None:
        named = (
            held_id
            if type(held_id) is str and EVENT_ID_AS_WRITTEN.fullmatch(held_id)
            else "an event"
        )
        super().__init__(f"{named} cannot be read: {why}")


class CouldNotSave(RuntimeError):
    """The file refused a write, hers or the family's, or the chain failed its checks while
    writing.

    Whatever was begun was rolled back with it, so nothing of the event is
    kept; the page that catches this says so and keeps the words typed. A
    model's refusal is named in names alone, since it repeats what it refused.
    """

    def __init__(
        self, assignment_id: str, cause: BaseException, *, what: str = "the update"
    ) -> None:
        said = (
            refusal_in_names(cause, EVENT_FIELDS) if isinstance(cause, ValidationError) else cause
        )
        super().__init__(f"{what} on {assignment_id!r} could not be saved: {said}")


def kept_cause(error: BaseException) -> BaseException | None:
    """The cause a refused save keeps: any error but a model's refusal, which repeats what it
    refused. The save raises after its except block, so a refusal left out is no context."""
    return None if isinstance(error, ValidationError) else error


class UnknownAssignment(LookupError):
    """A report was made about an assignment the record does not have."""


@dataclass(frozen=True)
class Saved:
    """A report was appended. ``before`` is the status that stood before it, ``None`` when
    none did."""

    report: StudentReport
    before: StudentStatus | None


@dataclass(frozen=True)
class AlreadySaved:
    """What she sent is what stands already; nothing was written."""

    head: StudentReport


@dataclass(frozen=True)
class Conflict:
    """The chain moved on since her page was made; nothing was written."""

    head: StudentReport | None


@dataclass(frozen=True)
class Undone:
    """An undo was appended, restoring what stood before the report it takes back."""

    report: StudentReport


@dataclass(frozen=True)
class Checked:
    """A check was appended: a parent checked the discrepancy with her."""

    check: FamilyCheck


@dataclass(frozen=True)
class AlreadyChecked:
    """The same check stands already, against the facts as they are; nothing was written."""

    check: FamilyCheck


@dataclass(frozen=True)
class CheckConflict:
    """What the page rested on moved since it was made, the facts or the family's own record;
    nothing was written."""

    head: FamilyCheck | None
    """The last check event now, or ``None`` when there is none."""


@dataclass(frozen=True)
class Reopened:
    """A reopening was appended; the check it reopens stays in the record."""

    check: FamilyCheck


class ProjectStateStore(
    CaptureRecords,
    SchoolInstructionRecords,
    IntakeDecisionRecords,
    CatchUpRecords,
    GradebookRecords,
    HomeworkSaveRecords,
):
    """SQLite-backed project state, opened once and shared across worker threads.

    The connection is created at application startup rather than per request,
    so every statement is serialized behind a lock. ``sqlite3`` refuses a
    connection used from a thread other than the one that created it, and
    FastAPI runs synchronous handlers in a thread pool.
    """

    name = "project_state"
    retention_policy = (
        "Keep structured assignment state for the academic year, then archive. Her homework "
        "notes are on another schedule, because a note is her own record of something she "
        "heard and nothing else holds it: each note, its first words, and every change to it "
        "are kept until she deletes one that was never used or the household removes the "
        "file. A used note can only be put away, putting one away keeps it, and nothing "
        "sweeps them, so a backup of the file holds them as well, a deleted note included "
        "if the backup was made before it went. Her student record for grade reports, one "
        "random ID, and the name forms a parent confirmed, keyed hashes and never the names, "
        "are kept until the household removes the file; confirming her name under a new key "
        "replaces the forms."
    )

    def __init__(
        self, connection: sqlite3.Connection, clock: Clock, *, tables: bool = True
    ) -> None:
        self._connection = connection
        self._connection.text_factory = text_or_refusal
        # Required, not defaulted: a clock needs the household's zone, and this
        # store has no business choosing one.
        self._clock = clock
        # Shared across FastAPI's handler threads; see blossom/dependencies.py.
        # Re-entrant, so a caller holding the store through ``exclusively``
        # can read and write through the same methods everyone else uses.
        self._lock = threading.RLock()
        # How many of the store's own scopes are open on the connection now: each write scope
        # and read block, nested ones too, a first start's transaction, and the connection's
        # context of each direct writer. Read and changed only with the lock held. A
        # transaction open while this is zero is one no scope owns.
        self._scopes = 0
        self.path: Path | None = None
        """The file, when the store was opened on one; a connection handed in has none."""
        self.created = False
        """Whether the file was blank when this start opened it; only such a file is seeded."""
        if tables:
            self._create_tables()

    def _create_tables(self) -> None:
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS assignments (
                assignment_id TEXT PRIMARY KEY,
                course TEXT NOT NULL,
                title TEXT NOT NULL,
                due_date TEXT,
                dependencies TEXT NOT NULL,
                reported_submission_status TEXT NOT NULL,
                assigned_on TEXT,
                kind TEXT NOT NULL,
                note TEXT,
                origins TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS status_reports (
                assignment_id TEXT NOT NULL,
                status TEXT NOT NULL,
                channel TEXT NOT NULL,
                reported_on TEXT NOT NULL,
                dated_by TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                source_date_text TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS status_reports_by_assignment
            ON status_reports (assignment_id)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS date_claims (
                assignment_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                asserted_value TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                confidence REAL NOT NULL,
                seen_in TEXT,
                capture_id TEXT,
                capture_revision INTEGER,
                active INTEGER NOT NULL DEFAULT 1,
                withdrawn_at TEXT
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS date_claims_by_assignment ON date_claims (assignment_id)"
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS student_reports (
                report_id TEXT PRIMARY KEY,
                assignment_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                status TEXT,
                note TEXT,
                reported_at TEXT NOT NULL,
                reported_on TEXT NOT NULL,
                previous_report_id TEXT,
                undoes_report_id TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS student_reports_by_assignment
            ON student_reports (assignment_id)
            """
        )
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS family_checks (
                check_id TEXT PRIMARY KEY,
                assignment_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                basis TEXT NOT NULL,
                note TEXT,
                checked_at TEXT NOT NULL,
                checked_on TEXT NOT NULL,
                previous_check_id TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS family_checks_by_assignment
            ON family_checks (assignment_id)
            """
        )
        # Her account of turning work in arrives whole or not at all: on a file
        # from before, a start that is refused the index leaves no table behind
        # it. Inside a first start's transaction this joins it and ends nothing.
        with self._writing():
            self._create_hand_in_tables()
        # Her homework notes and their events are one unit of four, two tables and two
        # indexes: a start that is refused any of them leaves a file from before as it was.
        with self._writing():
            self._create_capture_tables()
        # Where a claim came from and whether it still counts: three columns and the index
        # that makes a note's claim one claim, together or not at all.
        with self._writing():
            self._upgrade_date_claims()
        # Everything a file from before needs, read and changed in one transaction: a start
        # refused any step leaves the file as it was, and a second start reads the schema
        # only once the first has changed it.
        with self._writing():
            self._upgrade()
        # The school's instructions, kept apart from anyone's own note: the table, and the
        # move of every school note out of the old note field, together or not at all.
        # After ``_upgrade``, which gives a file from before the field the move reads.
        with self._writing():
            self._create_instruction_table()
            self._carry_school_notes()
        # What a parent said about which homework a school row is about.
        with self._writing():
            self._create_intake_decision_table()
        # The earlier work she chose for a day's plan, by day and assignment.
        with self._writing():
            self._create_catch_up_table()
        # Her student record for grade reports and the name forms a parent confirmed: the
        # record is made by the first start that opens the file with them, and kept after.
        with self._writing():
            self._create_gradebook_tables()
        # The index that holds a result to one confirmed homework link, in a step of its
        # own, so a file that refuses it keeps every table made above. One refusal lets the
        # start go on without the index: an integrity error from this statement, on a file
        # found to hold two confirmed links for one result. The rows stay as they are, and
        # the record is written once the refusal is behind, with no error being handled.
        made = True
        try:
            with self._writing():
                self._create_homework_links_index()
        except sqlite3.IntegrityError:
            if not self._links_twice_confirmed():
                raise
            made = False
        if not made:
            logger.warning(LINKS_INDEX_NOT_MADE)

    def _upgrade_date_claims(self) -> None:
        """Give the claims table the note a claim came from, the note's revision, whether
        the claim still counts, and when it stopped, in the caller's transaction.

        Additive: a file from before keeps every row, and its rows name no
        note and count, which is what the school's claims always do. The index
        is what makes a claim from a note one claim per assignment, note, and
        revision. A start refused any step leaves the file as it was.
        """
        held = {str(row[1]) for row in self._connection.execute("PRAGMA table_info(date_claims)")}
        for column, statement in DATE_CLAIM_COLUMNS_ADDED:
            if column not in held:
                self._connection.execute(statement)
        self._connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS date_claims_capture_once
            ON date_claims (assignment_id, capture_id, capture_revision)
            WHERE capture_id IS NOT NULL
            """
        )

    def _create_hand_in_tables(self) -> None:
        """The hand-in table and its index, in that order, in the caller's transaction.

        The order of events is the order the file gave them, a number of its
        own that is never reused, and an event is named by its id, never by
        that number. That each event belongs to an assignment on record, and
        follows the head of that assignment's chain, is checked in the
        transaction that writes it; the file has no rule of its own for it.
        """
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS hand_in_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE NOT NULL,
                assignment_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                state TEXT,
                next_action TEXT,
                note TEXT,
                cue_at_utc TEXT,
                reported_at_utc TEXT NOT NULL,
                reported_on TEXT NOT NULL,
                previous_event_id TEXT,
                undone_event_id TEXT
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS hand_in_events_by_assignment
            ON hand_in_events (assignment_id, sequence)
            """
        )

    def _upgrade(self) -> None:
        """Bring a file from before up to this schema in the caller's transaction, by
        adding, and keep what it holds.

        Columns a file lacks are added; no row is dropped, folded, or
        rewritten. Every claim a file holds is kept, two observations of the
        same value at different times included: they are the history of what
        each channel said and when. Pasting the same page twice adds nothing
        twice, but that is the import's doing, which compares before it
        writes, and not this table's. The one thing taken away is an index a
        version between made, which held a claim once and so refused that
        history; a file that carries it loses the index and keeps its rows.
        Reports are the other way about: one per channel, status, day, and
        the date the school wrote beside the work is the promise, kept by an
        index, and a file from a version without it keeps the first of any
        duplicates. An index that leaves out that date is made again with it.
        """
        self._connection.execute("DROP INDEX IF EXISTS date_claims_once")
        reports = {
            str(row[1]) for row in self._connection.execute("PRAGMA table_info(status_reports)")
        }
        if "source_date_text" not in reports:
            self._connection.execute("ALTER TABLE status_reports ADD COLUMN source_date_text TEXT")
        made = self._connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'status_reports_once'"
        ).fetchone()
        if made is not None and "source_date_text" not in str(made[0]):
            # Two Missing lines of one day with different dates beside them
            # are two reports; an index that holds them once is dropped and
            # made again. Its rows are already unique under the new key.
            self._connection.execute("DROP INDEX status_reports_once")
            made = None
        if made is None:
            # A report is one per channel, status, day, and date as written,
            # as promised; a file from a version that kept no index on that
            # is folded to one, the first kept, before the index is made.
            self._connection.execute(
                """
                DELETE FROM status_reports WHERE rowid NOT IN (
                    SELECT MIN(rowid) FROM status_reports
                    GROUP BY assignment_id, channel, status, reported_on,
                        IFNULL(source_date_text, '')
                )
                """
            )
            self._connection.execute(
                """
                CREATE UNIQUE INDEX status_reports_once
                ON status_reports (
                    assignment_id, channel, status, reported_on, IFNULL(source_date_text, '')
                )
                """
            )
        columns = {
            str(row[1]) for row in self._connection.execute("PRAGMA table_info(assignments)")
        }
        if "note" not in columns:
            self._connection.execute("ALTER TABLE assignments ADD COLUMN note TEXT")
        if "origins" not in columns:
            self._connection.execute("ALTER TABLE assignments ADD COLUMN origins TEXT")

    @classmethod
    def open(cls, path: Path, clock: Clock) -> "ProjectStateStore":
        """Open the household's file, refusing the places the saved-state store refuses.

        The tables are made and kept at once. Whether the file was blank is
        noted for the caller, after SQLite has finished with whatever an
        earlier start left in the file's journal.
        """
        connection, safe, blank = cls._connect(path)
        store = cls(connection, clock)
        store.path = safe
        store.created = blank
        return store

    @classmethod
    def initialize(
        cls,
        path: Path,
        clock: Clock,
        seed: Callable[[], Seed] | None = None,
        notes: Callable[["ProjectStateStore"], None] | None = None,
    ) -> "ProjectStateStore":
        """Open the household's file for the application, seeding a blank one.

        A blank file is this start's: its tables and, when ``seed`` is given,
        what it returns are written in one transaction, so a start cut short
        by anything, an error or the process ending, leaves nothing the next
        start would take for the household's record; that start finds the
        file blank again, after SQLite has rolled the journal back, and begins
        afresh. A file with anything in it is the household's record, whatever
        it holds, and is left alone, its tables added when missing. A seed that
        cannot be read stops the start, and the file this start made goes
        with it. ``notes`` plants her homework notes after the seed, in the
        same transaction, through the store's own paths.
        """
        connection, safe, blank = cls._connect(path)
        store = cls(connection, clock, tables=not blank)
        store.path = safe
        store.created = blank
        if not blank:
            return store
        try:
            with store._lock, connection:
                # Begun by hand, since the tables would otherwise be kept on
                # their own, before the seed, and a file with tables is judged
                # to be the household's.
                connection.execute("BEGIN")
                # Counted as the store's own while its context is open, so the write
                # scopes inside join it.
                store._scopes += 1
                try:
                    store._create_tables()
                    if seed is not None:
                        given = seed()
                        store._upsert_assignments_locked(given.assignments, initial=True)
                        for assignment_id, records in given.claims.items():
                            store._record_claims_locked(assignment_id, records)
                        for report in given.student_reports:
                            store._append_student_report_locked(report)
                    if notes is not None:
                        notes(store)
                finally:
                    store._scopes -= 1
        except BaseException:
            store.discard_if_new()
            raise
        return store

    @staticmethod
    def _connect(path: Path) -> tuple[sqlite3.Connection, Path, bool]:
        """Connect, and say whether the file is blank: no tables at all.

        The first thing done is a read, so SQLite rolls back whatever a start
        cut short left in the journal before the file is judged.
        """
        safe = refuse_unsafe_path(path)
        safe.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(safe, check_same_thread=False)
        connection.execute("PRAGMA secure_delete=ON")
        tables = connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]
        return connection, safe, int(tables) == 0

    def exclusively(self) -> AbstractContextManager[object]:
        """Hold the store for one caller, so reads and a write between them see one record.

        The lock is re-entrant: inside the block the caller reads and writes
        through the same methods as anyone else, and no one else gets between
        its comparison and its write.
        """
        return self._lock

    def transaction_open(self) -> bool:
        """Whether this connection is inside a transaction now. With no transaction open, one that
        was begun has ended, by a commit or by a rollback SQLite made itself, and this can't tell
        which: a caller that owns the transaction and commits nothing early can read a rollback
        from it."""
        return self._connection.in_transaction

    def _refuse_unowned(self) -> None:
        """Refuse, inside a held lock, when a transaction is open on the connection and no scope
        of the store is: ``TransactionLeftOpen``, logged here once by its fixed sentence. Every
        transaction of the store begins and ends under one hold of the lock, and one that scopes
        can join is counted while it is open, so this one is no caller's now, and joining it or
        ending it would decide writes that are nobody's to decide. Nothing is written and nothing
        is ended. A transaction open inside one of the store's scopes is that scope's, and
        passes."""
        if self._connection.in_transaction and self._scopes == 0:
            logger.error(LEFT_OPEN_ON_THE_RECORD)
            raise TransactionLeftOpen

    @contextmanager
    def _counted(self) -> Iterator[None]:
        """Count the block as one of the store's own scopes, inside a held lock, and give the
        count back however the block ends. A direct writer puts the connection's own context
        inside it, so a transaction open on the connection while that context lasts, its
        commit or rollback included, is the store's, and a scope entered then joins it. The
        context opens no transaction itself: one begins at the writer's first statement, and
        a scope entered before that begins and ends its own. Counting is all this does: it
        begins nothing and ends nothing."""
        self._scopes += 1
        try:
            yield
        finally:
            self._scopes -= 1

    @contextmanager
    def reading(self) -> Iterator[None]:
        """Hold the store and read one snapshot of the file, however many reads it takes.

        The lock keeps this process's other callers out, but the drafts, her
        signals, and her requests write the same file through connections of
        their own, and the lock is nothing to them. A read transaction is:
        from the first read inside the block until its end, SQLite holds the
        file as it was, and another connection's commit waits.

        A transaction is begun only when none is active, and only the one begun
        here is ended here, committed when the block succeeds and rolled back
        when it fails. Inside a caller's own transaction the block joins it and
        ends nothing, since committing or rolling back there would decide the
        caller's writes for it. A transaction open that no scope of the store
        owns is refused before anything is read, ``TransactionLeftOpen``, and
        is neither joined nor ended. Keep the block to the reads themselves and
        finish before rendering, a model call, or another store: a writer
        elsewhere waits for as long as this is held.

        The block counts as one of the store's open scopes from its begin, or
        from joining, until it ends. The count is given back before the commit,
        so a commit the file refuses leaves a transaction no scope owns, and
        the next write or read block refuses it.
        """
        with self._lock:
            self._refuse_unowned()
            if self._connection.in_transaction:
                self._scopes += 1
                try:
                    yield
                finally:
                    self._scopes -= 1
                return
            self._connection.execute("BEGIN DEFERRED")
            self._scopes += 1
            try:
                yield
            except BaseException:
                self._connection.rollback()
                raise
            finally:
                self._scopes -= 1
            self._connection.commit()

    def discard_if_new(self) -> None:
        """Close, and remove the file if it was blank when this start opened it, so a
        start that fails partway leaves the file as it was: absent."""
        self.close()
        if self.created and self.path is not None:
            self.path.unlink(missing_ok=True)

    def close(self) -> None:
        """Close the underlying connection. Called when the application shuts down."""
        with self._lock:
            self._connection.close()

    def upsert_assignments(self, assignments: Iterable[Assignment]) -> None:
        """Insert or update each assignment, keyed by ``assignment_id``, all or none.

        A batch that fails partway, in the database or in what it is given,
        is rolled back whole, so nothing of it shows, nothing of it is kept
        by a later write, and the file is free for the other stores at once.
        """
        with self._lock:
            self._refuse_unowned()
            with self._counted(), self._connection:
                self._upsert_assignments_locked(assignments)

    def put_on_record(
        self,
        assignments: Iterable[Assignment],
        claims: Mapping[str, Iterable[SourceRecord]],
        reports: Mapping[str, Iterable[StatusReport]] | None = None,
    ) -> None:
        """Keep assignments, the claims about their dates, and what the school reports, in
        one transaction, all or none, like the writes above. A caller that compared before it
        wrote, inside ``comparing_and_writing``, is joined and its transaction left to it."""
        with self._lock, self._writing():
            self._upsert_assignments_locked(assignments)
            for assignment_id, records in claims.items():
                self._record_claims_locked(assignment_id, records)
            for assignment_id, said in (reports or {}).items():
                self._record_status_reports_locked(assignment_id, said)

    def set_due_source(self, assignment_id: str, source: SourceChannel | None) -> None:
        """Record where an assignment's due date came from, or that nothing on record says, leaving
        its other origins as they are: the one write that can leave an assignment with none. A
        caller inside ``comparing_and_writing`` is joined, as ``put_on_record`` joins it."""
        with self._lock, self._writing():
            found = self._connection.execute(
                "SELECT origins FROM assignments WHERE assignment_id = ?", (assignment_id,)
            ).fetchone()
            origins = {} if found is None or found[0] is None else json.loads(str(found[0]))
            origins.pop("due_date", None)
            if source is not None:
                origins["due_date"] = source.value
            self._connection.execute(
                "UPDATE assignments SET origins = ? WHERE assignment_id = ?",
                (json.dumps(origins) if origins else None, assignment_id),
            )

    def record_status_reports(self, assignment_id: str, reports: Iterable[StatusReport]) -> None:
        """Keep what a school channel reported about one assignment, once per day, status, and
        date as written, and set the row's reported status from the latest report, in one
        transaction."""
        with self._lock:
            self._refuse_unowned()
            with self._counted(), self._connection:
                self._record_status_reports_locked(assignment_id, reports)

    def _record_status_reports_locked(
        self, assignment_id: str, reports: Iterable[StatusReport]
    ) -> None:
        """Keep each report once per channel, status, day, and date as written, whoever
        writes it: the index the file keeps refuses a second, and only that conflict is
        passed over. The row's reported status then follows the latest report, by the day
        reported and the order kept, so what the pages and the planner read of the row never
        lags the reports."""
        self._connection.executemany(
            """
            INSERT INTO status_reports VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (
                assignment_id, channel, status, reported_on, IFNULL(source_date_text, '')
            ) DO NOTHING
            """,
            [
                (
                    assignment_id,
                    report.status,
                    report.channel.value,
                    report.reported_on.isoformat(),
                    report.dated_by,
                    report.observed_at.isoformat(),
                    report.source_date_text,
                )
                for report in reports
            ],
        )
        self._connection.execute(
            """
            UPDATE assignments SET reported_submission_status = (
                SELECT status FROM status_reports
                WHERE status_reports.assignment_id = assignments.assignment_id
                ORDER BY reported_on DESC, rowid DESC LIMIT 1
            )
            WHERE assignment_id = ? AND EXISTS (
                SELECT 1 FROM status_reports WHERE status_reports.assignment_id = ?
            )
            """,
            (assignment_id, assignment_id),
        )

    def status_reports(self, assignment_id: str) -> list[StatusReport]:
        """Everything the school reported about one assignment, in the order kept."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT status, channel, reported_on, dated_by, observed_at, source_date_text
                FROM status_reports
                WHERE assignment_id = ?
                ORDER BY rowid
                """,
                (assignment_id,),
            ).fetchall()
        return [report_from(row) for row in rows]

    def status_reports_by_assignment(
        self, assignment_ids: Iterable[str] | None = None
    ) -> dict[str, list[StatusReport]]:
        """Every report the school has made on the assignments named, or on all when none are, by
        the day reported and then the order kept, in one read. The last report of a channel in
        that order is what it says now; the rest is the school's history, kept apart from hers."""
        with self._lock:
            if assignment_ids is None:
                rows = self._connection.execute(EVERY_STATUS_REPORT).fetchall()
            else:
                rows = self._connection.execute(
                    STATUS_REPORTS_NAMED, (json.dumps(sorted(assignment_ids)),)
                ).fetchall()
        reports: dict[str, list[StatusReport]] = {}
        for row in rows:
            reports.setdefault(str(row[0]), []).append(report_from(row[1:]))
        return reports

    def student_report_heads(self) -> dict[str, StudentReport]:
        """The last event under each assignment, by stored order: what stands now."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT report_id, assignment_id, operation, status, note, reported_at,
                    reported_on, previous_report_id, undoes_report_id
                FROM student_reports AS latest
                WHERE rowid = (
                    SELECT MAX(rowid) FROM student_reports
                    WHERE assignment_id = latest.assignment_id
                )
                """
            ).fetchall()
        return {str(row[1]): student_report_from(row) for row in rows}

    def student_reports(self, assignment_id: str) -> list[StudentReport]:
        """Everything she said about one assignment, in the order accepted."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT report_id, assignment_id, operation, status, note, reported_at,
                    reported_on, previous_report_id, undoes_report_id
                FROM student_reports
                WHERE assignment_id = ?
                ORDER BY rowid
                """,
                (assignment_id,),
            ).fetchall()
        return [student_report_from(row) for row in rows]

    def student_report_chains(
        self, assignment_ids: Iterable[str] | None = None
    ) -> dict[str, list[StudentReport]]:
        """Every event under each assignment named, in stored order, in one read.

        With no names given, the whole table. The names are bound as one
        value, whatever their number.
        """
        wanted = None if assignment_ids is None else set(assignment_ids)
        if wanted is not None and not wanted:
            return {}
        with self._lock:
            if wanted is None:
                rows = self._connection.execute(EVERY_STUDENT_REPORT).fetchall()
            else:
                rows = self._connection.execute(
                    STUDENT_REPORTS_NAMED, (json.dumps(sorted(wanted)),)
                ).fetchall()
        chains: dict[str, list[StudentReport]] = {}
        for row in rows:
            if wanted is None or str(row[1]) in wanted:
                chains.setdefault(str(row[1]), []).append(student_report_from(row))
        return chains

    def family_check_chains(
        self, assignment_ids: Iterable[str] | None = None
    ) -> dict[str, list[FamilyCheck]]:
        """Every check event under each assignment named, in stored order, in one read.

        Read as her chains are: with no names given, the whole table, and
        the names bound as one value.
        """
        wanted = None if assignment_ids is None else set(assignment_ids)
        if wanted is not None and not wanted:
            return {}
        with self._lock:
            if wanted is None:
                rows = self._connection.execute(EVERY_FAMILY_CHECK).fetchall()
            else:
                rows = self._connection.execute(
                    FAMILY_CHECKS_NAMED, (json.dumps(sorted(wanted)),)
                ).fetchall()
        chains: dict[str, list[FamilyCheck]] = {}
        for row in rows:
            if wanted is None or str(row[1]) in wanted:
                chains.setdefault(str(row[1]), []).append(family_check_from(row))
        return chains

    def family_checks(self, assignment_id: str) -> list[FamilyCheck]:
        """Every check event under one assignment, in the order accepted."""
        return self.family_check_chains([assignment_id]).get(assignment_id, [])

    def update_readings(self, assignment_ids: Iterable[str]) -> ChainReadings[StudentReport]:
        """Her events under each assignment named, for a page: every chain that can be read,
        and the assignments whose chain cannot, named apart.

        Read as ``_chains_apart`` reads, in the one statement her chains are
        read with. An event that cannot be decoded makes that assignment's
        whole chain unreadable, and nothing is read from the rest of it,
        since a standing made from part of a chain could say what she never
        said. The writers do not come through here: they read the chain
        strictly, inside their own transaction.
        """
        return self._chains_apart(
            STUDENT_REPORTS_NAMED, assignment_ids, student_report_from, "update record"
        )

    def check_readings(self, assignment_ids: Iterable[str]) -> ChainReadings[FamilyCheck]:
        """The family's check events under each assignment named, for a page, read as her
        events are by ``update_readings``: a chain that cannot be read whole is named apart."""
        return self._chains_apart(
            FAMILY_CHECKS_NAMED, assignment_ids, family_check_from, "family check record"
        )

    def _chains_apart[T](
        self,
        statement: str,
        assignment_ids: Iterable[str],
        decode: Callable[[tuple[object, ...]], T],
        record: str,
    ) -> ChainReadings[T]:
        """One read for every assignment named, then each assignment's rows decoded apart.

        A row that cannot be decoded, bytes that are not UTF-8 among them,
        makes its assignment unreadable and leaves the rest to be read as
        usual. Nothing is repaired, and a failed read of the file is raised,
        never turned into an empty answer. What is logged names the
        assignment and the kind of fault, never the words in the row. Naming
        no assignment reads nothing.
        """
        wanted = list(dict.fromkeys(assignment_ids))
        if not wanted:
            return ChainReadings({}, frozenset())
        grouped = self._rows_by_assignment(statement, wanted)
        chains: dict[str, list[T]] = {}
        unreadable: set[str] = set()
        for assignment_id in wanted:
            try:
                chain = [decode(decoded_row(row)) for row in grouped[assignment_id]]
            except (ValueError, TypeError) as fault:
                logger.warning(
                    "the %s of %s cannot be read (%s)",
                    record,
                    assignment_id,
                    type(fault).__name__,
                )
                unreadable.add(assignment_id)
                continue
            if chain:
                chains[assignment_id] = chain
        return ChainReadings(chains, frozenset(unreadable))

    def _rows_by_assignment(
        self, statement: str, wanted: list[str]
    ) -> dict[str, list[tuple[object, ...]]]:
        """The rows a read by name returns for every assignment named, grouped by assignment,
        with every name given an entry.

        Each text column arrives as its stored bytes, ``HeldText``, for the
        length of this one read and under the store's lock, which every use
        of the connection holds; the connection's own way of reading text is
        put back however the read ends. So text that is not UTF-8 is
        found as each row is decoded, one assignment's to answer for, and
        not as the rows are fetched, which would fail the read for all of
        them.
        """
        with self._lock:
            kept = self._connection.text_factory
            self._connection.text_factory = HeldText
            try:
                rows = self._connection.execute(statement, (json.dumps(sorted(wanted)),)).fetchall()
            finally:
                self._connection.text_factory = kept
        grouped: dict[str, list[tuple[object, ...]]] = {name: [] for name in wanted}
        for row in rows:
            grouped.setdefault(held_name(row[1]), []).append(row)
        return grouped

    def report_status(
        self,
        assignment_id: str,
        status: StudentStatus,
        note: str | None,
        *,
        expected_head: str | None,
        now: datetime,
        today: date,
    ) -> Saved | AlreadySaved | Conflict:
        """Keep what she says about an assignment, once, as of now.

        Under the store's lock and one transaction, in this order. A chain
        with an event that cannot be decoded is refused whole, as
        ``CouldNotSave``, whichever event it is. An update the form names
        must be one of this assignment's events, or the form proves nothing
        and is refused, ``UnknownReport``, whatever it says.
        Then what she sent is compared with what stands, and the same status
        and note is already saved, whatever page of hers it came from.
        Otherwise the head her page showed must be the head now, or the
        chain moved on since and nothing is written. Otherwise the report is
        appended after the head. The writer is reserved before the read, in
        the one helper that also scopes the transaction, so another
        connection cannot slip a write between the comparison and the
        append. A write the file refuses, or a chain that fails its checks,
        is rolled back whole and raised as ``CouldNotSave``. The note
        is normalized here, whatever the caller did with it, so what is
        compared is what is kept; one past the limit is ``NoteTooLong``, with
        nothing read or written. A save carries the status it replaced, read
        in that same hold, so two saves of one change can't both find it new.
        """
        note = normalize_note(note)
        if note is not None and len(note) > NOTE_MAX_LENGTH:
            raise NoteTooLong(len(note))
        try:
            with self._lock, self._writing():
                self._require_assignment_locked(assignment_id)
                self._require_readable_reports_locked(assignment_id)
                if expected_head is not None:
                    self._require_report_locked(assignment_id, expected_head)
                # What stands is read once, with the writer reserved and inside the write
                # transaction that checks the head and appends, so the status a save reports
                # as ``before`` is the one its append replaced, whatever else is saving.
                head = self._head_locked(assignment_id)
                standing = (head.status, head.note) if head is not None else (None, None)
                if standing == (status, note):
                    assert head is not None  # noqa: S101  (a report never stands as none)
                    return AlreadySaved(head)
                if (None if head is None else head.report_id) != expected_head:
                    return Conflict(head)
                report = StudentReport(
                    report_id=new_report_id(),
                    assignment_id=assignment_id,
                    operation=REPORT,
                    status=status,
                    note=note,
                    reported_at=now,
                    reported_on=today,
                    previous_report_id=None if head is None else head.report_id,
                )
                self._append_student_report_locked(report)
                return Saved(report, before=standing[0])
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            refused = error
        raise CouldNotSave(assignment_id, refused) from kept_cause(refused)

    def undo_report(
        self, assignment_id: str, report_id: str, *, now: datetime, today: date
    ) -> Undone | Conflict:
        """Take back her current report, restoring what stood before it.

        A chain with an event that cannot be decoded is refused whole, as
        ``CouldNotSave``. The update the button names must be one of this
        assignment's events, or it is refused, ``UnknownReport``. Only the
        head can be undone, and
        only when it is a report: a button that names any other event of
        hers finds the chain moved on, and there is no exception for a
        repeat. What is restored is read from the chain, never from the
        page. A refused write is rolled back whole and raised as
        ``CouldNotSave``.
        """
        try:
            with self._lock, self._writing():
                self._require_assignment_locked(assignment_id)
                self._require_readable_reports_locked(assignment_id)
                self._require_report_locked(assignment_id, report_id)
                head = self._head_locked(assignment_id)
                if head is None or head.report_id != report_id or head.operation != REPORT:
                    return Conflict(head)
                restored_status: StudentStatus | None = None
                restored_note: str | None = None
                if head.previous_report_id is not None:
                    before = self._report_locked(head.previous_report_id)
                    if before is not None:
                        restored_status, restored_note = before.status, before.note
                undo = StudentReport(
                    report_id=new_report_id(),
                    assignment_id=assignment_id,
                    operation=UNDO,
                    status=restored_status,
                    note=restored_note,
                    reported_at=now,
                    reported_on=today,
                    previous_report_id=head.report_id,
                    undoes_report_id=head.report_id,
                )
                self._append_student_report_locked(undo)
                return Undone(undo)
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            refused = error
        raise CouldNotSave(assignment_id, refused) from kept_cause(refused)

    def _require_readable_reports_locked(self, assignment_id: str) -> None:
        """Refuse a write onto her chain while any of its events cannot be decoded, whichever
        one it is. The head and the event a form names are read on their own as well; this
        holds every other event to the same, so a chain a page says cannot be read is never
        added to."""
        self.student_reports(assignment_id)

    def _require_report_locked(self, assignment_id: str, report_id: str) -> None:
        """Refuse a name that is not one of this assignment's events."""
        named = self._report_locked(report_id) if report_id else None
        if named is None or named.assignment_id != assignment_id:
            raise UnknownReport(report_id)

    @contextmanager
    def _writing(self) -> Iterator[None]:
        """One transaction that reserves the writer first, for a write that depends on a read.

        The writer is reserved with ``BEGIN IMMEDIATE`` before anything is
        read, so no other connection can write between the read and the
        write that follows from it; the transaction is committed when the
        block ends and rolled back when it raises. The commit is inside the
        same scope: a commit the file refuses, another connection holding a
        read open through it, leaves SQLite's transaction open with the
        event in it, and the next write to commit would carry that event
        along, so a refused commit is rolled back like any other failure
        and nothing said to be unsaved can land afterward. The reservation
        and the scope are one helper, so no caller can open the scope first
        and reserve second, which would reserve nothing. Inside a
        transaction one of the store's own scopes has open, a first start's,
        another write scope's, a read block's or a direct writer's, the block
        joins it and leaves its end to the opener.

        The scope takes the store's lock itself, and before anything else it
        refuses a transaction open on the connection that no scope of the
        store owns, ``TransactionLeftOpen``: it writes nothing, opens no
        savepoint and ends nothing. It counts as one of the store's open
        scopes only once its reservation succeeds or it has joined, and the
        count is given back after the commit and the rollback, however the
        block ends. So a rollback the file refuses leaves a transaction no
        scope owns, and the next write or read block refuses it.
        """
        with self._lock:
            self._refuse_unowned()
            if self._connection.in_transaction:
                self._scopes += 1
                try:
                    yield
                finally:
                    self._scopes -= 1
                return
            self._connection.execute("BEGIN IMMEDIATE")
            self._scopes += 1
            try:
                yield
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
            finally:
                self._scopes -= 1

    def _require_assignment_locked(self, assignment_id: str) -> None:
        row = self._connection.execute(
            "SELECT 1 FROM assignments WHERE assignment_id = ?", (assignment_id,)
        ).fetchone()
        if row is None:
            msg = f"no assignment {assignment_id!r} is on record"
            raise UnknownAssignment(msg)

    def _head_locked(self, assignment_id: str) -> StudentReport | None:
        row = self._connection.execute(
            """
            SELECT report_id, assignment_id, operation, status, note, reported_at,
                reported_on, previous_report_id, undoes_report_id
            FROM student_reports
            WHERE assignment_id = ? ORDER BY rowid DESC LIMIT 1
            """,
            (assignment_id,),
        ).fetchone()
        return None if row is None else student_report_from(row)

    def _report_locked(self, report_id: str) -> StudentReport | None:
        row = self._connection.execute(
            """
            SELECT report_id, assignment_id, operation, status, note, reported_at,
                reported_on, previous_report_id, undoes_report_id
            FROM student_reports
            WHERE report_id = ?
            """,
            (report_id,),
        ).fetchone()
        return None if row is None else student_report_from(row)

    def _append_student_report_locked(self, report: StudentReport) -> None:
        """Append one event after the head, checking the chain as it is written.

        The event's predecessor must be the head now and belong to the same
        assignment. An undo must take back that head, the head must be a
        report, and the status and note the undo carries must be what stood
        before that report, read from the chain; a seeded first report has no
        predecessor, and an undo is never first. The seed goes through the
        same checks as her own saves. A chain that would fork is refused, so a write
        that gets this far and still fails leaves nothing, the transaction
        rolling the event back with it.
        """
        self._require_assignment_locked(report.assignment_id)
        head = self._head_locked(report.assignment_id)
        head_id = None if head is None else head.report_id
        if report.previous_report_id != head_id:
            msg = (
                f"report {report.report_id!r} does not follow the head of {report.assignment_id!r}"
            )
            raise ValueError(msg)
        if report.operation == UNDO:
            if head is None or head.operation != REPORT or report.undoes_report_id != head_id:
                msg = (
                    f"undo {report.report_id!r} does not take back a report at the head of "
                    f"{report.assignment_id!r}"
                )
                raise ValueError(msg)
            before = (
                None
                if head.previous_report_id is None
                else self._report_locked(head.previous_report_id)
            )
            stood = (None, None) if before is None else (before.status, before.note)
            if (report.status, report.note) != stood:
                msg = (
                    f"undo {report.report_id!r} does not restore what stood before "
                    f"{head.report_id!r}"
                )
                raise ValueError(msg)
        self._connection.execute(
            """
            INSERT INTO student_reports (
                report_id, assignment_id, operation, status, note, reported_at,
                reported_on, previous_report_id, undoes_report_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                report.report_id,
                report.assignment_id,
                report.operation,
                report.status,
                report.note,
                report.reported_at.isoformat(),
                report.reported_on.isoformat(),
                report.previous_report_id,
                report.undoes_report_id,
            ),
        )
        self._confirm_head_locked(report)

    def _confirm_head_locked(self, report: StudentReport) -> None:
        """Read the head back: the event just written, or the write is refused whole."""
        head = self._head_locked(report.assignment_id)
        if head is None or head.report_id != report.report_id:
            msg = f"the chain of {report.assignment_id!r} forked while writing {report.report_id!r}"
            raise RuntimeError(msg)

    def hand_in_chains(
        self, assignment_ids: Iterable[str] | None = None
    ) -> dict[str, list[HandInEvent]]:
        """Every hand-in event under each assignment named, in stored order, in one read.

        Read as her work reports are: with no names given, the whole table,
        and the names bound as one value. An assignment she has said nothing
        about has no entry.
        """
        wanted = None if assignment_ids is None else set(assignment_ids)
        if wanted is not None and not wanted:
            return {}
        with self._lock:
            if wanted is None:
                rows = self._connection.execute(EVERY_HAND_IN_EVENT).fetchall()
            else:
                rows = self._connection.execute(
                    HAND_IN_EVENTS_NAMED, (json.dumps(sorted(wanted)),)
                ).fetchall()
        chains: dict[str, list[HandInEvent]] = {}
        for row in rows:
            chains.setdefault(str(row[1]), []).append(hand_in_event_from(row))
        return chains

    def homework_readings(self, assignment_ids: Iterable[str]) -> HomeworkReadings:
        """The homework named, by ID, with only its class name, title and due date, in the
        record's order: due date, class name, title, undated last. One read, as
        ``_rows_by_assignment`` makes; a row whose values can't be decoded is named apart and
        logged by its ID and the kind of fault, and a failed read of the file raises."""
        wanted = list(dict.fromkeys(assignment_ids))
        if not wanted:
            return HomeworkReadings((), frozenset())
        with self._lock:
            kept = self._connection.text_factory
            self._connection.text_factory = HeldText
            try:
                rows = self._connection.execute(
                    HOMEWORK_NAMED, (json.dumps(sorted(wanted)),)
                ).fetchall()
            finally:
                self._connection.text_factory = kept
        readable: list[ListedHomework] = []
        unreadable: set[str] = set()
        for row in rows:
            name = held_name(row[0])
            try:
                readable.append(listed_homework_from(decoded_row(row)))
            except (ValueError, TypeError) as fault:
                logger.warning(
                    "the homework record of %s cannot be read (%s)", name, type(fault).__name__
                )
                unreadable.add(name)
        return HomeworkReadings(tuple(readable), frozenset(unreadable))

    def hand_in_readings(self, assignment_ids: Iterable[str]) -> HandInReadings:
        """What stands about turning each assignment named in, for a page: the readings that
        can be made, and the assignments whose record cannot be read.

        One read for every assignment named, as ``_rows_by_assignment`` makes.
        The rows are then taken one assignment at a time: a row that cannot
        be decoded, a state that is none of the four, a day that is no day,
        words past the limit, text that is not UTF-8, makes that whole
        assignment unreadable, and so does a chain that does not hold
        together. Such an assignment is named apart and never read from what
        is left of it, the rest read as usual, and one with no rows has a
        reading that says nothing. Nothing is repaired, and a failed read of
        the file is raised, never turned into an empty answer. What is logged
        names the assignment and the kind of fault, never her words. The
        writers do not come through here: they read one chain strictly,
        inside their own transaction.
        """
        wanted = list(dict.fromkeys(assignment_ids))
        if not wanted:
            return HandInReadings({}, frozenset())
        grouped = self._rows_by_assignment(HAND_IN_EVENTS_NAMED, wanted)
        readable: dict[str, HandInProjection] = {}
        unreadable: set[str] = set()
        for assignment_id in wanted:
            try:
                chain = [hand_in_event_from(decoded_row(row)) for row in grouped[assignment_id]]
                readable[assignment_id] = project(assignment_id, chain)
            except (ValueError, TypeError) as fault:
                logger.warning(
                    "the hand-in record of %s cannot be read (%s)",
                    assignment_id,
                    type(fault).__name__,
                )
                unreadable.add(assignment_id)
        return HandInReadings(readable, frozenset(unreadable))

    def record_hand_in(
        self,
        assignment_id: str,
        state: HandInState,
        next_action: str | None,
        note: str | None,
        *,
        expected_head: str | None,
        now: datetime,
        today: date,
        only_over: HandInState | None = None,
        offered_over: frozenset[HandInState | None] | None = None,
    ) -> HandInSaved | HandInAlreadySaved | HandInConflict | HandInNotOffered:
        """Keep what she says about turning an assignment in, once, as of now.

        The order is her work report's. The words are made what is kept
        first, a next action only with still to turn in and dropped with any
        other state, and words the record will not keep are ``TextRefused``
        with nothing read or written. Then, under the store's lock and one
        transaction that reserves the writer before it reads: the assignment
        must be on record; an event the form names must be one of this
        assignment's, or ``UnknownHandIn``; the assignment's whole chain is
        read and must hold together, since a head that looks whole proves
        nothing about what is behind it; the same state, action, and note as
        what stands is already saved, whatever head the page held, a response
        lost on the way included; otherwise the head the page showed must be
        the head now, a blank one meaning no event at all, or nothing is
        written and the head as read here is handed back; otherwise the
        report is appended. Her work reports are not read and not touched.

        ``only_over`` is for a page that offers this save over one state and no
        other, as her To turn in list offers turned in only over still to turn
        in. It is checked last, in this same transaction, when the save would
        otherwise be written: the head is the one the form named, and unless
        that state stands, a blank head included, no such page made the form
        and nothing is written. A save already standing and a head that moved
        on are answered as they always are, before it. ``offered_over`` is the same
        check over a set of states, ``None`` among them for no report standing, as the
        card's I turned it in is offered while she has said nothing, is not sure, or has
        something still to turn in. A page passes one of the two, never both.

        A chain that does not hold is ``BrokenChain``, raised as
        ``CouldNotSave`` like any other refused write: nothing is called
        already saved, stale, or new on it, nothing is written, and nothing
        in it is repaired.

        A save says nothing about a calendar cue, so a cue is no part of the
        comparison and a save never removes one by saying nothing: an edit
        that stays in still to turn in carries the standing cue along, and
        any other state keeps none, as that state never does.
        """
        if only_over is not None and offered_over is not None:
            msg = "a save is offered over one state or over a set of them, never both"
            raise TypeError(msg)
        next_action = (
            single_line(next_action, NEXT_ACTION_MAX_LENGTH) if state == NEEDS_HAND_IN else None
        )
        note = multiline(note, HAND_IN_NOTE_MAX_LENGTH)
        try:
            with self._lock, self._writing():
                self._require_assignment_locked(assignment_id)
                if expected_head is not None:
                    self._require_hand_in_locked(assignment_id, expected_head)
                reading = self._hand_in_reading_locked(assignment_id)
                head = reading.head
                standing = (reading.state, reading.next_action, reading.note)
                if head is not None and standing == (state, next_action, note):
                    return HandInAlreadySaved(head)
                if reading.head_id != expected_head:
                    return HandInConflict(head)
                if only_over is not None and (head is None or reading.state != only_over):
                    return HandInNotOffered(head)
                if offered_over is not None and reading.state not in offered_over:
                    return HandInNotOffered(head)
                stays = reading.source is not None and reading.state == state == NEEDS_HAND_IN
                report = HandInEvent(
                    event_id=new_hand_in_id(),
                    assignment_id=assignment_id,
                    operation=REPORT,
                    state=state,
                    next_action=next_action,
                    note=note,
                    cue_at_utc=reading.words[3] if stays else None,
                    reported_at=now,
                    reported_on=today,
                    previous_event_id=reading.head_id,
                )
                return HandInSaved(self._append_hand_in_locked(report, reading))
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            refused = error
        raise CouldNotSave(assignment_id, refused) from kept_cause(refused)

    def undo_hand_in(
        self,
        assignment_id: str,
        event_id: str,
        *,
        now: datetime,
        today: date,
        only_over: HandInState | None = None,
    ) -> HandInUndone | HandInConflict | HandInNotOffered:
        """Take back her current hand-in report, restoring what stood before it.

        The event the button names must be one of this assignment's, or
        ``UnknownHandIn``, and the whole chain must hold together before
        anything is decided on it, or ``CouldNotSave``. Only the head can be
        undone, and only when it is a report; any other event of hers finds
        the chain moved on, and a repeat is refused like any other, with the
        head as this transaction read it, which is how a page tells an event
        already taken back from a change. What is restored is what the chain
        says stood before the head, worked out from the events before it,
        never looked up by a link alone and never taken from the page.

        ``only_over`` is for a page that offers Undo beside one kind of report,
        as her To turn in list does beside her report that it was turned in.
        The head may be hers to take back and still not that page's: when the
        report named is the head and says another state, nothing is written,
        decided in this same transaction.
        """
        try:
            with self._lock, self._writing():
                self._require_assignment_locked(assignment_id)
                self._require_hand_in_locked(assignment_id, event_id)
                reading = self._hand_in_reading_locked(assignment_id)
                head = reading.head
                if head is None or head.event_id != event_id or head.operation != REPORT:
                    return HandInConflict(head)
                if only_over is not None and head.state != only_over:
                    return HandInNotOffered(head)
                restored_state, restored_action, restored_note, restored_cue = (
                    reading.words_before_head
                )
                undo = HandInEvent(
                    event_id=new_hand_in_id(),
                    assignment_id=assignment_id,
                    operation=UNDO,
                    state=restored_state,
                    next_action=restored_action,
                    note=restored_note,
                    cue_at_utc=restored_cue,
                    reported_at=now,
                    reported_on=today,
                    previous_event_id=head.event_id,
                    undone_event_id=head.event_id,
                )
                return HandInUndone(self._append_hand_in_locked(undo, reading))
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            refused = error
        raise CouldNotSave(assignment_id, refused) from kept_cause(refused)

    def _require_hand_in_locked(self, assignment_id: str, event_id: str) -> None:
        """Refuse a name that is not one of this assignment's hand-in events."""
        named = self._hand_in_event_locked(event_id) if event_id else None
        if named is None or named.assignment_id != assignment_id:
            raise UnknownHandIn(event_id)

    def _hand_in_reading_locked(self, assignment_id: str) -> HandInProjection:
        """One assignment's whole chain, read through this connection and held to the
        chain's rules, or ``BrokenChain``. For use inside the transaction that writes."""
        rows = self._connection.execute(HAND_IN_CHAIN, (assignment_id,)).fetchall()
        return project(assignment_id, [hand_in_event_from(row) for row in rows])

    def _hand_in_head_locked(self, assignment_id: str) -> HandInEvent | None:
        row = self._connection.execute(HAND_IN_HEAD, (assignment_id,)).fetchone()
        return None if row is None else hand_in_event_from(row)

    def _hand_in_event_locked(self, event_id: str) -> HandInEvent | None:
        row = self._connection.execute(HAND_IN_EVENT_NAMED, (event_id,)).fetchone()
        return None if row is None else hand_in_event_from(row)

    def _append_hand_in_locked(
        self, event: HandInEvent, reading: HandInProjection | None = None
    ) -> HandInEvent:
        """Append one hand-in event, held to the chain's rules together with its history.

        The assignment must be on record. The history the event joins is
        ``reading`` when the caller has read it in this transaction, and is
        read here otherwise; the event is then read as the next of that
        chain, by the same pass every reader uses, so it follows the head,
        an undo takes back the report just before it and carries what stood
        before that, and the history behind it holds too. Whatever calls
        this, a save, an undo, or a seed, is held to the same, and a write
        that fails here leaves nothing, the transaction rolling it back. The
        event comes back with the place the file gave it.
        """
        self._require_assignment_locked(event.assignment_id)
        joined = reading or self._hand_in_reading_locked(event.assignment_id)
        project(event.assignment_id, [*(row.event for row in joined.history), event])
        self._connection.execute(
            """
            INSERT INTO hand_in_events (
                event_id, assignment_id, operation, state, next_action, note, cue_at_utc,
                reported_at_utc, reported_on, previous_event_id, undone_event_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.assignment_id,
                event.operation,
                event.state,
                event.next_action,
                event.note,
                None if event.cue_at_utc is None else event.cue_at_utc.isoformat(),
                event.reported_at.isoformat(),
                event.reported_on.isoformat(),
                event.previous_event_id,
                event.undone_event_id,
            ),
        )
        return self._confirm_hand_in_head_locked(event)

    def _confirm_hand_in_head_locked(self, event: HandInEvent) -> HandInEvent:
        """Read the head back: the event just written, or the write is refused whole."""
        head = self._hand_in_head_locked(event.assignment_id)
        if head is None or head.event_id != event.event_id:
            msg = (
                f"the hand-in chain of {event.assignment_id!r} forked while writing "
                f"{event.event_id!r}"
            )
            raise RuntimeError(msg)
        return head

    def mark_checked(
        self,
        assignment_id: str,
        basis: str,
        note: str | None,
        *,
        expected_check: str | None,
        basis_now: Callable[[], str | None],
        now: datetime,
        today: date,
    ) -> Checked | AlreadyChecked | CheckConflict:
        """Record that a parent checked the discrepancy on an assignment with her, once, as of now.

        Under the store's lock and one transaction that reserves the writer
        before it reads, in this order. Checks or her updates with one that
        cannot be decoded are refused whole, as ``CouldNotSave``, since the
        basis rests on her updates. A check the form
        names must be one of this assignment's events, or the form proves
        nothing and is refused, ``UnknownCheck``. Then the basis the page was made against
        is compared with ``basis_now``, worked out inside the transaction
        from her events and the school's reports as they stand, and with
        the last check event. The same check standing already, that basis,
        the basis now, and that note, is already made, and nothing is
        written. A check standing with any other note is another parent's:
        a conflict, so the words typed are never dropped for a check that
        says something else. Otherwise the basis must be the one now and
        the check the page showed must be the head now, or what the page
        rested on moved since and nothing is written. Otherwise the check
        is appended. A write the file refuses is rolled back whole and
        raised as ``CouldNotSave``. The note is normalized here, so a
        repeat is a repeat whatever its line endings, and one past the
        limit is ``NoteTooLong``, with nothing read or written. Nothing
        here writes her events or the school's reports.
        """
        note = normalize_note(note)
        if note is not None and len(note) > NOTE_MAX_LENGTH:
            raise NoteTooLong(len(note))
        try:
            with self._lock, self._writing():
                self._require_assignment_locked(assignment_id)
                self._require_readable_checks_locked(assignment_id)
                self._require_readable_reports_locked(assignment_id)
                if expected_check is not None:
                    self._require_check_locked(assignment_id, expected_check)
                head = self._check_head_locked(assignment_id)
                current = basis_now()
                stands = (
                    head
                    if head is not None and head.operation == CHECKED and head.basis == current
                    else None
                )
                if stands is not None and basis == current and stands.note == note:
                    return AlreadyChecked(stands)
                head_id = None if head is None else head.check_id
                if stands is not None or current != basis or head_id != expected_check:
                    return CheckConflict(head)
                check = FamilyCheck(
                    check_id=new_check_id(),
                    assignment_id=assignment_id,
                    operation=CHECKED,
                    basis=basis,
                    note=note,
                    checked_at=now,
                    checked_on=today,
                    previous_check_id=head_id,
                )
                self._append_family_check_locked(check)
                return Checked(check)
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            refused = error
        raise CouldNotSave(assignment_id, refused, what="the check") from kept_cause(refused)

    def check_again(
        self,
        assignment_id: str,
        check_id: str,
        *,
        expected_basis: str | None,
        basis_now: Callable[[], str | None],
        now: datetime,
        today: date,
    ) -> Reopened | CheckConflict:
        """Reopen the family's check on an assignment, and nothing else.

        Checks or her updates with one that cannot be decoded are refused
        whole, as ``CouldNotSave``. The check the button names must be one of this
        assignment's events, or it is refused, ``UnknownCheck``. Only the
        head can be reopened,
        and only when it marks the row checked: a button that names any
        other event finds the record moved on. The facts are held to the
        page as well: ``expected_basis`` is the basis the page showed, none
        when it showed nothing to check, and it must be ``basis_now``,
        worked out inside the transaction, or her update or the school's
        report moved since the page was made and nothing is written. What
        is compared is the page's basis, never the basis of the check
        reopened, so a check made against facts that have moved can still
        be reopened from a page that shows them as they are. The reopening
        carries the basis of the check it reopens, and that check stays in
        the record. A refused write is rolled back whole and raised as
        ``CouldNotSave``.
        """
        try:
            with self._lock, self._writing():
                self._require_assignment_locked(assignment_id)
                self._require_readable_checks_locked(assignment_id)
                self._require_readable_reports_locked(assignment_id)
                self._require_check_locked(assignment_id, check_id)
                head = self._check_head_locked(assignment_id)
                current = basis_now()
                if (
                    head is None
                    or head.check_id != check_id
                    or head.operation != CHECKED
                    or current != expected_basis
                ):
                    return CheckConflict(head)
                reopened = FamilyCheck(
                    check_id=new_check_id(),
                    assignment_id=assignment_id,
                    operation=REOPENED,
                    basis=head.basis,
                    checked_at=now,
                    checked_on=today,
                    previous_check_id=head.check_id,
                )
                self._append_family_check_locked(reopened)
                return Reopened(reopened)
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            refused = error
        raise CouldNotSave(assignment_id, refused, what="the check") from kept_cause(refused)

    def _require_readable_checks_locked(self, assignment_id: str) -> None:
        """Refuse a write onto the family's checks while any of them cannot be decoded, held
        to the same as her chain by ``_require_readable_reports_locked``."""
        self.family_checks(assignment_id)

    def _require_check_locked(self, assignment_id: str, check_id: str) -> None:
        """Refuse a name that is not one of this assignment's check events."""
        named = self._check_locked(check_id) if check_id else None
        if named is None or named.assignment_id != assignment_id:
            raise UnknownCheck(check_id)

    def _check_head_locked(self, assignment_id: str) -> FamilyCheck | None:
        row = self._connection.execute(
            """
            SELECT check_id, assignment_id, operation, basis, note, checked_at, checked_on,
                previous_check_id
            FROM family_checks
            WHERE assignment_id = ? ORDER BY rowid DESC LIMIT 1
            """,
            (assignment_id,),
        ).fetchone()
        return None if row is None else family_check_from(row)

    def _check_locked(self, check_id: str) -> FamilyCheck | None:
        row = self._connection.execute(
            """
            SELECT check_id, assignment_id, operation, basis, note, checked_at, checked_on,
                previous_check_id
            FROM family_checks
            WHERE check_id = ?
            """,
            (check_id,),
        ).fetchone()
        return None if row is None else family_check_from(row)

    def _append_family_check_locked(self, check: FamilyCheck) -> None:
        """Append one check event after the head, checking the chain as it is written.

        The event's predecessor must be the head now. A reopening must
        follow a check that marks the row checked and carry its basis. A
        chain that would fork is refused, so a write that gets this far and
        still fails leaves nothing, the transaction rolling the event back
        with it.
        """
        self._require_assignment_locked(check.assignment_id)
        head = self._check_head_locked(check.assignment_id)
        head_id = None if head is None else head.check_id
        if check.previous_check_id != head_id:
            msg = (
                f"check {check.check_id!r} does not follow the last check on "
                f"{check.assignment_id!r}"
            )
            raise ValueError(msg)
        if check.operation == REOPENED and (
            head is None or head.operation != CHECKED or head.basis != check.basis
        ):
            msg = (
                f"reopening {check.check_id!r} does not reopen a check standing on "
                f"{check.assignment_id!r}"
            )
            raise ValueError(msg)
        self._connection.execute(
            """
            INSERT INTO family_checks (
                check_id, assignment_id, operation, basis, note, checked_at, checked_on,
                previous_check_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                check.check_id,
                check.assignment_id,
                check.operation,
                check.basis,
                check.note,
                check.checked_at.isoformat(),
                check.checked_on.isoformat(),
                check.previous_check_id,
            ),
        )
        written = self._check_head_locked(check.assignment_id)
        if written is None or written.check_id != check.check_id:
            msg = f"the checks on {check.assignment_id!r} forked while writing {check.check_id!r}"
            raise RuntimeError(msg)

    def latest_status_reports(self) -> dict[str, StatusReport]:
        """The latest report per assignment, by the day reported and then the order kept."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT assignment_id, status, channel, reported_on, dated_by, observed_at,
                       source_date_text
                FROM status_reports
                ORDER BY reported_on, rowid
                """
            ).fetchall()
        return {str(row[0]): report_from(row[1:]) for row in rows}

    def _upsert_assignments_locked(
        self, assignments: Iterable[Assignment], *, initial: bool = False
    ) -> None:
        """Write each row, over the row with its id when there is one. A note or origins
        the new row lacks leave the saved ones standing: a row written without them, a
        set read from a file among them, never erases what a parent or a paste put there.
        ``set_due_source`` is how a due date's source is taken off the record.

        A school note, by the ``note_by`` rule, is never written to the note field. It
        is kept as the school's instruction, by the store's rule, which refuses the
        whole write when a new text needs a choice, or by the startup rule when a blank
        file is seeded (``initial``). The row keeps whatever note of hers or a parent's
        it had, with its mark.
        """
        for given in assignments:
            assignment = given
            instruction: tuple[str, object] | None = None
            self._take_back_due_answers_locked(given.assignment_id, given.due_date)
            if school_note(given.note, given.origins):
                origins = dict(given.origins)
                mark = origins.pop("note", None)
                instruction = (cast(str, given.note), mark)
                saved = self._connection.execute(
                    "SELECT note, origins FROM assignments WHERE assignment_id = ?",
                    (given.assignment_id,),
                ).fetchone()
                if saved is not None and saved[0] is not None and saved[1] is not None:
                    try:
                        held = json.loads(str(saved[1]))
                    except ValueError:
                        held = {}
                    held_mark = held.get("note") if isinstance(held, dict) else None
                    # A mark that is not text is read as none, as origins that cannot be
                    # read are.
                    if type(held_mark) is str and held_mark in AUTHORED_MARKS:
                        origins["note"] = SourceChannel(held_mark)
                assignment = given.model_copy(update={"note": None, "origins": origins})
            self._connection.execute(
                """
                INSERT INTO assignments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(assignment_id) DO UPDATE SET
                    course=excluded.course,
                    title=excluded.title,
                    due_date=excluded.due_date,
                    dependencies=excluded.dependencies,
                    reported_submission_status=excluded.reported_submission_status,
                    assigned_on=excluded.assigned_on,
                    kind=excluded.kind,
                    note=COALESCE(excluded.note, assignments.note),
                    origins=COALESCE(excluded.origins, assignments.origins)
                """,
                (
                    assignment.assignment_id,
                    assignment.course,
                    assignment.title,
                    None if assignment.due_date is None else assignment.due_date.isoformat(),
                    ",".join(assignment.dependencies),
                    assignment.reported_submission_status,
                    None if assignment.assigned_on is None else assignment.assigned_on.isoformat(),
                    assignment.kind.value,
                    assignment.note,
                    json.dumps(
                        {field: channel.value for field, channel in assignment.origins.items()}
                    )
                    if assignment.origins
                    else None,
                ),
            )
            if instruction is not None:
                self._keep_note_as_instruction_locked(
                    given.assignment_id, instruction[0], instruction[1], initial=initial
                )

    def _take_back_due_answers_locked(self, assignment_id: str, due: date | None) -> None:
        """Where a write moves a saved assignment's due date, delete each screenshot review's
        due-date answer for that assignment, in the write's own transaction: it was chosen
        beside the date that moves, so the review asks again, also where the date moves back
        before the review is opened. One clearing is counted in every open review, whether or
        not it holds an answer, since a page of it may show one no press has kept. No review's
        version or revision is raised."""
        saved = self._connection.execute(
            "SELECT due_date FROM assignments WHERE assignment_id = ?", (assignment_id,)
        ).fetchone()
        if saved is None or saved[0] == (None if due is None else due.isoformat()):
            return
        if not self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'import_draft_answers'"
        ).fetchone():
            # The reviews' store makes its tables when it is first opened on the file.
            return
        # A subject's start, as ``subject_for`` writes it: the destination, then its cards.
        starts = json.dumps([["id", assignment_id]], separators=(",", ":"))[:-1] + ","
        self._connection.execute(
            "DELETE FROM import_draft_answers WHERE kind = 'due' "
            "AND substr(subject, 1, length(?)) = ?",
            (starts, starts),
        )
        self._connection.execute(
            "INSERT INTO import_draft_answers (draft_id, kind, subject, value, digest) "
            "SELECT draft_id, 'cleared', ?, '1', '' FROM import_drafts "
            "WHERE closed_at IS NULL AND kind = 'homework_screenshot' "
            "ON CONFLICT (draft_id, kind, subject) DO UPDATE SET "
            "value = CAST(value AS INTEGER) + 1",
            (json.dumps(["id", assignment_id], separators=(",", ":")),),
        )

    def is_empty(self) -> bool:
        """Whether nothing is on record yet: no assignment, and no claim about one."""
        with self._lock:
            row = self._connection.execute(
                "SELECT (SELECT COUNT(*) FROM assignments) + (SELECT COUNT(*) FROM date_claims)"
            ).fetchone()
        return int(row[0]) == 0

    def record_claims(self, assignment_id: str, records: Iterable[SourceRecord]) -> None:
        """Keep each channel's claim about one assignment's due date, as made, all or none.

        Every claim is kept, the same value said again at another time
        included: the table is the history of what each channel said and
        when. Not making a claim twice is the import's job, before it writes.
        """
        with self._lock:
            self._refuse_unowned()
            with self._counted(), self._connection:
                self._record_claims_locked(assignment_id, records)

    def _record_claims_locked(self, assignment_id: str, records: Iterable[SourceRecord]) -> None:
        self._connection.executemany(
            INSERT_DATE_CLAIM,
            [
                (
                    assignment_id,
                    record.channel.value,
                    record.asserted_value,
                    record.observed_at.isoformat(),
                    record.confidence,
                    record.seen_in,
                )
                for record in records
            ],
        )

    def _record_capture_claim_locked(
        self,
        assignment_id: str,
        record: SourceRecord,
        *,
        capture_id: str,
        capture_revision: int,
    ) -> None:
        """Keep a claim made from a homework note, named by the note and its revision,
        inside the caller's transaction. The same one again adds nothing. The confidence it
        carries is the one a family entry carries, there because the column needs a value:
        it is no confidence of hers, scores nothing about her, is shown nowhere, and
        settles no disagreement."""
        self._connection.execute(
            INSERT_CAPTURE_DATE_CLAIM,
            (
                assignment_id,
                record.channel.value,
                record.asserted_value,
                record.observed_at.isoformat(),
                record.confidence,
                record.seen_in,
                capture_id_from(capture_id),
                held_count(capture_revision, "capture_revision"),
            ),
        )

    def deadline_records(self, assignment_id: str) -> list[SourceRecord]:
        """Every channel's claim about one assignment's due date that counts, in the order
        made, or ``UnreadableClaim`` when a claim about it cannot be read.

        An empty list is a valid answer and means nothing corroborates the
        date; it is not an error. A caller that would rather read around a
        damaged row and say so reads ``read_claims``.
        """
        read = self.read_claims([assignment_id])
        if read.unreadable:
            raise UnreadableClaim(assignment_id)
        return read.records.get(assignment_id, [])

    def read_claims(self, assignment_ids: Iterable[str] | None = None) -> "ClaimReadings":
        """The claims that count about each assignment named, or about all with none named,
        in one read, with the assignments among them that have a claim that cannot be read.

        Each row is held to the rules the history is read by: whether a claim
        counts is 0 or 1 and nothing else, a claim that does not count is a
        note's and was withdrawn at some moment, and a claim that counts was
        withdrawn at none. A row that fails them, or that cannot be read in
        any other column, is no claim that counts and no claim that was
        withdrawn: it is read around, logged, and its assignment is named, so
        a page can say its claims cannot be read and nothing reads a damaged
        row as evidence or as the absence of it. The names are bound as one
        value, whatever their number, and asked about none the store runs no
        statement.
        """
        wanted = None if assignment_ids is None else set(assignment_ids)
        if wanted is not None and not wanted:
            return ClaimReadings({}, frozenset())
        with self._lock:
            if wanted is None:
                rows = self._connection.execute(EVERY_DATE_CLAIM).fetchall()
            else:
                rows = self._connection.execute(
                    DATE_CLAIMS_NAMED, (json.dumps(sorted(wanted)),)
                ).fetchall()
        records: dict[str, list[SourceRecord]] = {}
        unreadable: set[str] = set()
        for row in rows:
            name = str(row[0])
            try:
                held = claim_on_record_from(name, row[1:])
            except UnreadableClaim:
                logger.warning("a claim about the due date of %s cannot be read", name)
                unreadable.add(name)
                continue
            if held.active:
                records.setdefault(name, []).append(held.record)
        return ClaimReadings(records, frozenset(unreadable))

    @contextmanager
    def comparing_and_writing(self) -> Iterator[None]:
        """Hold the store and reserve the file's writer before anything is read, for a
        caller that compares what it has with the record and then writes. The process lock
        keeps this process's other callers out; the reserved writer keeps another
        connection's write from landing between the comparison and the write. Committed
        when the block succeeds, rolled back when it fails."""
        with self._lock, self._writing():
            yield

    def promotion_candidates(
        self, details: CaptureDetails, *, among: Iterable["Assignment"] | None = None
    ) -> list["Assignment"]:
        """Homework on record with the class and title these details give: every one of
        them, whatever its day, by the rule the school's paste pairs by. With no class or no
        title there is nothing to pair, and no identity is made up from her words."""
        if details.course is None or details.title is None:
            return []
        wanted = pair(details.course, details.title)
        rows = self.all_assignments() if among is None else among
        return sorted(
            (item for item in rows if pair(item.course, item.title) == wanted),
            key=lambda item: item.assignment_id,
        )

    def promote_capture(
        self,
        capture_id: str,
        details: CaptureDetails,
        *,
        expected_revision: int,
        basis: str,
        choice: PromotionChoice,
        target: str | None = None,
        candidates: Callable[[CaptureDetails, Sequence["Assignment"]], Sequence[CandidateLike]],
        authored_by: Author,
        channel: SourceChannel,
        now: datetime,
        today: date,
    ) -> (
        CapturePromoted
        | CaptureAlreadyPromoted
        | CaptureConflict
        | DetailsMissing
        | ChoiceNeeded
        | CandidatesChanged
    ):
        """Add a note to homework: as an assignment of its own, or joined to one on record.

        One transaction that reserves the writer before it reads. The note's
        line of changes is checked first. For a note already in homework the
        press is compared with the one that was accepted, as its event keeps
        it: the same kind of press, choice, assignment, and details are that
        press again, and nothing is written; anything else is refused as a
        conflict, since the assignment's id is the note's whatever a press
        holds and proves nothing about it. The note as it has since become is
        no part of that comparison. Otherwise the page's revision must be the note's,
        the note must not be put away, and it must have a class, a title, and
        a kind. Then the homework of that class and title is read here, as a
        person is shown it, and its fingerprint must be the one the page sent:
        homework that arrived, left, or changed in anything shown since is put
        to the person again, so no twin is made because another connection
        won a race, and an old page that showed no candidate is checked the
        same way. ``candidates`` is that reading, ``blossom.candidates.reader``
        of this store: what she and the school currently say is worked out by
        a module that reads this one, so it is handed in, and it is called
        here, inside the transaction, through this store's connection.

        With no candidate the choice is ``new``. With any, it is ``same``,
        naming one of them, or ``separate``. ``same`` joins the note to that
        assignment and changes nothing about it: a day the note gives is one
        more claim beside the school's. ``new`` and ``separate`` make the
        note's own assignment, named from the note's id, its record marked
        with the way in this press came through and each field with whoever
        supplied it. The assignment, the claim, the note's link, and the event
        with the choice are one commit. No report of the school's is made.
        """
        name = capture_id_from(capture_id)
        try:
            with self._lock, self._writing():
                standing = self._required_capture_locked(name)
                reading = self._validated_capture_history_locked(standing)
                own = derived_assignment_id(name)
                if standing.assignment_id is not None:
                    asked = target if choice == "same" else own
                    if asked == standing.assignment_id and same_press(
                        reading.accepted, details, choice, asked
                    ):
                        return CaptureAlreadyPromoted(
                            standing, reading.head, standing.assignment_id
                        )
                    return CaptureConflict(standing)
                if standing.revision != expected_revision or standing.archived:
                    return CaptureConflict(standing)
                needed = (*details.missing, *(("kind",) if details.kind is None else ()))
                if needed:
                    return DetailsMissing(standing, needed)
                rows = self.all_assignments()
                shown = tuple(candidates(details, rows))
                if candidate_basis(shown) != basis:
                    return CandidatesChanged(standing, shown)
                named = tuple(item.assignment_id for item in shown)
                fits = (
                    (choice == "new" and not shown)
                    or (choice == "separate" and bool(shown))
                    or (choice == "same" and target in named)
                )
                if not fits:
                    return ChoiceNeeded(standing, shown)
                joined = target if choice == "same" and target is not None else own
                source = FieldSource(authored_by=authored_by, channel=channel)
                note = with_details(standing, details, source, assignment_id=joined)
                if choice != "same":
                    if any(item.assignment_id == own for item in rows):
                        msg = f"the assignment {own!r} is on record and its note says it is not"
                        raise RuntimeError(msg)
                    self._upsert_assignments_locked([assignment_from_note(note, channel)])
                changed = self._change_locked(
                    standing,
                    note,
                    LINK if choice == "same" else PROMOTE,
                    authored_by,
                    reading,
                    now=now,
                    today=today,
                    decision=CandidateDecision(choice=choice, candidates=named, basis=basis),
                )
                if note.due_date is not None:
                    self._record_capture_claim_locked(
                        joined,
                        SourceRecord(
                            channel=note.attribution["due_date"].channel,
                            asserted_value=note.due_date.isoformat(),
                            observed_at=now,
                            confidence=CAPTURE_CLAIM_CONFIDENCE,
                            seen_in=HOMEWORK_NOTE,
                        ),
                        capture_id=name,
                        capture_revision=changed.capture.revision,
                    )
                return CapturePromoted(changed.capture, changed.event, joined, choice != "same")
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            raise CaptureNotSaved(name, error) from error

    def link_capture(
        self,
        capture_id: str,
        *,
        target: str,
        expected_revision: int,
        basis: str,
        leaving: str | None = None,
        shown: Callable[[Sequence["Assignment"]], Sequence[CandidateLike]],
        authored_by: Author,
        channel: SourceChannel,
        now: datetime,
        today: date,
    ) -> (
        CapturePromoted
        | CaptureAlreadyPromoted
        | CaptureConflict
        | CaptureNotJoined
        | HomeworkGone
        | CandidatesChanged
    ):
        """Join a note to homework found by search, or move a joined note to other homework.

        One transaction that reserves the writer before it reads. The note's
        line of changes is checked first. The press that put the note where it
        is, as its events keep it, is this press again when it names the same
        homework, the same row as shown, the same revision, and the same
        homework left: then nothing is written, whatever the note's words,
        class, or day have become since; an unlink or another link since ends
        that. Otherwise, with ``leaving`` unset the note must wait, and a note
        in homework is a conflict. With ``leaving`` set, the note
        must be joined to that homework by a link, not by an assignment of its
        own, which is not moved this way; the homework shown as the old one
        must be the note's now. Either way the page's revision must be the
        note's and the note must not be put away; a move to the homework the
        note is joined to now is no move, and nothing is written for it.
        Otherwise the homework chosen is read
        here, as a person was shown it, through ``shown``: gone from the
        record, it is said so; changed in anything the row showed, the row as
        it stands is put to the person again. Then, for a move, the note's
        claims on the old homework are withdrawn and the unlink is written;
        then the link, with the choice of that one row and the row as shown,
        and a day the note gives as one more claim beside the school's. The
        note's details are not read for any of this and none is required: the
        homework keeps every field of its own. All of it is one commit, so a
        move that fails leaves the note joined as it was.
        """
        name = capture_id_from(capture_id)
        try:
            with self._lock, self._writing():
                standing = self._required_capture_locked(name)
                reading = self._validated_capture_history_locked(standing)
                press = accepted_search_press(reading.events)
                if (
                    press is not None
                    and standing.assignment_id == target
                    and (press.target, press.basis, press.revision_before, press.left)
                    == (target, basis, expected_revision, leaving)
                ):
                    return CaptureAlreadyPromoted(standing, reading.head, target)
                accepted = reading.accepted
                if leaving is None:
                    if standing.assignment_id is not None:
                        return CaptureConflict(standing)
                else:
                    if accepted is None or accepted.operation != LINK:
                        return CaptureNotJoined(standing)
                    if standing.assignment_id != leaving:
                        return CaptureConflict(standing)
                    if target == leaving:
                        # A move to the homework the note is joined to now is no move:
                        # nothing is withdrawn and nothing is written.
                        return CaptureAlreadyPromoted(standing, reading.head, target)
                if standing.revision != expected_revision or standing.archived:
                    return CaptureConflict(standing)
                item = self.one_assignment(target)
                if item is None:
                    return HomeworkGone(standing, target)
                row = tuple(shown([item]))
                if candidate_basis(row) != basis:
                    return CandidatesChanged(standing, row)
                if leaving is not None:
                    self._connection.execute(
                        WITHDRAW_CAPTURE_CLAIMS, (now.isoformat(), leaving, name)
                    )
                    unlinked = self._change_locked(
                        standing,
                        standing.model_copy(update={"assignment_id": None}),
                        UNLINK,
                        authored_by,
                        reading,
                        now=now,
                        today=today,
                        channel=channel,
                    )
                    standing = unlinked.capture
                    reading = CaptureHistoryReading((*reading.events, unlinked.event))
                note = standing.model_copy(update={"assignment_id": target})
                changed = self._change_locked(
                    standing,
                    note,
                    LINK,
                    authored_by,
                    reading,
                    now=now,
                    today=today,
                    decision=CandidateDecision(
                        choice="found",
                        candidates=(target,),
                        basis=basis,
                        search_press=SearchPress(
                            expected_revision=expected_revision, leaving=leaving
                        ),
                    ),
                    channel=channel,
                )
                if note.due_date is not None:
                    self._record_capture_claim_locked(
                        target,
                        SourceRecord(
                            channel=note.attribution["due_date"].channel,
                            asserted_value=note.due_date.isoformat(),
                            observed_at=now,
                            confidence=CAPTURE_CLAIM_CONFIDENCE,
                            seen_in=HOMEWORK_NOTE,
                        ),
                        capture_id=name,
                        capture_revision=changed.capture.revision,
                    )
                return CapturePromoted(changed.capture, changed.event, target, False)
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            raise CaptureNotSaved(name, error) from error

    def paste_link_standing(
        self, capture_id: str, *, target: str, expected_revision: int
    ) -> Literal["waits", "stands", "changed"]:
        """Where a note offered on a paste review stands against linking it to ``target``:
        ``stands`` when it is joined to that homework already and the homework is on
        record, which a retry finds; ``waits`` when it is at the revision the page showed,
        since every move of a note makes a new revision; ``changed`` otherwise. The note's
        history is checked first, and one that can't be read is ``UnreadableCapture``.
        Read in the caller's transaction, so the save is judged against what it writes."""
        with self._lock:
            standing = self._capture_locked(capture_id_from(capture_id))
            if standing is None:
                return "changed"
            self._validated_capture_history_locked(standing)
            if standing.assignment_id == target:
                return "stands" if self.one_assignment(target) is not None else "changed"
        return "waits" if standing.revision == expected_revision else "changed"

    def link_capture_from_paste(
        self,
        capture_id: str,
        *,
        target: str,
        expected_revision: int,
        basis: str,
        authored_by: Author,
        channel: SourceChannel,
        now: datetime,
        today: date,
    ) -> CapturePromoted | HomeworkGone | CaptureConflict:
        """Link a waiting note to the homework a school paste lands on, inside the paste's
        own write transaction, which found with ``paste_link_standing`` that it waits at
        ``expected_revision``. The homework must be on record, which is ``HomeworkGone``
        otherwise, and have the note's class and title, which is ``CaptureConflict``
        otherwise; neither writes anything. The link keeps the choice of a paste and
        ``basis``, the row as it was linked, and a day the note gives is one more claim
        beside the school's. Her words and details stay as they are. A write the file
        refuses is ``CaptureNotSaved``, and the paste's transaction is rolled back whole."""
        name = capture_id_from(capture_id)
        try:
            with self._lock, self._writing():
                standing = self._required_capture_locked(name)
                reading = self._validated_capture_history_locked(standing)
                if not standing.outstanding or standing.revision != expected_revision:
                    msg = "the note changed since the paste was reviewed"
                    raise RuntimeError(msg)
                item = self.one_assignment(target)
                if item is None:
                    return HomeworkGone(standing, target)
                if (
                    standing.course is None
                    or standing.title is None
                    or pair(standing.course, standing.title) != pair(item.course, item.title)
                ):
                    return CaptureConflict(standing)
                note = standing.model_copy(update={"assignment_id": target})
                changed = self._change_locked(
                    standing,
                    note,
                    LINK,
                    authored_by,
                    reading,
                    now=now,
                    today=today,
                    decision=CandidateDecision(choice="paste", candidates=(target,), basis=basis),
                    channel=channel,
                )
                if note.due_date is not None:
                    self._record_capture_claim_locked(
                        target,
                        SourceRecord(
                            channel=note.attribution["due_date"].channel,
                            asserted_value=note.due_date.isoformat(),
                            observed_at=now,
                            confidence=CAPTURE_CLAIM_CONFIDENCE,
                            seen_in=HOMEWORK_NOTE,
                        ),
                        capture_id=name,
                        capture_revision=changed.capture.revision,
                    )
                return CapturePromoted(changed.capture, changed.event, target, False)
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            raise CaptureNotSaved(name, error) from error

    def unlink_capture(
        self,
        capture_id: str,
        *,
        expected_revision: int,
        leaving: str,
        authored_by: Author,
        channel: SourceChannel,
        now: datetime,
        today: date,
    ) -> CaptureUnlinked | CaptureAlreadyUnlinked | CaptureConflict | CaptureNotJoined:
        """Unlink a note from homework it was joined to, so it waits again.

        One transaction that reserves the writer before it reads. The note
        must be joined by a link, not by an assignment of its own, which is
        not unlinked; the homework shown must be the note's now, the page's
        revision the note's, and the note not put away. A note that waits
        whose line ends with this very unlink is that press again, and nothing
        is written. The note's claims on that homework are withdrawn, which
        keeps them as history with the moment; the school's claims, another
        note's, and every field, report, and check of the homework are as they
        were, and so are the note's own details. The unlink is one event, and
        the history keeps the link before it.
        """
        name = capture_id_from(capture_id)
        try:
            with self._lock, self._writing():
                standing = self._required_capture_locked(name)
                reading = self._validated_capture_history_locked(standing)
                accepted = reading.accepted
                if standing.assignment_id is None:
                    head = reading.head
                    if (
                        head.operation == UNLINK
                        and head.before is not None
                        and head.before.assignment_id == leaving
                        and head.revision == expected_revision + 1
                    ):
                        return CaptureAlreadyUnlinked(standing, head, leaving)
                    return CaptureNotJoined(standing)
                if accepted is None or accepted.operation != LINK:
                    return CaptureNotJoined(standing)
                if (
                    standing.assignment_id != leaving
                    or standing.revision != expected_revision
                    or standing.archived
                ):
                    return CaptureConflict(standing)
                self._connection.execute(WITHDRAW_CAPTURE_CLAIMS, (now.isoformat(), leaving, name))
                changed = self._change_locked(
                    standing,
                    standing.model_copy(update={"assignment_id": None}),
                    UNLINK,
                    authored_by,
                    reading,
                    now=now,
                    today=today,
                    channel=channel,
                )
                return CaptureUnlinked(changed.capture, changed.event, leaving)
        except (sqlite3.Error, RuntimeError, ValueError) as error:
            raise CaptureNotSaved(name, error) from error

    def claim_history(self, assignment_id: str) -> list["ClaimOnRecord"]:
        """Every claim ever made about one assignment's due date, in the order made, with
        the note it came from when it came from one and whether it still counts. This is
        what an assignment's details read; nothing a plan is made from reads it."""
        with self._lock:
            rows = self._connection.execute(CLAIM_HISTORY, (assignment_id,)).fetchall()
        return [claim_on_record_from(assignment_id, row) for row in rows]

    def deadline_records_by_assignment(
        self, assignment_ids: Iterable[str] | None = None
    ) -> dict[str, list[SourceRecord]]:
        """Every channel's claims under each assignment named, in the order made, in one read.

        Read as her chains are: with no names given, the whole table, and
        the names bound as one value. An assignment nothing was claimed about
        has no entry, which says what an empty list says from the single read.
        A claim that cannot be read is ``UnreadableClaim``; ``read_claims``
        is the reading that names such an assignment and goes on.
        """
        read = self.read_claims(assignment_ids)
        if read.unreadable:
            raise UnreadableClaim(sorted(read.unreadable)[0])
        return read.records

    def due_between(self, start: date, end: date) -> list[Assignment]:
        """Return assignments due in ``[start, end]``, ordered by date then course.

        An assignment with no due date is not between any two dates and is not
        returned here; ``undated`` is the other half of the week.
        """
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT assignment_id, course, title, due_date, dependencies,
                       reported_submission_status, assigned_on, kind, note, origins
                FROM assignments
                WHERE due_date BETWEEN ? AND ?
                ORDER BY due_date, course, title
                """,
                (start.isoformat(), end.isoformat()),
            ).fetchall()
        return [assignment_from(row) for row in rows]

    def week_from(self, start: date) -> list[Assignment]:
        """The week by the record alone: dated work in the window, then undated work.

        Served by ``lookup``. The page and the plan graph read the week through
        ``read_week`` in ``blossom/noticing.py`` instead, which selects the same
        window after the sources have been read, so a date a source gives can
        put an item in the week that the record leaves out.
        """
        return [*self.due_between(start, start + DUE_THIS_WEEK_SPAN), *self.undated()]

    def all_assignments(self) -> list[Assignment]:
        """Every assignment on record, dated work by date then course, undated work last."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT assignment_id, course, title, due_date, dependencies,
                       reported_submission_status, assigned_on, kind, note, origins
                FROM assignments
                ORDER BY due_date IS NULL, due_date, course, title
                """
            ).fetchall()
        return [assignment_from(row) for row in rows]

    def one_assignment(self, assignment_id: str) -> Assignment | None:
        """The assignment with this id, or ``None`` when none is on record. Read by id and
        nothing else, so a page about one assignment never reads a week to find it."""
        with self._lock:
            row = self._connection.execute(
                """
                SELECT assignment_id, course, title, due_date, dependencies,
                       reported_submission_status, assigned_on, kind, note, origins
                FROM assignments
                WHERE assignment_id = ?
                """,
                (assignment_id,),
            ).fetchone()
        return None if row is None else assignment_from(row)

    def undated(self) -> list[Assignment]:
        """Return every assignment with no due date on record, by course then title."""
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT assignment_id, course, title, due_date, dependencies,
                       reported_submission_status, assigned_on, kind, note, origins
                FROM assignments
                WHERE due_date IS NULL
                ORDER BY course, title
                """
            ).fetchall()
        return [assignment_from(row) for row in rows]

    def lookup(self, key: str) -> RetrievalResult | None:
        """Resolve a keyed structured query.

        "This week" means today plus the next six days, computed from the
        injected clock so tests can pin the date. The definition is a placeholder
        that belongs in a calendar policy once there is one.

        An assignment with no due date cannot be placed in any week, so it is
        in every week until it has one, after the dated work. Nothing is
        filtered, and an undated item is a problem to resolve, not to hide.
        """
        if key != DUE_THIS_WEEK_KEY:
            return None
        today = self._clock.today()
        return RetrievalResult(
            store_name=self.name,
            record_id=key,
            source_channel="fixture",
            asserted_at=self._clock.now(),
            payload={
                "assignments": [item.model_dump(mode="json") for item in self.week_from(today)]
            },
        )


def assignment_from(row: tuple[object, ...]) -> Assignment:
    """Build an assignment from a row in the order the two queries select."""
    return Assignment(
        assignment_id=str(row[0]),
        course=str(row[1]),
        title=str(row[2]),
        due_date=None if row[3] is None else date.fromisoformat(str(row[3])),
        dependencies=str(row[4]).split(",") if row[4] else [],
        reported_submission_status=str(row[5]),
        assigned_on=None if row[6] is None else date.fromisoformat(str(row[6])),
        kind=AssignmentKind(str(row[7])),
        note=None if row[8] is None else str(row[8]),
        origins={}
        if row[9] is None
        else {
            str(field): SourceChannel(str(value))
            for field, value in json.loads(str(row[9])).items()
        },
    )


def new_hand_in_id() -> str:
    """A stable id for one hand-in event, drawn once and never reused."""
    return f"hand-in-{uuid.uuid4().hex[:12]}"


def listed_homework_from(row: tuple[object, ...]) -> ListedHomework:
    """One homework from a row in the order ``HOMEWORK_NAMED`` selects: each column must be
    text, the due date none or a calendar day, or it raises ``TypeError`` or ``ValueError``."""
    assignment_id, course, title, due = row
    if not all(isinstance(one, str) for one in (assignment_id, course, title)):
        msg = "a homework row holds a value that is not text"
        raise TypeError(msg)
    if due is not None and not isinstance(due, str):
        msg = "a homework row holds a due date that is not text"
        raise TypeError(msg)
    return ListedHomework(
        assignment_id=cast(str, assignment_id),
        course=cast(str, course),
        title=cast(str, title),
        due_date=None if due is None else date.fromisoformat(due),
    )


class HeldText(bytes):
    """A text column's stored bytes, as a read that decodes each row by itself fetches them.
    Only a value the file holds as text arrives as one; a blob stays plain bytes, read as
    it always is."""


def decoded_row(row: tuple[object, ...]) -> tuple[object, ...]:
    """A row fetched with its text held as bytes, with that text decoded as UTF-8, strictly:
    bytes that are not UTF-8 raise ``UnicodeDecodeError``, a ``ValueError``, for this row."""
    return tuple(value.decode("utf-8") if isinstance(value, HeldText) else value for value in row)


def held_name(value: object) -> str:
    """An assignment id as a read by name returns it. The read matched it to a name it was
    given, so its bytes are that name's, and what cannot be decoded is only replaced here,
    where it groups rows and is never shown or kept."""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def hand_in_event_from(row: tuple[object, ...]) -> HandInEvent:
    """Build one hand-in event from a row in the order the hand-in statements select, or
    ``UnreadableEvent``."""
    try:
        return HandInEvent(
            event_id=str(row[0]),
            assignment_id=str(row[1]),
            operation=cast(Literal["report", "undo"], str(row[2])),
            state=cast(HandInState | None, None if row[3] is None else str(row[3])),
            next_action=None if row[4] is None else str(row[4]),
            note=None if row[5] is None else str(row[5]),
            cue_at_utc=None if row[6] is None else datetime.fromisoformat(str(row[6])),
            reported_at=datetime.fromisoformat(str(row[7])),
            reported_on=date.fromisoformat(str(row[8])),
            previous_event_id=None if row[9] is None else str(row[9]),
            undone_event_id=None if row[10] is None else str(row[10]),
            sequence=int(cast(int, row[11])),
        )
    except (ValueError, TypeError) as fault:
        why = refusal_in_names(fault, EVENT_FIELDS)
    raise UnreadableEvent(row[0], why)


def new_report_id() -> str:
    """A stable id for one event, drawn once and never reused."""
    return f"report-{uuid.uuid4().hex[:12]}"


def new_check_id() -> str:
    """A stable id for one check event, drawn once and never reused."""
    return f"check-{uuid.uuid4().hex[:12]}"


def family_check_from(row: tuple[object, ...]) -> FamilyCheck:
    """Build one check event from a row in the columns' order, or ``UnreadableEvent``."""
    try:
        return FamilyCheck(
            check_id=str(row[0]),
            assignment_id=str(row[1]),
            operation=cast(Literal["checked", "reopened"], str(row[2])),
            basis=str(row[3]),
            note=None if row[4] is None else str(row[4]),
            checked_at=datetime.fromisoformat(str(row[5])),
            checked_on=date.fromisoformat(str(row[6])),
            previous_check_id=None if row[7] is None else str(row[7]),
        )
    except (ValueError, TypeError) as fault:
        why = refusal_in_names(fault, EVENT_FIELDS)
    raise UnreadableEvent(row[0], why)


def assignment_from_note(note: Capture, record_channel: SourceChannel) -> Assignment:
    """The assignment a note becomes, from the note's details as they stand.

    The record is marked with the way in the press came through, her page or
    the family's. Each field is marked with whoever supplied it, which may be
    someone else: a class she named stays hers when a parent adds the note to
    homework. Her words are not copied anywhere; the note about the work is
    only what the note field held. The school has said nothing about this
    work, so its reported status is unknown and no report is made for it.
    """
    if note.assignment_id is None or note.course is None or note.title is None:
        msg = f"note {note.capture_id!r} cannot be homework without an id, a class, and a title"
        raise ValueError(msg)
    origins = {"record": record_channel}
    for name in ("course", "title", "due_date", "kind", "note"):
        if getattr(note, name) is not None:
            origins[name] = note.attribution[name].channel
    return Assignment(
        assignment_id=note.assignment_id,
        course=note.course,
        title=note.title,
        due_date=note.due_date,
        dependencies=[],
        reported_submission_status="unknown",
        kind=AssignmentKind(note.kind) if note.kind is not None else AssignmentKind.HOMEWORK,
        note=note.note,
        origins=origins,
    )


class UnreadableClaim(ValueError):
    """Raised for a claim whose note, revision, or standing is held as nothing the store
    writes. Its history is unavailable, which a page says; nothing is guessed in its place."""


@dataclass(frozen=True)
class ClaimReadings:
    """The claims that count, by assignment, and the assignments with a claim that cannot
    be read, from one reading of the table."""

    records: dict[str, list[SourceRecord]]
    unreadable: frozenset[str]


@dataclass(frozen=True)
class ClaimOnRecord:
    """One claim about a due date as the table holds it: the claim, the homework note and
    revision it was made from when it was made from one, and whether it still counts."""

    record: SourceRecord
    capture_id: str | None
    capture_revision: int | None
    active: bool
    withdrawn_at: datetime | None


def claim_on_record_from(assignment_id: str, row: tuple[object, ...]) -> ClaimOnRecord:
    """One claim with where it came from, from a row of ``CLAIM_HISTORY``. The columns that
    name a note are read as the store writes them, and as nothing else."""
    try:
        record = source_record_from(row[:5])
        note = held_text_or_nothing(row[5], "capture_id")
        revision = None if row[6] is None else held_count(row[6], "capture_revision")
        if (note is None) != (revision is None):
            msg = "a claim names a note and its revision together or neither"
            raise ValueError(msg)
        if note is not None:
            capture_id_from(note)
        active = held_flag(row[7], "active")
        stopped = None if row[8] is None else held_moment(row[8], "withdrawn_at")
        if active and stopped is not None:
            msg = "a claim that counts was not withdrawn"
            raise ValueError(msg)
        if not active and stopped is None:
            msg = "a claim that does not count was withdrawn at some moment"
            raise ValueError(msg)
        if not active and note is None:
            msg = "a claim that came from no note is never withdrawn"
            raise ValueError(msg)
    except (ValueError, TypeError) as fault:
        raise UnreadableClaim(assignment_id) from fault
    return ClaimOnRecord(record, note, revision, active, stopped)


def source_record_from(row: tuple[object, ...]) -> SourceRecord:
    """Build one claim about a due date from a row in the columns' order."""
    return SourceRecord(
        channel=SourceChannel(str(row[0])),
        asserted_value=str(row[1]),
        observed_at=datetime.fromisoformat(str(row[2])),
        confidence=float(cast(float, row[3])),
        seen_in=None if row[4] is None else str(row[4]),
    )


def student_report_from(row: tuple[object, ...]) -> StudentReport:
    """Build one of her reports from a row in the columns' order, or ``UnreadableEvent``."""
    try:
        return StudentReport(
            report_id=str(row[0]),
            assignment_id=str(row[1]),
            operation=cast(Literal["report", "undo"], str(row[2])),
            status=cast(StudentStatus | None, None if row[3] is None else str(row[3])),
            note=None if row[4] is None else str(row[4]),
            reported_at=datetime.fromisoformat(str(row[5])),
            reported_on=date.fromisoformat(str(row[6])),
            previous_report_id=None if row[7] is None else str(row[7]),
            undoes_report_id=None if row[8] is None else str(row[8]),
        )
    except (ValueError, TypeError) as fault:
        why = refusal_in_names(fault, EVENT_FIELDS)
    raise UnreadableEvent(row[0], why)


def report_from(row: tuple[object, ...]) -> StatusReport:
    """Build a report from a row in the order the report queries select."""
    return StatusReport(
        status=str(row[0]),
        channel=SourceChannel(str(row[1])),
        reported_on=date.fromisoformat(str(row[2])),
        dated_by=str(row[3]),
        observed_at=datetime.fromisoformat(str(row[4])),
        source_date_text=None if row[5] is None else str(row[5]),
    )
