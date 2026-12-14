# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in's writes: one Save is one transaction on the record's connection,
one key has one outcome, and an Undo takes back only what its save wrote.

Every step opens the file, does one thing and closes it, so nothing a step relies on is held
in memory, and what was written is read back from the tables through a connection of the
test's own.
"""

import pathlib
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from blossom import check_in
from blossom.authored_text import TextRefused
from blossom.check_in import CardInputs, Page
from blossom.clock import FrozenClock
from blossom.hand_in import NEXT_ACTION_MAX_LENGTH
from blossom.noticing import Everything, read_everything
from blossom.stores import check_in_saves
from blossom.stores.check_in import CheckInStore
from blossom.stores.check_in_saves import (
    CardsRefused,
    CheckInRecord,
    CheckInSaves,
    KeyStopped,
    ListChanged,
    Malformed,
    NoCheckIn,
    NotKnown,
    NotSaved,
    NotTakenBack,
    Receipt,
    SavedAlready,
    SaveWritten,
    TakenBack,
)
from blossom.stores.project_state import Assignment, AssignmentKind, ProjectStateStore

MONDAY = date(2026, 12, 14)
SATURDAY = date(2026, 12, 19)
AT = datetime(2026, 12, 15, 0, 3, tzinfo=UTC)
"""Monday afternoon where the household is, as an aware time."""
LATER = AT + timedelta(minutes=20)
MATH, HISTORY, SCIENCE, ART = "math", "history", "science", "art"
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a check-in may write: its own four and her two chains."""
STEP = "Put it in the tray"


def key(number: int) -> str:
    """A well-formed save key, the same for the same number."""
    return f"{number:043d}"


def homework(name: str, title: str, due: date | None) -> Assignment:
    """One made-up assignment."""
    return Assignment(
        assignment_id=name,
        course=name.title(),
        title=title,
        due_date=due,
        dependencies=[],
        reported_submission_status="not_started",
        kind=AssignmentKind.HOMEWORK,
    )


@contextmanager
def opened(path: pathlib.Path) -> Iterator[tuple[CheckInSaves, ProjectStateStore]]:
    """The file opened as a start opens it, and closed when the step is over."""
    clock = FrozenClock(AT, ZoneInfo("UTC"))
    records = ProjectStateStore.open(path, clock)
    tables = CheckInStore.open(path, clock)
    try:
        yield CheckInSaves(records), records
    finally:
        tables.close()
        records.close()


@pytest.fixture
def path(tmp_path: pathlib.Path) -> pathlib.Path:
    """A file with three assignments in Monday's plan and nothing said about them."""
    made = tmp_path / "record.sqlite3"
    with opened(made) as (_, records):
        records.put_on_record(
            [
                homework(MATH, "Fractions practice sheet", MONDAY),
                homework(HISTORY, "Bronze age timeline", MONDAY + timedelta(days=1)),
                homework(SCIENCE, "Plant growth notes", MONDAY + timedelta(days=3)),
            ],
            {},
        )
    return made


def dump(path: pathlib.Path) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a check-in may write, read through a connection of its own."""
    with sqlite3.connect(path) as raw:
        return {
            table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
            for table in TABLES
        }


def chains(path: pathlib.Path) -> dict[str, list[tuple[object, ...]]]:
    """Her two chains as the tables hold them: each event's assignment, operation and words."""
    with sqlite3.connect(path) as raw:
        return {
            "work": raw.execute(
                "SELECT assignment_id, operation, status, note FROM student_reports ORDER BY rowid"
            ).fetchall(),
            "hand_in": raw.execute(
                "SELECT assignment_id, operation, state, next_action FROM hand_in_events "
                "ORDER BY sequence"
            ).fetchall(),
        }


def reading(records: ProjectStateStore, *also: str) -> Everything:
    """The whole record at one reading."""
    return read_everything(records, records, also=also)


