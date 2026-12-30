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
from datetime import date
from typing import Final

import pytest
from fastapi.testclient import TestClient

from blossom import screenshot_page, screenshot_save
from blossom.intake import Kept, Reading, keep
from blossom.routes import imports
from blossom.screenshot_review import field_most
from blossom.screenshot_save import SaveHooks, _Changed, _write, review_state
from blossom.stores.project_state import Assignment, ProjectStateStore
from tests import import_review_cases
from tests.import_review_cases import raw_post, saved_with_corrections
from tests.support import (
    BLUE,
    OBSERVED_AT,
    PAGE_HEADERS,
    RED,
    Answer,
    box_subject,
    fields_named,
    followed,
    here,
    homework_answer,
    homework_card,
    homework_from_a_note,
    note_card,
    open_settings,
    opened_for_typing,
    outside,
    press_outside,
    read_review,
    review_form,
    says,
    state_of,
    stored_answers,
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
ANSWER_WHICH: Final = "Answer first: which homework this is."
"""What a note ticked and saved with the question open says when it lists several."""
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


def says_whole(page: str, text: str) -> bool:
    """Whether a paragraph or heading of the page reads exactly these words and nothing more,
    single-spaced: a save's count sentence, so that anything said after it fails."""
    return any(
        " ".join(html.unescape(re.sub(r"<[^>]+>", " ", inner)).split()) == text
        for _, inner in re.findall(r"<(p|h2)\b[^>]*>(.*?)</\1>", page, re.S)
    )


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


# ------------------------------------------------------------------ Same keeps, New adds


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
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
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
    assert resent.status_code == 200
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
    # The note's tick first and unselected, then the ready Math card's, selected.
    assert note_tick(page) == ["", " checked"]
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


# ------------------------------------------------------------------ the card's own controls

THIRD_WEEK: Final = "Monday 11/23/2026"
TYPE_LEGEND: Final = "Homework or task?"
ARTICLE: Final = re.compile(r'<article class="assignment".*?</article>', re.S)
TAG: Final = re.compile(r"<(input|textarea|select)\b[^>]*>", re.S)


def article_of(page: str, field: str) -> str:
    """The group of the review form holding this field, as the page draws it."""
    found: list[str] = [
        text
        for text in ARTICLE.findall(review_form(page))
        if f'name="{field}"' in html.unescape(text)
    ]
    [part] = found
    return part


def attribute_of(tag: str, name: str) -> str | None:
    """An attribute's value, unescaped."""
    found = re.search(rf'\b{name}="([^"]*)"', tag)
    return None if found is None else html.unescape(found.group(1))


def visible_controls(part: str) -> list[tuple[str, str]]:
    """Each control of a part of the page a parent can see and change: its tag or input type,
    and its field."""
    out = []
    for found in TAG.finditer(part):
        tag = found.group(0)
        kind = found.group(1) if found.group(1) != "input" else attribute_of(tag, "type") or "text"
        if kind != "hidden":
            out.append((kind, attribute_of(tag, "name") or ""))
    return out


def hidden_values(part: str, prefix: str) -> dict[str, str]:
    """The hidden fields of a part of the page whose names start with this, by name."""
    return {
        attribute_of(tag, "name") or "": attribute_of(tag, "value") or ""
        for tag in re.findall(r'<input type="hidden"[^>]*>', part)
        if (attribute_of(tag, "name") or "").startswith(prefix)
    }


def shown_values(part: str, prefix: str) -> dict[str, str]:
    """The boxes a parent can type in, of a part of the page, whose names start with this."""
    return {
        attribute_of(tag, "name") or "": attribute_of(tag, "value") or ""
        for tag in re.findall(r"<input [^>]*>", part)
        if attribute_of(tag, "type") not in ("hidden", "radio", "checkbox")
        and (attribute_of(tag, "name") or "").startswith(prefix)
    }


def note_new(page: str, field: str, slot: int = 1) -> dict[str, str]:
    """The radio of new work in this slot the page draws for the note's field."""
    return {
        name: value
        for name, value, _, _ in destinations_drawn(page)
        if name == field and value and json.loads(value).get("new") == slot
    }


def chosen_value(page: str, field: str) -> str | None:
    found = [
        value for name, value, chosen, _ in destinations_drawn(page) if name == field and chosen
    ]
    return found[0] if found else None


def unit_in(part: str) -> list[str]:
    return units_on(part)


def typed_on(part: str, values: dict[str, str]) -> dict[str, str]:
    """The note card's boxes for these fields (``title``, ``due``) by their posted names."""
    boxes = {
        json.loads(name.removeprefix("correct:"))[1]: name
        for name in (html.unescape(n) for n in re.findall(r'name="(correct:[^"]+)"', part))
    }
    return {boxes[field]: value for field, value in values.items()}


def test_with_same_standing_the_note_hides_its_type_and_boxes_and_carries_what_was_typed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A title and a due date typed on the note's card, then the saved Essay chosen with the
    page's radio and Review changes: the card shows its destination choices and the line that the
    note leaves the saved assignment unchanged, with no Type question, no box to type in and no
    Correct what was read, and the typed values travel as hidden fields of the same names. New,
    then Review changes, shows the Type question again and the card as any card after Review
    changes: what was typed, with its Correct what was read. Same again and a Save of the
    note writes nothing but the review's own tables. The Math card keeps its own controls on
    every page."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        field = note_field(page)
        math_field = next(
            name for name, _, _, words in destinations_drawn(page) if "Worksheet" in words
        )
        boxes = typed_on(article_of(page, field), {"title": "Book essay", "due": "2026-11-25"})
        page = opened_for_typing(browser, draft_id, page, boxes)
        same = same_choice(page)
        same_page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose=same, typed=boxes, tick=units_on(page)),
            ),
        )
        new = note_new(same_page, field)
        new_page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(same_page, "review", choose=new, tick=units_on(same_page)),
            ),
        )
        again = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(new_page, "review", choose=same, tick=units_on(new_page)),
            ),
        )
        note_unit = unit_in(article_of(again, field))
        before = dump(tmp_path)
        saved = followed(browser, send(browser, draft_id, page_post(again, "save", tick=note_unit)))
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")

    for shown in (same_page, again):
        part = article_of(shown, field)
        assert chosen_value(shown, field) == next(iter(same.values()))
        assert [
            (json.loads(value).get("same") is True, chosen)
            for name, value, chosen, _ in destinations_drawn(shown)
            if name == field and value
        ] == [(True, True), (False, False)]
        assert "Find under another name" in part
        assert SAME_LINE in part
        assert TYPE_LEGEND not in part
        assert {kind for kind, _ in visible_controls(part)} <= {"radio", "checkbox"}
        assert {name for kind, name in visible_controls(part) if kind == "radio"} == {field}
        carried = hidden_values(part, "correct:")
        assert {name: carried.get(name) for name in boxes} == boxes
        assert re.search(r'name="press" value="correct:[^"]+"', part) is None
    part = article_of(new_page, field)
    assert chosen_value(new_page, field) == next(iter(new.values()))
    assert TYPE_LEGEND in part
    assert SAME_LINE not in part
    assert {name: hidden_values(part, "correct:").get(name) for name in boxes} == boxes
    assert '<span class="authored-text">Book essay</span>' in part
    assert re.search(r'name="press" value="correct:[^"]+"', part) is not None
    assert any(name.startswith("answer:kind:") for _, name in visible_controls(part))
    for shown in (page, same_page, new_page, again):
        math = article_of(shown, math_field)
        assert TYPE_LEGEND in math
        assert any(name.startswith("answer:kind:") for _, name in visible_controls(math))
    # Only the note was ticked for this Save, so the Math card still needs checking.
    assert says_whole(saved, imports.counted(0, 0, 1, 1)), import_review_cases.page_text(saved)
    # The typed values are the review's own progress, kept beside its draft; no homework table.
    assert tables_changed(before, after) <= REVIEW_TABLES | {"import_draft_progress"}
    assert essays == [essay]


def test_new_stays_chosen_after_a_due_date_typed_on_the_card(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "A new Essay (1)" chosen with the page's radio, then another due date typed on the note's
    card and Review changes: New is still chosen and Save is offered. Save: two Essays, the new
    one due on the typed date."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        new = note_new(page, field)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
        )
        boxes = typed_on(article_of(page, field), {"due": "2026-11-27"})
        page = opened_for_typing(browser, draft_id, page, boxes)
        reviewed = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", typed=boxes, tick=units_on(page))),
        )
        saved = followed(
            browser, send(browser, draft_id, page_post(reviewed, "save", tick=units_on(reviewed)))
        )
        essays = of_class(browser, "English 8")

    assert chosen_value(reviewed, field) == next(iter(new.values()))
    assert "save" in actions_of(reviewed)
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)
    assert len(essays) == 2
    [added] = [item for item in essays if item.assignment_id != essay.assignment_id]
    assert str(added.due_date) == "2026-11-27"
    assert essay in essays


def test_use_this_change_that_moves_the_note_to_new_work_stands_and_saves(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Essay and a Reading log of the same class and due date saved first. The later week's
    note sent to the Reading log by "Find under another name": the review refuses it as a copy
    of the Essay's words and offers to move it to new work. That offer's own button: the page it
    returns has the offered new work chosen and Save offered, and Save writes the one new
    assignment it said."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        heading = {"text": FIRST_WEEK, "y": 150, "uncertain": None}
        log = homework_card(
            course="English 8",
            title="Reading log",
            instruction="Read for twenty minutes.",
            footer="Due (11/20/2026)",
            y_top=200,
            y_bottom=280,
        )
        log_id, log_page = later_week(
            browser, monkeypatch, homework_answer(headings=[heading], cards=[log])
        )
        send(browser, log_id, page_post(log_page, "save", tick=units_on(log_page)))
        [essay] = [a for a in of_class(browser, "English 8") if a.title == "Essay"]
        [reading] = [a for a in of_class(browser, "English 8") if a.title == "Reading log"]
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        [find_id] = re.findall(r'form="(find-[0-9]+)"', article_of(page, field))
        finding = followed(browser, press_outside(browser, page, find_id))
        search = re.search(r'<form method="post" action="([^"]+/find)">(.*?)</form>', finding, re.S)
        assert search is not None, finding[:400]
        typed = import_review_cases.RawPost(
            [
                *(
                    (name, value)
                    for name, value in import_review_cases.small_form_fields(search.group(2))
                    if name != "words"
                ),
                ("words", "Reading"),
            ]
        )
        found = browser.post(
            search.group(1),
            content=import_review_cases.as_a_browser_sends(typed),
            headers={"content-type": "application/x-www-form-urlencoded"},
        ).text
        choices = [
            form
            for form in re.findall(
                r'<form method="post" action="[^"]+/review" class="choice">.*?</form>', found, re.S
            )
            if reading.assignment_id in html.unescape(form)
        ]
        assert choices, import_review_cases.page_text(found)
        choice = choices[0]
        refused = followed(
            browser,
            browser.post(
                f"/parent/imports/{draft_id}/review",
                content=import_review_cases.as_a_browser_sends(
                    import_review_cases.small_form_fields(choice)
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
            ),
        )
        offer_ids = re.findall(
            r'<form method="post" action="[^"]+/review" id="(offer-[^"]+)">', refused
        )
        moves = {}
        for offer_id in offer_ids:
            _, offered = outside(refused, offer_id)
            values = [json.loads(value) for name, value in offered if name == field]
            if values and "new" in values[0]:
                moves[offer_id] = values[0]
        assert moves, import_review_cases.page_text(refused)
        offer_id, offered_value = next(iter(moves.items()))
        returned = followed(browser, press_outside(browser, refused, offer_id))
        chosen = chosen_value(returned, field)
        saved = followed(
            browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned)))
        )
        essays = of_class(browser, "English 8")

    assert offered_value == {"new": 1, "beside": [essay.assignment_id]}
    assert chosen is not None
    assert json.loads(chosen) == offered_value
    assert "save" in actions_of(returned)
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)
    assert len(essays) == 3
    assert essay in essays
    assert reading in essays


def test_same_on_an_essay_saved_under_another_title_records_no_rename(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Week 1's note saved under "Book essay" typed on its card. The later week's note: Same on
    it, then Save, changes no table but the review's own. A later Essay card of that class with
    other words starts as new work with Save offered."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT, {"title": "Book essay"})
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        same = same_choice_of(page, essay.assignment_id)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=same, tick=units_on(page))),
        )
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = dump(tmp_path)
        heading = {"text": "Monday 11/30/2026", "y": 150, "uncertain": None}
        other = homework_card(
            course="English 8",
            title="Essay",
            instruction="Write about a trip you took.",
            footer="Due (12/4/2026)",
            y_top=200,
            y_bottom=280,
        )
        _, later = later_week(
            browser, monkeypatch, homework_answer(headings=[heading], cards=[other])
        )
        essays = of_class(browser, "English 8")

    assert essay.title == "Book essay"
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert tables_changed(before, after) <= REVIEW_TABLES
    assert essays == [essay]
    drawn = destinations_drawn(later)
    assert [json.loads(value) for _, value, chosen, _ in drawn if chosen] == [{"new": 1}]
    assert "save" in actions_of(later)


def same_choice_of(page: str, assignment_id: str) -> dict[str, str]:
    """The Same radio the page draws for this saved assignment, by field."""
    return {
        name: value
        for name, value, _, _ in destinations_drawn(page)
        if value and json.loads(value) == {"existing": assignment_id, "same": True}
    }


