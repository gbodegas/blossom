# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Her week offers Done and Not yet on each card she has not reported done, and shows the
whole form only when a response or Change is about it.

On an ordinary visit a card with no update has a Done and a Not yet button, each of which
saves that report through the update route, with an optional note folded beside them; a
card left Not yet has Done beside its Change and Undo, and Done keeps her note. A card's
facts, its links, its hand-in line and any line a save or a refusal left stay outside these
forms. An address that asks to change a card, a refusal of her update, and a save refused
because the card changed elsewhere show that card's whole form on the server, with what she
chose and typed. The details keep their form, and a parent reads no form and no button.

Each card holds her work and Turning it in, with every form and button the card has, in
one Update fold. The fold is closed on an ordinary visit and open for the one card a
response is about, a press lands on a place inside no closed fold, and the forms and
controls of a card are the listed ones.

The fixture week and a made-up ordinary week through the app, a pinned day, synthetic
words, and forms read from the pages' own HTML. No model is asked.
"""

import pathlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from typing import Final

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from blossom.reconciliation import SourceChannel
from blossom.routes.navigation import INSTRUCTIONS, assignment_anchor, details_href
from blossom.school_instructions import InstructionChoice, InstructionSeen
from blossom.stores.project_state import ProjectStateStore
from tests.support import (
    ARRIVAL_CUE,
    DETAILS,
    ESCAPED,
    ESSAY,
    ESSAY_ID,
    ESSAY_TITLE,
    FIXTURE_WEEK,
    HER_PAGE,
    LATER_WEEK,
    MADE_UP_WEEKS,
    NONE_APPLIES,
    NOW,
    ORDINARY_WEEK_ASSIGNMENTS,
    PAGE_HEADERS,
    PLAN_DATE,
    QUIZ_ID,
    READERS,
    READING_LOG_ID,
    REPORT,
    SYLLABUS_ID,
    UNDO,
    WEEK_CROWD,
    WEEK_DONE,
    WEEK_DUE_BEFORE_TODAY,
    WEEK_DUE_LATER,
    WEEK_PLAIN,
    Answer,
    after,
    already_undone,
    bad_return,
    browser,
    card_for,
    card_of,
    conflict,
    control_names,
    declared_for,
    due,
    element_from,
    failed_undo,
    failed_write,
    form_fields,
    is_open,
    lands_on,
    main_of,
    malformed,
    no_choice,
    not_this_cards,
    note_too_long,
    ordinary_week,
    page_of,
    pressed_form,
    reading,
    reads_as_parent,
    refuse_writes,
    reported,
    save,
    saved,
    saved_again,
    school_missing,
    stale_undo,
    store_of,
    summary_of,
    undone,
    update_fold,
    week_card,
    whole_form,
    words,
)

UNREPORTED: Final = (
    "assignment-science-fair-proposal",
    "assignment-textbook-cover",
    ESSAY_ID,
    QUIZ_ID,
    SYLLABUS_ID,
    "assignment-algebra-set",
    READING_LOG_ID,
)
"""Every assignment of the fixture week with no update of hers, in page order: five cards,
then two rows due later."""
DONE_MEANS: Final = (
    '<p class="note" id="done-means">Done means you have finished your part. It does not turn '
    "work in.</p>"
)
KEPT_NOTE: Final = "Ask about question 3\nand the map"
APPLIES: Final = "Name the three canals the chapter compares."
EARLIER: Final = "Bring a ruler for the timeline."
WAITING: Final = "Answer in full sentences."
LONG_INSTRUCTION: Final = (
    "Read every page of the chapter and answer each question in full. " * 500
).strip()


# ------------------------------------------------------------------ the record


def her_reports(store: ProjectStateStore) -> list[tuple[object, ...]]:
    """Every update of hers the record holds, in the order kept."""
    rows: list[tuple[object, ...]] = store._connection.execute(
        "SELECT * FROM student_reports ORDER BY rowid"
    ).fetchall()
    return rows


# ------------------------------------------------------------------ reading a page


@dataclass(frozen=True)
class Form:
    """One update form on her week: the card or row it sits in, and the form whole."""

    owner: str
    html: str


FORM_ID: Final = r'(?: id="update-form-[^"]*")?'
"""The id an update form with a note she can type in carries, which the buttons about turning
it in join."""
WHOLE_FORM: Final = re.compile(
    r'<form method="post" action="[^"]*/report" class="report"' + FORM_ID + ">"
)
QUICK_FORM: Final = re.compile(
    r'<form method="post" action="[^"]*/report" class="quick"' + FORM_ID + ">"
)
ITEM: Final = re.compile(r'<(?:article|li)\b[^>]*\sid="(assignment-[^"]*)"')
OWNER: Final = re.compile(r'(?<![\w-])id="(assignment-[^"]*)"')
QUICK_BUTTON: Final = re.compile(
    r'<button type="submit" name="status" value="(done|not_yet)" class="(?:primary|secondary)"'
    r' aria-label="([^"]*)"(?: aria-describedby="done-means")?>'
)
"""A button that saves one report on its own. Done is described by the page's one line that
says what Done means."""
QUICK_ONLY: Final = re.compile(
    r'<form method="post" action="[^"]*/report" class="quick"' + FORM_ID + r">\s*"
    r'(?:<details class="steps note-fold">.*</details>\s*)?'
    r'(?:<input type="hidden" name="[^"]+" value="[^"]*">\s*)+'
    r'(?:<div class="actions">\s*(?:<button [^>]*>[^<]*</button>\s*){2}</div>'
    r"|<button [^>]*>[^<]*</button>)\s*</form>",
    re.S,
)


def closing(page: str, start: int) -> int:
    """Where the fold that opens at ``start`` ends: the start of its own ``</details>``."""
    depth = 0
    for tag in re.finditer(r"<details\b|</details>", page[start:]):
        depth += 1 if tag.group(0) == "<details" else -1
        if depth == 0:
            return start + tag.start()
    raise AssertionError(page[start : start + 80])


def forms_of(page: str, pattern: re.Pattern[str]) -> list[Form]:
    """Every update form of one kind on the page, in order, each with its owner."""
    return [
        Form(
            OWNER.findall(page, 0, start.start())[-1],
            page[start.start() : page.index("</form>", start.start()) + len("</form>")],
        )
        for start in pattern.finditer(page)
    ]


def whole_forms(page: str) -> list[str]:
    """The card or row of each whole update form on the page: the one with Done and Not yet
    as a choice, a note, and Save update."""
    return [form.owner for form in forms_of(page, WHOLE_FORM)]


def quick_forms(page: str) -> list[Form]:
    """Each form of Done and Not yet buttons on the page."""
    return forms_of(page, QUICK_FORM)


def quick_buttons(html: str) -> list[tuple[str, str]]:
    """Each Done or Not yet button that saves on its own, as (the status it saves, its
    label)."""
    return QUICK_BUTTON.findall(html)


def folds_holding(html: str, at: int) -> list[str]:
    """The opening tag of each fold that holds the place ``at``, the outermost first."""
    held: list[str] = []
    for tag in re.finditer(r"<details\b[^>]*>|</details>", html[:at]):
        if tag.group(0) == "</details>":
            held.pop()
        else:
            held.append(tag.group(0))
    return held


UPDATE_FOLD: Final = re.compile(r'<details class="card-update"( open)?>')
"""The opening tag of a card's Update fold, closed or open."""


