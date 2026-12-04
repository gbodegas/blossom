# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""A teacher's note on a homework screenshot read as rows.

A note card has a course and words under a day heading, and no label and no due line. Its
words come from its title, its instruction, or both, since which field the reader uses for a
note is not known. Every card here is made up, as a fake reader would return it.
"""

import dataclasses
import itertools
import json
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from blossom import screenshot_page, screenshot_posts, screenshot_save
from blossom import screenshot_review as review
from blossom.intake import TEACHER_NOTE, Reading
from blossom.reconciliation import SourceChannel
from blossom.routes import inbox
from blossom.school_instructions import InstructionSeen
from blossom.screenshot_review import Piece, SavedRow
from blossom.screenshots import (
    Assembly,
    ScreenshotRow,
    homework_assembly,
    homework_rows,
    note_tag,
)
from blossom.stores.import_drafts import StoredReading
from blossom.teacher_notes import NoteTask, Standing
from tests.support import homework_answer, homework_card, stored_homework

NOW = datetime(2026, 11, 16, 18, 0, tzinfo=UTC)
MONDAY, TUESDAY = "Monday 11/16/2026", "Tuesday 11/17/2026"
PROJECT = "The class project is due today."
STUDY, READY = "Study the vocabulary on page 12.", "Be ready to form sentences with the new words."
FORM = "Bring the signed form by Tuesday."


def note(
    course: str,
    title: str | None = None,
    instruction: str | None = None,
    y_top: int = 200,
    **fields: object,
) -> dict[str, object]:
    """A badge-less card with no due line unless one is given: a teacher's note as the reader
    gives it."""
    shape: dict[str, object] = {"badge": None, "footer": None, "y_bottom": y_top + 80}
    return homework_card(
        course=course, title=title, instruction=instruction, y_top=y_top, **(shape | fields)
    )


def formal(course: str, title: str, y_top: int) -> dict[str, object]:
    """A DUE card with no instruction."""
    return homework_card(
        badge="DUE",
        course=course,
        title=title,
        instruction=None,
        footer=None,
        y_top=y_top,
        y_bottom=y_top + 80,
    )


def shot(*cards: dict[str, object], day: str | None = MONDAY) -> dict[str, object]:
    headings = [] if day is None else [{"text": day, "y": 150, "uncertain": None}]
    return homework_answer(headings=headings, cards=list(cards))


def stored(label: str, *shots: dict[str, object]) -> list[StoredReading]:
    return [stored_homework(f"{label}-{place}", answer) for place, answer in enumerate(shots)]


def assembled(label: str, *shots: dict[str, object]) -> Assembly:
    """The assembly of the screenshots, the same in every order of their images."""
    images = stored(label, *shots)
    found = [homework_assembly(list(order), now=NOW) for order in itertools.permutations(images)]
    assert all(each == found[0] for each in found)
    return found[0]


def only_row(assembly: Assembly) -> ScreenshotRow:
    assert assembly.unread == ()
    [row] = assembly.rows
    return row


def standing(row: ScreenshotRow) -> Standing:
    task = row.reading.teacher_note
    assert task is not None
    return task.standing


# ------------------------------------------------------------------ where the words are


def test_a_note_in_the_title_reads_as_one_dated_homework_row() -> None:
    row = only_row(assembled("title", shot(note("Humanities 8", title=PROJECT))))

    assert (row.reading.course, row.reading.title) == ("Humanities 8", "The class project")
    assert row.reading.due_date == date(2026, 11, 16)
    assert [(c.channel, c.asserted_value, c.seen_in) for c in row.reading.claims] == [
        (SourceChannel.LMS, "2026-11-16", TEACHER_NOTE)
    ]
    assert row.reading.instructions == (
        InstructionSeen(PROJECT, SourceChannel.LMS, None, date(2026, 11, 16)),
    )
    assert standing(row) is Standing.HOMEWORK
    assert row.layer == 0


def test_the_same_words_in_the_instruction_give_the_same_reading_and_key() -> None:
    in_title = only_row(assembled("title", shot(note("Humanities 8", title=PROJECT))))
    in_instruction = only_row(assembled("words", shot(note("Humanities 8", instruction=PROJECT))))

    assert in_instruction.reading == in_title.reading
    assert in_instruction.key == in_title.key


def test_a_note_split_across_both_fields_is_one_task_wherever_its_lines_are() -> None:
    split = only_row(assembled("split", shot(note("Spanish 8", title=STUDY, instruction=READY))))
    in_title = only_row(assembled("title", shot(note("Spanish 8", title=f"{STUDY} {READY}"))))
    in_words = only_row(assembled("words", shot(note("Spanish 8", instruction=f"{STUDY} {READY}"))))

    assert split.reading.title == "Study the vocabulary on page 12"
    assert split.reading.due_date is None
    assert split.reading.claims == ()
    assert standing(split) is Standing.HOMEWORK
    assert in_title.reading == split.reading
    assert in_words.reading == split.reading
    assert in_title.key == in_words.key == split.key


def test_the_same_sentence_in_both_fields_is_one_task() -> None:
    both = only_row(
        assembled("both", shot(note("Humanities 8", title=PROJECT, instruction=PROJECT)))
    )
    title = only_row(assembled("title", shot(note("Humanities 8", title=PROJECT))))

    assert both.reading == title.reading
    assert both.key == title.key


def test_a_title_that_begins_the_instruction_is_kept_once() -> None:
    begun = only_row(
        assembled("begun", shot(note("Spanish 8", title=STUDY, instruction=f"{STUDY} {READY}")))
    )
    split = only_row(assembled("split", shot(note("Spanish 8", title=STUDY, instruction=READY))))

    assert begun.reading == split.reading


@pytest.mark.parametrize(
    ("title", "instruction", "words"),
    [
        ("Study chapter 1", "Study chapter 10.", "Study chapter 1 Study chapter 10."),
        ("Essay", "Essay due Friday.", "Essay due Friday."),
        ("Bring form A", "Bring form AB.", "Bring form A Bring form AB."),
        ("Study chapter 1", "Study chapter 1. Bring a pencil.", "Study chapter 1. Bring a pencil."),
    ],
)
def test_a_title_and_an_instruction_collapse_only_when_one_begins_the_other_at_a_word(
    title: str, instruction: str, words: str
) -> None:
    """A title and an instruction read as one note when one equals or begins the other at a
    word boundary; otherwise both are the note's words, as if read in one field."""
    both = assembled("both", shot(note("Math 8", title=title, instruction=instruction)))
    one = assembled("one", shot(note("Math 8", instruction=words)))

    assert both.unread == one.unread == ()
    assert [row.reading for row in both.rows] == [row.reading for row in one.rows]
    assert [row.key for row in both.rows] == [row.key for row in one.rows]


# ------------------------------------------------------------------ standing


def test_an_unclear_note_and_a_no_homework_note_are_rows_of_their_standing() -> None:
    unclear = only_row(assembled("unclear", shot(note("Math 8", title="Practice set"))))
    none = only_row(
        assembled("none", shot(note("Science 8", instruction="No additional homework assigned.")))
    )

    assert (unclear.reading.title, standing(unclear)) == ("Practice set", Standing.UNCLEAR)
    assert standing(none) is Standing.NOT_ASSIGNMENT
    assert unclear.reading.due_date is None
    assert none.reading.due_date is None


# ------------------------------------------------------------------ cards that stay unread


def test_note_shaped_cards_that_cannot_be_read_as_notes_stay_items() -> None:
    cases = {
        "no_day": shot(note("Humanities 8", title=PROJECT), day=None),
        "incomplete": shot(note("Humanities 8", title=PROJECT, footer="Due (11/18/2026)")),
        "unsure": shot(
            note(
                "Humanities 8",
                title=PROJECT,
                uncertain=[{"field": "badge", "reason": "faint"}],
            )
        ),
        "clipped": shot(note("Humanities 8", title=PROJECT, clipped=True)),
    }
    reasons = {label: assembled(label, answer) for label, answer in cases.items()}

    assert {label: found.rows for label, found in reasons.items()} == dict.fromkeys(cases, ())
    assert {label: [i.reason for i in found.unread] for label, found in reasons.items()} == {
        "no_day": ["no_day"],
        "incomplete": ["incomplete"],
        "unsure": ["incomplete"],
        "clipped": ["clipped"],
    }


SHAPED = [
    pytest.param(None, f"{STUDY}\n11/18/2026 - Wednesday", id="a-day"),
    pytest.param(None, f"{STUDY}\n11/12 Math 8: Homework: Sheet Grade: Missing", id="a-missing"),
    pytest.param(
        None, f"{STUDY}\n11/12 Math 8: Homework:  Grade: Missing", id="a-missing-with-a-blank-title"
    ),
    pytest.param(
        None, f"{STUDY}\n11/12 Math 8: Homework: Grade: Missing", id="a-missing-with-no-title"
    ),
    pytest.param(f"{STUDY}\nMath 8 - Due: Worksheet 3:", None, id="a-card-in-the-title"),
    pytest.param(
        None, f"{STUDY}\nOn Tue, Nov 17, 2026 at 9:14 AM The School wrote:", id="a-mail-date"
    ),
    pytest.param(None, "Assigned: Poster: (Due:TBD)", id="a-card-s-label-in-the-instruction"),
    pytest.param("Assigned: Poster: (Due:TBD)", None, id="a-card-s-label-in-the-title"),
]
"""A note card's title and instruction, a line of one shaped as a day, a Missing line, a card
or a mail program's date line. A Missing line with only spaces for a title is shaped as one too."""


@pytest.mark.parametrize(("title", "instruction"), SHAPED)
def test_a_note_card_with_a_line_shaped_as_structure_is_a_card_that_could_not_be_read(
    title: str | None, instruction: str | None
) -> None:
    found = assembled("shaped", shot(note("Spanish 8", title=title, instruction=instruction)))

    assert found.rows == ()
    assert [item.reason for item in found.unread] == ["card_unreadable"]


def test_the_same_words_on_one_line_are_a_note() -> None:
    words = f"{STUDY} 11/18/2026 - Wednesday"
    row = only_row(assembled("one-line", shot(note("Spanish 8", instruction=words))))

    assert row.reading.teacher_note is not None


# ------------------------------------------------------------------ days and copies


def test_a_weekday_is_read_from_the_earliest_school_day_the_note_is_listed_under() -> None:
    both = assembled(
        "form",
        shot(note("Humanities 8", instruction=FORM)),
        shot(note("Humanities 8", instruction=FORM), day=TUESDAY),
    )
    row = only_row(both)
    images = {image.sha256 for image in stored("form", shot(), shot())}

    assert row.reading.due_date == date(2026, 11, 17)
    assert {place.sha256 for place in row.sources} == images
    task = row.reading.teacher_note
    assert task is not None
    assert task.seen_on == (date(2026, 11, 16), date(2026, 11, 17))


def test_the_same_note_in_the_next_school_week_is_a_row_of_its_own() -> None:
    found = assembled(
        "weeks",
        shot(note("Humanities 8", title=PROJECT), day=TUESDAY),
        shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"),
    )
    tasks = sorted(
        (row.reading.teacher_note for row in found.rows if row.reading.teacher_note is not None),
        key=lambda task: task.first_day,
    )

    assert found.unread == ()
    assert len(found.rows) == 2
    assert [(task.seen_on, task.deadline) for task in tasks] == [
        ((date(2026, 11, 17),), date(2026, 11, 17)),
        ((date(2026, 11, 23),), date(2026, 11, 23)),
    ]


def test_on_its_own_a_weekday_equal_to_the_school_day_offers_both_weeks() -> None:
    row = only_row(assembled("tuesday", shot(note("Humanities 8", instruction=FORM), day=TUESDAY)))

    task = row.reading.teacher_note
    assert task is not None
    assert row.reading.due_date is None
    assert task.choices == (date(2026, 11, 17), date(2026, 11, 24))


def test_two_tasks_in_one_card_are_two_rows_from_that_card() -> None:
    words = "Map project due Wednesday. Timeline poster due Thursday."
    found = assembled("two", shot(note("Social Studies 8", instruction=words)))

    assert found.unread == ()
    assert sorted((row.reading.title, row.reading.due_date) for row in found.rows) == [
        ("Map project", date(2026, 11, 18)),
        ("Timeline poster", date(2026, 11, 19)),
    ]
    assert {row.sources for row in found.rows} == {found.rows[0].sources}
    assert len(found.rows[0].sources) == 1


def test_two_identical_notes_in_one_screenshot_are_two_rows() -> None:
    found = assembled(
        "twice",
        shot(note("Math 8", title="Practice set"), note("Math 8", title="Practice set", y_top=300)),
    )

    assert found.unread == ()
    assert sorted(row.layer for row in found.rows) == [0, 1]
    assert len({row.key for row in found.rows}) == 2


