# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for when the check-in may say that a save happened, and when it may say that
nothing changed. Every press is a form post built from the fields a page drew, a look-up
and a stop carry the whole card as the page's script sends them, and the tables are read
before and after: which save's line is named, or none, what was written, and that the
sentence shown is true."""

import itertools
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.check_in import row_of
from blossom.noticing import read_everything
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in_saves import new_key
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
    THEIRS,
    SetClock,
    fixture_settings,
    signed_in,
    store_of,
    with_real_clock,
    words,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
HOME = "/student/check-in"
SAVE = f"{HOME}/save"
UNDO = f"{HOME}/undo"
FINISH = f"{HOME}/finish"
LOOK_UP = f"{HOME}/outcome"
STOP = f"{HOME}/stop-save"
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a press of the check-in may write."""
STOPPED_SAID = "Stopped. Nothing changed. Your answers are still here."
NOT_SURE = "Not sure that saved"
STILL_CHECKING = "Still checking"
ACTIONS = ("A saves", "B saves", "A stops", "A looks up", "Finish", "Undo")
"""What two tabs of one homework's card and the list can do, in any order: tab A saves
Done, tab B saves Done and Turned in, A's save is stopped or looked up, the list's button
is pressed, and the newest save that stands is taken back."""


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


MATH = work("fractions", "Fractions practice sheet", "Math", MONDAY)
HISTORY = work("timeline", "Bronze age timeline", "History", TUESDAY)


class _Forms(HTMLParser):
    """Reads what each form of a page would send as it stands."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, str]] = []
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "form":
            self.forms.append({})
            self._inside = True
        elif tag == "input" and self._inside and "name" in given:
            if given.get("type") not in ("checkbox", "radio") or "checked" in given:
                self.forms[-1][given["name"]] = given.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._inside = False


def form_with(page: Response, name: str) -> dict[str, str]:
    """What the one form of a page that sends a field of this name would send."""
    reader = _Forms()
    reader.feed(page.text)
    found = [one for one in reader.forms if name in one]
    assert len(found) == 1, (name, [sorted(one) for one in reader.forms])
    return found[0]


def device(app: object) -> TestClient:
    """One more device of hers on a running trial copy."""
    client = TestClient(
        app,  # type: ignore[arg-type]
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    signed_in(client, HERS)
    return client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy at 4:03 PM of the Monday with her signed in and exactly two made-up
    assignments with no update: Math, due today, and History, due tomorrow."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE_ORIGIN,
            "BLOSSOM_TODAY": MONDAY.isoformat(),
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
        records.upsert_assignments([MATH, HISTORY])
        with_real_clock(client, SetClock(MONDAY, AT_403))
        yield client


def tables(client: TestClient) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table a press could write."""
    records = store_of(client)
    with records.reading():
        return {
            table: [
                tuple(row)
                for row in records._connection.execute(f"SELECT * FROM {table} ORDER BY rowid")  # noqa: S608
            ]
            for table in TABLES
        }


def restore(client: TestClient, kept: dict[str, list[tuple[object, ...]]]) -> None:
    """Put the tables a press may write back as they were read."""
    records = store_of(client)
    for table, rows in kept.items():
        records._connection.execute(f"DELETE FROM {table}")  # noqa: S608
        for row in rows:
            marks = ", ".join("?" * len(row))
            records._connection.execute(f"INSERT INTO {table} VALUES ({marks})", row)  # noqa: S608
    records._connection.commit()


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def stands(client: TestClient, item: Assignment) -> tuple[str | None, str | None]:
    """What Blossom has for one homework: its work status and its turn-in state."""
    records = store_of(client)
    row = row_of(read_everything(records, records), item.assignment_id, MONDAY)
    assert row is not None
    return row.work, row.hand_in


def card(client: TestClient, item: Assignment = HISTORY, **answers: str) -> dict[str, str]:
    """What one homework's card would send with these answers, without a press."""
    page = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert page.status_code == 200, page.text
    return {**form_with(page, "seen"), **answers}


def send(client: TestClient, form: dict[str, str]) -> Response:
    """Press Save on a card's form."""
    return client.post(SAVE, data={**form, "go": "save"}, headers=PAGE)


