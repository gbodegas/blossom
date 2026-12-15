# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The one place the pages' templates are built, with the filters both pages use."""

import hashlib
import re
from typing import Final

from fastapi import Request
from fastapi.templating import Jinja2Templates

from blossom.agent.steps import step_label, step_sentence
from blossom.clock import spoken_day, spoken_time
from blossom.plan_reading import long_date
from blossom.plan_text import present_plan
from blossom.routes.navigation import (
    INSTRUCTIONS,
    TODAYS_PLAN,
    UPDATE_OR_TURN_IN,
    assignment_anchor,
    details_href,
    hand_in_result_anchor,
    note_action,
    note_add_action,
    note_add_href,
    note_anchor,
    note_delete_href,
    note_details_action,
    note_help_href,
    note_href,
    note_link_action,
    note_search_href,
    note_unlink_action,
    result_anchor,
    title_anchor,
    todays_plan_href,
    update_choice_anchor,
    update_row_href,
    week_href,
)
from blossom.school_instructions import to_wire, travels_in_words
from blossom.settings import STATIC_PATH, TEMPLATE_PATH

SOURCE_URL: Final = "https://github.com/gbodegas/blossom"
"""Where every page's footer offers Blossom's source to the people who use it, as section 13
of the GNU AGPL asks of a copy that serves people over a network. A modified copy run for
others points this at its own source."""

ASSETS = ("blossom.css", "blossom.js")
"""The packaged files a page links, whose tag changes whenever either does."""


def asset_tag() -> str:
    """A short tag of the stylesheet and the script as packaged, so a page links the
    version it was written for: a device that cached the last release's files fetches
    these afresh rather than running an old script against a new page."""
    digest = hashlib.sha256()
    for name in ASSETS:
        digest.update((STATIC_PATH / name).read_bytes())
    return digest.hexdigest()[:12]


SENTENCE_ENDS: Final = (".", "!", "?", chr(0x2026))
"""What ends a sentence: a period, the two marks, and an ellipsis."""
CLOSING_MARKS: Final = "\"')]" + chr(0x201D) + chr(0x2019)
"""What may follow the end of a sentence and still close it: a quote, straight or curled,
or a bracket."""


def ended(words: str) -> str:
    """``words`` as a sentence that ends once: a period is added only when they do not end
    one themselves, inside a closing quote or bracket included. What someone typed is never
    cut or changed."""
    trimmed = words.rstrip()
    return trimmed if trimmed.rstrip(CLOSING_MARKS).endswith(SENTENCE_ENDS) else f"{trimmed}."


SOFT_HYPHEN: Final = chr(0xAD)
"""A break a reader sees only where a word breaks there: a hyphen at the line's end."""
HEADING_BREAKS: Final = {
    word: word[:at] + SOFT_HYPHEN + word[at:]
    for word, at in (
        ("Homework", 4),
        ("homework", 4),
        ("Assignment", 6),
        ("assignments", 6),
        ("screenshots", 6),
        ("instructions", 7),
        ("February", 5),
        ("September", 6),
        ("November", 5),
        ("December", 5),
        ("reminders", 6),
    )
}
"""Each word of a page heading the app writes that is wider than the heading's whole line on
a 320 pixel screen with text at 200%, with a soft hyphen at its natural break: "Home-work",
"assign-ments", "Septem-ber". The page headings written in the templates carry the same
breaks."""
HEADING_WORD: Final = re.compile(r"\b(?:" + "|".join(HEADING_BREAKS) + r")\b")


def heading_breaks(heading: str) -> str:
    """``heading``, a page heading the app writes, with a soft hyphen at the natural break of
    each of its words too wide for a phone's screen with large text."""
    return HEADING_WORD.sub(lambda word: HEADING_BREAKS[word[0]], heading)


def answering(request: Request) -> None:
    """Mark a GET as the first showing of an answer: a press's one-time note read, or a
    check the address asks for."""
    request.state.answering = True


