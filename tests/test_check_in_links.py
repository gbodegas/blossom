# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that every link and every button of every kind of page the check-in draws leads to
a page of Blossom's own. Each kind of page is drawn once, as she reaches it; every link in
the check-in's part of it is followed, and every button is pressed with the fields its form
would send as drawn. A press made after an earlier one wrote something is answered as a
page that fell behind the record is, which is a page of Blossom's too. The kinds come from
the template's own, so a kind with no case here fails."""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from blossom.app import create_app
from blossom.routes import check_in as routes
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
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
WEDNESDAY = date(2026, 12, 16)
FRIDAY_BEFORE = date(2026, 12, 11)
BEFORE = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)
AT_403 = datetime(2026, 12, 14, 21, 3, tzinfo=UTC)
"""4:03 PM of that Monday in the fixtures' zone."""
TUESDAY_403 = datetime(2026, 12, 15, 21, 3, tzinfo=UTC)
HOME = "/student/check-in"
NEVER = (404, 405, 500)
"""What no link and no button of the check-in may be answered."""
OWN = (200, 409, 422)
"""What a page of the check-in's own is answered with: drawn, behind the record, refused."""
HOPS = 4
"""The most redirects one press or link is followed through."""
DICT_METHODS = (
    "clear",
    "copy",
    "fromkeys",
    "get",
    "items",
    "keys",
    "pop",
    "popitem",
    "setdefault",
    "update",
    "values",
)
"""The names a template reads as a dict's own method before it reads them as a key."""
TEMPLATES = (routes.TEMPLATE, routes.PARTIAL)
"""The templates only the check-in draws."""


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
HISTORY = work("timeline", "Bronze age timeline", "History", WEDNESDAY)
SPELLING = work("spelling", "Spelling list", "English", date(2026, 12, 18))
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))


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


class _Controls(HTMLParser):
    """Reads a page's links and forms the way a browser does: a control belongs to the
    form it names, or to the one it is inside."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: dict[str, Sheet] = {}
        self.links: list[str] = []
        self._inside: str | None = None
        self._count = 0
        self._button: tuple[str, str, str, str | None, str | None] | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = {name: value or "" for name, value in attrs}
        if tag == "a":
            self.links.append(given.get("href", ""))
            return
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


def controls(text: str) -> _Controls:
    """The links and forms of a piece of a page."""
    reader = _Controls()
    reader.feed(text)
    return reader


def sheet(page: Response | str, button: str) -> Sheet:
    """The form of a page that holds the button read as ``button``."""
    forms = controls(page if isinstance(page, str) else page.text).forms.values()
    found = [one for one in forms if button in one.buttons]
    assert len(found) == 1, (button, [list(one.buttons) for one in forms])
    return found[0]


def press(
    client: TestClient,
    form: Sheet,
    button: str,
    *,
    tick: tuple[str, ...] = (),
    choose: dict[str, str] | None = None,
    change: dict[str, str] | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked and these answers chosen, each of which must be a
    control the page drew. ``change`` replaces a field as no page would."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    data.update(choose or {})
    if name:
        data[name] = value
    data.update(change or {})
    return client.post(formaction or form.action, data=data, headers=PAGE)


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy at 4:03 PM of the Monday with her signed in and four made-up
    assignments: Math at Not yet, History and Spelling with no update, Science Done and
    still to turn in."""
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
        records.upsert_assignments([MATH, HISTORY, SPELLING, SCIENCE])
        with_real_clock(client, SetClock(MONDAY, AT_403))
        for item, status in ((MATH, "not_yet"), (SCIENCE, "done")):
            records.report_status(
                item.assignment_id,
                status,  # type: ignore[arg-type]
                None,
                expected_head=None,
                now=BEFORE,
                today=FRIDAY_BEFORE,
            )
        records.record_hand_in(
            SCIENCE.assignment_id,
            "needs_hand_in",
            None,
            None,
            expected_head=None,
            now=BEFORE,
            today=FRIDAY_BEFORE,
        )
        yield client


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


def opening(client: TestClient) -> Response:
    """The check-in's own address."""
    return client.get(HOME, headers=PAGE)


def picker(client: TestClient) -> Response:
    """The picker, reached by Make changes."""
    return press(client, sheet(opening(client), "Make changes"), "Make changes")


