# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The homework screenshot save's reads and writes of a review's draft tables, on the record
store's own connection.

A save of homework from a screenshot review is one transaction: the review's version, progress
revision, answers, readings and earlier acceptances are read, the homework is written, and the
acceptance, the raise of the review's progress revision and the answer deletes land, all inside
the caller's ``comparing_and_writing`` block. The draft store and the record store share the
household file, so reading and writing the draft's tables here, on the connection that holds the
writer, puts the whole save in that one transaction.
"""

import json
import logging
import sqlite3
import threading
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from datetime import datetime
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from blossom.stores.import_drafts import StoredReading

logger = logging.getLogger(__name__)

HOMEWORK: Final = "homework_screenshot"
ADD_HOMEWORK_ACCEPTANCE: Final = (
    "INSERT INTO grade_acceptances (acceptance_id, student_id, kind, source_key, report_id, "
    "class_id, term_label, accepted, identity_status, identity_answer, identity_form, added, "
    "updated, already_saved, left_to_check, shown, answers_kept, complete, accepted_at, role, "
    "corrected, confirmed) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
"""A homework acceptance's one insert: every column, its two correction counts among them."""
PAIRS_RECORDED: Final = (
    "SELECT accepted FROM grade_acceptances "
    "WHERE acceptance_id = ? AND kind = ? AND student_id = ? AND source_key = ?"
)
COUNTS_RECORDED: Final = (
    "SELECT added, updated, already_saved, left_to_check FROM grade_acceptances "
    "WHERE acceptance_id = ? AND kind = ? AND student_id = ? AND source_key = ?"
)
"""A homework acceptance's pairs and counts, as hers and this review's: by its id, its kind,
her student id and the draft id it was recorded for."""
RAISE_PROGRESS_REVISION: Final = (
    "UPDATE import_drafts SET progress_revision = progress_revision + 1 WHERE draft_id = ?"
)
"""A committed save's one raise of its review's progress revision."""


class DraftForSave(NamedTuple):
    """A review's draft tables as the save reads them, on the writer's connection."""

    draft_id: str
    student_id: str
    version: int
    progress_revision: int
    """The revision of the review's saved progress, which a page signs and a save compares."""
    expires_at: datetime
    closed_at: datetime | None
    readings: tuple["StoredReading", ...]
    unread: int
    """Images present with no reading: a Read not done, under way or failed."""
    discards: frozenset[str]
    answers: Mapping[tuple[str, str], tuple[str, str]]
    """(kind, subject) to (value, digest)."""
    saved: Mapping[str, str]
    """Each piece name an acceptance of this draft names, with its assignment id."""
    marks: frozenset[str] = frozenset()
    """Each piece name or row key a change of screenshots cleared answers of, until the draft
    closes."""
    cleared: Mapping[str, str] = {}
    """How often each due-date question's answer was cleared, by the saved assignment or new
    slot it is counted under (``COUNT_CLEARING``)."""


class HomeworkAcceptance(NamedTuple):
    """The acceptance a homework save writes: its id, the pieces' pairs, the identity the page
    established with the keyed form it was decided on, and the counts it records."""

    acceptance_id: str
    student_id: str
    draft_id: str
    pairs: tuple[tuple[str, str], ...]
    identity_status: str
    identity_answer: str
    identity_form: str | None
    added: int
    updated: int
    already_saved: int
    left_to_check: int
    shown: int
    answers_kept: int
    complete: bool
    corrected: int
    confirmed: int
    role: str


LEFT_OPEN_ON_THE_RECORD: Final = "A transaction was found left open on the record's connection"
"""The one line a refusal on the record's connection logs, at error level, where it is found."""


class TransactionLeftOpen(sqlite3.OperationalError):
    """A store found a transaction open on its own connection that nothing of the store owns, with
    the store's lock held. The record's store raises it from a write scope, a read block and its
    writers that enter the connection's context, when a transaction is open and no scope of the
    store is, and from ``settled``, a read outside a save, when one is open at all. The help
    requests, traces and workload signals stores raise it from their writers that enter their
    connection's context. Every transaction of a store lives wholly under its lock, so this one is
    no request's now: a commit or a rollback that was refused left it, and what the connection
    reads isn't settled. Whoever raises it logs it once, and has written nothing, opened no
    savepoint and ended nothing. It has no code, so it isn't a busy file."""


