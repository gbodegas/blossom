# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for her answers against a record that moved while a page was open: what she left
as it was drawn follows the record, what she changed is asked about and stays hers, a
question stays open until she answers it, "Use Blossom's" takes the card off the page, and
leaving asks only when a draft says something. Every press is a plain form post built from
the fields the page drew, and the tables are read back after each case."""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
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
WEDNESDAY = date(2026, 12, 16)
FRIDAY_BEFORE = date(2026, 12, 11)
BEFORE = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
SAVE = f"{HOME}/save"
TURN_IN_LIST = "/student/to-turn-in"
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
QUESTION = "Does this list look right?"
NOT_SAVED = "You have changes that are not saved."
LEAVE = "Leave without saving?"
NOTHING_CHANGED = "Nothing changed here. Update it or skip."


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
HISTORY = work("timeline", "Bronze age timeline", "History", WEDNESDAY)
SPELLING = work("spelling", "Spelling list", "English", date(2026, 12, 18))
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))


@dataclass
class Sheet:
    """One form of a page as a browser holds it: where it goes, what it would send as it
    stands, every control's name, and each button by the name it is read by."""

    action: str = ""
    sent: dict[str, str] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)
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
            sheet.names.add(given["name"])
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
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
    to: str | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked or emptied and these answers chosen, each of which
    must be a control the page drew. ``to`` sends the same fields to another address, as no
    page would."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *untick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    data.update(choose or {})
    for one in untick:
        data.pop(one, None)
    if name:
        data[name] = value
    return client.post(to or formaction or form.action, data=data, headers=PAGE)


def trial_copy(*items: Assignment) -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and these made-up
    assignments on record."""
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
        store_of(client).upsert_assignments(list(items))
        with_real_clock(client, SetClock(MONDAY, AT_403))
        yield client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy with four made-up assignments: Math at Not yet, History with no
    update, Science Done and still to turn in, all on today's list, and Spelling Done and
    turned in, which is off it."""
    for client in trial_copy(MATH, HISTORY, SPELLING, SCIENCE):
        records = store_of(client)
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


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def turn_in_elsewhere(client: TestClient, item: Assignment, state: str) -> None:
    """A hand-in report made outside the check-in, after whatever stands."""
    name = item.assignment_id
    records = store_of(client)
    chain = records.hand_in_chains([name]).get(name, [])
    clock = state_of(client)
    records.record_hand_in(
        name,
        state,  # type: ignore[arg-type]
        None,
        None,
        expected_head=chain[-1].event_id if chain else None,
        now=clock.real_clock.now(),
        today=clock.clock.today(),
    )


def work_elsewhere(client: TestClient, item: Assignment, status: str) -> None:
    """A work report made outside the check-in, after whatever stands."""
    name = item.assignment_id
    records = store_of(client)
    chain = records.student_reports(name)
    clock = state_of(client)
    records.report_status(
        name,
        status,  # type: ignore[arg-type]
        None,
        expected_head=chain[-1].report_id if chain else None,
        now=clock.real_clock.now(),
        today=clock.clock.today(),
    )


def elsewhere(client: TestClient, item: Assignment, said: str) -> None:
    """One report made outside the check-in: ``work:`` and a status, or a turn-in state."""
    if said.startswith("work:"):
        work_elsewhere(client, item, said.removeprefix("work:"))
    else:
        turn_in_elsewhere(client, item, said)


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
    """The homework a changed page asks about, by its "Keep mine" buttons."""
    return [
        name.removeprefix("Keep mine: ") for name in buttons(page) if name.startswith("Keep mine")
    ]


def checked_in(client: TestClient) -> None:
    """Her All good! over the list as it stands."""
    opening = client.get(HOME, headers=PAGE)
    assert press(client, sheet(opening, "All good!"), "All good!").status_code == 303


def to_save(client: TestClient, page: Response) -> Sheet:
    """The form with Save that a settled changed page leads to: through "Look at the list
    again" and "Resume changes" wherever a page offers them."""
    for onward in ("Look at the list again", "Resume changes"):
        if onward in buttons(page):
            page = press(client, sheet(page, onward), onward)
    return sheet(page, "Save")


