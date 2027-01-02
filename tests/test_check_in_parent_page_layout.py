# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the layout of the parent's page of the check-in's reminders on a phone with
large text: the page loads the check-in's stylesheet, its card carries the page's own class,
its note says "check-in" inside the span that never wraps, the stylesheet holds the card's
two rules and the heading's two rules exactly, and Blossom's own stylesheet is the
released one byte for byte. The page's title and the link on the parent's home say "Check-in
reminders" with no soft hyphen, and the page's heading holds exactly one. The page's
markup is pinned line by line with reminders on and after Turn off. No rule is worked out
here: the rules are compared as text."""

import base64
import hashlib
import pathlib
from datetime import date
from typing import Final

from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.routes import check_in_parent as parents
from blossom.settings import TEMPLATE_PATH, Settings
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, main_of

SECURE: Final = "https://testserver"
PAGE: Final = {"Accept": "text/html", "Origin": SECURE}
TODAY: Final = date(2026, 12, 14)
"""A Monday: a school day."""
PHONE: Final = "https://web.push.apple.com/MadeUpLayoutPhoneSentinel"
"""A made-up address on the one push host accepted. Nothing is ever sent to it."""
P256DH: Final = (
    base64.urlsafe_b64encode(
        b"\x04"
        + bytes.fromhex("6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296")
        + bytes.fromhex("4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5")
    )
    .rstrip(b"=")
    .decode("ascii")
)
"""The curve's own base point, a public value, standing for a made-up device's key."""
AUTH: Final = base64.urlsafe_b64encode(bytes(range(16, 32))).rstrip(b"=").decode("ascii")

LINK: Final = f'<link rel="stylesheet" href="{routes.STYLE}">'
"""The line that loads the check-in's stylesheet, the page's first."""
CARD: Final = '<section class="panel reminders-panel">'
"""The page's card, with the class its own rules name."""
WORD: Final = "check-in"
SPAN: Final = f'<span class="one-word">{WORD}</span>'
"""The word inside the span the check-in's stylesheet keeps on one line."""
NOTE: Final = '<p class="note">{{ whole(more) }}</p>'
"""The card's note as the template writes it, through the macro that draws the span."""
HEADING: Final = f"<h1>{parents.LINK_WORDS.replace('remind', 'remind&shy;')}</h1>"
"""The heading with a soft hyphen at the natural break of its long word, as Blossom writes
its headings' long words: shown only where the word is wider than its line."""
TITLE: Final = f"<title>Blossom - {parents.LINK_WORDS}</title>"
"""The page's title keeps its words without the soft hyphen."""
ON: Final = (
    LINK,
    HEADING,
    CARD,
    f'<p id="reminders-stand">{parents.ON_FOR_A_PHONE}</p>',
    f'<p class="note">{parents.WHAT_IT_DOES.replace(WORD, SPAN)}</p>',
    f'<form method="post" action="{parents.TURN_OFF}" class="action">',
    f'<button type="submit" class="secondary">{parents.TURN_OFF_WORDS}</button>',
    "</form>",
    "</section>",
    '<p class="return"><a href="/parent">Back to Family review</a></p>',
)
"""The page with reminders on, from its first line of its own, one written line each."""
OFF: Final = (
    LINK,
    HEADING,
    f'<p class="note" role="status">{parents.TURNED_OFF}</p>',
    CARD,
    f'<p id="reminders-stand">{parents.OFF_NOW}</p>',
    f'<p class="note">{parents.HOW_TO_TURN_ON}</p>',
    "</section>",
    '<p class="return"><a href="/parent">Back to Family review</a></p>',
)
"""The page after Turn off: the line that says so, and no form."""

RULES: Final = """
/* The parent's page of the reminders, on a phone with large text. Its card reaches into the
   page's side margin as a page's heading does, until it is 0.3rem from the screen's edge,
   and the card's side padding gives way to 0.5rem, so the button keeps to the card and the
   page never scrolls sideways. On a screen wider than about 17.3 times the text's size, an
   ordinary phone with ordinary text among them, the card is as every card is. */
.panel.reminders-panel {
  margin-inline: clamp(-0.95rem, 26vw - 4.5rem, 0px);
  padding-inline: clamp(0.5rem, 26vw - 3.3rem, 1.6rem);
}

@media (max-width: 30rem) {
  .panel.reminders-panel {
    padding-inline: clamp(0.5rem, 26vw - 3.3rem, 1.2rem);
  }
}
"""
"""The card's rules as the check-in's stylesheet ends: the comment, the rule and the rule a
narrow screen gets, where every card's side padding is 1.2rem."""

HEADING_RULES: Final = """
/* The same page's heading under any way of enlarging text. Blossom's stylesheet lets a
   heading break at its soft hyphen on a screen narrower than 13.75 times the browser's own
   text size. A text size set on the page itself is not counted by that, so here the page's
   main part, 2.5rem of side padding narrower than the screen, is asked for its own width
   in the page's text size, and the heading may break at its soft hyphen under the same
   13.75rem. A browser that cannot tell which page this is keeps Blossom's rule alone. */
@supports selector(:has(*)) {
  main:has(> .reminders-panel) {
    container-type: inline-size;
  }
}

@container (max-width: 11.25rem) {
  main > h1 {
    -webkit-hyphens: manual;
    hyphens: manual;
  }
}
"""
"""The heading's rules, the check-in's stylesheet's last: the comment, the rule that lets the
page's main part be asked for its width, and the rule a narrow one gets."""