def look_up(client: TestClient, form: dict[str, str]) -> Response:
    """Ask what became of a card's Save, with the whole card."""
    return client.post(LOOK_UP, data={**form, "go": "check"}, headers=PAGE)


def stop(client: TestClient, form: dict[str, str]) -> Response:
    """Stop a card's Save, with the whole card."""
    return client.post(STOP, data={**form, "go": "stop"}, headers=PAGE)


def line_of(form: dict[str, str]) -> str:
    """Where the line of a card's own save is drawn."""
    return f"{HOME}?saved={form['key']}"


def said(answer: Response) -> str:
    """The words of the check-in's part of a page."""
    return words(answer.text[answer.text.index('class="check-in"') :])


def test_the_same_form_sent_twice_or_asked_after_is_answered_its_one_line(
    hers: TestClient,
) -> None:
    form = card(hers, f="1", q="turned_in")
    unknown = look_up(hers, form)
    assert STILL_CHECKING in said(unknown)
    assert tables(hers)["check_in_saves"] == []
    first = send(hers, form)
    assert (first.status_code, first.headers["location"]) == (303, line_of(form))
    after = tables(hers)
    for ask in (send, look_up, stop, send):
        again = ask(hers, form)
        assert (again.status_code, again.headers["location"]) == (303, line_of(form)), ask
        assert tables(hers) == after, ask
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], ["turned_in"])
    line = said(hers.get(line_of(form), headers=PAGE))
    assert "Saved: Bronze age timeline Done, Turned in Undo" in line


def test_a_copied_tab_with_the_same_key_and_the_same_answers_gets_the_line(
    hers: TestClient,
) -> None:
    form = card(hers, f="1")
    assert send(hers, form).status_code == 303
    after = tables(hers)
    copied = send(device(hers.app), form)
    assert (copied.status_code, copied.headers["location"]) == (303, line_of(form))
    assert tables(hers) == after
    assert reports(hers, HISTORY) == ["done"]


def test_a_saved_key_is_answered_its_line_whatever_moved_since_and_writes_nothing(
    hers: TestClient,
) -> None:
    form = card(hers, f="1")
    assert send(hers, form).status_code == 303
    records = store_of(hers)
    head = records.student_reports(HISTORY.assignment_id)[-1].report_id
    records.report_status(
        HISTORY.assignment_id, "not_yet", None, expected_head=head, now=AT_403, today=MONDAY
    )
    after = tables(hers)
    for ask in (send, look_up, stop):
        again = ask(hers, form)
        assert (again.status_code, again.headers["location"]) == (303, line_of(form)), ask
    assert tables(hers) == after
    line = said(hers.get(line_of(form), headers=PAGE))
    assert "Saved: Bronze age timeline This was changed after you saved it." in line
    assert "Undo" not in line


def test_a_look_up_and_a_stop_of_a_key_with_nothing_kept_never_say_saved(
    hers: TestClient,
) -> None:
    form = card(hers, f="1")
    before = tables(hers)
    for _ in range(2):
        asked = look_up(hers, form)
        assert asked.status_code == 200
        assert STILL_CHECKING in said(asked)
        assert "Saved" not in said(asked)
        assert tables(hers) == before
    stopped = stop(hers, form)
    assert stopped.status_code == 409
    assert STOPPED_SAID in said(stopped)
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == ([], [])
    late = send(hers, form)
    assert late.status_code == 409
    assert STOPPED_SAID in said(late)
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == ([], [])
    assert tables(hers)["check_in_records"] == []


def test_the_digest_kept_with_a_key_holds_no_answer_text(hers: TestClient) -> None:
    assert send(hers, card(hers, HISTORY, f="1")).status_code == 303
    assert send(hers, card(hers, MATH, f="1", q="turned_in")).status_code == 303
    kept = tables(hers)
    first, second = (str(row[4]) for row in kept["check_in_saves"])
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert re.fullmatch(r"[0-9a-f]{64}", second)
    assert first != second
    for table in ("check_in_saves", "check_in_days", "check_in_records"):
        for word in (HISTORY.title, MATH.title, "turned_in", "done"):
            assert word not in repr(kept[table]), (table, word)
    assert HISTORY.title not in repr(kept["check_in_saved_rows"])


