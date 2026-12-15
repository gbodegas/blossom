# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that every link and every button of every kind of page the check-in draws leads to
a page of Blossom's own. Each kind of page is drawn once, as she reaches it; every link in
the check-in's part of it is followed, and every button is pressed with the fields its form
would send as drawn. A press made after an earlier one wrote something is answered as a
page that fell behind the record is, which is a page of Blossom's too. The kinds come from
the template's own, so a kind with no case here fails."""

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
from blossom.stores.check_in_saves import CheckInSaves
from blossom.stores.drafts import StoreBusy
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
    with_clock,
    with_real_clock,
)

PAGE = {"Accept": "text/html"}
SECURE_ORIGIN = "https://testserver"
"""Where a trial copy's pages are reached: over TLS, so its Secure cookie comes back."""
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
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
SAID_ON_PURPOSE = {"unsure": 500, "dropped": 503}
"""The kinds of page that are themselves the answer to a store that failed or to the trial
page's switch, with the status each is drawn under. Their own links and buttons are held
to the same rule as every other page's."""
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
HISTORY = work("timeline", "Bronze age timeline", "History", TUESDAY)
SCIENCE = work("plants", "Plant growth notes", "Science", date(2026, 12, 17))
ITEMS = (MATH, HISTORY, SCIENCE)


@dataclass
class Sheet:
    """One form of a page as a browser holds it: where it goes, what it would send as it
    stands, every control's name, and each button by the name it is read by."""

    action: str = ""
    sent: dict[str, str] = field(default_factory=dict)
    names: set[str] = field(default_factory=set)
    buttons: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)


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
    to: str | None = None,
    go: str | None = None,
) -> Response:
    """Press a button of a form as a browser with scripts off does: everything the form
    would send, with these boxes ticked and these answers chosen, each of which must be a
    control the page drew. ``to`` and ``go`` send the same form as another page of the
    check-in carries it, with that page's own press."""
    name, value, formaction = form.buttons[button]
    data = dict(form.sent)
    for one in (*tick, *(choose or {})):
        assert one in form.names, (one, sorted(form.names))
    data.update(dict.fromkeys(tick, "1"))
    data.update(choose or {})
    if name:
        data[name] = go or value
    return client.post(to or formaction or form.action, data=data, headers=PAGE)


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A trial copy at 4:03 PM of the Monday with her signed in and exactly three made-up
    assignments: Math at Not yet, History with no update, Science Done and still to turn
    in."""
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
        records.upsert_assignments(list(ITEMS))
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


def work_elsewhere(client: TestClient, item: Assignment, status: str) -> None:
    """A work report made outside the check-in, after whatever stands."""
    name = item.assignment_id
    records = store_of(client)
    chain = records.student_reports(name)
    clock = state_of(client)
    records.report_status(
        name,
        status,  # type: ignore[arg-type]
        None,
        expected_head=chain[-1].report_id if chain else None,
        now=clock.real_clock.now(),
        today=clock.clock.today(),
    )


def on_tuesday(client: TestClient) -> None:
    """Turn the household's day over to the Tuesday."""
    with_clock(client, SetClock(TUESDAY, TUESDAY_403))
    with_real_clock(client, SetClock(TUESDAY, TUESDAY_403))


def opening(client: TestClient) -> Response:
    """The check-in's own address: the list."""
    return client.get(HOME, headers=PAGE)


def card(client: TestClient, item: Assignment = HISTORY) -> Response:
    """One homework's card, by the address its row opens."""
    return client.get(f"{routes.CARD}/{item.assignment_id}", headers=PAGE)


def saved(client: TestClient, item: Assignment = HISTORY) -> str:
    """A Save of one homework's card as finished and turned in: its line's address."""
    answer = press(
        client, sheet(card(client, item), "Save"), "Save", tick=("f",), choose={"q": "turned_in"}
    )
    assert answer.status_code == 303, answer.text
    return answer.headers["location"]


def saved_line(client: TestClient) -> Response:
    """The list with the line of a save that stands, and its Undo."""
    page = client.get(saved(client), headers=PAGE)
    assert f'aria-label="Undo: {HISTORY.title}"' in page.text
    return page


def undone_line(client: TestClient) -> Response:
    """The list with the line of a save that was taken back."""
    line = saved_line(client)
    name = f"Undo: {HISTORY.title}"
    answer = press(client, sheet(line, name), name)
    assert answer.status_code == 303, answer.text
    page = client.get(answer.headers["location"], headers=PAGE)
    assert f"Undone: {HISTORY.title}" in page.text
    return page


