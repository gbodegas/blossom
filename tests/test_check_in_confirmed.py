# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for when the check-in may say that a save happened, and when it may say that
nothing changed. Every press is a form post built from the fields a page drew, a look-up
and a stop carry the whole form as the page's script sends them, and the tables are read
before and after: which receipt is named, or none, what was written, and that the sentence
shown is true."""

import itertools
import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in_saves import CheckInSaves, new_key
from blossom.stores.project_state import Assignment
from tests.support import (
    HERS,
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
JSON = {"Accept": "application/json"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
SATURDAY = date(2026, 12, 19)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
TUESDAY_403 = datetime(2026, 12, 15, 21, 3, tzinfo=UTC)
SATURDAY_403 = datetime(2026, 12, 19, 21, 3, tzinfo=UTC)
HOME = "/student/check-in"
PAGE_ACTION = f"{HOME}/page"
SAVE = f"{HOME}/save"
ALL_GOOD = f"{HOME}/all-good"
LOOK_UP = f"{HOME}/outcome"
STOP = f"{HOME}/stop-save"
RESULT = f"{HOME}/result"
KEEPS = "/sign-in/check-in"
TABLES = (
    "check_in_days",
    "check_in_records",
    "check_in_saves",
    "check_in_saved_rows",
    "student_reports",
    "hand_in_events",
)
"""Every table a press of the check-in may write."""
CHANGED = "Your list just changed"
STOPPED_SAID = "Stopped. Nothing changed. Your answers are still here."
STOPPED_ALONE = "Stopped. Nothing changed."
DID_NOT_SAVE = "That didn't save. Nothing was changed."
NOTHING_CHANGED = (STOPPED_ALONE, DID_NOT_SAVE)
"""The three sentences that say nothing changed; the first is inside the longer one."""
ASK_FOR_THE_PAGE = {"outcome": "page"}
"""What a look-up or a stop answers when the form must be sent plainly for its page."""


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


HISTORY = work("timeline", "Bronze age timeline", "History", date(2026, 12, 16))
SPELLING = work("spelling", "Spelling list", "English", date(2026, 12, 18))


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


def forms_of(page: Response | str) -> list[Sheet]:
    """Every form of a page."""
    reader = _Forms()
    reader.feed(page if isinstance(page, str) else page.text)
    return list(reader.forms.values())


def sheet(page: Response | str, button: str) -> Sheet:
    """The form of a page that holds the button read as ``button``."""
    found = [one for one in forms_of(page) if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in forms_of(page)])
    return found[0]


@dataclass(frozen=True)
class Attempt:
    """One press as it is sent: the address it goes to and everything the form sends."""

    address: str
    data: dict[str, str]

    @property
    def key(self) -> str:
        """The save key the press carries."""
        return self.data["key"]

    @property
    def sitting(self) -> str:
        """The sitting the press carries."""
        return self.data["sitting"]


def attempt(form: Sheet, button: str, **answers: str) -> Attempt:
    """A press of a form's button with these inputs given, each one a control the page
    drew: a box ticked with ``1`` or a turn-in answer chosen. A next step is typed into a
    field the card shows once it is offered, so ``s`` and ``x`` fields are taken as given."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one, said in answers.items():
        named = one.replace("_", ".")
        assert named in form.names or named[0] in "sx", (named, sorted(form.names))
        data[named] = said
    if name:
        data[name] = value
    return Attempt(formaction or form.action, data)


def send(client: TestClient, pressed: Attempt) -> Response:
    """Send a press as a browser with scripts off does."""
    return client.post(pressed.address, data=pressed.data, headers=PAGE)


def look_up(client: TestClient, pressed: Attempt) -> Response:
    """Ask what came of an attempt as the page's script does: the whole form, to the
    address that only reads."""
    return client.post(LOOK_UP, data=pressed.data, headers=JSON)


def stop(client: TestClient, pressed: Attempt) -> Response:
    """Stop an attempt as the page's script does: with the whole form."""
    return client.post(STOP, data=pressed.data, headers=JSON)


def plainly(client: TestClient, pressed: Attempt, go: str = "update") -> Response:
    """Send an attempt's form to the address that only draws, as the script does when it
    is told to ask for the page."""
    return client.post(PAGE_ACTION, data=pressed.data | {"go": go}, headers=PAGE)


def device(app: object, *, running: bool = True) -> TestClient:
    """One more device on a trial copy, with her signed in when the copy is running."""
    client = TestClient(
        app,  # type: ignore[arg-type]
        base_url=SECURE_ORIGIN,
        follow_redirects=False,
        headers={"Origin": SECURE_ORIGIN},
    )
    if running:
        signed_in(client, HERS)
    return client


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy at 4:03 PM of the Monday with her signed in and two made-up
    assignments with no update, History and Spelling."""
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
    with device(create_app(settings), running=False) as client:
        signed_in(client, HERS)
        store_of(client).upsert_assignments([HISTORY, SPELLING])
        with_real_clock(client, SetClock(MONDAY, AT_403))
        yield client


def at_time(client: TestClient, day: date, moment: datetime) -> None:
    """Move both of a running copy's clocks: the household day and the time."""
    with_clock(client, SetClock(day, moment))
    with_real_clock(client, SetClock(day, moment))


def saves(client: TestClient) -> CheckInSaves:
    """The check-in's saves of a running trial copy."""
    return CheckInSaves(store_of(client))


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


def keys_kept(client: TestClient) -> dict[str, str]:
    """Each key the saves table holds, with its state."""
    return {str(row[0]): str(row[1]) for row in tables(client)["check_in_saves"]}


def reports(client: TestClient, item: Assignment) -> list[str | None]:
    """Every work report on record for an assignment, oldest first, as its status."""
    return [one.status for one in store_of(client).student_reports(item.assignment_id)]


def hand_ins(client: TestClient, item: Assignment) -> list[str | None]:
    """Every hand-in event on record for an assignment, oldest first, as its state."""
    name = item.assignment_id
    return [one.state for one in store_of(client).hand_in_chains([name]).get(name, [])]


