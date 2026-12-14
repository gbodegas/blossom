# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the pages of the homework check-in, with scripts off: every press is a plain
form post built from the fields the page drew, and the tables are read back after it."""

import hashlib
import json
import pathlib
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from jinja2 import Environment

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.routes.hand_in import NEXT_ACTION_TOO_LONG
from blossom.routes.student import BAD_RETURN
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    Settings,
)
from blossom.stores.check_in import CheckInStore
from blossom.stores.check_in_saves import CheckInSaves
from blossom.stores.project_state import Assignment
from blossom.templating import page_templates
from tests.support import (
    HERS,
    SAME_ORIGIN,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
    state_of,
    store_of,
    with_clock,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
TUESDAY = date(2026, 12, 15)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
LATER = datetime(2026, 12, 14, 22, 30, tzinfo=UTC)
WEEK = "/student/due-this-week"
HOME = "/student/check-in"
ROUTES = (
    ("GET", "/student/check-in"),
    ("GET", "/student/check-in/status"),
    ("POST", "/student/check-in/remind"),
    ("POST", "/student/check-in/test"),
    ("POST", "/student/check-in/stop"),
    ("POST", "/student/check-in/page"),
    ("POST", "/student/check-in/save"),
    ("POST", "/student/check-in/all-good"),
    ("GET", "/student/check-in/result"),
    ("GET", "/student/check-in/outcome"),
    ("POST", "/student/check-in/outcome"),
    ("POST", "/student/check-in/stop-save"),
    ("POST", "/student/check-in/undo"),
    ("GET", "/student/check-in/homework/assignment-made-up-fractions"),
    ("GET", "/student/check-in/script.js"),
    ("GET", "/student/check-in/style.css"),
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


def work(name: str, title: str, course: str, due: date | None) -> Assignment:
    """One made-up assignment of Wren's."""
    return Assignment(
        assignment_id=f"assignment-made-up-{name}",
        course=course,
        title=title,
        due_date=due,
        dependencies=[],
        reported_submission_status="not_started",
    )


MATH = work("fractions", "Fractions practice sheet", "Math", TODAY)
HISTORY = work("timeline", "Bronze age timeline", "History", TUESDAY)
SPELLING = work("spelling", "Spelling list", "English", date(2026, 12, 18))
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))
ADDED = work("map", "Map of the canal", "History", TUESDAY)


@dataclass
class Sheet:
    """One form of a page as a browser holds it: where it goes, what it would send as it
    stands, every control's name, and each button by the name it is read by."""

    action: str = ""
    sent: dict[str, str] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)
    buttons: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)

    def at(self, item: Assignment) -> int:
        """The position of an assignment among the rows the form carries."""
        carried = [row[0] for row in json.loads(self.sent["rows"])]
        return carried.index(item.assignment_id)


class _Forms(HTMLParser):
    """Reads a page's forms the way a browser does: a control belongs to the form it
    names, or to the one it is inside."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[str, Sheet] = {}
        self._inside: str | None = None
        self._count = 0
        self._button: tuple[str, str, str, str | None, str | None] | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._count += 1
            self._inside = given.get("id") or f"#{self._count}"
            self.forms.setdefault(self._inside, Sheet()).action = given.get("action", "")
            return
        owner = given.get("form") or self._inside
        if owner is None:
            return
        sheet = self.forms.setdefault(owner, Sheet())
        if tag == "input" and "name" in given:
            sheet.names.add(given["name"])
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                sheet.sent[given["name"]] = given.get("value", "")
        elif tag == "button":
            self._button = (
                owner,
                given.get("name", ""),
                given.get("value", ""),
                given.get("formaction"),
                given.get("aria-label"),
            )
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = None
        elif tag == "button" and self._button is not None:
            owner, name, value, formaction, label = self._button
            said = label or " ".join(" ".join(self._text).split())
            self.forms[owner].buttons[said] = (name, value, formaction)
            self._button = None


def sheet(page: Response | str, button: str) -> Sheet:
    """The form of a page that holds the button read as ``button``."""
    reader = _Forms()
    reader.feed(page if isinstance(page, str) else page.text)
    found = [one for one in reader.forms.values() if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in reader.forms.values()])
    return found[0]


def press(
    client: TestClient,
    form: Sheet,
    button: str,
    *,
    tick: tuple[str, ...] = (),
    untick: tuple[str, ...] = (),
    choose: dict[str, str] | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked or emptied and these answers chosen or typed, each
    of which must be a control the page drew."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *untick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    for one in untick:
        data.pop(one, None)
    data.update(choose or {})
    if name:
        data[name] = value
    return client.post(formaction or form.action, data=data, headers=PAGE)


def trial_settings() -> Settings:
    """A trial copy's settings on the pinned Monday."""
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
    """A running trial copy at 4:03 PM with her signed in and four made-up assignments:
    Math at Not yet, History and Spelling with no update, Science Done and still to turn
    in."""
    with device(create_app(trial_settings()), None) as client:
        signed_in(client, HERS)
        records = store_of(client)
        records.upsert_assignments([MATH, HISTORY, SPELLING, SCIENCE])
        before = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
        friday = date(2026, 12, 11)
        records.report_status(
            MATH.assignment_id, "not_yet", None, expected_head=None, now=before, today=friday
        )
        records.report_status(
            SCIENCE.assignment_id, "done", None, expected_head=None, now=before, today=friday
        )
        records.record_hand_in(
            SCIENCE.assignment_id,
            "needs_hand_in",
            None,
            None,
            expected_head=None,
            now=before,
            today=friday,
        )
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running trial copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def everything_kept(client: TestClient) -> tuple[object, ...]:
    """All that a press could have written, for a before and after comparison."""
    return (
        [
            (reports(client, item), hand_ins(client, item))
            for item in (MATH, HISTORY, SPELLING, SCIENCE)
        ],
        saves(client).record(TODAY),
        saves(client).version(TODAY),
        saves(client).saved_on(TODAY),
    )


def update_page(client: TestClient, *items: Assignment) -> Sheet:
    """The update page for these assignments, reached as she does: the opening question,
    Make changes, a pick for each, Next."""
    opening = client.get(HOME, headers=PAGE)
    button = "Make changes"
    picker = sheet(press(client, sheet(opening, button), button), "Next")
    picks = tuple(f"p.{picker.at(item)}" for item in items)
    drawn = press(client, picker, "Next", tick=picks)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def test_the_card_is_first_on_her_week_and_start_opens_the_opening_question(
    hers: TestClient,
) -> None:
    week = hers.get(WEEK, headers=PAGE).text
    card = week[week.index('id="todays-check-in"') :]
    card = card[: card.index("</section>")]
    assert words(card).endswith("Time for your check-in Start")
    assert f'href="{HOME}"' in card
    assert week.index('id="todays-check-in"') < week.index("<h2")
    opening = hers.get(HOME, headers=PAGE)
    said = words(opening.text[opening.text.index('class="check-in"') :])
    assert "> < Back Does this list look right? Fractions practice sheet Math" in said
    for title in ("Bronze age timeline", "Spelling list", "Plant growth notes"):
        assert title in said
    assert "Math \N{MIDDLE DOT} Due today Not yet" in said
    assert "Science \N{MIDDLE DOT} Due Thursday, December 17 Done Still to turn in" in said
    assert "Find homework by week Make changes All good! Blossom does not" in said
    assert everything_kept(hers) == everything_kept(hers)


