# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in trial page: what a parent reads on it, what each press of it does,
who may reach it, what it keeps off the page and out of the log, and that none of it is
there with the trial off."""

import base64
import dataclasses
import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from html import unescape

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.check_in import todays_check_in
from blossom.clock import Clock
from blossom.dependencies import STATE_ATTRIBUTE, ApplicationState
from blossom.household import issue
from blossom.noticing import Everything
from blossom.principals import Principal
from blossom.routes import check_in as routes
from blossom.routes import check_in_trial_page as trial_page
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in import CheckInStore, device_id_of
from blossom.stores.project_state import Assignment
from blossom.web_push import ApplePushTransport, StandInTransport
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    control_names,
    fixture_clock,
    fixture_settings,
    hidden,
    names_without_their_words,
    signed_in,
    state_of,
    store_of,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 8, 19)
"""A Wednesday: a school day, and the day the fixtures are pinned to."""
YESTERDAY = date(2026, 8, 18)
FOUR_O_CLOCK = datetime(2026, 8, 19, 20, 0, tzinfo=UTC)
"""Four in the afternoon in the fixtures' zone."""
LAST_NIGHT = datetime(2026, 8, 18, 20, 0, tzinfo=UTC)
SIMULATED_SAID = "Simulated: nothing was sent to Apple, and no reminder will arrive."
SIMULATED_NOW = (
    "Simulated: this copy sends nothing to Apple. "
    "Reminders and tests are only recorded here, and no device will show one."
)
APPLES_NOW = "Real sends: this copy hands reminders and tests to Apple for the enrolled device."
TRIAL = "/parent/check-in-trial"
PRESSES = (
    f"{TRIAL}/send",
    f"{TRIAL}/end-sign-ins",
    f"{TRIAL}/clear-today",
    f"{TRIAL}/drop-next",
    f"{TRIAL}/add-assignment",
)
"""Every address a button of the trial page posts to."""
WEEK = "/student/due-this-week"
UNFOLDED = f"{WEEK}?check_in=open"
REVIEW = "/student/check-in/review"
STATUS = "/student/check-in/status"
SUBSCRIPTION_PATH = "/MadeUpSubscriptionSentinel7"
ENDPOINT = f"https://web.push.apple.com{SUBSCRIPTION_PATH}"
"""A made-up address on the one push host the trial accepts. Nothing is ever sent to it."""
AUTH = "c2VudGluZWwtYXV0aC0wMQ"
"""Sixteen made-up octets, ``sentinel-auth-01``, as a subscription writes them."""
OPEN = "open: no update today and not reviewed"
UNREADABLE = "open: her updates can't be read"
DONE = "settled: done"
UPDATED = "settled: updated today"
REVIEWED = "settled: reviewed today"
HEADINGS = (
    "Enrolled device",
    "Open now",
    "Today's acknowledgments",
    "Reminder",
    "Status refreshes",
    "Tester actions",
)
"""The page's sections, in the order it shows them."""


def made_up_key() -> str:
    """A made-up device's public key as a subscription writes it: a point on the curve."""
    numbers = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    point = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    return base64.urlsafe_b64encode(point).rstrip(b"=").decode("ascii")


P256DH = made_up_key()


def work(name: str, title: str) -> Assignment:
    """One made-up assignment of Wren's, due today."""
    return Assignment(
        assignment_id=name,
        course="Art",
        title=title,
        due_date=TODAY,
        dependencies=[],
        reported_submission_status="not_started",
    )


SKETCH = work("assignment-made-up-sketch", "Sketch sentinel of a fern")
COLLAGE = work("assignment-made-up-collage", "Leaf collage")
POSTER = work("assignment-made-up-poster", "Color wheel poster")
MOBILE = work("assignment-made-up-mobile", "Paper mobile")
PRINT = work("assignment-made-up-print", "Potato print")