@dataclass(frozen=True)
class Moved:
    """One case of a row that moves under her card: which homework, whether its card is
    opened alone or through the list, what is reported elsewhere, what she does to the
    card, whether she is asked, what the question says, and every report on record after
    she keeps her answer and saves."""

    item: Assignment
    alone: bool
    outside: str
    untick: bool = False
    tick: bool = False
    quick: str | None = None
    more: str | None = None
    now: str = ""
    hers: str = ""
    work: tuple[str, ...] = ()
    turn_in: tuple[str, ...] = ()


MOVES = {
    "joins the list, the tick alone": Moved(
        SPELLING,
        alone=True,
        outside="needs_hand_in",
        untick=True,
        now="Done, Still to turn in",
        hers="Not yet, Still to turn in",
        work=("done", "not_yet"),
        turn_in=("turned_in", "needs_hand_in"),
    ),
    "joins the list, the turn-in alone": Moved(
        SPELLING,
        alone=True,
        outside="needs_hand_in",
        quick="not_required",
        now="Done, Still to turn in",
        hers="Done, Nothing to turn in",
        work=("done",),
        turn_in=("turned_in", "needs_hand_in", "not_required"),
    ),
    "joins the list, both": Moved(
        SPELLING,
        alone=True,
        outside="needs_hand_in",
        untick=True,
        quick="not_required",
        now="Done, Still to turn in",
        hers="Not yet, Nothing to turn in",
        work=("done", "not_yet"),
        turn_in=("turned_in", "needs_hand_in", "not_required"),
    ),
    "joins the list, a More answer": Moved(
        SPELLING,
        alone=True,
        outside="needs_hand_in",
        more="unknown",
        now="Done, Still to turn in",
        hers="Done, Not sure",
        work=("done",),
        turn_in=("turned_in", "needs_hand_in", "unknown"),
    ),
    "leaves the list, the turn-in alone": Moved(
        SCIENCE,
        alone=False,
        outside="turned_in",
        quick="not_required",
        now="Done, Turned in",
        hers="Done, Nothing to turn in",
        work=("done",),
        turn_in=("needs_hand_in", "turned_in", "not_required"),
    ),
    "leaves the list, the tick alone": Moved(
        SCIENCE,
        alone=False,
        outside="turned_in",
        untick=True,
        now="Done, Turned in",
        hers="Not yet, Turned in",
        work=("done", "not_yet"),
        turn_in=("needs_hand_in", "turned_in"),
    ),
    "changes on the list, a More answer": Moved(
        MATH,
        alone=False,
        outside="work:done",
        tick=True,
        more="turned_in",
        now="Done",
        hers="Done, Turned in",
        work=("not_yet", "done"),
        turn_in=("turned_in",),
    ),
    "changes on the list, the tick alone": Moved(
        HISTORY,
        alone=False,
        outside="unknown",
        tick=True,
        now="No update yet, Not sure",
        hers="Done, Not sure",
        work=("done",),
        turn_in=("unknown",),
    ),
    "changes off the list, the tick alone": Moved(
        SPELLING,
        alone=True,
        outside="not_required",
        untick=True,
        now="Done, Nothing to turn in",
        hers="Not yet, Nothing to turn in",
        work=("done", "not_yet"),
        turn_in=("turned_in", "not_required"),
    ),
    "changes off the list, both": Moved(
        SPELLING,
        alone=True,
        outside="not_required",
        untick=True,
        more="unknown",
        now="Done, Nothing to turn in",
        hers="Not yet, Not sure",
        work=("done", "not_yet"),
        turn_in=("turned_in", "not_required", "unknown"),
    ),
}
"""A row that joins the list, leaves it, changes on it and changes off it, under each of
her answers."""


def answered(client: TestClient, case: Moved, button: str = "Save") -> tuple[Sheet, Response]:
    """Her card, drawn before the report made elsewhere and sent after it with her answers."""
    form = card(client, case.item) if case.alone else update_page(client, case.item)
    at = form.at(case.item)
    elsewhere(client, case.item, case.outside)
    choose = {}
    if case.quick:
        choose[f"q.{at}"] = case.quick
    if case.more:
        choose[f"m.{at}"] = case.more
    sent = press(
        client,
        form,
        button,
        tick=(f"f.{at}",) if case.tick else (),
        untick=(f"f.{at}",) if case.untick else (),
        choose=choose,
    )
    return form, sent


