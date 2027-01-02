# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for ``BLOSSOM_CHECK_IN``, the switch that serves the homework check-in on a
household's own server: off, nothing of the check-in is mounted, stored or served; on, her
pages are served with the household's cookie and a transport that sends nothing, and none
of the trial's page; the sign-in cookie is marked secure by how the request arrived; and
a reminder opens the check-in list, which a sign-in returns to."""

import logging
import pathlib
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from urllib.parse import quote

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from blossom import web_push
from blossom.app import create_app
from blossom.household import COOKIE, HouseholdGate
from blossom.routes import check_in as routes
from blossom.routes import check_in_trial_page as trial_page
from blossom.routes import student
from blossom.routes.household import cookie_secure
from blossom.settings import Settings
from blossom.stores.check_in import CheckInStore
from blossom.stores.check_in_saves import CheckInSaves
from blossom.stores.paths import TEST_COPY_MARKER
from blossom.stores.project_state import Assignment
from blossom.web_push import StandInTransport
from tests.support import (
    FIXTURE_TIMEZONE,
    HERS,
    THEIRS,
    SetClock,
    state_of,
    store_of,
    with_real_clock,
)

SWITCH = "BLOSSOM_CHECK_IN"
TRIAL = "BLOSSOM_CHECK_IN_TRIAL"
ADDRESS = "BLOSSOM_CHECK_IN_ADDRESS"
PLAIN = "http://testserver"
"""A household's home network: plain HTTP."""
SECURE = "https://testserver"
"""The same server reached over HTTPS."""
PAGE = {"Accept": "text/html"}
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
SIGNED = re.compile(
    r"blossom_household=(?:STUDENT|PARENT):\d+:[0-9a-f]{64}; "
    r"HttpOnly; Max-Age=34560000; Path=/; SameSite=lax"
)
"""Her sign-in cookie as a household's server sets it over plain HTTP, whole: kept by the
browser for 400 days, while the server ends her sign-in after a month without use."""
CLEARED = re.compile(
    r'blossom_household=""; '
    r"expires=[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT; "
    r"Max-Age=0; Path=/; SameSite=lax"
)
"""The header that clears it over plain HTTP, whole."""
TEST_CLIENT_LOGGER = "httpx2"
"""The logger of the client these tests send requests with. Its lines are the test device's
own record of each address it asked for, not the server's."""
CHECK_IN_ADDRESSES = (
    ("GET", HOME, "/student/no-such-page"),
    ("GET", routes.STATUS, "/student/no-such-page/status"),
    ("GET", routes.SCRIPT, "/student/no-such-page/script.js"),
    ("GET", routes.STYLE, "/student/no-such-page/style.css"),
    ("GET", f"{routes.CARD}/assignment-made-up-fractions", "/student/no-such-page/homework/one"),
    ("POST", routes.SAVE_ACTION, "/student/no-such-page/save"),
    ("POST", routes.FINISH_ACTION, "/student/no-such-page/finish"),
    ("POST", f"{HOME}/remind", "/student/no-such-page/remind"),
    ("POST", f"{HOME}/stop", "/student/no-such-page/stop"),
    ("POST", f"{HOME}/test", "/student/no-such-page/test"),
    ("GET", "/parent/check-in", "/parent/no-such-page"),
    ("POST", "/parent/check-in", "/parent/no-such-page"),
    ("GET", routes.SIGN_IN_ACTION, "/sign-in/no-such-page"),
    ("POST", routes.SIGN_IN_ACTION, "/sign-in/no-such-page"),
)
"""Each address of the check-in, with an address beside it that nothing answers."""
TRIAL_ADDRESSES = (
    ("GET", trial_page.PAGE),
    ("POST", f"{trial_page.PAGE}/send"),
    ("POST", f"{trial_page.PAGE}/end-sign-ins"),
    ("POST", f"{trial_page.PAGE}/clear-today"),
    ("POST", f"{trial_page.PAGE}/drop-next"),
    ("POST", f"{trial_page.PAGE}/add-assignment"),
)
"""The trial page and each of its controls."""
MATH = Assignment(
    assignment_id="assignment-made-up-fractions",
    course="Math",
    title="Fractions practice sheet",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)
