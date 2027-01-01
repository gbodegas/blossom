# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that nothing is hidden from the student's weekly view.

An assignment whose date no channel corroborates stays on the page and is
labeled unverified. The design treats an absence of corroboration as a finding
to surface, not a reason to stay silent.

`Reconciler.reconcile` returns `NoSourceRecords` for an empty record list
rather than raising, so one source-less assignment cannot take the rest of the
page down with it.
"""

import html
import json
import pathlib
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from html import unescape
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.noticing import monday_of, reconcile_dates
from blossom.reconciliation import (
    Agreement,
    Disagreement,
    NoSourceRecords,
    Reconciler,
    SourceChannel,
    SourceConfidence,
    classify_confidence,
)
from blossom.stores.project_state import DUE_THIS_WEEK_SPAN
from tests.import_review_cases import (
    here,
    open_settings,
    page_post,
    read_review,
    review_form,
    send,
    units_on,
)
from tests.support import (
    BLUE,
    DETAILS_LINK,
    RED,
    SAME_ORIGIN,
    SOURCES_LINK,
    card_of,
    evidence_of,
    fields_named,
    fixture_settings,
    her_name_answered,
    homework_answer,
    homework_card,
    keep,
    main_of,
    record,
    section_of,
    sources_address,
    store_of,
    words,
)
from tests.test_note_review_page import client_in, homework_selected, ticked_form

PINNED_TODAY = "2026-08-19"
HER_WEEK = "/student/due-this-week"
CHECK_THIS_DATE = "<strong>Check this date.</strong>"
ANOTHER_DATE = re.compile(r"\b(?:has|have) (?:a different one|one)\.")
"""How a card's quiet line ends when a source gives a date the record does not."""
COULD_NOT_BE_READ = "could not be read as a date."
"""How a card's quiet line ends when no source confirms the date and a value reads as none."""
NOT_A_DATE = "Not read as a date."
"""What the details say after a claim that could not be read as a date."""


@contextmanager
def her_browser(fixture_root: pathlib.Path | None = None) -> Iterator[TestClient]:
    """Her device on the pinned day, over the fixtures in ``fixture_root`` when given."""
    environment = {"BLOSSOM_TODAY": PINNED_TODAY}
    if fixture_root is not None:
        environment["BLOSSOM_FIXTURE_PATH"] = str(fixture_root)
        # A fresh record per page: the file is seeded once, and a test that
        # writes a second fixture into the same folder wants that one read.
        state = pathlib.Path(tempfile.mkdtemp(prefix="state-", dir=fixture_root))
        environment["BLOSSOM_DATABASE_PATH"] = str(state / "blossom.sqlite3")
        environment["BLOSSOM_CHECKPOINT_PATH"] = str(state / "checkpoints.sqlite3")
        environment["BLOSSOM_TRACE_PATH"] = str(state / "traces.sqlite3")
    settings = fixture_settings(**environment)
    with TestClient(create_app(settings), headers=SAME_ORIGIN) as client:
        yield client


def student_page(fixture_root: pathlib.Path | None = None, week: str | None = None) -> str:
    params = {} if week is None else {"week": week}
    with her_browser(fixture_root) as client:
        response = client.get(HER_WEEK, params=params)
    assert response.status_code == 200
    return response.text


def card_named(page: str, title: str) -> str:
    """One card of her week, from its title to its end."""
    return page.split(title, 1)[1].split("</article>", 1)[0]


def details_behind(client: TestClient, card: str) -> str:
    """The assignment's details as the card leads to them, for the same reader: by the link
    to what the sources say, which a card carries once, beside Check this date or beside
    the line that says a source gives another date or a value that could not be read as
    one, and which names the evidence; and by Details on a card with none of these, which
    carries no such link."""
    line = " ".join(card.split())
    if CHECK_THIS_DATE in card or ANOTHER_DATE.search(line) or COULD_NOT_BE_READ in line:
        address = sources_address(card)
        assert urlsplit(address).fragment == "evidence", address
    else:
        assert not SOURCES_LINK.search(card)
        (written,) = DETAILS_LINK.findall(card)
        address = unescape(written)
    answer = client.get(address)
    assert answer.status_code == 200
    return main_of(answer.text)


