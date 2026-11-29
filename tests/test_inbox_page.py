# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The way in, on the family page: paste, review, save; type, review, save.

Nothing is written when the text is read; the review page says what saving
would do, week by week; the saving reads the text again and writes only
what the record lacks. A form that fails comes back with its fields as they
were. The text is synthetic, in the portal's shapes.
"""

import dataclasses
import html
import logging
import pathlib
import re
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from blossom.app import create_app
from blossom.clock import FrozenClock
from blossom.dependencies import STATE_ATTRIBUTE, ApplicationState
from blossom.household import COOKIE
from blossom.intake import NOTE_MAX_LENGTH, TEXT_MAX_LENGTH
from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.routes import inbox
from blossom.routes.inbox import (
    CHOOSE_ONE_TYPE,
    CLAIM_UNREADABLE,
    FAR_DUE_DATE,
    LONG_NOTE,
    LOOK_AGAIN,
    NEEDS_ANSWER,
    NEEDS_COURSE,
    NEEDS_TITLE,
    NOT_A_DUE_DATE,
    NOT_A_KIND,
    NOTHING_PASTED,
    STORE_REFUSED,
    TOO_LONG,
)
from blossom.routes.parent import PROBLEM_FIELDS
from blossom.settings import Settings
from blossom.stores.drafts import StoreBusy, WriterBusy
from blossom.stores.project_state import Assignment, AssignmentKind, UnreadableClaim
from tests.support import (
    SAME_ORIGIN,
    HangWatch,
    HeldByAnother,
    LockHeldByAnother,
    every_row,
    fixture_settings,
    given_the_focus,
    main_of,
    outside_earlier_work,
    refusing,
    refusing_coded,
    waiting_note,
    words,
)

PAGE = {"Accept": "text/html"}
HERS = "quiet mornings and loud music"
THEIRS = "the kitchen table at seven"
SUMMARY = """Homework for Wren

* 09/03/2026 - Thursday
08 Geometry - Assigned: Book Covers: (Due:09/08/2026)
Cover both books with paper.
* 09/04/2026 - Friday
Humanities - Due: Summer Reading - Log:
Spanish - Assigned: Binder, labeled dividers and lined paper check: (Due:09/11/2026)
"""
MOVED = "Homework for Wren\n- 09/10/2026 - Thursday\n08 Geometry - Due: Book Covers:\n"
EMAIL = "Assignments:\n09/09 08 Geometry - A: Homework/Classwork: Book Covers Grade: Missing\n"
SCHOOL_SAYS_MISSING = re.compile(
    r'<strong><a class="assignment-link" href="/student/assignments/[^"]+\?return_to=family" '
    r'aria-label="Book Covers, 08 Geometry">Book Covers</a>: '
    r"the school reports it missing\.</strong>"
)
"""The family page's line for the school's report, its title the link to the
assignment's details."""
WEEKLY = "Homework for Wren\n- 09/07/2026 - Monday\nMath - Due: Weekly practice:\n"
WEEKLY_AGAIN = "Homework for Wren\n- 09/14/2026 - Monday\nMath - Due: Weekly practice:\n"
ENTRY = {
    "course": "Spanish",
    "title": "Vocabulary list, unit two",
    "due_date": "2026-09-11",
    "assigned_on": "",
    "kind": "HOMEWORK",
    "note": "Ten words, both ways.",
}


def settings_in(tmp_path: pathlib.Path, **environ: str) -> Settings:
    """A household with nothing on record, its week pinned to the text's, state in ``tmp_path``."""
    return fixture_settings(
        **{
            "BLOSSOM_TODAY": "2026-09-07",
            "BLOSSOM_FIXTURE_PATH": "",
            "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
            **environ,
        }
    )


def state_of(client: TestClient) -> ApplicationState:
    state: ApplicationState = getattr(client.app.state, STATE_ATTRIBUTE)  # type: ignore[attr-defined]
    return state


def article_for(page: str, title: str) -> str:
    """The card on a page that names ``title``, from the title to the card's end."""
    return page.split(title, 1)[1].split("</article>", 1)[0]


SCHOOL_REPORTS_MISSING = '<span class="pill">The school reports this missing</span>'
"""A school channel's report that the work is missing, as a card of her week says it."""


def in_the_open(card: str) -> str:
    """A card of her week up to its Update fold: what it shows with every fold closed."""
    return card[: card.index('<details class="card-update"')]


def linked_from(client: TestClient, week: str, label: str, title: str) -> str:
    """The page her week's card for the assignment with this title leads to by its link with
    these words, Details or Read instructions, as the same reader gets it."""
    found = re.search(rf'href="([^"]+)" aria-label="{re.escape(label)}: {re.escape(title)}', week)
    assert found is not None, (label, title)
    answer = client.get(html.unescape(found.group(1)), headers=PAGE)
    assert answer.status_code == 200
    return answer.text


def said_by_the_school(page: str, text: str) -> bool:
    """Whether a page says these words as the school's own, in its line of that form."""
    said = rf'From the school[^:<]*: <q class="authored-text">{re.escape(text)}</q>'
    return re.search(said, page) is not None


def by_due(rows: list[Assignment]) -> list[Assignment]:
    return sorted(rows, key=lambda row: row.due_date or date.min)


def review_form(page: str) -> dict[str, str]:
    """The review form as a browser would send it back untouched: the hidden fields, each
    select's chosen option, and the text, read from the page itself."""
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page))
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]+)" selected>', body)
        assert chosen is not None, name
        fields[name] = chosen.group(1)
    text = re.search(r'<textarea name="text" hidden>(.*?)</textarea>', page, re.S)
    assert text is not None
    fields["text"] = html.unescape(text.group(1))
    return fields


def test_the_family_page_offers_the_paste_box_and_the_entry_form(tmp_path: pathlib.Path) -> None:
    with TestClient(create_app(settings_in(tmp_path)), headers=SAME_ORIGIN) as client:
        page = client.get("/parent", headers=PAGE).text

    assert '<a class="skip" href="#main">Skip to main content</a>' in page
    assert '<a href="/parent?add=1#add-assignments">Add assignments</a>' in page
    assert "<summary>Add assignments</summary>" in page
    assert "<h2>Paste school text</h2>" in page
    assert "<summary>See an example</summary>" in page
    assert '<label for="paste-text">School text</label>' in page
    assert 'action="/parent/inbox/read"' in page
    assert '<textarea id="paste-text" name="text"' in page
    assert ">Preview assignments</button>" in page
    assert '<h2 class="entry-heading" id="enter-one">Enter one assignment</h2>' in page
    assert 'action="/parent/inbox/enter"' in page
    assert 'id="entry-course" type="text" name="course"' in page
    assert '<label for="entry-due_date">Due date (optional)</label>' in page
    assert '<label for="entry-assigned_on">Assigned date (optional)</label>' in page
    assert '<select id="entry-kind" name="kind" aria-describedby="entry-kind-help">' in page
    assert f'name="note" rows="3" maxlength="{NOTE_MAX_LENGTH}"' in page
    assert "No open help requests." in page
    assert "No plans need your review." in page


def test_a_paste_is_reviewed_week_by_week_and_saved_only_when_asked(
    tmp_path: pathlib.Path,
) -> None:
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        shown = client.post("/parent/inbox/read", data={"text": SUMMARY})
        nothing_yet = client.get("/student/due-this-week", headers=PAGE).text
        kept = client.post("/parent/inbox/keep", data={"text": SUMMARY})
        family = client.get(kept.headers["location"], headers=PAGE).text
        hers = client.get("/student/due-this-week", headers=PAGE).text
        instructions = linked_from(client, hers, "Read instructions", "Book Covers")
        again = client.post("/parent/inbox/read", data={"text": SUMMARY}).text

    assert shown.status_code == 200
    assert "<h1>Review assign&shy;ments</h1>" in shown.text
    assert '<li aria-current="step"><strong>2. Review</strong></li>' in shown.text
    assert "3 assignments across 2 weeks:" in shown.text
    assert "3 new, 0 updates, 0 already saved." in shown.text
    assert "Nothing is saved until Save is pressed." in shown.text
    assert "<h2>Week of Monday, August 31, 2026</h2>" in shown.text
    assert "<h2>Week of Monday, September 7, 2026</h2>" in shown.text
    assert shown.text.index("August 31") < shown.text.index("September 7, 2026</h2>")
    assert shown.text.count('<span class="pill">New</span>') == 3
    covers = article_for(shown.text, "<h2>Book Covers</h2>")
    assert "Due Tuesday, September 8, 2026" in covers
    assert '<span class="source">Assigned Thursday, September 3, 2026</span>' in covers
    effect = (
        "Saved as a new assignment. The school&#39;s instruction is saved, apart from "
        "anyone&#39;s own note."
    )
    assert f'<p class="effect" data-base="{effect}">{effect}</p>' in covers
    assert '<option value="TASK" selected>Task</option>' in covers
    assert (
        'From the school: <q class="authored-text">Cover both books with paper.</q> '
        '<span class="source">New in this text; it applies. Read on the school\'s card for '
        "September 3.</span>"
    ) in covers
    assert "school portal (the assignment&#39;s own line): 2026-09-08" in covers
    assert "Read from line 4 of the text." in covers
    assert '<textarea name="text" hidden>' in shown.text
    assert ">Save 3 assignments</button>" in shown.text
    assert 'formaction="/parent/inbox/edit" formnovalidate>Edit</button>' in shown.text
    assert '<a class="cancel" href="/parent">Cancel import</a>' in shown.text
    assert "Book Covers" not in nothing_yet
    assert kept.status_code == 303
    assert kept.headers["location"] == "/parent?added=3&updated=0&unchanged=0"
    assert "3 added, 0 updated, 0 unchanged." in family
    assert "Book Covers" in hers
    assert said_by_the_school(instructions, "Cover both books with paper.")
    assert "Reported status:" not in article_for(hers, "Book Covers")
    assert "Entered by a parent." not in hers
    assert "Entered by a parent." not in instructions
    assert "Binder, labeled dividers and lined paper check" in hers
    assert "Summer Reading - Log" not in outside_earlier_work(hers)
    assert again.count('<span class="pill">Already saved</span>') == 3
    assert "0 new, 0 updates, 3 already saved." in again
    assert "Everything here is saved already; there is nothing to save." in again
    assert (
        '<button type="submit" class="primary" data-unchanged-label="Save 0 assignments" '
        'data-changed-label="Save changes">Save changes</button>'
    ) in again


def test_an_entry_by_hand_is_reviewed_then_saved_as_the_familys_own(
    tmp_path: pathlib.Path,
) -> None:
    undated = {**ENTRY, "title": "Song lyrics, memorized", "due_date": "", "note": ""}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        shown = client.post("/parent/inbox/enter", data=ENTRY)
        kept = client.post("/parent/inbox/keep", data=ENTRY)
        family = client.get(kept.headers["location"], headers=PAGE).text
        hers = client.get("/student/due-this-week", headers=PAGE).text
        details = linked_from(client, hers, "Details", "Vocabulary list, unit two")
        twice = client.post("/parent/inbox/keep", data=ENTRY)
        nothing_new = client.get(twice.headers["location"], headers=PAGE).text
        no_date = client.post("/parent/inbox/enter", data=undated)
        kept_undated = client.post("/parent/inbox/keep", data=undated)
        rows = {row.title: row for row in state_of(client).project_state.all_assignments()}

    assert shown.status_code == 200
    assert "1 assignment across 1 week:" in shown.text
    assert "Week of Monday, September 7, 2026" in shown.text
    assert "family entry: 2026-09-11" in shown.text
    assert "Your note: <q>Ten words, both ways.</q>" in shown.text
    assert '<p class="note">Entered by a parent.</p>' in shown.text
    assert '<input type="hidden" name="title" value="Vocabulary list, unit two">' in shown.text
    assert ">Save 1 assignment</button>" in shown.text
    assert kept.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    assert "1 added, 0 updated, 0 unchanged." in family
    assert "Vocabulary list, unit two" in hers
    assert "A parent wrote: <q>Ten words, both ways.</q>" in details
    assert '<p class="source">Entered by a parent.</p>' in details
    assert twice.headers["location"] == "/parent?added=0&updated=0&unchanged=1"
    assert "Nothing to save: everything read was saved already (1 unchanged)." in nothing_new
    assert "<h2>No due date yet</h2>" in no_date.text
    assert "No due date given" in no_date.text
    assert kept_undated.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    assert rows["Song lyrics, memorized"].due_date is None
    assert rows["Song lyrics, memorized"].origins == {
        "record": SourceChannel.PARENT_ENTRY,
        "kind": SourceChannel.PARENT_ENTRY,
    }


