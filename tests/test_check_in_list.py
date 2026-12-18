# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in's list and the press under it, with scripts off: the list is read
as its page draws it, the press is a plain form post of the fields the page drew, and the
tables are read back after it."""

import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import CardInputs, answers_digest, row_of, row_words
from blossom.noticing import read_everything
from blossom.reconciliation import SourceChannel, SourceRecord
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.check_in_saves import CheckInSaves, SaveWritten, TakenBack
from blossom.stores.drafts import StoreBusy, WriterBusy
from blossom.stores.project_state import Assignment, CouldNotSave
from tests.support import (
    HERS,
    SAME_ORIGIN,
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
FRIDAY = date(2026, 12, 11)
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
TUESDAY = date(2026, 12, 15)
SATURDAY = date(2026, 12, 19)
BEFORE = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
TUESDAY_AT_410 = datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
FINISH = f"{HOME}/finish"
UNDO = f"{HOME}/undo"
CARD = f"{HOME}/homework/"
KEEPS = "/sign-in/check-in"
ADDRESSES = (
    ("GET", HOME),
    ("POST", FINISH),
    ("GET", f"{HOME}/status"),
    ("POST", f"{HOME}/remind"),
    ("POST", f"{HOME}/test"),
    ("POST", f"{HOME}/stop"),
    ("GET", f"{HOME}/script.js"),
    ("GET", f"{HOME}/style.css"),
    ("POST", KEEPS),
)
"""Every address the list, its press, the reminders and the sign-in keeping answer at."""
QUESTION = "Does this list look right?"
CHECKED_IN = "You're checked in"
LIST_CHANGED = "Your list just changed"
NOTHING_TODAY = "Nothing on your list today"
NOT_POSSIBLE = "Check-in not possible"
NOT_SURE = "Not sure that saved"
DONE_AND_IN = CardInputs(
    drawn=True, finished=True, not_finished=False, quick="turned_in", more=None
)
"""A card that says Done and Turned in."""
KEY = "k" * 43
"""A well-formed save key."""
OTHER_KEY = "m" * 43
CHEVRON = chr(0x203A)
"""The mark at the end of a row that opens its card."""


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


MATH = work("fractions", "Fractions practice sheet", "Math", TODAY)
HISTORY = work("timeline", "Bronze age timeline", "History", TUESDAY)
CANAL = work("map", "Map of the canal", "History", TUESDAY)
SPELLING = work("spelling-b", "Spelling list", "English", date(2026, 12, 18))
SPELLING_TWIN = work("spelling-a", "Spelling list", "English", date(2026, 12, 18))
ART = work("sketch", "Color wheel sketch", "Art", None)
OLD = work("plants", "Plant growth notes", "Science", FRIDAY)
"""Overdue, Done and still to turn in, so the second rule lists it."""


def trial_settings() -> Settings:
    """A trial copy's settings on the pinned Monday."""
    return fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )


@contextmanager
def running(*items: Assignment) -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and exactly these
    made-up assignments. The overdue one stands at Done and still to turn in."""
    client = TestClient(
        create_app(trial_settings()),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    with client:
        signed_in(client, HERS)
        records = store_of(client)
        records._connection.execute("DELETE FROM assignments")
        records._connection.commit()
        records.upsert_assignments(list(items))
        if OLD in items:
            name = OLD.assignment_id
            records.report_status(name, "done", None, expected_head=None, now=BEFORE, today=FRIDAY)
            records.record_hand_in(
                name, "needs_hand_in", None, None, expected_head=None, now=BEFORE, today=FRIDAY
            )
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy with Math due today and History due tomorrow, neither updated."""
    with running(MATH, HISTORY) as client:
        yield client


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


def on_tuesday(client: TestClient) -> None:
    """Turn the household's day over to the Tuesday, at 4:10 PM."""
    with_clock(client, SetClock(TUESDAY, TUESDAY_AT_410))
    with_real_clock(client, SetClock(TUESDAY, TUESDAY_AT_410))


def the_page(page: Response | str) -> str:
    """The check-in's own part of a page: what its root holds, up to the page's script."""
    text = page if isinstance(page, str) else page.text
    start = text.index(">", text.index('<div class="check-in"')) + 1
    return text[start : text.index(f'<script defer src="{HOME}/script.js"')]


