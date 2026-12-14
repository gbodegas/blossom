# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for a check-in press that meets a sign-in that has ended: the sign-in page keeps
what the form carried, a right student passphrase draws the page again, and the press
itself is never carried out. Every case reads the tables back."""

import hashlib
import json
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
from blossom.stores.check_in_saves import CheckInSaves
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
DRAWS = f"{HOME}/page"
SAVE = f"{HOME}/save"
ALL_GOOD = f"{HOME}/all-good"
KEEPS = "/sign-in/check-in"
"""Where the sign-in page that keeps a check-in's fields sends its passphrase."""
MARK = "data-check-in-kept"
"""What the sign-in page's form is marked with when it keeps a check-in's fields."""
SIGN_IN_PAGES_OFF = (
    "df47e57d4710922a317dcf16b245e5f6b41fc948d69120d81729ccdfff89f019",
    "47474ead60d0a894789eb2b8d1771c58006c3c489a973378d8e28d4e518aa81b",
)
"""With the flag off, the SHA-256 of the sign-in page as it is asked for and of the one
that answers a wrong passphrase."""
SIGN_IN_PAGES_ON = (
    "341ca69a05a1bdaaa63f74bd00cfb27461f26dc9a08980cee6608a12f9d16f45",
    "e96dcf27486bf86c0dd170d1ca1a1f69725231c57f4bcd1dcdcfa34321c70348",
)
"""The same two on a trial copy, at the sign-in's own address."""
NEXT_STEP = 'bring the "blue" <folder> & pen'
"""Words she typed, with every mark a page must escape."""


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
ADDED = work("map", "Map of the canal", "History", date(2026, 12, 15))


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


def everything_kept(client: TestClient) -> tuple[object, ...]:
    """All that a press could have written, for a before and after comparison."""
    records = store_of(client)
    saves = CheckInSaves(records)
    names = [item.assignment_id for item in (MATH, HISTORY, SCIENCE, ADDED)]
    return (
        [[one.status for one in records.student_reports(name)] for name in names],
        [[one.state for one in chain] for chain in records.hand_in_chains(names).values()],
        saves.record(TODAY),
        saves.version(TODAY),
        saves.saved_on(TODAY),
    )


def at(form: dict[str, str], item: Assignment) -> int:
    """The position of an assignment among the rows a form carries."""
    return [row[0] for row in json.loads(form["rows"])].index(item.assignment_id)