LAB = {
    "assignment_id": "lab",
    "course": "Science",
    "title": "Lab write-up",
    "due_date": "2026-08-21",
    "dependencies": [],
    "reported_submission_status": "not_started",
    "assigned_on": "2026-08-17",
    "kind": "HOMEWORK",
}


def claim(value: str, channel: str = "LMS", seen_in: str | None = None) -> dict[str, object]:
    row: dict[str, object] = {
        "assignment_id": "lab",
        "channel": channel,
        "asserted_value": value,
        "observed_at": "2026-08-19T09:00:00-04:00",
        "confidence": 0.8,
    }
    if seen_in is not None:
        row["seen_in"] = seen_in
    return row


def lab_fixture(tmp_path: pathlib.Path, sources: list[dict[str, object]], **row: object) -> None:
    """One fixture assignment, the lab write-up, with the claims given."""
    (tmp_path / "assignments.json").write_text(json.dumps([{**LAB, **row}]), encoding="utf-8")
    (tmp_path / "deadline_sources.json").write_text(json.dumps(sources), encoding="utf-8")


def lab_page(tmp_path: pathlib.Path, sources: list[dict[str, object]], **row: object) -> str:
    """The lab write-up's card on her page, with the claims given."""
    lab_fixture(tmp_path, sources, **row)
    return card_named(student_page(tmp_path), "Lab write-up")


def lab_with_details(
    tmp_path: pathlib.Path, sources: list[dict[str, object]], **row: object
) -> tuple[str, str]:
    """The lab write-up's card on her page and the details the card leads to."""
    lab_fixture(tmp_path, sources, **row)
    with her_browser(tmp_path) as client:
        card = card_named(client.get(HER_WEEK).text, "Lab write-up")
        return card, details_behind(client, card)


def test_reconciler_reports_absence_instead_of_raising() -> None:
    """An empty record list is a reportable outcome, not an error."""
    assert isinstance(Reconciler().reconcile([]), NoSourceRecords)


def test_confidence_classification_covers_every_reconciliation_outcome() -> None:
    lms = record(SourceChannel.LMS, "2026-08-21")
    parent = record(SourceChannel.PARENT_ENTRY, "2026-08-22")
    agreeing = record(SourceChannel.STUDENT_REPORT, "2026-08-21")

    assert classify_confidence(NoSourceRecords()) is SourceConfidence.UNVERIFIED
    assert (
        classify_confidence(Disagreement(conflicting_claims=[lms, parent]))
        is SourceConfidence.SOURCES_DISAGREE
    )
    assert (
        classify_confidence(Agreement(value="2026-08-21", records=[lms]))
        is SourceConfidence.SINGLE_SOURCE
    )
    assert (
        classify_confidence(Agreement(value="2026-08-21", records=[lms, agreeing]))
        is SourceConfidence.CORROBORATED
    )


def test_a_source_less_assignment_does_not_break_the_page() -> None:
    """One assignment with no sources leaves every other assignment on the page."""
    page = student_page()

    assert "Science fair topic proposal" in page
    assert "Canal Era comparison essay" in page


def test_an_uncorroborated_assignment_is_shown_and_says_so_quietly() -> None:
    page = student_page()

    assert "Science fair topic proposal" in page
    assert '<span class="source">Source not recorded</span>' in page


def test_disagreeing_sources_are_still_listed_individually() -> None:
    """No channel is chosen as the winner: the card says the sources disagree, and its link
    leads to the details, where both claims are listed."""
    with her_browser() as client:
        page = client.get(HER_WEEK).text
        cards = [
            card.split("</article>", 1)[0]
            for card in page.split('<article class="assignment')[1:]
            if "Sources disagree about it" in card
        ]
        listed = [evidence_of(details_behind(client, card)) for card in cards]

    assert "Sources disagree" in page
    assert listed
    assert any(
        "school portal: 2026-08-21" in claims and "family entry: 2026-08-22" in claims
        for claims in listed
    )


def test_a_corroborated_assignment_names_the_channels_that_agree() -> None:
    """The algebra set is due the Monday after the fixture week."""
    page = student_page(week="2026-08-24")

    assert '<span class="source">School portal and your report</span>' in page


