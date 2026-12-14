# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for her two answers on a card, each a statement of its own: an answer about the
work and an answer about turning it in stay hers through any number of changes made
elsewhere, are asked about each time the record differs from them, and leave the form only
by a press of hers. The rules are pure functions, checked over every saved state and every
pair of answers; the pages are pressed as plain forms built from the fields they drew, and
the tables are read back after each case."""

import itertools
import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import (
    Answers,
    CardInputs,
    Intent,
    Refused,
    Untouched,
    answers_drawn,
    answers_read,
    card_says,
    still_to_save,
)
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in_saves import CheckInSaves
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
    state_of,
    store_of,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
MONDAY = date(2026, 12, 14)
FRIDAY_BEFORE = date(2026, 12, 11)
BEFORE = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
HOME = "/student/check-in"
SAVE = f"{HOME}/save"
KEEPS = "/sign-in/check-in"
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a press of the check-in may write."""
CHANGED = "Your list just changed"
NOT_SAVED = "You have changes that are not saved."
NOTHING_CHANGED = "Nothing changed here. Update it or skip."
DID_NOT_SAVE = "That didn't save. Nothing was changed."
ONWARD = ("Look at the list again", "Resume changes", "< Back", "Next", "Make changes")
"""The presses that only draw a page, in the order a walk tries them."""

WORK = (None, "not_yet", "done")
TURN_IN = (None, "turned_in", "needs_hand_in", "not_required", "unknown")
STATES = tuple(itertools.product(WORK, TURN_IN))
"""All 15 saved states of a row, and all 15 pairs of answers of hers: the work, then the
turn-in, with ``None`` for no report and for a part that is not hers."""
QUICK_ROW = ("turned_in", "needs_hand_in", "not_required")
"""The turn-in answers the row under the square always has."""


def quick_has(saved: tuple[str | None, str | None], answer: str) -> bool:
    """Whether the card drawn over ``saved`` has ``answer`` under the square: the three
    always, and Not sure only over a saved Not sure."""
    return answer in QUICK_ROW or saved[1] == "unknown"


def more_has(saved: tuple[str | None, str | None], answer: str) -> bool:
    """Whether the card drawn over ``saved`` has ``answer`` inside More: all four, but for
    Not sure over work saved as Done with a saved Not sure."""
    return not (answer == "unknown" and saved == ("done", "unknown"))


def would_store(inputs: CardInputs, saved: tuple[str | None, str | None]) -> Answers:
    """What a Save of a card with these inputs writes over ``saved``, by the Save's rule."""
    said = card_says(saved[0], saved[1], inputs)
    assert isinstance(said, Intent | Untouched), (saved, inputs, said)
    return Answers(said.work, said.hand_in) if isinstance(said, Intent) else Answers()


def differing(saved: tuple[str | None, str | None], hers: Answers) -> Answers:
    """The parts of her answers that are not what is saved, worked out here."""
    return Answers(
        hers.work if hers.work != saved[0] else None,
        hers.hand_in if hers.hand_in != saved[1] else None,
    )


def test_there_are_fifteen_saved_states_and_fifteen_pairs_of_answers() -> None:
    assert len(STATES) == len(set(STATES)) == 15


@pytest.mark.parametrize("saved", STATES)
def test_every_pair_of_answers_is_drawn_in_controls_the_card_has_and_reads_back_the_same(
    saved: tuple[str | None, str | None],
) -> None:
    for work, turn_in in STATES:
        hers = Answers(work, turn_in)
        drawn = answers_drawn(saved[0], saved[1], hers)
        assert drawn.drawn
        assert not (drawn.finished and drawn.not_finished)
        assert not (drawn.not_finished and saved[0] == "not_yet"), (saved, hers)
        assert drawn.quick is None or quick_has(saved, drawn.quick), (saved, hers, drawn)
        assert drawn.more is None or more_has(saved, drawn.more), (saved, hers, drawn)
        if turn_in is not None:
            assert turn_in in (drawn.quick, drawn.more), (saved, hers, drawn)
            under_the_square = drawn.more != turn_in
            if under_the_square and saved != ("done", "unknown"):
                assert drawn.finished, (saved, hers, drawn)
        assert answers_read(saved[0], saved[1], drawn, hers) == hers, (saved, hers, drawn)
        assert would_store(drawn, saved) == differing(saved, hers), (saved, hers, drawn)
        assert still_to_save(saved[0], saved[1], hers) == differing(saved, hers)


@pytest.mark.parametrize("hers", STATES)
def test_answers_carried_through_a_second_and_a_third_state_of_the_record_stay_as_she_gave_them(
    hers: tuple[str | None, str | None],
) -> None:
    answers = Answers(*hers)
    for path in itertools.product(STATES, repeat=3):
        read: Answers | Refused = answers
        for saved in path:
            assert isinstance(read, Answers)
            drawn = answers_drawn(saved[0], saved[1], read)
            read = answers_read(saved[0], saved[1], drawn, read)
        assert read == answers, (hers, path)
        assert would_store(drawn, path[-1]) == differing(path[-1], answers), (hers, path)


