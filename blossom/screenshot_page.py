# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The screenshot review as a parent reads it: each group of what saving adds as her week's
card, each card going there with its source, its corrections and its questions, and the
group's refusals and offers.

Everything here is worked out from the review's state, which the save works from too, so the
page and the save agree. A preselected destination is shown checked and is never stored until
a press posts it; a Type is never preselected, and the line under it says what saving does
with it as Save does. Every box of "Correct what was read" holds its field's whole current
value. Every sentence the review's rows can show is in this module, in one place.
"""

import base64
import dataclasses
import hashlib
import hmac
import json
import zlib
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date, datetime
from typing import Final, NamedTuple

from blossom.grades.draft import folded
from blossom.intake import spoken_day
from blossom.reconciliation import SourceChannel
from blossom.school_instructions import to_wire
from blossom.screenshot_review import (
    JOINED,
    KINDS,
    UNJOINED,
    ChangeTold,
    Corrections,
    DateQuestion,
    Destination,
    Offer,
    Piece,
    PreviewEntry,
    Refusal,
    SavedRow,
    UnitCheck,
    Validation,
    dates_key,
    dest_key,
    dest_kind,
    earlier_occurrences,
    facts,
    field_most,
    holds_note,
    joined_subject,
    kind_question,
    offers,
    reference,
    same_answer,
    settles_due,
    subject_for,
    title_holder,
    typed_day,
    typed_titles,
    unit_name,
    value_json,
    value_of,
    wordless_field,
)
from blossom.screenshot_save import (
    PIECE_FIELDS,
    ReviewState,
    asked_as,
    box_owners,
    confirm_fields,
    confirm_of,
    confirm_owner,
    confirm_subject,
    fold_answers,
    instruction_answer,
    name_scope,
    note_on_its_own_card,
    noting,
    own_carried,
    own_unsure_words,
    own_wordless,
    read_digest,
    unit_digests,
    unreadable_dates,
)
from blossom.screenshots import (
    CardPlace,
    HomeworkReading,
    ScreenshotRow,
    UnreadCard,
    homework_assembly,
    note_tag,
)
from blossom.stores.import_drafts import TOKEN_SHAPE, ImageState, StoredReading
from blossom.teacher_notes import Milestone, NoteTask

SAID: Final = {
    "status": (
        "Save review for later keeps your choices and your corrections. Keep these answers "
        "keeps your choices; where a card goes is asked again if you come back before saving "
        "its corrections. Save selected homework saves the ticked assignments with your "
        "corrections."
    ),
    "preselected": "Suggested choice. You can change it.",
    "not_saved_yet": "Not saved yet.",
    "find": "Find under another name\u2026",
    "no_words": "no instructions",
    "no_assigned": "no assigned date",
    "no_due": "no due date",
    "has_words": "Has this card's words",
    "lacks_words": "Doesn't have this card's words",
    "no_new_words": "No new words.",
    "nothing_new": "Nothing new is written.",
    "stays_open": "It stays open.",
    "choose_each": "Choose where each card goes.",
    "choose_again": "A choice here isn't offered any more; choose again.",
    "use_change": "Use this change",
    "both_go": (
        "{cards} both go to {dest}: change where one of them goes before this group can be saved."
    ),
    "all_go": (
        "{days} all go to {dest} One of those days can stay there. Choose a separate assignment "
        "for each of the others before this group can be saved."
    ),
    "kept_earlier": (
        "These suggestions are based on the choices Blossom kept earlier for this group."
    ),
    "changes_below": "Go to the changes Blossom offers for these days.",
    "sends": "Sends {card} to {dest}.",
    "leave": "Leave this group unsaved",
    "split": "These show different assigned days. Choose one:",
    "split_apart": "These are different assignments",
    "none_apply": "None of these apply",
    "confirm": "Confirm as read",
    "homework": "Homework",
    "task": "Task",
    "type": "Homework or task?",
    "type_helper": "Task: a form to sign, supplies to bring, or similar.",
    "due_differs": "Its due line and its day heading name different dates. Which due date does "
    "Blossom use?",
    "joined_note": "The teacher's note for {day} also says: {words}",
    "joined_tick": "Add this note to the assignment",
    "joined_sent_twice": "This tick was sent twice with different answers. Choose one.",
    "joined_leave": "Don't add it",
    "box_twice": "This box was sent twice with different answers: {sent}. Enter one.",
    "answer_twice": "This was sent twice with different answers: {sent}. Choose one.",
    "empty_no_due": "No due date",
    "empty_as_read": "The date as read: {day}",
    "empty_remove": "Remove these instructions",
    "empty_no_words": "No instructions",
    "joined_dates": "Due date on this review: {due}. The teacher's note for {day} says {noted}.",
    "joined_undated": "No due date on this review. The teacher's note for {day} says {noted}.",
    "note_day": "From the teacher's note for {day}.",
    "note_open": "The note doesn't settle a due date.",
    "note_could_mean": "It could mean {days}.",
    "note_names": "It names {days}.",
    "note_mentions": "The note mentions {day}. The due date is unclear.",
    "note_milestone_one": "The note gives a possible date for {words}: {day}.",
    "note_milestone_two": "The note gives two possible dates for {words}: {first} or {second}.",
    "note_milestone_many": "The note gives possible dates for {words}: {days} or {last}.",
    "note_one_assignment": "Blossom read this as one assignment. Check its due date and add any "
    "missing assignments separately.",
    "too_long": "Keep the {named} to {most:,} characters or fewer.",
    "nothing": "none",
    "lost_correction": "This card's corrections changed since you chose, so choose where it goes "
    "again.",
    "where": "Where it goes",
    "same_homework": "Is this the same homework?",
    "which_homework": "Which homework is this?",
    "unsure": "The reader wasn't sure of the {named}.",
    "unsure_note": "The reader wasn't sure of the {named} in this teacher's note.",
    "note_place": " and the teacher's note in {place}",
    "correct_it": "or correct it under",
    "fold": "Correct what was read",
    "said_fold": "What the screenshot said",
    "source": "From screenshot {shot}, card {card}",
    "wordless_box": "Instructions on screenshot {shot}, card {card}",
    "read_as": "read as {title}",
    "view": "View screenshot",
    "due_hint": "Choose which due date applies above, or type the right one.",
    "assigned_hint": "Leave it empty to keep the date as read.",
    "no_assigned_given": "No assigned date was given",
    "both": "Choose an assigned date or No assigned date was given, not both.",
    "conflict": "Choose these instructions or None of these apply, not both.",
    "not_carried": (
        "Some of your choices can't be shown on this page. Check the review before trying again."
    ),
    "not_selected": "Your choice for {card} isn't selected on this page.",
    "not_selected_as": 'Your choice for {card} isn\'t selected on this page: "{destination}".',
    "unreadable": "The date given was \u201c{value}\u201d, which is not a date Blossom can read.",
    "new_assignment": "New assignment.",
    "already": "Already saved. Nothing new is written.",
    "left_as_saved": "This note leaves the saved assignment unchanged.",
    "updates": "Updates {title}.",
    "new_title": "Its title becomes “{title}”.",
    "titles_differ": "Different titles were typed for this assignment: {titles}. Type one title "
    "on these cards.",
    "title_taken": "Another saved assignment already has the title “{title}”. Choose that "
    "assignment or change the title.",
    "title_twice": "The title “{title}” was typed for two saved assignments of this "
    "class. Change the title on one of them.",
    "title_beside_new": "A new assignment in this review would have the same class, dates and "
    "title “{title}”. Change this title or where that card goes.",
    "no_assigned_line": "No assigned date.",
    "no_due_line": "No due date",
    "choose_first": "Choose where it goes first.",
    "kind_first": "Answer \u201cHomework or task for {label}?\u201d first.",
    "typing_lost": "Typed corrections aren't kept by this button; use Save review for later first.",
    "tick_one": "Save this assignment",
    "tick_many": "Save these assignments",
    "may_be_homework": "Notes that may be homework",
    "may_be_homework_helper": "These start unselected. Select any that are homework.",
    "no_homework": "Notes with no homework",
    "no_homework_helper": "The school's note says no homework is assigned. These start unselected.",
}
"""The fixed sentences and labels of the review's rows. The headings and helpers of the notes
that may be homework and the notes with no homework are the School text review's words."""

NEEDED: Final = {
    "course": "A class is needed.",
    "title": "A title is needed.",
    "due": "A due date is needed.",
}
"""What a cleared box that can't be empty says beneath it."""

BOX_LABELS: Final = {
    "course": "Class",
    "title": "Title",
    "instruction": "Instructions",
    "due": "Due date",
    "assigned": "Assigned date",
}
"""Each box of "Correct what was read", by field."""

BOX_NAMED: Final = {
    "course": "class",
    "title": "title",
    "instruction": "instructions",
    "due": "due date",
    "assigned": "assigned date",
}
"""How a box's field is named in "Keep the {named} to {most} characters or fewer."."""

KIND_WORD: Final = {"HOMEWORK": "homework", "TASK": "a task"}
"""A kind as a line says it."""

TYPE_LINE: Final = {
    "suggested": "Saving now: {kind}, suggested from the title.",
    "saved": "Saving now: {kind}, as saved.",
    "chosen": "Saving now: {kind}, your choice.",
    "chosen_for": "Saving now: {kind}, chosen for {card}.",
}
"""The line under a row's Type, by where the kind Save writes comes from."""

ANOTHER_TITLE: Final = "Saved under another title; this card reads {title}"
"""The fact beside a saved assignment listed because it may be the card's under the title the
family gave it (``saved_under_another_title``): the title as read, beside the saved one."""

KIND_LINE: Final = {
    "suggested": "Saved as {kind}, as suggested.",
    "saved": "Stays {kind}, as saved.",
    "chosen": "Saved as {kind}.",
}
"""The preview's kind line, by where the kind Save writes or keeps comes from."""

CHANGE_SAID: Final = {
    "cleared": "Your screenshots changed, so these rows' answers were cleared: {labels}. Answer "
    "them again.",
    "copies": "Blossom can't tell which of these identical cards is which after the change, so "
    "their answers were cleared.",
    "carried": "Your screenshots changed. {label} is still left unsaved, as you chose for these "
    "cards.",
    "asked": "Your screenshots changed. {label} now has cards you hadn't left unsaved, so it asks "
    "again. You can leave it unsaved again.",
    "name": "Your screenshots changed, so confirm again that these are her homework.",
    "carried_more": "Your screenshots changed. {count} more rows are still left unsaved, as you "
    "chose for their cards.",
    "asked_more": "Your screenshots changed. {count} more rows now have cards you hadn't left "
    "unsaved, so they ask again. You can leave them unsaved again.",
    "carried_more_one": "Your screenshots changed. 1 more row is still left unsaved, as you chose "
    "for its cards.",
    "asked_more_one": "Your screenshots changed. 1 more row now has cards you hadn't left "
    "unsaved, so it asks again. You can leave it unsaved again.",
    "cleared_count": "Your screenshots changed, so {count} rows' answers were cleared. Answer "
    "them again.",
    "cleared_count_one": "Your screenshots changed, so 1 row's answers were cleared. Answer them "
    "again.",
    "carried_count": "Your screenshots changed. {count} rows are still left unsaved, as you chose "
    "for their cards.",
    "carried_count_one": "Your screenshots changed. 1 row is still left unsaved, as you chose for "
    "its cards.",
    "asked_count": "Your screenshots changed. {count} rows now have cards you hadn't left "
    "unsaved, so they ask again. You can leave them unsaved again.",
    "asked_count_one": "Your screenshots changed. 1 row now has cards you hadn't left unsaved, so "
    "it asks again. You can leave it unsaved again.",
}
"""What the page after a change of screenshots says of the answers it cleared, the rows left
unsaved it kept or asks about again, how many more of those it doesn't name, and a confirmation
of her homework it cleared; and, where a list names no row, how many rows it holds."""
NAMED_MOST: Final = 3
"""How many rows each line after a change of screenshots names when more than one more would
follow."""
NAMED_STEPS: Final = (3, 2, 1, 0)
"""How many rows each list of the lines after a change of screenshots names, tried in turn by
the note that carries them until it is small enough for a browser to keep: at one, one row and
the count of the rest; at none, the counts alone."""

type NoteLine = str | ChangeTold
"""A line of what a press says: a sentence, or a change of screenshots' report, said as its
sentences once the note that carries it knows how many rows each list can name."""

OPEN_NAMES: Final = {
    "due": "the due date",
    "assigned": "the assigned date",
    "kind": "homework or task",
    "instructions": "which instructions apply",
    "confirm": "a field the reader wasn't sure of",
    "name": "the student name",
    "due_read": "which due date Blossom uses",
    "title": "which title to use",
    "destination": "where it goes",
    "same_homework": "whether this is the same homework",
    "which_homework": "which homework this is",
}
"""How the preview names each question still open."""

DESTINATION_LEGENDS: Final = {
    "destination": SAID["where"],
    "same_homework": SAID["same_homework"],
    "which_homework": SAID["which_homework"],
}
"""The legend over a piece's destinations, by how its question is named: where it goes, or, for
a teacher's note that lists an earlier occurrence, whether it is the same homework."""

OCCURRENCE_QUESTIONS: Final = frozenset({"same_homework", "which_homework"})
"""The names of the question a teacher's note asks where it lists an earlier occurrence."""

FIELD_NAMES: Final = {
    "badge": "due or assigned label",
    "course": "class",
    "title": "title",
    "instruction": "instructions",
    "footer": "due date",
    "heading": "assigned date (day heading)",
}
"""How an uncertain field is named in "The reader wasn't sure of the {field}."."""


def day_text(day: date | None) -> str:
    """A day as the review's rows say it: "Wed 10/14"."""
    return "" if day is None else f"{day:%a} {day.month}/{day.day}"


def long_day(day: date) -> str:
    """A day as her week's card says it: "Thursday, October 8"."""
    return f"{day:%A, %B} {day.day}"


def card_text(places: Mapping[str, int], card: CardPlace) -> str:
    """Where a card was read: "screenshot 2, card 1"."""
    return f"screenshot {places.get(card.sha256, 0)}, card {card.place + 1}"


def piece_text(places: Mapping[str, int], piece: Piece) -> str:
    """A piece as its legend and the preview name it, by its cards' places."""
    where = "; ".join(card_text(places, c) for c in piece.cards) or "a card"
    day = f", assigned {day_text(piece.assigned)}" if piece.split and piece.assigned else ""
    return f"{piece.title} ({where}{day})"


def box_key(key: str, field: str) -> str:
    """The key ``cards_named`` names one box of a row by, apart from its row's other boxes."""
    return json.dumps([key, field], separators=(",", ":"))


def cards_named(state: ReviewState, places: Mapping[str, int]) -> dict[str, str]:
    """Each key a post names a box by, with the card the form draws that box for: a piece's dates
    by the piece, a row's text by its first card on the page, a row set aside by its title and
    places. On a row with several pieces, an Instructions box that belongs to one piece alone
    (``screenshot_save.box_owners``), as each day's own words do on a row answered "These are
    different assignments", is also named by that piece, under the key of the box itself
    (``box_key``); one several pieces share, or that no piece is found for, has only its row's
    name."""

    def drawn_first(piece: Piece) -> tuple[bool, int, int, str]:
        cards = [(places.get(c.sha256, 0), c.place) for c in piece.cards] or [(0, 0)]
        return (piece.name in state.saved, *min(cards), piece.name)

    out = {
        row.key: f"{row.reading.title} ("
        + ("; ".join(card_text(places, c) for c in row.sources) or "a card")
        + ")"
        for row in state.every_row
    }
    rows: dict[str, list[Piece]] = {}
    for piece in sorted(state.pieces, key=drawn_first, reverse=True):
        out[piece.key] = out[dates_key(piece.name)] = piece_text(places, piece)
        rows.setdefault(piece.key, []).append(piece)
    owners = box_owners(state)
    for key, pieces in rows.items():
        if len(pieces) < 2:
            continue
        texts = max((len(p.as_read.texts) for p in pieces if p.as_read is not None), default=0)
        fields = [f"instruction:{index}" for index in range(texts)]
        fields += [wordless_field(card) for piece in pieces for card in piece.cards]
        for field in fields:
            mine = owners(key, field)
            if len(mine) == 1:
                out[box_key(key, field)] = piece_text(places, state.by_name[mine[0]])
    return out


def short_title(title: str) -> str:
    """A title as a line after a change of screenshots names it: shortened past 60 characters,
    as ``words_line`` shortens instructions."""
    return title if len(title) <= 60 else title[:57] + "..."


def named_few(count: int, most: int = NAMED_MOST) -> int:
    """How many of ``count`` rows a line after a change of screenshots names: all of them, or
    ``most`` when two or more would be left over; at one or none, at most that many, whatever
    is left over."""
    if most <= 1:
        return min(count, most)
    return count if count <= most + 1 else most


def note_encoded(lines: Sequence[object]) -> bytes:
    """Lines as the note after a press carries them: JSON, with each character outside ASCII
    as its UTF-8 bytes rather than an escape."""
    return json.dumps(lines, ensure_ascii=False).encode()


def told_anything(told: ChangeTold) -> bool:
    """Whether a change of screenshots' report has anything to say."""
    return bool(told.cleared or told.carried or told.asked or told.name_asked)


def lines_said(lines: Iterable[NoteLine], most: int = NAMED_MOST) -> list[str]:
    """Lines as a page says them: each sentence as it is, and each change's report as its
    sentences, each list naming at most ``most`` rows (``change_said``)."""
    out: list[str] = []
    for line in lines:
        out += [line] if isinstance(line, str) else change_said(line, most)
    return out


def change_said(told: ChangeTold, most: int = NAMED_MOST) -> list[str]:
    """The sentences the page after a change of screenshots opens with: the rows whose answers
    it cleared, by title and, for a piece split by assigned day, that day; that identical cards
    can't be told apart, when any of those rows is one of them; each row left unsaved it kept
    or asks about again; and that her homework must be confirmed again, when it cleared that
    confirmation. An entry a list holds more than once is named once. Each list names its first
    titles (``named_few`` of ``most``), shortened (``short_title``), and says how many more of
    its rows there are: every row it holds less the titles named; with ``most`` at none, each
    list says only how many rows it holds."""
    out = []
    if told.cleared:
        count = len(told.cleared)
        named = list(dict.fromkeys(told.cleared))
        shown = named_few(len(named), most)
        if not shown:
            out.append(counted("cleared", count))
        else:
            labels = "; ".join(
                short_title(row.title) + (f", assigned {day_text(row.day)}" if row.day else "")
                for row in named[:shown]
            )
            if count > shown:
                labels += f"; and {count - shown} more"
            out.append(CHANGE_SAID["cleared"].format(labels=labels))
    if any(row.copies for row in told.cleared):
        out.append(CHANGE_SAID["copies"])
    for rows, said in ((told.carried, "carried"), (told.asked, "asked")):
        titles = list(dict.fromkeys(rows))
        shown = named_few(len(titles), most)
        if rows and not shown:
            out.append(counted(said, len(rows)))
            continue
        out += [CHANGE_SAID[said].format(label=short_title(title)) for title in titles[:shown]]
        if len(rows) - shown == 1:
            out.append(CHANGE_SAID[f"{said}_more_one"])
        elif len(rows) > shown:
            out.append(CHANGE_SAID[f"{said}_more"].format(count=len(rows) - shown))
    if told.name_asked:
        out.append(CHANGE_SAID["name"])
    return out


