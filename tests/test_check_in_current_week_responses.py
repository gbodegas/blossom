# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that the check-in's part of her week, its card and its script, is drawn on every
response that shows her the current week, and on no other.

The part is drawn for her on the address of this week's Monday and of another day of this
week, on a help form refused with 422, on a refused report form, on the page a report save
lands on, and on a refused choice of earlier work. It is not drawn, and the check-in is not
read, for a parent on each of those, on the previous or the next week, or with the
check-in off. When the check-in cannot be read for a refused form's page, the part is left
out and the page is the one the same refusal gets with the check-in off: the same status,
the same error, every field and every typed word, and the failure logged once by its kind.
That holds for a store that fails and for a stored time or key that cannot be read back;
her week's address with no week named answers such a value with the server's plain error.

One server with the check-in on serves the whole module. The check-in a page draws is
counted through the place the application keeps it, and turning the check-in off is that
place emptied, as a server without the check-in has it.
"""

import logging
import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Final

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.dependencies import STATE_ATTRIBUTE
from blossom.routes import check_in as check_in_routes
from blossom.routes import student
from blossom.settings import Settings
from blossom.stores.project_state import DONE, Assignment
from tests.support import (
    FIXTURE_TIMEZONE,
    HERS,
    THEIRS,
    SetClock,
    signed_in,
    state_of,
    store_of,
    with_clock,
    with_real_clock,
    words,
)

SECURE_ORIGIN: Final = "https://testserver"
"""Where the server's pages are reached: over TLS, so its Secure cookie comes back."""
PAGE: Final = {"Accept": "text/html"}
TODAY: Final = date(2026, 12, 15)
"""A Tuesday: a school day."""
MONDAY: Final = TODAY - timedelta(days=1)
THURSDAY: Final = TODAY + timedelta(days=2)
PREVIOUS_MONDAY: Final = MONDAY - timedelta(days=7)
NEXT_MONDAY: Final = MONDAY + timedelta(days=7)
WEEK: Final = student.PAGE
TYPED: Final = "Wren asks which steps of the leaf chart come first"
"""Words she typed, which no log record may hold."""
PART: Final = '<div id="todays-check-in"'
"""The check-in's card, as her week draws it."""
SCRIPT: Final = f'<script defer src="{check_in_routes.SCRIPT}"></script>'
"""The check-in's script, as her week draws it."""
NOT_READ: Final = "today's check-in could not be read"


def work(name: str, title: str) -> Assignment:
    """One made-up assignment of Wren's, due this Friday."""
    return Assignment(
        assignment_id=f"assignment-made-up-{name}",
        course="Science",
        title=title,
        due_date=TODAY + timedelta(days=3),
        dependencies=[],
        reported_submission_status="not_started",
    )


SAVED_ON: Final = work("leaf-chart", "Leaf chart")
"""The homework the report save is made on with the check-in on."""
SAVED_OFF: Final = work("river-map", "Map of the river")
"""The homework the report save is made on with the check-in off."""


@dataclass
class Reads:
    """How many times a page asked for the check-in's part."""

    count: int = 0


@pytest.fixture(scope="module")
def client(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """One server with the check-in on, its files in a folder of the module's own, the
    made-up homework above, and one clock on the Tuesday."""
    folder = tmp_path_factory.mktemp("check-in-current-week")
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
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
        }
    )
    running = TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    with running:
        store_of(running).upsert_assignments([SAVED_ON, SAVED_OFF])
        clock = SetClock(TODAY, datetime(2026, 12, 15, 21, 3, tzinfo=UTC))
        with_clock(running, clock)
        with_real_clock(running, clock)
        yield running