def test_a_form_that_fails_comes_back_filled_with_the_field_named(
    tmp_path: pathlib.Path,
) -> None:
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        empty = client.post("/parent/inbox/read", data={"text": "   "})
        long_text = client.post("/parent/inbox/read", data={"text": "x" * (TEXT_MAX_LENGTH + 1)})
        no_title = client.post(
            "/parent/inbox/enter", data={"course": "Spanish", "note": "keep this note"}
        )
        no_course = client.post("/parent/inbox/enter", data={"title": "Vocabulary list"})
        far = client.post(
            "/parent/inbox/enter",
            data={"course": "Spanish", "title": "Vocabulary list", "due_date": "2030-01-01"},
        )
        bad_date = client.post(
            "/parent/inbox/enter",
            data={"course": "Spanish", "title": "Vocabulary list", "due_date": "next friday"},
        )
        bad_kind = client.post(
            "/parent/inbox/enter",
            data={"course": "Spanish", "title": "Vocabulary list", "kind": "CHORE"},
        )
        long_note = client.post(
            "/parent/inbox/enter",
            data={"course": "Spanish", "title": "Vocabulary list", "note": "n" * 501},
        )
        odd = client.get("/parent?added=%C2%B2", headers=PAGE)
        huge = client.get("/parent?added=" + "9" * 5000, headers=PAGE)
        below_zero = client.get("/parent?added=-1&updated=0&unchanged=0", headers=PAGE)

    assert empty.status_code == 422
    assert NOTHING_PASTED in empty.text
    assert 'id="paste-text" name="text"' in empty.text
    assert 'aria-invalid="true" aria-describedby="problem" autofocus' in empty.text
    assert '<a href="#paste-text">Go to the field.</a>' in empty.text
    assert 'id="add-assignments" open>' in empty.text
    assert TOO_LONG in long_text.text
    assert no_title.status_code == 422
    assert NEEDS_TITLE in no_title.text
    assert 'name="course" maxlength="60" placeholder="As the portal names it" value="Spanish"' in (
        no_title.text
    )
    assert ">keep this note</textarea>" in no_title.text
    assert 'id="entry-title" type="text" name="title"' in no_title.text
    assert 'value="" aria-invalid="true" aria-describedby="problem" autofocus>' in no_title.text
    assert NEEDS_COURSE in no_course.text
    assert FAR_DUE_DATE in far.text
    assert 'value="2030-01-01" aria-invalid="true"' in far.text
    assert NOT_A_DUE_DATE in bad_date.text
    assert NOT_A_KIND in bad_kind.text
    assert LONG_NOTE in long_note.text
    assert odd.status_code == 200
    assert huge.status_code == 200
    assert " added, " not in odd.text
    assert " added, " not in huge.text
    assert below_zero.status_code == 200
    assert "-1 added" not in below_zero.text
    assert " added, " not in below_zero.text


FIELD_PROBLEMS = {
    "text": ("/parent/inbox/read", {"text": "   "}, "paste-text"),
    "course": ("/parent/inbox/enter", {"title": "Vocabulary list"}, "entry-course"),
    "title": ("/parent/inbox/enter", {"course": "Spanish"}, "entry-title"),
    "assigned_on": (
        "/parent/inbox/enter",
        {"course": "Spanish", "title": "Vocabulary list", "assigned_on": "last monday"},
        "entry-assigned_on",
    ),
    "due_date": (
        "/parent/inbox/enter",
        {"course": "Spanish", "title": "Vocabulary list", "due_date": "next friday"},
        "entry-due_date",
    ),
    "kind": (
        "/parent/inbox/enter",
        {"course": "Spanish", "title": "Vocabulary list", "kind": "CHORE"},
        "entry-kind",
    ),
    "note": (
        "/parent/inbox/enter",
        {"course": "Spanish", "title": "Vocabulary list", "note": "n" * 501},
        "entry-note",
    ),
}


def opening_tag(page: str, control: str) -> str:
    """The opening tag of the one input, select or text box on the page with this id."""
    tags: list[str] = re.findall(rf'<(?:input|select|textarea) id="{control}"[^>]*>', page)
    assert len(tags) == 1, control
    return tags[0]


def test_each_label_of_the_entry_form_is_in_one_group_with_its_field_and_its_help(
    tmp_path: pathlib.Path,
) -> None:
    """In the entry form's markup a label, its control and the help under it are one group,
    in that order, and no label stands outside a group. The due date's input and the type's
    select each name the help text of their own group, in their own tag, and no other tag
    names it: alone as the page arrives and when the other of the two is refused, and after
    the problem line, with the mark and the focus, when they are the one refused."""
    refusals = {
        "due_date": {"course": "Spanish", "title": "Vocabulary list", "due_date": "next friday"},
        "kind": {"course": "Spanish", "title": "Vocabulary list", "kind": "CHORE"},
    }
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        page = client.get("/parent", headers=PAGE).text
        refused = {
            name: client.post("/parent/inbox/enter", data=data).text
            for name, data in refusals.items()
        }

    form = page.split('action="/parent/inbox/enter"', 1)[1].split("</form>", 1)[0]
    groups = re.findall(r'<div class="field(?: span-all)?">(.*?)</div>', form, re.S)
    inside = [re.findall(r"<(label|input|select|textarea|p)\b", group) for group in groups]
    assert inside == [
        ["label", "input"],
        ["label", "input"],
        ["label", "input"],
        ["label", "input", "p"],
        ["label", "select", "p"],
        ["label", "textarea"],
    ]
    assert re.findall(r'<label for="([^"]+)"', form) == re.findall(
        r'<(?:input|select|textarea) id="([^"]+)"', form
    )
    assert "<label" not in re.sub(
        r'<div class="field(?: span-all)?">.*?</div>', "", form, flags=re.S
    )
    for name in ("due_date", "kind"):
        control, help_text = f"entry-{name}", f"entry-{name}-help"
        assert form.count(f'<p class="helper" id="{help_text}">') == 1
        holding = [group for group in groups if f'id="{help_text}"' in group]
        assert len(holding) == 1
        assert f' id="{control}"' in holding[0]
        other = "kind" if name == "due_date" else "due_date"
        for shown in (page, refused[other]):
            tag = opening_tag(shown, control)
            assert re.findall(r'aria-describedby="([^"]*)"', tag) == [help_text]
            assert "aria-invalid" not in tag
            assert "autofocus" not in tag
        tag = opening_tag(refused[name], control)
        assert re.findall(r'aria-describedby="([^"]*)"', tag) == [f"problem {help_text}"]
        assert ' aria-invalid="true"' in tag
        assert tag.endswith(" autofocus>")
        assert refused[name].count(' id="problem"') == 1
        for shown in (page, *refused.values()):
            named = re.findall(r'aria-describedby="([^"]*)"', shown)
            assert len([ids for ids in named if help_text in ids.split()]) == 1


@pytest.mark.parametrize("field", list(FIELD_PROBLEMS))
def test_a_problem_with_a_field_gives_the_focus_to_that_field_alone(
    field: str, tmp_path: pathlib.Path
) -> None:
    """Each field of Add assignments a problem can name is on the family page, marked, and is
    the one place the refusal gives the focus to: the problem line takes none beside it, and
    keeps its link to the field."""
    path, data, box = FIELD_PROBLEMS[field]
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        refused = client.post(path, data=data)

    assert refused.status_code == 422
    assert given_the_focus(refused.text) == [box]
    assert f'<a href="#{box}">Go to the field.</a>' in refused.text
    assert sorted(FIELD_PROBLEMS) == sorted(PROBLEM_FIELDS)


def test_text_that_cannot_be_read_is_listed_by_line_and_can_be_edited(
    tmp_path: pathlib.Path,
) -> None:
    text = "A stray line nobody expected\nMath - Assigned: Worksheet: (Due:TBD)\n"
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        stray = client.post("/parent/inbox/read", data={"text": text})
        back = client.post("/parent/inbox/edit", data={"text": text})
        back_to_entry = client.post("/parent/inbox/edit", data=ENTRY)

    assert stray.status_code == 200
    assert "Nothing in the text was read as an assignment." in stray.text
    assert '<h2 id="needs-review">Text that needs review</h2>' in stray.text
    assert '<span class="line-number">Line 1:</span> <code>A stray line nobody expected</code>' in (
        stray.text
    )
    assert "<code>Math - Assigned: Worksheet: (Due:TBD)</code>" in stray.text
    assert ">Save " not in stray.text
    assert ">Edit the text</button>" in stray.text
    assert back.status_code == 200
    assert "<h1>Family review</h1>" in back.text
    assert 'id="add-assignments" open>' in back.text
    assert ">A stray line nobody expected\nMath - Assigned" in back.text
    assert 'value="Vocabulary list, unit two"' in back_to_entry.text
    assert ">Ten words, both ways.</textarea>" in back_to_entry.text


def test_a_later_date_for_a_saved_assignment_is_shown_beside_it_and_saved_as_evidence(
    tmp_path: pathlib.Path,
) -> None:
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": SUMMARY})
        shown = client.post("/parent/inbox/read", data={"text": MOVED}).text
        kept = client.post("/parent/inbox/keep", data={"text": MOVED})
        family = client.get(kept.headers["location"], headers=PAGE).text
        state = state_of(client)
        covers = next(
            row for row in state.project_state.all_assignments() if row.title == "Book Covers"
        )
        claims = state.project_state.deadline_records(covers.assignment_id)

    assert '<span class="pill">Saved; adds a date to review</span>' in shown
    assert '<dl class="compare">' in shown
    assert "<dt>Saved due date</dt>" in shown
    assert "<dd>Tuesday, September 8, 2026</dd>" in shown
    assert "<dt>Pasted due date</dt>" in shown
    assert "Thursday, September 10, 2026 (school portal (the day&#39;s header): 2026-09-10)" in (
        shown
    )
    assert "beside the saved date, which stays" in shown
    assert "Saving adds 0 and updates 1; the other 0 stay as they are." in shown
    assert kept.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert "0 added, 1 updated, 0 unchanged." in family
    assert covers.due_date == date(2026, 9, 8)
    assert [said.asserted_value for said in claims] == ["2026-09-08", "2026-09-10"]


def test_repeated_work_is_a_question_on_the_page_and_the_answer_replayed_changes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": WEEKLY})
        asked = client.post("/parent/inbox/read", data={"text": WEEKLY_AGAIN}).text
        unanswered = client.post("/parent/inbox/keep", data={"text": WEEKLY_AGAIN})
        answered = client.post(
            "/parent/inbox/keep", data={"text": WEEKLY_AGAIN, "occurrence-0": "new"}
        )
        rows = state_of(client).project_state.all_assignments()
        replayed = client.post(
            "/parent/inbox/keep", data={"text": WEEKLY_AGAIN, "occurrence-0": "new"}
        )
        rows_after = state_of(client).project_state.all_assignments()

    assert '<span class="pill">Needs your answer</span>' in asked
    assert "1 needs your answer." in asked
    assert "<legend>Which is it?</legend>" in asked
    assert '<input type="radio" name="occurrence-0" value="update">' in asked
    assert '<input type="radio" name="occurrence-0" value="new">' in asked
    assert "<dt>Saved due date</dt>" in asked
    assert "Answer the question above, then save." in asked
    assert ">Save 1 assignment</button>" in asked
    assert unanswered.status_code == 200
    assert LOOK_AGAIN in unanswered.text
    assert answered.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    assert [row.title for row in rows] == ["Weekly practice", "Weekly practice"]
    assert len({row.assignment_id for row in rows}) == 2
    assert replayed.headers["location"] == "/parent?added=0&updated=0&unchanged=1"
    assert len(rows_after) == 2