def update(client: TestClient, *items: Assignment) -> Response:
    """The update page for these assignments."""
    form = sheet(picker(client), "Next")
    return press(client, form, "Next", tick=tuple(f"p.{form.at(item)}" for item in items))


def saved(client: TestClient, *items: Assignment) -> str:
    """A Save through today's list that says each of these is finished: its result's
    address."""
    form = sheet(update(client, *items), "Save")
    answer = press(client, form, "Save", tick=tuple(f"f.{form.at(item)}" for item in items))
    assert answer.status_code == 303, answer.text
    return answer.headers["location"]


def row_card(client: TestClient, result: str, item: Assignment) -> Response:
    """The card a result's row of one assignment opens."""
    page = client.get(result, headers=PAGE).text
    found = re.search(rf'href="({HOME}/homework/{item.assignment_id}\?saved=[^"&]*)"', page)
    assert found is not None, item.title
    return client.get(unescape(found[1]), headers=PAGE)


def not_saved(client: TestClient) -> Response:
    """The opening question with a draft that is not saved."""
    form = sheet(update(client, MATH), "Save")
    back = press(client, form, "< Back", tick=(f"f.{form.at(MATH)}",))
    return press(client, sheet(back, "Next"), "< Back")


def not_possible(client: TestClient) -> Response:
    """The opening question of a day whose list has no row that can be read."""
    records = store_of(client)
    names = records._connection.execute("SELECT assignment_id FROM assignments").fetchall()
    for (name,) in names:
        if not records.hand_in_chains([name]).get(name):
            records.record_hand_in(
                name,
                "needs_hand_in",
                None,
                None,
                expected_head=None,
                now=BEFORE,
                today=FRIDAY_BEFORE,
            )
    records._connection.execute("UPDATE hand_in_events SET state = 'invalid-state'")
    records._connection.commit()
    return opening(client)


def every_more_open(client: TestClient) -> Response:
    """The update page with every card's More open: a Save of three cards left alone."""
    form = sheet(update(client, MATH, HISTORY, SCIENCE), "Save")
    page = press(client, form, "Save")
    assert page.text.count('<details class="more" open>') == 3
    return page


def card_with_undo(client: TestClient) -> Response:
    """One homework's card, opened from its saved row, with its Undo."""
    page = row_card(client, saved(client, HISTORY), HISTORY)
    assert f'aria-label="Undo: {HISTORY.title}"' in page.text
    return page


def card_changed_after(client: TestClient) -> Response:
    """One homework's card, opened from its saved row after a later report of the same
    part, which leaves that save nothing to undo."""
    result = saved(client, HISTORY)
    name = HISTORY.assignment_id
    records = store_of(client)
    clock = state_of(client)
    records.report_status(
        name,
        "not_yet",
        None,
        expected_head=records.student_reports(name)[-1].report_id,
        now=clock.real_clock.now(),
        today=clock.clock.today(),
    )
    page = row_card(client, result, HISTORY)
    assert routes.CHANGED_AFTER in page.text
    return page


def result_with_options(client: TestClient) -> Response:
    """A result whose row offers its turn-in options."""
    page = client.get(saved(client, HISTORY), headers=PAGE)
    assert "Update status" in page.text
    return page


def sample_rows(client: TestClient) -> list[Assignment]:
    """The sample week's own rows of today's list with no update, as assignments."""
    ours = {item.assignment_id for item in (MATH, HISTORY, SPELLING, SCIENCE)}
    rows = routes.evaluate(state_of(client), MONDAY).check_in.rows
    return [row.assignment for row in rows if row.assignment_id not in ours and row.work is None]


def result_of_many(client: TestClient, query: str = "") -> Response:
    """A result with more saved rows than it first shows, or with all of them shown."""
    result = saved(client, MATH, HISTORY, SPELLING, *sample_rows(client))
    page = client.get(result + query, headers=PAGE)
    assert ("Show all" in page.text) == (not query)
    shown = page.text.count('class="check-in-row saved-row"')
    assert shown > routes.SAVED_SHOWN if query else shown == routes.SAVED_SHOWN
    return page


