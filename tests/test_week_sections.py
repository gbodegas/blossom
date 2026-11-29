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
from datetime import date
from typing import Final

import pytest
from fastapi.testclient import TestClient

from blossom.reconciliation import SourceChannel
from blossom.routes.navigation import assignment_anchor, details_href, title_anchor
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
    LATER_WEEK,
    MADE_UP_WEEKS,
    NOTHING_TO_PLAN,
    ORDINARY_WEEK_ASSIGNMENTS,
    PAST_WEEK,
    PAST_WEEK_DONE,
    PAST_WEEK_DUE,
    PAST_WEEK_LATER,
    PAST_WEEK_LATER_DONE,
    PAST_WEEK_LATER_OLD,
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
    a_sunday,
    after,
    all_finished_week,
    card_of,
    element_from,
    empty_week,
    evidence_on_details,
    finished_of,
    is_open,
    main_of,
    ordinary_week,
    other_weeks,
    page_of,
    reading,
    reads_as_parent,
    record,
    save,
    section_of,
    store_of,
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
