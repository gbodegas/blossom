# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The tools beside the School text box on Family review: Select all, Copy, Paste and Erase.

The page writes the tools between the box's label and the box, hidden until the page script
shows them, so a page without the script offers no press that does nothing. It writes no Paste
button: the script adds one only where the browser offers clipboard reading, and everywhere
else the line that says how to paste by hand stays. Under the box sit the line that says what a
press did, the offer to put erased text back, hidden until Erase, and the paste-by-hand line.

No tool carries a name or submits: the form sends its one field, the text, by its one submit.

The script holds each sentence a press can say once, as written, and makes the Paste button
only inside the branch that found clipboard reading. What a browser does with the script (the
selection, the caret, the clipboard, the focus) is measured in a browser, apart from this suite.
"""

import pathlib
import re

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import parent
from blossom.settings import Settings
from tests.support import SAME_ORIGIN, fixture_settings

PAGE = {"Accept": "text/html"}
STATIC = pathlib.Path(parent.__file__).parents[1] / "static"
SCRIPT = STATIC / "blossom.js"
STYLESHEET = STATIC / "blossom.css"

FORM = re.compile(
    r'<form method="post" action="/parent/inbox/read" class="decision">(.*?)</form>', re.S
)
LABEL = '<label for="paste-text">School text</label>'
TOOLS = (
    '<p class="text-tools" role="group" aria-label="School text tools" '
    'data-text-tools="paste-text" hidden>'
    '<button type="button" data-text-tool="select-all">Select all</button>'
    '<button type="button" data-text-tool="copy">Copy</button>'
    '<button type="button" data-text-tool="erase">Erase</button>'
    "</p>"
)
"""The tools as the page writes them: three presses, no Paste, hidden until the script shows
them."""
LINE = '<div class="text-tools-line">' + LABEL + TOOLS + "</div>"
"""The label and the tools share one line, the tools at its end, so they take no line of their
own above the box where the screen has room."""
BOX = re.compile(
    r'<textarea id="paste-text" name="text" rows="10" maxlength="\d+" placeholder="Paste here"'
    r'(?: aria-invalid="true" aria-describedby="problem" autofocus)?>[^<]*</textarea>'
)
"""The box as on main: no attribute but its own, and the three a refusal adds."""
SAID = '<p class="helper" role="status" data-text-tools-said></p>'
OFFER = (
    '<p class="text-tools" data-text-tools-offer hidden>'
    '<button type="button" data-text-tool="put-back">Put it back</button>'
    "</p>"
)
BY_HAND = (
    '<p class="helper" data-paste-by-hand>To paste, press and hold in the box and choose '
    "Paste. On a keyboard, press Ctrl and V, or Command and V.</p>"
)
SUBMIT = (
    '<div class="actions"><button type="submit" class="primary">Preview assignments</button></div>'
)

TOOLS_RULE = """.text-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 0.5rem;
  margin: 0;
}
"""
"""The tools and the put-back offer are a row of whole buttons that wraps, its lines 0.75rem
apart: twice the reach of a press past its own edge."""
LINE_RULE = """.text-tools-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0 1rem;
}
"""
"""The label at the start of its line and the tools at its end; where both do not fit, the
tools take the next line."""
PRESS_RULE = """.text-tools button {
  position: relative;
  min-height: 2rem;
  padding: 0.2rem 0.5rem;
  background: transparent;
  color: var(--text-soft);
  font-family: var(--font-body);
  font-size: 0.85rem;
  font-weight: 500;
}
"""
"""A press beside the box is small and quiet: 2rem high, the soft color of a helper line, body
text a step smaller, no edge and no fill."""
HOVER_RULE = """.text-tools button:hover {
  background: var(--slate-bg);
}
"""
REACH_RULE = """.text-tools button::after {
  content: "";
  position: absolute;
  inset: calc(-0.375rem - 1.5px) -1.5px;
}
"""
"""The place a finger can press reaches 0.375rem past a press's edge above and below, which
with its 2rem makes the 2.75rem every control of the app is high."""
HIDDEN_RULE = """.text-tools[hidden] {
  display: none;
}
"""
"""A row's display would draw a hidden group; this keeps it undrawn."""
SAID_RULE = """.helper[data-text-tools-said]:empty {
  margin-block: -0.375rem;
}
"""
"""The empty line for what a press did stays on the page and takes no gap of its own: the
form's gap is 0.75rem, and the line gives back half of it on each side."""
FORM_GAP = """.decision {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1rem;
  align-items: end;
}
"""
"""The form's gap between its rows, which the empty line's margins are half of."""

