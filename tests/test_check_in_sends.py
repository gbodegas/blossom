# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in's reminders: enrolling a device, the test message, the day's
reminder and what each answer leaves behind, what the log holds, and the page's script."""

import base64
import dataclasses
import hashlib
import json
import logging
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from functools import partial

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi.testclient import TestClient

from blossom import check_in as rules
from blossom import web_push
from blossom.app import create_app
from blossom.dependencies import STATE_ATTRIBUTE
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in import CheckInStore, device_id_of
from blossom.stores.project_state import Assignment
from blossom.web_push import (
    APPLE,
    ApplePushTransport,
    PushAnswer,
    PushRequest,
    PushTransport,
    StandInTransport,
    verified_token,
)
from tests.support import (
    HERS,
    THEIRS,
    fixture_clock,
    fixture_settings,
    signed_in,
    state_of,
    store_of,
)

SECURE_ORIGIN = "https://testserver"
OPENS_AT = "https://blossom.example.test:8001"
"""The address the trial copy is set to open its reminders at: not the one these tests
reach it by, so a test that finds it in a message knows where it came from."""
TODAY = date(2026, 8, 19)
"""A Wednesday: a school day, and the day the fixtures are pinned to."""
FOUR_O_CLOCK = datetime(2026, 8, 19, 20, 0, tzinfo=UTC)
"""Four in the afternoon in the fixtures' zone: five hours before nine at night."""
ENDPOINT = "https://web.push.apple.com/MadeUpSubscriptionSentinel4"
"""A made-up address on the one push host the trial accepts. Nothing is ever sent to it."""
OTHER_ENDPOINT = "https://web.push.apple.com/AnotherSubscriptionSentinel5"
DEVICE_KEY = ec.generate_private_key(ec.SECP256R1())
"""The private half of the made-up device's key, which only a device holds."""
AUTH = bytes(range(16))
REMIND = "/student/check-in/remind"
TEST = "/student/check-in/test"
SCRIPT = "/student/check-in/script.js"
SCRIPT_SHA256 = "40340fcd02d1b21c23a24a3d1546c6f61c9d9cd41ffd8e13aa20cbe04924f46c"
"""The script as served. When it changes, run the browser journeys of the check-in again,
then pin the new value."""
MURAL = Assignment(
    assignment_id="assignment-made-up-mural",
    course="Art",
    title="Mural sketch sentinel",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)


def padless(data: bytes) -> str:
    """Octets as base64url text without padding, as a browser's subscription gives them."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def point(key: ec.EllipticCurvePrivateKey) -> bytes:
    """A key's public half as the 65-octet uncompressed point."""
    numbers = key.public_key().public_numbers()
    return b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")


P256DH = padless(point(DEVICE_KEY))
SUBSCRIPTION = {"endpoint": ENDPOINT, "p256dh": P256DH, "auth": padless(AUTH)}
"""What the made-up device's subscription gives when she enrolls it."""
THIS_DEVICE = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}
"""How the made-up device's script names it on a press that only the enrolled device may
make."""


def opened(body: bytes) -> bytes:
    """The made-up device's side of RFC 8291: a body back to its plaintext."""
    salt, as_public = body[:16], body[21:86]
    shared = DEVICE_KEY.exchange(
        ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    )
    key_info = b"WebPush: info\x00" + point(DEVICE_KEY) + as_public
    ikm = HKDF(hashes.SHA256(), 32, AUTH, key_info).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    record = AESGCM(cek).decrypt(nonce, body[86:], None)
    assert record[-1:] == b"\x02"
    return record[:-1]


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy at four in the afternoon of a school day, her signed in, one
    made-up assignment on record. The HTTP client's log level is put back afterward."""
    level = logging.getLogger("httpx").level
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_CHECK_IN_ADDRESS": OPENS_AT,
        }
    )
    app = create_app(settings, real_clock=fixture_clock(FOUR_O_CLOCK))
    with TestClient(
        app, base_url=SECURE_ORIGIN, follow_redirects=False, headers={"Origin": SECURE_ORIGIN}
    ) as client:
        signed_in(client, HERS)
        store_of(client).upsert_assignments([MURAL])
        yield client
    logging.getLogger("httpx").setLevel(level)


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