def work_elsewhere(client: TestClient, item: Assignment, status: str) -> None:
    """A work report made outside the check-in, after whatever stands."""
    records = store_of(client)
    chain = records.student_reports(item.assignment_id)
    clock = state_of(client)
    records.report_status(
        item.assignment_id,
        status,  # type: ignore[arg-type]
        None,
        expected_head=chain[-1].report_id if chain else None,
        now=clock.real_clock.now(),
        today=clock.clock.today(),
    )


def turn_in_elsewhere(client: TestClient, item: Assignment, state: str) -> None:
    """A hand-in report made outside the check-in, after whatever stands."""
    name = item.assignment_id
    records = store_of(client)
    chain = records.hand_in_chains([name]).get(name, [])
    clock = state_of(client)
    records.record_hand_in(
        name,
        state,  # type: ignore[arg-type]
        None,
        None,
        expected_head=chain[-1].event_id if chain else None,
        now=clock.real_clock.now(),
        today=clock.clock.today(),
    )


def opening(client: TestClient) -> Sheet:
    """The opening question's form."""
    return sheet(client.get(HOME, headers=PAGE), "Make changes")


def update_from(client: TestClient, first: Sheet, *items: Assignment) -> Sheet:
    """The update page for these assignments, reached from an opening form as she does:
    Make changes, a pick for each, Next."""
    picker = sheet(send(client, attempt(first, "Make changes")), "Next")
    picks = {f"p_{picker.at(item)}": "1" for item in items}
    drawn = send(client, attempt(picker, "Next", **picks))
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def update_page(client: TestClient, *items: Assignment) -> Sheet:
    """The update page for these assignments, in a sitting of its own."""
    return update_from(client, opening(client), *items)


def two_tabs(client: TestClient, *items: Assignment) -> tuple[Sheet, Sheet]:
    """Two update pages of one sitting, each with a key of its own: the page, and the page
    a Save of it with nothing said drew."""
    first = update_page(client, *items)
    refused = send(client, attempt(first, "Save"))
    assert refused.status_code == 422, refused.text
    second = sheet(refused, "Save")
    assert second.sent["sitting"] == first.sent["sitting"]
    assert second.sent["key"] != first.sent["key"]
    return first, second


def card(client: TestClient, item: Assignment) -> Sheet:
    """The card of one assignment, opened by its address."""
    drawn = client.get(f"{HOME}/homework/{item.assignment_id}", headers=PAGE)
    assert drawn.status_code == 200, drawn.text
    return sheet(drawn, "Save")


def done(form: Sheet, item: Assignment, **more: str) -> dict[str, str]:
    """The inputs of one card that say the work is finished, with any others given by
    their letter."""
    at = form.at(item)
    return {f"f_{at}": "1"} | {f"{letter}_{at}": said for letter, said in more.items()}


def named(answer: Response) -> tuple[str, str | None] | None:
    """The receipt an answer names and the attempt it names beside it: from a 303 to a
    result, or from a look-up's or a stop's ``saved``. ``None`` for any other answer."""
    if answer.status_code == 303:
        where = answer.headers["location"]
    elif answer.headers["content-type"].startswith("application/json"):
        where = answer.json().get("result", "")
    else:
        return None
    if not where.startswith(f"{RESULT}?"):
        return None
    key = re.search(r"[?&]key=([^&]+)", where)
    beside = re.search(r"[?&]attempt=([^&]+)", where)
    assert key is not None, where
    return key[1], None if beside is None else beside[1]


def receipt_named(answer: Response, pressed: Attempt, key: str) -> None:
    """An answer names the receipt of ``key`` and, beside it, the attempt that asked."""
    assert named(answer) == (key, None if key == pressed.key else pressed.key), (
        answer.status_code,
        answer.text[:300],
    )


def says_nothing_changed(answer: Response) -> bool:
    """Whether an answer says one of the three sentences, or hands a script a new key for
    a stopped one, which the script shows as one of them."""
    if answer.headers.get("content-type", "").startswith("application/json"):
        return bool(answer.json().get("outcome") == "stopped")
    return any(sentence in words(answer.text) for sentence in NOTHING_CHANGED)


def title_said(client: TestClient, key: str) -> str:
    """The title of a result and the time under it."""
    page = client.get(f"{RESULT}?key={key}", headers=PAGE).text
    return words(page[page.index('<div class="result">') :].partition("</div>")[0])


# ---------------------------------------------------------------------- the same attempt


def test_the_same_form_sent_twice_or_asked_after_is_answered_its_one_receipt(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY, m="turned_in"))
    first = send(hers, pressed)
    receipt_named(first, pressed, pressed.key)
    assert first.headers["location"] == f"{RESULT}?key={pressed.key}"
    before = tables(hers)
    receipt_named(send(hers, pressed), pressed, pressed.key)
    asked = look_up(hers, pressed)
    assert asked.json() == {"outcome": "saved", "result": f"{RESULT}?key={pressed.key}"}
    assert stop(hers, pressed).json() == asked.json()
    assert plainly(hers, pressed).headers["location"] == f"{RESULT}?key={pressed.key}"
    assert tables(hers) == before
    assert keys_kept(hers) == {pressed.key: "saved"}
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], ["turned_in"])


def test_a_copied_tab_with_the_same_key_and_the_same_answers_gets_the_receipt(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY, SPELLING)
    answers = done(form, HISTORY) | done(form, SPELLING, q="needs_hand_in")
    one = attempt(form, "Save", **answers)
    other = attempt(form, "Save", **dict(reversed(answers.items())))
    receipt_named(send(hers, one), one, one.key)
    before = tables(hers)
    receipt_named(send(hers, other), other, one.key)
    assert tables(hers) == before


# -------------------------------------------- a saved key with other answers, in any order

OTHER_ANSWERS: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    "another status": ({"m": "turned_in"}, {"m": "not_required"}),
    "one answer more": ({}, {"m": "turned_in"}),
    "another next step": (
        {"q": "needs_hand_in", "x": "1", "s": "Ask at the office"},
        {"q": "needs_hand_in", "x": "1", "s": "Bring the folder"},
    ),
    "another homework": ({}, {}),
}
"""What two copies of one page say of History beyond that it is finished. The last pair
says one more thing each, of Spelling: one that it is finished, one that it is turned in."""


