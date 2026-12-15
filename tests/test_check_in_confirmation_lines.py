# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the lines a card's press is answered with: "Blossom already has this" and what
its address signs, the line of a save that wrote one report, the "Not sure that saved"
line, the answer to a key that is settled, and that a card's carried title is for display
alone. Every press is a plain form post of the fields the page drew."""

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import row_of
from blossom.noticing import read_everything
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in_saves import CheckInSaves, KeyStopped, NotSaved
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
STOP_SAVE = f"{HOME}/stop-save"
HAS_KEY = "check_in_has_key"
"""Where the running application holds the key "Blossom already has this" is signed with."""
ALREADY_HAS = "Blossom already has this"
STOPPED = "Stopped. Nothing changed. Your answers are still here."
NOT_SURE = "Not sure that saved"
CHANGED_HERE = "This changed while you were here."
WORDS_CHANGED = "Its title, class or due day changed."
NOTHING_YET = "You haven't changed anything yet."
STARTED_ON_MONDAY = "You started this on Monday. Press Save to keep it."
ANSWER_LINES = re.compile(r'<template id="check-in-states"[^>]* data-answer-lines="([^"]*)"')
"""The table of her answer lines a card hands its script."""
SAID_UNDER_THE_TITLE = re.compile(
    r'<div class="check-in-update"><h2>([^<]*)</h2>(?:<p class="facts">([^<]*)</p>)?</div>'
)
"""The title and her answer line of the "Not sure that saved" page."""
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a card's press may touch: the check-in's four and her two chains."""


def work(name: str, title: str, course: str, due: date) -> Assignment:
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
TITLE = HISTORY.title
LINE = f"{ALREADY_HAS}: {TITLE} Done, Turned in"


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


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy with Math due today and History due tomorrow."""
    with running(MATH, HISTORY) as client:
        yield client


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a card's press may touch."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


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


def stop(client: TestClient, key: str) -> None:
    """Settle a save key as stopped, as "Stop that save" does."""
    stopped = CheckInSaves(store_of(client)).stop(key, now=AT_403, today=TODAY)
    assert isinstance(stopped, KeyStopped)


def the_page(page: Response) -> str:
    """The check-in's own part of a page: what its root holds, up to the page's script."""
    text = page.text
    start = text.index(">", text.index('<div class="check-in"')) + 1
    return text[start : text.index(f'<script defer src="{HOME}/script.js"')]


def said(page: Response) -> str:
    """The words of the check-in's own part of a page."""
    return words(the_page(page))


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


def card_of(client: TestClient, item: Assignment = HISTORY) -> Response:
    """One homework's card, opened as its row opens it."""
    page = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return page


def already_has(client: TestClient) -> str:
    """A Save of answers Blossom already has, made over a change elsewhere: where it sends
    her."""
    sent = card_sends(card_of(client), f="1", q="turned_in")
    elsewhere(client, HISTORY, "done", "turned_in")
    answer = client.post(SAVE, data=sent, headers=PAGE)
    assert answer.status_code == 303, answer.text
    where = answer.headers["location"]
    assert where.startswith(f"{HOME}?has={HISTORY.assignment_id}&key={sent['key']}&d=")
    return where


def test_a_change_of_only_the_turn_in_status_elsewhere_takes_the_line_away(
    hers: TestClient,
) -> None:
    """The address of "Blossom already has this" signs the turn-in status too: once only
    that status changes on another device, the list says nothing of it, and drawing the
    list writes nothing."""
    where = already_has(hers)
    first = hers.get(where, headers=PAGE)
    work_before = dump(hers)["student_reports"]

    elsewhere(hers, HISTORY, None, "needs_hand_in")
    after_change = dump(hers)
    reloaded = hers.get(where, headers=PAGE)
    again = hers.get(where, headers=PAGE)

    assert LINE in said(first)
    assert after_change["student_reports"] == work_before
    assert ALREADY_HAS not in said(reloaded)
    assert ALREADY_HAS not in said(again)
    assert the_page(reloaded) == the_page(hers.get(HOME, headers=PAGE))
    assert dump(hers) == after_change


def test_stop_that_save_over_answers_blossom_already_has_goes_to_the_list_with_the_line(
    hers: TestClient,
) -> None:
    """ "Stop that save" where the homework moved and the record equals her answers: the
    list with "Blossom already has this", and never the box that says it changed."""
    sent = card_sends(card_of(hers), f="1", q="turned_in")
    elsewhere(hers, HISTORY, "done", "turned_in")

    answer = hers.post(STOP_SAVE, data=sent, headers=PAGE)

    assert answer.status_code == 303, said(answer)
    where = answer.headers["location"]
    assert where.startswith(f"{HOME}?has={HISTORY.assignment_id}&key={sent['key']}&d=")
    assert LINE in said(hers.get(where, headers=PAGE))


@pytest.mark.parametrize("carried", ["Another title made up", None], ids=["differs", "absent"])
def test_a_carried_title_that_differs_or_is_absent_is_never_compared(
    hers: TestClient, carried: str | None
) -> None:
    """A form whose carried title is not the record's, or that carries none, gets no box
    that says the title, class or due day changed: the card is drawn from the record."""
    sent = card_sends(card_of(hers), f="1")
    del sent["title"]
    if carried is not None:
        sent["title"] = carried
    stop(hers, sent["key"])

    answer = hers.post(SAVE, data=sent, headers=PAGE)

    shown = said(answer)
    assert STOPPED in shown
    assert CHANGED_HERE not in shown
    assert WORDS_CHANGED not in shown
    assert card_sends(answer)["title"] == TITLE