def test_the_same_note_in_overlapping_screenshots_is_one_row() -> None:
    found = assembled(
        "overlap",
        shot(
            formal("Math 8", "Worksheet 3", 200), note("Humanities 8", instruction=FORM, y_top=300)
        ),
        shot(note("Humanities 8", instruction=FORM, y_top=200)),
    )
    notes = [row for row in found.rows if row.reading.teacher_note is not None]

    assert found.unread == ()
    assert len(notes) == 1
    assert len(notes[0].sources) == 2


# ------------------------------------------------------------------ formal rows


FORMAL_KEYS = {
    "b8e727e81ec318af848234c0f5eb1022b16e2648f2bd35d395c3ba58bac6660b",
    "b9975595dd5e3ceda7bb7f57e75f00dbb4428ec7f25d4788f644b33a3cd5a031",
}
"""The keys of the two rows of the default made-up homework list, as literal values."""
WORKSHEET_KEY = "7a1f6033db7528438a4b5f18c9fe5dc06ddf54036bbd52b610b68b2b7fb5f750"
"""The key of Worksheet 3 due Monday 11/16/2026, as a literal value."""


def test_formal_row_keys_are_the_same_with_or_without_a_note_card() -> None:
    plain = shot(formal("Math 8", "Worksheet 3", 200), formal("Science 8", "Lab quiz", 300))
    with_note = shot(
        formal("Math 8", "Worksheet 3", 200),
        note("Humanities 8", title=PROJECT, y_top=250),
        formal("Science 8", "Lab quiz", 300),
    )

    def formal_keys(found: Assembly) -> set[str]:
        return {row.key for row in found.rows if row.reading.teacher_note is None}

    assert formal_keys(assembled("plain", plain)) == formal_keys(assembled("noted", with_note))
    assert len(formal_keys(assembled("plain", plain))) == 2


def test_three_formal_keys_are_the_literal_keys_pinned_here() -> None:
    worksheet = shot(formal("Math 8", "Worksheet 3", 200))

    assert {row.key for row in homework_rows(stored("default", homework_answer()))} == FORMAL_KEYS
    assert [row.key for row in homework_rows(stored("worksheet", worksheet))] == [WORKSHEET_KEY]


# ------------------------------------------------------------------ a note naming its card


ESSAY_DUE = "Short essay Due."
ESSAY_MORE = "Short essay due Wednesday. Write 250 words on your question."


def essay(y_top: int = 200) -> dict[str, object]:
    """Religion 8's "Short essay", assigned on the day it is listed under and due 11/18."""
    return homework_card(
        badge="ASSIGNED",
        course="Religion 8",
        title="Short essay",
        instruction=None,
        footer="Due (11/18/2026)",
        y_top=y_top,
        y_bottom=y_top + 80,
    )


def essay_alone(label: str) -> ScreenshotRow:
    """The essay card's row read with no note, from an image of the same label."""
    return only_row(assembled(label, shot(essay())))


def two_days(*cards: dict[str, object]) -> dict[str, object]:
    """One screenshot with Monday 11/16 at the top and Tuesday 11/17 from y 250 down."""
    headings = [
        {"text": MONDAY, "y": 150, "uncertain": None},
        {"text": TUESDAY, "y": 250, "uncertain": None},
    ]
    return homework_answer(headings=headings, cards=list(cards))


def test_a_note_naming_its_card_under_the_same_day_is_that_card_s_row() -> None:
    faint = [{"field": "title", "reason": "faint"}]
    found = assembled(
        "essay", shot(essay(), note("Religion 8", title=ESSAY_DUE, y_top=300, uncertain=faint))
    )

    row = only_row(found)
    assert row.reading.teacher_note is None
    assert row._replace(joined=()) == essay_alone("essay")
    assert [(source.marks, len(source.places)) for source in row.joined] == [
        (frozenset({"title"}), 1)
    ]


def test_a_note_naming_a_card_of_another_day_stays_a_note_row() -> None:
    cases = {
        "one-shot": [two_days(essay(), note("Religion 8", title=ESSAY_DUE, y_top=300))],
        "two-shots": [shot(essay()), shot(note("Religion 8", title=ESSAY_DUE), day=TUESDAY)],
    }
    for label, shots in cases.items():
        found = assembled(label, *shots)
        formal_rows = [row for row in found.rows if row.reading.teacher_note is None]
        notes = [row for row in found.rows if row.reading.teacher_note is not None]

        assert found.unread == ()
        assert [row.key for row in formal_rows] == [essay_alone(label).key]
        assert formal_rows[0].reading == essay_alone(label).reading
        assert [(row.reading.course, row.reading.title) for row in notes] == [
            ("Religion 8", "Short essay")
        ]
        task = notes[0].reading.teacher_note
        assert task is not None
        assert task.seen_on == (date(2026, 11, 17),)


def test_a_note_that_says_more_is_kept_on_the_card_as_read() -> None:
    """A note that joins its card adds nothing to it as read: its words wait in the card's
    joined notes until the family selects the note, and, holding two sentences, it sets no
    deadline."""
    found = assembled("more", shot(essay(), note("Religion 8", instruction=ESSAY_MORE, y_top=300)))
    alone = essay_alone("more")

    row = only_row(found)
    assert row.reading.teacher_note is None
    assert (row.key, row.sources, row.marks, row.layer) == (
        alone.key,
        alone.sources,
        alone.marks,
        alone.layer,
    )
    assert row.reading.due_date == date(2026, 11, 18)
    assert row.reading.claims == alone.reading.claims
    assert row.reading.instructions == alone.reading.instructions
    assert [(task.words, task.deadline) for task in row.reading.joined_notes] == [
        (ESSAY_MORE, None)
    ]
    assert alone.reading.joined_notes == ()


def test_a_note_in_another_class_with_the_card_s_title_stays_a_note_row() -> None:
    found = assembled("other", shot(essay(), note("English 8", title=ESSAY_DUE, y_top=300)))

    assert found.unread == ()
    assert sorted((row.reading.course, row.reading.teacher_note is None) for row in found.rows) == [
        ("English 8", False),
        ("Religion 8", True),
    ]
    [formal_row] = [row for row in found.rows if row.reading.teacher_note is None]
    assert formal_row == essay_alone("other")


MAP_DUE = "Map project due on Wednesday."


def map_card(due: str, y_top: int = 200) -> dict[str, object]:
    """Humanities 8's "Map project", assigned on the day it is listed under."""
    return homework_card(
        badge="ASSIGNED",
        course="Humanities 8",
        title="Map project",
        instruction=None,
        footer=f"Due ({due})",
        y_top=y_top,
        y_bottom=y_top + 80,
    )


def week_day(number: int) -> str:
    """The heading of a school day of the week of Monday 11/16/2026."""
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
    return f"{names[number - 16]} 11/{number}/2026"


def test_a_note_dated_apart_from_a_card_of_another_listing_day_is_a_note_row() -> None:
    """The note's deadline, Wednesday 11/18, is not the Thursday card's due date, and the card
    was not read under the note's first listing day: two rows, the card as read alone."""
    found = assembled(
        "map",
        shot(note("Humanities 8", title=MAP_DUE)),
        shot(
            map_card("11/26/2026"), note("Humanities 8", title=MAP_DUE, y_top=300), day=week_day(19)
        ),
    )
    alone = assembled("map", shot(map_card("11/26/2026"), day=week_day(19)))
    [card_row] = [row for row in found.rows if row.reading.teacher_note is None]
    [note_row] = [row for row in found.rows if row.reading.teacher_note is not None]

    assert found.unread == ()
    assert card_row.reading == only_row(alone).reading
    assert note_row.reading.due_date == date(2026, 11, 18)
    task = note_row.reading.teacher_note
    assert task is not None
    assert task.seen_on == (date(2026, 11, 16), date(2026, 11, 19))


def test_a_note_listed_all_week_joins_the_card_of_its_due_date_on_a_screenshot() -> None:
    """A note listed Monday to Friday beside the Wednesday card of its name, due on the note's
    own deadline: one row, the card's."""
    friday = "Map project due Friday."
    shots = [
        shot(
            *([map_card("11/20/2026")] if number == 18 else []),
            note("Humanities 8", title=friday, y_top=300),
            day=week_day(number),
        )
        for number in range(16, 21)
    ]

    found = homework_assembly(stored("week", *shots), now=NOW)

    assert found.unread == ()
    [row] = found.rows
    assert row.reading.teacher_note is None
    assert row.reading.due_date == date(2026, 11, 20)


def test_a_note_two_cards_could_join_is_a_note_row_of_its_own() -> None:
    """An undated note listed on the Monday and the Wednesday, where a card of its name was
    read under each day: it joins neither card, never the first."""
    undated = "Map project Due."
    found = assembled(
        "two",
        shot(map_card("11/20/2026"), note("Humanities 8", title=undated, y_top=300)),
        shot(
            map_card("11/27/2026"),
            note("Humanities 8", title=undated, y_top=300),
            day=week_day(18),
        ),
    )
    cards_alone = assembled(
        "two", shot(map_card("11/20/2026")), shot(map_card("11/27/2026"), day=week_day(18))
    )
    card_rows = [row for row in found.rows if row.reading.teacher_note is None]
    note_rows = [row for row in found.rows if row.reading.teacher_note is not None]

    assert found.unread == ()
    assert sorted(row.reading.due_date for row in card_rows if row.reading.due_date) == [
        date(2026, 11, 20),
        date(2026, 11, 27),
    ]
    assert sorted(row.key for row in card_rows) == sorted(row.key for row in cards_alone.rows)
    assert [row.reading for row in sorted(card_rows, key=lambda row: row.key)] == [
        row.reading for row in sorted(cards_alone.rows, key=lambda row: row.key)
    ]
    assert len(note_rows) == 1
    assert note_rows[0].reading.due_date is None


def test_a_joined_card_keeps_its_literal_key_in_every_order_of_the_images() -> None:
    worksheet = shot(formal("Math 8", "Worksheet 3", 200))
    named = shot(note("Math 8", title="Worksheet 3 Due.", y_top=200))

    found = assembled("joined", worksheet, named)

    assert found.unread == ()
    assert [row.key for row in found.rows] == [WORKSHEET_KEY]
    assert [row.key for row in homework_rows(stored("joined", worksheet, named))] == [WORKSHEET_KEY]


PRACTICE_NOTE = "Practice set. Show your work on every problem."


def practice(instruction: str) -> dict[str, object]:
    """Math 8's "Practice set", assigned on the day it is listed under and due 11/20."""
    return homework_card(
        badge="ASSIGNED",
        course="Math 8",
        title="Practice set",
        instruction=instruction,
        footer="Due (11/20/2026)",
        y_top=200,
        y_bottom=280,
    )


def split_practice(*note_shots: dict[str, object]) -> tuple[ScreenshotRow, list[Piece]]:
    """The "Practice set" row read under Monday 11/16 and Tuesday 11/17, beside the given
    screenshots of its note, and its pieces once split, with every joined note ticked under
    every piece."""
    images = stored(
        "split",
        shot(practice("Problems 1 to 10.")),
        shot(practice("Problems 11 to 20."), day=TUESDAY),
        *note_shots,
    )
    [row] = [r for r in homework_assembly(images, now=NOW).rows if r.assigned_dates_disagree]
    answer = {row.key: "split"}
    first, _, _ = review.pieces_from(images, answer, frozenset(), NOW)
    tags = {note_tag(task) for task in row.reading.joined_notes}
    ticked = {(piece.name, tag) for piece in first for tag in tags}
    pieces, _, _ = review.pieces_from(images, answer, frozenset(), NOW, joined=ticked)
    return row, pieces


def test_a_split_row_s_joined_note_joins_the_one_piece_of_its_listing_day() -> None:
    """The note listed on the Monday joins the row before the split and the Monday piece after
    it, so its tick adds its words there and nowhere else."""
    row, pieces = split_practice(shot(note("Math 8", title=PRACTICE_NOTE)))
    by_day = {piece.reading.assigned_on: piece for piece in pieces if piece.reading is not None}

    assert [task.words for task in row.reading.joined_notes] == [PRACTICE_NOTE]
    assert set(by_day) == {date(2026, 11, 16), date(2026, 11, 17)}
    assert len(pieces) == 2
    monday, tuesday = by_day[date(2026, 11, 16)], by_day[date(2026, 11, 17)]
    assert monday.reading is not None
    assert tuesday.reading is not None
    assert [task.words for task in monday.reading.joined_notes] == [PRACTICE_NOTE]
    assert tuesday.reading.joined_notes == ()
    assert PRACTICE_NOTE in monday.words
    assert PRACTICE_NOTE not in tuesday.words


def test_a_split_row_s_joined_note_no_one_piece_takes_is_a_note_reading_of_its_own() -> None:
    """The note listed on the Monday and the Tuesday joins the row before the split; after it,
    both pieces qualify, so it joins neither and is a note reading of its own, never lost."""
    listed_twice = two_days(
        note("Math 8", title=PRACTICE_NOTE, y_top=200),
        note("Math 8", title=PRACTICE_NOTE, y_top=300),
    )
    row, pieces = split_practice(listed_twice)
    cards = [piece for piece in pieces if piece.reading and piece.reading.teacher_note is None]
    notes = [piece for piece in pieces if piece.reading and piece.reading.teacher_note]

    assert [task.words for task in row.reading.joined_notes] == [PRACTICE_NOTE]
    assert len(cards) == 2
    assert all(piece.reading and piece.reading.joined_notes == () for piece in cards)
    assert all(PRACTICE_NOTE not in piece.words for piece in cards)
    [own] = notes
    assert own.reading is not None
    assert own.reading.teacher_note is not None
    assert own.reading.teacher_note.words == PRACTICE_NOTE
    assert own.key == row.key
    assert own.cards != ()
    assert set(own.cards).isdisjoint(row.sources)


