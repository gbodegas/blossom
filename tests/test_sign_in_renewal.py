# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Her sign-in lasts until a month goes by without use; a parent's lasts a month.

Her sign-in cookie is set once, at the sign-in. Beside it her device holds a
last-used cookie, signed for that one sign-in, which an answer to a page or a
form of hers rewrites at most once an hour. It names no one and counts only
with the sign-in it was signed for, so an answer that arrives late, after
"Sign out" or after someone else signed in on the device, signs nobody in and
replaces no sign-in. A parent's sign-in never reads it and never gets one.

The gate and the sign-in read one clock here, which each test moves on. A late
answer is an answer to a request the device sent with the cookies it held then,
whose cookies the device takes in only afterward.
"""

import pathlib
from datetime import UTC, datetime, timedelta, tzinfo

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom import household
from blossom.app import create_app
from blossom.household import (
    SESSION_SECONDS,
    SKEW_SECONDS,
    STUDENT_COOKIE_SECONDS,
    USED_EVERY_SECONDS,
    SignIn,
    issue,
    read_sign_in,
    read_token,
    read_used,
    used_value,
)
from blossom.principals import Principal
from blossom.routes import household as sign_in_routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    HOUSEHOLD_COOKIE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    TRIAL_COOKIE,
    Settings,
)
from tests.support import (
    ESSAY_ID,
    FIXTURE_WEEK,
    HER_PAGE,
    HERS,
    PAGE_HEADERS,
    THEIRS,
    client_for,
    fixture_settings,
    signed_in,
    signed_in_household,
    state_of,
)

USED = f"{HOUSEHOLD_COOKIE}_used"
"""The last-used cookie beside a household's sign-in cookie."""
TRIAL_USED = f"{TRIAL_COOKIE}_used"
"""The same on a check-in trial copy, whose prefix it keeps."""
MONTH = timedelta(seconds=SESSION_SECONDS)
HOUR = timedelta(seconds=USED_EVERY_SECONDS)
CALL = "/student/help-requests"
"""An address a script asks in the background: answered in JSON, with no page."""
REPORT = f"/student/actions/assignments/{ESSAY_ID}/report"
DONE = {"status": "done", "note": "", "expected_report_id": "", "week": FIXTURE_WEEK}
SECURE_ORIGIN = "https://blossom.example"
START = datetime(2026, 8, 19, 15, 0, tzinfo=UTC)


class Moment:
    """The clock the gate and the sign-in read: it stands where a test last put it."""

    def __init__(self) -> None:
        self.at = START

    def now(self, zone: tzinfo | None = None) -> datetime:
        assert zone is UTC
        return self.at

    def later(self, step: timedelta) -> None:
        self.at += step


@pytest.fixture
def moment(monkeypatch: pytest.MonkeyPatch) -> Moment:
    """One clock for the gate and the sign-in, in place of the computer's."""
    clock = Moment()
    monkeypatch.setattr(household, "datetime", clock)
    monkeypatch.setattr(sign_in_routes, "datetime", clock)
    return clock


def names_set(answer: Response) -> list[str]:
    """The name of every cookie an answer sets or clears, in its order."""
    return [line.partition("=")[0] for line in answer.headers.get_list("set-cookie")]


def attributes(line: str) -> set[str]:
    """A Set-Cookie line's attributes, lowercased, without the cookie's name and value."""
    return {part.strip().lower() for part in line.split(";")[1:]}


def in_flight(device: TestClient, path: str, *, form: dict[str, str] | None = None) -> Response:
    """The answer to a page or a form the device sends with the cookies it holds at this
    moment, still on its way: the device has not taken in what it sets."""
    sender = TestClient(
        device.app,
        base_url=str(device.base_url),
        follow_redirects=False,
        headers={"Origin": device.headers["origin"]},
    )
    for cookie in device.cookies.jar:
        sender.cookies.jar.set_cookie(cookie)
    if form is None:
        return sender.get(path, headers=PAGE_HEADERS)
    return sender.post(path, data=form, headers=PAGE_HEADERS)


def arrives(device: TestClient, answer: Response) -> None:
    """The device takes in an answer that was on its way, cookies and all, as a browser
    does whenever an answer arrives."""
    device.cookies.extract_cookies(answer)


def page_of(device: TestClient, path: str = HER_PAGE) -> int:
    """The status a page answers this device with."""
    return device.get(path, headers=PAGE_HEADERS).status_code


