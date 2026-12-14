# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in rules: which work is on today's list and by which rule, what a row
shows, what a card says, how a page is compared with the record, and when a reminder goes."""

import itertools
from datetime import UTC, date, datetime, timedelta

import pytest

from blossom import check_in
from blossom.assignment_status import AssignmentStatus
from blossom.check_in import CardInputs, Intent, Refused, Untouched
from blossom.hand_in import HandInEvent, HandInProjection, HandInState, project
from blossom.noticing import Everything
from blossom.stores.project_state import Assignment, StudentReport, StudentStatus

TODAY = date(2026, 12, 14)
"""A Monday."""
FRIDAY = date(2026, 12, 11)
THURSDAY = date(2026, 12, 10)
SATURDAY = date(2026, 12, 12)
LONG_AGO = date(2026, 10, 1)
STATES: tuple[HandInState, ...] = ("turned_in", "needs_hand_in", "not_required", "unknown")
Item = tuple[Assignment, StudentReport | None, HandInState | None]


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


def said(
    name: str, report_id: str, status: StudentStatus, day: date, note: str | None = None
) -> StudentReport:
    """A report of hers."""
    return StudentReport(
        report_id=report_id,
        assignment_id=name,
        operation="report",
        status=status,
        note=note,
        reported_at=datetime(day.year, day.month, day.day, 20, tzinfo=UTC),
        reported_on=day,
    )


def standing(
    name: str, head: StudentReport | None = None, *, unreadable: bool = False
) -> AssignmentStatus:
    """What stands about one assignment's work."""
    return AssignmentStatus(
        assignment_id=name, head=head, asserted=head, school={}, updates_unavailable=unreadable
    )


def turn_in(
    name: str,
    state: HandInState,
    day: date = FRIDAY,
    action: str | None = None,
    event_id: str | None = None,
) -> HandInProjection:
    """What stands about turning one assignment in, from one report of hers."""
    return project(
        name,
        [
            HandInEvent(
                event_id=event_id or f"h-{name}",
                assignment_id=name,
                operation="report",
                state=state,
                next_action=action,
                reported_at=datetime(day.year, day.month, day.day, 20, tzinfo=UTC),
                reported_on=day,
            )
        ],
    )


def record(
    *items: Item,
    chosen: dict[date, frozenset[str]] | None = None,
    work_unreadable: frozenset[str] = frozenset(),
    hand_in_unreadable: frozenset[str] = frozenset(),
) -> Everything:
    """The record at one reading: each assignment, her standing report and hand-in state."""
    return Everything(
        assignments=[item for item, _, _ in items],
        records={item.assignment_id: [] for item, _, _ in items},
        statuses={
            item.assignment_id: standing(
                item.assignment_id, head, unreadable=item.assignment_id in work_unreadable
            )
            for item, head, _ in items
        },
        hand_ins={
            item.assignment_id: (
                project(item.assignment_id, [])
                if state is None
                else turn_in(item.assignment_id, state)
            )
            for item, _, state in items
            if item.assignment_id not in hand_in_unreadable
        },
        hand_ins_unavailable=hand_in_unreadable,
        catch_up=chosen or {},
    )


def listed(everything: Everything, day: date = TODAY) -> list[tuple[str, str | None]]:
    """Each row of the day's list: the assignment and the rule that put it there."""
    return [(row.assignment_id, row.rule) for row in check_in.todays_check_in(everything, day).rows]


OLD = work("old", due=LONG_AGO)
"""Work due long before the planning week."""