def words_typed_beside_notes(
    began: str | None, fields: dict[str, str | None], *notes: str, ticked: bool = True
) -> list[str]:
    """The instruction texts, sorted, of "Practice set" read with these words, or none, and these
    notes beneath it, with these corrections of its row and every note ticked or none."""
    card = {**practice(""), "instruction": began}
    beneath = [note("Math 8", title=words, y_top=300 + 100 * at) for at, words in enumerate(notes)]
    images = stored("typed", shot(card, *beneath))
    row = only_row(homework_assembly(images, now=NOW))
    assert sorted(task.words for task in row.reading.joined_notes) == sorted(notes)
    joined = {(row.key, note_tag(task)) for task in row.reading.joined_notes if ticked}
    [piece], _, _ = review.pieces_from(
        images, {}, frozenset(), NOW, {row.key: fields}, joined=joined
    )
    assert piece.reading is not None
    texts = sorted(seen.text for seen in piece.reading.instructions)
    assert piece.words == frozenset(texts)
    return texts


def test_an_instruction_correction_of_older_saved_progress_leaves_a_ticked_note_s_words() -> None:
    """Saved progress that holds one instruction for the whole card: it replaces or adds the
    card's own words and never a ticked note's, whether the card began with the note's words, with
    others or with none. Unticked, the note adds nothing."""
    typed: dict[str, str | None] = {"instruction": "Odd problems only."}

    for began in (PRACTICE_NOTE, "Problems 1 to 10.", None):
        ticked = words_typed_beside_notes(began, typed, PRACTICE_NOTE)
        unticked = words_typed_beside_notes(began, typed, PRACTICE_NOTE, ticked=False)
        assert ticked == ["Odd problems only.", PRACTICE_NOTE], began
        assert unticked == ["Odd problems only."], began


def test_a_typed_instruction_and_a_ticked_note_are_one_text_only_where_they_are_the_same() -> None:
    """Words typed that differ from the ticked note's in spacing alone are kept beside them;
    the note's own words typed are kept once. With two notes ticked, each note's words stay
    beside what is typed, or alone where the card's instruction is cleared."""
    spaced = PRACTICE_NOTE.replace(". ", ".  ")
    second = "Practice set. Bring a ruler."

    def typed(words: str | None, *notes: str) -> list[str]:
        return words_typed_beside_notes(PRACTICE_NOTE, {"instruction:0": words}, *notes)

    assert typed(spaced, PRACTICE_NOTE) == sorted([spaced, PRACTICE_NOTE])
    assert words_typed_beside_notes(
        "Problems 1 to 10.", {"instruction:0": PRACTICE_NOTE}, PRACTICE_NOTE
    ) == [PRACTICE_NOTE]
    assert typed("Odd problems only.", PRACTICE_NOTE, second) == [
        "Odd problems only.",
        second,
        PRACTICE_NOTE,
    ]
    assert typed(None, PRACTICE_NOTE, second) == [second, PRACTICE_NOTE]


def test_older_saved_progress_never_reaches_a_split_row_s_note_and_gives_it_no_box() -> None:
    """Saved progress that holds one instruction for the whole row: on a row answered "These are
    different assignments" it is the two school cards' words, and the note that is a card of its
    own keeps the note's. Brought to the form that holds each box, it is the school's two boxes and
    none for the note, and words kept for the note's card itself change nothing and offer no box."""
    images = stored(
        "older",
        shot(practice("Problems 1 to 10."), note("Math 8", title=PRACTICE_NOTE, y_top=300)),
        shot(
            practice("Problems 11 to 20."),
            note("Math 8", title=PRACTICE_NOTE, y_top=300),
            day=TUESDAY,
        ),
    )
    [row] = homework_assembly(images, now=NOW).rows
    older: dict[str, str | None] = {"instruction": "Odd problems only."}

    def pieces(fields: dict[str, str | None]) -> tuple[list[Piece], Piece]:
        fixes = {row.key: fields}
        found, _, _ = review.pieces_from(images, {row.key: "split"}, frozenset(), NOW, fixes)
        [own] = [each for each in found if "|note-" in each.name]
        return [each for each in found if each is not own], own

    school, own = pieces(older)
    state = cast("screenshot_save.ReviewState", SimpleNamespace(open=[*school, own]))
    held = screenshot_posts.shape_four(state, {row.key: older})
    field = review.wordless_field(own.cards[0])
    beside, told = pieces({field: "Words for the note's card."})

    assert [each.words for each in school] == [frozenset({"Odd problems only."})] * 2
    assert own.words == frozenset({PRACTICE_NOTE})
    assert held == {
        row.key: {
            "instruction:0": "Odd problems only.",
            "instruction:1": "Odd problems only.",
        }
    }
    assert told.words == frozenset({PRACTICE_NOTE})
    assert [each.words for each in beside] == [
        frozenset({"Problems 1 to 10."}),
        frozenset({"Problems 11 to 20."}),
    ]
    assert screenshot_save.own_carried(told) == ()


# ------------------------------------------------------------------ the text path's words


def test_the_note_headings_and_helpers_are_the_text_path_s_words() -> None:
    said = screenshot_page.SAID
    assert (said["may_be_homework"], said["may_be_homework_helper"]) == (
        inbox.MAY_BE_HOMEWORK,
        inbox.MAY_BE_HOMEWORK_HELPER,
    )
    assert (said["no_homework"], said["no_homework_helper"]) == (
        inbox.NO_HOMEWORK,
        inbox.NO_HOMEWORK_HELPER,
    )


# ------------------------------------------------------------------ corrections


def project_reading() -> Reading:
    """Humanities 8's note "The class project is due today." under Monday 11/16/2026."""
    return only_row(assembled("title", shot(note("Humanities 8", title=PROJECT)))).reading


def test_a_typed_date_on_a_note_is_the_family_s_entry() -> None:
    fixed = review.corrected(project_reading(), None, {"due": "2026-11-18"}, now=NOW)

    assert fixed.due_date == date(2026, 11, 18)
    assert [(c.channel, c.asserted_value, c.seen_in) for c in fixed.claims] == [
        (SourceChannel.PARENT_ENTRY, "2026-11-18", None)
    ]
    assert fixed.field_origins["due_date"] is SourceChannel.PARENT_ENTRY


def test_the_date_as_read_typed_on_a_note_leaves_the_school_s_claim() -> None:
    read = project_reading()

    assert review.corrected(read, None, {"due": "2026-11-16"}, now=NOW) == read
    assert [c.seen_in for c in read.claims] == [TEACHER_NOTE]


def test_a_cleared_date_on_a_note_leaves_no_due_date_and_no_claim() -> None:
    fixed = review.corrected(project_reading(), None, {"due": None}, now=NOW)

    assert fixed.due_date is None
    assert fixed.claims == ()
    assert "due_date" not in fixed.field_origins


def test_a_cleared_date_on_a_formal_reading_is_passed_over() -> None:
    row = only_row(assembled("worksheet", shot(formal("Math 8", "Worksheet 3", 200))))

    assert review.corrected(row.reading, None, {"due": None}, now=NOW) == row.reading


# ------------------------------------------------------------------ recognized by words and day


def note_piece(label: str, answer: dict[str, object]) -> Piece:
    [piece], _, _ = review.pieces_from(stored(label, answer), {}, frozenset(), NOW)
    return piece


def poster(piece: Piece, day: date) -> SavedRow:
    """The Humanities note saved as "Class project poster" due 11/18, its words kept under
    ``day``."""
    return SavedRow(
        "assignment-class-project-poster",
        "Humanities 8",
        "Class project poster",
        date(2026, 11, 18),
        None,
        piece.words,
        noted=frozenset({(PROJECT, day)}),
    )


def test_a_note_lists_offers_and_preselects_the_row_holding_its_words_and_school_day() -> None:
    piece = note_piece("again", shot(note("Humanities 8", title=PROJECT)))
    saved = poster(piece, date(2026, 11, 16))
    rows = {saved.assignment_id: saved}
    held = {
        "existing": saved.assignment_id,
        "beside": [saved.assignment_id],
        "held": [saved.assignment_id],
    }

    assert review.listed(piece, [saved]) == [saved]
    assert review.offerable(piece, held, rows, [])
    assert review.defaults([piece], {piece.pair: [piece]}, rows, [], {}, lambda p, a: True) == {
        piece.name: held
    }


def test_next_week_s_identical_note_lists_that_row_and_starts_on_no_choice() -> None:
    """A saved assignment keeping the note's words under another school day is an earlier
    occurrence: listed and offered, never preselected, so the lone piece starts on no choice
    and the family answers same or new."""
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    saved = poster(piece, date(2026, 11, 16))
    rows = {saved.assignment_id: saved}
    same = {"existing": saved.assignment_id, "beside": [saved.assignment_id]}

    assert not review.holds_note(piece, saved)
    assert review.listed(piece, [saved]) == [saved]
    assert review.offerable(piece, same, rows, [])
    assert review.defaults([piece], {piece.pair: [piece]}, rows, [], {}, lambda p, a: True) == {}
    assert review.earlier_occurrence(piece, saved)


def two_posters(piece: Piece) -> dict[str, SavedRow]:
    """Two saved assignments that keep the note's words under two other school days."""
    first = poster(piece, date(2026, 11, 16))
    second = dataclasses.replace(
        first,
        assignment_id="assignment-poster-again",
        noted=frozenset({(PROJECT, date(2026, 11, 9))}),
    )
    return {row.assignment_id: row for row in (first, second)}


def test_a_note_s_destinations_name_the_saved_assignments_listed_for_its_card() -> None:
    """Every destination a note's card offers is made by one constructor: it names the saved
    assignments listed for the card, by id in order, whatever list the value came with. With
    nothing listed the value names none, and a card read from the school's own list keeps its
    value as it is."""
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    card = note_piece("worksheet", shot(formal("Humanities 8", "Worksheet 3", 200)))
    rows = two_posters(piece)
    ids = sorted(rows)
    first = ids[0]

    assert review.beside_listed(piece, {"new": 1}, rows) == {"new": 1, "beside": ids}
    assert review.beside_listed(piece, {"existing": first}, rows) == {
        "existing": first,
        "beside": ids,
    }
    assert review.beside_listed(piece, {"linked": first}, rows) == {"linked": first, "beside": ids}
    assert review.beside_listed(piece, {"found": "other", "offer": "basis"}, rows) == {
        "found": "other",
        "offer": "basis",
        "beside": ids,
    }
    assert review.beside_listed(piece, {"new": 2, "beside": [first]}, rows) == {
        "new": 2,
        "beside": ids,
    }
    assert review.beside_listed(piece, {"new": 1}, {}) == {"new": 1}
    assert review.beside_listed(piece, {"new": 1, "beside": ids}, {}) == {"new": 1}
    assert review.beside_listed(card, {"new": 1}, rows) == {"new": 1}
    assert [e.value for e in review.entries(piece, [piece], rows, [], {}) if e.value] == [
        *(review.value_json({"existing": found, "beside": ids}) for found in ids),
        review.value_json({"new": 1, "beside": ids}),
    ]


def test_a_note_s_choice_is_offered_only_beside_the_list_it_names() -> None:
    """A note's destination, new work or a saved assignment, can be offered only where the
    saved assignments it names are exactly those listed for the card: one naming fewer, more,
    others or none is refused, and a list that is no list is unequal and never an error. With
    nothing listed the value naming none stands. A card read from the school's own list is
    judged without any list."""
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    card = note_piece("worksheet", shot(formal("Humanities 8", "Worksheet 3", 200)))
    rows = two_posters(piece)
    ids = sorted(rows)
    first, second = ids
    one = {first: rows[first]}

    assert review.offerable(piece, {"new": 1, "beside": ids}, rows, [])
    assert review.offerable(piece, {"existing": first, "beside": ids}, rows, [])
    assert review.offerable(piece, {"new": 1, "beside": [first]}, one, [])
    assert review.offerable(piece, {"new": 1}, {}, [])
    for value in ({"new": 1}, {"existing": first}):
        assert not review.offerable(piece, value, rows, [])
        assert not review.offerable(piece, {**value, "beside": [first]}, rows, [])
        assert not review.offerable(piece, {**value, "beside": [*ids, "another"]}, rows, [])
        assert not review.offerable(piece, {**value, "beside": [second, first]}, rows, [])
        assert not review.offerable(piece, {**value, "beside": ids}, one, [])
        for malformed in (None, first, 7, {"ids": ids}, [ids], [None]):
            assert not review.offerable(piece, {**value, "beside": malformed}, rows, [])
    assert not review.offerable(piece, {"new": 1, "beside": ids}, {}, [])
    assert not review.offered_as_it_stands(piece, {"existing": first, "beside": [first]}, rows, [])
    assert review.offered_as_it_stands(piece, {"existing": first, "beside": ids}, rows, [])
    assert review.offerable(card, {"new": 1}, rows, [])
    assert review.offerable(card, {"new": 1, "beside": ["anything"]}, rows, [])