def test_a_saved_line_whose_homework_left_the_record_shows_no_title_and_no_undo(
    hers: TestClient,
) -> None:
    form = card(hers, f="1")
    assert send(hers, form).status_code == 303
    records = store_of(hers)
    records._connection.execute(
        "DELETE FROM assignments WHERE assignment_id = ?", (HISTORY.assignment_id,)
    )
    records._connection.commit()
    before = tables(hers)
    page = hers.get(line_of(form), headers=PAGE)
    assert page.status_code == 200
    assert HISTORY.title not in said(page)
    assert "Undo" not in said(page)
    assert MATH.title in said(page)
    assert tables(hers) == before


def judged(
    client: TestClient, order: tuple[str, ...], form: dict[str, str], answer: Response
) -> None:
    """What must hold after any answer to a card's form: a line it is sent to is its own
    save's, which stands as saved with every answer of that form; and it is told that it
    was stopped and nothing changed only while its key is stopped, never saved, and the
    homework is as the card showed it."""
    kept = {str(row[0]): row for row in tables(client)["check_in_saves"]}
    after = {str(row[0]): row for row in tables(client)["check_in_saved_rows"]}
    assert answer.status_code in (200, 303, 409), (order, answer.status_code)
    if answer.status_code == 303:
        place = answer.headers["location"]
        if place.startswith(f"{HOME}?saved="):
            assert place == line_of(form), order
            assert kept[form["key"]][1] == "saved", order
            assert after[form["key"]][5] == "done", order
            assert form.get("q") in (None, after[form["key"]][6]), order
        return
    assert NOT_SURE not in said(answer), order
    if STOPPED_SAID in said(answer):
        assert kept[form["key"]][1] == "stopped", order
        assert form["key"] not in after, order
        assert stands(client, HISTORY) == (None, None), order


def test_every_order_of_saves_stops_look_ups_the_lists_press_and_undo_keeps_what_is_said_true(
    hers: TestClient,
) -> None:
    """Two tabs of one homework's card and the list, and every order of four of the six
    actions, 360 in all, each checked after every answer, so every order of one, two and
    three is checked too. After each answer: a line a form is sent to is its own save's
    and holds its answers, stopped and nothing changed is said only when that is so, each
    key is kept once, the record holds no report and no turn-in answer that no form said,
    and only the list's press writes a check-in, once, which nothing after it changes."""
    listed = form_with(hers.get(HOME, headers=PAGE), "rows")
    tab_a = card(hers, f="1")
    tab_b = card(hers, f="1", q="turned_in")
    start = tables(hers)
    orders = list(itertools.permutations(ACTIONS, 4))
    assert len(orders) == 360
    for order in orders:
        restore(hers, start)
        record: list[tuple[object, ...]] = []
        for action in order:
            before = tables(hers)
            if action == "Undo":
                wrote = [
                    str(row[0])
                    for row in before["check_in_saved_rows"]
                    if row[1] == HISTORY.assignment_id and row[4] is None
                ]
                undone = hers.post(
                    UNDO,
                    data={
                        "key": wrote[-1] if wrote else new_key(),
                        "assignment": HISTORY.assignment_id,
                    },
                    headers=PAGE,
                )
                assert undone.status_code == 303, order
            elif action == "Finish":
                finished = hers.post(FINISH, data=listed, headers=PAGE)
                assert finished.status_code in (303, 409), (order, finished.status_code)
                if finished.status_code == 409:
                    assert tables(hers) == before, order
            else:
                form = tab_b if action == "B saves" else tab_a
                ask = {"A stops": stop, "A looks up": look_up}.get(action, send)
                judged(hers, order, form, ask(hers, form))
                if action == "A looks up":
                    assert tables(hers) == before, order
            rows = tables(hers)
            if action != "Finish":
                assert rows["check_in_records"] == before["check_in_records"], order
            if record:
                assert rows["check_in_records"] == record, order
            record = rows["check_in_records"]
            assert len(record) <= 1, order
            keys = [row[0] for row in rows["check_in_saves"]]
            assert len(keys) == len(set(keys)), order
            assert set(keys) <= {tab_a["key"], tab_b["key"]}, order
            assert set(reports(hers, HISTORY)) <= {"done", None}, order
            assert set(hand_ins(hers, HISTORY)) <= {"turned_in", None}, order
            assert reports(hers, MATH) == [], order
            assert hand_ins(hers, MATH) == [], order