SENTENCES = (
    '"Selected "',
    '"There is no text to select."',
    '"Copied "',
    '"Copied the selected text."',
    '"There is no text to copy."',
    '"The browser did not allow copying, so nothing was copied. The text is selected: press "',
    '"and hold it and choose Copy, or on a keyboard press Ctrl and C, or Command and C."',
    '"Pasted "',
    '"The clipboard holds no text, so nothing was pasted."',
    '"That text is too long for the box, which holds "',
    '" characters. Nothing was pasted."',
    '"The browser did not hand over the clipboard, so nothing was pasted."',
    '"Erased."',
    '"There is no text to erase."',
    '"Put back "',
)
"""Every sentence, or opening of one, that a press can say, as the script holds it."""
READING_FOUND = '    if (board && typeof board.readText === "function") {\n'
"""The branch taken only where the browser offers clipboard reading."""
PASTE_MADE = (
    '      var paste = document.createElement("button");\n',
    '      paste.type = "button";\n',
    '      paste.setAttribute("data-text-tool", "paste");\n',
    '      paste.textContent = "Paste";\n',
    "      byHand.hidden = true;\n",
    "      tools.insertBefore(paste, tools.querySelector(\"[data-text-tool='erase']\"));\n",
)
"""What that branch does: makes the Paste button, hides the paste-by-hand line and puts the
button among the tools, before Erase."""
PASTE_READS = "    function pasteIn() {\n      board.readText().then(function (text) {\n"
"""The clipboard is read by the first line of what the Paste press does."""
TOOLS_SHOWN = "    tools.hidden = false;\n  });\n})();\n"
"""The script's last act for a box is to show its tools."""


def settings_in(tmp_path: pathlib.Path, **environ: str) -> Settings:
    """A household with nothing on record, its state in ``tmp_path``."""
    return fixture_settings(
        **{
            "BLOSSOM_TODAY": "2026-09-07",
            "BLOSSOM_FIXTURE_PATH": "",
            "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
            **environ,
        }
    )


def pages(tmp_path: pathlib.Path) -> dict[str, str]:
    """Family review as first shown, with the screenshot forms, and as the refusal of an empty
    paste shows it."""
    with TestClient(create_app(settings_in(tmp_path / "plain")), headers=SAME_ORIGIN) as client:
        first = client.get("/parent", headers=PAGE)
        refused = client.post("/parent/inbox/read", data={"text": "   "})
    with TestClient(
        create_app(settings_in(tmp_path / "screenshots", BLOSSOM_SCREENSHOT_IMPORT="1")),
        headers=SAME_ORIGIN,
    ) as client:
        beside = client.get("/parent", headers=PAGE)
    assert first.status_code == 200
    assert refused.status_code == 422
    assert beside.status_code == 200
    assert "<h2>Paste school text</h2>" in first.text
    assert '<h2 class="entry-heading">Paste school text</h2>' in beside.text
    assert 'aria-invalid="true" aria-describedby="problem" autofocus' in refused.text
    return {"first": first.text, "with screenshots": beside.text, "refused": refused.text}


def school_text_form(page: str) -> str:
    """The School text form's inside, with the space between its tags taken out."""
    found = FORM.findall(page)
    assert len(found) == 1
    return re.sub(r">\s+<", "><", found[0].strip())


@pytest.fixture
def shown(tmp_path: pathlib.Path) -> dict[str, str]:
    for name in ("plain", "screenshots"):
        (tmp_path / name).mkdir()
    return pages(tmp_path)


def test_the_school_text_form_holds_its_tools_around_the_box_in_order(
    shown: dict[str, str],
) -> None:
    """On each page: the line that holds the label and the tools, the box, what a press said,
    the put-back offer, the paste-by-hand line, then the form's one submit, and nothing else.
    The line for what a press said is empty as written, with no space inside it, so the
    stylesheet's rule for it while empty applies."""
    for name, page in shown.items():
        form = school_text_form(page)
        box = BOX.findall(form)
        assert len(box) == 1, name
        assert form == LINE + box[0] + SAID + OFFER + BY_HAND + SUBMIT, name
        assert page.count(SAID) == 1, name


