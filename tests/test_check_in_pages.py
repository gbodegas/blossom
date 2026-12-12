# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the homework check-in on her week: the status answer, the review press, the
rows' buttons, who may reach them, and that none of it is there with the trial off."""

import hashlib
import json
import pathlib
import re
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from functools import partial
from html import unescape

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment

from blossom import check_in as rules
from blossom.app import create_app
from blossom.dependencies import ApplicationState
from blossom.routes import check_in as routes
from blossom.routes import student
from blossom.routes.student import BAD_RETURN
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.check_in import CheckInStore, device_id_of
from blossom.stores.project_state import Assignment, CouldNotSave
from blossom.templating import page_templates
from blossom.web_push import StandInTransport, check_in_address
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    SetClock,
    control_names,
    fixture_settings,
    hidden,
    names_not_led_by_their_words,
    names_without_their_words,
    signed_in,
    state_of,
    store_of,
    with_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 8, 19)
"""A Wednesday: a school day, and the day the fixtures are pinned to."""
YESTERDAY = date(2026, 8, 18)
NOON = datetime(2026, 8, 19, 16, 0, tzinfo=UTC)
"""Noon of that day in the fixtures' zone."""
WEEK = "/student/due-this-week"
UNFOLDED = f"{WEEK}?check_in=open"
STATUS = "/student/check-in/status"
REVIEW = "/student/check-in/review"
ENDPOINT = "https://web.push.apple.com/made-up-subscription"
"""A made-up address on the one push host the trial accepts. Nothing is ever sent to it."""
ROUTES = (
    ("GET", "/student/check-in/status"),
    ("POST", "/student/check-in/remind"),
    ("POST", "/student/check-in/test"),
    ("POST", "/student/check-in/stop"),
    ("POST", "/student/check-in/review"),
    ("GET", "/student/check-in/script.js"),
)
"""Every address the trial adds, with its method."""
GUARDS = (
    '{% if check_in is defined and check_in %}{% with part = "top" %}'
    '{% include "student_check_in.html" %}{% endwith %}{% endif %}',
    '{% if check_in is defined and check_in %}{% with part = "reminders" %}'
    '{% include "student_check_in.html" %}{% endwith %}{% endif %}',
)
"""The two guarded lines her week's template includes the check-in by, whole."""
WEEK_TEMPLATE_WITHOUT_THE_GUARDS = (
    "235ddb6a9130714064559b8f0d45dca4a0ae19e8534baffbdb856167160458d9"
)
"""The SHA-256 of her week's template with the two guarded lines taken out."""
NEW_MARKUP = ("check-in", "check_in", "Reminders", "reminders", "Remind me", "script.js")
"""Ids, classes, words and tags only the trial writes."""


def work(name: str, title: str, due: date | None = TODAY) -> Assignment:
    """One made-up assignment of Wren's."""
    return Assignment(
        assignment_id=name,
        course="Art",
        title=title,
        due_date=due,
        dependencies=[],
        reported_submission_status="not_started",
    )


SKETCH = work("assignment-made-up-sketch", "Sketch of a fern")
COLLAGE = work("assignment-made-up-collage", "Leaf collage")
POSTER = work("assignment-made-up-poster", "Color wheel poster")


def trial_settings() -> Settings:
    """A trial copy's settings on the pinned school day; its state lands in the sample folder
    under the test's own."""
    return fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )


