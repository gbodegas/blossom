# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that what the check-in keeps agrees with what its pages say when a store write
fails: each press that writes is repeated with its first write failing, then its second,
and so on, and after every failure the database file is what it was and the words claim
nothing that was not kept. A message that was handed over is never denied, and the presses
and pages that only read write nothing."""

import base64
import dataclasses
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from functools import partial
from html.parser import HTMLParser
from itertools import count
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom import check_in as rules
from blossom.app import OUTCOME_UNKNOWN, create_app
from blossom.dependencies import STATE_ATTRIBUTE
from blossom.routes import check_in as routes
from blossom.routes import check_in_parent as parent
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in import UNKNOWN, CheckInStore, device_id_of
from blossom.stores.project_state import Assignment
from blossom.web_push import PushAnswer, PushRequest
from tests.support import (
    HERS,
    THEIRS,
    fixture_clock,
    fixture_settings,
    signed_in,
    state_of,
    store_of,
    words,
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
SAVE = f"{HOME}/save"
FINISH = f"{HOME}/finish"
UNDO = f"{HOME}/undo"
OUTCOME = f"{HOME}/outcome"
STOP_SAVE = f"{HOME}/stop-save"
DRAWS = f"{HOME}/page"
REMIND = f"{HOME}/remind"
TEST = f"{HOME}/test"
STOP = f"{HOME}/stop"
STATUS = f"{HOME}/status"
PAGE = {"Accept": "text/html"}
ESSAY = Assignment(
    assignment_id="assignment-made-up-essay",
    course="English",
    title="Lighthouse essay sentinel",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)
CARD = f"{HOME}/homework/{ESSAY.assignment_id}"
BOTH_ANSWERS = {"f": "1", "q": "turned_in", "go": "save"}
"""A card's Save with both of her answers, so it writes both of her reports."""
WRITES = frozenset({"INSERT", "UPDATE", "DELETE", "REPLACE"})
"""The first word of every statement that changes a row."""
MOST = 40
"""More writes than any one press makes: a loop that reaches it has not ended."""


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


class Tally:
    """Counts the statements that change a row, on every connection it is given to, and
    fails the one it is armed for."""

    def __init__(self) -> None:
        self.writes = 0
        self.fails_at = 0
        self.failed = False

    def arm(self, nth: int) -> None:
        """Count from zero again and fail the ``nth`` write from here; 0 fails none."""
        self.writes, self.fails_at, self.failed = 0, nth, False

    def note(self, statement: str) -> None:
        """Count a statement that writes, and raise a made-up store error at the armed one."""
        if statement.split(None, 1)[0].upper() not in WRITES:
            return
        self.writes += 1
        if self.writes == self.fails_at:
            self.failed = True
            msg = "made-up: disk I/O error"
            raise sqlite3.OperationalError(msg)


class Counted:
    """A store's connection with every statement shown to a tally first. Anything else is
    the connection's own."""

    def __init__(self, real: sqlite3.Connection, tally: Tally) -> None:
        self._real = real
        self._tally = tally

    def execute(self, statement: str, *given: object) -> sqlite3.Cursor:
        """The connection's ``execute``, after the tally."""
        self._tally.note(statement)
        return self._real.execute(statement, *given)  # type: ignore[arg-type]

    def executemany(self, statement: str, *given: object) -> sqlite3.Cursor:
        """The connection's ``executemany``, after the tally."""
        self._tally.note(statement)
        return self._real.executemany(statement, *given)  # type: ignore[arg-type]

    def __enter__(self) -> sqlite3.Connection:
        return self._real.__enter__()

    def __exit__(self, *raised: object) -> object:
        return self._real.__exit__(*raised)  # type: ignore[arg-type]

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