def test_two_saved_assignments_with_the_note_s_words_ask_which_homework_this_is(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note saved in its first week, then saved again as new work in the next. A third
    week's note asks "Which homework is this?" with both listed and nothing chosen. Same on one
    leaves both as saved; in a fresh read of that week, New adds a third."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        new = note_new(page, note_field(page))
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
        )
        send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        two = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(THIRD_WEEK, SHORT))
        first = page
        same = same_choice_of(page, two[0].assignment_id)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=same, tick=units_on(page))),
        )
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = dump(tmp_path)
        still = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(THIRD_WEEK, SHORT))
        new = note_new(page, note_field(page))
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
        )
        added = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        three = of_class(browser, "English 8")

    assert len(two) == 2
    assert "Which homework is this?" in html.unescape(review_form(first))
    listed = [
        json.loads(value)
        for _, value, chosen, _ in note_choices(first)
        if "existing" in json.loads(value)
    ]
    assert sorted(item["existing"] for item in listed) == [a.assignment_id for a in two]
    assert all(item.get("same") is True for item in listed)
    assert not any(chosen for _, _, chosen, _ in note_choices(first))
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert tables_changed(before, after) <= REVIEW_TABLES
    assert still == two
    assert says(added, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(added)
    assert len(three) == 3
    assert all(item in three for item in two)


def test_new_work_kept_before_the_essay_was_listed_is_asked_once_then_saves_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New work for the note kept by a Keep these answers press while no saved assignment had
    the note's words, so the kept value is the plain ``{"new": 1}``. That press is the review's
    first, her name answered in it: the review's stored answers hold no destination for the
    note before it and that value right after it. The page preselects new work here, so a
    reload shows it chosen whether or not Keep stored it. The Essay is then saved by another
    review. Reopened, the note asks with nothing chosen; Save with the note ticked writes
    nothing for it. "A new Essay (1)" chosen with the page's radio, Review changes and Save add
    it once; the same Save sent again adds nothing."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = read_review(browser, monkeypatch, (RED, note_under(LATER_WEEK, SHORT)))
        kept_value = note_new(page, note_field(page))
        piece = note_field(page).removeprefix("answer:destination:")
        names = fields_named(review_form(page), "answer:name:")
        stored_before_keep = stored_answers(browser, draft_id).get(("destination", piece))
        kept = send(
            browser,
            draft_id,
            page_post(
                page,
                "keep",
                choose={**{f"answer:name:{name}": "hers" for name in names}, **kept_value},
                tick=units_on(page),
            ),
        )
        assert kept.status_code in (200, 303), kept.text
        stored_after_keep = stored_answers(browser, draft_id).get(("destination", piece))
        reloaded = loaded(browser, draft_id)
        assert chosen_value(reloaded, note_field(reloaded)) == next(iter(kept_value.values()))
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        reopened = loaded(browser, draft_id)
        before = dump(tmp_path)
        held = followed(
            browser, send(browser, draft_id, page_post(reopened, "save", tick=units_on(reopened)))
        )
        after = dump(tmp_path)
        page = loaded(browser, draft_id)
        new = note_new(page, note_field(page))
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
        )
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        once = of_class(browser, "English 8")
        send(browser, draft_id, sent)
        twice = of_class(browser, "English 8")

    assert list(kept_value.values()) == ['{"new":1}']
    assert stored_before_keep is None
    assert stored_after_keep == '{"new":1}'
    assert SAME_LEGEND in html.unescape(review_form(reopened))
    assert [chosen for _, _, chosen, _ in note_choices(reopened)] == [False, False]
    assert says(held, ANSWER_FIRST), import_review_cases.page_text(held)
    assert tables_changed(before, after) <= REVIEW_TABLES
    assert json.loads(next(iter(new.values()))) == {"new": 1, "beside": [essay.assignment_id]}
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)
    assert len(once) == 2
    assert once == twice


# ------------------------------------------------------------------ cards it never asks about


def saved_card(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, day: str, card: dict[str, object]
) -> None:
    """One card of the school's list saved by a real review under this day heading."""
    heading = {"text": day, "y": 150, "uncertain": None}
    draft_id, page = later_week(
        browser, monkeypatch, homework_answer(headings=[heading], cards=[card])
    )
    saved = followed(browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page))))
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)


def test_find_under_another_name_sends_a_note_to_a_saved_assignment_of_another_title(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no saved assignment holding the note's words, "Find under another name" on the note
    finds the Reading log by the words typed in its search, and its Choose this one sends the
    note there, chosen on the page it returns; Save adds no assignment."""
    log = homework_card(
        course="English 8",
        title="Reading log",
        instruction="Read for twenty minutes.",
        footer="Due (11/20/2026)",
        y_top=200,
        y_bottom=280,
    )
    with here(open_settings(tmp_path)) as browser:
        saved_card(browser, monkeypatch, FIRST_WEEK, log)
        [reading] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        [find_id] = re.findall(r'form="(find-[0-9]+)"', article_of(page, field))
        finding = followed(browser, press_outside(browser, page, find_id))
        search = re.search(r'<form method="post" action="([^"]+/find)">(.*?)</form>', finding, re.S)
        assert search is not None, finding[:400]
        typed = import_review_cases.RawPost(
            [
                *(
                    (name, value)
                    for name, value in import_review_cases.small_form_fields(search.group(2))
                    if name != "words"
                ),
                ("words", "Reading"),
            ]
        )
        found = browser.post(
            search.group(1),
            content=import_review_cases.as_a_browser_sends(typed),
            headers={"content-type": "application/x-www-form-urlencoded"},
        ).text
        choices = [
            form
            for form in re.findall(
                r'<form method="post" action="[^"]+/review" class="choice">.*?</form>', found, re.S
            )
            if reading.assignment_id in html.unescape(form)
        ]
        assert choices, import_review_cases.page_text(found)
        returned = followed(
            browser,
            browser.post(
                f"/parent/imports/{draft_id}/review",
                content=import_review_cases.as_a_browser_sends(
                    import_review_cases.small_form_fields(choices[0])
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
            ),
        )
        chosen = chosen_value(returned, field)
        followed(
            browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned)))
        )
        after = of_class(browser, "English 8")

    assert chosen is not None
    assert json.loads(chosen).get(next(iter(json.loads(chosen)))) == reading.assignment_id
    assert "same" not in json.loads(chosen)
    assert [item.assignment_id for item in after] == [reading.assignment_id]


ALREADY_SAVED: Final = "Already saved. Nothing new is written."
FOUND_ESSAY: Final = f"English 8: Essay, no due date, no assigned date, “{LONG}”"
FOUND_CANAL: Final = (
    "World History: Canal Era comparison essay, due Fri 8/21, assigned Fri 8/14, no instructions"
)
FIND_SAVE_TABLES: Final = REVIEW_TABLES | {"import_draft_progress"}
"""The tables a Save of a note sent by Find to its own saved assignment writes."""


def found_for(browser: TestClient, page: str, field: str, words: str) -> str:
    """The card's own Find under another name button pressed, then its search form's own fields
    sent with these words typed: the page of results."""
    [find_id] = re.findall(r'form="(find-[0-9]+)"', article_of(page, field))
    finding = followed(browser, press_outside(browser, page, find_id))
    search = re.search(r'<form method="post" action="([^"]+/find)">(.*?)</form>', finding, re.S)
    assert search is not None, finding[:400]
    typed = import_review_cases.RawPost(
        [
            *(
                (name, value)
                for name, value in import_review_cases.small_form_fields(search.group(2))
                if name != "words"
            ),
            ("words", words),
        ]
    )
    return browser.post(
        search.group(1),
        content=import_review_cases.as_a_browser_sends(typed),
        headers={"content-type": "application/x-www-form-urlencoded"},
    ).text


def results_of(found: str) -> dict[str, str]:
    """Each result of a Find page by its words, single-spaced: its Choose this one form."""
    forms = re.findall(
        r'<form method="post" action="[^"]+/review" class="choice">.*?</form>', found, re.S
    )
    return {
        " ".join(html.unescape(re.sub(r"<[^>]+>", " ", label)).split()): form
        for form in forms
        for label in re.findall(r"<p\b[^>]*>(.*?)</p>", form, re.S)
    }


def chosen_from(browser: TestClient, draft_id: str, form: str) -> str:
    """A Find result's Choose this one form posted with its own fields: the review returned."""
    return followed(
        browser,
        browser.post(
            f"/parent/imports/{draft_id}/review",
            content=import_review_cases.as_a_browser_sends(
                import_review_cases.small_form_fields(form)
            ),
            headers={"content-type": "application/x-www-form-urlencoded"},
        ),
    )


def found_value(form: str, field: str) -> str:
    """The destination a Find result's form sends for this field."""
    [value] = [v for n, v in import_review_cases.small_form_fields(form) if n == field]
    return value


def test_find_lists_a_saved_essay_the_card_offers_as_the_same_homework_and_it_writes_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Week 1's note saved as the Essay. From the later week's note, "Find under another name"
    with the words "Essay" lists the Canal Era comparison essay and the English 8 Essay; Choose
    this one on the Essay returns the card with that found choice selected, saying it is already
    saved. Save counts one assignment already up to date and writes only the review's own
    tables; the Essay and its own page read as before."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, LONG)
        [essay] = of_class(browser, "English 8")
        page_before = details(browser, essay.assignment_id)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, LONG))
        field = note_field(page)
        results = results_of(found_for(browser, page, field, "Essay"))
        assert list(results) == [FOUND_CANAL, FOUND_ESSAY]
        form = results[FOUND_ESSAY]
        returned = chosen_from(browser, draft_id, form)
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned)))
        )
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")
        page_after = details(browser, essay.assignment_id)

    assert json.loads(found_value(form, field)) == {"found": essay.assignment_id}
    assert chosen_value(returned, field) == found_value(form, field)
    assert says(returned, ALREADY_SAVED), import_review_cases.page_text(returned)
    assert actions_of(returned) == ["save"]
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert tables_changed(before, after) == FIND_SAVE_TABLES
    assert essays == [essay]
    assert page_after == page_before


def test_find_onto_an_assignment_of_another_class_updates_it_and_leaves_the_essay(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With week 1's Essay saved, the later week's note sent by Find to the record's Canal Era
    comparison essay: Save says "Saved: 0 new assignments. 1 updated.", the note's words are
    added to that assignment's own page and its row is kept, and the Essay reads as before."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, LONG)
        [essay] = of_class(browser, "English 8")
        [canal] = of_class(browser, "World History")
        canal_before = details(browser, canal.assignment_id)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, LONG))
        field = note_field(page)
        results = results_of(found_for(browser, page, field, "Essay"))
        form = results[FOUND_CANAL]
        returned = chosen_from(browser, draft_id, form)
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned)))
        )
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")
        canals = of_class(browser, "World History")
        canal_after = details(browser, canal.assignment_id)

    assert json.loads(found_value(form, field)) == {"found": canal.assignment_id}
    assert chosen_value(returned, field) == found_value(form, field)
    assert says_whole(saved, "Saved: 0 new assignments. 1 updated."), import_review_cases.page_text(
        saved
    )
    assert tables_changed(before, after) == FIND_SAVE_TABLES | {
        "intake_decisions",
        "school_instructions",
        "sqlite_sequence",
    }
    assert canals == [canal]
    assert "Write about your favorite book." not in html.unescape(canal_before)
    assert "Write about your favorite book." in html.unescape(canal_after)
    assert essays == [essay]


def dated_note_found(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, answer: dict[str, object]
) -> tuple[str, str, str]:
    """A later week's note, its due date the saved Essay's own, sent to that Essay through "Find
    under another name": the review's id, its page and the note's field."""
    draft_id, page = later_week(browser, monkeypatch, answer)
    field = note_field(page)
    results = results_of(found_for(browser, page, field, "Essay"))
    [form] = [form for words, form in results.items() if words.startswith("English 8: Essay")]
    return draft_id, chosen_from(browser, draft_id, form), field


def test_find_onto_the_essay_of_an_earlier_week_s_dated_note_adds_no_second_essay(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Week 1's note, due November 20, saved as the Essay; the same note listed again in the later
    week and sent to that Essay through "Find under another name". The page says it is already
    saved, Save counts one assignment already up to date, and the one Essay keeps its id and
    every field."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, returned, field = dated_note_found(
            browser, monkeypatch, note_under(LATER_WEEK, SHORT)
        )
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned)))
        )
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")

    assert json.loads(chosen_value(returned, field) or "") == {"found": essay.assignment_id}
    assert says(returned, ALREADY_SAVED), import_review_cases.page_text(returned)
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert tables_changed(before, after) == FIND_SAVE_TABLES
    assert essays == [essay]


@pytest.mark.parametrize("slots", [(1, 1), (1, 2)], ids=["one_essay", "two_essays"])
def test_two_weeks_of_one_dated_note_in_a_review_make_the_essays_chosen(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, slots: tuple[int, int]
) -> None:
    """Two weeks' screenshots of one dated note in one review. Both sent to "A new Essay (1)":
    Save counts and adds one Essay. Sent to two new Essays: it counts and adds two."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = read_review(
            browser,
            monkeypatch,
            (RED, note_under(FIRST_WEEK, SHORT)),
            (BLUE, note_under(LATER_WEEK, SHORT)),
        )
        page = answered(browser, draft_id, page)
        fields = sorted({field for field, _, _, _ in note_choices(page)})
        choose = {
            field: json.dumps({"new": slot}, separators=(",", ":"))
            for field, slot in zip(fields, slots, strict=True)
        }
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=choose, tick=units_on(page))),
        )
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        essays = of_class(browser, "English 8")

    count = len(set(slots))
    assert says(saved, imports.counted(count, 0, 0, 0)), import_review_cases.page_text(saved)
    assert [str(item.due_date) for item in essays] == ["2026-11-20"] * count


def test_dated_notes_of_two_weeks_go_to_the_homework_of_her_own_note_chosen_for_them(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Homework made from the student's own note. The first week's dated note sent to it through
    "Find under another name" and saved, then the later week's sent there through "Saved before
    as": the second Save counts one assignment already up to date, and it is still the one
    assignment, under its own id and title."""
    with here(open_settings(tmp_path)) as browser:
        hers = homework_from_a_note(
            state_of(browser).project_state,
            course="English 8",
            title="Book paper",
            due_date=date(2026, 11, 20),
        )
        draft_id, page = later_week(browser, monkeypatch, note_under(FIRST_WEEK, SHORT))
        found = results_of(found_for(browser, page, note_field(page), "Book paper"))
        [form] = [form for words, form in found.items() if words.startswith("English 8: Book")]
        page = chosen_from(browser, draft_id, form)
        first = send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        kept = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        linked = json.dumps({"linked": hers}, separators=(",", ":"))
        assert linked in [value for name, value, _, _ in destinations_drawn(page) if name == field]
        page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose={field: linked}, tick=units_on(page)),
            ),
        )
        answer = send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        saved = followed(browser, answer)
        after = of_class(browser, "English 8")

    assert first.status_code != 409
    assert answer.status_code != 409
    assert says(page, ALREADY_SAVED), import_review_cases.page_text(page)
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert [(item.assignment_id, item.title) for item in kept] == [(hers, "Book paper")]
    assert after == kept


