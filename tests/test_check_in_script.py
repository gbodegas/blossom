# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what the check-in's script is handed: the file as pinned text, its route, the
sentences and addresses the pages carry for it, and that the application answers each
address it asks. What the script does with them is shown by browser journeys, not here."""

import hashlib
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from html import unescape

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
from blossom.stores.check_in_saves import CheckInSaves
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    SetClock,
    fixture_settings,
    one_word,
    signed_in,
    store_of,
    with_real_clock,
)

PAGE = {"Accept": "text/html"}
ORIGIN = "https://testserver"
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
HOME = "/student/check-in"
SCRIPT = f"{HOME}/script.js"
SCRIPT_SHA256 = "5cc8ca06709ea8160bd50d6195a10f2f949b0322561d54ccbf46f06b9a949dca"
"""The SHA-256 of the script as served. Run its browser journeys again before pinning a new
value."""
MATH = "assignment-made-up-fractions"
WEEK = "/student/due-this-week"
STATES = {
    "data-home": HOME,
    "data-week": WEEK,
    "data-save": f"{HOME}/save",
    "data-finish": f"{HOME}/finish",
    "data-outcome": f"{HOME}/outcome",
    "data-stop": f"{HOME}/stop-save",
    "data-unknown": "Not sure that saved",
    "data-check-again": "Check again",
    "data-back-to-week": "Back to my week",
}
"""Everything the script says and every address it asks while a press's outcome is not
known, as each page that holds a Save, a look-up, a stop or the button under the list
carries it."""
CARD_WORDS = {
    "data-back-to-not-yet": "Back to Not yet. Your turn-in answer stays.",
    "data-off-the-list": "This comes off your turn-in list.",
    "data-to-turn-in": "needs_hand_in",
}
"""What a card's form carries for the notes that come and go as she taps."""
ANSWER_LINES = "data-answer-lines"
"""The attribute in which every page that carries a card hands the script the table of
her answer lines, beside the words and addresses above."""
STATUS_WORDS = (
    "No update yet",
    "Done",
    "Not yet",
    "Turned in",
    "Still to turn in",
    "Nothing to turn in",
    "Not sure",
)
"""The words of the statuses an answer line is made of, which only the server holds."""
NEVER_IN_THE_SCRIPT = (
    "/student",
    "Not sure that saved",
    "Still checking",
    "Stopped.",
    "Check again",
    "Stop that save",
    "Back to my week",
    "Back to Not yet",
    "comes off",
    "needs_hand_in",
    "Saved:",
)
"""Sentences, addresses and a state's name that the script reads from the page."""
GONE_FROM_THE_SCRIPT = (
    "picker",
    "counts",
    "picked",
    "sitting",
    "result",
    "next-step",
    "nextstep",
    "skip",
    "version",
    "not_known",
    "makechanges",
    "stoppedalone",
)
"""Names of what the check-in does not have: a picker and its counts, sittings, a page of
its own for what a save came to, a next step, Skip, the day's version, and the answers a
look-up gave as data. Compared with the script in lower case."""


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


def card_page(client: TestClient) -> str:
    """The card of the one assignment, as its address draws it."""
    drawn = client.get(f"{HOME}/homework/{MATH}", headers=PAGE)
    assert drawn.status_code == 200
    return drawn.text


def is_a_page_of_the_check_in(answer: Response) -> bool:
    """Whether an answer is a page these routes draw, or the way to the list."""
    if answer.status_code == 303:
        return answer.headers["location"].split("?")[0] == HOME
    return answer.status_code in (200, 409, 422, 500) and '<div class="check-in"' in answer.text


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
        week = client.get(WEEK, headers=PAGE)
        assert week.status_code == 200
        assert "script.js" not in week.text
        assert "check-in" not in week.text


def test_the_script_holds_no_sentence_and_no_address_of_its_own() -> None:
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert not [words for words in NEVER_IN_THE_SCRIPT if words in source]
    for attribute in (*STATES, *CARD_WORDS):
        assert dataset_name(attribute) in source, attribute


def test_the_script_names_nothing_the_check_in_does_not_have() -> None:
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8").lower()
    assert not [name for name in GONE_FROM_THE_SCRIPT if name in source]


