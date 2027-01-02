# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the pages of the homework check-in, with scripts off: every press is a plain
form post built from the fields the page drew, and the tables are read back after it."""

import hashlib
import json
import pathlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from jinja2 import Environment

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.routes.student import BAD_RETURN
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.check_in import CheckInStore
from blossom.stores.check_in_saves import CheckInSaves
from blossom.stores.project_state import Assignment
from blossom.templating import page_templates
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    SetClock,
    fixture_settings,
    one_word,
    signed_in,
    state_of,
    store_of,
    with_clock,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
TUESDAY = date(2026, 12, 15)
SATURDAY = date(2026, 12, 19)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
ROUTES = (
    ("GET", "/student/check-in"),
    ("GET", "/student/check-in/status"),
    ("POST", "/student/check-in/remind"),
    ("POST", "/student/check-in/test"),
    ("POST", "/student/check-in/stop"),
    ("POST", "/student/check-in/page"),
    ("POST", "/student/check-in/save"),
    ("POST", "/student/check-in/finish"),
    ("POST", "/student/check-in/outcome"),
    ("POST", "/student/check-in/stop-save"),
    ("POST", "/student/check-in/undo"),
    ("GET", "/student/check-in/homework/assignment-made-up-fractions"),
    ("GET", "/student/check-in/script.js"),
    ("GET", "/student/check-in/style.css"),
)
"""Every address the trial adds, with its method."""
CARD_PRESSES = ("page", "save", "outcome", "stop-save")
"""The addresses a card's own form is sent to, under the check-in's own."""
GUARD = (
    '{% if check_in is defined and check_in %}{% with part = "top" %}'
    '{% include "student_check_in.html" %}{% endwith %}{% with part = "reminders" %}'
    '{% include "student_check_in.html" %}{% endwith %}{% endif %}'
)
"""The one guarded line her week's template includes the check-in's two parts by, whole."""
WEEK_TEMPLATE_WITHOUT_THE_GUARDS = (
    "235ddb6a9130714064559b8f0d45dca4a0ae19e8534baffbdb856167160458d9"
)
"""The SHA-256 of her week's template with the guarded line taken out."""
NEW_MARKUP = ("check-in", "check_in", "Reminders", "reminders", "Remind me", "script.js")
"""Ids, classes, words and tags only the trial writes."""
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a press of these pages may touch: the check-in's four and her two chains."""
ENTER = ""
"""The name the first button of a card's form is read by: it has none, and Enter in any
field of the form presses it."""


def work(name: str, title: str, course: str, due: date | None) -> Assignment:
    """One made-up assignment of Wren's."""
    return Assignment(
        assignment_id=f"assignment-made-up-{name}",
        course=course,
        title=title,
        due_date=due,
        dependencies=[],
        reported_submission_status="not_started",
    )


MATH = work("fractions", "Fractions practice sheet", "Math", TODAY)
HISTORY = work("timeline", "Bronze age timeline", "History", TUESDAY)
SPELLING = work("spelling", "Spelling list", "English", date(2026, 12, 18))
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))


@dataclass
class Sheet:
    """One form of a page as a browser holds it: where it goes, what it would send as it
    stands, every control's name, and each button by the name it is read by."""

    action: str = ""
    sent: dict[str, str] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)
    buttons: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)


