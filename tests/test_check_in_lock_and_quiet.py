# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of what the check-in's household configuration rests on without showing it on a
page: with the check-in off the parent's home is drawn as if its link were not in the
template; Turn off, Stop, a test and her Remind press each wait for the decision lock; the
device a press names is compared in constant time; an ended time kept by a trial copy ends
no sign-in; the push client's request lines stay out of the log; and a phone enrolled
after the day's reminder shows the day's badge."""

import base64
import hmac
import logging
import pathlib
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from functools import partial

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from jinja2 import ChoiceLoader, DictLoader

import blossom
from blossom import check_in as rules
from blossom.app import create_app
from blossom.dependencies import PUSH_CLIENT_LOGGER
from blossom.household import HouseholdGate
from blossom.routes import check_in as routes
from blossom.routes import check_in_parent as parents
from blossom.routes import parent
from blossom.settings import Settings
from blossom.stores.check_in import CheckInStore, Device, device_id_of
from blossom.stores.project_state import Assignment
from blossom.web_push import StandInTransport
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, SetClock, state_of, store_of

SECURE = "https://testserver"
PAGE = {"Accept": "text/html"}
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AFTERNOON = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
LONG_AFTER = datetime(2099, 1, 1, tzinfo=UTC)
"""A time after any sign-in these tests make."""
PHONE_A = "https://web.push.apple.com/MadeUpFirstPhoneSentinel"
PHONE_B = "https://web.push.apple.com/MadeUpSecondPhoneSentinel"
"""Two made-up addresses on the one push host accepted. Nothing is ever sent to either."""
P256DH = (
    base64.urlsafe_b64encode(
        b"\x04"
        + bytes.fromhex("6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296")
        + bytes.fromhex("4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5")
    )
    .rstrip(b"=")
    .decode("ascii")
)
"""The curve's own base point, a public value, standing for a made-up device's key."""
AUTH = base64.urlsafe_b64encode(bytes(range(16, 32))).rstrip(b"=").decode("ascii")
PARENT_HOME = "/parent"
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
REMIND = f"{HOME}/remind"
TEST = f"{HOME}/test"
STOP = f"{HOME}/stop"
STATUS = f"{HOME}/status"
HOME_TEMPLATE = "parent_review.html"
LINK_NAME = "check_in_reminders"
"""What the parent's home template calls the link to the reminders page."""
TEMPLATES = pathlib.Path(blossom.__file__).resolve().parent / "templates"
MATH = Assignment(
    assignment_id="assignment-made-up-fractions",
    course="Math",
    title="Fractions sheet sentinel",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)


def household(folder: pathlib.Path, **more: str) -> Settings:
    """Settings read the way a household's server reads them, with no fixture and no sample
    marker, the sign-in on and its three files under ``folder``."""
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


def switched_on(folder: pathlib.Path) -> Settings:
    """A household's settings with the check-in on and the address its reminders open."""
    return household(folder, BLOSSOM_CHECK_IN="yes", BLOSSOM_CHECK_IN_ADDRESS=SECURE)


def served(settings: Settings) -> TestClient:
    """A device with no sign-in on a server with these settings, asked over HTTPS from the
    server's own origin, its real time a clock the test sets."""
    app = create_app(settings, real_clock=SetClock(TODAY, AFTERNOON))
    return TestClient(app, base_url=SECURE, follow_redirects=False, headers={"Origin": SECURE})


def came_in(client: TestClient, passphrase: str) -> None:
    """Sign in on this device, with no sign-in before."""
    client.cookies.clear()
    answer = client.post("/sign-in", data={"passphrase": passphrase})
    assert answer.status_code == 303, answer.text


@pytest.fixture
def off(tmp_path: pathlib.Path) -> Iterator[TestClient]:
    """A household's server with the check-in off, a parent signed in."""
    with served(household(tmp_path)) as client:
        came_in(client, THEIRS)
        yield client


@pytest.fixture
def on(tmp_path: pathlib.Path) -> Iterator[TestClient]:
    """A household's server with the check-in on, on a school afternoon, her signed in and
    one homework due today."""
    with served(switched_on(tmp_path)) as client:
        store_of(client).upsert_assignments([MATH])
        came_in(client, HERS)
        yield client


def named(endpoint: str) -> dict[str, str]:
    """The header a phone's script names its own device in."""
    return {routes.DEVICE_HEADER: device_id_of(endpoint)}


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running server."""
    store = state_of(client).check_in
    assert store is not None
    return store


def stand_in(client: TestClient) -> StandInTransport:
    """The transport a running server sends through, which sends nothing."""
    transport = state_of(client).push_transport
    assert type(transport) is StandInTransport
    return transport


def remind(client: TestClient, endpoint: str, *, replace: bool = False) -> None:
    """Her own press of Remind me on the phone with this subscription: with ``replace``,
    her press of "Remind me on this device instead", which takes another phone's place."""
    sent: dict[str, object] = {"endpoint": endpoint, "p256dh": P256DH, "auth": AUTH}
    if replace:
        sent["replace"] = True
    answer = client.post(REMIND, json=sent)
    assert answer.status_code == 200, answer.text