def test_a_save_that_would_add_beside_the_chosen_essay_is_refused_whole(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later week's note sent to the saved Essay beside a ready Math card, and a record not
    told of the choice, which adds an Essay beside the chosen one. Save is refused after that
    write: no homework of either card stays, and only the review keeps its answers, as the page
    says."""
    added: dict[bool, int] = {}

    def unaware(
        items: tuple[Reading, ...], store: ProjectStateStore, *, row_chosen: bool, **named: object
    ) -> object:
        kept = keep(items, store, **named)  # type: ignore[arg-type]
        assert isinstance(kept, Kept)
        added[row_chosen] = kept.added
        return kept

    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        draft_id, page, _ = dated_note_found(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        monkeypatch.setattr(screenshot_save, "keep", unaware)
        before = dump(tmp_path)
        refused = send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        after = dump(tmp_path)

    assert len(units_on(page)) == 2
    assert added[True] == 1
    assert refused.status_code == 409
    assert says(refused.text, "The homework changes weren't saved.")
    assert tables_changed(before, after) == {"import_draft_answers", "import_drafts"}


@pytest.mark.parametrize("found", ["listed", "chosen"])
def test_same_after_a_find_leaves_the_saved_essay_unchanged(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    """After "Find under another name" has listed the saved Essay, or after its Choose this one
    was pressed, the note's Same radio with Review changes says the note leaves the saved
    assignment unchanged, and Save writes only the review's own tables; the Essay and its own
    page read as before."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, LONG)
        [essay] = of_class(browser, "English 8")
        page_before = details(browser, essay.assignment_id)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, LONG))
        field = note_field(page)
        results = results_of(found_for(browser, page, field, "Essay"))
        assert FOUND_ESSAY in results
        if found == "chosen":
            page = chosen_from(browser, draft_id, results[FOUND_ESSAY])
        else:
            page = loaded(browser, draft_id)
        same = same_choice_of(page, essay.assignment_id)
        reviewed = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=same, tick=units_on(page))),
        )
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(reviewed, "save", tick=units_on(reviewed)))
        )
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")
        page_after = details(browser, essay.assignment_id)

    assert list(same) == [field]
    assert SAME_LINE in import_review_cases.page_text(reviewed)
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    # After Choose this one, the Save also writes the review's progress table.
    assert tables_changed(before, after) <= FIND_SAVE_TABLES
    assert essays == [essay]
    assert page_after == page_before


SCHOOL_DATE_RADIO: Final = re.compile(
    r'<input type="radio" name="(answer:(?:due|assigned):[^"]+)" value="([^"]*)"[^>]*>'
    r" <span>(.*?)</span>",
    re.S,
)


def dates_offered(page: str, prefix: str, day: str) -> dict[str, str]:
    """The date question's radio whose words name this day, by field, as the page draws it."""
    return {
        html.unescape(name): html.unescape(value)
        for name, value, words in SCHOOL_DATE_RADIO.findall(review_form(page))
        if html.unescape(name).startswith(prefix) and day in re.sub(r"<[^>]+>", " ", words)
    }


def test_a_school_list_card_sent_to_its_saved_assignment_asks_its_due_date(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Lab report of the school's list saved due November 12; the later week's list gives it
    November 19. The saved Lab report is offered unchosen and unmarked; chosen with the page's
    radio and Review changes, the due date question offers November 19; that and then the
    later week's assigned day chosen with their radios, Save updates the one Lab report."""

    def lab(due: str) -> dict[str, object]:
        return homework_card(
            course="Science 8",
            title="Lab report",
            instruction="Write up the experiment.",
            footer=f"Due ({due})",
            y_top=200,
            y_bottom=280,
        )

    with here(open_settings(tmp_path)) as browser:
        saved_card(browser, monkeypatch, FIRST_WEEK, lab("11/12/2026"))
        [report] = of_class(browser, "Science 8")
        heading = {"text": LATER_WEEK, "y": 150, "uncertain": None}
        draft_id, page = later_week(
            browser, monkeypatch, homework_answer(headings=[heading], cards=[lab("11/19/2026")])
        )
        drawn = destinations_drawn(page)
        saved_choice = {
            name: value
            for name, value, _, _ in drawn
            if value and json.loads(value) == {"existing": report.assignment_id}
        }
        page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose=saved_choice, tick=units_on(page)),
            ),
        )
        later = dates_offered(page, "answer:due:", "11/19")
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=later, tick=units_on(page))),
        )
        assigned = dates_offered(page, "answer:assigned:", "11/16")
        page = followed(
            browser,
            send(
                browser, draft_id, page_post(page, "review", choose=assigned, tick=units_on(page))
            ),
        )
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        reports = of_class(browser, "Science 8")

    assert [
        chosen for _, value, chosen, _ in drawn if value and "existing" in json.loads(value)
    ] == [False]
    assert len(saved_choice) == 1
    assert len(later) == 1
    assert len(assigned) == 1
    assert says(saved, imports.counted(0, 1, 0, 0)), import_review_cases.page_text(saved)
    assert [item.assignment_id for item in reports] == [report.assignment_id]
    assert str(reports[0].due_date) == "2026-11-19"


# ------------------------------------------------------------------ the receipt, lists and kind


def week_link(page: str) -> str | None:
    """The address of the page's "See them on her week" link, or None when it draws none."""
    found = re.findall(r'<a href="([^"]*)">See them on her week</a>', page)
    return html.unescape(found[0]) if found else None


def test_a_same_save_ends_the_review_with_its_receipt_and_a_resend_adds_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same chosen with the page's radio and Review changes, then Save: the count sentence reads
    exactly "Nothing new to save: 1 assignment already up to date." with nothing left to check,
    the review reopens finished, and the same Save sent again writes nothing and says the
    review is finished. The acceptance the Save stored pairs the note's one piece with the saved
    Essay's id, the page's finished week names the Essay, and the resent Save draws the same
    finished page."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        same = same_choice(page)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=same, tick=units_on(page))),
        )
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        reopened = loaded(browser, draft_id)
        before = dump(tmp_path)
        resent = followed(browser, send(browser, draft_id, sent))
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")
        record = state_of(browser).project_state
        stored = record.homework_acceptance(record.student_id(), draft_id, dict(sent)["acceptance"])

    assert stored is not None
    assert [target for _, target in stored] == [essay.assignment_id]
    assert week_link(saved) is not None
    assert week_link(saved) == week_link(resent)
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert says(reopened, imports.SAID["closed"]), import_review_cases.page_text(reopened)
    assert says(resent, imports.SAID["closed"]), import_review_cases.page_text(resent)
    assert before == after
    assert essays == [essay]


def test_new_kept_beside_one_essay_asks_again_once_a_second_is_saved_while_math_saves_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New work chosen for the note beside the one saved Essay and kept by a Keep these answers
    press; another review reads the note under a further week and saves it as new work, a
    second Essay with the note's words. Back on the first review, Save with the note ticked
    beside the ready Math card: Math is saved once, no Essay is added, the page says "Answer
    first: which homework this is.", and the note asks "Which homework is this?" with nothing
    chosen."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        new = new_choice(page)
        kept = send(browser, draft_id, page_post(page, "keep", choose=new, tick=units_on(page)))
        assert kept.status_code in (200, 303), kept.text
        reloaded = loaded(browser, draft_id)
        assert chosen_value(reloaded, note_field(reloaded)) == next(iter(new.values()))
        other_id, other = later_week(browser, monkeypatch, note_under(THIRD_WEEK, SHORT))
        other = followed(
            browser,
            send(
                browser,
                other_id,
                page_post(other, "review", choose=new_choice(other), tick=units_on(other)),
            ),
        )
        send(browser, other_id, page_post(other, "save", tick=units_on(other)))
        two = of_class(browser, "English 8")
        reopened = loaded(browser, draft_id)
        saved = followed(
            browser, send(browser, draft_id, page_post(reopened, "save", tick=units_on(reopened)))
        )
        again = loaded(browser, draft_id)
        maths, essays = of_class(browser, "Math 8"), of_class(browser, "English 8")

    assert [json.loads(value) for value in new.values()] == [
        {"new": 1, "beside": [essay.assignment_id]}
    ]
    assert len(two) == 2
    assert says_whole(saved, imports.counted(1, 0, 0, 1)), import_review_cases.page_text(saved)
    assert says(saved, ANSWER_WHICH), import_review_cases.page_text(saved)
    assert not says(saved, ANSWER_FIRST), import_review_cases.page_text(saved)
    assert len(maths) == 1
    assert essays == two
    assert "Which homework is this?" in html.unescape(review_form(again))
    assert [(json.loads(value), chosen) for _, value, chosen, _ in note_choices(again)] == [
        *(({"existing": item.assignment_id, "same": True}, False) for item in two),
        ({"new": 1, "beside": [item.assignment_id for item in two]}, False),
    ]


def test_every_offer_moving_the_note_to_new_work_names_the_listed_essay_whole(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note sent to a saved Reading log by "Find under another name" is refused as a copy of
    the Essay's words. Each "Use this change" offer that gives the note new work, the move to
    new slots among them, offers exactly ``{"new": k, "beside": [the Essay]}``, and the page each
    such offer returns has exactly that value chosen."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        heading = {"text": FIRST_WEEK, "y": 150, "uncertain": None}
        log = homework_card(
            course="English 8",
            title="Reading log",
            instruction="Read for twenty minutes.",
            footer="Due (11/20/2026)",
            y_top=200,
            y_bottom=280,
        )
        log_id, log_page = later_week(
            browser, monkeypatch, homework_answer(headings=[heading], cards=[log])
        )
        send(browser, log_id, page_post(log_page, "save", tick=units_on(log_page)))
        [essay] = [a for a in of_class(browser, "English 8") if a.title == "Essay"]
        [reading] = [a for a in of_class(browser, "English 8") if a.title == "Reading log"]
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        [find_id] = re.findall(r'form="(find-[0-9]+)"', article_of(page, field))
        finding = followed(browser, press_outside(browser, page, find_id))
        search = re.search(r'<form method="post" action="([^"]+/find)">(.*?)</form>', finding, re.S)
        assert search is not None, finding[:400]
        typed = import_review_cases.RawPost(
            [
                *(
                    (name, value)
                    for name, value in import_review_cases.small_form_fields(search.group(2))
                    if name != "words"
                ),
                ("words", "Reading"),
            ]
        )
        found = browser.post(
            search.group(1),
            content=import_review_cases.as_a_browser_sends(typed),
            headers={"content-type": "application/x-www-form-urlencoded"},
        ).text
        [choice] = [
            form
            for form in re.findall(
                r'<form method="post" action="[^"]+/review" class="choice">.*?</form>', found, re.S
            )
            if reading.assignment_id in html.unescape(form)
        ]
        refused = followed(
            browser,
            browser.post(
                f"/parent/imports/{draft_id}/review",
                content=import_review_cases.as_a_browser_sends(
                    import_review_cases.small_form_fields(choice)
                ),
                headers={"content-type": "application/x-www-form-urlencoded"},
            ),
        )
        offered: dict[str, list[dict[str, object]]] = {}
        for offer_id in re.findall(
            r'<form method="post" action="[^"]+/review" id="(offer-[^"]+)">', refused
        ):
            _, fields = outside(refused, offer_id)
            offered[offer_id] = [json.loads(value) for name, value in fields if name == field]
        moves = {key: values for key, values in offered.items() if any("new" in v for v in values)}
        returned = {
            key: chosen_value(followed(browser, press_outside(browser, refused, key)), field)
            for key in moves
        }

    assert moves, import_review_cases.page_text(refused)
    for key, values in moves.items():
        assert values == [{"new": 1, "beside": [essay.assignment_id]}], key
        chosen = returned[key]
        assert chosen is not None, key
        assert json.loads(chosen) == {"new": 1, "beside": [essay.assignment_id]}, key


KIND_RADIO: Final = re.compile(
    r'<input type="radio" name="(answer:kind:[^"]+)" value="([^"]*)"( checked)?[^>]*>'
    r" <span>(.*?)</span>",
    re.S,
)


def kinds_drawn(part: str) -> list[tuple[str, str, bool, str]]:
    """Each "Homework or task?" radio of a part of the page: its field, value, whether it is
    chosen, and its words."""
    return [
        (html.unescape(name), html.unescape(value), bool(checked), html.unescape(words).strip())
        for name, value, checked, words in KIND_RADIO.findall(part)
    ]


def test_a_task_answer_on_the_note_travels_hidden_through_same_and_stands_after_new(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New work chosen for the note with Review changes, then Task chosen on its card with Review
    changes. Same and Review changes: the card asks no "Homework or task?" and carries Task as a
    hidden field under the name the radio uses. New and Review changes: Task is still chosen."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        field = note_field(page)
        new = note_new(page, field)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
        )
        [task] = [
            (name, value)
            for name, value, _, words in kinds_drawn(article_of(page, field))
            if words == "Task"
        ]
        task_page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose=dict([task]), tick=units_on(page)),
            ),
        )
        same = same_choice(task_page)
        same_page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(task_page, "review", choose=same, tick=units_on(task_page)),
            ),
        )
        new_page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(same_page, "review", choose=new, tick=units_on(same_page)),
            ),
        )

    name, value = task
    assert [(n, v) for n, v, chosen, _ in kinds_drawn(article_of(task_page, field)) if chosen] == [
        task
    ]
    part = article_of(same_page, field)
    assert chosen_value(same_page, field) == next(iter(same.values()))
    assert TYPE_LEGEND not in part
    assert kinds_drawn(part) == []
    assert hidden_values(part, "answer:kind:") == {name: value}
    part = article_of(new_page, field)
    assert chosen_value(new_page, field) == next(iter(new.values()))
    assert TYPE_LEGEND in part
    assert [(n, v) for n, v, chosen, _ in kinds_drawn(part) if chosen] == [task]


