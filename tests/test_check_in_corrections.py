# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that a card's Save, its Undo, a stop and a look-up are never a check-in: before
one, after one and on another day, they leave the day's record as it is, byte for byte,
and each save is kept on the day it was stored. Every press is a plain form post built
from the fields the page drew, and whole tables are read back wherever nothing may be
written."""

from collections.abc import Iterator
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
    one_word,
    signed_in,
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
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
BEFORE_MIDNIGHT = datetime(2026, 12, 15, 4, 58, tzinfo=UTC)
"""11:58 PM of that Monday in the fixtures' zone."""
AFTER_MIDNIGHT = datetime(2026, 12, 15, 5, 2, tzinfo=UTC)
"""12:02 AM of the Tuesday in the fixtures' zone."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
SAVE = f"{HOME}/save"
UNDO = f"{HOME}/undo"
FINISH = f"{HOME}/finish"
LOOK_UP = f"{HOME}/outcome"
STOP = f"{HOME}/stop-save"
DRAWS = f"{HOME}/page"
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a press of the check-in may write."""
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
HISTORY = work("timeline", "Bronze age timeline", "History", date(2026, 12, 16))


class _Forms(HTMLParser):
    """Reads what each form of a page would send as it stands."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, str]] = []
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append({})
            self._inside = True
        elif tag == "input" and self._inside and "name" in given:
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                self.forms[-1][given["name"]] = given.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False


def form_with(page: Response, name: str) -> dict[str, str]:
    """What the one form of a page that sends a field of this name would send."""
    reader = _Forms()
    reader.feed(page.text)
    found = [one for one in reader.forms if name in one]
    assert len(found) == 1, (name, [sorted(one) for one in reader.forms])
    return found[0]


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy at 4:03 PM of the Monday with her signed in and exactly two made-up
    assignments with no update: Math, due today, and History, due on the Wednesday."""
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
        records._connection.execute("DELETE FROM assignments")
        records._connection.commit()
        records.upsert_assignments([MATH, HISTORY])
        at_time(client, MONDAY, AT_403)
        yield client


def at_time(client: TestClient, day: date, moment: datetime) -> None:
    """Move both of a running copy's clocks: the household day and the time."""
    with_clock(client, SetClock(day, moment))
    with_real_clock(client, SetClock(day, moment))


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


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def card(client: TestClient, item: Assignment = HISTORY, **answers: str) -> dict[str, str]:
    """What one homework's card would send with these answers, without a press."""
    page = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return {**form_with(page, "seen"), **answers}


def saved(client: TestClient, form: dict[str, str]) -> str:
    """Press Save on a card's form, which is stored: its line's address."""
    answer = client.post(SAVE, data={**form, "go": "save"}, headers=PAGE)
    assert answer.status_code == 303, answer.text
    assert answer.headers["location"] == f"{HOME}?saved={form['key']}"
    return answer.headers["location"]


def undo(client: TestClient, form: dict[str, str]) -> Response:
    """Press the Undo of the list's line of a card's save."""
    sent = {"key": form["key"], "assignment": form["assignment"]}
    return client.post(UNDO, data=sent, headers=PAGE)


def check_in(client: TestClient) -> tuple[object, ...]:
    """Check her in by the list's own button: the day's record as it was written."""
    listed = form_with(client.get(HOME, headers=PAGE), "rows")
    assert client.post(FINISH, data=listed, headers=PAGE).status_code == 303
    (record,) = tables(client)["check_in_records"]
    return record


def on_her_week(client: TestClient) -> bool:
    """Whether her week shows the card of a pending check-in."""
    return CARD_ON_HER_WEEK in words(client.get(WEEK, headers=PAGE).text)


def test_every_press_of_a_card_after_a_check_in_leaves_its_record_byte_for_byte(
    hers: TestClient,
) -> None:
    record = check_in(hers)
    first = card(hers, f="1")
    saved(hers, first)
    second = card(hers, MATH, f="1", q="turned_in")
    saved(hers, second)
    assert undo(hers, first).status_code == 303
    third = card(hers, n="1")
    for address, go in ((LOOK_UP, "check"), (STOP, "stop"), (DRAWS, "back"), (SAVE, "save")):
        assert hers.post(address, data={**third, "go": go}, headers=PAGE).status_code != 500
    again = card(hers, f="1")
    saved(hers, again)
    kept = tables(hers)
    assert kept["check_in_records"] == [record]
    assert len(kept["check_in_saved_rows"]) == 3
    assert reports(hers, MATH) == ["done"]
    assert "You&#39;re checked in" in hers.get(HOME, headers=PAGE).text


def test_a_card_opened_by_its_address_checks_nobody_in_before_or_after(
    hers: TestClient,
) -> None:
    assert on_her_week(hers)
    saved(hers, card(hers, f="1"))
    assert tables(hers)["check_in_records"] == []
    assert on_her_week(hers)
    record = check_in(hers)
    assert not on_her_week(hers)
    form = card(hers, MATH, f="1")
    saved(hers, form)
    assert undo(hers, form).status_code == 303
    assert tables(hers)["check_in_records"] == [record]
    assert not on_her_week(hers)


def test_saving_every_row_of_the_list_checks_nobody_in_until_the_lists_button_is_pressed(
    hers: TestClient,
) -> None:
    for item in (MATH, HISTORY):
        saved(hers, card(hers, item, f="1", q="turned_in"))
    assert tables(hers)["check_in_records"] == []
    assert on_her_week(hers)
    listed = hers.get(HOME, headers=PAGE)
    assert one_word("Finish check-in") in listed.text
    assert "You&#39;re checked in" not in listed.text
    check_in(hers)
    assert not on_her_week(hers)


def test_saves_either_side_of_midnight_are_each_kept_on_their_own_day(
    hers: TestClient,
) -> None:
    record = check_in(hers)
    at_time(hers, MONDAY, BEFORE_MIDNIGHT)
    late = card(hers, f="1")
    saved(hers, late)
    at_time(hers, TUESDAY, AFTER_MIDNIGHT)
    early = card(hers, MATH, f="1")
    saved(hers, early)
    kept = tables(hers)
    days = {str(row[0]): str(row[2]) for row in kept["check_in_saves"]}
    assert days == {late["key"]: MONDAY.isoformat(), early["key"]: TUESDAY.isoformat()}
    assert kept["check_in_records"] == [record]
    assert record[0] == MONDAY.isoformat()


def test_a_form_sent_again_the_next_day_is_answered_the_line_of_its_save(
    hers: TestClient,
) -> None:
    form = card(hers, f="1", q="turned_in")
    place = saved(hers, form)
    at_time(hers, TUESDAY, datetime(2026, 12, 15, 21, 3, tzinfo=UTC))
    after = tables(hers)
    again = hers.post(SAVE, data={**form, "go": "save"}, headers=PAGE)
    assert (again.status_code, again.headers["location"]) == (303, place)
    assert tables(hers) == after
    assert reports(hers, HISTORY) == ["done"]
