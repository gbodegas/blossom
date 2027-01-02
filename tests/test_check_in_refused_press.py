# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of what the check-in's script does on her week after a press of Stop reminders that
the server refuses because this device is not the enrolled one, or none is: as pinned text,
the lines that tell such an answer from any other, hide Stop before anything is asked, ask
the status once, and draw the neutral state when that asking gets no answer. What the
script does with those lines in a browser is shown by browser journeys, not here."""

import re

import pytest

from blossom.routes import check_in as routes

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
for her press of Remind, and a stop never reads it."""
AFTER_A_REFUSAL = """\
    const afterRefusal = () => {
      shows = "refused";
      mark("unknown");
      shown(stopForm, false);
      refresh();
    };
"""
"""The function that follows a refused press, as exact text: what the part shows is set to a
state no status answer gives, the row says its state is not known, Stop is hidden, and only
then is the status asked, once."""
THE_STOP_PRESS = """\
      const answer = await guarded(post(words.stop, null, () => true, against));
      if (counted !== presses && !answer.ok) return;
      if (reminds !== remindsAtStop) return superseded();
      turn += 1;
      reveal();
      say(answer.said);
      if (answer.refused) afterRefusal();
      if (!answer.ok) return;
"""
"""The opening of the Stop press after its request, as exact text: an answer that is not a
success, a refusal among them, and comes after a newer press is left alone, so nothing is
said, followed or asked; a successful one that her press of Remind came after says
nothing and is left to the superseded path; any other answer moves the turn and opens the row before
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
)
"""Every line that names the function that follows a refused press, in order."""
BREAKS = {
    "no hiding before asking": (
        "      shown(stopForm, false);\n      refresh();\n",
        "      refresh();\n      shown(stopForm, false);\n",
    ),
    "no hiding at all": (
        "      shown(stopForm, false);\n      refresh();\n",
        "      refresh();\n",
    ),
    "no asking after a refusal": (
        "      shown(stopForm, false);\n      refresh();\n",
        "      shown(stopForm, false);\n",
    ),
    "a redraw left out when the answer gives the state already shown": (
        '      shows = "refused";\n',
        "",
    ),
    "a retry loop": (
        "if (!status) return neutral();",
        "if (!status) return refresh();",
    ),
    "the row still saying where reminders go after a refusal": (
        '      shows = "refused";\n      mark("unknown");\n',
        '      shows = "refused";\n',
    ),
    "asking after a successful press": (
        "      if (answer.refused) afterRefusal();\n",
        "      afterRefusal();\n",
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
        "      shown(stopForm, false);\n      refresh();\n    };\n",
        "      shown(stopForm, false);\n      setInterval(refresh, WAIT);\n    };\n",
    ),
}
"""Changes to the script's text that each undo one part of the behavior, as the text
before and the text after. Each is refused by the pins below."""


def lines_of(script: str) -> list[str]:
    """A script's lines of code without the space around each: what follows the comment
    the file opens with, less every line that is a comment alone."""
    code = script.split("\n(() => {\n", 1)[1]
    return [line.strip() for line in code.splitlines() if not line.strip().startswith("//")]


def refusal_problems(script: str) -> list[str]:
    """What is wrong with a script's text against the pinned text of a refused press.
    Empty when each pinned block stands exactly once, the asking and the following
    functions are named in the pinned lines alone, and the script holds one timer, the
    wait's, and no loop."""
    problems = [
        f"{text!r} stands {script.count(text)} times"
        for text in (READ_FROM_THE_ANSWER, AFTER_A_REFUSAL, THE_STOP_PRESS)
        if script.count(text) != 1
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
    if len(refusals) != 3:
        problems.append(f"a refusal is named in {refusals!r}")
    code = "\n".join(lines)
    if code.count("setTimeout(") != 1 or "setInterval" in code:
        problems.append("a timer stands beside the wait's own")
    if re.search(r"\b(while|for|do)\b\s*[({]", code):
        problems.append("the script holds a loop")
    return problems


def test_a_refused_press_hides_stop_then_asks_the_status_once() -> None:
    """Closed world, as exact text: a 403 that carries a sentence, or a 409 whose sentence
    says reminders are off here, or on here for a Stop that named no enrollment or one that
    is not the current one, is a refusal; its sentence is said, Stop is
    hidden before the status is asked, the status is asked once through the function a
    page shown again asks with, and an asking with no answer draws the neutral state."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert refusal_problems(script) == []
    hiding = AFTER_A_REFUSAL.index("shown(stopForm, false);")
    assert AFTER_A_REFUSAL.index('shows = "refused";') < hiding
    assert hiding < AFTER_A_REFUSAL.index("refresh();")
    assert 'if (stopForm) stopForm.addEventListener("submit", stop);' in lines_of(script)


def test_a_refused_press_says_only_what_the_server_or_the_page_gave() -> None:
    """No sentence is written in the script: every line of it that says something says an
    answer's sentence or one of the page's own."""
    lines = lines_of(routes.SCRIPT_FILE.read_text(encoding="utf-8"))
    assert [line for line in lines if re.search(r"\bsay\(", line) and "answer" in line] == [
        "say(answer.said);",
        "return say(answer.said);",
        "say(answer.said);",
    ]
    assert not [line for line in lines if re.search(r"\bsay\(\s*[\"'`]\S", line)]


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_text_refuses_each_way_to_undo_it(name: str) -> None:
    before, after = BREAKS[name]
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count(before) == 1, name
    assert refusal_problems(script.replace(before, after)) != [], name