def with_transport(client: TestClient, transport: PushTransport) -> None:
    """Give a running trial copy another transport."""
    state = dataclasses.replace(state_of(client), push_transport=transport)
    setattr(client.app.state, STATE_ATTRIBUTE, state)  # type: ignore[attr-defined]


def reminder(client: TestClient) -> routes.Sent:
    """Press for today's reminder, as the trial page does, on the application's own loop."""
    assert client.portal is not None
    sent: routes.Sent = client.portal.call(
        partial(routes.send_reminder, state_of(client), test=False)
    )
    return sent


def enrolled(client: TestClient) -> None:
    """Enroll the made-up device through her own press."""
    answer = client.post(REMIND, json=SUBSCRIPTION)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"said": "Reminders are on for this device."}


def headers_of(request: PushRequest) -> dict[str, str]:
    """A push request's headers by name."""
    return dict(request.headers)


def test_she_enrolls_one_device_and_a_second_takes_its_place(hers: TestClient) -> None:
    assert state_of(hers).settings.check_in_push == "stand-in"
    enrolled(hers)
    device = kept(hers).device()
    assert device is not None
    assert (device.device_id, device.endpoint) == (device_id_of(ENDPOINT), ENDPOINT)
    status = hers.get("/student/check-in/status", headers={"X-Check-In-Device": device.device_id})
    assert (status.json()["enrolled"], status.json()["this_device"]) == (True, True)
    assert hers.get("/student/check-in/status").json()["this_device"] is False
    assert [who for who, _ in kept(hers).refreshes()] == [None, device.device_id]
    again = hers.post(REMIND, json={**SUBSCRIPTION, "endpoint": OTHER_ENDPOINT, "replace": True})
    assert again.status_code == 200
    replaced = kept(hers).device()
    assert replaced is not None
    assert replaced.device_id == device_id_of(OTHER_ENDPOINT)
    page = hers.get("/student/due-this-week", headers={"Accept": "text/html"}).text
    # Drawn neutral for every phone; the script says "this device" once the status confirms it.
    assert f'role="status">{routes.ON_FOR_A_PHONE}</p>' in page
    assert f'data-on="{routes.ON}"' in page
    for secret in (ENDPOINT, OTHER_ENDPOINT, P256DH, padless(AUTH)):
        assert secret not in page
        assert secret not in status.text


OFF_THE_CURVE = b"\x04" + (1).to_bytes(32, "big") + (1).to_bytes(32, "big")


@pytest.mark.parametrize(
    "subscription",
    [
        {**SUBSCRIPTION, "endpoint": "https://push.example.net/p/somewhere"},
        {**SUBSCRIPTION, "endpoint": "http://web.push.apple.com/plain"},
        {**SUBSCRIPTION, "auth": padless(AUTH[:15])},
        {**SUBSCRIPTION, "auth": padless(AUTH) + "="},
        {**SUBSCRIPTION, "p256dh": padless(OFF_THE_CURVE)},
        {**SUBSCRIPTION, "p256dh": padless(point(DEVICE_KEY)[:64])},
        {"endpoint": ENDPOINT, "p256dh": P256DH},
        {**SUBSCRIPTION, "more": "x"},
        {**SUBSCRIPTION, "auth": 7},
        [],
    ],
)
def test_a_subscription_that_is_not_one_of_apples_or_not_whole_is_refused(
    hers: TestClient, subscription: object
) -> None:
    refused = hers.post(REMIND, json=subscription)
    assert refused.status_code == 422
    assert refused.json() == {"said": "That device could not be enrolled, so nothing was changed."}
    assert kept(hers).device() is None
    assert hers.post(REMIND, content=b"{not json").status_code == 422


