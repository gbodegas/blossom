# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of her press of Remind on her week, and of the neutral state, as pinned text of the
check-in's script: whether the press asks to take another device's place is read at the
tap, a tap while one is on its way does nothing, the subscription and the request each get
the script's wait, the turn moves at the tap and again when the request is answered or
outlasts the wait, each of the server's three answers is drawn as it says, and any other
outcome draws the neutral state and asks the status one time. Also the neutral state's
sentence, carried on the page. What the script does with those lines in a browser is shown
by browser journeys, not here."""

import re
from collections.abc import Iterator
from html import unescape
from typing import Final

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
from tests.support import HERS, THEIRS, fixture_settings, signed_in

COULD_NOT_TELL: Final = "We couldn't tell if reminders are on."
"""The neutral state's sentence, with the straight apostrophe of the module's others."""
THE_PRESS: Final = """\
    const remind = async () => {
      const replace = shows === "other";
      if (pressing) return;
      pressing = true;
      turn += 1;
      try {
        if (!canSubscribe() || typeof Notification === "undefined") return say(words.homeScreen);
        if ((await Notification.requestPermission()) !== "granted") return say(words.denied);
        const text = words.publicKey.replace(/-/g, "+").replace(/_/g, "/");
        const key = Uint8Array.from(atob(text), (letter) => letter.charCodeAt(0));
        const subscribed = await within(
          window.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }),
        );
        if (!subscribed) return say(words.failed);
        const given = subscribed.toJSON();
        const answer = await within(
          post(words.remind, {
            endpoint: given.endpoint,
            p256dh: given.keys.p256dh,
            auth: given.keys.auth,
            ...(replace ? { replace: true } : {}),
          }),
        );
        turn += 1;
        if (answer && answer.code === 200 && answer.said === words.on) {
          say(answer.said);
          return go(words.week);
        }
        if (answer && answer.code === 409 && answer.said === words.other) return redraw("other");
        if (answer && answer.code === 422) return say(answer.said);
        neutral();
        refresh();
      } catch (error) {
        // Only what comes before the request can fail here: nothing was sent.
        say(words.failed);
      } finally {
        pressing = false;
      }
    };
"""
"""Her press of Remind, as exact text."""
THE_NEUTRAL_STATE: Final = """\
    const neutral = () => {
      if (!remindButton || !testButton || !stopForm) return;
      shows = "unknown";
      say(words.couldNotTell);
      testButton.hidden = true;
      stopForm.hidden = true;
      remindButton.hidden = false;
      remindButton.textContent = words.toCheckIn;
    };