class Handing:
    """A transport that sends nothing. It keeps what it was handed, arms the tally at the
    hand-over, and answers as it was told to."""

    via = "simulated"

    def __init__(self, tally: Tally, nth: int, answer: PushAnswer) -> None:
        self.tally = tally
        self.nth = nth
        self.answer = answer
        self.sent: list[PushRequest] = []

    def send(self, request: PushRequest, begun: Callable[[], None]) -> PushAnswer:
        """Keep the message, arm the tally and give the answer."""
        begun()
        self.sent.append(request)
        self.tally.arm(self.nth)
        return self.answer


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy on a school afternoon, her signed in, one homework due today.
    A store error no page answers comes back as the server's 500."""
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
        app,
        base_url=ORIGIN,
        follow_redirects=False,
        headers={"Origin": ORIGIN},
        raise_server_exceptions=False,
    ) as client:
        signed_in(client, HERS)
        records = store_of(client)
        records._connection.execute("DELETE FROM assignments")
        records._connection.commit()
        records.upsert_assignments([ESSAY])
        yield client


@pytest.fixture
def tally(hers: TestClient, monkeypatch: pytest.MonkeyPatch) -> Tally:
    """A tally shown every statement of the record's store and of the check-in's."""
    made = Tally()
    for store in (store_of(hers), kept(hers)):
        monkeypatch.setattr(store, "_connection", Counted(store._connection, made))
    return made


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table in the copy's database file, read on a connection of the
    test's own."""
    reader = sqlite3.connect(state_of(client).settings.database_path)
    try:
        tables = [
            str(name)
            for (name,) in reader.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        return {
            table: reader.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()  # noqa: S608
            for table in tables
        }
    finally:
        reader.close()


class _Forms(HTMLParser):
    """Reads each form of a page the way a browser with scripts off would send it: hidden
    fields always, a box or a choice only when checked, with every address one of its
    buttons sends it to."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[set[str], dict[str, str]]] = []
        self._open = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append(({given.get("action", "")}, {}))
            self._open = True
        elif self._open and tag == "button" and "formaction" in given:
            self.forms[-1][0].add(given["formaction"])
        elif self._open and tag == "input" and "name" in given:
            chosen = given.get("type") not in {"checkbox", "radio"} or "checked" in given
            if chosen:
                self.forms[-1][1][given["name"]] = given.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._open = False


def form_to(page: Response, action: str) -> dict[str, str]:
    """The fields of the page's first form with a button that sends it to ``action``."""
    reader = _Forms()
    reader.feed(page.text)
    for actions, fields in reader.forms:
        if action in actions:
            return dict(fields)
    raise AssertionError(page.text)


def shown(client: TestClient, address: str = HOME) -> str:
    """The words of a page of hers, read afresh."""
    page = client.get(address, headers=PAGE)
    assert page.status_code == 200, page.text
    return words(page.text)


def through_each_failure(
    client: TestClient,
    tally: Tally,
    press: Callable[[], Response],
    failed: Callable[[Response], None],
) -> tuple[int, Response]:
    """Press with the first write failing, then the second, and so on until a press runs
    with no failure. After each failure the database file is what it was, and ``failed``
    checks the answer. The number of presses that failed, and the answer of the last."""
    before = dump(client)
    for nth in range(1, MOST):
        tally.arm(nth)
        answer = press()
        if not tally.failed:
            tally.arm(0)
            return nth - 1, answer
        tally.arm(0)
        assert dump(client) == before, nth
        failed(answer)
    raise AssertionError(MOST)


def not_sure(answer: Response) -> None:
    """A press of hers the store failed under says only that it is not sure it saved."""
    assert answer.status_code == 500, answer.text
    assert routes.NOT_SURE_SAVED in words(answer.text)


def saved_card(client: TestClient) -> str:
    """Save the essay's card with both answers, and return the save's key."""
    sent = {**form_to(client.get(CARD, headers=PAGE), SAVE), **BOTH_ANSWERS}
    answer = client.post(SAVE, data=sent, headers=PAGE)
    assert answer.status_code == 303, answer.text
    return sent["key"]


def test_a_save_that_fails_at_any_write_keeps_nothing_and_never_says_saved(
    hers: TestClient, tally: Tally
) -> None:
    sent = {**form_to(hers.get(CARD, headers=PAGE), SAVE), **BOTH_ANSWERS}
    list_before = shown(hers)

    def failed(answer: Response) -> None:
        not_sure(answer)
        assert shown(hers) == list_before
        checked = hers.post(OUTCOME, data={**sent, "go": "check"}, headers=PAGE)
        assert routes.STILL_CHECKING in words(checked.text)

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(SAVE, data=sent, headers=PAGE), failed
    )

    # Two reports, the key, the saved row, and the day's version in two statements.
    assert failures >= 6
    assert answer.status_code == 303
    assert sent["key"] in answer.headers["location"]
    assert shown(hers) != list_before


