# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that an ordinary Remind me press never takes another phone's place: the store
decides each enrollment by the row it reads in the same transaction that writes, an
ordinary press while another phone is enrolled is refused with nothing written, only a
press that says ``"replace": true`` replaces it, enrolling the same phone again keeps its
minute between tests, and two enrollments at once are decided one after the other."""

import base64
import pathlib
import sqlite3
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.clock import FrozenClock
from blossom.routes import check_in as routes
from blossom.settings import Settings
from blossom.stores.check_in import (
    TEST_EVERY,
    CheckInStore,
    Enrolled,
    Enrollment,
    device_id_of,
)
from blossom.web_push import StandInTransport
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, fixture_clock, state_of

SECURE = "https://testserver"
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AFTERNOON = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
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
HOME = "/student/check-in"
REMIND = f"{HOME}/remind"
TEST = f"{HOME}/test"
STOP = f"{HOME}/stop"
STATUS = f"{HOME}/status"
WAIT_SECONDS = 5.0
"""How long a thread of the simultaneous cases waits for the other before the case fails."""


def press(endpoint: str, **more: object) -> dict[str, object]:
    """The JSON body of a Remind me press from the phone with this subscription."""
    return {"endpoint": endpoint, "p256dh": P256DH, "auth": AUTH, **more}


def named(endpoint: str) -> dict[str, str]:
    """The header a phone's script names its own device in."""
    return {routes.DEVICE_HEADER: device_id_of(endpoint)}


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One running household server with the check-in on, her signed in, for the module."""
    folder = tmp_path_factory.mktemp("enroll-safeguard")
    settings = Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
        }
    )
    app = create_app(settings, real_clock=fixture_clock(AFTERNOON))
    with TestClient(
        app, base_url=SECURE, follow_redirects=False, headers={"Origin": SECURE}
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        assert came_in.status_code == 303, came_in.text
        yield client


@pytest.fixture
def hers(server: TestClient) -> TestClient:
    """The module's server with no phone enrolled."""
    kept(server).stop()
    return server


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of the running server."""
    store = state_of(client).check_in
    assert store is not None
    return store


def device_row(client: TestClient) -> list[tuple[object, ...]]:
    """The device table's rows as the database file holds them, read on a connection of the
    test's own."""
    with sqlite3.connect(state_of(client).settings.database_path) as raw:
        return raw.execute("SELECT * FROM check_in_device").fetchall()


def sent_count(client: TestClient) -> int:
    """How many messages the stand-in transport was handed."""
    transport = state_of(client).push_transport
    assert type(transport) is StandInTransport
    return len(transport.sent)


def test_a_stale_pages_ordinary_press_is_refused_and_the_enrolled_phone_is_kept_as_it_was(
    hers: TestClient,
) -> None:
    assert hers.post(REMIND, json=press(PHONE_A)).status_code == 200
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 200
    before, handed = device_row(hers), sent_count(hers)
    assert before[0][-1] is not None

    refused = hers.post(REMIND, json=press(PHONE_B))

    assert (refused.status_code, refused.json()) == (409, {"said": routes.OTHER_DEVICE})
    assert device_row(hers) == before
    assert sent_count(hers) == handed
    status = hers.get(STATUS, headers=named(PHONE_B)).json()
    assert (status["enrolled"], status["this_device"]) == (True, False)


def test_her_press_of_remind_me_on_this_device_instead_takes_the_place_of_the_enrolled_phone(
    hers: TestClient,
) -> None:
    assert hers.post(REMIND, json=press(PHONE_A)).status_code == 200
    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 200

    replaced = hers.post(REMIND, json=press(PHONE_B, replace=True))

    assert (replaced.status_code, replaced.json()) == (200, {"said": routes.ON})
    device = kept(hers).device()
    assert device is not None
    assert (device.device_id, device.last_test_at) == (device_id_of(PHONE_B), None)
    handed = sent_count(hers)
    test = hers.post(TEST, headers=named(PHONE_A))
    assert (test.status_code, test.json()) == (403, {"said": routes.TEST_REFUSED})
    stop = hers.post(STOP, headers=named(PHONE_A))
    assert (stop.status_code, stop.json()) == (403, {"said": routes.STOP_REFUSED})
    assert kept(hers).device() == device
    assert sent_count(hers) == handed


