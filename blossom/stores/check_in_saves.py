# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The check-in's writes on the record store's own connection: the Save of one homework's
card, Stop that save, Undo, and the press under the list that checks her in.

A Save is one transaction about one homework: its key is looked up, the homework is read,
both of its chains' heads are compared with the heads the card was drawn over, the card is
read, and then her one or two reports, the key with the digest of the card's answers, the
row the save wrote and the day's version all land, or nothing does. A Save never writes,
replaces or removes a check-in record, and neither does an Undo or a Stop. The day's
check-in is written by one press only, over exactly the list its page showed, once a day.

The check-in store and the record store share the household file, so reading and writing
the check-in's tables here, on the connection that holds the writer, puts each write in the
record store's ``comparing_and_writing`` block. Her reports are written by the record
store's own ``report_status`` and ``record_hand_in``, and taken back by its own
``undo_report`` and ``undo_hand_in``, which join that block. An answer from one of them that
is not the expected save or undo is raised inside the block, so everything written so far
is rolled back, and is handed to the caller as a plain result. An error a store raises is
never caught here: it rolls the block back and reaches the caller as the error it is.

A key has one outcome: saved, with a receipt that never changes, or stopped. The first to
commit decides, and the key is looked up before anything else is compared. A key kept for
a day before the cutoff, seven days before today, gives no receipt and offers and accepts
no Undo, whether or not the sweep has removed it yet. A saved key
answers its receipt only to the digest it was saved with: a hash the caller hands in, which
holds no answer. A saved row says whether it keeps its homework on its day's list: it does
when the save was stored on a school day while the homework was on that day's list, by a
rule or kept. Nothing here writes through the check-in store's own connection, and nothing
is kept between calls.
"""

import re
import secrets
import sqlite3
from collections.abc import Callable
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
    cannot_be_read,
    card_says,
    compare,
    is_school_day,
    row_of,
    row_words,
    todays_check_in,
)
from blossom.hand_in import HandInSaved, HandInUndone
from blossom.noticing import Everything, read_everything
from blossom.stores.check_in import LIST, SAVED, STOPPED, kept_from, kept_time
from blossom.stores.project_state import DONE, ProjectStateStore, Saved, Undone

KEY_BYTES: Final = 32
"""How many random bytes a save key is made from."""
KEY_SHAPE: Final = re.compile(r"[A-Za-z0-9_-]{43}")
"""A save key as it is made: 32 random bytes in URL-safe text."""
MOST_ROWS: Final = 500
"""The most rows this store reads from one list's page. A page's form is bounded lower where
it is read, in the routes, so this bound is met only by a caller that hands the store a page
of its own making."""

SETTLED: Final = "SELECT state, day, at, digest FROM check_in_saves WHERE save_key = ?"
"""What is kept under one key."""
SAVED_ROWS: Final = (
    "SELECT r.save_key, r.assignment_id, r.work_report_id, r.hand_in_event_id, r.undone_at, "
    "r.work_after, r.hand_in_after, r.kept, s.at "
    "FROM check_in_saved_rows r JOIN check_in_saves s ON s.save_key = r.save_key "
)
"""What every read of saved rows selects, in the order ``saved_row_from`` takes it."""
ROW_OF: Final = SAVED_ROWS + "WHERE r.save_key = ?"
"""The one row a saved key wrote."""
ROW_TO_UNDO: Final = (
    SAVED_ROWS
    + "WHERE r.save_key = ? AND r.assignment_id = ? AND s.state = ? AND r.undone_at IS NULL"
)
"""The row a saved key wrote for an assignment, while it is not taken back."""
NEWEST_OF: Final = (
    SAVED_ROWS
    + "WHERE r.assignment_id = ? AND s.state = ? AND r.undone_at IS NULL AND s.day >= ? "
    + "ORDER BY s.rowid DESC LIMIT 1"
)
"""The newest save of one assignment that is not taken back, from a day on."""
SAVED_ON: Final = SAVED_ROWS + "WHERE s.day = ? AND s.state = ? ORDER BY s.rowid DESC"
"""Every row the saves of one day wrote, newest save first."""
KEPT_ON: Final = (
    "SELECT DISTINCT r.assignment_id FROM check_in_saved_rows r "
    "JOIN check_in_saves s ON s.save_key = r.save_key "
    "WHERE s.day = ? AND s.state = ? AND r.kept = 1 AND r.undone_at IS NULL"
)
"""The assignments a day's saves keep on its list."""
RAISE_VERSION: Final = "UPDATE check_in_days SET version = version + 1 WHERE day = ?"
"""An accepted write's one raise of its day's check-in version."""


