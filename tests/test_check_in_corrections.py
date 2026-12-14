# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what makes a check-in and what is only a correction, for what a receipt says,
and for a form sent again after its sitting saved. Every press is a plain form post built
from the fields the page drew, and whole tables are read back wherever nothing may be
written."""

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import reminder_decision
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in_saves import CheckInSaves, Receipt, new_key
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
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
AT_530 = datetime(2026, 12, 14, 22, 30, tzinfo=UTC)
"""5:30 PM of that Monday."""
AT_2359 = datetime(2026, 12, 15, 4, 59, tzinfo=UTC)
"""A minute before Monday ends in the fixtures' zone."""
AT_0001 = datetime(2026, 12, 15, 5, 1, tzinfo=UTC)
"""A minute after Tuesday starts in the fixtures' zone."""
TUESDAY_403 = datetime(2026, 12, 15, 21, 3, tzinfo=UTC)
TUESDAY_530 = datetime(2026, 12, 15, 22, 30, tzinfo=UTC)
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
CHANGED = "Your list just changed"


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


def sheet(page: Response | str, button: str) -> Sheet:
    """The form of a page that holds the button read as ``button``."""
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
    choose: dict[str, str] | None = None,
    change: dict[str, str | None] | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked and these answers chosen, each of which must be a
    control the page drew. ``change`` replaces or drops a field as no page would."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    data.update(choose or {})
    if name:
        data[name] = value
    for one, other in (change or {}).items():
        data.pop(one, None)
        if other is not None:
            data[one] = other
    return client.post(formaction or form.action, data=data, headers=PAGE)