HISTORY = Assignment(
    assignment_id="assignment-made-up-timeline",
    course="History",
    title="Bronze age timeline",
    due_date=date(2026, 12, 15),
    dependencies=[],
    reported_submission_status="not_started",
)


def household(folder: pathlib.Path, **more: str) -> Settings:
    """Settings read the way a household's server reads them, with no fixture and no sample
    marker, the sign-in on and its three files under ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    return Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            **more,
        }
    )


def switched_on(folder: pathlib.Path, **more: str) -> Settings:
    """A household's settings with the check-in on and the address its reminders open."""
    return household(folder, **{SWITCH: "yes", ADDRESS: SECURE, **more})


def device(settings: Settings) -> TestClient:
    """A device with no sign-in on a server with these settings. No redirect is followed."""
    return TestClient(create_app(settings), base_url=PLAIN, follow_redirects=False)


def asked(client: TestClient, method: str, path: str, *, over: str = PLAIN) -> object:
    """One request for a page, or one form's press, from the server's own origin."""
    data = {"passphrase": HERS} if method == "POST" and path.startswith("/sign-in/") else None
    return client.request(method, f"{over}{path}", data=data, headers={**PAGE, "Origin": over})


def came_in(client: TestClient, passphrase: str = HERS, *, over: str = PLAIN) -> str:
    """Sign in on this device, with no sign-in before, and give the cookie header set."""
    client.cookies.clear()
    answer = client.post(
        f"{over}/sign-in", data={"passphrase": passphrase}, headers={"Origin": over}
    )
    assert answer.status_code == 303, answer.text
    assert len(answer.headers.get_list("set-cookie")) == 1
    return answer.headers["set-cookie"]


def went_out(client: TestClient, *, over: str = PLAIN) -> str:
    """Sign out on this device, and give the cookie header set."""
    answer = client.post(f"{over}/sign-out", headers={"Origin": over})
    assert answer.status_code == 303, answer.text
    assert len(answer.headers.get_list("set-cookie")) == 1
    return answer.headers["set-cookie"]


def same(first: object, second: object) -> bool:
    """Whether two answers have one status, one kind of content and one body."""
    return (
        first.status_code,  # type: ignore[attr-defined]
        first.headers.get("content-type"),  # type: ignore[attr-defined]
        first.content,  # type: ignore[attr-defined]
    ) == (
        second.status_code,  # type: ignore[attr-defined]
        second.headers.get("content-type"),  # type: ignore[attr-defined]
        second.content,  # type: ignore[attr-defined]
    )


def sent_to(answer: object, asked_for: str) -> str | None:
    """Where an answer sends the browser, with the address that was asked for, as the
    sign-in's way back spells it, put as ``<asked>``; ``None`` when it sends it nowhere."""
    location: str | None = answer.headers.get("location")  # type: ignore[attr-defined]
    return None if location is None else location.replace(quote(asked_for, safe=""), "<asked>")


class _Forms(HTMLParser):
    """Reads each form of a page: where it goes, and what it would send as it stands."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[str, dict[str, str]]] = []
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append((given.get("action", ""), {}))
            self._inside = True
        elif tag == "input" and self._inside and "name" in given:
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                self.forms[-1][1][given["name"]] = given.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False


def form_to(page: str, action: str) -> dict[str, str]:
    """What the one form of a page that goes to ``action`` would send."""
    reader = _Forms()
    reader.feed(page)
    found = [sent for where, sent in reader.forms if where == action]
    assert len(found) == 1, (action, [where for where, _ in reader.forms])
    return found[0]


def tables(settings: Settings) -> set[str]:
    """Every table in the household's database file."""
    with sqlite3.connect(settings.database_path) as raw:
        return {str(name) for (name,) in raw.execute("SELECT name FROM sqlite_master")}


