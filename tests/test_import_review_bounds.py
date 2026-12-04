# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""An import review's three presses at every size and shape a page can take, and the bounds its
form is read within.

The form a page makes stays small however long the words in it are: a kept instruction travels
by its row, new words stay in their checkbox with a digest in the signed list, and each distinct
list of options is signed once, packed. The route reads every post within fixed limits of its own,
on fields, on one field's bytes and on all its bytes, an offer or a found row as much as a press,
and every other route keeps the parser's defaults. Past a limit a post isn't read: it says nothing
was saved, and what it typed is gone. A signed list has a ceiling of its own once unpacked, and a
press whose list is past it is refused whole, saying the review is too large. Sizes here are bytes
as sent, as the parser counts them, and there are no time assertions at any size. The largest pages
run by name, in ``tests/full_scale_import_review.py``.
"""

import asyncio
import base64
import hashlib
import html
import json
import pathlib
import re
import sqlite3
import zlib
from collections.abc import Callable, Sequence
from fnmatch import fnmatch
from typing import Any, ClassVar, Final, NamedTuple, cast
from urllib.parse import quote_plus, urlencode

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from blossom import screenshot_page, screenshot_posts
from blossom.routes import forms, imports
from blossom.school_instructions import to_wire
from blossom.screenshot_review import field_most
from blossom.screenshot_save import ReviewState
from blossom.stores.drafts import StoreBusy
from tests import full_scale_import_review, import_review_cases
from tests.import_review_cases import (
    ACCEPTANCE,
    FORM,
    MOST_BYTES,
    MOST_FIELDS,
    MOST_IN_A_FIELD,
    MOST_UNPACKED,
    TOO_LARGE,
    TYPED,
    Fields,
    Made,
    Presses,
    a_found_row_s_post,
    a_list_of_exactly,
    add_kept,
    all_found_onto_one_row,
    an_offer_s_post,
    as_a_browser_sends,
    body_with_a_paste,
    box_named,
    closed_cards,
    every_box_at_its_limit,
    every_card_open,
    every_choice,
    every_press_answered,
    every_row,
    fields_of,
    followed,
    has_review_form,
    her_name_answered,
    here,
    images,
    in_its_box,
    in_writes,
    instructions_answered,
    kept_words_on_record,
    largest_a_page_makes,
    list_of_stream,
    new_rows,
    no_date_subjects,
    on_record,
    open_cards,
    open_settings,
    options_of,
    padded_to,
    page_post,
    page_text,
    plain,
    press_over_socket,
    press_through,
    read_again_unsure,
    read_review,
    send,
    signed_again,
    sizes_as_sent,
    stream_of,
    the_worst_page,
    units_on,
    unoffered,
    unpacked,
    unpacked_bytes,
    with_a_kept_question,
    worded_options,
    written_as_the_older_form,
)
from tests.support import homework_answer, homework_card, serving, state_of

PARSERS_FIELDS: Final = 1_000
PARSERS_FIELD_BYTES: Final = 1024 * 1024
NOT_READ: Final = "That form could not be read, so nothing was saved."
NOTHING_KEPT: Final = "Nothing was kept or saved."
NOT_CARRIED: Final = (
    "Some of your choices can't be shown on this page. Check the review before trying again."
)
SAYS_BOTH: Final = "Choose these instructions or None of these apply, not both."
NOT_SAVED_YET: Final = "Not saved yet."
A_LONG_PASTE: Final = 30 * 1024 * 1024
"""Far past the parser's 1 MiB, at much less than a paste near the byte limit costs."""
THE_PRESSES: Final = ("keep", "later", "save")
ANSWERS: Final = {"keep": 200, "later": 303, "save": 200}
DEFAULT_SHAPES: Final = (
    "90 plain",
    "140 of one name",
    "one card, 2 kept of 40,000",
    "one card, 20 kept of 4,000 CJK",
    "one card, 300 kept of about 3,900 plain",
    "one card, 1 kept of 200,000 CJK",
    "one card, 1 kept of 2,000,000 plain",
    "one card, 200 kept of 4,000 random CJK",
)
"""The shapes of the acceptance list this module presses; the larger ones run by name."""
WHOLE_LIST: Final = (
    "90 plain",
    "300 plain",
    "600 plain",
    "460 every question",
    "600 every question",
    "140 of one name",
    "600 in groups of 20",
    "300 in groups of 60",
    "600 of one name",
    "450 on saved rows",
    "600 on saved rows",
    "450 every question on saved rows",
    "600 every question on saved rows",
    "one card, 2 kept of 40,000",
    "one card, 20 kept of 4,000 CJK",
    "one card, 300 kept of about 3,900 plain",
    "one card, 1 kept of 200,000 CJK",
    "one card, 1 kept of 2,000,000 plain",
    "one card, 200 kept of 4,000 random CJK",
    "one card, 18,100 kept of a few characters",
    "one card, 199,900 kept of a few characters",
    "600 saved rows, each with 1 kept of 4,000 random CJK",
)
"""The acceptance list, written out, so a shape can't leave it unseen."""
AWKWARD: Final = (
    'A "quote" and a \\ back',
    "Line one\nline two\r\nline three",
    "\U0001f600 beyond the basic plane",
    "plus + percent % amp & equals = hash #",
    "<b>markup</b> &amp; an entity",
)
"""Words whose every character has to come back as it was."""


@pytest.fixture(scope="module")
def pressed(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Presses]:
    """A shape's review pressed through, once however many tests read it."""
    done: dict[str, Presses] = {}

    def of(shape: str) -> Presses:
        if shape not in done:
            folder = tmp_path_factory.mktemp("shape")
            with (
                pytest.MonkeyPatch.context() as monkeypatch,
                here(open_settings(folder)) as browser,
            ):
                done[shape] = press_through(browser, shape, monkeypatch)
        return done[shape]

    return of


@pytest.fixture
def first_reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, int]]:
    """The limits each request's first read of its form was made with."""
    seen: list[tuple[float, int]] = []
    real = Request._get_form

    async def noted(
        self: Request,
        *,
        max_files: float = 1000,
        max_fields: float = 1000,
        max_part_size: int = 1024 * 1024,
    ) -> Any:  # noqa: ANN401  (Starlette's own form, passed on as it is)
        if self._form is None:
            seen.append((max_fields, max_part_size))
        return await real(
            self, max_files=max_files, max_fields=max_fields, max_part_size=max_part_size
        )

    monkeypatch.setattr(Request, "_get_form", noted)
    return seen