def test_the_reminder_is_the_declarative_message_with_a_badge_sent_once(
    hers: TestClient,
) -> None:
    enrolled(hers)
    sent = reminder(hers)
    assert (sent.decision, sent.outcome) == (rules.SEND, "accepted")
    assert sent.said == "Simulated: nothing was sent to Apple, and no reminder will arrive."
    (request,) = stand_in(hers).sent
    assert request.endpoint == ENDPOINT
    assert opened(request.body) == (
        b'{"web_push":8030,"notification":{"title":"Time for your check-in",'
        b'"body":"Check your homework list.",'
        b'"navigate":"https://blossom.example.test:8001'
        b'/student/check-in"},'
        b'"app_badge":"1"}'
    )
    headers = headers_of(request)
    assert headers == {
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": "18000",
        "Urgency": "normal",
        "Authorization": headers["Authorization"],
    }
    claims = verified_token(headers["Authorization"])
    assert claims is not None
    assert (claims["aud"], claims["sub"]) == ("https://web.push.apple.com", routes.STAND_IN_CONTACT)
    assert kept(hers).day(TODAY).reminded_at == FOUR_O_CLOCK
    (row,) = kept(hers).sends()
    assert (row.kind, row.via, row.answer, row.reason) == (
        "reminder",
        "simulated",
        "accepted",
        None,
    )
    assert (row.expires_at - row.sent_at).total_seconds() == 18000
    named = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}
    assert hers.get("/student/check-in/status", headers=named).json()["badge"] == 1
    second = reminder(hers)
    assert (second.decision, second.outcome) == (rules.ALREADY_REMINDED, None)
    assert len(stand_in(hers).sent) == 1


def test_only_the_enrolled_device_is_answered_a_badge(hers: TestClient) -> None:
    """A reminder was sent and the check-in is pending. Her other device, one that names no
    subscription, and one whose place another took are each answered the same check-in and
    no badge."""
    status = "/student/check-in/status"
    elsewhere = "https://web.push.apple.com/another-made-up-subscription"

    def status_of(endpoint: str | None = ENDPOINT) -> dict[str, object]:
        named = {} if endpoint is None else {routes.DEVICE_HEADER: device_id_of(endpoint)}
        answer: dict[str, object] = hers.get(status, headers=named).json()
        return answer

    enrolled(hers)
    assert kept(hers).mark_reminded(TODAY, FOUR_O_CLOCK)
    mine = status_of()
    assert (mine["badge"], mine["this_device"], mine["pending"]) == (1, True, True)
    for endpoint in (elsewhere, None):
        other = status_of(endpoint)
        assert (other["badge"], other["this_device"], other["enrolled"]) == (0, False, True)
        for part in ("pending", "checked_in", "day", "version", "block"):
            assert other[part] == mine[part], part
    garbled = hers.get(status, headers={routes.DEVICE_HEADER: device_id_of(ENDPOINT).upper()})
    assert garbled.json()["badge"] == 0
    kept(hers).enroll(elsewhere, "made-up-key", "made-up-secret", FOUR_O_CLOCK, replace=True)
    assert status_of()["badge"] == 0
    assert status_of(elsewhere)["badge"] == 1


def test_a_test_message_has_no_badge_and_goes_once_a_minute(hers: TestClient) -> None:
    none = hers.post(TEST, headers=THIS_DEVICE)
    assert none.status_code == 409
    assert none.json() == {"said": "Reminders are off for this device."}
    enrolled(hers)
    first = hers.post(TEST, headers=THIS_DEVICE)
    assert first.status_code == 200
    assert first.json() == {
        "said": "Simulated: nothing was sent to Apple, and no test will arrive."
    }
    (request,) = stand_in(hers).sent
    assert json.loads(opened(request.body)) == {
        "web_push": 8030,
        "notification": {
            "title": "Time for your check-in",
            "body": "Check your homework list.",
            "navigate": f"{OPENS_AT}/student/check-in",
        },
    }
    headers = headers_of(request)
    assert headers == {
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": "60",
        "Urgency": "normal",
        "Authorization": headers["Authorization"],
    }
    assert kept(hers).day(TODAY).reminded_at is None
    soon = hers.post(TEST, headers=THIS_DEVICE)
    assert soon.status_code == 429
    assert soon.json() == {
        "said": "The last test was less than a minute ago. Try again in a minute."
    }
    assert len(stand_in(hers).sent) == 1
    assert [row.kind for row in kept(hers).sends()] == ["test"]