def test_the_type_is_the_parents_to_correct_on_the_page_and_on_the_entry_form(
    tmp_path: pathlib.Path,
) -> None:
    """A type chosen on a card is kept as the parent's; a saved row's card still offers the
    choice; and the type typed with an entry corrects a saved row."""
    retyped = {**ENTRY, "kind": "TASK"}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        corrected = client.post(
            "/parent/inbox/keep", data={"text": SUMMARY, "kind-0": "HOMEWORK", "kind-1": "TASK"}
        )
        again = client.post("/parent/inbox/read", data={"text": SUMMARY}).text
        changed_on_the_page = client.post(
            "/parent/inbox/keep",
            data={"text": SUMMARY, "kind-1": "HOMEWORK", "suggested-1": "TASK"},
        )
        client.post("/parent/inbox/keep", data=ENTRY)
        shown = client.post("/parent/inbox/enter", data=retyped).text
        kept = client.post("/parent/inbox/keep", data=retyped)
        rows = {row.title: row for row in state_of(client).project_state.all_assignments()}

    assert corrected.headers["location"] == "/parent?added=3&updated=0&unchanged=0"
    assert '<select name="kind-0" data-saved="HOMEWORK">' in again
    assert 'data-changed-label="Save changes"' in again
    assert "As saved; change it if it is wrong." in again
    assert changed_on_the_page.headers["location"] == "/parent?added=0&updated=1&unchanged=2"
    assert '<span class="pill">Saved; adds the type</span>' in shown
    assert "The type becomes task, as chosen." in shown
    assert ">Save 1 assignment</button>" in shown
    assert kept.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert rows["Book Covers"].kind is AssignmentKind.HOMEWORK
    assert rows["Book Covers"].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert rows["Summer Reading - Log"].kind is AssignmentKind.HOMEWORK
    assert rows["Binder, labeled dividers and lined paper check"].kind is AssignmentKind.TASK
    assert rows["Binder, labeled dividers and lined paper check"].origins["kind"] is (
        SourceChannel.LMS
    )
    assert rows["Vocabulary list, unit two"].kind is AssignmentKind.TASK
    assert rows["Vocabulary list, unit two"].origins["kind"] is SourceChannel.PARENT_ENTRY


def save_press(page: str) -> str:
    """The review's Save button as the page writes it, before any script runs."""
    found = re.search(r'<button type="submit" class="primary[^"]*"[^>]*>[^<]*</button>', page)
    assert found is not None
    return found.group(0)


def test_a_saved_rows_type_is_corrected_with_scripts_off_and_an_untouched_press_changes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    """When everything read is saved already, the page still offers a Save press a browser can
    send without scripts, so a type changed on a card is saved; the same press with nothing
    changed saves nothing, and the page shows done only through the script."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data={"text": SUMMARY}).status_code == 303
        before = {row.title: row for row in state_of(client).project_state.all_assignments()}
        again = client.post("/parent/inbox/read", data={"text": SUMMARY}).text
        form = review_form(again)
        untouched = client.post("/parent/inbox/keep", data=form)
        unchanged = {row.title: row for row in state_of(client).project_state.all_assignments()}
        changed = client.post("/parent/inbox/keep", data={**form, "kind-1": "TASK"})
        after = {row.title: row for row in state_of(client).project_state.all_assignments()}

    press = save_press(again)
    assert "disabled" not in press
    assert ">Save changes</button>" in press
    assert 'data-unchanged-label="Save 0 assignments"' in press
    assert "Everything here is saved already; there is nothing to save." in again
    assert form["kind-1"] == "HOMEWORK"
    assert untouched.headers["location"] == "/parent?added=0&updated=0&unchanged=3"
    assert unchanged == before
    assert changed.headers["location"] == "/parent?added=0&updated=1&unchanged=2"
    assert len(after) == 3
    assert after["Summer Reading - Log"].kind is AssignmentKind.TASK
    assert after["Summer Reading - Log"].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert {title: row for title, row in after.items() if title != "Summer Reading - Log"} == {
        title: row for title, row in before.items() if title != "Summer Reading - Log"
    }


SCRIPT = pathlib.Path(inbox.__file__).parents[1] / "static" / "blossom.js"
SHOWN_AS_DONE = """\
  var unchanged = review ? review.querySelector("button.primary[data-unchanged-label]") : null;

  function reconcile() {
    var restored = Array.prototype.some.call(
      review.querySelectorAll("select[name^='kind-']"),
      function (select) {
        var shown = select.querySelector("option[selected]");
        return shown !== null && select.value !== shown.value;
      }
    );
    unchanged.disabled = !restored;
    unchanged.classList.toggle("done", !restored);
    if (restored) {
      unchanged.removeAttribute("aria-disabled");
      unchanged.textContent = unchanged.dataset.changedLabel;
    } else {
      unchanged.setAttribute("aria-disabled", "true");
      unchanged.textContent = unchanged.dataset.unchangedLabel;
    }
  }

  if (unchanged) {
    reconcile();
    window.addEventListener("pageshow", reconcile);
  }
"""
"""The script's part in the offered Save press, whole: when it first runs and again when the
page is shown, after the browser restores a Type, it shows the press as done in the words the
page gave it while every Type reads as the page wrote it, and as "Save changes" once one
differs."""


def test_only_the_script_shows_the_offered_save_press_as_done() -> None:
    """The page's own press is never disabled; the script alone marks it done, once, and the
    review's one change listener hands it back as "Save changes"."""
    script = SCRIPT.read_text(encoding="utf-8")

    assert script.count(SHOWN_AS_DONE) == 1
    assert script.count("data-unchanged-label") == 1
    assert script.count("reconcile") == 3
    assert script.count('review.querySelector("button.primary[disabled]")') == 1
    assert script.count("button.dataset.changedLabel") == 1


SAVED_WEEK = "Tuesday 9/1/2026\nMath\nDue: Weekly practice:\n"
TWO_WEEKS_OF_PRACTICE = (
    "Tuesday 9/8/2026\nMath\nDue: Weekly practice:\n\n"
    "Tuesday 9/15/2026\nMath\nDue: Weekly practice:\n"
)


def test_a_type_chosen_on_a_folded_card_is_saved_and_shown_the_next_time(
    tmp_path: pathlib.Path,
) -> None:
    """The later of two cards gets Task and "the same assignment"; the one row saved is a
    task, a later preview of that card shows Task selected, and sending the same form again
    changes nothing."""
    form = {
        "text": TWO_WEEKS_OF_PRACTICE,
        "occurrence-1": "update",
        "kind-0": "HOMEWORK",
        "suggested-0": "HOMEWORK",
        "kind-1": "TASK",
        "suggested-1": "HOMEWORK",
    }
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        kept = client.post("/parent/inbox/keep", data=form)
        rows = state_of(client).project_state.all_assignments()
        later = client.post(
            "/parent/inbox/read", data={"text": TWO_WEEKS_OF_PRACTICE.split("\n\n")[1]}
        ).text
        replayed = client.post("/parent/inbox/keep", data=form)
        rows_after = state_of(client).project_state.all_assignments()

    assert kept.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [(date(2026, 9, 15), AssignmentKind.TASK)]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY
    card = article_for(later, "<h2>Weekly practice</h2>")
    assert '<span class="pill">Already saved</span>' in card
    assert '<option value="TASK" selected>Task</option>' in card
    assert 'data-saved="TASK"' in card
    assert replayed.headers["location"] == "/parent?added=0&updated=0&unchanged=1"
    assert rows_after == rows


def test_a_type_chosen_on_one_card_about_a_saved_row_is_not_undone_by_the_other(
    tmp_path: pathlib.Path,
) -> None:
    """Both cards say the same assignment moved; the first is changed to Task and the second
    is left as the page showed it. The one row updated is a task, with or without the page's
    own note of what it showed, whichever card carries the change, and the same form sent
    again changes nothing."""
    both = {"text": TWO_WEEKS_OF_PRACTICE, "occurrence-0": "update", "occurrence-1": "update"}
    as_the_probe_sends_it = {**both, "kind-0": "TASK", "kind-1": "HOMEWORK"}
    as_the_page_sends_it = {
        **as_the_probe_sends_it,
        "suggested-0": "HOMEWORK",
        "suggested-1": "HOMEWORK",
    }
    on_the_second = {
        **both,
        "kind-0": "HOMEWORK",
        "kind-1": "TASK",
        "suggested-0": "HOMEWORK",
        "suggested-1": "HOMEWORK",
    }
    outcomes: dict[str, tuple[str, list[Assignment], str]] = {}
    for name, form in {
        "probe": as_the_probe_sends_it,
        "page": as_the_page_sends_it,
        "second": on_the_second,
    }.items():
        with TestClient(
            create_app(settings_in(tmp_path / name)), follow_redirects=False, headers=SAME_ORIGIN
        ) as client:
            client.post("/parent/inbox/keep", data={"text": SAVED_WEEK})
            kept = client.post("/parent/inbox/keep", data=form)
            rows = state_of(client).project_state.all_assignments()
            replayed = client.post("/parent/inbox/keep", data=form)
            outcomes[name] = (kept.headers["location"], rows, replayed.headers["location"])

    for name, (saved_to, rows, replayed_to) in outcomes.items():
        assert saved_to == "/parent?added=0&updated=1&unchanged=0", name
        assert [(row.due_date, row.kind) for row in rows] == [
            (date(2026, 9, 15), AssignmentKind.TASK)
        ], name
        assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY, name
        assert replayed_to == "/parent?added=0&updated=0&unchanged=1", name


THREE_WEEKS_OF_PRACTICE = (
    TWO_WEEKS_OF_PRACTICE + "\nTuesday 9/22/2026\nMath\nDue: Weekly practice:\n"
)