def test_all_good_writes_one_check_in_and_no_report_and_reopening_keeps_its_time(
    hers: TestClient,
) -> None:
    before = everything_kept(hers)[0]
    form = sheet(hers.get(HOME, headers=PAGE), "All good!")
    answered = press(hers, form, "All good!")
    assert answered.status_code == 303
    assert answered.headers["location"].startswith("/student/check-in/result?key=")
    record = saves(hers).record(TODAY)
    assert record is not None
    assert (record.checked_in_at, record.how) == (AT_403, "all_good")
    assert everything_kept(hers)[0] == before
    assert saves(hers).version(TODAY) == 1
    result = words(hers.get(answered.headers["location"], headers=PAGE).text)
    assert "You're checked in 4:03 PM" in result
    assert "Still to turn in Plant growth notes" in result
    assert result.count("Back to my week Make changes") == 1
    assert "No changes" not in result
    with_real_clock(hers, SetClock(TODAY, LATER))
    again = press(hers, form, "All good!")
    assert again.headers["location"] == answered.headers["location"]
    fresh = hers.get(HOME, headers=PAGE)
    assert "You're checked in 4:03 PM" in words(fresh.text)
    picker = press(hers, sheet(fresh, "Make changes"), "Make changes")
    assert press(hers, sheet(picker, "Next"), "< Back").headers["location"] == HOME
    assert saves(hers).record(TODAY) == record
    assert saves(hers).version(TODAY) == 1
    week = hers.get(WEEK, headers=PAGE).text
    assert f'<a href="{HOME}">Checked in at 4:03 PM.</a>' in week
    assert "Time for your check-in" not in week


def test_all_good_never_covers_work_added_after_the_list_was_shown(hers: TestClient) -> None:
    form = sheet(hers.get(HOME, headers=PAGE), "All good!")
    store_of(hers).upsert_assignments([MATH, HISTORY, SPELLING, SCIENCE, ADDED])
    answered = press(hers, form, "All good!")
    assert answered.status_code == 409
    said = words(answered.text)
    assert "Your list just changed" in said
    assert "Map of the canal History \N{MIDDLE DOT} Due tomorrow New No update yet" in said
    assert saves(hers).record(TODAY) is None
    assert saves(hers).version(TODAY) == 0
    again = press(hers, sheet(answered, "Look at the list again"), "Look at the list again")
    assert "Does this list look right?" in words(again.text)
    assert press(hers, sheet(again, "All good!"), "All good!").status_code == 303
    assert saves(hers).record(TODAY) is not None


def test_picking_and_leaving_writes_nothing_and_asks_only_when_a_draft_says_something(
    hers: TestClient,
) -> None:
    before = everything_kept(hers)
    picker = sheet(
        press(hers, sheet(hers.get(HOME, headers=PAGE), "Make changes"), "Make changes"), "Next"
    )
    assert press(hers, picker, "Find homework by week").headers["location"] == WEEK
    picked = (f"p.{picker.at(HISTORY)}",)
    drawn = press(hers, picker, "Next", tick=picked)
    assert "One picked" not in words(drawn.text)
    update = sheet(drawn, "Save")
    back = press(hers, update, "< Back")
    assert "What needs updating?" in words(back.text)
    assert "One picked" in words(back.text)
    assert press(hers, sheet(back, "Next"), "Find homework by week").headers["location"] == WEEK
    back = press(hers, update, "< Back", tick=(f"f.{update.at(HISTORY)}",))
    leaving = press(hers, sheet(back, "Next"), "Find homework by week")
    said = words(leaving.text)
    assert "Leave without saving? You're not checked in yet. Keep editing Leave" in said
    assert f'href="{WEEK}">Leave</a>' in leaving.text
    kept_editing = press(hers, sheet(leaving, "Keep editing"), "Keep editing")
    assert "What needs updating?" in words(kept_editing.text)
    assert everything_kept(hers) == before


def test_a_save_with_an_untouched_card_writes_nothing_and_keeps_the_other_answers(
    hers: TestClient,
) -> None:
    before = everything_kept(hers)
    update = update_page(hers, MATH, HISTORY, SPELLING)
    math, history, spelling = (update.at(item) for item in (MATH, HISTORY, SPELLING))
    refused = press(hers, update, "Save", tick=(f"f.{math}", f"f.{history}"))
    assert refused.status_code == 422
    assert words(refused.text).count("Nothing changed here. Update it or skip.") == 1
    assert everything_kept(hers) == before
    again = sheet(refused, "Save")
    assert (again.sent.get(f"f.{math}"), again.sent.get(f"f.{history}")) == ("1", "1")
    assert f"f.{spelling}" not in again.sent
    assert again.sent["key"] != update.sent["key"]
    saved = press(hers, again, "Skip: Spelling list")
    saved = press(hers, sheet(saved, "Save"), "Save")
    assert saved.status_code == 303
    assert reports(hers, MATH) == ["not_yet", "done"]
    assert reports(hers, HISTORY) == ["done"]
    assert reports(hers, SPELLING) == []
    assert [row.assignment_id for row in saves(hers).saved_on(TODAY)] == [
        MATH.assignment_id,
        HISTORY.assignment_id,
    ]


def test_an_untouched_save_checks_nobody_in_and_done_alone_is_one_work_report(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    refused = press(hers, update, "Save")
    assert refused.status_code == 422
    assert "Nothing changed here. Update it or skip." in words(refused.text)
    assert saves(hers).record(TODAY) is None
    saved = press(hers, sheet(refused, "Save"), "Save", tick=(f"f.{at}",))
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], [])
    record = saves(hers).record(TODAY)
    assert record is not None
    assert record.how == "save"
    result = hers.get(saved.headers["location"], headers=PAGE).text
    said = words(result)
    assert "Saved Bronze age timeline History \N{MIDDLE DOT} Due tomorrow Done" in said
    assert "Turn-in options Bronze age timeline Add to my turn-in list" in said
    assert "Update status" in said
    repeated = press(hers, sheet(refused, "Save"), "Save", tick=(f"f.{at}",))
    assert repeated.headers["location"] == saved.headers["location"]
    assert reports(hers, HISTORY) == ["done"]
    assert saves(hers).version(TODAY) == 1


