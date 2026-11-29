# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""One assignment's details: its current record by id, her update through the forms her
cards use, and a way back that is data and never an address handed in.

The fixture week through the app, a pinned clock, and forms read from the
page's own HTML. Nothing here needs a script in the browser, and no model is
asked.
"""

import pathlib
import re

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from blossom.app import NOTHING_SAVED, create_app
from blossom.noticing import week_from
from blossom.plan_reading import anchor_for
from blossom.reconciliation import SourceChannel
from blossom.routes import student as student_routes
from blossom.routes.student import (
    BAD_FORM,
    BAD_RETURN,
    CANNOT_UNDO,
    CHOOSE_ONE,
    GONE,
    NO_PLAN_NOW,
    NOT_HERS_TO_UPDATE,
    NOT_SAVED,
    NOT_THIS_CARDS,
    NOTE_TOO_LONG,
    SAVED_ELSEWHERE,
    UPDATE_ALREADY_SAVED,
    UPDATE_SAVED,
    WELL_DONE,
    done_cookie,
    place_key,
)
from tests.support import (
    DETAILS,
    ESSAY_ID,
    ESSAY_TITLE,
    FIXTURE_WEEK,
    HER_PAGE,
    HERS,
    PAGE_HEADERS,
    PLAN_DATE,
    QUIZ_ID,
    READERS,
    SAME_ORIGIN,
    SYLLABUS_ID,
    THEIRS,
    UNDONE_STILL_DONE,
    UNDONE_TO_NOTHING,
    WEEK_DATE_IN_DOUBT,
    WEEK_DUE_LATER,
    WEEK_DUE_TOMORROW,
    WEEK_INSTRUCTION,
    WEEK_PARENT_NOTE,
    WEEK_PARENT_SAYS_ANOTHER_DATE,
    WEEK_UNREAD_CLAIM,
    Answer,
    browser,
    card_of,
    element_from,
    form_fields,
    hidden,
    landing_in,
    main_of,
    ordinary_week,
    page_of,
    plan_form,
    reading,
    report,
    reported,
    school_said,
    signed_in_household,
    state_of,
    store_free_page,
    store_of,
    walkthrough,
    words,
)


def save(client: TestClient, page: str, status: str | None, note: str = "", **over: str) -> Answer:
    """Send the report form of a details page as the page wrote it, with her choice."""
    fields = form_fields(page, f"{DETAILS_ACTIONS}/report")
    chosen = {} if status is None else {"status": status}
    return client.post(
        f"{DETAILS_ACTIONS}/report",
        data={**fields, **chosen, "note": note, **over},
        headers=PAGE_HEADERS,
    )


DETAILS_ACTIONS = f"/student/actions/assignments/{ESSAY_ID}"
MET = f'<span class="well-done"><span class="petal" aria-hidden="true"></span>{WELL_DONE}</span>'
"""The petal and the words a new Done is met with, ahead of what the save did."""


# ------------------------------------------------------------- the page


def test_details_show_the_current_record_with_its_facts_her_update_and_the_way_back() -> None:
    """The way back first, one heading, the sentence that says this is the current record,
    the date with its year and where it came from, what each school channel says, her
    update with its day and year, the parent's standing check, and the history fold."""
    with browser() as client:
        store = state_of(client).project_state
        store.record_status_reports(
            ESSAY_ID, [school_said("missing", SourceChannel.EMAIL, PLAN_DATE)]
        )
        report(client, ESSAY_ID, "done", "Handed in Tuesday.")
        family = client.get("/parent", headers=PAGE_HEADERS).text
        checked = client.post(
            f"/parent/actions/checks/{ESSAY_ID}/mark",
            data={"basis": hidden(family, "basis"), "expected_check_id": "", "note": "Seen."},
        )
        assert checked.status_code == 303
        page = client.get(f"{DETAILS}?return_to=week&week={FIXTURE_WEEK}", headers=PAGE_HEADERS)
        checks = store.family_checks(ESSAY_ID)

    text = page.text
    assert page.status_code == 200
    assert text.count("<h1>") == 1
    assert f"<h1>{ESSAY_TITLE}</h1>" in text
    assert text.index('<p class="return">') < text.index("<h1>")
    assert (
        f'<a href="/student/due-this-week?week={FIXTURE_WEEK}&amp;show={ESSAY_ID}'
        f'#title-{ESSAY_ID}">Back to the week</a>'
    ) in text
    assert "Current assignment record." not in text
    assert '<h2 class="update-heading">What is on record now</h2>' in text
    assert "Friday, August 21, 2026" in text
    assert "<strong>The school reports this missing.</strong>" in text
    assert (
        '<h2 class="update-heading" id="update-or-turn-in" tabindex="-1">Your update</h2>' in text
    )
    assert '<span class="pill">Your update: Done</span>' in text
    assert "Reported August 19, 2026" in text
    assert "You wrote: <q>Handed in Tuesday.</q>" in text
    assert "A parent marked this checked with you on August 19, 2026." in text
    assert "The note with it: <q>Seen.</q>" in text
    assert "<summary>Update history<span" in text
    assert "/parent/actions/checks/" not in text
    assert "Mark checked" not in text
    assert len(checks) == 1


