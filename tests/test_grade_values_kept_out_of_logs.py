# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""A stored grade value Blossom can't decode stops Grades and class details with a plain 500
and one warning that names the error's type, and nothing of the value reaches a log.

Each case runs the application under a real uvicorn server in the test process, on a loopback
port the system chooses, and reads everything it wrote: the response, every log record formatted
whole, and the process's two streams, from the server's start until it has stopped. The stored
value is a made-up marker.

The server is started with ``log_config=None``, so uvicorn configures no logging in the test
process and every handler the process holds stays open. For the block, the test gives uvicorn's
loggers the handlers, formatters and levels of uvicorn's default configuration, its errors on
stderr and its access lines on stdout, and puts each logger back as it was afterwards.
"""

import contextlib
import http.client
import logging
import pathlib
import socket
import sqlite3
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator
from datetime import date
from typing import NamedTuple

import pytest
import uvicorn
from uvicorn.logging import AccessFormatter, DefaultFormatter

from blossom.app import create_app
from blossom.grades.identity import name_form_key
from blossom.grades.review import GradeValueUndecodable
from blossom.grades.text_reader import read_grade_report
from blossom.settings import Settings
from blossom.stores.project_state import Assignment, ProjectStateStore
from tests.support import (
    FIXTURES,
    HERS,
    PLAN_DATE,
    THEIRS,
    capture_class,
    fixture_clock,
    fixture_settings,
    save_grade,
    signed_in_household,
)

MARKER = "wren-made-up-grade-value-3f9a"
"""A text no fixture holds, stored where a decoder's own error would quote it."""
PLAIN = (500, "text/plain; charset=utf-8", "Internal Server Error")
NOT_SHOWN = "blossom.routes.grades WARNING a grade page wasn't shown: GradeValueUndecodable"
NO_SCORE = (
    "blossom.routes.homework_scores WARNING a homework page shows no school score: "
    "GradeValueUndecodable"
)
LOG = "Seed Germination Log"
REPORT = (
    (FIXTURES / "grade_report.md")
    .read_text(encoding="utf-8")
    .replace("09/22", "08/20")
    .replace("09/26", "08/27")
    .replace("09/24", "08/12")
    .replace("10/02", "08/01")
)
"""The synthetic report with the log due in the pinned week, so her week reads its score."""
UVICORN = ("uvicorn", "uvicorn.error", "uvicorn.access")
TRACEBACK = "Traceback (most recent call last)"


class Seen(NamedTuple):
    status: int
    content_type: str | None
    body: str
    records: list[str]
    streams: str


class Record(NamedTuple):
    logger: str
    level: int
    text: str


class Collected(logging.Handler):
    """Every record of the loggers it is attached to, formatted whole, traceback and the chain
    of causes and contexts included, as a stream handler would write it."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
        self.records: list[Record] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(Record(record.name, record.levelno, self.format(record)))

    def taken(self) -> list[Record]:
        held, self.records = self.records, []
        return held


class Block:
    """Everything one served block wrote, from the server's start until it has stopped."""

    def __init__(self) -> None:
        self.records: list[Record] = []
        self.streams: list[str] = []

    def add(self, records: list[Record], streams: str) -> None:
        self.records.extend(records)
        self.streams.append(streams)


def household(tmp_path: pathlib.Path, *, sign_in: bool, broken: bool) -> tuple[Settings, str]:
    """Synthetic state under ``tmp_path``: her log homework, one saved report, its class; with
    ``broken``, the log's stored points presence holds the marker, which no decoder accepts."""
    tmp_path.mkdir(exist_ok=True)
    if sign_in:
        settings = signed_in_household(tmp_path)
    else:
        settings = fixture_settings(
            BLOSSOM_TODAY=PLAN_DATE.isoformat(),
            BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
            BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
            BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
        )
    reading = read_grade_report(REPORT)
    assert reading.draft is not None, reading.not_read
    store = ProjectStateStore.open(pathlib.Path(settings.database_path), fixture_clock())
    homework = Assignment(
        assignment_id="assignment-seed-log",
        course="Biology",
        title=LOG,
        due_date=date(2026, 8, 20),
        dependencies=[],
        reported_submission_status="not_started",
    )
    store.put_on_record([homework], {})
    save_grade(store, reading.draft, key=name_form_key(b"5" * 64))
    class_id = capture_class(store, reading.draft)
    store.close()
    if broken:
        with contextlib.closing(sqlite3.connect(settings.database_path)) as edited, edited:
            changed = edited.execute(
                "UPDATE grade_result_observations SET points_presence = ? "
                "WHERE assignment_text = ?",
                (MARKER, LOG),
            ).rowcount
        assert changed >= 1
    return settings, class_id