def test_the_page_writes_no_paste_button(shown: dict[str, str]) -> None:
    """A Paste press exists only where the script found clipboard reading, so no page the
    server writes holds one."""
    for name, page in shown.items():
        assert ">Paste</button>" not in page, name
        assert 'data-text-tool="paste"' not in page, name


def test_the_tools_and_the_offer_stay_hidden_without_the_script(shown: dict[str, str]) -> None:
    """The tools and the put-back offer carry ``hidden`` as written; the paste-by-hand line and
    the line for what a press said do not."""
    for name, page in shown.items():
        form = school_text_form(page)
        hidden = [tag for tag in re.findall(r"<p [^>]*>", form) if tag.endswith(" hidden>")]
        assert hidden == [TOOLS.split("<button", 1)[0], OFFER.split("<button", 1)[0]], name
        assert form.count("hidden") == 2, name


def test_no_tool_carries_a_name_or_submits(shown: dict[str, str]) -> None:
    """Every button of the form but Preview assignments is a plain button with no name and no
    value, and the form's one named control is the text."""
    for name, page in shown.items():
        form = school_text_form(page)
        buttons = re.findall(r"<button ([^>]*)>([^<]*)</button>", form)
        assert [words for _, words in buttons] == [
            "Select all",
            "Copy",
            "Erase",
            "Put it back",
            "Preview assignments",
        ], name
        for attributes, words in buttons[:-1]:
            assert attributes.startswith('type="button" data-text-tool="'), words
            assert "class=" not in attributes, words
            assert "name=" not in attributes, words
            assert "value=" not in attributes, words
        assert buttons[-1][0] == 'type="submit" class="primary"', name
        assert re.findall(r' name="([^"]*)"', form) == ["text"], name


def test_the_stylesheet_draws_the_tools_as_a_wrapping_row_and_a_hidden_group_not() -> None:
    """One rule makes the tools a row of whole buttons that wraps, one keeps a group that
    carries ``hidden`` undrawn, three draw a press small and quiet with a reach that keeps the
    place to press 2.75rem high, and one lets the empty line for what a press did take no gap
    of its own in the form. Each is held as written and once, and no other rule names the
    tools; what a browser draws, and where a press answers, is measured apart."""
    css = STYLESHEET.read_text(encoding="utf-8")

    assert css.count(TOOLS_RULE) == 1
    assert css.count(HIDDEN_RULE) == 1
    assert css.count(PRESS_RULE) == 1
    assert css.count(LINE_RULE) == 1
    assert css.count(HOVER_RULE) == 1
    assert css.count(REACH_RULE) == 1
    assert css.count(SAID_RULE) == 1
    assert css.count(FORM_GAP) == 1
    assert css.count("text-tools") == 7
    assert css.index(TOOLS_RULE) < css.index(HIDDEN_RULE)


def test_the_script_holds_each_sentence_a_press_can_say_once() -> None:
    """Each sentence, or opening of one, is in the script once, as written."""
    script = SCRIPT.read_text(encoding="utf-8")

    for sentence in SENTENCES:
        assert script.count(sentence) == 1, sentence


def test_the_script_makes_the_paste_button_only_where_clipboard_reading_was_found() -> None:
    """The lines that make the Paste button, put it among the tools and hide the paste-by-hand
    line are each in the script once, inside the one branch that found clipboard reading, up
    to that branch's last line. The script reads the clipboard in one place, the first line
    of what the Paste press does, and writes it in one place; and it shows the tools once."""
    script = SCRIPT.read_text(encoding="utf-8")

    assert script.count(READING_FOUND) == 1
    start = script.index(READING_FOUND)
    end = script.index("\n    }\n", start) + 1
    branch = script[start:end]
    for line in PASTE_MADE:
        assert script.count(line) == 1, line
        assert line in branch, line
    assert script.count('"Paste"') == 1
    assert script.count(".readText(") == 1
    assert script.count(PASTE_READS) == 1
    assert script.count(".writeText(") == 1
    assert script.count('document.execCommand("copy")') == 1
    assert script.count(TOOLS_SHOWN) == 1