def test_ten_seconds_is_the_one_wait_the_script_names() -> None:
    """The one timer of the script is the wait for an answer, and the wait is the only
    number of four digits or more its code holds."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count("const WAIT = 10000;") == 1
    assert source.count("setTimeout(") == 1
    assert source.count("setTimeout(() => done(null), WAIT)") == 1
    assert re.findall(r"\d{4,}", source.split("*/", 1)[1]) == ["10000"]
    assert "setInterval" not in source


def test_the_script_sends_a_press_from_one_place_and_a_plain_form_from_one_other() -> None:
    """What the script holds for a press it sends itself: one request, to the address the
    press names; the four addresses whose presses it takes, each read from the page; one
    look-up of a press that got no answer, with what that press sent; one plain submit of
    a form, to the form's own address; and no request it stops."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count("fetch(attempt.address") == 1
    assert source.count("fetch(") == 3
    assert source.count('getAttribute("formaction")') == 1
    assert source.count("[words.save, words.outcome, words.stop, words.finish]") == 1
    assert source.count("words.save") == 1
    assert source.count(".submit()") == 1
    assert source.count("address: words.outcome") == 1
    assert "encodeURIComponent" not in source
    assert "abort" not in source.lower()


def test_the_script_claims_no_save_itself() -> None:
    """What the script holds for an answer it follows: a redirect is followed only to this
    application's list, and one that names a save only when it names this press's key;
    every other page it shows is one the server drew."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count('at.searchParams.get("saved")') == 1
    assert source.count("at.origin === location.origin") == 1
    assert source.count("at.pathname === words.home") == 1
    assert source.count("(named === null || named === attempt.key)") == 1
    assert source.count("location.replace(answer.url)") == 1
    assert source.count("location.replace(") == 2
    assert source.count("location.replace(words.home)") == 1
    assert source.count('querySelector(".check-in[data-kind]")') == 2
    assert source.count('querySelector("form[data-check-in-kept]")') == 1


def test_the_script_looks_her_answer_line_up_and_holds_no_status_word() -> None:
    """What the script holds for the line under the title of a press whose outcome is not
    known: the one attribute it reads the table from, one key made of the four answer
    controls as the press sends them, the title the form carried, one place the line is
    drawn, and no word of any status."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count("words." + dataset_name(ANSWER_LINES)) == 1
    assert source.count("JSON.parse(words.answerLines)") == 1
    assert source.count("JSON.parse(") == 1
    assert source.count('["f", "n", "q", "m"].map((name) => body.get(name) || "").join("|")') == 1
    assert source.count('body.get("title")') == 1
    assert source.count('made("p", "facts", attempt.line)') == 1
    assert source.count("attempt.line") == 2
    assert not [word for word in STATUS_WORDS if re.search(rf"\b{re.escape(word)}\b", source)]