def test_one_channel_saying_a_date_twice_is_still_one_source() -> None:
    twice = Reconciler().reconcile(
        [record(SourceChannel.LMS, "2026-08-21"), record(SourceChannel.LMS, "2026-08-21")]
    )
    two = Reconciler().reconcile(
        [record(SourceChannel.LMS, "2026-08-21"), record(SourceChannel.EMAIL, "2026-08-21")]
    )

    assert classify_confidence(twice) is SourceConfidence.SINGLE_SOURCE
    assert classify_confidence(two) is SourceConfidence.CORROBORATED


def test_every_assignment_in_the_window_reaches_the_page(tmp_path: pathlib.Path) -> None:
    """Nothing filters. With no sources, the week is the record's alone, and every
    item the record puts in the school week is on the page. Each one with a due date says
    no source is recorded for it, as each card assigned this week and due later does."""
    fixtures = pathlib.Path("data/synthetic")
    assignments = json.loads((fixtures / "assignments.json").read_text(encoding="utf-8"))
    (tmp_path / "assignments.json").write_text(json.dumps(assignments), encoding="utf-8")
    (tmp_path / "deadline_sources.json").write_text("[]", encoding="utf-8")
    monday = monday_of(date.fromisoformat(PINNED_TODAY))
    in_window = [
        item
        for item in assignments
        if item["due_date"] is None
        or monday <= date.fromisoformat(item["due_date"]) <= monday + DUE_THIS_WEEK_SPAN
    ]
    due_later = [
        item
        for item in assignments
        if item["due_date"] is not None
        and item["assigned_on"] is not None
        and date.fromisoformat(item["due_date"]) > monday + DUE_THIS_WEEK_SPAN
        and monday <= date.fromisoformat(item["assigned_on"]) <= monday + DUE_THIS_WEEK_SPAN
    ]
    assert len(in_window) == len(assignments) - 3
    assert due_later

    page = student_page(tmp_path)
    later = section_of(page, "Assigned this week, due later")

    for assignment in in_window:
        assert assignment["title"] in page, f"{assignment['title']} was dropped"
    for assignment in due_later:
        assert f'tabindex="-1">{assignment["title"]}</h3>' in later, assignment["title"]
    assert later.count('<article class="assignment') == len(due_later)
    dated = [item for item in in_window if item["due_date"] is not None]
    assert len(dated) == len(in_window) - 1, "the syllabus has no due date"
    assert page.count("Source not recorded") == len(dated) + len(due_later)


def test_the_view_no_longer_carries_a_fabricated_workload_count() -> None:
    """The view carries no workload count because no data source backs one."""
    from blossom.views import StudentAssignmentView

    assert "workload_signal_count" not in StudentAssignmentView.model_fields


@pytest.mark.parametrize(
    "said",
    [
        "Source not recorded",
        "Sources disagree",
        "No source is recorded for this date;",
        "Date from the school portal;",
    ],
)
def test_where_a_date_came_from_is_always_stated_never_left_to_absence(said: str) -> None:
    """Every card with a date says where it came from, or that no source is recorded, so
    silence never carries a meaning."""
    assert said in student_page()


def test_a_contradicted_card_names_the_record_as_the_date_shown() -> None:
    """The card shows the record's date, so the quiet line cannot attribute that
    date to a source that gave another; the banner says the school says otherwise, and
    its link leads to what the source said."""
    with her_browser() as client:
        card = card_named(client.get(HER_WEEK).text, "Vocabulary quiz, unit one")
        listed = evidence_of(details_behind(client, card))
    line = " ".join(card.split())

    assert "Recorded date Wednesday, August 26" in card
    assert "Due Wednesday, August 26" not in card
    assert "No source is recorded for this date; the school portal has a different one." in line
    assert "School portal</span>" not in card
    assert "The school says otherwise." in card
    assert "school portal (day header): 2026-08-21" in listed


def test_disagreeing_sources_still_say_whose_date_is_on_the_card(tmp_path: pathlib.Path) -> None:
    """The card says which source gave the date it shows and that the sources give others;
    the details, which list them, say they are below."""
    sources = [claim("2026-08-21"), claim("2026-08-22", "PARENT_ENTRY")]
    dated, dated_details = (" ".join(part.split()) for part in lab_with_details(tmp_path, sources))
    undated, undated_details = (
        " ".join(part.split()) for part in lab_with_details(tmp_path, sources, due_date=None)
    )

    assert "Date from the school portal; the sources give different ones." in dated
    assert "No date on the family's record; the sources give different ones." in undated
    assert "Date from the school portal; the sources below give different ones." in dated_details
    assert (
        "No date on the family's record; the sources below give different ones." in undated_details
    )
    assert "Sources disagree" in dated
    assert "Sources disagree" in undated