def test_a_test_the_service_refuses_or_never_answers_is_never_called_sent(
    hers: TestClient,
) -> None:
    enrolled(hers)
    with_transport(hers, StandInTransport([PushAnswer("unknown", None, gone=False)]))
    unknown = hers.post(TEST, headers=THIS_DEVICE)
    assert unknown.status_code == 200
    assert unknown.json() == {
        "said": "Simulated: the test got no answer. Nothing was sent to Apple."
    }


def test_an_unknown_answer_keeps_the_day_reminded_and_nothing_is_sent_twice(
    hers: TestClient,
) -> None:
    enrolled(hers)
    transport = StandInTransport([PushAnswer("unknown", None, gone=False)])
    with_transport(hers, transport)
    sent = reminder(hers)
    assert (sent.decision, sent.outcome) == (rules.SEND, "unknown")
    assert kept(hers).day(TODAY).reminded_at is not None
    assert reminder(hers).decision == rules.ALREADY_REMINDED
    assert len(transport.sent) == 1
    assert [row.answer for row in kept(hers).sends()] == ["unknown"]


def test_a_refusal_clears_the_reminder_mark_and_a_gone_device_is_removed(
    hers: TestClient,
) -> None:
    enrolled(hers)
    transport = StandInTransport(
        [
            PushAnswer("refused", "403 BadJwtToken", gone=False),
            PushAnswer("refused", "410 Unregistered", gone=True),
        ]
    )
    with_transport(hers, transport)
    refused = reminder(hers)
    assert (refused.decision, refused.outcome) == (rules.SEND, "refused")
    assert "403 BadJwtToken" in refused.said
    assert kept(hers).day(TODAY).reminded_at is None
    assert kept(hers).device() is not None
    gone = reminder(hers)
    assert gone.outcome == "refused"
    assert kept(hers).device() is None
    assert [row.reason for row in kept(hers).sends()] == ["410 Unregistered", "403 BadJwtToken"]
    assert reminder(hers).decision == rules.NO_DEVICE
    assert len(transport.sent) == 2


class Breaks:
    """A transport that fails partway, after the message may have left."""

    via = APPLE

    def __init__(self) -> None:
        self.asked = 0

    def send(self, request: PushRequest) -> PushAnswer:
        self.asked += 1
        msg = "the connection broke"
        raise RuntimeError(msg)


def test_a_send_that_breaks_midway_leaves_an_unknown_row_and_is_not_repeated(
    hers: TestClient,
) -> None:
    enrolled(hers)
    transport = Breaks()
    with_transport(hers, transport)
    sent = reminder(hers)
    assert (sent.decision, sent.outcome) == (rules.SEND, "unknown")
    assert [row.answer for row in kept(hers).sends()] == ["unknown"]
    assert kept(hers).day(TODAY).reminded_at is not None
    assert reminder(hers).decision == rules.ALREADY_REMINDED
    assert transport.asked == 1


def test_a_message_opens_the_set_address_whoever_presses_and_wherever_from(
    hers: TestClient,
) -> None:
    """A parent presses from an address of this machine and she from another: what either
    message opens is the one address the trial copy was started with."""
    enrolled(hers)
    for origin, passphrase, press in (
        ("https://127.0.0.1:8001", THEIRS, "/parent/check-in-trial/send"),
        ("https://localhost:8001", HERS, TEST),
    ):
        device = TestClient(
            hers.app, base_url=origin, follow_redirects=False, headers={"Origin": origin}
        )
        signed_in(device, passphrase)
        assert device.post(press, headers=THIS_DEVICE).status_code in (200, 303)
    opened_at = [
        json.loads(opened(request.body))["notification"]["navigate"]
        for request in stand_in(hers).sent
    ]
    assert opened_at == [f"{OPENS_AT}/student/check-in"] * 2