@pytest.mark.parametrize(
    ("which", "first"),
    [
        ("another status", 0),
        ("another status", 1),
        ("one answer more", 0),
        ("another next step", 0),
        ("another next step", 1),
        ("another homework", 0),
        ("another homework", 1),
    ],
)
def test_a_copied_tab_with_the_same_key_and_other_answers_never_gets_that_receipt(
    hers: TestClient, which: str, first: int
) -> None:
    form = update_page(hers, HISTORY, SPELLING)
    spelling = (
        ({f"f_{form.at(SPELLING)}": "1"}, {f"m_{form.at(SPELLING)}": "turned_in"})
        if which == "another homework"
        else (done(form, SPELLING), done(form, SPELLING))
    )
    both = [
        attempt(form, "Save", **done(form, HISTORY, **said), **other)
        for said, other in zip(OTHER_ANSWERS[which], spelling, strict=True)
    ]
    assert both[0].key == both[1].key
    winner, late = both[first], both[1 - first]
    receipt_named(send(hers, winner), winner, winner.key)
    before = tables(hers)
    for answer in (send(hers, late), plainly(hers, late)):
        assert named(answer) is None, which
        assert answer.status_code == 409, which
        assert CHANGED in words(answer.text), which
        assert not says_nothing_changed(answer), which
        kept = sheet(answer, "Look at the list again")
        assert kept.sent["key"] not in (late.key, "")
        assert kept.sent["sitting"] == late.sitting
    assert look_up(hers, late).json() == ASK_FOR_THE_PAGE
    assert stop(hers, late).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before
    assert keys_kept(hers) == {winner.key: "saved"}


def test_her_page_after_a_copied_tab_saved_shows_her_answer_beside_what_blossom_has(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY)
    one = attempt(form, "Save", **done(form, HISTORY))
    other = attempt(form, "Save", **done(form, HISTORY, m="turned_in"))
    receipt_named(send(hers, one), one, one.key)
    before = tables(hers)
    again = send(hers, other)
    assert again.status_code == 409
    said = words(again.text)
    assert "Blossom now has: Done" in said
    assert "Your answer: Done, Turned in" in said
    mine = f"Keep mine: {HISTORY.title}"
    kept = send(hers, attempt(sheet(again, mine), mine))
    assert tables(hers) == before
    final = sheet(kept, "Save")
    saved = send(hers, attempt(final, "Save"))
    assert named(saved) == (final.sent["key"], None)
    assert (reports(hers, HISTORY), hand_ins(hers, HISTORY)) == (["done"], ["turned_in"])


# ----------------------------------------------- an earlier save of the same interaction


def test_a_save_under_a_new_key_is_answered_the_sittings_save_that_holds_all_of_it(
    hers: TestClient,
) -> None:
    first, second = two_tabs(hers, HISTORY)
    one = attempt(first, "Save", **done(first, HISTORY, m="turned_in"))
    late = attempt(second, "Save", **done(second, HISTORY, m="turned_in"))
    receipt_named(send(hers, one), one, one.key)
    before = tables(hers)
    answer = send(hers, late)
    receipt_named(answer, late, one.key)
    assert answer.headers["location"] == f"{RESULT}?attempt={late.key}&key={one.key}"
    assert look_up(hers, late).json() == {
        "outcome": "saved",
        "result": f"{RESULT}?attempt={late.key}&key={one.key}",
    }
    receipt_named(plainly(hers, late), late, one.key)
    assert tables(hers) == before
    assert hers.get(answer.headers["location"], headers=PAGE).status_code == 200


def differs(client: TestClient, how: str, first: Sheet, second: Sheet) -> tuple[Attempt, Attempt]:
    """The saved attempt and a later one of the same sitting that it does not hold, or
    that does not stand: one answer more, one different, one changed elsewhere since, or
    one taken back."""
    said = {"more": {"m": "turned_in"}, "different": {"m": "not_required"}}.get(how, {})
    one = attempt(first, "Save", **done(first, HISTORY, **({"m": "turned_in"} if said else {})))
    if how == "more":
        one = attempt(first, "Save", **done(first, HISTORY))
    late = attempt(second, "Save", **done(second, HISTORY, **said))
    receipt_named(send(client, one), one, one.key)
    clock = state_of(client)
    if how == "changed elsewhere":
        work_elsewhere(client, HISTORY, "not_yet")
    elif how == "taken back":
        saves(client).undo(
            one.key, HISTORY.assignment_id, now=clock.real_clock.now(), today=clock.clock.today()
        )
    return one, late


@pytest.mark.parametrize("how", ["more", "different", "changed elsewhere", "taken back"])
def test_a_save_the_sittings_save_does_not_hold_or_that_does_not_stand_gets_no_receipt(
    hers: TestClient, how: str
) -> None:
    one, late = differs(hers, how, *two_tabs(hers, HISTORY))
    before = tables(hers)
    for answer in (send(hers, late), plainly(hers, late)):
        assert named(answer) is None, how
        assert answer.status_code == 409, how
        assert CHANGED in words(answer.text), how
        assert not says_nothing_changed(answer), how
    assert look_up(hers, late).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before
    assert late.key not in keys_kept(hers)
    assert keys_kept(hers)[one.key] == "saved"


@pytest.mark.parametrize("same", [True, False])
def test_a_slow_save_that_lands_after_a_newer_one_writes_nothing(
    hers: TestClient, same: bool
) -> None:
    first, second = two_tabs(hers, HISTORY)
    slow = attempt(first, "Save", **done(first, HISTORY, m="turned_in" if same else "unknown"))
    newer = attempt(second, "Save", **done(second, HISTORY, m="turned_in"))
    receipt_named(send(hers, newer), newer, newer.key)
    before = tables(hers)
    answer = send(hers, slow)
    if same:
        receipt_named(answer, slow, newer.key)
    else:
        assert (named(answer), answer.status_code) == (None, 409)
        assert "Your answer: Done, Not sure" in words(answer.text)
    assert tables(hers) == before
    assert hand_ins(hers, HISTORY) == ["turned_in"]