def test_a_value_that_is_not_a_date_does_not_confirm_the_record(tmp_path: pathlib.Path) -> None:
    """Two portal entries saying "Friday" agree with each other and read as nothing. The
    record's date is not from them, and neither the card nor the details say it is: the
    card's line carries its one link to the details, which list each value as not read as
    a date."""
    card, details = lab_with_details(tmp_path, [claim("Friday"), claim("Friday", seen_in="title")])
    line = " ".join(card.split())
    listed = words(evidence_of(details))

    assert "Due Friday, August 21" in card
    assert (
        "No source is recorded for this date; "
        "a value from the school portal could not be read as a date." in line
    )
    assert len(SOURCES_LINK.findall(card)) == 1
    assert "could not be read as a date. See what the sources say." in words(card)
    assert not SOURCES_LINK.search(details)
    assert f"school portal: Friday {NOT_A_DATE}" in listed
    assert f"school portal (title): Friday {NOT_A_DATE}" in listed
    assert "School portal</span>" not in card
    assert 'class="confidence disagree"' not in card
    assert 'class="confidence disagree"' not in details


def test_a_date_the_record_lacks_is_said_to_be_the_sources(tmp_path: pathlib.Path) -> None:
    card, details = lab_with_details(tmp_path, [claim("2026-08-21")], due_date=None)
    line = " ".join(card.split())

    assert "Due date not recorded" in card
    assert "No date on the family's record; the school portal has one." in line
    assert "The school says otherwise. It gives a date where none is recorded." in line
    assert "from the one recorded" not in line
    assert "school portal: 2026-08-21" in evidence_of(details)


def test_a_school_date_among_disagreeing_sources_is_one_banner_not_two(
    tmp_path: pathlib.Path,
) -> None:
    """Recorded the 21st, school the 22nd, family the 23rd: the sources disagree and
    none supports the record. The disagreement banner is the card's one banner with its
    one link to the sources, and the details list every claim once, so the school's
    contradiction adds no second banner and no second list."""
    card, details = lab_with_details(
        tmp_path, [claim("2026-08-22"), claim("2026-08-23", "PARENT_ENTRY")]
    )
    evidence = evidence_of(details)

    assert "Recorded date Friday, August 21" in card
    assert card.count('class="confidence disagree"') == 1
    assert len(SOURCES_LINK.findall(card)) == 1
    assert details.count('class="confidence disagree"') == 1
    assert evidence.count("What the sources say") == 1
    assert "Sources disagree about it" in card
    assert "It gives a different date from the one recorded" not in card
    assert "It gives a different date from the one recorded" not in details
    assert "What they gave" not in card
    assert "What they gave" not in details
    listed = evidence.split("What the sources say", 1)[1]
    assert "school portal: 2026-08-22" in listed
    assert "family entry: 2026-08-23" in listed


def test_a_readable_date_that_matches_is_the_sources(tmp_path: pathlib.Path) -> None:
    one = lab_page(tmp_path, [claim("2026-08-21")])
    two = lab_page(tmp_path, [claim("2026-08-21"), claim("2026-08-21", "STUDENT_REPORT")])
    mixed = " ".join(
        lab_page(tmp_path, [claim("2026-08-21"), claim("2026-08-21", seen_in="title")]).split()
    )

    assert '<span class="source">School portal</span>' in one
    assert '<span class="source">School portal and your report</span>' in two
    assert '<span class="source">School portal</span>' in mixed, "one channel twice is one source"


def test_claims_are_reconciled_as_dates_and_only_when_they_read_as_dates() -> None:
    spaced = reconcile_dates(
        [
            record(SourceChannel.LMS, " 2026-08-21 "),
            record(SourceChannel.STUDENT_REPORT, "2026-08-21"),
        ]
    )
    beside = reconcile_dates(
        [record(SourceChannel.LMS, "2026-08-21"), record(SourceChannel.STUDENT_REPORT, "Friday")]
    )
    nothing = reconcile_dates([record(SourceChannel.LMS, "Friday")])

    assert classify_confidence(spaced) is SourceConfidence.CORROBORATED
    assert classify_confidence(beside) is SourceConfidence.SINGLE_SOURCE
    assert isinstance(nothing, NoSourceRecords)