def said(page: Response | str) -> str:
    """The words of the check-in's own part of a page."""
    return words(the_page(page))


def listed(page: Response | str) -> list[str]:
    """The assignments a page lists, by the address each row opens, in the page's order."""
    return [unescape(name) for name in re.findall(rf'href="{CARD}([^"]+)"', the_page(page))]


def row_of_page(page: Response | str, item: Assignment) -> str:
    """One row of a page's list, as its markup."""
    rows = the_page(page).split('<li class="check-in-row')
    found = [row for row in rows[1:] if f'href="{CARD}{item.assignment_id}"' in row]
    assert len(found) == 1, item.assignment_id
    return found[0].split("</li>", 1)[0]


class _Presses(HTMLParser):
    """Reads a page's forms and links the way a browser does: each form with the fields it
    would send and the buttons it holds, and every link's address."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[str, dict[str, str], dict[str, str]]] = []
        self.links: list[str] = []
        self._button: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "a" and "href" in given:
            self.links.append(given["href"])
        elif tag == "form":
            self.forms.append((given.get("action", ""), {}, {}))
        elif tag == "input" and "name" in given and self.forms:
            self.forms[-1][1][given["name"]] = given.get("value", "")
        elif tag == "button" and self.forms:
            self._button = given.get("aria-label", "")
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._button is not None:
            self.forms[-1][2][" ".join("".join(self._text).split())] = self._button
            self._button = None


def presses(page: Response | str) -> _Presses:
    """The forms and links of the check-in's own part of a page."""
    reader = _Presses()
    reader.feed(the_page(page))
    return reader


def form_with(page: Response | str, button: str) -> tuple[str, dict[str, str]]:
    """Where the one form that holds a button goes, and what it sends."""
    found = [(action, sent) for action, sent, buttons in presses(page).forms if button in buttons]
    assert len(found) == 1, (button, [list(one[2]) for one in presses(page).forms])
    return found[0]


def buttons_of(page: Response | str) -> list[str]:
    """Every button of the check-in's own part of a page, by its words."""
    return [word for _, _, buttons in presses(page).forms for word in buttons]


def press(client: TestClient, page: Response | str, button: str) -> Response:
    """Press a button of a page as a browser with scripts off does."""
    action, sent = form_with(page, button)
    return client.post(action, data=sent, headers=PAGE)


def claim(channel: SourceChannel, day: date) -> SourceRecord:
    """One channel's claim that an assignment is due on a day."""
    return SourceRecord(
        channel=channel,
        asserted_value=day.isoformat(),
        observed_at=datetime(2026, 12, 9, 12, tzinfo=UTC),
        confidence=1.0,
    )


def dispute(client: TestClient, item: Assignment) -> None:
    """Make the sources disagree about a date the record keeps as it is: the school's page
    says the recorded day and an email says another."""
    assert item.due_date is not None
    store_of(client).record_claims(
        item.assignment_id,
        [claim(SourceChannel.LMS, item.due_date), claim(SourceChannel.EMAIL, date(2026, 12, 17))],
    )


def settle(client: TestClient, item: Assignment) -> None:
    """Take the claims about an assignment's date off the record, so nothing disputes it."""
    records = store_of(client)
    records._connection.execute(
        "DELETE FROM date_claims WHERE assignment_id = ?", (item.assignment_id,)
    )
    records._connection.commit()


def remove(client: TestClient, item: Assignment) -> None:
    """Take an assignment off the record, as a deletion does."""
    records = store_of(client)
    records._connection.execute(
        "DELETE FROM assignments WHERE assignment_id = ?", (item.assignment_id,)
    )
    records._connection.commit()


def heads(client: TestClient, item: Assignment) -> tuple[str | None, str | None]:
    """The heads of an assignment's two chains as they stand."""
    records = store_of(client)
    row = row_of(read_everything(records, records), item.assignment_id, TODAY)
    assert row is not None
    return row.work_head, row.hand_in_head


