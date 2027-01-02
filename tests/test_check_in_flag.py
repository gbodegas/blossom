# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in trial's flag: what the settings refuse, that nothing changes with
the flag off, and the sign-in cookie a trial copy keeps to itself with it on."""

import pathlib
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.household import COOKIE, TRIAL_COOKIE, issue, read_token
from blossom.principals import Principal
from blossom.settings import (
    CHECK_IN_CONTACT_VARIABLE,
    CHECK_IN_PUSH_VARIABLE,
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    TEST_COPY_VARIABLE,
    Settings,
)
from blossom.stores.check_in import CheckInStore
from blossom.stores.check_in_saves import CheckInSaves
from tests.support import HERS, SAME_ORIGIN, THEIRS, fixture_settings, state_of

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so a Secure cookie comes back."""
ADDRESS_VARIABLE = "BLOSSOM_CHECK_IN_ADDRESS"
TRIAL = {
    CHECK_IN_TRIAL_VARIABLE: "yes",
    SAMPLE_VARIABLE: "yes",
    STUDENT_PASSPHRASE_VARIABLE: HERS,
    PARENT_PASSPHRASE_VARIABLE: THEIRS,
    ADDRESS_VARIABLE: SECURE_ORIGIN,
}
"""What turns the trial on: the flag, the sample mark, both passphrases, and the address
its reminders open."""


def trial(**environ: str) -> Settings:
    """A trial copy's settings; its state lands in the sample folder under the test's own."""
    return fixture_settings(**{**TRIAL, **environ})


def without(*names: str, **environ: str) -> Settings:
    """The trial's settings with the named variables left out."""
    kept = {name: value for name, value in TRIAL.items() if name not in names}
    return fixture_settings(**{**kept, **environ})


def secure_client(settings: Settings) -> TestClient:
    """The application as a browser reaches a trial copy: over TLS, from its own origin."""
    return TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )


def attributes(set_cookie: str) -> set[str]:
    """The attributes of one Set-Cookie line, lowercase, its name and value left out."""
    return {part.strip().lower() for part in set_cookie.split(";")[1:]}


def test_the_flag_is_refused_without_a_sample_or_beside_a_test_copy() -> None:
    with pytest.raises(ValueError, match=CHECK_IN_TRIAL_VARIABLE) as no_mark:
        without(SAMPLE_VARIABLE)
    assert SAMPLE_VARIABLE in str(no_mark.value)
    with pytest.raises(ValueError, match=CHECK_IN_TRIAL_VARIABLE) as copy:
        without(SAMPLE_VARIABLE, **{TEST_COPY_VARIABLE: "yes"})
    assert TEST_COPY_VARIABLE in str(copy.value)


def test_the_flag_is_refused_without_both_passphrases() -> None:
    with pytest.raises(ValueError, match=CHECK_IN_TRIAL_VARIABLE) as neither:
        without(STUDENT_PASSPHRASE_VARIABLE, PARENT_PASSPHRASE_VARIABLE)
    assert STUDENT_PASSPHRASE_VARIABLE in str(neither.value)
    assert PARENT_PASSPHRASE_VARIABLE in str(neither.value)


def test_the_push_setting_is_one_of_two_and_apple_needs_a_contact() -> None:
    assert trial().check_in_push == "stand-in"
    assert trial().check_in_contact is None
    with pytest.raises(ValueError, match=CHECK_IN_PUSH_VARIABLE):
        trial(**{CHECK_IN_PUSH_VARIABLE: "somewhere"})
    for contact in ("", "someone", "http://example.test/contact"):
        with pytest.raises(ValueError, match=CHECK_IN_CONTACT_VARIABLE) as refused:
            trial(**{CHECK_IN_PUSH_VARIABLE: "apple", CHECK_IN_CONTACT_VARIABLE: contact})
        assert CHECK_IN_PUSH_VARIABLE in str(refused.value)
    for contact in ("mailto:wren@example.test", "https://example.test/contact"):
        settings = trial(**{CHECK_IN_PUSH_VARIABLE: " Apple ", CHECK_IN_CONTACT_VARIABLE: contact})
        assert (settings.check_in_push, settings.check_in_contact) == ("apple", contact)


