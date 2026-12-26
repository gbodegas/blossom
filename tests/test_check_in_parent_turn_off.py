# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the parent's page of the check-in's reminders: a parent reaches it and turns
reminders off, her sign-in does not, nothing else changes, and it is there only where the
check-in is served. The household configuration is started the way a household's server
starts, over HTTPS, with a synthetic database: a phone that is not the enrolled one is
refused, Turn off works, and no log line holds a device's address, key or id."""

import base64
import logging
import pathlib
import sqlite3
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.routes import check_in_parent as parents
from blossom.settings import Settings
from blossom.stores.check_in import FULL, CheckInStore, device_id_of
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

SECURE = "https://testserver"
PAGE = {"Accept": "text/html", "Origin": SECURE}
JSON = {"Origin": SECURE}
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
TEST_CLIENT_LOGGER = "httpx2"
"""The test client's own logger, which names each address it asks for."""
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


def served(settings: Settings) -> TestClient:
    """A device with no sign-in on a server with these settings, asked over HTTPS."""
    return TestClient(create_app(settings), base_url=SECURE, follow_redirects=False)


def came_in(client: TestClient, passphrase: str) -> str:
    """Sign in on this device, with no sign-in before, and give the cookie header set."""
    client.cookies.clear()
    answer = client.post("/sign-in", data={"passphrase": passphrase}, headers=JSON)
    assert answer.status_code == 303, answer.text
    cookie: str = answer.headers["set-cookie"]
    return cookie


def named(endpoint: str) -> dict[str, str]:
    """The header a phone's script names its own device in, from the server's origin."""
    return {**JSON, routes.DEVICE_HEADER: device_id_of(endpoint)}


def remind(client: TestClient, endpoint: str) -> None:
    """Her own press of Remind me on the phone with this subscription."""
    sent = {"endpoint": endpoint, "p256dh": P256DH, "auth": AUTH}
    answer = client.post(f"{HOME}/remind", json=sent, headers=JSON)
    assert answer.status_code == 200, answer.text


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running server."""
    store = state_of(client).check_in
    assert store is not None
    return store


def enrolled(client: TestClient) -> str | None:
    """The id of the enrolled device, or ``None``."""
    device = kept(client).device()
    return None if device is None else device.device_id


def all_but_the_device(settings: Settings) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table of the household's database but the enrolled device's."""
    with sqlite3.connect(settings.database_path) as raw:
        listed = raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
        names = [str(name) for (name,) in listed]
        assert "check_in_device" in names
        return {
            name: raw.execute(f'SELECT * FROM "{name}"').fetchall()  # noqa: S608
            for name in sorted(names)
            if name != "check_in_device"
        }


def restore_row(settings: Settings, columns: str) -> list[tuple[object, ...]]:
    """The named columns of the restore counter's one row."""
    with sqlite3.connect(settings.database_path) as raw:
        return raw.execute(f"SELECT {columns} FROM check_in_restore").fetchall()  # noqa: S608


