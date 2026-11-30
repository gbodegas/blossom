# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The tools beside the School text box on Family review: Select all, Copy, Paste and Erase.

Each tool is a small picture with its name as a tooltip and as the label a screen reader
says. The page writes the tools at the end of the label's line, hidden until the page script
shows them, so a page without the script offers no press that does nothing. It writes no Paste
button: the script adds one only where the browser offers clipboard reading, and everywhere
else the line that says how to paste by hand stays. Under the box sit the line that says what a
press did, the offer to put erased text back, hidden until Erase, and the paste-by-hand line.

No tool carries a name or submits: the form sends its one field, the text, by its one submit.

The script holds each sentence a press can say once, as written, and makes the Paste button
only inside the branch that found clipboard reading. It keeps one turn for the line and for
whatever a press still waits for from the browser: a turn starts at every press, at every
change the reader makes to the text, and when the page is left, and a later answer acts only
while its press's turn is the current one and the box holds the text of the press. What a
browser does with the script (the selection, the caret, the clipboard, the focus, an answer
that comes late) is measured in a browser, apart from this suite.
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
PICTURES = {
    "select-all": (
        "M4 8V6.5A2.5 2.5 0 0 1 6.5 4H8",
        "M16 4h1.5A2.5 2.5 0 0 1 20 6.5V8",
        "M20 16v1.5a2.5 2.5 0 0 1-2.5 2.5H16",
        "M8 20H6.5A2.5 2.5 0 0 1 4 17.5V16",
        "M11 4h2M11 20h2M4 11v2M20 11v2",
        "M8.5 12.3l2.4 2.4 4.6-5.2",
    ),
    "copy": (
        "M10.5 8h7a2.5 2.5 0 0 1 2.5 2.5v7a2.5 2.5 0 0 1-2.5 2.5h-7A2.5 2.5 0 0 1 8 17.5v-7"
        "A2.5 2.5 0 0 1 10.5 8z",
        "M16 8V6.5A2.5 2.5 0 0 0 13.5 4h-7A2.5 2.5 0 0 0 4 6.5v7A2.5 2.5 0 0 0 6.5 16H8",
    ),
    "erase": (
        "M9.2 5h9.3A2.5 2.5 0 0 1 21 7.5v9a2.5 2.5 0 0 1-2.5 2.5H9.2a2.5 2.5 0 0 1-2-1L3 12"
        "l4.2-6a2.5 2.5 0 0 1 2-1z",
        "M12 9.5l5 5M17 9.5l-5 5",
    ),
    "put-back": ("M8 5L3.5 9.5 8 14", "M3.5 9.5H14a6 6 0 0 1 0 12h-4"),
}
"""The lines of each picture the page writes, on a 24 by 24 grid: a dashed frame with a check
for Select all, two sheets for Copy, a key that erases for Erase, an arrow turning back for
Put it back."""
PASTE_PICTURE = (
    "M9 5H7.5A2.5 2.5 0 0 0 5 7.5v11A2.5 2.5 0 0 0 7.5 21h9a2.5 2.5 0 0 0 2.5-2.5v-11"
    "A2.5 2.5 0 0 0 16.5 5H15",
    "M10.5 3h3A1.5 1.5 0 0 1 15 4.5v1A1.5 1.5 0 0 1 13.5 7h-3A1.5 1.5 0 0 1 9 5.5v-1"
    "A1.5 1.5 0 0 1 10.5 3z",
    "M9 12h6M9 16h4",
)
"""The lines of the Paste button's picture, a clipboard, which the script draws."""


def picture(lines: tuple[str, ...]) -> str:
    """A picture as the page writes it: hidden from a screen reader, never a stop for the Tab
    key."""
    drawn = "".join(f'<path d="{line}"/>' for line in lines)
    return f'<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">{drawn}</svg>'


def tool(name: str, words: str) -> str:
    """A tool as the page writes it: its picture, with its name as a tooltip and as the label a
    screen reader says."""
    return (
        f'<button type="button" data-text-tool="{name}" title="{words}" aria-label="{words}">'
        f"{picture(PICTURES[name])}</button>"
    )