@pytest.mark.parametrize(
    "given",
    [
        None,
        "",
        "blossom.example.test:8001",
        "http://blossom.example.test:8001",
        "https://blossom.example.test:8001/",
        "https://blossom.example.test:8001/student/due-this-week",
        "https://blossom.example.test:8001?check_in=open",
        "https://wren@blossom.example.test",
        "https://blossom.example.test:99999",
        "https://[::1]:8001",
        "https://",
    ],
)
def test_the_flag_is_refused_without_an_https_address_for_its_reminders(given: str | None) -> None:
    """A reminder's address is settled at the start: none, one that is not https, and one with
    anything after its host and port are each refused by the variable's name."""
    with pytest.raises(ValueError, match=ADDRESS_VARIABLE):
        without(ADDRESS_VARIABLE, **({} if given is None else {ADDRESS_VARIABLE: given}))


def test_the_flag_takes_an_https_address_with_or_without_a_port() -> None:
    for given in ("https://blossom.example.test", "https://blossom.example.test:8001"):
        assert trial(**{ADDRESS_VARIABLE: f" {given} "}).check_in_address == given


def test_with_the_flag_off_the_variables_beside_it_are_ignored() -> None:
    settings = fixture_settings(
        **{
            CHECK_IN_PUSH_VARIABLE: "somewhere",
            CHECK_IN_CONTACT_VARIABLE: "someone",
            ADDRESS_VARIABLE: "http://elsewhere.example",
        }
    )
    assert settings.check_in_trial is False
    assert (settings.check_in_push, settings.check_in_contact) == ("stand-in", None)
    assert settings.check_in_address is None
    assert (settings.sign_in_cookie, settings.sign_in_cookie_secure) == (COOKIE, False)
    assert COOKIE == "blossom_household"
    with pytest.raises(ValueError, match=CHECK_IN_TRIAL_VARIABLE):
        fixture_settings(**{CHECK_IN_TRIAL_VARIABLE: "maybe"})


def test_under_the_flag_the_sign_in_cookie_has_its_own_name_and_is_secure() -> None:
    settings = trial()
    assert settings.check_in_trial is True
    assert (settings.sign_in_cookie, settings.sign_in_cookie_secure) == (TRIAL_COOKIE, True)
    assert TRIAL_COOKIE == "__Host-blossom_trial"