def save_card(client: TestClient, item: Assignment, key: str = KEY) -> None:
    """Save one homework's card as Done and Turned in, straight through the saves."""
    records = store_of(client)
    work_head, hand_in_head = heads(client, item)
    row = row_of(read_everything(records, records), item.assignment_id, TODAY)
    assert row is not None
    outcome = saves(client).save(
        key,
        item.assignment_id,
        DONE_AND_IN,
        work_head=work_head,
        hand_in_head=hand_in_head,
        seen=row_words(row, TODAY).seen,
        digest=answers_digest(item.assignment_id, "done", "turned_in", None),
        read=lambda: read_everything(records, records),
        now=AT_403,
        today=TODAY,
    )
    assert isinstance(outcome, SaveWritten), outcome


def test_the_list_is_overdue_today_tomorrow_later_then_undated_with_ties_settled() -> None:
    scrambled = (ART, SPELLING, CANAL, MATH, SPELLING_TWIN, OLD, HISTORY)
    with running(*scrambled) as client:
        page = client.get(HOME, headers=PAGE)

    assert page.status_code == 200
    assert listed(page) == [
        item.assignment_id for item in (OLD, MATH, HISTORY, CANAL, SPELLING_TWIN, SPELLING, ART)
    ]
    assert said(page).startswith("< Back Does this list look right? Tap a homework")


def test_a_row_shows_the_class_on_its_own_line_and_the_due_day_in_my_weeks_markup() -> None:
    with running(OLD, MATH, HISTORY, SPELLING, ART) as client:
        page = client.get(HOME, headers=PAGE)

    math = row_of_page(page, MATH)
    assert '<p class="course">Math</p>' in math
    assert math.index('class="course"') < math.index("Fractions practice sheet")
    assert '<p class="due">Due <span class="due-near">Today</span></p>' in math
    assert words(math).endswith("Math Fractions practice sheet Due Today No update yet " + CHEVRON)
    assert '<span class="due-near">Tomorrow</span>' in row_of_page(page, HISTORY)
    later = row_of_page(page, SPELLING)
    assert '<p class="due">Due Friday, December 18</p>' in later
    assert "due-near" not in later
    assert '<p class="due">Was due Friday, December 11</p>' in row_of_page(page, OLD)
    assert words(row_of_page(page, OLD)).endswith("December 11 Done Still to turn in " + CHEVRON)
    assert '<p class="due">No due date</p>' in row_of_page(page, ART)
    assert the_page(page).count("due-near") == 2


def test_a_date_in_doubt_reads_recorded_date_without_my_weeks_near_markup(
    hers: TestClient,
) -> None:
    dispute(hers, HISTORY)
    dispute(hers, MATH)

    page = hers.get(HOME, headers=PAGE)

    assert '<p class="due">Recorded date Tuesday, December 15</p>' in row_of_page(page, HISTORY)
    assert '<p class="due">Recorded date Monday, December 14</p>' in row_of_page(page, MATH)
    assert "due-near" not in the_page(page)
    assert listed(page) == [MATH.assignment_id, HISTORY.assignment_id]


def test_a_date_that_comes_into_doubt_under_the_same_date_refuses_the_press_once(
    hers: TestClient,
) -> None:
    drawn = hers.get(HOME, headers=PAGE)
    assert '<span class="due-near">Tomorrow</span>' in row_of_page(drawn, HISTORY)
    dispute(hers, HISTORY)
    assert store_of(hers).all_assignments()[1].due_date == HISTORY.due_date

    refused = press(hers, drawn, "All good!")

    assert refused.status_code == 409
    assert said(refused).startswith(f"< Back {LIST_CHANGED} You're not checked in yet.")
    changed = row_of_page(refused, HISTORY)
    assert words(changed).endswith(
        "Recorded date Tuesday, December 15 Changed No update yet " + CHEVRON
    )
    assert "Changed" not in row_of_page(refused, MATH)
    assert "New" not in said(refused)
    assert saves(hers).record(TODAY) is None
    assert saves(hers).version(TODAY) == 0

    again = press(hers, refused, "All good!")

    assert again.status_code == 303
    assert again.headers["location"] == HOME
    record = saves(hers).record(TODAY)
    assert record is not None
    assert (record.checked_in_at, record.how) == (AT_403, "list")