@dataclass(frozen=True)
class SavedRow:
    """The one homework a save wrote about: the ids of the reports it wrote, never their
    words."""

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
    kept: bool
    """Whether the save keeps its homework on its day's list: it was stored on a school day
    while the homework was on that day's list, by a rule or kept."""
    saved_at: datetime
    """When the save was written."""

    @property
    def parts(self) -> int:
        """How many reports the save wrote for the assignment: one or two."""
        return int(self.work_report_id is not None) + int(self.hand_in_event_id is not None)


@dataclass(frozen=True)
class Receipt:
    """What is kept for a saved key: its day, its time, the digest of its answers and the
    one row it wrote."""

    key: str
    day: date
    at: datetime
    digest: str
    """The digest of the answers the saved card held. It is a hash and holds no answer."""
    row: SavedRow


@dataclass(frozen=True)
class CheckInRecord:
    """A day's one check-in: the time of the first accepted press under the list."""

    day: date
    checked_in_at: datetime
    how: str
    """``list``: the button under the list, whichever word it carried."""


@dataclass(frozen=True)
class SaveWritten:
    """This call wrote the save."""

    receipt: Receipt


@dataclass(frozen=True)
class SavedAlready:
    """The key was saved before this call with these same answers; nothing was written."""

    receipt: Receipt


@dataclass(frozen=True)
class SavedOtherwise:
    """The key was saved before this call with other answers; nothing was written, and the
    receipt of that save is not given to these."""


@dataclass(frozen=True)
class KeyStopped:
    """The key is stopped: nothing was saved under it, and nothing ever is."""


@dataclass(frozen=True)
class NotKnown:
    """Nothing is kept under the key: no save and no stop has been committed."""


@dataclass(frozen=True)
class SaveExpired:
    """The key was kept for a day before the cutoff, seven days before today: it is read as
    absent, and no receipt of it is given, whether or not the sweep has removed it yet."""


@dataclass(frozen=True)
class Malformed:
    """The key is not one this application makes, or the form is not whole; nothing was
    compared or written."""


@dataclass(frozen=True)
class HomeworkGone:
    """The homework is not on record; nothing was written."""


@dataclass(frozen=True)
class HomeworkUnreadable:
    """The homework is on record, and her updates or her hand-in record cannot be read;
    nothing was written."""


@dataclass(frozen=True)
class HeadsMoved:
    """One of the homework's two chains has another head than the card was drawn over;
    nothing was written."""

    row: Row
    """The homework as it stands at this reading, with both heads."""


@dataclass(frozen=True)
class WordsMoved:
    """Both chains' heads are the ones the card was drawn over, and the homework's title,
    class or due words read otherwise than the card showed them; nothing was written."""

    row: Row
    """The homework as it stands at this reading."""


@dataclass(frozen=True)
class CardRefused:
    """The card says nothing or contradicts itself; nothing was written."""

    reason: str
    """``untouched``, ``two_finished`` or ``two_turn_ins``."""


@dataclass(frozen=True)
class NotSaved:
    """A report was answered as anything but saved, and everything was rolled back."""


@dataclass(frozen=True)
class ListChanged:
    """The page is of another day, or its rows are not today's list; nothing was written."""

    difference: Difference


@dataclass(frozen=True)
class NoCheckIn:
    """The day has no check-in to make: a weekend, or a list with no readable row."""


@dataclass(frozen=True)
class CheckedIn:
    """This press made the day's check-in."""

    record: CheckInRecord


@dataclass(frozen=True)
class CheckedInAlready:
    """The day had its check-in before this press; nothing was written."""

    record: CheckInRecord


