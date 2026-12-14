# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The check-in's Save, All good!, Stop that save and Undo, on the record store's own
connection.

A Save is one transaction: its key is looked up, the page it came from is compared with the
record as it stands, every card is read, and then her work reports, her hand-in reports, the
key, the rows the save wrote with the statuses that stand after them, the day's version
and, for a Save made through the day's list on a day that has none, the check-in record
all land, or nothing does. The Save of one homework's card is a correction: it writes the
same and never a check-in record. The check-in store and the record store share the
household file, so reading and writing the check-in's tables here, on the connection that
holds the writer, puts the whole save in the record store's ``comparing_and_writing`` block.
Her reports are written by the record store's own ``report_status`` and ``record_hand_in``,
and taken back by its own ``undo_report`` and ``undo_hand_in``, which join that block. An
answer from one of them that is not the expected save or undo is raised inside the block,
so everything written so far is rolled back, and is handed to the caller as a plain result.

A key has one outcome: saved, with a receipt that never changes, or stopped. The first to
commit decides, and the key is looked up before anything else is compared. With a saved
key go the sitting its form named and a digest of the answers the form held, written in
the save's own transaction: a hash the caller hands in, which holds no answer. Nothing
here writes through the check-in store's own connection, and nothing is kept between
calls.
"""

import re
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

from blossom.check_in import (
    UNTOUCHED,
    CardInputs,
    Difference,
    Intent,
    Page,
    Refused,
    Row,
    card_says,
    compare,
    row_of,
    todays_check_in,
)
from blossom.hand_in import HandInSaved, HandInUndone
from blossom.noticing import Everything
from blossom.stores.check_in import ALL_GOOD, CORRECTION, SAVE, SAVED, STOPPED, kept_time
from blossom.stores.project_state import DONE, ProjectStateStore, Saved, Undone

KEY_BYTES: Final = 32
"""How many random bytes a save key is made from."""
KEY_SHAPE: Final = re.compile(r"[A-Za-z0-9_-]{43}")
"""A save key as it is made: 32 random bytes in URL-safe text."""
MOST_ROWS: Final = 500
"""The most rows this store reads from one page, on the list and off it together. A page's
form is bounded lower where it is read, in the routes, so this bound is met only by a
caller that hands the store a page of its own making."""

RECEIPT_OF: Final = (
    "SELECT state, day, at, how, sitting, digest FROM check_in_saves WHERE save_key = ?"
)
MOST_KEPT_WITH: Final = 50
"""The most saves read for one form: the newest of its sitting and its own key's."""
KEPT_WITH: Final = (
    "SELECT save_key FROM check_in_saves WHERE state = ? AND (sitting = ? OR save_key = ?) "
    "ORDER BY rowid DESC LIMIT ?"
)
"""The keys of the saves of one sitting and of one key, newest first."""
SAVED_ROWS: Final = (
    "SELECT r.save_key, r.assignment_id, r.work_report_id, r.hand_in_event_id, r.undone_at, "
    "r.work_after, r.hand_in_after, s.at "
    "FROM check_in_saved_rows r JOIN check_in_saves s ON s.save_key = r.save_key "
)
"""What every read of saved rows selects, in the order ``saved_row_from`` takes it."""
ROWS_OF: Final = SAVED_ROWS + "WHERE r.save_key = ? ORDER BY r.rowid"
ROWS_ON: Final = (
    SAVED_ROWS
    + "WHERE s.day = ? AND s.state = ? AND r.undone_at IS NULL ORDER BY s.rowid DESC, r.rowid"
)
"""A day's saved rows that are not taken back, newest save first."""
ROW_TO_UNDO: Final = (
    SAVED_ROWS
    + "WHERE r.save_key = ? AND r.assignment_id = ? AND s.state = ? AND r.undone_at IS NULL"
)
NEWEST_ON: Final = (
    "SELECT save_key FROM check_in_saves WHERE day = ? AND state = ? ORDER BY rowid DESC LIMIT 1"
)
"""The key of a day's newest save."""
NEWEST_OF: Final = (
    "SELECT save_key FROM check_in_saves WHERE sitting = ? AND state = ? "
    "ORDER BY rowid DESC LIMIT 1"
)
"""The key of a sitting's newest save."""
RAISE_VERSION: Final = "UPDATE check_in_days SET version = version + 1 WHERE day = ?"
"""An accepted write's one raise of its day's check-in version."""