LIST_RULES = [
    ("in the plan with no update", work("a"), None, None, TODAY, check_in.IN_THE_PLAN),
    (
        "in the plan, not yet",
        work("a"),
        said("a", "r", "not_yet", FRIDAY),
        None,
        TODAY,
        check_in.IN_THE_PLAN,
    ),
    (
        "in the plan and not done comes before still to turn in",
        work("a"),
        None,
        "needs_hand_in",
        TODAY,
        check_in.IN_THE_PLAN,
    ),
    ("undated and not done", work("a", due=None), None, None, TODAY, check_in.IN_THE_PLAN),
    (
        "done and still to turn in",
        work("a"),
        said("a", "r", "done", THURSDAY),
        "needs_hand_in",
        TODAY,
        check_in.STILL_TO_TURN_IN,
    ),
    ("old and still to turn in", OLD, None, "needs_hand_in", TODAY, check_in.STILL_TO_TURN_IN),
    (
        "done on Friday with no turn-in answer, on Monday",
        work("a"),
        said("a", "r", "done", FRIDAY),
        None,
        TODAY,
        check_in.FINISHED,
    ),
    (
        "done on Friday with not sure, on Monday",
        work("a"),
        said("a", "r", "done", FRIDAY),
        "unknown",
        TODAY,
        check_in.FINISHED,
    ),
    (
        "done on Friday with no turn-in answer, on Tuesday",
        work("a"),
        said("a", "r", "done", FRIDAY),
        None,
        TODAY + timedelta(days=1),
        None,
    ),
    (
        "done on Thursday with no turn-in answer, on Monday",
        work("a"),
        said("a", "r", "done", THURSDAY),
        None,
        TODAY,
        None,
    ),
    (
        "undated, done today with no turn-in answer",
        work("a", due=None),
        said("a", "r", "done", TODAY),
        None,
        TODAY,
        check_in.FINISHED,
    ),
    (
        "old work done today with no turn-in answer",
        OLD,
        said("old", "r", "done", TODAY),
        None,
        TODAY,
        check_in.FINISHED,
    ),
    ("done and turned in", work("a"), said("a", "r", "done", TODAY), "turned_in", TODAY, None),
    (
        "done with nothing to turn in",
        work("a"),
        said("a", "r", "done", TODAY),
        "not_required",
        TODAY,
        None,
    ),
    ("old work with no update, outside the plan", OLD, None, None, TODAY, None),
    ("old work, not sure and not done", OLD, None, "unknown", TODAY, None),
]


@pytest.mark.parametrize(
    ("item", "head", "state", "day", "rule"),
    [case[1:] for case in LIST_RULES],
    ids=[str(case[0]) for case in LIST_RULES],
)
def test_which_rule_puts_work_on_the_list(
    item: Assignment,
    head: StudentReport | None,
    state: HandInState | None,
    day: date,
    rule: str | None,
) -> None:
    expected = [] if rule is None else [(item.assignment_id, rule)]

    assert listed(record((item, head, state)), day) == expected


def test_only_rules_one_and_two_can_cause_a_reminder() -> None:
    everything = record(
        (work("plan"), None, None),
        (work("turn"), said("turn", "r1", "done", THURSDAY), "needs_hand_in"),
        (work("fin"), said("fin", "r2", "done", TODAY), None),
    )

    rows = check_in.todays_check_in(everything, TODAY).rows

    assert [(row.assignment_id, row.reminds) for row in rows] == [
        ("plan", True),
        ("turn", True),
        ("fin", False),
    ]


def test_the_list_is_in_the_records_order_whatever_rule_lists_a_row() -> None:
    everything = record(
        (OLD, None, "needs_hand_in"),
        (work("b"), said("b", "r", "done", TODAY), None),
        (work("c"), None, None),
    )

    assert listed(everything) == [
        ("old", check_in.STILL_TO_TURN_IN),
        ("b", check_in.FINISHED),
        ("c", check_in.IN_THE_PLAN),
    ]


def test_earlier_work_is_listed_by_the_plan_only_when_chosen_for_today() -> None:
    assert listed(record((OLD, None, None))) == []
    assert listed(record((OLD, None, None), chosen={TODAY: frozenset({"old"})})) == [
        ("old", check_in.IN_THE_PLAN)
    ]


@pytest.mark.parametrize("day", [SATURDAY, SATURDAY + timedelta(days=1)])
def test_a_weekend_has_no_list(day: date) -> None:
    result = check_in.todays_check_in(record((work("a", due=day), None, None)), day)

    assert (result.school_day, result.rows, result.unreadable) == (False, (), ())


@pytest.mark.parametrize(
    ("day", "following"),
    [
        (TODAY, TODAY + timedelta(days=1)),
        (THURSDAY, FRIDAY),
        (FRIDAY, TODAY),
        (SATURDAY, TODAY),
        (SATURDAY + timedelta(days=1), TODAY),
    ],
)
def test_the_next_school_day_skips_the_weekend(day: date, following: date) -> None:
    assert check_in.next_school_day(day) == following