"""
"""The neutral state, as exact text: its sentence, the test and the stop hidden, and the
ordinary button shown under its own words, never the offer's. It is drawn whatever the part
showed before, since it sets what the part shows to a state no answer gives."""
ASKED: Final = (
    "const status = await within(statusAt(place.dataset.status));",
    "if (asked !== turn || pressing) return;",
    "if (!status) return neutral();",
)
"""The status request's lines, in order: within the wait, nothing drawn unless it is the
last asking and no press is on its way, and the neutral state when it gets no answer."""
PRESSING: Final = (
    "let pressing = false;",
    "if (asked !== turn || pressing) return;",
    "if (pressing) return;",
    "pressing = true;",
    "pressing = false;",
)
"""Every line that names whether a press is on its way, in order."""
TURN: Final = (
    "let turn = 0;",
    "turn += 1;",
    "const asked = turn;",
    "if (asked !== turn || pressing) return;",
    "turn += 1;",
    "turn += 1;",
)
"""Every line that names the turn, in order: the status request's three, the tap's and the
answer's."""
NEUTRAL: Final = (
    "const neutral = () => {",
    "if (!status) return neutral();",
    "neutral();",
)
"""Every line that names the neutral state, in order."""
SHOWING: Final = (
    'testButton.hidden = state !== "mine";',
    'stopForm.hidden = state !== "mine";',
    'remindButton.hidden = state !== "other" && state !== "off";',
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    "remindButton.hidden = false;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
)
"""Every line that shows or hides a control, in order: the test and the stop are shown only
by a status answer that says this device; the neutral state, a refusal and a confirmed stop
only hide them."""
REDRAWN: Final = (
    'if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");',
    'else redraw("off");',
    'if (answer && answer.code === 409 && answer.said === words.other) return redraw("other");',
)
"""Every line that sets the part from an answer: the status answer's two, and the 409 that
says another device is enrolled."""
ASKING: Final = (
    "const refresh = async () => {",
    "refresh();",
    "refresh();",
    'window.addEventListener("pageshow", refresh);',
    'if (document.visibilityState === "visible") refresh();',
)
"""Every line that names the status request, in order: the press's one recovery request,
the one after a refused test or stop, and the two when the page is shown again."""
STARTS: Final = 'let shows = remindButton && !remindButton.hidden ? "off" : "";'
"""What the part shows as drawn: "off" when the button is drawn shown, which is with no
device enrolled, and nothing known otherwise."""
CODE: Final = "code: answer.status,"
"""The one field a press's result carries for Remind alone."""
BREAKS: Final = {
    "the replacement read after the permission": (
        '      const replace = shows === "other";\n      if (pressing) return;\n',
        "      if (pressing) return;\n",
    ),
    "a tap while one is on its way not ignored": (
        "      if (pressing) return;\n      pressing = true;\n",
        "      pressing = true;\n",
    ),
    "the press not cleared when the request outlasts the wait": (
        "      } finally {\n        pressing = false;\n      }\n",
        "      }\n",
    ),
    "the turn not moved when the request settles": (
        "        );\n        turn += 1;\n        if (answer",
        "        );\n        if (answer",
    ),
    "the request without the wait": (
        "        const answer = await within(\n          post(words.remind, {",
        "        const answer = await (\n          post(words.remind, {",
    ),
    "the subscription without the wait": (
        "        const subscribed = await within(\n",
        "        const subscribed = await (\n",
    ),
    "a failed subscription that goes on to post": (
        "        if (!subscribed) return say(words.failed);\n",
        "",
    ),
    "an unknown outcome said as failed": (
        "        neutral();\n        refresh();\n",
        "        say(words.failed);\n        refresh();\n",
    ),
    "the neutral sentence replaced by the old one": (
        "      say(words.couldNotTell);\n",
        "      say(words.unconfirmed);\n",
    ),
    "the recovery request sent twice": (
        "        neutral();\n        refresh();\n",
        "        neutral();\n        refresh();\n        refresh();\n",
    ),
    "a status answer drawn while a press is on its way": (
        "if (asked !== turn || pressing) return;",
        "if (asked !== turn) return;",
    ),
    "a 409 that does not draw the offer": (
        'answer.said === words.other) return redraw("other");',
        "answer.said === words.other) return say(answer.said);",
    ),
    "a status with no answer that keeps what was shown": (
        "if (!status) return neutral();",
        "if (!status) return;",
    ),
    "a replacement asked on every press": (
        "            ...(replace ? { replace: true } : {}),\n",
        "            replace: true,\n",
    ),
    "the test shown in the neutral state": (
        "      say(words.couldNotTell);\n      testButton.hidden = true;\n",
        "      say(words.couldNotTell);\n      testButton.hidden = false;\n",
    ),
    "the offer shown in the neutral state": (
        "      remindButton.textContent = words.toCheckIn;\n    };\n",
        "      remindButton.textContent = words.instead;\n    };\n",
    ),
    "a 200 that is not the server's ON taken as on": (
        "answer.code === 200 && answer.said === words.on) {",
        "answer.code === 200) {",
    ),
    "asking on a timer": (
        "        neutral();\n        refresh();\n",
        "        neutral();\n        setInterval(refresh, WAIT);\n",
    ),
    "a confirmation dialog": (
        "      pressing = true;\n",
        "      pressing = true;\n      if (!confirm(words.instead)) return;\n",
    ),
    "a new element made for the part": (
        "      remindButton.hidden = false;\n",
        '      remindButton.hidden = false;\n      said.append(document.createElement("p"));\n',
    ),
}
"""Changes to the script's text that each undo one part of the behavior, as the text before
and the text after. Each is refused by the pins below."""


def lines_of(script: str) -> list[str]:
    """A script's lines of code without the space around each: what follows the comment
    the file opens with, less every line that is a comment alone."""
    code = script.split("\n(() => {\n", 1)[1]
    return [line.strip() for line in code.splitlines() if not line.strip().startswith("//")]


def naming(lines: list[str], name: str) -> list[str]:
    """The lines that name ``name`` as a whole word."""
    return [line for line in lines if re.search(rf"\b{name}\b", line)]


