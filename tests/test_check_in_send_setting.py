# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the settings that decide whether a check-in reminder can leave this machine:
the send setting, the contact a push service is given, the days off, the launch mode, and
the one function that picks the transport from them. No test here builds an application."""

import itertools
import pathlib
from datetime import date

import pytest

from blossom import web_push
from blossom.check_in_schedule import DaysOff
from blossom.dependencies import reminders_reach_apple
from blossom.settings import (
    CHECK_IN_CONTACT_VARIABLE,
    CHECK_IN_DAYS_OFF_VARIABLE,
    CHECK_IN_LAUNCH_VARIABLE,
    CHECK_IN_PUSH_VARIABLE,
    CHECK_IN_SEND_VARIABLE,
    SAMPLE_VARIABLE,
    TEST_COPY_VARIABLE,
    TODAY_VARIABLE,
    Settings,
)

HERS = "wren keeps a blue kite"
THEIRS = "a parent keeps the red kite"
ADDRESS = "https://blossom.example.test:8443"
CONTACT = "mailto:push@blossom.example.test"


def environment(folder: pathlib.Path, **more: str) -> dict[str, str]:
    """What a household's server is started with, the sign-in on and its files under
    ``folder``, with no fixture, no sample mark and no pinned day."""
    return {
        "BLOSSOM_TIMEZONE": "America/New_York",
        "BLOSSOM_DATABASE_PATH": str(folder / "blossom.sqlite3"),
        "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
        "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
        "BLOSSOM_STUDENT_PASSPHRASE": HERS,
        "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
        **more,
    }


def switched_on(folder: pathlib.Path, **more: str) -> Settings:
    """A household's settings with the check-in on."""
    return Settings.from_environment(
        environment(folder, BLOSSOM_CHECK_IN="yes", BLOSSOM_CHECK_IN_ADDRESS=ADDRESS, **more)
    )


def trial(folder: pathlib.Path, **more: str) -> Settings:
    """A trial copy's settings: the trial on, on a sample."""
    return Settings.from_environment(
        environment(
            folder,
            BLOSSOM_CHECK_IN_TRIAL="yes",
            BLOSSOM_SAMPLE="yes",
            BLOSSOM_CHECK_IN_ADDRESS=ADDRESS,
            **more,
        )
    )


@pytest.mark.parametrize(
    ("given", "read"),
    [(None, "stand-in"), ("", "stand-in"), ("  ", "stand-in"), ("stand-in", "stand-in")],
)
def test_the_send_setting_is_the_stand_in_unless_it_says_apple(
    tmp_path: pathlib.Path, given: str | None, read: str
) -> None:
    more = {} if given is None else {CHECK_IN_SEND_VARIABLE: given}
    assert switched_on(tmp_path, **more).check_in_send == read


def test_apple_with_a_whole_contact_is_taken(tmp_path: pathlib.Path) -> None:
    for contact in (CONTACT, "https://blossom.example.test/contact"):
        settings = switched_on(
            tmp_path, **{CHECK_IN_SEND_VARIABLE: " Apple ", CHECK_IN_CONTACT_VARIABLE: contact}
        )
        assert (settings.check_in_send, settings.check_in_contact) == ("apple", contact)
        assert settings.check_in_push == "stand-in"


@pytest.mark.parametrize("word", ["somewhere", "standin", "stand in", "apple!", "yes", "1"])
def test_any_other_word_for_the_send_setting_is_refused_by_name(
    tmp_path: pathlib.Path, word: str
) -> None:
    with pytest.raises(ValueError, match=CHECK_IN_SEND_VARIABLE):
        switched_on(tmp_path, **{CHECK_IN_SEND_VARIABLE: word, CHECK_IN_CONTACT_VARIABLE: CONTACT})