@pytest.fixture
def reads(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Reads:
    """A count of the check-in's reads, kept through the place the application keeps what
    draws the check-in, which this test alone sees."""
    draws = getattr(client.app.state, student.CHECK_IN_PAGE)  # type: ignore[attr-defined]
    counted = Reads()

    def counting(*given: object) -> Mapping[str, object]:
        counted.count += 1
        part: Mapping[str, object] = draws(*given)
        return part

    monkeypatch.setattr(client.app.state, student.CHECK_IN_PAGE, counting)  # type: ignore[attr-defined]
    return counted


def check_in_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty the place the application keeps what draws the check-in, as a server with the
    check-in off has it, for this test."""
    monkeypatch.setattr(client.app.state, student.CHECK_IN_PAGE, None)  # type: ignore[attr-defined]


def store_failing(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the check-in store fail as a locked file does, for this test."""
    store = state_of(client).check_in
    assert store is not None

    def locked() -> None:
        msg = "database is locked"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(store, "device", locked)


def on_this_monday(client: TestClient, *, off: bool) -> Response:
    """Her week asked for by this week's Monday."""
    return client.get(WEEK, params={"week": MONDAY.isoformat()}, headers=PAGE)


def on_this_thursday(client: TestClient, *, off: bool) -> Response:
    """Her week asked for by another day of this week."""
    return client.get(WEEK, params={"week": THURSDAY.isoformat()}, headers=PAGE)


def help_refused(client: TestClient, *, off: bool) -> Response:
    """An Ask for help form with her words and an id no page makes: refused, 422."""
    return client.post(
        "/student/actions/ask-for-help",
        data={"note": TYPED, "request_id": "made-up"},
        headers=PAGE,
    )


def report_refused(client: TestClient, *, off: bool) -> Response:
    """A report form from a card with her note and neither Done nor Not yet: refused, 422."""
    return client.post(
        f"/student/actions/assignments/{SAVED_ON.assignment_id}/report",
        data={"note": TYPED, "expected_report_id": "", "week": ""},
        headers=PAGE,
    )


def report_result(client: TestClient, *, off: bool) -> Response:
    """A report save from a card on this week's Monday, then the page it lands on. A press
    that is answered with a page, as a parent's is, is that page."""
    item = SAVED_OFF if off else SAVED_ON
    pressed = client.post(
        f"/student/actions/assignments/{item.assignment_id}/report",
        data={
            "status": DONE,
            "note": "",
            "expected_report_id": "",
            "week": MONDAY.isoformat(),
        },
        headers=PAGE,
    )
    if pressed.status_code != 303:
        return pressed
    assert f"week={MONDAY.isoformat()}" in pressed.headers["location"]
    return client.get(pressed.headers["location"], headers=PAGE)


def earlier_refused(client: TestClient, *, off: bool) -> Response:
    """A choice of earlier work no page makes: refused, 422."""
    return client.post(
        f"/student/actions/assignments/{SAVED_ON.assignment_id}/earlier-work",
        data={"choice": "made-up", "made_with": "made-up", "week": "", "place": "list"},
        headers=PAGE,
    )


Asked = Callable[..., Response]
CURRENT_WEEK: Final = {
    "this-monday": on_this_monday,
    "another-day-this-week": on_this_thursday,
    "help-refused": help_refused,
    "report-refused": report_refused,
    "report-result": report_result,
    "earlier-work-refused": earlier_refused,
}
"""Every current-week response the module asks for, by name."""
REFUSED: Final = {
    "help-refused": (help_refused, student.HELP_FORM_NOT_WHOLE, True),
    "report-refused": (report_refused, student.CHOOSE_ONE, True),
    "earlier-work-refused": (earlier_refused, student.CHOICE_BAD_FORM, False),
}
"""Every refused form, with the error sentence it is answered with and whether it carries
words she typed."""


def drawn(page: str) -> bool:
    """Whether a page draws the check-in's card and its script."""
    return PART in page and SCRIPT in page


def absent(page: str) -> bool:
    """Whether a page draws neither the check-in's card nor its script."""
    return PART not in page and SCRIPT not in page


def fields(page: str) -> tuple[tuple[str, ...], ...]:
    """What a page offers and keeps of a form: every form's action, every field's name,
    every text box's words, and every checked choice. Hidden values, which hold fresh ids,
    are left out."""
    return (
        tuple(re.findall(r'<form\b[^>]*\baction="([^"]*)"', page)),
        tuple(re.findall(r'<(?:input|textarea|select)\b[^>]*\bname="([^"]*)"', page)),
        (
            *re.findall(r"<textarea\b[^>]*>(.*?)</textarea>", page, flags=re.DOTALL),
            *re.findall(r'<input\b(?=[^>]*\btype="text")[^>]*\bvalue="([^"]*)"', page),
        ),
        tuple(re.findall(r'<input\b(?=[^>]*\bchecked\b)[^>]*\bname="([^"]*)"', page)),
    )


@pytest.mark.parametrize("asked", CURRENT_WEEK.values(), ids=CURRENT_WEEK.keys())
def test_the_check_in_is_drawn_on_every_current_week_response(
    client: TestClient, reads: Reads, asked: Asked
) -> None:
    signed_in(client, HERS)

    page = asked(client, off=False)

    assert page.status_code < 500, page.text
    assert drawn(page.text)
    assert reads.count == 1


@pytest.mark.parametrize("asked", CURRENT_WEEK.values(), ids=CURRENT_WEEK.keys())
def test_a_parent_is_never_drawn_the_check_in(
    client: TestClient, reads: Reads, asked: Asked
) -> None:
    signed_in(client, THEIRS)

    page = asked(client, off=False)

    assert page.status_code < 500, page.text
    assert absent(page.text)
    assert reads.count == 0


@pytest.mark.parametrize("asked", CURRENT_WEEK.values(), ids=CURRENT_WEEK.keys())
def test_no_check_in_is_drawn_with_the_check_in_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, asked: Asked
) -> None:
    signed_in(client, HERS)
    check_in_off(client, monkeypatch)

    page = asked(client, off=True)

    assert page.status_code < 500, page.text
    assert absent(page.text)


