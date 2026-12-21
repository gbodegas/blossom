# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of the check-in's script on her week as pinned text: which lines name the three
reminder controls, that the script presses nothing itself, that each sentence it says
takes the place of the one before, that a page coming back into view asks the status
again, what a stop the server confirms does, also when her press of Remind came after it,
and the one guard of the Stop requests and unsubscribes in progress. What the script does
with those lines in a browser is shown by browser journeys, not here."""

import re
from typing import Final

import pytest

from blossom.routes import check_in as routes
from tests.support import line_start, one_place, pinned, spaces_folded, times_standing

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
    // Asks the status once both end, unless her press ended later, asking it or leaving.
    const settled = () => {
      owed = false;
      const own = [words.homeScreen, words.denied, words.failed, words.notEnrolled];
      if (said && own.includes(said.textContent)) kept = { text: said.textContent, at: presses };
      refresh();
    };
    const superseded = () => {
      turn += 1;
      if (pressing) owed = true;
      else settled();
    };
    // A Stop request or this device's unsubscribe, added to the guard her
    // press of Remind waits for, and handed back as it is. The guard settles
    // once everything in it has, each either way, and one settling clears it
    // only when nothing was added since.
    const guarded = (work) => {
      const every = Promise.allSettled([ending, work]);
      ending = every;
      every.then(() => {
        if (ending === every) ending = null;
      });
      return work;
    };
    // A press of Stop reads the enrollment it was made against at the tap,
    // before anything is awaited, and hands it to its request, so no status
    // answer that comes later changes it. The request joins the guard in the
    // same step, before this device's headers are made. A stop's answer that
    // is not a success, a refusal among them, and comes after a newer press
    // of Remind, Send a test or Stop changes nothing. A successful one is
    // carried through unless her press of Remind came after it, which is
    // checked when the answer comes, just before this device's subscription
    // is ended and once that settles. From the first check that finds one,
    // the stop says and unsubscribes nothing more, clears no badge and stays
    // on the page.
    const stop = async (event) => {
      event.preventDefault();
      const against = enrollment;
      presses += 1;
      const counted = presses;
      const remindsAtStop = reminds;
      turn += 1;
      const answer = await guarded(post(words.stop, null, () => true, against));
      if (counted !== presses && !answer.ok) return;
      if (reminds !== remindsAtStop) return superseded();
      turn += 1;
      say(answer.said);
      if (answer.refused) afterRefusal();
      if (!answer.ok) return;
      testButton.hidden = true;
      stopForm.hidden = true;
      try {
        const mine = await subscription();
        if (reminds !== remindsAtStop) return superseded();
        if (mine) await guarded(mine.unsubscribe());
      } catch (error) {
        // The server has stopped; what this device could not undo ends with its next start.
      }
      if (reminds !== remindsAtStop) return superseded();
      showBadge(0);
      go(words.stopped);
    };
"""
"""The Stop press, as exact text with the comment over it and the two functions it uses
over that: counted among her presses first and moving the turn at the tap and again at its
answer, before anything is said or the subscription is ended, so a status asked before it
or while it is on its way is never drawn after its answer; an answer that is not a success
and comes after a newer press is left alone; and a stop the server confirms hides both
controls before this device's subscription is ended, then clears the badge and goes to the
stopped page. A confirmed stop that her press of Remind came after, checked when its answer
comes, just before the unsubscribe and once that settles, moves the turn and ends nothing
more: once both have ended, the status is asked one time, unless her press ended after the
stop's answer and asked it or went to her week, and a sentence of the press's own on the
part is kept with the count of her presses then, while what the part shows and its buttons
stay as they are. The first eligible answer after both have ended, the last asked with no
press on its way, uses that sentence up, and only while no press of hers came since it was
kept: with none enrolled the sentence stays; a confirmed device draws its state's sentence;
no answer leaves the neutral state; later answers never bring it back. Every Stop request
and every unsubscribe in progress is kept in one guard that settles once all of them have,
either way, and is cleared only by the last one added. A Stop request joins it in the same
step as the press, and names the enrollment read at the tap, before anything is awaited."""
ENDING: Final = (
    "let ending = null;",
    "if (ending && !(await within(ending))) return say(words.failed);",
    "const every = Promise.allSettled([ending, work]);",
    "ending = every;",
    "if (ending === every) ending = null;",
)
"""Every line that names the guard of the Stop requests and unsubscribes in progress, in
order: made empty, waited for by her press of Remind within the wait before it subscribes,
joined by each new Stop request or unsubscribe with whatever it already held, and cleared
when what it holds settles, only if nothing was added since."""
GUARDED: Final = (
    "const guarded = (work) => {",
    "const answer = await guarded(post(words.stop, null, () => true, against));",
    "if (mine) await guarded(mine.unsubscribe());",
)
"""Every line that names the function that adds to the guard, in order: where it is made,
the Stop request, and this device's unsubscribe."""
ENROLLMENT: Final = (
    "let enrollment = null;",
    "enrollment =",
    "status.this_device && Number.isInteger(status.enrollment) ? status.enrollment : null;",
    "const against = enrollment;",
)
"""Every line that names the enrollment this device's last status answer gave, in order:
made empty, set from a status answer, and read by a press of Stop at the tap."""
AGAINST: Final = (
    "const post = async (address, body, wanted = () => true, against = null) => {",
    'if (Number.isInteger(against)) device["X-Check-In-Enrollment"] = String(against);',
    "const against = enrollment;",
    "const answer = await guarded(post(words.stop, null, () => true, against));",
)
"""Every line that names the enrollment a press was made against, in order: the request's
own, which names it only as the press handed it in, and the Stop press's, read at the tap
and handed to its request."""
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
    "a newer press of Remind not checked when the stop's answer comes": (
        "      if (counted !== presses && !answer.ok) return;\n"
        "      if (reminds !== remindsAtStop) return superseded();\n",
        "      if (counted !== presses && !answer.ok) return;\n",
    ),
    "a newer press of Remind not checked just before the unsubscribe": (
        "        const mine = await subscription();\n"
        "        if (reminds !== remindsAtStop) return superseded();\n",
        "        const mine = await subscription();\n",
    ),
    "a newer press of Remind not checked once the unsubscribe settles": (
        "      }\n      if (reminds !== remindsAtStop) return superseded();\n      showBadge(0);\n",
        "      }\n      showBadge(0);\n",
    ),
    "a superseded stop clearing the badge": (
        "      turn += 1;\n      if (pressing) owed = true;\n",
        "      turn += 1;\n      showBadge(0);\n      if (pressing) owed = true;\n",
    ),
    "a superseded stop going to the stopped page": (
        "      else settled();\n",
        "      else settled();\n      go(words.stopped);\n",
    ),
    "a superseded stop asking while her press of Remind is on its way": (
        "      if (pressing) owed = true;\n      else settled();\n",
        "      settled();\n",
    ),
    "a superseded stop that does not move the turn": (
        "    const superseded = () => {\n      turn += 1;\n",
        "    const superseded = () => {\n",
    ),
    "a stop's unsubscribe kept out of the guard": (
        "        if (mine) await guarded(mine.unsubscribe());\n",
        "        if (mine) await mine.unsubscribe();\n",
    ),
    "a Stop request kept out of the guard": (
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n",
        "      const answer = await post(words.stop, null, () => true, against);\n",
    ),
    "a Stop request that names no enrollment": (
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n",
        "      const answer = await guarded(post(words.stop));\n",
    ),
    "the enrollment read after the device lookup": (
        "      const against = enrollment;\n"
        "      presses += 1;\n"
        "      const counted = presses;\n"
        "      const remindsAtStop = reminds;\n"
        "      turn += 1;\n"
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n",
        "      presses += 1;\n"
        "      const counted = presses;\n"
        "      const remindsAtStop = reminds;\n"
        "      turn += 1;\n"
        "      const answer = await guarded(\n"
        "        named().then(() => post(words.stop, null, () => true, enrollment)),\n"
        "      );\n",
    ),
    "a superseded stop owing nothing while her press of Remind is on its way": (
        "      if (pressing) owed = true;\n      else settled();\n",
        "      if (!pressing) settled();\n",
    ),
    "an owed status asked again by a later press": (
        "    const settled = () => {\n      owed = false;\n",
        "    const settled = () => {\n",
    ),
    "the shown state cleared while the owed status is asked": (
        "      if (said && own.includes(said.textContent))"
        " kept = { text: said.textContent, at: presses };\n",
        "      if (said && own.includes(said.textContent))"
        " kept = { text: said.textContent, at: presses };\n"
        '      shows = "";\n',
    ),
    "any sentence on the part kept, not only a press's own": (
        "      if (said && own.includes(said.textContent))"
        " kept = { text: said.textContent, at: presses };\n",
        "      if (said) kept = { text: said.textContent, at: presses };\n",
    ),
    "a denied press's sentence not kept": (
        "const own = [words.homeScreen, words.denied, words.failed, words.notEnrolled];",
        "const own = [words.homeScreen, words.failed, words.notEnrolled];",
    ),
    "the guard cleared before the unsubscribe settles": (
        "      every.then(() => {\n        if (ending === every) ending = null;\n      });\n",
        "      if (ending === every) ending = null;\n",
    ),
    "a new unsubscribe taking the guard's place instead of joining it": (
        "      const every = Promise.allSettled([ending, work]);\n",
        "      const every = Promise.allSettled([work]);\n",
    ),
    "the guard cleared by an unsubscribe while a later one is in progress": (
        "        if (ending === every) ending = null;\n",
        "        ending = null;\n",
    ),
}
"""Changes to the script's text that each undo one part of the behavior, as the text
before and the text after. Each is refused by the pins below."""


