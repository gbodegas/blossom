# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that the word "check-in" is drawn inside one span that never wraps, wherever her
check-in pages and her week's check-in card say it, so a narrow screen with large text
cannot break the word at its hyphen."""

import html
import re
from typing import Final

from blossom.check_in import CHECKED_IN, WEEKEND
from blossom.routes import check_in as routes
from blossom.settings import TEMPLATE_PATH
from blossom.templating import page_templates

PAGES: Final = "student_check_in_page.html"
"""The template of every page of the check-in."""
WEEK: Final = "student_check_in.html"
"""The template of the check-in's card and line on her week."""
SPAN: Final = re.compile(r'<span class="one-word">[Cc]heck-in</span>')
"""The word as a page holds it, in either case the sentences write it in."""
RULE: Final = ".one-word {\n  white-space: nowrap;\n}\n"
"""The one rule that keeps the span on one line."""
MACRO: Final = re.compile(r"\{%- macro whole\(words\) -%\}.*?\{%- endmacro -%\}", re.DOTALL)
"""The macro that writes handed-in words with the word inside its span."""

DRAWN: Final = {
    PAGES: (
        ' tabindex="-1" autofocus>{{ whole(words) }}</h1>',
        '<p class="says">{{ whole(words) }}</p>',
        '<span class="facts">{{ whole(cannot_read_one) }}</span>',
        "<span>{{ whole(finish) }}</span></button>",
    ),
    WEEK: (
        '<h2 id="check-in-waiting">{{ whole(check_in.card.title) }}</h2>',
        '"><span>{{ whole(check_in.card.reads) }}</span>{% call drawing(',
        "<span>{{ whole(check_in.not_possible) }}</span></p>",
    ),
}
"""Every place a template writes words that can hold the word, as the template writes it:
the heading, the lines under it, the line of a homework named apart and the button under
the list; the title and link of her week's card and its line when no check-in is possible.
The button, the link and the line lay their contents out in a row, so each holds its words
in one plain span, which keeps them one run of text."""

SPANNED: Final = {
    routes.CARD_TITLE,
    routes.START,
    routes.NOT_POSSIBLE,
    routes.FINISH,
    routes.OTHER_DAY_SAVED,
    routes.CANNOT_READ_ONE,
}
"""The sentences holding the word that her pages and her week's card draw."""
APART: Final = {
    routes.NOT_HERS,
    routes.NOT_SENT[WEEKEND],
    routes.NOT_SENT[CHECKED_IN],
}
"""The sentences holding the word that none of those places draw: a refusal for someone who
is not her, and two answers of the trial page."""


def source(name: str) -> str:
    """One template as it is written."""
    return (TEMPLATE_PATH / name).read_text(encoding="utf-8")


def sentences() -> set[str]:
    """Every sentence the route module keeps as a constant, alone or in a table, that holds
    the word in either case. An address or a header name has no space and is no sentence."""
    kept: set[str] = set()
    for name, value in vars(routes).items():
        if not name.isupper():
            continue
        found = value.values() if isinstance(value, dict) else (value,)
        kept.update(
            text
            for text in found
            if isinstance(text, str) and " " in text and "check-in" in text.lower()
        )
    return kept


def whole(words: str) -> str:
    """The words as the pages' macro writes them."""
    macro = MACRO.search(source(PAGES))
    assert macro is not None
    drawn = page_templates().env.from_string(macro.group(0) + "{{ whole(words) }}", None)
    return drawn.render(words=words)


def test_every_sentence_with_the_word_is_drawn_whole_or_named_apart() -> None:
    """The route module's sentences holding the word are the listed ones and no others, so a
    sentence added with the word fails here until it is drawn through the span or named."""
    assert SPANNED.isdisjoint(APART)
    assert sentences() == SPANNED | APART


def test_each_place_a_template_writes_such_words_goes_through_the_macro() -> None:
    """Each listed place is written through the macro once and never bare, the macro is
    called nowhere else, and both templates hold the same macro."""
    for name, places in DRAWN.items():
        text = source(name)
        for place in places:
            assert text.count(place) == 1, (name, place)
            bare = place.replace("whole(", "").replace(") }}", " }}")
            assert bare.replace("<span>", "").replace("</span>", "") not in text, (name, place)
        assert text.count("whole(") == len(places) + 1, name
    macros = [MACRO.findall(source(name)) for name in DRAWN]
    assert [len(found) for found in macros] == [1, 1]
    assert macros[0] == macros[1]


def test_the_macro_puts_every_such_word_in_the_span_and_changes_no_text() -> None:
    """Each drawn sentence comes out with the word only inside the span, as many times as
    the sentence says it, and reads the same once the span's tags are taken away."""
    for sentence in sorted(SPANNED):
        said = sentence.format(then="Monday")
        drawn = whole(said)
        assert len(SPAN.findall(drawn)) == said.lower().count("check-in") > 0, said
        assert "check-in" not in SPAN.sub("", drawn).lower(), said
        bare = drawn.replace('<span class="one-word">', "").replace("</span>", "")
        assert html.unescape(bare) == said


def test_the_macro_escapes_the_words_around_the_span() -> None:
    """Words that hold markup are written as text, in both cases of the word."""
    assert whole("<b>check-in & Check-in</b>") == (
        '&lt;b&gt;<span class="one-word">check-in</span> &amp; '
        '<span class="one-word">Check-in</span>&lt;/b&gt;'
    )
    assert whole("All good!") == "All good!"


def test_the_style_keeps_the_span_on_one_line_with_one_rule() -> None:
    """The check-in's stylesheet holds the rule once and names the span nowhere else."""
    style = source("check_in.css")
    assert style.count(RULE) == 1
    assert style.count("one-word") == 1
