# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what the check-in's link on her week reads when a save of today keeps a row
that a rule also lists: "Start check-in", since "Finish check-in" is only for a list whose
every row is there because it is kept and for no other reason."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.check_in import CardInputs, answers_digest, row_of, row_words
from blossom.noticing import read_everything
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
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
START = one_word("Start check-in")
KEY = "k" * 43
"""A well-formed save key."""
MATH = Assignment(
    assignment_id="assignment-made-up-fractions",
    course="Math",
    title="Fractions practice sheet",
    due_date=TODAY,
    dependencies=[],
    reported_submission_status="not_started",
)
"""One made-up assignment of Wren's, due on the Monday."""
NOT_YET = CardInputs(drawn=True, finished=False, not_finished=True, quick=None, more=None)
"""A card that says "Not finished yet" and nothing about turning in."""
DONE = CardInputs(drawn=True, finished=True, not_finished=False, quick=None, more=None)
"""A card that says Done and nothing about turning in."""


@contextmanager
def running() -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and the one
    made-up assignment, not updated."""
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
        records.upsert_assignments([MATH])
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


def save_card(client: TestClient, inputs: CardInputs, work: str, key: str) -> None:
    """Save the homework's card with one answer about the work, straight through the
    saves."""
    records = store_of(client)
    row = row_of(read_everything(records, records), MATH.assignment_id, TODAY)
    assert row is not None
    outcome = CheckInSaves(records).save(
        key,
        MATH.assignment_id,
        inputs,
        work_head=row.work_head,
        hand_in_head=row.hand_in_head,
        seen=row_words(row, TODAY).seen,
        digest=answers_digest(MATH.assignment_id, work, None, None),
        read=lambda: read_everything(records, records),
        now=AT_403,
        today=TODAY,
    )
    assert isinstance(outcome, SaveWritten), outcome


def link_on_her_week(client: TestClient) -> list[tuple[str, str]]:
    """Where the check-in's link on her week goes and what it reads."""
    page = client.get(WEEK, headers=PAGE)
    assert page.status_code == 200, page.text
    found = re.search(r'<div id="todays-check-in"[^>]*>(.*?)</div>', page.text, re.DOTALL)
    assert found is not None
    return re.findall(
        r'<a class="check-in-button filled" href="([^"]+)"><span>(.*?)</span><svg [^>]*>',
        found.group(1),
    )


def test_a_kept_row_a_rule_also_lists_reads_start_on_her_week() -> None:
    """Homework saved Not yet, and then saved Done with no turn-in answer, is kept by the
    save and still listed by a rule. Such a row is not there only because it is kept, so
    her week reads "Start check-in" and never "Finish check-in"."""
    rows: list[tuple[str | None, bool, bool, bool]] = []
    lists: list[tuple[bool, bool]] = []
    links: list[list[tuple[str, str]]] = []
    with running() as client:
        for inputs, work, key in ((NOT_YET, "not_yet", KEY), (DONE, "done", "m" * 43)):
            save_card(client, inputs, work, key)
            today = routes.evaluate(state_of(client), TODAY).check_in
            (row,) = today.rows
            rows.append((row.work, row.rule is not None, row.kept, row.only_kept))
            lists.append((today.any_kept, today.only_kept))
            links.append(link_on_her_week(client))

    assert links == [[(HOME, START)], [(HOME, START)]]
    assert rows == [("not_yet", True, True, False), ("done", True, True, False)]
    assert lists == [(True, False), (True, False)]
