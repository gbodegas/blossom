# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Her week and a parent's reading of it show each assignment as a compact card.

A card keeps the class, the title, the due line or what is in doubt about the date, what
the school reports, her update and what she said about turning it in where they are read
at a glance, with Update, Details and Read instructions beside them. The claims each
source made, the school's instructions and the notes are not on the card. Work with no
update is never called Not started, and a card she reported turned in with no update
stays out of finished work.

The made-up ordinary week of one student on a pinned day. Elements are cut from the
pages' own HTML by matching their tags, and words are read as the page says them. No
model is asked.
"""

import pathlib
import re
from collections.abc import Callable
from typing import Final

import pytest
from markupsafe import escape

from blossom.routes.navigation import details_href, title_anchor
from tests.support import (
    CARD_ID,
    FIXTURE_WEEK,
    HELP,
    MADE_UP_WEEKS,
    NOW,
    PLAN_DATE,
    READERS,
    WEEK_ASSIGNMENTS_BY_ID,
    WEEK_DATE_IN_DOUBT,
    WEEK_DATE_IN_DOUBT_CLAIMS,
    WEEK_DONE,
    WEEK_DUE_BEFORE_TODAY,
    WEEK_DUE_LATER,
    WEEK_DUE_LATER_DONE,
    WEEK_DUE_TODAY,
    WEEK_DUE_TOMORROW,
    WEEK_INSTRUCTION,
    WEEK_NEXT_STEP,
    WEEK_NO_DATE,
    WEEK_PARENT_NOTE,
    WEEK_PARENT_SAYS_ANOTHER_DATE,
    WEEK_PLAIN,
    WEEK_TURNED_IN_NO_UPDATE,
    card_of,
    element_from,
    finished_of,
    main_of,
    ordinary_week,
    page_of,
    reading,
    reads_as_parent,
    reported,
    section_of,
    sources_behind,
    spoil,
    status_of,
    store_of,
    top_folds,
    unfinished_of,
    update_fold,
    words,
)

# ------------------------------------------------------------------ the reader's words


def no_update(reader: str) -> str:
    return "No student update yet." if reads_as_parent(reader) else "No update yet."


def update_said(reader: str, status: str) -> str:
    return f"{'Student update' if reads_as_parent(reader) else 'Your update'}: {status}"


def who(reader: str) -> str:
    return "She" if reads_as_parent(reader) else "You"


NOT_RECORDED: Final = "Hand-in status not recorded."
HAND_IN_UNREADABLE: Final = "The hand-in record cannot be read right now."
CHECK_UNREADABLE: Final = "A parent's check on this assignment can't be read right now."
REPORTED_TODAY: Final = "Reported August 19"


def updates_unreadable(reader: str) -> str:
    whose = "Her" if reads_as_parent(reader) else "Your"
    return f"{whose} updates on this assignment can't be read right now."


# ------------------------------------------------------------------ reading a card


def without_folds(html: str) -> str:
    """A piece of a page with every fold taken out: what is read with every fold closed."""
    for fold in top_folds(html):
        html = html.replace(fold, "", 1)
    return html


def at_a_glance(card: str, reader: str) -> str:
    """What a card shows with its Update fold and every other fold closed."""
    update_fold(card, reader)
    return without_folds(card)


def in_order(text: str, *pieces: str) -> None:
    """Each piece is in the text, each after the one before it."""
    at = 0
    for piece in pieces:
        found = text.find(piece, at)
        assert found >= 0, (piece, text)
        at = found + len(piece)


# ------------------------------------------------------------------ the compact card

# kind: (the assignment, the due line's first words, her update's status, what the card
# says about turning it in at a glance or None when that sentence stays in the fold)
KINDS: Final[dict[str, tuple[str, str, str | None, Callable[[str], str] | None]]] = {
    "no update and nothing recorded": (WEEK_PLAIN, "Due Friday, August 21", None, None),
    "no update, reported missing": (
        WEEK_DUE_BEFORE_TODAY,
        "Due Tuesday, August 18",
        None,
        lambda reader: NOT_RECORDED,
    ),
    "no update, not sure": (
        WEEK_DUE_TODAY,
        "Due Wednesday, August 19 Today",
        None,
        lambda reader: f"Hand-in status: Not sure. {who(reader)} reported this on August 19.",
    ),
    "Not yet, still to turn in": (
        WEEK_DUE_TOMORROW,
        "Due Thursday, August 20 Tomorrow",
        "Not yet",
        lambda reader: (
            f"{who(reader)} reported Still to turn in on August 19. Next: {WEEK_NEXT_STEP}"
        ),
    ),
    "no update, turned in": (
        WEEK_TURNED_IN_NO_UPDATE,
        "Due Friday, August 21",
        None,
        lambda reader: f"{who(reader)} reported it turned in on August 19.",
    ),
    "Done and nothing recorded": (
        WEEK_DONE,
        "Due Friday, August 21",
        "Done",
        lambda reader: NOT_RECORDED,
    ),
    "sources disagree": (WEEK_DATE_IN_DOUBT, "Recorded date Friday, August 21", None, None),
    "a family entry differs": (
        WEEK_PARENT_SAYS_ANOTHER_DATE,
        "Recorded date Saturday, August 22",
        None,
        None,
    ),
    "no date, nothing to turn in": (
        WEEK_NO_DATE,
        "Due date not recorded",
        None,
        lambda reader: f"{who(reader)} reported nothing to turn in on August 19.",
    ),
    "given out for later": (WEEK_DUE_LATER, "Due Thursday, August 27", None, None),
    "given out for later, Done": (
        WEEK_DUE_LATER_DONE,
        "Due Tuesday, August 25",
        "Done",
        lambda reader: NOT_RECORDED,
    ),
}


def details_link(assignment_id: str, name: str, fragment: str = "") -> str:
    """A link from a card on the pinned week to the assignment's details, as the card
    writes it."""
    item = WEEK_ASSIGNMENTS_BY_ID[assignment_id]
    href = details_href(assignment_id, fragment=fragment, return_to="week", week=FIXTURE_WEEK)
    return f'href="{escape(href)}" aria-label="{escape(name)}: {escape(item.title)}, {item.course}"'


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("kind", list(KINDS))
def test_a_card_says_its_class_title_date_update_and_hand_in_at_a_glance(
    kind: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """With every fold closed a card reads, in order: its class, its title, its due line,
    her update or that there is none yet, and what she reported about turning it in.
    Details is beside them, and Update is a fold of the card's own, inside no other. With
    no hand-in report, the sentence that says so is at a glance only on a Done card or one
    the school reports missing, and in the fold otherwise."""
    name, due_line, status, hand_in = KINDS[kind]
    item = WEEK_ASSIGNMENTS_BY_ID[name]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        card = card_of(main_of(page_of(client)), name)

    shown = at_a_glance(card, reader)
    assert f'<p class="course">{item.course}</p>' in shown
    assert f'id="{title_anchor(name)}"' in shown
    line = re.search(r'<p class="due">.*?</p>', shown, re.S)
    assert line is not None
    assert words(line.group(0)).startswith(due_line), words(line.group(0))
    update = (
        (no_update(reader),) if status is None else (update_said(reader, status), REPORTED_TODAY)
    )
    turning_in = () if hand_in is None else (hand_in(reader),)
    in_order(words(shown), item.course, item.title, due_line, *update, *turning_in)
    assert details_link(name, "Details") in shown
    assert 'aria-label="Turning it in: ' not in shown
    if hand_in is None:
        assert NOT_RECORDED not in words(shown)
        assert NOT_RECORDED in words(update_fold(card, reader))


@pytest.mark.parametrize("reader", READERS)
def test_a_date_in_doubt_and_a_school_report_stay_at_a_glance(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """Check this date, with its link to what the sources say on the details, the school's
    report that work is missing, and Read instructions are read with every fold closed."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client))

    doubted = at_a_glance(card_of(page, WEEK_DATE_IN_DOUBT), reader)
    assert "Check this date. Sources disagree about it" in words(doubted)
    assert details_link(WEEK_DATE_IN_DOUBT, "See what the sources say", "evidence") in doubted
    assert 'class="due-near"' not in doubted
    missing = at_a_glance(card_of(page, WEEK_DUE_BEFORE_TODAY), reader)
    assert "The school reports this missing" in words(missing)
    read = at_a_glance(card_of(page, WEEK_DUE_TOMORROW), reader)
    assert 'aria-label="Read instructions: Lab notes, Science"' in read


