# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""A form that meets an ended sign-in is not saved, and the sign-in page says so.

The gate answers such a form before any route runs and sends the browser to
the sign-in page with one field set. At that field's one value the page says
"You were signed out, so that wasn't saved. Sign in, then do it again." and
carries the field in its own form, so the line is still there after a wrong
passphrase or a wait. The sign-in page asked for any other way says nothing
of the kind.
"""

import pathlib
from datetime import UTC, datetime, timedelta, tzinfo

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from markupsafe import escape

from blossom import household
from blossom.household import ATTEMPT_LIMIT, SESSION_SECONDS, home_of
from blossom.principals import Principal
from blossom.routes import household as sign_in_routes
from blossom.routes.household import UNSAVED, WAIT, WRONG
from blossom.settings import HOUSEHOLD_COOKIE
from tests.support import (
    ESSAY_ID,
    FIXTURE_WEEK,
    HER_PAGE,
    HERS,
    PAGE_HEADERS,
    THEIRS,
    browser,
    client_for,
    signed_in,
    signed_in_household,
    state_of,
    whole_form,
)

SAID = "You were signed out, so that wasn't saved. Sign in, then do it again."
LINE = f'<p class="problem" role="alert">{escape(SAID)}</p>'
"""The line as the page draws it: an alert, in the place a wrong passphrase is said."""
FIELD = '<input type="hidden" name="unsaved" value="1">'
REFUSED = "/sign-in?unsaved=1"
REPORT = f"/student/actions/assignments/{ESSAY_ID}/report"
TYPED = "Left my draft in the blue folder"
START = datetime(2026, 8, 19, 15, 0, tzinfo=UTC)
FORMS: dict[str, tuple[str, str, dict[str, str]]] = {
    "her Done with no note": (
        HERS,
        REPORT,
        {"status": "done", "note": "", "expected_report_id": "", "week": FIXTURE_WEEK},
    ),
    "her Done with a note": (
        HERS,
        REPORT,
        {"status": "done", "note": TYPED, "expected_report_id": "", "week": FIXTURE_WEEK},
    ),
    "a parent's form": (THEIRS, "/parent/actions/plan", {"plan_date": "", "note": TYPED}),
}
"""Whose sign-in ended, the form sent afterward, and its fields."""


class Moment:
    """The clock the gate and the sign-in read: it stands where a test last put it."""

    def __init__(self) -> None:
        self.at = START

    def now(self, zone: tzinfo | None = None) -> datetime:
        assert zone is UTC
        return self.at


@pytest.fixture
def moment(monkeypatch: pytest.MonkeyPatch) -> Moment:
    """One clock for the gate and the sign-in, in place of the computer's."""
    clock = Moment()
    monkeypatch.setattr(household, "datetime", clock)
    monkeypatch.setattr(sign_in_routes, "datetime", clock)
    return clock


def everything_kept(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table of the household's record, for a before and after."""
    raw = state_of(client).project_state._connection
    tables = [
        str(name)
        for (name,) in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        if not str(name).startswith("sqlite_")
    ]
    return {
        table: raw.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()  # noqa: S608
        for table in sorted(tables)
    }


def says_so(page: Response) -> bool:
    """Whether a sign-in page says a form wasn't saved: the line once, as an alert, and the
    field in its form. A page with one and not the other fails the test."""
    fields = whole_form(page.text, "/sign-in")
    said = page.text.count(LINE)
    assert said == page.text.count(str(escape(SAID)))
    assert said == page.text.count(FIELD)
    assert said in (0, 1)
    assert fields.get("unsaved") == ("1" if said else None)
    return said == 1


def test_the_line_is_the_one_the_sign_in_says() -> None:
    assert UNSAVED == SAID


@pytest.mark.parametrize("form", FORMS)
def test_a_form_that_meets_an_ended_sign_in_saves_nothing_and_the_sign_in_page_says_so(
    form: str, tmp_path: pathlib.Path, moment: Moment
) -> None:
    passphrase, address, fields = FORMS[form]
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, passphrase)
        assert device.get(HER_PAGE, headers=PAGE_HEADERS).status_code == 200
        before = everything_kept(device)
        moment.at = START + timedelta(seconds=SESSION_SECONDS + 1)
        pressed = device.post(address, data=fields, headers=PAGE_HEADERS)
        page = device.get(pressed.headers["location"], headers=PAGE_HEADERS)
        after = everything_kept(device)
        came_in = device.post(
            "/sign-in", data=whole_form(page.text, "/sign-in") | {"passphrase": passphrase}
        )
        home = device.get(came_in.headers["location"], headers=PAGE_HEADERS)
        still = everything_kept(device)

    assert (pressed.status_code, pressed.headers["location"]) == (303, REFUSED)
    assert pressed.text == ""
    assert pressed.headers.get_list("set-cookie") == []
    assert page.status_code == 200
    assert says_so(page)
    assert page.text.index(LINE) < page.text.index('name="passphrase"')
    assert whole_form(page.text, "/sign-in") == {"passphrase": "", "unsaved": "1"}
    assert TYPED not in page.text
    assert after == before
    # Signing in from that page goes home; the form is not sent again.
    role = Principal.STUDENT if passphrase == HERS else Principal.PARENT
    assert (came_in.status_code, came_in.headers["location"]) == (303, home_of(role))
    assert home.status_code == 200
    assert str(escape(SAID)) not in home.text
    assert still == before