def picker_form(client: TestClient) -> dict[str, str]:
    """What the picker's form would send, reached from the opening question."""
    opening = form_with(client.get(HOME, headers=PAGE).text, "rows")[1]
    drawn = client.post(DRAWS, data={**opening, "go": "picker"}, headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return form_with(drawn.text, "rows")[1]


def update_form(client: TestClient, *items: Assignment) -> dict[str, str]:
    """What the update page's form would send for these assignments, untouched."""
    picker = picker_form(client)
    picks = {f"p.{at(picker, item)}": "1" for item in items}
    drawn = client.post(DRAWS, data={**picker, **picks, "go": "next"}, headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return form_with(drawn.text, "rows")[1]


def math_ticked(client: TestClient) -> dict[str, str]:
    """Her Save of Math as finished, as the update page would send it."""
    form = update_form(client, MATH)
    return {**form, f"f.{at(form, MATH)}": "1", "go": "save"}


def kept_by(answer: object) -> dict[str, str]:
    """The check-in's fields a sign-in page keeps, without the passphrase's own field."""
    text: str = answer.text  # type: ignore[attr-defined]
    attributes, fields = form_with(text, "passphrase")
    assert attributes["action"] == KEEPS
    assert MARK in attributes
    assert fields.pop("passphrase") == ""
    return fields


def test_a_save_that_meets_an_ended_sign_in_is_answered_with_the_fields_and_writes_nothing(
    hers: TestClient,
) -> None:
    sent = math_ticked(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    asked = hers.post(SAVE, data=sent, headers=PAGE)
    assert asked.status_code == 401
    assert asked.headers["cache-control"] == "no-store"
    assert "location" not in asked.headers
    assert "set-cookie" not in asked.headers
    assert "Who is this?" in asked.text
    fields = kept_by(asked)
    assert (sent["go"], fields["go"]) == ("save", "update")
    ticked = f"f.{at(sent, MATH)}"
    for name in ("day", "version", "rows", "key", "from", f"p.{at(sent, MATH)}", ticked):
        assert fields[name] == sent[name], name
    assert set(fields) <= set(sent)
    assert everything_kept(hers) == before


def test_her_passphrase_draws_the_page_again_with_her_draft_and_saves_nothing(
    hers: TestClient,
) -> None:
    sent = math_ticked(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert back.headers["cache-control"] == "no-store"
    assert 'data-kind="update"' in back.text
    assert HERS not in back.text
    resumed = form_with(back.text, "rows")[1]
    assert resumed[f"f.{at(resumed, MATH)}"] == "1"
    assert resumed["key"] != sent["key"]
    assert everything_kept(hers) == before
    saved = hers.post(SAVE, data={**resumed, "go": "save"}, headers=PAGE)
    assert saved.status_code == 303, saved.text
    assert [one.status for one in store_of(hers).student_reports(MATH.assignment_id)] == [
        "not_yet",
        "done",
    ]
    assert CheckInSaves(store_of(hers)).version(TODAY) == 1


def test_a_save_that_did_arrive_shows_its_receipt_after_the_sign_in(hers: TestClient) -> None:
    sent = math_ticked(hers)
    assert hers.post(SAVE, data=sent, headers=PAGE).status_code == 303
    after = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    assert fields["key"] == sent["key"]
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 303
    assert back.headers["location"] == f"{HOME}/result?key={sent['key']}"
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert everything_kept(hers) == after


def test_all_good_is_not_carried_out_by_signing_in(hers: TestClient) -> None:
    opening = form_with(hers.get(HOME, headers=PAGE).text, "rows")[1]
    before = everything_kept(hers)
    hers.cookies.clear()
    asked = hers.post(ALL_GOOD, data={**opening, "go": "good"}, headers=PAGE)
    assert asked.status_code == 401
    back = hers.post(KEEPS, data={**kept_by(asked), "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert 'data-kind="question"' in back.text
    assert "Does this list look right?" in back.text
    assert everything_kept(hers) == before
    assert CheckInSaves(store_of(hers)).record(TODAY) is None


def test_a_press_that_only_draws_comes_back_to_its_own_page_with_her_picks(
    hers: TestClient,
) -> None:
    picker = picker_form(hers)
    pick = f"p.{at(picker, HISTORY)}"
    hers.cookies.clear()
    asked = hers.post(DRAWS, data={**picker, pick: "1", "go": "next"}, headers=PAGE)
    assert asked.status_code == 401
    back = hers.post(KEEPS, data={**kept_by(asked), "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert 'data-kind="picker"' in back.text
    assert form_with(back.text, "rows")[1][pick] == "1"


def test_the_page_is_compared_afresh_after_the_sign_in(hers: TestClient) -> None:
    sent = math_ticked(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    store_of(hers).upsert_assignments([ADDED])
    before = everything_kept(hers)
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 409, back.text
    assert "Your list just changed" in back.text
    assert everything_kept(hers) == before


def test_a_wrong_passphrase_shows_the_page_again_with_the_fields_and_is_counted(
    hers: TestClient,
) -> None:
    sent = math_ticked(hers)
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
    sent = math_ticked(hers)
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
    sent = math_ticked(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    fields = kept_by(hers.post(SAVE, data=sent, headers=PAGE))
    back = hers.post(KEEPS, data={**fields, "passphrase": THEIRS}, headers=PAGE)
    assert back.status_code == 303
    assert back.headers["location"] == "/parent"
    assert back.headers["set-cookie"].startswith(f"{TRIAL_COOKIE}=")
    assert sent["key"] not in back.text
    assert "rows" not in back.text
    assert everything_kept(hers) == before


def test_a_sign_in_the_trial_page_ended_is_kept_the_same_way(hers: TestClient) -> None:
    sent = math_ticked(hers)
    before = everything_kept(hers)
    store = state_of(hers).check_in
    assert store is not None
    store.end_her_sign_ins(datetime.now(UTC) + timedelta(seconds=5))
    asked = hers.post(SAVE, data=sent, headers=PAGE)
    assert asked.status_code == 401
    assert kept_by(asked)["key"] == sent["key"]
    assert everything_kept(hers) == before


def test_what_she_typed_is_escaped_and_is_in_no_address_cookie_or_log(
    hers: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    form = update_form(hers, SCIENCE)
    sent = {**form, f"s.{at(form, SCIENCE)}": NEXT_STEP, "go": "save"}
    hers.cookies.clear()
    with caplog.at_level(logging.DEBUG):
        asked = hers.post(SAVE, data=sent, headers=PAGE)
        fields = kept_by(asked)
        back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert fields[f"s.{at(form, SCIENCE)}"] == NEXT_STEP
    assert NEXT_STEP not in asked.text
    assert "bring the &#34;blue&#34; &lt;folder&gt; &amp; pen" in asked.text
    assert back.status_code == 200, back.text
    for answer in (asked, back):
        told = "\n".join(f"{name}: {value}" for name, value in answer.headers.items())
        assert "folder" not in told
        assert sent["key"] not in told
    for record in caplog.records:
        line = record.getMessage()
        assert "folder" not in line
        assert sent["key"] not in line
        assert HERS not in line


def test_only_this_origin_is_answered_with_the_fields(hers: TestClient) -> None:
    sent = math_ticked(hers)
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
    sent = math_ticked(hers)
    hers.cookies.clear()
    typed = {"Content-Type": "application/x-www-form-urlencoded", **PAGE}
    hostile: dict[str, bytes] = {
        "a field of another name": urlencode({**sent, "note": "words"}).encode(),
        "a field twice": (urlencode(sent) + "&day=2026-12-14").encode(),
        "rows that cannot be read": urlencode({**sent, "rows": "[[1]]"}).encode(),
        "a body past the bound": urlencode({**sent, "s.0": "a" * (routes.BODY_BYTES + 1)}).encode(),
        "a body that is no form": b"\xff\xfe=%zz&&&",
        "nothing": b"",
    }
    for name, body in hostile.items():
        asked = hers.post(SAVE, content=body, headers=typed)
        assert (asked.status_code, asked.headers.get("location")) == (303, "/sign-in"), name
        assert asked.text == "", name
    many = hers.post(SAVE, files={"rows": ("rows.txt", b"words")}, headers=PAGE)
    assert (many.status_code, many.headers.get("location")) == (303, "/sign-in")
    passphrase_only = hers.post(KEEPS, data={"passphrase": HERS}, headers=PAGE)
    assert passphrase_only.status_code == 303
    assert passphrase_only.headers["location"] == WEEK


def test_every_other_press_and_page_meets_the_gate_as_it_does_without_this(
    hers: TestClient,
) -> None:
    sent = math_ticked(hers)
    before = everything_kept(hers)
    hers.cookies.clear()
    for address in (
        f"{HOME}/stop-save",
        f"{HOME}/undo",
        f"{HOME}/stop",
        f"{HOME}/elsewhere",
        f"/student/assignments/{MATH.assignment_id}/update",
        "/parent/check-in-trial",
    ):
        asked = hers.post(address, data=sent, headers=PAGE)
        assert (asked.status_code, asked.headers.get("location")) == (303, "/sign-in"), address
        assert asked.text == "", address
    page = hers.get(HOME, headers=PAGE)
    assert (page.status_code, page.headers["location"]) == (
        303,
        "/sign-in?next=%2Fstudent%2Fcheck-in",
    )
    call = hers.post(SAVE, data=sent, headers={"Accept": "application/json"})
    assert (call.status_code, call.json()) == (401, {"detail": "Sign in first."})
    put = hers.put(SAVE, data=sent, headers=PAGE)
    assert (put.status_code, put.headers.get("location")) == (303, "/sign-in")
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
    form = {"day": TODAY.isoformat(), "version": "0", "rows": "[]", "key": "", "from": ""}
    with device(off) as client:
        for address in (SAVE, ALL_GOOD, DRAWS):
            asked = client.post(address, data=form, headers=PAGE)
            assert (asked.status_code, asked.headers["location"]) == (303, "/sign-in")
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
