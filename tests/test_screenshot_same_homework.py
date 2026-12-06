# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The same-homework question on the screenshot review, through the routes with the stand-in
reader and made-up words only.

A teacher's note whose class and words a saved assignment keeps under another school day asks
"Is this the same homework?" with nothing chosen, whatever the two titles and due dates. Same
leaves the saved assignment exactly as it stands and counts it as already up to date; New adds
one assignment, and the same Save sent again adds nothing. A note left unanswered keeps its tick
and waits while other ready cards save. New work chosen before a saved assignment with the
note's words appeared is asked again.

Every case is set up by the page: a saved assignment exists because an earlier review's presses
saved it, a destination is chosen with the page's own radio value, a kept answer is a Keep these
answers press, and each post sends the parsed page's own hidden fields.
"""

import html
import json
import pathlib
import re
import sqlite3
from typing import Final

import pytest
from fastapi.testclient import TestClient

from blossom.routes import imports
from blossom.stores.project_state import Assignment
from tests import import_review_cases
from tests.import_review_cases import raw_post, saved_with_corrections
from tests.support import (
    PAGE_HEADERS,
    RED,
    Answer,
    box_subject,
    fields_named,
    followed,
    here,
    homework_answer,
    homework_card,
    note_card,
    open_settings,
    opened_for_typing,
    read_review,
    review_form,
    says,
    state_of,
    units_on,
)

LONG: Final = "Essay due November 20. Write about your favorite book."
"""Two sentences: the note sets no due date."""
SHORT: Final = "Essay due November 20."
"""One sentence: the note is read due November 20."""
FIRST_WEEK: Final = "Monday 11/9/2026"
LATER_WEEK: Final = "Monday 11/16/2026"
SAME_LEGEND: Final = "Is this the same homework?"
SAME_LINE: Final = "This note leaves the saved assignment unchanged."
ANSWER_FIRST: Final = "Answer first: whether this is the same homework."
REVIEW_TABLES: Final = frozenset(
    {"grade_acceptances", "import_drafts", "import_draft_images", "import_draft_answers"}
)
"""The tables a review's own presses write: its receipt, the draft, its images, its answers."""
UNIT_TICK: Final = re.compile(r'<input type="checkbox" name="unit" value="[^"]*"( checked)?>')
DESTINATION_RADIO: Final = re.compile(
    r'<input type="radio" name="(answer:destination:[^"]+)" value="([^"]*)"( checked)?[^>]*>'
    r" <span>(.*?)</span></label>",
    re.S,
)


# ------------------------------------------------------------------ the page's presses


def page_post(
    page: str,
    press: str,
    *,
    choose: dict[str, str] | None = None,
    tick: list[str] | None = None,
    typed: dict[str, str] | None = None,
) -> import_review_cases.Post:
    """The review form's fields as a browser sends them (``import_review_cases.page_post``)."""
    return import_review_cases.page_post(page, press, choose=choose, tick=tick or [], typed=typed)


def send(browser: TestClient, draft_id: str, fields: import_review_cases.Fields) -> Answer:
    """The post sent to the review exactly as given (``import_review_cases.send``)."""
    return import_review_cases.send(browser, draft_id, fields)


def loaded(browser: TestClient, draft_id: str) -> str:
    """The review as a page load draws it."""
    return browser.get(f"/parent/imports/{draft_id}").text


def answered(browser: TestClient, draft_id: str, page: str) -> str:
    """The review with her name answered by the page's own choice and a Keep these answers
    press, where it asks."""
    names = fields_named(review_form(page), "answer:name:")
    if not names:
        return page
    choose = {f"answer:name:{name}": "hers" for name in names}
    kept = send(browser, draft_id, page_post(page, "keep", choose=choose, tick=units_on(page)))
    assert kept.status_code in (200, 303), kept.text
    return loaded(browser, draft_id)


def destinations_drawn(page: str) -> list[tuple[str, str, bool, str]]:
    """Each destination the review form offers: its field, its value, whether it starts chosen,
    and its words, single-spaced."""
    return [
        (
            html.unescape(name),
            html.unescape(value),
            bool(checked),
            " ".join(html.unescape(re.sub(r"<[^>]+>", " ", words)).split()),
        )
        for name, value, checked, words in DESTINATION_RADIO.findall(review_form(page))
    ]


def actions_of(page: str) -> list[str]:
    """The press each main action button of the review form sends, in page order."""
    found = re.findall(
        r'<button type="submit" class="primary" name="press" value="([^"]+)"', review_form(page)
    )
    return [html.unescape(press) for press in found]


def note_under(day: str, words: str) -> dict[str, object]:
    """An English 8 teacher's note alone under one day heading."""
    heading = {"text": day, "y": 150, "uncertain": None}
    return homework_answer(headings=[heading], cards=[note_card("English 8", words, 200)])