def test_a_date_whose_doubt_is_settled_under_the_same_date_refuses_the_press_once(
    hers: TestClient,
) -> None:
    dispute(hers, HISTORY)
    drawn = hers.get(HOME, headers=PAGE)
    assert "Recorded date Tuesday, December 15" in row_of_page(drawn, HISTORY)
    settle(hers, HISTORY)

    refused = press(hers, drawn, "All good!")

    assert refused.status_code == 409
    assert LIST_CHANGED in said(refused)
    changed = row_of_page(refused, HISTORY)
    assert '<span class="due-near">Tomorrow</span>' in changed
    assert "Changed" in words(changed)
    assert saves(hers).record(TODAY) is None
    assert press(hers, refused, "All good!").status_code == 303
    assert saves(hers).record(TODAY) is not None


def test_work_added_or_changed_after_the_list_was_drawn_is_marked_and_nothing_is_written(
    hers: TestClient,
) -> None:
    drawn = hers.get(HOME, headers=PAGE)
    store_of(hers).upsert_assignments([CANAL])
    store_of(hers).report_status(
        MATH.assignment_id, "done", None, expected_head=None, now=AT_403, today=TODAY
    )

    refused = press(hers, drawn, "All good!")

    assert refused.status_code == 409
    assert words(row_of_page(refused, CANAL)).endswith("Due Tomorrow New No update yet " + CHEVRON)
    assert words(row_of_page(refused, MATH)).endswith("Due Today Changed Done " + CHEVRON)
    assert "New" not in row_of_page(refused, HISTORY)
    assert "Changed" not in row_of_page(refused, HISTORY)
    assert saves(hers).record(TODAY) is None
    assert buttons_of(refused) == ["All good!"]


def test_the_press_checks_her_in_once_and_the_list_then_says_so_with_no_button(
    hers: TestClient,
) -> None:
    drawn = hers.get(HOME, headers=PAGE)
    assert form_with(drawn, "All good!")[0] == FINISH

    answered = press(hers, drawn, "All good!")

    assert (answered.status_code, answered.headers["location"]) == (303, HOME)
    record = saves(hers).record(TODAY)
    assert record is not None
    assert saves(hers).version(TODAY) == 1
    with_real_clock(hers, SetClock(TODAY, datetime(2026, 12, 14, 22, 30, tzinfo=UTC)))
    late = press(hers, drawn, "All good!")
    assert (late.status_code, late.headers["location"]) == (303, HOME)
    assert saves(hers).record(TODAY) == record
    assert saves(hers).version(TODAY) == 1
    page = hers.get(HOME, headers=PAGE)
    assert said(page).startswith(f"{CHECKED_IN} 4:03 PM Math Fractions practice sheet")
    assert listed(page) == [MATH.assignment_id, HISTORY.assignment_id]
    assert buttons_of(page) == []
    assert said(page).endswith("Back to my week")
    assert store_of(hers).student_reports(MATH.assignment_id) == []


def test_an_answer_dropped_by_the_trial_page_follows_the_check_in_it_made(
    hers: TestClient,
) -> None:
    drawn = hers.get(HOME, headers=PAGE)
    store = state_of(hers).check_in
    assert store is not None
    store.drop_next_response()

    answered = press(hers, drawn, "All good!")

    assert answered.status_code == 503
    assert said(answered) == f"{routes.DROPPED} Back to my week"
    assert saves(hers).record(TODAY) is not None
    assert CHECKED_IN in said(hers.get(HOME, headers=PAGE))


def test_the_button_reads_finish_check_in_once_a_save_keeps_a_row_and_makes_the_same_press(
    hers: TestClient,
) -> None:
    plain = hers.get(HOME, headers=PAGE)
    assert buttons_of(plain) == ["All good!"]
    save_card(hers, HISTORY)

    kept = hers.get(HOME, headers=PAGE)

    assert buttons_of(kept) == ["Finish check-in"]
    assert listed(kept) == listed(plain)
    assert form_with(kept, "Finish check-in")[0] == form_with(plain, "All good!")[0] == FINISH
    assert set(form_with(kept, "Finish check-in")[1]) == set(form_with(plain, "All good!")[1])
    assert set(form_with(plain, "All good!")[1]) == {"day", "rows"}
    assert saves(hers).record(TODAY) is None
    stale = press(hers, plain, "All good!")
    assert stale.status_code == 409
    assert "Changed" in words(row_of_page(stale, HISTORY))
    assert buttons_of(stale) == ["Finish check-in"]
    assert press(hers, kept, "Finish check-in").status_code == 303
    assert saves(hers).record(TODAY) is not None


