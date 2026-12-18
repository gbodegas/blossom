# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in's writes: a Save is one homework in one transaction on the
record's connection, one key has one outcome, an Undo takes back only what its save wrote,
and only the list's own press makes the day's check-in.

Every step opens the file, does one thing and closes it, so nothing a step relies on is held
in memory, and what was written is read back from the tables through a connection of the
test's own.
"""

import pathlib
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from blossom import check_in
from blossom.authored_text import TextRefused
from blossom.check_in import CardInputs, Difference, Page
from blossom.clock import FrozenClock
from blossom.hand_in import NEXT_ACTION_MAX_LENGTH
from blossom.noticing import Everything, read_everything
from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.stores import check_in_saves
from blossom.stores.check_in import CheckInStore
from blossom.stores.check_in_saves import (
    CardRefused,
    CheckedIn,
    CheckedInAlready,
    CheckInRecord,
    CheckInSaves,
    HeadsMoved,
    HomeworkGone,
    KeyStopped,
    ListChanged,
    Malformed,
    NoCheckIn,
    NotKnown,
    NotSaved,
    NotTakenBack,
    Receipt,
    SavedAlready,
    SavedOtherwise,
    SaveWritten,
    TakenBack,
    WordsMoved,
)
from blossom.stores.drafts import StoreBusy, WriterBusy
from blossom.stores.project_state import (
    Assignment,
    AssignmentKind,
    CouldNotSave,
    ProjectStateStore,
)

MONDAY = date(2026, 12, 14)
TUESDAY = MONDAY + timedelta(days=1)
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
DONE_AND_IN = CardInputs(
    drawn=True, finished=True, not_finished=False, quick="turned_in", more=None
)
"""A card that says Done and Turned in."""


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


def dump(path: pathlib.Path) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a check-in may write, read through a connection of its own."""
    with sqlite3.connect(path) as raw:
        return {
            table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
            for table in TABLES
        }


def chains(path: pathlib.Path, name: str = MATH) -> dict[str, list[tuple[object, ...]]]:
    """One assignment's two chains as the tables hold them: each event's operation and words."""
    with sqlite3.connect(path) as raw:
        return {
            "work": raw.execute(
                "SELECT operation, status, note FROM student_reports WHERE assignment_id = ? "
                "ORDER BY rowid",
                (name,),
            ).fetchall(),
            "hand_in": raw.execute(
                "SELECT operation, state, next_action FROM hand_in_events "
                "WHERE assignment_id = ? ORDER BY sequence",
                (name,),
            ).fetchall(),
        }


def reading(records: ProjectStateStore) -> Everything:
    """The whole record at one reading."""
    return read_everything(records, records)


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


@pytest.fixture
def path(tmp_path: pathlib.Path) -> pathlib.Path:
    """A file with three assignments in Monday's plan and nothing said about them, and one
    from long before that is Done and turned in, so no rule lists it."""
    made = tmp_path / "record.sqlite3"
    with opened(made) as (_, records):
        records.put_on_record(
            [
                homework(MATH, "Fractions practice sheet", MONDAY),
                homework(HISTORY, "Bronze age timeline", TUESDAY),
                homework(SCIENCE, "Plant growth notes", MONDAY + timedelta(days=3)),
                homework(ART, "Color wheel sketch", MONDAY - timedelta(days=40)),
            ],
            {},
        )
    said_elsewhere(made, ART, "done")
    turn_in_elsewhere(made, ART, "turned_in")
    return made


def todays(path: pathlib.Path, day: date = MONDAY) -> check_in.CheckIn:
    """The day's list read from the file as it is, kept rows among it."""
    with opened(path) as (saves, records):
        return check_in.todays_check_in(reading(records), day, saves.kept_on(day))


def listed(path: pathlib.Path, day: date = MONDAY) -> list[tuple[str, str | None, bool]]:
    """Each row of the day's list: its id, its rule and whether it is kept."""
    return [(row.assignment_id, row.rule, row.kept) for row in todays(path, day).rows]


def names(path: pathlib.Path, day: date = MONDAY) -> list[str]:
    """The ids of the day's list, in its order."""
    return [row.assignment_id for row in todays(path, day).rows]


def page(path: pathlib.Path, day: date = MONDAY) -> Page:
    """The list's page drawn from the file as it is."""
    return Page(day, tuple(check_in.shown_row(row, day) for row in todays(path, day).rows))


def heads(path: pathlib.Path, name: str) -> tuple[str | None, str | None]:
    """Both chains' heads of one assignment, as a card drawn from the file carries them."""
    with opened(path) as (_, records):
        row = check_in.row_of(reading(records), name, MONDAY)
    assert row is not None
    return row.work_head, row.hand_in_head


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


def digest_of(name: str, inputs: CardInputs) -> str:
    """The digest of a card's answers, by the application's own function."""
    work = "done" if inputs.finished else ("not_yet" if inputs.not_finished else None)
    return check_in.answers_digest(name, work, inputs.quick or inputs.more, inputs.next_step)


