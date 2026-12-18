# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in trial's launcher and setup: what ``serve`` refuses and the exact
arguments it hands the server, and what ``setup`` writes for the day it runs, a made-up
week read back through the record and the check-in rules, and an owner-only settings file.

No test starts a server: a recording function stands in for the one that would. The state
folder is a temporary one, the clock is handed in, and nothing here uses a network."""

import hashlib
import json
import os
import stat
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from blossom import check_in_trial
from blossom import settings as settings_module
from blossom.check_in import todays_check_in
from blossom.clock import Clock, FrozenClock
from blossom.noticing import Everything, earlier_to_check, read_everything
from blossom.settings import (
    CHECK_IN_PUSH_VARIABLE,
    CHECK_IN_STAND_IN,
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    TIMEZONE_VARIABLE,
    Settings,
)
from blossom.stores.project_state import ProjectStateStore

ZONE = "America/Chicago"
"""The zone handed to setup: not the one the suite's fixtures name, so a test that finds it
in the settings file knows where it came from."""
ADDRESS = "https://blossom.example.test:8001"
"""The made-up address handed to setup as the one the trial copy is reached at."""
ADDRESS_VARIABLE = "BLOSSOM_CHECK_IN_ADDRESS"
WEDNESDAY = date(2026, 12, 16)
FRIDAY = date(2026, 12, 18)
MONDAY = date(2026, 12, 14)
SATURDAY = date(2026, 12, 19)
ALREADY = "A trial is already set up there. Remove that folder to start again.\n"
SCHOOL_DAY = "Run setup on the school day of the trial.\n"
IN_THAT_FILE = "The trial's passphrases are in that file.\n"
SIX = {
    "Fractions practice sheet": ("Math", "not_yet", None),
    "Bronze age timeline": ("History", None, None),
    "Chapter four questions": ("English", None, None),
    "Spelling list": ("English", None, None),
    "Plant growth notes": ("Science", "done", "needs_hand_in"),
    "Color wheel sketch": ("Art", None, None),
}
"""The six assignments setup writes unless told otherwise, by title: the class, named by its
subject and nothing else, what stands about the work, and what stands about turning it in."""
NOTES = {"Fractions practice sheet": "The last page is left."}
"""The one note of hers setup writes, by title."""
ALIKE = ("Fractions practice sheet", "Fractions practice sheet 2")
"""The two titles of the twelve that read alike."""
LONG = "Notes on how farming, trade and writing changed daily life in the first river valley cities"
"""The long title of the twelve."""
TRIAL_ON = {
    SAMPLE_VARIABLE: "1",
    CHECK_IN_TRIAL_VARIABLE: "1",
    STUDENT_PASSPHRASE_VARIABLE: "made-up words for her",
    PARENT_PASSPHRASE_VARIABLE: "made-up words for them",
    TIMEZONE_VARIABLE: ZONE,
    ADDRESS_VARIABLE: ADDRESS,
}
"""An environment a trial copy is served with."""
SERVED = "blossom.app:app"
"""The application the documented start command names."""


class Recorded:
    """Stands in for the server's run function: keeps each call and opens nothing."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def __call__(self, *args: object, **kwargs: object) -> None:
        self.calls.append((args, kwargs))


def at(day: date) -> Callable[[ZoneInfo], Clock]:
    """A clock for setup pinned to ``day``: nine in the evening in the zone handed in,
    which is already the next day in UTC."""
    return lambda zone: FrozenClock(datetime(day.year, day.month, day.day, 21, tzinfo=zone), zone)


def state_folder() -> Path:
    """Where a sample's state lands in this test: under the temporary folder."""
    return settings_module.LOCAL_STATE_PATH / "sample"


def set_up(day: date, zone: str = ZONE, address: str = ADDRESS, *more: str) -> int:
    """Run setup on ``day``, with any more options given."""
    return check_in_trial.main(
        ["setup", "--zone", zone, "--address", address, *more], clock=at(day)
    )


def pair(tmp_path: Path) -> tuple[Path, Path]:
    """A certificate file and a key file that hold made-up bytes."""
    cert = tmp_path / "trial.crt"
    key = tmp_path / "trial.key"
    cert.write_text("made-up certificate\n", encoding="ascii")
    key.write_text("made-up key\n", encoding="ascii")
    return cert, key