def test_a_deleted_homework_leaves_the_kept_one_on_the_list_with_finish_check_in(
    hers: TestClient,
) -> None:
    save_card(hers, HISTORY)
    drawn = hers.get(HOME, headers=PAGE)
    remove(hers, MATH)

    page = hers.get(HOME, headers=PAGE)

    assert listed(page) == [HISTORY.assignment_id]
    assert buttons_of(page) == ["Finish check-in"]
    refused = press(hers, drawn, "Finish check-in")
    assert refused.status_code == 409
    assert LIST_CHANGED in said(refused)
    assert saves(hers).record(TODAY) is None
    assert press(hers, refused, "Finish check-in").status_code == 303


def test_a_deleted_homework_with_nothing_kept_leaves_nothing_on_the_list() -> None:
    with running(MATH) as client:
        drawn = client.get(HOME, headers=PAGE)
        remove(client, MATH)

        page = client.get(HOME, headers=PAGE)
        late = press(client, drawn, "All good!")

        assert said(page) == f"{NOTHING_TODAY} Find homework by week Back to my week"
        assert buttons_of(page) == []
        assert (late.status_code, late.headers["location"]) == (303, HOME)
        assert saves(client).record(TODAY) is None
        assert saves(client).version(TODAY) == 0


def test_the_last_eligible_homework_finished_elsewhere_leaves_nothing_and_no_check_in() -> None:
    with running(MATH) as client:
        drawn = client.get(HOME, headers=PAGE)
        records = store_of(client)
        name = MATH.assignment_id
        records.report_status(name, "done", None, expected_head=None, now=AT_403, today=TODAY)
        records.record_hand_in(
            name, "turned_in", None, None, expected_head=None, now=AT_403, today=TODAY
        )

        page = client.get(HOME, headers=PAGE)
        late = press(client, drawn, "All good!")

        assert NOTHING_TODAY in said(page)
        assert QUESTION not in said(page)
        assert (late.status_code, late.headers["location"]) == (303, HOME)
        assert saves(client).record(TODAY) is None


def test_the_last_eligible_homework_saved_from_the_list_stays_with_finish_check_in() -> None:
    with running(MATH) as client:
        save_card(client, MATH)

        page = client.get(HOME, headers=PAGE)

        assert listed(page) == [MATH.assignment_id]
        assert words(row_of_page(page, MATH)).endswith("Due Today Done Turned in " + CHEVRON)
        assert buttons_of(page) == ["Finish check-in"]


def test_a_weekend_has_no_list_and_a_press_on_it_writes_nothing(hers: TestClient) -> None:
    drawn = hers.get(HOME, headers=PAGE)
    saturday = SetClock(SATURDAY, datetime(2026, 12, 19, 21, 3, tzinfo=UTC))
    with_clock(hers, saturday)
    with_real_clock(hers, saturday)

    weekend = hers.get(HOME, headers=PAGE)
    fields = {**form_with(drawn, "All good!")[1], "day": SATURDAY.isoformat()}
    pressed = hers.post(FINISH, data=fields, headers=PAGE)

    assert weekend.status_code == 200
    assert said(weekend) == "< Back Back to my week"
    assert buttons_of(weekend) == []
    assert (pressed.status_code, pressed.headers["location"]) == (303, HOME)
    assert saves(hers).record(SATURDAY) is None