def test_a_quick_yes_left_behind_by_an_untick_is_dropped_and_blocks_the_save(
    hers: TestClient,
) -> None:
    before = everything_kept(hers)
    update = update_page(hers, HISTORY, SPELLING)
    history, spelling = update.at(HISTORY), update.at(SPELLING)
    refused = press(
        hers,
        update,
        "Save",
        tick=(f"f.{spelling}",),
        choose={f"q.{history}": "turned_in"},
    )
    assert refused.status_code == 422
    assert everything_kept(hers) == before
    again = sheet(refused, "Save")
    assert again.sent[f"f.{spelling}"] == "1"
    saved = press(
        hers, again, "Save", untick=(f"q.{history}",), choose={f"m.{history}": "turned_in"}
    )
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == ([], ["turned_in"])
    assert (reports(hers, SPELLING), hand_ins(hers, SPELLING)) == (["done"], [])


def test_finished_and_not_finished_together_save_nothing_and_ask_for_one(hers: TestClient) -> None:
    before = everything_kept(hers)
    update = update_page(hers, HISTORY, SPELLING)
    history, spelling = update.at(HISTORY), update.at(SPELLING)
    refused = press(hers, update, "Save", tick=(f"f.{history}", f"n.{history}", f"f.{spelling}"))
    assert refused.status_code == 422
    assert "Pick one: finished or not finished." in words(refused.text)
    assert everything_kept(hers) == before
    again = sheet(refused, "Save")
    assert again.sent[f"f.{spelling}"] == "1"
    saved = press(hers, again, "Save", untick=(f"f.{history}",))
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["not_yet"], [])


def test_unticking_a_saved_done_writes_not_yet_and_leaves_still_to_turn_in(
    hers: TestClient,
) -> None:
    update = update_page(hers, SCIENCE)
    at = update.at(SCIENCE)
    assert update.sent[f"f.{at}"] == "1"
    assert update.sent[f"q.{at}"] == "needs_hand_in"
    saved = press(hers, update, "Save", untick=(f"f.{at}",))
    assert saved.status_code == 303
    assert reports(hers, SCIENCE) == ["done", "not_yet"]
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in"]
    opening = words(hers.get(HOME, headers=PAGE).text)
    assert "Still to turn in Plant growth notes" in opening


def test_science_to_not_sure_comes_off_the_turn_in_list_and_undo_puts_it_back(
    hers: TestClient,
) -> None:
    update = update_page(hers, SCIENCE)
    at = update.at(SCIENCE)
    drawn = press(hers, update, "Clear turn-in answer: Plant growth notes")
    cleared = sheet(drawn, "Save")
    assert cleared.sent[f"f.{at}"] == "1"
    assert f"q.{at}" not in cleared.sent
    shown = press(hers, cleared, "< Back", choose={f"m.{at}": "unknown"})
    forward = press(hers, sheet(shown, "Next"), "Next")
    assert "This comes off your turn-in list." in words(forward.text)
    saved = press(hers, sheet(forward, "Save"), "Save")
    assert saved.status_code == 303
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in", "unknown"]
    assert reports(hers, SCIENCE) == ["done"]
    result = words(hers.get(saved.headers["location"], headers=PAGE).text)
    assert "Still to turn in Plant growth notes" not in result
    assert "Done Not sure" in result
    plain = hers.get(f"{HOME}/homework/{SCIENCE.assignment_id}", headers=PAGE)
    assert "Undo: Plant growth notes" not in plain.text
    card = saved_card(hers, saved.headers["location"], SCIENCE)
    assert "Saved: Done \N{MIDDLE DOT} Not sure" in words(card.text)
    mine = "Undo my changes: Plant growth notes"
    redrawn = press(hers, sheet(card, mine), mine)
    assert sheet(redrawn, "Undo: Plant growth notes").sent == {
        "key": saved.headers["location"].partition("key=")[2],
        "assignment": SCIENCE.assignment_id,
    }
    record = saves(hers).record(TODAY)
    undone = press(hers, sheet(card, "Undo: Plant growth notes"), "Undo: Plant growth notes")
    assert undone.status_code == 303
    assert hand_ins(hers, SCIENCE) == ["needs_hand_in", "unknown", "needs_hand_in"]
    assert saves(hers).record(TODAY) == record
    after = hers.get(undone.headers["location"], headers=PAGE)
    assert "Saved: Done \N{MIDDLE DOT} Still to turn in" in words(after.text)
    assert "Undo: Plant growth notes" not in after.text
    assert "This was changed after your check-in" not in after.text
    again = press(hers, sheet(card, "Undo: Plant growth notes"), "Undo: Plant growth notes")
    assert again.status_code == 303
    assert len(hand_ins(hers, SCIENCE)) == 3


def test_undo_both_takes_back_two_parts_and_leaves_the_other_card_and_the_check_in(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY, SPELLING)
    history, spelling = update.at(HISTORY), update.at(SPELLING)
    saved = press(
        hers,
        update,
        "Save",
        tick=(f"f.{history}", f"f.{spelling}"),
        choose={f"q.{history}": "turned_in"},
    )
    assert saved.status_code == 303
    record = saves(hers).record(TODAY)
    picker = sheet(
        press(hers, sheet(hers.get(HOME, headers=PAGE), "Make changes"), "Make changes"), "Next"
    )
    picks = (f"p.{picker.at(SPELLING)}", f"p.{picker.at(MATH)}")
    several = press(hers, picker, "Next", tick=picks).text
    assert "Skip: Spelling list" in several
    assert 'aria-label="Undo: ' not in several
    assert "Undo both" not in several
    assert "This was changed after your check-in" not in several
    card = saved_card(hers, saved.headers["location"], HISTORY)
    button = "Undo both: Bronze age timeline"
    assert press(hers, sheet(card, button), button).status_code == 303
    assert reports(hers, HISTORY) == ["done", None]
    assert hand_ins(hers, HISTORY) == ["turned_in", None]
    assert (reports(hers, SPELLING), hand_ins(hers, SPELLING)) == (["done"], [])
    assert saves(hers).record(TODAY) == record
    assert [row.assignment_id for row in saves(hers).saved_on(TODAY)] == [SPELLING.assignment_id]


