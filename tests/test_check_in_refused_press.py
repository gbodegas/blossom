# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of what the check-in's script does on her week after a press of Send me a test or
Stop reminders that the server refuses because this device is not the enrolled one, or
none is: as pinned text, the lines that tell such an answer from any other, hide both
controls before anything is asked, ask the status once, and draw the neutral state when
that asking gets no answer. What the script does with those lines in a browser is shown
by browser journeys, not here."""

import re

import pytest

from blossom.routes import check_in as routes
from tests.support import line_start, one_place, pinned, spaces_folded, times_standing

READ_FROM_THE_ANSWER = """\
        const read = await answer.json();
        return {
          ok: answer.ok,
          code: answer.status,
          refused:
            Boolean(read.said) &&
            (answer.status === 403 ||
              (answer.status === 409 && (read.said === words.off || read.said === words.on))),
          said: read.said || words.failed,
        };
      } catch (error) {
        return { ok: false, said: words.failed };
      }
"""
"""What a press comes to, as exact text: refused only when the server gave a sentence with
a 403, or with a 409 that says reminders are off here, or, for a Stop that named no
enrollment or one that is not the current one, on here, and never when the press itself failed: a
409 for a message that could not be made keeps its sentence. The answer's code rides along
for her press of Remind, and a test or a stop never reads it."""
AFTER_A_REFUSAL = """\
    const afterRefusal = () => {
      shows = "refused";
      testButton.hidden = true;
      stopForm.hidden = true;
      refresh();
    };
    // A test's answer that comes after a newer press of Remind, Send a test
    // or Stop changes nothing.
    const test = async () => {
      presses += 1;
      const counted = presses;
      turn += 1;
      const answer = await post(words.test);
      if (counted !== presses) return;
      turn += 1;
      say(answer.said);
      if (answer.refused) afterRefusal();
    };
"""
"""The function that follows a refused press, and the test press, as exact text: what the
part shows is set to a state no status answer gives, both controls are hidden, and only
then is the status asked, once. The test press is counted among her presses first, and
moves the turn at the tap and again at its answer, before anything is said, so a status
asked before it or while it is on its way is never drawn after its answer. An answer that
comes after a newer press of Remind, Send a test or Stop is left alone before the turn
moves: nothing is said, followed or hidden."""
THE_STOP_PRESS = """\
      const answer = await guarded(post(words.stop, null, () => true, against));
      if (counted !== presses && !answer.ok) return;
      if (reminds !== remindsAtStop) return superseded();
      turn += 1;
      say(answer.said);
      if (answer.refused) afterRefusal();
      if (!answer.ok) return;