def test_the_instructions_come_before_the_update_and_every_fact_is_there_once() -> None:
    """Sources that disagree, a school Missing, a long instruction from the teacher, and a
    history of updates: the title, the date with its warning, the jump to the update, and
    the instruction come first, then her update; the sources' claims and the school's word
    follow, each once; the history closes the page. The warning points at the claims below
    it. On an ordinary arrival at an assignment with no update the form is there with
    nothing chosen, the note folded, and no field asking for the cursor."""
    instruction = "Bring the annotated map and cite two of the readings. " * 40
    with browser() as client:
        store = state_of(client).project_state
        store.record_status_reports(
            ESSAY_ID, [school_said("missing", SourceChannel.EMAIL, PLAN_DATE)]
        )
        item = store.one_assignment(ESSAY_ID)
        assert item is not None
        store.put_on_record([item.model_copy(update={"note": instruction.strip()})], {})
        report(client, ESSAY_ID, "not_yet", "Half of it.")
        report(client, ESSAY_ID, "done")
        page = client.get(f"{DETAILS}?return_to=week", headers=PAGE_HEADERS).text
        untouched = client.get(f"/student/assignments/{QUIZ_ID}", headers=PAGE_HEADERS).text

    in_order = [
        "<h1>",
        "<strong>Check this date.</strong>",
        '<p class="jump"><a href="#update-or-turn-in">Your update and hand-in status</a></p>',
        '<h2 class="update-heading" id="instructions" tabindex="-1">',
        "Bring the annotated map",
        '<h2 class="update-heading" id="update-or-turn-in" tabindex="-1">Your update</h2>',
        '<span class="pill">Your update: Done</span>',
        ">Change<span",
        '<section class="evidence" id="evidence" tabindex="-1">',
        "What the sources say</h3>",
        "<strong>The school reports this missing.</strong>",
        "<summary>Update history<span",
    ]
    places = [page.index(piece) for piece in in_order]
    assert places == sorted(places)
    for once in (
        "<strong>Check this date.</strong>",
        "What the sources say</h3>",
        "<strong>The school reports this missing.</strong>",
        instruction.strip(),
        "<summary>Update history<span",
        '<p class="due">',
    ):
        assert page.count(once) == 1, once
    assert '<a href="#evidence">What the sources say is below.</a>' in page
    assert "Half of it." in page[page.index("<summary>Update history<span") :]
    assert "<legend>Your update<span" in untouched
    assert "autofocus" not in untouched
    assert "checked" not in untouched[untouched.index("<legend>") : untouched.index("</fieldset>")]
    assert '<details class="steps note-fold">' in untouched
    assert untouched.index("<legend>Your update<span") < untouched.index('id="evidence"')