class _Forms(HTMLParser):
    """Reads a page's forms the way a browser does: a control belongs to the form it
    names, or to the one it is inside."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[str, Sheet] = {}
        self._inside: str | None = None
        self._count = 0
        self._button: tuple[str, str, str, str | None, str | None] | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._count += 1
            self._inside = given.get("id") or f"#{self._count}"
            self.forms.setdefault(self._inside, Sheet()).action = given.get("action", "")
            return
        owner = given.get("form") or self._inside
        if owner is None:
            return
        sheet = self.forms.setdefault(owner, Sheet())
        if tag == "input" and "name" in given:
            sheet.names.add(given["name"])
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                sheet.sent[given["name"]] = given.get("value", "")
        elif tag == "button":
            self._button = (
                owner,
                given.get("name", ""),
                given.get("value", ""),
                given.get("formaction"),
                given.get("aria-label"),
            )
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = None
        elif tag == "button" and self._button is not None:
            owner, name, value, formaction, label = self._button
            said = label or " ".join(" ".join(self._text).split())
            self.forms[owner].buttons[said] = (name, value, formaction)
            self._button = None


def sheet(page: Response | str, button: str = "Save") -> Sheet:
    """The form of a page that holds the button read as ``button``: a card's own, unless
    another button is named."""
    reader = _Forms()
    reader.feed(page if isinstance(page, str) else page.text)
    found = [one for one in reader.forms.values() if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in reader.forms.values()])
    return found[0]


def press(
    client: TestClient,
    form: Sheet,
    button: str,
    *,
    tick: tuple[str, ...] = (),
    untick: tuple[str, ...] = (),
    choose: dict[str, str] | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked or emptied and these answers chosen, each of which
    must be a control the page drew."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *untick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    for one in untick:
        data.pop(one, None)
    data.update(choose or {})
    if name:
        data[name] = value
    return client.post(formaction or form.action, data=data, headers=PAGE)


def trial_settings() -> Settings:
    """A trial copy's settings on the pinned Monday."""
    return fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )


def device(app: object, passphrase: str | None = HERS) -> TestClient:
    """One more device on a running trial copy, signed in with ``passphrase`` unless none."""
    client = TestClient(
        app,  # type: ignore[arg-type]
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    if passphrase is not None:
        signed_in(client, passphrase)
    return client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM with her signed in and four made-up assignments:
    Math at Not yet, History and Spelling with no update, Science Done and still to turn
    in."""
    with device(create_app(trial_settings()), None) as client:
        signed_in(client, HERS)
        records = store_of(client)
        records.upsert_assignments([MATH, HISTORY, SPELLING, SCIENCE])
        before = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
        friday = date(2026, 12, 11)
        records.report_status(
            MATH.assignment_id, "not_yet", None, expected_head=None, now=before, today=friday
        )
        records.report_status(
            SCIENCE.assignment_id, "done", None, expected_head=None, now=before, today=friday
        )
        records.record_hand_in(
            SCIENCE.assignment_id,
            "needs_hand_in",
            None,
            None,
            expected_head=None,
            now=before,
            today=friday,
        )
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running trial copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def everything_kept(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a press could have written, for a before and after
    comparison."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


def card(client: TestClient, item: Assignment) -> Response:
    """One homework's card, opened as its row opens it."""
    page = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return page


def said(page: Response) -> str:
    """The words of the check-in's part of a page."""
    return words(page.text[page.text.index('class="check-in"') :])


def test_done_alone_is_one_work_report_and_the_same_form_sent_again_writes_nothing_more(
    hers: TestClient,
) -> None:
    form = sheet(card(hers, HISTORY))
    saved = press(hers, form, "Save", tick=("f",))
    assert saved.status_code == 303
    assert saved.headers["location"] == f"{HOME}?saved={form.sent['key']}"
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], [])
    assert saves(hers).record(TODAY) is None
    line = said(hers.get(saved.headers["location"], headers=PAGE))
    assert "Saved: Bronze age timeline Done Undo" in line
    after = everything_kept(hers)
    repeated = press(hers, form, "Save", tick=("f",))
    assert repeated.headers["location"] == saved.headers["location"]
    assert everything_kept(hers) == after


def test_a_quick_yes_left_behind_by_an_untick_is_dropped_and_blocks_the_save(
    hers: TestClient,
) -> None:
    before = everything_kept(hers)
    refused = press(hers, sheet(card(hers, HISTORY)), "Save", choose={"q": "turned_in"})
    assert refused.status_code == 422
    assert routes.NOTHING_YET in unescape(refused.text)
    assert everything_kept(hers) == before
    again = sheet(refused)
    assert again.sent["q"] == "turned_in"
    saved = press(hers, again, "Save", untick=("q",), choose={"m": "turned_in"})
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == ([], ["turned_in"])