def test_a_refused_new_assignment_holds_no_slot() -> None:
    """New work kept for a note with no list, where the card lists a saved assignment, is
    refused and counts as no slot in use: the card offers one new assignment, numbered 1. Kept
    beside the list as it is, it stands, and a second slot follows it."""
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    saved = poster(piece, date(2026, 11, 16))
    rows = {saved.assignment_id: saved}
    standing = {"new": 1, "beside": [saved.assignment_id]}

    def slots(kept: dict[str, object]) -> list[tuple[int | None, str]]:
        found = review.entries(piece, [piece], rows, [], {piece.name: kept})
        return [(entry.slot, entry.value) for entry in found if entry.kind == "new_slot"]

    assert slots({"new": 1}) == [(1, review.value_json(standing))]
    assert slots({"new": 3, "beside": ["another"]}) == [(1, review.value_json(standing))]
    assert slots(standing) == [
        (1, review.value_json(standing)),
        (2, review.value_json({**standing, "new": 2})),
    ]
    assert review.fresh_slots([piece], {piece.name: {"new": 4}}, piece.pair, 1, rows) == [1]
    assert review.fresh_slots([piece], {piece.name: standing}, piece.pair, 1, rows) == [2]


def test_an_earlier_occurrence_is_listed_whatever_the_titles_and_due_dates() -> None:
    """What a note lists as an earlier occurrence reads only the class, the note's words and
    the school day they are kept under: a saved assignment of the note's class keeping its
    words under another school day is listed whether the two are due the same day, on
    different days or on none, and under any title. One of another class, or keeping other
    words, is not listed. A due date, a title or a class typed on the card takes no listed
    assignment away, since the card as read still lists it."""
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    assert piece.due is not None
    same_day = dataclasses.replace(poster(piece, date(2026, 11, 16)), due=piece.due)
    rows = {same_day.assignment_id: same_day}
    undated_row = dataclasses.replace(same_day, due=None)
    undated_piece = dataclasses.replace(piece, due=None)
    retitled = dataclasses.replace(same_day, title="Book report")
    other_class = dataclasses.replace(same_day, course="Science 8")
    other_words = dataclasses.replace(
        same_day, noted=frozenset({("Bring the poster.", date(2026, 11, 16))})
    )

    assert review.earlier_occurrence(piece, same_day)
    assert review.listed(piece, [same_day]) == [same_day]
    assert review.offerable(
        piece, {"existing": same_day.assignment_id, "beside": [same_day.assignment_id]}, rows, []
    )
    assert review.defaults([piece], {piece.pair: [piece]}, rows, [], {}, lambda p, a: True) == {}
    assert review.listed(piece, [undated_row]) == [undated_row]
    assert review.listed(undated_piece, [same_day]) == [same_day]
    assert review.listed(undated_piece, [undated_row]) == [undated_row]
    assert review.listed(piece, [retitled]) == [retitled]
    assert review.listed(piece, [other_class]) == []
    assert review.listed(piece, [other_words]) == []
    assert not review.earlier_occurrence(piece, other_class)
    assert not review.earlier_occurrence(piece, other_words)


def test_a_note_read_again_under_its_own_school_day_is_still_preselected_already_saved() -> None:
    """The words kept under the note's own school day are the note itself, whatever the due
    dates: listed and preselected, never an earlier occurrence."""
    piece = note_piece("again", shot(note("Humanities 8", title=PROJECT)))
    assert piece.due is not None
    saved = dataclasses.replace(poster(piece, date(2026, 11, 16)), due=piece.due)
    rows = {saved.assignment_id: saved}

    assert review.holds_note(piece, saved)
    assert review.listed(piece, [saved]) == [saved]
    assert review.defaults([piece], {piece.pair: [piece]}, rows, [], {}, lambda p, a: True) == {
        piece.name: {
            "existing": saved.assignment_id,
            "beside": [saved.assignment_id],
            "held": [saved.assignment_id],
        }
    }


def test_a_note_s_destinations_tell_which_listed_assignments_hold_its_own_school_day() -> None:
    """Beside the saved assignments listed for its card, a note's destination names those of
    them that hold the note's words under the card's own school day (``held``), and only where
    there are any. A choice stands only where both lists are as the card has them: one made
    while a listed assignment was an earlier occurrence is refused once that assignment holds
    the note under the card's day, with the listed ids unchanged, and a value that is no list
    is unequal and never an error."""
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    earlier = poster(piece, date(2026, 11, 16))
    holding = dataclasses.replace(
        earlier, noted=frozenset({(PROJECT, date(2026, 11, 16)), (PROJECT, date(2026, 11, 23))})
    )
    key = earlier.assignment_id
    before, after = {key: earlier}, {key: holding}

    assert review.holds_note(piece, holding)
    assert review.beside_listed(piece, {"new": 1}, before) == {"new": 1, "beside": [key]}
    assert review.beside_listed(piece, {"new": 1}, after) == {
        "new": 1,
        "beside": [key],
        "held": [key],
    }
    assert review.beside_listed(piece, {"existing": key, "held": ["other"]}, before) == {
        "existing": key,
        "beside": [key],
    }
    for value in ({"new": 1}, {"existing": key}):
        chosen_before = {**value, "beside": [key]}
        chosen_after = {**value, "beside": [key], "held": [key]}
        assert review.offerable(piece, chosen_before, before, [])
        assert not review.offerable(piece, chosen_before, after, [])
        assert review.offerable(piece, chosen_after, after, [])
        assert not review.offerable(piece, chosen_after, before, [])
        assert not review.offerable(piece, {**chosen_before, "held": key}, after, [])
        assert not review.offerable(piece, {**chosen_before, "held": []}, after, [])


def test_an_earlier_occurrence_of_another_class_is_not_listed() -> None:
    piece = note_piece("next", shot(note("Humanities 8", title=PROJECT), day="Monday 11/23/2026"))
    saved = dataclasses.replace(poster(piece, date(2026, 11, 16)), course="Science 8")

    assert review.listed(piece, [saved]) == []


def test_a_formal_piece_never_lists_a_row_by_its_noted_words() -> None:
    piece = note_piece("worksheet", shot(formal("Math 8", "Worksheet 3", 200)))
    saved = SavedRow(
        "assignment-other",
        "Math 8",
        "Other",
        piece.due,
        None,
        frozenset(),
        noted=frozenset({("Worksheet 3", date(2026, 11, 16))}),
    )

    assert review.listed(piece, [saved]) == []


# ------------------------------------------------------------------ a joined note shown saved

ESSAY_WORDS = "Short essay due Wednesday. Write 250 words on your question."
"""A joined note that settles a date and says more than its name."""


def essay_task(words: str = ESSAY_WORDS, deadline: date | None = date(2026, 10, 7)) -> NoteTask:
    """The note under Monday 10/5/2026 joined to its "Short essay" card."""
    return NoteTask(
        "Religion 8",
        "Short essay",
        words,
        Standing.HOMEWORK,
        date(2026, 10, 5),
        (date(2026, 10, 5),),
        deadline,
        None if deadline is None else "due Wednesday",
        (),
        (),
        (),
        1,
    )


def essay_row(
    noted: frozenset[tuple[str, date | None]],
    claims: frozenset[tuple[SourceChannel, str, str | None]],
) -> SavedRow:
    """The saved essay with these instructions by words and school day, and these claims."""
    return SavedRow(
        "assignment-short-essay",
        "Religion 8",
        "Short essay",
        date(2026, 10, 9),
        date(2026, 10, 5),
        frozenset(words for words, _ in noted),
        noted=noted,
        claims=claims,
    )


NOTED_ESSAY = frozenset({(ESSAY_WORDS, date(2026, 10, 5))})
NOTE_CLAIM = (SourceChannel.LMS, "2026-10-07", TEACHER_NOTE)


@pytest.mark.parametrize(
    ("task", "noted", "claims", "shown"),
    [
        (essay_task(), NOTED_ESSAY, frozenset({NOTE_CLAIM}), True),
        (essay_task(deadline=None), NOTED_ESSAY, frozenset(), True),
        (
            essay_task(),
            frozenset({(ESSAY_WORDS.replace("250", "300"), date(2026, 10, 5))}),
            frozenset({NOTE_CLAIM}),
            False,
        ),
        (
            essay_task(),
            frozenset({(ESSAY_WORDS, date(2026, 9, 28))}),
            frozenset({NOTE_CLAIM}),
            False,
        ),
        (
            essay_task(),
            NOTED_ESSAY,
            frozenset({(SourceChannel.PARENT_ENTRY, "2026-10-08", None)}),
            False,
        ),
        (essay_task(), NOTED_ESSAY, frozenset(), False),
        (essay_task(), frozenset(), frozenset({NOTE_CLAIM}), False),
    ],
    ids=[
        "exact-repeat",
        "undated-repeat",
        "changed-words",
        "another-week",
        "family-changed-date",
        "cleared-date",
        "date-claim-only",
    ],
)
def test_a_joined_note_is_shown_saved_only_where_its_row_proves_that_occurrence(
    task: NoteTask,
    noted: frozenset[tuple[str, date | None]],
    claims: frozenset[tuple[SourceChannel, str, str | None]],
    shown: bool,
) -> None:
    """A joined note is shown saved on the row its card lands on only when that row keeps the
    note's words under its first school day and, where the note settles a date, the claim of
    that date seen in a teacher's note. Changed words, another week's occurrence, a date the
    family changed or cleared when the note was first saved, and a row holding only the date
    claim do not prove it."""
    found = review.saved_notes([task], essay_row(noted, claims), "Religion 8")

    assert found == (frozenset({note_tag(task)}) if shown else frozenset())


# ------------------------------------------------------------------ a written year far away


@pytest.mark.parametrize(
    ("words", "deadline", "named"),
    [
        ("Essay due January 8, 2028.", None, (date(2028, 1, 8),)),
        ("Essay due January 8, 2027.", date(2027, 1, 8), ()),
        ("Essay due January 8.", date(2027, 1, 8), ()),
    ],
    ids=["far-written-year", "near-written-year", "yearless-rollover"],
)
def test_a_note_deadline_more_than_a_school_year_from_its_day_is_kept_for_review(
    words: str, deadline: date | None, named: tuple[date, ...]
) -> None:
    """A note on a December 15 screenshot is read as a pasted note is: a deadline written with
    a year more than a school year from the note's first day is no deadline, the date is named
    and the words are kept; a near written year and a yearless January date in the following
    year keep their deadlines."""
    row = only_row(assembled("far", shot(note("English 8", title=words), day="Tuesday 12/15/2026")))
    task = row.reading.teacher_note

    assert task is not None
    assert (task.deadline, task.named, task.words) == (deadline, named, words)
    assert row.reading.due_date == deadline


# ------------------------------------------------------------------ what the card says of dates

OPEN = "The note doesn't settle a due date."

