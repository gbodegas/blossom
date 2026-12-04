# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Which homework a school row is about, asked where the record cannot tell.

A row with the class and title of homework made from her note asks whether it is
the same homework or different homework with the same title, until a parent has
said. Two or more assignments under one name ask which one, and are never
combined or chosen by the nearest date. An undated report asks for each report
where more than one assignment could be meant. The answers are kept, a retry
changes nothing, and an answer made against facts that changed since writes
nothing. A parent's typed note never replaces the note she gave her homework.
"""

import hmac
import html
import json
import pathlib
import re
import secrets
import sqlite3
from datetime import date
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from blossom.app import NOTHING_SAVED, create_app
from blossom.assignment_status import statuses_for
from blossom.captures import Author
from blossom.intake import (
    ChangedSinceShown,
    Kept,
    changes_for,
    keep,
    read_text,
    spoken_day,
    spoken_report,
)
from blossom.reconciliation import SourceChannel
from blossom.routes.inbox import came_from, draft_of
from blossom.routes.note_details import choice_value
from blossom.settings import Settings
from blossom.stores.intake_decisions import INSERT_DECISION, DecisionToKeep
from blossom.stores.project_state import Assignment, AssignmentKind, ProjectStateStore
from tests.support import (
    SAME_ORIGIN,
    fixture_clock,
    fixture_settings,
    homework_from_a_note,
    store_free_page,
    store_of,
    waiting_note,
)

HER_NOTE = "Get it signed at dinner."
GUIDE_CARD = (
    "Homework for Wren\n- 09/02/2026 - Wednesday\n"
    "Health - Assigned: Course Guide Due: (Due:09/09/2026)\n"
    "Return the course guide signed by a parent after reading it.\n"
)
GUIDE_MISSING = "Assignments:\n09/14 Health - A: Homework: Course Guide Due Grade: Missing\n"
GUIDE_MISSING_LATER = "Assignments:\n09/21 Health - A: Homework: Course Guide Due Grade: Missing\n"
GUIDE_DUE_CARD = "Homework for Wren\n- 09/09/2026 - Wednesday\nHealth - Due: Course Guide Due:\n"
GUIDE_DUE_LATER = "Homework for Wren\n- 09/16/2026 - Wednesday\nHealth - Due: Course Guide Due:\n"
GUIDE_NEXT_ROUND = (
    "Homework for Wren\n- 09/21/2026 - Monday\n"
    "Health - Assigned: Course Guide Due: (Due:09/30/2026)\n"
)
LAB_LOG = "Lab Log"
DIFFERENT = "different"
"""The answer that the row is different homework with the same title, as the page sends it."""


def settings_in(tmp_path: pathlib.Path, today: str = "2026-09-03") -> Settings:
    return fixture_settings(
        BLOSSOM_TODAY=today,
        BLOSSOM_FIXTURE_PATH="",
        BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
        BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
        BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
    )


def client_in(tmp_path: pathlib.Path, today: str = "2026-09-03") -> TestClient:
    return TestClient(
        create_app(settings_in(tmp_path, today)), follow_redirects=False, headers=SAME_ORIGIN
    )


def review_form(page: str) -> dict[str, str]:
    """The review form as a browser sends it back untouched: hidden fields, each select's
    chosen option, each ticked box, and the text."""
    fields = {
        name: html.unescape(value)
        for name, value in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page)
    }
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]+)" selected>', body)
        assert chosen is not None, name
        fields[name] = chosen.group(1)
    for name in re.findall(r'<input type="checkbox" name="([^"]+)" value="1" checked>', page):
        fields[name] = "1"
    text = re.search(r'<textarea name="text" hidden>(.*?)</textarea>', page, re.S)
    if text is not None:
        fields["text"] = html.unescape(text.group(1))
    return fields


def question(page: str, key: int) -> str:
    """The identity question on one card, or empty when the card asks none."""
    found = re.search(
        rf'<fieldset class="choice identity" id="identity-question-{key}"[^>]*>(.*?)</fieldset>',
        page,
        re.S,
    )
    return "" if found is None else found.group(1)


def choices(page: str, key: int) -> list[str]:
    """What the identity question on one card offers, in order: the ids of the homework
    it lists, then Different."""
    values = re.findall(rf'name="identity-{key}" value="([^"]+)"', question(page, key))
    return [value if value == DIFFERENT else value.removeprefix("same:") for value in values]


def kept_tables(client: TestClient) -> list[str]:
    """The tables a save writes, of those the file has."""
    have = {
        name
        for (name,) in store_of(client)._connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    wanted = (
        "assignments",
        "date_claims",
        "status_reports",
        "school_instructions",
        "intake_decisions",
    )
    return [name for name in wanted if name in have]


def tables(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    connection = store_of(client)._connection
    return {
        name: connection.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall()  # noqa: S608
        for name in kept_tables(client)
    }


def decisions(client: TestClient) -> list[tuple[object, ...]]:
    if "intake_decisions" not in kept_tables(client):
        return []
    return (
        store_of(client)
        ._connection.execute(
            "SELECT kind, course, title, due_date, lands_on, creation FROM intake_decisions "
            "ORDER BY sequence"
        )
        .fetchall()
    )


def read(client: TestClient, text: str) -> str:
    page = client.post("/parent/inbox/read", data={"text": text})
    assert page.status_code == 200, page.text
    return page.text


def hers(client: TestClient, due: date | None = date(2026, 9, 9)) -> str:
    return homework_from_a_note(
        store_of(client), course="Health", title="Course Guide Due", due_date=due, note=HER_NOTE
    )


def school_rows(client: TestClient, *dues: date | None) -> list[str]:
    """Lab Log assignments on record from the school, one for each due date."""
    names = [f"assignment-lab-log-{place}" for place in range(len(dues))]
    store_of(client).put_on_record(
        [
            Assignment(
                assignment_id=name,
                course="Science",
                title=LAB_LOG,
                due_date=due,
                dependencies=[],
                reported_submission_status="unknown",
                kind=AssignmentKind.HOMEWORK,
                origins={"record": SourceChannel.LMS},
            )
            for name, due in zip(names, dues, strict=True)
        ],
        {},
    )
    return names


GUIDE_COPY = "assignment-health-guide-copy"


def copy_of_the_guide(due: date) -> Assignment:
    """Another assignment of the guide's class and title, from the school."""
    return Assignment(
        assignment_id=GUIDE_COPY,
        course="Health",
        title="Course Guide Due",
        due_date=due,
        dependencies=[],
        reported_submission_status="unknown",
        kind=AssignmentKind.HOMEWORK,
        origins={"record": SourceChannel.LMS},
    )


def lab_card(due: str) -> str:
    return f"Homework for Wren\n- 09/28/2026 - Monday\nScience - Assigned: {LAB_LOG}: (Due:{due})\n"


LAB_MISSING = f"Assignments:\n09/30 Science - A: Homework: {LAB_LOG} Grade: Missing\n"


# ------------------------------------------------------------------ her homework asks first


def test_a_row_about_her_homework_asks_same_or_different_and_writes_nothing_unanswered(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        before = tables(client)
        unanswered = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)

    asked = question(page, 0)
    assert choices(page, 0) == [mine, DIFFERENT]
    assert "Is this the same homework?" in asked
    assert "This has the class and title of homework from her note." in html.unescape(page)
    assert "The school's dates, reports, and instructions go to her assignment." in html.unescape(
        asked
    )
    assert "The school's is saved as its own assignment." in html.unescape(asked)
    assert HER_NOTE in html.unescape(asked)
    assert "About homework she added from a note" not in page
    assert unanswered.status_code == 200
    assert choices(unanswered.text, 0) == [mine, DIFFERENT]
    assert after == before


def test_an_undated_report_about_her_homework_alone_asks_first(tmp_path: pathlib.Path) -> None:
    """A Missing email names her homework and nothing else of that name. One candidate does
    not settle it: the card asks whether it is the same homework, and nothing is written
    until a parent says."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_MISSING)
        before = tables(client)
        unanswered = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)

    assert choices(page, 0) == [mine, DIFFERENT]
    assert "Is this the same homework?" in question(page, 0)
    assert unanswered.status_code == 200
    assert after == before


def test_same_homework_puts_the_school_facts_on_hers_and_a_later_report_needs_no_question(
    tmp_path: pathlib.Path,
) -> None:
    """Same settles identity only: her due date and note stay, the school's date is a claim
    beside hers, its instruction is kept as the school's, and after a restart a Missing
    email lands on hers without a question, dated by the day it was pasted."""
    with client_in(tmp_path) as client:
        mine = hers(client, due=date(2026, 9, 10))
        page = read(client, GUIDE_CARD)
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        store = store_of(client)
        row = store.one_assignment(mine)
        kept = store.school_instruction_readings([mine]).readable[mine]
        claims = [claim.asserted_value for claim in store.deadline_records(mine)]
        again = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        first = decisions(client)
        rows = [item.assignment_id for item in store.all_assignments()]
    with client_in(tmp_path, today="2026-09-15") as client:
        later = read(client, GUIDE_MISSING)
        landed = client.post("/parent/inbox/keep", data=review_form(later))
        store = store_of(client)
        reports = store.status_reports(mine)
        after = store.one_assignment(mine)

    assert saved.status_code == 303
    assert again.status_code == 303
    assert rows == [mine]
    assert row is not None
    assert row.due_date == date(2026, 9, 10)
    assert row.note == HER_NOTE
    assert row.note_by == "student"
    assert kept.texts == ("Return the course guide signed by a parent after reading it.",)
    assert "2026-09-09" in claims
    assert first == [("same", "Health", "Course Guide Due", "2026-09-09", mine, None)]
    assert question(later, 0) == ""
    assert landed.status_code == 303
    assert [(item.status, item.source_date_text) for item in reports] == [("missing", "09/14")]
    assert reports[0].reported_on == date(2026, 9, 15)
    assert after is not None
    assert after.due_date == date(2026, 9, 10)


def test_different_homework_is_its_own_and_each_later_report_asks_which(
    tmp_path: pathlib.Path,
) -> None:
    """Different makes the school's own assignment, named by the token its review page made.
    A later Missing email then could mean either, so it asks which, showing the email's date
    as unexplained, and the answer places that report only. The same email pasted again
    lands where it was placed; the next day's report asks again, and its answer is kept as
    an answer of its own."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        form = review_form(page)
        token = form["creation-0"]
        saved = client.post("/parent/inbox/keep", data={**form, "identity-0": DIFFERENT})
        theirs = f"assignment-{token}"
        rows = sorted(item.assignment_id for item in store_of(client).all_assignments())
        report_page = read(client, GUIDE_MISSING)
        placed = client.post(
            "/parent/inbox/keep",
            data={**review_form(report_page), "identity-0": choice_value(theirs)},
        )
        replayed = client.post(
            "/parent/inbox/keep",
            data={**review_form(report_page), "identity-0": choice_value(theirs)},
        )
        repeated = read(client, GUIDE_MISSING)
        recorded = decisions(client)
        their_reports = store_of(client).status_reports(theirs)
        her_reports = store_of(client).status_reports(mine)
    with client_in(tmp_path, today="2026-09-22") as client:
        next_page = read(client, GUIDE_MISSING_LATER)
        next_placed = client.post(
            "/parent/inbox/keep",
            data={**review_form(next_page), "identity-0": choice_value(theirs)},
        )
        recorded_later = decisions(client)

    assert re.fullmatch(r"[0-9a-f]{32}", token)
    assert saved.status_code == 303
    assert rows == sorted([mine, theirs])
    assert sorted(choices(report_page, 0)) == sorted([mine, theirs, DIFFERENT])
    assert "Which homework is this report about?" in question(report_page, 0)
    assert "The email writes 09/14 beside it, which it does not explain." in html.unescape(
        report_page
    )
    assert placed.status_code == 303
    assert replayed.status_code == 303
    assert replayed.headers["location"].startswith("/parent?added=0&updated=0&unchanged=1")
    assert [report.source_date_text for report in their_reports] == ["09/14"]
    assert her_reports == []
    assert question(repeated, 0) == ""
    assert sorted(choices(next_page, 0)) == sorted([mine, theirs, DIFFERENT])
    assert next_placed.status_code == 303
    assert [kind for kind, *_ in recorded_later] == ["different", "report_placed", "report_placed"]
    assert [(kind, lands_on) for kind, _, _, _, lands_on, _ in recorded] == [
        ("different", theirs),
        ("report_placed", theirs),
    ]
    assert recorded[0][5] == token


def different_from_hers(client: TestClient, due: date) -> tuple[str, str]:
    """Her homework, due ``due``, and the school's own, made by answering Different."""
    mine = hers(client, due=due)
    page = read(client, GUIDE_CARD)
    form = review_form(page)
    saved = client.post("/parent/inbox/keep", data={**form, "identity-0": DIFFERENT})
    assert saved.status_code == 303
    return mine, f"assignment-{form['creation-0']}"


def claims_on(client: TestClient, *names: str) -> list[int]:
    return [len(store_of(client).deadline_records(name)) for name in names]


def test_after_different_a_card_of_that_date_lands_on_the_schools_without_a_question(
    tmp_path: pathlib.Path,
) -> None:
    """Both are due that day, and the answer that the school's row was different homework
    showed hers: a later card of that date lands on the school's own."""
    with client_in(tmp_path) as client:
        mine, theirs = different_from_hers(client, date(2026, 9, 9))
        before = claims_on(client, mine, theirs)
        due_card = read(client, GUIDE_DUE_CARD)
        saved = client.post("/parent/inbox/keep", data=review_form(due_card))
        after = claims_on(client, mine, theirs)

    assert question(due_card, 0) == ""
    assert saved.status_code == 303
    assert after == [before[0], before[1] + 1]


def test_after_different_a_card_of_her_date_lands_on_hers_without_a_question(
    tmp_path: pathlib.Path,
) -> None:
    """Different settles her homework as well: a later card due on her date, which only hers
    has, lands there by that date, as it would for any two under one name."""
    with client_in(tmp_path) as client:
        mine, theirs = different_from_hers(client, date(2026, 9, 16))
        before = claims_on(client, mine, theirs)
        due_card = read(client, GUIDE_DUE_LATER)
        saved = client.post("/parent/inbox/keep", data=review_form(due_card))
        after = claims_on(client, mine, theirs)

    assert question(due_card, 0) == ""
    assert saved.status_code == 303
    assert after == [before[0] + 1, before[1]]


def test_different_on_a_later_round_makes_another_assignment_of_its_own(
    tmp_path: pathlib.Path,
) -> None:
    """A card due on a date neither has asks which; Different there makes one more
    assignment, named by that card's own token, never the first answer's."""
    with client_in(tmp_path) as client:
        mine, theirs = different_from_hers(client, date(2026, 9, 9))
        page = read(client, GUIDE_NEXT_ROUND)
        form = review_form(page)
        saved = client.post("/parent/inbox/keep", data={**form, "identity-0": DIFFERENT})
        rows = sorted(item.assignment_id for item in store_of(client).all_assignments())

    assert sorted(choices(page, 0)) == sorted([mine, theirs, DIFFERENT])
    assert saved.status_code == 303
    assert form["creation-0"] != theirs.removeprefix("assignment-")
    assert rows == sorted([mine, theirs, f"assignment-{form['creation-0']}"])


