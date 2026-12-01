# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""A stored grade value Blossom can't decode stops Grades and class details with a plain 500
and one warning that names the error's type, and nothing of the value reaches a log.

Each case runs the application under a real uvicorn server in the test process, on a loopback
port the system chooses, and reads everything it wrote from the server's start until it has
stopped: each response, every log record formatted whole, taken under the collecting handler's
own lock, and the process's two streams, read once after the server thread has stopped. The
stored value is a made-up marker.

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
from typing import NamedTuple, cast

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
SERVER_THREAD = "grade-values-test-server"
"""The name of the thread a block's server runs in."""


class Seen(NamedTuple):
    status: int
    content_type: str | None
    body: str
    records: list[str]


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
        """The records so far, taken under the lock ``handle`` holds while a record is made,
        so each record is in exactly one of the lists this returns."""
        self.acquire()
        try:
            held, self.records = self.records, []
        finally:
            self.release()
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


def stopped_cleanly(block: Block, tail: list[Record]) -> None:
    """What a block wrote, read once its server has stopped. After the last response's records
    were taken, only uvicorn's ordinary records below a warning; in the whole block, no
    traceback, no uvicorn warning or error, and the marker nowhere. The streams are read once
    for the whole server run, so a failure in them names the run, not a response."""
    late = [
        one.text
        for one in tail
        if not one.logger.startswith("uvicorn")
        or one.level >= logging.WARNING
        or TRACEBACK in one.text
        or MARKER in one.text
    ]
    assert late == [], f"after the last response was checked, the server logged {late}"
    texts = [one.text for one in block.records]
    streams = "".join(block.streams)
    assert not [one for one in texts if MARKER in one], "a record of the block holds the marker"
    assert MARKER not in streams, "a stream of the server run holds the marker"
    assert not [one for one in texts if TRACEBACK in one], "a record of the block holds a traceback"
    assert TRACEBACK not in streams, "a stream of the server run holds a traceback"
    assert not [
        one.text
        for one in block.records
        if one.logger.startswith("uvicorn") and one.level >= logging.WARNING
    ], "uvicorn logged a warning or an error"


@contextlib.contextmanager
def served(settings: Settings, capfd: pytest.CaptureFixture[str]) -> Iterator["Asking"]:
    """The application under a real uvicorn server on a free loopback port, with uvicorn's
    default handlers attached for the block; on the way out, stopped, found stopped, uvicorn's
    loggers put back, and everything the block wrote read and checked. pytest empties its
    capture of stdout and stderr with no lock, so the two streams are read once, after the
    server thread has stopped, never while it may write."""
    kept = {
        name: (one.handlers[:], one.level, one.propagate, one.disabled)
        for name, one in ((name, logging.getLogger(name)) for name in UVICORN)
    }
    collected = Collected()
    watched = [logging.getLogger(name) for name in ("", "uvicorn", "uvicorn.access")]
    block = Block()
    server: uvicorn.Server | None = None
    thread: threading.Thread | None = None
    try:
        # Every change to the process's loggers comes after this point, so a step of the
        # setup that fails still has the loggers put back on the way out.
        uvicorn_s_default_logging()
        for one in watched:
            one.addHandler(collected)
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings), host="127.0.0.1", port=0, env_file=None, log_config=None
            )
        )
        starting = threading.Thread(target=server.run, name=SERVER_THREAD, daemon=True)
        starting.start()
        thread = starting
        deadline = time.monotonic() + 30
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "the server did not start"
        port = server.servers[0].sockets[0].getsockname()[1]
        assert port != 8000
        block.add(collected.taken(), "")
        yield Asking(port, collected, block)
    finally:
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=30)
        for one in watched:
            one.removeHandler(collected)
        for name, (handlers, level, propagate, disabled) in kept.items():
            one = logging.getLogger(name)
            one.handlers[:] = handlers
            one.setLevel(level)
            one.propagate, one.disabled = propagate, disabled
    assert thread is not None
    assert not thread.is_alive(), "the server thread did not end"
    with pytest.raises(OSError):  # noqa: PT011 - a refused connection is the point
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    tail = collected.taken()
    out, err = capfd.readouterr()
    block.add(tail, out + err)
    stopped_cleanly(block, tail)


