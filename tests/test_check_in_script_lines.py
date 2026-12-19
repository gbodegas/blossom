# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of the check-in's script on her week as pinned text: which lines name the three
reminder controls, that the script presses nothing itself, that each sentence it says
takes the place of the one before, that a page coming back into view asks the status
again, and what a stop the server confirms does. What the script does with those lines in
a browser is shown by browser journeys, not here."""

import re
from typing import Final

import pytest

from blossom.routes import check_in as routes

CONTROLS: Final = (
    'const remindButton = document.getElementById("remind-me");',
    'const testButton = document.getElementById("send-test");',
    'const stopForm = document.getElementById("stop-reminders");',
    'let shows = remindButton && !remindButton.hidden ? "off" : "";',
    "if (!remindButton || !testButton || !stopForm || state === shows) return;",
    'testButton.hidden = state !== "mine";',
    'stopForm.hidden = state !== "mine";',
    'remindButton.hidden = state !== "other" && state !== "off";',
    'if (state === "other") remindButton.textContent = words.instead;',
    'if (state === "off") remindButton.textContent = words.toCheckIn;',
    "if (!remindButton || !testButton || !stopForm) return;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    "remindButton.hidden = false;",
    "remindButton.textContent = words.toCheckIn;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    'if (remindButton) remindButton.addEventListener("click", remind);',
    'if (testButton) testButton.addEventListener("click", test);',
    'if (stopForm) stopForm.addEventListener("submit", stop);',
)
"""Every line of the script that names one of the three reminder controls, in order: no
other line shows, hides or presses one."""
SAY: Final = """\
    const say = (text) => {
      if (said) said.textContent = text;
    };
"""
"""How the part says a sentence, as exact text: in place of whatever it said before."""
SHOWN_AGAIN: Final = """\
    window.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") refresh();
    });
"""
"""Her week asking the status again when it is shown again and when it comes back into
view, as exact text."""
THE_STOP: Final = """\
    // A stop's answer that is not a success, a refusal among them, and comes
    // after a newer press of Remind, Send a test or Stop changes nothing; a
    // successful one is always carried through.
    const stop = async (event) => {
      event.preventDefault();
      presses += 1;
      const counted = presses;
      turn += 1;
      const answer = await post(words.stop);
      if (counted !== presses && !answer.ok) return;
      turn += 1;
      say(answer.said);
      if (answer.refused) afterRefusal();
      if (!answer.ok) return;
      testButton.hidden = true;
      stopForm.hidden = true;
      try {
        const mine = await subscription();
        if (mine) await mine.unsubscribe();
      } catch (error) {
        // The server has stopped; what this device could not undo ends with its next start.
      }
      showBadge(0);
      go(words.stopped);
    };
"""
"""The Stop press, as exact text with the comment over it: counted among her presses first
and moving the turn at the tap and again at its answer, before anything is said or the
subscription is ended, so a status asked before it or while it is on its way is never drawn
after its answer; an answer that is not a success and comes after a newer press is left
alone; and a stop the server confirms, whatever came since, hides both controls before this
device's subscription is ended, then clears the badge and goes to the stopped page."""
BREAKS: Final = {
    "Stop shown by taking its attribute away": (
        'if (stopForm) stopForm.addEventListener("submit", stop);\n',
        'if (stopForm) stopForm.addEventListener("submit", stop);\n'
        '    if (stopForm) stopForm.removeAttribute("hidden");\n',
    ),
    "Stop shown by toggling its attribute": (
        'if (stopForm) stopForm.addEventListener("submit", stop);\n',
        'if (stopForm) stopForm.addEventListener("submit", stop);\n'
        '    if (stopForm) stopForm.addEventListener("submit", () =>'
        ' stopForm.toggleAttribute("hidden"));\n',
    ),
    "a press made by the script": (
        'if (remindButton) remindButton.addEventListener("click", remind);\n',
        'if (remindButton) remindButton.addEventListener("click", remind);\n'
        '    window.addEventListener("load", () => remindButton && remindButton.click());\n',
    ),
    "a sentence kept over a later one": (
        "      if (said) said.textContent = text;\n",
        "      if (said && !said.textContent) said.textContent = text;\n",
    ),
    "no asking when the page comes back into view": (
        '    document.addEventListener("visibilitychange", () => {\n'
        '      if (document.visibilityState === "visible") refresh();',
        '    document.addEventListener("focusin", () => {\n'
        '      if (document.visibilityState === "visible") refresh();',
    ),
    "a confirmed stop going to her week": (
        "      showBadge(0);\n      go(words.stopped);\n    };\n",
        "      showBadge(0);\n      go(words.week);\n    };\n",
    ),
    "a confirmed stop leaving the controls shown": (
        "      if (!answer.ok) return;\n      testButton.hidden = true;\n"
        "      stopForm.hidden = true;\n      try {\n",
        "      if (!answer.ok) return;\n      try {\n",
    ),
}
"""Changes to the script's text that each undo one part of the behavior, as the text
before and the text after. Each is refused by the pins below."""


def lines_of(script: str) -> list[str]:
    """A script's lines of code without the space around each: what follows the comment
    the file opens with, less every line that is a comment alone."""
    code = script.split("\n(() => {\n", 1)[1]
    return [line.strip() for line in code.splitlines() if not line.strip().startswith("//")]


def line_problems(script: str) -> list[str]:
    """What is wrong with a script's text against these pins. Empty when the three controls
    are named in the pinned lines alone, nothing is clicked by the script, and each pinned
    block stands exactly once."""
    lines = lines_of(script)
    problems = []
    naming = [line for line in lines if re.search(r"\b(remindButton|testButton|stopForm)\b", line)]
    if naming != list(CONTROLS):
        problems.append(f"the controls are named in {naming!r}")
    if ".click(" in "\n".join(lines):
        problems.append("the script presses something itself")
    problems.extend(
        f"{text!r} stands {script.count(text)} times"
        for text in (SAY, SHOWN_AGAIN, THE_STOP)
        if script.count(text) != 1
    )
    return problems


def test_the_script_holds_the_pinned_lines_of_her_weeks_reminders() -> None:
    """Closed world, as exact text: the three reminder controls are named only in the
    listed lines, the script presses nothing, a sentence said replaces the one before, a
    page shown again or back in view asks the status, and a confirmed stop hides both
    controls before the subscription is ended and goes to the stopped page."""
    assert line_problems(routes.SCRIPT_FILE.read_text(encoding="utf-8")) == []
    stop = THE_STOP.index("stopForm.hidden = true;")
    assert THE_STOP.index("if (!answer.ok) return;") < stop
    assert stop < THE_STOP.index("await subscription()")


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_lines_refuse_each_way_to_undo_them(name: str) -> None:
    before, after = BREAKS[name]
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count(before) == 1, name
    assert line_problems(script.replace(before, after)) != [], name