@dataclass(frozen=True)
class SavedRow:
    """One assignment a save wrote about: the ids of the reports it wrote, never their words."""

    save_key: str
    assignment_id: str
    work_report_id: str | None
    """The work report the save wrote, or ``None`` when it wrote none."""
    hand_in_event_id: str | None
    """The hand-in report the save wrote, or ``None`` when it wrote none."""
    undone_at: datetime | None
    """When an Undo took the row's parts back, or ``None`` while they were not."""
    work_after: str | None
    """The work status that stood right after the save: ``done``, ``not_yet`` or none."""
    hand_in_after: str | None
    """The turn-in state that stood right after the save, or ``None`` for none."""
    saved_at: datetime
    """When the save was written."""

    @property
    def parts(self) -> int:
        """How many reports the save wrote for the assignment: one or two."""
        return int(self.work_report_id is not None) + int(self.hand_in_event_id is not None)


@dataclass(frozen=True)
class Receipt:
    """What is kept for a saved key: its day, its time, how it was made, and its rows."""

    key: str
    day: date
    at: datetime
    how: str
    """``save`` for a Save through the day's list, ``all_good``, or ``correction`` for the
    Save of one homework's card, which is no check-in."""
    rows: tuple[SavedRow, ...]
    """The rows the save wrote, in the order of its cards; none for All good!."""
    sitting: str | None = None
    """The sitting the save was made in, or ``None`` when its form named none."""
    digest: str | None = None
    """The digest of the answers the saved form held, written with the key, or ``None``
    when the save was handed none. It is a hash and holds no answer."""


@dataclass(frozen=True)
class CheckInRecord:
    """A day's one check-in: the time of the first accepted All good! or Save through the
    day's list, and which."""

    day: date
    checked_in_at: datetime
    how: str


@dataclass(frozen=True)
class SaveWritten:
    """This call wrote the save. ``record`` is the day's check-in, its own or an earlier
    one, or ``None`` on a day that has no check-in."""

    receipt: Receipt
    record: CheckInRecord | None


@dataclass(frozen=True)
class SavedAlready:
    """The key was saved before this call; nothing was written."""

    receipt: Receipt


@dataclass(frozen=True)
class KeyStopped:
    """The key is stopped: nothing was saved under it, and nothing ever is."""


@dataclass(frozen=True)
class NotKnown:
    """Nothing is kept under the key: no save and no stop has been committed."""


@dataclass(frozen=True)
class Malformed:
    """The key is not one this application makes, or the form is not whole; nothing was
    compared or written."""


@dataclass(frozen=True)
class ListChanged:
    """The page is not of this day, this version and this record; nothing was written."""

    difference: Difference


@dataclass(frozen=True)
class CardsRefused:
    """One or more cards say nothing or contradict themselves; nothing was written."""

    cards: tuple[tuple[str, str], ...]
    """Each refused card's assignment id and the reason: ``untouched``, ``two_finished`` or
    ``two_turn_ins``."""


@dataclass(frozen=True)
class NotSaved:
    """A report was answered as anything but saved, and everything was rolled back."""

    assignment_id: str


@dataclass(frozen=True)
class NoCheckIn:
    """The day has no check-in to make: a weekend, or a list with no readable row."""


@dataclass(frozen=True)
class TakenBack:
    """An Undo took back the reports one save wrote for one assignment."""

    parts: int
    """How many reports were taken back: one or two."""


@dataclass(frozen=True)
class NotTakenBack:
    """An Undo that is stale, repeated or names nothing saved; nothing was written."""


SaveOutcome = (
    SaveWritten | SavedAlready | KeyStopped | Malformed | ListChanged | CardsRefused | NotSaved
)
"""Every way a Save ends."""
AllGoodOutcome = SaveWritten | SavedAlready | KeyStopped | Malformed | ListChanged | NoCheckIn
"""Every way an All good! ends."""


class _Unexpected(Exception):
    """A writer of the record answered with anything but the expected value: raised inside
    the transaction so that it is rolled back whole."""

    def __init__(self, assignment_id: str) -> None:
        super().__init__(assignment_id)
        self.assignment_id = assignment_id


def new_key() -> str:
    """A fresh save key for a page that is being drawn: random and URL-safe. It is kept
    nowhere until a Save, an All good! or a Stop that save is committed under it."""
    return secrets.token_urlsafe(KEY_BYTES)


def well_formed(key: str) -> bool:
    """Whether ``key`` has the shape of a key this application makes."""
    return KEY_SHAPE.fullmatch(key) is not None


