# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The check-in trial's two commands, run as ``python -m blossom.check_in_trial``.

``setup --zone ZONE --address ADDRESS`` makes a trial copy's state for the day it runs, in
the folder a sample week's state lands in: made-up homework for the student Wren written as
a fixture set, the record seeded from that set the way a start seeds it, her one turn-in
answer kept through the record's own writer, and a settings file only its owner can read
that holds two new passphrases and the https address given, which every reminder opens.
``--homework six`` or ``--homework twelve`` says how much homework; six unless told. It
refuses an address no reminder could open and a folder that holds anything, deletes nothing,
and prints where the settings file is, never what is in it.

``serve --cert PATH --key PATH`` serves the application over TLS from a certificate file and
its key, on 127.0.0.1 port 8001 unless told otherwise. It refuses port 8000, a port outside
1024 to 65535, a certificate or key it can't read, and settings without the check-in trial
on, each with one sentence and exit status 2, before the application is imported. It trusts
no forwarded address: the scheme and the address a request is read by are the ones the
server was reached by.

How setup chooses days. Today is the day in the zone given. Her updates are dated the school
day before today. Every dated assignment is due today or one to four school days after
today, which is never past the six days a check-in looks ahead, so the list has the same
items whichever school day setup runs. Of the six, the Math sheet is due today and stands at
Not yet, History is due the next school day, the chapter questions for English two school
days after today, the Science notes three, and the spelling list four. The Science notes
stand at Done and Still to turn in. The Art sketch has no due date. Run on a Monday, that is
today, Tuesday, Wednesday, Thursday and Friday. The twelve are the six and six more with no
update, among them a second Math sheet whose title is the first one's with a 2 after it and
a History assignment with a long title.
"""

import argparse
import json
import os
import secrets
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import uvicorn

from blossom.check_in import is_school_day
from blossom.clock import Clock, SystemClock
from blossom.hand_in import NEEDS_HAND_IN, HandInSaved, HandInState
from blossom.settings import (
    CHECK_IN_ADDRESS_VARIABLE,
    CHECK_IN_CONTACT_VARIABLE,
    CHECK_IN_PUSH_VARIABLE,
    CHECK_IN_STAND_IN,
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
    TIMEZONE_VARIABLE,
    Settings,
)
from blossom.sources import FixtureSource, read_whole
from blossom.stores.project_state import ProjectStateStore

REFUSED: Final = 2
"""The exit status of a command that refused: nothing was served and nothing was written."""
APPLICATION: Final = "blossom.app:app"
"""The application served: the one the documented start command names."""
DEFAULT_HOST: Final = "127.0.0.1"
"""Where ``serve`` listens unless told otherwise: this machine only."""
DEFAULT_PORT: Final = 8001
"""The port ``serve`` listens on unless told otherwise."""
HOUSEHOLD_PORT: Final = 8000
"""The port a household's own Blossom is served on, which a trial copy never takes."""
LOWEST_PORT: Final = 1024
"""The lowest port ``serve`` takes: the ones below it are the system's."""
HIGHEST_PORT: Final = 65535
"""The highest port there is."""

PORT_IS_THE_HOUSEHOLDS: Final = "Port 8000 is the household's own. Choose another port."
PORT_OUT_OF_RANGE: Final = "The port must be between 1024 and 65535."
FILE_NOT_READ: Final = "The {kind} file {path} is missing or can't be read."
TRIAL_IS_OFF: Final = (
    f"{CHECK_IN_TRIAL_VARIABLE} is off. This command serves only a check-in trial copy."
)
LISTENS_AT: Final = "The check-in trial listens at https://{host}:{port}"
NOT_A_ZONE: Final = (
    "{zone!r} is not a time zone name. Give one such as America/Chicago or Europe/Madrid."
)
NOT_A_SCHOOL_DAY: Final = "Run setup on the school day of the trial."
ALREADY_SET_UP: Final = "A trial is already set up there. Remove that folder to start again."
IN_THAT_FILE: Final = "The trial's passphrases are in that file."