def test_a_choice_survives_a_page_returned_for_an_unanswered_question(
    tmp_path: pathlib.Path,
) -> None:
    """The first card is changed to Task and the page is saved with the second card's
    question left open, twice. Each returned page shows Task chosen and knows it was a
    choice; answering the question then saves a task, the next preview shows Task, the
    same form sent again changes nothing, and the row is a task after a restart."""
    settings = settings_in(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        preview = client.post("/parent/inbox/read", data={"text": TWO_WEEKS_OF_PRACTICE}).text
        form = {**review_form(preview), "kind-0": "TASK"}
        returned = client.post("/parent/inbox/keep", data=form)
        again = client.post("/parent/inbox/keep", data=review_form(returned.text))
        answered = {**review_form(again.text), "occurrence-1": "update"}
        saved = client.post("/parent/inbox/keep", data=answered)
        rows = state_of(client).project_state.all_assignments()
        later = client.post(
            "/parent/inbox/read", data={"text": TWO_WEEKS_OF_PRACTICE.split("\n\n")[1]}
        ).text
        replayed = client.post("/parent/inbox/keep", data=answered)
    with TestClient(create_app(settings), headers=SAME_ORIGIN) as restarted:
        after_restart = state_of(restarted).project_state.all_assignments()

    assert review_form(preview)["suggested-0"] == "HOMEWORK"
    assert "asked-1" in review_form(preview)
    for page in (returned, again):
        assert page.status_code == 200
        assert NEEDS_ANSWER in page.text
        assert LOOK_AGAIN not in page.text
        fields = review_form(page.text)
        assert (fields["kind-0"], fields["suggested-0"]) == ("TASK", "HOMEWORK")
        assert "asked-1" in fields
        assert "The type becomes task, as chosen." in article_for(
            page.text, "<h2>Weekly practice</h2>"
        )
    assert saved.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [(date(2026, 9, 15), AssignmentKind.TASK)]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert review_form(later)["kind-0"] == "TASK"
    assert review_form(later)["suggested-0"] == "TASK"
    assert replayed.headers["location"] == "/parent?added=0&updated=0&unchanged=1"
    assert after_restart == rows


def test_a_folded_cards_answers_travel_with_a_returned_page(tmp_path: pathlib.Path) -> None:
    """Three cards a week apart. The second is folded into the first with Task chosen on
    it; the third's question is left open. The returned page carries the fold and the
    choice as hidden fields, and answering the third saves one task with both dates and
    one new row, nothing lost."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        preview = client.post("/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE}).text
        first = {**review_form(preview), "occurrence-1": "update", "kind-1": "TASK"}
        returned = client.post("/parent/inbox/keep", data=first)
        carried = review_form(returned.text)
        saved = client.post("/parent/inbox/keep", data={**carried, "occurrence-2": "new"})
        state = state_of(client)
        rows = by_due(state.project_state.all_assignments())
        claims = state.project_state.deadline_records(rows[0].assignment_id)

    assert {"asked-1", "asked-2"} <= set(review_form(preview))
    assert returned.status_code == 200
    assert NEEDS_ANSWER in returned.text
    assert "1 card folded into the card for the same assignment, as you said." in returned.text
    assert (carried["occurrence-1"], carried["kind-1"], carried["suggested-1"]) == (
        "update",
        "TASK",
        "HOMEWORK",
    )
    assert carried["kind-0"] == "TASK"
    assert "asked-2" in carried
    assert "<h2>Weekly practice</h2>" in returned.text
    assert returned.text.count("<h2>Weekly practice</h2>") == 2
    assert saved.headers["location"] == "/parent?added=2&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [
        (date(2026, 9, 15), AssignmentKind.TASK),
        (date(2026, 9, 22), AssignmentKind.HOMEWORK),
    ]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert [said.asserted_value for said in claims] == ["2026-09-08", "2026-09-15"]


def test_a_change_back_to_the_suggested_type_is_a_choice_too(tmp_path: pathlib.Path) -> None:
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post(
            "/parent/inbox/keep",
            data={"text": SAVED_WEEK, "kind-0": "TASK", "suggested-0": "HOMEWORK"},
        )
        preview = client.post("/parent/inbox/read", data={"text": SAVED_WEEK}).text
        back = client.post(
            "/parent/inbox/keep", data={**review_form(preview), "kind-0": "HOMEWORK"}
        )
        row = state_of(client).project_state.all_assignments()[0]

    assert review_form(preview)["suggested-0"] == "TASK"
    assert back.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert row.kind is AssignmentKind.HOMEWORK
    assert row.origins["kind"] is SourceChannel.PARENT_ENTRY


def test_a_question_the_record_raised_since_the_page_is_said_apart(
    tmp_path: pathlib.Path,
) -> None:
    """A page with no question is made; another saving puts the week before on record; the
    page sent back now meets a question it never put, and says the record changed."""
    later_week = TWO_WEEKS_OF_PRACTICE.split("\n\n")[1]
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        preview = client.post("/parent/inbox/read", data={"text": later_week}).text
        client.post("/parent/inbox/keep", data={"text": SAVED_WEEK})
        returned = client.post("/parent/inbox/keep", data=review_form(preview))

    assert "asked-0" not in review_form(preview)
    assert returned.status_code == 200
    assert LOOK_AGAIN in returned.text
    assert NEEDS_ANSWER not in returned.text


def test_a_select_left_as_the_page_showed_it_is_no_answer(tmp_path: pathlib.Path) -> None:
    """A page is made; the row is corrected from elsewhere; the page's form, sent back with
    its select untouched, changes nothing, and the correction stands. The notice for cards
    choosing different types is the page's own words."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": SAVED_WEEK})
        stale_page = client.post("/parent/inbox/read", data={"text": SAVED_WEEK}).text
        client.post(
            "/parent/inbox/keep",
            data={"text": SAVED_WEEK, "kind-0": "TASK", "suggested-0": "HOMEWORK"},
        )
        stale = client.post("/parent/inbox/keep", data=review_form(stale_page))
        rows = state_of(client).project_state.all_assignments()

    assert review_form(stale_page)["kind-0"] == "HOMEWORK"
    assert review_form(stale_page)["shown-0"] == "HOMEWORK"
    assert stale.headers["location"] == "/parent?added=0&updated=0&unchanged=1"
    assert rows[0].kind is AssignmentKind.TASK
    assert "Pick one type for it" in CHOOSE_ONE_TYPE


FOUR_WEEKS_OF_PRACTICE = (
    THREE_WEEKS_OF_PRACTICE + "\nTuesday 9/29/2026\nMath\nDue: Weekly practice:\n"
)


def test_an_edit_to_the_card_shown_stands_over_a_folded_cards_choice(
    tmp_path: pathlib.Path,
) -> None:
    """Task is chosen on the second card, folded into the first; the page comes back for
    the third card's question, twice, showing the merged card as a task. The parent sets
    that card back to Homework and answers. The row is homework, as the parent's own
    choice; the next preview shows Homework; the same form sent again changes nothing; and
    a restart finds the same rows and claims."""
    settings = settings_in(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        preview = client.post("/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE}).text
        first = {**review_form(preview), "occurrence-1": "update", "kind-1": "TASK"}
        returned = client.post("/parent/inbox/keep", data=first)
        again = client.post("/parent/inbox/keep", data=review_form(returned.text))
        revised = {**review_form(again.text), "kind-0": "HOMEWORK", "occurrence-2": "new"}
        saved = client.post("/parent/inbox/keep", data=revised)
        state = state_of(client)
        rows = by_due(state.project_state.all_assignments())
        claims = [state.project_state.deadline_records(row.assignment_id) for row in rows]
        later = client.post(
            "/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE.split("\n\n")[1]}
        ).text
        replayed = client.post("/parent/inbox/keep", data=revised)
    with TestClient(create_app(settings), headers=SAME_ORIGIN) as restarted:
        after_restart = by_due(state_of(restarted).project_state.all_assignments())

    for page in (returned, again):
        fields = review_form(page.text)
        assert (fields["kind-0"], fields["shown-0"], fields["suggested-0"]) == (
            "TASK",
            "TASK",
            "HOMEWORK",
        )
        assert (fields["suggested-1"], fields["folded-1"]) == ("HOMEWORK", "0")
        assert "asked-2" in fields
        assert "1 card folded into the card for the same assignment, as you said." in page.text
    assert saved.headers["location"] == "/parent?added=2&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [
        (date(2026, 9, 15), AssignmentKind.HOMEWORK),
        (date(2026, 9, 22), AssignmentKind.HOMEWORK),
    ]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert rows[1].origins["kind"] is SourceChannel.LMS
    assert [[said.asserted_value for said in each] for each in claims] == [
        ["2026-09-08", "2026-09-15"],
        ["2026-09-22"],
    ]
    assert (review_form(later)["kind-0"], review_form(later)["suggested-0"]) == (
        "HOMEWORK",
        "HOMEWORK",
    )
    assert replayed.headers["location"] == "/parent?added=0&updated=0&unchanged=2"
    assert after_restart == rows


def test_a_change_back_to_the_suggestion_stays_the_parents_through_another_return(
    tmp_path: pathlib.Path,
) -> None:
    """Task is chosen on the second card and folded; the page comes back; the merged card
    is set back to Homework and the page comes back again, unanswered; the question is
    answered on that page. The row is homework and the type is the parent's, as it would
    be had the answer come with the change; the second return costs nothing. A card left as
    suggested through the same returns stays the school's."""
    settings = settings_in(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        preview = client.post("/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE}).text
        first = {**review_form(preview), "occurrence-1": "update", "kind-1": "TASK"}
        returned = client.post("/parent/inbox/keep", data=first)
        reverted = client.post(
            "/parent/inbox/keep", data={**review_form(returned.text), "kind-0": "HOMEWORK"}
        )
        carried = review_form(reverted.text)
        saved = client.post("/parent/inbox/keep", data={**carried, "occurrence-2": "new"})
        rows = by_due(state_of(client).project_state.all_assignments())
    with TestClient(create_app(settings), headers=SAME_ORIGIN) as restarted:
        after_restart = by_due(state_of(restarted).project_state.all_assignments())
    untouched = settings_in(tmp_path / "untouched")
    with TestClient(create_app(untouched), follow_redirects=False, headers=SAME_ORIGIN) as client:
        preview = client.post("/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE}).text
        once = client.post(
            "/parent/inbox/keep", data={**review_form(preview), "occurrence-1": "update"}
        )
        twice = client.post("/parent/inbox/keep", data=review_form(once.text))
        left = review_form(twice.text)
        saved_untouched = client.post("/parent/inbox/keep", data={**left, "occurrence-2": "new"})
        untouched_rows = by_due(state_of(client).project_state.all_assignments())

    assert reverted.status_code == 200
    assert (carried["kind-0"], carried["shown-0"], carried["suggested-0"]) == (
        "HOMEWORK",
        "HOMEWORK",
        "HOMEWORK",
    )
    assert carried["chosen-0"] == "1"
    assert saved.headers["location"] == "/parent?added=2&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [
        (date(2026, 9, 15), AssignmentKind.HOMEWORK),
        (date(2026, 9, 22), AssignmentKind.HOMEWORK),
    ]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert after_restart == rows
    assert "chosen-0" not in left
    assert saved_untouched.headers["location"] == "/parent?added=2&updated=0&unchanged=0"
    assert [row.origins["kind"] for row in untouched_rows] == [
        SourceChannel.LMS,
        SourceChannel.LMS,
    ]


def test_the_card_shown_can_be_set_after_a_fold_left_it_as_suggested(
    tmp_path: pathlib.Path,
) -> None:
    """The second card is folded with its type left as suggested; the page comes back for
    the third card's question; the parent sets the merged card to Task. The row is a task."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        preview = client.post("/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE}).text
        returned = client.post(
            "/parent/inbox/keep", data={**review_form(preview), "occurrence-1": "update"}
        )
        chosen = {**review_form(returned.text), "kind-0": "TASK", "occurrence-2": "new"}
        saved = client.post("/parent/inbox/keep", data=chosen)
        rows = by_due(state_of(client).project_state.all_assignments())

    assert review_form(returned.text)["kind-0"] == "HOMEWORK"
    assert saved.headers["location"] == "/parent?added=2&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [
        (date(2026, 9, 15), AssignmentKind.TASK),
        (date(2026, 9, 22), AssignmentKind.HOMEWORK),
    ]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY


def test_two_folded_cards_cannot_override_the_card_shown(tmp_path: pathlib.Path) -> None:
    """Four cards a week apart: the second, with Task chosen, and the third are folded into
    the first, and the fourth's question is left open. The page comes back with the merged
    card as a task and both folded cards' answers hidden; the parent sets the merged card
    back to Homework and answers. Homework it is, with every date."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        preview = client.post("/parent/inbox/read", data={"text": FOUR_WEEKS_OF_PRACTICE}).text
        first = {
            **review_form(preview),
            "occurrence-1": "update",
            "kind-1": "TASK",
            "occurrence-2": "update",
        }
        returned = client.post("/parent/inbox/keep", data=first)
        carried = review_form(returned.text)
        saved = client.post(
            "/parent/inbox/keep", data={**carried, "kind-0": "HOMEWORK", "occurrence-3": "new"}
        )
        state = state_of(client)
        rows = by_due(state.project_state.all_assignments())
        claims = state.project_state.deadline_records(rows[0].assignment_id)

    assert {"asked-1", "asked-2", "asked-3"} <= set(review_form(preview))
    assert "2 cards folded into the card for the same assignment, as you said." in returned.text
    assert (carried["kind-0"], carried["shown-0"]) == ("TASK", "TASK")
    assert (carried["kind-1"], carried["kind-2"]) == ("TASK", "HOMEWORK")
    assert carried["occurrence-2"] == "update"
    assert saved.headers["location"] == "/parent?added=2&updated=0&unchanged=0"
    assert [(row.due_date, row.kind) for row in rows] == [
        (date(2026, 9, 22), AssignmentKind.HOMEWORK),
        (date(2026, 9, 29), AssignmentKind.HOMEWORK),
    ]
    assert rows[0].origins["kind"] is SourceChannel.PARENT_ENTRY
    assert [said.asserted_value for said in claims] == ["2026-09-08", "2026-09-15", "2026-09-22"]


def test_an_entry_that_leaves_the_type_as_it_is_keeps_a_saved_task_a_task(
    tmp_path: pathlib.Path,
) -> None:
    """The entry form promises that only the course and title are required: an entry that
    adds a note to a saved task, its type left as it is, leaves the task a task."""
    entry = {"course": "Religion", "title": "Syllabus", "note": "Bring it Monday."}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        family = client.get("/parent", headers=PAGE).text
        client.post(
            "/parent/inbox/keep", data={"text": "Tuesday 9/8/2026\nReligion\nDue: Syllabus:\n"}
        )
        shown = client.post("/parent/inbox/enter", data=entry).text
        kept = client.post("/parent/inbox/keep", data=entry)
        row = state_of(client).project_state.all_assignments()[0]

    assert '<option value="" selected>Leave as it is</option>' in family
    assert '<label for="entry-kind">Type (optional)</label>' in family
    assert '<span class="pill">Saved; adds the note</span>' in shown
    assert 'data-saved="TASK"' in shown
    assert '<option value="TASK" selected>Task</option>' in shown
    assert kept.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert row.kind is AssignmentKind.TASK
    assert row.origins["kind"] is SourceChannel.LMS
    assert row.note == "Bring it Monday."


def test_a_question_answered_rides_along_on_a_page_returned_for_another(
    tmp_path: pathlib.Path,
) -> None:
    """Two saved assignments come round again in one text, two questions. One is answered
    and the page comes back for the other; the answer given is on that page as a hidden
    field, so answering the second saves both as the parent said."""
    saved = "Tuesday 9/1/2026\nMath\nDue: Weekly practice:\nMath\nDue: Reading log:\n"
    again = "Tuesday 9/8/2026\nMath\nDue: Weekly practice:\nMath\nDue: Reading log:\n"
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": saved})
        preview = client.post("/parent/inbox/read", data={"text": again}).text
        one_answered = {**review_form(preview), "occurrence-0": "update"}
        returned = client.post("/parent/inbox/keep", data=one_answered)
        carried = review_form(returned.text)
        both = client.post("/parent/inbox/keep", data={**carried, "occurrence-1": "new"})
        rows = by_due(state_of(client).project_state.all_assignments())

    assert {"asked-0", "asked-1"} <= set(review_form(preview))
    assert returned.status_code == 200
    assert NEEDS_ANSWER in returned.text
    assert carried["occurrence-0"] == "update"
    assert "asked-0" not in carried
    assert "asked-1" in carried
    assert '<span class="pill">Saved; adds the due date</span>' in returned.text
    assert both.headers["location"] == "/parent?added=1&updated=1&unchanged=0"
    assert [(row.title, row.due_date) for row in rows] == [
        ("Reading log", date(2026, 9, 1)),
        ("Reading log", date(2026, 9, 8)),
        ("Weekly practice", date(2026, 9, 8)),
    ]


def test_an_entered_date_beside_a_saved_one_is_called_entered(tmp_path: pathlib.Path) -> None:
    entry = {"course": "Math", "title": "Weekly practice", "due_date": "2026-09-03"}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": SAVED_WEEK})
        shown = client.post("/parent/inbox/enter", data=entry).text

    assert "<dt>Saved due date</dt>" in shown
    assert "<dt>Entered due date</dt>" in shown
    assert "Pasted due date" not in shown
    assert "The entered date is added as evidence beside the saved date" in shown


def test_what_the_school_reports_is_shown_on_both_pages_with_its_source_and_day(
    tmp_path: pathlib.Path,
) -> None:
    """The email's "Missing" is kept as a report with the day and the email's own date text,
    shown on both pages as a fact the school reported, and never as a due date."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": SUMMARY})
        shown = client.post("/parent/inbox/read", data={"text": EMAIL}).text
        kept = client.post("/parent/inbox/keep", data={"text": EMAIL})
        family = client.get(kept.headers["location"], headers=PAGE).text
        hers = client.get("/student/due-this-week", headers=PAGE).text
        details_link = re.search(r'href="([^"]+)" aria-label="Details: Book Covers', hers)
        assert details_link is not None
        details = client.get(html.unescape(details_link.group(1)), headers=PAGE).text

    assert '<span class="pill">School reported: missing</span>' in shown
    assert "1 assignment with no due date yet:" in shown
    assert '<span class="pill">Saved; adds what the school reports</span>' in shown
    assert "<h2>No due date yet</h2>" in shown
    assert (
        "From the school email, pasted Monday, September 7, 2026. The email writes 09/09 "
        "beside it, which it does not explain." in shown
    )
    assert "What the school reports is saved with the day." in shown
    assert kept.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert "<h3>Still open</h3>" in family
    assert '<h4 class="update-heading">School reports</h4>' in family
    assert "Worth checking together" not in family
    assert SCHOOL_SAYS_MISSING.search(family)
    assert "From the school email, pasted Monday, September 7, 2026." in family
    card = in_the_open(article_for(hers, "Book Covers"))
    assert SCHOOL_REPORTS_MISSING in card
    assert "From the school email, pasted Monday, September 7, 2026." in card
    assert "Reported status: missing" not in hers
    assert "<strong>The school reports this missing.</strong>" in details
    assert "Reported status: missing" in details
    assert "Due Tuesday, September 8\n" in article_for(hers, "Book Covers")


def test_a_text_with_the_email_and_the_page_keeps_the_teachers_words_as_the_teachers(
    tmp_path: pathlib.Path,
) -> None:
    """The email names the assignment first; the portal's card dates it and carries the
    instruction. Her card leads to it on the details, said as the school's words, and
    neither page says that a parent wrote it or entered the assignment."""
    mixed = (
        "Assignments:\n09/09 Math - A: Homework: Practice Grade: Missing\n\n"
        "Tuesday 9/8/2026\nMath\nAssigned: Practice: (Due:09/10/2026)\nBring the packet.\n"
    )
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        kept = client.post("/parent/inbox/keep", data={"text": mixed})
        hers = client.get("/student/due-this-week", headers=PAGE).text
        details = linked_from(client, hers, "Read instructions", "Practice")

    assert kept.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    card = article_for(hers, 'tabindex="-1">Practice</h3>')
    assert said_by_the_school(details, "Bring the packet.")
    assert SCHOOL_REPORTS_MISSING in in_the_open(card)
    assert "Due Thursday, September 10" in card
    for shown in (card, details):
        assert "A parent wrote" not in shown
        assert "Entered by a parent." not in shown


def test_a_saving_waits_while_a_decision_is_being_recorded(tmp_path: pathlib.Path) -> None:
    """A decision is checked against the week the plan was made from, which holds still
    until the decision lands; a saving during a decision waits the moment it takes."""
    with (
        TestClient(
            create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
        ) as client,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        state = state_of(client)
        portal = client.portal
        assert portal is not None
        portal.call(state.decision_lock.acquire)
        saving = pool.submit(client.post, "/parent/inbox/keep", data=ENTRY)
        _, still_waiting = wait([saving], timeout=0.3)
        rows_while_locked = state.project_state.all_assignments()
        portal.call(state.decision_lock.release)
        saved = saving.result(timeout=10)
        rows_after = state.project_state.all_assignments()

    assert saving in still_waiting
    assert rows_while_locked == []
    assert saved.status_code == 303
    assert saved.headers["location"] == "/parent?added=1&updated=0&unchanged=0"
    assert [row.title for row in rows_after] == ["Vocabulary list, unit two"]


def test_her_page_is_read_as_one_snapshot_of_the_record(tmp_path: pathlib.Path) -> None:
    """Her page reads the week, the reports, and the assignments while it holds the store,
    so a saving cannot land between two of its reads: while the store is held elsewhere,
    her page waits, and comes once it is let go."""
    with (
        TestClient(
            create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
        ) as client,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        client.post("/parent/inbox/keep", data={"text": SUMMARY})
        held = state_of(client).project_state.exclusively()
        held.__enter__()
        try:
            reading = pool.submit(client.get, "/student/due-this-week", headers=PAGE)
            _, still_waiting = wait([reading], timeout=0.3)
        finally:
            held.__exit__(None, None, None)
        page = reading.result(timeout=10)

    assert reading in still_waiting
    assert page.status_code == 200
    assert "Book Covers" in page.text


def test_the_family_page_reads_the_schools_reports_as_one_snapshot(
    tmp_path: pathlib.Path,
) -> None:
    """The family page reads the reports and the rows while it holds the store, as her page
    does: while the store is held elsewhere, the page waits, and comes once it is let go."""
    with (
        TestClient(
            create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
        ) as client,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        client.post("/parent/inbox/keep", data={"text": SUMMARY})
        client.post("/parent/inbox/keep", data={"text": EMAIL})
        held = state_of(client).project_state.exclusively()
        held.__enter__()
        try:
            reading = pool.submit(client.get, "/parent", headers=PAGE)
            _, still_waiting = wait([reading], timeout=0.3)
        finally:
            held.__exit__(None, None, None)
        page = reading.result(timeout=10)

    assert reading in still_waiting
    assert page.status_code == 200
    assert SCHOOL_SAYS_MISSING.search(page.text)


def test_a_review_that_spans_midnight_saves_the_day_the_page_said(
    tmp_path: pathlib.Path,
) -> None:
    """The report's day is the day the email was pasted, as the review page says; a save
    after midnight keeps that day, because the page carries the moment it was first read.
    A form without that moment is read as of now."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        client.post("/parent/inbox/keep", data={"text": SUMMARY})
        preview = client.post("/parent/inbox/read", data={"text": EMAIL}).text
        carried = review_form(preview)
        state = state_of(client)
        next_day = FrozenClock(datetime(2026, 9, 8, 20, 0, tzinfo=UTC), state.clock.zone)
        setattr(client.app.state, STATE_ATTRIBUTE, dataclasses.replace(state, clock=next_day))  # type: ignore[attr-defined]
        saved = client.post("/parent/inbox/keep", data=carried)
        family = client.get(saved.headers["location"], headers=PAGE).text
        fresh = client.post("/parent/inbox/read", data={"text": EMAIL}).text
        bare = client.post("/parent/inbox/keep", data={"text": EMAIL})
        covers = next(
            row for row in state.project_state.all_assignments() if row.title == "Book Covers"
        )
        reports = state.project_state.status_reports(covers.assignment_id)

    assert carried["read_on"] == "2026-09-07"
    assert "From the school email, pasted Monday, September 7, 2026." in preview
    assert saved.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert "From the school email, pasted Monday, September 7, 2026." in family
    assert review_form(fresh)["read_on"] == "2026-09-08"
    assert "From the school email, pasted Tuesday, September 8, 2026." in fresh
    assert bare.headers["location"] == "/parent?added=0&updated=1&unchanged=0"
    assert [report.reported_on for report in reports] == [date(2026, 9, 7), date(2026, 9, 8)]


def test_the_way_in_is_a_parents(tmp_path: pathlib.Path) -> None:
    settings = settings_in(
        tmp_path,
        BLOSSOM_STUDENT_PASSPHRASE=HERS,
        BLOSSOM_PARENT_PASSPHRASE=THEIRS,
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        hers = client.post("/parent/inbox/read", data={"text": SUMMARY}, headers=PAGE)
        her_keep = client.post("/parent/inbox/keep", data={"text": SUMMARY})
        her_edit = client.post("/parent/inbox/edit", data={"text": SUMMARY})

    assert COOKIE in came_in.cookies
    assert hers.status_code == 403
    assert her_keep.status_code == 403
    assert her_edit.status_code == 403


# ------------------------------------------------------------------ a claim that cannot be read


def sent_back(page: str) -> dict[str, str]:
    """The review form as a browser sends it back, for a paste or an entry alike: the hidden
    fields and each select's chosen option, with the page's escaping undone."""
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page))
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]+)" selected>', body)
        assert chosen is not None, name
        fields[name] = chosen.group(1)
    text = re.search(r'<textarea name="text" hidden>(.*?)</textarea>', page, re.S)
    if text is not None:
        fields["text"] = text.group(1)
    return {name: html.unescape(value) for name, value in fields.items()}


def claim_damaged(client: TestClient, title: str, flag: object = 2) -> Assignment:
    """A claim about the date of the assignment on record under ``title``, its flag made
    into what the store never writes, so the strict readers refuse it."""
    state = state_of(client)
    row = next(item for item in state.project_state.all_assignments() if item.title == title)
    state.project_state.record_claims(
        row.assignment_id,
        [
            SourceRecord(
                channel=SourceChannel.EMAIL,
                asserted_value="2026-09-10",
                observed_at=state.clock.now(),
                confidence=0.8,
                seen_in="day header",
            )
        ],
    )
    connection = state.project_state._connection
    connection.execute(
        "UPDATE date_claims SET active = ? WHERE assignment_id = ?", (flag, row.assignment_id)
    )
    connection.commit()
    return row


def tables(client: TestClient) -> tuple[list[Assignment], list[tuple[object, ...]]]:
    """The assignments on record and every row about a date's claims, as they stand."""
    state = state_of(client)
    claims = state.project_state._connection.execute(
        "SELECT * FROM date_claims ORDER BY rowid"
    ).fetchall()
    return state.project_state.all_assignments(), [tuple(row) for row in claims]


@pytest.mark.parametrize("flag", [2, "broken", 0.5])
@pytest.mark.parametrize("press", ["enter", "keep"])
def test_a_claim_that_cannot_be_read_refuses_the_entry_with_everything_typed_kept(
    tmp_path: pathlib.Path, flag: object, press: str
) -> None:
    """A row about a date's claim that the store never writes refuses the entry's review and
    its save alike. The answer reads no store, says nothing was saved, and keeps every field
    typed, escaped, with one focused alert; the record is as it was."""
    typed = {**ENTRY, "note": "New <b>parent note</b>", "kind": "TASK"}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data=ENTRY).status_code == 303
        form = dict(typed)
        if press == "keep":
            shown = client.post("/parent/inbox/enter", data=typed)
            assert shown.status_code == 200, shown.text[:300]
            form = sent_back(shown.text)
        claim_damaged(client, ENTRY["title"], flag)
        before = tables(client)
        answer = client.post(f"/parent/inbox/{press}", data=form)
        after = tables(client)
        family = client.get("/parent", headers=PAGE)

    assert answer.status_code == 500, answer.text[:300]
    assert answer.text.count(" autofocus") == 1
    assert CLAIM_UNREADABLE in answer.text
    assert "New &lt;b&gt;parent note&lt;/b&gt;" in answer.text
    for kept in ("Spanish", "Vocabulary list, unit two", "2026-09-11", "Kind, as typed"):
        assert kept in answer.text, kept
    assert "Task" in answer.text.split("Kind, as typed")[1].split("</p>")[0]
    assert "saved." not in answer.text.replace("nothing was saved.", "")
    assert after == before
    assert family.status_code == 200