def test_the_same_text_pasted_again_after_more_homework_arrived_lands_where_it_was_saved(
    tmp_path: pathlib.Path,
) -> None:
    """Same was answered, then another assignment of that name and date arrived. The same
    text pasted again holds nothing new: it lands on hers, where it was saved, and asks
    nothing."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        again = read(client, GUIDE_CARD)
        before = tables(client)
        saved = client.post("/parent/inbox/keep", data=review_form(again))
        after = tables(client)

    assert question(again, 0) == ""
    assert saved.status_code == 303
    assert saved.headers["location"].startswith("/parent?added=0&updated=0&unchanged=1")
    assert after == before


def test_text_saved_before_lands_where_it_was_saved_without_a_question(
    tmp_path: pathlib.Path,
) -> None:
    """The school's row was saved before her note became homework under the same name. The
    same text pasted again holds nothing new, so it lands where it was saved: no question is
    reopened by a repeat."""
    with client_in(tmp_path) as client:
        first = read(client, GUIDE_CARD)
        client.post("/parent/inbox/keep", data=review_form(first))
        homework_from_a_note(
            store_of(client), course="Health", title="Course Guide Due", choice="separate"
        )
        again = read(client, GUIDE_CARD)
        before = tables(client)
        saved = client.post("/parent/inbox/keep", data=review_form(again))
        after = tables(client)

    assert question(again, 0) == ""
    assert saved.status_code == 303
    assert saved.headers["location"].startswith("/parent?added=0&updated=0&unchanged=1")
    assert after == before


GUIDE_INSTRUCTION = "Return the course guide signed by a parent after reading it."
GUIDE_CHANGED = GUIDE_CARD.replace(GUIDE_INSTRUCTION, "Bring only the blue copy.")


def instruction_texts(client: TestClient, name: str) -> tuple[str, ...]:
    kept = store_of(client).school_instruction_readings([name]).readable
    return () if name not in kept else tuple(item.text for item in kept[name].kept)


@pytest.mark.parametrize("arrives", ["before-the-review", "before-the-save"])
def test_saved_text_with_a_new_instruction_asks_which_once_another_shares_the_date(
    tmp_path: pathlib.Path, arrives: str
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        if arrives == "before-the-review":
            store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        page = read(client, GUIDE_CHANGED)
        form = review_form(page)
        if arrives == "before-the-save":
            form[box_for(page, 0, "Bring only the blue copy.")] = "1"
            store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        before = tables(client)
        unanswered = client.post("/parent/inbox/keep", data=form)
        after = tables(client)
        saved = client.post(
            "/parent/inbox/keep",
            data={**review_form(unanswered.text), "identity-0": choice_value(GUIDE_COPY)},
        )
        on_the_copy = instruction_texts(client, GUIDE_COPY)
        on_hers = instruction_texts(client, mine)

    assert unanswered.status_code == (200 if arrives == "before-the-review" else 409)
    assert after == before
    assert sorted(choices(unanswered.text, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])
    assert saved.status_code == 303
    assert on_the_copy == ("Bring only the blue copy.",)
    assert on_hers == (GUIDE_INSTRUCTION,)


@pytest.mark.parametrize(
    "typed",
    [{"note": "New words."}, {"kind": "TASK"}, {"assigned_on": "2026-09-14"}],
    ids=["note", "type", "assigned"],
)
def test_an_entry_saved_before_that_changes_a_field_asks_which_once_another_shares_the_date(
    tmp_path: pathlib.Path, typed: dict[str, str]
) -> None:
    with client_in(tmp_path) as client:
        made = client.post("/parent/inbox/enter", data=art_entry("Old words."))
        client.post("/parent/inbox/keep", data=review_form(made.text))
        store = store_of(client)
        (first,) = store.all_assignments()
        twin = first.model_copy(
            update={
                "assignment_id": "assignment-art-sketchbook-school",
                "note": None,
                "origins": {"record": SourceChannel.LMS},
            }
        )
        store.put_on_record([twin], {})
        changed = client.post("/parent/inbox/enter", data={**art_entry("Old words."), **typed})
        repeated = client.post("/parent/inbox/enter", data=art_entry("Old words."))

    assert sorted(choices(changed.text, 0)) == sorted(
        [first.assignment_id, twin.assignment_id, DIFFERENT]
    )
    assert question(repeated.text, 0) == ""


def test_an_entry_with_no_dates_about_her_homework_asks_same_or_different(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        shown = client.post("/parent/inbox/enter", data=entry(due_date=""))

    assert choices(shown.text, 0) == [mine, DIFFERENT]


def undated_lab_entry(**fields: str) -> dict[str, str]:
    """A parent's entry with no dates that two Lab Log assignments could mean."""
    return {
        **entry(course="Science", title=LAB_LOG, due_date="", note="Bring the lab book."),
        **fields,
    }