@pytest.mark.parametrize("reader", READERS)
def test_records_that_cannot_be_read_are_said_at_a_glance(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """Updates that can't be read and a hand-in record that can't be read are each said
    with every fold closed, the updates first."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store = store_of(client)
        reported(store, "not_yet", WEEK_PLAIN)
        spoil(store, "student_reports", "status", "finished", WEEK_PLAIN)
        store._connection.execute(
            "UPDATE hand_in_events SET previous_event_id = 'no-such-event' WHERE assignment_id = ?",
            (WEEK_DUE_TODAY,),
        )
        store._connection.commit()
        page = main_of(page_of(client))

    unread = words(at_a_glance(card_of(page, WEEK_PLAIN), reader))
    assert updates_unreadable(reader) in unread
    assert no_update(reader) not in unread
    record_unread = words(at_a_glance(card_of(page, WEEK_DUE_TODAY), reader))
    in_order(record_unread, no_update(reader), HAND_IN_UNREADABLE)
    assert NOT_RECORDED not in record_unread


@pytest.mark.parametrize("reader", READERS)
def test_a_parents_check_that_cannot_be_read_is_said_at_a_glance(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A parent's check on an assignment that can't be read is said with every fold closed,
    after her update, and once more beside her work inside Update."""
    whose = WEEK_DUE_BEFORE_TODAY
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store = store_of(client)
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
        reported(store, "not_yet", whose)
        spoil(store, "family_checks", "operation", "erased", whose)
        page = main_of(page_of(client))

    card = card_of(page, whose)
    in_order(words(at_a_glance(card, reader)), update_said(reader, "Not yet"), CHECK_UNREADABLE)
    assert words(update_fold(card, reader)).count(CHECK_UNREADABLE) == 1


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("week", list(MADE_UP_WEEKS))
def test_no_page_calls_work_not_started_or_to_do(
    week: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """Work with no update is never labeled Not started, and no card, count or line calls
    an assignment to do. Help, which asks her what to do next, is read apart."""
    with reading(reader, tmp_path) as client:
        MADE_UP_WEEKS[week](client)
        page = main_of(page_of(client))

    assert "Not started" not in words(page)
    help_at = page.find(HELP)
    if help_at >= 0:
        page = page.replace(element_from(page, help_at), "", 1)
    assert "to do" not in words(page)


@pytest.mark.parametrize("reader", READERS)
def test_a_turned_in_report_with_no_update_stays_out_of_finished_work(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A card she reported turned in, with no update of hers, is outside its section's
    finished work and says there is no update yet and what she reported."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client))

    section = section_of(page, "Due this week")
    assert [cards for _, _, cards in finished_of(section)] == [[WEEK_DONE]]
    assert WEEK_TURNED_IN_NO_UPDATE in CARD_ID.findall(unfinished_of(section))
    in_order(
        words(at_a_glance(card_of(page, WEEK_TURNED_IN_NO_UPDATE), reader)),
        no_update(reader),
        f"{who(reader)} reported it turned in on August 19.",
    )


@pytest.mark.parametrize("reader", READERS)
def test_a_card_leaves_the_claims_the_instructions_and_the_notes_to_the_details(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A card on the week lists no source's claim, quotes no instruction or note, and
    does not say who entered it, inside its fold or outside it. The card whose sources
    disagree keeps its recorded date and Check this date at a glance, and every claim a
    source made is read where the card's own link leads, on the details."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        page = main_of(page_of(client))
        doubted = card_of(page, WEEK_DATE_IN_DOUBT)
        evidence = words(sources_behind(client, doubted))

    assert "What the sources say" not in doubted
    assert "Not read as a date" not in doubted
    on_the_card = words(doubted)
    for _channel, claim in WEEK_DATE_IN_DOUBT_CLAIMS:
        assert claim not in on_the_card, claim
        assert claim in evidence, claim
    in_order(
        words(at_a_glance(doubted, reader)), "Recorded date Friday, August 21", "Check this date."
    )
    assert "What they gave" not in card_of(page, WEEK_PARENT_SAYS_ANOTHER_DATE)
    assert WEEK_INSTRUCTION not in card_of(page, WEEK_DUE_TOMORROW)
    entered = card_of(page, WEEK_DUE_LATER)
    assert WEEK_PARENT_NOTE not in entered
    assert "Entered by a parent" not in entered
