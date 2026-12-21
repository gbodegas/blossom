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
    SCRIPT_SHA256,
    THEIRS,
    SetClock,
    fixture_settings,
    line_start,
    one_place,
    one_word,
    pinned,
    signed_in,
    spaces_folded,
    store_of,
    times_standing,
    with_real_clock,
)

PAGE = {"Accept": "text/html"}
ORIGIN = "https://testserver"
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
HOME = "/student/check-in"
SCRIPT = f"{HOME}/script.js"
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
TIMER_CALL = re.compile(r"\bsetTimeout\s*(?:\?\.\s*)?\(")
"""A call of the timer, plain (``setTimeout(``) or optional (``setTimeout?.(``), whatever
spaces, tabs or line breaks stand before its bracket or its ``?.``."""
NAVIGATION = re.compile(
    r"\blocation\s*(?:\??\.\s*(?:reload|assign|replace)\s*(?:\?\.\s*)?\("
    r"|(?:\.\s*href\s*)?=(?![=>]))"
)
"""Where a script sends the browser to a page: a call of the address's ``reload``,
``assign`` or ``replace``, or a value given to the address or to its ``href``. The call is
plain (``location.reload(``) or optional, with ``?.`` before the name
(``location?.reload(``), before the bracket (``location.reload?.(``) or both, whatever
spaces, tabs or line breaks stand between its parts."""
NAVIGATES = (
    "if (location.pathname + location.search === address) location.reload();",
    'else location.assign(address + "#reminders");',
    "if (attempt.address === words.finish) return location.replace(words.home);",
    "return location.replace(answer.url);",
)
"""Every line of the script that sends the browser to a page, in order, as exact text: the
page drawn again when it is the address asked for, that address otherwise, the list for
a Finish that ended, and the list a followed redirect names."""
CARD_PRESSES = """\
    // Each of the two presses stays a plain submit until its own work is done.
    if (mine) {
      mine.addEventListener("click", (event) => {
        unmark(["a", "t"]);
        box.checked = savedDone;
        if (opposite) opposite.checked = false;
        choose(quick, asSaved());
        choose(more, moreSaved);
        all("p.problem").forEach((line) => line.remove());
        all(".changed-box").forEach((box) => box.remove());
        render();
        event.preventDefault();
      });
    }
    if (clear) {
      clear.addEventListener("click", (event) => {
        unmark(["t"]);
        choose(quick, "");
        choose(more, "");
        all(".changed-box").forEach((box) => box.remove());
        render();
        event.preventDefault();
      });
    }
"""
"""A card's Undo my changes and Clear turn-in answer, as exact text: each takes away the
box that says what changed under the card, as the server's own answer to either press
draws no such box, and neither sends anything."""
CARD_ONLY = "const all = (selector) => Array.from(section.querySelectorAll(selector));"
"""What a card's handlers look in: that card's own section, so a press leaves every other
card as it was."""
NO_BOX = 'all(".changed-box").forEach((box) => box.remove());'
"""The line that takes the box away, in each of the two presses."""
CARD_PRESS_BREAKS = {
    "Undo my changes leaving the box": (
        '        all("p.problem").forEach((line) => line.remove());\n'
        '        all(".changed-box").forEach((box) => box.remove());\n',
        '        all("p.problem").forEach((line) => line.remove());\n',
    ),
    "Clear turn-in answer leaving the box": (
        '        choose(more, "");\n        all(".changed-box").forEach((box) => box.remove());\n',
        '        choose(more, "");\n',
    ),
}
"""Changes to the script's text that each leave the box of one press, as the text before
and the text after. Each is refused by the pins below."""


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


