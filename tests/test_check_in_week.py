# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in's card on her week: when it shows, what its link reads, that
following the link records nothing, and that the reminder and the badge never count
homework that is on the list only because a save of today keeps it. The card is read from
her week's page and from the status answer her page's script asks for."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.check_in import SEND, CardInputs, answers_digest, reminder_decision, row_of, row_words
from blossom.noticing import read_everything
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    TEMPLATE_PATH,
)
from blossom.stores.check_in import CheckInStore, device_id_of
from blossom.stores.check_in_saves import CheckInSaves, SaveWritten
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    one_word,
    signed_in,
    state_of,
    store_of,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
UNDO = f"{HOME}/undo"
STATUS = f"{HOME}/status"
ENDPOINT = "https://web.push.apple.com/MadeUpSubscriptionSentinel8"
"""A made-up address on the one push host the trial accepts. Nothing is ever sent to it."""
DEVICE = {routes.DEVICE_HEADER: device_id_of(ENDPOINT)}
"""The header the enrolled device's script names itself with."""
WAITING = "Time for your check-in"
START = one_word("Start check-in")
FINISH = one_word("Finish check-in")
LINK = r'<a class="check-in-button filled" href="([^"]+)"><span>(.*?)</span><svg [^>]*>'
"""The card's link: where it goes and its words, before the arrow drawn after them."""
FLOWER = "/static/check-in-lotus.svg"
"""The drawing behind the words of the card."""
KEY = "k" * 43
"""A well-formed save key."""
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a check-in may write: its own four and her two chains."""
DONE_AND_IN = CardInputs(
    drawn=True, finished=True, not_finished=False, quick="turned_in", more=None
)
"""A card that says Done and Turned in."""


def work(name: str, title: str, course: str) -> Assignment:
    """One made-up assignment of Wren's, due on the Monday."""
    return Assignment(
        assignment_id=f"assignment-made-up-{name}",
        course=course,
        title=title,
        due_date=TODAY,
        dependencies=[],
        reported_submission_status="not_started",
    )


MATH = work("fractions", "Fractions practice sheet", "Math")
HISTORY = work("timeline", "Bronze age timeline", "History")


@contextmanager
def running(*items: Assignment) -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and exactly these
    made-up assignments, none of them updated."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    client = TestClient(
        create_app(settings),
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    with client:
        signed_in(client, HERS)
        records = store_of(client)
        records._connection.execute("DELETE FROM assignments")
        records._connection.commit()
        records.upsert_assignments(list(items))
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running trial copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def reminded_device(client: TestClient) -> None:
    """Enroll the made-up device and mark the day reminded, as a reminder sent earlier in
    the day leaves it."""
    kept(client).enroll(ENDPOINT, "made-up-key", "made-up-secret", AT_403, replace=False)
    kept(client).mark_reminded(TODAY, AT_403)


def save_card(client: TestClient, item: Assignment, key: str = KEY) -> None:
    """Save one homework's card as Done and Turned in, straight through the saves."""
    records = store_of(client)
    row = row_of(read_everything(records, records), item.assignment_id, TODAY)
    assert row is not None
    outcome = CheckInSaves(records).save(
        key,
        item.assignment_id,
        DONE_AND_IN,
        work_head=row.work_head,
        hand_in_head=row.hand_in_head,
        seen=row_words(row, TODAY).seen,
        digest=answers_digest(item.assignment_id, "done", "turned_in", None),
        read=lambda: read_everything(records, records),
        now=AT_403,
        today=TODAY,
    )
    assert isinstance(outcome, SaveWritten), outcome


def remove(client: TestClient, item: Assignment) -> None:
    """Take an assignment off the record, as a deletion does."""
    records = store_of(client)
    records._connection.execute(
        "DELETE FROM assignments WHERE assignment_id = ?", (item.assignment_id,)
    )
    records._connection.commit()


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a check-in may write."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


def records_bytes(client: TestClient) -> bytes:
    """The check-in records as the table holds them, byte for byte."""
    rows = (
        store_of(client)
        ._connection.execute("SELECT * FROM check_in_records ORDER BY rowid")
        .fetchall()
    )
    return repr(rows).encode("utf-8")


def place_on_her_week(client: TestClient) -> str:
    """The markup of the check-in's place on her week, as her week's page draws it."""
    page = client.get(WEEK, headers=PAGE)
    assert page.status_code == 200, page.text
    found = re.search(r'<div id="todays-check-in"[^>]*>(.*?)</div>', page.text, re.DOTALL)
    assert found is not None
    return found.group(1)


def status_of(client: TestClient) -> dict[str, object]:
    """The status answer the enrolled device's script is given."""
    answer = client.get(STATUS, headers=DEVICE)
    assert answer.status_code == 200, answer.text
    read: dict[str, object] = answer.json()
    return read


def card_link(markup: str) -> tuple[str, str] | None:
    """Where the card's one link goes and what it reads, or ``None`` when no card is
    drawn."""
    if 'class="check-in-card"' not in markup:
        return None
    assert WAITING in words(markup)
    links = re.findall(LINK, markup)
    assert len(links) == 1, markup
    assert "<form" not in markup
    assert "<button" not in markup
    address, reads = links[0]
    return address, reads