def line_changed_since(client: TestClient) -> Response:
    """The list with the line of a save that a later report changed."""
    place = saved(client)
    work_elsewhere(client, HISTORY, "not_yet")
    page = client.get(place, headers=PAGE)
    assert routes.CHANGED_AFTER in page.text
    return page


def list_changed(client: TestClient) -> Response:
    """The list that answers a press made over a list that fell behind."""
    form = sheet(opening(client), routes.ALL_GOOD)
    saved(client)
    page = press(client, form, routes.ALL_GOOD)
    assert routes.LIST_CHANGED in page.text
    return page


def earlier_day(client: TestClient) -> Response:
    """Monday's list, pressed on Tuesday."""
    form = sheet(opening(client), routes.ALL_GOOD)
    on_tuesday(client)
    page = press(client, form, routes.ALL_GOOD)
    assert "That page was for Monday." in page.text
    return page


def checked_in(client: TestClient) -> Response:
    """The list once she has checked in."""
    form = sheet(opening(client), routes.ALL_GOOD)
    assert press(client, form, routes.ALL_GOOD).status_code == 303
    page = opening(client)
    assert routes.CHECKED_IN_TITLE in unescape(page.text)
    return page


def nothing_today(client: TestClient) -> Response:
    """The list of a day with no homework on it."""
    records = store_of(client)
    records._connection.execute("DELETE FROM assignments")
    records._connection.commit()
    page = opening(client)
    assert routes.NOTHING_TODAY in page.text
    return page


def not_possible(client: TestClient) -> Response:
    """The list of a day whose homework has no row that can be read."""
    records = store_of(client)
    for item in ITEMS:
        name = item.assignment_id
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
    page = opening(client)
    assert one_word(routes.NOT_POSSIBLE) in page.text
    return page


def failing(*_: object, **__: object) -> object:
    """A store that is busy at every call."""
    raise StoreBusy


def list_unsure(client: TestClient) -> Response:
    """What answers a check-in press the store failed under."""
    form = sheet(opening(client), routes.ALL_GOOD)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(CheckInSaves, "finish", failing)
        page = press(client, form, routes.ALL_GOOD)
    assert routes.NOT_SURE_SAVED in page.text
    return page


def card_unsure(client: TestClient) -> Response:
    """What answers a card's Save the store failed under."""
    form = sheet(card(client), "Save")
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(CheckInSaves, "save", failing)
        page = press(client, form, "Save", tick=("f",))
    assert routes.NOT_SURE_SAVED in page.text
    return page


def card_with_undo(client: TestClient) -> Response:
    """One homework's card with its newest save and its Undo."""
    saved(client)
    page = card(client)
    assert f'aria-label="Undo: {HISTORY.title}"' in page.text
    return page


def card_changed_after(client: TestClient) -> Response:
    """One homework's card after a later report of the same part, which leaves its newest
    save nothing to undo."""
    saved(client)
    work_elsewhere(client, HISTORY, "not_yet")
    page = card(client)
    assert routes.CHANGED_AFTER in page.text
    return page


def already_has(client: TestClient) -> Response:
    """The list after a Save whose answer another device had already given: the line
    "Blossom already has this", by the address that Save led to."""
    form = sheet(card(client), "Save")
    work_elsewhere(client, HISTORY, "done")
    answer = press(client, form, "Save", tick=("f",))
    assert answer.status_code == 303, answer.text
    page = client.get(answer.headers["location"], headers=PAGE)
    assert "Blossom already has this" in unescape(page.text)
    return page


def card_that_moved(client: TestClient) -> Response:
    """A card whose homework another device changed under her answer: the box with "Use
    Blossom's"."""
    form = sheet(card(client), "Save")
    work_elsewhere(client, HISTORY, "not_yet")
    page = press(client, form, "Save", tick=("f",), choose={"q": "turned_in"})
    assert routes.CHANGED_HERE in page.text
    assert f'aria-label="Use Blossom\'s: {HISTORY.title}"' in unescape(page.text)
    return page


def card_with_other_words(client: TestClient) -> Response:
    """A card whose homework got another title under it: the box that offers nothing."""
    form = sheet(card(client), "Save")
    store_of(client).upsert_assignments([work("timeline", "Iron age timeline", "History", TUESDAY)])
    page = press(client, form, "Save", tick=("f",))
    assert routes.WORDS_CHANGED in page.text
    return page


def card_refused(client: TestClient) -> Response:
    """A card that gives two turn-in answers at once."""
    form = sheet(card(client), "Save")
    page = press(client, form, "Save", tick=("f",), choose={"q": "turned_in", "m": "not_required"})
    assert page.status_code == 422
    return page