def press_problems(script: str) -> list[str]:
    """What is wrong with a script's text against the pinned text of her press and the
    neutral state. Empty when each pinned block stands exactly once and each name is used
    in the pinned lines alone."""
    problems = [
        f"{name} stands {script.count(text)} times"
        for name, text in (("the press", THE_PRESS), ("the neutral state", THE_NEUTRAL_STATE))
        if script.count(text) != 1
    ]
    lines = lines_of(script)
    for line in (*ASKED, STARTS, CODE):
        if lines.count(line) != 1:
            problems.append(f"{line!r} stands {lines.count(line)} times")
    listed = {
        "pressing": PRESSING,
        "turn": TURN,
        "neutral": NEUTRAL,
        "refresh": ASKING,
    }
    for name, expected in listed.items():
        found = naming(lines, name)
        if found != list(expected):
            problems.append(f"{name} is named in {found!r}")
    showing = [line for line in lines if ".hidden = " in line]
    if showing != list(SHOWING):
        problems.append(f"a control is shown or hidden in {showing!r}")
    redrawn = [line for line in lines if "redraw(" in line and "const redraw" not in line]
    if redrawn != list(REDRAWN):
        problems.append(f"the part is set in {redrawn!r}")
    if [line for line in lines if ".code" in line] != [
        line for line in lines if "answer.code ===" in line
    ] or len([line for line in lines if ".code" in line]) != 3:
        problems.append("a press's code is read outside her press of Remind")
    if lines.count('const replace = shows === "other";') != 1 or script.count("replace: true") != 1:
        problems.append("the replacement is asked outside the one guarded place")
    code = "\n".join(lines)
    for text in ("words.unconfirmed", "setInterval", "confirm("):
        if text in code:
            problems.append(f"the script holds {text}")
    if code.count("createElement(") != 2:
        problems.append("the script makes an element of its own for the part")
    if code.count("words.couldNotTell") != 1:
        problems.append("the neutral sentence is said outside the neutral state")
    return problems


@pytest.fixture
def week() -> Iterator[str]:
    """Her week as a running trial copy draws it with no device enrolled."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": "2026-08-19",
            "BLOSSOM_CHECK_IN_ADDRESS": "https://blossom.example.test:8001",
        }
    )
    origin = "https://testserver"
    with TestClient(
        create_app(settings), base_url=origin, follow_redirects=False, headers={"Origin": origin}
    ) as client:
        signed_in(client, HERS)
        drawn = client.get("/student/due-this-week", headers={"Accept": "text/html"})
        assert drawn.status_code == 200
        yield drawn.text


def test_the_neutral_sentence_is_its_exact_text_and_the_page_carries_it(week: str) -> None:
    assert routes.COULD_NOT_TELL == COULD_NOT_TELL
    opening = week.split('<div id="reminders"', 1)[1].split(">", 1)[0]
    carried = re.findall(r'data-could-not-tell="([^"]*)"', opening)
    assert [unescape(value) for value in carried] == [COULD_NOT_TELL]
    assert COULD_NOT_TELL not in unescape(week.replace(carried[0], "", 1))


def test_the_script_holds_the_pinned_press_and_neutral_state() -> None:
    """Closed world, as exact text: the replacement is read before the first await and
    asked in one guarded place, a tap while a press is on its way does nothing and the
    press is cleared on every path, the permission is the first awaited call, the
    subscription and the request each run within the wait, the turn moves at the tap and
    again when the request settles, and the neutral state with one status request follows
    any outcome but the server's three answers."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert press_problems(script) == []
    press = THE_PRESS
    first_await = press.index("await ")
    assert press.index('const replace = shows === "other";') < first_await
    assert press.index("if (pressing) return;") < first_await
    assert press.index("turn += 1;") < first_await
    assert press[first_await:].startswith("await Notification.requestPermission()")
    assert press.count("await ") == 3
    assert press.count("await within(") == 2
    settled = press.index("await within(\n          post(")
    assert press.index("turn += 1;", settled) < press.index("if (answer", settled)
    unknown = press.index("        neutral();\n")
    assert press.index("words.failed", unknown) > press.index("catch (error)")
    assert press[unknown:].count("refresh();") == 1
    assert press.index("finally {") > press.index("catch (error)")


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_text_refuses_each_way_to_undo_it(name: str) -> None:
    before, after = BREAKS[name]
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count(before) == 1, name
    assert press_problems(script.replace(before, after)) != [], name
