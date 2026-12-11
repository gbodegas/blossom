# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in rules: which work is on today's list, when an item is settled,
what a review press may acknowledge, and the sentences the pages say."""

from datetime import UTC, date, datetime, timedelta

import pytest

from blossom import check_in
from blossom.assignment_status import AssignmentStatus
from blossom.noticing import Everything
from blossom.stores.project_state import Assignment, StudentReport, StudentStatus

TODAY = date(2026, 12, 10)
"""A Thursday."""
EARLIER = TODAY - timedelta(days=1)
SATURDAY = date(2026, 12, 12)
Acknowledged = frozenset[tuple[str, str | None]]


def work(
    name: str, due: date | None = TODAY + timedelta(days=1), course: str = "Math"
) -> Assignment:
    """One made-up assignment."""
    return Assignment(
        assignment_id=name,
        course=course,
        title=f"Sheet {name}",
        due_date=due,
        dependencies=[],
        reported_submission_status="not_submitted",
    )


def said(name: str, report_id: str, status: StudentStatus, day: date) -> StudentReport:
    """A report of hers."""
    return StudentReport(
        report_id=report_id,
        assignment_id=name,
        operation="report",
        status=status,
        reported_at=datetime(day.year, day.month, day.day, 20, tzinfo=UTC),
        reported_on=day,
    )


def took_back(
    name: str, report_id: str, undone: str, restored: StudentReport | None
) -> StudentReport:
    """An undo of hers, made today, that restores ``restored``."""
    return StudentReport(
        report_id=report_id,
        assignment_id=name,
        operation="undo",
        status=None if restored is None else restored.status,
        reported_at=datetime(TODAY.year, TODAY.month, TODAY.day, 21, tzinfo=UTC),
        reported_on=TODAY,
        previous_report_id=undone,
        undoes_report_id=undone,
    )


def standing(
    name: str,
    head: StudentReport | None = None,
    asserted: StudentReport | None = None,
    *,
    unreadable: bool = False,
) -> AssignmentStatus:
    """What stands about one assignment: ``asserted`` is the head when none is given and the
    head is a report."""
    if asserted is None and head is not None and head.operation == "report":
        asserted = head
    return AssignmentStatus(
        assignment_id=name, head=head, asserted=asserted, school={}, updates_unavailable=unreadable
    )


def record(
    *items: tuple[Assignment, AssignmentStatus | None],
    chosen: dict[date, frozenset[str]] | None = None,
) -> Everything:
    """The record at one reading, from assignments and what stands about each."""
    return Everything(
        assignments=[item for item, _ in items],
        records={item.assignment_id: [] for item, _ in items},
        statuses={
            item.assignment_id: status or standing(item.assignment_id) for item, status in items
        },
        catch_up=chosen or {},
    )


def one(status: AssignmentStatus | None, acknowledged: Acknowledged = frozenset()) -> check_in.Row:
    """The row of the one assignment ``a`` on today's list."""
    result = check_in.todays_check_in(record((work("a"), status)), TODAY, acknowledged)
    assert [row.assignment.assignment_id for row in result.rows] == ["a"]
    return result.rows[0]


NOT_YET_EARLIER = said("a", "r1", "not_yet", EARLIER)
DONE_TODAY = said("a", "r2", "done", TODAY)
UNDO_TO_NOT_YET = took_back("a", "r3", "r2", NOT_YET_EARLIER)
UNDO_TO_NOTHING = took_back("a", "r2", "r1", None)