def counted(said: str, count: int) -> str:
    """A list of the lines after a change of screenshots that names no row: how many it holds."""
    if count == 1:
        return CHANGE_SAID[f"{said}_count_one"]
    return CHANGE_SAID[f"{said}_count"].format(count=count)


def words_line(first: str | None, more: int) -> str:
    """Instructions as an entry and a card show them: the first, shortened, and how many
    more; "no instructions" when there are none."""
    if first is None:
        return SAID["no_words"]
    shown = first if len(first) <= 60 else first[:57] + "..."
    rest = f" and {more} more" if more else ""
    return f"\u201c{shown}\u201d{rest}"


def words_text(row: SavedRow) -> str:
    """An assignment's first instruction, shortened, and how many more."""
    return words_line(row.first_words, row.more_words)


def row_label(row: SavedRow) -> str:
    """An existing assignment as an entry reads before its reference."""
    due = f"due {day_text(row.due)}" if row.due else SAID["no_due"]
    assigned = f"assigned {day_text(row.assigned)}" if row.assigned else SAID["no_assigned"]
    return f"{row.title}, {due}, {assigned}, {words_text(row)}"


def labels_for(rows: Sequence[SavedRow], always: Iterable[str] = ()) -> dict[str, str]:
    """Each assignment's label, with its reference wherever two would read the same and for
    every assignment in ``always``, worked out among those that read the same."""
    plain = {r.assignment_id: row_label(r) for r in rows}
    always = frozenset(always)
    out = {}
    for row in rows:
        twins = [i for i, text in plain.items() if text == plain[row.assignment_id]]
        out[row.assignment_id] = (
            plain[row.assignment_id]
            if len(twins) == 1 and row.assignment_id not in always
            else f"{plain[row.assignment_id]}, {reference(row.assignment_id, twins)}"
        )
    return out


def page_labels(
    state: ReviewState, reworked: Iterable[tuple[Offer, Sequence[PreviewEntry]]] = ()
) -> dict[str, str]:
    """One label per assignment the review page names, used by every part of it: each open
    piece's entries and their facts, a found destination, a refusal's offered holder, the
    preview's destinations and the assignments it says also hold a card's words, the
    refusals, and each offer's moves and preview. Two of these that would read the same each
    show their reference, and an assignment a refusal names always shows it, wherever it is
    named on the page."""
    named: set[str] = set()
    always: set[str] = set()
    for unit in state.validation.units:
        for refusal in unit.refusals:
            if refusal.kind == "copy":
                always.update(refusal.named)
    for piece in state.open:
        here = {
            str(e.stands_for)
            for e in state.entries.get(piece.name, [])
            if e.kind not in ("find", "new_slot") and e.stands_for
        }
        chosen = state.mapping.get(piece.name)
        if chosen is not None and dest_kind(chosen) == "found":
            here.add(str(chosen["found"]))
        for refusal in state.validation.of(piece.name).refusals:
            if refusal.kind == "copy" and piece.name in refusal.pieces:
                here.add(refusal.named[1])
        for assignment_id in here & state.rows.keys():
            named.add(assignment_id)
            named.update(
                str(f.about)
                for f in facts(piece, state.rows[assignment_id], state.rows, state.picks)
                if f.about
            )
    previews = [state.preview]
    for offer, shown in reworked:
        previews.append(tuple(shown))
        for value in [v for _, v in offer.changes] + [v for _, v in offer.moved_from]:
            if value is not None:
                chosen = value_of(value)
                kind = dest_kind(chosen)
                if kind != "new":
                    named.add(str(chosen[kind]))
    for entries in previews:
        for entry in entries:
            if entry.stands_for is not None:
                named.add(entry.stands_for)
            named.update(entry.overlap)
    named |= always
    return labels_for([state.rows[i] for i in sorted(named) if i in state.rows], always)


def dates_said(piece: Piece, places: Mapping[str, int]) -> tuple[str, ...]:
    """What each of a piece's cards said of its dates, as read: its due line and the day
    heading above it, both kept whatever date Blossom uses."""

    def quoted(text: str | None) -> str:
        return SAID["nothing"] if not text else f"\u201c{text}\u201d"

    return tuple(
        f"Screenshot {places.get(one.place.sha256, 0)}, card {one.place.place + 1} said: "
        f"due line {quoted(one.line)}; day heading {quoted(one.heading)}."
        for one in piece.seen
    )


def due_option(piece: Piece, day: date) -> str:
    """One answer to which due date Blossom uses, by what said it."""
    lines = any(one.card == "due" and one.line_day == day for one in piece.seen)
    return f"Due {day_text(day)}, as the {'due line' if lines else 'day heading'} says"


def joined_mentions(task: NoteTask) -> str:
    """The dates a joined note mentions where it settles no due date, as its tick says them:
    for a note with no deadline and no milestone that holds a deadline statement, each date
    it offers or names, once, in the note's order, each with its year, one, two with "and" or
    more with commas and "and"; empty for any other note. A note holds a deadline statement
    by the School text review's test: a date choice read from it, or that review's cue word
    in its words. The cue is imported here, at the call, because that module's own imports
    reach this one."""
    from blossom.routes.inbox import DEADLINE_CUE

    stated = bool(task.choices) or DEADLINE_CUE.search(task.words) is not None
    if task.deadline is not None or task.milestones or not stated:
        return ""
    days = [spoken_day(day) for day in dict.fromkeys((*task.choices, *task.named))]
    if not days:
        return ""
    *before, last = days
    return f"{', '.join(before)} and {last}" if before else last


def joined_questions(
    piece: Piece, values: Mapping[tuple[str, str], str], about: str
) -> list["Question"]:
    """A tick of its own for each note joined to the piece's card, unticked until the family
    ticks it: the note's words, and both dates with where each was read where the note's
    deadline is not the piece's due date; where the note holds a deadline statement and
    settles no due date, the dates it mentions and that the due date is unclear
    (``joined_mentions``), whatever the piece's own due date. The tick is its only option:
    no date is offered. Leaving it unticked is an
    answer, so it is never still to answer. Two notes of one tag share one tick."""
    out: list[Question] = []
    seen: set[str] = set()
    for task in () if piece.reading is None else piece.reading.joined_notes:
        tag = note_tag(task)
        if tag in seen:
            continue
        seen.add(tag)
        subject = joined_subject(piece.name, tag)
        day = f"{task.first_day.strftime('%B')} {task.first_day.day}"
        notes: tuple[tuple[str, str], ...] = ()
        if task.deadline is not None and task.deadline != piece.due:
            noted = spoken_day(task.deadline)
            said = (
                SAID["joined_undated"].format(day=day, noted=noted)
                if piece.due is None
                else SAID["joined_dates"].format(due=spoken_day(piece.due), day=day, noted=noted)
            )
            notes = ((said, ""),)
        elif mentioned := joined_mentions(task):
            notes = ((SAID["note_mentions"].format(day=mentioned), ""),)
        out.append(
            Question(
                answer_field("joined", subject),
                SAID["joined_note"].format(day=day, words=task.words),
                ((JOINED, SAID["joined_tick"], values.get(("joined", subject)) == JOINED),),
                about=about,
                notes=notes,
                answered=True,
            )
        )
    return out


def confirm_question(
    piece: Piece, field: str, values: Mapping[tuple[str, str], str], fold: str
) -> "Question":
    """Confirm as read, for a field the reader wasn't sure of, pointing to the box of "Correct
    what was read" that corrects it (``fold``, its fold's summary's id), except for the due or
    assigned label, which is confirmed only. A field a selected joined note of the piece
    marks (``noting``) is asked of the teacher's note, after the card's own sentence where a
    card of the piece marks it too, and points to no box, since no correction answers it."""
    subject = confirm_of(piece, field)
    legend = SAID["unsure"].format(named=FIELD_NAMES[field])
    noted = bool(noting(piece, field))
    if noted:
        in_note = SAID["unsure_note"].format(named=FIELD_NAMES[field])
        beside = field in asked_as(piece, piece.own_uncertain)
        legend = f"{legend} {in_note}" if beside else in_note
    options = (("as_read", SAID["confirm"], values.get(("confirm", subject)) == "as_read"),)
    return Question(
        answer_field("confirm", subject),
        legend,
        options,
        fold="" if noted or field == "badge" else fold,
    )


@dataclasses.dataclass(frozen=True)
class Box:
    """One box of "Correct what was read": its posted name, label, kind and whole current
    value, the digest of its value with no correction, and what is said beneath it."""

    name: str
    label: str
    kind: str
    """``text`` for one line, ``lines`` for several, ``date`` for a date."""
    value: str
    read: str
    refused: str | None = None
    mark: str | None = None
    hint: str | None = None
    none: tuple[str, bool] | None = None
    """For an assigned date: the name of "No assigned date was given", and whether it is
    checked."""
    carried: tuple[str, str] | None = None
    """For a typed date Blossom can't read: the hidden field that carries it back as typed, and
    its text, so a page posted unchanged keeps it."""
    empty: str | None = None
    """What the box left empty means, where it means anything: offered as an explicit choice
    beside it only while it is marked (``marks``), since a marked box posted empty is
    unanswered."""
    marks: tuple[tuple[str, str], ...] = ()
    """Hidden fields it carries, by name and value: a box sent twice with different values
    carries the values sent (``UNRESOLVED``) until it is answered."""

    @property
    def subject(self) -> str:
        """Its key and field, as its name and the signed list name it."""
        return self.name.removeprefix("correct:")

    @property
    def changed(self) -> bool:
        """Whether it holds a value other than the one read, which a closed card shows as text."""
        return read_digest(self.value) != self.read

    @property
    def said(self) -> str:
        """Its value as a closed card says it: a date as the review's rows say a day ("Fri
        10/9"), anything else, or a date Blossom can't read, as the box holds it. An empty box
        says what it left empty means, in the words the page offers for that choice (``empty``),
        or "none" where it means nothing more; with "No assigned date was given" ticked, those
        words."""
        if not self.value:
            if self.none is not None and self.none[1]:
                return SAID["no_assigned_given"]
            return self.empty or SAID["nothing"]
        if self.kind != "date":
            return self.value
        try:
            return day_text(date.fromisoformat(self.value))
        except ValueError:
            return self.value


def box_name(key: str, field: str) -> str:
    """The posted name of a box."""
    return "correct:" + json.dumps([key, field], separators=(",", ":"))


def carried_digest(words: str) -> str:
    """The digest a page signs of the words Blossom couldn't read that it carries beside a date
    box, exactly as carried: one SHA-256 whatever their length."""
    return hashlib.sha256(words.encode()).hexdigest()


SHOWN: Final = "shown:"
"""The signed list's name, before a box's key and field, of the correction its page shows for it."""
BASIS: Final = "basis:"
"""The signed list's name, before a box's key and field, of the correction a page drew as the
basis of the choices it carries, signed apart from ``SHOWN``: a plain load signs the saved words
so, and no review showed them."""
CHOSEN_SHOWN: Final = "chosen:"
"""The signed list's name, before a piece's name, of the destination its page shows chosen."""
TICKED_SHOWN: Final = "ticked:"
"""The signed list's name, before a group's name, of a group its page shows ticked."""
READY_SHOWN: Final = "ready:"
"""The signed list's name, before a group's name, of a group its page shows ready for Save."""
READY_WHOLE: Final = "whole"
"""A group its page shows ready with no question open."""
READY_ASKING: Final = "asking"
"""A group its page shows ready whichever answer its open questions are given."""
SELECTION_SHOWN: Final = "selection_shown"
"""The signed field of a form that posts no ticks (a found row, an offer, Leave this group unsaved
and the Find button leading to a found row): the selection its page showed."""
SELECTION_CHECK: Final = "selection_check"
"""The signature of the Find button's selection, which that form has no other signature for."""


def selection_field(revision: int, open_keys: Iterable[str], selected: Collection[str]) -> str:
    """The selection a page showed, as a form that posts no ticks carries it: the page's progress
    revision, then one binary digit per open row in sorted order, packed as hexadecimal behind a
    leading one, so the field grows by a quarter of a byte per open row."""
    bits = "".join("1" if key in selected else "0" for key in sorted(open_keys))
    return f"{revision}:{int('1' + bits, 2):x}"


def selection_read(value: str, open_keys: Iterable[str]) -> tuple[int, frozenset[str]] | None:
    """The progress revision and the rows selected of a signed ``selection_field``; None where the
    review's open rows aren't the ones its page counted."""
    revision, _, packed = value.partition(":")
    keys = sorted(open_keys)
    try:
        bits = f"{int(packed, 16):b}"
        shown = int(revision)
    except ValueError:
        return None
    if len(bits) != len(keys) + 1:
        return None
    return shown, frozenset(key for key, bit in zip(keys, bits[1:], strict=True) if bit == "1")


def shown_digest(value: str | None) -> str:
    """The digest a page signs of a correction it shows on a card, as a press posts it: one
    SHA-256 of the correction as JSON, whatever its length."""
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _text_box(
    key: str,
    field: str,
    label: str,
    kind: str,
    read: str,
    typed: str | None,
    unsaved: bool,
) -> Box:
    """A box of the row's text: its current value, the correction where there is one and the
    value as read where there isn't; with what a refusal says beneath it."""
    value = read if typed is None else typed
    named = BOX_NAMED["instruction" if field.startswith("instruction") else field]
    refused = None
    if typed == "" and field in NEEDED:
        refused = NEEDED[field]
    elif typed is not None and len(typed) > field_most(field):
        refused = SAID["too_long"].format(named=named, most=field_most(field))
    empty = None
    if field not in NEEDED:
        empty = SAID["empty_remove"] if read else SAID["empty_no_words"]
    return Box(
        box_name(key, field),
        label,
        kind,
        value,
        read_digest(read),
        refused,
        SAID["not_saved_yet"] if unsaved else None,
        empty=empty,
    )


def _date_box(
    piece: Piece,
    field: str,
    typed: str | None,
    given: bool,
    shown: date | None,
    unsaved: bool,
    both: bool,
    confirmed: bool = False,
) -> Box:
    """A box of the piece's own date: a date field holding the current date, the correction
    where there is one; empty where none is current. A typed date Blossom can't read is said
    beneath it and carried back as typed beside it, never dropped. "No assigned date was given"
    is ticked where she gave the date as none, or where it answered an unsure day heading that
    read no date (``confirmed``)."""
    key = dates_key(piece.name)
    name = box_name(key, field)
    read = piece.as_read
    as_read = None if read is None else (read.due if field == "due" else read.assigned)
    refused = carried = None
    value = "" if shown is None else shown.isoformat()
    if given and typed is not None:
        day = typed_day(typed) if typed else None
        if typed == "" and field in NEEDED and not _from_a_note(piece):
            refused = NEEDED[field]
        elif len(typed) > field_most(field):
            refused = SAID["too_long"].format(named=BOX_NAMED[field], most=field_most(field))
            carried = (f"refused:{name.removeprefix('correct:')}", typed)
        elif typed and day is None:
            refused = SAID["unreadable"].format(value=typed)
            carried = (f"refused:{name.removeprefix('correct:')}", typed)
        value = "" if day is None else day.isoformat()
    if both:
        refused = SAID["both"]
    hint = None
    if field == "due" and not piece.due_resolved:
        hint = SAID["due_hint"]
    elif field == "assigned" and carried is None:
        # Beside text it carries back as typed, the box left empty answers nothing (the text
        # comes back with it), so it doesn't say that empty keeps the date as read.
        hint = SAID["assigned_hint"]
    none = None
    if field == "assigned":
        ticked = (given and typed is None) or both or (confirmed and not given)
        none = ("none:" + name.removeprefix("correct:"), ticked)
    # A due date box left empty is no due date on a note's piece, or where none was read, and is
    # refused otherwise; an assigned date box left empty is the date as read, and where none was
    # read "No assigned date was given" says it.
    empty = None
    if field == "due" and (as_read is None or _from_a_note(piece)):
        empty = SAID["empty_no_due"]
    elif field == "assigned" and as_read is not None:
        empty = SAID["empty_as_read"].format(day=day_text(as_read))
    return Box(
        name,
        BOX_LABELS[field],
        "date",
        value,
        read_digest("" if as_read is None else as_read.isoformat()),
        refused,
        SAID["not_saved_yet"] if unsaved else None,
        hint,
        none,
        carried,
        empty,
    )


def fold_boxes(
    piece: Piece,
    row_boxes: bool,
    corrections: Corrections,
    unsaved: frozenset[tuple[str, str]],
    both: frozenset[str],
    wordless: Sequence[tuple[str, str]],
    none_confirmed: bool = False,
) -> tuple[Box, ...]:
    """The boxes of a card's "Correct what was read", each holding its field's whole current
    value: the row's class, title, one box per instruction text and one empty box per open card
    read with no words the reader wasn't sure of (``wordless``, by field and label, the label
    naming its screenshot and card) when ``row_boxes`` (on the row's first open card), then
    the piece's due and assigned dates. A piece read from a teacher's note has no Instructions
    box: its words are the school's wording, shown as read, which a later reading of the same
    note is recognized by."""
    read = piece.as_read
    if read is None:
        return ()
    out: list[Box] = []
    row = corrections.get(piece.key, {})
    if row_boxes:
        for field in ("course", "title"):
            typed = row.get(field)
            out.append(
                _text_box(
                    piece.key,
                    field,
                    BOX_LABELS[field],
                    "text",
                    getattr(read, field),
                    typed,
                    (piece.key, field) in unsaved,
                )
            )
        boxes = [
            (f"instruction:{i}", BOX_LABELS["instruction"], t) for i, t in enumerate(read.texts)
        ]
        boxes += [(field, label, "") for field, label in wordless]
        if _from_a_note(piece):
            boxes = []
        for field, label, text in boxes:
            typed = (row[field] or "") if field in row else None
            out.append(
                _text_box(
                    piece.key,
                    field,
                    label,
                    "lines",
                    text,
                    typed,
                    (piece.key, field) in unsaved,
                )
            )
    key = dates_key(piece.name)
    own = corrections.get(key, {})
    due = piece.due if piece.due_resolved else None
    out.append(
        _date_box(
            piece,
            "due",
            own.get("due"),
            "due" in own,
            due,
            (key, "due") in unsaved,
            False,
        )
    )
    out.append(
        _date_box(
            piece,
            "assigned",
            own.get("assigned"),
            "assigned" in own,
            piece.assigned,
            (key, "assigned") in unsaved,
            key in both,
            none_confirmed,
        )
    )
    return tuple(out)