def page_from(everything: Everything, version: int, *off: str, day: date = MONDAY) -> Page:
    """The page one reading of the record draws, with these rows picked off the list."""
    off_list = []
    for name in off:
        row = check_in.row_of(everything, name, day)
        assert row is not None
        off_list.append(check_in.shown_row(row, day))
    return Page(
        day=day,
        version=version,
        rows=tuple(
            check_in.shown_row(row, day) for row in check_in.todays_check_in(everything, day).rows
        ),
        picked=(),
        off_list=tuple(off_list),
    )


def page(path: pathlib.Path, *off: str, day: date = MONDAY) -> Page:
    """The page drawn from the file as it is."""
    with opened(path) as (saves, records):
        return page_from(reading(records, *off), saves.version(day), *off, day=day)


def card(
    *,
    finished: bool = False,
    not_finished: bool = False,
    quick: str | None = None,
    more: str | None = None,
    next_step: str | None = None,
) -> CardInputs:
    """What one drawn card of a form carried."""
    return CardInputs(
        drawn=True,
        finished=finished,
        not_finished=not_finished,
        quick=quick,
        more=more,
        next_step=next_step,
    )


def save(
    path: pathlib.Path,
    number: int,
    shown: Page,
    cards: Mapping[str, CardInputs],
    *,
    now: datetime = AT,
    today: date = MONDAY,
    read: Callable[[], Everything] | None = None,
    correction: bool = False,
    sitting: str | None = None,
) -> object:
    """One Save on a file opened for it: the page with these cards picked, through the
    day's list unless it is said to be a correction."""
    picked = Page(shown.day, shown.version, shown.rows, tuple(cards), shown.off_list)
    with opened(path) as (saves, records):
        return saves.save(
            key(number),
            picked,
            cards,
            correction=correction,
            sitting=sitting,
            read=read or (lambda: reading(records, *cards)),
            now=now,
            today=today,
        )


def all_good(
    path: pathlib.Path, number: int, shown: Page, *, now: datetime = AT, today: date = MONDAY
) -> object:
    """One All good! on a file opened for it."""
    with opened(path) as (saves, records):
        return saves.all_good(
            key(number), shown, sitting=None, read=lambda: reading(records), now=now, today=today
        )


def stop(path: pathlib.Path, number: int) -> object:
    """One Stop that save on a file opened for it."""
    with opened(path) as (saves, _):
        return saves.stop(key(number), now=AT, today=MONDAY)


def undo(path: pathlib.Path, number: int, name: str, *, now: datetime = LATER) -> object:
    """One Undo on a file opened for it."""
    with opened(path) as (saves, _):
        return saves.undo(key(number), name, now=now, today=MONDAY)


def undo_parts(path: pathlib.Path, number: int, name: str) -> int:
    """How many parts an Undo of this saved row would take back; none when it is not offered."""
    with opened(path) as (saves, _):
        return saves.undo_parts(key(number), name)


def written(outcome: object) -> Receipt:
    """The receipt of a save that was written by this very call."""
    assert isinstance(outcome, SaveWritten), outcome
    return outcome.receipt


def said_elsewhere(path: pathlib.Path, name: str, status: str, note: str | None = None) -> str:
    """A work report made outside the check-in, after whatever stands; its id."""
    with opened(path) as (_, records):
        reports = records.student_reports(name)
        result = records.report_status(
            name,
            "done" if status == "done" else "not_yet",
            note,
            expected_head=reports[-1].report_id if reports else None,
            now=AT,
            today=MONDAY,
        )
    return str(result.report.report_id)  # type: ignore[union-attr]


def turn_in_elsewhere(path: pathlib.Path, name: str, state: str, step: str | None = None) -> None:
    """A hand-in report made outside the check-in, after whatever stands."""
    with opened(path) as (_, records):
        chain = records.hand_in_chains([name]).get(name, [])
        records.record_hand_in(
            name,
            state,  # type: ignore[arg-type]
            step,
            None,
            expected_head=chain[-1].event_id if chain else None,
            now=AT,
            today=MONDAY,
        )


