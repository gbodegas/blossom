# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The grade pages: adding a report by pasting it, its review, its save, and the outcome.

Every family grade route answers a signed-in parent with sign-in on, and, with sign-in off, only
the computer running Blossom, named as itself: a loopback client and a loopback Host. It refuses
everyone else before it reads a form or opens the store. A review writes nothing, and the paste
travels only in a form's body.
"""

import ast
import inspect
import logging
import os
import pathlib
import re
import sqlite3
import stat
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from html import unescape
from typing import Any, Final
from zoneinfo import ZoneInfo

import pytest
from fastapi.params import Form as FormParameter
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from markupsafe import escape
from starlette.requests import Request

from blossom import anthropic_client
from blossom.agent import graph as agent_graph
from blossom.app import create_app
from blossom.clock import FrozenClock
from blossom.grades import draft as grade_drafts
from blossom.grades import review as grade_review
from blossom.grades.draft import (
    GradeNumber,
    GradeReportDraft,
    GradeValue,
    Presence,
    TermResult,
    capture_key,
)
from blossom.grades.identity import name_form, name_form_key
from blossom.grades.projection import MadeCurrent, ScopeHeld, project
from blossom.grades.review import (
    Cell,
    ClassReport,
    CurrentValue,
    GradeReportSaved,
    ItemStatus,
    ReportAt,
    ReviewItem,
)
from blossom.grades.text_reader import read_grade_report
from blossom.grades.wording import ordinal, report_names, score_line, score_of
from blossom.household import secret_beside
from blossom.intake import TEXT_MAX_LENGTH
from blossom.routes import grades as grade_routes
from blossom.routes import homework_scores
from blossom.routes.forms import FormRoute, fields_of
from blossom.settings import Settings
from blossom.stores import gradebook, help_requests
from blossom.stores.gradebook import (
    VIEW_TABLES,
    GradeReportNotSaved,
    GradeTransactionLost,
    HomeworkLinkResultNotOnRecord,
)
from blossom.stores.paths import SECRET_NAME, UnsafeCheckpointPath
from blossom.stores.project_state import AssignmentKind
from tests.support import (
    FIXTURE_TIMEZONE,
    FIXTURES,
    HERS,
    PLAN_DATE,
    THEIRS,
    Chain,
    Element,
    HangWatch,
    HeldByAnother,
    Rule,
    UnreadCss,
    View,
    answers_in,
    as_a_browser_sends,
    as_stored,
    capture_class,
    closed_world,
    confirm_current,
    elements_of,
    every_route,
    every_row,
    files_in,
    fixture_settings,
    form_values,
    grade_answers,
    homework_named,
    main_of,
    refusing,
    refusing_coded,
    rules_named,
    rules_reaching,
    save_grade,
    selector,
    signed_in,
    signed_in_household,
    state_of,
    store_of,
    style_rules,
    unshielded,
    whole_form,
    winner,
    without_columns,
    words,
)

REPORT = (FIXTURES / "grade_report.md").read_text(encoding="utf-8")
"""Wren's synthetic report: Biology, 2026-2027, T1."""
NO_LINE = REPORT.replace("**Bramble, Wren**", "")
PAGE = {"Accept": "text/html"}
ADD = "/parent/grades/add"
REVIEW = "/parent/grades/add/review"
EDIT = "/parent/grades/add/edit"
CHECK = "/parent/grades/add/check"
SAVE = "/parent/grades/add/save"
SAVED = "/parent/grades/saved/{acceptance_id}"
GRADES = "/parent/grades"
HER_GRADES = "/student/grades"
VIEW = "/parent/grades/view"
HER_VIEW = "/student/grades/view"
CURRENT_TERM = "/parent/grades/current-term"
CLASS_AT = "/parent/grades/classes/{class_id}/terms/{n}"
HER_CLASS_AT = "/student/grades/classes/{class_id}/terms/{n}"
HOMEWORK_CLASSES = "/parent/grades/homework-classes"
RESULT_HOMEWORK = "/parent/grades/results/{result_id}/homework"
RESULT_SEARCH = "/parent/grades/results/{result_id}/homework/search"
UNKNOWN = "acceptance-" + "0" * 32
FAMILY_GRADE_ROUTES = {
    ("GET", ADD),
    ("POST", REVIEW),
    ("POST", EDIT),
    ("POST", CHECK),
    ("POST", SAVE),
    ("GET", SAVED),
    ("GET", GRADES),
    ("POST", VIEW),
    ("POST", CURRENT_TERM),
    ("GET", CLASS_AT),
    ("GET", RESULT_HOMEWORK),
    ("POST", RESULT_HOMEWORK),
    ("POST", RESULT_SEARCH),
    ("GET", HOMEWORK_CLASSES),
    ("POST", HOMEWORK_CLASSES),
}
"""Every family grade route and method, named here so a route added without a row fails."""
HER_ASK = "/student/grades/results/{result_id}/ask"
HER_GRADE_ROUTES = {
    ("GET", HER_GRADES),
    ("POST", HER_VIEW),
    ("GET", HER_CLASS_AT),
    ("GET", HER_ASK),
    ("POST", HER_ASK),
}
"""Every grade route of her pages, which any viewer may open."""
LOOPBACK = "127.0.0.1:8781"


def open_household(tmp_path: pathlib.Path) -> Settings:
    """The pinned day with sign-in off, its files under ``tmp_path``."""
    return fixture_settings(BLOSSOM_TODAY=PLAN_DATE.isoformat(), **files_in(tmp_path))


def database(settings: Settings) -> pathlib.Path:
    return pathlib.Path(settings.database_path)


@contextmanager
def at(
    settings: Settings, *, client: str = "127.0.0.1", host: str = LOOPBACK
) -> Iterator[TestClient]:
    """The app as a browser at ``client`` reaches it under the name ``host``, its Origin the
    same name, so the same-origin check passes and only the grade rule decides."""
    with TestClient(
        create_app(settings),
        follow_redirects=False,
        headers={"Host": host, "Origin": f"http://{host}"},
        client=(client, 50000),
    ) as browser:
        yield browser


def every_family_request(browser: TestClient, **headers: str) -> dict[tuple[str, str], int]:
    """Each family grade route pressed once, as a page would press it: the paste in each form,
    the review's own form checked and saved where the review gave one, and the outcome of that
    save, or of an ID on record nowhere."""
    asked = {**PAGE, **headers}
    statuses = {}
    sent: dict[str, str] = {"report_text": REPORT}
    for path in (ADD,):
        statuses[("GET", path)] = browser.get(path, headers=asked).status_code
    review = browser.post(REVIEW, data={"report_text": REPORT}, headers=asked)
    statuses[("POST", REVIEW)] = review.status_code
    if review.status_code == 200:
        sent = {**sent_from(review.text), "identity": "hers"}
    statuses[("POST", EDIT)] = browser.post(
        EDIT, data={"report_text": REPORT}, headers=asked
    ).status_code
    statuses[("POST", CHECK)] = browser.post(CHECK, data=sent, headers=asked).status_code
    saved = browser.post(SAVE, data=sent, headers=asked)
    statuses[("POST", SAVE)] = saved.status_code
    outcome = saved.headers.get("location", SAVED.format(acceptance_id=UNKNOWN))
    statuses[("GET", SAVED)] = browser.get(outcome, headers=asked).status_code
    grades = browser.get(GRADES, headers=asked)
    statuses[("GET", GRADES)] = grades.status_code
    term = {"view": "2026-2027 T1"}
    statuses[("POST", VIEW)] = browser.post(VIEW, data=term, headers=asked).status_code
    same = {"shown": "2026-2027 T1", "term": "2026-2027 T1"}
    statuses[("POST", CURRENT_TERM)] = browser.post(
        CURRENT_TERM, data=same, headers=asked
    ).status_code
    linked = re.search(r'href="(/parent/grades/classes/[^"]+/terms/1)"', grades.text)
    details = linked[1] if linked else CLASS_AT.format(class_id="class-unknown", n=1)
    class_page = browser.get(details, headers=asked)
    statuses[("GET", CLASS_AT)] = class_page.status_code
    result = re.search(r'id="(result-[0-9a-f]{32})"', class_page.text)
    result_id = result[1] if result else "result-" + "0" * 32
    result_page = browser.get(RESULT_HOMEWORK.format(result_id=result_id), headers=asked)
    statuses[("GET", RESULT_HOMEWORK)] = result_page.status_code
    # A page's first form, or with no homework to offer, leaving a pair with no decision as it
    # is, which stands whatever homework and revision it names.
    forms = re.findall(
        r'<input type="hidden" name="homework" value="([^"]*)">\s*'
        r'<input type="hidden" name="decision" value="([^"]*)">\s*'
        r'<input type="hidden" name="revision" value="([^"]*)">',
        result_page.text,
    )
    homework, decision, revision = forms[0] if forms else ("assignment-none", "automatic", "1")
    statuses[("POST", RESULT_SEARCH)] = browser.post(
        RESULT_SEARCH.format(result_id=result_id),
        data={"words": "log", "page": ""},
        headers=asked,
    ).status_code
    statuses[("POST", RESULT_HOMEWORK)] = browser.post(
        RESULT_HOMEWORK.format(result_id=result_id),
        data={"homework": homework, "decision": decision, "revision": revision},
        headers=asked,
    ).status_code
    names = browser.get(HOMEWORK_CLASSES, headers=asked)
    statuses[("GET", HOMEWORK_CLASSES)] = names.status_code
    blocks = name_blocks(names.text) if names.status_code == 200 else []
    answer = {"year": "2026-2027", "name": "Science", "shown": "unanswered"}
    if blocks:
        answer = sent_by(blocks[0], **{"class": chooser(blocks[0])[1][1][0]})
    statuses[("POST", HOMEWORK_CLASSES)] = browser.post(
        HOMEWORK_CLASSES, data={"class": NO_CLASS, **answer}, headers=asked
    ).status_code
    return statuses


ALLOWED = {
    ("GET", ADD): 200,
    ("POST", REVIEW): 200,
    ("POST", EDIT): 200,
    ("POST", CHECK): 200,
    ("POST", SAVE): 303,
    ("GET", SAVED): 200,
    ("GET", GRADES): 200,
    ("POST", VIEW): 303,
    ("POST", CURRENT_TERM): 303,
    ("GET", CLASS_AT): 200,
    ("GET", RESULT_HOMEWORK): 200,
    ("POST", RESULT_HOMEWORK): 303,
    ("POST", RESULT_SEARCH): 200,
    ("GET", HOMEWORK_CLASSES): 200,
    ("POST", HOMEWORK_CLASSES): 303,
}
"""What each route answers the household or a parent pressing it as a page would."""


def sent_from(page: str) -> dict[str, str]:
    """What the review's form sends with nothing changed. ``whole_form`` reads its text as a
    browser reads the textarea, with the one line break after the opening tag dropped."""
    return whole_form(page, SAVE)


# ------------------------------------------------------------- who may use what


def test_the_table_names_every_family_grade_route(tmp_path: pathlib.Path) -> None:
    app = create_app(open_household(tmp_path))
    served = {
        (method, route.path)
        for route in every_route(app.routes)
        if isinstance(route, APIRoute) and route.path.startswith((GRADES, HER_GRADES))
        for method in route.methods or ()
    }

    assert served == FAMILY_GRADE_ROUTES | HER_GRADE_ROUTES


def test_no_grade_route_reads_a_form_before_its_dependencies(tmp_path: pathlib.Path) -> None:
    app = create_app(open_household(tmp_path))
    grade_routes_served = [
        route
        for route in every_route(app.routes)
        if isinstance(route, APIRoute) and route.endpoint.__module__ == grade_routes.__name__
    ]

    assert len(grade_routes_served) == len(FAMILY_GRADE_ROUTES | HER_GRADE_ROUTES)
    for route in grade_routes_served:
        assert not isinstance(route, FormRoute), route.path
        for parameter in inspect.signature(route.endpoint).parameters.values():
            marks = [parameter.default, *getattr(parameter.annotation, "__metadata__", ())]
            assert not any(isinstance(mark, FormParameter) for mark in marks), route.path


def test_with_sign_in_on_her_sign_in_is_refused_and_nothing_is_written(
    tmp_path: pathlib.Path,
) -> None:
    settings = signed_in_household(tmp_path)
    with at(settings, client="192.0.2.10", host="testserver") as browser:
        signed_in(browser, HERS)
        before = closed_world([database(settings)], leaving_out=())
        statuses = every_family_request(browser)
        after = closed_world([database(settings)], leaving_out=())

    assert set(statuses.values()) == {403}
    assert after == before


def test_with_sign_in_on_no_one_signed_in_is_sent_to_sign_in(tmp_path: pathlib.Path) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        page = browser.get(ADD, headers=PAGE)
        pressed = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        called = browser.post(REVIEW, data={"report_text": REPORT})

    assert (page.status_code, page.headers["location"]) == (
        303,
        "/sign-in?next=%2Fparent%2Fgrades%2Fadd",
    )
    assert (pressed.status_code, pressed.headers["location"]) == (303, "/sign-in")
    assert called.status_code == 401


def test_with_sign_in_on_a_parent_off_the_server_computer_may_add_a_report(
    tmp_path: pathlib.Path,
) -> None:
    with at(signed_in_household(tmp_path), client="192.0.2.10", host="testserver") as browser:
        signed_in(browser, THEIRS)
        statuses = every_family_request(browser)

    assert statuses == ALLOWED


@pytest.mark.parametrize("client", ["192.0.2.10", "testclient", "10.0.0.2", "::2"])
def test_with_sign_in_off_a_device_off_the_server_computer_is_refused(
    client: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings, client=client) as browser:
        before = closed_world([database(settings)], leaving_out=())
        statuses = every_family_request(browser)
        refused = browser.get(ADD, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert set(statuses.values()) == {403}
    assert escape(grade_routes.ONLY_HERE) in refused.text
    assert 'name="report_text"' not in refused.text
    assert after == before
    assert not (tmp_path / SECRET_NAME).exists()


@pytest.mark.parametrize("host", ["blossom.example", "192.0.2.10:8781", "127.0.0.1.example"])
def test_with_sign_in_off_a_name_other_than_this_computer_s_is_refused(
    host: str, tmp_path: pathlib.Path
) -> None:
    with at(open_household(tmp_path), host=host) as browser:
        statuses = every_family_request(browser)

    assert set(statuses.values()) == {403}
    assert not (tmp_path / SECRET_NAME).exists()


@pytest.mark.parametrize(
    ("client", "host"),
    [
        ("127.0.0.1", LOOPBACK),
        ("127.0.0.1", "localhost:8781"),
        ("::1", "[::1]:8781"),
        ("::ffff:127.0.0.1", LOOPBACK),
        ("127.0.0.2", "localhost"),
    ],
)
def test_with_sign_in_off_the_server_computer_may_add_a_report(
    client: str, host: str, tmp_path: pathlib.Path
) -> None:
    with at(open_household(tmp_path), client=client, host=host) as browser:
        statuses = every_family_request(browser)

    assert statuses == ALLOWED


def a_request(scope_client: tuple[str, int] | None, hosts: list[bytes]) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": ADD,
        "headers": [(b"host", host) for host in hosts],
        "client": scope_client,
        "scheme": "http",
        "query_string": b"",
    }
    return Request(scope)


@pytest.mark.parametrize(
    ("scope_client", "hosts", "here"),
    [
        (None, [b"127.0.0.1:8781"], False),
        (("127.0.0.1", 1), [], False),
        (("127.0.0.1", 1), [b"127.0.0.1:8781", b"127.0.0.1:8781"], False),
        (("127.0.0.1", 1), [b"[::1"], False),
        (("127.0.0.1", 1), [b"127.0.0.1:8781"], True),
    ],
)
def test_a_missing_client_or_a_host_not_named_once_is_not_this_computer(
    scope_client: tuple[str, int] | None, hosts: list[bytes], here: bool
) -> None:
    assert grade_routes.from_this_computer(a_request(scope_client, hosts)) is here


def test_an_unreadable_body_off_the_server_computer_is_refused_unread(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path), client="192.0.2.10") as browser:
        answer = browser.post(
            REVIEW,
            content=b"\xff\xfe not a form",
            headers={**PAGE, "Content-Type": "multipart/form-data; boundary=x"},
        )

    assert answer.status_code == 403
    assert escape(grade_routes.ONLY_HERE) in answer.text


# ------------------------------------------------------------- the household secret


def test_with_sign_in_off_the_paste_page_makes_no_secret_and_the_first_review_does(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        page = browser.get(ADD, headers=PAGE)
        made_before_review = (tmp_path / SECRET_NAME).exists()
        first = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        key = browser.app.state.grade_name_key  # type: ignore[attr-defined]
        second = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        key_again = browser.app.state.grade_name_key  # type: ignore[attr-defined]

    secret = (tmp_path / SECRET_NAME).read_bytes()
    assert (page.status_code, made_before_review) == (200, False)
    assert (first.status_code, second.status_code) == (200, 200)
    assert key == key_again == name_form_key(secret)
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / SECRET_NAME).stat().st_mode) == 0o600


def test_with_sign_in_on_both_keys_come_from_one_read_of_the_secret(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[pathlib.Path] = []

    def counted(path: pathlib.Path) -> bytes:
        reads.append(path)
        return secret_beside(path)

    monkeypatch.setattr("blossom.dependencies.secret_beside", counted)
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        signed_in(browser, THEIRS)
        reviewed = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        key = browser.app.state.grade_name_key  # type: ignore[attr-defined]

    assert reviewed.status_code == 200
    assert len(reads) == 1
    assert key == name_form_key((tmp_path / SECRET_NAME).read_bytes())


def damaged(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / SECRET_NAME).write_bytes(b"not a whole secret")


def unreadable(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: pathlib.Path) -> bytes:
        raise PermissionError(path)

    monkeypatch.setattr(grade_routes, "secret_beside", refuse)


def on_a_share(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: pathlib.Path) -> bytes:
        raise UnsafeCheckpointPath(str(path))

    monkeypatch.setattr(grade_routes, "secret_beside", refuse)


@pytest.mark.parametrize("trouble", [damaged, unreadable, on_a_share])
def test_a_secret_that_cant_be_read_keeps_the_text_and_the_paste_page_working(
    trouble: object, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = open_household(tmp_path)
    trouble(tmp_path, monkeypatch)  # type: ignore[operator]
    with at(settings) as browser:
        before = closed_world([database(settings)], leaving_out=())
        reviewed = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        page = browser.get(ADD, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert reviewed.status_code == 500
    assert escape(grade_routes.NO_NAME_CHECK) in reviewed.text
    assert "Bramble, Wren" in reviewed.text.split("<textarea", 1)[1]
    assert page.status_code == 200
    assert after == before


# ------------------------------------------------------------- the paste page


def test_the_paste_page_posts_its_text_to_the_review(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        page = browser.get(ADD, headers=PAGE).text

    assert f'action="{REVIEW}"' in page
    assert 'method="post"' in page
    assert '<textarea name="report_text" id="report-text"' in page
    assert escape(grade_routes.PASTE_HINT) in page


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("   \n  ", "NOTHING_PASTED"),
        ("x" * (TEXT_MAX_LENGTH + 1), "TOO_LONG"),
        ("Bramble, Wren\nsome notes, not a report", "NOT_A_REPORT"),
        (REPORT + "\n" + REPORT, "SEVERAL_REPORTS"),
    ],
    ids=["blank", "too-long", "not-a-report", "several-reports"],
)
def test_a_paste_that_gives_no_review_keeps_the_text_and_writes_nothing(
    text: str, said: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(REVIEW, data={"report_text": text}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422
    assert escape(getattr(grade_routes, said)) in answer.text
    assert f'action="{REVIEW}"' in answer.text
    if text.strip():
        assert escape(text.splitlines()[0][:40]) in answer.text
    assert after == before
    assert not (tmp_path / SECRET_NAME).exists()


def test_a_report_that_came_through_email_isn_t_read_and_its_text_is_kept_exactly(
    tmp_path: pathlib.Path,
) -> None:
    text = (FIXTURES / "grade_email" / "plain-text-body.txt").read_bytes().decode("utf-8")
    sent = as_a_browser_sends({"report_text": text})["report_text"]
    settings = open_household(tmp_path)
    with at(settings) as browser:
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(REVIEW, data={"report_text": sent}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    textarea = answer.text.split('id="report-text"', 1)[1].split(">", 1)[1]
    assert answer.status_code == 422
    assert problem_said(answer.text) == (
        "Blossom couldn't find a grade report in this text. Nothing was saved. Copy the report "
        "again from the school's gradebook. Your text is kept."
    )
    assert unescape(textarea.split("</textarea>", 1)[0]) == "\n" + sent
    assert after == before


def test_edit_this_text_returns_the_paste_page_holding_the_text(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        answer = browser.post(EDIT, data={"report_text": "\n" + REPORT}, headers=PAGE)

    assert answer.status_code == 200
    textarea = answer.text.split('<textarea name="report_text" id="report-text"', 1)[1]
    assert textarea.split(">", 1)[1].startswith("\n\n|   |")
    assert f'action="{REVIEW}"' in answer.text


# ------------------------------------------------------------- the review


def reviewed(tmp_path: pathlib.Path, text: str = REPORT) -> str:
    with at(open_household(tmp_path)) as browser:
        answer = browser.post(REVIEW, data={"report_text": text}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    return answer.text


def edit_form(page: str) -> str:
    return page.split(f'action="{EDIT}"', 1)[1].split("</form>", 1)[0]


def test_the_review_writes_nothing_but_the_secret(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 200
    assert after == before


def test_the_review_shows_the_line_as_read_and_preselects_no_answer(
    tmp_path: pathlib.Path,
) -> None:
    page = reviewed(tmp_path)
    about = page.split('id="about-this-report"', 1)[1].split("</fieldset>", 1)[0]

    assert "Bramble, Wren" in about
    for answer in ("hers", "misread", "not_hers"):
        assert f'name="identity" value="{answer}"' in about
    assert "checked" not in about


def test_a_report_with_no_student_line_offers_not_hers_and_preselects_nothing(
    tmp_path: pathlib.Path,
) -> None:
    page = reviewed(tmp_path, NO_LINE)
    about = page.split('id="about-this-report"', 1)[1].split("</fieldset>", 1)[0]

    assert escape(grade_routes.NO_STUDENT_LINE) in about
    assert 'name="identity" value="confirmed"' in about
    assert 'name="identity" value="not_hers"' in about
    assert 'value="hers"' not in about
    assert "checked" not in about


def test_edit_this_text_is_its_own_form_holding_one_copy_of_the_text(
    tmp_path: pathlib.Path,
) -> None:
    page = reviewed(tmp_path)
    form = edit_form(page)

    assert form.count('name="') == 1
    assert 'name="report_text"' in form
    assert form.startswith(' id="edit-text">')
    assert "<button" not in form
    assert page.count('id="edit-text"') == 1
    assert page.count(' form="edit-text">Edit this text</button>') == 1
    assert page.count("Edit this text") == 1


def test_the_review_carries_the_text_whole_with_its_leading_line_break(
    tmp_path: pathlib.Path,
) -> None:
    page = reviewed(tmp_path, "\n" + REPORT)
    hidden = page.split('<textarea name="report_text" hidden', 1)[1].split(">", 1)[1]

    assert hidden.startswith("\n\n|   |")


def test_each_item_is_named_by_its_position(tmp_path: pathlib.Path) -> None:
    page = reviewed(tmp_path)

    names = set(re.findall(r'name="([^"]*)"', page.split("<main", 1)[1]))

    assert {f"select.{i}" for i in range(9)} <= names
    assert "select.9" not in names
    assert "Seed Germination Log" in page
    assert names <= positions_on(page).names, sorted(names)


def test_the_review_asks_the_setup_month_and_class_with_the_report_s_labels(
    tmp_path: pathlib.Path,
) -> None:
    page = reviewed(tmp_path)

    assert 'name="setup" value="report"' in page
    assert 'name="setup_term" maxlength="20"' in page
    assert 'name="first_month"' in page
    assert 'name="class_name" maxlength="60"' in page
    assert 'value="Biology"' in page
    assert 'name="class" value="new"' in page


def problem_said(page: str) -> str:
    """The words of the page's problem line."""
    found = re.search(r'<p class="problem"[^>]*>(.*?)</p>', page, re.DOTALL)
    assert found is not None
    return words(found[1])


def test_a_paste_over_the_size_limit_names_the_limit_and_keeps_the_text(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        answer = browser.post(
            REVIEW, data={"report_text": "x" * (TEXT_MAX_LENGTH + 1)}, headers=PAGE
        )

    assert answer.status_code == 422
    assert problem_said(answer.text) == (
        "This text exceeds the size limit. Nothing was saved. Paste one class's report at a "
        "time. Your text is kept."
    )


def test_a_secret_that_cant_be_read_says_hers_couldn_t_be_checked_at_the_review_and_the_save(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unchecked = (
        "Blossom couldn't check that this report is hers. Nothing was saved. See the household "
        "guide before trying again."
    )
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser))
        del browser.app.state.grade_name_key  # type: ignore[attr-defined]
        unreadable(tmp_path, monkeypatch)
        reviewed = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        saved = browser.post(SAVE, data=form, headers=PAGE)

    assert (reviewed.status_code, saved.status_code) == (500, 500)
    assert problem_said(reviewed.text) == f"{unchecked} Your text is kept."
    assert problem_said(saved.text) == f"{unchecked} Your text and answers are kept."


def test_a_report_with_no_student_line_says_none_was_found_in_this_copy(
    tmp_path: pathlib.Path,
) -> None:
    about = reviewed(tmp_path, NO_LINE).split('id="about-this-report"', 1)[1]

    assert "<legend>No student name was found in this copy.</legend>" in about


def test_the_name_was_misread_says_this_spelling_isn_t_remembered_and_promises_nothing(
    tmp_path: pathlib.Path,
) -> None:
    about = words(reviewed(tmp_path).split('id="about-this-report"', 1)[1].split("</fieldset>")[0])

    assert "The name was misread Blossom won't remember this spelling." in about
    assert "next report" not in about


def test_a_changed_text_keeps_the_text_and_asks_for_the_answers_again(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser))
        changed = form["report_text"].replace("| 7.0 ", "| 8.0 ")
        answer = browser.post(SAVE, data={**form, "report_text": changed}, headers=PAGE)

    assert answer.status_code == 409
    assert problem_said(answer.text) == (
        "The report text changed. Nothing was saved. Review the text again. Your text is kept. "
        "Check the answers again."
    )


def test_each_cell_says_what_the_copy_held_under_its_own_field_s_name(
    tmp_path: pathlib.Path,
) -> None:
    text = (
        REPORT.replace(
            "| Seed Germination Log | 18.0    | 20.0    | 90.0    | Valid      | 09/22   |",
            "| Seed Germination Log |         | EX      | 90.0    |            | EX      |",
        )
        .replace("| Cell Diagram             | 7.0     |", "| Cell Diagram             | EX      |")
        .replace("**80.0**", "**EX**", 1)
        .replace("| **81.9** | **B-** |", "| **EX** |        |")
    )
    said = words(re.sub(r"</?span[^>]*>", "", reviewed(tmp_path, text)))

    assert (
        "Term grade on this report: percent couldn't be read: EX · letter grade left blank"
    ) in said
    assert "Homework / Practice: weight 15.0, average couldn't be read: EX" in said
    assert "Quizzes: weight 20.0, average left blank" in said
    assert (
        "Seed Germination Log School score: blank / maximum couldn't be read: EX · Status left "
        "blank · Due date shown: couldn't be read: EX"
    ) in said
    assert (
        "Cell Diagram School score: couldn't be read: EX / 10.0 · Missing · Due date shown: 09/26"
    ) in said


@pytest.mark.parametrize(
    ("value", "label", "said"),
    [
        (GradeNumber.read("0.0"), None, "0.0"),
        (GradeNumber.read(""), None, "blank"),
        (GradeNumber.read("EX"), None, "couldn't be read: EX"),
        (GradeNumber.not_captured(), None, "not in the copy"),
        (GradeNumber.read("20.0"), "maximum", "20.0"),
        (GradeNumber.read(""), "maximum", "maximum left blank"),
        (GradeNumber.read("EX"), "maximum", "maximum couldn't be read: EX"),
        (GradeNumber.not_captured(), "maximum", "maximum not in the copy"),
        (GradeValue.not_captured(), "Assignment", "Assignment not in the copy"),
    ],
)
def test_a_cell_is_described_short_after_its_label_and_whole_where_it_stands_alone(
    value: GradeValue, label: str | None, said: str
) -> None:
    assert grade_routes.cell(value, label) == said


def test_a_category_s_weight_and_average_name_themselves_reported_or_not() -> None:
    assert grade_routes.cell(GradeNumber.read("25.0"), "weight", named=True) == "weight 25.0"
    assert grade_routes.cell(GradeNumber.read(""), "average", named=True) == "average left blank"
    assert (
        grade_routes.cell(GradeNumber.not_captured(), "average", named=True)
        == "average not in the copy"
    )


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("term", "No percent or letter grade in this copy"),
        ("category", "No weight or average in this copy"),
        ("row", "No score in this copy"),
    ],
)
def test_a_value_the_copy_didn_t_capture_is_named_by_its_own_fields(kind: str, said: str) -> None:
    item = ReviewItem(key="k", status=ItemStatus.VALUE_NOT_CAPTURED)

    assert grade_routes.status_word(grade_routes.Shown(0, item, kind)) == said


def test_a_saved_value_is_described_under_its_field_s_name() -> None:
    saved = {
        "points": (Presence.BLANK, ""),
        "max_points": (Presence.REPORTED, "20.0"),
        "average": (Presence.UNREADABLE, "EX"),
        "percent": (Presence.NOT_CAPTURED, ""),
        "letter": (Presence.REPORTED, "B"),
        "assignment": (Presence.REPORTED, "Cell Diagram"),
    }

    assert grade_routes.saved_now(saved) == [
        "school score left blank",
        "20.0",
        "average couldn't be read: EX",
        "percent not in the copy",
        "B",
    ]


RECORDED = without_columns(
    REPORT.replace(
        "| 09/22   | 0.0       | 0.0       |             | 1.0        |          |",
        "| 09/22   | 2.0       | 1.0       | 0.5         | 1.0        | Redo the labels |",
    ).replace("| 09/24   | 0.0       | 0.0       |", "| 09/24   |           | EX        |"),
    "Labs",
    "Penalty",
    "Note",
)
"""Wren's report with a curve, a bonus, a penalty and a note on Seed Germination Log, and on
Microscope Practice a blank curve, an unreadable bonus, and no Penalty or Note in the copy."""


def result_cards(page: str) -> list[str]:
    """Each result card of a review, as written."""
    results = page.split('id="values-heading"', 1)[1].split("</section>", 1)[0]
    return [card.split("</article>", 1)[0] for card in results.split("<article")[1:]]


def record_details(page: str, title: str) -> tuple[str, str, list[str]]:
    """The opening tag of the school record details on the review's row titled ``title``, its
    summary's words, and the words of each of its lines."""
    (card,) = [
        card
        for card in result_cards(page)
        if words(re.findall(r"<h3\b[^>]*>.*?</h3>", card, flags=re.DOTALL)[0]) == title
    ]
    (details,) = re.findall(r"<details[^>]*>.*?</details>", card, flags=re.DOTALL)
    summary = re.search(r"<summary>(.*?)</summary>", details, flags=re.DOTALL)
    assert summary is not None
    lines = [words(line) for line in re.findall(r"<li>(.*?)</li>", details, flags=re.DOTALL)]
    return details.split(">", 1)[0] + ">", words(summary[1]), lines


def test_each_result_row_s_school_record_details_are_closed_and_say_each_cell_it_saves(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        page = review_page(browser, RECORDED)

    assert record_details(page, "Seed Germination Log") == (
        '<details class="steps">',
        "School record details: Adjusted, Teacher's note",
        [
            "Average: 90.0",
            "Curve: 2.0",
            "Bonus: 1.0",
            "Penalty: 0.5",
            "Weight: 1.0",
            "Note: Redo the labels",
        ],
    )
    assert record_details(page, "Microscope Practice") == (
        '<details class="steps">',
        "School record details",
        [
            "Average: 90.0",
            "Curve: left blank",
            "Bonus: couldn't be read: EX",
            "Penalty: not in the copy",
            "Weight: 1.0",
            "Note: not in the copy",
        ],
    )
    assert record_details(page, "Cell Diagram") == (
        '<details class="steps">',
        "School record details",
        [
            "Average: 70.0",
            "Curve: 0.0",
            "Bonus: 0.0",
            "Penalty: left blank",
            "Weight: 1.0",
            "Note: left blank",
        ],
    )


def test_only_result_rows_hold_school_record_details_and_none_holds_a_control(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        page = review_page(browser, RECORDED)

    cards = result_cards(page)
    held = [len(re.findall(r"<details\b", card)) for card in cards]
    assert held == [0, 0, 0, 0, 0, 1, 1, 1, 1]
    for details in re.findall(r"<details\b.*?</details>", page, flags=re.DOTALL):
        assert not re.search(r"<(input|select|textarea|button)\b", details)


def test_a_save_with_every_school_record_details_closed_saves_each_record_cell(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        _, said = outcome_of(browser, answered(review_page(browser, RECORDED)))

    assert "Saved. 8 added. 1 is left to check." in said
    with sqlite3.connect(database(settings)) as connection:
        saved = connection.execute(
            "SELECT trim(assignment_text), trim(curve_text), trim(bonus_text), "
            "trim(penalty_text), penalty_presence, trim(note_text), note_presence "
            "FROM grade_result_observations WHERE trim(assignment_text) IN (?, ?) "
            "ORDER BY position",
            ("Seed Germination Log", "Osmosis with Potato Slices"),
        ).fetchall()
    assert saved == [
        ("Seed Germination Log", "2.0", "1.0", "0.5", "reported", "Redo the labels", "reported"),
        ("Osmosis with Potato Slices", "0.0", "0.0", "", "not_captured", "", "not_captured"),
    ]


@pytest.mark.parametrize(
    ("cells", "lines", "cues"),
    [
        (
            {"curve": "0", "bonus": "0.0", "penalty": "-0.0", "note": " "},
            [
                "Average: 90.0",
                "Curve: 0",
                "Bonus: 0.0",
                "Penalty: -0.0",
                "Weight: 1.0",
                "Note: left blank",
            ],
            [],
        ),
        (
            {"curve": "", "bonus": "", "penalty": "-1.5", "note": "Late"},
            [
                "Average: 90.0",
                "Curve: left blank",
                "Bonus: left blank",
                "Penalty: -1.5",
                "Weight: 1.0",
                "Note: Late",
            ],
            ["Adjusted", "Teacher's note"],
        ),
    ],
)
def test_a_row_s_school_record_says_zero_apart_from_blank_and_names_its_cues(
    cells: dict[str, str], lines: list[str], cues: list[str]
) -> None:
    category = grade_drafts.GradeCategory(
        name=GradeValue.read("Labs"),
        weight=GradeNumber.read("25.0"),
        average=GradeNumber.read("83.8"),
        rows=(),
    )
    written = {"weight": "1.0", **cells}
    row = grade_drafts.GradeRow(
        assignment=GradeValue.read("Microscope Practice"),
        points=GradeNumber.read("27.0"),
        max_points=GradeNumber.read("30.0"),
        average=GradeNumber.read("90.0"),
        status=GradeValue.read("Valid"),
        due=grade_drafts.DueText.read("09/24"),
        curve=GradeNumber.read(written["curve"]),
        bonus=GradeNumber.read(written["bonus"]),
        penalty=GradeNumber.read(written["penalty"]),
        weight=GradeNumber.read(written["weight"]),
        note=GradeValue.read(written["note"]),
        occurrence=1,
    )

    record = grade_routes.school_record(category, row)

    assert (record.lines, record.cues) == (lines, cues)


@pytest.mark.parametrize(
    ("average", "line"),
    [
        (GradeNumber.read("90.0"), "Average: 90.0"),
        (GradeNumber.read(""), "Average: left blank"),
        (GradeNumber.read("EX"), "Average: couldn't be read: EX"),
        (GradeNumber.not_captured(), "Average: not in the copy"),
    ],
)
def test_a_row_s_school_record_says_its_average_as_the_report_wrote_it_first(
    average: GradeNumber, line: str
) -> None:
    category = grade_drafts.GradeCategory(
        name=GradeValue.read("Labs"),
        weight=GradeNumber.read("25.0"),
        average=GradeNumber.read("83.8"),
        rows=(),
    )
    row = grade_drafts.GradeRow(
        assignment=GradeValue.read("Microscope Practice"),
        points=GradeNumber.read("27.0"),
        max_points=GradeNumber.read("30.0"),
        average=average,
        status=GradeValue.read("Valid"),
        due=grade_drafts.DueText.read("09/24"),
        curve=GradeNumber.read("0.0"),
        bonus=GradeNumber.read("0.0"),
        penalty=GradeNumber.read(""),
        weight=GradeNumber.read("1.0"),
        note=GradeValue.read(""),
        occurrence=1,
    )

    assert grade_routes.school_record(category, row).lines[:2] == [line, "Curve: 0.0"]


def test_no_family_grade_route_calls_a_model(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_model(*args: object, **kwargs: object) -> None:
        said = "a grade page called a model"
        raise AssertionError(said)

    monkeypatch.setattr(anthropic_client, "chat_model", no_model)
    monkeypatch.setattr(agent_graph, "chat_model", no_model)
    monkeypatch.setattr(anthropic_client.PinnedChatAnthropic, "invoke", no_model)
    monkeypatch.setattr(anthropic_client.PinnedChatAnthropic, "ainvoke", no_model)
    settings = fixture_settings(
        BLOSSOM_TODAY=PLAN_DATE.isoformat(),
        ANTHROPIC_API_KEY="not-a-key-and-never-sent",
        **files_in(tmp_path),
    )
    with at(settings) as browser:
        statuses = every_family_request(browser)
        no_line = browser.post(REVIEW, data={"report_text": NO_LINE}, headers=PAGE)

    assert statuses == ALLOWED
    assert no_line.status_code == 200


def test_no_paste_or_student_line_reaches_a_log_or_an_address(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    marked = REPORT.replace("Bramble, Wren", "Bramble, Sentinelwren").replace(
        "Seed Germination Log", "Sentinel Seed Log"
    )
    caplog.set_level(logging.DEBUG)
    with at(open_household(tmp_path)) as browser:
        answers = [
            browser.post(path, data={"report_text": marked}, headers=PAGE)
            for path in (REVIEW, EDIT)
        ]
        answers.append(browser.post(REVIEW, data={"report_text": "x" * 50_000}, headers=PAGE))

    assert "Sentinel" not in caplog.text
    assert all("location" not in answer.headers for answer in answers)


def test_a_line_that_matches_a_confirmed_form_is_shown_with_no_question(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        key = browser.app.state.grade_name_key  # type: ignore[attr-defined]
        draft = read_grade_report(REPORT).draft
        assert draft is not None
        save_grade(store_of(browser), draft, key=key)
        page = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE).text
    about = page.split('id="about-this-report"', 1)[1].split("</fieldset>", 1)[0]

    assert "Bramble, Wren" in about
    assert '<input type="hidden" name="identity" value="shown">' in about
    assert 'type="radio"' not in about
    assert "not_hers" not in about


STYLESHEET = pathlib.Path(grade_routes.__file__).parents[1] / "static" / "blossom.css"
TEMPLATES = STYLESHEET.parents[1] / "templates"
GRADE_REVIEW_RULE = (
    ".grade-review .choice {\n  min-width: 0;\n"
    "  padding-inline: clamp(0px, 13vw - 1rem, 1rem);\n}\n"
)
"""The grade review's rule for its fieldsets, pinned whole: a fieldset takes the page's width,
and its side padding gives way on a narrow screen with large text."""
IDENTITY_RULES = (
    ".grade-review .choice.identity label {\n  flex-wrap: wrap;\n}\n\n"
    ".grade-review .choice.identity label > span {\n  flex: 1 1 8rem;\n}\n"
)
"""The grade review's rules for its "Is this her?" choices, pinned whole: a choice's words go
under its radio when less than 8rem is left beside it."""
CARD_RULES = (
    ".grade-review .panel,\n.grade-review article,\n.grade-outcome,\n.grade-card {\n"
    "  margin-inline: min(0px, 13vw - 2.25rem);\n"
    "  padding-inline: clamp(0px, 13vw - 1rem, 1.6rem);\n}\n\n"
    "@media (max-width: 30rem) {\n"
    "  .grade-review .panel,\n  .grade-review article,\n  .grade-outcome,\n  .grade-card {\n"
    "    padding-inline: clamp(0px, 13vw - 1rem, 1.2rem);\n  }\n}\n"
)
"""The grade review's cards, the saved report's outcome, and the cards of Grades and class
details, pinned whole: on a narrow screen with large text, a card's side padding gives way and
the card reaches into the page's side margin, so a word of a class, category or assignment name
breaks only where the line can't hold it."""
SHARED_CARD_RULES = (
    "main {\n  max-width: 46rem;\n  margin: 0 auto;\n  padding: 0.5rem 1.25rem 3rem;\n}\n",
    "article,\n.panel {\n  background: var(--surface);\n  border: 1px solid var(--edge);\n"
    "  border-radius: var(--radius);\n  padding: 1.35rem 1.6rem;\n  margin-block: 1.1rem;\n",
    "  article,\n  .panel {\n    padding: 1.1rem 1.2rem;\n  }\n",
)
"""The page's side margin and the card insets every page shares, pinned as they stand: the
cards' rules above give way from these values and reach into this margin."""
SHARED_CHOICE_RULE = (
    ".choice {\n  margin: 0.75rem 0;\n  padding: 0.75rem 1rem;\n"
    "  border: 1px solid var(--field-edge);\n  border-radius: var(--radius-small);\n}\n"
)
"""The fieldset rule every review shares, pinned as it stands, so the grade review's width
fix stays in its own rule."""
GRADE_REVIEW_SELECTORS: Final[tuple[tuple[str, str | None], ...]] = (
    (".grade-review .choice", None),
    (".grade-review .choice.identity label", None),
    (".grade-review .choice.identity label > span", None),
    (".grade-review select", None),
    (".grade-review .panel, .grade-review article, .grade-outcome, .grade-card", None),
    (
        ".grade-review .panel, .grade-review article, .grade-outcome, .grade-card",
        "(max-width: 30rem)",
    ),
    (".grade-review + .return", None),
)
"""Every style rule of the stylesheet whose selector list holds the grade review's class name,
in the sheet's order: the selector list with its spaces folded, and the condition the rule
sits under, ``None`` for a rule that holds everywhere."""


def test_the_grade_review_s_own_rule_is_pinned_and_only_its_form_carries_its_class() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "grade-review" in page.read_text(encoding="utf-8")
    )

    # The list pins each rule whose selectors hold the class name, as the stylesheet's reader
    # yields it: a rule added, repeated, reworded, moved among the others or put under another
    # condition changes the list, and a comment changes nothing.
    named = tuple(
        (" ".join(rule.selectors.split()), rule.media)
        for rule in style_rules(css)
        if "grade-review" in rule.selectors
    )
    assert named == GRADE_REVIEW_SELECTORS
    assert css.count(GRADE_REVIEW_RULE) == 1
    assert css.count(IDENTITY_RULES) == 1
    assert css.count(CARD_RULES) == 1
    assert css.count(SHARED_CHOICE_RULE) == 1
    assert carriers == ["grade_review.html"]


RECORD_LINES_RULE = ".record-lines {\n  margin-top: 0;\n}\n"
"""The list in a school record's fold, pinned whole: on the review and on class details it
starts under its summary as far as its items sit apart."""
WAY_BACK_RULE = ".grade-review + .return {\n  margin-top: 1rem;\n}\n"
"""The way back under the review's closing buttons, pinned whole: its press area stays clear
of the buttons."""


def test_the_record_lines_rule_is_pinned_and_only_the_school_record_s_folds_carry_it() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "record-lines" in page.read_text(encoding="utf-8")
    )
    fold = re.compile(
        r'<details class="steps(?: update)?">\s*<summary>(School record|Category) details'
        r'[^\n]*</summary>\s*<ul class="record-lines">'
    )
    review = (TEMPLATES / "grade_review.html").read_text(encoding="utf-8")
    details = (TEMPLATES / "grade_class.html").read_text(encoding="utf-8")
    card = (TEMPLATES / "grade_result_card.html").read_text(encoding="utf-8")

    assert css.count("record-lines") == 1
    assert css.count(RECORD_LINES_RULE) == 1
    assert carriers == ["grade_class.html", "grade_result_card.html", "grade_review.html"]
    assert fold.findall(review) == ["School record"]
    assert review.count("record-lines") == 1
    assert fold.findall(card) == ["School record"]
    assert card.count("record-lines") == 1
    assert fold.findall(details) == ["Category"]
    assert details.count("record-lines") == 1


def test_the_review_s_closing_buttons_are_one_group_with_the_way_back_under_it(
    tmp_path: pathlib.Path,
) -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    page = reviewed(tmp_path)
    form, after = page.split('class="review-form grade-review">', 1)[1].split("</form>", 1)
    group = form.rsplit('<div class="actions">', 1)[1].split("</div>", 1)[0]

    assert css.count(WAY_BACK_RULE) == 1
    assert page.count('<div class="actions">') == 1
    assert re.findall(r"<button ([^>]*)>([^<]*)</button>", group) == [
        ('type="submit" class="primary"', "Save selected results"),
        (f'type="submit" class="secondary" formaction="{CHECK}"', "Check these answers"),
        ('type="submit" class="secondary" form="edit-text"', "Edit this text"),
    ]
    way_back = f'<p class="return"><a href="{ADD}">Paste a different report</a></p>'
    assert after.lstrip().startswith(way_back)


def test_the_outcome_card_s_rule_is_pinned_and_its_layout_lent_to_choices_a_page_sent() -> None:
    """The outcome card is the grade save's, and the screenshot review's save takes the same
    pattern: its outcome page, and the success panel on a review a save leaves open. What a
    page sent, shown when an earlier save took its report, reuses the card for its layout
    alone: those are the choices submitted, not proof of what the earlier save stored."""
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "grade-outcome" in page.read_text(encoding="utf-8")
    )

    assert css.count("grade-outcome") == 2
    assert css.count(CARD_RULES) == 1
    for shared in SHARED_CARD_RULES:
        assert css.count(shared) == 1, shared
    assert carriers == [
        "grade_retry.html",
        "grade_saved.html",
        "import_review.html",
        "import_said.html",
    ]
    outcome = '<section class="panel grade-outcome" aria-labelledby="outcome-heading">'
    for name in ("grade_saved.html", "import_said.html"):
        assert (TEMPLATES / name).read_text(encoding="utf-8").count(outcome) == 1
    review = (TEMPLATES / "import_review.html").read_text(encoding="utf-8")
    assert review.count('<div class="panel grade-outcome" role="status" id="done"') == 1
    sent = '<section class="panel grade-panel grade-outcome" aria-labelledby="sent-heading">'
    retry = (TEMPLATES / "grade_retry.html").read_text(encoding="utf-8")
    assert retry.count(sent) == 1


def test_the_cards_of_grades_and_class_details_share_the_grade_card_rule() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "grade-card" in page.read_text(encoding="utf-8")
    )

    assert css.count("grade-card") == 2
    assert css.count(CARD_RULES) == 1
    for shared in SHARED_CARD_RULES:
        assert css.count(shared) == 1, shared
    assert carriers == [
        "grade_homework_classes.html",
        "grade_result_card.html",
        "grade_result_homework.html",
        "grades.html",
    ]
    names = (TEMPLATES / "grade_homework_classes.html").read_text(encoding="utf-8")
    block = '<section class="panel grade-card" aria-labelledby="name-{{ loop.index }}">'
    assert names.count(block) == names.count("<section") == 1
    grades = (TEMPLATES / "grades.html").read_text(encoding="utf-8")
    card = '<section class="panel grade-card" aria-labelledby="class-{{ loop.index }}">'
    assert grades.count(card) == 1
    assert grades.count("<section") == 1
    card = (TEMPLATES / "grade_result_card.html").read_text(encoding="utf-8")
    assert card.count('<section class="panel grade-card">') == 1
    assert card.count("<section") == 1
    assert "<section" not in (TEMPLATES / "grade_class.html").read_text(encoding="utf-8")
    homework = (TEMPLATES / "grade_result_homework.html").read_text(encoding="utf-8")
    row = '<section class="panel grade-card" aria-labelledby="{{ row.label }}">'
    found = '<section class="panel grade-card" aria-labelledby="found-{{ row.number }}">'
    assert homework.count(row) == homework.count(found) == 1
    assert homework.count("<section") == 2


HOMEWORK_HEADING_LANDING = (
    '.list-heading:focus,\nh1#homework:focus,\n.assignment h2[tabindex="-1"]:focus,\n'
)
"""The result's homework heading among the places a press or a link lands on, pinned in the
landing rule's selector list as written. A page's heading narrows that cue's spread where it
reaches into the page's side margin, by a rule pinned with the page heading's rules."""


def test_the_result_s_homework_heading_and_its_search_s_found_heading_take_the_landing_rule() -> (
    None
):
    css = STYLESHEET.read_text(encoding="utf-8")
    page = (TEMPLATES / "grade_result_homework.html").read_text(encoding="utf-8")

    assert css.count(HOMEWORK_HEADING_LANDING) == 1
    assert css.count("h1#homework") == 2
    assert css.count("main > h1#homework:focus {") == 1
    assert page.count('<h1 id="homework" tabindex="-1">Home&shy;work for this result</h1>') == 1
    found = '<h2 class="list-heading" id="found" tabindex="-1">{{ found_heading }}</h2>'
    assert page.count(found) == page.count("list-heading") == 1


YEAR_RANGE_RULE = ".year-range {\n  display: inline-block;\n}\n"
"""A school-year range, pinned whole: one inline box, so a line takes it whole where it fits."""


JUMP_RULE = (
    "/* A link on a line of its own, as tall as a button: the jump at the top of an assignment's\n"
    "   details, past the instructions to her update; on a result's homework page, each other\n"
    "   result's title and the way from refused search words to their field; and on the\n"
    "   screenshot review, the way to the first question still to answer, and the ways between a\n"
    "   card's choices and what saving does with it. */\n"
    ".jump a {\n  display: inline-flex;\n  align-items: center;\n  min-height: 2.75rem;\n}\n"
)
"""The jump rule, pinned whole with what it covers: a link that stands alone as tall as a
button, its words at the size they have. The one other `.jump` in the sheet is the screenshot
review's rule that lets a card's title break, pinned with that page's rules."""


def test_the_jump_rule_is_pinned_and_the_result_s_homework_page_takes_it_for_two_links() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if 'class="jump"' in page.read_text(encoding="utf-8")
    )
    page = (TEMPLATES / "grade_result_homework.html").read_text(encoding="utf-8")
    other = (
        '<p class="jump"><a href="{{ other.address }}"><span class="authored-text">'
        "{{ other.title }}</span></a></p>"
    )
    review = '<p class="jump"><a href="#search-words">Review your search words</a></p>'

    assert css.count(".jump") == 2
    assert css.count(".import-review .jump a,\n") == 1
    assert css.count(JUMP_RULE) == 1
    assert carriers == [
        "grade_result_homework.html",
        "import_review.html",
        "student_assignment.html",
    ]
    assert page.count(other) == page.count(review) == 1
    assert page.count('class="jump"') == 2
    assert page.count('href="#search-words"') == 1


def test_the_year_range_rule_is_pinned_and_only_the_result_s_homework_page_carries_it() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "year-range" in page.read_text(encoding="utf-8")
    )
    page = (TEMPLATES / "grade_result_homework.html").read_text(encoding="utf-8")

    assert css.count("year-range") == 1
    assert css.count(YEAR_RANGE_RULE) == 1
    assert carriers == ["grade_result_homework.html"]
    assert page.count('<span class="year-range">{{ year }}</span>') == 1
    assert page.count('<span class="year-range">{{ line.keep }}</span>') == 1
    assert page.count('<span class="year-range">{{ other.year }}</span>') == 1
    assert page.count("year-range") == 3


CARD_TITLE_RULE = ".card-title {\n  font-size: 1.3rem;\n  margin: 0 0 0.6rem;\n}\n"
"""A grade card's title, pinned whole: a heading under a section's heading keeps its level and
takes the size and spacing a week card's title has."""
CARD_TITLE_LANDING = (
    '.assignment h2[tabindex="-1"]:focus,\n.card-title[tabindex="-1"]:focus,\n',
    '.assignment h2[tabindex="-1"],\n.card-title[tabindex="-1"] {\n'
    "  scroll-margin-top: 3.25rem;\n}\n",
)
"""A result's title that takes the focus, pinned beside a week card's title in the two rules
they share: the selectors of the arrival cue, and the room a link leaves above the title."""
WEEK_CARD_RULES = (
    "h2 {\n  font-size: 1.3rem;\n  font-weight: 600;\n  color: var(--blue-action);\n"
    "  margin: 0 0 0.6rem;\n}\n",
    "h3 {\n  font-size: 1.15rem;\n  font-weight: 600;\n  color: var(--text-strong);\n"
    "  margin: 0.25rem 0 0.35rem;\n}\n",
    "article h2 {\n  margin-top: 0;\n  color: var(--text-strong);\n}\n",
    ".course {\n  margin: 0 0 0.1rem;\n  font-family: var(--font-display);\n"
    "  font-size: 0.78rem;\n  font-weight: 700;\n  letter-spacing: 0.1em;\n"
    "  text-transform: uppercase;\n  color: var(--rose-ink);\n}\n",
    ".due {\n  margin: 0.15rem 0 0.35rem;\n  color: var(--text-strong);\n  font-weight: 600;\n}\n",
    ".due .source {\n  display: inline;\n  margin: 0 0 0 0.75rem;\n  font-weight: 400;\n}\n",
    ".source {\n  margin: 0.35rem 0 0;\n  color: var(--text-soft);\n  font-size: 0.92rem;\n}\n",
    ".effect {\n  margin: 0.5rem 0;\n}\n",
    ".update {\n  margin-top: 0.6rem;\n  padding-top: 0.6rem;\n"
    "  border-top: 1px solid var(--edge);\n}\n",
)
"""The week card's rules a grade card is drawn with, pinned as they stand: its title's size,
weight and color, its kicker, its due line and the quieter phrase beside it, its ordinary and
quiet lines, and the rule above its last section."""
RESULT_CARD = """  <section class="panel grade-card">
    <p class="{{ 'course' if item.category_reported else 'source' }}"><span class="authored-text">{{ item.category }}</span></p>
    <h{{ level }} class="card-title" id="{{ result_id }}" tabindex="-1"><span class="authored-text">{{ item.title }}</span></h{{ level }}>
    <p class="due">{{ item.due }} <span class="source">{{ item.status }}</span></p>
    <p class="effect">{{ item.score }}</p>
    {% for line in item.showing %}
      <p class="source">{{ line }}</p>
    {% endfor %}
    {%- if way %}
      {%- if way.linked %}
    <p>{% if way.linked.authored %}<span class="authored-text">{{ way.linked.text }}</span>{% else %}{{ way.linked.text }}{% endif %}</p>
      {%- endif %}
      {%- if way.waits %}
    <p class="source">{{ way.waits }}</p>
      {%- endif %}
    <p class="details-link"><a class="assignment-link" href="{{ way.address }}" aria-label="{{ way.label }}">Homework for this result</a></p>
    {%- endif %}
    {%- if ask %}
    <p class="details-link"><a class="assignment-link" href="{{ ask }}" aria-label="Ask a parent about this result: {{ item.title }}">Ask a parent about this result</a></p>
    {%- endif %}
    <details class="steps update">
"""  # noqa: E501
"""A result's card on class details and a result's homework page, pinned as written, in the
week card's order: the category as the kicker when the school reported it and as a quiet line
when it didn't, the title, a heading of the level the page gives, which carries the result's
ID and takes the focus so a link can land on it, the due line with the gradebook status as its
quieter phrase, the score, where it was last shown, a parent's way in with the quiet line for a
result that waits just before it, her way to ask a parent about it, and the school record
details under the card's rule."""
REVIEW_ROW = (
    "              <p class=\"{{ 'course' if shown.category.name.presence.name == 'REPORTED' "
    'else \'source\' }}">{{ cell(shown.category.name, "Category name") }}</p>\n'
    '              <h3 class="card-title"><span class="authored-text">'
    '{{ cell(row.assignment, "Assignment") }}</span></h3>\n'
)
"""A result row of the review, pinned as written: its category as the week card's kicker when
the school reported it and as a quiet line when it didn't, and its title in the week card's
size."""


def test_a_grade_card_is_drawn_with_the_week_card_s_parts_and_one_rule_for_its_title() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "card-title" in page.read_text(encoding="utf-8")
    )

    assert css.count("card-title") == 3
    assert css.count(CARD_TITLE_RULE) == 1
    for shared in CARD_TITLE_LANDING:
        assert css.count(shared) == 1, shared
    for shared in WEEK_CARD_RULES:
        assert css.count(shared) == 1, shared
    assert carriers == [
        "grade_result_card.html",
        "grade_result_homework.html",
        "grade_review.html",
    ]
    card = (TEMPLATES / "grade_result_card.html").read_text(encoding="utf-8")
    assert card.count(RESULT_CARD) == 1
    assert card.count("card-title") == 1
    homework = (TEMPLATES / "grade_result_homework.html").read_text(encoding="utf-8")
    assert homework.count('<h2 class="card-title" id="homework-{{ row.number }}">') == 1
    assert homework.count('<h3 class="card-title" id="found-{{ row.number }}">') == 1
    assert homework.count("card-title") == 2
    review = (TEMPLATES / "grade_review.html").read_text(encoding="utf-8")
    assert review.count(REVIEW_ROW) == 1
    assert review.count("card-title") == 1
    week = (TEMPLATES / "student_card.html").read_text(encoding="utf-8")
    assert week.count('<p class="course">{{ assignment.course }}</p>') == 1
    facts = (TEMPLATES / "student_card_facts.html").read_text(encoding="utf-8")
    assert facts.count('<p class="due">') == 1
    assert (
        facts.count(
            '<span class="source">{{ assignment.source_label|replace("Your report", '
            'her_label|capitalize)|replace("your report", her_label) }}</span>'
        )
        == 1
    )
    update = (TEMPLATES / "student_update.html").read_text(encoding="utf-8")
    assert update.count('<div class="update">') == 1


HEADING_RULE = ".grade-heading {\n  margin-inline: clamp(-0.95rem, 26vw - 4.5rem, 0px);\n}\n"
"""Class details' headings, pinned whole: on a narrow screen with large text, a heading reaches
into the page's side margin until it is 0.3rem from the screen's edge, so a word of a class's
name breaks only where the whole line can't hold it."""
SHARED_HEADING_RULES = (
    "h1 {\n  font-size: 2.1rem;\n  font-weight: 700;\n  color: var(--blue-action);\n"
    "  margin: 0.75rem 0 0.25rem;\n  letter-spacing: 0.01em;\n}\n",
    "h2 {\n  font-size: 1.3rem;\n  font-weight: 600;\n  color: var(--blue-action);\n"
    "  margin: 0 0 0.6rem;\n}\n",
    SHARED_CARD_RULES[0],
)
"""The headings' own rules and the page's side margin, pinned as they stand: the headings' rule
above replaces their side margins of nothing and reaches into this margin."""


def test_the_class_details_headings_rule_is_pinned_and_only_its_headings_carry_it() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "grade-heading" in page.read_text(encoding="utf-8")
    )

    assert css.count("grade-heading") == 1
    assert css.count(HEADING_RULE) == 1
    for shared in SHARED_HEADING_RULES:
        assert css.count(shared) == 1, shared
    assert carriers == ["grade_class.html"]
    page = (TEMPLATES / "grade_class.html").read_text(encoding="utf-8")
    named = '<h1 class="grade-heading"><span class="authored-text">{{ name }}</span></h1>'
    assert page.count(named) == 1
    assert page.count('<h2 class="grade-heading">') == 3
    assert page.count("<h2") == 3


MAKE_CURRENT_RULE = (
    "button.make-current {\n"
    "  padding-inline: clamp(0px, 13vw - 1rem, 1.35rem);\n"
    "  overflow-wrap: anywhere;\n"
    "}\n\n"
    "@media (max-width: 30rem) {\n"
    "  button.make-current {\n"
    "    flex: 1 1 100%;\n"
    "    border-radius: var(--radius);\n"
    "  }\n"
    "}\n"
)
"""The parent's choice of the household's current term, pinned whole: on a narrow screen the
button takes the whole line with a card's corners, with large text its side padding gives way,
and only a word wider than the whole line breaks."""
SHARED_BUTTON_RULES = (
    ".actions {\n  display: flex;\n  gap: 0.6rem;\n  flex-wrap: wrap;\n}\n",
    "button {\n  font: inherit;\n  font-family: var(--font-display);\n  font-weight: 700;\n"
    "  min-height: 2.75rem;\n  padding: 0.6rem 1.35rem;\n",
)
"""The row of actions and the button every page shares, pinned as they stand: the choice's rule
above gives way from their padding and keeps their 44 pixel height."""


def test_the_current_term_choice_s_rule_is_pinned_and_only_grades_carries_it() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "make-current" in page.read_text(encoding="utf-8")
    )

    assert css.count("make-current") == 2
    assert css.count(MAKE_CURRENT_RULE) == 1
    for shared in SHARED_BUTTON_RULES:
        assert css.count(shared) == 1, shared
    assert carriers == ["grades.html"]
    page = (TEMPLATES / "grades.html").read_text(encoding="utf-8")
    button = (
        '<button type="submit" class="secondary make-current">'
        "Use {{ make_current.named }} as the household's current term</button>"
    )
    assert page.count(button) == 1


TERM_CONTROLS_RULES = (
    ".term-controls {\n"
    "  display: flex;\n"
    "  flex-direction: column;\n"
    "  gap: 0.625rem;\n"
    "  margin-block-end: 1.5rem;\n"
    "}\n\n"
    ".term-controls > .note {\n"
    "  margin: 0;\n"
    "  overflow-wrap: anywhere;\n"
    "}\n\n"
    ".term-switch,\n"
    ".term-chooser {\n"
    "  display: flex;\n"
    "  flex-wrap: wrap;\n"
    "  gap: 0.625rem;\n"
    "}\n\n"
    ".term-chooser {\n"
    "  align-items: flex-end;\n"
    "}\n\n"
    ".term-chooser .field {\n"
    "  display: flex;\n"
    "  flex-direction: column;\n"
    "  gap: 0.3rem;\n"
    "  min-width: 0;\n"
    "  max-width: 100%;\n"
    "}\n\n"
    ".term-chooser select {\n"
    "  height: max(2.75rem, 2.125em);\n"
    "  min-height: fit-content;\n"
    "  min-height: calc-size(fit-content, size + 1.1rem);\n"
    "  padding-block: 0;\n"
    "  overflow: hidden;\n"
    "}\n\n"
    "@media (max-width: 30rem) {\n"
    "  .term-switch > form {\n"
    "    flex: 1 1 100%;\n"
    "  }\n"
    "}\n"
)
"""The term controls at the top of Grades, pinned whole: one column of the sentence, the row of
the other term's actions and the chooser, 10 pixels apart at ordinary text size and 24 pixels
above the term's heading; a word of the sentence wider than its line breaks; the chooser's label
over its list, with Show beside the list where both fit and 10 pixels from it where they wrap;
the list at least 44 pixels tall at ordinary text size and at least 2.125 times the text size the
page gives it, with no padding above or below its text, which leaves room for marks above and
below the letters, and with a name longer than the list kept inside it; on a narrow screen each
of the other term's actions on a line of its own, so the parent's choice fills its line whatever
its length."""
TERM_CONTROL_CLASSES = ("term-controls", "term-switch", "term-chooser")


def test_the_term_controls_rules_are_pinned_and_only_grades_carries_them() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    pages = {page.name: page.read_text(encoding="utf-8") for page in TEMPLATES.glob("*.html")}

    assert css.count(TERM_CONTROLS_RULES) == 1
    assert css.count("term-controls") == 2
    assert css.count("term-switch") == 2
    assert css.count("term-chooser") == 4
    for name in TERM_CONTROL_CLASSES:
        assert sorted(page for page, text in pages.items() if name in text) == ["grades.html"]
        assert pages["grades.html"].count(name) == 1, name


TERM_CONTROLS_OPEN = '<div class="term-controls">'
TERM_CONTROL_PARTS = re.compile(
    r'(<p class="note">)|(<div class="term-switch">)|(<form class="term-chooser")[^>]*>'
    r'|(<select id="term-view")|<button [^>]*>([^<]*)</button>|(</div>)'
)
"""The parts of the term controls a test follows: the sentence, the opening of the other term's
row, the chooser's form and its list, each button by its words, and the end of each wrapper."""


def term_controls(page: str) -> list[str]:
    """The term controls of a rendered Grades page in page order, each part by its tag or a
    button by its words, from the one opening of the block to the heading of the term shown."""
    assert page.count(TERM_CONTROLS_OPEN) == 1
    block = page.split(TERM_CONTROLS_OPEN, 1)[1].split("<h2>", 1)[0]
    return [
        next(part for part in found.groups() if part)
        for found in TERM_CONTROL_PARTS.finditer(block)
    ]


def test_the_term_controls_keep_their_order_in_one_block_above_the_term_s_heading(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        hers_current = browser.get(HER_GRADES, headers=PAGE).text
        theirs_current = browser.get(GRADES, headers=PAGE).text
        browser.post(HER_VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        browser.post(VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        hers_other = browser.get(HER_GRADES, headers=PAGE).text
        theirs_other = browser.get(GRADES, headers=PAGE).text

    chooser = ['<form class="term-chooser"', '<select id="term-view"', "</div>", "Show", "</div>"]
    switch = ['<p class="note">', '<div class="term-switch">', "Show the current term", "</div>"]
    choice = ["Use T2 · 2026-2027 as the household's current term", "</div>"]
    assert term_controls(hers_current) == [*chooser, "</div>"]
    assert term_controls(theirs_current) == [*chooser, "</div>"]
    assert term_controls(hers_other) == [*switch, "</div>", *chooser, "</div>"]
    assert term_controls(theirs_other) == [*switch, *choice, "</div>", *chooser, "</div>"]
    for page in (hers_current, theirs_current, hers_other, theirs_other):
        assert page.index("<h1>Grades</h1>") < page.index(TERM_CONTROLS_OPEN)
        assert page.index(TERM_CONTROLS_OPEN) < page.index("<h2>")


@pytest.mark.parametrize("route", [HER_GRADES, GRADES], ids=["hers", "a parent's"])
@pytest.mark.parametrize("one_term", [False, True], ids=["no term", "one current term"])
def test_grades_with_no_other_term_to_show_have_no_term_controls(
    one_term: bool, route: str, tmp_path: pathlib.Path
) -> None:
    """With nothing to choose, the page has no empty block and so no space held for one."""
    with at(open_household(tmp_path)) as browser:
        if one_term:
            seeded(browser, FIRST_TERM)
        page = browser.get(route, headers=PAGE)

    assert page.status_code == 200
    assert "<h1>Grades</h1>" in page.text
    assert ("<h2>T1 · 2026-2027</h2>" in page.text) is one_term
    assert [name for name in TERM_CONTROL_CLASSES if name in page.text] == []


@pytest.mark.parametrize(
    ("route", "view"), [(HER_GRADES, HER_VIEW), (GRADES, VIEW)], ids=["hers", "a parent's"]
)
def test_a_shown_term_not_on_record_keeps_the_way_back_with_no_list(
    route: str, view: str, tmp_path: pathlib.Path
) -> None:
    """A household's typed current term has no report, a reader shows it, and a parent then makes
    the one reported term current: one term is left to list, and the reader still has the
    sentence and the button that shows the current term."""
    with at(open_household(tmp_path)) as browser:
        form = answered(
            review_page(browser), setup="other", setup_year="2026-2027", setup_term="Fall"
        )
        saved = browser.post(SAVE, data=form, headers=PAGE)
        shown = browser.post(view, data={"view": "2026-2027 Fall"}, headers=PAGE)
        moved = browser.post(
            CURRENT_TERM, data={"shown": "2026-2027 Fall", "term": "2026-2027 T1"}, headers=PAGE
        )
        page = browser.get(route, headers=PAGE)

    assert [saved.status_code, shown.status_code, moved.status_code] == [303, 303, 303]
    assert page.status_code == 200
    assert (
        "Showing Fall · 2026-2027. Your household's current term in Blossom is T1 · 2026-2027."
        in words(page.text)
    )
    assert term_controls(page.text) == [
        '<p class="note">',
        '<div class="term-switch">',
        "Show the current term",
        "</div>",
        "</div>",
        "</div>",
    ]


GRADE_PANEL_RULE = (
    ".grade-panel .decision button {\n"
    "  padding-inline: clamp(0px, 13vw - 1rem, 1.35rem);\n"
    "  overflow-wrap: normal;\n"
    "}\n"
)
"""The paste and retry pages' one rule, pinned whole: their buttons' side padding gives way on
a narrow screen with large text, and their words, the page's own, stay whole."""


def test_the_grade_panel_rule_is_pinned_and_only_the_paste_and_retry_panels_carry_it() -> None:
    css = STYLESHEET.read_text(encoding="utf-8")
    carriers = sorted(
        page.name
        for page in TEMPLATES.glob("*.html")
        if "grade-panel" in page.read_text(encoding="utf-8")
    )

    assert css.count("grade-panel") == 1
    assert css.count(GRADE_PANEL_RULE) == 1
    assert carriers == ["grade_add.html", "grade_retry.html"]
    for carrier in carriers:
        page = (TEMPLATES / carrier).read_text(encoding="utf-8")
        assert page.count('<section class="panel grade-panel">') == 1


GRADE_SELECTS_RULE = (
    ".grade-review select {\n  appearance: base-select;\n  overflow-wrap: anywhere;\n}\n"
)
"""The grade review's rule for its selects, pinned whole: where the browser offers the
customizable select, the chosen value wraps, at every width."""
GRADE_SELECT_CHECK = (
    "A rule that can reach a select of the grade review changed or appeared. Check the review "
    "in a browser with its longest choice chosen, at 320, 375 and 414 px with 200% text and at "
    "1280 px, and in a browser without the customizable select: the whole chosen name shows, "
    "nothing scrolls sideways, the select is at least 44 px tall and its focus outline shows. "
    "Then copy the rules found into GRADE_SELECT_RULES."
)
GRADE_SELECT_RULES: tuple[str, ...] = (
    '@font-face { font-family: "Quicksand"; src: '
    'url("/static/fonts/Quicksand-Variable.ttf") format("truetype"); font-weight: 300 700; '
    "font-style: normal; font-display: swap }",
    '@font-face { font-family: "Outfit"; src: url("/static/fonts/Outfit-Variable.ttf") '
    'format("truetype"); font-weight: 300 700; font-style: normal; font-display: swap }',
    ":root { --canvas: #fdf5f7; --rule: rgba(155, 184, 211, 0.1); --blue-action: #4c7193; "
    "--text: #4a5c6f; --surface: rgba(255, 255, 255, 0.6); --surface-strong: rgba(255, "
    "255, 255, 0.82); --edge: rgba(155, 184, 211, 0.28); --shadow: 0 8px 24px rgba(155, "
    "184, 211, 0.15); --rose-ink: #96505f; --radius: 16px; --radius-small: 12px; "
    '--font-body: "Outfit", "Rubik", "Quicksand", system-ui, sans-serif }',
    "* { box-sizing: border-box }",
    "html { color-scheme: light }",
    "body { margin: 0; min-height: 100vh; font-family: var(--font-body); font-weight: 400; "
    "color: var(--text); line-height: 1.6; background: repeating-linear-gradient(to "
    "bottom, transparent 0 2rem, var(--rule) 2rem calc(2rem + 1px)), var(--canvas) }",
    "main { max-width: 46rem; margin: 0 auto; padding: 0.5rem 1.25rem 3rem }",
    "section { margin-block: 2rem }",
    "article, .panel { background: var(--surface); border: 1px solid var(--edge); "
    "border-radius: var(--radius); padding: 1.35rem 1.6rem; margin-block: 1.1rem; "
    "box-shadow: var(--shadow); backdrop-filter: blur(8px) }",
    "input:focus-visible, textarea:focus-visible, select:focus-visible, "
    "button:focus-visible, a:focus-visible, summary:focus-visible { outline: 3px solid "
    "var(--blue-action); outline-offset: 2px }",
    "@media (max-width: 30rem) / article, .panel { padding: 1.1rem 1.2rem }",
    "textarea, select { font: inherit; font-family: var(--font-body); color: var(--text); "
    "padding: 0.55rem 0.85rem; border: 1px solid var(--edge); border-radius: "
    "var(--radius-small); background: var(--surface-strong) }",
    "select { min-height: 2.75rem }",
    ":root { --field-edge: #6b7d90 }",
    'input[type="text"], input[type="date"], input[type="password"], textarea, select { '
    "border-color: var(--field-edge); min-width: 0; max-width: 100% }",
    'input[aria-invalid="true"], textarea[aria-invalid="true"], '
    'select[aria-invalid="true"] { border-color: var(--rose-ink); border-width: 2px }',
    ".choice { margin: 0.75rem 0; padding: 0.75rem 1rem; border: 1px solid "
    "var(--field-edge); border-radius: var(--radius-small) }",
    ".grade-review .choice { min-width: 0; padding-inline: clamp(0px, 13vw - 1rem, 1rem) }",
    ".grade-review select { appearance: base-select; overflow-wrap: anywhere }",
    ".grade-review .panel, .grade-review article, .grade-outcome, .grade-card { "
    "margin-inline: min(0px, 13vw - 2.25rem); padding-inline: clamp(0px, 13vw - 1rem, 1.6rem) }",
    "@media (max-width: 30rem) / .grade-review .panel, .grade-review article, "
    ".grade-outcome, .grade-card { padding-inline: clamp(0px, 13vw - 1rem, 1.2rem) }",
    "main.wide { max-width: 46rem }",
    "@media (min-width: 72rem) / main.wide { max-width: 72rem }",
    "@media (min-width: 72rem) / main.wide .review-form { display: grid; "
    "grid-template-columns: minmax(0, 46rem) minmax(16rem, 22rem); gap: 0 2rem; "
    "align-items: start }",
)
"""Every rule that can reach a select of the grade review or an element above it, with the
custom properties it uses and the font faces, as the stylesheet writes them: what the selects
were checked with in a browser."""


def select_chains(page: str) -> set[Chain]:
    """Each select of a page and every element above it, as tag, classes and id."""
    return {
        tuple(
            (one.tag, one.classes, one.attributes.get("id"))
            for one in [select, *select.ancestors()]
        )
        for select in elements_of(page)
        if select.tag == "select"
    }


def check_grade_select_rules(css: str, chains: set[Chain]) -> None:
    assert rules_reaching(css, *chains) == list(GRADE_SELECT_RULES), GRADE_SELECT_CHECK


def test_the_rules_that_reach_the_grade_review_s_selects_are_the_checked_ones(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every state of the review is styled by the one stylesheet and nothing inline, and the
    rules that can reach its selects are the ones they were checked with."""
    chains: set[Chain] = set()
    for state, page in every_review_state(tmp_path, monkeypatch).items():
        chains |= select_chains(page)
        assert "<style" not in page.lower(), state
        assert ' style="' not in page, state
    css = STYLESHEET.read_text(encoding="utf-8")

    assert {chain[0][2] for chain in chains} >= {"first-month", "choose-5", "choose-6"}
    assert css.count(GRADE_SELECTS_RULE) == 1
    check_grade_select_rules(css, chains)


def one_list(tmp_path: pathlib.Path) -> set[Chain]:
    """The selects of a review whose row offers saved results to choose from."""
    with at(open_household(tmp_path)) as browser:
        first_saved(browser)
        return select_chains(review_page(browser, UNRELATED))


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda css: css.replace(GRADE_SELECTS_RULE, ""), id="no-rule"),
        pytest.param(
            lambda css: css.replace(
                GRADE_SELECTS_RULE, GRADE_SELECTS_RULE.replace("base-select", "auto")
            ),
            id="native",
        ),
        pytest.param(
            lambda css: css.replace(
                GRADE_SELECTS_RULE, GRADE_SELECTS_RULE.replace("anywhere", "normal")
            ),
            id="long-word-kept",
        ),
        pytest.param(
            lambda css: css.replace(
                GRADE_SELECTS_RULE, "@media (max-width: 30rem) {\n" + GRADE_SELECTS_RULE + "}\n"
            ),
            id="narrow-only",
        ),
        pytest.param(
            lambda css: css + "\n.grade-review select { white-space: nowrap; }\n", id="nowrap"
        ),
        pytest.param(
            lambda css: css + "\n.grade-review .choice { white-space: nowrap; }\n",
            id="nowrap-above",
        ),
        pytest.param(lambda css: css + "\nselect { max-width: none; }\n", id="every-select"),
    ],
)
def test_a_rule_that_can_reach_a_grade_select_fails_the_check(
    tmp_path: pathlib.Path, edit: Callable[[str], str]
) -> None:
    chains = one_list(tmp_path)
    with pytest.raises(AssertionError):
        check_grade_select_rules(edit(STYLESHEET.read_text(encoding="utf-8")), chains)


def test_a_rule_for_another_page_s_select_passes_the_grade_select_check(
    tmp_path: pathlib.Path,
) -> None:
    css = STYLESHEET.read_text(encoding="utf-8") + "\n.adding-note select { color: red; }\n"
    check_grade_select_rules(css, one_list(tmp_path))


# ------------------------------------------------------------- the save, the check, the outcome


def review_page(browser: TestClient, text: str = REPORT) -> str:
    answer = browser.post(REVIEW, data={"report_text": text}, headers=PAGE)
    assert answer.status_code == 200, answer.text
    return answer.text


def answered(page: str, **more: str) -> dict[str, str]:
    """The review's form as sent with "Yes, this is her name" chosen, and ``more``."""
    return {**sent_from(page), "identity": "hers", **more}


def unticked(form: dict[str, str], *keep: str) -> dict[str, str]:
    """``form`` with every box unticked but the positions ``keep`` names."""
    return {
        name: value
        for name, value in form.items()
        if not name.startswith("select.") or name.removeprefix("select.") in keep
    }


def outcome_of(browser: TestClient, form: dict[str, str]) -> tuple[str, str]:
    """Where saving ``form`` lands, and the words of the outcome it lands on."""
    saved = browser.post(SAVE, data=form, headers=PAGE)
    assert saved.status_code == 303, saved.text
    location = saved.headers["location"]
    assert location.startswith("/parent/grades/saved/acceptance-")
    page = browser.get(location, headers=PAGE)
    assert page.status_code == 200, page.text
    return location, words(page.text)


def test_a_save_from_the_review_lands_on_its_outcome_by_its_acceptance_id(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser))
        location, said = outcome_of(browser, form)

    assert location == SAVED.format(acceptance_id=form["acceptance_id"])
    assert "Saved. 9 added." in said
    assert "Biology" in said
    assert "T1 · 2026-2027" in said
    assert "Her name was confirmed with this report." in said
    assert "Nothing was saved" not in said


def test_an_outcome_links_its_class_details_and_grades(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        saved = browser.post(SAVE, data=answered(review_page(browser)), headers=PAGE)
        outcome = browser.get(saved.headers["location"], headers=PAGE)
        class_id = capture_class(store_of(browser), FIRST_TERM)
        details = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    link = f'<a href="{CLASS_AT.format(class_id=class_id, n=1)}"><span class="authored-text">See'
    assert link in outcome.text
    assert "See Biology" in words(outcome.text)
    assert f'<a href="{GRADES}">Grades</a></p>' in outcome.text
    assert details.status_code == 200


def test_a_save_that_records_only_the_acceptance_never_says_nothing_was_saved(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        form = unticked(answered(review_page(browser)))
        _, said = outcome_of(browser, form)

    assert grade_routes.NO_VALUES_CHANGED in said
    assert "Saved." not in said
    assert "Nothing was saved" not in said
    assert "Biology" in said


def test_a_resent_save_returns_its_outcome_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        first = browser.post(SAVE, data=form, headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        again = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert again.status_code == 303
    assert again.headers["location"] == first.headers["location"]
    assert after == before


def test_a_resent_save_with_rows_that_save_left_out_says_so(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        browser.post(SAVE, data=unticked(form, "0"), headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        again = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert again.status_code == 200
    assert escape(grade_routes.SAVED_ELSEWHERE) in again.text
    assert problem_said(again.text) == (
        "This report was saved from another page or tab. Your text is kept. Check the answers "
        "again. See what was saved"
    )
    assert escape(grade_routes.LEFT_OUT) in again.text
    assert 'name="select.1" value="1" checked' in again.text
    assert whole_form(again.text, SAVE)["acceptance_id"] != form["acceptance_id"]
    assert after == before


def test_a_save_with_no_answer_about_the_name_keeps_everything_and_writes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = {**sent_from(review_page(browser)), "class_name": "Bio Lab"}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422
    assert escape(grade_routes.ANSWER_THE_NAME) in answer.text
    kept = whole_form(answer.text, SAVE)
    assert kept["acceptance_id"] == form["acceptance_id"]
    assert kept["class_name"] == "Bio Lab"
    assert "identity" not in kept
    assert after == before


def test_not_hers_ends_the_import_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser), identity="not_hers")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 200
    assert escape(grade_routes.NOT_HERS) in answer.text
    assert 'name="report_text"' not in answer.text
    assert after == before


@pytest.mark.parametrize(("field", "label"), [("class_name", "class name"), ("setup_term", "term")])
def test_a_label_over_its_limit_is_named_and_nothing_is_saved(
    field: str, label: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    long = "B" * 61 if field == "class_name" else "T" * 21
    with at(settings) as browser:
        form = answered(review_page(browser), **{field: long})
        if field == "setup_term":
            form.update(setup="other", setup_year="2026-2027")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422
    assert f"The {label} is longer than its limit" in words(answer.text)
    assert whole_form(answer.text, SAVE)[field] == long
    assert after == before


def test_a_changed_text_returns_the_review_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        changed = form["report_text"].replace("| 7.0 ", "| 8.0 ")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data={**form, "report_text": changed}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert changed != form["report_text"]
    assert answer.status_code == 409
    assert escape(grade_routes.TEXT_CHANGED) in answer.text
    assert after == before


def two_tabs(browser: TestClient) -> tuple[dict[str, str], dict[str, str]]:
    """Two pages for the same class and term after a first save of its term grade alone."""
    browser.post(SAVE, data=unticked(answered(review_page(browser)), "0"), headers=PAGE)
    one_tab = {**sent_from(review_page(browser)), "identity": "shown"}
    another_tab = {**sent_from(review_page(browser)), "identity": "shown"}
    return one_tab, another_tab


def test_a_check_after_another_tab_s_save_says_so_and_leaves_the_next_save_protected(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        one_tab, another_tab = two_tabs(browser)
        assert browser.post(SAVE, data=one_tab, headers=PAGE).status_code == 303
        before = closed_world([database(settings)], leaving_out=())
        checked = browser.post(CHECK, data=another_tab, headers=PAGE)
        between = closed_world([database(settings)], leaving_out=())
        saved = browser.post(SAVE, data=another_tab, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert checked.status_code == 409
    assert escape(grade_routes.CHANGED_WHILE_REVIEWING) in checked.text
    assert problem_said(checked.text) == (
        "These grades changed while you were reviewing. Nothing was saved. Check the review "
        "again. Your text is kept. Check the answers again."
    )
    assert "select." not in " ".join(sent_from(checked.text))
    assert between == before
    assert saved.status_code == 409
    assert escape(grade_routes.CHANGED_WHILE_REVIEWING) in saved.text
    assert after == before


def test_a_check_of_a_current_page_keeps_its_id_and_revision_and_writes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser), class_name="Bio Lab")
        before = closed_world([database(settings)], leaving_out=())
        checked = browser.post(CHECK, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())
        kept = sent_from(checked.text)
        saved = browser.post(SAVE, data=kept, headers=PAGE)

    assert checked.status_code == 200
    assert (kept["acceptance_id"], kept["revision"]) == (form["acceptance_id"], form["revision"])
    assert (kept["identity"], kept["class_name"]) == ("hers", "Bio Lab")
    assert after == before
    assert saved.status_code == 303


def test_a_check_of_a_saved_page_says_it_was_saved_and_links_its_outcome(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        saved = browser.post(SAVE, data=form, headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        checked = browser.post(CHECK, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert checked.status_code == 200
    assert escape(grade_routes.SAVED_ELSEWHERE) in checked.text
    assert f'href="{saved.headers["location"]}"' in checked.text
    assert after == before


@pytest.mark.parametrize("acceptance_id", ["not-an-id", UNKNOWN, "acceptance-" + "g" * 32])
def test_an_outcome_not_on_record_says_so(acceptance_id: str, tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        answer = browser.get(SAVED.format(acceptance_id=acceptance_id), headers=PAGE)

    assert answer.status_code == 404
    assert escape(grade_routes.NOT_ON_RECORD) in answer.text
    assert f'href="{ADD}"' in answer.text


def test_an_outcome_whose_class_and_term_were_deleted_is_not_on_record(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        saved = browser.post(SAVE, data=answered(review_page(browser)), headers=PAGE)
        store = store_of(browser)
        (class_id,) = store._connection.execute("SELECT class_id FROM grade_classes").fetchone()
        (revision,) = store._connection.execute(
            "SELECT revision FROM grade_scope_revisions"
        ).fetchone()
        store.delete_class_term(class_id, "T1", revision=revision, role="household")
        answer = browser.get(saved.headers["location"], headers=PAGE)

    assert answer.status_code == 404
    assert escape(grade_routes.NOT_ON_RECORD) in answer.text


def test_a_recorded_outcome_answers_only_where_a_fresh_request_would(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        location = browser.post(SAVE, data=form, headers=PAGE).headers["location"]
    with at(settings, client="192.0.2.10") as elsewhere:
        read = elsewhere.get(location, headers=PAGE)
        resent = elsewhere.post(SAVE, data=form, headers=PAGE)
    with at(settings, host="blossom.example") as renamed:
        renamed_read = renamed.get(location, headers=PAGE)

    for answer in (read, resent, renamed_read):
        assert answer.status_code == 403
        assert "9 added" not in answer.text
        assert "location" not in answer.headers


def test_with_sign_in_on_her_sign_in_and_no_sign_in_get_no_recorded_outcome(
    tmp_path: pathlib.Path,
) -> None:
    settings = signed_in_household(tmp_path)
    with at(settings, host="testserver") as browser:
        signed_in(browser, THEIRS)
        form = answered(review_page(browser))
        location = browser.post(SAVE, data=form, headers=PAGE).headers["location"]
    with at(settings, host="testserver") as hers:
        signed_in(hers, HERS)
        her_read = hers.get(location, headers=PAGE)
    with at(settings, host="testserver") as nobody:
        nobody_read = nobody.get(location, headers=PAGE)

    assert her_read.status_code == 403
    assert "9 added" not in her_read.text
    assert nobody_read.status_code == 303
    assert nobody_read.headers["location"].startswith("/sign-in")


def test_a_save_the_store_refuses_keeps_every_field_for_a_retry(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*args: object, **kwargs: object) -> None:
        said = "refused"
        raise GradeReportNotSaved(said)

    def lost(*args: object, **kwargs: object) -> None:
        said = "lost"
        raise GradeTransactionLost(said)

    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser))
        store = store_of(browser)
        monkeypatch.setattr(store, "save_grade_report", refused)
        not_saved = browser.post(SAVE, data=form, headers=PAGE)
        monkeypatch.setattr(store, "save_grade_report", lost)
        unknown = browser.post(SAVE, data=form, headers=PAGE)

    assert not_saved.status_code == unknown.status_code == 500
    assert escape(grade_routes.NOT_SAVED) in not_saved.text
    assert escape(grade_routes.OUTCOME_UNKNOWN) in unknown.text
    for answer in (not_saved, unknown):
        assert sent_from(answer.text) == form


@pytest.mark.parametrize(
    "name", ["science-grade-report.txt", "geometry-grade-report.txt", "spanish-grade-report.txt"]
)
def test_a_tab_separated_paste_round_trips_through_the_review_to_a_save(
    name: str, tmp_path: pathlib.Path
) -> None:
    text = (FIXTURES / "grade_clipboard" / name).read_bytes().decode("utf-8")
    pasted = as_a_browser_sends({"report_text": "\n" + text})["report_text"]
    with at(open_household(tmp_path)) as browser:
        form = as_a_browser_sends(answered(review_page(browser, pasted)))
        _, said = outcome_of(browser, form)
        again = review_page(browser, pasted)

    original = read_grade_report(text).draft
    assert original is not None
    assert form["source_key"] == capture_key(original)
    assert "Saved." in said
    assert "New" not in re.findall(r'<span class="pill">([^<]*)<', again)


def test_family_review_links_to_adding_a_grade_report(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        page = browser.get("/parent", headers=PAGE).text

    assert f'<a href="{ADD}">Add a grade report</a>' in page


def test_answers_another_tab_settled_return_the_review_and_keep_what_still_applies(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        one_tab = answered(review_page(browser))
        another_tab = answered(review_page(browser), class_name="Bio Lab")
        assert browser.post(SAVE, data=unticked(one_tab), headers=PAGE).status_code == 303
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data=another_tab, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409
    assert escape(grade_routes.ANSWER_DOESNT_FIT) in answer.text
    assert problem_said(answer.text) == (
        "An answer doesn't fit this report now: another page saved it, or the name check "
        "changed. Nothing was saved. Your text is kept. Check the answers again."
    )
    kept = whole_form(answer.text, SAVE)
    assert kept["identity"] == "shown"
    assert "setup" not in kept
    assert "class" not in kept
    assert kept["acceptance_id"] != another_tab["acceptance_id"]
    assert after == before


def test_a_tick_on_a_result_not_offered_returns_the_review_and_writes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        browser.post(SAVE, data=answered(review_page(browser)), headers=PAGE)
        form = {**sent_from(review_page(browser)), "identity": "shown", "select.1": "1"}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409
    assert escape(grade_routes.NOT_NEW) in answer.text
    assert problem_said(answer.text) == (
        "A ticked result isn't new any more. Nothing was saved. Check the ticks again. Your text "
        "is kept. Check the answers again."
    )
    assert "select.1" not in whole_form(answer.text, SAVE)
    assert after == before


def test_a_check_of_a_changed_text_says_so_and_writes_nothing(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        changed = form["report_text"].replace("| 7.0 ", "| 8.0 ")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(CHECK, data={**form, "report_text": changed}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409
    assert escape(grade_routes.TEXT_CHANGED) in answer.text
    assert after == before


LINES = REPORT.split("\n")
STRAY = "\n".join([*LINES[:8], "A stray line", *LINES[8:]])
"""Wren's report with a line Blossom doesn't recognize between its header and its Term Grade
row, so its reading isn't complete."""
CHANGED_ALIKE = {
    "stray line left out": (STRAY, REPORT),
    "spaces in a cell": (
        REPORT,
        REPORT.replace("| Seed Germination Log | 18.0    |", "| Seed Germination Log |  18.0   |"),
    ),
    "blank line added": (REPORT, REPORT.replace("**PERCENT**\n", "**PERCENT**\n\n", 1)),
    "line added": (REPORT, REPORT + "Printed for the family\n"),
}
"""A text reviewed and the text sent back in its place, each read to the same capture key."""


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize(("shown", "sent"), list(CHANGED_ALIKE.values()), ids=list(CHANGED_ALIKE))
def test_a_text_changed_but_read_alike_says_so_and_writes_nothing(
    route: str, shown: str, sent: str, tmp_path: pathlib.Path
) -> None:
    """The form binds the text it carried, not only its reading: a reading the page showed as
    incomplete, sent back without its stray line, isn't saved as complete."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        page = review_page(browser, shown)
        form = answered(page)
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data={**form, "report_text": sent}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())
    draft = read_grade_report(sent).draft
    assert draft is not None

    assert capture_key(draft) == form["source_key"]
    assert answer.status_code == 409, answer.text[:300]
    assert problem_said(answer.text) == (
        "The report text changed. Nothing was saved. Review the text again. Your text is kept. "
        "Check the answers again."
    )
    returned = sent_from(answer.text)
    assert returned["report_text"] == sent
    assert returned["acceptance_id"] != form["acceptance_id"]
    assert returned["identity"] == "hers"
    if shown == STRAY:
        assert "Lines Blossom didn" in page
        assert "Lines Blossom didn" not in answer.text
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("before_it", ["name unanswered", "not hers", "saved"])
def test_a_changed_text_is_answered_before_anything_else_the_form_says(
    route: str, before_it: str, tmp_path: pathlib.Path
) -> None:
    """The text is checked before the name's answer, "Not hers" or a recorded save is read."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = sent_from(review_page(browser, STRAY))
        if before_it == "not hers":
            form["identity"] = "not_hers"
        if before_it == "saved":
            form = answered(review_page(browser, STRAY))
            assert browser.post(SAVE, data=form, headers=PAGE).status_code == 303
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data={**form, "report_text": REPORT}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409, answer.text[:300]
    assert escape(grade_routes.TEXT_CHANGED) in answer.text
    assert sent_from(answer.text)["report_text"] == REPORT
    assert after == before


def test_a_changed_text_the_secret_kept_from_a_check_is_answered_when_sent_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry page sends back the fields no row's place decides as they came, so the key of
    the text its page carried still meets the changed text on the next save, and nothing a row
    sent rides along."""
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser, STRAY))
        del browser.app.state.grade_name_key  # type: ignore[attr-defined]
        unreadable(tmp_path, monkeypatch)
        retry = browser.post(SAVE, data={**form, "report_text": REPORT}, headers=PAGE)
        monkeypatch.undo()
        again = browser.post(SAVE, data=sent_from(retry.text), headers=PAGE)

    assert retry.status_code == 500
    sent = {**form, "report_text": REPORT}
    assert sent_from(retry.text) == {
        name: value for name, value in sent.items() if name in POSITION_FREE
    }
    assert again.status_code == 409
    assert escape(grade_routes.TEXT_CHANGED) in again.text


ROUND_TRIPS = {
    "line feeds": REPORT,
    "carriage returns": as_a_browser_sends({"text": REPORT})["text"],
    "a leading line break": as_a_browser_sends({"text": "\n" + REPORT})["text"],
    "trailing spaces": "\r\n".join(f"{line}  \t" for line in LINES),
    "letters, < and &": REPORT.replace("Seed Germination Log", "Señal & <Growth> Log &amp;"),
    "tabs": as_a_browser_sends(
        {
            "text": "\n"
            + (FIXTURES / "grade_clipboard" / "science-grade-report.txt").read_bytes().decode()
        }
    )["text"],
}
"""Texts as a review may receive them, each sent back by a browser with its line breaks as a
carriage return and a line feed."""


@pytest.mark.parametrize("text", list(ROUND_TRIPS.values()), ids=list(ROUND_TRIPS))
def test_a_text_sent_back_as_it_came_never_reads_as_changed(
    text: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page that carries the text sends back the same text: the review, the page asking
    about the name, the check, and the retry page, each to Check and to Save."""

    def refused(*args: object, **kwargs: object) -> None:
        said = "refused"
        raise GradeReportNotSaved(said)

    def sent(page: str) -> dict[str, str]:
        return as_a_browser_sends(sent_from(page))

    with at(open_household(tmp_path)) as browser:
        review = review_page(browser, text)
        asked = browser.post(CHECK, data=sent(review), headers=PAGE)
        checked = browser.post(CHECK, data=as_a_browser_sends(answered(asked.text)), headers=PAGE)
        monkeypatch.setattr(store_of(browser), "save_grade_report", refused)
        retry = browser.post(SAVE, data=sent(checked.text), headers=PAGE)
        monkeypatch.undo()
        rechecked = browser.post(CHECK, data=sent(retry.text), headers=PAGE)
        saved = browser.post(SAVE, data=sent(retry.text), headers=PAGE)

    assert (asked.status_code, checked.status_code, retry.status_code) == (422, 200, 500)
    assert (rechecked.status_code, saved.status_code) == (200, 303), rechecked.text[:300]
    for answer in (asked, checked, retry, rechecked):
        assert escape(grade_routes.TEXT_CHANGED) not in answer.text
        assert sent_from(answer.text)["report_text"].replace("\r\n", "\n") == text.replace(
            "\r\n", "\n"
        )


def test_no_typed_answer_reaches_a_log_or_an_address(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    marked = REPORT.replace("Bramble, Wren", "Bramble, Sentinelwren")
    caplog.set_level(logging.DEBUG)
    with at(open_household(tmp_path)) as browser:
        form = answered(
            review_page(browser, marked),
            class_name="Sentinel Lab",
            setup="other",
            setup_year="2026-2027",
            setup_term="Sentinel",
        )
        checked = browser.post(CHECK, data=form, headers=PAGE)
        saved = browser.post(SAVE, data=form, headers=PAGE)
        outcome = browser.get(saved.headers["location"], headers=PAGE)

    assert (checked.status_code, saved.status_code, outcome.status_code) == (200, 303, 200)
    assert "Sentinel" not in caplog.text
    assert "Sentinel" not in saved.headers["location"]


def test_not_hers_ends_the_import_whatever_else_the_form_holds(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser, NO_LINE), identity="not_hers", class_name="")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(SAVE, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 200
    assert escape(grade_routes.NOT_HERS) in answer.text
    assert after == before


# ------------------------------------------------------------- Grades and class details

SEED_KEY = name_form_key(b"5" * 64)
"""The key the seeded reports' name forms are kept under; the pages read none."""


def draft_of(text: str) -> GradeReportDraft:
    reading = read_grade_report(text)
    assert reading.draft is not None, reading.not_read
    return reading.draft


FIRST_TERM = draft_of(REPORT)
SECOND_TERM = draft_of(REPORT.replace("**T1**", "**T2**"))


def seeded(browser: TestClient, *drafts: GradeReportDraft, month: int | None = 8) -> str:
    """Each report saved through the store, never the routes these tests read, and the class
    they went into."""
    store = store_of(browser)
    for draft in drafts:
        review = store.review_grade_report(draft, capture_key(draft), key=SEED_KEY)
        answers = grade_answers(review, month=month)
        outcome = save_grade(store, draft, key=SEED_KEY, review=review, answers=answers)
        assert isinstance(outcome, GradeReportSaved), outcome
    return capture_class(store, drafts[0])


def grade_tables(settings: Settings) -> dict[str, object]:
    return closed_world([database(settings)], leaving_out=VIEW_TABLES)


def nav_of(page: str) -> str:
    return page.split('<nav class="places"', 1)[1].split("</nav>", 1)[0]


def test_grades_before_any_report_say_so_in_each_voice(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        hers = browser.get(HER_GRADES, headers=PAGE)
        theirs = browser.get(GRADES, headers=PAGE)

    assert (hers.status_code, theirs.status_code) == (200, 200)
    assert "No grade reports yet." in words(hers.text)
    assert "Add one to start" not in hers.text
    assert f'href="{ADD}"' not in hers.text
    assert "No grade reports yet. Add one to start." in words(theirs.text)
    assert f'href="{ADD}"' in theirs.text


def test_grades_name_each_class_s_term_grade_and_the_report_that_supplied_it(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        hers = browser.get(HER_GRADES, headers=PAGE)
        theirs = browser.get(GRADES, headers=PAGE)

    for page, details in ((hers, HER_CLASS_AT), (theirs, CLASS_AT)):
        said = words(page.text)
        assert page.status_code == 200
        assert "Biology" in said
        assert "T1 · 2026-2027" in said
        assert "School-reported grade 81.9% · B-" in said
        assert re.search(r"Report added [A-Z][a-z]+ \d{1,2}\b", said), said
        assert f'href="{details.format(class_id=class_id, n=1)}"' in page.text
        assert not [name for name in ("bramble", "wren") if name in page.text.casefold()]


# ------------------------------------------------------------- a class card's parts on Grades

GRADE_PARTS = (
    "grade-subject",
    "grade-line",
    "grade-first",
    "grade-value",
    "grade-letter",
    "grade-label",
    "grade-dot",
    "grade-absent",
    "report-added",
    "report-added-label",
    "report-added-day",
    "report-added-date",
)
"""The classes a class card on Grades gives its parts: the subject, the line holding the
percentage and the letter, the element holding the line's first part with the dot after it, the
percentage, the letter, their label, the dot between the two, the words for a part the school
did not report, the report line, its label, the element holding a date with the dot that follows
it, and the date."""
TERM_GRADE_ROW = "| **81.9** | **B-** |"
LONG_SUBJECT = "Advanced Placement Environmental Science and Lab"
MARKED_SUBJECT = 'Shop <b>& "Safety"</b>'
UNREPORTED_SUBJECT = "Theater Arts"
CARD_GRADES = {
    "Biology": ("81.9%", "B-"),
    LONG_SUBJECT: ("100.00%", "A+"),
    MARKED_SUBJECT: ("54.25%", "F"),
}
"""Each made-up class with a report in the first term, and its term grade as the school wrote
it. Theater Arts is a class of the same year with a report in the second term alone."""
GRADE_READERS = ("her", "a parent", "sign-in off")
GRADE_WIDTHS = (320, 390, 768, 1280, 3840)
"""The widths, in CSS pixels, a class card is held to, from a narrow phone to a large desktop
screen."""
GROUP_HEADING_REM = 1.15
"""The size the stylesheet gives a group heading that no rule of its own sizes."""


def report_for(code: str, percent: str, letter: str, term: str = "T1") -> str:
    """Wren's report as another class's, under ``code``, with its term grade and term as given."""
    assert REPORT.count(TERM_GRADE_ROW) == 1
    return (
        REPORT.replace("**07 BIO - C**", f"**{code}**")
        .replace(TERM_GRADE_ROW, f"| **{percent}** | **{letter}** |")
        .replace("**T1**", f"**{term}**")
    )


def seeded_as(browser: TestClient, name: str, report: str | GradeReportDraft) -> None:
    """One report, as text or as read, saved through the store, as ``seeded`` saves one, for a
    new class a parent names ``name``."""
    store = store_of(browser)
    draft = draft_of(report) if isinstance(report, str) else report
    review = store.review_grade_report(draft, capture_key(draft), key=SEED_KEY)
    answers = replace(grade_answers(review), new_class=name)
    outcome = save_grade(store, draft, key=SEED_KEY, review=review, answers=answers)
    assert isinstance(outcome, GradeReportSaved), outcome


@dataclass(frozen=True)
class GradesRead:
    """Grades as one reader gets it: the page, the classes of its term in the record's order,
    the address of each class's details for that reader, and the details page of each class
    that has a term grade."""

    page: str
    listed: tuple[str, ...]
    addresses: dict[str, str]
    details: dict[str, str]


def seed_card_grades(browser: TestClient) -> None:
    """The made-up first term: the classes of ``CARD_GRADES`` and Theater Arts."""
    seeded(browser, FIRST_TERM)
    seeded_as(browser, LONG_SUBJECT, report_for("07 APES - A", "100.00", "A+"))
    seeded_as(browser, MARKED_SUBJECT, report_for("07 SHOP - B", "54.25", "F"))
    seeded_as(browser, UNREPORTED_SUBJECT, report_for("07 THEA - A", "90.5", "A-", "T2"))


@dataclass(frozen=True)
class GradeState:
    """A made-up class whose card is in one state: its class code and the two cells of its
    report's term grade."""

    code: str
    percent: GradeNumber
    letter: GradeValue


SECOND_THE_SAME_DAY = "Second report the same day"
MADE_CURRENT = "Made current by a parent"
GRADE_STATES = {
    "Both reported": GradeState("07 ALG - A", GradeNumber.read("92.4"), GradeValue.read("A-")),
    "Letter left blank": GradeState("07 CHEM - A", GradeNumber.read("77.5"), GradeValue.read("")),
    "Percent left blank": GradeState("07 DRAM - A", GradeNumber.read(""), GradeValue.read("C+")),
    "Letter not in the copy": GradeState(
        "07 GEOM - A", GradeNumber.read("88.0"), GradeValue.not_captured()
    ),
    "Both left blank": GradeState("07 HIST - A", GradeNumber.read(""), GradeValue.read("")),
    SECOND_THE_SAME_DAY: GradeState("07 MUS - A", GradeNumber.read("70.0"), GradeValue.read("C-")),
    MADE_CURRENT: GradeState("07 PHYS - A", GradeNumber.read("60.0"), GradeValue.read("D")),
}
"""Each made-up class of the states' term, named for the state its card is in. The last two
classes get a second report the same day, and a parent then makes the first report of the last
class current."""
REPORT_LABELS = {
    SECOND_THE_SAME_DAY: ("Second report added",),
    MADE_CURRENT: ("Report added", "Made current"),
}
"""The words before each day a report line names, for the classes whose line is not the one
label "Report added"."""


def state_report(code: str, percent: GradeNumber, letter: GradeValue) -> GradeReportDraft:
    """Wren's report as another class's, under ``code``, as read, with the two cells of its term
    grade as given."""
    draft = draft_of(report_for(code, "81.9", "B-"))
    return draft.model_copy(update={"term": TermResult(percent=percent, letter=letter)})


def seed_grade_states(browser: TestClient) -> None:
    """The made-up term of ``GRADE_STATES``, each report saved through the store."""
    for name, state in GRADE_STATES.items():
        first = state_report(state.code, state.percent, state.letter)
        seeded_as(browser, name, first)
        if name in REPORT_LABELS:
            seeded(browser, state_report(state.code, GradeNumber.read("99.5"), state.letter))
        if name == MADE_CURRENT:
            made = confirm_current(store_of(browser), first)
            assert isinstance(made, MadeCurrent), made


def grades_read_by(
    reader: str, folder: pathlib.Path, seed: Callable[[TestClient], None], told: tuple[str, ...]
) -> GradesRead:
    """The made-up first term ``seed`` saves as ``reader`` gets it, with the details page of
    each class of ``told``. She and a parent sign in to a household with the sign-in on, she
    reading her address and a parent a parent's; with the sign-in off, the computer running
    Blossom reads her address."""
    signed = reader != "sign-in off"
    settings = signed_in_household(folder) if signed else open_household(folder)
    grades, details = (GRADES, CLASS_AT) if reader == "a parent" else (HER_GRADES, HER_CLASS_AT)
    with at(settings, host="testserver" if signed else LOOPBACK) as browser:
        seed(browser)
        if signed:
            signed_in(browser, THEIRS if reader == "a parent" else HERS)
        page = browser.get(grades, headers=PAGE)
        assert page.status_code == 200, reader
        classes = store_of(browser).classes_in("2026-2027", "T1")
        addresses = {one.name: details.format(class_id=one.class_id, n=1) for one in classes}
        pages = {name: browser.get(addresses[name], headers=PAGE).text for name in told}
    return GradesRead(page.text, tuple(one.name for one in classes), addresses, pages)


def read_once(
    kept: dict[str, GradesRead],
    tmp_path: pathlib.Path,
    term: str,
    seed: Callable[[TestClient], None],
    told: tuple[str, ...],
) -> dict[str, GradesRead]:
    """``kept``, filled the first time with the term ``seed`` saves as each reader gets it.
    Each reader's household is in a folder named for ``term`` and the reader, so two terms
    read in one test never share a folder. The term is kept only once every reader has
    loaded: when one fails, ``kept`` stays empty and the next read loads them all."""
    if not kept:
        found: dict[str, GradesRead] = {}
        for reader in GRADE_READERS:
            folder = tmp_path / f"{term}-{reader.replace(' ', '-')}"
            folder.mkdir()
            found[reader] = grades_read_by(reader, folder, seed, told)
        kept.update(found)
    return kept


GRADES_READ: dict[str, GradesRead] = {}
STATES_READ: dict[str, GradesRead] = {}


@pytest.fixture
def grades_read(tmp_path: pathlib.Path) -> dict[str, GradesRead]:
    """The made-up first term's Grades for her, a parent and the household with the sign-in
    off. Kept once rendered, since no test here changes a page."""
    return read_once(GRADES_READ, tmp_path, "first-term", seed_card_grades, tuple(CARD_GRADES))


@pytest.fixture
def states_read(tmp_path: pathlib.Path) -> dict[str, GradesRead]:
    """The term of ``GRADE_STATES`` on Grades for the same three readers, kept once rendered."""
    return read_once(STATES_READ, tmp_path, "states", seed_grade_states, tuple(GRADE_STATES))


def test_a_made_up_term_is_kept_only_once_every_reader_has_loaded(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a reader's pages fail to load, nothing of the term is kept, whichever readers
    loaded before it; a later read loads every reader. So a test that follows a failed one
    reads all three readers or fails the same way, never a term with a reader missing."""
    asked: list[str] = []

    def fails_for_a_parent(
        reader: str, folder: pathlib.Path, seed: object, told: tuple[str, ...]
    ) -> GradesRead:
        asked.append(reader)
        if reader == "a parent":
            msg = "a parent's pages did not load"
            raise RuntimeError(msg)
        return GradesRead(reader, (), {}, {})

    def loads(reader: str, folder: pathlib.Path, seed: object, told: tuple[str, ...]) -> GradesRead:
        return GradesRead(reader, (), {}, {})

    kept: dict[str, GradesRead] = {}
    first, retry = tmp_path / "first", tmp_path / "retry"
    first.mkdir()
    retry.mkdir()

    monkeypatch.setattr(f"{__name__}.grades_read_by", fails_for_a_parent)
    with pytest.raises(RuntimeError, match="did not load"):
        read_once(kept, first, "term", seed_card_grades, ())
    assert asked == ["her", "a parent"]
    assert kept == {}

    monkeypatch.setattr(f"{__name__}.grades_read_by", loads)
    again = read_once(kept, retry, "term", seed_card_grades, ())
    assert again is kept
    assert [read.page for read in kept.values()] == list(GRADE_READERS)


def said_in(part: Element, elements: list[Element]) -> str:
    """The words of ``part`` and of every element inside it, spaces folded."""
    return " ".join("".join(one.text for one in elements if one.within(part)).split())


def class_cards(page: str) -> tuple[list[Element], dict[str, Element]]:
    """Every element of ``page`` and, among them, each class card by its subject, the words of
    its one heading, in the page's order."""
    elements = elements_of(page)
    cards: dict[str, Element] = {}
    for one in elements:
        if one.tag == "section" and "grade-card" in one.classes:
            cards[said_in(heading_of(one, elements), elements)] = one
    return elements, cards


def heading_of(card: Element, elements: list[Element]) -> Element:
    (heading,) = [one for one in elements if one.tag == "h3" and one.within(card)]
    return heading


def parts_of(card: Element, elements: list[Element]) -> dict[str, list[Element]]:
    """The elements inside ``card`` that carry each class of ``GRADE_PARTS``."""
    return {
        name: [one for one in elements if name in one.classes and one.within(card)]
        for name in GRADE_PARTS
    }


@pytest.mark.parametrize("reader", GRADE_READERS)
def test_a_class_card_holds_each_fact_in_an_element_of_its_own_for_every_reader(
    reader: str, grades_read: dict[str, GradesRead]
) -> None:
    """A class card on Grades, the same for her, a parent and the household with the sign-in
    off: a section labeled by its heading, the subject; one element holding the percentage and
    one the letter, both in one grade line; one label saying "School-reported grade"; one report
    line holding the label "Report added" and after it the day the class details page names;
    and the link to the class at its address. The subject comes before the grade, the grade
    before the report line and the report line before the link. The cards come in the order
    the record lists the classes."""
    read = grades_read[reader]
    elements, cards = class_cards(read.page)

    assert list(cards) == list(read.listed)
    assert set(CARD_GRADES) < set(cards)
    for place, (subject, card) in enumerate(cards.items(), 1):
        heading = heading_of(card, elements)
        assert {"panel", "grade-card"} <= card.classes, subject
        assert heading.attributes["id"] == card.attributes["aria-labelledby"] == f"class-{place}"
        if subject not in CARD_GRADES:
            continue
        parts = parts_of(card, elements)
        assert {name: len(found) for name, found in parts.items()} == {
            **dict.fromkeys(GRADE_PARTS, 1),
            "grade-absent": 0,
        }, subject
        only = {name: found[0] for name, found in parts.items() if found}
        assert said_in(only["grade-value"], elements) == CARD_GRADES[subject][0]
        assert said_in(only["grade-letter"], elements) == CARD_GRADES[subject][1]
        assert only["grade-value"].within(only["grade-line"]), subject
        assert only["grade-letter"].within(only["grade-line"]), subject
        assert said_in(only["grade-label"], elements) == "School-reported grade"
        day = re.search(
            r'<p class="note">Report added ([A-Z][a-z]+ \d{1,2})</p>', read.details[subject]
        )
        assert day, subject
        assert said_in(only["report-added-label"], elements) == "Report added"
        assert said_in(only["report-added-date"], elements) == day.group(1)
        assert only["report-added-label"].within(only["report-added"]), subject
        assert only["report-added-date"].within(only["report-added"]), subject
        (see,) = [
            one
            for one in elements
            if one.tag == "a" and one.within(card) and said_in(one, elements) == f"See {subject}"
        ]
        assert see.attributes["href"] == read.addresses[subject]
        in_order = [
            elements.index(one)
            for one in (
                heading,
                only["grade-line"],
                only["report-added"],
                only["report-added-label"],
                only["report-added-date"],
                see,
            )
        ]
        assert in_order == sorted(in_order), subject
        assert in_order[0] < elements.index(only["grade-label"]) < in_order[2], subject


def test_a_class_card_writes_each_value_as_the_school_wrote_it(
    grades_read: dict[str, GradesRead],
) -> None:
    """A percentage keeps its decimals as the school wrote them (100.00%, 81.9%, 54.25%) and a
    letter keeps its sign (A+, B-), each alone in its element; a long subject is written whole;
    and a subject holding markup characters is written as text, escaped once, and makes no
    element."""
    for reader, read in grades_read.items():
        elements, cards = class_cards(read.page)
        written: dict[str, tuple[str, ...]] = {}
        for subject, card in cards.items():
            parts = parts_of(card, elements)
            written[subject] = tuple(
                said_in(one, elements)
                for name in ("grade-value", "grade-letter")
                for one in parts[name]
            )

        assert written == {**CARD_GRADES, UNREPORTED_SUBJECT: ()}, reader
        assert str(escape(MARKED_SUBJECT)) in read.page, reader
        assert MARKED_SUBJECT not in read.page, reader
        assert "&amp;amp;" not in read.page, reader
        assert "&amp;lt;" not in read.page, reader
        assert not [one for one in elements if one.tag == "b"], reader


def test_a_class_with_no_report_says_so_in_one_line_and_has_no_grade_or_report_part(
    grades_read: dict[str, GradesRead],
) -> None:
    """A class of the year with no report in the open term says "No grade report added" in one
    paragraph of its card, a quiet note, and of a class card's parts its card holds the
    subject alone: no grade line, percentage, letter, label, dot or report line. No other card
    says it."""
    assert grade_routes.NO_REPORT_ADDED == "No grade report added"
    for reader, read in grades_read.items():
        elements, cards = class_cards(read.page)
        card = cards[UNREPORTED_SUBJECT]
        paragraphs = [one for one in elements if one.tag == "p" and one.within(card)]
        lines = [said_in(one, elements) for one in paragraphs]

        assert lines.count(grade_routes.NO_REPORT_ADDED) == 1, reader
        said = paragraphs[lines.index(grade_routes.NO_REPORT_ADDED)]
        assert tuple(said.classes) == ("note",), reader
        assert read.page.count(grade_routes.NO_REPORT_ADDED) == 1, reader
        held = [name for name, found in parts_of(card, elements).items() if found]
        assert held == ["grade-subject"], reader


BLANKED_ATTRIBUTES = frozenset({"id", "aria-labelledby", "href"})
BLANKED_PARTS = frozenset({"grade-value", "grade-letter", "report-added-date"})
Shape = list[tuple[int, str, tuple[tuple[str, str], ...], str]]


def card_shape(card: Element, elements: list[Element], subject: str) -> Shape:
    """``card`` as its elements in the page's order, each by its depth, its tag, its attributes
    and its own words, with what differs from class to class blanked: the subject wherever it
    is written, each id and address, and the words of the percentage, the letter and the
    report's day."""
    shape: Shape = []
    for one in elements:
        if one.within(card):
            attributes = tuple(
                sorted(
                    (name, "" if name in BLANKED_ATTRIBUTES else value.replace(subject, ""))
                    for name, value in one.attributes.items()
                )
            )
            own = "" if one.classes & BLANKED_PARTS else one.text.replace(subject, "")
            shape.append((len(one.ancestors()), one.tag, attributes, " ".join(own.split())))
    return shape


def test_cards_whose_grades_differ_are_the_same_elements_classes_and_attributes(
    grades_read: dict[str, GradesRead],
) -> None:
    """Nothing in a class card depends on what the grade is: the cards for 100.00% A+, 81.9% B-
    and 54.25% F are the same elements with the same classes, attributes and words, apart from
    the subject, the ids, the addresses, the percentage, the letter and the report's day."""
    for reader, read in grades_read.items():
        elements, cards = class_cards(read.page)
        shapes = {
            subject: card_shape(card, elements, subject)
            for subject, card in cards.items()
            if subject in CARD_GRADES
        }

        assert set(shapes) == set(CARD_GRADES), reader
        assert shapes[LONG_SUBJECT] == shapes["Biology"], reader
        assert shapes[MARKED_SUBJECT] == shapes["Biology"], reader


def declared(css: str, name: str) -> list[Rule]:
    """Each declaration of the property ``name`` in ``css`` as the cascade weighs it, one for
    each selector of its rule, read by the suite's stylesheet reader. Within a rule the last
    one counts, an important one over a normal one."""
    found: list[Rule] = []
    for style in style_rules(css):
        kept: tuple[str, bool] | None = None
        for held, value, important in style.declarations:
            if held == name and (important or kept is None or not kept[1]):
                kept = (value, important)
        if kept is not None:
            found.extend(
                Rule(selector(unshielded(head)), kept[0], style.order, style.media, kept[1])
                for head in style.selectors.split(",")
            )
    return found


def settled(rules: list[Rule], part: Element, view: View) -> str | None:
    """The value the cascade settles on for ``part`` among ``rules`` on ``view``, or None when
    no rule that holds there reaches it."""
    found = winner([rule for rule in rules if rule.chosen.matches(part)], view)
    return None if found is None else found.value


def in_rem(value: str | None) -> float:
    """A size written as a plain number of rem and set on the element itself. Anything else is
    refused, never worked out."""
    found = re.fullmatch(r"(\d*\.?\d+)rem", value or "")
    if found is None:
        msg = f"no size of its own in rem: {value!r}"
        raise UnreadCss(msg)
    return float(found.group(1))


def test_the_stylesheet_has_a_rule_for_each_part_of_a_class_card() -> None:
    """Each class a class card gives a part is named by a compound of at least one selector
    whose rule declares something."""
    named: set[str] = set()
    for style in style_rules(STYLESHEET.read_text(encoding="utf-8")):
        for head in style.selectors.split(","):
            if style.declarations and any(name in head for name in GRADE_PARTS):
                for _, item in selector(unshielded(head)).parts:
                    named.update(item.classes)

    assert [name for name in GRADE_PARTS if name not in named] == []


def test_a_class_card_sizes_the_percentage_over_the_letter_over_the_subject(
    grades_read: dict[str, GradesRead],
) -> None:
    """By the stylesheet's cascade, for each reader's cards at each width: the subject is larger
    than a group heading with no rule of its own, the letter larger than the subject and the
    percentage larger than the letter; the label and the words before a report's day are
    smaller than 1rem, the size of body text, and the day is that size and semi-bold, so the
    day stands out from its label; the percentage and the letter are bold. Each size is a
    number of rem set on the element itself."""
    css = STYLESHEET.read_text(encoding="utf-8")
    sizes, weights = declared(css, "font-size"), declared(css, "font-weight")
    sized = (
        "grade-value",
        "grade-letter",
        "grade-label",
        "report-added-label",
        "report-added-date",
    )

    assert any(f"font-size: {GROUP_HEADING_REM}rem" in inside for inside in rules_named("h3"))
    for reader, read in grades_read.items():
        elements, cards = class_cards(read.page)
        for subject in CARD_GRADES:
            card = cards[subject]
            parts = parts_of(card, elements)
            for width in GRADE_WIDTHS:
                view, where = View(width), (reader, subject, width)
                heading = in_rem(settled(sizes, heading_of(card, elements), view))
                assert heading > GROUP_HEADING_REM, where
                assert [name for name in sized if len(parts[name]) != 1] == [], where
                size = {name: in_rem(settled(sizes, parts[name][0], view)) for name in sized}
                assert size["grade-value"] > size["grade-letter"] > heading, where
                assert size["grade-label"] < 1, where
                assert size["report-added-label"] < 1, where
                assert size["report-added-date"] == 1, where
                assert settled(weights, parts["report-added-date"][0], view) == "600", where
                for name in ("grade-value", "grade-letter"):
                    assert settled(weights, parts[name][0], view) in ("700", "bold"), where


def test_the_words_for_a_part_not_reported_are_drawn_as_body_text(
    states_read: dict[str, GradesRead],
) -> None:
    """By the stylesheet's cascade, for each reader's cards at each width: the words that stand
    for a percentage or a letter the school did not report are the size of body text, 1rem,
    at regular weight, never the size or weight of a value. The made-up term has such a part
    in at least three cards."""
    css = STYLESHEET.read_text(encoding="utf-8")
    sizes, weights = declared(css, "font-size"), declared(css, "font-weight")
    for reader, read in states_read.items():
        elements, cards = class_cards(read.page)
        absent = [
            (subject, part)
            for subject, card in cards.items()
            for part in parts_of(card, elements)["grade-absent"]
        ]
        assert len(absent) >= 3, reader
        for subject, part in absent:
            for width in GRADE_WIDTHS:
                view, where = View(width), (reader, subject, width)
                assert in_rem(settled(sizes, part, view)) == 1, where
                assert settled(weights, part, view) in ("400", "normal"), where


def test_the_stylesheet_draws_the_grade_s_label_under_its_values(
    grades_read: dict[str, GradesRead], states_read: dict[str, GradesRead]
) -> None:
    """By the stylesheet's cascade, for every grade line of each reader's cards at each width:
    the line is a flex row that wraps; the label takes a later place in the row's order than
    the two parts, which are given no place of their own, and the whole of the row's width.
    So the label, first in the page's text, is drawn on a line of its own under the percentage
    and the letter. No rule that reaches the line or one of its three pieces sets ``flex`` or
    ``flex-flow``, the shorthands that would set the basis or the wrapping again. This reads
    the declarations; what a browser draws is measured apart."""
    css = STYLESHEET.read_text(encoding="utf-8")
    displays, wraps = declared(css, "display"), declared(css, "flex-wrap")
    orders, bases = declared(css, "order"), declared(css, "flex-basis")
    shorthands = [declared(css, name) for name in ("flex", "flex-flow")]
    lines = 0
    for read_of in (grades_read, states_read):
        for reader, read in read_of.items():
            elements, cards = class_cards(read.page)
            for subject, card in cards.items():
                for line in parts_of(card, elements)["grade-line"]:
                    lines += 1
                    label, first, second = (one for one in elements if one.parent is line)
                    assert "grade-label" in label.classes, (reader, subject)
                    for width in GRADE_WIDTHS:
                        view, where = View(width), (reader, subject, width)
                        assert settled(displays, line, view) == "flex", where
                        assert settled(wraps, line, view) == "wrap", where
                        assert int(settled(orders, label, view) or "0") > 0, where
                        assert settled(bases, label, view) == "100%", where
                        assert settled(orders, first, view) is None, where
                        assert settled(orders, second, view) is None, where
                        for piece in (line, label, first, second):
                            assert [settled(rules, piece, view) for rules in shorthands] == [
                                None,
                                None,
                            ], where
    assert lines == len(GRADE_READERS) * (len(CARD_GRADES) + len(GRADE_STATES) - 1)


def test_the_stylesheet_keeps_a_report_date_with_the_dot_after_it(
    states_read: dict[str, GradesRead],
) -> None:
    """By the stylesheet's cascade, for each reader's cards at each width: the element that
    holds a report date and the dot after it is an inline block, so the date and its dot move
    to the next line as one piece. Each reader's term has a report line of two parts, whose
    first date is followed by a dot. This reads the declaration; what a browser draws is
    measured apart."""
    displays = declared(STYLESHEET.read_text(encoding="utf-8"), "display")
    for reader, read in states_read.items():
        elements, cards = class_cards(read.page)
        days = [
            (subject, day)
            for subject, card in cards.items()
            for day in parts_of(card, elements)["report-added-day"]
        ]
        assert [own_words(day) for _, day in days].count("·") == 1, reader
        for subject, day in days:
            for width in GRADE_WIDTHS:
                assert settled(displays, day, View(width)) == "inline-block", (
                    reader,
                    subject,
                    width,
                )


def test_the_stylesheet_keeps_the_grade_line_s_dot_with_the_part_before_it(
    states_read: dict[str, GradesRead],
) -> None:
    """By the stylesheet's cascade, for each reader's cards at each width: the grade line's dot
    does not wrap, and its own text is the space before the dot and the dot, so no line can
    break between the part before it and the dot. No rule that reaches the dot sets
    ``text-wrap``, ``text-wrap-mode`` or ``white-space-collapse``, which would set its wrapping
    again. This reads the declaration; what a browser draws is measured apart."""
    css = STYLESHEET.read_text(encoding="utf-8")
    spaces = declared(css, "white-space")
    again = [
        declared(css, name) for name in ("text-wrap", "text-wrap-mode", "white-space-collapse")
    ]
    for reader, read in states_read.items():
        elements, cards = class_cards(read.page)
        dots = [
            (subject, dot)
            for subject, card in cards.items()
            for dot in parts_of(card, elements)["grade-dot"]
        ]
        assert len(dots) >= 5, reader
        for subject, dot in dots:
            assert dot.text == " ·", (reader, subject)
            for width in GRADE_WIDTHS:
                view, where = View(width), (reader, subject, width)
                assert settled(spaces, dot, view) == "nowrap", where
                assert [settled(rules, dot, view) for rules in again] == [None] * 3, where


def test_the_percentage_and_the_letter_take_one_color_whatever_the_grade(
    grades_read: dict[str, GradesRead],
) -> None:
    """The stylesheet colors the percentage in one declaration and the letter in one. For each,
    one selector in the whole sheet names its class in a rule that sets a color; no compound
    of that selector tests an attribute or negates anything, and the compound naming the class
    names no other; and that declaration is the one the cascade gives every percentage or
    letter of every reader's cards at each width."""
    colors = declared(STYLESHEET.read_text(encoding="utf-8"), "color")
    for name in ("grade-value", "grade-letter"):
        naming = [
            rule for rule in colors if any(name in item.classes for _, item in rule.chosen.parts)
        ]
        assert len(naming) == 1, name
        for _, item in naming[0].chosen.parts:
            assert not item.attributes, name
            assert not item.negated, name
            assert name not in item.classes or item.classes == (name,), name
        for reader, read in grades_read.items():
            colored = [one for one in elements_of(read.page) if name in one.classes]
            assert len(colored) == len(CARD_GRADES), (name, reader)
            for one in colored:
                reaching = [rule for rule in colors if rule.chosen.matches(one)]
                for width in GRADE_WIDTHS:
                    assert winner(reaching, View(width)) is naming[0], (name, reader, width)


def test_class_details_keep_their_two_grade_lines_and_none_of_a_class_card_s_classes(
    grades_read: dict[str, GradesRead],
) -> None:
    """The class details page writes the term grade as one paragraph, such as "School-reported
    grade 81.9% · B-", then the report that supplied it as one quiet line, for each reader, and
    carries none of the classes of a class card's parts."""
    for reader, read in grades_read.items():
        for subject, (percent, letter) in CARD_GRADES.items():
            told = read.details[subject]
            grade = re.escape(f"<p>School-reported grade {percent} · {letter}</p>")
            supplied = r'<p class="note">Report added [A-Z][a-z]+ \d{1,2}</p>'
            assert re.search(rf"{grade}\s*{supplied}", told), (reader, subject)
            carried = {name for one in elements_of(told) for name in one.classes}
            assert not carried & set(GRADE_PARTS), (reader, subject)


def test_only_grades_writes_the_classes_of_a_class_card_s_parts() -> None:
    """Each class of a class card's parts is written by the template of Grades and by no other
    template."""
    writers = {
        name: sorted(
            path.name
            for path in TEMPLATES.rglob("*.html")
            if re.search(rf"(?<![\w-]){name}(?![\w-])", path.read_text(encoding="utf-8"))
        )
        for name in GRADE_PARTS
    }

    assert writers == {name: ["grades.html"] for name in GRADE_PARTS}


CARD_HTML = re.compile(r'<section class="panel grade-card"[^>]*>(.*?)</section>', re.S)
DETAILS_LINES = re.compile(r'<p>T1 · 2026-2027</p>\s*<p>([^<]*)</p>\s*<p class="note">([^<]*)</p>')
"""Class details' term, then its two grade lines: the term grade and the report it came from."""


def as_read(piece: str) -> str:
    """A piece of a page as its text: tags dropped with nothing in their place, entities undone
    and spaces folded, so two words run together where the page puts no space between them."""
    return " ".join(unescape(re.sub(r"<[^>]+>", "", piece)).split())


def card_lines(page: str) -> dict[str, list[str]]:
    """Each class card's paragraphs as their text, in the card's order, by its subject."""
    found: dict[str, list[str]] = {}
    for inside in CARD_HTML.findall(page):
        (heading,) = re.findall(r"<h3[^>]*>(.*?)</h3>", inside, re.S)
        lines = re.findall(r"<p\b[^>]*>(.*?)</p>", inside, re.S)
        found[as_read(heading)] = [as_read(line) for line in lines]
    return found


def details_lines(told: str) -> list[str]:
    """The two grade lines of a class details page, as their text."""
    (found,) = DETAILS_LINES.findall(told)
    return [as_read(line) for line in found]


def inside_of(card: Element, elements: list[Element]) -> list[Element]:
    return [one for one in elements if one.within(card) and one is not card]


def own_words(part: Element) -> str:
    return " ".join(part.text.split())


@pytest.mark.parametrize("reader", GRADE_READERS)
def test_a_class_card_reads_the_two_lines_class_details_write_in_every_state(
    reader: str, grades_read: dict[str, GradesRead], states_read: dict[str, GradesRead]
) -> None:
    """A class card's first two paragraphs read, word for word and space for space, the two
    lines the class details page writes for that class and reader: the term grade, then the
    report it came from. It holds whatever the school reported: both values, one of them left
    blank or not in the copy, both left blank, a second report added the same day, and a report
    a parent made current."""
    for read in (grades_read[reader], states_read[reader]):
        lines = card_lines(read.page)
        assert set(read.details) <= set(lines), reader
        for subject, told in read.details.items():
            assert lines[subject][:2] == details_lines(told), (reader, subject)


def drawn_as(state: GradeState) -> tuple[str, str] | None:
    """The classes of a grade line's two parts for ``state``: a value's class for a cell the
    school reported, the class of the words for a part not reported for any other; None when
    both cells were left blank, which one sentence says."""
    presences = (state.percent.presence, state.letter.presence)
    if presences == (Presence.BLANK, Presence.BLANK):
        return None
    reported = zip(("grade-value", "grade-letter"), presences, strict=True)
    first, second = (
        name if presence is Presence.REPORTED else "grade-absent" for name, presence in reported
    )
    return first, second


@pytest.mark.parametrize("reader", GRADE_READERS)
def test_a_grade_line_is_its_label_then_two_parts_with_one_dot_between(
    reader: str, states_read: dict[str, GradesRead]
) -> None:
    """The grade line is one paragraph holding these elements in this order: the label, exactly
    "School-reported grade"; the first part; one dot, exactly "·"; the second part. The first
    part and the dot are the two children of one element, so the dot stays with the part before
    it, and the second part follows that element. A part the school reported is a percentage or
    a letter element; the words for a part left blank or not in the copy are one element of
    their own and never in a percentage or letter element. Each part's words are the ones class
    details write on either side of the dot. When both parts were left blank the card has no
    grade line: the sentence is one paragraph with no class and no element inside it."""
    read = states_read[reader]
    elements, cards = class_cards(read.page)
    for name, state in GRADE_STATES.items():
        inside = inside_of(cards[name], elements)
        grade = details_lines(read.details[name])[0]
        lines = [one for one in inside if "grade-line" in one.classes]
        parts = drawn_as(state)
        if parts is None:
            plain = next(one for one in inside if one.tag == "p")
            assert lines == [], (reader, name)
            assert plain.attributes == {}, (reader, name)
            assert [one for one in inside if one.parent is plain] == [], (reader, name)
            assert own_words(plain) == grade, (reader, name)
            continue
        (line,) = lines
        said = grade.removeprefix("School-reported grade ").split(" · ")
        assert len(said) == 2, (reader, name)
        assert line.tag == "p", (reader, name)
        held = [one for one in inside if one.within(line)]
        assert [(sorted(one.classes), own_words(one)) for one in held] == [
            (["grade-line"], ""),
            (["grade-label"], "School-reported grade"),
            (["grade-first"], ""),
            ([parts[0]], said[0]),
            (["grade-dot"], "·"),
            ([parts[1]], said[1]),
        ], (reader, name)
        _, label, first, part, dot, second = held
        assert [one.parent for one in (label, first, second)] == [line] * 3, (reader, name)
        assert [one.parent for one in (part, dot)] == [first] * 2, (reader, name)


@pytest.mark.parametrize("reader", GRADE_READERS)
def test_a_report_line_is_a_label_and_a_date_for_each_day_it_names(
    reader: str, states_read: dict[str, GradesRead]
) -> None:
    """The report line is one paragraph holding, for each day it names, a label element and
    then a date element: "Report added" and its day; "Second report added" and its day for the
    second report of a day; "Report added" and its day, then "Made current" and its day, for a
    report a parent made current. Each date is inside one element that also holds the dot
    after it when another part follows, so the dot stays with the date before it; the
    paragraph has no words of its own, so no dot is a piece of the line by itself. The pairs,
    each label before its date and a dot between two pairs, read the line class details
    write."""
    read = states_read[reader]
    elements, cards = class_cards(read.page)
    for name in GRADE_STATES:
        inside = inside_of(cards[name], elements)
        (line,) = [one for one in inside if "report-added" in one.classes]
        labels = REPORT_LABELS.get(name, ("Report added",))
        held = [
            (sorted(one.classes), own_words(one))
            for one in inside
            if one.within(line) and one is not line and one.classes
        ]
        dates = [said for classes, said in held if classes == ["report-added-date"]]
        last = len(labels) - 1
        assert line.tag == "p", (reader, name)
        assert own_words(line) == "", (reader, name)
        assert len(dates) == len(labels), (reader, name)
        assert held == [
            part
            for place, (label, day) in enumerate(zip(labels, dates, strict=True))
            for part in (
                (["report-added-label"], label),
                (["report-added-day"], "" if place == last else "·"),
                (["report-added-date"], day),
            )
        ], (reader, name)
        days = [one for one in inside if "report-added-day" in one.classes]
        found = [one for one in inside if "report-added-date" in one.classes]
        assert [date.within(day) for day, date in zip(days, found, strict=True)] == [True] * len(
            labels
        ), (reader, name)
        said = " · ".join(f"{label} {day}" for label, day in zip(labels, dates, strict=True))
        assert said == details_lines(read.details[name])[1], (reader, name)


def test_a_class_card_s_heading_carries_the_subject_s_class_and_keeps_its_id(
    grades_read: dict[str, GradesRead],
) -> None:
    """Every class card's heading, a card with no report among them, carries the subject's
    class and its id, and nothing else; no other element of Grades and no element of a class
    details page carries that class; and of the templates that draw a card of the same kind,
    only Grades writes it."""
    for reader, read in grades_read.items():
        elements, cards = class_cards(read.page)
        for place, card in enumerate(cards.values(), 1):
            heading = heading_of(card, elements)
            assert heading.attributes == {"class": "grade-subject", "id": f"class-{place}"}
        assert sum("grade-subject" in one.classes for one in elements) == len(cards), reader
        for told in read.details.values():
            assert not [one for one in elements_of(told) if "grade-subject" in one.classes]
    drawing = [
        path.name
        for path in sorted(TEMPLATES.glob("*.html"))
        if "grade-card" in path.read_text(encoding="utf-8")
    ]
    assert len(drawing) > 1
    assert [
        name
        for name in drawing
        if "grade-subject" in (TEMPLATES / name).read_text(encoding="utf-8")
    ] == ["grades.html"]


@pytest.mark.parametrize("percent", list(Presence))
@pytest.mark.parametrize("letter", list(Presence))
def test_a_card_s_grade_parts_read_the_sentence_class_details_write(
    percent: Presence, letter: Presence
) -> None:
    """For every presence of the percent and the letter, a cell that couldn't be read and both
    not in the copy among them, which no save keeps: the label, the percent's words, a dot and
    the letter's words read the term grade sentence; a part counts as reported only when the
    school wrote it; and a sentence that one presence stands for has no parts."""
    value = CurrentValue(
        cells={
            "percent": TERM_CELLS["percent"][percent][0],
            "letter": TERM_CELLS["letter"][letter][0],
        },
        report_id="report",
        order=1,
    )
    sentence = grade_routes.term_grade(value)
    line = grade_routes.grade_line(value)

    if {percent, letter} in ({Presence.BLANK}, {Presence.NOT_CAPTURED}):
        assert line is None
        assert sentence.startswith("Term grade ")
    else:
        assert line is not None
        assert f"{line.label} {line.percent.said} · {line.letter.said}" == sentence
        assert line.label == "School-reported grade"
        assert line.percent.reported is (percent is Presence.REPORTED)
        assert line.letter.reported is (letter is Presence.REPORTED)


@pytest.mark.parametrize(
    "name",
    [
        "report added September 30",
        "second report added September 30",
        "report added September 30, made current October 8",
        "eleventh report added October 9, made current October 10",
        "report",
    ],
)
def test_a_report_line_s_parts_join_into_the_line_class_details_write(name: str) -> None:
    """A report's name, as the reports of a class and term are named, makes the line class
    details write; its parts, each the words before a day and then the day, joined with a dot
    between two parts, read that line. A name with no day is its words alone."""
    line = grade_routes.as_line(name)
    parts = grade_routes.report_parts(line)

    assert " · ".join(f"{label} {day}".strip() for label, day in parts) == line
    assert [day for _, day in parts if day] == re.findall(r"[A-Z][a-z]+ \d{1,2}", line)
    assert [label for label, _ in parts if label.split()[-1] not in ("added", "current")] == (
        ["Report"] if name == "report" else []
    )


def test_grades_parent_controls_follow_the_reader_never_the_address(
    tmp_path: pathlib.Path,
) -> None:
    """A parent signed in reads a parent's controls on her address too; she never does. The
    sentence naming the household's current term reads the same for both."""
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        signed_in(browser, THEIRS)
        browser.post(VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        theirs = browser.get(HER_GRADES, headers=PAGE)
        browser.post("/sign-out")
        signed_in(browser, HERS)
        browser.post(HER_VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        hers = browser.get(HER_GRADES, headers=PAGE)

    showing = "Showing T2 · 2026-2027. Your household's current term in Blossom is T1 · 2026-2027."
    assert showing in words(theirs.text)
    assert showing in words(hers.text)
    assert f'href="{ADD}"' in theirs.text
    assert f'action="{CURRENT_TERM}"' in theirs.text
    assert f'action="{VIEW}"' in theirs.text
    assert "Use T2 · 2026-2027 as the household's current term" in words(theirs.text)
    assert f'href="{ADD}"' not in hers.text
    assert CURRENT_TERM not in hers.text
    assert "Use T2" not in words(hers.text)
    assert f'action="{HER_VIEW}"' in hers.text
    assert "/parent/grades" not in hers.text


def test_a_viewer_s_term_writes_their_choice_alone_and_grades_say_which_is_current(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        first = browser.get(HER_GRADES, headers=PAGE)
        chooser = whole_form(first.text, HER_VIEW)
        grades = grade_tables(settings)
        chose = browser.post(HER_VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        grades_after = grade_tables(settings)
        showing = browser.get(HER_GRADES, headers=PAGE)
        followed = browser.post(HER_VIEW, data={"view": "current"}, headers=PAGE)
        current = browser.get(HER_GRADES, headers=PAGE)

    assert chooser == {"view": "current"}
    assert re.findall(r'<option value="([^"]*)"', first.text) == [
        "current",
        "2026-2027 T1",
        "2026-2027 T2",
    ]
    assert (chose.status_code, chose.headers["location"]) == (303, HER_GRADES)
    assert grades_after == grades
    assert (
        "Showing T2 · 2026-2027. Your household's current term in Blossom is T1 · 2026-2027."
        in words(showing.text)
    )
    assert '<input type="hidden" name="view" value="current">' in showing.text
    assert "Show the current term" in words(showing.text)
    assert (followed.status_code, followed.headers["location"]) == (303, HER_GRADES)
    assert "current term in Blossom is" not in words(current.text)


@pytest.mark.parametrize("view", ["2026-2027 T9", "2030-2031 T1", "T1", "", "2026-2027"])
def test_a_term_not_on_record_is_refused_and_nothing_is_written(
    view: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        seeded(browser, FIRST_TERM)
        before = closed_world([database(settings)], leaving_out=())
        refused = browser.post(HER_VIEW, data={"view": view}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert refused.status_code == 422
    assert escape(grade_routes.TERM_NOT_ON_RECORD) in refused.text
    assert after == before


def test_reading_grades_and_class_details_writes_nothing(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        class_id = seeded(browser, FIRST_TERM, SECOND_TERM)
        browser.post(HER_VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        pages = [
            browser.get(address, headers=PAGE).status_code
            for address in (
                HER_GRADES,
                GRADES,
                HER_CLASS_AT.format(class_id=class_id, n=1),
                CLASS_AT.format(class_id=class_id, n=2),
            )
        ]
        after = closed_world([database(settings)], leaving_out=())

    assert pages == [200, 200, 200, 200]
    assert after == before


def test_a_parent_s_current_term_leaves_every_remembered_term_as_it_was(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        browser.post(VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        remembered = as_stored(store_of(browser), "grade_view_choices")
        form = whole_form(browser.get(GRADES, headers=PAGE).text, CURRENT_TERM)
        chosen = browser.post(CURRENT_TERM, data=form, headers=PAGE)
        context = store_of(browser).grade_contexts().current
        remembered_after = as_stored(store_of(browser), "grade_view_choices")
        again = browser.post(CURRENT_TERM, data=form, headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        stale = browser.post(
            CURRENT_TERM, data={"shown": "2026-2027 T1", "term": "2026-2027 T1"}, headers=PAGE
        )
        missing = browser.post(
            CURRENT_TERM, data={"shown": "2026-2027 T2", "term": "2026-2027 T9"}, headers=PAGE
        )
        after = closed_world([database(settings)], leaving_out=())

    assert form == {"shown": "2026-2027 T1", "term": "2026-2027 T2"}
    assert (chosen.status_code, chosen.headers["location"]) == (303, GRADES)
    assert context == ("2026-2027", "T2")
    assert remembered_after == remembered
    assert (again.status_code, again.headers["location"]) == (303, GRADES)
    assert stale.status_code == 409
    assert escape(grade_routes.CONTEXT_CHANGED) in stale.text
    assert missing.status_code == 422
    assert escape(grade_routes.TERM_NOT_ON_RECORD) in missing.text
    assert after == before


def test_a_typed_setup_term_with_no_report_shows_no_class_link(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        form = answered(
            review_page(browser), setup="other", setup_year="2026-2027", setup_term="Fall"
        )
        assert browser.post(SAVE, data=form, headers=PAGE).status_code == 303
        page = browser.get(GRADES, headers=PAGE)

    assert page.status_code == 200
    assert "No grade reports for Fall · 2026-2027." in words(page.text)
    assert "/terms/" not in page.text
    assert re.findall(r'<option value="([^"]*)"', page.text) == [
        "current",
        "2026-2027 T1",
        "2026-2027 Fall",
    ]


def test_class_details_list_results_by_due_date_with_scores_as_reported(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        page = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    said = words(page.text)
    newest_first = [
        "Osmosis with Potato Slices",
        "Cell Diagram",
        "Microscope Practice",
        "Seed Germination Log",
    ]
    assert page.status_code == 200
    assert "T1 · 2026-2027" in said
    assert "School-reported grade 81.9% · B-" in said
    places = [said.index(title) for title in newest_first]
    assert places == sorted(places)
    assert "School score: 18.0 / 20.0 · 90.0%" in said
    assert "Due September 22" in said
    assert "Gradebook status: Missing" in said
    assert "Date not confirmed" not in said
    assert "School record details" in said
    assert "Penalty: left blank" in said
    assert "Category details" in said
    assert "Labs: weight 25.0, average 83.8" in said
    assert "Quizzes: weight 20.0, average left blank" in said
    assert "no grade reported" not in said
    assert not [name for name in ("bramble", "wren") if name in page.text.casefold()]


def test_class_details_name_each_category_cell_by_its_stored_presence(
    tmp_path: pathlib.Path,
) -> None:
    """A category's weight and average read as written, or by the presence the save stored:
    left blank or not in the copy, each apart and never "no grade reported"."""
    labs = "**Labs** |   | **Weight = 25.0**"
    homework_average = "**Category Average**\n\n|   |\n| - |\n\n**80.0**\n\n"
    draft = draft_of(REPORT.replace(labs, labs.replace("25.0", "")).replace(homework_average, ""))
    tests_ = draft.categories[3].model_copy(update={"weight": GradeNumber.not_captured()})
    draft = draft.model_copy(update={"categories": (*draft.categories[:3], tests_)})
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, draft)
        pages = [
            browser.get(address.format(class_id=class_id, n=1), headers=PAGE)
            for address in (HER_CLASS_AT, CLASS_AT)
        ]

    for page in pages:
        said = words(page.text)
        assert page.status_code == 200
        assert "Homework / Practice: weight 15.0, average not in the copy" in said
        assert "Labs: weight left blank, average 83.8" in said
        assert "Quizzes: weight 20.0, average left blank" in said
        assert "Tests /Projects: weight not in the copy, average left blank" in said
        assert "no grade reported" not in said


@pytest.mark.parametrize(
    ("weight", "average", "line"),
    [
        ((Presence.REPORTED, "25.0"), (Presence.REPORTED, "83.8"), "weight 25.0, average 83.8"),
        ((Presence.REPORTED, "0.0"), (Presence.REPORTED, "0.0"), "weight 0.0, average 0.0"),
        ((Presence.BLANK, ""), (Presence.BLANK, ""), "weight left blank, average left blank"),
        (
            (Presence.UNREADABLE, "TBD"),
            (Presence.UNREADABLE, "EX"),
            "weight couldn't be read: TBD, average couldn't be read: EX",
        ),
        (
            (Presence.NOT_CAPTURED, ""),
            (Presence.NOT_CAPTURED, ""),
            "weight not in the copy, average not in the copy",
        ),
        ((Presence.BLANK, ""), (Presence.REPORTED, "0.0"), "weight left blank, average 0.0"),
    ],
)
def test_a_category_line_keeps_zero_blank_unreadable_and_uncaptured_apart(
    weight: Cell, average: Cell, line: str
) -> None:
    value = CurrentValue(
        cells={"name": (Presence.REPORTED, "Labs"), "weight": weight, "average": average},
        report_id="report",
        order=1,
    )

    assert grade_routes.category_line(value) == f"Labs: {line}"


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ((Presence.BLANK, ""), "Category name left blank"),
        ((Presence.UNREADABLE, "##"), "Category name couldn't be read: ##"),
        ((Presence.NOT_CAPTURED, ""), "Category name not in the copy"),
    ],
)
def test_a_category_name_not_reported_reads_as_the_review_says_it(name: Cell, said: str) -> None:
    value = CurrentValue(
        cells={
            "name": name,
            "weight": (Presence.REPORTED, "25.0"),
            "average": (Presence.REPORTED, "83.8"),
        },
        report_id="report",
        order=1,
    )

    assert grade_routes.category_line(value) == f"{said}: weight 25.0, average 83.8"


NO_LABS_NAME = REPORT.replace("| **Labs** |", "|          |")
"""Wren's report with the name of its Labs category left blank."""


def test_a_reported_category_is_the_kicker_and_one_not_reported_a_quiet_line(
    tmp_path: pathlib.Path,
) -> None:
    """A reported category is the card's kicker. One left blank says so in the same place and
    the same words, in the quiet line's class, on class details for either reader and on the
    review's rows."""
    with at(open_household(tmp_path)) as browser:
        review = review_page(browser, NO_LABS_NAME)
        class_id = seeded(browser, draft_of(NO_LABS_NAME))
        pages = [
            browser.get(address.format(class_id=class_id, n=1), headers=PAGE).text
            for address in (HER_CLASS_AT, CLASS_AT)
        ]

    first_line = re.compile(r'\s*<p class="([^"]*)"><span class="authored-text">([^<]*)</span></p>')
    for page in pages:
        cards = page.split('<section class="panel grade-card">')[1:]
        found = [first_line.match(card) for card in cards]
        assert [one and one.groups() for one in found] == [
            ("source", "Category left blank"),
            ("course", "Homework / Practice"),
            ("source", "Category left blank"),
            ("course", "Homework / Practice"),
        ]
    above_title = re.compile(r'<p class="([^"]*)">([^<]*)</p>\s*<h3 class="card-title">')
    rows = [above_title.search(card) for card in result_cards(review) if "<details" in card]
    assert [one and one.groups() for one in rows] == [
        ("course", "Homework / Practice"),
        ("course", "Homework / Practice"),
        ("source", "Category name left blank"),
        ("source", "Category name left blank"),
    ]


def test_class_details_say_category_name_left_blank(tmp_path: pathlib.Path) -> None:
    labs = FIRST_TERM.categories[1].model_copy(update={"name": GradeValue.read("")})
    draft = FIRST_TERM.model_copy(
        update={"categories": (FIRST_TERM.categories[0], labs, *FIRST_TERM.categories[2:])}
    )
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, draft)
        pages = [
            browser.get(address.format(class_id=class_id, n=1), headers=PAGE)
            for address in (HER_CLASS_AT, CLASS_AT)
        ]

    for page in pages:
        said = words(page.text)
        assert page.status_code == 200
        assert "Category name left blank: weight 25.0, average 83.8" in said
        assert "Name left blank" not in said


TERM_CELLS: Final[dict[str, dict[Presence, tuple[Cell, str]]]] = {
    "percent": {
        Presence.REPORTED: ((Presence.REPORTED, "81.9"), "81.9%"),
        Presence.BLANK: ((Presence.BLANK, ""), "percent left blank"),
        Presence.UNREADABLE: ((Presence.UNREADABLE, "8l.9"), "percent couldn't be read: 8l.9"),
        Presence.NOT_CAPTURED: ((Presence.NOT_CAPTURED, ""), "percent not in the copy"),
    },
    "letter": {
        Presence.REPORTED: ((Presence.REPORTED, "B-"), "B-"),
        Presence.BLANK: ((Presence.BLANK, ""), "letter grade left blank"),
        Presence.UNREADABLE: ((Presence.UNREADABLE, "A?"), "letter grade couldn't be read: A?"),
        Presence.NOT_CAPTURED: ((Presence.NOT_CAPTURED, ""), "letter grade not in the copy"),
    },
}
"""Each term cell in each presence, and the words Grades and class details say for it."""
SCORE_CELLS: Final[dict[str, dict[Presence, tuple[Cell, str]]]] = {
    "points": {
        Presence.REPORTED: ((Presence.REPORTED, "18.0"), "18.0"),
        Presence.BLANK: ((Presence.BLANK, ""), "blank"),
        Presence.UNREADABLE: ((Presence.UNREADABLE, "EX"), "couldn't be read: EX"),
        Presence.NOT_CAPTURED: ((Presence.NOT_CAPTURED, ""), "not in the copy"),
    },
    "max_points": {
        Presence.REPORTED: ((Presence.REPORTED, "20.0"), "20.0"),
        Presence.BLANK: ((Presence.BLANK, ""), "maximum left blank"),
        Presence.UNREADABLE: ((Presence.UNREADABLE, "TBD"), "maximum couldn't be read: TBD"),
        Presence.NOT_CAPTURED: ((Presence.NOT_CAPTURED, ""), "maximum not in the copy"),
    },
    "average": {
        Presence.REPORTED: ((Presence.REPORTED, "90.0"), "90.0%"),
        Presence.BLANK: ((Presence.BLANK, ""), "average left blank"),
        Presence.UNREADABLE: ((Presence.UNREADABLE, "X9"), "average couldn't be read: X9"),
        Presence.NOT_CAPTURED: ((Presence.NOT_CAPTURED, ""), "average not in the copy"),
    },
}
"""Each score cell in each presence, and the words class details say for it."""
SAVED_PRESENCES: Final = (Presence.REPORTED, Presence.BLANK, Presence.NOT_CAPTURED)
"""The presences a saved cell holds: a value with a cell that couldn't be read is never offered
to a save."""


def term_said(percent: Presence, letter: Presence) -> str:
    """The term grade line for a percent and a letter in these presences."""
    if {percent, letter} == {Presence.BLANK}:
        return "Term grade left blank"
    if {percent, letter} == {Presence.NOT_CAPTURED}:
        return "Term grade not in the copy"
    shown = (TERM_CELLS["percent"][percent][1], TERM_CELLS["letter"][letter][1])
    return "School-reported grade " + " · ".join(shown)


def score_said(points: Presence, most: Presence, average: Presence) -> str:
    """The score line for points, a maximum and an average in these presences."""
    if {points, most, average} == {Presence.BLANK}:
        return "Score left blank"
    if {points, most, average} == {Presence.NOT_CAPTURED}:
        return "Score not in the copy"
    shown = (
        SCORE_CELLS[field][presence][1]
        for field, presence in (("points", points), ("max_points", most), ("average", average))
    )
    return "School score: {} / {} · {}".format(*shown)


def as_number(cell: Cell) -> GradeNumber:
    return GradeNumber(text=cell[1], presence=cell[0])


@pytest.mark.parametrize("percent", list(Presence))
@pytest.mark.parametrize("letter", list(Presence))
def test_a_term_grade_line_says_each_cell_as_written_or_by_its_presence(
    percent: Presence, letter: Presence
) -> None:
    """No cell of the term grade is dropped for another's presence: the percent and the letter
    each read as written, or as the review says a cell that wasn't reported."""
    value = CurrentValue(
        cells={
            "percent": TERM_CELLS["percent"][percent][0],
            "letter": TERM_CELLS["letter"][letter][0],
        },
        report_id="report",
        order=1,
    )

    assert grade_routes.term_grade(value) == term_said(percent, letter)


@pytest.mark.parametrize("points", list(Presence))
@pytest.mark.parametrize("most", list(Presence))
@pytest.mark.parametrize("average", list(Presence))
def test_a_score_line_says_each_cell_as_written_or_by_its_presence(
    points: Presence, most: Presence, average: Presence
) -> None:
    """No cell of a score is dropped for another's presence: the points, the maximum and the
    average each read as written, or as the review says a cell that wasn't reported."""
    value = CurrentValue(
        cells={
            "points": SCORE_CELLS["points"][points][0],
            "max_points": SCORE_CELLS["max_points"][most][0],
            "average": SCORE_CELLS["average"][average][0],
        },
        report_id="report",
        order=1,
    )

    assert score_of(value) == score_said(points, most, average)


ADDED_SEPTEMBER_30: Final = "report-1"
SHOWN_AGAIN_BY: Final = "report-2"
TWO_REPORTS: Final = tuple(
    ClassReport(
        report_id=report_id,
        order=order,
        use="current",
        imported_at=f"2026-{added}T16:00:00+00:00",
        acted_at=None,
        latest_of_capture=report_id,
    )
    for order, (report_id, added) in enumerate(
        ((ADDED_SEPTEMBER_30, "09-30"), (SHOWN_AGAIN_BY, "10-07")), start=1
    )
)
"""A report added September 30 and a newer one, each its own capture."""
LEFT_BLANK: Final[Cell] = (Presence.BLANK, "")
NOT_IN_THE_COPY: Final[Cell] = (Presence.NOT_CAPTURED, "")
SCORE_LINES: Final[dict[str, tuple[tuple[str | Cell, str | Cell, str | Cell], str]]] = {
    "points, maximum and average reported": (
        ("25.0", "30.0", "83.3"),
        "School score: 25.0 / 30.0 · 83.3%",
    ),
    "average left blank": (
        ("25.0", "30.0", LEFT_BLANK),
        "School score: 25.0 / 30.0 · average left blank",
    ),
    "average not in the copy": (
        ("25.0", "30.0", NOT_IN_THE_COPY),
        "School score: 25.0 / 30.0 · average not in the copy",
    ),
    "maximum left blank": (
        ("25.0", LEFT_BLANK, "83.3"),
        "School score: 25.0 / maximum left blank · 83.3%",
    ),
    "maximum not in the copy": (
        ("25.0", NOT_IN_THE_COPY, "83.3"),
        "School score: 25.0 / maximum not in the copy · 83.3%",
    ),
    "a reported zero": (("0.0", "10.0", "0.0"), "School score: 0.0 / 10.0 · 0.0%"),
    "points left blank": (
        (LEFT_BLANK, "30.0", "83.3"),
        "School score: blank / 30.0 · 83.3%",
    ),
    "points not in the copy": (
        (NOT_IN_THE_COPY, "30.0", "83.3"),
        "School score: not in the copy / 30.0 · 83.3%",
    ),
    "all three left blank": ((LEFT_BLANK, LEFT_BLANK, LEFT_BLANK), "Score left blank"),
    "none of the three in the copy": (
        (NOT_IN_THE_COPY, NOT_IN_THE_COPY, NOT_IN_THE_COPY),
        "Score not in the copy",
    ),
}
"""A score's points, maximum and average, each as written or the cell it holds, and the line
class details write for them."""


@pytest.mark.parametrize("case", list(SCORE_LINES))
@pytest.mark.parametrize(
    ("last_shown", "source"),
    [
        pytest.param(None, "", id="no showing on record"),
        pytest.param(ADDED_SEPTEMBER_30, "", id="last shown by its source"),
        pytest.param(SHOWN_AGAIN_BY, ", from the report added September 30", id="shown again"),
    ],
)
def test_the_whole_score_line_is_the_line_class_details_write_for_the_value(
    case: str, last_shown: str | None, source: str
) -> None:
    """One function writes a value's whole score line, character for character as class details
    show it: the score, then its source when a newer report last showed the result."""
    written, line = SCORE_LINES[case]
    cells: dict[str, Cell] = dict.fromkeys(grade_review.RESULT_FIELDS, LEFT_BLANK)
    cells["assignment"] = (Presence.REPORTED, "Cell Diagram")
    for field, cell in zip(("points", "max_points", "average"), written, strict=True):
        cells[field] = (Presence.REPORTED, cell) if isinstance(cell, str) else cell
    value = CurrentValue(
        cells=cells,
        report_id=ADDED_SEPTEMBER_30,
        order=1,
        last_shown=None if last_shown is None else ReportAt(last_shown, 2),
    )
    names = report_names(TWO_REPORTS, ZoneInfo(FIXTURE_TIMEZONE))

    _, shown = grade_routes.result_shown(
        value, year="2026-2027", first_month=8, newest=None, names=names
    )

    assert score_line(value, names) == line + source
    assert shown.score == line + source
    assert score_line(value, {}) == line + (", from the report" if source else "")


@pytest.mark.parametrize(
    ("percent", "letter"),
    [
        (percent, letter)
        for percent in SAVED_PRESENCES
        for letter in SAVED_PRESENCES
        if {percent, letter} != {Presence.NOT_CAPTURED}
    ],
)
def test_grades_and_class_details_show_each_term_cell_the_save_kept(
    percent: Presence, letter: Presence, tmp_path: pathlib.Path
) -> None:
    (percent_cell, _), (letter_cell, _) = (
        TERM_CELLS["percent"][percent],
        TERM_CELLS["letter"][letter],
    )
    term = TermResult(
        percent=as_number(percent_cell),
        letter=GradeValue(text=letter_cell[1], presence=letter_cell[0]),
    )
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM.model_copy(update={"term": term}))
        grades = [
            words(browser.get(address, headers=PAGE).text) for address in (HER_GRADES, GRADES)
        ]
        details = [
            words(browser.get(address.format(class_id=class_id, n=1), headers=PAGE).text)
            for address in (HER_CLASS_AT, CLASS_AT)
        ]

    line = term_said(percent, letter)
    for said in grades:
        assert f"Biology {line} Report added" in said, said
    for said in details:
        assert f"T1 · 2026-2027 {line} Report added" in said, said


def test_class_details_show_each_score_cell_the_save_kept(tmp_path: pathlib.Path) -> None:
    states = [
        (points, most, average)
        for points in SAVED_PRESENCES
        for most in SAVED_PRESENCES
        for average in SAVED_PRESENCES
    ]
    homework = FIRST_TERM.categories[0]
    rows = tuple(
        homework.rows[0].model_copy(
            update={
                "assignment": GradeValue.read(f"Log {n:02}"),
                "points": as_number(SCORE_CELLS["points"][points][0]),
                "max_points": as_number(SCORE_CELLS["max_points"][most][0]),
                "average": as_number(SCORE_CELLS["average"][average][0]),
            }
        )
        for n, (points, most, average) in enumerate(states, start=1)
    )
    draft = FIRST_TERM.model_copy(
        update={
            "categories": (homework.model_copy(update={"rows": rows}), *FIRST_TERM.categories[1:])
        }
    )
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, draft)
        pages = [
            words(browser.get(address.format(class_id=class_id, n=1), headers=PAGE).text)
            for address in (HER_CLASS_AT, CLASS_AT)
        ]

    ways = (" Ask a parent about this result", " Homework for this result")
    for said, way in zip(pages, ways, strict=True):
        for n, (points, most, average) in enumerate(states, start=1):
            line = score_said(points, most, average)
            card = (
                f"Homework / Practice Log {n:02} Due September 22 Gradebook status: Valid"
                f" {line}{way} School record details"
            )
            assert card in said, (n, said)


STATUS_CELLS: Final[dict[Presence, tuple[Cell, str]]] = {
    Presence.REPORTED: ((Presence.REPORTED, "Missing"), "Gradebook status: Missing"),
    Presence.BLANK: ((Presence.BLANK, ""), "Gradebook status left blank"),
    Presence.UNREADABLE: ((Presence.UNREADABLE, "M?"), "Gradebook status couldn't be read: M?"),
    Presence.NOT_CAPTURED: ((Presence.NOT_CAPTURED, ""), "Gradebook status not in the copy"),
}
"""The school's status for a result in each presence, and the line class details say for it."""


@pytest.mark.parametrize("presence", list(Presence))
def test_a_result_s_status_line_says_the_status_as_written_or_by_its_presence(
    presence: Presence,
) -> None:
    """Every result has a status line: the status as written, or as the review says a cell that
    wasn't reported."""
    cells: dict[str, Cell] = dict.fromkeys(grade_review.RESULT_FIELDS, (Presence.BLANK, ""))
    cells["assignment"] = (Presence.REPORTED, "Cell Diagram")
    cells["status"] = STATUS_CELLS[presence][0]
    value = CurrentValue(cells=cells, report_id="report", order=1)

    _, shown = grade_routes.result_shown(
        value, year="2026-2027", first_month=8, newest=None, names={}
    )

    assert shown.status == STATUS_CELLS[presence][1]


def test_class_details_say_a_status_left_blank_or_not_in_the_copy(tmp_path: pathlib.Path) -> None:
    """A Status cell left blank, and a copy whose Labs table has no Status column, each say so
    on the result's own card; a reported status reads as written."""
    blank = REPORT.replace("| Valid      | 09/22", "|            | 09/22", 1)
    text = without_columns(blank, "Labs", "Status")
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, draft_of(text))
        pages = [
            words(browser.get(address.format(class_id=class_id, n=1), headers=PAGE).text)
            for address in (HER_CLASS_AT, CLASS_AT)
        ]

    cards = [
        "Labs Osmosis with Potato Slices Due October 2 Gradebook status not in the copy"
        " School score: 31.0 / 40.0 · 77.5%",
        "Homework / Practice Cell Diagram Due September 26 Gradebook status: Missing"
        " School score: 7.0 / 10.0 · 70.0%",
        "Labs Microscope Practice Due September 24 Gradebook status not in the copy"
        " School score: 27.0 / 30.0 · 90.0%",
        "Homework / Practice Seed Germination Log Due September 22 Gradebook status left blank"
        " School score: 18.0 / 20.0 · 90.0%",
    ]
    for said in pages:
        for card in cards:
            assert card in said, (card, said)


def test_a_newer_report_that_repeats_the_term_grade_leaves_it_named_by_its_supplier(
    tmp_path: pathlib.Path,
) -> None:
    """A newer capture that shows the same term grade records no new one, so the grade stays
    named by the report that supplied it, and no line claims the newer report lacked it."""
    seven = "| Cell Diagram             | 7.0 "
    newer = draft_of(REPORT.replace(seven, seven.replace("7.0", "8.0")))
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM, newer)
        grades = words(browser.get(HER_GRADES, headers=PAGE).text)
        details = words(browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE).text)

    for said in (grades, details):
        assert "School-reported grade 81.9% · B-" in said
        assert re.search(r"Report added [A-Z][a-z]+ \d{1,2} ", said), said
        assert "not shown" not in said.casefold()
    assert re.search(r"Second report added [A-Z][a-z]+ \d{1,2}: Current", details), details
    assert "School score: 8.0 / 10.0" in details


def saves_between_reads(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each public call to the household's store followed, once it returns, by a real save of
    the same report with a new term grade; the term grades saved, in order, fill the list."""
    store = store_of(browser)
    saved: list[str] = []
    saving = False

    def after(method: Callable[..., object]) -> Callable[..., object]:
        def call(*args: object, **kwargs: object) -> object:
            nonlocal saving
            answer = method(*args, **kwargs)
            if not saving:
                saving = True
                try:
                    grade = f"{82 + len(saved)}.9"
                    draft = draft_of(REPORT.replace("**81.9**", f"**{grade}**"))
                    outcome = save_grade(store, draft, key=SEED_KEY)
                    assert isinstance(outcome, GradeReportSaved), outcome
                    saved.append(grade)
                finally:
                    saving = False
            return answer

        return call

    for name in dir(type(store)):
        if not name.startswith("_") and inspect.isfunction(getattr(type(store), name)):
            monkeypatch.setattr(store, name, after(getattr(store, name)))
    return saved


def supplier_line(grade: str, saved: list[str]) -> str:
    """The line naming the report that supplied ``grade``: the seeded report, or the save that
    wrote it, by its place among the reports added that day."""
    place = 0 if grade == "81.9" else saved.index(grade) + 1
    return f"{ordinal(place + 1) + ' ' if place else ''}report added".capitalize()


@pytest.mark.parametrize(("grades", "details"), [(HER_GRADES, HER_CLASS_AT), (GRADES, CLASS_AT)])
def test_a_save_between_a_page_s_reads_leaves_each_value_named_by_its_supplier(
    grades: str, details: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save that commits after any of the page's reads, between the reports and the values
    among them, never leaves a value named by a report the page didn't read with it."""
    pages = []
    for place, address in enumerate((grades, details)):
        (tmp_path / str(place)).mkdir()
        with at(open_household(tmp_path / str(place))) as browser:
            class_id = seeded(browser, FIRST_TERM)
            saved = saves_between_reads(browser, monkeypatch)
            page = browser.get(address.format(class_id=class_id, n=1), headers=PAGE)
            monkeypatch.undo()
        pages.append((page, saved))

    for page, saved in pages:
        said = words(page.text)
        shown = re.search(r"School-reported grade (\d+\.\d)% · B- ", said)
        assert page.status_code == 200
        assert saved, "no save landed during the page's reads"
        assert shown is not None, said
        line = supplier_line(shown[1], saved)
        assert f"School-reported grade {shown[1]}% · B- {line} " in said, said
        assert not re.search(r"\b(from|in) the report\b(?! added)", said), said
    details_said = words(pages[1][0].text)
    shown = re.search(r"School-reported grade (\d+\.\d)% · B- ", details_said)
    assert shown is not None
    line = supplier_line(shown[1], pages[1][1])
    assert re.search(rf"{line} [A-Z][a-z]+ \d{{1,2}}: Current", details_said), details_said


@pytest.mark.parametrize(
    ("count", "said"),
    [
        (1, "first"),
        (2, "second"),
        (10, "tenth"),
        (11, "eleventh"),
        (12, "twelfth"),
        (19, "nineteenth"),
        (20, "twentieth"),
        (21, "twenty-first"),
        (99, "ninety-ninth"),
        (100, "one hundredth"),
        (101, "one hundred first"),
        (111, "one hundred eleventh"),
    ],
)
def test_an_ordinal_is_spelled_for_any_positive_count(count: int, said: str) -> None:
    assert ordinal(count) == said


def test_an_ordinal_has_no_place_below_one() -> None:
    with pytest.raises(ValueError, match="positive"):
        ordinal(0)


SAME_DAY: Final = {10: "tenth", 11: "eleventh", 12: "twelfth", 21: "twenty-first"}
"""Counts of reports added the same day, and the place word of the last of them."""


def same_day_reports(count: int, *, acted_from: int | None = None) -> tuple[ClassReport, ...]:
    """``count`` reports imported on October 9, each its own capture, and with ``acted_from`` a
    report made current on October 10 from that report's capture, which is then its newest."""
    made = "report-made"
    reports = [
        ClassReport(
            report_id=f"report-{n}",
            order=n,
            use="current",
            imported_at="2026-10-09T16:00:00+00:00",
            acted_at=None,
            latest_of_capture=made if n == acted_from else f"report-{n}",
        )
        for n in range(1, count + 1)
    ]
    if acted_from is not None:
        reports.append(
            ClassReport(
                report_id=made,
                order=count + 1,
                use="current",
                imported_at="2026-10-10T16:00:00+00:00",
                acted_at="2026-10-10T16:00:00+00:00",
                latest_of_capture=made,
            )
        )
    return tuple(reports)


@pytest.mark.parametrize("count", list(SAME_DAY))
def test_each_report_added_the_same_day_is_named_by_its_spelled_place(count: int) -> None:
    names = report_names(same_day_reports(count), ZoneInfo(FIXTURE_TIMEZONE))

    assert names["report-1"] == "report added October 9"
    assert names["report-2"] == "second report added October 9"
    assert names[f"report-{count}"] == f"{SAME_DAY[count]} report added October 9"
    assert not any(re.search(r"\breport \d", name) for name in names.values()), names


def test_a_report_made_current_from_the_eleventh_capture_keeps_its_place_word() -> None:
    names = report_names(same_day_reports(12, acted_from=11), ZoneInfo(FIXTURE_TIMEZONE))

    assert names["report-11"] == "eleventh report added October 9"
    assert names["report-made"] == "eleventh report added October 9, made current October 10"
    assert grade_routes.as_line(names["report-11"]) == "Eleventh report added October 9"
    assert grade_routes.as_line(names["report-made"]) == (
        "Eleventh report added October 9 · Made current October 10"
    )


def same_day_drafts(count: int) -> list[GradeReportDraft]:
    """``count`` copies of the report, each its own capture by its term grade."""
    return [draft_of(REPORT.replace("**81.9**", f"**{60 + n}.9**")) for n in range(1, count + 1)]


@pytest.mark.parametrize("count", list(SAME_DAY))
def test_class_details_name_the_last_of_many_same_day_reports_by_its_spelled_place(
    count: int, tmp_path: pathlib.Path
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, *same_day_drafts(count))
        page = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    said = words(page.text)
    place = SAME_DAY[count].capitalize()
    assert page.status_code == 200
    assert f"School-reported grade {60 + count}.9% · B- {place} report added August 19" in said
    assert f"{place} report added August 19: Current" in said, said
    assert not re.search(r"\b[Rr]eport \d", said), said


def test_class_details_name_a_report_made_current_from_the_eleventh_capture(
    tmp_path: pathlib.Path,
) -> None:
    drafts = same_day_drafts(12)
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, *drafts)
        made = confirm_current(store_of(browser), drafts[10])
        assert isinstance(made, MadeCurrent), made
        page = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    said = words(page.text)
    line = "Eleventh report added August 19 · Made current August 19"
    assert page.status_code == 200
    assert f"School-reported grade 71.9% · B- {line}" in said, said
    assert "Eleventh report added August 19: Current" in said, said
    assert not re.search(r"\b[Rr]eport \d", said), said


def test_class_details_without_a_confirmed_month_keep_dates_as_written(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM, month=None)
        page = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    said = words(page.text)
    assert page.status_code == 200
    assert "Date not confirmed" in said
    assert "Due date shown: 09/22" in said
    assert "Due September" not in said


def test_class_details_take_their_term_from_the_address_never_the_selection(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM, SECOND_TERM)
        browser.post(HER_VIEW, data={"view": "2026-2027 T2"}, headers=PAGE)
        first = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        second = browser.get(HER_CLASS_AT.format(class_id=class_id, n=2), headers=PAGE)

    assert "T1 · 2026-2027" in words(first.text)
    assert "T2 · 2026-2027" not in words(first.text)
    assert "T2 · 2026-2027" in words(second.text)


@pytest.mark.parametrize(
    "address",
    [
        "/student/grades/classes/class-unknown/terms/1",
        "/student/grades/classes/{class_id}/terms/2",
        "/student/grades/classes/{class_id}/terms/0",
        "/student/grades/classes/{class_id}/terms/one",
        "/student/grades/classes/{class_id}/terms/01",
        "/parent/grades/classes/class-unknown/terms/1",
        "/parent/grades/classes/{class_id}/terms/2",
    ],
)
def test_a_class_or_term_position_not_on_record_is_not_found(
    address: str, tmp_path: pathlib.Path
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        page = browser.get(address.format(class_id=class_id), headers=PAGE)

    assert page.status_code == 404
    assert "Blossom has no record for this class and term." in words(page.text)


def test_grades_is_in_the_masthead_for_whoever_reads(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        her_week = browser.get("/student/due-this-week", headers=PAGE)
        review = browser.get("/parent", headers=PAGE)
        hers = browser.get(HER_GRADES, headers=PAGE)
        theirs = browser.get(GRADES, headers=PAGE)
    (tmp_path / "on").mkdir()
    with at(signed_in_household(tmp_path / "on"), host="testserver") as browser:
        signed_in(browser, THEIRS)
        parent_on_her_week = browser.get("/student/due-this-week", headers=PAGE)

    assert '<a href="/student/grades">Grades</a>' in nav_of(her_week.text)
    assert '<a href="/parent/grades">Grades</a>' in nav_of(review.text)
    assert '<a href="/student/grades" aria-current="page">Grades</a>' in nav_of(hers.text)
    assert ">My week</a>" in nav_of(hers.text)
    assert '<a href="/parent/grades" aria-current="page">Grades</a>' in nav_of(theirs.text)
    assert ">Student week</a>" in nav_of(theirs.text)
    assert '<a href="/parent/grades">Grades</a>' in nav_of(parent_on_her_week.text)


def family_grade_pages(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Each family grade page as a parent reaches it: the paste, the review, a check, a save
    the store refuses, a save's outcome, Grades and class details."""
    pages = {"add": browser.get(ADD, headers=PAGE)}
    pages["review"] = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
    form = answered(pages["review"].text)
    pages["check"] = browser.post(CHECK, data=form, headers=PAGE)

    def refused(*args: object, **kwargs: object) -> None:
        said = "refused"
        raise GradeReportNotSaved(said)

    monkeypatch.setattr(store_of(browser), "save_grade_report", refused)
    pages["retry"] = browser.post(SAVE, data=form, headers=PAGE)
    monkeypatch.undo()
    saved = browser.post(SAVE, data=form, headers=PAGE)
    assert saved.status_code == 303, saved.text
    pages["saved"] = browser.get(saved.headers["location"], headers=PAGE)
    pages["grades"] = browser.get(GRADES, headers=PAGE)
    class_id = capture_class(store_of(browser), FIRST_TERM)
    pages["class"] = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
    assert {name: page.status_code for name, page in pages.items()} == {
        "add": 200,
        "review": 200,
        "check": 200,
        "retry": 500,
        "saved": 200,
        "grades": 200,
        "class": 200,
    }
    return {name: page.text for name, page in pages.items()}


def marks_grades_in_a_parent_s_voice(page: str) -> bool:
    """Whether the masthead marks Grades alone as the current place, in a parent's voice."""
    nav = nav_of(page)
    return (
        '<a href="/parent/grades" aria-current="page">Grades</a>' in nav
        and '<a href="/parent">Family review</a>' in nav
        and nav.count("aria-current") == 1
        and ">Student week</a>" in nav
        and ">My week</a>" not in nav
    )


def test_every_family_grade_page_marks_grades_not_family_review_with_sign_in_off(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        pages = family_grade_pages(browser, monkeypatch)
    with at(settings, client="192.0.2.10") as browser:
        pages["refused"] = browser.get(ADD, headers=PAGE).text

    assert escape(grade_routes.ONLY_HERE) in pages["refused"]
    unmarked = [name for name, page in pages.items() if not marks_grades_in_a_parent_s_voice(page)]
    assert unmarked == []


def test_every_family_grade_page_marks_grades_not_family_review_for_a_parent_signed_in(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        signed_in(browser, THEIRS)
        pages = family_grade_pages(browser, monkeypatch)

    unmarked = [name for name, page in pages.items() if not marks_grades_in_a_parent_s_voice(page)]
    assert unmarked == []


def test_her_grade_pages_mark_grades_in_each_sign_in_mode(tmp_path: pathlib.Path) -> None:
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()
    with at(open_household(tmp_path / "off")) as browser:
        class_id = seeded(browser, FIRST_TERM)
        off = [
            browser.get(address, headers=PAGE).text
            for address in (HER_GRADES, HER_CLASS_AT.format(class_id=class_id, n=1))
        ]
    with at(signed_in_household(tmp_path / "on"), host="testserver") as browser:
        class_id = seeded(browser, FIRST_TERM)
        signed_in(browser, HERS)
        on = [
            browser.get(address, headers=PAGE).text
            for address in (HER_GRADES, HER_CLASS_AT.format(class_id=class_id, n=1))
        ]

    for page in off:
        nav = nav_of(page)
        assert '<a href="/student/grades" aria-current="page">Grades</a>' in nav
        assert '<a href="/parent">Family review</a>' in nav
        assert nav.count("aria-current") == 1
        assert ">My week</a>" in nav
    for page in on:
        nav = nav_of(page)
        assert '<a href="/student/grades" aria-current="page">Grades</a>' in nav
        assert "Family review" not in nav
        assert nav.count("aria-current") == 1
        assert ">My week</a>" in nav


# ------------------------------------------------------------- the review form's grammar

OTHER_CLASS = REPORT.replace("**07 BIO - C**", "**07 CHEM - A**")
"""Wren's report under another class's name, so the review offers her saved class."""
RETITLED = REPORT.replace("| Seed Germination Log |", "| Zebra Field Notes |").replace(
    "| Cell Diagram             |", "| Yarrow Pressing          |"
)
"""Wren's report with its first two rows retitled: each asks whether it is a saved result."""
UNRELATED = REPORT.replace(
    "| Cell Diagram             | 7.0     | 10.0    | 70.0    | Missing    | 09/26   |",
    "| Yarrow Pressing          | 7.0     | 15.0    | 70.0    | Missing    | 10/09   |",
)
"""Wren's report with a row no saved result may be: it offers the free results alone."""
IXL = REPORT.replace(
    "| Seed Germination Log | 18.0    | 20.0    | 90.0    | Valid      | 09/22   |",
    "| IXL Practice         | 9.0     | 10.0    | 90.0    | Valid      | 09/22   |",
).replace(
    "| Cell Diagram             | 7.0     | 10.0    | 70.0    | Missing    | 09/26   |",
    "| IXL Practice             | 8.0     | 10.0    | 80.0    | Valid      | 09/22   |",
)
"""Wren's report with two practice rows that share a title and a due date."""
IXL_AWAY = IXL.replace("| IXL Practice         |", "| Zebra Field Notes    |").replace(
    "| IXL Practice             |", "| Yarrow Pressing          |"
)
"""The practice rows retitled away: each asks which of the two saved results it is."""
OTHER_DIGITS = (
    "\N{ARABIC-INDIC DIGIT THREE}",
    "\N{SUPERSCRIPT TWO}",
    "\N{FULLWIDTH DIGIT THREE}",
)
MAY_BE_EMPTY = frozenset({"first_month", "choose"})
"""The page fields whose grammar takes an empty value."""


def first_saved(browser: TestClient, text: str = REPORT) -> None:
    """``text`` saved whole, every result ticked."""
    saved = browser.post(SAVE, data=answered(review_page(browser, text)), headers=PAGE)
    assert saved.status_code == 303, saved.text


def as_sent(page: str) -> dict[str, str]:
    """A review's form as sent with nothing changed, its first answer about the name chosen
    where the page asks one."""
    form = sent_from(page)
    asked = [value for _, name, value in form_values(page, SAVE) if name == "identity"]
    form.setdefault("identity", asked[0])
    return form


def positions_on(page: str) -> grade_routes.Positions:
    """The positions of the draft a page's form carries."""
    draft = read_grade_report(sent_from(page)["report_text"]).draft
    assert draft is not None
    return grade_routes.positions_of(draft)


def marked(page: str) -> set[int]:
    """The rows a returned review marks for the parent to resolve."""
    rows = {int(found) for found in re.findall(r'id="item-(\d+)-problem"', page)}
    for row in rows:
        assert f'aria-describedby="item-{row}-problem"' in page
    return rows


def decision_of(settings: Settings, title: str) -> tuple[str, str | None]:
    """How the newest report's row titled ``title`` resolved, and the result it names."""
    with sqlite3.connect(f"file:{database(settings)}?mode=ro", uri=True) as db:
        found = db.execute(
            "SELECT d.how, d.result_id FROM grade_match_decisions AS d "
            "JOIN grade_reports AS r ON r.report_id = d.report_id "
            "WHERE d.row_key LIKE ? ORDER BY r.acceptance_order DESC LIMIT 1",
            (f"%{title}%",),
        ).fetchone()
    assert found is not None, title
    return str(found[0]), None if found[1] is None else str(found[1])


def results_on_record(settings: Settings) -> int:
    with sqlite3.connect(f"file:{database(settings)}?mode=ro", uri=True) as db:
        return int(db.execute("SELECT COUNT(*) FROM grade_results").fetchone()[0])


def every_review_state(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Each state the review's form renders in, by name, from two households of Wren's."""
    pages = {}
    with at(open_household(tmp_path / "one")) as browser:
        pages["first use"] = review_page(browser)
        pages["no student line"] = review_page(browser, NO_LINE)
        first_saved(browser)
        pages["class matched, holding data"] = review_page(browser)
        pages["another class"] = review_page(browser, OTHER_CLASS)
        pages["choices alone"] = review_page(browser, UNRELATED)
        renamed = review_page(browser, RETITLED)
        pages["renamed rows"] = renamed
        form = as_sent(renamed)
        checked = browser.post(CHECK, data={**form, "match.5": form["candidates.5"]}, headers=PAGE)
        assert checked.status_code == 200, checked.text
        pages["checked"] = checked.text
        refused = browser.post(CHECK, data={**form, "match.5": "choose"}, headers=PAGE)
        assert refused.status_code == 422, refused.text
        pages["refused"] = refused.text
        different = {**form, "match.5": form["candidates.5"], "match.6": "different"}
        assert browser.post(SAVE, data=different, headers=PAGE).status_code == 303
        pages["remembered different"] = review_page(browser, RETITLED)

        def refuse(*args: object, **kwargs: object) -> None:
            said = "refused"
            raise GradeReportNotSaved(said)

        monkeypatch.setattr(store_of(browser), "save_grade_report", refuse)
        retry = browser.post(SAVE, data=as_sent(review_page(browser, OTHER_CLASS)), headers=PAGE)
        assert retry.status_code == 500, retry.text
        pages["retry"] = retry.text
    with at(open_household(tmp_path / "two")) as browser:
        first_saved(browser, IXL)
        pages["which question"] = review_page(browser, IXL_AWAY)
    return pages


def test_every_control_of_every_review_state_has_its_row_of_the_grammar(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every name each state renders has one row of the form's table, each value a page-owned
    control may send fits its grammar alone and beside what the page sends, and exactly the
    text inputs and text areas are the parent's own."""
    rendered: set[str] = set()
    for state, page in every_review_state(tmp_path, monkeypatch).items():
        positions = positions_on(page)
        sent = as_sent(page)
        grade_routes.page_values(sent, positions)
        for kind, name, value in form_values(page, SAVE):
            field = grade_routes.FORM.get(name.split(".")[0])
            assert field is not None, (state, name)
            rendered.add(name.split(".")[0])
            if state != "retry":
                typed = kind in ("text", "textarea")
                assert (field.owner == "typed") == typed, (state, name, kind)
            if field.owner == "page":
                assert field.value is not None, name
                assert field.value.fullmatch(value), (state, name, value)
                grade_routes.page_values({**sent, name: value}, positions)

    assert rendered == set(grade_routes.FORM)


def test_every_name_the_form_may_send_comes_from_the_table(tmp_path: pathlib.Path) -> None:
    positions = positions_on(reviewed(tmp_path))

    always = {name for name, field in grade_routes.FORM.items() if field.where == "always"}
    assert always == {
        "report_text",
        "acceptance_id",
        "revision",
        "source_key",
        "text_key",
        "identity_form",
    }
    assert {name.split(".")[0] for name in positions.names} == set(grade_routes.FORM)
    assert "select.8" in positions.names
    assert "match.4" not in positions.names
    assert "match.5" in positions.names


def test_every_id_and_key_the_store_mints_fits_its_pattern(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        key = browser.app.state.grade_name_key  # type: ignore[attr-defined]
    with sqlite3.connect(f"file:{database(settings)}?mode=ro", uri=True) as db:
        classes = [found for (found,) in db.execute("SELECT class_id FROM grade_classes")]
        results = [found for (found,) in db.execute("SELECT result_id FROM grade_results")]
        accepted = [found for (found,) in db.execute("SELECT acceptance_id FROM grade_acceptances")]
    draft = read_grade_report(REPORT).draft
    assert draft is not None

    assert classes
    assert results
    assert accepted
    assert all(gradebook.CLASS_ID.fullmatch(found) for found in classes)
    assert all(gradebook.RESULT_ID.fullmatch(found) for found in results)
    assert all(gradebook.ACCEPTANCE_ID.fullmatch(found) for found in accepted)
    assert gradebook.ACCEPTANCE_ID.fullmatch(gradebook.new_acceptance_id())
    assert grade_drafts.HEX_KEY.fullmatch(capture_key(draft))
    assert grade_drafts.HEX_KEY.fullmatch(name_form(key, "Bramble, Wren"))
    assert grade_drafts.HEX_KEY.fullmatch(grade_routes.text_key(REPORT))
    assert vars(grade_routes)["ACCEPTANCE_ID"] is gradebook.ACCEPTANCE_ID


def test_the_text_key_reads_line_breaks_alike_and_every_other_character_as_sent() -> None:
    keyed = grade_routes.text_key

    assert keyed("a\r\nb\rc\n") == keyed("a\nb\nc\n") == keyed("a\r\nb\r\nc\r\n")
    assert keyed("\na") != keyed("a") != keyed("a ") != keyed("a\t")
    assert keyed("a\n\nb") != keyed("a\nb")
    assert keyed("&lt;") != keyed("<")
    assert keyed("a\x00b") == keyed("a\ufffdb")


def malformed(field: str, value: str) -> list[str | None]:
    """Values outside ``field``'s grammar, each made from ``value``, one the page rendered:
    another script's digit added or put in, one more character, its case, its prefix or
    separator changed, a leading zero, a list's space doubled or a tab, a token repeated, and
    empty. None stands for the field left out."""
    samples: list[str | None] = [value + digit for digit in OTHER_DIGITS]
    samples += [re.sub(r"[0-9]", OTHER_DIGITS[0], value, count=1), value + "a", value.upper()]
    samples += [value.replace("-", "_", 1), value.replace(":", ""), "0" + value]
    samples += [f"{value} {value}", f"{value}  {value}", f"{value}\t{value}"]
    if field not in MAY_BE_EMPTY:
        samples.append("")
    if field == "revision":
        samples += ["0", "9" * 19, "9" * 20, "9" * 5000]
    if field == "class":
        class_id = value.rpartition(":")[0]
        samples += [f"{class_id}:{digits}" for digits in ("0", "07", "9" * 19, "9" * 5000)]
        samples += [f"k{value}", f"{class_id}a:none"]
    if field in ("candidates", "choices"):
        samples.append(value.replace(" ", "  ") + " " + value.split()[0])
    if field == "choose":
        samples.append(None)
    return [sample for sample in dict.fromkeys(samples) if sample != value]


def matrix_bases(browser: TestClient) -> list[tuple[str, dict[str, str], str]]:
    """For each page field of the table, a form a review rendered that sends it, and the name
    it sends it under: a saved report's review for the fields every page sends and the rows,
    the first review for its answers, and another class's review for the class."""
    first = as_sent(review_page(browser))
    first.update(setup="report", first_month="9", use="current")
    first_saved(browser)
    renamed = as_sent(review_page(browser, RETITLED))
    candidate = renamed["candidates.5"]
    pick = renamed["choices.5"].split()[0]
    other_class = review_page(browser, OTHER_CLASS)
    another = as_sent(other_class)
    offered = [value for _, name, value in form_values(other_class, SAVE) if name == "class"]
    another["class"] = offered[-1]
    bases: list[tuple[str, dict[str, str], str]] = []
    for name, field in grade_routes.FORM.items():
        if field.owner != "page":
            continue
        if field.where in ("always", "answer", "item"):
            form = renamed if field.where == "always" else first
            form = another if name == "class" else form
            bases.append((name, form, "select.0" if field.where == "item" else name))
        elif name == "match":
            bases.append((name, {**renamed, "match.5": candidate}, "match.5"))
        elif name == "choose":
            bases.append((name, {**renamed, "match.5": "choose", "choose.5": pick}, "choose.5"))
            bases.append((name, {**renamed, "choose.5": pick}, "choose.5"))
        else:
            answered_row = {**renamed, "match.5": candidate, "choose.5": ""}
            if name == "choices":
                answered_row = {**renamed, "match.5": "choose", "choose.5": pick}
            bases.append((name, answered_row, f"{name}.5"))
            bases.append((name, answered_row, f"{name}.6"))
    return bases


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_each_page_value_outside_its_grammar_is_refused_before_any_store_call(
    route: str, tmp_path: pathlib.Path
) -> None:
    """The refusals are made from the table, so a page field gets them when it is added: each
    is a form that isn't whole, its text kept and nothing written, and posted to an app that
    has never made the household secret, it still makes none."""
    settings = open_household(tmp_path / "household")
    fresh_folder = tmp_path / "fresh"
    fresh_folder.mkdir()
    not_refused: list[tuple[str, str]] = []
    with at(settings) as browser, at(open_household(fresh_folder)) as fresh:
        bases = matrix_bases(browser)
        before = closed_world([database(settings)], leaving_out=())
        positions = positions_on(review_page(browser, REPORT))
        for field, base, name in bases:
            grade_routes.page_values(base, positions)
            control = browser.post(CHECK, data=base, headers=PAGE)
            assert grade_routes.NOT_WHOLE not in unescape(control.text), (field, name)
            for sample in malformed(field, base[name]):
                form = {key: value for key, value in base.items() if key != name}
                if sample is not None:
                    form[name] = sample
                for client in (browser, fresh):
                    answer = client.post(route, data=form, headers=PAGE)
                    refused = answer.status_code == 422 and (
                        escape(grade_routes.NOT_WHOLE) in answer.text
                        and escape(REPORT.splitlines()[0]) in answer.text
                        and 'name="report_text"' in answer.text
                    )
                    if not refused:
                        not_refused.append((name, repr(sample)[:40]))
        after = closed_world([database(settings)], leaving_out=())
        key_made = getattr(fresh.app.state, "grade_name_key", None)  # type: ignore[attr-defined]

    assert not_refused == []
    assert after == before
    assert not (fresh_folder / SECRET_NAME).exists()
    assert key_made is None


@pytest.mark.parametrize(
    ("row_values", "rule"),
    [
        ({"candidates.5": None}, "a candidate with no candidates"),
        ({"match.5": "different", "candidates.5": None}, "different with no candidates"),
        ({"match.5": "choose", "candidates.5": None}, "choose with no candidates"),
        ({"match.5": "choose", "choices.5": None}, "choose with no choices"),
        ({"choices.5": None}, "a pick with no choices"),
        ({"match.5": "result-" + "f" * 32}, "a candidate not offered"),
        ({"match.5": "choose", "choose.5": "result-" + "f" * 32}, "a pick not offered"),
    ],
)
@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_row_s_fields_that_disagree_with_its_own_lists_are_refused(
    route: str, row_values: dict[str, str | None], rule: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = as_sent(review_page(browser, RETITLED))
        form["match.5"] = form["candidates.5"]
        if row_values.get("match.5") == "choose":
            form["choose.5"] = form["choices.5"].split()[0]
        for name, value in row_values.items():
            if value is None:
                form.pop(name)
            else:
                form[name] = value
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, rule
    assert escape(grade_routes.NOT_WHOLE) in answer.text
    assert after == before


def test_a_well_formed_form_posted_to_an_app_with_no_secret_makes_one(
    tmp_path: pathlib.Path,
) -> None:
    """The control for the refusals above: the same kind of app does make the secret for a
    form that is whole."""
    fresh_folder = tmp_path / "fresh"
    fresh_folder.mkdir()
    with at(open_household(tmp_path / "household")) as browser:
        form = answered(review_page(browser))
    with at(open_household(fresh_folder)) as fresh:
        answer = fresh.post(CHECK, data=form, headers=PAGE)

    assert grade_routes.NOT_WHOLE not in unescape(answer.text)
    assert (fresh_folder / SECRET_NAME).exists()


def test_a_well_formed_acceptance_id_never_minted_saves_exactly_as_a_minted_one(
    tmp_path: pathlib.Path,
) -> None:
    fresh_id = f"acceptance-{uuid.uuid4().hex}"
    with at(open_household(tmp_path)) as browser:
        form = {**answered(review_page(browser)), "acceptance_id": fresh_id}
        location, said = outcome_of(browser, form)

    assert location == SAVED.format(acceptance_id=fresh_id)
    assert "Saved. 9 added." in said


# ------------------------------------------------------------- a row's two answer controls


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("tick", [True, False], ids=["ticked", "unticked"])
def test_a_pick_with_no_radio_is_the_row_s_answer(
    route: str, tick: bool, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = as_sent(review_page(browser, RETITLED))
        pick = form["candidates.5"]
        form["choose.5"] = pick
        if tick:
            form["select.5"] = "1"
        counted_before = results_on_record(settings)
        answer = browser.post(route, data=form, headers=PAGE)
        counted_after = results_on_record(settings)

    assert counted_after == counted_before
    if route == CHECK:
        assert answer.status_code == 200, answer.text
        assert f'value="{pick}" selected' in answer.text
        return
    assert answer.status_code == 303, answer.text
    assert decision_of(settings, "Zebra") == ("chosen", pick)


def remembered_review(browser: TestClient) -> dict[str, str]:
    """The retitled report's review again after a save answered its second row "A different
    assignment", which the page now checks by default."""
    first_saved(browser)
    form = as_sent(review_page(browser, RETITLED))
    different = {**unticked(form), "match.5": form["candidates.5"], "match.6": "different"}
    assert browser.post(SAVE, data=different, headers=PAGE).status_code == 303
    page = review_page(browser, RETITLED)
    assert 'name="match.6" value="different" checked' in page
    return as_sent(page)


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("case", ["remembered different", "another candidate", "different"])
def test_a_pick_that_contradicts_the_row_s_radio_keeps_everything_and_marks_the_row(
    route: str, case: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        if case == "remembered different":
            form = remembered_review(browser)
            form.update({"choose.6": form["choices.6"].split()[0], "select.6": "1"})
            row = 6
        else:
            first_saved(browser)
            form = as_sent(review_page(browser, RETITLED))
            other = next(c for c in form["choices.5"].split() if c != form["candidates.5"])
            radio = form["candidates.5"] if case == "another candidate" else "different"
            form.update({"match.5": radio, "choose.5": other, "select.5": "1"})
            row = 5
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text
    assert problem_said(answer.text).startswith(
        f"{grade_routes.CHOOSE_WHICH} {grade_routes.CORRECT_THE_MARKED}"
    )
    assert marked(answer.text) == {row}
    assert sent_from(answer.text) == form
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_candidate_radio_and_the_same_pick_agree(route: str, tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = as_sent(review_page(browser, RETITLED))
        same = form["candidates.5"]
        form.update({"match.5": same, "choose.5": same})
        answer = browser.post(route, data=form, headers=PAGE)

    if route == CHECK:
        assert answer.status_code == 200, answer.text
        return
    assert answer.status_code == 303, answer.text
    assert decision_of(settings, "Zebra") == ("answer", same)


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_choose_with_no_pick_asks_which_and_marks_the_row(
    route: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = {**as_sent(review_page(browser, RETITLED)), "match.5": "choose"}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422
    assert escape(grade_routes.CHOOSE_WHICH) in answer.text
    assert marked(answer.text) == {5}
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("case", ["two picks", "a radio and a pick", "two radios"])
def test_two_rows_naming_one_assignment_keep_everything_and_mark_both(
    route: str, case: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        if case == "two radios":
            first_saved(browser, IXL)
            form = as_sent(review_page(browser, IXL_AWAY))
            same = form["candidates.5"].split()[0]
            assert same in form["candidates.6"].split()
            form.update({"match.5": same, "match.6": same})
        else:
            first_saved(browser)
            form = as_sent(review_page(browser, RETITLED))
            same = form["candidates.5"]
            if case == "two picks":
                form.update({"choose.5": same, "choose.6": same})
            else:
                form.update({"match.5": same, "choose.6": same})
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text
    assert problem_said(answer.text).startswith(
        f"{grade_routes.CHOOSE_WHICH} {grade_routes.CORRECT_THE_MARKED}"
    )
    assert marked(answer.text) == {5, 6}
    assert sent_from(answer.text) == form
    assert after == before


def test_a_fresh_review_s_list_starts_at_its_empty_placeholder_with_nothing_selected(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        first_saved(browser)
        page = review_page(browser, RETITLED)

    for row in (5, 6):
        options = [value for _, name, value in form_values(page, SAVE) if name == f"choose.{row}"]
        assert options[0] == ""
        assert len(options) == 3
    assert " selected" not in page.split('id="choose-5"', 1)[1].split("</select>", 1)[0]
    assert as_sent(page)["choose.5"] == ""


def test_a_check_then_a_save_choosing_another_row_s_assignment_saves(
    tmp_path: pathlib.Path,
) -> None:
    """Choosing on one row and checking leaves the other row's list whole."""
    with at(open_household(tmp_path)) as browser:
        first_saved(browser)
        form = as_sent(review_page(browser, RETITLED))
        first, second = form["choices.5"].split()
        checked = browser.post(
            CHECK, data={**form, "match.5": "choose", "choose.5": first}, headers=PAGE
        )
        again = as_sent(checked.text)
        saved = browser.post(
            SAVE, data={**again, "match.6": "choose", "choose.6": second}, headers=PAGE
        )

    assert checked.status_code == 200
    assert again["choices.6"].split() == [first, second]
    assert saved.status_code == 303, saved.text


# ------------------------------------------------------------- the text first, then its rows


def rows_moved(text: str, first: str, second: str) -> str:
    """``text`` with the lines that start ``first`` and ``second`` in each other's places."""
    lines = text.split("\n")
    one, other = (
        next(at for at, line in enumerate(lines) if line.startswith(start))
        for start in (first, second)
    )
    lines[one], lines[other] = lines[other], lines[one]
    return "\n".join(lines)


def row_left_out(text: str, start: str) -> str:
    """``text`` without the line that starts ``start``."""
    return "\n".join(line for line in text.split("\n") if not line.startswith(start))


CELL_LINE = next(line for line in LINES if line.startswith("| Cell Diagram"))
LEAF_LINE = CELL_LINE.replace("Cell Diagram", "Leaf Rubbing").replace("09/26", "09/29")
CHANGED_ROWS = {
    "a row removed": (REPORT, row_left_out(REPORT, "| Osmosis")),
    "two rows swapped": (REPORT, rows_moved(REPORT, "| Seed", "| Cell")),
    "a row added": (REPORT, REPORT.replace(CELL_LINE, f"{CELL_LINE}\n{LEAF_LINE}")),
    "a stray line removed": (STRAY, REPORT),
    "spaces in a cell": CHANGED_ALIKE["spaces in a cell"],
}
"""A text reviewed and the text sent back in its place, its rows moved, added, or kept."""
RETITLED_NO_LINE = RETITLED.replace("**Bramble, Wren**", "")
"""The retitled report with no student line, so the page asks about the name."""
OTHER_SECTION = RETITLED_NO_LINE.replace("**07 BIO - C**", "**07 BIO - D**")
"""The retitled report under another section's class code, so the page asks which class."""
POSITION_FREE: Final = frozenset(
    {
        "report_text",
        "acceptance_id",
        "revision",
        "source_key",
        "text_key",
        "identity_form",
        "identity",
        "setup",
        "setup_year",
        "setup_term",
        "first_month",
        "class",
        "class_name",
        "use",
    }
)
"""The names a review form sends that no row's place decides."""


def by_assignment(page: str) -> dict[str, tuple[bool, str | None, str | None]]:
    """What a page's form sends for each row of its text, by the row's title: the tick, the
    radio answer and the list's pick."""
    form = sent_from(page)
    draft = read_grade_report(form["report_text"]).draft
    assert draft is not None
    titles = [row.assignment.text for category in draft.categories for row in category.rows]
    positions = grade_routes.positions_of(draft)
    return {
        title: (f"select.{at}" in form, form.get(f"match.{at}"), form.get(f"choose.{at}"))
        for at, title in zip(positions.rows, titles, strict=True)
    }


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("name", ["answered", "unanswered"])
@pytest.mark.parametrize(("shown", "sent"), list(CHANGED_ROWS.values()), ids=list(CHANGED_ROWS))
def test_a_changed_text_keeps_no_row_s_tick_and_ticks_what_a_fresh_review_does(
    route: str, name: str, shown: str, sent: str, tmp_path: pathlib.Path
) -> None:
    """A text that changed after its review is reviewed fresh before any field a row's place
    names is read: the answers no row decides stay, and every row shows what a fresh review
    shows."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = {**sent_from(review_page(browser, shown)), "class_name": "Bio Lab"}
        del form["select.5"]
        if name == "answered":
            form["identity"] = "hers"
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data={**form, "report_text": sent}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())
        fresh = review_page(browser, sent)

    assert answer.status_code == 409, answer.text[:300]
    assert problem_said(answer.text) == (
        f"{grade_routes.TEXT_CHANGED} {grade_routes.TEXT_KEPT_ANSWER_AGAIN}"
    )
    returned = sent_from(answer.text)
    assert returned["report_text"] == sent
    assert returned["class_name"] == "Bio Lab"
    assert returned.get("identity") == ("hers" if name == "answered" else None)
    assert by_assignment(answer.text) == by_assignment(fresh)
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("name", ["answered", "unanswered"])
def test_rows_swapped_after_review_carry_no_tick_or_answer_to_each_other(
    route: str, name: str, tmp_path: pathlib.Path
) -> None:
    """Two rows that differ in tick and answer, sent back in each other's places: neither
    assignment takes the other's tick or answer."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = sent_from(review_page(browser, RETITLED_NO_LINE))
        pick = form["choices.5"].split()[0]
        form.update({"choose.5": pick, "select.5": "1", "match.6": "different"})
        form.pop("select.6", None)
        if name == "answered":
            form["identity"] = "confirmed"
        sent = rows_moved(RETITLED_NO_LINE, "| Zebra", "| Yarrow")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data={**form, "report_text": sent}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())
        fresh = review_page(browser, sent)

    assert answer.status_code == 409, answer.text[:300]
    rows = by_assignment(answer.text)
    assert rows["Yarrow Pressing"] == (False, None, "")
    assert rows["Zebra Field Notes"] == (False, None, "")
    assert rows == by_assignment(fresh)
    assert sent_from(answer.text).get("identity") == ("confirmed" if name == "answered" else None)
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize(
    "damaged",
    [
        {"match.8": "xyz"},
        {"select.5": "yes"},
        {"choose.6": "not a result"},
        {"candidates.7": "a  b"},
        {"select.x": "1"},
    ],
    ids=["match of a row gone", "tick", "pick", "candidates", "tick by no place"],
)
def test_a_changed_text_reads_no_row_s_field_so_a_damaged_one_changes_nothing(
    route: str, damaged: dict[str, str], tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    sent = row_left_out(REPORT, "| Osmosis")
    with at(settings) as browser:
        form = {**answered(review_page(browser)), **damaged, "report_text": sent}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409, answer.text[:300]
    assert escape(grade_routes.TEXT_CHANGED) in answer.text
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize(
    "damaged",
    [
        {"revision": "007"},
        {"acceptance_id": "acceptance-x"},
        {"identity": "maybe"},
        {"class": "klass-1:none"},
        {"first_month": "13"},
        {"use": "later"},
        {"color": "red"},
    ],
    ids=["revision", "acceptance", "identity", "class", "month", "use", "another form's"],
)
def test_a_changed_text_with_a_damaged_field_no_row_decides_is_refused(
    route: str, damaged: dict[str, str], tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    sent = row_left_out(REPORT, "| Osmosis")
    with at(settings) as browser:
        form = {**answered(review_page(browser)), **damaged, "report_text": sent}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text[:300]
    assert escape(grade_routes.NOT_WHOLE) in answer.text
    assert escape(sent.splitlines()[0]) in answer.text
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("text", ["unchanged", "changed"])
@pytest.mark.parametrize(
    "case",
    ["text_key left out", "text_key twice", "text_key malformed", "report_text twice"],
)
def test_the_text_and_its_key_each_come_once_whether_or_not_the_text_changed(
    route: str, text: str, case: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form: dict[str, str | list[str]] = {**answered(review_page(browser))}
        reviewed_text = str(form["report_text"])
        if text == "changed":
            form["report_text"] = row_left_out(reviewed_text, "| Osmosis")
        if case == "text_key left out":
            del form["text_key"]
        elif case == "text_key twice":
            form["text_key"] = [str(form["text_key"])] * 2
        elif case == "text_key malformed":
            form["text_key"] = str(form["text_key"]).upper()
        else:
            form["report_text"] = [str(form["report_text"]), reviewed_text]
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text[:300]
    assert escape(grade_routes.NOT_WHOLE) in answer.text
    assert after == before


def class_question(page: str) -> str:
    """The class question as the review's page writes it."""
    return page.split('id="class-question"', 1)[1].split("</fieldset>", 1)[0]


def classes_checked(page: str) -> list[str]:
    """Each class choice the review's page shows checked."""
    return re.findall(r'name="class" value="([^"]*)" checked', class_question(page))


def checked_in_her_class(browser: TestClient) -> dict[str, str]:
    """The other section's review checked with "It's the same class as" her saved class, the
    name answered and nothing ticked: the page it returns asks its rows' questions in that
    class."""
    first_saved(browser)
    page = review_page(browser, OTHER_SECTION)
    offered = [value for _, name, value in form_values(page, SAVE) if name == "class"]
    form = {**unticked(sent_from(page)), "identity": "confirmed", "class": offered[-1]}
    checked = browser.post(CHECK, data=form, headers=PAGE)
    assert checked.status_code == 200, checked.text[:300]
    assert classes_checked(checked.text) == [offered[-1]]
    again = sent_from(checked.text)
    assert again["class"] == offered[-1]
    assert {"candidates.5", "choices.6"} <= again.keys()
    return again


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("case", ["a conflict on one row", "the name unanswered"])
def test_a_review_returned_to_correct_an_answer_keeps_the_class_chosen(
    route: str, case: str, tmp_path: pathlib.Path
) -> None:
    """The page asking for a correction is the review in the class the page chose, with its
    rows' questions, choices and answers."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = checked_in_her_class(browser)
        pick = form["choices.6"].split()[0]
        form.update({"match.5": form["candidates.5"], "match.6": "different", "choose.6": pick})
        if case == "the name unanswered":
            del form["identity"]
            form["choose.6"] = ""
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text[:300]
    assert sent_from(answer.text) == form
    if case == "a conflict on one row":
        assert marked(answer.text) == {6}
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("name", ["answered", "unanswered"])
def test_a_changed_text_is_reviewed_in_the_class_chosen(
    route: str, name: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = checked_in_her_class(browser)
        if name == "unanswered":
            del form["identity"]
        sent = OTHER_SECTION.replace("| 27.0    |", "|  27.0   |")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data={**form, "report_text": sent}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409, answer.text[:300]
    returned = sent_from(answer.text)
    assert returned["class"] == form["class"]
    assert {"candidates.5", "choices.5", "candidates.6", "choices.6"} <= returned.keys()
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_page_saved_before_is_shown_again_in_the_class_chosen(
    route: str, tmp_path: pathlib.Path
) -> None:
    """The save that recorded the page named its class code for her class, so the page shown
    again reads in that class with no question about it."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = {**checked_in_her_class(browser), "match.5": "different", "match.6": "different"}
        assert browser.post(SAVE, data=unticked(form), headers=PAGE).status_code == 303
        answer = browser.post(route, data={**form, "select.5": "1"}, headers=PAGE)

    assert answer.status_code == 200, answer.text[:300]
    assert escape(grade_routes.SAVED_ELSEWHERE) in answer.text
    assert 'name="class"' not in answer.text
    assert "Microscope Practice" in answer.text


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_tick_on_a_row_still_asking_marks_the_row_and_keeps_everything(
    route: str, tmp_path: pathlib.Path
) -> None:
    """A tick on a row whose question is open is answered on Check as on Save: the row is marked
    with its question, and nothing is lost."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = {**as_sent(review_page(browser, RETITLED)), "select.5": "1"}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text[:300]
    assert problem_said(answer.text).startswith(
        f"{grade_routes.CHOOSE_WHICH} {grade_routes.CORRECT_THE_MARKED}"
    )
    assert marked(answer.text) == {5}
    assert sent_from(answer.text) == form
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("ticks", [("1",), ("1", "5")], ids=["a saved category", "mixed"])
def test_a_tick_on_a_value_not_new_is_answered_on_check_as_on_save(
    route: str, ticks: tuple[str, ...], tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        form = as_sent(review_page(browser, RETITLED))
        form.update({f"select.{position}": "1" for position in ticks})
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409, answer.text[:300]
    assert escape(grade_routes.NOT_NEW) in answer.text
    assert marked(answer.text) == set()
    assert after == before


# ------------------------------------------------------------- the ticks a returned page keeps

RESCORED = REPORT.replace(
    "| Microscope Practice                | 27.0    |",
    "| Microscope Practice                | 28.0    |",
)
"""Wren's report with one lab rescored, which another tab saves."""


def answered_and_ticked(browser: TestClient) -> dict[str, str]:
    """The retitled report's review after the report's first save, its first renamed row
    answered as the saved result it asks about and ticked: a save takes that tick only with the
    answer applied."""
    first_saved(browser)
    form = as_sent(review_page(browser, RETITLED))
    form.update({"match.5": form["candidates.5"], "select.5": "1"})
    return form


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_tick_its_kept_answer_makes_ready_is_kept_when_another_tab_saved(
    route: str, tmp_path: pathlib.Path
) -> None:
    """The review returned after another tab's save keeps each tick a save could take with the
    answers it keeps, and says the answers are kept only when every answer and tick is."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered_and_ticked(browser)
        other = browser.post(SAVE, data=as_sent(review_page(browser, RESCORED)), headers=PAGE)
        assert other.status_code == 303, other.text[:300]
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())
        saved = browser.post(SAVE, data=sent_from(answer.text), headers=PAGE)

    assert answer.status_code == 409, answer.text[:300]
    assert escape(grade_routes.CHANGED_WHILE_REVIEWING) in answer.text
    returned = sent_from(answer.text)
    assert (returned["match.5"], returned["select.5"]) == (form["match.5"], "1")
    assert problem_said(answer.text) == (
        f"{grade_routes.CHANGED_WHILE_REVIEWING} {grade_routes.BOTH_KEPT}"
    )
    assert after == before
    assert saved.status_code == 303, saved.text[:300]
    assert decision_of(settings, "Zebra") == ("answer", form["candidates.5"])


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("why", ["its value not new", "its row's answer not fitting"])
def test_a_tick_dropped_from_a_returned_page_asks_for_the_answers_again(
    route: str, why: str, tmp_path: pathlib.Path
) -> None:
    """A tick a save can't take with the answers kept is dropped, and the page says to check
    the answers again: a value saved before, or a row another tab answered first."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered_and_ticked(browser)
        if why == "its value not new":
            form["select.1"] = "1"
        else:
            other = {**form, "match.5": "different"}
            assert browser.post(SAVE, data=other, headers=PAGE).status_code == 303
            form["acceptance_id"] = sent_from(review_page(browser, RETITLED))["acceptance_id"]
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 409, answer.text[:300]
    returned = sent_from(answer.text)
    if why == "its value not new":
        assert escape(grade_routes.NOT_NEW) in answer.text
        assert (returned["match.5"], returned["select.5"]) == (form["match.5"], "1")
        assert "select.1" not in returned
    else:
        assert "match.5" not in returned
        assert "select.5" not in returned
    assert problem_said(answer.text).endswith(grade_routes.TEXT_KEPT_ANSWER_AGAIN)
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("use", ["sent", "left to its default"])
def test_a_page_saved_before_keeps_a_tick_its_kept_answer_makes_ready(
    route: str, use: str, tmp_path: pathlib.Path
) -> None:
    """A page sent again under the acceptance ID a save recorded, now with a row answered and
    ticked that save left alone: the row's answer and its tick are offered again. The save
    joined the report, so a choice of its use answers nothing now."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered_and_ticked(browser)
        if use == "left to its default":
            del form["use"]
        left_alone = {
            name: value for name, value in form.items() if name not in {"match.5", "select.5"}
        }
        assert browser.post(SAVE, data=left_alone, headers=PAGE).status_code == 303
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 200, answer.text[:300]
    assert escape(grade_routes.SAVED_ELSEWHERE) in answer.text
    returned = sent_from(answer.text)
    assert (returned["match.5"], returned["select.5"]) == (form["match.5"], "1")
    assert "use" not in returned
    kept = (
        grade_routes.BOTH_KEPT
        if use == "left to its default"
        else grade_routes.TEXT_KEPT_ANSWER_AGAIN
    )
    assert problem_said(answer.text) == (
        f"{grade_routes.SAVED_ELSEWHERE} {kept} See what was saved"
    )
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_changed_text_ticks_only_what_its_fresh_review_ticks(
    route: str, tmp_path: pathlib.Path
) -> None:
    """A page whose text changed after review keeps no row's answer or tick: its rows show
    what a fresh review shows, and the page asks for the answers again."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered_and_ticked(browser)
        sent = RETITLED.replace("| 27.0    |", "|  27.0   |")
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data={**form, "report_text": sent}, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())
        fresh = sent_from(review_page(browser, sent))

    assert answer.status_code == 409, answer.text[:300]
    returned = sent_from(answer.text)
    assert returned["identity"] == form["identity"]
    assert "match.5" not in returned
    ticked = {name for name in returned if name.startswith("select.")}
    assert ticked == {name for name in fresh if name.startswith("select.")}
    assert "select.5" not in ticked
    assert problem_said(answer.text) == (
        f"{grade_routes.TEXT_CHANGED} {grade_routes.TEXT_KEPT_ANSWER_AGAIN}"
    )
    assert after == before


def test_the_text_is_read_first_and_a_changed_one_reads_no_row_s_field(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The names each read of the form allows, pinned: the text and its key alone, then every
    name of the text's own review when it is the text reviewed, and only the names no row's
    place decides when it isn't; a changed text never reaches the reading of the rows."""
    reads: list[tuple[frozenset[str], dict[str, object]]] = []
    ran: list[str] = []
    real_fields_of = fields_of

    async def read(
        request: Request, allowed: frozenset[str], **options: object
    ) -> tuple[dict[str, str], bool]:
        reads.append((allowed, options))
        return await real_fields_of(request, allowed, **options)  # type: ignore[arg-type]

    monkeypatch.setattr(grade_routes, "fields_of", read)
    for name in ("page_values", "row_values"):
        original = getattr(grade_routes, name)

        def watched(
            *args: object, _original: Callable[..., object] = original, _name: str = name
        ) -> object:
            ran.append(_name)
            return _original(*args)

        monkeypatch.setattr(grade_routes, name, watched)
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser))
        reads.clear()
        unchanged = browser.post(CHECK, data=form, headers=PAGE)
        unchanged_reads, unchanged_ran = list(reads), list(ran)
        reads.clear()
        ran.clear()
        sent = row_left_out(form["report_text"], "| Osmosis")
        changed = browser.post(CHECK, data={**form, "report_text": sent}, headers=PAGE)
    positions = positions_on(changed.text)
    text_only = frozenset({"report_text", "text_key"})

    assert unchanged.status_code == 200
    assert changed.status_code == 409
    whole = positions_on(unchanged.text).names
    assert [allowed for allowed, _ in unchanged_reads] == [text_only, whole]
    assert [allowed for allowed, _ in reads] == [text_only, POSITION_FREE]
    assert {name.split(".")[0] for name in positions.names} - POSITION_FREE == {
        "select",
        "candidates",
        "choices",
        "match",
        "choose",
    }
    assert "page_values" in unchanged_ran
    assert ran == []
    first_ignored = reads[0][1]["ignored"]
    rows_ignored = reads[1][1]["ignored"]
    assert callable(first_ignored)
    assert callable(rows_ignored)
    for name in ("identity", "select.5", "color", "class"):
        assert first_ignored(name), name
    for name in text_only:
        assert not first_ignored(name), name
    for name in ("select.5", "match.x", "choose", "candidates.12", "choices.0"):
        assert rows_ignored(name), name
    for name in (*POSITION_FREE, "color", "selects.1", "matched"):
        assert not rows_ignored(name), name
    assert reads[1][1]["may_be_absent"] == POSITION_FREE - grade_routes.ALWAYS


# ------------------------------------------------------------- each choice named by its assignment

SAME_SCORE = REPORT.replace(
    "| Cell Diagram             | 7.0     | 10.0    | 70.0    | Missing    | 09/26   |",
    "| IXL Practice             | 9.0     | 10.0    | 90.0    | Valid      | 09/22   |",
).replace(
    "| Microscope Practice                | 27.0    | 30.0    | 90.0    | Valid      | 09/24   |",
    "| IXL Practice                       | 9.0     | 10.0    | 90.0    | Valid      | 09/22   |",
)
"""Wren's report with a practice row in two categories, the same title, due date and score."""
SAME_SCORE_AWAY = SAME_SCORE.replace(
    "| IXL Practice             |", "| Yarrow Pressing          |"
).replace("| IXL Practice                       |", "| Zebra Field Notes                  |")
"""Both practice rows retitled away: each offers the two saved results."""
SAME_SCORE_LOWER = SAME_SCORE.replace(
    "| IXL Practice             | 9.0     | 10.0    | 90.0    |",
    "| IXL Practice             | 7.0     | 10.0    | 70.0    |",
)
"""A later copy of the report with the Homework / Practice row's score changed."""
TWINS = IXL.replace("| 8.0     | 10.0    | 80.0    |", "| 9.0     | 10.0    | 90.0    |")
"""Two practice rows in one category with the same title, due date and score."""
TWINS_AWAY = TWINS.replace("| IXL Practice         |", "| Zebra Field Notes    |").replace(
    "| IXL Practice             |", "| Yarrow Pressing          |"
)
"""The twin rows retitled away: each asks which of the saved results it is."""
ONE_IXL = REPORT.replace(
    "| Seed Germination Log | 18.0    | 20.0    | 90.0    | Valid      | 09/22   |",
    "| IXL Practice         | 9.0     | 10.0    | 90.0    | Valid      | 09/22   |",
)
"""Wren's report with one practice row, at row 1."""
PRACTICE: Final = "IXL Practice · due 09/22 · saved score 9.0 / 10.0 · Homework / Practice"


def named_choices(page: str, row: int) -> dict[str, str]:
    """Each result a row's list offers, by its value, with the words its option shows."""
    select = page.split(f'id="choose-{row}"', 1)[1].split("</select>", 1)[0]
    found = re.findall(r'<option value="([^"]*)"[^>]*>([^<]*)</option>', select)
    return {value: unescape(text) for value, text in found if value}


def named_candidates(page: str, row: int) -> dict[str, str]:
    """Each result a row's question offers by radio, by its value, with the words beside it."""
    found = re.findall(
        rf'<input type="radio" name="match\.{row}" value="(result-[0-9a-f]{{32}})"[^>]*>'
        r" <span>(.*?)</span></label>",
        page,
    )
    return {value: words(text) for value, text in found}


def every_control_named(page: str) -> list[list[str]]:
    """The words of each list's options and of each question's result radios on a page."""
    rows = {int(row) for row in re.findall(r'name="(?:choose|match)\.(\d+)"', page)}
    listed = [row for row in rows if f'id="choose-{row}"' in page]
    named = [list(named_choices(page, row).values()) for row in listed]
    named.extend(list(named_candidates(page, row).values()) for row in rows)
    return [labels for labels in named if labels]


def test_choices_that_share_a_title_and_due_date_are_told_apart_by_the_saved_score(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        first_saved(browser, IXL)
        page = review_page(browser, IXL_AWAY)
        form = as_sent(page)

    ids = form["choices.5"].split()
    expected = {
        "IXL Practice · due 09/22 · saved score 9.0 / 10.0",
        "IXL Practice · due 09/22 · saved score 8.0 / 10.0",
    }
    for row in (5, 6):
        options = named_choices(page, row)
        assert list(options) == ids
        assert set(options.values()) == expected
        assert named_candidates(page, row) == options


def test_choices_that_share_a_title_due_date_and_score_are_told_apart_by_category(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        first_saved(browser, SAME_SCORE)
        page = review_page(browser, SAME_SCORE_AWAY)

    for row in (6, 7):
        assert sorted(named_choices(page, row).values()) == [
            "IXL Practice · due 09/22 · saved score 9.0 / 10.0 · Homework / Practice",
            "IXL Practice · due 09/22 · saved score 9.0 / 10.0 · Labs",
        ]


def test_a_later_copy_kept_as_earlier_leaves_the_saved_score_as_saved(
    tmp_path: pathlib.Path,
) -> None:
    """The saved score is the result's current value, not the newest copy's."""
    with at(open_household(tmp_path)) as browser:
        first_saved(browser, SAME_SCORE)
        lower = {**as_sent(review_page(browser, SAME_SCORE_LOWER)), "use": "earlier"}
        kept = browser.post(SAVE, data=lower, headers=PAGE)
        assert kept.status_code == 303, kept.text
        page = review_page(browser, SAME_SCORE_AWAY)

    assert sorted(named_choices(page, 6).values()) == [
        "IXL Practice · due 09/22 · saved score 9.0 / 10.0 · Homework / Practice",
        "IXL Practice · due 09/22 · saved score 9.0 / 10.0 · Labs",
    ]


def test_two_results_of_one_report_are_told_apart_by_row_on_the_day_it_was_added_there(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The day is the household's: 02:00 UTC on October 8 is October 7 in New York."""
    with at(open_household(tmp_path)) as browser:
        late = FrozenClock(datetime(2026, 10, 8, 2, 0, tzinfo=UTC), ZoneInfo(FIXTURE_TIMEZONE))
        monkeypatch.setattr(store_of(browser), "_clock", late)
        first_saved(browser, TWINS)
        page = review_page(browser, TWINS_AWAY)

    for row in (5, 6):
        assert sorted(named_choices(page, row).values()) == [
            f"{PRACTICE} · report added October 7 · row 1 of that report",
            f"{PRACTICE} · report added October 7 · row 2 of that report",
        ]
        assert named_candidates(page, row) == named_choices(page, row)


def test_the_same_row_of_two_reports_added_the_same_day_is_numbered_the_same_way_each_time(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        first_saved(browser, ONE_IXL)
        twins = as_sent(review_page(browser, TWINS))
        different = {"match.5": "different", "match.6": "different", "select.5": "1"}
        saved = browser.post(SAVE, data={**twins, **different, "select.6": "1"}, headers=PAGE)
        assert saved.status_code == 303, saved.text
        first = review_page(browser, TWINS_AWAY)
        second = review_page(browser, TWINS_AWAY)

    second_added = f"{PRACTICE} · second report added August 19"
    options = named_choices(first, 5)
    assert sorted(options.values()) == [
        "Cell Diagram · due 09/26",
        f"{PRACTICE} · report added August 19",
        f"{second_added} · row 1 of that report",
        f"{second_added} · row 2 of that report",
    ]
    assert named_choices(second, 5) == options
    assert named_choices(second, 6) == options
    assert named_candidates(first, 5) == options


DIFFERENT_TWINS: Final = {
    "match.5": "different",
    "match.6": "different",
    "select.5": "1",
    "select.6": "1",
}
"""Both practice rows of ``TWINS`` saved as results of their own."""


def twins_after_one_practice(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> str:
    """``ONE_IXL`` and then ``TWINS`` saved late on October 7 where the household is, each its
    own report, the twins as results of their own; the class they went into."""
    late = FrozenClock(datetime(2026, 10, 8, 2, 0, tzinfo=UTC), ZoneInfo(FIXTURE_TIMEZONE))
    monkeypatch.setattr(store_of(browser), "_clock", late)
    first_saved(browser, ONE_IXL)
    twins = as_sent(review_page(browser, TWINS))
    saved = browser.post(SAVE, data={**twins, **DIFFERENT_TWINS}, headers=PAGE)
    assert saved.status_code == 303, saved.text
    return capture_class(store_of(browser), draft_of(ONE_IXL))


def last_shown_order(settings: Settings) -> dict[str, int]:
    """Each result by the acceptance order of the newest report that shows it."""
    with sqlite3.connect(f"file:{database(settings)}?mode=ro", uri=True) as db:
        found = db.execute(
            "SELECT o.result_id, MAX(r.acceptance_order) FROM grade_result_observations AS o "
            "JOIN grade_reports AS r ON r.report_id = o.report_id "
            "AND r.student_id = o.student_id GROUP BY o.result_id"
        ).fetchall()
    return {str(result): int(order) for result, order in found}


def reports_listed(page: str) -> list[str]:
    """The lines of class details' "Reports in this term", in its order, without their use."""
    listed = page.split("Reports in this term", 1)[1]
    return re.findall(r"<li>([^<]*): (?:Current|Kept as an earlier report)</li>", listed)


def report_named_by(label: str) -> str:
    """The words a practice choice's label names its report by."""
    return label.removeprefix(f"{PRACTICE} · ").split(" · ")[0]


@pytest.mark.parametrize("made_current", [False, True])
def test_a_choice_names_its_report_as_class_details_name_the_same_report(
    made_current: bool, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two reports added the same day, each the newest to show a different choice, and, made
    current by an action, a copy of the first."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        class_id = twins_after_one_practice(browser, monkeypatch)
        if made_current:
            made = confirm_current(store_of(browser), draft_of(ONE_IXL))
            assert isinstance(made, MadeCurrent), made
        page = review_page(browser, TWINS_AWAY)
        details = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    by_order = {
        1: "report added October 7",
        2: "second report added October 7",
        3: "report added October 7, made current October 7",
    }
    first = by_order[3] if made_current else by_order[1]
    second = f"{PRACTICE} · {by_order[2]}"
    last = last_shown_order(settings)
    for row in (5, 6):
        options = named_choices(page, row)
        assert sorted(options.values()) == [
            "Cell Diagram · due 09/26",
            f"{PRACTICE} · {first}",
            f"{second} · row 1 of that report",
            f"{second} · row 2 of that report",
        ]
        assert named_candidates(page, row) == options
        for result, label in options.items():
            if label.startswith(PRACTICE):
                assert report_named_by(label) == by_order[last[result]], (result, label)
    said = words(details.text)
    listed = ["Report added October 7", "Second report added October 7"]
    assert reports_listed(details.text) == listed
    if made_current:
        assert "Last shown in the second report added October 7" in said, said
        assert "B- Report added October 7 · Made current October 7" in said, said
    else:
        assert "Last shown in the report added October 7" in said, said


def projected_in_reverse(held: ScopeHeld) -> grade_review.ClassRecord:
    """What ``project`` gives, each result's latest observation listed in the other order, which
    is the order a row offers its choices in."""
    record = project(held)
    return replace(record, latest=dict(reversed(list(record.latest.items()))))


def test_a_choice_keeps_its_name_and_saves_its_own_result_whatever_order_it_is_shown_in(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        twins_after_one_practice(browser, monkeypatch)
        shown = review_page(browser, TWINS_AWAY)
        monkeypatch.setattr(gradebook, "project", projected_in_reverse)
        other = review_page(browser, TWINS_AWAY)
        (picked,) = (
            result
            for result, label in named_candidates(other, 5).items()
            if label.endswith("second report added October 7 · row 1 of that report")
        )
        form = {**unticked(as_sent(other), "5"), "select.5": "1", "match.5": picked}
        saved = browser.post(SAVE, data=form, headers=PAGE)

    assert saved.status_code == 303, saved.text
    for row in (5, 6):
        assert list(named_choices(other, row)) == list(reversed(named_choices(shown, row)))
        assert named_choices(other, row) == named_choices(shown, row)
        assert named_candidates(other, row) == named_candidates(shown, row)
    assert list(named_candidates(other, 5)).index(picked) != list(named_candidates(shown, 5)).index(
        picked
    )
    assert decision_of(settings, "Zebra Field Notes") == ("answer", picked)


def test_a_choice_last_shown_in_the_eleventh_report_added_one_day_says_eleventh(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, *same_day_drafts(10))
        twins = as_sent(review_page(browser, TWINS))
        saved = browser.post(SAVE, data={**twins, **DIFFERENT_TWINS}, headers=PAGE)
        assert saved.status_code == 303, saved.text
        page = review_page(browser, TWINS_AWAY)
        details = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)

    eleventh = f"{PRACTICE} · eleventh report added August 19"
    for row in (5, 6):
        options = sorted(named_choices(page, row).values())
        assert f"{eleventh} · row 1 of that report" in options, options
        assert f"{eleventh} · row 2 of that report" in options, options
    assert reports_listed(details.text)[-1] == "Eleventh report added August 19"


def test_a_check_that_answers_every_open_row_still_names_every_choice(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        first_saved(browser)
        form = as_sent(review_page(browser, RETITLED))
        answers = {"match.5": form["candidates.5"], "match.6": form["candidates.6"]}
        checked = browser.post(CHECK, data={**form, **answers}, headers=PAGE)

    assert checked.status_code == 200, checked.text
    for row in (5, 6):
        assert sorted(named_choices(checked.text, row).values()) == [
            "Cell Diagram · due 09/26",
            "Seed Germination Log · due 09/22",
        ]
    assert "result-" not in words(checked.text)


def test_no_review_state_shows_an_id_and_each_control_names_its_choices_apart(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = every_review_state(tmp_path, monkeypatch)
    named = 0
    for state, page in pages.items():
        assert "result-" not in words(page), state
        for labels in every_control_named(page):
            named += 1
            assert len(set(labels)) == len(labels), (state, labels)
    assert named > 0


def facts(
    title: str = "IXL Practice",
    *,
    due: Cell | None = (Presence.REPORTED, "09/22"),
    points: str = "9.0",
    category: str = "Homework / Practice",
    report: str = "report-1",
    order: int = 1,
    position: int = 1,
) -> "grade_review.ChoiceFacts":
    return grade_review.ChoiceFacts(
        title=(Presence.REPORTED, title),
        category=(Presence.REPORTED, category),
        due=due,
        points=(Presence.REPORTED, points) if points else (Presence.BLANK, ""),
        max_points=(Presence.REPORTED, "10.0"),
        report_id=report,
        report_order=order,
        position=position,
    )


ONE_NAME: Final = {"report-1": "report added August 19"}
"""Report names for choices that share one report."""


def test_a_choice_is_named_by_title_and_due_date_alone_when_those_tell_it_apart() -> None:
    labels = grade_routes.choice_labels(
        ["result-a", "result-b"],
        {"result-a": facts(), "result-b": facts("Cell Diagram")},
        names=ONE_NAME,
    )

    assert labels == {
        "result-a": "IXL Practice · due 09/22",
        "result-b": "Cell Diagram · due 09/22",
    }


def test_a_due_date_never_captured_is_said_and_never_filled_in() -> None:
    labels = grade_routes.choice_labels(
        ["result-a", "result-b", "result-c"],
        {
            "result-a": facts(due=None),
            "result-b": facts(due=(Presence.BLANK, ""), points=""),
            "result-c": facts(due=(Presence.BLANK, "")),
        },
        names=ONE_NAME,
    )

    assert labels == {
        "result-a": "IXL Practice · Due date not captured",
        "result-b": "IXL Practice · due left blank · saved score blank / 10.0",
        "result-c": "IXL Practice · due left blank · saved score 9.0 / 10.0",
    }


def test_the_last_tier_numbers_each_group_in_one_order_whatever_order_it_is_given() -> None:
    """Two reports one capture made current the same day share a name, so their choices go on
    to the row and then to their saved entry."""
    made = "report added August 19, made current August 20"
    offered = {
        "result-c": facts(report="report-3", order=3),
        "result-a": facts(report="report-2", order=2, position=2),
        "result-b": facts(report="report-2", order=2),
    }
    names = {"report-2": made, "report-3": made}

    labels = grade_routes.choice_labels(["result-c", "result-a", "result-b"], offered, names=names)

    tail = f"{made} · row 1 of that report"
    assert labels == {
        "result-b": f"{PRACTICE} · {tail} · saved entry 1 of 2",
        "result-c": f"{PRACTICE} · {tail} · saved entry 2 of 2",
        "result-a": f"{PRACTICE} · {made} · row 2 of that report",
    }
    assert grade_routes.choice_labels(list(reversed(offered)), offered, names=names) == labels


def test_report_text_that_repeats_a_later_tier_still_gives_distinct_labels() -> None:
    """A category written like the tiers after it ties a numbered label; the whole list is then
    numbered in the last tier's order."""
    tail = "report added August 19 · row 1 of that report · saved entry 1 of 2"
    offered = {
        "result-a": facts(order=1),
        "result-b": facts(order=2),
        "result-e": facts(category=f"Homework / Practice · {tail}", order=3),
    }

    labels = grade_routes.choice_labels(list(offered), offered, names=ONE_NAME)

    assert len(set(labels.values())) == 3
    assert labels["result-a"].endswith("row 1 of that report · saved entry 1 of 3")
    assert labels["result-b"].endswith("row 1 of that report · saved entry 2 of 3")
    assert labels["result-e"] == f"{PRACTICE} · {tail} · saved entry 3 of 3"


def test_a_choice_names_its_report_by_the_words_class_details_give_it() -> None:
    """The place word comes from the reports' acceptance order, never the order choices are
    given in."""
    names = report_names(same_day_reports(11), ZoneInfo(FIXTURE_TIMEZONE))
    offered = {
        "result-k": facts(report="report-11", order=11),
        "result-b": facts(report="report-2", order=2),
        "result-a": facts(report="report-1", order=1),
    }

    labels = grade_routes.choice_labels(list(offered), offered, names=names)

    assert labels == {
        "result-a": f"{PRACTICE} · report added October 9",
        "result-b": f"{PRACTICE} · second report added October 9",
        "result-k": f"{PRACTICE} · eleventh report added October 9",
    }
    given_otherwise = dict(reversed(offered.items()))
    assert grade_routes.choice_labels(list(given_otherwise), given_otherwise, names=names) == labels


# ------------------------------------------------------------- the script beside a row's list

SCRIPT = STYLESHEET.parent / "blossom.js"
REVIEW_LISTENER: Final = """  var review = document.querySelector("form.review-form");
  if (review) {
    review.addEventListener("change", function (event) {
      var name = event.target.name || "";
      /* An entry picked by hand from a grade row's list also answers the row with "Choose an
         existing assignment". A value the browser restores sends no change, and one a script
         sets isn't trusted, so neither moves the answer. */
      if (event.isTrusted && name.indexOf("choose.") === 0 && event.target.value) {
        var choose = review.querySelector(
          "input[type='radio'][name='match." + name.slice(7) + "'][value='choose']"
        );
        if (choose) {
          choose.checked = true;
        }
      }
      if (name.indexOf("kind-") !== 0 && name.indexOf("occurrence-") !== 0) {
        return;
      }
      if (name.indexOf("kind-") === 0) {
        var card = event.target.closest("article");
        var effect = card ? card.querySelector(".effect") : null;
        if (effect) {
          var base = effect.dataset.base === undefined ? effect.textContent : effect.dataset.base;
          var chosen = event.target.value === "TASK" ? "task" : "homework";
          /* A choice carried from a page before, marked beside the select,
             is the parent's whatever it is set to, the suggestion included. */
          var carried = card.querySelector("input[name='chosen-" + name.slice(5) + "']");
          effect.textContent = event.target.value === event.target.dataset.saved && !carried
            ? base
            : (base ? base + " " : "") + "The type becomes " + chosen + ", as chosen.";
        }
      }
      var button = review.querySelector("button.primary[disabled]");
      if (button) {
        button.disabled = false;
        button.removeAttribute("aria-disabled");
        button.classList.remove("done");
        button.textContent = button.dataset.changedLabel || button.textContent;
      }
    });
  }"""
"""The review forms' one listener, whole: only a trusted change of a row's list to an entry
selects that row's "Choose an existing assignment", before the inbox review's own branches."""


def test_only_an_entry_picked_by_hand_selects_choose_an_existing_assignment() -> None:
    """Nothing on load, on a page shown again or on a value restored moves a row's answer: the
    review form's one listener is pinned whole, no other line of the script names a row's
    answer or list, and the only other change listeners are the screenshot picker's, which lists
    the screenshots chosen, and its Replace picker's, which swaps one of them."""
    script = SCRIPT.read_text(encoding="utf-8")

    assert script.count(REVIEW_LISTENER) == 1
    rest = script.replace(REVIEW_LISTENER, "")
    assert [line for line in rest.splitlines() if "choose." in line or "match." in line] == []
    assert script.count('addEventListener("change"') == 3
    assert rest.count('    picker.addEventListener("change", chose);\n') == 1
    assert rest.count('        swap.addEventListener("change", swapped);\n') == 1


def test_a_check_answered_without_saving_lands_on_what_it_says_and_a_review_takes_no_focus(
    tmp_path: pathlib.Path,
) -> None:
    """The review as first shown takes no focus; a check that comes back unsaved puts the
    focus on its first line, the one place on the page that takes it."""
    with at(open_household(tmp_path)) as browser:
        shown = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE).text
        form = remembered_review(browser)
        form.update({"choose.6": form["choices.6"].split()[0], "select.6": "1"})
        answer = browser.post(CHECK, data=form, headers=PAGE)

    landing = re.findall(r"<[a-z0-9]+\b[^>]*\sautofocus\b[^>]*>", answer.text)
    assert re.findall(r"\sautofocus\b", shown) == []
    assert answer.status_code == 422, answer.text
    assert landing == ['<p class="problem" role="alert" id="problem" tabindex="-1" autofocus>']


def test_a_save_without_the_answer_about_her_name_describes_that_question_with_its_line(
    tmp_path: pathlib.Path,
) -> None:
    """The question about whose report this is carries the unsaved answer's line as its
    description, and takes the focus with it; the review as first shown describes it with
    nothing."""
    with at(open_household(tmp_path)) as browser:
        page = review_page(browser)
        form = sent_from(page)
        form.pop("identity", None)
        answer = browser.post(SAVE, data=form, headers=PAGE)

    assert '<fieldset class="choice identity" id="about-this-report">' in page
    assert answer.status_code == 422, answer.text
    assert escape(grade_routes.ANSWER_THE_NAME) in answer.text
    assert (
        '<fieldset class="choice identity" id="about-this-report" aria-describedby="problem">'
    ) in answer.text
    assert '<p class="problem" role="alert" id="problem" tabindex="-1" autofocus>' in answer.text


def test_a_returned_page_keeps_a_remembered_different_beside_a_pick_as_sent(
    tmp_path: pathlib.Path,
) -> None:
    """With scripts off, the conflict comes back with both answers as sent: the page itself
    never switches the row to "Choose an existing assignment"."""
    with at(open_household(tmp_path)) as browser:
        form = remembered_review(browser)
        form.update({"choose.6": form["choices.6"].split()[0], "select.6": "1"})
        answer = browser.post(CHECK, data=form, headers=PAGE)

    assert answer.status_code == 422, answer.text
    assert 'name="match.6" value="different" checked' in answer.text
    assert 'name="match.6" value="choose">' in answer.text
    assert f'value="{form["choose.6"]}" selected' in answer.text


# ------------------------------------------------------------- what a returned page keeps

Y2_REPORT = REPORT.replace("**2026-2027**", "**2025-2026**")
"""Wren's report for the year before, which another tab saves."""
Y2_NO_LINE = Y2_REPORT.replace("**Bramble, Wren**", "")
EDITED_LINE = REPORT.replace("**Bramble, Wren**", "**Bramble, W**")
"""Wren's report with its student line edited after review."""
POSITION_FREE_ANSWERS: Final = frozenset(
    {"identity", "setup", "setup_year", "setup_term", "first_month", "class", "class_name", "use"}
)
"""The answers a review form sends that no row's place decides."""


def answers_sent(form: dict[str, str]) -> dict[str, str]:
    """The answers among a form's fields: those no row's place decides, each row's radio, each
    row's nonempty pick and each tick, a class by its ID alone."""
    return {
        name: value.partition(":")[0] if name == "class" else value
        for name, value in form.items()
        if name in POSITION_FREE_ANSWERS
        or name.startswith(("match.", "select."))
        or (name.startswith("choose.") and value)
    }


def kept_as_said(posted: dict[str, str], answer: str, *, source: bool = False) -> bool:
    """Whether the returned page's form, sent unchanged, sends each answer posted as posted, and
    the page says its answers are kept exactly when it does, never after a changed text."""
    returned = answers_sent(sent_from(answer))
    every = all(returned.get(name) == value for name, value in answers_sent(posted).items())
    if 'id="problem"' in answer:
        said = problem_said(answer)
        assert (grade_routes.BOTH_KEPT in said) == (every and not source), said
        assert (grade_routes.TEXT_KEPT_ANSWER_AGAIN in said) == (not every or source), said
    return every


def month_selected(page: str) -> list[str]:
    """The month options a page marks selected, none where it asks no month."""
    found = re.search(
        r'<select id="first-month" name="first_month"[^>]*>(.*?)</select>', page, re.DOTALL
    )
    return [] if found is None else re.findall(r'<option value="([^"]*)" selected', found[1])


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("month", ["unsure", "8"])
def test_a_month_answer_is_kept_as_sent_when_another_tab_saved_another_year(
    route: str, month: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser), first_month=month)
        other = browser.post(SAVE, data=answered(review_page(browser, Y2_REPORT)), headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert other.status_code == 303
    assert answer.status_code == 409, answer.text[:300]
    assert problem_said(answer.text) == (
        f"{grade_routes.ANSWER_DOESNT_FIT} {grade_routes.TEXT_KEPT_ANSWER_AGAIN}"
    )
    assert month_selected(answer.text) == [month]
    assert sent_from(answer.text)["first_month"] == month
    assert "setup" not in sent_from(answer.text)
    assert not kept_as_said(form, answer.text)
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("month", ["unsure", "8"])
def test_a_changed_text_keeps_another_setup_as_typed_and_the_next_save_marks_it(
    route: str, month: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        typed = {"setup": "other", "setup_year": "2026-2027", "setup_term": ""}
        form = answered(review_page(browser), **typed)
        changed = form["report_text"].replace("| 7.0 ", "| 8.0 ")
        before = closed_world([database(settings)], leaving_out=())
        returned = browser.post(route, data={**form, "report_text": changed}, headers=PAGE)
        again_form = answered(returned.text, first_month=month)
        again = browser.post(SAVE, data=again_form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert returned.status_code == 409, returned.text[:300]
    assert problem_said(returned.text) == (
        f"{grade_routes.TEXT_CHANGED} {grade_routes.TEXT_KEPT_ANSWER_AGAIN}"
    )
    sent_back = sent_from(returned.text)
    assert {name: sent_back.get(name) for name in typed} == typed
    kept_as_said({**form, "report_text": changed}, returned.text, source=True)
    assert again.status_code == 422, again.text[:300]
    assert problem_said(again.text) == (
        f"{grade_routes.TERM_BLANK} {grade_routes.CORRECT_THE_MARKED} {grade_routes.BOTH_KEPT}"
    )
    assert kept_as_said(again_form, again.text)
    assert month_selected(again.text) == [month]
    for page in (returned.text, again.text):
        assert escape(grade_routes.ANSWER_DOESNT_FIT) not in page
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_an_edited_student_line_drops_the_answer_about_the_name(
    route: str, tmp_path: pathlib.Path
) -> None:
    """The answer about the name is bound to the line it answered: after an edited line the
    page asks it again, and saving that page confirms nothing."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser))
        returned = browser.post(route, data={**form, "report_text": EDITED_LINE}, headers=PAGE)
        sent_back = sent_from(returned.text)
        before = closed_world([database(settings)], leaving_out=())
        saved = browser.post(SAVE, data=sent_back, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert returned.status_code == 409, returned.text[:300]
    assert sent_back["identity_form"] != form["identity_form"]
    assert "identity" not in sent_back
    assert saved.status_code == 422, saved.text[:300]
    assert escape(grade_routes.ANSWER_THE_NAME) in saved.text
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("identity", ["hers", "misread", "not_hers"])
def test_a_changed_text_with_the_same_line_keeps_the_answer_about_the_name(
    route: str, identity: str, tmp_path: pathlib.Path
) -> None:
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser), identity=identity)
        changed = form["report_text"].replace("| 7.0 ", "| 8.0 ")
        returned = browser.post(route, data={**form, "report_text": changed}, headers=PAGE)

    assert returned.status_code == 409, returned.text[:300]
    assert sent_from(returned.text)["identity"] == identity


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_page_without_the_use_is_checked_and_saved_with_its_default(
    route: str, tmp_path: pathlib.Path
) -> None:
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser))
        del form["use"]
        answer = browser.post(route, data=form, headers=PAGE)

    assert answer.status_code == (200 if route == CHECK else 303), answer.text[:300]


CELL_SCORED = {score: REPORT.replace("| 7.0 ", f"| {score} ") for score in ("8.0", "9.0")}
"""Wren's report with its Cell Diagram scored again: once saved, each replaces the 7.0."""
SEED_SCORED = {
    score: REPORT.replace("| Seed Germination Log | 18.0 ", f"| Seed Germination Log | {score} ")
    for score in ("19.0", "17.0")
}
"""Wren's report with its Seed Germination Log scored again and the 7.0 a newer report replaced:
each starts on keeping the copy as an earlier report."""
ASKING_THE_USE: Final = {"current": CELL_SCORED, "earlier": SEED_SCORED}
"""The copies whose review asks the use, by the use it starts on."""


def use_asked_on(browser: TestClient, default: str) -> list[str]:
    """Wren's report saved, then for "earlier" a newer Cell Diagram saved over its 7.0; the two
    copies whose review asks the use starting on ``default``."""
    first_saved(browser)
    if default == "earlier":
        newer = as_sent(review_page(browser, CELL_SCORED["8.0"]))
        assert browser.post(SAVE, data=newer, headers=PAGE).status_code == 303
    return list(ASKING_THE_USE[default].values())


def use_on_record(settings: Settings) -> str:
    """The use the newest report was saved with."""
    with sqlite3.connect(f"file:{database(settings)}?mode=ro", uri=True) as db:
        found = db.execute(
            "SELECT use FROM grade_reports ORDER BY acceptance_order DESC LIMIT 1"
        ).fetchone()
    assert found is not None
    return str(found[0])


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("default", ["current", "earlier"])
def test_a_returned_page_that_newly_asks_the_use_checks_and_saves_its_default(
    route: str, default: str, tmp_path: pathlib.Path
) -> None:
    """A page that asked no use, returned with the use asked: the use starts where a fresh
    review of the same text starts, and saving the page as shown saves what saving that fresh
    review does in a household just like it."""
    settings = open_household(tmp_path / "returned")
    with at(settings) as browser:
        changed = use_asked_on(browser, default)[0]
        form = as_sent(review_page(browser))
        returned = browser.post(route, data={**form, "report_text": changed}, headers=PAGE)
        shown = sent_from(returned.text)
        _, said = outcome_of(browser, shown)
    twin = open_household(tmp_path / "fresh")
    with at(twin) as browser:
        use_asked_on(browser, default)
        fresh = as_sent(review_page(browser, changed))
        _, fresh_said = outcome_of(browser, fresh)

    assert "use" not in form
    assert returned.status_code == 409, returned.text[:300]
    offered = [value for _, name, value in form_values(returned.text, SAVE) if name == "use"]
    assert offered == ["current", "earlier"]
    assert shown["use"] == fresh["use"] == default
    kept_as_said({**form, "report_text": changed}, returned.text, source=True)
    assert use_on_record(settings) == use_on_record(twin) == default
    assert said == fresh_said


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("default", ["current", "earlier"])
def test_a_use_chosen_against_its_default_stays_checked_and_saved_while_it_is_asked(
    route: str, default: str, tmp_path: pathlib.Path
) -> None:
    """A page whose use was chosen against where it starts, returned with the use still asked
    and starting there: the choice stays checked as made, and saving the page saves it."""
    chosen = "earlier" if default == "current" else "current"
    settings = open_household(tmp_path)
    with at(settings) as browser:
        asking, changed = use_asked_on(browser, default)
        form = {**as_sent(review_page(browser, asking)), "use": chosen}
        returned = browser.post(route, data={**form, "report_text": changed}, headers=PAGE)
        fresh = sent_from(review_page(browser, changed))
        outcome_of(browser, sent_from(returned.text))

    assert returned.status_code == 409, returned.text[:300]
    assert fresh["use"] == default
    assert sent_from(returned.text)["use"] == chosen
    kept_as_said({**form, "report_text": changed}, returned.text, source=True)
    assert use_on_record(settings) == chosen


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("month", ["unsure", "8"])
def test_a_page_returned_for_the_name_says_when_another_tab_s_save_dropped_its_answers(
    route: str, month: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = {**sent_from(review_page(browser, NO_LINE)), "first_month": month}
        other = browser.post(SAVE, data=answered(review_page(browser, OTHER_CLASS)), headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert other.status_code == 303
    assert answer.status_code == 422, answer.text[:300]
    assert problem_said(answer.text) == (
        f"{grade_routes.NOTHING_SAVED} {grade_routes.ANSWER_THE_NAME} "
        f"{grade_routes.TEXT_KEPT_ANSWER_AGAIN}"
    )
    assert {"setup", "first_month"}.isdisjoint(sent_from(answer.text))
    assert not kept_as_said(form, answer.text)
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_page_returned_for_the_name_drops_a_class_another_tab_saved_into(
    route: str, tmp_path: pathlib.Path
) -> None:
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        page = review_page(browser, OTHER_SECTION)
        offered = [value for _, name, value in form_values(page, SAVE) if name == "class"]
        form = {**unticked(sent_from(page)), "class": offered[-1]}
        other = browser.post(SAVE, data=as_sent(review_page(browser, RESCORED)), headers=PAGE)
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert other.status_code == 303
    assert answer.status_code == 422, answer.text[:300]
    now = [value for _, name, value in form_values(answer.text, SAVE) if name == "class"]
    assert offered[-1] not in now
    assert "class" not in sent_from(answer.text)
    assert classes_checked(answer.text) == []
    assert problem_said(answer.text).endswith(grade_routes.TEXT_KEPT_ANSWER_AGAIN)
    assert not kept_as_said(form, answer.text)
    assert after == before


# ------------------------------------------------------------- the class a fresh review checks

SECOND_CLASS = OTHER_CLASS.replace("| **Biology** |", "| **Chemistry** |")
"""Wren's report as a second class's, under its own code and name."""


@pytest.mark.parametrize("saved", [True, False], ids=["saved classes offered", "no saved class"])
def test_a_fresh_review_checks_name_for_this_class_holding_the_report_s_class_name(
    saved: bool, tmp_path: pathlib.Path
) -> None:
    """A fresh review that asks the class checks "Name for this class" alone, the report's
    class name in its field, and the page sent as shown saves a class by that name."""
    with at(open_household(tmp_path)) as browser:
        if saved:
            first_saved(browser)
        page = review_page(browser, SECOND_CLASS)
        _, said = outcome_of(browser, as_sent(page))
        grades = words(browser.get(GRADES, headers=PAGE).text)

    asked = class_question(page)
    assert ("It's the same class as" in asked) == saved
    assert classes_checked(page) == ["new"]
    assert asked.count(" checked") == 1
    assert 'name="class_name" maxlength="60" size="12" value="Chemistry"' in asked
    assert "Chemistry" in said
    assert "Chemistry" in grades
    assert ("Biology" in grades) == saved


def test_a_fresh_review_offering_saved_classes_preselects_no_answer_about_the_name(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        first_saved(browser)
        page = review_page(browser, OTHER_SECTION)
    about = page.split('id="about-this-report"', 1)[1].split("</fieldset>", 1)[0]

    assert 'name="identity" value="confirmed"' in about
    assert "checked" not in about
    assert "identity" not in sent_from(page)
    assert classes_checked(page) == ["new"]


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("sent", ["the same class", "no class"])
def test_a_returned_review_checks_the_class_choice_as_sent_and_never_the_fresh_one(
    route: str, sent: str, tmp_path: pathlib.Path
) -> None:
    """A returned review shows the class choice the page sent: the same class stays checked,
    and a page that sent none comes back with none checked and the class marked to choose."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        first_saved(browser)
        page = review_page(browser, OTHER_SECTION)
        same = [value for _, name, value in form_values(page, SAVE) if name == "class"][-1]
        form = {**unticked(sent_from(page)), "class": same}
        if sent == "no class":
            del form["class"]
            form["identity"] = "confirmed"
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert answer.status_code == 422, answer.text[:300]
    assert classes_checked(answer.text) == ([same] if sent == "the same class" else [])
    if sent == "no class":
        assert problem_said(answer.text).startswith(grade_routes.CHOOSE_CLASS)
    assert answers_sent(sent_from(answer.text)) == answers_sent(form)
    assert after == before


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize(
    ("case", "said"),
    [
        ("the setup left out", grade_routes.NOT_WHOLE),
        ("the class left out", grade_routes.CHOOSE_CLASS),
        ("the setup left out and the class left out", grade_routes.NOT_WHOLE),
        ("the setup changed and the class left out", grade_routes.ANSWER_DOESNT_FIT),
    ],
)
def test_an_answer_that_doesn_t_fit_says_why_in_the_save_s_order(
    route: str, case: str, said: str, tmp_path: pathlib.Path
) -> None:
    """Each check the answers fail is read in the save's order: a question that changed since
    the page says the answer doesn't fit, then a setup the page asked and sent unanswered is a
    damaged form, then a class the page asked and left unanswered is marked."""
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = {**sent_from(review_page(browser, NO_LINE)), "identity": "confirmed"}
        if "changed" in case:
            year_before = {**sent_from(review_page(browser, Y2_NO_LINE)), "identity": "confirmed"}
            assert browser.post(SAVE, data=year_before, headers=PAGE).status_code == 303
        if "setup left out" in case:
            del form["setup"]
        if "class left out" in case:
            del form["class"]
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(route, data=form, headers=PAGE)
        after = closed_world([database(settings)], leaving_out=())

    assert escape(said) in answer.text, words(answer.text)[:600]
    if said == grade_routes.NOT_WHOLE:
        assert answer.status_code == 422
        assert escape(NO_LINE.splitlines()[0]) in answer.text
    elif said == grade_routes.CHOOSE_CLASS:
        assert answer.status_code == 422
        assert problem_said(answer.text) == (
            f"{grade_routes.CHOOSE_CLASS} {grade_routes.CORRECT_THE_MARKED} "
            f"{grade_routes.BOTH_KEPT}"
        )
        assert kept_as_said(form, answer.text)
    else:
        assert answer.status_code == 409
        assert escape(grade_routes.CHOOSE_CLASS) not in answer.text
        kept_as_said(form, answer.text)
    assert after == before


@pytest.mark.parametrize("text", ["unchanged", "changed"])
def test_the_retry_page_says_the_answers_are_kept_only_for_the_text_its_page_carried(
    text: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser, STRAY))
        if text == "changed":
            form["report_text"] = REPORT
        del browser.app.state.grade_name_key  # type: ignore[attr-defined]
        unreadable(tmp_path, monkeypatch)
        retry = browser.post(SAVE, data=form, headers=PAGE)

    assert retry.status_code == 500
    kept = grade_routes.BOTH_KEPT if text == "unchanged" else grade_routes.TEXT_KEPT_ANSWER_AGAIN
    assert problem_said(retry.text).endswith(kept)


RETURNS: Final = (
    "as posted",
    "another year saved",
    "her class saved",
    "text changed",
    "name unanswered",
    "saved before",
)
"""Each way a check or a save answers with the review again."""
ANSWERED: Final[dict[str, dict[str, str]]] = {
    "month untouched": {"first_month": ""},
    "month not sure": {"first_month": "unsure"},
    "month August": {"first_month": "8"},
    "setup another": {"setup": "other", "setup_year": "2026-2027", "setup_term": "T2"},
    "setup another partly typed": {"setup": "other", "setup_year": "2026-27", "setup_term": ""},
    "class named blank": {"class": "new", "class_name": ""},
    "use earlier": {"use": "earlier"},
    "name misread": {"identity": "misread"},
}
"""A first review's answers, each beside the page's defaults."""


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("answers", list(ANSWERED.values()), ids=list(ANSWERED))
@pytest.mark.parametrize("how", RETURNS)
def test_a_returned_page_sends_back_each_answer_as_sent_or_says_to_check_them_again(
    route: str, answers: dict[str, str], how: str, tmp_path: pathlib.Path
) -> None:
    """Whatever returns the review, each answer it sends back is the one posted, never one made
    from it, and it says the answers are kept exactly when every one is sent back."""
    if how == "as posted" and route == SAVE:
        return
    settings = open_household(tmp_path)
    with at(settings) as browser:
        form = answered(review_page(browser), **answers)
        if how == "another year saved":
            first_saved(browser, Y2_REPORT)
        elif how == "her class saved":
            first_saved(browser, RESCORED)
        elif how == "text changed":
            form["report_text"] = form["report_text"].replace("| 7.0 ", "| 8.0 ")
        elif how == "name unanswered":
            del form["identity"]
        elif how == "saved before":
            ready = browser.post(SAVE, data=unticked(answered(review_page(browser))), headers=PAGE)
            assert ready.status_code == 303
            form["acceptance_id"] = sent_from(review_page(browser))["acceptance_id"]
        answer = browser.post(route, data=form, headers=PAGE)

    if answer.status_code == 303 or f'action="{SAVE}"' not in answer.text:
        return
    returned = answers_sent(sent_from(answer.text))
    for name, value in answers_sent(form).items():
        if name in returned and (name, returned[name]) != ("identity", "shown"):
            assert returned[name] == value, (name, value)
    every = kept_as_said(form, answer.text, source=how == "text changed")
    assert every or answer.status_code != 200 or how != "as posted"


ROW_ANSWERS: Final = ("radio and tick", "pick alone", "a different assignment", "same class")
"""A row's answers on the retitled report, and the year's class chosen on another section's."""


@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
@pytest.mark.parametrize("answer", ROW_ANSWERS)
@pytest.mark.parametrize("how", [one for one in RETURNS if one != "another year saved"])
def test_a_returned_page_sends_back_each_row_and_class_answer_as_sent_or_says_so(
    route: str, answer: str, how: str, tmp_path: pathlib.Path
) -> None:
    if how == "as posted" and route == SAVE:
        return
    settings = open_household(tmp_path)
    with at(settings) as browser:
        if answer == "same class":
            form = checked_in_her_class(browser)
            text = OTHER_SECTION
        else:
            first_saved(browser)
            text = RETITLED
            form = as_sent(review_page(browser, RETITLED))
            if answer == "radio and tick":
                form.update({"match.5": form["candidates.5"], "select.5": "1"})
            elif answer == "pick alone":
                form["choose.5"] = form["choices.5"].split()[0]
            else:
                form["match.5"] = "different"
        if how == "her class saved":
            other = browser.post(SAVE, data=as_sent(review_page(browser, RESCORED)), headers=PAGE)
            assert other.status_code == 303, other.text[:300]
        elif how == "text changed":
            form["report_text"] = form["report_text"].replace("| 27.0    |", "|  27.0   |")
        elif how == "name unanswered":
            del form["identity"]
        elif how == "saved before":
            ready = browser.post(SAVE, data=unticked(form), headers=PAGE)
            assert ready.status_code in (303, 422), ready.text[:300]
            form["acceptance_id"] = sent_from(review_page(browser, text))["acceptance_id"]
        answer_page = browser.post(route, data=form, headers=PAGE)

    if answer_page.status_code == 303 or f'action="{SAVE}"' not in answer_page.text:
        return
    returned = answers_sent(sent_from(answer_page.text))
    for name, value in answers_sent(form).items():
        if name in returned and (name, returned[name]) != ("identity", "shown"):
            assert returned[name] == value, (name, value)
    every = kept_as_said(form, answer_page.text, source=how == "text changed")
    assert every or answer_page.status_code != 200 or how != "as posted"


def test_every_answer_a_returned_page_may_keep_has_its_one_rule_and_one_builder() -> None:
    """Every name the review form sends but those the review mints again has an entry in the
    table that decides whether a returned page keeps it, and every returned review's fields are
    the form's as sent or come through that one function."""
    minted = {name for name, field in grade_routes.FORM.items() if field.where == "always"}
    assert set(grade_routes.KEPT_BY) == set(grade_routes.FORM) - minted
    assert set(grade_routes.KEPT_BY) - grade_routes.ANSWER_NAMES == {"candidates", "choices"}
    assert set(grade_routes.KEPT_BY) >= grade_routes.ANSWER_NAMES
    tree = ast.parse(inspect.getsource(grade_routes))
    built: list[tuple[str, str]] = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        for call in ast.walk(function):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
                continue
            if call.func.id == "review_page":
                given = {one.arg: ast.unparse(one.value) for one in call.keywords}
                built.append((function.name, given.get("fields", "")))
            elif call.func.id == "kept_on_return":
                built.append((function.name, "kept_on_return"))
    assert sorted(built) == sorted(
        [
            ("changed_text", "kept.fields"),
            ("changed_text", "kept_on_return"),
            ("refused_answers", "kept.fields"),
            ("refused_answers", "kept_on_return"),
            ("returned_page", "form.fields"),
            ("returned_page", "form.fields"),
            ("returned_page", "form.fields"),
            ("returned_page", "kept.fields"),
            ("returned_page", "kept.fields"),
            ("returned_page", "kept_on_return"),
            ("returned_page", "kept_on_return"),
        ]
    )
    assert not hasattr(grade_routes, "kept_fields")
    assert not hasattr(grade_routes, "all_kept")


def calls_in(source: str, name: str) -> list[str]:
    """The names each call in the function ``name`` of ``source`` calls, in the source's order."""
    found = next(
        one
        for one in ast.walk(ast.parse(source))
        if isinstance(one, ast.FunctionDef) and one.name == name
    )
    calls = [one for one in ast.walk(found) if isinstance(one, ast.Call)]
    calls.sort(key=lambda one: (one.lineno, one.col_offset))
    return [one.func.id for one in calls if isinstance(one.func, ast.Name)]


ASKED: Final = (
    "identity_asked",
    "setup_asked",
    "first_month_asked",
    "class_asked",
    "matches_asked",
    "use_asked",
)
"""Each check a save's answers must pass, in the save's order."""


def test_the_reason_an_answer_doesn_t_fit_reads_every_check_the_save_makes_in_its_order() -> None:
    """The save returns the answers over these checks and no other, and the reason a returned
    page gives reads each of them in the same order, so a check added to the save fails here
    before it can fall through to a reason no one chose."""
    checked = inspect.getsource(gradebook)
    save = [one for one in calls_in(checked, "_checked") if one.endswith("_asked")]
    assert save == ["answers_asked", "matches_asked", "use_asked"]
    composed = calls_in(inspect.getsource(grade_review), "answers_asked")
    assert composed == list(ASKED[:4])
    why = calls_in(inspect.getsource(grade_routes), "answers_why")
    assert [one for one in why if one in ASKED] == list(ASKED)


# ------------------------------------------------------------- homework class names

NAMES_BIOLOGY = draft_of(REPORT)
NAMES_GEOMETRY = draft_of(
    REPORT.replace("**07 BIO - C**", "**08 GEO - A**").replace("**Biology**", "**08 GEOMETRY**")
)
"""A second class of the year: 08 GEOMETRY, under the report code 08 GEO - A."""
NAMES_BIOLOGY_D = draft_of(REPORT.replace("**07 BIO - C**", "**07 BIO - D**"))
"""Another section's report: a second class with the official name Biology."""
MAPPING = "grade_homework_classes"
FIXTURE_NAMES = ["Algebra II", "English", "Science", "Spanish", "World History"]
"""The class names the fixture week's homework carries, in the page's order."""
INTRODUCTION = (
    "Homework and grade reports sometimes name one class differently. Choose which of her "
    "classes each homework name is. You choose once for each name. Homework pages still show "
    "each class name as it was written."
)
WAITING_NOTE = (
    "Classes come from grade reports. A name can wait until a report for its class is added."
)
NAME_CHANGED = "This class name changed while you were choosing. Nothing was saved. Check it again."
CHOOSE_A_CLASS = "Choose a class. Nothing was saved."
SAVE_UNKNOWN = "Blossom couldn't tell whether this was saved. Choosing again is safe."
NOT_CONNECTED = "Not connected yet."
NOT_CONNECTED_OPTION = "unconnected"
"""What a chooser sends for the option that removes a connection, which reads "Not connected"."""
NO_CLASS = "class-" + "0" * 32


@contextmanager
def naming(
    settings: Settings, *drafts: GradeReportDraft, homework: tuple[str, ...] = ()
) -> Iterator[TestClient]:
    """The household's own computer with each of ``drafts`` saved as a class and homework on
    record under each of ``homework``, beside the fixture week's."""
    with at(settings) as browser:
        store = store_of(browser)
        for draft in drafts:
            assert isinstance(save_grade(store, draft, key=SEED_KEY), GradeReportSaved)
        store.put_on_record(
            [homework_named(course, f"assignment-named-{n}") for n, course in enumerate(homework)],
            {},
        )
        yield browser


def name_blocks(page: str) -> list[str]:
    """Each homework class name's block on the page, in the page's order."""
    return re.findall(
        r'<section class="panel grade-card" aria-labelledby="name-\d+">.*?</section>',
        page,
        flags=re.DOTALL,
    )


def name_of(block: str) -> str:
    found = re.search(r'<h2 id="name-\d+" tabindex="-1">(.*?)</h2>', block, flags=re.DOTALL)
    assert found is not None, block
    return words(found[1])


def state_of_name(block: str) -> str:
    found = re.search(r"</h2>\s*<p>(.*?)</p>", block, flags=re.DOTALL)
    assert found is not None, block
    return words(found[1])


def chooser(block: str) -> tuple[str, list[tuple[str, str, bool]]]:
    """A block's label, and each option's value, words and whether it is the one selected."""
    label = re.search(r"<label[^>]*>(.*?)</label>", block, flags=re.DOTALL)
    assert label is not None, block
    options = [
        (value, unescape(text).strip(), bool(selected))
        for value, selected, text in re.findall(
            r'<option value="([^"]*)"( selected)?>([^<]*)</option>', block
        )
    ]
    return words(label[1]), options


def sent_by(block: str, **changed: str) -> dict[str, str]:
    """What a block's form sends with its chooser as it stands, but for ``changed``."""
    hidden = re.findall(r'<input type="hidden" name="([a-z]+)" value="([^"]*)">', block)
    selected = [value for value, _, chosen in chooser(block)[1] if chosen]
    fields = {name: unescape(value) for name, value in hidden}
    return {**fields, "class": selected[0] if selected else "", **changed}


def test_homework_class_names_lists_each_name_once_with_its_state_and_one_chooser(
    tmp_path: pathlib.Path,
) -> None:
    """Spellings that fold alike are one name, written as the spelling that sorts first."""
    homework = ("08 Geometry", "Geometry", "biology", "Biology", "BIOLOGY")
    with naming(
        open_household(tmp_path), NAMES_BIOLOGY, NAMES_GEOMETRY, homework=homework
    ) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        geometry = capture_class(store, NAMES_GEOMETRY)
        page = browser.get(HOMEWORK_CLASSES, headers=PAGE)
        asked = browser.get(HOMEWORK_CLASSES, params={"name": "Geometry"}, headers=PAGE)
    blocks = name_blocks(page.text)
    names = ["08 Geometry", "Algebra II", "BIOLOGY", "English", "Geometry", *FIXTURE_NAMES[2:]]
    choices = [(geometry, "08 GEOMETRY"), (biology, "Biology")]
    said = words(page.text)

    assert page.status_code == 200
    assert "<h1>Home&shy;work class names</h1>" in page.text
    assert INTRODUCTION in said
    assert "6 homework class names aren't connected to a class yet. " + WAITING_NOTE in said
    assert [name_of(block) for block in blocks] == names
    assert [state_of_name(block) for block in blocks] == [
        "Matched by name to 08 GEOMETRY.",
        NOT_CONNECTED,
        "Matched by name to Biology.",
        *[NOT_CONNECTED] * 5,
    ]
    for place, (name, block) in enumerate(zip(names, blocks, strict=True), start=1):
        label, options = chooser(block)
        matched = {"08 Geometry": geometry, "BIOLOGY": biology}.get(name)
        first = [] if matched else [("", "Choose a class", True)]
        last = [(NOT_CONNECTED_OPTION, "Not connected", False)] if matched else []
        assert f'<h2 id="name-{place}" tabindex="-1">' in block
        assert label == f"Class for {name}"
        assert options == [
            *first,
            *[(value, text, value == matched) for value, text in choices],
            *last,
        ]
        assert block.count("<form ") == block.count("<select ") == 1
        assert re.findall(r"<button[^>]*>([^<]*)</button>", block) == ["Save"]
        assert sent_by(block) == {
            "year": "2026-2027",
            "name": name,
            "shown": "unanswered",
            "class": matched or "",
        }
    assert asked.text == page.text


ADD_A_REPORT = "Add a grade report to connect these homework names to her classes."
NEXT_YEAR = "2027-2028"
"""A school year typed at the first save, which holds no class: the report's class is in its
own year."""
WITHOUT_A_CLASS = ["no school year", "a school year with no class"]
CONTROLS = ("<form", "<input", "<label", "<select", "<option", "<button", "<a ")


def no_fixture_week(tmp_path: pathlib.Path) -> Settings:
    """The pinned day with sign-in off and no fixture week, so no homework is on record."""
    return fixture_settings(
        BLOSSOM_TODAY=PLAN_DATE.isoformat(), BLOSSOM_FIXTURE_PATH="", **files_in(tmp_path)
    )


@contextmanager
def nothing_to_choose(
    settings: Settings, kind: str, *, homework: tuple[str, ...] = (), tasks: tuple[str, ...] = ()
) -> Iterator[TestClient]:
    """The household's own computer with homework on record under each of ``homework``, a task
    under each of ``tasks``, and no class a name could be: no school year at all, or a current
    school year that holds none."""
    with at(settings) as browser:
        store = store_of(browser)
        if kind == "a school year with no class":
            review = store.review_grade_report(
                NAMES_BIOLOGY, capture_key(NAMES_BIOLOGY), key=SEED_KEY
            )
            typed = replace(grade_answers(review), setup=(NEXT_YEAR, "T1"))
            saved = save_grade(store, NAMES_BIOLOGY, key=SEED_KEY, review=review, answers=typed)
            assert isinstance(saved, GradeReportSaved), saved
        current = store.grade_contexts().current
        assert current == (None if kind == "no school year" else (NEXT_YEAR, "T1"))
        assert current is None or store.homework_classes(current[0]).classes == ()
        work = [homework_named(course, f"homework-named-{n}") for n, course in enumerate(homework)]
        work += [
            homework_named(course, f"task-named-{n}").model_copy(
                update={"kind": AssignmentKind.TASK}
            )
            for n, course in enumerate(tasks)
        ]
        store.put_on_record(work, {})
        yield browser


def said_from_the_heading(page: str) -> str:
    """Homework class names as the words it reads, from its heading to the end of its main
    part."""
    return words("<h1>" + main_of(page).split("<h1>", 1)[1])


@pytest.mark.parametrize("kind", WITHOUT_A_CLASS)
def test_with_no_class_to_choose_one_name_waits_under_the_count_and_one_sentence(
    kind: str, tmp_path: pathlib.Path
) -> None:
    """The whole page: the count in the singular, the sentence about grade reports once, and
    the name's block, with nothing to choose or send."""
    with nothing_to_choose(no_fixture_week(tmp_path), kind, homework=("Geometry",)) as browser:
        page = browser.get(HOMEWORK_CLASSES, headers=PAGE)
    blocks = name_blocks(page.text)

    assert page.status_code == 200
    assert said_from_the_heading(page.text) == (
        "Home\u00adwork class names 1 homework class name isn't connected to a class yet. "
        f"{ADD_A_REPORT} Geometry {NOT_CONNECTED}"
    )
    assert page.text.count(f'<p class="note">{ADD_A_REPORT}</p>') == 1
    heading = '<h2 id="name-1" tabindex="-1"><span class="authored-text">Geometry</span></h2>'
    assert len(blocks) == 1
    assert heading in blocks[0]
    assert state_of_name(blocks[0]) == NOT_CONNECTED
    assert [control for control in CONTROLS if control in main_of(page.text)] == []


@pytest.mark.parametrize("kind", WITHOUT_A_CLASS)
def test_with_no_class_to_choose_every_name_on_record_waits_in_the_page_s_order(
    kind: str, tmp_path: pathlib.Path
) -> None:
    """Spellings that fold alike are one block, a task's class name is listed, and a name that
    holds markup is written as text."""
    markup = "<b>Art</b> & Design"
    homework = ("geometry", "Geometry", "GEOMETRY", "Biology", markup)
    settings = no_fixture_week(tmp_path)
    with nothing_to_choose(settings, kind, homework=homework, tasks=("Chorus",)) as browser:
        courses = [one.course for one in store_of(browser).all_assignments()]
        page = browser.get(HOMEWORK_CLASSES, headers=PAGE)
    blocks = name_blocks(page.text)
    names = [markup, "Biology", "Chorus", "GEOMETRY"]

    assert page.status_code == 200
    assert [written for _, written in grade_routes.names_on_record(courses)] == names
    assert said_from_the_heading(page.text) == " ".join(
        [
            "Home\u00adwork class names",
            "4 homework class names aren't connected to a class yet.",
            ADD_A_REPORT,
            *[f"{name} {NOT_CONNECTED}" for name in names],
        ]
    )
    assert page.text.count(f'<p class="note">{ADD_A_REPORT}</p>') == 1
    assert [name_of(block) for block in blocks] == names
    assert [state_of_name(block) for block in blocks] == [NOT_CONNECTED] * 4
    for place, (name, block) in enumerate(zip(names, blocks, strict=True), start=1):
        heading = f'<h2 id="name-{place}" tabindex="-1"><span class="authored-text">'
        assert f"{heading}{escape(name)}</span></h2>" in block
    assert "<b>" not in page.text
    assert [control for control in CONTROLS if control in main_of(page.text)] == []


@pytest.mark.parametrize("kind", WITHOUT_A_CLASS)
def test_with_no_class_and_no_homework_on_record_the_page_says_no_grade_reports_yet(
    kind: str, tmp_path: pathlib.Path
) -> None:
    with nothing_to_choose(no_fixture_week(tmp_path), kind) as browser:
        page = browser.get(HOMEWORK_CLASSES, headers=PAGE)

    assert page.status_code == 200
    assert "<h1>Home&shy;work class names</h1>" in page.text
    assert said_from_the_heading(page.text) == (
        "Home\u00adwork class names No grade reports yet. Add one to start."
    )
    assert name_blocks(page.text) == []
    assert "<form " not in page.text.split("<main", 1)[1]
    assert "connected" not in words(page.text)


def test_with_a_class_and_no_homework_on_record_the_page_is_its_heading_and_introduction(
    tmp_path: pathlib.Path,
) -> None:
    with naming(no_fixture_week(tmp_path), NAMES_BIOLOGY) as browser:
        page = browser.get(HOMEWORK_CLASSES, headers=PAGE)

    assert page.status_code == 200
    assert said_from_the_heading(page.text) == f"Home\u00adwork class names {INTRODUCTION}"
    assert name_blocks(page.text) == []


@pytest.mark.parametrize(
    ("kind", "changed", "status", "place"),
    [
        ("no school year", {}, 422, 2),
        ("no school year", {"class": ""}, 422, 2),
        ("no school year", {"name": "Latin"}, 422, None),
        ("a school year with no class", {}, 422, 2),
        ("a school year with no class", {"year": "2026-2027"}, 409, 2),
        ("a school year with no class", {"name": "Latin"}, 422, None),
    ],
)
def test_with_no_class_to_choose_a_post_is_refused_at_its_name_and_writes_nothing(
    kind: str, changed: dict[str, str], status: int, place: int | None, tmp_path: pathlib.Path
) -> None:
    """A name on the page hears the sentence in its block; one that isn't, first on the page.
    The whole file reads byte for byte the same."""
    settings = no_fixture_week(tmp_path)
    year = "2026-2027" if kind == "no school year" else NEXT_YEAR
    sent = {"year": year, "name": "Geometry", "shown": "unanswered", "class": NO_CLASS}
    said = NAME_CHANGED if status == 409 else CHOOSE_A_CLASS
    with nothing_to_choose(settings, kind, homework=("Biology", "Geometry")) as browser:
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(HOMEWORK_CLASSES, data={**sent, **changed})
        after = closed_world([database(settings)], leaving_out=())
    blocks = name_blocks(answer.text)
    first = "" if place else f"{said} "

    assert answer.status_code == status
    assert after == before
    assert any(name.endswith("rows of assignments") for name in before)
    assert any(name.endswith(f"rows of {MAPPING}") for name in before)
    assert said_from_the_heading(answer.text).startswith(
        f"Home\u00adwork class names {first}"
        "2 homework class names aren't connected to a class yet. "
        f"{ADD_A_REPORT} Biology {NOT_CONNECTED}"
    )
    assert words(answer.text).count(said) == 1
    assert answer.text.count('<p class="problem" role="alert" id="problem">') == 1
    assert [said in words(one) for one in blocks] == [n == place for n in (1, 2)]
    assert [control for control in CONTROLS if control in main_of(answer.text)] == []


@pytest.mark.parametrize(
    ("year", "status", "said"),
    [("2026-2027", 409, NAME_CHANGED), (NEXT_YEAR, 422, CHOOSE_A_CLASS)],
)
def test_an_answer_naming_a_class_of_another_school_year_is_refused_at_its_name(
    year: str, status: int, said: str, tmp_path: pathlib.Path
) -> None:
    """The current school year holds no class. The answer names a class on record, in the
    school year a page of its own year sends or in the current one, and writes nothing."""
    settings = no_fixture_week(tmp_path)
    kind, homework = "a school year with no class", ("Geometry", "Latin")
    with nothing_to_choose(settings, kind, homework=homework) as browser:
        biology = capture_class(store_of(browser), NAMES_BIOLOGY)
        sent = {"year": year, "name": "Latin", "shown": "unanswered", "class": biology}
        before = closed_world([database(settings)], leaving_out=())
        answer = browser.post(HOMEWORK_CLASSES, data=sent)
        after = closed_world([database(settings)], leaving_out=())
    blocks = name_blocks(answer.text)

    assert answer.status_code == status
    assert after == before
    assert before[f"{database(settings).name} rows of {MAPPING}"] == []
    assert [name_of(one) for one in blocks] == ["Geometry", "Latin"]
    assert [said in words(one) for one in blocks] == [False, True]
    assert words(answer.text).count(said) == 1
    assert [state_of_name(one) for one in blocks] == [NOT_CONNECTED] * 2
    assert [control for control in CONTROLS if control in main_of(answer.text)] == []


@pytest.mark.parametrize("homework", [(), ("Geometry",)])
@pytest.mark.parametrize("kind", [*WITHOUT_A_CLASS, "a class"])
def test_a_parent_s_grades_shows_the_link_and_no_count_whatever_is_on_record(
    kind: str, homework: tuple[str, ...], tmp_path: pathlib.Path
) -> None:
    settings = no_fixture_week(tmp_path)
    household = (
        naming(settings, NAMES_BIOLOGY, homework=homework)
        if kind == "a class"
        else nothing_to_choose(settings, kind, homework=homework)
    )
    with household as browser:
        family = browser.get(GRADES, headers=PAGE).text
        hers = browser.get(HER_GRADES, headers=PAGE).text

    assert family.count(f'<a href="{HOMEWORK_CLASSES}">Homework class names</a>') == 1
    assert "connected" not in words(family)
    assert "homework names" not in words(family)
    assert HOMEWORK_CLASSES not in hers


def test_a_parent_s_grades_gains_the_link_and_no_count(tmp_path: pathlib.Path) -> None:
    with naming(open_household(tmp_path), NAMES_BIOLOGY, homework=("Geometry",)) as browser:
        family = browser.get(GRADES, headers=PAGE).text
        hers = browser.get(HER_GRADES, headers=PAGE).text
        names = browser.get(HOMEWORK_CLASSES, headers=PAGE).text

    assert family.count(f'<a href="{HOMEWORK_CLASSES}">Homework class names</a>') == 1
    assert "connected" not in words(family)
    assert HOMEWORK_CLASSES not in hers
    assert "6 homework class names aren't connected to a class yet." in words(names)


def test_one_name_waiting_is_counted_in_the_singular_and_none_says_nothing(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        for block in name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[1:]:
            answer = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
            assert answer.status_code == 303
        one = words(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
        browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        none = words(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)

    assert "1 homework class name isn't connected to a class yet. " + WAITING_NOTE in one
    assert "connected to a class yet" not in none
    assert WAITING_NOTE not in none


def test_a_save_returns_to_its_own_row_which_then_reads_connected(
    tmp_path: pathlib.Path,
) -> None:
    """G3a-I1 through the page: the save writes the mapping's one row and nothing else, so each
    assignment's ID, class name as stored and history read byte for byte the same."""
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY, NAMES_GEOMETRY, homework=("Geometry",)) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        before = closed_world([database(settings)], leaving_out=(MAPPING,))
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[2]
        saved = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        again = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        after = closed_world([database(settings)], leaving_out=(MAPPING,))
        rows = as_stored(store, MAPPING)
        page = browser.get(HOMEWORK_CLASSES, headers=PAGE).text
    now = name_blocks(page)[2]

    assert name_of(block) == "Geometry"
    assert (saved.status_code, saved.headers["location"]) == (303, f"{HOMEWORK_CLASSES}#name-3")
    assert (again.status_code, again.headers["location"]) == (303, f"{HOMEWORK_CLASSES}#name-3")
    assert answers_in(rows) == [("2026-2027", "geometry", biology, "household")]
    assert after == before
    assert any(name.endswith("rows of assignments") for name in before)
    assert state_of_name(now) == "Connected to Biology."
    assert sent_by(now) == {
        "year": "2026-2027",
        "name": "Geometry",
        "shown": biology,
        "class": biology,
    }
    assert chooser(now)[1][0][1] != "Choose a class"
    assert "5 homework class names aren't connected to a class yet." in words(page)


def test_with_sign_in_on_a_parent_s_save_records_a_parent(tmp_path: pathlib.Path) -> None:
    with at(signed_in_household(tmp_path), client="192.0.2.10", host="testserver") as browser:
        signed_in(browser, THEIRS)
        store = store_of(browser)
        assert isinstance(save_grade(store, NAMES_BIOLOGY, key=SEED_KEY), GradeReportSaved)
        biology = capture_class(store, NAMES_BIOLOGY)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
        saved = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        rows = as_stored(store, MAPPING)

    assert saved.status_code == 303
    assert answers_in(rows) == [("2026-2027", "algebra ii", biology, "parent")]


def test_classes_that_share_an_official_name_say_their_class_code(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    drafts = (NAMES_BIOLOGY, NAMES_BIOLOGY_D, NAMES_GEOMETRY)
    with naming(settings, *drafts, homework=("Biology", "07 bio - d")) as browser:
        store = store_of(browser)
        section_d = capture_class(store, NAMES_BIOLOGY_D)
        blocks = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        saved = browser.post(HOMEWORK_CLASSES, data=sent_by(blocks[2], **{"class": section_d}))
        after = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)

    assert [name_of(block) for block in blocks[:3]] == ["07 bio - d", "Algebra II", "Biology"]
    assert state_of_name(blocks[0]) == "Matched by name to Biology (07 BIO - D)."
    assert state_of_name(blocks[2]) == NOT_CONNECTED
    assert [text for _, text, _ in chooser(blocks[2])[1]] == [
        "Choose a class",
        "08 GEOMETRY",
        "Biology (07 BIO - C)",
        "Biology (07 BIO - D)",
    ]
    assert saved.status_code == 303
    assert state_of_name(after[2]) == "Connected to Biology (07 BIO - D)."


def test_a_stale_page_is_refused_at_its_row_both_ways_and_writes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY, NAMES_GEOMETRY, homework=("Geometry",)) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        geometry = capture_class(store, NAMES_GEOMETRY)
        blocks = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        first = browser.post(HOMEWORK_CLASSES, data=sent_by(blocks[2], **{"class": biology}))
        rows = as_stored(store, MAPPING)
        answered = browser.post(HOMEWORK_CLASSES, data=sent_by(blocks[2], **{"class": geometry}))
        never = browser.post(
            HOMEWORK_CLASSES, data=sent_by(blocks[4], shown=biology, **{"class": geometry})
        )
        after = as_stored(store, MAPPING)

    assert first.status_code == 303
    assert (answered.status_code, never.status_code) == (409, 409)
    assert NAME_CHANGED in words(name_blocks(answered.text)[2])
    assert state_of_name(name_blocks(answered.text)[2]) == "Connected to Biology."
    assert NAME_CHANGED in words(name_blocks(never.text)[4])
    assert words(answered.text).count(NAME_CHANGED) == words(never.text).count(NAME_CHANGED) == 1
    assert after == rows


@pytest.mark.parametrize(
    ("changed", "at_its_row"),
    [
        ({"class": ""}, True),
        ({"class": NO_CLASS}, True),
        ({"class": "Biology"}, True),
        ({"class": NOT_CONNECTED_OPTION}, True),
        ({"shown": "none"}, True),
        ({"shown": ""}, True),
        ({"year": "2024-2025"}, True),
        ({"year": "this year"}, True),
        ({"name": "Latin"}, False),
        ({"name": ""}, False),
        ({"more": "1"}, True),
    ],
)
def test_no_class_chosen_or_an_unknown_class_year_or_name_is_refused_and_writes_nothing(
    changed: dict[str, str], at_its_row: bool, tmp_path: pathlib.Path
) -> None:
    """A name on the page hears the sentence at its row; one that isn't, at the top."""
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY, homework=("Geometry",)) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[2]
        answer = browser.post(
            HOMEWORK_CLASSES, data={**sent_by(block, **{"class": biology}), **changed}
        )
        rows = as_stored(store, MAPPING)
    blocks = name_blocks(answer.text)

    assert answer.status_code == 422
    assert words(answer.text).count(CHOOSE_A_CLASS) == 1
    assert [CHOOSE_A_CLASS in words(one) for one in blocks] == [
        at_its_row and place == 2 for place in range(len(blocks))
    ]
    assert rows == []


def test_a_form_with_a_field_left_out_is_refused(tmp_path: pathlib.Path) -> None:
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
        whole = sent_by(block, **{"class": biology})
        answers = [
            browser.post(HOMEWORK_CLASSES, data={k: v for k, v in whole.items() if k != left_out})
            for left_out in whole
        ]
        rows = as_stored(store, MAPPING)

    assert [answer.status_code for answer in answers] == [422] * 4
    assert rows == []


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (
            GradeReportNotSaved("refused"),
            "Blossom couldn't save this. Nothing was saved. Try again.",
        ),
        (GradeTransactionLost("lost"), SAVE_UNKNOWN),
    ],
)
def test_a_save_the_record_can_t_make_says_so_at_its_row(
    error: Exception, said: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: object, **kwargs: object) -> object:
        raise error

    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[1]
        monkeypatch.setattr(store, "connect_homework_class", refuse)
        answer = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        rows = as_stored(store, MAPPING)

    assert answer.status_code == 500
    assert said in words(name_blocks(answer.text)[1])
    assert words(answer.text).count(said) == 1
    assert rows == []


def test_an_answer_outlives_the_homework_that_carried_its_name(tmp_path: pathlib.Path) -> None:
    """The page lists a name only while homework carries it, and the answer applies again when
    the name returns, in another spelling too."""
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY, homework=("Geometry",)) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[2]
        browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        rows = as_stored(store, MAPPING)
        store._connection.execute("DELETE FROM assignments WHERE course = 'Geometry'")
        store._connection.commit()
        gone = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        kept = as_stored(store, MAPPING)
        store.put_on_record([homework_named("geometry", "assignment-back")], {})
        back = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)

    assert [name_of(one) for one in gone] == FIXTURE_NAMES
    assert kept == rows != []
    assert name_of(back[2]) == "geometry"
    assert state_of_name(back[2]) == "Connected to Biology."


def test_the_homework_class_page_reads_no_query_and_sends_no_text_in_an_address() -> None:
    """G3a-I11: neither endpoint takes a value from the address, and the answer to a save
    names a row by its place alone."""
    for endpoint in (grade_routes.homework_class_names, grade_routes.connect_homework_class):
        assert list(inspect.signature(endpoint).parameters) == ["request", "state"]
    assert grade_routes.NAME_AT == "/parent/grades/homework-classes#name-{n}"


def test_a_page_from_before_the_school_year_turned_is_refused_and_writes_nothing(
    tmp_path: pathlib.Path,
) -> None:
    """The page decides for the current school year alone."""
    earlier = draft_of(REPORT.replace("**2026-2027**", "**2025-2026**").replace("**T1**", "**T3**"))
    with naming(open_household(tmp_path), NAMES_BIOLOGY, earlier) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
        current = store.grade_contexts().current
        assert current == ("2026-2027", "T1")
        store.set_current_context(current, ("2025-2026", "T3"), "parent")
        answer = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
        rows = as_stored(store, MAPPING)

    assert answer.status_code == 409
    assert NAME_CHANGED in words(name_blocks(answer.text)[0])
    assert rows == []


@pytest.mark.parametrize(
    "kind",
    [
        "a new connection",
        "another class",
        "a parent's connection removed",
        "a name matched by name removed",
        "the same answer sent again",
        "two pages",
    ],
)
def test_a_school_year_that_turns_as_an_answer_arrives_refuses_it_and_writes_nothing(
    kind: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The current school year changes after the answer arrives and before the record's write.
    The write itself checks the year the page was for, so every kind of answer is refused and
    each year's rows read the same."""
    this_year, last_year = ("2026-2027", "T1"), ("2025-2026", "T3")
    earlier = draft_of(REPORT.replace("**2026-2027**", "**2025-2026**").replace("**T1**", "**T3**"))
    homework = ("08 Geometry", "Geometry")
    settings = open_household(tmp_path)
    with naming(settings, NAMES_BIOLOGY, NAMES_GEOMETRY, earlier, homework=homework) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        geometry = capture_class(store, NAMES_GEOMETRY)
        assert store.grade_contexts().current == this_year
        store.set_current_context(this_year, last_year, "parent")
        store.connect_homework_class(
            last_year[0], "English", shown=None, chosen=capture_class(store, earlier), role="parent"
        )
        store.set_current_context(last_year, this_year, "parent")
        first = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        if kind not in ("a new connection", "a name matched by name removed", "two pages"):
            connected = browser.post(HOMEWORK_CLASSES, data=sent_by(first[3], **{"class": biology}))
            assert connected.status_code == 303
        second = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        presses = {
            "a new connection": [(first[3], biology)],
            "another class": [(second[3], geometry)],
            "a parent's connection removed": [(second[3], NOT_CONNECTED_OPTION)],
            "a name matched by name removed": [(first[0], NOT_CONNECTED_OPTION)],
            "the same answer sent again": [(first[3], biology)],
            "two pages": [(first[3], biology), (second[4], geometry)],
        }[kind]
        before = as_stored(store, MAPPING)
        write = store.connect_homework_class

        def turned_first(
            year: str, name: str, *, shown: str | None, chosen: str, role: gradebook.ConfirmedBy
        ) -> gradebook.HomeworkClassOutcome:
            store.set_current_context(this_year, last_year, "parent")
            return write(year, name, shown=shown, chosen=chosen, role=role)

        monkeypatch.setattr(store, "connect_homework_class", turned_first)
        answers = [
            browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": chosen}))
            for block, chosen in presses
        ]
        after = as_stored(store, MAPPING)
        current = store.grade_contexts().current

    def of_year(rows: list[tuple[object, ...]], year: str) -> list[tuple[object, ...]]:
        return [row for row in rows if row[1] == year.encode()]

    assert [name_of(first[place]) for place in (0, 3, 4)] == ["08 Geometry", "Geometry", "Science"]
    assert current == last_year
    assert [answer.status_code for answer in answers] == [409] * len(presses)
    assert [words(answer.text).count(NAME_CHANGED) for answer in answers] == [1] * len(presses)
    assert len(of_year(before, last_year[0])) == 1
    assert of_year(after, last_year[0]) == of_year(before, last_year[0])
    assert of_year(after, this_year[0]) == of_year(before, this_year[0])
    assert after == before


def test_a_chooser_s_label_writes_its_name_as_its_heading_does(tmp_path: pathlib.Path) -> None:
    """A name is authored text in both places, so a long word breaks inside the label as it
    does inside the heading, and the label's words stay one line of text around it."""
    long_word = "Interdisciplinaryhumanitieslab"
    with naming(open_household(tmp_path), NAMES_BIOLOGY, homework=(long_word,)) as browser:
        blocks = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
    written = []
    for block in blocks:
        heading = re.search(r'<h2 id="name-\d+" tabindex="-1">(.*?)</h2>', block, flags=re.DOTALL)
        label = re.search(
            r'<label for="class-\d+"><span>Class for (.*?)</span></label>', block, flags=re.DOTALL
        )
        assert heading is not None, block
        assert label is not None, block
        written.append((heading[1], label[1]))

    assert f'<span class="authored-text">{long_word}</span>' in [name for name, _ in written]
    assert [in_label for _, in_label in written] == [name for name, _ in written]


def test_removing_a_connection_returns_the_name_to_waiting_and_writes_nothing_else(
    tmp_path: pathlib.Path,
) -> None:
    """A name with a class, by a parent's answer or by its own name, offers one more option.
    Choosing it leaves the name waiting, though it still equals a class's official name, until
    a parent connects it again; homework, grades and history read byte for byte the same."""
    settings = open_household(tmp_path)
    homework = ("08 Geometry", "Geometry")
    with naming(settings, NAMES_BIOLOGY, NAMES_GEOMETRY, homework=homework) as browser:
        store = store_of(browser)
        biology = capture_class(store, NAMES_BIOLOGY)
        geometry = capture_class(store, NAMES_GEOMETRY)

        def blocks() -> list[str]:
            return name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)

        def press(block: str, chosen: str) -> tuple[int, str | None]:
            answer = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": chosen}))
            return answer.status_code, answer.headers.get("location")

        connected = press(blocks()[3], biology)
        before = closed_world([database(settings)], leaving_out=(MAPPING,))
        start = blocks()
        counted_before = words(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        removed = press(start[3], NOT_CONNECTED_OPTION)
        resent = press(start[3], NOT_CONNECTED_OPTION)
        stale = press(start[3], geometry)
        by_name = press(start[0], NOT_CONNECTED_OPTION)
        waiting = blocks()
        counted_after = words(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
        again = press(waiting[0], geometry)
        after = closed_world([database(settings)], leaving_out=(MAPPING,))
        end = blocks()

    offered = [(geometry, "08 GEOMETRY"), (biology, "Biology"), ("unconnected", "Not connected")]
    assert [name_of(start[place]) for place in (0, 3)] == ["08 Geometry", "Geometry"]
    assert connected == (303, f"{HOMEWORK_CLASSES}#name-4")
    assert [text for _, text, _ in chooser(start[0])[1]] == [text for _, text in offered]
    assert chooser(start[3])[1] == [(value, text, value == biology) for value, text in offered]
    assert "Not connected" not in [text for _, text, _ in chooser(start[1])[1]]
    assert "5 homework class names aren't connected to a class yet." in counted_before
    assert removed == resent == (303, f"{HOMEWORK_CLASSES}#name-4")
    assert stale[0] == 409
    assert by_name == (303, f"{HOMEWORK_CLASSES}#name-1")
    assert [state_of_name(waiting[place]) for place in (0, 3)] == [NOT_CONNECTED] * 2
    for place in (0, 3):
        assert chooser(waiting[place])[1] == [
            ("", "Choose a class", True),
            (geometry, "08 GEOMETRY", False),
            (biology, "Biology", False),
        ]
        assert sent_by(waiting[place])["shown"] == "unconnected"
    assert "7 homework class names aren't connected to a class yet." in counted_after
    assert again == (303, f"{HOMEWORK_CLASSES}#name-1")
    assert state_of_name(end[0]) == "Connected to 08 GEOMETRY."
    assert state_of_name(end[3]) == NOT_CONNECTED
    assert after == before
    assert any(name.endswith("rows of assignments") for name in before)


# ------------------------------------------------------------------ asking a parent about a result


OSMOSIS = "Osmosis with Potato Slices"
HER_WEEK = "/student/due-this-week"
ASKED_ABOUT_OSMOSIS = (
    "Can you help me understand my result for Osmosis with Potato Slices in Biology?"
)


def card_of(page: str, title: str) -> str:
    """The ID of the result whose card on class details has this title."""
    found = re.search(
        rf'id="(result-[0-9a-f]{{32}})" tabindex="-1"><span class="authored-text">'
        rf"{re.escape(title)}</span>",
        page,
    )
    assert found is not None, title
    return found.group(1)


def ask_form_of(page: str) -> dict[str, str]:
    """The ask page's form as a browser sends it: the field's words and the form's id."""
    field = re.search(r'<textarea id="help-question"[^>]*>\n(.*?)</textarea>', page, re.S)
    form = re.search(r'name="request_id" value="([0-9a-f]{32})"', page)
    assert field is not None
    assert form is not None
    return {"note": unescape(field.group(1)), "request_id": form.group(1)}


def read_as(html: str) -> str:
    """A piece of a page as a browser reads it out: tags dropped where they stand."""
    return " ".join(unescape(re.sub(r"<[^>]+>", "", html)).split())


def class_term_deleted(browser: TestClient, result_id: str) -> None:
    """The result's class and term deleted through the gradebook's own delete."""
    store = store_of(browser)
    place = store.result_place(result_id)
    assert place is not None
    preview = store.delete_preview(place.class_id, place.term)
    assert isinstance(preview, gradebook.DeletePreview)
    store.delete_class_term(place.class_id, place.term, revision=preview.revision, role="parent")


def test_she_asks_a_parent_about_a_result_from_its_card_and_both_pages_name_it(
    tmp_path: pathlib.Path,
) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        class_id = seeded(browser, FIRST_TERM)
        signed_in(browser, HERS)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        opened = browser.get(ask, headers=PAGE)
        nothing_sent = state_of(browser).help_requests.listed().every()
        form = ask_form_of(opened.text)
        sent = browser.post(ask, data=form, headers=PAGE)
        again = browser.post(ask, data=form, headers=PAGE)
        kept = state_of(browser).help_requests.listed().every()
        week = browser.get(HER_WEEK, headers=PAGE)
        listed = browser.get("/student/help-requests").json()
        browser.post("/sign-out")
        signed_in(browser, THEIRS)
        family = browser.get("/parent", headers=PAGE)

    her_card = f"{HER_CLASS_AT.format(class_id=class_id, n=1)}#{result_id}"
    family_card = f"{CLASS_AT.format(class_id=class_id, n=1)}#{result_id}"
    card = details.text.split(f'id="{result_id}"', 1)[1].split("</section>", 1)[0]
    assert (
        f'<a class="assignment-link" href="{ask}" aria-label="Ask a parent about this result: '
        f'{OSMOSIS}">Ask a parent about this result</a>'
    ) in card
    assert card.index("School score") < card.index(ask) < card.index("School record details")
    assert opened.status_code == 200
    assert nothing_sent == []
    main = main_of(opened.text)
    assert f'<p class="return"><a href="{her_card}">Back to the class</a></p>' in main
    assert "<h1>Ask a parent about this result</h1>" in main
    assert main.index("Biology") < main.index("T1 · 2026-2027") < main.index(f'id="{result_id}"')
    assert form["note"] == ASKED_ABOUT_OSMOSIS
    said = words(main)
    assert "Your question for a parent" in said
    assert (
        "Your parents see this question and can open this result. Nothing is sent until you "
        "press the button, and nothing goes to the school or to the planning model."
    ) in said
    assert '<button type="submit" class="primary">Ask a parent</button>' in main
    assert f'<a class="cancel" href="{her_card}">Not now</a>' in main
    assert (sent.status_code, again.status_code) == (303, 303)
    assert sent.headers["location"] == f"{HER_WEEK}?asked={form['request_id']}#help-result"
    assert again.headers["location"] == f"{HER_WEEK}?asked_again={form['request_id']}#help-result"
    assert [(one.request_id, one.note, one.grade_result_id) for one in kept] == [
        (form["request_id"], ASKED_ABOUT_OSMOSIS, result_id)
    ]
    assert f"About your result in Biology: {OSMOSIS} Open the result" in read_as(week.text)
    assert f'<a href="{her_card}">Open the result</a>' in week.text
    assert f"About her result in Biology: {OSMOSIS} Open the result" in read_as(family.text)
    assert f'<a href="{family_card}">Open the result</a>' in family.text
    assert listed[0]["about_result"] == {
        "result_id": result_id,
        "class_name": "Biology",
        "title": OSMOSIS,
        "her_address": her_card,
        "family_address": family_card,
        "gone": False,
        "unavailable": False,
    }
    assert listed[0]["about_note"] is None


def test_her_own_words_and_a_blank_field_are_sent_as_she_sent_them(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        mine = ask_form_of(browser.get(ask, headers=PAGE).text)
        blank = ask_form_of(browser.get(ask, headers=PAGE).text)
        browser.post(ask, data={**mine, "note": "  Why is this one missing?\n"}, headers=PAGE)
        browser.post(ask, data={**blank, "note": ""}, headers=PAGE)
        kept = state_of(browser).help_requests.listed().every()

    assert sorted((one.note or "", one.grade_result_id) for one in kept) == [
        ("", result_id),
        ("Why is this one missing?", result_id),
    ]


def test_the_field_starts_with_a_sentence_a_request_can_keep() -> None:
    limit = help_requests.NOTE_MAX_LENGTH
    room = limit - len(grade_routes.ASK_TITLED.format(title="", class_name="Biology"))
    fits, too_long = "L" * room, "L" * (room + 1)

    assert grade_routes.asked_about(fits, "Biology") == (
        f"Can you help me understand my result for {fits} in Biology?"
    )
    assert len(grade_routes.asked_about(fits, "Biology")) == limit
    for title in (too_long, None):
        assert grade_routes.asked_about(title, "Biology") == (
            "Can you help me understand this result in Biology?"
        )
    untitled_room = limit - len(grade_routes.ASK_UNTITLED.format(class_name=""))
    long_class, longer_class = "C" * untitled_room, "C" * (untitled_room + 1)
    assert grade_routes.asked_about(None, long_class) == (
        f"Can you help me understand this result in {long_class}?"
    )
    for title in ("Osmosis", None):
        assert grade_routes.asked_about(title, longer_class) == (
            "Can you help me understand this result?"
        )


def test_a_parent_sees_no_way_to_ask_and_a_parent_s_press_sends_nothing(
    tmp_path: pathlib.Path,
) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        class_id = seeded(browser, FIRST_TERM)
        signed_in(browser, THEIRS)
        hers = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        theirs = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(hers.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        opened = browser.get(ask, headers=PAGE)
        signed_in(browser, HERS)
        hers_opened = browser.get(ask, headers=PAGE)
        signed_in(browser, THEIRS)
        pressed = browser.post(
            ask, data={"note": "Synthetic words", "request_id": uuid.uuid4().hex}, headers=PAGE
        )
        unread = browser.post(ask, content=b"\xff\xfe not a form", headers=PAGE)
        kept = state_of(browser).help_requests.listed().every()

    for page in (hers, theirs):
        assert "/ask" not in page.text
        assert "Ask a parent about this result" not in page.text
        assert "Homework for this result" in page.text
    main = main_of(opened.text)
    assert opened.status_code == 200
    assert "<form" not in main
    assert "Sign in as the student to update. A request for help is hers to make." in words(main)
    assert f'id="{result_id}"' in main
    family_card = f"{CLASS_AT.format(class_id=class_id, n=1)}#{result_id}"
    her_card = f"{HER_CLASS_AT.format(class_id=class_id, n=1)}#{result_id}"
    assert f'<p class="return"><a href="{family_card}">Back to the class</a></p>' in main
    hers_main = main_of(hers_opened.text)
    assert f'<p class="return"><a href="{her_card}">Back to the class</a></p>' in hers_main
    assert f'<a class="cancel" href="{her_card}">Not now</a>' in hers_main
    assert (pressed.status_code, unread.status_code) == (403, 403)
    assert "Synthetic words" not in pressed.text
    assert '<a href="/parent/grades">Back to Grades</a>' in pressed.text
    assert '<a href="/student/grades">Back to Grades</a>' not in pressed.text
    assert kept == []


def test_refusals_keep_her_words_and_send_nothing(tmp_path: pathlib.Path) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)

        def fresh() -> dict[str, str]:
            return ask_form_of(browser.get(ask, headers=PAGE).text)

        too_long = browser.post(ask, data={**fresh(), "note": "Synthetic " * 60}, headers=PAGE)
        not_whole = browser.post(ask, data={"note": "Synthetic not whole"}, headers=PAGE)
        help_store = state_of(browser).help_requests
        help_store._connection.execute(
            "CREATE TRIGGER refuse_requests BEFORE INSERT ON help_requests "
            "BEGIN SELECT RAISE(ABORT, 'the file refused'); END"
        )
        help_store._connection.commit()
        refused = browser.post(ask, data={**fresh(), "note": "Synthetic refused"}, headers=PAGE)
        help_store._connection.execute("DROP TRIGGER refuse_requests")
        help_store._connection.commit()
        used = fresh()
        browser.post(ask, data={**used, "note": "Synthetic first"}, headers=PAGE)
        other_words = browser.post(ask, data={**used, "note": "Synthetic other"}, headers=PAGE)
        assert help_store.take_back(used["request_id"])
        taken_back = browser.post(ask, data={**used, "note": "Synthetic first"}, headers=PAGE)
        last = fresh()
        class_term_deleted(browser, result_id)
        gone = browser.post(ask, data={**last, "note": "Synthetic gone"}, headers=PAGE)
        gone_page = browser.get(ask, headers=PAGE)
        kept = help_store.listed().every()

    assert too_long.status_code == 422
    assert "Synthetic " * 59 in unescape(too_long.text)
    assert "Keep your question to 500 characters or fewer." in words(too_long.text)
    assert not_whole.status_code == 422
    assert "Synthetic not whole" in not_whole.text
    assert refused.status_code == 500
    assert "Your request could not be sent, and nothing was changed." in words(refused.text)
    assert "Synthetic refused" in refused.text
    assert other_words.status_code == 409
    assert "This form already sent a request with other words" in words(other_words.text)
    assert "Synthetic other" in other_words.text
    assert taken_back.status_code == 409
    assert "This form was already used." in words(taken_back.text)
    assert gone.status_code == 404
    assert "Blossom has no current record of this result." in words(gone.text)
    assert "Synthetic gone" in gone.text
    assert gone_page.status_code == 404
    assert kept == []


def test_the_line_says_when_the_result_is_gone_or_can_t_be_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        seeded(browser, FIRST_TERM)
        store = store_of(browser)
        first, second = (
            str(row[0])
            for row in store._connection.execute(
                "SELECT result_id FROM grade_results ORDER BY result_id LIMIT 2"
            )
        )
        help_store = state_of(browser).help_requests
        about_first = help_store.ask(PLAN_DATE, "Synthetic first", grade_result_id=first)
        help_store.ask(PLAN_DATE, "Synthetic second", grade_result_id=second)
        help_store._connection.execute(
            "UPDATE help_requests SET grade_result_id = 'INJECTED' WHERE request_id = ?",
            (about_first.request_id,),
        )
        help_store._connection.commit()
        signed_in(browser, HERS)
        before = read_as(browser.get(HER_WEEK, headers=PAGE).text)

        def fails(result_id: str) -> None:
            raise sqlite3.OperationalError

        with monkeypatch.context() as patched:
            patched.setattr(store, "result_place", fails)
            unread = read_as(browser.get(HER_WEEK, headers=PAGE).text)
        class_term_deleted(browser, second)
        hers = read_as(browser.get(HER_WEEK, headers=PAGE).text)
        tables_after = help_store._connection.execute("SELECT count(*) FROM help_requests")
        count = tables_after.fetchone()[0]
        browser.post("/sign-out")
        signed_in(browser, THEIRS)
        theirs = read_as(browser.get("/parent", headers=PAGE).text)

    assert before.count("Your result can't be read right now.") == 1
    assert "About your result in Biology:" in before
    assert unread.count("Your result can't be read right now.") == 2
    assert "INJECTED" not in before + unread + hers + theirs
    assert "Your result is not on record." in hers
    assert "Your result can't be read right now." in hers
    assert "Her result is not on record." in theirs
    assert "Her result can't be read right now." in theirs
    assert count == 2


def results_by_scope(store: gradebook.GradebookRecords) -> dict[tuple[str, str], list[str]]:
    """Every result's ID, by the class ID and term label it is in."""
    rows = store._connection.execute(
        "SELECT class_id, term_label, result_id FROM grade_results ORDER BY result_id"
    )
    scopes: dict[tuple[str, str], list[str]] = {}
    for class_id, term, result_id in rows:
        scopes.setdefault((str(class_id), str(term)), []).append(str(result_id))
    return scopes


def class_term_reads(
    store: gradebook.GradebookRecords, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[str, str]]:
    """Each class and term the store reads from now on, in the order it reads them."""
    seen: list[tuple[str, str]] = []
    real = store.class_term

    def counted(class_id: str, term: str) -> gradebook.ClassTermRead:
        seen.append((class_id, term))
        return real(class_id, term)

    monkeypatch.setattr(store, "class_term", counted)
    return seen


def named_one_by_one(
    store: gradebook.GradebookRecords, result_ids: list[str]
) -> dict[str, homework_scores.ResultNamed]:
    """Each result as a request names it, read on its own with no shared reads."""
    named = {}
    for result_id in result_ids:
        own = homework_scores.result_own(store, result_id)
        assert own is not None
        named[result_id] = homework_scores.ResultNamed(
            own.place.class_id, own.term_place, own.named.name, homework_scores.title_of(own.value)
        )
    return named


def test_results_in_one_class_and_term_share_one_class_term_read(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        seeded(browser, FIRST_TERM)
        store = store_of(browser)
        (scope, ids), *others = results_by_scope(store).items()
        with store.reading():
            alone = named_one_by_one(store, ids)
        seen = class_term_reads(store, monkeypatch)
        with store.reading():
            named = homework_scores.results_named(store, ids)

    assert others == []
    assert len(ids) > 1
    assert seen == [scope]
    assert named == alone


def test_results_in_other_classes_or_terms_are_read_with_their_own_class_and_term(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        seeded(browser, draft_of(OTHER_CLASS))
        store = store_of(browser)
        scopes = results_by_scope(store)
        ids = [one for found in scopes.values() for one in found]
        with store.reading():
            alone = named_one_by_one(store, ids)
        seen = class_term_reads(store, monkeypatch)
        with store.reading():
            named = homework_scores.results_named(store, ids)

    assert len(scopes) == 3
    assert len({class_id for class_id, _ in scopes}) == 2
    assert len({term for _, term in scopes}) == 2
    assert sorted(seen) == sorted(scopes)
    assert named == alone


def test_a_later_read_of_the_results_sees_the_record_as_it_stands_then(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        store = store_of(browser)
        (first, first_ids), (second, second_ids) = results_by_scope(store).items()
        ids = first_ids + second_ids
        seen = class_term_reads(store, monkeypatch)
        with store.reading():
            before = homework_scores.results_named(store, ids)
        read_first = list(seen)
        class_term_deleted(browser, first_ids[0])
        seen.clear()
        with store.reading():
            after = homework_scores.results_named(store, ids)

    assert sorted(before) == sorted(ids)
    assert sorted(read_first) == sorted([first, second])
    assert sorted(after) == sorted(second_ids)
    assert after == {one: before[one] for one in second_ids}
    assert seen == [second]


DAMAGED_PRESENCE = "synthetic-stored-presence-q7"


def test_a_damaged_grade_value_stays_out_of_the_log_on_the_ask_page_and_the_help_lines(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        class_id = seeded(browser, FIRST_TERM)
        signed_in(browser, HERS)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        form = ask_form_of(browser.get(ask, headers=PAGE).text)
        help_store = state_of(browser).help_requests
        help_store.ask(PLAN_DATE, "Synthetic earlier", grade_result_id=result_id)
        store = store_of(browser)
        store._connection.execute(
            "UPDATE grade_result_observations SET points_presence = ? WHERE result_id = ?",
            (DAMAGED_PRESENCE, result_id),
        )
        store._connection.commit()
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        sent = browser.post(ask, data={**form, "note": "Synthetic kept"}, headers=PAGE)
        week = browser.get(HER_WEEK, headers=PAGE)
        kept = help_store.listed().every()

    records = [
        (record.getMessage(), record.exc_info, record.exc_text, record.stack_info)
        for record in caplog.records
    ]
    assert sent.status_code == 500
    assert "Your request could not be sent, and nothing was changed." in words(sent.text)
    assert "Synthetic kept" in sent.text
    assert [one.note for one in kept] == ["Synthetic earlier"]
    assert "Your result can't be read right now." in read_as(week.text)
    assert DAMAGED_PRESENCE not in caplog.text
    assert all(info is None and text is None and stack is None for _, info, text, stack in records)
    said = [message for message, *_ in records]
    assert "a result could not be read for her request for help: GradeValueUndecodable" in said
    assert (
        "the school results her requests are about could not be read: GradeValueUndecodable"
    ) in said


def test_a_used_or_changed_form_answers_409_whether_or_not_its_result_stands(
    tmp_path: pathlib.Path,
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        changed = ask_form_of(browser.get(ask, headers=PAGE).text)
        used = ask_form_of(browser.get(ask, headers=PAGE).text)
        browser.post(ask, data={**changed, "note": "Synthetic first"}, headers=PAGE)
        browser.post(ask, data={**used, "note": "Synthetic used"}, headers=PAGE)
        help_store = state_of(browser).help_requests
        assert help_store.take_back(used["request_id"])
        standing = browser.post(ask, data={**changed, "note": "Synthetic other"}, headers=PAGE)
        class_term_deleted(browser, result_id)
        other_words = browser.post(ask, data={**changed, "note": "Synthetic other"}, headers=PAGE)
        taken_back = browser.post(ask, data={**used, "note": "Synthetic used"}, headers=PAGE)
        kept = help_store.listed().every()

    assert standing.status_code == 409
    assert other_words.status_code == 409
    assert "This form already sent a request with other words" in words(other_words.text)
    assert "Synthetic other" in other_words.text
    assert taken_back.status_code == 409
    assert "This form was already used." in words(taken_back.text)
    assert "Synthetic used" in taken_back.text
    for page in (other_words, taken_back):
        assert "Blossom has no current record of this result." not in words(page.text)
        assert '<a href="/student/due-this-week#ask-for-help">Open a new help form</a>' in page.text
    assert [one.note for one in kept] == ["Synthetic first"]


def test_a_refused_form_beside_a_result_that_can_t_be_read_is_422_and_keeps_her_words(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        form = ask_form_of(browser.get(ask, headers=PAGE).text)

        def fails(*_: object) -> None:
            raise sqlite3.OperationalError

        monkeypatch.setattr(store_of(browser), "result_place", fails)
        too_long = browser.post(ask, data={**form, "note": "Synthetic " * 60}, headers=PAGE)
        not_whole = browser.post(ask, data={"note": "Synthetic not whole"}, headers=PAGE)
        unread = browser.post(ask, data={**form, "note": "Synthetic unread"}, headers=PAGE)
        kept = state_of(browser).help_requests.listed().every()

    assert too_long.status_code == 422
    assert "Nothing was sent, because the question is longer than 500 characters." in words(
        too_long.text
    )
    assert "Synthetic " * 59 in unescape(too_long.text)
    assert not_whole.status_code == 422
    assert "Synthetic not whole" in not_whole.text
    for page in (too_long, not_whole):
        assert '<a href="/student/due-this-week#ask-for-help">Open a new help form</a>' in page.text
    assert unread.status_code == 500
    assert "Synthetic unread" in unread.text
    assert kept == []


def test_a_result_deleted_between_the_page_s_read_and_the_write_is_404_and_writes_nothing(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        form = ask_form_of(browser.get(ask, headers=PAGE).text)
        read = grade_routes.result_ask_read

        def read_then_deleted(state: object, named: str) -> object:
            shown = read(state, named)  # type: ignore[arg-type]
            class_term_deleted(browser, named)
            return shown

        monkeypatch.setattr(grade_routes, "result_ask_read", read_then_deleted)
        gone = browser.post(ask, data={**form, "note": "Synthetic late"}, headers=PAGE)
        help_store = state_of(browser).help_requests
        kept = help_store.listed().every()
        unused = help_store.already_asked(form["request_id"], "Synthetic late")

    assert gone.status_code == 404
    assert "Blossom has no current record of this result." in words(gone.text)
    assert "Synthetic late" in gone.text
    assert kept == []
    assert unused is None


def test_a_parent_s_json_list_and_move_name_the_result(tmp_path: pathlib.Path) -> None:
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        class_id = seeded(browser, FIRST_TERM)
        signed_in(browser, HERS)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        asked = state_of(browser).help_requests.ask(
            PLAN_DATE, "Synthetic question", grade_result_id=result_id
        )
        signed_in(browser, THEIRS)
        listed = browser.get("/parent/help-requests")
        moved = browser.post(f"/parent/help-requests/{asked.request_id}/accept", json={})

    family_card = f"{CLASS_AT.format(class_id=class_id, n=1)}#{result_id}"
    assert moved.status_code == 200
    for about in (listed.json()[0]["about_result"], moved.json()["about_result"]):
        assert about["result_id"] == result_id
        assert (about["class_name"], about["title"]) == ("Biology", OSMOSIS)
        assert about["family_address"] == family_card


def form_id_of(page: str) -> str:
    """The id the ask page gave its form, whatever its field is."""
    found = re.search(r'name="request_id" value="([0-9a-f]{32})"', page)
    assert found is not None
    return found.group(1)


def test_line_breaks_count_once_against_the_cap_and_are_kept_as_one_kind(
    tmp_path: pathlib.Path,
) -> None:
    """A browser counts a line break once against the field's limit and sends it as CR LF; the
    route counts and keeps it as one LF, so a question is never refused as too long for what
    she could type."""
    at_cap = "\r\n".join(["a" * 125, "b" * 124, "c" * 124, "d" * 124])
    over_cap = at_cap + "e"
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        ask = HER_ASK.format(result_id=card_of(details.text, OSMOSIS))
        refused = browser.post(
            ask,
            data={"note": over_cap, "request_id": form_id_of(browser.get(ask).text)},
            headers=PAGE,
        )
        after_refusal = state_of(browser).help_requests.listed().every()
        sent = browser.post(
            ask,
            data={"note": at_cap, "request_id": form_id_of(browser.get(ask).text)},
            headers=PAGE,
        )
        kept = state_of(browser).help_requests.listed().every()

    assert len(at_cap.replace("\r\n", "\n")) == help_requests.NOTE_MAX_LENGTH
    assert refused.status_code == 422
    assert after_refusal == []
    assert sent.status_code == 303
    assert [one.note for one in kept] == [at_cap.replace("\r\n", "\n")]


def test_every_kind_of_line_break_is_kept_as_lf_and_shown_on_both_pages(
    tmp_path: pathlib.Path,
) -> None:
    question = "Which part?\nThe second one\r\nor the third\rone"
    with at(signed_in_household(tmp_path), host="testserver") as browser:
        class_id = seeded(browser, FIRST_TERM)
        signed_in(browser, HERS)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        ask = HER_ASK.format(result_id=card_of(details.text, OSMOSIS))
        sent = browser.post(
            ask,
            data={"note": question, "request_id": form_id_of(browser.get(ask).text)},
            headers=PAGE,
        )
        kept = state_of(browser).help_requests.listed().every()
        week = browser.get(HER_WEEK, headers=PAGE).text
        browser.post("/sign-out")
        signed_in(browser, THEIRS)
        family = browser.get("/parent", headers=PAGE).text

    shown = '<q class="authored-text">Which part?\nThe second one\nor the third\none</q>'
    assert sent.status_code == 303
    assert [one.note for one in kept] == ["Which part?\nThe second one\nor the third\none"]
    assert shown in week
    assert shown in family


@pytest.mark.parametrize("refusal", ["too long", "not whole"])
def test_a_refused_question_comes_back_in_the_field_as_she_sent_it(
    refusal: str, tmp_path: pathlib.Path
) -> None:
    question = (
        '\nLine <one> & "two"\r\nline three\rline four\n'
        + ("x" * 500 if refusal == "too long" else "fits")
        + " "
    )
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        ask = HER_ASK.format(result_id=card_of(details.text, OSMOSIS))
        form = {"note": question}
        if refusal == "too long":
            form["request_id"] = form_id_of(browser.get(ask).text)
        answer = browser.post(ask, data=form, headers=PAGE)
        kept = state_of(browser).help_requests.listed().every()

    field = re.search(r'<textarea id="help-question"([^>]*)>\n(.*?)</textarea>', answer.text, re.S)
    assert answer.status_code == 422
    assert field is not None
    assert field.group(2) == str(escape(question))
    assert field.group(2).startswith("\nLine")
    assert field.group(2).endswith("fits ") or field.group(2).endswith("x ")
    assert ' wrap="soft"' in field.group(1)
    assert ' maxlength="500"' in field.group(1)
    assert kept == []


def test_the_same_form_sent_again_with_cr_lf_breaks_at_the_cap_is_a_replay(
    tmp_path: pathlib.Path,
) -> None:
    at_cap = "\r\n".join(["a" * 125, "b" * 124, "c" * 124, "d" * 124])
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        ask = HER_ASK.format(result_id=card_of(details.text, OSMOSIS))
        form = {"note": at_cap, "request_id": form_id_of(browser.get(ask).text)}
        first = browser.post(ask, data=form, headers=PAGE)
        again = browser.post(ask, data=form, headers=PAGE)
        kept = state_of(browser).help_requests.listed().every()

    assert (first.status_code, again.status_code) == (303, 303)
    assert again.headers["location"] == f"{HER_WEEK}?asked_again={form['request_id']}#help-result"
    assert [(one.request_id, one.note) for one in kept] == [
        (form["request_id"], at_cap.replace("\r\n", "\n"))
    ]


@pytest.mark.parametrize("path", ["gone", "unread"])
def test_a_refused_question_keeps_its_leading_line_break_on_the_page_without_the_result(
    path: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    question = "\nWhich part?\nThe second one "
    with at(open_household(tmp_path)) as browser:
        class_id = seeded(browser, FIRST_TERM)
        details = browser.get(HER_CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
        result_id = card_of(details.text, OSMOSIS)
        ask = HER_ASK.format(result_id=result_id)
        form = {"note": question, "request_id": form_id_of(browser.get(ask).text)}
        if path == "gone":
            class_term_deleted(browser, result_id)
        else:

            def fails(*_: object) -> None:
                raise sqlite3.OperationalError

            monkeypatch.setattr(store_of(browser), "result_place", fails)
        answer = browser.post(ask, data=form, headers=PAGE)

    assert answer.status_code == (404 if path == "gone" else 500)
    assert (
        f'<textarea id="kept-help-question" rows="3" readonly>\n{escape(question)}</textarea>'
        in answer.text
    )


# ------------------------------------------------------------- a file another program holds


@dataclass(frozen=True)
class Unshown:
    """A grade page whose first read of the record is refused: how it is asked for, the
    heading and sentence its answer gives, where "Try again" asks again and the ways back, by
    the address of the household's record of each, and the tree its menu marks."""

    method: str
    address: str
    heading: str
    sentence: str
    again: str
    ways_back: tuple[tuple[str, str], ...]
    grades: str


UNSHOWN: Final[dict[str, Unshown]] = {
    "Grades": Unshown(
        "GET", GRADES, "Grades", "Grades can't be shown right now.", GRADES, (), GRADES
    ),
    "her Grades": Unshown(
        "GET",
        HER_GRADES,
        "Grades",
        "Grades can't be shown right now.",
        HER_GRADES,
        (),
        HER_GRADES,
    ),
    "class details": Unshown(
        "GET",
        CLASS_AT,
        "Class details",
        "Class details can't be shown right now.",
        CLASS_AT,
        ((GRADES, "Back to Grades"),),
        GRADES,
    ),
    "her class details": Unshown(
        "GET",
        HER_CLASS_AT,
        "Class details",
        "Class details can't be shown right now.",
        HER_CLASS_AT,
        ((HER_GRADES, "Back to Grades"),),
        HER_GRADES,
    ),
    "asking a parent": Unshown(
        "GET",
        HER_ASK,
        "Ask a parent about this result",
        "This result can't be shown right now.",
        HER_ASK,
        ((HER_GRADES, "Back to Grades"),),
        HER_GRADES,
    ),
    "a save's outcome": Unshown(
        "GET",
        SAVED,
        "Add grade report",
        "This save's outcome can't be shown right now.",
        SAVED,
        (("/parent", "Back to Family review"),),
        GRADES,
    ),
    "homework class names": Unshown(
        "GET",
        HOMEWORK_CLASSES,
        "Homework class names",
        "Homework class names can't be shown right now.",
        HOMEWORK_CLASSES,
        (),
        GRADES,
    ),
    "a result's homework": Unshown(
        "GET",
        RESULT_HOMEWORK,
        "Homework for this result",
        "This result's homework can't be shown right now.",
        RESULT_HOMEWORK,
        ((GRADES, "Back to Grades"),),
        GRADES,
    ),
    "a search of its homework": Unshown(
        "POST",
        RESULT_SEARCH,
        "Homework for this result",
        "This result's homework can't be shown right now.",
        RESULT_HOMEWORK,
        ((GRADES, "Back to Grades"),),
        GRADES,
    ),
}
"""Each grade page that answers this way when its record can't be read, by the page asked
for."""
SEARCHED = {"words": "Osmosis", "page": ""}
"""A search of a result's homework as its form sends it."""
FIRST_READS: Final[dict[str, str]] = {
    "Grades": "grade_contexts",
    "her Grades": "grade_contexts",
    "class details": "class_named",
    "her class details": "class_named",
    "asking a parent": "result_own",
    "a save's outcome": "recorded_save",
    "homework class names": "grade_contexts",
    "a result's homework": "result_own",
    "a search of its homework": "result_own",
}
"""The first read each page makes: a store method, or the route module's ``result_own``."""
REFUSED: Final[dict[str, Callable[[], Callable[..., None]]]] = {
    "busy": lambda: refusing_coded("SQLITE_BUSY"),
    "an I/O error": lambda: refusing_coded("SQLITE_IOERR"),
    "with no code": refusing,
    "a database error": lambda: refusing(sqlite3.DatabaseError),
}
"""Each way the file refuses a read, as a store call raises it."""
HERS_TO_READ: Final = ("her Grades", "her class details", "asking a parent")
"""The pages she reads; a parent reads the others."""


@contextmanager
def quietly_at(settings: Settings, **where: str) -> Iterator[TestClient]:
    """``at``, with a failure no page catches answered as a server answers it, a bare 500,
    rather than raised into the test."""
    with TestClient(
        create_app(settings),
        follow_redirects=False,
        headers={
            "Host": where.get("host", LOOPBACK),
            "Origin": f"http://{where.get('host', LOOPBACK)}",
        },
        client=(where.get("client", "127.0.0.1"), 50000),
        raise_server_exceptions=False,
    ) as browser:
        yield browser


def on_record(browser: TestClient) -> dict[str, str]:
    """Wren's report saved through its review, and the IDs the pages are asked for by: its
    save's acceptance ID, its class, its first term's place and the Osmosis result."""
    saved = browser.post(SAVE, data=answered(review_page(browser)), headers=PAGE)
    assert saved.status_code == 303, saved.text
    class_id = capture_class(store_of(browser), FIRST_TERM)
    details = browser.get(CLASS_AT.format(class_id=class_id, n=1), headers=PAGE)
    assert details.status_code == 200, details.text
    return {
        "acceptance_id": saved.headers["location"].rsplit("/", 1)[1],
        "class_id": class_id,
        "n": "1",
        "result_id": card_of(details.text, OSMOSIS),
    }


def ask_for(browser: TestClient, page: str, ids: dict[str, str]) -> Any:  # noqa: ANN401
    """The page ``page`` names, asked for as its link or its form asks."""
    shown = UNSHOWN[page]
    address = shown.address.format(**ids)
    if shown.method == "POST":
        return browser.post(address, data=SEARCHED, headers=PAGE)
    return browser.get(address, headers=PAGE)


def unshown_page(answer: Any, page: str, ids: dict[str, str]) -> str:  # noqa: ANN401
    """The page that reads no store, answering ``page`` when its record can't be read: 503,
    titled and headed as the page, the one sentence that takes the focus with "Try again" for
    the same page, the ways back, Grades marked in the menu, and nothing about a save or a
    wait. Its main part."""
    shown = UNSHOWN[page]
    assert answer.status_code == 503, (answer.status_code, answer.text[:600])
    assert f"<title>Blossom - {escape(shown.heading)}</title>" in answer.text
    main = main_of(answer.text)
    (heading,) = re.findall(r"<h1>(.*?)</h1>", main, re.S)
    assert words(heading).replace("\xad", "") == shown.heading
    again = shown.again.format(**ids)
    alert = (
        '<p class="problem" role="alert" id="problem-summary" tabindex="-1" autofocus>'
        f'{escape(shown.sentence)} <a href="{again}">Try again</a></p>'
    )
    assert alert in main, main[:900]
    assert main.count('role="alert"') == 1
    ways = re.findall(r'<p class="return"><a href="([^"]*)">([^<]*)</a></p>', main)
    assert tuple(ways) == shown.ways_back
    assert f'<a href="{shown.grades}" aria-current="page">Grades</a>' in answer.text
    assert answer.text.count('aria-current="page"') == 1
    said = words(main).lower()
    for unsaid in ("saved", "nothing was", "not saved", "busy", "wait", "a moment"):
        assert unsaid not in said, unsaid
    assert "<form" not in main
    assert "Internal Server Error" not in answer.text
    return main


@pytest.mark.parametrize("page", list(UNSHOWN))
def test_a_grade_page_while_another_program_holds_the_file_says_it_can_t_be_shown(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], page: str
) -> None:
    """Another program holds the household's file: the page's first read waits and is
    refused. The answer is a page that reads no store, built while the file is still held,
    and nothing is written."""
    settings = open_household(tmp_path)
    with HangWatch(capsys) as watch, quietly_at(settings) as browser:
        ids = on_record(browser)
        assert ask_for(browser, page, ids).status_code == 200
        before = every_row(database(settings))
        with HeldByAnother(database(settings)):
            answer, _ = watch.press(lambda: ask_for(browser, page, ids))
        after = every_row(database(settings))

    unshown_page(answer, page, ids)
    assert answer.headers["cache-control"] == "no-store"
    assert after == before


@pytest.mark.parametrize("refusal", list(REFUSED))
@pytest.mark.parametrize("page", list(UNSHOWN))
def test_each_way_a_grade_page_s_first_read_is_refused_answers_the_same_page(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    page: str,
    refusal: str,
) -> None:
    """Busy or not, coded or not, an operational error or another database error, a refused
    read answers the page that can't be shown, and the refusal is logged by its kind alone,
    never by its message."""
    with quietly_at(open_household(tmp_path)) as browser:
        ids = on_record(browser)
        read = FIRST_READS[page]
        if read == "result_own":
            monkeypatch.setattr(grade_routes, "result_own", REFUSED[refusal]())
        else:
            monkeypatch.setattr(store_of(browser), read, REFUSED[refusal]())
        with caplog.at_level(logging.WARNING):
            answer = ask_for(browser, page, ids)

    kind = "DatabaseError" if refusal == "a database error" else "OperationalError"
    unshown_page(answer, page, ids)
    assert f"{UNSHOWN[page].heading} could not be read: {kind}" in caplog.text
    assert "database is locked" not in caplog.text


def test_a_save_s_outcome_whose_class_link_can_t_be_read_answers_the_same_page(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save is on record and its record is read; the read of its class's terms, for the
    link to class details, is refused. The answer is the same page, which says nothing of the
    save."""
    with quietly_at(open_household(tmp_path)) as browser:
        ids = on_record(browser)
        monkeypatch.setattr(store_of(browser), "terms_of_year", refusing_coded("SQLITE_BUSY"))
        answer = ask_for(browser, "a save's outcome", ids)

    unshown_page(answer, "a save's outcome", ids)


@pytest.mark.parametrize("page", list(UNSHOWN))
def test_a_failure_on_a_grade_page_that_isn_t_the_file_s_is_still_the_server_s_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    with at(open_household(tmp_path)) as browser:
        ids = on_record(browser)
        read = FIRST_READS[page]
        if read == "result_own":
            monkeypatch.setattr(grade_routes, "result_own", refusing(RuntimeError))
        else:
            monkeypatch.setattr(store_of(browser), read, refusing(RuntimeError))
        with pytest.raises(RuntimeError):
            ask_for(browser, page, ids)


@pytest.mark.parametrize(("passphrase", "page"), [(THEIRS, "Grades"), (HERS, "her Grades")])
def test_with_sign_in_on_a_grade_page_that_can_t_be_shown_is_kept_from_caches(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], passphrase: str, page: str
) -> None:
    settings = signed_in_household(tmp_path)
    with (
        HangWatch(capsys) as watch,
        quietly_at(settings, client="192.0.2.10", host="testserver") as browser,
    ):
        signed_in(browser, passphrase)
        before = every_row(database(settings))
        with HeldByAnother(database(settings)):
            answer, _ = watch.press(lambda: ask_for(browser, page, {}))
        after = every_row(database(settings))

    unshown_page(answer, page, {})
    assert answer.headers["cache-control"] == "no-store"
    assert after == before


@pytest.mark.parametrize("page", list(UNSHOWN))
def test_with_sign_in_on_each_grade_page_that_can_t_be_shown_is_kept_from_caches_as_it_is(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, page: str
) -> None:
    """Signed in as the page's own reader, a page whose first read is refused is marked
    no-store, as the same page's ordinary answer is."""
    settings = signed_in_household(tmp_path)
    with quietly_at(settings, client="192.0.2.10", host="testserver") as browser:
        signed_in(browser, THEIRS)
        ids = on_record(browser)
        if page in HERS_TO_READ:
            signed_in(browser, HERS)
        ordinary = ask_for(browser, page, ids)
        read = FIRST_READS[page]
        if read == "result_own":
            monkeypatch.setattr(grade_routes, "result_own", refusing_coded("SQLITE_BUSY"))
        else:
            monkeypatch.setattr(store_of(browser), read, refusing_coded("SQLITE_BUSY"))
        answer = ask_for(browser, page, ids)

    assert ordinary.status_code == 200, (ordinary.status_code, ordinary.text[:300])
    assert ordinary.headers["cache-control"] == "no-store"
    unshown_page(answer, page, ids)
    assert answer.headers["cache-control"] == "no-store"


def test_a_save_s_outcome_asked_for_by_its_redirect_while_the_file_is_held_says_nothing_of_it(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The save is made and lands; another program then holds the file before the browser
    follows the redirect. The outcome's page can't be shown, and says nothing about the save
    either way."""
    settings = open_household(tmp_path)
    with HangWatch(capsys) as watch, quietly_at(settings) as browser:
        saved = browser.post(SAVE, data=answered(review_page(browser)), headers=PAGE)
        assert saved.status_code == 303, saved.text
        landed = sqlite3.connect(database(settings))
        try:
            (reports,) = landed.execute("SELECT COUNT(*) FROM grade_reports").fetchone()
        finally:
            landed.close()
        with HeldByAnother(database(settings)):
            answer, _ = watch.press(lambda: browser.get(saved.headers["location"], headers=PAGE))

    assert reports > 0
    ids = {"acceptance_id": saved.headers["location"].rsplit("/", 1)[1]}
    unshown_page(answer, "a save's outcome", ids)


def test_try_again_on_class_details_that_can_t_be_shown_keeps_its_address_s_shape(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A class ID holding a question mark, read before it is checked, is written back
    escaped, so "Try again" asks for the same page."""
    with quietly_at(open_household(tmp_path)) as browser:
        monkeypatch.setattr(store_of(browser), "class_named", refusing_coded("SQLITE_BUSY"))
        answer = browser.get("/parent/grades/classes/class-a%3Fb/terms/1", headers=PAGE)

    main = unshown_page(answer, "class details", {"class_id": "class-a%3Fb", "n": "1"})
    assert 'href="/parent/grades/classes/class-a%3Fb/terms/1"' in main


def test_a_search_whose_form_isn_t_whole_and_whose_page_can_t_be_read_answers_the_same_page(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search sent without its page field is refused on the result's page, which reads the
    record too. When that read is refused, the answer is the page that can't be shown."""
    with quietly_at(open_household(tmp_path)) as browser:
        ids = on_record(browser)
        address = RESULT_SEARCH.format(**ids)
        refused = browser.post(address, data={"words": "Osmosis"}, headers=PAGE)
        monkeypatch.setattr(grade_routes, "result_own", refusing_coded("SQLITE_BUSY"))
        answer = browser.post(address, data={"words": "Osmosis"}, headers=PAGE)

    assert refused.status_code == 422, refused.text[:300]
    unshown_page(answer, "a search of its homework", ids)


# ------------------------------------------------------------- a press whose record can't be read

RECORDS_UNREAD: Final = "Blossom couldn't read the household's records."
"""What a press says when a read it makes before its write is refused."""
GRADES_UNSHOWN_SAID: Final = "Grades can't be shown right now."
NAMES_UNSHOWN_SAID: Final = "Homework class names can't be shown right now."
REVIEW_HEADING: Final = "Review grade report"
SHOW_PAGE: Final = {"Grades": "Show Grades", "Homework class names": "Show homework class names"}
"""The link that asks for a page again by a read, where its sentence already says to try
again, by the page's heading."""
SENT_HEADING: Final = "What this page sent"
NO_NAMES_HERE: Final = "Names for choices from the records can't be shown here."


def made_then_refusing(
    monkeypatch: pytest.MonkeyPatch,
    store: object,
    call: str,
    read: str,
    refusal: Callable[..., object],
) -> None:
    """The store's ``call`` made as it is, whatever it answers; from then on its ``read`` is
    refused."""
    original = getattr(store, call)

    def made(*args: object, **kwargs: object) -> object:
        try:
            return original(*args, **kwargs)
        finally:
            monkeypatch.setattr(store, read, refusal)

    monkeypatch.setattr(store, call, made)


def refused_from_call(
    count: int, original: Callable[..., object], refusal: Callable[..., None]
) -> Callable[..., object]:
    """``original``, answering its first ``count - 1`` calls and refusing every one after."""
    calls: list[None] = []

    def read(*args: object, **kwargs: object) -> object:
        calls.append(None)
        if len(calls) >= count:
            refusal()
        return original(*args, **kwargs)

    return read


def saves_counted(monkeypatch: pytest.MonkeyPatch, store: object) -> list[None]:
    """Each call of the store's save of a grade report, made as it is."""
    made: list[None] = []
    original = store.save_grade_report  # type: ignore[attr-defined]

    def counted(*args: object, **kwargs: object) -> object:
        made.append(None)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "save_grade_report", counted)
    return made


def retried(answer: Any, action: str, kept: str) -> dict[str, str]:  # noqa: ANN401
    """The retry page a press answers when a read before its write is refused: 503, the
    records sentence with what is kept, and the form posting to ``action`` as it was sent. The
    fields that form carries."""
    assert answer.status_code == 503, (answer.status_code, answer.text[:600])
    assert problem_said(answer.text) == f"{RECORDS_UNREAD} {kept}"
    said = words(main_of(answer.text)).lower()
    for unsaid in ("nothing was saved", "saved.", "busy", "a moment"):
        assert unsaid not in said, unsaid
    assert "Internal Server Error" not in answer.text
    return whole_form(answer.text, action)


@pytest.mark.parametrize("refusal", list(REFUSED))
def test_a_review_whose_read_is_refused_keeps_the_pasted_text(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    refusal: str,
) -> None:
    """A paste read whole whose review can't be read: the paste page with the text as sent,
    503, the records sentence, and the error's kind alone in the log."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        monkeypatch.setattr(store_of(browser), "review_grade_report", REFUSED[refusal]())
        before = every_row(database(settings))
        with caplog.at_level(logging.WARNING):
            answer = browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        after = every_row(database(settings))

    kind = "DatabaseError" if refusal == "a database error" else "OperationalError"
    assert answer.status_code == 503, answer.text[:600]
    assert problem_said(answer.text) == f"{RECORDS_UNREAD} {grade_routes.TEXT_KEPT}"
    assert whole_form(answer.text, REVIEW) == {"report_text": REPORT}
    assert f"could not be read: {kind}" in caplog.text
    assert "database is locked" not in caplog.text
    assert after == before


def test_a_review_while_another_program_holds_the_file_keeps_the_pasted_text(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = open_household(tmp_path)
    with (
        HangWatch(capsys) as watch,
        quietly_at(settings) as browser,
        HeldByAnother(database(settings)),
    ):
        answer, _ = watch.press(
            lambda: browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)
        )

    assert answer.status_code == 503, answer.text[:600]
    assert problem_said(answer.text) == f"{RECORDS_UNREAD} {grade_routes.TEXT_KEPT}"
    assert whole_form(answer.text, REVIEW) == {"report_text": REPORT}


def test_a_review_whose_read_fails_another_way_is_still_the_server_s_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        monkeypatch.setattr(store_of(browser), "review_grade_report", refusing(RuntimeError))
        with pytest.raises(RuntimeError):
            browser.post(REVIEW, data={"report_text": REPORT}, headers=PAGE)


CHANGED_TEXT: Final = REPORT.replace("| 7.0 ", "| 8.0 ")
"""Wren's report with one cell changed, as a parent might edit the text before pressing."""


@pytest.mark.parametrize(
    "form_is",
    ["answered whole", "without an answer about her name", "of a changed text"],
)
def test_a_check_whose_read_is_refused_keeps_what_was_sent_and_offers_only_a_check(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, form_is: str
) -> None:
    """Check these answers, its read refused before anything is written: the records sentence
    at 503, the text and answers kept, the press offered again as a check with no Save, and
    the save never made."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        form = answered(review_page(browser))
        if form_is == "without an answer about her name":
            del form["identity"]
        if form_is == "of a changed text":
            form = {**form, "report_text": CHANGED_TEXT}
        store = store_of(browser)
        made = saves_counted(monkeypatch, store)
        refusal = refusing_coded("SQLITE_BUSY")
        monkeypatch.setattr(store, "review_grade_report", refusal)
        monkeypatch.setattr(store, "check_grade_answers", refusal)
        before = every_row(database(settings))
        answer = browser.post(CHECK, data=form, headers=PAGE)
        after = every_row(database(settings))

    changed = form_is == "of a changed text"
    kept = grade_routes.TEXT_KEPT_ANSWER_AGAIN if changed else grade_routes.BOTH_KEPT
    sent = retried(answer, CHECK, kept)
    main = main_of(answer.text)
    assert f'action="{SAVE}"' not in main
    assert "Save selected results" not in main
    assert ">Check these answers</button>" in main
    assert whole_form(answer.text, EDIT) == {"report_text": form["report_text"]}
    if changed:
        assert not [name for name in sent if grade_routes.by_a_row(name)]
        assert sent["report_text"] == CHANGED_TEXT
    else:
        assert sent == form
    assert made == []
    assert after == before


@pytest.mark.parametrize("form_is", ["without an answer about her name", "of a changed text"])
def test_a_save_whose_read_before_its_write_is_refused_never_saves(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, form_is: str
) -> None:
    """A save whose form needs an answer, or whose text changed, reads the review before any
    write. That read refused: the records sentence at 503 on the retry page, the text, answers
    and selections kept with the stale-answer safeguards, and the save never made."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        form = answered(review_page(browser))
        if form_is == "without an answer about her name":
            del form["identity"]
        else:
            form = {**form, "report_text": CHANGED_TEXT}
        store = store_of(browser)
        made = saves_counted(monkeypatch, store)
        monkeypatch.setattr(store, "review_grade_report", refusing_coded("SQLITE_IOERR"))
        before = every_row(database(settings))
        answer = browser.post(SAVE, data=form, headers=PAGE)
        after = every_row(database(settings))

    changed = form_is == "of a changed text"
    kept = grade_routes.TEXT_KEPT_ANSWER_AGAIN if changed else grade_routes.BOTH_KEPT
    sent = retried(answer, SAVE, kept)
    if changed:
        assert not [name for name in sent if grade_routes.by_a_row(name)]
    else:
        assert sent == form
    assert made == []
    assert after == before


def retitled_and_answered(browser: TestClient) -> dict[str, str]:
    """The retitled report's review, its first renamed row answered as the saved result it asks
    about and ticked."""
    form = as_sent(review_page(browser, RETITLED))
    form.update({"match.5": form["candidates.5"], "select.5": "1"})
    return form


def test_a_save_returned_for_a_changed_revision_whose_review_can_t_be_read_keeps_what_was_sent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save is made and writes nothing, since another tab's save of the other renamed row
    moved the class on; the review it returns, still asking about this row, can't then be
    rebuilt with the answer kept. The records sentence at 503, the form kept as sent."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        first_saved(browser)
        one_tab = retitled_and_answered(browser)
        another_tab = as_sent(review_page(browser, RETITLED))
        another_tab.update({"match.6": another_tab["candidates.6"], "select.6": "1"})
        another_tab.pop("select.5", None)
        assert browser.post(SAVE, data=another_tab, headers=PAGE).status_code == 303
        made_then_refusing(
            monkeypatch,
            store_of(browser),
            "save_grade_report",
            "review_grade_report",
            refusing_coded("SQLITE_BUSY"),
        )
        before = every_row(database(settings))
        answer = browser.post(SAVE, data=one_tab, headers=PAGE)
        after = every_row(database(settings))

    assert retried(answer, SAVE, grade_routes.BOTH_KEPT) == one_tab
    assert after == before


def page_saved_before(browser: TestClient) -> dict[str, str]:
    """A page whose acceptance ID a save recorded, sent again with its renamed row now answered
    and ticked, which that save left alone."""
    form = answered_and_ticked(browser)
    left_alone = {
        name: value for name, value in form.items() if name not in {"match.5", "select.5"}
    }
    assert browser.post(SAVE, data=left_alone, headers=PAGE).status_code == 303
    return form


def refused_and_then_unread(
    monkeypatch: pytest.MonkeyPatch, store: object, refusal: Callable[..., object]
) -> tuple[Callable[..., object], list[str]]:
    """``refusal`` as the review's read; once it refuses, every other call of the store but its
    closing is recorded instead of made. The read, and the calls recorded."""
    calls_after: list[str] = []

    def read(*args: object, **kwargs: object) -> object:
        try:
            return refusal(*args, **kwargs)
        except sqlite3.Error:
            for name in dir(store):
                if name != "close" and not name.startswith("_") and callable(getattr(store, name)):
                    monkeypatch.setattr(
                        store, name, lambda *_, name=name, **__: calls_after.append(name)
                    )
            raise

    return read, calls_after


@pytest.mark.parametrize("failing", ["the review", "the answers' review"])
@pytest.mark.parametrize("route", [CHECK, SAVE], ids=["check", "save"])
def test_a_page_saved_before_whose_review_can_t_be_rebuilt_shows_what_it_sent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, route: str, failing: str
) -> None:
    """A page sent again under the acceptance ID another tab's save recorded, whose review
    then can't be rebuilt, at its first read or at the read of the answers it keeps: the
    earlier save's notice and link at 503, and what the page sent, read-only, with no form
    and no further read."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        form = page_saved_before(browser)
        store = store_of(browser)
        refused, reads_after = refused_and_then_unread(
            monkeypatch,
            store,
            refused_from_call(
                1 if failing == "the review" else 2,
                store.review_grade_report,
                refusing_coded("SQLITE_BUSY"),
            ),
        )
        made_then_refusing(
            monkeypatch,
            store,
            "save_grade_report" if route == SAVE else "check_grade_answers",
            "review_grade_report",
            refused,
        )
        before = every_row(database(settings))
        answer = browser.post(route, data=form, headers=PAGE)
        after = every_row(database(settings))

    assert answer.status_code == 503, answer.text[:600]
    assert f"<title>Blossom - {REVIEW_HEADING}</title>" in answer.text
    main = main_of(answer.text)
    assert problem_said(answer.text) == (
        f"{grade_routes.SAVED_ELSEWHERE} {RECORDS_UNREAD} See what was saved"
    )
    earlier = SAVED.format(acceptance_id=form["acceptance_id"])
    assert f'<a href="{earlier}">See what was saved</a>' in main
    assert "<form" not in main
    assert "<button" not in main
    assert re.search(rf"<h2[^>]*>{SENT_HEADING}</h2>", main)
    assert NO_NAMES_HERE in words(main)
    assert re.search(r"<textarea[^>]*\breadonly\b", main)
    assert str(escape(RETITLED)) in main
    said = words(main)
    assert f"Shows {FIRST_TERM.header.student_line}" in said
    ticked = said[said.index("Results ticked to save") :]
    assert "Zebra Field Notes The same assignment as one on record" in ticked
    assert "Results not ticked to save" not in said
    assert "Nothing was saved" not in said
    assert "Save selected results" not in said
    assert reads_after == []
    assert after == before


def test_a_check_of_a_page_saved_before_shows_its_unticked_answers_apart(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The renamed row answered but not ticked, checked after another tab's save, whose review
    can't be rebuilt: the row and its answer are shown under the results not ticked, and with
    nothing else ticked, no results are said to be ticked."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        form = page_saved_before(browser)
        del form["select.5"]
        form["match.5"] = "different"
        store = store_of(browser)
        made_then_refusing(
            monkeypatch,
            store,
            "check_grade_answers",
            "review_grade_report",
            refusing_coded("SQLITE_BUSY"),
        )
        answer = browser.post(CHECK, data=form, headers=PAGE)

    assert answer.status_code == 503, answer.text[:600]
    said = words(main_of(answer.text))
    assert "Results ticked to save" not in said
    assert "Results not ticked to save Zebra Field Notes A different assignment" in said


RESULT_A: Final = "result-" + "a" * 32
RESULT_B: Final = "result-" + "b" * 32
POSITIONS: Final = grade_routes.positions_of(FIRST_TERM)
FIRST_ROW: Final = POSITIONS.first_row
"""The place of the report's first row on its review page."""
ROW_TITLES: Final = [
    row.assignment.text.strip() for category in FIRST_TERM.categories for row in category.rows
]


def sent(fields: dict[str, str], *, complete: bool = True, text_changed: bool = False) -> Any:  # noqa: ANN401
    """What the page shows a review form sent, built from ``fields`` alone."""
    return grade_routes.sent_view(fields, FIRST_TERM, complete=complete, text_changed=text_changed)


@pytest.mark.parametrize(
    ("identity", "label"),
    [
        ("confirmed", "These are her grades"),
        ("hers", "Yes, this is her name"),
        ("misread", "The name was misread"),
        ("not_hers", "Not hers"),
    ],
)
def test_what_was_sent_says_the_answer_about_her_name_by_the_page_s_own_label(
    identity: str, label: str
) -> None:
    assert sent({"identity": identity}).about == (grade_routes.SentLine(label),)


def test_what_was_sent_shows_the_student_line_a_page_showed() -> None:
    assert sent({"identity": "shown"}).about == (
        grade_routes.SentLine("Shows", FIRST_TERM.header.student_line),
    )


def test_what_was_sent_shows_each_answer_about_the_year_term_month_class_and_use() -> None:
    header = FIRST_TERM.header
    shown = sent(
        {
            "setup": "other",
            "setup_year": "2027-2028",
            "setup_term": "T2 <b>",
            "first_month": "8",
            "class": "new",
            "class_name": "Bio & <i>Lab</i>",
            "use": "earlier",
        }
    )

    assert shown.about == (
        grade_routes.SentLine("Another:"),
        grade_routes.SentLine("School year:", "2027-2028"),
        grade_routes.SentLine("Term:", "T2 <b>"),
        grade_routes.SentLine(f"Month the {header.year_label} school year starts:", "August"),
        grade_routes.SentLine("Name for this class:", "Bio & <i>Lab</i>"),
        grade_routes.SentLine("Keep as an earlier report"),
    )
    assert (shown.ticked, shown.unticked) == ((), ())


@pytest.mark.parametrize(
    ("fields", "complete", "lines"),
    [
        ({"setup": "report"}, True, [("This report's:", "TERM · YEAR")]),
        ({"first_month": "unsure"}, True, [("Month the YEAR school year starts:", "Not sure yet")]),
        ({"first_month": ""}, True, []),
        (
            {"class": "class-" + "c" * 32 + ":3"},
            True,
            [("It's the same class as a class on record", None)],
        ),
        ({"use": "current"}, True, [("Use this as the current school record", None)]),
        ({"use": "current"}, False, [("Use these values where this report provides them", None)]),
        ({}, True, []),
    ],
)
def test_what_was_sent_shows_an_answer_only_as_it_was_sent(
    fields: dict[str, str], complete: bool, lines: list[tuple[str, str | None]]
) -> None:
    """An empty month and a field not sent show nothing, and no choice stands in for them."""
    header = FIRST_TERM.header
    expected = tuple(
        grade_routes.SentLine(
            label.replace("YEAR", header.year_label),
            None
            if value is None
            else value.replace("TERM", header.term_label).replace("YEAR", header.year_label),
        )
        for label, value in lines
    )
    assert sent(fields, complete=complete).about == expected


def test_what_was_sent_sets_ticked_results_apart_from_unticked_rows_with_answers() -> None:
    """Ticked items under one heading with their answers, conflicting ones included; unticked
    rows that sent an answer under the other; an unticked row with nothing sent nowhere."""
    first, second, third = FIRST_ROW, FIRST_ROW + 1, FIRST_ROW + 2
    shown = sent(
        {
            "select.0": "1",
            f"select.{first}": "1",
            f"match.{first}": RESULT_A,
            f"choose.{first}": RESULT_B,
            f"match.{second}": "different",
            f"choose.{third}": "",
        }
    )

    assert shown.ticked == (
        grade_routes.SentItem("Term grade on this report", authored=False, answers=()),
        grade_routes.SentItem(
            ROW_TITLES[0],
            authored=True,
            answers=("The same assignment as one on record", "Chosen: an assignment on record"),
        ),
    )
    assert shown.unticked == (
        grade_routes.SentItem(ROW_TITLES[1], authored=True, answers=("A different assignment",)),
    )


def test_what_was_sent_says_a_choice_to_pick_and_its_pick_apart() -> None:
    row = FIRST_ROW
    shown = sent({f"select.{row}": "1", f"match.{row}": "choose"})

    assert shown.ticked == (
        grade_routes.SentItem(
            ROW_TITLES[0], authored=True, answers=("Choose an existing assignment",)
        ),
    )


def test_a_changed_text_s_form_shows_no_answer_against_its_rows() -> None:
    """A form whose text changed is read without its rows' fields; any such field is never laid
    against the rows of the text sent."""
    shown = sent(
        {"identity": "hers", f"select.{FIRST_ROW}": "1", f"match.{FIRST_ROW}": "different"},
        text_changed=True,
    )

    assert shown.about == (grade_routes.SentLine("Yes, this is her name"),)
    assert (shown.ticked, shown.unticked) == ((), ())


def designed_unshown(
    answer: Any,  # noqa: ANN401
    *,
    status: int,
    heading: str,
    said: str,
    unshown: str,
    again: str,
    ways_back: tuple[tuple[str, str], ...] = (),
    grades: str = GRADES,
) -> str:
    """The page a designed answer gives when its own page can't be read: its outcome sentence
    and status, then what can't be shown, with one link for ``again``: "Try again", or the
    page's own "Show" link where the outcome already says to try again; the ways back, Grades
    marked in the menu, and no form. Its main part."""
    assert answer.status_code == status, (answer.status_code, answer.text[:600])
    assert f"<title>Blossom - {escape(heading)}</title>" in answer.text
    main = main_of(answer.text)
    (shown,) = re.findall(r"<h1>(.*?)</h1>", main, re.S)
    assert words(shown).replace("\xad", "") == heading
    opening = '<p class="problem" role="alert" id="problem-summary" tabindex="-1" autofocus>'
    label = SHOW_PAGE[heading] if said.endswith("Try again.") else "Try again"
    alert = f'{opening}{escape(f"{said} {unshown}")} <a href="{again}">{label}</a></p>'
    assert alert in main, main[:900]
    assert main.count("<a ") == len(ways_back) + 1
    ways = re.findall(r'<p class="return"><a href="([^"]*)">([^<]*)</a></p>', main)
    assert tuple(ways) == ways_back
    assert f'<a href="{grades}" aria-current="page">Grades</a>' in answer.text
    assert "<form" not in main
    assert "Internal Server Error" not in answer.text
    return main


@pytest.mark.parametrize(("route", "grades"), [(VIEW, GRADES), (HER_VIEW, HER_GRADES)])
def test_a_term_shown_refused_whose_grades_can_t_be_read_keeps_its_answer(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, route: str, grades: str
) -> None:
    """A term to show that the form doesn't name is refused with 422 on Grades. When Grades
    can't be read, the refusal keeps its sentence and status, then says Grades can't be
    shown."""
    with quietly_at(open_household(tmp_path)) as browser:
        on_record(browser)
        monkeypatch.setattr(store_of(browser), "grade_contexts", refusing_coded("SQLITE_BUSY"))
        answer = browser.post(route, data={"view": "not a term"}, headers=PAGE)

    designed_unshown(
        answer,
        status=422,
        heading="Grades",
        said=grade_routes.TERM_NOT_ON_RECORD,
        unshown=GRADES_UNSHOWN_SAID,
        again=grades,
        grades=grades,
    )


TERM_SHOWN_NOT_CHANGED: Final = "The term shown wasn't changed. Try again."
TERM_SHOWN_UNKNOWN: Final = "Blossom couldn't tell whether the term shown changed."
VIEW_WRITE_REFUSALS: Final[dict[str, tuple[Callable[[], Callable[..., None]], str]]] = {
    "busy": (lambda: refusing_coded("SQLITE_BUSY"), TERM_SHOWN_NOT_CHANGED),
    "an I/O error": (lambda: refusing_coded("SQLITE_IOERR"), TERM_SHOWN_UNKNOWN),
    "with no code": (refusing, TERM_SHOWN_UNKNOWN),
    "a database error": (lambda: refusing(sqlite3.DatabaseError), TERM_SHOWN_UNKNOWN),
}
"""Each way the write of a term to show is refused, and what the answer says of it."""


@pytest.mark.parametrize("refusal", list(VIEW_WRITE_REFUSALS))
@pytest.mark.parametrize(("route", "grades"), [(VIEW, GRADES), (HER_VIEW, HER_GRADES)])
def test_a_term_shown_whose_write_is_refused_says_whether_it_changed(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    grades: str,
    refusal: str,
) -> None:
    """A busy refusal says the term shown wasn't changed; any other says Blossom couldn't tell.
    Both are 500, on Grades as it reads, and never say choosing again is safe."""
    refused, said = VIEW_WRITE_REFUSALS[refusal]
    with quietly_at(open_household(tmp_path)) as browser:
        on_record(browser)
        monkeypatch.setattr(store_of(browser), "choose_view", refused())
        answer = browser.post(route, data={"view": "current"}, headers=PAGE)

    assert answer.status_code == 500, answer.text[:600]
    assert problem_said(answer.text) == said
    assert "Choosing again is safe" not in answer.text
    assert f'<a href="{grades}" aria-current="page">Grades</a>' in answer.text


@pytest.mark.parametrize("refusal", list(VIEW_WRITE_REFUSALS))
def test_a_term_shown_whose_write_and_grades_are_refused_keeps_its_sentence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    refused, said = VIEW_WRITE_REFUSALS[refusal]
    with quietly_at(open_household(tmp_path)) as browser:
        on_record(browser)
        store = store_of(browser)
        monkeypatch.setattr(store, "choose_view", refused())
        monkeypatch.setattr(store, "grade_contexts", refusing_coded("SQLITE_BUSY"))
        answer = browser.post(VIEW, data={"view": "current"}, headers=PAGE)

    designed_unshown(
        answer,
        status=500,
        heading="Grades",
        said=said,
        unshown=GRADES_UNSHOWN_SAID,
        again=GRADES,
    )


@pytest.mark.parametrize("held", ["whole", "for reading"])
def test_a_term_shown_while_another_program_holds_the_file_says_it_wasn_t_changed(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], held: str
) -> None:
    """Held whole, the write's start waits and is refused busy, and Grades can't be read; held
    for reading, the write's commit is refused busy and Grades reads. Either way the term shown
    wasn't changed, and the row holding it reads as before."""
    settings = open_household(tmp_path)
    with HangWatch(capsys) as watch, quietly_at(settings) as browser:
        on_record(browser)
        before = every_row(database(settings))
        with HeldByAnother(database(settings), reading=held == "for reading"):
            answer, _ = watch.press(
                lambda: browser.post(VIEW, data={"view": "2026-2027 T1"}, headers=PAGE)
            )
        after = every_row(database(settings))

    if held == "whole":
        designed_unshown(
            answer,
            status=500,
            heading="Grades",
            said=TERM_SHOWN_NOT_CHANGED,
            unshown=GRADES_UNSHOWN_SAID,
            again=GRADES,
        )
    else:
        assert answer.status_code == 500, answer.text[:600]
        assert problem_said(answer.text) == TERM_SHOWN_NOT_CHANGED
    assert after == before


def test_a_term_shown_whose_write_fails_another_way_is_still_the_server_s_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at(open_household(tmp_path)) as browser:
        on_record(browser)
        monkeypatch.setattr(store_of(browser), "choose_view", refusing(RuntimeError))
        with pytest.raises(RuntimeError):
            browser.post(VIEW, data={"view": "current"}, headers=PAGE)


CURRENT_TERM_OUTCOMES: Final[dict[str, tuple[type[Exception] | None, str, int]]] = {
    "not on record": (None, "TERM_NOT_ON_RECORD", 422),
    "an outcome unknown": (GradeTransactionLost, "CONTEXT_UNKNOWN", 500),
    "not saved": (GradeReportNotSaved, "NOT_SAVED", 500),
}
"""Each designed answer of a choice of the current term: the error its write raises (none for
a form that names no term), the sentence by its name, and its status."""


@pytest.mark.parametrize("outcome", list(CURRENT_TERM_OUTCOMES))
def test_a_current_term_answer_whose_grades_can_t_be_read_keeps_its_sentence_and_status(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    raised, name, status = CURRENT_TERM_OUTCOMES[outcome]
    with quietly_at(open_household(tmp_path)) as browser:
        on_record(browser)
        store = store_of(browser)
        sent = {"shown": "2026-2027 T1", "term": "2026-2027 T1"}
        if raised is None:
            sent = {"shown": "", "term": ""}
        else:
            failure = raised

            def write(*_: object, **__: object) -> None:
                msg = "synthetic"
                raise failure(msg)

            monkeypatch.setattr(store, "set_current_context", write)
        monkeypatch.setattr(store, "grade_contexts", refusing_coded("SQLITE_BUSY"))
        answer = browser.post(CURRENT_TERM, data=sent, headers=PAGE)

    designed_unshown(
        answer,
        status=status,
        heading="Grades",
        said=getattr(grade_routes, name),
        unshown=GRADES_UNSHOWN_SAID,
        again=GRADES,
    )


def a_name_s_block(browser: TestClient) -> tuple[str, str]:
    """The first homework class name's block on the page, and Biology's class ID."""
    biology = capture_class(store_of(browser), NAMES_BIOLOGY)
    block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
    return block, biology


HOMEWORK_CLASS_OUTCOMES: Final[dict[str, tuple[type[Exception] | None, str, int]]] = {
    "no class chosen": (None, "CHOOSE_A_CLASS", 422),
    "an outcome unknown": (GradeTransactionLost, "SAVE_UNKNOWN", 500),
    "not saved": (GradeReportNotSaved, "NOT_SAVED", 500),
}
"""Each designed answer of a homework class name's press: the error its write raises (none
for a form with no class), the sentence by its name, and its status."""


@pytest.mark.parametrize("outcome", list(HOMEWORK_CLASS_OUTCOMES))
def test_a_homework_class_answer_whose_page_can_t_be_read_keeps_its_sentence_and_status(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    raised, name, status = HOMEWORK_CLASS_OUTCOMES[outcome]
    with naming(open_household(tmp_path), NAMES_BIOLOGY, homework=("Geometry",)) as browser:
        block, biology = a_name_s_block(browser)
        store = store_of(browser)
        sent = sent_by(block, **{"class": "" if raised is None else biology})
        if raised is not None:
            failure = raised

            def write(*_: object, **__: object) -> None:
                msg = "synthetic"
                raise failure(msg)

            monkeypatch.setattr(store, "connect_homework_class", write)
        monkeypatch.setattr(store, "grade_contexts", refusing_coded("SQLITE_BUSY"))
        answer = browser.post(HOMEWORK_CLASSES, data=sent, headers=PAGE)

    designed_unshown(
        answer,
        status=status,
        heading="Homework class names",
        said=getattr(grade_routes, name),
        unshown=NAMES_UNSHOWN_SAID,
        again=HOMEWORK_CLASSES,
    )


@pytest.mark.parametrize("answer_is", ["connecting", "removing", "standing already"])
def test_a_homework_class_answer_saved_whose_page_can_t_be_read_says_it_was_saved(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, answer_is: str
) -> None:
    """The answer is written and committed; the read for the page after it is refused. The
    answer says it was saved, by the name sent, escaped as written, at 503, with a way to the
    page that doesn't send the answer again. A fresh connection then finds one row in the
    whole table of answers: the fixture's school year, the sent name's key, and Biology when
    connecting or standing already, or no class when removing."""
    settings = open_household(tmp_path)
    name = "Lab <b>& Field</b>"
    with naming(settings, NAMES_BIOLOGY, homework=(name,)) as browser:
        biology = capture_class(store_of(browser), NAMES_BIOLOGY)
        (block,) = [
            one
            for one in name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
            if name_of(one) == name
        ]
        if answer_is in ("removing", "standing already"):
            connected = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
            assert connected.status_code == 303
            (block,) = [
                one
                for one in name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)
                if name_of(one) == name
            ]
        chosen = NOT_CONNECTED_OPTION if answer_is == "removing" else biology
        made_then_refusing(
            monkeypatch,
            store_of(browser),
            "connect_homework_class",
            "all_assignments",
            refusing_coded("SQLITE_BUSY"),
        )
        answer = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": chosen}))

    fresh = sqlite3.connect(database(settings))
    try:
        stored = fresh.execute(
            f"SELECT year_label, name_key, class_id FROM {MAPPING}"  # noqa: S608
        ).fetchall()
    finally:
        fresh.close()
    assert answer.status_code == 503, answer.text[:600]
    main = main_of(answer.text)
    sentence = f"Your answer for {name} was saved. {NAMES_UNSHOWN_SAID}"
    assert (
        '<p class="problem" role="alert" id="problem-summary" tabindex="-1" autofocus>'
        f'{escape(sentence)} <a href="{HOMEWORK_CLASSES}">Show homework class names</a></p>'
    ) in main
    assert "<b>" not in main
    assert "<form" not in main
    assert f'<a href="{GRADES}" aria-current="page">Grades</a>' in answer.text
    expected = None if answer_is == "removing" else biology
    assert stored == [("2026-2027", gradebook.name_key(name), expected)]


def test_the_busy_check_is_shared_by_the_import_and_grade_pages() -> None:
    """One check of a busy file serves both: the import pages take it from the shared place."""
    from blossom.routes import imports, store_refusals

    assert imports.busy_file is store_refusals.busy_file
    assert frozenset({sqlite3.SQLITE_BUSY}) == store_refusals.BUSY_CODES


PRESS_REFUSED: Final = {
    "a review": (REVIEW, "review_grade_report", None, 503),
    "a check": (CHECK, "check_grade_answers", None, 503),
    "a save before its write": (SAVE, "review_grade_report", "identity", 503),
    "a term shown": (VIEW, "choose_view", None, 500),
}
"""Each press whose read or write is refused, the store call refused, the field left out of its
form, and its answer's status."""


@pytest.mark.parametrize("press", list(PRESS_REFUSED))
def test_with_sign_in_on_a_press_s_answer_to_a_refused_read_is_kept_from_caches(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    """Signed in as a parent, each new answer is marked no-store, as the same press's ordinary
    answer is."""
    route, refused, left_out, status = PRESS_REFUSED[press]
    settings = signed_in_household(tmp_path)
    with quietly_at(settings, client="192.0.2.10", host="testserver") as browser:
        signed_in(browser, THEIRS)
        form: dict[str, str] = {"report_text": REPORT}
        if route in (CHECK, SAVE):
            form = answered(review_page(browser))
            if left_out is not None:
                del form[left_out]
        if route == VIEW:
            on_record(browser)
            form = {"view": "current"}
        ordinary = browser.post(route, data=form, headers=PAGE)
        store = store_of(browser)
        monkeypatch.setattr(store, refused, refusing_coded("SQLITE_BUSY"))
        if route == VIEW:
            monkeypatch.setattr(store, "grade_contexts", refusing_coded("SQLITE_BUSY"))
        answer = browser.post(route, data=form, headers=PAGE)

    assert ordinary.headers["cache-control"] == "no-store", ordinary.status_code
    assert answer.status_code == status, answer.text[:600]
    assert answer.headers["cache-control"] == "no-store"


def test_a_returned_save_s_retry_keeps_its_page_and_a_save_from_it_is_checked_as_any_is(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry a returned save answers, when its review can't be rebuilt, carries the page's
    own acceptance ID and revision, its text, answers and ticks. Sent again once the file
    reads, its save is checked as any save is: the class moved on, so the review comes back
    and nothing is written."""
    settings = open_household(tmp_path)
    with quietly_at(settings) as browser:
        first_saved(browser)
        one_tab = retitled_and_answered(browser)
        another_tab = as_sent(review_page(browser, RETITLED))
        another_tab.update({"match.6": another_tab["candidates.6"], "select.6": "1"})
        another_tab.pop("select.5", None)
        assert browser.post(SAVE, data=another_tab, headers=PAGE).status_code == 303
        store = store_of(browser)
        saving, reading = store.save_grade_report, store.review_grade_report
        made_then_refusing(
            monkeypatch, store, "save_grade_report", "review_grade_report", refusing()
        )
        retry = browser.post(SAVE, data=one_tab, headers=PAGE)
        monkeypatch.setattr(store, "save_grade_report", saving)
        monkeypatch.setattr(store, "review_grade_report", reading)
        sent = retried(retry, SAVE, grade_routes.BOTH_KEPT)
        before = every_row(database(settings))
        again = browser.post(SAVE, data=sent, headers=PAGE)
        after = every_row(database(settings))

    assert (sent["acceptance_id"], sent["revision"]) == (
        one_tab["acceptance_id"],
        one_tab["revision"],
    )
    assert again.status_code == 409, again.text[:600]
    assert escape(grade_routes.CHANGED_WHILE_REVIEWING) in again.text
    assert after == before


def failing_otherwise(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, place: str
) -> Callable[[], object]:
    """The press ``place`` names, with a failure that isn't the file's at the read its new
    catch covers."""
    store = store_of(browser)
    failure = refusing(RuntimeError)
    if place in ("a rebuilt review after a save", "a rebuilt review after a check"):
        form = page_saved_before(browser)
        call = "save_grade_report" if place.endswith("save") else "check_grade_answers"
        made_then_refusing(monkeypatch, store, call, "review_grade_report", failure)
        route = SAVE if place.endswith("save") else CHECK
        return lambda: browser.post(route, data=form, headers=PAGE)
    if place == "a check":
        form = answered(review_page(browser))
        monkeypatch.setattr(store, "check_grade_answers", failure)
        return lambda: browser.post(CHECK, data=form, headers=PAGE)
    if place == "a save before its write":
        form = answered(review_page(browser))
        del form["identity"]
        monkeypatch.setattr(store, "review_grade_report", failure)
        return lambda: browser.post(SAVE, data=form, headers=PAGE)
    if place == "the current term's answer":
        on_record(browser)
        monkeypatch.setattr(store, "grade_contexts", failure)
        return lambda: browser.post(CURRENT_TERM, data={"shown": "", "term": ""}, headers=PAGE)
    if place == "a decision's answer":
        monkeypatch.setattr(grade_routes, "result_own", failure)
        sent = {"homework": "", "decision": "link", "revision": "0"}
        return lambda: browser.post(RESULT_HOMEWORK.format(result_id=RESULT_A), data=sent)
    msg = place
    raise AssertionError(msg)


@pytest.mark.parametrize(
    "place",
    [
        "a rebuilt review after a save",
        "a rebuilt review after a check",
        "a check",
        "a save before its write",
        "the current term's answer",
        "a decision's answer",
    ],
)
def test_a_press_s_failure_that_isn_t_the_file_s_is_still_the_server_s_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    with at(open_household(tmp_path)) as browser:
        press = failing_otherwise(browser, monkeypatch, place)
        with pytest.raises(RuntimeError):
            press()


@pytest.mark.parametrize("after", ["the answer is written", "the page's read"])
def test_a_homework_class_failure_that_isn_t_the_file_s_is_still_the_server_s_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    with naming(open_household(tmp_path), NAMES_BIOLOGY, homework=("Geometry",)) as browser:
        block, biology = a_name_s_block(browser)
        store = store_of(browser)
        if after == "the answer is written":
            made_then_refusing(
                monkeypatch,
                store,
                "connect_homework_class",
                "all_assignments",
                refusing(RuntimeError),
            )
            sent = sent_by(block, **{"class": biology})
        else:
            monkeypatch.setattr(store, "grade_contexts", refusing(RuntimeError))
            sent = sent_by(block, **{"class": ""})
        with pytest.raises(RuntimeError):
            browser.post(HOMEWORK_CLASSES, data=sent, headers=PAGE)


SIGNED_IN_ANSWERS: Final = (
    "a page saved before, by its save",
    "a page saved before, by its check",
    "the current term's refusal",
    "a homework class answer saved",
    "a decision's own read",
)
"""The new answers the sign-in test above doesn't reach."""


@pytest.mark.parametrize("answer_to", SIGNED_IN_ANSWERS)
def test_with_sign_in_on_each_other_new_answer_is_kept_from_caches(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, answer_to: str
) -> None:
    """Signed in as a parent, each answer is marked no-store, as the same press's ordinary
    answer is."""
    settings = signed_in_household(tmp_path)
    busy = refusing_coded("SQLITE_BUSY")
    with quietly_at(settings, client="192.0.2.10", host="testserver") as browser:
        signed_in(browser, THEIRS)
        store = store_of(browser)
        if answer_to.startswith("a page saved before"):
            form = page_saved_before(browser)
            route = SAVE if answer_to.endswith("save") else CHECK
            ordinary = browser.post(CHECK, data=form, headers=PAGE)
            call = "save_grade_report" if route == SAVE else "check_grade_answers"
            made_then_refusing(monkeypatch, store, call, "review_grade_report", busy)
            answer = browser.post(route, data=form, headers=PAGE)
            status = 503
        elif answer_to == "the current term's refusal":
            on_record(browser)
            sent = {"shown": "", "term": ""}
            ordinary = browser.post(CURRENT_TERM, data=sent, headers=PAGE)
            monkeypatch.setattr(store, "grade_contexts", busy)
            answer = browser.post(CURRENT_TERM, data=sent, headers=PAGE)
            status = 422
        elif answer_to == "a homework class answer saved":
            assert isinstance(save_grade(store, NAMES_BIOLOGY, key=SEED_KEY), GradeReportSaved)
            store.put_on_record([homework_named("Geometry", "assignment-named-0")], {})
            biology = capture_class(store, NAMES_BIOLOGY)
            block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
            ordinary = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": ""}))
            made_then_refusing(
                monkeypatch, store, "connect_homework_class", "all_assignments", busy
            )
            answer = browser.post(HOMEWORK_CLASSES, data=sent_by(block, **{"class": biology}))
            status = 503
        else:
            address = RESULT_HOMEWORK.format(result_id=RESULT_A)
            refused = {"homework": "", "decision": "link", "revision": "0"}
            ordinary = browser.post(address, data=refused, headers=PAGE)
            monkeypatch.setattr(grade_routes, "result_own", busy)
            sent = {"homework": "assignment-1", "decision": "link", "revision": "0"}
            answer = browser.post(address, data=sent, headers=PAGE)
            status = 503

    assert ordinary.headers["cache-control"] == "no-store", ordinary.status_code
    assert answer.status_code == status, answer.text[:600]
    assert answer.headers["cache-control"] == "no-store"


MARKED: Final = REPORT.replace("| Seed Germination Log |", "| Seed <b>Log</b> & Co  |")
"""Wren's report with a result's title holding markup and an ampersand, as a school might
write them."""


def test_a_page_saved_before_shows_what_was_typed_and_written_escaped(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A typed class name and a result's title that hold markup are shown as text on the page
    of what was sent, never as markup."""
    typed = "Bio <i>Lab</i> & Co"
    with quietly_at(open_household(tmp_path)) as browser:
        form = answered(review_page(browser, MARKED), class_name=typed)
        assert browser.post(SAVE, data=unticked(form, "0"), headers=PAGE).status_code == 303
        made_then_refusing(
            monkeypatch,
            store_of(browser),
            "save_grade_report",
            "review_grade_report",
            refusing_coded("SQLITE_BUSY"),
        )
        answer = browser.post(SAVE, data=form, headers=PAGE)

    assert answer.status_code == 503, answer.text[:600]
    main = main_of(answer.text)
    assert "Name for this class:" in words(main)
    assert str(escape(typed)) in main
    assert "<i>Lab</i>" not in main
    assert str(escape("Seed <b>Log</b> & Co")) in main
    assert "<b>Log</b>" not in main


@pytest.mark.parametrize(
    "press",
    ["a check", "a save before its write", "the current term", "a homework class", "a decision"],
)
def test_a_press_while_another_program_holds_the_file_answers_as_decided(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], press: str
) -> None:
    """Held whole, each press's read or write waits and is refused: the check and the save are
    offered again under the records sentence, the current term and the homework class keep
    their "not saved" sentence with the page's own link, and the decision says the records
    can't be read. Nothing is written."""
    settings = open_household(tmp_path)
    with HangWatch(capsys) as watch, at(settings) as browser:
        if press == "a homework class":
            store = store_of(browser)
            assert isinstance(save_grade(store, NAMES_BIOLOGY, key=SEED_KEY), GradeReportSaved)
            store.put_on_record([homework_named("Geometry", "assignment-named-0")], {})
            biology = capture_class(store, NAMES_BIOLOGY)
            block = name_blocks(browser.get(HOMEWORK_CLASSES, headers=PAGE).text)[0]
            address, sent = HOMEWORK_CLASSES, sent_by(block, **{"class": biology})
        elif press in ("a check", "a save before its write"):
            sent = answered(review_page(browser))
            if press == "a save before its write":
                del sent["identity"]
            address = CHECK if press == "a check" else SAVE
        elif press == "the current term":
            on_record(browser)
            address, sent = CURRENT_TERM, {"shown": "2026-2027 T1", "term": "2026-2027 T1"}
        else:
            address = RESULT_HOMEWORK.format(result_id=RESULT_A)
            sent = {"homework": "assignment-1", "decision": "link", "revision": "0"}
        before = every_row(database(settings))
        with HeldByAnother(database(settings)):
            answer, _ = watch.press(lambda: browser.post(address, data=sent, headers=PAGE))
        after = every_row(database(settings))

    assert after == before
    if press in ("a check", "a save before its write"):
        retried(answer, address, grade_routes.BOTH_KEPT)
    elif press == "the current term":
        designed_unshown(
            answer,
            status=500,
            heading="Grades",
            said=grade_routes.NOT_SAVED,
            unshown=GRADES_UNSHOWN_SAID,
            again=GRADES,
        )
    elif press == "a homework class":
        designed_unshown(
            answer,
            status=500,
            heading="Homework class names",
            said=grade_routes.NOT_SAVED,
            unshown=NAMES_UNSHOWN_SAID,
            again=HOMEWORK_CLASSES,
        )
    else:
        assert answer.status_code == 503, answer.text[:600]
        assert problem_said(answer.text) == f"{RECORDS_UNREAD} Try again"


def test_a_decision_whose_result_isn_t_on_record_and_page_can_t_be_read_says_so(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A decision whose result the write finds no record of answers the result's page as it
    reads; when that read is refused, the page that can't be shown, with no sentence of the
    press's own."""
    with quietly_at(open_household(tmp_path)) as browser:
        store = store_of(browser)

        def no_result(*_: object, **__: object) -> object:
            monkeypatch.setattr(grade_routes, "result_own", refusing_coded("SQLITE_BUSY"))
            return HomeworkLinkResultNotOnRecord()

        monkeypatch.setattr(store, "decide_homework_link", no_result)
        monkeypatch.setattr(grade_routes, "result_own", lambda *_, **__: None)
        sent = {"homework": "assignment-1", "decision": "link", "revision": "0"}
        answer = browser.post(RESULT_HOMEWORK.format(result_id=RESULT_A), data=sent)

    assert answer.status_code == 503, answer.text[:600]
    assert problem_said(answer.text) == (
        "This result's homework can't be shown right now. Try again"
    )


def test_a_current_term_changed_meanwhile_whose_grades_can_t_be_read_keeps_its_sentence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The current term moved on since the page was read: the press keeps its sentence and its
    409 when Grades can't then be read."""
    with quietly_at(open_household(tmp_path)) as browser:
        seeded(browser, FIRST_TERM, SECOND_TERM)
        moved = {"shown": "2026-2027 T1", "term": "2026-2027 T2"}
        assert browser.post(CURRENT_TERM, data=moved, headers=PAGE).status_code == 303
        made_then_refusing(
            monkeypatch,
            store_of(browser),
            "set_current_context",
            "grade_contexts",
            refusing_coded("SQLITE_BUSY"),
        )
        stale = {"shown": "2026-2027 T1", "term": "2026-2027 T1"}
        answer = browser.post(CURRENT_TERM, data=stale, headers=PAGE)

    designed_unshown(
        answer,
        status=409,
        heading="Grades",
        said=grade_routes.CONTEXT_CHANGED,
        unshown=GRADES_UNSHOWN_SAID,
        again=GRADES,
    )


def test_a_homework_class_name_changed_meanwhile_whose_page_can_t_be_read_keeps_its_sentence(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with naming(open_household(tmp_path), NAMES_BIOLOGY, homework=("Geometry",)) as browser:
        block, biology = a_name_s_block(browser)
        made_then_refusing(
            monkeypatch,
            store_of(browser),
            "connect_homework_class",
            "grade_contexts",
            refusing_coded("SQLITE_BUSY"),
        )
        sent = sent_by(block, **{"class": biology, "shown": biology})
        answer = browser.post(HOMEWORK_CLASSES, data=sent, headers=PAGE)

    designed_unshown(
        answer,
        status=409,
        heading="Homework class names",
        said=grade_routes.NAME_CHANGED,
        unshown=NAMES_UNSHOWN_SAID,
        again=HOMEWORK_CLASSES,
    )