def test_with_the_flag_off_no_table_is_made_and_the_cookie_is_the_households(
    tmp_path: pathlib.Path,
) -> None:
    database = tmp_path / "blossom.sqlite3"
    settings = fixture_settings(
        BLOSSOM_TODAY="2026-08-19",
        BLOSSOM_DATABASE_PATH=str(database),
        BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
        BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
        BLOSSOM_STUDENT_PASSPHRASE=HERS,
        BLOSSOM_PARENT_PASSPHRASE=THEIRS,
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        assert state_of(client).check_in is None
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        week = client.get("/student/due-this-week", headers=PAGE)
        out = client.post("/sign-out")
    assert (came_in.status_code, week.status_code, out.status_code) == (303, 200, 303)
    line = came_in.headers["set-cookie"]
    assert line.startswith(f"{COOKIE}=")
    assert attributes(line) == {"httponly", "max-age=34560000", "path=/", "samesite=lax"}
    gone = out.headers["set-cookie"]
    assert gone.startswith(f'{COOKIE}="";')
    assert "secure" not in attributes(gone)
    assert "path=/" in attributes(gone)
    with sqlite3.connect(database) as raw:
        names = [str(name) for (name,) in raw.execute("SELECT name FROM sqlite_master")]
    assert names
    assert [name for name in names if "check_in" in name] == []


def test_under_the_flag_the_sign_in_sets_and_deletes_the_trial_cookie_only() -> None:
    settings = trial()
    with secure_client(settings) as client:
        store = state_of(client).check_in
        assert isinstance(store, CheckInStore)
        came_in = client.post("/sign-in", data={"passphrase": HERS})
        week = client.get("/student/due-this-week", headers=PAGE)
        out = client.post("/sign-out")
        after = client.get("/student/due-this-week", headers=PAGE)
    assert (came_in.status_code, week.status_code, out.status_code) == (303, 200, 303)
    assert after.status_code == 303
    line = came_in.headers["set-cookie"]
    assert line.startswith(f"{TRIAL_COOKIE}=")
    assert attributes(line) == {
        "httponly",
        "max-age=34560000",
        "path=/",
        "samesite=lax",
        "secure",
    }
    gone = out.headers["set-cookie"]
    assert gone.startswith(f'{TRIAL_COOKIE}="";')
    assert {"secure", "path=/"} <= attributes(gone)
    assert COOKIE not in line + gone
    with sqlite3.connect(settings.database_path) as raw:
        names = {str(name) for (name,) in raw.execute("SELECT name FROM sqlite_master")}
    assert "check_in_device" in names
    with pytest.raises(sqlite3.ProgrammingError):
        store.device()


def test_under_the_flag_a_start_sweeps_what_the_households_day_keeps_no_more() -> None:
    settings = trial()
    with secure_client(settings) as client:
        today = state_of(client).clock.today()
    kept, swept = today - timedelta(days=7), today - timedelta(days=8)
    with sqlite3.connect(settings.database_path) as raw:
        for day in (kept, swept):
            raw.execute(
                "INSERT INTO check_in_records VALUES (?, ?, 'all_good')",
                (day.isoformat(), datetime.now(UTC).isoformat()),
            )
    with secure_client(settings) as client:
        saves = CheckInSaves(state_of(client).project_state)
        assert saves.record(kept) is not None
        assert saves.record(swept) is None


def test_under_the_flag_a_cookie_under_the_households_name_is_no_sign_in() -> None:
    app = create_app(trial())
    now = datetime.now(UTC)
    with TestClient(
        app, base_url=SECURE_ORIGIN, follow_redirects=False, headers={"Origin": SECURE_ORIGIN}
    ) as client:
        token = issue(Principal.STUDENT, app.state.household_keys[Principal.STUDENT], now)
        client.cookies.set(COOKIE, token)
        under_the_old_name = client.get("/student/due-this-week", headers=PAGE)
        client.cookies.clear()
        client.cookies.set(TRIAL_COOKIE, token)
        under_the_trials = client.get("/student/due-this-week", headers=PAGE)
    assert under_the_old_name.status_code == 303
    assert under_the_old_name.headers["location"].startswith("/sign-in")
    assert under_the_trials.status_code == 200


def test_ending_her_sign_ins_ends_hers_made_before_and_no_one_elses() -> None:
    app = create_app(trial())
    now = datetime.now(UTC)
    before = now - timedelta(seconds=30)
    with TestClient(
        app, base_url=SECURE_ORIGIN, follow_redirects=False, headers={"Origin": SECURE_ORIGIN}
    ) as client:
        keys = app.state.household_keys
        hers = issue(Principal.STUDENT, keys[Principal.STUDENT], before)
        theirs = issue(Principal.PARENT, keys[Principal.PARENT], before)
        store = state_of(client).check_in
        assert store is not None

        def opens(token: str, path: str) -> int:
            client.cookies.clear()
            client.cookies.set(TRIAL_COOKIE, token)
            return client.get(path, headers=PAGE).status_code

        assert opens(hers, "/student/due-this-week") == 200
        store.end_her_sign_ins(now)
        assert opens(hers, "/student/due-this-week") == 303
        assert opens(theirs, "/parent") == 200
        client.cookies.clear()
        assert client.post("/sign-in", data={"passphrase": HERS}).status_code == 303
        assert client.get("/student/due-this-week", headers=PAGE).status_code == 200


def test_a_token_is_read_as_before_unless_an_end_is_handed_in() -> None:
    now = datetime(2026, 12, 10, 20, tzinfo=UTC)
    keys = {Principal.STUDENT: b"her key", Principal.PARENT: b"their key"}
    cutoff = int(now.timestamp())
    early = issue(Principal.STUDENT, keys[Principal.STUDENT], now - timedelta(seconds=1))
    at = issue(Principal.STUDENT, keys[Principal.STUDENT], now)
    parents = issue(Principal.PARENT, keys[Principal.PARENT], now - timedelta(seconds=1))
    assert read_token(early, keys, now) is Principal.STUDENT
    assert read_token(early, keys, now, ended_before={}) is Principal.STUDENT
    ended = {Principal.STUDENT: cutoff}
    assert read_token(early, keys, now, ended_before=ended) is None
    assert read_token(at, keys, now, ended_before=ended) is Principal.STUDENT
    assert read_token(parents, keys, now, ended_before=ended) is Principal.PARENT