@pytest.fixture(scope="module")
def off(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """A running household server with the switch off, one for the module."""
    with device(household(tmp_path_factory.mktemp("off"))) as client:
        yield client


@pytest.fixture(scope="module")
def on(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """A running household server with the switch on, one for the module."""
    with device(switched_on(tmp_path_factory.mktemp("on"))) as client:
        yield client


def test_the_switch_is_off_unless_it_is_set_and_reads_yes_or_no(tmp_path: pathlib.Path) -> None:
    assert household(tmp_path).check_in is False
    assert household(tmp_path, **{SWITCH: " "}).check_in is False
    assert household(tmp_path, **{SWITCH: "off"}).check_in is False
    assert switched_on(tmp_path).check_in is True
    with pytest.raises(ValueError, match=f"^{SWITCH} must be yes or no"):
        household(tmp_path, **{SWITCH: "maybe"})


def test_off_the_address_beside_the_switch_is_not_read(tmp_path: pathlib.Path) -> None:
    settings = household(tmp_path, **{ADDRESS: "http://elsewhere.example"})
    assert (settings.check_in, settings.check_in_served) == (False, False)
    assert settings.check_in_address is None


def test_on_it_needs_both_passphrases_and_says_so_by_name() -> None:
    with pytest.raises(ValueError, match=f"^{SWITCH} needs BLOSSOM_STUDENT_PASSPHRASE and"):
        Settings.from_environment(
            {"BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE, SWITCH: "yes", ADDRESS: SECURE}
        )


@pytest.mark.parametrize(
    "given",
    [None, "", "http://blossom.example.test", "https://blossom.example.test/student", "blossom"],
)
def test_on_it_needs_the_https_address_reminders_open(
    tmp_path: pathlib.Path, given: str | None
) -> None:
    address = {} if given is None else {ADDRESS: given}
    with pytest.raises(ValueError, match=f"^{SWITCH} needs {ADDRESS} set to the https"):
        household(tmp_path, **{SWITCH: "yes", **address})


def test_on_it_takes_an_https_address_with_or_without_a_port(tmp_path: pathlib.Path) -> None:
    for given in ("https://blossom.example.test", "https://blossom.example.test:8443"):
        assert switched_on(tmp_path, **{ADDRESS: f" {given} "}).check_in_address == given


def test_it_is_refused_beside_the_trial(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match=f"^{SWITCH} cannot be on beside {TRIAL}"):
        switched_on(tmp_path, **{TRIAL: "yes", "BLOSSOM_SAMPLE": "yes"})


def test_it_is_allowed_on_a_sample_and_on_a_test_copy(tmp_path: pathlib.Path) -> None:
    assert switched_on(tmp_path, BLOSSOM_TEST_COPY="yes").check_in is True
    sample = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_SAMPLE": "yes",
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            SWITCH: "yes",
            ADDRESS: SECURE,
        }
    )
    assert (sample.check_in, sample.sample) == (True, True)


def test_on_the_push_setting_and_its_contact_are_not_read(tmp_path: pathlib.Path) -> None:
    settings = switched_on(
        tmp_path,
        BLOSSOM_CHECK_IN_PUSH="apple",
        BLOSSOM_CHECK_IN_CONTACT="mailto:someone@blossom.example.test",
    )
    assert (settings.check_in_push, settings.check_in_contact) == ("stand-in", None)
    assert switched_on(tmp_path, BLOSSOM_CHECK_IN_PUSH="somewhere").check_in_push == "stand-in"


def test_on_the_cookie_is_the_households_and_the_trial_is_off(tmp_path: pathlib.Path) -> None:
    settings = switched_on(tmp_path)
    assert (settings.check_in_trial, settings.check_in_served) == (False, True)
    assert (settings.sign_in_cookie, settings.sign_in_cookie_secure) == (COOKIE, False)


def test_off_no_table_of_the_check_in_is_made_by_a_start_and_a_round_of_requests(
    off: TestClient,
) -> None:
    came_in(off)
    for method, address, _ in CHECK_IN_ADDRESSES:
        asked(off, method, address)
    assert asked(off, "GET", WEEK).status_code == 200  # type: ignore[attr-defined]
    state = state_of(off)
    assert (state.check_in, state.push_transport, state.push_key) == (None, None, None)
    names = tables(state.settings)
    assert "student_reports" in names
    assert {name for name in names if "check_in" in name} == set()


@pytest.mark.parametrize("who", [HERS, THEIRS, None], ids=["her", "a parent", "no sign-in"])
def test_off_each_address_of_the_check_in_answers_as_an_unknown_one(
    off: TestClient, who: str | None
) -> None:
    off.cookies.clear()
    if who is not None:
        came_in(off, who)
    for method, address, unknown in CHECK_IN_ADDRESSES:
        answer, missing = asked(off, method, address), asked(off, method, unknown)
        assert same(answer, missing), (method, address)
        assert sent_to(answer, address) == sent_to(missing, unknown), address
    if who is THEIRS:
        gone = asked(off, "GET", HOME)
        assert (gone.status_code, gone.json()) == (404, {"detail": "Not Found"})  # type: ignore[attr-defined]


def test_off_her_week_has_no_check_in_card_and_no_script_of_it(off: TestClient) -> None:
    came_in(off)
    week = asked(off, "GET", f"{WEEK}?check_in=open")
    text: str = week.text  # type: ignore[attr-defined]
    assert week.status_code == 200  # type: ignore[attr-defined]
    assert getattr(off.app.state, student.CHECK_IN_PAGE, None) is None  # type: ignore[attr-defined]
    for mark in (routes.SCRIPT, routes.STYLE, HOME, "check-in", "data-status", "Reminders"):
        assert mark not in text, mark


def test_on_her_pages_the_status_the_script_and_the_style_answer(on: TestClient) -> None:
    came_in(on)
    for address in (HOME, routes.STATUS, routes.SCRIPT, routes.STYLE, f"{WEEK}?check_in=open"):
        assert asked(on, "GET", address).status_code == 200, address  # type: ignore[attr-defined]
    week: str = asked(on, "GET", WEEK).text  # type: ignore[attr-defined]
    assert routes.SCRIPT in week
    assert getattr(on.app.state, student.CHECK_IN_PAGE) is routes.her_week  # type: ignore[attr-defined]
    state = state_of(on)
    assert isinstance(state.check_in, CheckInStore)
    assert {"check_in_days", "check_in_device"} <= tables(state.settings)


@pytest.mark.parametrize("who", [HERS, THEIRS, None], ids=["her", "a parent", "no sign-in"])
def test_on_the_trial_page_and_its_controls_answer_as_an_unknown_address(
    on: TestClient, who: str | None
) -> None:
    on.cookies.clear()
    if who is not None:
        came_in(on, who)
    for method, address in TRIAL_ADDRESSES:
        unknown = address.replace(trial_page.PAGE, "/parent/no-such-page")
        answer, missing = asked(on, method, address), asked(on, method, unknown)
        assert same(answer, missing), (method, address)
        assert sent_to(answer, address) == sent_to(missing, unknown), address
    if who is THEIRS:
        gone = asked(on, "GET", trial_page.PAGE)
        assert (gone.status_code, gone.json()) == (404, {"detail": "Not Found"})  # type: ignore[attr-defined]


def test_on_the_transport_is_the_stand_in_whatever_the_settings_name(
    on: TestClient, tmp_path: pathlib.Path
) -> None:
    assert type(state_of(on).push_transport) is StandInTransport
    named = Settings(
        fixture_path=None,
        database_path=tmp_path / "blossom.sqlite3",
        checkpoint_path=tmp_path / "checkpoints.sqlite3",
        trace_path=tmp_path / "traces.sqlite3",
        timezone_key=FIXTURE_TIMEZONE,
        student_passphrase=HERS,
        parent_passphrase=THEIRS,
        check_in=True,
        check_in_address=SECURE,
        check_in_push="apple",
        check_in_contact="mailto:someone@blossom.example.test",
    )
    with device(named) as client:
        assert type(state_of(client).push_transport) is StandInTransport


def test_on_a_press_with_no_sign_in_is_answered_with_the_page_that_keeps_its_fields(
    on: TestClient,
) -> None:
    on.cookies.clear()
    form = {"day": TODAY.isoformat(), "rows": "[]"}
    kept = on.post(routes.FINISH_ACTION, data=form, headers={**PAGE, "Origin": PLAIN})
    assert kept.status_code == 401
    assert form_to(kept.text, routes.SIGN_IN_ACTION)["day"] == TODAY.isoformat()


def test_on_ending_her_sign_ins_stays_the_trials(on: TestClient) -> None:
    gate = HouseholdGate(on.app, settings=state_of(on).settings)
    request = Request({"type": "http", "app": on.app, "headers": []})
    assert gate.ended_before(request) is None


@pytest.mark.parametrize("switch", ["off", "on"])
def test_over_plain_http_the_cookie_is_set_and_cleared_with_no_secure_mark(
    switch: str, request: pytest.FixtureRequest
) -> None:
    client: TestClient = request.getfixturevalue(switch)
    assert SIGNED.fullmatch(came_in(client))
    assert CLEARED.fullmatch(went_out(client))


@pytest.mark.parametrize("switch", ["off", "on"])
def test_over_https_the_cookie_is_set_and_cleared_with_the_secure_mark(
    switch: str, request: pytest.FixtureRequest
) -> None:
    client: TestClient = request.getfixturevalue(switch)
    line = came_in(client, over=SECURE)
    assert line.endswith("; Secure")
    assert SIGNED.fullmatch(line.removesuffix("; Secure"))
    gone = went_out(client, over=SECURE)
    assert gone.endswith("; Secure")
    assert CLEARED.fullmatch(gone.removesuffix("; Secure"))


@pytest.mark.parametrize(
    ("scheme", "trial", "secure"),
    [("http", False, False), ("https", False, True), ("http", True, True), ("https", True, True)],
)
def test_the_cookie_is_secure_over_https_or_under_the_trial(
    scheme: str, trial: bool, secure: bool
) -> None:
    settings = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            **({TRIAL: "yes", "BLOSSOM_SAMPLE": "yes", ADDRESS: SECURE} if trial else {}),
        }
    )
    arrived = Request(
        {"type": "http", "scheme": scheme, "server": ("testserver", 80), "path": "/", "headers": []}
    )
    assert cookie_secure(arrived, settings) is secure