NOTE_DATE_LINES = [
    pytest.param(
        "Essay due Friday is optional.",
        MONDAY,
        ["The note mentions Friday, November 20. The due date is unclear."],
        id="one-date",
    ),
    pytest.param(
        "Postponed. Essay due Friday.",
        MONDAY,
        ["The note mentions Friday, November 20. The due date is unclear."],
        id="one-date-postponed",
    ),
    pytest.param(
        "Essay due January 8 is optional.",
        "Monday 12/14/2026",
        ["The note mentions Friday, January 8, 2027. The due date is unclear."],
        id="one-date-next-year",
    ),
    pytest.param(
        "Draft due Wednesday or Thursday and final copy due Friday.",
        MONDAY,
        [
            OPEN,
            "The note gives two possible dates for Draft: Wednesday, November 18 or Thursday, "
            "November 19.",
            "The note gives a possible date for final copy: Friday, November 20.",
        ],
        id="milestones-two-and-one",
    ),
    pytest.param(
        "Draft due Wednesday, Thursday or Friday and final copy due November 30.",
        MONDAY,
        [
            OPEN,
            "The note gives possible dates for Draft: Wednesday, November 18, Thursday, "
            "November 19 or Friday, November 20.",
            "The note gives a possible date for final copy: Monday, November 30.",
        ],
        id="milestones-three-and-one",
    ),
    pytest.param(
        "Essay due Wednesday or Thursday.",
        MONDAY,
        [OPEN, "It could mean Wednesday, November 18 or Thursday, November 19."],
        id="two-dates",
    ),
    pytest.param("Essay due Friday.", MONDAY, [], id="sets"),
    pytest.param("Essay will be due Friday.", MONDAY, [], id="sets-will-be"),
    pytest.param(
        "Essay could be due Friday.",
        MONDAY,
        ["The note mentions Friday, November 20. The due date is unclear."],
        id="one-date-could-be",
    ),
    pytest.param(
        "I think the essay is due Friday.",
        MONDAY,
        ["The note mentions Friday, November 20. The due date is unclear."],
        id="one-date-i-think",
    ),
    pytest.param(
        "Tentative: essay due Friday.",
        MONDAY,
        ["The note mentions Friday, November 20. The due date is unclear."],
        id="one-date-tentative",
    ),
    pytest.param(
        "Extra credit: essay due Friday.",
        MONDAY,
        ["The note mentions Friday, November 20. The due date is unclear."],
        id="one-date-extra-credit",
    ),
    pytest.param("Essay used " + "to be due Friday.", MONDAY, [], id="superseded-says-none"),
    *(
        pytest.param(
            words,
            MONDAY,
            ["The note mentions Friday, November 20. The due date is unclear."],
            id=f"one-date-{label}",
        )
        for label, words in [
            ("i-m-thinking", "I'm thinking the essay will be due Friday."),
            ("seems-to-be", "Essay seems to be due Friday."),
            ("it-looks-like", "It looks like the essay is due Friday."),
            ("usually", "Usually reading logs are due Friday."),
            ("tentative-essay", "Tentative essay due Friday."),
            ("skip", "Skip the essay due Friday."),
            ("pretty-sure-must", "Pretty sure the essay must be done by Friday."),
            ("bring", "Bring the essay due Friday."),
        ]
    ),
    pytest.param("Students must turn in the essay by Friday.", MONDAY, [], id="sets-students-must"),
    pytest.param("Read the chapter by Friday.", MONDAY, [], id="sets-read-the-chapter"),
    pytest.param("Rumored essay due Friday.", MONDAY, [], id="sets-the-documented-limit"),
    pytest.param(
        "Essay due Friday. Update: it is due Monday.",
        TUESDAY,
        [OPEN, "It could mean Friday, November 20 or Monday, November 23."],
        id="two-dates-a-correction-behind-a-lead-in",
    ),
    pytest.param(
        "Essay used " + "to be due Friday. It is now due Monday.",
        MONDAY,
        [OPEN, "It could mean Monday, November 16 or Monday, November 23."],
        id="two-dates-a-correction-after-a-superseded-date",
    ),
    *(
        pytest.param(
            words,
            MONDAY,
            ["The note mentions Friday, November 20. The due date is unclear."],
            id=f"one-date-{label}",
        )
        for label, words in [
            ("pretty-sure-essays", "Pretty sure essays are due Friday."),
            ("skip-essay", "Skip essay due Friday."),
            ("forget-about", "Forget about the essay due Friday."),
            ("looks-like-by", "Looks like the essay gets turned in by Friday."),
            ("pretty-sure-collected", "Pretty sure the essay will be collected by Friday."),
            ("needed-to", "Students needed to turn in the essay by Friday."),
            ("did-have-to", "The essay did have to be turned in by Friday."),
            ("supposedly", "The essay supposedly has to be in by Friday."),
            ("what-you-want-to-be", "Essay on what you want to be due Friday."),
            ("is-not-going-to-be", "Essay is not going to be due Friday."),
        ]
    ),
    *(
        pytest.param(words, MONDAY, [], id=f"sets-{label}")
        for label, words in [
            ("make-sure", "Make sure your essay is finished by Friday."),
            ("read-the-assigned-chapter", "Read the assigned chapter by Friday."),
            ("the-family-must", "The family must sign the form by Friday."),
            ("skip-counting", "Skip counting worksheet due Friday."),
            ("just-a-reminder-that", "Just a reminder that the essay is due Friday."),
            ("the-limit-the-office-says", "The office says essays are due Friday."),
            ("the-limit-students-finished", "Students finished the essay by Friday."),
        ]
    ),
    *(
        pytest.param(
            f"Essay due Friday. {correction}",
            TUESDAY,
            [OPEN, "It could mean Friday, November 20 or Monday, November 23."],
            id=f"two-dates-{label}",
        )
        for label, correction in [
            ("correction-it-should-be", "Correction: it should be due Monday."),
            ("update-turn-it-in", "Update: turn it in by Monday."),
            ("update-essays-are", "Update: essays are due Monday."),
            ("sorry-i-meant", "Sorry, I meant due Monday."),
            ("essays-plural", "Essays are now due Monday."),
            ("whoops", "Whoops: due Monday."),
            ("changed", "Changed: due Monday."),
            ("sorry-everyone", "Sorry everyone: due Monday."),
            ("the-essay-is-actually", "The essay is actually due Monday."),
            ("the-limit-sorry-letter", "Sorry letter: due Monday."),
        ]
    ),
]
"""A note's words, the school day it is listed under, and what its card says of its dates
after the line naming that day."""


@pytest.mark.parametrize(("words", "day", "lines"), NOTE_DATE_LINES)
def test_a_note_card_says_its_dates_as_text_in_the_words_for_how_many_it_gives(
    words: str, day: str, lines: list[str]
) -> None:
    """A screenshot note's card says the dates of a note that settles no due date as text: one
    date the note mentions in one line saying the due date is unclear, with its year only when
    it is not the school day's; each milestone's dates in one line for its words; several
    dates with the note's existing lines; and nothing for a note that settles its date."""
    piece = note_piece("dates", shot(note("Language Arts 8", title=words), day=day))
    task = piece.reading.teacher_note if piece.reading else None
    assert task is not None

    shown = screenshot_page.note_lines([piece])

    assert shown[0] == screenshot_page.SAID["note_day"].format(
        day=screenshot_page.long_day(task.first_day)
    )
    assert shown[1:] == lines


JOINED_NOTE_LINES = [
    pytest.param(
        ESSAY_MORE,
        ["The note mentions Wednesday, November 18, 2026. The due date is unclear."],
        id="one-date-the-card-s-own",
    ),
    pytest.param(
        "Short essay due Friday. Write it in ink.",
        ["The note mentions Friday, November 20, 2026. The due date is unclear."],
        id="one-date-another",
    ),
    pytest.param(
        "Short essay due Thursday or Friday. Write it in ink.",
        [
            "The note mentions Thursday, November 19, 2026 and Friday, November 20, 2026. "
            "The due date is unclear."
        ],
        id="two-dates",
    ),
    pytest.param(
        "Short essay due Friday.",
        [
            "Due date on this review: Wednesday, November 18, 2026. The teacher's note for "
            "November 16 says Friday, November 20, 2026."
        ],
        id="sets-another-date",
    ),
    pytest.param("Short essay due Wednesday.", [], id="sets-the-card-s-date"),
]
"""A note's words, joined to the essay card due Wednesday 11/18 under Monday 11/16, and the
lines its tick says above it."""


@pytest.mark.parametrize(("words", "lines"), JOINED_NOTE_LINES)
def test_a_joined_note_says_the_dates_it_mentions_only_where_it_sets_none(
    words: str, lines: list[str]
) -> None:
    """A note joined to its card that sets no due date says, above its tick, each date it
    mentions with its year and that the due date is unclear, whatever the card's own due
    date; a joined note that sets its date says both dates where they differ and nothing
    where they agree. The tick is the question's only option either way: no date is offered."""
    piece = note_piece("joined", shot(essay(), note("Religion 8", instruction=words, y_top=300)))
    assert piece.reading is not None
    assert [task.words for task in piece.reading.joined_notes] == [words]
    assert piece.due == date(2026, 11, 18)

    [question] = screenshot_page.joined_questions(piece, {}, "the essay")

    assert [said for said, _ in question.notes] == lines
    assert [label for _, label, _ in question.options] == [screenshot_page.SAID["joined_tick"]]
    assert question.legend == f"The teacher's note for November 16 also says: {words}"


def test_a_joined_note_naming_a_date_with_no_deadline_statement_says_no_mentioned_date() -> None:
    """A note joined to its card that names a date and holds no deadline statement, neither
    "due" nor "by" in its words and no date choice read from it, says no line of the dates it
    mentions above its tick: its words and the tick only."""
    words = "Short essay. Bring it Thursday."
    piece = note_piece("joined", shot(essay(), note("Religion 8", instruction=words, y_top=300)))
    assert piece.reading is not None
    [task] = piece.reading.joined_notes
    assert (task.words, task.deadline, task.choices) == (words, None, ())
    assert task.named == (date(2026, 11, 19),)

    [question] = screenshot_page.joined_questions(piece, {}, "the essay")

    assert [said for said, _ in question.notes] == []
    assert [label for _, label, _ in question.options] == [screenshot_page.SAID["joined_tick"]]
    assert question.legend == f"The teacher's note for November 16 also says: {words}"


# ------------------------------------------------------------------ titles and dates of note rows

NOTE_ROWS = [
    pytest.param("Essay will be due Friday.", MONDAY, [("Essay", 20)], id="will-be"),
    pytest.param("Essay could be due Friday.", MONDAY, [("Essay", None)], id="could-be"),
    pytest.param("Essay seems to be due Friday.", MONDAY, [("Essay", None)], id="seems-to-be"),
    pytest.param(
        "Rumored essay due Friday.", MONDAY, [("Rumored essay", 20)], id="the-documented-limit"
    ),
    pytest.param(
        "Pretty sure the essay will be collected by Friday.",
        MONDAY,
        [("Pretty sure the essay will be collected", None)],
        id="pretty-sure-collected",
    ),
    pytest.param(
        "Essay due Friday. Update: it is due Monday.", TUESDAY, [("Essay", None)], id="update"
    ),
    pytest.param(
        "Essay used " + "to be due Friday. It is now due Monday.",
        MONDAY,
        [("Essay", None)],
        id="after-a-superseded-date",
    ),
    pytest.param(
        "Essay due Friday. Poster: due Monday.",
        TUESDAY,
        [("Essay", 20), ("Poster", 23)],
        id="poster",
    ),
    pytest.param(
        "Essay due Friday. Science project: it is due Monday.",
        TUESDAY,
        [("Essay", 20), ("Science project", None)],
        id="science-project",
    ),
    *(
        pytest.param(words, MONDAY, [(title, day)], id=label)
        for label, words, title, day in [
            (
                "pretty-sure-essays",
                "Pretty sure essays are due Friday.",
                "Pretty sure essays",
                None,
            ),
            ("skip-essay", "Skip essay due Friday.", "Skip essay", None),
            (
                "forget-about",
                "Forget about the essay due Friday.",
                "Forget about the essay",
                None,
            ),
            (
                "looks-like-by",
                "Looks like the essay gets turned in by Friday.",
                "Looks like the essay gets turned in",
                None,
            ),
            (
                "needed-to",
                "Students needed to turn in the essay by Friday.",
                "Students needed to turn in the essay",
                None,
            ),
            (
                "did-have-to",
                "The essay did have to be turned in by Friday.",
                "The essay did have to be turned in",
                None,
            ),
            (
                "supposedly",
                "The essay supposedly has to be in by Friday.",
                "The essay supposedly has to be in",
                None,
            ),
            (
                "make-sure",
                "Make sure your essay is finished by Friday.",
                "Make sure your essay is finished",
                20,
            ),
            (
                "read-the-assigned-chapter",
                "Read the assigned chapter by Friday.",
                "Read the assigned chapter",
                20,
            ),
            (
                "the-family-must",
                "The family must sign the form by Friday.",
                "The family must sign the form",
                20,
            ),
            (
                "skip-counting",
                "Skip counting worksheet due Friday.",
                "Skip counting worksheet",
                20,
            ),
            (
                "what-you-want-to-be",
                "Essay on what you want to be due Friday.",
                "Essay on what you want to be",
                None,
            ),
            ("is-not-going-to-be", "Essay is not going to be due Friday.", "Essay", None),
            (
                "just-a-reminder-that",
                "Just a reminder that the essay is due Friday.",
                "Just a reminder that the essay",
                20,
            ),
            (
                "the-limit-the-office-says",
                "The office says essays are due Friday.",
                "The office says essays",
                20,
            ),
            (
                "the-limit-students-finished",
                "Students finished the essay by Friday.",
                "Students finished the essay",
                20,
            ),
        ]
    ),
    *(
        pytest.param(f"Essay due Friday. {rest}", TUESDAY, rows, id=label)
        for label, rest, rows in [
            ("correction-it-should-be", "Correction: it should be due Monday.", [("Essay", None)]),
            ("update-turn-it-in", "Update: turn it in by Monday.", [("Essay", None)]),
            ("update-essays-are", "Update: essays are due Monday.", [("Essay", None)]),
            ("sorry-i-meant", "Sorry, I meant due Monday.", [("Essay", None)]),
            ("essays-plural", "Essays are now due Monday.", [("Essay", None)]),
            (
                "update-the-essay-past-the-poster",
                "Poster due Thursday. Update: the essay is due Monday.",
                [("Essay", None), ("Poster", 19)],
            ),
            (
                "update-the-poster",
                "Update: the poster is due Monday.",
                [("Essay", None), ("Update: the poster", None)],
            ),
            (
                "reminder-the-poster",
                "Reminder: the poster is due Monday.",
                [("Essay", 20), ("Reminder: the poster", 23)],
            ),
            (
                "update-the-map",
                "Poster due Thursday. Update: the map is due Monday.",
                [("Essay", 20), ("Poster", None), ("Update: the map", None)],
            ),
            ("whoops", "Whoops: due Monday.", [("Essay", None)]),
            ("changed", "Changed: due Monday.", [("Essay", None)]),
            (
                "apology-letter",
                "Apology letter due Monday.",
                [("Apology letter", 23), ("Essay", 20)],
            ),
            (
                "climate-change-essay",
                "Climate change essay: due Monday.",
                [("Climate change essay", 23), ("Essay", 20)],
            ),
            (
                "reminder-the-photo-essay",
                "Reminder: the photo essay is due Monday.",
                [("Essay", 20), ("Reminder: the photo essay", 23)],
            ),
            (
                "update-the-final-essay",
                "Update: the final essay is due Monday.",
                [("Essay", None), ("Update: the final essay", None)],
            ),
            ("sorry-everyone", "Sorry everyone: due Monday.", [("Essay", None)]),
            (
                "test-correction",
                "Test correction: due Monday.",
                [("Essay", None), ("Test correction", 23)],
            ),
            (
                "update-both",
                "Poster due Thursday. Update: both are due Monday.",
                [("Essay", None), ("Poster", None)],
            ),
            ("the-essay-is-actually", "The essay is actually due Monday.", [("Essay", None)]),
            ("the-limit-sorry-letter", "Sorry letter: due Monday.", [("Essay", None)]),
            (
                "the-limit-the-paper-is-actually",
                "The paper is actually due Monday.",
                [("Essay", 20), ("The paper is actually", None)],
            ),
            (
                "the-limit-both-are",
                "Poster due Thursday. Both are due Monday.",
                [("Both", 23), ("Essay", 20), ("Poster", 19)],
            ),
        ]
    ),
]
"""A screenshot note's words, the school day it is listed under, and each row it gives: its
title and the November 2026 day the note sets as its due date, if it sets one."""