def test_a_stopped_save_that_fails_keeps_no_key_and_never_says_stopped(
    hers: TestClient, tally: Tally
) -> None:
    sent = {**form_to(hers.get(CARD, headers=PAGE), SAVE), **BOTH_ANSWERS, "go": "stop"}

    def failed(answer: Response) -> None:
        not_sure(answer)
        checked = hers.post(OUTCOME, data={**sent, "go": "check"}, headers=PAGE)
        assert routes.STILL_CHECKING in words(checked.text)

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(STOP_SAVE, data=sent, headers=PAGE), failed
    )

    assert failures == 1
    assert answer.status_code == 409
    assert routes.STILL_CHECKING not in words(answer.text)
    assert routes.NOT_SURE_SAVED not in words(answer.text)
    assert [row[:2] for row in dump(hers)["check_in_saves"]] == [(sent["key"], "stopped")]


def test_a_check_in_that_fails_at_any_write_keeps_no_record_and_never_says_checked_in(
    hers: TestClient, tally: Tally
) -> None:
    sent = form_to(hers.get(HOME, headers=PAGE), FINISH)
    list_before = shown(hers)

    def failed(answer: Response) -> None:
        not_sure(answer)
        assert shown(hers) == list_before

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(FINISH, data=sent, headers=PAGE), failed
    )

    # The record, and the day's version in two statements.
    assert failures >= 3
    assert answer.status_code == 303
    assert shown(hers) != list_before


def test_an_undo_from_the_list_that_fails_at_any_write_takes_nothing_back(
    hers: TestClient, tally: Tally
) -> None:
    key = saved_card(hers)
    list_before = shown(hers, f"{HOME}?saved={key}")
    sent = form_to(hers.get(f"{HOME}?saved={key}", headers=PAGE), UNDO)

    def failed(answer: Response) -> None:
        not_sure(answer)
        assert shown(hers, f"{HOME}?saved={key}") == list_before

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(UNDO, data=sent, headers=PAGE), failed
    )

    # Two reports taken back, the saved row, and the day's version in two statements.
    assert failures >= 5
    assert answer.status_code == 303
    assert shown(hers, f"{HOME}?saved={key}") != list_before


def test_an_undo_from_a_card_that_fails_at_any_write_still_offers_that_undo(
    hers: TestClient, tally: Tally
) -> None:
    saved_card(hers)
    sent = {**form_to(hers.get(CARD, headers=PAGE), UNDO), "go": "undo"}

    def failed(answer: Response) -> None:
        assert answer.status_code == 500, answer.text
        assert form_to(answer, UNDO)["saved"] == sent["saved"]

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(UNDO, data=sent, headers=PAGE), failed
    )

    assert failures >= 5
    assert answer.status_code == 200
    with pytest.raises(AssertionError):
        form_to(answer, UNDO)