def test_work_that_cannot_be_read_is_left_out_and_named_apart() -> None:
    everything = record(
        (work("a"), None, None),
        (work("b"), None, None),
        (work("c"), None, None),
        work_unreadable=frozenset({"b"}),
        hand_in_unreadable=frozenset({"c"}),
    )

    result = check_in.todays_check_in(everything, TODAY)

    assert [row.assignment_id for row in result.rows] == ["a"]
    assert [item.assignment_id for item in result.unreadable] == ["b", "c"]
    assert check_in.row_of(everything, "b", TODAY) is None
    assert check_in.row_of(everything, "c", TODAY) is None
    assert check_in.row_of(everything, "missing", TODAY) is None


def test_old_work_whose_turn_in_record_cannot_be_read_is_named_and_settled_work_is_not() -> None:
    everything = record(
        (OLD, None, None),
        (work("gone", due=LONG_AGO), None, "turned_in"),
        hand_in_unreadable=frozenset({"old"}),
        work_unreadable=frozenset({"gone"}),
    )

    result = check_in.todays_check_in(everything, TODAY)

    assert [item.assignment_id for item in result.unreadable] == ["old"]
    assert result.rows == ()
    assert check_in.not_possible(result)


def test_a_row_carries_both_heads_the_note_and_the_next_step() -> None:
    head = said("a", "r9", "done", THURSDAY, note="pages 3 to 5")
    everything = record((work("a"), head, None))
    everything.hand_ins["a"] = turn_in("a", "needs_hand_in", action="Put it in the tray")

    row = check_in.row_of(everything, "a", TODAY)

    assert row is not None
    assert (row.work, row.work_head, row.note) == ("done", "r9", "pages 3 to 5")
    assert (row.hand_in, row.hand_in_head, row.next_step) == (
        "needs_hand_in",
        "h-a",
        "Put it in the tray",
    )
    blank = check_in.row_of(record((work("b"), None, None)), "b", TODAY)
    assert blank is not None
    assert (blank.work, blank.work_head, blank.hand_in, blank.hand_in_head) == (
        None,
        None,
        None,
        None,
    )


def test_a_row_off_the_list_is_read_with_no_rule() -> None:
    everything = record((OLD, said("old", "r", "done", LONG_AGO), "turned_in"))

    row = check_in.row_of(everything, "old", TODAY)

    assert row is not None
    assert (row.rule, row.reminds, row.work, row.hand_in) == (None, False, "done", "turned_in")


def test_what_a_row_shows() -> None:
    everything = record(
        (work("a", due=TODAY, course="Science"), said("a", "r", "done", FRIDAY), "needs_hand_in"),
        (work("b", due=None), None, None),
        (work("c", due=TODAY + timedelta(days=2)), said("c", "r2", "not_yet", FRIDAY), "unknown"),
    )
    rows = {row.assignment_id: row for row in check_in.todays_check_in(everything, TODAY).rows}

    first = check_in.row_words(rows["a"], TODAY)
    second = check_in.row_words(rows["b"], TODAY)
    third = check_in.row_words(rows["c"], TODAY)

    assert (first.title, first.course, first.due, first.work, first.hand_in) == (
        "Sheet a",
        "Science",
        "Due today",
        "Done",
        "Still to turn in",
    )
    assert (second.due, second.work, second.hand_in) == ("No due date", "No update yet", None)
    assert (third.due, third.work, third.hand_in) == (
        "Due Wednesday, December 16",
        "Not yet",
        "Not sure",
    )
    assert check_in.HAND_IN_WORDS == {
        "turned_in": "Turned in",
        "needs_hand_in": "Still to turn in",
        "not_required": "Nothing to turn in",
        "unknown": "Not sure",
    }