def device(app: object, passphrase: str | None) -> TestClient:
    """One more device on a running trial copy, signed in with ``passphrase`` unless none."""
    client = TestClient(
        app,  # type: ignore[arg-type]
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    if passphrase is not None:
        signed_in(client, passphrase)
    return client


@contextmanager
def running(real_clock: Clock | None = None) -> Iterator[TestClient]:
    """A running trial copy on the pinned school day, with a parent signed in."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    with device(create_app(settings, real_clock=real_clock), None) as client:
        signed_in(client, THEIRS)
        yield client


@pytest.fixture
def parent() -> Iterator[TestClient]:
    """A running trial copy whose real time is four in the afternoon, a parent signed in."""
    with running(fixture_clock(FOUR_O_CLOCK)) as client:
        yield client


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running trial copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def stand_in(client: TestClient) -> StandInTransport:
    """The transport a trial copy starts with, which sends nothing."""
    transport = state_of(client).push_transport
    assert isinstance(transport, StandInTransport)
    return transport


def enrolled(client: TestClient) -> None:
    """Enroll the made-up device, as her press keeps one."""
    kept(client).enroll(ENDPOINT, P256DH, AUTH, state_of(client).real_clock.now())


def shown(client: TestClient, address: str = TRIAL) -> str:
    """The trial page as a parent's browser gets it."""
    page = client.get(address, headers=PAGE)
    assert page.status_code == 200, page.text
    return page.text


def section(page: str, heading: str) -> str:
    """The words of one section of the trial page, from its heading to the next."""
    start = page.index(f"<h2>{heading}</h2>")
    end = page.find("<h2>", start + 1)
    return words(page[start : end if end != -1 else page.index("</main>")])


def pressed(client: TestClient, address: str) -> str:
    """Press one button of the trial page and return the page it comes back to."""
    answer = client.post(address, headers=PAGE)
    assert answer.status_code == 303, answer.text
    where = answer.headers["location"]
    assert where.startswith(f"{TRIAL}?")
    return shown(client, where)


def said(page: str) -> list[str]:
    """What the page says a press did: its status lines."""
    main = page.split("<main", 1)[1]
    return [
        words(piece.split("</p>", 1)[0].split(">", 1)[1])
        for piece in main.split('<p class="note" role="status"')[1:]
    ]


def drawn(client: TestClient) -> dict[str, str]:
    """The review form of the check-in as her week draws it unfolded."""
    page = client.get(UNFOLDED, headers=PAGE)
    assert page.status_code == 200, page.text
    form = page.text[page.text.index(f'action="{REVIEW}"') :]
    return {"day": hidden(form, "day"), "shown": unescape(hidden(form, "shown"))}


def on_record(client: TestClient) -> list[Assignment]:
    """Every assignment on record."""
    return routes.read_record(state_of(client)).assignments


def reports_table(client: TestClient) -> list[tuple[object, ...]]:
    """Every row of her reports as the file holds it."""
    connection = sqlite3.connect(state_of(client).settings.database_path)
    try:
        rows: list[tuple[object, ...]] = connection.execute(
            "SELECT * FROM student_reports ORDER BY rowid"
        ).fetchall()
    finally:
        connection.close()
    return rows


def test_with_the_flag_off_the_page_and_every_press_are_missing() -> None:
    settings = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        signed_in(client, THEIRS)
        assert client.get(TRIAL, headers=PAGE).status_code == 404
        for address in PRESSES:
            assert client.post(address).status_code == 404, address
            assert client.get(address).status_code == 404, address


def test_only_a_parent_from_this_origin_reaches_the_page_or_a_press(parent: TestClient) -> None:
    before = len(on_record(parent))
    hers = device(parent.app, HERS)
    refused = hers.get(TRIAL, headers=PAGE)
    assert refused.status_code == 403
    assert "Enrolled device" not in refused.text
    assert hers.get(TRIAL).status_code == 403
    nobody = device(parent.app, None)
    asked = nobody.get(TRIAL, headers=PAGE)
    assert asked.status_code == 303
    assert asked.headers["location"].startswith("/sign-in?next=")
    assert nobody.get(TRIAL).status_code == 401
    for address in PRESSES:
        assert hers.post(address).status_code == 403, address
        assert hers.post(address, headers=PAGE).status_code == 403, address
        assert nobody.post(address).status_code == 401, address
        for origin in ({"Origin": "https://elsewhere.example"}, {}):
            elsewhere = TestClient(
                parent.app, base_url=SECURE_ORIGIN, follow_redirects=False, headers=origin
            )
            elsewhere.cookies = parent.cookies
            assert elsewhere.post(address).status_code == 403, address
    assert len(on_record(parent)) == before
    assert kept(parent).take_drop() is False
    assert kept(parent).sign_ins_end_before() is None
    assert stand_in(parent).sent == []
    assert hers.get(STATUS).status_code == 200


def test_the_page_names_a_device_by_its_host_and_never_by_its_address_or_keys(
    parent: TestClient,
) -> None:
    page = shown(parent)
    assert "<h1>Check-in trial</h1>" in page
    places = [page.index(f"<h2>{heading}</h2>") for heading in HEADINGS]
    assert places == sorted(places)
    assert page.count("<h2>") == len(HEADINGS)
    assert section(page, "Enrolled device") == "Enrolled device No device is enrolled."
    assert "None today." in section(page, "Today's acknowledgments")
    assert "Nothing has been sent." in section(page, "Reminder")
    assert "Kept in memory: a restart clears this list and the drop switch." in section(
        page, "Status refreshes"
    )
    assert "Sign-ins name no device, so this ends all of hers on this copy." in section(
        page, "Tester actions"
    )
    assert said(page) == []
    enrolled(parent)
    page = shown(parent)
    name = device_id_of(ENDPOINT)
    read = section(page, "Enrolled device")
    assert "web.push.apple.com" in read
    assert name[:8] in read
    assert "Wednesday, August 19 at 4:00 PM" in read
    assert "No device is enrolled." not in read
    for secret in (SUBSCRIPTION_PATH, SUBSCRIPTION_PATH.strip("/"), ENDPOINT, P256DH, AUTH, name):
        assert secret not in page, secret
    assert "delivered" not in page.lower()
    assert names_without_their_words(page) == []
    main = page.split("<main", 1)[1].split("</main>", 1)[0]
    buttons = [label for _, label in control_names(main)]
    assert buttons == [
        "Send today's reminder now",
        "End her sign-ins",
        "Clear today's acknowledgments and completion",
        "Drop the next response once",
        "Add one made-up assignment",
    ]
    for address in PRESSES:
        assert f'<form method="post" action="{address}"' in main


def test_each_row_on_todays_list_is_open_or_settled_in_one_of_five_ways(
    parent: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_of(parent)
    store.upsert_assignments([SKETCH, COLLAGE, POSTER, MOBILE, PRINT])
    for item, status, day, at in (
        (COLLAGE, "done", TODAY, FOUR_O_CLOCK),
        (POSTER, "not_yet", TODAY, FOUR_O_CLOCK),
        (MOBILE, "not_yet", YESTERDAY, LAST_NIGHT),
    ):
        store.report_status(
            item.assignment_id,
            status,  # type: ignore[arg-type]
            None,
            expected_head=None,
            now=at,
            today=day,
        )
    stood = store.student_reports(MOBILE.assignment_id)[-1].report_id
    kept(parent).acknowledge(TODAY, [(MOBILE.assignment_id, stood)], FOUR_O_CLOCK)
    read_record = routes.read_record

    def with_one_unreadable(state: ApplicationState) -> Everything:
        everything = read_record(state)
        name = PRINT.assignment_id
        marked = dataclasses.replace(everything.statuses[name], updates_unavailable=True)
        return dataclasses.replace(everything, statuses={**everything.statuses, name: marked})

    monkeypatch.setattr(trial_page, "read_record", with_one_unreadable)
    read = section(shown(parent), "Open now")
    assert read.startswith("Open now Today is Wednesday, August 19, a school day.")
    for item, state in (
        (SKETCH, OPEN),
        (COLLAGE, DONE),
        (POSTER, UPDATED),
        (MOBILE, REVIEWED),
        (PRINT, UNREADABLE),
    ):
        assert f"Art: {item.title} {state}" in read, state
    assert "Not completed today." in read
    assert "Not reminded today." in read
    assert "Badge by the rule: 0." in read
    acknowledged = section(shown(parent), "Today's acknowledgments")
    assert f"{MOBILE.assignment_id}, report {stood}" in acknowledged
    kept(parent).acknowledge(TODAY, [(SKETCH.assignment_id, None)], FOUR_O_CLOCK)
    acknowledged = section(shown(parent), "Today's acknowledgments")
    assert f"{SKETCH.assignment_id}, never reported" in acknowledged
    assert "None today." not in acknowledged


def test_a_send_press_applies_the_rule_and_says_what_came_of_it(parent: TestClient) -> None:
    store_of(parent).upsert_assignments([SKETCH])
    enrolled(parent)
    hers = device(parent.app, HERS)
    page = pressed(parent, PRESSES[0])
    assert len(stand_in(parent).sent) == 1
    assert said(page) == [SIMULATED_SAID]
    reminder = section(page, "Reminder")
    assert "Last send: reminder, Wednesday, August 19 at 4:00 PM, simulated," in reminder
    assert "accepted" not in reminder
    assert "expires Wednesday, August 19 at 9:00 PM." in reminder
    read = section(page, "Open now")
    assert "Reminded today, Wednesday, August 19 at 4:00 PM." in read
    assert "Badge by the rule: 1." in read
    assert "delivered" not in page.lower()
    page = pressed(parent, PRESSES[0])
    assert len(stand_in(parent).sent) == 1
    assert said(page) == ["Today already had its reminder, so nothing more was sent."]
    # Up to date: every row Done since yesterday, and nothing kept about today.
    kept(parent).clear_day(TODAY)
    state = state_of(parent)
    for row in routes.evaluate(state, TODAY).check_in.open:
        store_of(parent).report_status(
            row.assignment.assignment_id,
            "done",
            None,
            expected_head=row.head_id,
            now=LAST_NIGHT,
            today=YESTERDAY,
        )
    page = pressed(parent, PRESSES[0])
    assert said(page) == ["Nothing is open today, so nothing was sent."]
    assert "Not completed today." in section(page, "Open now")
    # Completed: one more comes onto the list and she reviews it.
    store_of(parent).upsert_assignments([COLLAGE])
    assert hers.post(REVIEW, data=drawn(hers)).status_code == 303
    page = pressed(parent, PRESSES[0])
    assert said(page) == ["Today's check-in is completed, so nothing was sent."]
    assert "Completed today, Wednesday, August 19 at 4:00 PM." in section(page, "Open now")
    assert len(stand_in(parent).sent) == 1
    assert len(kept(parent).sends()) == 1


def test_ending_her_sign_ins_signs_her_out_and_a_fresh_sign_in_works() -> None:
    """Her earlier sign-in is issued ten seconds in the past by the gate's own function, so
    the press, which ends sign-ins made before its own second, ends it without a wait; a
    sign-in made after the press is made in that second or later, and stands."""
    with running() as parent:
        hers = device(parent.app, None)
        key = parent.app.state.household_keys[Principal.STUDENT]  # type: ignore[attr-defined]
        earlier = issue(Principal.STUDENT, key, datetime.now(UTC) - timedelta(seconds=10))
        hers.cookies.set(state_of(parent).settings.sign_in_cookie, earlier)
        assert hers.get(STATUS).status_code == 200
        page = pressed(parent, PRESSES[1])
        assert said(page) == ["Every student sign-in made before this press has ended."]
        assert hers.get(STATUS).status_code == 401
        assert hers.get(WEEK, headers=PAGE).status_code == 303
        assert shown(parent)
        signed_in(hers, HERS)
        assert hers.get(STATUS).status_code == 200


def test_clearing_today_removes_the_days_marks_and_leaves_her_reports(parent: TestClient) -> None:
    store_of(parent).upsert_assignments([SKETCH, COLLAGE])
    store_of(parent).report_status(
        COLLAGE.assignment_id,
        "not_yet",
        "glue note sentinel",
        expected_head=None,
        now=LAST_NIGHT,
        today=YESTERDAY,
    )
    enrolled(parent)
    hers = device(parent.app, HERS)
    assert hers.post(REVIEW, data=drawn(hers)).status_code == 303
    kept(parent).mark_reminded(TODAY, FOUR_O_CLOCK)
    day = kept(parent).day(TODAY)
    assert day.completed_at is not None
    assert day.reminded_at is not None
    assert kept(parent).acknowledged(TODAY)
    before = reports_table(parent)
    assert before
    page = pressed(parent, PRESSES[2])
    assert said(page) == ["Today's acknowledgments, completion and reminder mark are cleared."]
    assert kept(parent).acknowledged(TODAY) == frozenset()
    day = kept(parent).day(TODAY)
    assert (day.completed_at, day.reminded_at, day.listed_at_completion) == (None, None, None)
    assert reports_table(parent) == before
    assert kept(parent).device() is not None
    assert "This also clears today's reminder mark." in section(page, "Tester actions")
    assert "None today." in section(page, "Today's acknowledgments")


def test_dropping_the_next_response_keeps_her_review_and_answers_503_once(
    parent: TestClient,
) -> None:
    store_of(parent).upsert_assignments([SKETCH])
    enrolled(parent)
    hers = device(parent.app, HERS)
    form = drawn(hers)
    page = pressed(parent, PRESSES[3])
    assert said(page) == [
        "Her next review press will be saved and answered with an error on purpose."
    ]
    dropped = hers.post(REVIEW, data=form)
    assert dropped.status_code == 503
    assert (SKETCH.assignment_id, None) in kept(parent).acknowledged(TODAY)
    assert hers.post(REVIEW, data=form).status_code == 303


def test_an_added_assignment_is_open_today_and_stays_quiet_after_completion(
    parent: TestClient,
) -> None:
    enrolled(parent)
    hers = device(parent.app, HERS)
    before = {item.assignment_id for item in on_record(parent)}
    page = pressed(parent, PRESSES[4])
    assert said(page) == ["One made-up assignment was added, due today."]
    added = [item for item in on_record(parent) if item.assignment_id not in before]
    assert [(item.course, item.title, item.due_date) for item in added] == [
        ("Trial", "Added assignment 1", TODAY)
    ]
    assert f"Trial: Added assignment 1 {OPEN}" in section(page, "Open now")
    assert hers.post(REVIEW, data=drawn(hers)).status_code == 303
    assert kept(parent).day(TODAY).completed_at is not None
    page = pressed(parent, PRESSES[4])
    assert len(on_record(parent)) == len(before) + 2
    assert f"Trial: Added assignment 2 {OPEN}" in section(page, "Open now")
    week = hers.get(WEEK, headers=PAGE).text
    line = week[week.index('id="check-in-line"') :].split("</p>", 1)[0]
    assert "Today's check-in: done. 1 added since your check-in." in unescape(line)
    page = pressed(parent, PRESSES[0])
    assert said(page) == ["Today's check-in is completed, so nothing was sent."]
    assert stand_in(parent).sent == []
    assert "Badge by the rule: 0." in section(page, "Open now")


def test_the_page_says_before_any_press_whether_sends_are_simulated(parent: TestClient) -> None:
    """The page names the transport in use, its button is the page's main one, and a send
    keeps the words of the transport it went by when the copy is started with the other."""
    enrolled(parent)
    store_of(parent).upsert_assignments([SKETCH])
    before = section(shown(parent), "Reminder")
    assert before.startswith(f"Reminder {SIMULATED_NOW}")
    assert '<button type="submit" class="primary">Send today\'s reminder now</button>' in shown(
        parent
    )
    where = parent.post(PRESSES[0], headers=PAGE).headers["location"]
    state = dataclasses.replace(
        state_of(parent),
        push_transport=ApplePushTransport(
            transport=httpx.MockTransport(lambda _: httpx.Response(201))
        ),
    )
    setattr(parent.app.state, STATE_ATTRIBUTE, state)  # type: ignore[attr-defined]
    page = shown(parent, where)
    assert said(page) == [SIMULATED_SAID]
    reminder = section(page, "Reminder")
    assert reminder.startswith(f"Reminder {APPLES_NOW}")
    assert ", simulated," in reminder
    kept(parent).clear_day(TODAY)
    page = pressed(parent, PRESSES[0])
    assert said(page) == ["Apple accepted the reminder."]
    assert "Last send: reminder, Wednesday, August 19 at 4:00 PM, accepted by Apple," in section(
        page, "Reminder"
    )


def test_a_view_of_the_trial_page_never_completes_her_day(parent: TestClient) -> None:
    """Completion is recorded by an evaluation made for her or for a send. With every row
    reviewed and the day not yet found complete, a parent's view of the trial page leaves it
    so, and her own status request is the one that records it."""
    enrolled(parent)
    hers = device(parent.app, HERS)
    state = state_of(parent)
    check_in = todays_check_in(routes.read_record(state), TODAY, frozenset())
    assert check_in.open
    kept(parent).acknowledge(
        TODAY,
        [(row.assignment.assignment_id, row.standing_id) for row in check_in.open],
        FOUR_O_CLOCK,
    )
    page = shown(parent)
    assert "Not completed today." in section(page, "Open now")
    assert kept(parent).day(TODAY).completed_at is None
    assert hers.get(STATUS).status_code == 200
    assert kept(parent).day(TODAY).completed_at is not None


def test_the_page_lists_status_refreshes_by_the_first_of_a_devices_id(parent: TestClient) -> None:
    hers = device(parent.app, HERS)
    name = device_id_of(ENDPOINT)
    assert hers.get(STATUS).status_code == 200
    assert hers.get(STATUS, headers={routes.DEVICE_HEADER: name}).status_code == 200
    page = shown(parent)
    read = section(page, "Status refreshes")
    assert read.index(name[:8]) < read.index("no subscription")
    assert read.count("Wednesday, August 19 at 4:00 PM") == 2
    assert name not in page


def test_an_address_naming_no_press_says_nothing(parent: TestClient) -> None:
    for address in (f"{TRIAL}?did=everything", f"{TRIAL}?sent=delivered", f"{TRIAL}?sent=refused"):
        assert said(shown(parent, address)) == [], address


def test_no_log_line_of_a_view_and_every_press_holds_an_address_a_key_or_a_title(
    parent: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    store_of(parent).upsert_assignments([SKETCH])
    enrolled(parent)
    assert "Sketch sentinel of a fern" in shown(parent)
    for address in PRESSES:
        assert "Sketch sentinel of a fern" in pressed(parent, address)
    assert len(stand_in(parent).sent) == 1
    lines = [record.getMessage() + str(record.args) for record in caplog.records]
    secrets = (
        SUBSCRIPTION_PATH.strip("/"),
        P256DH,
        AUTH,
        device_id_of(ENDPOINT),
        "Sketch sentinel",
        "Added assignment",
        json.dumps(SKETCH.title),
    )
    for secret in secrets:
        assert not [line for line in lines if secret in line], secret