@pytest.mark.parametrize(("words", "day", "rows"), NOTE_ROWS)
def test_a_screenshot_note_s_rows_take_the_note_reader_s_titles_and_school_dates(
    words: str, day: str, rows: list[tuple[str, int | None]]
) -> None:
    """A screenshot note's rows are titled as the note reader titles its tasks, without the
    verb phrase before the cue, and a row is due only on a date the note sets, with one claim
    of that date seen in the teacher's note; a row whose date the note leaves unset has no
    due date and no claim. A correction behind a lead-in is one row with its task; a second
    assignment named before the cue is a row of its own."""
    found = assembled("rows", shot(note("English 8", title=words), day=day))

    assert found.unread == ()
    read = sorted(found.rows, key=lambda row: row.reading.title)
    assert [row.reading.title for row in read] == [title for title, _ in rows]
    assert [row.reading.due_date for row in read] == [
        None if number is None else date(2026, 11, number) for _, number in rows
    ]
    assert [
        [(claim.channel, claim.asserted_value, claim.seen_in) for claim in row.reading.claims]
        for row in read
    ] == [
        [] if number is None else [(SourceChannel.LMS, f"2026-11-{number}", TEACHER_NOTE)]
        for _, number in rows
    ]


# ------------------------------------------------------------------ a joined note's own marks


def faint(*fields: str) -> list[dict[str, str]]:
    """These card fields marked uncertain, as the reader gives them."""
    return [{"field": field, "reason": "faint"} for field in fields]


def joined_piece(label: str, ticked: bool, *shots: dict[str, object]) -> Piece:
    """The one piece these screenshots read as, with every joined note of its row ticked or
    none."""
    images = stored(label, *shots)
    row = only_row(homework_assembly(images, now=NOW))
    tags = {note_tag(task) for task in row.reading.joined_notes}
    assert tags
    joined = {(row.key, tag) for tag in tags} if ticked else set()
    [piece], _, _ = review.pieces_from(images, {}, frozenset(), NOW, joined=joined)
    return piece


def marked_essay(*fields: str) -> dict[str, object]:
    """The essay card with these fields marked uncertain."""
    return {**essay(), "uncertain": faint(*fields)}


def marked_note(*fields: str) -> dict[str, object]:
    """The essay's note under its card, with these fields marked uncertain."""
    return note("Religion 8", title=ESSAY_DUE, y_top=300, uncertain=faint(*fields))


def test_a_piece_holds_its_selected_joined_notes_and_its_own_cards_marks() -> None:
    """A card marked on its title, with a joined note marked on its title and its
    instruction. Ticked, the piece holds the note as its row holds it (its tag, its marks and
    its card's place) and the card's own marks apart, its uncertain fields taking both in;
    unticked, it holds no note and its uncertain fields are the card's."""
    answer = shot(marked_essay("title"), marked_note("title", "instruction"))
    row = only_row(assembled("marks", answer))
    ticked = joined_piece("marks", True, answer)
    unticked = joined_piece("marks", False, answer)

    assert ticked.noted == row.joined
    assert [(source.marks, len(source.places)) for source in ticked.noted] == [
        (frozenset({"title", "instruction"}), 1)
    ]
    assert ticked.own_uncertain == frozenset({"title"})
    assert ticked.uncertain == frozenset({"title", "instruction"})
    assert unticked.noted == ()
    assert unticked.uncertain == frozenset({"title"})


def test_no_correction_answers_a_field_a_selected_joined_note_brought() -> None:
    """A title typed for the card answers the card's own unsure title, and answers nothing
    of a title its selected joined note brought, whether or not the card marks its title
    too."""
    typed = "Short essay on a saint"
    note_only = joined_piece("note", True, shot(essay(), marked_note("title")))
    both = joined_piece("both", True, shot(marked_essay("title"), marked_note("title")))
    card_only = joined_piece("card", True, shot(marked_essay("title"), marked_note()))
    unticked = joined_piece("both", False, shot(marked_essay("title"), marked_note("title")))

    assert [len(screenshot_save.noting(p, "title")) for p in (note_only, both)] == [1, 1]
    assert [len(screenshot_save.noting(p, "title")) for p in (card_only, unticked)] == [0, 0]
    assert not screenshot_save.fold_answers(note_only, "title", {note_only.key: {"title": typed}})
    assert not screenshot_save.fold_answers(both, "title", {both.key: {"title": typed}})
    assert screenshot_save.fold_answers(card_only, "title", {card_only.key: {"title": typed}})
    assert screenshot_save.fold_answers(unticked, "title", {unticked.key: {"title": typed}})


def test_a_confirmation_of_a_field_a_selected_joined_note_brought_has_a_subject_of_its_own() -> (
    None
):
    """The confirmation of a title a selected joined note marks is kept under the row and
    the field, then the tags of the selected notes that mark it: another subject than the
    card's own, which a note left unticked, or a ticked note that marks no title, keeps."""
    note_only = joined_piece("note", True, shot(essay(), marked_note("title")))
    both = joined_piece("both", True, shot(marked_essay("title"), marked_note("title")))
    card_only = joined_piece("card", True, shot(marked_essay("title"), marked_note()))
    unticked = joined_piece("both", False, shot(marked_essay("title"), marked_note("title")))

    for piece in (note_only, both):
        tags = [source.tag for source in piece.noted]
        subject = json.loads(screenshot_save.confirm_of(piece, "title"))
        assert subject == [piece.key, "title", tags]
        assert len(tags) == 1
    for piece in (card_only, unticked):
        assert json.loads(screenshot_save.confirm_of(piece, "title")) == [piece.key, "title"]
    assert screenshot_save.confirm_of(both, "title") != screenshot_save.confirm_of(
        unticked, "title"
    )


def test_a_joined_note_s_unsure_day_heading_is_found_under_the_name_its_question_asks() -> None:
    """A card under a day heading read with no doubt, and its joined note in another
    screenshot under the same day, that heading marked uncertain. The note's mark is its day
    heading. Joined to a due card, the question asks the due date; joined to an assigned
    card, the assigned date. Either names the teacher's note, a typed date does not answer
    it, and its confirmation is kept under the piece, the field as asked and the note's
    tag."""
    unsure_day = homework_answer(
        headings=[{"text": MONDAY, "y": 150, "uncertain": "faint"}],
        cards=[note("Religion 8", title=ESSAY_DUE)],
    )
    due = joined_piece("day", True, shot(formal("Religion 8", "Short essay", 200)), unsure_day)
    assigned = joined_piece("day", True, shot(essay()), unsure_day)
    due_typed = {review.dates_key(due.name): {"due": "2026-11-18"}}
    assigned_typed = {review.dates_key(assigned.name): {"assigned": "2026-11-17"}}
    due_asked = screenshot_page.confirm_question(due, "footer", {}, "fix-1")
    assigned_asked = screenshot_page.confirm_question(assigned, "heading", {}, "fix-1")

    for piece, field, typed in ((due, "footer", due_typed), (assigned, "heading", assigned_typed)):
        [source] = piece.noted
        assert source.marks == frozenset({"heading"})
        assert screenshot_save.confirm_fields(piece) == frozenset({field})
        assert screenshot_save.noting(piece, field) == (source,)
        assert not screenshot_save.fold_answers(piece, field, typed)
        assert json.loads(screenshot_save.confirm_of(piece, field)) == [
            piece.name,
            field,
            [source.tag],
        ]
    assert due_asked.legend == "The reader wasn't sure of the due date in this teacher's note."
    assert assigned_asked.legend == (
        "The reader wasn't sure of the assigned date (day heading) in this teacher's note."
    )
    assert (due_asked.fold, assigned_asked.fold) == ("", "")


def test_on_a_split_row_only_the_piece_its_note_joins_takes_the_subject_that_names_the_note() -> (
    None
):
    """A row answered "These are different assignments", its note listed on the Monday and
    marked on its title, ticked: the Monday piece's title confirmation names the note, and
    the Tuesday piece's is the row's own."""
    row, pieces = split_practice(
        shot(note("Math 8", title=PRACTICE_NOTE, uncertain=faint("title")))
    )
    by_day = {piece.reading.assigned_on: piece for piece in pieces if piece.reading is not None}
    monday, tuesday = by_day[date(2026, 11, 16)], by_day[date(2026, 11, 17)]

    assert [len(piece.noted) for piece in (monday, tuesday)] == [1, 0]
    assert json.loads(screenshot_save.confirm_of(monday, "title")) == [
        row.key,
        "title",
        [monday.noted[0].tag],
    ]
    assert json.loads(screenshot_save.confirm_of(tuesday, "title")) == [row.key, "title"]


def test_a_posted_confirmation_is_read_under_the_subject_its_page_asked() -> None:
    """Among the confirmations a post holds for one owner's field, the one that names joined
    notes is the one its page asked; with none that names notes, the owner's own subject,
    which is also given where the post holds no confirmation of the field."""
    own = screenshot_save.confirm_subject("piece", "heading")
    noted = json.dumps(["piece", "heading", ["a-tag"]], separators=(",", ":"))
    other = screenshot_save.confirm_subject("piece", "footer")

    assert screenshot_save.confirm_posted([own], "piece", "heading") == own
    assert screenshot_save.confirm_posted([own, noted, other], "piece", "heading") == noted
    assert screenshot_save.confirm_posted([noted], "piece", "heading") == noted
    assert screenshot_save.confirm_posted([other, "no subject"], "piece", "heading") == own
    assert screenshot_save.confirm_posted([], "piece", "heading") == own


@pytest.mark.parametrize(
    ("field", "named"),
    [
        ("course", "class"),
        ("title", "title"),
        ("instruction", "instructions"),
        ("footer", "due date"),
    ],
)
def test_a_note_brought_question_names_its_field_as_a_card_s_own_question_does(
    field: str, named: str
) -> None:
    """The legend of a question a selected joined note brought names the field as a card's
    own question names it, then the teacher's note, and points to no box. Where the card
    marks the field too, the card's own sentence comes first in the one legend. The box is
    the card's own question's, whose legend and pointer stand with the note unticked."""
    answer = shot(essay(), marked_note(field))
    beside = shot(marked_essay(field), marked_note(field))
    noted = screenshot_page.confirm_question(
        joined_piece("legend", True, answer), field, {}, "fix-1"
    )
    both = screenshot_page.confirm_question(
        joined_piece("legend", True, beside), field, {}, "fix-1"
    )
    own = screenshot_page.confirm_question(
        joined_piece("legend", False, beside), field, {}, "fix-1"
    )
    in_the_note = f"The reader wasn't sure of the {named} in this teacher's note."

    assert noted.legend == in_the_note
    assert both.legend == f"The reader wasn't sure of the {named}. {in_the_note}"
    assert (noted.fold, both.fold) == ("", "")
    assert own.legend == f"The reader wasn't sure of the {named}."
    assert own.fold == "fix-1"
    assert noted.options == both.options == own.options
    assert [label for _, label, _ in noted.options] == ["Confirm as read"]


# ------------------------------------------------------------------ the dates in play of a group

