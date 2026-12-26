# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in trial page: what a parent reads on it, what each press of it does,
who may reach it, what it keeps off the page and out of the log, and that none of it is
there with the trial off."""

import base64
import dataclasses
import json
import logging
import re
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from html import unescape

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from blossom import check_in as rules
from blossom.app import create_app
from blossom.check_in import (
    CardInputs,
    Page,
    answers_digest,
    row_of,
    row_words,
    shown_row,
    todays_check_in,
)
from blossom.clock import Clock
from blossom.dependencies import STATE_ATTRIBUTE, ApplicationState
from blossom.household import issue
from blossom.noticing import Everything, read_everything
from blossom.principals import Principal
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in import CheckInStore, device_id_of
from blossom.stores.check_in_saves import (
    CheckedIn,
    CheckInSaves,
    SaveWritten,
    TakenBack,
    new_key,
)
from blossom.stores.project_state import Assignment
from blossom.web_push import ApplePushTransport, StandInTransport
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    control_names,
    fixture_clock,
    fixture_settings,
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
CHECK_IN = "/student/check-in"
FINISH = "/student/check-in/finish"
"""Where the button under her list sends its form."""
HOW = "How: the button under her list."
FIVE_PAST = datetime(2026, 8, 19, 20, 5, tzinfo=UTC)
TEN_PAST = datetime(2026, 8, 19, 20, 10, tzinfo=UTC)
STATUS = "/student/check-in/status"
SUBSCRIPTION_PATH = "/MadeUpSubscriptionSentinel7"
ENDPOINT = f"https://web.push.apple.com{SUBSCRIPTION_PATH}"
"""A made-up address on the one push host the trial accepts. Nothing is ever sent to it."""
AUTH = "c2VudGluZWwtYXV0aC0wMQ"
"""Sixteen made-up octets, ``sentinel-auth-01``, as a subscription writes them."""
NO_UPDATE = "Work: No update yet. Turn-in: no answer."
"""What the page says of a row she has said nothing about."""
HEADINGS = (
    "Enrolled device",
    "Today's list",
    "Today's check-in",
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
    kept(client).enroll(ENDPOINT, P256DH, AUTH, state_of(client).real_clock.now(), replace=False)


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
    """What the form under her list carries: the fields its one button sends."""
    page = client.get(CHECK_IN, headers=PAGE)
    assert page.status_code == 200, page.text
    carried = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page.text)
    return {name: unescape(value) for name, value in carried}


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


def record_now(client: TestClient) -> Everything:
    """One reading of the whole record."""
    store = store_of(client)
    with store.reading():
        return read_everything(store, store)


def page_shown(client: TestClient) -> Page:
    """What her list drawn at this moment would carry."""
    check_in = todays_check_in(record_now(client), TODAY, saves(client).kept_on(TODAY))
    return Page(day=TODAY, rows=tuple(shown_row(row, TODAY) for row in check_in.rows))


def all_good(client: TestClient) -> None:
    """Check her in over the list as it stands, at four in the afternoon."""
    outcome = saves(client).finish(
        page_shown(client), read=lambda: record_now(client), now=FOUR_O_CLOCK, today=TODAY
    )
    assert isinstance(outcome, CheckedIn), outcome


def saved_done(client: TestClient, item: Assignment, at: datetime = FOUR_O_CLOCK) -> str:
    """Save Done alone on one homework's card, at four in the afternoon; the save's key."""
    name = item.assignment_id
    row = row_of(record_now(client), name, TODAY)
    assert row is not None
    key = new_key()
    outcome = saves(client).save(
        key,
        name,
        CardInputs(drawn=True, finished=True, not_finished=False, quick=None, more=None),
        work_head=row.work_head,
        hand_in_head=row.hand_in_head,
        seen=row_words(row, TODAY).seen,
        digest=answers_digest(name, "done", None, None),
        read=lambda: record_now(client),
        now=at,
        today=TODAY,
    )
    assert isinstance(outcome, SaveWritten), outcome
    return key


def checked_in(client: TestClient) -> tuple[object, int, int]:
    """What the day's check-in comes to in the record: its record, its version, and how
    many saved rows stand."""
    kept_saves = saves(client)
    standing = [row for row in kept_saves.saved_on(TODAY) if row.undone_at is None]
    return kept_saves.record(TODAY), kept_saves.version(TODAY), len(standing)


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
    assert section(page, "Today's check-in") == (
        "Today's check-in Not checked in today. Version: 0. No homework saved today."
    )
    for gone in ("acknowledg", "reviewed", "Completed", "completion"):
        assert gone not in page, gone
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
        "Clear today's check-in",
        "Drop the next response once",
        "Add one made-up assignment",
    ]
    for address in PRESSES:
        assert f'<form method="post" action="{address}"' in main


def test_each_row_on_todays_list_says_both_statuses_and_unreadable_work_is_named(
    parent: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = store_of(parent)
    store.upsert_assignments([SKETCH, COLLAGE, POSTER, MOBILE, PRINT])
    for item, status, day, at in (
        (COLLAGE, "done", TODAY, FOUR_O_CLOCK),
        (POSTER, "not_yet", TODAY, FOUR_O_CLOCK),
        (MOBILE, "done", YESTERDAY, LAST_NIGHT),
    ):
        store.report_status(
            item.assignment_id,
            status,  # type: ignore[arg-type]
            None,
            expected_head=None,
            now=at,
            today=day,
        )
    store.record_hand_in(
        MOBILE.assignment_id,
        "needs_hand_in",
        None,
        None,
        expected_head=None,
        now=LAST_NIGHT,
        today=YESTERDAY,
    )
    read_record = routes.read_record

    def with_one_unreadable(state: ApplicationState) -> Everything:
        everything = read_record(state)
        name = PRINT.assignment_id
        marked = dataclasses.replace(everything.statuses[name], updates_unavailable=True)
        return dataclasses.replace(everything, statuses={**everything.statuses, name: marked})

    monkeypatch.setattr(routes, "read_record", with_one_unreadable)
    read = section(shown(parent), "Today's list")
    assert read.startswith("Today's list Today is Wednesday, August 19, a school day.")
    for item, state in (
        (SKETCH, NO_UPDATE),
        (COLLAGE, "Work: Done. Turn-in: no answer."),
        (POSTER, "Work: Not yet. Turn-in: no answer."),
        (MOBILE, "Work: Done. Turn-in: Still to turn in."),
        (PRINT, "Blossom can't read this one, so it is not part of the check-in."),
    ):
        assert f"Art: {item.title} {state}" in read, state
    assert "Not reminded today." in read
    assert "Badge by the rule: 0." in read


def test_the_page_says_the_days_check_in_its_version_and_what_was_saved(
    parent: TestClient,
) -> None:
    store_of(parent).upsert_assignments([SKETCH, COLLAGE])
    before = section(shown(parent), "Today's check-in")
    assert before == "Today's check-in Not checked in today. Version: 0. No homework saved today."
    all_good(parent)
    read = section(shown(parent), "Today's check-in")
    assert f"Checked in today, Wednesday, August 19 at 4:00 PM. {HOW}" in read
    assert "Version: 1." in read
    assert "No homework saved today." in read
    saved_done(parent, SKETCH)
    page = shown(parent)
    read = section(page, "Today's check-in")
    assert f"Checked in today, Wednesday, August 19 at 4:00 PM. {HOW}" in read
    assert "Version: 2." in read
    assert "Art: Sketch sentinel of a fern saved Wednesday, August 19 at 4:00 PM: work." in read
    assert "Leaf collage" not in read
    assert "No homework saved today." not in read
    assert "Art: Sketch sentinel of a fern Work: Done. Turn-in: no answer." in section(
        page, "Today's list"
    )


def test_a_save_alone_checks_nobody_in_and_the_days_saves_are_listed_newest_first(
    parent: TestClient,
) -> None:
    store_of(parent).upsert_assignments([SKETCH, COLLAGE])
    first = saved_done(parent, SKETCH)
    saved_done(parent, COLLAGE, FIVE_PAST)
    undone = saves(parent).undo(first, SKETCH.assignment_id, now=TEN_PAST, today=TODAY)
    assert undone == TakenBack(1)

    read = section(shown(parent), "Today's check-in")

    assert "Not checked in today. Version: 3." in read
    newest = "Art: Leaf collage saved Wednesday, August 19 at 4:05 PM: work. Kept on today's list."
    oldest = (
        "Art: Sketch sentinel of a fern saved Wednesday, August 19 at 4:00 PM: work. "
        "Kept on today's list. Taken back Wednesday, August 19 at 4:10 PM."
    )
    assert read.index(newest) < read.index(oldest)
    assert first not in shown(parent)
    assert checked_in(parent) == (None, 3, 1)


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
    assert "expires Wednesday, August 19 at 7:00 PM." in reminder
    read = section(page, "Today's list")
    assert "Reminded today, Wednesday, August 19 at 4:00 PM." in read
    assert "Badge by the rule: 1." in read
    assert "delivered" not in page.lower()
    page = pressed(parent, PRESSES[0])
    assert len(stand_in(parent).sent) == 1
    assert said(page) == [routes.NOT_SENT[rules.ALREADY_REMINDED]]
    # Up to date: every row Done since yesterday, and nothing kept about today. Done work
    # with no turn-in answer stays on the list and causes no reminder.
    kept(parent).clear_day(TODAY)
    state = state_of(parent)
    for row in routes.evaluate(state, TODAY).check_in.rows:
        if row.reminds:
            store_of(parent).report_status(
                row.assignment_id,
                "done",
                None,
                expected_head=row.work_head,
                now=LAST_NIGHT,
                today=YESTERDAY,
            )
    page = pressed(parent, PRESSES[0])
    assert said(page) == [routes.NOT_SENT[rules.UP_TO_DATE]]
    assert "Not checked in today." in section(page, "Today's check-in")
    # Checked in: one more comes onto the list and she says the list looks right.
    store_of(parent).upsert_assignments([COLLAGE])
    assert hers.post(FINISH, data=drawn(hers)).status_code == 303
    page = pressed(parent, PRESSES[0])
    assert said(page) == [routes.NOT_SENT[rules.CHECKED_IN]]
    assert f"Checked in today, Wednesday, August 19 at 4:00 PM. {HOW}" in section(
        page, "Today's check-in"
    )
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
    all_good(parent)
    saved_done(parent, SKETCH)
    kept(parent).mark_reminded(TODAY, FOUR_O_CLOCK)
    record, version, standing = checked_in(parent)
    assert record is not None
    assert (version, standing) == (2, 1)
    assert kept(parent).day(TODAY).reminded_at is not None
    before = reports_table(parent)
    assert before
    page = pressed(parent, PRESSES[2])
    assert said(page) == ["Today's check-in, its saves and its reminder mark are cleared."]
    assert checked_in(parent) == (None, 0, 0)
    assert kept(parent).day(TODAY).reminded_at is None
    assert reports_table(parent) == before
    assert kept(parent).device() is not None
    assert "Her reports stay." in section(page, "Tester actions")
    assert section(page, "Today's check-in") == (
        "Today's check-in Not checked in today. Version: 0. No homework saved today."
    )
    assert "Not reminded today." in section(page, "Today's list")


def test_clearing_today_holds_the_records_lock_while_it_clears(
    parent: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reading for her pages holds the record's lock across its reads, so a clear that
    holds it too cannot land between them. While the clear runs, another thread is refused
    the lock."""
    store = kept(parent)
    lock = store_of(parent).exclusively()
    clear_day = store.clear_day
    free: list[bool] = []

    def asked() -> None:
        got = bool(lock.acquire(blocking=False))  # type: ignore[attr-defined]
        free.append(got)
        if got:
            lock.release()  # type: ignore[attr-defined]

    def watched(day: date) -> None:
        other = threading.Thread(target=asked)
        other.start()
        other.join()
        clear_day(day)

    monkeypatch.setattr(store, "clear_day", watched)
    pressed(parent, PRESSES[2])
    assert free == [False]