def test_claims_compared_as_dates_are_kept_as_the_source_spelled_them(
    tmp_path: pathlib.Path,
) -> None:
    """The comparison reads the date; the record shown is the claim as asserted."""
    differing = reconcile_dates(
        [record(SourceChannel.LMS, "20260821"), record(SourceChannel.PARENT_ENTRY, "2026-08-22")]
    )
    agreeing = reconcile_dates(
        [
            record(SourceChannel.LMS, " 2026-08-21 "),
            record(SourceChannel.STUDENT_REPORT, "20260821"),
        ]
    )
    card, details = lab_with_details(
        tmp_path, [claim("20260821"), claim("2026-08-22", "PARENT_ENTRY")]
    )

    assert isinstance(differing, Disagreement)
    assert [c.asserted_value for c in differing.conflicting_claims] == ["20260821", "2026-08-22"]
    assert isinstance(agreeing, Agreement)
    assert [c.asserted_value for c in agreeing.records] == [" 2026-08-21 ", "20260821"]
    assert "Sources disagree" in card
    assert "school portal: 20260821" in evidence_of(details)


def test_a_space_around_a_date_is_not_a_disagreement(tmp_path: pathlib.Path) -> None:
    card = lab_page(tmp_path, [claim(" 2026-08-21 "), claim("2026-08-21", "STUDENT_REPORT")])

    assert '<span class="source">School portal and your report</span>' in card
    assert 'class="confidence disagree"' not in card


def test_a_weekday_beside_a_date_is_listed_apart_not_set_against_it(tmp_path: pathlib.Path) -> None:
    card, details = lab_with_details(
        tmp_path, [claim("2026-08-21"), claim("Friday", "STUDENT_REPORT")]
    )
    listed = words(evidence_of(details))

    assert '<span class="source">School portal</span>' in card
    assert f"your report: Friday {NOT_A_DATE}" in listed
    assert f"school portal: 2026-08-21 {NOT_A_DATE}" not in listed
    assert 'class="confidence disagree"' not in card
    assert 'class="confidence disagree"' not in details


def test_a_contradiction_names_only_the_channels_that_gave_a_date(tmp_path: pathlib.Path) -> None:
    """The card's line names the one channel that gave a date; the details list both claims
    and mark the weekday as not read as a date, never the date."""
    card, details = lab_with_details(
        tmp_path, [claim("2026-08-22"), claim("Friday", "STUDENT_REPORT")]
    )
    line = " ".join(card.split())
    listed = words(evidence_of(details).split("What the sources say", 1)[1])

    assert "No source is recorded for this date; the school portal has a different one." in line
    assert f"your report: Friday {NOT_A_DATE}" in listed
    assert "school portal: 2026-08-22" in listed
    assert f"school portal: 2026-08-22 {NOT_A_DATE}" not in listed
    assert listed.count(NOT_A_DATE) == 1


def test_only_the_schools_date_is_a_banner(tmp_path: pathlib.Path) -> None:
    """A parent's entry or her own report that differs from the record is said
    quietly on the card, with one link to the details, which list what they gave; a
    school channel's is the banner, with its link to the details."""
    parent, parent_details = lab_with_details(tmp_path, [claim("2026-08-22", "PARENT_ENTRY")])
    hers, her_details = lab_with_details(tmp_path, [claim("2026-08-22", "STUDENT_REPORT")])
    school, school_details = lab_with_details(tmp_path, [claim("2026-08-22", "EMAIL")])

    assert "what a parent entered has a different one." in " ".join(parent.split())
    assert len(SOURCES_LINK.findall(parent)) == 1
    assert "family entry: 2026-08-22" in evidence_of(parent_details)
    assert "The school says otherwise." not in parent
    assert 'class="confidence disagree"' not in parent
    assert 'class="confidence disagree"' not in parent_details
    assert "what you reported has a different one." in " ".join(hers.split())
    assert len(SOURCES_LINK.findall(hers)) == 1
    assert "your report: 2026-08-22" in evidence_of(her_details)
    assert 'class="confidence disagree"' not in hers
    assert "The school says otherwise." in school
    assert len(SOURCES_LINK.findall(school)) == 1
    listed = evidence_of(school_details).split("What the sources say", 1)[1]
    assert "school email: 2026-08-22" in listed