def save(
    path: pathlib.Path,
    number: int,
    name: str = MATH,
    inputs: CardInputs = DONE_AND_IN,
    *,
    drawn: tuple[str | None, str | None] | None = None,
    now: datetime = AT,
    today: date = MONDAY,
    read: Callable[[], Everything] | None = None,
    words: str | None = None,
) -> object:
    """One Save of one homework's card on a file opened for it. The card is drawn over the
    heads that stand unless ``drawn`` gives the heads of an earlier drawing, and with the
    words that stand unless ``words`` gives the digest of an earlier drawing's."""
    work_head, hand_in_head = heads(path, name) if drawn is None else drawn
    with opened(path) as (saves, records):
        row = check_in.row_of(reading(records), name, today)
        standing = "" if row is None else check_in.row_words(row, today).seen
        return saves.save(
            key(number),
            name,
            inputs,
            work_head=work_head,
            hand_in_head=hand_in_head,
            seen=standing if words is None else words,
            digest=digest_of(name, inputs),
            read=read or (lambda: reading(records)),
            now=now,
            today=today,
        )


def finish(path: pathlib.Path, shown: Page, *, now: datetime = AT, today: date = MONDAY) -> object:
    """One press of the list's button on a file opened for it."""
    with opened(path) as (saves, records):
        return saves.finish(shown, read=lambda: reading(records), now=now, today=today)


def stop(path: pathlib.Path, number: int) -> object:
    """One Stop that save on a file opened for it."""
    with opened(path) as (saves, _):
        return saves.stop(key(number), now=AT, today=MONDAY)


def undo(path: pathlib.Path, number: int, name: str = MATH, *, now: datetime = LATER) -> object:
    """One Undo on a file opened for it."""
    with opened(path) as (saves, _):
        return saves.undo(key(number), name, now=now, today=MONDAY)


def undo_parts(path: pathlib.Path, number: int, name: str = MATH) -> int:
    """How many parts an Undo of this saved row would take back; none when it is not offered."""
    with opened(path) as (saves, _):
        return saves.undo_parts(key(number), name, MONDAY)


def kept_on(path: pathlib.Path, day: date = MONDAY) -> frozenset[str]:
    """The homework the day's saves keep on its list."""
    with opened(path) as (saves, _):
        return saves.kept_on(day)


def written(outcome: object) -> Receipt:
    """The receipt of a save that was written by this very call."""
    assert isinstance(outcome, SaveWritten), outcome
    return outcome.receipt


# ------------------------------------------------------------------------ one write


def test_a_save_writes_its_reports_its_key_its_row_and_the_version_and_no_check_in(
    path: pathlib.Path,
) -> None:
    receipt = written(save(path, 1))

    after = dump(path)
    assert chains(path) == {
        "work": [("report", "done", None)],
        "hand_in": [("report", "turned_in", None)],
    }
    assert after["check_in_saves"] == [
        (key(1), "saved", MONDAY.isoformat(), AT.isoformat(), digest_of(MATH, DONE_AND_IN))
    ]
    (row,) = after["check_in_saved_rows"]
    assert row[:2] == (key(1), MATH)
    assert row[2:4] == (receipt.row.work_report_id, receipt.row.hand_in_event_id)
    assert row[4:] == (None, "done", "turned_in", 1)
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 1, None)]
    assert after["check_in_records"] == []
    assert (receipt.key, receipt.day, receipt.at) == (key(1), MONDAY, AT)
    assert receipt.digest == digest_of(MATH, DONE_AND_IN)
    assert (receipt.row.assignment_id, receipt.row.save_key) == (MATH, key(1))
    assert heads(path, MATH) == (receipt.row.work_report_id, receipt.row.hand_in_event_id)
    assert (receipt.row.work_after, receipt.row.hand_in_after) == ("done", "turned_in")
    assert (receipt.row.parts, receipt.row.kept, receipt.row.undone_at) == (2, True, None)
    with opened(path) as (saves, _):
        assert saves.receipt(key(1), MONDAY) == receipt
        assert saves.receipt(key(2), MONDAY) is None
        assert saves.receipt("not a key", MONDAY) is None
        assert saves.version(MONDAY) == 1
        assert saves.record(MONDAY) is None


def test_a_save_touches_one_homework_only(path: pathlib.Path) -> None:
    before = {name: chains(path, name) for name in (HISTORY, SCIENCE, ART)}

    written(save(path, 1))

    assert {name: chains(path, name) for name in (HISTORY, SCIENCE, ART)} == before
    assert [row[1] for row in dump(path)["check_in_saved_rows"]] == [MATH]


def test_one_answer_writes_one_report_and_the_other_status_that_stands_is_kept_with_it(
    path: pathlib.Path,
) -> None:
    turn_in_elsewhere(path, MATH, "unknown")
    before = chains(path)

    receipt = written(save(path, 1, inputs=card(not_finished=True)))

    assert chains(path)["hand_in"] == before["hand_in"]
    assert chains(path)["work"] == [("report", "not_yet", None)]
    assert (receipt.row.work_report_id is None, receipt.row.hand_in_event_id) == (False, None)
    assert (receipt.row.work_after, receipt.row.hand_in_after) == ("not_yet", "unknown")
    assert receipt.row.parts == 1


def test_a_note_that_stood_goes_with_a_work_report_and_a_next_step_with_still_to_turn_in(
    path: pathlib.Path,
) -> None:
    said_elsewhere(path, MATH, "not_yet", "pages 3 to 5")

    written(save(path, 1, inputs=card(finished=True, quick="needs_hand_in", next_step=STEP)))

    assert chains(path) == {
        "work": [("report", "not_yet", "pages 3 to 5"), ("report", "done", "pages 3 to 5")],
        "hand_in": [("report", "needs_hand_in", STEP)],
    }