FIXTURE_FOLDER: Final = "fixtures"
"""The folder, in the state folder, that holds the fixture set ``setup`` writes."""
SETTINGS_FILE: Final = "check-in-trial.env"
"""The settings file ``setup`` writes in the state folder, for a start to load."""
OWNER_ONLY: Final = 0o600
"""The settings file's mode from its first byte: its owner reads and writes it, no one else."""
# What a passphrase is drawn from, not a passphrase, so the lint rule does not apply.
PASSPHRASE_ALPHABET: Final = "abcdefghjkmnpqrstuvwxyz23456789"  # noqa: S105
"""What a generated passphrase is drawn from: lowercase letters and digits, without the
ones read as each other (i, l, o, 0 and 1)."""
PASSPHRASE_LENGTH: Final = 20
"""How many characters a generated passphrase has."""
REPORTED_AT: Final = time(16, 30)
"""The time of day, in the household's zone, her made-up updates carry."""
CLAIMED_AT: Final = time(8)
"""The time of day, in the household's zone, the made-up school claims carry."""
SIX: Final = "six"
"""The homework ``setup`` writes unless told otherwise: six assignments."""
TWELVE: Final = "twelve"
"""The larger homework ``setup`` writes when asked: the six and six more."""
NOT_YET: Final = "not_yet"
DONE: Final = "done"
"""Her two work statuses, as a report holds them."""

MATH: Final = "trial-math"
HISTORY: Final = "trial-history"
ENGLISH: Final = "trial-english"
SPELLING: Final = "trial-spelling"
SCIENCE: Final = "trial-science"
ART: Final = "trial-art"
MATH_NOTE: Final = "The last page is left."
"""The note her Math update carries."""
LONG_TITLE: Final = (
    "Notes on how farming, trade and writing changed daily life in the first river valley cities"
)
"""The long title among the twelve."""
COULD_NOT_KEEP: Final = "the record did not keep a turn-in answer of the trial's homework"
"""What ``setup`` raises when the record answers a made-up turn-in answer with anything but
a save: a fault of this module, not something the person can put right."""

Runner = Callable[..., None]
"""What runs the server: ``uvicorn.run``, or a stand-in that records what it was given."""
ClockFor = Callable[[ZoneInfo], Clock]
"""What gives ``setup`` a clock for the zone it was told."""


class Refused(Exception):
    """A command refused. Its one sentence is all the person is told."""


@dataclass(frozen=True)
class Work:
    """One made-up assignment of the trial's week, and her update on it."""

    assignment_id: str
    course: str
    """The class, named by its subject and nothing else."""
    title: str
    due: date | None
    assigned: date
    work: str | None = None
    """What she said about the work the school day before, or ``None`` for no update."""
    note: str | None = None
    """The note her update carries, if any."""
    turn_in: HandInState | None = None
    """What she said about turning it in the school day before, or ``None`` for no answer."""


def school_day_before(day: date) -> date:
    """The last Monday to Friday before ``day``."""
    earlier = day - timedelta(days=1)
    while not is_school_day(earlier):
        earlier -= timedelta(days=1)
    return earlier


def school_days_after(day: date, count: int) -> date:
    """The school day ``count`` school days after ``day``; ``day`` itself for none."""
    for _ in range(count):
        day += timedelta(days=1)
        while not is_school_day(day):
            day += timedelta(days=1)
    return day


def trial_week(today: date, homework: str = SIX) -> list[Work]:
    """The made-up assignments for a trial run on ``today``, a school day, with the days
    chosen as the module says: the six, and six more after them when ``homework`` is
    ``TWELVE``."""
    yesterday = school_day_before(today)

    def due(count: int) -> date:
        return school_days_after(today, count)

    six = [
        Work(
            MATH,
            "Math",
            "Fractions practice sheet",
            today,
            yesterday,
            work=NOT_YET,
            note=MATH_NOTE,
        ),
        Work(HISTORY, "History", "Bronze age timeline", due(1), yesterday),
        Work(ENGLISH, "English", "Chapter four questions", due(2), yesterday),
        Work(SPELLING, "English", "Spelling list", due(4), yesterday),
        Work(
            SCIENCE,
            "Science",
            "Plant growth notes",
            due(3),
            yesterday,
            work=DONE,
            turn_in=NEEDS_HAND_IN,
        ),
        Work(ART, "Art", "Color wheel sketch", None, yesterday),
    ]
    if homework != TWELVE:
        return six
    return [
        *six,
        Work("trial-math-2", "Math", "Fractions practice sheet 2", due(1), yesterday),
        Work("trial-history-2", "History", LONG_TITLE, due(3), yesterday),
        Work("trial-science-2", "Science", "Weather chart", due(2), yesterday),
        Work("trial-spanish", "Spanish", "Vocabulary flash cards", None, yesterday),
        Work("trial-music", "Music", "Rhythm clapping worksheet", due(1), yesterday),
        Work("trial-art-2", "Art", "Clay tile design", due(4), yesterday),
    ]