def test_write_refuses_a_same_destination(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record's own write, called with the same-homework destination for the note of a real
    review, refuses it as changed and writes nothing."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, _ = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        record = state_of(browser).project_state
        tables = record.draft_for_save(record.student_id(), draft_id)
        assert tables is not None
        state = review_state(record, tables, now=OBSERVED_AT, corrections={})
        names = [piece.name for piece in state.pieces]
        before = dump(tmp_path)
        with pytest.raises(_Changed):
            _write(
                record,
                state,
                ("same", essay.assignment_id),
                names,
                OBSERVED_AT,
                OBSERVED_AT.date(),
                SaveHooks(),
            )
        after = dump(tmp_path)

    assert len(names) == 1
    assert before == after


# ------------------------------------------------------------------ Same can always be finished

WAIVED: Final = {
    "title_cleared": {"title": ""},
    "class_cleared": {"course": ""},
    "due_unreadable": {"due": "next Friday-ish"},
}
"""Typing on the note's card that Same waives: a cleared title or class, an unreadable date."""
PROGRESS: Final = "import_draft_progress"


def links_missing(page: str) -> list[str]:
    """Each in-page link of the page, by the id its "#..." address names, where the page holds
    no element with that id."""
    ids = {html.unescape(found) for found in re.findall(r'\bid="([^"]+)"', page)}
    return [
        named
        for named in (html.unescape(found) for found in re.findall(r'href="#([^"]*)"', page))
        if named not in ids
    ]


def boxes_drawn(part: str) -> list[tuple[str, str]]:
    """The boxes of a part of the page a parent can type in or pick from: every visible control
    but a radio or a tick."""
    return [found for found in visible_controls(part) if found[0] not in ("radio", "checkbox")]


def is_same(value: str | None) -> bool:
    return value is not None and json.loads(value).get("same") is True


def same_with_typing(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, typed: dict[str, str]
) -> tuple[Assignment, str, str, Answer]:
    """Week 1's note saved as the Essay; the later week's note beside a ready Math card, this
    typing made on the note's card through Correct what was read, then Same chosen with the
    page's radio and Review changes: the Essay, the review's id, the note's field and the
    answer to Review changes."""
    week_saved(browser, monkeypatch, SHORT)
    [essay] = of_class(browser, "English 8")
    draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
    field = note_field(page)
    boxes = typed_on(article_of(page, field), typed)
    page = opened_for_typing(browser, draft_id, page, boxes)
    answer = send(
        browser,
        draft_id,
        page_post(page, "review", choose=same_choice(page), typed=boxes, tick=units_on(page)),
    )
    return essay, draft_id, field, answer


def rows_changed(
    before: dict[str, list[str]], after: dict[str, list[str]]
) -> dict[str, tuple[list[str], list[str]]]:
    """Each table outside the review's own whose rows changed: the rows gone and the rows
    added."""
    return {
        name: (
            sorted(set(before.get(name, [])) - set(after.get(name, []))),
            sorted(set(after.get(name, [])) - set(before.get(name, []))),
        )
        for name in tables_changed(before, after) - REVIEW_TABLES - {PROGRESS, "sqlite_sequence"}
    }


@pytest.mark.parametrize("waived", list(WAIVED))
def test_same_finishes_through_a_waived_field_error_and_math_saves_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, waived: str
) -> None:
    """The note's title or class cleared, or "next Friday-ish" typed as its due date, then Same
    and Review changes: accepted, the note leaves the saved assignment unchanged, no box is drawn
    for the note, every in-page link names an id on the page, and Save is offered. Save: the
    Essay and its own page as before, Math saved once, every other table's rows unchanged; the
    same Save sent again changes nothing."""
    with here(open_settings(tmp_path)) as browser:
        essay, draft_id, field, answer = same_with_typing(browser, monkeypatch, WAIVED[waived])
        page_before = details(browser, essay.assignment_id)
        reviewed = followed(browser, answer)
        sent = page_post(reviewed, "save", tick=units_on(reviewed))
        before = dump(tmp_path)
        saved = followed(browser, send(browser, draft_id, sent))
        middle = dump(tmp_path)
        send(browser, draft_id, sent)
        after = dump(tmp_path)
        essays, maths = of_class(browser, "English 8"), of_class(browser, "Math 8")
        page_after = details(browser, essay.assignment_id)

    part = article_of(reviewed, field)
    assert answer.status_code == 200, import_review_cases.page_text(reviewed)
    assert is_same(chosen_value(reviewed, field))
    assert SAME_LINE in part
    assert boxes_drawn(part) == []
    assert links_missing(reviewed) == []
    assert actions_of(reviewed) == ["save"]
    assert says(saved, imports.counted(1, 0, 1, 0)), import_review_cases.page_text(saved)
    assert essays == [essay]
    assert page_after == page_before
    [math] = maths
    changed = rows_changed(before, middle)
    assert all(not gone for gone, _ in changed.values()), changed
    assert all(math.assignment_id in row for _, added in changed.values() for row in added)
    assert tables_changed(middle, after) == set()


def test_same_kept_with_nothing_typed_is_stored_and_drawn_chosen_on_a_fresh_page(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same chosen with the page's radio and Review changes, nothing typed, then Keep these
    answers from the page where Same stands: the review keeps the same-homework answer for the
    note, and a fresh load of the review draws it chosen with the line that the note leaves the
    saved assignment unchanged."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        field = note_field(page)
        same = same_choice(page)
        reviewed = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=same, tick=units_on(page))),
        )
        kept = send(browser, draft_id, page_post(reviewed, "keep", tick=units_on(reviewed)))
        student = state_of(browser).project_state.student_id()
        stored = state_of(browser).import_drafts.review_answers(student, draft_id).answers
        fresh = loaded(browser, draft_id)

    subject = field.removeprefix("answer:destination:")
    assert is_same(chosen_value(reviewed, field))
    assert kept.status_code in (200, 303), kept.text
    assert [a.value for a in stored if (a.kind, a.subject) == ("destination", subject)] == [
        same[field]
    ]
    assert chosen_value(fresh, field) == same[field]
    assert SAME_LINE in article_of(fresh, field)


def test_new_after_same_restores_the_cleared_title_and_its_refusal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the page where Same stands with the note's title cleared and hidden, "A new Essay
    (1)" chosen and Review changes: refused, the title box drawn empty with "A title is needed."
    in the card. A title typed and Review changes: accepted. Save adds that one assignment
    beside the Essay and Math; the same Save sent again adds nothing."""
    with here(open_settings(tmp_path)) as browser:
        essay, draft_id, field, answer = same_with_typing(browser, monkeypatch, {"title": ""})
        same_page = followed(browser, answer)
        new = note_new(same_page, field)
        refused = send(
            browser,
            draft_id,
            page_post(same_page, "review", choose=new, tick=units_on(same_page)),
        )
        refused_page = followed(browser, refused)
        part = article_of(refused_page, field)
        title = typed_on(part, {"title": "Essay two"})
        fixed = send(
            browser,
            draft_id,
            page_post(refused_page, "review", choose=new, typed=title, tick=units_on(refused_page)),
        )
        fixed_page = followed(browser, fixed)
        sent = page_post(fixed_page, "save", tick=units_on(fixed_page))
        saved = followed(browser, send(browser, draft_id, sent))
        once = of_class(browser, "English 8")
        send(browser, draft_id, sent)
        twice = of_class(browser, "English 8")
        maths = of_class(browser, "Math 8")

    assert refused.status_code == 422
    assert shown_values(part, "correct:").get(next(iter(title))) == ""
    assert "A title is needed." in html.unescape(part)
    assert fixed.status_code == 200, import_review_cases.page_text(fixed_page)
    assert "save" in actions_of(fixed_page)
    assert says(saved, imports.counted(2, 0, 0, 0)), import_review_cases.page_text(saved)
    assert essay in once
    assert sorted(item.title for item in once) == ["Essay", "Essay two"]
    assert once == twice
    assert len(maths) == 1


def test_a_blank_title_shows_its_error_when_same_is_asked_again_after_a_class_correction(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note's class moved to "Science 8" and its title cleared, Same chosen, all in one
    Review changes: Same is asked again after the class correction, with nothing chosen, and
    the title box is drawn empty with "A title is needed." beneath it. No homework table
    changes and the Essay reads as before."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        before = dump(tmp_path)
        week_saved_essay = details(browser, essay.assignment_id)
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        field = note_field(page)
        boxes = typed_on(article_of(page, field), {"course": "Science 8", "title": ""})
        page = opened_for_typing(browser, draft_id, page, boxes)
        answer = send(
            browser,
            draft_id,
            page_post(page, "review", choose=same_choice(page), typed=boxes, tick=units_on(page)),
        )
        returned = followed(browser, answer)
        after = dump(tmp_path)
        essays = of_class(browser, "English 8")
        essay_page = details(browser, essay.assignment_id)

    part = article_of(returned, field)
    [title] = [name for name in boxes if json.loads(name.removeprefix("correct:"))[1] == "title"]
    assert chosen_value(returned, field) is None
    assert shown_values(part, "correct:").get(title) == ""
    assert screenshot_page.NEEDED["title"] in html.unescape(part)
    assert rows_changed(before, after) == {}
    assert essays == [essay]
    assert essay_page == week_saved_essay
    assert answer.status_code == 200, import_review_cases.page_text(returned)


def test_help_links_on_a_same_card_with_an_unsure_day_lead_to_controls_on_the_page(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later week's note under a day heading read faintly, Same chosen with the page's
    radio and Review changes: every in-page link names an id on the page, the note keeps its
    "Confirm as read" question and draws no "Correct what was read" link."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        heading = {"text": LATER_WEEK, "y": 150, "uncertain": "faint"}
        answer = homework_answer(headings=[heading], cards=[note_card("English 8", SHORT, 200)])
        draft_id, page = later_week(browser, monkeypatch, answer)
        field = note_field(page)
        reviewed = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose=same_choice(page), tick=units_on(page)),
            ),
        )

    part = article_of(reviewed, field)
    assert is_same(chosen_value(reviewed, field))
    assert SAME_LINE in part
    assert links_missing(page) == []
    assert links_missing(reviewed) == []
    assert "Confirm as read" in part
    assert "Correct what was read" not in html.unescape(re.sub(r"<[^>]+>", " ", part))


def test_a_title_too_long_beside_same_draws_its_box_open_with_its_sentence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A title longer than the field takes typed on the note's card and Same chosen in the same
    Review changes: refused, Same still chosen, the title box drawn open holding the typing
    with the sentence that names the limit, and every in-page link names an id on the page."""
    most = field_most("title")
    with here(open_settings(tmp_path)) as browser:
        _, _, field, answer = same_with_typing(browser, monkeypatch, {"title": "x" * (most + 1)})
        page = followed(browser, answer)

    part = article_of(page, field)
    assert answer.status_code == 422
    assert is_same(chosen_value(page, field))
    assert "x" * (most + 1) in shown_values(part, "correct:").values()
    assert screenshot_page.SAID["too_long"].format(named="title", most=most) in html.unescape(part)
    assert links_missing(page) == []


# ------------------------------------------------------------------ the remembered link and Find

BOOK: Final = homework_card(
    course="English 8",
    title="Book essay",
    instruction=None,
    footer="Due (11/20/2026)",
    y_top=200,
    y_bottom=280,
)
"""A card of the school's list with no instructions."""
LINKED: Final = "Saved before as Book essay"
OTHER_CARD_SAVED: Final = {
    "same": ("Saved: 0 new assignments. 1 updated. 1 already up to date.", ["assignments"], 1),
    "remembered_link": (
        "Saved: 0 new assignments. 1 updated.",
        ["assignments"],
        1,
    ),
    "remembered_link_and_instructions": (
        "Saved: 0 new assignments. 1 updated.",
        ["assignments", "school_instructions"],
        1,
    ),
}
"""For each choice of the note beside another card choosing the Book essay: the count, the
tables whose rows the Save changes, and the Book essay rows after it. Same is counted as Same
beside an ordinary choice is; with the remembered link both cards go to the one Book essay,
which takes the other card's assigned day, and its instructions where it has any, and nothing
more from the note."""


def book_essay_linked(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> Assignment:
    """The Book essay saved from the school's list under the first week; the next week's note
    sent there through "Find under another name" and saved: the Book essay."""
    saved_card(browser, monkeypatch, FIRST_WEEK, BOOK)
    [book] = of_class(browser, "English 8")
    draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
    found = results_of(found_for(browser, page, note_field(page), "Book essay"))
    [form] = [form for words, form in found.items() if words.startswith("English 8: Book essay")]
    returned = chosen_from(browser, draft_id, form)
    followed(browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned))))
    return book


def choices_for(page: str, field: str) -> list[tuple[dict[str, object], bool, str]]:
    """The destinations the page draws for this field: each value read, whether it is chosen,
    and its words."""
    return [
        (json.loads(value), chosen, words)
        for name, value, chosen, words in destinations_drawn(page)
        if name == field and value
    ]


@pytest.mark.parametrize("ending", ["remembered_link", "same"])
def test_the_book_essay_keeps_its_remembered_link_beside_same_and_find_leaves_it_out(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """The Book essay of the school's list, the next week's note sent there through "Find under
    another name" and saved; the same note read under a third week offers the Book essay as the
    same homework, "Saved before as Book essay" and new work, nothing chosen, under "Is this the
    same homework?", and Find for "Book essay" lists nothing. The remembered link, its words and
    due date on the Book essay already, says so before the Save and is counted so after it, and
    the one Book essay stands as it was. Same saved: no homework table changes."""
    with here(open_settings(tmp_path)) as browser:
        book = book_essay_linked(browser, monkeypatch)
        before_third = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(THIRD_WEEK, SHORT))
        field = note_field(page)
        found = results_of(found_for(browser, page, field, "Book essay"))
        page = loaded(browser, draft_id)
        offered = choices_for(page, field)
        [value] = [
            json.dumps(value, separators=(",", ":"))
            for value, _, words in offered
            if (words.startswith(LINKED) if ending == "remembered_link" else value.get("same"))
        ]
        reviewed = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose={field: value}, tick=units_on(page)),
            ),
        )
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(reviewed, "save", tick=units_on(reviewed)))
        )
        after = dump(tmp_path)
        books = of_class(browser, "English 8")
        book_page = html.unescape(details(browser, book.assignment_id))

    assert SAME_LEGEND in html.unescape(review_form(page))
    assert [(value, chosen) for value, chosen, _ in offered] == [
        ({"existing": book.assignment_id, "same": True}, False),
        ({"linked": book.assignment_id}, False),
        ({"new": 1, "beside": [book.assignment_id]}, False),
    ]
    assert offered[1][2].startswith(LINKED)
    assert found == {}
    if ending == "same":
        assert tables_changed(before, after) <= REVIEW_TABLES | {PROGRESS}
        assert books == before_third
        return
    assert says(reviewed, ALREADY_SAVED), import_review_cases.page_text(reviewed)
    assert says_whole(saved, imports.counted(0, 0, 1, 0)), import_review_cases.page_text(saved)
    assert tables_changed(before, after) <= REVIEW_TABLES | {PROGRESS}
    assert books == before_third
    assert [item.assignment_id for item in books] == [book.assignment_id]
    assert SHORT in book_page