def test_the_line_stays_through_a_wrong_passphrase_and_a_wait_with_that_problem_too(
    tmp_path: pathlib.Path,
) -> None:
    sent = {"passphrase": "not one of ours", "unsaved": "1"}
    with client_for(signed_in_household(tmp_path)) as device:
        wrong = device.post("/sign-in", data=sent, headers=PAGE_HEADERS)
        for _ in range(ATTEMPT_LIMIT - 1):
            device.post("/sign-in", data=sent, headers=PAGE_HEADERS)
        wait = device.post("/sign-in", data={**sent, "passphrase": HERS}, headers=PAGE_HEADERS)
        plain_wait = device.post("/sign-in", data={"passphrase": HERS}, headers=PAGE_HEADERS)

    assert (wrong.status_code, wait.status_code, plain_wait.status_code) == (422, 429, 429)
    for page, problem in ((wrong, WRONG), (wait, WAIT)):
        assert says_so(page)
        told = f'<p class="problem" role="alert">{escape(problem)}</p>'
        assert page.text.count(told) == 1
        assert page.text.index(LINE) < page.text.index(told) < page.text.index('name="passphrase"')
        assert page.text.count('role="alert"') == 2
        assert HOUSEHOLD_COOKIE not in page.cookies
    assert not says_so(plain_wait)
    assert plain_wait.text.count('role="alert"') == 1


def test_the_right_passphrase_from_that_page_signs_in_and_goes_home(
    tmp_path: pathlib.Path,
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        came_in = device.post("/sign-in", data={"passphrase": HERS, "unsaved": "1"})
        week = device.get(came_in.headers["location"], headers=PAGE_HEADERS)

    assert (came_in.status_code, came_in.headers["location"]) == (
        303,
        home_of(Principal.STUDENT),
    )
    assert HOUSEHOLD_COOKIE in came_in.cookies
    assert week.status_code == 200
    assert str(escape(SAID)) not in week.text


@pytest.mark.parametrize(
    "asked",
    [
        "/sign-in",
        "/sign-in?next=%2Fstudent%2Fdue-this-week",
        "/sign-in?unsaved=",
        "/sign-in?unsaved=0",
        "/sign-in?unsaved=11",
        "/sign-in?unsaved=01",
        "/sign-in?unsaved=1%20",
        "/sign-in?unsaved=true",
        "/sign-in?unsaved=yes",
        "/sign-in?unsaved=1&unsaved=2",
        "/sign-in?saved=1",
    ],
)
def test_a_sign_in_page_asked_for_any_other_way_does_not_say_it(
    asked: str, tmp_path: pathlib.Path
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        page = device.get(asked, headers=PAGE_HEADERS)
        wrong = device.post("/sign-in", data={"passphrase": "no"}, headers=PAGE_HEADERS)
        other = device.post(
            "/sign-in", data={"passphrase": "no", "unsaved": "yes"}, headers=PAGE_HEADERS
        )
        sent_by_the_gate = device.get(REFUSED, headers=PAGE_HEADERS)

    assert (page.status_code, wrong.status_code, other.status_code) == (200, 422, 422)
    for answer in (page, wrong, other):
        assert not says_so(answer)
    assert says_so(sent_by_the_gate)


def test_a_page_asked_for_and_a_call_are_answered_as_they_were(
    tmp_path: pathlib.Path,
) -> None:
    fields = FORMS["her Done with a note"][2]
    with client_for(signed_in_household(tmp_path)) as device:
        page = device.get(HER_PAGE, headers=PAGE_HEADERS)
        sign_in = device.get(page.headers["location"], headers=PAGE_HEADERS)
        call = device.post(REPORT, data=fields)
        json_call = device.post(REPORT, data=fields, headers={"Accept": "application/json"})
        put = device.put(REPORT, data=fields, headers=PAGE_HEADERS)
        reports = state_of(device).project_state.student_reports(ESSAY_ID)

    assert (page.status_code, page.headers["location"]) == (
        303,
        "/sign-in?next=%2Fstudent%2Fdue-this-week",
    )
    assert not says_so(sign_in)
    assert whole_form(sign_in.text, "/sign-in") == {"passphrase": "", "next": HER_PAGE}
    for answer in (call, json_call):
        assert (answer.status_code, answer.json()) == (401, {"detail": "Sign in first."})
    # Any method but GET from a browser is a form that was not carried out.
    assert (put.status_code, put.headers["location"]) == (303, REFUSED)
    assert reports == []


def test_with_the_sign_in_off_nothing_is_asked_and_nothing_is_said() -> None:
    with browser() as client:
        asked = client.get(REFUSED, headers=PAGE_HEADERS, follow_redirects=False)

    assert (asked.status_code, asked.headers["location"]) == (303, home_of(Principal.STUDENT))