def keys_of(device: TestClient) -> dict[Principal, bytes]:
    keys: dict[Principal, bytes] = device.app.state.household_keys  # type: ignore[attr-defined]
    return keys


# --------------------------------------------------------------------- the two values


def test_a_last_used_value_counts_only_for_its_own_token_and_within_the_month() -> None:
    key, other = b"k" * 32, b"o" * 32
    now = START
    token = issue(Principal.STUDENT, key, now - 2 * MONTH)
    another = issue(Principal.STUDENT, key, now - 2 * MONTH + timedelta(seconds=1))
    at_the_edge = used_value(token, key, now - MONTH)
    past_it = used_value(token, key, now - MONTH - timedelta(seconds=1))
    a_little_ahead = used_value(token, key, now + timedelta(seconds=SKEW_SECONDS))
    too_far_ahead = used_value(token, key, now + timedelta(seconds=SKEW_SECONDS + 1))
    good = used_value(token, key, now - timedelta(days=1))
    stamp, signature = good.split(":")

    assert read_used(good, token, key, now) == int(stamp)
    assert read_used(at_the_edge, token, key, now) is not None
    assert read_used(a_little_ahead, token, key, now) is not None
    refused = {
        "none": None,
        "empty": "",
        "past the month": past_it,
        "dated ahead": too_far_ahead,
        "for another token": used_value(another, key, now - timedelta(days=1)),
        "under another key": used_value(token, other, now - timedelta(days=1)),
        "another time under the same signature": f"{int(stamp) + 1}:{signature}",
        "a signature cut short": good[:-1],
        "three parts": f"{good}:x",
        "one part": stamp,
        "not a number": f"soon:{signature}",
        "not ASCII": f"{stamp}:{signature[:-1]}\u00e9",
        "a number of thousands of digits": f"{'9' * 5000}:{signature}",
        "the token itself": token,
    }
    for name, value in refused.items():
        assert read_used(value, token, key, now) is None, name


def test_her_token_past_the_month_counts_only_with_its_last_used_value() -> None:
    hers, theirs = b"h" * 32, b"t" * 32
    keys = {Principal.STUDENT: hers, Principal.PARENT: theirs}
    now = START
    issued = now - 2 * MONTH
    token = issue(Principal.STUDENT, hers, issued)
    used = used_value(token, hers, now - timedelta(days=29))
    fresh = issue(Principal.STUDENT, hers, now - timedelta(days=3))

    assert read_token(token, keys, now) is None
    assert read_sign_in(token, keys, now, used=used) == SignIn(
        Principal.STUDENT, int(issued.timestamp()), int((now - timedelta(days=29)).timestamp())
    )
    assert read_token(token, keys, now, used=used) is Principal.STUDENT
    assert read_token(token, keys, now, used=used_value(token, hers, now - MONTH)) is (
        Principal.STUDENT
    )
    stale = used_value(token, hers, now - MONTH - timedelta(seconds=1))
    assert read_token(token, keys, now, used=stale) is None
    assert read_token(token, keys, now, used=used_value(fresh, hers, now)) is None
    # A token within its month counts with any value beside it, and reads none it can't use.
    assert read_sign_in(fresh, keys, now, used="odd") == SignIn(
        Principal.STUDENT, int((now - timedelta(days=3)).timestamp()), None
    )
    # 400 days after it was made her token counts for the last time, whatever is beside it.
    longest = timedelta(seconds=STUDENT_COOKIE_SECONDS)
    at_the_end = issue(Principal.STUDENT, hers, now - longest)
    past_the_end = issue(Principal.STUDENT, hers, now - longest - timedelta(seconds=1))
    assert read_token(at_the_end, keys, now, used=used_value(at_the_end, hers, now)) is (
        Principal.STUDENT
    )
    assert read_token(past_the_end, keys, now, used=used_value(past_the_end, hers, now)) is None
    # The value alone names no one, in either cookie's place.
    assert read_token(used, keys, now, used=used) is None
    assert read_token(None, keys, now, used=used) is None
    # An altered token is refused whatever is beside it.
    assert read_token(f"{token}0", keys, now, used=used) is None
    assert read_token(token.replace("STUDENT", "PARENT"), keys, now, used=used) is None


