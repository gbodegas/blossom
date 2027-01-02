# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for a check-in press that meets a sign-in that has ended: the sign-in page keeps
what the form carried, a right student passphrase draws the card again, and the press
itself is never carried out. Every case reads the tables back."""

import hashlib
import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.household import ATTEMPT_LIMIT, TRIAL_COOKIE
from blossom.routes import check_in as routes
from blossom.routes.household import WAIT, WRONG
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.drafts import StoreBusy
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
    state_of,
    store_of,
    with_real_clock,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
CARD = f"{HOME}/homework/"
DRAWS = f"{HOME}/page"
SAVE = f"{HOME}/save"
UNDO = f"{HOME}/undo"
FINISH = f"{HOME}/finish"
OUTCOME = f"{HOME}/outcome"
STOP_SAVE = f"{HOME}/stop-save"
KEEPS = "/sign-in/check-in"
"""Where the sign-in page that keeps a check-in's fields sends its passphrase."""
MARK = "data-check-in-kept"
"""What the sign-in page's form is marked with when it keeps a check-in's fields."""
UNSAVED = "/sign-in?unsaved=1"
"""Where the gate sends a form that met no sign-in and is not one the sign-in page keeps: the
sign-in page that says it wasn't saved."""
SIGN_IN_PAGES_OFF = (
    "a101fc7216f72b267aaeb7d33f86f1333855cd3136ffbf82fea0903b0df120d2",
    "fcc3a269fde8c26a85299d483cfb6199948f586bf9b2863d6cd387daa24d52f8",
)
"""With the flag off, the SHA-256 of the sign-in page as it is asked for and of the one
that answers a wrong passphrase."""
SIGN_IN_PAGES_ON = (
    "0ed1417f032af5491cd112e53c21bc6d3dc5c523420f665eccb668cbdc05c1e1",
    "d19591bd7523544e7d4575408bfb46de0d424dd193f477400ffed93083d13fdd",
)
"""The same two on a trial copy, at the sign-in's own address."""
HOSTILE = 'the "blue" <folder> & pen'
"""Words in a field a form carries, with every mark a page must escape."""
CHANGED_HERE = "This changed while you were here."
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a press of these pages may touch: the check-in's four and her two chains."""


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
HISTORY = work("timeline", "Bronze age timeline", "History", date(2026, 12, 15))
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))


class _Forms(HTMLParser):
    """Reads each form of a page: its own attributes, and what it would send as it stands."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[dict[str, str], dict[str, str]]] = []
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append((given, {}))
            self._inside = True
        elif tag == "input" and self._inside and "name" in given:
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                self.forms[-1][1][given["name"]] = given.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False


def form_with(page: str, name: str) -> tuple[dict[str, str], dict[str, str]]:
    """The one form of a page that would send a field of this name: its attributes, and
    everything it would send."""
    reader = _Forms()
    reader.feed(page)
    found = [one for one in reader.forms if name in one[1]]
    assert len(found) == 1, (name, [sorted(one[1]) for one in reader.forms])
    return found[0]


def shas(*answers: object) -> tuple[str, ...]:
    """The SHA-256 of each answer's body."""
    return tuple(
        hashlib.sha256(answer.content).hexdigest()  # type: ignore[attr-defined]
        for answer in answers
    )


def trial_settings(**more: str) -> Settings:
    """A trial copy's settings on the pinned Monday."""
    return fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            **more,
        }
    )