class Asking:
    """Requests to one served application, each with the records the server wrote while
    answering. The streams are read for the whole block once its server has stopped."""

    def __init__(self, port: int, collected: Collected, block: Block) -> None:
        self.port, self.collected, self.block = port, collected, block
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
        records = self.collected.taken()
        self.block.add(records, "")
        return Seen(*seen, [one.text for one in records])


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
    marker in neither the body nor the records. The streams are checked for the whole server
    run once it has stopped."""
    assert (seen.status, seen.content_type, seen.body) == PLAIN
    assert [one for one in seen.records if not one.startswith("uvicorn.access")] == [NOT_SHOWN]
    assert MARKER not in seen.body
    assert not [one for one in seen.records if MARKER in one]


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
    readable, each grade page shows her class, and the run's streams hold each access line."""
    broken, _ = household(tmp_path / "broken", sign_in=False, broken=True)
    with served(broken, capfd) as asking:
        week = asking.ask("/student/due-this-week")
    assert week.status == 200
    assert [one for one in week.records if not one.startswith("uvicorn.access")] == [NO_SCORE]
    assert MARKER not in week.body + "".join(week.records) + "".join(asking.block.streams)
    healthy, class_id = household(tmp_path / "healthy", sign_in=False, broken=False)
    with served(healthy, capfd) as asking:
        for name, (path, _) in pages(class_id).items():
            seen = asking.ask(path)
            assert (seen.status, seen.content_type) == (200, "text/html; charset=utf-8"), name
            assert "Biology" in seen.body, name
            assert [one for one in seen.records if not one.startswith("uvicorn.access")] == []
    streams = "".join(asking.block.streams)
    for name, (path, _) in pages(class_id).items():
        assert f'"GET {path} HTTP/1.1" 200' in streams, name


@pytest.mark.parametrize(
    ("where", "said"),
    [
        ("a record", "after the last response was checked"),
        ("stderr", "a stream of the server run holds the marker"),
    ],
)
def test_output_after_the_last_response_is_checked_when_the_server_stops(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str], where: str, said: str
) -> None:
    """The marker, written from another thread after the last response was checked and before
    the server stops, fails the block: in uvicorn's error logger as the cause of the error a
    traceback reports, the error itself naming nothing stored, or as a line written straight to
    stderr, which only the streams read after the server stops can see. Two events set the
    order: it is written when the test says so, and the test goes on once it is written."""
    settings, _ = household(tmp_path, sign_in=False, broken=False)
    go, written = threading.Event(), threading.Event()

    def late() -> None:
        assert go.wait(timeout=30)
        if where == "stderr":
            sys.stderr.write(f"a late line that names {MARKER}\n")
        else:
            try:
                try:
                    raise ValueError(MARKER)
                except ValueError as cause:
                    msg = "a request failed"
                    raise RuntimeError(msg) from cause
            except RuntimeError:
                logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
        written.set()

    def block() -> None:
        with served(settings, capfd) as asking:
            assert asking.ask("/student/grades").status == 200
            go.set()
            assert written.wait(timeout=30)

    writer = threading.Thread(target=late, daemon=True)
    writer.start()
    with pytest.raises(AssertionError, match=said) as failed:
        block()
    if where == "a record":
        assert "The above exception was the direct cause" in str(failed.value)
        assert f"ValueError: {MARKER}" in str(failed.value)
    writer.join(timeout=30)