ESSAY_DATED, ESSAY_PLAIN = "Essay due November 20.", "Essay due November 20. Write an outline."
ESSAY_WEEKS = ("Monday 11/9/2026", "Monday 11/16/2026", "Monday 11/23/2026")
NOV_20, NOV_24, NOV_25, NOV_27 = (date(2026, 11, day) for day in (20, 24, 25, 27))
AS_READ = "as read"


def essay_weeks(words: str, *typed: date | None | str) -> list[Piece]:
    """The Essay note read under one Monday per value given, each piece with its due date as
    read (``AS_READ``) or as the family set or cleared it."""
    found = []
    for week, given in enumerate(typed):
        answer = shot(note("English 8", title=words), day=ESSAY_WEEKS[week])
        piece = note_piece(f"essay-week-{week}", answer)
        assert piece.due == (NOV_20 if words == ESSAY_DATED else None)
        found.append(piece if isinstance(given, str) else dataclasses.replace(piece, due=given))
    assert len({piece.name for piece in found}) == len(found)
    return found


def essay_holding(held: Piece, due: date | None) -> SavedRow:
    """The saved Essay, with this due date, holding ``held``'s note under its school day."""
    noted = review.note_of(held)
    assert noted is not None
    saved = SavedRow(
        "assignment-essay", "English 8", "Essay", due, None, held.words, noted=frozenset({noted})
    )
    assert review.holds_note(held, saved)
    return saved


def asked_and_written(
    members: list[Piece], saved: SavedRow | None, answer: date | None = None
) -> tuple[list[tuple[tuple[date, ...], bool]], date | None, bool]:
    """The due dates each due-date question offers with whether it offers keeping none, the
    due date written and whether every question is answered, the same for every order of the
    members, with ``answer`` given to each due-date question."""
    dest = ("new", "english 8", "essay", "1") if saved is None else ("id", saved.assignment_id)
    found = []
    for order in itertools.permutations(members):
        asked = [q for q in review.date_questions(dest, list(order), saved) if q.kind == "due"]
        answers = {} if answer is None else {("due", q.subject): answer.isoformat() for q in asked}
        due, _, ready = review.written_dates(list(order), saved, asked, answers)
        found.append(([(tuple(d for _, d in q.options), q.no_date) for q in asked], due, ready))
    assert all(each == found[0] for each in found), found
    return found[0]


@pytest.mark.parametrize(
    ("words", "saved_due", "typed", "offered", "written"),
    [
        pytest.param(ESSAY_DATED, None, (NOV_25, AS_READ), (NOV_20, NOV_25), None, id="held"),
        pytest.param(ESSAY_DATED, None, (AS_READ, NOV_25), None, NOV_25, id="later"),
        pytest.param(ESSAY_DATED, None, (NOV_25, NOV_24), (NOV_24, NOV_25), None, id="both"),
        pytest.param(ESSAY_PLAIN, None, (NOV_25, AS_READ), None, NOV_25, id="plain-held"),
        pytest.param(ESSAY_PLAIN, None, (AS_READ, NOV_25), None, NOV_25, id="plain-later"),
        pytest.param(ESSAY_PLAIN, None, (NOV_25, NOV_24), (NOV_24, NOV_25), None, id="plain-both"),
        pytest.param(
            ESSAY_PLAIN, NOV_20, (NOV_25, NOV_24), (NOV_20, NOV_24, NOV_25), NOV_20, id="saved-due"
        ),
        pytest.param(
            ESSAY_DATED,
            None,
            (NOV_25, AS_READ, NOV_27),
            (NOV_20, NOV_25, NOV_27),
            None,
            id="three",
        ),
        pytest.param(ESSAY_PLAIN, None, (AS_READ, AS_READ), None, None, id="no-date"),
        pytest.param(ESSAY_PLAIN, NOV_25, (AS_READ, AS_READ), None, NOV_25, id="saved-stands"),
    ],
)
def test_a_group_s_due_question_and_written_date_follow_the_dates_in_play_in_every_order(
    words: str,
    saved_due: date | None,
    typed: tuple[date | None | str, ...],
    offered: tuple[date, ...] | None,
    written: date | None,
) -> None:
    """Notes of two or three weeks going to the saved Essay that holds the first week's: a
    date the family set on any card is in play, the held card's included; a held note's own
    untouched date is not. Two or more dates in play are asked, the saved one first, with no
    choice of keeping none; one date in play is written with no question; while unanswered
    the saved date, or none, stands. Each answer is what is written. Every order of the
    members gives the same."""
    members = essay_weeks(words, *typed)
    saved = essay_holding(members[0], saved_due)

    asked, due, ready = asked_and_written(members, saved)

    assert asked == ([] if offered is None else [(offered, False)])
    assert (due, ready) == (written, offered is None)
    for answer in offered or ():
        assert asked_and_written(members, saved, answer) == (asked, answer, True)


@pytest.mark.parametrize(
    ("typed", "offered", "written"),
    [
        pytest.param((NOV_25, None), None, NOV_25, id="first"),
        pytest.param((None, NOV_25), None, NOV_25, id="second"),
        pytest.param((NOV_25, NOV_24), (NOV_24, NOV_25), None, id="both"),
        pytest.param((None, None), None, None, id="neither"),
    ],
)
def test_notes_going_to_a_new_assignment_use_the_same_dates_in_play_as_a_saved_one(
    typed: tuple[date | None, ...], offered: tuple[date, ...] | None, written: date | None
) -> None:
    """Two notes that set no date going to one new assignment: a family date on either card
    is the one date in play and is written with no question, whichever member comes first;
    two different dates are asked and nothing is written until one is answered."""
    members = essay_weeks(ESSAY_PLAIN, *typed)

    asked, due, ready = asked_and_written(members, None)

    assert asked == ([] if offered is None else [(offered, False)])
    assert (due, ready) == (written, offered is None)
    for answer in offered or ():
        assert asked_and_written(members, None, answer) == (asked, answer, True)


def test_the_dates_in_play_name_the_saved_date_first_and_leave_out_a_held_note_s_own() -> None:
    """The dates in play of a destination: the saved assignment's date as saved, then each
    card date in order, a family date on the held card among them and the held note's own
    untouched date left out."""
    held, later = essay_weeks(ESSAY_DATED, AS_READ, NOV_25)
    typed_held, as_read = essay_weeks(ESSAY_DATED, NOV_25, AS_READ)

    assert review.dates_in_play([held, later], essay_holding(held, None)) == (
        ("piece_date", NOV_25),
    )
    assert review.dates_in_play([as_read, typed_held], essay_holding(typed_held, NOV_24)) == (
        ("as_saved", NOV_24),
        ("piece_date", NOV_20),
        ("piece_date", NOV_25),
    )
    assert review.dates_in_play([held, later], None) == (
        ("piece_date", NOV_20),
        ("piece_date", NOV_25),
    )
    assert review.dates_in_play([later, held], None) == review.dates_in_play([held, later], None)
    assert review.dates_in_play([typed_held, as_read], essay_holding(typed_held, NOV_24)) == (
        review.dates_in_play([as_read, typed_held], essay_holding(typed_held, NOV_24))
    )


@pytest.mark.parametrize(
    ("saved_due", "typed", "written"),
    [
        pytest.param(NOV_20, NOV_25, NOV_25, id="typed-over-a-saved-date"),
        pytest.param(NOV_20, None, None, id="cleared"),
        pytest.param(None, NOV_25, NOV_25, id="typed-where-none-is-saved"),
        pytest.param(NOV_20, AS_READ, NOV_20, id="untouched"),
    ],
)
def test_a_lone_held_card_writes_the_date_the_family_set_on_it_with_no_question(
    saved_due: date | None, typed: date | None | str, written: date | None
) -> None:
    """One card the saved Essay already holds, alone: the date the family typed or cleared on
    it is written with no due-date question, whatever the saved date; untouched, the saved
    date stands."""
    [card] = essay_weeks(ESSAY_DATED, typed)
    saved = essay_holding(card, saved_due)

    assert asked_and_written([card], saved) == ([], written, True)


def test_a_lone_note_s_own_date_on_an_undated_assignment_is_asked_beside_keeping_none() -> None:
    """One later week's note that sets its own date, going to the saved Essay with no due
    date: the due date is asked with that date beside keeping no due date, and nothing is
    written while it is open."""
    held, later = essay_weeks(ESSAY_DATED, AS_READ, AS_READ)
    saved = essay_holding(held, None)

    assert asked_and_written([later], saved) == ([((NOV_20,), True)], None, False)
    assert asked_and_written([held, later], saved) == ([((NOV_20,), True)], None, False)


def test_a_due_date_answer_s_digest_names_the_set_it_was_chosen_among_in_any_order() -> None:
    """The digest a due-date answer is stored with is of the answers offered beside it: the
    same in any order of them, another once a date joins, leaves or changes."""
    offered = ["2026-11-20", "2026-11-25"]

    assert review.offered_digest(offered) == review.offered_digest(reversed(offered))
    assert review.offered_digest(offered) != review.offered_digest([*offered, "2026-11-27"])
    assert review.offered_digest(offered) != review.offered_digest(offered[:1])
    assert review.offered_digest(offered) != review.offered_digest(["2026-11-20", "2026-11-27"])
    assert review.offered_digest(["none", "2026-11-20"]) != review.offered_digest(["2026-11-20"])


# ------------------------------------------------------------------ the school days a Save links

NOV_16, NOV_23 = date(2026, 11, 16), date(2026, 11, 23)


def essay_preview(members: list[Piece], saved: SavedRow | None) -> review.PreviewEntry:
    """The one preview entry of these cards sent together to the saved assignment, or to one
    new assignment where none is given, the same for every order of the cards."""
    rows = {} if saved is None else {saved.assignment_id: saved}
    choice: dict[str, object] = {"new": 1} if saved is None else {"existing": saved.assignment_id}
    found = []
    for order in itertools.permutations(members):
        mapping = {p.name: review.beside_listed(p, choice, rows) for p in order}
        checked = review.validate(list(order), mapping, rows, [], {}, {})
        [entry] = review.preview(checked, list(order), mapping, rows, {}, (), {})
        found.append(entry)
    assert all(each == found[0] for each in found), found
    return found[0]


def also_holding(saved: SavedRow, piece: Piece) -> SavedRow:
    """The saved assignment holding this piece's note under its school day as well."""
    noted = review.note_of(piece)
    assert noted is not None
    return dataclasses.replace(saved, noted=saved.noted | {noted})


def test_a_preview_names_each_school_day_saving_links_to_the_saved_assignment() -> None:
    """A note whose words the saved assignment keeps under another school day is linked by
    the Save: the preview names that note's school day, each day once and in date order for a
    group, and the Save writes something. A note the assignment holds under its own day
    links nothing and its Save writes nothing; notes going to a new assignment link nothing."""
    first, second, third = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ, AS_READ)
    saved = essay_holding(first, None)

    assert essay_preview([second], saved).links == (NOV_16,)
    assert not essay_preview([second], saved).writes_nothing
    assert essay_preview([third, second], saved).links == (NOV_16, NOV_23)
    assert essay_preview([first, second], saved).links == (NOV_16,)
    assert not essay_preview([first, second], saved).writes_nothing
    assert essay_preview([first, second, third], saved).links == (NOV_16, NOV_23)
    assert essay_preview([first], saved).links == ()
    assert essay_preview([first], saved).writes_nothing
    assert essay_preview([second], also_holding(saved, second)).links == ()
    assert essay_preview([second], also_holding(saved, second)).writes_nothing
    assert essay_preview([first, second], also_holding(saved, second)).writes_nothing
    assert essay_preview([first, second], None).links == ()
    assert not essay_preview([first, second], None).writes_nothing


def test_a_card_with_no_school_day_to_link_keeps_its_signed_preview() -> None:
    """The digest of a card whose Save links no school day holds no fact about links: a card
    from the school's own list as a new assignment and on its saved assignment, a note its
    saved assignment holds, and two notes going to one new assignment each keep the literal
    digest pinned here. A card that links a day is signed with the day, so its digest differs
    from the same card's once the assignment holds that day."""
    worksheet = note_piece("worksheet", shot(formal("Humanities 8", "Worksheet 3", 200)))
    kept = SavedRow(
        "assignment-worksheet-3",
        "Humanities 8",
        "Worksheet 3",
        worksheet.due,
        None,
        worksheet.words,
    )
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    saved = essay_holding(first, None)

    assert [
        essay_preview([worksheet], None).digest,
        essay_preview([worksheet], kept).digest,
        essay_preview([first], saved).digest,
        essay_preview([first, second], None).digest,
    ] == [
        "e662df57617b93aece390743ef6375779bb8734b3c3bb181754068f17e014345",
        "5af45e2cf692c6c71ed69aa02ccbf4fc0ad97d18715e983e077be101f01f46d4",
        "e7e7d42a6c38e516391919b479a86236f13d5c5cf4e4a23bc6c53406199a907e",
        "1c65e1ee6661c24e914e797f63bf947926d26a93ea13273e7c806f7ea02458a8",
    ]
    linking = essay_preview([second], saved)
    assert linking.digest != essay_preview([second], also_holding(saved, second)).digest


