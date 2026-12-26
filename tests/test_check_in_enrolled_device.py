# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that only the enrolled device tests or stops her reminders: a phone whose place
another took, one that names no device, and one that names another are each refused with
nothing changed and nothing sent; a plain form never stops; only her own press enrolls;
and her check-in list sets the badge from the status answer."""

import base64
import dataclasses
import logging
import pathlib
import re
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from functools import partial

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

import blossom
from blossom import check_in as rules
from blossom.app import create_app
from blossom.dependencies import STATE_ATTRIBUTE
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in import CheckInStore, Device, device_id_of
from blossom.stores.project_state import Assignment
from blossom.web_push import PushAnswer, PushRequest, StandInTransport
from tests.support import (
    HERS,
    THEIRS,
    fixture_clock,
    fixture_settings,
    signed_in,
    state_of,
    store_of,
)

ORIGIN = "https://testserver"
TODAY = date(2026, 8, 19)
"""A Wednesday: a school day, and the day the fixtures are pinned to."""
FOUR_O_CLOCK = datetime(2026, 8, 19, 20, 0, tzinfo=UTC)
PHONE_A = "https://web.push.apple.com/MadeUpFirstPhoneSentinel"
PHONE_B = "https://web.push.apple.com/MadeUpSecondPhoneSentinel"
"""Two made-up addresses on the one push host accepted. Nothing is ever sent to either."""
HOME = "/student/check-in"
WEEK = "/student/due-this-week"
REMIND = f"{HOME}/remind"
TEST = f"{HOME}/test"
STOP = f"{HOME}/stop"
STATUS = f"{HOME}/status"
PAGE = {"Accept": "text/html"}
PACKAGE = pathlib.Path(blossom.__file__).resolve().parent
ESSAY = Assignment(
    assignment_id="assignment-made-up-essay",
    course="English",
    title="Lighthouse essay sentinel",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)


def padless(data: bytes) -> str:
    """Octets as base64url text without padding, as a browser's subscription gives them."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def a_point() -> str:
    """The public half of a made-up device's key, as a subscription carries it."""
    numbers = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    return padless(b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big"))


P256DH = a_point()
AUTH = padless(bytes(range(16)))


def named(endpoint: str) -> dict[str, str]:
    """The header a phone's script names its own device in."""
    return {routes.DEVICE_HEADER: device_id_of(endpoint)}


NOT_THE_ENROLLED: dict[str, dict[str, str]] = {
    "no header": {},
    "empty": {routes.DEVICE_HEADER: ""},
    "too short": {routes.DEVICE_HEADER: device_id_of(PHONE_A)[:63]},
    "capitals": {routes.DEVICE_HEADER: device_id_of(PHONE_A).upper()},
    "the address itself": {routes.DEVICE_HEADER: PHONE_A},
    "another device": named(PHONE_B),
}
"""Requests that do not name the enrolled phone, A: none, the wrong shape, the wrong id."""


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy on a school afternoon, her signed in, one homework due today."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_CHECK_IN_ADDRESS": "https://blossom.example.test:8001",
        }
    )
    app = create_app(settings, real_clock=fixture_clock(FOUR_O_CLOCK))
    with TestClient(
        app, base_url=ORIGIN, follow_redirects=False, headers={"Origin": ORIGIN}
    ) as client:
        signed_in(client, HERS)
        store_of(client).upsert_assignments([ESSAY])
        yield client


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def stand_in(client: TestClient) -> StandInTransport:
    """The transport a running copy sends through, which sends nothing."""
    transport = state_of(client).push_transport
    assert isinstance(transport, StandInTransport)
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
    """What a refused press must leave alone: the device with its last test, the sends
    kept, and what the transport was handed."""
    return kept(client).device(), len(kept(client).sends()), len(stand_in(client).sent)


def reminder(client: TestClient) -> routes.Sent:
    """Today's reminder, sent the way the server sends it."""
    assert client.portal is not None
    sent: routes.Sent = client.portal.call(
        partial(routes.send_reminder, state_of(client), test=False)
    )
    return sent


def test_a_replaced_phone_can_neither_test_nor_stop_for_its_replacement(
    hers: TestClient,
) -> None:
    remind(hers, PHONE_A)
    remind(hers, PHONE_B, replace=True)
    before = everything(hers)
    assert before[0] is not None
    assert before[0].device_id == device_id_of(PHONE_B)

    test = hers.post(TEST, headers=named(PHONE_A))
    assert (test.status_code, test.json()) == (403, {"said": routes.TEST_REFUSED})
    stop = hers.post(STOP, headers=named(PHONE_A))
    assert (stop.status_code, stop.json()) == (403, {"said": routes.STOP_REFUSED})
    assert everything(hers) == before

    assert kept(hers).mark_reminded(TODAY, FOUR_O_CLOCK)
    old = hers.get(STATUS, headers=named(PHONE_A)).json()
    assert (old["enrolled"], old["this_device"], old["badge"]) == (True, False, 0)

    assert hers.post(TEST, headers=named(PHONE_B)).status_code == 200
    assert len(stand_in(hers).sent) == 1
    assert stand_in(hers).sent[0].endpoint == PHONE_B
    current = {routes.ENROLLMENT_HEADER: str(kept(hers).enrollment())}
    stopped = hers.post(STOP, headers={**named(PHONE_B), **current})
    assert (stopped.status_code, stopped.json()) == (200, {"said": routes.OFF})
    assert kept(hers).device() is None


