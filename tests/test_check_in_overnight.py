# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for one homework's card left open over a change of day: its first Save on another
day writes nothing and draws the card for that day, with her answers, a new key and the
day it was started on; an answer on a row that moved is said beside what Blossom has; and
the Save after it stores her answers and checks nobody in. A new day alone, which changes
only the due words, says nothing more. Every press is a plain form post built from the
fields the page drew, and the tables are read back."""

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
    with_clock,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
WEDNESDAY = date(2026, 12, 16)
THURSDAY = date(2026, 12, 17)
SATURDAY = date(2026, 12, 19)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
LATER = {
    "the next day": (TUESDAY, datetime(2026, 12, 15, 21, 3, tzinfo=UTC)),
    "two days later": (WEDNESDAY, datetime(2026, 12, 16, 21, 3, tzinfo=UTC)),
    "a Saturday": (SATURDAY, datetime(2026, 12, 19, 21, 3, tzinfo=UTC)),
}
"""The days a card of the Monday is sent on, each with 4:03 PM of it."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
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
WORDS_CHANGED = "Its title, class or due day changed."
LEAVE = "Leave without saving?"
NOTHING_YET = "You haven't changed anything yet."
STARTED_ON_MONDAY = "You started this on Monday. Press Save to keep it."
CARD_ON_HER_WEEK = "Time for your check-in"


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
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked, each of which must be a control the page drew."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in tick:
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    if name:
        data[name] = value
    return client.post(formaction or form.action, data=data, headers=PAGE)


def at_time(client: TestClient, day: date, moment: datetime) -> None:
    """Move both of a running copy's clocks: the household day and the time."""
    with_clock(client, SetClock(day, moment))
    with_real_clock(client, SetClock(day, moment))


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy at 4:03 PM of the Monday with her signed in, checked in for the day by
    All good!, and two made-up assignments with no update: Math and History."""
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
        store_of(client).upsert_assignments([MATH, HISTORY])
        at_time(client, MONDAY, AT_403)
        opening = client.get(HOME, headers=PAGE)
        assert press(client, sheet(opening, "All good!"), "All good!").status_code == 303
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


def moved(client: TestClient, how: str) -> None:
    """One change to History made outside the check-in: a work report, a turn-in report, a
    new title, a new due date, a hand-in record that cannot be read, or the homework taken
    off the record."""
    name = HISTORY.assignment_id
    records = store_of(client)
    clock = state_of(client)
    now, today = clock.real_clock.now(), clock.clock.today()
    if how == "work":
        records.report_status(name, "not_yet", None, expected_head=None, now=now, today=today)
    elif how in ("turn-in", "unreadable"):
        records.record_hand_in(
            name, "unknown", None, None, expected_head=None, now=now, today=today
        )
        if how == "unreadable":
            records._connection.execute("UPDATE hand_in_events SET state = 'invalid-state'")
            records._connection.commit()
    elif how == "title":
        records.upsert_assignments([HISTORY.model_copy(update={"title": "Iron age timeline"})])
    elif how == "date":
        records.upsert_assignments([HISTORY.model_copy(update={"due_date": THURSDAY})])
    else:
        records._connection.execute("DELETE FROM assignments WHERE assignment_id = ?", (name,))
        records._connection.commit()


def card(client: TestClient, item: Assignment) -> Sheet:
    """The card of one assignment, opened by its address."""
    drawn = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn)


def said(page: Response) -> str:
    """The words of the check-in's part of a page."""
    return words(page.text[page.text.index('class="check-in"') :])


def on_her_week(client: TestClient) -> bool:
    """Whether her week shows the card of a pending check-in."""
    return CARD_ON_HER_WEEK in words(client.get(WEEK, headers=PAGE).text)


def her_tick(form: Sheet) -> tuple[str | None, str | None]:
    """History's square and the mark of her answer about its work, as a form carries them."""
    return form.sent.get("f"), form.sent.get("a")