@pytest.mark.parametrize(
    ("variable", "value"),
    [(SAMPLE_VARIABLE, "yes"), (TEST_COPY_VARIABLE, "yes"), (TODAY_VARIABLE, "2026-12-21")],
)
def test_apple_is_refused_beside_a_sample_a_test_copy_and_a_pinned_day(
    tmp_path: pathlib.Path, variable: str, value: str
) -> None:
    """Each marks a server that is not the household's own on the real clock. The stand-in
    is taken beside each of them."""
    with pytest.raises(ValueError, match=CHECK_IN_SEND_VARIABLE) as refused:
        switched_on(
            tmp_path,
            **{
                CHECK_IN_SEND_VARIABLE: "apple",
                CHECK_IN_CONTACT_VARIABLE: CONTACT,
                variable: value,
            },
        )
    assert variable in str(refused.value)
    assert CONTACT not in str(refused.value)
    assert switched_on(tmp_path, **{variable: value}).check_in_send == "stand-in"


BROKEN_CONTACTS = (
    "mailto:",
    "https:",
    "someone",
    "http://blossom.example.test/contact",
    "mailto:someone @blossom.example.test",
    "mailto:someone@blossom.example.test\\",
    "mailto:" + "a" * 194,
    "MAILTO:someone@blossom.example.test",
)
"""Contacts the sender refuses: nothing after the scheme, no scheme or another one, a
character an address is not written in, and one character over the longest."""
BARE_SCHEMES = ("mailto:", "https:")
"""The two broken contacts that are words of the rule itself, so a refusal may hold them."""
WHOLE_CONTACTS = (
    CONTACT,
    "https://blossom.example.test/contact",
    "mailto:" + "a" * 193,
    "https:x",
)


@pytest.mark.parametrize("contact", [None, "", *BROKEN_CONTACTS])
def test_apple_without_a_whole_contact_is_refused_and_the_contact_is_not_repeated(
    tmp_path: pathlib.Path, contact: str | None
) -> None:
    more = {} if contact is None else {CHECK_IN_CONTACT_VARIABLE: contact}
    with pytest.raises(ValueError, match=CHECK_IN_CONTACT_VARIABLE) as refused:
        switched_on(tmp_path, **{CHECK_IN_SEND_VARIABLE: "apple"}, **more)
    assert CHECK_IN_SEND_VARIABLE in str(refused.value)
    if contact and contact not in BARE_SCHEMES:
        assert contact not in str(refused.value)


@pytest.mark.parametrize("contact", BROKEN_CONTACTS)
def test_the_trial_refuses_a_contact_the_sender_would_refuse_whatever_its_push_setting(
    tmp_path: pathlib.Path, contact: str
) -> None:
    """A bare ``mailto:`` is refused at the start, beside apple and beside the stand-in, so
    no reminder is first refused when it is signed."""
    for push in ("apple", "stand-in"):
        with pytest.raises(ValueError, match=CHECK_IN_CONTACT_VARIABLE) as refused:
            trial(tmp_path, **{CHECK_IN_PUSH_VARIABLE: push, CHECK_IN_CONTACT_VARIABLE: contact})
        if contact not in BARE_SCHEMES:
            assert contact not in str(refused.value)


@pytest.mark.parametrize("contact", [*BROKEN_CONTACTS, *WHOLE_CONTACTS])
def test_the_settings_and_the_sender_refuse_the_same_contacts(
    tmp_path: pathlib.Path, contact: str
) -> None:
    """One rule: what the settings take at the start is what a token can be signed for."""
    whole = contact in WHOLE_CONTACTS

    assert web_push.a_contact(contact) is whole
    try:
        web_push.vapid_authorization(
            SIGNING_KEY, audience="https://web.push.apple.com", subject=contact, expires=1
        )
        signed = True
    except ValueError:
        signed = False
    try:
        switched_on(
            tmp_path, **{CHECK_IN_SEND_VARIABLE: "apple", CHECK_IN_CONTACT_VARIABLE: contact}
        )
        taken = True
    except ValueError:
        taken = False
    assert (signed, taken) == (whole, whole)


SIGNING_KEY = web_push.vapid_keypair()