def navigations(script: str) -> list[str]:
    """The lines of a script's code that send the browser to a page, in order: one entry
    for each match of ``NAVIGATION``, the whole of the lines it stands on. The code is what
    follows the comment the file opens with, each line without the spaces at its ends, less
    every line that is a comment alone."""
    lines = [line.strip() for line in script.split("*/", 1)[1].split("\n")]
    code = "\n".join(line for line in lines if not line.startswith("//")) + "\n"
    return [
        code[code.rfind("\n", 0, found.start()) + 1 : code.index("\n", found.end())]
        for found in NAVIGATION.finditer(code)
    ]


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
    """The one timer of the script is the wait for an answer: ten seconds, set in one
    place, and all it does when it fires is end the wait with no answer. A timer is
    counted at each call of it, plain or optional (``setTimeout?.(``), whatever spaces,
    tabs or line breaks stand before its bracket or its ``?.``."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert source.count("const WAIT = 10000;") == 1
    assert len(TIMER_CALL.findall(source)) == 1
    assert source.count("setTimeout(() => done(null), WAIT)") == 1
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


def test_the_script_sends_the_browser_to_a_page_from_four_lines_alone() -> None:
    """Closed world, as exact text: the script draws a page again, or goes to another, from
    the four pinned lines and nowhere else."""
    assert navigations(routes.SCRIPT_FILE.read_text(encoding="utf-8")) == list(NAVIGATES)


@pytest.mark.parametrize(
    ("added", "timers", "sent"),
    [
        (
            "  requestAnimationFrame(function tick(ms) { if (ms >= 60000) location.reload?.();"
            " else requestAnimationFrame(tick); });\n",
            1,
            5,
        ),
        ("  window.setTimeout?.(() => window.location.reload?.(), 60000);\n", 2, 5),
        ("  setTimeout ?. (() => location ?. reload ?. (), 60000);\n", 2, 5),
        ("  if (late) location?.assign(words.home);\n", 1, 5),
        ("  if (late) location?.replace?.(words.home);\n", 1, 5),
        ("  window.setTimeout (() => window.location.reload(), 60000);\n", 2, 5),
        ("  window.setTimeout?.(() => {}, 60000);\n", 2, 4),
        ("  requestAnimationFrame(() => {});\n", 1, 4),
        ("  // Since 2026.\n", 1, 4),
    ],
)
def test_an_optional_call_of_the_timer_or_the_address_is_counted(
    added: str, timers: int, sent: int
) -> None:
    """A line put after the wait's length: a timer and a call of the address's ``reload``,
    ``assign`` or ``replace`` are counted when the call is plain and when it is optional
    (``setTimeout?.(``, ``location.reload?.(``, ``location?.reload(``), with or without
    spaces, and an animation frame that does nothing or a year in a comment adds none."""
    source = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    start, wait, rest = one_place(source, "  const WAIT = 10000;\n")
    script = start + wait + added + rest
    assert len(TIMER_CALL.findall(script)) == timers
    assert len(navigations(script)) == sent
    assert navigations(source) == list(NAVIGATES)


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


def card_press_problems(script: str) -> list[str]:
    """What is wrong with a script's text against the pinned text of a card's two presses
    that only change the card. Empty when the two handlers stand exactly once, the box is
    taken away in their two lines alone, and a card's handlers look only in its section.
    The pinned text and the script are compared with the spaces of their code folded
    outside strings: the comment the file opens with stays as written. A script already
    folded gives the same answer. The two handlers are counted only where they start a
    line; the other two texts are pieces of a line."""
    head, body = script.split("\n(() => {\n", 1)
    whole = f"{head}\n(() => {{\n{spaces_folded(body)}"
    problems = [
        f"{text!r} stands {times_standing(whole, pinned(text))} times"
        for text in (CARD_PRESSES, CARD_ONLY)
        if times_standing(whole, pinned(text)) != 1
    ]
    code = whole.split("*/", 1)[1]
    if code.count(spaces_folded(NO_BOX)) != 2 or code.count(".changed-box") != 2:
        problems.append("the box is taken away outside the two presses, or not by both")
    return problems


def test_undo_my_changes_and_clear_turn_in_answer_take_the_changed_box_away() -> None:
    """Closed world, as exact text: each of the two presses takes away the box that says
    what changed under its own card, beside the rest of its work, and sends nothing."""
    assert card_press_problems(routes.SCRIPT_FILE.read_text(encoding="utf-8")) == []
    undo, clear = CARD_PRESSES.split("    if (clear) {\n")
    for press in (undo, clear):
        assert press.count(NO_BOX) == 1
        assert press.index(NO_BOX) < press.index("render();") < press.index("preventDefault()")
        assert ".submit(" not in press
        assert "fetch(" not in press


@pytest.mark.parametrize("name", sorted(CARD_PRESS_BREAKS))
def test_the_card_presses_refuse_each_way_to_leave_the_box(name: str) -> None:
    """The script, the text before and the text after are each compared with the spaces of
    their code folded outside strings; the script as it is gives no problem. A text before
    that starts with a line's indentation is looked for at the start of a line."""
    start = line_start(CARD_PRESS_BREAKS[name][0])
    before, after = (start + spaces_folded(text) for text in CARD_PRESS_BREAKS[name])
    head, body = routes.SCRIPT_FILE.read_text(encoding="utf-8").split("\n(() => {\n", 1)
    script = f"{head}\n(() => {{\n{spaces_folded(body)}"
    assert card_press_problems(script) == [], name
    assert times_standing(script, before) == 1, name
    assert card_press_problems(script.replace(before, after)) != [], name