@pytest.mark.parametrize("part", ["work", "hand_in"])
def test_a_report_the_record_answers_as_not_saved_rolls_both_parts_back(
    path: pathlib.Path, part: str
) -> None:
    drawn, read_as = heads(path, MATH), seen(path)
    with opened(path) as (_, records):
        stale = reading(records)
    if part == "work":
        said_elsewhere(path, MATH, "not_yet")
    else:
        turn_in_elsewhere(path, MATH, "not_required")
    before = dump(path)

    outcome = save(path, 1, drawn=drawn, read=lambda: stale, words=read_as)

    assert outcome == NotSaved()
    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1), digest_of(MATH, DONE_AND_IN), MONDAY) == NotKnown()


@pytest.mark.parametrize("step", ["report_status", "record_hand_in", "_keep_key", "_keep_row"])
def test_an_error_at_any_step_of_a_save_is_raised_and_rolls_everything_back(
    path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    before = dump(path)
    owner = ProjectStateStore if step in ("report_status", "record_hand_in") else CheckInSaves

    def failing(*args: object, **named: object) -> None:
        msg = "made-up failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(owner, step, failing)

    with pytest.raises(RuntimeError, match="made-up failure"):
        save(path, 1)

    assert dump(path) == before
    monkeypatch.undo()
    written(save(path, 1))


def test_a_next_step_the_record_will_not_keep_is_raised_and_rolls_the_work_report_back(
    path: pathlib.Path,
) -> None:
    before = dump(path)
    too_long = "x" * (NEXT_ACTION_MAX_LENGTH + 1)

    with pytest.raises(TextRefused):
        save(path, 1, inputs=card(finished=True, quick="needs_hand_in", next_step=too_long))

    assert dump(path) == before


ERRORS: dict[str, Callable[[], Exception]] = {
    "sqlite3.Error": lambda: sqlite3.OperationalError("made-up: disk I/O error"),
    "StoreBusy": lambda: StoreBusy("made-up"),
    "WriterBusy": lambda: WriterBusy("made-up"),
    "CouldNotSave": lambda: CouldNotSave(MATH, RuntimeError("made-up")),
}
"""Each error the stores can raise under a write."""


@pytest.mark.parametrize("error", list(ERRORS))
@pytest.mark.parametrize("where", ["reserving the writer", "the last write"])
@pytest.mark.parametrize("press", ["save", "undo", "finish", "stop"])
def test_a_failing_store_is_an_error_and_never_a_result(
    path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, error: str, where: str, press: str
) -> None:
    written(save(path, 1, HISTORY))
    shown = page(path)
    before = dump(path)
    raised = ERRORS[error]()

    def failing(*args: object, **named: object) -> None:
        raise raised

    presses: dict[str, Callable[[], object]] = {
        "save": lambda: save(path, 2, drawn=(None, None)),
        "undo": lambda: undo(path, 1, HISTORY),
        "finish": lambda: finish(path, shown),
        "stop": lambda: stop(path, 2),
    }
    if where == "reserving the writer":
        monkeypatch.setattr(ProjectStateStore, "comparing_and_writing", failing)
    elif press == "stop":
        monkeypatch.setattr(CheckInSaves, "_keep_key", failing)
    else:
        monkeypatch.setattr(CheckInSaves, "_raise_version", failing)

    with pytest.raises(type(raised)) as caught:
        presses[press]()

    assert caught.value is raised
    monkeypatch.undo()
    assert dump(path) == before


# ------------------------------------------------------------------------ one outcome


def test_the_same_key_with_the_same_answers_answers_its_receipt_and_writes_nothing(
    path: pathlib.Path,
) -> None:
    drawn = heads(path, MATH)
    receipt = written(save(path, 1))
    before = dump(path)

    assert save(path, 1, drawn=drawn, now=LATER) == SavedAlready(receipt)
    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1), digest_of(MATH, DONE_AND_IN), MONDAY) == SavedAlready(receipt)


def test_a_saved_key_with_another_work_answer_is_never_given_the_receipt(
    path: pathlib.Path,
) -> None:
    drawn = heads(path, MATH)
    written(save(path, 1, inputs=card(finished=True, more="turned_in")))
    before = dump(path)
    other = card(not_finished=True, more="turned_in")

    outcome = save(path, 1, inputs=other, drawn=drawn)

    assert outcome == SavedOtherwise()
    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1), digest_of(MATH, other), MONDAY) == SavedOtherwise()
        assert saves.outcome(key(1), digest_of(HISTORY, DONE_AND_IN), MONDAY) == SavedOtherwise()


def test_a_stopped_key_stores_nothing_ever(path: pathlib.Path) -> None:
    assert stop(path, 1) == KeyStopped()
    before = dump(path)
    assert before["check_in_saves"] == [
        (key(1), "stopped", MONDAY.isoformat(), AT.isoformat(), None)
    ]

    assert save(path, 1) == KeyStopped()
    assert save(path, 1, HISTORY, card(not_finished=True)) == KeyStopped()
    assert stop(path, 1) == KeyStopped()
    assert undo(path, 1) == NotTakenBack()

    assert dump(path) == before
    assert chains(path) == {"work": [], "hand_in": []}
    assert kept_on(path) == frozenset()
    with opened(path) as (saves, _):
        assert saves.outcome(key(1), digest_of(MATH, DONE_AND_IN), MONDAY) == KeyStopped()
        assert saves.receipt(key(1), MONDAY) is None


def test_a_stop_after_a_save_answers_its_receipt_and_stops_nothing(path: pathlib.Path) -> None:
    receipt = written(save(path, 1))
    before = dump(path)

    assert stop(path, 1) == SavedAlready(receipt)
    assert dump(path) == before


