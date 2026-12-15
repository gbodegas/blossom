# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for her two answers on a card, each a statement of its own: an answer about the
work and an answer about turning it in stay hers through any number of changes made
elsewhere, are said beside what Blossom has each time the record differs from them, and
leave the form only by a press of hers. The rules are pure functions, checked over every
saved state and every pair of answers; the card is pressed as a plain form built from the
fields it drew, and the tables are read back after each case."""

import itertools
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
STOP_SAVE = f"{HOME}/stop-save"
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
CHANGED_HERE = "This changed while you were here."
NOTHING_YET = "You haven't changed anything yet."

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


def sheet(page: Response | str, button: str = "Save") -> Sheet:
    """The form of a page that holds the button read as ``button``: a card's own, unless
    another button is named."""
    found = [one for one in forms_of(page) if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in forms_of(page)])
    return found[0]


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


def card(client: TestClient, item: Assignment) -> Sheet:
    """The card of one assignment, opened by its address."""
    drawn = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn)


def said(page: Response) -> str:
    """The words of the check-in's part of a page."""
    return words(page.text[page.text.index('class="check-in"') :])


@dataclass(frozen=True)
class Walk:
    """One walk of a record that moves under an answer of hers: the homework, what she
    does to its card, then each change made elsewhere with what the card drawn by her next
    Save says beside it. After the last change she saves once more; ``work`` and
    ``turn_in`` are every event on record then, where a report taken back elsewhere
    leaves an event of the status it restored, ``None`` for no update."""

    item: Assignment
    steps: tuple[tuple[str, str], ...]
    tick: bool = False
    quick: str | None = None
    work: tuple[str | None, ...] = ()
    turn_in: tuple[str, ...] = ()


