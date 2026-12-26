# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what a start with the check-in on says about its recovery, and what a refused
start leaves behind.

Through the real application start, on temporary folders: the one recovery line of each
start, whole, in its own family and never among the evening's outcome lines; a
suspension, its replay at a later start with the receipt's own day, and a first start
that has none on record; a refusal's line, its one sentence about what is established,
and the files that are actually there afterward, for a mark that is not a plain file
found before and under the claim, for a mark beside a database that is missing, empty
or without any table, and for a counter that cannot carry a signaled restore; that no
line and no refusal holds a path, a folder or an error's own words; and that a start
with the check-in off, or under its trial, examines no mark and says nothing.
"""

import base64
import contextlib
import logging
import os
import pathlib
import re
import secrets
import shutil
import sqlite3
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, time
from typing import Final
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from blossom import dependencies
from blossom.app import create_app
from blossom.settings import Settings
from blossom.stores import check_in as check_in_store
from blossom.stores.check_in import FULL, CheckInStore, UnsafeCheckInStart, device_id_of
from blossom.stores.household_claim import claim_household
from blossom.stores.import_drafts import ImportDraftsStore
from blossom.stores.paths import TEST_COPY_MARKER, CheckInMarkRefusal, write_mark_durably
from tests.support import FIXTURE_TIMEZONE, HERS, THEIRS, SetClock, state_of

SECURE: Final = "https://testserver"
MONDAY: Final = date(2026, 12, 14)
TUESDAY: Final = date(2026, 12, 15)
THURSDAY: Final = date(2026, 12, 17)
MONDAY_AFTER: Final = date(2026, 12, 21)
DATABASE: Final = "blossom.sqlite3"
MARK: Final = "check-in.mark"
EVENT: Final = "0123456789abcdef0123456789abcdef"
"""The event identifier the signal here carries."""
SIGNAL: Final = b"restored " + EVENT.encode() + b"\n"
LABEL: Final = (
    "(?:PermissionError|FileNotFoundError|FileExistsError|IsADirectoryError|"
    "NotADirectoryError|OSError|OperationalError|DatabaseError|CounterExhausted|Error)"
)
WORD: Final = (
    "(?:mark-unsafe|mark-unreadable|database-missing|counter-unreadable|counter-exhausted|"
    "name-reserved|restore-waiting-on-counter)"
)
DATE: Final = "[0-9]{4}-[0-9]{2}-[0-9]{2}"
FAMILY: Final = re.compile(
    rf"check-in recovery(?: {DATE}: (?:suspended|on record) [0-9a-f]{{32}}"
    rf"|: none on record|(?: {DATE})?: (?:not completed|outcome unknown): {LABEL}"
    rf"|(?: {DATE})?: start refused: {WORD}"
    rf"|: (?:mark not repaired|suspension not flushed): {LABEL})"
)
"""Every whole line of the recovery family."""
NOTHING_CREATED: Final = "Blossom did not start. No file was created or opened for the check-in."
ONLY_LOCKS: Final = (
    "Blossom did not start. This start created or changed no file other than lock files; "
    "lock files that already existed were left in place."
)
NO_DATABASE: Final = (
    "No check-in recovery was started. This start created and removed no database file. "
    "The mark file is as it was."
)
BLANK_REMOVED: Final = (
    "No check-in recovery was started. The database file held no tables when this start "
    "began, so this start removed it. The mark file is as it was."
)
BLANK_NOT_REMOVED: Final = (
    "No check-in recovery was started. The database file held no tables when this start "
    "began and could not be removed. The mark file is as it was."
)
NOT_STARTED: Final = (
    "No check-in recovery was started. The check-in tables and the mark file are as they were."
)
"""The one sentence each refusal here carries."""
BOTH_OFF: Final = "switch both BLOSSOM_CHECK_IN and BLOSSOM_CHECK_IN_TRIAL off"
OFF: Final = {"BLOSSOM_CHECK_IN": "", "BLOSSOM_CHECK_IN_ADDRESS": "", "BLOSSOM_CHECK_IN_LAUNCH": ""}
"""What a household's settings gain to switch the check-in off, its trial being off."""


def household(folder: pathlib.Path, day: date = MONDAY, **more: str) -> Settings:
    """Settings read the way a household's server reads them, the check-in on, started
    to check a deployment in private so that no schedule runs, its three files under
    ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    return Settings.from_environment(
        {
            "BLOSSOM_TIMEZONE": FIXTURE_TIMEZONE,
            "BLOSSOM_TODAY": day.isoformat(),
            "BLOSSOM_DATABASE_PATH": str(folder / DATABASE),
            "BLOSSOM_CHECKPOINT_PATH": str(folder / "checkpoints.sqlite3"),
            "BLOSSOM_TRACE_PATH": str(folder / "traces.sqlite3"),
            "BLOSSOM_STUDENT_PASSPHRASE": HERS,
            "BLOSSOM_PARENT_PASSPHRASE": THEIRS,
            "BLOSSOM_CHECK_IN": "yes",
            "BLOSSOM_CHECK_IN_ADDRESS": SECURE,
            "BLOSSOM_CHECK_IN_LAUNCH": "private-check",
            **more,
        }
    )


@contextmanager
def started(folder: pathlib.Path, day: date = MONDAY, **more: str) -> Iterator[TestClient]:
    """One start of the household's server on ``day``, at nine in the morning."""
    at = SetClock(day, datetime.combine(day, time(9), tzinfo=ZoneInfo(FIXTURE_TIMEZONE)))
    with TestClient(
        create_app(household(folder, day, **more), real_clock=at), base_url=SECURE
    ) as client:
        yield client


def said(caplog: pytest.LogCaptureFixture, folder: pathlib.Path) -> list[str]:
    """The recovery lines logged so far and forgotten here: each one whole, of its family
    and at WARNING. No log line of any logger holds the folder, and none is one of the
    evening's lines saying ``restored``."""
    found = []
    for record in caplog.records:
        line = record.getMessage()
        assert str(folder) not in line
        assert "restored" not in line
        if line.startswith("check-in recovery"):
            assert record.levelno == logging.WARNING
            assert FAMILY.fullmatch(line), line
            found.append(line)
    caplog.clear()
    return found


def refused(folder: pathlib.Path, kind: type[Exception], day: date = MONDAY, **more: str) -> str:
    """A start that is refused with ``kind``: its whole message, which names no folder
    and says how to serve homework meanwhile."""
    with pytest.raises(kind) as refusal, started(folder, day, **more):
        raise AssertionError
    message = str(refusal.value)
    assert str(folder) not in message
    assert BOTH_OFF in message
    assert refusal.value.__cause__ is None
    assert refusal.value.__context__ is None or refusal.value.__suppress_context__
    return message


def listing(folder: pathlib.Path) -> list[str]:
    """The folder's entries, by name."""
    return sorted(os.listdir(folder))