def todays_result(client: TestClient) -> Response:
    """Today's result, by the check-in's own address."""
    saved(client, HISTORY)
    return opening(client)


def source_of(name: str) -> str:
    """The text of one of the check-in's templates."""
    return (routes.SCRIPT_FILE.parent / name).read_text(encoding="utf-8")


def another_days_result(client: TestClient) -> Response:
    """Monday's result, opened on Tuesday."""
    result = saved(client, HISTORY)
    with_clock(client, SetClock(TUESDAY, TUESDAY_403))
    with_real_clock(client, SetClock(TUESDAY, TUESDAY_403))
    return client.get(result, headers=PAGE)


def changed_with_a_question(client: TestClient) -> Response:
    """The changed page, asking about an answer of hers on a row that moved."""
    form = sheet(update(client, MATH, SCIENCE), "Save")
    turn_in_elsewhere(client, SCIENCE, "turned_in")
    choose = {f"q.{form.at(SCIENCE)}": "not_required"}
    page = press(client, form, "Save", tick=(f"f.{form.at(MATH)}",), choose=choose)
    assert f'aria-label="Keep mine: {SCIENCE.title}"' in page.text
    return page


def leaving(client: TestClient) -> Response:
    """The page that asks before she leaves with a draft."""
    form = sheet(update(client, MATH), "Save")
    back = press(client, form, "< Back", tick=(f"f.{form.at(MATH)}",))
    return press(client, sheet(back, "Next"), "Find homework by week")


def checking(client: TestClient) -> Response:
    """What a browser is shown of a key with nothing kept."""
    return client.get(f"{HOME}/outcome?key={new_key()}", headers=PAGE)


def stopped(client: TestClient) -> Response:
    """What a browser is shown of a stopped key."""
    key = new_key()
    clock = state_of(client)
    CheckInSaves(store_of(client)).stop(key, now=clock.real_clock.now(), today=clock.clock.today())
    return client.get(f"{HOME}/outcome?key={key}", headers=PAGE)


def refused_with_answers(client: TestClient) -> Response:
    """The certain refusal of a form that keeps her answers: a Save under no key."""
    form = sheet(update(client, MATH), "Save")
    return press(client, form, "Save", tick=(f"f.{form.at(MATH)}",), change={"key": "none"})


def refused_alone(client: TestClient) -> Response:
    """The certain refusal that keeps no answers: an All good! under no key, over a list
    that stands as the page showed it."""
    form = sheet(opening(client), "All good!")
    return press(client, form, "All good!", change={"key": "none"})


def earlier_day(client: TestClient) -> Response:
    """Monday's page, pressed on Tuesday."""
    form = sheet(opening(client), "All good!")
    with_clock(client, SetClock(TUESDAY, TUESDAY_403))
    with_real_clock(client, SetClock(TUESDAY, TUESDAY_403))
    return press(client, form, "All good!")


def dropped(client: TestClient) -> Response:
    """The one answer the trial page's switch puts in place of a save's."""
    form = sheet(opening(client), "All good!")
    routes.kept(state_of(client)).drop_next_response()
    return press(client, form, "All good!")


CASES: dict[str, dict[str, Callable[[TestClient], Response]]] = {
    "question": {"plain": opening, "not saved": not_saved, "not possible": not_possible},
    "picker": {"plain": picker},
    "update": {
        "two cards": lambda client: update(client, MATH, SCIENCE),
        "every More open": every_more_open,
        "one homework": lambda client: client.get(
            f"{HOME}/homework/{SPELLING.assignment_id}", headers=PAGE
        ),
        "one homework, add to the turn-in list": lambda client: client.get(
            f"{HOME}/homework/{SCIENCE.assignment_id}?turn_in=add", headers=PAGE
        ),
        "one homework with Undo": card_with_undo,
        "one homework changed after": card_changed_after,
    },
    "result": {
        "with options": result_with_options,
        "more than it shows": result_of_many,
        "all of them": lambda client: result_of_many(client, "&all=1"),
        "another day's": another_days_result,
        "today's, by the check-in's own address": todays_result,
    },
    "changed": {"with a question": changed_with_a_question},
    "leave": {"with a draft": leaving},
    "earlier": {"Monday's page on Tuesday": earlier_day},
    "refused": {"with her answers": refused_with_answers, "alone": refused_alone},
    "checking": {"still checking": checking, "stopped": stopped},
    "dropped": {"the dropped answer": dropped},
}
"""Every kind of page the check-in's template draws, each as she can reach it."""