@pytest.mark.parametrize(
    ("answer", "test", "apples", "simulated"),
    [
        (
            PushAnswer("accepted", None, gone=False),
            True,
            "Apple accepted the test. It should arrive within a minute.",
            "Simulated: nothing was sent to Apple, and no test will arrive.",
        ),
        (
            PushAnswer("accepted", None, gone=False),
            False,
            "Apple accepted the reminder.",
            "Simulated: nothing was sent to Apple, and no reminder will arrive.",
        ),
        (
            PushAnswer("refused", "403 BadJwtToken", gone=False),
            True,
            "Apple refused the test: 403 BadJwtToken.",
            "Simulated refusal of the test: 403 BadJwtToken. Nothing was sent to Apple.",
        ),
        (
            PushAnswer("refused", None, gone=False),
            False,
            "Apple refused the reminder: no reason given.",
            "Simulated refusal of the reminder: no reason given. Nothing was sent to Apple.",
        ),
        (
            PushAnswer("unknown", None, gone=False),
            True,
            "Blossom could not tell whether Apple accepted the test.",
            "Simulated: the test got no answer. Nothing was sent to Apple.",
        ),
        (
            PushAnswer("unknown", None, gone=False),
            False,
            "Blossom could not tell whether Apple accepted the reminder.",
            "Simulated: the reminder got no answer. Nothing was sent to Apple.",
        ),
    ],
)
def test_every_answer_names_apple_or_says_it_was_simulated(
    hers: TestClient, answer: PushAnswer, test: bool, apples: str, simulated: str
) -> None:
    """The same answer from the two transports is told apart in words, and each send is kept
    with the transport it went by."""

    class Apples(StandInTransport):
        via = APPLE

    enrolled(hers)
    for transport, said in ((Apples([answer]), apples), (StandInTransport([answer]), simulated)):
        with_transport(hers, transport)
        kept(hers).clear_day(TODAY)
        # Enrolling the same phone again keeps its test minute, so it is enrolled afresh.
        kept(hers).stop()
        kept(hers).enroll(ENDPOINT, P256DH, padless(AUTH), FOUR_O_CLOCK, replace=False)
        assert hers.portal is not None
        sent: routes.Sent = hers.portal.call(
            partial(routes.send_reminder, state_of(hers), test=test, asking=device_id_of(ENDPOINT))
        )
        assert sent.said == said
        assert kept(hers).sends()[0].via == transport.via