def test_an_outcome_only_reads_and_tells_the_five_apart(path: pathlib.Path) -> None:
    receipt = written(save(path, 1))
    stop(path, 2)
    before = dump(path)
    same = digest_of(MATH, DONE_AND_IN)

    with opened(path) as (saves, _):
        assert saves.outcome(key(1), same, MONDAY) == SavedAlready(receipt)
        assert saves.outcome(key(1), "another digest", MONDAY) == SavedOtherwise()
        assert saves.outcome(key(2), same, MONDAY) == KeyStopped()
        assert saves.outcome(key(3), same, MONDAY) == NotKnown()
        assert saves.outcome("not a key", same, MONDAY) == Malformed()
    assert dump(path) == before


def test_a_form_these_pages_do_not_make_is_refused_before_anything_is_compared(
    path: pathlib.Path,
) -> None:
    before = dump(path)

    def never() -> Everything:
        raise AssertionError

    with opened(path) as (saves, _):
        refused = [
            saves.save(
                named,
                MATH,
                inputs,
                work_head=None,
                hand_in_head=None,
                seen="s",
                digest="d",
                read=never,
                now=AT,
                today=MONDAY,
            )
            for named, inputs in (
                ("short", DONE_AND_IN),
                (key(1) + "x", DONE_AND_IN),
                (key(1), card(finished=True, quick="handed over")),
                (key(1), card(more="")),
            )
        ]
        assert saves.stop("short", now=AT, today=MONDAY) == Malformed()

    assert refused == [Malformed()] * 4
    assert dump(path) == before


@pytest.mark.parametrize("first", ["the save", "the stop"])
def test_a_save_and_a_stop_released_together_settle_by_the_first_to_commit(
    path: pathlib.Path, first: str
) -> None:
    start, in_save, stopped = threading.Event(), threading.Event(), threading.Event()
    results: dict[str, object] = {}
    read_as = seen(path)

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
                MATH,
                card(finished=True),
                work_head=None,
                hand_in_head=None,
                seen=read_as,
                digest="d",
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
        assert chains(path)["work"] == [("report", "done", None)]
    else:
        assert results == {"save": KeyStopped(), "stop": KeyStopped()}
        assert [row[:2] for row in after["check_in_saves"]] == [(key(1), "stopped")]
        assert chains(path) == {"work": [], "hand_in": []}
    assert after["check_in_records"] == []


# ------------------------------------------------------------------ against the record


def test_homework_that_is_not_in_the_record_is_answered_as_gone(path: pathlib.Path) -> None:
    before = dump(path)

    assert save(path, 1, "left-the-record", drawn=(None, None)) == HomeworkGone()
    assert dump(path) == before


@pytest.mark.parametrize("moved", ["work", "hand_in", "changed and changed back"])
def test_a_head_that_moved_since_the_card_was_drawn_stores_nothing_and_says_what_stands(
    path: pathlib.Path, moved: str
) -> None:
    drawn = heads(path, MATH)
    if moved == "work":
        said_elsewhere(path, MATH, "not_yet", "half of it")
    elif moved == "hand_in":
        turn_in_elsewhere(path, MATH, "not_required")
    else:
        report_id = said_elsewhere(path, MATH, "done")
        with opened(path) as (_, records):
            records.undo_report(MATH, report_id, now=AT, today=MONDAY)
    before = dump(path)

    outcome = save(path, 1, drawn=drawn)

    assert isinstance(outcome, HeadsMoved)
    assert outcome.row.assignment_id == MATH
    assert (outcome.row.work, outcome.row.hand_in) == {
        "work": ("not_yet", None),
        "hand_in": (None, "not_required"),
        "changed and changed back": (None, None),
    }[moved]
    assert (outcome.row.work_head, outcome.row.hand_in_head) == heads(path, MATH)
    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1), digest_of(MATH, DONE_AND_IN), MONDAY) == NotKnown()


def test_a_second_tab_is_not_given_the_first_tabs_receipt_and_its_own_save_is_stored_after(
    path: pathlib.Path,
) -> None:
    drawn = heads(path, MATH)
    first = written(save(path, 1, inputs=card(finished=True), drawn=drawn))
    second_answers = card(not_finished=True, more="unknown")

    refused = save(path, 2, inputs=second_answers, drawn=drawn)
    assert isinstance(refused, HeadsMoved)
    assert refused.row.work == "done"
    second = written(save(path, 2, inputs=second_answers, now=LATER))

    assert chains(path) == {
        "work": [("report", "done", None), ("report", "not_yet", None)],
        "hand_in": [("report", "unknown", None)],
    }
    assert first.row.work_report_id != second.row.work_report_id
    assert [row[0] for row in dump(path)["check_in_saved_rows"]] == [key(1), key(2)]


def seen(path: pathlib.Path, name: str = MATH) -> str:
    """The digest of one homework's words, as a card drawn from the file carries it."""
    with opened(path) as (_, records):
        row = check_in.row_of(reading(records), name, MONDAY)
    assert row is not None
    return check_in.row_words(row, MONDAY).seen


def reworded(path: pathlib.Path, column: str, value: str) -> None:
    """Change one column of Math on the record, as an import does, with no report made."""
    assert column in ("title", "course", "due_date")
    with sqlite3.connect(path) as raw:
        raw.execute(
            f"UPDATE assignments SET {column} = ? WHERE assignment_id = ?",  # noqa: S608
            (value, MATH),
        )