def note_and_math(day: str, words: str) -> dict[str, object]:
    """The English 8 note beside a ready Math 8 card under one day heading."""
    heading = {"text": day, "y": 150, "uncertain": None}
    math = homework_card(
        course="Math 8",
        title="Worksheet",
        instruction="Do page 4.",
        footer="Due (11/18/2026)",
        y_top=320,
        y_bottom=400,
    )
    return homework_answer(headings=[heading], cards=[note_card("English 8", words, 200), math])


def week_saved(
    browser: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    words: str,
    typed: dict[str, str] | None = None,
) -> None:
    """The first week's note saved by a real review: read, ticked, the typing made on the card
    where given, and Save."""
    draft_id, page = read_review(browser, monkeypatch, (RED, note_under(FIRST_WEEK, words)))
    page = answered(browser, draft_id, page)
    if typed:
        boxes = {f"correct:{box_subject(page, box)}": value for box, value in typed.items()}
        page = opened_for_typing(browser, draft_id, page, boxes)
        sent = page_post(page, "save", typed=boxes, tick=units_on(page))
        saved = followed(browser, saved_with_corrections(browser, draft_id, sent))
    else:
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)


def later_week(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, answer: dict[str, object]
) -> tuple[str, str]:
    """The later week's screenshot read, her name answered: the review's id and its page."""
    draft_id, page = read_review(browser, monkeypatch, (RED, answer))
    return draft_id, answered(browser, draft_id, page)


def note_choices(page: str) -> list[tuple[str, str, bool, str]]:
    """The note card's destinations: those whose words name the Essay."""
    return [drawn for drawn in destinations_drawn(page) if "Essay" in drawn[3] and drawn[1]]


def same_choice(page: str) -> dict[str, str]:
    """The note's Same radio as the page draws it, by field."""
    return {
        field: value
        for field, value, _, _ in note_choices(page)
        if json.loads(value).get("same") is True
    }


def new_choice(page: str) -> dict[str, str]:
    """The note's "A new Essay (1)" radio as the page draws it, by field."""
    return {
        field: value
        for field, value, _, words in note_choices(page)
        if words.startswith("A new Essay (1)")
    }


def note_field(page: str) -> str:
    [field] = sorted({field for field, _, _, _ in note_choices(page)})
    return field


def note_tick(page: str) -> list[str]:
    """Whether each group's tick starts selected, in page order."""
    return UNIT_TICK.findall(review_form(page))


# ------------------------------------------------------------------ the store, read only


def dump(tmp_path: pathlib.Path) -> dict[str, list[str]]:
    """Every table of the store, each row as text, sorted."""
    con = sqlite3.connect(f"file:{tmp_path / 'blossom.sqlite3'}?mode=ro", uri=True)
    try:
        names = [
            name
            for (name,) in con.execute(
                "select name from sqlite_master where type='table' order by name"
            )
        ]
        return {
            name: sorted(
                repr(row)
                for row in con.execute(f'SELECT * FROM "{name}"').fetchall()  # noqa: S608
            )
            for name in names
        }
    finally:
        con.close()


def tables_changed(before: dict[str, list[str]], after: dict[str, list[str]]) -> set[str]:
    return {name for name in set(before) | set(after) if before.get(name) != after.get(name)}


def of_class(browser: TestClient, course: str) -> list[Assignment]:
    record = state_of(browser).project_state
    return sorted(
        (a for a in record.all_assignments() if a.course == course),
        key=lambda a: a.assignment_id,
    )


def details(browser: TestClient, assignment_id: str) -> str:
    """The assignment's own page."""
    page = browser.get(f"/student/assignments/{assignment_id}", headers=PAGE_HEADERS)
    assert page.status_code == 200, page.text
    return page.text


def due_said(item: Assignment) -> str:
    if item.due_date is None:
        return "Due date not recorded"
    return f"{item.due_date:%B} {item.due_date.day}, {item.due_date.year}"


# ------------------------------------------------------------------ the two distinguishing cases


SHAPES: Final = {
    "saved_undated_note_says_november_20": (SHORT, {"due": ""}),
    "saved_due_november_20_note_gives_none": (LONG, {"due": "2026-11-20"}),
    "title_and_deadline_both_match": (SHORT, None),
}