def test_work_that_cannot_be_read_is_named_apart_and_alone_makes_no_check_in(
    hers: TestClient,
) -> None:
    records = store_of(hers)
    records.report_status(
        HISTORY.assignment_id, "done", None, expected_head=None, now=AT_403, today=TODAY
    )
    records._connection.execute(
        "UPDATE student_reports SET status = 'made-up' WHERE assignment_id = ?",
        (HISTORY.assignment_id,),
    )
    records._connection.commit()

    apart = hers.get(HOME, headers=PAGE)

    assert listed(apart) == [MATH.assignment_id]
    assert f"Bronze age timeline {routes.CANNOT_READ_ONE}" in said(apart)
    remove(hers, MATH)
    alone = hers.get(HOME, headers=PAGE)
    assert f"{NOT_POSSIBLE} {routes.CANNOT_READ_LIST}" in said(alone)
    assert buttons_of(alone) == []
    pressed = press(hers, apart, "All good!")
    assert (pressed.status_code, pressed.headers["location"]) == (303, HOME)
    assert saves(hers).record(TODAY) is None
    assert saves(hers).version(TODAY) == 0


def test_mondays_page_pressed_on_tuesday_is_told_of_mondays_check_in_only_when_it_has_one(
    hers: TestClient,
) -> None:
    monday = hers.get(HOME, headers=PAGE)
    assert press(hers, monday, "All good!").status_code == 303
    on_tuesday(hers)

    answered = press(hers, monday, "All good!")

    assert answered.status_code == 409
    told = said(answered)
    assert "That page was for Monday. Today is Tuesday. Monday's check-in saved." in told
    assert CHECKED_IN not in told
    assert "Checked in at" not in told
    assert saves(hers).record(TUESDAY) is None
    assert buttons_of(answered) == ["All good!"]
    assert press(hers, answered, "All good!").status_code == 303
    assert saves(hers).record(TUESDAY) is not None


def test_mondays_page_pressed_on_tuesday_is_never_told_of_tuesdays_check_in_as_mondays(
    hers: TestClient,
) -> None:
    monday = hers.get(HOME, headers=PAGE)
    on_tuesday(hers)
    assert press(hers, hers.get(HOME, headers=PAGE), "All good!").status_code == 303

    answered = press(hers, monday, "All good!")

    assert answered.status_code == 409
    told = said(answered)
    assert "That page was for Monday. Today is Tuesday." in told
    assert "Monday's check-in saved." not in told
    assert "Today is Tuesday. Checked in at 4:10 PM." in told
    assert buttons_of(answered) == []
    assert saves(hers).record(TODAY) is None


ERRORS: dict[str, Callable[[], Exception]] = {
    "sqlite3": lambda: sqlite3.OperationalError("made-up"),
    "StoreBusy": lambda: StoreBusy("made-up"),
    "WriterBusy": lambda: WriterBusy("made-up"),
    "CouldNotSave": lambda: CouldNotSave(MATH.assignment_id, RuntimeError("made-up")),
}
"""Every kind of error the store raises at the press."""