DECISIONS = [
    pytest.param(None, frozenset(), None, None, id="never reported stays open and unreported"),
    pytest.param(
        standing("a", NOT_YET_EARLIER),
        frozenset(),
        None,
        "r1",
        id="not yet from an earlier day, as after a change today that saved the same words",
    ),
    pytest.param(
        standing("a", said("a", "r1", "not_yet", TODAY)),
        frozenset(),
        "updated",
        "r1",
        id="a report dated today",
    ),
    pytest.param(standing("a", DONE_TODAY), frozenset(), "done", "r2", id="done today"),
    pytest.param(
        standing("a", said("a", "r1", "done", EARLIER)),
        frozenset(),
        "done",
        "r1",
        id="done on an earlier day",
    ),
    pytest.param(
        standing("a", NOT_YET_EARLIER),
        frozenset({("a", "r1")}),
        "reviewed",
        "r1",
        id="the standing report acknowledged",
    ),
    pytest.param(
        standing("a", said("a", "r2", "not_yet", EARLIER)),
        frozenset({("a", "r1")}),
        None,
        "r2",
        id="an older report acknowledged",
    ),
    pytest.param(
        standing("a", NOT_YET_EARLIER),
        frozenset({("b", "r1"), ("a", None)}),
        None,
        "r1",
        id="another row acknowledged",
    ),
    pytest.param(
        standing("a", UNDO_TO_NOT_YET, NOT_YET_EARLIER),
        frozenset({("a", "r1")}),
        "reviewed",
        "r1",
        id="done then undo back to the acknowledged not yet",
    ),
    pytest.param(
        standing("a", UNDO_TO_NOT_YET, NOT_YET_EARLIER),
        frozenset({("a", "r0")}),
        None,
        "r1",
        id="undo to a report not acknowledged",
    ),
    pytest.param(standing("a", UNDO_TO_NOTHING), frozenset(), None, None, id="undo to nothing"),
    pytest.param(
        standing("a", UNDO_TO_NOTHING),
        frozenset({("a", "r1")}),
        None,
        None,
        id="undo to nothing with the undone report acknowledged",
    ),
    pytest.param(
        standing("a", UNDO_TO_NOTHING),
        frozenset({("a", None)}),
        "reviewed",
        None,
        id="undo to nothing with never reported acknowledged",
    ),
    pytest.param(
        None, frozenset({("a", None)}), "reviewed", None, id="never reported acknowledged"
    ),
    pytest.param(
        standing("a", unreadable=True),
        frozenset({("a", None)}),
        None,
        None,
        id="an unreadable chain is open whatever was acknowledged",
    ),
]


@pytest.mark.parametrize(("status", "acknowledged", "settled", "standing_id"), DECISIONS)
def test_when_an_item_is_settled(
    status: AssignmentStatus | None,
    acknowledged: Acknowledged,
    settled: str | None,
    standing_id: str | None,
) -> None:
    row = one(status, acknowledged)
    assert (row.settled, row.standing_id) == (settled, standing_id)


def test_a_row_carries_the_head_for_her_update_and_the_standing_report_for_her_review() -> None:
    row = one(standing("a", UNDO_TO_NOT_YET, NOT_YET_EARLIER))
    assert (row.head_id, row.standing_id, row.status, row.reported_on) == (
        "r3",
        "r1",
        "not_yet",
        EARLIER,
    )
    assert row.unreadable is False
    never = one(None)
    assert (never.head_id, never.standing_id, never.status, never.reported_on) == (
        None,
        None,
        None,
        None,
    )
    assert one(standing("a", unreadable=True)).unreadable is True


def test_the_counts_tell_updated_from_reviewed_from_open() -> None:
    result = check_in.todays_check_in(
        record(
            (work("a"), standing("a", said("a", "r1", "not_yet", TODAY))),
            (work("b"), standing("b", said("b", "r2", "done", TODAY))),
            (work("c"), standing("c", said("c", "r3", "done", EARLIER))),
            (work("d"), standing("d", said("d", "r4", "not_yet", EARLIER))),
            (work("e"), None),
            (work("f"), standing("f", unreadable=True)),
        ),
        TODAY,
        frozenset({("d", "r4"), ("f", None)}),
    )
    assert result.school_day is True
    assert [row.settled for row in result.rows] == [
        "updated",
        "done",
        "done",
        "reviewed",
        None,
        None,
    ]
    assert [row.assignment.assignment_id for row in result.open] == ["e", "f"]
    assert (result.updated, result.reviewed) == (2, 1)


@pytest.mark.parametrize("day", [SATURDAY, SATURDAY + timedelta(days=1)])
def test_a_weekend_has_no_check_in(day: date) -> None:
    result = check_in.todays_check_in(record((work("a", due=day), None)), day, frozenset())
    assert (result.school_day, result.rows, result.open) == (False, (), ())
    assert (result.updated, result.reviewed) == (0, 0)


def test_earlier_work_is_on_the_list_only_when_chosen_for_today() -> None:
    overdue = TODAY - timedelta(days=3)
    items = (
        (work("a"), None),
        (work("late", due=overdue), None),
        (work("other", due=overdue), None),
        (work("far", due=TODAY + timedelta(days=30)), None),
    )

    def listed(chosen: dict[date, frozenset[str]]) -> list[str]:
        result = check_in.todays_check_in(record(*items, chosen=chosen), TODAY, frozenset())
        return [row.assignment.assignment_id for row in result.rows]

    assert listed({}) == ["a"]
    assert listed({TODAY: frozenset({"late"})}) == ["a", "late"]
    assert listed({EARLIER: frozenset({"late"})}) == ["a"]
    assert listed({TODAY: frozenset({"late", "gone"})}) == ["a", "late"]