def uvicorn_s_default_logging() -> None:
    """The handlers, formatters and levels uvicorn's default configuration gives its loggers,
    attached without ``dictConfig``, which would close every handler the process holds."""
    errors = logging.StreamHandler(sys.stderr)
    errors.setFormatter(DefaultFormatter("%(levelprefix)s %(message)s", use_colors=False))
    access = logging.StreamHandler(sys.stdout)
    access.setFormatter(
        AccessFormatter(
            '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            use_colors=False,
        )
    )
    for name, handlers, propagate in (
        ("uvicorn", [errors], False),
        ("uvicorn.error", [], True),
        ("uvicorn.access", [access], False),
    ):
        one = logging.getLogger(name)
        one.handlers[:] = handlers
        one.setLevel(logging.INFO)
        one.propagate, one.disabled = propagate, False


def stopped_cleanly(block: Block, tail: list[Record], tail_streams: str) -> None:
    """What a block wrote, read once its server has stopped. After the last response was
    checked, only uvicorn's ordinary lines below a warning; in the whole block, no traceback,
    no uvicorn warning or error, and the marker nowhere."""
    late = [
        one.text
        for one in tail
        if not one.logger.startswith("uvicorn")
        or one.level >= logging.WARNING
        or TRACEBACK in one.text
        or MARKER in one.text
    ]
    assert late == [], f"after the last response was checked, the server logged {late}"
    assert TRACEBACK not in tail_streams, "after the last response was checked: a traceback"
    assert MARKER not in tail_streams, "after the last response was checked: the marker"
    texts = [one.text for one in block.records]
    streams = "".join(block.streams)
    assert not [one for one in texts if MARKER in one], "a record of the block holds the marker"
    assert MARKER not in streams, "a stream of the block holds the marker"
    assert not [one for one in texts if TRACEBACK in one], "a record of the block holds a traceback"
    assert TRACEBACK not in streams, "a stream of the block holds a traceback"
    assert not [
        one.text
        for one in block.records
        if one.logger.startswith("uvicorn") and one.level >= logging.WARNING
    ], "uvicorn logged a warning or an error"


@contextlib.contextmanager
def served(settings: Settings, capfd: pytest.CaptureFixture[str]) -> Iterator["Asking"]:
    """The application under a real uvicorn server on a free loopback port, with uvicorn's
    default handlers attached for the block; on the way out, stopped, found stopped, uvicorn's
    loggers put back, and everything the block wrote read and checked."""
    kept = {
        name: (one.handlers[:], one.level, one.propagate, one.disabled)
        for name, one in ((name, logging.getLogger(name)) for name in UVICORN)
    }
    uvicorn_s_default_logging()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(settings), host="127.0.0.1", port=0, env_file=None, log_config=None
        )
    )
    collected = Collected()
    watched = [logging.getLogger(name) for name in ("", "uvicorn", "uvicorn.access")]
    for one in watched:
        one.addHandler(collected)
    block = Block()
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "the server did not start"
        port = server.servers[0].sockets[0].getsockname()[1]
        assert port != 8000
        out, err = capfd.readouterr()
        block.add(collected.taken(), out + err)
        yield Asking(port, collected, capfd, block)
    finally:
        server.should_exit = True
        thread.join(timeout=30)
        for one in watched:
            one.removeHandler(collected)
        for name, (handlers, level, propagate, disabled) in kept.items():
            one = logging.getLogger(name)
            one.handlers[:] = handlers
            one.setLevel(level)
            one.propagate, one.disabled = propagate, disabled
    assert not thread.is_alive(), "the server thread did not end"
    with pytest.raises(OSError):  # noqa: PT011 - a refused connection is the point
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    tail = collected.taken()
    out, err = capfd.readouterr()
    block.add(tail, out + err)
    stopped_cleanly(block, tail, out + err)


class Asking:
    """Requests to one served application, each with what the server wrote while answering."""

    def __init__(
        self, port: int, collected: Collected, capfd: pytest.CaptureFixture[str], block: Block
    ) -> None:
        self.port, self.collected, self.capfd, self.block = port, collected, capfd, block
        self.cookie: str | None = None

    def sign_in(self, passphrase: str) -> None:
        seen = self.ask("/sign-in", form={"passphrase": passphrase})
        assert seen.status == 303, seen

    def ask(self, path: str, *, form: dict[str, str] | None = None) -> Seen:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        origin = f"http://127.0.0.1:{self.port}"
        headers = {"Accept": "text/html", "Origin": origin}
        if self.cookie:
            headers["Cookie"] = self.cookie
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        connection.request("GET" if form is None else "POST", path, body=body, headers=headers)
        answer = connection.getresponse()
        text = answer.read().decode("utf-8")
        cookie = answer.getheader("set-cookie")
        if cookie:
            self.cookie = cookie.split(";", 1)[0]
        seen = (answer.status, answer.getheader("content-type"), text)
        connection.close()
        # An error the server logs is logged after the answer is sent. What is logged later
        # than this wait is read and checked once the server has stopped.
        time.sleep(0.25)
        out, err = self.capfd.readouterr()
        records = self.collected.taken()
        self.block.add(records, out + err)
        return Seen(*seen, [one.text for one in records], out + err)