def device(settings: Settings) -> TestClient:
    """A device on a new copy with these settings: no sign-in yet, no redirect followed,
    every form from the copy's own origin."""
    return TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM with her signed in and three made-up assignments:
    Math at Not yet, History with no update, Science Done and still to turn in."""
    with device(trial_settings()) as client:
        signed_in(client, HERS)
        records = store_of(client)
        records.upsert_assignments([MATH, HISTORY, SCIENCE])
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


def everything_kept(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a press could have written, for a before and after
    comparison."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


def card_form(client: TestClient, item: Assignment = HISTORY) -> dict[str, str]:
    """What one homework's card would send as it is drawn, without a press."""
    page = client.get(f"{CARD}{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return form_with(page.text, "seen")[1]


def history_done(client: TestClient) -> dict[str, str]:
    """Her Save of History as finished and turned in, as its card would send it."""
    return {**card_form(client), "f": "1", "q": "turned_in", "go": "save"}


def kept_by(answer: object) -> dict[str, str]:
    """The check-in's fields a sign-in page keeps, without the passphrase's own field."""
    text: str = answer.text  # type: ignore[attr-defined]
    attributes, fields = form_with(text, "passphrase")
    assert attributes["action"] == KEEPS
    assert MARK in attributes
    assert fields.pop("passphrase") == ""
    return fields


def statuses(client: TestClient, item: Assignment = HISTORY) -> list[str | None]:
    """Every work status her reports hold for one homework, oldest first."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def test_a_save_that_meets_an_ended_sign_in_is_answered_with_the_fields_and_writes_nothing(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    asked = hers.post(SAVE, data=sent, headers=PAGE)
    assert asked.status_code == 401
    assert asked.headers["cache-control"] == "no-store"
    assert "location" not in asked.headers
    assert "set-cookie" not in asked.headers
    assert "Who is this?" in asked.text
    fields = kept_by(asked)
    assert "go" not in fields
    assert fields == {name: value for name, value in sent.items() if name != "go"}
    assert (fields["f"], fields["q"]) == ("1", "turned_in")
    assert everything_kept(hers) == before


def test_her_passphrase_draws_the_card_again_with_her_answers_and_saves_nothing(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert back.headers["cache-control"] == "no-store"
    assert "Update homework" in back.text
    assert HERS not in back.text
    resumed = form_with(back.text, "seen")[1]
    assert (resumed["f"], resumed["q"]) == ("1", "turned_in")
    assert everything_kept(hers) == before
    saved = hers.post(SAVE, data={**resumed, "go": "save"}, headers=PAGE)
    assert saved.status_code == 303, saved.text
    assert saved.headers["location"] == f"{HOME}?saved={resumed['key']}"
    assert statuses(hers) == ["done"]


def test_a_save_that_did_arrive_is_stored_once_and_answered_its_line_after_the_sign_in(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    assert hers.post(SAVE, data=sent, headers=PAGE).status_code == 303
    after = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    assert fields["key"] == sent["key"]
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert everything_kept(hers) == after
    resumed = form_with(back.text, "seen")[1]
    assert resumed["key"] == sent["key"]
    again = hers.post(SAVE, data={**resumed, "go": "save"}, headers=PAGE)
    assert (again.status_code, again.headers["location"]) == (
        303,
        f"{HOME}?saved={sent['key']}",
    )
    assert everything_kept(hers) == after
    assert statuses(hers) == ["done"]


def test_a_press_that_only_draws_comes_back_as_its_card_with_her_answers(
    hers: TestClient,
) -> None:
    sent = {**card_form(hers), "f": "1", "q": "turned_in", "go": "back"}
    before = everything_kept(hers)
    hers.cookies.clear()
    asked = hers.post(DRAWS, data=sent, headers=PAGE)
    assert asked.status_code == 401
    back = hers.post(KEEPS, data={**kept_by(asked), "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert "Update homework" in back.text
    resumed = form_with(back.text, "seen")[1]
    assert (resumed["f"], resumed["q"]) == ("1", "turned_in")
    assert everything_kept(hers) == before


def test_a_card_kept_by_the_sign_in_is_compared_afresh_at_its_save(hers: TestClient) -> None:
    sent = history_done(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    store_of(hers).report_status(
        HISTORY.assignment_id, "not_yet", None, expected_head=None, now=AT_403, today=TODAY
    )
    before = everything_kept(hers)
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    resumed = form_with(back.text, "seen")[1]
    refused = hers.post(SAVE, data={**resumed, "go": "save"}, headers=PAGE)
    assert refused.status_code == 409, refused.text
    assert CHANGED_HERE in refused.text
    again = form_with(refused.text, "seen")[1]
    assert (again["f"], again["q"]) == ("1", "turned_in")
    assert again["key"] != sent["key"]
    assert everything_kept(hers) == before
    assert statuses(hers) == ["not_yet"]


def test_a_wrong_passphrase_shows_the_page_again_with_the_fields_and_is_counted(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    for _ in range(ATTEMPT_LIMIT):
        wrong = hers.post(KEEPS, data={**fields, "passphrase": "not one of ours"}, headers=PAGE)
        assert wrong.status_code == 422
        assert WRONG in wrong.text
        assert "set-cookie" not in wrong.headers
        assert kept_by(wrong) == fields
    waiting = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert waiting.status_code == 429
    assert WAIT in waiting.text
    assert int(waiting.headers["retry-after"]) >= 1
    assert "set-cookie" not in waiting.headers
    assert kept_by(waiting) == fields
    plain = hers.post("/sign-in", data={"passphrase": HERS}, headers=PAGE)
    assert plain.status_code == 429
    assert everything_kept(hers) == before


def test_wrong_tries_at_the_plain_sign_in_count_against_the_one_that_keeps_fields(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    for _ in range(ATTEMPT_LIMIT):
        assert hers.post("/sign-in", data={"passphrase": "no"}, headers=PAGE).status_code == 422
    waiting = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert waiting.status_code == 429
    assert kept_by(waiting) == fields


def test_a_parents_passphrase_goes_to_the_parents_home_and_drops_the_fields(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    back = hers.post(KEEPS, data={**fields, "passphrase": THEIRS}, headers=PAGE)
    assert back.status_code == 303
    assert back.headers["location"] == "/parent"
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert sent["key"] not in back.text
    assert "seen" not in back.text
    assert everything_kept(hers) == before


def test_a_sign_in_the_trial_page_ended_is_kept_the_same_way(hers: TestClient) -> None:
    sent = history_done(hers)
    before = everything_kept(hers)
    store = state_of(hers).check_in
    assert store is not None
    store.end_her_sign_ins(datetime.now(UTC) + timedelta(seconds=5))
    asked = hers.post(SAVE, data=sent, headers=PAGE)
    assert asked.status_code == 401
    assert kept_by(asked)["key"] == sent["key"]
    assert everything_kept(hers) == before


def test_what_a_form_carried_is_escaped_and_is_in_no_address_cookie_or_log(
    hers: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    sent = {**history_done(hers), "assignment": HOSTILE}
    before = everything_kept(hers)
    hers.cookies.clear()
    with caplog.at_level(logging.DEBUG):
        asked = hers.post(SAVE, data=sent, headers=PAGE)
        fields = kept_by(asked)
        back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert fields["assignment"] == HOSTILE
    assert HOSTILE not in asked.text
    assert "the &#34;blue&#34; &lt;folder&gt; &amp; pen" in asked.text
    assert back.status_code == 303, back.text
    assert back.headers["location"] == f"{HOME}?gone=1"
    for answer in (asked, back):
        told = "\n".join(f"{name}: {value}" for name, value in answer.headers.items())
        assert "folder" not in told
        assert sent["key"] not in told
    for record in caplog.records:
        line = record.getMessage()
        assert "folder" not in line
        assert sent["key"] not in line
        assert HERS not in line
    assert everything_kept(hers) == before


def test_only_this_origin_is_answered_with_the_fields(hers: TestClient) -> None:
    sent = history_done(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    elsewhere = {**PAGE, "Origin": "https://elsewhere.example"}
    refused = hers.post(SAVE, data=sent, headers=elsewhere)
    assert (refused.status_code, MARK in refused.text) == (403, False)
    assert sent["key"] not in refused.text
    signing = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=elsewhere)
    assert signing.status_code == 403
    assert "set-cookie" not in signing.headers


def test_a_form_these_pages_do_not_make_is_sent_to_the_plain_sign_in(hers: TestClient) -> None:
    sent = history_done(hers)
    hers.cookies.clear()
    typed = {"Content-Type": "application/x-www-form-urlencoded", **PAGE}
    hostile: dict[str, bytes] = {
        "a field of another name": urlencode({**sent, "note": "words"}).encode(),
        "a field twice": (urlencode(sent) + "&day=2026-12-14").encode(),
        "a key that has no key's shape": urlencode({**sent, "key": "short"}).encode(),
        "an answer of no closed value": urlencode({**sent, "q": "handed over"}).encode(),
        "a body past the bound": urlencode(
            {**sent, "seen": "a" * (routes.BODY_BYTES + 1)}
        ).encode(),
        "a body that is no form": b"\xff\xfe=%zz&&&",
        "nothing": b"",
    }
    for address in (SAVE, UNDO, DRAWS, OUTCOME, STOP_SAVE, FINISH):
        for name, body in hostile.items():
            asked = hers.post(address, content=body, headers=typed)
            assert (asked.status_code, asked.headers.get("location")) == (303, UNSAVED), (
                address,
                name,
            )
            assert asked.text == "", (address, name)
    many = hers.post(SAVE, files={"seen": ("seen.txt", b"words")}, headers=PAGE)
    assert (many.status_code, many.headers.get("location")) == (303, UNSAVED)
    passphrase_only = hers.post(KEEPS, data={"passphrase": HERS}, headers=PAGE)
    assert passphrase_only.status_code == 303
    assert passphrase_only.headers["location"] == WEEK


def test_every_press_of_a_card_is_kept_and_every_other_press_and_page_meets_the_gate(
    hers: TestClient,
) -> None:
    sent = history_done(hers)
    kept = {name: value for name, value in sent.items() if name != "go"}
    before = everything_kept(hers)
    hers.cookies.clear()
    for address in (SAVE, UNDO, DRAWS, OUTCOME, STOP_SAVE):
        asked = hers.post(address, data=sent, headers=PAGE)
        assert asked.status_code == 401, address
        assert kept_by(asked) == kept, address
        back = hers.post(KEEPS, data={**kept, "passphrase": HERS}, headers=PAGE)
        assert back.status_code == 200, address
        assert "Update homework" in back.text, address
        assert form_with(back.text, "seen")[1] == kept, address
        assert everything_kept(hers) == before, address
        hers.cookies.clear()
    for address in (
        f"{HOME}/stop",
        f"{HOME}/remind",
        f"/student/assignments/{HISTORY.assignment_id}/update",
        "/parent/check-in-trial",
    ):
        asked = hers.post(address, data=sent, headers=PAGE)
        assert (asked.status_code, asked.headers.get("location")) == (303, UNSAVED), address
        assert asked.text == "", address
    page = hers.get(HOME, headers=PAGE)
    assert (page.status_code, page.headers["location"]) == (
        303,
        "/sign-in?next=%2Fstudent%2Fcheck-in",
    )
    call = hers.post(SAVE, data=sent, headers={"Accept": "application/json"})
    assert (call.status_code, call.json()) == (401, {"detail": "Sign in first."})
    put = hers.put(SAVE, data=sent, headers=PAGE)
    assert (put.status_code, put.headers.get("location")) == (303, UNSAVED)
    signed_in(hers, THEIRS)
    refused = hers.post(SAVE, data=sent, headers=PAGE)
    assert refused.status_code == 403
    assert MARK not in refused.text
    assert everything_kept(hers) == before


def test_with_the_flag_off_the_gate_and_the_sign_in_page_are_what_they_were() -> None:
    off = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    form = {"day": TODAY.isoformat(), "rows": "[]"}
    with device(off) as client:
        for address in (SAVE, UNDO, FINISH, DRAWS, OUTCOME, STOP_SAVE):
            asked = client.post(address, data=form, headers=PAGE)
            assert (asked.status_code, asked.headers["location"]) == (303, UNSAVED)
            assert asked.text == ""
        for method in ("GET", "POST"):
            missing = client.request(
                method, KEEPS, data={"passphrase": HERS} if method == "POST" else None
            )
            assert (missing.status_code, missing.json()) == (404, {"detail": "Not Found"})
        plain = client.get("/sign-in", headers=PAGE)
        wrong = client.post("/sign-in", data={"passphrase": "no"}, headers=PAGE)
    assert (plain.status_code, wrong.status_code) == (200, 422)
    assert MARK not in plain.text
    assert shas(plain, wrong) == SIGN_IN_PAGES_OFF


def test_with_the_flag_on_the_plain_sign_in_page_is_the_same_bytes(hers: TestClient) -> None:
    hers.cookies.clear()
    plain = hers.get("/sign-in", headers=PAGE)
    wrong = hers.post("/sign-in", data={"passphrase": "no"}, headers=PAGE)
    assert MARK not in plain.text
    assert shas(plain, wrong) == SIGN_IN_PAGES_ON


def test_the_script_tells_the_gates_answer_by_its_status_and_the_pages_mark(
    hers: TestClient,
) -> None:
    script = hers.get(f"{HOME}/script.js").text
    assert f"form[{MARK}]" in script
    assert "answer.status === 401" in script


def test_the_sign_in_keeps_a_cards_title_class_and_due_words_and_the_card_is_drawn_from_them(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-in page keeps the title, class and due words a card carries. When no
    reading can be made as her passphrase comes back, the card is drawn from the form
    alone, with her answers, and nothing is written."""
    sent = history_done(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))

    def fails(*_: object, **__: object) -> object:
        raise StoreBusy

    with monkeypatch.context() as patched:
        patched.setattr(routes, "look_at", fails)
        back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)

    assert (fields["title"], fields["course"], fields["due"]) == (
        HISTORY.title,
        HISTORY.course,
        "Due tomorrow",
    )
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert "Update homework" in back.text
    assert HISTORY.title in back.text
    assert HERS not in back.text
    assert form_with(back.text, "seen")[1] == fields
    assert everything_kept(hers) == before