def form_is_whole(page: Page, cards: Mapping[str, CardInputs] | None) -> bool:
    """Whether a page's fields are whole and within bounds: each row once, on the list or off
    it, every picked row one the page showed, and, for a Save, exactly one card for each
    picked row, with turn-in answers that are states."""
    shown = [row.assignment_id for row in (*page.rows, *page.off_list)]
    if len(shown) > MOST_ROWS or len(set(shown)) != len(shown) or page.version < 0:
        return False
    if len(set(page.picked)) != len(page.picked) or not set(page.picked) <= set(shown):
        return False
    if cards is None:
        return True
    if not cards or set(cards) != set(page.picked):
        return False
    try:
        for inputs in cards.values():
            card_says(None, None, inputs)
    except ValueError:
        return False
    return True


class CheckInSaves:
    """The check-in's reads and writes on the record store's connection. Every write is one
    ``comparing_and_writing`` block of the record store, and every read is one of its read
    blocks, which joins a transaction of the store's that is open."""

    def __init__(self, records: ProjectStateStore) -> None:
        self._records = records

    @property
    def _connection(self) -> sqlite3.Connection:
        """The record store's own connection, used only inside one of its blocks."""
        return self._records._connection

    def save(
        self,
        key: str,
        page: Page,
        cards: Mapping[str, CardInputs],
        *,
        correction: bool,
        sitting: str | None,
        read: Callable[[], Everything],
        now: datetime,
        today: date,
        digest: str | None = None,
    ) -> SaveOutcome:
        """Save what the picked cards say, once, in one transaction.

        ``correction`` says which of two things the Save is. A Save made through the day's
        list is a check-in: on a school day with a readable list and no check-in, it keeps
        the day's check-in record. A correction, the Save of one homework's card, writes
        everything else a Save writes and never writes, replaces or changes a check-in
        record, on any day. ``sitting`` is kept with the key when it has a key's shape, and
        ``digest``, a hash of the answers the form held, is kept with it in the same
        transaction; neither decides anything here.

        In this order, with the writer reserved: the key, whose receipt is answered when it
        is saved and which is refused when it is stopped or malformed; the form, which must
        be whole; then the day, the version, the list and every row's heads and words,
        compared with what ``read`` reads inside this same hold; then what each card says,
        where one card that says nothing or contradicts itself refuses them all. Then the
        writes: each work report with the note that stands, each hand-in report with no
        note, the key, the rows with the two statuses that stand after them, the day's
        version and, for a check-in on a day that has one to make and no record of one, the
        record. ``cards`` is in the order the page showed them. A refusal
        of the record store's own, ``CouldNotSave`` or words it will not keep, is raised with
        everything rolled back.
        """
        if not well_formed(key):
            return Malformed()
        try:
            with self._records.comparing_and_writing():
                settled = self._settled(key)
                if settled is not None:
                    return settled
                if not form_is_whole(page, cards):
                    return Malformed()
                everything = read()
                check_in = todays_check_in(everything, today)
                difference = compare(page, check_in, everything, version=self._version(today))
                if not difference.same:
                    return ListChanged(difference)
                intents: list[tuple[Row, Intent]] = []
                refused: list[tuple[str, str]] = []
                for name, inputs in cards.items():
                    row = row_of(everything, name, today)
                    if row is None:
                        return ListChanged(Difference(gone=(name,)))
                    said = card_says(row.work, row.hand_in, inputs)
                    if isinstance(said, Intent):
                        intents.append((row, said))
                    else:
                        refused.append(
                            (name, said.reason if isinstance(said, Refused) else UNTOUCHED)
                        )
                if refused:
                    return CardsRefused(tuple(refused))
                rows = [self._write_card(row, said, now, today) for row, said in intents]
                how = CORRECTION if correction else SAVE
                self._keep_key(key, SAVED, today, now, how, sitting, digest)
                for (row, said), (work_id, hand_in_id) in zip(intents, rows, strict=True):
                    self._connection.execute(
                        "INSERT INTO check_in_saved_rows VALUES (?, ?, ?, ?, NULL, ?, ?)",
                        (
                            key,
                            row.assignment_id,
                            work_id,
                            hand_in_id,
                            row.work if said.work is None else said.work,
                            row.hand_in if said.hand_in is None else said.hand_in,
                        ),
                    )
                self._raise_version(today)
                if not correction and check_in.school_day and check_in.rows:
                    self._keep_record(today, now, SAVE)
                return SaveWritten(self._receipt(key), self._record(today))
        except _Unexpected as unexpected:
            return NotSaved(unexpected.assignment_id)

    def _write_card(
        self, row: Row, said: Intent, now: datetime, today: date
    ) -> tuple[str | None, str | None]:
        """Write one card's reports through the record store's own writers, after the heads
        the comparison read; the ids of what was written."""
        name = row.assignment_id
        work_id: str | None = None
        hand_in_id: str | None = None
        if said.work is not None:
            reported = self._records.report_status(
                name,
                "done" if said.work == DONE else "not_yet",
                row.note,
                expected_head=row.work_head,
                now=now,
                today=today,
            )
            if not isinstance(reported, Saved):
                raise _Unexpected(name)
            work_id = reported.report.report_id
        if said.hand_in is not None:
            handed = self._records.record_hand_in(
                name,
                said.hand_in,  # type: ignore[arg-type]
                said.next_step,
                None,
                expected_head=row.hand_in_head,
                now=now,
                today=today,
            )
            if not isinstance(handed, HandInSaved):
                raise _Unexpected(name)
            hand_in_id = handed.event.event_id
        return work_id, hand_in_id

    def all_good(
        self,
        key: str,
        page: Page,
        *,
        sitting: str | None,
        read: Callable[[], Everything],
        now: datetime,
        today: date,
        digest: str | None = None,
    ) -> AllGoodOutcome:
        """Check her in over exactly the list the page showed, with no homework report.

        The key, the form and the comparison are a Save's, in the same order and the same
        hold. Then, on a day with a check-in to make and no record of one, the key, the
        day's version and the record are written. On a day that has a record already, only
        the key is written, and the standing check-in is answered. ``sitting`` is kept with
        the key when it has a key's shape, and ``digest`` with it in the same transaction;
        neither decides anything here.
        """
        if not well_formed(key):
            return Malformed()
        with self._records.comparing_and_writing():
            settled = self._settled(key)
            if settled is not None:
                return settled
            if not form_is_whole(page, None):
                return Malformed()
            everything = read()
            check_in = todays_check_in(everything, today)
            difference = compare(page, check_in, everything, version=self._version(today))
            if not difference.same:
                return ListChanged(difference)
            if not (check_in.school_day and check_in.rows):
                return NoCheckIn()
            self._keep_key(key, SAVED, today, now, ALL_GOOD, sitting, digest)
            if self._record(today) is None:
                self._raise_version(today)
                self._keep_record(today, now, ALL_GOOD)
            return SaveWritten(self._receipt(key), self._record(today))

    def stop(
        self, key: str, *, now: datetime, today: date
    ) -> SavedAlready | KeyStopped | Malformed:
        """Settle a key whose save is not known to have arrived. A saved key answers its
        receipt and nothing is written; a key with nothing kept becomes stopped; a stopped
        key stays stopped. One transaction, in the same single-writer order as a save."""
        if not well_formed(key):
            return Malformed()
        with self._records.comparing_and_writing():
            settled = self._settled(key)
            if settled is not None:
                return settled
            self._keep_key(key, STOPPED, today, now, None, None, None)
            return KeyStopped()

    def outcome(self, key: str) -> SavedAlready | KeyStopped | NotKnown | Malformed:
        """What is kept under a key: its receipt, that it is stopped, or nothing. Reads only."""
        if not well_formed(key):
            return Malformed()
        with self._records.reading():
            return self._settled(key) or NotKnown()

    def undo(
        self, key: str, assignment_id: str, *, now: datetime, today: date
    ) -> TakenBack | NotTakenBack:
        """Take back what one save wrote for one assignment, in one transaction.

        Every report that save wrote for the assignment must still be the head of its chain;
        then each is taken back by the record store's own undo, the row is marked, and the
        version of ``today`` is raised. Otherwise nothing is written: a part changed since,
        a row taken back already, and a key or an assignment with nothing saved all answer
        the same. The day's check-in and every other assignment are left as they are.
        """
        if not well_formed(key):
            return NotTakenBack()
        try:
            with self._records.comparing_and_writing():
                row = self._row_to_undo(key, assignment_id)
                if row is None or not self._heads_stand(row):
                    return NotTakenBack()
                if row.work_report_id is not None:
                    undone = self._records.undo_report(
                        assignment_id, row.work_report_id, now=now, today=today
                    )
                    if not isinstance(undone, Undone):
                        raise _Unexpected(assignment_id)
                if row.hand_in_event_id is not None:
                    taken = self._records.undo_hand_in(
                        assignment_id, row.hand_in_event_id, now=now, today=today
                    )
                    if not isinstance(taken, HandInUndone):
                        raise _Unexpected(assignment_id)
                self._connection.execute(
                    "UPDATE check_in_saved_rows SET undone_at = ? "
                    "WHERE save_key = ? AND assignment_id = ?",
                    (kept_time(now), key, assignment_id),
                )
                self._raise_version(today)
                return TakenBack(row.parts)
        except _Unexpected:
            return NotTakenBack()

    def undo_parts(self, key: str, assignment_id: str) -> int:
        """How many reports an Undo of this saved row would take back now, one or two, or 0
        when it would not be accepted and so is not offered."""
        if not well_formed(key):
            return 0
        with self._records.reading():
            row = self._row_to_undo(key, assignment_id)
            return row.parts if row is not None and self._heads_stand(row) else 0

    def receipt(self, key: str) -> Receipt | None:
        """The receipt of a saved key, or ``None`` for a key that is stopped, has nothing
        kept, or is malformed."""
        if not well_formed(key):
            return None
        with self._records.reading():
            settled = self._settled(key)
        return settled.receipt if isinstance(settled, SavedAlready) else None

    def record(self, day: date) -> CheckInRecord | None:
        """The check-in of ``day``, or ``None`` when she has not checked in on it."""
        with self._records.reading():
            return self._record(day)

    def version(self, day: date) -> int:
        """The check-in version of ``day``: 0 with nothing kept."""
        with self._records.reading():
            return self._version(day)

    def saved_on(self, day: date) -> tuple[SavedRow, ...]:
        """The assignments saved in the check-in of ``day`` and not taken back, newest save
        first, each once, by the newest save that wrote about it and still stands."""
        with self._records.reading():
            found = self._connection.execute(ROWS_ON, (day.isoformat(), SAVED)).fetchall()
        newest: dict[str, SavedRow] = {}
        for values in found:
            row = saved_row_from(values)
            newest.setdefault(row.assignment_id, row)
        return tuple(newest.values())

    def shown_with(self, receipt: Receipt) -> tuple[SavedRow, ...]:
        """The rows the result of a receipt shows, from one read. The newest save of its
        day, with no row taken back, shows the day: every assignment saved that day, each
        by its newest save that stands. An earlier save, or one with a row taken back,
        shows its own rows, a row taken back among them."""
        with self._records.reading():
            newest = self._connection.execute(
                NEWEST_ON, (receipt.day.isoformat(), SAVED)
            ).fetchone()
            taken_back = any(row.undone_at is not None for row in receipt.rows)
            if newest is None or str(newest[0]) != receipt.key or taken_back:
                return receipt.rows
            return self.saved_on(receipt.day)

    def newest_of(self, sitting: str) -> str | None:
        """The key of the newest save kept with a sitting, or ``None`` when no save was
        made in it or it has no key's shape. Reads only."""
        if not well_formed(sitting):
            return None
        with self._records.reading():
            newest = self._connection.execute(NEWEST_OF, (sitting, SAVED)).fetchone()
        return None if newest is None else str(newest[0])

    def kept_with(self, sitting: str, key: str) -> tuple[Receipt, ...]:
        """The receipts of the saves made in a sitting and of the save under a key, newest
        first, from one read. A sitting or a key that has no key's shape names none."""
        named = [one if well_formed(one) else None for one in (sitting, key)]
        if named == [None, None]:
            return ()
        with self._records.reading():
            asked = (SAVED, *named, MOST_KEPT_WITH)
            found = self._connection.execute(KEPT_WITH, asked).fetchall()
            return tuple(self._receipt(str(one[0])) for one in found)

    def wrote_step(self, row: SavedRow, step: str | None) -> bool:
        """Whether the turn-in report a saved row names was written with exactly this next
        step, ``None`` for none. A row whose save wrote no turn-in report wrote no next
        step. A chain that cannot be read, or that does not hold the report, says no."""
        if row.hand_in_event_id is None:
            return step is None
        name = row.assignment_id
        try:
            events = self._records.hand_in_chains([name]).get(name, [])
        except ValueError:
            return False
        return any(
            one.event_id == row.hand_in_event_id and one.next_action == step for one in events
        )

    def _settled(self, key: str) -> SavedAlready | KeyStopped | None:
        """What a key came to, read with the store held: its receipt, stopped, or ``None``
        while nothing is kept under it."""
        kept = self._connection.execute(RECEIPT_OF, (key,)).fetchone()
        if kept is None:
            return None
        if str(kept[0]) != SAVED:
            return KeyStopped()
        return SavedAlready(self._receipt(key))

    def _receipt(self, key: str) -> Receipt:
        """The receipt of a key that is saved."""
        kept = self._connection.execute(RECEIPT_OF, (key,)).fetchone()
        _, day, at, how, sitting, digest = kept
        rows = self._connection.execute(ROWS_OF, (key,)).fetchall()
        return Receipt(
            key=key,
            day=date.fromisoformat(str(day)),
            at=datetime.fromisoformat(str(at)),
            how=str(how),
            rows=tuple(saved_row_from(values) for values in rows),
            sitting=None if sitting is None else str(sitting),
            digest=None if digest is None else str(digest),
        )

    def _record(self, day: date) -> CheckInRecord | None:
        kept = self._connection.execute(
            "SELECT checked_in_at, how FROM check_in_records WHERE day = ?", (day.isoformat(),)
        ).fetchone()
        if kept is None:
            return None
        return CheckInRecord(day, datetime.fromisoformat(str(kept[0])), str(kept[1]))

    def _version(self, day: date) -> int:
        kept = self._connection.execute(
            "SELECT version FROM check_in_days WHERE day = ?", (day.isoformat(),)
        ).fetchone()
        return 0 if kept is None else int(kept[0])

    def _keep_key(
        self,
        key: str,
        state: str,
        day: date,
        at: datetime,
        how: str | None,
        sitting: str | None,
        digest: str | None,
    ) -> None:
        """Keep a key with its outcome, its sitting and the digest of its form's answers,
        inside the caller's transaction. A key kept already fails the insert, which rolls
        the transaction back. A sitting that has no key's shape is kept as none."""
        named = sitting if sitting is not None and well_formed(sitting) else None
        self._connection.execute(
            "INSERT INTO check_in_saves VALUES (?, ?, ?, ?, ?, ?, ?)",
            (key, state, day.isoformat(), kept_time(at), how, digest, named),
        )

    def _keep_record(self, day: date, at: datetime, how: str) -> None:
        """Keep the day's check-in if it has none; one kept already is left as it is."""
        self._connection.execute(
            "INSERT OR IGNORE INTO check_in_records VALUES (?, ?, ?)",
            (day.isoformat(), kept_time(at), how),
        )

    def _raise_version(self, day: date) -> None:
        """Raise the day's check-in version by one, inside the caller's transaction."""
        self._connection.execute(
            "INSERT OR IGNORE INTO check_in_days (day) VALUES (?)", (day.isoformat(),)
        )
        self._connection.execute(RAISE_VERSION, (day.isoformat(),))

    def _row_to_undo(self, key: str, assignment_id: str) -> SavedRow | None:
        """The row a saved key wrote for an assignment, while it is not taken back."""
        values = self._connection.execute(ROW_TO_UNDO, (key, assignment_id, SAVED)).fetchone()
        return None if values is None else saved_row_from(values)

    def _heads_stand(self, row: SavedRow) -> bool:
        """Whether every report the row names is still the last event of its chain. A chain
        that cannot be read stands for nothing."""
        try:
            if row.work_report_id is not None:
                reports = self._records.student_reports(row.assignment_id)
                if not reports or reports[-1].report_id != row.work_report_id:
                    return False
            if row.hand_in_event_id is not None:
                name = row.assignment_id
                events = self._records.hand_in_chains([name]).get(name, [])
                if not events or events[-1].event_id != row.hand_in_event_id:
                    return False
        except ValueError:
            return False
        return row.parts > 0


def saved_row_from(values: tuple[object, ...]) -> SavedRow:
    """Build a saved row from one row of ``ROWS_OF``, ``ROWS_ON`` or ``ROW_TO_UNDO``."""
    key, name, work_id, hand_in_id, undone_at, work_after, hand_in_after, saved_at = values
    return SavedRow(
        save_key=str(key),
        assignment_id=str(name),
        work_report_id=None if work_id is None else str(work_id),
        hand_in_event_id=None if hand_in_id is None else str(hand_in_id),
        undone_at=None if undone_at is None else datetime.fromisoformat(str(undone_at)),
        work_after=None if work_after is None else str(work_after),
        hand_in_after=None if hand_in_after is None else str(hand_in_after),
        saved_at=datetime.fromisoformat(str(saved_at)),
    )