@pytest.mark.parametrize("how", sorted(NOT_THE_ENROLLED))
def test_a_press_that_does_not_name_the_enrolled_phone_is_refused_and_changes_nothing(
    hers: TestClient, how: str
) -> None:
    remind(hers, PHONE_A)
    before = everything(hers)
    headers = NOT_THE_ENROLLED[how]
    test = hers.post(TEST, headers=headers)
    assert (test.status_code, test.json()) == (403, {"said": routes.TEST_REFUSED})
    stop = hers.post(STOP, headers=headers)
    assert (stop.status_code, stop.json()) == (403, {"said": routes.STOP_REFUSED})
    assert everything(hers) == before


def test_a_test_is_refused_before_the_minute_between_tests_is_looked_at(
    hers: TestClient,
) -> None:
    remind(hers, PHONE_A)
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 200
    assert hers.post(TEST, headers=named(PHONE_B)).status_code == 403
    assert hers.post(TEST).status_code == 403
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 429
    assert len(stand_in(hers).sent) == 1


@pytest.mark.parametrize("headers", [{}, named(PHONE_A)], ids=["no header", "a device"])
def test_with_no_phone_enrolled_a_test_and_a_stop_say_reminders_are_off(
    hers: TestClient, headers: dict[str, str]
) -> None:
    test = hers.post(TEST, headers=headers)
    assert (test.status_code, test.json()) == (409, {"said": routes.OFF})
    stop = hers.post(STOP, headers=headers)
    assert (stop.status_code, stop.json()) == (200, {"said": routes.OFF})
    assert everything(hers) == (None, 0, 0)
    plain = hers.post(STOP, headers=PAGE)
    assert plain.headers["location"] == f"{WEEK}?check_in=stopped#reminders"


@pytest.mark.parametrize("headers", [{}, named(PHONE_A)], ids=["no header", "its own"])
def test_a_plain_form_never_stops_and_her_week_says_they_were_not_stopped(
    hers: TestClient, headers: dict[str, str]
) -> None:
    remind(hers, PHONE_A)
    before = everything(hers)
    pressed = hers.post(STOP, headers={**PAGE, **headers})
    assert pressed.status_code == 303
    assert pressed.headers["location"] == f"{WEEK}?check_in=not-stopped#reminders"
    assert everything(hers) == before
    week = hers.get(f"{WEEK}?check_in=not-stopped", headers=PAGE).text
    assert routes.NOT_STOPPED in week
    assert week.count(routes.OFF) == week.count(f'data-off="{routes.OFF}"') == 1
    assert 'id="stop-reminders"' in week
    assert routes.NOT_STOPPED not in hers.get(WEEK, headers=PAGE).text


def test_a_replaced_phone_enrolls_again_only_by_its_own_press(hers: TestClient) -> None:
    remind(hers, PHONE_A)
    remind(hers, PHONE_B, replace=True)
    hers.get(STATUS, headers=named(PHONE_A))
    hers.get(WEEK, headers={**PAGE, **named(PHONE_A)})
    hers.get(HOME, headers={**PAGE, **named(PHONE_A)})
    hers.post(TEST, headers=named(PHONE_A))
    hers.post(STOP, headers=named(PHONE_A))
    device = kept(hers).device()
    assert device is not None
    assert device.device_id == device_id_of(PHONE_B)

    remind(hers, PHONE_A, replace=True)
    device = kept(hers).device()
    assert device is not None
    assert device.device_id == device_id_of(PHONE_A)
    assert hers.get(STATUS, headers=named(PHONE_A)).json()["this_device"] is True
    assert hers.post(TEST, headers=named(PHONE_B)).status_code == 403
    assert hers.post(STOP, headers=named(PHONE_B)).status_code == 403
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 200
    assert stand_in(hers).sent[-1].endpoint == PHONE_A


class ReplacedMeanwhile:
    """A transport that sends nothing: while it holds a message, another phone takes the
    enrolled one's place, and its answer says the first phone's subscription is gone."""

    via = "simulated"

    def __init__(self, store: CheckInStore) -> None:
        self.store = store
        self.sent: list[PushRequest] = []

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        begun()
        self.sent.append(request)
        self.store.enroll(PHONE_B, P256DH, AUTH, FOUR_O_CLOCK, replace=True)
        return PushAnswer("refused", "410", gone=True)