def test_a_reminder_opens_the_check_in_list() -> None:
    assert web_push.CHECK_IN_PATH == HOME == routes.HOME
    opens = web_push.check_in_address("https://blossom.example.test:8443")
    assert opens == "https://blossom.example.test:8443/student/check-in"


@pytest.mark.parametrize("over", [PLAIN, SECURE])
def test_the_list_opened_with_no_sign_in_comes_back_after_a_plain_sign_in(
    on: TestClient, over: str
) -> None:
    on.cookies.clear()
    first = asked(on, "GET", HOME, over=over)
    assert first.status_code == 303  # type: ignore[attr-defined]
    way: str = first.headers["location"]  # type: ignore[attr-defined]
    assert way == "/sign-in?next=%2Fstudent%2Fcheck-in"
    page = on.get(f"{over}{way}", headers=PAGE)
    assert page.status_code == 200
    form = form_to(page.text, "/sign-in")
    assert form == {"next": HOME, "passphrase": ""}
    back = on.post(
        f"{over}/sign-in", data={**form, "passphrase": HERS}, headers={**PAGE, "Origin": over}
    )
    assert (back.status_code, back.headers["location"]) == (303, HOME)
    listed = on.get(f"{over}{back.headers['location']}", headers=PAGE)
    assert listed.status_code == 200
    assert 'data-status="' in listed.text