def test_a_later_turn_in_correction_writes_one_event_and_ends_the_two_part_undo(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    press(hers, update, "Save", tick=(f"f.{at}",), choose={f"q.{at}": "turned_in"})
    card = saved_card(hers, HOME, HISTORY)
    old = sheet(card, "Undo both: Bronze age timeline")
    form = sheet(card, "Save")
    at = form.at(HISTORY)
    assert form.sent[f"q.{at}"] == "turned_in"
    corrected = press(hers, form, "Save", choose={f"q.{at}": "not_required"})
    assert corrected.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (
        ["done"],
        ["turned_in", "not_required"],
    )
    stale = press(hers, old, "Undo both: Bronze age timeline")
    assert stale.status_code == 303
    assert hand_ins(hers, HISTORY) == ["turned_in", "not_required"]
    after = hers.get(stale.headers["location"], headers=PAGE).text
    assert "Undo both" not in after
    assert "Saved: Done \N{MIDDLE DOT} Nothing to turn in" in words(after)
    assert "This was changed after your check-in. Here is what Blossom has now." in words(after)


def test_add_to_my_turn_in_list_writes_only_when_saved_and_only_one_report(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    press(hers, update, "Save", tick=(f"f.{update.at(HISTORY)}",))
    before = everything_kept(hers)
    sends = kept(hers).sends()
    card = hers.get(f"{HOME}/homework/{HISTORY.assignment_id}?turn_in=add", headers=PAGE)
    form = sheet(card, "Save")
    at = form.at(HISTORY)
    assert form.sent[f"q.{at}"] == "needs_hand_in"
    assert f"s.{at}" in form.names
    leaving = press(hers, form, "< Back")
    assert "Leave without saving? You're still checked in from 4:03 PM." in words(leaving.text)
    assert f'href="{HOME}">Leave</a>' in leaving.text
    kept_editing = sheet(press(hers, sheet(leaving, "Keep editing"), "Keep editing"), "Save")
    assert kept_editing.sent[f"q.{at}"] == "needs_hand_in"
    assert "Skip: Bronze age timeline" not in kept_editing.buttons
    assert everything_kept(hers) == before
    with_real_clock(hers, SetClock(TODAY, LATER))
    saved = press(hers, form, "Save", choose={f"s.{at}": "Put it in the blue folder"})
    assert saved.status_code == 303
    assert reports(hers, HISTORY) == ["done"]
    events = store_of(hers).hand_in_chains([HISTORY.assignment_id])[HISTORY.assignment_id]
    assert [(one.state, one.next_action) for one in events] == [
        ("needs_hand_in", "Put it in the blue folder")
    ]
    assert saves(hers).record(TODAY) == before[1]
    assert kept(hers).sends() == sends


def test_words_the_record_will_not_keep_draw_the_card_again_with_every_draft(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY)
    press(hers, update, "Save", tick=(f"f.{update.at(HISTORY)}",))
    before = everything_kept(hers)
    card = hers.get(f"{HOME}/homework/{HISTORY.assignment_id}?turn_in=add", headers=PAGE)
    form = sheet(card, "Save")
    at = form.at(HISTORY)
    refused = press(hers, form, "Save", choose={f"s.{at}": "x" * 201})
    assert refused.status_code == 422
    assert everything_kept(hers) == before
    again = sheet(refused, "Save")
    assert again.sent[f"s.{at}"] == "x" * 201
    assert again.sent[f"q.{at}"] == "needs_hand_in"
    assert NEXT_ACTION_TOO_LONG in unescape(refused.text)
    assert "Skip: Bronze age timeline" not in again.buttons


def test_skip_undo_my_changes_and_back_keep_every_other_draft(hers: TestClient) -> None:
    before = everything_kept(hers)
    update = update_page(hers, MATH, HISTORY)
    math, history = update.at(MATH), update.at(HISTORY)
    drawn = press(
        hers,
        update,
        "Undo my changes: Fractions practice sheet",
        tick=(f"f.{math}", f"f.{history}"),
    )
    reset = sheet(drawn, "Save")
    assert f"f.{math}" not in reset.sent
    assert reset.sent[f"f.{history}"] == "1"
    skipped = sheet(press(hers, reset, "Skip: Bronze age timeline"), "Save")
    assert skipped.sent[f"f.{history}"] == "1"
    assert f"p.{history}" not in skipped.sent
    picker = sheet(press(hers, skipped, "< Back"), "Next")
    assert f"p.{history}" not in picker.sent
    again = sheet(press(hers, picker, "Next", tick=(f"p.{history}",)), "Save")
    assert again.sent[f"f.{history}"] == "1"
    alone = press(hers, again, "Skip: Bronze age timeline")
    alone = press(hers, sheet(alone, "Save"), "Skip: Fractions practice sheet")
    said = words(alone.text)
    assert "Does this list look right?" in said
    assert "You have changes that are not saved. One not saved." in said
    assert "All good!" not in said
    assert "Resume changes Discard changes" in said
    discarded = press(hers, sheet(alone, "Discard changes"), "Discard changes")
    assert "All good!" in words(discarded.text)
    assert everything_kept(hers) == before


def test_two_devices_save_at_once_and_the_second_sees_both_answers(hers: TestClient) -> None:
    first = update_page(hers, HISTORY)
    second = update_page(hers, HISTORY)
    at = first.at(HISTORY)
    assert press(hers, first, "Save", tick=(f"f.{at}",)).status_code == 303
    late = press(hers, second, "Save", choose={f"m.{at}": "needs_hand_in"})
    assert late.status_code == 409
    said = words(late.text)
    assert "Your list just changed" in said
    assert "Blossom now has: Done Your answer: Done, Still to turn in" in said
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], [])
    kept_mine = press(
        hers, sheet(late, "Keep mine: Bronze age timeline"), "Keep mine: Bronze age timeline"
    )
    saved = press(hers, sheet(kept_mine, "Save"), "Save")
    assert saved.status_code == 303
    assert hand_ins(hers, HISTORY) == ["needs_hand_in"]
    assert saves(hers).version(TODAY) == 2