def test_a_family_date_where_none_is_recorded_is_a_quiet_line_with_one_link(
    tmp_path: pathlib.Path,
) -> None:
    """With no date on record, a parent's entry that gives one is said in the card's quiet
    line, with one link to the details, which list it, and no banner."""
    card, details = lab_with_details(tmp_path, [claim("2026-08-22", "PARENT_ENTRY")], due_date=None)
    line = " ".join(card.split())

    assert "Due date not recorded" in card
    assert "No date on the family's record; what a parent entered has one." in line
    assert len(SOURCES_LINK.findall(card)) == 1
    assert 'class="confidence disagree"' not in card
    assert "family entry: 2026-08-22" in evidence_of(details)


@pytest.mark.parametrize(
    ("sources", "named"),
    [
        ([("Friday", "STUDENT_REPORT")], "what you reported"),
        ([("Friday", "PARENT_ENTRY")], "what a parent entered"),
        (
            [("Friday", "LMS"), ("Friday", "STUDENT_REPORT")],
            "the school portal and what you reported",
        ),
    ],
)
def test_an_unreadable_value_is_said_in_words_that_fit_every_channel(
    tmp_path: pathlib.Path, sources: list[tuple[str, str]], named: str
) -> None:
    """The words for her own report and a parent's entry begin with "what", so the
    sentence is built around a value from them rather than what they said."""
    card = lab_page(tmp_path, [claim(value, channel) for value, channel in sources])
    line = " ".join(card.split())

    assert f"a value from {named} could not be read as a date." in line
    assert "what what" not in line


def test_an_undated_record_with_unreadable_claims_is_not_said_to_have_a_date(
    tmp_path: pathlib.Path,
) -> None:
    card, details = lab_with_details(tmp_path, [claim("Friday")], due_date=None)
    line = " ".join(card.split())

    assert "Due date not recorded" in card
    assert (
        "No date on the family's record; a value from the school portal could not be read" in line
    )
    for said in ("Date from", "No source is recorded for this date"):
        assert said not in line
        assert said not in " ".join(details.split())
    assert len(SOURCES_LINK.findall(card)) == 1
    assert "could not be read as a date. See what the sources say." in words(card)
    assert 'class="confidence disagree"' not in card
    assert not SOURCES_LINK.search(details)
    assert f"school portal: Friday {NOT_A_DATE}" in words(evidence_of(details))


def test_a_record_in_another_year_shows_its_year_when_a_source_puts_it_in_this_week(
    tmp_path: pathlib.Path,
) -> None:
    """The range carries the week's year; a card repeats a year the range does not cover."""
    card = lab_page(tmp_path, [claim("2026-08-21")], due_date="2027-08-21")

    assert "Recorded date Saturday, August 21, 2027" in card
    assert "The school says otherwise." in card


def test_a_contested_date_is_named_as_recorded_and_the_card_says_to_check_it(
    tmp_path: pathlib.Path,
) -> None:
    """The record's date stays on the card as the recorded date, with the warning; the
    warning's link leads to the sources' dates in readable channel names; nothing is
    chosen."""
    contradicted, contradicted_details = lab_with_details(tmp_path, [claim("2026-08-22")])
    disagreeing, disagreeing_details = lab_with_details(
        tmp_path, [claim("2026-08-21"), claim("2026-08-22", "PARENT_ENTRY")]
    )

    assert "Recorded date Friday, August 21" in contradicted
    assert "<strong>Check this date.</strong> The school says otherwise" in contradicted
    given = evidence_of(contradicted_details).split("What the sources say", 1)[1]
    assert "school portal: 2026-08-22" in given
    assert "Recorded date Friday, August 21" in disagreeing
    assert "Due Friday, August 21" not in disagreeing
    assert "<strong>Check this date.</strong> Sources disagree about it" in disagreeing
    listed = evidence_of(disagreeing_details).split("What the sources say", 1)[1]
    assert "school portal: 2026-08-21" in listed
    assert "family entry: 2026-08-22" in listed
    for shown in (contradicted, contradicted_details):
        assert "LMS" not in shown
    for shown in (disagreeing, disagreeing_details):
        assert "LMS" not in shown
        assert "PARENT_ENTRY" not in shown


