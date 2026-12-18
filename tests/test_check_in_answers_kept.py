# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that a card's answers under More are kept where the quick answer is, and that a
card of another day is never stored: "Not finished yet" and a More turn-in answer through
the sign-in page and on the card drawn from its form alone, and a Save of an earlier day's
card of homework whose due words read the same on both days."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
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
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
TUESDAY_AT_410 = datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
HOME = "/student/check-in"
SAVE = f"{HOME}/save"
LEAVE = f"{HOME}/page"
KEEPS = "/sign-in/check-in"
STARTED_ON_MONDAY = "You started this on Monday. Press Save to keep it."
UNDER_MORE = {"n": "1", "m": "unknown"}
"""The two answers a card holds under More: "Not finished yet" and a turn-in answer."""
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


HISTORY = work("timeline", "Bronze age timeline", "History", TUESDAY)
POEM = work("poem", "Poem draft", "English", None)
"""Homework with no due date, whose due words read the same on every day."""


@contextmanager
def running(*items: Assignment) -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and exactly these
    made-up assignments, none of them updated."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    client = TestClient(
        create_app(settings),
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
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a card's press may touch."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


def said(page: Response) -> str:
    """The words of the check-in's own part of a page."""
    text = page.text
    start = text.index(">", text.index('<div class="check-in"')) + 1
    return words(text[start : text.index(f'<script defer src="{HOME}/script.js"')])


class _SaveForm(HTMLParser):
    """Reads the fields a page's forms would send, the way a browser does: a box or a
    choice is sent only when it is checked. It keeps the fields of the form whose button
    reads "Save"."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: dict[str, str] | None = None
        self._fields: dict[str, str] = {}
        self._in_button = False
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._fields = {}
        elif tag == "input" and "name" in given:
            choice = given.get("type") in ("checkbox", "radio")
            if not choice or "checked" in given:
                self._fields[given["name"]] = given.get("value", "")
        elif tag == "button":
            self._in_button = True
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._in_button:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._in_button:
            self._in_button = False
            if "".join(self._text).split() == ["Save"]:
                assert self.sent is None
                self.sent = self._fields


def card_sends(page: Response, **answers: str) -> dict[str, str]:
    """What a card's Save sends after she sets ``answers``, as a browser with scripts off
    reads the page."""
    reader = _SaveForm()
    reader.feed(page.text)
    assert reader.sent is not None, page.text
    return {**reader.sent, **answers}


def card_of(client: TestClient, item: Assignment) -> Response:
    """One homework's card, opened as its row opens it."""
    page = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return page


def test_answers_under_more_are_kept_through_the_sign_in_page() -> None:
    """A Save that meets an ended sign-in keeps "Not finished yet" and the More turn-in
    answer on the sign-in page, and signing in draws the card with both."""
    with running(HISTORY) as client:
        sent = card_sends(card_of(client, HISTORY), **UNDER_MORE)
        assert "f" not in sent
        assert "q" not in sent
        before = dump(client)
        client.cookies.clear()

        asked = client.post(SAVE, data=sent, headers=PAGE)
        found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', asked.text)
        kept = {name: unescape(value) for name, value in found}
        back = client.post(KEEPS, data={**kept, "passphrase": HERS}, headers=PAGE)
        drawn = card_sends(back)
        unchanged = dump(client) == before

    assert asked.status_code == 401
    assert (kept["key"], kept.get("n"), kept.get("m")) == (sent["key"], "1", "unknown")
    assert back.status_code == 200
    assert (drawn["key"], drawn.get("n"), drawn.get("m")) == (sent["key"], "1", "unknown")
    assert "f" not in drawn
    assert "q" not in drawn
    assert unchanged


def test_a_card_drawn_from_its_form_alone_keeps_answers_under_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A press that writes nothing, under a reading that fails: the card is drawn from its
    form alone with "Not finished yet" and the More turn-in answer as she set them."""

    def fails(*_: object, **__: object) -> object:
        raise sqlite3.OperationalError

    with running(HISTORY) as client:
        sent = {**card_sends(card_of(client, HISTORY), **UNDER_MORE), "go": "keep"}
        before = dump(client)
        with monkeypatch.context() as patched:
            patched.setattr(routes, "look_at", fails)
            answer = client.post(LEAVE, data=sent, headers=PAGE)
        drawn = card_sends(answer)
        unchanged = dump(client) == before

    assert answer.status_code == 500
    assert "Update homework" in said(answer)
    assert (drawn["key"], drawn.get("n"), drawn.get("m")) == (sent["key"], "1", "unknown")
    assert "f" not in drawn
    assert "q" not in drawn
    assert unchanged


def test_a_card_of_another_day_with_the_same_due_words_is_never_stored() -> None:
    """A card opened on Monday and saved on Tuesday is drawn again and nothing is written,
    for homework with no due date too, whose due words read the same on both days."""
    with running(POEM) as client:
        card = card_of(client, POEM)
        sent = card_sends(card, f="1", q="turned_in")
        with_clock(client, SetClock(TUESDAY, TUESDAY_AT_410))
        with_real_clock(client, SetClock(TUESDAY, TUESDAY_AT_410))
        again = card_sends(card_of(client, POEM))
        before = dump(client)

        answer = client.post(SAVE, data=sent, headers=PAGE)
        unchanged = dump(client) == before
        drawn = card_sends(answer)
        kept = client.post(SAVE, data=drawn, headers=PAGE)

    assert (again["due"], again["seen"]) == (sent["due"], sent["seen"])
    assert answer.status_code == 409
    assert STARTED_ON_MONDAY in said(answer)
    assert unchanged
    assert drawn["key"] != sent["key"]
    assert (drawn["day"], drawn["f"], drawn["q"]) == (TUESDAY.isoformat(), "1", "turned_in")
    assert (kept.status_code, kept.headers["location"]) == (303, f"{HOME}?saved={drawn['key']}")
