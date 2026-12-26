# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that a Stop press removes only the enrollment it was made against: the store keeps
an enrollment version that every enrollment that keeps a device raises, the same device
with the same keys included, and that no stop changes; the
status answer names it for this device alone; and a Stop that names no version, or one
that is not the current one, removes nothing and is answered that reminders are on, 409.
What the page's script does with the version in a browser is shown by browser journeys,
not here."""

import base64
import logging
import pathlib
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.clock import FrozenClock
from blossom.routes import check_in as routes
from blossom.settings import Settings
from blossom.stores.check_in import CheckInStore, Enrolled, device_id_of
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, fixture_clock, state_of

NOW = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
SECURE = "https://testserver"
PHONE_A = "https://web.push.apple.com/MadeUpFirstStopOrderSentinel"
PHONE_B = "https://web.push.apple.com/MadeUpSecondStopOrderSentinel"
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
STOP = f"{HOME}/stop"
STATUS = f"{HOME}/status"
HEADER = "X-Check-In-Enrollment"
"""The header the page's script names the enrollment version of a Stop press in."""
NOT_A_VERSION: dict[str, str | None] = {
    "no header": None,
    "letters": "abc",
    "negative": "-1",
    "too long": "1" * 19,
}
"""What a Stop from the enrolled device may carry that names no version: no header, and
values that are not a decimal number of at most 18 digits."""
DISTINCT = "424242424242"
"""A version no enrollment of these tests reaches, named so its digits can be looked for."""


def opened(tmp_path: pathlib.Path) -> CheckInStore:
    """The store on a file under the test's own folder."""
    return CheckInStore.open(tmp_path / "state.sqlite3", FrozenClock(NOW, ZoneInfo("UTC")))