def test_the_digest_changes_with_each_of_the_five_things_a_row_shows() -> None:
    def seen(item: Assignment, head: StudentReport | None, state: HandInState | None) -> str:
        row = check_in.row_of(record((item, head, state)), "a", TODAY)
        assert row is not None
        return check_in.row_words(row, TODAY).seen

    plain = work("a")
    base = seen(plain, None, None)
    retitled = plain.model_copy(update={"title": "Sheet a, part two"})

    different = {
        base,
        seen(retitled, None, None),
        seen(work("a", course="Art"), None, None),
        seen(work("a", due=TODAY), None, None),
        seen(plain, said("a", "r", "not_yet", FRIDAY), None),
        seen(plain, None, "unknown"),
    }

    assert len(different) == 6
    assert seen(plain, None, None) == base
    assert seen(plain, said("a", "r", "not_yet", THURSDAY), None) == seen(
        plain, said("a", "other", "not_yet", FRIDAY), None
    )
    swapped = work("a", course="Sheet a").model_copy(update={"title": "Math"})
    assert seen(swapped, None, None) != base


# ------------------------------------------------------------------- what a card says


def card(
    *,
    drawn: bool = True,
    finished: bool = False,
    not_finished: bool = False,
    quick: str | None = None,
    more: str | None = None,
    next_step: str | None = None,
) -> CardInputs:
    """What one card of a form carried."""
    return CardInputs(
        drawn=drawn,
        finished=finished,
        not_finished=not_finished,
        quick=quick,
        more=more,
        next_step=next_step,
    )


def one_rule_at_a_time(
    saved_work: str | None, saved_hand_in: str | None, inputs: CardInputs
) -> Untouched | Intent | Refused:
    """What a card says, worked out one rule at a time, as a table would read it."""
    tick_answers = inputs.finished and saved_work != "done"
    not_finished_answers = inputs.not_finished and saved_work != "not_yet"
    if tick_answers and not_finished_answers:
        return Refused(check_in.TWO_FINISHED)
    said_work: str | None = None
    if tick_answers:
        said_work = "done"
    elif not_finished_answers or (saved_work == "done" and not inputs.finished):
        said_work = "not_yet"
    quick = inputs.quick if inputs.quick != saved_hand_in else None
    if not (said_work == "done" or saved_work == "done"):
        quick = None
    more = inputs.more if inputs.more != saved_hand_in else None
    if quick is not None and more is not None and quick != more:
        return Refused(check_in.TWO_TURN_INS)
    said_hand_in = quick if quick is not None else more
    if said_work is None and said_hand_in is None:
        return Untouched()
    return Intent(work=said_work, hand_in=said_hand_in, next_step=None)


EVERY_CARD = list(
    itertools.product(
        (None, "not_yet", "done"),
        (None, *STATES),
        (False, True),
        (False, True),
        (None, *STATES),
        (None, *STATES),
    )
)


def test_what_a_card_says_for_every_saved_state_and_every_input_the_rules_tell_apart() -> None:
    assert len(EVERY_CARD) == 3 * 5 * 2 * 2 * 5 * 5
    for saved_work, saved_hand_in, finished, not_finished, quick, more in EVERY_CARD:
        inputs = card(finished=finished, not_finished=not_finished, quick=quick, more=more)

        answer = check_in.card_says(saved_work, saved_hand_in, inputs)

        assert answer == one_rule_at_a_time(saved_work, saved_hand_in, inputs), (
            saved_work,
            saved_hand_in,
            inputs,
        )