def direct(folder: pathlib.Path, **fields: object) -> Settings:
    """Settings built directly, as a test or a caller builds them, with the sign-in and the
    reminders' address set so that either switch can be on."""
    return Settings(
        fixture_path=None,
        database_path=folder / "blossom.sqlite3",
        checkpoint_path=folder / "checkpoints.sqlite3",
        trace_path=folder / "traces.sqlite3",
        student_passphrase=HERS,
        parent_passphrase=THEIRS,
        check_in_address=ADDRESS,
        **fields,  # type: ignore[arg-type]
    )


CONTACT_ROWS = [
    pytest.param({}, False, id="both switches off"),
    pytest.param({"check_in": True}, False, id="the check-in on the stand-in"),
    pytest.param(
        {"check_in": True, "check_in_launch": "household"},
        False,
        id="the household's start on the stand-in",
    ),
    pytest.param(
        {"check_in": True, "check_in_push": "apple"},
        False,
        id="the check-in beside the trial's unread push setting",
    ),
    pytest.param({"check_in": True, "check_in_send": "apple"}, True, id="the check-in on apple"),
    pytest.param(
        {"check_in": True, "check_in_send": "apple", "check_in_launch": "private-check"},
        True,
        id="a private check with apple named",
    ),
    pytest.param({"check_in_trial": True, "sample": True}, True, id="the trial on the stand-in"),
    pytest.param(
        {"check_in_trial": True, "sample": True, "check_in_push": "apple"},
        True,
        id="the trial on apple",
    ),
    pytest.param(
        {"check_in_trial": True, "sample": True, "check_in_send": "apple"},
        True,
        id="the trial beside the check-in's unread send setting",
    ),
]
"""Settings set directly, and whether they read the contact: the trial does, and the
check-in does while its send setting names Apple's push service."""


@pytest.mark.parametrize(("fields", "read"), CONTACT_ROWS)
def test_a_contact_set_directly_is_checked_exactly_when_it_is_read(
    tmp_path: pathlib.Path, fields: dict[str, object], read: bool
) -> None:
    """One rule decides both: a contact the settings do not read is not looked at, whatever
    it holds, and one they read is refused by the variable's name without being repeated."""
    assert direct(tmp_path, check_in_contact=CONTACT, **fields).check_in_contact_read is read
    if not read:
        assert direct(tmp_path, **fields).check_in_contact_read is False
        for contact in BROKEN_CONTACTS:
            unread = direct(tmp_path, check_in_contact=contact, **fields)
            assert (unread.check_in_contact, unread.check_in_contact_read) == (contact, False)
        return
    for contact in BROKEN_CONTACTS:
        with pytest.raises(ValueError, match=CHECK_IN_CONTACT_VARIABLE) as refused:
            direct(tmp_path, check_in_contact=contact, **fields)
        if contact not in BARE_SCHEMES:
            assert contact not in str(refused.value)


def test_beside_the_stand_in_the_contact_is_not_read(tmp_path: pathlib.Path) -> None:
    """The contact is read for the trial and for apple. A household's server on the
    stand-in leaves it unread, whatever it holds."""
    for contact in (CONTACT, "someone"):
        settings = switched_on(tmp_path, **{CHECK_IN_CONTACT_VARIABLE: contact})
        assert (settings.check_in_send, settings.check_in_contact) == ("stand-in", None)


def test_with_the_check_in_off_none_of_its_settings_is_read(tmp_path: pathlib.Path) -> None:
    settings = Settings.from_environment(
        environment(
            tmp_path,
            **{
                CHECK_IN_SEND_VARIABLE: "somewhere",
                CHECK_IN_CONTACT_VARIABLE: "someone",
                CHECK_IN_DAYS_OFF_VARIABLE: "monday",
                CHECK_IN_LAUNCH_VARIABLE: "household",
            },
        )
    )

    assert not settings.check_in
    assert (settings.check_in_send, settings.check_in_contact) == ("stand-in", None)
    assert settings.check_in_days_off == DaysOff()
    assert settings.check_in_launch is None