# ------------------------------------------------------------------------ one write


def test_a_save_writes_its_reports_its_key_its_rows_the_version_and_the_record(
    path: pathlib.Path,
) -> None:
    before = dump(path)

    outcome = save(
        path,
        1,
        page(path),
        {MATH: card(finished=True, quick="turned_in"), SCIENCE: card(more="unknown")},
    )

    receipt = written(outcome)
    after = dump(path)
    assert chains(path) == {
        "work": [(MATH, "report", "done", None)],
        "hand_in": [(MATH, "report", "turned_in", None), (SCIENCE, "report", "unknown", None)],
    }
    work_id = after["student_reports"][0][0]
    with sqlite3.connect(path) as raw:
        math_event, science_event = (
            str(name)
            for (name,) in raw.execute("SELECT event_id FROM hand_in_events ORDER BY sequence")
        )
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 1)]
    assert after["check_in_records"] == [(MONDAY.isoformat(), AT.isoformat(), "save")]
    assert after["check_in_saves"] == [
        (key(1), "saved", MONDAY.isoformat(), AT.isoformat(), "save", None, None)
    ]
    assert after["check_in_saved_rows"] == [
        (key(1), MATH, work_id, math_event, None, "done", "turned_in"),
        (key(1), SCIENCE, None, science_event, None, None, "unknown"),
    ]
    assert before["check_in_saves"] == []
    assert (receipt.key, receipt.day, receipt.at, receipt.how) == (key(1), MONDAY, AT, "save")
    assert [
        (row.assignment_id, row.work_report_id, row.hand_in_event_id, row.undone_at)
        for row in receipt.rows
    ] == [(MATH, work_id, math_event, None), (SCIENCE, None, science_event, None)]
    assert isinstance(outcome, SaveWritten)
    assert outcome.record == CheckInRecord(MONDAY, AT, "save")
    with opened(path) as (saves, _):
        assert saves.receipt(key(1)) == receipt
        assert saves.outcome(key(1)) == SavedAlready(receipt)
        assert saves.record(MONDAY) == CheckInRecord(MONDAY, AT, "save")
        assert saves.version(MONDAY) == 1


def test_a_hand_in_answer_writes_nothing_to_the_work_chain_and_a_work_answer_nothing_to_the_other(
    path: pathlib.Path,
) -> None:
    written(save(path, 1, page(path), {MATH: card(more="turned_in")}))
    assert chains(path) == {"work": [], "hand_in": [(MATH, "report", "turned_in", None)]}

    written(save(path, 2, page(path), {HISTORY: card(not_finished=True)}))

    assert chains(path) == {
        "work": [(HISTORY, "report", "not_yet", None)],
        "hand_in": [(MATH, "report", "turned_in", None)],
    }


def test_a_note_that_stood_goes_with_a_work_report_and_a_next_step_with_still_to_turn_in(
    path: pathlib.Path,
) -> None:
    said_elsewhere(path, MATH, "not_yet", "pages 3 to 5")

    written(
        save(
            path,
            1,
            page(path),
            {MATH: card(finished=True, quick="needs_hand_in", next_step=STEP)},
        )
    )

    assert chains(path) == {
        "work": [
            (MATH, "report", "not_yet", "pages 3 to 5"),
            (MATH, "report", "done", "pages 3 to 5"),
        ],
        "hand_in": [(MATH, "report", "needs_hand_in", STEP)],
    }


def test_the_second_of_two_reports_conflicting_rolls_back_the_first(path: pathlib.Path) -> None:
    shown = page(path)
    with opened(path) as (_, records):
        stale = reading(records)
    said_elsewhere(path, HISTORY, "not_yet")
    before = dump(path)

    outcome = save(
        path,
        1,
        shown,
        {MATH: card(finished=True), HISTORY: card(finished=True)},
        read=lambda: stale,
    )

    assert outcome == NotSaved(HISTORY)
    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1)) == NotKnown()