NAMED_CARDS: list[tuple[str, str | None, str | None, CardInputs, Untouched | Intent | Refused]] = [
    ("nothing touched", None, None, card(), Untouched()),
    ("a tick on work not done", None, None, card(finished=True), Intent("done", None, None)),
    (
        "a tick on work saved not yet",
        "not_yet",
        None,
        card(finished=True),
        Intent("done", None, None),
    ),
    ("tick, Yes, untick", None, None, card(quick="turned_in"), Untouched()),
    (
        "a tick and Yes",
        None,
        None,
        card(finished=True, quick="turned_in"),
        Intent("done", "turned_in", None),
    ),
    ("a saved Done left ticked", "done", None, card(finished=True), Untouched()),
    ("a saved Done unticked", "done", "needs_hand_in", card(), Intent("not_yet", None, None)),
    (
        "a saved Done unticked with a quick answer",
        "done",
        None,
        card(quick="not_required"),
        Intent("not_yet", "not_required", None),
    ),
    (
        "a quick answer on a saved Done",
        "done",
        None,
        card(finished=True, quick="needs_hand_in"),
        Intent(None, "needs_hand_in", None),
    ),
    (
        "the saved turn-in answer again",
        "done",
        "unknown",
        card(finished=True, quick="unknown", more="unknown"),
        Untouched(),
    ),
    (
        "a deliberate Yes on unfinished work",
        None,
        None,
        card(more="turned_in"),
        Intent(None, "turned_in", None),
    ),
    (
        "not finished yet on no update",
        None,
        None,
        card(not_finished=True),
        Intent("not_yet", None, None),
    ),
    ("not finished yet on a saved Not yet", "not_yet", None, card(not_finished=True), Untouched()),
    (
        "not finished yet on a saved Done",
        "done",
        None,
        card(finished=True, not_finished=True),
        Intent("not_yet", None, None),
    ),
    (
        "finished and not finished",
        None,
        None,
        card(finished=True, not_finished=True, more="turned_in"),
        Refused(check_in.TWO_FINISHED),
    ),
    (
        "two turn-in answers",
        "done",
        None,
        card(finished=True, quick="turned_in", more="unknown"),
        Refused(check_in.TWO_TURN_INS),
    ),
    (
        "the same turn-in answer twice",
        "done",
        None,
        card(finished=True, quick="turned_in", more="turned_in"),
        Intent(None, "turned_in", None),
    ),
    (
        "a dropped quick answer beside a deliberate one",
        None,
        None,
        card(quick="turned_in", more="unknown"),
        Intent(None, "unknown", None),
    ),
    (
        "from still to turn in to not sure",
        "done",
        "needs_hand_in",
        card(finished=True, more="unknown"),
        Intent(None, "unknown", None),
    ),
]


@pytest.mark.parametrize(
    ("saved_work", "saved_hand_in", "inputs", "expected"),
    [case[1:] for case in NAMED_CARDS],
    ids=[case[0] for case in NAMED_CARDS],
)
def test_what_each_named_card_says(
    saved_work: str | None,
    saved_hand_in: str | None,
    inputs: CardInputs,
    expected: Untouched | Intent | Refused,
) -> None:
    assert check_in.card_says(saved_work, saved_hand_in, inputs) == expected


def test_a_square_that_was_not_drawn_is_never_read_as_unticked() -> None:
    assert check_in.card_says("done", None, card(drawn=False)) == Untouched()
    assert check_in.card_says("done", None, card(drawn=False, more="turned_in")) == Intent(
        None, "turned_in", None
    )


def test_a_next_step_goes_only_with_a_still_to_turn_in_answer() -> None:
    step = "Put it in the tray"

    assert check_in.card_says(
        "done", None, card(finished=True, quick="needs_hand_in", next_step=step)
    ) == Intent(None, "needs_hand_in", step)
    assert check_in.card_says(
        "done", None, card(finished=True, quick="turned_in", next_step=step)
    ) == Intent(None, "turned_in", None)
    assert check_in.card_says("done", None, card(finished=True, next_step=step)) == Untouched()
    assert (
        check_in.card_says(
            "done", "needs_hand_in", card(finished=True, more="needs_hand_in", next_step=step)
        )
        == Untouched()
    )


def test_an_answer_that_is_no_state_is_refused_as_no_form_of_this_page() -> None:
    with pytest.raises(ValueError, match="turn-in answer"):
        check_in.card_says(None, None, card(more="maybe"))


# ------------------------------------------------------------- a page against the record


def page_of(everything: Everything, version: int = 0, *off: str) -> check_in.Page:
    """The page a reading of the record draws, with these rows picked off the list."""
    result = check_in.todays_check_in(everything, TODAY)
    off_list = []
    for name in off:
        row = check_in.row_of(everything, name, TODAY)
        assert row is not None
        off_list.append(check_in.shown_row(row, TODAY))
    return check_in.Page(
        day=TODAY,
        version=version,
        rows=tuple(check_in.shown_row(row, TODAY) for row in result.rows),
        picked=tuple(off),
        off_list=tuple(off_list),
    )


def difference(
    page: check_in.Page, everything: Everything, version: int = 0
) -> check_in.Difference:
    """What differs between a page and a reading of the record."""
    return check_in.compare(
        page, check_in.todays_check_in(everything, TODAY), everything, version=version
    )


