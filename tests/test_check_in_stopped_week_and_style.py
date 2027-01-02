# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that her week sends a confirmed Stop to the week marked stopped, that the week so
marked says reminders are off once in its reminders part and the week without the mark does
not say it there, and that the check-in's stylesheet holds exactly the listed selectors, read
by a plain split of its rules that refuses any text it cannot read exactly."""

import re
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Final

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.settings import TEMPLATE_PATH, Settings
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, fixture_clock

SECURE = "https://testserver"
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AFTERNOON = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
WEEK = "/student/due-this-week"
PAGE = {"Accept": "text/html"}
STOPPED_WEEK = f"{WEEK}?check_in=stopped"
"""Where her week's script sends her after a Stop the server confirmed."""
STYLE = TEMPLATE_PATH / "check_in.css"
GROUPS: Final = ("@media ", "@supports ", "@container ")
"""The at-rules whose block holds rules, read one level down. Any other at-rule is refused."""
HAS: Final = "@supports selector(:has(*))"
MOTION: Final = "@media (prefers-reduced-motion: no-preference)"
NARROW: Final = "@media (max-width: 30rem)"
CONTAINER: Final = "@container (max-width: 11.25rem)"
WIDE_PLACE: Final = "@container (min-width: 31em)"
NARROW_PLACE: Final = "@container (max-width: 20.2em)"
NARROWER_PLACE: Final = "@container (max-width: 18em)"
NARROWEST_PLACE: Final = "@container (max-width: 14em)"
FORCED: Final = "@media (forced-colors: active)"
SELECTORS: Final[tuple[tuple[str, str], ...]] = (
    (HAS, "body:has(.check-in)"),
    (HAS, "html:has(.check-in-bar)"),
    (HAS, "body:has(.check-in) > .masthead"),
    (HAS, "body:has(.check-in) > main"),
    (HAS, ".check-in"),
    (HAS, ".check-in > .check-in-form"),
    (HAS, ".check-in .back"),
    ("", ".check-in h1"),
    ("", ".check-in h1:focus"),
    ("", ".check-in h1.sentence"),
    ("", ".check-in .back"),
    ("", ".check-in .as-link"),
    ("", ".check-in .as-link"),
    ("", ".check-in-form p > a"),
    ("", ".check-in .check-in-update .note"),
    ("", ".check-in .title-row"),
    ("", ".check-in .title-row h1"),
    ("", ".check-in .help[open]"),
    ("", ".check-in .help summary"),
    ("", ".check-in .help summary::-webkit-details-marker"),
    ("", ".check-in .help summary::before"),
    ("", ".check-in .help"),
    ("", ".check-in-rows"),
    ("", ".check-in-row"),
    ("", ".check-in .opens"),
    ("", ".check-in .what"),
    ("", ".check-in .title"),
    ("", ".check-in-update h2"),
    ("", ".check-in .facts"),
    ("", ".check-in .time"),
    ("", ".check-in .optional"),
    ("", ".check-in .chips"),
    ("", ".check-in .chip"),
    ("", ".check-in .chip-not-yet"),
    ("", ".check-in .chip-to-turn-in"),
    ("", ".check-in .chip-quiet"),
    ("", ".check-in .chip-new"),
    ("", ".check-in .opens .chips"),
    ("", ".check-in-row:last-child"),
    ("", ".check-in-list .check-in-row"),
    ("", ".check-in-list .opens"),
    ("", ".check-in-list .what"),
    ("", ".check-in-list .chips"),
    ("", ".check-in-list .chevron"),
    ("", ".check-in-list .opens:focus-visible"),
    ("", ".check-in .says"),
    ("", ".check-in .find"),
    ("", ".check-in-line"),
    ("", ".check-in-line.stands"),
    ("", ".check-in-line .what"),
    ("", ".check-in-line p"),
    ("", ".check-in-line .title"),
    ("", ".check-in-line .facts"),
    ("", ".check-in-line form"),
    ("", ".check-in-line .check-in-button"),
    ("", ".check-in .chevron"),
    ("", ".check-in .finished input"),
    ("", ".check-in .finished input:checked"),
    ("", ".check-in .finished input:checked::after"),
    ("", ".check-in-update"),
    ("", ".check-in-saved"),
    ("", ".check-in .finished"),
    ("", ".check-in .turn-in"),
    ("", ".check-in .turn-in legend"),
    ("", ".check-in .answers"),
    ("", ".check-in .answer"),
    ("", ".check-in .answer input"),
    ("", ".check-in .answer:has(input:checked)"),
    ("", ".check-in .answer.saved"),
    ("", ".check-in .answer small"),
    ("", ".check-in .answer:has(input:focus-visible)"),
    ("", ".check-in .finished input:focus-visible"),
    ("", ".check-in .more summary"),
    ("", ".check-in .card-presses"),
    ("", ".check-in-button"),
    ("", ".check-in-button.filled"),
    ("", ".one-word"),
    ("", ".check-in-button.small"),
    ("", "#todays-check-in"),
    ("", "#reminders"),
    ("", "#todays-check-in > *"),
    ("", ".line-drawing"),
    ("", ".check-in-card"),
    ("", ".check-in-card h2"),
    ("", ".check-in-card .check-in-button"),
    ("", ".check-in-card .check-in-button:hover"),
    ("", ".line-drawing.arrow"),
    ("", ".check-in-word"),
    ("", ".check-in-word.not-possible"),
    ("", ".check-in-word a"),
    ("", ".reminders-row"),
    ("", ".reminders-row > summary"),
    ("", ".reminders-row > summary::-webkit-details-marker"),
    ("", ".reminders-row > summary:hover"),
    ("", ".reminders-row h2"),
    ("", "#reminders-state"),
    ("", '#reminders-state[data-state="mine"]'),
    ("", '#reminders-state[data-state="unknown"]'),
    ("", ".reminders-row[open] .fold-mark"),
    ("", ".reminders-open"),
    ("", ".reminders-open p"),
    ("", ".reminders-open button.secondary"),
    ("", ".reminders-open #remind-me"),
    ("", ".reminders-open #remind-me:hover"),
    (WIDE_PLACE, ".check-in-card"),
    (WIDE_PLACE, ".check-in-card h2"),
    (NARROW_PLACE, ".check-in-card"),
    (NARROW_PLACE, ".check-in-card h2"),
    (NARROW_PLACE, ".check-in-card .check-in-button"),
    (NARROWER_PLACE, ".check-in-card"),
    (NARROWEST_PLACE, ".check-in-card h2"),
    (NARROWEST_PLACE, ".check-in-card .arrow"),
    (NARROWEST_PLACE, ".reminders-row .bell"),
    (NARROWEST_PLACE, ".reminders-row > summary"),
    (NARROWEST_PLACE, ".reminders-row h2"),
    (NARROWEST_PLACE, ".reminders-row .fold-mark"),
    (NARROWEST_PLACE, ".reminders-open"),
    (NARROWEST_PLACE, ".reminders-open button.secondary"),
    (NARROWEST_PLACE, ".check-in-word"),
    (FORCED, ".check-in-card"),
    (FORCED, ".check-in-card .check-in-button"),
    (FORCED, ".check-in-word"),
    (FORCED, ".reminders-row"),
    ("", ".check-in-bar"),
    ("", ".check-in .result"),
    ("", ".check-in .said"),
    ("", ".check-in .problem"),
    ("", ".check-in-update .course"),
    ("", ".check-in-update .due"),
    ("", ".check-in-update .saved-line"),
    ("", ".check-in-update .saved-line"),
    ("", ".check-in-update .started"),
    ("", ".check-in .changed-box"),
    ("", ".check-in .changed-box p"),
    ("", ".check-in .changed-box .title"),
    ("", ".check-in .receipt"),
    ("", ".check-in .receipt p"),
    (HAS, ".check-in-update:not(.saved-done):not(:has(.finished-box:checked)) .quick"),
    (
        HAS,
        ".check-in-update:has(.finished-box:checked)"
        " .deliberate:not(:has(.copy input:checked)) .copy",
    ),
    (MOTION, ".check-in-button"),
    (MOTION, ".check-in .answer"),
    ("", ".panel.reminders-panel"),
    (NARROW, ".panel.reminders-panel"),
    (HAS, "main:has(> .reminders-panel)"),
    (CONTAINER, "main > h1"),
)
"""Every selector of the check-in's stylesheet, in the file's order, each with the at-rule
whose block holds it ("" at the top level)."""