def doubted(path: pathlib.Path) -> None:
    """Make the sources disagree about Math's date, which the record keeps as it is."""
    with opened(path) as (_, records):
        records.record_claims(
            MATH,
            [
                SourceRecord(
                    channel=channel,
                    asserted_value=day.isoformat(),
                    observed_at=AT - timedelta(days=5),
                    confidence=1.0,
                )
                for channel, day in (
                    (SourceChannel.LMS, MONDAY),
                    (SourceChannel.EMAIL, MONDAY + timedelta(days=3)),
                )
            ],
        )


@pytest.mark.parametrize(
    "change",
    [
        lambda path: reworded(path, "title", "Fractions sheet, both sides"),
        lambda path: reworded(path, "course", "Mathematics"),
        lambda path: reworded(path, "due_date", TUESDAY.isoformat()),
        doubted,
    ],
    ids=["renamed", "another class", "another due day", "a date come into doubt"],
)
def test_words_that_moved_under_the_same_heads_store_nothing_and_say_what_stands(
    path: pathlib.Path, change: Callable[[pathlib.Path], None]
) -> None:
    drawn, read_as = heads(path, MATH), seen(path)
    change(path)
    before = dump(path)

    def saving(carried: str) -> object:
        with opened(path) as (saves, records):
            return saves.save(
                key(1),
                MATH,
                DONE_AND_IN,
                work_head=drawn[0],
                hand_in_head=drawn[1],
                seen=carried,
                digest=digest_of(MATH, DONE_AND_IN),
                read=lambda: reading(records),
                now=AT,
                today=MONDAY,
            )

    outcome = saving(read_as)

    assert isinstance(outcome, WordsMoved)
    assert outcome.row.assignment_id == MATH
    assert check_in.row_words(outcome.row, MONDAY).seen == seen(path) != read_as
    assert dump(path) == before
    with opened(path) as (saves, _):
        assert saves.outcome(key(1), digest_of(MATH, DONE_AND_IN), MONDAY) == NotKnown()
    assert isinstance(saving(seen(path)), SaveWritten)


def test_a_head_that_moved_is_said_before_words_that_moved(path: pathlib.Path) -> None:
    drawn, read_as = heads(path, MATH), seen(path)
    reworded(path, "title", "Fractions sheet, both sides")
    said_elsewhere(path, MATH, "not_yet")
    before = dump(path)

    with opened(path) as (saves, records):
        outcome = saves.save(
            key(1),
            MATH,
            DONE_AND_IN,
            work_head=drawn[0],
            hand_in_head=drawn[1],
            seen=read_as,
            digest=digest_of(MATH, DONE_AND_IN),
            read=lambda: reading(records),
            now=AT,
            today=MONDAY,
        )

    assert isinstance(outcome, HeadsMoved)
    assert dump(path) == before


@pytest.mark.parametrize(
    ("inputs", "reason"),
    [
        (card(), check_in.UNTOUCHED),
        (card(finished=True, not_finished=True), check_in.TWO_FINISHED),
        (card(finished=True, quick="turned_in", more="unknown"), check_in.TWO_TURN_INS),
    ],
)
def test_a_card_that_says_nothing_or_contradicts_itself_is_refused(
    path: pathlib.Path, inputs: CardInputs, reason: str
) -> None:
    before = dump(path)

    assert save(path, 1, inputs=inputs) == CardRefused(reason)
    assert dump(path) == before
    assert kept_on(path) == frozenset()


# ------------------------------------------------------------- which saves keep a homework


def kept_marks(path: pathlib.Path) -> list[tuple[object, ...]]:
    """Each saved row's key, assignment and kept mark, as the table holds them."""
    return [(row[0], row[1], row[7]) for row in dump(path)["check_in_saved_rows"]]


def test_a_save_of_homework_on_a_school_days_list_keeps_it_there_in_its_place(
    path: pathlib.Path,
) -> None:
    before = names(path)

    written(save(path, 1))

    assert kept_marks(path) == [(key(1), MATH, 1)]
    assert kept_on(path) == frozenset({MATH})
    assert listed(path) == [
        (MATH, None, True),
        (HISTORY, check_in.IN_THE_PLAN, False),
        (SCIENCE, check_in.IN_THE_PLAN, False),
    ]
    assert names(path) == before
    assert kept_on(path, TUESDAY) == frozenset()
    assert names(path, TUESDAY) == [HISTORY, SCIENCE]

    assert undo(path, 1) == TakenBack(2)

    assert kept_on(path) == frozenset()
    assert listed(path)[0] == (MATH, check_in.IN_THE_PLAN, False)
    assert names(path) == before


def test_a_second_save_keeps_it_and_taking_the_second_back_leaves_the_first(
    path: pathlib.Path,
) -> None:
    written(save(path, 1))
    written(save(path, 2, inputs=card(finished=True, more="not_required"), now=LATER))

    assert kept_marks(path) == [(key(1), MATH, 1), (key(2), MATH, 1)]
    assert undo(path, 1) == NotTakenBack()
    assert undo(path, 2) == TakenBack(1)
    assert kept_on(path) == frozenset({MATH})
    assert listed(path)[0] == (MATH, None, True)
    assert [(row[0], row[4] is None) for row in dump(path)["check_in_saved_rows"]] == [
        (key(1), True),
        (key(2), False),
    ]
    assert undo_parts(path, 1) == 0
    assert kept_on(path) == frozenset({MATH})


