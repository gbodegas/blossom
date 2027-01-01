# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Her week and a parent's reading of it show each assignment as a compact card.

A card keeps the class, the title, the due line or what is in doubt about the date, what
the school reports, her update and what she said about turning it in where they are read
at a glance, with Update, Details and Read instructions beside them. A note the family
typed with the assignment is on the card in the family's words, said to whoever reads.
The claims each source made and the school's instructions are not on the card. Work with
no update is never called Not started, and a card she reported turned in with no update
stays out of finished work.

The made-up ordinary week of one student on a pinned day. Elements are cut from the
pages' own HTML by matching their tags, and words are read as the page says them. No
model is asked.
"""

import pathlib
import re
from collections.abc import Callable
from datetime import date
from typing import Final, NamedTuple

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.routes.navigation import details_href, title_anchor
from blossom.stores.project_state import Assignment, ProjectStateStore
from tests.support import (
    CARD_ID,
    FINISHED_FOLD,
    FIXTURE_WEEK,
    HELP,
    LATER_WEEK,
    MADE_UP_WEEKS,
    NOW,
    PAGE_HEADERS,
    PLAN_DATE,
    READERS,
    SOURCES_LINK,
    WEEK_ASSIGNMENTS_BY_ID,
    WEEK_DATE_IN_DOUBT,
    WEEK_DATE_IN_DOUBT_CLAIMS,
    WEEK_DONE,
    WEEK_DUE_BEFORE_TODAY,
    WEEK_DUE_LATER,
    WEEK_DUE_LATER_DONE,
    WEEK_DUE_TODAY,
    WEEK_DUE_TOMORROW,
    WEEK_HER_NOTE,
    WEEK_INSTRUCTION,
    WEEK_NEXT_STEP,
    WEEK_NO_DATE,
    WEEK_PARENT_NOTE,
    WEEK_PARENT_SAYS_ANOTHER_DATE,
    WEEK_PLAIN,
    WEEK_TURNED_IN_NO_UPDATE,
    WEEK_UNREAD_CLAIM,
    card_of,
    element_from,
    finished_of,
    main_of,
    ordinary_week,
    page_of,
    reading,
    reads_as_parent,
    record,
    reported,
    section_of,
    sources_address,
    sources_behind,
    spoil,
    status_of,
    store_of,
    top_folds,
    unfinished_of,
    unreadable_claim,
    update_fold,
    week_homework,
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
def test_a_card_leaves_the_claims_and_the_instructions_to_the_details(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A card on the week lists no source's claim, quotes no instruction of the school's,
    and does not say who entered it, inside its fold or outside it. The card whose sources
    disagree keeps its recorded date and Check this date at a glance, and every claim a
    source made is read where the card's own link leads, on the details. The note a
    parent typed with the assignment is on its card once, read with every fold closed."""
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
    assert entered.count(WEEK_PARENT_NOTE) == 1
    assert f"A parent wrote: {WEEK_PARENT_NOTE}" in words(at_a_glance(entered, reader))
    assert "Entered by a parent" not in entered


# ------------------------------------------------------------------ a note the family typed

HER_OWN_HOMEWORK: Final = "week-leaf-collection"
"""Science homework she added herself, with a note of her own."""
HER_ASSIGNMENT_NOTE: Final = 'Ask Ms. Ortiz & bring the "big" atlas <not the small one>'
"""Her note with that homework, with characters a page has to escape."""


def family_note(lead_in: str, note: str) -> str:
    """A note the family typed with an assignment, whole, as a card writes it."""
    return f'<p class="from-teacher">{lead_in}: <q>{escape(note)}</q></p>'