UNREAD_SAID: Final = {
    "text": (
        "Text Blossom couldn't read",
        "Look at the screenshot and enter it by hand if it's homework.",
    ),
    "no_day": (
        "Read, but its date couldn't be told",
        "No date was on the card or in a heading above it in this screenshot. "
        "A teacher's note is read only under a day heading.",
    ),
    "clipped": (
        "Cut off at the screenshot's edge",
        "Often the same card shows whole in the next screenshot. If so, set this aside.",
    ),
    "repeated": (
        "Read twice the same way in one screenshot",
        "Set it aside if it's the same card.",
    ),
    "set_aside": (
        "Lines kept apart from a card's instructions",
        "Blossom leaves these lines out of the card's instructions because the first line looks "
        "like another card or a date. Check them against the screenshot.",
    ),
}
"""Each kind of card that couldn't be read: its group's heading and what it means."""
REASON_GROUP: Final = {
    "reading_unreadable": "text",
    "card_unreadable": "text",
    "incomplete": "text",
    "no_day": "no_day",
    "clipped": "clipped",
    "repeated": "repeated",
    "instruction_set_aside": "set_aside",
}


def unread_shown(
    unread: Sequence[UnreadCard],
    places: Mapping[str, int],
    open_keys: Sequence[str],
) -> tuple["UnreadGroup", ...]:
    """The cards still open that couldn't be read, grouped by screenshot and reason, each with
    what was read of it and the value of its "Set aside" press on the review form
    (``ASIDE_PRESS``), so the press carries the groups the page has ticked."""
    still = set(open_keys)
    grouped: dict[tuple[int, str], list[tuple[str, str, str]]] = {}
    for item in sorted(unread, key=lambda u: (places.get(u.sha256, 0), u.place or 0, u.key)):
        if item.key not in still:
            continue
        group = REASON_GROUP[item.reason]
        card = item.card
        parts = (
            []
            if card is None
            else [str(x) for x in (card.course, card.title, card.instruction, card.footer) if x]
        )
        read = " \u00b7 ".join(parts) if parts else "Nothing on it could be read."
        where = f"Card {item.place + 1}: " if item.place is not None else ""
        shot = places.get(item.sha256, 0)
        about = f"card {item.place + 1}" if item.place is not None else read
        named = f"{about} of screenshot {shot}"
        shown, hidden = where + read, f"for {named}"
        if group == "set_aside" and card is not None and item.place is not None:
            # The lines alone, under the card they came from: the button sets aside the lines,
            # and the card stays where it is.
            name = " · ".join(str(x) for x in (card.course, card.title) if x)
            shown = f"From card {item.place + 1}: {name}\n{card.instruction or ''}"
            hidden = f"the lines kept apart from {named}"
        grouped.setdefault((shot, group), []).append((shown, ASIDE_PRESS + item.key, hidden))
    out = []
    for (place, group), cards in sorted(grouped.items()):
        heading, said = UNREAD_SAID[group]
        out.append(
            UnreadGroup(
                f"Screenshot {place}: {heading}" if place else heading,
                said,
                tuple(cards),
                lines=group == "set_aside",
            )
        )
    return tuple(out)


def screenshots_named(places: Sequence[int]) -> str:
    """Screenshots by their places in the review: "Screenshot 2", "Screenshot 2 and Screenshot
    3", or "Screenshot 1, Screenshot 2, and Screenshot 3"."""
    named = [f"Screenshot {place}" for place in places]
    if len(named) <= 2:
        return " and ".join(named)
    return ", ".join(named[:-1]) + ", and " + named[-1]


SHOT_SAID: Final = {
    "text_only": "Read, but none of it became homework",
    "nothing": "Read, but no homework was found on it.",
    "after_a_save": (
        "To fix it, add the right screenshot in a new upload, or enter its homework by hand "
        "from Family review. Finish without the rest closes this review."
    ),
    "save_fixes": (
        "After a save, this review's screenshots can't be replaced or removed, so replace or "
        "remove {named} before saving."
    ),
    "kept_first": (
        "Replace and Enter it by hand keep your corrections, ticks and answers first, as Save "
        "review for later does."
    ),
    "kept_first_by_hand": (
        "Enter it by hand keeps your corrections, ticks and answers first, as Save review for "
        "later does."
    ),
    "stays_open": (
        "Until then, unless it is finished or discarded, this review stays open with its "
        "screenshots, saved corrections and kept answers; find it on Family review under Open "
        "screenshot reviews."
    ),
}
"""How a screenshot read as a homework list says nothing on it became homework: with text read
that none of became homework, and with no card at all; what a screenshot needing attention says
once some homework from its review is saved; and the line beside Save while one needs attention
and nothing is saved. A save is refused while a screenshot isn't read, so a review with saved
homework holds no screenshot unread or failed, and one needing attention there still has rows to
finish beside it. Then the line Replace and Enter it by hand point to where they are presses of
the review form, the same for Enter it by hand alone once homework is saved, and the line
beneath the review's expiry that says what stays until then and where to find it."""

ATTENTION: Final = frozenset({"failed", "ended", "wrong_kind", "text_only", "nothing"})
"""The states of a screenshot that needs attention: nothing from it can be saved as it stands."""


@dataclasses.dataclass(frozen=True)
class ShotOutcome:
    """How one screenshot of a review stands, from what is stored alone. ``state`` is one of:
    ``unread``, no attempt covers it; ``ended``, its attempt ended with no result kept;
    ``failed``, its read failed for ``failure``; ``wrong_kind``, read as something other than a
    homework list; ``homework``, some row or teacher's note was read from it, ``found``
    assignments and ``notes`` notes to check; ``text_only``, a homework list with cards none of
    which became homework, ``unusable`` of them couldn't be used and ``clipped`` the reader
    marked cut off at its edge; ``nothing``, a homework list with no card."""

    state: str
    failure: str | None = None
    found: int = 0
    notes: int = 0
    unusable: int = 0
    clipped: int = 0

    @property
    def attention(self) -> bool:
        """Whether it needs attention (``ATTENTION``)."""
        return self.state in ATTENTION

    @property
    def folds(self) -> bool:
        """Whether it folds with the screenshots read: only one read with homework does."""
        return self.state == "homework"


def shot_outcomes(
    images: Sequence[ImageState], readings: Sequence[StoredReading], *, now: datetime
) -> tuple[ShotOutcome, ...]:
    """How each screenshot stands, in the order given, from the stored images and readings
    alone: nothing is read and nothing is stored. A screenshot's counts are its own: each row
    with a card from it counts once, as an assignment or, read from a teacher's note, as a note
    to check, and each joined note with a card from it counts as a note to check. A screenshot
    no row or note draws on is ``text_only`` when it holds a card that couldn't be read as a
    row, or a reading that couldn't be decoded; also when its reading holds a card that no row
    or item names, such as one whose row would write what another row of its layer does, which
    counts nowhere; else ``nothing``. ``now`` only stamps what the assembly reads, which no
    count depends on."""
    bodies = {reading.sha256: reading.body for reading in readings}
    kinds = {reading.sha256: reading.kind for reading in readings}
    found: dict[str, int] = {}
    notes: dict[str, int] = {}
    unusable: dict[str, int] = {}
    clipped: dict[str, int] = {}
    undecoded: set[str] = set()
    if any(kind == "homework_list" for kind in kinds.values()):
        assembly = homework_assembly(readings, now=now)
        for row in assembly.rows:
            counted = notes if row.reading.teacher_note is not None else found
            for sha in {place.sha256 for place in row.sources}:
                counted[sha] = counted.get(sha, 0) + 1
            for source in row.joined:
                for sha in {place.sha256 for place in source.places}:
                    notes[sha] = notes.get(sha, 0) + 1
        for item in assembly.unread:
            if item.place is None:
                undecoded.add(item.sha256)
                continue
            each = clipped if item.reason == "clipped" else unusable
            each[item.sha256] = each.get(item.sha256, 0) + 1
    out = []
    for image in images:
        sha = image.sha256
        if not image.read:
            if image.failure is not None:
                out.append(ShotOutcome("failed", image.failure))
            else:
                out.append(ShotOutcome("ended" if image.in_ended_attempt else "unread"))
        elif kinds.get(sha) != "homework_list":
            out.append(ShotOutcome("wrong_kind"))
        elif sha in found or sha in notes:
            out.append(ShotOutcome("homework", found=found.get(sha, 0), notes=notes.get(sha, 0)))
        elif sha in unusable or sha in clipped or sha in undecoded or holds_a_card(bodies[sha]):
            out.append(
                ShotOutcome("text_only", unusable=unusable.get(sha, 0), clipped=clipped.get(sha, 0))
            )
        else:
            out.append(ShotOutcome("nothing"))
    return tuple(out)


def holds_a_card(body: str) -> bool:
    """Whether a stored homework list's reading holds any card. One that can't be decoded holds
    none here: the assembly gives it an item of its own."""
    try:
        return bool(HomeworkReading.model_validate_json(body).cards)
    except (ValueError, RecursionError):
        return False


def found_said(outcome: ShotOutcome) -> str:
    """ "2 assignments found.", or with notes to check, "1 assignment found, 1 note to check."."""
    checks = (
        f", {outcome.notes} note{'' if outcome.notes == 1 else 's'} to check"
        if outcome.notes
        else ""
    )
    return f"{outcome.found} assignment{'' if outcome.found == 1 else 's'} found{checks}."


def text_only_said(outcome: ShotOutcome) -> str:
    """ "Read, but none of it became homework: 2 cards couldn't be used.", naming cards cut off at
    the screenshot's edge only when the reader marked one so."""
    parts = []
    if outcome.unusable:
        cards = f" card{'' if outcome.unusable == 1 else 's'}"
        parts.append(f"{outcome.unusable}{cards} couldn't be used")
    if outcome.clipped:
        cards = "" if parts else f" card{'' if outcome.clipped == 1 else 's'}"
        parts.append(f"{outcome.clipped}{cards} cut off at the screenshot's edge")
    return SHOT_SAID["text_only"] + (": " + ", ".join(parts) if parts else "") + "."


def save_fixes(places: Sequence[int]) -> str:
    """The line beside Save while the screenshots at these places need attention."""
    return SHOT_SAID["save_fixes"].format(named=screenshots_named(places))


def fact_text(fact_kind: str, entry_day: date | None, piece_day: date | None, about: str) -> str:
    """One fact beside an entry, as text."""
    if fact_kind == "due_differs":
        piece_due = day_text(piece_day) or SAID["no_due"]
        return f"Due {day_text(entry_day) or SAID['no_due']}: this card says {piece_due}"
    if fact_kind == "assigned_differs":
        return f"Assigned {day_text(entry_day)}: this card says {day_text(piece_day)}"
    if fact_kind == "also_saved_in":
        return f"This card's words are also saved in {about}"
    return SAID[fact_kind]


# ------------------------------------------------------------------ what the page shows


@dataclasses.dataclass(frozen=True)
class Choice:
    """One radio of a piece's destination control."""

    value: str
    label: str
    facts: tuple[str, ...] = ()
    checked: bool = False


@dataclasses.dataclass(frozen=True)
class PieceControl:
    """One piece's destination control: its choices, the find button's form, and why it asks
    again, if it does."""

    name: str
    choices: tuple[Choice, ...]
    find: str
    """The id of the small form its "Find under another name…" button posts."""
    preselected: bool
    stale: bool
    lost: str | None = None
    """Why it asks again when its answer depended on corrections that changed since."""
    anchor: str = ""
    """Its fieldset's id on the page, by its place among the open pieces."""
    unsaved: bool = False
    """Whether what's checked is a choice a refused press sent and the record doesn't hold."""
    required: bool = False
    """Whether one of its choices must be chosen before the form is sent."""
    marks: tuple[tuple[str, str], ...] = ()
    """Hidden fields it carries, by name and value: a destination sent twice with different
    answers carries the values sent (``UNRESOLVED``) until it is answered."""
    question: str = "destination"
    """How its question is named while open (``OPEN_NAMES``): ``destination``, or, for a
    teacher's note that lists an earlier occurrence, ``same_homework`` with one saved assignment
    among its choices and ``which_homework`` with several."""
    conflict: tuple[str, ...] = ()
    """Why its group can't save while this card and another day of its row go to one
    assignment: the refusal, then the destination both go to and what to change."""
    changes: str = ""
    """The id of its group's offered changes on the page, where ``conflict`` is said and the
    group has any."""

    @property
    def legend(self) -> str:
        """The legend over its choices."""
        return DESTINATION_LEGENDS[self.question]

    @property
    def asks(self) -> bool:
        """Whether none of its choices is chosen, one option left unchosen included: Review
        changes is then the form's action, so the chosen one's effect is shown before Save."""
        return not any(choice.checked for choice in self.choices)


@dataclasses.dataclass(frozen=True)
class Question:
    """A question one destination or one card asks, with nothing preselected that isn't
    stored."""

    field: str
    legend: str
    options: tuple[tuple[str, str, bool], ...]
    """(value, label, checked)."""
    many: bool = False
    helper: str | None = None
    leave: str | None = None
    """The "Leave this group unsaved" form a split question's row may be set aside with."""
    anchor: str = ""
    """Its fieldset's id on the page, by its place among the review's questions."""
    about: str = ""
    """The card or row it is about, which its legend names to a screen reader."""
    fold: str = ""
    """For a field the reader wasn't sure of: the id of the summary of the fold whose box
    corrects it."""
    notes: tuple[tuple[str, str], ...] = ()
    """Lines said above its options, each with the field of a question it links to, if any
    (resolved to that question's anchor once the page's questions are placed)."""
    answered: bool = False
    """For a field the reader wasn't sure of: whether a correction in the fold answers it, as
    it does for the save, with no option checked. A joined note's tick is always answered."""
    unsaved: bool = False
    """Whether what's checked is a choice a refused press sent and the record doesn't hold."""
    required: bool = False
    """Whether one of its options must be chosen before the form is sent."""
    marks: tuple[tuple[str, str], ...] = ()
    """Hidden fields it carries, by name and value: a joined note's tick sent twice with
    different answers carries the values sent (``UNRESOLVED``) until it is answered; a
    question that names selected joined notes carries the card's own confirmation of the
    field, given with none of them ticked."""


UNRESOLVED: Final = "unresolved:"
"""The prefix of the unsigned field a returned review carries for a joined note's tick sent
twice with different answers, holding the values sent, until the family answers it."""
CORRECT_PRESS: Final = "correct:"
"""What starts the value of a card's Correct what was read press, before its piece name."""
REPLACE_PRESS: Final = "replace:"
"""What starts the value of a screenshot's Replace press on the review form, before its image
id: it keeps the review as Save review for later does, then goes to that screenshot's replace
step."""
BY_HAND_PRESS: Final = "by-hand:"
"""What starts the value of a screenshot's Enter it by hand press on the review form, before its
image id: it keeps the review as Save review for later does, then goes to hand entry."""
ONWARD_PRESSES: Final = (REPLACE_PRESS, BY_HAND_PRESS)
ASIDE_PRESS: Final = "set-aside:"
"""What starts the value of a "Couldn't read" item's Set aside press on the review form, before
the item's key: it sets that item aside and keeps the groups the page has ticked, nothing else
of the page."""


def aside_of(value: str) -> str | None:
    """The item key a Set aside press on the review form names, by the shape row and item keys
    take (a SHA-256 in hexadecimal); None for any other value. The route checks the review shows
    that item."""
    key = value.removeprefix(ASIDE_PRESS)
    if not value.startswith(ASIDE_PRESS) or len(key) != 64:
        return None
    return key if all(c in "0123456789abcdef" for c in key) else None


def onward_of(value: str) -> tuple[str, str] | None:
    """A Replace or Enter it by hand press's kind and the image id it names, by the shape the
    store gives ids; None for any other value."""
    for kind in ONWARD_PRESSES:
        image_id = value.removeprefix(kind)
        if value.startswith(kind) and TOKEN_SHAPE.fullmatch(image_id) is not None:
            return kind, image_id
    return None


OPEN_MARK: Final = "open:"
"""The prefix of the hidden field a card shown with its boxes open carries, before its piece
name, so the page a press returns shows it open too."""
ONE_PRESS_QUESTIONS: Final = frozenset({"due", "assigned", "kind", "instructions"})
"""The open questions a group's tick is offered beside where it is ready whichever is answered:
each answer's effect is in the digests its page signs, so the answer and the tick save in one
press."""


def _unresolved_ticks(
    units: Sequence["UnitShown"], unresolved: Mapping[str, tuple[str, ...]]
) -> list["UnitShown"]:
    """The groups with each joined note's tick in ``unresolved`` offered as the actual choice,
    adding the note or not, both required and neither chosen, marked with the values sent."""

    def opened(asked: Question) -> Question:
        if asked.field not in unresolved:
            return asked
        return dataclasses.replace(
            asked,
            options=((JOINED, SAID["joined_tick"], False), (UNJOINED, SAID["joined_leave"], False)),
            required=True,
            marks=((f"{UNRESOLVED}{asked.field}", json.dumps(list(unresolved[asked.field]))),),
        )

    return [
        dataclasses.replace(
            unit,
            blocks=tuple(
                dataclasses.replace(
                    block,
                    cards=tuple(
                        dataclasses.replace(card, checks=tuple(opened(q) for q in card.checks))
                        for card in block.cards
                    ),
                )
                for block in unit.blocks
            ),
        )
        for unit in units
    ]


@dataclasses.dataclass(frozen=True)
class OutsideForm:
    """A small form of its own, outside the review form, that a button there names: its id, its
    action under the review's address, and its signed fields."""

    id: str
    action: str
    fields: tuple[tuple[str, str], ...]


@dataclasses.dataclass(frozen=True)
class OfferShown:
    """An offer as its own form shows it: every card it moves, and what saving would do then."""

    moves: tuple[str, ...]
    lines: tuple[str, ...]
    form: str
    effects: tuple[str, ...] = ()
    """For a group two days of one row keep open: where the offer sends each card it moves,
    which is all its press stores."""


@dataclasses.dataclass(frozen=True)
class CardHead:
    """What saving adds there as her week's card shows it: the class, the title, the due date,
    the school's words saving adds, and the quiet lines of what saving does."""

    course: str
    title: str
    due: str | None
    words: tuple[tuple[str, str], ...]
    """(how the words are led in, the school's words)."""
    quiet: tuple[str, ...]
    lines: tuple[str, ...] = ()
    """What saving does with the dates and instructions it was asked about, and where else
    the card's words are saved."""
    still_open: str | None = None
    left_out: tuple[str, ...] = ()
    """Those of ``lines`` that say a date isn't saved and is removed from Blossom."""