def test_no_log_line_of_a_whole_run_holds_an_address_a_key_a_token_or_homework(
    hers: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    store_of(hers).report_status(
        MURAL.assignment_id,
        "not_yet",
        "paint note sentinel",
        expected_head=None,
        now=datetime(2026, 8, 18, 20, 0, tzinfo=UTC),
        today=date(2026, 8, 18),
    )
    enrolled(hers)
    assert hers.post(TEST, headers=THIS_DEVICE).status_code == 200
    simulated = headers_of(stand_in(hers).sent[0])["Authorization"]
    tokens: list[str] = []

    def accepted(request: httpx.Request) -> httpx.Response:
        tokens.append(request.headers["authorization"])
        return httpx.Response(201)

    with_transport(hers, ApplePushTransport(transport=httpx.MockTransport(accepted)))
    assert reminder(hers).outcome == "accepted"
    page = hers.get("/student/due-this-week?check_in=open", headers={"Accept": "text/html"})
    assert "Mural sketch sentinel" in page.text
    assert hers.get("/student/check-in/status").status_code == 200
    opening = hers.get("/student/check-in", headers={"Accept": "text/html"})
    assert opening.status_code == 200
    (token,) = tokens
    assert token == simulated
    assert token.split("t=")[1].split(",")[0] not in page.text
    key = state_of(hers).push_key
    assert key is not None
    secrets = (
        ENDPOINT,
        "MadeUpSubscriptionSentinel4",
        P256DH,
        padless(AUTH),
        token,
        token.split("t=")[1].split(",")[0],
        key,
        "Mural sketch sentinel",
        "paint note sentinel",
    )
    lines = [record.getMessage() + str(record.args) for record in caplog.records]
    assert lines
    for secret in secrets:
        assert not [line for line in lines if secret in line]


OURS_ON_THE_WIRE = {"content-encoding", "content-type", "ttl", "urgency", "authorization"}
"""The headers a message is sent with that this application gives it."""
CLIENTS_ON_THE_WIRE = {
    "accept",
    "accept-encoding",
    "connection",
    "content-length",
    "host",
    "user-agent",
}
"""The headers the HTTP client adds to any request it sends."""


def apples_answer(request: httpx.Request, *, public_key: str, now: datetime) -> httpx.Response:
    """What Apple's push service answers by the rules its page states, and refusing any Topic,
    which is stricter than that page: it refused one that kept to the stated rule."""

    def refused(reason: str, status: int = 400) -> httpx.Response:
        return httpx.Response(status, json={"reason": reason})

    ttl = request.headers.get("ttl", "")
    if not (ttl.isascii() and ttl.isdigit() and int(ttl) > 0):
        return refused("BadTtl")
    if request.headers.get("urgency", "normal") not in {"very-low", "low", "normal", "high"}:
        return refused("BadUrgency")
    if "topic" in request.headers:
        return refused("BadWebPushTopic")
    if request.headers.get("content-encoding") != "aes128gcm":
        return refused("BadWebPushRequest")
    if len(request.content) > 4096:
        return refused("PayloadTooLarge", 413)
    authorization = request.headers.get("authorization", "")
    claims = verified_token(authorization)
    if claims is None:
        return refused("BadAuthorizationHeader", 403)
    if authorization.split("k=")[1] != public_key:
        return refused("VapidPkHashMismatch", 403)
    subject, expires = str(claims["sub"]), claims["exp"]
    if (
        claims["aud"] != f"https://{request.url.host}"
        or not subject.startswith(("mailto:", "https:"))
        or not isinstance(expires, int)
        or not now.timestamp() < expires <= now.timestamp() + 86400
    ):
        return refused("BadJwtToken", 403)
    return httpx.Response(201)


def at(client: TestClient, moment: datetime) -> None:
    """Move a running trial copy's real clock to ``moment``."""
    state = dataclasses.replace(state_of(client), real_clock=fixture_clock(moment))
    setattr(client.app.state, STATE_ATTRIBUTE, state)  # type: ignore[attr-defined]


def test_both_messages_leave_this_machine_in_a_form_apple_documents_with_one_token(
    hers: TestClient,
) -> None:
    """Through the transport for real use with the network replaced, so what is judged is
    what would leave: a test, then the reminder five minutes later."""
    enrolled(hers)
    public_key = web_push.public_key_text(web_push.key_from_text(state_of(hers).push_key or ""))
    left: list[httpx.Request] = []

    def service(request: httpx.Request) -> httpx.Response:
        left.append(request)
        now = state_of(hers).real_clock.now()
        return apples_answer(request, public_key=public_key, now=now)

    with_transport(hers, ApplePushTransport(transport=httpx.MockTransport(service)))

    test = hers.post(TEST, headers=THIS_DEVICE)
    at(hers, FOUR_O_CLOCK + timedelta(minutes=5))
    sent = reminder(hers)

    assert test.json() == {"said": "Apple accepted the test. It should arrive within a minute."}
    assert sent.said == "Apple accepted the reminder."
    assert [request.headers["ttl"] for request in left] == ["60", "17700"]
    for request in left:
        assert set(request.headers.keys()) == OURS_ON_THE_WIRE | CLIENTS_ON_THE_WIRE
    assert len({request.headers["authorization"] for request in left}) == 1


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"Topic": "check-in"}, "BadWebPushTopic"),
        ({"TTL": "0"}, "BadTtl"),
        ({"TTL": "soon"}, "BadTtl"),
        ({"Urgency": "at once"}, "BadUrgency"),
        ({"Content-Encoding": "aesgcm"}, "BadWebPushRequest"),
        ({"Authorization": "vapid t=a.b.c, k=d"}, "BadAuthorizationHeader"),
    ],
)
def test_the_judge_above_refuses_what_apple_says_it_refuses(
    hers: TestClient, changed: dict[str, str], reason: str
) -> None:
    enrolled(hers)
    assert hers.post(TEST, headers=THIS_DEVICE).status_code == 200
    (made,) = stand_in(hers).sent
    public_key = web_push.public_key_text(web_push.key_from_text(state_of(hers).push_key or ""))

    def answer(headers: dict[str, str], key: str, now: datetime) -> httpx.Response:
        request = httpx.Request("POST", made.endpoint, headers=headers, content=made.body)
        return apples_answer(request, public_key=key, now=now)

    good = headers_of(made)
    assert answer(good, public_key, FOUR_O_CLOCK).status_code == 201
    assert answer(good | changed, public_key, FOUR_O_CLOCK).json() == {"reason": reason}
    assert answer(good, "another", FOUR_O_CLOCK).json() == {"reason": "VapidPkHashMismatch"}
    for moment in (FOUR_O_CLOCK - timedelta(hours=13), FOUR_O_CLOCK + timedelta(hours=12)):
        assert answer(good, public_key, moment).json() == {"reason": "BadJwtToken"}


