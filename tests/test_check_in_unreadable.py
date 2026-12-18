# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for homework that is on record while her updates or her hand-in record cannot be
read: the store answers it apart from homework that is gone, every press of its card gives
the card back with her answers and a true sentence, and a save of it keeps its line
without an Undo. Every press is a plain form post, and the tables are read back after it."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import CardInputs
from blossom.noticing import read_everything
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores import check_in_saves
from blossom.stores.check_in_saves import CheckInSaves, new_key
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
    store_of,
    with_clock,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
FRIDAY = date(2026, 12, 11)
TODAY = date(2026, 12, 14)
"""A Monday: a school day."""
TUESDAY = date(2026, 12, 15)
BEFORE = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
TUESDAY_AT_410 = datetime(2026, 12, 15, 21, 10, tzinfo=UTC)
HOME = "/student/check-in"
CARD = f"{HOME}/homework/"
SAVE = f"{HOME}/save"
UNDO = f"{HOME}/undo"
DRAWS = f"{HOME}/page"
OUTCOME = f"{HOME}/outcome"
STOP_SAVE = f"{HOME}/stop-save"
KEEPS = "/sign-in/check-in"
CANNOT_READ = "Blossom can't read this one. A parent can help."
NOT_IN_BLOSSOM = "That homework is not in Blossom."
CHANGED_AFTER = "This was changed after you saved it."
NOT_SURE = "Not sure that saved"
LEAVE = "Leave without saving?"
YOU_SAVED = "You saved Done, Still to turn in at 4:03 PM."
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a card's press may touch: the check-in's four and her two chains."""
BROKEN = {
    "updates": "UPDATE student_reports SET status = 'made-up' WHERE assignment_id = ?",
    "hand_in": "UPDATE hand_in_events SET state = 'made-up' WHERE assignment_id = ?",
}
"""What makes each of her two chains unreadable: a value no reading knows."""
CHAINS = tuple(BROKEN)
PRESSES = {
    "save": SAVE,
    "back": DRAWS,
    "keep": DRAWS,
    "blossoms": DRAWS,
    "mine": DRAWS,
    "clear": DRAWS,
    "undo": UNDO,
    "check": OUTCOME,
    "stop": STOP_SAVE,
}
"""Every press a card's form names, and where a page sends it."""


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
LONG_AGO = work("sketch", "Color wheel sketch", "Art", FRIDAY - timedelta(days=40))
"""Done and turned in long before, so no rule lists it."""
TITLE = HISTORY.title
NAME = HISTORY.assignment_id


@contextmanager
def running(*items: Assignment) -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and exactly these
    made-up assignments. The one from long ago stands at Done and turned in."""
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
        if LONG_AGO in items:
            name = LONG_AGO.assignment_id
            records.report_status(name, "done", None, expected_head=None, now=BEFORE, today=FRIDAY)
            records.record_hand_in(
                name, "turned_in", None, None, expected_head=None, now=BEFORE, today=FRIDAY
            )
        with_real_clock(client, SetClock(TODAY, AT_403))
        yield client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy with Math due today, History due tomorrow and one homework off the
    list."""
    with running(MATH, HISTORY, LONG_AGO) as client:
        yield client


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