def device(app: object, *, running: bool = True) -> TestClient:
    """One more device on a trial copy, with her signed in when the copy is running."""
    client = TestClient(
        app,  # type: ignore[arg-type]
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    if running:
        signed_in(client, HERS)
    return client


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
    with device(create_app(settings), running=False) as client:
        signed_in(client, HERS)
        store_of(client).upsert_assignments(list(items))
        with_real_clock(client, SetClock(MONDAY, AT_403))
        yield client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy with four made-up assignments: Math at Not yet, History and Spelling
    with no update, Science Done and still to turn in."""
    for client in trial_copy(MATH, HISTORY, SPELLING, SCIENCE):
        records = store_of(client)
        before = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
        friday = date(2026, 12, 11)
        records.report_status(
            MATH.assignment_id, "not_yet", None, expected_head=None, now=before, today=friday
        )
        records.report_status(
            SCIENCE.assignment_id, "done", None, expected_head=None, now=before, today=friday
        )
        records.record_hand_in(
            SCIENCE.assignment_id,
            "needs_hand_in",
            None,
            None,
            expected_head=None,
            now=before,
            today=friday,
        )
        yield client


@pytest.fixture
def one_row() -> Iterator[TestClient]:
    """A trial copy whose list is one row, Spelling with no update: every other row of the
    sample week is reported Done with nothing to turn in, which takes it off the list."""
    for client in trial_copy(SPELLING):
        records = store_of(client)
        before = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
        friday = date(2026, 12, 11)
        for row in routes.evaluate(state_of(client), MONDAY).check_in.rows:
            name = row.assignment_id
            if name == SPELLING.assignment_id:
                continue
            records.report_status(name, "done", None, expected_head=None, now=before, today=friday)
            records.record_hand_in(
                name, "not_required", None, None, expected_head=None, now=before, today=friday
            )
        listed = routes.evaluate(state_of(client), MONDAY).check_in.rows
        assert [row.assignment_id for row in listed] == [SPELLING.assignment_id]
        yield client


def at_time(client: TestClient, day: date, moment: datetime) -> None:
    """Move both of a running copy's clocks: the household day and the time."""
    with_clock(client, SetClock(day, moment))
    with_real_clock(client, SetClock(day, moment))


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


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


def standing(client: TestClient) -> tuple[object, ...]:
    """What the day says of her check-in: whether her week shows the card and a check-in
    time, the status answer's part of it, and the reminder decision for an enrolled device
    on a day not reminded."""
    state = state_of(client)
    found = routes.evaluate(state, state.clock.today())
    week = client.get(WEEK, headers=PAGE).text
    status = client.get(f"{HOME}/status").json()
    return (
        "Time for your check-in" in words(week),
        "Checked in at" in words(week),
        {name: status[name] for name in ("pending", "checked_in", "block", "badge")},
        reminder_decision(
            found.check_in, enrolled=True, reminded=False, checked_in=found.checked_in
        ),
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


def save_form(client: TestClient, page: Response) -> Sheet:
    """The form with Save that a press led to, through "Resume changes" when the press
    drew the opening question with her drafts."""
    if "Resume changes" in page.text:
        page = press(client, sheet(page, "Resume changes"), "Resume changes")
    return sheet(page, "Save")


def card(client: TestClient, item: Assignment, query: str = "") -> Sheet:
    """The card of one assignment, opened by its address."""
    drawn = client.get(f"{HOME}/homework/{item.assignment_id}{query}", headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def linked_card(client: TestClient, result: str, item: Assignment, also: str = "") -> Sheet:
    """A card opened as she opens it: by a link of a result, the row's own or, with
    ``also``, one of its turn-in options."""
    page = client.get(result, headers=PAGE).text
    found = re.search(
        rf'href="({HOME}/homework/{item.assignment_id}\?saved=[^"]*{also})"',
        page,
    )
    assert found is not None, (item.title, also)
    drawn = client.get(unescape(found[1]), headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def receipt_of(client: TestClient, answer: Response) -> Receipt:
    """The receipt of the save a 303 leads to."""
    assert answer.status_code == 303, answer.text
    kept = saves(client).receipt(answer.headers["location"].partition("key=")[2])
    assert kept is not None
    return kept


def saved_done(client: TestClient, *items: Assignment) -> Response:
    """A Save through today's list that says each of these is finished."""
    update = update_page(client, *items)
    answer = press(client, update, "Save", tick=tuple(f"f.{update.at(item)}" for item in items))
    assert answer.status_code == 303, answer.text
    return answer


def row_said(client: TestClient, result: str, item: Assignment) -> str:
    """What a result says in the saved row of one assignment, or nothing when it has none."""
    page = client.get(result, headers=PAGE)
    assert page.status_code == 200, page.headers.get("location")
    for piece in page.text.split('<li class="check-in-row saved-row">')[1:]:
        said = words(piece.partition("</li>")[0])
        said = said.replace(" \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK}", "")
        if said.startswith(item.title):
            return said
    return ""


def title_said(client: TestClient, result: str) -> str:
    """The title of a result and the time under it."""
    page = client.get(result, headers=PAGE).text
    return words(page[page.index('<div class="result">') :].partition("</div>")[0])


# ------------------------------------------------- what makes a check-in, and what does not


def test_a_correction_on_a_later_day_is_kept_and_checks_nobody_in(hers: TestClient) -> None:
    monday = saved_done(hers, HISTORY).headers["location"]
    at_time(hers, TUESDAY, TUESDAY_403)
    before = standing(hers)
    assert before[:2] == (True, False)
    form = linked_card(hers, monday, HISTORY)
    corrected = press(hers, form, "Save", choose={f"q.{form.at(HISTORY)}": "needs_hand_in"})
    assert receipt_of(hers, corrected).how == "correction"
    assert hand_ins(hers, HISTORY) == ["needs_hand_in"]
    assert saves(hers).record(TUESDAY) is None
    assert standing(hers) == before
    assert title_said(hers, corrected.headers["location"]) == "Saved"
    assert saves(hers).version(TUESDAY) == 1
    at_time(hers, TUESDAY, TUESDAY_530)
    opening = sheet(hers.get(HOME, headers=PAGE), "All good!")
    assert press(hers, opening, "All good!").status_code == 303
    record = saves(hers).record(TUESDAY)
    assert record is not None
    assert (record.checked_in_at, record.how) == (TUESDAY_530, "all_good")
    assert standing(hers)[:2] == (False, True)


def test_corrections_after_a_check_in_leave_its_record_byte_for_byte(hers: TestClient) -> None:
    saved_done(hers, HISTORY, SPELLING, MATH)
    record = tables(hers)["check_in_records"]
    assert len(record) == 1
    at_time(hers, MONDAY, AT_530)
    for item, link, answer in (
        (HISTORY, "", "turned_in"),
        (SPELLING, '[^"]*turn_in=add', "needs_hand_in"),
        (MATH, '[^"]*turn_in=update', "not_required"),
    ):
        form = linked_card(hers, HOME, item, link)
        if "add" in link:
            assert form.sent[f"q.{form.at(item)}"] == "needs_hand_in"
        corrected = press(hers, form, "Save", choose={f"q.{form.at(item)}": answer})
        assert receipt_of(hers, corrected).how == "correction", item.title
        assert hand_ins(hers, item) == [answer]
        assert tables(hers)["check_in_records"] == record
        assert title_said(hers, corrected.headers["location"]) == "You're checked in 4:03 PM"


def test_a_card_opened_by_its_address_checks_nobody_in_before_or_after(hers: TestClient) -> None:
    before = standing(hers)
    form = card(hers, MATH)
    corrected = press(hers, form, "Save", tick=(f"f.{form.at(MATH)}",))
    assert receipt_of(hers, corrected).how == "correction"
    assert reports(hers, MATH) == ["not_yet", "done"]
    assert tables(hers)["check_in_records"] == []
    assert standing(hers) == before
    opening = sheet(hers.get(HOME, headers=PAGE), "All good!")
    assert press(hers, opening, "All good!").status_code == 303
    record = tables(hers)["check_in_records"]
    at_time(hers, MONDAY, AT_530)
    form = card(hers, MATH, "?turn_in=update")
    corrected = press(hers, form, "Save", choose={f"q.{form.at(MATH)}": "turned_in"})
    assert receipt_of(hers, corrected).how == "correction"
    assert tables(hers)["check_in_records"] == record


def test_correcting_the_only_row_checks_nobody_in_and_only_leaving_the_list_ends_the_card(
    one_row: TestClient,
) -> None:
    before = standing(one_row)
    assert before[0] is True
    form = card(one_row, SPELLING)
    assert press(one_row, form, "Save", tick=(f"n.{form.at(SPELLING)}",)).status_code == 303
    assert reports(one_row, SPELLING) == ["not_yet"]
    assert tables(one_row)["check_in_records"] == []
    assert standing(one_row) == before
    form = card(one_row, SPELLING)
    assert press(one_row, form, "Save", tick=(f"f.{form.at(SPELLING)}",)).status_code == 303
    assert tables(one_row)["check_in_records"] == []
    assert standing(one_row)[:3] == before[:3]
    form = card(one_row, SPELLING, "?turn_in=update")
    answer = {f"q.{form.at(SPELLING)}": "not_required"}
    assert press(one_row, form, "Save", choose=answer).status_code == 303
    assert tables(one_row)["check_in_records"] == []
    assert standing(one_row)[:2] == (False, False)


def test_a_save_with_no_word_for_where_it_came_from_is_a_correction(hers: TestClient) -> None:
    for item, came_from in ((HISTORY, None), (SPELLING, "week"), (MATH, "picker")):
        update = update_page(hers, item)
        at = update.at(item)
        assert update.sent["from"] == "update"
        saved = press(hers, update, "Save", tick=(f"f.{at}",), change={"from": came_from})
        assert receipt_of(hers, saved).how == "correction", came_from
        assert tables(hers)["check_in_records"] == []


def test_a_card_stays_a_correction_through_every_page_its_form_passes(hers: TestClient) -> None:
    form = card(hers, HISTORY)
    at = form.at(HISTORY)
    ticked = (f"f.{at}",)
    turn_in_elsewhere(hers, SPELLING, "unknown")
    changed = press(hers, form, "Save", tick=ticked)
    assert changed.status_code == 409
    assert CHANGED in words(changed.text)
    again = sheet(changed, "Look at the list again")
    assert again.sent["from"] == "card"
    question = sheet(press(hers, again, "Look at the list again"), "Resume changes")
    assert question.sent["from"] == "card"
    resumed = sheet(press(hers, question, "Resume changes"), "Save")
    assert (resumed.sent["from"], resumed.sent[f"f.{at}"]) == ("card", "1")
    assert "Skip: Bronze age timeline" not in resumed.buttons
    leaving = press(hers, resumed, "< Back")
    assert "Leave without saving?" in words(leaving.text)
    keep = sheet(leaving, "Keep editing")
    assert keep.sent["from"] == "card"
    kept = sheet(press(hers, keep, "Keep editing"), "Save")
    assert (kept.sent["from"], kept.sent[f"f.{at}"]) == ("card", "1")
    untouched = press(hers, card(hers, HISTORY), "Save")
    assert untouched.status_code == 422
    assert sheet(untouched, "Save").sent["from"] == "card"
    stop = hers.post(f"{HOME}/stop-save", data={"key": kept.sent["key"]}, headers=PAGE)
    assert stop.status_code == 303
    stopped = press(hers, kept, "Save")
    assert stopped.status_code == 409
    assert "Stopped. Nothing changed. Your answers are still here." in words(stopped.text)
    fresh = sheet(stopped, "Save")
    assert (fresh.sent["from"], fresh.sent[f"f.{at}"]) == ("card", "1")
    before = tables(hers)
    hers.cookies.clear()
    asked = press(hers, fresh, "Save")
    assert asked.status_code == 401
    reader = _Forms()
    reader.feed(asked.text)
    (fields,) = [one.sent for one in reader.forms.values() if "passphrase" in one.sent]
    assert (fields["from"], fields["sitting"]) == ("card", form.sent["sitting"])
    back = hers.post(KEEPS, data={**fields, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    redrawn = sheet(back, "Save")
    assert (redrawn.sent["from"], redrawn.sent[f"f.{at}"]) == ("card", "1")
    assert redrawn.sent["sitting"] == form.sent["sitting"]
    assert tables(hers) == before
    saved = press(hers, redrawn, "Save")
    assert receipt_of(hers, saved).how == "correction"
    assert reports(hers, HISTORY) == ["done"]
    assert tables(hers)["check_in_records"] == []


def test_a_card_opened_one_day_and_saved_the_next_writes_nothing(hers: TestClient) -> None:
    form = card(hers, HISTORY)
    before = tables(hers)
    at_time(hers, TUESDAY, TUESDAY_403)
    late = press(hers, form, "Save", tick=(f"f.{form.at(HISTORY)}",))
    assert late.status_code == 409
    assert "That page was for Monday." not in words(late.text)
    assert 'data-kind="update"' in late.text
    again = sheet(late, "Save")
    assert (again.sent["day"], again.sent["from"]) == (TUESDAY.isoformat(), "card")
    assert tables(hers) == before


def test_corrections_either_side_of_midnight_are_each_kept_on_their_own_day(
    hers: TestClient,
) -> None:
    at_time(hers, MONDAY, AT_2359)
    form = card(hers, HISTORY)
    first = press(hers, form, "Save", tick=(f"f.{form.at(HISTORY)}",))
    at_time(hers, TUESDAY, AT_0001)
    form = card(hers, HISTORY, "?turn_in=update")
    second = press(hers, form, "Save", choose={f"q.{form.at(HISTORY)}": "turned_in"})
    kept = [receipt_of(hers, one) for one in (first, second)]
    assert [(one.day, one.at, one.how) for one in kept] == [
        (MONDAY, AT_2359, "correction"),
        (TUESDAY, AT_0001, "correction"),
    ]
    assert tables(hers)["check_in_records"] == []
    assert (saves(hers).version(MONDAY), saves(hers).version(TUESDAY)) == (1, 1)


@pytest.mark.parametrize("same_row", [False, True])
def test_a_correction_on_another_device_stops_a_review_and_the_check_in_is_made_once(
    hers: TestClient, *, same_row: bool
) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    other = device(hers.app)
    elsewhere = HISTORY if same_row else MATH
    form = card(other, elsewhere)
    assert form.sent["sitting"] != update.sent["sitting"]
    corrected = press(other, form, "Save", choose={f"m.{form.at(elsewhere)}": "needs_hand_in"})
    assert receipt_of(hers, corrected).how == "correction"
    assert tables(hers)["check_in_records"] == []
    before = tables(hers)
    late = press(hers, update, "Save", tick=(f"f.{at}",))
    assert late.status_code == 409
    assert CHANGED in words(late.text)
    assert tables(hers) == before
    button = "Keep mine: Bronze age timeline" if same_row else "Look at the list again"
    fresh = save_form(hers, press(hers, sheet(late, button), button))
    assert fresh.sent["from"] == "update"
    at_time(hers, MONDAY, AT_530)
    saved = press(hers, fresh, "Save")
    assert receipt_of(hers, saved).how == "save"
    assert reports(hers, HISTORY) == ["done"]
    (record,) = tables(hers)["check_in_records"]
    assert record == (MONDAY.isoformat(), AT_530.isoformat(), "save")


@pytest.mark.parametrize("way", ["picker", "again", "resume", "refused"])
def test_a_save_through_todays_list_makes_the_check_in_by_every_way(
    hers: TestClient, way: str
) -> None:
    update = update_page(hers, HISTORY)
    ticked: tuple[str, ...] = (f"f.{update.at(HISTORY)}",)
    if way == "again":
        turn_in_elsewhere(hers, SPELLING, "unknown")
        changed = press(hers, update, "Save", tick=ticked)
        assert changed.status_code == 409
        again = sheet(changed, "Look at the list again")
        question = sheet(press(hers, again, "Look at the list again"), "Resume changes")
        update, ticked = sheet(press(hers, question, "Resume changes"), "Save"), ()
    elif way == "resume":
        picker = sheet(press(hers, update, "< Back", tick=ticked), "Next")
        question = sheet(press(hers, picker, "< Back"), "Resume changes")
        update, ticked = sheet(press(hers, question, "Resume changes"), "Save"), ()
    elif way == "refused":
        refused = press(hers, update, "Save")
        assert refused.status_code == 422
        update = sheet(refused, "Save")
    assert update.sent["from"] == "update"
    saved = press(hers, update, "Save", tick=ticked)
    assert receipt_of(hers, saved).how == "save"
    assert tables(hers)["check_in_records"] == [(MONDAY.isoformat(), AT_403.isoformat(), "save")]
    assert title_said(hers, saved.headers["location"]) == "You're checked in 4:03 PM"


# ------------------------------------------------------------------- what a receipt says


def test_an_earlier_keys_result_shows_its_own_save_and_the_newest_keys_shows_the_day(
    hers: TestClient,
) -> None:
    zeroth = saved_done(hers, SPELLING).headers["location"]
    first = saved_done(hers, HISTORY).headers["location"]
    at_time(hers, MONDAY, AT_530)
    form = linked_card(hers, HOME, HISTORY)
    corrected = press(hers, form, "Save", choose={f"q.{form.at(HISTORY)}": "turned_in"})
    second = corrected.headers["location"]
    then, _, since = row_said(hers, first, HISTORY).partition(" Blossom now has ")
    assert then.endswith(" Done")
    assert since.startswith("Done Turned in")
    assert row_said(hers, first, SPELLING) == ""
    assert row_said(hers, zeroth, HISTORY) == ""
    newest = row_said(hers, second, HISTORY)
    assert newest.endswith(" Done Turned in")
    assert "Blossom now has" not in newest
    assert row_said(hers, second, SPELLING) != ""
    for result in (zeroth, first, second):
        assert title_said(hers, result) == "You're checked in 4:03 PM"
    kept = tables(hers)["check_in_saved_rows"]
    assert [row[-2:] for row in kept] == [("done", None), ("done", None), ("done", "turned_in")]


def test_a_receipt_says_what_its_save_left_after_an_undo(hers: TestClient) -> None:
    first = saved_done(hers, HISTORY).headers["location"]
    form = linked_card(hers, HOME, HISTORY)
    corrected = press(hers, form, "Save", choose={f"q.{form.at(HISTORY)}": "turned_in"})
    second = corrected.headers["location"]
    page = hers.get(
        f"{HOME}/homework/{HISTORY.assignment_id}?saved={second.partition('key=')[2]}",
        headers=PAGE,
    )
    button = "Undo: Bronze age timeline"
    assert press(hers, sheet(page, button), button).status_code == 303
    assert hand_ins(hers, HISTORY) == ["turned_in", None]
    then, _, since = row_said(hers, second, HISTORY).partition(" Blossom now has ")
    assert then.endswith(" Done Turned in")
    assert since.startswith("Done")
    assert not since.startswith("Done Turned in")
    earlier = row_said(hers, first, HISTORY)
    assert earlier != ""
    assert "Blossom now has" not in earlier


def test_the_newest_keys_result_says_apart_what_changed_outside_the_check_in(
    hers: TestClient,
) -> None:
    result = saved_done(hers, HISTORY).headers["location"]
    turn_in_elsewhere(hers, HISTORY, "turned_in")
    for address in (result, HOME):
        then, _, since = row_said(hers, address, HISTORY).partition(" Blossom now has ")
        assert then.endswith(" Done"), address
        assert since.startswith("Done Turned in"), address


def test_receipts_of_another_day_say_which_were_check_ins_with_their_day_and_time(
    hers: TestClient,
) -> None:
    monday = saved_done(hers, HISTORY).headers["location"]
    at_time(hers, TUESDAY, TUESDAY_403)
    form = linked_card(hers, monday, HISTORY)
    corrected = press(hers, form, "Save", choose={f"q.{form.at(HISTORY)}": "turned_in"})
    tuesday = corrected.headers["location"]
    assert title_said(hers, monday) == "Monday's check-in saved Monday, December 14, 4:03 PM"
    then, _, since = row_said(hers, monday, HISTORY).partition(" Blossom now has ")
    assert then.endswith(" Done")
    assert since.startswith("Done Turned in")
    assert title_said(hers, tuesday) == "Saved"
    assert row_said(hers, tuesday, HISTORY).endswith(" Done Turned in")
    at_time(hers, WEDNESDAY, datetime(2026, 12, 16, 21, 3, tzinfo=UTC))
    assert title_said(hers, tuesday) == "Saved Tuesday, December 15, 4:03 PM"
    assert title_said(hers, monday) == "Monday's check-in saved Monday, December 14, 4:03 PM"


# --------------------------------------------------------- one sitting, and a form sent again


def test_a_sitting_starts_with_a_page_drawn_from_an_address_and_is_kept_with_the_key(
    hers: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    opening = sheet(hers.get(HOME, headers=PAGE), "Make changes")
    sitting = opening.sent["sitting"]
    assert sitting == opening.sent["key"]
    picker = sheet(press(hers, opening, "Make changes"), "Next")
    update = sheet(press(hers, picker, "Next", tick=(f"p.{picker.at(HISTORY)}",)), "Save")
    refused = sheet(press(hers, update, "Save"), "Save")
    keys = {opening.sent["key"]}
    for form in (picker, update, refused):
        assert form.sent["sitting"] == sitting
        keys.add(form.sent["key"])
    assert len(keys) == 4
    saved = press(hers, refused, "Save", tick=(f"f.{refused.at(HISTORY)}",))
    assert saved.status_code == 303
    assert sitting not in saved.headers["location"]
    (kept,) = tables(hers)["check_in_saves"]
    assert (kept[0], kept[-1]) == (refused.sent["key"], sitting)
    result = sheet(hers.get(saved.headers["location"], headers=PAGE), "Make changes")
    assert result.sent["sitting"] == result.sent["key"]
    assert result.sent["sitting"] != sitting
    opened = card(hers, MATH)
    assert opened.sent["sitting"] == opened.sent["key"]
    again = sheet(hers.get(HOME, headers=PAGE), "Make changes")
    assert again.sent["sitting"] not in (sitting, result.sent["sitting"])
    assert sitting not in caplog.text


def test_a_sitting_that_is_missing_or_malformed_never_refuses_a_write(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    ticked = (f"f.{update.at(HISTORY)}",)
    saved = press(hers, update, "Save", tick=ticked, change={"sitting": "not-a-key"})
    assert receipt_of(hers, saved).how == "save"
    opening = sheet(hers.get(HOME, headers=PAGE), "Make changes")
    picker = sheet(press(hers, opening, "Make changes", change={"sitting": None}), "Next")
    assert picker.sent["sitting"] == picker.sent["key"]
    at_time(hers, TUESDAY, TUESDAY_403)
    opening = sheet(hers.get(HOME, headers=PAGE), "All good!")
    assert press(hers, opening, "All good!", change={"sitting": None}).status_code == 303
    assert [row[-1] for row in tables(hers)["check_in_saves"]] == [None, None]
    assert len(tables(hers)["check_in_records"]) == 2


def sitting_that_saved(client: TestClient) -> tuple[dict[str, tuple[Sheet, str]], str]:
    """One sitting from the opening question to its Save of History as finished: each form
    it passed with the button that sends it on, and the address of the save's result."""
    opening = sheet(client.get(HOME, headers=PAGE), "Make changes")
    picker = sheet(press(client, opening, "Make changes"), "Next")
    picker.sent[f"p.{picker.at(HISTORY)}"] = "1"
    update = sheet(press(client, picker, "Next"), "Save")
    refused = sheet(press(client, update, "Save"), "Save")
    ticked = f"f.{refused.at(HISTORY)}"
    update.sent[ticked] = "1"
    refused.sent[ticked] = "1"
    saved = press(client, refused, "Save")
    assert saved.status_code == 303, saved.text
    forms = {
        "the opening form": (opening, "Make changes"),
        "the opening form's All good!": (opening, "All good!"),
        "the picker form": (picker, "Next"),
        "the update form": (update, "Save"),
        "the update form's Back": (update, "< Back"),
        "the refused Save's form": (refused, "Save"),
    }
    return forms, saved.headers["location"]


def same_receipt(answer: Response, result: str, form: Sheet) -> bool:
    """Whether a 303 leads to the result at ``result``: that address itself for the form
    whose key the receipt is kept under, and for any other form the same receipt with the
    form's own key named beside it as the attempt."""
    key = result.partition("key=")[2]
    own = form.sent["key"]
    expected = result if own == key else f"{HOME}/result?attempt={own}&key={key}"
    return bool(answer.headers["location"] == expected)


def test_a_form_sent_again_after_its_sitting_saved_is_answered_that_saves_result(
    hers: TestClient,
) -> None:
    forms, result = sitting_that_saved(hers)
    before = tables(hers)
    for name, (form, button) in forms.items():
        again = press(hers, form, button)
        assert again.status_code == 303, name
        assert same_receipt(again, result, form), name
    assert tables(hers) == before
    update = forms["the update form"][0]
    more = {f"m.{update.at(HISTORY)}": "turned_in"}
    for button in ("Save", "< Back"):
        said = press(hers, update, button, choose=more)
        assert said.status_code == 409, button
        assert CHANGED in words(said.text), button
    assert tables(hers) == before


def test_a_form_of_another_sitting_or_of_none_gets_the_changed_page(hers: TestClient) -> None:
    other = sheet(hers.get(HOME, headers=PAGE), "Make changes")
    forms, _ = sitting_that_saved(hers)
    before = tables(hers)
    opening = forms["the opening form"][0]
    for name, form, sitting in (
        ("another sitting", other, other.sent["sitting"]),
        ("no sitting", opening, None),
        ("an empty sitting", opening, ""),
        ("a malformed sitting", opening, "not-a-key"),
        ("a sitting too long", opening, "a" * 300),
        ("an unknown sitting", opening, new_key()),
    ):
        for button in ("Make changes", "All good!"):
            said = press(hers, form, button, change={"sitting": sitting})
            assert said.status_code == 409, (name, button)
            assert CHANGED in words(said.text), (name, button)
    assert tables(hers) == before


def test_a_form_sent_again_the_next_day_is_answered_the_receipt_of_its_day(
    hers: TestClient,
) -> None:
    forms, result = sitting_that_saved(hers)
    at_time(hers, TUESDAY, TUESDAY_403)
    before = tables(hers)
    for name, (form, button) in forms.items():
        again = press(hers, form, button)
        if button == "All good!":
            assert again.status_code == 409, name
            assert "That page was for Monday. Today is Tuesday." in words(again.text), name
            continue
        assert again.status_code == 303, name
        assert same_receipt(again, result, form), name
    assert title_said(hers, result) == "Monday's check-in saved Monday, December 14, 4:03 PM"
    update = forms["the update form"][0]
    said = press(hers, update, "Save", choose={f"m.{update.at(HISTORY)}": "turned_in"})
    assert said.status_code == 409
    assert "That page was for Monday. Today is Tuesday." in words(said.text)
    assert tables(hers) == before


def test_a_form_sent_again_after_all_good_is_answered_its_result(hers: TestClient) -> None:
    opening = sheet(hers.get(HOME, headers=PAGE), "Make changes")
    picker = sheet(press(hers, opening, "Make changes"), "Next")
    fresh = sheet(press(hers, picker, "< Back"), "All good!")
    assert fresh.sent["sitting"] == opening.sent["sitting"]
    good = press(hers, fresh, "All good!")
    assert good.status_code == 303
    before = tables(hers)
    for form, button in ((opening, "Make changes"), (opening, "All good!"), (picker, "Next")):
        again = press(hers, form, button)
        assert again.status_code == 303, button
        assert same_receipt(again, good.headers["location"], form), button
    assert tables(hers) == before


def test_a_saved_key_with_other_answers_gets_her_page_and_a_stopped_key_its_sittings_receipt(
    hers: TestClient,
) -> None:
    first = card(hers, HISTORY)
    at = first.at(HISTORY)
    stop = hers.post(f"{HOME}/stop-save", data={"key": first.sent["key"]}, headers=PAGE)
    assert stop.status_code == 303
    stopped = press(hers, first, "Save", tick=(f"f.{at}",))
    assert stopped.status_code == 409
    second = sheet(stopped, "Save")
    spare = sheet(press(hers, second, "< Back"), "Keep editing")
    assert spare.sent["sitting"] == first.sent["sitting"]
    one = press(hers, second, "Save")
    changed = press(hers, spare, "Keep editing", change={f"m.{at}": "turned_in"})
    assert changed.status_code == 409
    mine = "Keep mine: Bronze age timeline"
    two = press(hers, save_form(hers, press(hers, sheet(changed, mine), mine)), "Save")
    assert (one.status_code, two.status_code) == (303, 303)
    assert hand_ins(hers, HISTORY) == ["turned_in"]
    assert one.headers["location"] != two.headers["location"]
    before = tables(hers)
    again = press(hers, second, "Save", choose={f"m.{at}": "not_required"})
    assert again.status_code == 409
    assert CHANGED in words(again.text)
    same = press(hers, second, "Save")
    assert (same.status_code, same.headers["location"]) == (303, one.headers["location"])
    late = press(hers, first, "Save", tick=(f"f.{at}",))
    assert late.status_code == 303
    assert same_receipt(late, two.headers["location"], first)
    at_time(hers, TUESDAY, TUESDAY_403)
    again = press(hers, second, "Save", choose={f"m.{at}": "not_required"})
    assert again.status_code == 409
    assert "Stopped." not in words(again.text)
    assert press(hers, second, "Save").headers["location"] == one.headers["location"]
    late = press(hers, first, "Save", tick=(f"f.{at}",))
    assert same_receipt(late, two.headers["location"], first)
    assert tables(hers) == before