def test_a_card_opened_on_an_earlier_day_keeps_only_homework_on_the_list_when_it_is_stored(
    path: pathlib.Path,
) -> None:
    earlier_history, earlier_art = heads(path, HISTORY), heads(path, ART)

    written(save(path, 1, HISTORY, drawn=earlier_history, today=TUESDAY))
    written(save(path, 2, ART, card(finished=True, more="not_required"), drawn=earlier_art))

    assert kept_marks(path) == [(key(1), HISTORY, 1), (key(2), ART, 0)]
    assert kept_on(path, TUESDAY) == frozenset({HISTORY})
    assert kept_on(path) == frozenset()
    assert HISTORY in names(path, TUESDAY)


def test_answers_stored_after_another_device_took_the_homework_off_the_list_do_not_keep_it(
    path: pathlib.Path,
) -> None:
    drawn = heads(path, MATH)
    said_elsewhere(path, MATH, "done")
    turn_in_elsewhere(path, MATH, "turned_in")
    assert MATH not in names(path)
    hers = card(finished=True, more="not_required")

    assert isinstance(save(path, 1, inputs=hers, drawn=drawn), HeadsMoved)
    assert kept_on(path) == frozenset()
    written(save(path, 2, inputs=hers))

    assert kept_marks(path) == [(key(2), MATH, 0)]
    assert MATH not in names(path)


def test_a_correction_off_the_list_is_not_kept_and_the_rule_lists_what_it_leaves_unfinished(
    path: pathlib.Path,
) -> None:
    assert ART not in names(path)

    written(save(path, 1, ART, card(finished=True, more="needs_hand_in")))

    assert kept_marks(path) == [(key(1), ART, 0)]
    assert listed(path)[0] == (ART, check_in.STILL_TO_TURN_IN, False)


def test_a_save_on_a_weekend_keeps_nothing(path: pathlib.Path) -> None:
    written(save(path, 1, today=SATURDAY))

    assert kept_marks(path) == [(key(1), MATH, 0)]
    assert kept_on(path, SATURDAY) == frozenset()
    assert listed(path, SATURDAY) == []
    assert dump(path)["check_in_records"] == []


def test_nothing_is_kept_by_what_stores_nothing_or_by_an_update_through_another_route(
    path: pathlib.Path,
) -> None:
    drawn = heads(path, HISTORY)
    said_elsewhere(path, HISTORY, "done")
    stop(path, 2)

    assert isinstance(save(path, 1, HISTORY, card(finished=True), drawn=drawn), HeadsMoved)
    assert save(path, 2) == KeyStopped()
    assert save(path, 3, inputs=card()) == CardRefused(check_in.UNTOUCHED)
    said_elsewhere(path, SCIENCE, "done")
    turn_in_elsewhere(path, SCIENCE, "turned_in")

    assert dump(path)["check_in_saved_rows"] == []
    assert kept_on(path) == frozenset()
    assert listed(path) == [
        (MATH, check_in.IN_THE_PLAN, False),
        (HISTORY, check_in.FINISHED, False),
    ]


def test_a_kept_row_never_counts_for_the_reminder_and_an_undo_sends_no_second_one(
    path: pathlib.Path,
) -> None:
    for number, name in enumerate((MATH, HISTORY, SCIENCE)):
        written(save(path, number, name))
    only_kept = todays(path)

    def decided(day: check_in.CheckIn) -> tuple[str, int]:
        return (
            check_in.reminder_decision(day, enrolled=True, reminded=True, checked_in=False),
            check_in.badge(day, enrolled=True, reminded=True, checked_in=False),
        )

    assert (only_kept.only_kept, only_kept.reminds) == (True, False)
    assert check_in.pending(only_kept, checked_in=False)
    assert (
        check_in.reminder_decision(only_kept, enrolled=True, reminded=False, checked_in=False)
        == check_in.UP_TO_DATE
    )
    assert decided(only_kept) == (check_in.ALREADY_REMINDED, 0)
    assert undo(path, 0) == TakenBack(2)
    assert decided(todays(path)) == (check_in.ALREADY_REMINDED, 1)
    assert todays(path).only_kept is False


# ------------------------------------------------------------------------------ undo


def test_an_undo_takes_both_parts_back_marks_the_row_and_raises_the_version(
    path: pathlib.Path,
) -> None:
    written(save(path, 1))
    assert undo_parts(path, 1) == 2

    assert undo(path, 1) == TakenBack(2)

    after = dump(path)
    assert [row[0] for row in chains(path)["work"]] == ["report", "undo"]
    assert [row[0] for row in chains(path)["hand_in"]] == ["report", "undo"]
    assert heads(path, MATH) != (None, None)
    assert after["check_in_saved_rows"][0][4] == LATER.isoformat()
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 2, None)]
    assert after["check_in_records"] == []
    assert undo_parts(path, 1) == 0
    before = dump(path)
    assert undo(path, 1) == NotTakenBack()
    assert undo(path, 1, HISTORY) == NotTakenBack()
    assert undo(path, 7) == NotTakenBack()
    assert dump(path) == before
    with opened(path) as (saves, _):
        receipt = saves.receipt(key(1), MONDAY)
    assert receipt is not None
    assert receipt.row.undone_at == LATER


