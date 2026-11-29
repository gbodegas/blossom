# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Her week's homework and the work given out for later are two sections of cards.

Each section is under a list heading named for this week or that week, says how many
assignments it has and how many are marked Done, and holds one closed group of finished
work named for the section. A section whose assignments are all Done says so in one line,
and an empty week counts and folds nothing. A parent reads each section's unfinished
cards grouped by what is known about the deadline; her own page keeps one list per
section. A card's title and the headings inside its Update fold take their levels from
the reader, and no two elements of a page share an id.

The made-up weeks of one student on a pinned day, with a fake clock for the Sunday edge.
Sections, folds and headings are cut from the pages' own HTML by matching their tags. No
model is asked.
"""

import pathlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Final

import pytest
from fastapi.testclient import TestClient

from blossom.reconciliation import SourceChannel, SourceConfidence
from blossom.routes.navigation import assignment_anchor, details_href, title_anchor
from blossom.routes.student import (
    InPlace,
    held_from_its_group,
    shown_with_finished,
    week_section,
)
from blossom.views import StudentAssignmentView
from tests.support import (
    ASSIGNED,
    CARD_ID,
    EMPTY_WEEK,
    FINISHED_FOLD,
    FIXTURE_WEEK,
    FOLD_STATE,
    FUTURE_WEEK_DONE,
    FUTURE_WEEK_DUE,
    FUTURE_WEEK_LATER,
    FUTURE_WEEK_LATER_DONE,
    HEADING,
    HER_PAGE,
    LATER_WEEK,
    LIST_HEADING,
    MADE_UP_WEEKS,
    NOTHING_TO_PLAN,
    NOW,
    ORDINARY_WEEK_ASSIGNMENTS,
    PAGE_HEADERS,
    PAST_WEEK,
    PAST_WEEK_DONE,
    PAST_WEEK_DUE,
    PAST_WEEK_LATER,
    PAST_WEEK_LATER_DONE,
    PAST_WEEK_LATER_OLD,
    PLAN_DATE,
    READERS,
    SUNDAY_CASE_MONDAY_SET,
    THAT_WEEK,
    TODAY,
    WEEK_ASSIGNMENTS_BY_ID,
    WEEK_DATE_IN_DOUBT,
    WEEK_DONE,
    WEEK_DUE_BEFORE_TODAY,
    WEEK_DUE_IN_IT,
    WEEK_DUE_LATER,
    WEEK_DUE_LATER_DONE,
    WEEK_DUE_TODAY,
    WEEK_DUE_TOMORROW,
    WEEK_GIVEN_FOR_LATER,
    WEEK_NO_DATE,
    WEEK_PARENT_SAYS_ANOTHER_DATE,
    WEEK_PLAIN,
    WEEK_TURNED_IN_NO_UPDATE,
    WEEK_UNREAD_CLAIM,
    Answer,
    a_sunday,
    after,
    all_finished_week,
    card_for,
    card_of,
    element_from,
    empty_week,
    evidence_on_details,
    finished_of,
    form_fields,
    is_open,
    lands_on,
    main_of,
    ordinary_week,
    other_weeks,
    page_of,
    reading,
    reads_as_parent,
    record,
    reported,
    save,
    section_of,
    spoil,
    status_of,
    store_of,
    top_folds,
    unfinished_of,
    update_fold,
    week_card,
    week_homework,
    words,
)


def groups_of(section: str) -> list[tuple[str, list[str]]]:
    """A section's unfinished cards as a parent reads them: each ``h3`` with the cards
    under it, and first, under no heading, the cards that come before any ``h3``."""
    pieces = re.split(r"<h3\b[^>]*>(.*?)</h3>", unfinished_of(section), flags=re.S)
    found = [("", CARD_ID.findall(pieces[0]))]
    for heading, under in zip(pieces[1::2], pieces[2::2], strict=True):
        found.append((words(heading), CARD_ID.findall(under)))
    return found


SETTLED: Final = "week-graph-set"
"""Recorded for Friday; the school portal gives that date and a family entry gives words
that read as no date."""


@pytest.mark.parametrize("reader", READERS)
def test_a_confirmed_date_beside_a_claim_that_reads_as_no_date_is_grouped_by_its_date(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """The school portal gives the record's date and a family entry gives words that read
    as no date: the date is the portal's, so the card has no date warning, no link to the
    sources and no line about the claim, and a parent reads it under Later this week,
    never under Date to check. The claim is listed on the details as not read as a date."""
    homework = week_homework(SETTLED, "Graph paper set", "Math", date(2026, 8, 21))
    claims = [
        record(SourceChannel.LMS, "2026-08-21"),
        record(SourceChannel.PARENT_ENTRY, WEEK_UNREAD_CLAIM),
    ]
    evidence_at = details_href(SETTLED, fragment="evidence", return_to="week", week=FIXTURE_WEEK)
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store_of(client).put_on_record([homework], {SETTLED: claims})
        page = main_of(page_of(client))
        evidence = words(evidence_on_details(client, evidence_at))

    card = card_of(page, SETTLED)
    said = words(card)
    assert "Due Friday, August 21" in said
    assert '<span class="source">School portal</span>' in card
    assert "Recorded date" not in said
    assert "Check this date" not in said
    assert 'class="confidence' not in card
    assert "See what the sources say" not in said
    assert "could not be read as a date" not in said
    assert WEEK_UNREAD_CLAIM not in said
    if reads_as_parent(reader):
        held = [
            heading
            for heading, cards in groups_of(section_of(page, "Due this week"))
            if SETTLED in cards
        ]
        assert held == ["Later this week (3)"]
    assert "school portal: 2026-08-21" in evidence
    assert f"family entry: {WEEK_UNREAD_CLAIM} Not read as a date." in evidence


NOT_READ: Final = "week-tide-chart"
"""Recorded for Friday or with no date; the school portal gives words that read as no date
and no source confirms the date."""


@pytest.mark.parametrize("recorded", ["a recorded date", "no recorded date"])
def test_a_value_that_reads_as_no_date_leaves_a_parents_card_in_its_deadline_group(
    recorded: str, tmp_path: pathlib.Path
) -> None:
    """No source confirms the date and the school portal's value reads as no date: the
    card's quiet line carries the link to the sources and no date warning, and a parent
    reads the card with a recorded date under that date's group, Later this week, and the
    card with none under Date to check, each under one heading."""
    on = date(2026, 8, 21) if recorded == "a recorded date" else None
    homework = week_homework(NOT_READ, "Tide chart", "Science", on)
    claims = [record(SourceChannel.LMS, WEEK_UNREAD_CLAIM)]
    with reading("a parent", tmp_path) as client:
        ordinary_week(client)
        store_of(client).put_on_record([homework], {NOT_READ: claims})
        page = main_of(page_of(client))

    card = card_of(page, NOT_READ)
    assert "could not be read as a date. See what the sources say." in words(card)
    assert "Check this date" not in words(card)
    assert 'class="confidence' not in card
    held = [
        heading.rsplit(" (", 1)[0]
        for heading, cards in groups_of(section_of(page, "Due this week"))
        if NOT_READ in cards
    ]
    assert held == (["Later this week"] if on else ["Date to check"])


def says(reader: str, *, turn_in_too: bool = True) -> str:
    """What a fold of finished work says under its name, in the reader's words."""
    whose = "Her" if reads_as_parent(reader) else "Your"
    said = f'<span class="fold-says">{whose} Done updates, not what the school has received</span>'
    if not reads_as_parent(reader) and turn_in_too:
        said += '<span class="fold-says">Turn-in updates are here too.</span>'
    return said