def test_the_link_line_names_one_school_day_or_several_with_and_before_the_last() -> None:
    """The card's line for a Save that links notes to a saved assignment names the note's
    school day and the assignment's title; two days are joined by "and", three or more are
    listed with "and" before the last."""
    assert screenshot_page.link_line("Essay", (NOV_16,)) == (
        "Saving will link the note for Monday, November 16 to Essay."
    )
    assert screenshot_page.link_line("Essay", (NOV_16, NOV_23)) == (
        "Saving will link the notes for Monday, November 16 and Monday, November 23 to Essay."
    )
    assert screenshot_page.link_line("Essay", (date(2026, 11, 9), NOV_16, NOV_23)) == (
        "Saving will link the notes for Monday, November 9, Monday, November 16 and "
        "Monday, November 23 to Essay."
    )


def test_a_note_two_saved_assignments_hold_under_its_own_day_asks_which_homework_it_is() -> None:
    """How a note card's destination question is named. One saved assignment holding the note
    under the card's own school day is that occurrence, saved already: "where it goes", also
    beside another that keeps the words under another day. Two or more holding it ask which
    homework it is. With none holding it, one earlier occurrence asks whether it is the same
    homework and several ask which."""
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    saved = essay_holding(first, None)
    twin = dataclasses.replace(saved, assignment_id="assignment-essay-twin")
    one = {saved.assignment_id: saved}
    two = {**one, twin.assignment_id: twin}
    one_holds_the_later = {**one, twin.assignment_id: also_holding(twin, second)}

    assert screenshot_page.destination_question(first, one, 1) == "destination"
    assert screenshot_page.destination_question(first, two, 2) == "which_homework"
    assert screenshot_page.destination_question(second, one, 1) == "same_homework"
    assert screenshot_page.destination_question(second, two, 2) == "which_homework"
    assert screenshot_page.destination_question(second, one_holds_the_later, 2) == "destination"
    assert screenshot_page.destination_question(first, one_holds_the_later, 2) == "which_homework"


def test_a_preview_names_every_day_a_save_remembers_where_it_adds_the_words_first() -> None:
    """Notes going to a saved assignment that keeps none of their words: the Save adds the words
    and the preview names each note's school day, in date order, as the assignment keeps them
    after it."""
    first, second, third = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ, AS_READ)
    bare = dataclasses.replace(essay_holding(first, None), words=frozenset(), noted=frozenset())

    def found(*members: Piece) -> tuple[date, ...]:
        days = {review.linked_days(order, bare) for order in itertools.permutations(members)}
        assert len(days) == 1
        return days.pop()

    assert found(first) == (date(2026, 11, 9),)
    assert found(second, third) == (NOV_16, NOV_23)
    assert found(first, second, third) == (date(2026, 11, 9), NOV_16, NOV_23)


def test_a_saved_assignment_of_another_class_holds_a_note_only_where_it_was_read_there() -> None:
    """A saved assignment of another class that keeps the note's words: the preview names the
    note's school day, also the one the words were first read under, until that day is
    remembered with the note's class. Then the note is held, another week of it is an earlier
    occurrence, and the same words and day in a third class are neither."""
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    history = dataclasses.replace(essay_holding(first, None), course="History 8")
    linked = dataclasses.replace(
        history, read_in=frozenset({(ESSAY_PLAIN, date(2026, 11, 9), "English 8")})
    )
    religion = note_piece(
        "third", shot(note("Religion 8", title=ESSAY_PLAIN), day="Monday 11/9/2026")
    )

    assert review.linked_days([first], history) == (date(2026, 11, 9),)
    assert review.linked_days([second], history) == (NOV_16,)
    assert not review.holds_note(first, history)
    assert not review.lists_row(first, history)
    assert review.linked_days([first], linked) == ()
    assert review.holds_note(first, linked)
    assert review.earlier_occurrence(second, linked)
    assert not review.holds_note(second, linked)
    assert not review.lists_row(religion, linked)
    assert review.linked_days([religion], linked) == (date(2026, 11, 9),)


def ticked_card(words: str, day: str = MONDAY) -> Piece:
    """The school's "Essay" card, due 11/20/2026, under this day, with a teacher's note of these
    words beneath it ticked."""
    card = formal("English 8", "Essay", 200) | {"footer": "Due (11/20/2026)"}
    images = stored("ticked", shot(card, note("English 8", title=words, y_top=300), day=day))
    [row] = homework_assembly(images, now=NOW).rows
    ticks = {(row.key, note_tag(task)) for task in row.reading.joined_notes}
    assert len(ticks) == 1
    [piece], _, _ = review.pieces_from(images, {}, frozenset(), NOW, {}, {}, ticks)
    return piece


@pytest.mark.parametrize("words", [ESSAY_DATED, ESSAY_PLAIN], ids=["title-and-date", "more"])
def test_a_ticked_joined_note_lands_with_its_words_and_school_day(words: str) -> None:
    """A card with a ticked joined note brings the note's words as a school instruction, also
    where they say no more than its title and due date, under the note's own school day, and
    the preview names that day where the saved assignment keeps it under none."""
    card = ticked_card(words)
    [first] = essay_weeks(words, AS_READ)
    saved = essay_holding(first, NOV_20)

    assert card.words == {words}
    assert card.reading is not None
    assert [(seen.text, seen.card_day) for seen in card.reading.instructions] == [(words, NOV_16)]
    assert review.linked_days([card], saved) == (NOV_16,)
    assert review.linked_days([card], None) == ()
    holding = dataclasses.replace(saved, noted=saved.noted | {(words, NOV_16)})
    assert review.linked_days([card], holding) == ()


def test_a_note_card_s_choices_name_the_linked_assignments_beside_the_listed_ones() -> None:
    """Each destination of a note's card names every saved assignment the card lists and every
    one saved before under its name: a choice made beside another set does not stand, the
    move to a new assignment names them too, and a card from the school's own list names none."""
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    saved = essay_holding(first, None)
    grammar = SavedRow(
        "assignment-grammar", "English 8", "Grammar Practice", NOV_20, None, frozenset()
    )
    rows = {row.assignment_id: row for row in (saved, grammar)}
    picks = [review.EarlierPick("English 8", "Essay", grammar.assignment_id, 1)]
    alone = review.beside_listed(second, {"new": 1}, rows)
    both = review.beside_listed(second, {"new": 1}, rows, picks)

    assert alone["beside"] == [saved.assignment_id]
    assert both["beside"] == sorted(rows)
    assert review.stands_beside(second, both, rows, picks)
    assert not review.stands_beside(second, alone, rows, picks)
    assert not review.stands_beside(second, both, rows)
    offered = review.entries(second, [second], rows, picks, {})
    values = [json.loads(entry.value) for entry in offered if entry.value]
    assert len(values) == 3
    assert all(review.stands_beside(second, value, rows, picks) for value in values)
    listed = note_piece("essay-card", shot(formal("English 8", "Essay", 200)))
    assert review.beside_listed(listed, {"new": 1}, rows, picks) == {"new": 1}
    assert review.stands_beside(listed, {"new": 1}, rows, picks)


def test_a_new_slot_is_numbered_after_a_choice_made_beside_a_linked_assignment() -> None:
    """Two weeks of the note with Grammar Practice linked to their name, one of them sent to the
    first new assignment as its card offers it: that choice stands, so the next new slot is the
    second. One made before Grammar Practice was linked uses no slot."""
    second, third = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    grammar = SavedRow(
        "assignment-grammar", "English 8", "Grammar Practice", NOV_20, None, frozenset()
    )
    rows = {grammar.assignment_id: grammar}
    picks = [review.EarlierPick("English 8", "Essay", grammar.assignment_id, 1)]
    stands = {second.name: review.beside_listed(second, {"new": 1}, rows, picks)}
    before = {second.name: review.beside_listed(second, {"new": 1}, rows)}
    both = [second, third]

    assert review.fresh_slots(both, stands, third.pair, 1, rows, picks) == [2]
    assert review.fresh_slots(both, before, third.pair, 1, rows, picks) == [1]
    assert review.slots_shown(both, stands, rows, picks) == [1, 2, 3]
    assert review.slots_shown(both, before, rows, picks) == [1, 2]


def class_typed(piece: Piece, course: str) -> Piece:
    """The piece with another class typed on its card, as read before that."""
    return dataclasses.replace(piece, course=course)


def test_a_corrected_note_s_day_is_linked_once_until_both_its_classes_are_recorded() -> None:
    """A note read as English 8 with "History 8" typed, going to a saved assignment of either
    class or of a third: its day is named once while the record has it for neither class or for
    one of the two, and no more once it has both."""
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    typed = class_typed(second, "History 8")
    words = second.words
    saved = essay_holding(first, None)
    for own in ("English 8", "History 8", "Religion 8"):
        row = dataclasses.replace(saved, course=own)
        read, shown = (
            dataclasses.replace(row, noted=row.noted | {(ESSAY_PLAIN, NOV_16)})
            if own == course
            else dataclasses.replace(row, read_in=frozenset({(ESSAY_PLAIN, NOV_16, course)}))
            for course in ("English 8", "History 8")
        )
        both = dataclasses.replace(
            row, noted=read.noted | shown.noted, read_in=read.read_in | shown.read_in
        )
        assert words == {ESSAY_PLAIN}
        assert [review.linked_days([typed], each) for each in (row, read, shown, both)] == [
            (NOV_16,),
            (NOV_16,),
            (NOV_16,),
            (),
        ]
        assert [review.holds_note(typed, each) for each in (row, read, shown, both)] == [
            False,
            False,
            True,
            True,
        ]


def test_a_corrected_note_s_question_is_named_by_who_holds_it_for_either_class() -> None:
    """A note read as History 8 with "English 8" typed. Where no saved assignment holds its day
    for either class, an earlier week asks whether it is the same homework. One that holds it
    for a class of its own is that occurrence, so the card keeps "where it goes"; with several,
    it asks which, unless one alone holds it for the class the card shows. Only that one is ever
    chosen by itself."""
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    answer = shot(note("History 8", title=ESSAY_PLAIN), day=ESSAY_WEEKS[1])
    typed = class_typed(note_piece("misread", answer), "English 8")
    earlier = essay_holding(first, None)
    as_read = dataclasses.replace(earlier, read_in=frozenset({(ESSAY_PLAIN, NOV_16, "History 8")}))
    own = dataclasses.replace(
        also_holding(earlier, second), assignment_id="assignment-essay-english"
    )
    history = dataclasses.replace(own, assignment_id="assignment-essay-history", course="History 8")
    twin = dataclasses.replace(history, assignment_id="assignment-essay-history-2")
    english_twin = dataclasses.replace(own, assignment_id="assignment-essay-english-2")

    def named(*saved: SavedRow) -> tuple[str, list[str]]:
        rows = {row.assignment_id: row for row in saved}
        listed = len(review.listed(typed, rows.values()))
        chosen = review.defaults(
            [typed], {typed.pair: [typed]}, rows, [], {}, lambda piece, target: True
        )
        ids = [str(review.assignment_of(value)) for value in chosen.values()]
        return screenshot_page.destination_question(typed, rows, listed), ids

    assert named(earlier) == ("same_homework", [])
    assert named(as_read) == ("destination", [])
    assert named(history) == ("destination", [])
    assert named(history, twin) == ("which_homework", [])
    assert named(own, history) == ("destination", [own.assignment_id])
    assert named(own, english_twin) == ("which_homework", [])


def test_a_note_is_known_by_the_class_read_alone_where_the_class_typed_is_not_recorded() -> None:
    """A note read as English 8 with a class typed on its card, and a saved assignment with its day
    recorded for neither class, one of them or both, the assignment of either class or a third:
    only the class it was read under alone makes what a page chose by itself stale. A card with the
    class it was read under, spaced otherwise too, never does."""
    first, second = essay_weeks(ESSAY_PLAIN, AS_READ, AS_READ)
    saved = essay_holding(first, None)
    found = {}
    for own in ("English 8", "History 8", "Religion 8"):
        row = dataclasses.replace(saved, course=own)
        read, shown = (
            dataclasses.replace(row, noted=row.noted | {(ESSAY_PLAIN, NOV_16)})
            if own == course
            else dataclasses.replace(row, read_in=frozenset({(ESSAY_PLAIN, NOV_16, course)}))
            for course in ("English 8", "History 8")
        )
        both = dataclasses.replace(
            row, noted=read.noted | shown.noted, read_in=read.read_in | shown.read_in
        )
        for typed in ("History 8", "English 8", "English  8"):
            noted = review.own_note(class_typed(second, typed))
            found[own, typed] = [
                review.known_as_read_alone(noted, each) for each in (row, read, shown, both)
            ]

    for (own, typed), known in found.items():
        assert known == [False, typed == "History 8", False, False], (own, typed)
    assert review.own_note(dataclasses.replace(second, reading=None)) == ()
    assert not review.known_as_read_alone((), saved)