def a_card_drawn_for(day: date, page: Response, first: Sheet) -> Sheet:
    """The form of a page that must be History's card as ``day`` draws it after a Save of
    the form ``first``, which was drawn on the Monday: it says the day it was started on,
    carries the day it is drawn on and a new key, and says nothing of another day's
    list."""
    assert page.status_code == 409, said(page)
    assert 'data-kind="card"' in page.text, said(page)
    assert STARTED_ON_MONDAY in said(page)
    assert "That page was for" not in page.text
    form = sheet(page)
    assert form.sent["day"] == day.isoformat()
    assert form.sent["assignment"] == first.sent["assignment"]
    assert form.sent["key"] != first.sent["key"]
    return form


@pytest.mark.parametrize("when", LATER)
def test_a_card_saved_on_a_later_day_is_drawn_for_that_day_and_its_next_save_checks_nobody_in(
    hers: TestClient, when: str
) -> None:
    day, moment = LATER[when]
    first = card(hers, HISTORY)
    at_time(hers, day, moment)
    before = tables(hers)
    pending = on_her_week(hers)
    assert pending is (day != SATURDAY)
    late = press(hers, first, "Save", tick=("f",))
    form = a_card_drawn_for(day, late, first)
    assert CHANGED_HERE not in said(late)
    assert her_tick(form) == ("1", "done")
    assert tables(hers) == before
    saved = press(hers, form, "Save")
    assert saved.status_code == 303, said(saved)
    assert saved.headers["location"] == f"{HOME}?saved={form.sent['key']}"
    assert reports(hers, HISTORY) == ["done"]
    assert hand_ins(hers, HISTORY) == []
    after = tables(hers)
    assert after["check_in_records"] == before["check_in_records"]
    assert len(before["check_in_records"]) == 1
    assert [row for row in after["check_in_saves"] if day.isoformat() in row] != []
    assert on_her_week(hers) is pending


def test_a_card_left_as_it_was_and_saved_the_next_day_is_drawn_again_and_then_says_nothing(
    hers: TestClient,
) -> None:
    first = card(hers, HISTORY)
    at_time(hers, *LATER["the next day"])
    before = tables(hers)
    late = press(hers, first, "Save")
    form = a_card_drawn_for(TUESDAY, late, first)
    assert her_tick(form) == (None, None)
    again = press(hers, form, "Save")
    assert again.status_code == 422
    assert NOTHING_YET in said(again)
    assert tables(hers) == before


@pytest.mark.parametrize(
    ("how", "title", "box"),
    [
        ("work", HISTORY.title, "Blossom now has: Not yet Your answer: Done"),
        (
            "turn-in",
            HISTORY.title,
            "Blossom now has: No update yet, Not sure Your answer: Done, Not sure",
        ),
        ("title", "Iron age timeline", WORDS_CHANGED),
        ("date", HISTORY.title, WORDS_CHANGED),
    ],
)
def test_an_answer_on_a_card_whose_row_moved_overnight_is_said_before_any_save(
    hers: TestClient, how: str, title: str, box: str
) -> None:
    first = card(hers, HISTORY)
    moved(hers, how)
    at_time(hers, *LATER["the next day"])
    before = tables(hers)
    late = press(hers, first, "Save", tick=("f",))
    form = a_card_drawn_for(TUESDAY, late, first)
    assert CHANGED_HERE in said(late)
    assert box in said(late)
    assert title in said(late)
    assert her_tick(form) == ("1", "done")
    assert tables(hers) == before
    saved = press(hers, form, "Save")
    assert saved.status_code == 303, said(saved)
    assert reports(hers, HISTORY)[-1] == "done"
    assert tables(hers)["check_in_records"] == before["check_in_records"]