@pytest.mark.parametrize("saved", STATES)
def test_a_card_left_as_it_was_drawn_holds_no_answer_of_hers(
    saved: tuple[str | None, str | None],
) -> None:
    drawn = answers_drawn(saved[0], saved[1], Answers())
    assert drawn == CardInputs(
        drawn=True, finished=saved[0] == "done", not_finished=False, quick=saved[1], more=None
    )
    assert answers_read(saved[0], saved[1], drawn, Answers()) == Answers()
    assert would_store(drawn, saved) == Answers()


@pytest.mark.parametrize("saved", STATES)
def test_a_mark_that_is_not_what_the_card_was_drawn_over_gives_no_answer(
    saved: tuple[str | None, str | None],
) -> None:
    untouched = answers_drawn(saved[0], saved[1], Answers())
    for work, turn_in in STATES:
        read = answers_read(saved[0], saved[1], untouched, Answers(work, turn_in))
        assert isinstance(read, Answers)
        assert read.work in (None, saved[0]), (saved, work)
        assert read.hand_in in (None, saved[1]), (saved, turn_in)
        assert still_to_save(saved[0], saved[1], read) == Answers()
        assert would_store(answers_drawn(saved[0], saved[1], read), saved) == Answers()


def test_an_answer_the_record_came_to_agree_with_is_hers_until_she_puts_it_back() -> None:
    marks = Answers("done", "turned_in")
    shown = answers_drawn("done", "turned_in", marks)
    assert answers_read("done", "turned_in", shown, marks) == marks
    unticked = CardInputs(True, False, False, shown.quick, shown.more)
    assert answers_read("done", "turned_in", unticked, marks) == Answers("not_yet", "turned_in")
    another = CardInputs(True, True, False, "not_required", None)
    assert answers_read("done", "turned_in", another, marks) == Answers("done", "not_required")
    cleared = CardInputs(True, True, False, None, None)
    assert answers_read("done", "turned_in", cleared, marks) == Answers("done", None)


def test_unticking_her_own_tick_gives_up_the_turn_in_answer_given_under_it() -> None:
    marks = Answers("done", "turned_in")
    shown = answers_drawn(None, "turned_in", marks)
    assert (shown.finished, shown.quick) == (True, "turned_in")
    assert answers_read(None, "turned_in", shown, marks) == marks
    unticked = CardInputs(True, False, False, shown.quick, shown.more)
    assert answers_read(None, "turned_in", unticked, marks) == Answers()


def test_a_card_that_contradicts_itself_is_refused_whatever_its_marks_say() -> None:
    both = CardInputs(True, True, True, None, None)
    assert answers_read(None, None, both, Answers("done", None)) == Refused("two_finished")
    two = CardInputs(True, True, False, "turned_in", "not_required")
    assert answers_read("done", None, two, Answers()) == Refused("two_turn_ins")


def work(name: str, title: str, course: str, due: date | None) -> Assignment:
    """One made-up assignment of Wren's."""
    return Assignment(
        assignment_id=f"assignment-made-up-{name}",
        course=course,
        title=title,
        due_date=due,
        dependencies=[],
        reported_submission_status="not_started",
    )


MATH = work("fractions", "Fractions practice sheet", "Math", MONDAY)
HISTORY = work("timeline", "Bronze age timeline", "History", date(2026, 12, 16))
SPELLING = work("spelling", "Spelling list", "English", date(2026, 12, 18))
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))


@dataclass
class Sheet:
    """One form of a page as a browser holds it: where it goes, what it would send as it
    stands, every control's name with the values it can send, and each button by the name
    it is read by."""

    action: str = ""
    sent: dict[str, str] = field(default_factory=dict)
    names: dict[str, set[str]] = field(default_factory=dict)
    buttons: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)

    def at(self, item: Assignment) -> int:
        """The position of an assignment among the rows the form carries."""
        carried = [row[0] for row in json.loads(self.sent["rows"])]
        return carried.index(item.assignment_id)