def test_no_stream_is_read_while_the_server_runs(
    tmp_path: pathlib.Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """pytest empties its capture of stdout and stderr with no lock, so a line the server
    writes while the test reads can be lost. Through a block with a sign-in, a broken page and
    her week, every read of the two streams comes once the server thread has stopped, and
    there is exactly one."""
    settings, class_id = household(tmp_path, sign_in=True, broken=True)
    reads: list[bool] = []
    read = capfd.readouterr

    def watched() -> tuple[str, str]:
        reads.append(any(one.name == SERVER_THREAD for one in threading.enumerate()))
        return read()

    monkeypatch.setattr(capfd, "readouterr", watched)
    with served(settings, capfd) as asking:
        path, passphrase = pages(class_id)["her Grades"]
        asking.sign_in(passphrase)
        assert asking.ask(path).status == PLAIN[0]
        assert asking.ask("/student/due-this-week").status == 200
    assert reads == [False]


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


def logging_state() -> dict[str, tuple[list[logging.Handler], int, bool, bool]]:
    """The handlers, level, propagation and disabled flag of root and uvicorn's three loggers."""
    return {
        name: (one.handlers[:], one.level, one.propagate, one.disabled)
        for name, one in ((name, logging.getLogger(name)) for name in ("", *UVICORN))
    }


class SetupFailed(Exception):
    """Raised by a step of a block's setup that the test makes fail."""


@pytest.mark.parametrize("step", ["the server's config", "the server's thread"])
def test_a_block_whose_setup_fails_puts_the_loggers_back(
    tmp_path: pathlib.Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    """When building the server's config, or starting its thread, fails, root and uvicorn's
    loggers keep the handlers, levels and propagation they had, so the next test logs where
    it did before."""
    settings, _ = household(tmp_path, sign_in=False, broken=False)

    def fails(*_: object, **__: object) -> None:
        raise SetupFailed(step)

    if step == "the server's config":
        monkeypatch.setattr(uvicorn, "Config", fails)
    else:
        monkeypatch.setattr(threading.Thread, "start", fails)
    before = logging_state()
    with pytest.raises(SetupFailed), served(settings, capfd):
        pass
    monkeypatch.undo()
    assert logging_state() == before


class WatchedLock:
    """A handler's own lock, passed every call, that sets ``asked`` when a thread other than
    ``owner`` asks for it."""

    def __init__(self, inner: threading.Lock, asked: threading.Event) -> None:
        self.inner, self.asked = inner, asked
        self.owner: threading.Thread | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self.owner is not None and threading.current_thread() is not self.owner:
            self.asked.set()
        return self.inner.acquire(blocking, timeout)

    def release(self) -> None:
        self.inner.release()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()


class PausedFormatter(logging.Formatter):
    """The collector's format, which says it has begun and waits for ``go`` before it ends."""

    def __init__(self, begun: threading.Event, go: threading.Event) -> None:
        super().__init__("%(name)s %(levelname)s %(message)s")
        self.begun, self.go = begun, go

    def format(self, record: logging.LogRecord) -> str:
        self.begun.set()
        assert self.go.wait(timeout=30)
        return super().format(record)


def test_a_record_formatted_while_the_collector_is_drained_is_kept_exactly_once() -> None:
    """One thread logs a record that names the marker, and its formatting pauses while the
    handler holds its lock. Another thread drains the collector meanwhile and copies what it
    took at once. Formatting goes on once the second thread has asked for the lock or has
    finished its drain, whichever comes first; then both threads end and the collector is
    drained once more. The record is in exactly one of the two drains."""
    collected = Collected()
    begun, go, progressed = threading.Event(), threading.Event(), threading.Event()
    collected.setFormatter(PausedFormatter(begun, go))
    assert collected.lock is not None
    lock = WatchedLock(collected.lock, progressed)
    collected.lock = cast("threading.Lock", lock)
    logger = logging.getLogger("tests.collected_while_drained")
    logger.addHandler(collected)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    drained: list[Record] = []

    def writes() -> None:
        logger.warning("a record that names %s", MARKER)

    def drains() -> None:
        drained.extend(collected.taken())
        progressed.set()

    writer, drainer = threading.Thread(target=writes), threading.Thread(target=drains)
    lock.owner = writer
    try:
        writer.start()
        assert begun.wait(timeout=30)
        drainer.start()
        assert progressed.wait(timeout=30)
        go.set()
        writer.join(timeout=30)
        drainer.join(timeout=30)
        assert not writer.is_alive()
        assert not drainer.is_alive()
        drained.extend(collected.taken())
    finally:
        go.set()
        logger.removeHandler(collected)
    assert [one.text for one in drained if MARKER in one.text] == [
        f"tests.collected_while_drained WARNING a record that names {MARKER}"
    ]