@pytest.mark.parametrize("replace", [True, False], ids=["a replacement", "an ordinary press"])
def test_an_enrollment_that_fails_at_any_write_leaves_the_enrolled_phone(
    hers: TestClient, tally: Tally, *, replace: bool
) -> None:
    """A replacement writes four times, the enrollment version and the restore counter among
    them, and a failure at any of them leaves phone A; an ordinary press from phone B writes
    nothing at all and is refused, with phone A kept."""
    first = {"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}
    body: dict[str, object] = {**first, "endpoint": PHONE_B}
    if replace:
        body["replace"] = True
    assert hers.post(REMIND, json=first).status_code == 200
    kept_before = dump(hers)["check_in_device"]

    def failed(answer: Response) -> None:
        # No answer the script can read: it says it could not tell and asks the status once.
        assert answer.status_code == 500
        assert routes.ON not in answer.text
        status = hers.get(STATUS, headers=named(PHONE_A)).json()
        assert (status["enrolled"], status["this_device"]) == (True, True)

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(REMIND, json=body), failed
    )

    device = kept(hers).device()
    assert device is not None
    if replace:
        assert failures == 4
        assert (answer.status_code, answer.json()) == (200, {"said": routes.ON})
        assert device.device_id == device_id_of(PHONE_B)
    else:
        assert failures == 0
        assert (answer.status_code, answer.json()) == (409, {"said": routes.OTHER_DEVICE})
        assert dump(hers)["check_in_device"] == kept_before


def test_a_stop_that_fails_leaves_reminders_on_and_never_says_off(
    hers: TestClient, tally: Tally
) -> None:
    assert hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}).is_success

    def failed(answer: Response) -> None:
        assert answer.status_code == 500
        assert routes.OFF not in answer.text
        assert hers.get(STATUS, headers=named(PHONE_A)).json()["this_device"] is True
        assert kept(hers).device() is not None

    failures, answer = through_each_failure(
        hers,
        tally,
        lambda: hers.post(
            STOP,
            headers={**named(PHONE_A), routes.ENROLLMENT_HEADER: str(kept(hers).enrollment())},
        ),
        failed,
    )

    # The removal and the restore counter.
    assert failures == 2
    assert (answer.status_code, answer.json()) == (200, {"said": routes.OFF})
    assert kept(hers).device() is None


def test_a_parents_turn_off_that_fails_leaves_reminders_on_and_never_says_off(
    hers: TestClient, tally: Tally
) -> None:
    assert hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}).is_success
    hers.cookies.clear()
    signed_in(hers, THEIRS)

    def failed(answer: Response) -> None:
        said = words(answer.text)
        assert answer.status_code == 500
        assert OUTCOME_UNKNOWN in said
        assert parent.OFF_NOW not in said
        assert parent.TURNED_OFF not in said
        assert parent.ON_FOR_A_PHONE in shown(hers, parent.PAGE)

    failures, answer = through_each_failure(
        hers, tally, lambda: hers.post(parent.TURN_OFF, headers=PAGE), failed
    )

    # The removal and the restore counter.
    assert failures == 2
    assert answer.status_code == 303
    assert parent.TURNED_OFF in shown(hers, answer.headers["location"])
    assert kept(hers).device() is None


def test_presses_and_pages_that_only_read_write_nothing(hers: TestClient, tally: Tally) -> None:
    """The list, a card, the status answer, a press that only draws, "Check again", a plain
    form's Stop, a test another phone asks for, a test with no phone enrolled, and the
    parent's page."""
    card = hers.get(CARD, headers=PAGE)
    carried = {**form_to(card, SAVE), **BOTH_ANSWERS}
    before = dump(hers)
    tally.arm(0)

    assert hers.get(HOME, headers=PAGE).status_code == 200
    assert hers.get(CARD, headers=PAGE).status_code == 200
    assert hers.get(STATUS).status_code == 200
    assert hers.post(DRAWS, data={**carried, "go": "keep"}, headers=PAGE).status_code == 200
    assert hers.post(OUTCOME, data={**carried, "go": "check"}, headers=PAGE).status_code == 200
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 409
    assert tally.writes == 0

    assert hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}).is_success
    enrolled = dump(hers)
    tally.arm(0)
    assert hers.post(STOP, headers=PAGE).status_code == 303
    assert hers.post(TEST, headers=named(PHONE_B)).status_code == 403
    assert hers.post(TEST).status_code == 403
    assert hers.post(STOP, headers=named(PHONE_B)).status_code == 403
    assert hers.get(STATUS, headers=named(PHONE_A)).status_code == 200
    hers.cookies.clear()
    signed_in(hers, THEIRS)
    tally.arm(0)
    assert hers.get(parent.PAGE, headers=PAGE).status_code == 200
    assert tally.writes == 0
    assert before != enrolled
    assert dump(hers) == enrolled