def a_small_page(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> Made:
    draft_id, page = new_rows(browser, monkeypatch, 1, 3, plain, name=True)
    return draft_id, page


def opened_for_typing(browser: TestClient, draft_id: str, page: str, typed: dict[str, str]) -> str:
    """The review after the family presses "Correct what was read" on each closed card that
    ``typed`` types into, in turn (``open_cards``): the page the typing is then made on."""
    cards = import_review_cases.closed_cards(import_review_cases.review_form(page), typed, ())
    return import_review_cases.open_cards(browser, draft_id, page, cards)


def padded_fields(fields: Fields, total: int) -> list[tuple[str, str]]:
    """This post with fields nothing reads, up to this many fields, as the raw post it is. A
    helper's post is checked to carry what its test typed and chose first (``carried``)."""
    assert total > len(fields)
    return import_review_cases.raw_post(fields, added=[("read:zz", "1")] * (total - len(fields)))


def is_not_read(answer: Any) -> bool:  # noqa: ANN401  (a response of either client)
    return answer.status_code == 400 and NOT_READ in page_text(answer.text)


def as_a_field_of(name: str, size: int) -> str:
    """A value that makes this name's field this many bytes as sent."""
    as_sent = len(quote_plus(name, safe="*-._"))
    return "a" * (size - as_sent)


# ------------------------------------------------------------------ every press at each size


@pytest.mark.parametrize("shape", DEFAULT_SHAPES)
def test_every_press_at_each_size(pressed: Callable[[str], Presses], shape: str) -> None:
    """Keep, Keep from its page, Later, Keep from Later's page, Save, and the presses from Save's
    page. The typing stays in its box on every page that has it, and Later's progress holds it."""
    every_press_answered(pressed(shape), shape)


@pytest.mark.parametrize("shape", DEFAULT_SHAPES)
def test_a_field_a_page_makes_stays_within_1_mib(
    pressed: Callable[[str], Presses], shape: str
) -> None:
    for press in pressed(shape).pressed:
        assert press.largest[0] <= 1024 * 1024, press.label


def test_the_acceptance_list_is_whole() -> None:
    """The module that runs by name holds the rest of the list, and pressing is what it does."""
    assert ACCEPTANCE == WHOLE_LIST
    assert sorted((*DEFAULT_SHAPES, *full_scale_import_review.FULL_SIZE_SHAPES)) == sorted(
        WHOLE_LIST
    )
    marks = getattr(full_scale_import_review.test_every_press_at_each_size, "pytestmark", [])
    assert [mark.args for mark in marks] == [
        ("shape", full_scale_import_review.FULL_SIZE_SHAPES),
    ]
    assert {name for name in vars(full_scale_import_review) if name.startswith("test_")} == {
        "test_every_press_at_each_size",
        "test_the_worst_page_at_full_scale",
        "test_every_box_at_its_limit",
        "test_the_longest_name_a_tick_carries_with_every_box_at_its_limit",
        "test_a_large_page_made_before_the_compact_list",
        "test_a_page_of_199900_kept_rows_made_before_the_compact_list",
        "test_the_42_mb_page_made_before_the_compact_list_saves_its_groups",
        "test_fields_at_the_limit_are_read_and_one_past_it_are_not",
        "test_a_conflict_on_199900_kept_rows_comes_back_as_posted",
        "test_600_rows_of_290_kept_rows",
        "test_the_200000_field_limit_reads_a_page_at_199808_fields_and_refuses_one_at_200408",
        "test_ticks_under_the_longest_name_up_to_137_mb",
        "test_a_paste_with_room_comes_back_whole_and_can_be_pressed",
        "test_a_paste_at_the_byte_limit_comes_back_on_a_page_whose_own_press_is_past_it",
        "test_a_list_of_one_long_string",
    }
    assert tuple(full_scale_import_review.FULL_SIZE_LISTS) == ("at the ceiling", "one byte past it")
    list_marks = getattr(full_scale_import_review.test_a_list_of_one_long_string, "pytestmark", [])
    assert ("kind", full_scale_import_review.FULL_SIZE_LISTS) in [m.args for m in list_marks]


def test_the_module_that_runs_by_name_isnt_collected() -> None:
    """Its file's name keeps it out of a plain ``pytest``, and it runs by naming the file."""
    file = pathlib.Path(full_scale_import_review.__file__).name
    assert not fnmatch(file, "test_*.py")
    assert not fnmatch(file, "*_test.py")


# ------------------------------------------------------------------ the fields a page can make


def test_the_worst_page_counts_each_kind_of_field(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record of what a card carries, which holds no limit. Four cards on saved rows with every
    question and box, each date typed as text no date reads as, ticking everything: every kind of
    field a page makes, so a new one breaks this. A card sends 30, its open mark and its group's
    tick among them, and the rest are the six signed fields, the check, the press and one name
    question."""
    with here(open_settings(tmp_path)) as browser:
        _, fields = the_worst_page(browser, monkeypatch, 1, 4)

    kinds: dict[str, int] = {}
    for name, _ in fields:
        head = name.split(":")[0]
        kind = ":".join(name.split(":")[:2]) if head == "answer" else head
        kinds[kind] = kinds.get(kind, 0) + 1
    assert kinds == {
        "version": 1,
        "progress_revision": 1,
        "acceptance": 1,
        "asked": 1,
        "defaults": 1,
        "identity": 1,
        "check": 1,
        "press": 1,
        "answer:name": 1,
        "digest": 4,
        "correct": 20,
        "read": 20,
        "refused": 8,
        "none": 4,
        "answer:confirm": 24,
        "answer:destination": 4,
        "answer:kind": 8,
        "answer:due": 4,
        "answer:assigned": 4,
        "answer:instructions": 12,
        "open": 4,
        "unit": 4,
    }
    assert len(fields) == 30 * 4 + 9


def test_typing_or_a_choice_that_does_not_reach_its_post_fails_the_test_as_it_is_sent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A helper's post whose typing or choice isn't in the submission it sends fails the test as
    it is sent, naming the field and the page: typing in a closed card no step of the test opened,
    typing in a box the page does not offer, and "No assigned date was given" chosen in a closed
    card. A helper opens no card on its own; typing in a card the test opens by its own press
    (``open_cards``, one "Correct what was read" press each) is sent as typed."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        [subject, *_] = no_date_subjects(page)
        closed_typing = page_post(page, "keep", typed={box: TYPED})
        closed_choice = page_post(page, "keep", choose={f"none:{subject}": "1"})
        card = import_review_cases.closed_cards(
            import_review_cases.review_form(page), {box: TYPED}, ()
        )
        opened_page = import_review_cases.open_cards(browser, draft_id, page, card)
        opened = page_post(opened_page, "keep", typed={box: TYPED})
    unoffered = 'correct:["no-such-row","title"]'
    not_offered = page_post(page, "keep", typed={unoffered: TYPED})

    assert len(card) == 1
    assert (box, TYPED) not in closed_typing
    assert (box, TYPED) in opened
    assert TYPED.replace(" ", "+").encode() in as_a_browser_sends(opened)
    with pytest.raises(pytest.fail.Exception, match="a closed card the test did not open") as one:
        as_a_browser_sends(closed_typing)
    with pytest.raises(pytest.fail.Exception, match="a box the page does not offer") as two:
        as_a_browser_sends(not_offered)
    with pytest.raises(pytest.fail.Exception, match="a closed card the test did not open") as three:
        as_a_browser_sends(closed_choice)
    for failed, name in ((one, box), (two, unoffered), (three, f"none:{subject}")):
        assert repr(name) in str(failed.value)
        assert f"/parent/imports/{draft_id}/review" in str(failed.value)
        assert "Blossom - Homework screenshots" in str(failed.value)


PLAIN_LISTS_OF_A_POST: Final[dict[str, Callable[[Fields], list[tuple[str, str]]]]] = {
    "a comprehension": lambda post: [(name, value) for name, value in post],
    "an unpacking": lambda post: [*post],
    "a copy": list,
}
PATHS_OF_A_POST: Final[dict[str, Callable[[TestClient, str, Fields], object]]] = {
    "send": lambda browser, draft_id, fields: import_review_cases.send(browser, draft_id, fields),
    "posted": lambda browser, draft_id, fields: import_review_cases.posted(
        browser, draft_id, fields
    ),
    "saved_with_corrections": lambda browser, draft_id, fields: (
        import_review_cases.saved_with_corrections(browser, draft_id, fields)
    ),
    "reviewed": lambda browser, draft_id, fields: import_review_cases.reviewed(
        browser, draft_id, fields
    ),
    "as_a_browser_sends": lambda _, __, fields: as_a_browser_sends(fields),
}


@pytest.mark.parametrize("path", PATHS_OF_A_POST)
@pytest.mark.parametrize("made", PLAIN_LISTS_OF_A_POST)
def test_a_plain_list_made_from_a_post_fails_on_every_path_naming_the_call(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, made: str, path: str
) -> None:
    """A plain list made from a helper's post goes nowhere: every path a test post is sent through
    fails the test, naming the file, the line and the function of the call, and nothing is sent."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        opened = opened_for_typing(browser, draft_id, page, {box: TYPED})
        plain_list = PLAIN_LISTS_OF_A_POST[made](page_post(opened, "keep", typed={box: TYPED}))
        before = every_row(browser)
        sent: list[object] = []
        monkeypatch.setattr(browser, "post", lambda *args, **_: sent.append(args))

        with pytest.raises(pytest.fail.Exception, match="a plain list") as failed:
            PATHS_OF_A_POST[path](browser, draft_id, plain_list)

        assert sent == []
        assert every_row(browser) == before
    said = str(failed.value)
    assert "test_import_review_bounds.py:" in said
    assert "raw_post" in said


def test_a_post_changed_after_it_was_made_fails_as_it_is_sent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A helper's post changed in place is not what its page and typing made: it fails the test as
    it is sent, naming the call."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        post = page_post(page, "keep")
        post.append(("extra", "1"))

        with pytest.raises(pytest.fail.Exception, match="changed after it was made") as failed:
            import_review_cases.send(browser, draft_id, post)

    assert "test_a_post_changed_after_it_was_made_fails_as_it_is_sent" in str(failed.value)


@pytest.mark.parametrize("made", PLAIN_LISTS_OF_A_POST)
def test_a_plain_list_never_passes_as_a_post_already_reviewed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, made: str
) -> None:
    """``Reviewed`` holds a helper's post or a raw post: a plain list wrapped in it fails."""
    with here(open_settings(tmp_path)) as browser:
        _, page = a_small_page(browser, monkeypatch)
        plain_list = PLAIN_LISTS_OF_A_POST[made](page_post(page, "save"))

        with pytest.raises(pytest.fail.Exception, match="a plain list"):
            import_review_cases.Reviewed(plain_list)


def test_a_raw_post_sends_exactly_the_changes_it_states(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raw post is the post it starts from with exactly the changes its call states, and it is
    sent as that payload, with no press added before it."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        post = page_post(page, "save", tick=units_on(page)[:1])
        raw = import_review_cases.raw_post(
            post, {"version": "0"}, removed=["unit"], added=[("injected", "sent twice")]
        )
        kept = [field for field in post if field[0] != "unit"]
        expected = [
            *[("version", "0") if name == "version" else (name, value) for name, value in kept],
            ("injected", "sent twice"),
        ]
        sent = every_post_recorded(monkeypatch)

        import_review_cases.saved_with_corrections(browser, draft_id, raw)

    assert list(raw) == expected
    assert sent == [expected]


@pytest.mark.parametrize(
    ("changes", "says"),
    [
        ({"replaced": {"no-such-field": "1"}}, "no-such-field"),
        ({"replaced": {"press": "save"}}, "changes nothing"),
        ({"removed": ["no-such-field"]}, "no-such-field"),
        ({"removed": [("press", "keep")]}, "('press', 'keep')"),
    ],
)
def test_a_raw_post_whose_stated_change_is_not_made_fails(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, Any],
    says: str,
) -> None:
    """A raw post states what it changes: a change that names a field the post doesn't hold, or
    that leaves the post as it was, fails the test as the post is made."""
    with here(open_settings(tmp_path)) as browser:
        _, page = a_small_page(browser, monkeypatch)
        post = page_post(page, "save")

        with pytest.raises(pytest.fail.Exception, match=re.escape(says)):
            import_review_cases.raw_post(post, **changes)


def test_a_raw_post_of_typing_a_closed_card_never_took_fails_as_it_is_made(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Altering a helper's post keeps its check: typing the post never carried fails the test as
    the raw post is made, so a raw post can't stand in for typing that was never sent."""
    with here(open_settings(tmp_path)) as browser:
        _, page = a_small_page(browser, monkeypatch)
        post = page_post(page, "save", typed={box_named(page, "title"): TYPED})

        with pytest.raises(pytest.fail.Exception, match="a closed card the test did not open"):
            import_review_cases.raw_post(post, {"version": "0"})


def every_post_recorded(monkeypatch: pytest.MonkeyPatch) -> list[list[tuple[str, str]]]:
    """Each post the helpers send to a review from here on, as sent, in order."""
    sent: list[list[tuple[str, str]]] = []
    original = import_review_cases.posted

    def recorded(browser: TestClient, draft_id: str, fields: Fields) -> Any:  # noqa: ANN401
        sent.append(list(fields))
        return original(browser, draft_id, fields)

    monkeypatch.setattr(import_review_cases, "posted", recorded)
    return sent


def groups_ticked(markup: str) -> list[str]:
    """Each group box this markup shows ticked, in order."""
    found = re.findall(r'name="unit" value="([^"]+)" checked', markup)
    return [html.unescape(unit) for unit in found]


def test_correct_what_was_read_goes_with_the_form_as_the_page_stands(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The "Correct what was read" press a test makes by its own call (``open_cards``) carries the
    form as the page stands, as a browser sends it with that button: every group box the page
    shows ticked and every other checked control, beside the hidden fields and the boxes. The page
    that press returns shows those groups ticked."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        cards = import_review_cases.closed_cards(
            import_review_cases.review_form(page), {box: TYPED}, ()
        )
        sent = every_post_recorded(monkeypatch)
        opened = import_review_cases.open_cards(browser, draft_id, page, cards)

    form = import_review_cases.review_form(page)
    ticked = groups_ticked(form)
    checked = [
        (html.unescape(name), html.unescape(value))
        for name, value in re.findall(
            r'<input type="[a-z]+" name="([^"]*)" value="([^"]*)" checked', form
        )
    ]
    assert len(cards) == 1
    assert ticked
    [press] = sent
    assert [value for name, value in press if name == "unit"] == ticked
    assert all(field in press for field in checked)
    assert press[-1] == ("press", cards[0])
    assert groups_ticked(opened) == ticked


def test_a_save_after_a_refused_review_changes_fails_the_test_naming_the_card_and_the_refusal(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the Review changes the family presses before a Save is refused (a card's due date box
    emptied: "A due date is needed."), the page it returns offers no Save, so the helper that makes
    a Save carrying corrections (``saved_with_corrections``) fails the test there, naming the card
    left open and the refusal line, and sends no Save: the one post it sends is Review changes."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        due = box_named(page, "due")
        opened = opened_for_typing(browser, draft_id, page, {due: ""})
        fields = page_post(opened, "save", typed={due: ""}, tick=groups_ticked(opened))
        sent = every_post_recorded(monkeypatch)
        with pytest.raises(pytest.fail.Exception) as failed:
            import_review_cases.saved_with_corrections(browser, draft_id, fields)

    said = str(failed.value)
    assert [value for post in sent for name, value in post if name == "press"] == ["review"]
    assert "Review changes was refused (422)" in said
    assert "A due date is needed." in said
    assert "Set 0-0 (screenshot 1, card 1)" in said


def test_the_limits_are_these_numbers() -> None:
    assert imports.REVIEW_FORM_FIELDS == MOST_FIELDS == 200_000
    assert imports.REVIEW_FORM_BYTES == MOST_BYTES == 139_952_128
    assert imports.REVIEW_FIELD_BYTES == MOST_IN_A_FIELD == MOST_BYTES
    assert screenshot_page.ASKS_MOST_BYTES == MOST_UNPACKED == 1_073_741_824


# ------------------------------------------------------------------ kept instructions by their rows


def test_a_kept_instruction_travels_by_its_row(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each kept option's value is its row, its label is that row's words, none of those words is in
    any value, and what's stored is those words exactly."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(
            browser, monkeypatch, more=len(AWKWARD), words=lambda _, k: AWKWARD[k]
        )
        rows = kept_words_on_record(browser)
        offered = worded_options(page, question)
        ticks = [value for value, _ in offered if value.startswith("k")]
        fields = ticks_of(page_post(page, "keep"), question, ticks)
        kept = send(browser, draft_id, fields)
        stored = instructions_answered(browser, draft_id)

    body = as_a_browser_sends(fields)
    assert len(ticks) == len(AWKWARD) + 1
    for value, words in offered:
        if value.startswith("k"):
            assert re.fullmatch(r"k[1-9][0-9]*", value)
            assert rows[int(value[1:])] == words
    assert not {to_wire(words) for words in rows.values()} & {value for value, _ in offered}
    assert not any(quote_plus(to_wire(words)).encode() in body for words in AWKWARD)
    assert not any(quote_plus(words).encode() in body for words in AWKWARD)
    assert kept.status_code == 200
    assert stored == [sorted(rows[int(tick[1:])] for tick in ticks)]


@pytest.mark.parametrize("standing", ["current", "history", "awaiting"])
def test_a_kept_row_in_each_state_is_resolved(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, standing: str
) -> None:
    """Ticked alone, it's stored in its words whichever way it stands."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, _, _ = with_a_kept_question(browser, monkeypatch, more=1)
        fresh = sqlite3.connect(state_of(browser).settings.database_path)
        try:
            fresh.execute(
                "UPDATE school_instructions SET state = ? WHERE text = 'Kept words 0.'",
                (standing,),
            )
            fresh.commit()
        finally:
            fresh.close()
        page = browser.get(f"/parent/imports/{draft_id}").text
        [question] = fields_of(page, "answer:instructions:")
        [tick] = [v for v, words in worded_options(page, question) if words == "Kept words 0."]
        answer = send(browser, draft_id, ticks_of(page_post(page, "keep"), question, [tick]))
        stored = instructions_answered(browser, draft_id)

    assert answer.status_code == 200
    assert stored == [["Kept words 0."]]
    assert NOT_CARRIED not in page_text(answer.text)


def test_each_kept_option_names_a_row_of_its_own_question(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four cards with four kept rows each: each option's row is one of its question's assignment,
    shown in that row's words."""
    with here(open_settings(tmp_path)) as browser:
        _, page, _ = with_a_kept_question(
            browser, monkeypatch, cards=4, more=3, words=lambda _, k: f"Kept words {k}."
        )
        fresh = sqlite3.connect(state_of(browser).settings.database_path)
        try:
            rows = {
                f"k{row}": (assignment, words)
                for row, assignment, words in fresh.execute(
                    "SELECT sequence, assignment_id, text FROM school_instructions"
                )
            }
        finally:
            fresh.close()

    seen = 0
    for question in fields_of(page, "answer:instructions:"):
        assignment = json.loads(question.removeprefix("answer:instructions:"))[0][1]
        for value, words in worded_options(page, question):
            if value.startswith("k"):
                seen += 1
                assert rows[value] == (assignment, words)
    assert seen == 16


@pytest.mark.parametrize("press", ["keep", "later"])
def test_a_kept_row_that_moved_the_revision_after_the_page_leaves_its_ticks_as_shown(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """The rows it ticked are stored in their words under the question it was shown, and the review
    asks again about the instructions as they stand now."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        words = kept_words_on_record(browser)
        posted = ticks_of(page_post(page, press), question, rows)
        add_kept(browser, 1, lambda _, __: "Kept by another tab.")
        fresh = sqlite3.connect(state_of(browser).settings.database_path)
        try:
            fresh.execute(
                "UPDATE school_instructions SET revision = revision + 1 WHERE text = ?",
                ("Kept by another tab.",),
            )
            fresh.commit()
        finally:
            fresh.close()
        answer = send(browser, draft_id, posted)
        stored = instructions_answered(browser, draft_id)
        now = followed(browser, answer)

    assert answer.status_code == ANSWERS[press]
    assert stored == [sorted(words[int(row[1:])] for row in rows)]
    assert fields_of(now, "answer:instructions:") != [question]
    assert "Kept by another tab." in {
        shown
        for name in fields_of(now, "answer:instructions:")
        for _, shown in worded_options(now, name)
    }


def test_a_new_word_tampered_with_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New words travel in the post, against their digest in the signed list: other words aren't
    what the page offered, and neither are a kept row's words written out."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        before = every_row(browser)
        posted = page_post(page, "keep")
        new = next(value for value, _ in worded_options(page, question) if value.startswith('"'))
        kept_words = next(
            words for value, words in worded_options(page, question) if value.startswith("k")
        )
        tampered = [
            send(browser, draft_id, ticks_of(posted, question, [other]))
            for other in (new[:-1] + 'x"', to_wire(kept_words), '"', "k")
        ]
        after = every_row(browser)

    assert [answer.status_code for answer in tampered] == [303, 303, 303, 303]
    assert before == after


def test_a_new_word_s_digest_is_its_sha_256() -> None:
    """A digest shorter or weaker than this lets other words pass for the ones a page offered."""
    field = 'answer:instructions:[["id","a"],["b"],1]'
    wire = to_wire("New words \u65e5")
    assert (
        screenshot_page.signed_option(field, wire) == hashlib.sha256(wire.encode()).hexdigest()[:32]
    )
    assert screenshot_page.signed_option(field, "k7") == "k7"
    assert screenshot_page.signed_option(field, "") == ""
    assert screenshot_page.signed_option("answer:due:x", wire) == wire


# ------------------------------------------------------------------ the limits


def test_a_post_at_the_field_limit_is_read_and_one_past_it_is_not(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real signed page's post, padded. At the limit the parser reads it. One past it says nothing
    was saved, every row on the record is as it was, and what it typed is gone."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        fields = page_post(page, "keep", typed={box: TYPED})
        at = send(browser, draft_id, padded_fields(fields, MOST_FIELDS))
        before = every_row(browser)
        past = send(browser, draft_id, padded_fields(fields, MOST_FIELDS + 1))
        after = every_row(browser)

    assert at.status_code == 200
    assert in_its_box(at.text, box) == TYPED
    assert is_not_read(past)
    assert TYPED not in past.text
    assert before == after


@pytest.mark.parametrize(
    "size",
    [PARSERS_FIELD_BYTES, PARSERS_FIELD_BYTES + 1, A_LONG_PASTE],
    ids=["1 MiB", "and 1", "30 MiB"],
)
def test_a_paste_comes_back_whole_in_its_box(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    """A box of these bytes as sent, past the parser's default, is too long for its field and comes
    back whole in its box."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        value = as_a_field_of(box, size)
        page = opened_for_typing(browser, draft_id, page, {box: value})
        fields = page_post(page, "keep", typed={box: value})
        before = every_row(browser)
        answer = send(browser, draft_id, fields)
        after = every_row(browser)

    assert dict(sizes_as_sent(as_a_browser_sends(fields)))[box] == size
    assert answer.status_code == 422
    assert in_its_box(answer.text, box) == value
    assert before == after


def test_a_field_past_the_byte_limit_is_not_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(
            browser, draft_id, page, {box: as_a_field_of(box, MOST_IN_A_FIELD + 1)}
        )
        fields = page_post(page, "keep", typed={box: as_a_field_of(box, MOST_IN_A_FIELD + 1)})
        before = every_row(browser)
        answer = send(browser, draft_id, fields)
        after = every_row(browser)

    assert dict(sizes_as_sent(as_a_browser_sends(fields)))[box] == MOST_IN_A_FIELD + 1
    assert is_not_read(answer)
    assert before == after


def test_a_body_at_the_byte_limit_is_read_and_one_past_it_is_not(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real signed page's post, padded, read at the limit and not one byte past it."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        body = as_a_browser_sends(page_post(page, "keep", typed={box: TYPED}))
        address = f"/parent/imports/{draft_id}/review"
        at_limit = b"".join(padded_to(body, MOST_BYTES))
        at = browser.post(address, content=at_limit, headers=FORM)
        before = every_row(browser)
        past = browser.post(address, content=at_limit + b"a", headers=FORM)
        after = every_row(browser)

    assert len(at_limit) == MOST_BYTES
    assert at.status_code == 200
    assert in_its_box(at.text, box) == TYPED
    assert is_not_read(past)
    assert TYPED not in past.text
    assert before == after


def test_reading_stops_at_the_byte_limit() -> None:
    """A body that goes on coming is read no further than the chunk that passes the limit."""
    reads = 0

    async def receive() -> dict[str, Any]:
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"a=" + b"b" * 1022 + b"&", "more_body": True}

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"content-type", FORM["content-type"].encode())],
        "query_string": b"",
        "app": object(),
    }

    async def read() -> None:
        request = forms.WithinBytes(Request(scope, receive), 10 * 1024)
        await forms.form_of(request, most_fields=10**6, most_field_bytes=10**6)

    with pytest.raises(forms.FormUnreadable):
        asyncio.run(read())
    assert reads == 10


def test_the_largest_body_within_the_limits_is_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every box at its limit in characters of four bytes, every date carrying its text and every
    new instruction ticked, within what the limit leaves a card."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, fields = every_box_at_its_limit(browser, monkeypatch, 1, 6)
        answer = send(browser, draft_id, fields)

    body = as_a_browser_sends(fields)
    assert answer.status_code == 200
    assert 100 * 1024 < len(body) / 6 <= 180 * 1024
    assert NOT_READ not in page_text(answer.text)


# ------------------------------------------------------------------ over a real socket


@pytest.mark.parametrize("declared", [True, False], ids=["content-length", "chunked"])
def test_a_body_at_the_byte_limit_and_one_past_it_over_a_socket(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """Delivered in many chunks, as a server delivers a body, counted across them all."""
    with here(open_settings(tmp_path)) as browser, serving(browser) as port:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        body = as_a_browser_sends(page_post(page, "keep", typed={box: TYPED}))
        at = press_over_socket(
            port,
            draft_id,
            padded_to(body, MOST_BYTES),
            length=MOST_BYTES if declared else None,
        )
        before = every_row(browser)
        past = press_over_socket(
            port,
            draft_id,
            padded_to(body, MOST_BYTES + 1),
            length=MOST_BYTES + 1 if declared else None,
        )
        after = every_row(browser)

    assert at.status == 200
    assert in_its_box(at.text, box) == TYPED
    assert past.status == 400
    assert NOT_READ in page_text(past.text)
    assert before == after


def test_a_post_at_the_field_limit_and_one_past_it_over_a_socket(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with here(open_settings(tmp_path)) as browser, serving(browser) as port:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        fields = page_post(page, "keep", typed={box: TYPED})
        at = as_a_browser_sends(padded_fields(fields, MOST_FIELDS))
        past = as_a_browser_sends(padded_fields(fields, MOST_FIELDS + 1))
        answered = press_over_socket(port, draft_id, in_writes(at, 256), length=len(at))
        before = every_row(browser)
        refused = press_over_socket(port, draft_id, in_writes(past, 256), length=len(past))
        after = every_row(browser)

    assert answered.status == 200
    assert in_its_box(answered.text, box) == TYPED
    assert refused.status == 400
    assert NOT_READ in page_text(refused.text)
    assert before == after


def test_a_field_past_the_byte_limit_over_a_socket(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with here(open_settings(tmp_path)) as browser, serving(browser) as port:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        body, _ = body_with_a_paste(page_post(page, "keep"), box, "a", MOST_BYTES + 1)
        before = every_row(browser)
        refused = press_over_socket(port, draft_id, in_writes(body, 64 * 1024), length=len(body))
        after = every_row(browser)

    assert len(body) == MOST_BYTES + 1
    assert refused.status == 400
    assert NOT_READ in page_text(refused.text)
    assert before == after


@pytest.mark.parametrize(
    ("size", "declared"), [(1, True), (7, False), (1025, True)], ids=["1", "7 chunked", "1025"]
)
def test_small_writes_keep_the_typing_exact(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, size: int, declared: bool
) -> None:
    """Every escape in the typing can be cut in two between writes."""
    words = 'Words \u65e5\u672c\u8a9e + % & = \U0001f600 "quoted"'
    with here(open_settings(tmp_path)) as browser, serving(browser) as port:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: words})
        body = as_a_browser_sends(page_post(page, "keep", typed={box: words}))
        answer = press_over_socket(
            port, draft_id, in_writes(body, size), length=len(body) if declared else None
        )

    assert answer.status == 200
    assert in_its_box(answer.text, box) == words


# ------------------------------------------------------------------ the longest name a tick carries


def test_the_longest_name_a_tick_carries(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sixty cards of one name on one saved row: one instruction question names every card, and
    each of its ticks is sent under that name."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = all_found_onto_one_row(browser, monkeypatch, 1, 60)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        fields = every_choice(page, "keep", {box: TYPED})
        answer = send(browser, draft_id, fields)
        stored = instructions_answered(browser, draft_id)

    ticks = [value for name, value in fields if name == question]
    assert len(ticks) == 61
    assert len(quote_plus(question, safe="*-._")) == 4_471
    assert answer.status_code == 200
    assert in_its_box(answer.text, box) == TYPED
    assert any(len(words) == 61 for words in stored)


# ------------------------------------------------------------------ other routes keep their limits


@pytest.mark.parametrize(
    "action", ["read", "find", "set-aside", "finish", "discard", "not-hers", "family"]
)
def test_another_route_keeps_its_limits(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """Status alone says nothing here: some of these answer 400 to any form they don't expect."""
    fields_at = urlencode([(f"f{n}", "1") for n in range(PARSERS_FIELDS)]).encode()
    one_more = fields_at + b"&g=1"
    field_at = b"f=" + b"a" * (PARSERS_FIELD_BYTES - 1)
    with here(open_settings(tmp_path)) as browser:
        draft_id, _ = a_small_page(browser, monkeypatch)
        address = (
            "/parent/actions/plan" if action == "family" else f"/parent/imports/{draft_id}/{action}"
        )
        before = every_row(browser)
        at_limit = [
            browser.post(address, content=body, headers=FORM) for body in (fields_at, field_at)
        ]
        past_limit = [
            browser.post(address, content=body, headers=FORM)
            for body in (one_more, field_at + b"a")
        ]
        after = every_row(browser)

    assert [NOT_READ in page_text(answer.text) for answer in at_limit] == [False, False]
    assert [is_not_read(answer) for answer in past_limit] == [True, True]
    assert before == after


# ------------------------------------------------------------------ every way into a press


@pytest.mark.parametrize(
    ("way", "press", "status"),
    [
        ("closed", "keep", 200),
        ("closed", "save", 200),
        ("busy", "keep", 503),
        ("busy", "later", 503),
        ("busy", "save", 503),
        ("refusing", "keep", 503),
        ("refusing", "later", 503),
        ("refusing", "save", 503),
        ("absent", "keep", 404),
        ("absent", "later", 404),
        ("absent", "save", 404),
    ],
)
def test_every_way_in_reads_within_the_bounds(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    first_reads: list[tuple[float, int]],
    way: str,
    press: str,
    status: int,
) -> None:
    """Past the parser's default at the door, whichever way the press goes after it: a closed
    review, a busy or refusing file, and a review that isn't there."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        fields = padded_fields(
            page_post(page, press, typed={box: TYPED}, tick=units_on(page)), PARSERS_FIELDS + 1
        )
        drafts = state_of(browser).import_drafts
        target = draft_id

        def busy(*_: object, **__: object) -> None:
            raise StoreBusy

        def refusing(*_: object, **__: object) -> None:
            raise sqlite3.OperationalError

        if way == "closed":
            drafts._connection.execute(
                "UPDATE import_drafts SET closed_at = ? WHERE draft_id = ?",
                ("2026-10-05T12:00:00+00:00", draft_id),
            )
            drafts._connection.commit()
        elif way == "busy":
            monkeypatch.setattr(drafts, "snapshot", busy)
        elif way == "refusing":
            monkeypatch.setattr(drafts, "snapshot", refusing)
        elif way == "absent":
            target = "a" * 32
        first_reads.clear()
        answer = send(browser, target, fields)

    assert answer.status_code == status, page_text(answer.text)[:300]
    assert NOT_READ not in page_text(answer.text)
    assert first_reads == [(MOST_FIELDS, MOST_IN_A_FIELD)]
    if (way, press) != ("closed", "keep"):
        assert TYPED in html.unescape(answer.text)


def test_a_press_too_long_for_its_box_past_a_thousand_fields(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, first_reads: list[tuple[float, int]]
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        words = "x" * (field_most("title") + 1)
        page = opened_for_typing(browser, draft_id, page, {box: words})
        fields = padded_fields(page_post(page, "keep", typed={box: words}), PARSERS_FIELDS + 1)
        first_reads.clear()
        answer = send(browser, draft_id, fields)

    assert answer.status_code == 422
    assert in_its_box(answer.text, box) == words
    assert first_reads == [(MOST_FIELDS, MOST_IN_A_FIELD)]


def test_a_page_out_of_date_past_a_thousand_fields(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, first_reads: list[tuple[float, int]]
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        first = send(browser, draft_id, every_choice(page, "keep"))
        fields = padded_fields(page_post(page, "keep", typed={box: TYPED}), PARSERS_FIELDS + 1)
        first_reads.clear()
        answer = send(browser, draft_id, fields)

    # Design 249-d5 revision 3: Keep writes the selection and raises the progress revision, so a
    # page from before it is behind: no form, and its typing comes back to copy.
    assert first.status_code == 200
    assert answer.status_code == 409
    assert TYPED in html.unescape(answer.text)
    assert first_reads == [(MOST_FIELDS, MOST_IN_A_FIELD)]


def test_a_save_resent_past_a_thousand_fields_writes_nothing_more(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, first_reads: list[tuple[float, int]]
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        fields = padded_fields(page_post(page, "save", tick=units_on(page)[:1]), PARSERS_FIELDS + 1)
        first = send(browser, draft_id, fields)
        before = every_row(browser)
        first_reads.clear()
        again = send(browser, draft_id, fields)
        after = every_row(browser)

    assert first.status_code == 200
    assert again.status_code == 200
    assert "Saved: 1 new assignment." in page_text(again.text)
    assert before == after
    assert first_reads == [(MOST_FIELDS, MOST_IN_A_FIELD)]


def test_a_review_id_that_isnt_one_answers_404_with_no_body_read(tmp_path: pathlib.Path) -> None:
    reads = 0
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal reads
        reads += 1
        return {"type": "http.request", "body": b"a=1", "more_body": False}

    async def send_back(message: dict[str, Any]) -> None:
        sent.append(message)

    with here(open_settings(tmp_path)) as browser:
        address = "/parent/imports/not-an-id/review"
        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": address,
            "raw_path": address.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"127.0.0.1:8781"),
                (b"origin", b"http://127.0.0.1:8781"),
                (b"content-type", FORM["content-type"].encode()),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8781),
        }
        asyncio.run(browser.app(scope, receive, send_back))  # type: ignore[arg-type]

    assert next(m["status"] for m in sent if m["type"] == "http.response.start") == 404
    assert reads == 0


# ------------------------------------------------------------------ an offer and a found row


@pytest.mark.parametrize(
    "make", [an_offer_s_post, a_found_row_s_post], ids=["an offer", "a found row"]
)
def test_an_offer_or_a_found_row_is_read_within_the_route_s_limits(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    first_reads: list[tuple[float, int]],
    make: Callable[[TestClient, pytest.MonkeyPatch], tuple[str, Fields]],
) -> None:
    """It goes to the route a press goes to, and is read with the same limits. Its every field is
    signed, so past the parser's default it is read and its signature refuses it, as a wrong
    signature or a changed answer is refused. Past the route's limit it isn't read. The post as its
    page wrote it is kept."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, fields = make(browser, monkeypatch)
        beyond_the_default = import_review_cases.raw_post(
            fields, added=[(f"read:{n}", "1") for n in range(PARSERS_FIELDS + 1 - len(fields))]
        )
        wrong_signature = import_review_cases.raw_post(fields, {"offer": "0" * 64})
        changed_answer = import_review_cases.raw_post(
            fields, {n: '{"new":7}' for n, _ in fields if n.startswith("answer:")}
        )
        before = every_row(browser)
        first_reads.clear()
        refused = [
            send(browser, draft_id, post).status_code
            for post in (beyond_the_default, wrong_signature, changed_answer)
        ]
        limits = list(first_reads)
        after = every_row(browser)
        past = send(browser, draft_id, padded_fields(fields, MOST_FIELDS + 1))
        kept = send(browser, draft_id, fields)
        answers = every_row(browser)["import_draft_answers"]

    assert len(beyond_the_default) == PARSERS_FIELDS + 1
    assert refused == [303, 303, 303]
    assert limits == [(MOST_FIELDS, MOST_IN_A_FIELD)] * 3
    assert before == after
    assert is_not_read(past)
    assert kept.status_code == 200
    assert answers != before["import_draft_answers"]


# ------------------------------------------------------------------ a paste


def test_a_long_paste_in_an_instructions_box_comes_back_whole(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paste past the parser's default in an Instructions box, with nothing on the record
    touched: the press is refused for its length, with the paste in the box."""
    paste = "\u65e5" * 200_000
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, _ = with_a_kept_question(browser, monkeypatch)
        box = box_named(page, "instruction")
        page = opened_for_typing(browser, draft_id, page, {box: paste})
        fields = every_choice(page, "keep", {box: paste})
        before = every_row(browser)
        answer = send(browser, draft_id, fields)
        after = every_row(browser)

    assert dict(sizes_as_sent(as_a_browser_sends(fields)))[box] > PARSERS_FIELD_BYTES
    assert answer.status_code == 422
    assert in_its_box(answer.text, box) == paste
    assert before == after


def test_a_paste_never_becomes_an_option(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paste = "\u65e5" * 200_000
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        box = box_named(page, "instruction")
        page = opened_for_typing(browser, draft_id, page, {box: paste})
        answer = send(browser, draft_id, every_choice(page, "keep", {box: paste}))

    assert answer.status_code == 422
    assert to_wire(paste)[:40] not in html.unescape(answer.text)
    assert paste not in {words for _, words in worded_options(answer.text, question)}


# ------------------------------------------------------------------ the signed list


def random_words(seed: int, count: int) -> str:
    """Words zlib can't shorten: each character from the digest of its place."""
    digest = hashlib.sha256()
    made = []
    for n in range(count):
        digest.update(f"{seed}-{n}".encode())
        made.append(chr(0x4E00 + digest.digest()[0] * 80 + digest.digest()[1] % 80))
    return "".join(made)


def test_the_signed_list_does_not_grow_with_words() -> None:
    """New words are a digest in the list and a kept row is its row, so an option costs the list
    the same however long its words are."""
    field = 'answer:instructions:[["id","a"],["b"],1]'

    def list_with(words: str) -> str:
        return screenshot_page.asks_text([(field, ["k1", "k2", to_wire(words), ""])])

    short, long = list_with("Short words."), list_with(random_words(1, 4_000))
    assert abs(len(long) - len(short)) <= 16
    assert len(long) < 256


def test_a_kept_word_is_nowhere_in_the_signed_list(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    long = random_words(2, 40_000)
    with here(open_settings(tmp_path)) as browser:
        _, page, question = with_a_kept_question(
            browser, monkeypatch, more=2, words=lambda _, k: f"{k} {long}"
        )
        asked = dict(page_post(page, "keep"))["asked"]

    assert len(asked) < 1024
    assert sum(1 for value, _ in options_of(page, question) if value.startswith("k")) == 3


@pytest.mark.parametrize("count", [1, 2, 3, 10, 200, 201, 202])
def test_a_list_is_sent_as_it_is(count: int) -> None:
    """A browser sends it unchanged, whatever its length: nothing in it is encoded, and it has no
    padding."""
    asks = [(f"answer:kind:{n}", [random_words(n, 5)]) for n in range(count)]
    asked = screenshot_page.asks_text(asks)
    assert asked.startswith("z1.")
    assert quote_plus(asked, safe="*-._") == asked
    assert "=" not in asked


def test_a_list_is_packed(pressed: Callable[[str], Presses]) -> None:
    """Dedupe alone leaves this page's list at 142,643 bytes as sent."""
    largest = max(press.largest for press in pressed("140 of one name").pressed)
    assert largest[1] == "asked"
    assert largest[0] < 32 * 1024


def test_each_distinct_list_once() -> None:
    """Six hundred names of one 40 KiB list: zlib sees only 32 KiB back, so writing the list out
    each time would hold it all."""
    long = [f"k{hashlib.sha256(str(n).encode()).hexdigest()[:24]}" for n in range(1_500)]
    asks = [(f"answer:destination:{n}", long) for n in range(600)]
    asked = screenshot_page.asks_text(asks)
    found = unpacked(asked)
    assert len(found["lists"]) == 1
    assert {index for _, index in found["asks"]} == {0}
    assert len(asked) < 80 * 1024
    assert screenshot_page.asks_read(asked)[0]["answer:destination:7"] == frozenset(long)


# ------------------------------------------------------------------ a row that can't be resolved


def ticks_of(fields: Fields, question: str, ticks: Sequence[str]) -> import_review_cases.RawPost:
    """This post with these ticks on this question, and nothing else ticked on it, as the raw post
    it is. A helper's post is checked to carry what its test typed and chose first (``carried``)."""
    held = [question] if any(name == question for name, _ in fields) else []
    return import_review_cases.raw_post(
        fields, removed=held, added=[(question, tick) for tick in ticks]
    )


def delete_row(browser: TestClient, row: str) -> None:
    fresh = sqlite3.connect(state_of(browser).settings.database_path)
    try:
        fresh.execute("DELETE FROM school_instructions WHERE sequence = ?", (int(row[1:]),))
        fresh.commit()
    finally:
        fresh.close()


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_row_that_cant_be_resolved_is_said(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """A kept row gone before the press, a defense since no code deletes one: the press is refused
    whole, the sentence said once, every answer as it was, and the typing back in its box."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        box = box_named(page, "instruction")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = page_post(page, press, typed={box: TYPED}, tick=units_on(page))
        delete_row(browser, rows[0])
        before = every_row(browser)
        answer = send(browser, draft_id, ticks_of(posted, question, rows))
        after = every_row(browser)

    said = page_text(answer.text)
    assert answer.status_code == 422, said[:300]
    assert NOTHING_KEPT in said
    assert said.count(NOT_CARRIED) == 1
    assert before == after
    assert in_its_box(answer.text, box) == TYPED


WORDS_CARRIED: Final = "next Tuesday"
ANOTHER_DATE: Final = "2026-10-03"
THE_DATE_AS_READ: Final = "the date as read"
BESIDE_THE_WORDS: Final[dict[str, tuple[str, list[str]]]] = {
    "an empty box": ("", []),
    THE_DATE_AS_READ: ("", []),
    "another date": (ANOTHER_DATE, []),
    "another date with a stray space": (f"{ANOTHER_DATE} ", [f"{ANOTHER_DATE} "]),
    "a five-digit year": ("12026-10-03", ["12026-10-03"]),
    "words in the box": ("Typed Words", ["Typed Words"]),
}
"""What's sent in a date box beside "No assigned date" and carried words, and what comes back of it
on Keep or Save for later, since the box doesn't hold it exactly. The date as read comes from the
page, and comes back too."""


class GoneRow(NamedTuple):
    """A review asking which kept rows apply, with words in saved progress beside another card's
    date box."""

    draft_id: str
    page: str
    question: str
    tick: str
    box: str
    as_read: str
    rows: list[str]


def a_row_to_lose_beside_words(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, *, words: bool = True
) -> GoneRow:
    draft_id, page, question = with_a_kept_question(
        browser, monkeypatch, cards=2, again=read_again_unsure
    )
    student = state_of(browser).project_state.student_id()
    drafts = state_of(browser).import_drafts
    now = drafts.snapshot(student, draft_id)
    opened = every_card_open(browser, draft_id, page)
    tick = next(
        name
        for name in fields_of(opened, "none:")
        if json.loads(name.removeprefix("none:"))[0].removeprefix("date:") not in question
    )
    box = f"correct:{tick.removeprefix('none:')}"
    as_read = in_its_box(opened, box)
    assert as_read not in (None, "", ANOTHER_DATE)
    kept = json.loads(now.progress or '{"v":4,"corrected":{},"selected":[]}')
    piece = json.loads(tick.removeprefix("none:"))[0]
    if words:
        kept["corrected"].setdefault(piece, {})["assigned"] = WORDS_CARRIED
    drafts.save_progress(
        student, draft_id, revision=now.progress_revision, progress=json.dumps(kept)
    )
    page = browser.get(f"/parent/imports/{draft_id}").text
    rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
    return GoneRow(draft_id, page, question, tick, box, str(as_read), rows)


def a_tab_saves_a_class(browser: TestClient, draft_id: str, row: str) -> None:
    """Another tab's Save for later from a fresh load, adding a class to the row."""
    student = state_of(browser).project_state.student_id()
    drafts = state_of(browser).import_drafts
    now = drafts.snapshot(student, draft_id)
    kept = json.loads(now.progress or '{"v":4,"corrected":{},"selected":[]}')
    kept["corrected"].setdefault(row, {})["course"] = "Other Tab Course"
    drafts.save_progress(
        student, draft_id, revision=now.progress_revision, progress=json.dumps(kept)
    )


def copies_on(page: str) -> list[str]:
    """Every box of typing given back to copy, each as often as the page draws it."""
    return re.findall(r'<textarea rows="2" readonly>\n(.*?)</textarea>', page, re.S)


def text_boxes_of(fields: Sequence[tuple[str, str]]) -> list[str]:
    """Every Class, Title and Instructions box of a post that holds anything, as sent."""
    out: list[str] = []
    for name, value in fields:
        if not name.startswith("correct:"):
            continue
        field = str(json.loads(name.removeprefix("correct:"))[1])
        if value and (field in ("course", "title") or field.startswith("instruction:")):
            out.append(value)
    return out


def signed_revision(fields: Fields) -> str:
    return dict(fields)["progress_revision"]


@pytest.mark.parametrize("variant", list(BESIDE_THE_WORDS))
@pytest.mark.parametrize("press", ["keep", "later"])
def test_a_row_that_cant_be_resolved_gives_back_what_the_tick_sets_aside_under_the_neutral_note(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str, variant: str
) -> None:
    """A kept row gone before the press, with "No assigned date" ticked beside words on another
    card: refused whole with nothing stored. The words come back with anything sent in the box that
    the box doesn't hold exactly, each once, and the form signs the posted revision."""
    with here(open_settings(tmp_path)) as browser:
        gone = a_row_to_lose_beside_words(browser, monkeypatch)
        sent, back = BESIDE_THE_WORDS[variant]
        if variant == THE_DATE_AS_READ:
            sent, back = gone.as_read, [gone.as_read]
        posted = page_post(gone.page, press, choose={gone.tick: "none"}, typed={gone.box: sent})
        delete_row(browser, gone.rows[0])
        before = every_row(browser)
        answer = send(browser, gone.draft_id, ticks_of(posted, gone.question, gone.rows))
        after = every_row(browser)

    said = page_text(answer.text)
    assert answer.status_code == 422, said[:300]
    assert NOTHING_KEPT in said
    assert said.count(NOT_CARRIED) == 1
    assert imports.UNSHOWN_TYPED in said
    assert imports.TYPED_SAID not in said
    assert sorted(copies_on(answer.text)) == sorted([*back, WORDS_CARRIED])
    assert before == after
    assert signed_revision(page_post(answer.text, press)) == signed_revision(posted)


@pytest.mark.parametrize("press", ["keep", "later"])
def test_a_row_that_cant_be_resolved_beside_words_behind_draws_no_form(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """Another tab saves for later after the page loads. The refused page draws no form and signs
    nothing, says its choices can't be shown and that it's out of date, and what the other tab
    saved stays."""
    with here(open_settings(tmp_path)) as browser:
        gone = a_row_to_lose_beside_words(browser, monkeypatch)
        posted = page_post(gone.page, press, choose={gone.tick: "none"})
        delete_row(browser, gone.rows[0])
        piece = json.loads(gone.tick.removeprefix("none:"))[0]
        row = piece.removeprefix("date:")
        a_tab_saves_a_class(browser, gone.draft_id, row)
        answer = send(browser, gone.draft_id, ticks_of(posted, gone.question, gone.rows))
        student = state_of(browser).project_state.student_id()
        held = state_of(browser).import_drafts.snapshot(student, gone.draft_id).progress

    said = page_text(answer.text)
    assert answer.status_code == 422
    assert 'name="progress_revision"' not in answer.text
    assert 'name="press"' not in answer.text
    assert said.count(NOT_CARRIED) == 1
    assert imports.OUT_OF_DATE in said
    assert held is not None
    assert json.loads(held)["corrected"][row]["course"] == "Other Tab Course"


@pytest.mark.parametrize(
    ("words", "stray_space", "back"),
    [
        (False, True, ["Typed Words "]),
        (True, False, [WORDS_CARRIED]),
        (True, True, ["Typed Words ", WORDS_CARRIED]),
    ],
    ids=["no words, a stray space", "words left unticked", "words left unticked, a stray space"],
)
@pytest.mark.parametrize("press", ["keep", "later"])
def test_a_row_that_cant_be_resolved_with_nothing_set_aside_behind_draws_no_form(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    press: str,
    words: bool,
    stray_space: bool,
    back: list[str],
) -> None:
    """With nothing "No assigned date" sets aside, behind another tab's Save for later: no form,
    every Class, Title and Instructions box sent to copy under the note for typing nothing stores,
    the words carried beside them, and the out-of-date notice."""
    with here(open_settings(tmp_path)) as browser:
        gone = a_row_to_lose_beside_words(browser, monkeypatch, words=words)
        typed = {box_named(gone.page, "title"): "Typed Words "} if stray_space else {}
        page = opened_for_typing(browser, gone.draft_id, gone.page, typed)
        posted = page_post(page, press, typed=typed)
        delete_row(browser, gone.rows[0])
        row = json.loads(gone.tick.removeprefix("none:"))[0].removeprefix("date:")
        a_tab_saves_a_class(browser, gone.draft_id, row)
        sent = ticks_of(posted, gone.question, gone.rows)
        answer = send(browser, gone.draft_id, sent)

    said = page_text(answer.text)
    others = [text for text in text_boxes_of(sent) if text not in back]
    assert answer.status_code == 422, said[:300]
    assert imports.UNSHOWN_TYPED in said
    assert imports.TYPED_SAID not in said
    assert others
    assert sorted(copies_on(answer.text)) == sorted([*others, *back])
    assert imports.OUT_OF_DATE in said
    assert 'name="progress_revision"' not in answer.text


@pytest.mark.parametrize(
    "variant", ["an empty box", THE_DATE_AS_READ, "another date", "a five-digit year"]
)
@pytest.mark.parametrize("press", ["keep", "later"])
def test_another_row_s_stray_space_stays_in_its_box_beside_a_row_lost(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str, variant: str
) -> None:
    """A stray space on another row's value stays in its box as sent, with no copy. The date and
    the words beside the tick still come back exactly."""
    with here(open_settings(tmp_path)) as browser:
        gone = a_row_to_lose_beside_words(browser, monkeypatch)
        sent, back = BESIDE_THE_WORDS[variant]
        if variant == THE_DATE_AS_READ:
            sent, back = gone.as_read, [gone.as_read]
        beside = json.loads(gone.tick.removeprefix("none:"))[0].removeprefix("date:")
        title = next(
            name
            for name in fields_of(gone.page, "correct:")
            if json.loads(name.removeprefix("correct:"))[1] == "title"
            and json.loads(name.removeprefix("correct:"))[0] != beside
        )
        drawn = in_its_box(gone.page, title)
        typed = {gone.box: sent, title: f"{drawn} "}
        form = import_review_cases.review_form(gone.page)
        opened = open_cards(
            browser, gone.draft_id, gone.page, closed_cards(form, typed, (gone.tick,))
        )
        posted = page_post(opened, press, choose={gone.tick: "none"}, typed=typed)
        delete_row(browser, gone.rows[0])
        answer = send(browser, gone.draft_id, ticks_of(posted, gone.question, gone.rows))

    said = page_text(answer.text)
    assert answer.status_code == 422, said[:300]
    assert imports.UNSHOWN_TYPED in said
    assert sorted(copies_on(answer.text)) == sorted([*back, WORDS_CARRIED])
    assert in_its_box(answer.text, title) == f"{drawn} "


@pytest.mark.parametrize(
    ("variant", "back"),
    [
        ("an empty box", [WORDS_CARRIED]),
        (THE_DATE_AS_READ, [WORDS_CARRIED]),
        ("another date", []),
        ("another date with a stray space", [f"{ANOTHER_DATE} "]),
        ("a five-digit year", ["12026-10-03"]),
        ("words in the box", ["Typed Words"]),
    ],
)
def test_save_on_a_row_that_cant_be_resolved_keeps_its_own_reading_of_the_date_box(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, variant: str, back: list[str]
) -> None:
    with here(open_settings(tmp_path)) as browser:
        gone = a_row_to_lose_beside_words(browser, monkeypatch)
        sent = gone.as_read if variant == THE_DATE_AS_READ else BESIDE_THE_WORDS[variant][0]
        posted = page_post(gone.page, "save", choose={gone.tick: "none"}, typed={gone.box: sent})
        delete_row(browser, gone.rows[0])
        answer = send(browser, gone.draft_id, ticks_of(posted, gone.question, gone.rows))

    said = page_text(answer.text)
    assert answer.status_code == 422, said[:300]
    assert imports.UNSHOWN_TYPED not in said
    assert (imports.TYPED_SAID in said) == bool(back)
    assert copies_on(answer.text) == back
    assert signed_revision(page_post(answer.text, "save")) == signed_revision(posted)


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_row_that_cant_be_resolved_brings_back_the_choices_that_can_show(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = page_post(page, press, tick=units_on(page))
        delete_row(browser, rows[0])
        answer = send(browser, draft_id, ticks_of(posted, question, rows))

    shown = dict(options_of(answer.text, question))
    assert answer.status_code == 422
    assert rows[0] not in shown
    assert all(shown[row] for row in rows[1:])
    assert not shown[""]
    assert page_text(answer.text).count(NOT_CARRIED) == 1


def test_a_row_that_cant_be_resolved_on_a_page_out_of_date_is_said(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its choices don't carry onto a page of another version, and that's said with the rest."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = ticks_of(page_post(page, "keep"), question, rows)
        assert send(browser, draft_id, ticks_of(posted, question, rows[1:])).status_code == 200
        delete_row(browser, rows[0])
        before = every_row(browser)
        answer = send(browser, draft_id, posted)
        after = every_row(browser)

    said = page_text(answer.text)
    assert answer.status_code == 422
    assert imports.OUT_OF_DATE in said
    assert said.count(NOT_CARRIED) == 1
    assert before == after


def test_a_row_that_cant_be_resolved_with_no_rows_left_to_show_is_said(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_rows(*_: object, **__: object) -> None:
        return None

    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = ticks_of(page_post(page, "keep"), question, rows)
        delete_row(browser, rows[0])
        monkeypatch.setattr(imports, "rows_of", no_rows)
        answer = send(browser, draft_id, posted)

    assert answer.status_code == 422
    assert page_text(answer.text).count(NOT_CARRIED) == 1


def test_a_refused_row_behind_another_tab_s_save_for_later_draws_no_form(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Save for later in another tab moves the revision with no change of version. A page signed
    with the newer one would let its next Save for later overwrite that tab's progress unseen, so
    the refused page draws no form and signs nothing."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = ticks_of(page_post(page, "keep"), question, rows)
        other_tab = page_post(page, "later")
        assert send(browser, draft_id, other_tab).status_code == 303
        now = browser.get(f"/parent/imports/{draft_id}").text
        delete_row(browser, rows[0])
        answer = send(browser, draft_id, posted)

    signed = dict(posted)["progress_revision"]
    assert dict(page_post(now, "keep"))["progress_revision"] != signed
    assert answer.status_code == 422
    assert 'name="progress_revision"' not in answer.text
    assert page_text(answer.text).count(NOT_CARRIED) == 1
    assert imports.OUT_OF_DATE in page_text(answer.text)


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_row_that_resolves_says_nothing_of_it(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        words = kept_words_on_record(browser)
        posted = page_post(page, press, tick=units_on(page))
        accepted = len(every_row(browser)["grade_acceptances"])
        answer = send(browser, draft_id, ticks_of(posted, question, rows))
        said = page_text(followed(browser, answer))
        stored = instructions_answered(browser, draft_id)
        record = every_row(browser)

    assert answer.status_code == ANSWERS[press]
    assert NOT_CARRIED not in said
    answered = sorted(words[int(row[1:])] for row in rows)
    if press == "save":
        # The group ticked and its question answered on the page: Save writes it once with that
        # answer, so the record holds exactly those instructions as current and no draft answer
        # is left for the saved group.
        assert len(record["grade_acceptances"]) == accepted + 1
        assert sorted(row[2] for row in record["school_instructions"] if row[9] == "current") == (
            answered
        )
        assert stored == []
    else:
        assert stored == [answered]


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_press_with_one_row_gone_keeps_nothing_of_the_rest(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """Two questions on the page, one naming a row that's gone: the other's answer isn't kept
    either."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, _ = with_a_kept_question(browser, monkeypatch, cards=2)
        first, second = fields_of(page, "answer:instructions:")
        gone = next(value for value, _ in options_of(page, first) if value.startswith("k"))
        stays = next(value for value, _ in options_of(page, second) if value.startswith("k"))
        posted = page_post(page, press, tick=units_on(page))
        fields = ticks_of(ticks_of(posted, first, [gone]), second, [stays])
        delete_row(browser, gone)
        before = every_row(browser)
        answer = send(browser, draft_id, fields)
        after = every_row(browser)

    assert answer.status_code == 422
    assert before == after
    assert page_text(answer.text).count(NOT_CARRIED) == 1
    assert (stays, True) in options_of(answer.text, second)


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_row_gone_beside_none_apply_is_answered_as_any_row_there_is(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """Beside "None of these apply", a kept row that's gone is refused for saying both, and the
    choices that can't be shown are said as well."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = page_post(page, press, tick=units_on(page))
        delete_row(browser, rows[0])
        before = every_row(browser)
        answer = send(browser, draft_id, ticks_of(posted, question, [rows[0], ""]))
        after = every_row(browser)

    said = page_text(answer.text)
    assert answer.status_code == 422
    assert SAYS_BOTH in said
    assert NOTHING_KEPT in said
    assert said.count(NOT_CARRIED) == 1
    assert before == after


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_store_that_refuses_the_kept_read_gives_the_typing_back(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    async def refuses(*_: object) -> None:
        raise sqlite3.OperationalError

    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        box = box_named(page, "instruction")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = page_post(page, press, typed={box: TYPED}, tick=units_on(page))
        before = every_row(browser)
        monkeypatch.setattr(imports, "kept_words", refuses)
        answer = send(browser, draft_id, ticks_of(posted, question, rows))
        after = every_row(browser)

    assert answer.status_code == 503
    assert TYPED in html.unescape(answer.text)
    assert before == after


PAGE_KEY: Final = b"synthetic page key"


def signed_by(key: bytes, asked: str, digests: int = 0) -> list[tuple[str, str]]:
    """A review form's signed fields holding this list, and their check under this key."""
    fields = [
        ("version", "1"),
        ("progress_revision", "0"),
        ("acceptance", "a" * 32),
        ("asked", asked),
        ("defaults", "{}"),
        ("identity", "[]"),
        *((f"digest:{n}", "") for n in range(digests)),
    ]
    return [*fields, ("check", screenshot_page.page_check(key, fields))]


# ------------------------------------------------------------------ what a press doesn't scan


def test_an_older_page_reads_its_kept_rows_once_a_question(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ticks hold words, each to be matched with its row, and there can be as many as a press
    has fields: once for the map and once to read the question, however many it ticks."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(
            browser, monkeypatch, more=2_000, words=lambda _, k: f"K{k}"
        )
        older = written_as_the_older_form(browser, draft_id, page)
        words = [value for value, _ in options_of(older, question) if value.startswith('"')]
        reads = 0
        real = screenshot_posts._kept_of

        def counted(*args: Any) -> Any:  # noqa: ANN401  (passed on as it is)
            nonlocal reads
            reads += 1
            return real(*args)

        monkeypatch.setattr(screenshot_posts, "_kept_of", counted)
        answer = send(browser, draft_id, ticks_of(page_post(older, "keep"), question, words))

    assert len(words) > 2_000
    assert answer.status_code == 200
    assert reads <= 2


def test_a_posted_choice_is_never_scanned() -> None:
    """A question's options are checked against its posted values, and there can be as many of each
    as a press has fields."""

    class NoScan(tuple[str, ...]):
        __slots__ = ()

        def __contains__(self, _: object) -> bool:
            raise AssertionError

    question = screenshot_page.Question(
        "answer:kind:x", "Which?", (("one", "One", True), ("two", "Two", False)), many=True
    )
    _, splits, _, _, _, _ = screenshot_page._carried(
        [], (question,), [], {"answer:kind:x": NoScan(("two",))}, {}
    )

    assert [checked for _, _, checked in splits[0].options] == [False, True]


def test_a_post_s_fields_arent_compared_with_its_signed_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A page signs a digest for each of its groups, and a press can have as many fields as its
    limit allows. Telling the two apart takes the same few comparisons however many groups."""

    class Counted(str):
        __slots__ = ()
        compared: ClassVar[int] = 0
        __hash__ = str.__hash__

        def __eq__(self, other: object) -> bool:
            Counted.compared += 1
            return str.__eq__(self, other)

    monkeypatch.setattr(screenshot_posts, "fold_reads", lambda _: {})
    many = 2_000
    items = [
        *signed_by(PAGE_KEY, screenshot_page.asks_text([]), digests=500),
        ("press", "keep"),
        *((Counted("read:zz"), "1") for _ in range(many)),
    ]
    post = screenshot_posts.read_review(items, PAGE_KEY, cast(ReviewState, None), {})

    assert post.press == "keep"
    assert Counted.compared < many * 20


# ------------------------------------------------------------------ what a post has to be first


def kept_row_statements(browser: TestClient, press: Callable[[], Any]) -> list[str]:
    """The statements about kept rows this press ran on the record's connection, values in them."""
    seen: list[str] = []
    connection = state_of(browser).project_state._connection
    connection.set_trace_callback(
        lambda statement: seen.append(statement) if "school_instructions" in statement else None
    )
    try:
        press()
    finally:
        connection.set_trace_callback(None)
    return seen


CRAFTED_NAMES: Final = (
    "answer:instructions:" + "[" * 200_000,
    "answer:instructions:5",
    'answer:instructions:[["id","never signed"],[],1]',
)


@pytest.mark.parametrize("name", CRAFTED_NAMES, ids=["deep", "number", "an id"])
def test_a_post_its_page_didnt_sign_looks_nothing_up(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Refused before anything it names is read: no more statements about kept rows than the same
    post without the name, and none about what it names, whether or not its own list holds that
    name. Its list isn't signed either."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, _ = with_a_kept_question(browser, monkeypatch)
        unsigned = import_review_cases.raw_post(page_post(page, "keep"), {"check": "0" * 64})
        its_own_list = import_review_cases.raw_post(
            unsigned, {"asked": screenshot_page.asks_text([(name, ["k1"])])}
        )
        named = import_review_cases.raw_post(unsigned, added=[(name, "k1")])
        listed = import_review_cases.raw_post(its_own_list, added=[(name, "k1")])
        answers = []
        plain_post = kept_row_statements(
            browser, lambda: answers.append(send(browser, draft_id, unsigned))
        )
        named_post = kept_row_statements(
            browser, lambda: answers.append(send(browser, draft_id, named))
        )
        listed_post = kept_row_statements(
            browser, lambda: answers.append(send(browser, draft_id, listed))
        )

    assert [answer.status_code for answer in answers] == [303, 303, 303]
    assert len(named_post) == len(plain_post)
    assert len(listed_post) == len(plain_post)
    assert not any("never signed" in statement for statement in (*named_post, *listed_post))


@pytest.mark.parametrize("name", CRAFTED_NAMES, ids=["deep", "number", "an id"])
def test_a_name_the_signed_list_doesnt_hold_looks_nothing_up(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Field names aren't signed, so a good signature says nothing of them. The question has to be
    in the signed list before its name is read as a question."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, _ = with_a_kept_question(browser, monkeypatch)
        named = import_review_cases.raw_post(page_post(page, "keep"), added=[(name, "k1")])
        answers = []
        named_post = kept_row_statements(
            browser, lambda: answers.append(send(browser, draft_id, named))
        )

    assert [answer.status_code for answer in answers] == [303]
    assert not any("never signed" in statement for statement in named_post)


@pytest.mark.parametrize(
    "value",
    ["kx", "k", "k-1", "k1_0", "k" + chr(0xFF11), "x1", "k1e3", "k01", "k1 ", " k1"],
)
def test_a_value_no_page_writes_under_a_good_signature_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Only a list signed with the page's key offers one of these."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        before = every_row(browser)
        answer = send(browser, draft_id, forged_offering(browser, draft_id, page, question, value))
        after = every_row(browser)

    assert answer.status_code == 303
    assert before == after


@pytest.mark.parametrize("value", ["k99999999", "k" + "9" * 5_000])
def test_a_row_written_as_a_page_writes_one_with_no_row_is_said(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        before = every_row(browser)
        answer = send(browser, draft_id, forged_offering(browser, draft_id, page, question, value))
        after = every_row(browser)

    assert answer.status_code == 422
    assert page_text(answer.text).count(NOT_CARRIED) == 1
    assert before == after


def forged_offering(
    browser: TestClient, draft_id: str, page: str, question: str, value: str
) -> list[tuple[str, str]]:
    """The page's post ticking this value on this question, under a list signed to offer it."""
    fields = page_post(page, "keep")
    found = unpacked(dict(fields)["asked"])
    asks = [(name, found["lists"][index]) for name, index in found["asks"]]
    asks = [(name, [*values, value] if name == question else values) for name, values in asks]
    return signed_again(
        browser, draft_id, ticks_of(fields, question, [value]), screenshot_page.asks_text(asks)
    )


def packed(body: bytes) -> str:
    return "z1." + base64.urlsafe_b64encode(zlib.compress(body)).decode().rstrip("=")


@pytest.mark.parametrize(
    "asked",
    [
        "z1.AAAA",
        "z9.AAAA",
        "z1.\u65e5",
        "",
        packed(b"not json"),
        packed(b"[1,2]"),
        packed(b'{"lists":[],"asks":[["answer:due:x",3]]}'),
        packed(b'{"lists":[5],"asks":[["answer:due:x",0]]}'),
        '[["answer:due:x"]]',
        "[[1,5]]",
        "{}",
    ],
    ids=[
        "not zlib",
        "another shape",
        "not base64",
        "empty",
        "not json inside",
        "no lists",
        "no such list",
        "a list that isn't one",
        "an old list of one",
        "an old list of a number",
        "neither",
    ],
)
def test_signed_garbage_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        before = every_row(browser)
        answer = send(
            browser, draft_id, signed_again(browser, draft_id, page_post(page, "keep"), asked)
        )
        after = every_row(browser)

    assert answer.status_code == 303
    assert before == after


# ------------------------------------------------------------------ the signed list's ceiling

INVALID: Final = {
    "keep": imports.PRESS_SAID["keep_invalid"],
    "later": imports.PRESS_SAID["later_invalid"],
    "save": imports.PRESS_SAID["save_invalid"],
}
"""What each press says of a post that doesn't match its page, which isn't what a list past the
ceiling is told."""
DEEP: Final = "[" * 200_000
"""Nesting past what the JSON parser can read, as a name, a value or a whole list."""


def times_parsed(monkeypatch: pytest.MonkeyPatch, body: bytes) -> list[bytes]:
    """Each time the JSON parser is handed these bytes, from here on."""
    seen: list[bytes] = []
    real = json.loads

    def noted(text: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401  (passed on as it is)
        if isinstance(text, bytes) and text == body:
            seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", noted)
    return seen


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_list_at_the_ceiling_is_read_and_one_byte_past_it_is_not(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """The ceiling set around this page's own list, through a real press. One byte past it the list
    is never parsed, the press says the review is too large and nothing else of it, the record is
    as it was, and the typing is gone. At it, the press answers as it would, with the typing in its
    box."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        ticks = units_on(page)[1:2] if press == "save" else []
        posted = page_post(page, press, typed={box: TYPED}, tick=ticks)
        body = unpacked_bytes(dict(posted)["asked"])
        parsed = times_parsed(monkeypatch, body)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", len(body) - 1)
        before = every_row(browser)
        past = send(browser, draft_id, posted)
        after = every_row(browser)
        parsed_past_it = len(parsed)
        told = followed(browser, past)
        progress = on_record(browser, draft_id).progress
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", len(body))
        at = send(browser, draft_id, posted)
        shown = followed(browser, at)

    assert past.status_code == 303
    assert parsed_past_it == 0
    assert before == after
    assert TOO_LARGE in page_text(told)
    assert INVALID[press] not in page_text(told)
    assert in_its_box(told, box) != TYPED
    assert TYPED not in progress
    assert at.status_code == ANSWERS[press]
    assert parsed
    assert in_its_box(shown, box) == TYPED


def test_a_page_past_the_ceiling_is_refused_each_time_it_s_pressed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ceiling below a page's own list: the page each press comes back to writes the same list,
    so the next press is refused too, with the same line and the record as it was."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        before = every_row(browser)
        statuses = []
        for _ in range(3):
            answer = send(browser, draft_id, page_post(page, "keep"))
            statuses.append(answer.status_code)
            page = followed(browser, answer)
        after = every_row(browser)

    assert statuses == [303, 303, 303]
    assert before == after
    assert TOO_LARGE in page_text(page)


def an_outcome(page: str, element: str) -> str:
    """What the page's outcome element of this id says, empty when the page has none."""
    found = re.search(rf'<div[^>]* id="{element}"[^>]*>(.*?)</div>', page, re.DOTALL)
    return "" if found is None else html.unescape(re.sub(r"<[^>]+>", " ", found[1]))


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_list_past_the_ceiling_is_said_as_a_problem(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """The line shows in the page's problem element, and not in its panel of what was done or in its
    note."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        ticks = units_on(page)[1:2] if press == "save" else []
        posted = page_post(page, press, tick=ticks)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        shown = followed(browser, send(browser, draft_id, posted))

    assert 'class="problem" role="status" id="said"' in shown
    assert TOO_LARGE in an_outcome(shown, "said")
    assert TOO_LARGE not in an_outcome(shown, "done")
    assert TOO_LARGE not in an_outcome(shown, "told")


@pytest.mark.parametrize("press", ["keep", "later"])
def test_a_press_that_isnt_a_save_gets_no_saved_result_past_the_ceiling(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """Keep or Later from the page a Save was pressed from, with every read answered: its id has
    that Save's receipt, which this press doesn't look for. It says the review is too large, and no
    counts."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        saved = page_post(page, "save", tick=units_on(page)[:1])
        first = send(browser, draft_id, saved)
        posted = page_post(page, press)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        before = every_row(browser)
        answer = send(browser, draft_id, posted)
        after = every_row(browser)
        said = page_text(followed(browser, answer))

    assert first.status_code == 200
    assert dict(posted)["acceptance"] == dict(saved)["acceptance"]
    assert answer.status_code == 303
    assert TOO_LARGE in said
    assert "Saved:" not in said
    assert before == after


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_list_of_the_older_form_doesn_t_meet_the_ceiling(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """The ceiling counts what a compact list unpacks to, and an older list isn't packed, so its
    press answers as it would with the list longer than the ceiling. The page that press comes back
    to writes the compact list, and the next press from it is refused."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        older = written_as_the_older_form(browser, draft_id, page)
        ticks = units_on(older)[1:2] if press == "save" else []
        posted = page_post(older, press, tick=ticks)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        first = send(browser, draft_id, posted)
        returned = followed(browser, first)
        from_it = page_post(returned, "keep")
        again = send(browser, draft_id, from_it)
        told = followed(browser, again)

    assert dict(posted)["asked"].startswith("[")
    assert len(dict(posted)["asked"]) > 100
    assert first.status_code == ANSWERS[press]
    assert TOO_LARGE not in page_text(returned)
    assert dict(from_it)["asked"].startswith("z1.")
    assert again.status_code == 303
    assert TOO_LARGE in page_text(told)


def test_a_list_past_the_ceiling_is_a_kind_of_refused_post() -> None:
    """The class alone: what a press does with one is in the tests above."""
    assert issubclass(screenshot_page.ListTooLarge, screenshot_page.PostRefused)


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_list_that_can_t_be_read_keeps_the_words_it_had(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """The sentence is for a list past the ceiling alone, not for garbage under a good signature."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        ticks = units_on(page)[1:2] if press == "save" else []
        fields = page_post(page, press, tick=ticks)
        answer = send(browser, draft_id, signed_again(browser, draft_id, fields, "z1.AAAA"))
        said = page_text(followed(browser, answer))

    assert answer.status_code == 303
    assert INVALID[press] in said
    assert TOO_LARGE not in said


@pytest.mark.parametrize("typed", [False, True], ids=["no typing", "with typing"])
def test_a_save_that_committed_resent_past_the_ceiling_shows_its_saved_result(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, typed: bool
) -> None:
    """On a review left open. Its receipt's result comes first and stands, and the read of its post
    that comes after the receipt treats this as a post it can't show; that this attempt's list was
    too large is said once, beneath that result."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title", 1)
        typing = {box: TYPED} if typed else {}
        page = opened_for_typing(browser, draft_id, page, typing)
        posted = import_review_cases.reviewed(
            browser, draft_id, page_post(page, "save", tick=units_on(page)[:1], typed=typing)
        )
        first = send(browser, draft_id, posted)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        before = every_row(browser)
        again = send(browser, draft_id, posted)
        after = every_row(browser)
        shown = followed(browser, again)

    said = page_text(shown)
    assert first.status_code == 200
    assert "Saved: 1 new assignment." in said
    assert said.count(TOO_LARGE) == 1
    assert said.index("Saved: 1 new assignment.") < said.index(TOO_LARGE)
    assert INVALID["save"] not in said
    assert imports.COUNTS_UNSHOWN not in said
    assert imports.REVIEW_NOT_SHOWN not in said
    assert before == after
    assert not typed or TYPED in html.unescape(shown)


def test_a_save_that_closed_its_review_resent_past_the_ceiling_shows_its_saved_result(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        posted = page_post(page, "save", tick=units_on(page))
        first = send(browser, draft_id, posted)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        before = every_row(browser)
        again = send(browser, draft_id, posted)
        after = every_row(browser)
        said = page_text(followed(browser, again))

    assert first.status_code == 200
    assert "Saved: 3 new assignments." in said
    assert TOO_LARGE not in said
    assert INVALID["save"] not in said
    assert before == after


def test_an_acceptance_recorded_for_another_review_gets_this_review_s_own_answer(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A receipt counts for the review it was recorded on: past the ceiling here, it's this review
    that is too large, and the other review's counts aren't said."""
    with here(open_settings(tmp_path)) as browser:
        earlier, page = a_small_page(browser, monkeypatch)
        posted = page_post(page, "save", tick=units_on(page)[:1])
        assert send(browser, earlier, posted).status_code == 200
        acceptance = dict(posted)["acceptance"]
        draft_id, page = read_review(browser, monkeypatch, (images(2)[1], plain(1, 3)))
        fields = import_review_cases.raw_post(
            page_post(page, "save", tick=units_on(page)[:1]), {"acceptance": acceptance}
        )
        signed = signed_again(browser, draft_id, fields, dict(fields)["asked"])
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        before = every_row(browser)
        answer = send(browser, draft_id, signed)
        after = every_row(browser)
        said = page_text(followed(browser, answer))

    assert answer.status_code == 303
    assert TOO_LARGE in said
    assert "Saved:" not in said
    assert before == after


def test_a_save_on_a_review_closed_as_its_list_is_refused_says_it_closed(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review reads open when its list is refused, and has closed by the time the press looks
    again: that the review is too large, then that it has closed, with the typing to copy."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        posted = page_post(page, "save", typed={box: TYPED}, tick=units_on(page)[1:2])
        drafts = state_of(browser).import_drafts
        real = drafts.snapshot
        reads = 0

        def closing_before_its_second_read(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            nonlocal reads
            reads += 1
            if reads == 2:
                fresh = sqlite3.connect(state_of(browser).settings.database_path)
                try:
                    fresh.execute(
                        "UPDATE import_drafts SET closed_at = ? WHERE draft_id = ?",
                        ("2026-10-05T12:00:00+00:00", draft_id),
                    )
                    fresh.commit()
                finally:
                    fresh.close()
            return real(*args, **kwargs)

        monkeypatch.setattr(drafts, "snapshot", closing_before_its_second_read)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 100)
        answer = send(browser, draft_id, posted)

    said = page_text(answer.text)
    assert answer.status_code == 409
    assert said.count(TOO_LARGE) == 1
    assert said.index(TOO_LARGE) < said.index(imports.SAID["closed"])
    assert TYPED in html.unescape(answer.text)


@pytest.mark.parametrize(
    "make", [an_offer_s_post, a_found_row_s_post], ids=["an offer", "a found row"]
)
def test_an_offer_or_a_found_row_doesn_t_meet_the_ceiling(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    make: Callable[[TestClient, pytest.MonkeyPatch], tuple[str, Fields]],
) -> None:
    """Neither holds a signed list, so with the ceiling below any list it's kept as ever. Given a
    list anyway, it's a post whose fields aren't all signed, and says so."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, fields = make(browser, monkeypatch)
        monkeypatch.setattr(screenshot_page, "ASKS_MOST_BYTES", 1)
        given_a_list = import_review_cases.raw_post(
            fields, added=[("asked", screenshot_page.asks_text([("answer:kind:x", ["a"])]))]
        )
        refused = send(browser, draft_id, given_a_list)
        refused_said = page_text(followed(browser, refused))
        kept = send(browser, draft_id, fields)

    assert refused.status_code == 303
    assert INVALID["keep"] in refused_said
    assert TOO_LARGE not in refused_said
    assert kept.status_code == 200
    assert TOO_LARGE not in page_text(kept.text)


def test_a_list_a_few_bytes_long_at_the_ceiling_is_exactly_that_long() -> None:
    """The long string that takes a list to the ceiling at full size, held at a small size."""
    asked = screenshot_page.asks_text([("answer:kind:x", ["HOMEWORK", "TASK"])])
    made = a_list_of_exactly(asked, 5_000_000)
    assert len(unpacked_bytes(made)) == 5_000_000
    assert screenshot_page.asks_read(made)[0]["answer:kind:x"] == frozenset({"HOMEWORK", "TASK"})


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_list_its_page_didnt_sign_is_never_unpacked(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """No check, a wrong check, a short check, or the page's own check over another list."""
    unpacking = 0

    def no_unpacking(*_: object) -> None:
        nonlocal unpacking
        unpacking += 1
        raise AssertionError

    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        ticks = units_on(page)[1:2] if press == "save" else []
        posted = page_post(page, press, tick=ticks)
        another = list_of_stream(zlib.compress(b" " * (1024 * 1024)))
        posts = [
            import_review_cases.raw_post(posted, removed=["check"]),
            import_review_cases.raw_post(posted, {"check": "0" * 64}),
            import_review_cases.raw_post(posted, {"check": "0"}),
            import_review_cases.raw_post(posted, {"asked": another}),
        ]
        before = every_row(browser)
        monkeypatch.setattr(zlib, "decompressobj", no_unpacking)
        answers = [send(browser, draft_id, post).status_code for post in posts]
        after = every_row(browser)

    assert answers == [303, 303, 303, 303]
    assert unpacking == 0
    assert before == after


def test_a_signed_list_is_unpacked_through_the_ceiling(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What keeps the test above honest: a press its page signed does reach the unpacking."""
    unpacking = 0
    real = zlib.decompressobj

    def counted() -> Any:  # noqa: ANN401  (zlib's own object, passed on as it is)
        nonlocal unpacking
        unpacking += 1
        return real()

    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        monkeypatch.setattr(zlib, "decompressobj", counted)
        answer = send(browser, draft_id, page_post(page, "keep"))

    assert answer.status_code == 200
    assert unpacking >= 1


STREAM_CHANGES: Final[dict[str, Callable[[bytes], bytes]]] = {
    "cut in its body": lambda stream: stream[: len(stream) // 2],
    "its last checksum byte gone": lambda stream: stream[:-1],
    "its checksum gone": lambda stream: stream[:-4],
    "its checksum wrong": lambda stream: stream[:-1] + bytes([stream[-1] ^ 1]),
    "a trailing byte": lambda stream: stream + b"\0",
    "a second stream after it": lambda stream: stream + zlib.compress(b"[]"),
    "empty": lambda _: b"",
}
"""A real list's stream, changed in ways no page writes: whole bodies among them, so what refuses
each is the stream's own state and not the JSON it holds."""


@pytest.mark.parametrize("change", STREAM_CHANGES)
def test_a_list_whose_stream_isnt_whole_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        fields = page_post(page, "keep")
        asked = list_of_stream(STREAM_CHANGES[change](stream_of(dict(fields)["asked"])))
        before = every_row(browser)
        answer = send(browser, draft_id, signed_again(browser, draft_id, fields, asked))
        after = every_row(browser)

    assert answer.status_code == 303
    assert before == after


TOO_DEEP_LISTS: Final = {
    "lists": packed(DEEP.encode()),
    "objects": packed(b'{"a":' * 200_000),
    "inside its lists": packed(b'{"lists":[' + DEEP.encode()),
    "lists, of the older form": DEEP,
    "inside an entry, of the older form": json.dumps([["correct:x", DEEP]]),
}
"""Signed lists nested past what the JSON parser can read."""


@pytest.mark.parametrize("press", THE_PRESSES)
@pytest.mark.parametrize("deep", TOO_DEEP_LISTS)
def test_a_list_nested_too_deep_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, deep: str, press: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        ticks = units_on(page)[1:2] if press == "save" else []
        fields = page_post(page, press, tick=ticks)
        before = every_row(browser)
        answer = send(
            browser, draft_id, signed_again(browser, draft_id, fields, TOO_DEEP_LISTS[deep])
        )
        after = every_row(browser)
        said = page_text(followed(browser, answer))

    assert answer.status_code == 303
    assert before == after
    assert INVALID[press] in said
    assert TOO_LARGE not in said


@pytest.mark.parametrize(
    "asked",
    [
        *(
            list_of_stream(change(zlib.compress(b'{"lists":[],"asks":[]}')))
            for change in STREAM_CHANGES.values()
        ),
        *TOO_DEEP_LISTS.values(),
    ],
    ids=[*STREAM_CHANGES, *TOO_DEEP_LISTS],
)
def test_reading_a_post_refuses_a_list_no_page_writes(asked: str) -> None:
    """Read directly, since in a press the lookup before it refuses these first."""
    items = [*signed_by(PAGE_KEY, asked), ("press", "keep")]
    with pytest.raises(screenshot_page.PostRefused):
        screenshot_posts.read_review(items, PAGE_KEY, cast(ReviewState, None), {})


def test_reading_a_post_its_page_didnt_sign_never_unpacks_its_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read directly, since in a press the lookup before it refuses the post first."""
    unpacking = 0

    def no_unpacking(*_: object) -> None:
        nonlocal unpacking
        unpacking += 1
        raise AssertionError

    monkeypatch.setattr(zlib, "decompressobj", no_unpacking)
    asked = list_of_stream(zlib.compress(b'{"lists":[],"asks":[]}'))
    items = [(n, "0" * 64 if n == "check" else v) for n, v in signed_by(PAGE_KEY, asked)]
    with pytest.raises(screenshot_page.PostRefused):
        screenshot_posts.read_review(
            [*items, ("press", "keep")], PAGE_KEY, cast(ReviewState, None), {}
        )

    assert unpacking == 0


def a_post_asking_too_deep(
    browser: TestClient, draft_id: str, page: str, question: str, form: str
) -> list[tuple[str, str]]:
    """This page's post, signed with the review's key, with one thing nested past what the JSON
    parser can read beside a list that reads."""
    fields = page_post(page, "keep")
    if form == "defaults":
        changed = import_review_cases.raw_post(fields, {"defaults": DEEP})
        return signed_again(browser, draft_id, changed, dict(changed)["asked"])
    if form == "an instruction option of an older list":
        older = page_post(written_as_the_older_form(browser, draft_id, page), "keep")
        asks = [
            (name, json.dumps([*json.loads(values), DEEP]) if name == question else values)
            for name, values in json.loads(dict(older)["asked"])
        ]
        return signed_again(browser, draft_id, ticks_of(older, question, [DEEP]), json.dumps(asks))
    found = unpacked(dict(fields)["asked"])
    asks_now: list[tuple[str, Sequence[str]]] = [
        (name, found["lists"][index]) for name, index in found["asks"]
    ]
    if form == "a confirm question's subject":
        name = f"answer:confirm:{DEEP}"
        asked = screenshot_page.asks_text([*asks_now, (name, ["as_read"])])
        added = import_review_cases.raw_post(fields, added=[(name, "as_read")])
        return signed_again(browser, draft_id, added, asked)
    if form == "a box's name":
        name = f"correct:{DEEP}"
        asked = screenshot_page.asks_text([*asks_now, (name, [])])
        added = import_review_cases.raw_post(fields, added=[(name, "typed words")])
        return signed_again(browser, draft_id, added, asked)
    name = fields_of(page, "answer:destination:")[0]
    with_it = [(n, [*values, DEEP] if n == name else values) for n, values in asks_now]
    return signed_again(
        browser, draft_id, ticks_of(fields, name, [DEEP]), screenshot_page.asks_text(with_it)
    )


@pytest.mark.parametrize(
    "form",
    [
        "defaults",
        "a confirm question's subject",
        "a box's name",
        "a destination option",
        "an instruction option of an older list",
    ],
)
def test_a_form_nested_too_deep_beside_a_list_that_reads_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """Each under a good signature, which only someone holding the page's key can send."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        posted = a_post_asking_too_deep(browser, draft_id, page, question, form)
        before = every_row(browser)
        answer = send(browser, draft_id, posted)
        after = every_row(browser)
        said = page_text(followed(browser, answer))

    assert answer.status_code == 303
    assert before == after
    assert INVALID["keep"] in said
    assert TOO_LARGE not in said


@pytest.mark.parametrize(
    "asked",
    [
        packed(b"5"),
        packed(b"null"),
        packed(b'"text"'),
        packed(b'{"lists":null,"asks":[]}'),
        packed(b'{"lists":[],"asks":5}'),
        packed(b'{"lists":[[]],"asks":[5]}'),
        packed(b'{"lists":[[]],"asks":[["a","b"]]}'),
        "[null]",
        "[5]",
        '["ab"]',
        '[["a",null]]',
        '[[1,"5"]]',
        '[["a","[[]]"]]',
    ],
)
def test_a_list_no_page_writes_raises_only_what_reading_a_post_refuses(asked: str) -> None:
    with pytest.raises((ValueError, TypeError, KeyError, IndexError)):
        screenshot_page.asks_read(asked)


# ---------------------------------------------------------- values and names no page writes


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_digest_posted_as_a_value_is_refused_beside_none_apply_too(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """The signed list holds a new word's digest, and no page posts one: alone or beside "None of
    these apply", it's a value no page writes."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        new = next(value for value, _ in worded_options(page, question) if value.startswith('"'))
        digest = screenshot_page.signed_option(question, new)
        posted = page_post(page, press)
        before = every_row(browser)
        answers = [
            send(browser, draft_id, ticks_of(posted, question, ticks)).status_code
            for ticks in ([digest], [digest, ""])
        ]
        after = every_row(browser)

    assert answers == [303, 303]
    assert before == after


@pytest.mark.parametrize("prefix", ["correct:", "refused:"])
@pytest.mark.parametrize("placed", ["before the typing", "after the typing"])
@pytest.mark.parametrize(
    ("way", "press", "status"),
    [("closed", "save", 200), ("busy", "keep", 503), ("absent", "save", 404)],
)
def test_a_field_too_deep_to_name_a_correction_is_passed_over(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    way: str,
    press: str,
    status: int,
    placed: str,
    prefix: str,
) -> None:
    """The pages that give typing back read it from the post alone, before anything has checked it:
    a name that can't name a correction is passed over wherever it is in the post, and the typing
    beside it comes back."""

    def busy(*_: object, **__: object) -> None:
        raise StoreBusy

    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_small_page(browser, monkeypatch)
        box = box_named(page, "title")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        typed = page_post(page, press, typed={box: TYPED})
        deep = (f"{prefix}{DEEP}", "other words")
        after_it = import_review_cases.raw_post(typed, added=[deep])
        fields = (
            import_review_cases.RawPost([deep, *typed])
            if placed == "before the typing"
            else after_it
        )
        assert sorted(fields) == sorted([*typed, deep])
        assert (box, TYPED) in fields
        drafts = state_of(browser).import_drafts
        target = draft_id
        if way == "closed":
            drafts._connection.execute(
                "UPDATE import_drafts SET closed_at = ? WHERE draft_id = ?",
                ("2026-10-05T12:00:00+00:00", draft_id),
            )
            drafts._connection.commit()
        elif way == "busy":
            monkeypatch.setattr(drafts, "snapshot", busy)
        else:
            target = "a" * 32
        answer = send(browser, target, fields)

    assert answer.status_code == status
    assert TYPED in html.unescape(answer.text)
    assert "other words" not in html.unescape(answer.text)


# ------------------------------------------------------------------ one question's rows and words


def test_a_row_of_another_assignment_is_no_row_of_this_question(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list signed to offer it, which only someone holding the page's key can send. The other
    question is ticked too, so that assignment's rows are read: the row still isn't among this
    question's, so the press is refused whole."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, _ = with_a_kept_question(browser, monkeypatch, cards=2)
        first, second = fields_of(page, "answer:instructions:")
        theirs = next(value for value, _ in worded_options(page, second) if value.startswith("k"))
        posted = import_review_cases.raw_post(
            forged_offering(browser, draft_id, page, first, theirs), added=[(second, theirs)]
        )
        before = every_row(browser)
        answer = send(browser, draft_id, posted)
        after = every_row(browser)

    assert answer.status_code == 422
    assert page_text(answer.text).count(NOT_CARRIED) == 1
    assert before == after


def test_an_older_page_s_words_map_to_each_question_s_own_rows(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same words kept on two assignments are two rows: a conflict on each question comes back
    ticked on that question's own."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, _ = with_a_kept_question(browser, monkeypatch, cards=2)
        first, second = fields_of(page, "answer:instructions:")
        older = written_as_the_older_form(browser, draft_id, page)
        posted = ticks_of(page_post(older, "keep"), first, [to_wire("Kept words 1."), ""])
        posted = ticks_of(posted, second, [to_wire("Kept words 0."), ""])
        answer = send(browser, draft_id, posted)

    def ticked_words(question: str) -> list[str]:
        ticked = dict(options_of(answer.text, question))
        return [words for value, words in worded_options(answer.text, question) if ticked[value]]

    assert answer.status_code == 422
    assert NOT_CARRIED not in page_text(answer.text)
    assert ticked_words(first) == ["Kept words 1.", "None of these apply"]
    assert ticked_words(second) == ["Kept words 0.", "None of these apply"]


def test_a_row_gone_gives_back_typing_with_no_box_on_the_page_it_comes_back_to(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another tab saved the card it typed on, so its box isn't on the page the press comes back to:
    the typing comes back to copy."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_page_with_groups_left(browser, monkeypatch)
        unit = units_on(page)[0]
        box = "correct:" + json.dumps([unit, "title"], separators=(",", ":"))
        question = next(
            name for name in fields_of(page, "answer:instructions:") if unit not in name
        )
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        mine = opened_for_typing(browser, draft_id, page, {box: TYPED})
        posted = ticks_of(page_post(mine, "keep", typed={box: TYPED}), question, rows)
        # Another tab answers that group's own question with its kept rows and saves it, in one
        # press, as the family does.
        own = next(name for name in fields_of(page, "answer:instructions:") if unit in name)
        own_rows = [value for value, _ in options_of(page, own) if value.startswith("k")]
        answered = ticks_of(page_post(page, "save", tick=[unit]), own, own_rows)
        saved = send(browser, draft_id, answered)
        delete_row(browser, rows[0])
        answer = send(browser, draft_id, posted)
        shown = in_its_box(answer.text, box)

    assert saved.status_code == 200
    assert answer.status_code == 422
    assert shown is None
    assert TYPED in html.unescape(answer.text)


# ------------------------------------------------------------------ a page of the older form


def opened_as_the_older_form(
    browser: TestClient, draft_id: str, page: str, field: str
) -> tuple[str, str, str]:
    """The card of the first box of this field opened by its "Correct what was read" press, then
    that page written in the older form: the review's id, the page and the box's field."""
    box = box_named(page, field)
    cards = closed_cards(import_review_cases.review_form(page), {box: TYPED}, ())
    opened = open_cards(browser, draft_id, page, cards)
    return draft_id, written_as_the_older_form(browser, draft_id, opened), field


def older_page_opened_at_its_box(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, kind: str
) -> tuple[str, str, str]:
    """A page of this class in the older form, the card of the box to type in opened first: its
    review's id, the page and the box's field."""
    if kind == "small":
        draft_id, page = new_rows(browser, monkeypatch, 1, 9, plain)
        return opened_as_the_older_form(browser, draft_id, page, "title")
    if kind == "90 plain":
        draft_id, page = new_rows(browser, monkeypatch, 10, 9, plain)
        return opened_as_the_older_form(browser, draft_id, page, "title")
    words: dict[str, Callable[[str, int], str]] = {
        "a kept question": lambda _, k: f"Short kept words {k}.",
        "2 kept of 40,000": lambda _, k: f"{k} " + "\u00e9" * 39_990,
        "1 kept of 200,000 CJK": lambda _, k: f"{k} " + "\u65e5" * 200_000,
    }
    draft_id, page, _ = with_a_kept_question(
        browser,
        monkeypatch,
        more=1 if kind == "1 kept of 200,000 CJK" else 2,
        words=words[kind],
        again=read_again_unsure,
    )
    return opened_as_the_older_form(browser, draft_id, page, "instruction")


@pytest.mark.parametrize("press", THE_PRESSES)
@pytest.mark.parametrize(
    ("kind", "most_fields", "largest_from", "largest_to"),
    [
        ("small", 1_000, 1, PARSERS_FIELD_BYTES),
        ("a kept question", 1_000, 1, PARSERS_FIELD_BYTES),
        ("90 plain", MOST_FIELDS, 1, PARSERS_FIELD_BYTES),
        ("2 kept of 40,000", 1_000, PARSERS_FIELD_BYTES, MOST_IN_A_FIELD),
        ("1 kept of 200,000 CJK", 1_000, PARSERS_FIELD_BYTES, MOST_IN_A_FIELD),
    ],
)
def test_a_page_made_before_the_compact_list(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    press: str,
    kind: str,
    most_fields: int,
    largest_from: int,
    largest_to: int,
) -> None:
    """An older page open across the upgrade: its press answers as a new page's does, what's stored
    holds the words it was shown, its typing survives, and the page it comes back with is the
    compact form and can be pressed."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, box_field = older_page_opened_at_its_box(browser, monkeypatch, kind)
        box = box_named(page, box_field)
        fields = every_choice(page, press, {box: TYPED})
        assert (box, TYPED) in fields
        words = kept_words_on_record(browser)
        # A Save from this page, its card open, is one the page does not offer: sent as a raw POST.
        answer = send(browser, draft_id, unoffered(fields) if press == "save" else fields)
        shown = followed(browser, answer)
        record = on_record(browser, draft_id)
        stored = instructions_answered(browser, draft_id)
        typed_kept = TYPED in kept_words_on_record(browser).values()
        again = (
            send(browser, draft_id, every_choice(shown, "keep")) if has_review_form(shown) else None
        )

    largest = largest_a_page_makes(fields)[0]
    assert len(fields) <= most_fields
    assert kind != "90 plain" or len(fields) > PARSERS_FIELDS
    assert largest_from < largest <= largest_to
    assert answer.status_code == ANSWERS[press], page_text(shown)[:300]
    if has_review_form(shown):
        assert in_its_box(shown, box) == TYPED
        assert dict(page_post(shown, "keep"))["asked"].startswith("z1.")
        assert again is not None
        assert again.status_code == 200
    else:
        assert typed_kept
    if press == "later":
        assert TYPED in record.progress
    if box_field == "instruction" and press != "save":
        assert set(words.values()) <= set(stored[-1])


@pytest.mark.parametrize("press", THE_PRESSES)
def test_an_older_page_s_conflict_comes_back_as_rows(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """Its kept words, posted beside "None of these apply", come back ticked on the rows the
    returned page offers, and the press from that page takes them."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        older = written_as_the_older_form(browser, draft_id, page)
        words = [value for value, _ in options_of(older, question) if value.startswith('"')]
        posted = page_post(older, press, tick=units_on(older))
        fields = ticks_of(posted, question, [*words, ""])
        answer = send(browser, draft_id, fields)
        shown = dict(options_of(answer.text, question))
        again = send(
            browser,
            draft_id,
            ticks_of(page_post(answer.text, "keep"), question, [*rows]),
        )

    assert answer.status_code == 422
    assert all(shown[row] for row in rows)
    assert shown[""]
    assert NOT_CARRIED not in page_text(answer.text)
    assert again.status_code == 200


def test_an_older_page_s_new_words_are_refused_when_tampered_with(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        older = written_as_the_older_form(browser, draft_id, page)
        fields = ticks_of(page_post(older, "keep"), question, ['"Words it never offered."'])
        answer = send(browser, draft_id, fields)

    assert answer.status_code == 303


@pytest.mark.parametrize("value", ["not json", "5", "[]", "k1"])
def test_an_older_list_offering_what_no_page_wrote_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        older = written_as_the_older_form(browser, draft_id, page)
        fields = page_post(older, "keep")
        asks = json.loads(dict(fields)["asked"])
        asked = json.dumps(
            [
                (name, json.dumps([*json.loads(values), value]) if name == question else values)
                for name, values in asks
            ]
        )
        answer = send(
            browser,
            draft_id,
            signed_again(browser, draft_id, ticks_of(fields, question, [value]), asked),
        )

    assert answer.status_code == 303


# ------------------------------------------------------------------ pages rebuilt from a post


def a_kept_conflict(fields: Fields, question: str, row: str) -> list[tuple[str, str]]:
    return ticks_of(fields, question, [row, ""])


@pytest.mark.parametrize("press", THE_PRESSES)
def test_a_conflict_comes_back_as_it_was_posted(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        row = next(value for value, _ in options_of(page, question) if value.startswith("k"))
        answer = send(
            browser,
            draft_id,
            a_kept_conflict(page_post(page, press, tick=units_on(page)), question, row),
        )

    shown = dict(options_of(answer.text, question))
    assert answer.status_code == 422
    assert shown[row]
    assert shown[""]
    assert NOT_CARRIED not in page_text(answer.text)


def a_page_with_groups_left(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> Made:
    """Three cards on saved rows, with their questions all answered, kept rows ticked."""
    draft_id, page, _ = with_a_kept_question(browser, monkeypatch, cards=3)
    for _ in range(3):
        if len(units_on(page)) >= 3:
            break
        page = followed(browser, send(browser, draft_id, every_choice(page, "keep")))
    return draft_id, page


def test_a_resend_behind_its_save_says_its_counts_with_no_form(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plain resend of a Save shows its counts with no form, and says once that the choices its
    post made on groups left open can't be shown; so does one with a kept row unticked, writing
    nothing."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = a_page_with_groups_left(browser, monkeypatch)
        fields = every_choice(page, "save", ticks=units_on(page)[:1])
        first = send(browser, draft_id, fields)
        question = fields_of(first.text, "answer:instructions:")[0]
        row = next(value for value, _ in options_of(first.text, question) if value.startswith("k"))
        again = send(browser, draft_id, fields)
        before = every_row(browser)
        unticked = import_review_cases.raw_post(fields, removed=[(question, row)])
        changed = send(browser, draft_id, unticked)
        after = every_row(browser)

    assert first.status_code == 200
    # Design 249-d5 revision 3, P3: "The returned page carries the posted answers of every unwritten
    # group, ticked or not."
    assert all(ticked for value, ticked in options_of(first.text, question) if value)
    # Design 249-d5 P3: the post's answers about the groups left open were never stored, so a resend
    # of it says those choices can't be shown, once.
    for resent, lost in ((again, 1), (changed, 1)):
        assert resent.status_code == 200
        assert "1 updated." in page_text(resent.text)
        assert imports.OUT_OF_DATE in page_text(resent.text)
        assert 'name="press"' not in resent.text
        assert page_text(resent.text).count(NOT_CARRIED) == lost
    assert before == after


def a_date_asked_beside_a_kept_question(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, str, str, list[tuple[str, str]]]:
    """English on file due 10/8 and read again due 10/9, with 10/8 kept; Math on file and read with
    other words, its kept row ticked; and Art, new, saved. The review's id, the page, the date's
    question, the instruction's question and the Save's post."""
    both = [
        homework_card(footer="Due (10/8/2026)"),
        homework_card(course="Math 8", title="Set 3", y_top=360, y_bottom=430),
    ]
    first, second, _ = images(3)
    earlier, page = read_review(browser, monkeypatch, (first, homework_answer(cards=both)))
    page = her_name_answered(browser, earlier, page)
    assert send(browser, earlier, page_post(page, "save", tick=units_on(page))).status_code == 200
    again = [
        homework_card(footer="Due (10/9/2026)"),
        homework_card(
            course="Math 8", title="Set 3", instruction="Other words.", y_top=360, y_bottom=430
        ),
        homework_card(course="Art 8", title="Sketch", y_top=450, y_bottom=520),
    ]
    draft_id, page = read_review(browser, monkeypatch, (second, homework_answer(cards=again)))
    english, math, art = fields_of(page, "answer:destination:")
    choose = {
        field: next(value for value, _ in options_of(page, field) if "existing" in value)
        for field in (english, math)
    }
    page = followed(browser, send(browser, draft_id, page_post(page, "keep", choose=choose)))
    [date_question] = fields_of(page, "answer:due:")
    [question] = fields_of(page, "answer:instructions:")
    page = followed(
        browser,
        send(browser, draft_id, page_post(page, "keep", choose={date_question: "2026-10-08"})),
    )
    row = next(value for value, _ in options_of(page, question) if value.startswith("k"))
    tick = [art.removeprefix("answer:destination:")]
    posted = page_post(page, "save", tick=tick, choose={question: row})
    assert "Saved: 1 new assignment." in page_text(send(browser, draft_id, posted).text)
    return draft_id, page, date_question, question, posted


def another_review_moves_the_date(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A review of its own, whose real Save settles English on 10/12."""
    third = images(3)[2]
    answer = homework_answer(cards=[homework_card(footer="Due (10/12/2026)")])
    draft_id, page = read_review(browser, monkeypatch, (third, answer))
    first = fields_of(page, "answer:destination:")[0]
    existing = next(value for value, _ in options_of(page, first) if "existing" in value)
    page = followed(
        browser, send(browser, draft_id, page_post(page, "keep", choose={first: existing}))
    )
    [field] = fields_of(page, "answer:due:")
    page = followed(
        browser, send(browser, draft_id, page_post(page, "keep", choose={field: "2026-10-12"}))
    )
    saved = send(browser, draft_id, page_post(page, "save", tick=units_on(page)))
    assert "1 updated." in page_text(saved.text)


def test_an_option_gone_with_kept_rows(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Save resent at another version, its answers on record, its kept row still offered, its
    posted date not among the options: said once, with nothing in the date's place. Drawn before
    the save it repeats, the page is behind that save's own raise: no form, and out of date."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, _, _, _, posted = a_date_asked_beside_a_kept_question(browser, monkeypatch)
        another_review_moves_the_date(browser, monkeypatch)
        answer = send(browser, draft_id, posted)

    said = page_text(answer.text)
    assert answer.status_code == 200
    assert said.count(NOT_CARRIED) == 1
    assert not has_review_form(answer.text)
    assert said.index(NOT_CARRIED) < said.index(imports.OUT_OF_DATE)


def two_kept_questions(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, str, str, str]:
    """Two cards on file read again with other words, the first's question answered with its kept
    row: the review's id, the page, the first question, the other, and the first's Instructions
    box."""
    both = [
        homework_card(),
        homework_card(course="Math 8", title="Set 3", y_top=360, y_bottom=430),
    ]
    first_image, second_image, _ = images(3)
    earlier, page = read_review(browser, monkeypatch, (first_image, homework_answer(cards=both)))
    page = her_name_answered(browser, earlier, page)
    assert send(browser, earlier, page_post(page, "save", tick=units_on(page))).status_code == 200
    again = [
        homework_card(instruction="Complete pages 15 to 16."),
        homework_card(
            course="Math 8", title="Set 3", instruction="Other words.", y_top=360, y_bottom=430
        ),
    ]
    draft_id, page = read_review(browser, monkeypatch, (second_image, homework_answer(cards=again)))
    english, math = fields_of(page, "answer:destination:")
    choose = {
        field: next(value for value, _ in options_of(page, field) if "existing" in value)
        for field in (english, math)
    }
    page = followed(browser, send(browser, draft_id, page_post(page, "keep", choose=choose)))
    card = english.removeprefix("answer:destination:")
    one, two = fields_of(page, "answer:instructions:")
    first, other = (one, two) if card in one else (two, one)
    row = next(value for value, _ in options_of(page, first) if value.startswith("k"))
    page = followed(browser, send(browser, draft_id, page_post(page, "keep", choose={first: row})))
    box = "correct:" + json.dumps([card, "instruction:0"], separators=(",", ":"))
    return draft_id, page, first, other, box


def test_an_answer_cleared_with_its_question_still_asked_says_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conflict on one question, beside a kept answer cleared on another that's still asked: the
    cleared answer comes back blank, and nothing is lost to say."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, first, other, _ = two_kept_questions(browser, monkeypatch)
        row = next(value for value, _ in options_of(page, other) if value.startswith("k"))
        posted = ticks_of(ticks_of(page_post(page, "keep"), first, []), other, [row, ""])
        answer = send(browser, draft_id, posted)

    assert answer.status_code == 422
    assert NOT_CARRIED not in page_text(answer.text)
    assert not any(ticked for _, ticked in options_of(answer.text, first))


def test_an_answer_cleared_beside_typed_words_stays_unanswered_at_its_question(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same, with words typed on the card. Review changes asks the question again, the typed
    words among its choices, so the cleared answer comes back unanswered at that question, and no
    line says a choice can't be shown."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, first, other, box = two_kept_questions(browser, monkeypatch)
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        # Review changes shows what the typing does to the card; the press after it is made there.
        page = send(browser, draft_id, page_post(page, "review", typed={box: TYPED})).text
        row = next(value for value, _ in options_of(page, other) if value.startswith("k"))
        posted = ticks_of(ticks_of(page_post(page, "keep"), first, []), other, [row, ""])
        answer = send(browser, draft_id, posted)

    assert answer.status_code == 422
    assert first in fields_of(answer.text, "answer:instructions:")
    assert not any(ticked for _, ticked in options_of(answer.text, first))
    assert NOT_CARRIED not in page_text(answer.text)
    assert in_its_box(answer.text, box) == TYPED


@pytest.mark.parametrize("behind", [True, False], ids=["behind", "not behind"])
@pytest.mark.parametrize("press", ["keep", "later"])
def test_a_row_that_cant_be_resolved_draws_no_form_only_when_behind(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str, behind: bool
) -> None:
    """A kept row deleted by direct SQL before the press, after ``save_progress`` (a store call
    standing in for another page's Save for later) or not. Behind: no form, the typing to copy and
    the not-carried line. Not behind: the typing in its box and the form signing the post's."""
    with here(open_settings(tmp_path)) as browser:
        draft_id, page, question = with_a_kept_question(browser, monkeypatch)
        box = box_named(page, "instruction")
        page = opened_for_typing(browser, draft_id, page, {box: TYPED})
        rows = [value for value, _ in options_of(page, question) if value.startswith("k")]
        posted = page_post(page, press, typed={box: TYPED}, tick=units_on(page))
        delete_row(browser, rows[0])
        if behind:
            a_tab_saves_a_class(browser, draft_id, json.loads(box.removeprefix("correct:"))[0])
        before = every_row(browser)
        answer = send(browser, draft_id, ticks_of(posted, question, rows))
        after = every_row(browser)

    said = page_text(answer.text)
    assert answer.status_code == 422, said[:300]
    assert said.count(NOT_CARRIED) == 1
    if behind:
        assert 'name="progress_revision"' not in answer.text
        assert 'name="press"' not in answer.text
        assert TYPED in [html.unescape(copy) for copy in copies_on(answer.text)]
        assert imports.OUT_OF_DATE in said
    else:
        assert before == after
        assert in_its_box(answer.text, box) == TYPED
        assert signed_revision(page_post(answer.text, press)) == signed_revision(posted)


CHAINED_CHANGES: Final = {
    "an addition": ("course", "Other Tab Course"),
    "a replacement": ("title", "Other Tab Title"),
}
"""Another page's change to a row in a chain: a class added, or its title replaced."""


def another_page_changes(browser: TestClient, draft_id: str, row: str, change: str) -> None:
    """``save_progress``, a direct store call standing in for another page's Save for later of a
    class added to the row or its title replaced (``CHAINED_CHANGES``)."""
    field, value = CHAINED_CHANGES[change]
    student = state_of(browser).project_state.student_id()
    drafts = state_of(browser).import_drafts
    now = drafts.snapshot(student, draft_id)
    kept = json.loads(now.progress or '{"v":4,"corrected":{},"selected":[]}')
    kept["corrected"].setdefault(row, {})[field] = value
    drafts.save_progress(
        student, draft_id, revision=now.progress_revision, progress=json.dumps(kept)
    )


def held_on(browser: TestClient, draft_id: str, row: str) -> dict[str, str]:
    """Saved progress's corrections on the row, by a connection of its own."""
    fresh = sqlite3.connect(state_of(browser).settings.database_path)
    try:
        found = fresh.execute(
            "SELECT progress FROM import_draft_progress WHERE draft_id = ?", (draft_id,)
        ).fetchone()
    finally:
        fresh.close()
    return {} if found is None else dict(json.loads(found[0])["corrected"].get(row, {}))


def next_post(browser: TestClient, draft_id: str, page: str, press: str) -> Fields:
    """A press's post from this page where it draws a form, else from the review loaded again by
    its "Back to the review" link, with no "No assigned date" tick or instruction answer: the raw
    post it is where the page holds one to leave out."""
    if 'name="progress_revision"' not in page and (
        f'<a href="/parent/imports/{draft_id}">Back to the review</a>' in page
    ):
        page = browser.get(f"/parent/imports/{draft_id}").text
    post = page_post(page, press)
    left_out = sorted(
        {name for name, _ in post if name.startswith(("none:", "answer:instructions:"))}
    )
    return import_review_cases.raw_post(post, removed=left_out) if left_out else post


@pytest.mark.parametrize("change", list(CHAINED_CHANGES))
@pytest.mark.parametrize("when", ["before the first press", "once the first page is drawn"])
@pytest.mark.parametrize("then", ["Save for later", "Keep, then Save for later"])
@pytest.mark.parametrize("press", ["keep", "later"])
def test_another_page_s_change_stands_through_a_chain_from_the_unresolved_row_page(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    press: str,
    then: str,
    when: str,
    change: str,
) -> None:
    """A kept row deleted by direct SQL, then real presses after ``another_page_changes``: refused
    for that row, then Save for later, or Keep then Save for later. The other page's change
    stands."""
    with here(open_settings(tmp_path)) as browser:
        gone = a_row_to_lose_beside_words(browser, monkeypatch)
        row = json.loads(gone.tick.removeprefix("none:"))[0].removeprefix("date:")
        posted = page_post(gone.page, press, choose={gone.tick: "none"})
        delete_row(browser, gone.rows[0])
        if when == "before the first press":
            another_page_changes(browser, gone.draft_id, row, change)
        page = send(browser, gone.draft_id, ticks_of(posted, gone.question, gone.rows)).text
        if when == "once the first page is drawn":
            another_page_changes(browser, gone.draft_id, row, change)
        if then.startswith("Keep"):
            page = send(
                browser, gone.draft_id, next_post(browser, gone.draft_id, page, "keep")
            ).text
        send(browser, gone.draft_id, next_post(browser, gone.draft_id, page, "later"))
        held = held_on(browser, gone.draft_id, row)

    field, value = CHAINED_CHANGES[change]
    assert held.get(field) == value