def test_every_enrollment_that_keeps_a_device_raises_the_version_and_other_does_not(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    assert store.enrollment() == 0
    steps = (
        (PHONE_A, "point", "secret", False, Enrolled.ENROLLED, 1),
        (PHONE_A, "point", "secret", False, Enrolled.KEPT, 2),
        (PHONE_A, "point-2", "secret-2", False, Enrolled.KEPT, 3),
        (PHONE_B, "point", "secret", False, Enrolled.OTHER, 3),
        (PHONE_B, "point", "secret", True, Enrolled.REPLACED, 4),
    )
    for endpoint, p256dh, auth, replace, came_to, version in steps:
        result = store.enroll(endpoint, p256dh, auth, NOW, replace=replace).result
        assert (result, store.enrollment()) == (came_to, version), (endpoint, p256dh, replace)
    store.close()


def test_a_version_is_never_used_again_after_a_stop_and_a_new_enrollment(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    store.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    store.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    assert store.stop_at(device_id_of(PHONE_A), 2) is True
    assert (store.device(), store.enrollment()) == (None, 2)
    store.close()
    again = opened(tmp_path)
    assert again.enrollment() == 2
    again.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    assert again.enrollment() == 3
    again.close()


def test_a_device_enrolled_before_the_version_was_kept_is_at_version_zero(
    tmp_path: pathlib.Path,
) -> None:
    store = opened(tmp_path)
    store.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    store.close()
    with sqlite3.connect(tmp_path / "state.sqlite3") as raw:
        raw.execute("DROP TABLE check_in_enrollment")
    again = opened(tmp_path)
    assert again.device() is not None
    assert again.enrollment() == 0
    assert again.stop_at(device_id_of(PHONE_A), 0) is True
    assert again.device() is None
    again.close()


@pytest.mark.parametrize(
    ("enrolled", "named", "version", "removed"),
    [
        (True, PHONE_A, 1, True),
        (True, PHONE_B, 1, False),
        (True, PHONE_A, 0, False),
        (False, PHONE_A, 0, False),
    ],
    ids=["the named device at the current version", "another device", "an older version", "none"],
)
def test_the_guarded_stop_removes_only_the_named_device_at_the_current_version(
    tmp_path: pathlib.Path, enrolled: bool, named: str, version: int, removed: bool
) -> None:
    store = opened(tmp_path)
    if enrolled:
        store.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    before = store.device()
    assert store.stop_at(device_id_of(named), version) is removed
    assert store.device() == (None if removed else before)
    assert store.enrollment() == (1 if enrolled else 0)
    store.close()


class Recorded:
    """A store's connection that notes each statement it runs, and each commit and rollback,
    by their first words. Anything else is the connection's own."""

    def __init__(self, real: sqlite3.Connection, log: list[str]) -> None:
        self._real = real
        self._log = log

    def execute(self, statement: str, *given: object) -> sqlite3.Cursor:
        """The connection's ``execute``, noted by its first three words."""
        self._log.append(" ".join(statement.split()[:3]))
        return self._real.execute(statement, *given)  # type: ignore[arg-type]

    def commit(self) -> None:
        """The connection's ``commit``, noted."""
        self._log.append("COMMIT")
        self._real.commit()

    def rollback(self) -> None:
        """The connection's ``rollback``, noted."""
        self._log.append("ROLLBACK")
        self._real.rollback()

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


def test_the_version_is_read_and_raised_inside_the_transaction_that_writes(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop's read of the version, its removal and the raise of the restore counter stand
    between one BEGIN IMMEDIATE and its COMMIT, and so does the raise of the version in an
    enrollment that enrolls and in one that keeps the same device with the same keys."""
    store = opened(tmp_path)
    log: list[str] = []
    monkeypatch.setattr(store, "_connection", Recorded(store._connection, log))
    read = "SELECT typeof(version) AS"
    raised = "INSERT INTO check_in_enrollment"
    store.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    assert log[0] == "BEGIN IMMEDIATE"
    assert log[-1] == "COMMIT"
    assert log.count(raised) == 1
    assert "COMMIT" not in log[:-1]
    log.clear()
    store.enroll(PHONE_A, "point", "secret", NOW, replace=False)
    assert (log[0], log[-1], log.count(raised), log[:-1].count("COMMIT")) == (
        "BEGIN IMMEDIATE",
        "COMMIT",
        1,
        0,
    )
    log.clear()
    assert store.stop_at(device_id_of(PHONE_A), 2) is True
    assert log == [
        "BEGIN IMMEDIATE",
        read,
        "DELETE FROM check_in_device",
        "INSERT INTO check_in_restore",
        "SELECT counter FROM",
        "COMMIT",
    ]
    store.close()


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One running household server with the check-in on, her signed in, for the module."""
    folder = tmp_path_factory.mktemp("stop-order")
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
    app = create_app(settings, real_clock=fixture_clock(NOW))
    with TestClient(
        app, base_url=SECURE, follow_redirects=False, headers={"Origin": SECURE}
    ) as client:
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        assert came_in.status_code == 303, came_in.text
        yield client


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of the running server."""
    store = state_of(client).check_in
    assert store is not None
    return store


@pytest.fixture
def hers(server: TestClient) -> TestClient:
    """The module's server with phone A enrolled by her own press."""
    kept(server).stop()
    answer = server.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH})
    assert answer.status_code == 200, answer.text
    return server


def named(endpoint: str, version: object = None) -> dict[str, str]:
    """The headers a phone's script names its device in and, when given, a version."""
    headers = {routes.DEVICE_HEADER: device_id_of(endpoint)}
    if version is not None:
        headers[HEADER] = str(version)
    return headers


def test_the_header_is_the_one_the_script_names() -> None:
    assert routes.ENROLLMENT_HEADER == HEADER
    assert routes.SCRIPT_FILE.read_text(encoding="utf-8").count(f'"{HEADER}"') == 1


def test_the_status_names_the_enrollment_for_this_device_alone(hers: TestClient) -> None:
    mine = hers.get(STATUS, headers=named(PHONE_A)).json()
    assert mine["this_device"] is True
    assert mine["enrollment"] == kept(hers).enrollment()
    assert type(mine["enrollment"]) is int
    assert mine["version"] == kept(hers).day(TODAY).version
    other = hers.get(STATUS, headers=named(PHONE_B)).json()
    nobody = hers.get(STATUS).json()
    assert (other["this_device"], other["enrollment"]) == (False, None)
    assert (nobody["this_device"], nobody["enrollment"]) == (False, None)
    assert other["version"] == nobody["version"] == mine["version"]


def test_a_stop_naming_the_current_version_stops(hers: TestClient) -> None:
    current = kept(hers).enrollment()
    stop = hers.post(STOP, headers=named(PHONE_A, current))
    assert (stop.status_code, stop.json()) == (200, {"said": routes.OFF})
    assert kept(hers).device() is None


def test_a_stop_naming_an_older_version_removes_nothing(hers: TestClient) -> None:
    before = kept(hers).device()
    current = kept(hers).enrollment()
    assert current is not None
    stop = hers.post(STOP, headers=named(PHONE_A, current - 1))
    assert (stop.status_code, stop.json()) == (409, {"said": routes.ON})
    assert kept(hers).device() == before
    assert before is not None


@pytest.mark.parametrize("value", NOT_A_VERSION.values(), ids=NOT_A_VERSION.keys())
def test_a_stop_naming_no_version_removes_nothing(hers: TestClient, value: str | None) -> None:
    before = kept(hers).device()
    stop = hers.post(STOP, headers=named(PHONE_A, value))
    assert (stop.status_code, stop.json()) == (409, {"said": routes.ON})
    assert kept(hers).device() == before
    assert before is not None


def test_with_none_enrolled_a_stop_is_off_whatever_it_names(hers: TestClient) -> None:
    current = kept(hers).enrollment()
    assert current is not None
    kept(hers).stop()
    for version in (current, current - 1, None, "abc"):
        stop = hers.post(STOP, headers=named(PHONE_A, version))
        assert (stop.status_code, stop.json()) == (200, {"said": routes.OFF}), version


def test_a_stop_from_another_device_is_refused_whatever_it_names(hers: TestClient) -> None:
    before = kept(hers).device()
    stop = hers.post(STOP, headers=named(PHONE_B, kept(hers).enrollment()))
    assert (stop.status_code, stop.json()) == (403, {"said": routes.STOP_REFUSED})
    assert kept(hers).device() == before


def test_the_version_is_never_logged(hers: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    current = kept(hers).enrollment()
    with caplog.at_level(logging.DEBUG):
        hers.get(STATUS, headers=named(PHONE_A))
        hers.post(STOP, headers=named(PHONE_A, DISTINCT))
        hers.post(STOP, headers=named(PHONE_A, current))
    ours = [record for record in caplog.records if record.name.startswith("blossom")]
    said = [record.getMessage() for record in ours]
    assert sum("refused" in line for line in said) == 1, said
    for record, line in zip(ours, said, strict=True):
        assert DISTINCT not in line
        assert not re.search(rf"\b{current}\b", line), line
        assert current not in (record.args or ()), line


def test_a_stop_pressed_before_a_newer_enrollment_leaves_that_enrollment(
    hers: TestClient,
) -> None:
    pressed_at = hers.get(STATUS, headers=named(PHONE_A)).json()["enrollment"]
    again = hers.post(REMIND, json={"endpoint": PHONE_A, "p256dh": P256DH, "auth": AUTH})
    assert (again.status_code, again.json()) == (200, {"said": routes.ON})
    newer = hers.get(STATUS, headers=named(PHONE_A)).json()["enrollment"]
    assert newer == pressed_at + 1
    late = hers.post(STOP, headers=named(PHONE_A, pressed_at))
    assert (late.status_code, late.json()) == (409, {"said": routes.ON})
    assert kept(hers).device() is not None
    assert hers.get(STATUS, headers=named(PHONE_A)).json()["this_device"] is True
    stop = hers.post(STOP, headers=named(PHONE_A, newer))
    assert (stop.status_code, stop.json()) == (200, {"said": routes.OFF})
    assert kept(hers).device() is None