COUNT_LINE: Final = re.compile(r'<p class="note section-count">(.*?)</p>', re.S)


def count_said(section: str) -> str:
    """The whole count a section says under its heading, in words: its one count line,
    with the number of assignments and the number marked Done."""
    (line,) = COUNT_LINE.findall(section)
    return words(line)


# ------------------------------------------------------------------ sections and counts

# the week shown: (its address, the first section, the second, the two finished folds)
SHOWN: Final[dict[str, tuple[dict[str, str], str, str, str, str]]] = {
    "this week": (
        {},
        "Due this week",
        "Assigned this week, due later",
        "Finished, due this week",
        "Finished, due later",
    ),
    "a past week": (
        {"week": PAST_WEEK},
        "Due that week",
        "Assigned that week, due later",
        "Finished, due that week",
        "Finished, due later",
    ),
    "a future week": (
        {"week": LATER_WEEK},
        "Due that week",
        "Assigned that week, due later",
        "Finished, due that week",
        "Finished, due later",
    ),
}
COUNTS: Final = {
    "this week": ("9 assignments · 1 marked Done", "2 assignments · 1 marked Done"),
    "a past week": ("2 assignments · 1 marked Done", "3 assignments · 1 marked Done"),
    "a future week": ("2 assignments · 1 marked Done", "2 assignments · 1 marked Done"),
}
FINISHED: Final = {
    "this week": ([WEEK_DONE], [WEEK_DUE_LATER_DONE]),
    "a past week": ([PAST_WEEK_DONE], [PAST_WEEK_LATER_DONE]),
    "a future week": ([FUTURE_WEEK_DONE], [FUTURE_WEEK_LATER_DONE]),
}


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("shown", list(SHOWN))
def test_each_section_has_its_name_its_count_and_one_closed_fold_of_finished_work(
    shown: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """The week's homework and the work given out for later are two sections under
    list headings of one level, named for this week or that week, with no panel around
    the cards. Each says how many assignments it has and how many are marked Done before
    its first card, and holds one closed fold of finished work named for its section."""
    params, first, second, first_fold, second_fold = SHOWN[shown]
    with reading(reader, tmp_path) as client:
        if shown == "this week":
            ordinary_week(client)
        else:
            other_weeks(client)
        page = main_of(page_of(client, **params))

    assert (HEADING if shown == "this week" else THAT_WEEK) in page
    assert '<section class="panel assigned earlier-work"' in page
    assert ASSIGNED not in page
    for heading, fold, count, cards in zip(
        (first, second), (first_fold, second_fold), COUNTS[shown], FINISHED[shown], strict=True
    ):
        section = section_of(page, heading)
        first_card = CARD_ID.search(section)
        assert first_card is not None
        assert count_said(section[: first_card.start()]) == count
        assert finished_of(section) == [(False, f"{fold} (1) {FOLD_STATE}{says(reader)}", cards)]


@pytest.mark.parametrize("reader", READERS)
def test_a_section_with_one_assignment_counts_it_in_the_singular(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """One assignment is counted as 1 assignment, and the count line says nothing else."""
    with reading(reader, tmp_path) as client:
        a_sunday(client)
        page = main_of(page_of(client))

    section = section_of(page, "Assigned this week, due later")
    assert count_said(section) == "1 assignment · 0 marked Done"


@pytest.mark.parametrize("reader", READERS)
def test_a_section_whose_assignments_are_all_done_says_so_and_today_stays_as_it_is(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """With a Done update on every assignment, each section is its heading, its count,
    one line about the section alone, and its closed fold, with no card outside the fold.
    Today's panel keeps its own line and says nothing of the sections."""
    with reading(reader, tmp_path) as client:
        all_finished_week(client)
        page = main_of(page_of(client))

    today = element_from(page, page.index(TODAY))
    assert NOTHING_TO_PLAN in today
    assert "Each assignment here has a Done update." not in today
    for heading, fold, count, cards in (
        ("Due this week", "Finished, due this week", 9, WEEK_DUE_IN_IT),
        ("Assigned this week, due later", "Finished, due later", 2, WEEK_GIVEN_FOR_LATER),
    ):
        section = section_of(page, heading)
        open_part = unfinished_of(section)
        assert CARD_ID.findall(open_part) == []
        said = words(open_part)
        assert count_said(open_part) == f"{count} assignments · {count} marked Done"
        assert said.count("Each assignment here has a Done update.") == 1
        ((opened, summary, held),) = finished_of(section)
        assert not opened
        assert summary == f"{fold} ({count}) {FOLD_STATE}{says(reader)}"
        assert sorted(held) == sorted(cards)


@pytest.mark.parametrize("reader", READERS)
def test_an_empty_week_says_so_with_no_count_and_no_fold(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A week with nothing on record says no assignments are recorded as due, and counts
    and folds nothing."""
    with reading(reader, tmp_path) as client:
        empty_week(client)
        page = main_of(page_of(client))

    assert HEADING in page
    assert EMPTY_WEEK in page
    assert "marked Done" not in page
    assert FINISHED_FOLD not in page
    assert CARD_ID.findall(page) == []


# ------------------------------------------------------------------ updates that can't be read

UNREADABLE_WAYS: Final = {
    "a status that is neither": ("status", "finished"),
    "a moment that is no moment": ("reported_at", "not-a-moment"),
}
"""Each way a stored update is made unreadable: the column and the value written into it.
The second leaves the stored status as it was saved."""
CANT_BE_READ: Final = "updates on this assignment can't be read right now."
EACH_DONE: Final = "Each assignment here has a Done update."
STATUS_LINE: Final = re.compile(r'<p class="card-status">(.*?)</p>', re.S)
NUMBER_SHOWN: Final = re.compile(r"\((\d+)\)")


@dataclass(frozen=True)
class Unread:
    """A made-up week with some update records made unreadable, and what its page says.

    ``saved`` is the updates saved after the week is made, each an assignment and a
    status; ``spoiled`` is the assignments whose update records are then made unreadable;
    ``week`` and ``later`` are the whole count lines of the two sections, None for a
    section the page does not count."""

    make: Callable[[TestClient], None]
    params: dict[str, str]
    saved: tuple[tuple[str, str], ...]
    spoiled: tuple[str, ...]
    week: str | None
    later: str | None


WEEK_AS_IT_IS: Final = "9 assignments · 1 marked Done"
LATER_AS_IT_IS: Final = "2 assignments · 1 marked Done"
THE_OTHER_IS_NOT: Final = "The other assignment isn't marked Done"
THE_OTHER_IS: Final = "The other assignment is marked Done"
UNREAD: Final[dict[str, Unread]] = {
    "every record readable": Unread(ordinary_week, {}, (), (), WEEK_AS_IT_IS, LATER_AS_IT_IS),
    "every record readable and Done": Unread(
        all_finished_week,
        {},
        (),
        (),
        "9 assignments · 9 marked Done",
        "2 assignments · 2 marked Done",
    ),
    "a record that said Done": Unread(
        ordinary_week,
        {},
        (),
        (WEEK_DONE,),
        "9 assignments · Updates unavailable for 1 · 0 of the other 8 marked Done",
        LATER_AS_IT_IS,
    ),
    "a record that said Not yet": Unread(
        ordinary_week,
        {},
        (),
        (WEEK_DUE_TOMORROW,),
        "9 assignments · Updates unavailable for 1 · 1 of the other 8 marked Done",
        LATER_AS_IT_IS,
    ),
    "two records of one section": Unread(
        ordinary_week,
        {},
        (),
        (WEEK_DONE, WEEK_DUE_TOMORROW),
        "9 assignments · Updates unavailable for 2 · 0 of the other 7 marked Done",
        LATER_AS_IT_IS,
    ),
    "one Done record where every assignment is Done": Unread(
        all_finished_week,
        {},
        (),
        (WEEK_PLAIN,),
        "9 assignments · Updates unavailable for 1 · 8 of the other 8 marked Done",
        "2 assignments · 2 marked Done",
    ),
    "every record of the week's section": Unread(
        all_finished_week,
        {},
        (),
        WEEK_DUE_IN_IT,
        "9 assignments · Updates unavailable for all 9",
        "2 assignments · 2 marked Done",
    ),
    "every record of the later work": Unread(
        all_finished_week,
        {},
        (),
        WEEK_GIVEN_FOR_LATER,
        "9 assignments · 9 marked Done",
        "2 assignments · Updates unavailable for all 2",
    ),
    "the one assignment of the later work": Unread(
        a_sunday,
        {},
        ((SUNDAY_CASE_MONDAY_SET, "done"),),
        (SUNDAY_CASE_MONDAY_SET,),
        None,
        "1 assignment · Updates unavailable",
    ),
    "the one assignment of the week's section": Unread(
        a_sunday,
        {"week": LATER_WEEK},
        ((SUNDAY_CASE_MONDAY_SET, "not_yet"),),
        (SUNDAY_CASE_MONDAY_SET,),
        "1 assignment · Updates unavailable",
        None,
    ),
    "one of two, the other not Done": Unread(
        ordinary_week,
        {},
        (),
        (WEEK_DUE_LATER_DONE,),
        WEEK_AS_IT_IS,
        f"2 assignments · Updates unavailable for 1 · {THE_OTHER_IS_NOT}",
    ),
    "one of two, the other Done": Unread(
        ordinary_week,
        {},
        ((WEEK_DUE_LATER, "not_yet"),),
        (WEEK_DUE_LATER,),
        WEEK_AS_IT_IS,
        f"2 assignments · Updates unavailable for 1 · {THE_OTHER_IS}",
    ),
    "one of two Done records": Unread(
        all_finished_week,
        {},
        (),
        (WEEK_DUE_LATER,),
        "9 assignments · 9 marked Done",
        f"2 assignments · Updates unavailable for 1 · {THE_OTHER_IS}",
    ),
    "two of three, the other not Done": Unread(
        other_weeks,
        {"week": PAST_WEEK},
        ((PAST_WEEK_LATER_OLD, "not_yet"),),
        (PAST_WEEK_LATER_DONE, PAST_WEEK_LATER_OLD),
        "2 assignments · 1 marked Done",
        f"3 assignments · Updates unavailable for 2 · {THE_OTHER_IS_NOT}",
    ),
    "two of three, the other Done": Unread(
        other_weeks,
        {"week": PAST_WEEK},
        ((PAST_WEEK_LATER, "done"), (PAST_WEEK_LATER_OLD, "done")),
        (PAST_WEEK_LATER, PAST_WEEK_LATER_OLD),
        "2 assignments · 1 marked Done",
        f"3 assignments · Updates unavailable for 2 · {THE_OTHER_IS}",
    ),
}
"""The made-up weeks whose update records are made unreadable, by what is spoiled."""


def headings_of(built: Unread) -> tuple[str, str]:
    """The names of the two sections on the page of the week this state shows."""
    this = "that" if "week" in built.params else "this"
    return f"Due {this} week", f"Assigned {this} week, due later"


def unread_page(built: Unread, way: str, reader: str, tmp_path: pathlib.Path) -> str:
    """The main part of the week's page after the state's updates are saved and the
    records it names are made unreadable this way."""
    column, value = UNREADABLE_WAYS[way]
    with reading(reader, tmp_path) as client:
        built.make(client)
        store = store_of(client)
        for name, status in built.saved:
            reported(store, status, name)
        for name in built.spoiled:
            spoil(store, "student_reports", column, value, name)
        return main_of(page_of(client, **built.params))


def has_section(page: str, heading: str) -> bool:
    """Whether the page has a section under exactly this list heading."""
    return any(words(found.group(1)) == heading for found in LIST_HEADING.finditer(page))


def count_or_none(page: str, heading: str) -> str | None:
    """A section's one count line in words, or None when the page has no such section or
    the section counts nothing."""
    if not has_section(page, heading):
        return None
    found = COUNT_LINE.findall(section_of(page, heading))
    if not found:
        return None
    (line,) = found
    return words(line)


def status_said(card: str) -> str:
    """What a card says of her update and of turning it in with every fold closed: its
    status line, which sits in no fold of the card."""
    closed = card
    for fold in top_folds(card):
        closed = closed.replace(fold, "", 1)
    found = STATUS_LINE.search(closed)
    assert found is not None, card[:200]
    return words(found.group(1))


def cards_read(section: str) -> tuple[list[str], list[str]]:
    """Read from a section's own cards: those whose status line says the updates can't be
    read and, among the others, those whose status line carries a Done update."""
    unread, done = [], []
    for name in CARD_ID.findall(section):
        said = status_said(card_of(section, name))
        if CANT_BE_READ in said:
            unread.append(name)
        elif "update: Done" in said:
            done.append(name)
    return unread, done


def line_for(assignments: int, unread: int, done: int) -> str:
    """The count line of a section with this many assignments, this many of them with
    updates that can't be read, and this many Done updates among the others."""
    size = f"{assignments} assignment{'' if assignments == 1 else 's'}"
    others = assignments - unread
    if unread == 0:
        return f"{size} · {done} marked Done"
    if assignments == 1:
        return f"{size} · Updates unavailable"
    if others == 0:
        return f"{size} · Updates unavailable for all {assignments}"
    if others == 1:
        return f"{size} · Updates unavailable for {unread} · " + (
            THE_OTHER_IS if done else THE_OTHER_IS_NOT
        )
    return f"{size} · Updates unavailable for {unread} · {done} of the other {others} marked Done"


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("way", list(UNREADABLE_WAYS))
@pytest.mark.parametrize("state", list(UNREAD))
def test_a_section_says_how_many_updates_are_unavailable_and_counts_done_among_the_others(
    state: str, way: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A section's count line, whole, for every reader and whichever part of a stored
    update can't be read. With every record readable it counts the Done updates. With
    some unreadable it says for how many updates are unavailable and counts the Done
    updates of the others, or, with one other assignment, says whether that one is marked
    Done. With every record unreadable it says updates are unavailable for all of them,
    and for a single assignment only that updates are unavailable. A section with every
    record readable keeps its line beside one that does not."""
    built = UNREAD[state]
    page = unread_page(built, way, reader, tmp_path)

    week, later = headings_of(built)
    assert count_or_none(page, week) == built.week
    assert count_or_none(page, later) == built.later


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("way", list(UNREADABLE_WAYS))
@pytest.mark.parametrize("state", list(UNREAD))
def test_a_sections_count_is_what_its_own_cards_say(
    state: str, way: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """Read from the page alone: the cards of a section whose status line says the updates
    can't be read are the ones made unreadable, and the section's count line is the
    wording for its number of cards, that number of unreadable ones, and the Done updates
    the other cards' status lines carry."""
    built = UNREAD[state]
    page = unread_page(built, way, reader, tmp_path)

    counted = 0
    for heading in headings_of(built):
        if count_or_none(page, heading) is None:
            continue
        counted += 1
        section = section_of(page, heading)
        names = CARD_ID.findall(section)
        unread, done = cards_read(section)
        assert sorted(unread) == sorted(name for name in built.spoiled if name in names)
        assert count_said(section) == line_for(len(names), len(unread), len(done))
    assert counted


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("way", list(UNREADABLE_WAYS))
@pytest.mark.parametrize("state", list(UNREAD))
def test_a_card_whose_updates_cannot_be_read_is_in_the_open_and_each_number_counts_its_cards(
    state: str, way: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A card whose updates can't be read sits outside the fold of finished work and says
    so in the reader's words with every fold closed. The fold of finished work stays
    closed and its number is the cards inside it, a section holding such a card does not
    say each assignment has a Done update, and for a parent each deadline group's number
    is the cards under its heading, the unreadable card under exactly one."""
    built = UNREAD[state]
    page = unread_page(built, way, reader, tmp_path)

    whose = "Her" if reads_as_parent(reader) else "Your"
    for heading in headings_of(built):
        if not has_section(page, heading):
            continue
        section = section_of(page, heading)
        here = [name for name in built.spoiled if name in CARD_ID.findall(section)]
        in_the_open = CARD_ID.findall(unfinished_of(section))
        for name in here:
            assert name in in_the_open
            assert f"{whose} {CANT_BE_READ}" in status_said(card_of(section, name))
        for opened, summary, held in finished_of(section):
            assert not opened
            number = NUMBER_SHOWN.search(summary)
            assert number is not None, summary
            assert int(number.group(1)) == len(held)
        if here:
            assert EACH_DONE not in words(section)
        if reads_as_parent(reader):
            groups = groups_of(section)
            assert groups[0] == ("", [])
            for group, cards in groups[1:]:
                number = NUMBER_SHOWN.search(group)
                assert number is not None, group
                assert int(number.group(1)) == len(cards)
            for name in here:
                assert sum(name in cards for _, cards in groups) == 1


def a_card(name: str, status: str | None, *, unavailable: bool = False) -> StudentAssignmentView:
    """One card as a section reads it: its update status and whether the card says its
    updates can't be read."""
    return StudentAssignmentView(
        assignment_id=name,
        course="Geometry",
        title=name,
        due_date=date(2026, 8, 21),
        submission_status="not_started",
        deadline_confidence=SourceConfidence.UNVERIFIED,
        source_channels=[],
        disagreement=[],
        update_status=status,
        updates_unavailable=unavailable,
    )


def test_a_card_that_says_its_updates_are_unavailable_is_never_counted_as_done() -> None:
    """A section goes by each card's own word that its updates can't be read: such a card
    is counted among the unavailable and never as Done, even while it carries a Done
    status, and a section holding one does not say each assignment has a Done update."""
    cards = [a_card("kept-status", "done", unavailable=True), a_card("done", "done")]
    section = week_section(cards, set(), set(), date(2026, 8, 19), rest=None)

    assert (section.assignments, section.updates_unavailable, section.marked_done) == (2, 1, 1)
    assert not section.all_done
    readable = week_section(cards[1:], set(), set(), date(2026, 8, 19), rest=None)
    assert (readable.assignments, readable.updates_unavailable, readable.marked_done) == (1, 0, 1)
    assert readable.all_done


def test_a_card_that_says_its_updates_are_unavailable_is_never_shown_finished_or_held() -> None:
    """A card that says its updates can't be read is left out of the cards shown with the
    finished work whether it carries a Done status or none and whether the visit keeps it
    there or nowhere, and is not counted as a card kept in place: a section draws it in
    the open and, for a parent, in a deadline group. Readable cards keep their places: one
    changed from Done stays with the finished work, and one saved Done stays in the open."""
    cards = [
        a_card("kept-status", "done", unavailable=True),
        a_card("no-status", None, unavailable=True),
        a_card("changed", "not_yet"),
        a_card("done", "done"),
        a_card("saved", "done"),
    ]
    kept = (
        InPlace()
        .keeping("kept-status", True)
        .keeping("no-status", True)
        .keeping("changed", True)
        .keeping("saved", False)
    )

    assert shown_with_finished(cards, InPlace()) == {"done", "saved"}
    shown = shown_with_finished(cards, kept)
    assert shown == {"changed", "done"}
    assert [card.assignment_id for card in held_from_its_group(cards, shown)] == [
        "changed",
        "saved",
    ]
    section = week_section(cards, shown, set(), date(2026, 8, 19), rest="Later this week")
    in_the_open = ["kept-status", "no-status", "saved"]
    assert [card.assignment_id for card in section.active] == in_the_open
    assert [card.assignment_id for card in section.finished] == ["changed", "done"]
    (group,) = section.groups
    assert [card.assignment_id for card in group.cards] == in_the_open


def counts_as_written(page: str) -> tuple[str, str]:
    """The count lines of the current week's two sections, each as the page wrote it."""
    (week,) = COUNT_LINE.findall(section_of(page, "Due this week"))
    (later,) = COUNT_LINE.findall(section_of(page, "Assigned this week, due later"))
    return week, later


# where the unreadable record is: (the assignment, which of the two sections holds it, and
# that section's whole count line)
CONFINED: Final[dict[str, tuple[str, int, str]]] = {
    "the week's section": (
        WEEK_DONE,
        0,
        "9 assignments · Updates unavailable for 1 · 0 of the other 8 marked Done",
    ),
    "the later work": (
        WEEK_DUE_LATER_DONE,
        1,
        f"2 assignments · Updates unavailable for 1 · {THE_OTHER_IS_NOT}",
    ),
}


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("way", list(UNREADABLE_WAYS))
@pytest.mark.parametrize("confined", list(CONFINED))
def test_updates_unreadable_in_one_section_leave_the_other_sections_count_byte_for_byte(
    confined: str, way: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """An update record that can't be read changes the count line of its own section
    alone: the other section's line is written exactly as with every record readable.
    The changed line is written with a straight apostrophe, one space around each dot
    and no period at its end."""
    name, at, said = CONFINED[confined]
    column, value = UNREADABLE_WAYS[way]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        before = counts_as_written(main_of(page_of(client)))
        spoil(store_of(client), "student_reports", column, value, name)
        shown = counts_as_written(main_of(page_of(client)))

    assert (words(before[0]), words(before[1])) == (WEEK_AS_IT_IS, LATER_AS_IT_IS)
    assert shown[1 - at] == before[1 - at]
    assert words(shown[at]) == said
    assert shown[at] == said.replace("·", "&middot;")


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("unread", ["a hand-in record", "a parent's check"])
def test_a_hand_in_record_or_a_parents_check_that_cannot_be_read_leaves_both_counts_as_written(
    unread: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A hand-in record or a parent's check that can't be read is said on its card and
    changes neither section's count line, which count her updates alone."""
    whose = WEEK_DUE_BEFORE_TODAY
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store = store_of(client)
        if unread == "a parent's check":
            reported(store, "done", whose)
            basis = status_of(store, whose).check_basis
            assert basis is not None
            store.mark_checked(
                whose,
                basis,
                None,
                expected_check=None,
                basis_now=lambda: status_of(store, whose).check_basis,
                now=NOW,
                today=PLAN_DATE,
            )
        before = counts_as_written(main_of(page_of(client)))
        if unread == "a parent's check":
            spoil(store, "family_checks", "operation", "erased", whose)
        else:
            spoil(store, "hand_in_events", "state", "none-of-the-four", WEEK_DUE_TODAY)
        page = main_of(page_of(client))

    if unread == "a parent's check":
        assert "A parent's check on this assignment can't be read right now." in words(page)
        assert words(before[0]) == "9 assignments · 2 marked Done"
    else:
        assert "The hand-in record cannot be read right now." in words(page)
        assert words(before[0]) == WEEK_AS_IT_IS
    assert words(before[1]) == LATER_AS_IT_IS
    assert counts_as_written(page) == before


# while a card is held: (the card she marks Done, its section, its fold's name, the other
# section, the other fold's name with its count)
HELD: Final[dict[str, tuple[str, str, str, str, str]]] = {
    "due this week": (
        WEEK_PLAIN,
        "Due this week",
        "Finished, due this week",
        "Assigned this week, due later",
        "Finished, due later (1)",
    ),
    "due later": (
        WEEK_DUE_LATER,
        "Assigned this week, due later",
        "Finished, due later",
        "Due this week",
        "Finished, due this week (1)",
    ),
}


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("held", list(HELD))
def test_a_finished_group_whose_section_holds_a_card_in_place_names_recent_updates_and_no_number(
    held: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """While a card she just marked Done stays where it was in its section, that section's
    group of finished work reads its name, then "and recent updates", with no number. The
    other section's group keeps its name and its count."""
    name, heading, fold, other_heading, other_fold = HELD[held]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        answer = after(client, save(client, week_card(client, name), "done", "", name))

    assert answer.status_code == 200, answer.text[:300]
    page = main_of(answer.text)
    section = section_of(page, heading)
    assert name in CARD_ID.findall(unfinished_of(section))
    ((_, summary, _),) = finished_of(section)
    assert summary.startswith(f"{fold}, and recent updates {FOLD_STATE}"), summary
    assert re.search(r"\(\d+\)", summary) is None, summary
    ((_, other, _),) = finished_of(section_of(page, other_heading))
    assert other.startswith(f"{other_fold} {FOLD_STATE}"), other


# ------------------------------------------- a held card whose updates can't be read

STAYS_HERE: Final = re.compile(r'<p class="note stays-here">(.*?)</p>', re.S)
UPDATE_STAYS: Final = "Your update is saved. This stays here so you don't lose your place."
RECENT_UPDATES: Final = ", and recent updates"

# the finished card a visit holds in its section's fold: (the card, its section)
HELD_FINISHED: Final[dict[str, tuple[str, str]]] = {
    "held due this week": (WEEK_DONE, "Due this week"),
    "held due later": (WEEK_DUE_LATER_DONE, "Assigned this week, due later"),
}
# the card saved Done after it: (the card, its section)
SAVED_NEXT: Final[dict[str, tuple[str, str]]] = {
    "then a save due this week": (WEEK_PLAIN, "Due this week"),
    "then a save due later": (WEEK_DUE_LATER, "Assigned this week, due later"),
}


def pressed(client: TestClient, page: str, name: str, status: str) -> Answer:
    """Her update saved from a card as this page offers it, so the save carries what the
    page keeps in place: the card's own form when it shows one, and otherwise Change first,
    then the form Change opens."""
    report = f"/student/actions/assignments/{name}/report"
    card = card_for(page, name)
    if f'action="{report}"' not in card:
        change = client.get(
            HER_PAGE,
            params=form_fields(card, f"{HER_PAGE}#update-choice-{name}"),
            headers=PAGE_HEADERS,
        )
        card = card_for(after(client, change).text, name)
    return save(client, card, status, assignment_id=name)


def folds_around(page: str, name: str) -> int:
    """How many folds a card sits inside, counted from the fold tags opened and closed on
    the page before the card starts."""
    found = re.search(rf'<\w+\b[^>]*\sid="{re.escape(assignment_anchor(name))}"', page)
    assert found is not None, name
    before = page[: found.start()]
    return len(re.findall(r"<details\b", before)) - before.count("</details>")


def drawn_in_the_open(page: str, name: str, heading: str, whose: str) -> str:
    """A card whose updates can't be read, drawn as a fresh visit draws it: once on the
    page, in the open part of its own section and in no fold at all, saying in the
    reader's words that its updates can't be read with every fold closed. Its section's
    count line counts it among the unavailable. Hands back the section."""
    assert CARD_ID.findall(page).count(name) == 1
    section = section_of(page, heading)
    assert name in CARD_ID.findall(unfinished_of(section))
    assert all(name not in cards for _, _, cards in finished_of(section))
    assert folds_around(page, name) == 0
    assert f"{whose} {CANT_BE_READ}" in status_said(card_of(section, name))
    unread, done = cards_read(section)
    assert name in unread
    count = count_or_none(page, heading)
    assert count == line_for(len(CARD_ID.findall(section)), len(unread), len(done))
    assert "Updates unavailable" in count
    return section


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("way", list(UNREADABLE_WAYS))
@pytest.mark.parametrize("second", list(SAVED_NEXT))
@pytest.mark.parametrize("held", list(HELD_FINISHED))
def test_a_held_card_whose_updates_become_unreadable_is_in_the_open_after_the_next_save(
    held: str, second: str, way: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """She changes a finished card to Not yet, so the visit holds it in its fold, and its
    update record then can't be read. A save on another card, in the same section or the
    other one, succeeds and lands on that card's own result, which can take the focus. The
    page that answers draws the unreadable card once, in the open part of its section and
    in no fold, with its warning; the count line says its updates are unavailable; a fold
    of finished work gives the number of cards inside it unless its section holds the card
    just saved; and the line above the homework speaks of the saved card alone."""
    first, heading = HELD_FINISHED[held]
    other, other_heading = SAVED_NEXT[second]
    column, value = UNREADABLE_WAYS[way]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        landed = after(client, pressed(client, page_of(client), first, "not_yet"))
        assert first in [
            name
            for _, _, cards in finished_of(section_of(main_of(landed.text), heading))
            for name in cards
        ]
        spoil(store_of(client), "student_reports", column, value, first)
        answer = pressed(client, landed.text, other, "done")
        assert answer.status_code == 303, answer.text[:300]
        location = answer.headers["location"]
        shown = client.get(location, headers=PAGE_HEADERS)

    assert shown.status_code == 200, shown.text[:300]
    page = main_of(shown.text)
    drawn_in_the_open(page, first, heading, "Your")

    for name in (heading, other_heading):
        for opened, summary, cards in finished_of(section_of(page, name)):
            assert not opened
            assert cards
            number = NUMBER_SHOWN.search(summary)
            if name == other_heading:
                assert RECENT_UPDATES in summary
                assert number is None, summary
            else:
                assert number is not None, summary
                assert int(number.group(1)) == len(cards)

    target = lands_on(shown.text, location)
    saved = card_of(page, other)
    assert f'id="update-result-{other}"' in target, target
    assert "tabindex=" in target
    assert target in saved
    assert "Your update is saved." in words(element_from(saved, saved.index(target)))
    assert "Your update: Done" in status_said(saved)
    assert other in CARD_ID.findall(unfinished_of(section_of(page, other_heading)))
    assert folds_around(page, other) == 0
    (line,) = STAYS_HERE.findall(page)
    assert words(line).startswith(UPDATE_STAYS), words(line)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("way", list(UNREADABLE_WAYS))
@pytest.mark.parametrize("held", list(HELD_FINISHED))
def test_an_address_that_holds_a_card_whose_updates_cannot_be_read_draws_it_in_the_open(
    held: str, way: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """An address that keeps a card with the finished work, opened by any reader while the
    card's updates can't be read, draws the card once, in the open part of its section,
    with its warning. A parent finds it under one deadline group whose number counts it.
    With no other card held, no line says a card stays where it was."""
    first, heading = HELD_FINISHED[held]
    column, value = UNREADABLE_WAYS[way]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        spoil(store_of(client), "student_reports", column, value, first)
        kept = InPlace().keeping(first, True)
        moved = client.get(HER_PAGE, params={"in_place": kept.said()}, headers=PAGE_HEADERS)
        shown = after(client, moved)

    assert shown.status_code == 200, shown.text[:300]
    page = main_of(shown.text)
    whose = "Her" if reads_as_parent(reader) else "Your"
    section = drawn_in_the_open(page, first, heading, whose)
    for _, summary, cards in finished_of(section):
        number = NUMBER_SHOWN.search(summary)
        assert number is not None, summary
        assert int(number.group(1)) == len(cards)
    if reads_as_parent(reader):
        under = [(group, cards) for group, cards in groups_of(section) if first in cards]
        ((group, cards),) = under
        assert group.startswith(GROUP_NAMES), group
        number = NUMBER_SHOWN.search(group)
        assert number is not None, group
        assert int(number.group(1)) == len(cards)
    assert STAYS_HERE.findall(page) == []
    assert "This stays here" not in words(page)


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("second", list(SAVED_NEXT))
@pytest.mark.parametrize("held", list(HELD_FINISHED))
def test_a_readable_card_changed_from_done_stays_in_its_fold_through_the_next_save(
    held: str, second: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A finished card she changes to Not yet, with its updates readable, stays in its
    section's fold of finished work through a save on another card, in the same section or
    the other one: once on the page, inside that fold, which names recent updates and
    gives no number, while the line above the homework says her update is saved."""
    first, heading = HELD_FINISHED[held]
    other, other_heading = SAVED_NEXT[second]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        landed = after(client, pressed(client, page_of(client), first, "not_yet"))
        shown = after(client, pressed(client, landed.text, other, "done"))

    assert shown.status_code == 200, shown.text[:300]
    page = main_of(shown.text)
    assert CARD_ID.findall(page).count(first) == 1
    section = section_of(page, heading)
    assert first not in CARD_ID.findall(unfinished_of(section))
    ((_, summary, cards),) = finished_of(section)
    assert first in cards
    assert RECENT_UPDATES in summary
    assert NUMBER_SHOWN.search(summary) is None, summary
    assert folds_around(page, first) == 1
    assert "Your update: Not yet" in status_said(card_of(section, first))
    assert other in CARD_ID.findall(unfinished_of(section_of(page, other_heading)))
    (line,) = STAYS_HERE.findall(page)
    assert words(line).startswith(UPDATE_STAYS), words(line)


# ------------------------------------------------------------------ a parent's deadline groups

GROUP_NAMES: Final = (
    "Due before today",
    "Due today and tomorrow",
    "Date to check",
    "Later this week",
    "Later that week",
    "Due after this week",
    "Due after that week",
)

# the week shown: (the household, its address, each section's groups in order)
Grouped = list[tuple[str, list[str]]]
GROUPS: Final[dict[str, tuple[Callable[[TestClient], None], dict[str, str], Grouped, Grouped]]] = {
    "this week": (
        ordinary_week,
        {},
        [
            ("Due before today (1)", [WEEK_DUE_BEFORE_TODAY]),
            ("Due today and tomorrow (2)", [WEEK_DUE_TODAY, WEEK_DUE_TOMORROW]),
            (
                "Date to check (3)",
                [WEEK_DATE_IN_DOUBT, WEEK_PARENT_SAYS_ANOTHER_DATE, WEEK_NO_DATE],
            ),
            ("Later this week (2)", [WEEK_PLAIN, WEEK_TURNED_IN_NO_UPDATE]),
        ],
        [("Due after this week (1)", [WEEK_DUE_LATER])],
    ),
    "a past week": (
        other_weeks,
        {"week": PAST_WEEK},
        [("Due before today (1)", [PAST_WEEK_DUE])],
        [
            ("Due before today (1)", [PAST_WEEK_LATER_OLD]),
            ("Due after that week (1)", [PAST_WEEK_LATER]),
        ],
    ),
    "a future week": (
        other_weeks,
        {"week": LATER_WEEK},
        [("Later that week (1)", [FUTURE_WEEK_DUE])],
        [("Due after that week (1)", [FUTURE_WEEK_LATER])],
    ),
    "a Sunday, this week": (
        a_sunday,
        {},
        [],
        [("Due today and tomorrow (1)", [SUNDAY_CASE_MONDAY_SET])],
    ),
    "a Sunday, next week": (
        a_sunday,
        {"week": LATER_WEEK},
        [("Due today and tomorrow (1)", [SUNDAY_CASE_MONDAY_SET])],
        [],
    ),
}


@pytest.mark.parametrize("shown", list(GROUPS))
def test_a_parent_reads_each_sections_cards_grouped_by_deadline(
    shown: str, tmp_path: pathlib.Path
) -> None:
    """A parent reads the unfinished cards of each section under headings of the third
    level, each with its count, in this order and only when it has cards: due before
    today, due today and tomorrow, date to check, and the rest. The days are the
    household's own whichever week is shown. Each card is under exactly one heading, a
    card with a date missing or in doubt under Date to check alone, and finished cards
    are only in their section's fold."""
    make, params, first, second = GROUPS[shown]
    with reading("a parent", tmp_path) as client:
        make(client)
        page = main_of(page_of(client, **params))

    this = "this" if not params else "that"
    for heading, expected in (
        (f"Due {this} week", first),
        (f"Assigned {this} week, due later", second),
    ):
        if not expected and f">{heading}<" not in page:
            continue
        section = section_of(page, heading)
        assert groups_of(section) == [("", []), *expected]
        grouped = [name for _, cards in groups_of(section) for name in cards]
        folded = [name for _, _, cards in finished_of(section) for name in cards]
        assert len(set(grouped + folded)) == len(grouped + folded)


SEE_HOMEWORK: Final = re.compile(r'<a class="to-help" href="#([^"]*)">See homework</a>')
DOUBTED_YESTERDAY: Final = "see-homework-glossary"
"""A card recorded for yesterday whose sources give different dates."""
SETTLED_TODAY: Final = "see-homework-fraction-quiz"
"""A card due today that no source disputes."""


@pytest.mark.parametrize("reader", READERS)
def test_see_homework_goes_to_the_first_card_the_reader_is_shown(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """See homework goes to the title of the first card still to do as the page shows them
    to this reader. Her page lists the week by date, so the card recorded for yesterday,
    whose date is in doubt, is first and the link goes to it. A parent's page shows the
    card due today first, under Due today and tomorrow, with the doubted card under Date
    to check after it, and the link goes to the card due today."""
    with reading(reader, tmp_path) as client:
        empty_week(client)
        store_of(client).put_on_record(
            [
                week_homework(DOUBTED_YESTERDAY, "Glossary", "Science", date(2026, 8, 18)),
                week_homework(SETTLED_TODAY, "Fraction quiz", "Math", date(2026, 8, 19)),
            ],
            {
                DOUBTED_YESTERDAY: [
                    record(SourceChannel.LMS, "2026-08-18"),
                    record(SourceChannel.EMAIL, "2026-08-21"),
                ]
            },
        )
        page = main_of(page_of(client))

    section = section_of(page, "Due this week")
    shown = CARD_ID.findall(unfinished_of(section))
    if reads_as_parent(reader):
        assert groups_of(section) == [
            ("", []),
            ("Due today and tomorrow (1)", [SETTLED_TODAY]),
            ("Date to check (1)", [DOUBTED_YESTERDAY]),
        ]
    else:
        assert shown == [DOUBTED_YESTERDAY, SETTLED_TODAY]
    targets = SEE_HOMEWORK.findall(page)
    assert targets
    assert set(targets) == {title_anchor(shown[0])}


def test_a_card_under_date_to_check_carries_no_today_or_tomorrow(tmp_path: pathlib.Path) -> None:
    """A date in doubt is never called Today or Tomorrow, even when a source names
    tomorrow."""
    with reading("a parent", tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client))

    for name in (WEEK_DATE_IN_DOUBT, WEEK_PARENT_SAYS_ANOTHER_DATE, WEEK_NO_DATE):
        assert 'class="due-near"' not in card_of(page, name)
    assert page.count('class="due-near"') == 2


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("week", ["ordinary", "crowded"])
def test_her_own_page_keeps_one_list_per_section_with_no_deadline_groups(
    week: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """Her page, and the page with the sign-in off, put no deadline heading over the
    cards."""
    with reading(reader, tmp_path) as client:
        MADE_UP_WEEKS[week](client)
        page = main_of(page_of(client))

    headings = [words(found) for found in re.findall(r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>", page, re.S)]
    assert [said for said in headings if said.startswith(GROUP_NAMES)] == []


@pytest.mark.parametrize("reader", READERS)
def test_the_link_to_earlier_homework_stays_near_the_top(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """While earlier homework is listed, the counted link to it comes before the week's
    homework for every reader."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client))

    link = '<p class="support-links"><a href="#earlier-work">Earlier homework to check (1)</a></p>'
    assert link in page
    assert page.index(link) < page.index(HEADING)


# ------------------------------------------------------------------ headings and ids


@pytest.mark.parametrize("reader", READERS)
def test_titles_and_the_groups_inside_update_take_their_levels_from_the_reader(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A card's title is a heading of the third level on her page and of the fourth for
    a parent, under whose deadline groups it sits. It keeps its id and takes the focus
    when a link lands on it. Inside Update, her work and Turning it in are one level under
    the title and every other heading is deeper."""
    level = 4 if reads_as_parent(reader) else 3
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client))

    for item in ORDINARY_WEEK_ASSIGNMENTS:
        card = card_of(page, item.assignment_id)
        title = re.search(rf'<h(\d)\b[^>]*\sid="{title_anchor(item.assignment_id)}"[^>]*>', card)
        assert title is not None, item.title
        assert int(title.group(1)) == level, item.title
        assert 'tabindex="-1"' in title.group(0)
        assert words(element_from(card, title.start())) == item.title
        inside = re.findall(r"<h(\d)\b[^>]*>(.*?)</h\d>", update_fold(card, reader), re.S)
        named = {words(said): int(depth) for depth, said in inside}
        assert named["Her work" if reads_as_parent(reader) else "Your work"] == level + 1
        assert named["Turning it in"] == level + 1
        assert all(int(depth) > level for depth, _ in inside)


@pytest.mark.parametrize("reader", READERS)
def test_a_card_shown_apart_has_its_title_one_level_under_the_panels_heading_and_update_open(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A card of another week that a link shows is drawn apart, under Outside the week
    shown. Its title is a heading of the third level for every reader, one level under
    the panel's own heading, and its Update fold is open."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client, week=LATER_WEEK, show=WEEK_PLAIN))

    panel = element_from(page, page.index('<section class="panel apart">'))
    assert "<h2>Outside the week shown</h2>" in panel
    card = card_of(panel, WEEK_PLAIN)
    title = re.search(rf'<h(\d)\b[^>]*\sid="{title_anchor(WEEK_PLAIN)}"[^>]*>', card)
    assert title is not None
    assert int(title.group(1)) == 3
    assert words(element_from(card, title.start())) == WEEK_ASSIGNMENTS_BY_ID[WEEK_PLAIN].title
    assert is_open(update_fold(card, reader))


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("week", list(MADE_UP_WEEKS))
def test_every_id_on_the_page_is_unique_and_cards_keep_their_ids(
    week: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """No two elements of a page share an id, and each assignment's card and title carry
    the ids links to them name."""
    with reading(reader, tmp_path) as client:
        MADE_UP_WEEKS[week](client)
        page = page_of(client)

    ids = re.findall(r'\sid="([^"]*)"', page)
    assert sorted({name for name in ids if ids.count(name) > 1}) == []
    if week != "empty":
        for item in ORDINARY_WEEK_ASSIGNMENTS:
            assert ids.count(assignment_anchor(item.assignment_id)) == 1
            assert ids.count(title_anchor(item.assignment_id)) == 1