def test_a_page_of_the_record_as_it_is_differs_in_nothing() -> None:
    everything = record((work("a"), None, None), (work("b"), None, None), (OLD, None, "turned_in"))

    result = difference(page_of(everything, 3, "old"), everything, 3)

    assert result == check_in.Difference()
    assert result.same


def test_a_page_differs_by_row_changed_new_and_gone() -> None:
    before = record(
        (work("a"), None, None),
        (work("b"), None, None),
        (work("c"), None, None),
        (work("d"), None, None),
        (OLD, None, "turned_in"),
        (work("off", due=LONG_AGO), None, "turned_in"),
    )
    after = record(
        (work("a"), None, None),
        (work("b"), said("b", "r", "not_yet", TODAY), None),
        (work("c", due=TODAY + timedelta(days=3)), None, None),
        (work("d"), said("d", "r2", "done", TODAY), "turned_in"),
        (work("e"), None, None),
        (OLD, None, "not_required"),
    )

    result = difference(page_of(before, 0, "old", "off"), after)

    assert (result.day, result.version) == (False, False)
    assert result.changed == ("b", "c", "old")
    assert result.new == ("e",)
    assert result.gone == ("d", "off")
    assert not result.same


def test_a_head_that_moved_under_the_same_words_is_a_changed_row() -> None:
    before = record((work("a"), said("a", "r1", "not_yet", FRIDAY), "unknown"))
    reworded = record((work("a"), said("a", "r3", "not_yet", FRIDAY), "unknown"))
    turned = record((work("a"), said("a", "r1", "not_yet", FRIDAY), "unknown"))
    turned.hand_ins["a"] = turn_in("a", "unknown", event_id="h-later")

    assert difference(page_of(before), before).same
    assert difference(page_of(before), reworded).changed == ("a",)
    assert difference(page_of(before), turned).changed == ("a",)


def test_a_head_that_moved_under_the_same_words_of_a_picked_row_off_the_list_is_changed() -> None:
    before = record((work("a"), None, None), (OLD, said("old", "r1", "done", FRIDAY), "turned_in"))
    reworded = record(
        (work("a"), None, None), (OLD, said("old", "r3", "done", FRIDAY), "turned_in")
    )
    turned = record((work("a"), None, None), (OLD, said("old", "r1", "done", FRIDAY), "turned_in"))
    turned.hand_ins["old"] = turn_in("old", "turned_in", event_id="h-later")
    shown = page_of(before, 0, "old")

    assert [row.assignment_id for row in shown.off_list] == ["old"]
    assert difference(shown, before).same
    assert difference(shown, reworded).changed == ("old",)
    assert difference(shown, turned).changed == ("old",)


def test_a_picked_row_that_came_onto_the_list_is_new() -> None:
    before = record((work("a"), None, None), (OLD, None, None))
    after = record((work("a"), None, None), (OLD, None, "needs_hand_in"))

    assert difference(page_of(before, 0, "old"), after).new == ("old",)


def test_a_page_of_another_day_or_version_differs_whatever_its_rows() -> None:
    everything = record((work("a"), None, None))
    page = page_of(everything, 2)
    tomorrow = TODAY + timedelta(days=1)

    later = check_in.compare(
        page, check_in.todays_check_in(everything, tomorrow), everything, version=2
    )

    assert (later.day, later.same) == (True, False)
    assert difference(page, everything, 3) == check_in.Difference(version=True)
    assert not difference(page, everything, 3).same


# ------------------------------------------------------ pending, the reminder and the badge


def day_of(*rules: str, unreadable: int = 0, day: date = TODAY) -> check_in.CheckIn:
    """A day whose list has one row for each rule named, and so many unreadable ones."""
    items: list[Item] = []
    for index, rule in enumerate(rules):
        name = f"w{index}"
        if rule == check_in.IN_THE_PLAN:
            items.append((work(name, due=day + timedelta(days=1)), None, None))
        elif rule == check_in.STILL_TO_TURN_IN:
            items.append((work(name, due=LONG_AGO), None, "needs_hand_in"))
        else:
            items.append((work(name), said(name, f"r-{name}", "done", day), None))
    broken = [f"u{index}" for index in range(unreadable)]
    items.extend((work(name, due=day + timedelta(days=1)), None, None) for name in broken)
    return check_in.todays_check_in(record(*items, work_unreadable=frozenset(broken)), day)