def test_mondays_page_on_tuesday_checks_nobody_in_and_reads_mondays_save(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    opening = sheet(hers.get(HOME, headers=PAGE), "All good!")
    at = update.at(HISTORY)
    saved = press(hers, update, "Save", tick=(f"f.{at}",))
    with_clock(hers, SetClock(TUESDAY, AT_403))
    assert (
        press(hers, update, "Save", tick=(f"f.{at}",)).headers["location"]
        == (saved.headers["location"])
    )
    late = press(hers, opening, "All good!")
    assert late.status_code == 409
    said = words(late.text)
    assert (
        "That page was for Monday. Today is Tuesday. That page can't check you in for today."
        in said
    )
    assert "See if Monday's check-in saved Start today's check-in" in said
    assert saves(hers).record(TUESDAY) is None
    assert saves(hers).version(TUESDAY) == 0
    see = re.search(r'href="([^"]*outcome[^"]*)"', late.text)
    assert see is not None
    looked = hers.get(unescape(see[1]), headers=PAGE)
    assert "Still checking Check again Stop that save" in words(looked.text)
    stopped = press(hers, sheet(looked, "Stop that save"), "Stop that save")
    assert stopped.status_code == 303
    assert "Stopped. Nothing changed." in words(
        hers.get(stopped.headers["location"], headers=PAGE).text
    )
    assert press(hers, opening, "All good!").status_code == 409
    assert saves(hers).record(TUESDAY) is None


def test_a_title_that_changes_while_she_chooses_stops_the_save_and_blossoms_can_be_used(
    hers: TestClient,
) -> None:
    before = everything_kept(hers)
    update = update_page(hers, MATH, HISTORY)
    math, history = update.at(MATH), update.at(HISTORY)
    renamed = MATH.model_copy(update={"title": "Fractions practice sheet B"})
    store_of(hers).upsert_assignments([renamed, HISTORY, SPELLING, SCIENCE])
    late = press(hers, update, "Save", tick=(f"f.{math}", f"f.{history}"))
    assert late.status_code == 409
    said = words(late.text)
    assert "Your list just changed" in said
    assert "Blossom now has: Not yet Your answer: Done" in said
    assert everything_kept(hers) == before
    button = "Use Blossom's: Fractions practice sheet B"
    settled = press(hers, sheet(late, button), button)
    resumed = press(hers, sheet(settled, "Resume changes"), "Resume changes")
    form = sheet(resumed, "Save")
    assert f"f.{math}" not in form.names
    assert form.sent[f"f.{history}"] == "1"
    assert everything_kept(hers) == before
    saved = press(hers, form, "Save")
    assert saved.status_code == 303
    assert (reports(hers, MATH), reports(hers, HISTORY)) == (["not_yet"], ["done"])


def test_not_finished_yet_is_one_not_yet_report_and_not_sure_stays_not_sure(
    hers: TestClient,
) -> None:
    update = update_page(hers, HISTORY, SPELLING)
    history, spelling = update.at(HISTORY), update.at(SPELLING)
    saved = press(
        hers,
        update,
        "Save",
        tick=(f"n.{history}", f"f.{spelling}"),
        choose={f"m.{spelling}": "unknown"},
    )
    assert saved.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["not_yet"], [])
    assert (reports(hers, SPELLING), hand_ins(hers, SPELLING)) == (["done"], ["unknown"])
    result = words(hers.get(saved.headers["location"], headers=PAGE).text)
    assert "Done Not sure \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK} Turn-in options" in result
    card = hers.get(f"{HOME}/homework/{SPELLING.assignment_id}?turn_in=update", headers=PAGE)
    form = sheet(card, "Save")
    at = form.at(SPELLING)
    assert form.sent[f"q.{at}"] == "unknown"
    assert f"m.{at}" not in form.sent
    assert f'name="m.{at}" value="unknown"' not in card.text
    assert "Saved: Done \N{MIDDLE DOT} Not sure" in words(card.text)
    assert '<details class="more">' in card.text
    assert "Not sure Spelling list Saved" in words(card.text)
    assert press(hers, form, "Save").status_code == 422
    assert hand_ins(hers, SPELLING) == ["unknown"]


def test_four_saved_rows_show_three_and_a_row_that_shows_them_all(hers: TestClient) -> None:
    update = update_page(hers, MATH, HISTORY, SPELLING, SCIENCE)
    ticks = tuple(f"f.{update.at(item)}" for item in (MATH, HISTORY, SPELLING))
    saved = press(hers, update, "Save", tick=ticks, untick=(f"f.{update.at(SCIENCE)}",))
    assert saved.status_code == 303
    result = hers.get(saved.headers["location"], headers=PAGE).text
    assert result.count('class="check-in-row saved-row"') == 3
    assert "Show all four" in words(result)
    every = hers.get(f"{HOME}?all=1", headers=PAGE).text
    assert every.count('class="check-in-row saved-row"') == 4
    assert "Show all" not in words(every)
    for item in (MATH, HISTORY, SPELLING, SCIENCE):
        assert saved_card(hers, f"{HOME}?all=1", item).status_code == 200


def test_work_that_cannot_be_read_is_left_out_named_and_never_checked_in_over(
    hers: TestClient,
) -> None:
    records = store_of(hers)
    records._connection.execute("UPDATE hand_in_events SET state = 'invalid-state'")
    records._connection.commit()
    opening = hers.get(HOME, headers=PAGE)
    said = words(opening.text)
    cannot = "Blossom can't read this one. A parent can help. It is not part of this check-in."
    assert f"Plant growth notes {cannot}" in said
    assert "Science" not in said
    form = sheet(opening, "All good!")
    assert SCIENCE.assignment_id not in form.sent["rows"]
    answered = press(hers, form, "All good!")
    assert answered.status_code == 303
    result = words(hers.get(answered.headers["location"], headers=PAGE).text)
    assert f"Plant growth notes {cannot}" in result
    assert reports(hers, SCIENCE) == ["done"]
    assert hers.get(f"{HOME}/homework/{SCIENCE.assignment_id}", headers=PAGE).status_code == 404


def test_what_a_save_wrote_is_there_after_the_copy_is_started_again() -> None:
    settings = trial_settings()
    with device(create_app(settings), None) as first:
        signed_in(first, HERS)
        store_of(first).upsert_assignments([HISTORY])
        with_real_clock(first, SetClock(TODAY, AT_403))
        update = update_page(first, HISTORY)
        at = update.at(HISTORY)
        saved = press(first, update, "Save", tick=(f"f.{at}",), choose={f"q.{at}": "turned_in"})
        assert saved.status_code == 303
        wrote = (reports(first, HISTORY), hand_ins(first, HISTORY), saves(first).saved_on(TODAY))
    with device(create_app(settings), None) as again:
        signed_in(again, HERS)
        assert (reports(again, HISTORY), hand_ins(again, HISTORY)) == (["done"], ["turned_in"])
        assert (
            reports(again, HISTORY),
            hand_ins(again, HISTORY),
            saves(again).saved_on(TODAY),
        ) == (wrote)
        record = saves(again).record(TODAY)
        assert record is not None
        assert record.checked_in_at == AT_403
        assert saves(again).version(TODAY) == 1
        result = words(again.get(saved.headers["location"], headers=PAGE).text)
        assert "You're checked in 4:03 PM" in result
        assert "Bronze age timeline History \N{MIDDLE DOT} Due tomorrow Done Turned in" in result
        assert press(again, update, "Save", tick=(f"f.{at}",)).status_code == 303
        assert reports(again, HISTORY) == ["done"]


def test_enter_in_any_form_only_draws_the_same_page_again(hers: TestClient) -> None:
    opening = hers.get(HOME, headers=PAGE)
    picker = press(hers, sheet(opening, "Make changes"), "Make changes")
    update = press(hers, sheet(picker, "Next"), "Next", tick=("p.0",))
    for page, go in ((opening, "open"), (picker, "pick"), (update, "update")):
        form = page.text[page.text.index('class="check-in-form"') :]
        first = form[form.index("<button") : form.index("</button>")]
        assert first == (
            f'<button type="submit" name="go" value="{go}" class="visually-hidden"'
            ' tabindex="-1" aria-hidden="true">'
        ), go
        after = form[form.index("</button>") + 9 :]
        following = after[after.index("<button") : after.index("</button>")]
        assert "&lt; Back" in following or 'class="back"' in after[: after.index("<button")], go
    assert saves(hers).version(TODAY) == 0