def test_an_entry_with_no_dates_asks_which_homework_and_the_same_entry_again_saves_nothing(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        early, _ = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        shown = client.post("/parent/inbox/enter", data=undated_lab_entry())
        form = {**review_form(shown.text), "identity-0": choice_value(early)}
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        fresh = client.post("/parent/inbox/enter", data=undated_lab_entry())
        resaved = client.post("/parent/inbox/keep", data=review_form(fresh.text))
        after_resaved = tables(client)
        recorded = decisions(client)
        (note,) = [
            row.note for row in store_of(client).all_assignments() if row.assignment_id == early
        ]

    said = html.unescape(shown.text)
    assert "Say which homework this is before anything of it is saved." in said
    assert "this report" not in said
    assert saved.status_code == 303
    assert again.status_code == 303
    assert after_again == after_saved
    assert question(fresh.text, 0) == ""
    assert resaved.status_code == 303
    assert after_resaved == after_saved
    assert [(kind, lands_on) for kind, _, _, _, lands_on, _ in recorded] == [("which", early)]
    assert note == "Bring the lab book."


@pytest.mark.parametrize("later", ["another-note", "a-third-arrives", "a-missing-line"])
def test_an_answer_about_an_entry_with_no_dates_places_only_that_entry_unchanged(
    tmp_path: pathlib.Path, later: str
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        shown = client.post("/parent/inbox/enter", data=undated_lab_entry())
        client.post(
            "/parent/inbox/keep",
            data={**review_form(shown.text), "identity-0": choice_value(early)},
        )
        if later == "another-note":
            page = client.post(
                "/parent/inbox/enter", data=undated_lab_entry(note="Bring graph paper too.")
            ).text
        elif later == "a-third-arrives":
            third = copy_of_the_guide(date(2026, 10, 22)).model_copy(
                update={
                    "assignment_id": "assignment-lab-log-third",
                    "course": "Science",
                    "title": LAB_LOG,
                }
            )
            store_of(client).put_on_record([third], {})
            page = client.post("/parent/inbox/enter", data=undated_lab_entry()).text
        else:
            page = read(client, LAB_MISSING)

    assert {early, late, DIFFERENT} <= set(choices(page, 0))


def test_a_type_changed_on_saved_text_asks_which_once_another_shares_the_date(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        page = read(client, GUIDE_CARD + chr(10) + lab_card("10/15/2026"))
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data={**review_form(page), "kind-0": "TASK"})
        after = tables(client)
        repeated = client.post("/parent/inbox/keep", data=review_form(read(client, GUIDE_CARD)))
        row = store_of(client).one_assignment(mine)

    assert question(page, 0) == ""
    assert refused.status_code == 409
    assert after == before
    assert sorted(choices(refused.text, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])
    assert repeated.status_code == 303
    assert row is not None
    assert row.kind is AssignmentKind.HOMEWORK


def test_her_homework_kept_apart_when_her_note_was_added_is_not_asked_about_again(
    tmp_path: pathlib.Path,
) -> None:
    """Her note was kept apart from the school's assignment when it was added to homework.
    A later card about the school's assignment lands there without asking whether hers is
    the same."""
    with client_in(tmp_path) as client:
        first = read(client, GUIDE_CARD)
        client.post("/parent/inbox/keep", data=review_form(first))
        (theirs,) = [item.assignment_id for item in store_of(client).all_assignments()]
        homework_from_a_note(
            store_of(client), course="Health", title="Course Guide Due", choice="separate"
        )
        due_card = read(client, GUIDE_DUE_CARD)
        saved = client.post("/parent/inbox/keep", data=review_form(due_card))
        claims = store_of(client).deadline_records(theirs)

    assert question(due_card, 0) == ""
    assert saved.status_code == 303
    assert len(claims) == 2


def test_an_answer_that_never_showed_a_homework_now_due_that_day_asks_again(
    tmp_path: pathlib.Path,
) -> None:
    """Same was answered while hers was the only homework due that day. Another assignment
    of that name and date has arrived since, which the answer never showed, so a new card
    for that date asks which. That answer is the latest and showed both, so an entry for
    that date lands where it said."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        due_card = read(client, GUIDE_DUE_CARD)
        answered = client.post(
            "/parent/inbox/keep",
            data={**review_form(due_card), "identity-0": choice_value(GUIDE_COPY)},
        )
        typed = client.post("/parent/inbox/enter", data=entry())
        saved = client.post("/parent/inbox/keep", data=review_form(typed.text))
        claims = [claim.channel for claim in store_of(client).deadline_records(GUIDE_COPY)]

    assert sorted(choices(due_card, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])
    assert answered.status_code == 303
    assert question(typed.text, 0) == ""
    assert saved.status_code == 303
    assert SourceChannel.PARENT_ENTRY in claims


# ------------------------------------------------------------------ several under one name


@pytest.mark.parametrize(
    ("dues", "text"),
    [
        ((date(2026, 10, 1), date(2026, 10, 8)), LAB_MISSING),
        ((date(2026, 10, 1), date(2026, 10, 8)), lab_card("10/15/2026")),
        ((date(2026, 10, 1), date(2026, 10, 1)), lab_card("10/01/2026")),
    ],
    ids=["undated-report", "a-date-matching-neither", "two-share-the-date"],
)
def test_two_known_homework_under_one_name_ask_which_and_are_never_combined(
    tmp_path: pathlib.Path, dues: tuple[date, date], text: str
) -> None:
    with client_in(tmp_path) as client:
        names = school_rows(client, *dues)
        page = read(client, text)
        before = tables(client)
        unanswered = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)

    assert sorted(choices(page, 0)) == sorted([*names, DIFFERENT])
    assert unanswered.status_code == 200
    assert after == before


def test_homework_whose_id_is_the_word_for_different_is_chosen_as_itself(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        store = store_of(client)
        (later,) = school_rows(client, date(2026, 10, 8))
        store.put_on_record(
            [
                Assignment(
                    assignment_id=DIFFERENT,
                    course="Science",
                    title=LAB_LOG,
                    due_date=date(2026, 10, 1),
                    dependencies=[],
                    reported_submission_status="unknown",
                    kind=AssignmentKind.HOMEWORK,
                    origins={"record": SourceChannel.LMS},
                )
            ],
            {},
        )
        page = read(client, lab_card("10/15/2026"))
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(DIFFERENT)}
        )
        rows = sorted(item.assignment_id for item in store.all_assignments())
        recorded = decisions(client)

    assert sorted(choices(page, 0)) == sorted([DIFFERENT, later, DIFFERENT])
    assert saved.status_code == 303
    assert rows == sorted([DIFFERENT, later])
    assert [(kind, lands_on) for kind, _, _, _, lands_on, _ in recorded] == [("which", DIFFERENT)]


def test_a_second_missing_report_with_another_date_asks_which_again(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        first = read(client, LAB_MISSING)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(early)}
        )
        repeated = read(client, LAB_MISSING)
        another = read(client, LAB_MISSING.replace("09/30", "10/02"))

    assert question(repeated, 0) == ""
    assert sorted(choices(another, 0)) == sorted([early, late, DIFFERENT])


def test_a_missing_line_saved_while_one_homework_had_its_name_is_not_asked_about_again(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        (early,) = school_rows(client, date(2026, 10, 1))
        first = read(client, LAB_MISSING)
        saved = client.post("/parent/inbox/keep", data=review_form(first))
        later = copy_of_the_guide(date(2026, 10, 8)).model_copy(
            update={
                "assignment_id": "assignment-lab-log-later",
                "course": "Science",
                "title": LAB_LOG,
            }
        )
        store_of(client).put_on_record([later], {})
        repeated = read(client, LAB_MISSING)
        another = read(client, LAB_MISSING.replace("09/30", "10/02"))

    assert question(first, 0) == ""
    assert saved.status_code == 303
    assert question(repeated, 0) == ""
    assert sorted(choices(another, 0)) == sorted([early, later.assignment_id, DIFFERENT])


SECOND_MISSING = LAB_MISSING.replace("09/30", "10/02")


@pytest.mark.parametrize("placed", ["on-the-same-homework", "on-other-homework", "a-third-arrives"])
def test_a_second_missing_line_placed_and_sent_again_writes_nothing_more(
    tmp_path: pathlib.Path, placed: str
) -> None:
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        first = read(client, LAB_MISSING)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(early)}
        )
        text = SECOND_MISSING + "10/02 Math - A: Homework: Worksheet Grade: Missing\n"
        page = read(client, text)
        target = late if placed == "on-other-homework" else early
        form = {**review_form(page), "identity-0": choice_value(target)}
        if placed == "a-third-arrives":
            third = copy_of_the_guide(date(2026, 10, 22)).model_copy(
                update={
                    "assignment_id": "assignment-lab-log-third",
                    "course": "Science",
                    "title": LAB_LOG,
                }
            )
            store_of(client).put_on_record([third], {})
        before = tables(client)
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        fresh = read(client, SECOND_MISSING)
        recorded = decisions(client)

    assert sorted(choices(page, 0)) == sorted([early, late, DIFFERENT])
    if placed == "a-third-arrives":
        assert saved.status_code == 409
        assert after_saved == before
        return
    assert saved.status_code == 303
    assert again.status_code == 303
    assert after_again == after_saved
    assert question(fresh, 0) == ""
    assert [(kind, lands_on) for kind, _, _, _, lands_on, _ in recorded] == [
        ("report_placed", early),
        ("report_placed", target),
    ]


TWO_EMAILS = (
    "Date: Wed, Sep 30, 2026 12:00\n"
    + LAB_MISSING
    + "Date: Fri, Oct 2, 2026 12:00\n"
    + SECOND_MISSING
)
ONE_DAY = LAB_MISSING + SECOND_MISSING
"""The two lines with no date line: both reported the day they're pasted."""


def placed_reports(client: TestClient) -> list[str | None]:
    """The source date line of each report an answer placed, in order."""
    return [
        json.loads(report)["source_date_text"]
        for (report,) in store_of(client)._connection.execute(
            "SELECT report FROM intake_decisions WHERE report IS NOT NULL ORDER BY sequence"
        )
    ]


@pytest.mark.parametrize("apart", [True, False], ids=["on-each", "both-on-one"])
@pytest.mark.parametrize("text", [TWO_EMAILS, ONE_DAY], ids=["dated-emails", "one-day"])
def test_two_missing_lines_in_one_paste_are_each_placed_where_the_parent_says(
    tmp_path: pathlib.Path, text: str, apart: bool
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, text)
        second = late if apart else early
        form = {
            **review_form(page),
            "identity-0": choice_value(early),
            "identity-1": choice_value(second),
        }
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        fresh = read(client, text)
        resaved = client.post("/parent/inbox/keep", data=review_form(fresh))
        after_resaved = tables(client)
        on_early = [said.source_date_text for said in store_of(client).status_reports(early)]
        on_late = [said.source_date_text for said in store_of(client).status_reports(late)]
        recorded = decisions(client)
        evidence = placed_reports(client)

    assert sorted(choices(page, 0)) == sorted([early, late, DIFFERENT])
    assert sorted(choices(page, 1)) == sorted([early, late, DIFFERENT])
    assert saved.status_code == 303
    assert again.status_code == 303
    assert after_again == after_saved
    assert question(fresh, 0) == ""
    assert question(fresh, 1) == ""
    assert fresh.count('<article class="assignment reading-') == (2 if apart else 1)
    assert resaved.status_code == 303
    assert after_resaved == after_saved
    assert [(kind, lands_on) for kind, _, _, _, lands_on, _ in recorded] == [
        ("report_placed", early),
        ("report_placed", second),
    ]
    assert evidence == ["09/30", "10/02"]
    if apart:
        assert (on_early, on_late) == (["09/30"], ["10/02"])
    else:
        assert (on_early, on_late) == (["09/30", "10/02"], [])


def test_a_placed_line_a_file_from_before_kept_no_report_of_is_not_asked_about_again(
    tmp_path: pathlib.Path,
) -> None:
    """An index that held one report a day kept only the first line; the answer still stands."""
    with client_in(tmp_path, "2026-10-05") as client:
        early, _ = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, ONE_DAY)
        client.post(
            "/parent/inbox/keep",
            data={
                **review_form(page),
                "identity-0": choice_value(early),
                "identity-1": choice_value(early),
            },
        )
        connection = store_of(client)._connection
        connection.execute("DELETE FROM status_reports WHERE source_date_text = '10/02'")
        connection.commit()
        fresh = read(client, SECOND_MISSING)
        resaved = client.post("/parent/inbox/keep", data=review_form(fresh))
        on_early = [said.source_date_text for said in store_of(client).status_reports(early)]

    assert question(fresh, 0) == ""
    assert resaved.status_code == 303
    assert on_early == ["09/30", "10/02"]


def test_a_missing_line_unanswered_or_answered_against_old_facts_saves_nothing(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, TWO_EMAILS)
        one = {**review_form(page), "identity-0": choice_value(early)}
        before = tables(client)
        unanswered = client.post("/parent/inbox/keep", data=one)
        after_unanswered = tables(client)
        third = copy_of_the_guide(date(2026, 10, 22)).model_copy(
            update={
                "assignment_id": "assignment-lab-log-third",
                "course": "Science",
                "title": LAB_LOG,
            }
        )
        store_of(client).put_on_record([third], {})
        before_stale = tables(client)
        stale = client.post("/parent/inbox/keep", data={**one, "identity-1": choice_value(late)})
        after_stale = tables(client)

    assert unanswered.status_code == 200
    assert sorted(choices(unanswered.text, 1)) == sorted([early, late, DIFFERENT])
    assert after_unanswered == before
    assert stale.status_code == 409
    assert after_stale == before_stale


@pytest.mark.parametrize("saved", [0, 1], ids=["new-homework", "one-on-record"])
def test_missing_lines_that_can_mean_only_one_homework_show_on_one_card(
    tmp_path: pathlib.Path, saved: int
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        school_rows(client, *[date(2026, 10, 1)] * saved)
        page = read(client, TWO_EMAILS)
        kept = client.post("/parent/inbox/keep", data=review_form(page))
        rows = [row for row in store_of(client).all_assignments() if row.title == LAB_LOG]
        reports = store_of(client).status_reports(rows[0].assignment_id)

    shown = html.unescape(page)
    assert page.count('<article class="assignment reading-') == 1
    assert question(page, 0) == ""
    assert "folded into" not in shown
    assert "The email writes 09/30 beside it" in shown
    assert "The email writes 10/02 beside it" in shown
    assert kept.status_code == 303
    assert len(rows) == 1
    assert [said.source_date_text for said in reports] == ["09/30", "10/02"]


ONE_EMAIL = "Date: Mon, Oct 5, 2026 12:00\n" + LAB_MISSING + SECOND_MISSING.split("\n", 1)[1]
"""Both lines under one date line: one day, two dates beside the work."""
LAB_CARD = lab_card("10/01/2026")


@pytest.mark.parametrize(
    "text",
    [ONE_DAY, ONE_EMAIL, LAB_MISSING + LAB_MISSING, LAB_CARD + "\n" + ONE_DAY, ONE_DAY + LAB_CARD],
    ids=["no-date-line", "one-email", "one-line-twice", "card-then-lines", "lines-then-card"],
)
@pytest.mark.parametrize("landing", ["one-homework", "a-new-row", "her-homework"])
def test_every_missing_line_a_card_shows_is_kept_on_the_homework_it_lands_on(
    tmp_path: pathlib.Path, text: str, landing: str
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        store = store_of(client)
        if landing == "one-homework":
            school_rows(client, date(2026, 10, 1))
        elif landing == "her-homework":
            homework_from_a_note(
                store, course="Science", title=LAB_LOG, due_date=date(2026, 10, 1), note=HER_NOTE
            )
        page = read(client, text)
        form = review_form(page)
        asked = set(re.findall(r'name="identity-(\d+)" value="(same:[^"]+)"', page))
        form.update({f"identity-{key}": value for key, value in asked})
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        resaved = client.post("/parent/inbox/keep", data=review_form(read(client, text)))
        after_resaved = tables(client)
        (row,) = [item.assignment_id for item in store.all_assignments() if item.title == LAB_LOG]
        kept = [said.source_date_text for said in store.status_reports(row)]

    assert bool(asked) is (landing == "her-homework")
    assert "The email writes 09/30 beside it" in html.unescape(page)
    assert (saved.status_code, again.status_code, resaved.status_code) == (303, 303, 303)
    assert kept == (["09/30"] if text == LAB_MISSING + LAB_MISSING else ["09/30", "10/02"])
    assert after_again == after_saved
    assert after_resaved == after_saved


@pytest.mark.parametrize("later", [SECOND_MISSING, ONE_DAY], ids=["the-other-line", "both-lines"])
def test_a_missing_line_pasted_later_the_same_day_is_kept_beside_the_first(
    tmp_path: pathlib.Path, later: str
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        (row,) = school_rows(client, date(2026, 10, 1))
        first = client.post("/parent/inbox/keep", data=review_form(read(client, LAB_MISSING)))
        page = read(client, later)
        saved = client.post("/parent/inbox/keep", data=review_form(page))
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=review_form(page))
        resaved = client.post("/parent/inbox/keep", data=review_form(read(client, later)))
        after_resaved = tables(client)
        kept = [said.source_date_text for said in store_of(client).status_reports(row)]
        status = statuses_for(store_of(client), [row])[row]
        (recorded,) = [
            item.reported_submission_status for item in store_of(client).all_assignments()
        ]

    assert "The email writes 10/02 beside it" in html.unescape(page)
    assert (first.status_code, saved.status_code) == (303, 303)
    assert (again.status_code, resaved.status_code) == (303, 303)
    assert kept == ["09/30", "10/02"]
    assert after_resaved == after_saved
    assert [spoken_report(said) for said in status.school_history] == [
        f"From the school email, pasted {spoken_day(date(2026, 10, 5))}. The email writes {beside}"
        " beside it, which it does not explain."
        for beside in ("09/30", "10/02")
    ]
    assert [(said.status, said.source_date_text) for said in status.school_statements] == [
        ("missing", "10/02")
    ]
    assert recorded == "missing"


@pytest.mark.parametrize(
    "line", [LAB_MISSING, SECOND_MISSING, ONE_DAY], ids=["first", "second", "both"]
)
@pytest.mark.parametrize("saved", [0, 1], ids=["on-a-new-row", "on-one-homework"])
def test_lines_of_one_day_saved_without_a_question_are_known_once_more_homework_arrives(
    tmp_path: pathlib.Path, line: str, saved: int
) -> None:
    later = copy_of_the_guide(date(2026, 10, 8)).model_copy(
        update={"assignment_id": "assignment-lab-log-later", "course": "Science", "title": LAB_LOG}
    )
    with client_in(tmp_path, "2026-10-05") as client:
        school_rows(client, *[date(2026, 10, 1)] * saved)
        first = client.post("/parent/inbox/keep", data=review_form(read(client, ONE_DAY)))
        store_of(client).put_on_record([later], {})
        before = tables(client)
        page = read(client, line)
        again = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)
    with client_in(tmp_path, "2026-10-06") as client:
        next_day = read(client, SECOND_MISSING)

    assert (first.status_code, again.status_code) == (303, 303)
    assert (question(page, 0), question(page, 1)) == ("", "")
    assert after == before
    assert "Which homework is this report about?" in question(next_day, 0)


def test_the_same_missing_email_twice_in_one_paste_asks_once(tmp_path: pathlib.Path) -> None:
    once = "Date: Wed, Sep 30, 2026 12:00\n" + LAB_MISSING
    with client_in(tmp_path, "2026-10-05") as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, once + once)

    assert sorted(choices(page, 0)) == sorted([early, late, DIFFERENT])
    assert question(page, 1) == ""


HEALTH_CARD = "Wednesday 9/9/2026\nHealth\nDue: Course Guide Due:\n"
GUIDE_EMAILS = (
    "Date: Mon, Sep 14, 2026 12:00\n"
    + GUIDE_MISSING
    + "Date: Mon, Sep 21, 2026 12:00\n"
    + GUIDE_MISSING_LATER
)


def guides_due(client: TestClient, *dues: date) -> list[str]:
    """Course Guide Due assignments on record from the school, one for each due date."""
    rows = [
        copy_of_the_guide(due).model_copy(update={"assignment_id": f"assignment-guide-{place}"})
        for place, due in enumerate(dues)
    ]
    store_of(client).put_on_record(rows, {})
    return [row.assignment_id for row in rows]


def beside_the_card(card: str, emails: str, order: str) -> str:
    return card + "\n" + emails if order == "card-first" else emails + "\n" + card


@pytest.mark.parametrize(
    "emails", [GUIDE_EMAILS, GUIDE_MISSING + GUIDE_MISSING_LATER], ids=["dated-emails", "one-day"]
)
@pytest.mark.parametrize("order", ["card-first", "emails-first"])
def test_missing_lines_beside_a_dated_card_each_ask_and_are_placed_apart(
    tmp_path: pathlib.Path, order: str, emails: str
) -> None:
    card, lines = (0, (1, 2)) if order == "card-first" else (2, (0, 1))
    text = beside_the_card(HEALTH_CARD, emails, order)
    with client_in(tmp_path, "2026-09-26") as client:
        sep9, sep16 = guides_due(client, date(2026, 9, 9), date(2026, 9, 16))
        page = read(client, text)
        before = tables(client)
        unanswered = client.post("/parent/inbox/keep", data=review_form(page))
        after_unanswered = tables(client)
        form = {
            **review_form(page),
            f"identity-{lines[0]}": choice_value(sep9),
            f"identity-{lines[1]}": choice_value(sep16),
        }
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        fresh = read(client, text)
        resaved = client.post("/parent/inbox/keep", data=review_form(fresh))
        after_resaved = tables(client)
        store = store_of(client)
        on9 = [said.source_date_text for said in store.status_reports(sep9)]
        on16 = [said.source_date_text for said in store.status_reports(sep16)]
        dated9 = [said.asserted_value for said in store.deadline_records(sep9)]
        dated16 = [said.asserted_value for said in store.deadline_records(sep16)]

    assert question(page, card) == ""
    assert sorted(choices(page, lines[0])) == sorted([sep9, sep16, DIFFERENT])
    assert sorted(choices(page, lines[1])) == sorted([sep9, sep16, DIFFERENT])
    assert unanswered.status_code == 200
    assert after_unanswered == before
    assert saved.status_code == 303
    assert (on9, on16) == (["09/14"], ["09/21"])
    assert (dated9, dated16) == (["2026-09-09"], [])
    assert again.status_code == 303
    assert after_again == after_saved
    assert [question(fresh, key) for key in range(3)] == ["", "", ""]
    assert resaved.status_code == 303
    assert after_resaved == after_saved


@pytest.mark.parametrize("header", [True, False], ids=["dated-email", "undated-email"])
@pytest.mark.parametrize("order", ["card-first", "emails-first"])
def test_one_missing_line_beside_a_dated_card_asks_and_the_card_keeps_its_instruction(
    tmp_path: pathlib.Path, order: str, header: bool
) -> None:
    card, line = (0, 1) if order == "card-first" else (1, 0)
    email = ("Date: Mon, Sep 14, 2026 12:00\n" if header else "") + GUIDE_MISSING
    text = beside_the_card(HEALTH_CARD + "Bring the signed guide.\n", email, order)
    with client_in(tmp_path, "2026-09-26") as client:
        sep9, sep16 = guides_due(client, date(2026, 9, 9), date(2026, 9, 16))
        page = read(client, text)
        saved = client.post(
            "/parent/inbox/keep",
            data={**review_form(page), f"identity-{line}": choice_value(sep16)},
        )
        on9 = [said.source_date_text for said in store_of(client).status_reports(sep9)]
        on16 = [said.source_date_text for said in store_of(client).status_reports(sep16)]
        guide9, guide16 = instruction_texts(client, sep9), instruction_texts(client, sep16)

    assert question(page, card) == ""
    assert sorted(choices(page, line)) == sorted([sep9, sep16, DIFFERENT])
    assert saved.status_code == 303
    assert (on9, on16) == ([], ["09/14"])
    assert (guide9, guide16) == (("Bring the signed guide.",), ())


def test_a_missing_line_beside_a_dated_card_answered_against_old_facts_saves_nothing(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path, "2026-09-26") as client:
        sep9, sep16 = guides_due(client, date(2026, 9, 9), date(2026, 9, 16))
        page = read(client, beside_the_card(HEALTH_CARD, GUIDE_EMAILS, "card-first"))
        form = {
            **review_form(page),
            "identity-1": choice_value(sep9),
            "identity-2": choice_value(sep16),
        }
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 23))], {})
        before = tables(client)
        stale = client.post("/parent/inbox/keep", data=form)
        after = tables(client)

    assert stale.status_code == 409
    assert after == before


@pytest.mark.parametrize("order", ["card-first", "emails-first"])
@pytest.mark.parametrize("saved", [0, 1], ids=["new-homework", "one-on-record"])
def test_missing_lines_that_can_mean_only_the_cards_homework_show_on_its_card(
    tmp_path: pathlib.Path, saved: int, order: str
) -> None:
    with client_in(tmp_path, "2026-09-26") as client:
        guides_due(client, *[date(2026, 9, 9)] * saved)
        page = read(client, beside_the_card(HEALTH_CARD, GUIDE_EMAILS, order))
        kept = client.post("/parent/inbox/keep", data=review_form(page))
        rows = store_of(client).all_assignments()
        reports = store_of(client).status_reports(rows[0].assignment_id)

    assert page.count('<article class="assignment reading-') == 1
    assert 'class="choice identity"' not in page
    assert "folded into" not in html.unescape(page)
    assert kept.status_code == 303
    assert [(row.due_date, row.reported_submission_status) for row in rows] == [
        (date(2026, 9, 9), "missing")
    ]
    assert [said.source_date_text for said in reports] == ["09/14", "09/21"]


def test_a_date_that_one_of_two_has_lands_there_without_a_question(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, lab_card("10/08/2026") + "Bring the log.\n")
        saved = client.post("/parent/inbox/keep", data=review_form(page))
        kept = store_of(client).school_instruction_readings([early, late]).readable

    assert question(page, 0) == ""
    assert saved.status_code == 303
    assert kept[late].texts == ("Bring the log.",)
    assert early not in kept or kept[early].texts == ()


TYPED_LAB_LOG = "assignment-lab-log-typed"


def said_of(page: str, key: int, name: str) -> str:
    """What the identity question on one card says of one homework."""
    label = question(page, key).split(f'value="{choice_value(name)}">', 1)[1]
    label = label.split("</label>", 1)[0]
    return html.unescape(label)