@dataclasses.dataclass(frozen=True)
class CardShown:
    """One card of the review: where it was read, its questions about what was read, its fold
    of corrections, what its screenshot said of its dates, where it goes, and its Type."""

    name: str
    about: str
    """The card by title and place, which its repeated controls' names end with."""
    sources: tuple[tuple[str, str, str], ...]
    """(where it was read, the screenshot's address, the screenshot's number)."""
    read_as: str | None
    checks: tuple[Question, ...]
    boxes: tuple[Box, ...]
    fold: str
    fold_open: bool
    said: tuple[str, ...]
    control: PieceControl
    type: Question | None = None
    open: bool = False
    """Whether its boxes are shown to type in: after its Correct what was read press, while the
    page it came from showed them, or where a box is refused or marked; a closed card shows its
    corrected values as text and carries every box hidden."""
    same: str = ""
    """The answer that its teacher's note is the same homework as a saved assignment, as its
    radio's value, where that is the card's stored destination; empty otherwise."""

    @property
    def left_as_saved(self) -> bool:
        """Whether the card is drawn with the same-homework answer chosen: it then shows its
        destination choices without its Type question or its boxes, and carries what they hold
        as hidden fields, so the next press reads the card as if they were shown. A box still
        refused is drawn open with its sentence, so such a card is not."""
        if any(box.refused for box in self.boxes):
            return False
        return bool(self.same) and any(
            choice.checked and choice.value == self.same for choice in self.control.choices
        )


@dataclasses.dataclass(frozen=True)
class BlockShown:
    """One destination of a group, or a card with no destination yet: her week's card, the
    cards going there, and the destination's own questions."""

    head: CardHead
    cards: tuple[CardShown, ...]
    questions: tuple[Question, ...] = ()
    chosen: bool = True
    """Whether it is a destination, not a card still to place."""
    conflict: bool = False
    """Whether two days of one row go here, which keeps the group open: the group's offered
    changes are drawn under the first such destination's cards."""


@dataclasses.dataclass(frozen=True)
class UnitShown:
    """One group of what saving adds: its destinations and cards, whether it can be ticked to
    save, what it waits for, its refusals and their offers, and its "Leave this group unsaved"
    form."""

    unit: str
    blocks: tuple[BlockShown, ...]
    tick: bool
    ticked: bool
    """Selected on the page: on a press, what its post ticked and each destination a press that
    stores nothing chose, unless that post left the group's tick off; on a plain load, what saved
    progress names, and with none, a group on the page's own default with no stored answer that
    holds no teacher's note, of any standing, that is not saved already with nothing new to
    write. Selection stands apart from ``ready``: an open question never takes it away."""
    waits: tuple[str, ...]
    refusals: tuple[str, ...]
    offers: tuple[OfferShown, ...]
    leave: str
    anchor: str = ""
    """Its id on the page, by its place among the units."""
    about: str = ""
    """The unit's cards by title and place, which its repeated controls' names end with."""
    tick_label: str = ""
    note: str = ""
    """``unclear`` or ``not_assignment`` for a group holding a teacher's note read as unclear
    or as no homework, which the page shows under its own heading; empty otherwise."""
    ready: bool = False
    """Whether Save can write it from this page: every card has a destination whose effect the
    page shows, and any open question is one whose answer that effect already covers
    (``ONE_PRESS_QUESTIONS``). A group a Save held back is not ready until Review changes shows
    its effect."""
    asking: bool = False
    """Whether a question is open on it."""
    still_open: tuple[str, ...] = ()
    """The questions left to answer on it, each as the preview names it, where it goes included."""
    unreviewed: bool = False
    """Whether a card of it shows a correction its page doesn't sign as shown: no review showed
    those words, so the group is not ready and a Save carrying them is refused until Review
    changes shows them."""
    refusals_left: tuple[str, ...] = ()
    """The refusals no card says beside where it goes: every one but two days of one row going
    to one assignment, drawn at the group's end where a destination is marked ``conflict``."""
    kept_earlier: bool = False
    """Whether its refusals and offers, at its end, are the record's while a card of it shows a
    destination a refused press sent and the record doesn't hold: the page says so above them."""
    changes: str = ""
    """The id of its offered changes on the page."""

    @property
    def already_saved(self) -> bool:
        """Whether Save can take it and everything it shows is saved already, each of its
        destinations saying that nothing new is written."""
        return self.ready and all(SAID["already"] in block.head.quiet for block in self.blocks)


@dataclasses.dataclass(frozen=True)
class NameQuestion:
    """The student-name question for screenshots whose name isn't her confirmed one."""

    field: str
    said: str
    options: tuple[tuple[str, str, bool], ...]
    remove: tuple[tuple[str, str], ...]
    """Each image "Remove only this screenshot" names, with its button's label."""
    anchor: str = ""
    """Its fieldset's id on the page, by its place among the review's questions."""
    unsaved: bool = False
    """Whether what's checked is a choice a refused press sent and the record doesn't hold."""
    notes: tuple[str, ...] = ()
    """Lines said beneath its legend."""
    required: bool = False
    """Whether one of its options must be chosen before the form is sent."""
    marks: tuple[tuple[str, str], ...] = ()
    """Hidden fields it carries, by name and value: an answer sent twice with different values
    carries the values sent (``UNRESOLVED``) until it is answered."""


class SavedCard(NamedTuple):
    """What homework a card of the review is saved as: its assignment, with the Type, the school
    instructions that apply to it and its dates, as an answer gives them, on the record."""

    assignment_id: str
    kind: str | None
    applied: frozenset[str]
    due: str | None
    assigned: str | None


@dataclasses.dataclass(frozen=True)
class RowsShown:
    """The review's rows as the page shows them."""

    names: tuple[NameQuestion, ...]
    splits: tuple[Question, ...]
    units: tuple[UnitShown, ...]
    hidden: tuple[tuple[str, str], ...]
    status: str
    forms: tuple[OutsideForm, ...]
    not_hers: bool = False
    """Whether "Not hers" is offered: with the name question, while nothing of the review is
    saved."""
    unread: tuple["UnreadGroup", ...] = ()
    """The cards that couldn't be read as homework, by screenshot and reason."""
    saved: tuple[str, ...] = ()
    """The cards of this review already saved, each by its title and place."""
    first_open: str | None = None
    """The id of the first fieldset, in page order, with no answer chosen or typed, or the
    summary of the fold whose box was refused."""
    words: Mapping[str, str] = dataclasses.field(default_factory=lambda: dict(SAID))
    """The fixed sentences and labels the page shows beside the rows' own."""
    not_carried: bool = False
    """Whether a choice a refused press sent has no question or option on this page."""
    beyond_its_save: bool = False
    """Whether one of them is more than its confirmed save took with its own rows and her name."""
    offered: Mapping[str, frozenset[str]] = dataclasses.field(default_factory=dict)
    """Each answer this page's signed form asks for, with the values its controls offer."""
    held: Mapping[tuple[str, str], str] = dataclasses.field(kw_only=True)
    """The review's kept answers as the read these rows come from found them (``ReviewState``)."""
    progress: Corrections = dataclasses.field(default_factory=dict, kw_only=True)
    """The corrections the saved progress of the read these rows come from keeps, as a press
    posts them."""
    unselected: tuple[str, ...] = dataclasses.field(default=(), kw_only=True)
    """For each destination posted beside them (``destinations``) that no control shows selected,
    the line naming its card, and the destination's label where the page establishes one."""
    saved_as: Mapping[str, SavedCard] = dataclasses.field(default_factory=dict, kw_only=True)
    """Each card of this review already saved, by piece name, as the record these rows come from
    holds its homework."""

    @property
    def editing(self) -> bool:
        """Whether any card's boxes are shown open: Save isn't offered then. A card drawn with
        the same-homework answer chosen shows none (``CardShown.left_as_saved``)."""
        return any(
            card.open and not card.left_as_saved
            for unit in self.units
            for block in unit.blocks
            for card in block.cards
        )

    @property
    def offers_save(self) -> bool:
        """Whether Save is offered: at least one group is ready, no card's boxes are open, and no
        card shows a correction the page doesn't sign as shown, as a Save carrying one on any
        group is refused. Another card may be asking; it stays unresolved and nothing is written
        for it."""
        return (
            not self.editing
            and any(unit.ready for unit in self.units)
            and not any(unit.unreviewed for unit in self.units)
        )

    @property
    def offers_review(self) -> bool:
        """Whether Review changes is offered: on every page that shows a card, as the form's
        first submit button."""
        return any(block.cards for unit in self.units for block in unit.blocks)


@dataclasses.dataclass(frozen=True)
class UnreadGroup:
    """Cards of one screenshot that couldn't be read for one reason: the group's heading, what
    it means, and each card with what was read of it and its "Set aside" press."""

    heading: str
    said: str
    cards: tuple[tuple[str, str, str], ...]
    """(the card's place and what was read of it, or, for the lines kept apart from a card's
    instructions, the card they came from and then those lines; the value of its "Set aside"
    press on the review form; the words its "Set aside" button adds for a screen reader: "for"
    the card and screenshot it names, or "the lines kept apart from" them)."""
    lines: bool = False
    """Whether each card's text is shown line by line, each of its lines on a line of its own in
    the same item: only for the lines kept apart from a card's instructions."""


@dataclasses.dataclass(frozen=True)
class ImageName:
    """What one read image's student line is: its status, its keyed form, and the name as read,
    which is shown on the page only and never logged."""

    image_id: str
    place: int
    sha256: str
    status: str
    form: str | None
    name: str | None


def page_check(page_key: bytes, fields: Sequence[tuple[str, str]]) -> str:
    """The signature of a form's signed fields under the review's page key."""
    body = json.dumps(sorted(fields), separators=(",", ":"))
    return hmac.new(page_key, body.encode(), hashlib.sha256).hexdigest()


def same_signature(given: str, expected: str) -> bool:
    """Whether a signature a form or a cookie sent is the one expected, compared as UTF-8 bytes
    in constant time, so a value with characters beyond ASCII is a mismatch, never an error."""
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def answer_field(kind: str, subject: str) -> str:
    """The form field an answer is posted in."""
    return f"answer:{kind}:{subject}"


ASKS_SHAPE: Final = "z1."
"""What starts the signed list of what a page asks. A list of the shape before it starts ``[``."""
INSTRUCTIONS_ASKED: Final = "answer:instructions:"
"""What starts the name of an instruction question's field."""
DIGEST_LENGTH: Final = 32
"""The hex characters of an instruction option's SHA-256 the signed list holds."""
ASKS_MOST_BYTES: Final = 1_073_741_824
"""The most a signed list may come to once unpacked. A list past it is refused whole. This limits
the bytes unpacked, not the memory or the time it takes to read what they hold."""


class PostRefused(Exception):
    """A post that doesn't match what its page signed, or asks what the page didn't: nothing of
    it is kept."""


class ListTooLarge(PostRefused):
    """A post whose signed list comes to more than ``ASKS_MOST_BYTES`` once unpacked. Nothing of it
    is kept, and the press it came from has a line of its own for it."""


def kept_ref(sequence: int) -> str:
    """An option's value for a kept instruction: its row, at the revision its question's subject
    names, whose words never change. It holds no words, so a kept instruction of any length costs
    a form the same."""
    return f"k{sequence}"


def signed_option(field: str, value: str) -> str:
    """An option as the signed list holds it: new words of an instruction as their digest, and
    anything else as it is."""
    if field.startswith(INSTRUCTIONS_ASKED) and value.startswith('"'):
        return hashlib.sha256(value.encode()).hexdigest()[:DIGEST_LENGTH]
    return value


def asks_text(asks: Iterable[tuple[str, Sequence[str]]]) -> str:
    """The signed list of what a page asks, whose size follows its questions and not its words:
    each distinct list of options once, each question naming one, packed into characters a form
    sends as they are."""
    lists: dict[tuple[str, ...], int] = {}
    named = sorted((name, tuple(values)) for name, values in asks)
    rows = [
        [name, lists.setdefault(tuple(signed_option(name, v) for v in values), len(lists))]
        for name, values in named
    ]
    body = json.dumps({"lists": list(lists), "asks": rows}, separators=(",", ":"))
    packed = base64.urlsafe_b64encode(zlib.compress(body.encode(), 9)).decode().rstrip("=")
    return ASKS_SHAPE + packed


def asks_read(text: str) -> tuple[dict[str, frozenset[str]], bool]:
    """A signed list whose signature has passed, by question, with whether its page is of the shape
    before, whose list and instruction options hold the words themselves. ``ListTooLarge`` for a
    list past ``ASKS_MOST_BYTES`` as it unpacks, and nothing parses that one; a list of the shape
    before is as long as the post that carries it. ``ValueError``, ``TypeError``, ``KeyError`` or
    ``IndexError`` for anything else, and ``RecursionError`` for one nested too deep."""
    if text.startswith("["):
        return {str(f): frozenset(json.loads(v)) for f, v in json.loads(text)}, True
    if not text.startswith(ASKS_SHAPE):
        raise ValueError(text[: len(ASKS_SHAPE)])
    packed = text.removeprefix(ASKS_SHAPE)
    inflating = zlib.decompressobj()
    try:
        body = inflating.decompress(
            base64.urlsafe_b64decode(packed + "=" * (-len(packed) % 4)), ASKS_MOST_BYTES + 1
        )
    except zlib.error as error:
        raise ValueError(str(error)) from error
    if len(body) > ASKS_MOST_BYTES:
        raise ListTooLarge
    if not inflating.eof or inflating.unused_data:
        raise ValueError(text[: len(ASKS_SHAPE)])
    found = json.loads(body)
    lists = [frozenset(str(v) for v in values) for values in found["lists"]]
    return {str(name): lists[index] for name, index in found["asks"]}, False


# ------------------------------------------------------------------ the parts


def _choices(
    state: ReviewState, piece: Piece, defaulted: bool, labels: Mapping[str, str]
) -> tuple[Choice, ...]:
    """A piece's radios in its list's order, each assignment named as the whole page names
    it."""
    chosen = state.mapping.get(piece.name)
    picked = None if chosen is None else value_json(chosen)
    entries = state.entries.get(piece.name, [])
    out = []
    for entry in entries:
        if entry.kind == "find":
            continue
        if entry.kind == "new_slot":
            label = f"A new {piece.title} ({entry.slot})"
            out.append(Choice(entry.value, label, (), entry.value == picked))
            continue
        row = state.rows[str(entry.stands_for)]
        label = labels[row.assignment_id]
        if entry.kind == "linked":
            label = f"Saved before as {label}"
        elif entry.kind == "found_for_another":
            label = f"Found for another card here: {label}"
        if defaulted and entry.value == picked and entry.kind == "listed":
            label = f"Already saved in {label}."
        shown = tuple(
            fact_text(f.kind, f.entry_date, f.piece_date, labels.get(str(f.about), ""))
            for f in facts(piece, row, state.rows, state.picks)
        )
        if entry.kind == "listed" and row.pair != piece.pair and not _from_a_note(piece):
            shown = (ANOTHER_TITLE.format(title=piece.title), *shown)
        out.append(Choice(entry.value, label, shown, entry.value == picked))
    for refusal in state.validation.of(piece.name).refusals:
        holder = refusal.named[1] if refusal.kind == "copy" else None
        offered = None if holder is None else value_json({"found": holder})
        if (
            holder is None
            or piece.name not in refusal.pieces
            or holder not in state.rows
            or holder in {e.stands_for for e in entries}
            or any(c.value == offered for c in out)
        ):
            continue
        shown = tuple(
            fact_text(f.kind, f.entry_date, f.piece_date, labels.get(str(f.about), ""))
            for f in facts(piece, state.rows[holder], state.rows, state.picks)
        )
        out.append(Choice(str(offered), labels[holder], shown, offered == picked))
    if picked is not None and all(c.value != picked for c in out) and chosen is not None:
        target = str(chosen.get("found", ""))
        if dest_kind(chosen) == "found" and target in state.rows:
            row = state.rows[target]
            shown = tuple(
                fact_text(f.kind, f.entry_date, f.piece_date, labels.get(str(f.about), ""))
                for f in facts(piece, row, state.rows, state.picks)
            )
            out.append(Choice(picked, f"Found under another name: {labels[target]}", shown, True))
    return tuple(out)


def _date_question(state: ReviewState, q: DateQuestion, dest_label: str) -> Question:
    word = "Due" if q.kind == "due" else "Assigned"
    stored = state.values.get((q.kind, q.subject))
    options = tuple(
        (
            day.isoformat(),
            f"{word} {day_text(day)}" + (", as saved" if source == "as_saved" else ""),
            stored == day.isoformat(),
        )
        for source, day in q.options
    )
    legend = f"{'Due date' if q.kind == 'due' else 'Assigned date'} for {dest_label}"
    return Question(answer_field(q.kind, q.subject), legend, options)


def _dest_label(
    state: ReviewState, entry: PreviewEntry, labels: Mapping[str, str], title: str
) -> str:
    if entry.stands_for is None:
        due = f"due {day_text(entry.due)}" if entry.due else SAID["no_due"]
        return f"A new {title}, {due}"
    label = labels[entry.stands_for]
    if entry.kind == "linked":
        return f"Saved before as {label}"
    if entry.kind == "found":
        return f"Found under another name: {label}"
    return label


def _kind_line(entry: PreviewEntry, row: SavedRow | None, lead: Piece) -> str | None:
    """The kind Save writes or keeps there, said only where it writes something: her choice,
    the title's suggestion on a new assignment, or the saved assignment's own kind; nothing
    while the kind question waits."""
    if entry.nothing_new or "kind" in entry.open_questions:
        return None
    if entry.written_kind in KINDS:
        return KIND_LINE["chosen"].format(kind=KIND_WORD[entry.written_kind])
    if row is None:
        if lead.reading is None:
            return None
        return KIND_LINE["suggested"].format(kind=KIND_WORD[lead.reading.kind.value])
    if row.kind not in KIND_WORD:
        return None
    return KIND_LINE["saved"].format(kind=KIND_WORD[row.kind])


def _assigned_line(entry: PreviewEntry, row: SavedRow | None, members: Sequence[Piece]) -> str:
    """The assigned date saving leaves there: a saved assignment's own date stays where the
    cards carry none, said as saved; none where none is written."""
    if entry.assigned is None:
        return SAID["no_assigned_line"]
    if (
        row is not None
        and row.assigned == entry.assigned
        and all(m.assigned is None for m in members)
    ):
        return f"Assigned {long_day(entry.assigned)}, as saved."
    return f"Assigned {long_day(entry.assigned)}."


SAVED_DUE_FROM: Final = {
    SourceChannel.PARENT_ENTRY: "The family's",
    SourceChannel.STUDENT_REPORT: "Her report's",
}
"""Whose a saved due date is, by the channel the record keeps for it; any other channel, or
none, is the school's."""


def _whose_due(
    state: ReviewState, row: SavedRow | None, members: Sequence[Piece], tag: str, day: date
) -> str:
    """Where a date the due question offered came from, as the line beside the chosen date
    names it: the saved assignment's by the channel the record keeps for its due date; a
    card's as the school's, or as the teacher's note's where only a piece read from a note
    gives it."""
    if tag == "as_saved" and row is not None:
        channel = state.due_origins.get(row.assignment_id)
        return "The school's" if channel is None else SAVED_DUE_FROM.get(channel, "The school's")
    giving = [m for m in members if m.due == day]
    if giving and all(_from_a_note(m) for m in giving):
        return "The teacher's note's"
    return "The school's"