@pytest.fixture(scope="module")
def weeks(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    """Her week, with no phone enrolled, as one running household server draws it with the
    stopped mark and without it."""
    folder = tmp_path_factory.mktemp("stopped-week")
    settings = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
        }
    )
    app = create_app(settings, real_clock=fixture_clock(AFTERNOON))
    with TestClient(
        app, base_url=SECURE, follow_redirects=False, headers={"Origin": SECURE}
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        assert came_in.status_code == 303, came_in.text
        pages = {
            "stopped": client.get(STOPPED_WEEK, headers=PAGE),
            "plain": client.get(WEEK, headers=PAGE),
        }
        assert [page.status_code for page in pages.values()] == [200, 200]
        yield {name: page.text for name, page in pages.items()}


def part_of(page: str) -> str:
    """The reminders part of her week as the page holds it, to the end of its row."""
    assert page.count('<div id="reminders"') == 1
    return '<div id="reminders"' + page.split('<div id="reminders"', 1)[1].split("</details>")[0]


def without_data(part: str) -> str:
    """A part without its data attributes: only what it draws."""
    return re.sub(r'\s+data-[a-z-]+="[^"]*"', "", part)


def test_her_weeks_reminders_part_sends_a_confirmed_stop_to_the_week_marked_stopped(
    weeks: dict[str, str],
) -> None:
    for page in weeks.values():
        opening = part_of(page).split(">", 1)[0]
        assert re.findall(r'data-stopped="([^"]*)"', opening) == [STOPPED_WEEK]


def test_her_week_marked_stopped_says_reminders_are_off_once_and_not_without_the_mark(
    weeks: dict[str, str],
) -> None:
    stopped, plain = part_of(weeks["stopped"]), part_of(weeks["plain"])
    assert without_data(stopped).count(routes.OFF) == 1
    assert without_data(plain).count(routes.OFF) == 0
    for page, part in ((weeks["stopped"], stopped), (weeks["plain"], plain)):
        assert part.count(f'data-off="{routes.OFF}"') == 1
        assert page.count(routes.OFF) == part.count(routes.OFF)


def refuse(why: str) -> None:
    """Stop reading the stylesheet, saying what could not be read exactly."""
    msg = f"the stylesheet cannot be read by the plain split: {why}"
    raise ValueError(msg)


def without_comments(text: str) -> str:
    """The text with each comment taken out, refusing a comment that holds a brace or is
    not closed, and quotes left unpaired by what was taken out."""
    first, *opened = text.split("/*")
    if "*/" in first:
        refuse("a comment closes that was never opened")
    kept = [first]
    for piece in opened:
        if "*/" not in piece:
            refuse("a comment is not closed")
        comment, rest = piece.split("*/", 1)
        if "{" in comment or "}" in comment:
            refuse(f"a comment holds a brace: /*{comment}*/")
        if "*/" in rest:
            refuse("a comment closes that was never opened")
        kept.append(" " + rest)
    left = "".join(kept)
    if left.count('"') % 2 or left.count("'") % 2:
        refuse("a quote is not paired")
    for quoted in re.findall(r"\"[^\"]*\"|'[^']*'", left):
        if "{" in quoted or "}" in quoted:
            refuse(f"a quoted value holds a brace: {quoted}")
    return left


def split_selectors(prelude: str) -> list[str]:
    """A rule's selectors, split at its commas, each with its space made single. A comma
    inside parentheses or brackets is refused, as is an empty selector or a semicolon."""
    if ";" in prelude:
        refuse(f"text that is not a rule: {prelude!r}")
    selectors, depth, current = [], 0, ""
    for character in prelude:
        depth += {"(": 1, "[": 1, ")": -1, "]": -1}.get(character, 0)
        if character == "," and depth:
            refuse(f"a comma inside parentheses: {prelude!r}")
        if character == "," and not depth:
            selectors.append(current)
            current = ""
        else:
            current += character
    selectors.append(current)
    named = [" ".join(selector.split()) for selector in selectors]
    if "" in named or depth:
        refuse(f"a selector list that is not whole: {prelude!r}")
    return named


def selectors_of(text: str) -> list[tuple[str, str]]:
    """Every selector of a stylesheet, in order, with the at-rule whose block holds it: the
    text before each opening brace at the top level, and inside each block of the at-rules
    in ``GROUPS``. Anything else, a block inside a rule's declarations, text between rules,
    an unbalanced brace or another at-rule, is refused."""
    pieces = re.split(r"([{}])", without_comments(text))
    found: list[tuple[str, str]] = []
    block: str | None = None
    in_rule = False
    for at in range(0, len(pieces) - 1, 2):
        before, brace = pieces[at], pieces[at + 1]
        prelude = " ".join(before.split())
        if in_rule:
            if brace == "{":
                refuse(f"a block inside a rule's declarations: {before.strip()!r}")
            in_rule = False
        elif brace == "}":
            if block is None or prelude:
                refuse(f"a closing brace with nothing to close, after {prelude!r}")
            block = None
        elif prelude.startswith("@"):
            if block is not None or not prelude.startswith(GROUPS):
                refuse(f"an at-rule the split does not read: {prelude!r}")
            block = prelude
        else:
            found += [(block or "", selector) for selector in split_selectors(prelude)]
            in_rule = True
    if pieces[-1].strip() or in_rule or block is not None:
        refuse("the file ends inside a block or with text after its last rule")
    return found


def test_the_check_in_style_holds_exactly_the_listed_selectors() -> None:
    """A selector added or removed is named, with the block that holds it. The stylesheet's
    pinned hash stands beside this and is not replaced by it."""
    found = Counter(selectors_of(STYLE.read_text(encoding="utf-8")))
    listed = Counter(SELECTORS)
    added = sorted((found - listed).elements())
    removed = sorted((listed - found).elements())
    assert (added, removed) == ([], []), f"added: {added}, removed: {removed}"


@pytest.mark.parametrize(
    "text",
    [
        "/* a { brace */ .a { color: red; }",
        ".a { color: red; } /* not closed",
        ".a { b { color: red; } }",
        "@font-face { font-family: x; }",
        "@media (x) { @media (y) { .a { color: red; } } }",
        ".a, { color: red; }",
        ":is(.a, .b) { color: red; }",
        ".a { color: red; } stray",
        ".a { color: red; } }",
        '.a { content: "{"; }',
    ],
    ids=[
        "brace in a comment",
        "comment not closed",
        "nested rule",
        "other at-rule",
        "nested at-rule",
        "empty selector",
        "comma in parentheses",
        "text after the last rule",
        "stray closing brace",
        "brace in a quoted value",
    ],
)
def test_the_split_refuses_text_it_cannot_read_exactly(text: str) -> None:
    with pytest.raises(ValueError, match="^the stylesheet cannot be read by the plain split: "):
        selectors_of(text)