class _Forms(HTMLParser):
    """Reads a page's forms the way a browser does: a control belongs to the form it
    names, or to the one it is inside."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[str, Sheet] = {}
        self._inside: str | None = None
        self._count = 0
        self._button: tuple[str, str, str, str | None, str | None] | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._count += 1
            self._inside = given.get("id") or f"#{self._count}"
            self.forms.setdefault(self._inside, Sheet()).action = given.get("action", "")
            return
        owner = given.get("form") or self._inside
        if owner is None:
            return
        sheet = self.forms.setdefault(owner, Sheet())
        if tag == "input" and "name" in given:
            sheet.names.setdefault(given["name"], set()).add(given.get("value", ""))
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                assert given["name"] not in sheet.sent, given["name"]
                sheet.sent[given["name"]] = given.get("value", "")
        elif tag == "button":
            self._button = (
                owner,
                given.get("name", ""),
                given.get("value", ""),
                given.get("formaction"),
                given.get("aria-label"),
            )
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = None
        elif tag == "button" and self._button is not None:
            owner, name, value, formaction, label = self._button
            said = label or " ".join(" ".join(self._text).split())
            self.forms[owner].buttons[said] = (name, value, formaction)
            self._button = None


def forms_of(page: Response | str) -> list[Sheet]:
    """Every form of a page."""
    reader = _Forms()
    reader.feed(page if isinstance(page, str) else page.text)
    return list(reader.forms.values())


def sheet(page: Response | str, button: str) -> Sheet:
    """The form of a page that holds the button read as ``button``."""
    found = [one for one in forms_of(page) if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in forms_of(page)])
    return found[0]


def buttons(page: Response | str) -> list[str]:
    """Every button of a page, by the name it is read by."""
    return [name for one in forms_of(page) for name in one.buttons]


def press(
    client: TestClient,
    form: Sheet,
    button: str,
    *,
    tick: tuple[str, ...] = (),
    untick: tuple[str, ...] = (),
    choose: dict[str, str] | None = None,
    forged: dict[str, str] | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked or emptied and these answers chosen, each of which
    must be a control the page drew with that value. ``forged`` adds fields no page drew."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *untick):
        assert one in form.names, (one, sorted(form.names))
    for one, answer in (choose or {}).items():
        assert answer in form.names.get(one, ()), (one, answer, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    data.update(choose or {})
    for one in untick:
        data.pop(one, None)
    data.update(forged or {})
    if name:
        data[name] = value
    return client.post(formaction or form.action, data=data, headers=PAGE)


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy at 4:03 PM of the Monday with her signed in and four made-up
    assignments: Math at Not yet, History with no update, Science Done and still to turn
    in, all on today's list, and Spelling Done and turned in, which is off it."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": MONDAY.isoformat(),
        }
    )
    client = TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    with client:
        signed_in(client, HERS)
        records = store_of(client)
        records.upsert_assignments([MATH, HISTORY, SPELLING, SCIENCE])
        with_real_clock(client, SetClock(MONDAY, AT_403))
        for item, status in ((MATH, "not_yet"), (SCIENCE, "done"), (SPELLING, "done")):
            records.report_status(
                item.assignment_id,
                status,  # type: ignore[arg-type]
                None,
                expected_head=None,
                now=BEFORE,
                today=FRIDAY_BEFORE,
            )
        for item, state in ((SCIENCE, "needs_hand_in"), (SPELLING, "turned_in")):
            records.record_hand_in(
                item.assignment_id,
                state,  # type: ignore[arg-type]
                None,
                None,
                expected_head=None,
                now=BEFORE,
                today=FRIDAY_BEFORE,
            )
        yield client


def tables(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a press could write."""
    records = store_of(client)
    with records.reading():
        return {
            table: [
                tuple(row)
                for row in records._connection.execute(f"SELECT * FROM {table} ORDER BY rowid")  # noqa: S608
            ]
            for table in TABLES
        }