def test_a_replacement_press_with_no_phone_enrolled_enrolls_it(hers: TestClient) -> None:
    answer = hers.post(REMIND, json=press(PHONE_B, replace=True))
    assert (answer.status_code, answer.json()) == (200, {"said": routes.ON})
    device = kept(hers).device()
    assert device is not None
    assert device.device_id == device_id_of(PHONE_B)


@pytest.mark.parametrize("replace", [False, True], ids=["ordinary", "replacement"])
def test_pressing_again_on_the_same_phone_keeps_its_row_and_its_minute_between_tests(
    hers: TestClient, *, replace: bool
) -> None:
    again = press(PHONE_A, replace=True) if replace else press(PHONE_A)
    assert hers.post(REMIND, json=press(PHONE_A)).status_code == 200
    first = device_row(hers)
    answer = hers.post(REMIND, json=again)
    assert (answer.status_code, answer.json()) == (200, {"said": routes.ON})
    assert device_row(hers) == first

    assert hers.post(TEST, headers=named(PHONE_A)).status_code == 200
    tested = device_row(hers)
    assert hers.post(REMIND, json=again).status_code == 200
    assert device_row(hers) == tested
    too_soon = hers.post(TEST, headers=named(PHONE_A))
    assert (too_soon.status_code, too_soon.json()) == (429, {"said": routes.TEST_TOO_SOON})


@pytest.mark.parametrize(
    "body",
    [
        press("https://push.example.net/p/somewhere", replace=True),
        {"endpoint": PHONE_B, "p256dh": P256DH, "replace": True},
        press(PHONE_B, auth=AUTH[:10]),
    ],
    ids=["not apples", "not whole", "a short secret"],
)
def test_a_subscription_that_is_not_whole_or_not_apples_leaves_the_enrolled_phone(
    hers: TestClient, body: dict[str, object]
) -> None:
    assert hers.post(REMIND, json=press(PHONE_A)).status_code == 200
    before = device_row(hers)
    refused = hers.post(REMIND, json=body)
    assert (refused.status_code, refused.json()) == (422, {"said": routes.NOT_ENROLLED})
    assert device_row(hers) == before


@pytest.mark.parametrize(
    "body",
    [
        press(PHONE_B, replace=False),
        press(PHONE_B, replace="true"),
        press(PHONE_B, replace=1),
        press(PHONE_B, replace=None),
        press(PHONE_B, replace=True, more="x"),
    ],
    ids=["false", "the text true", "one", "null", "an extra key"],
)
def test_any_other_shape_of_a_replacement_press_is_refused_and_changes_nothing(
    hers: TestClient, body: dict[str, object]
) -> None:
    refused = hers.post(REMIND, json=body)
    assert (refused.status_code, refused.json()) == (422, {"said": routes.NOT_ENROLLED})
    assert device_row(hers) == []

    assert hers.post(REMIND, json=press(PHONE_A)).status_code == 200
    before = device_row(hers)
    refused = hers.post(REMIND, json=body)
    assert (refused.status_code, refused.json()) == (422, {"said": routes.NOT_ENROLLED})
    assert device_row(hers) == before


# ------------------------------------------------------------------------ the store


NOW = datetime(2026, 12, 10, 23, 30, tzinfo=UTC)
ENDPOINT = "https://web.push.apple.com/made-up-one"
OTHER_ENDPOINT = "https://web.push.apple.com/made-up-two"


@pytest.fixture
def store(tmp_path: pathlib.Path) -> Iterator[CheckInStore]:
    """A check-in store on a file of the test's own, closed afterwards."""
    opened = CheckInStore.open(tmp_path / "state.sqlite3", FrozenClock(NOW, ZoneInfo("UTC")))
    yield opened
    opened.close()


def changes(store: CheckInStore) -> int:
    """How many rows the store's connection has changed since it was opened."""
    return store._connection.total_changes