WALKS = {
    "work: another value, then a turn-in answer elsewhere": Walk(
        HISTORY,
        (
            ("work:not_yet", "Blossom now has: Not yet Your answer: Done"),
            (
                "needs_hand_in",
                "Blossom now has: Not yet, Still to turn in Your answer: Done, Still to turn in",
            ),
        ),
        tick=True,
        work=("not_yet", "done"),
        turn_in=("needs_hand_in",),
    ),
    "turn-in: another value, twice": Walk(
        SCIENCE,
        (
            (
                "not_required",
                "Blossom now has: Done, Nothing to turn in Your answer: Done, Turned in",
            ),
            ("unknown", "Blossom now has: Done, Not sure Your answer: Done, Turned in"),
        ),
        quick="turned_in",
        work=("done",),
        turn_in=("needs_hand_in", "not_required", "unknown", "turned_in"),
    ),
    "both: the tick agreed with and taken back": Walk(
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
}
"""Walks of a card whose homework moves twice under her answers."""


@pytest.mark.parametrize("name", WALKS)
def test_an_answer_of_hers_is_kept_and_said_each_time_the_record_differs_from_it(
    hers: TestClient, name: str
) -> None:
    case = WALKS[name]
    form = card(hers, case.item)
    tick = ("f",) if case.tick else ()
    choose = {"q": case.quick} if case.quick else {}
    keys = [form.sent["key"]]
    for at, (outside, question) in enumerate(case.steps):
        elsewhere(hers, case.item, outside)
        kept = check_in_tables(hers)
        if at == 0:
            page = press(hers, form, "Save", tick=tick, choose=choose)
        else:
            page = press(hers, form, "Save")
        assert page.status_code == 409, (outside, said(page))
        assert CHANGED_HERE in said(page), outside
        assert question in said(page), (outside, said(page))
        assert check_in_tables(hers) == kept
        form = sheet(page)
        assert form.sent["key"] not in keys
        keys.append(form.sent["key"])
        if case.tick:
            assert (form.sent.get("f"), form.sent.get("a")) == ("1", "done"), outside
        if case.quick:
            assert case.quick in (form.sent.get("q"), form.sent.get("m")), outside
            assert form.sent.get("t") == case.quick, outside
    saved = press(hers, form, "Save")
    assert saved.status_code == 303, said(saved)
    assert saved.headers["location"] == f"{HOME}?saved={keys[-1]}"
    assert tuple(reports(hers, case.item)) == case.work
    assert tuple(hand_ins(hers, case.item)) == case.turn_in


@pytest.mark.parametrize("kept_by", ["Keep editing", "a sign-in", "Stop that save"])
def test_a_press_that_does_not_give_an_answer_up_keeps_it(hers: TestClient, kept_by: str) -> None:
    form = card(hers, HISTORY)
    if kept_by == "Keep editing":
        leave = press(hers, form, "< Back", tick=("f",))
        assert "Leave without saving?" in said(leave)
        page = press(hers, sheet(leave, kept_by), kept_by)
    elif kept_by == "a sign-in":
        hers.cookies.clear()
        gate = press(hers, form, "Save", tick=("f",))
        assert gate.status_code == 401
        (keeps,) = [one for one in forms_of(gate) if "passphrase" in one.names]
        page = hers.post(KEEPS, data={**keeps.sent, "passphrase": HERS}, headers=PAGE)
        assert page.status_code == 200, said(page)
    else:
        name, _, _ = form.buttons["Save"]
        sent = {**form.sent, "f": "1", name: "stop"}
        page = hers.post(STOP_SAVE, data=sent, headers=PAGE)
        assert "Stopped. Nothing changed. Your answers are still here." in said(page)
    assert sheet(page).sent.get("f") == "1"
    elsewhere(hers, HISTORY, "work:not_yet")
    before = check_in_tables(hers)
    moved = press(hers, sheet(page), "Save")
    assert moved.status_code == 409, (kept_by, said(moved))
    assert "Blossom now has: Not yet Your answer: Done" in said(moved)
    assert check_in_tables(hers) == before
    assert reports(hers, HISTORY) == ["not_yet"]
    saved = press(hers, sheet(moved), "Save")
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["not_yet", "done"]


@pytest.mark.parametrize(
    "given_up_by", ["Undo my changes", "Use Blossom's", "Leave", "an accepted Save"]
)
def test_each_way_of_giving_a_work_answer_up_ends_it(hers: TestClient, given_up_by: str) -> None:
    form = card(hers, HISTORY)
    if given_up_by == "Undo my changes":
        again = sheet(press(hers, form, given_up_by, tick=("f",)))
    elif given_up_by == "Use Blossom's":
        elsewhere(hers, HISTORY, "work:not_yet")
        boxed = press(hers, form, "Save", tick=("f",))
        assert CHANGED_HERE in said(boxed)
        name = f"Use Blossom's: {HISTORY.title}"
        used = press(hers, sheet(boxed), name)
        assert (used.status_code, used.headers["location"]) == (303, HOME)
        again = card(hers, HISTORY)
    elif given_up_by == "Leave":
        leave = press(hers, form, "< Back", tick=("f",))
        assert f'href="{HOME}">Leave</a>' in leave.text
        again = card(hers, HISTORY)
    else:
        saved = press(hers, form, "Save", tick=("f",))
        assert saved.status_code == 303, said(saved)
        again = card(hers, HISTORY)
    stands = reports(hers, HISTORY)
    assert "a" not in again.sent
    assert again.sent.get("f") == ("1" if stands[-1:] == ["done"] else None)
    elsewhere(hers, HISTORY, "work:not_yet" if stands[-1:] == ["done"] else "work:done")
    before = tables(hers)
    moved = press(hers, again, "Save")
    assert moved.status_code != 303, (given_up_by, said(moved))
    assert CHANGED_HERE not in said(moved), (given_up_by, said(moved))
    assert NOTHING_YET in said(moved), (given_up_by, said(moved))
    assert "a" not in sheet(moved).sent
    assert tables(hers) == before


def test_a_tick_of_hers_put_back_to_what_is_saved_is_no_answer_whatever_changes_after(
    hers: TestClient,
) -> None:
    form = card(hers, HISTORY)
    name, _, _ = form.buttons["Save"]
    stopped = hers.post(STOP_SAVE, data={**form.sent, "f": "1", name: "stop"}, headers=PAGE)
    form = sheet(stopped)
    assert (form.sent["f"], form.sent["a"]) == ("1", "done")
    before = check_in_tables(hers)
    elsewhere(hers, HISTORY, "work:done")
    page = press(hers, form, "Save", untick=("f",))
    assert CHANGED_HERE not in said(page), said(page)
    elsewhere(hers, HISTORY, "work:not_yet")
    page = press(hers, sheet(page), "Save")
    assert CHANGED_HERE not in said(page), said(page)
    assert NOTHING_YET in said(page)
    assert "a" not in sheet(page).sent
    assert check_in_tables(hers) == before
    assert reports(hers, HISTORY) == ["done", "not_yet"]


def test_clear_turn_in_answer_gives_the_turn_in_answer_up_and_keeps_the_tick(
    hers: TestClient,
) -> None:
    form = card(hers, HISTORY)
    elsewhere(hers, HISTORY, "needs_hand_in")
    page = press(hers, form, "Save", tick=("f",), choose={"q": "turned_in"})
    assert (
        "Blossom now has: No update yet, Still to turn in Your answer: Done, Turned in"
    ) in said(page)
    form = sheet(page)
    assert (form.sent["f"], form.sent["t"]) == ("1", "turned_in")
    cleared = sheet(press(hers, form, "Clear turn-in answer"))
    assert cleared.sent["f"] == "1"
    assert not {"q", "m", "t"} & cleared.sent.keys()
    elsewhere(hers, HISTORY, "unknown")
    moved = press(hers, cleared, "Save")
    assert moved.status_code == 409, said(moved)
    assert "Blossom now has: No update yet, Not sure Your answer: Done, Not sure" in said(moved)
    saved = press(hers, sheet(moved), "Save")
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["done"]
    assert hand_ins(hers, HISTORY) == ["needs_hand_in", "unknown"]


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
    before = tables(hers)
    saved = press(hers, card(hers, item), "Save", forged=forged)
    assert saved.status_code == 422, said(saved)
    assert NOTHING_YET in said(saved)
    assert tables(hers) == before
    ticked = press(hers, card(hers, item), "Save", forged=forged, tick=("f",))
    if item is SCIENCE:
        assert ticked.status_code == 422
        assert tables(hers) == before
    else:
        assert ticked.status_code == 303, said(ticked)
        assert reports(hers, item)[-1] == "done"
        assert hand_ins(hers, item) == []


@pytest.mark.parametrize(
    "field_and_value",
    [
        ("a", "1"),
        ("a", "unknown"),
        ("t", "1"),
        ("t", "done"),
        ("w", "1"),
        ("w", "turned_in"),
        ("h", "done"),
    ],
)
def test_a_mark_with_a_value_these_pages_do_not_write_refuses_the_form(
    hers: TestClient, field_and_value: tuple[str, str]
) -> None:
    letter, value = field_and_value
    form = card(hers, SCIENCE)
    before = tables(hers)
    for button in ("Save", "< Back"):
        refused = press(hers, form, button, forged={letter: value}, untick=("f",))
        assert refused.status_code == 422, (button, refused.text)
        assert 'class="check-in"' not in refused.text
    assert tables(hers) == before


def test_a_forged_mark_on_a_row_that_moved_can_at_most_ask(hers: TestClient) -> None:
    form = card(hers, SCIENCE)
    elsewhere(hers, SCIENCE, "turned_in")
    before = tables(hers)
    sent = press(hers, form, "Save", forged={"a": "done", "t": "needs_hand_in"})
    assert sent.status_code == 409
    assert CHANGED_HERE in said(sent)
    assert "Blossom now has: Done, Turned in Your answer: Done, Still to turn in" in said(sent)
    assert tables(hers) == before


def test_a_turn_in_answer_left_as_saved_follows_the_record_on_a_card_whose_square_contradicts(
    hers: TestClient,
) -> None:
    elsewhere(hers, HISTORY, "needs_hand_in")
    form = card(hers, HISTORY)
    elsewhere(hers, HISTORY, "turned_in")
    sent = press(hers, form, "Save", tick=("f", "n"))
    assert sent.status_code == 409
    assert CHANGED_HERE in said(sent)
    again = sheet(sent)
    assert {"f", "n"} <= again.sent.keys()
    saved = press(hers, again, "Save", untick=("n",))
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["done"]
    assert hand_ins(hers, HISTORY) == ["needs_hand_in", "turned_in"]


def test_a_square_left_as_saved_follows_the_record_on_a_card_whose_turn_in_answers_contradict(
    hers: TestClient,
) -> None:
    elsewhere(hers, HISTORY, "work:done")
    form = card(hers, HISTORY)
    elsewhere(hers, HISTORY, "work:not_yet")
    both = {"q": "turned_in", "m": "not_required"}
    sent = press(hers, form, "Save", choose=both)
    assert sent.status_code == 409
    assert CHANGED_HERE in said(sent)
    again = sheet(sent)
    assert "f" not in again.sent
    saved = press(hers, again, "Save", untick=("q",))
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["done", "not_yet"]
    assert hand_ins(hers, HISTORY) == ["not_required"]


def test_a_form_kept_by_the_sign_in_and_drawn_again_reads_the_same(hers: TestClient) -> None:
    first = card(hers, HISTORY)
    elsewhere(hers, HISTORY, "work:not_yet")
    boxed = press(hers, first, "Save", tick=("f",), choose={"q": "turned_in"})
    form = sheet(boxed)
    assert (form.sent["a"], form.sent["t"]) == ("done", "turned_in")
    before = tables(hers)
    hers.cookies.clear()
    gate = press(hers, form, "Save")
    assert gate.status_code == 401
    (keeps,) = [one for one in forms_of(gate) if "passphrase" in one.names]
    carried = {name: value for name, value in keeps.sent.items() if name != "passphrase"}
    assert carried == form.sent
    back = hers.post(KEEPS, data={**keeps.sent, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, said(back)
    assert sheet(back).sent == form.sent
    assert tables(hers) == before
