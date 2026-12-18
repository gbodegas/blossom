# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for one homework's card with scripts off: its Save, its Undo, leaving it and the
sign-in that keeps it. Every press is a plain form post of the fields and the button the
page drew, read the way a browser reads them, and the tables are read back after it."""

import hashlib
import hmac
import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import row_of
from blossom.noticing import read_everything
from blossom.principals import Principal
from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.check_in_saves import CheckInSaves, NotSaved, new_key, well_formed
from blossom.stores.drafts import StoreBusy, WriterBusy
from blossom.stores.project_state import Assignment, CouldNotSave, ProjectStateStore
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    SetClock,
    fixture_settings,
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
FRIDAY = date(2026, 12, 11)
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
TUESDAY = date(2026, 12, 15)
BEFORE = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
TUESDAY_AT_410 = datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
CARD = f"{HOME}/homework/"
SAVE = f"{HOME}/save"
UNDO = f"{HOME}/undo"
LEAVE = f"{HOME}/page"
OUTCOME = f"{HOME}/outcome"
STOP_SAVE = f"{HOME}/stop-save"
KEEPS = "/sign-in/check-in"
STOPPED = "Stopped. Nothing changed. Your answers are still here."
NOT_SURE = "Not sure that saved"
CHANGED_HERE = "This changed while you were here."
WORDS_CHANGED = "Its title, class or due day changed."
NOTHING_YET = "You haven't changed anything yet."
CHANGED_AFTER = "This was changed after you saved it."
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a card's press may touch: the check-in's four and her two chains."""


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
LONG_AGO = work("sketch", "Color wheel sketch", "Art", FRIDAY - timedelta(days=40))
"""Done and turned in long before, so no rule lists it."""
TITLE = HISTORY.title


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


@contextmanager
def running(*items: Assignment) -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and exactly these
    made-up assignments. The one from long ago stands at Done and turned in."""
    client = TestClient(
        create_app(trial_settings()),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    with client:
        signed_in(client, HERS)
        records = store_of(client)
        records._connection.execute("DELETE FROM assignments")
        records._connection.commit()
        records.upsert_assignments(list(items))
        if LONG_AGO in items:
            name = LONG_AGO.assignment_id
            records.report_status(name, "done", None, expected_head=None, now=BEFORE, today=FRIDAY)
            records.record_hand_in(
                name, "turned_in", None, None, expected_head=None, now=BEFORE, today=FRIDAY
            )
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy with Math due today, History due tomorrow and one homework off the
    list."""
    with running(MATH, HISTORY, LONG_AGO) as client:
        yield client


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


def on_tuesday(client: TestClient) -> None:
    """Turn the household's day over to the Tuesday, at 4:10 PM."""
    with_clock(client, SetClock(TUESDAY, TUESDAY_AT_410))
    with_real_clock(client, SetClock(TUESDAY, TUESDAY_AT_410))


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a card's press may touch."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


def stands(client: TestClient, item: Assignment = HISTORY) -> tuple[str | None, str | None]:
    """What Blossom has for one homework: its work status and its turn-in state."""
    records = store_of(client)
    row = row_of(read_everything(records, records), item.assignment_id, TODAY)
    assert row is not None
    return row.work, row.hand_in


def elsewhere(
    client: TestClient, item: Assignment, work_said: str | None, hand_in: str | None = None
) -> None:
    """A report made outside the check-in, after whatever stands, as another device makes
    it."""
    records = store_of(client)
    name = item.assignment_id
    row = row_of(read_everything(records, records), name, TODAY)
    assert row is not None
    if work_said is not None:
        records.report_status(
            name,
            "done" if work_said == "done" else "not_yet",
            None,
            expected_head=row.work_head,
            now=AT_403,
            today=TODAY,
        )
    if hand_in is not None:
        records.record_hand_in(
            name,
            hand_in,  # type: ignore[arg-type]
            None,
            None,
            expected_head=row.hand_in_head,
            now=AT_403,
            today=TODAY,
        )


def remove(client: TestClient, item: Assignment) -> None:
    """Take an assignment off the record, as a deletion does."""
    records = store_of(client)
    records._connection.execute(
        "DELETE FROM assignments WHERE assignment_id = ?", (item.assignment_id,)
    )
    records._connection.commit()


def the_page(page: Response | str) -> str:
    """The check-in's own part of a page: what its root holds, up to the page's script."""
    text = page if isinstance(page, str) else page.text
    start = text.index(">", text.index('<div class="check-in"')) + 1
    return text[start : text.index(f'<script defer src="{HOME}/script.js"')]


def said(page: Response | str) -> str:
    """The words of the check-in's own part of a page."""
    return words(the_page(page))


@dataclass
class Button:
    """One button of a form: where it sends the form, and the field it adds."""

    action: str
    name: str
    value: str
    named: str
    """Its accessible name, when the page gives one."""


@dataclass
class Form:
    """One form as a browser reads it: the fields it would send and its buttons by their
    words."""

    action: str
    sent: dict[str, str] = field(default_factory=dict)
    buttons: dict[str, Button] = field(default_factory=dict)


class _Presses(HTMLParser):
    """Reads a page's forms and links the way a browser does: a box or a choice is sent
    only when it is checked, and a button sends its own field to its own address."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self.links: list[str] = []
        self._button: Button | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "a" and "href" in given:
            self.links.append(given["href"])
        elif tag == "form":
            self.forms.append(Form(given.get("action", "")))
        elif tag == "input" and "name" in given and self.forms:
            choice = given.get("type") in ("checkbox", "radio")
            if not choice or "checked" in given:
                self.forms[-1].sent[given["name"]] = given.get("value", "")
        elif tag == "button" and self.forms:
            self._button = Button(
                given.get("formaction") or self.forms[-1].action,
                given.get("name", ""),
                given.get("value", ""),
                given.get("aria-label", ""),
            )
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._button is not None:
            self.forms[-1].buttons[" ".join("".join(self._text).split())] = self._button
            self._button = None


def presses(page: Response | str) -> _Presses:
    """The forms and links of the check-in's own part of a page."""
    reader = _Presses()
    reader.feed(the_page(page))
    return reader


def buttons_of(page: Response | str) -> dict[str, Button]:
    """Every button of the check-in's own part of a page that has words, by them."""
    return {
        word: button
        for form in presses(page).forms
        for word, button in form.buttons.items()
        if word
    }


def sent_by(page: Response | str, button: str, **answers: str | None) -> tuple[str, dict[str, str]]:
    """Where a button sends its form and what goes with it, after she sets ``answers``: a
    value ticks, chooses or types, and ``None`` clears."""
    found = [form for form in presses(page).forms if button in form.buttons]
    assert len(found) == 1, (button, [list(form.buttons) for form in presses(page).forms])
    pressed = found[0].buttons[button]
    sent = dict(found[0].sent)
    for name, value in answers.items():
        if value is None:
            sent.pop(name, None)
        else:
            sent[name] = value
    if pressed.name:
        sent[pressed.name] = pressed.value
    return pressed.action, sent


def press(client: TestClient, page: Response | str, button: str, **answers: str | None) -> Response:
    """Press a button of a page as a browser with scripts off does."""
    action, sent = sent_by(page, button, **answers)
    return client.post(action, data=sent, headers=PAGE)