@pytest.mark.parametrize("reader", READERS)
def test_a_note_the_family_typed_is_on_the_card_in_its_own_words_for_the_reader(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A note typed with an assignment is on its card once, word for word, read with every
    fold closed, after the due line and before the line with her update. A parent's note
    is "A parent wrote" for every reader; her own is "You wrote" for her and with the
    sign-in off and "She wrote" for a parent. The school's instruction and the note of
    her update are not said at a glance."""
    hers = week_homework(
        HER_OWN_HOMEWORK, "Leaf collection", "Science", date(2026, 8, 21)
    ).model_copy(
        update={
            "note": HER_ASSIGNMENT_NOTE,
            "origins": {
                "record": SourceChannel.STUDENT_REPORT,
                "note": SourceChannel.STUDENT_REPORT,
            },
        }
    )
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store_of(client).put_on_record([hers], {})
        page = main_of(page_of(client))

    she_wrote = "She wrote" if reads_as_parent(reader) else "You wrote"
    notes = {
        WEEK_DUE_LATER: family_note("A parent wrote", WEEK_PARENT_NOTE),
        HER_OWN_HOMEWORK: family_note(she_wrote, HER_ASSIGNMENT_NOTE),
    }
    for name, said in notes.items():
        card = card_of(page, name)
        assert card.count(said) == 1, (name, words(card))
        assert at_a_glance(card, reader).count(said) == 1, name
        assert words(card).count(" wrote: ") == 1, name
        assert card.index('<p class="due">') < card.index(said), name
        assert card.index(said) < card.index('<p class="card-status">'), name
    assert without_folds(page).count('<p class="from-teacher">') == len(notes)
    with_instruction = at_a_glance(card_of(page, WEEK_DUE_TOMORROW), reader)
    assert WEEK_INSTRUCTION not in with_instruction
    assert WEEK_HER_NOTE not in with_instruction
    assert "wrote:" not in words(with_instruction)


# ------------------------------------------------------------------ the link to the sources

OTHER_DATE: Final = "2026-08-24"
"""The date a source gives where the record says Friday the 21st."""
FAMILY_DATE: Final = "week-map-sketch"
"""Recorded for Friday; one family source gives the other date."""
SCHOOL_DATE: Final = "week-river-model"
"""Recorded for Friday; the school portal gives the other date."""
SCHOOL_AND_FAMILY_DATE: Final = "week-climate-chart"
"""Recorded for Friday; the school portal and a parent's entry both give the other date."""
RECORDED_FRIDAY: Final = {
    FAMILY_DATE: "Map sketch",
    SCHOOL_DATE: "River model",
    SCHOOL_AND_FAMILY_DATE: "Climate chart",
}
"""The Geography homework recorded for Friday the 21st, by id, with its title."""
FAMILY_SOURCES: Final = {
    "a parent's entry": (SourceChannel.PARENT_ENTRY, "what a parent entered", "family entry"),
    "her own report": (SourceChannel.STUDENT_REPORT, "what you reported", "your report"),
}
"""Each family source of a date: its channel, its name in a line of the details and of a
card read by her or with the sign-in off, and its name in the evidence."""
UNREAD_SOURCES: Final = {
    "the school portal": (SourceChannel.LMS, "the school portal", "school portal"),
    "her own report": FAMILY_SOURCES["her own report"],
}
"""Sources that give a value which reads as no date, in the same three parts."""
BELOW: Final = "What the sources say is below."
"""The link a date warning on the details carries down the page."""
NO_DATE_ON_RECORD: Final = "week-field-notes"
"""With no date on record; a family source gives one."""
VALUE_NOT_A_DATE: Final = "week-rainfall-table"
"""Recorded for Friday or with no date; its one source gives words that read as no date."""
ANY_DATE_STATE: Final = "week-tide-table"
"""The assignment put on record in each state a date can be in."""
GEOGRAPHY: Final = {
    **RECORDED_FRIDAY,
    NO_DATE_ON_RECORD: "Field notes",
    VALUE_NOT_A_DATE: "Rainfall table",
    ANY_DATE_STATE: "Tide table",
}
"""Every Geography assignment these tests put on record, by id, with its title."""


def on_a_card(channel: SourceChannel, named: str, reader: str) -> str:
    """A source's name in a card's line as this reader has it: a parent reads her own
    report as what she reported, and every reader reads the other sources the same."""
    if channel is SourceChannel.STUDENT_REPORT and reads_as_parent(reader):
        return "what she reported"
    return named


def on_record(store: ProjectStateStore, name: str, on: date | None, *claims: SourceRecord) -> None:
    """Put one Geography assignment on record, due on ``on`` or with no date, with these
    claims about its date."""
    homework = week_homework(name, GEOGRAPHY[name], "Geography", on)
    store.put_on_record([homework], {name: list(claims)})


def recorded_for_friday(store: ProjectStateStore, name: str, *channels: SourceChannel) -> None:
    """Put one assignment on record for Friday, with the other date from each channel."""
    homework = week_homework(name, RECORDED_FRIDAY[name], "Geography", date(2026, 8, 21))
    store.put_on_record([homework], {name: [record(channel, OTHER_DATE) for channel in channels]})


def sources_link(name: str) -> str:
    """The link from a card on the pinned week to the evidence on the assignment's
    details, whole, as a date warning writes it."""
    href = details_href(name, fragment="evidence", return_to="week", week=FIXTURE_WEEK)
    return (
        f'<a href="{escape(href)}" aria-label="See what the sources say: '
        f'{GEOGRAPHY[name]}, Geography">See what the sources say</a>.'
    )


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("source", list(FAMILY_SOURCES))
def test_a_family_date_that_differs_is_a_quiet_line_with_one_link_to_the_sources(
    source: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A parent's entry or her own report that gives another date than the record's keeps
    the card's quiet line and carries, beside it, the link a date warning carries to the
    evidence on the details: one link, read with every fold closed, with no Check this
    date and nothing said for the school. The link leads the same reader to the evidence,
    which lists the other date, and the line on the details has no link. A parent's card
    names her report as what she reported; the details keep one wording for every reader."""
    channel, named, listed_as = FAMILY_SOURCES[source]
    to_reader = on_a_card(channel, named, reader)
    line = f"No source is recorded for this date; {to_reader} has a different one."
    on_the_details = f"No source is recorded for this date; {named} has a different one."
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        recorded_for_friday(store_of(client), FAMILY_DATE, channel)
        card = card_of(main_of(page_of(client)), FAMILY_DATE)
        assert len(SOURCES_LINK.findall(card)) == 1, words(card)
        evidence = words(sources_behind(client, card))
        details = main_of(client.get(sources_address(card), headers=PAGE_HEADERS).text)

    shown = at_a_glance(card, reader)
    in_order(words(shown), "Recorded date Friday, August 21", f"{line} See what the sources say.")
    assert sources_link(FAMILY_DATE) in shown
    assert words(card).count("See what the sources say") == 1
    assert 'class="confidence' not in card
    assert "Check this date" not in words(card)
    assert "The school says otherwise" not in words(card)
    assert f"{listed_as}: {OTHER_DATE}" in evidence
    assert on_the_details in words(details)
    assert "what she reported" not in words(details)
    assert ("what you reported" in words(card)) == (to_reader == "what you reported")
    assert not SOURCES_LINK.search(details)
    assert BELOW not in words(details)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("source", list(FAMILY_SOURCES))
def test_a_family_date_where_none_is_recorded_names_its_source_for_the_reader(
    source: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """With no date on record, a parent's entry or her own report that gives one is said in
    the card's quiet line with the one link to the evidence and no date warning. A
    parent's card names her report as what she reported; she and a household with the
    sign-in off read what you reported; the details keep one wording for every reader."""
    channel, named, listed_as = FAMILY_SOURCES[source]
    line = f"No date on the family's record; {on_a_card(channel, named, reader)} has one."
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        on_record(store_of(client), NO_DATE_ON_RECORD, None, record(channel, OTHER_DATE))
        card = card_of(main_of(page_of(client)), NO_DATE_ON_RECORD)
        assert len(SOURCES_LINK.findall(card)) == 1, words(card)
        evidence = words(sources_behind(client, card))
        details = main_of(client.get(sources_address(card), headers=PAGE_HEADERS).text)

    shown = at_a_glance(card, reader)
    in_order(words(shown), "Due date not recorded", f"{line} See what the sources say.")
    assert sources_link(NO_DATE_ON_RECORD) in shown
    assert words(card).count("See what the sources say") == 1
    assert 'class="confidence' not in card
    assert "Check this date" not in words(card)
    assert f"{listed_as}: {OTHER_DATE}" in evidence
    assert f"No date on the family's record; {named} has one." in words(details)
    assert "what she reported" not in words(details)
    assert not SOURCES_LINK.search(details)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("source", list(UNREAD_SOURCES))
@pytest.mark.parametrize("recorded", ["a recorded date", "no recorded date"])
def test_a_value_not_read_as_a_date_is_a_quiet_line_with_one_link_to_the_sources(
    recorded: str, source: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """When no source confirms the date and a source's value reads as no date, the card
    says so in its quiet line, with a recorded date and with none, and carries beside it
    the link a date warning carries to the evidence: one link, read with every fold
    closed, with no Check this date. A recorded date stays the due date. The link leads
    the same reader to the evidence, which lists the value as given and says it was not
    read as a date. A parent's card names her report as what she reported; the details
    keep one wording for every reader and carry no link to themselves."""
    channel, named, listed_as = UNREAD_SOURCES[source]
    dated = recorded == "a recorded date"
    opening = "No source is recorded for this date;" if dated else "No date on the family's record;"
    to_reader = on_a_card(channel, named, reader)
    line = f"{opening} a value from {to_reader} could not be read as a date."
    on_the_details = f"{opening} a value from {named} could not be read as a date."
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        on_record(
            store_of(client),
            VALUE_NOT_A_DATE,
            date(2026, 8, 21) if dated else None,
            record(channel, WEEK_UNREAD_CLAIM),
        )
        card = card_of(main_of(page_of(client)), VALUE_NOT_A_DATE)
        assert words(card).count(line) == 1, words(card)
        assert len(SOURCES_LINK.findall(card)) == 1, words(card)
        evidence = words(sources_behind(client, card))
        details = main_of(client.get(sources_address(card), headers=PAGE_HEADERS).text)

    shown = at_a_glance(card, reader)
    due_line = "Due Friday, August 21" if dated else "Due date not recorded"
    in_order(words(shown), due_line, f"{line} See what the sources say.")
    assert sources_link(VALUE_NOT_A_DATE) in shown
    assert words(card).count("See what the sources say") == 1
    assert 'class="confidence' not in card
    assert "Check this date" not in words(card)
    assert "Recorded date" not in words(card)
    assert f"{listed_as}: {WEEK_UNREAD_CLAIM} Not read as a date." in evidence
    assert on_the_details in words(details)
    assert "what she reported" not in words(details)
    assert not SOURCES_LINK.search(details)
    assert BELOW not in words(details)


@pytest.mark.parametrize("reader", READERS)
def test_a_card_with_a_date_warning_carries_its_one_link_to_the_sources_in_the_warning(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A card whose sources disagree, a card where the school gives another date, and a
    card where the school and a parent's entry give the same other date each carry one
    date warning and one link to the sources, inside the warning. The details each link
    leads to say once that the sources are below and carry no link to themselves."""
    names = (WEEK_DATE_IN_DOUBT, SCHOOL_DATE, SCHOOL_AND_FAMILY_DATE)
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store = store_of(client)
        recorded_for_friday(store, SCHOOL_DATE, SourceChannel.LMS)
        recorded_for_friday(
            store, SCHOOL_AND_FAMILY_DATE, SourceChannel.LMS, SourceChannel.PARENT_ENTRY
        )
        page = main_of(page_of(client))
        cards = {name: card_of(page, name) for name in names}
        details = {
            name: main_of(client.get(sources_address(card), headers=PAGE_HEADERS).text)
            for name, card in cards.items()
        }

    for name, card in cards.items():
        assert card.count('class="confidence disagree"') == 1, name
        warning = element_from(card, card.index('<p class="confidence disagree">'))
        assert len(SOURCES_LINK.findall(warning)) == 1, name
        assert words(card).count("See what the sources say") == 1, name
        assert words(details[name]).count(BELOW) == 1, name
        assert not SOURCES_LINK.search(details[name]), name
    school = words(cards[SCHOOL_DATE])
    assert "No source is recorded for this date; the school portal has a different one." in school
    assert "The school says otherwise." in school
    assert sources_link(SCHOOL_DATE) in at_a_glance(cards[SCHOOL_DATE], reader)
    assert "have a different one." in words(cards[SCHOOL_AND_FAMILY_DATE])


# ------------------------------------------------------------------ one rule for every date

FRIDAY: Final = date(2026, 8, 21)
"""The day most of these states record as the due date."""
DATE_STATES: Final[dict[str, tuple[date | None, tuple[tuple[SourceChannel, str], ...]]]] = {
    # state: (the recorded date, every claim a source makes about it, by its channel)
    "no source": (FRIDAY, ()),
    "no source and no date": (None, ()),
    "a source confirms": (FRIDAY, ((SourceChannel.LMS, "2026-08-21"),)),
    "her report confirms": (FRIDAY, ((SourceChannel.STUDENT_REPORT, "2026-08-21"),)),
    "the school and her report confirm": (
        FRIDAY,
        ((SourceChannel.LMS, "2026-08-21"), (SourceChannel.STUDENT_REPORT, "2026-08-21")),
    ),
    "a source confirms and another claim reads as no date": (
        FRIDAY,
        ((SourceChannel.LMS, "2026-08-21"), (SourceChannel.PARENT_ENTRY, WEEK_UNREAD_CLAIM)),
    ),
    "the school's value reads as no date": (FRIDAY, ((SourceChannel.LMS, WEEK_UNREAD_CLAIM),)),
    "the school's value reads as no date and none is recorded": (
        None,
        ((SourceChannel.LMS, WEEK_UNREAD_CLAIM),),
    ),
    "a parent's value reads as no date": (
        FRIDAY,
        ((SourceChannel.PARENT_ENTRY, WEEK_UNREAD_CLAIM),),
    ),
    "her value reads as no date and none is recorded": (
        None,
        ((SourceChannel.STUDENT_REPORT, WEEK_UNREAD_CLAIM),),
    ),
    "readable sources disagree": (
        FRIDAY,
        ((SourceChannel.LMS, "2026-08-20"), (SourceChannel.EMAIL, "2026-08-22")),
    ),
    "sources disagree and one gives the recorded date": (
        FRIDAY,
        ((SourceChannel.LMS, "2026-08-21"), (SourceChannel.EMAIL, "2026-08-22")),
    ),
    "the school portal gives another date": (FRIDAY, ((SourceChannel.LMS, OTHER_DATE),)),
    "a school email gives another date": (FRIDAY, ((SourceChannel.EMAIL, OTHER_DATE),)),
    "the school gives a date where none is recorded": (
        None,
        ((SourceChannel.LMS, OTHER_DATE),),
    ),
    "a parent's entry gives another date": (
        FRIDAY,
        ((SourceChannel.PARENT_ENTRY, OTHER_DATE),),
    ),
    "her report gives another date": (FRIDAY, ((SourceChannel.STUDENT_REPORT, OTHER_DATE),)),
    "a parent's entry gives a date where none is recorded": (
        None,
        ((SourceChannel.PARENT_ENTRY, OTHER_DATE),),
    ),
    "her report gives a date where none is recorded": (
        None,
        ((SourceChannel.STUDENT_REPORT, OTHER_DATE),),
    ),
    "her report and a parent's entry give another date": (
        FRIDAY,
        ((SourceChannel.STUDENT_REPORT, OTHER_DATE), (SourceChannel.PARENT_ENTRY, OTHER_DATE)),
    ),
    "the school and a parent's entry give another date": (
        FRIDAY,
        ((SourceChannel.LMS, OTHER_DATE), (SourceChannel.PARENT_ENTRY, OTHER_DATE)),
    ),
}
"""Each state a card's date can be in, as what is put on record. What the card should do
in a state is not written here: the rule below reads it from the card's own words."""
NAMES_A_SOURCE: Final = re.compile(
    r"\b(?:has|have) (?:a different one|one)\."
    r"|could not be read as a date\."
    r"|give different ones\."
)
"""How a card's quiet line reads when it names what a source gave: another date, a date
where none is recorded, a value that reads as no date, or dates that differ."""
DATE_WARNING: Final = '<p class="confidence disagree">'
"""The opening of a Check this date warning on a card."""
QUIET_LINE: Final = re.compile(r'<p class="source(?: links-to-sources)?">')
"""The opening of a quiet line on a card, with or without the class of a line that
carries the link to the sources."""


@pytest.mark.parametrize("reader", ["her", "a parent"])
@pytest.mark.parametrize("state", list(DATE_STATES))
def test_a_card_that_names_what_a_source_gave_carries_exactly_one_link_to_the_sources(
    state: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """In every state of a date, a card that writes a quiet line naming what a source gave
    or a Check this date warning carries exactly one link to what the sources say, in the
    warning when there is one and beside the line otherwise, read with every fold closed;
    a card that writes neither carries none. The link, followed as the same reader, leads
    to the evidence, which lists every value the sources gave and says of a value that
    reads as no date that it was not read as one."""
    on, claims = DATE_STATES[state]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        given = [record(channel, value) for channel, value in claims]
        on_record(store_of(client), ANY_DATE_STATE, on, *given)
        card = card_of(main_of(page_of(client)), ANY_DATE_STATE)
        links = SOURCES_LINK.findall(card)
        evidence = words(sources_behind(client, card)) if len(links) == 1 else ""

    said = words(card)
    warnings = card.count(DATE_WARNING)
    quiet = [element_from(card, at.start()) for at in QUIET_LINE.finditer(card)]
    naming = [line for line in quiet if NAMES_A_SOURCE.search(words(line))]
    assert warnings <= 1, said
    assert len(naming) <= 1, said
    if warnings or naming:
        assert len(links) == 1, said
        assert said.count("See what the sources say") == 1, said
        assert sources_link(ANY_DATE_STATE) in at_a_glance(card, reader)
        holder = element_from(card, card.index(DATE_WARNING)) if warnings else naming[0]
        assert len(SOURCES_LINK.findall(holder)) == 1, said
        for _channel, value in claims:
            assert value in evidence, value
            if value == WEEK_UNREAD_CLAIM:
                assert f"{value} Not read as a date." in evidence
    else:
        assert not links, said
        assert "See what the sources say" not in said


# ------------------------------------------------------------------ every place a card is shown

PLACES: Final = ("due this week", "given out for later", "a Finished group", "shown apart")
"""Each place her week shows a card: under Due this week outside finished work, among the
work given out in the week for later, inside a fold of finished work, and apart from a
week that does not hold it."""
PLACED: Final = "week-clay-map"
"""Art homework recorded for Friday, which each test puts in one place."""
PLACED_TITLE: Final = "Clay map"
AFTER_THE_WEEK: Final = date(2026, 8, 27)
"""A due date after the pinned week, for work given out in it for later."""
GIVEN_OUT_ON: Final = date(2026, 8, 18)
MARKUP_NOTE: Final = "Bring <draft> & notes"
"""A note typed with an assignment, with characters a page has to escape."""
MARKUP_NOTE_IN_THE_SOURCE: Final = "Bring &lt;draft&gt; &amp; notes"
"""That note as the page's source carries it."""
NOTE_AUTHORS: Final[dict[str, tuple[SourceChannel, Callable[[str], str]]]] = {
    "a parent": (SourceChannel.PARENT_ENTRY, lambda reader: "A parent wrote"),
    "her": (
        SourceChannel.STUDENT_REPORT,
        lambda reader: "She wrote" if reads_as_parent(reader) else "You wrote",
    ),
}
"""Who typed a note with an assignment: the channel the note came by, and the words that
lead it in for a reader."""
QUIET_LINES: Final = {
    "a value that reads as no date": (
        SourceChannel.LMS,
        WEEK_UNREAD_CLAIM,
        "a value from the school portal could not be read as a date.",
    ),
    "a family date that differs": (
        SourceChannel.PARENT_ENTRY,
        "2026-09-02",
        "what a parent entered has a different one.",
    ),
}
"""Each quiet line that carries the link to the sources: the channel of its one claim, the
value claimed, and how the line ends before the link. The family's date is after the
pinned week and the next one, so the claim itself puts the card in neither week."""


def placed_homework() -> Assignment:
    return week_homework(PLACED, PLACED_TITLE, "Art", FRIDAY)


def card_in_place(
    client: TestClient, place: str, homework: Assignment, *claims: SourceRecord
) -> str:
    """Put one assignment on record with these claims about its date so that her week shows
    its card in ``place``, and cut the card from that place of the page: Due this week
    outside its finished work, the work given out for later, a fold of finished work as it
    reads once opened, or the panel of a card shown apart from the next week."""
    store = store_of(client)
    name = homework.assignment_id
    if place == "given out for later":
        homework = homework.model_copy(
            update={"due_date": AFTER_THE_WEEK, "assigned_on": GIVEN_OUT_ON}
        )
    store.put_on_record([homework], {name: list(claims)})
    if place == "a Finished group":
        reported(store, "done", name)
    if place == "shown apart":
        page = main_of(page_of(client, week=LATER_WEEK, show=name))
        return card_of(element_from(page, page.index('<section class="panel apart">')), name)
    page = main_of(page_of(client))
    heading = "Assigned this week, due later" if place == "given out for later" else "Due this week"
    section = section_of(page, heading)
    if place != "a Finished group":
        return card_of(unfinished_of(section), name)
    (fold,) = [
        fold
        for fold in top_folds(section)
        if fold.startswith(FINISHED_FOLD) and name in CARD_ID.findall(fold)
    ]
    return card_of(fold, name)


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("author", list(NOTE_AUTHORS))
@pytest.mark.parametrize("place", PLACES)
def test_a_family_note_with_markup_characters_is_read_as_text_in_every_place(
    place: str, author: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A note with markup characters that a parent or she typed with an assignment is on
    its card once in every place her week shows a card, read with every fold of the card
    closed, between the due line and the line with her update. The page's source carries
    the characters escaped and makes no element of them, and the words read back are the
    note's own. A parent's note is "A parent wrote" for every reader; her own is "You
    wrote" for her and with the sign-in off and "She wrote" for a parent."""
    channel, lead_in = NOTE_AUTHORS[author]
    homework = placed_homework().model_copy(
        update={"note": MARKUP_NOTE, "origins": {"record": channel, "note": channel}}
    )
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        card = card_in_place(client, place, homework)

    said = f'<p class="from-teacher">{lead_in(reader)}: <q>{MARKUP_NOTE_IN_THE_SOURCE}</q></p>'
    assert card.count(said) == 1, words(card)
    assert at_a_glance(card, reader).count(said) == 1
    assert "<draft" not in card
    assert words(said) == f"{lead_in(reader)}: {MARKUP_NOTE}"
    assert words(card).count(f"{lead_in(reader)}: {MARKUP_NOTE}") == 1
    assert words(card).count(" wrote: ") == 1
    assert card.index('<p class="due">') < card.index(said) < card.index('<p class="card-status">')


@pytest.mark.parametrize("reader", ["her", "a parent"])
@pytest.mark.parametrize("line", list(QUIET_LINES))
@pytest.mark.parametrize("place", PLACES)
def test_a_quiet_line_carries_its_link_to_the_sources_in_every_place(
    place: str, line: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A card whose quiet line says a value could not be read as a date, or that a parent's
    entry gives another date, carries the one link to the sources beside that line in
    every place her week shows a card, read with every fold of the card closed and with no
    date warning. The link is written as a date warning writes it, names the week the page
    shows, and leads the same reader to the evidence, which lists the value."""
    channel, value, ending = QUIET_LINES[line]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        card = card_in_place(client, place, placed_homework(), record(channel, value))
        assert len(SOURCES_LINK.findall(card)) == 1, words(card)
        evidence = words(sources_behind(client, card))

    quiet = [element_from(card, at.start()) for at in QUIET_LINE.finditer(card)]
    (naming,) = [one for one in quiet if NAMES_A_SOURCE.search(words(one))]
    week = LATER_WEEK if place == "shown apart" else FIXTURE_WEEK
    href = details_href(PLACED, fragment="evidence", return_to="week", week=week)
    assert words(naming).endswith(f"{ending} See what the sources say."), words(naming)
    assert (
        f'<a href="{escape(href)}" aria-label="See what the sources say: {PLACED_TITLE}, Art">'
        "See what the sources say</a>." in naming
    )
    assert naming in at_a_glance(card, reader)
    assert words(card).count("See what the sources say") == 1
    assert DATE_WARNING not in card
    assert value in evidence


# ------------------------------------------------------------------ the label of a confirmed date

CONFIRMED: Final = "week-rivers-report"
"""An assignment whose date her own report confirms, alone or with another source. Its
title, its class and a parent's note each hold the words "your report"."""
CONFIRMED_TITLE: Final = "Your report on rivers"
CONFIRMED_COURSE: Final = "Your report workshop"
CONFIRMED_NOTE: Final = "Bring your report on Monday."
SOURCE_LABEL: Final = re.compile(r'<span class="source">(.*?)</span>', re.S)
# the sources that give the record's date: (their channels, the label for her and with the
# sign-in off, the label on a card a parent reads)
HER_REPORT_CONFIRMS: Final[dict[str, tuple[tuple[SourceChannel, ...], str, str]]] = {
    "her report alone": ((SourceChannel.STUDENT_REPORT,), "Your report", "Her report"),
    "the school portal and her report": (
        (SourceChannel.LMS, SourceChannel.STUDENT_REPORT),
        "School portal and your report",
        "School portal and her report",
    ),
    "the school email and her report": (
        (SourceChannel.EMAIL, SourceChannel.STUDENT_REPORT),
        "School email and your report",
        "School email and her report",
    ),
    "a parent's entry and her report": (
        (SourceChannel.PARENT_ENTRY, SourceChannel.STUDENT_REPORT),
        "Family entry and your report",
        "Family entry and her report",
    ),
}
# where the card is: (its due date, the day it was given out, its section)
LABEL_PLACES: Final[dict[str, tuple[date, date | None, str]]] = {
    "due in the week": (date(2026, 8, 21), None, "Due this week"),
    "given out for later": (date(2026, 8, 27), date(2026, 8, 18), "Assigned this week, due later"),
}


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("place", list(LABEL_PLACES))
@pytest.mark.parametrize("confirmed", list(HER_REPORT_CONFIRMS))
def test_a_date_her_report_confirms_is_labeled_in_the_readers_words_on_a_week_card(
    confirmed: str, place: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """The label beside a week card's due date names her own report as the reader has it:
    "Your report" to her and with the sign-in off, "Her report" to a signed-in parent,
    alone or joined with another source. The details keep "your report" for every reader,
    and a title, a class and a note that hold those words are written as they are."""
    channels, hers, parents = HER_REPORT_CONFIRMS[confirmed]
    on, assigned, heading = LABEL_PLACES[place]
    homework = week_homework(
        CONFIRMED, CONFIRMED_TITLE, CONFIRMED_COURSE, on, assigned=assigned
    ).model_copy(update={"note": CONFIRMED_NOTE, "origins": {"note": SourceChannel.PARENT_ENTRY}})
    claims = [record(channel, on.isoformat()) for channel in channels]
    address = details_href(CONFIRMED, return_to="week", week=FIXTURE_WEEK)
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store_of(client).put_on_record([homework], {CONFIRMED: claims})
        page = main_of(page_of(client))
        answer = client.get(address, headers=PAGE_HEADERS)

    assert answer.status_code == 200, answer.text[:300]
    details = main_of(answer.text)
    card = card_of(section_of(page, heading), CONFIRMED)
    assert SOURCE_LABEL.findall(card) == [parents if reads_as_parent(reader) else hers]
    said = words(card)
    for kept in (CONFIRMED_TITLE, CONFIRMED_COURSE, CONFIRMED_NOTE):
        assert kept in said, kept
    for changed in ("Her report on rivers", "Her report workshop", "her report on Monday"):
        assert changed not in said, changed
    assert f'<span class="source">{hers}</span>' in details
    assert f'<span class="source">{parents}</span>' not in details


# ------------------------------------------------------------------ who gave the date shown

CREDITED: Final = "week-delta-map"
"""Geography homework put on record in each state of who gave its date."""
CREDITED_TITLE: Final = "Delta map"
CLAIM_NOT_READ: Final = (
    "A claim about this date cannot be read right now. The date is shown without it."
)
"""What both pages say while a stored claim about the date cannot be read."""
ABOUT_THE_DATE: Final = re.compile(
    r"^(?:Date from|No source is recorded|Where this date came from|No date on|A claim about)"
)
"""How each quiet line about a date opens, whoever or whatever it names."""
DUE_LINE: Final = '<p class="due">'
LMS: Final = SourceChannel.LMS
EMAIL: Final = SourceChannel.EMAIL
PARENT: Final = SourceChannel.PARENT_ENTRY
HERS: Final = SourceChannel.STUDENT_REPORT


class Credit(NamedTuple):
    """One state of a date and what both pages say of who gave it.

    ``origins`` is where the row's facts came from, as the row keeps it, and ``claims``
    every readable claim a source makes; ``unread`` adds a stored claim that cannot be read.
    ``label`` is the short label beside the due date, or none. ``line`` is the quiet line
    under it, or none: ``{report}`` and ``{Report}`` stand for her own report as the reader
    has it, and ``{below}`` for the word only the details add. ``link`` says where a card
    carries its one link to the sources: in the date ``warning``, beside the ``line``, or
    nowhere."""

    on: date | None
    origins: dict[str, SourceChannel]
    claims: tuple[tuple[SourceChannel, str], ...]
    label: str | None
    line: str | None
    link: str | None
    unread: bool = False


DIFFERENT_ONES: Final = "the sources{below} give different ones."
CREDITS: Final[dict[str, Credit]] = {
    # sources that disagree, and who gave the date shown
    "sources disagree and the school gave the date": Credit(
        FRIDAY,
        {"record": LMS, "due_date": LMS},
        ((LMS, "2026-08-21"), (EMAIL, OTHER_DATE)),
        None,
        f"Date from the school portal; {DIFFERENT_ONES}",
        "warning",
    ),
    "sources disagree and a parent gave the date": Credit(
        FRIDAY,
        {},
        ((PARENT, "2026-08-21"), (LMS, OTHER_DATE)),
        None,
        f"Date from what a parent entered; {DIFFERENT_ONES}",
        "warning",
    ),
    "sources disagree and her report gave the date": Credit(
        FRIDAY,
        {},
        ((HERS, "2026-08-21"), (LMS, OTHER_DATE)),
        None,
        f"Date from {{report}}; {DIFFERENT_ONES}",
        "warning",
    ),
    "sources disagree and two of them gave the date": Credit(
        FRIDAY,
        {},
        ((LMS, "2026-08-21"), (HERS, "2026-08-21"), (EMAIL, OTHER_DATE)),
        None,
        f"Date from the school portal and {{report}}; {DIFFERENT_ONES}",
        "warning",
    ),
    "sources disagree, the portal gave the date, a parent's entry saved it": Credit(
        FRIDAY,
        {"record": LMS, "due_date": PARENT},
        ((LMS, "2026-08-21"), (EMAIL, OTHER_DATE)),
        None,
        f"Date from the school portal; {DIFFERENT_ONES}",
        "warning",
    ),
    "sources disagree, none gave the date, a parent's entry saved it": Credit(
        FRIDAY,
        {"record": LMS, "due_date": PARENT},
        ((LMS, "2026-08-20"), (EMAIL, "2026-08-22")),
        None,
        f"Date from what a parent entered; {DIFFERENT_ONES}",
        "warning",
    ),
    "sources disagree, none gave the date, no source saved": Credit(
        FRIDAY,
        {"record": LMS},
        ((LMS, "2026-08-20"), (EMAIL, "2026-08-22")),
        None,
        f"No source is recorded for this date; {DIFFERENT_ONES}",
        "warning",
    ),
    # one other date, and where the date shown came from
    "no source saved and the school gives another date": Credit(
        FRIDAY,
        {},
        ((LMS, OTHER_DATE),),
        None,
        "No source is recorded for this date; the school portal has a different one.",
        "warning",
    ),
    "no source saved and a parent's entry gives another date": Credit(
        FRIDAY,
        {"record": LMS},
        ((PARENT, OTHER_DATE),),
        None,
        "No source is recorded for this date; what a parent entered has a different one.",
        "line",
    ),
    "a parent's entry saved the date and the school gives another": Credit(
        FRIDAY,
        {"record": LMS, "due_date": PARENT},
        ((LMS, OTHER_DATE),),
        None,
        "Date from what a parent entered; the school portal has a different one.",
        "warning",
    ),
    "the portal saved the date of a parent's row and an email gives another": Credit(
        FRIDAY,
        {"record": PARENT, "due_date": LMS},
        ((EMAIL, OTHER_DATE),),
        None,
        "Date from the school portal; an email from the school has a different one.",
        "warning",
    ),
    "the portal saved the date and its one claim gives another": Credit(
        FRIDAY,
        {"record": LMS, "due_date": LMS},
        ((LMS, OTHER_DATE),),
        None,
        "Date from the school portal; the school portal has a different one.",
        "warning",
    ),
    "her report saved the date and a parent's entry gives another": Credit(
        FRIDAY,
        {"due_date": HERS},
        ((PARENT, OTHER_DATE),),
        None,
        "Date from {report}; what a parent entered has a different one.",
        "line",
    ),
    # nothing said about the date
    "no source and none saved": Credit(FRIDAY, {}, (), "Source not recorded", None, None),
    "no source, and only the row's own origin saved": Credit(
        FRIDAY, {"record": LMS}, (), "Source not recorded", None, None
    ),
    "no source, the portal saved the date of a parent's row": Credit(
        FRIDAY, {"record": PARENT, "due_date": LMS}, (), "School portal", None, None
    ),
    "no source, a parent saved the date of the portal's row": Credit(
        FRIDAY, {"record": LMS, "due_date": PARENT}, (), "Family entry", None, None
    ),
    "the portal alone gives the date a parent's entry saved": Credit(
        FRIDAY,
        {"record": LMS, "due_date": PARENT},
        ((LMS, "2026-08-21"),),
        "School portal",
        None,
        None,
    ),
    "no source, her report saved the date": Credit(
        FRIDAY, {"due_date": HERS}, (), "{Report}", None, None
    ),
    # no due date
    "no date and nothing said": Credit(None, {"record": LMS}, (), None, None, None),
    "no date, nothing said and no origin": Credit(None, {}, (), None, None, None),
    "no date and the school gives one": Credit(
        None,
        {"record": LMS},
        ((LMS, OTHER_DATE),),
        None,
        "No date on the family's record; the school portal has one.",
        "warning",
    ),
    "no date and the school's value is no date": Credit(
        None,
        {"record": LMS},
        ((LMS, WEEK_UNREAD_CLAIM),),
        None,
        "No date on the family's record; "
        "a value from the school portal could not be read as a date.",
        "line",
    ),
    # a value that is no date, beside a date
    "a value that is no date and no source saved": Credit(
        FRIDAY,
        {},
        ((LMS, WEEK_UNREAD_CLAIM),),
        None,
        "No source is recorded for this date; "
        "a value from the school portal could not be read as a date.",
        "line",
    ),
    "a value that is no date beside a saved origin": Credit(
        FRIDAY,
        {"record": LMS, "due_date": LMS},
        ((HERS, WEEK_UNREAD_CLAIM),),
        None,
        "Date from the school portal; a value from {report} could not be read as a date.",
        "line",
    ),
    # a stored claim that cannot be read
    "a claim cannot be read and the date's origin is saved": Credit(
        FRIDAY, {"record": LMS, "due_date": LMS}, (), "School portal", None, None, unread=True
    ),
    "a claim cannot be read and no origin is saved": Credit(
        FRIDAY, {"record": LMS}, (), None, None, None, unread=True
    ),
    "a claim cannot be read, no origin, and a source gives another date": Credit(
        FRIDAY,
        {"record": LMS},
        ((LMS, OTHER_DATE),),
        None,
        "Where this date came from can't be confirmed right now; "
        "the school portal has a different one.",
        "warning",
        unread=True,
    ),
    "a claim cannot be read, no origin, and a value is no date": Credit(
        FRIDAY,
        {},
        ((PARENT, WEEK_UNREAD_CLAIM),),
        None,
        "Where this date came from can't be confirmed right now; "
        "a value from what a parent entered could not be read as a date.",
        "line",
        unread=True,
    ),
    "a claim cannot be read and a readable source gave the date": Credit(
        FRIDAY, {}, ((LMS, "2026-08-21"),), "School portal", None, None, unread=True
    ),
    "a claim cannot be read and there is no date": Credit(
        None, {"record": LMS}, (), None, None, None, unread=True
    ),
}
"""Each state of who gave a date, with what both pages say of it written out."""


def due_line_of(page: str) -> str:
    """The first due line of a piece of a page, whole."""
    return element_from(page, page.index(DUE_LINE))


def date_lines(page: str) -> list[str]:
    """Each quiet line about a date in a piece of a page, as the words it reads."""
    quiet = [words(element_from(page, at.start())) for at in QUIET_LINE.finditer(page)]
    return [line for line in quiet if ABOUT_THE_DATE.search(line)]


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("state", list(CREDITS))
def test_the_card_and_the_details_say_who_gave_the_date_shown(
    state: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """Both pages credit the date shown to the sources whose readable date it is, each once;
    failing those, to the origin saved with the due date and never the row's own; failing
    that, they say no source is recorded, or, while a stored claim cannot be read, add
    nothing or say the origin can't be confirmed. Work with no due date and nothing said
    about one reads "Due date not recorded" and nothing more. A source that gave another
    date, sources that disagree and a value that is no date each keep their line, their
    warning and the card's one link. A parent's card names her report as hers; the details
    keep one wording for every reader, and only they say the sources are below."""
    credit = CREDITS[state]
    homework = week_homework(CREDITED, CREDITED_TITLE, "Geography", credit.on).model_copy(
        update={"origins": credit.origins}
    )
    address = details_href(CREDITED, return_to="week", week=FIXTURE_WEEK)
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        store = store_of(client)
        claims = [record(channel, value) for channel, value in credit.claims]
        store.put_on_record([homework], {CREDITED: claims})
        if credit.unread:
            unreadable_claim(store, CREDITED)
        card = card_of(main_of(page_of(client)), CREDITED)
        answer = client.get(address, headers=PAGE_HEADERS)

    assert answer.status_code == 200, answer.text[:300]
    details = main_of(answer.text)
    parent = reads_as_parent(reader)
    for page, hers, her_label, below in (
        (
            card,
            "what she reported" if parent else "what you reported",
            "Her" if parent else "Your",
            "",
        ),
        (details, "what you reported", "Your", " below"),
    ):
        said = words(page)
        label = credit.label and credit.label.format(Report=f"{her_label} report")
        assert SOURCE_LABEL.findall(due_line_of(page)) == ([label] if label else []), said
        expected = []
        if credit.line:
            line = credit.line.format(report=hers, below=below)
            expected.append(
                line
                + (" See what the sources say." if page is card and credit.link == "line" else "")
            )
        if credit.unread:
            expected.insert(0, CLAIM_NOT_READ)
        assert date_lines(page) == expected, said
        if credit.on is None:
            assert words(due_line_of(page)) == "Due date not recorded", said
        assert "Entered by the family" not in said
        assert "Date from the family's record" not in said
        assert ("Source not recorded" in said) == (credit.label == "Source not recorded"), said
        assert page.count(DATE_WARNING) == (1 if credit.link == "warning" else 0), said
        assert said.count(BELOW) == (1 if page is details and credit.link == "warning" else 0)
    links = SOURCES_LINK.findall(card)
    assert len(links) == (1 if credit.link else 0), words(card)
    assert not SOURCES_LINK.search(details)
    if credit.link:
        holder = (
            element_from(card, card.index(DATE_WARNING))
            if credit.link == "warning"
            else next(
                element_from(card, at.start())
                for at in QUIET_LINE.finditer(card)
                if "links-to-sources" in at.group(0)
            )
        )
        assert len(SOURCES_LINK.findall(holder)) == 1, words(card)
        assert holder in at_a_glance(card, reader)