def fixture_files(week: Sequence[Work], today: date, zone: ZoneInfo) -> dict[str, object]:
    """The fixture set for ``week`` as the three files a fixture reader loads, by name: the
    assignments, one school claim agreeing with each due date, and her updates, each dated
    the school day before ``today``."""
    reported_on = school_day_before(today)
    reported_at = datetime.combine(reported_on, REPORTED_AT, tzinfo=zone)
    assignments: list[dict[str, object]] = [
        {
            "assignment_id": work.assignment_id,
            "course": work.course,
            "title": work.title,
            "due_date": None if work.due is None else work.due.isoformat(),
            "dependencies": [],
            "reported_submission_status": "not_started",
            "assigned_on": work.assigned.isoformat(),
            "kind": "HOMEWORK",
        }
        for work in week
    ]
    claims: list[dict[str, object]] = [
        {
            "assignment_id": work.assignment_id,
            "channel": "LMS",
            "asserted_value": work.due.isoformat(),
            "observed_at": datetime.combine(work.assigned, CLAIMED_AT, tzinfo=zone).isoformat(),
            "confidence": 0.9,
        }
        for work in week
        if work.due is not None
    ]
    reports: list[dict[str, object]] = [
        {
            "report_id": f"{work.assignment_id}-update",
            "assignment_id": work.assignment_id,
            "operation": "report",
            "status": work.work,
            "note": work.note,
            "reported_at": reported_at.isoformat(),
            "reported_on": reported_on.isoformat(),
        }
        for work in week
        if work.work is not None
    ]
    return {
        "assignments.json": assignments,
        "deadline_sources.json": claims,
        "student_reports.json": reports,
    }


def new_passphrase() -> str:
    """A passphrase no one chose: ``PASSPHRASE_LENGTH`` characters of ``PASSPHRASE_ALPHABET``."""
    return "".join(secrets.choice(PASSPHRASE_ALPHABET) for _ in range(PASSPHRASE_LENGTH))


def zone_named(key: str) -> ZoneInfo:
    """The time zone ``key`` names, or a refusal that says it names none."""
    try:
        if not key.strip():
            raise ZoneInfoNotFoundError(key)
        return ZoneInfo(key)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise Refused(NOT_A_ZONE.format(zone=key)) from None


def holds_anything(folder: Path) -> bool:
    """Whether ``folder`` is there with anything in it, or is there as anything but a folder
    of its own: a database, fixtures or a settings file from an earlier setup, or a sample
    week's own state."""
    if folder.is_symlink():
        return True
    if not folder.exists():
        return False
    return not folder.is_dir() or any(folder.iterdir())


def write_owner_only(path: Path, text: str) -> None:
    """Write a new file only its owner can read, with that mode from its first byte. A file
    already there is refused, never replaced."""
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, OWNER_ONLY)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def set_up(zone_key: str, address: str, clock: ClockFor = SystemClock, homework: str = SIX) -> Path:
    """Make a trial copy's state for today in the zone named, and return the settings file.

    The zone and the ``address`` reminders open are the ones given, never read from a file.
    The settings are checked by the application's own rules before anything is written, and
    they say where a sample's state lands. The fixture set is written first, the record is
    seeded from it by the function a start seeds a blank file with, each turn-in answer of
    the homework is kept through the record's own writer, dated like her updates, and the
    settings file is written last. ``homework`` is ``SIX`` or ``TWELVE``. Everything written
    is under the state folder. A weekend, a zone that is none, an address that is not an
    https one, and a folder that holds anything are refused with nothing written.
    """
    zone = zone_named(zone_key)
    household = clock(zone)
    today = household.today()
    if not is_school_day(today):
        raise Refused(NOT_A_SCHOOL_DAY)
    student = new_passphrase()
    parent = new_passphrase()
    while parent == student:
        parent = new_passphrase()
    values = {
        SAMPLE_VARIABLE: "1",
        CHECK_IN_TRIAL_VARIABLE: "1",
        STUDENT_PASSPHRASE_VARIABLE: student,
        PARENT_PASSPHRASE_VARIABLE: parent,
        TIMEZONE_VARIABLE: zone_key,
        CHECK_IN_PUSH_VARIABLE: CHECK_IN_STAND_IN,
        CHECK_IN_ADDRESS_VARIABLE: address.strip(),
    }
    try:
        settings = Settings.from_environment(values)
    except ValueError as error:
        raise Refused(str(error)) from None
    folder = settings.sample_state_path
    if folder is None or holds_anything(folder):
        raise Refused(ALREADY_SET_UP)
    fixtures = folder / FIXTURE_FOLDER
    fixtures.mkdir(parents=True)
    week = trial_week(today, homework)
    for name, rows in fixture_files(week, today, zone).items():
        (fixtures / name).write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    source = FixtureSource(fixtures)
    store = ProjectStateStore.initialize(
        settings.database_path, household, seed=lambda: read_whole(source)
    )
    reported_on = school_day_before(today)
    try:
        for work in week:
            if work.turn_in is None:
                continue
            kept = store.record_hand_in(
                work.assignment_id,
                work.turn_in,
                None,
                None,
                expected_head=None,
                now=datetime.combine(reported_on, REPORTED_AT, tzinfo=zone),
                today=reported_on,
            )
            if not isinstance(kept, HandInSaved):
                raise RuntimeError(COULD_NOT_KEEP)
    finally:
        store.close()
    path = folder / SETTINGS_FILE
    lines = [f"{name}={value}" for name, value in values.items()]
    lines.append(
        f"# {CHECK_IN_CONTACT_VARIABLE} is needed only for a real send: "
        "a contact that starts mailto: or https:"
    )
    write_owner_only(path, "\n".join(lines) + "\n")
    return path