def folded(script: str) -> str:
    """A script with the spaces of its code folded outside its strings: the comment the
    file opens with as written, then what follows it through ``spaces_folded``. A script
    already folded comes back as it is."""
    head, code = script.split("\n(() => {\n", 1)
    return f"{head}\n(() => {{\n{spaces_folded(code)}"


def lines_of(script: str) -> list[str]:
    """A script's lines of code with their spaces folded outside strings: what follows
    the comment the file opens with, less every line that is a comment alone."""
    code = folded(script).split("\n(() => {\n", 1)[1]
    return [line for line in code.splitlines() if not line.startswith("//")]


def line_problems(script: str) -> list[str]:
    """What is wrong with a script's text against these pins. Empty when the three controls
    are named in the pinned lines alone, nothing is clicked by the script, the guard of the
    Stop requests and unsubscribes, the function that adds to it, the enrollment a status
    answer gave and the one a press was made against are each named in their pinned lines
    alone, and each pinned block stands exactly once. A block and the script are compared
    with the spaces of their code folded outside strings, and a block is counted only where
    it starts a line, at every line it starts."""
    whole = folded(script)
    lines = lines_of(script)
    problems = []
    naming = [line for line in lines if re.search(r"\b(remindButton|testButton|stopForm)\b", line)]
    if naming != list(CONTROLS):
        problems.append(f"the controls are named in {naming!r}")
    if ".click(" in "\n".join(lines):
        problems.append("the script presses something itself")
    guarded = [line for line in lines if re.search(r"\bending\b", line)]
    if guarded != list(ENDING):
        problems.append(f"the guard her press of Remind waits for is named in {guarded!r}")
    for name, expected in (
        ("guarded", GUARDED),
        ("enrollment", ENROLLMENT),
        ("against", AGAINST),
    ):
        found = [line for line in lines if re.search(rf"\b{name}\b", line)]
        if found != list(expected):
            problems.append(f"{name} is named in {found!r}")
    problems.extend(
        f"{text!r} stands {times_standing(whole, pinned(text))} times"
        for text in (SAY, SHOWN_AGAIN, THE_STOP)
        if times_standing(whole, pinned(text)) != 1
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


def test_a_pinned_block_written_twice_on_adjacent_lines_stands_twice() -> None:
    """Two copies of a pinned block, the second starting on the line after the first ends,
    are two: the line break between them counts for both. Two copies with a line between
    them are two as well."""
    start, block, rest = one_place(routes.SCRIPT_FILE.read_text(encoding="utf-8"), SHOWN_AGAIN)
    twice = f"{SHOWN_AGAIN!r} stands 2 times"
    assert twice in line_problems(start + block * 2 + rest)
    assert twice in line_problems(start + block + "\n" + block + rest)


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_lines_refuse_each_way_to_undo_them(name: str) -> None:
    """The script, the text before and the text after are each compared with the spaces of
    their code folded outside strings; the script as it is gives no problem. A text before
    that starts with a line's indentation is looked for at the start of a line."""
    start = line_start(BREAKS[name][0])
    before, after = (start + spaces_folded(text) for text in BREAKS[name])
    script = folded(routes.SCRIPT_FILE.read_text(encoding="utf-8"))
    assert line_problems(script) == [], name
    assert times_standing(script, before) == 1, name
    assert line_problems(script.replace(before, after)) != [], name