def test_the_question_says_where_each_homework_came_from(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        store = store_of(client)
        mine = homework_from_a_note(
            store,
            by="parent",
            channel=SourceChannel.PARENT_ENTRY,
            course="Science",
            title=LAB_LOG,
            due_date=date(2026, 10, 12),
        )
        (school,) = school_rows(client, date(2026, 10, 1))
        store.put_on_record(
            [
                Assignment(
                    assignment_id=TYPED_LAB_LOG,
                    course="Science",
                    title=LAB_LOG,
                    due_date=date(2026, 10, 8),
                    dependencies=[],
                    reported_submission_status="unknown",
                    kind=AssignmentKind.HOMEWORK,
                    origins={"record": SourceChannel.PARENT_ENTRY},
                )
            ],
            {},
        )
        page = read(client, lab_card("10/15/2026"))

    assert sorted(choices(page, 0)) == sorted([school, TYPED_LAB_LOG, mine, DIFFERENT])
    assert "From the school portal." in said_of(page, 0, school)
    assert "From the family entry." in said_of(page, 0, TYPED_LAB_LOG)
    assert "From her note." in said_of(page, 0, mine)
    assert "Saved from the school." not in html.unescape(question(page, 0))


@pytest.mark.parametrize(
    ("record", "said"),
    [
        (SourceChannel.LMS, "From the school portal."),
        (SourceChannel.EMAIL, "From the school email."),
        (SourceChannel.PARENT_ENTRY, "From the family entry."),
        (SourceChannel.STUDENT_REPORT, "From her report."),
        (None, None),
    ],
)
def test_where_a_homework_came_from_is_read_from_its_record(
    record: SourceChannel | None, said: str | None
) -> None:
    row = copy_of_the_guide(date(2026, 9, 9))
    origins = {} if record is None else {"record": record}
    assert came_from(row.model_copy(update={"origins": origins})) == said


# ------------------------------------------------------------------ an answer kept for the save


def box_for(page: str, key: int, words: str) -> str:
    """The name of the instruction box on one card whose label quotes these words."""
    for name, label in re.findall(
        rf'<input type="checkbox" name="(apply-{key}-\d+)" value="1"[^>]*> '
        r'<span><q class="authored-text">(.*?)</q>',
        page,
    ):
        if html.unescape(label) == words:
            return str(name)
    raise AssertionError(words)


def test_an_answer_that_brings_up_an_instruction_question_is_kept_for_the_save(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        first = read(client, lab_card("10/01/2026") + "Bring the log.\n")
        client.post("/parent/inbox/keep", data=review_form(first))
        page = read(client, lab_card("10/15/2026") + "Bring the log and goggles.\n")
        answered = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(early)}
        )
        form = review_form(answered.text)
        saved = client.post(
            "/parent/inbox/keep",
            data={**form, box_for(answered.text, 0, "Bring the log and goggles."): "1"},
        )
        kept = store_of(client).school_instruction_readings([early]).readable
        recorded = decisions(client)

    assert sorted(choices(page, 0)) == sorted([early, late, DIFFERENT])
    assert answered.status_code == 200
    assert question(answered.text, 0) == ""
    assert 'id="instructions-question-0"' in answered.text
    assert form["identity-0"] == choice_value(early)
    assert saved.status_code == 303
    assert kept[early].texts == ("Bring the log and goggles.",)
    assert [(kind, lands_on) for kind, _, _, _, lands_on, _ in recorded] == [("which", early)]


def test_an_answer_to_a_question_no_longer_asked_is_not_kept_for_the_save(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, lab_card("10/15/2026"))
        store = store_of(client)
        store._connection.execute(
            "UPDATE assignments SET due_date = ? WHERE assignment_id = ?", ("2026-10-15", late)
        )
        store._connection.commit()
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(early)}
        )
        form = review_form(refused.text)
        saved = client.post("/parent/inbox/keep", data=form)

    assert refused.status_code == 409
    assert question(refused.text, 0) == ""
    assert "identity-0" not in form
    assert saved.status_code == 303


def test_a_different_answer_keeps_its_token_while_another_card_still_asks(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        hers(client)
        early, _ = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, GUIDE_CARD + lab_card("10/15/2026"))
        form = review_form(page)
        returned = client.post("/parent/inbox/keep", data={**form, "identity-0": DIFFERENT})
        carried = review_form(returned.text)
        saved = client.post(
            "/parent/inbox/keep", data={**carried, "identity-1": choice_value(early)}
        )
        made = [
            item.assignment_id
            for item in store_of(client).all_assignments()
            if item.course == "Health" and "from-note" not in item.assignment_id
        ]

    assert choices(page, 0)[-1] == DIFFERENT
    assert choices(page, 1)
    assert returned.status_code == 200
    assert question(returned.text, 0) == ""
    assert carried["identity-0"] == DIFFERENT
    assert saved.status_code == 303
    assert made == [f"assignment-{form['creation-0']}"]


def rival_due(path: pathlib.Path, due: date) -> None:
    """Another Lab Log saved through a connection of its own."""
    other = ProjectStateStore.open(path, fixture_clock())
    try:
        other.put_on_record(
            [
                Assignment(
                    assignment_id="assignment-lab-log-rival",
                    course="Science",
                    title=LAB_LOG,
                    due_date=due,
                    dependencies=[],
                    reported_submission_status="unknown",
                    kind=AssignmentKind.HOMEWORK,
                    origins={"record": SourceChannel.LMS},
                )
            ],
            {},
        )
    finally:
        other.close()


@pytest.mark.parametrize(
    "altered", ["another-homework", "a-page-that-asked-nothing", "a-rival-during-the-save"]
)
def test_an_instruction_answer_holds_to_the_homework_its_question_asked_about(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, altered: str
) -> None:
    moved: list[dict[str, list[tuple[object, ...]]]] = []
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        first = read(client, lab_card("10/01/2026") + "Bring the log.\n")
        client.post("/parent/inbox/keep", data=review_form(first))
        second = read(client, lab_card("10/08/2026") + "Bring the log.\n")
        client.post("/parent/inbox/keep", data=review_form(second))
        page = read(client, lab_card("10/15/2026") + "Bring the log and goggles.\n")
        answered = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(early)}
        )
        form = {
            **review_form(answered.text),
            box_for(answered.text, 0, "Bring the log and goggles."): "1",
        }
        if altered == "another-homework":
            form["identity-0"] = choice_value(late)
        elif altered == "a-page-that-asked-nothing":
            form["made_with"] = review_form(page)["made_with"]
        else:

            def racing(*args: object, **kwargs: object) -> object:
                rival_due(tmp_path / "blossom.sqlite3", date(2026, 10, 15))
                moved.append(tables(client))
                return keep(*args, **kwargs)  # type: ignore[arg-type]

            monkeypatch.setattr("blossom.routes.inbox.keep", racing)
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=form)
        after = tables(client)

    assert refused.status_code == (409 if altered == "a-rival-during-the-save" else 422)
    assert after == (moved[0] if moved else before)


def test_an_earlier_answer_is_no_receipt_for_a_card_that_brings_something_new(
    tmp_path: pathlib.Path,
) -> None:
    """Same was answered for the Assigned card. The Due card asks which of two, and a third
    arrives before its save: the old answer never saved the Due card's date."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        store = store_of(client)
        store.put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        page = read(client, GUIDE_DUE_CARD)
        third = copy_of_the_guide(date(2026, 9, 9)).model_copy(
            update={"assignment_id": "assignment-health-guide-third"}
        )
        store.put_on_record([third], {})
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        after = tables(client)
        again = read(client, GUIDE_DUE_CARD)
        form = {**review_form(again), "identity-0": choice_value(mine)}
        saved = client.post("/parent/inbox/keep", data=form)
        after_save = tables(client)
        retried = client.post("/parent/inbox/keep", data=form)
        after_retry = tables(client)

    assert sorted(choices(page, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])
    assert refused.status_code == 409
    assert after == before
    assert saved.status_code == 303
    assert retried.status_code == 303
    assert after_retry == after_save


def test_the_identity_question_reads_the_same_few_statements_for_any_number_of_cards(
    tmp_path: pathlib.Path,
) -> None:
    counts: dict[int, int] = {}
    for size in (1, 20, 100):
        folder = tmp_path / str(size)
        folder.mkdir()
        with client_in(folder) as client:
            store = store_of(client)
            store.put_on_record(
                [
                    Assignment(
                        assignment_id=f"assignment-lab-{number}-{place}",
                        course="Science",
                        title=f"Lab {number}",
                        due_date=date(2026, 10, 1),
                        dependencies=[],
                        reported_submission_status="unknown",
                        kind=AssignmentKind.HOMEWORK,
                        origins={"record": SourceChannel.LMS},
                    )
                    for number in range(size)
                    for place in range(2)
                ],
                {},
            )
            cards = "".join(
                "Homework for Wren\n- 09/28/2026 - Monday\n"
                f"Science - Assigned: Lab {number}: (Due:10/01/2026)\nBring the log.\n"
                for number in range(size)
            )
            now = store.instruction_moment()
            items = read_text(cards, now=now[0], today=now[1]).items
            statements: list[str] = []
            store._connection.set_trace_callback(statements.append)
            try:
                changes = changes_for(items, store)
            finally:
                store._connection.set_trace_callback(None)
        assert [change.identity_question for change in changes] == ["which"] * size
        counts[size] = sum(1 for sql in statements if sql.lstrip().upper().startswith("SELECT"))

    assert counts[1] == counts[20] == counts[100]


def test_resolved_cards_read_the_same_few_statements_for_any_number_of_cards(
    tmp_path: pathlib.Path,
) -> None:
    counts: dict[int, int] = {}
    for size in (1, 20, 100):
        folder = tmp_path / str(size)
        folder.mkdir()
        with client_in(folder) as client:
            store = store_of(client)
            store.put_on_record(
                [
                    Assignment(
                        assignment_id=f"assignment-lab-{number}",
                        course="Science",
                        title=f"Lab {number}",
                        due_date=date(2026, 10, 1),
                        dependencies=[],
                        reported_submission_status="unknown",
                        kind=AssignmentKind.HOMEWORK,
                        origins={"record": SourceChannel.LMS},
                    )
                    for number in range(size)
                ],
                {},
            )
            cards = "".join(
                "Homework for Wren\n- 09/28/2026 - Monday\n"
                f"Science - Assigned: Lab {number}: (Due:10/01/2026)\nBring the log.\n"
                for number in range(size)
            )
            now = store.instruction_moment()
            items = read_text(cards, now=now[0], today=now[1]).items
            statements: list[str] = []
            store._connection.set_trace_callback(statements.append)
            try:
                changes = changes_for(items, store)
            finally:
                store._connection.set_trace_callback(None)
        assert [change.assignment_id for change in changes] == [
            f"assignment-lab-{number}" for number in range(size)
        ]
        counts[size] = sum(1 for sql in statements if sql.lstrip().upper().startswith("SELECT"))

    assert counts[1] == counts[20] == counts[100]


def test_a_report_on_other_homework_that_cannot_be_read_leaves_the_paste_alone(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        early, _ = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        store = store_of(client)
        store._connection.execute(
            "INSERT INTO status_reports (assignment_id, status, channel, reported_on, dated_by, "
            "observed_at, source_date_text) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "assignment-other",
                "missing",
                "not-a-channel",
                "2026-09-01",
                "email",
                "2026-09-01T12:00:00+00:00",
                None,
            ),
        )
        store._connection.commit()
        page = read(client, LAB_MISSING)
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(early)}
        )

    assert saved.status_code == 303


# ------------------------------------------------------------------ retries and stale forms


@pytest.mark.parametrize("answer", ["same", "different"])
def test_the_same_review_sent_again_after_a_lost_response_writes_nothing_more(
    tmp_path: pathlib.Path, answer: str
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        form = {
            **review_form(page),
            "identity-0": choice_value(mine) if answer == "same" else DIFFERENT,
        }
        first = client.post("/parent/inbox/keep", data=form)
        after_first = tables(client)
        second = client.post("/parent/inbox/keep", data=form)
        after_second = tables(client)

    assert first.status_code == 303
    assert second.status_code == 303
    assert second.headers["location"].startswith("/parent?added=0&updated=0&unchanged=1")
    assert after_second == after_first


def test_a_second_tab_answering_otherwise_after_the_first_was_saved_is_refused(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        one = read(client, GUIDE_CARD)
        two = read(client, GUIDE_CARD)
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(one), "identity-0": choice_value(mine)}
        )
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(two), "identity-0": DIFFERENT}
        )
        after = tables(client)
        recorded = decisions(client)

    assert saved.status_code == 303
    assert refused.status_code == 409
    assert after == before
    assert [kind for kind, *_ in recorded] == ["same"]
    assert f'value="{DIFFERENT}" checked' not in question(refused.text, 0)


def test_homework_arriving_between_the_review_and_the_save_puts_the_question_again(
    tmp_path: pathlib.Path,
) -> None:
    """The question listed hers alone. Another assignment of that name arrives before the
    save, so the answer was made against facts that changed: nothing is written, and the
    page asks again with both listed."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 30))], {})
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        after = tables(client)

    assert choices(page, 0) == [mine, DIFFERENT]
    assert refused.status_code == 409
    assert after == before
    assert sorted(choices(refused.text, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])


def test_a_second_tab_on_an_entry_that_adds_no_facts_is_refused_after_the_first_answer(
    tmp_path: pathlib.Path,
) -> None:
    """A typed entry with no dates names two assignments of its class and title, so it asks
    which. The answer changes no row, only the answers kept, and a second tab's other
    answer, made before it, is refused."""
    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        lab_entry = entry(course="Science", title=LAB_LOG, due_date="")
        one = client.post("/parent/inbox/enter", data=lab_entry)
        two = client.post("/parent/inbox/enter", data=lab_entry)
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(one.text), "identity-0": choice_value(early)}
        )
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(two.text), "identity-0": choice_value(late)}
        )
        after = tables(client)

    asked = html.unescape(question(one.text, 0))
    assert "Which homework is this?" in asked
    assert "This entry is saved as its own assignment." in asked
    assert saved.status_code == 303
    assert refused.status_code == 409
    assert after == before


@pytest.mark.parametrize("texts", ["two-missing-lines", "two-due-dates", "a-line-and-an-entry"])
def test_two_tabs_answering_other_questions_of_one_name_both_save(
    tmp_path: pathlib.Path, texts: str
) -> None:
    with client_in(tmp_path, "2026-10-05") as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        if texts == "two-missing-lines":
            one, two = read(client, LAB_MISSING), read(client, SECOND_MISSING)
        elif texts == "two-due-dates":
            one, two = read(client, lab_card("10/15/2026")), read(client, lab_card("10/22/2026"))
        else:
            one = read(client, LAB_MISSING)
            lab_entry = entry(course="Science", title=LAB_LOG, due_date="")
            two = client.post("/parent/inbox/enter", data=lab_entry).text
        first = client.post(
            "/parent/inbox/keep", data={**review_form(one), "identity-0": choice_value(early)}
        )
        second = client.post(
            "/parent/inbox/keep", data={**review_form(two), "identity-0": choice_value(late)}
        )
        recorded = decisions(client)

    assert sorted(choices(two, 0)) == sorted([early, late, DIFFERENT])
    assert first.status_code == 303
    assert second.status_code == 303
    assert [lands_on for _, _, _, _, lands_on, _ in recorded] == [early, late]