def test_a_parents_token_is_read_without_the_value_whatever_it_holds() -> None:
    hers, theirs = b"h" * 32, b"t" * 32
    keys = {Principal.STUDENT: hers, Principal.PARENT: theirs}
    now = START
    old = issue(Principal.PARENT, theirs, now - MONTH - timedelta(seconds=1))
    at_the_edge = issue(Principal.PARENT, theirs, now - MONTH)
    signed_as_hers_is = used_value(old, theirs, now - timedelta(days=1))
    under_her_key = used_value(old, hers, now - timedelta(days=1))

    assert read_token(at_the_edge, keys, now) is Principal.PARENT
    for used in (None, signed_as_hers_is, under_her_key):
        assert read_token(old, keys, now, used=used) is None
    found = read_sign_in(at_the_edge, keys, now, used=used_value(at_the_edge, theirs, now))
    assert found is not None
    assert found.used is None


def test_a_sign_in_ended_on_a_trial_copy_stays_ended_whenever_it_was_last_used() -> None:
    hers = b"h" * 32
    keys = {Principal.STUDENT: hers, Principal.PARENT: b"t" * 32}
    now = START
    issued = now - timedelta(days=2)
    token = issue(Principal.STUDENT, hers, issued)
    used = used_value(token, hers, now)
    ended = {Principal.STUDENT: int(issued.timestamp()) + 1}
    kept = {Principal.STUDENT: int(issued.timestamp())}

    assert read_token(token, keys, now, used=used, ended_before=ended) is None
    assert read_token(token, keys, now, used=used, ended_before=kept) is Principal.STUDENT
    long_ago = issue(Principal.STUDENT, hers, now - 2 * MONTH)
    still_used = used_value(long_ago, hers, now)
    assert read_token(long_ago, keys, now, used=still_used, ended_before=ended) is None


# ------------------------------------------------------------------------- her device