def test_chosen_earlier_work_made_done_today_stays_on_the_list_as_done() -> None:
    overdue = TODAY - timedelta(days=3)
    result = check_in.todays_check_in(
        record(
            (work("late", due=overdue), standing("late", said("late", "r1", "done", TODAY))),
            (work("a"), None),
            chosen={TODAY: frozenset({"late"})},
        ),
        TODAY,
        frozenset(),
    )
    assert [(row.assignment.assignment_id, row.settled) for row in result.rows] == [
        ("a", None),
        ("late", "done"),
    ]
    assert result.updated == 1


WORDS = [
    pytest.param(TODAY, None, "Due today", "No update yet.", id="today, no update"),
    pytest.param(
        TODAY + timedelta(days=1),
        standing("a", NOT_YET_EARLIER),
        "Due tomorrow",
        "Not yet, from Wednesday.",
        id="tomorrow, not yet yesterday",
    ),
    pytest.param(
        date(2026, 12, 14),
        standing("a", said("a", "r1", "not_yet", TODAY - timedelta(days=6))),
        "Due Monday, December 14",
        "Not yet, from Friday.",
        id="a later day, six days back",
    ),
    pytest.param(
        date(2026, 12, 9),
        standing("a", said("a", "r1", "not_yet", date(2026, 12, 3))),
        "Was due Wednesday, December 9",
        "Not yet, from December 3.",
        id="an earlier day, a week back",
    ),
    pytest.param(
        None,
        standing("a", said("a", "r1", "not_yet", TODAY)),
        "No due date",
        "Not yet, from today.",
        id="undated, today",
    ),
    pytest.param(
        None,
        standing("a", DONE_TODAY),
        "No due date",
        "Done, from today.",
        id="undated, done",
    ),
    pytest.param(
        None,
        standing("a", unreadable=True),
        "No due date",
        "Your updates on this can't be read right now.",
        id="unreadable",
    ),
]


@pytest.mark.parametrize(("due", "status", "due_line", "update_line"), WORDS)
def test_the_three_lines_a_row_shows(
    due: date | None, status: AssignmentStatus | None, due_line: str, update_line: str
) -> None:
    result = check_in.todays_check_in(
        record((work("a", due=due, course="Science"), status), chosen={TODAY: frozenset({"a"})}),
        TODAY,
        frozenset(),
    )
    words = check_in.row_words(result.rows[0], TODAY)
    assert (words.title, words.due, words.update) == ("Science: Sheet a", due_line, update_line)
    assert len(words.seen) == 16
    assert set(words.seen) <= set("0123456789abcdef")


def test_what_a_row_showed_changes_with_any_of_its_lines() -> None:
    def seen(item: Assignment, status: AssignmentStatus | None = None) -> str:
        result = check_in.todays_check_in(record((item, status)), TODAY, frozenset())
        return check_in.row_words(result.rows[0], TODAY).seen

    base = seen(work("a"))
    assert seen(work("a")) == base
    assert seen(work("a", course="Art")) != base
    assert seen(work("a", due=TODAY)) != base
    assert seen(work("a").model_copy(update={"title": "Sheet a, both sides"})) != base
    assert seen(work("a"), standing("a", NOT_YET_EARLIER)) != base


def shown_of(result: check_in.CheckIn, *names: str) -> list[tuple[str, str | None, str]]:
    """What a form carries for the named rows of ``result``."""
    return [
        (row.assignment.assignment_id, row.standing_id, check_in.row_words(row, TODAY).seen)
        for row in result.rows
        if row.assignment.assignment_id in names
    ]


def test_a_review_acknowledges_the_open_rows_it_showed_unchanged() -> None:
    result = check_in.todays_check_in(
        record(
            (work("a"), standing("a", NOT_YET_EARLIER)),
            (work("b"), None),
            (work("c"), standing("c", said("c", "r9", "done", TODAY))),
        ),
        TODAY,
        frozenset(),
    )
    reviewed = check_in.reviewed_rows(
        result, form_day=TODAY, today=TODAY, shown=shown_of(result, "a", "b", "c")
    )
    assert reviewed.stale is None
    assert reviewed.acknowledge == (("a", "r1"), ("b", None))
    assert (reviewed.changed, reviewed.added) == ((), ())