def test_dropping_the_next_response_keeps_her_check_in_and_answers_503_once(
    parent: TestClient,
) -> None:
    store_of(parent).upsert_assignments([SKETCH])
    enrolled(parent)
    hers = device(parent.app, HERS)
    form = drawn(hers)
    page = pressed(parent, PRESSES[3])
    assert said(page) == [
        "Her next Save, All good! or Finish check-in will be saved and answered with an "
        "error on purpose."
    ]
    assert "A dropped response is her next Save, All good! or Finish check-in alone" in section(
        page, "Tester actions"
    )
    dropped = hers.post(FINISH, data=form)
    assert dropped.status_code == 503
    record, version, standing = checked_in(parent)
    assert record is not None
    assert (version, standing) == (1, 0)
    assert hers.post(FINISH, data=form).status_code == 303
    assert checked_in(parent) == (record, 1, 0)


def test_an_added_assignment_is_on_todays_list_and_stays_quiet_after_a_check_in(
    parent: TestClient,
) -> None:
    enrolled(parent)
    before = {item.assignment_id for item in on_record(parent)}
    page = pressed(parent, PRESSES[4])
    assert said(page) == ["One made-up assignment was added, due today."]
    added = [item for item in on_record(parent) if item.assignment_id not in before]
    assert [(item.course, item.title, item.due_date) for item in added] == [
        ("Trial", "Added assignment 1", TODAY)
    ]
    assert f"Trial: Added assignment 1 {NO_UPDATE}" in section(page, "Today's list")
    all_good(parent)
    record, _, _ = checked_in(parent)
    assert record is not None
    page = pressed(parent, PRESSES[4])
    assert len(on_record(parent)) == len(before) + 2
    assert f"Trial: Added assignment 2 {NO_UPDATE}" in section(page, "Today's list")
    assert checked_in(parent) == (record, 1, 0)
    page = pressed(parent, PRESSES[0])
    assert said(page) == [routes.NOT_SENT[rules.CHECKED_IN]]
    assert stand_in(parent).sent == []
    assert "Badge by the rule: 0." in section(page, "Today's list")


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


def test_a_view_of_the_trial_page_never_checks_her_in(parent: TestClient) -> None:
    """Only her own press under her list checks her in. A parent's views of the trial page,
    with a list waiting and a device enrolled, leave the day with no check-in, no version
    and no reminder mark."""
    enrolled(parent)
    store_of(parent).upsert_assignments([SKETCH])
    before = reports_table(parent)
    for _ in range(2):
        assert "Not checked in today." in section(shown(parent), "Today's check-in")
    assert checked_in(parent) == (None, 0, 0)
    assert kept(parent).day(TODAY).reminded_at is None
    assert reports_table(parent) == before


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