STANDING = {
    "none": None,
    "the same phone": ENDPOINT,
    "another phone": OTHER_ENDPOINT,
}
"""What is enrolled before the call, by the endpoint enrolled."""
DECIDED = {
    ("none", False): Enrolled.ENROLLED,
    ("none", True): Enrolled.ENROLLED,
    ("the same phone", False): Enrolled.KEPT,
    ("the same phone", True): Enrolled.KEPT,
    ("another phone", False): Enrolled.OTHER,
    ("another phone", True): Enrolled.REPLACED,
}
"""The store's table: what an enrollment of ``ENDPOINT`` comes to, by what stands and
whether it asks to replace."""


@pytest.mark.parametrize(("standing", "replace"), list(DECIDED), ids=str)
def test_the_store_decides_each_enrollment_by_the_row_standing_when_it_writes(
    store: CheckInStore, standing: str, *, replace: bool
) -> None:
    """Each outcome by the row standing. ``KEPT`` leaves the device as it was and changes two
    rows, the enrollment version's and the restore counter's; ``OTHER`` leaves the device and
    changes no row."""
    there = STANDING[standing]
    if there is not None:
        store.enroll(there, "point", "secret", NOW, replace=False)
    before, earlier = store.device(), changes(store)
    later = NOW + timedelta(hours=1)

    came_to = store.enroll(ENDPOINT, "point", "secret", later, replace=replace)

    assert came_to.result is DECIDED[standing, replace]
    assert came_to.device == store.device()
    if came_to.result in {Enrolled.KEPT, Enrolled.OTHER}:
        assert store.device() == before
        raised = 2 if came_to.result is Enrolled.KEPT else 0
        assert changes(store) == earlier + raised
    else:
        assert came_to.device.device_id == device_id_of(ENDPOINT)
        assert (came_to.device.enrolled_at, came_to.device.last_test_at) == (later, None)


@pytest.mark.parametrize("replace", [False, True], ids=["ordinary", "replacement"])
def test_the_same_phone_with_new_keys_keeps_its_enrolled_time_and_its_test_minute(
    store: CheckInStore, *, replace: bool
) -> None:
    store.enroll(ENDPOINT, "point", "secret", NOW, replace=False)
    store.note_test(NOW)
    later = NOW + timedelta(seconds=30)

    came_to = store.enroll(ENDPOINT, "point-2", "secret-2", later, replace=replace)

    assert came_to.result is Enrolled.KEPT
    device = store.device()
    assert device is not None
    assert came_to.device == device
    assert (device.p256dh, device.auth) == ("point-2", "secret-2")
    assert (device.enrolled_at, device.last_test_at) == (NOW, NOW)
    assert store.test_allowed(later) is False
    assert store.test_allowed(NOW + TEST_EVERY) is True


class Noted:
    """A store's connection that notes which thread began and ended each transaction.
    Anything else is the connection's own."""

    def __init__(self, real: sqlite3.Connection, log: list[tuple[int, str]]) -> None:
        self._real = real
        self._log = log

    def execute(self, statement: str, *given: object) -> sqlite3.Cursor:
        """The connection's ``execute``, noting a transaction's begin."""
        if statement.startswith("BEGIN"):
            self._log.append((threading.get_ident(), "begin"))
        return self._real.execute(statement, *given)  # type: ignore[arg-type]

    def commit(self) -> None:
        """The connection's ``commit``, noted."""
        self._log.append((threading.get_ident(), "end"))
        self._real.commit()

    def rollback(self) -> None:
        """The connection's ``rollback``, noted."""
        self._log.append((threading.get_ident(), "end"))
        self._real.rollback()

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


Call = Callable[[CheckInStore], Enrollment]