@pytest.mark.parametrize("refused", ["undo_report", "undo_hand_in"])
def test_an_undo_whose_part_the_record_refuses_takes_nothing_back(
    path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    written(save(path, 1))
    before = dump(path)
    seen: list[int] = []

    def refusing(self: ProjectStateStore, *args: object, **named: object) -> object:
        seen.append(len(self.student_reports(MATH)))
        return object()

    monkeypatch.setattr(ProjectStateStore, refused, refusing)

    assert undo(path, 1) == NotTakenBack()

    assert seen == [1 if refused == "undo_report" else 2]
    assert dump(path) == before
    monkeypatch.undo()
    assert undo_parts(path, 1) == 2
    assert undo(path, 1) == TakenBack(2)


@pytest.mark.parametrize("change", ["work", "hand_in", "changed and changed back"])
def test_an_undo_is_not_offered_once_either_part_changed_after_the_save(
    path: pathlib.Path, change: str
) -> None:
    written(save(path, 1))
    if change == "work":
        said_elsewhere(path, MATH, "not_yet")
    elif change == "hand_in":
        turn_in_elsewhere(path, MATH, "unknown")
    else:
        report_id = said_elsewhere(path, MATH, "not_yet")
        with opened(path) as (_, records):
            records.undo_report(MATH, report_id, now=AT, today=MONDAY)
    before = dump(path)

    assert undo_parts(path, 1) == 0
    assert undo(path, 1) == NotTakenBack()
    assert dump(path) == before


def test_an_undo_of_a_save_of_one_part_takes_back_that_part_and_no_other_homework(
    path: pathlib.Path,
) -> None:
    written(save(path, 1, inputs=card(finished=True)))
    written(save(path, 2, HISTORY, card(finished=True)))
    assert undo_parts(path, 1) == 1

    assert undo(path, 1) == TakenBack(1)

    after = dump(path)
    assert [row[0] for row in chains(path)["work"]] == ["report", "undo"]
    assert chains(path)["hand_in"] == []
    assert chains(path, HISTORY)["work"] == [("report", "done", None)]
    assert [(row[1], row[4]) for row in after["check_in_saved_rows"]] == [
        (MATH, LATER.isoformat()),
        (HISTORY, None),
    ]
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 3, None)]
    assert undo_parts(path, 2, HISTORY) == 1
    assert kept_on(path) == frozenset({HISTORY})


def test_an_undo_brings_an_earlier_next_step_back_whole_and_a_new_report_never_does(
    path: pathlib.Path,
) -> None:
    said_elsewhere(path, SCIENCE, "done")
    turn_in_elsewhere(path, SCIENCE, "needs_hand_in", STEP)
    written(save(path, 1, SCIENCE, card(finished=True, more="unknown")))

    assert undo(path, 1, SCIENCE) == TakenBack(1)

    assert chains(path, SCIENCE)["hand_in"][-1] == ("undo", "needs_hand_in", STEP)
    with opened(path) as (_, records):
        standing = reading(records).hand_ins[SCIENCE]
    assert (standing.state, standing.next_action) == ("needs_hand_in", STEP)
    written(save(path, 2, SCIENCE, card(finished=True, more="unknown")))
    written(save(path, 3, SCIENCE, card(finished=True, quick="needs_hand_in")))
    assert chains(path, SCIENCE)["hand_in"][-1] == ("report", "needs_hand_in", None)
    assert undo(path, 3, SCIENCE) == TakenBack(1)
    assert undo_parts(path, 2, SCIENCE) == 0
    assert len(chains(path, SCIENCE)["work"]) == 1


def test_the_newest_save_of_one_homework_that_is_not_taken_back_for_seven_days(
    path: pathlib.Path,
) -> None:
    first = written(save(path, 1))
    second = written(save(path, 2, inputs=card(finished=True, more="unknown"), now=LATER))

    third = written(save(path, 3, HISTORY, now=LATER))

    def newest(name: str = MATH, today: date = MONDAY) -> object:
        with opened(path) as (saves, _):
            return saves.newest_of(name, today)

    assert newest() == second.row
    assert undo(path, 2) == TakenBack(1)
    assert newest() == first.row
    assert newest(today=MONDAY + timedelta(days=7)) == first.row
    assert newest(today=MONDAY + timedelta(days=8)) is None
    assert newest(HISTORY) == third.row
    assert undo(path, 3, HISTORY) == TakenBack(2)
    assert newest(HISTORY) is None
    assert newest(SCIENCE) is None


# ------------------------------------------------------------------- the list's press


def test_the_lists_press_writes_one_record_and_the_version_and_nothing_else(
    path: pathlib.Path,
) -> None:
    before = dump(path)

    outcome = finish(path, page(path))

    record = CheckInRecord(MONDAY, AT, "list")
    assert outcome == CheckedIn(record)
    after = dump(path)
    assert after["check_in_records"] == [(MONDAY.isoformat(), AT.isoformat(), "list")]
    assert after["check_in_days"] == [(MONDAY.isoformat(), None, 1, None)]
    for table in ("check_in_saves", "check_in_saved_rows", "student_reports", "hand_in_events"):
        assert after[table] == before[table]
    with opened(path) as (saves, _):
        assert saves.record(MONDAY) == record
        assert saves.record(TUESDAY) is None


def test_the_first_time_stays_and_a_repeated_press_writes_nothing(path: pathlib.Path) -> None:
    shown = page(path)
    first = finish(path, shown)
    before = dump(path)

    again = finish(path, shown, now=LATER)

    assert isinstance(first, CheckedIn)
    assert again == CheckedInAlready(first.record)
    assert dump(path) == before


def test_no_save_undo_or_stop_writes_or_changes_a_check_in(path: pathlib.Path) -> None:
    def records_of() -> list[tuple[object, ...]]:
        return dump(path)["check_in_records"]

    written(save(path, 1))
    assert undo(path, 1) == TakenBack(2)
    stop(path, 2)
    assert records_of() == []

    finish(path, page(path))
    standing = records_of()
    assert len(standing) == 1
    written(save(path, 3, now=LATER))
    written(save(path, 4, HISTORY, now=LATER))
    assert undo(path, 3) == TakenBack(2)
    stop(path, 5)
    assert save(path, 5) == KeyStopped()

    assert records_of() == standing
    record = CheckInRecord(MONDAY, AT, "list")
    assert finish(path, page(path), now=LATER) == CheckedInAlready(record)
    assert records_of() == standing