def _effect_lines(
    state: ReviewState,
    entry: PreviewEntry,
    labels: Mapping[str, str],
    until: str,
    last_open: bool,
    left_out: list[str] | None = None,
) -> list[str]:
    """What saving does with the dates a destination asked about, which instructions apply,
    and where else the cards' words are saved. Each line that says a date isn't saved and is
    removed from Blossom is also added to ``left_out``, where one is given."""
    row = state.rows.get(entry.stands_for) if entry.stands_for else None
    members = [state.by_name[n] for n in entry.pieces]
    lines = []
    if "title" in entry.open_questions:
        titles = typed_titles(members)
        holder = title_holder(members, row, state.rows)
        if holder is not None:
            lines.append(SAID["title_taken"].format(title=holder.title))
        elif entry.beside_new:
            lines.append(SAID["title_beside_new"].format(title=titles[0]))
        elif len(titles) == 1:
            lines.append(SAID["title_twice"].format(title=titles[0]))
        else:
            typed = " and ".join(f"“{title}”" for title in titles)
            lines.append(SAID["titles_differ"].format(titles=typed))
    asked = {
        q.kind: q
        for q in state.validation.of(entry.pieces[0]).questions
        if q.subject == subject_for(entry.dest, entry.pieces)
    }
    if "due" in asked and entry.due is not None and "due" not in entry.open_questions:
        others = [(tag, d) for tag, d in asked["due"].options if d != entry.due]
        for tag, other in others:
            lines.append(
                f"Due {day_text(entry.due)}, as you chose. "
                f"{_whose_due(state, row, members, tag, other)} {day_text(other)} is "
                "kept beside it, and her page will say the sources disagree."
            )
    if "assigned" in asked and entry.assigned and "assigned" not in entry.open_questions:
        if row is not None and row.assigned is not None:
            lines.append(
                f"Assigned {day_text(row.assigned)} stays, as you chose."
                if entry.assigned == row.assigned
                else f"Its assigned date becomes {day_text(entry.assigned)}, as you chose. "
                f"The saved {day_text(row.assigned)} isn't kept."
            )
        for _, other in asked["assigned"].options:
            if other == entry.assigned or (row is not None and other == row.assigned):
                continue
            if _held_by_days_in_one(state, entry.pieces):
                # Nothing of the group saves while two days of a row in it go to one
                # assignment, so no day is said to be left out of a save.
                continue
            lines.append(
                f"{day_text(other)} isn't saved; it is removed from Blossom when this review "
                "closes, right after saving, or by the next hourly cleanup if that step fails."
                if last_open
                else f"{day_text(other)} isn't saved with the homework; it stays in this review "
                f"until {until}, and is removed from Blossom by the next hourly cleanup after that."
            )
            if left_out is not None:
                left_out.append(lines[-1])
    if entry.instruction_choice is not None:
        lines.append(
            "Instructions that apply: "
            + "; ".join(f"\u201c{t}\u201d" for t in entry.instruction_choice)
            + "."
            if entry.instruction_choice
            else "None of the instructions shown apply."
        )
    holders = [labels[i] for i in entry.overlap if i in labels]
    if holders and entry.stands_for is not None:
        lines += [f"Also saved in {h}." for h in holders]
    elif holders:
        whose = "These cards' words are" if len(members) > 1 else "This card's words are"
        lines.append(f"{whose} also saved in {' and '.join(holders)}.")
    return lines


def _card_head(
    state: ReviewState,
    entry: PreviewEntry,
    labels: Mapping[str, str],
    until: str,
    last_open: bool,
    still_open: str | None,
) -> CardHead:
    """What saving adds there, as her week's card: under the saved assignment's class and
    title, or the lead card's for a new one, its due date, the school's words saving adds,
    then the assigned date, what saving does and the kind it writes or keeps."""
    row = state.rows.get(entry.stands_for) if entry.stands_for else None
    members = sorted((state.by_name[n] for n in entry.pieces), key=lambda p: p.name)
    lead = members[0]
    course, title = (row.course, row.title) if row is not None else (lead.course, lead.title)
    due = f"Due {long_day(entry.due)}" if entry.due else SAID["no_due_line"]
    words: tuple[tuple[str, str], ...] = ()
    if entry.dest[0] == "same":
        effect = SAID["left_as_saved"]
    elif entry.nothing_new:
        effect = SAID["already"]
    else:
        effect = SAID["new_assignment"] if row is None else SAID["updates"].format(title=row.title)
        if entry.new_title is not None:
            effect = f"{effect} {SAID['new_title'].format(title=entry.new_title)}"
        lead_in = "From the school:" if row is None else "Adds"
        words = tuple((lead_in, text) for text in entry.adds)
    kind = _kind_line(entry, row, lead)
    quiet = [_assigned_line(entry, row, members), effect if kind is None else f"{effect} {kind}"]
    if not entry.nothing_new and not entry.adds:
        quiet.insert(0, SAID["no_new_words"])
    quiet += note_lines(members)
    left_out: list[str] = []
    return CardHead(
        course,
        title,
        due,
        words,
        tuple(quiet),
        tuple(_effect_lines(state, entry, labels, until, last_open, left_out)),
        still_open,
        tuple(left_out),
    )


def _own_head(piece: Piece) -> CardHead:
    """A card with no destination yet, as it was read and corrected: its class, title, due
    date when settled, its words and its assigned date."""
    due = f"Due {long_day(piece.due)}" if piece.due and piece.due_resolved else None
    texts = row_texts_of(piece)
    assigned = (
        SAID["no_assigned_line"]
        if piece.assigned is None
        else f"Assigned {long_day(piece.assigned)}."
    )
    return CardHead(
        piece.course,
        piece.title,
        due,
        tuple(("From the school:", text) for text in texts),
        (assigned, *note_lines([piece])),
    )


def note_lines(pieces: Iterable[Piece]) -> list[str]:
    """For each piece read from a teacher's note: the school day it was first listed under,
    and, where the note settles no due date, its dates as text and never as choices: one
    date it mentions, with no milestone, in one line saying the due date is unclear;
    otherwise that it doesn't settle one, with the dates it could mean, each milestone's
    dates in one line for its words and the dates it names. After the milestones' lines, where
    they are for two or more different words, whatever their capitalization, one line says the
    note was read as one assignment: it says how the note was read, whatever date the family
    then gives it. A date in another year than the school day's is said with its year."""
    out: list[str] = []
    for piece in pieces:
        task = None if piece.reading is None else piece.reading.teacher_note
        if task is None:
            continue
        out.append(SAID["note_day"].format(day=long_day(task.first_day)))
        if task.deadline is not None or not (task.choices or task.milestones or task.named):
            continue
        year = task.first_day.year
        offered = list(dict.fromkeys((*task.choices, *task.named)))
        if not task.milestones and len(offered) == 1:
            out.append(SAID["note_mentions"].format(day=_day_in(offered[0], year)))
            continue
        out.append(SAID["note_open"])
        if task.choices:
            days = " or ".join(_day_in(day, year) for day in task.choices)
            out.append(SAID["note_could_mean"].format(days=days))
        out += _milestone_lines(task.milestones, year)
        if len({each.words.casefold() for each in task.milestones}) > 1:
            out.append(SAID["note_one_assignment"])
        if task.named:
            days = " and ".join(_day_in(day, year) for day in task.named)
            out.append(SAID["note_names"].format(days=days))
    return out


def _milestone_lines(milestones: Iterable[Milestone], year: int) -> list[str]:
    """One line for each milestone's words, in the order the note gives them, saying each
    date given for those words in order, with its year when it is not ``year``."""
    days: dict[str, list[str]] = {}
    for each in milestones:
        days.setdefault(each.words, []).append(_day_in(each.day, year))
    out: list[str] = []
    for words, said in days.items():
        if len(said) == 1:
            out.append(SAID["note_milestone_one"].format(words=words, day=said[0]))
        elif len(said) == 2:
            out.append(
                SAID["note_milestone_two"].format(words=words, first=said[0], second=said[1])
            )
        else:
            out.append(
                SAID["note_milestone_many"].format(
                    words=words, days=", ".join(said[:-1]), last=said[-1]
                )
            )
    return out


def _day_in(day: date, year: int) -> str:
    """A day as her week's card says it, with its year when it is not ``year``."""
    return long_day(day) if day.year == year else f"{long_day(day)}, {day.year}"


def row_texts_of(piece: Piece) -> tuple[str, ...]:
    """A piece's instruction texts as corrected, in reading order."""
    if piece.reading is None:
        return tuple(sorted(piece.words))
    return tuple(dict.fromkeys(i.text for i in piece.reading.instructions))


def _preview_text(state: ReviewState, entry: PreviewEntry, labels: Mapping[str, str]) -> list[str]:
    """What saving does there, as an offer's lines say it in one paragraph."""
    head = _card_head(state, entry, labels, "", False, None)
    lines = [] if head.due is None else [f"{head.due}."]
    lines += [f"{lead} \u201c{text}\u201d" for lead, text in head.words]
    return [*lines, *head.quiet, *head.lines]


def _days_in_one(state: ReviewState, names: Iterable[str]) -> set[str]:
    """The pieces among ``names`` that are days of one row going to one assignment, which
    keeps their group open (a ``split_siblings`` refusal)."""
    held = set(names)
    return {
        name
        for unit in state.validation.units
        for refusal in unit.refusals
        if refusal.kind == "split_siblings"
        for name in refusal.pieces
        if name in held
    }


def _held_by_days_in_one(state: ReviewState, names: Iterable[str]) -> bool:
    """Whether the group these pieces are in stays open because two days of one row in it go
    to one assignment, whichever of its destinations these go to."""
    held = set(names)
    return any(
        refusal.kind == "split_siblings"
        for unit in state.validation.units
        if held & set(unit.unit)
        for refusal in unit.refusals
    )


def _goes_to(state: ReviewState, piece: Piece, value: str | None, labels: Mapping[str, str]) -> str:
    """Where a destination value sends a piece, as an offer's moves name it."""
    if value is None:
        return "no choice yet"
    chosen = value_of(value)
    kind = dest_kind(chosen)
    if kind == "new":
        return f"a new {piece.title} ({chosen['new']})"
    return labels.get(str(chosen[kind]), str(chosen[kind]))


def _conflict_lines(
    refusal: Refusal, state: ReviewState, places: Mapping[str, int], labels: Mapping[str, str]
) -> tuple[str, ...]:
    chosen = state.mapping.get(refusal.pieces[0])
    return _days_in_one_said(
        refusal.pieces, None if chosen is None else value_json(chosen), state, places, labels
    )


def _days_in_one_said(
    names: Sequence[str],
    value: str | None,
    state: ReviewState,
    places: Mapping[str, int],
    labels: Mapping[str, str],
) -> tuple[str, ...]:
    """What a card says beside where it goes while it and another day of its row go to one
    assignment: the refusal, then the destination they go to and what to change. Two days are
    named as cards; three or more, the days of the refusal alone, are listed by day."""
    pieces = [state.by_name[n] for n in names]
    dest = _goes_to(state, pieces[0], value, labels)
    if len(pieces) > 2:
        days = [
            (
                day_text(piece.assigned) + _told_apart(state, places, piece)
                if piece.assigned
                else piece_text(places, piece)
            )
            for piece in pieces
        ]
        # A saved assignment's name can end with its words' own full stop, inside the quotes.
        ended = dest if dest.endswith(".\u201d") else f"{dest}."
        said = SAID["all_go"].format(days=", ".join(days[:-1]) + f", and {days[-1]}", dest=ended)
    else:
        cards = " and ".join(_day_card(state, places, piece) for piece in pieces)
        said = SAID["both_go"].format(cards=cards[:1].upper() + cards[1:], dest=dest)
    named = " and ".join(piece_text(places, piece) for piece in pieces)
    return (
        f"{named} are different days of one row, so they can't go to the same assignment.",
        said,
    )


def _told_apart(state: ReviewState, places: Mapping[str, int], piece: Piece) -> str:
    """Where a day of a split row was read, in brackets, when another day of its row on the
    page has the same assigned day (one corrected to the other's): the day alone names two."""
    same = [
        other
        for other in state.by_name.values()
        if other.key == piece.key and other.split and other.assigned == piece.assigned
    ]
    if len(same) < 2:
        return ""
    return " (" + ("; ".join(card_text(places, c) for c in piece.cards) or "a card") + ")"


def _day_card(state: ReviewState, places: Mapping[str, int], piece: Piece) -> str:
    """A day of a split row as a short line names it, by its assigned day, and by where it was
    read too when another day of its row has the same day."""
    if piece.split and piece.assigned:
        return f"the {day_text(piece.assigned)} card{_told_apart(state, places, piece)}"
    return piece_text(places, piece)


def _refusal_text(
    refusal: Refusal, state: ReviewState, places: Mapping[str, int], labels: Mapping[str, str]
) -> str:
    cards = " and ".join(piece_text(places, state.by_name[n]) for n in refusal.pieces)
    if refusal.kind == "split_siblings":
        return f"{cards} are different days of one row, so they can't go to the same assignment."
    dest, holder = refusal.named
    return (
        f"{cards} would copy the words of {labels.get(holder, holder)} into "
        f"{labels.get(dest, dest)}, so this group isn't saved."
    )


def _offer_shown(
    offer: Offer,
    shown: Sequence[PreviewEntry],
    state: ReviewState,
    places: Mapping[str, int],
    labels: Mapping[str, str],
    page_key: bytes,
    version: int,
    form_id: str,
    days: Collection[str] = (),
) -> tuple[OfferShown, OutsideForm]:
    def where(value: str | None, piece: Piece) -> str:
        return _goes_to(state, piece, value, labels)

    before = dict(offer.moved_from)
    moves = tuple(
        f"{piece_text(places, state.by_name[n])}: from {where(before.get(n), state.by_name[n])}"
        f" to {where(v, state.by_name[n])}"
        for n, v in offer.changes
    )
    moved = {n for n, _ in offer.changes}
    lines = []
    for entry in shown:
        if not moved & set(entry.pieces):
            continue
        title = state.by_name[entry.pieces[0]].title
        label = _dest_label(state, entry, labels, title)
        lines.append(f"{label}: " + " ".join(_preview_text(state, entry, labels)))
    fields = [("version", str(version)), ("press", "keep")]
    fields += [(answer_field("destination", n), v) for n, v in offer.changes]
    fields.append(("offer", page_check(page_key, fields)))
    form = OutsideForm(f"offer-{form_id}", "review", tuple(fields))
    effects = (
        tuple(
            SAID["sends"].format(
                card=_day_card(state, places, state.by_name[n]),
                dest=where(v, state.by_name[n]),
            )
            for n, v in offer.changes
        )
        if days
        else ()
    )
    return OfferShown(moves, tuple(lines), form.id, effects), form


def signed_action(action: str, page_key: bytes, version: int) -> OutsideForm:
    """A small signed form for a press on the whole review, "Discard the review" or "Not
    hers", at the page's version: its id is its action."""
    signed = [("version", str(version))]
    signed.append(("check", page_check(page_key, [*signed, ("action", action)])))
    return OutsideForm(action, action, tuple(signed))


def _names(
    images: Sequence[ImageName],
    values: Mapping[tuple[str, str], str],
    frozen: bool = False,
    drawn: Collection[str] | None = None,
) -> tuple[list[NameQuestion], set[str]]:
    """The name questions, and the images whose rows wait on one. Once some homework is saved,
    no screenshot can be removed, so none offers "Remove only this screenshot". The question for
    screenshots showing no name covers only those a row the review offers draws a card or a
    joined note from (``drawn``, by SHA-256, from ``name_scope``), ticked or not, so a save
    draws on none it didn't name, and names each one beneath it."""
    out: list[NameQuestion] = []
    waiting: set[str] = set()
    missing = [i for i in images if i.status == "missing" and (drawn is None or i.sha256 in drawn)]
    if missing:
        got = values.get(("name", "missing"))
        places = sorted(i.place for i in missing)
        out.append(
            NameQuestion(
                answer_field("name", "missing"),
                f"No student name was found on {len(missing)} screenshot"
                f"{'' if len(missing) == 1 else 's'}. Confirm these are her homework before "
                "saving.",
                (("confirmed", "These are her homework", got == "confirmed"),),
                (),
                notes=(
                    f"{screenshots_named(places)} show{'s' if len(places) == 1 else ''} no "
                    "student name.",
                ),
            )
        )
        if got != "confirmed":
            waiting |= {i.sha256 for i in missing}
    by_form: dict[str, list[ImageName]] = {}
    for image in images:
        if image.status not in ("matches", "missing") and image.form is not None:
            by_form.setdefault(image.form, []).append(image)
    for form, shown in by_form.items():
        got = values.get(("name", form))
        first = shown[0]
        said = (
            f"Screenshot {first.place} names {first.name}. Is this her name? Answer before "
            "saving its rows."
            if first.status == "first_use"
            else f"Screenshot {first.place} names {first.name}, which isn't her confirmed name. "
            "Answer before saving its rows."
        )
        out.append(
            NameQuestion(
                answer_field("name", form),
                said,
                (
                    ("hers", "Yes, this is her name", got == "hers"),
                    ("misread", "The name was misread", got == "misread"),
                ),
                ()
                if frozen
                else tuple(
                    (
                        i.image_id,
                        "Remove only this screenshot"
                        if len(shown) == 1
                        else f"Remove only screenshot {i.place}",
                    )
                    for i in shown
                ),
            )
        )
        if got not in ("hers", "misread"):
            waiting |= {i.sha256 for i in shown}
    return out, waiting


def _split_question(
    row: ScreenshotRow, places: Mapping[str, int], values: Mapping[tuple[str, str], str]
) -> Question:
    stored = values.get(("split", row.key))
    options = [
        (
            json.dumps(["one", day.day.isoformat()]),
            f"Assigned {day_text(day.day)} ("
            + "; ".join(card_text(places, c) for c in day.sources)
            + ")",
            stored == json.dumps(["one", day.day.isoformat()]),
        )
        for day in row.assigned
    ]
    options.append((json.dumps("split"), SAID["split_apart"], stored == json.dumps("split")))
    legend = f"{row.reading.title}: {SAID['split']}"
    cards = "; ".join(card_text(places, c) for day in row.assigned for c in day.sources)
    return Question(
        answer_field("split", row.key),
        legend,
        tuple(options),
        about=f"{row.reading.title} ({cards})",
    )


def _dates_chosen(
    state: ReviewState, unit: UnitCheck, choices: Mapping[str, tuple[str, ...]]
) -> dict[tuple[str, str], str]:
    """Each due or assigned date of this group that a page giving a press's choices back shows
    chosen as posted, by its question, where the answers held have another or none: the one date
    posted for the question, among those it offers."""
    chosen = {}
    for q in unit.questions:
        posted = choices.get(answer_field(q.kind, q.subject), ())
        if len(posted) != 1 or posted[0] == state.values.get((q.kind, q.subject)):
            continue
        if posted[0] in {day.isoformat() for _, day in q.options}:
            chosen[(q.kind, q.subject)] = posted[0]
    return chosen