WORDS: Final = "Check-in reminders"
"""The words of the page's title and of the link on the parent's home, with no soft hyphen."""
HOME_LINK: Final = f'<li><a href="/parent/check-in">{WORDS}</a></li>'
"""The link on the parent's home as written."""
WRITTEN_TITLE: Final = f"<title>Blossom - {WORDS}</title>"
"""The page's title as written."""
WRITTEN_HEADING: Final = "<h1>Check-in remind&shy;ers</h1>"
"""The page's heading as written, with its one soft hyphen."""
SOFT_HYPHEN: Final = chr(0xAD)
"""The soft hyphen as a character, which no page here holds: the heading writes its name."""

RELEASED: Final = "35e5a808574321f1736154954f428335c72d261450a677ec094dae1a827541a4"
"""The SHA-256 of Blossom's own stylesheet as released, every byte of it pinned. The check-in's
rules are in a stylesheet of its own."""
STYLESHEET: Final = TEMPLATE_PATH.parent / "static" / "blossom.css"
"""Blossom's own stylesheet, beside the templates' folder."""
CHECK_IN_STYLE: Final = "465a249049b54ff629fc99ff3dd85d6a5df2ef7d66e5040a0e67a1e2002aa877"
"""The SHA-256 of the check-in's own stylesheet, every rule of it pinned."""


def lines_of(page: str) -> tuple[str, ...]:
    """The written lines of the page's own part, from the line that loads the check-in's
    stylesheet, without their indentation and without the empty ones."""
    own = main_of(page)
    assert own.count(LINK) == 1, own
    kept = (line.strip() for line in own[own.index(LINK) :].splitlines())
    return tuple(line for line in kept if line)


def test_the_page_loads_the_check_in_style_and_its_card_carries_the_class(
    tmp_path: pathlib.Path,
) -> None:
    """With reminders on and after Turn off, the page is the pinned lines and no others."""
    settings = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
        }
    )
    with TestClient(create_app(settings), base_url=SECURE, follow_redirects=False) as client:
        for passphrase in (HERS, THEIRS):
            client.cookies.clear()
            came_in = client.post("/sign-in", data={"passphrase": passphrase}, headers=PAGE)
            assert came_in.status_code == 303, came_in.text
            if passphrase == HERS:
                sent = {"endpoint": PHONE, "p256dh": P256DH, "auth": AUTH}
                enrolled = client.post(
                    f"{routes.HOME}/remind", json=sent, headers={"Origin": SECURE}
                )
                assert enrolled.status_code == 200, enrolled.text
        home = client.get("/parent", headers=PAGE)
        assert home.status_code == 200
        assert home.text.count(HOME_LINK) == 1
        assert home.text.count(WORDS) == 1
        on = client.get(parents.PAGE, headers=PAGE)
        assert on.status_code == 200
        assert lines_of(on.text) == ON
        assert on.text.count(TITLE) == 1
        assert on.text.count("&shy;") == 1
        turned = client.post(parents.TURN_OFF, headers=PAGE)
        assert (turned.status_code, turned.headers["location"]) == (303, parents.DONE)
        off = client.get(parents.DONE, headers=PAGE)
        assert off.status_code == 200
        assert lines_of(off.text) == OFF
        assert off.text.count(TITLE) == 1
        assert off.text.count("&shy;") == 1


def test_the_check_in_style_ends_with_the_cards_two_rules() -> None:
    """The stylesheet names the card's class in those two rules and nowhere else, and the
    template names it once."""
    style = (TEMPLATE_PATH / "check_in.css").read_text(encoding="utf-8")
    assert style.endswith(RULES + HEADING_RULES)
    assert style.count(RULES) == 1
    assert style.count("reminders-panel") == 3
    assert (RULES + HEADING_RULES).count("container") == 2
    assert style.count("container") == 7
    assert style.count("/* The same page's heading under any way of enlarging text.") == 1
    assert style.count("/* The parent's page of the reminders") == 1
    template = (TEMPLATE_PATH / parents.TEMPLATE).read_text(encoding="utf-8")
    assert template.count("reminders-panel") == 1
    assert template.count('<link rel="stylesheet" href="{{ style }}">') == 1
    assert template.count(NOTE) == 1
    assert template.count("whole(") == 2
    assert parents.WHAT_IT_DOES.count(WORD) == 1
    assert style.count(".one-word {\n  white-space: nowrap;\n}\n") == 1


def test_the_title_and_the_home_link_hold_no_soft_hyphen_and_the_heading_holds_one() -> None:
    """The words are the literal "Check-in reminders": the title and the link as written hold
    no soft hyphen, by name or as a character, and the heading as written holds one."""
    assert parents.LINK_WORDS == WORDS
    assert TITLE == WRITTEN_TITLE
    assert HEADING == WRITTEN_HEADING
    for written in (WORDS, HOME_LINK, WRITTEN_TITLE):
        assert "&shy;" not in written
        assert SOFT_HYPHEN not in written
    assert WRITTEN_HEADING.count("&shy;") == 1
    assert SOFT_HYPHEN not in WRITTEN_HEADING


def test_the_check_in_style_is_the_pinned_text() -> None:
    """The check-in's own stylesheet is byte for byte the pinned one, so no rule is added
    to it, the heading's size or any page's included, without this test changing too."""
    style = (TEMPLATE_PATH / "check_in.css").read_bytes()
    assert hashlib.sha256(style).hexdigest() == CHECK_IN_STYLE


def test_blossoms_own_stylesheet_is_the_released_one() -> None:
    """Blossom's own stylesheet is byte for byte the released one, so no page outside the
    check-in is styled differently without this test changing too."""
    assert hashlib.sha256(STYLESHEET.read_bytes()).hexdigest() == RELEASED