def at_once(
    store: CheckInStore, monkeypatch: pytest.MonkeyPatch, calls: tuple[Call, Call]
) -> list[tuple[int, Enrollment]]:
    """Run two enrollments on two threads, both held at a barrier in the store's
    transaction runner, after each call has begun and before it takes the store's lock and
    reads the row it decides by, then released together. Which call each was and what it
    came to, in the order the two were decided. The two transactions must not interleave."""
    barrier = threading.Barrier(2, timeout=WAIT_SECONDS)
    log: list[tuple[int, str]] = []
    threads: dict[int, int] = {}
    real_write = store._write

    def held[T](work: Callable[[], T]) -> T:
        barrier.wait()
        return real_write(work)

    def run(which: int) -> Enrollment:
        threads[threading.get_ident()] = which
        return calls[which](store)

    monkeypatch.setattr(store, "_write", held)
    monkeypatch.setattr(store, "_connection", Noted(store._connection, log))
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = [pool.submit(run, which) for which in (0, 1)]
        came_to = [each.result(timeout=WAIT_SECONDS) for each in running]
    assert [step for _, step in log] == ["begin", "end", "begin", "end"], log
    assert log[0][0] == log[1][0] != log[2][0] == log[3][0], log
    order = [threads[log[0][0]], threads[log[2][0]]]
    return [(which, came_to[which]) for which in order]


def ordinary(endpoint: str) -> Call:
    """An enrollment of ``endpoint`` that does not ask to replace."""
    return lambda store: store.enroll(endpoint, "point", "secret", NOW, replace=False)


def replacing(endpoint: str) -> Call:
    """An enrollment of ``endpoint`` that asks to replace."""
    return lambda store: store.enroll(endpoint, "point", "secret", NOW, replace=True)


def rows_in(tmp_path: pathlib.Path) -> list[str]:
    """The device ids the store's file holds, read on a connection of the test's own."""
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        return [str(found) for (found,) in raw.execute("SELECT device_id FROM check_in_device")]


def test_two_ordinary_enrollments_at_once_enroll_one_and_refuse_the_other(
    store: CheckInStore, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    endpoints = (ENDPOINT, OTHER_ENDPOINT)
    decided = at_once(store, monkeypatch, (ordinary(ENDPOINT), ordinary(OTHER_ENDPOINT)))
    (first, enrolled), (_, refused) = decided
    assert (enrolled.result, refused.result) == (Enrolled.ENROLLED, Enrolled.OTHER)
    assert rows_in(tmp_path) == [device_id_of(endpoints[first])]
    assert refused.device == enrolled.device


ALLOWED_TOGETHER = {
    (0, Enrolled.ENROLLED, 1, Enrolled.REPLACED),
    (1, Enrolled.ENROLLED, 0, Enrolled.OTHER),
}
"""An ordinary enrollment of ``ENDPOINT`` (call 0) and a replacement by ``OTHER_ENDPOINT``
(call 1) with none enrolled: the two orders they can be decided in, and what each comes
to. Either way the replacement's phone is the one enrolled."""


def test_an_ordinary_enrollment_and_a_replacement_at_once_end_in_one_of_the_two_orders(
    store: CheckInStore, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    decided = at_once(store, monkeypatch, (ordinary(ENDPOINT), replacing(OTHER_ENDPOINT)))
    (first, one), (second, two) = decided
    assert (first, one.result, second, two.result) in ALLOWED_TOGETHER
    assert rows_in(tmp_path) == [device_id_of(OTHER_ENDPOINT)]


@pytest.mark.parametrize(
    "ordinary_first", [True, False], ids=["ordinary first", "replacement first"]
)
def test_an_ordinary_enrollment_and_a_replacement_in_each_order_come_to_the_allowed_results(
    store: CheckInStore, tmp_path: pathlib.Path, *, ordinary_first: bool
) -> None:
    calls = ((0, ordinary(ENDPOINT)), (1, replacing(OTHER_ENDPOINT)))
    (first, one), (second, two) = calls if ordinary_first else calls[::-1]
    came_to = (first, one(store).result, second, two(store).result)
    assert came_to in ALLOWED_TOGETHER
    assert rows_in(tmp_path) == [device_id_of(OTHER_ENDPOINT)]


def test_two_replacements_at_once_leave_the_one_decided_last(
    store: CheckInStore, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    endpoints = (ENDPOINT, OTHER_ENDPOINT)
    decided = at_once(store, monkeypatch, (replacing(ENDPOINT), replacing(OTHER_ENDPOINT)))
    (_, earlier), (last, later) = decided
    assert (earlier.result, later.result) == (Enrolled.ENROLLED, Enrolled.REPLACED)
    assert rows_in(tmp_path) == [device_id_of(endpoints[last])]