def test_her_device_used_within_each_month_stays_signed_in_and_unused_for_one_is_asked(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        came_in = device.post("/sign-in", data={"passphrase": HERS})
        token = device.cookies[HOUSEHOLD_COOKIE]
        within_the_hour = device.get(HER_PAGE, headers=PAGE_HEADERS)
        moment.later(HOUR)
        at_the_hour = device.get(HER_PAGE, headers=PAGE_HEADERS)
        moment.later(timedelta(seconds=1))
        past_the_hour = device.get(HER_PAGE, headers=PAGE_HEADERS)
        first = device.cookies[USED]
        moment.later(HOUR)
        an_hour_after_that = device.get(HER_PAGE, headers=PAGE_HEADERS)
        seen: dict[int, tuple[int, list[str]]] = {}
        for day in (29, 30, 31, 58, 60, 87):
            moment.at = START + timedelta(days=day)
            asked = device.get(HER_PAGE, headers=PAGE_HEADERS)
            seen[day] = (asked.status_code, names_set(asked))
        last = device.cookies[USED]
        key = keys_of(device)[Principal.STUDENT]
        # A call from a script reads the sign-in and writes nothing, so it shows the edge.
        moment.later(MONTH)
        a_month_unused = device.get(CALL)
        moment.later(timedelta(seconds=1))
        past_a_month_unused = device.get(HER_PAGE, headers=PAGE_HEADERS)
        call = device.get(CALL)
        still_sent = (device.cookies[HOUSEHOLD_COOKIE], device.cookies[USED])

    assert names_set(came_in) == [HOUSEHOLD_COOKIE]
    assert attributes(came_in.headers["set-cookie"]) == {
        "httponly",
        f"max-age={STUDENT_COOKIE_SECONDS}",
        "path=/",
        "samesite=lax",
    }
    assert STUDENT_COOKIE_SECONDS == 400 * 24 * 60 * 60
    assert (within_the_hour.status_code, names_set(within_the_hour)) == (200, [])
    assert (at_the_hour.status_code, names_set(at_the_hour)) == (200, [])
    assert (past_the_hour.status_code, names_set(past_the_hour)) == (200, [USED])
    line = past_the_hour.headers["set-cookie"]
    assert line.startswith(f"{USED}={first}; ")
    assert attributes(line) == {
        "httponly",
        f"max-age={SESSION_SECONDS}",
        "path=/",
        "samesite=lax",
    }
    assert first == used_value(token, key, START + HOUR + timedelta(seconds=1))
    assert last == used_value(token, key, START + timedelta(days=87))
    assert (an_hour_after_that.status_code, names_set(an_hour_after_that)) == (200, [])
    assert seen == dict.fromkeys((29, 30, 31, 58, 60, 87), (200, [USED]))
    # The month runs from the last use, to the second, and the sign-in cookie never changed.
    assert (a_month_unused.status_code, names_set(a_month_unused)) == (200, [])
    assert past_a_month_unused.status_code == 303
    assert past_a_month_unused.headers["location"] == "/sign-in?next=%2Fstudent%2Fdue-this-week"
    assert names_set(past_a_month_unused) == []
    assert call.status_code == 401
    assert still_sent == (token, last)


def test_her_sign_in_ends_400_days_after_it_was_made_however_often_it_was_used(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        seen = []
        for day in range(29, 400, 29):
            moment.at = START + timedelta(days=day)
            seen.append(page_of(device))
        moment.at = START + timedelta(seconds=STUDENT_COOKIE_SECONDS)
        on_the_last_day = device.get(HER_PAGE, headers=PAGE_HEADERS)
        moment.later(timedelta(seconds=1))
        a_second_later = device.get(HER_PAGE, headers=PAGE_HEADERS)
        call = device.get(CALL)

    assert seen == [200] * 13
    assert (on_the_last_day.status_code, names_set(on_the_last_day)) == (200, [USED])
    assert (a_second_later.status_code, names_set(a_second_later)) == (303, [])
    assert call.status_code == 401


def test_the_sign_in_page_sign_out_and_a_static_file_never_write_the_last_used_cookie(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=3))
        open_to_all = [
            device.get("/sign-in", headers=PAGE_HEADERS),
            device.get("/sign-in?unsaved=1", headers=PAGE_HEADERS),
            device.post("/sign-in", data={"passphrase": "no"}, headers=PAGE_HEADERS),
            device.post("/sign-in/no-such-form", data={"passphrase": "no"}, headers=PAGE_HEADERS),
            device.get("/static/blossom.css", headers=PAGE_HEADERS),
        ]
        week = device.get(HER_PAGE, headers=PAGE_HEADERS)
        moment.later(timedelta(days=3))
        out = device.post("/sign-out", headers=PAGE_HEADERS)

    assert [names_set(answer) for answer in open_to_all] == [[]] * 5
    assert (week.status_code, names_set(week)) == (200, [USED])
    # Three days on the cookie is due again, and the way out only clears.
    assert names_set(out) == [HOUSEHOLD_COOKIE, USED]
    assert all("max-age=0" in attributes(line) for line in out.headers.get_list("set-cookie"))


def test_a_device_she_leaves_unused_for_over_a_month_is_asked_and_its_form_is_not_saved(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=12))
        assert page_of(device) == 200
        moment.later(MONTH)
        still_in = device.get(CALL).status_code
        moment.later(timedelta(seconds=1))
        asked = device.get(HER_PAGE, headers=PAGE_HEADERS)
        form = device.post(REPORT, data=DONE, headers=PAGE_HEADERS)
        reports = state_of(device).project_state.student_reports(ESSAY_ID)

    assert still_in == 200
    assert (asked.status_code, names_set(asked)) == (303, [])
    assert (form.status_code, form.headers["location"]) == (303, "/sign-in?unsaved=1")
    assert reports == []


def test_a_form_of_hers_counts_as_use_and_a_call_from_a_script_does_not(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=29))
        call = device.get(CALL)
        posted_call = device.post("/student/help-requests", data={"note": "hi"})
        moment.later(timedelta(days=1, seconds=1))
        ended_for_calls = device.get(CALL)
        ended_for_pages = page_of(device)
    second = tmp_path / "second"
    second.mkdir()
    with client_for(signed_in_household(second)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=29))
        form = device.post(REPORT, data=DONE, headers=PAGE_HEADERS)
        moment.later(timedelta(days=29))
        refused = device.get("/parent", headers=PAGE_HEADERS)
        moment.later(timedelta(days=29))
        after_both = page_of(device)
        reports = state_of(device).project_state.student_reports(ESSAY_ID)

    assert (call.status_code, names_set(call)) == (200, [])
    assert (posted_call.status_code, names_set(posted_call)) == (422, [])
    assert (ended_for_calls.status_code, ended_for_pages) == (401, 303)
    assert (form.status_code, names_set(form)) == (303, [USED])
    assert [report.status for report in reports] == ["done"]
    # The page that tells her a parent's page is not hers is an answer to her too.
    assert (refused.status_code, names_set(refused)) == (403, [USED])
    assert after_both == 200