def test_finished_and_not_finished_together_save_nothing_and_ask_for_one(hers: TestClient) -> None:
    before = everything_kept(hers)
    refused = press(hers, sheet(card(hers, HISTORY)), "Save", tick=("f", "n"))
    assert refused.status_code == 422
    assert "Pick one: finished or not finished." in said(refused)
    assert everything_kept(hers) == before
    again = sheet(refused)
    assert (again.sent["f"], again.sent["n"]) == ("1", "1")
    saved = press(hers, again, "Save", untick=("f",))
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["not_yet"], [])


def test_two_turn_in_answers_together_save_nothing_and_ask_for_one(hers: TestClient) -> None:
    before = everything_kept(hers)
    both = {"q": "turned_in", "m": "not_required"}
    refused = press(hers, sheet(card(hers, HISTORY)), "Save", tick=("f",), choose=both)
    assert refused.status_code == 422
    assert "Pick one turn-in answer." in said(refused)
    assert everything_kept(hers) == before
    saved = press(hers, sheet(refused), "Save", untick=("m",))
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], ["turned_in"])


def test_unticking_a_saved_done_writes_not_yet_and_leaves_still_to_turn_in(
    hers: TestClient,
) -> None:
    form = sheet(card(hers, SCIENCE))
    assert form.sent["f"] == "1"
    assert form.sent["q"] == "needs_hand_in"
    saved = press(hers, form, "Save", untick=("f",))
    assert saved.status_code == 303
    assert reports(hers, SCIENCE) == ["done", "not_yet"]
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in"]
    line = said(hers.get(saved.headers["location"], headers=PAGE))
    assert "Saved: Plant growth notes Not yet, Still to turn in Undo" in line


def test_science_to_not_sure_comes_off_the_turn_in_list_and_undo_puts_it_back(
    hers: TestClient,
) -> None:
    drawn = press(hers, sheet(card(hers, SCIENCE)), "Clear turn-in answer")
    cleared = sheet(drawn)
    assert cleared.sent["f"] == "1"
    assert "q" not in cleared.sent
    shown = press(hers, cleared, ENTER, choose={"m": "unknown"})
    assert routes.OFF_THE_LIST in said(shown)
    saved = press(hers, sheet(shown), "Save")
    assert saved.status_code == 303
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in", "unknown"]
    assert reports(hers, SCIENCE) == ["done"]
    line = hers.get(saved.headers["location"], headers=PAGE)
    assert "Saved: Plant growth notes Done, Not sure Undo" in said(line)
    name = "Undo: Plant growth notes"
    undone = press(hers, sheet(line, name), name)
    assert undone.status_code == 303
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in", "unknown", "needs_hand_in"]
    assert saves(hers).record(TODAY) is None
    after = hers.get(undone.headers["location"], headers=PAGE)
    assert "Undone: Plant growth notes Done, Still to turn in" in said(after)
    assert name not in after.text
    again = press(hers, sheet(line, name), name)
    assert again.status_code == 303
    assert len(hand_ins(hers, SCIENCE)) == 3


def test_not_finished_yet_is_one_not_yet_report_and_not_sure_stays_not_sure(
    hers: TestClient,
) -> None:
    saved = press(hers, sheet(card(hers, HISTORY)), "Save", tick=("n",))
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["not_yet"], [])
    saved = press(hers, sheet(card(hers, SPELLING)), "Save", tick=("f",), choose={"m": "unknown"})
    assert saved.status_code == 303
    assert (reports(hers, SPELLING), hand_ins(hers, SPELLING)) == (["done"], ["unknown"])
    again = card(hers, SPELLING)
    form = sheet(again)
    assert form.sent["q"] == "unknown"
    assert "m" not in form.sent
    assert 'name="m" value="unknown"' not in again.text
    assert "Saved: Done, Not sure" in said(again)
    assert press(hers, form, "Save").status_code == 422
    assert hand_ins(hers, SPELLING) == ["unknown"]