def with_transport(client: TestClient, transport: Handing) -> None:
    """Give a running copy this transport to hand its messages to."""
    state = dataclasses.replace(state_of(client), push_transport=transport)
    setattr(client.app.state, STATE_ATTRIBUTE, state)  # type: ignore[attr-defined]


def test_a_test_that_fails_before_the_hand_over_keeps_no_send_and_hands_nothing_over(
    hers: TestClient, tally: Tally
) -> None:
    """The send's row, the trimming of old sends and the test's minute are one transaction:
    a failure at any of the three keeps none of them, so no send is on record for a
    message that was never handed over."""
    assert hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}).is_success
    transport = Handing(tally, 0, PushAnswer("accepted", None, gone=False))
    with_transport(hers, transport)
    before = dump(hers)

    failures = 0
    for nth in count(1):
        assert nth < MOST
        tally.arm(nth)
        answer = hers.post(TEST, headers=named(PHONE_A))
        if transport.sent:
            break
        assert tally.failed
        assert answer.status_code == 500
        assert dump(hers) == before, nth
        failures += 1

    assert failures == 3
    assert answer.status_code == 200
    assert len(transport.sent) == 1
    assert [send.answer for send in kept(hers).sends()] == ["accepted"]


AFTER_THE_HAND_OVER = {
    "a test, the answer": (True, 1, PushAnswer("accepted", None, gone=False)),
    "a test of a phone that is gone, the answer": (
        True,
        1,
        PushAnswer("refused", "410", gone=True),
    ),
    "a test of a phone that is gone, the removal": (
        True,
        2,
        PushAnswer("refused", "410", gone=True),
    ),
    "a refused reminder, the answer": (False, 1, PushAnswer("refused", "400", gone=False)),
    "a refused reminder, the mark": (False, 2, PushAnswer("refused", "400", gone=False)),
    "a reminder to a phone that is gone, the removal": (
        False,
        3,
        PushAnswer("refused", "410", gone=True),
    ),
}
"""Each write that follows a hand-over: whether the message is a test, which write after
the hand-over fails, and what the push service answered."""


@pytest.mark.parametrize("which", sorted(AFTER_THE_HAND_OVER))
def test_a_failure_after_the_hand_over_never_denies_the_send_and_keeps_all_or_nothing(
    hers: TestClient, tally: Tally, which: str
) -> None:
    """The answer, a refused reminder's mark taken back and a gone phone's removal are one
    transaction. When it fails the send stays as it was kept before the hand-over, its
    answer unknown, the day reminded and the phone enrolled, and the press says the answer
    is not known: never that it did not go through."""
    test, nth, pushed = AFTER_THE_HAND_OVER[which]
    assert hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}).is_success
    transport = Handing(tally, nth, pushed)
    with_transport(hers, transport)
    kind = routes.TEST if test else routes.REMINDER
    unknown = routes.SIMULATED_UNKNOWN.format(kind=kind)

    if test:
        answer = hers.post(TEST, headers=named(PHONE_A))
        came_to = (answer.status_code, answer.json()["said"])
    else:
        assert hers.portal is not None
        sent: routes.Sent = hers.portal.call(
            partial(routes.send_reminder, state_of(hers), test=False)
        )
        came_to = (200, sent.said)
        assert (sent.decision, sent.outcome) == (rules.SEND, UNKNOWN)
    tally.arm(0)

    assert tally.fails_at == 0
    assert len(transport.sent) == 1
    assert came_to == (200, unknown)
    assert routes.DID_NOT_GO_THROUGH not in came_to[1]
    store = kept(hers)
    assert [(send.kind, send.answer, send.reason) for send in store.sends()] == [
        (kind, UNKNOWN, None)
    ]
    device = store.device()
    assert device is not None
    assert device.device_id == device_id_of(PHONE_A)
    if test:
        # The minute was kept before the hand-over, so no second test can follow it.
        assert device.last_test_at == FOUR_O_CLOCK
        again = hers.post(TEST, headers=named(PHONE_A))
        assert (again.status_code, len(transport.sent)) == (429, 1)
    else:
        assert store.day(TODAY).reminded_at == FOUR_O_CLOCK
        assert hers.portal is not None
        second: routes.Sent = hers.portal.call(
            partial(routes.send_reminder, state_of(hers), test=False)
        )
        assert (second.decision, len(transport.sent)) == (rules.ALREADY_REMINDED, 1)