@pytest.mark.parametrize("error", list(ERRORS))
def test_a_store_that_fails_at_the_press_says_only_that_it_is_not_sure(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    drawn = hers.get(HOME, headers=PAGE)

    def fails(*_: object, **__: object) -> object:
        raise ERRORS[error]()

    monkeypatch.setattr(CheckInSaves, "finish", fails)

    answered = press(hers, drawn, "All good!")

    assert answered.status_code == 500
    told = said(answered)
    assert told == f"{NOT_SURE} Check again"
    assert "Nothing changed" not in answered.text
    assert "Stopped" not in answered.text
    assert f'href="{HOME}"' in the_page(answered)
    monkeypatch.undo()
    assert saves(hers).record(TODAY) is None
    assert QUESTION in said(hers.get(HOME, headers=PAGE))


def test_a_saved_line_that_stands_names_the_homework_its_statuses_and_an_undo(
    hers: TestClient,
) -> None:
    save_card(hers, HISTORY)

    page = hers.get(f"{HOME}?saved={KEY}", headers=PAGE)

    told = said(page)
    assert told.startswith(f"< Back Saved: Bronze age timeline Done, Turned in Undo {QUESTION}")
    action, sent = form_with(page, "Undo")
    assert action == UNDO
    assert sent == {"key": KEY, "assignment": HISTORY.assignment_id}
    forms = [buttons for _, _, buttons in presses(page).forms if "Undo" in buttons]
    assert forms == [{"Undo": "Undo: Bronze age timeline"}]
    assert KEY not in "".join(listed(page))


def test_a_saved_line_that_was_taken_back_says_undone_and_what_blossom_has(
    hers: TestClient,
) -> None:
    save_card(hers, HISTORY)
    undone = saves(hers).undo(KEY, HISTORY.assignment_id, now=AT_403, today=TODAY)
    assert isinstance(undone, TakenBack)

    page = hers.get(f"{HOME}?saved={KEY}", headers=PAGE)

    assert said(page).startswith(f"< Back Undone: Bronze age timeline No update yet {QUESTION}")
    assert "Undo" not in buttons_of(page)
    assert "Saved:" not in said(page)


def test_a_saved_line_changed_since_says_so_with_no_statuses_and_no_undo(
    hers: TestClient,
) -> None:
    save_card(hers, HISTORY)
    work_head, _ = heads(hers, HISTORY)
    store_of(hers).report_status(
        HISTORY.assignment_id, "not_yet", None, expected_head=work_head, now=AT_403, today=TODAY
    )

    page = hers.get(f"{HOME}?saved={KEY}", headers=PAGE)

    assert said(page).startswith(
        f"< Back Saved: Bronze age timeline This was changed after you saved it. {QUESTION}"
    )
    assert "Undo" not in buttons_of(page)


@pytest.mark.parametrize("key", ["", "short", OTHER_KEY, KEY + "k", "<b>" + "k" * 40])
def test_a_key_that_is_malformed_or_names_no_save_draws_no_line(hers: TestClient, key: str) -> None:
    save_card(hers, HISTORY)

    page = hers.get(HOME, params={"saved": key}, headers=PAGE)

    assert page.status_code == 200
    assert said(page).startswith(f"< Back {QUESTION}")
    assert "Saved:" not in said(page)


def test_the_list_says_when_a_homework_that_was_to_be_saved_is_not_in_blossom(
    hers: TestClient,
) -> None:
    page = hers.get(f"{HOME}?gone=1", headers=PAGE)
    other = hers.get(f"{HOME}?gone=2", headers=PAGE)

    gone = "This can't be saved. That homework is not in Blossom."
    assert said(page).startswith(f"< Back {gone} {QUESTION}")
    assert gone not in said(other)


def test_a_form_these_pages_do_not_make_is_refused_plainly_and_writes_nothing(
    hers: TestClient,
) -> None:
    _, sent = form_with(hers.get(HOME, headers=PAGE), "All good!")
    twice = sent["rows"][:-1] + "," + sent["rows"][1:]
    wrong = (
        {"day": "soon", "rows": sent["rows"]},
        {"day": sent["day"], "rows": "["},
        {"day": sent["day"], "rows": twice},
        {"day": sent["day"], "version": sent["rows"]},
        {"day": sent["day"]},
        {"day": sent["day"], "rows": '[["a",null,null]]'},
        {"day": sent["day"], "rows": '[["a",null,1,"s"]]'},
    )

    for fields in wrong:
        refused = hers.post(FINISH, data=fields, headers=PAGE)
        assert refused.status_code == 422, fields
        assert 'class="check-in"' not in refused.text
        assert "Nothing changed" not in refused.text

    crowded = hers.post(FINISH, data={**sent, "p.0": "1"}, headers=PAGE)
    assert crowded.status_code == 400
    assert 'class="check-in"' not in crowded.text
    assert saves(hers).record(TODAY) is None
    assert saves(hers).version(TODAY) == 0


def test_a_press_that_meets_an_ended_sign_in_is_not_carried_out_by_signing_in(
    hers: TestClient,
) -> None:
    action, sent = form_with(hers.get(HOME, headers=PAGE), "All good!")
    hers.cookies.clear()

    asked = hers.post(action, data=sent, headers=PAGE)

    assert asked.status_code == 401
    assert "Who is this?" in asked.text
    kept = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', asked.text))
    assert {name: unescape(value) for name, value in kept.items()} == sent
    back = hers.post(KEEPS, data={**sent, "passphrase": HERS}, headers=PAGE)
    assert (back.status_code, back.headers["location"]) == (303, HOME)
    assert "set-cookie" in back.headers
    assert saves(hers).record(TODAY) is None
    assert QUESTION in said(hers.get(HOME, headers=PAGE))


def test_a_parent_reaches_neither_the_list_nor_its_press(hers: TestClient) -> None:
    _, sent = form_with(hers.get(HOME, headers=PAGE), "All good!")
    hers.cookies.clear()
    signed_in(hers, THEIRS)

    page = hers.get(HOME, headers=PAGE)
    pressed = hers.post(FINISH, data=sent, headers=PAGE)

    assert page.status_code == pressed.status_code == 403
    assert QUESTION not in page.text
    assert saves(hers).record(TODAY) is None


def test_with_the_flag_off_no_address_of_the_list_answers() -> None:
    settings = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": "2026-08-19",
        }
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        signed_in(client, HERS)
        assert state_of(client).check_in is None
        for _, path in ADDRESSES:
            for method in ("GET", "POST", "PUT", "DELETE"):
                assert client.request(method, path).status_code == 404, (method, path)
        week = client.get(WEEK, headers=PAGE)
        assert week.status_code == 200
        assert "check-in" not in week.text