@pytest.mark.parametrize("test_copy", [False, True])
def test_the_household_configuration_over_https_keeps_what_is_hers_out_of_the_log(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, *, test_copy: bool
) -> None:
    folder = tmp_path / "state"
    folder.mkdir()
    more = {}
    if test_copy:
        (folder / TEST_COPY_MARKER).write_text("", encoding="utf-8")
        more = {"BLOSSOM_TEST_COPY": "yes"}
    settings = switched_on(folder, **more)
    assert (settings.sample, settings.test_copy, settings.fixture_path) == (False, test_copy, None)
    with caplog.at_level(logging.DEBUG), device(settings) as client:
        store_of(client).upsert_assignments([MATH, HISTORY])
        with_real_clock(client, SetClock(TODAY, AT_403))
        state = state_of(client)
        assert type(state.push_transport) is StandInTransport
        signing: bytes = client.app.state.check_in_has_key  # type: ignore[attr-defined]

        expired = asked(client, "GET", HOME, over=SECURE)
        assert expired.headers["location"] == "/sign-in?next=%2Fstudent%2Fcheck-in"  # type: ignore[attr-defined]
        back = client.post(
            f"{SECURE}/sign-in",
            data={"passphrase": HERS, "next": HOME},
            headers={**PAGE, "Origin": SECURE},
        )
        assert (back.status_code, back.headers["location"]) == (303, HOME)
        cookie = back.headers["set-cookie"]
        assert cookie.startswith(f"{COOKIE}=")
        assert cookie.endswith("; Secure")

        listed = asked(client, "GET", HOME, over=SECURE)
        assert listed.status_code == 200  # type: ignore[attr-defined]
        assert MATH.title in listed.text  # type: ignore[attr-defined]
        card = asked(client, "GET", f"{routes.CARD}/{HISTORY.assignment_id}", over=SECURE)
        fields = form_to(card.text, routes.PAGE_ACTION)  # type: ignore[attr-defined]
        sent = {**fields, "f": "1", "q": "turned_in", "go": "save"}
        saved = client.post(
            f"{SECURE}{routes.SAVE_ACTION}", data=sent, headers={**PAGE, "Origin": SECURE}
        )
        line_of = f"{HOME}?saved={sent['key']}"
        assert (saved.status_code, saved.headers["location"]) == (303, line_of)
        after = asked(client, "GET", line_of, over=SECURE)
        finished = client.post(
            f"{SECURE}{routes.FINISH_ACTION}",
            data=form_to(after.text, routes.FINISH_ACTION),  # type: ignore[attr-defined]
            headers={**PAGE, "Origin": SECURE},
        )
        assert (finished.status_code, finished.headers["location"]) == (303, HOME)
        assert CheckInSaves(store_of(client)).record(TODAY) is not None

        for method, address in TRIAL_ADDRESSES:
            unknown = address.replace(trial_page.PAGE, "/parent/no-such-page")
            assert same(
                asked(client, method, address, over=SECURE),
                asked(client, method, unknown, over=SECURE),
            ), address
        push_key = state.push_key
        assert push_key
    held = (
        HERS,
        THEIRS,
        MATH.title,
        HISTORY.title,
        sent["key"],
        push_key,
        signing.hex(),
        cookie.split(";")[0].split("=", 1)[1].strip('"'),
    )
    served = [record for record in caplog.records if record.name != TEST_CLIENT_LOGGER]
    assert served
    for record in served:
        line = record.getMessage()
        for secret in held:
            assert secret not in line, record.name