@pytest.mark.parametrize("week", [PREVIOUS_MONDAY, NEXT_MONDAY], ids=["previous", "next"])
def test_another_week_neither_draws_nor_reads_the_check_in(
    client: TestClient, reads: Reads, week: date
) -> None:
    signed_in(client, HERS)

    page = client.get(WEEK, params={"week": week.isoformat()}, headers=PAGE)

    assert page.status_code == 200, page.text
    assert absent(page.text)
    assert reads.count == 0


@pytest.mark.parametrize("refused", REFUSED.values(), ids=REFUSED.keys())
def test_a_failed_check_in_read_keeps_the_refused_form_as_it_was(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refused: tuple[Asked, str, bool],
) -> None:
    asked, error, typed = refused
    signed_in(client, HERS)
    draws = getattr(client.app.state, student.CHECK_IN_PAGE)  # type: ignore[attr-defined]
    check_in_off(client, monkeypatch)
    off = asked(client, off=True)
    monkeypatch.setattr(client.app.state, student.CHECK_IN_PAGE, draws)  # type: ignore[attr-defined]
    store_failing(client, monkeypatch)
    caplog.clear()

    with caplog.at_level(logging.WARNING):
        page = asked(client, off=False)

    assert page.status_code == off.status_code == 422
    assert error in words(page.text)
    assert absent(page.text)
    assert fields(page.text) == fields(off.text)
    assert any(TYPED in text for text in fields(page.text)[2]) is typed
    said = [record.getMessage() for record in caplog.records]
    assert [line for line in said if NOT_READ in line] == [f"{NOT_READ}: OperationalError"]
    assert not any(TYPED in line for line in said)