def follow_every_press(client: TestClient, page: Response) -> set[str]:
    """Follow every link and submit every form of the check-in's own part of a page. Each
    must land on a page this application draws: 200, a 303 to another of its addresses, or
    a page of the check-in's own with another status. What was followed is handed back."""
    followed: set[str] = set()
    found = presses(page)
    for link in found.links:
        answer = client.get(link, headers=PAGE)
        assert answer.status_code == 200, link
        followed.add(CARD if link.startswith(CARD) else link.split("?")[0])
    for action, sent, buttons in found.forms:
        assert buttons, action
        answer = client.post(action, data=sent, headers=PAGE)
        if answer.status_code == 303:
            assert client.get(answer.headers["location"], headers=PAGE).status_code == 200
        else:
            assert answer.status_code in (200, 409), action
            assert 'class="check-in"' in answer.text
        followed.add(action)
    return followed


def test_every_link_and_button_of_every_page_lands_on_a_page_of_the_application(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    followed: set[str] = set()
    drawn = hers.get(HOME, headers=PAGE)
    gone = hers.get(f"{HOME}?gone=1", headers=PAGE)
    save_card(hers, HISTORY)
    stale = press(hers, drawn, "All good!")
    assert LIST_CHANGED in said(stale)
    with monkeypatch.context() as patched:

        def fails(*_: object, **__: object) -> object:
            raise StoreBusy

        patched.setattr(CheckInSaves, "finish", fails)
        unsure = press(hers, drawn, "All good!")
    assert NOT_SURE in said(unsure)
    saved = hers.get(f"{HOME}?saved={KEY}", headers=PAGE)
    for page in (gone, stale, unsure, saved):
        followed |= follow_every_press(hers, page)
    assert saves(hers).record(TODAY) is not None
    # The Undo that was followed took the save back: save again, so Tuesday starts as saved.
    save_card(hers, HISTORY, OTHER_KEY)
    checked_in = hers.get(HOME, headers=PAGE)
    assert CHECKED_IN in said(checked_in)
    followed |= follow_every_press(hers, checked_in)
    on_tuesday(hers)
    other_day = press(hers, drawn, "All good!")
    assert "That page was for Monday." in said(other_day)
    followed |= follow_every_press(hers, other_day)
    remove(hers, HISTORY)
    remove(hers, MATH)
    nothing = hers.get(HOME, headers=PAGE)
    assert NOTHING_TODAY in said(nothing)
    followed |= follow_every_press(hers, nothing)

    assert followed == {WEEK, HOME, CARD, FINISH, UNDO}


def test_every_page_takes_the_focus_on_its_heading_and_loads_the_style(
    hers: TestClient,
) -> None:
    drawn = hers.get(HOME, headers=PAGE)
    save_card(hers, HISTORY)
    stale = press(hers, drawn, "All good!")
    assert press(hers, stale, "Finish check-in").status_code == 303
    checked_in = hers.get(HOME, headers=PAGE)

    for page in (drawn, stale, checked_in):
        assert page.text.count("<h1") == 1
        assert page.text.count(" autofocus") == 1
        assert re.search(r'<h1 id="check-in-title"[^>]* tabindex="-1" autofocus>', page.text)
        assert f'<link rel="stylesheet" href="{HOME}/style.css">' in page.text