TOOLS = (
    '<p class="text-tools" role="group" aria-label="School text tools" '
    'data-text-tools="paste-text" hidden>'
    + tool("select-all", "Select all")
    + tool("copy", "Copy")
    + tool("erase", "Erase")
    + "</p>"
)
"""The tools as the page writes them: three pictures, no Paste, hidden until the script shows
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
    '<button type="button" data-text-tool="put-back" tabindex="0">'
    + picture(PICTURES["put-back"])
    + "<span>Put it back</span></button></p>"
)
"""The offer after Erase: its picture with its words shown, since it stands alone under the
box, and a tab stop of its own, so that the Tab key from the box reaches it in a browser that
passes over buttons. It is the first thing after the box that can take the focus, which is
what the line after Erase calls the next button."""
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
  gap: 0.75rem;
  margin: 0;
  padding-block: 0.4375rem;
}
"""
"""The tools and the put-back offer are a row that wraps, its presses 0.75rem apart each way,
twice the reach of a press past its own edge, and padded above and below by a little more
than that reach, so the place where a press answers stays inside the row."""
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
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 0.35rem;
  min-width: 2rem;
  min-height: 2rem;
  padding: 0 0.25rem;
  border-radius: 0.5rem;
  background: transparent;
  color: var(--text-soft);
  font-family: var(--font-body);
  font-size: 0.85rem;
  font-weight: 500;
}
"""
"""A press beside the box is small and quiet: 2rem square around its picture, the soft color
of a helper line, no edge and no fill. The text rules are for the words beside Put it back's
picture."""
PICTURE_RULE = """.text-tools svg {
  width: 1.25rem;
  height: 1.25rem;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}