@pytest.mark.parametrize(
    "assignment_id",
    [ESSAY_ID, SYLLABUS_ID, QUIZ_ID, "assignment-reading-log", "assignment-science-fair-proposal"],
)
def test_details_open_for_any_assignment_on_record_whatever_week_it_is_in(
    assignment_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Work due this week, undated work, work due next week, and work she has reported done
    all open by id, and her week is never read to find them."""
    with browser() as client:
        report(client, ESSAY_ID, "done")
        read_weeks: list[object] = []

        def counted(*given: object, **named: object) -> object:
            read_weeks.append(given)
            return week_from(*given, **named)  # type: ignore[arg-type]

        monkeypatch.setattr(student_routes, "week_from", counted)
        page = client.get(f"/student/assignments/{assignment_id}", headers=PAGE_HEADERS)
        monkeypatch.undo()
        item = state_of(client).project_state.one_assignment(assignment_id)

    assert item is not None
    assert page.status_code == 200
    assert f"<h1>{escape(item.title)}</h1>" in page.text
    assert read_weeks == []
    if item.due_date is None:
        assert "Due date not recorded" in page.text
    else:
        assert f"{item.due_date:%B} {item.due_date.day}, {item.due_date.year}" in page.text


def test_a_change_to_the_record_shows_on_the_details_and_not_on_the_saved_plan() -> None:
    """The essay is renamed and given another date after the plan was made: its details say
    the new title and date, the saved plan still names it as the run read it, and the link
    from the plan still opens it. Taken off the record, the plan keeps its saved label,
    says the current record is unavailable, and offers no link; the address answers 404."""
    with browser(key=True) as client:
        walkthrough(client)
        assert client.post("/student/actions/plan", data=plan_form(client)).status_code == 303
        store = state_of(client).project_state
        item = store.one_assignment(ESSAY_ID)
        assert item is not None
        store.put_on_record(
            [item.model_copy(update={"title": "Canal essay, second draft"})],
            {},
        )
        renamed = client.get(DETAILS, headers=PAGE_HEADERS).text
        plan = client.get(f"{HER_PAGE}?show_plan=1", headers=PAGE_HEADERS).text
        store._connection.execute("DELETE FROM assignments WHERE assignment_id=?", (ESSAY_ID,))
        store._connection.commit()
        gone_plan = client.get(f"{HER_PAGE}?show_plan=1", headers=PAGE_HEADERS).text
        gone = client.get(f"{DETAILS}?return_to=today", headers=PAGE_HEADERS)

    assert "<h1>Canal essay, second draft</h1>" in renamed
    saved_row = plan[plan.index('class="plan-rows"') :]
    assert f">{ESSAY_TITLE}</a>" in saved_row
    assert "second draft" not in saved_row[: saved_row.index("</ol>")]
    gone_rows = gone_plan[gone_plan.index('class="plan-rows"') :]
    assert "This assignment is not on record now." in gone_rows
    assert f"/student/assignments/{ESSAY_ID}?" not in gone_rows[: gone_rows.index("</ol>")]
    assert ESSAY_TITLE in gone_rows
    assert gone.status_code == 404
    assert GONE in gone.text
    assert "<form" not in gone.text.split('<main id="main">', 1)[1]
    assert "Back to today" in gone.text


def test_an_unknown_or_malformed_id_is_a_small_404_and_shows_no_other_record() -> None:
    """An id may hold a slash, so one made of dots and slashes is an id like any other: it
    is looked up on the record, found on none, and answered by the same small page. It is
    never an address of another page."""
    with browser() as client:
        answers = [
            client.get(f"/student/assignments/{name}", headers=PAGE_HEADERS)
            for name in ("assignment-nowhere", "%27%20OR%201=1--", "a" * 400, "..%2F..%2Fparent")
        ]

    assert [answer.status_code for answer in answers] == [404, 404, 404, 404]
    assert all(GONE in answer.text for answer in answers)
    assert "<title>Blossom - Family review" not in answers[3].text
    assert "Assignment updates" not in answers[3].text
    assert all(ESSAY_TITLE not in answer.text for answer in answers)
    assert all('href="/student/due-this-week' in answer.text for answer in answers)


# ------------------------------------------------------------- the forms, from the page's own HTML


def test_she_saves_changes_and_undoes_on_the_details_and_comes_back_to_them() -> None:
    """From the details of a plan's assignment: save Done and come back to the details with
    the word of it and the way back to today's plan still there; the same update again is
    already saved; Change opens the form there; Keep it as it is closes it with no write;
    Undo restores what stood and never leaves the details."""
    with browser(key=True) as client:
        walkthrough(client)
        assert client.post("/student/actions/plan", data=plan_form(client)).status_code == 303
        record = state_of(client).drafts.latest_for(PLAN_DATE)
        assert record is not None
        first = client.get(f"{DETAILS}?return_to=today", headers=PAGE_HEADERS).text
        saved = save(client, first, "done", "Both parts.\r\nOn paper.")
        after = client.get(saved.headers["location"], headers=PAGE_HEADERS).text
        change = form_fields(after, f"{DETAILS}#update-or-turn-in")
        editor = client.get(DETAILS, params=change, headers=PAGE_HEADERS).text
        same = save(client, editor, "done", "Both parts.\nOn paper.")
        cancel = re.search(r'<a class="cancel" href="([^"]+)"', editor)
        assert cancel is not None
        kept = client.get(cancel.group(1).replace("&amp;", "&"), headers=PAGE_HEADERS).text
        undo_fields = form_fields(after, f"{DETAILS_ACTIONS}/undo-report")
        undone = client.post(f"{DETAILS_ACTIONS}/undo-report", data=undo_fields)
        finally_ = client.get(undone.headers["location"], headers=PAGE_HEADERS).text
        events = state_of(client).project_state.student_reports(ESSAY_ID)

    assert form_fields(first, f"{DETAILS_ACTIONS}/report") == {
        "expected_report_id": "",
        "report_view": "detail",
        "return_to": "today",
        "week": "",
        "plan_id": "",
    }
    assert saved.status_code == 303
    assert saved.headers["location"] == (
        f"{DETAILS}?said=saved&return_to=today&landing={landing_in(saved.headers['location'])}"
        f"#update-result-{ESSAY_ID}"
    )
    assert (
        f'<p class="note update-result" role="status" id="update-result-{ESSAY_ID}" '
        f'tabindex="-1">{MET} {UPDATE_SAVED} <a href="/student/due-this-week?show_plan=1'
        '#todays-plan">Back to today&#39;s plan</a></p>'
    ) in after
    assert after.count("Back to today&#39;s plan</a>") == 2
    assert anchor_for(record.draft_id) not in after
    assert "Back to today&#39;s plan" in after
    assert change == {"return_to": "today", "change": "1"}
    assert "<legend>Your update<span" in editor
    assert 'value="done" checked' in editor
    assert same.status_code == 303
    assert same.headers["location"] == (
        f"{DETAILS}?said=same&return_to=today#update-result-{ESSAY_ID}"
    )
    assert "<legend>Your update<span" not in kept
    assert undone.status_code == 303
    assert undone.headers["location"] == (
        f"{DETAILS}?said=undone&undo_event={events[-1].report_id}&return_to=today"
        f"#update-result-{ESSAY_ID}"
    )
    assert UNDONE_TO_NOTHING in finally_
    assert finally_.count("Back to today&#39;s plan</a>") == 2
    assert UPDATE_ALREADY_SAVED not in finally_
    assert [(item.operation, item.status) for item in events] == [
        ("report", "done"),
        ("undo", None),
    ]
    assert events[0].note == "Both parts.\nOn paper."


def change_on_the_details(client: TestClient, page: str) -> str:
    """The details with the update form open, as their Change button opens it."""
    fields = form_fields(page, f"{DETAILS}#update-or-turn-in")
    return client.get(DETAILS, params=fields, headers=PAGE_HEADERS).text


def test_a_new_done_saved_on_the_details_is_met_once_and_nothing_else_is() -> None:
    """A save on the details that makes the work Done over a Not yet comes back to a new
    landing whose cookie, for the details alone, says so: that page meets the update with
    the petal and its words in the result line, is kept by no cache, and clears the cookie.
    A refresh of it, Not yet, a new note while Done, the same press again, an Undo back to
    Done, a refused save and a save from a page that has moved on meet no petal."""
    opening = f"{DETAILS}?return_to=week&week={FIXTURE_WEEK}"
    with browser() as client:
        first = client.get(opening, headers=PAGE_HEADERS).text
        not_yet = save(client, first, "not_yet")
        not_yet_page = client.get(not_yet.headers["location"], headers=PAGE_HEADERS).text
        done = save(client, change_on_the_details(client, not_yet_page), "done")
        landed = client.get(done.headers["location"], headers=PAGE_HEADERS)
        again = client.get(done.headers["location"], headers=PAGE_HEADERS)
        editor = change_on_the_details(client, landed.text)
        noted = save(client, editor, "done", "Both parts.")
        noted_page = client.get(noted.headers["location"], headers=PAGE_HEADERS).text
        same = save(client, editor, "done", "Both parts.")
        same_page = client.get(same.headers["location"], headers=PAGE_HEADERS).text
        undo = client.post(
            f"{DETAILS_ACTIONS}/undo-report",
            data=form_fields(noted_page, f"{DETAILS_ACTIONS}/undo-report"),
            headers=PAGE_HEADERS,
        )
        undone_page = client.get(undo.headers["location"], headers=PAGE_HEADERS).text
        stale_editor = change_on_the_details(client, undone_page)
        unchosen = save(client, stale_editor, None)
        reported(store_of(client), "not_yet")
        stale = save(client, stale_editor, "done", "Again.")

    landing = landing_in(done.headers["location"])
    assert "landing=" not in not_yet.headers["location"]
    assert done.headers["location"] == (
        f"{DETAILS}?said=saved&return_to=week&week={FIXTURE_WEEK}&landing={landing}"
        f"#update-result-{ESSAY_ID}"
    )
    left = done.headers["set-cookie"]
    assert left.startswith(f"{done_cookie(landing)}=n:{place_key(ESSAY_ID)};")
    for part in ("HttpOnly", "Max-Age=60", "Path=/student/assignments", "SameSite=lax"):
        assert part in left, part
    assert (
        f'<p class="note update-result" role="status" id="update-result-{ESSAY_ID}" '
        f'tabindex="-1">{MET} {UPDATE_SAVED} '
    ) in landed.text
    assert landed.text.count('class="petal"') == 1
    assert landed.headers["cache-control"] == "no-store"
    assert landed.headers["set-cookie"].startswith(f'{done_cookie(landing)}=""; ')
    assert "Path=/student/assignments" in landed.headers["set-cookie"]
    assert UPDATE_SAVED in again.text
    assert again.headers["cache-control"] == "no-store"
    assert "landing=" not in noted.headers["location"]
    assert "said=same" in same.headers["location"]
    assert UPDATE_ALREADY_SAVED in same_page
    assert UNDONE_STILL_DONE in undone_page
    assert "Your update: Done" in undone_page
    assert unchosen.status_code == 422
    assert stale.status_code == 409
    for page in (not_yet_page, again.text, noted_page, same_page, undone_page):
        assert WELL_DONE not in page
        assert 'class="petal"' not in page
    for answer in (unchosen, stale):
        assert WELL_DONE not in answer.text
        assert "set-cookie" not in answer.headers


def test_a_parent_who_opens_the_details_her_new_done_landed_on_sees_no_petal(
    tmp_path: pathlib.Path,
) -> None:
    """A parent signed in on her device who opens the details address her new Done was
    answered with, while its cookie still waits, reads what stands with no petal."""
    settings = signed_in_household(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        client.post("/sign-in", data={"passphrase": HERS})
        first = client.get(f"{DETAILS}?return_to=week", headers=PAGE_HEADERS).text
        done = save(client, first, "done")
        client.post("/sign-out")
        client.post("/sign-in", data={"passphrase": THEIRS})
        theirs = client.get(done.headers["location"], headers=PAGE_HEADERS)

    landing = landing_in(done.headers["location"])
    assert theirs.status_code == 200
    assert theirs.headers["set-cookie"].startswith(f'{done_cookie(landing)}=""; ')
    assert "Student update: Done" in theirs.text
    assert UPDATE_SAVED not in theirs.text
    assert WELL_DONE not in theirs.text
    assert 'class="petal"' not in theirs.text


def test_a_refused_save_is_shown_on_the_details_with_what_she_typed() -> None:
    """No choice, a note of 501 code points, a field twice, a field of another form's, a way
    back these pages do not make, and an update another tab saved first are each answered on
    the details, with her words kept and a link from the top to the update; an uploaded file
    is a form that could not be read; a note of 500 code points with a character outside the
    basic plane saves; and the form that comes back carries the head as it stands, so the
    next save lands."""
    long_enough = "\U0001f33c" * 500
    with browser() as client:
        page = client.get(f"{DETAILS}?return_to=week", headers=PAGE_HEADERS).text
        no_choice = save(client, page, None, "kept <words>")
        too_long = save(client, page, "done", "x" * 501)
        fields = form_fields(page, f"{DETAILS_ACTIONS}/report")
        twice = client.post(
            f"{DETAILS_ACTIONS}/report",
            data={**fields, "status": "done", "note": ["one", "two"]},
        )
        stranger = save(client, page, "done", "kept words", channel="LMS")
        uploaded = client.post(
            f"{DETAILS_ACTIONS}/report",
            data={**fields, "status": "done"},
            files={"note": ("note.txt", b"words from a file", "text/plain")},
        )
        astray = save(client, page, "done", "kept words", return_to="https://example.org/")
        other_tab = save(client, page, "not_yet", "From the other tab.")
        behind = save(client, page, "done", "From this tab.")
        again = save(client, behind.text, "done", "From this tab.")
        editor = client.get(f"{DETAILS}?return_to=week&change=1", headers=PAGE_HEADERS).text
        unicode_note = save(client, editor, "done", long_enough)
        events = state_of(client).project_state.student_reports(ESSAY_ID)

    assert no_choice.status_code == 422
    assert CHOOSE_ONE in no_choice.text
    assert f'<a href="#update-problem-{ESSAY_ID}">Go to the update.</a>' in no_choice.text
    assert "kept &lt;words&gt;</textarea>" in no_choice.text
    assert f"<h1>{ESSAY_TITLE}</h1>" in no_choice.text
    assert too_long.status_code == 422
    assert NOTE_TOO_LONG in too_long.text
    assert 'aria-invalid="true" autofocus>\n' + "x" * 501 in too_long.text
    assert (twice.status_code, stranger.status_code) == (422, 422)
    assert all(BAD_FORM in answer.text for answer in (twice, stranger))
    store_free_page(uploaded, status=400, heading="Nothing was saved", alert=NOTHING_SAVED)
    assert "words from a file" not in uploaded.text
    assert astray.status_code == 422
    assert BAD_RETURN in astray.text
    assert "example.org" not in astray.text
    assert "kept words</textarea>" in astray.text
    assert other_tab.status_code == 303
    assert behind.status_code == 409
    assert SAVED_ELSEWHERE in behind.text
    assert "From this tab.</textarea>" in behind.text
    assert "From the other tab." in behind.text
    assert again.status_code == 303
    assert unicode_note.status_code == 303
    assert [item.note for item in events] == ["From the other tab.", "From this tab.", long_enough]


def test_a_stale_undo_a_crossed_update_and_an_assignment_taken_off_are_said_on_the_details() -> (
    None
):
    """An Undo from a page the chain moved past is 409 on the details; an update of another
    assignment named by the form is refused; and when the assignment is taken off the record
    between the page and the save, the answer is a small 404 with her choice and her words
    to copy, a safe way back, and nothing put back on record."""
    with browser() as client:
        report(client, ESSAY_ID, "done")
        report(client, QUIZ_ID, "done")
        store = state_of(client).project_state
        page = client.get(f"{DETAILS}?return_to=week", headers=PAGE_HEADERS).text
        editor = client.get(f"{DETAILS}?return_to=week&change=1", headers=PAGE_HEADERS).text
        undo_fields = form_fields(page, f"{DETAILS_ACTIONS}/undo-report")
        report(client, ESSAY_ID, "not_yet")
        stale_undo = client.post(f"{DETAILS_ACTIONS}/undo-report", data=undo_fields)
        theirs = store.student_reports(QUIZ_ID)[-1].report_id
        crossed = save(client, editor, "done", "kept words", expected_report_id=theirs)
        fresh = client.get(f"{DETAILS}?return_to=week&change=1", headers=PAGE_HEADERS).text
        store._connection.execute("DELETE FROM assignments WHERE assignment_id=?", (ESSAY_ID,))
        store._connection.commit()
        removed = save(client, fresh, "done", "Typed before it went.")
        still_gone = store.one_assignment(ESSAY_ID)

    assert stale_undo.status_code == 409
    assert CANNOT_UNDO in stale_undo.text
    assert f"<h1>{ESSAY_TITLE}</h1>" in stale_undo.text
    assert crossed.status_code == 422
    assert NOT_THIS_CARDS in crossed.text
    assert "kept words</textarea>" in crossed.text
    assert removed.status_code == 404
    assert GONE in removed.text
    assert "Your choice: Done. It was not saved." in removed.text
    assert "readonly>\nTyped before it went.</textarea>" in removed.text
    assert 'href="/student/due-this-week' in removed.text
    assert still_gone is None


def test_a_save_the_file_refuses_keeps_her_words_on_the_details_and_on_a_plain_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with browser() as client:
        store = state_of(client).project_state
        page = client.get(f"{DETAILS}?return_to=week", headers=PAGE_HEADERS).text
        store._connection.execute(
            "CREATE TRIGGER refuse_reports BEFORE INSERT ON student_reports "
            "BEGIN SELECT RAISE(ABORT, 'refused'); END"
        )
        store._connection.commit()
        refused = save(client, page, "not_yet", "kept <words>")

        def unreadable(*_: object, **__: object) -> None:
            msg = "the record could not be read"
            raise RuntimeError(msg)

        monkeypatch.setattr(student_routes, "detail_page", unreadable)
        unread = save(client, page, "not_yet", "kept <words>")
        monkeypatch.undo()
        nothing = store.student_reports(ESSAY_ID)

    assert refused.status_code == 500
    assert NOT_SAVED in refused.text
    assert f"<h1>{ESSAY_TITLE}</h1>" in refused.text
    assert "kept &lt;words&gt;</textarea>" in refused.text
    assert UPDATE_SAVED not in refused.text
    assert unread.status_code == 500
    assert NOT_SAVED in unread.text
    assert "readonly>\nkept &lt;words&gt;</textarea>" in unread.text
    assert nothing == []


def test_her_week_cards_still_save_as_they_did_and_offer_the_details() -> None:
    with browser() as client:
        week = client.get(HER_PAGE, headers=PAGE_HEADERS).text
        where = report(client, ESSAY_ID, "done")
        after = client.get(where, headers=PAGE_HEADERS).text

    assert (
        f'<a class="assignment-link" href="/student/assignments/{ESSAY_ID}'
        f'?return_to=week&amp;week={FIXTURE_WEEK}" '
        f'aria-label="Details: {ESSAY_TITLE}, World History">Details</a>'
    ) in week
    assert week.count(">Details</a>") == after.count(">Details</a>") == 7
    assert where == f"{HER_PAGE}?week={FIXTURE_WEEK}&saved={ESSAY_ID}#update-result-{ESSAY_ID}"
    assert form_fields(week, f"{DETAILS_ACTIONS}/report") == {
        "expected_report_id": "",
        "week": FIXTURE_WEEK,
        "in_place": f"a:{place_key(ESSAY_ID)}",
    }


# ------------------------------------------------------------- the gate, and the way back


def test_a_parent_reads_the_details_and_cannot_save_and_her_device_is_not_sent_to_the_family_page(
    tmp_path: pathlib.Path,
) -> None:
    """A device with no sign-in is sent to sign in. A parent's device reads the details with
    the way back to the family page, sees no form, and is answered 403 on a save made up by
    hand, on her current week whatever page it named. Her device asking for a way back to
    the family page gets her week instead; an altered cookie is no sign-in at all."""
    settings = signed_in_household(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        anonymous = client.get(DETAILS, headers=PAGE_HEADERS)
        client.post("/sign-in", data={"passphrase": THEIRS})
        theirs = client.get(f"{DETAILS}?return_to=family", headers=PAGE_HEADERS).text
        by_default = client.get(DETAILS, headers=PAGE_HEADERS).text
        forged = client.post(
            f"{DETAILS_ACTIONS}/report",
            data={
                "status": "done",
                "note": "",
                "expected_report_id": "",
                "report_view": "detail",
                "return_to": "family",
                "week": "",
                "plan_id": "",
            },
            headers=PAGE_HEADERS,
        )
        client.post("/sign-out")
        client.post("/sign-in", data={"passphrase": HERS})
        hers = client.get(f"{DETAILS}?return_to=family", headers=PAGE_HEADERS).text
        cookie = next(iter(client.cookies.jar))
        client.cookies.set(cookie.name, (cookie.value or "") + "x")
        altered = client.get(DETAILS, headers=PAGE_HEADERS)
        events = state_of(client).project_state.student_reports(ESSAY_ID)

    assert anonymous.status_code == 303
    assert anonymous.headers["location"].startswith("/sign-in")
    assert (
        '<h2 class="update-heading" id="update-or-turn-in" tabindex="-1">Student update</h2>'
    ) in theirs
    assert "Sign in as the student to update." in theirs
    assert "<legend>" not in theirs
    assert f'href="/parent?focus={ESSAY_ID}#update-{ESSAY_ID}">Back to family review</a>' in theirs
    assert "Back to family review" in by_default
    assert forged.status_code == 403
    assert NOT_HERS_TO_UPDATE in forged.text
    assert "<h1>Student week</h1>" in forged.text
    assert f"<h1>{ESSAY_TITLE}</h1>" not in forged.text
    assert "Back to the week" in hers
    assert "/parent" not in hers.split('<main id="main">', 1)[1].split("</main>", 1)[0]
    assert altered.status_code == 303
    assert events == []


def test_the_way_back_to_a_row_lands_on_the_family_page_when_no_update_is_listed() -> None:
    """Nothing is reported and the school has said nothing, so the family page lists no
    assignment updates. The way back from an assignment's details still names that
    assignment's row, and the page still has a place with that id to land on, once, in
    Recent activity, which says that nothing is listed. An ordinary visit has no such
    place."""
    with browser() as client:
        details = client.get(f"{DETAILS}?return_to=family", headers=PAGE_HEADERS).text
        link = re.search(r'<p class="return"><a href="([^"]+)"', details)
        assert link is not None
        href = link.group(1).replace("&amp;", "&")
        landed = client.get(href, headers=PAGE_HEADERS)
        ordinary = client.get("/parent", headers=PAGE_HEADERS).text

    assert href == f"/parent?focus={ESSAY_ID}#update-{ESSAY_ID}"
    assert landed.status_code == 200
    assert landed.text.count(f'id="update-{ESSAY_ID}"') == 1
    section = landed.text[landed.text.index('id="recent-activity"') :]
    section = section[: section.index("</section>")]
    assert f'<span id="update-{ESSAY_ID}" tabindex="-1"></span>' in section
    assert "No updates, checks or hand-in reports from" in section
    assert "<h3>" not in section
    assert f'id="update-{ESSAY_ID}"' not in ordinary


@pytest.mark.parametrize("plan_id", ["", "draft:plan:2026-08-19:abc12345"])
@pytest.mark.parametrize("action", ["report", "undo-report"])
def test_her_device_cannot_send_a_details_form_that_names_the_family_page(
    tmp_path: pathlib.Path, action: str, plan_id: str
) -> None:
    """The family page is not hers to go back to, so no page of hers writes a form that
    names it. A link that does falls back to her week without a word; a save or an Undo
    that does is refused, 422, on the details with her words kept, and nothing is
    written."""
    settings = signed_in_household(tmp_path)
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        client.post("/sign-in", data={"passphrase": HERS})
        page = client.get(f"{DETAILS}?return_to=family", headers=PAGE_HEADERS)
        written = form_fields(page.text, f"{DETAILS_ACTIONS}/report")
        if action == "undo-report":
            assert save(client, page.text, "not_yet", "Mine to undo.").status_code == 303
            standing = client.get(DETAILS, headers=PAGE_HEADERS).text
            fields = form_fields(standing, f"{DETAILS_ACTIONS}/undo-report")
        else:
            fields = {**written, "status": "done", "note": "kept words"}
        before = state_of(client).project_state.student_reports(ESSAY_ID)
        forged = client.post(
            f"{DETAILS_ACTIONS}/{action}",
            data={**fields, "return_to": "family", "week": "", "plan_id": plan_id},
            headers=PAGE_HEADERS,
        )
        after = state_of(client).project_state.student_reports(ESSAY_ID)

    assert page.status_code == 200
    assert "Back to the week" in page.text
    assert written["return_to"] == "week"
    assert forged.status_code == 422
    assert BAD_RETURN in forged.text
    assert f"<h1>{ESSAY_TITLE}</h1>" in forged.text
    assert "/parent" not in forged.text.split('<main id="main">', 1)[1].split("</main>", 1)[0]
    if action == "report":
        assert "kept words</textarea>" in forged.text
    assert after == before
    assert len(after) == (1 if action == "undo-report" else 0)


def test_a_form_from_the_details_is_held_to_this_origin_like_any_other() -> None:
    """The details' forms go through the routes her cards use, so a save or an undo sent from
    another origin, or from none, is refused before anything is read, whatever it says
    about where it came from."""
    with browser() as client:
        page = client.get(f"{DETAILS}?return_to=week", headers=PAGE_HEADERS).text
        fields = form_fields(page, f"{DETAILS_ACTIONS}/report")
        elsewhere = client.post(
            f"{DETAILS_ACTIONS}/report",
            data={**fields, "status": "done", "note": ""},
            headers={"Origin": "https://example.org"},
        )
        undo_elsewhere = client.post(
            f"{DETAILS_ACTIONS}/undo-report",
            data={"report_id": "report-x", "report_view": "detail", "week": ""},
            headers={"Origin": "null"},
        )
        looked = client.get(f"{DETAILS}?change=1&said=saved", headers=PAGE_HEADERS)
        events = state_of(client).project_state.student_reports(ESSAY_ID)

    assert (elsewhere.status_code, undo_elsewhere.status_code) == (403, 403)
    assert looked.status_code == 200
    assert events == []


@pytest.mark.parametrize(
    "query",
    [
        "return_to=https://example.org/",
        "return_to=//example.org",
        "return_to=week&week=not-a-day",
        "return_to=week&week=9999-12-31",
        "return_to=today&plan_id=draft:x",
        "return_to=family&plan_id=" + "x" * 300,
        "next=https://example.org/&return_to=elsewhere",
    ],
)
def test_a_way_back_these_pages_do_not_make_is_the_safe_default(query: str) -> None:
    with browser() as client:
        page = client.get(f"{DETAILS}?{query}", headers=PAGE_HEADERS)

    assert page.status_code == 200
    assert "example.org" not in page.text
    assert (
        f'<a href="/student/due-this-week?show={ESSAY_ID}#title-{ESSAY_ID}">Back to the week</a>'
    ) in page.text


def test_every_way_back_lands_where_it_says_and_opens_what_encloses_it() -> None:
    """Her week with the Done fold open around the card. Today's plan unfolded, which is the
    latest plan and not the one that was followed when a newer one took its place, and Today
    with a word when none is left. The family page at the row with its fold open, at the
    section when the row is in no group, and at the plan that was read, its folds open, or
    just the family page when that plan is not on the pages."""
    with browser(key=True) as client:
        namesake = walkthrough(client)
        none_yet = client.get(f"{DETAILS}?return_to=today", headers=PAGE_HEADERS).text
        assert client.post("/student/actions/plan", data=plan_form(client)).status_code == 303
        drafts = state_of(client).drafts
        first = drafts.latest_for(PLAN_DATE)
        assert first is not None
        assert client.post("/student/actions/plan", data=plan_form(client)).status_code == 303
        second = drafts.latest_for(PLAN_DATE)
        assert second is not None
        report(client, ESSAY_ID, "done")
        to_today = client.get(f"{DETAILS}?return_to=today", headers=PAGE_HEADERS).text
        to_week = client.get(
            f"{DETAILS}?return_to=week&week={FIXTURE_WEEK}", headers=PAGE_HEADERS
        ).text
        week_link = re.search(r'<p class="return"><a href="([^"]+)"', to_week)
        assert week_link is not None
        week = client.get(week_link.group(1).replace("&amp;", "&"), headers=PAGE_HEADERS).text
        to_old = client.get(
            f"{DETAILS}?return_to=family&plan_id={first.draft_id}", headers=PAGE_HEADERS
        ).text
        old_link = re.search(r'<p class="return"><a href="([^"]+)"', to_old)
        assert old_link is not None
        family_at_plan = client.get(
            old_link.group(1).replace("&amp;", "&"), headers=PAGE_HEADERS
        ).text
        to_nowhere = client.get(
            f"{DETAILS}?return_to=family&plan_id=draft:plan:none", headers=PAGE_HEADERS
        ).text
        family_at_row = client.get(f"/parent?focus={ESSAY_ID}", headers=PAGE_HEADERS).text
        family_no_row = client.get(f"/parent?focus={namesake}", headers=PAGE_HEADERS).text

    assert NO_PLAN_NOW in none_yet
    assert 'href="/student/due-this-week#today">Back to Today</a>' in none_yet
    assert "show_plan=1#todays-plan" in to_today
    assert anchor_for(first.draft_id) not in to_today
    assert '<details class="steps reported-done" open>' in week
    assert (
        f"plan={escape(first.draft_id).replace(':', '%3A')}#{anchor_for(first.draft_id)}" in to_old
    )
    assert re.search(
        r'<details class="steps panel-fold" open>\s*<summary>Earlier plans</summary>',
        family_at_plan,
    )
    assert re.search(r"<details open>\s*<summary>The plan as it was", family_at_plan)
    assert '<p class="return"><a href="/parent">Back to family review</a>' in to_nowhere
    assert f'<li class="compact-row entry-update" id="update-{ESSAY_ID}"' in family_at_row
    assert f'<span id="update-{namesake}" tabindex="-1"></span>' in family_no_row
    assert family_no_row.count(f'id="update-{namesake}"') == 1
    assert "Marked checked" not in family_no_row


# ------------------------------------------------------------- what her week's card leaves out


def details_of(client: TestClient, assignment_id: str) -> str:
    answer = client.get(f"/student/assignments/{assignment_id}", headers=PAGE_HEADERS)
    assert answer.status_code == 200, answer.text[:300]
    return main_of(answer.text)


def evidence_of(details: str) -> str:
    start = details.index('<section class="evidence" id="evidence"')
    return element_from(details, start)


@pytest.mark.parametrize("reader", ["her", "a parent"])
def test_what_a_card_leaves_out_is_read_on_the_assignments_details(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """Every claim a source made about the date, a value that was not read as a date, a
    family entry that differs, the school's instruction, a parent's note, and that a
    parent entered the assignment are each on its details, for her and for a parent."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        doubted = evidence_of(details_of(client, WEEK_DATE_IN_DOUBT))
        differs = evidence_of(details_of(client, WEEK_PARENT_SAYS_ANOTHER_DATE))
        instructed = details_of(client, WEEK_DUE_TOMORROW)
        entered = details_of(client, WEEK_DUE_LATER)

    assert "What the sources say" in words(doubted)
    for claim in ("school portal: 2026-08-20", "school email: 2026-08-22"):
        assert f"<li>{claim}</li>" in doubted
    assert f"family entry: {WEEK_UNREAD_CLAIM} Not read as a date." in words(doubted)
    assert "<li>family entry: 2026-08-25</li>" in differs
    assert "Instructions from the school" in words(instructed)
    assert f'<q class="authored-text">{WEEK_INSTRUCTION}</q>' in instructed
    assert f"A parent wrote: {WEEK_PARENT_NOTE}" in words(entered)
    assert "Entered by a parent." in words(evidence_of(entered))


@pytest.mark.parametrize("reader", READERS)
def test_sources_that_disagree_are_said_to_be_below_only_where_they_are_listed(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """Where the sources disagree, the line under the date says they give different ones.
    The details, which list the sources under it, say the sources below; the card on her
    week, which leaves the list to the details, does not say below."""
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        card = words(card_of(main_of(page_of(client)), WEEK_DATE_IN_DOUBT))
        details = words(details_of(client, WEEK_DATE_IN_DOUBT))

    assert "Date from the family's record; the sources give different ones." in card
    assert "sources below" not in card
    assert "Date from the family's record; the sources below give different ones." in details