@pytest.mark.parametrize("earlier_card", [False, True])
def test_a_turn_in_report_refused_after_its_cards_work_report_rolls_everything_back(
    path: pathlib.Path, earlier_card: bool
) -> None:
    shown = page(path)
    with opened(path) as (_, records):
        stale = reading(records)
    turn_in_elsewhere(path, HISTORY, "not_required")
    before = dump(path)
    before_chains = chains(path)
    cards = {MATH: card(finished=True)} if earlier_card else {}

    outcome = save(
        path,
        1,
        shown,
        {**cards, HISTORY: card(finished=True, quick="turned_in")},
        read=lambda: stale,
    )

    assert outcome == NotSaved(HISTORY)
    assert dump(path) == before
    assert chains(path) == before_chains
    with opened(path) as (saves, _):
        assert saves.outcome(key(1)) == NotKnown()


def test_an_error_after_the_homework_writes_and_before_the_key_rolls_all_back(
    path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = page(path)
    before = dump(path)
    seen: list[int] = []

    def failing(self: CheckInSaves, *args: object) -> None:
        seen.append(len(self._records.student_reports(MATH)))
        msg = "made-up failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(CheckInSaves, "_keep_key", failing)

    with pytest.raises(RuntimeError, match="made-up failure"):
        save(path, 1, shown, {MATH: card(finished=True, quick="turned_in")})

    assert seen == [1]
    assert dump(path) == before
    monkeypatch.undo()
    written(save(path, 1, shown, {MATH: card(finished=True, quick="turned_in")}))


def test_a_next_step_the_record_will_not_keep_is_raised_and_rolls_the_other_cards_back(
    path: pathlib.Path,
) -> None:
    said_elsewhere(path, HISTORY, "done")
    shown = page(path)
    before = dump(path)
    too_long = "x" * (NEXT_ACTION_MAX_LENGTH + 1)

    with pytest.raises(TextRefused):
        save(
            path,
            1,
            shown,
            {
                MATH: card(finished=True),
                HISTORY: card(finished=True, quick="needs_hand_in", next_step=too_long),
            },
        )

    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1)) == NotKnown()


def test_untouched_or_contradicting_cards_refuse_the_whole_save(path: pathlib.Path) -> None:
    before = dump(path)

    outcome = save(
        path,
        1,
        page(path),
        {
            MATH: card(finished=True),
            HISTORY: card(),
            SCIENCE: card(finished=True, not_finished=True),
        },
    )

    assert outcome == CardsRefused(
        ((HISTORY, check_in.UNTOUCHED), (SCIENCE, check_in.TWO_FINISHED))
    )
    assert save(path, 2, page(path), {MATH: card(quick="turned_in")}) == CardsRefused(
        ((MATH, check_in.UNTOUCHED),)
    )
    assert dump(path) == before