def due_line(card: str) -> str:
    """The card's due line, as the words it reads."""
    start = card.index('<p class="due">')
    return words(card[start : card.index("</p>", start)])


@pytest.mark.parametrize(
    ("day", "said"),
    [
        ("2026-08-19", "Due Wednesday, August 19 Today School portal"),
        ("2026-08-20", "Due Thursday, August 20 Tomorrow School portal"),
        ("2026-08-21", "Due Friday, August 21 School portal"),
        ("2026-08-18", "Due Tuesday, August 18 School portal"),
    ],
)
def test_a_card_due_today_or_tomorrow_says_so_after_the_date(
    tmp_path: pathlib.Path, day: str, said: str
) -> None:
    """The household's day decides it; the exact date comes first and stays."""
    card = lab_page(tmp_path, [claim(day)], due_date=day)

    assert due_line(card) == said
    assert card.count('class="due-near"') == (1 if "Today" in said or "Tomorrow" in said else 0)


def test_a_date_in_doubt_is_never_called_today_or_tomorrow(tmp_path: pathlib.Path) -> None:
    contradicted = lab_page(tmp_path, [claim("2026-08-21")], due_date="2026-08-19")
    disagreeing = lab_page(
        tmp_path, [claim("2026-08-20"), claim("2026-08-21", "PARENT_ENTRY")], due_date="2026-08-20"
    )
    undated = lab_page(tmp_path, [claim("2026-08-19")], due_date=None)

    assert due_line(contradicted) == "Recorded date Wednesday, August 19"
    assert due_line(disagreeing) == "Recorded date Thursday, August 20"
    assert due_line(undated) == "Due date not recorded"
    for card in (contradicted, disagreeing, undated):
        assert "due-near" not in card
        assert "<strong>Check this date.</strong>" in card


def test_every_dated_card_carries_exactly_one_quiet_line_on_the_fixtures() -> None:
    """So does every row assigned this week and due later. The syllabus, with no due date
    and nothing said about one, carries none."""
    for week in (None, "2026-08-24"):
        page = student_page(week=week)
        shown = page.count('<article class="assignment') + page.count('<span class="row-title"')
        assert page.count("Due date not recorded") == 1
        assert 'class="source"' not in card_named(page, "Syllabus, signed")
        assert shown - 1 == page.count('class="source"')


def test_only_disagreement_and_contradiction_are_made_prominent() -> None:
    """A warning on the page means something because the rest is said quietly."""
    page = student_page()

    banners = page.count('class="confidence disagree"')
    assert banners == 3, "the essay's sources, the cover's two dates, and the quiz's record"
    assert 'class="confidence unverified"' not in page
    assert 'class="confidence corroborated"' not in page


# ------------------------------------------------------------------ a kept date, as it was saved

ESSAY_THEN_A_NOTE = (
    "Homework for Wren\n11/16/2026 - Monday\n"
    "English - Assigned: Essay: (Due:11/20/2026)\n"
    "11/17/2026 - Tuesday\nEnglish -\nEssay due November 24\n"
)
"""A school page with an essay due Friday, November 20, and a teacher's note the day
after that says November 24."""
ESSAY_WEEK = "2026-11-16"
FROM_THE_PORTAL = "Date from the school portal; the sources give different ones."
FROM_THE_PORTAL_BELOW = "Date from the school portal; the sources below give different ones."


def essay_on_both_pages(client: TestClient) -> tuple[str, str, list[str]]:
    """The one saved essay as her week's card and its details read, and the claims about
    its date as the store holds them."""
    store = store_of(client)
    (essay,) = [row for row in store.all_assignments() if row.title == "Essay"]
    assert essay.due_date == date(2026, 11, 20)
    assert essay.origins["due_date"] is SourceChannel.LMS
    claims = [claim.asserted_value for claim in store.deadline_records(essay.assignment_id)]
    week = client.get(HER_WEEK, params={"week": ESSAY_WEEK})
    details = client.get(f"/student/assignments/{essay.assignment_id}")
    assert week.status_code == details.status_code == 200
    return (
        words(card_of(main_of(week.text), essay.assignment_id)),
        words(main_of(details.text)),
        claims,
    )