def dump(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a card's press may touch."""
    raw = store_of(client)._connection
    return {
        table: raw.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
        for table in TABLES
    }


def break_chain(client: TestClient, chain: str, item: Assignment = HISTORY) -> None:
    """Make one of a homework's two chains unreadable, as a value no reading knows does."""
    raw = store_of(client)._connection
    raw.execute(BROKEN[chain], (item.assignment_id,))
    raw.commit()


def remove(client: TestClient, item: Assignment) -> None:
    """Take an assignment off the record, as a deletion does."""
    raw = store_of(client)._connection
    raw.execute("DELETE FROM assignments WHERE assignment_id = ?", (item.assignment_id,))
    raw.commit()


def said(page: Response) -> str:
    """The words of the check-in's own part of a page."""
    text = page.text
    start = text.index(">", text.index('<div class="check-in"')) + 1
    return words(text[start : text.index(f'<script defer src="{HOME}/script.js"')])


class _Forms(HTMLParser):
    """Reads a page's forms the way a browser does: the fields each would send, a box or a
    choice only when it is checked, and the words of its buttons."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[dict[str, str], list[str]]] = []
        self._button: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append(({}, []))
        elif tag == "input" and "name" in given and self.forms:
            choice = given.get("type") in ("checkbox", "radio")
            if not choice or "checked" in given:
                self.forms[-1][0][given["name"]] = given.get("value", "")
        elif tag == "button" and self.forms:
            self._button = []

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._button.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "button" and self._button is not None:
            self.forms[-1][1].append(" ".join("".join(self._button).split()))
            self._button = None


def form_of(page: Response, field: str = "seen") -> dict[str, str]:
    """What the one form of a page that carries ``field`` would send, with no press."""
    reader = _Forms()
    reader.feed(page.text)
    found = [sent for sent, _ in reader.forms if field in sent]
    assert len(found) == 1, page.text
    return found[0]


def buttons(page: Response) -> list[str]:
    """The words of every button of a page."""
    reader = _Forms()
    reader.feed(page.text)
    return [word for _, named in reader.forms for word in named]


def card_of(client: TestClient, item: Assignment = HISTORY) -> Response:
    """One homework's card, opened as its row opens it."""
    page = client.get(f"{CARD}{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return page


def saved_done_to_turn_in(client: TestClient) -> str:
    """Her save of History as Done and still to turn in, through its card, so that both of
    its chains hold a report and its card offers an Undo; the save's key."""
    sent = {**form_of(card_of(client)), "f": "1", "q": "needs_hand_in", "go": "save"}
    answer = client.post(SAVE, data=sent, headers=PAGE)
    assert (answer.status_code, answer.headers["location"]) == (303, f"{HOME}?saved={sent['key']}")
    return sent["key"]


def answered(client: TestClient) -> dict[str, str]:
    """The card of the saved History with a new answer of hers chosen: turned in."""
    sent = form_of(card_of(client))
    assert (sent["f"], sent["q"]) == ("1", "needs_hand_in")
    assert well_kept(sent["saved"])
    return {**sent, "q": "turned_in"}


def well_kept(key: str) -> bool:
    """Whether a card names the save whose Undo it offers."""
    return check_in_saves.well_formed(key)


@pytest.mark.parametrize("chain", CHAINS)
@pytest.mark.parametrize("go", [name for name in PRESSES if name not in ("back", "mine", "clear")])
def test_a_press_of_a_card_whose_homework_is_unreadable_gives_the_card_back_with_her_answers(
    hers: TestClient, chain: str, go: str
) -> None:
    """Save, "Keep editing", "Use Blossom's", Undo, "Check again" and "Stop that save" of a
    card whose homework cannot be read: the card as its form carried it, named from the
    record, under the sentence that says so. Nothing is written and nothing is said of a
    save, of a change or of homework that is gone."""
    saved_done_to_turn_in(hers)
    sent = answered(hers)
    break_chain(hers, chain)
    before = dump(hers)

    answer = hers.post(PRESSES[go], data={**sent, "go": go}, headers=PAGE)

    assert "location" not in answer.headers, answer.headers
    shown = said(answer)
    assert "Update homework" in shown
    assert CANNOT_READ in shown
    for part in ("History", TITLE, "Due Tomorrow", YOU_SAVED):
        assert part in shown, part
    for never in (NOT_IN_BLOSSOM, NOT_SURE, CHANGED_AFTER, "Stopped", "Undone", "Still checking"):
        assert never not in shown, never
    back = form_of(answer)
    assert (back["key"], back["f"], back["q"]) == (sent["key"], "1", "turned_in")
    assert "Undo" not in buttons(answer)
    assert dump(hers) == before


@pytest.mark.parametrize("chain", CHAINS)
def test_back_and_the_presses_inside_more_work_as_everywhere_over_unreadable_homework(
    hers: TestClient, chain: str
) -> None:
    """Back with an answer asks before leaving and keeps the answer; "Undo my changes" and
    "Clear turn-in answer" drop only what they name and give the card back under the
    sentence. Nothing is written."""
    saved_done_to_turn_in(hers)
    sent = answered(hers)
    break_chain(hers, chain)
    before = dump(hers)

    leaving = hers.post(DRAWS, data={**sent, "go": "back"}, headers=PAGE)
    mine = hers.post(DRAWS, data={**sent, "go": "mine"}, headers=PAGE)
    cleared = hers.post(DRAWS, data={**sent, "go": "clear"}, headers=PAGE)

    assert "location" not in leaving.headers
    assert LEAVE in said(leaving)
    assert TITLE in said(leaving)
    assert NOT_IN_BLOSSOM not in said(leaving)
    assert (form_of(leaving)["f"], form_of(leaving)["q"]) == ("1", "turned_in")
    for answer in (mine, cleared):
        assert "location" not in answer.headers
        assert CANNOT_READ in said(answer)
        assert TITLE in said(answer)
        assert NOT_IN_BLOSSOM not in said(answer)
    assert (form_of(mine)["f"], form_of(mine)["q"]) == ("1", "needs_hand_in")
    assert (form_of(cleared)["f"], form_of(cleared).get("q")) == ("1", None)
    assert dump(hers) == before


@pytest.mark.parametrize("chain", CHAINS)
def test_a_card_of_unreadable_homework_restored_after_her_passphrase_keeps_her_answers(
    hers: TestClient, chain: str
) -> None:
    saved_done_to_turn_in(hers)
    sent = answered(hers)
    break_chain(hers, chain)
    before = dump(hers)
    hers.cookies.clear()

    asked = hers.post(SAVE, data={**sent, "go": "save"}, headers=PAGE)
    kept = form_of(asked, "passphrase")
    back = hers.post(KEEPS, data={**kept, "passphrase": HERS}, headers=PAGE)

    assert asked.status_code == 401
    assert "location" not in back.headers
    assert CANNOT_READ in said(back)
    assert TITLE in said(back)
    assert NOT_IN_BLOSSOM not in said(back)
    assert (form_of(back)["key"], form_of(back)["q"]) == (sent["key"], "turned_in")
    assert dump(hers) == before


@pytest.mark.parametrize("chain", CHAINS)
@pytest.mark.parametrize("item", [HISTORY, LONG_AGO], ids=["listed", "off the list"])
def test_the_card_of_unreadable_homework_opened_by_its_address_is_the_list_which_names_it(
    hers: TestClient, chain: str, item: Assignment
) -> None:
    """With no answer to keep, the card's address answers with the list, which names the
    homework with the sentence and never calls it gone."""
    saved_done_to_turn_in(hers)
    break_chain(hers, chain, item)
    before = dump(hers)

    opened = hers.get(f"{CARD}{item.assignment_id}", headers=PAGE)

    assert opened.status_code == 303
    where = opened.headers["location"]
    assert where.split("?")[0] == HOME
    assert "gone" not in where
    assert item.title not in where
    listed = hers.get(where, headers=PAGE)
    assert listed.status_code == 200
    assert item.title in said(listed)
    assert CANNOT_READ in said(listed)
    assert NOT_IN_BLOSSOM not in said(listed)
    assert dump(hers) == before


def test_the_card_of_homework_that_is_gone_is_still_answered_as_gone(hers: TestClient) -> None:
    remove(hers, HISTORY)

    opened = hers.get(f"{CARD}{NAME}", headers=PAGE)

    assert (opened.status_code, opened.headers["location"]) == (303, f"{HOME}?gone=1")
    assert NOT_IN_BLOSSOM in said(hers.get(opened.headers["location"], headers=PAGE))


@pytest.mark.parametrize("chain", CHAINS)
def test_the_store_answers_a_save_of_unreadable_homework_apart_from_one_that_is_gone(
    hers: TestClient, chain: str
) -> None:
    saved_done_to_turn_in(hers)
    records = store_of(hers)

    def save() -> object:
        return saves(hers).save(
            new_key(),
            NAME,
            CardInputs(drawn=True, finished=True, not_finished=False, quick="turned_in", more=None),
            work_head=None,
            hand_in_head=None,
            seen="made-up",
            digest="made-up",
            read=lambda: read_everything(records, records),
            now=AT_403,
            today=TODAY,
        )

    break_chain(hers, chain)
    before = dump(hers)
    unreadable = save()
    remove(hers, HISTORY)
    gone = save()

    assert type(unreadable).__name__ == "HomeworkUnreadable"
    assert not isinstance(unreadable, check_in_saves.HomeworkGone)
    assert isinstance(gone, check_in_saves.HomeworkGone)
    assert dump(hers) == before


def work_only_save(client: TestClient) -> str:
    """A save that wrote a work report alone, over a turn-in answer made elsewhere, so
    that the hand-in chain holds no report of the save's; the save's key."""
    store_of(client).record_hand_in(
        NAME, "needs_hand_in", None, None, expected_head=None, now=AT_403, today=TODAY
    )
    sent = {**form_of(card_of(client)), "f": "1", "go": "save"}
    answer = client.post(SAVE, data=sent, headers=PAGE)
    assert answer.status_code == 303, answer.text
    row = saves(client).receipt(sent["key"], TODAY)
    assert row is not None
    assert (row.row.work_report_id is None, row.row.hand_in_event_id) == (False, None)
    return sent["key"]


@pytest.mark.parametrize("chain", CHAINS)
def test_the_store_refuses_the_undo_of_a_save_whose_homework_is_unreadable(
    hers: TestClient, chain: str
) -> None:
    """An Undo is offered and accepted only while the homework is readable: the chain the
    save never wrote to counts too. The store answers it apart from an Undo with nothing
    to take back, and changes nothing."""
    key = work_only_save(hers)
    assert saves(hers).undo_parts(key, NAME, TODAY) == 1
    break_chain(hers, chain)
    before = dump(hers)

    offered = saves(hers).undo_parts(key, NAME, TODAY)
    refused = saves(hers).undo(key, NAME, now=AT_403, today=TODAY)
    nothing_saved = saves(hers).undo(new_key(), NAME, now=AT_403, today=TODAY)

    assert offered == 0
    assert type(refused).__name__ == "HomeworkUnreadable"
    assert isinstance(nothing_saved, check_in_saves.NotTakenBack)
    assert dump(hers) == before


@pytest.mark.parametrize("chain", CHAINS)
def test_the_line_of_a_save_whose_homework_became_unreadable_says_what_was_saved_and_no_undo(
    hers: TestClient, chain: str
) -> None:
    """The list's line of such a save: the title, the statuses stored with the save and
    when, then the sentence. No Undo, and never that it was changed after."""
    key = saved_done_to_turn_in(hers)
    break_chain(hers, chain)
    before = dump(hers)

    line = hers.get(f"{HOME}?saved={key}", headers=PAGE)

    assert f"Saved: {TITLE} {YOU_SAVED} {CANNOT_READ}" in said(line)
    assert CHANGED_AFTER not in said(line)
    assert "Undo" not in buttons(line)
    assert dump(hers) == before


def test_the_line_of_an_unreadable_save_of_an_earlier_day_says_the_day(hers: TestClient) -> None:
    key = saved_done_to_turn_in(hers)
    break_chain(hers, "updates")
    with_clock(hers, SetClock(TUESDAY, TUESDAY_AT_410))
    with_real_clock(hers, SetClock(TUESDAY, TUESDAY_AT_410))

    line = hers.get(f"{HOME}?saved={key}", headers=PAGE)

    assert "You saved Done, Still to turn in on Monday at 4:03 PM." in said(line)
    assert CANNOT_READ in said(line)
    assert CHANGED_AFTER not in said(line)


@pytest.mark.parametrize("chain", CHAINS)
def test_an_undo_of_an_unreadable_save_sent_anyway_changes_nothing(
    hers: TestClient, chain: str
) -> None:
    """Sent from the list's own form and from the card's, the Undo of a save whose homework
    cannot be read takes nothing back and is never called undone."""
    key = work_only_save(hers)
    card = form_of(card_of(hers))
    assert card["saved"] == key
    break_chain(hers, chain)
    before = dump(hers)

    listed = hers.post(UNDO, data={"key": key, "assignment": NAME}, headers=PAGE)
    carded = hers.post(UNDO, data={**card, "m": "turned_in", "go": "undo"}, headers=PAGE)

    assert (listed.status_code, listed.headers["location"]) == (303, f"{HOME}?saved={key}")
    line = hers.get(listed.headers["location"], headers=PAGE)
    assert CANNOT_READ in said(line)
    assert "Undone" not in said(line)
    assert "location" not in carded.headers
    assert CANNOT_READ in said(carded)
    assert "Undone" not in said(carded)
    assert form_of(carded)["m"] == "turned_in"
    assert dump(hers) == before