def test_every_page_with_a_press_the_script_takes_carries_its_words_and_addresses(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    opening = hers.get(HOME, headers=PAGE).text
    card = card_page(hers)
    form = carried(card) | {"go": "save"}
    checking = hers.post(f"{HOME}/outcome", data=form, headers=PAGE)
    assert (checking.status_code, "Still checking" in checking.text) == (200, True)

    def fails(*_: object, **__: object) -> object:
        raise sqlite3.OperationalError

    with monkeypatch.context() as patched:
        patched.setattr(CheckInSaves, "outcome", fails)
        unsure = hers.post(f"{HOME}/save", data=form, headers=PAGE)
    assert (unsure.status_code, "Not sure that saved" in unsure.text) == (500, True)
    assert f'action="{HOME}/outcome"' in unsure.text
    for page in (opening, card, checking.text, unsure.text):
        said = attributes(page, '<template id="check-in-states"')
        assert (ANSWER_LINES in said) == (page != opening)
        said.pop(ANSWER_LINES, None)
        assert {name: value for name, value in said.items() if name != "id"} == STATES
        assert "<template" not in page.replace('<template id="check-in-states"', "", 1)
    root = attributes(opening, '<div class="check-in"')
    assert root["data-kind"] == "list"
    assert f'<form method="post" action="{STATES["data-finish"]}"' in opening
    assert f'formaction="{STATES["data-save"]}"' in card
    assert f'formaction="{STATES["data-stop"]}"' in checking.text
    assert f'action="{STATES["data-outcome"]}"' in checking.text


def test_a_page_with_no_such_press_carries_nothing_for_the_script(hers: TestClient) -> None:
    leave = hers.post(
        f"{HOME}/page", data=carried(card_page(hers)) | {"f": "1", "go": "back"}, headers=PAGE
    )
    assert (leave.status_code, "Leave without saving?" in leave.text) == (200, True)
    assert 'id="check-in-states"' not in leave.text
    pressed = hers.post(f"{HOME}/finish", data=carried(hers.get(HOME, headers=PAGE).text))
    assert pressed.status_code == 303
    checked_in = hers.get(HOME, headers=PAGE).text
    assert "You're checked in" in unescape(checked_in)
    assert 'id="check-in-states"' not in checked_in


def test_the_application_answers_every_address_the_script_asks(hers: TestClient) -> None:
    """A well-formed request to each address the pages hand the script is answered by a
    page of the check-in or the way to its list, never as an address or a method the
    application does not have."""
    card = carried(card_page(hers))
    answers = {
        "data-outcome": hers.post(STATES["data-outcome"], data=card | {"go": "save"}, headers=PAGE),
        "data-save": hers.post(STATES["data-save"], data=card | {"go": "save"}, headers=PAGE),
        "data-stop": hers.post(STATES["data-stop"], data=card | {"go": "stop"}, headers=PAGE),
        "data-home": hers.get(STATES["data-home"], headers=PAGE),
    }
    listed = carried(answers["data-home"].text)
    answers["data-finish"] = hers.post(STATES["data-finish"], data=listed, headers=PAGE)
    addresses = {name for name, value in STATES.items() if value.startswith("/")}
    assert set(answers) | {"data-week"} == addresses
    for name, answer in answers.items():
        assert is_a_page_of_the_check_in(answer), (name, answer.status_code)
    assert "Still checking" in answers["data-outcome"].text
    assert "You haven't changed anything yet." in unescape(answers["data-save"].text)
    assert "Stopped. Nothing changed." in answers["data-stop"].text
    assert answers["data-finish"].status_code == 303
    assert hers.get(STATES["data-week"], headers=PAGE).status_code == 200
    assert store_of(hers).student_reports(MATH) == []


def test_a_press_the_script_sends_that_meets_an_ended_sign_in_is_the_gates_and_writes_nothing(
    hers: TestClient,
) -> None:
    """Each press the script sends itself, and the plain form it sends after one, is
    answered 401 by the sign-in page that keeps the form, which is how the script knows
    that nothing ran."""
    card = carried(card_page(hers))
    key = card["key"]
    listed = carried(hers.get(HOME, headers=PAGE).text)
    hers.cookies.clear()
    sent = card | {"f": "1", "go": "save"}
    for name in ("data-save", "data-outcome", "data-stop"):
        gate = hers.post(STATES[name], data=sent, headers=PAGE)
        assert (gate.status_code, "data-check-in-kept" in gate.text) == (401, True), name
        assert '<div class="check-in"' not in gate.text
    finish = hers.post(STATES["data-finish"], data=listed, headers=PAGE)
    assert (finish.status_code, "data-check-in-kept" in finish.text) == (401, True)
    plain = hers.post(f"{HOME}/page", data=card | {"f": "1", "go": "keep"}, headers=PAGE)
    assert plain.status_code == 401
    assert "data-check-in-kept" in plain.text
    assert f'name="key" value="{key}"' in plain.text
    signed_in(hers, HERS)
    looked = hers.post(STATES["data-outcome"], data=sent, headers=PAGE)
    assert "Still checking" in looked.text
    assert store_of(hers).student_reports(MATH) == []
    assert one_word("Time for your check-in") in hers.get(f"{HOME}/status").json()["block"]


def test_a_card_carries_both_notes_and_the_state_that_stays_to_turn_in(hers: TestClient) -> None:
    form = attributes(card_page(hers), f'<form method="post" action="{HOME}/page"')
    assert {name: form[name] for name in CARD_WORDS} == CARD_WORDS


def test_the_status_answer_draws_the_card_as_her_week_does(hers: TestClient) -> None:
    week = hers.get(WEEK, headers=PAGE).text
    pending = hers.get(f"{HOME}/status").json()
    assert one_word("Time for your check-in") in pending["block"]
    assert f'<div id="todays-check-in" data-status="{HOME}/status">{pending["block"]}</div>' in week
    good = hers.post(f"{HOME}/finish", data=carried(hers.get(HOME, headers=PAGE).text))
    assert good.status_code == 303
    after = hers.get(f"{HOME}/status").json()
    assert "Checked in at 4:03 PM." in after["block"]
    assert one_word("Time for your check-in") not in after["block"]
    assert after["block"] in hers.get(WEEK, headers=PAGE).text