def update_open(item: str) -> bool:
    """Whether the one Update fold of a card is open."""
    (opened,) = UPDATE_FOLD.findall(item)
    return bool(opened)


def items(page: str) -> dict[str, str]:
    """Each card on the page, of the week's homework and of the work due later, by its id,
    whole."""
    return {found.group(1): element_from(page, found.start()) for found in ITEM.finditer(page)}


def without_the_form(item: str) -> str:
    """A card or row with its update form taken out, whichever kind it has, or as it is when
    it has none."""
    for form in forms_of(item, WHOLE_FORM) + forms_of(item, QUICK_FORM):
        item = item.replace(form.html, "")
    return item


def autofocused(page: str) -> list[str]:
    """The opening tag of each element the page asks to take the focus as it arrives."""
    return re.findall(r"<[a-zA-Z][^<>]*\sautofocus(?=[\s>])[^<>]*>", page)


def check_the_cards(page: str) -> None:
    """Every update form of a card is inside the card's one Update fold and inside no other
    fold. A card that shows its whole form has that fold open, so the form is in view, and
    at most one card's Update fold is open on a page. A card with no update shows its whole
    form or its Done and Not yet buttons, never both; one left Not yet has Done beside
    Change; one reported done has neither; each set of buttons holds a folded note and
    hidden fields alone; and at most one element asks for the focus."""
    assert "update-fold" not in page
    assert len([name for name, item in items(page).items() if update_open(item)]) <= 1
    for name, item in items(page).items():
        whole, quick = forms_of(item, WHOLE_FORM), forms_of(item, QUICK_FORM)
        standing = re.search(r'<span class="pill">Your update: (Done|Not yet)</span>', item)
        assert len(whole) + len(quick) <= 1, name
        for form in whole + quick:
            (around,) = folds_holding(item, item.index(form.html))
            assert UPDATE_FOLD.fullmatch(around), (name, around)
        if whole:
            assert update_open(item), name
        if whole or 'class="actions"' not in item:
            # The whole form is shown, or the reader has nothing to press here.
            assert quick_buttons(item) == [], name
            continue
        expected = (
            ["done", "not_yet"] if not standing else ["done"] if standing[1] == "Not yet" else []
        )
        assert [status for status, _ in quick_buttons(item)] == expected, name
        for form in quick:
            assert form.owner == name
            assert QUICK_ONLY.fullmatch(form.html), (name, form.html[:400])
    assert len(autofocused(page)) <= 1, autofocused(page)


# ------------------------------------------------------------------ the responses


def then_shown(press: Callable[[TestClient], Answer]) -> Callable[[TestClient], Answer]:
    """A press answered by a redirect, as the page the redirect opens."""
    return lambda client: after(client, press(client))


def arrival(client: TestClient) -> Answer:
    return client.get(HER_PAGE, headers=PAGE_HEADERS)


def shown(client: TestClient) -> Answer:
    return client.get(HER_PAGE, params={"show": ESSAY_ID}, headers=PAGE_HEADERS)


def followed(client: TestClient, page: str, pattern: str) -> Answer:
    """The page a link on ``page`` opens, the first whose opening tag matches ``pattern``,
    through the redirect that answers a link carrying the cards a visit keeps in place."""
    link = re.search(pattern, page, re.S)
    assert link is not None, pattern
    answer = client.get(link.group(1).replace("&amp;", "&"), headers=PAGE_HEADERS)
    return after(client, answer) if answer.status_code == 303 else answer


def to_check(client: TestClient) -> Answer:
    reported(store_of(client), "done", QUIZ_ID)
    store_of(client).record_status_reports(QUIZ_ID, [school_missing(PLAN_DATE)])
    return followed(
        client,
        page_of(client),
        r'<p class="confidence disagree to-check" role="status">.*?<a href="([^"]+)"',
    )


def kept_as_it_is(client: TestClient) -> Answer:
    reported(store_of(client), "not_yet")
    return followed(client, week_card(client), r'<a class="cancel" href="([^"]+)"')


def asks_to_change(assignment_id: str, **params: str) -> Callable[[TestClient], Answer]:
    def asked(client: TestClient) -> Answer:
        return client.get(
            HER_PAGE, params={"change": assignment_id, **params}, headers=PAGE_HEADERS
        )

    return asked


def edit_saved(client: TestClient) -> Answer:
    reported(store_of(client), "not_yet")
    return asks_to_change(ESSAY_ID)(client)


def conflict_undone(client: TestClient) -> Answer:
    store = store_of(client)
    reported(store, "not_yet")
    card = week_card(client)
    head = store.student_reports(ESSAY_ID)[-1].report_id
    store.undo_report(ESSAY_ID, head, now=NOW, today=PLAN_DATE)
    return save(client, card, "done", "Mine.")


# case: (make the response, its status, the assignment whose whole form it shows, or none)
RESPONSES: Final[dict[str, tuple[Callable[[TestClient], Answer], int, str | None]]] = {
    "arrival": (arrival, 200, None),
    "show=": (shown, 200, None),
    "a school report to check": (to_check, 200, None),
    "Keep it as it is": (kept_as_it_is, 200, None),
    "edit intent, a card": (asks_to_change(ESSAY_ID), 200, ESSAY_ID),
    "edit intent, a row due later": (asks_to_change(READING_LOG_ID), 200, READING_LOG_ID),
    "edit intent, a card shown apart": (asks_to_change(ESSAY_ID, week=LATER_WEEK), 200, ESSAY_ID),
    "edit intent, a card with an update": (edit_saved, 200, ESSAY_ID),
    "no choice": (no_choice, 422, ESSAY_ID),
    "note too long": (note_too_long, 422, ESSAY_ID),
    "form not whole": (malformed, 422, ESSAY_ID),
    "bad return": (bad_return, 422, ESSAY_ID),
    "not this card's": (not_this_cards, 422, ESSAY_ID),
    "failed write": (failed_write, 500, ESSAY_ID),
    "conflict, saved elsewhere": (conflict, 409, ESSAY_ID),
    "conflict, undone elsewhere": (conflict_undone, 409, ESSAY_ID),
    "a save": (then_shown(saved), 200, None),
    "the same save again": (then_shown(saved_again), 200, None),
    "an undo to no update": (then_shown(undone), 200, None),
    "a stale undo": (stale_undo, 409, None),
    "an undo already made": (already_undone, 409, None),
    "a failed undo": (failed_undo, 500, None),
}