def test_tick_yes_then_clear_saves_done_only(hers: TestClient) -> None:
    form = sheet(card(hers, HISTORY))
    cleared = sheet(
        press(hers, form, "Clear turn-in answer", tick=("f",), choose={"q": "turned_in"})
    )
    assert cleared.sent["f"] == "1"
    assert not {"q", "m"} & cleared.sent.keys()
    saved = press(hers, cleared, "Save")
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], [])


def test_what_a_save_and_a_check_in_wrote_is_there_after_the_copy_is_started_again() -> None:
    settings = trial_settings()
    with device(create_app(settings), None) as first:
        signed_in(first, HERS)
        store_of(first).upsert_assignments([HISTORY])
        with_real_clock(first, SetClock(TODAY, AT_403))
        form = sheet(card(first, HISTORY))
        saved = press(first, form, "Save", tick=("f",), choose={"q": "turned_in"})
        assert saved.status_code == 303
        finish = sheet(first.get(HOME, headers=PAGE), routes.FINISH)
        assert press(first, finish, routes.FINISH).status_code == 303
        wrote = everything_kept(first)
    with device(create_app(settings), None) as again:
        signed_in(again, HERS)
        assert (reports(again, HISTORY), hand_ins(again, HISTORY)) == (["done"], ["turned_in"])
        assert everything_kept(again) == wrote
        record = saves(again).record(TODAY)
        assert record is not None
        assert record.checked_in_at == AT_403
        assert routes.CHECKED_IN_TITLE in unescape(again.get(HOME, headers=PAGE).text)
        line = said(again.get(saved.headers["location"], headers=PAGE))
        assert "Saved: Bronze age timeline Done, Turned in" in line
        repeated = press(again, form, "Save", tick=("f",), choose={"q": "turned_in"})
        assert repeated.headers["location"] == saved.headers["location"]
        assert everything_kept(again) == wrote


def test_enter_in_a_cards_form_only_draws_the_same_card_again(hers: TestClient) -> None:
    page = card(hers, HISTORY)
    form = page.text[page.text.index('class="check-in-form"') :]
    first = form[form.index("<button") : form.index("</button>")]
    assert first == (
        '<button type="submit" name="go" value="keep" class="visually-hidden"'
        ' tabindex="-1" aria-hidden="true">'
    )
    after = form[form.index("</button>") + 9 :]
    assert "&lt; Back" in after[after.index("<button") : after.index("</button>")]
    before = everything_kept(hers)
    drawn = press(hers, sheet(page), ENTER, tick=("f",), choose={"q": "turned_in"})
    assert drawn.status_code == 200
    again = sheet(drawn)
    assert (again.sent["f"], again.sent["q"]) == ("1", "turned_in")
    assert again.sent["key"] == sheet(page).sent["key"]
    assert everything_kept(hers) == before


def test_a_dropped_answer_keeps_the_save_and_the_same_form_then_gets_its_line(
    hers: TestClient,
) -> None:
    form = sheet(card(hers, HISTORY))
    kept(hers).drop_next_response()
    answered = press(hers, form, "Save", tick=("f",))
    assert answered.status_code == 503
    assert routes.DROPPED in unescape(answered.text)
    assert f'<a href="{WEEK}">Back to my week</a>' in answered.text
    assert reports(hers, HISTORY) == ["done"]
    assert saves(hers).record(TODAY) is None
    after = everything_kept(hers)
    again = press(hers, form, "Save", tick=("f",))
    assert (again.status_code, again.headers["location"]) == (
        303,
        f"{HOME}?saved={form.sent['key']}",
    )
    assert everything_kept(hers) == after