def test_when_a_check_in_is_pending_and_when_it_is_not_possible() -> None:
    plan = day_of(check_in.IN_THE_PLAN)
    finished = day_of(check_in.FINISHED)
    unreadable = day_of(unreadable=2)
    empty = day_of()
    weekend = day_of(check_in.IN_THE_PLAN, day=SATURDAY)

    assert check_in.pending(plan, checked_in=False)
    assert check_in.pending(finished, checked_in=False)
    assert check_in.pending(day_of(check_in.IN_THE_PLAN, unreadable=1), checked_in=False)
    assert not check_in.pending(plan, checked_in=True)
    assert not check_in.pending(unreadable, checked_in=False)
    assert not check_in.pending(empty, checked_in=False)
    assert not check_in.pending(weekend, checked_in=False)
    assert check_in.not_possible(unreadable)
    assert not check_in.not_possible(plan)
    assert not check_in.not_possible(empty)
    assert not check_in.not_possible(weekend)


PLAN = (check_in.IN_THE_PLAN,)
DECISIONS: list[tuple[str, tuple[str, ...], bool, bool, bool, str, int]] = [
    ("no device", PLAN, False, False, False, check_in.NO_DEVICE, 0),
    ("a plan row", PLAN, True, False, False, check_in.SEND, 0),
    ("a turn-in row", (check_in.STILL_TO_TURN_IN,), True, False, False, check_in.SEND, 0),
    ("only a finished row", (check_in.FINISHED,), True, False, False, check_in.UP_TO_DATE, 0),
    ("nothing listed", (), True, False, False, check_in.UP_TO_DATE, 0),
    ("checked in", PLAN, True, False, True, check_in.CHECKED_IN, 0),
    ("reminded", PLAN, True, True, False, check_in.ALREADY_REMINDED, 1),
    ("reminded, then checked in", PLAN, True, True, True, check_in.CHECKED_IN, 0),
    ("reminded, no device", PLAN, False, True, False, check_in.NO_DEVICE, 0),
]


@pytest.mark.parametrize(
    ("rules", "enrolled", "reminded", "checked_in", "decision", "badge"),
    [case[1:] for case in DECISIONS],
    ids=[case[0] for case in DECISIONS],
)
def test_the_reminder_decision_and_the_badge(
    rules: tuple[str, ...],
    enrolled: bool,
    reminded: bool,
    checked_in: bool,
    decision: str,
    badge: int,
) -> None:
    day = day_of(*rules)

    assert (
        check_in.reminder_decision(day, enrolled=enrolled, reminded=reminded, checked_in=checked_in)
        == decision
    )
    assert check_in.badge(day, enrolled=enrolled, reminded=reminded, checked_in=checked_in) == badge


def test_a_weekend_and_a_day_of_only_unreadable_rows_send_nothing() -> None:
    weekend = day_of(check_in.IN_THE_PLAN, day=SATURDAY)
    unreadable = day_of(unreadable=1)

    assert (
        check_in.reminder_decision(weekend, enrolled=True, reminded=False, checked_in=False)
        == check_in.WEEKEND
    )
    assert (
        check_in.reminder_decision(unreadable, enrolled=True, reminded=False, checked_in=False)
        == check_in.UP_TO_DATE
    )


def test_the_decisions_are_six_plain_words() -> None:
    assert {
        check_in.SEND,
        check_in.NO_DEVICE,
        check_in.WEEKEND,
        check_in.UP_TO_DATE,
        check_in.CHECKED_IN,
        check_in.ALREADY_REMINDED,
    } == {"send", "no_device", "weekend", "up_to_date", "checked_in", "already_reminded"}


def test_counts_are_words_from_zero_to_twelve_and_digits_after() -> None:
    assert [check_in.count_words(count) for count in (0, 1, 2, 3, 11, 12, 13, 40)] == [
        "zero",
        "one",
        "two",
        "three",
        "eleven",
        "twelve",
        "13",
        "40",
    ]