def test_a_pasted_date_kept_beside_a_later_note_is_credited_to_the_school_portal(
    tmp_path: pathlib.Path,
) -> None:
    """A pasted school page gives an essay due November 20, and a later teacher's note in
    it says November 24. Answered "The same assignment; keep its due date", the save keeps
    the 20th, which the school portal gave, with the note's date beside it. Her week's card
    and the details say the date is from the school portal, with the warning, the one link
    and both dates listed, and neither says the family gave it."""
    with client_in(tmp_path, today="2026-11-17") as client:
        page = homework_selected(client, ESSAY_THEN_A_NOTE)
        kept = "The same assignment; keep its due date of Friday, November 20, 2026"
        assert f'name="occurrence-1" value="keep"> {kept}</label>' in page
        saved = client.post("/parent/inbox/keep", data=ticked_form(page) | {"occurrence-1": "keep"})
        card, details, claims = essay_on_both_pages(client)

    assert saved.status_code == 303
    assert claims == ["2026-11-20", "2026-11-24"]
    assert f"Recorded date Friday, November 20 {FROM_THE_PORTAL} Check this date." in card
    assert card.count("See what the sources say") == 1
    assert f"Recorded date Friday, November 20, 2026 {FROM_THE_PORTAL_BELOW}" in details
    assert "school portal (the assignment's own line): 2026-11-20" in details
    assert "school portal (the teacher's note): 2026-11-24" in details
    for shown in (card, details):
        assert "the family's record" not in shown
        assert "Entered by the family" not in shown
        assert "Sources disagree about it, and nothing has been chosen for you." in shown


def test_a_saved_date_kept_over_a_later_screenshot_card_is_credited_to_the_school_portal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An essay saved from a screenshot as due November 20 is read again from a card that
    says November 24, and the parent keeps the 20th. The save keeps both dates, and her
    week's card and the details credit the date shown to the school portal, which gave
    it, with the warning and the one link."""
    heading = [{"text": "Monday 11/16/2026", "y": 150, "uncertain": None}]
    due_the_20th, due_the_24th = (
        homework_answer(
            headings=heading, cards=[homework_card(title="Essay", footer=f"Due ({day}/2026)")]
        )
        for day in ("11/20", "11/24")
    )
    with here(open_settings(tmp_path)) as browser:
        first, page = read_review(browser, monkeypatch, (RED, due_the_20th))
        page = her_name_answered(browser, first, page)
        send(browser, first, page_post(page, "save", tick=units_on(page)))
        (essay,) = [row for row in store_of(browser).all_assignments() if row.title == "Essay"]
        again, page = read_review(browser, monkeypatch, (BLUE, due_the_24th))
        (card_key,) = fields_named(review_form(page), "answer:destination:")
        onto_the_essay = json.dumps({"existing": essay.assignment_id}, separators=(",", ":"))
        keep(browser, again, ("destination", card_key, onto_the_essay))
        asked = browser.get(f"/parent/imports/{again}").text
        (subject,) = fields_named(review_form(asked), "answer:due:")
        keep(browser, again, ("due", subject, "2026-11-20"))
        answered = browser.get(f"/parent/imports/{again}").text
        saved = send(browser, again, page_post(answered, "save", tick=units_on(answered)))
        card, details, claims = essay_on_both_pages(browser)

    assert "Due Fri 11/20, as saved" in html.unescape(review_form(asked))
    assert "Saved: 0 new assignments. 1 updated." in words(saved.text)
    assert claims == ["2026-11-20", "2026-11-24"]
    assert f"Recorded date Friday, November 20 {FROM_THE_PORTAL} Check this date." in card
    assert card.count("See what the sources say") == 1
    assert f"Recorded date Friday, November 20, 2026 {FROM_THE_PORTAL_BELOW}" in details
    assert details.count("school portal (the assignment's own line): 2026-11-2") == 2
    for shown in (card, details):
        assert "the family's record" not in shown
        assert "Entered by the family" not in shown
        assert "Sources disagree about it, and nothing has been chosen for you." in shown