@pytest.mark.parametrize("press", ["read", "keep"])
def test_a_claim_that_cannot_be_read_refuses_the_paste_with_the_whole_text_kept(
    tmp_path: pathlib.Path, press: str
) -> None:
    """The same refusal for a pasted text, on its review and on its save: the whole text is
    kept as pasted, escaped, and nothing is saved."""
    text = SUMMARY + "Keep <b>these words</b>" + chr(10)
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data={"text": SUMMARY}).status_code == 303
        form = {"text": text}
        if press == "keep":
            shown = client.post("/parent/inbox/read", data=form)
            assert shown.status_code == 200, shown.text[:300]
            form = sent_back(shown.text)
        claim_damaged(client, "Book Covers")
        before = tables(client)
        answer = client.post(f"/parent/inbox/{press}", data=form)
        after = tables(client)

    assert answer.status_code == 500, answer.text[:300]
    assert answer.text.count(" autofocus") == 1
    assert CLAIM_UNREADABLE in answer.text
    shown_back = answer.text.split('<textarea id="kept-paste" rows="8" readonly>')[1]
    assert shown_back.split("</textarea>")[0] == html.escape(text, quote=False)
    assert after == before


def test_the_refusal_keeps_the_answers_given_on_the_cards(tmp_path: pathlib.Path) -> None:
    """The answers made on the review's cards, new work or the same assignment and the type
    chosen, are said back as unsaved input beside the text."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data={"text": WEEKLY}).status_code == 303
        shown = client.post("/parent/inbox/read", data={"text": WEEKLY_AGAIN})
        assert shown.status_code == 200, shown.text[:300]
        form = sent_back(shown.text)
        asked = [name for name in form if name.startswith("asked-")]
        assert len(asked) == 1, asked
        key = asked[0].removeprefix("asked-")
        form[f"occurrence-{key}"] = "new"
        form[f"kind-{key}"] = "TASK"
        claim_damaged(client, "Weekly practice")
        answer = client.post("/parent/inbox/keep", data=form)

    assert answer.status_code == 500, answer.text[:300]
    assert f"Card {key}: new work under the same name; type Task." in answer.text
    assert html.escape(WEEKLY_AGAIN, quote=False) in answer.text


def test_a_claim_that_cannot_be_read_inside_the_write_rolls_it_back_and_keeps_the_entry(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal met inside the write's own transaction rolls the transaction back whole
    before the answer is made; the connection is left outside any transaction, the record
    is as it was, and the entry is kept."""
    typed = {**ENTRY, "note": "Transaction <b>words</b>"}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data=ENTRY).status_code == 303
        shown = client.post("/parent/inbox/enter", data=typed)
        assert shown.status_code == 200, shown.text[:300]
        form = sent_back(shown.text)
        store = state_of(client).project_state
        real = store.deadline_records_by_assignment
        seen: list[bool] = []

        def refusing(names: Iterable[str] | None = None) -> dict[str, list[SourceRecord]]:
            seen.append(store._connection.in_transaction)
            if seen[-1]:
                name = "assignment-unreadable"
                raise UnreadableClaim(name)
            return real(names)

        monkeypatch.setattr(store, "deadline_records_by_assignment", refusing)
        before = tables(client)
        answer = client.post("/parent/inbox/keep", data=form)
        after = tables(client)
        settled = not store._connection.in_transaction

    assert True in seen, seen
    assert settled
    assert answer.status_code == 500, answer.text[:300]
    assert CLAIM_UNREADABLE in answer.text
    assert "Transaction &lt;b&gt;words&lt;/b&gt;" in answer.text
    assert after == before