def test_a_form_that_is_not_whole_is_refused_before_anything_is_compared(
    path: pathlib.Path,
) -> None:
    shown = page(path)
    before = dump(path)
    twice = Page(shown.day, shown.version, (*shown.rows, shown.rows[0]), (), ())
    never_shown = Page(shown.day, shown.version, shown.rows, (ART,), ())

    with opened(path) as (saves, records):

        def read() -> Everything:
            return reading(records)

        ordinary = {MATH: card(finished=True)}
        refused = [
            saves.save(
                "short",
                shown,
                ordinary,
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.save(
                key(1) + "/",
                shown,
                ordinary,
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.save(
                key(1),
                shown,
                ordinary,
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.save(
                key(1),
                twice,
                ordinary,
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.save(
                key(1),
                never_shown,
                {ART: card()},
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.save(
                key(1),
                Page(shown.day, shown.version, shown.rows, (MATH,), ()),
                {},
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.save(
                key(1),
                Page(shown.day, shown.version, shown.rows, (MATH,), ()),
                {MATH: card(more="maybe")},
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            ),
            saves.all_good("not a key", shown, sitting=None, read=read, now=AT, today=MONDAY),
            saves.stop("not a key", now=AT, today=MONDAY),
            saves.outcome("not a key"),
        ]

    assert refused == [Malformed()] * len(refused)
    assert dump(path) == before


# ------------------------------------------------------------------ one key, one outcome


def test_the_same_key_twice_answers_its_receipt_and_writes_nothing(path: pathlib.Path) -> None:
    shown = page(path)
    receipt = written(save(path, 1, shown, {MATH: card(finished=True)}))
    after = dump(path)

    again = save(path, 1, shown, {MATH: card(finished=True)}, now=LATER)
    other = save(path, 1, page(path), {HISTORY: card(finished=True)}, now=LATER)
    tomorrow = save(path, 1, shown, {MATH: card(finished=True)}, today=MONDAY + timedelta(days=1))

    assert again == other == tomorrow == SavedAlready(receipt)
    assert all_good(path, 1, page(path)) == SavedAlready(receipt)
    assert dump(path) == after


def test_a_stop_before_a_save_refuses_the_key_for_good(path: pathlib.Path) -> None:
    shown = page(path)

    assert stop(path, 1) == KeyStopped()

    assert dump(path)["check_in_saves"] == [
        (key(1), "stopped", MONDAY.isoformat(), AT.isoformat(), None, None, None)
    ]
    after = dump(path)
    assert save(path, 1, shown, {MATH: card(finished=True)}) == KeyStopped()
    assert all_good(path, 1, shown) == KeyStopped()
    assert stop(path, 1) == KeyStopped()
    with opened(path) as (saves, _):
        assert saves.outcome(key(1)) == KeyStopped()
        assert saves.receipt(key(1)) is None
        assert saves.record(MONDAY) is None
    assert dump(path) == after
    written(save(path, 2, shown, {MATH: card(finished=True)}))


def test_a_stop_after_a_save_answers_its_receipt_and_stops_nothing(path: pathlib.Path) -> None:
    receipt = written(save(path, 1, page(path), {MATH: card(finished=True)}))
    after = dump(path)

    assert stop(path, 1) == SavedAlready(receipt)
    assert dump(path) == after


def test_an_outcome_only_reads(path: pathlib.Path) -> None:
    before = dump(path)

    with opened(path) as (saves, _):
        assert saves.outcome(key(7)) == NotKnown()
        assert saves.receipt(key(7)) is None
        assert saves.version(MONDAY) == 0
        assert saves.saved_on(MONDAY) == ()
        assert saves.undo_parts(key(7), MATH) == 0

    assert dump(path) == before
    written(save(path, 7, page(path), {MATH: card(finished=True)}))


@pytest.mark.parametrize("first", ["the save", "the stop"])
def test_a_save_and_a_stop_released_together_settle_by_the_first_to_commit(
    path: pathlib.Path, first: str
) -> None:
    shown = page(path)
    picked = Page(shown.day, shown.version, shown.rows, (MATH,), ())
    start, in_save, stopped = threading.Event(), threading.Event(), threading.Event()
    results: dict[str, object] = {}

    with opened(path) as (saves, records):

        def read() -> Everything:
            everything = reading(records)
            in_save.set()
            return everything

        def saving() -> None:
            assert start.wait(10)
            if first == "the stop":
                assert stopped.wait(10)
            results["save"] = saves.save(
                key(1),
                picked,
                {MATH: card(finished=True)},
                correction=False,
                sitting=None,
                read=read,
                now=AT,
                today=MONDAY,
            )

        def stopping() -> None:
            assert start.wait(10)
            if first == "the save":
                assert in_save.wait(10)
            results["stop"] = saves.stop(key(1), now=LATER, today=MONDAY)
            stopped.set()

        threads = [threading.Thread(target=saving), threading.Thread(target=stopping)]
        for thread in threads:
            thread.start()
        start.set()
        for thread in threads:
            thread.join(20)
        assert not any(thread.is_alive() for thread in threads)

    after = dump(path)
    if first == "the save":
        receipt = written(results["save"])
        assert results["stop"] == SavedAlready(receipt)
        assert [row[:2] for row in after["check_in_saves"]] == [(key(1), "saved")]
        assert chains(path)["work"] == [(MATH, "report", "done", None)]
    else:
        assert results == {"save": KeyStopped(), "stop": KeyStopped()}
        assert [row[:2] for row in after["check_in_saves"]] == [(key(1), "stopped")]
        assert chains(path) == {"work": [], "hand_in": []}
        assert after["check_in_records"] == []


# ------------------------------------------------------------------------- never unseen


def test_two_saves_from_two_pages_of_one_version_save_once(path: pathlib.Path) -> None:
    one, two = page(path), page(path)
    assert one == two
    written(save(path, 1, one, {MATH: card(finished=True)}))
    after = dump(path)

    late = save(path, 2, two, {HISTORY: card(finished=True)})

    assert isinstance(late, ListChanged)
    assert (late.difference.version, late.difference.changed) == (True, (MATH,))
    assert dump(path) == after
    with opened(path) as (saves, _):
        assert saves.outcome(key(2)) == NotKnown()


def test_a_late_save_after_a_fresh_one_writes_nothing(path: pathlib.Path) -> None:
    original = page(path)
    written(save(path, 2, page(path), {MATH: card(not_finished=True)}))
    after = dump(path)

    late = save(path, 1, original, {MATH: card(finished=True)}, now=LATER)

    assert isinstance(late, ListChanged)
    assert late.difference.changed == (MATH,)
    assert dump(path) == after
    assert chains(path)["work"] == [(MATH, "report", "not_yet", None)]


def test_a_page_of_another_day_writes_nothing_and_says_the_day_differs(
    path: pathlib.Path,
) -> None:
    shown = page(path)
    before = dump(path)
    tuesday = MONDAY + timedelta(days=1)

    late = save(path, 1, shown, {MATH: card(finished=True)}, today=tuesday)
    good = all_good(path, 2, shown, today=tuesday)

    assert isinstance(late, ListChanged)
    assert isinstance(good, ListChanged)
    assert (late.difference.day, good.difference.day) == (True, True)
    assert dump(path) == before


def test_all_good_writes_one_record_and_no_homework_report(path: pathlib.Path) -> None:
    outcome = all_good(path, 1, page(path))

    receipt = written(outcome)
    after = dump(path)
    assert (receipt.how, receipt.rows) == ("all_good", ())
    assert after["check_in_records"] == [(MONDAY.isoformat(), AT.isoformat(), "all_good")]
    assert after["check_in_saves"] == [
        (key(1), "saved", MONDAY.isoformat(), AT.isoformat(), "all_good", None, None)
    ]
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 1)]
    assert after["check_in_saved_rows"] == []
    assert chains(path) == {"work": [], "hand_in": []}


def test_all_good_never_covers_work_added_after_the_page(path: pathlib.Path) -> None:
    shown = page(path)
    with opened(path) as (_, records):
        records.put_on_record([homework(ART, "Color wheel sketch", None)], {})
    before = dump(path)

    outcome = all_good(path, 1, shown)

    assert isinstance(outcome, ListChanged)
    assert (outcome.difference.new, outcome.difference.changed) == ((ART,), ())
    assert dump(path) == before
    written(all_good(path, 2, page(path)))


def test_all_good_on_a_day_with_no_check_in_writes_nothing(path: pathlib.Path) -> None:
    before = dump(path)

    assert all_good(path, 1, page(path, day=SATURDAY), today=SATURDAY) == NoCheckIn()
    assert dump(path) == before


# ------------------------------------------------------------------ one check-in a day


def test_the_first_time_survives_later_saves_an_undo_and_all_good(path: pathlib.Path) -> None:
    written(all_good(path, 1, page(path)))
    first = CheckInRecord(MONDAY, AT, "all_good")

    written(save(path, 2, page(path), {MATH: card(finished=True)}, now=LATER))
    assert undo(path, 2, MATH, now=LATER + timedelta(minutes=1)) == TakenBack(1)
    before = dump(path)
    again = all_good(path, 3, page(path), now=LATER + timedelta(minutes=2))

    assert isinstance(again, SaveWritten)
    assert again.record == first
    after = dump(path)
    assert after["check_in_records"] == [(MONDAY.isoformat(), AT.isoformat(), "all_good")]
    assert after["check_in_saves"][-1][:2] == (key(3), "saved")
    assert {name: rows for name, rows in after.items() if name != "check_in_saves"} == {
        name: rows for name, rows in before.items() if name != "check_in_saves"
    }
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 3)]


def test_a_save_on_a_weekend_of_work_off_the_list_checks_nobody_in(path: pathlib.Path) -> None:
    shown = page(path, MATH, day=SATURDAY)
    assert shown.rows == ()

    written(save(path, 1, shown, {MATH: card(more="turned_in")}, today=SATURDAY))

    after = dump(path)
    assert after["check_in_records"] == []
    assert after["check_in_days"] == [(SATURDAY.isoformat(), None, 1)]
    assert chains(path)["hand_in"] == [(MATH, "report", "turned_in", None)]


# ---------------------------------------------------------------------------------- undo


def test_an_undo_of_one_part_takes_back_that_part_and_leaves_the_rest(
    path: pathlib.Path,
) -> None:
    written(save(path, 1, page(path), {MATH: card(finished=True), HISTORY: card(finished=True)}))
    assert undo_parts(path, 1, MATH) == 1

    assert undo(path, 1, MATH) == TakenBack(1)

    after = dump(path)
    assert chains(path)["work"] == [
        (MATH, "report", "done", None),
        (HISTORY, "report", "done", None),
        (MATH, "undo", None, None),
    ]
    assert [(row[1], row[4]) for row in after["check_in_saved_rows"]] == [
        (MATH, LATER.isoformat()),
        (HISTORY, None),
    ]
    assert after["check_in_records"] == [(MONDAY.isoformat(), AT.isoformat(), "save")]
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 2)]
    assert undo_parts(path, 1, HISTORY) == 1
    with opened(path) as (saves, _):
        assert [row.assignment_id for row in saves.saved_on(MONDAY)] == [HISTORY]