"""
"""A picture is drawn in lines of the press's own color, 1.25rem square."""
HOVER_RULE = """.text-tools button:hover {
  background: var(--slate-bg);
}
"""
REACH_RULE = """.text-tools button::after {
  content: "";
  position: absolute;
  inset: calc(-0.375rem - 1.5px);
}
"""
"""The place a finger can press reaches 0.375rem past a press's edge on every side, which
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
    '"The browser did not allow copying. To copy by hand, return to the School text box, "',
    '"select the text you want, and choose Copy."',
    '"Pasted "',
    '"The clipboard holds no text, so nothing was pasted."',
    '"That text is too long for the box, which holds "',
    '" characters. Nothing was pasted."',
    '"The browser did not hand over the clipboard, so nothing was pasted."',
    '"Erased. To restore the text before you type here, use the next button, Put it back."',
    '"There is no text to erase."',
    '"Put back "',
)
"""Every sentence, or opening of one, that a press can say, as the script holds it."""
READING_FOUND = '    if (board && typeof board.readText === "function") {\n'
"""The branch taken only where the browser offers clipboard reading."""
PASTE_MADE = (
    '      var paste = document.createElement("button");\n',
    '      var drawn = tools.querySelector("svg").cloneNode(false);\n',
    '      paste.type = "button";\n',
    '      paste.setAttribute("data-text-tool", "paste");\n',
    '      paste.title = "Paste";\n',
    '      paste.setAttribute("aria-label", paste.title);\n',
    "      PASTE_PICTURE.forEach(function (d) {\n",
    '        var line = document.createElementNS(drawn.namespaceURI, "path");\n',
    '        line.setAttribute("d", d);\n',
    "        drawn.appendChild(line);\n",
    "      paste.appendChild(drawn);\n",
    "      byHand.hidden = true;\n",
    "      tools.insertBefore(paste, tools.querySelector(\"[data-text-tool='erase']\"));\n",
)
"""What that branch does: makes the Paste button as the page writes the other tools, a picture
drawn in an empty copy of one of theirs, its name as a tooltip and as a label; hides the
paste-by-hand line; and puts the button among the tools, before Erase."""
PASTE_READS = (
    "    function pasteIn() {\n"
    "      var mine = taken();\n"
    "      var start = box.selectionStart;\n"
    "      var end = box.selectionEnd;\n"
    "      var had = document.activeElement;\n"
    "      board.readText().then(function (text) {\n"
)
"""The Paste press takes its turn, the box's text, the range to replace and what has the
focus, and only then reads the clipboard: the range and the limit are those of the press."""
TOOLS_SHOWN = "    tools.hidden = false;\n  });\n})();\n"
"""The script's last act for a box is to show its tools."""
TURN = (
    "    var turn = 0;\n",
    "    function taken() {\n      return {turn: turn, clips: clips, text: box.value};\n    }\n",
    "    function current(mine) {\n"
    "      return mine.turn === turn && mine.text === box.value;\n"
    "    }\n",
    '        turn += 1;\n        say("");\n        acts[name]();\n',
    '    function moveOn() {\n      turn += 1;\n      forget();\n      say("");\n    }\n',
    '    box.addEventListener("input", moveOn);\n',
    '    window.addEventListener("pagehide", moveOn);\n',
    '    window.addEventListener("pageshow", function (event) {\n'
    "      if (event.persisted) {\n"
    "        moveOn();\n"
    "      }\n"
    "    });\n",
)
"""The one turn, as the script holds it: counted from nothing; what a press takes with it, its
turn, the box's text and how many times the reader had copied or cut on the page; the
question an answer asks before it acts, the turn and the text both still the same; a
press starting a turn and clearing the line before it does anything; and a change to the
text, a leaving of the page and a page brought back from the browser's cache each starting a
turn, ending the offer and clearing the line."""
OFFER_ENDS = (
    '        box.setRangeText(given, start, end, "end");\n        forget();\n',
    "      box.setSelectionRange(kept.start, kept.end, kept.direction);\n      forget();\n",
)
"""The two calls that end the offer outside the one function for a change to the text and a
leaving, each where it belongs: right after a paste went in, and in Put it back once the text
and its selection are returned."""
MOVED = (
    "    function movedFrom(had) {\n"
    "      var has = document.activeElement;\n"
    "      return Boolean(has) && has !== had && has !== box && has !== document.body;\n"
    "    }\n"
)
"""The one place that says whether the reader moved the focus to something else on the page
since a press: something has the focus, it is not what had it at the press, and it is neither
the box nor the page itself."""
MOVED_ASKED = "        var moved = movedFrom(had);\n"
"""An answer asks it as it arrives, before it touches the focus."""
FOCUS_TAKEN = (
    "        box.focus({preventScroll: moved});\n"
    '        took = document.activeElement === box && !box.closest("details:not([open])");\n'
    "        if (took) {\n"
    "          box.setSelectionRange(part ? start : 0, part ? end : text.length);\n"
    "          own = true;\n"
    "          try {\n"
    '            done = document.execCommand("copy");\n'
    "          } catch (error) {\n"
    "            done = false;\n"
    "          }\n"
    "          own = false;\n"
)
"""The copy command's own lines, whole: the box is asked to take the focus, the script looks
at once whether it did and whether it sits in a fold that is closed (a browser goes on
reporting a box hidden that way as focused for a moment), and only then selects what the
press meant and runs the command, marked as the page's own for as long as it runs."""
CLIPS = (
    "    var clips = 0;\n",
    "    var own = false;\n",
    "    function standing(mine) {\n      return current(mine) && mine.clips === clips;\n    }\n",
    "    function clipped() {\n      if (!own) {\n        clips += 1;\n      }\n    }\n",
    '    document.addEventListener("copy", clipped);\n',
    '    document.addEventListener("cut", clipped);\n',
    "        if (standing(mine)) {\n          say(part ?",
    "        if (!standing(mine)) {\n          return;\n        }\n        box.focus(",
)
"""A copy or cut the reader makes anywhere on the page is the newer thing on the clipboard:
the script counts them, leaving out the copy its own command makes; a waiting Copy goes on
only while its turn is current, the text is the press's and that count has not moved; and
both of a Copy's answers, the one that says it copied and the one that goes on to the copy
command, ask exactly that."""
DIRECTION = (
    "direction: box.selectionDirection",
    "      box.setSelectionRange(kept.start, kept.end, kept.direction);\n",
    "        box.setSelectionRange(was[0], was[1], was[2]);\n",
)
"""A selection goes back with the direction it had: the one Erase took, and the one the copy
command found just before it selected what to copy."""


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
    server writes holds one: no tool of that kind, no tooltip or label of that name, no
    element whose words are that name."""
    for name, page in shown.items():
        assert 'data-text-tool="paste"' not in page, name
        assert 'title="Paste"' not in page, name
        assert 'aria-label="Paste"' not in page, name
        assert ">Paste<" not in page, name


def test_each_tool_has_a_picture_of_its_own() -> None:
    """The four pictures the page writes and the one the script draws differ from each other,
    and the script holds each line of its picture once, as written."""
    script = SCRIPT.read_text(encoding="utf-8")

    assert len({*PICTURES.values(), PASTE_PICTURE}) == 5
    for line in PASTE_PICTURE:
        assert script.count(f'"{line}"') == 1, line


def test_the_tools_and_the_offer_stay_hidden_without_the_script(shown: dict[str, str]) -> None:
    """The tools and the put-back offer carry ``hidden`` as written; the paste-by-hand line and
    the line for what a press said do not."""
    for name, page in shown.items():
        form = school_text_form(page)
        hidden = [tag for tag in re.findall(r"<p [^>]*>", form) if tag.endswith(" hidden>")]
        assert hidden == [TOOLS.split("<button", 1)[0], OFFER.split("<button", 1)[0]], name
        assert form.count(" hidden") == 2, name


def test_no_tool_carries_a_name_or_submits(shown: dict[str, str]) -> None:
    """Every button of the form but Preview assignments is a plain button with no name, no
    value and no class. A tool shows no words: it carries its kind, and its name as a tooltip
    and as a label. The put-back offer carries its kind and a tab stop and shows its words;
    no other button of the form carries a tab stop. The form's one named control is the
    text."""
    for name, page in shown.items():
        form = school_text_form(page)
        buttons = [
            (attributes, re.sub(r"<[^>]+>", "", inside))
            for attributes, inside in re.findall(r"<button ([^>]*)>(.*?)</button>", form)
        ]
        pictured = [
            (f'type="button" data-text-tool="{kind}" title="{words}" aria-label="{words}"', "")
            for kind, words in (("select-all", "Select all"), ("copy", "Copy"), ("erase", "Erase"))
        ]
        assert buttons == [
            *pictured,
            ('type="button" data-text-tool="put-back" tabindex="0"', "Put it back"),
            ('type="submit" class="primary"', "Preview assignments"),
        ], name
        assert form.count("tabindex") == 1, name
        assert re.findall(r' name="([^"]*)"', form) == ["text"], name


def test_the_stylesheet_draws_the_tools_as_a_wrapping_row_and_a_hidden_group_not() -> None:
    """One rule puts the label and the tools on one line, one makes the tools a row that
    wraps, one keeps a group that carries ``hidden`` undrawn, four draw a press small and
    quiet around its picture with a reach that keeps the place to press 2.75rem high, and one
    lets the empty line for what a press did take no gap of its own in the form. Each is held
    as written and once, and no other rule names the tools; what a browser draws, and where a
    press answers, is measured apart."""
    css = STYLESHEET.read_text(encoding="utf-8")

    assert css.count(TOOLS_RULE) == 1
    assert css.count(HIDDEN_RULE) == 1
    assert css.count(PRESS_RULE) == 1
    assert css.count(PICTURE_RULE) == 1
    assert css.count(LINE_RULE) == 1
    assert css.count(HOVER_RULE) == 1
    assert css.count(REACH_RULE) == 1
    assert css.count(SAID_RULE) == 1
    assert css.count(FORM_GAP) == 1
    assert css.count("text-tools") == 8
    assert css.index(TOOLS_RULE) < css.index(HIDDEN_RULE)


def test_the_script_holds_each_sentence_a_press_can_say_once() -> None:
    """Each sentence, or opening of one, is in the script once, as written."""
    script = SCRIPT.read_text(encoding="utf-8")

    for sentence in SENTENCES:
        assert script.count(sentence) == 1, sentence


def test_the_script_makes_the_paste_button_only_where_clipboard_reading_was_found() -> None:
    """The lines that make the Paste button, put it among the tools and hide the paste-by-hand
    line are each in the script once, inside the one branch that found clipboard reading, up
    to that branch's last line. The script reads the clipboard in one place, once the Paste
    press has taken its turn, its range and the focus, and writes it in one place; and it
    shows the tools once."""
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
    assert script.count("tools.hidden = false;") == 1


def test_the_script_keeps_one_turn_for_the_line_and_for_what_a_press_waits_for() -> None:
    """The lines that keep the turn are each in the script once, as written. Two places start
    a turn: a press, and the one function for a change to the text, a leaving and a page
    brought back from the cache. Copy and Paste each take their turn once, and four answers
    ask whether it is still theirs: a paste handed over and a paste refused ask the turn and
    the text; a copy done and a copy sent on to the copy command ask, through one more
    question, also whether the reader copied or cut anything on the page meanwhile. A copy
    or cut by the reader starts no turn, so it leaves the line, the offer and a waiting
    paste alone. The offer ends in three places only (that one function,
    a paste that went in and Put it back), so a press of Select all, Copy or Erase leaves it
    standing: the function that ends it is called three times, each call held where it
    belongs (in that one function, right after a paste went in, and in Put it back), so a
    call moved into another tool fails here; and the two lines that end it, the kept text
    dropped and the offer hidden, are in the script nowhere else. A selection is put back
    with its direction."""
    script = SCRIPT.read_text(encoding="utf-8")

    for lines in TURN:
        assert script.count(lines) == 1, lines
    assert script.count("turn += 1;") == 2
    assert script.count("var mine = taken();") == 2
    assert script.count("current(mine)") == 4
    assert script.count("standing(mine)") == 3
    for lines in CLIPS:
        assert script.count(lines) == 1, lines
    assert script.count("clips += 1;") == 1
    assert script.count(" own = ") == 3
    assert script.count("forget();") == 3
    for lines in OFFER_ENDS:
        assert script.count(lines) == 1, lines
    assert script.count("      erased = null;\n      offer.hidden = true;\n") == 1
    assert script.count("erased = null;") == 2
    assert script.count("    var erased = null;\n") == 1
    assert script.count("offer.hidden = true;") == 1
    for line in DIRECTION:
        assert script.count(line) == 1, line
    assert script.count('box.setRangeText(given, start, end, "end");') == 1


def test_the_script_asks_in_one_place_whether_the_reader_moved_the_focus() -> None:
    """One function says whether the reader moved the focus to something else on the page
    since a press, and two answers ask it as they arrive: a paste handed over, which takes
    the focus to the box only when the reader did not move, and a copy sent on to the copy
    command, which gives the focus back, and says how to copy by hand from where the reader
    is, when the command refuses and the reader moved. For that command the box takes the
    focus without the page scrolling to it when the reader moved. The script looks whether
    the box did take the focus before it selects anything or runs the command: a box that
    could not, inside a fold closed meanwhile, has nothing selected and nothing copied from
    whatever else has the focus, and the reader is told how to copy by hand."""
    script = SCRIPT.read_text(encoding="utf-8")

    assert script.count(MOVED) == 1
    assert script.count(FOCUS_TAKEN) == 1
    assert script.count("document.activeElement === box") == 1
    assert script.count("movedFrom(") == 3
    assert script.count(MOVED_ASKED) == 2
    assert script.count("        if (!moved) {\n          box.focus();\n        }\n") == 1
    assert script.count("        if (done || (took && moved)) {\n") == 1
    assert script.count("        if (moved || !took) {\n          say(\n") == 1