def test_an_old_page_cannot_acknowledge_a_changed_or_an_added_item() -> None:
    before = check_in.todays_check_in(
        record(
            (work("a"), standing("a", NOT_YET_EARLIER)),
            (work("b"), None),
            (work("c"), None),
            (work("d"), None),
            (work("gone"), None),
            (work("settled"), None),
        ),
        TODAY,
        frozenset(),
    )
    shown = shown_of(before, "a", "b", "c", "d", "gone", "settled")
    now = check_in.todays_check_in(
        record(
            (work("a"), standing("a", said("a", "r2", "not_yet", EARLIER))),
            (work("b").model_copy(update={"title": "Sheet b, both sides"}), None),
            (work("c", due=TODAY), None),
            (work("d"), None),
            (work("settled"), standing("settled", said("settled", "r7", "done", TODAY))),
            (work("new"), None),
        ),
        TODAY,
        frozenset(),
    )
    reviewed = check_in.reviewed_rows(now, form_day=TODAY, today=TODAY, shown=[*shown, *shown])
    assert reviewed.stale is None
    assert reviewed.acknowledge == (("d", None),)
    assert reviewed.changed == ("a", "b", "c")
    assert reviewed.added == ("new",)


@pytest.mark.parametrize(
    ("form_day", "stale"),
    [
        (EARLIER, "yesterday"),
        (TODAY - timedelta(days=2), "earlier"),
        (TODAY - timedelta(days=30), "earlier"),
        (TODAY + timedelta(days=1), "earlier"),
    ],
)
def test_a_page_from_another_day_acknowledges_nothing(form_day: date, stale: str) -> None:
    result = check_in.todays_check_in(record((work("a"), None)), TODAY, frozenset())
    reviewed = check_in.reviewed_rows(
        result, form_day=form_day, today=TODAY, shown=shown_of(result, "a")
    )
    assert reviewed.stale == stale
    assert (reviewed.acknowledge, reviewed.changed, reviewed.added) == ((), (), ())


def test_a_row_shown_twice_counts_once_and_an_unreadable_row_is_never_acknowledged() -> None:
    result = check_in.todays_check_in(
        record((work("a"), None), (work("b"), standing("b", unreadable=True))),
        TODAY,
        frozenset(),
    )
    shown = shown_of(result, "a", "b")
    reviewed = check_in.reviewed_rows(
        result, form_day=TODAY, today=TODAY, shown=[*shown, ("a", "r-other", "0" * 16), *shown]
    )
    assert reviewed.acknowledge == (("a", None),)
    assert (reviewed.changed, reviewed.added) == ((), ())


def day_of(*settled: str | None, day: date = TODAY) -> check_in.CheckIn:
    """A check-in whose rows are settled as named: ``None`` is an open row."""
    items = []
    acknowledged: set[tuple[str, str | None]] = set()
    for count, how in enumerate(settled):
        name = f"w{count}"
        status = None
        if how == "updated":
            status = standing(name, said(name, f"r{count}", "not_yet", day))
        elif how == "done":
            status = standing(name, said(name, f"r{count}", "done", day - timedelta(days=1)))
        elif how == "reviewed":
            acknowledged.add((name, None))
        items.append((work(name, due=day + timedelta(days=1)), status))
    result = check_in.todays_check_in(record(*items), day, frozenset(acknowledged))
    assert [row.settled for row in result.rows] == (list(settled) if result.school_day else [])
    return result


@pytest.mark.parametrize(
    ("result", "enrolled", "already", "expected"),
    [
        (day_of("updated", "reviewed"), True, False, True),
        (day_of("reviewed"), True, False, True),
        (day_of("updated"), True, False, True),
        (day_of("updated", "reviewed"), False, False, False),
        (day_of("updated", "reviewed"), True, True, False),
        (day_of("updated", None), True, False, False),
        (day_of("done"), True, False, False),
        (day_of(), True, False, False),
        (day_of("updated", day=SATURDAY), True, False, False),
    ],
)
def test_when_a_day_completes(
    result: check_in.CheckIn, enrolled: bool, already: bool, expected: bool
) -> None:
    assert check_in.completes(result, enrolled=enrolled, already_completed=already) is expected