def test_the_trial_reads_none_of_the_household_servers_settings(tmp_path: pathlib.Path) -> None:
    """The two modes never share a switch: the trial's is its push setting alone."""
    settings = trial(
        tmp_path,
        **{
            CHECK_IN_SEND_VARIABLE: "somewhere",
            CHECK_IN_DAYS_OFF_VARIABLE: "monday",
            CHECK_IN_LAUNCH_VARIABLE: "household",
        },
    )

    assert settings.check_in_send == "stand-in"
    assert settings.check_in_days_off == DaysOff()
    assert settings.check_in_launch is None


def test_the_household_server_does_not_read_the_trials_push_setting(
    tmp_path: pathlib.Path,
) -> None:
    settings = switched_on(tmp_path, **{CHECK_IN_PUSH_VARIABLE: "apple"})

    assert (settings.check_in_push, settings.check_in_send) == ("stand-in", "stand-in")


def test_days_off_are_read_once_into_a_value_that_answers_for_a_date(
    tmp_path: pathlib.Path,
) -> None:
    settings = switched_on(
        tmp_path, **{CHECK_IN_DAYS_OFF_VARIABLE: " 2026-12-21:2027-01-01,2027-01-18 "}
    )

    assert settings.check_in_days_off == DaysOff(
        ((date(2026, 12, 21), date(2027, 1, 1)), (date(2027, 1, 18), date(2027, 1, 18)))
    )
    assert settings.check_in_days_off.holds(date(2027, 1, 1))
    assert not settings.check_in_days_off.holds(date(2027, 1, 4))
    assert switched_on(tmp_path).check_in_days_off == DaysOff()
    assert switched_on(tmp_path, **{CHECK_IN_DAYS_OFF_VARIABLE: " "}).check_in_days_off == DaysOff()


@pytest.mark.parametrize(
    "given",
    [
        "monday",
        "2026-12-21,",
        "2026-12-21, 2027-01-18",
        "2027-01-01:2026-12-21",
        "2026-12-32",
        "20261221",
        ",".join(["2026-12-21"] * 201),
    ],
)
def test_malformed_days_off_are_refused_at_the_start_by_name(
    tmp_path: pathlib.Path, given: str
) -> None:
    with pytest.raises(ValueError, match=CHECK_IN_DAYS_OFF_VARIABLE):
        switched_on(tmp_path, **{CHECK_IN_DAYS_OFF_VARIABLE: given})


@pytest.mark.parametrize(
    ("given", "read"),
    [
        ("household", "household"),
        (" household ", "household"),
        ("private-check", "private-check"),
        (None, None),
        ("", None),
        ("Household", None),
        ("HOUSEHOLD", None),
        ("house", None),
        ("yes", None),
        ("household,private-check", None),
    ],
)
def test_the_launch_mode_is_one_of_two_words_and_anything_else_is_not_established(
    tmp_path: pathlib.Path, given: str | None, read: str | None
) -> None:
    """No other word is refused: a start that cannot show it is the household's own still
    starts, and is held."""
    more = {} if given is None else {CHECK_IN_LAUNCH_VARIABLE: given}
    assert switched_on(tmp_path, **more).check_in_launch == read