def test_a_card_saved_on_a_weekend_is_stored_and_checks_nobody_in(hers: TestClient) -> None:
    with_clock(hers, SetClock(SATURDAY, AT_403))
    weekend = hers.get(HOME, headers=PAGE)
    assert weekend.status_code == 200
    assert routes.ALL_GOOD not in weekend.text
    assert one_word(routes.FINISH) not in weekend.text
    saved = press(hers, sheet(card(hers, HISTORY)), "Save", tick=("f",))
    assert saved.status_code == 303
    assert reports(hers, HISTORY) == ["done"]
    assert everything_kept(hers)["check_in_records"] == []
    line = hers.get(saved.headers["location"], headers=PAGE)
    assert "Saved: Bronze age timeline" in said(line)
    assert routes.CHECKED_IN_TITLE not in unescape(line.text)
    assert one_word(routes.FINISH) not in line.text


def test_the_help_and_the_fold_are_native_and_a_card_has_one_save(hers: TestClient) -> None:
    drawn = card(hers, SPELLING).text
    assert '<details class="help"><summary aria-label="Help">?</summary>' in drawn
    assert drawn.count('<details class="more"') == 1
    assert "<summary><span>More</span></summary>" in drawn
    assert drawn.count(">Save</button>") == 1
    assert "disabled" not in drawn


def test_a_hostile_form_is_refused_and_never_an_error(hers: TestClient) -> None:
    good = sheet(card(hers, HISTORY)).sent
    listed = sheet(hers.get(HOME, headers=PAGE), routes.ALL_GOOD).sent
    name = MATH.assignment_id
    before = everything_kept(hers)
    hostile = [
        {"key": "k" * 5000},
        {"day": "2026-12-14T00:00"},
        {"go": "leave." + "x" * 5000},
        {"q": "done"},
        {"f": "2"},
        {"seen": "s" * 5000},
        {"work_head": ""},
        {"assignment": ""},
        {"unknown": "1"},
    ]
    for change in hostile:
        for path in CARD_PRESSES:
            answered = hers.post(f"{HOME}/{path}", data={**good, **change}, headers=PAGE)
            assert answered.status_code == 422, (path, change)
            assert 'class="check-in"' not in answered.text
    for rows in (
        json.dumps([[name]]),
        json.dumps([{name: 1}]),
        json.dumps([[[name], None, None, "s"]]),
        "[" * 5000,
        "[[1e999]]",
    ):
        answered = hers.post(f"{HOME}/finish", data={**listed, "rows": rows}, headers=PAGE)
        assert answered.status_code == 422, rows
        assert 'class="check-in"' not in answered.text
    typed = {"Content-Type": "application/x-www-form-urlencoded", **PAGE}
    bodies = {
        "a body past the bound": urlencode({**good, "seen": "a" * (routes.BODY_BYTES + 1)}),
        "a field twice": urlencode(good) + "&day=2026-12-14",
        "a field past its bound": urlencode({**good, "seen": "a" * (routes.ROWS_BYTES + 1)}),
    }
    for path in (*CARD_PRESSES, "finish", "undo"):
        for what, body in bodies.items():
            answered = hers.post(f"{HOME}/{path}", content=body.encode(), headers=typed)
            assert 400 <= answered.status_code < 500, (path, what)
            assert answered.status_code not in (401, 403, 404, 405), (path, what)
            assert 'class="check-in"' not in answered.text, (path, what)
        upload = hers.post(f"{HOME}/{path}", files={"seen": ("seen.txt", b"words")}, headers=PAGE)
        assert 400 <= upload.status_code < 500, path
    assert everything_kept(hers) == before