def check_in_tables(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """The check-in's own tables, without the two chains a report made elsewhere adds to."""
    return {name: rows for name, rows in tables(client).items() if name.startswith("check_in")}


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def elsewhere(client: TestClient, item: Assignment, said: str) -> None:
    """One change made outside the check-in, after whatever stands: ``work:`` and a
    status, ``work:undone`` for her last work report taken back, or a turn-in state."""
    name = item.assignment_id
    records = store_of(client)
    clock = state_of(client)
    now, today = clock.real_clock.now(), clock.clock.today()
    if not said.startswith("work:"):
        events = records.hand_in_chains([name]).get(name, [])
        records.record_hand_in(
            name,
            said,  # type: ignore[arg-type]
            None,
            None,
            expected_head=events[-1].event_id if events else None,
            now=now,
            today=today,
        )
        return
    chain = records.student_reports(name)
    if said == "work:undone":
        records.undo_report(name, chain[-1].report_id, now=now, today=today)
        return
    records.report_status(
        name,
        said.removeprefix("work:"),  # type: ignore[arg-type]
        None,
        expected_head=chain[-1].report_id if chain else None,
        now=now,
        today=today,
    )


def update_page(client: TestClient, *items: Assignment) -> Sheet:
    """The update page for these assignments, reached as she does: the opening question,
    Make changes, a pick for each, Next."""
    opening = client.get(HOME, headers=PAGE)
    picker = sheet(press(client, sheet(opening, "Make changes"), "Make changes"), "Next")
    picks = tuple(f"p.{picker.at(item)}" for item in items)
    drawn = press(client, picker, "Next", tick=picks)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def card(client: TestClient, item: Assignment, query: str = "") -> Sheet:
    """The card of one assignment, opened by its address."""
    drawn = client.get(f"{HOME}/homework/{item.assignment_id}{query}", headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def said(page: Response) -> str:
    """The words of the check-in's part of a page."""
    return words(page.text[page.text.index('class="check-in"') :])


def asked(page: Response) -> list[str]:
    """The homework a page asks about, by its "Keep mine" buttons."""
    return [
        name.removeprefix("Keep mine: ") for name in buttons(page) if name.startswith("Keep mine")
    ]


def onward(client: TestClient, page: Response) -> Response:
    """The first press a page has that only draws a page."""
    for button in ONWARD:
        if button in buttons(page):
            return press(client, sheet(page, button), button)
    raise AssertionError(buttons(page))


def to_save(client: TestClient, page: Response) -> Sheet:
    """The form with Save that a page leads to, by presses that only draw."""
    for _ in range(4):
        if "Save" in buttons(page):
            break
        page = onward(client, page)
    return sheet(page, "Save")


@dataclass(frozen=True)
class Walk:
    """One walk of a record that moves under an answer of hers: the homework, how its card
    is opened, what she does to the card, then each change made elsewhere with whether the
    page drawn after it asks about her answer and, when it does, what it says. After the
    last change she keeps her answer wherever she is asked, and saves; ``work`` and
    ``turn_in`` are every event on record then, where a report taken back elsewhere
    leaves an event of the status it restored, ``None`` for no update."""

    item: Assignment
    steps: tuple[tuple[str, str | None], ...]
    query: str | None = None
    """How the card is opened by its address, or ``None`` for the update page of the list."""
    tick: bool = False
    untick: bool = False
    quick: str | None = None
    more: str | None = None
    work: tuple[str | None, ...] = ()
    turn_in: tuple[str, ...] = ()


WALKS = {
    "work: agrees, then changes back": Walk(
        HISTORY,
        (("work:done", None), ("work:undone", "Blossom now has: No update yet Your answer: Done")),
        tick=True,
        work=("done", None, "done"),
    ),
    "work: agrees, changes back, agrees": Walk(
        HISTORY,
        (
            ("work:done", None),
            ("work:not_yet", "Blossom now has: Not yet Your answer: Done"),
            ("work:done", None),
        ),
        tick=True,
        work=("done", "not_yet", "done"),
    ),
    "work: another value, twice": Walk(
        HISTORY,
        (
            ("work:not_yet", "Blossom now has: Not yet Your answer: Done"),
            ("work:done", None),
            ("work:not_yet", "Blossom now has: Not yet Your answer: Done"),
        ),
        tick=True,
        work=("not_yet", "done", "not_yet", "done"),
    ),
    "work: an untick over a saved Done, agreed with and changed back": Walk(
        SCIENCE,
        (
            ("work:not_yet", None),
            ("work:done", "Blossom now has: Done, Still to turn in Your answer: Not yet"),
        ),
        untick=True,
        work=("done", "not_yet", "done", "not_yet"),
        turn_in=("needs_hand_in",),
    ),
    "both: a tick and Yes, the tick agreed with and undone": Walk(
        HISTORY,
        (
            ("work:done", "Blossom now has: Done Your answer: Done, Turned in"),
            ("work:undone", "Blossom now has: No update yet Your answer: Done, Turned in"),
        ),
        tick=True,
        quick="turned_in",
        work=("done", None, "done"),
        turn_in=("turned_in",),
    ),
    "turn-in: agrees, then changes back": Walk(
        SCIENCE,
        (
            ("not_required", None),
            (
                "needs_hand_in",
                "Blossom now has: Done, Still to turn in Your answer: Done, Nothing to turn in",
            ),
        ),
        quick="not_required",
        work=("done",),
        turn_in=("needs_hand_in", "not_required", "needs_hand_in", "not_required"),
    ),
    "turn-in: agrees, changes back, agrees": Walk(
        HISTORY,
        (
            ("turned_in", None),
            (
                "unknown",
                "Blossom now has: No update yet, Not sure Your answer: No update yet, Turned in",
            ),
            ("turned_in", None),
        ),
        more="turned_in",
        turn_in=("turned_in", "unknown", "turned_in"),
    ),
    "turn-in: added to her turn-in list, agreed with, then turned in elsewhere": Walk(
        SPELLING,
        (
            ("unknown", None),
            ("needs_hand_in", None),
            ("turned_in", "Blossom now has: Done, Turned in Your answer: Done, Still to turn in"),
        ),
        query="?turn_in=add",
        work=("done",),
        turn_in=("turned_in", "unknown", "needs_hand_in", "turned_in", "needs_hand_in"),
    ),
    "turn-in hers while the work alone moves": Walk(
        MATH,
        (
            ("work:done", "Blossom now has: Done Your answer: Done, Turned in"),
            ("work:not_yet", "Blossom now has: Not yet Your answer: Not yet, Turned in"),
            ("work:undone", "Blossom now has: Done Your answer: Done, Turned in"),
        ),
        more="turned_in",
        work=("not_yet", "done", "not_yet", "done"),
        turn_in=("turned_in",),
    ),
    "work hers while the turn-in alone moves": Walk(
        HISTORY,
        (
            ("turned_in", "Blossom now has: No update yet, Turned in Your answer: Done"),
            ("unknown", "Blossom now has: No update yet, Not sure Your answer: Done, Not sure"),
        ),
        tick=True,
        work=("done",),
        turn_in=("turned_in", "unknown"),
    ),
}
"""Every kind of change under an answer of hers, the work and the turn-in apart: the
record agrees and changes back, agrees again, takes another value, is undone, and one
part moves while her answer is about the other."""


def walked(client: TestClient, case: Walk) -> Response:
    """Her card, answered once and sent after each change made elsewhere by a press that
    only draws, with what each page asks checked on the way. The first page is her Save's."""
    if case.query is None:
        form = update_page(client, case.item)
    else:
        if case.query == "?turn_in=add":
            elsewhere(client, case.item, case.steps[0][0])
        form = card(client, case.item, case.query)
    at = form.at(case.item)
    choose = {}
    if case.quick:
        choose[f"q.{at}"] = case.quick
    if case.more:
        choose[f"m.{at}"] = case.more
    page: Response | None = None
    steps = case.steps[1:] if case.query == "?turn_in=add" else case.steps
    for outside, question in steps:
        elsewhere(client, case.item, outside)
        kept = check_in_tables(client)
        if page is None:
            page = press(
                client,
                form,
                "Save",
                tick=(f"f.{at}",) if case.tick else (),
                untick=(f"f.{at}",) if case.untick else (),
                choose=choose,
            )
        else:
            page = onward(client, page)
        assert page.status_code == 409, (outside, said(page))
        assert CHANGED in page.text
        assert asked(page) == ([] if question is None else [case.item.title]), (outside, said(page))
        if question is not None:
            assert question in said(page), (outside, said(page))
        assert check_in_tables(client) == kept
    assert page is not None
    return page


@pytest.mark.parametrize("name", WALKS)
def test_an_answer_of_hers_is_kept_and_asked_about_each_time_the_record_differs_from_it(
    hers: TestClient, name: str
) -> None:
    case = WALKS[name]
    page = walked(hers, case)
    last_asked = case.steps[-1][1] is not None
    if last_asked:
        page = press(hers, sheet(page, "Look at the list again"), f"Keep mine: {case.item.title}")
        assert asked(page) == []
        saved = press(hers, to_save(hers, page), "Save")
        assert saved.status_code == 303, said(saved)
    else:
        before = tables(hers)
        opening = press(hers, sheet(page, "Look at the list again"), "Look at the list again")
        assert NOT_SAVED not in opening.text
        if case.query is None:
            assert "All good!" in buttons(opening)
        assert tables(hers) == before
    assert tuple(reports(hers, case.item)) == case.work
    assert tuple(hand_ins(hers, case.item)) == case.turn_in


def test_keep_mine_pressed_after_the_row_moved_again_keeps_both_answers_and_asks_again(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    elsewhere(hers, HISTORY, "work:done")
    first = press(hers, update, "Save", tick=(f"f.{at}",), choose={f"q.{at}": "turned_in"})
    assert asked(first) == [HISTORY.title]
    assert "Blossom now has: Done Your answer: Done, Turned in" in said(first)
    elsewhere(hers, HISTORY, "work:undone")
    before = tables(hers)
    for button in (f"Keep mine: {HISTORY.title}", "Look at the list again"):
        again = press(hers, sheet(first, "Look at the list again"), button)
        assert again.status_code == 409, (button, said(again))
        assert asked(again) == [HISTORY.title], (button, said(again))
        assert "Blossom now has: No update yet Your answer: Done, Turned in" in said(again)
        form = sheet(again, "Look at the list again")
        now_at = form.at(HISTORY)
        assert (form.sent.get(f"f.{now_at}"), form.sent.get(f"a.{now_at}")) == ("1", "done")
        assert form.sent.get(f"t.{now_at}") == "turned_in"
    still = press(hers, form, "Look at the list again")
    assert asked(still) == [HISTORY.title]
    assert "All good!" not in buttons(still)
    assert tables(hers) == before
    kept = press(hers, form, f"Keep mine: {HISTORY.title}")
    assert asked(kept) == []
    settled = moved_away(hers, kept)
    assert asked(settled) == [HISTORY.title]
    assert "Blossom now has: Not yet Your answer: Done, Turned in" in said(settled)
    assert reports(hers, HISTORY) == ["done", None, "not_yet"]
    assert hand_ins(hers, HISTORY) == []


def agreed(client: TestClient) -> Response:
    """Her tick on History beside an untouched Math, sent after History was reported Done
    elsewhere: the changed page, which asks nothing, since the record agrees with her."""
    update = update_page(client, HISTORY, MATH)
    elsewhere(client, HISTORY, "work:done")
    page = press(client, update, "Save", tick=(f"f.{update.at(HISTORY)}",))
    assert (page.status_code, asked(page)) == (409, [])
    return page


def update_again(client: TestClient, page: Response) -> Response:
    """The update page reached from the changed page that ``agreed`` drew."""
    opening = press(client, sheet(page, "Look at the list again"), "Look at the list again")
    assert NOT_SAVED not in opening.text
    picker = press(client, sheet(opening, "Make changes"), "Make changes")
    update = press(client, sheet(picker, "Next"), "Next")
    assert 'data-kind="update"' in update.text
    return update


def moved_away(client: TestClient, page: Response) -> Response:
    """History reported Not yet elsewhere, and the next press of hers that only draws."""
    elsewhere(client, HISTORY, "work:not_yet")
    return onward(client, page)


@pytest.mark.parametrize(
    "kept_by", ["Look at the list again", "Next", "< Back", "Skip", "Resume changes", "a sign-in"]
)
def test_a_press_that_does_not_give_an_answer_up_keeps_it(hers: TestClient, kept_by: str) -> None:
    page = agreed(hers)
    if kept_by == "Look at the list again":
        page = press(hers, sheet(page, kept_by), kept_by)
    elif kept_by == "a sign-in":
        hers.cookies.clear()
        gate = press(hers, sheet(page, "Look at the list again"), "Look at the list again")
        assert gate.status_code == 401
        (keeps,) = [one for one in forms_of(gate) if "passphrase" in one.names]
        page = hers.post(KEEPS, data={**keeps.sent, "passphrase": HERS}, headers=PAGE)
        assert page.status_code == 200, said(page)
    else:
        page = update_again(hers, page)
        form = sheet(page, "Save")
        if kept_by == "< Back":
            page = press(hers, form, "< Back")
        elif kept_by == "Skip":
            page = press(hers, form, f"Skip: {HISTORY.title}")
        elif kept_by == "Resume changes":
            picker = press(hers, form, "< Back", choose={f"m.{form.at(MATH)}": "turned_in"})
            opening = press(hers, sheet(picker, "Next"), "< Back")
            assert f"{NOT_SAVED} One not saved." in said(opening)
            page = press(hers, sheet(opening, "Resume changes"), "Resume changes")
    before = check_in_tables(hers)
    moved = moved_away(hers, page)
    assert asked(moved) == [HISTORY.title], (kept_by, said(moved))
    assert "Blossom now has: Not yet Your answer: Done" in said(moved)
    assert check_in_tables(hers) == before
    assert reports(hers, HISTORY) == ["done", "not_yet"]


@pytest.mark.parametrize("given_up_by", ["Undo my changes", "Discard changes", "an accepted Save"])
def test_each_way_of_giving_a_work_answer_up_alone_ends_it(
    hers: TestClient, given_up_by: str
) -> None:
    page = agreed(hers)
    update = update_again(hers, page)
    form = sheet(update, "Save")
    at = form.at(HISTORY)
    assert form.sent[f"f.{at}"] == "1"
    if given_up_by == "Undo my changes":
        page = press(hers, form, f"Undo my changes: {HISTORY.title}")
    elif given_up_by == "Discard changes":
        picker = press(hers, form, "< Back", choose={f"m.{form.at(MATH)}": "turned_in"})
        opening = press(hers, sheet(picker, "Next"), "< Back")
        page = press(hers, sheet(opening, "Discard changes"), "Discard changes")
        assert NOT_SAVED not in page.text
    else:
        saved = press(hers, form, "Save", choose={f"m.{form.at(MATH)}": "turned_in"})
        assert saved.status_code == 422, said(saved)
        assert NOTHING_CHANGED in saved.text
        skipped = press(hers, sheet(saved, "Save"), f"Skip: {HISTORY.title}")
        saved = press(hers, sheet(skipped, "Save"), "Save")
        assert saved.status_code == 303, said(saved)
        page = hers.get(saved.headers["location"], headers=PAGE)
    before = check_in_tables(hers)
    moved = moved_away(hers, page)
    assert asked(moved) == [], (given_up_by, said(moved))
    assert NOT_SAVED not in moved.text
    assert check_in_tables(hers) == before
    assert reports(hers, HISTORY) == ["done", "not_yet"]


def test_a_tick_of_hers_put_back_to_what_is_saved_is_no_answer_whatever_changes_after(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY, MATH)
    at = update.at(HISTORY)
    picker = press(hers, update, "< Back", tick=(f"f.{at}",))
    form = sheet(press(hers, sheet(picker, "Next"), "Next"), "Save")
    assert (form.sent[f"f.{at}"], form.sent[f"a.{at}"]) == ("1", "done")
    page = press(hers, form, "< Back", untick=(f"f.{at}",))
    before = check_in_tables(hers)
    for outside in ("work:done", "work:not_yet"):
        elsewhere(hers, HISTORY, outside)
        page = onward(hers, page)
        assert page.status_code == 409
        assert asked(page) == [], (outside, said(page))
    opening = press(hers, sheet(page, "Look at the list again"), "Look at the list again")
    assert NOT_SAVED not in opening.text
    assert check_in_tables(hers) == before
    assert reports(hers, HISTORY) == ["done", "not_yet"]


def test_use_blossoms_gives_both_answers_up(hers: TestClient) -> None:
    case = WALKS["both: a tick and Yes, the tick agreed with and undone"]
    page = walked(hers, case)
    before = tables(hers)
    used = press(hers, sheet(page, "Look at the list again"), f"Use Blossom's: {HISTORY.title}")
    assert asked(used) == []
    assert NOT_SAVED not in used.text
    elsewhere(hers, HISTORY, "work:done")
    moved = onward(hers, used)
    assert asked(moved) == []
    assert NOT_SAVED not in moved.text
    assert {**tables(hers), "student_reports": []} == {**before, "student_reports": []}
    assert hand_ins(hers, HISTORY) == []


def test_clear_turn_in_answer_gives_the_turn_in_answer_up_and_keeps_the_tick(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    elsewhere(hers, HISTORY, "turned_in")
    page = press(hers, update, "Save", tick=(f"f.{at}",), choose={f"q.{at}": "turned_in"})
    assert asked(page) == [HISTORY.title]
    kept = press(hers, sheet(page, "Look at the list again"), f"Keep mine: {HISTORY.title}")
    form = to_save(hers, kept)
    assert (form.sent[f"f.{at}"], form.sent[f"q.{at}"]) == ("1", "turned_in")
    cleared = press(hers, form, f"Clear turn-in answer: {HISTORY.title}")
    elsewhere(hers, HISTORY, "unknown")
    moved = onward(hers, cleared)
    assert asked(moved) == [HISTORY.title]
    assert "Blossom now has: No update yet, Not sure Your answer: Done, Not sure" in said(moved)
    kept = press(hers, sheet(moved, "Look at the list again"), f"Keep mine: {HISTORY.title}")
    saved = press(hers, to_save(hers, kept), "Save")
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["done"]
    assert hand_ins(hers, HISTORY) == ["turned_in", "unknown"]


def test_an_answer_the_record_agrees_with_is_not_counted_as_unsaved_and_all_good_ends_it(
    hers: TestClient,
) -> None:
    page = agreed(hers)
    opening = press(hers, sheet(page, "Look at the list again"), "Look at the list again")
    assert NOT_SAVED not in opening.text
    assert {"Make changes", "All good!"} <= set(buttons(opening))
    form = sheet(opening, "All good!")
    assert f"a.{form.at(HISTORY)}" in form.sent
    left = press(hers, sheet(opening, "Make changes"), "Make changes")
    left = press(hers, sheet(left, "Next"), "Find homework by week")
    assert left.status_code == 303, said(left)
    good = press(hers, form, "All good!")
    assert good.status_code == 303, said(good)
    assert CheckInSaves(store_of(hers)).record(MONDAY) is not None
    assert reports(hers, HISTORY) == ["done"]
    result = hers.get(good.headers["location"], headers=PAGE)
    assert f"a.{form.at(HISTORY)}" not in sheet(result, "Make changes").sent


def test_all_good_over_an_answer_the_record_moved_away_from_asks_and_checks_nobody_in(
    hers: TestClient,
) -> None:
    page = agreed(hers)
    opening = press(hers, sheet(page, "Look at the list again"), "Look at the list again")
    elsewhere(hers, HISTORY, "work:not_yet")
    before = tables(hers)
    good = press(hers, sheet(opening, "All good!"), "All good!")
    assert good.status_code == 409
    assert asked(good) == [HISTORY.title]
    assert tables(hers) == before


@pytest.mark.parametrize(
    "forged",
    [
        {"a": "done"},
        {"t": "turned_in"},
        {"a": "done", "t": "turned_in"},
        {"a": "not_yet", "t": "needs_hand_in"},
    ],
)
@pytest.mark.parametrize("item", [HISTORY, SCIENCE, MATH])
def test_a_forged_mark_stores_nothing_the_inputs_do_not_say(
    hers: TestClient, item: Assignment, forged: dict[str, str]
) -> None:
    form = card(hers, item)
    at = form.at(item)
    marks = {f"{letter}.{at}": value for letter, value in forged.items()}
    before = tables(hers)
    saved = press(hers, form, "Save", forged=marks)
    assert saved.status_code == 422, said(saved)
    assert NOTHING_CHANGED in saved.text
    assert tables(hers) == before
    ticked = press(hers, card(hers, item), "Save", forged=marks, tick=(f"f.{at}",))
    if item is SCIENCE:
        assert ticked.status_code == 422
        assert tables(hers) == before
    else:
        assert ticked.status_code == 303, said(ticked)
        assert reports(hers, item)[-1] == "done"
        assert hand_ins(hers, item) == []


@pytest.mark.parametrize(
    "field_and_value",
    [("a", "1"), ("a", "unknown"), ("t", "1"), ("t", "done"), ("w", "1"), ("w", "turned_in")],
)
def test_a_mark_with_a_value_these_pages_do_not_write_refuses_the_form(
    hers: TestClient, field_and_value: tuple[str, str]
) -> None:
    letter, value = field_and_value
    form = card(hers, SCIENCE)
    at = form.at(SCIENCE)
    before = tables(hers)
    for button in ("Save", "< Back"):
        refused = press(hers, form, button, forged={f"{letter}.{at}": value}, untick=(f"f.{at}",))
        assert refused.status_code == 422, (button, refused.text)
        assert 'class="check-in"' not in refused.text
        assert DID_NOT_SAVE not in words(refused.text)
    assert tables(hers) == before


def test_a_forged_mark_on_a_row_that_moved_can_at_most_ask(hers: TestClient) -> None:
    form = card(hers, SCIENCE)
    at = form.at(SCIENCE)
    elsewhere(hers, SCIENCE, "turned_in")
    before = tables(hers)
    marks = {f"a.{at}": "done", f"t.{at}": "needs_hand_in"}
    sent = press(hers, form, "Save", forged=marks)
    assert sent.status_code == 409
    assert asked(sent) == [SCIENCE.title]
    assert "Blossom now has: Done, Turned in Your answer: Done, Still to turn in" in said(sent)
    assert tables(hers) == before


def test_a_turn_in_answer_left_as_saved_follows_the_record_on_a_card_whose_square_contradicts(
    hers: TestClient,
) -> None:
    elsewhere(hers, HISTORY, "needs_hand_in")
    form = card(hers, HISTORY)
    at = form.at(HISTORY)
    elsewhere(hers, HISTORY, "turned_in")
    sent = press(hers, form, "Save", tick=(f"f.{at}", f"n.{at}"))
    assert sent.status_code == 409
    assert asked(sent) == [HISTORY.title]
    kept = press(hers, sheet(sent, f"Keep mine: {HISTORY.title}"), f"Keep mine: {HISTORY.title}")
    again = to_save(hers, kept)
    assert {f"f.{at}", f"n.{at}"} <= again.sent.keys()
    saved = press(hers, again, "Save", untick=(f"n.{at}",))
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["done"]
    assert hand_ins(hers, HISTORY) == ["needs_hand_in", "turned_in"]


def test_a_square_left_as_saved_follows_the_record_on_a_card_whose_turn_in_answers_contradict(
    hers: TestClient,
) -> None:
    elsewhere(hers, HISTORY, "work:done")
    form = card(hers, HISTORY)
    at = form.at(HISTORY)
    elsewhere(hers, HISTORY, "work:not_yet")
    both = {f"q.{at}": "turned_in", f"m.{at}": "not_required"}
    sent = press(hers, form, "Save", choose=both)
    assert sent.status_code == 409
    assert asked(sent) == [HISTORY.title]
    kept = press(hers, sheet(sent, f"Keep mine: {HISTORY.title}"), f"Keep mine: {HISTORY.title}")
    again = to_save(hers, kept)
    assert f"f.{at}" not in again.sent
    saved = press(hers, again, "Save", untick=(f"q.{at}",))
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["done", "not_yet"]
    assert hand_ins(hers, HISTORY) == ["not_required"]


def test_a_form_kept_by_the_sign_in_and_drawn_again_reads_the_same(hers: TestClient) -> None:
    page = walked(hers, WALKS["both: a tick and Yes, the tick agreed with and undone"])
    form = sheet(page, "Look at the list again")
    hers.cookies.clear()
    gate = press(hers, form, "Look at the list again")
    assert gate.status_code == 401
    (keeps,) = [one for one in forms_of(gate) if "passphrase" in one.names]
    beside = ("go", "passphrase")
    carried = {name: value for name, value in keeps.sent.items() if name not in beside}
    assert carried == form.sent
    back = hers.post(KEEPS, data={**keeps.sent, "passphrase": HERS}, headers=PAGE)
    again = sheet(back, "Look at the list again")
    volatile = ("key", "go")
    assert {name: value for name, value in again.sent.items() if name not in volatile} == {
        name: value for name, value in form.sent.items() if name not in volatile
    }
    assert asked(back) == [HISTORY.title]


def refusing_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the next Save fail in the store, once, as a database that cannot be written."""
    real = CheckInSaves.save
    failed: list[bool] = []

    def save(self: CheckInSaves, *given: object, **named: object) -> object:
        if not failed:
            failed.append(True)
            msg = "made-up failure"
            raise sqlite3.OperationalError(msg)
        return real(self, *given, **named)  # type: ignore[arg-type]

    monkeypatch.setattr(CheckInSaves, "save", save)


@pytest.mark.parametrize("answered", [True, False])
def test_make_changes_on_a_corrections_refused_page_draws_its_card_and_checks_nobody_in(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch, answered: bool
) -> None:
    opening = hers.get(HOME, headers=PAGE)
    assert press(hers, sheet(opening, "All good!"), "All good!").status_code == 303
    record = tables(hers)["check_in_records"]
    assert len(record) == 1
    form = card(hers, HISTORY)
    at = form.at(HISTORY)
    refusing_once(monkeypatch)
    refused = press(hers, form, "Save", tick=(f"f.{at}",) if answered else ())
    assert refused.status_code == 500
    assert DID_NOT_SAVE in said(refused)
    drawn = press(hers, sheet(refused, "Make changes"), "Make changes")
    assert drawn.status_code == 200
    assert 'data-kind="update"' in drawn.text
    assert "What needs updating?" not in drawn.text
    again = sheet(drawn, "Save")
    assert again.sent["from"] == "card"
    assert again.sent.get(f"f.{at}") == ("1" if answered else None)
    assert [name for name in buttons(drawn) if name.startswith("Skip")] == []
    saved = press(hers, again, "Save", tick=(f"f.{at}",))
    assert saved.status_code == 303, said(saved)
    receipt = CheckInSaves(store_of(hers)).receipt(saved.headers["location"].partition("key=")[2])
    assert receipt is not None
    assert receipt.how == "correction"
    assert reports(hers, HISTORY) == ["done"]
    assert tables(hers)["check_in_records"] == record
