# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what the check-in's script is handed: the file as pinned text, its route, the
sentences and addresses the pages carry for it, and the JSON answers it reads. What the
script does with them is shown by browser journeys, not here."""

import hashlib
import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from html import unescape

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in_saves import well_formed
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
    store_of,
    with_real_clock,
)

PAGE = {"Accept": "text/html"}
JSON = {"Accept": "application/json"}
ORIGIN = "https://testserver"
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
HOME = "/student/check-in"
SCRIPT = f"{HOME}/script.js"
SCRIPT_SHA256 = "cb3021a8c4bb5863a195ed263ab763becf2edc47fece0aac0d891af188dbecb6"
"""The SHA-256 of the script as served. Run its browser journeys again before pinning a new
value."""
MATH = "assignment-made-up-fractions"
STATES = {
    "data-outcome": f"{HOME}/outcome",
    "data-stop": f"{HOME}/stop-save",
    "data-result": f"{HOME}/result",
    "data-week": "/student/due-this-week",
    "data-unknown": "Not sure that saved",
    "data-checking": "Still checking",
    "data-stopped": "Stopped. Nothing changed. Your answers are still here.",
    "data-stopped-alone": "Stopped. Nothing changed.",
    "data-check-again": "Check again",
    "data-back-to-week": "Back to my week",
    "data-stop-save": "Stop that save",
    "data-save": "Save",
    "data-make-changes": "Make changes",
}
"""Everything the unknown-save states say and every address they use, as the page that
holds a Save or an All good! carries it for the script."""
UPDATE_WORDS = {
    "data-back-to-not-yet": "Back to Not yet. Your turn-in answer stays.",
    "data-off-the-list": "This comes off your turn-in list.",
    "data-not-yet": "Not yet",
    "data-to-turn-in": "needs_hand_in",
}
"""What the update page's form carries for the notes that come and go as she taps."""
NEVER_IN_THE_SCRIPT = (
    "/student",
    "Not sure that saved",
    "Still checking",
    "Stopped.",
    "Check again",
    "Stop that save",
    "Back to my week",
    "Make changes",
    "Back to Not yet",
    "comes off",
    " picked",
    "needs_hand_in",
)
"""Sentences, addresses and a state's name that the script reads from the page."""


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM on a Monday, her signed in, one made-up assignment
    with no update."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    with TestClient(
        create_app(settings), base_url=ORIGIN, follow_redirects=False, headers={"Origin": ORIGIN}
    ) as client:
        signed_in(client, HERS)
        store_of(client).upsert_assignments(
            [
                Assignment(
                    assignment_id=MATH,
                    course="Math",
                    title="Fractions practice sheet",
                    due_date=TODAY,
                    dependencies=[],
                    reported_submission_status="not_started",
                )
            ]
        )
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


def carried(page: str) -> dict[str, str]:
    """The hidden fields a page drew, as its form would send them."""
    found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page)
    return {name: unescape(value) for name, value in found}


def attributes(page: str, opening: str) -> dict[str, str]:
    """The attributes of the one tag of a page that starts with ``opening``."""
    tags = re.findall(re.escape(opening) + r"[^>]*>", page)
    assert len(tags) == 1, (opening, len(tags))
    return {name: unescape(value) for name, value in re.findall(r'([\w-]+)="([^"]*)"', tags[0])}


def update_page(client: TestClient) -> str:
    """The update page with the one assignment picked, by plain presses."""
    opening = carried(client.get(HOME, headers=PAGE).text)
    picker = client.post(f"{HOME}/page", data=opening | {"go": "picker"}, headers=PAGE)
    drawn = client.post(
        f"{HOME}/page", data=carried(picker.text) | {"p.0": "1", "go": "next"}, headers=PAGE
    )
    assert drawn.status_code == 200
    return drawn.text


def dataset_name(attribute: str) -> str:
    """A data attribute's name as a script reads it."""
    first, *rest = attribute.removeprefix("data-").split("-")
    return first + "".join(part.capitalize() for part in rest)


def test_the_script_is_the_pinned_text_served_under_the_flag(hers: TestClient) -> None:
    served = hers.get(SCRIPT)
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("text/javascript")
    assert served.headers["cache-control"] == "no-store"
    assert served.text.startswith("// SPDX-License-Identifier: AGPL-3.0-or-later\n")
    assert served.content == routes.SCRIPT_FILE.read_bytes()
    assert hashlib.sha256(served.content).hexdigest() == SCRIPT_SHA256, (
        "The check-in's script changed: run its browser journeys again, then pin the new value."
    )