def test_a_school_instruction_kept_with_no_school_day_is_no_earlier_occurrence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An Essay card of the school's list read under no day heading, its instructions the note's
    words, saved: the instruction is kept with no school day. The note read under the later
    week beside a ready Math card is offered what the main line's run of these presses offers:
    new work only, chosen, under "Where it goes", with no same-homework question."""
    card = homework_card(
        course="English 8",
        title="Essay",
        instruction=SHORT,
        footer="Due (11/20/2026)",
        y_top=200,
        y_bottom=280,
    )
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = later_week(
            browser, monkeypatch, homework_answer(headings=[], cards=[card])
        )
        before = dump(tmp_path)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = dump(tmp_path)
        [essay] = of_class(browser, "English 8")
        readings = state_of(browser).project_state.school_instruction_readings(
            [essay.assignment_id]
        )
        _, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))

    _, [added] = rows_changed(before, after)["school_instructions"]
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)
    assert essay.assignment_id in added
    assert [(item.text, item.card_day) for item in readings.readable[essay.assignment_id].kept] == [
        (SHORT, None)
    ]
    assert [(value, chosen) for value, chosen, _ in choices_for(page, note_field(page))] == [
        ({"new": 1}, True)
    ]
    assert "Where it goes" in html.unescape(review_form(page))
    assert SAME_LEGEND not in html.unescape(review_form(page))
    assert "Which homework is this?" not in html.unescape(review_form(page))


def note_and_book(day: str, instruction: str | None = None) -> dict[str, object]:
    """The English 8 note beside the Book essay card of the school's list under one heading,
    that card with these instructions."""
    heading = {"text": day, "y": 150, "uncertain": None}
    book = {**BOOK, "instruction": instruction, "y_top": 320, "y_bottom": 400}
    return homework_answer(headings=[heading], cards=[note_card("English 8", SHORT, 200), book])


@pytest.mark.parametrize("note_choice", list(OTHER_CARD_SAVED))
def test_another_card_choosing_the_book_essay_beside_the_note(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, note_choice: str
) -> None:
    """The Book essay state with the third week's note read beside a Book essay card of the
    school's list. The note's Same or its remembered link chosen with the page's radio, the
    other card's Book essay chosen with its own, Review changes, the later week's assigned day
    chosen for that card with its radio and Review changes (and where the card has
    instructions, those alone chosen the same way), then Save: the count and the rows the Save
    changes, as the same presses give them on the main line where it offers the choice."""
    with here(open_settings(tmp_path)) as browser:
        book = book_essay_linked(browser, monkeypatch)
        instruction = "Bring a draft." if note_choice.endswith("_and_instructions") else None
        draft_id, page = later_week(browser, monkeypatch, note_and_book(THIRD_WEEK, instruction))
        [field] = {
            name
            for name, value, _, _ in destinations_drawn(page)
            if value and {"same", "linked"} & set(json.loads(value))
        }
        [other] = sorted({name for name, _, _, _ in destinations_drawn(page)} - {field})
        offered = choices_for(page, field)
        [note_value] = [
            json.dumps(value, separators=(",", ":"))
            for value, _, words in offered
            if (value.get("same") if note_choice == "same" else words.startswith(LINKED))
        ]
        book_value = json.dumps({"existing": book.assignment_id}, separators=(",", ":"))
        assert book_value in [v for name, v, _, _ in destinations_drawn(page) if name == other]
        choose = {field: note_value, other: book_value}
        reviewed = send(
            browser, draft_id, page_post(page, "review", choose=choose, tick=units_on(page))
        )
        page = followed(browser, reviewed)
        assigned = dates_offered(page, "answer:assigned:", "11/23")
        reviewed = send(
            browser, draft_id, page_post(page, "review", choose=assigned, tick=units_on(page))
        )
        reviewed_page = followed(browser, reviewed)
        if instruction:
            [question] = import_review_cases.fields_of(reviewed_page, "answer:instructions:")
            [applies] = [
                value
                for value, words in import_review_cases.worded_options(reviewed_page, question)
                if words == instruction
            ]
            answer = page_post(
                reviewed_page, "review", choose={question: applies}, tick=units_on(reviewed_page)
            )
            reviewed = send(browser, draft_id, answer)
            reviewed_page = followed(browser, reviewed)
        before = dump(tmp_path)
        saved = followed(
            browser,
            send(browser, draft_id, page_post(reviewed_page, "save", tick=units_on(reviewed_page))),
        )
        after = dump(tmp_path)
        books = of_class(browser, "English 8")

    assert reviewed.status_code == 200, import_review_cases.page_text(reviewed_page)
    assert actions_of(reviewed_page) == ["save"]
    count, tables, rows = OTHER_CARD_SAVED[note_choice]
    assert says_whole(saved, count), import_review_cases.page_text(saved)
    assert sorted(rows_changed(before, after)) == tables
    assert len(books) == rows
    assert [str(item.assigned_on) for item in books] == ["2026-11-23"] * rows
    assert book.assignment_id in [item.assignment_id for item in books]


SCHOOL_ESSAY: Final = homework_card(
    course="English 8",
    title="Essay",
    instruction="Bring your outline.",
    footer="Due (11/6/2026)",
    y_top=200,
    y_bottom=280,
)
"""An Essay card of the school's list whose instructions are not the note's words."""


def test_one_earlier_essay_beside_a_remembered_link_of_another_assignment_asks_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Book essay saved from the school's list; an Essay card of the school's list sent to it
    through "Find under another name" and saved, so the name Essay is remembered as the Book
    essay; the note saved as a new Essay under November 9. The same note read under November 16
    beside a ready Math card offers the November 9 Essay as the same homework, "Saved before as
    Book essay" and new work, nothing chosen, under "Is this the same homework?". Ticked and
    saved with the question open: Math saved once, the Essay and the Book essay as they stood,
    and the page says what to answer first."""
    with here(open_settings(tmp_path)) as browser:
        saved_card(browser, monkeypatch, FIRST_WEEK, BOOK)
        [book] = of_class(browser, "English 8")
        draft_id, page = later_week(
            browser,
            monkeypatch,
            homework_answer(
                headings=[{"text": "Monday 11/2/2026", "y": 150, "uncertain": None}],
                cards=[SCHOOL_ESSAY],
            ),
        )
        [card_field] = sorted({name for name, _, _, _ in destinations_drawn(page)})
        found = results_of(found_for(browser, page, card_field, "Book essay"))
        [form] = [
            form for words, form in found.items() if words.startswith("English 8: Book essay")
        ]
        returned = chosen_from(browser, draft_id, form)
        as_saved = {
            **dates_offered(returned, "answer:due:", "11/20"),
            **dates_offered(returned, "answer:assigned:", "11/9"),
        }
        returned = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(returned, "review", choose=as_saved, tick=units_on(returned)),
            ),
        )
        linked_saved = followed(
            browser, send(browser, draft_id, page_post(returned, "save", tick=units_on(returned)))
        )
        saved_as_new_elsewhere(browser, monkeypatch, FIRST_WEEK)
        [essay] = [item for item in of_class(browser, "English 8") if item != book]
        before = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        field = note_field(page)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        essays, maths = of_class(browser, "English 8"), of_class(browser, "Math 8")

    assert len(as_saved) == 2
    assert says(linked_saved, imports.counted(0, 1, 0, 0)), import_review_cases.page_text(
        linked_saved
    )
    offered = choices_for(page, field)
    assert [(value, chosen) for value, chosen, _ in offered] == [
        ({"existing": essay.assignment_id, "same": True}, False),
        ({"linked": book.assignment_id}, False),
        ({"new": 1, "beside": [essay.assignment_id]}, False),
    ]
    assert offered[1][2].startswith(LINKED)
    assert SAME_LEGEND in html.unescape(review_form(page))
    assert says(saved, ANSWER_FIRST), import_review_cases.page_text(saved)
    assert len(maths) == 1
    assert essays == before


# ------------------------------------------------------------------ a stale New is withdrawn


def kept_new(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, day: str = LATER_WEEK
) -> tuple[str, str, str, dict[str, str]]:
    """The note beside a ready Math card read under this day, "A new Essay (1)" chosen with the
    page's radio and kept by a Keep these answers press: the review's id, the page reloaded, the
    note's field and the new work kept."""
    draft_id, page = later_week(browser, monkeypatch, note_and_math(day, SHORT))
    field = note_field(page)
    new = note_new(page, field)
    kept = send(browser, draft_id, page_post(page, "keep", choose=new, tick=units_on(page)))
    assert kept.status_code in (200, 303), kept.text
    return draft_id, loaded(browser, draft_id), field, new