def test_one_missing_line_placed_from_two_tabs_is_refused_the_second_time(
    tmp_path: pathlib.Path,
) -> None:
    """The second tab changes the type too, so the first tab's save isn't this text saved."""
    with client_in(tmp_path, "2026-10-05") as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        one, two = read(client, LAB_MISSING), read(client, LAB_MISSING)
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(one), "identity-0": choice_value(early)}
        )
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep",
            data={**review_form(two), "identity-0": choice_value(late), "kind-0": "TASK"},
        )
        after = tables(client)

    assert saved.status_code == 303
    assert refused.status_code == 409
    assert after == before


def test_homework_made_from_her_note_after_the_review_is_met_inside_the_save(
    tmp_path: pathlib.Path,
) -> None:
    """The review found no homework of that class and title; her note became homework
    before the save. The save finds it inside its own transaction: nothing is written, and
    the page asks with the facts as they are now."""
    with client_in(tmp_path) as client:
        page = read(client, GUIDE_CARD)
        mine = hers(client)
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)

    assert question(page, 0) == ""
    assert refused.status_code == 409
    assert after == before
    assert choices(refused.text, 0) == [mine, DIFFERENT]


@pytest.mark.parametrize(
    ("column", "value", "shown"),
    [
        ("note", "Bring it back on Friday.", "Bring it back on Friday."),
        ("due_date", "2026-09-10", f"Due {spoken_day(date(2026, 9, 10))}"),
    ],
)
def test_her_homework_changed_after_the_question_showed_it_puts_the_question_again(
    tmp_path: pathlib.Path, column: str, value: str, shown: str
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        store = store_of(client)
        store._connection.execute(
            f"UPDATE assignments SET {column} = ? WHERE assignment_id = ?",  # noqa: S608
            (value, mine),
        )
        store._connection.commit()
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        after = tables(client)

    assert HER_NOTE in html.unescape(question(page, 0))
    assert refused.status_code == 409
    assert after == before
    assert shown in html.unescape(question(refused.text, 0))


def test_her_notes_author_changed_after_the_question_showed_it_puts_the_question_again(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        store = store_of(client)
        store._connection.execute(
            "UPDATE assignments SET origins = json_set(origins, '$.note', ?) "
            "WHERE assignment_id = ?",
            (SourceChannel.PARENT_ENTRY.value, mine),
        )
        store._connection.commit()
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        after = tables(client)

    assert HER_NOTE in html.unescape(question(page, 0))
    assert refused.status_code == 409
    assert after == before
    assert HER_NOTE not in html.unescape(question(refused.text, 0))


@pytest.mark.parametrize(
    "hidden", ["school-status", "a-parents-note-on-hers", "her-note-on-school-homework"]
)
def test_a_change_the_question_does_not_show_leaves_the_answer_standing(
    tmp_path: pathlib.Path, hidden: str
) -> None:
    with client_in(tmp_path) as client:
        store = store_of(client)
        if hidden == "a-parents-note-on-hers":
            mine = homework_from_a_note(
                store,
                by="parent",
                channel=SourceChannel.PARENT_ENTRY,
                course="Health",
                title="Course Guide Due",
                due_date=date(2026, 9, 9),
                note="A parent's words.",
            )
        else:
            mine = hers(client)
        other = copy_of_the_guide(date(2026, 9, 30)).model_copy(
            update={
                "note": "Her words on it.",
                "origins": {"record": SourceChannel.LMS, "note": SourceChannel.STUDENT_REPORT},
            }
        )
        store.put_on_record([other], {})
        page = read(client, GUIDE_CARD)
        if hidden == "school-status":
            change = ("reported_submission_status", "missing", mine)
        elif hidden == "a-parents-note-on-hers":
            change = ("note", "Newer parent words.", mine)
        else:
            change = ("note", "Her newer words on it.", GUIDE_COPY)
        column, value, name = change
        store._connection.execute(
            f"UPDATE assignments SET {column} = ? WHERE assignment_id = ?",  # noqa: S608
            (value, name),
        )
        store._connection.commit()
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )

    assert sorted(choices(page, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])
    assert saved.status_code == 303


@pytest.mark.parametrize("shown", ["title-spacing", "course-spacing", "school-source"])
def test_a_change_the_question_shows_on_other_homework_puts_it_again(
    tmp_path: pathlib.Path, shown: str
) -> None:
    with client_in(tmp_path) as client:
        store = store_of(client)
        mine = hers(client)
        store.put_on_record([copy_of_the_guide(date(2026, 9, 30))], {})
        page = read(client, GUIDE_CARD)
        if shown == "title-spacing":
            store._connection.execute(
                "UPDATE assignments SET title = ? WHERE assignment_id = ?",
                ("Course Guide  Due", GUIDE_COPY),
            )
        elif shown == "course-spacing":
            store._connection.execute(
                "UPDATE assignments SET course = ? WHERE assignment_id = ?",
                ("Health ", GUIDE_COPY),
            )
        else:
            store._connection.execute(
                "UPDATE assignments SET origins = json_set(origins, '$.record', ?) "
                "WHERE assignment_id = ?",
                (SourceChannel.EMAIL.value, GUIDE_COPY),
            )
        store._connection.commit()
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        after = tables(client)

    assert refused.status_code == 409
    assert after == before


def test_a_review_page_signed_before_a_restart_is_read_as_one_that_asked_nothing(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        page = read(client, lab_card("10/15/2026"))
        form = review_form(page)
        made = ";[]"
        words = {name: value.strip() for name, value in draft_of(form).items()}
        signed = json.dumps([sorted(words.items()), made]).encode("utf-8")
        check = hmac.new(secrets.token_bytes(32), signed, "sha256").hexdigest()[:16]
        saved = client.post("/parent/inbox/keep", data={**form, "made_with": f"{made}.{check}"})

    assert saved.status_code == 303


def test_a_failed_decision_write_keeps_the_paste_and_writes_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        page = read(client, GUIDE_CARD)
        store = store_of(client)

        def refuse(*_: object, **__: object) -> None:
            msg = "the disk refused"
            raise sqlite3.OperationalError(msg)

        monkeypatch.setattr(store, "record_intake_decision", refuse)
        before = tables(client)
        failed = client.post(
            "/parent/inbox/keep", data={**review_form(page), "identity-0": choice_value(mine)}
        )
        after = tables(client)

    assert failed.status_code == 500
    assert after == before
    assert "Course Guide Due" in html.unescape(failed.text)


def test_a_kept_answer_that_cannot_be_read_saves_nothing_and_keeps_the_paste(
    tmp_path: pathlib.Path,
) -> None:
    """A kept answer that is not in the shape the store writes is never guessed around: the
    review and the save each say it cannot be read, write nothing, and keep the text."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        page = read(client, GUIDE_MISSING)
        store = store_of(client)
        store._connection.execute("UPDATE intake_decisions SET shown = '{\"a\": 1}'")
        store._connection.commit()
        before = tables(client)
        reviewed = client.post("/parent/inbox/read", data={"text": GUIDE_MISSING})
        saved = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)

    for answer in (reviewed, saved):
        words = html.unescape(answer.text)
        assert answer.status_code == 500
        assert "A saved answer about which homework a row is cannot be read right now" in words
        assert "Course Guide Due" in words
    assert after == before


TOKEN = "b" * 32
PLACEMENT = {
    "channel": "EMAIL",
    "status": "Missing",
    "day": "2026-09-14",
    "source_date_text": "09/14",
}


def placed(**change: object) -> str:
    return json.dumps({**PLACEMENT, **change})


def kept_row(mine: str, **change: object) -> tuple[object, ...]:
    """A Same about her guide in the columns ``INSERT_DECISION`` takes, as the store writes
    it, with ``change`` made to it."""
    row: dict[str, object] = {
        "kind": "same",
        "course": "Health",
        "title": "Course Guide Due",
        "due_date": None,
        "lands_on": mine,
        "shown": json.dumps([mine]),
        "basis": "a" * 64,
        "creation": None,
        "report": None,
        "authored_by": "parent",
        "channel": "PARENT_ENTRY",
        "decided_at": "2026-09-14T12:00:00+00:00",
        "decided_on": "2026-09-14",
    }
    return tuple({**row, **change}.values())


def keep_row(client: TestClient, row: tuple[object, ...]) -> None:
    store = store_of(client)
    store._connection.execute(INSERT_DECISION, row)
    store._connection.commit()


OF_NO_SHAPE: dict[str, dict[str, object]] = {
    "no homework shown": {"shown": "[]"},
    "a fingerprint of no shape": {"basis": "not-a-fingerprint"},
    "an author the store never names": {"authored_by": "unexpected-role"},
    "a time that is no time": {"decided_at": "not-a-time"},
    "a time with no zone": {"decided_at": "2026-09-14T12:00:00"},
    "a time in another zone": {"decided_at": "2026-09-14T12:00:00+02:00"},
    "a time not as the store writes one": {"decided_at": "2026-09-14T12:00:00Z"},
    "a day that is no day": {"decided_on": "not-a-day"},
    "a due date not as the store writes one": {"due_date": "20260909"},
    "a channel the store never names": {"channel": "SOMEWHERE"},
    "an answer landed on homework it never showed": {"shown": '["assignment-elsewhere"]'},
    "the same homework shown twice": {"shown": '["MINE", "MINE"]'},
    "an empty id among the homework shown": {"shown": '["", "MINE"]'},
    "the homework shown as an object": {"shown": '{"MINE": 1}'},
    "a creation token on a Same": {"creation": TOKEN},
    "a report on a Same": {"report": placed()},
    "a Which landed on homework it never showed": {
        "kind": "which",
        "shown": '["assignment-elsewhere"]',
    },
    "a Different with no token": {"kind": "different", "lands_on": f"assignment-{TOKEN}"},
    "a Different with a token of no shape": {
        "kind": "different",
        "creation": "not-a-token",
        "lands_on": "assignment-not-a-token",
    },
    "a Different landed elsewhere than its token": {"kind": "different", "creation": TOKEN},
    "a Different that showed no homework": {
        "kind": "different",
        "creation": TOKEN,
        "lands_on": f"assignment-{TOKEN}",
        "shown": "[]",
    },
    "the homework shown stored as bytes": {
        "kind": "different",
        "creation": TOKEN,
        "lands_on": f"assignment-{TOKEN}",
        "shown": b'["assignment-elsewhere"]',
    },
    "a placement with no report": {"kind": "report_placed"},
    "a placement missing a field": {
        "kind": "report_placed",
        "report": json.dumps({"channel": "EMAIL", "status": "Missing", "day": "2026-09-14"}),
    },
    "a placement with a field more": {"kind": "report_placed", "report": placed(grade="F")},
    "a placement from a channel the store never names": {
        "kind": "report_placed",
        "report": placed(channel="SOMEWHERE"),
    },
    "a placement on a day that is no day": {"kind": "report_placed", "report": placed(day="09/14")},
    "a placement with a status of no shape": {"kind": "report_placed", "report": placed(status=1)},
    "a placement with a date line of no shape": {
        "kind": "report_placed",
        "report": placed(source_date_text=914),
    },
    "a placement that is no object": {"kind": "report_placed", "report": "[]"},
    "a placement stored as bytes": {"kind": "report_placed", "report": placed().encode()},
    "a placement about dated text": {
        "kind": "report_placed",
        "report": placed(),
        "due_date": "2026-09-09",
    },
}
OWNERS_FOUR = (
    "no homework shown",
    "a fingerprint of no shape",
    "an author the store never names",
    "a time that is no time",
)


def of_no_shape(mine: str, name: str) -> tuple[object, ...]:
    change = {
        field: value.replace("MINE", mine) if isinstance(value, str) else value
        for field, value in OF_NO_SHAPE[name].items()
    }
    return kept_row(mine, **change)


def refused_whole(status: int, page: str, before: object, after: object) -> None:
    words = html.unescape(page)
    assert status == 500
    assert "A saved answer about which homework a row is cannot be read right now" in words
    assert "Course Guide Due" in words
    assert after == before


@pytest.mark.parametrize("name", list(OF_NO_SHAPE))
def test_a_kept_answer_in_a_shape_the_store_never_writes_settles_nothing(
    tmp_path: pathlib.Path, name: str
) -> None:
    """A kept answer is read only in the shape the store writes; any other refuses the paste."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        original = read(client, GUIDE_CARD)
        keep_row(client, of_no_shape(mine, name))
        before = tables(client)
        reviewed = client.post("/parent/inbox/read", data={"text": GUIDE_CARD})
        saved = client.post("/parent/inbox/keep", data=review_form(original))
        after = tables(client)

    refused_whole(reviewed.status_code, reviewed.text, before, after)
    refused_whole(saved.status_code, saved.text, before, after)


@pytest.mark.parametrize("name", OWNERS_FOUR)
@pytest.mark.parametrize(
    "shape", ["an email line", "a typed entry", "a card before another", "a card after another"]
)
def test_a_kept_answer_of_no_shape_refuses_every_kind_of_paste_whole(
    tmp_path: pathlib.Path, name: str, shape: str
) -> None:
    texts = {
        "an email line": GUIDE_MISSING,
        "a card before another": GUIDE_CARD + "\n" + LAB_CARD,
        "a card after another": LAB_CARD + "\n" + GUIDE_CARD,
    }
    route, sent = (
        ("/parent/inbox/enter", entry(due_date=""))
        if shape == "a typed entry"
        else ("/parent/inbox/read", {"text": texts[shape]})
    )
    with client_in(tmp_path) as client:
        mine = hers(client)
        original = client.post(route, data=sent)
        keep_row(client, of_no_shape(mine, name))
        before = tables(client)
        reviewed = client.post(route, data=sent)
        saved = client.post("/parent/inbox/keep", data=review_form(original.text))
        after = tables(client)

    assert original.status_code == 200
    assert "Is this the same homework?" in original.text
    refused_whole(reviewed.status_code, reviewed.text, before, after)
    refused_whole(saved.status_code, saved.text, before, after)


@pytest.mark.parametrize(
    ("change", "asks"),
    [
        ({}, False),
        ({"kind": "which"}, False),
        ({"kind": "different", "creation": TOKEN, "lands_on": f"assignment-{TOKEN}"}, False),
        ({"kind": "report_placed", "report": placed()}, True),
        ({"kind": "report_placed", "report": placed(source_date_text=None)}, True),
    ],
)
def test_a_kept_answer_as_the_store_writes_it_is_read(
    tmp_path: pathlib.Path, change: dict[str, object], asks: bool
) -> None:
    """A Same, Which, or Different as written settles her homework; a placement doesn't."""
    with client_in(tmp_path) as client:
        mine = hers(client)
        keep_row(client, kept_row(mine, **change))
        page = read(client, GUIDE_CARD)

    assert bool(question(page, 0)) is asks


def test_once_a_kept_answer_of_no_shape_is_gone_the_first_question_asks_again(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        keep_row(client, of_no_shape(mine, "no homework shown"))
        refused = client.post("/parent/inbox/read", data={"text": GUIDE_CARD})
        store_of(client)._connection.execute("DELETE FROM intake_decisions")
        store_of(client)._connection.commit()
        page = read(client, GUIDE_CARD)
        unanswered = client.post("/parent/inbox/keep", data=review_form(page))
        form = {**review_form(page), "identity-0": choice_value(mine)}
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        fresh = read(client, GUIDE_CARD)
        resaved = client.post("/parent/inbox/keep", data=review_form(fresh))
        after_resaved = tables(client)
        recorded = decisions(client)

    assert refused.status_code == 500
    assert choices(page, 0) == [mine, DIFFERENT]
    assert unanswered.status_code == 200
    assert choices(unanswered.text, 0) == [mine, DIFFERENT]
    assert saved.status_code == 303
    assert again.status_code == 303
    assert not question(fresh, 0)
    assert resaved.status_code == 303
    assert after_again == after_saved
    assert after_resaved == after_saved
    assert recorded == [("same", "Health", "Course Guide Due", "2026-09-09", mine, None)]


def test_a_kept_different_of_no_shape_is_never_taken_for_the_answer_sent_again(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        form = {**review_form(read(client, GUIDE_CARD)), "identity-0": DIFFERENT}
        token = form["creation-0"]
        made = f"assignment-{token}"
        keep_row(
            client, kept_row(mine, kind="different", creation=token, lands_on=made, shown="[]")
        )
        before = tables(client)
        sent = client.post("/parent/inbox/keep", data=form)
        after = tables(client)

    refused_whole(sent.status_code, sent.text, before, after)


def answer_about_hers(mine: str, **change: object) -> DecisionToKeep:
    fields: dict[str, Any] = {
        "kind": "same",
        "course": "Health",
        "title": "Course Guide Due",
        "due_date": None,
        "lands_on": mine,
        "shown": (mine,),
        "basis": "a" * 64,
    }
    return DecisionToKeep(**{**fields, **change})


@pytest.mark.parametrize(
    ("change", "author"),
    [
        ({"shown": ()}, "parent"),
        ({"shown": ("assignment-elsewhere",)}, "parent"),
        ({"basis": "not-a-fingerprint"}, "parent"),
        ({"creation": TOKEN}, "parent"),
        ({"report": PLACEMENT}, "parent"),
        ({"kind": "different"}, "parent"),
        ({"kind": "different", "creation": TOKEN}, "parent"),
        ({"kind": "report_placed"}, "parent"),
        ({"kind": "report_placed", "report": {**PLACEMENT, "grade": "F"}}, "parent"),
        ({"kind": "report_placed", "report": PLACEMENT, "due_date": date(2026, 9, 9)}, "parent"),
        ({}, "unexpected-role"),
    ],
)
def test_a_direct_caller_cannot_keep_an_answer_the_store_could_not_read(
    tmp_path: pathlib.Path, change: dict[str, object], author: str
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        store = store_of(client)
        now, today = store.instruction_moment()
        with pytest.raises(ValueError, match="cannot be kept"):
            store.record_intake_decision(
                answer_about_hers(mine, **change),
                authored_by=cast("Author", author),
                channel=SourceChannel.PARENT_ENTRY,
                now=now,
                today=today,
            )
        assert decisions(client) == []


def test_answers_of_every_kind_read_back_the_same_once_the_file_is_opened_again(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        store = store_of(client)
        now, today = store.instruction_moment()
        for answer in (
            answer_about_hers(mine),
            answer_about_hers(mine, kind="which", due_date=date(2026, 9, 9)),
            answer_about_hers(
                mine, kind="different", creation=TOKEN, lands_on=f"assignment-{TOKEN}"
            ),
            answer_about_hers(mine, kind="report_placed", report=PLACEMENT),
            answer_about_hers(
                mine, kind="report_placed", report={**PLACEMENT, "source_date_text": None}
            ),
        ):
            store.record_intake_decision(
                answer,
                authored_by=None,
                channel=SourceChannel.PARENT_ENTRY,
                now=now,
                today=today,
            )
        first = store.intake_decisions([("Health", "Course Guide Due")])
    with client_in(tmp_path) as client:
        second = store_of(client).intake_decisions([("Health", "Course Guide Due")])

    kept = second[("Health", "Course Guide Due")]
    assert second == first
    kinds = ["same", "which", "different", "report_placed", "report_placed"]
    assert [item.kind for item in kept] == kinds
    assert [item.authored_by for item in kept] == ["household"] * 5
    assert kept[3].report == PLACEMENT


# ------------------------------------------------------------------ the creation token


def test_a_creation_token_survives_a_refused_form_and_makes_one_assignment(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        hers(client)
        page = read(client, GUIDE_CARD)
        form = review_form(page)
        token = form["creation-0"]
        broken = client.post(
            "/parent/inbox/keep",
            data={**form, "identity-0": DIFFERENT, "instructions-0": "bad"},
        )
        returned = review_form(broken.text)
        saved = client.post("/parent/inbox/keep", data={**returned, "identity-0": DIFFERENT})
        again = client.post("/parent/inbox/keep", data={**returned, "identity-0": DIFFERENT})
        made = [
            item.assignment_id
            for item in store_of(client).all_assignments()
            if "from-note" not in item.assignment_id
        ]

    assert broken.status_code == 422
    assert returned["creation-0"] == token
    assert saved.status_code == 303
    assert again.status_code == 303
    assert made == [f"assignment-{token}"]


@pytest.mark.parametrize(
    "forged", ["a-token-the-page-never-made", "an-id-never-shown", "a-card-never-asked"]
)
def test_a_token_or_a_choice_the_page_did_not_give_is_refused(
    tmp_path: pathlib.Path, forged: str
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        (other,) = school_rows(client, date(2026, 12, 1))
        page = read(client, GUIDE_CARD)
        form = review_form(page)
        if forged == "a-token-the-page-never-made":
            form = {**form, "creation-0": "0" * 32, "identity-0": DIFFERENT}
        elif forged == "an-id-never-shown":
            form = {**form, "identity-0": choice_value(other)}
        else:
            form = {**form, "identity-0": choice_value(mine), "identity-7": DIFFERENT}
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=form)
        after = tables(client)

    returned = review_form(refused.text)
    assert refused.status_code == 422
    assert after == before
    if forged == "a-card-never-asked":
        assert returned["identity-0"] == choice_value(mine)
    else:
        assert question(refused.text, 0)
        assert "identity-0" not in returned


SECOND_GUIDE = "assignment-second-guide"


def two_guides(client: TestClient) -> None:
    first = copy_of_the_guide(date(2026, 9, 9))
    store_of(client).put_on_record(
        [first, first.model_copy(update={"assignment_id": SECOND_GUIDE})], {}
    )


@pytest.mark.parametrize(
    "sent",
    [
        "two-homework",
        "two-homework-the-other-way",
        "a-token-twice",
        "a-homework-as-a-file",
    ],
)
def test_an_answer_sent_twice_or_as_a_file_refuses_the_whole_paste(
    tmp_path: pathlib.Path, sent: str
) -> None:
    with client_in(tmp_path) as client:
        two_guides(client)
        guide_note(client)
        page = read(client, GUIDE_MISSING + "\n" + lab_card("10/15/2026"))
        first, second = choice_value(GUIDE_COPY), choice_value(SECOND_GUIDE)
        form: dict[str, str | list[str]] = {**review_form(page)}
        files = None
        if sent == "two-homework":
            form["identity-0"] = [first, second]
        elif sent == "two-homework-the-other-way":
            form["identity-0"] = [second, first]
        elif sent == "a-token-twice":
            token = review_form(page)["creation-0"]
            form = {**form, "identity-0": DIFFERENT, "creation-0": [token, token]}
        else:
            files = {"identity-0": ("choice.txt", first.encode(), "text/plain")}
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=form, files=files)
        after = tables(client)
        saved = client.post("/parent/inbox/keep", data={**review_form(page), "identity-0": first})

    assert after == before
    assert saved.status_code == 303
    if sent == "a-homework-as-a-file":
        # A file part is a form that could not be read, so nothing typed beside it comes back.
        store_free_page(refused, status=400, heading="Nothing was saved", alert=NOTHING_SAVED)
        return
    returned = review_form(refused.text)
    assert refused.status_code == 422
    assert returned["text"] == review_form(page)["text"]
    assert sorted(choices(refused.text, 0)) == sorted([GUIDE_COPY, SECOND_GUIDE, DIFFERENT])


@pytest.mark.parametrize("sent", ["one-homework-twice", "a-note-twice", "an-offered-box-twice"])
def test_an_answer_sent_twice_with_the_same_value_is_that_one_answer(
    tmp_path: pathlib.Path, sent: str
) -> None:
    """The answer to which homework a card is about, or a note's link box, sent twice with the
    same value, an injected duplicate submission, is that one answer: the paste saves, and the
    same answers sent once afterwards write nothing more."""
    with client_in(tmp_path) as client:
        if sent == "an-offered-box-twice":
            name = guide_note(client)
            page = read(client, GUIDE_CARD)
            once_sent: dict[str, str | list[str]] = {**review_form(page)}
        else:
            two_guides(client)
            name = guide_note(client)
            page = read(client, GUIDE_MISSING + "\n" + lab_card("10/15/2026"))
            once_sent = {**review_form(page), "identity-0": choice_value(GUIDE_COPY)}
        if sent != "one-homework-twice":
            once_sent[links_on(page, 0)[0]] = "1"
        twice_sent: dict[str, str | list[str]] = {**once_sent}
        if sent == "one-homework-twice":
            twice_sent["identity-0"] = [choice_value(GUIDE_COPY)] * 2
        else:
            twice_sent[links_on(page, 0)[0]] = ["1", "1"]
        before = tables(client)
        twice = client.post("/parent/inbox/keep", data=twice_sent)
        once = tables(client)
        again = client.post("/parent/inbox/keep", data=once_sent)
        after = tables(client)
        note = store_of(client).capture(name)

    assert (twice.status_code, again.status_code) == (303, 303)
    assert once != before
    assert after == once
    assert note is not None
    assert note.outstanding == (sent == "one-homework-twice")


def test_a_failed_save_says_back_no_homework_for_an_answer_sent_twice(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from blossom.stores.intake_decisions import UnreadableDecision

    with client_in(tmp_path) as client:
        two_guides(client)
        page = read(client, GUIDE_MISSING)
        form = {
            **review_form(page),
            "identity-0": [choice_value(GUIDE_COPY), choice_value(SECOND_GUIDE)],
            "kind-0": "TASK",
        }

        def unreadable(*_: object, **__: object) -> None:
            msg = "a kept answer is torn"
            raise UnreadableDecision(msg)

        monkeypatch.setattr(store_of(client), "intake_decisions", unreadable)
        failed = client.post("/parent/inbox/keep", data=form)

    shown = html.unescape(failed.text)
    kept = re.sub(r"<[^>]+>", "", shown.split('id="kept-answers"', 1)[1].split("</ul>", 1)[0])
    assert failed.status_code == 500
    assert "Card 0: no answer about the assignment; type Task." in kept
    assert GUIDE_COPY not in shown
    assert SECOND_GUIDE not in shown


# ------------------------------------------------------------------ direct callers


def test_a_direct_caller_meets_the_same_rules(tmp_path: pathlib.Path) -> None:
    """``keep`` asks rather than choosing, applies an answer made against the facts as they
    stand, and refuses one made against facts that changed since, one naming homework the
    question never listed, and a Different without a token the page could have made."""
    from blossom.intake import IdentityAnswer

    with client_in(tmp_path) as client:
        mine = hers(client)
        (other,) = school_rows(client, date(2026, 12, 1))
        store: ProjectStateStore = store_of(client)
        now = store.instruction_moment()
        items = read_text(GUIDE_CARD, now=now[0], today=now[1]).items
        asked = keep(items, store, imported_by="parent", now=now[0], today=now[1])
        assert isinstance(asked, list)
        (card,) = asked
        answer = IdentityAnswer(mine, card.identity_shown, card.identity_basis)
        wrong = (
            IdentityAnswer(mine, card.identity_shown, "0" * 64),
            IdentityAnswer(other, card.identity_shown, card.identity_basis),
            IdentityAnswer(None, card.identity_shown, card.identity_basis, "not-a-token"),
        )
        refused = [
            keep(items, store, identities={0: item}, imported_by="parent", now=now[0], today=now[1])
            for item in wrong
        ]
        before = tables(client)
        rows = sorted(item.assignment_id for item in store.all_assignments())
        saved = keep(
            items, store, identities={0: answer}, imported_by="parent", now=now[0], today=now[1]
        )

    assert card.identity_asked
    assert card.identity_shown == (mine,)
    assert all(isinstance(item, ChangedSinceShown) for item in refused)
    assert before.get("intake_decisions") == []
    assert rows == sorted([mine, other])
    assert isinstance(saved, Kept)


def test_a_direct_caller_meets_the_instruction_question_where_its_answer_lands(
    tmp_path: pathlib.Path,
) -> None:
    from blossom.intake import IdentityAnswer, NotAsked
    from blossom.school_instructions import SubmittedChoice

    with client_in(tmp_path) as client:
        early, late = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        for due in ("10/01/2026", "10/08/2026"):
            saved = read(client, lab_card(due) + "Bring the log.\n")
            client.post("/parent/inbox/keep", data=review_form(saved))
        store: ProjectStateStore = store_of(client)
        now = store.instruction_moment()
        text = lab_card("10/15/2026") + "Bring the log and goggles.\n"
        items = read_text(text, now=now[0], today=now[1]).items
        (card,) = changes_for(items, store)
        words = ("Bring the log.", "Bring the log and goggles.")
        answer = SubmittedChoice(1, words, frozenset({"Bring the log and goggles."}))
        before = tables(client)
        refused = keep(
            items,
            store,
            instruction_answers={0: answer},
            asked={0: (1, early)},
            identities={0: IdentityAnswer(late, card.identity_shown, card.identity_basis)},
            imported_by="parent",
            now=now[0],
            today=now[1],
        )
        after = tables(client)

    assert isinstance(refused, NotAsked)
    assert after == before


# ------------------------------------------------------------------ a parent's typed note


def entry(**fields: str) -> dict[str, str]:
    return {
        "course": "Health",
        "title": "Course Guide Due",
        "assigned_on": "",
        "due_date": "2026-09-09",
        "kind": "HOMEWORK",
        "note": "",
        **fields,
    }


KEPT_NOTE = (
    "Her note will stay. Your note won't be saved to this assignment. The other changes can "
    "still be saved."
)


def test_a_parents_typed_note_leaves_her_note_and_says_so_before_and_after_saving(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client, due=None)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        shown = client.post(
            "/parent/inbox/enter", data=entry(note="Signed copy is in the blue folder.")
        )
        saved = client.post("/parent/inbox/keep", data=review_form(shown.text))
        family = client.get(saved.headers["location"])
        row = store_of(client).one_assignment(mine)

    words = html.unescape(shown.text)
    assert KEPT_NOTE in words
    assert HER_NOTE in words
    assert "Signed copy is in the blue folder." in words
    assert saved.status_code == 303
    assert "kept_note=1" in saved.headers["location"]
    assert "Her note stayed. Your note wasn't saved to her homework." in html.unescape(family.text)
    assert row is not None
    assert row.note == HER_NOTE
    assert row.note_by == "student"


def test_a_parents_typed_note_still_replaces_a_parents_note(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        first = client.post("/parent/inbox/enter", data=entry(note="Old words."))
        client.post("/parent/inbox/keep", data=review_form(first.text))
        shown = client.post("/parent/inbox/enter", data=entry(note="New words."))
        saved = client.post("/parent/inbox/keep", data=review_form(shown.text))
        (row,) = store_of(client).all_assignments()

    assert "Your note replaces the saved note." in html.unescape(shown.text)
    assert KEPT_NOTE not in html.unescape(shown.text)
    assert saved.status_code == 303
    assert row.note == "New words."
    assert row.note_by == "parent"


def test_her_note_arriving_after_the_review_refuses_the_save(tmp_path: pathlib.Path) -> None:
    """The review said the parent's note would be saved; by the save the assignment carries
    her note. Nothing is written, and the page returned says her note will stay."""
    with client_in(tmp_path) as client:
        mine = hers(client, due=None)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        store = store_of(client)
        store._connection.execute(
            "UPDATE assignments SET note = NULL WHERE assignment_id = ?", (mine,)
        )
        store._connection.commit()
        shown = client.post("/parent/inbox/enter", data=entry(note="A parent's words."))
        store._connection.execute(
            "UPDATE assignments SET note = ? WHERE assignment_id = ?", (HER_NOTE, mine)
        )
        store._connection.commit()
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after = tables(client)

    assert "The note is saved." in html.unescape(shown.text)
    assert refused.status_code == 409
    assert after == before
    assert KEPT_NOTE in html.unescape(refused.text)
    assert str(escape("A parent's words.")) in refused.text


def art_entry(note: str) -> dict[str, str]:
    return entry(course="Art", title="Sketchbook", due_date="2026-09-20", note=note)


@pytest.mark.parametrize("saved_first", ["", "Old words."], ids=["said-filled", "said-replaced"])
def test_a_note_saved_by_another_tab_after_the_review_refuses_the_save(
    tmp_path: pathlib.Path, saved_first: str
) -> None:
    with client_in(tmp_path) as client:
        made = client.post("/parent/inbox/enter", data=art_entry(saved_first))
        client.post("/parent/inbox/keep", data=review_form(made.text))
        one = client.post("/parent/inbox/enter", data=art_entry("Bring pencils."))
        two = client.post("/parent/inbox/enter", data=art_entry("Bring charcoal."))
        client.post("/parent/inbox/keep", data=review_form(two.text))
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=review_form(one.text))
        after = tables(client)
        (row,) = store_of(client).all_assignments()

    assert refused.status_code == 409
    assert after == before
    assert row.note == "Bring charcoal."
    assert "Your note replaces the saved note." in html.unescape(refused.text)


def test_the_same_typed_note_sent_twice_is_saved_once(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        made = client.post("/parent/inbox/enter", data=art_entry("Old words."))
        client.post("/parent/inbox/keep", data=review_form(made.text))
        shown = client.post("/parent/inbox/enter", data=art_entry("New words."))
        first = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after_first = tables(client)
        again = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after_again = tables(client)

    assert first.status_code == 303
    assert again.status_code == 303
    assert after_again == after_first


def test_a_note_changed_after_a_review_that_kept_it_as_it_was_refuses_the_save(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        made = client.post("/parent/inbox/enter", data=art_entry("Same words."))
        client.post("/parent/inbox/keep", data=review_form(made.text))
        one = client.post("/parent/inbox/enter", data={**art_entry("Same words."), "kind": "TASK"})
        two = client.post("/parent/inbox/enter", data=art_entry("Newer parent words."))
        client.post("/parent/inbox/keep", data=review_form(two.text))
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=review_form(one.text))
        after = tables(client)
        (row,) = store_of(client).all_assignments()

    assert refused.status_code == 409
    assert after == before
    assert row.note == "Newer parent words."


def test_a_typed_note_that_matches_sent_twice_saves_once(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        made = client.post("/parent/inbox/enter", data=art_entry("Same words."))
        client.post("/parent/inbox/keep", data=review_form(made.text))
        shown = client.post(
            "/parent/inbox/enter", data={**art_entry("Same words."), "kind": "TASK"}
        )
        first = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after_first = tables(client)
        again = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after_again = tables(client)

    assert first.status_code == 303
    assert again.status_code == 303
    assert after_again == after_first


def test_a_typed_note_alone_on_her_homework_can_be_finished_and_says_so(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client, due=None)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        shown = client.post(
            "/parent/inbox/enter",
            data=entry(due_date="", note="Signed copy is in the blue folder."),
        )
        before = tables(client)
        finished = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after = tables(client)
        family = client.get(finished.headers["location"])

    words = html.unescape(shown.text)
    assert KEPT_NOTE in words
    assert (
        "Her note will stay, and your note won't be saved to her homework. Nothing else here "
        "needs saving."
    ) in words
    assert "Everything here is saved already" not in words
    assert re.search(r'<button type="submit" class="primary"[^>]*>Keep her note</button>', words)
    assert finished.status_code == 303
    assert "kept_note=1" in finished.headers["location"]
    assert after == before
    assert "Her note stayed. Your note wasn't saved to her homework." in html.unescape(family.text)


@pytest.mark.parametrize("again", ["the-same-form", "a-fresh-entry", "another-note"])
def test_a_typed_note_kept_off_her_homework_lands_again_where_the_answer_put_it(
    tmp_path: pathlib.Path, again: str
) -> None:
    typed = entry(due_date="", note="Signed copy is in the blue folder.")
    later = {**typed, "note": "Bring it back on Monday."} if again == "another-note" else typed
    with client_in(tmp_path) as client:
        mine = hers(client, due=None)
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 16))], {})
        shown = client.post("/parent/inbox/enter", data=typed)
        answered = client.post(
            "/parent/inbox/keep", data={**review_form(shown.text), "identity-0": choice_value(mine)}
        )
        form = review_form(answered.text)
        saved = client.post("/parent/inbox/keep", data=form)
        after_saved = tables(client)
        page = client.post("/parent/inbox/enter", data=later).text
        retry = form if again == "the-same-form" else review_form(page)
        retried = client.post("/parent/inbox/keep", data=retry)
        after_retried = tables(client)
        recorded = decisions(client)
        row = store_of(client).one_assignment(mine)

    assert sorted(choices(shown.text, 0)) == sorted([mine, GUIDE_COPY, DIFFERENT])
    assert KEPT_NOTE in html.unescape(answered.text)
    assert saved.status_code == 303
    assert question(page, 0) == ""
    assert KEPT_NOTE in html.unescape(page)
    assert later["note"] in html.unescape(page)
    assert retried.status_code == 303
    assert "kept_note=1" in retried.headers["location"]
    assert after_retried == after_saved
    assert [lands_on for _, _, _, _, lands_on, _ in recorded] == [mine]
    assert row is not None
    assert row.note == HER_NOTE


def test_a_typed_note_kept_off_her_homework_is_not_asked_again_once_another_shares_the_date(
    tmp_path: pathlib.Path,
) -> None:
    typed = entry(note="Signed copy is in the blue folder.")
    with client_in(tmp_path) as client:
        mine = hers(client, due=None)
        shown = client.post("/parent/inbox/enter", data=typed)
        answered = client.post(
            "/parent/inbox/keep", data={**review_form(shown.text), "identity-0": choice_value(mine)}
        )
        saved = client.post("/parent/inbox/keep", data=review_form(answered.text))
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        before = tables(client)
        page = client.post("/parent/inbox/enter", data=typed).text
        again = client.post("/parent/inbox/keep", data=review_form(page))
        after = tables(client)
        row = store_of(client).one_assignment(mine)

    assert saved.status_code == 303
    assert question(page, 0) == ""
    assert KEPT_NOTE in html.unescape(page)
    assert again.status_code == 303
    assert after == before
    assert row is not None
    assert row.note == HER_NOTE
    assert row.due_date == date(2026, 9, 9)


def test_her_note_changed_after_the_review_refuses_a_save_that_keeps_it(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        mine = hers(client)
        first = read(client, GUIDE_CARD)
        client.post(
            "/parent/inbox/keep", data={**review_form(first), "identity-0": choice_value(mine)}
        )
        shown = client.post(
            "/parent/inbox/enter", data=entry(kind="TASK", note="A parent's words.")
        )
        store = store_of(client)
        store._connection.execute(
            "UPDATE assignments SET note = ? WHERE assignment_id = ?", ("Her newer words.", mine)
        )
        store._connection.commit()
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=review_form(shown.text))
        after = tables(client)

    assert KEPT_NOTE in html.unescape(shown.text)
    assert refused.status_code == 409
    assert after == before
    assert "Her newer words." in html.unescape(refused.text)


# ------------------------------------------------------------------ a note still waiting

GUIDE_WORDS = "Course guide back by Friday, heard in class."


def links_on(page: str, key: int) -> list[str]:
    """The boxes a card offers for linking her waiting notes, in order, none ticked."""
    found = re.findall(
        rf'<input type="checkbox" name="(link-{key}-\d+)" value="1"( checked)?>', page
    )
    assert all(not ticked for _, ticked in found), found
    return [name for name, _ in found]


def guide_note(client: TestClient, text: str = GUIDE_WORDS) -> str:
    return waiting_note(
        store_of(client),
        course="Health",
        title="Course Guide Due",
        text=text,
        due_date=date(2026, 9, 11),
    )


def test_a_waiting_note_is_offered_on_a_new_row_and_linked_when_ticked(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        name = guide_note(client)
        page = read(client, GUIDE_CARD)
        offered = links_on(page, 0)
        saved = client.post("/parent/inbox/keep", data={**review_form(page), offered[0]: "1"})
        family = client.get(saved.headers["location"])
        store = store_of(client)
        note = store.capture(name)
        (row,) = store.all_assignments()
        claims = [claim.asserted_value for claim in store.deadline_records(row.assignment_id)]
        history = store.sound_capture_history(name)

    words = html.unescape(re.sub(r"<[^>]+>", "", page))
    assert len(offered) == 1
    assert "Link her note to Course Guide Due" in words
    assert GUIDE_WORDS in words
    assert saved.status_code == 303
    assert "linked=1" in saved.headers["location"]
    assert note is not None
    assert note.assignment_id == row.assignment_id
    assert note.text == GUIDE_WORDS
    assert "2026-09-11" in claims
    assert "Her note is linked now." in html.unescape(family.text)
    assert history is not None
    linked = history[1][-1]
    assert linked.decision is not None
    assert (linked.decision.choice, linked.channel) == ("paste", SourceChannel.PARENT_ENTRY)


def test_a_paste_that_adds_nothing_offers_a_note_written_since_and_saves_only_the_link(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        first = read(client, GUIDE_CARD)
        client.post("/parent/inbox/keep", data=review_form(first))
        name = guide_note(client)
        page = read(client, GUIDE_CARD)
        before = tables(client)
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(page), links_on(page, 0)[0]: "1"}
        )
        after = tables(client)
        store = store_of(client)
        note = store.capture(name)
        (row,) = store.all_assignments()

    assert re.search(
        r'<button type="submit" class="primary"[^>]*>Save the ticked links</button>', page
    )
    assert "a note of hers ticked above is linked when saved." in html.unescape(page)
    assert saved.status_code == 303
    assert after["assignments"] == before["assignments"]
    assert after["intake_decisions"] == before["intake_decisions"]
    assert note is not None
    assert note.assignment_id == row.assignment_id


def test_each_matching_note_is_offered_and_only_the_ticked_one_is_linked(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        left = guide_note(client, "First word about the guide.")
        chosen = guide_note(client, "Second word about the guide.")
        page = read(client, GUIDE_CARD)
        offered = links_on(page, 0)
        saved = client.post("/parent/inbox/keep", data={**review_form(page), offered[1]: "1"})
        store = store_of(client)
        (row,) = store.all_assignments()
        waits = store.capture(left)
        linked = store.capture(chosen)

    assert len(offered) == 2
    assert saved.status_code == 303
    assert waits is not None
    assert waits.outstanding
    assert linked is not None
    assert linked.assignment_id == row.assignment_id


def test_a_ticked_note_stays_ticked_on_a_page_returned_for_another_question(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        name = guide_note(client)
        early, _ = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        page = read(client, GUIDE_CARD + lab_card("10/15/2026"))
        returned = client.post(
            "/parent/inbox/keep", data={**review_form(page), links_on(page, 0)[0]: "1"}
        )
        saved = client.post(
            "/parent/inbox/keep",
            data={**review_form(returned.text), "identity-1": choice_value(early)},
        )
        note = store_of(client).capture(name)

    assert returned.status_code == 200
    assert '<input type="checkbox" name="link-0-0" value="1" checked>' in returned.text
    assert saved.status_code == 303
    assert note is not None
    assert note.assignment_id is not None


def test_a_paste_with_no_note_ticked_saves_and_leaves_her_note_waiting(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        name = guide_note(client)
        page = read(client, GUIDE_CARD)
        saved = client.post("/parent/inbox/keep", data=review_form(page))
        note = store_of(client).capture(name)

    assert saved.status_code == 303
    assert "linked=" not in saved.headers["location"]
    assert note is not None
    assert note.outstanding


def test_a_linked_note_sent_again_links_nothing_more(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        name = guide_note(client)
        page = read(client, GUIDE_CARD)
        form = {**review_form(page), links_on(page, 0)[0]: "1"}
        first = client.post("/parent/inbox/keep", data=form)
        after_first = tables(client)
        events = len(store_of(client).capture_history(name))
        again = client.post("/parent/inbox/keep", data=form)
        after_again = tables(client)
        events_again = len(store_of(client).capture_history(name))

    assert first.status_code == 303
    assert again.status_code == 303
    assert after_again == after_first
    assert events_again == events


@pytest.mark.parametrize("change", ["clarified", "archived"])
def test_a_note_changed_after_the_review_refuses_the_whole_save(
    tmp_path: pathlib.Path, change: str
) -> None:
    from blossom.captures import CaptureDetails

    with client_in(tmp_path) as client:
        name = guide_note(client)
        page = read(client, GUIDE_CARD + lab_card("10/15/2026"))
        form = {**review_form(page), links_on(page, 0)[0]: "1"}
        store = store_of(client)
        moment = store.instruction_moment()
        if change == "clarified":
            store.clarify_capture(
                name,
                CaptureDetails(
                    course="Health",
                    title="Course Guide Due",
                    kind="HOMEWORK",
                    due_date=date(2026, 9, 12),
                ),
                expected_revision=2,
                authored_by="student",
                channel=SourceChannel.STUDENT_REPORT,
                now=moment[0],
                today=moment[1],
            )
        else:
            store.archive_capture(
                name, expected_revision=2, authored_by="student", now=moment[0], today=moment[1]
            )
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data=form)
        after = tables(client)
        note = store.capture(name)

    summary = re.search(r'id="problem-summary"[^>]*>(.*?)</p>', refused.text, re.S)
    assert refused.status_code == 409
    assert summary is not None
    assert "a note of hers changed" in html.unescape(summary.group(1))
    assert after == before
    assert note is not None
    assert note.assignment_id is None


@pytest.mark.parametrize("failure", ["the-disk-refuses", "the-homework-is-gone"])
def test_a_failed_link_write_keeps_the_paste_and_writes_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from blossom.captures import CaptureNotSaved, HomeworkGone

    with client_in(tmp_path) as client:
        name = guide_note(client)
        page = read(client, GUIDE_CARD)
        store = store_of(client)

        def refuse(*_: object, target: str, **__: object) -> HomeworkGone:
            if failure == "the-homework-is-gone":
                note = store.capture(name)
                assert note is not None
                return HomeworkGone(note, target)
            raise CaptureNotSaved(name, sqlite3.OperationalError("the disk refused"))

        monkeypatch.setattr(store, "link_capture_from_paste", refuse)
        before = tables(client)
        failed = client.post(
            "/parent/inbox/keep", data={**review_form(page), links_on(page, 0)[0]: "1"}
        )
        after = tables(client)
        note = store.capture(name)

    assert failed.status_code == 500
    assert after == before
    assert "Course Guide Due" in html.unescape(failed.text)
    assert note is not None
    assert note.outstanding


STRIPED = "Bring the striped folder from the art room."


@pytest.mark.parametrize("failure", ["a-broken-history", "a-failed-link-write", "the-file-refuses"])
def test_a_failed_save_shows_the_homework_chosen_and_the_notes_ticked(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from blossom.captures import CaptureNotSaved

    with client_in(tmp_path) as client:
        store = store_of(client)
        first = copy_of_the_guide(date(2026, 9, 9))
        second = first.model_copy(update={"assignment_id": "assignment-second-guide"})
        store.put_on_record([first, second], {})
        school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
        name = guide_note(client, STRIPED)
        guide_note(client, "Ask for the rubric too.")
        waiting_note(store, course="Science", title=LAB_LOG, text="Graph paper, not lined.")
        page = read(client, GUIDE_DUE_CARD + chr(10) + lab_card("10/15/2026"))
        form = {
            **review_form(page),
            "identity-0": choice_value("assignment-second-guide"),
            "identity-1": DIFFERENT,
            **dict.fromkeys([*links_on(page, 0), *links_on(page, 1)], "1"),
        }
        if failure == "a-broken-history":
            store._connection.execute(
                "DELETE FROM capture_events WHERE capture_id = ? AND revision = 1", (name,)
            )
            store._connection.commit()
        elif failure == "a-failed-link-write":

            def refuse(*_: object, **__: object) -> None:
                raise CaptureNotSaved(name, sqlite3.OperationalError("the disk refused"))

            monkeypatch.setattr(store, "link_capture_from_paste", refuse)
        else:

            def full(*_: object, **__: object) -> None:
                msg = "the disk is full"
                raise sqlite3.OperationalError(msg)

            monkeypatch.setattr(store, "put_on_record", full)
        before = tables(client)
        failed = client.post("/parent/inbox/keep", data=form)
        after = tables(client)

    shown = html.unescape(failed.text)
    kept = re.sub(r"<[^>]+>", "", shown.split('id="kept-answers"', 1)[1].split("</ul>", 1)[0])
    card_0, card_1 = re.findall(r"Card \d+:[^\n]*", kept)
    assert failed.status_code == 500
    assert after == before
    assert "Health - Due: Course Guide Due:" in shown
    assert card_0.startswith("Card 0: the homework with id assignment-second-guide")
    assert "Her notes ticked to link:" in card_0
    assert STRIPED in card_0
    assert "Ask for the rubric too." in card_0
    assert card_1.startswith("Card 1: different homework")
    assert "with the same title" not in card_1
    assert "Her note ticked to link: Graph paper, not lined.." in card_1


def test_a_failed_save_says_back_only_the_choices_the_page_signed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from blossom.stores.intake_decisions import UnreadableDecision

    with client_in(tmp_path) as client:
        store = store_of(client)
        first = copy_of_the_guide(date(2026, 9, 9))
        second = first.model_copy(update={"assignment_id": "assignment-second-guide"})
        store.put_on_record([first, second], {})
        guide_note(client, STRIPED)
        page = read(client, GUIDE_DUE_CARD)
        form = {
            **review_form(page),
            "identity-0": choice_value("assignment-second-guide"),
            links_on(page, 0)[0]: "1",
            "kind-0": "TASK",
        }
        made, _, check = form["made_with"].rpartition(".")
        form["made_with"] = f"{made}.{'0' * len(check)}"

        def unreadable(*_: object, **__: object) -> None:
            msg = "a kept answer is torn"
            raise UnreadableDecision(msg)

        monkeypatch.setattr(store, "intake_decisions", unreadable)
        failed = client.post("/parent/inbox/keep", data=form)

    shown = html.unescape(failed.text)
    kept = re.sub(r"<[^>]+>", "", shown.split('id="kept-answers"', 1)[1].split("</ul>", 1)[0])
    assert failed.status_code == 500
    assert "Health - Due: Course Guide Due:" in shown
    assert "Card 0: no answer about the assignment; type Task." in kept
    assert "assignment-second-guide" not in shown
    assert STRIPED not in shown


def test_a_link_the_page_did_not_offer_is_refused(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        guide_note(client)
        page = read(client, GUIDE_CARD)
        before = tables(client)
        refused = client.post("/parent/inbox/keep", data={**review_form(page), "link-0-5": "1"})
        after = tables(client)

    assert refused.status_code == 422
    assert after == before


GUIDE_DUE_LAST = "Homework for Wren\n- 09/30/2026 - Wednesday\nHealth - Due: Course Guide Due:\n"
GUIDE_LAST = "assignment-health-guide-last"
GUIDE_DUE_NEXT_DAY = "Homework for Wren\n- 09/10/2026 - Thursday\nHealth - Due: Course Guide Due:\n"


def guide_rows(client: TestClient) -> None:
    """Two school assignments of the guide's class and title, due September 9 and 30."""
    store_of(client).put_on_record(
        [
            copy_of_the_guide(date(2026, 9, 9)),
            copy_of_the_guide(date(2026, 9, 30)).model_copy(update={"assignment_id": GUIDE_LAST}),
        ],
        {},
    )


def moved_under_the_review(path: pathlib.Path) -> None:
    """Through a connection of its own: the guide copy now due September 30, and another
    assignment of its name due September 9."""
    other = ProjectStateStore.open(path, fixture_clock())
    try:
        other._connection.execute(
            "UPDATE assignments SET due_date = ? WHERE assignment_id = ?",
            ("2026-09-30", GUIDE_COPY),
        )
        other._connection.commit()
        other.put_on_record(
            [copy_of_the_guide(date(2026, 9, 9)).model_copy(update={"assignment_id": GUIDE_LAST})],
            {},
        )
    finally:
        other.close()


@pytest.mark.parametrize("moved", ["before-the-save", "during-the-save"])
def test_a_ticked_link_holds_to_the_homework_the_review_showed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, moved: str
) -> None:
    changed: list[dict[str, list[tuple[object, ...]]]] = []
    with client_in(tmp_path) as client:
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        name = guide_note(client)
        page = read(client, GUIDE_DUE_CARD)
        form = {**review_form(page), links_on(page, 0)[0]: "1"}
        if moved == "before-the-save":
            moved_under_the_review(tmp_path / "blossom.sqlite3")
            changed.append(tables(client))
        else:

            def racing(*args: object, **kwargs: object) -> object:
                moved_under_the_review(tmp_path / "blossom.sqlite3")
                changed.append(tables(client))
                return keep(*args, **kwargs)  # type: ignore[arg-type]

            monkeypatch.setattr("blossom.routes.inbox.keep", racing)
        refused = client.post("/parent/inbox/keep", data=form)
        after = tables(client)
        note = store_of(client).capture(name)

    assert refused.status_code == 409
    assert after == changed[0]
    assert note is not None
    assert note.outstanding


@pytest.mark.parametrize("order", ["in-order", "reversed"])
def test_a_waiting_note_can_go_to_either_card_of_its_name(
    tmp_path: pathlib.Path, order: str
) -> None:
    cards = [GUIDE_DUE_CARD, GUIDE_DUE_LAST]
    if order == "reversed":
        cards.reverse()
    last = cards.index(GUIDE_DUE_LAST)
    with client_in(tmp_path) as client:
        guide_rows(client)
        name = guide_note(client)
        page = read(client, "".join(cards))
        saved = client.post(
            "/parent/inbox/keep", data={**review_form(page), links_on(page, last)[0]: "1"}
        )
        note = store_of(client).capture(name)

    assert len(links_on(page, 0)) == len(links_on(page, 1)) == 1
    assert saved.status_code == 303
    assert note is not None
    assert note.assignment_id == GUIDE_LAST


def test_a_note_ticked_on_two_cards_for_different_homework_is_refused(
    tmp_path: pathlib.Path,
) -> None:
    with client_in(tmp_path) as client:
        guide_rows(client)
        name = guide_note(client)
        page = read(client, GUIDE_DUE_CARD + GUIDE_DUE_LAST)
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep",
            data={**review_form(page), links_on(page, 0)[0]: "1", links_on(page, 1)[0]: "1"},
        )
        after = tables(client)
        note = store_of(client).capture(name)

    assert refused.status_code == 422
    assert after == before
    assert note is not None
    assert note.outstanding


LINKS_UNREADABLE = (
    "The choices to link her notes could not be read, so nothing was saved. Look at them "
    "again below."
)


@pytest.mark.parametrize(
    "sent",
    [
        "an-offered-box-as-a-file",
        "an-offered-box-with-another-value",
        "a-box-not-offered",
        "a-box-on-a-card-not-shown",
        "a-note-on-two-cards",
    ],
)
def test_link_choices_that_cannot_be_read_are_refused_in_words_true_of_each(
    tmp_path: pathlib.Path, sent: str
) -> None:
    two_cards = sent == "a-note-on-two-cards"
    with client_in(tmp_path) as client:
        if two_cards:
            guide_rows(client)
        name = guide_note(client)
        page = read(client, GUIDE_DUE_CARD + GUIDE_DUE_LAST if two_cards else GUIDE_CARD)
        box = links_on(page, 0)[0]
        form: dict[str, str | list[str]] = {**review_form(page)}
        files = None
        if sent == "an-offered-box-as-a-file":
            files = {box: ("tick.txt", b"1", "text/plain")}
        elif sent == "an-offered-box-with-another-value":
            form[box] = "yes"
        elif sent == "a-box-not-offered":
            form["link-0-5"] = "1"
        elif sent == "a-box-on-a-card-not-shown":
            form["link-7-0"] = "1"
        else:
            form = {**form, box: "1", links_on(page, 1)[0]: "1"}
        before = tables(client), len(store_of(client).capture_history(name))
        refused = client.post("/parent/inbox/keep", data=form, files=files)
        after = tables(client), len(store_of(client).capture_history(name))
        # A file part is a form that could not be read, so the review is answered again from
        # the page that sent it.
        filed = sent == "an-offered-box-as-a-file"
        returned = {
            field: value
            for field, value in review_form(page if filed else refused.text).items()
            if not field.startswith("link-")
        }
        corrected = {**returned, box: "1"}
        saved = client.post("/parent/inbox/keep", data=corrected)
        once = tables(client), len(store_of(client).capture_history(name))
        again = client.post("/parent/inbox/keep", data=corrected)
        twice = tables(client), len(store_of(client).capture_history(name))
        note = store_of(client).capture(name)

    summary = re.search(r'<p class="problem"[^>]*id="problem-summary"[^>]*>(.*?)</p>', refused.text)
    assert after == before
    if filed:
        store_free_page(refused, status=400, heading="Nothing was saved", alert=NOTHING_SAVED)
    else:
        assert refused.status_code == 422
        assert returned["text"] == review_form(page)["text"]
        assert summary is not None
        assert html.unescape(summary.group(1)) == LINKS_UNREADABLE
    assert (saved.status_code, again.status_code) == (303, 303)
    assert once != before
    assert twice == once
    assert note is not None
    assert not note.outstanding


@pytest.mark.parametrize("beside", ["a-note-ticked", "another-card-answered"])
def test_an_identity_answer_sent_twice_with_the_same_value_saves_with_the_other_answers_given(
    tmp_path: pathlib.Path, beside: str
) -> None:
    """An identity answer sent twice with the same value, an injected duplicate submission, is
    that one answer: the paste saves with the other answers given beside it, and the same
    answers sent once afterwards write nothing more."""
    name = ""
    with client_in(tmp_path) as client:
        if beside == "a-note-ticked":
            two_guides(client)
            name = guide_note(client)
            page = read(client, GUIDE_MISSING)
            answer, kept = choice_value(GUIDE_COPY), links_on(page, 0)[0]
            form = {**review_form(page), "identity-0": [answer, answer], kept: "1"}
        else:
            hers(client)
            early, _ = school_rows(client, date(2026, 10, 1), date(2026, 10, 8))
            page = read(client, GUIDE_CARD + lab_card("10/15/2026"))
            answer, kept = DIFFERENT, "identity-1"
            form = {**review_form(page), "identity-0": [answer, answer], kept: choice_value(early)}
        before = tables(client)
        saved = client.post("/parent/inbox/keep", data=form)
        once = tables(client)
        again = client.post("/parent/inbox/keep", data={**form, "identity-0": answer})
        twice = tables(client)
        note = store_of(client).capture(name) if name else None

    assert (saved.status_code, again.status_code) == (303, 303)
    assert once != before
    assert twice == once
    assert (note is not None and not note.outstanding) == bool(name)


def test_repeated_cards_for_one_homework_offer_the_note_once(tmp_path: pathlib.Path) -> None:
    with client_in(tmp_path) as client:
        store_of(client).put_on_record([copy_of_the_guide(date(2026, 9, 9))], {})
        name = guide_note(client)
        page = read(client, GUIDE_DUE_CARD + GUIDE_DUE_NEXT_DAY)
        offered = [box for key in range(2) for box in links_on(page, key)]
        saved = client.post("/parent/inbox/keep", data={**review_form(page), offered[0]: "1"})
        store = store_of(client)
        note = store.capture(name)
        links = [event for event in store.capture_history(name) if event.operation == "link"]

    assert offered == ["link-0-0"]
    assert saved.status_code == 303
    assert note is not None
    assert note.assignment_id == GUIDE_COPY
    assert len(links) == 1


@pytest.mark.parametrize("day", [date(2026, 9, 11), None], ids=["with-a-day", "without-a-day"])
@pytest.mark.parametrize("target", ["not-on-record", "of-another-name"])
def test_a_paste_link_to_homework_it_cannot_join_writes_nothing(
    tmp_path: pathlib.Path, day: date | None, target: str
) -> None:
    from blossom.captures import CaptureConflict, HomeworkGone

    with client_in(tmp_path) as client:
        (lab,) = school_rows(client, date(2026, 10, 1))
        store = store_of(client)
        name = waiting_note(
            store, course="Health", title="Course Guide Due", text=GUIDE_WORDS, due_date=day
        )
        before = store.capture(name)
        events = len(store.capture_history(name))
        claims = tables(client)["date_claims"]
        now = store.instruction_moment()
        assert before is not None
        refused = store.link_capture_from_paste(
            name,
            target="assignment-missing" if target == "not-on-record" else lab,
            expected_revision=before.revision,
            basis="0" * 64,
            authored_by="parent",
            channel=SourceChannel.PARENT_ENTRY,
            now=now[0],
            today=now[1],
        )
        after = store.capture(name)
        events_after = len(store.capture_history(name))
        claims_after = tables(client)["date_claims"]

    assert isinstance(refused, HomeworkGone if target == "not-on-record" else CaptureConflict)
    assert after == before
    assert events_after == events
    assert claims_after == claims


@pytest.mark.parametrize("damage", ["a-broken-history", "homework-gone"])
def test_a_link_already_made_counts_as_made_only_while_it_reads_sound(
    tmp_path: pathlib.Path, damage: str
) -> None:
    with client_in(tmp_path) as client:
        name = guide_note(client)
        one = read(client, GUIDE_DUE_CARD)
        two = read(client, GUIDE_DUE_CARD + chr(10) + lab_card("10/15/2026"))
        first = client.post(
            "/parent/inbox/keep", data={**review_form(one), links_on(one, 0)[0]: "1"}
        )
        store = store_of(client)
        if damage == "a-broken-history":
            store._connection.execute(
                "DELETE FROM capture_events WHERE capture_id = ? AND revision = 1", (name,)
            )
        else:
            note = store.capture(name)
            assert note is not None
            store._connection.execute(
                "DELETE FROM assignments WHERE assignment_id = ?", (note.assignment_id,)
            )
        store._connection.commit()
        before = tables(client)
        refused = client.post(
            "/parent/inbox/keep", data={**review_form(two), links_on(two, 0)[0]: "1"}
        )
        after = tables(client)

    assert first.status_code == 303
    assert refused.status_code == (500 if damage == "a-broken-history" else 409)
    assert after == before
    assert "Course Guide Due" in html.unescape(refused.text)