def test_with_the_flag_off_the_script_has_no_address_and_no_page_names_it() -> None:
    settings = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": "2026-08-19",
        }
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        signed_in(client, HERS)
        assert client.get(SCRIPT).status_code == 404
        week = client.get("/student/due-this-week", headers=PAGE)
        assert week.status_code == 200
        assert "script.js" not in week.text
        assert "check-in" not in week.text


def test_the_script_holds_no_sentence_and_no_address_of_its_own() -> None:
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert not [words for words in NEVER_IN_THE_SCRIPT if words in source]
    for attribute in (*STATES, *UPDATE_WORDS, "data-counts", "data-status", "data-home"):
        assert dataset_name(attribute) in source, attribute


def test_the_script_sends_a_save_from_one_place_and_a_plain_form_from_one_other() -> None:
    """What the script holds for an ended sign-in and for a page the browser brought back:
    one request to a button's own address, one plain submit of a form to the form's own
    address, the gate's status read where a save is answered and where a key is looked up
    or stopped, and one way to the check-in's own address for a page with no form."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count("fetch(attempt.address") == 1
    assert source.count('getAttribute("formaction")') == 1
    assert source.count(".submit()") == 1
    assert source.count("status === 401") == 2
    assert source.count('outcome: "ended"') == 1
    assert source.count('read.outcome === "ended"') == 1
    assert source.count("location.replace(root.dataset.home)") == 1
    assert source.count("if (form) return plain(form);") == 1


def test_the_script_claims_no_save_itself_and_asks_with_the_whole_form() -> None:
    """What the script holds for a save whose answer it cannot trust: a redirect is the
    result only when its address names the attempt, by the receipt's own key or beside
    it; a look-up and a stop are each one request that carries the attempt's whole form;
    no key is put in an address; and the answer that asks for the page sends the form
    plainly, by the one plain submit, never to a button's own address."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count('at.searchParams.get("key") === attempt.key ||') == 1
    assert source.count('at.searchParams.get("attempt") === attempt.key') == 1
    assert source.count("if (result) return location.replace(answer.url);") == 1
    assert source.count("location.replace(") == 3
    look_up = 'asked(states.dataset.outcome, { method: "POST", body: attempt.body })'
    stop = 'asked(states.dataset.stop, { method: "POST", body: attempt.body })'
    assert (source.count(look_up), source.count(stop)) == (1, 1)
    assert source.count("states.dataset.outcome,") == 1
    assert source.count("states.dataset.stop,") == 1
    assert source.count("body: attempt.body") == 3
    assert "encodeURIComponent" not in source
    assert '"?key="' not in source
    asks = 'if (read && (read.outcome === "ended" || read.outcome === "page")) {\n'
    assert source.count(asks + "        plainly(attempt);") == 1
    assert source.count('"page"') == 1
    assert source.count("fetch(attempt.address") == 1
    assert source.count(".submit()") == 1


def test_a_look_up_and_a_stop_that_meet_an_ended_sign_in_are_the_gates_and_write_nothing(
    hers: TestClient,
) -> None:
    form = carried(update_page(hers))
    key = form["key"]
    sent = form | {"f.0": "1", "go": "save"}
    hers.cookies.clear()
    gate = {"detail": "Sign in first."}
    looked = hers.post(f"{HOME}/outcome", data=sent, headers=JSON)
    assert (looked.status_code, looked.json()) == (401, gate)
    stopped = hers.post(f"{HOME}/stop-save", data=sent, headers=JSON)
    assert (stopped.status_code, stopped.json()) == (401, gate)
    plain = hers.post(f"{HOME}/page", data=form | {"go": "update"}, headers=PAGE)
    assert plain.status_code == 401
    assert "data-check-in-kept" in plain.text
    assert f'name="key" value="{key}"' in plain.text
    signed_in(hers, HERS)
    assert hers.post(f"{HOME}/outcome", data=sent, headers=JSON).json() == {"outcome": "not_known"}
    assert store_of(hers).student_reports(MATH) == []