def test_sign_out_clears_both_cookies_and_only_the_sign_in_cookie_when_that_is_all_it_has(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        plain = device.post("/sign-out")
        signed_in(device, HERS)
        moment.later(timedelta(days=3))
        assert page_of(device) == 200
        assert set(device.cookies.keys()) == {HOUSEHOLD_COOKIE, USED}
        both = device.post("/sign-out")
        left = set(device.cookies.keys())
        after = page_of(device)

    assert names_set(plain) == [HOUSEHOLD_COOKIE]
    assert names_set(both) == [HOUSEHOLD_COOKIE, USED]
    for line in both.headers.get_list("set-cookie"):
        assert {"max-age=0", "path=/", "samesite=lax"} <= attributes(line)
        assert "secure" not in attributes(line)
    assert left == set()
    assert after == 303


# ----------------------------------------------------------------- an answer that is late


def test_an_answer_that_arrives_after_sign_out_leaves_the_device_signed_out(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=3))
        late_page = in_flight(device, HER_PAGE)
        late_form = in_flight(device, REPORT, form=DONE)
        out = device.post("/sign-out")
        assert set(device.cookies.keys()) == set()
        arrives(device, late_page)
        arrives(device, late_form)
        held = set(device.cookies.keys())
        page = device.get(HER_PAGE, headers=PAGE_HEADERS)
        call = device.get(CALL)
        form = device.post(REPORT, data=DONE, headers=PAGE_HEADERS)
        moment.later(timedelta(days=1))
        later = device.get(HER_PAGE, headers=PAGE_HEADERS)

    assert (names_set(late_page), names_set(late_form)) == ([USED], [USED])
    assert names_set(out) == [HOUSEHOLD_COOKIE]
    # The late answers left the last-used cookie behind and nothing else: nobody is signed in.
    assert held == {USED}
    assert (page.status_code, call.status_code, later.status_code) == (303, 401, 303)
    assert page.headers["location"].startswith("/sign-in?next=")
    assert (form.status_code, form.headers["location"]) == (303, "/sign-in?unsaved=1")
    for answer in (page, call, form, later):
        assert names_set(answer) == []


def test_an_answer_that_arrives_after_a_parent_signs_in_leaves_the_parent_signed_in(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=3))
        late = in_flight(device, HER_PAGE)
        device.post("/sign-out")
        moment.later(timedelta(seconds=30))
        signed_in(device, THEIRS)
        theirs = device.cookies[HOUSEHOLD_COOKIE]
        arrives(device, late)
        family = device.get("/parent", headers=PAGE_HEADERS)
        week = device.get(HER_PAGE, headers=PAGE_HEADERS)
        as_her = device.post(REPORT, data=DONE, headers=PAGE_HEADERS)
        held = dict(device.cookies.items())
        moment.at = START + timedelta(days=3, seconds=30) + MONTH
        at_the_month = device.get("/parent", headers=PAGE_HEADERS)
        moment.later(timedelta(seconds=1))
        past_the_month = device.get("/parent", headers=PAGE_HEADERS)
        reports = state_of(device).project_state.student_reports(ESSAY_ID)

    assert names_set(late) == [USED]
    assert theirs.startswith(f"{Principal.PARENT.value}:")
    assert held == {HOUSEHOLD_COOKIE: theirs, USED: late.cookies[USED]}
    assert (family.status_code, week.status_code) == (200, 200)
    assert "<h1>Family review</h1>" in family.text
    # The device is a parent's: her form is refused as a parent's press, and nothing is saved.
    assert as_her.status_code == 403
    assert reports == []
    for answer in (family, week, as_her, at_the_month, past_the_month):
        assert names_set(answer) == []
    # Her late cookie gives the parent's sign-in not a second past its month.
    assert (at_the_month.status_code, past_the_month.status_code) == (200, 303)