def everything(client: TestClient) -> tuple[Device | None, int, int]:
    """What a waiting press must leave alone: the device with its last test, the sends
    kept, and what the transport was handed."""
    return kept(client).device(), len(kept(client).sends()), len(stand_in(client).sent)


def reminder(client: TestClient) -> routes.Sent:
    """Today's reminder, sent the way the server sends it."""
    assert client.portal is not None
    sent: routes.Sent = client.portal.call(
        partial(routes.send_reminder, state_of(client), test=False)
    )
    return sent


# ------------------------------------------------------------------ the parent's home, off


def add_or_do(page: str) -> str:
    """The "Add or do" list of the parent's home, from its heading to the list's end."""
    _, found, rest = page.partition("<h2>Add or do</h2>")
    assert found
    listed, found, _ = rest.partition("</ul>")
    assert found
    return listed


def test_with_the_check_in_off_the_add_or_do_list_holds_no_blank_line(off: TestClient) -> None:
    home = off.get(PARENT_HOME, headers=PAGE)
    assert home.status_code == 200
    listed = add_or_do(home.text)
    assert parents.PAGE not in listed
    assert listed.count("<li>") == 3
    after_the_heading, *lines, before_the_end = listed.split("\n")
    assert (after_the_heading, before_the_end.strip()) == ("", "")
    assert len(lines) == 4
    assert [line for line in lines if not line.strip()] == []