def rows_shown(
    state: ReviewState,
    *,
    places: Mapping[str, int],
    images: Sequence[ImageName],
    page_key: bytes,
    version: int,
    progress_revision: int,
    acceptance: str,
    until: str,
    corrections: Corrections,
    selected: frozenset[str] | None = None,
    open_keys: Sequence[str] = (),
    unread: Sequence[UnreadCard] = (),
    unsaved: frozenset[tuple[str, str]] = frozenset(),
    frozen: bool = False,
    image_ids: Mapping[str, str] | None = None,
    href: str = "",
    both: frozenset[str] = frozenset(),
    choices: Mapping[str, tuple[str, ...]] | None = None,
    conflicted: Mapping[str, tuple[str, ...]] | None = None,
    own: frozenset[str] = frozenset(),
    progress: Corrections | None = None,
    destinations: Mapping[str, str] | None = None,
    sent_twice: frozenset[str] = frozenset(),
    unresolved: Mapping[str, tuple[str, ...]] | None = None,
    twice: Mapping[str, tuple[str, ...]] | None = None,
    opened: frozenset[str] = frozenset(),
    signed_digests: Mapping[str, tuple[str, ...]] | None = None,
    shown_signed: Mapping[str, tuple[str, ...]] | None = None,
    retaken: frozenset[str] = frozenset(),
    chosen_here: frozenset[str] = frozenset(),
    left_off: frozenset[str] = frozenset(),
    held_back: frozenset[str] = frozenset(),
    basis_signed: Mapping[str, tuple[str, ...]] | None = None,
    held_moved: frozenset[str] = frozenset(),
) -> RowsShown:
    """The review's rows: the name questions, the split questions, and one group of what
    saving adds per unit, each destination as her week's card with the cards going there and
    its own questions, each card with its source, its questions about what was read, its fold
    of corrections and where it goes, a row's boxes and Type on its first open card not read from
    a teacher's note, where the row has one, whatever its cards are answered; then the group's
    refusals, offers and tick, plus the signed fields the review form carries. A joined note's
    tick a refused press sent twice with different answers (``sent_twice``, by field) says so
    in its own fieldset; one sent twice or marked so and left unanswered (``unresolved``, with
    the values sent) is offered as the actual choice, neither side chosen, both signed. A box or
    answer of one value a refused press sent twice with different values (``twice``, by field,
    with the values sent) names both at that field, the box's fold open, none of the answer's
    options chosen. The cards named in ``opened``, and any with a box refused or marked, show
    their boxes open. A page that shows no review of its typing (Correct what was read, any press
    refused whole before a store, or a Save refused for corrections no review showed) signs each
    group's digests as its post carried them (``signed_digests``) and signs none of the words it
    carries beside a date box. Any page given its post's signatures (``shown_signed``: a plain
    load, and every page with a post but one an accepted Review changes press made, a form that
    posts no ticks included) signs each correction its post's page signed as shown as that page
    signed it, whatever the box
    holds, and signs no correction of its own: words a review showed stay reviewed, and a Save
    from it with other typing is refused as not reviewed. A group the family ticked (``selected``)
    that waits for its
    destination keeps its tick, signed with no digests, so the destination is the only thing
    asked. A group asked whether its teacher's note is homework saved before
    (``OCCURRENCE_QUESTIONS``) is offered its tick unselected, signed the same way, so it can be
    ticked and saved with the question open: that Save is held. A card whose press's typing
    took its destination back (``retaken``) says why it asks again, and its group is kept back
    as a held group is, whatever answer is stored for it, each of its cards shown as read and
    corrected with no update proposed, as its Save writes none. A group holding a card whose
    destination the press chose (``chosen_here``) is shown ticked, unless it holds a card of a
    group that press unticked (``left_off``). The page signs the destinations and ticks it
    shows, for the next press to tell a choice from an answer carried, and which groups it shows
    ready.
    A group holding a card a Save held back (``held_back``) shows its effect, is signed with no
    digests and is not ready, so only Review changes leads to its Save. A group holding a card
    whose destination a press refused whole moved (``held_moved``) is held the same way, its
    destination left chosen, and proposes nothing, each of its cards shown as read and corrected,
    until Review changes shows its effect; every other group keeps its signed digests. A group
    holding a card
    whose correction the page shows and doesn't sign as shown, words carried beside a date box
    apart, is not ready, and Save isn't offered beside it (``UnitShown.unreviewed``). Apart from
    what it signs as shown, a page
    carrying its post's signatures carries the words its post's page signed as the basis of its
    choices (``basis_signed``, ``BASIS``), and one given none (a plain load, or a form that posts
    no ticks) signs the corrections it draws as that basis: the next press tells words changed
    since a choice from words no review showed since the page was loaded."""
    values = dict(state.values)
    image_ids = image_ids or {}
    reworked: dict[tuple[str, ...], list[tuple[Offer, Sequence[PreviewEntry]]]] = {}
    for unit in state.validation.units:
        if not unit.refusals:
            continue
        entry_values = {
            n: [e.value for e in state.entries.get(n, []) if e.kind != "find"] for n in unit.unit
        }

        def recheck(mapping: Mapping[str, Destination]) -> Validation:
            return state.rework(mapping)[0]

        reworked[unit.unit] = [
            (
                offer,
                state.rework({**state.mapping, **{n: value_of(v) for n, v in offer.changes}})[1],
            )
            for offer in offers(
                state.pieces, state.mapping, unit, entry_values, recheck, state.rows
            )
        ]
    labels = page_labels(state, [pair for found in reworked.values() for pair in found])
    names, waiting = _names(images, values, frozen, name_scope(state))
    splits = tuple(_split_question(r, places, values) for r in state.asking)

    def first_card(piece: Piece) -> tuple[int, int, str]:
        cards = [(places.get(c.sha256, 0), c.place) for c in piece.cards] or [(0, 0)]
        return (*min(cards), piece.name)

    open_pieces = sorted(state.open, key=first_card)
    order = {piece.name: index for index, piece in enumerate(open_pieces)}
    finds = {piece.name: f"find-{number}" for number, piece in enumerate(open_pieces, 1)}
    choices_at = {piece.name: f"card-{number}" for number, piece in enumerate(open_pieces, 1)}
    folds = {piece.name: f"fix-{number}" for number, piece in enumerate(open_pieces, 1)}
    # A row's Class, Title, Instructions and Type are drawn on its first open card not read
    # from a teacher's note: a note's card can be answered the same homework, which hides them,
    # while its row's school cards still save, and an answer must not move the boxes a press
    # has signed. Where every open card of the row is read from a note, they are on its first.
    first_of_row: dict[str, str] = {}
    for piece in open_pieces:
        if not _from_a_note(piece):
            first_of_row.setdefault(piece.key, piece.name)
    for piece in open_pieces:
        first_of_row.setdefault(piece.key, piece.name)
    confirm_on: dict[tuple[str, str, str], str] = {}
    asking: dict[tuple[str, str, str], list[Piece]] = {}
    for piece in open_pieces:
        for field in sorted(confirm_fields(piece)):
            # A date's question is its own piece's, on its card; any other field's is its
            # row's, on the row's first open card. One a selected joined note brought has a
            # subject of its own (``confirm_of``) and is asked on the card the note joins.
            whose = confirm_owner(piece, field)
            asked = (whose, field, confirm_of(piece, field))
            # A note that is a card of its own in a split row is asked about its instructions
            # on its own card (``confirm_owner``).
            apart = (
                field in PIECE_FIELDS
                or bool(noting(piece, field))
                or (whose == piece.name and note_on_its_own_card(piece))
            )
            confirm_on.setdefault(asked, piece.name if apart else first_of_row[piece.key])
            asking.setdefault(asked, []).append(piece)
    previews = {e.dest: e for e in state.preview}
    # A page that gives a press's choices back shows its dates chosen as posted (``_carried``),
    # so what it says saving does is worked out with those, each group's with its own alone: a
    # date not saved yet in another group changes nothing here until that group is saved. Which
    # groups are ready, their ticks and what the page signs stay on the answers held.
    as_chosen = dict(previews)
    for unit in state.validation.units:
        if dated := _dates_chosen(state, unit, choices or {}):
            as_chosen.update((e.dest, e) for e in state.redated(unit.unit, dated))
    digests = unit_digests(state)
    asks_where = frozenset(
        name for unit in state.validation.units if retaken & set(unit.unit) for name in unit.unit
    )
    unproposed = asks_where | frozenset(
        name for unit in state.validation.units if held_moved & set(unit.unit) for name in unit.unit
    )
    wordless: dict[str, list[tuple[str, str]]] = {}
    for place, owner in sorted(
        ((c, p) for p in open_pieces for c in (*own_wordless(p), *own_carried(p))),
        key=lambda found: (places.get(found[0].sha256, 0), found[0].place),
    ):
        label = SAID["wordless_box"].format(shot=places.get(place.sha256, 0), card=place.place + 1)
        wordless.setdefault(owner.key, []).append((wordless_field(place), label))

    # Each day of a row that goes where another day of it goes, with what its card says beside
    # where it goes and the id of its group's offered changes.
    conflicts: dict[str, tuple[tuple[str, ...], str]] = {}

    def card_of(piece: Piece, head: CardHead | None) -> CardShown:
        about = piece_text(places, piece)
        own = first_of_row[piece.key] == piece.name
        checks: list[Question] = []
        if piece.due_choices and not settles_due(piece, corrections):
            got = values.get(("due_read", piece.name))
            checks.append(
                Question(
                    answer_field("due_read", piece.name),
                    SAID["due_differs"],
                    tuple(
                        (day.isoformat(), due_option(piece, day), got == day.isoformat())
                        for day in piece.due_choices
                    ),
                    about=about,
                )
            )
        checks += joined_questions(piece, values, about)
        for (whose, field, subject), host in confirm_on.items():
            if host != piece.name:
                continue
            if field in PIECE_FIELDS:
                fold = folds[host]
            elif whose == piece.name and note_on_its_own_card(piece):
                # A note on its own card in a split row: its instructions have a box only
                # where one of its cards was read with no words, in the row's fold. Words
                # typed there answer nothing while another of its cards read words the reader
                # wasn't sure of, so the correction isn't offered then.
                typing_answers = own_wordless(piece) and not own_unsure_words(piece)
                fold = folds[first_of_row[piece.key]] if typing_answers else ""
            else:
                fold = folds[first_of_row[whose]]
            # A row's question stands for every open piece unsure of that field under the
            # same subject, and a date's for its own piece, as "Still to answer" and the save
            # read them.
            askers = asking[(whose, field, subject)]
            notes = noting(askers[0], field)
            # The card's own confirmation, given with no marking note ticked, travels hidden
            # beside the question that names the notes, so it stands once they are unticked.
            alone = ("confirm", confirm_subject(whose, field))
            kept = bool(notes) and alone in values and (whose, field, alone[1]) not in confirm_on
            checks.append(
                dataclasses.replace(
                    confirm_question(askers[0], field, values, fold),
                    about=about
                    + "".join(
                        SAID["note_place"].format(place=card_text(places, card))
                        for note in notes
                        for card in note.places
                    ),
                    answered=all(fold_answers(p, field, corrections) for p in askers),
                    marks=((answer_field(*alone), values[alone]),) if kept else (),
                )
            )
        read = piece.as_read
        none_confirmed = (
            read is not None
            and read.assigned is None
            and "heading" in confirm_fields(piece)
            and values.get(("confirm", confirm_of(piece, "heading"))) == "as_read"
        )
        boxes = fold_boxes(
            piece, own, corrections, unsaved, both, wordless.get(piece.key, ()), none_confirmed
        )
        if twice:
            boxes = tuple(_box_twice(box, twice) for box in boxes)
        sources = tuple(
            (
                SAID["source"].format(shot=places.get(c.sha256, 0), card=c.place + 1),
                f"{href}/images/{image_ids[c.sha256]}" if c.sha256 in image_ids else "",
                str(places.get(c.sha256, 0)),
            )
            for c in piece.cards
        )
        read_as = None
        course, title = (
            (piece.course, piece.title)
            if piece.as_read is None
            else (piece.as_read.course, piece.as_read.title)
        )
        if head is not None and (folded(head.course), folded(head.title)) != (
            folded(course),
            folded(title),
        ):
            named = title if folded(course) == folded(head.course) else f"{course}: {title}"
            read_as = SAID["read_as"].format(title=named)
        piece_choices = _choices(state, piece, piece.name in state.defaulted, labels)
        stored = state.mapping.get(piece.name)
        control = PieceControl(
            piece.name,
            piece_choices,
            finds[piece.name],
            piece.name in state.defaults and piece.name not in state.stored,
            piece.name in state.validation.of(piece.name).stale,
            SAID["lost_correction"] if piece.name in state.lost | retaken else None,
            choices_at[piece.name],
            question=_destination_question(state, piece),
            conflict=conflicts.get(piece.name, ((), ""))[0],
            changes=conflicts.get(piece.name, ((), ""))[1],
        )
        kind = None
        if own:
            got = values.get(("kind", piece.key))
            row_pieces = [p for p in open_pieces if p.key == piece.key]
            kind = Question(
                answer_field("kind", piece.key),
                SAID["type"],
                (
                    ("HOMEWORK", SAID["homework"], got == "HOMEWORK"),
                    ("TASK", SAID["task"], got == "TASK"),
                ),
                helper=SAID["type_helper"],
                about=about,
                notes=_type_lines(state, row_pieces, labels, places, as_chosen, asks_where),
            )
        same = "" if stored is None or not same_answer(stored) else value_json(stored)
        if same:
            row_same = all(
                same_answer(state.mapping.get(p.name, {}))
                for p in open_pieces
                if p.key == piece.key
            )
            boxes = tuple(_same_waives(box, row_same) for box in boxes)
        card = CardShown(
            piece.name,
            about,
            sources,
            read_as,
            tuple(checks),
            boxes,
            folds[piece.name],
            any(box.refused for box in boxes),
            dates_said(piece, places),
            control,
            kind,
            piece.name in opened or any(box.refused or box.marks for box in boxes),
            same,
        )
        if card.left_as_saved:
            # The fold is not drawn, so a question leads to no "Correct what was read" link.
            card = dataclasses.replace(
                card, checks=tuple(dataclasses.replace(q, fold="") for q in card.checks)
            )
        return card

    ordered = sorted(
        state.validation.units, key=lambda u: min(first_card(state.by_name[n]) for n in u.unit)
    )
    forms = [OutsideForm(form_id, "find", (("piece", name),)) for name, form_id in finds.items()]
    shown_units = []
    kept_ticks: set[str] = set()
    unsigned: set[str] = set()
    for number, unit in enumerate(ordered, 1):
        last_open = set(unit.unit) >= {p.name for p in open_pieces}
        days = _days_in_one(state, unit.unit)
        changes = f"changes-{number}" if days and reworked.get(unit.unit) else ""
        for refusal in unit.refusals:
            if refusal.kind == "split_siblings":
                said = _conflict_lines(refusal, state, places, labels)
                conflicts.update(dict.fromkeys(refusal.pieces, (said, changes)))
        blocks: list[tuple[int, BlockShown]] = []
        placed: set[str] = set()
        still_any = False
        still_names: set[str] = set()
        for dest, names_there in state.validation.destinations.items():
            if not set(names_there) <= set(unit.unit) or dest not in previews:
                continue
            entry = previews[dest]
            members = sorted((state.by_name[n] for n in entry.pieces), key=first_card)
            still = _still_open(entry, members, values, waiting, corrections)
            still_any = still_any or bool(still)
            still_names.update(still)
            shown_as = as_chosen[dest]
            left = _still_open(shown_as, members, values, waiting, corrections)
            said_open = (
                None
                if not left
                else "Still to answer: " + ", ".join(OPEN_NAMES[q] for q in left) + "."
            )
            label = _dest_label(state, shown_as, labels, members[0].title)
            questions = tuple(_dest_questions(state, entry, label, values))
            placed |= set(entry.pieces)
            if unproposed & set(unit.unit):
                # Its Save writes none of this group, so the page proposes nothing for it. The
                # destination's questions stay, on its first card, so their answers carry.
                blocks += [
                    (
                        order[member.name],
                        BlockShown(
                            dataclasses.replace(
                                _own_head(member), still_open=None if at else said_open
                            ),
                            (card_of(member, None),),
                            () if at else questions,
                            not at,
                        ),
                    )
                    for at, member in enumerate(members)
                ]
                continue
            head = _card_head(state, shown_as, labels, until, last_open, said_open)
            blocks.append(
                (
                    min(order[m.name] for m in members),
                    BlockShown(
                        head,
                        tuple(card_of(m, head) for m in members),
                        questions,
                        conflict=bool(days & set(entry.pieces)),
                    ),
                )
            )
        for name in unit.unit:
            if name in placed:
                continue
            piece = state.by_name[name]
            blocks.append(
                (order[name], BlockShown(_own_head(piece), (card_of(piece, None),), (), False))
            )
        blocks.sort(key=lambda block: block[0])
        refusals = tuple(_refusal_text(r, state, places, labels) for r in unit.refusals)
        shown_offers: list[OfferShown] = []
        for index, (offer, reshown) in enumerate(reworked.get(unit.unit, []), 1):
            shown, form = _offer_shown(
                offer, reshown, state, places, labels, page_key, version, f"{number}-{index}", days
            )
            shown_offers.append(shown)
            forms.append(form)
        keys = json.dumps(sorted({state.by_name[n].key for n in unit.unit}), separators=(",", ":"))
        leave = [("version", str(version)), ("keys", keys)]
        leave.append(("check", page_check(page_key, leave)))
        forms.append(OutsideForm(f"leave-{number}", "set-aside", tuple(leave)))
        # The one decision each group gets. Destination: asked until every card has one. Ready:
        # a destination whose effect is shown and signed (``unit_digests``), with any open
        # question one that effect already covers, so the answer and the tick save in one press.
        destination_asked = bool(unit.unanswered or unit.stale)
        kept_back = bool((held_back | retaken | held_moved) & set(unit.unit))
        if kept_back:
            unsigned.add(unit_name(unit.unit))
        # A correction shown on a card of this group that the page doesn't sign as shown: no
        # review showed it, so the group waits for Review changes. Words carried beside a date
        # box keep their own signature.
        unreviewed = shown_signed is not None and any(
            box.carried is None and _drawn_unsigned(box.subject, corrections, shown_signed)
            for _, block in blocks
            for card in block.cards
            for box in card.boxes
        )
        ready = (
            not kept_back
            and not unreviewed
            and unit_name(unit.unit) in digests
            and (
                (unit.ready and not still_any)
                or (
                    unit_name(unit.unit) in state.ready_answered
                    and still_names <= ONE_PRESS_QUESTIONS
                )
            )
        )
        held = sorted((state.by_name[n] for n in unit.unit), key=first_card)
        chosen_blocks = sum(1 for _, block in blocks if block.chosen)
        note = _note_standing(held)
        unit_keys = {state.by_name[name].key for name in unit.unit}
        # Selected: apart from readiness, so an open question never takes a selection away. A
        # destination chosen on a press whose choices come back selects its group, unless the same
        # press unticked it. A plain load with no saved progress selects a group only on the
        # page's own default: an answer restored from what is stored selects nothing.
        chose_it = bool(chosen_here & set(unit.unit)) and not left_off & set(unit.unit)
        if selected is not None:
            is_selected = chose_it or unit_keys <= selected
        else:
            is_selected = chose_it or _selected_by_default(state, unit)
        # A group with a destination always draws its tick. A selected group whose destination
        # is asked keeps drawing it, signed with no digests, so it is never read as an untick.
        has_destination = (
            unit_name(unit.unit) in digests and not destination_asked and not unit.refusals
        )
        tick_kept = destination_asked and is_selected
        # A group asked whether its teacher's note is homework saved before draws its tick
        # unselected too, signed the same way: ticked and saved with the question open, it is
        # held, stays selected and asks.
        tick_offered = destination_asked and bool(_asked_as(blocks) & OCCURRENCE_QUESTIONS)
        if tick_kept or tick_offered:
            kept_ticks.add(unit_name(unit.unit))
        shown_units.append(
            UnitShown(
                unit_name(unit.unit),
                tuple(block for _, block in blocks),
                has_destination or tick_kept or tick_offered,
                is_selected and (has_destination or tick_kept),
                _waits(unit, _asked_as(blocks)),
                refusals,
                tuple(shown_offers),
                f"leave-{number}",
                f"saving-{number}",
                "; ".join(piece_text(places, m) for m in held),
                SAID["tick_one"] if chosen_blocks <= 1 else SAID["tick_many"],
                note,
                ready,
                still_any,
                tuple(
                    OPEN_NAMES[question]
                    for question in sorted(
                        {*still_names, *(_asked_as(blocks) if destination_asked else ())}
                    )
                ),
                unreviewed,
                refusals_left=tuple(
                    _refusal_text(r, state, places, labels)
                    for r in unit.refusals
                    if r.kind != "split_siblings"
                ),
                changes=changes,
            )
        )
    shown_units = _placed(names, splits, shown_units)
    names = [dataclasses.replace(q, anchor=f"ask-{n}") for n, q in enumerate(names, 1)]
    splits = tuple(
        dataclasses.replace(q, anchor=f"ask-{n}") for n, q in enumerate(splits, len(names) + 1)
    )
    shown_units = _unresolved_ticks(shown_units, unresolved or {})
    marks = own | {state.by_name[name].key for name in own if name in state.by_name}
    names, splits, shown_units, not_carried, beyond_its_save = _carried(
        names, splits, shown_units, choices or {}, conflicted or {}, marks
    )
    shown_units = _as_shown(shown_units, state, places, labels)
    asked_fields: list[tuple[str, Sequence[str]]] = [
        *((q.field, [o[0] for o in q.options]) for q in names),
        *((q.field, [o[0] for o in q.options]) for q in splits),
    ]
    # Each mark of a field sent twice, with the values it holds, is signed with the page, so a
    # post whose marks differ (one dropped, added or changed) is not the page signed.
    signed_marks: list[tuple[str, str]] = [
        *(mark for q in names for mark in q.marks),
        *(mark for q in splits for mark in q.marks),
    ]
    for shown_unit in shown_units:
        if shown_unit.ticked:
            asked_fields.append((TICKED_SHOWN + shown_unit.unit, ("ticked",)))
        if shown_unit.ready:
            mark = READY_ASKING if shown_unit.asking else READY_WHOLE
            asked_fields.append((READY_SHOWN + shown_unit.unit, (mark,)))
        for block in shown_unit.blocks:
            for card in block.cards:
                destination = answer_field("destination", card.name)
                asked_fields.append((destination, [c.value for c in card.control.choices]))
                shows = [c.value for c in card.control.choices if c.checked]
                if shows and destination not in (twice or {}):
                    # An answer sent twice shows none of its options chosen (``_answers_twice``).
                    asked_fields.append((CHOSEN_SHOWN + card.name, (_destination_text(shows[0]),)))
                signed_marks += card.control.marks
                for question in (*card.checks, *((card.type,) if card.type else ())):
                    asked_fields.append((question.field, [o[0] for o in question.options]))
                    signed_marks += question.marks
                for box in card.boxes:
                    asked_fields.append((box.name, ()))
                    if box.carried is not None and signed_digests is None:
                        # The words this page shows beside the box, signed as shown; a page that
                        # signs its post's digests in place of its own signs none, so a Save from
                        # it is checked against the saved progress alone.
                        asked_fields.append((box.carried[0], (carried_digest(box.carried[1]),)))
                    box_key, box_field = json.loads(box.subject)
                    box_shown = corrections.get(box_key, {})
                    if shown_signed is None and box_field in box_shown:
                        # The correction this page shows on the card, signed as shown, so a Save
                        # carrying one no review showed is told from it on any group, whether or
                        # not the group has digests; signed only where the page signs its own, a
                        # page carrying its post's signatures signing those (``shown_signed``).
                        as_shown = (shown_digest(box_shown[box_field]),)
                        asked_fields.append((SHOWN + box.subject, as_shown))
                    elif basis_signed is None and box_field in box_shown:
                        # The correction a page with nothing to carry draws, signed as the basis
                        # of the choices it shows and not as shown.
                        drawn = (shown_digest(box_shown[box_field]),)
                        asked_fields.append((BASIS + box.subject, drawn))
                    signed_marks += box.marks
                    if box.none is not None:
                        asked_fields.append((box.none[0], ("none",)))
                    if box.marks and box.empty is not None:
                        asked_fields.append((EMPTY + box.subject, (EMPTY_VALUE,)))
            for question in block.questions:
                asked_fields.append((question.field, [o[0] for o in question.options]))
                signed_marks += question.marks
    if shown_signed is not None:
        # The words its post's page signed as shown travel as signed, whatever the boxes hold.
        asked_fields += [(SHOWN + box, signed) for box, signed in shown_signed.items()]
        # So do the words it signed as the basis of its choices.
        asked_fields += [(BASIS + box, signed) for box, signed in (basis_signed or {}).items()]
    # An answer sent twice is marked below (``_answers_twice``) with the values sent.
    answers_asked = {name for name, _ in asked_fields if name.startswith("answer:")}
    signed_marks += [
        (f"{UNRESOLVED}{field}", json.dumps(list(values)))
        for field, values in sorted((twice or {}).items())
        if field in answers_asked
    ]
    asked_fields += [(name, (value,)) for name, value in signed_marks]
    hidden = [
        ("version", str(version)),
        ("progress_revision", str(progress_revision)),
        ("acceptance", acceptance),
        ("asked", asks_text(asked_fields)),
        (
            "defaults",
            json.dumps(
                {n: value_json(v) for n, v in sorted(state.defaults.items())},
                separators=(",", ":"),
            ),
        ),
        ("identity", json.dumps(sorted({i.status for i in images}), separators=(",", ":"))),
    ]
    shown_digests = digests if signed_digests is None else {**digests, **signed_digests}
    hidden += [
        (f"digest:{u}", "" if u in unsigned else ",".join(shown_digests.get(u, ())))
        for u in sorted({*digests, *kept_ticks})
    ]
    hidden.append(("check", page_check(page_key, hidden)))
    unread_groups = unread_shown(unread, places, open_keys)
    for index, row in enumerate(state.asking, 1):
        keys = json.dumps([row.key], separators=(",", ":"))
        signed = [("version", str(version)), ("keys", keys)]
        signed.append(("check", page_check(page_key, signed)))
        forms.append(OutsideForm(f"leave-split-{index}", "set-aside", tuple(signed)))
    splits = tuple(
        dataclasses.replace(question, leave=f"leave-split-{index}")
        for index, question in enumerate(splits, 1)
    )
    ticked_rows = frozenset(
        state.by_name[name].key
        for shown_unit in shown_units
        if shown_unit.ticked
        for name in shown_unit.unit.split("+")
    )
    selection = selection_field(progress_revision, open_keys, ticked_rows)
    forms = [_carrying_selection(form, selection, page_key) for form in forms]
    finishing = [
        ("version", str(version)),
        ("keys", json.dumps(sorted(open_keys), separators=(",", ":"))),
    ]
    finishing.append(("check", page_check(page_key, [*finishing, ("action", "finish")])))
    forms.append(OutsideForm("finish", "finish", tuple(finishing)))
    forms.append(signed_action("not-hers", page_key, version))
    if sent_twice or unresolved:
        shown_units = _marked_twice(shown_units, sent_twice | frozenset(unresolved or {}))
    if twice:
        names, splits, shown_units = _answers_twice(names, splits, shown_units, twice)
    return RowsShown(
        tuple(names),
        splits,
        tuple(shown_units),
        tuple(hidden),
        SAID["status"],
        tuple(forms),
        bool(names) and not state.saved,
        unread_groups,
        tuple(piece_text(places, p) for p in state.pieces if p.name in state.saved),
        _first_open(names, splits, shown_units),
        not_carried=not_carried,
        beyond_its_save=beyond_its_save,
        offered={
            field: frozenset(values)
            for field, values in asked_fields
            if field.startswith("answer:")
        },
        held=state.held,
        progress={} if progress is None else progress,
        unselected=_unselected(state, places, labels, shown_units, destinations or {}),
        saved_as={
            name: SavedCard(
                assignment_id,
                as_saved.kind,
                as_saved.applied,
                as_saved.due.isoformat() if as_saved.due else None,
                as_saved.assigned.isoformat() if as_saved.assigned else None,
            )
            for name, assignment_id in state.saved.items()
            if (as_saved := state.rows.get(assignment_id)) is not None
        },
    )