def card_everywhere(client: TestClient) -> tuple[str, str] | None:
    """The card's link on her week, which the status answer's block must draw the same."""
    on_the_page = card_link(place_on_her_week(client))
    block = status_of(client)["block"]
    assert isinstance(block, str)
    assert card_link(block) == on_the_page
    return on_the_page


def decision(client: TestClient, *, reminded: bool) -> str:
    """What the reminder's rule decides at this reading for an enrolled device, with the
    day reminded already or not."""
    found = routes.evaluate(state_of(client), TODAY)
    return reminder_decision(
        found.check_in, enrolled=True, reminded=reminded, checked_in=found.checked_in
    )


def test_the_card_says_start_while_a_rule_lists_a_row() -> None:
    with running(MATH, HISTORY) as client:
        fresh = card_everywhere(client)
        save_card(client, MATH)
        one_kept = card_everywhere(client)
        pending = status_of(client)["pending"]

    assert fresh == (HOME, START)
    assert one_kept == (HOME, START)
    assert pending is True


def test_the_card_says_finish_check_in_when_every_row_is_only_kept() -> None:
    with running(MATH) as client:
        save_card(client, MATH)
        shown = card_everywhere(client)
        pending = status_of(client)["pending"]

    assert shown == (HOME, FINISH)
    assert pending is True


def test_following_start_or_finish_check_in_opens_the_list_and_records_nothing() -> None:
    with running(MATH, HISTORY) as client:
        for expected in (START, FINISH):
            if expected == FINISH:
                save_card(client, MATH)
                remove(client, HISTORY)
            link = card_everywhere(client)
            assert link == (HOME, expected)
            before, records = dump(client), records_bytes(client)

            opened = client.get(link[0], headers=PAGE)

            assert opened.status_code == 200
            assert "Does this list look right?" in words(opened.text)
            assert records_bytes(client) == records == b"[]"
            assert dump(client) == before
            assert card_everywhere(client) == (HOME, expected)


def test_the_last_eligible_homework_deleted_beside_a_kept_one_leaves_finish_check_in() -> None:
    with running(MATH, HISTORY) as client:
        reminded_device(client)
        assert status_of(client)["badge"] == 1
        save_card(client, MATH)
        remove(client, HISTORY)

        shown = card_everywhere(client)
        status = status_of(client)
        decided = {decision(client, reminded=False), decision(client, reminded=True)}

    assert shown == (HOME, FINISH)
    assert (status["pending"], status["checked_in"], status["badge"]) == (True, False, 0)
    assert SEND not in decided


def test_an_undo_that_empties_the_kept_rows_leaves_start_or_no_card_by_what_remains() -> None:
    with running(MATH) as client:
        reminded_device(client)
        save_card(client, MATH)
        assert card_everywhere(client) == (HOME, FINISH)

        undone = client.post(
            UNDO, data={"key": KEY, "assignment": MATH.assignment_id}, headers=PAGE
        )
        by_the_rule = card_everywhere(client)
        counted = status_of(client)["badge"]
        remove(client, MATH)
        nothing_left = card_everywhere(client)
        status = status_of(client)
        decided = decision(client, reminded=False)

    assert undone.status_code == 303
    assert by_the_rule == (HOME, START)
    assert counted == 1
    assert nothing_left is None
    assert (status["pending"], status["badge"], status["block"]) == (False, 0, "")
    assert decided != SEND


def test_the_reminder_and_the_badge_never_count_a_row_that_is_only_kept() -> None:
    with running(MATH) as client:
        reminded_device(client)
        before = status_of(client)
        sends_before = decision(client, reminded=False)
        save_card(client, MATH)

        after = status_of(client)
        sends_after = decision(client, reminded=False)
        other_device = client.get(STATUS).json()

    assert (before["pending"], before["badge"], sends_before) == (True, 1, SEND)
    assert (after["pending"], after["badge"]) == (True, 0)
    assert sends_after != SEND
    assert other_device["badge"] == 0


def test_the_cards_flower_is_blossoms_own_drawing_and_the_styles_only_address() -> None:
    """The check-in's stylesheet names one address, the flower behind the card's words. It is
    served from Blossom itself as a plain drawing, with no script, no text and no address of
    its own, and the page's markup, which a screen reader reads, never names it."""
    style = (TEMPLATE_PATH / "check_in.css").read_text(encoding="utf-8")
    assert set(re.findall(r"url\(([^)]*)\)", style)) == {f'"{FLOWER}"'}
    with running(MATH) as client:
        served = client.get(FLOWER)
        page = client.get(WEEK, headers=PAGE).text
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/svg+xml")
    for never in ("<script", "<text", "<title", "href", "url(http", "onload", "<image"):
        assert never not in served.text, never
    assert FLOWER not in page
    assert page.count("<svg ") == page.count(' aria-hidden="true" focusable="false">') == 3