def own_page(client: TestClient, answer: Response, said: str) -> None:
    """An answer is a page of Blossom's own, or a redirect that leads to one, and never
    the answer to an address or a press that is not there."""
    for _ in range(HOPS):
        assert answer.status_code not in NEVER, (said, answer.status_code)
        if answer.status_code != 303:
            break
        place = answer.headers["location"]
        assert place.startswith("/"), (said, place)
        answer = client.get(place, headers=PAGE)
    assert answer.status_code in OWN, (said, answer.status_code)
    assert answer.headers["content-type"].startswith("text/html"), said
    assert "<title>Blossom" in answer.text, said


def every_control(client: TestClient, text: str, said: str) -> int:
    """Follow every link and press every button of a piece of a page; how many there were."""
    read = controls(text)
    for place in read.links:
        assert place.startswith("/"), (said, place)
        own_page(client, client.get(unescape(place), headers=PAGE), f"{said}: link {place}")
    pressed = 0
    for form in read.forms.values():
        for button, (name, value, formaction) in form.buttons.items():
            to = formaction or form.action
            assert to.startswith("/"), (said, button, to)
            data = {**form.sent, name: value} if name else dict(form.sent)
            own_page(client, client.post(to, data=data, headers=PAGE), f"{said}: {button}")
            pressed += 1
    return len(read.links) + pressed


def test_every_kind_of_page_the_template_draws_has_a_case() -> None:
    kinds = set(re.findall(r'kind == "([a-z]+)"', source_of(routes.TEMPLATE)))
    assert kinds == set(CASES)
    assert len(kinds) >= 10


@pytest.mark.parametrize(
    ("kind", "case"), [(kind, case) for kind, cases in CASES.items() for case in cases]
)
def test_every_link_and_button_of_a_page_leads_to_a_page_of_blossoms(
    hers: TestClient, kind: str, case: str
) -> None:
    page = CASES[kind][case](hers)
    assert page.status_code not in NEVER, page.text
    assert f'data-kind="{kind}"' in page.text
    part = page.text[page.text.index('<div class="check-in"') : page.text.index("<script defer")]
    assert every_control(hers, part, f"{kind}, {case}") >= 1


def test_every_link_of_the_card_on_her_week_leads_to_a_page_of_blossoms(
    hers: TestClient,
) -> None:
    pending = hers.get(f"{HOME}/status").json()["block"]
    assert "Start" in pending
    assert every_control(hers, pending, "her week's card") == 1
    form = sheet(opening(hers), "All good!")
    assert press(hers, form, "All good!").status_code == 303
    checked_in = hers.get(f"{HOME}/status").json()["block"]
    assert "Checked in at" in checked_in
    assert every_control(hers, checked_in, "her week's line") == 1


def test_every_turn_in_answer_is_named_with_its_homework(hers: TestClient) -> None:
    turn_in_elsewhere(hers, SPELLING, "unknown")
    form = sheet(update(hers, MATH, SCIENCE, SPELLING), "Save")
    page = update(hers, MATH, SCIENCE, SPELLING).text
    titles = {form.at(item): item.title for item in (MATH, SCIENCE, SPELLING)}
    said = {"turned_in": "Yes", "needs_hand_in": "Not yet", "not_required": "No need"}
    said["unknown"] = "Not sure"
    radios = re.findall(
        r'<input type="radio" name="[qm]\.(\d+)" value="([a-z_]+)"[^>]*>(.*?)</label>', page
    )
    assert len(radios) >= 3 * (3 + 4)
    for at, state, rest in radios:
        named = f'<span>{said[state]}</span><span class="visually-hidden"> {titles[int(at)]}</span>'
        assert rest.startswith(named), (at, state, rest)


def test_no_template_of_the_check_in_reads_a_key_named_as_a_dict_method() -> None:
    for name in TEMPLATES:
        read = re.findall(r"\.(" + "|".join(DICT_METHODS) + r")\b(?!\()", source_of(name))
        assert read == [], (name, read)