@pytest.mark.parametrize("test_copy", [False, True], ids=["household", "test copy"])
def test_the_household_configuration_refuses_another_phone_and_a_parent_turns_off(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, *, test_copy: bool
) -> None:
    folder = tmp_path / "state"
    folder.mkdir()
    more = {}
    if test_copy:
        (folder / TEST_COPY_MARKER).write_text("", encoding="utf-8")
        more = {"BLOSSOM_TEST_COPY": "yes"}
    settings = household(folder, BLOSSOM_CHECK_IN="yes", BLOSSOM_CHECK_IN_ADDRESS=SECURE, **more)
    assert (settings.sample, settings.test_copy) == (False, test_copy)
    assert (settings.check_in, settings.check_in_trial) == (True, False)
    with caplog.at_level(logging.DEBUG), served(settings) as client:
        store_of(client).upsert_assignments([MATH])
        with_real_clock(client, SetClock(TODAY, AFTERNOON))
        transport = state_of(client).push_transport
        assert type(transport) is StandInTransport

        # Her phone A enrolls; a phone that is not A can neither test nor stop.
        assert came_in(client, HERS).endswith("; Secure")
        remind(client, PHONE_A)
        for headers in (named(PHONE_B), JSON):
            test = client.post(f"{HOME}/test", headers=headers)
            assert (test.status_code, test.json()) == (403, {"said": routes.TEST_REFUSED})
            stop = client.post(f"{HOME}/stop", headers=headers)
            assert (stop.status_code, stop.json()) == (403, {"said": routes.STOP_REFUSED})
        plain = client.post(f"{HOME}/stop", headers=PAGE)
        assert plain.headers["location"].endswith("?check_in=not-stopped#reminders")
        assert enrolled(client) == device_id_of(PHONE_A)
        assert (transport.sent, kept(client).sends()) == ([], [])

        # A itself tests and stops, then enrolls again.
        assert client.post(f"{HOME}/test", headers=named(PHONE_A)).status_code == 200
        assert [request.endpoint for request in transport.sent] == [PHONE_A]
        current = {routes.ENROLLMENT_HEADER: str(kept(client).enrollment())}
        stop = client.post(f"{HOME}/stop", headers={**named(PHONE_A), **current})
        assert stop.json() == {"said": routes.OFF}
        assert enrolled(client) is None
        remind(client, PHONE_A)

        # Her sign-in gets what any parent page gives her, and her press changes nothing.
        hers = client.get(parents.PAGE, headers=PAGE)
        elsewhere = client.get("/parent/grades/add", headers=PAGE)
        assert (hers.status_code, hers.content) == (elsewhere.status_code, elsewhere.content)
        assert hers.status_code != 200
        assert parents.TURN_OFF_WORDS not in hers.text
        pressed = client.post(parents.TURN_OFF, headers=PAGE)
        assert pressed.status_code == hers.status_code
        assert enrolled(client) == device_id_of(PHONE_A)

        # A parent finds the page from the parent's home, and it names no phone.
        came_in(client, THEIRS)
        assert f'href="{parents.PAGE}"' in client.get("/parent", headers=PAGE).text
        page = client.get(parents.PAGE, headers=PAGE)
        assert page.status_code == 200
        assert parents.ON_FOR_A_PHONE in page.text
        assert f'action="{parents.TURN_OFF}"' in page.text
        assert parents.TURNED_OFF not in page.text
        for secret in (PHONE_A, "web.push", device_id_of(PHONE_A)[:8], P256DH, AUTH):
            assert secret not in page.text, secret

        # A press from another origin is refused; a parent's own turns reminders off,
        # and nothing else in the database changes but the restore counter, by one.
        other = client.post(
            parents.TURN_OFF, headers={"Accept": "text/html", "Origin": "https://elsewhere.test"}
        )
        assert other.status_code == 403
        assert enrolled(client) == device_id_of(PHONE_A)
        before = all_but_the_device(settings)
        counted = restore_row(settings, "slot, counter")
        turned = client.post(parents.TURN_OFF, headers=PAGE)
        assert (turned.status_code, turned.headers["location"]) == (303, parents.DONE)
        assert enrolled(client) is None
        assert counted == [(1, 3)]
        assert restore_row(settings, "slot, counter") == [(1, 4)]
        after_it = all_but_the_device(settings)
        assert {**after_it, "check_in_restore": []} == {**before, "check_in_restore": []}
        assert restore_row(settings, "settled, suspended_day, suspended_event") == [
            row[2:] for row in before["check_in_restore"]
        ]
        after = client.get(parents.DONE, headers=PAGE)
        assert after.status_code == 200
        assert parents.TURNED_OFF in after.text
        assert parents.OFF_NOW in after.text
        assert parents.ON_FOR_A_PHONE not in after.text
        assert f'action="{parents.TURN_OFF}"' not in after.text
        again = client.post(parents.TURN_OFF, headers=PAGE)
        assert (again.status_code, again.headers["location"]) == (303, parents.DONE)

        # The phone a parent turned off starts no send and stops nothing, before and
        # after another phone enrolls.
        came_in(client, HERS)
        off = client.post(f"{HOME}/test", headers=named(PHONE_A))
        assert (off.status_code, off.json()) == (409, {"said": routes.OFF})
        assert client.post(f"{HOME}/stop", headers=named(PHONE_A)).json() == {"said": routes.OFF}
        remind(client, PHONE_B)
        assert client.post(f"{HOME}/test", headers=named(PHONE_A)).status_code == 403
        assert client.post(f"{HOME}/stop", headers=named(PHONE_A)).status_code == 403
        assert enrolled(client) == device_id_of(PHONE_B)
        assert len(transport.sent) == 1

        # The parent's page says a phone is on again, since one is.
        came_in(client, THEIRS)
        stale = client.get(parents.DONE, headers=PAGE).text
        assert parents.ON_FOR_A_PHONE in stale
        assert parents.TURNED_OFF not in stale

        # With no room left for the restore counter to grow, a parent's press still
        # turns reminders off, and the counter takes the one more a removal takes.
        with sqlite3.connect(settings.database_path) as raw:
            raw.execute("UPDATE check_in_restore SET counter=?", (FULL,))
        full = client.post(parents.TURN_OFF, headers=PAGE)
        assert (full.status_code, full.headers["location"]) == (303, parents.DONE)
        assert enrolled(client) is None
        assert restore_row(settings, "slot, counter") == [(1, FULL + 1)]
    held = (PHONE_A, PHONE_B, device_id_of(PHONE_A), device_id_of(PHONE_B), P256DH, AUTH)
    ours = [record for record in caplog.records if record.name != TEST_CLIENT_LOGGER]
    assert any("refused" in record.getMessage() for record in ours)
    for record in ours:
        line = record.getMessage()
        for secret in held:
            assert secret not in line, record.name


def test_with_the_check_in_off_the_parents_page_and_its_link_are_not_there(
    tmp_path: pathlib.Path,
) -> None:
    with served(household(tmp_path / "off")) as client:
        came_in(client, THEIRS)
        home = client.get("/parent", headers=PAGE)
        assert home.status_code == 200
        assert parents.PAGE not in home.text
        for method, address in (("GET", parents.PAGE), ("POST", parents.TURN_OFF)):
            answer = client.request(method, address, headers=PAGE)
            unknown = client.request(method, "/parent/no-such-page", headers=PAGE)
            assert (answer.status_code, answer.content) == (unknown.status_code, unknown.content)
            assert answer.status_code == 404