def test_an_answer_that_arrives_after_she_signs_in_again_leaves_the_new_sign_in_standing(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        first = device.cookies[HOUSEHOLD_COOKIE]
        moment.later(timedelta(days=3))
        late = in_flight(device, HER_PAGE)
        device.post("/sign-out")
        moment.later(timedelta(seconds=30))
        signed_in(device, HERS)
        second = device.cookies[HOUSEHOLD_COOKIE]
        again = START + timedelta(days=3, seconds=30)
        arrives(device, late)
        week = device.get(HER_PAGE, headers=PAGE_HEADERS)
        held = dict(device.cookies.items())
        key = keys_of(device)[Principal.STUDENT]
        # A month after the new sign-in, unused: the late cookie was for the first sign-in
        # and stretches nothing. Calls from a script show the edge and write nothing.
        moment.at = again + MONTH
        at_the_month = device.get(CALL).status_code
        moment.later(timedelta(seconds=1))
        past_the_month = device.get(CALL).status_code

        # Used again, the device gets a value for the sign-in it holds, and that one renews.
        moment.at = again + timedelta(days=29)
        used_again = device.get(HER_PAGE, headers=PAGE_HEADERS)
        replaced = device.cookies[USED]
        moment.at = again + timedelta(days=58)
        renewed = page_of(device)

    late_value = late.cookies[USED]
    assert (used_again.status_code, names_set(used_again)) == (200, [USED])
    assert replaced == used_value(second, key, again + timedelta(days=29))
    assert renewed == 200
    assert first != second
    assert held == {HOUSEHOLD_COOKIE: second, USED: late_value}
    assert (week.status_code, names_set(week)) == (200, [])
    assert read_used(late_value, first, key, again) is not None
    assert read_used(late_value, second, key, again) is None
    assert (at_the_month, past_the_month) == (200, 401)


def test_no_answer_but_the_sign_in_and_sign_out_sets_the_sign_in_cookie(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    def asked(device: TestClient) -> dict[str, Response]:
        return {
            "her week": device.get(HER_PAGE, headers=PAGE_HEADERS),
            "the bare address": device.get("/", headers=PAGE_HEADERS),
            "a parent's page": device.get("/parent", headers=PAGE_HEADERS),
            "a form": device.post(REPORT, data=DONE, headers=PAGE_HEADERS),
            "a call": device.get(CALL),
            "a posted call": device.post("/student/help-requests", data={"note": "hi"}),
            "the sign-in page": device.get("/sign-in", headers=PAGE_HEADERS),
            "a wrong passphrase": device.post(
                "/sign-in", data={"passphrase": "no"}, headers=PAGE_HEADERS
            ),
            "the stylesheet": device.get("/static/blossom.css"),
            "no such page": device.get("/student/no-such-page", headers=PAGE_HEADERS),
        }

    sets: dict[str, list[str]] = {}
    with client_for(signed_in_household(tmp_path)) as device:
        for who, passphrase in (("her", HERS), ("a parent", THEIRS)):
            came_in = device.post("/sign-in", data={"passphrase": passphrase})
            sets[f"{who}: the sign-in"] = names_set(came_in)
            for step in (timedelta(0), timedelta(days=3), timedelta(days=40)):
                moment.later(step)
                for name, answer in asked(device).items():
                    sets[f"{who}, {step.days} days on: {name}"] = names_set(answer)
            device.post("/sign-in", data={"passphrase": passphrase})
            sets[f"{who}: sign out"] = names_set(device.post("/sign-out"))

    setters = {name for name, names in sets.items() if HOUSEHOLD_COOKIE in names}
    assert setters == {
        "her: the sign-in",
        "her: sign out",
        "a parent: the sign-in",
        "a parent: sign out",
    }
    assert {name for name, names in sets.items() if USED in names and "a parent" in name} == set()
    written = {name for name, names in sets.items() if names == [USED]}
    assert written == {"her, 3 days on: her week"}
    assert len(sets) == 64


# ------------------------------------------------------------------ the two people apart


def test_a_parents_sign_in_lasts_a_month_from_the_day_it_was_made_and_gets_no_second_cookie(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=3))
        assert page_of(device) == 200
        hers_used = device.cookies[USED]
        device.cookies.delete(HOUSEHOLD_COOKIE)
        came_in = device.post("/sign-in", data={"passphrase": THEIRS})
        token = device.cookies[HOUSEHOLD_COOKIE]
        key = keys_of(device)[Principal.PARENT]
        seen: list[tuple[int, list[str]]] = []
        for day in (1, 15, 29):
            moment.at = START + timedelta(days=3 + day)
            for path in ("/parent", HER_PAGE):
                asked = device.get(path, headers=PAGE_HEADERS)
                seen.append((asked.status_code, names_set(asked)))
        moment.at = START + timedelta(days=3) + MONTH
        at_the_month = page_of(device, "/parent")
        moment.later(timedelta(seconds=1))
        past_the_month = page_of(device, "/parent")
        device.cookies.set(USED, used_value(token, key, moment.at))
        with_a_value_of_its_own = page_of(device, "/parent")

    assert names_set(came_in) == [HOUSEHOLD_COOKIE]
    assert attributes(came_in.headers["set-cookie"]) == {
        "httponly",
        f"max-age={SESSION_SECONDS}",
        "path=/",
        "samesite=lax",
    }
    assert SESSION_SECONDS == 30 * 24 * 60 * 60
    assert hers_used
    assert seen == [(200, [])] * 6
    assert (at_the_month, past_the_month, with_a_value_of_its_own) == (200, 303, 303)


def test_a_changed_passphrase_ends_her_sign_in_and_its_last_used_value_together(
    tmp_path: pathlib.Path, moment: Moment
) -> None:
    with client_for(signed_in_household(tmp_path)) as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=20))
        assert page_of(device) == 200
        moment.later(timedelta(days=20))
        assert page_of(device) == 200
        hers = dict(device.cookies.items())
        device.cookies.clear()
        signed_in(device, THEIRS)
        theirs = dict(device.cookies.items())
    with client_for(changed_settings(tmp_path)) as device:
        device.cookies.update(hers)
        her_page = device.get(HER_PAGE, headers=PAGE_HEADERS)
        her_call = device.get(CALL)
        device.cookies.clear()
        device.cookies.update(theirs)
        their_page = page_of(device, "/parent")
    with client_for(signed_in_household(tmp_path)) as device:
        device.cookies.update(hers)
        put_back = page_of(device)

    assert set(hers) == {HOUSEHOLD_COOKIE, USED}
    assert (her_page.status_code, her_call.status_code) == (303, 401)
    assert names_set(her_page) == []
    assert their_page == 200
    assert put_back == 200