def test_with_the_check_in_off_the_parents_home_is_drawn_as_without_the_links_line(
    off: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page is byte for byte what the same template gives with the link's line taken
    out, so the line leaves nothing behind where the check-in is not served."""
    source = (TEMPLATES / HOME_TEMPLATE).read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)
    assert len([line for line in lines if LINK_NAME in line]) == 1
    without = "".join(line for line in lines if LINK_NAME not in line)
    environment = parent.templates.env
    assert environment.loader is not None
    assert environment.cache is not None

    drawn = off.get(PARENT_HOME, headers=PAGE)
    with monkeypatch.context() as patch:
        patch.setattr(
            environment,
            "loader",
            ChoiceLoader([DictLoader({HOME_TEMPLATE: without}), environment.loader]),
        )
        environment.cache.clear()
        try:
            plain = off.get(PARENT_HOME, headers=PAGE)
        finally:
            environment.cache.clear()

    assert (drawn.status_code, plain.status_code) == (200, 200)
    assert "<h2>Add or do</h2>" in plain.text
    assert drawn.content == plain.content
    assert drawn.headers["content-length"] == plain.headers["content-length"]


# ------------------------------------------------------------------ the decision lock

WAITING_PRESSES: dict[str, tuple[str, str, dict[str, str], int]] = {
    "turn off": (THEIRS, parents.TURN_OFF, PAGE, 303),
    "stop": (HERS, STOP, {**named(PHONE_A), routes.ENROLLMENT_HEADER: ""}, 200),
    "test": (HERS, TEST, named(PHONE_A), 200),
    "remind": (HERS, REMIND, {}, 200),
}
"""Each press that decides under the lock: who presses, where, what it carries, and the
answer it gets once the lock is free."""
WAITING_BODIES: dict[str, dict[str, object]] = {
    "remind": {"endpoint": PHONE_B, "p256dh": P256DH, "auth": AUTH, "replace": True},
}
"""The body a waiting press sends, where it sends one: her press of "Remind me on this
device instead" on phone B, a whole subscription that takes phone A's place once the lock
is free."""


@pytest.mark.parametrize("press", sorted(WAITING_PRESSES))
def test_a_press_neither_writes_nor_answers_while_a_decision_holds_the_lock(
    on: TestClient, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """With the decision lock held, the parent's Turn off, the enrolled phone's Stop and
    its test, and her Remind press on another phone each come to the lock and wait there:
    no answer, nothing written and nothing handed to the transport until the lock is let
    go, and then the press is carried out."""
    who, path, headers, answered = WAITING_PRESSES[press]
    remind(on, PHONE_A)
    if routes.ENROLLMENT_HEADER in headers:
        # A Stop names the enrollment version the store holds once she is enrolled.
        headers = {**headers, routes.ENROLLMENT_HEADER: str(kept(on).enrollment())}
    came_in(on, who)
    lock = state_of(on).decision_lock
    portal = on.portal
    assert portal is not None
    acquire = lock.acquire
    at_the_lock: list[str] = []
    came_to_something = threading.Event()

    async def waited() -> bool:
        at_the_lock.append(press)
        came_to_something.set()
        return await acquire()

    before = everything(on)
    portal.call(acquire)
    monkeypatch.setattr(lock, "acquire", waited)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            answer = pool.submit(on.post, path, headers=headers, json=WAITING_BODIES.get(press))
            answer.add_done_callback(lambda _: came_to_something.set())
            assert came_to_something.wait(timeout=5)
            while_held = (answer.done(), list(at_the_lock), everything(on))
        finally:
            portal.call(lock.release)
        status = answer.result(timeout=5).status_code

    assert while_held == (False, [press], before)
    assert status == answered
    device, sends, handed = everything(on)
    if press == "test":
        assert device is not None
        assert (device.device_id, sends, handed) == (device_id_of(PHONE_A), 1, 1)
    elif press == "remind":
        assert device is not None
        assert (device.device_id, device.last_test_at, sends, handed) == (
            device_id_of(PHONE_B),
            None,
            0,
            0,
        )
    else:
        assert (device, sends, handed) == (None, 0, 0)


# ------------------------------------------------------------------ constant time


def test_each_test_and_stop_press_compares_the_device_named_in_constant_time(
    on: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test press and a script's stop press each compare the device the press named with
    the enrolled one through the constant-time comparison, once, whether it is the
    enrolled phone or another."""
    compared: list[tuple[str, str]] = []

    def counted(asking: str, enrolled: str) -> bool:
        compared.append((asking, enrolled))
        return hmac.compare_digest(asking, enrolled)

    monkeypatch.setattr(routes, "compare_digest", counted)
    remind(on, PHONE_A)
    first, second = device_id_of(PHONE_A), device_id_of(PHONE_B)

    assert on.post(TEST, headers=named(PHONE_B)).status_code == 403
    assert compared == [(second, first)]
    assert on.post(TEST, headers=named(PHONE_A)).status_code == 200
    assert compared[1:] == [(first, first)]
    assert on.post(STOP, headers=named(PHONE_B)).status_code == 403
    assert compared[2:] == [(second, first)]
    current = {routes.ENROLLMENT_HEADER: str(kept(on).enrollment())}
    assert on.post(STOP, headers={**named(PHONE_A), **current}).status_code == 200
    assert compared[3:] == [(first, first)]
    assert kept(on).device() is None


# ------------------------------------------------------------------ her sign-ins


def test_with_the_check_in_on_an_ended_time_kept_earlier_ends_no_sign_in(on: TestClient) -> None:
    """Ending her sign-ins is the trial's alone. A time kept the way a trial copy keeps it
    is not read where the check-in is on, and the sign-in she has still opens her week."""
    kept(on).end_her_sign_ins(LONG_AFTER)
    assert kept(on).sign_ins_end_before() == int(LONG_AFTER.timestamp())

    gate = HouseholdGate(on.app, settings=state_of(on).settings)
    request = Request({"type": "http", "app": on.app, "headers": []})
    assert gate.ended_before(request) is None
    assert on.get(WEEK, headers=PAGE).status_code == 200


# ------------------------------------------------------------------ the push client's lines


def test_with_the_check_in_on_startup_holds_the_push_clients_request_lines_out_of_the_log(
    tmp_path: pathlib.Path,
) -> None:
    client_logger = logging.getLogger(PUSH_CLIENT_LOGGER)
    level = client_logger.level
    client_logger.setLevel(logging.NOTSET)
    try:
        with served(switched_on(tmp_path)):
            held_at = client_logger.level
    finally:
        client_logger.setLevel(level)
    assert held_at == logging.WARNING


# ------------------------------------------------------------------ the day's badge


def test_a_phone_enrolled_after_the_days_reminder_shows_the_days_badge(on: TestClient) -> None:
    """The badge follows the day's reminder, not the phone it went to: a phone that takes
    another's place some minutes after the reminder shows the badge, and no second
    reminder is sent that day."""
    clock = state_of(on).real_clock
    assert isinstance(clock, SetClock)
    remind(on, PHONE_A)
    assert reminder(on).decision == rules.SEND

    clock.at = AFTERNOON + timedelta(minutes=20)
    remind(on, PHONE_B, replace=True)
    replacement = kept(on).device()
    assert replacement is not None
    assert (replacement.device_id, replacement.enrolled_at) == (device_id_of(PHONE_B), clock.at)

    assert reminder(on).decision == rules.ALREADY_REMINDED
    assert len(stand_in(on).sent) == 1
    status = on.get(STATUS, headers=named(PHONE_B)).json()
    assert (status["this_device"], status["badge"]) == (True, 1)
    assert on.get(STATUS, headers=named(PHONE_A)).json()["badge"] == 0