def card_of_another_day(client: TestClient) -> Response:
    """A card drawn on Monday and saved on Tuesday."""
    form = sheet(card(client), "Save")
    on_tuesday(client)
    page = press(client, form, "Save", tick=("f",))
    assert "You started this on Monday." in page.text
    return page


def card_stopped(client: TestClient) -> Response:
    """A card whose save was stopped before it arrived."""
    form = sheet(card(client), "Save")
    page = press(client, form, "Save", tick=("f",), to=routes.STOP_SAVE_ACTION, go="stop")
    assert routes.STOPPED_SAID in page.text
    return page


def leaving(client: TestClient) -> Response:
    """The page that asks before she leaves a card with an answer that is not saved."""
    form = sheet(card(client), "Save")
    page = press(client, form, "< Back", tick=("f",))
    assert routes.LEAVE in page.text
    return page


def checking(client: TestClient) -> Response:
    """What a look-up of a key with nothing kept is answered."""
    form = sheet(card(client), "Save")
    page = press(client, form, "Save", tick=("f",), to=routes.OUTCOME_ACTION, go="check")
    assert routes.STILL_CHECKING in page.text
    return page


def dropped(client: TestClient) -> Response:
    """The one answer the trial page's switch puts in place of a press's."""
    form = sheet(opening(client), routes.ALL_GOOD)
    routes.kept(state_of(client)).drop_next_response()
    return press(client, form, routes.ALL_GOOD)


CASES: dict[str, dict[str, Callable[[TestClient], Response]]] = {
    "list": {
        "plain": opening,
        "a saved line": saved_line,
        "an undone line": undone_line,
        "a line changed since": line_changed_since,
        "homework that is not in Blossom": lambda client: client.get(
            f"{HOME}?gone=1", headers=PAGE
        ),
        "Blossom already has this": already_has,
        "the list just changed": list_changed,
        "Monday's page on Tuesday": earlier_day,
        "checked in": checked_in,
        "nothing today": nothing_today,
        "not possible": not_possible,
    },
    "card": {
        "plain": card,
        "homework with a status": lambda client: card(client, SCIENCE),
        "with Undo": card_with_undo,
        "changed after": card_changed_after,
        "moved under her answer": card_that_moved,
        "other words": card_with_other_words,
        "refused": card_refused,
        "another day's": card_of_another_day,
        "stopped": card_stopped,
    },
    "leave": {"with an answer": leaving},
    "checking": {"still checking": checking},
    "unsure": {"a card's Save": card_unsure, "the check-in press": list_unsure},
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


def source_of(name: str) -> str:
    """The text of one of the check-in's templates."""
    return (routes.SCRIPT_FILE.parent / name).read_text(encoding="utf-8")


def test_every_kind_of_page_the_template_draws_has_a_case() -> None:
    kinds = set(re.findall(r'kind == "([a-z]+)"', source_of(routes.TEMPLATE)))
    assert kinds == set(CASES)
    assert len(kinds) >= 6


@pytest.mark.parametrize(
    ("kind", "case"), [(kind, case) for kind, cases in CASES.items() for case in cases]
)
def test_every_link_and_button_of_a_page_leads_to_a_page_of_blossoms(
    hers: TestClient, kind: str, case: str
) -> None:
    page = CASES[kind][case](hers)
    assert page.status_code == SAID_ON_PURPOSE.get(kind, page.status_code)
    assert kind in SAID_ON_PURPOSE or page.status_code not in NEVER, page.text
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


def test_every_answer_of_a_card_sits_in_the_one_section_named_with_its_homework(
    hers: TestClient,
) -> None:
    page = card(hers, SCIENCE).text
    assert page.count("<section") == 1
    start = page.index('<section class="check-in-update')
    section = page[start : page.index("</section>", start)]
    assert section.startswith('<section class="check-in-update')
    assert 'aria-labelledby="homework-title"' in section[: section.index(">")]
    assert section.count(f'<h2 id="homework-title">{SCIENCE.title}</h2>') == 1
    assert page.count('id="homework-title"') == 1
    answers = re.findall(r'<input type="(?:radio|checkbox)" [^>]*name="([fnqm])"', page)
    assert len(answers) >= 1 + 3 + 4
    assert answers == re.findall(r'<input type="(?:radio|checkbox)" [^>]*name="([fnqm])"', section)


def test_no_template_of_the_check_in_reads_a_key_named_as_a_dict_method() -> None:
    for name in TEMPLATES:
        read = re.findall(r"\.(" + "|".join(DICT_METHODS) + r")\b(?!\()", source_of(name))
        assert read == [], (name, read)