def test_a_parent_and_no_sign_in_reach_none_of_it_and_another_origin_is_refused(
    hers: TestClient,
) -> None:
    good = sheet(card(hers, HISTORY)).sent
    listed = sheet(hers.get(HOME, headers=PAGE), routes.ALL_GOOD).sent
    before = everything_kept(hers)
    parent = device(hers.app, THEIRS)
    for address in (WEEK, f"{WEEK}?check_in=stopped"):
        theirs = parent.get(address, headers=PAGE)
        assert theirs.status_code == 200
        assert one_word("Time for your check-in") not in theirs.text
        for never in ("reminders-row", 'id="reminders"', "todays-check-in", "script.js"):
            assert never not in theirs.text, never
    nobody = device(hers.app, None)
    for method, path in ROUTES:
        if path.endswith((".js", ".css")):
            continue
        for sent in (good, listed):
            assert parent.request(method, path, data=sent).status_code == 403, path
        unsigned = nobody.request(method, path, headers=PAGE)
        assert unsigned.status_code == 303, path
        assert unsigned.headers["location"].startswith("/sign-in"), path
        assert unsigned.text == "", path
    elsewhere = TestClient(
        hers.app,
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": "https://elsewhere.example"},
    )
    elsewhere.cookies = hers.cookies
    for path in (*CARD_PRESSES, "finish", "undo"):
        for sent in (good, listed):
            assert elsewhere.post(f"{HOME}/{path}", data=sent).status_code == 403, path
    assert everything_kept(hers) == before


def test_the_style_is_served_under_the_flag_and_every_page_loads_it(hers: TestClient) -> None:
    served = hers.get("/student/check-in/style.css")
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("text/css")
    assert served.text.startswith("/* SPDX-License-Identifier: AGPL-3.0-or-later */\n")
    for page in (hers.get(HOME, headers=PAGE), card(hers, HISTORY)):
        assert '<link rel="stylesheet" href="/student/check-in/style.css">' in page.text


def test_with_the_flag_off_no_address_of_it_answers_and_no_page_shows_it() -> None:
    settings = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": "2026-08-19",
        }
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        signed_in(client, HERS)
        assert state_of(client).check_in is None
        assert state_of(client).push_transport is None
        for _, path in ROUTES:
            for method in ("GET", "POST", "PUT", "DELETE"):
                assert client.request(method, path).status_code == 404, (method, path)
        for address in (WEEK, "/student/homework-notes", "/student/grades"):
            page = client.get(address, headers=PAGE)
            assert page.status_code == 200, address
            assert not [mark for mark in NEW_MARKUP if mark in page.text], address
        refused = client.post(
            "/student/actions/assignments/assignment-canal-essay/report",
            data={
                "status": "done",
                "note": "",
                "expected_report_id": "",
                "week": "",
                "report_view": "check_in",
            },
            headers=PAGE,
        )
        assert refused.status_code == 422
        assert BAD_RETURN in unescape(refused.text)


def test_with_the_flag_off_her_weeks_template_renders_as_it_does_without_the_guards() -> None:
    """With the trial off a page's bytes are what they are without it. Two facts pin that for
    her week, and either fails if a guard leaks one byte. The template with the guarded
    line taken out, matched whole, is byte for byte the template without the trial, by
    its SHA-256; update that constant only with an edit to the template that is not the
    trial's. And the guarded line renders as nothing at all, in the application's own
    template environment, when ``check_in`` is not handed to the page or is ``None``."""
    folder = pathlib.Path(page_templates().env.loader.searchpath[0])  # type: ignore[union-attr]
    source = (folder / "student_due_this_week.html").read_text(encoding="utf-8")
    assert source.count(GUARD) == 1
    source = source.replace(GUARD, "")
    assert not re.search("check.in", source)
    assert hashlib.sha256(source.encode("utf-8")).hexdigest() == WEEK_TEMPLATE_WITHOUT_THE_GUARDS
    environment: Environment = page_templates().env
    assert environment.from_string(f"a\n  {GUARD}\n  b").render() == "a\n  \n  b"
    assert environment.from_string(f"a{GUARD}b").render(check_in=None) == "ab"