def test_every_page_with_a_save_or_all_good_carries_the_unknown_states_words_and_addresses(
    hers: TestClient,
) -> None:
    opening = hers.get(HOME, headers=PAGE).text
    update = update_page(hers)
    for page in (opening, update):
        said = attributes(page, '<template id="check-in-states"')
        assert {name: value for name, value in said.items() if name != "id"} == STATES
        assert "<template" not in page.replace('<template id="check-in-states"', "", 1)
    root = attributes(opening, '<div class="check-in"')
    assert root["data-status"] == f"{HOME}/status"
    assert root["data-home"] == HOME
    assert root["data-kind"] == "question"
    picker = hers.post(f"{HOME}/page", data=carried(opening) | {"go": "picker"}, headers=PAGE)
    assert 'id="check-in-states"' not in picker.text


def test_the_update_page_carries_both_notes_and_the_picker_every_count(hers: TestClient) -> None:
    form = attributes(update_page(hers), '<form method="post" action="/student/check-in/page"')
    assert {name: form[name] for name in UPDATE_WORDS} == UPDATE_WORDS
    opening = carried(hers.get(HOME, headers=PAGE).text)
    picker = hers.post(f"{HOME}/page", data=opening | {"go": "picker"}, headers=PAGE)
    counts = re.findall(r"data-counts='([^']*)'", picker.text)
    rows = len(re.findall(r'<input type="checkbox" name="p\.', picker.text))
    said = ["One picked", "Two picked", "Three picked"]
    assert 1 <= rows <= len(said)
    assert [json.loads(unescape(one)) for one in counts] == [said[:rows]]


def test_the_status_answer_draws_the_card_as_her_week_does_and_says_the_version(
    hers: TestClient,
) -> None:
    week = hers.get("/student/due-this-week", headers=PAGE).text
    pending = hers.get(f"{HOME}/status").json()
    assert pending["version"] == 0
    assert "Time for your check-in" in pending["block"]
    assert f'<div id="todays-check-in" data-status="{HOME}/status">{pending["block"]}</div>' in week
    good = hers.post(
        f"{HOME}/all-good", data=carried(hers.get(HOME, headers=PAGE).text) | {"go": "good"}
    )
    assert good.status_code == 303
    after = hers.get(f"{HOME}/status").json()
    assert after["version"] == 1
    assert "Checked in at 4:03 PM." in after["block"]
    assert "Time for your check-in" not in after["block"]
    assert after["block"] in hers.get("/student/due-this-week", headers=PAGE).text


def test_a_script_is_told_where_a_saved_key_shows_and_handed_a_new_key_for_a_stopped_one(
    hers: TestClient,
) -> None:
    form = carried(update_page(hers)) | {"f.0": "1", "go": "save"}
    key = form["key"]
    asked = f"{HOME}/outcome"
    assert hers.post(asked, data=form, headers=JSON).json() == {"outcome": "not_known"}
    stopped = hers.post(f"{HOME}/stop-save", data=form, headers=JSON).json()
    assert stopped["outcome"] == "stopped"
    assert well_formed(stopped["key"])
    assert stopped["key"] != key
    read = hers.post(asked, data=form, headers=JSON).json()
    assert read["outcome"] == "stopped"
    assert well_formed(read["key"])
    assert read["key"] not in (key, stopped["key"])
    late = hers.post(f"{HOME}/save", data=form, headers=PAGE)
    assert late.status_code == 409
    assert store_of(hers).student_reports(MATH) == []
    fresh = form | {"key": stopped["key"]}
    saved = hers.post(f"{HOME}/save", data=fresh, headers=PAGE)
    assert saved.status_code == 303
    result = f"{HOME}/result?key={stopped['key']}"
    assert saved.headers["location"] == result
    assert len(store_of(hers).student_reports(MATH)) == 1
    answer = {"outcome": "saved", "result": result}
    assert hers.post(asked, data=fresh, headers=JSON).json() == answer
    again = hers.post(f"{HOME}/stop-save", data=fresh, headers=JSON)
    assert again.json() == answer
    assert len(store_of(hers).student_reports(MATH)) == 1
    for path in ("outcome", "stop-save"):
        bare = hers.post(f"{HOME}/{path}", data={"key": stopped["key"]}, headers=JSON)
        assert bare.status_code == 422
        assert "outcome" not in bare.json()