def test_one_token_serves_a_trial_copy_for_eleven_hours_and_is_then_renewed(
    hers: TestClient,
) -> None:
    enrolled(hers)

    for later in (
        timedelta(0),
        timedelta(minutes=1),
        timedelta(hours=10, minutes=59),
        timedelta(hours=11),
        timedelta(hours=11, minutes=1),
    ):
        at(hers, FOUR_O_CLOCK + later)
        assert hers.post(TEST, headers=THIS_DEVICE).status_code == 200, later

    first, second, third, fourth, fifth = [
        headers_of(request)["Authorization"] for request in stand_in(hers).sent
    ]
    assert first == second == third != fourth == fifth
    claims = verified_token(fourth)
    assert claims is not None
    assert claims["exp"] == int((FOUR_O_CLOCK + timedelta(hours=23)).timestamp())


def test_a_press_that_hands_nothing_over_makes_no_token(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[str] = []
    signed = web_push.vapid_authorization

    def counted(
        key: ec.EllipticCurvePrivateKey, *, audience: str, subject: str, expires: int
    ) -> str:
        made.append(audience)
        return signed(key, audience=audience, subject=subject, expires=expires)

    monkeypatch.setattr(web_push, "vapid_authorization", counted)

    assert hers.post(TEST, headers=THIS_DEVICE).status_code == 409
    assert reminder(hers).decision == rules.NO_DEVICE
    assert made == []
    enrolled(hers)
    assert hers.post(TEST, headers=THIS_DEVICE).status_code == 200
    assert hers.post(TEST, headers=THIS_DEVICE).status_code == 429
    assert reminder(hers).decision == rules.SEND
    assert reminder(hers).decision == rules.ALREADY_REMINDED
    assert made == ["https://web.push.apple.com"]


def test_the_script_is_served_only_under_the_flag_and_is_the_pinned_text(
    hers: TestClient,
) -> None:
    served = hers.get(SCRIPT)
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("text/javascript")
    assert served.headers["cache-control"] == "no-store"
    assert served.text.startswith("// SPDX-License-Identifier: AGPL-3.0-or-later\n")
    assert len(served.text.splitlines()) < 700
    assert hashlib.sha256(served.content).hexdigest() == SCRIPT_SHA256, (
        "The check-in's script changed: run its browser journeys again, then pin the new value."
    )