TWO_NAMES = "Tuesday 9/1/2026\nMath\nDue: Weekly practice:\nMath\nDue: Reading log:\n"
TWO_NAMES_AGAIN = TWO_NAMES.replace("9/1/2026", "9/8/2026")


def refusing_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparison the save begins with meets a claim it cannot read."""

    def refuses(*args: object) -> object:
        damaged = "review-damaged"
        raise UnreadableClaim(damaged)

    monkeypatch.setattr(inbox, "unasked_for", refuses)


@pytest.mark.parametrize("choice", ["update", "new"])
def test_the_refusal_keeps_an_answer_carried_from_an_earlier_returned_page(
    tmp_path: pathlib.Path, choice: str
) -> None:
    """Two names a week on; both cards ask. The first is answered and the page comes back
    for the second, carrying the first answer as the page's own hidden field with no
    question beside it. The second is answered, and the save meets a claim it cannot read:
    the page that reads no store says both answers back, as the save would have read them."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data={"text": TWO_NAMES}).status_code == 303
        shown = client.post("/parent/inbox/read", data={"text": TWO_NAMES_AGAIN})
        form = sent_back(shown.text)
        assert {"asked-0", "asked-1"} <= form.keys()
        returned = client.post("/parent/inbox/keep", data={**form, "occurrence-0": choice})
        assert returned.status_code == 200, returned.text[:300]
        sent = sent_back(returned.text)
        assert sent["occurrence-0"] == choice
        assert "asked-0" not in sent
        claim_damaged(client, "Reading log")
        before = tables(client)
        answer = client.post("/parent/inbox/keep", data={**sent, "occurrence-1": "new"})
        after = tables(client)

    assert answer.status_code == 500, answer.text[:300]
    assert after == before
    first = "the same assignment" if choice == "update" else "new work under the same name"
    assert f"Card 0: {first}." in answer.text
    assert "Card 1: new work under the same name." in answer.text


@pytest.mark.parametrize("edited", [False, True])
def test_the_refusal_keeps_a_folded_cards_choice_under_the_card_shown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    """Task is chosen on the second card, folded into the first; the page comes back for the
    third card's question. The refusal says the folded card's answer back, and the type as
    the save would read it: the card shown stands over what the folded card carried, so a
    change back to Homework on the card shown is the one type said."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        preview = client.post("/parent/inbox/read", data={"text": THREE_WEEKS_OF_PRACTICE})
        first = {**sent_back(preview.text), "occurrence-1": "update", "kind-1": "TASK"}
        returned = client.post("/parent/inbox/keep", data=first)
        assert returned.status_code == 200, returned.text[:300]
        sent = {**sent_back(returned.text), "occurrence-2": "new"}
        assert (sent["folded-1"], sent["occurrence-1"], sent["kind-0"]) == ("0", "update", "TASK")
        if edited:
            sent["kind-0"] = "HOMEWORK"
        refusing_comparison(monkeypatch)
        before = tables(client)
        answer = client.post("/parent/inbox/keep", data=sent)
        after = tables(client)

    assert answer.status_code == 500, answer.text[:300]
    assert after == before
    assert "Card 1: the same assignment." in answer.text
    assert "Card 2: new work under the same name." in answer.text
    assert ("; type Homework." in answer.text) == edited
    assert ("; type Task." in answer.text) == (not edited)


@pytest.mark.parametrize("chosen", [False, True])
def test_the_refusal_does_not_invent_a_choice_from_a_select_left_as_shown(
    tmp_path: pathlib.Path, chosen: bool
) -> None:
    """An entry with no type: the review shows the suggestion. Left as shown, the select is
    no answer and the refusal lists none; changed, it is the one answer listed."""
    typed = {**ENTRY, "kind": "", "note": "Keep my words"}
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data=ENTRY).status_code == 303
        shown = client.post("/parent/inbox/enter", data=typed)
        assert shown.status_code == 200, shown.text[:300]
        sent = sent_back(shown.text)
        if chosen:
            sent["kind-0"] = "TASK"
        claim_damaged(client, ENTRY["title"])
        answer = client.post("/parent/inbox/keep", data=sent)

    assert answer.status_code == 500, answer.text[:300]
    assert ("; type Task." in answer.text) == chosen
    assert ("Your answers on the cards, not saved" in answer.text) == chosen


NOT_A_KEY = ["\u00b2", "\u00b3", "\u2074", "", "12345678", "1x", "00", "01"]


@pytest.mark.parametrize("key", NOT_A_KEY)
@pytest.mark.parametrize("field", ["kind", "occurrence"])
def test_a_key_the_page_could_not_have_written_is_no_answer_and_takes_nothing_down(
    tmp_path: pathlib.Path, field: str, key: str
) -> None:
    """A card's key is one to six ASCII digits. A field under another key, digits from
    elsewhere among them, is no answer: the save ignores it and goes on, and the refusal
    that reads no store still keeps what was typed, with one focused alert."""
    typed = {**ENTRY, "note": "Keep <b>my input</b>"}
    stray = {f"{field}-{key}": "TASK" if field == "kind" else "new"}
    if field == "occurrence":
        stray[f"asked-{key}"] = "1"
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        saved = client.post("/parent/inbox/keep", data={**ENTRY, **stray})
        claim_damaged(client, ENTRY["title"])
        before = tables(client)
        answer = client.post("/parent/inbox/keep", data={**typed, **stray})
        after = tables(client)

    assert saved.status_code == 303, saved.text[:300]
    assert answer.status_code == 500, answer.text[:300]
    assert after == before
    assert answer.text.count(" autofocus") == 1
    assert 'id="problem-summary"' in answer.text
    assert "Keep &lt;b&gt;my input&lt;/b&gt;" in answer.text
    assert "Your answers on the cards, not saved" not in answer.text


@pytest.mark.parametrize("key", ["\u00b2", "\u00b3", "\u2074"])
def test_a_question_marked_under_a_key_the_page_could_not_have_written_is_no_question(
    tmp_path: pathlib.Path, key: str
) -> None:
    """Two names a week on; both cards ask. The first is answered and a question is marked
    under a key of digits from elsewhere. The page comes back for the second card as it
    would have, the first answer kept, and nothing is written."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data={"text": TWO_NAMES}).status_code == 303
        shown = client.post("/parent/inbox/read", data={"text": TWO_NAMES_AGAIN})
        form = sent_back(shown.text)
        assert {"asked-0", "asked-1"} <= form.keys()
        before = tables(client)
        returned = client.post(
            "/parent/inbox/keep", data={**form, "occurrence-0": "update", f"asked-{key}": "1"}
        )
        after = tables(client)
        settled = not state_of(client).project_state._connection.in_transaction

    assert returned.status_code == 200, returned.text[:300]
    assert after == before
    assert settled
    assert "Reading log" in returned.text
    assert NEEDS_ANSWER in returned.text
    assert sent_back(returned.text)["occurrence-0"] == "update"