# ------------------------------------------------------------------ which form a response shows


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("case", list(RESPONSES))
def test_only_the_card_a_response_is_about_shows_its_whole_form(
    case: str, reader: str, tmp_path: pathlib.Path
) -> None:
    make, status, about = RESPONSES[case]
    with reading(reader, tmp_path) as client:
        answer = make(client)
    page = main_of(answer.text)

    assert answer.status_code == status, answer.text[:300]
    assert whole_forms(page) == ([] if about is None else [assignment_anchor(about)])
    assert quick_forms(page)
    check_the_cards(page)


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_an_ordinary_visit_offers_done_and_not_yet_on_every_card_with_no_update(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """Each button is inside its card's Update fold, which is closed on an ordinary visit,
    names its assignment, and is described by the one line that says what Done means; the
    note waits folded in the same form."""
    with reading(reader, tmp_path) as client:
        page = main_of(page_of(client))

    assert [name for name, item in items(page).items() if update_open(item)] == []
    quick = quick_forms(page)
    assert [form.owner for form in quick] == [assignment_anchor(name) for name in UNREPORTED]
    assert whole_forms(page) == []
    assert quick_buttons(quick[2].html) == [
        ("done", f"Done: {ESSAY_TITLE}, {ESSAY.course}"),
        ("not_yet", f"Not yet: {ESSAY_TITLE}, {ESSAY.course}"),
    ]
    assert '<details class="steps note-fold">' in quick[2].html
    assert 'type="radio"' not in "".join(form.html for form in quick)
    assert page.count(DONE_MEANS) == 1
    assert not any("Done means" in card_for(page, name) for name in UNREPORTED[:5])
    assert autofocused(page) == []
    check_the_cards(page)


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_refused_form_opens_with_what_she_chose_and_typed(
    reader: str, tmp_path: pathlib.Path
) -> None:
    """A refusal about a field puts the focus on it inside the open fold; one about the
    form is said on the card's line, outside the fold, which takes the focus."""
    with reading(reader, tmp_path) as client:
        unchosen = main_of(no_choice(client).text)
        general = main_of(failed_write(client).text)
    radio = '<input type="radio" name="status" value="done" autofocus>'
    line = (
        f'<p class="problem" role="alert" id="update-problem-{ESSAY_ID}" tabindex="-1" autofocus>'
    )

    (form,) = forms_of(unchosen, WHOLE_FORM)
    assert form.owner == assignment_anchor(ESSAY_ID)
    assert radio in form.html
    assert ">\nkept</textarea>" in form.html
    assert autofocused(unchosen) == [radio]
    (form,) = forms_of(general, WHOLE_FORM)
    assert 'value="not_yet" checked>' in form.html
    assert ">\nkept</textarea>" in form.html
    assert autofocused(general) == [line]
    assert line in without_the_form(card_for(general, ESSAY_ID))
    assert "update-result" not in card_for(general, ESSAY_ID)


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_save_refused_after_an_undo_elsewhere_shows_the_form_under_her_unsaved_update(
    reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        answer = conflict_undone(client)
    card = card_for(main_of(answer.text), ESSAY_ID)

    (form,) = forms_of(card, WHOLE_FORM)
    assert re.search(
        r'<h5 class="update-heading">Your unsaved update</h5>\s*<form method="post"', card
    )
    assert update_open(card)
    assert 'value="done" checked>' in form.html
    assert ">\nMine.</textarea>" in form.html
    assert quick_forms(card) == []
    assert '<p class="update-summary">' not in card
    assert f'id="update-problem-{ESSAY_ID}"' in without_the_form(card)


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_the_lines_a_save_or_an_undo_leaves_stay_outside_the_buttons_it_offers_again(
    reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        restored = card_for(main_of(after(client, undone(client)).text), ESSAY_ID)
        stale = card_for(main_of(already_undone(client).text), ESSAY_ID)

    for card, line in (
        (restored, f'<p class="note update-result" role="status" id="update-result-{ESSAY_ID}"'),
        (stale, f'<p class="problem" role="alert" id="update-problem-{ESSAY_ID}"'),
    ):
        (form,) = quick_forms(card)
        assert [status for status, _ in quick_buttons(form.html)] == ["done", "not_yet"]
        assert line in without_the_form(card)
        assert line not in form.html


# ------------------------------------------------------------------ what stays outside the form


def a_crowded_week(client: TestClient) -> None:
    store = store_of(client)
    store.put_on_record(
        [due(f"crowd-{n}", f"Crowd set {n}", date(2026, 8, 20 + n % 3)) for n in range(14)], {}
    )
    reported(store, "done", "assignment-science-fair-proposal")


def every_card_done(client: TestClient) -> None:
    for item in store_of(client).all_assignments():
        reported(store_of(client), "done", item.assignment_id)


def waiting_for_review(store: ProjectStateStore, assignment_id: str, text: str) -> None:
    """A school note kept waiting for a parent's review, as the startup rule keeps one found
    in the old note field."""
    held = store.school_instruction_readings([assignment_id]).readable[assignment_id]
    with store._lock, store._writing():
        store._insert_instruction_locked(
            assignment_id,
            InstructionSeen(text, SourceChannel.EMAIL),
            "awaiting",
            held.revision + 1,
            imported_by=None,
            settled_by=None,
            now=None,
            today=None,
        )


def settled(
    store: ProjectStateStore, assignment_id: str, seen: list[str], choice: InstructionChoice | None
) -> None:
    store.settle_school_instructions(
        assignment_id,
        [InstructionSeen(text, SourceChannel.LMS) for text in seen],
        choice,
        authored_by="parent",
        now=NOW,
        today=PLAN_DATE,
    )


def instructions(client: TestClient) -> None:
    """The essay with a long instruction and a short one that apply, an earlier one and one
    waiting for review; the quiz with one that applies; the syllabus with an earlier one
    alone."""
    store = store_of(client)
    for name, first in ((ESSAY_ID, LONG_INSTRUCTION), (QUIZ_ID, APPLIES), (SYLLABUS_ID, EARLIER)):
        settled(store, name, [first], None)
    revisions = store.school_instruction_readings([ESSAY_ID, SYLLABUS_ID]).readable
    shown_ = (LONG_INSTRUCTION, APPLIES, EARLIER)
    applies = frozenset({LONG_INSTRUCTION, APPLIES})
    choice = InstructionChoice(revisions[ESSAY_ID].revision, shown_, applies)
    settled(store, ESSAY_ID, [APPLIES, EARLIER], choice)
    waiting_for_review(store, ESSAY_ID, WAITING)
    none = InstructionChoice(revisions[SYLLABUS_ID].revision, (EARLIER,), frozenset(), True)
    settled(store, SYLLABUS_ID, [], none)


# week: (arrange it, how many cards and rows offer Done and Not yet)
WEEKS: Final[dict[str, tuple[Callable[[TestClient], None], int]]] = {
    "quiet": (lambda client: None, 7),
    "crowded": (a_crowded_week, 20),
    "all done": (every_card_done, 0),
    "long, several and waiting instructions": (instructions, 7),
}


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("week", list(WEEKS))
def test_a_cards_facts_links_and_lines_stay_outside_its_buttons(
    week: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """The form of Done and Not yet holds its folded note and the buttons alone. The title,
    the course, the due line, Details and Read instructions are on the card outside its
    Update fold; the hand-in line is in the fold, outside the form. The school's words that
    apply, and its earlier ones folded, are read where Read instructions leads: on the
    assignment's details."""
    arrange, count = WEEKS[week]
    with reading(reader, tmp_path) as client:
        arrange(client)
        page = main_of(page_of(client))
        edited = main_of(page_of(client, change=ESSAY_ID))
        records = {
            assignment_anchor(item.assignment_id): item
            for item in store_of(client).all_assignments()
        }
        details = main_of(client.get(DETAILS, headers=PAGE_HEADERS).text)

    check_the_cards(page)
    check_the_cards(edited)
    offered = {name: item for name, item in items(page).items() if quick_forms(item)}
    assert len(offered) == count
    for name, item in offered.items():
        record = records[name]
        fold = update_fold(item, reader)
        on_the_card = item.replace(fold, "")
        assert re.search(rf"<h3\b[^>]*>{re.escape(record.title)}</h3>", on_the_card), name
        assert record.course in on_the_card
        assert '<p class="due">' in on_the_card, name
        assert 'aria-label="Details: ' in on_the_card
        assert '<div class="hand-in-line">' in fold
        assert '<div class="hand-in-line">' not in on_the_card
        assert '<div class="hand-in-line">' not in "".join(form.html for form in quick_forms(item))
    if week.startswith("long"):
        essay = items(page)[assignment_anchor(ESSAY_ID)]
        to_read = details_href(ESSAY_ID, fragment=INSTRUCTIONS, return_to="week", week=FIXTURE_WEEK)
        assert (
            f'href="{escape(to_read)}" aria-label="Read instructions: '
            f'{ESSAY_TITLE}, {ESSAY.course}">Read instructions</a>'
        ) in essay.replace(update_fold(essay, reader), "")
        assert "From the school: " not in essay
        assert lands_on(details, to_read)
        said = 'From the school portal: <q class="authored-text">'
        assert f"{said}{LONG_INSTRUCTION}</q>" in details
        assert f"{said}{APPLIES}</q>" in details
        assert '<details class="earlier-instructions">' in details


# ------------------------------------------------------------------ the other folds, apart


def reported_done(page: str) -> list[tuple[bool, list[str]]]:
    """Each Reported done fold: whether it arrives open, and the cards or rows inside it."""
    return [
        (bool(fold.group(1)), ITEM.findall(page[fold.start() : closing(page, fold.start())]))
        for fold in re.finditer(r'<details class="steps reported-done"( open)?>', page)
    ]


def done_result(client: TestClient) -> Answer:
    return after(client, save(client, week_card(client, QUIZ_ID), "done", "", QUIZ_ID))


def done_problem(client: TestClient) -> Answer:
    card = week_card(client, QUIZ_ID)
    reported(store_of(client), "not_yet", QUIZ_ID)
    reported(store_of(client), "done", QUIZ_ID)
    return save(client, card, "done", "Mine.", QUIZ_ID)


# case: (make the response, whether it names the card in the first Reported done fold)
DONE_RESPONSES: Final[dict[str, tuple[Callable[[TestClient], Answer], bool]]] = {
    "arrival": (arrival, False),
    "show=": (lambda client: client.get(HER_PAGE, params={"show": QUIZ_ID}), True),
    "change=": (asks_to_change(QUIZ_ID), True),
    "a school report to check": (to_check, True),
    "a result": (done_result, True),
    "a problem": (done_problem, True),
}


@pytest.mark.parametrize("case", list(DONE_RESPONSES))
def test_reported_done_holds_the_done_work_and_opens_for_what_a_response_names(
    case: str,
) -> None:
    make, names_it = DONE_RESPONSES[case]
    with browser() as client:
        reported(store_of(client), "done", QUIZ_ID)
        reported(store_of(client), "done", READING_LOG_ID)
        page = main_of(make(client).text)

    assert reported_done(page) == [
        (names_it, [assignment_anchor(QUIZ_ID)]),
        (False, [assignment_anchor(READING_LOG_ID)]),
    ]
    check_the_cards(page)


def earlier_fold(item: str) -> str:
    start = item.index('<details class="earlier-instructions">')
    return item[start : closing(item, start) + len("</details>")]


EARLIER_RESPONSES: Final[dict[str, Callable[[TestClient], Answer]]] = {
    "arrival": arrival,
    "edit intent": asks_to_change(ESSAY_ID),
    "a refusal": no_choice,
    "a conflict": conflict,
    "a save": then_shown(saved),
}


@pytest.mark.parametrize("case", list(EARLIER_RESPONSES))
def test_earlier_instructions_are_folded_and_waiting_ones_apart_from_what_applies(
    case: str,
) -> None:
    """Whatever her week last answered with, its cards hold none of the school's words.
    The details of each assignment hold the earlier ones alone in a closed fold, and the
    ones waiting for a parent's review under a heading of their own, each said not to
    apply and apart from the ones that do."""
    with browser() as client:
        instructions(client)
        week = main_of(EARLIER_RESPONSES[case](client).text)
        essay = main_of(client.get(DETAILS, headers=PAGE_HEADERS).text)
        syllabus = main_of(
            client.get(f"/student/assignments/{SYLLABUS_ID}", headers=PAGE_HEADERS).text
        )
        page = essay + syllabus

    assert "earlier-instructions" not in week
    for said in (APPLIES, EARLIER, WAITING):
        assert said not in week

    assert " ".join(earlier_fold(essay).split()) == (
        '<details class="earlier-instructions"> <summary>Earlier instructions from the school'
        "</summary> <ul> <li>From the school portal, earlier: "
        f'<q class="authored-text">{EARLIER}</q> <span class="source">'
        "It does not apply now.</span></li> </ul> </details>"
    )
    assert words(earlier_fold(syllabus)) == (
        "Earlier instructions from the school From the school portal, earlier: "
        f"{EARLIER} It does not apply now."
    )
    in_the_open = essay.replace(earlier_fold(essay), "")
    waiting = in_the_open.split('id="waiting-instructions"', 1)[1].split("</ul>", 1)[0]
    assert words(waiting.split(">", 1)[1]) == (
        "Waiting for a parent's review From the school email, waiting for a parent's "
        f"review: {WAITING} It does not apply until then."
    )
    assert f': <q class="authored-text">{APPLIES}</q></p>' in in_the_open.replace(waiting, "")
    assert APPLIES in essay.replace(earlier_fold(essay), "")
    assert NONE_APPLIES in syllabus.replace(earlier_fold(syllabus), "")
    assert '<details class="earlier-instructions" open' not in page


# ------------------------------------------------------------------ a card with an update


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_card_left_not_yet_keeps_its_summary_change_and_undo_and_offers_done(
    reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        store = store_of(client)
        reported(store, "not_yet")
        card = card_for(page_of(client), ESSAY_ID)
        changing = card_for(page_of(client, week=FIXTURE_WEEK, change=ESSAY_ID), ESSAY_ID)
        back = card_for(
            followed(client, changing, r'<a class="cancel" href="([^"]+)"').text, ESSAY_ID
        )
        undone_ = client.post(UNDO, data=form_fields(card, UNDO), headers=PAGE_HEADERS)
        left = store.student_reports(ESSAY_ID)

    for each in (card, changing, back):
        assert "update-fold" not in each
        assert '<span class="pill">Your update: Not yet</span>' in each
    assert ">Change<span" in card
    assert [status for status, _ in quick_buttons(card)] == ["done"]
    assert [status for status, _ in quick_buttons(back)] == ["done"]
    assert quick_buttons(changing) == []
    assert ">Change<span" not in changing
    assert 'value="not_yet" checked>' in changing
    assert ">Keep it as it is</a>" in changing
    assert ">Change<span" in back
    assert undone_.status_code == 303
    assert [event.operation for event in left] == ["report", "undo"]


# ------------------------------------------------------------------ Done and Not yet on the card


def pressed(client: TestClient, card: str, status: str, **typed: str) -> Answer:
    """One of the card's buttons pressed, sending what the card's form holds as a browser
    would, the pressed button's status among it, and any note she typed in the fold."""
    return client.post(
        REPORT, data={**whole_form(card, REPORT), "status": status, **typed}, headers=PAGE_HEADERS
    )


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize(("status", "said"), [("done", "Done"), ("not_yet", "Not yet")])
def test_one_press_on_a_card_saves_that_report_through_the_update_route(
    status: str, said: str, reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        card = card_for(main_of(page_of(client)), ESSAY_ID)
        answer = pressed(client, card, status)
        shown = after(client, answer)
        events = store_of(client).student_reports(ESSAY_ID)

    assert answer.status_code == 303, answer.text[:300]
    assert [(event.operation, event.status, event.note) for event in events] == [
        ("report", status, None)
    ]
    assert f'<span class="pill">Your update: {said}</span>' in card_for(shown.text, ESSAY_ID)


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_note_typed_in_the_fold_is_saved_with_the_button_pressed(
    reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        card = card_for(main_of(page_of(client)), ESSAY_ID)
        answer = pressed(client, card, "not_yet", note="Halfway through the outline")
        events = store_of(client).student_reports(ESSAY_ID)

    assert answer.status_code == 303, answer.text[:300]
    assert [(event.status, event.note) for event in events] == [
        ("not_yet", "Halfway through the outline")
    ]


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_done_on_a_card_left_not_yet_keeps_her_note(reader: str, tmp_path: pathlib.Path) -> None:
    """The note stands until she changes or clears it through Change; one press of Done
    carries it as it stands."""
    with reading(reader, tmp_path) as client:
        store = store_of(client)
        store.report_status(
            ESSAY_ID, "not_yet", KEPT_NOTE, expected_head=None, now=NOW, today=PLAN_DATE
        )
        card = card_for(main_of(page_of(client)), ESSAY_ID)
        answer = pressed(client, card, "done")
        events = store.student_reports(ESSAY_ID)

    assert quick_buttons(card) == [("done", f"Done: {ESSAY_TITLE}, {ESSAY.course}")]
    assert answer.status_code == 303, answer.text[:300]
    assert [(event.status, event.note) for event in events] == [
        ("not_yet", KEPT_NOTE),
        ("done", KEPT_NOTE),
    ]


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_second_press_of_the_same_button_saves_once(reader: str, tmp_path: pathlib.Path) -> None:
    with reading(reader, tmp_path) as client:
        card = card_for(main_of(page_of(client)), ESSAY_ID)
        first = pressed(client, card, "done")
        second = pressed(client, card, "done")
        events = store_of(client).student_reports(ESSAY_ID)

    assert (first.status_code, second.status_code) == (303, 303)
    assert [event.status for event in events] == ["done"]


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_press_on_a_card_another_device_has_updated_is_refused_with_her_choice_kept(
    reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        card = card_for(main_of(page_of(client)), ESSAY_ID)
        reported(store_of(client), "not_yet")
        answer = pressed(client, card, "done")
        events = store_of(client).student_reports(ESSAY_ID)
    shown = card_for(main_of(answer.text), ESSAY_ID)

    assert answer.status_code == 409, answer.text[:300]
    assert [event.status for event in events] == ["not_yet"]
    assert '<h5 class="update-heading">Your unsaved update</h5>' in shown
    assert update_open(shown)
    (form,) = forms_of(shown, WHOLE_FORM)
    assert 'value="done" checked>' in form.html
    assert "update-result" not in shown


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
def test_a_press_the_file_refuses_never_reads_as_saved(reader: str, tmp_path: pathlib.Path) -> None:
    with reading(reader, tmp_path) as client:
        card = card_for(main_of(page_of(client)), ESSAY_ID)
        refuse_writes(client)
        answer = pressed(client, card, "done", note="kept")
        events = store_of(client).student_reports(ESSAY_ID)
    page = main_of(answer.text)
    shown = card_for(page, ESSAY_ID)

    assert answer.status_code == 500, answer.text[:300]
    assert events == []
    assert "update-result" not in page
    assert "Your update: Done" not in shown
    assert f'<p class="problem" role="alert" id="update-problem-{ESSAY_ID}"' in shown
    (form,) = forms_of(shown, WHOLE_FORM)
    assert 'value="done" checked>' in form.html
    assert ">\nkept</textarea>" in form.html


def test_a_card_reported_done_offers_change_and_undo_and_no_button() -> None:
    with browser() as client:
        reported(store_of(client), "done")
        card = card_for(main_of(page_of(client, show=ESSAY_ID)), ESSAY_ID)

    assert quick_buttons(card) == []
    assert 'class="quick"' not in card
    assert ">Change<span" in card
    assert ">Undo last update<span" in card


def test_every_button_names_its_assignment_and_the_page_says_what_done_means_once() -> None:
    with browser() as client:
        page = main_of(page_of(client))
    named = [name for shown, name in control_names(page) if shown in ("Done", "Not yet")]

    assert len(named) == 2 * len(UNREPORTED)
    assert f"Done: {ESSAY_TITLE}, {ESSAY.course}" in named
    assert f"Not yet: {ESSAY_TITLE}, {ESSAY.course}" in named
    assert len(set(named)) == len(named)
    assert page.count(DONE_MEANS) == 1
    assert page.count('value="done" class="primary"') == len(UNREPORTED)
    assert page.count('aria-describedby="done-means"') == len(UNREPORTED)


@pytest.mark.parametrize("essay", [None, "not_yet", "done"])
@pytest.mark.parametrize(
    "params", [{}, {"week": LATER_WEEK}, {"week": LATER_WEEK, "show": ESSAY_ID}]
)
def test_what_done_means_is_said_once_above_every_done_button(
    essay: str | None, params: dict[str, str]
) -> None:
    with browser() as client:
        if essay is not None:
            reported(store_of(client), essay)
        page = main_of(page_of(client, **params))
    buttons = page.count('aria-describedby="done-means"')

    assert ("show" in params) == ('<section class="panel apart">' in page)
    assert buttons > 0
    assert page.count(DONE_MEANS) == 1
    assert page.index(DONE_MEANS) < page.index('aria-describedby="done-means"')


@pytest.mark.parametrize("reading_log", [None, "not_yet", "done"])
def test_work_due_later_has_its_due_date_on_a_line_of_its_own(reading_log: str | None) -> None:
    """In every state of the row, its due date is a line of its own, as a card's is: the date,
    then where it came from, and nothing else on that line."""
    with browser() as client:
        if reading_log is not None:
            reported(store_of(client), reading_log, READING_LOG_ID)
        page = main_of(page_of(client))
    row = card_for(page, READING_LOG_ID)
    due = re.search(r'<p class="due">(.*?)</p>', row, re.S)

    assert due is not None
    line, source = re.subn(r'<span class="source">[^<]*</span>', "", due.group(1))
    assert re.fullmatch(r"Due \w+, \w+ \d+", " ".join(line.split()))
    assert source == 1
    assert '<span class="due">' not in page


# ------------------------------------------------------------------ edit intent


LONGEST: Final = "a" * 200
TOO_LONG: Final = "b" * 201


@pytest.mark.parametrize(
    ("asked", "about"),
    [
        ({"change": LONGEST}, LONGEST),
        ({"change": TOO_LONG}, None),
        ({"change": "assignment-nowhere"}, None),
        ({"change": ""}, None),
        ({"change": ESSAY_ID, "week": LATER_WEEK}, ESSAY_ID),
    ],
)
def test_edit_intent_shows_one_whole_form_for_an_id_of_up_to_two_hundred_characters(
    asked: dict[str, str], about: str | None
) -> None:
    with browser() as client:
        store = store_of(client)
        store.put_on_record(
            [
                due(LONGEST, "Longest id", date(2026, 8, 20)),
                due(TOO_LONG, "Too long", date(2026, 8, 20)),
            ],
            {},
        )
        answer = client.get(HER_PAGE, params=asked, headers=PAGE_HEADERS)
        written = her_reports(store)
    page = main_of(answer.text)

    assert answer.status_code == 200
    assert whole_forms(page) == ([] if about is None else [assignment_anchor(about)])
    assert (about == ESSAY_ID) == ('<section class="panel apart">' in page)
    assert autofocused(page) == []
    assert written == []
    check_the_cards(page)


def test_a_parent_reads_no_form_and_no_button_whatever_the_address_asks(
    tmp_path: pathlib.Path,
) -> None:
    with reading("a parent", tmp_path) as client:
        pages = [
            page_of(client),
            page_of(client, change=ESSAY_ID),
            page_of(client, change=READING_LOG_ID),
            page_of(client, week=LATER_WEEK, change=ESSAY_ID),
            client.post(REPORT, data={"status": "done"}, headers=PAGE_HEADERS).text,
            client.get(DETAILS, params={"change": "1"}, headers=PAGE_HEADERS).text,
        ]
        written = her_reports(store_of(client))

    for page in pages:
        assert "update-fold" not in page
        assert 'class="report"' not in page
        assert 'class="quick"' not in page
        assert quick_buttons(page) == []
        assert 'id="done-means"' not in page
    assert written == []


# ------------------------------------------------------------------ where Change lands


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize(
    ("name", "group"),
    [
        (ESSAY_ID, "update-choice-assignment-canal-essay"),
        (ESCAPED, "update-choice-set%2F2%20it%27s%20%231%3F%20%C3%A9"),
    ],
)
def test_change_lands_on_the_group_of_the_form_it_opens_and_asks_for_no_focus(
    name: str, group: str, reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        store = store_of(client)
        store.put_on_record([due(ESCAPED, "Set two, question one", date(2026, 8, 21))], {})
        reported(store, "done", name)
        card = card_for(page_of(client), name)
        form = re.search(r'<form method="get" action="([^"]+)" class="action">', card)
        assert form is not None
        answer = client.get(form.group(1), params=form_fields(card, form.group(1)))
        page = main_of(after(client, answer).text)
        row = main_of(page_of(client, change=READING_LOG_ID))

    assert form.group(1) == f"/student/due-this-week#{group}"
    assert answer.headers["location"].endswith(f"#{group}")
    assert lands_on(page, form.group(1)) == f'<fieldset class="choice" id="{group}" tabindex="-1">'
    assert "update-fold" not in card_for(page, name)
    assert autofocused(page) == []
    landing = lands_on(row, f"#update-choice-{READING_LOG_ID}")
    assert landing == f'<fieldset class="choice" id="update-choice-{READING_LOG_ID}" tabindex="-1">'
    (whole,) = forms_of(row, WHOLE_FORM)
    assert whole.owner == assignment_anchor(READING_LOG_ID)
    assert landing in whole.html
    assert autofocused(row) == []


def test_the_group_a_change_lands_on_takes_the_arrival_cue() -> None:
    """The choices Change opens are a place to land, marked by a tint and a bar with no
    outline around them, as every place a press lands on her week is."""
    assert declared_for(".update .choice:focus") == [ARRIVAL_CUE]


# ------------------------------------------------------------------ the details


def details_refused(client: TestClient) -> Answer:
    page = client.get(DETAILS, params={"change": "1"}, headers=PAGE_HEADERS).text
    return client.post(REPORT, data={**form_fields(page, REPORT), "note": ""})


def details_saved_elsewhere(client: TestClient) -> Answer:
    page = client.get(DETAILS, params={"change": "1"}, headers=PAGE_HEADERS).text
    reported(store_of(client), "not_yet")
    return client.post(
        REPORT, data={**form_fields(page, REPORT), "status": "done", "note": "Mine."}
    )


DETAILS_RESPONSES: Final[dict[str, Callable[[TestClient], Answer]]] = {
    "arrival": lambda client: client.get(DETAILS, headers=PAGE_HEADERS),
    "Change": lambda client: client.get(DETAILS, params={"change": "1"}, headers=PAGE_HEADERS),
    "a refusal": details_refused,
    "a conflict": details_saved_elsewhere,
}


@pytest.mark.parametrize("reader", ["her", "sign-in off"])
@pytest.mark.parametrize("case", list(DETAILS_RESPONSES))
def test_the_details_keep_the_form_unfolded_and_change_lands_where_it_did(
    case: str, reader: str, tmp_path: pathlib.Path
) -> None:
    with reading(reader, tmp_path) as client:
        answer = DETAILS_RESPONSES[case](client)
        reported(store_of(client), "done")
        saved_details = client.get(DETAILS, headers=PAGE_HEADERS).text

    assert "update-fold" not in answer.text
    assert 'class="report"' in answer.text
    assert f'<form method="get" action="{DETAILS}#update-or-turn-in" class="action">' in (
        saved_details
    )


# ------------------------------------------------------------------ the Update fold


def closed_folds_around(page: str, place: int) -> list[str]:
    """The opening tags of the closed folds that hold a place on the page."""
    held: list[str] = []
    for found in re.finditer(r"<details\b[^>]*>|</details>", page[:place]):
        if found.group(0) == "</details>":
            held.pop()
        else:
            held.append(found.group(0))
    return [tag for tag in held if not is_open(tag)]


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("week", ["ordinary", "crowded", "all finished"])
def test_every_card_has_one_update_fold_closed_on_an_ordinary_visit(
    week: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """On a plain visit each card's Update fold is closed. Its summary reads Update to
    her and with the sign-in off, and Her update to a parent, and its name goes on to the
    assignment's title and class."""
    with reading(reader, tmp_path) as client:
        MADE_UP_WEEKS[week](client)
        page = main_of(page_of(client))

    label = "Her update" if reads_as_parent(reader) else "Update"
    on_record = [*ORDINARY_WEEK_ASSIGNMENTS, *(WEEK_CROWD if week == "crowded" else ())]
    for item in on_record:
        fold = update_fold(card_of(page, item.assignment_id), reader)
        said, name = summary_of(fold)
        assert not is_open(fold), item.title
        assert said == label
        assert name.startswith(label), name
        assert item.title in name, name
        assert item.course in name, name


def report_action(assignment_id: str, press: str = "report") -> str:
    return f"/student/actions/assignments/{assignment_id}/{press}"


def saves(assignment_id: str, status: str | None, note: str = "") -> Callable[[TestClient], Answer]:
    """Her update sent from the card's whole form, as Change opens it."""

    def sent(client: TestClient) -> Answer:
        return save(client, week_card(client, assignment_id), status, note, assignment_id)

    return sent


def undoes(assignment_id: str) -> Callable[[TestClient], Answer]:
    """Undo pressed on a card whose update stands."""

    def undone_there(client: TestClient) -> Answer:
        action = report_action(assignment_id, "undo-report")
        card = card_for(page_of(client), assignment_id)
        return client.post(action, data=form_fields(card, action), headers=PAGE_HEADERS)

    return undone_there


def asks(**params: str) -> Callable[[TestClient], Answer]:
    return lambda client: client.get(HER_PAGE, params=params, headers=PAGE_HEADERS)


def not_yet_then_undone(client: TestClient) -> Answer:
    reported(store_of(client), "not_yet", WEEK_PLAIN)
    return then_shown(undoes(WEEK_PLAIN))(client)


def done_then_undo_pressed(client: TestClient) -> Answer:
    reported(store_of(client), "done", WEEK_PLAIN)
    return undoes(WEEK_PLAIN)(client)


def turn_in_pressed(client: TestClient) -> Answer:
    """I turned it in pressed on the essay's card as a plain visit shows it."""
    card = card_of(page_of(client), WEEK_PLAIN)
    action, sent = pressed_form(card, "hand_in_head")
    return client.post(action, data=sent, headers=PAGE_HEADERS)


def turn_in_undone(client: TestClient) -> Answer:
    """The Undo beside the result of that press, pressed."""
    result = after(client, turn_in_pressed(client))
    action, sent = pressed_form(card_of(result.text, WEEK_PLAIN), "undo_hand_in")
    return client.post(action, data=sent, headers=PAGE_HEADERS)


def included_from_the_card(client: TestClient) -> Answer:
    """Include in today's plan pressed on the card of work due before today, left Not
    yet."""
    reported(store_of(client), "not_yet", WEEK_DUE_BEFORE_TODAY)
    action = report_action(WEEK_DUE_BEFORE_TODAY, "earlier-work")
    card = card_of(page_of(client), WEEK_DUE_BEFORE_TODAY)
    return client.post(action, data=form_fields(card, action), headers=PAGE_HEADERS)


def to_check_followed(client: TestClient) -> Answer:
    """The link above the cards to a finished assignment the school reports missing."""
    reported(store_of(client), "done", WEEK_DUE_BEFORE_TODAY)
    link = re.search(
        r'<p class="confidence disagree to-check" role="status">.*?<a href="([^"]+)"',
        page_of(client),
        re.S,
    )
    assert link is not None
    answer = client.get(link.group(1).replace("&amp;", "&"), headers=PAGE_HEADERS)
    return after(client, answer) if answer.status_code == 303 else answer


# response: (make it, its status, the card it is about, the readers who can make it)
PRESSES: Final = ("her", "sign-in off")
ABOUT: Final[dict[str, tuple[Callable[[TestClient], Answer], int, str, tuple[str, ...]]]] = {
    "a save, Done": (then_shown(saves(WEEK_PLAIN, "done")), 200, WEEK_PLAIN, PRESSES),
    "a save, Not yet": (then_shown(saves(WEEK_PLAIN, "not_yet", "kept")), 200, WEEK_PLAIN, PRESSES),
    "an undo": (not_yet_then_undone, 200, WEEK_PLAIN, PRESSES),
    "Change": (asks(change=WEEK_PLAIN), 200, WEEK_PLAIN, PRESSES),
    "a save refused for no choice": (saves(WEEK_PLAIN, None, "kept"), 422, WEEK_PLAIN, PRESSES),
    "a note refused, typing kept": (saves(WEEK_PLAIN, "done", "x" * 501), 422, WEEK_PLAIN, PRESSES),
    "a turn-in press": (then_shown(turn_in_pressed), 200, WEEK_PLAIN, PRESSES),
    "a turn-in press undone": (then_shown(turn_in_undone), 200, WEEK_PLAIN, PRESSES),
    "earlier work included": (
        then_shown(included_from_the_card),
        200,
        WEEK_DUE_BEFORE_TODAY,
        PRESSES,
    ),
    "a to-check link": (to_check_followed, 200, WEEK_DUE_BEFORE_TODAY, READERS),
    "a link that shows the card": (asks(show=WEEK_PLAIN), 200, WEEK_PLAIN, READERS),
    "Change in finished work": (asks(change=WEEK_DONE), 200, WEEK_DONE, PRESSES),
    "a save in finished work": (
        then_shown(saves(WEEK_DONE, "done", "kept")),
        200,
        WEEK_DONE,
        PRESSES,
    ),
    "an undo in finished work": (then_shown(undoes(WEEK_DONE)), 200, WEEK_DONE, PRESSES),
    "a refusal in finished work": (saves(WEEK_DONE, "done", "x" * 501), 422, WEEK_DONE, PRESSES),
    "a link that shows finished work": (asks(show=WEEK_DONE), 200, WEEK_DONE, READERS),
}
CASES: Final = [(case, reader) for case, made in ABOUT.items() for reader in made[3]]


@pytest.mark.parametrize(("case", "reader"), CASES)
def test_the_fold_of_the_card_a_response_is_about_is_open_and_no_other(
    case: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """A save, an undo, Change, a refusal, a turn-in press and its Undo, the earlier-work
    press made on a card, and a link that shows a card each answer with that card's Update
    fold open and every other card's closed. When the card is in its section's finished
    work, that fold is open too, so the card itself is inside no closed fold."""
    make, status, about, _ = ABOUT[case]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        answer = make(client)

    assert answer.status_code == status, answer.text[:300]
    page = main_of(answer.text)
    opened = {
        item.assignment_id: is_open(update_fold(card_of(page, item.assignment_id), reader))
        for item in ORDINARY_WEEK_ASSIGNMENTS
    }
    assert [name for name, state in opened.items() if state] == [about]
    place = page.index(f'id="{assignment_anchor(about)}"')
    assert closed_folds_around(page, place) == []


LANDINGS: Final = ("a save, Done", "an undo", "a turn-in press", "a save in finished work")


@pytest.mark.parametrize("reader", PRESSES)
@pytest.mark.parametrize("case", LANDINGS)
def test_a_press_from_a_card_lands_on_a_place_inside_no_closed_fold(
    case: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """The address a press is answered with names a place on the page it opens, inside
    the card the press was made on and inside no closed fold."""
    presses = {
        "a save, Done": (saves(WEEK_PLAIN, "done"), WEEK_PLAIN),
        "an undo": (done_then_undo_pressed, WEEK_PLAIN),
        "a turn-in press": (turn_in_pressed, WEEK_PLAIN),
        "a save in finished work": (saves(WEEK_DONE, "done", "kept"), WEEK_DONE),
    }
    press, about = presses[case]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        answer = press(client)
        assert answer.status_code == 303, answer.text[:300]
        address = answer.headers["location"]
        page = client.get(address, headers=PAGE_HEADERS).text

    tag = lands_on(page, address)
    assert tag, address
    assert tag in card_of(page, about)
    assert closed_folds_around(page, page.index(tag)) == []
    update_fold(card_of(page, about), reader)


PER_REQUEST: Final = frozenset(
    {
        "expected_report_id",
        "report_id",
        "made_with",
        "in_place",
        "hand_in_head",
        "undo_hand_in",
    }
)
"""The fields and buttons whose value is made for one page or names a saved row."""


class Controls(HTMLParser):
    """Every form of a piece of a page and every control in it, in the order written: a
    form's method and action; an input's type, name and value; a text area's name; a
    button's type, name, value, ``formaction`` and whether it names its form by id. A
    value made per request is written as a star."""

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=True)
        self.listed: list[tuple[str, ...]] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.listed.append(("form", given.get("method", ""), given.get("action", "")))
        elif tag == "input":
            name = given.get("name", "")
            value = "*" if name in PER_REQUEST else given.get("value", "")
            self.listed.append(("input", given.get("type", "text"), name, value))
        elif tag == "textarea":
            self.listed.append(("textarea", given.get("name", "")))
        elif tag == "button":
            name = given.get("name", "")
            self.listed.append(
                (
                    "button",
                    given.get("type", "submit"),
                    name,
                    "*" if name in PER_REQUEST else given.get("value", ""),
                    given.get("formaction", ""),
                    "by id" if "form" in given else "inside",
                )
            )


def as_it_stands(client: TestClient) -> str:
    return page_of(client)


def essay_not_yet(client: TestClient) -> str:
    reported(store_of(client), "not_yet", WEEK_PLAIN)
    return page_of(client)


def essay_done(client: TestClient) -> str:
    reported(store_of(client), "done", WEEK_PLAIN)
    return page_of(client)


def essay_being_changed(client: TestClient) -> str:
    return page_of(client, change=WEEK_PLAIN)


def earlier_left_not_yet(client: TestClient) -> str:
    reported(store_of(client), "not_yet", WEEK_DUE_BEFORE_TODAY)
    return page_of(client)


Listed = list[tuple[str, ...]]
WEEK_FIELDS: Final[Listed] = [
    ("input", "hidden", "week", FIXTURE_WEEK),
    ("input", "hidden", "in_place", "*"),
]
PLAIN_BUTTON: Final = ("button", "submit", "", "", "", "inside")
HEAD: Final = ("input", "hidden", "expected_report_id", "*")


def turn_in_by_id(name: str) -> tuple[str, ...]:
    """I turned it in as a button of the update form, posting to the turn-in route."""
    return ("button", "submit", "hand_in_head", "*", report_action(name, "turned-in"), "by id")


def done_and_not_yet(name: str) -> Listed:
    """A card with no update: one form with Done and Not yet, and I turned it in."""
    return [
        ("form", "post", report_action(name)),
        ("textarea", "note"),
        HEAD,
        *WEEK_FIELDS,
        ("button", "submit", "status", "done", "", "inside"),
        ("button", "submit", "status", "not_yet", "", "inside"),
        turn_in_by_id(name),
    ]


def done_alone(name: str) -> Listed:
    """Done on a card left Not yet, which keeps her note."""
    return [
        ("form", "post", report_action(name)),
        ("input", "hidden", "note", ""),
        HEAD,
        *WEEK_FIELDS,
        ("button", "submit", "status", "done", "", "inside"),
    ]


def change_undo_and_turn_in(name: str) -> Listed:
    """A card with an update: Change, Undo, and I turned it in, each a form of its own."""
    return [
        ("form", "get", f"/student/due-this-week#update-choice-{name}"),
        ("input", "hidden", "week", FIXTURE_WEEK),
        ("input", "hidden", "change", name),
        ("input", "hidden", "in_place", "*"),
        PLAIN_BUTTON,
        ("form", "post", report_action(name, "undo-report")),
        ("input", "hidden", "report_id", "*"),
        *WEEK_FIELDS,
        PLAIN_BUTTON,
        ("form", "post", report_action(name, "turned-in")),
        *WEEK_FIELDS,
        ("button", "submit", "hand_in_head", "*", "", "inside"),
    ]


WHOLE_FORM_LISTED: Final[Listed] = [
    ("form", "post", report_action(WEEK_PLAIN)),
    ("input", "radio", "status", "done"),
    ("input", "radio", "status", "not_yet"),
    ("textarea", "note"),
    HEAD,
    *WEEK_FIELDS,
    PLAIN_BUTTON,
    turn_in_by_id(WEEK_PLAIN),
]
INCLUDE_EARLIER: Final[Listed] = [
    ("form", "post", report_action(WEEK_DUE_BEFORE_TODAY, "earlier-work")),
    ("input", "hidden", "choice", "include"),
    ("input", "hidden", "made_with", "*"),
    ("input", "hidden", "week", ""),
    ("input", "hidden", "place", "card"),
    ("input", "hidden", "in_place", "*"),
    PLAIN_BUTTON,
]

# state: (make the page, the card, the forms and controls the card has in that state)
FORMS: Final[dict[str, tuple[Callable[[TestClient], str], str, Listed]]] = {
    "no update": (as_it_stands, WEEK_PLAIN, done_and_not_yet(WEEK_PLAIN)),
    "Not yet": (
        essay_not_yet,
        WEEK_PLAIN,
        [*done_alone(WEEK_PLAIN), *change_undo_and_turn_in(WEEK_PLAIN)],
    ),
    "Done": (essay_done, WEEK_PLAIN, change_undo_and_turn_in(WEEK_PLAIN)),
    "the whole form": (essay_being_changed, WEEK_PLAIN, WHOLE_FORM_LISTED),
    "due before today, Not yet": (
        earlier_left_not_yet,
        WEEK_DUE_BEFORE_TODAY,
        [
            *INCLUDE_EARLIER,
            *done_alone(WEEK_DUE_BEFORE_TODAY),
            *change_undo_and_turn_in(WEEK_DUE_BEFORE_TODAY),
        ],
    ),
    "given out for later": (as_it_stands, WEEK_DUE_LATER, done_and_not_yet(WEEK_DUE_LATER)),
}


@pytest.mark.parametrize("reader", PRESSES)
@pytest.mark.parametrize("state", list(FORMS))
def test_a_cards_forms_and_controls_are_the_listed_ones(
    state: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """Each form of a card, its method and action, every field with its value, and every
    button with where it posts, are the listed ones, in the listed order, whatever holds
    them on the card. Values made per request are left out."""
    make, name, expected = FORMS[state]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        card = card_of(main_of(make(client)), name)

    assert Controls(card).listed == expected


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.parametrize("state", list(FORMS))
def test_every_form_and_button_of_a_card_is_inside_its_update_fold(
    state: str, reader: str, tmp_path: pathlib.Path
) -> None:
    """Her work and Turning it in are inside Update with every form and button the card
    has, and a parent's card has none."""
    make, name, _ = FORMS[state]
    with reading(reader, tmp_path) as client:
        ordinary_week(client)
        card = card_of(main_of(make(client)), name)

    fold = update_fold(card, reader)
    outside = card.replace(fold, "", 1)
    assert Controls(outside).listed == []
    held = [words(found) for found in re.findall(r"<h\d\b[^>]*>(.*?)</h\d>", fold, re.S)]
    assert held[:1] == ["Her work" if reads_as_parent(reader) else "Your work"], held
    assert "Turning it in" in held
    if reads_as_parent(reader):
        assert Controls(card).listed == []