def test_undo_both_takes_back_both_parts_together(path: pathlib.Path) -> None:
    written(save(path, 1, page(path), {MATH: card(finished=True, quick="turned_in")}))
    assert undo_parts(path, 1, MATH) == 2

    assert undo(path, 1, MATH) == TakenBack(2)

    assert chains(path) == {
        "work": [(MATH, "report", "done", None), (MATH, "undo", None, None)],
        "hand_in": [(MATH, "report", "turned_in", None), (MATH, "undo", None, None)],
    }


def test_a_stale_or_repeated_undo_writes_nothing(path: pathlib.Path) -> None:
    written(save(path, 1, page(path), {MATH: card(finished=True, quick="turned_in")}))
    assert undo(path, 1, MATH) == TakenBack(2)
    after = dump(path)

    assert undo_parts(path, 1, MATH) == 0
    assert undo(path, 1, MATH) == NotTakenBack()
    assert undo(path, 1, HISTORY) == NotTakenBack()
    assert undo(path, 9, MATH) == NotTakenBack()
    assert undo(path, 1, "nothing on record") == NotTakenBack()
    with opened(path) as (saves, _):
        assert saves.undo("not a key", MATH, now=LATER, today=MONDAY) == NotTakenBack()
    assert dump(path) == after


def test_after_a_later_correction_of_one_part_the_two_part_undo_is_gone(
    path: pathlib.Path,
) -> None:
    written(save(path, 1, page(path), {MATH: card(finished=True, quick="turned_in")}))
    written(save(path, 2, page(path, MATH), {MATH: card(finished=True, more="not_required")}))
    after = dump(path)

    assert undo_parts(path, 1, MATH) == 0
    assert undo(path, 1, MATH) == NotTakenBack()
    assert dump(path) == after
    assert undo_parts(path, 2, MATH) == 1
    with opened(path) as (saves, _):
        assert [(row.save_key, row.assignment_id) for row in saves.saved_on(MONDAY)] == [
            (key(2), MATH)
        ]
    assert undo(path, 2, MATH) == TakenBack(1)
    assert chains(path)["hand_in"] == [
        (MATH, "report", "turned_in", None),
        (MATH, "report", "not_required", None),
        (MATH, "undo", "turned_in", None),
    ]
    assert undo_parts(path, 1, MATH) == 0