def test_a_first_start_and_each_start_after_it_say_that_none_is_on_record(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """One line a start, no day held, the mark at 0 and then as the counter moves."""
    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(MONDAY).reminded_at is None
        assert (tmp_path / MARK).read_bytes() == b"0\n"
    assert said(caplog, tmp_path) == ["check-in recovery: none on record"]
    with started(tmp_path):
        pass
    assert said(caplog, tmp_path) == ["check-in recovery: none on record"]


@pytest.mark.parametrize("launch", ["private-check", "another-word"])
def test_a_signaled_restore_is_suspended_once_and_replayed_with_its_own_day(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    launch: str,
) -> None:
    """The start that commits the suspension says ``suspended`` with the signal's
    identifier and the day it held, under a start made to check a deployment in private
    and under one whose launch word is not a known one. Each start three days later,
    though a device was enrolled in between and the counter moved, suspends nothing,
    holds no day, says ``on record`` with the receipt's day, not its own, and changes no
    row and no byte of the mark. So does a start a week later on a copy of that database
    put back beside its equal mark, and the receipt is read once in that start, by its
    report."""
    with started(tmp_path):
        pass
    (tmp_path / MARK).write_bytes(SIGNAL)
    caplog.clear()

    with started(tmp_path, MONDAY, BLOSSOM_CHECK_IN_LAUNCH=launch) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(MONDAY).reminded_at is not None
        assert (tmp_path / MARK).read_bytes() == b"1\n"
        enrolls(client, DATABASE)
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: suspended {EVENT}"]
    assert (tmp_path / MARK).read_bytes() == b"2\n"

    kept: list[list[str]] = []
    for _ in range(3):
        with started(tmp_path, THURSDAY) as client:
            store = state_of(client).check_in
            assert store is not None
            assert store.day(THURSDAY).reminded_at is None
            assert store.counter() == 2
            assert keeps_its_device(client, DATABASE)
        assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: on record {EVENT}"]
        assert (tmp_path / MARK).read_bytes() == b"2\n"
        kept.append(rows(tmp_path))
    assert kept[0] == kept[1] == kept[2]

    # A copy of that database put back by hand a week after the suspension, beside the
    # equal mark: nothing is suspended, and the receipt it carries is said with its own
    # day. The start's one report is the only reading of the receipt.
    read: list[CheckInStore] = []
    reading = CheckInStore.recovery_on_record

    def noted(store: CheckInStore) -> check_in_store.RecoveryReceipt | None:
        read.append(store)
        return reading(store)

    monkeypatch.setattr(CheckInStore, "recovery_on_record", noted)
    copied = (tmp_path / DATABASE).read_bytes()
    (tmp_path / DATABASE).write_bytes(copied)
    with started(tmp_path, MONDAY_AFTER) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(MONDAY_AFTER).reminded_at is None
        assert store.counter() == 2
        assert keeps_its_device(client, DATABASE)
        enrolls(client, DATABASE)
        assert read == [store]
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: on record {EVENT}"]
    assert (tmp_path / MARK).read_bytes() == b"3\n"


@pytest.mark.parametrize(
    "mark",
    [None, b"restored\n", b"restored 0123456789ABCDEF0123456789abcdef\n"],
    ids=["removed", "a signal with no identifier", "a signal whose identifier is not in form"],
)
def test_a_removed_mark_is_suspended_with_an_identifier_the_start_draws(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, mark: bytes | None
) -> None:
    """The drawn identifier is 32 lowercase hexadecimal digits, the same in the line, the
    receipt and the replay, and the enrollment version is a drawn base. A signal that
    carries no identifier, and one whose identifier is not in form, are suspended the
    same way."""
    with started(tmp_path):
        pass
    if mark is None:
        (tmp_path / MARK).unlink()
    else:
        (tmp_path / MARK).write_bytes(mark)
    caplog.clear()

    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        on_record = store.recovery_on_record()
        version = store.enrollment()
    assert on_record is not None
    assert on_record.day == MONDAY
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: suspended {on_record.event}"]
    assert version is not None
    assert 2**32 <= version < 2**52
    with started(tmp_path, THURSDAY):
        pass
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: on record {on_record.event}"]


def test_a_mark_behind_that_cannot_be_written_adds_one_line_and_the_start_goes_on(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        store.enroll(
            "https://web.push.apple.com/MadeUpRecoveryLine",
            "key",
            "auth",
            store_time(),
            replace=False,
        )
    (tmp_path / MARK).write_bytes(b"0\n")
    caplog.clear()

    def unwritable(path: pathlib.Path, value: int, *, fault: object = None) -> None:
        raise PermissionError(13, "made-up words")

    monkeypatch.setattr(check_in_store, "write_mark_durably", unwritable)
    with started(tmp_path) as client:
        assert state_of(client).check_in is not None
    assert said(caplog, tmp_path) == [
        "check-in recovery: none on record",
        "check-in recovery: mark not repaired: PermissionError",
    ]
    assert (tmp_path / MARK).read_bytes() == b"0\n"


def test_a_suspension_that_cannot_be_flushed_adds_one_line_and_homework_is_served(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    with started(tmp_path):
        pass
    (tmp_path / MARK).write_bytes(SIGNAL)
    caplog.clear()

    def unflushed(folder: pathlib.Path) -> None:
        raise OSError(5, "made-up words")

    monkeypatch.setattr(check_in_store, "sync_folder", unflushed)
    with started(tmp_path) as client:
        assert client.get("/sign-in").status_code == 200
    assert said(caplog, tmp_path) == [
        f"check-in recovery 2026-12-14: suspended {EVENT}",
        "check-in recovery: suspension not flushed: OSError",
    ]


class ALogThatCannotBeWritten(logging.Handler):
    """A handler whose own error reaches whoever logs, as a log file that cannot be opened
    does on some versions of Python."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage().startswith("check-in recovery"):
            raise FileNotFoundError(2, "made-up words")


def test_a_recovery_line_that_cannot_be_logged_stops_no_start(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start that commits a suspension and the one after it both serve, though neither
    can write its line. The suspension is kept once, and is on record when the log works
    again."""
    with started(tmp_path):
        pass
    (tmp_path / MARK).write_bytes(SIGNAL)
    caplog.clear()

    with monkeypatch.context() as patch:
        patch.setattr(dependencies.logger, "handlers", [ALogThatCannotBeWritten()])
        for _ in range(2):
            with started(tmp_path) as client:
                assert client.get("/sign-in").status_code == 200
                assert (tmp_path / MARK).read_bytes() == b"1\n"
    assert said(caplog, tmp_path) == []

    with started(tmp_path, THURSDAY):
        pass
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: on record {EVENT}"]


def store_time() -> datetime:
    """A time for a made-up enrollment."""
    return datetime.combine(MONDAY, time(9), tzinfo=ZoneInfo(FIXTURE_TIMEZONE))


@pytest.mark.parametrize("planted", ["a link", "a folder"])
def test_a_mark_that_is_not_a_plain_file_refuses_before_anything_is_created(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, planted: str
) -> None:
    """Found by the check before the claim: no lock, database, saved-state, trace or
    secret file is made, and a link's target keeps its bytes."""
    home = tmp_path / "home"
    home.mkdir()
    other = tmp_path / "other"
    other.write_bytes(b"7\n")
    if planted == "a link":
        (home / MARK).symlink_to(other)
    else:
        (home / MARK).mkdir()

    message = refused(home, CheckInMarkRefusal)

    assert NOTHING_CREATED in message
    assert said(caplog, home) == ["check-in recovery: start refused: mark-unsafe"]
    assert listing(home) == [MARK]
    assert other.read_bytes() == b"7\n"


def test_a_link_planted_at_the_mark_before_the_claim_refuses_with_only_lock_files(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same check runs again under the claim: the lock files exist and no database,
    saved-state, trace, secret or mark file was created or changed."""
    home = tmp_path / "home"
    home.mkdir()
    other = tmp_path / "other"
    other.write_bytes(b"7\n")
    real_claim = claim_household

    def planting(database: pathlib.Path, checkpoint: pathlib.Path) -> object:
        (home / MARK).symlink_to(other)
        return real_claim(database, checkpoint)

    monkeypatch.setattr(dependencies, "claim_household", planting)

    message = refused(home, CheckInMarkRefusal)

    assert ONLY_LOCKS in message
    assert said(caplog, home) == ["check-in recovery: start refused: mark-unsafe"]
    assert [name for name in listing(home) if not name.endswith(".lock")] == [MARK]
    assert other.read_bytes() == b"7\n"


@pytest.mark.parametrize("database", ["absent", "empty"])
@pytest.mark.parametrize("mark", [SIGNAL, b"restored\n", b"4\n", b"not a mark"])
def test_a_mark_beside_no_database_refuses_before_any_store_can_make_the_file(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, database: str, mark: bytes
) -> None:
    """A restore that did not finish, or a mark left where a database is missing: the
    line has no date, the mark keeps its bytes, an absent file stays absent and an empty
    one empty, and nothing but lock files is made."""
    (tmp_path / MARK).write_bytes(mark)
    if database == "empty":
        (tmp_path / DATABASE).write_bytes(b"")

    message = refused(tmp_path, UnsafeCheckInStart)

    assert NO_DATABASE in message
    assert said(caplog, tmp_path) == ["check-in recovery: start refused: database-missing"]
    assert (tmp_path / MARK).read_bytes() == mark
    kept = [name for name in listing(tmp_path) if not name.endswith(".lock")]
    assert kept == ([DATABASE, MARK] if database == "empty" else [MARK])
    assert database == "absent" or (tmp_path / DATABASE).read_bytes() == b""


def test_a_mark_beside_a_database_file_with_no_table_at_all_refuses_and_removes_it(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A file that has length and holds no table is not a homework database with no
    check-in table: beside a signal it is refused, undated, and removed as a file that
    was blank when the start began."""
    raw = sqlite3.connect(tmp_path / DATABASE)
    raw.execute("CREATE TABLE made_up (one)")
    raw.execute("DROP TABLE made_up")
    raw.commit()
    raw.close()
    assert (tmp_path / DATABASE).stat().st_size > 0
    (tmp_path / MARK).write_bytes(SIGNAL)

    message = refused(tmp_path, UnsafeCheckInStart)

    assert BLANK_REMOVED in message
    assert said(caplog, tmp_path) == ["check-in recovery: start refused: database-missing"]
    assert (tmp_path / MARK).read_bytes() == SIGNAL
    assert not (tmp_path / DATABASE).exists()


def test_a_file_with_no_table_that_cannot_be_removed_is_said_to_be_still_there(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same refusal where the removal fails: the sentence says so, the file is still
    there, and the error's own words and the folder reach neither the message nor a line."""
    raw = sqlite3.connect(tmp_path / DATABASE)
    raw.execute("CREATE TABLE made_up (one)")
    raw.execute("DROP TABLE made_up")
    raw.commit()
    raw.close()
    (tmp_path / MARK).write_bytes(SIGNAL)
    a_database_file_that_cannot_be_removed(monkeypatch)

    message = refused(tmp_path, UnsafeCheckInStart)

    assert BLANK_NOT_REMOVED in message
    assert "this start removed it" not in message
    assert MARKER not in message
    assert said(caplog, tmp_path) == ["check-in recovery: start refused: database-missing"]
    assert (tmp_path / MARK).read_bytes() == SIGNAL
    assert (tmp_path / DATABASE).exists()


def test_a_first_start_beside_its_own_mark_at_zero_is_not_refused(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The mark of a first start that did not commit: the start goes on and holds no day."""
    (tmp_path / MARK).write_bytes(b"0\n")
    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(MONDAY).reminded_at is None
    assert said(caplog, tmp_path) == ["check-in recovery: none on record"]


WAITING: Final = "restore-waiting-on-counter"


@pytest.mark.parametrize(
    ("stored", "mark", "word"),
    [
        (FULL, SIGNAL, WAITING),
        (FULL + 2**32, SIGNAL, WAITING),
        ("made up", SIGNAL, WAITING),
        (-1, SIGNAL, WAITING),
        (FULL, b"restored\n", WAITING),
        ("made up", b"0\n", "counter-unreadable"),
        (FULL + 2**32, None, "counter-exhausted"),
    ],
)
def test_a_signaled_restore_beside_a_full_counter_is_refused_with_its_day_and_nothing_written(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    stored: object,
    mark: bytes | None,
    word: str,
) -> None:
    """A counter with no room to grow, the last one, and one the store cannot have
    written, beside a signal with or without an identifier: the line carries the day
    sampled in the transaction that read the database; the signal and every row stay,
    nothing is served, and a start the next day is refused the same way, with its own
    day. Between the two, with both switches off, the same folder is served with no
    check-in, and the signal and every row are still as they were. A counter the store
    cannot have written beside a mark that is no signal, and the last counter with its
    mark gone, are refused the same way under their own words."""
    with started(tmp_path):
        pass
    raw = sqlite3.connect(tmp_path / DATABASE)
    raw.execute("UPDATE check_in_restore SET counter=?", (stored,))
    raw.commit()
    raw.close()
    if mark is None:
        (tmp_path / MARK).unlink()
    else:
        (tmp_path / MARK).write_bytes(mark)
    before = rows(tmp_path)
    caplog.clear()

    for day in (MONDAY, TUESDAY):
        assert NOT_STARTED in refused(tmp_path, UnsafeCheckInStart, day)
        assert said(caplog, tmp_path) == [
            f"check-in recovery {day.isoformat()}: start refused: {word}"
        ]
        assert (tmp_path / MARK).exists() is (mark is not None)
        assert mark is None or (tmp_path / MARK).read_bytes() == mark
        assert rows(tmp_path) == before
        with TestClient(create_app(household(tmp_path, day, **OFF)), base_url=SECURE) as client:
            assert state_of(client).check_in is None
        assert said(caplog, tmp_path) == []
        assert mark is None or (tmp_path / MARK).read_bytes() == mark
        assert rows(tmp_path) == before


MARKER: Final = "made-up-marker"
"""Words put in the folder's name and in each injected error, which nothing may repeat."""
NOT_COMMITTED: Final = "The check-in recovery did not commit. The mark file is as it was."
MARK_MOVED: Final = (
    "The check-in recovery did not commit. The mark file may already hold its new value. "
    "The next start reads both and continues from what it finds."
)


def a_draw_that_fails(patch: pytest.MonkeyPatch, mark: pathlib.Path) -> None:
    """The enrollment base cannot be drawn."""

    def raising() -> int:
        raise RuntimeError(MARKER)

    patch.setattr(dependencies, "enrollment_base", raising)


def a_folder_sync_that_fails(patch: pytest.MonkeyPatch, mark: pathlib.Path) -> None:
    """The mark write fails after its rename."""

    def failing(path: pathlib.Path, value: int, *, fault: Callable[[str], None]) -> None:
        def at(step: str) -> None:
            fault(step)
            if step == "sync-folder":
                raise PermissionError(13, MARKER)

        write_mark_durably(path, value, fault=at)

    patch.setattr(check_in_store, "write_mark_durably", failing)


def a_mark_that_may_not_be_read(patch: pytest.MonkeyPatch, mark: pathlib.Path) -> None:
    """The mark is a plain file that this process may not open."""
    mark.chmod(0)


FAILING_STARTS: Final[
    dict[str, tuple[Callable[[pytest.MonkeyPatch, pathlib.Path], None], str, str, bytes, int]]
] = {
    "a draw fails": (
        a_draw_that_fails,
        "check-in recovery 2026-12-14: not completed: Error",
        NOT_COMMITTED,
        SIGNAL,
        1,
    ),
    "the mark write fails after its rename": (
        a_folder_sync_that_fails,
        "check-in recovery 2026-12-14: not completed: PermissionError",
        MARK_MOVED,
        b"1\n",
        2,
    ),
    "the mark may not be read": (
        a_mark_that_may_not_be_read,
        "check-in recovery: start refused: mark-unreadable",
        NOT_STARTED,
        SIGNAL,
        1,
    ),
}
"""A signaled restore whose start fails at one point: the fault, the one line, the one
sentence, the mark's bytes afterward, and the counter once the next start has suspended."""


@pytest.mark.parametrize(
    ("case", "retried"),
    [
        *((case, MONDAY) for case in FAILING_STARTS),
        ("a draw fails", TUESDAY),
        ("the mark write fails after its rename", TUESDAY),
    ],
    ids=lambda value: value if isinstance(value, str) else value.strftime("%A"),
)
def test_a_start_that_fails_says_one_sentence_for_its_point_and_repeats_no_words_of_the_error(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, case: str, retried: date
) -> None:
    """Through the real start: the line and the sentence for the point reached, "did not
    commit" only where the rollback is established, the variable named and no folder, no
    cause, and nothing of the error's own words in the message, the rendered traceback
    or any log line. The next start, with nothing failing, suspends once, the same day or
    the next: the day held and the line's date are that start's own, the day of the start
    that failed is not held, and the identifier is the signal's where the signal was
    still there and one the start draws where the mark had moved."""
    fault, line, sentence, left, counter = FAILING_STARTS[case]
    home = tmp_path / MARKER
    with started(home):
        pass
    (home / MARK).write_bytes(SIGNAL)
    caplog.clear()

    with pytest.MonkeyPatch.context() as patch:
        fault(patch, home / MARK)
        try:
            with pytest.raises(UnsafeCheckInStart) as refusal, started(home):
                raise AssertionError
            # With both switches off the same folder is served, the fault still there.
            with TestClient(create_app(household(home, MONDAY, **OFF)), base_url=SECURE) as client:
                assert state_of(client).check_in is None
        finally:
            (home / MARK).chmod(0o600)

    message = str(refusal.value)
    rendered = "".join(traceback.format_exception(refusal.value))
    assert sentence in message
    assert ("did not commit" in message) is (sentence in (NOT_COMMITTED, MARK_MOVED))
    assert "the database was not changed" not in message
    assert "BLOSSOM_DATABASE_PATH" in message
    assert BOTH_OFF in message
    assert MARKER not in message
    assert MARKER not in rendered
    assert refusal.value.__cause__ is None
    assert refusal.value.__context__ is None or refusal.value.__suppress_context__
    assert all(MARKER not in record.getMessage() for record in caplog.records)
    assert said(caplog, home) == [line]
    assert (home / MARK).read_bytes() == left

    with started(home, retried) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.counter() == counter
        assert store.day(retried).reminded_at is not None
        assert retried == MONDAY or store.day(MONDAY).reminded_at is None
        on_record = store.recovery_on_record()
    assert on_record is not None
    assert on_record.day == retried
    assert (on_record.event == EVENT) is (left == SIGNAL)
    assert said(caplog, home) == [
        f"check-in recovery {retried.isoformat()}: suspended {on_record.event}"
    ]


def raising(error: Exception) -> Callable[..., object]:
    """A stand-in for a step of the start, which raises ``error`` whatever it is given."""

    def step(*given: object, **named: object) -> object:
        raise error

    return step


def the_sweep_fails(patch: pytest.MonkeyPatch) -> None:
    """The check-in's sweep, the first step after the recovery line, fails."""
    patch.setattr(CheckInStore, "sweep", raising(sqlite3.OperationalError(MARKER)))


def the_signing_key_fails(patch: pytest.MonkeyPatch) -> None:
    """The signing key cannot be read or made."""
    patch.setattr(CheckInStore, "signing_key", raising(sqlite3.OperationalError(MARKER)))


def the_transport_choice_fails(patch: pytest.MonkeyPatch) -> None:
    """The choice of the transport fails."""
    patch.setattr(dependencies, "reminders_reach_apple", raising(RuntimeError(MARKER)))


def a_database_file_that_cannot_be_removed(patch: pytest.MonkeyPatch) -> None:
    """The removal of the database file fails with an error that names its path, as the
    system's own does."""
    real_unlink = pathlib.Path.unlink

    def unlink(path: pathlib.Path, missing_ok: bool = False) -> None:
        if path.name == DATABASE:
            raise PermissionError(13, MARKER, str(path))
        real_unlink(path, missing_ok=missing_ok)

    patch.setattr(pathlib.Path, "unlink", unlink)


def the_removal_fails(patch: pytest.MonkeyPatch) -> None:
    """The check-in's sweep fails, and so does the removal of the database file."""
    the_sweep_fails(patch)
    a_database_file_that_cannot_be_removed(patch)


@pytest.mark.parametrize(
    ("fault", "label", "sentence"),
    [
        (a_draw_that_fails, "Error", NOT_COMMITTED),
        (a_folder_sync_that_fails, "PermissionError", MARK_MOVED),
    ],
    ids=["a draw fails", "the mark write fails after its rename"],
)
def test_a_first_start_refused_with_a_file_it_cannot_remove_still_says_its_refusal(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    fault: Callable[[pytest.MonkeyPatch, pathlib.Path], None],
    label: str,
    sentence: str,
) -> None:
    """A first initialization fails and then so does the removal of the file this start
    made: what is raised is the refusal, with its own sentence, and neither its message,
    its rendered traceback nor any log line holds the folder or a word of either error.
    The file is still there, and the next start goes on from it and holds no day."""
    home = tmp_path / MARKER
    with pytest.MonkeyPatch.context() as patch:
        fault(patch, home / MARK)
        a_database_file_that_cannot_be_removed(patch)
        with pytest.raises(UnsafeCheckInStart) as refusal, started(home):
            raise AssertionError

    message = str(refusal.value)
    assert sentence in message
    assert BOTH_OFF in message
    assert MARKER not in message
    assert MARKER not in "".join(traceback.format_exception(refusal.value))
    assert refusal.value.__cause__ is None
    assert refusal.value.__suppress_context__
    assert MARKER not in caplog.text
    assert said(caplog, home) == [f"check-in recovery 2026-12-14: not completed: {label}"]
    assert (home / DATABASE).exists()
    with started(home, TUESDAY) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(MONDAY).reminded_at is None
        assert store.day(TUESDAY).reminded_at is None
    assert said(caplog, home) == ["check-in recovery: none on record"]


@pytest.mark.parametrize("switches", [{}, OFF], ids=["the check-in on", "both switches off"])
def test_any_other_failure_with_a_file_it_cannot_remove_raises_the_removals_error(
    tmp_path: pathlib.Path, switches: dict[str, str]
) -> None:
    """A first start that fails for a reason that is no refusal of the check-in's, with
    the check-in on and off: the removal's own error is raised, from the failure before
    it, and the file is still there."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ImportDraftsStore, "sweep", raising(sqlite3.OperationalError(MARKER)))
        a_database_file_that_cannot_be_removed(patch)
        with pytest.raises(PermissionError) as raised, started(tmp_path, MONDAY, **switches):
            raise AssertionError
    assert raised.value.filename == str(tmp_path / DATABASE)
    assert isinstance(raised.value.__context__, sqlite3.OperationalError)
    assert not raised.value.__suppress_context__
    assert (tmp_path / DATABASE).exists()


AT_THE_STOP: Final = " at the stop"
"""What is added to a folder's name for the copy of its files taken where a process stops."""


def the_process_stops_before_its_line(patch: pytest.MonkeyPatch) -> None:
    """The process stops once its recovery has committed and before it says its line.
    Every file of the folder is copied at that instant, lock files and all, and no
    cleanup runs on the copy: it is what the next start finds."""

    def stop(check_in: CheckInStore, started: object) -> None:
        listed = check_in._connection.execute("PRAGMA database_list").fetchone()
        folder = pathlib.Path(listed[2]).parent
        shutil.copytree(folder, folder.with_name(folder.name + AT_THE_STOP))
        raise RuntimeError(MARKER)

    patch.setattr(dependencies, "report_recovery", stop)


def as_the_stop_left_it(folder: pathlib.Path) -> None:
    """Put the copy taken where the process stopped in the folder's place."""
    shutil.rmtree(folder)
    folder.with_name(folder.name + AT_THE_STOP).rename(folder)


def nothing_there(folder: pathlib.Path) -> None:
    """No file at all: the database is blank when the start begins."""


def homework_only(folder: pathlib.Path) -> None:
    """A homework database that a start with both switches off made: no check-in table,
    no mark."""
    off = {"BLOSSOM_CHECK_IN": "", "BLOSSOM_CHECK_IN_ADDRESS": "", "BLOSSOM_CHECK_IN_LAUNCH": ""}
    with TestClient(create_app(household(folder, MONDAY, **off)), base_url=SECURE):
        pass


def tables_never_settled(folder: pathlib.Path) -> None:
    """Check-in tables with a device, written by a store no checked start opened, and no
    mark."""
    homework_only(folder)
    store = CheckInStore.open(folder / DATABASE, SetClock(MONDAY, store_time()))
    store.enroll(
        "https://web.push.apple.com/MadeUpRecoveryLine", "key", "auth", store_time(), replace=False
    )
    store.close()


def settled_with_a_device(folder: pathlib.Path) -> None:
    """A settled database with a device, counter 1, beside its mark at 1."""
    with started(folder) as client:
        store = state_of(client).check_in
        assert store is not None
        store.enroll(
            "https://web.push.apple.com/MadeUpRecoveryLine",
            "key",
            "auth",
            store_time(),
            replace=False,
        )


def a_mark_behind(folder: pathlib.Path) -> None:
    """The same database beside a mark one event behind it."""
    settled_with_a_device(folder)
    (folder / MARK).write_bytes(b"0\n")


FAILED_AFTER: Final[
    dict[
        str,
        tuple[
            Callable[[pathlib.Path], None], Callable[[pytest.MonkeyPatch], None], str, bytes, bool
        ],
    ]
] = {
    "a blank file, the sweep": (nothing_there, the_sweep_fails, "none on record", b"0\n", False),
    "a blank file that cannot be removed": (
        nothing_there,
        the_removal_fails,
        "none on record",
        b"0\n",
        True,
    ),
    "homework with no check-in table, the sweep": (
        homework_only,
        the_sweep_fails,
        "none on record",
        b"0\n",
        True,
    ),
    "tables never settled, the sweep": (
        tables_never_settled,
        the_sweep_fails,
        "suspended",
        b"2\n",
        True,
    ),
    "tables never settled, the signing key": (
        tables_never_settled,
        the_signing_key_fails,
        "suspended",
        b"2\n",
        True,
    ),
    "tables never settled, the transport choice": (
        tables_never_settled,
        the_transport_choice_fails,
        "suspended",
        b"2\n",
        True,
    ),
    "a mark behind its database, the sweep": (
        a_mark_behind,
        the_sweep_fails,
        "none on record",
        b"1\n",
        True,
    ),
    "nothing since, the sweep": (
        settled_with_a_device,
        the_sweep_fails,
        "none on record",
        b"1\n",
        True,
    ),
    "a blank file, the process stops": (
        nothing_there,
        the_process_stops_before_its_line,
        "none on record",
        b"0\n",
        True,
    ),
    "homework with no check-in table, the process stops": (
        homework_only,
        the_process_stops_before_its_line,
        "none on record",
        b"0\n",
        True,
    ),
    "tables never settled, the process stops": (
        tables_never_settled,
        the_process_stops_before_its_line,
        "suspended",
        b"2\n",
        True,
    ),
}
"""A start that fails after its recovery transition ended: the files it begins with, the
step that fails, what its one recovery line says, the mark's bytes afterward, and whether
the database file is still there. A process that stops is a case apart from a failure the
start catches: it says no line, no cleanup runs, and a file that was blank stays, with its
first initialization committed."""


def homework(folder: pathlib.Path) -> list[str]:
    """Every row of the folder's database outside the check-in's tables, as statements;
    none where there is no file."""
    if not (folder / DATABASE).exists():
        return []
    return [line for line in rows(folder) if "check_in_" not in line]


@pytest.mark.parametrize("case", list(FAILED_AFTER))
def test_a_start_that_fails_after_its_recovery_leaves_what_the_next_start_goes_on_from(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    """The recovery of a start that fails afterward stands as the files hold it. A file
    that was blank is removed with its first initialization, and its mark at 0 is taken
    up by the next start; where it cannot be removed, or the database was there before,
    the initialization or the suspension stays committed and the next start, three days
    later, changes nothing, holds no day of its own and says what is on record, a
    suspension with the day and identifier the failed start said. A mark behind its
    database is written by the failed start, a mark equal to it is not written at all,
    and no row outside the check-in's tables changes."""
    prepare, fault, first, mark, kept = FAILED_AFTER[case]
    prepare(tmp_path)
    before = rows(tmp_path) if prepare is not nothing_there else []
    homework_before = homework(tmp_path)
    file = tmp_path / MARK
    written = file.stat().st_mtime_ns if file.exists() else None
    inode = file.stat().st_ino if file.exists() else None
    caplog.clear()

    with pytest.MonkeyPatch.context() as patch:
        fault(patch)
        with (
            pytest.raises((sqlite3.OperationalError, RuntimeError, PermissionError)),
            started(tmp_path),
        ):
            raise AssertionError

    lines = said(caplog, tmp_path)
    stopped = fault is the_process_stops_before_its_line
    if stopped:
        assert lines == []
        as_the_stop_left_it(tmp_path)
    else:
        assert len(lines) == 1
        assert first in lines[0]
    assert file.read_bytes() == mark
    assert (tmp_path / DATABASE).exists() is kept
    if prepare is not nothing_there:
        assert homework(tmp_path) == homework_before
    if prepare is settled_with_a_device:
        assert rows(tmp_path) == before
        assert (file.stat().st_mtime_ns, file.stat().st_ino) == (written, inode)
    after = rows(tmp_path) if kept else []

    with started(tmp_path, THURSDAY) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(THURSDAY).reminded_at is None
        assert (store.day(MONDAY).reminded_at is not None) is (first == "suspended")
        assert (store.device() is not None) is (prepare in (settled_with_a_device, a_mark_behind))
        assert store.counter() == int(mark)
        on_record = store.recovery_on_record()
    replayed = [line.replace("suspended", "on record") for line in lines]
    if stopped and on_record is None:
        replayed = ["check-in recovery: none on record"]
    elif stopped:
        assert on_record is not None
        replayed = [f"check-in recovery {MONDAY.isoformat()}: on record {on_record.event}"]
    assert (on_record is not None) is (first == "suspended")
    assert said(caplog, tmp_path) == replayed
    assert file.read_bytes() == mark
    if kept:
        assert [line for line in rows(tmp_path) if "check_in_restore" in line] == [
            line for line in after if "check_in_restore" in line
        ]


def rows(folder: pathlib.Path) -> list[str]:
    """Every table and row of the folder's database, as statements."""
    raw = sqlite3.connect(folder / DATABASE)
    lines = list(raw.iterdump())
    raw.close()
    return lines


@pytest.mark.parametrize(
    "tables",
    [
        "no check-in table",
        "no check-in table, left by a start that stopped before the check-in opened",
        "settled, a device enrolled",
        "never settled, a device enrolled",
    ],
)
def test_starts_with_both_switches_off_leave_a_signal_for_the_next_start_with_the_check_in_on(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, tables: str
) -> None:
    """Two starts with both switches off beside a signal: the signal keeps its bytes,
    every row stays as it was, no check-in table is made where there was none, and
    nothing is said. The first start with the check-in on then suspends once, tables
    that no checked start settled among them, and the one after it replays. A homework
    database with no check-in table is also what a first start with the check-in on
    leaves when its process stops before the check-in's store opens: that file, copied
    at that instant with nothing cleaned up, is suspended beside a signal like any other
    and is not taken for a missing database."""
    off = {"BLOSSOM_CHECK_IN": "", "BLOSSOM_CHECK_IN_ADDRESS": "", "BLOSSOM_CHECK_IN_LAUNCH": ""}
    if tables == "no check-in table":
        with TestClient(create_app(household(tmp_path, MONDAY, **off)), base_url=SECURE):
            pass
    elif tables.startswith("no check-in table, left by a start that stopped"):

        def stop(path: pathlib.Path, *given: object, **named: object) -> object:
            shutil.copytree(path.parent, path.parent.with_name(path.parent.name + AT_THE_STOP))
            raise RuntimeError(MARKER)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(CheckInStore, "open_checked", staticmethod(stop))
            with pytest.raises(RuntimeError), started(tmp_path):
                raise AssertionError
        as_the_stop_left_it(tmp_path)
        assert not (tmp_path / MARK).exists()
    elif tables == "never settled, a device enrolled":
        tables_never_settled(tmp_path)
    else:
        with started(tmp_path) as client:
            store = state_of(client).check_in
            assert store is not None
            store.enroll(
                "https://web.push.apple.com/MadeUpRecoveryLine",
                "key",
                "auth",
                store_time(),
                replace=False,
            )
    (tmp_path / MARK).write_bytes(SIGNAL)
    before = rows(tmp_path)
    caplog.clear()

    for _ in range(2):
        with TestClient(create_app(household(tmp_path, MONDAY, **off)), base_url=SECURE) as client:
            assert state_of(client).check_in is None
    assert rows(tmp_path) == before
    assert ("check_in_" in "".join(before)) is (not tables.startswith("no check-in table"))
    assert (tmp_path / MARK).read_bytes() == SIGNAL
    assert said(caplog, tmp_path) == []

    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.device() is None
        assert store.day(MONDAY).reminded_at is not None
        counter = store.counter()
    assert counter == (1 if tables.startswith("no check-in table") else 2)
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: suspended {EVENT}"]
    assert (tmp_path / MARK).read_bytes() == b"%d\n" % counter
    with started(tmp_path):
        pass
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: on record {EVENT}"]


OTHER: Final = "other.sqlite3"
"""A second household's database, served from the same folder."""
OTHER_MARK: Final = "other.sqlite3.check-in.mark"
PHONES: Final = {
    DATABASE: "https://web.push.apple.com/MadeUpRecoveryLine",
    OTHER: "https://web.push.apple.com/MadeUpSecondRecoveryLine",
}
"""The device each of the two households enrolls."""


def beside(folder: pathlib.Path, name: str) -> dict[str, str]:
    """What a household's settings gain to serve the database ``name`` in ``folder`` on
    saved-state and trace files of its own."""
    if name == DATABASE:
        return {}
    return {
        "BLOSSOM_DATABASE_PATH": str(folder / name),
        "BLOSSOM_CHECKPOINT_PATH": str(folder / "other-checkpoints.sqlite3"),
        "BLOSSOM_TRACE_PATH": str(folder / "other-traces.sqlite3"),
    }


def enrolls(client: TestClient, name: str) -> None:
    """The household of the database ``name`` enrolls its device, or enrolls it again."""
    store = state_of(client).check_in
    assert store is not None
    store.enroll(PHONES[name], "key", "auth", store_time(), replace=False)


def keeps_its_device(client: TestClient, name: str) -> bool:
    """Whether the household of the database ``name`` still has its own device enrolled."""
    store = state_of(client).check_in
    assert store is not None
    device = store.device()
    return device is not None and device.device_id == device_id_of(PHONES[name])


def test_two_databases_in_one_folder_keep_their_own_marks_and_devices(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Each database has a mark of its own, named after it unless it has the default
    name. Started in turn and alive at once, neither household's start or event writes
    the other's mark, both devices stay, and no temporary file is left. With one mark
    removed, the other household starts unchanged, and the one whose mark is gone is
    suspended once."""
    marks = {DATABASE: tmp_path / MARK, OTHER: tmp_path / OTHER_MARK}
    for name in (DATABASE, OTHER):
        with started(tmp_path, MONDAY, **beside(tmp_path, name)) as client:
            enrolls(client, name)
    assert {name: mark.read_bytes() for name, mark in marks.items()} == {
        DATABASE: b"1\n",
        OTHER: b"1\n",
    }

    for name, left in ((DATABASE, b"1\n"), (OTHER, b"2\n")):
        with started(tmp_path, MONDAY, **beside(tmp_path, name)) as client:
            assert keeps_its_device(client, name)
            enrolls(client, name)
        assert marks[name].read_bytes() == b"2\n"
        assert marks[OTHER].read_bytes() == left
    with (
        started(tmp_path) as first,
        started(tmp_path, MONDAY, **beside(tmp_path, OTHER)) as second,
    ):
        enrolls(first, DATABASE)
        assert marks[OTHER].read_bytes() == b"2\n"
        enrolls(second, OTHER)
        assert marks[DATABASE].read_bytes() == b"3\n"
        assert keeps_its_device(first, DATABASE)
        assert keeps_its_device(second, OTHER)
    assert said(caplog, tmp_path) == ["check-in recovery: none on record"] * 6
    assert [name for name in listing(tmp_path) if "check-in.mark" in name] == [MARK, OTHER_MARK]

    marks[DATABASE].unlink()
    with started(tmp_path, MONDAY, **beside(tmp_path, OTHER)) as client:
        assert keeps_its_device(client, OTHER)
    assert said(caplog, tmp_path) == ["check-in recovery: none on record"]
    assert not marks[DATABASE].exists()
    assert marks[OTHER].read_bytes() == b"3\n"
    with started(tmp_path) as client:
        assert not keeps_its_device(client, DATABASE)
    assert len(said(caplog, tmp_path)) == 1
    assert marks[DATABASE].read_bytes() == b"4\n"
    assert marks[OTHER].read_bytes() == b"3\n"
    with started(tmp_path) as client:
        assert not keeps_its_device(client, DATABASE)
    assert marks[DATABASE].read_bytes() == b"4\n"
    lines = said(caplog, tmp_path)
    assert len(lines) == 1
    assert "on record" in lines[0]


RENAMED: Final[dict[str, tuple[bytes | None, bytes, str]]] = {
    "the mark renamed with it": (None, b"2\n", "none on record"),
    "a signal at the unused name": (SIGNAL, b"3\n", f"suspended {EVENT}"),
    "a lower counter there": (b"1\n", b"2\n", "none on record"),
    "a higher counter there": (b"7\n", b"8\n", "suspended"),
    "a counter no use reaches there": (b"%d\n" % (FULL + 2**31), b"3\n", "suspended"),
}
"""A database with a device and a counter of 2, renamed while nothing serves it: what the
mark path of its new name holds, the old mark where ``None``; that mark's bytes after
the first start under the new name; and what that start's line says."""


@pytest.mark.parametrize("case", list(RENAMED))
def test_a_renamed_database_is_judged_by_whatever_its_new_mark_path_holds(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    """Renamed with its mark, the database goes on unchanged; beside a signal written at
    the unused name it is suspended once. Where the new name's mark path already held
    another counter, which the rename procedure stops on, the start does what the pair
    it finds gives: a lower one is written over, a higher one in the trusted range and
    one beyond it each suspend once. A mark left under the old name keeps its bytes, a
    leftover temporary file at the new name is discarded by the first mark write and
    stays where none is made, and the next start changes nothing."""
    there, left, line = RENAMED[case]
    with started(tmp_path) as client:
        enrolls(client, DATABASE)
        enrolls(client, DATABASE)
    (tmp_path / DATABASE).rename(tmp_path / OTHER)
    if there is None:
        (tmp_path / MARK).rename(tmp_path / OTHER_MARK)
    else:
        (tmp_path / OTHER_MARK).write_bytes(there)
    (tmp_path / (OTHER_MARK + ".tmp")).write_bytes(b"made up")
    caplog.clear()

    for _ in range(2):
        with started(tmp_path, MONDAY, **beside(tmp_path, OTHER)) as client:
            assert keeps_its_device(client, DATABASE) is ("suspended" not in line)
            store = state_of(client).check_in
            assert store is not None
            assert store.counter() == int(left)
        assert (tmp_path / OTHER_MARK).read_bytes() == left
        assert (tmp_path / (OTHER_MARK + ".tmp")).exists() is (there is None)
        assert (tmp_path / MARK).exists() is (there is not None)
        assert there is None or (tmp_path / MARK).read_bytes() == b"2\n"
    first, second = said(caplog, tmp_path)
    assert line in first
    assert second == first.replace("suspended", "on record")


@pytest.mark.parametrize("signal", [True, False], ids=["a signal placed", "no signal"])
@pytest.mark.parametrize("tables", [True, False], ids=["check-in tables", "no check-in table"])
def test_a_test_copy_is_suspended_by_what_was_copied_and_by_the_signal_beside_it(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture, tables: bool, signal: bool
) -> None:
    """A marked copy of the database alone, no mark copied: with check-in tables it is
    suspended once at its first start with the check-in on, with a signal at its mark
    path or without one; with no check-in table it is suspended once beside a signal
    and is initialized, holding no day, without one. The household it was copied from
    keeps its mark and its device."""
    home = tmp_path / "home"
    if tables:
        settled_with_a_device(home)
    else:
        homework_only(home)
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / TEST_COPY_MARKER).write_bytes(b"")
    (copy / DATABASE).write_bytes((home / DATABASE).read_bytes())
    if signal:
        (copy / MARK).write_bytes(SIGNAL)
    caplog.clear()

    for _ in range(2):
        with started(copy, MONDAY, BLOSSOM_TEST_COPY="yes") as client:
            store = state_of(client).check_in
            assert store is not None
            assert store.device() is None
            assert (store.day(MONDAY).reminded_at is not None) is (tables or signal)
            counter = store.counter()
        assert counter == (2 if tables else 1 if signal else 0)
        assert (copy / MARK).read_bytes() == b"%d\n" % counter
    first, second = said(caplog, copy)
    if signal:
        assert first == f"check-in recovery 2026-12-14: suspended {EVENT}"
    else:
        assert ("suspended" in first) is tables
    assert second == first.replace("suspended", "on record")
    assert (home / MARK).exists() is tables
    if tables:
        assert (home / MARK).read_bytes() == b"1\n"
        with started(home) as client:
            assert keeps_its_device(client, DATABASE)


def test_with_the_check_in_off_no_mark_is_examined_and_nothing_is_said(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A link at the mark path beside a household with both switches off is not looked
    at: the start goes on, the link stays, and no recovery line is written."""
    home = tmp_path / "home"
    home.mkdir()
    (home / MARK).symlink_to(tmp_path / "nowhere")
    off = household(
        home, BLOSSOM_CHECK_IN="", BLOSSOM_CHECK_IN_ADDRESS="", BLOSSOM_CHECK_IN_LAUNCH=""
    )
    with TestClient(create_app(off), base_url=SECURE) as client:
        assert state_of(client).check_in is None
    assert (home / MARK).is_symlink()
    assert [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("check-in recovery")
    ] == []


OLDER_SCHEMA: Final = """
CREATE TABLE check_in_keys (name TEXT PRIMARY KEY, key TEXT NOT NULL);
CREATE TABLE check_in_device (slot INTEGER PRIMARY KEY CHECK (slot = 1),
    device_id TEXT NOT NULL, endpoint TEXT NOT NULL, p256dh TEXT NOT NULL, auth TEXT NOT NULL,
    enrolled_at TEXT NOT NULL, last_test_at TEXT);
CREATE TABLE check_in_days (day TEXT PRIMARY KEY, reminded_at TEXT,
    version INTEGER NOT NULL DEFAULT 0, reminded_by INTEGER);
CREATE TABLE check_in_records (day TEXT PRIMARY KEY, checked_in_at TEXT NOT NULL,
    how TEXT NOT NULL);
CREATE TABLE check_in_saves (save_key TEXT PRIMARY KEY, state TEXT NOT NULL, day TEXT NOT NULL,
    at TEXT NOT NULL, digest TEXT);
CREATE TABLE check_in_saved_rows (save_key TEXT PRIMARY KEY, assignment_id TEXT NOT NULL,
    work_report_id TEXT, hand_in_event_id TEXT, undone_at TEXT, work_after TEXT,
    hand_in_after TEXT, kept INTEGER NOT NULL DEFAULT 0);
CREATE TABLE check_in_sends (send_id INTEGER PRIMARY KEY, sent_at TEXT NOT NULL,
    kind TEXT NOT NULL, via TEXT NOT NULL, answer TEXT NOT NULL, reason TEXT,
    expires_at TEXT NOT NULL);
CREATE TABLE check_in_switches (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE check_in_enrollment (slot INTEGER PRIMARY KEY CHECK (slot = 1),
    version INTEGER NOT NULL);
INSERT INTO check_in_enrollment VALUES (1, 3);
"""
"""The check-in's nine tables as a store with no restore counter makes them, its
enrollment version at 3."""
OLDER_RESTORE: Final = """
CREATE TABLE check_in_restore (slot INTEGER PRIMARY KEY CHECK (slot = 1),
    counter INTEGER NOT NULL);
INSERT INTO check_in_restore VALUES (1, 4);
"""
"""The restore table as a store that keeps a counter and nothing beside it makes it, at 4."""


P256DH: Final = (
    base64.urlsafe_b64encode(
        b"\x04"
        + bytes.fromhex("6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296")
        + bytes.fromhex("4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5")
    )
    .rstrip(b"=")
    .decode("ascii")
)
"""The curve's own base point, a public value, standing for a made-up device's key."""
AUTH: Final = base64.urlsafe_b64encode(bytes(range(16, 32))).rstrip(b"=").decode("ascii")
ORIGIN: Final = {"Origin": SECURE}
STATUS: Final = "/student/check-in/status"
STOP: Final = "/student/check-in/stop"
REMIND: Final = "/student/check-in/remind"


@pytest.mark.parametrize(
    ("counted", "base"),
    [(False, None), (True, None), (False, 2**52 - 1)],
    ids=["nine tables, no mark", "a counter beside its equal mark", "the largest base"],
)
def test_a_database_of_an_older_store_says_suspended_once_and_then_on_record(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    counted: bool,
    base: int | None,
) -> None:
    """A homework database holding the check-in tables of an older store, written by that
    store's schema statements, with a device enrolled; in the second case its restore
    row, which has no column for a receipt, beside a mark equal to it. The first start
    with the check-in on suspends once and says so with the day it held and a drawn
    identifier; the version is a drawn base; no homework row changes. The next start
    says the same suspension is on record.

    Through the real handlers after the suspension: her status names no enrollment
    version while no device is enrolled; once she enrolls it names the base and one, a
    whole number of at most eighteen digits, also from the largest base a draw may
    give; a Stop that names a version of the older store, or the base itself, is
    answered 409 and changes nothing; and the Stop that names the current version
    stops."""
    if base is not None:
        monkeypatch.setattr(dependencies, "enrollment_base", lambda: base)
    homework_only(tmp_path)
    phone = "https://web.push.apple.com/MadeUpRecoveryLine"
    raw = sqlite3.connect(tmp_path / DATABASE)
    raw.executescript(OLDER_SCHEMA)
    raw.execute(
        "INSERT INTO check_in_device VALUES (1, ?, ?, 'key', 'auth', ?, NULL)",
        (device_id_of(phone), phone, store_time().isoformat()),
    )
    if counted:
        raw.executescript(OLDER_RESTORE)
        (tmp_path / MARK).write_bytes(b"4\n")
    raw.commit()
    raw.close()
    homework_before = homework(tmp_path)
    caplog.clear()

    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.device() is None
        assert store.day(MONDAY).reminded_at is not None
        assert store.counter() == (5 if counted else 1)
        version = store.enrollment()
        on_record = store.recovery_on_record()
        assert version is not None
        came_in = client.post(
            "/sign-in", data={"passphrase": HERS}, headers=ORIGIN, follow_redirects=False
        )
        assert came_in.status_code == 303
        named = {**ORIGIN, "X-Check-In-Device": device_id_of(phone)}
        assert client.get(STATUS, headers=named).json()["enrollment"] is None
        body = {"endpoint": phone, "p256dh": P256DH, "auth": AUTH}
        for more in range(1, 3):
            assert client.post(REMIND, json=body, headers=ORIGIN).status_code == 200
            shown = client.get(STATUS, headers=named).json()["enrollment"]
            assert type(shown) is int
            assert shown == version + more
            assert len(str(shown)) <= 18
        enrolled = store.counter()
        for old in ("1", "2", "3", "4", str(version), str(version + 1)):
            stale = client.post(STOP, headers={**named, "X-Check-In-Enrollment": old})
            assert stale.status_code == 409
            assert keeps_its_device(client, DATABASE)
            assert (store.counter(), store.enrollment()) == (enrolled, version + 2)
        current = client.post(STOP, headers={**named, "X-Check-In-Enrollment": str(shown)})
        assert current.status_code == 200
        assert store.device() is None
    assert on_record is not None
    assert on_record.day == MONDAY
    assert version == base if base is not None else 2**32 <= version < 2**52
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: suspended {on_record.event}"]
    assert (tmp_path / MARK).read_bytes() == (b"8\n" if counted else b"4\n")
    assert homework(tmp_path) == homework_before

    with started(tmp_path, THURSDAY) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.day(THURSDAY).reminded_at is None
    assert said(caplog, tmp_path) == [f"check-in recovery 2026-12-14: on record {on_record.event}"]


@pytest.mark.parametrize("given", [0, 12_345, 2**52 - 2**32 - 1])
def test_the_enrollment_base_a_start_draws_is_asked_of_the_systems_random_source(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, given: int
) -> None:
    """With no draw replaced, a first start asks the system's source once, for a whole
    number below the width of the range, and the version it keeps is the range's first
    number plus the one given: the least, one between and the greatest."""
    asked: list[int] = []

    def below(width: int) -> int:
        asked.append(width)
        return given

    monkeypatch.setattr(secrets, "randbelow", below)
    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        assert store.enrollment() == 2**32 + given
    assert asked == [2**52 - 2**32]


def test_a_stop_kept_from_between_two_restores_of_one_backup_is_refused(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One backup, its device at version 1, restored twice beside a signal, the two
    starts drawing distant bases. She enrolls the same device after each. The Stop kept
    from between the two, sent after the second on the session it was made in, is
    answered 409 and changes no row; the Stop that names the current version stops."""
    tables_never_settled(tmp_path)
    backup = (tmp_path / DATABASE).read_bytes()
    phone = PHONES[DATABASE]
    named = {**ORIGIN, "X-Check-In-Device": device_id_of(phone)}
    body = {"endpoint": phone, "p256dh": P256DH, "auth": AUTH}

    def restored_and_enrolled(client: TestClient, base: int) -> dict[str, str]:
        """She enrolls after the suspension: the headers of a Stop made then."""
        store = state_of(client).check_in
        assert store is not None
        assert (store.device(), store.enrollment()) == (None, base)
        assert client.post(REMIND, json=body, headers=ORIGIN).status_code == 200
        shown = client.get(STATUS, headers=named).json()["enrollment"]
        assert shown == base + 1
        return {**named, "X-Check-In-Enrollment": str(shown)}

    (tmp_path / MARK).write_bytes(SIGNAL)
    monkeypatch.setattr(dependencies, "enrollment_base", lambda: 2**40)
    with started(tmp_path) as first:
        came_in = first.post(
            "/sign-in", data={"passphrase": HERS}, headers=ORIGIN, follow_redirects=False
        )
        assert came_in.status_code == 303
        between = restored_and_enrolled(first, 2**40)
        session = first.cookies

    (tmp_path / DATABASE).write_bytes(backup)
    (tmp_path / MARK).write_bytes(b"restored " + EVENT[::-1].encode() + b"\n")
    monkeypatch.setattr(dependencies, "enrollment_base", lambda: 2**50)
    with started(tmp_path) as second:
        second.cookies.update(session)
        current = restored_and_enrolled(second, 2**50)
        store = state_of(second).check_in
        assert store is not None
        before = (rows(tmp_path), store.device(), store.enrollment(), store.counter())

        assert second.post(STOP, headers=between).status_code == 409

        assert (rows(tmp_path), store.device(), store.enrollment(), store.counter()) == before
        assert keeps_its_device(second, DATABASE)
        assert second.post(STOP, headers=current).status_code == 200
        assert store.device() is None


def a_file_with_no_table(folder: pathlib.Path) -> None:
    """A database file that has length and holds no table at all."""
    with contextlib.closing(sqlite3.connect(folder / DATABASE)) as raw:
        raw.execute("CREATE TABLE made_up (one)")
        raw.execute("DROP TABLE made_up")
        raw.commit()
    assert (folder / DATABASE).stat().st_size > 0


@pytest.mark.parametrize("mark", [b"0\n", b"5\n", SIGNAL], ids=["zero", "five", "signal"])
@pytest.mark.parametrize("database", ["absent", "empty", "no table", "no table, not removed"])
def test_a_mark_that_cannot_be_read_is_said_to_be_unreadable_before_a_missing_database(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    database: str,
    mark: bytes,
) -> None:
    """Nothing says whether such a mark is a counter or a signal, so the missing database is
    not what is named. No file is made, the mark keeps its bytes, and a file that held no
    table is removed, or said to be still there where it could not be."""
    (tmp_path / MARK).write_bytes(mark)
    if database == "empty":
        (tmp_path / DATABASE).write_bytes(b"")
    elif database != "absent":
        a_file_with_no_table(tmp_path)
    if database == "no table, not removed":
        a_database_file_that_cannot_be_removed(monkeypatch)
    (tmp_path / MARK).chmod(0)
    try:
        message = refused(tmp_path, UnsafeCheckInStart)
    finally:
        (tmp_path / MARK).chmod(0o600)

    sentence = {"no table": BLANK_REMOVED, "no table, not removed": BLANK_NOT_REMOVED}
    assert sentence.get(database, NO_DATABASE) in message
    assert "mark-unreadable" in message
    assert "database-missing" not in message
    assert MARKER not in message
    assert said(caplog, tmp_path) == ["check-in recovery: start refused: mark-unreadable"]
    assert (tmp_path / MARK).read_bytes() == mark
    assert (tmp_path / DATABASE).exists() == (database in ("empty", "no table, not removed"))
    assert database != "empty" or (tmp_path / DATABASE).read_bytes() == b""


def test_a_mark_that_cannot_be_read_beside_a_populated_database_changes_no_check_in_state(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    with started(tmp_path) as client:
        store = state_of(client).check_in
        assert store is not None
        store.enroll("https://web.push.apple.com/MadeUp", P256DH, AUTH, store_time(), replace=False)

    def check_in_rows() -> list[object]:
        with contextlib.closing(sqlite3.connect(tmp_path / DATABASE)) as raw:
            tables = raw.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'check_in%'"
            ).fetchall()
            assert tables
            return [
                (name, raw.execute(f'SELECT * FROM "{name}"').fetchall())  # noqa: S608
                for (name,) in sorted(tables)
            ]

    before = (check_in_rows(), (tmp_path / MARK).read_bytes())
    caplog.clear()
    (tmp_path / MARK).chmod(0)
    try:
        message = refused(tmp_path, UnsafeCheckInStart)
    finally:
        (tmp_path / MARK).chmod(0o600)

    assert "mark-unreadable" in message
    assert said(caplog, tmp_path) == ["check-in recovery: start refused: mark-unreadable"]
    assert (check_in_rows(), (tmp_path / MARK).read_bytes()) == before
