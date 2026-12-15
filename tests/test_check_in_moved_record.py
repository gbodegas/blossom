# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for her answers against a record that moved while a card was open: what she left
as it was drawn follows the record, what she changed is said beside what Blossom has and
stays hers, "Use Blossom's" drops it and stores nothing, and a card left as it was just
leaves. Every press is a plain form post built from the fields the page drew, and the
tables are read back after each case."""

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
HOME = "/student/check-in"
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


def sheet(page: Response | str, button: str = "Save") -> Sheet:
    """The form of a page that holds the button read as ``button``: a card's own, unless
    another button is named."""
    reader = _Forms()
    reader.feed(page if isinstance(page, str) else page.text)
    found = [one for one in reader.forms.values() if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in reader.forms.values()])
    return found[0]


def press(
    client: TestClient,
    form: Sheet,
    button: str,
    *,
    tick: tuple[str, ...] = (),
    untick: tuple[str, ...] = (),
    choose: dict[str, str] | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked or emptied and these answers chosen, each of which
    must be a control the page drew."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *untick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    for one in untick:
        data.pop(one, None)
    data.update(choose or {})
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


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def elsewhere(client: TestClient, item: Assignment, said: str) -> None:
    """One report made outside the check-in, after whatever stands: ``work:`` and a
    status, or a turn-in state."""
    name = item.assignment_id
    records = store_of(client)
    clock = state_of(client)
    now, today = clock.real_clock.now(), clock.clock.today()
    if said.startswith("work:"):
        chain = records.student_reports(name)
        records.report_status(
            name,
            said.removeprefix("work:"),  # type: ignore[arg-type]
            None,
            expected_head=chain[-1].report_id if chain else None,
            now=now,
            today=today,
        )
        return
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


def card(client: TestClient, item: Assignment) -> Sheet:
    """The card of one assignment, opened by its address."""
    drawn = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn)


def said(page: Response) -> str:
    """The words of the check-in's part of a page."""
    return words(page.text[page.text.index('class="check-in"') :])


@dataclass(frozen=True)
class Moved:
    """One case of a row that moves under her card: which homework, what is reported
    elsewhere, what she does to the card, what the card then says Blossom has and she
    answered, and every report on record after she saves again."""

    item: Assignment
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
        outside="needs_hand_in",
        untick=True,
        now="Done, Still to turn in",
        hers="Not yet, Still to turn in",
        work=("done", "not_yet"),
        turn_in=("turned_in", "needs_hand_in"),
    ),
    "joins the list, the turn-in alone": Moved(
        SPELLING,
        outside="needs_hand_in",
        quick="not_required",
        now="Done, Still to turn in",
        hers="Done, Nothing to turn in",
        work=("done",),
        turn_in=("turned_in", "needs_hand_in", "not_required"),
    ),
    "joins the list, both": Moved(
        SPELLING,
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
        outside="needs_hand_in",
        more="unknown",
        now="Done, Still to turn in",
        hers="Done, Not sure",
        work=("done",),
        turn_in=("turned_in", "needs_hand_in", "unknown"),
    ),
    "leaves the list, the turn-in alone": Moved(
        SCIENCE,
        outside="turned_in",
        quick="not_required",
        now="Done, Turned in",
        hers="Done, Nothing to turn in",
        work=("done",),
        turn_in=("needs_hand_in", "turned_in", "not_required"),
    ),
    "leaves the list, the tick alone": Moved(
        SCIENCE,
        outside="turned_in",
        untick=True,
        now="Done, Turned in",
        hers="Not yet, Turned in",
        work=("done", "not_yet"),
        turn_in=("needs_hand_in", "turned_in"),
    ),
    "changes on the list, a More answer": Moved(
        MATH,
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
        outside="unknown",
        tick=True,
        now="No update yet, Not sure",
        hers="Done, Not sure",
        work=("done",),
        turn_in=("unknown",),
    ),
    "changes off the list, the tick alone": Moved(
        SPELLING,
        outside="not_required",
        untick=True,
        now="Done, Nothing to turn in",
        hers="Not yet, Nothing to turn in",
        work=("done", "not_yet"),
        turn_in=("turned_in", "not_required"),
    ),
    "changes off the list, both": Moved(
        SPELLING,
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


def answered(client: TestClient, case: Moved) -> tuple[Sheet, Response]:
    """Her card, drawn before the report made elsewhere and saved after it with her
    answers: the form as it was drawn, and what the Save was answered."""
    form = card(client, case.item)
    elsewhere(client, case.item, case.outside)
    return form, sent_again(client, form, case)


def sent_again(client: TestClient, form: Sheet, case: Moved) -> Response:
    """A Save of the form as it was first drawn, with her answers of this case."""
    choose = {}
    if case.quick:
        choose["q"] = case.quick
    if case.more:
        choose["m"] = case.more
    return press(
        client,
        form,
        "Save",
        tick=("f",) if case.tick else (),
        untick=("f",) if case.untick else (),
        choose=choose,
    )


@pytest.mark.parametrize("name", MOVES)
def test_an_answer_on_a_row_that_moved_is_said_and_only_what_she_said_is_stored(
    hers: TestClient, name: str
) -> None:
    case = MOVES[name]
    before = tables(hers)["check_in_saves"]
    form, refused = answered(hers, case)
    assert refused.status_code == 409
    assert CHANGED_HERE in said(refused)
    assert f"Blossom now has: {case.now} Your answer: {case.hers}" in said(refused)
    stands = tables(hers)
    assert stands["check_in_saves"] == before
    by_hand = sent_again(hers, form, case)
    assert by_hand.status_code == 409
    assert f"Blossom now has: {case.now} Your answer: {case.hers}" in said(by_hand)
    assert tables(hers) == stands
    saved = press(hers, sheet(refused), "Save")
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
    button = f"Use Blossom's: {case.item.title}"
    used = press(hers, sheet(refused), button)
    assert (used.status_code, used.headers.get("location")) == (303, HOME)
    assert tables(hers) == before
    again = card(hers, case.item)
    assert not {"a", "t"} & again.sent.keys()
    untouched = press(hers, again, "Save")
    assert NOTHING_YET in said(untouched)
    assert tables(hers) == before


@pytest.mark.parametrize(("item", "outside"), [(SPELLING, "needs_hand_in"), (SCIENCE, "turned_in")])
def test_a_row_that_moved_under_a_card_she_left_alone_raises_no_question(
    hers: TestClient, item: Assignment, outside: str
) -> None:
    _, refused = answered(hers, Moved(item, outside=outside))
    before = tables(hers)
    assert refused.status_code != 303
    assert CHANGED_HERE not in said(refused)
    assert NOTHING_YET in said(refused)
    again = sheet(refused)
    assert not {"a", "t"} & again.sent.keys()
    assert again.sent["q"] == outside
    left = press(hers, again, "< Back")
    assert (left.status_code, left.headers.get("location")) == (303, HOME)
    assert tables(hers) == before


def test_a_card_opened_and_left_as_it_was_just_leaves(hers: TestClient) -> None:
    for item in (SPELLING, MATH, HISTORY, SCIENCE):
        left = press(hers, card(hers, item), "< Back")
        assert (left.status_code, left.headers.get("location")) == (303, HOME), item.title