class HomeworkSaveRecords:
    """The part of the record's store that reads a screenshot review's draft tables and writes
    its homework acceptance, inside the caller's transaction."""

    _connection: sqlite3.Connection
    _lock: "threading.RLock"

    def _writing(self) -> AbstractContextManager[None]:
        raise NotImplementedError

    def homework_acceptance(
        self, student_id: str, draft_id: str, acceptance_id: str
    ) -> tuple[tuple[str, str], ...] | None:
        """The pairs her homework acceptance with this id recorded for this review, or None when
        it recorded none: an id recorded for another review or student is none here."""
        with self._lock:
            row = self._connection.execute(
                PAIRS_RECORDED, (acceptance_id, HOMEWORK, student_id, draft_id)
            ).fetchone()
        if row is None:
            return None
        return tuple((str(name), str(target)) for name, target in json.loads(str(row[0])))

    def settled[**P, T](self, read: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
        """What ``read`` answers, for a caller outside a save, with the check that no transaction
        is open and the read itself under one hold of the store's lock, so another request's
        ordinary transaction is waited for and never mistaken for one left open. It runs whole in
        one call, so no lock is held across an ``await``, and each read checks again. A refusal is
        logged here, once. A save reads without it, inside its own transaction."""
        with self._lock:
            if self._connection.in_transaction:
                logger.error(LEFT_OPEN_ON_THE_RECORD)
                raise TransactionLeftOpen
            return read(*args, **kwargs)

    def transaction_left_open(self) -> bool:
        """Whether a transaction is open on this connection with the store's lock held, which is
        waited for, so another request's ordinary one has ended by the time this looks."""
        with self._lock:
            return self._connection.in_transaction

    def homework_counts(
        self, student_id: str, draft_id: str, acceptance_id: str
    ) -> tuple[int, int, int, int] | None:
        """What her homework acceptance with this id counted for this review: assignments added,
        updated and already saved, and what was left to check; None when it recorded none."""
        with self._lock:
            row = self._connection.execute(
                COUNTS_RECORDED, (acceptance_id, HOMEWORK, student_id, draft_id)
            ).fetchone()
        return None if row is None else (int(row[0]), int(row[1]), int(row[2]), int(row[3]))

    def draft_for_save(self, student_id: str, draft_id: str) -> DraftForSave | None:
        """Her homework draft's tables, or None when she has no such draft."""
        # The draft store's statements, read here on the writer's connection; imported here
        # because the draft store's module reaches the record store's through the agent.
        from blossom.stores.import_drafts import (
            ACCEPTED_KEYS,
            ANSWERS_OF,
            CLEARINGS_OF,
            DRAFT_OF,
            IMAGES_OF,
            StoredReading,
            moment,
        )

        with self._lock:
            connection = self._connection
            cursor = connection.execute(DRAFT_OF, (draft_id, student_id))
            draft = cursor.fetchone()
            if draft is None:
                return None
            fields = dict(zip([str(item[0]) for item in cursor.description], draft, strict=True))
            if fields["kind"] != HOMEWORK:
                return None
            cursor = connection.execute(IMAGES_OF, (draft_id,))
            columns = [str(item[0]) for item in cursor.description]
            rows = [dict(zip(columns, image, strict=True)) for image in cursor.fetchall()]
            readings = tuple(
                sorted(
                    (
                        StoredReading(
                            sha256=str(row["sha256"]),
                            kind=str(row["reading_kind"]),
                            prompt_version=str(row["prompt_version"]),
                            schema_version=str(row["schema_version"]),
                            body=str(row["reading"]),
                        )
                        for row in rows
                        if row["reading"] is not None
                    ),
                    key=lambda item: item.sha256,
                )
            )
            discards = frozenset(
                str(key)
                for (key,) in connection.execute(
                    "SELECT row_key FROM import_draft_discards WHERE draft_id = ?", (draft_id,)
                )
            )
            answers = {
                (str(kind), str(subject)): (str(value), str(digest))
                for kind, subject, value, digest in connection.execute(ANSWERS_OF, (draft_id,))
            }
            marks = frozenset(
                str(subject)
                for (subject,) in connection.execute(
                    "SELECT subject FROM import_draft_marks WHERE draft_id = ?", (draft_id,)
                )
            )
            cleared = {
                str(key): str(count) for key, count in connection.execute(CLEARINGS_OF, (draft_id,))
            }
            saved: dict[str, str] = {}
            for (accepted,) in connection.execute(ACCEPTED_KEYS, (student_id, HOMEWORK, draft_id)):
                for name, target in json.loads(str(accepted)):
                    saved[str(name)] = str(target)
        closed = fields["closed_at"]
        return DraftForSave(
            draft_id,
            student_id,
            int(fields["version"]),
            int(fields["progress_revision"]),
            moment(fields["expires_at"]),
            None if closed is None else moment(closed),
            readings,
            sum(1 for row in rows if row["reading"] is None),
            discards,
            answers,
            saved,
            marks,
            cleared,
        )

    def add_homework_acceptance(
        self, acceptance: HomeworkAcceptance, accepted_at: datetime
    ) -> None:
        """Write the acceptance with its ``[piece name, id]`` pairs, its keyed form and its two
        correction counts, in one insert in the caller's transaction."""
        with self._lock, self._writing():
            self._connection.execute(
                ADD_HOMEWORK_ACCEPTANCE,
                (
                    acceptance.acceptance_id,
                    acceptance.student_id,
                    HOMEWORK,
                    acceptance.draft_id,
                    None,
                    None,
                    None,
                    json.dumps([list(pair) for pair in acceptance.pairs]),
                    acceptance.identity_status,
                    acceptance.identity_answer,
                    acceptance.identity_form,
                    acceptance.added,
                    acceptance.updated,
                    acceptance.already_saved,
                    acceptance.left_to_check,
                    acceptance.shown,
                    acceptance.answers_kept,
                    int(acceptance.complete),
                    accepted_at.isoformat(),
                    acceptance.role,
                    acceptance.corrected,
                    acceptance.confirmed,
                ),
            )

    def raise_progress_revision(self, draft_id: str) -> None:
        """Raise the review's progress revision by one, in the caller's transaction, as Save
        review for later's commit does."""
        with self._lock, self._writing():
            self._connection.execute(RAISE_PROGRESS_REVISION, (draft_id,))

    def keep_screenshot_answers(
        self,
        draft_id: str,
        answers: Mapping[tuple[str, str], tuple[str, str]],
        withdrawn: Collection[tuple[str, str]],
    ) -> None:
        """Store these name and split answers, (kind, subject) to (value, digest), and delete the
        withdrawn ones, in the caller's transaction, with one raise of the review's version. The
        caller names only answers that differ from those stored, so nothing named writes nothing
        and raises nothing."""
        if not answers and not withdrawn:
            return
        # The draft store's statements; imported here for the reason ``draft_for_save`` gives.
        from blossom.stores.import_drafts import KEEP_ANSWER, RAISE_VERSION

        with self._lock, self._writing():
            for (kind, subject), (value, digest) in sorted(answers.items()):
                self._connection.execute(KEEP_ANSWER, (draft_id, kind, subject, value, digest))
            for kind, subject in sorted(withdrawn):
                self._connection.execute(
                    "DELETE FROM import_draft_answers "
                    "WHERE draft_id = ? AND kind = ? AND subject = ?",
                    (draft_id, kind, subject),
                )
            self._connection.execute(RAISE_VERSION, (draft_id,))

    def drop_saved_answers(self, draft_id: str, answers: Collection[tuple[str, str]]) -> int:
        """Delete the saved pieces' answers, in the caller's transaction; how many went."""
        with self._lock, self._writing():
            gone = 0
            for kind, subject in sorted(answers):
                gone += self._connection.execute(
                    "DELETE FROM import_draft_answers "
                    "WHERE draft_id = ? AND kind = ? AND subject = ?",
                    (draft_id, kind, subject),
                ).rowcount
        return gone