def readable_file(path: Path, kind: str) -> str:
    """``path`` as the server is given it, or a refusal when it isn't a file this process
    can read."""
    if not (path.is_file() and os.access(path, os.R_OK)):
        raise Refused(FILE_NOT_READ.format(kind=kind, path=path))
    return str(path)


def serve(
    cert: Path,
    key: Path,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    runner: Runner = uvicorn.run,
    environ: Mapping[str, str] | None = None,
) -> None:
    """Serve a check-in trial copy over TLS through ``runner``, after every refusal.

    Checked in this order, each a refusal before the application is imported: the port,
    the certificate and key files, then the settings read from ``environ``, the process's
    own unless given, whose own sentence is shown when they refuse and which must have the
    check-in trial on. The server runs in this process, one worker, never reloading, with
    proxy headers off and no address trusted to forward for another.
    """
    if port == HOUSEHOLD_PORT:
        raise Refused(PORT_IS_THE_HOUSEHOLDS)
    if not LOWEST_PORT <= port <= HIGHEST_PORT:
        raise Refused(PORT_OUT_OF_RANGE)
    certfile = readable_file(cert, "certificate")
    keyfile = readable_file(key, "key")
    try:
        settings = Settings.from_environment(environ)
    except ValueError as error:
        raise Refused(str(error)) from None
    if not settings.check_in_trial:
        raise Refused(TRIAL_IS_OFF)
    sys.stdout.write(LISTENS_AT.format(host=host, port=port) + "\n")
    sys.stdout.flush()
    runner(
        APPLICATION,
        host=host,
        port=port,
        ssl_certfile=certfile,
        ssl_keyfile=keyfile,
        proxy_headers=False,
        forwarded_allow_ips=[],
        reload=False,
        workers=1,
    )


def command_line() -> argparse.ArgumentParser:
    """The two commands and their options."""
    parser = argparse.ArgumentParser(
        prog="python -m blossom.check_in_trial",
        description="Set up and serve a check-in trial copy.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serving = commands.add_parser("serve", help="serve the trial copy over TLS")
    serving.add_argument("--cert", type=Path, required=True, help="the certificate file")
    serving.add_argument("--key", type=Path, required=True, help="the certificate's key file")
    serving.add_argument("--host", default=DEFAULT_HOST, help="where to listen")
    serving.add_argument("--port", type=int, default=DEFAULT_PORT, help="the port, never 8000")
    setting_up = commands.add_parser("setup", help="make the trial copy's state for today")
    setting_up.add_argument(
        "--zone", required=True, help="the household's time zone, such as America/Chicago"
    )
    setting_up.add_argument(
        "--address",
        required=True,
        help="the https address reminders open, such as https://blossom.example:8001",
    )
    setting_up.add_argument(
        "--homework",
        choices=(SIX, TWELVE),
        default=SIX,
        help="how much made-up homework to write: six assignments, or twelve",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    runner: Runner = uvicorn.run,
    clock: ClockFor = SystemClock,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run one command and return the exit status: 0, or 2 with one sentence on the error
    stream when it refused. ``runner``, ``clock`` and ``environ`` stand in for the server,
    the real clock and the process's environment."""
    given = command_line().parse_args(argv)
    try:
        if given.command == "serve":
            serve(given.cert, given.key, given.host, given.port, runner=runner, environ=environ)
        else:
            path = set_up(given.zone, given.address, clock, given.homework)
            sys.stdout.write(f"{path}\n{IN_THAT_FILE}\n")
    except Refused as refused:
        sys.stderr.write(f"{refused}\n")
        return REFUSED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