@pytest.mark.parametrize("name", MOVES)
def test_an_answer_on_a_row_that_moved_is_asked_about_and_only_what_she_said_is_stored(
    hers: TestClient, name: str
) -> None:
    case = MOVES[name]
    _, refused = answered(hers, case)
    assert refused.status_code == 409
    assert CHANGED in refused.text
    assert asked(refused) == [case.item.title]
    assert f"Blossom now has: {case.now} Your answer: {case.hers}" in said(refused)
    before = tables(hers)
    changed = sheet(refused, "Look at the list again")
    by_hand = press(hers, changed, "Look at the list again", to=SAVE)
    assert by_hand.status_code == 409
    assert asked(by_hand) == [case.item.title]
    assert tables(hers) == before
    kept = press(hers, changed, f"Keep mine: {case.item.title}")
    assert asked(kept) == []
    saved = press(hers, to_save(hers, kept), "Save")
    assert saved.status_code == 303, said(saved)
    assert tuple(reports(hers, case.item)) == case.work
    assert tuple(hand_ins(hers, case.item)) == case.turn_in


@pytest.mark.parametrize("name", MOVES)
def test_use_blossoms_on_a_row_that_moved_stores_nothing_of_hers(
    hers: TestClient, name: str
) -> None:
    case = MOVES[name]
    _, refused = answered(hers, case)
    before = tables(hers)
    changed = sheet(refused, "Look at the list again")
    used = press(hers, changed, f"Use Blossom's: {case.item.title}")
    assert used.status_code in (200, 303)
    if used.status_code == 200:
        assert asked(used) == []
        assert NOT_SAVED not in used.text
        assert "Save" not in buttons(used)
    assert tables(hers) == before


@pytest.mark.parametrize("alone", [True, False])
def test_a_row_that_moved_under_a_card_she_left_alone_raises_no_question(
    hers: TestClient, alone: bool
) -> None:
    item = SPELLING if alone else SCIENCE
    case = Moved(item, alone=alone, outside="needs_hand_in" if alone else "turned_in")
    _, refused = answered(hers, case)
    assert refused.status_code == 409
    assert CHANGED in refused.text
    assert asked(refused) == []
    before = tables(hers)
    again = press(hers, sheet(refused, "Look at the list again"), "Look at the list again")
    assert NOT_SAVED not in again.text
    assert tables(hers) == before
    by_hand = press(
        hers, sheet(refused, "Look at the list again"), "Look at the list again", to=SAVE
    )
    assert by_hand.status_code == 422
    assert NOTHING_CHANGED in by_hand.text
    assert tables(hers) == before


def test_a_draft_resumed_from_the_opening_question_is_compared_with_the_record(
    hers: TestClient,
) -> None:
    update = update_page(hers, SCIENCE)
    at = update.at(SCIENCE)
    picker = press(hers, update, "< Back", choose={f"q.{at}": "not_required"})
    opening = press(hers, sheet(picker, "Next"), "< Back")
    assert NOT_SAVED in opening.text
    turn_in_elsewhere(hers, SCIENCE, "turned_in")
    before = tables(hers)
    resumed = press(hers, sheet(opening, "Resume changes"), "Resume changes")
    assert resumed.status_code == 409
    assert asked(resumed) == [SCIENCE.title]
    assert "Blossom now has: Done, Turned in Your answer: Done, Nothing to turn in" in said(resumed)
    assert tables(hers) == before