# ------------------------------------------------------ an ended sign-in and a slow save


def after_the_sign_in(client: TestClient, pressed: Attempt) -> Sheet:
    """The page she is back on when a stop met an ended sign-in: the gate answers the
    stop, the script sends the form plainly, the sign-in page keeps the fields, and her
    passphrase draws the page they came from. Nothing is stopped or written by it."""
    before = tables(client)
    client.cookies.clear()
    assert stop(client, pressed).status_code == 401
    gate = plainly(client, pressed)
    assert gate.status_code == 401
    asks = next(one for one in forms_of(gate) if "passphrase" in one.names)
    assert asks.action == KEEPS
    back = client.post(KEEPS, data=asks.sent | {"passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    assert tables(client) == before
    return sheet(back, "Save")


@pytest.mark.parametrize("then", ["save", "stop", "look up", "page"])
def test_a_slow_save_that_lands_after_she_signed_in_again_is_answered_its_receipt(
    hers: TestClient, then: str
) -> None:
    form = update_page(hers, HISTORY)
    slow = attempt(form, "Save", **done(form, HISTORY))
    again = after_the_sign_in(hers, slow)
    assert (again.sent["sitting"], again.sent[f"f.{again.at(HISTORY)}"]) == (slow.sitting, "1")
    receipt_named(send(hers, slow), slow, slow.key)
    late = attempt(again, "Save")
    before = tables(hers)
    answers: dict[str, tuple[Callable[[TestClient, Attempt], Response], ...]] = {
        "save": (send,),
        "stop": (stop, send, look_up),
        "look up": (look_up,),
        "page": (plainly,),
    }
    for ask in answers[then]:
        answer = ask(hers, late)
        receipt_named(answer, late, slow.key)
        assert not says_nothing_changed(answer)
        if then != "stop":
            assert tables(hers) == before
    stopped = {late.key: "stopped"} if then == "stop" else {}
    assert keys_kept(hers) == {slow.key: "saved"} | stopped
    assert reports(hers, HISTORY) == ["done"]


def test_an_answer_changed_after_the_sign_in_is_shown_beside_what_the_slow_save_left(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY)
    slow = attempt(form, "Save", **done(form, HISTORY))
    again = after_the_sign_in(hers, slow)
    receipt_named(send(hers, slow), slow, slow.key)
    late = attempt(again, "Save", **{f"m_{again.at(HISTORY)}": "turned_in"})
    before = tables(hers)
    assert look_up(hers, late).json() == ASK_FOR_THE_PAGE
    assert stop(hers, late).json() == ASK_FOR_THE_PAGE
    for answer in (send(hers, late), plainly(hers, late)):
        assert (named(answer), answer.status_code) == (None, 409)
        said = words(answer.text)
        assert "Blossom now has: Done" in said
        assert "Your answer: Done, Turned in" in said
        assert not says_nothing_changed(answer)
    assert {name: rows for name, rows in tables(hers).items() if name != "check_in_saves"} == {
        name: rows for name, rows in before.items() if name != "check_in_saves"
    }
    assert keys_kept(hers) == {slow.key: "saved", late.key: "stopped"}


# ---------------------------------------------------------------------- Stop that save


def test_a_stop_that_wins_with_nothing_else_saved_says_nothing_changed(hers: TestClient) -> None:
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    assert look_up(hers, pressed).json() == {"outcome": "not_known"}
    before = tables(hers)
    stopped = stop(hers, pressed).json()
    assert stopped["outcome"] == "stopped"
    assert stopped["key"] not in (pressed.key, "")
    asked = look_up(hers, pressed).json()
    assert asked["outcome"] == "stopped"
    assert asked["key"] not in (pressed.key, stopped["key"], "")
    late = send(hers, pressed)
    assert late.status_code == 409
    assert STOPPED_SAID in words(late.text)
    after = tables(hers)
    assert [row[:2] for row in after.pop("check_in_saves")] == [(pressed.key, "stopped")]
    assert before.pop("check_in_saves") == []
    assert after == before
    fresh = Attempt(pressed.address, pressed.data | {"key": stopped["key"]})
    receipt_named(send(hers, fresh), fresh, fresh.key)
    assert reports(hers, HISTORY) == ["done"]


def test_a_stopped_all_good_says_so_only_while_nothing_was_saved(hers: TestClient) -> None:
    first = opening(hers)
    good = attempt(first, "All good!")
    assert stop(hers, good).json()["outcome"] == "stopped"
    late = send(hers, good)
    assert late.status_code == 409
    assert STOPPED_ALONE in words(late.text)
    assert tables(hers)["check_in_records"] == []
    other = device(hers.app)
    form = update_page(other, HISTORY)
    elsewhere = attempt(form, "Save", **done(form, HISTORY))
    receipt_named(send(other, elsewhere), elsewhere, elsewhere.key)
    before = tables(hers)
    for answer in (send(hers, good), plainly(hers, good, "open")):
        assert named(answer) is None
        assert not says_nothing_changed(answer)
        assert CHANGED in words(answer.text)
    assert look_up(hers, good).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before


@pytest.mark.parametrize("scripts", [True, False])
def test_a_stop_after_another_save_of_the_sitting_that_holds_her_answers_shows_that_receipt(
    hers: TestClient, scripts: bool
) -> None:
    first, second = two_tabs(hers, HISTORY)
    landed = attempt(second, "Save", **done(second, HISTORY))
    pressed = attempt(first, "Save", **done(first, HISTORY))
    receipt_named(send(hers, landed), landed, landed.key)
    if scripts:
        answer = stop(hers, pressed)
        receipt_named(answer, pressed, landed.key)
    else:
        plain = hers.post(STOP, data={"key": pressed.key, "sitting": pressed.sitting}, headers=PAGE)
        assert plain.status_code == 303
        answer = hers.get(plain.headers["location"], headers=PAGE)
        assert named(answer) == (landed.key, None)
    assert not says_nothing_changed(answer)
    assert keys_kept(hers) == {landed.key: "saved", pressed.key: "stopped"}
    assert reports(hers, HISTORY) == ["done"]


def test_a_stop_after_another_save_of_the_sitting_that_holds_some_of_her_answers_asks_for_her_page(
    hers: TestClient,
) -> None:
    first, second = two_tabs(hers, HISTORY)
    landed = attempt(second, "Save", **done(second, HISTORY))
    pressed = attempt(first, "Save", **done(first, HISTORY, m="turned_in"))
    receipt_named(send(hers, landed), landed, landed.key)
    assert stop(hers, pressed).json() == ASK_FOR_THE_PAGE
    before = tables(hers)
    answer = plainly(hers, pressed)
    assert (named(answer), answer.status_code) == (None, 409)
    said = words(answer.text)
    assert "Blossom now has: Done" in said
    assert "Your answer: Done, Turned in" in said
    assert not says_nothing_changed(answer)
    assert not says_nothing_changed(send(hers, pressed))
    assert tables(hers) == before
    assert hand_ins(hers, HISTORY) == []


def test_with_scripts_off_a_stop_with_no_save_in_its_sitting_says_stopped_and_one_reads_only(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    asked = f"{LOOK_UP}?key={pressed.key}&sitting={pressed.sitting}"
    before = tables(hers)
    checking = hers.get(asked, headers=PAGE)
    assert "Still checking" in words(checking.text)
    assert not says_nothing_changed(checking)
    assert tables(hers) == before
    held = next(one for one in forms_of(checking) if one.action == STOP)
    assert held.sent == {"key": pressed.key, "sitting": pressed.sitting}
    plain = hers.post(STOP, data=held.sent, headers=PAGE)
    assert (plain.status_code, plain.headers["location"]) == (303, asked)
    assert STOPPED_ALONE in words(hers.get(asked, headers=PAGE).text)
    assert keys_kept(hers) == {pressed.key: "stopped"}


# --------------------------------------------------------- two devices and two tabs


@pytest.mark.parametrize("first", [0, 1])
def test_two_devices_with_the_same_answers_save_once_and_the_other_is_told_the_list_changed(
    hers: TestClient, first: int
) -> None:
    other = device(hers.app)
    clients = (hers, other)
    forms = [update_page(client, HISTORY) for client in clients]
    presses = [attempt(form, "Save", **done(form, HISTORY)) for form in forms]
    receipt_named(send(clients[first], presses[first]), presses[first], presses[first].key)
    before = tables(hers)
    late, client = presses[1 - first], clients[1 - first]
    for answer in (send(client, late), plainly(client, late)):
        assert (named(answer), answer.status_code) == (None, 409)
        assert CHANGED in words(answer.text)
        assert not says_nothing_changed(answer)
    assert look_up(client, late).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before
    assert keys_kept(hers) == {presses[first].key: "saved"}
    assert reports(hers, HISTORY) == ["done"]


@pytest.mark.parametrize("first", [0, 1])
def test_two_tabs_of_one_sitting_with_different_answers_save_once_and_the_other_is_compared(
    hers: TestClient, first: int
) -> None:
    tabs = two_tabs(hers, HISTORY)
    said = ("turned_in", "not_required")
    presses = [
        attempt(tab, "Save", **done(tab, HISTORY, m=state))
        for tab, state in zip(tabs, said, strict=True)
    ]
    receipt_named(send(hers, presses[first]), presses[first], presses[first].key)
    before = tables(hers)
    late = presses[1 - first]
    answer = send(hers, late)
    assert (named(answer), answer.status_code) == (None, 409)
    assert "Your answer: Done, " in words(answer.text)
    assert look_up(hers, late).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before
    assert hand_ins(hers, HISTORY) == [said[first]]


# -------------------------------- another day, and a device that agrees and changes back


def test_all_good_on_an_earlier_days_page_checks_nobody_in_and_its_own_press_shows_its_day(
    hers: TestClient,
) -> None:
    first = opening(hers)
    form = update_from(hers, first, HISTORY)
    saved = attempt(form, "Save", **done(form, HISTORY))
    receipt_named(send(hers, saved), saved, saved.key)
    left = attempt(first, "All good!")
    at_time(hers, TUESDAY, TUESDAY_403)
    before = tables(hers)
    answer = send(hers, left)
    assert (named(answer), answer.status_code) == (None, 409)
    assert "That page was for Monday. Today is Tuesday." in words(answer.text)
    assert look_up(hers, left).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before


def test_an_all_good_accepted_on_monday_and_sent_again_on_tuesday_shows_mondays_receipt(
    hers: TestClient,
) -> None:
    good = attempt(opening(hers), "All good!")
    receipt_named(send(hers, good), good, good.key)
    at_time(hers, TUESDAY, TUESDAY_403)
    before = tables(hers)
    receipt_named(send(hers, good), good, good.key)
    assert look_up(hers, good).json()["outcome"] == "saved"
    assert title_said(hers, good.key) == "Monday's check-in saved Monday, December 14, 4:03 PM"
    assert tables(hers) == before


@pytest.mark.parametrize("part", ["work", "turn-in"])
def test_another_devices_agreeing_save_is_never_her_receipt_and_her_answer_is_asked_again(
    hers: TestClient, part: str
) -> None:
    form = update_page(hers, HISTORY)
    mine = attempt(form, "Save", **done(form, HISTORY, m="turned_in"))
    elsewhere = work_elsewhere if part == "work" else turn_in_elsewhere
    agrees, differs_again = ("done", "not_yet") if part == "work" else ("turned_in", "not_required")
    for moved_to in (agrees, differs_again, agrees):
        elsewhere(hers, HISTORY, moved_to)
        before = tables(hers)
        for answer in (send(hers, mine), plainly(hers, mine)):
            assert (named(answer), answer.status_code) == (None, 409)
            assert "Your answer: Done, Turned in" in words(answer.text)
            assert not says_nothing_changed(answer)
        assert look_up(hers, mine).json() == ASK_FOR_THE_PAGE
        assert tables(hers) == before
    assert keys_kept(hers) == {}


@pytest.mark.parametrize(("day", "moment"), [(TUESDAY, TUESDAY_403), (SATURDAY, SATURDAY_403)])
@pytest.mark.parametrize("stopped", [False, True])
def test_a_stopped_or_unsent_correction_of_another_day_is_never_told_nothing_changed(
    hers: TestClient, day: date, moment: datetime, stopped: bool
) -> None:
    form = card(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    if stopped:
        assert stop(hers, pressed).json()["outcome"] == "stopped"
    at_time(hers, day, moment)
    before = tables(hers)
    answer = send(hers, pressed)
    assert (named(answer), answer.status_code) == (None, 409)
    assert not says_nothing_changed(answer)
    drawn = sheet(answer, "Save")
    assert (drawn.sent["day"], drawn.sent["from"]) == (day.isoformat(), "card")
    assert drawn.sent[f"f.{drawn.at(HISTORY)}"] == "1"
    assert look_up(hers, pressed).json() == ASK_FOR_THE_PAGE
    assert tables(hers) == before
    receipt_named(send(hers, attempt(drawn, "Save")), attempt(drawn, "Save"), drawn.sent["key"])
    assert tables(hers)["check_in_records"] == []


# -------------------------------------------------------------------- a slow All good!


@pytest.mark.parametrize("ask", ["stop", "save", "look up"])
def test_a_slow_all_good_after_a_copied_tab_checked_her_in_is_answered_that_check_in(
    hers: TestClient, ask: str
) -> None:
    first = opening(hers)
    good = attempt(first, "All good!")
    form = update_from(hers, first, HISTORY)
    saved = attempt(form, "Save", **done(form, HISTORY))
    receipt_named(send(hers, saved), saved, saved.key)
    before = tables(hers)
    answer = {"stop": stop, "save": send, "look up": look_up}[ask](hers, good)
    receipt_named(answer, good, saved.key)
    assert not says_nothing_changed(answer)
    stopped = {good.key: "stopped"} if ask == "stop" else {}
    assert keys_kept(hers) == {saved.key: "saved"} | stopped
    assert tables(hers)["check_in_records"] == before["check_in_records"]


def test_all_good_is_never_answered_a_correction_or_another_sittings_check_in(
    hers: TestClient,
) -> None:
    first = opening(hers)
    good = attempt(first, "All good!")
    other = device(hers.app)
    form = update_page(other, HISTORY)
    elsewhere = attempt(form, "Save", **done(form, HISTORY))
    receipt_named(send(other, elsewhere), elsewhere, elsewhere.key)
    mine = card(hers, SPELLING)
    fixed = attempt(mine, "Save", **done(mine, SPELLING))
    fixed.data["sitting"] = good.sitting
    receipt_named(send(hers, fixed), fixed, fixed.key)
    before = tables(hers)
    for answer in (send(hers, good), look_up(hers, good), stop(hers, good)):
        assert named(answer) is None
        assert not says_nothing_changed(answer)
    after = tables(hers)
    assert after.pop("check_in_saves")[:-1] == before.pop("check_in_saves")
    assert after == before


# --------------------------------------------- what a look-up and a stop are, and are not


def test_a_look_up_only_reads_and_a_form_that_cannot_be_read_is_a_plain_error(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    before = tables(hers)
    assert look_up(hers, pressed).json() == {"outcome": "not_known"}
    for broken in (
        {"key": pressed.key},
        pressed.data | {"rows": "[["},
        pressed.data | {"go": "picker"},
        pressed.data | {"key": "not a key"},
    ):
        for ask in (LOOK_UP, STOP):
            answer = hers.post(ask, data=broken, headers=JSON)
            assert answer.status_code == 422, (ask, sorted(broken))
            assert "outcome" not in answer.json()
    assert tables(hers) == before
    for path in (SAVE, ALL_GOOD, PAGE_ACTION):
        refused = hers.post(path, data={"key": pressed.key}, headers=PAGE)
        assert refused.status_code == 422
        assert not says_nothing_changed(refused)
        assert 'class="check-in"' not in refused.text
    assert tables(hers) == before


def test_the_digest_kept_with_a_key_holds_no_answer_text(hers: TestClient) -> None:
    good = attempt(opening(hers), "All good!")
    receipt_named(send(hers, good), good, good.key)
    form = card(hers, HISTORY)
    step = "Ask at the office"
    pressed = attempt(form, "Save", **done(form, HISTORY, q="needs_hand_in", x="1", s=step))
    receipt_named(send(hers, pressed), pressed, pressed.key)
    first, second = (str(kept[5]) for kept in tables(hers)["check_in_saves"])
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert re.fullmatch(r"[0-9a-f]{64}", second)
    assert first != second
    for table in ("check_in_saves", "check_in_saved_rows", "check_in_days", "check_in_records"):
        assert step not in repr(tables(hers)[table])
    name = HISTORY.assignment_id
    assert [one.next_action for one in store_of(hers).hand_in_chains([name])[name]] == [step]


# -------------------------------------------- a saved row that cannot be read, or is gone


def test_a_saved_row_that_cannot_be_read_stays_on_its_receipt_and_is_not_named_twice(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY, SPELLING)
    pressed = attempt(form, "Save", **done(form, HISTORY, m="unknown"), **done(form, SPELLING))
    receipt_named(send(hers, pressed), pressed, pressed.key)
    records = store_of(hers)
    records._connection.execute("UPDATE hand_in_events SET state = 'invalid-state'")
    records._connection.commit()
    for address in (f"{RESULT}?key={pressed.key}", HOME):
        page = hers.get(address, headers=PAGE)
        assert page.status_code == 200
        rows = page.text.split('<li class="check-in-row saved-row">')[1:]
        said = [words(row.partition("</li>")[0]) for row in rows]
        assert len(said) == 2, said
        history = next(row for row in said if row.startswith(HISTORY.title))
        assert history.startswith(f"{HISTORY.title} History \N{MIDDLE DOT} Due ")
        assert history.endswith("Done Not sure")
        assert "Blossom now has" not in history
        assert f"/homework/{HISTORY.assignment_id}" not in page.text
        assert f"/homework/{SPELLING.assignment_id}" in page.text
        assert words(page.text).count(HISTORY.title) == 1
        assert "It is not part of this check-in." not in words(page.text)


def test_a_saved_row_whose_homework_left_the_record_is_left_off_its_receipt(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY, SPELLING)
    pressed = attempt(form, "Save", **done(form, HISTORY), **done(form, SPELLING))
    receipt_named(send(hers, pressed), pressed, pressed.key)
    records = store_of(hers)
    records._connection.execute(
        "DELETE FROM assignments WHERE assignment_id = ?", (HISTORY.assignment_id,)
    )
    records._connection.commit()
    page = hers.get(f"{RESULT}?key={pressed.key}", headers=PAGE)
    assert page.status_code == 200
    assert HISTORY.title not in words(page.text)
    assert SPELLING.title in words(page.text)


# ------------------------------------------------ more of what a Save and a page must hold


def test_a_page_press_under_a_saved_key_goes_to_that_keys_own_result_whatever_moved_since(
    hers: TestClient,
) -> None:
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    receipt_named(send(hers, pressed), pressed, pressed.key)
    later = update_page(hers, SPELLING)
    newer = attempt(later, "Save", **done(later, SPELLING))
    newer.data["sitting"] = pressed.sitting
    receipt_named(send(hers, newer), newer, newer.key)
    work_elsewhere(hers, HISTORY, "not_yet")
    before = tables(hers)
    own = f"{RESULT}?key={pressed.key}"
    assert plainly(hers, pressed).headers["location"] == own
    alone = Attempt(pressed.address, {k: v for k, v in pressed.data.items() if k != "sitting"})
    assert plainly(hers, alone).headers["location"] == own
    hers.cookies.clear()
    asks = next(one for one in forms_of(plainly(hers, pressed)) if "passphrase" in one.names)
    back = hers.post(KEEPS, data=asks.sent | {"passphrase": HERS}, headers=PAGE)
    assert (back.status_code, back.headers["location"]) == (303, own)
    assert tables(hers) == before


def test_a_receipt_keeps_the_turn_in_status_that_stood_when_its_save_wrote_only_the_work(
    hers: TestClient,
) -> None:
    turn_in_elsewhere(hers, HISTORY, "needs_hand_in")
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    receipt_named(send(hers, pressed), pressed, pressed.key)
    (row,) = tables(hers)["check_in_saved_rows"]
    assert (row[3], row[5], row[6]) == (None, "done", "needs_hand_in")
    turn_in_elsewhere(hers, HISTORY, "turned_in")
    page = hers.get(f"{RESULT}?key={pressed.key}", headers=PAGE).text
    said = words(page.split('<li class="check-in-row saved-row">')[1].partition("</li>")[0])
    then, _, stands = said.partition("Blossom now has")
    assert then.startswith(HISTORY.title)
    assert "Done Still to turn in" in then
    assert stands.split() == ["Done", "Turned", "in"]


@pytest.mark.parametrize("go", ["discard", "save", "good", "skip"])
def test_her_passphrase_draws_the_page_a_form_came_from_whatever_press_it_names(
    hers: TestClient, go: str
) -> None:
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **done(form, HISTORY))
    before = tables(hers)
    hers.cookies.clear()
    go = f"skip.{form.at(HISTORY)}" if go == "skip" else go
    back = hers.post(KEEPS, data=pressed.data | {"go": go, "passphrase": HERS}, headers=PAGE)
    assert back.status_code == 200, back.text
    drawn = sheet(back, "Save")
    assert drawn.sent[f"f.{drawn.at(HISTORY)}"] == "1"
    assert drawn.sent["sitting"] == pressed.sitting
    assert tables(hers) == before


def test_leaving_with_a_draft_that_is_set_aside_asks_first(hers: TestClient) -> None:
    form = update_page(hers, HISTORY)
    skip = f"Skip: {HISTORY.title}"
    aside = send(hers, attempt(form, skip, **done(form, HISTORY)))
    assert "You have changes that are not saved." in words(aside.text)
    held = sheet(aside, "Resume changes")
    assert not [name for name in held.sent if name.startswith("p.")]
    asked = send(hers, attempt(held, "< Back"))
    assert asked.status_code == 200
    assert "Leave without saving?" in words(asked.text)


def test_a_more_answer_left_as_saved_asks_nothing_when_the_turn_in_status_moves(
    hers: TestClient,
) -> None:
    turn_in_elsewhere(hers, HISTORY, "needs_hand_in")
    form = update_page(hers, HISTORY)
    pressed = attempt(form, "Save", **{f"m_{form.at(HISTORY)}": "needs_hand_in"})
    turn_in_elsewhere(hers, HISTORY, "turned_in")
    before = tables(hers)
    for answer in (send(hers, pressed), plainly(hers, pressed)):
        assert answer.status_code == 409
        said = words(answer.text)
        assert CHANGED in said
        assert "Your answer" not in said
        assert "Keep mine" not in answer.text
    assert tables(hers) == before


@pytest.mark.parametrize("picked", [True, False])
def test_all_good_sent_with_a_draft_writes_nothing_and_draws_the_question_again(
    hers: TestClient, picked: bool
) -> None:
    form = update_page(hers, HISTORY)
    held = form
    answers = done(form, HISTORY)
    if not picked:
        skip = f"Skip: {HISTORY.title}"
        held = sheet(send(hers, attempt(form, skip, **answers)), "Resume changes")
        answers = {}
    data = attempt(held, "Resume changes" if not picked else "Save", **answers).data
    assert bool([name for name in data if name.startswith("p.")]) is picked
    before = tables(hers)
    answer = hers.post(ALL_GOOD, data=data | {"go": "good"}, headers=PAGE)
    assert answer.status_code == 409
    said = words(answer.text)
    assert "Does this list look right?" in said
    assert "You have changes that are not saved." in said
    assert "All good!" not in said
    assert tables(hers) == before


# ------------------------------------------------------- every order of up to four requests

ACTIONS = ("A saves", "B saves", "C saves", "A stops", "A looks up", "All good!", "Undo")
"""What one generated order is made of. A and B are two tabs of one sitting, A saying
History and Spelling are finished and B that History is finished and turned in; C is
another device saying Spelling is finished; All good! is a third page of the sitting; Undo
takes back History from the newest save that wrote it."""
SAID: dict[str, set[tuple[str, str, str | None]]] = {
    "A saves": {(HISTORY.assignment_id, "done", None), (SPELLING.assignment_id, "done", None)},
    "B saves": {(HISTORY.assignment_id, "done", "turned_in")},
    "C saves": {(SPELLING.assignment_id, "done", None)},
}
"""Each saving form's answers: the homework, the work answer, the turn-in answer."""
SENDS = {"A stops": "A saves", "A looks up": "A saves"}
"""The form a stop and a look-up carry: the attempt they ask about."""


def fresh(pressed: Attempt, sitting: str) -> Attempt:
    """The same press under a new key and the given sitting."""
    return Attempt(pressed.address, pressed.data | {"key": new_key(), "sitting": sitting})


def restore(client: TestClient, kept: dict[str, list[tuple[object, ...]]]) -> None:
    """Put the tables a press may write back as they were read."""
    records = store_of(client)
    for table, rows in kept.items():
        records._connection.execute(f"DELETE FROM {table}")  # noqa: S608
        for row in rows:
            marks = ", ".join("?" * len(row))
            records._connection.execute(f"INSERT INTO {table} VALUES ({marks})", row)  # noqa: S608
    records._connection.commit()


def judged(client: TestClient, action: str, pressed: Attempt, answer: Response) -> None:
    """What must hold after any answer to a form: a receipt it names holds every answer of
    that form and is the form's own or its sitting's, and nothing changed is said only
    while no save of the sitting has landed."""
    rows = tables(client)
    kept = {str(row[0]): row for row in rows["check_in_saves"]}
    receipt = named(answer)
    if receipt is not None:
        key, beside = receipt
        assert kept[key][1] == "saved", action
        assert key == pressed.key or kept[key][6] == pressed.sitting, action
        assert beside in (None, pressed.key), action
        after = {
            str(row[1]): (row[5], row[6])
            for row in rows["check_in_saved_rows"]
            if row[0] == key and (row[4] is None or key == pressed.key)
        }
        for name, said_work, said_turn_in in SAID.get(SENDS.get(action, action), set()):
            assert name in after, action
            assert after[name][0] == said_work, action
            assert said_turn_in in (None, after[name][1]), action
        if action == "All good!":
            assert kept[key][4] in ("save", "all_good"), action
            assert kept[key][2] == MONDAY.isoformat(), action
    if says_nothing_changed(answer):
        landed = [
            key
            for key, row in kept.items()
            if row[1] == "saved" and (key == pressed.key or row[6] == pressed.sitting)
        ]
        assert landed == [], action


def orders() -> list[tuple[str, ...]]:
    """Every order of four of the seven actions; each runs every shorter order on its way."""
    return list(itertools.permutations(ACTIONS, 4))


def test_every_order_of_saves_stops_look_ups_all_good_and_undo_keeps_what_is_said_true(
    hers: TestClient,
) -> None:
    """Two tabs of one sitting and one other device, two homeworks, and every order of
    four of the seven actions, 840 in all, each checked after every answer, so every
    order of one, two and three is checked too. After
    each answer: a named receipt holds every answer of the form that asked, nothing
    changed is said only when no save of that sitting landed, each key is kept once, and
    the record holds no report and no turn-in answer that no form said."""
    other = device(hers.app)
    first = opening(hers)
    tab_a = update_from(hers, first, HISTORY, SPELLING)
    tab_b = update_from(hers, first, HISTORY)
    tab_c = update_page(other, SPELLING)
    drawn = {
        "A saves": attempt(tab_a, "Save", **done(tab_a, HISTORY), **done(tab_a, SPELLING)),
        "B saves": attempt(tab_b, "Save", **done(tab_b, HISTORY, m="turned_in")),
        "C saves": attempt(tab_c, "Save", **done(tab_c, SPELLING)),
        "All good!": attempt(first, "All good!"),
    }
    start = tables(hers)
    clients = {name: other if name == "C saves" else hers for name in ACTIONS}
    for order in orders():
        restore(hers, start)
        sitting = new_key()
        presses = {
            name: fresh(pressed, new_key() if name == "C saves" else sitting)
            for name, pressed in drawn.items()
        }
        for action in order:
            if action == "Undo":
                wrote = [
                    str(row[0])
                    for row in tables(hers)["check_in_saved_rows"]
                    if row[1] == HISTORY.assignment_id and row[4] is None
                ]
                undone = hers.post(
                    f"{HOME}/undo",
                    data={
                        "key": wrote[-1] if wrote else new_key(),
                        "assignment": HISTORY.assignment_id,
                    },
                    headers=PAGE,
                )
                assert undone.status_code == 303, order
                continue
            pressed = presses[SENDS.get(action, action)]
            ask = {"A stops": stop, "A looks up": look_up}.get(action, send)
            answer = ask(clients[action], pressed)
            assert answer.status_code in (200, 303, 409), (order, action, answer.status_code)
            judged(hers, action, pressed, answer)
            rows = tables(hers)
            keys = [row[0] for row in rows["check_in_saves"]]
            assert len(keys) == len(set(keys)), order
            assert set(keys) <= {one.key for one in presses.values()}, order
            assert set(reports(hers, HISTORY)) <= {"done", None}, order
            assert set(reports(hers, SPELLING)) <= {"done", None}, order
            assert set(hand_ins(hers, HISTORY)) <= {"turned_in", None}, order
            assert hand_ins(hers, SPELLING) == [], order
            assert reports(hers, SPELLING).count("done") <= 1, order
            assert len(rows["check_in_records"]) <= 1, order