@pytest.mark.parametrize("key", ["00", "01", "000"])
def test_a_padded_spelling_of_a_cards_key_names_no_card(tmp_path: pathlib.Path, key: str) -> None:
    """The page writes a card's key as the count is spelled. A field under a padded
    spelling of that count is no answer for the card, on the save: both cards answered as
    the same assignment stay updates, and no third assignment is made."""
    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        assert client.post("/parent/inbox/keep", data={"text": TWO_NAMES}).status_code == 303
        shown = client.post("/parent/inbox/read", data={"text": TWO_NAMES_AGAIN})
        form = sent_back(shown.text)
        assert {"asked-0", "asked-1"} <= form.keys()
        answered = {**form, "occurrence-0": "update", "occurrence-1": "update"}
        saved = client.post(
            "/parent/inbox/keep",
            data={**answered, f"occurrence-{key}": "new", f"kind-{key}": "TASK"},
        )
        rows = state_of(client).project_state.all_assignments()

    assert saved.status_code == 303, saved.text[:300]
    assert saved.headers["location"] == "/parent?added=0&updated=2&unchanged=0"
    assert len(rows) == 2
    assert all(row.kind is AssignmentKind.HOMEWORK for row in rows)


# ------------------------------------------------------------------ a file that can't be read

RECORDS_UNREAD = "Blossom couldn't read the household's records."
UNREAD_HEADING = "This can't be shown right now"
LOGGED = "an inbox page could not be read: {}"
REFUSALS: dict[str, Callable[[], Callable[..., None]]] = {
    "busy": lambda: refusing_coded("SQLITE_BUSY"),
    "an I/O error": lambda: refusing_coded("SQLITE_IOERR"),
    "with no code": refusing,
    "the drafts store busy": lambda: refusing(StoreBusy),
    "its writer busy": lambda: refusing(WriterBusy),
}
"""Each way a read of the household's records is refused, as a store call raises it."""
KINDS = {
    "busy": "OperationalError",
    "an I/O error": "OperationalError",
    "with no code": "OperationalError",
    "the drafts store busy": "StoreBusy",
    "its writer busy": "WriterBusy",
}
FILE_REFUSALS = ["busy", "an I/O error", "with no code"]
"""The refusals of the file itself: all a read of the record alone can meet."""
SENT_AGAIN = {
    "a paste": "/parent/inbox/read",
    "an empty paste": "/parent/inbox/read",
    "a long paste": "/parent/inbox/read",
    "an entry": "/parent/inbox/enter",
    "an entry with no title": "/parent/inbox/enter",
    "an edit of a paste": "/parent/inbox/read",
    "an empty find": "/parent/inbox/enter",
    "an empty save": "/parent/inbox/enter",
}
"""Where each press's way on sends what it kept: through the same reading."""
FAMILY_PAGE_PRESSES = [
    "an empty paste",
    "a long paste",
    "an entry with no title",
    "an edit of a paste",
    "an empty find",
    "an empty save",
]
"""The presses that answer with the family page, which reads the drafts store first: empty,
with a problem, or Edit."""


def quiet_in(tmp_path: pathlib.Path, **environ: str) -> TestClient:
    """The household of ``settings_in``, a failure no page catches answered as a server
    answers it, a bare 500, rather than raised into the test."""
    return TestClient(
        create_app(settings_in(tmp_path, **environ)),
        follow_redirects=False,
        headers=SAME_ORIGIN,
        raise_server_exceptions=False,
    )


def database_of(client: TestClient) -> pathlib.Path:
    return pathlib.Path(state_of(client).settings.database_path)


def inbox_press(client: TestClient, case: str) -> tuple[str, dict[str, str]]:
    """The press ``case`` names and its form, as the page that offers it sends it."""
    if case == "an edit of a paste":
        shown = client.post("/parent/inbox/read", data={"text": SUMMARY})
        assert shown.status_code == 200, shown.text[:300]
        return "edit", sent_back(shown.text)
    return {
        "a paste": ("read", {"text": SUMMARY}),
        "an empty paste": ("read", {}),
        "a long paste": ("read", {"text": "x" * (TEXT_MAX_LENGTH + 1)}),
        "an entry": ("enter", ENTRY),
        "an entry with no title": ("enter", {**ENTRY, "title": ""}),
        "an empty find": ("find", {}),
        "an empty save": ("keep", {}),
    }[case]


def unread_page(answer: Any) -> str:  # noqa: ANN401
    """The page for a press whose read of the household's records was refused: 503, headed
    and titled that it can't be shown, the one sentence about the records taking the focus as
    the page arrives, and nothing about a save, a wait, or what is below. Its main part."""
    assert answer.status_code == 503, (answer.status_code, answer.text[:600])
    heading = str(escape(UNREAD_HEADING))
    assert f"<title>Blossom - {heading}</title>" in answer.text
    main = main_of(answer.text)
    assert f"<h1>{heading}</h1>" in main, main[:600]
    found = re.search(
        r'<p class="problem" role="alert" id="problem-summary" tabindex="-1" autofocus>(.*?)</p>',
        main,
        re.S,
    )
    assert found is not None, main[:600]
    said = found.group(1).removesuffix(' <a href="#kept-answers">See the answers given.</a>')
    assert said == str(escape(RECORDS_UNREAD)), found.group(1)
    assert answer.text.count("autofocus") == 1
    for never in ("Nothing was saved", "could not be saved", "below", "Try again", "a moment"):
        assert never not in main, never
    return main


def sent_again(main: str) -> tuple[str, list[str]]:
    """Where the page's "Review it again" sends, and the names of the fields it sends."""
    found = re.search(
        r'<form method="post" action="([^"]+)" class="action">(.*?)</form>', main, re.S
    )
    assert found is not None, main[:600]
    assert '<button type="submit" class="secondary">Review it again</button>' in found.group(2)
    return found.group(1), re.findall(r'name="([^"]+)"', found.group(2))


def answers_listed(main: str) -> list[str]:
    """The answers given on the cards, as the page lists them, in words."""
    if 'id="kept-answers"' not in main:
        return []
    listed = main.split('id="kept-answers"', 1)[1].split("</ul>", 1)[0]
    return [words(item) for item in re.findall(r"<li>(.*?)</li>", listed, re.S)]


def kept_as_sent(main: str, case: str, form: dict[str, str]) -> None:
    """The page keeps what the press sent, as sent, and its way on sends that alone."""
    address, names = sent_again(main)
    assert address == SENT_AGAIN[case]
    if form.get("text"):
        assert names == ["text"]
        assert f'<textarea id="kept-paste" rows="8" readonly>{escape(form["text"])}</textarea>' in (
            main
        )
        assert ", as typed:" not in main
    elif case.startswith("an entry"):
        assert names == list(inbox.ENTRY_FIELDS)
        typed = words(main)
        assert f"Course, as typed: {ENTRY['course']}" in typed
        assert f"Note, as typed: {ENTRY['note']}" in typed
        assert f"Due date, as typed: {ENTRY['due_date']}" in typed
        assert ("Title, as typed: " in typed) == (case == "an entry")
        assert "The text, as pasted" not in main
    else:
        assert names == (["text"] if case == "an empty paste" else list(inbox.ENTRY_FIELDS))
        assert "The text, as pasted" not in main
        assert ", as typed:" not in main