def test_a_dropped_answer_keeps_the_save_and_her_week_shows_the_truth(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    kept(hers).drop_next_response()
    answered = press(hers, update, "Save", tick=(f"f.{update.at(HISTORY)}",))
    assert answered.status_code == 503
    assert routes.DROPPED in unescape(answered.text)
    assert f'<a href="{WEEK}">Back to my week</a>' in answered.text
    assert reports(hers, HISTORY) == ["done"]
    assert "Checked in at 4:03 PM." in hers.get(WEEK, headers=PAGE).text
    assert press(hers, update, "Save", tick=(f"f.{update.at(HISTORY)}",)).status_code == 303
    assert press(hers, update, "Save").status_code == 409
    assert reports(hers, HISTORY) == ["done"]


def test_a_weekend_and_a_form_no_page_made_are_never_an_error(hers: TestClient) -> None:
    refused = hers.post(
        f"{HOME}/save", data={"day": "soon", "rows": "[", "p.900": "1"}, headers=PAGE
    )
    assert refused.status_code == 422
    assert "That didn't save. Nothing was changed." not in words(refused.text)
    assert 'class="check-in"' not in refused.text
    with_clock(hers, SetClock(date(2026, 12, 19), AT_403))
    weekend = hers.get(HOME, headers=PAGE)
    assert weekend.status_code == 200
    assert "Back to my week" in words(weekend.text)
    assert "All good!" not in weekend.text
    assert "Time for your check-in" not in hers.get(WEEK, headers=PAGE).text
    card = sheet(hers.get(f"{HOME}/homework/{HISTORY.assignment_id}", headers=PAGE), "Save")
    saved = press(hers, card, "Save", tick=(f"f.{card.at(HISTORY)}",))
    assert saved.status_code == 303
    assert reports(hers, HISTORY) == ["done"]
    assert saves(hers).record(date(2026, 12, 19)) is None
    result = words(hers.get(saved.headers["location"], headers=PAGE).text)
    assert "Saved Saved Bronze age timeline" in result
    assert "You're checked in" not in result
    assert "4:03 PM" not in result
    assert "Still to turn in Plant growth notes" in result


def saved_card(client: TestClient, result: str, item: Assignment) -> Response:
    """The card of a saved row, opened as she opens it: by its link on a result."""
    page = client.get(result, headers=PAGE).text
    found = re.search(rf'href="({HOME}/homework/{item.assignment_id}\?saved=[^"]*)"', page)
    assert found is not None, item.title
    return client.get(unescape(found[1]), headers=PAGE)


def conflict_stays(client: TestClient, form: Sheet, before: object) -> None:
    """While a changed row is not settled, no press reaches the update page or a Save."""
    for go in ("next", "update", "again", "skip.0", "save"):
        path = "save" if go == "save" else "page"
        drawn = client.post(f"{HOME}/{path}", data={**form.sent, "go": go}, headers=PAGE)
        assert drawn.status_code == (409 if go == "save" else 200), go
        said = words(drawn.text)
        assert "Your list just changed" in said, go
        assert "Blossom now has:" in said, go
        assert "Your answer:" in said, go
    assert everything_kept(client) == before


def test_a_turn_in_answer_changed_elsewhere_is_never_read_as_hers(hers: TestClient) -> None:
    mine = update_page(hers, SCIENCE)
    other = update_page(hers, SCIENCE)
    at = mine.at(SCIENCE)
    assert press(hers, other, "Save", choose={f"q.{at}": "turned_in"}).status_code == 303
    late = press(hers, mine, "Save")
    assert late.status_code == 409
    assert "Your answer" not in words(late.text)
    changed = sheet(late, "Look at the list again")
    direct = hers.post(f"{HOME}/save", data={**changed.sent, "go": "save"}, headers=PAGE)
    assert direct.status_code == 422
    again = press(hers, changed, "Look at the list again")
    assert press(hers, sheet(again, "Save"), "Save").status_code == 422
    assert (reports(hers, SCIENCE), hand_ins(hers, SCIENCE)) == (
        ["done"],
        ["needs_hand_in", "turned_in"],
    )
    assert len(saves(hers).saved_on(TODAY)) == 1


def test_her_tick_is_kept_alone_when_the_turn_in_answer_changed_elsewhere(
    hers: TestClient,
) -> None:
    store_of(hers).record_hand_in(
        MATH.assignment_id,
        "needs_hand_in",
        None,
        None,
        expected_head=None,
        now=datetime(2026, 12, 11, 20, 0, tzinfo=UTC),
        today=date(2026, 12, 11),
    )
    mine = update_page(hers, MATH)
    other = update_page(hers, MATH)
    at = mine.at(MATH)
    assert mine.sent[f"q.{at}"] == "needs_hand_in"
    assert f"m.{at}" not in mine.sent
    assert (
        '<details class="more">'
        in hers.get(f"{HOME}/homework/{MATH.assignment_id}", headers=PAGE).text
    )
    assert press(hers, other, "Save", choose={f"m.{at}": "turned_in"}).status_code == 303
    late = press(hers, mine, "Save", tick=(f"f.{at}",))
    assert late.status_code == 409
    assert "Blossom now has: Not yet, Turned in Your answer: Done, Turned in" in words(late.text)
    button = "Keep mine: Fractions practice sheet"
    conflict_stays(hers, sheet(late, button), everything_kept(hers))
    kept_mine = press(hers, sheet(late, button), button)
    assert press(hers, sheet(kept_mine, "Save"), "Save").status_code == 303
    assert reports(hers, MATH) == ["not_yet", "done"]
    assert hand_ins(hers, MATH) == ["needs_hand_in", "turned_in"]


def test_a_saved_row_opens_its_card_on_a_later_day_for_undo_both(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    saved = press(hers, update, "Save", tick=(f"f.{at}",), choose={f"q.{at}": "turned_in"})
    with_clock(hers, SetClock(TUESDAY, AT_403))
    result = words(hers.get(saved.headers["location"], headers=PAGE).text)
    assert "Monday's check-in saved Monday, December 14, 4:03 PM" in result
    assert "You're checked in" not in result
    card = saved_card(hers, saved.headers["location"], HISTORY)
    button = "Undo both: Bronze age timeline"
    undone = press(hers, sheet(card, button), button)
    assert undone.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (
        ["done", None],
        ["turned_in", None],
    )
    assert saves(hers).record(TUESDAY) is None
    after = hers.get(undone.headers["location"], headers=PAGE).text
    assert "Undo" not in after.replace("Undo my changes", "")
    assert "This was changed after your check-in" not in after


def test_one_part_corrected_on_a_later_day_ends_that_saves_undo(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    saved = press(hers, update, "Save", tick=(f"f.{at}",), choose={f"q.{at}": "turned_in"})
    with_clock(hers, SetClock(TUESDAY, AT_403))
    card = saved_card(hers, saved.headers["location"], HISTORY)
    form = sheet(card, "Save")
    at = form.at(HISTORY)
    corrected = press(hers, form, "Save", choose={f"q.{at}": "needs_hand_in"})
    assert corrected.status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (
        ["done"],
        ["turned_in", "needs_hand_in"],
    )
    after = saved_card(hers, saved.headers["location"], HISTORY).text
    assert "Undo both" not in after
    assert "This was changed after your check-in. Here is what Blossom has now." in words(after)
    stale = press(
        hers, sheet(card, "Undo both: Bronze age timeline"), "Undo both: Bronze age timeline"
    )
    assert stale.status_code == 303
    assert hand_ins(hers, HISTORY) == ["turned_in", "needs_hand_in"]


def test_a_stopped_key_saves_nothing_and_a_fresh_key_stores_one_set(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    opening = sheet(hers.get(HOME, headers=PAGE), "All good!")
    for form in (update, opening):
        stopped = hers.post(f"{HOME}/stop-save", data={"key": form.sent["key"]}, headers=PAGE)
        assert stopped.status_code == 303
    late = press(hers, update, "Save", tick=(f"f.{at}",))
    assert late.status_code == 409
    assert "Stopped. Nothing changed. Your answers are still here." in words(late.text)
    assert (reports(hers, HISTORY), saves(hers).record(TODAY)) == ([], None)
    again = sheet(late, "Save")
    assert again.sent[f"f.{at}"] == "1"
    assert again.sent["key"] != update.sent["key"]
    refused = press(hers, opening, "All good!")
    assert refused.status_code == 409
    assert "Stopped. Nothing changed." in words(refused.text)
    assert saves(hers).record(TODAY) is None
    fresh = sheet(refused, "All good!")
    assert fresh.sent["key"] != opening.sent["key"]
    assert press(hers, fresh, "All good!").status_code == 303
    assert press(hers, again, "Save").status_code == 409
    renewed = press(
        hers, sheet(press(hers, again, "Save"), "Look at the list again"), "Look at the list again"
    )
    final = press(hers, sheet(renewed, "Save"), "Save")
    assert final.status_code == 303
    late = press(hers, update, "Save", tick=(f"f.{at}",))
    assert late.status_code == 303
    assert late.headers["location"].endswith("&" + final.headers["location"].partition("?")[2])
    assert reports(hers, HISTORY) == ["done"]
    assert saves(hers).version(TODAY) == 2
    record = saves(hers).record(TODAY)
    assert record is not None
    assert record.how == "all_good"


@pytest.mark.parametrize("original_first", [False, True])
def test_a_delayed_save_after_a_newer_one_writes_nothing(
    hers: TestClient, original_first: bool
) -> None:
    original = update_page(hers, HISTORY)
    newer = update_page(hers, HISTORY)
    at = original.at(HISTORY)
    presses = [(original, f"f.{at}"), (newer, f"n.{at}")]
    first, second = presses if original_first else presses[::-1]
    assert press(hers, first[0], "Save", tick=(first[1],)).status_code == 303
    late = press(hers, second[0], "Save", tick=(second[1],))
    assert late.status_code == 409
    assert "Your list just changed" in words(late.text)
    assert reports(hers, HISTORY) == (["done"] if original_first else ["not_yet"])
    assert len(saves(hers).saved_on(TODAY)) == 1
    assert saves(hers).version(TODAY) == 1
    if original_first:
        assert "Blossom now has: Done Your answer: Not yet" in words(late.text)


def test_an_undo_elsewhere_while_she_chooses_stops_her_save(hers: TestClient) -> None:
    first = update_page(hers, HISTORY)
    saved = press(hers, first, "Save", tick=(f"f.{first.at(HISTORY)}",))
    choosing = update_page(hers, SPELLING)
    card = saved_card(hers, saved.headers["location"], HISTORY)
    button = "Undo: Bronze age timeline"
    assert press(hers, sheet(card, button), button).status_code == 303
    late = press(hers, choosing, "Save", tick=(f"f.{choosing.at(SPELLING)}",))
    assert late.status_code == 409
    assert "Your list just changed" in words(late.text)
    assert (reports(hers, SPELLING), reports(hers, HISTORY)) == ([], ["done", None])


def test_done_with_no_turn_in_answer_is_listed_through_the_next_school_day(
    hers: TestClient,
) -> None:
    friday = date(2026, 12, 11)
    worksheet = work("worksheet", "Rivers worksheet", "Geography", friday)
    undated = work("undated", "Reading log", "English", None)
    records = store_of(hers)
    records.upsert_assignments([worksheet, undated])
    for item in (worksheet, undated):
        records.report_status(
            item.assignment_id,
            "done",
            None,
            expected_head=None,
            now=datetime(2026, 12, 11, 20, 0, tzinfo=UTC),
            today=friday,
        )
    monday = words(hers.get(HOME, headers=PAGE).text)
    assert "Rivers worksheet Geography \N{MIDDLE DOT} Was due Friday, December 11 Done" in monday
    assert "Reading log English \N{MIDDLE DOT} No due date Done" in monday
    with_clock(hers, SetClock(TUESDAY, AT_403))
    tuesday = words(hers.get(HOME, headers=PAGE).text)
    assert "Rivers worksheet" not in tuesday
    assert "Reading log" not in tuesday
    assert "Bronze age timeline" in tuesday
    assert hers.get(f"{HOME}/homework/{worksheet.assignment_id}", headers=PAGE).status_code == 200


def test_a_list_with_no_readable_row_has_no_check_in(hers: TestClient) -> None:
    records = store_of(hers)
    stale = sheet(hers.get(HOME, headers=PAGE), "All good!")
    names = records._connection.execute("SELECT assignment_id FROM assignments").fetchall()
    for (name,) in names:
        records.record_hand_in(
            name,
            "needs_hand_in",
            None,
            None,
            expected_head=None,
            now=datetime(2026, 12, 11, 20, 0, tzinfo=UTC),
            today=date(2026, 12, 11),
        )
    records._connection.execute("UPDATE hand_in_events SET state = 'invalid-state'")
    records._connection.commit()
    page = hers.get(HOME, headers=PAGE)
    said = words(page.text)
    assert (
        "Check-in not possible Blossom can't read your list right now. A parent can help." in said
    )
    assert "All good!" not in said
    assert "Make changes" not in said
    assert "Check-in not possible" in hers.get(WEEK, headers=PAGE).text
    assert press(hers, stale, "All good!").status_code == 409
    assert saves(hers).record(TODAY) is None


def test_tick_yes_then_clear_saves_done_only(hers: TestClient) -> None:
    update = update_page(hers, HISTORY)
    at = update.at(HISTORY)
    cleared = press(
        hers,
        update,
        "Clear turn-in answer: Bronze age timeline",
        tick=(f"f.{at}",),
        choose={f"q.{at}": "turned_in"},
    )
    form = sheet(cleared, "Save")
    assert (form.sent.get(f"f.{at}"), form.sent.get(f"q.{at}")) == ("1", None)
    assert press(hers, form, "Save").status_code == 303
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], [])


def test_twelve_saved_rows_show_three_and_every_row_opens_its_card(hers: TestClient) -> None:
    twelve = [work(f"extra-{n}", f"Reading card {n}", "English", TUESDAY) for n in range(12)]
    store_of(hers).upsert_assignments(twelve)
    update = update_page(hers, *twelve)
    saved = press(hers, update, "Save", tick=tuple(f"f.{update.at(item)}" for item in twelve))
    assert saved.status_code == 303
    result = hers.get(saved.headers["location"], headers=PAGE).text
    assert result.count('class="check-in-row saved-row"') == 3
    assert "Show all twelve" in words(result)
    assert [len(reports(hers, item)) for item in twelve] == [1] * 12
    every = re.search(r'href="([^"]*all=1[^"]*)"', result)
    assert every is not None
    assert hers.get(unescape(every[1]), headers=PAGE).text.count("saved-row") == 12
    for item in twelve:
        assert saved_card(hers, unescape(every[1]), item).status_code == 200


def test_a_draft_for_work_that_left_the_record_is_named_and_not_saved(hers: TestClient) -> None:
    update = update_page(hers, HISTORY, SPELLING)
    history, spelling = update.at(HISTORY), update.at(SPELLING)
    records = store_of(hers)
    records._connection.execute(
        "DELETE FROM assignments WHERE assignment_id = ?", (HISTORY.assignment_id,)
    )
    records._connection.commit()
    late = press(hers, update, "Save", tick=(f"f.{history}", f"f.{spelling}"))
    assert late.status_code == 409
    said = words(late.text)
    assert "One of your answers can't be saved. That homework is not in Blossom." in said
    assert reports(hers, SPELLING) == []
    again = press(hers, sheet(late, "Look at the list again"), "Look at the list again")
    resumed = press(hers, sheet(again, "Resume changes"), "Resume changes")
    assert press(hers, sheet(resumed, "Save"), "Save").status_code == 303
    assert (reports(hers, SPELLING), reports(hers, HISTORY)) == (["done"], [])


def test_the_help_and_the_folds_are_native_and_repeated_controls_name_their_assignment(
    hers: TestClient,
) -> None:
    similar = work("spelling-b", "Spelling list B", "English", date(2026, 12, 18))
    store_of(hers).upsert_assignments([similar])
    opening = hers.get(HOME, headers=PAGE)
    picker = sheet(press(hers, sheet(opening, "Make changes"), "Make changes"), "Next")
    picks = (f"p.{picker.at(SPELLING)}", f"p.{picker.at(similar)}")
    drawn = press(hers, picker, "Next", tick=picks)
    assert (
        '<details class="help"><summary aria-label="Help">?</summary>'
        "<p>Done means you have finished your part. It does not turn work in.</p></details>"
    ) in drawn.text
    assert drawn.text.count('<details class="more">') == 2
    form = sheet(drawn, "Save")
    assert set(form.buttons) == {
        "",
        "< Back",
        "Save",
        *(
            f"{verb}: {title}"
            for verb in ("Skip", "Undo my changes", "Clear turn-in answer")
            for title in ("Spelling list", "Spelling list B")
        ),
    }
    for control in ("I finished this", "More", "Not finished yet", "Did you turn it in?"):
        named = re.findall(
            rf'{re.escape(control)}</span><span class="visually-hidden">:? ([^<]*)</span>',
            drawn.text,
        )
        assert sorted(set(named)) == ["Spelling list", "Spelling list B"], control
    assert drawn.text.count(">Save</button>") == 1
    assert "disabled" not in drawn.text


def test_a_hostile_form_is_refused_and_never_an_error(hers: TestClient) -> None:
    good = sheet(hers.get(HOME, headers=PAGE), "All good!").sent
    name = MATH.assignment_id
    hostile = [
        {"rows": json.dumps([[name, None, None, "s", True]])},
        {"rows": json.dumps([[name, None, None, "s", 1.0]])},
        {"rows": json.dumps([[[name], None, None, "s", 1]])},
        {"rows": json.dumps([{name: 1}])},
        {"rows": json.dumps([[name, None, None, "s", 1]] * 2)},
        {"rows": "[" * 5000},
        {"rows": "[[1e999]]"},
        {"rows": json.dumps([[name, {"a": []}, None, "s", 1]])},
        {"version": "9" * 400},
        {"day": "2026-12-14T00:00"},
        {"key": "k" * 5000},
        {"go": "leave." + "x" * 5000},
        {"q.0": "done"},
        {"p.0": "2"},
        {"unknown": "1"},
    ]
    for change in hostile:
        for path in ("page", "save", "all-good"):
            answered = hers.post(f"{HOME}/{path}", data={**good, **change}, headers=PAGE)
            assert answered.status_code == 422, (path, change)
            assert "That didn't save. Nothing was changed." not in words(answered.text)
            assert 'class="check-in"' not in answered.text
    for path, data in (
        ("undo", {"key": [], "assignment": "x" * 5000}),
        ("stop-save", {"key": "k" * 5000}),
    ):
        assert hers.post(f"{HOME}/{path}", data=data, headers=PAGE).status_code == 303
    assert saves(hers).record(TODAY) is None
    assert saves(hers).version(TODAY) == 0


def test_a_parent_reaches_none_of_it_and_another_origin_is_refused(hers: TestClient) -> None:
    form = sheet(hers.get(HOME, headers=PAGE), "All good!")
    parent = device(hers.app, THEIRS)
    assert "Time for your check-in" not in parent.get(WEEK, headers=PAGE).text
    for method, path in ROUTES:
        if path.endswith((".js", ".css")):
            continue
        assert parent.request(method, path, data=form.sent).status_code == 403, path
    elsewhere = TestClient(
        hers.app,
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": "https://elsewhere.example"},
    )
    elsewhere.cookies = hers.cookies
    for path in ("all-good", "save", "page", "undo", "stop-save"):
        assert elsewhere.post(f"{HOME}/{path}", data=form.sent).status_code == 403, path
    assert saves(hers).record(TODAY) is None


def test_the_style_is_served_under_the_flag_and_every_page_loads_it(hers: TestClient) -> None:
    served = hers.get("/student/check-in/style.css")
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("text/css")
    assert served.text.startswith("/* SPDX-License-Identifier: AGPL-3.0-or-later */\n")
    assert '<link rel="stylesheet" href="/student/check-in/style.css">' in (
        hers.get(HOME, headers=PAGE).text
    )


def test_with_the_flag_off_no_address_of_it_answers_and_no_page_shows_it() -> None:
    settings = fixture_settings(
        **{
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": "2026-08-19",
        }
    )
    with TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN) as client:
        signed_in(client, HERS)
        assert state_of(client).check_in is None
        assert state_of(client).push_transport is None
        for _, path in ROUTES:
            for method in ("GET", "POST", "PUT", "DELETE"):
                assert client.request(method, path).status_code == 404, (method, path)
        for address in (WEEK, "/student/homework-notes", "/student/grades"):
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