def test_a_part_changed_outside_the_check_in_ends_the_undo_of_the_whole_row(
    path: pathlib.Path,
) -> None:
    written(save(path, 1, page(path), {MATH: card(finished=True, quick="turned_in")}))
    turn_in_elsewhere(path, MATH, "unknown")
    after = dump(path)

    assert undo_parts(path, 1, MATH) == 0
    assert undo(path, 1, MATH) == NotTakenBack()
    assert dump(path) == after


def test_an_undo_brings_an_earlier_next_step_back_whole_and_a_new_report_never_does(
    path: pathlib.Path,
) -> None:
    said_elsewhere(path, SCIENCE, "done")
    turn_in_elsewhere(path, SCIENCE, "needs_hand_in", STEP)
    written(save(path, 1, page(path), {SCIENCE: card(finished=True, more="unknown")}))

    assert undo(path, 1, SCIENCE) == TakenBack(1)

    assert chains(path)["hand_in"][-1] == (SCIENCE, "undo", "needs_hand_in", STEP)
    with opened(path) as (_, records):
        standing = reading(records).hand_ins[SCIENCE]
    assert (standing.state, standing.next_action) == ("needs_hand_in", STEP)
    written(save(path, 2, page(path), {SCIENCE: card(finished=True, more="unknown")}))
    written(save(path, 3, page(path), {SCIENCE: card(finished=True, quick="needs_hand_in")}))
    assert chains(path)["hand_in"][-1] == (SCIENCE, "report", "needs_hand_in", None)
    assert undo(path, 3, SCIENCE) == TakenBack(1)
    assert undo_parts(path, 2, SCIENCE) == 0
    assert len(chains(path)["work"]) == 1