def pages(class_id: str) -> dict[str, tuple[str, str]]:
    """The four pages that read grade values, each with the passphrase of its tree."""
    details = f"/grades/classes/{class_id}/terms/1"
    return {
        "her Grades": ("/student/grades", HERS),
        "the family's Grades": ("/parent/grades", THEIRS),
        "her class details": (f"/student{details}", HERS),
        "the family's class details": (f"/parent{details}", THEIRS),
    }


def stopped_quietly(seen: Seen) -> None:
    """The plain 500, the one type-only warning, nothing from uvicorn's error logger, and the
    marker in none of the body, the records or the streams."""
    assert (seen.status, seen.content_type, seen.body) == PLAIN
    assert [one for one in seen.records if not one.startswith("uvicorn.access")] == [NOT_SHOWN]
    assert MARKER not in seen.body
    assert not [one for one in seen.records if MARKER in one]
    assert MARKER not in seen.streams


@pytest.mark.parametrize("sign_in", [False, True], ids=["sign-in-off", "sign-in-on"])
def test_a_value_that_cant_be_decoded_stops_each_grade_page_quietly(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str], sign_in: bool
) -> None:
    settings, class_id = household(tmp_path, sign_in=sign_in, broken=True)
    with served(settings, capfd) as asking:
        for name, (path, passphrase) in pages(class_id).items():
            if sign_in:
                asking.sign_in(passphrase)
            seen = asking.ask(path)
            assert seen.status == PLAIN[0], name
            stopped_quietly(seen)


def test_an_implicit_context_holding_stored_text_reaches_no_log(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The named error raised while another error is handled, with no ``from``: the other
    error, which quotes stored text, is its context."""
    settings, class_id = household(tmp_path, sign_in=False, broken=False)

    def class_term(*_: object) -> None:
        try:
            raise ValueError(MARKER)
        except ValueError:
            raise GradeValueUndecodable  # noqa: B904 - the implicit context is the point

    monkeypatch.setattr(ProjectStateStore, "class_term", class_term)
    with served(settings, capfd) as asking:
        for path, _ in pages(class_id).values():
            stopped_quietly(asking.ask(path))


def test_a_press_answered_with_grades_stops_quietly(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Grades' view press refused, its answer the Grades page, which reads the value."""
    settings, _ = household(tmp_path, sign_in=False, broken=True)
    with served(settings, capfd) as asking:
        stopped_quietly(asking.ask("/student/grades/view", form={"view": "not a term"}))


def test_her_week_and_healthy_grade_pages_still_show(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Her week shows over that value, with its own warning and no marker; with every value
    readable, each grade page shows her class."""
    broken, _ = household(tmp_path / "broken", sign_in=False, broken=True)
    with served(broken, capfd) as asking:
        week = asking.ask("/student/due-this-week")
    assert week.status == 200
    assert [one for one in week.records if not one.startswith("uvicorn.access")] == [NO_SCORE]
    assert MARKER not in week.body + week.streams + "".join(week.records)
    healthy, class_id = household(tmp_path / "healthy", sign_in=False, broken=False)
    with served(healthy, capfd) as asking:
        for name, (path, _) in pages(class_id).items():
            seen = asking.ask(path)
            assert (seen.status, seen.content_type) == (200, "text/html; charset=utf-8"), name
            assert "Biology" in seen.body, name
            assert [one for one in seen.records if not one.startswith("uvicorn.access")] == []
            assert f'"GET {path} HTTP/1.1" 200' in seen.streams, name


def test_output_after_the_last_response_is_checked_when_the_server_stops(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A traceback whose cause holds the marker, written to uvicorn's error logger from another
    thread after the last response was checked and before the server stops, fails the block.
    Two events set the order: the record is written when the test says so, and the test goes
    on once it is written."""
    settings, _ = household(tmp_path, sign_in=False, broken=False)
    go, written = threading.Event(), threading.Event()

    def late() -> None:
        assert go.wait(timeout=30)
        try:
            raise ValueError(MARKER)
        except ValueError:
            logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
        written.set()

    def block() -> None:
        with served(settings, capfd) as asking:
            assert asking.ask("/student/grades").status == 200
            go.set()
            assert written.wait(timeout=30)

    writer = threading.Thread(target=late, daemon=True)
    writer.start()
    with pytest.raises(AssertionError, match="after the last response was checked"):
        block()
    writer.join(timeout=30)


def test_the_server_leaves_the_test_process_s_log_handlers_open(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """A file the test process writes from a handler opened in write mode, as pytest's own log
    file is, holds what was logged before a block and what was logged after it."""
    settings, _ = household(tmp_path / "state", sign_in=False, broken=False)
    kept = tmp_path / "kept.log"
    handler = logging.FileHandler(kept, mode="w", encoding="utf-8")
    control = logging.getLogger("tests.kept_handlers")
    control.addHandler(handler)
    control.setLevel(logging.INFO)
    control.propagate = False
    try:
        control.info("before")
        with served(settings, capfd) as asking:
            assert asking.ask("/student/grades").status == 200
        control.info("after")
    finally:
        control.removeHandler(handler)
        handler.close()
    assert kept.read_text(encoding="utf-8").splitlines() == ["before", "after"]