@pytest.mark.parametrize("shape", list(SHAPES))
def test_same_leaves_every_saved_field_even_when_the_note_gives_another_date(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """The later week's note with the saved Essay's class and words asks "Is this the same
    homework?", the saved Essay and new work offered with neither chosen and no Save offered,
    whatever the two due dates. Same, then Review changes, says the note leaves the saved
    assignment unchanged; Save counts it as already up to date and writes only the review's own
    tables, and the Essay's own page and fields read as before."""
    words, typed = SHAPES[shape]
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, words, typed)
        [essay] = of_class(browser, "English 8")
        page_before = details(browser, essay.assignment_id)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, words))
        first = page
        same = same_choice(page)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=same, tick=units_on(page))),
        )
        reviewed = page
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = dump(tmp_path)
        [kept] = of_class(browser, "English 8")
        page_after = details(browser, essay.assignment_id)

    assert SAME_LEGEND in html.unescape(review_form(first))
    assert [(words.split(",")[0], chosen) for _, _, chosen, words in note_choices(first)] == [
        ("Essay", False),
        ("A new Essay (1)", False),
    ]
    assert list(same.values()) == [
        json.dumps({"existing": essay.assignment_id, "same": True}, separators=(",", ":"))
    ]
    assert actions_of(first) == ["review"]
    assert SAME_LINE in import_review_cases.page_text(reviewed)
    assert says(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert tables_changed(before, after) <= REVIEW_TABLES
    assert kept == essay
    assert f"<h1>{html.escape(essay.title)}</h1>" in page_after
    assert due_said(essay) in page_after
    assert page_after == page_before


def test_a_saved_essay_appearing_after_new_was_kept_asks_again_while_math_saves_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New work chosen for the note and kept by a Keep these answers press before any Essay is
    saved; another review then saves the Essay. Reopened, the note asks again with nothing
    chosen; Save with the note ticked saves the ready Math card once and nothing for the note,
    which keeps its tick and says what to answer first. The same Save sent again adds nothing."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        new = new_choice(page)
        kept = send(browser, draft_id, page_post(page, "keep", choose=new, tick=units_on(page)))
        assert kept.status_code in (200, 303), kept.text
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        reopened = loaded(browser, draft_id)
        sent = page_post(reopened, "save", tick=units_on(reopened))
        saved = followed(browser, send(browser, draft_id, sent))
        after_first = of_class(browser, "Math 8"), of_class(browser, "English 8")
        again = loaded(browser, draft_id)
        resent = send(browser, draft_id, sent)
        maths, essays = of_class(browser, "Math 8"), of_class(browser, "English 8")

    assert len(new) == 1
    assert SAME_LEGEND in html.unescape(review_form(reopened))
    assert [chosen for _, _, chosen, _ in note_choices(reopened)] == [False, False]
    assert says(saved, ANSWER_FIRST), import_review_cases.page_text(saved)
    assert says(saved, imports.counted(1, 0, 0, 1)), import_review_cases.page_text(saved)
    assert [len(found) for found in after_first] == [1, 1]
    assert note_tick(again) == [" checked"]
    assert [chosen for _, _, chosen, _ in note_choices(again)] == [False, False]
    assert resent.status_code in (200, 303, 409)
    assert len(maths) == 1
    assert essays == [essay]


def test_a_note_left_unanswered_keeps_its_tick_while_the_math_card_saves(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the Essay saved first, the later week's note is offered its tick unselected; ticked
    beside the ready Math card and saved with the question open, Math saves, the Essay is
    neither added nor changed, the note keeps its tick and the page says what to answer
    first."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        again = loaded(browser, draft_id)
        maths, essays = of_class(browser, "Math 8"), of_class(browser, "English 8")

    assert [chosen for _, _, chosen, _ in note_choices(page)] == [False, False]
    assert note_tick(page) == [" checked", ""] or note_tick(page) == ["", " checked"]
    assert says(saved, ANSWER_FIRST), import_review_cases.page_text(saved)
    assert len(maths) == 1
    assert essays == [essay]
    assert note_tick(again) == [" checked"]
    assert [chosen for _, _, chosen, _ in note_choices(again)] == [False, False]


def test_new_adds_one_essay_and_the_same_save_sent_again_adds_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "A new Essay (1)" chosen with the page's radio, Review changes, then Save: two Essays.
    The same Save sent again: still two."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        new = new_choice(page)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
        )
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        first = len(of_class(browser, "English 8"))
        send(browser, draft_id, sent)
        second = len(of_class(browser, "English 8"))

    assert len(new) == 1
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)
    assert (first, second) == (2, 2)


def test_an_unmarked_choice_of_the_earlier_essay_is_not_accepted(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one hand-made post here, made on purpose: the saved Essay's id sent for the note
    without the Same mark, which no page draws for it. Review changes comes back with nothing
    chosen, and a Save sent the same way writes nothing."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        unmarked = json.dumps({"existing": essay.assignment_id}, separators=(",", ":"))
        before = dump(tmp_path)
        review = raw_post(page_post(page, "review", tick=units_on(page)), added=[(field, unmarked)])
        returned = followed(browser, send(browser, draft_id, review))
        save = raw_post(page_post(page, "save", tick=units_on(page)), added=[(field, unmarked)])
        followed(browser, send(browser, draft_id, save))
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")

    assert [chosen for _, _, chosen, _ in note_choices(returned)] == [False, False]
    assert tables_changed(before, after) <= REVIEW_TABLES
    assert essays == [essay]