"""
"""The opening of the Stop press after its request, as exact text: an answer that is not a
success, a refusal among them, and comes after a newer press is left alone, so nothing is
said, followed or asked; a successful one that her press of Remind came after says
nothing and is left to the superseded path; any other answer moves the turn before
anything is said or followed."""
NO_ANSWER = "if (!status) return neutral();"
"""The line that decides what a status request with no answer does, after a refused press
as at any other time: it draws the neutral state."""
ASKING = (
    "const refresh = async () => {",
    "refresh();",
    "if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();",
    "refresh();",
    "refresh();",
    'window.addEventListener("pageshow", refresh);',
    'if (document.visibilityState === "visible") refresh();',
)
"""Every line of the script that names the function that asks the status, in order."""
FOLLOWING = (
    "const afterRefusal = () => {",
    "if (answer.refused) afterRefusal();",
    "if (answer.refused) afterRefusal();",
)
"""Every line that names the function that follows a refused press, in order."""
BREAKS = {
    "no hiding before asking": (
        "      testButton.hidden = true;\n      stopForm.hidden = true;\n      refresh();\n",
        "      refresh();\n      testButton.hidden = true;\n      stopForm.hidden = true;\n",
    ),
    "no hiding at all": (
        "      testButton.hidden = true;\n      stopForm.hidden = true;\n      refresh();\n",
        "      refresh();\n",
    ),
    "no asking after a refusal": (
        "      stopForm.hidden = true;\n      refresh();\n",
        "      stopForm.hidden = true;\n",
    ),
    "a redraw left out when the answer gives the state already shown": (
        '      shows = "refused";\n',
        "",
    ),
    "a retry loop": (
        "if (!status) return neutral();",
        "if (!status) return refresh();",
    ),
    "asking after a successful press": (
        "      say(answer.said);\n      if (answer.refused) afterRefusal();\n    };\n",
        "      say(answer.said);\n      afterRefusal();\n    };\n",
    ),
    "a successful answer taken as a refusal": (
        "(answer.status === 403 ||\n"
        "              (answer.status === 409 && (read.said === words.off"
        " || read.said === words.on))),",
        "(true),",
    ),
    "a message that could not be made taken as a refusal": (
        "(answer.status === 403 ||\n"
        "              (answer.status === 409 && (read.said === words.off"
        " || read.said === words.on))),",
        "(answer.status === 403 || answer.status === 409),",
    ),
    "a stop naming an older enrollment not taken as a refusal": (
        "(answer.status === 409 && (read.said === words.off || read.said === words.on))),",
        "(answer.status === 409 && read.said === words.off)),",
    ),
    "the refusal sentence kept on a failed asking after a refusal": (
        "if (!status) return neutral();",
        "if (!status) return;",
    ),
    "asking on a timer": (
        "      stopForm.hidden = true;\n      refresh();\n    };\n",
        "      stopForm.hidden = true;\n      setInterval(refresh, WAIT);\n    };\n",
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


def refusal_problems(script: str) -> list[str]:
    """What is wrong with a script's text against the pinned text of a refused press.
    Empty when each pinned block stands exactly once, the asking and the following
    functions are named in the pinned lines alone, and the script holds one timer, the
    wait's, and no loop. A block and the script are compared with the spaces of their code
    folded outside strings, and a block is counted only where it starts a line, at every
    line it starts. A timer is counted at each call of it, plain (``setTimeout(``) or
    optional (``setTimeout?.(``), whatever spaces, tabs or line breaks stand before its
    bracket or its ``?.``."""
    whole = folded(script)
    problems = [
        f"{text!r} stands {times_standing(whole, pinned(text))} times"
        for text in (READ_FROM_THE_ANSWER, AFTER_A_REFUSAL, THE_STOP_PRESS)
        if times_standing(whole, pinned(text)) != 1
    ]
    lines = lines_of(script)
    if lines.count(NO_ANSWER) != 1:
        problems.append(f"{NO_ANSWER!r} stands {lines.count(NO_ANSWER)} times")
    asking = [line for line in lines if re.search(r"\brefresh\b", line)]
    if asking != list(ASKING):
        problems.append(f"the status is asked in {asking!r}")
    following = [line for line in lines if re.search(r"\bafterRefusal\b", line)]
    if following != list(FOLLOWING):
        problems.append(f"a refusal is followed in {following!r}")
    refusals = [line for line in lines if re.search(r"\brefused\b", line)]
    if len(refusals) != 4:
        problems.append(f"a refusal is named in {refusals!r}")
    code = "\n".join(lines)
    if len(re.findall(r"\bsetTimeout\s*(?:\?\.\s*)?\(", code)) != 1 or "setInterval" in code:
        problems.append("a timer stands beside the wait's own")
    if re.search(r"\b(while|for|do)\b\s*[({]", code):
        problems.append("the script holds a loop")
    return problems


def test_a_refused_press_hides_both_controls_then_asks_the_status_once() -> None:
    """Closed world, as exact text: a 403 that carries a sentence, or a 409 whose sentence
    says reminders are off here, or on here for a Stop that named no enrollment or one that
    is not the current one, is a refusal; its sentence is said, both controls are
    hidden before the status is asked, the status is asked once through the function a
    page shown again asks with, and an asking with no answer draws the neutral state."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert refusal_problems(script) == []
    hiding = AFTER_A_REFUSAL.index("stopForm.hidden = true;")
    assert AFTER_A_REFUSAL.index('shows = "refused";') < hiding
    assert hiding < AFTER_A_REFUSAL.index("refresh();")
    assert 'if (testButton) testButton.addEventListener("click", test);' in lines_of(script)


def test_a_refused_press_says_only_what_the_server_or_the_page_gave() -> None:
    """No sentence is written in the script: every line of it that says something says an
    answer's sentence or one of the page's own."""
    lines = lines_of(routes.SCRIPT_FILE.read_text(encoding="utf-8"))
    assert [line for line in lines if re.search(r"\bsay\(", line) and "answer" in line] == [
        "say(answer.said);",
        "return say(answer.said);",
        "say(answer.said);",
        "say(answer.said);",
    ]
    assert not [line for line in lines if re.search(r"\bsay\(\s*[\"'`]\S", line)]


@pytest.mark.parametrize(
    ("added", "refused"),
    [
        ("  window.setTimeout?.(() => {}, 60000);\n", True),
        ("  setTimeout ?. (() => {}, 60000);\n", True),
        ("  setTimeout (() => {}, 60000);\n", True),
        ("  requestAnimationFrame(() => {});\n", False),
        ("  // Since 2026.\n", False),
    ],
)
def test_a_second_timer_called_optionally_stands_beside_the_waits_own(
    added: str, refused: bool
) -> None:
    """A line put after the wait's length: a second timer is a problem when it is called
    plainly or optionally (``setTimeout?.(``), with or without spaces, and an animation
    frame that does nothing or a year in a comment is none."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    start, wait, rest = one_place(script, "  const WAIT = 10000;\n")
    problems = refusal_problems(start + wait + added + rest)
    assert problems == (["a timer stands beside the wait's own"] if refused else [])


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_text_refuses_each_way_to_undo_it(name: str) -> None:
    """The script, the text before and the text after are each compared with the spaces of
    their code folded outside strings; the script as it is gives no problem. A text before
    that starts with a line's indentation is looked for at the start of a line."""
    start = line_start(BREAKS[name][0])
    before, after = (start + spaces_folded(text) for text in BREAKS[name])
    script = folded(routes.SCRIPT_FILE.read_text(encoding="utf-8"))
    assert refusal_problems(script) == [], name
    assert times_standing(script, before) == 1, name
    assert refusal_problems(script.replace(before, after)) != [], name