def device(app: object, passphrase: str | None = HERS) -> TestClient:
    """One more device on a running trial copy, signed in with ``passphrase`` unless none."""
    client = TestClient(
        app,  # type: ignore[arg-type]
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    if passphrase is not None:
        signed_in(client, passphrase)
    return client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy with her signed in, a device enrolled, and two made-up
    assignments on record: one never reported, one Not yet since yesterday."""
    with device(create_app(trial_settings()), None) as client:
        signed_in(client, HERS)
        store_of(client).upsert_assignments([SKETCH, COLLAGE])
        store_of(client).report_status(
            COLLAGE.assignment_id,
            "not_yet",
            "glue is drying",
            expected_head=None,
            now=datetime(2026, 8, 18, 20, 0, tzinfo=UTC),
            today=YESTERDAY,
        )
        kept(client).enroll(ENDPOINT, "made-up-key", "made-up-secret", datetime.now(UTC))
        yield client


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running trial copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def status_of(client: TestClient, endpoint: str | None = ENDPOINT) -> dict[str, object]:
    """The status answer as her page's script reads it on the device ``endpoint`` belongs
    to, the enrolled one unless told otherwise, or on one with no subscription."""
    named = {} if endpoint is None else {routes.DEVICE_HEADER: device_id_of(endpoint)}
    answer = client.get(STATUS, headers=named)
    assert answer.status_code == 200, answer.text
    read: dict[str, object] = answer.json()
    return read


def review_form(page: str) -> dict[str, str]:
    """The review form of an unfolded check-in: the day and the rows it shows."""
    form = page[page.index(f'action="{REVIEW}"') :]
    return {"day": hidden(form, "day"), "shown": unescape(hidden(form, "shown"))}


def drawn(client: TestClient) -> dict[str, str]:
    """The review form of the check-in as her week draws it unfolded."""
    page = client.get(UNFOLDED, headers=PAGE)
    assert page.status_code == 200, page.text
    return review_form(page.text)


def only(form: dict[str, str], *names: str) -> dict[str, str]:
    """A review form that shows only the named assignments' rows."""
    rows = [row for row in json.loads(form["shown"]) if row[0] in names]
    return {"day": form["day"], "shown": json.dumps(rows)}


def names_of(client: TestClient) -> set[str]:
    """The assignments acknowledged today."""
    return {name for name, _ in kept(client).acknowledged(TODAY)}


def row_form(page: str, assignment_id: str) -> dict[str, str]:
    """The fields of one check-in row's update form."""
    block = page[page.index('id="check-in"') :]
    form = block[block.index(f"/student/actions/assignments/{assignment_id}/report") :]
    form = form[: form.index("</form>")]
    return {
        "note": unescape(hidden(form, "note")),
        "expected_report_id": hidden(form, "expected_report_id"),
        "week": hidden(form, "week"),
        "report_view": hidden(form, "report_view"),
    }


def test_the_unfolded_check_in_says_what_to_do_and_names_each_rows_buttons(
    hers: TestClient,
) -> None:
    folded = hers.get(WEEK, headers=PAGE).text
    count = status_of(hers)["open"]
    line = folded[folded.index('id="check-in-line"') :].split("</p>", 1)[0]
    assert f"Today's check-in: {count} to look at." in unescape(line)
    assert f'<a href="{UNFOLDED}#check-in">Open</a>' in line
    assert 'id="check-in"' not in folded
    page = hers.get(UNFOLDED, headers=PAGE).text
    block = page[page.index('<section class="panel" id="check-in" tabindex="-1">') :]
    block = block[: block.index("</section>")]
    read = words(block)
    assert read.startswith("Today's check-in Update anything that changed, then review the rest.")
    assert "Art: Sketch of a fern Due today No update yet." in read
    assert "Art: Leaf collage Due today Not yet, from Tuesday." in read
    assert "This keeps your updates and notes as they are." in read
    assert read.endswith("I reviewed the rest")
    assert 'aria-label="Done: Sketch of a fern, Art"' in block
    assert 'aria-label="Not yet: Sketch of a fern, Art"' in block
    assert 'aria-label="Done: Leaf collage, Art"' in block
    assert 'aria-label="Not yet: Leaf collage, Art"' not in block
    assert 'aria-label="Change: your update on Leaf collage, Art"' in block
    assert row_form(page, COLLAGE.assignment_id)["note"] == "glue is drying"
    assert drawn(hers)["day"] == TODAY.isoformat()
    assert page.index('id="check-in"') < page.index('id="today"')
    assert page.index('id="today"') < page.index('id="reminders"') < page.index('id="help"')
    assert '<script defer src="/student/check-in/script.js"></script>' in page


def test_a_later_review_keeps_the_earlier_acknowledgments(hers: TestClient) -> None:
    form = drawn(hers)
    first = hers.post(REVIEW, data=only(form, SKETCH.assignment_id))
    assert first.status_code == 303
    assert first.headers["location"].endswith("#check-in")
    assert names_of(hers) == {SKETCH.assignment_id}
    assert status_of(hers)["done"] is False
    second = hers.post(REVIEW, data=drawn(hers))
    assert second.status_code == 303
    assert second.headers["location"] == f"{UNFOLDED}#check-in"
    assert (SKETCH.assignment_id, None) in kept(hers).acknowledged(TODAY)
    assert COLLAGE.assignment_id in names_of(hers)
    after = status_of(hers)
    assert (after["open"], after["done"], after["badge"]) == (0, True, 0)
    reviewed = len(names_of(hers))
    assert f"You updated 0 and reviewed {reviewed}." in hers.get(UNFOLDED, headers=PAGE).text
    assert "Today's check-in: done." in str(after["line"])


def test_an_old_page_cannot_acknowledge_what_it_never_showed_as_it_stands(
    hers: TestClient,
) -> None:
    old = drawn(hers)
    shown = {row[0] for row in json.loads(old["shown"])}
    # On another device she updates one row; the record renames another and gains a third.
    other = device(hers.app)
    page = other.get(UNFOLDED, headers=PAGE).text
    saved = other.post(
        f"/student/actions/assignments/{SKETCH.assignment_id}/report",
        data={**row_form(page, SKETCH.assignment_id), "status": "not_yet"},
    )
    assert saved.status_code == 303, saved.text
    store_of(hers).upsert_assignments(
        [COLLAGE.model_copy(update={"title": "Leaf and bark collage"}), POSTER]
    )
    pressed = hers.post(REVIEW, data=old)
    assert pressed.status_code == 303
    where = pressed.headers["location"]
    assert where == f"{UNFOLDED}&changed=1&added=1#check-in"
    untouched = shown - {SKETCH.assignment_id, COLLAGE.assignment_id}
    assert names_of(hers) == untouched
    answer = hers.get(where, headers=PAGE).text
    assert "1 changed while you were looking." in answer
    assert "1 was added while you were looking." in answer
    block = words(answer[answer.index('id="check-in"') :])
    assert "Art: Leaf and bark collage" in block
    assert "Art: Color wheel poster" in block
    # The same old form again, a form from yesterday, and a row no page showed.
    assert hers.post(REVIEW, data=old).status_code == 303
    assert names_of(hers) == untouched
    stale = hers.post(REVIEW, data={**drawn(hers), "day": YESTERDAY.isoformat()})
    assert stale.headers["location"] == f"{UNFOLDED}&stale=yesterday#check-in"
    assert names_of(hers) == untouched
    said = hers.get(stale.headers["location"], headers=PAGE).text
    assert "That page was from yesterday. Here is today&#39;s check-in." in said
    earlier = hers.post(REVIEW, data={**drawn(hers), "day": "2026-08-10"})
    assert earlier.headers["location"] == f"{UNFOLDED}&stale=earlier#check-in"
    strange = json.dumps([["assignment-on-no-list", None, "0" * 16]])
    assert hers.post(REVIEW, data={"day": TODAY.isoformat(), "shown": strange}).status_code == 303
    assert names_of(hers) == untouched


def test_a_review_writes_no_report_and_an_update_acknowledges_nothing(hers: TestClient) -> None:
    page = hers.get(UNFOLDED, headers=PAGE).text
    done = hers.post(
        f"/student/actions/assignments/{COLLAGE.assignment_id}/report",
        data={**row_form(page, COLLAGE.assignment_id), "status": "done"},
    )
    assert done.status_code == 303, done.text
    where = done.headers["location"]
    assert where.startswith(f"{UNFOLDED}&saved={COLLAGE.assignment_id}")
    assert where.endswith("#check-in")
    assert kept(hers).acknowledged(TODAY) == frozenset()
    assert hers.post(REVIEW, data=drawn(hers)).status_code == 303
    assert store_of(hers).student_reports(SKETCH.assignment_id) == []
    assert (SKETCH.assignment_id, None) in kept(hers).acknowledged(TODAY)


def test_done_then_undo_back_to_an_acknowledged_not_yet_is_settled_again(
    hers: TestClient,
) -> None:
    assert hers.post(REVIEW, data=drawn(hers)).status_code == 303
    assert status_of(hers)["open"] == 0
    stood = store_of(hers).student_reports(COLLAGE.assignment_id)[-1].report_id
    done = hers.post(
        f"/student/actions/assignments/{COLLAGE.assignment_id}/report",
        data={"status": "done", "note": "glue is drying", "expected_report_id": stood, "week": ""},
    )
    assert done.status_code == 303, done.text
    made = store_of(hers).student_reports(COLLAGE.assignment_id)[-1].report_id
    undone = hers.post(
        f"/student/actions/assignments/{COLLAGE.assignment_id}/undo-report",
        data={"report_id": made, "week": ""},
    )
    assert undone.status_code == 303, undone.text
    assert status_of(hers)["open"] == 0
    # An undo of a first update leaves nothing standing, which no review acknowledged.
    other = store_of(hers)
    other.upsert_assignments([POSTER])
    assert status_of(hers)["open"] == 1


def test_after_completion_added_work_is_shown_and_stays_quiet(hers: TestClient) -> None:
    assert hers.post(REVIEW, data=drawn(hers)).status_code == 303
    assert status_of(hers)["done"] is True
    store_of(hers).upsert_assignments([POSTER])
    kept(hers).mark_reminded(TODAY, datetime.now(UTC))
    after = status_of(hers)
    assert (after["open"], after["badge"]) == (1, 0)
    assert str(after["line"]) == "Today's check-in: done. 1 added since your check-in."
    assert POSTER.assignment_id not in names_of(hers)
    state = state_of(hers)
    transport = state.push_transport
    assert isinstance(transport, StandInTransport)
    assert hers.portal is not None
    result = hers.portal.call(partial(routes.send_reminder, state, test=False))
    assert (result.decision, transport.sent) == (rules.COMPLETED, [])
    assert kept(hers).sends() == []


def test_only_the_enrolled_device_is_answered_a_badge(hers: TestClient) -> None:
    """A reminder is pending. Her other device, one that names no subscription, and one whose
    place another took are each answered the same check-in and no badge."""
    elsewhere = "https://web.push.apple.com/another-made-up-subscription"
    kept(hers).mark_reminded(TODAY, datetime.now(UTC))
    enrolled = status_of(hers)
    assert (enrolled["badge"], enrolled["this_device"]) == (1, True)
    for endpoint in (elsewhere, None):
        other = status_of(hers, endpoint)
        assert (other["badge"], other["this_device"], other["enrolled"]) == (0, False, True)
        assert (other["open"], other["line"], other["block"]) == (
            enrolled["open"],
            enrolled["line"],
            enrolled["block"],
        )
    garbled = hers.get(STATUS, headers={routes.DEVICE_HEADER: device_id_of(ENDPOINT).upper()})
    assert garbled.json()["badge"] == 0
    kept(hers).enroll(elsewhere, "made-up-key", "made-up-secret", datetime.now(UTC))
    assert status_of(hers)["badge"] == 0
    assert status_of(hers, elsewhere)["badge"] == 1


def settled_but_unseen(client: TestClient) -> None:
    """Acknowledge every open row directly, so the next evaluation is the one that finds the
    day complete."""
    state = state_of(client)
    found = rules.todays_check_in(
        routes.read_record(state), TODAY, kept(client).acknowledged(TODAY)
    )
    assert found.open
    kept(client).acknowledge(
        TODAY, [(row.assignment.assignment_id, row.standing_id) for row in found.open], NOON
    )
    assert kept(client).day(TODAY).completed_at is None


@pytest.mark.parametrize("by", ["status", "week", "review", "reminder"])
def test_homework_saved_while_the_day_is_judged_never_lands_inside_the_judgment(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """A writer that holds no lock of the application, as a screenshot save's is, starts once
    an evaluation has read the record. The completion it records must be one the record still
    bears out: the new work lands after the mark, never between the reading and it."""
    store, record = kept(hers), store_of(hers)
    form = drawn(hers)
    if by != "review":
        settled_but_unseen(hers)
    landed = threading.Event()
    writers: list[threading.Thread] = []
    read_days, mark = store.acknowledged, store.mark_completed
    inside: list[bool] = []

    def lands() -> None:
        record.upsert_assignments([POSTER])
        landed.set()

    def acknowledged(day: date) -> frozenset[tuple[str, str | None]]:
        if not writers:
            writers.append(threading.Thread(target=lands))
            writers[0].start()
            landed.wait(0.2)
        return read_days(day)

    def mark_completed(day: date, now: datetime, listed: Iterable[str]) -> bool:
        inside.append(landed.is_set())
        return mark(day, now, listed)

    monkeypatch.setattr(store, "acknowledged", acknowledged)
    monkeypatch.setattr(store, "mark_completed", mark_completed)
    if by == "status":
        status_of(hers)
    elif by == "week":
        assert hers.get(WEEK, headers=PAGE).status_code == 200
    elif by == "review":
        assert hers.post(REVIEW, data=form).status_code == 303
    else:
        assert hers.portal is not None
        hers.portal.call(partial(routes.send_reminder, state_of(hers), test=False))
    writers[0].join(5)
    assert landed.is_set()
    assert inside == [False]
    after = status_of(hers)
    assert (after["open"], after["badge"]) == (1, 0)
    assert str(after["line"]) == "Today's check-in: done. 1 added since your check-in."


def test_homework_added_after_her_week_was_read_keeps_the_day_open(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Her week reads the record, then draws. Homework that lands between the two is open on
    the check-in she is shown, and the day is not marked complete from the earlier reading."""
    settled_but_unseen(hers)
    drawn_form = student.fresh_signal_form

    def lands_first(state: ApplicationState, evening: date) -> student.SignalForm:
        store_of(hers).upsert_assignments([POSTER])
        return drawn_form(state, evening)

    monkeypatch.setattr(student, "fresh_signal_form", lands_first)
    page = hers.get(UNFOLDED, headers=PAGE).text
    assert "Art: Color wheel poster" in words(page[page.index('id="check-in"') :])
    assert kept(hers).day(TODAY).completed_at is None
    assert status_of(hers)["done"] is False


def test_a_signed_out_tap_on_a_reminder_comes_back_to_the_unfolded_check_in(
    hers: TestClient,
) -> None:
    opens = check_in_address(SECURE_ORIGIN).removeprefix(SECURE_ORIGIN).partition("#")[0]
    assert opens == UNFOLDED
    nobody = device(hers.app, None)
    asked = nobody.get(opens, headers=PAGE)
    assert asked.status_code == 303
    where = asked.headers["location"]
    assert where.startswith("/sign-in?next=")
    page = nobody.get(where, headers=PAGE).text
    came_in = nobody.post(
        "/sign-in", data={"passphrase": HERS, "next": unescape(hidden(page, "next"))}
    )
    assert came_in.status_code == 303
    assert came_in.headers["location"] == UNFOLDED
    assert 'id="check-in"' in nobody.get(came_in.headers["location"], headers=PAGE).text


def test_the_rows_are_a_plain_list_and_change_is_a_full_height_link(hers: TestClient) -> None:
    page = hers.get(UNFOLDED, headers=PAGE).text
    block = page[page.index('id="check-in"') :]
    block = block[: block.index("</section>")]
    assert block.count('<ul class="compact-rows">') == 1
    assert block.count('<li class="compact-row">') == block.count("<li")
    assert block.count('<a class="to-help"') == block.count('aria-label="Change:') == 1


def test_stop_while_a_reminder_is_pending_clears_the_badge_and_the_check_in(
    hers: TestClient,
) -> None:
    kept(hers).mark_reminded(TODAY, datetime.now(UTC))
    before = status_of(hers)
    assert (before["enrolled"], before["badge"]) == (True, 1)
    stopped = hers.post("/student/check-in/stop", headers=PAGE)
    assert stopped.status_code == 303
    after = status_of(hers)
    assert (after["enrolled"], after["badge"], after["block"], after["line"]) == (
        False,
        0,
        "",
        None,
    )
    page = hers.get(stopped.headers["location"], headers=PAGE).text
    assert "Reminders are off for this device." in page
    assert 'id="check-in' not in hers.get(UNFOLDED, headers=PAGE).text


def test_a_form_that_cannot_be_read_reviews_nothing_and_a_dropped_answer_keeps_the_review(
    hers: TestClient,
) -> None:
    for form in (
        {"day": TODAY.isoformat()},
        {"day": "soon", "shown": "[]"},
        {"day": TODAY.isoformat(), "shown": "{}"},
        {"day": TODAY.isoformat(), "shown": json.dumps([["a", None, "b"]] * 65)},
        {"day": TODAY.isoformat(), "shown": json.dumps([["a", 4, "b"]])},
    ):
        refused = hers.post(REVIEW, data=form, headers=PAGE)
        assert refused.status_code == 422, form
        assert "That form could not be read, so nothing was reviewed." in refused.text
        assert 'id="check-in"' in refused.text
    assert kept(hers).acknowledged(TODAY) == frozenset()
    kept(hers).drop_next_response()
    dropped = hers.post(REVIEW, data=drawn(hers), headers=PAGE)
    assert dropped.status_code == 503
    assert dropped.headers["content-type"].startswith("text/plain")
    assert dropped.text == (
        "This response was dropped on purpose by the trial page. "
        "Open My week to see what was saved."
    )
    assert status_of(hers)["done"] is True
    assert hers.post(REVIEW, data=drawn_or_none(hers), headers=PAGE).status_code in (303, 422)


def drawn_or_none(client: TestClient) -> dict[str, str]:
    """The review form when the check-in still shows one, or a form with no rows."""
    page = client.get(UNFOLDED, headers=PAGE).text
    if f'action="{REVIEW}"' in page:
        return review_form(page)
    return {"day": TODAY.isoformat(), "shown": "[]"}


def test_a_refused_update_from_a_row_says_the_check_in_is_still_open(hers: TestClient) -> None:
    refused = hers.post(
        f"/student/actions/assignments/{SKETCH.assignment_id}/report",
        data={"note": "", "expected_report_id": "", "week": "", "report_view": "check_in"},
        headers=PAGE,
    )
    assert refused.status_code == 422
    problem = refused.text[refused.text.index('class="problem week-problem"') :]
    after = problem[problem.index("</p>") + len("</p>") :].lstrip()
    assert after.startswith(f'<p class="problem" id="check-in-still-open">{rules.STILL_OPEN}</p>')


def test_a_save_the_file_refuses_says_the_check_in_is_still_open(
    hers: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = hers.get(UNFOLDED, headers=PAGE).text
    form = review_form(page)

    def refuses(*given: object, **named: object) -> None:
        msg = "the file is held"
        raise sqlite3.OperationalError(msg)

    def cannot(*given: object, **named: object) -> None:
        raise CouldNotSave(SKETCH.assignment_id, sqlite3.OperationalError())

    with monkeypatch.context() as held:
        held.setattr(kept(hers), "acknowledge", refuses)
        review = hers.post(REVIEW, data=form, headers=PAGE)
        held.setattr(store_of(hers), "report_status", cannot)
        row = hers.post(
            f"/student/actions/assignments/{SKETCH.assignment_id}/report",
            data={**row_form(page, SKETCH.assignment_id), "status": "done"},
            headers=PAGE,
        )
    assert review.status_code == 500
    assert "<h1>Review not saved</h1>" in review.text
    assert rules.STILL_OPEN in review.text
    assert f'href="{WEEK}"' in review.text
    assert kept(hers).acknowledged(TODAY) == frozenset()
    assert row.status_code == 500
    assert f'id="check-in-still-open">{rules.STILL_OPEN}</p>' in row.text
    assert store_of(hers).student_reports(SKETCH.assignment_id) == []


def test_a_weekend_has_no_line_no_block_and_no_badge(hers: TestClient) -> None:
    saturday = date(2026, 8, 22)
    with_clock(hers, SetClock(saturday, datetime(2026, 8, 22, 15, 0, tzinfo=UTC)))
    kept(hers).mark_reminded(saturday, datetime.now(UTC))
    answer = status_of(hers)
    assert answer == {
        "day": "2026-08-22",
        "enrolled": True,
        "this_device": True,
        "line": None,
        "open": 0,
        "done": False,
        "badge": 0,
        "block": "",
    }
    page = hers.get(UNFOLDED, headers=PAGE).text
    assert 'id="check-in' not in page
    assert "Reminders are on for this device." in page


def test_every_button_of_the_check_in_has_a_name_that_holds_its_words(hers: TestClient) -> None:
    page = hers.get(UNFOLDED, headers=PAGE).text
    assert names_without_their_words(page) == []
    assert names_not_led_by_their_words(page) == []
    block = page[page.index('id="check-in"') :]
    named = [name for _, name in control_names(block[: block.index("</section>")])]
    assert "I reviewed the rest" in named
    assert len(named) == len(set(named))


def test_a_parent_reaches_none_of_it_and_another_origin_is_refused(hers: TestClient) -> None:
    parent = device(hers.app, THEIRS)
    form = drawn(hers)
    for method, path in ROUTES:
        answer = parent.request(method, path, data=form if path == REVIEW else None)
        expected = 200 if path.endswith("script.js") else 403
        assert answer.status_code == expected, path
    assert kept(hers).acknowledged(TODAY) == frozenset()
    week = parent.get(WEEK, headers=PAGE).text
    assert not [mark for mark in NEW_MARKUP if mark in week]
    nobody = device(hers.app, None)
    assert nobody.get(STATUS).status_code == 401
    assert nobody.post("/student/check-in/remind", json={}).status_code == 401
    for method, path in ROUTES:
        if method == "POST":
            for origin in ({"Origin": "https://elsewhere.example"}, {}):
                elsewhere = TestClient(
                    hers.app, base_url=SECURE_ORIGIN, follow_redirects=False, headers=origin
                )
                elsewhere.cookies = hers.cookies
                assert elsewhere.post(path, data=form).status_code == 403, path
    assert kept(hers).acknowledged(TODAY) == frozenset()
    assert kept(hers).device() is not None


def test_with_the_flag_off_no_address_of_it_answers_and_no_page_shows_it() -> None:
    settings = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
        }
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        signed_in(client, HERS)
        assert state_of(client).check_in is None
        assert state_of(client).push_transport is None
        for _, path in ROUTES:
            for method in ("GET", "POST", "PUT", "DELETE"):
                assert client.request(method, path).status_code == 404, (method, path)
        for address in (WEEK, UNFOLDED, "/student/homework-notes", "/student/grades"):
            page = client.get(address, headers=PAGE)
            assert page.status_code == 200, address
            assert not [mark for mark in NEW_MARKUP if mark in page.text], address
        refused = client.post(
            "/student/actions/assignments/assignment-canal-essay/report",
            data={
                "status": "done",
                "note": "",
                "expected_report_id": "",
                "week": "",
                "report_view": "check_in",
            },
            headers=PAGE,
        )
        assert refused.status_code == 422
        assert BAD_RETURN in unescape(refused.text)
        assert rules.STILL_OPEN not in refused.text


def test_with_the_flag_off_her_weeks_template_renders_as_it_does_without_the_guards() -> None:
    """With the trial off a page's bytes are what they are without it. Two facts pin that for
    her week, and either fails if a guard leaks one byte. The template with the two guarded
    lines taken out, each matched whole, is byte for byte the template without the trial, by
    its SHA-256; update that constant only with an edit to the template that is not the
    trial's. And each guarded line renders as nothing at all, in the application's own
    template environment, when ``check_in`` is not handed to the page or is ``None``."""
    folder = pathlib.Path(page_templates().env.loader.searchpath[0])  # type: ignore[union-attr]
    source = (folder / "student_due_this_week.html").read_text(encoding="utf-8")
    for guard in GUARDS:
        assert source.count(guard) == 1
        source = source.replace(guard, "")
    assert not re.search("check.in", source)
    assert hashlib.sha256(source.encode("utf-8")).hexdigest() == WEEK_TEMPLATE_WITHOUT_THE_GUARDS
    environment: Environment = page_templates().env
    for guard in GUARDS:
        assert environment.from_string(f"a\n  {guard}\n  b").render() == "a\n  \n  b"
        assert environment.from_string(f"a{guard}b").render(check_in=None) == "ab"