def inbox_log(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the inbox's own log said."""
    return [record.getMessage() for record in caplog.records if record.name == inbox.__name__]


@pytest.mark.parametrize("case", [case for case in SENT_AGAIN if case != "an entry with no title"])
def test_an_inbox_press_while_another_program_holds_the_file_says_the_records_can_t_be_read(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    """Another program holds the household's file: the press reads what it was sent, and the
    first read its page makes waits and is refused. The answer is the page that reads no
    store, with what was sent kept as sent, and nothing is written."""
    with HangWatch(capsys) as watch, quiet_in(tmp_path) as client:
        press, form = inbox_press(client, case)
        before = every_row(database_of(client))
        with HeldByAnother(database_of(client)):
            answer, _ = watch.press(lambda: client.post(f"/parent/inbox/{press}", data=form))
        after = every_row(database_of(client))

    main = unread_page(answer)
    kept_as_sent(main, case, form)
    assert answers_listed(main) == []
    assert "See the answers given." not in main
    assert answer.headers["cache-control"] == "no-store"
    assert after == before


@pytest.mark.parametrize("case", ["a paste", "an empty paste", "an edit of a paste"])
def test_a_parent_s_press_while_another_program_holds_the_file_is_kept_from_caches(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    with (
        HangWatch(capsys) as watch,
        quiet_in(
            tmp_path, BLOSSOM_STUDENT_PASSPHRASE=HERS, BLOSSOM_PARENT_PASSPHRASE=THEIRS
        ) as client,
    ):
        assert client.post("/sign-in", data={"passphrase": THEIRS}).status_code == 303
        press, form = inbox_press(client, case)
        before = every_row(database_of(client))
        with HeldByAnother(database_of(client)):
            answer, _ = watch.press(lambda: client.post(f"/parent/inbox/{press}", data=form))
        after = every_row(database_of(client))

    main = unread_page(answer)
    kept_as_sent(main, case, form)
    assert answer.headers["cache-control"] == "no-store"
    assert after == before


def test_an_empty_paste_whose_drafts_another_caller_holds_says_the_records_can_t_be_read(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The drafts store's own lock held past its wait, so the family page's first read is
    refused as busy in earnest."""
    with HangWatch(capsys) as watch, quiet_in(tmp_path) as client:
        before = every_row(database_of(client))
        with LockHeldByAnother(state_of(client).drafts):
            answer, _ = watch.press(lambda: client.post("/parent/inbox/read", data={}))
        after = every_row(database_of(client))

    main = unread_page(answer)
    kept_as_sent(main, "an empty paste", {})
    assert after == before


@pytest.mark.parametrize("refusal", list(REFUSALS))
@pytest.mark.parametrize("case", FAMILY_PAGE_PRESSES)
def test_an_inbox_press_whose_family_page_is_refused_keeps_what_was_sent(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
    refusal: str,
) -> None:
    """Empty submissions, a problem with an entry, and Edit go back to the family page, whose
    first read is the drafts store's: refused in each way, the press answers the page that
    reads no store, keeps what was sent, writes nothing, and logs the refusal by its kind
    alone, never its words."""
    caplog.set_level(logging.WARNING, logger=inbox.__name__)
    with quiet_in(tmp_path) as client:
        press, form = inbox_press(client, case)
        monkeypatch.setattr(state_of(client).drafts, "review_snapshot", REFUSALS[refusal]())
        before = every_row(database_of(client))
        caplog.clear()
        answer = client.post(f"/parent/inbox/{press}", data=form)
        after = every_row(database_of(client))

    main = unread_page(answer)
    kept_as_sent(main, case, form)
    assert inbox_log(caplog) == [LOGGED.format(KINDS[refusal])]
    assert after == before


@pytest.mark.parametrize("refusal", FILE_REFUSALS)
@pytest.mark.parametrize("case", ["a paste", "an entry"])
def test_a_paste_or_entry_read_whose_review_is_refused_keeps_what_was_sent(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
    refusal: str,
) -> None:
    """The text or the entry reads without a problem, and the review's first read of the
    record is refused: the page says only that the records couldn't be read, keeps what was
    sent, writes nothing, and logs the refusal by its kind alone."""
    caplog.set_level(logging.WARNING, logger=inbox.__name__)
    read: list[int] = []
    refuse = REFUSALS[refusal]()

    def refused(readings: tuple[object, ...], *_: object, **__: object) -> None:
        read.append(len(readings))
        refuse()

    with quiet_in(tmp_path) as client:
        press, form = inbox_press(client, case)
        monkeypatch.setattr(inbox, "changes_for", refused)
        before = every_row(database_of(client))
        answer = client.post(f"/parent/inbox/{press}", data=form)
        after = every_row(database_of(client))

    main = unread_page(answer)
    kept_as_sent(main, case, form)
    assert read == [3 if case == "a paste" else 1]
    assert inbox_log(caplog) == [LOGGED.format(KINDS[refusal])]
    assert after == before


def test_an_edit_whose_family_page_is_refused_keeps_the_answers_given_on_the_cards(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two names a week on; both cards ask, and both are answered; Edit is pressed and the
    family page can't be read. The page lists the answers as the save's own refusal lists
    them for the same form, keeps the text, and its way on sends the text alone."""
    with quiet_in(tmp_path) as client:
        assert client.post("/parent/inbox/keep", data={"text": TWO_NAMES}).status_code == 303
        shown = client.post("/parent/inbox/read", data={"text": TWO_NAMES_AGAIN})
        sent = {**sent_back(shown.text), "occurrence-0": "update", "occurrence-1": "new"}
        with monkeypatch.context() as refusing_drafts:
            refusing_drafts.setattr(state_of(client).drafts, "review_snapshot", refusing(StoreBusy))
            before = every_row(database_of(client))
            edited = client.post("/parent/inbox/edit", data=sent)
            after = every_row(database_of(client))
        claim_damaged(client, "Reading log")
        refused = client.post("/parent/inbox/keep", data=sent)

    main = unread_page(edited)
    assert refused.status_code == 500, refused.text[:300]
    assert answers_listed(main) == answers_listed(main_of(refused.text))
    assert answers_listed(main) == [
        "Card 0: the same assignment.",
        "Card 1: new work under the same name.",
    ]
    assert '<a href="#kept-answers">See the answers given.</a>' in main
    kept_as_sent(main, "an edit of a paste", sent)
    assert after == before


CHECK_ASSIGNED = """Homework for Wren
- 09/23/2026 - Wednesday
07 Algebra - Assigned: Q1 Check 3: (Due:10/01/2026)
Patterns, if-then statements, first proofs.
"""
BLUE = "Use the blue sheet."
CHECK_DUE_WITH_THE_GUIDE = f"""Homework for Wren
- 10/01/2026 - Thursday
07 Algebra - Due: Q1 Check 3:
{BLUE}
Health - Due: Course Guide Due:
"""
STRIPED = "Bring the striped folder."


def ticked_on(page: str) -> dict[str, str]:
    """The boxes a page shows ticked, as a browser sends them."""
    return dict.fromkeys(
        re.findall(r'<input type="checkbox" name="([^"]+)" value="1" checked>', page), "1"
    )


def box_for(page: str, words: str) -> str:
    """The name of the school's instruction box whose label quotes ``words``."""
    found = re.search(
        rf'<input type="checkbox" name="(apply-\d+-\d+)" value="1"[^>]*> '
        rf'<span><q class="authored-text">{re.escape(str(escape(words)))}</q>',
        page,
    )
    assert found is not None, words
    return found.group(1)


def link_boxes(page: str) -> list[str]:
    """The boxes the page offers for linking her waiting notes, none ticked."""
    return re.findall(r'<input type="checkbox" name="(link-\d+-\d+)" value="1">', page)


def test_an_edit_whose_family_page_is_refused_keeps_each_kind_of_answer_given(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An assignment on record whose instructions the school changed, and a note of hers
    waiting for other homework. On the review, a new instruction is ticked to apply, a type is
    changed and the note is ticked to link; Edit is pressed and the family page can't be read.
    The page lists each answer as the save's own refusal lists it for the same form."""
    with quiet_in(tmp_path, BLOSSOM_TODAY="2026-09-24") as client:
        first = client.post("/parent/inbox/read", data={"text": CHECK_ASSIGNED}).text
        kept = client.post("/parent/inbox/keep", data={**sent_back(first), **ticked_on(first)})
        assert kept.status_code == 303, kept.text[:300]
        store = state_of(client).project_state
        waiting_note(
            store,
            course="Health",
            title="Course Guide Due",
            text=STRIPED,
            due_date=date(2026, 10, 1),
        )
        page = client.post("/parent/inbox/read", data={"text": CHECK_DUE_WITH_THE_GUIDE}).text
        offered = link_boxes(page)
        assert len(offered) == 1, offered
        sent = {
            **sent_back(page),
            **ticked_on(page),
            box_for(page, BLUE): "1",
            "kind-0": "TASK",
            offered[0]: "1",
        }
        with monkeypatch.context() as refusing_drafts:
            refusing_drafts.setattr(state_of(client).drafts, "review_snapshot", refusing(StoreBusy))
            before = every_row(database_of(client))
            edited = client.post("/parent/inbox/edit", data=sent)
            after = every_row(database_of(client))
        monkeypatch.setattr(store, "put_on_record", refusing_coded("SQLITE_IOERR"))
        monkeypatch.setattr(store, "settle_school_instructions", refusing_coded("SQLITE_IOERR"))
        refused = client.post("/parent/inbox/keep", data=sent)

    main = unread_page(edited)
    assert refused.status_code == 500, refused.text[:300]
    listed = answers_listed(main)
    assert listed == answers_listed(main_of(refused.text))
    assert listed == [
        f"Card 0: no answer about the assignment; type Task. The school's instructions chosen "
        f"to apply: {BLUE}.",
        f"Card 1: no answer about the assignment. Her note ticked to link: {STRIPED}.",
    ]
    assert '<a href="#kept-answers">See the answers given.</a>' in main
    kept_as_sent(main, "an edit of a paste", sent)
    assert after == before


@pytest.mark.parametrize("press", ["find", "keep"])
def test_a_review_press_with_a_problem_whose_family_page_is_refused_keeps_the_answers(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """An entry's review, its type changed on the card and its title emptied, so the press
    has a problem and goes back to the family page, which can't be read: the page keeps the
    entry as typed and the answer given on the card, and its way on sends the entry alone."""
    with quiet_in(tmp_path) as client:
        shown = client.post("/parent/inbox/enter", data={**ENTRY, "kind": ""})
        assert shown.status_code == 200, shown.text[:300]
        sent = {**sent_back(shown.text), "kind-0": "TASK", "title": ""}
        monkeypatch.setattr(
            state_of(client).drafts, "review_snapshot", refusing_coded("SQLITE_BUSY")
        )
        before = every_row(database_of(client))
        answer = client.post(f"/parent/inbox/{press}", data=sent)
        after = every_row(database_of(client))

    main = unread_page(answer)
    assert answers_listed(main) == ["Card 0: no answer about the assignment; type Task."]
    assert '<a href="#kept-answers">See the answers given.</a>' in main
    kept_as_sent(main, "an entry with no title", {**ENTRY, "kind": "", "title": ""})
    assert after == before


@pytest.mark.parametrize("case", ["a paste", "an empty paste", "an edit of a paste"])
def test_a_failure_that_is_not_the_file_s_is_still_the_server_s_error_on_an_inbox_press(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    marker = "a defect in the page"

    def broken(*_: object, **__: object) -> None:
        raise RuntimeError(marker)

    with TestClient(
        create_app(settings_in(tmp_path)), follow_redirects=False, headers=SAME_ORIGIN
    ) as client:
        press, form = inbox_press(client, case)
        if case == "a paste":
            monkeypatch.setattr(inbox, "changes_for", broken)
        else:
            monkeypatch.setattr(state_of(client).drafts, "review_snapshot", broken)
        with pytest.raises(RuntimeError, match=marker):
            client.post(f"/parent/inbox/{press}", data=form)


@pytest.mark.parametrize("draft", ["a paste", "an entry"])
@pytest.mark.parametrize("press", ["find", "keep"])
def test_a_review_press_whose_comparison_the_file_refuses_keeps_its_designed_answer(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str, draft: str
) -> None:
    """Past the draft's reading, find's and keep's own catches answer as they always have:
    headed that nothing was saved, with their sentence, and 500; and the way on sends the
    text to be read again, or the entry, as before."""
    with quiet_in(tmp_path) as client:
        if draft == "a paste":
            shown = client.post("/parent/inbox/read", data={"text": SUMMARY})
        else:
            shown = client.post("/parent/inbox/enter", data=ENTRY)
        assert shown.status_code == 200, shown.text[:300]
        sent = sent_back(shown.text)
        monkeypatch.setattr(inbox, "unasked_for", refusing_coded("SQLITE_BUSY"))
        answer = client.post(f"/parent/inbox/{press}", data=sent)

    assert answer.status_code == 500, answer.text[:300]
    assert "<title>Blossom - Nothing was saved</title>" in answer.text
    assert "<h1>Nothing was saved</h1>" in answer.text
    assert str(escape(STORE_REFUSED)) in answer.text
    assert str(escape(RECORDS_UNREAD)) not in answer.text
    if draft == "a paste":
        assert sent_again(main_of(answer.text)) == ("/parent/inbox/read", ["text"])
    else:
        assert sent_again(main_of(answer.text)) == ("/parent/inbox/enter", list(inbox.ENTRY_FIELDS))


STYLESHEET = pathlib.Path(inbox.__file__).parents[1] / "static" / "blossom.css"
REVIEW_WEEK_CHOICE_RULES = (
    ".review-week article {\n  margin-inline: min(0px, 13vw - 2.25rem);\n}\n\n"
    ".review-week .choice {\n  min-width: 0;\n  margin-inline: min(0px, 13vw - 2.2rem);\n"
    "  padding-inline: clamp(0px, 13vw - 1rem, 1rem);\n}\n\n"
    ".review-week .choice legend,\n.review-week .choice label > span {\n"
    "  overflow-wrap: anywhere;\n}\n\n"
    ".review-week .choice.identity label {\n  flex-wrap: wrap;\n}\n\n"
    ".review-week .choice.identity label > span {\n  flex: 1 1 8rem;\n}\n"
)
"""The paste review's rules for its questions, pinned whole: on a narrow screen with large
text a card reaches into the page's side margin and a fieldset into its card's side padding,
its own side padding gives way, so an ordinary word keeps whole; a question and an id shown
whole wrap inside it, and a choice's words go under its radio."""


def test_the_paste_review_s_question_rules_are_pinned_and_only_its_page_carries_its_class() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in (STYLESHEET.parents[1] / "templates").glob("*.html")
        if "review-week" in page.read_text(encoding="utf-8")
    )

    assert css.count("review-week") == 8
    assert css.count(REVIEW_WEEK_CHOICE_RULES) == 1
    assert carriers == ["inbox_preview.html"]


def test_each_question_on_the_paste_review_sits_in_a_week_of_the_review() -> None:
    """The rules above reach the paste review's questions through the week they sit in: every
    fieldset of choices on the page is inside the review's week section, and each choice of
    the question about which homework a card is keeps its words, its id among them, in the
    span the rules wrap."""
    page = (STYLESHEET.parents[1] / "templates" / "inbox_preview.html").read_text(encoding="utf-8")
    week = page.split('<section class="review-week">', 1)[1].split("</section>", 1)[0]
    identity = week.split('<fieldset class="choice identity"', 1)[1].split("</fieldset>", 1)[0]

    assert page.count('<fieldset class="choice') == week.count('<fieldset class="choice') == 6
    assert identity.count("<label>") == identity.count("<label><input") == 2
    assert identity.count('"> <span>') == 2
    assert "Id {{ candidate.assignment_id }}.</span></span></label>" in identity