def _drawn_unsigned(
    subject: str, corrections: Corrections, shown_signed: Mapping[str, tuple[str, ...]]
) -> bool:
    """Whether the box of this subject shows a correction that ``shown_signed`` doesn't sign as
    shown."""
    key, field = json.loads(subject)
    fields = corrections.get(key, {})
    return field in fields and shown_digest(fields[field]) not in shown_signed.get(subject, ())


def _selected_by_default(state: ReviewState, unit: UnitCheck) -> bool:
    """Whether a plain load with no saved progress selects this group: its destination is the
    page's own default with no answer stored for it, and it holds no teacher's note left to save."""
    saved_already = {
        name
        for entry in state.preview
        if entry.nothing_new and set(entry.pieces) <= set(unit.unit)
        for name in entry.pieces
    }
    return (
        not (unit.unanswered or unit.stale)
        and not set(unit.unit) & set(state.stored)
        and not _new_note((state.by_name[name] for name in unit.unit), saved_already)
    )


def selected_on_load(state: ReviewState, selected: frozenset[str] | None) -> frozenset[str]:
    """The rows a plain load of the review ticks (``rows_shown``): those of each group saved
    progress selects (``selected``), or with no saved progress, each group on its default."""
    digests = unit_digests(state)
    rows: set[str] = set()
    for unit in state.validation.units:
        keys = {state.by_name[name].key for name in unit.unit}
        chosen = _selected_by_default(state, unit) if selected is None else keys <= selected
        drawn = bool(unit.unanswered or unit.stale) or (
            unit_name(unit.unit) in digests and not unit.refusals
        )
        if chosen and drawn:
            rows |= keys
    return frozenset(rows)


def _carrying_selection(form: OutsideForm, selection: str, page_key: bytes) -> OutsideForm:
    """A form that posts no ticks with the selection its page showed, signed with its other
    fields; the Find button's form signs that selection alone, for the found row it leads to."""
    if form.action == "find":
        fields = (*form.fields, (SELECTION_SHOWN, selection))
        return dataclasses.replace(
            form, fields=(*fields, (SELECTION_CHECK, page_check(page_key, fields)))
        )
    signature, _ = form.fields[-1]
    fields = (*form.fields[:-1], (SELECTION_SHOWN, selection))
    return dataclasses.replace(form, fields=(*fields, (signature, page_check(page_key, fields))))


def _destination_text(value: str) -> str:
    """A destination as the answers table stores it, or the text unchanged when it isn't one."""
    try:
        return value_json(value_of(value))
    except (ValueError, TypeError, RecursionError):
        return value


def _unselected(
    state: ReviewState,
    places: Mapping[str, int],
    labels: Mapping[str, str],
    units: Sequence[UnitShown],
    named: Mapping[str, str],
) -> tuple[str, ...]:
    """A line for each destination in ``named``, by piece, that no control on the page shows
    selected: with the label its choice shows, or names a saved row found under another name, and
    with none otherwise. A card the review doesn't know says that some choices can't be shown."""
    controls = {
        card.name: card.control for unit in units for block in unit.blocks for card in block.cards
    }
    out: list[str] = []
    for name, value in named.items():
        piece = state.by_name.get(name)
        if piece is None:
            out.append(SAID["not_carried"])
            continue
        control = controls.get(name)
        choices = (
            {} if control is None else {_destination_text(c.value): c for c in control.choices}
        )
        shown = choices.get(value)
        if shown is not None and shown.checked:
            continue
        label = None if shown is None else shown.label
        if label is None:
            chosen = value_of(value) if value.startswith("{") else {}
            target = str(chosen.get("found", ""))
            if target in state.rows:
                holder = labels.get(target) or labels_for(list(state.rows.values()))[target]
                label = f"Found under another name: {holder}"
        card = piece_text(places, piece)
        out.append(
            SAID["not_selected"].format(card=card)
            if label is None
            else SAID["not_selected_as"].format(card=card, destination=label)
        )
    return tuple(dict.fromkeys(out))


def _marked_twice(units: Sequence[UnitShown], fields: frozenset[str]) -> list[UnitShown]:
    """The groups with each card's question whose field is in ``fields`` saying, above its
    options, that it was sent twice with different answers."""

    def marked(asked: Question) -> Question:
        if asked.field not in fields:
            return asked
        return dataclasses.replace(asked, notes=((SAID["joined_sent_twice"], ""), *asked.notes))

    return _marked_by(units, marked)


def said_twice(said: str, sent: Sequence[str]) -> str:
    """The line at a box (``box_twice``) or an answer (``answer_twice``) sent twice with different
    values, naming each as sent, in the order sent."""
    return SAID[said].format(sent=" and ".join(f'"{text}"' for text in sent))


EMPTY: Final = "empty:"
"""The prefix of the explicit choice beside a box marked as sent twice: what the box left
empty means, chosen."""
EMPTY_VALUE: Final = "empty"
"""The value the explicit choice beside a marked box is sent with."""


def _box_twice(box: Box, twice: Mapping[str, tuple[str, ...]]) -> Box:
    """A box with the line naming both values, where it, or the date Blossom couldn't read carried
    beside it, was sent twice with different values: empty, carrying nothing, marked with the
    values sent, and offering what it means left empty as an explicit choice where that means
    anything; the line opens its fold."""
    sent = twice.get(box.name) or twice.get(f"refused:{box.subject}")
    if not sent:
        return box
    return dataclasses.replace(
        box,
        value="",
        refused=said_twice("box_twice", sent),
        carried=None,
        marks=((f"{UNRESOLVED}{box.name}", json.dumps(list(sent))),),
    )


def _same_waives(box: Box, row_same: bool) -> Box:
    """A box of a card whose destination is the same-homework answer, with the refusal that
    answer waives left unsaid: a cleared due date, a date typed as text Blossom can't read, and
    a cleared class or title where every open piece of its row has that answer (``row_same``).
    What the box holds still travels with the page; any other refusal stays."""
    if box.refused is None:
        return box
    _, field = json.loads(box.subject)
    cleared = box.refused == NEEDED.get(field) and (field == "due" or row_same)
    unread = box.carried is not None and box.refused == SAID["unreadable"].format(
        value=box.carried[1]
    )
    return dataclasses.replace(box, refused=None) if cleared or unread else box


def _answers_twice(
    names: Sequence[NameQuestion],
    splits: Sequence[Question],
    units: Sequence[UnitShown],
    twice: Mapping[str, tuple[str, ...]],
) -> tuple[list[NameQuestion], tuple[Question, ...], list[UnitShown]]:
    """Everything on the page that asks with each answer sent twice with different values saying,
    at that answer, both values sent, by the labels its options show them with; its options
    offered with none chosen, one required, and marked with the values sent."""

    def line(field: str, labels: Mapping[str, str]) -> str:
        return said_twice("answer_twice", [labels.get(value, value) for value in twice[field]])

    def mark(field: str) -> tuple[tuple[str, str], ...]:
        return ((f"{UNRESOLVED}{field}", json.dumps(list(twice[field]))),)

    def question(asked: Question) -> Question:
        if asked.field not in twice:
            return asked
        said = line(asked.field, {value: label for value, label, _ in asked.options})
        return dataclasses.replace(
            asked,
            options=tuple((value, label, False) for value, label, _ in asked.options),
            notes=((said, ""), *asked.notes),
            required=True,
            marks=mark(asked.field),
        )

    def name_question(asked: NameQuestion) -> NameQuestion:
        if asked.field not in twice:
            return asked
        said = line(asked.field, {value: label for value, label, _ in asked.options})
        return dataclasses.replace(
            asked,
            options=tuple((value, label, False) for value, label, _ in asked.options),
            notes=(said, *asked.notes),
            required=True,
            marks=mark(asked.field),
        )

    def card_of(card: CardShown) -> CardShown:
        field = answer_field("destination", card.name)
        control = card.control
        if field in twice:
            said = line(field, {choice.value: choice.label for choice in control.choices})
            control = dataclasses.replace(
                control,
                choices=tuple(
                    dataclasses.replace(choice, checked=False) for choice in control.choices
                ),
                lost=said,
                preselected=False,
                required=True,
                marks=mark(field),
            )
        return dataclasses.replace(
            card,
            checks=tuple(question(asked) for asked in card.checks),
            type=None if card.type is None else question(card.type),
            control=control,
        )

    shown = [
        dataclasses.replace(
            unit,
            blocks=tuple(
                dataclasses.replace(
                    block,
                    cards=tuple(card_of(card) for card in block.cards),
                    questions=tuple(question(asked) for asked in block.questions),
                )
                for block in unit.blocks
            ),
        )
        for unit in units
    ]
    return [name_question(asked) for asked in names], tuple(question(q) for q in splits), shown


def _marked_by(
    units: Sequence[UnitShown], marked: Callable[[Question], Question]
) -> list[UnitShown]:
    """The groups with each card's question as ``marked`` gives it."""
    return [
        dataclasses.replace(
            unit,
            blocks=tuple(
                dataclasses.replace(
                    block,
                    cards=tuple(
                        dataclasses.replace(card, checks=tuple(marked(q) for q in card.checks))
                        for card in block.cards
                    ),
                )
                for block in unit.blocks
            ),
        )
        for unit in units
    ]