MALFORMED: Final = "not-a-time-made-up"
"""A stored time or key that cannot be read back, which no log record may hold."""
DEVICE: Final = ("made-up-device", "made-up-endpoint", "made-up-key", "made-up-auth")
"""A made-up enrolled device's id, endpoint and keys."""
WRITTEN: Final = {
    "check-in-time": (
        ("INSERT INTO check_in_records VALUES (?, ?, ?)", (TODAY.isoformat(), MALFORMED, "list")),
        ("DELETE FROM check_in_records WHERE day = ?", (TODAY.isoformat(),)),
    ),
    "enrolled-time": (
        ("INSERT INTO check_in_device VALUES (1, ?, ?, ?, ?, ?, NULL)", (*DEVICE, MALFORMED)),
        ("DELETE FROM check_in_device", ()),
    ),
    "reminded-time": (
        (
            "INSERT INTO check_in_days (day, reminded_at) VALUES (?, ?)",
            (TODAY.isoformat(), MALFORMED),
        ),
        ("DELETE FROM check_in_days WHERE day = ?", (TODAY.isoformat(),)),
    ),
}
"""Each malformed time written straight into the check-in's tables, and how it is taken out:
today's check-in time, read by the check-in record's own read; the enrolled device's time,
read by the device's read; today's reminder mark, read by the one time reader the device's
last test is read by too."""
SIGNING_KEY: Final = "signing-key"
"""The signing key, kept in the database and read into the server's state at its start."""


@pytest.fixture(params=[*WRITTEN, SIGNING_KEY])
def malformed(
    request: pytest.FixtureRequest, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    """One stored value the check-in's part reads, made malformed for this test: a time
    written straight into the module's database, or the signing key. The server reads the
    stored key's text once, at its start, and holds that text in its state, so a row
    written while it runs is never read; the key's case puts a text that holds no key
    where the start would have put the stored one, which stands for that stored text."""
    if request.param == SIGNING_KEY:
        held = replace(state_of(client), push_key=MALFORMED)
        monkeypatch.setattr(client.app.state, STATE_ATTRIBUTE, held)  # type: ignore[attr-defined]
        yield request.param
        return
    write, undo = WRITTEN[request.param]
    raw = store_of(client)._connection
    raw.execute(*write)
    raw.commit()
    try:
        yield request.param
    finally:
        raw.execute(*undo)
        raw.commit()


def test_a_malformed_stored_value_leaves_the_refused_form_as_it_was(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    malformed: str,
) -> None:
    """A stored time or key the check-in's part cannot read leaves the part out of a
    refused form's page, which is the page the same refusal gets with the check-in off: its
    status, its error, every field and every typed word. One warning names the failure's
    kind alone. The help form stands for every refused form, since each draws the part by
    the same line of ``student_page``."""
    signed_in(client, HERS)
    draws = getattr(client.app.state, student.CHECK_IN_PAGE)  # type: ignore[attr-defined]
    check_in_off(client, monkeypatch)
    off = help_refused(client, off=True)
    monkeypatch.setattr(client.app.state, student.CHECK_IN_PAGE, draws)  # type: ignore[attr-defined]
    caplog.clear()

    with caplog.at_level(logging.WARNING):
        page = help_refused(client, off=False)

    assert page.status_code == off.status_code == 422
    assert student.HELP_FORM_NOT_WHOLE in words(page.text)
    assert absent(page.text)
    assert fields(page.text) == fields(off.text)
    assert any(TYPED in text for text in fields(page.text)[2])
    said = [record.getMessage() for record in caplog.records]
    assert [line for line in said if NOT_READ in line] == [f"{NOT_READ}: StoredValueUnreadable"]
    assert not any(MALFORMED in line or TYPED in line for line in said)


def test_her_week_with_a_malformed_stored_value_answers_as_it_did(
    client: TestClient, malformed: str
) -> None:
    """Her week's address with no week named, which reads the check-in's part as part of
    the week, answers a stored time or key it cannot read with the server's plain error, as
    it does for any value it cannot read."""
    signed_in(client, HERS)
    plain = TestClient(
        client.app,
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
        cookies=client.cookies,
        raise_server_exceptions=False,
    )

    page = plain.get(WEEK, headers=PAGE)

    assert (page.status_code, page.text) == (500, "Internal Server Error")