@dataclass(frozen=True)
class TakenBack:
    """An Undo took back the reports one save wrote."""

    parts: int
    """How many reports were taken back: one or two."""


@dataclass(frozen=True)
class NotTakenBack:
    """An Undo that is stale, repeated or names nothing saved; nothing was written."""


SaveOutcome = (
    SaveWritten
    | SavedAlready
    | SavedOtherwise
    | KeyStopped
    | Malformed
    | HomeworkGone
    | HomeworkUnreadable
    | HeadsMoved
    | WordsMoved
    | CardRefused
    | NotSaved
)
"""Every way a Save ends."""
KeyOutcome = SavedAlready | SavedOtherwise | KeyStopped | NotKnown | Malformed
"""Everything a key can be asked to have come to."""
FinishOutcome = CheckedIn | CheckedInAlready | ListChanged | NoCheckIn | Malformed
"""Every way the press under the list ends."""


class _Unexpected(Exception):
    """A writer of the record answered with anything but the expected value: raised inside
    the transaction so that it is rolled back whole."""


def new_key() -> str:
    """A fresh save key for a card that is being drawn: random and URL-safe. It is kept
    nowhere until a Save or a Stop that save is committed under it."""
    return secrets.token_urlsafe(KEY_BYTES)


def well_formed(key: str) -> bool:
    """Whether ``key`` has the shape of a key this application makes."""
    return KEY_SHAPE.fullmatch(key) is not None