def test_a_day_with_no_check_in_to_make_writes_nothing(path: pathlib.Path) -> None:
    before = dump(path)

    assert finish(path, page(path, SATURDAY), today=SATURDAY) == NoCheckIn()
    assert dump(path) == before


def test_a_page_of_another_day_is_answered_by_its_day_before_anything_else(
    path: pathlib.Path,
) -> None:
    before = dump(path)

    friday_on_saturday = finish(path, page(path), today=SATURDAY)
    monday_on_tuesday = finish(path, page(path), today=TUESDAY)

    for outcome in (friday_on_saturday, monday_on_tuesday):
        assert isinstance(outcome, ListChanged)
        assert outcome.difference == Difference(day=True)
    assert dump(path) == before


def test_a_list_that_moved_after_she_checked_in_answers_the_standing_check_in(
    path: pathlib.Path,
) -> None:
    shown = page(path)
    first = finish(path, shown)
    assert isinstance(first, CheckedIn)
    written(save(path, 1, now=LATER))
    before = dump(path)

    again = finish(path, shown, now=LATER)

    assert again == CheckedInAlready(first.record)
    assert dump(path) == before


def test_a_school_day_with_no_readable_row_writes_no_record(path: pathlib.Path) -> None:
    shown = page(path)
    before = dump(path)

    with opened(path) as (saves, records):
        whole = reading(records)
        every = frozenset(item.assignment_id for item in whole.assignments)
        unreadable = replace(whole, hand_ins={}, hand_ins_unavailable=every)
        broken = check_in.todays_check_in(unreadable, MONDAY)
        outcome = saves.finish(shown, read=lambda: unreadable, now=AT, today=MONDAY)
        empty = saves.finish(Page(MONDAY, ()), read=lambda: unreadable, now=AT, today=MONDAY)

    assert (broken.rows, check_in.not_possible(broken)) == ((), True)
    assert (outcome, empty) == (NoCheckIn(), NoCheckIn())
    assert dump(path) == before


def test_a_list_that_differs_in_any_row_writes_nothing_and_says_how(path: pathlib.Path) -> None:
    shown = page(path)
    math, history, science = shown.rows
    before = dump(path)
    blank = "0" * check_in.SEEN_LENGTH
    extra = check_in.ShownRow(ART, None, None, blank)

    assert finish(path, Page(MONDAY, (math, history))) == ListChanged(Difference(new=(SCIENCE,)))
    assert finish(path, Page(MONDAY, (*shown.rows, extra))) == ListChanged(Difference(gone=(ART,)))
    assert finish(path, Page(MONDAY, (math, replace(history, seen=blank), science))) == (
        ListChanged(Difference(changed=(HISTORY,)))
    )
    assert finish(path, Page(MONDAY - timedelta(days=3), shown.rows)) == ListChanged(
        Difference(day=True)
    )
    assert finish(path, Page(MONDAY, (math, math, history, science))) == Malformed()
    assert dump(path) == before

    said_elsewhere(path, MATH, "not_yet")
    assert finish(path, shown) == ListChanged(Difference(changed=(MATH,)))
    written(save(path, 1, HISTORY))
    assert finish(path, shown) == ListChanged(Difference(changed=(MATH, HISTORY)))
    assert dump(path)["check_in_records"] == []


def test_the_press_compares_kept_rows_too_and_checks_her_in_over_the_refreshed_list(
    path: pathlib.Path,
) -> None:
    for number, name in enumerate((MATH, HISTORY, SCIENCE)):
        written(save(path, number, name))
    shown = page(path)

    assert [row.assignment_id for row in shown.rows] == [MATH, HISTORY, SCIENCE]
    assert finish(path, Page(MONDAY, shown.rows[:2])) == ListChanged(Difference(new=(SCIENCE,)))
    assert finish(path, shown) == CheckedIn(CheckInRecord(MONDAY, AT, "list"))
    assert undo(path, 0) == TakenBack(2)
    assert dump(path)["check_in_records"] == [(MONDAY.isoformat(), AT.isoformat(), "list")]


def test_a_days_saved_rows_are_read_newest_first_with_what_was_kept_and_taken_back(
    path: pathlib.Path,
) -> None:
    written(save(path, 1))
    written(save(path, 2, HISTORY, card(finished=True), now=LATER))
    assert stop(path, 3) == KeyStopped()
    assert undo(path, 1) == TakenBack(2)
    before = dump(path)

    with opened(path) as (saves, _):
        monday, tuesday = saves.saved_on(MONDAY), saves.saved_on(TUESDAY)

    assert [
        (row.save_key, row.assignment_id, row.saved_at, row.kept, row.undone_at, row.parts)
        for row in monday
    ] == [(key(2), HISTORY, LATER, True, None, 1), (key(1), MATH, AT, True, LATER, 2)]
    assert tuesday == ()
    assert dump(path) == before


def test_a_new_key_is_well_formed_and_never_the_same_twice() -> None:
    made = {check_in_saves.new_key() for _ in range(50)}

    assert len(made) == 50
    assert all(check_in_saves.well_formed(one) for one in made)
    assert not check_in_saves.well_formed("")
    assert not check_in_saves.well_formed(key(1) + "0")