def test_a_draft_kept_by_the_sign_in_page_is_compared_with_the_record(hers: TestClient) -> None:
    form = card(hers, SPELLING)
    at = form.at(SPELLING)
    turn_in_elsewhere(hers, SPELLING, "needs_hand_in")
    before = tables(hers)
    hers.cookies.clear()
    gate = press(hers, form, "Save", untick=(f"f.{at}",))
    assert gate.status_code == 401
    (keeps,) = [one for one in forms_of(gate) if "passphrase" in one.names]
    assert keeps.action == KEEPS
    back = hers.post(KEEPS, data={**keeps.sent, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 409, said(back)
    assert asked(back) == [SPELLING.title]
    assert "Blossom now has: Done, Still to turn in Your answer: Not yet, Still to turn in" in said(
        back
    )
    assert tables(hers) == before
    kept = press(hers, sheet(back, "Look at the list again"), f"Keep mine: {SPELLING.title}")
    saved = press(hers, to_save(hers, kept), "Save")
    assert saved.status_code == 303
    assert reports(hers, SPELLING) == ["done", "not_yet"]
    assert hand_ins(hers, SPELLING) == ["turned_in", "needs_hand_in"]
    assert CheckInSaves(store_of(hers)).record(MONDAY) is None


def test_a_question_stays_open_through_later_changes_to_any_homework(hers: TestClient) -> None:
    update = update_page(hers, MATH, HISTORY, SCIENCE)
    work_elsewhere(hers, HISTORY, "not_yet")
    first = press(
        hers,
        update,
        "Save",
        tick=(f"f.{update.at(HISTORY)}",),
        choose={
            f"m.{update.at(MATH)}": "turned_in",
            f"q.{update.at(SCIENCE)}": "not_required",
        },
    )
    assert first.status_code == 409
    assert asked(first) == [HISTORY.title]
    before = tables(hers)
    turn_in_elsewhere(hers, SCIENCE, "turned_in")
    second = press(hers, sheet(first, "Look at the list again"), "Look at the list again")
    assert sorted(asked(second)) == sorted([HISTORY.title, SCIENCE.title])
    work_elsewhere(hers, MATH, "done")
    third = press(hers, sheet(second, "Look at the list again"), "Look at the list again")
    assert sorted(asked(third)) == sorted([MATH.title, HISTORY.title, SCIENCE.title])
    turn_in_elsewhere(hers, HISTORY, "unknown")
    fourth = press(hers, sheet(third, "Look at the list again"), "Look at the list again")
    assert sorted(asked(fourth)) == sorted([MATH.title, HISTORY.title, SCIENCE.title])
    assert "Blossom now has: Not yet, Not sure Your answer: Done, Not sure" in said(fourth)
    after = {**before, "student_reports": [], "hand_in_events": []}
    assert {**tables(hers), "student_reports": [], "hand_in_events": []} == after
    by_hand = press(
        hers, sheet(fourth, "Look at the list again"), "Look at the list again", to=SAVE
    )
    assert by_hand.status_code == 409
    assert len(asked(by_hand)) == 3
    assert reports(hers, HISTORY) == ["not_yet"]
    assert hand_ins(hers, MATH) == []


def test_keep_mine_on_one_row_leaves_the_others_open_and_a_new_change_asks_again(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY, SCIENCE)
    work_elsewhere(hers, HISTORY, "not_yet")
    turn_in_elsewhere(hers, SCIENCE, "turned_in")
    both = press(
        hers,
        update,
        "Save",
        tick=(f"f.{update.at(HISTORY)}",),
        choose={f"q.{update.at(SCIENCE)}": "not_required"},
    )
    assert sorted(asked(both)) == sorted([HISTORY.title, SCIENCE.title])
    one = press(hers, sheet(both, "Look at the list again"), f"Keep mine: {HISTORY.title}")
    assert asked(one) == [SCIENCE.title]
    turn_in_elsewhere(hers, MATH, "unknown")
    still = press(hers, sheet(one, "Look at the list again"), "Look at the list again")
    assert asked(still) == [SCIENCE.title]
    turn_in_elsewhere(hers, HISTORY, "unknown")
    again = press(hers, sheet(still, "Look at the list again"), "Look at the list again")
    assert sorted(asked(again)) == sorted([HISTORY.title, SCIENCE.title])
    assert "Blossom now has: Not yet, Not sure Your answer: Done, Not sure" in said(again)
    form = sheet(again, "Look at the list again")
    kept = press(hers, form, f"Keep mine: {HISTORY.title}")
    kept = press(hers, sheet(kept, "Look at the list again"), f"Keep mine: {SCIENCE.title}")
    assert asked(kept) == []
    saved = press(hers, to_save(hers, kept), "Save")
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY) == ["not_yet", "done"]
    assert hand_ins(hers, HISTORY) == ["unknown"]
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in", "turned_in", "not_required"]
    assert hand_ins(hers, MATH) == ["unknown"]
    assert reports(hers, MATH) == ["not_yet"]


def test_an_open_question_on_homework_that_leaves_the_record_is_named_and_dropped(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY, SCIENCE)
    work_elsewhere(hers, HISTORY, "not_yet")
    both = press(
        hers,
        update,
        "Save",
        tick=(f"f.{update.at(HISTORY)}",),
    )
    assert asked(both) == [HISTORY.title]
    form = sheet(both, "Look at the list again")
    rows = json.loads(form.sent["rows"])
    rows[form.at(HISTORY)][0] = "assignment-made-up-left-the-record"
    form.sent["rows"] = json.dumps(rows, separators=(",", ":"))
    before = tables(hers)
    gone = press(hers, form, "Look at the list again")
    assert gone.status_code == 409
    assert asked(gone) == []
    assert "One of your answers can't be saved. That homework is not in Blossom." in said(gone)
    assert tables(hers) == before


def test_a_page_press_under_a_stopped_key_is_answered_as_any_other_form_of_its_sitting(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    saved = press(hers, update, "Save", tick=(f"f.{update.at(HISTORY)}",))
    assert saved.status_code == 303
    saves = CheckInSaves(store_of(hers))
    clock = state_of(hers)
    late = update_page(hers, MATH)
    late.sent["sitting"] = update.sent["sitting"]
    saves.stop(late.sent["key"], now=clock.real_clock.now(), today=clock.clock.today())
    work_elsewhere(hers, MATH, "done")
    before = tables(hers)
    again = press(hers, late, "< Back")
    assert again.status_code == 303
    assert again.headers["location"].endswith("&" + saved.headers["location"].partition("?")[2])
    drawn = press(hers, late, "< Back", choose={f"m.{late.at(MATH)}": "turned_in"})
    assert drawn.status_code == 409
    assert CHANGED in drawn.text
    assert "Stopped." not in drawn.text
    assert tables(hers) == before


def use_blossoms(client: TestClient, form: Sheet, item: Assignment, **answers: str) -> Response:
    """A report made elsewhere under her answer on one card, her Save, and then her "Use
    Blossom's" on the question it raises."""
    turn_in_elsewhere(client, item, "turned_in")
    refused = press(client, form, "Save", choose=answers)
    assert asked(refused) == [item.title], said(refused)
    return press(client, sheet(refused, "Look at the list again"), f"Use Blossom's: {item.title}")


def test_use_blossoms_on_the_only_card_before_the_check_in_draws_the_opening_question(
    hers: TestClient,
) -> None:
    update = update_page(hers, SCIENCE)
    before = tables(hers)
    used = use_blossoms(hers, update, SCIENCE, **{f"q.{update.at(SCIENCE)}": "not_required"})
    assert used.status_code == 200
    assert QUESTION in used.text
    assert NOT_SAVED not in used.text
    assert "All good!" in buttons(used)
    assert {**tables(hers), "hand_in_events": []} == {**before, "hand_in_events": []}


def test_use_blossoms_on_one_of_two_cards_leaves_the_other_card_alone_on_the_page(
    hers: TestClient,
) -> None:
    update = update_page(hers, MATH, SCIENCE)
    used = use_blossoms(
        hers,
        update,
        SCIENCE,
        **{f"q.{update.at(SCIENCE)}": "not_required", f"m.{update.at(MATH)}": "turned_in"},
    )
    assert used.status_code == 200
    assert f"{NOT_SAVED} One not saved." in said(used)
    resumed = press(hers, sheet(used, "Resume changes"), "Resume changes")
    assert 'data-kind="update"' in resumed.text
    assert [name for name in buttons(resumed) if name.startswith("Skip")] == [f"Skip: {MATH.title}"]
    saved = press(hers, sheet(resumed, "Save"), "Save")
    assert saved.status_code == 303
    assert hand_ins(hers, MATH) == ["turned_in"]
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in", "turned_in"]


def test_use_blossoms_after_the_check_in_goes_to_the_result_or_the_cards_left(
    hers: TestClient,
) -> None:
    checked_in(hers)
    update = update_page(hers, SCIENCE)
    used = use_blossoms(hers, update, SCIENCE, **{f"q.{update.at(SCIENCE)}": "not_required"})
    assert (used.status_code, used.headers.get("location")) == (303, HOME)
    turn_in_elsewhere(hers, SCIENCE, "needs_hand_in")
    update = update_page(hers, MATH, SCIENCE)
    used = use_blossoms(
        hers,
        update,
        SCIENCE,
        **{f"q.{update.at(SCIENCE)}": "not_required", f"m.{update.at(MATH)}": "turned_in"},
    )
    assert used.status_code == 200
    assert 'data-kind="update"' in used.text
    assert [name for name in buttons(used) if name.startswith("Skip")] == [f"Skip: {MATH.title}"]


def test_use_blossoms_on_a_correction_goes_back_where_the_card_was_opened_from(
    hers: TestClient,
) -> None:
    form = card(hers, SCIENCE)
    before = tables(hers)
    used = use_blossoms(hers, form, SCIENCE, **{f"q.{form.at(SCIENCE)}": "not_required"})
    assert (used.status_code, used.headers.get("location")) == (303, HOME)
    assert {**tables(hers), "hand_in_events": []} == {**before, "hand_in_events": []}
    update = update_page(hers, HISTORY)
    first = press(hers, update, "Save", tick=(f"f.{update.at(HISTORY)}",))
    result = first.headers["location"]
    key = result.partition("key=")[2]
    turn_in_elsewhere(hers, SCIENCE, "needs_hand_in")
    form = card(hers, SCIENCE, f"?saved={key}")
    used = use_blossoms(hers, form, SCIENCE, **{f"q.{form.at(SCIENCE)}": "not_required"})
    assert (used.status_code, used.headers.get("location")) == (303, result)


def test_picking_alone_just_leaves(hers: TestClient) -> None:
    update = update_page(hers, MATH, HISTORY)
    for button, place in (("< Back", None), ("Find homework by week", WEEK)):
        picker = sheet(press(hers, update, "< Back"), "Next")
        if place is None:
            opening = press(hers, picker, button)
            assert QUESTION in opening.text
            assert NOT_SAVED not in opening.text
            continue
        left = press(hers, picker, button)
        assert (left.status_code, left.headers.get("location")) == (303, place)


def test_a_card_opened_and_left_as_it_was_just_leaves(hers: TestClient) -> None:
    for query in ("", "?turn_in=update"):
        left = press(hers, card(hers, SPELLING, query), "< Back")
        assert (left.status_code, left.headers.get("location")) == (303, HOME), query
    left = press(hers, card(hers, MATH), "< Back")
    assert (left.status_code, left.headers.get("location")) == (303, HOME)


def test_add_to_my_turn_in_list_left_without_saving_asks_first(hers: TestClient) -> None:
    turn_in_elsewhere(hers, SPELLING, "unknown")
    before = tables(hers)
    left = press(hers, card(hers, SPELLING, "?turn_in=add"), "< Back")
    assert left.status_code == 200
    assert LEAVE in left.text
    assert "Keep editing" in buttons(left)
    assert tables(hers) == before


def test_leaving_with_a_draft_that_says_something_asks_first(hers: TestClient) -> None:
    update = update_page(hers, MATH)
    picker = press(hers, update, "< Back", tick=(f"f.{update.at(MATH)}",))
    left = press(hers, sheet(picker, "Next"), "Find homework by week")
    assert left.status_code == 200
    assert LEAVE in left.text
    form = card(hers, SPELLING)
    left = press(hers, form, "< Back", untick=(f"f.{form.at(SPELLING)}",))
    assert left.status_code == 200
    assert LEAVE in left.text
    assert reports(hers, MATH) == ["not_yet"]
    assert reports(hers, SPELLING) == ["done"]