def _as_shown(
    units: Sequence[UnitShown],
    state: ReviewState,
    places: Mapping[str, int],
    labels: Mapping[str, str],
) -> list[UnitShown]:
    """The groups with what each day of a split row says beside where it goes made true of the
    choices the page shows. After a refused press the page shows a choice the record doesn't
    hold ("Not saved yet."), and the refusals and offers are the record's. In a group where a
    day of a split row shows such a choice, each day says which days the choices shown send to
    one assignment, or nothing where they send none, and where they send some, no destination
    of the group says a date isn't saved and is removed; no day links to the offered changes,
    which are the record's and are drawn at the group's end with its refusals. A group that
    shows such a choice on any card and has offers says above them that they are the
    record's. Every other group is returned as it is."""
    remade = []
    for unit in units:
        days = [
            card
            for block in unit.blocks
            for card in block.cards
            if card.name in state.by_name and state.by_name[card.name].split
        ]
        kept_earlier = bool(unit.offers) and any(
            card.control.unsaved for block in unit.blocks for card in block.cards
        )
        if not any(card.control.unsaved for card in days):
            remade.append(dataclasses.replace(unit, kept_earlier=kept_earlier))
            continue
        # One assignment is one destination however its choice names it (listed, or found
        # under another name), as a save takes it (``dest_key``); the same homework as a
        # saved assignment writes nothing and is never two days in one.
        together: dict[tuple[str, tuple[str, ...]], list[tuple[str, str]]] = {}
        for card in days:
            checked = [choice.value for choice in card.control.choices if choice.checked]
            if len(checked) != 1:
                continue
            piece = state.by_name[card.name]
            dest = dest_key(piece, value_of(checked[0]))
            if dest[0] != "same":
                together.setdefault((piece.key, dest), []).append((card.name, checked[0]))
        said = {
            name: _days_in_one_said([n for n, _ in there], there[0][1], state, places, labels)
            for there in together.values()
            if len(there) > 1
            for name, _ in there
        }

        def card_as_shown(card: CardShown, said: Mapping[str, tuple[str, ...]] = said) -> CardShown:
            if not card.control.conflict and card.name not in said:
                return card
            control = dataclasses.replace(
                card.control, conflict=said.get(card.name, ()), changes=""
            )
            return dataclasses.replace(card, control=control)

        def head_as_shown(head: CardHead, held: bool = bool(said)) -> CardHead:
            # Nothing of the group saves while the choices shown send two days of a row to
            # one assignment, so no destination of it says a date is left out of a save.
            if not held or not head.left_out:
                return head
            kept = tuple(line for line in head.lines if line not in head.left_out)
            return dataclasses.replace(head, lines=kept, left_out=())

        blocks = tuple(
            dataclasses.replace(
                block,
                head=head_as_shown(block.head),
                cards=tuple(card_as_shown(card) for card in block.cards),
                conflict=False,
            )
            for block in unit.blocks
        )
        remade.append(
            dataclasses.replace(unit, blocks=blocks, changes="", kept_earlier=kept_earlier)
        )
    return remade


def _carried(
    names: Sequence[NameQuestion],
    splits: Sequence[Question],
    units: Sequence[UnitShown],
    choices: Mapping[str, tuple[str, ...]],
    conflicted: Mapping[str, tuple[str, ...]],
    marks: frozenset[str] = frozenset(),
) -> tuple[list[NameQuestion], tuple[Question, ...], list[UnitShown], bool, bool]:
    """Everything on the page that asks, as a refused press sent it, for an instruction conflict or
    a kept row that isn't on the record: its choices checked as posted, "Not saved yet." on each
    that differs from what the record shows, and the conflict's sentence in its own fieldset;
    whether a choice has no question or option here, a confirmation that a question here carries
    hidden with the value posted counting as shown; and whether one of those is more than a
    confirmed save took with its own rows (``marks``, their pieces and row keys, which are in the
    fields that ask about them) or a name question. A value is never swapped for another. This only
    marks what's shown and changes no field or option the page signs, so the next post meets every
    check as it would. The groups' ticks come back as posted through ``selected``, with
    no such note: they aren't answers the record holds, and beside "Save this assignment" it would
    read as about the homework."""
    if not choices:
        return list(names), tuple(splits), list(units), False, False
    seen: set[str] = set()
    lost: list[bool] = []

    def as_posted(
        field: str, options: tuple[tuple[str, str, bool], ...]
    ) -> tuple[tuple[str, str, bool], ...]:
        posted = frozenset(choices[field])
        offered = {value for value, _, _ in options}
        seen.add(field)
        if not offered.issuperset(posted):
            lost.append(True)
        if posted and offered.isdisjoint(posted):
            return options
        return tuple((value, label, value in posted) for value, label, _ in options)

    def differs(
        before: tuple[tuple[str, str, bool], ...], after: tuple[tuple[str, str, bool], ...]
    ) -> bool:
        return [checked for _, _, checked in before] != [checked for _, _, checked in after]

    def question(asked: Question) -> Question:
        seen.update(
            name
            for name, value in asked.marks
            if name.startswith("answer:confirm:") and choices.get(name) == (value,)
        )
        if asked.field not in choices:
            return asked
        options = as_posted(asked.field, asked.options)
        notes = ((SAID["conflict"], ""), *asked.notes) if asked.field in conflicted else asked.notes
        return dataclasses.replace(
            asked, options=options, notes=notes, unsaved=differs(asked.options, options)
        )

    def name_question(asked: NameQuestion) -> NameQuestion:
        if asked.field not in choices:
            return asked
        options = as_posted(asked.field, asked.options)
        return dataclasses.replace(asked, options=options, unsaved=differs(asked.options, options))

    def control_of(card: CardShown) -> PieceControl:
        field = answer_field("destination", card.name)
        control = card.control
        if field not in choices:
            return control
        posted = choices[field]
        seen.add(field)
        if not {choice.value for choice in control.choices}.issuperset(posted):
            lost.append(True)
            return control
        carried = tuple(
            dataclasses.replace(choice, checked=choice.value in posted)
            for choice in control.choices
        )
        return dataclasses.replace(control, choices=carried, unsaved=carried != control.choices)

    def box_of(box: Box) -> Box:
        if box.none is None or box.none[0] not in choices:
            return box
        seen.add(box.none[0])
        ticked = "none" in choices[box.none[0]]
        if ticked == box.none[1]:
            return box
        return dataclasses.replace(
            box, none=(box.none[0], ticked), mark=box.mark or SAID["not_saved_yet"]
        )

    def card_of(card: CardShown) -> CardShown:
        return dataclasses.replace(
            card,
            boxes=tuple(box_of(box) for box in card.boxes),
            checks=tuple(question(asked) for asked in card.checks),
            type=None if card.type is None else question(card.type),
            control=control_of(card),
        )

    carried_units = [
        dataclasses.replace(
            unit,
            blocks=tuple(
                dataclasses.replace(
                    block,
                    cards=tuple(card_of(card) for card in block.cards),
                    questions=tuple(question(asked) for asked in block.questions),
                )
                for block in unit.blocks
            ),
        )
        for unit in units
    ]
    carried_names = [name_question(asked) for asked in names]
    carried_splits = tuple(question(asked) for asked in splits)
    gone = [field for field, posted in choices.items() if posted and field not in seen]

    def the_saves(field: str) -> bool:
        return field.startswith("answer:name:") or any(mark in field for mark in marks)

    return (
        carried_names,
        carried_splits,
        carried_units,
        bool(lost) or bool(gone),
        bool(lost) or not all(the_saves(field) for field in gone),
    )


def _dest_questions(
    state: ReviewState, entry: PreviewEntry, label: str, values: Mapping[tuple[str, str], str]
) -> list[Question]:
    """A destination's own questions: its due and assigned dates, its kind where its cards'
    choices disagree or differ from the saved one, and which instructions apply."""
    out: list[Question] = []
    unit = state.validation.of(entry.pieces[0])
    for q in unit.questions:
        if q.subject == subject_for(entry.dest, entry.pieces):
            out.append(_date_question(state, q, label))
    for kq in unit.kind_questions:
        if kq.subject == subject_for(entry.dest, entry.pieces):
            got = values.get(("kind", kq.subject))
            out.append(
                Question(
                    answer_field("kind", kq.subject),
                    f"Homework or task for {label}?",
                    (
                        ("HOMEWORK", SAID["homework"], got == "HOMEWORK"),
                        ("TASK", SAID["task"], got == "TASK"),
                    ),
                )
            )
    change = state.asked.get(entry.dest)
    if change is not None:
        members = [state.by_name[name] for name in entry.pieces]
        subject, kept = instruction_answer(values, entry.dest, members, change)
        chosen = set(kept or ())
        # A kept instruction travels by its row. New words travel as one JSON string in ASCII, so
        # a browser posts them back exactly, line endings included. "None apply" is the empty value.
        options = tuple(
            (
                to_wire(s.text) if s.sequence is None else kept_ref(s.sequence),
                f"\u201c{s.text}\u201d",
                s.text in chosen,
            )
            for s in change.instructions_shown
        )
        out.append(
            Question(
                answer_field("instructions", subject),
                f"Which instructions apply to {label}?",
                (*options, ("", SAID["none_apply"], kept == ())),
                many=True,
            )
        )
    return out


def _type_lines(
    state: ReviewState,
    pieces: Sequence[Piece],
    labels: Mapping[str, str],
    places: Mapping[str, int],
    previews: Mapping[tuple[str, ...], PreviewEntry],
    asks_where: frozenset[str] = frozenset(),
) -> tuple[tuple[str, str], ...]:
    """What saving does with a row's Type, by Save's own rule, one line per open piece of the
    row, each led by its date when the row has more than one. A piece of a group asking where it
    goes (``asks_where``) waits for that answer, whatever answer is stored for it."""
    out = []
    for piece in pieces:
        text, target = (
            (_choose_first(state, piece), "")
            if piece.name in asks_where
            else _type_line(state, piece, labels, places, previews)
        )
        if len(pieces) > 1:
            text = f"{day_text(piece.assigned or piece.due)}: {text}"
        out.append((text, target))
    return tuple(out)


def _type_line(
    state: ReviewState,
    piece: Piece,
    labels: Mapping[str, str],
    places: Mapping[str, int],
    previews: Mapping[tuple[str, ...], PreviewEntry],
) -> tuple[str, str]:
    """The kind Save writes for a piece's destination and where it comes from, as
    ``destination_kind`` and the save work it out: a destination's kind question answered or
    waiting, her choice on this row or on another card going there, else the lead card's
    title's suggestion on a new assignment or the saved assignment's kind. A piece with no
    destination waits for one. A piece answered as the same homework as a saved assignment
    writes nothing there and is asked no kind (``validate``), whatever its row's Type: its line
    says that the note leaves the saved assignment unchanged and names no kind, since another
    card of the save may write one there. With the field of the question it links to, if any."""
    value = state.mapping.get(piece.name)
    dest = None if value is None else dest_key(piece, value)
    names = None if dest is None else state.validation.destinations.get(dest)
    if dest is None or not names or piece.name not in names:
        return _choose_first(state, piece), ""
    members = [state.by_name[n] for n in names]
    row = state.rows.get(dest[1]) if dest[0] != "new" else None
    if dest[0] == "same":
        return SAID["left_as_saved"], ""
    question = kind_question(dest, members, row, state.kinds)
    if question is not None:
        got = state.values.get(("kind", question.subject))
        if got not in KINDS:
            entry = previews[dest]
            label = _dest_label(state, entry, labels, members[0].title)
            return SAID["kind_first"].format(label=label), answer_field("kind", question.subject)
        return TYPE_LINE["chosen"].format(kind=KIND_WORD[got]), ""
    if piece.name in state.kinds:
        return TYPE_LINE["chosen"].format(kind=KIND_WORD[state.kinds[piece.name]]), ""
    chosen = sorted(
        (m for m in members if m.name in state.kinds),
        key=lambda m: (min((places.get(c.sha256, 0), c.place) for c in m.cards), m.name),
    )
    if chosen:
        other = chosen[0]
        kind = KIND_WORD[state.kinds[other.name]]
        return TYPE_LINE["chosen_for"].format(kind=kind, card=piece_text(places, other)), ""
    if row is None:
        lead = sorted(members, key=lambda m: m.name)[0]
        if lead.reading is None:
            return SAID["choose_first"], ""
        return TYPE_LINE["suggested"].format(kind=KIND_WORD[lead.reading.kind.value]), ""
    return TYPE_LINE["saved"].format(kind=KIND_WORD.get(row.kind or "", "homework")), ""


def _placed(
    names: Sequence[NameQuestion], splits: Sequence[Question], units: Sequence[UnitShown]
) -> list[UnitShown]:
    """Every card's and destination's questions with their anchors, numbered after the name
    and split questions in the order the page shows them, and each line under a Type that
    links to a question pointing at that question's anchor."""
    number = len(names) + len(splits)
    anchors: dict[str, str] = {}

    def anchored(question: Question) -> Question:
        nonlocal number
        number += 1
        anchors[question.field] = f"ask-{number}"
        return dataclasses.replace(question, anchor=f"ask-{number}")

    out = []
    for unit in units:
        blocks = []
        for block in unit.blocks:
            cards = []
            for card in block.cards:
                checks = tuple(anchored(q) for q in card.checks)
                kind = None if card.type is None else anchored(card.type)
                cards.append(dataclasses.replace(card, checks=checks, type=kind))
            questions = tuple(anchored(q) for q in block.questions)
            blocks.append(dataclasses.replace(block, cards=tuple(cards), questions=questions))
        out.append(dataclasses.replace(unit, blocks=tuple(blocks)))

    def linked(question: Question | None) -> Question | None:
        if question is None or not question.notes:
            return question
        notes = tuple((text, anchors.get(field, "")) for text, field in question.notes)
        return dataclasses.replace(question, notes=notes)

    return [
        dataclasses.replace(
            unit,
            blocks=tuple(
                dataclasses.replace(
                    block,
                    cards=tuple(
                        dataclasses.replace(card, type=linked(card.type)) for card in block.cards
                    ),
                )
                for block in unit.blocks
            ),
        )
        for unit in out
    ]


def _first_open(
    names: Sequence[NameQuestion], splits: Sequence[Question], units: Sequence[UnitShown]
) -> str | None:
    """The id of the first place still to answer: the summary of a fold whose box a press
    refused, since nothing of that press was kept until it is put right; else, in the order the
    page shows them, a fieldset with no option checked, an unsure field answered by its fold's
    correction aside. A Type left unchosen saves as its line says, so it is never still to
    answer."""

    def answered(question: Question | NameQuestion) -> bool:
        corrected = isinstance(question, Question) and question.answered
        return corrected or any(checked for _, _, checked in question.options)

    cards = [card for unit in units for block in unit.blocks for card in block.cards]
    refused = next((card.fold for card in cards if card.fold_open), None)
    if refused is not None:
        return refused
    asked = [(q.anchor, answered(q)) for q in names]
    asked += [(q.anchor, answered(q)) for q in splits]
    for unit in units:
        for block in unit.blocks:
            for card in block.cards:
                asked += [(q.anchor, answered(q)) for q in card.checks]
                asked.append((card.control.anchor, any(c.checked for c in card.control.choices)))
            asked += [(q.anchor, answered(q)) for q in block.questions]
    return next((anchor for anchor, done in asked if not done), None)


def _still_open(
    entry: PreviewEntry,
    members: Sequence[Piece],
    values: Mapping[tuple[str, str], str],
    waiting: set[str],
    corrections: Corrections,
) -> list[str]:
    """A destination's questions still open: its dates and kind, its instructions, a field the
    reader wasn't sure of, a date typed as text Blossom can't read, which due date Blossom
    uses, and the student name of a screenshot its cards came from."""
    still = list(entry.open_questions)
    if entry.instruction_revision is not None and entry.instruction_choice is None:
        still.append("instructions")
    if any(
        values.get(("confirm", confirm_of(m, f))) is None and not fold_answers(m, f, corrections)
        for m in members
        for f in confirm_fields(m)
    ):
        still.append("confirm")
    # The same-homework answer writes no date, so a date it was typed beside holds nothing.
    unread = () if entry.dest[0] == "same" else members
    for field in sorted({f for m in unread for f in unreadable_dates(m, corrections)}):
        if field not in still:
            still.append(field)
    if any(not m.due_resolved for m in members):
        still.append("due_read")
    if any(c.sha256 in waiting for m in members for c in (*m.cards, *m.noted_cards)):
        still.append("name")
    return still


def _answer_first(question: str) -> str:
    """The line of a card or group that waits for the answer to a named question."""
    return f"Answer first: {OPEN_NAMES[question]}."


def _choose_first(state: ReviewState, piece: Piece) -> str:
    """What a line that waits for a piece's destination says: the question it asks, by name
    where it asks whether its teacher's note is homework saved before."""
    question = _destination_question(state, piece)
    if question in OCCURRENCE_QUESTIONS:
        return _answer_first(question)
    return SAID["choose_first"]


def _destination_question(state: ReviewState, piece: Piece) -> str:
    """How a piece's destination question is named (``PieceControl.question``): where the
    piece lists an earlier occurrence of its teacher's note, "same" with one same-homework
    choice (``same_answer``) and "which" with several; a remembered link or a line found for
    another card is not counted. A piece whose words a saved assignment holds under its own
    school day (``holds_note``) is that occurrence, saved already, and keeps "where it
    goes"."""
    rows = state.rows.values()
    if not earlier_occurrences(piece, rows) or any(holds_note(piece, row) for row in rows):
        return "destination"
    same = [
        e
        for e in state.entries.get(piece.name, [])
        if e.stands_for is not None and e.value and same_answer(value_of(e.value))
    ]
    return "same_homework" if len(same) == 1 else "which_homework"


def _asked_as(blocks: Iterable[tuple[int, BlockShown]]) -> set[str]:
    """How a group whose destination is asked names that question: as each of its cards with
    no choice made names its own, or as where it goes."""
    names = {
        card.control.question for _, block in blocks for card in block.cards if card.control.asks
    }
    return names or {"destination"}


def _from_a_note(piece: Piece) -> bool:
    """Whether a piece was read from a teacher's note."""
    return piece.reading is not None and piece.reading.teacher_note is not None


def _new_note(pieces: Iterable[Piece], saved_already: set[str]) -> bool:
    """Whether a group holds a piece read from a teacher's note, whatever its standing, that
    is not saved already with nothing new to write."""
    return any(_from_a_note(piece) and piece.name not in saved_already for piece in pieces)


def _note_standing(pieces: Iterable[Piece]) -> str:
    """The standing of the first teacher's note among a group's pieces that is not read as
    homework, ``unclear`` or ``not_assignment``; empty when there is none."""
    for piece in pieces:
        task = None if piece.reading is None else piece.reading.teacher_note
        if task is not None and task.standing != "homework":
            return str(task.standing)
    return ""


def _waits(unit: UnitCheck, asked: Collection[str] = ()) -> tuple[str, ...]:
    """What a group waits for. Where every card of it with no choice made asks whether its
    teacher's note is homework saved before (``asked``), the line says to answer that first."""
    out = []
    if unit.unanswered:
        named = set(asked)
        if len(named) == 1 and named <= OCCURRENCE_QUESTIONS:
            out.append(_answer_first(named.pop()))
        else:
            out.append(SAID["choose_each"])
    if unit.stale:
        out.append(SAID["choose_again"])
    if unit.refusals:
        out.append(SAID["stays_open"])
    return tuple(out)