def test_without_the_confirmation_key_no_address_draws_the_line(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An application that holds no confirmation key says "Blossom already has this" for
    no address, one made while it held the key among them."""
    where = already_has(hers)
    with_key = hers.get(where, headers=PAGE)

    monkeypatch.setattr(hers.app.state, HAS_KEY, None)  # type: ignore[attr-defined]
    without = hers.get(where, headers=PAGE)

    assert LINE in said(with_key)
    assert without.status_code == 200
    assert ALREADY_HAS not in said(without)
    assert the_page(without) == the_page(hers.get(HOME, headers=PAGE))


def test_without_the_confirmation_key_a_save_blossom_already_has_goes_to_the_plain_list(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no confirmation key, a Save of answers Blossom already has is answered by the
    list's own address, with nothing asked of it, and nothing is written."""
    assert isinstance(getattr(hers.app.state, HAS_KEY), bytes)  # type: ignore[attr-defined]
    monkeypatch.setattr(hers.app.state, HAS_KEY, None)  # type: ignore[attr-defined]
    sent = card_sends(card_of(hers), f="1", q="turned_in")
    elsewhere(hers, HISTORY, "done", "turned_in")
    before = dump(hers)

    answer = hers.post(SAVE, data=sent, headers=PAGE)

    assert (answer.status_code, answer.headers["location"]) == (303, HOME)
    assert dump(hers) == before


def test_a_digest_of_another_shape_draws_the_plain_list(hers: TestClient) -> None:
    """An address whose digest is not 64 lowercase hex digits, text outside ASCII among
    them, draws the list with no line and is never compared."""
    where = already_has(hers)
    asked = dict(pair.split("=") for pair in where.split("?")[1].split("&"))
    plain = the_page(hers.get(HOME, headers=PAGE))
    shapes = (asked["d"].upper(), asked["d"] + "0", "g" * 64, chr(233) * 64, chr(233))

    for digest in shapes:
        listed = hers.get(HOME, params={**asked, "d": digest}, headers=PAGE)
        assert listed.status_code == 200, ascii(digest)
        assert the_page(listed) == plain, ascii(digest)
    assert LINE in said(hers.get(HOME, params=asked, headers=PAGE))


def test_a_settled_key_is_answered_before_the_day_and_the_store(hers: TestClient) -> None:
    """A Save under a stopped key is answered as stopped at once. A card with nothing
    answered is never told "You haven't changed anything yet", and a card of another day
    still says it was stopped, beside the day it was started on. Nothing is stored."""
    unanswered = card_sends(card_of(hers))
    other_day = card_sends(card_of(hers, MATH), f="1")
    stop(hers, unanswered["key"])
    stop(hers, other_day["key"])
    before = dump(hers)

    same_day = hers.post(SAVE, data=unanswered, headers=PAGE)
    with_clock(hers, SetClock(TUESDAY, TUESDAY_AT_410))
    with_real_clock(hers, SetClock(TUESDAY, TUESDAY_AT_410))
    next_day = hers.post(SAVE, data=other_day, headers=PAGE)

    assert same_day.status_code == 409
    assert STOPPED in said(same_day)
    assert NOTHING_YET not in said(same_day)
    assert next_day.status_code == 409
    assert STOPPED in said(next_day)
    assert STARTED_ON_MONDAY in said(next_day)
    assert card_sends(next_day)["f"] == "1"
    assert dump(hers) == before


def test_a_turn_in_only_save_keeps_the_work_status_that_stands_on_its_line(
    hers: TestClient,
) -> None:
    """A Save that writes only a turn-in report keeps the work status that stands with it:
    the list's line and the card's own line say Done beside the turn-in answer."""
    elsewhere(hers, HISTORY, "done")
    work_before = dump(hers)["student_reports"]
    sent = card_sends(card_of(hers), q="turned_in")

    answer = hers.post(SAVE, data=sent, headers=PAGE)

    assert (answer.status_code, answer.headers["location"]) == (
        303,
        f"{HOME}?saved={sent['key']}",
    )
    assert dump(hers)["student_reports"] == work_before
    listed = said(hers.get(answer.headers["location"], headers=PAGE))
    assert f"Saved: {TITLE} Done, Turned in" in listed
    assert "You saved Done, Turned in at" in said(card_of(hers))


def test_the_not_sure_line_is_over_the_statuses_the_card_was_drawn_over(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the record moved elsewhere, a Save whose outcome is not known says her answer
    line over the statuses her card was drawn over, the line the card's own table holds
    for those controls, and never over what the record came to have."""
    card = card_of(hers)
    found = ANSWER_LINES.findall(card.text)
    assert len(found) == 1
    table = json.loads(unescape(found[0]))
    sent = card_sends(card, n="1")
    elsewhere(hers, HISTORY, "done", "turned_in")
    before = dump(hers)

    def not_saved(*_: object, **__: object) -> object:
        return NotSaved()

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "save", not_saved)
        unsure = hers.post(SAVE, data=sent, headers=PAGE)

    assert unsure.status_code == 500
    assert NOT_SURE in said(unsure)
    lines = SAID_UNDER_THE_TITLE.findall(unsure.text)
    assert [(unescape(title), unescape(line)) for title, line in lines] == [(TITLE, "Not yet")]
    assert table["|1||"] == "Not yet"
    assert dump(hers) == before