def test_the_launch_mode_comes_from_the_environment_and_never_from_a_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The settings are read from the mapping they are given and from nothing else: a file
    of settings in the working folder that names the household's launch changes nothing."""
    (tmp_path / "settings.env").write_text(
        f"{CHECK_IN_LAUNCH_VARIABLE}=household\n{CHECK_IN_SEND_VARIABLE}=apple\n", encoding="utf-8"
    )
    (tmp_path / "blossom.env").write_text(
        f"{CHECK_IN_LAUNCH_VARIABLE}=household\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    settings = switched_on(tmp_path)

    assert (settings.check_in_launch, settings.check_in_send) == (None, "stand-in")
    monkeypatch.setenv(CHECK_IN_LAUNCH_VARIABLE, "household")
    assert switched_on(tmp_path).check_in_launch is None
    for name, value in environment(tmp_path, BLOSSOM_CHECK_IN="yes").items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("BLOSSOM_CHECK_IN_ADDRESS", ADDRESS)
    for name in (
        SAMPLE_VARIABLE,
        TEST_COPY_VARIABLE,
        TODAY_VARIABLE,
        "BLOSSOM_CHECK_IN_TRIAL",
        CHECK_IN_SEND_VARIABLE,
        CHECK_IN_DAYS_OFF_VARIABLE,
    ):
        monkeypatch.delenv(name, raising=False)
    assert Settings.from_environment().check_in_launch == "household"


APPLE_ROWS = [
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "household"},
        True,
        id="the household's own start with apple named",
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "household", "push": "apple"},
        True,
        id="the trial's push setting beside it changes nothing",
    ),
    pytest.param({"trial": True, "push": "apple"}, True, id="the trial with apple named"),
    pytest.param(
        {"trial": True, "push": "apple", "sample": True, "pinned": True},
        True,
        id="the trial on its sample and a pinned day, as merged",
    ),
    pytest.param(
        {"trial": True, "push": "apple", "launch": "private-check"},
        True,
        id="the trial does not read the launch mode",
    ),
    pytest.param({"trial": True, "push": "stand-in"}, False, id="the trial on the stand-in"),
    pytest.param(
        {"trial": True, "push": "stand-in", "send": "apple", "launch": "household"},
        False,
        id="the trial does not read the send setting",
    ),
    pytest.param(
        {"check_in": True, "send": "stand-in", "launch": "household"},
        False,
        id="the household's start on the stand-in",
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "private-check"},
        False,
        id="a private check",
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": None}, False, id="no launch mode given"
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "Household"},
        False,
        id="another word for the launch mode",
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "household", "sample": True},
        False,
        id="a sample",
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "household", "test_copy": True},
        False,
        id="a test copy",
    ),
    pytest.param(
        {"check_in": True, "send": "apple", "launch": "household", "pinned": True},
        False,
        id="a pinned day",
    ),
    pytest.param(
        {"check_in": True, "push": "apple", "launch": "household"},
        False,
        id="the household's start with only the trial's push setting",
    ),
    pytest.param(
        {"send": "apple", "launch": "household"}, False, id="the check-in off with apple named"
    ),
    pytest.param({"send": "apple", "push": "apple", "launch": "household"}, False, id="both off"),
    pytest.param({}, False, id="nothing set"),
]

NOTHING: dict[str, object] = {
    "check_in": False,
    "trial": False,
    "send": "stand-in",
    "push": "stand-in",
    "launch": None,
    "sample": False,
    "test_copy": False,
    "pinned": False,
}


@pytest.mark.parametrize(("facts", "apple"), APPLE_ROWS)
def test_the_transport_is_apples_in_two_cases_and_the_stand_in_in_every_other(
    facts: dict[str, object], apple: bool
) -> None:
    assert reminders_reach_apple(**{**NOTHING, **facts}) is apple  # type: ignore[arg-type]


def test_over_every_combination_apple_is_reached_only_in_the_two_cases() -> None:
    """All 768 combinations of the eight facts. With the trial off, exactly the two that
    differ only in the trial's unread push setting reach Apple; with the trial on, exactly
    those where its push setting names apple."""
    words = ("stand-in", "apple", "somewhere")
    launches = ("household", "private-check", None, "somewhere")
    switch = (False, True)
    reached = [
        (check_in, trial_on, send, push, launch, sample, test_copy, pinned)
        for check_in, trial_on, send, push, launch, sample, test_copy, pinned in itertools.product(
            switch, switch, words, ("stand-in", "apple"), launches, switch, switch, switch
        )
        if reminders_reach_apple(
            check_in=check_in,
            trial=trial_on,
            send=send,
            push=push,
            launch=launch,
            sample=sample,
            test_copy=test_copy,
            pinned=pinned,
        )
    ]

    household = [row for row in reached if not row[1]]
    under_trial = [row for row in reached if row[1]]
    assert household == [
        (True, False, "apple", "stand-in", "household", False, False, False),
        (True, False, "apple", "apple", "household", False, False, False),
    ]
    assert len(under_trial) == 2 * 3 * 4 * 2 * 2 * 2
    assert all(row[3] == "apple" for row in under_trial)