def test_the_answer_to_a_test_handed_over_earlier_never_removes_the_replacement(
    hers: TestClient,
) -> None:
    remind(hers, PHONE_A)
    transport = ReplacedMeanwhile(kept(hers))
    state = dataclasses.replace(state_of(hers), push_transport=transport)
    setattr(hers.app.state, STATE_ATTRIBUTE, state)  # type: ignore[attr-defined]
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 200
    assert [request.endpoint for request in transport.sent] == [PHONE_A]
    device = kept(hers).device()
    assert device is not None
    assert device.device_id == device_id_of(PHONE_B)
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 403
    assert len(transport.sent) == 1


def test_a_replacement_shows_the_days_badge_and_brings_no_second_reminder(
    hers: TestClient,
) -> None:
    remind(hers, PHONE_A)
    assert reminder(hers).decision == rules.SEND
    remind(hers, PHONE_B, replace=True)
    assert reminder(hers).decision == rules.ALREADY_REMINDED
    assert len(stand_in(hers).sent) == 1
    status = hers.get(STATUS, headers=named(PHONE_B)).json()
    assert (status["this_device"], status["badge"]) == (True, 1)
    assert hers.get(STATUS, headers=named(PHONE_A)).json()["badge"] == 0


def test_a_refused_press_is_logged_by_its_kind_and_never_by_what_it_named(
    hers: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    remind(hers, PHONE_A)
    with caplog.at_level(logging.DEBUG):
        hers.post(TEST, headers=named(PHONE_B))
        hers.post(STOP, headers=named(PHONE_B))
        hers.post(STOP, headers=PAGE)
    ours = [record for record in caplog.records if record.name.startswith("blossom")]
    said = [record.getMessage() for record in ours]
    assert sum("refused" in line for line in said) == 3, said
    for line in said:
        for secret in (PHONE_A, PHONE_B, device_id_of(PHONE_A), device_id_of(PHONE_B), P256DH):
            assert secret not in line


def test_only_the_remind_press_writes_the_device() -> None:
    """Closed world: in the whole package one call enrolls a device, and it is inside the
    route of her Remind me press."""
    calls = {
        path.relative_to(PACKAGE).as_posix(): path.read_text(encoding="utf-8").count(".enroll(")
        for path in sorted(PACKAGE.rglob("*.py"))
    }
    assert {name: count for name, count in calls.items() if count} == {"routes/check_in.py": 1}
    source = (PACKAGE / "routes" / "check_in.py").read_text(encoding="utf-8")
    press = source.split('@hers.post("/remind"', 1)[1].split("\n@hers.", 1)[0]
    assert press.count(".enroll(") == 1
    assert "INSERT INTO check_in_device" not in source
    stores = (PACKAGE / "stores" / "check_in.py").read_text(encoding="utf-8")
    assert stores.count("INSERT INTO check_in_device") == 1


def test_the_script_subscribes_and_enrolls_only_from_the_remind_press() -> None:
    """Closed world, by the names the script uses: one subscribe call and one use of the
    remind address, both inside the press's own function, which nothing but the button's
    click starts. The script listens for no change of subscription."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    press = script.split("const remind = async () => {", 1)[1].split("const stop = async", 1)[0]
    for name in ("pushManager.subscribe(", "words.remind", "Notification.requestPermission("):
        assert (script.count(name), press.count(name)) == (1, 1), name
    assert script.count('remindButton.addEventListener("click", remind)') == 1
    assert re.findall(r"\bremind\(", script) == []
    for name in ("subscriptionchange", "serviceWorker", 'addEventListener("push"'):
        assert name not in script, name


def test_the_script_names_its_device_on_each_press_and_hides_what_is_not_its_own() -> None:
    """Closed world, by the names the script uses: the device header is written in one
    place, every request from her week and her list carries it, and Send me a test and
    Stop reminders are shown by the status answer only on the phone that is the enrolled
    one."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count('"X-Check-In-Device"') == 1
    assert script.count("await named()") == 2
    assert script.count("statusAt(") == 2
    assert script.count("await within(statusAt(place.dataset.status))") == 1
    assert script.count("await statusAt(list.dataset.status)") == 1
    assert 'if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");' in script
    assert 'testButton.hidden = state !== "mine";' in script
    assert 'stopForm.hidden = state !== "mine";' in script


def test_her_list_carries_the_status_hook_and_the_script_sets_the_badge_from_it(
    hers: TestClient,
) -> None:
    """Closed world: the list names the status address, and the script reads it there and
    hands the answer to the one function that decides what it allows of the app's badge,
    the same one her week hands its answer to."""
    listed = hers.get(HOME, headers=PAGE).text
    assert f'data-kind="list" data-status="{STATUS}"' in listed
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    reader = script.split("const listBadge = async () => {", 1)[1].split("\n  };", 1)[0]
    assert '.check-in[data-kind="list"]' in reader
    assert "dataset.status" in reader
    assert "statusAt(list.dataset.status)" in reader
    assert "badgeFrom(status)" in reader
    assert script.count("badgeFrom(status)") == 2
    assert script.count('window.addEventListener("pageshow", listBadge)') == 1
    assert "navigator.setAppBadge(1)" in script
    assert "navigator.clearAppBadge()" in script