def fresh_answer(request: Request) -> bool:
    """Whether this response first shows an answer to the reader's own request: a press,
    which is every POST, or a GET its route marked with ``answering``."""
    return request.method == "POST" or getattr(request.state, "answering", False) is True


def lands(request: Request, here: object) -> str:
    """The attribute that gives the focus to the element saying a fresh answer, where
    ``here`` is true; nothing on any other showing of the page."""
    return " autofocus" if here and fresh_answer(request) else ""


def page_templates() -> Jinja2Templates:
    """The packaged templates, with ``clock`` for times, ``long_date`` for a date with its
    year, ``spoken_day`` for a day with its weekday, and its year when it is not today's,
    ``present`` for a saved plan's text, ``ended`` for typed words that close a
    sentence, ``heading_breaks`` for a page heading the app writes with its long words'
    soft hyphens, ``details_href`` for the address of an
    assignment's details, ``assignment_anchor`` for the id of an assignment's card or row,
    ``title_anchor`` for the id of its title on her week, where a link to it lands,
    ``week_href`` for her week with one card in view,
    ``result_anchor`` and ``hand_in_result_anchor`` for the places a save's redirect lands
    on, so a page and the address sent to it name a place the same way,
    ``update_choice_anchor`` for the group of her update's form that Change lands on,
    ``todays_plan_id`` and ``todays_plan_href`` for the place on her week that holds
    today's plan,
    ``instructions_id`` and ``update_or_turn_in_id`` for the places on an assignment's
    details that its links land on, ``lands`` for the attribute that gives the element
    saying a fresh answer the focus,
    ``asset_tag`` for the files a page links, ``source_url`` for the source the footer
    offers, ``wire`` for an instruction's words as a
    form carries them, ``step_label`` and ``step_sentence`` for a run's steps as a parent
    reads them, and the test ``in_words`` for words a form carries as they are."""
    templates = Jinja2Templates(directory=TEMPLATE_PATH)
    templates.env.filters["clock"] = spoken_time
    templates.env.filters["spoken_day"] = spoken_day
    templates.env.filters["ended"] = ended
    templates.env.filters["heading_breaks"] = heading_breaks
    templates.env.filters["step_sentence"] = step_sentence
    templates.env.globals["step_label"] = step_label
    templates.env.filters["long_date"] = long_date
    templates.env.filters["present"] = present_plan
    templates.env.filters["wire"] = to_wire
    templates.env.tests["in_words"] = travels_in_words
    templates.env.globals["asset_tag"] = asset_tag()
    templates.env.globals["source_url"] = SOURCE_URL
    templates.env.globals["assignment_anchor"] = assignment_anchor
    templates.env.globals["title_anchor"] = title_anchor
    templates.env.globals["details_href"] = details_href
    templates.env.globals["note_href"] = note_href
    templates.env.globals["note_help_href"] = note_help_href
    templates.env.globals["note_action"] = note_action
    templates.env.globals["note_delete_href"] = note_delete_href
    templates.env.globals["note_add_href"] = note_add_href
    templates.env.globals["note_add_action"] = note_add_action
    templates.env.globals["note_search_href"] = note_search_href
    templates.env.globals["note_link_action"] = note_link_action
    templates.env.globals["note_unlink_action"] = note_unlink_action
    templates.env.globals["note_details_action"] = note_details_action
    templates.env.globals["note_anchor"] = note_anchor
    templates.env.globals["result_anchor"] = result_anchor
    templates.env.globals["hand_in_result_anchor"] = hand_in_result_anchor
    templates.env.globals["update_choice_anchor"] = update_choice_anchor
    templates.env.globals["update_row_href"] = update_row_href
    templates.env.globals["week_href"] = week_href
    templates.env.globals["todays_plan_id"] = TODAYS_PLAN
    templates.env.globals["todays_plan_href"] = todays_plan_href
    templates.env.globals["instructions_id"] = INSTRUCTIONS
    templates.env.globals["update_or_turn_in_id"] = UPDATE_OR_TURN_IN
    templates.env.globals["lands"] = lands
    return templates