def test_the_days_saved_rows_are_newest_save_first_and_one_for_each_assignment(
    path: pathlib.Path,
) -> None:
    written(save(path, 1, page(path), {MATH: card(finished=True), HISTORY: card(finished=True)}))
    written(save(path, 2, page(path), {SCIENCE: card(not_finished=True)}, now=LATER))
    written(save(path, 3, page(path), {MATH: card(finished=True, quick="unknown")}, now=LATER))

    with opened(path) as (saves, _):
        rows = saves.saved_on(MONDAY)
        elsewhere = saves.saved_on(MONDAY + timedelta(days=1))

    assert [(row.save_key, row.assignment_id) for row in rows] == [
        (key(3), MATH),
        (key(2), SCIENCE),
        (key(1), HISTORY),
    ]
    assert [row.saved_at for row in rows] == [LATER, LATER, AT]
    assert elsewhere == ()


def test_a_new_key_is_well_formed_and_never_the_same_twice() -> None:
    made = {check_in_saves.new_key() for _ in range(50)}

    assert len(made) == 50
    assert all(check_in_saves.well_formed(one) and len(one) == 43 for one in made)
    assert not check_in_saves.well_formed(key(1)[:-1])
    assert not check_in_saves.well_formed(key(1)[:-1] + "=")
    assert not check_in_saves.well_formed(key(1) + "\n")