def changed_settings(tmp_path: pathlib.Path) -> Settings:
    """The household under ``tmp_path`` with her passphrase changed and a parent's kept."""
    return fixture_settings(
        **{
            "BLOSSOM_TODAY": "2026-08-19",
            "BLOSSOM_DATABASE_PATH": str(tmp_path / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(tmp_path / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(tmp_path / "traces.sqlite3"),
            STUDENT_PASSPHRASE_VARIABLE: "a new phrase for her alone",
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
        }
    )


# ------------------------------------------------------------------------ a trial copy


def trial_copy() -> TestClient:
    """A device on a check-in trial copy, reached over HTTPS as the copy requires."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": "2026-12-14",
        }
    )
    assert (settings.sign_in_cookie, settings.last_used_cookie) == (TRIAL_COOKIE, TRIAL_USED)
    return TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )


def test_on_a_trial_copy_the_cookie_keeps_the_prefix_and_an_ended_sign_in_stays_ended(
    moment: Moment,
) -> None:
    assert fixture_settings().last_used_cookie == USED
    with trial_copy() as device:
        signed_in(device, HERS)
        moment.later(timedelta(days=3))
        used = device.get(HER_PAGE, headers=PAGE_HEADERS)
        moment.later(timedelta(days=22))
        assert page_of(device) == 200
        moment.later(timedelta(days=20))
        past_its_month = page_of(device)
        store = state_of(device).check_in
        assert store is not None
        store.end_her_sign_ins(START + timedelta(seconds=5))
        ended = device.get(HER_PAGE, headers=PAGE_HEADERS)
        held = set(device.cookies.keys())
        out = device.post("/sign-out")

    assert (used.status_code, names_set(used)) == (200, [TRIAL_USED])
    assert attributes(used.headers["set-cookie"]) == {
        "httponly",
        f"max-age={SESSION_SECONDS}",
        "path=/",
        "samesite=lax",
        "secure",
    }
    assert past_its_month == 200
    # Ended by the trial page: the sign-in was made before the cutoff, so its use since
    # counts for nothing.
    assert (ended.status_code, names_set(ended)) == (303, [])
    assert held == {TRIAL_COOKIE, TRIAL_USED}
    assert names_set(out) == [TRIAL_COOKIE, TRIAL_USED]
    for line in out.headers.get_list("set-cookie"):
        assert {"max-age=0", "path=/", "secure"} <= attributes(line)