def test_a_row_that_moved_overnight_under_a_card_she_left_alone_says_nothing_of_it(
    hers: TestClient,
) -> None:
    first = card(hers, HISTORY)
    moved(hers, "work")
    at_time(hers, *LATER["the next day"])
    before = tables(hers)
    late = press(hers, first, "Save")
    form = a_card_drawn_for(TUESDAY, late, first)
    assert CHANGED_HERE not in said(late)
    assert her_tick(form) == (None, None)
    assert "Saved: Not yet" in said(late)
    assert tables(hers) == before


@pytest.mark.parametrize("how", ["unreadable", "gone"])
def test_a_card_whose_homework_cannot_be_drawn_the_next_day_writes_nothing(
    hers: TestClient, how: str
) -> None:
    first = card(hers, HISTORY)
    moved(hers, how)
    at_time(hers, *LATER["the next day"])
    before = tables(hers)
    if how == "unreadable":
        # Unreadable work is still in Blossom: the card comes back with her answer and
        # says it cannot be read, and Back with an answer asks before leaving.
        late = press(hers, first, "Save", tick=("f",))
        assert late.status_code == 409, late.text
        assert "Blossom can't read this one. A parent can help." in said(late)
        assert "not in Blossom" not in said(late)
        assert sheet(late).sent.get("f") == "1"
        back = press(hers, first, "< Back", tick=("f",))
        assert back.status_code == 200, back.text
        assert LEAVE in said(back)
        assert tables(hers) == before
        return
    for button in ("Save", "< Back"):
        late = press(hers, first, button, tick=("f",))
        assert (late.status_code, late.headers.get("location")) == (
            303,
            f"{HOME}?gone=1",
        ), (button, late.text)
    told = hers.get(f"{HOME}?gone=1", headers=PAGE)
    assert "This can't be saved. That homework is not in Blossom." in said(told)
    assert tables(hers) == before


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("button", ["< Back", "Undo my changes", "Clear turn-in answer"])
def test_each_press_of_a_card_of_an_earlier_day_that_only_draws_writes_nothing(
    hers: TestClient, button: str, answered: bool
) -> None:
    first = card(hers, HISTORY)
    at_time(hers, *LATER["the next day"])
    before = tables(hers)
    late = press(hers, first, button, tick=("f",) if answered else ())
    if button == "< Back" and not answered:
        assert (late.status_code, late.headers.get("location")) == (303, HOME)
    elif button == "< Back":
        assert late.status_code == 200
        assert LEAVE in said(late)
        keep = sheet(late, "Keep editing")
        assert keep.sent.get("f") == "1"
        assert keep.sent["key"] == first.sent["key"]
    else:
        assert late.status_code == 200
        form = sheet(late)
        kept = answered and button == "Clear turn-in answer"
        assert form.sent.get("f") == ("1" if kept else None)
        saved = press(hers, form, "Save")
        if kept:
            assert her_tick(a_card_drawn_for(TUESDAY, saved, first)) == ("1", "done")
        else:
            assert saved.status_code == 409
            assert her_tick(sheet(saved)) == (None, None)
    assert tables(hers) == before


def test_a_card_of_an_earlier_day_kept_by_the_sign_in_is_drawn_for_today_at_its_save(
    hers: TestClient,
) -> None:
    first = card(hers, HISTORY)
    at_time(hers, *LATER["the next day"])
    before = tables(hers)
    hers.cookies.clear()
    gate = press(hers, first, "Save", tick=("f",))
    assert gate.status_code == 401
    (keeps,) = [one for one in forms_of(gate) if "passphrase" in one.names]
    back = hers.post(KEEPS, data={**keeps.sent, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, said(back)
    kept = sheet(back)
    assert kept.sent.get("f") == "1"
    assert tables(hers) == before
    form = a_card_drawn_for(TUESDAY, press(hers, kept, "Save"), first)
    assert her_tick(form) == ("1", "done")
    assert tables(hers) == before
    assert press(hers, form, "Save").status_code == 303
    assert reports(hers, HISTORY) == ["done"]