def serve(
    runner: Recorded, cert: Path, key: Path, *more: str, environ: dict[str, str] | None = None
) -> int:
    """Run serve with a recording function in the server's place."""
    return check_in_trial.main(
        ["serve", "--cert", str(cert), "--key", str(key), *more],
        runner=runner,
        environ=TRIAL_ON if environ is None else environ,
    )


def listing(folder: Path) -> dict[str, tuple[int, str]]:
    """Every file under ``folder`` by its path, written with forward slashes on every
    platform, with its size and a hash of its bytes."""
    return {
        path.relative_to(folder).as_posix(): (
            path.stat().st_size,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def settings_file() -> Path:
    """The one settings file setup wrote."""
    (found,) = state_folder().glob("*.env")
    return found


def written_values() -> dict[str, str]:
    """The settings file's lines that set a variable, by name."""
    values = {}
    for line in settings_file().read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            values[name] = value
    return values


def record_after_setup(day: date) -> tuple[Everything, dict[str, str]]:
    """The whole record setup left, read once through the record's own reader, and each
    assignment's id by its class."""
    store = ProjectStateStore.initialize(
        state_folder() / "blossom.sqlite3", at(day)(ZoneInfo(ZONE))
    )
    try:
        everything = read_everything(store, store)
    finally:
        store.close()
    return everything, {item.course: item.assignment_id for item in everything.assignments}


@pytest.mark.parametrize(
    ("more", "sentence"),
    [
        (("--port", "8000"), "Port 8000 is the household's own. Choose another port.\n"),
        (
            ("--host", "0.0.0.0", "--port", "8000"),  # noqa: S104
            "Port 8000 is the household's own. Choose another port.\n",
        ),
        (("--port", "443"), "The port must be between 1024 and 65535.\n"),
        (("--port", "65536"), "The port must be between 1024 and 65535.\n"),
    ],
)
def test_serve_refuses_port_8000_and_a_port_out_of_range(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], more: tuple[str, ...], sentence: str
) -> None:
    runner = Recorded()

    assert serve(runner, *pair(tmp_path), *more) == 2

    assert capsys.readouterr().err == sentence
    assert runner.calls == []


@pytest.mark.parametrize("missing", ["cert", "key"])
def test_serve_refuses_a_missing_certificate_or_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    runner = Recorded()
    cert, key = pair(tmp_path)
    gone = tmp_path / "nothing-here.pem"
    named = "certificate" if missing == "cert" else "key"

    status = serve(runner, gone if missing == "cert" else cert, gone if missing == "key" else key)

    assert status == 2
    assert capsys.readouterr().err == f"The {named} file {gone} is missing or can't be read.\n"
    assert runner.calls == []


def test_serve_refuses_a_certificate_that_is_a_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Recorded()
    _, key = pair(tmp_path)

    assert serve(runner, tmp_path, key) == 2

    assert capsys.readouterr().err == (
        f"The certificate file {tmp_path} is missing or can't be read.\n"
    )
    assert runner.calls == []


def test_serve_refuses_settings_with_the_flag_off(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Recorded()
    off = {name: value for name, value in TRIAL_ON.items() if name != CHECK_IN_TRIAL_VARIABLE}

    assert serve(runner, *pair(tmp_path), environ=off) == 2

    assert capsys.readouterr().err == (
        f"{CHECK_IN_TRIAL_VARIABLE} is off. This command serves only a check-in trial copy.\n"
    )
    assert runner.calls == []


def test_serve_shows_the_settings_own_refusal_of_a_flag_without_the_sample(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Recorded()
    unmarked = {name: value for name, value in TRIAL_ON.items() if name != SAMPLE_VARIABLE}
    with pytest.raises(ValueError, match=CHECK_IN_TRIAL_VARIABLE) as refused:
        Settings.from_environment(unmarked)

    assert serve(runner, *pair(tmp_path), environ=unmarked) == 2

    assert capsys.readouterr().err == f"{refused.value}\n"
    assert runner.calls == []


def test_serve_hands_the_server_exactly_these_arguments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Recorded()
    cert, key = pair(tmp_path)

    assert serve(runner, cert, key) == 0

    assert runner.calls == [
        (
            (SERVED,),
            {
                "host": "127.0.0.1",
                "port": 8001,
                "ssl_certfile": str(cert),
                "ssl_keyfile": str(key),
                "proxy_headers": False,
                "forwarded_allow_ips": [],
                "reload": False,
                "workers": 1,
            },
        )
    ]
    said = capsys.readouterr()
    assert said.out == "The check-in trial listens at https://127.0.0.1:8001\n"
    assert said.err == ""
    for passphrase in (TRIAL_ON[STUDENT_PASSPHRASE_VARIABLE], TRIAL_ON[PARENT_PASSPHRASE_VARIABLE]):
        assert passphrase not in said.out


def test_serve_takes_another_host_and_port(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Recorded()

    assert serve(runner, *pair(tmp_path), "--host", "127.0.0.2", "--port", "8443") == 0

    ((_, keywords),) = runner.calls
    assert (keywords["host"], keywords["port"]) == ("127.0.0.2", 8443)
    assert capsys.readouterr().out == "The check-in trial listens at https://127.0.0.2:8443\n"


def test_setup_on_a_wednesday_writes_the_six_assignments_and_her_two_updates(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert set_up(WEDNESDAY) == 0

    everything, _ = record_after_setup(WEDNESDAY)
    by_title = {item.title: item for item in everything.assignments}
    assert {title: item.course for title, item in by_title.items()} == {
        title: course for title, (course, _, _) in SIX.items()
    }
    assert {title: item.due_date for title, item in by_title.items()} == {
        "Fractions practice sheet": WEDNESDAY,
        "Bronze age timeline": date(2026, 12, 17),
        "Chapter four questions": date(2026, 12, 18),
        "Spelling list": date(2026, 12, 22),
        "Plant growth notes": date(2026, 12, 21),
        "Color wheel sketch": None,
    }
    tuesday = date(2026, 12, 15)
    for title, (_, work, _) in SIX.items():
        status = everything.statuses[by_title[title].assignment_id]
        if work is None:
            assert (status.status, status.asserted, status.head) == (None, None, None), title
            continue
        assert (status.status, status.note, status.reported_on) == (
            work,
            NOTES.get(title),
            tuesday,
        )
        assert status.asserted is not None
        assert status.asserted.reported_at == datetime(2026, 12, 15, 22, 30, tzinfo=UTC)
    capsys.readouterr()


def test_setup_gives_a_check_in_of_the_six_with_both_statuses_and_nothing_chosen() -> None:
    assert set_up(WEDNESDAY) == 0

    everything, _ = record_after_setup(WEDNESDAY)
    check_in = todays_check_in(everything, WEDNESDAY)

    assert everything.catch_up == {}
    assert len(check_in.rows) == 6
    assert {
        row.assignment.title: (row.assignment.course, row.work, row.hand_in)
        for row in check_in.rows
    } == SIX
    assert check_in.unreadable == ()
    assert check_in.reminds
    assert earlier_to_check(everything, WEDNESDAY) == []


@pytest.mark.parametrize(
    ("day", "dues", "reported"),
    [
        (
            FRIDAY,
            {
                "Fractions practice sheet": FRIDAY,
                "Bronze age timeline": date(2026, 12, 21),
                "Chapter four questions": date(2026, 12, 22),
                "Spelling list": date(2026, 12, 24),
                "Plant growth notes": date(2026, 12, 23),
                "Color wheel sketch": None,
            },
            date(2026, 12, 17),
        ),
        (
            # The simulated day of the trial: due today, tomorrow, Wednesday, Friday and
            # Thursday, in the order the six are written.
            MONDAY,
            {
                "Fractions practice sheet": MONDAY,
                "Bronze age timeline": date(2026, 12, 15),
                "Chapter four questions": date(2026, 12, 16),
                "Spelling list": date(2026, 12, 18),
                "Plant growth notes": date(2026, 12, 17),
                "Color wheel sketch": None,
            },
            date(2026, 12, 11),
        ),
    ],
)
def test_setup_on_a_friday_and_on_a_monday_gives_school_days_only(
    day: date, dues: dict[str, date | None], reported: date
) -> None:
    assert set_up(day) == 0

    everything, _ = record_after_setup(day)

    assert {item.title: item.due_date for item in everything.assignments} == dues
    assert all(due is None or due.weekday() < 5 for due in dues.values())
    assert {
        status.reported_on for status in everything.statuses.values() if status.head is not None
    } == {reported}
    check_in = todays_check_in(everything, day)
    assert {
        row.assignment.title: (row.assignment.course, row.work, row.hand_in)
        for row in check_in.rows
    } == SIX
    assert everything.catch_up == {}


@pytest.mark.parametrize("day", [MONDAY, WEDNESDAY, FRIDAY])
def test_setup_with_twelve_gives_twelve_rows_two_titles_alike_and_one_long(day: date) -> None:
    assert set_up(day, ZONE, ADDRESS, "--homework", "twelve") == 0

    everything, _ = record_after_setup(day)
    check_in = todays_check_in(everything, day)
    shown = {
        row.assignment.title: (row.assignment.course, row.work, row.hand_in)
        for row in check_in.rows
    }

    assert len(everything.assignments) == 12
    assert len(check_in.rows) == 12
    assert len(shown) == 12
    assert check_in.unreadable == ()
    assert SIX.items() <= shown.items()
    assert set(ALIKE) <= set(shown)
    assert LONG in shown
    assert max(shown, key=len) == LONG
    assert all(
        item.due_date is None or (item.due_date.weekday() < 5 and item.due_date >= day)
        for item in everything.assignments
    )
    assert everything.catch_up == {}


def test_setup_takes_six_by_name_and_refuses_another_count_on_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        set_up(WEDNESDAY, ZONE, ADDRESS, "--homework", "seven")

    assert stopped.value.code == 2
    assert "--homework" in capsys.readouterr().err
    assert listing(tmp_path) == {}
    assert set_up(WEDNESDAY, ZONE, ADDRESS, "--homework", "six") == 0
    everything, _ = record_after_setup(WEDNESDAY)
    assert {item.title for item in everything.assignments} == set(SIX)
    capsys.readouterr()


def test_setup_writes_an_owner_only_file_of_settings_the_application_accepts(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The mode each new file is asked for, which Windows does not report back through stat.
    asked: dict[str, int] = {}
    real_open = os.open

    def asking(
        path: str | os.PathLike[str], flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if flags & os.O_CREAT:
            asked[os.fspath(path)] = mode
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr("blossom.check_in_trial.os.open", asking)
    assert set_up(WEDNESDAY) == 0

    path = settings_file()
    values = written_values()
    hers = values[STUDENT_PASSPHRASE_VARIABLE]
    theirs = values[PARENT_PASSPHRASE_VARIABLE]
    said = capsys.readouterr()

    assert asked[str(path)] == 0o600
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.parent == state_folder()
    assert set(values) == {
        SAMPLE_VARIABLE,
        CHECK_IN_TRIAL_VARIABLE,
        STUDENT_PASSPHRASE_VARIABLE,
        PARENT_PASSPHRASE_VARIABLE,
        TIMEZONE_VARIABLE,
        CHECK_IN_PUSH_VARIABLE,
        ADDRESS_VARIABLE,
    }
    assert hers != theirs
    for passphrase in (hers, theirs):
        assert len(passphrase) == 20
        assert set(passphrase) <= set("abcdefghjkmnpqrstuvwxyz23456789")
    assert values[TIMEZONE_VARIABLE] == ZONE
    assert values[CHECK_IN_PUSH_VARIABLE] == CHECK_IN_STAND_IN
    assert values[ADDRESS_VARIABLE] == ADDRESS
    assert "# BLOSSOM_CHECK_IN_CONTACT is needed only for a real send" in path.read_text(
        encoding="utf-8"
    )
    settings = Settings.from_environment(values)
    assert settings.check_in_trial
    assert settings.sample
    assert settings.household_sign_in
    assert settings.timezone_key == ZONE
    assert settings.check_in_push == CHECK_IN_STAND_IN
    assert settings.check_in_address == ADDRESS
    assert settings.today is None
    assert settings.database_path == state_folder() / "blossom.sqlite3"
    assert said.out == f"{path}\n{IN_THAT_FILE}"
    assert said.err == ""
    assert hers not in said.out
    assert theirs not in said.out


def test_setup_makes_new_passphrases_each_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert set_up(WEDNESDAY) == 0
    first = written_values()
    monkeypatch.setattr(settings_module, "LOCAL_STATE_PATH", tmp_path / "another")

    assert set_up(WEDNESDAY) == 0
    second = written_values()

    for name in (STUDENT_PASSPHRASE_VARIABLE, PARENT_PASSPHRASE_VARIABLE):
        assert first[name] != second[name]
    capsys.readouterr()


def test_everything_setup_writes_is_under_the_state_folder(tmp_path: Path) -> None:
    before = listing(tmp_path)

    assert set_up(WEDNESDAY) == 0

    after = listing(tmp_path)
    assert before == {}
    assert after
    assert all(name.startswith("sample/") for name in after)


def test_a_second_setup_refuses_and_changes_no_byte(capsys: pytest.CaptureFixture[str]) -> None:
    assert set_up(WEDNESDAY) == 0
    before = listing(state_folder())
    capsys.readouterr()

    assert set_up(FRIDAY) == 2

    said = capsys.readouterr()
    assert (said.out, said.err) == ("", ALREADY)
    assert listing(state_folder()) == before
    assert len(before) >= 5


def test_setup_refuses_a_folder_that_holds_a_database_from_an_ordinary_sample(
    capsys: pytest.CaptureFixture[str],
) -> None:
    state_folder().mkdir(parents=True)
    (state_folder() / "blossom.sqlite3").write_bytes(b"made-up bytes")
    before = listing(state_folder())

    assert set_up(WEDNESDAY) == 2

    assert capsys.readouterr().err == ALREADY
    assert listing(state_folder()) == before


def test_setup_refuses_a_saturday_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert set_up(SATURDAY) == 2

    said = capsys.readouterr()
    assert (said.out, said.err) == ("", SCHOOL_DAY)
    assert listing(tmp_path) == {}


@pytest.mark.parametrize("zone", ["Mars/Olympus", "", "../UTC"])
def test_setup_refuses_a_zone_that_is_not_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], zone: str
) -> None:
    assert set_up(WEDNESDAY, zone) == 2

    said = capsys.readouterr()
    assert said.out == ""
    assert said.err == (
        f"{zone!r} is not a time zone name. Give one such as America/Chicago or Europe/Madrid.\n"
    )
    assert listing(tmp_path) == {}


@pytest.mark.parametrize(
    ("given", "missing"),
    [(["--address", ADDRESS], "--zone"), (["--zone", ZONE], "--address")],
)
def test_setup_without_a_zone_or_an_address_is_refused_by_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], given: list[str], missing: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        check_in_trial.main(["setup", *given], clock=at(WEDNESDAY))

    assert stopped.value.code == 2
    assert f"required: {missing}" in capsys.readouterr().err
    assert listing(tmp_path) == {}


@pytest.mark.parametrize(
    "address",
    ["http://blossom.example.test:8001", f"{ADDRESS}/", "blossom.example.test", ""],
)
def test_setup_refuses_an_address_a_reminder_cannot_open(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], address: str
) -> None:
    assert set_up(WEDNESDAY, address=address) == 2

    said = capsys.readouterr()
    assert said.out == ""
    assert ADDRESS_VARIABLE in said.err
    assert "made-up words" not in said.err
    assert listing(tmp_path) == {}


def test_the_fixture_files_name_classes_by_subject_and_nothing_else() -> None:
    assert set_up(WEDNESDAY) == 0

    fixtures = state_folder() / "fixtures"
    assignments = json.loads((fixtures / "assignments.json").read_text(encoding="utf-8"))
    reports = json.loads((fixtures / "student_reports.json").read_text(encoding="utf-8"))
    claims = json.loads((fixtures / "deadline_sources.json").read_text(encoding="utf-8"))

    assert sorted(path.name for path in fixtures.iterdir()) == [
        "assignments.json",
        "deadline_sources.json",
        "student_reports.json",
    ]
    assert {item["title"]: item["course"] for item in assignments} == {
        title: course for title, (course, _, _) in SIX.items()
    }
    assert {item["note"] for item in assignments if "note" in item} == set()
    assert sorted(item["note"] for item in reports if item["note"] is not None) == sorted(
        NOTES.values()
    )
    assert sorted(item["status"] for item in reports) == ["done", "not_yet"]
    assert {item["channel"] for item in claims} == {"LMS"}
    assert all("seen_in" not in item for item in claims)