def test_what_came_onto_the_list_after_completion_is_told_from_what_changed() -> None:
    result = day_of("updated", None, None, "reviewed")
    assert check_in.since_completion(result, frozenset({"w0", "w1", "w3"})) == (1, 1)
    assert check_in.since_completion(result, frozenset({"w0", "w3"})) == (2, 0)
    assert check_in.since_completion(result, frozenset({"w0", "w1", "w2", "w3"})) == (0, 2)
    assert check_in.since_completion(result, None) == (0, 0)
    assert check_in.since_completion(day_of("updated"), frozenset()) == (0, 0)


@pytest.mark.parametrize(
    ("result", "enrolled", "reminded", "completed", "badge", "decision"),
    [
        (day_of(None), True, False, False, 0, check_in.SEND),
        (day_of(None), True, True, False, 1, check_in.ALREADY_REMINDED),
        (day_of(None), False, True, False, 0, check_in.NO_DEVICE),
        (day_of(None, day=SATURDAY), False, False, False, 0, check_in.NO_DEVICE),
        (day_of(None, day=SATURDAY), True, True, False, 0, check_in.WEEKEND),
        (day_of("updated", None), True, True, True, 0, check_in.COMPLETED),
        (day_of("updated", None), True, False, True, 0, check_in.COMPLETED),
        (day_of("updated"), True, True, False, 0, check_in.ALREADY_REMINDED),
        (day_of("updated"), True, False, False, 0, check_in.UP_TO_DATE),
        (day_of(), True, False, False, 0, check_in.UP_TO_DATE),
        (day_of("done"), True, False, False, 0, check_in.UP_TO_DATE),
    ],
)
def test_the_badge_and_the_reminder_decision(
    result: check_in.CheckIn,
    enrolled: bool,
    reminded: bool,
    completed: bool,
    badge: int,
    decision: str,
) -> None:
    assert (
        check_in.badge(result, enrolled=enrolled, reminded=reminded, completed=completed) == badge
    )
    assert (
        check_in.reminder_decision(
            result, enrolled=enrolled, reminded=reminded, completed=completed
        )
        == decision
    )


def test_the_decisions_are_six_plain_words() -> None:
    assert (
        check_in.SEND,
        check_in.NO_DEVICE,
        check_in.WEEKEND,
        check_in.UP_TO_DATE,
        check_in.COMPLETED,
        check_in.ALREADY_REMINDED,
    ) == ("send", "no_device", "weekend", "up_to_date", "completed", "already_reminded")


def test_the_folded_line() -> None:
    def line(result: check_in.CheckIn, listed: frozenset[str] | None = None) -> str:
        return check_in.folded_line(
            result, completed=listed is not None, listed_at_completion=listed
        )

    assert line(day_of(None, None, None, None, None, None)) == "Today's check-in: 6 to look at."
    assert line(day_of("updated", None)) == "Today's check-in: 1 to look at."
    assert line(day_of()) == "Today's check-in: nothing to look at."
    assert line(day_of("done")) == "Today's check-in: nothing to look at."
    assert line(day_of("updated", "reviewed")) == "Today's check-in: done."
    assert line(day_of("updated"), frozenset({"w0"})) == "Today's check-in: done."
    after = day_of("updated", None, None, None)
    assert line(after, frozenset({"w0"})) == "Today's check-in: done. 3 added since your check-in."
    assert (
        line(after, frozenset({"w0", "w1"}))
        == "Today's check-in: done. 2 added since your check-in. 1 changed since your check-in."
    )
    assert (
        line(after, frozenset({"w0", "w1", "w2", "w3"}))
        == "Today's check-in: done. 3 changed since your check-in."
    )


def test_the_sentences_of_a_finished_and_an_answered_check_in() -> None:
    assert check_in.done_line(1, 5) == "Check-in done for today. You updated 1 and reviewed 5."
    assert check_in.stale_line("yesterday") == (
        "That page was from yesterday. Here is today's check-in."
    )
    assert check_in.stale_line("earlier") == (
        "That page was from an earlier day. Here is today's check-in."
    )
    assert check_in.changed_line(1) == "1 changed while you were looking."
    assert check_in.added_line(1) == "1 was added while you were looking."
    assert check_in.added_line(2) == "2 were added while you were looking."
    assert check_in.STILL_OPEN == "Your check-in is still open."
    assert check_in.NO_UPDATE == "No update yet."
    assert check_in.UNREADABLE == "Your updates on this can't be read right now."