def page_is_whole(page: Page) -> bool:
    """Whether a list's page is whole and within bounds: each row once, and no more rows
    than the store reads."""
    shown = [row.assignment_id for row in page.rows]
    return len(shown) <= MOST_ROWS and len(set(shown)) == len(shown)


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
        assignment_id: str,
        inputs: CardInputs,
        *,
        work_head: str | None,
        hand_in_head: str | None,
        seen: str,
        digest: str,
        read: Callable[[], Everything],
        now: datetime,
        today: date,
    ) -> SaveOutcome:
        """Save what one homework's card says, once, in one transaction.

        ``work_head`` and ``hand_in_head`` are the heads of the homework's two chains that
        the card was drawn over, and ``digest`` is the digest of the card's answers, which
        is kept as handed in. ``seen`` is the digest of the row's words the card was drawn
        with. Under heads that compare equal, a row whose words for ``today`` have another
        digest is answered with the homework as it stands and nothing written.

        In this order, with the writer reserved: the key, which is refused when it is
        malformed or stopped, answers its receipt when it was saved with this digest, and
        says so when it was saved with another; the homework, read by ``read`` inside this
        same hold, which is gone when it is not on record and unreadable when it is on record
        while her updates or her hand-in record cannot be read; both heads, where either one
        differing from the card's is answered with the homework as it
        stands and nothing written; then
        what the card says over what stands, where a card that says nothing or contradicts
        itself is refused. Then the writes: the work report with the note that stands, the
        hand-in report with no note, the key with its digest, the saved row with the two
        statuses that stand after it and whether it keeps the homework on the day's list,
        and the day's version. The row keeps the homework exactly when ``today`` is a
        school day and the homework is on today's list at this reading, by a rule or kept.

        No check-in record is read or written. A report the record store answers as
        anything but saved rolls everything back and is answered as not saved. A refusal
        or an error of a store's own is raised with everything rolled back.
        """
        if not well_formed(key):
            return Malformed()
        try:
            card_says(None, None, inputs)
        except ValueError:
            return Malformed()
        try:
            with self._records.comparing_and_writing():
                settled = self._settled(key, digest)
                if not isinstance(settled, NotKnown):
                    return settled
                everything = read()
                kept = self._kept_on(today)
                row = row_of(everything, assignment_id, today, kept)
                if row is None:
                    if cannot_be_read(everything, assignment_id):
                        return HomeworkUnreadable()
                    return HomeworkGone()
                if (row.work_head, row.hand_in_head) != (work_head, hand_in_head):
                    return HeadsMoved(row)
                if row_words(row, today).seen != seen:
                    return WordsMoved(row)
                said = card_says(row.work, row.hand_in, inputs)
                if not isinstance(said, Intent):
                    return CardRefused(said.reason if isinstance(said, Refused) else UNTOUCHED)
                listed = todays_check_in(everything, today, kept).listed
                keeps = is_school_day(today) and assignment_id in listed
                work_id, hand_in_id = self._write_card(row, said, now, today)
                self._keep_key(key, SAVED, today, now, digest)
                self._keep_row(
                    key,
                    assignment_id,
                    work_id,
                    hand_in_id,
                    row.work if said.work is None else said.work,
                    row.hand_in if said.hand_in is None else said.hand_in,
                    keeps=keeps,
                )
                self._raise_version(today)
                return SaveWritten(self._receipt(key))
        except _Unexpected:
            return NotSaved()

    def _write_card(
        self, row: Row, said: Intent, now: datetime, today: date
    ) -> tuple[str | None, str | None]:
        """Write the card's reports through the record store's own writers, after the heads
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
                raise _Unexpected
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
                raise _Unexpected
            hand_in_id = handed.event.event_id
        return work_id, hand_in_id

    def finish(
        self, page: Page, *, read: Callable[[], Everything], now: datetime, today: date
    ) -> FinishOutcome:
        """Check her in over exactly the list the page showed, in one transaction.

        In this order, with the writer reserved: a page that is not whole is refused; a page
        of another day is answered with that difference alone; a day that is no school day,
        or whose list has no readable row, has no check-in to make; a day that has its
        check-in answers the standing one, whatever moved since; a page whose rows differ
        from today's list in any row, new, gone or changed by either head or by its words,
        kept rows among them, is answered with the differences. Only then are the day's
        record and its version written. No homework report, key or saved row is written.
        """
        if not page_is_whole(page):
            return Malformed()
        if page.day != today:
            return ListChanged(Difference(day=True))
        with self._records.comparing_and_writing():
            check_in = todays_check_in(read(), today, self._kept_on(today))
            if not (check_in.school_day and check_in.rows):
                return NoCheckIn()
            standing = self._record(today)
            if standing is not None:
                return CheckedInAlready(standing)
            difference = compare(page, check_in)
            if not difference.same:
                return ListChanged(difference)
            self._connection.execute(
                "INSERT INTO check_in_records VALUES (?, ?, ?)",
                (today.isoformat(), kept_time(now), LIST),
            )
            self._raise_version(today)
            return CheckedIn(self._record(today) or CheckInRecord(today, now, LIST))

    def stop(
        self, key: str, *, now: datetime, today: date
    ) -> SavedAlready | KeyStopped | Malformed:
        """Settle a key whose save is not known to have arrived. A saved key answers its
        receipt and nothing is written; a key with nothing kept becomes stopped; a stopped
        key stays stopped. One transaction, in the same single-writer order as a save."""
        if not well_formed(key):
            return Malformed()
        with self._records.comparing_and_writing():
            kept = self._connection.execute(SETTLED, (key,)).fetchone()
            if kept is None:
                self._keep_key(key, STOPPED, today, now, None)
                return KeyStopped()
            if str(kept[0]) != SAVED:
                return KeyStopped()
            return SavedAlready(self._receipt(key))

    def outcome(self, key: str, digest: str, today: date) -> KeyOutcome | SaveExpired:
        """What a key came to, for a card whose answers have this digest: its receipt when it
        was saved with them, that it was saved with others, that it is stopped, or that
        nothing is kept under it. A key kept for a day before ``kept_from(today)`` has
        expired, and its receipt is never given. Reads only."""
        if not well_formed(key):
            return Malformed()
        with self._records.reading():
            if self._expired(key, today):
                return SaveExpired()
            return self._settled(key, digest)

    def undo(
        self, key: str, assignment_id: str, *, now: datetime, today: date
    ) -> TakenBack | NotTakenBack | HomeworkUnreadable:
        """Take back what one save wrote, in one transaction.

        The homework must be readable, in her updates and in her hand-in record alike, and
        every report that save wrote must still be the head of its chain; then each is
        taken back by the record store's own undo, the row is marked, and the version of
        ``today`` is raised. Otherwise nothing is written: a part changed since, a row
        taken back already, and a key or an assignment with nothing saved all answer the
        same, and so does a save of a day before ``kept_from(today)``. A save that stands
        while its homework is on record and cannot be read is answered apart, as
        unreadable, with nothing written. An undo the record store answers as anything but
        undone rolls back the one before it. The day's check-in and every other assignment
        are left as they are.
        """
        if not well_formed(key):
            return NotTakenBack()
        try:
            with self._records.comparing_and_writing():
                if self._expired(key, today):
                    return NotTakenBack()
                row = self._row_to_undo(key, assignment_id)
                if row is None:
                    return NotTakenBack()
                if self._cannot_be_read(assignment_id):
                    return HomeworkUnreadable()
                if not self._heads_stand(row):
                    return NotTakenBack()
                if row.work_report_id is not None:
                    undone = self._records.undo_report(
                        assignment_id, row.work_report_id, now=now, today=today
                    )
                    if not isinstance(undone, Undone):
                        raise _Unexpected
                if row.hand_in_event_id is not None:
                    taken = self._records.undo_hand_in(
                        assignment_id, row.hand_in_event_id, now=now, today=today
                    )
                    if not isinstance(taken, HandInUndone):
                        raise _Unexpected
                self._connection.execute(
                    "UPDATE check_in_saved_rows SET undone_at = ? WHERE save_key = ?",
                    (kept_time(now), key),
                )
                self._raise_version(today)
                return TakenBack(row.parts)
        except _Unexpected:
            return NotTakenBack()

    def undo_parts(self, key: str, assignment_id: str, today: date) -> int:
        """How many reports an Undo of this saved row would take back at this reading, one
        or two, or 0 when it would not be accepted and so is not offered: a save that does
        not stand, one whose homework cannot be read, and one of a day before
        ``kept_from(today)``."""
        if not well_formed(key):
            return 0
        with self._records.reading():
            if self._expired(key, today):
                return 0
            row = self._row_to_undo(key, assignment_id)
            if row is None or self._cannot_be_read(assignment_id):
                return 0
            return row.parts if self._heads_stand(row) else 0

    def receipt(self, key: str, today: date) -> Receipt | None:
        """The receipt of a saved key, or ``None`` for a key that is stopped, has nothing
        kept, is malformed, or was saved on a day before ``kept_from(today)``."""
        if not well_formed(key):
            return None
        with self._records.reading():
            kept = self._connection.execute(SETTLED, (key,)).fetchone()
            if kept is None or str(kept[0]) != SAVED:
                return None
            if self._expired(key, today):
                return None
            return self._receipt(key)

    def newest_of(self, assignment_id: str, today: date) -> SavedRow | None:
        """The newest save of one homework that is not taken back, among the saves of the
        days from ``kept_from(today)`` on, or ``None`` when there is none."""
        oldest = kept_from(today).isoformat()
        with self._records.reading():
            values = self._connection.execute(NEWEST_OF, (assignment_id, SAVED, oldest)).fetchone()
        return None if values is None else saved_row_from(values)

    def saved_on(self, day: date) -> tuple[SavedRow, ...]:
        """Every row the saves of ``day`` wrote, newest save first, taken back or not: each
        with its key, its homework, when it was saved, whether it keeps the homework on the
        day's list and when it was taken back. No title and no answer is among them."""
        with self._records.reading():
            found = self._connection.execute(SAVED_ON, (day.isoformat(), SAVED)).fetchall()
        return tuple(saved_row_from(values) for values in found)

    def kept_on(self, day: date) -> frozenset[str]:
        """The homework the saves of ``day`` keep on its list: each assignment with a saved
        row of that day that is marked kept and not taken back."""
        with self._records.reading():
            return self._kept_on(day)

    def record(self, day: date) -> CheckInRecord | None:
        """The check-in of ``day``, or ``None`` when she has not checked in on it."""
        with self._records.reading():
            return self._record(day)

    def version(self, day: date) -> int:
        """The check-in version of ``day``: 0 with nothing kept."""
        with self._records.reading():
            kept = self._connection.execute(
                "SELECT version FROM check_in_days WHERE day = ?", (day.isoformat(),)
            ).fetchone()
        return 0 if kept is None else int(kept[0])

    def _expired(self, key: str, today: date) -> bool:
        """Whether a key is kept for a day before ``kept_from(today)``, read with the store
        held. A key with nothing kept has not expired."""
        kept = self._connection.execute(SETTLED, (key,)).fetchone()
        return kept is not None and date.fromisoformat(str(kept[1])) < kept_from(today)

    def _settled(self, key: str, digest: str) -> KeyOutcome:
        """What a key came to for answers of this digest, read with the store held."""
        kept = self._connection.execute(SETTLED, (key,)).fetchone()
        if kept is None:
            return NotKnown()
        if str(kept[0]) != SAVED:
            return KeyStopped()
        if kept[3] is None or str(kept[3]) != digest:
            return SavedOtherwise()
        return SavedAlready(self._receipt(key))

    def _receipt(self, key: str) -> Receipt:
        """The receipt of a key that is saved."""
        _, day, at, digest = self._connection.execute(SETTLED, (key,)).fetchone()
        row = self._connection.execute(ROW_OF, (key,)).fetchone()
        return Receipt(
            key=key,
            day=date.fromisoformat(str(day)),
            at=datetime.fromisoformat(str(at)),
            digest=str(digest),
            row=saved_row_from(row),
        )

    def _kept_on(self, day: date) -> frozenset[str]:
        found = self._connection.execute(KEPT_ON, (day.isoformat(), SAVED)).fetchall()
        return frozenset(str(one[0]) for one in found)

    def _record(self, day: date) -> CheckInRecord | None:
        kept = self._connection.execute(
            "SELECT checked_in_at, how FROM check_in_records WHERE day = ?", (day.isoformat(),)
        ).fetchone()
        if kept is None:
            return None
        return CheckInRecord(day, datetime.fromisoformat(str(kept[0])), str(kept[1]))

    def _keep_key(self, key: str, state: str, day: date, at: datetime, digest: str | None) -> None:
        """Keep a key with its outcome and the digest of its card's answers, inside the
        caller's transaction. A key kept already fails the insert, which rolls the
        transaction back."""
        self._connection.execute(
            "INSERT INTO check_in_saves VALUES (?, ?, ?, ?, ?)",
            (key, state, day.isoformat(), kept_time(at), digest),
        )

    def _keep_row(
        self,
        key: str,
        assignment_id: str,
        work_id: str | None,
        hand_in_id: str | None,
        work_after: str | None,
        hand_in_after: str | None,
        *,
        keeps: bool,
    ) -> None:
        """Keep the one row a save wrote, inside the caller's transaction."""
        self._connection.execute(
            "INSERT INTO check_in_saved_rows VALUES (?, ?, ?, ?, NULL, ?, ?, ?)",
            (key, assignment_id, work_id, hand_in_id, work_after, hand_in_after, int(keeps)),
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

    def _cannot_be_read(self, assignment_id: str) -> bool:
        """Whether the homework is on record while her updates or her hand-in record cannot
        be read, by the one reading every page is drawn from, with the store held."""
        everything = read_everything(self._records, self._records)
        return cannot_be_read(everything, assignment_id)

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
    """Build a saved row from one row of a read that selects ``SAVED_ROWS``."""
    key, name, work_id, hand_in_id, undone_at, work_after, hand_in_after, kept, saved_at = values
    return SavedRow(
        save_key=str(key),
        assignment_id=str(name),
        work_report_id=None if work_id is None else str(work_id),
        hand_in_event_id=None if hand_in_id is None else str(hand_in_id),
        undone_at=None if undone_at is None else datetime.fromisoformat(str(undone_at)),
        work_after=None if work_after is None else str(work_after),
        hand_in_after=None if hand_in_after is None else str(hand_in_after),
        kept=bool(kept),
        saved_at=datetime.fromisoformat(str(saved_at)),
    )