def test_a_reminder_that_fails_before_the_hand_over_keeps_no_send_and_no_mark(
    hers: TestClient, tally: Tally
) -> None:
    """The send's row, the trimming of old sends, the day's mark and the raise of the restore
    counter are one transaction."""
    assert hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH}).is_success
    transport = Handing(tally, 0, PushAnswer("accepted", None, gone=False))
    with_transport(hers, transport)
    before = dump(hers)
    assert hers.portal is not None

    failures = 0
    for nth in count(1):
        assert nth < MOST
        tally.arm(nth)
        try:
            hers.portal.call(partial(routes.send_reminder, state_of(hers), test=False))
        except sqlite3.OperationalError:
            assert not transport.sent
            assert dump(hers) == before, nth
            failures += 1
            continue
        break

    # The send's row, the trimming, the day's mark in two statements, and the restore
    # counter.
    assert failures == 5
    assert len(transport.sent) == 1
    assert kept(hers).day(TODAY).reminded_at == FOUR_O_CLOCK
    assert [send.answer for send in kept(hers).sends()] == ["accepted"]


def test_the_sweep_and_the_signing_key_at_a_start_keep_all_or_nothing(tmp_path: Path) -> None:
    """A start's sweep that fails at any of its four statements removes nothing, and a
    signing key whose write fails is not kept, so the next start makes the one key."""
    connection = sqlite3.connect(
        tmp_path / "made-up.sqlite3", check_same_thread=False, isolation_level=None
    )
    store = CheckInStore(connection, fixture_clock(FOUR_O_CLOCK))
    old = (TODAY - timedelta(days=30)).isoformat()
    connection.execute("INSERT INTO check_in_days (day) VALUES (?)", (old,))
    connection.execute("INSERT INTO check_in_records VALUES (?, ?, 'list')", (old, old))
    connection.execute("INSERT INTO check_in_saves VALUES ('k', 'saved', ?, ?, NULL)", (old, old))
    connection.execute(
        "INSERT INTO check_in_saved_rows (save_key, assignment_id) VALUES ('k', 'made-up')"
    )
    tables = ("check_in_days", "check_in_records", "check_in_saves", "check_in_saved_rows")

    def rows() -> list[int]:
        return [
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
            for table in tables
        ]

    tally = Tally()
    store._connection = Counted(connection, tally)  # type: ignore[assignment]
    for nth in (1, 2, 3, 4):
        tally.arm(nth)
        with pytest.raises(sqlite3.OperationalError):
            store.sweep(TODAY)
        assert rows() == [1, 1, 1, 1], nth
    tally.arm(1)
    with pytest.raises(sqlite3.OperationalError):
        store.signing_key(lambda: "made-up-key")
    assert connection.execute("SELECT COUNT(*) FROM check_in_keys").fetchone()[0] == 0

    tally.arm(0)
    store.sweep(TODAY)
    assert rows() == [0, 0, 0, 0]
    assert store.signing_key(lambda: "made-up-key") == "made-up-key"
    assert store.signing_key(lambda: "another") == "made-up-key"
    store.close()