def saved_as_new_elsewhere(browser: TestClient, monkeypatch: pytest.MonkeyPatch, day: str) -> None:
    """Another review reads the note alone under this day and saves it as new work: "A new
    Essay (1)" chosen with the page's radio, Review changes, Save."""
    draft_id, page = later_week(browser, monkeypatch, note_under(day, SHORT))
    new = note_new(page, note_field(page))
    page = followed(
        browser,
        send(browser, draft_id, page_post(page, "review", choose=new, tick=units_on(page))),
    )
    saved = followed(browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page))))
    assert says(saved, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(saved)


def test_new_kept_beside_the_first_essay_is_asked_again_once_its_own_week_is_saved_elsewhere(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Essay saved from the November 9 note. Review 1 reads the November 16 note beside a
    ready Math card, keeps New, and the reloaded page has New chosen; review 2 saves the
    identical November 16 note as new work. Review 1's Save, sent as its page was: two Essays,
    Math saved once, and the note asked again offering the November 9 Essay as the same
    homework, the November 16 Essay as an ordinary choice and new work, nothing chosen. The
    same Save sent again adds nothing."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [first] = of_class(browser, "English 8")
        draft_id, page, field, new = kept_new(browser, monkeypatch)
        saved_as_new_elsewhere(browser, monkeypatch, LATER_WEEK)
        [second] = [item for item in of_class(browser, "English 8") if item != first]
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        essays, maths = of_class(browser, "English 8"), of_class(browser, "Math 8")
        again = loaded(browser, draft_id)
        send(browser, draft_id, sent)
        resent = of_class(browser, "English 8"), of_class(browser, "Math 8")

    assert [json.loads(value) for value in new.values()] == [
        {"new": 1, "beside": [first.assignment_id]}
    ]
    assert chosen_value(page, field) == next(iter(new.values()))
    assert says(saved, imports.counted(1, 0, 0, 1)), import_review_cases.page_text(saved)
    assert sorted(item.assignment_id for item in essays) == sorted(
        [first.assignment_id, second.assignment_id]
    )
    assert len(maths) == 1
    assert [(value, chosen) for value, chosen, _ in choices_for(again, field)] == [
        ({"existing": first.assignment_id, "same": True}, False),
        ({"existing": second.assignment_id}, False),
        ({"new": 1, "beside": sorted([first.assignment_id, second.assignment_id])}, False),
    ]
    assert resent == (essays, maths)


def test_new_kept_with_no_match_is_asked_again_once_its_week_is_saved_and_new_then_adds_one(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No Essay saved. Review 1 reads the note beside a ready Math card, keeps New, and the
    reloaded page has New chosen; review 2 saves that same week's note as new work. Review 1's
    Save, sent as its page was: one Essay, Math saved once, and the note asked again with
    nothing chosen. On that page New chosen with the page's radio, Review changes and Save add
    one Essay, and the same Save sent again adds nothing."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, field, new = kept_new(browser, monkeypatch)
        saved_as_new_elsewhere(browser, monkeypatch, LATER_WEEK)
        [essay] = of_class(browser, "English 8")
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        essays, maths = of_class(browser, "English 8"), of_class(browser, "Math 8")
        again = loaded(browser, draft_id)
        chosen = note_new(again, field)
        reviewed = followed(
            browser,
            send(
                browser, draft_id, page_post(again, "review", choose=chosen, tick=units_on(again))
            ),
        )
        sent = page_post(reviewed, "save", tick=units_on(reviewed))
        added = followed(browser, send(browser, draft_id, sent))
        once = of_class(browser, "English 8")
        send(browser, draft_id, sent)
        twice = of_class(browser, "English 8")

    assert list(new.values()) == ['{"new":1}']
    assert chosen_value(page, field) == '{"new":1}'
    assert says(saved, imports.counted(1, 0, 0, 1)), import_review_cases.page_text(saved)
    assert essays == [essay]
    assert len(maths) == 1
    assert not any(chosen for _, chosen, _ in choices_for(again, field))
    assert {"existing": essay.assignment_id} in [value for value, _, _ in choices_for(again, field)]
    assert [json.loads(value) for value in chosen.values()] == [
        {"new": 1, "beside": [essay.assignment_id]}
    ]
    assert says(added, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(added)
    assert len(once) == 2
    assert essay in once
    assert once == twice


def test_new_kept_beside_the_first_essay_with_nothing_saved_between_adds_one_once(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Essay saved from the November 9 note; review 1 keeps New for the November 16 note
    beside a ready Math card and nothing is saved in between. Its Save: two Essays and Math
    saved once; the same Save sent again adds nothing."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [first] = of_class(browser, "English 8")
        draft_id, page, _, _ = kept_new(browser, monkeypatch)
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        once = of_class(browser, "English 8"), of_class(browser, "Math 8")
        send(browser, draft_id, sent)
        twice = of_class(browser, "English 8"), of_class(browser, "Math 8")

    assert says(saved, imports.counted(2, 0, 0, 0)), import_review_cases.page_text(saved)
    assert [len(found) for found in once] == [2, 1]
    assert first in once[0]
    assert once == twice


def test_a_fresh_read_of_a_saved_week_s_note_starts_on_already_saved(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note saved under the later week as new work. A fresh review of that same week's note,
    whose only match is that saved occurrence, starts with it chosen, saying it is already
    saved."""
    with here(open_settings(tmp_path)) as browser:
        saved_as_new_elsewhere(browser, monkeypatch, LATER_WEEK)
        [essay] = of_class(browser, "English 8")
        _, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))

    first_value, first_chosen, _ = choices_for(page, note_field(page))[0]
    assert (first_value, first_chosen) == ({"existing": essay.assignment_id}, True)
    assert says(page, ALREADY_SAVED), import_review_cases.page_text(page)


BARE_NEW: Final = '{"new":1}'
"""New work as the main line's page draws it on every card: no list of saved assignments."""


def test_a_bare_new_work_value_the_page_does_not_offer_is_refused_whole_by_keep(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note saved under the later week. That week's note read again beside a ready Math
    card, and a Keep these answers press sent by hand with the bare ``{"new": 1}`` for the note,
    a value this page does not offer, since it draws new work naming the saved occurrence: the
    press is refused whole and the review keeps nothing of it, Math's answer included.
    Reopened, the page starts on the saved Essay; Save writes Math once and leaves the Essay as
    it stood."""
    with here(open_settings(tmp_path)) as browser:
        saved_as_new_elsewhere(browser, monkeypatch, LATER_WEEK)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_and_math(LATER_WEEK, SHORT))
        field = note_field(page)
        bare = {field: BARE_NEW}
        student = state_of(browser).project_state.student_id()
        held = state_of(browser).import_drafts.review_answers(student, draft_id).answers
        kept = send(browser, draft_id, page_post(page, "keep", choose=bare, tick=units_on(page)))
        after_keep = state_of(browser).import_drafts.review_answers(student, draft_id).answers
        reopened = loaded(browser, draft_id)
        saved = followed(
            browser,
            send(browser, draft_id, page_post(reopened, "save", tick=units_on(reopened))),
        )
        essays, maths = of_class(browser, "English 8"), of_class(browser, "Math 8")

    assert kept.status_code == 303, kept.text
    assert after_keep == held
    assert not any(chosen for value, chosen, _ in choices_for(reopened, field) if "new" in value)
    assert json.loads(chosen_value(reopened, field) or "null") == {"existing": essay.assignment_id}
    assert "Saved: 1 new assignment." in import_review_cases.page_text(saved)
    assert essays == [essay]
    assert len(maths) == 1


# ------------------------------------------------------------------ a split row; the finished page


PRACTICE: Final = "Practice set due November 20."
"""A Math 8 note read as "Practice set", due November 20."""
TYPED_BACK: Final = "What you typed, as you sent it."
"""How a finished review's page starts the boxes it gives back to copy."""
MONDAY: Final = {"text": LATER_WEEK, "y": 150, "uncertain": None}
TUESDAY: Final = {"text": "Tuesday 11/17/2026", "y": 150, "uncertain": None}


UNSURE_WORDS: Final = [{"field": "instruction", "reason": "faint"}]
ODD: Final = "Do the odd problems."


def practice_shots(
    order: str,
    *,
    note_words: str | None = None,
    note_unsure: bool = False,
    school_words: tuple[str, str] = (ODD, ODD),
    school_unsure: bool = False,
) -> list[tuple[bytes, object]]:
    """Three screenshots of the later week: the Math 8 note listed under Monday 11/16 and under
    Tuesday 11/17, alone on its screenshot, and one school card "Practice set" under each of
    those days. The note names both cards, so with the row answered "These are different
    assignments" it joins neither and is a card of its own in the row. ``note_first`` uploads
    the note's screenshot before the school cards', ``note_last`` after them. The note's two
    cards read ``note_words`` as their instructions, the reader unsure of them with
    ``note_unsure``; the school cards read ``school_words``, Monday's then Tuesday's, the reader
    unsure of them with ``school_unsure``."""
    note = homework_answer(
        headings=[MONDAY, {**TUESDAY, "y": 300}],
        cards=[
            {
                **note_card("Math 8", PRACTICE, y_top),
                "instruction": note_words,
                "uncertain": UNSURE_WORDS if note_unsure else [],
            }
            for y_top in (200, 350)
        ],
    )
    cards = [
        homework_answer(
            headings=[day],
            cards=[
                homework_card(
                    course="Math 8",
                    title="Practice set",
                    instruction=words,
                    footer="Due (11/20/2026)",
                    y_top=200,
                    y_bottom=280,
                    uncertain=UNSURE_WORDS if school_unsure else [],
                )
            ],
        )
        for day, words in zip((MONDAY, TUESDAY), school_words, strict=True)
    ]
    answers = [note, *cards] if order == "note_first" else [*cards, note]
    return list(zip(import_review_cases.images(3), answers, strict=True))


def boxes_shown(page: str) -> list[str]:
    """The field of each class and title box the review form draws to type in, in page order."""
    names = re.findall(r'<input type="text" name="correct:([^"]+)"', review_form(page))
    return [json.loads(html.unescape(name))[1] for name in names]


def type_radios(page: str) -> list[str]:
    """The field of each "Homework or task?" radio the review form draws, once."""
    found = re.findall(r'<input type="radio" name="(answer:kind:[^"]+)"', review_form(page))
    return list(dict.fromkeys(html.unescape(name) for name in found))


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_same_on_a_split_row_s_note_leaves_the_school_cards_their_controls(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """The Math 8 note saved from the earlier week, then read again on a screenshot of its own
    beside two school cards of its title, one assigned Monday and one Tuesday, the row answered
    "These are different assignments" by the page's own radio and Keep these answers. Same for
    the note and a new assignment for each school card: whichever screenshot was uploaded
    first, the page draws "Homework or task?", and "Correct what was read" on a school card
    draws Class and Title. A title typed there and Task chosen, Review changes and Save add the
    two assignments with that title as tasks, each read back from the record and from its own
    page; the finished page gives nothing back to copy; the earlier assignment and its page are
    as they were."""
    earlier_week = homework_answer(
        headings=[{"text": FIRST_WEEK, "y": 150, "uncertain": None}],
        cards=[note_card("Math 8", PRACTICE, 200)],
    )
    with here(open_settings(tmp_path)) as browser:
        saved_card_of = later_week(browser, monkeypatch, earlier_week)
        first = followed(
            browser,
            send(
                browser,
                saved_card_of[0],
                page_post(saved_card_of[1], "save", tick=units_on(saved_card_of[1])),
            ),
        )
        [earlier] = of_class(browser, "Math 8")
        earlier_page = details(browser, earlier.assignment_id)
        draft_id, page = read_review(browser, monkeypatch, *practice_shots(order))
        page = answered(browser, draft_id, page)
        [row] = fields_named(review_form(page), "answer:split:")
        apart = {f"answer:split:{row}": json.dumps("split")}
        kept = send(browser, draft_id, page_post(page, "keep", choose=apart, tick=units_on(page)))
        assert kept.status_code in (200, 303), kept.text
        page = loaded(browser, draft_id)
        drawn = destinations_drawn(page)
        fields = list(dict.fromkeys(field for field, _, _, _ in drawn))
        [note] = [field for field in fields if "|note-" in field]
        school = [field for field in fields if field != note]
        choose = {
            field: value
            for field, value, _, _ in drawn
            if field == note and value and json.loads(value).get("same") is True
        }
        for slot, field in enumerate(school, 1):
            choose |= note_new(page, field, slot)
        page = followed(
            browser,
            send(browser, draft_id, page_post(page, "review", choose=choose, tick=units_on(page))),
        )
        chosen = page
        typed = {f"correct:{box_subject(page, 'title')}": "Practice set B"}
        page = opened_for_typing(browser, draft_id, page, typed)
        opened = page
        [kind] = type_radios(page)
        page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose={kind: "TASK"}, typed=typed, tick=units_on(page)),
            ),
        )
        reviewed = page
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = of_class(browser, "Math 8")
        added = [item for item in after if item.assignment_id != earlier.assignment_id]
        pages = [details(browser, item.assignment_id) for item in added]
        earlier_after = details(browser, earlier.assignment_id)

    assert says(first, imports.counted(1, 0, 0, 0)), import_review_cases.page_text(first)
    assert len(school) == 2
    assert len(choose) == 3
    assert SAME_LINE in import_review_cases.page_text(chosen)
    assert len(type_radios(chosen)) == 1
    assert boxes_shown(opened) == ["course", "title"]
    assert SAME_LINE in import_review_cases.page_text(reviewed)
    assert says(saved, imports.counted(2, 0, 1, 0)), import_review_cases.page_text(saved)
    assert TYPED_BACK not in import_review_cases.page_text(saved)
    assert sorted((item.title, item.kind.value, item.assigned_on) for item in added) == [
        ("Practice set B", "TASK", date(2026, 11, 16)),
        ("Practice set B", "TASK", date(2026, 11, 17)),
    ]
    assert all(says(found, "Practice set B") for found in pages)
    assert earlier in after
    assert earlier_after == earlier_page


def test_an_untouched_same_save_gives_nothing_back_to_copy(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later week's note answered Same with no box touched, Review changes and Save: the
    finished page counts the Essay as already up to date and gives no box back to copy, the
    class and title it carried hidden being as read."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(page, "review", choose=same_choice(page), tick=units_on(page)),
            ),
        )
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )

    text = import_review_cases.page_text(saved)
    assert says(saved, imports.counted(0, 0, 1, 0)), text
    assert TYPED_BACK not in text


def test_a_title_typed_before_same_is_given_back_to_copy_and_the_essay_is_unchanged(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A title typed on the note's card in the press that answers Same, then Save: Same writes
    none of it, so the finished page gives the typed title back to copy, and only it: the
    class, left as read, is not given back. The saved Essay is as it was."""
    with here(open_settings(tmp_path)) as browser:
        week_saved(browser, monkeypatch, SHORT)
        [essay] = of_class(browser, "English 8")
        draft_id, page = later_week(browser, monkeypatch, note_under(LATER_WEEK, SHORT))
        typed = {f"correct:{box_subject(page, 'title')}": "My typed title"}
        page = opened_for_typing(browser, draft_id, page, typed)
        page = followed(
            browser,
            send(
                browser,
                draft_id,
                page_post(
                    page, "review", choose=same_choice(page), typed=typed, tick=units_on(page)
                ),
            ),
        )
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        kept = of_class(browser, "English 8")

    text = import_review_cases.page_text(saved)
    assert says(saved, imports.counted(0, 0, 1, 0)), text
    assert TYPED_BACK in text
    assert "My typed title" in text.partition(TYPED_BACK)[2]
    assert "English 8" not in text.partition(TYPED_BACK)[2]
    assert kept == [essay]


NOTE_OWN: Final = "Show all your work."
SEVEN: Final = "Do problems 7 through 15 only."
HINT: Final = "or correct it under Correct what was read"
STILL_A_QUESTION: Final = "an assignment you ticked still has a question to answer"


def split_apart(
    browser: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    shots: list[tuple[bytes, object]],
    *,
    earlier_kind: str | None = None,
) -> tuple[str, str, Assignment]:
    """The earlier week's note saved, as ``earlier_kind`` chosen under its own Type where given,
    then the later week's screenshots read and their row answered "These are different
    assignments" and kept: the review, its page loaded afresh with the row's cards apart, and
    the earlier assignment."""
    earlier_week = homework_answer(
        headings=[{"text": FIRST_WEEK, "y": 150, "uncertain": None}],
        cards=[note_card("Math 8", PRACTICE, 200)],
    )
    draft_id, page = later_week(browser, monkeypatch, earlier_week)
    if earlier_kind:
        choose = dict.fromkeys(type_radios(page), earlier_kind)
        post = page_post(page, "review", choose=choose, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
    send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
    [earlier] = of_class(browser, "Math 8")
    draft_id, page = read_review(browser, monkeypatch, *shots)
    page = answered(browser, draft_id, page)
    [row] = fields_named(review_form(page), "answer:split:")
    apart = {f"answer:split:{row}": json.dumps("split")}
    kept = send(browser, draft_id, page_post(page, "keep", choose=apart, tick=units_on(page)))
    assert kept.status_code in (200, 303), kept.text
    return draft_id, loaded(browser, draft_id), earlier


def all_new(page: str) -> dict[str, str]:
    """New work chosen for every card the page asks where it goes, each in its own slot."""
    fields = list(dict.fromkeys(field for field, _, _, _ in destinations_drawn(page)))
    choose: dict[str, str] = {}
    for slot, field in enumerate(fields, 1):
        choose |= note_new(page, field, slot)
    return choose


def unsure_questions(page: str) -> list[tuple[str, bool, str]]:
    """Each "Confirm as read" question the review form draws, in page order: its field name,
    whether it is ticked, and its fieldset's text."""
    found = []
    for part in re.findall(
        r'<fieldset class="choice"[^>]*>.*?</fieldset>', review_form(page), re.S
    ):
        names = re.findall(r'name="(answer:confirm:[^"]+)"', part)
        if names:
            words = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", part))).strip()
            found.append((html.unescape(names[0]), " checked" in part, words))
    return found


def as_read(page: str, *, of_the_note: bool) -> dict[str, str]:
    """ "Confirm as read" ticked on each question of the note's own card, or on each other."""
    return {
        name: "as_read"
        for name, _, _ in unsure_questions(page)
        if ("|note-" in name) == of_the_note
    }


def words_saved(browser: TestClient, item: Assignment) -> str:
    """The school's words an assignment's own page shows."""
    text = import_review_cases.page_text(details(browser, item.assignment_id))
    return text.partition("From the school portal:")[2].partition("These are the school")[0].strip()


def later_saved(browser: TestClient, earlier: Assignment) -> dict[date | None, str]:
    """The school's words of each Math 8 assignment other than the earlier one, by the day it
    was assigned; the note's has none."""
    return {
        item.assigned_on: words_saved(browser, item)
        for item in of_class(browser, "Math 8")
        if item.assignment_id != earlier.assignment_id
    }


@pytest.mark.parametrize("order", ["note_first", "note_last"])
@pytest.mark.parametrize("edit", ["untouched", "edited"])
def test_a_split_row_s_note_is_asked_about_its_own_unsure_words_on_its_own_card(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str, edit: str
) -> None:
    """The note on its own card read instructions the reader wasn't sure of, and the school
    cards read theirs surely. Every card as new work, the school cards' Instructions box left
    as read or corrected: the note's question is on its own card, with "Confirm as read" alone,
    and stays open, so Review changes offers no Save and a Save sent anyway writes nothing.
    Confirmed on the page that refusal draws, Save adds three assignments: the note's holds its
    own words and the school cards' theirs, as read or as corrected. The same Save sent again
    adds nothing and the earlier assignment is as it was."""
    shots = practice_shots(order, note_words=NOTE_OWN, note_unsure=True)
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        earlier_page = details(browser, earlier.assignment_id)
        asked = unsure_questions(page)
        typed = {}
        if edit == "edited":
            typed = {f"correct:{box_subject(page, 'instruction:0')}": SEVEN}
            page = opened_for_typing(browser, draft_id, page, typed)
        post = page_post(page, "review", choose=all_new(page), typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        still = unsure_questions(page)
        before = dump(tmp_path)
        held = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        unwritten = tables_changed(before, dump(tmp_path))
        post = page_post(
            held,
            "review",
            choose=all_new(held) | as_read(held, of_the_note=True),
            typed=typed,
            tick=units_on(held),
        )
        page = followed(browser, send(browser, draft_id, post))
        answered_now = actions_of(page)
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        stored = later_saved(browser, earlier)
        count = len(of_class(browser, "Math 8"))
        send(browser, draft_id, sent)
        again = len(of_class(browser, "Math 8"))
        earlier_after = details(browser, earlier.assignment_id)

    [(name, ticked, words)] = asked
    assert "|note-" in name
    assert not ticked
    assert "Confirm as read" in words
    assert HINT not in words
    assert offered == ["review"]
    assert [(found, mark) for found, mark, _ in still] == [(name, False)]
    assert says(held, STILL_A_QUESTION), import_review_cases.page_text(held)
    assert unwritten <= REVIEW_TABLES, unwritten
    assert answered_now == ["save"]
    assert says(saved, imports.counted(3, 0, 0, 0)), import_review_cases.page_text(saved)
    assert TYPED_BACK not in import_review_cases.page_text(saved)
    school = SEVEN if edit == "edited" else ODD
    assert stored == {
        date(2026, 11, 16): school,
        date(2026, 11, 17): school,
        None: f"{PRACTICE} {NOTE_OWN}",
    }
    assert again == count == 4
    assert earlier_after == earlier_page


@pytest.mark.parametrize("order", ["note_first", "note_last"])
@pytest.mark.parametrize("answer", ["confirmed", "corrected"])
def test_unsure_school_words_beside_a_confirmed_note_wait_for_their_own_answer(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str, answer: str
) -> None:
    """The reader was unsure of the note's instructions and of the school cards'. With the
    note's question confirmed and the school cards' left open, Review changes offers no Save
    and a Save sent anyway writes nothing: the school cards' untouched box is no answer. Their
    question, on a school card, offers the correction beside "Confirm as read". Confirmed, or
    their box corrected, Save adds three assignments, each with its own words, and the same
    Save sent again adds nothing."""
    shots = practice_shots(order, note_words=NOTE_OWN, note_unsure=True, school_unsure=True)
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        asked = unsure_questions(page)
        choose = all_new(page) | as_read(page, of_the_note=True)
        post = page_post(page, "review", choose=choose, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        still = unsure_questions(page)
        before = dump(tmp_path)
        held = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        unwritten = tables_changed(before, dump(tmp_path))
        choose = all_new(held) | as_read(held, of_the_note=True)
        typed = {}
        page = held
        if answer == "confirmed":
            choose |= as_read(held, of_the_note=False)
        else:
            typed = {f"correct:{box_subject(held, 'instruction:0')}": SEVEN}
            page = opened_for_typing(browser, draft_id, held, typed)
        post = page_post(page, "review", choose=choose, typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        answered_now = actions_of(page)
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        stored = later_saved(browser, earlier)
        count = len(of_class(browser, "Math 8"))
        send(browser, draft_id, sent)
        again = len(of_class(browser, "Math 8"))

    assert sorted(("|note-" in name, HINT in words) for name, _, words in asked) == [
        (False, True),
        (True, False),
    ]
    assert offered == ["review"]
    assert sorted(("|note-" in name, ticked) for name, ticked, _ in still) == [
        (False, False),
        (True, True),
    ]
    assert says(held, STILL_A_QUESTION), import_review_cases.page_text(held)
    assert unwritten <= REVIEW_TABLES, unwritten
    assert answered_now == ["save"]
    assert says(saved, imports.counted(3, 0, 0, 0)), import_review_cases.page_text(saved)
    school = ODD if answer == "confirmed" else SEVEN
    assert stored == {
        date(2026, 11, 16): school,
        date(2026, 11, 17): school,
        None: f"{PRACTICE} {NOTE_OWN}",
    }
    assert again == count == 4


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_words_typed_into_a_blank_note_on_its_own_card_are_saved_and_not_given_back(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """The note's two cards read no instructions, the reader unsure of them, so each has an
    empty Instructions box. Words typed in both, every card as new work, Review changes and
    Save: the note's assignment holds the typed words, the school cards' hold their own, and
    the finished page gives nothing back to copy."""
    typed_words = "Quokka sentence typed for the note."
    shots = practice_shots(order, note_unsure=True)
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        opened = import_review_cases.every_card_open(browser, draft_id, page)
        boxes = [
            html.unescape(name)
            for name in re.findall(r'name="(correct:[^"]+)"', review_form(opened))
            if re.search(r"instruction:[0-9a-f]{64}:", html.unescape(name))
        ]
        typed = dict.fromkeys(dict.fromkeys(boxes), typed_words)
        page = opened_for_typing(browser, draft_id, page, typed)
        post = page_post(page, "review", choose=all_new(page), typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        stored = later_saved(browser, earlier)

    assert len(typed) == 2
    assert offered == ["save"]
    assert says(saved, imports.counted(3, 0, 0, 0)), import_review_cases.page_text(saved)
    assert TYPED_BACK not in import_review_cases.page_text(saved)
    assert typed_words in stored[None]
    assert stored[date(2026, 11, 16)] == stored[date(2026, 11, 17)] == ODD


def test_an_ordinary_row_s_unsure_instructions_offer_the_correction_beside_confirm_as_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One school card whose instructions the reader wasn't sure of: its question offers
    "Confirm as read" or the correction under "Correct what was read", where its Instructions
    box is."""
    card = homework_card(
        course="Math 8",
        title="Practice set",
        instruction=ODD,
        footer="Due (11/20/2026)",
        y_top=200,
        y_bottom=280,
        uncertain=UNSURE_WORDS,
    )
    shot = (import_review_cases.images(1)[0], homework_answer(headings=[MONDAY], cards=[card]))
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = read_review(browser, monkeypatch, shot)
        page = answered(browser, draft_id, page)
        asked = unsure_questions(page)
        box = box_subject(page, "instruction:0")

    [(_, ticked, words)] = asked
    assert not ticked
    assert HINT in words
    assert box


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_school_cards_of_a_split_row_with_different_words_each_save_their_own(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """Monday's school card reads one sentence and Tuesday's another, beside the note on its
    own card. Every card as new work and nothing typed, Save adds three assignments: Monday's
    holds Monday's words, Tuesday's holds Tuesday's and the note's its own. The same Save sent
    again adds nothing."""
    even = "Do the even problems."
    shots = practice_shots(order, note_words=NOTE_OWN, school_words=(ODD, even))
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        post = page_post(page, "review", choose=all_new(page), tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        stored = later_saved(browser, earlier)
        count = len(of_class(browser, "Math 8"))
        send(browser, draft_id, sent)
        again = len(of_class(browser, "Math 8"))

    assert offered == ["save"]
    assert says(saved, imports.counted(3, 0, 0, 0)), import_review_cases.page_text(saved)
    assert stored == {
        date(2026, 11, 16): ODD,
        date(2026, 11, 17): even,
        None: f"{PRACTICE} {NOTE_OWN}",
    }
    assert again == count == 4


TYPED_IN_THE_BLANK: Final = "Bring a ruler and a pencil."


def blank_boxes(browser: TestClient, draft_id: str, page: str) -> list[str]:
    """The field of each empty Instructions box of a card read with no words, once, in page
    order, with every card's corrections open."""
    opened = import_review_cases.every_card_open(browser, draft_id, page)
    names = [
        html.unescape(name) for name in re.findall(r'name="(correct:[^"]+)"', review_form(opened))
    ]
    return list(
        dict.fromkeys(name for name in names if re.search(r"instruction:[0-9a-f]{64}:", name))
    )


def note_read_two_ways(order: str, *, words_unsure: bool) -> list[tuple[bytes, object]]:
    """``practice_shots`` with the note read two ways on its screenshot: Monday's card reads
    "Practice set due" as its title and "November 20." as its instructions, the reader unsure of
    those words with ``words_unsure``; Tuesday's reads the whole sentence as its title and no
    instructions, the reader unsure of them, so it has an empty Instructions box."""
    shots = practice_shots(order)
    at = 0 if order == "note_first" else 2
    image, answer = shots[at]
    assert isinstance(answer, dict)
    part = {
        **note_card("Math 8", "Practice set due", 200),
        "instruction": "November 20.",
        "uncertain": UNSURE_WORDS if words_unsure else [],
    }
    whole = {**note_card("Math 8", PRACTICE, 350), "uncertain": UNSURE_WORDS}
    shots[at] = (image, {**answer, "cards": [part, whole]})
    return shots


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_filling_a_note_s_blank_box_leaves_its_unsure_words_to_be_confirmed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """The note on its own card is read two ways: one card read words the reader wasn't sure
    of, the other none. Its question offers "Confirm as read" alone, since typing can't answer
    for the words read. Words typed in the empty box and every card as new work: Review changes
    offers no Save, the question stays open and a Save sent anyway writes nothing. Confirmed on
    the page that refusal draws, Save adds three assignments, the note's holding its sentence
    and the typed words, with nothing given back to copy; the same Save sent again adds
    nothing."""
    shots = note_read_two_ways(order, words_unsure=True)
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        asked = unsure_questions(page)
        boxes = blank_boxes(browser, draft_id, page)
        typed = dict.fromkeys(boxes, TYPED_IN_THE_BLANK)
        page = opened_for_typing(browser, draft_id, page, typed)
        post = page_post(page, "review", choose=all_new(page), typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        still = unsure_questions(page)
        before = dump(tmp_path)
        held = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        unwritten = tables_changed(before, dump(tmp_path))
        post = page_post(
            held,
            "review",
            choose=all_new(held) | as_read(held, of_the_note=True),
            typed=typed,
            tick=units_on(held),
        )
        page = followed(browser, send(browser, draft_id, post))
        answered_now = actions_of(page)
        sent = page_post(page, "save", tick=units_on(page))
        saved = followed(browser, send(browser, draft_id, sent))
        stored = later_saved(browser, earlier)
        count = len(of_class(browser, "Math 8"))
        send(browser, draft_id, sent)
        again = len(of_class(browser, "Math 8"))

    [(name, ticked, words)] = asked
    assert "|note-" in name
    assert not ticked
    assert "Confirm as read" in words
    assert HINT not in words
    assert len(boxes) == 1
    assert offered == ["review"]
    assert [(found, mark) for found, mark, _ in still] == [(name, False)]
    assert says(held, STILL_A_QUESTION), import_review_cases.page_text(held)
    assert unwritten <= REVIEW_TABLES, unwritten
    assert answered_now == ["save"]
    assert says(saved, imports.counted(3, 0, 0, 0)), import_review_cases.page_text(saved)
    assert TYPED_BACK not in import_review_cases.page_text(saved)
    assert PRACTICE in stored[None]
    assert TYPED_IN_THE_BLANK in stored[None]
    assert stored[date(2026, 11, 16)] == stored[date(2026, 11, 17)] == ODD
    assert again == count == 4


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_filling_a_note_s_blank_box_is_enough_where_its_other_words_are_sure(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """The same note read two ways, the reader sure of the words one card read: its question
    offers the correction beside "Confirm as read". Words typed in the other card's empty box
    and every card as new work: Review changes offers Save with the question unticked, and Save
    adds three assignments, the note's holding its sentence and the typed words, with nothing
    given back to copy."""
    shots = note_read_two_ways(order, words_unsure=False)
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        asked = unsure_questions(page)
        boxes = blank_boxes(browser, draft_id, page)
        typed = dict.fromkeys(boxes, TYPED_IN_THE_BLANK)
        page = opened_for_typing(browser, draft_id, page, typed)
        post = page_post(page, "review", choose=all_new(page), typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        ticks = [ticked for _, ticked, _ in unsure_questions(page)]
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        stored = later_saved(browser, earlier)

    [(name, _, words)] = asked
    assert "|note-" in name
    assert HINT in words
    assert len(boxes) == 1
    assert offered == ["save"]
    assert ticks == [False]
    assert says(saved, imports.counted(3, 0, 0, 0)), import_review_cases.page_text(saved)
    assert TYPED_BACK not in import_review_cases.page_text(saved)
    assert PRACTICE in stored[None]
    assert TYPED_IN_THE_BLANK in stored[None]
    assert stored[date(2026, 11, 16)] == stored[date(2026, 11, 17)] == ODD


@pytest.mark.parametrize("order", ["note_first", "note_last"])
@pytest.mark.parametrize("note_goes", ["same", "new"])
def test_the_school_cards_words_typed_into_a_blank_note_are_given_back_only_where_unsaved(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str, note_goes: str
) -> None:
    """The note's two cards read no instructions, the reader unsure of them, and the parent
    types into both empty boxes the very words the school cards read. With Same for the note,
    nothing is written for it, so the finished page gives the typing back to copy although the
    school assignments hold those words, and the earlier assignment is as it was. With new work
    for the note, its assignment holds the words and nothing is given back."""
    shots = practice_shots(order, note_unsure=True)
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        earlier_page = details(browser, earlier.assignment_id)
        choose = all_new(page)
        if note_goes == "same":
            drawn = destinations_drawn(page)
            choose |= {
                field: value
                for field, value, _, _ in drawn
                if "|note-" in field and value and json.loads(value).get("same") is True
            }
        boxes = blank_boxes(browser, draft_id, page)
        typed = dict.fromkeys(boxes, ODD)
        page = opened_for_typing(browser, draft_id, page, typed)
        post = page_post(page, "review", choose=choose, typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        stored = later_saved(browser, earlier)
        earlier_after = details(browser, earlier.assignment_id)

    text = import_review_cases.page_text(saved)
    assert len(boxes) == 2
    assert offered == ["save"]
    assert stored[date(2026, 11, 16)] == stored[date(2026, 11, 17)] == ODD
    assert earlier_after == earlier_page
    if note_goes == "same":
        assert says(saved, imports.counted(2, 0, 1, 0)), text
        assert None not in stored
        assert text.partition(TYPED_BACK)[2].count(ODD) == 2
    else:
        assert says(saved, imports.counted(3, 0, 0, 0)), text
        assert TYPED_BACK not in text
        assert ODD in stored[None]


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_answering_one_of_two_notes_on_their_own_cards_leaves_the_other_s_question_open(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """Two notes of the school cards' title, each listed under Monday and under Tuesday with no
    instructions the reader was sure of, are each a card of their own in the split row, each
    with its own question and empty boxes. Words typed in the first note's boxes only: Review
    changes offers no Save and a Save sent anyway writes nothing, the second note's question
    being open. Its boxes filled too, Save adds four assignments. Reopened, exactly one holds
    the November 20 note's sentence, with the words typed for the first note and not the
    second's, and exactly one the Friday note's, with the second's and not the first's."""
    other = "Practice set due Friday, show your work."
    shots = practice_shots(order)
    at = 0 if order == "note_first" else 2
    image, answer = shots[at]
    assert isinstance(answer, dict)
    cards = [
        {**note_card("Math 8", words, y_top), "uncertain": UNSURE_WORDS}
        for words, y_top in ((PRACTICE, 200), (other, 280), (PRACTICE, 450), (other, 530))
    ]
    shots[at] = (image, {**answer, "headings": [MONDAY, {**TUESDAY, "y": 400}], "cards": cards})
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, shots)
        asked = [name for name, _, _ in unsure_questions(page)]
        boxes = blank_boxes(browser, draft_id, page)
        # A box's field ends with its card's place on the screenshot: the first note's cards
        # are the first and the third there.
        first = [box for box in boxes if box.endswith((':0"]', ':2"]'))]
        second = [box for box in boxes if box not in first]
        typed = dict.fromkeys(first, "Words for the first note.")
        page = opened_for_typing(browser, draft_id, page, typed)
        post = page_post(page, "review", choose=all_new(page), typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        offered = actions_of(page)
        before = dump(tmp_path)
        held = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        unwritten = tables_changed(before, dump(tmp_path))
        typed |= dict.fromkeys(second, "Words for the second note.")
        page = opened_for_typing(browser, draft_id, held, typed)
        post = page_post(page, "review", choose=all_new(page), typed=typed, tick=units_on(page))
        page = followed(browser, send(browser, draft_id, post))
        answered_now = actions_of(page)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        reopened = [
            words_saved(browser, item)
            for item in of_class(browser, "Math 8")
            if item.assignment_id != earlier.assignment_id
        ]

    assert len(asked) == 2
    assert all("|note-" in name for name in asked)
    assert len(boxes) == 4
    assert len(first) == len(second) == 2
    assert offered == ["review"]
    assert says(held, STILL_A_QUESTION), import_review_cases.page_text(held)
    assert unwritten <= REVIEW_TABLES, unwritten
    assert answered_now == ["save"]
    assert says(saved, imports.counted(4, 0, 0, 0)), import_review_cases.page_text(saved)
    assert TYPED_BACK not in import_review_cases.page_text(saved)
    # Each note's assignment is told by the note's own sentence, wherever it is listed.
    [november] = [words for words in reopened if PRACTICE in words]
    [friday] = [words for words in reopened if other in words]
    assert "Words for the first note." in november
    assert "Words for the second note." not in november
    assert "Words for the second note." in friday
    assert "Words for the first note." not in friday


# ------------------------------------------------------------------ the Type line beside Same


KIND_FIRST: Final = "Answer “Homework or task for"
"""How a line under a Type starts when it sends the reader to a destination's kind question."""
NOTE_UNCHANGED: Final = f"Fri 11/20: {SAME_LINE}"
"""The line under the row's Type for the note answered Same, led by its date as each line of a
row of several cards is: what the note does, whatever kind another card of the row writes."""
TYPE_NOTE: Final = re.compile(r'<p class="note">(.*?)</p>', re.S)
UNDER_A_TYPE: Final = re.compile(
    r'((?:<p class="note">(?:(?!</p>).)*</p>\s*)+)<label><input type="radio" name="answer:kind:',
    re.S,
)
KIND_ASKED: Final = re.compile(
    r'<fieldset class="choice" id="(ask-\d+)"[^>]*>\s*<legend>Homework or task for ', re.S
)


def lines_under_types(page: str) -> list[tuple[str, str]]:
    """Each line the review form draws under a "Homework or task?" choice, between its legend
    and its first radio, in page order: its words, single-spaced, and the anchor it links to,
    empty where it is no link."""
    out = []
    for drawn in UNDER_A_TYPE.findall(review_form(page)):
        for inner in TYPE_NOTE.findall(drawn):
            words = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
            link = re.search(r'<a href="#([^"]+)"', inner)
            out.append((words, "" if link is None else link.group(1)))
    return out


def kind_questions_drawn(page: str) -> list[str]:
    """The anchor of each "Homework or task for ...?" question the review form draws."""
    return KIND_ASKED.findall(html.unescape(review_form(page)))


def same_and_task(
    browser: TestClient,
    draft_id: str,
    page: str,
    *,
    monday_to_the_saved: bool,
    kind: str = "TASK",
) -> str:
    """The split row's note answered Same and its school cards sent to new assignments, or
    Monday's to the saved assignment with ``monday_to_the_saved``, by the page's own radios and
    Review changes; then Task, or ``kind``, chosen under the row's Type and Review changes: that
    page."""
    drawn = destinations_drawn(page)
    fields = list(dict.fromkeys(field for field, _, _, _ in drawn))
    [note] = [field for field in fields if "|note-" in field]
    school = [field for field in fields if field != note]
    choose = {
        field: value
        for field, value, _, _ in drawn
        if field == note and value and json.loads(value).get("same") is True
    }
    for slot, field in enumerate(school, 1):
        choose |= note_new(page, field, slot)
    if monday_to_the_saved:
        [saved] = [
            value
            for field, value, _, _ in drawn
            if field == school[0] and value and set(json.loads(value)) == {"existing"}
        ]
        choose[school[0]] = saved
    assert len(choose) == 3
    post = page_post(page, "review", choose=choose, tick=units_on(page))
    page = followed(browser, send(browser, draft_id, post))
    [row_type] = type_radios(page)[:1]
    post = page_post(page, "review", choose={row_type: kind}, tick=units_on(page))
    return followed(browser, send(browser, draft_id, post))


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_task_chosen_beside_a_same_note_names_no_kind_question_the_page_does_not_draw(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """The Math 8 note saved from the earlier week as homework, then read again on a screenshot
    of its own beside two school cards of its title, the row's cards apart. Same for the note,
    a new assignment for each school card and Task chosen under the row's Type: whichever
    screenshot was uploaded first, the page draws no "Homework or task for ...?" question and
    no line under the Type sends the reader to one. The note's line says it leaves the saved
    assignment unchanged, and each school card's line says a task, her choice. Save is offered, and
    that one Save adds the two school cards as tasks, each read back from the record, and
    leaves the earlier assignment and its page as they were."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, practice_shots(order))
        earlier_page = details(browser, earlier.assignment_id)
        page = same_and_task(browser, draft_id, page, monday_to_the_saved=False)
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = of_class(browser, "Math 8")
        earlier_after = details(browser, earlier.assignment_id)

    lines = lines_under_types(page)
    assert earlier.kind.value == "HOMEWORK"
    assert kind_questions_drawn(page) == []
    assert [words for words, _ in lines if KIND_FIRST in words] == []
    assert sorted(lines) == [
        (NOTE_UNCHANGED, ""),
        ("Mon 11/16: Saving now: a task, your choice.", ""),
        ("Tue 11/17: Saving now: a task, your choice.", ""),
    ]
    assert SAME_LINE in import_review_cases.page_text(page)
    assert actions_of(page) == ["save"]
    assert says(saved, imports.counted(2, 0, 1, 0)), import_review_cases.page_text(saved)
    added = [item for item in after if item.assignment_id != earlier.assignment_id]
    assert sorted((item.title, item.kind.value, item.assigned_on) for item in added) == [
        ("Practice set", "TASK", date(2026, 11, 16)),
        ("Practice set", "TASK", date(2026, 11, 17)),
    ]
    assert earlier in after
    assert earlier_after == earlier_page


@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_a_school_card_sent_to_the_saved_homework_as_a_task_keeps_its_kind_question_linked(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str
) -> None:
    """The same row with the note answered Same, Monday's school card sent to the saved
    homework, Tuesday's to a new assignment and Task chosen under the row's Type. The saved
    assignment is homework and Monday's card would make it a task, so the page draws "Homework
    or task for ...?" once, and Monday's line under the Type names that question and links to
    it. The note's line names no question: it says the note leaves the saved assignment
    unchanged. Tuesday's says a task, her choice."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(browser, monkeypatch, practice_shots(order))
        page = same_and_task(browser, draft_id, page, monday_to_the_saved=True)

    lines = lines_under_types(page)
    [asked] = kind_questions_drawn(page)
    assert earlier.kind.value == "HOMEWORK"
    [(first, target)] = [line for line in lines if KIND_FIRST in line[0]]
    assert first.startswith(f"Mon 11/16: {KIND_FIRST} Practice set, due Fri 11/20")
    assert first.endswith("?” first.")
    assert target == asked
    assert sorted(line for line in lines if KIND_FIRST not in line[0]) == [
        (NOTE_UNCHANGED, ""),
        ("Tue 11/17: Saving now: a task, your choice.", ""),
    ]


ASKED_INPUT: Final = re.compile(
    r'<input type="(?:radio|checkbox)" name="(answer:(?:kind|instructions):[^"]*)" value="([^"]*)"'
)


def destination_answers(page: str, kind: str) -> dict[str, str]:
    """The answers the page offers for the saved assignment a school card goes to: ``kind`` for
    its "Homework or task for ...?" question and, where it asks which instructions apply, the
    first one listed."""
    drawn = [
        (html.unescape(name), html.unescape(value))
        for name, value in ASKED_INPUT.findall(review_form(page))
    ]
    choose = dict.fromkeys((name for name, _ in drawn if name.startswith("answer:kind:[")), kind)
    for name, value in drawn:
        if name.startswith("answer:instructions:"):
            choose.setdefault(name, value)
    return choose


KINDS_APART: Final = {
    "homework_to_task": ("HOMEWORK", "TASK", "a task"),
    "task_to_homework": ("TASK", "HOMEWORK", "homework"),
}


@pytest.mark.parametrize("change", list(KINDS_APART))
@pytest.mark.parametrize("order", ["note_first", "note_last"])
def test_a_same_note_says_what_it_does_while_another_card_changes_the_saved_kind(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, order: str, change: str
) -> None:
    """The earlier note saved as homework, or as a task, and the later row with the note
    answered Same, Monday's school card sent to that saved assignment, Tuesday's to a new one
    and the other kind chosen under the row's Type. While the saved assignment's "Homework or
    task for ...?" waits, Monday's line links to it; answered with the other kind, Monday's
    line says that kind, her choice. On both pages the note's line says only that the note
    leaves the saved assignment unchanged, and names no kind. One Save then leaves the saved
    assignment with the kind chosen, read back from the record, and adds Tuesday's card with
    that kind."""
    saved_as, chosen, word = KINDS_APART[change]
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, earlier = split_apart(
            browser, monkeypatch, practice_shots(order), earlier_kind=saved_as
        )
        asked = same_and_task(browser, draft_id, page, monday_to_the_saved=True, kind=chosen)
        page = asked
        # The kind first, then any question it brings: each answered on the page that draws it.
        for _ in range(2):
            post = page_post(
                page, "review", choose=destination_answers(page, chosen), tick=units_on(page)
            )
            page = followed(browser, send(browser, draft_id, post))
        saved = followed(
            browser, send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
        )
        after = of_class(browser, "Math 8")

    assert earlier.kind.value == saved_as
    [question] = kind_questions_drawn(asked)
    waiting = lines_under_types(asked)
    [(first, target)] = [line for line in waiting if KIND_FIRST in line[0]]
    assert first.startswith(f"Mon 11/16: {KIND_FIRST} Practice set, due Fri 11/20")
    assert target == question
    assert (NOTE_UNCHANGED, "") in waiting
    assert sorted(lines_under_types(page)) == [
        (NOTE_UNCHANGED, ""),
        (f"Mon 11/16: Saving now: {word}, your choice.", ""),
        (f"Tue 11/17: Saving now: {word}, your choice.", ""),
    ]
    assert actions_of(page) == ["save"]
    assert says(saved, imports.counted(1, 1, 1, 0)), import_review_cases.page_text(saved)
    [kept] = [item for item in after if item.assignment_id == earlier.assignment_id]
    [added] = [item for item in after if item.assignment_id != earlier.assignment_id]
    assert kept.kind.value == chosen
    assert (added.kind.value, added.assigned_on) == (chosen, date(2026, 11, 17))