def card_of(client: TestClient, item: Assignment = HISTORY) -> Response:
    """One homework's card, opened as its row opens it."""
    page = client.get(f"{CARD}{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return page


def key_of(page: Response | str) -> str:
    """The save key a card's form carries."""
    return sent_by(page, "Save")[1]["key"]


def saved_address(key: str) -> str:
    """Where a Save that is stored sends her: the list, asked about that save."""
    return f"{HOME}?saved={key}"


def done_and_in(client: TestClient, item: Assignment = HISTORY) -> str:
    """Save a homework's card as Done and Turned in through its own form; the save's key."""
    card = card_of(client, item)
    answer = press(client, card, "Save", f="1", q="turned_in")
    assert (answer.status_code, answer.headers["location"]) == (303, saved_address(key_of(card)))
    return key_of(card)


def test_the_card_draws_the_class_the_due_day_the_title_and_one_save(hers: TestClient) -> None:
    card = card_of(hers)
    again = card_of(hers)
    markup = the_page(card)

    assert '<p class="course">History</p>' in markup
    assert '<p class="due">Due <span class="due-near">Tomorrow</span></p>' in markup
    assert re.search(rf"<h2[^>]*>{TITLE}</h2>", markup)
    assert '<p class="facts saved-line">Saved: No update yet</p>' in markup
    assert "I finished this" in said(card)
    assert set(buttons_of(card)) == {"< Back", "Undo my changes", "Clear turn-in answer", "Save"}
    assert buttons_of(card)["Save"].action == SAVE
    assert buttons_of(card)["< Back"].action == LEAVE
    assert '<a class="back"' not in markup
    assert "next step" not in said(card).lower()
    assert not re.search(r'name="[sx]"', markup)
    sent = sent_by(card, "Save")[1]
    assert sent["assignment"] == HISTORY.assignment_id
    assert sent["day"] == TODAY.isoformat()
    assert well_formed(sent["key"])
    assert well_formed(key_of(again))
    assert key_of(again) != sent["key"]
    assert card.text.count("<h1") == card.text.count(" autofocus") == 1
    assert f'<link rel="stylesheet" href="{HOME}/style.css">' in card.text


def test_a_card_of_work_with_a_status_says_saved_on_a_line_of_its_own(hers: TestClient) -> None:
    card = card_of(hers, LONG_AGO)

    assert '<p class="facts saved-line">Saved: Done, Turned in</p>' in the_page(card)
    assert 'name="f" value="1" checked' in the_page(card)


def test_a_save_stores_one_homework_and_lands_on_the_list_with_its_line(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    before = dump(hers)

    answer = press(hers, card, "Save", f="1", q="turned_in")
    stored = dump(hers)
    again = press(hers, card, "Save", f="1", q="turned_in")

    assert (answer.status_code, answer.headers["location"]) == (303, saved_address(key_of(card)))
    assert (again.status_code, again.headers["location"]) == (303, saved_address(key_of(card)))
    assert stands(hers) == ("done", "turned_in")
    assert stands(hers, MATH) == (None, None)
    assert dump(hers) == stored != before
    assert len(stored["check_in_saved_rows"]) == 1
    line = said(hers.get(answer.headers["location"], headers=PAGE))
    assert f"Saved: {TITLE} Done, Turned in Undo" in line


def test_the_same_key_with_the_same_turn_in_answer_and_another_work_answer_gets_no_receipt(
    hers: TestClient,
) -> None:
    """The digest of a card's answers covers the work answer, at the route."""
    card = card_of(hers)
    key = done_and_in_with(hers, card)
    stored = dump(hers)

    other = press(hers, card, "Save", n="1", m="turned_in")

    assert other.status_code != 303
    assert "Saved:" not in said(other).replace("Saved: Done, Turned in", "")
    sent = sent_by(other, "Save")[1]
    assert sent["key"] != key
    assert sent.get("f") is None
    assert "Your answer: Not yet, Turned in" in said(other)
    assert dump(hers) == stored


def done_and_in_with(client: TestClient, card: Response) -> str:
    """Save an open card as Done and Turned in; its key."""
    answer = press(client, card, "Save", f="1", q="turned_in")
    assert answer.status_code == 303, answer.text
    return key_of(card)


@pytest.mark.parametrize("moved", [False, True])
def test_a_stopped_key_stores_nothing_and_says_stopped_only_over_unchanged_homework(
    hers: TestClient, moved: bool
) -> None:
    card = card_of(hers)
    saves(hers).stop(key_of(card), now=AT_403, today=TODAY)
    if moved:
        elsewhere(hers, HISTORY, "not_yet")
    before = dump(hers)

    answer = press(hers, card, "Save", f="1", q="turned_in")

    assert answer.status_code != 303
    assert (STOPPED in said(answer)) is not moved
    assert (CHANGED_HERE in said(answer)) is moved
    sent = sent_by(answer, "Save")[1]
    assert sent["key"] != key_of(card)
    assert (sent["f"], sent["q"]) == ("1", "turned_in")
    assert dump(hers) == before
    assert press(hers, answer, "Save").status_code == 303
    assert stands(hers) == ("done", "turned_in")


def test_a_card_opened_one_day_and_saved_the_next_asks_for_save_again(hers: TestClient) -> None:
    card = card_of(hers)
    on_tuesday(hers)
    before = dump(hers)

    answer = press(hers, card, "Save", f="1", q="turned_in")

    assert answer.status_code != 303
    assert "You started this on Monday. Press Save to keep it." in said(answer)
    assert CHANGED_HERE not in said(answer)
    sent = sent_by(answer, "Save")[1]
    assert sent["key"] != key_of(card)
    assert (sent["day"], sent["f"], sent["q"]) == (TUESDAY.isoformat(), "1", "turned_in")
    assert dump(hers) == before
    kept = press(hers, answer, "Save")
    assert (kept.status_code, kept.headers["location"]) == (303, saved_address(sent["key"]))
    assert stands(hers) == ("done", "turned_in")


def test_homework_that_is_gone_sends_her_to_the_list_which_says_so(hers: TestClient) -> None:
    card = card_of(hers)
    remove(hers, HISTORY)
    before = dump(hers)

    answer = press(hers, card, "Save", f="1")
    opened = hers.get(f"{CARD}{HISTORY.assignment_id}", headers=PAGE)

    assert (answer.status_code, answer.headers["location"]) == (303, f"{HOME}?gone=1")
    assert (opened.status_code, opened.headers["location"]) == (303, f"{HOME}?gone=1")
    listed = said(hers.get(answer.headers["location"], headers=PAGE))
    assert "This can't be saved. That homework is not in Blossom." in listed
    assert dump(hers) == before


def test_an_answer_is_never_saved_over_a_newer_one_and_a_second_change_keeps_hers(
    hers: TestClient,
) -> None:
    """Two defects this guards against: an answer saved over a newer one when the
    homework moved meanwhile, and a second change elsewhere dropping her answer while the
    first is shown."""
    card = card_of(hers)
    elsewhere(hers, HISTORY, "done", "needs_hand_in")
    before = dump(hers)

    boxed = press(hers, card, "Save", f="1", q="turned_in")

    assert boxed.status_code == 409
    for sentence in (
        CHANGED_HERE,
        "Blossom now has: Done, Still to turn in",
        "Your answer: Done, Turned in",
    ):
        assert sentence in said(boxed)
    assert "Use Blossom's" in buttons_of(boxed)
    assert dump(hers) == before
    assert sent_by(boxed, "Save")[1]["key"] != key_of(card)

    elsewhere(hers, HISTORY, None, "not_required")
    newest = dump(hers)
    again = press(hers, boxed, "Save")

    assert again.status_code == 409
    assert "Blossom now has: Done, Nothing to turn in" in said(again)
    assert "Your answer: Done, Turned in" in said(again)
    assert sent_by(again, "Save")[1]["q"] == "turned_in"
    assert dump(hers) == newest
    assert press(hers, again, "Save").status_code == 303
    assert stands(hers) == ("done", "turned_in")


def test_answers_blossom_already_has_go_to_the_list_which_says_so_with_no_undo(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    elsewhere(hers, HISTORY, "done", "turned_in")
    before = dump(hers)

    answer = press(hers, card, "Save", f="1", q="turned_in")

    assert answer.status_code == 303
    assert answer.headers["location"].startswith(
        f"{HOME}?has={HISTORY.assignment_id}&key={key_of(card)}&d="
    )
    listed = hers.get(answer.headers["location"], headers=PAGE)
    assert f"Blossom already has this: {TITLE} Done, Turned in" in said(listed)
    assert "Undo" not in buttons_of(listed)
    assert dump(hers) == before


@pytest.mark.parametrize(
    ("column", "value"),
    [("title", "Bronze age timeline, in color"), ("course", "Social studies")],
)
def test_words_that_changed_under_the_card_are_said_and_nothing_is_stored_until_she_saves_again(
    hers: TestClient, column: str, value: str
) -> None:
    card = card_of(hers)
    records = store_of(hers)
    assert column in ("title", "course")
    records._connection.execute(
        f"UPDATE assignments SET {column} = ? WHERE assignment_id = ?",  # noqa: S608
        (value, HISTORY.assignment_id),
    )
    records._connection.commit()
    before = dump(hers)

    boxed = press(hers, card, "Save", f="1")

    assert boxed.status_code == 409
    assert f"{CHANGED_HERE} {WORDS_CHANGED}" in said(boxed)
    assert "Blossom now has" not in said(boxed)
    assert "Use Blossom's" not in buttons_of(boxed)
    assert value in said(boxed)
    sent = sent_by(boxed, "Save")[1]
    assert sent["key"] != key_of(card)
    assert sent["f"] == "1"
    assert dump(hers) == before
    assert press(hers, boxed, "Save").status_code == 303
    assert stands(hers) == ("done", None)


def test_a_save_with_nothing_answered_or_two_answers_is_refused_with_the_card_kept(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    before = dump(hers)

    nothing = press(hers, card, "Save")
    both = press(hers, card, "Save", f="1", n="1")

    assert nothing.status_code == both.status_code == 422
    assert NOTHING_YET in said(nothing)
    assert "Pick one: finished or not finished." in said(both)
    assert (sent_by(both, "Save")[1]["f"], sent_by(both, "Save")[1]["n"]) == ("1", "1")
    assert dump(hers) == before


@pytest.mark.parametrize(
    "failure",
    [
        lambda: CouldNotSave(HISTORY.assignment_id, RuntimeError("made-up")),
        lambda: sqlite3.OperationalError("made-up"),
        StoreBusy,
        WriterBusy,
        None,
    ],
    ids=["could not save", "sqlite", "store busy", "writer busy", "not saved"],
)
def test_a_store_that_fails_at_save_says_only_that_it_is_not_sure(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Callable[[], Exception] | None
) -> None:
    """At Save, no kind of failing store is ever called "Nothing changed" or
    "Stopped"."""
    card = card_of(hers)
    before = dump(hers)

    def fails(*_: object, **__: object) -> object:
        if failure is None:
            return NotSaved()
        raise failure()

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "save", fails)
        unsure = press(hers, card, "Save", f="1", q="turned_in")

    assert unsure.status_code == 500
    assert NOT_SURE in said(unsure)
    assert f"{TITLE} Done, Turned in" in said(unsure)
    assert "Nothing changed" not in unsure.text
    assert "Stopped" not in unsure.text
    assert set(buttons_of(unsure)) == {"Check again"}
    assert buttons_of(unsure)["Check again"].action == OUTCOME
    assert f'href="{WEEK}"' in the_page(unsure)
    assert dump(hers) == before

    checking = press(hers, unsure, "Check again")

    assert checking.status_code == 200
    assert "Still checking" in said(checking)
    assert set(buttons_of(checking)) == {"Check again", "Stop that save"}
    assert buttons_of(checking)["Stop that save"].action == STOP_SAVE
    assert dump(hers) == before

    stopped = press(hers, checking, "Stop that save")

    assert STOPPED in said(stopped)
    sent = sent_by(stopped, "Save")[1]
    assert sent["key"] != key_of(card)
    assert (sent["f"], sent["q"]) == ("1", "turned_in")
    assert stands(hers) == (None, None)
    assert press(hers, stopped, "Save").status_code == 303
    assert stands(hers) == ("done", "turned_in")


def test_a_save_that_landed_is_never_called_not_saved_or_stopped(hers: TestClient) -> None:
    """The defect this guards against: a saved answer called not saved, and "Stopped.
    Nothing changed." said after the save had landed."""
    card = card_of(hers)
    _, sent = sent_by(card, "Save", f="1", q="turned_in")
    key = done_and_in_with(hers, card)
    stored = dump(hers)

    looked = hers.post(OUTCOME, data=sent, headers=PAGE)
    stopped = hers.post(STOP_SAVE, data=sent, headers=PAGE)

    for answer in (looked, stopped):
        assert (answer.status_code, answer.headers["location"]) == (303, saved_address(key))
    assert dump(hers) == stored
    line = said(hers.get(saved_address(key), headers=PAGE))
    assert f"Saved: {TITLE}" in line
    assert "Stopped" not in line


def test_a_look_up_or_a_stop_with_other_answers_than_the_saved_ones_gets_the_card_back(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    _, other = sent_by(card, "Save", n="1", m="unknown")
    key = done_and_in_with(hers, card)
    stored = dump(hers)

    for address in (OUTCOME, STOP_SAVE):
        answer = hers.post(address, data=other, headers=PAGE)
        assert answer.status_code != 303, address
        sent = sent_by(answer, "Save")[1]
        assert sent["key"] != key
        assert (sent.get("f"), sent.get("m")) == (None, "unknown")
        assert "Your answer: Not yet, Not sure" in said(answer)
        assert STOPPED not in said(answer)
    assert dump(hers) == stored


def test_a_second_tab_of_one_card_gets_the_box_or_that_blossom_has_it_and_never_a_receipt(
    hers: TestClient,
) -> None:
    first, second, third = card_of(hers), card_of(hers), card_of(hers)
    done_and_in_with(hers, first)
    stored = dump(hers)

    other = press(hers, second, "Save", n="1", m="unknown")
    same = press(hers, third, "Save", f="1", q="turned_in")

    assert other.status_code == 409
    assert CHANGED_HERE in said(other)
    assert "Blossom now has: Done, Turned in" in said(other)
    assert "Your answer: Not yet, Not sure" in said(other)
    assert same.status_code == 303
    assert same.headers["location"].startswith(f"{HOME}?has={HISTORY.assignment_id}&key=")
    assert dump(hers) == stored
    assert press(hers, other, "Save").status_code == 303
    assert stands(hers) == ("not_yet", "unknown")


def follow_every_press(client: TestClient, page: Response) -> set[str]:
    """Follow every link and press every button of the check-in's own part of a page. Each
    must land on a page this application draws: 200, a 303 to another of its addresses
    that answers 200, or a page of the check-in's own with another status."""
    followed: set[str] = set()
    found = presses(page)
    for link in found.links:
        answer = client.get(link, headers=PAGE)
        assert answer.status_code == 200, link
        followed.add(CARD if link.startswith(CARD) else link.split("?")[0])
    for form in found.forms:
        assert form.buttons, form.action
        for button in form.buttons.values():
            sent = dict(form.sent)
            if button.name:
                sent[button.name] = button.value
            answer = client.post(button.action, data=sent, headers=PAGE)
            if answer.status_code == 303:
                landed = client.get(answer.headers["location"], headers=PAGE)
                assert landed.status_code == 200, (button.action, answer.headers["location"])
            else:
                assert answer.status_code in (200, 409, 422), (button.action, button.value)
                assert 'class="check-in"' in answer.text
            followed.add(button.action)
    return followed


def test_every_link_and_button_of_every_card_page_lands_on_a_page_of_the_application(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The defect this guards against: a link on a page that led nowhere."""
    fresh = card_of(hers)
    refused = press(hers, fresh, "Save", f="1", n="1")
    leave = press(hers, refused, "< Back")
    assert "Leave without saving?" in said(leave)
    with monkeypatch.context() as patched:

        def fails(*_: object, **__: object) -> object:
            raise StoreBusy

        patched.setattr(CheckInSaves, "save", fails)
        unsure = press(hers, card_of(hers, MATH), "Save", f="1")
    checking = press(hers, unsure, "Check again")
    assert "Still checking" in said(checking)
    elsewhere(hers, HISTORY, "done", "needs_hand_in")
    boxed = press(hers, fresh, "Save", f="1", q="turned_in")
    assert CHANGED_HERE in said(boxed)
    elsewhere(hers, HISTORY, None, "turned_in")
    agreed = press(hers, boxed, "Save")
    assert agreed.status_code == 303, agreed.text
    has = hers.get(agreed.headers["location"], headers=PAGE)
    assert "Blossom already has this" in said(has)
    done_and_in(hers, MATH)
    saved_card = card_of(hers, MATH)
    assert "Undo" in buttons_of(saved_card)

    followed: set[str] = set()
    for page in (fresh, refused, leave, unsure, checking, boxed, has, saved_card):
        followed |= follow_every_press(hers, page)

    assert followed == {WEEK, HOME, CARD, SAVE, UNDO, LEAVE, OUTCOME, STOP_SAVE, f"{HOME}/finish"}


@pytest.mark.parametrize("checked_in", [False, True])
def test_a_save_and_an_undo_never_write_replace_or_remove_a_check_in_record(
    hers: TestClient, checked_in: bool
) -> None:
    """The defect this guards against: a correction checking her in. A Save from a card
    on today's list, one from a card off it, and an Undo leave the check-in records as
    they are, byte for byte, with and without a record that day."""
    raw = store_of(hers)._connection
    if checked_in:
        raw.execute(
            "INSERT INTO check_in_records VALUES (?, ?, 'list')",
            (TODAY.isoformat(), AT_403.isoformat()),
        )
        raw.commit()
    before = raw.execute("SELECT * FROM check_in_records").fetchall()

    on_the_list = done_and_in(hers, HISTORY)
    off_it = card_of(hers, LONG_AGO)
    assert press(hers, off_it, "Save", f=None).status_code == 303
    undone = hers.post(
        UNDO, data={"key": on_the_list, "assignment": HISTORY.assignment_id}, headers=PAGE
    )
    from_the_card = press(hers, card_of(hers, LONG_AGO), "Undo")

    assert undone.status_code == 303
    assert from_the_card.status_code == 200
    assert stands(hers) == (None, None)
    assert stands(hers, LONG_AGO) == ("done", "turned_in")
    assert raw.execute("SELECT * FROM check_in_records").fetchall() == before
    assert len(before) == int(checked_in)


def test_an_answer_stays_hers_when_blossom_comes_to_agree_and_then_changes_back(
    hers: TestClient,
) -> None:
    """The defect this guards against: an answer forgotten when Blossom agreed with her
    and then changed back."""
    card = card_of(hers)
    elsewhere(hers, HISTORY, "done", "needs_hand_in")
    agreed = press(hers, card, "Save", f="1", q="turned_in")
    assert "Blossom now has: Done, Still to turn in" in said(agreed)
    elsewhere(hers, HISTORY, "not_yet")
    before = dump(hers)

    boxed = press(hers, agreed, "Save")

    assert boxed.status_code == 409
    assert "Blossom now has: Not yet, Still to turn in" in said(boxed)
    assert "Your answer: Done, Turned in" in said(boxed)
    assert sent_by(boxed, "Save")[1]["f"] == "1"
    assert dump(hers) == before
    assert press(hers, boxed, "Save").status_code == 303
    assert stands(hers) == ("done", "turned_in")


def test_homework_that_leaves_the_list_under_an_open_card_keeps_her_answers_and_saves_them(
    hers: TestClient,
) -> None:
    """Two defects this guards against: an answer dropped when its homework left the
    list, and a Save that did not store it. The list then keeps the homework only by the
    rule for kept rows: a save stored while it was off the list keeps nothing."""
    card = card_of(hers)
    elsewhere(hers, HISTORY, "done", "not_required")
    assert f"{CARD}{HISTORY.assignment_id}" not in the_page(hers.get(HOME, headers=PAGE))

    boxed = press(hers, card, "Save", f="1", q="turned_in")
    assert (sent_by(boxed, "Save")[1]["f"], sent_by(boxed, "Save")[1]["q"]) == ("1", "turned_in")
    stored = press(hers, boxed, "Save")

    assert stored.status_code == 303
    assert stands(hers) == ("done", "turned_in")
    listed = hers.get(stored.headers["location"], headers=PAGE)
    assert f"Saved: {TITLE}" in said(listed)
    assert f'href="{CARD}{HISTORY.assignment_id}"' not in the_page(listed)
    assert saves(hers).kept_on(TODAY) == frozenset()


def test_undo_on_the_list_takes_the_save_back_once_and_lands_on_its_line(hers: TestClient) -> None:
    key = done_and_in(hers)
    line = hers.get(saved_address(key), headers=PAGE)
    undo = buttons_of(line)["Undo"]
    assert (undo.action, undo.named) == (UNDO, f"Undo: {TITLE}")

    first = press(hers, line, "Undo")
    taken_back = dump(hers)
    second = press(hers, line, "Undo")

    for answer in (first, second):
        assert (answer.status_code, answer.headers["location"]) == (303, saved_address(key))
    assert stands(hers) == (None, None)
    assert dump(hers) == taken_back
    after = hers.get(saved_address(key), headers=PAGE)
    assert f"Undone: {TITLE} No update yet" in said(after)
    assert "Undo" not in buttons_of(after)


def test_undo_on_a_card_is_one_word_named_with_its_homework_and_keeps_unsaved_answers(
    hers: TestClient,
) -> None:
    key = done_and_in(hers)
    card = card_of(hers)
    assert "You saved Done, Turned in at 4:03 PM." in said(card)
    undo = buttons_of(card)["Undo"]
    assert (undo.action, undo.named) == (UNDO, f"Undo: {TITLE}")

    answer = press(hers, card, "Undo", q="needs_hand_in")

    assert answer.status_code == 200
    assert stands(hers) == (None, None)
    assert f"Undone: {TITLE}" in said(answer)
    assert CHANGED_HERE not in said(answer)
    assert "Undo" not in buttons_of(answer)
    sent = sent_by(answer, "Save")[1]
    assert sent["key"] not in (key, key_of(card))
    assert "needs_hand_in" in (sent.get("q"), sent.get("m"))
    assert press(hers, answer, "Save").status_code == 303
    assert stands(hers) == (None, "needs_hand_in")


def test_an_undo_the_record_refuses_in_its_second_part_takes_nothing_back(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both parts of a save are taken back, or neither, at the route."""
    key = done_and_in(hers)
    stored = dump(hers)
    monkeypatch.setattr(ProjectStateStore, "undo_hand_in", lambda *_, **__: object())

    from_the_list = press(hers, hers.get(saved_address(key), headers=PAGE), "Undo")
    from_the_card = press(hers, card_of(hers), "Undo")

    assert from_the_list.status_code == 303
    assert from_the_card.status_code != 303
    assert f"Undone: {TITLE}" not in said(from_the_card)
    assert dump(hers) == stored
    assert stands(hers) == ("done", "turned_in")
    assert f"Saved: {TITLE} Done, Turned in Undo" in said(
        hers.get(saved_address(key), headers=PAGE)
    )


def test_a_save_changed_since_stays_on_its_card_with_no_undo_and_says_the_day_it_was_made(
    hers: TestClient,
) -> None:
    done_and_in(hers)
    on_tuesday(hers)
    standing = card_of(hers)
    assert "You saved Done, Turned in on Monday at 4:03 PM." in said(standing)
    assert "Undo" in buttons_of(standing)
    elsewhere(hers, HISTORY, "not_yet")

    changed = card_of(hers)

    assert f"You saved Done, Turned in on Monday at 4:03 PM. {CHANGED_AFTER}" in said(changed)
    assert "Undo" not in buttons_of(changed)


def test_undo_my_changes_and_clear_turn_in_answer_write_nothing(hers: TestClient) -> None:
    card = card_of(hers)
    before = dump(hers)

    cleared = press(hers, card, "Clear turn-in answer", f="1", q="turned_in")
    dropped = press(hers, card, "Undo my changes", f="1", q="turned_in")

    assert cleared.status_code == dropped.status_code == 200
    kept = sent_by(cleared, "Save")[1]
    assert (kept.get("f"), kept.get("q"), kept.get("m")) == ("1", None, None)
    gone = sent_by(dropped, "Save")[1]
    assert (gone.get("f"), gone.get("q"), gone.get("m")) == (None, None, None)
    assert dump(hers) == before


def test_back_asks_before_leaving_only_when_an_answer_is_not_saved(hers: TestClient) -> None:
    card = card_of(hers)
    _, sent = sent_by(card, "Save")
    before = dump(hers)

    plain = hers.post(LEAVE, data={**sent, "go": "back"}, headers=PAGE)
    asked = hers.post(LEAVE, data={**sent, "f": "1", "go": "back"}, headers=PAGE)

    assert (plain.status_code, plain.headers["location"]) == (303, HOME)
    assert asked.status_code == 200
    assert f"Leave without saving? {TITLE}" in said(asked)
    assert set(buttons_of(asked)) == {"Keep editing"}
    assert re.search(rf'<a class="[^"]*" href="{HOME}">Leave</a>', the_page(asked))
    kept = press(hers, asked, "Keep editing")
    assert sent_by(kept, "Save")[1]["f"] == "1"
    assert "< Back" in buttons_of(kept)
    assert buttons_of(kept)["< Back"].action == LEAVE
    assert dump(hers) == before


def test_use_blossoms_drops_her_answer_goes_to_the_list_and_writes_nothing(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    elsewhere(hers, HISTORY, "done", "needs_hand_in")
    boxed = press(hers, card, "Save", f="1", q="turned_in")
    before = dump(hers)

    answer = press(hers, boxed, "Use Blossom's")

    assert (answer.status_code, answer.headers["location"]) == (303, HOME)
    assert dump(hers) == before


def test_back_with_scripts_off_asks_once_she_has_answered_and_leaves_at_once_when_not(
    hers: TestClient,
) -> None:
    """Back is a press of the card's own form on every card, so an answer ticked on a card
    that was drawn with none goes with the press."""
    card = card_of(hers)
    before = dump(hers)

    untouched = press(hers, card, "< Back")
    asked = press(hers, card, "< Back", f="1", q="turned_in")

    assert (untouched.status_code, untouched.headers["location"]) == (303, HOME)
    assert asked.status_code == 200
    assert f"Leave without saving? {TITLE}" in said(asked)
    kept = press(hers, asked, "Keep editing")
    sent = sent_by(kept, "Save")[1]
    assert (sent["key"], sent["f"], sent["q"]) == (key_of(card), "1", "turned_in")
    assert presses(asked).links == [HOME]
    assert re.search(rf'<a class="[^"]*" href="{HOME}">Leave</a>', the_page(asked))
    left = hers.get(HOME, headers=PAGE)
    assert left.status_code == 200
    assert "Does this list look right?" in said(left)
    assert dump(hers) == before


STORE_ERRORS: list[Callable[[], Exception]] = [
    lambda: CouldNotSave(HISTORY.assignment_id, RuntimeError("made-up")),
    lambda: sqlite3.OperationalError("made-up"),
    StoreBusy,
    WriterBusy,
]
"""Every kind of error a store raises under a press."""
ERROR_IDS = ["could not save", "sqlite", "store busy", "writer busy"]


@pytest.mark.parametrize("failure", STORE_ERRORS, ids=ERROR_IDS)
def test_a_store_that_fails_at_a_cards_undo_keeps_her_unsaved_answers_on_the_card(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Callable[[], Exception]
) -> None:
    """At a card's Undo, no kind of failing store loses the answers she has not saved: the
    card comes back as its form carried it, and says only what is true of that save."""
    key = done_and_in(hers)
    card = card_of(hers)
    line = hers.get(saved_address(key), headers=PAGE)
    stored = dump(hers)

    def fails(*_: object, **__: object) -> object:
        raise failure()

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "undo", fails)
        answer = press(hers, card, "Undo", f=None, q="needs_hand_in")
        from_the_list = press(hers, line, "Undo")

    assert answer.status_code == 500
    sent = sent_by(answer, "Save")[1]
    assert (sent["key"], sent.get("f"), sent["q"]) == (key_of(card), None, "needs_hand_in")
    assert "You saved Done, Turned in at 4:03 PM." in said(answer)
    undo = buttons_of(answer)["Undo"]
    assert (undo.action, undo.named) == (UNDO, f"Undo: {TITLE}")
    for never in ("Undone", "Nothing changed", "Stopped", NOT_SURE, CHANGED_AFTER):
        assert never not in said(answer), never
    assert from_the_list.status_code == 500
    assert NOT_SURE in said(from_the_list)
    assert dump(hers) == stored
    assert stands(hers) == ("done", "turned_in")

    undone = press(hers, answer, "Undo")

    assert undone.status_code == 200
    assert f"Undone: {TITLE}" in said(undone)
    assert stands(hers) == (None, None)
    assert "needs_hand_in" in (
        sent_by(undone, "Save")[1].get("q"),
        sent_by(undone, "Save")[1].get("m"),
    )


def test_a_failed_undo_of_a_save_changed_since_keeps_her_answers_and_offers_no_undo(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    done_and_in(hers)
    card = card_of(hers)
    elsewhere(hers, HISTORY, "not_yet")
    stored = dump(hers)

    def fails(*_: object, **__: object) -> object:
        raise StoreBusy

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "undo", fails)
        answer = press(hers, card, "Undo", q="needs_hand_in")

    assert answer.status_code == 500
    sent = sent_by(answer, "Save")[1]
    assert (sent["key"], sent["q"]) == (key_of(card), "needs_hand_in")
    assert f"You saved Done, Turned in at 4:03 PM. {CHANGED_AFTER}" in said(answer)
    assert "Undo" not in buttons_of(answer)
    assert "Undone" not in said(answer)
    assert dump(hers) == stored


def test_a_cards_undo_whose_store_and_whose_reading_both_fail_says_only_that_it_is_not_sure(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    done_and_in(hers)
    card = card_of(hers)
    stored = dump(hers)

    def fails(*_: object, **__: object) -> object:
        raise StoreBusy

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "undo", fails)
        patched.setattr(CheckInSaves, "newest_of", fails)
        answer = press(hers, card, "Undo", q="needs_hand_in")

    assert answer.status_code == 500
    assert NOT_SURE in said(answer)
    for never in ("Undone", "Nothing changed", "Stopped"):
        assert never not in answer.text, never
    assert dump(hers) == stored


@pytest.mark.parametrize("failure", STORE_ERRORS, ids=ERROR_IDS)
@pytest.mark.parametrize(
    ("method", "button"), [("outcome", "Check again"), ("stop", "Stop that save")]
)
def test_a_store_that_fails_at_a_look_up_or_a_stop_says_only_that_it_is_not_sure(
    hers: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    failure: Callable[[], Exception],
    method: str,
    button: str,
) -> None:
    """At "Check again" and at "Stop that save", no kind of failing store is ever called
    "Nothing changed" or "Stopped", and her answers go on with the page."""
    card = card_of(hers)
    before = dump(hers)

    def fails(*_: object, **__: object) -> object:
        raise failure()

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "save", fails)
        unsure = press(hers, card, "Save", f="1", q="turned_in")
    checking = press(hers, unsure, "Check again")
    assert "Still checking" in said(checking)

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, method, fails)
        answer = press(hers, checking, button)

    assert answer.status_code == 500
    assert NOT_SURE in said(answer)
    assert f"{TITLE} Done, Turned in" in said(answer)
    assert "Nothing changed" not in answer.text
    assert "Stopped" not in answer.text
    sent = sent_by(answer, "Check again")[1]
    assert (sent["key"], sent["f"], sent["q"]) == (key_of(card), "1", "turned_in")
    assert dump(hers) == before
    assert "Still checking" in said(press(hers, answer, "Check again"))
    assert dump(hers) == before


def dispute(client: TestClient, item: Assignment) -> None:
    """Make the sources disagree about a date the record keeps as it is: the school's page
    says the recorded day and an email says another."""
    assert item.due_date is not None
    seen_at = datetime(2026, 12, 9, 12, tzinfo=UTC)
    store_of(client).record_claims(
        item.assignment_id,
        [
            SourceRecord(
                channel=channel, asserted_value=day.isoformat(), observed_at=seen_at, confidence=1.0
            )
            for channel, day in (
                (SourceChannel.LMS, item.due_date),
                (SourceChannel.EMAIL, date(2026, 12, 17)),
            )
        ],
    )


@pytest.mark.parametrize("change", ["another due day", "a date come into doubt"])
def test_a_due_day_that_changed_or_came_into_doubt_under_the_card_is_said_and_nothing_stored(
    hers: TestClient, change: str
) -> None:
    card = card_of(hers)
    if change == "another due day":
        records = store_of(hers)
        records._connection.execute(
            "UPDATE assignments SET due_date = ? WHERE assignment_id = ?",
            (date(2026, 12, 18).isoformat(), HISTORY.assignment_id),
        )
        records._connection.commit()
        due = "Due Friday, December 18"
    else:
        dispute(hers, HISTORY)
        due = "Recorded date Tuesday, December 15"
    before = dump(hers)

    boxed = press(hers, card, "Save", f="1")

    assert boxed.status_code == 409
    assert f"{CHANGED_HERE} {WORDS_CHANGED}" in said(boxed)
    assert "Blossom now has" not in said(boxed)
    assert "Use Blossom's" not in buttons_of(boxed)
    assert f'<p class="due">{due}</p>' in the_page(boxed)
    sent = sent_by(boxed, "Save")[1]
    assert sent["key"] != key_of(card)
    assert sent["f"] == "1"
    assert dump(hers) == before
    assert press(hers, boxed, "Save").status_code == 303
    assert stands(hers) == ("done", None)


def test_a_save_never_erases_a_next_step_that_stands_on_record(hers: TestClient) -> None:
    """The card holds no next step, and a Save of it leaves the one on record as it is."""
    records = store_of(hers)
    name = HISTORY.assignment_id
    records.report_status(name, "done", None, expected_head=None, now=BEFORE, today=FRIDAY)
    records.record_hand_in(
        name,
        "needs_hand_in",
        "Bring the folder",
        None,
        expected_head=None,
        now=BEFORE,
        today=FRIDAY,
    )
    card = card_of(hers)

    answer = press(hers, card, "Save", f=None, n="1")

    assert answer.status_code == 303, said(answer)
    row = row_of(read_everything(records, records), name, TODAY)
    assert row is not None
    assert (row.work, row.hand_in, row.next_step) == (
        "not_yet",
        "needs_hand_in",
        "Bring the folder",
    )


def kept_by(page: Response) -> dict[str, str]:
    """The fields a sign-in page keeps, as it would send them back."""
    found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.text)
    return {name: unescape(value) for name, value in found}


def test_a_save_that_meets_an_ended_sign_in_is_kept_and_never_made_by_signing_in(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    before = dump(hers)
    hers.cookies.clear()

    asked = press(hers, card, "Save", f="1", q="turned_in")

    assert asked.status_code == 401
    assert "Who is this?" in asked.text
    kept = kept_by(asked)
    assert (kept["key"], kept["f"], kept["q"]) == (key_of(card), "1", "turned_in")
    back = hers.post(KEEPS, data={**kept, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200
    assert "set-cookie" in back.headers
    sent = sent_by(back, "Save")[1]
    assert (sent["key"], sent["f"], sent["q"]) == (key_of(card), "1", "turned_in")
    assert dump(hers) == before
    assert press(hers, back, "Save").status_code == 303
    assert stands(hers) == ("done", "turned_in")


@pytest.mark.parametrize("stands_still", [True, False])
def test_an_undo_on_a_card_that_meets_an_ended_sign_in_is_offered_again_only_while_it_stands(
    hers: TestClient, stands_still: bool
) -> None:
    done_and_in(hers)
    card = card_of(hers)
    hers.cookies.clear()

    asked = press(hers, card, "Undo", q="needs_hand_in")
    assert asked.status_code == 401
    if not stands_still:
        elsewhere(hers, HISTORY, "not_yet")
    before = dump(hers)
    back = hers.post(KEEPS, data={**kept_by(asked), "passphrase": HERS}, headers=PAGE)

    assert back.status_code in (200, 409)
    assert dump(hers) == before
    assert ("Undo" in buttons_of(back)) is stands_still
    sent = sent_by(back, "Save")[1]
    assert "needs_hand_in" in (sent.get("q"), sent.get("m"))


def test_an_undo_on_the_list_that_meets_an_ended_sign_in_lands_on_the_list_with_nothing_done(
    hers: TestClient,
) -> None:
    key = done_and_in(hers)
    line = hers.get(saved_address(key), headers=PAGE)
    before = dump(hers)
    hers.cookies.clear()

    asked = press(hers, line, "Undo")

    assert asked.status_code == 401
    back = hers.post(KEEPS, data={**kept_by(asked), "passphrase": HERS}, headers=PAGE)
    assert (back.status_code, back.headers["location"]) == (303, saved_address(key))
    assert dump(hers) == before
    assert f"Saved: {TITLE}" in said(hers.get(saved_address(key), headers=PAGE))


def test_a_parents_passphrase_on_a_kept_card_opens_the_parents_home_and_does_nothing(
    hers: TestClient,
) -> None:
    card = card_of(hers)
    before = dump(hers)
    hers.cookies.clear()
    asked = press(hers, card, "Save", f="1", q="turned_in")

    back = hers.post(KEEPS, data={**kept_by(asked), "passphrase": THEIRS}, headers=PAGE)

    assert back.status_code == 303
    assert not back.headers["location"].startswith("/student")
    assert 'class="check-in"' not in back.text
    assert dump(hers) == before


@pytest.mark.parametrize(
    "change",
    [
        {"key": "short"},
        {"q": "handed over"},
        {"day": "yesterday"},
        {"another": "1"},
        {"assignment": None},
        {"d": None},
        {"s": "Bring the folder"},
        {"x": "1"},
    ],
)
def test_a_form_the_card_does_not_make_is_refused_plainly_and_writes_nothing(
    hers: TestClient, change: dict[str, str | None]
) -> None:
    _, sent = sent_by(card_of(hers), "Save", f="1")
    before = dump(hers)
    for name, value in change.items():
        if value is None:
            del sent[name]
        else:
            sent[name] = value

    for address in (SAVE, OUTCOME, STOP_SAVE, LEAVE):
        refused = hers.post(address, data=sent, headers=PAGE)
        assert refused.status_code == 422, address
        assert 'class="check-in"' not in refused.text
    assert dump(hers) == before


def test_with_the_flag_off_no_address_of_the_card_answers() -> None:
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
        for path in (f"{CARD}{HISTORY.assignment_id}", SAVE, UNDO, LEAVE, OUTCOME, STOP_SAVE):
            for method in ("GET", "POST", "PUT", "DELETE"):
                assert client.request(method, path).status_code == 404, (method, path)


def test_a_cards_form_carries_its_title_class_and_due_words_for_display(hers: TestClient) -> None:
    sent = sent_by(card_of(hers), "Save")[1]

    assert (sent["title"], sent["course"], sent["due"]) == (TITLE, "History", "Due tomorrow")


def already_has(client: TestClient) -> tuple[str, str]:
    """A Save of answers Blossom already has, made over a change elsewhere: where it sends
    her and the card's key."""
    card = card_of(client)
    elsewhere(client, HISTORY, "done", "turned_in")
    answer = press(client, card, "Save", f="1", q="turned_in")
    assert answer.status_code == 303, answer.text
    return answer.headers["location"], key_of(card)


def asked_of(where: str) -> dict[str, str]:
    """What an address asks its page, by name."""
    return dict(pair.split("=") for pair in where.split("?")[1].split("&"))


def test_blossom_already_has_this_is_said_only_while_the_record_equals_her_answers(
    hers: TestClient,
) -> None:
    """The line's address carries the homework, her card's key and a digest, never a title
    or an answer. The list says the line only while the same digest, worked out from what
    the record has at that reading, is equal: a change made elsewhere takes the line away
    and puts nothing in its place."""
    where, key = already_has(hers)
    before = dump(hers)

    said_once = hers.get(where, headers=PAGE)
    elsewhere(hers, HISTORY, "not_yet")
    reloaded = hers.get(where, headers=PAGE)

    asked = asked_of(where)
    assert set(asked) == {"has", "key", "d"}
    assert (asked["has"], asked["key"]) == (HISTORY.assignment_id, key)
    assert re.fullmatch(r"[0-9a-f]{64}", asked["d"])
    for never in ("Bronze", "done", "turned_in", "Done", "Turned"):
        assert never not in where, never
    assert f"Blossom already has this: {TITLE} Done, Turned in" in said(said_once)
    assert "Undo" not in buttons_of(said_once)
    assert "Blossom already has this" not in said(reloaded)
    assert the_page(reloaded) == the_page(hers.get(HOME, headers=PAGE))
    assert dump(hers)["check_in_saves"] == before["check_in_saves"]


@pytest.mark.parametrize(
    "forged", ["an id alone", "another key", "another digest", "a digest of no shape", "no key"]
)
def test_blossom_already_has_this_is_never_said_for_a_forged_address(
    hers: TestClient, forged: str
) -> None:
    where, key = already_has(hers)
    asked = asked_of(where)
    other = "A" * len(key)
    assert well_formed(other)
    changed = {
        "an id alone": {"has": asked["has"]},
        "another key": {**asked, "key": other},
        "another digest": {**asked, "d": "0" * 64},
        "a digest of no shape": {**asked, "d": "made-up"},
        "no key": {"has": asked["has"], "d": asked["d"]},
    }[forged]

    listed = hers.get(HOME, params=changed, headers=PAGE)

    assert listed.status_code == 200
    assert "Blossom already has this" not in said(listed)
    assert the_page(listed) == the_page(hers.get(HOME, headers=PAGE))


def plain_or_signed(
    signing: bytes | None, item: Assignment, statuses: tuple[str | None, str | None], key: str
) -> str:
    """A digest of a homework, two statuses and a key as anyone could make it: a plain hash
    of public inputs, or a keyed hash under one of the other keys Blossom signs with."""
    said = json.dumps([item.assignment_id, *statuses, key], ensure_ascii=True).encode("utf-8")
    if signing is None:
        return hashlib.sha256(said).hexdigest()
    return hmac.new(signing, said, "sha256").hexdigest()


@pytest.mark.parametrize("made_with", ["a plain hash", "the name-form key", "her sign-in key"])
@pytest.mark.parametrize(
    ("item", "statuses"),
    [(MATH, (None, None)), (HISTORY, (None, None)), (LONG_AGO, ("done", "turned_in"))],
    ids=["never answered", "nothing standing", "what the record has"],
)
def test_an_address_made_by_hand_never_draws_blossom_already_has_this(
    hers: TestClient, made_with: str, item: Assignment, statuses: tuple[str | None, str | None]
) -> None:
    """A key no card was given and a digest worked out by hand, as a plain hash of public
    inputs or under another key Blossom holds, never draws the line, even where the
    statuses are what the record has; nothing is written."""
    held = hers.app.state  # type: ignore[attr-defined]
    signing = {
        "a plain hash": None,
        "the name-form key": held.grade_name_key,
        "her sign-in key": held.household_keys[Principal.STUDENT],
    }[made_with]
    key = new_key()
    before = dump(hers)

    listed = hers.get(
        HOME,
        params={
            "has": item.assignment_id,
            "key": key,
            "d": plain_or_signed(signing, item, statuses, key),
        },
        headers=PAGE,
    )

    assert listed.status_code == 200
    assert "Blossom already has this" not in said(listed)
    assert the_page(listed) == the_page(hers.get(HOME, headers=PAGE))
    assert dump(hers) == before


def test_the_confirmation_is_signed_with_a_key_of_its_own_drawn_at_startup(
    hers: TestClient,
) -> None:
    """The key the line is signed with is drawn from the household secret under its own
    label at startup: whole, and equal to neither the name-form key nor any sign-in key,
    which stay as they were. Compared without printing any of them."""
    held = hers.app.state  # type: ignore[attr-defined]
    signing = held.check_in_has_key
    others = [held.grade_name_key, *held.household_keys.values()]

    assert isinstance(signing, bytes)
    assert len(signing) == 32
    assert not any(hmac.compare_digest(signing, other) for other in others)
    assert hers.get(HOME, headers=PAGE).status_code == 200


def test_the_line_is_verified_in_constant_time_with_each_drawing(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each drawing of the line compares the digest worked out afresh with the address's
    through the constant-time comparison, and the real case still draws it."""
    where, _ = already_has(hers)
    calls: list[tuple[str, str]] = []

    def compared(made: str, given: str) -> bool:
        calls.append((made, given))
        return hmac.compare_digest(made, given)

    monkeypatch.setattr(routes, "compare_digest", compared)
    first = hers.get(where, headers=PAGE)
    again = hers.get(where, headers=PAGE)

    assert f"Blossom already has this: {TITLE} Done, Turned in" in said(first)
    assert f"Blossom already has this: {TITLE} Done, Turned in" in said(again)
    assert len(calls) == 2
    assert all(given == asked_of(where)["d"] for _, given in calls)


def test_a_real_address_never_draws_the_line_for_other_homework(hers: TestClient) -> None:
    """The signed digest of one homework, with its card's key, names that homework alone."""
    where, _ = already_has(hers)
    asked = asked_of(where)
    elsewhere(hers, MATH, "done", "turned_in")

    listed = hers.get(HOME, params={**asked, "has": MATH.assignment_id}, headers=PAGE)

    assert "Blossom already has this" not in said(listed)


@pytest.mark.parametrize("then", ["unreadable", "gone"])
def test_blossom_already_has_this_is_never_said_of_homework_that_is_unreadable_or_gone(
    hers: TestClient, then: str
) -> None:
    where, _ = already_has(hers)
    if then == "gone":
        remove(hers, HISTORY)
    else:
        raw = store_of(hers)._connection
        raw.execute(
            "UPDATE student_reports SET status = 'made-up' WHERE assignment_id = ?",
            (HISTORY.assignment_id,),
        )
        raw.commit()

    listed = hers.get(where, headers=PAGE)

    assert listed.status_code == 200
    assert "Blossom already has this" not in said(listed)


def reading_fails(patched: pytest.MonkeyPatch, failure: Exception) -> None:
    """Make every reading a page is drawn from fail as a store does."""

    def fails(*_: object, **__: object) -> object:
        raise failure

    patched.setattr(routes, "look_at", fails)


def carried_whole(answer: Response, sent: dict[str, str], button: str = "Check again") -> None:
    """A page that carries a card's whole form: every field the press sent but the press."""
    kept = sent_by(answer, button)[1]
    kept.pop("go", None)
    assert kept == {name: value for name, value in sent.items() if name != "go"}


@pytest.mark.parametrize("failure", STORE_ERRORS, ids=ERROR_IDS)
@pytest.mark.parametrize(
    ("method", "address", "go"),
    [
        ("save", SAVE, "save"),
        ("undo", UNDO, "undo"),
        ("stop", STOP_SAVE, "stop"),
        ("outcome", OUTCOME, "check"),
    ],
)
def test_a_press_that_writes_whose_store_and_reading_both_fail_keeps_the_whole_card(
    hers: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    failure: Callable[[], Exception],
    method: str,
    address: str,
    go: str,
) -> None:
    """Save, Undo, "Stop that save" and "Check again" under a store that fails, with the
    reading after it failing too: only that it is not sure, with the title, her answer
    line, "Check again" and the way to her week, and the card's whole form carried."""
    done_and_in(hers)
    card = card_of(hers)
    sent = {**sent_by(card, "Save", f=None, q="needs_hand_in")[1], "go": go}
    assert sent["saved"]
    before = dump(hers)

    def fails(*_: object, **__: object) -> object:
        raise failure()

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, method, fails)
        reading_fails(patched, failure())
        answer = hers.post(address, data=sent, headers=PAGE)

    assert answer.status_code == 500
    assert NOT_SURE in said(answer)
    assert f"{TITLE} Not yet, Still to turn in" in said(answer)
    assert set(buttons_of(answer)) == {"Check again"}
    assert f'href="{WEEK}"' in the_page(answer)
    for never in ("Undone", "Nothing changed", "Stopped", "Saved:"):
        assert never not in said(answer), never
    carried_whole(answer, sent)
    assert dump(hers) == before


@pytest.mark.parametrize("failure", STORE_ERRORS, ids=ERROR_IDS)
@pytest.mark.parametrize("press_made", ["save", "check", "stop", "undo"])
def test_a_reading_that_fails_after_a_press_that_writes_keeps_the_whole_card(
    hers: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    failure: Callable[[], Exception],
    press_made: str,
) -> None:
    """The store answered and the reading the next page is drawn from fails: a Save over
    homework that moved, a look-up and a stop of a key saved with other answers, and an
    Undo that was made. Never the plain error: the card's whole form goes on."""
    key = done_and_in(hers)
    card = card_of(hers)
    sent = {**sent_by(card, "Save", f=None, q="needs_hand_in")[1], "go": press_made}
    address = {"save": SAVE, "check": OUTCOME, "stop": STOP_SAVE, "undo": UNDO}[press_made]
    if press_made == "save":
        elsewhere(hers, HISTORY, None, "not_required")
    elif press_made != "undo":
        sent["key"] = key
    before = dump(hers)

    with monkeypatch.context() as patched:
        reading_fails(patched, failure())
        answer = hers.post(address, data=sent, headers=PAGE)

    assert answer.status_code == 500
    assert NOT_SURE in said(answer)
    assert TITLE in said(answer)
    carried_whole(answer, sent)
    if press_made == "undo":
        assert stands(hers) == (None, None)
    else:
        assert dump(hers) == before


@pytest.mark.parametrize("failure", STORE_ERRORS, ids=ERROR_IDS)
@pytest.mark.parametrize("go", ["back", "keep", "blossoms", "mine", "clear"])
def test_a_press_that_writes_nothing_whose_reading_fails_draws_the_card_from_its_form(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch, failure: Callable[[], Exception], go: str
) -> None:
    """Back, "Keep editing", "Use Blossom's", "Undo my changes" and "Clear turn-in answer"
    under a reading that fails, twice in a row: the card from the form alone, with its
    title, class and due line, her answers, no Undo and no comparison."""
    done_and_in(hers)
    card = card_of(hers)
    sent = {**sent_by(card, "Save", f=None, q="needs_hand_in")[1], "go": go}
    before = dump(hers)

    with monkeypatch.context() as patched:
        reading_fails(patched, failure())
        answer = hers.post(LEAVE, data=sent, headers=PAGE)
        twice = hers.post(LEAVE, data={**sent_by(answer, "Save")[1], "go": go}, headers=PAGE)

    for drawn in (answer, twice):
        assert "location" not in drawn.headers
        shown = said(drawn)
        assert "Update homework" in shown
        for part in ("History", TITLE, "Due Tomorrow"):
            assert part in shown, part
        for never in (NOT_SURE, CHANGED_HERE, CHANGED_AFTER, "You saved", "Undone"):
            assert never not in shown, never
        assert "Undo" not in buttons_of(drawn)
        again = sent_by(drawn, "Save")[1]
        assert (again["key"], again["title"], again["due"]) == (sent["key"], TITLE, "Due tomorrow")
        if go == "mine":
            assert (again.get("f"), again["q"]) == ("1", "turned_in")
        elif go == "clear":
            assert (again.get("f"), again.get("q")) == (None, None)
        else:
            assert (again.get("f"), again["q"]) == (None, "needs_hand_in")
    assert dump(hers) == before


def test_the_words_a_card_carries_are_bounded_escaped_and_never_trusted(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A title, class or due line past its bound is a form a card does not make. One that
    was changed on the way is drawn only when no reading can be made, escaped, and is
    never stored or compared: with a reading, the card says what the record says."""
    sent = sent_by(card_of(hers), "Save", f="1")[1]
    forged = {**sent, "title": '<b>"Made-up" & more</b>', "go": "keep"}

    for name in ("title", "course", "due"):
        long = hers.post(LEAVE, data={**sent, name: "a" * 2000, "go": "keep"}, headers=PAGE)
        assert long.status_code == 422, name
    read = hers.post(LEAVE, data=forged, headers=PAGE)
    with monkeypatch.context() as patched:
        reading_fails(patched, StoreBusy())
        alone = hers.post(LEAVE, data=forged, headers=PAGE)
    stored = hers.post(SAVE, data={**forged, "go": "save"}, headers=PAGE)

    assert TITLE in said(read)
    assert "Made-up" not in said(read)
    assert '<b>"Made-up" & more</b>' in said(alone)
    assert "<b>" not in the_page(alone)
    assert sent_by(read, "Save")[1]["title"] == TITLE
    assert stored.status_code == 303
    assert stands(hers) == ("done", None)


ANSWER_LINES = re.compile(r'<template id="check-in-states"[^>]* data-answer-lines="([^"]*)"')
"""The table of her answer lines a page hands its script, as the page's one template
element carries it."""
SAID_UNDER_THE_TITLE = re.compile(
    r'<div class="check-in-update"><h2>([^<]*)</h2>(?:<p class="facts">([^<]*)</p>)?</div>'
)
"""The title and her answer line of the server's own "Not sure that saved" page."""
TURN_IN_STATES = ("turned_in", "needs_hand_in", "not_required", "unknown")
CONTROL_STATES = [
    {"f": finished, "n": not_finished, "q": quick, "m": more}
    for finished in (None, "1")
    for not_finished in (None, "1")
    for quick in (None, *TURN_IN_STATES)
    for more in (None, *TURN_IN_STATES)
]
"""Every state of a card's four answer controls, as a form sends them: the square, "Not
finished yet", the turn-in answer under the square and the one inside More, each absent
or with its value."""
STATUS_WORDS = (
    {"No update yet", "Done", "Not yet"},
    {"Turned in", "Still to turn in", "Nothing to turn in", "Not sure"},
)
"""The words of a work status and of a turn-in status, which are all an answer line holds."""


def lines_of(page: Response | str) -> dict[str, str]:
    """The table of answer lines a page hands its script."""
    text = page if isinstance(page, str) else page.text
    found = ANSWER_LINES.findall(text)
    assert len(found) == 1, len(found)
    table = json.loads(unescape(found[0]))
    assert isinstance(table, dict)
    return table


def key_of_controls(controls: dict[str, str | None]) -> str:
    """The key of one state of the four controls: the values of ``f``, ``n``, ``q`` and
    ``m`` as the form sends them, in that order, nothing for an absent one, with a bar
    between them."""
    return "|".join(controls[name] or "" for name in ("f", "n", "q", "m"))


@pytest.mark.parametrize(
    ("work_said", "hand_in", "marks"),
    [
        (None, None, {}),
        ("not_yet", None, {}),
        ("done", "needs_hand_in", {}),
        ("done", "unknown", {}),
        ("done", "needs_hand_in", {"a": "done", "t": "needs_hand_in"}),
    ],
    ids=["no update", "not yet", "done to turn in", "done not sure", "with her marks"],
)
def test_the_table_of_answer_lines_says_what_the_not_sure_page_says_for_every_state(
    hers: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    work_said: str | None,
    hand_in: str | None,
    marks: dict[str, str],
) -> None:
    """For every state of the four answer controls, the table a card hands its script
    holds the line the server's own "Not sure that saved" page says for a form with those
    controls, and no entry where that page says none because the card contradicts itself.
    The marks of her answers, which a form may carry or not, change no line."""
    elsewhere(hers, HISTORY, work_said, hand_in)
    card = card_of(hers)
    table = lines_of(card)
    base = {**sent_by(card, "Save")[1], **marks}
    for name in ("f", "n", "q", "m"):
        base.pop(name, None)
    states = {key_of_controls(controls): controls for controls in CONTROL_STATES}
    assert len(states) == len(CONTROL_STATES) == 100

    def fails(*_: object, **__: object) -> object:
        raise sqlite3.OperationalError

    expected: dict[str, str] = {}
    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "outcome", fails)
        for key, controls in states.items():
            sent = base | {name: value for name, value in controls.items() if value is not None}
            unsure = hers.post(SAVE, data=sent, headers=PAGE)
            assert unsure.status_code == 500, key
            found = SAID_UNDER_THE_TITLE.findall(unsure.text)
            assert len(found) == 1, key
            assert unescape(found[0][0]) == TITLE
            if found[0][1]:
                expected[key] = unescape(found[0][1])

    assert table == expected
    assert 0 < len(expected) < len(states)
    assert stands(hers) == (work_said, hand_in)


def test_the_table_of_answer_lines_holds_only_status_words_under_keys_of_the_controls(
    hers: TestClient,
) -> None:
    """Every key of the table is one state of the four controls, and every line is a work
    status alone or with a turn-in status: no title, no sentence and no other text."""
    elsewhere(hers, HISTORY, "done", "needs_hand_in")
    text = card_of(hers).text
    table = lines_of(text)
    work_words, turn_in_words = STATUS_WORDS

    assert set(table) <= {key_of_controls(controls) for controls in CONTROL_STATES}
    for line in table.values():
        assert isinstance(line, str)
        first, _, second = line.partition(", ")
        assert first in work_words, line
        assert second in turn_in_words | {""}, line
    assert table["1||turned_in|"] == "Done, Turned in"
    assert "1||turned_in|not_required" not in table
    assert TITLE not in ANSWER_LINES.findall(text)[0]


def test_every_page_that_carries_a_card_for_the_script_hands_it_the_same_table(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card, "Still checking" and the server's own "Not sure that saved" page hand the
    same table, whatever answers the form carried; the list and "Leave without saving?"
    hand none."""
    card = card_of(hers)
    sent = sent_by(card, "Save", f="1", q="turned_in")[1]
    checking = hers.post(OUTCOME, data=sent, headers=PAGE)

    def fails(*_: object, **__: object) -> object:
        raise sqlite3.OperationalError

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "outcome", fails)
        unsure = hers.post(SAVE, data=sent, headers=PAGE)
    leave = hers.post(LEAVE, data={**sent, "go": "back"}, headers=PAGE)

    assert ("Still checking" in said(checking), NOT_SURE in said(unsure)) == (True, True)
    assert lines_of(card) == lines_of(checking) == lines_of(unsure)
    assert "Leave without saving?" in said(leave)
    for page in (leave, hers.get(HOME, headers=PAGE)):
        assert "data-answer-lines" not in page.text
