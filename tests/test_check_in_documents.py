# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for what the household guide and the example settings file say about the homework
check-in: its settings, its schedule, the lines a server logs, and the procedures around the
restore mark. They check order and place, not mention: each procedure is read as numbered
steps under its own heading. No test here builds an application."""

import contextlib
import io
import itertools
import os
import pathlib
import re
import stat
import subprocess
import sys
import types
from typing import BinaryIO, Final

import pytest

from blossom import check_in_schedule as schedule

ROOT: Final = pathlib.Path(__file__).resolve().parent.parent
GUIDE: Final = ROOT / "docs" / "development.md"
"""The household guide, in the repository."""
EXAMPLE: Final = ROOT / ".env.example"
"""The example settings file, in the repository."""

HELD: Final[str] = "check-in reminders are held because the launch mode is missing or unrecognized"
"""The one line a start writes when its launch mode is missing, blank or another word."""
ROLLBACK: Final = "Upgrading and rolling back"
IMPORT_RECORDS: Final = "Blossom couldn't start: saved import records"
TEST_COPY: Final = "Testing on a copy of the household"
CHECK_IN: Final = "The homework check-in"
MARK: Final = "The check-in's restore mark"
SHELL_SIGNAL: Final = "printf 'restored\\n' > "
"""What writes the short restore signal by hand in a shell."""
POWERSHELL_SIGNAL: Final = re.compile(
    r'WriteAllText\("\$PWD\\[\w.-]*check-in\.mark", "restored`n"\)'
)
"""What writes it in PowerShell, for a mark of any database name."""
SAVED_SIGNAL: Final = (
    "import fcntl, os, sys; n = 'check-in.mark'; "
    "full = fcntl.F_FULLFSYNC if sys.platform == 'darwin' else None; "
    "save = lambda x: os.fsync(x) if full is None else fcntl.fcntl(x, full); "
    "f = open(n, 'wb'); f.write(b'restored\\n'); f.flush(); save(f); f.close(); "
    "d = os.open('.', os.O_RDONLY); save(d); os.close(d); print(os.getcwd()); print('saved')"
)
"""What a restore hands to Python on macOS or Linux: the signal is written, it and its
folder are flushed to the disk and closed, and only then is it said to be saved. macOS must
have the full flush, which empties the drive's own cache too."""
WINDOWS_SAVED_SIGNAL: Final = (
    "import os; n = 'check-in.mark'; f = open(n, 'wb'); f.write(b'restored\\n'); f.flush(); "
    "os.fsync(f); f.close(); print(os.getcwd()); print('saved')"
)
"""What it hands to Python on Windows, where a folder cannot be flushed."""
REFUSAL_WORDS: Final = (
    "mark-unsafe",
    "mark-unreadable",
    "database-missing",
    "counter-unreadable",
    "counter-exhausted",
    "name-reserved",
    "restore-waiting-on-counter",
)
"""Every word a refused start can carry in its recovery line."""
RECOVERY_LINES: Final = (
    "check-in recovery YYYY-MM-DD: suspended <event>",
    "check-in recovery YYYY-MM-DD: on record <event>",
    "check-in recovery: none on record",
    "check-in recovery YYYY-MM-DD: not completed: <label>",
    "check-in recovery YYYY-MM-DD: outcome unknown: <label>",
    "check-in recovery YYYY-MM-DD: start refused: <word>",
    "check-in recovery: mark not repaired: <label>",
    "check-in recovery: suspension not flushed: <label>",
)
"""The forms of the recovery lines, as both documents write them."""
TOUCHES: Final = re.compile(
    r"\b(delete|deleting|move|moving|edit|editing|overwrite|overwriting|remove|removing"
    r"|write over|writes over|take away|takes away|relocate|relocates)\b",
    re.IGNORECASE,
)
"""Words that would tell a reader to change a file."""
TOUCHES_A_MARK: Final = re.compile(
    TOUCHES.pattern + r"[^.;:]{0,60}?\b(mark|marks|signal|signals|temporary files?)\b",
    re.IGNORECASE,
)
"""Such a word with a mark, a signal or a temporary file as what it changes."""
FORBIDS: Final = ("Do not ", "Never ", "No step here ")
"""How a sentence that names such a change may begin: by ruling it out."""


def flat(text: str) -> str:
    """``text`` with every run of white space as one space."""
    return " ".join(text.split())


def guide() -> str:
    """The household guide's text."""
    return GUIDE.read_text(encoding="utf-8")


def example() -> str:
    """The example settings file as its comments read: one line of text, the marks of a
    comment taken off."""
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    return flat(" ".join(line.removeprefix("#") for line in lines))


def part(heading: str) -> str:
    """The guide's part under ``heading``, up to the next heading as deep or less deep."""
    text = guide()
    found = re.search(rf"^(#+) {re.escape(heading)}\n", text, re.MULTILINE)
    assert found is not None, f"the guide has no part named {heading!r}"
    rest = text[found.end() :]
    end = re.search(rf"^#{{1,{len(found.group(1))}}} ", rest, re.MULTILINE)
    return rest if end is None else rest[: end.start()]


def procedures(text: str) -> list[list[str]]:
    """Each numbered list in ``text`` as its steps, in order, each step as one line."""
    lists: list[list[str]] = []
    steps: list[str] = []
    for line in text.splitlines():
        if re.match(r"\d+\. ", line):
            steps.append(line)
        elif steps and (not line.strip() or line.startswith("   ")):
            steps[-1] += "\n" + line
        elif steps:
            lists.append([flat(step) for step in steps])
            steps = []
    if steps:
        lists.append([flat(step) for step in steps])
    return lists


def procedure(heading: str, first: str) -> list[str]:
    """The one numbered list under ``heading`` whose first step begins with ``first``."""
    found = [steps for steps in procedures(part(heading)) if steps[0].startswith(f"1. {first}")]
    assert len(found) == 1, f"{heading!r} has {len(found)} procedures that begin {first!r}"
    return found[0]


def signals(step: str) -> bool:
    """Whether ``step`` is a signal step: it gives both commands that write the signal, or
    both that also confirm that it is on the disk."""
    return (SHELL_SIGNAL in step and POWERSHELL_SIGNAL.search(step) is not None) or (
        SAVED_SIGNAL in step and WINDOWS_SAVED_SIGNAL in step
    )


def in_order(text: str, *said: str) -> bool:
    """Whether every phrase of ``said`` is in ``text``, each after the one before it."""
    at = 0
    for phrase in said:
        found = text.find(phrase, at)
        if found < 0:
            return False
        at = found + len(phrase)
    return True


def sentences(text: str) -> list[str]:
    """``text`` as sentences, with tables read cell by cell and fenced commands left out."""
    prose = re.sub(r"```.*?```", " ", text, flags=re.DOTALL).replace("|", ". ")
    return [said.strip() for said in re.split(r"(?<=[.:;])\s+", flat(prose)) if said.strip()]


RESTORE_STEPS: Final = (
    "1. Stop Blossom",
    "2. Preserve the current",
    "3. Stage the complete backup",
    "4. Write the restore signal",
    "5. Put the staged backup in place",
    "6. Verify the replacement",
    "7. Start Blossom",
)
"""How each step of putting a database back from a backup begins, in order."""


def restore_is_in_order(steps: list[str]) -> bool:
    """Whether ``steps`` are the restore's seven, in order, the signal written in the fourth
    step and in no other."""
    return (
        len(steps) == len(RESTORE_STEPS)
        and all(step.startswith(lead) for step, lead in zip(steps, RESTORE_STEPS, strict=True))
        and [number for number, step in enumerate(steps, 1) if signals(step)] == [4]
    )


def test_a_restore_by_hand_writes_the_signal_before_the_backup_is_put_in_place() -> None:
    """Stop, preserve, stage and verify, signal, replace, verify, start: a guide that moved
    the signal step after the replacement would be refused here. So would one whose restore,
    resumed after Blossom ran in between, did not repeat both checks before the new signal."""
    steps = procedure(ROLLBACK, "Stop Blossom, and keep")
    moved = [*steps[:3], steps[4].replace("5.", "4."), steps[3].replace("4.", "5."), *steps[5:]]

    assert restore_is_in_order(steps)
    assert not restore_is_in_order(moved)
    assert "`check-in.mark`" in steps[3]
    assert in_order(
        flat(part(ROLLBACK)),
        "7. Start Blossom.",
        "If Blossom ran during an interrupted restore, stop it, prevent automatic restarts and "
        "repeat both checks in step 1 before resuming.",
        "If anyone may have saved homework while it ran, stop before replacing the database: "
        "preserve that newer work separately before deciding how to continue, and keep the "
        "copy from step 2 as it is.",
        "If both checks pass and the backup still needs to be put in place, write the signal "
        "again at step 4 because that start may have used the first one.",
        "the enrolled device is removed, one evening has no reminder",
        "She turns reminders on again herself",
    )


MARK_CHECK: Final = "find check-in.mark -prune -type f -links 1"
"""What the restore's first step runs on macOS or Linux to look at the mark path."""
WINDOWS_MARK_CHECK: Final = (
    "import os, stat; n = 'check-in.mark'; "
    "s = os.lstat(n) if n.lower() in map(str.lower, os.listdir()) else None; "
    "print(os.getcwd()); "
    "print('absent' if s is None else 'plain' if stat.S_ISREG(s.st_mode) and s.st_nlink == 1 "
    "and not s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT else 'STOP')"
)
"""What it hands to Python on Windows."""
FIRST_STEP: Final = (
    "1. Stop Blossom, and keep anything that restarts it on its own from doing so until the "
    "last step. Make the check at the start of this part, and go on only if it finds nothing. "
    "Then check the mark path of step 4: if a link is there, the signal would be written into "
    "another file. From the database's folder, with the mark's own name if the database is not "
    "called `blossom.sqlite3`, and the name only, with no folder in front of it, on macOS or "
    f"Linux: ```bash {MARK_CHECK} ``` Go on only if it "
    "prints the name and nothing else, or says that there is no such file. In Windows "
    "PowerShell, again with the mark's name only and no folder in front of it, and with "
    "Blossom's own folder in place of `C:\\blossom`: ```powershell & "
    f'"C:\\blossom\\.venv\\Scripts\\python.exe" -c "{WINDOWS_MARK_CHECK}" ``` Go on only if it '
    "prints the database's folder and then `plain` or `absent`. With no answer, an error, "
    "`STOP` or anything else, or if you are not sure, stop there and leave every file as it is."
)
"""The restore's first step whole: both commands and the rule each is read by."""
FOURTH_STEP: Final = (
    "with the same name as in step 1 and Blossom's own folder in place of `C:\\blossom` or "
    "`$HOME/blossom`, in Windows PowerShell: ```powershell & "
    f'"C:\\blossom\\.venv\\Scripts\\python.exe" -c "{WINDOWS_SAVED_SIGNAL}" ``` On macOS or '
    f'Linux: ```bash "$HOME/blossom/.venv/bin/python" -c "{SAVED_SIGNAL}" ``` Go on only if it '
    "prints the database's folder and then `saved`, which it says only once the system has "
    "confirmed that the signal is on the disk. Without that, a power cut could bring back the "
    "old mark beside the restored database. With no answer, an error or anything else, or if "
    "you are not sure, stop there: do not put the backup in place, do not start Blossom, and "
    "leave every file as it is."
)
"""How the restore's fourth step ends: both commands and the rule they are read by."""
FULL_FLUSH: Final = 51
"""What macOS calls ``F_FULLFSYNC``."""
REPARSE_POINT: Final = 0x400
"""The attribute Windows reports for a link, dangling or not."""
MARK_PATHS: Final = [
    ("nothing", True),
    ("plain file", True),
    ("symbolic link", False),
    ("hard link", False),
    ("dangling link", False),
]
"""What can be at the mark path, and whether the restore may go on."""
posix_only = pytest.mark.skipif(os.name == "nt", reason="links are made as POSIX makes them")


def put_at_the_mark(folder: pathlib.Path, there: str) -> None:
    """Another file with made-up notes in ``folder``, and ``there`` at the mark path."""
    mark, notes = folder / "check-in.mark", folder / "notes"
    notes.write_bytes(b"made-up notes\n")
    if there == "plain file":
        mark.write_bytes(b"5\n")
    elif there == "symbolic link":
        mark.symlink_to(notes)
    elif there == "hard link":
        os.link(notes, mark)
    elif there == "dangling link":
        mark.symlink_to(folder / "nowhere")


def shell_goes_on(said: str, error: str) -> bool:
    """The guide's rule for what the check prints on macOS or Linux. Linux puts the name in
    quotes when it says that there is no such file."""
    if error:
        missing = r"find: '?check-in\.mark'?: No such file or directory\n"
        return not said and re.fullmatch(missing, error) is not None
    return said == "check-in.mark\n"


def windows_goes_on(folder: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> bool:
    """The guide's rule for what the Windows check prints, run here in ``folder``, which is
    the working folder. An error stops the restore."""
    try:
        exec(WINDOWS_MARK_CHECK, {})  # noqa: S102  the literal above, not the guide's text
    except (OSError, AttributeError):
        return False
    return capsys.readouterr().out in {f"{folder}\n{word}\n" for word in ("plain", "absent")}


def test_the_restores_first_step_is_the_two_checks_and_their_rules_word_for_word() -> None:
    """The commands the tests below run are the guide's, whole, with nothing added."""
    assert procedure(ROLLBACK, "Stop Blossom, and keep")[0] == FIRST_STEP
    for said, error in (
        ("", ""),
        ("", "find: check-in.mark: Permission denied\n"),
        ("check-in.mark\n", "find: made up\n"),
    ):
        assert not shell_goes_on(said, error)


NAME_RULE: Final = (
    "Before step 1, look at the database's file name. Use the database's actual file name "
    "throughout. In steps 2 and 5, `blossom.sqlite3` stands for that name. In steps 1 and 4, "
    "use the corresponding mark name from the table. On macOS, Linux and Windows alike, the "
    "commands below are only for a name that begins with a letter from A to Z or a digit and "
    "holds nothing but those letters, large or small, digits, `.`, `_` and `-`, as "
    "`blossom.sqlite3` does. With any other character in it, such as a space, a quotation mark "
    "or the dollar sign in `family$SEMESTER.sqlite3`, a command could act on another file and "
    "still say `saved`. If the name has one, or you are not sure, stop here: run none of the "
    "commands, and leave every file as it is. Do not rename the database or leave characters "
    "out of its name to go on. What comes next is a separate decision."
)
"""What the restore says about the database's name before its first step."""


def name_goes_on(name: str) -> bool:
    """The guide's rule for a database's file name."""
    return re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) is not None


def test_the_restore_looks_at_the_databases_name_before_any_check_or_move() -> None:
    assert f"{NAME_RULE} 1. Stop Blossom, and keep" in flat(part(ROLLBACK))
    refused = " $`\"'\\%!;&|<>()*?[]{}#~=,:/\n\u00e9"
    assert not [mark for mark in refused if name_goes_on(f"family{mark}.sqlite3")]
    assert not name_goes_on("")
    assert not name_goes_on("-family.sqlite3")


@posix_only
@pytest.mark.parametrize(
    ("name", "goes_on"),
    [("family.sqlite3", True), ("2026_Family-b.db", True), ("family$SEMESTER.sqlite3", False)],
)
def test_the_restores_commands_keep_to_the_mark_of_every_name_the_guide_allows(
    tmp_path: pathlib.Path, name: str, *, goes_on: bool
) -> None:
    """Each command is run in a shell with the mark's own name in place. A name the guide
    allows is written and found as it is. A dollar sign sends the signal to another file,
    which is why the guide stops before the first command. PowerShell is not run here: the
    Windows command runs in the same shell."""
    mark = f"{name}.check-in.mark"
    for command in (
        f'"{sys.executable}" -c "{SAVED_SIGNAL}"',
        f'"{sys.executable}" -c "{WINDOWS_SAVED_SIGNAL}"',
        MARK_CHECK,
    ):
        ran = subprocess.run(  # noqa: S603  a literal above, in a temporary folder
            ["/bin/sh", "-c", command.replace("check-in.mark", mark)],
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert ran.returncode == 0
        assert ran.stdout.endswith(f"{mark}\n" if goes_on and command == MARK_CHECK else "\n")

    assert name_goes_on(name) is goes_on
    assert (os.listdir(tmp_path) == [mark]) is goes_on


def test_the_restores_fourth_step_goes_on_only_once_the_signal_is_said_to_be_saved() -> None:
    assert procedure(ROLLBACK, "Stop Blossom, and keep")[3].endswith(FOURTH_STEP)


class ClosesBadly(io.BufferedWriter):
    """A file whose first close fails once it is closed, as a late write error does."""

    def close(self) -> None:
        last = not self.closed
        super().close()
        if last:
            raise OSError(5, "made up")


@posix_only
@pytest.mark.parametrize(
    ("system", "fails_at"),
    [
        *itertools.product(
            ("macOS", "Linux"),
            ("nothing", "file flush", "file close", "folder flush", "folder close"),
        ),
        ("macOS", "no full flush"),
        *itertools.product(("Windows",), ("nothing", "file flush", "file close")),
    ],
)
def test_the_signal_is_said_to_be_saved_only_after_every_flush_and_close_has_succeeded(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    system: str,
    fails_at: str,
) -> None:
    """The systems are modeled, and the files are real. The whole signal is in the file at
    its flush, macOS uses the full flush and never the ordinary one, and any failure says
    nothing, so the backup is not put in place. A macOS without the full flush stops with
    the old mark as it was."""
    mark = tmp_path / "check-in.mark"
    mark.write_bytes(b"5\n")
    done: list[str] = []
    real_close = os.close

    def did(step: str) -> None:
        done.append(step)
        assert mark.read_bytes() == b"restored\n"
        assert capsys.readouterr().out == ""
        if step == fails_at:
            raise OSError(5, "made up")

    def flush(what: int | BinaryIO) -> None:
        number = what if isinstance(what, int) else what.fileno()
        did("folder flush" if stat.S_ISDIR(os.fstat(number).st_mode) else "file flush")

    def ordinary(what: int | BinaryIO) -> None:
        assert system != "macOS"
        flush(what)

    def full(what: int | BinaryIO, asked: int) -> None:
        assert (system, asked) == ("macOS", FULL_FLUSH)
        flush(what)

    def opened(name: str, mode: str) -> BinaryIO:
        kind = ClosesBadly if fails_at == "file close" else io.BufferedWriter
        return kind(io.FileIO(name, mode))

    def closed(number: int) -> None:
        real_close(number)
        did("folder close")

    monkeypatch.chdir(tmp_path)
    fails = fails_at != "nothing"
    with monkeypatch.context() as modeled:
        modeled.setattr(sys, "platform", {"macOS": "darwin", "Linux": "linux"}.get(system, "win32"))
        modeled.setattr("fcntl.F_FULLFSYNC", FULL_FLUSH, raising=False)
        if fails_at == "no full flush":
            modeled.delattr("fcntl.F_FULLFSYNC")
        modeled.setattr("fcntl.fcntl", full)
        modeled.setattr(os, "fsync", ordinary)
        modeled.setattr(os, "close", closed)
        with pytest.raises((OSError, AttributeError)) if fails else contextlib.nullcontext():
            exec(  # noqa: S102  a literal above, not the guide's text
                WINDOWS_SAVED_SIGNAL if system == "Windows" else SAVED_SIGNAL, {"open": opened}
            )

    steps = ["file flush", "folder flush", "folder close"][: 1 if system == "Windows" else 3]
    reached = {"no full flush": 0, "file flush": 1, "file close": 1, "folder flush": 2}
    assert done == steps[: reached.get(fails_at, len(steps))]
    assert capsys.readouterr().out == ("" if fails else f"{os.path.realpath(tmp_path)}\nsaved\n")
    assert mark.read_bytes() == (b"5\n" if fails_at == "no full flush" else b"restored\n")


@posix_only
@pytest.mark.parametrize(("there", "goes_on"), MARK_PATHS)
def test_the_restores_own_commands_never_write_through_a_link_at_the_mark_path(
    tmp_path: pathlib.Path, there: str, *, goes_on: bool
) -> None:
    """The check and the signal are run in order, by the guide's rule for going on. A link
    of any kind stops the restore with the other file as it was and nothing made; a missing
    mark and a plain one end as the signal."""
    signal = f'"{sys.executable}" -c "{SAVED_SIGNAL}"'
    put_at_the_mark(tmp_path, there)
    before = sorted(os.listdir(tmp_path))

    def run(command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603  a literal above, in a temporary folder
            ["/bin/sh", "-c", command],
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            capture_output=True,
            text=True,
            check=False,
        )

    looked = run(MARK_CHECK)
    passed = shell_goes_on(looked.stdout, looked.stderr)
    if passed:
        written = run(signal)
        assert written.returncode == 0
        assert written.stdout == f"{os.path.realpath(tmp_path)}\nsaved\n"

    assert passed is goes_on
    assert (tmp_path / "notes").read_bytes() == b"made-up notes\n"
    if goes_on:
        assert (tmp_path / "check-in.mark").read_bytes() == b"restored\n"
    else:
        assert sorted(os.listdir(tmp_path)) == before


@posix_only
@pytest.mark.parametrize(
    ("there", "goes_on"),
    [
        *MARK_PATHS,
        ("no link count", False),
        ("a link count of zero", False),
        ("a reparse point", False),
        ("no attributes", False),
        ("an error", False),
    ],
)
def test_the_windows_check_goes_on_only_with_proof_of_one_plain_file_or_of_none(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    there: str,
    *,
    goes_on: bool,
) -> None:
    """Windows is modeled: the files are real, and the attributes only it reports are added.
    A link, a count that is missing or not one, a reparse point, missing attributes and a
    failed look each stop the restore, and the check itself changes nothing."""
    real = pathlib.Path(os.path.realpath(tmp_path))
    put_at_the_mark(real, there if (there, goes_on) in MARK_PATHS else "plain file")
    before = sorted(os.listdir(real))
    real_lstat = os.lstat

    def looked(path: str) -> types.SimpleNamespace:
        if there == "an error":
            raise PermissionError(13, "made up")
        status = real_lstat(path)
        linked = stat.S_ISLNK(status.st_mode) or there == "a reparse point"
        found = types.SimpleNamespace(
            st_mode=status.st_mode,
            st_nlink=0 if there == "a link count of zero" else status.st_nlink,
            st_file_attributes=REPARSE_POINT if linked else 0,
        )
        if there == "no link count":
            del found.st_nlink
        if there == "no attributes":
            del found.st_file_attributes
        return found

    monkeypatch.chdir(real)
    with monkeypatch.context() as windows:
        windows.setattr(os, "lstat", looked)
        passed = windows_goes_on(real, capsys)

    assert passed is goes_on
    assert sorted(os.listdir(real)) == before
    assert (real / "notes").read_bytes() == b"made-up notes\n"


def test_the_import_records_part_sends_the_reader_to_the_restore_in_its_order() -> None:
    step = procedure(IMPORT_RECORDS, "Leave Blossom stopped")[2]

    assert in_order(
        step,
        "[Upgrading and rolling back](#upgrading-and-rolling-back)",
        "with Blossom stopped",
        "preserve the refused file",
        "stage and verify that backup",
        "write the check-in's restore signal",
        "put the backup in place",
        "verify it",
        "start the version that ran before the upgrade",
    )
    assert not signals(step)


def test_a_test_copy_never_takes_a_mark_and_is_signaled_after_the_copy_is_made() -> None:
    steps = procedure(TEST_COPY, "Stop Blossom")

    assert [number for number, step in enumerate(steps, 1) if signals(step)] == [3]
    assert "Copy `blossom.sqlite3` and `checkpoints.sqlite3` into a new folder" in steps[1]
    assert "Never copy a mark file" in steps[1]
    assert "after the copy is made and before its first start" in steps[2]
    assert steps[-1].startswith("6. Start it on a port other than the household's")
    assert "is suspended at its first start with the check-in on" in flat(part(TEST_COPY))


def test_renaming_a_database_stops_on_any_name_that_is_taken() -> None:
    """The rename keeps to unused names. On a name that is taken it stops until a person has
    verified whose files they are and that their set is retired, and no step of it changes a
    mark or a temporary file found at the destination."""
    steps = procedure(MARK, "Stop Blossom")
    after = flat(part(MARK)).split(steps[-1], 1)[1]

    assert [step[:2] for step in steps] == ["1.", "2.", "3.", "4.", "5."]
    assert in_order(
        steps[1],
        "the three names",
        "its new file name, the mark name and the temporary name",
        "If any of the three is taken, stop here",
    )
    assert [number for number, step in enumerate(steps, 1) if signals(step)] == [4]
    assert in_order(steps[3], "Either give the old mark the new mark name", "new, unused mark path")
    assert in_order(
        after,
        "If any of the three names is taken, the procedure stops.",
        "Find out whose files they are",
        "its temporary file included, is retired",
        "Only then can a recovery go on",
        "No step here writes over, takes away or relocates a mark or a temporary file",
        "live or not yet identified",
    )
    assert not [step for step in steps if "taken" in step and TOUCHES.search(step)]


def test_the_signal_step_is_in_three_procedures_and_nowhere_else() -> None:
    """Putting a database back, making a test copy, and renaming onto unused names. Outside
    those three numbered steps neither document gives a command that writes the signal, and
    no sentence about the check-in tells the reader to change a mark, a signal or a
    temporary file."""
    text = guide()
    three = (
        procedure(ROLLBACK, "Stop Blossom, and keep")[3],
        procedure(TEST_COPY, "Stop Blossom")[2],
        procedure(MARK, "Stop Blossom")[3],
    )

    assert all(signals(step) for step in three)
    assert text.count(SAVED_SIGNAL) == text.count(WINDOWS_SAVED_SIGNAL) == 1
    assert text.count(r"b'restored\n'") == len((SAVED_SIGNAL, WINDOWS_SAVED_SIGNAL))
    assert text.count(SHELL_SIGNAL) == len(three) - 1
    assert len(POWERSHELL_SIGNAL.findall(text)) == len(three) - 1
    assert text.count("restored`n") == len(three) - 1
    assert "restored`n" not in EXAMPLE.read_text(encoding="utf-8")
    assert "printf" not in EXAMPLE.read_text(encoding="utf-8")
    assert "The signal step belongs to three procedures and no other" in flat(part(MARK))

    telling = [
        said
        for heading in (ROLLBACK, IMPORT_RECORDS, TEST_COPY, CHECK_IN, MARK)
        for said in sentences(part(heading))
        if TOUCHES_A_MARK.search(said) and not said.startswith(FORBIDS)
    ]
    assert telling == []


def test_no_refusal_sends_the_reader_to_a_signal_step() -> None:
    """Each word a refused start can log has its row, and what the row says to do never
    names writing the signal."""
    rows = {
        cells[0].strip("` "): cells[2]
        for cells in (
            [cell.strip() for cell in line.strip("|").split("|")]
            for line in part(MARK).splitlines()
            if line.startswith("| `")
        )
        if re.fullmatch(r"`[a-z-]+`", cells[0]) and len(cells) == len(("word", "found", "to do"))
    }

    assert sorted(rows) == sorted(REFUSAL_WORDS)
    for word, to_do in rows.items():
        assert "restored" not in to_do, word
        assert "write the" not in to_do.lower(), word
        assert "restore signal" not in to_do.lower(), word
    assert in_order(
        rows["restore-waiting-on-counter"],
        "Use the procedure below for homework access.",
        "Do not edit, delete or move the mark or the signal.",
        "Do not restore an older database to repair a counter or a mark.",
        "Recovering the counter needs a separately reviewed procedure",
    )


def test_the_restore_mark_part_says_how_homework_is_reached_while_the_check_in_cannot_start() -> (
    None
):
    """Both switches off on a verified whole household, with the three sentences that keep a
    reader from the three wrong repairs, the evening held, what a full counter blocks, and
    no step that recovers a counter."""
    text = flat(part(MARK))
    steps = procedure(MARK, "Confirm that the set is complete and healthy")

    assert in_order(
        steps[1], "Take `BLOSSOM_CHECK_IN` and `BLOSSOM_CHECK_IN_TRIAL` out", "both are off"
    )
    assert steps[2].startswith("3. Check the settings file and start Blossom.")
    assert in_order(
        text,
        steps[2],
        "Returning to stand-in is not enough",
        "Do not touch the mark files while the check-in is off",
        "Never restore an older database to repair a mark.",
        "still happens, once, at the next start with the check-in on",
    )
    assert (
        "The evening held is the household day of the first such start that completes the "
        "suspension." in text
    )
    assert in_order(
        text,
        "If it ever runs out, turning reminders on is refused",
        "`a check-in enrollment was refused: CounterExhausted`",
        "the scheduled reminder is not handed over",
        "Stop, a parent's Turn off and the removal of a device",
        "A test message from the enrolled device is still sent",
        "that is a real message",
        "turn both switches off",
    )
    assert "| `blossom.sqlite3` | `check-in.mark` | `check-in.mark.tmp` |" in part(MARK)
    assert "`family.sqlite3.check-in.mark` | `family.sqlite3.check-in.mark.tmp` |" in part(MARK)
    assert "never part of a backup" in text
    assert not [
        step for steps in procedures(part(MARK)) for step in steps if "counter" in step.lower()
    ]


def test_the_guide_describes_the_settings_the_schedule_and_what_a_held_start_does() -> None:
    """The three settings, the launch mode that is never a line of the settings file, the
    schedule, the HTTPS note, both switches off, turning reminders on again, and the
    upgrade note."""
    text = flat(part(CHECK_IN))

    for variable in (
        "BLOSSOM_CHECK_IN_SEND",
        "BLOSSOM_CHECK_IN_CONTACT",
        "BLOSSOM_CHECK_IN_DAYS_OFF",
        "BLOSSOM_CHECK_IN_LAUNCH",
        "BLOSSOM_CHECK_IN_ADDRESS",
    ):
        assert f"`{variable}`" in text, variable
    assert "check-in data a database already holds stays exactly as it is" in text
    assert "It is checked exactly when it is read" in text
    assert in_order(
        text,
        "`BLOSSOM_CHECK_IN_LAUNCH` is never a line of the settings file",
        f"logs, once, `{HELD}`",
        "a `private-check` start says nothing about the launch mode",
        "make no schedule and hand every message to the stand-in",
        "They still check the restore mark when they start",
        "can hold an evening, remove the enrolled device and raise the counter",
    )
    assert in_order(
        text,
        "at 5:30 PM in the household's time zone",
        "catches up until 6:30 PM",
        "drop it at 7 PM",
        "when a phone shows a message is outside what the server decides",
        "A day has at most two hand-overs",
        "at least five minutes later and before the 6:30 PM close of that same evening",
    )
    assert in_order(text, "served over HTTPS", "it ends TLS itself", "A certificate warning")
    assert "She turns reminders on again herself" in text
    assert in_order(
        flat(part(ROLLBACK)),
        "on a database whose check-in tables an older version made, suspends reminders once",
        "A database that holds no check-in tables is set up without a suspension",
        "take the check-in's settings out of the settings file as a group",
        "The signal stays in place, unread",
    )


@pytest.mark.parametrize("line", RECOVERY_LINES)
def test_both_documents_give_each_recovery_line_in_its_form(line: str) -> None:
    assert line in example()
    assert line in flat(guide()).replace("`", "")


def test_the_evening_lines_are_listed_apart_from_recovery_and_hold_no_restored() -> None:
    """The evening's closed list has no outcome for a restore: a suspension is a recovery
    line. Every refusal word is in both documents, and neither says that a fresh install or a
    single press brings reminders back on a phone."""
    said = example()
    evening = said.split('"check-in reminder YYYY-MM-DD:" and one of:', 1)[1].split(
        "Each start with the check-in on also logs", 1
    )[0]

    assert evening.rstrip().endswith("window missed, failed: <error class name>.")
    assert "restored" not in evening
    for word in REFUSAL_WORDS:
        assert word in said, word
        assert f"`{word}`" in part(MARK), word
    parts = " ".join(part(heading) for heading in (ROLLBACK, TEST_COPY, CHECK_IN, MARK))
    for text in (said.lower(), flat(parts).lower()):
        assert "reinstall" not in text
        assert "one press" not in text
        assert "home screen app" not in text


def test_the_example_quotes_the_held_line_and_has_no_launch_line() -> None:
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()

    assert f'# "{HELD}".' in lines
    assert "the launch mode was not given" not in example()
    assert not [line for line in lines if line.lstrip("# ").startswith("BLOSSOM_CHECK_IN_LAUNCH=")]
    assert "BLOSSOM_CHECK_IN_LAUNCH is not a line of this file." in example()


def test_the_documents_quote_the_held_line_as_the_schedule_has_it() -> None:
    """The constant a start logs and the text both documents quote are one sentence."""
    assert schedule.HELD_LINE == HELD


COMPANIONS: Final = "Check for SQLite's own files before a database is copied, moved or renamed."
"""How the check that comes before every move of a database file begins."""
CHECKED: Final = {
    ROLLBACK: "Make the check at the start of this part, and go on only if it finds nothing.",
    MARK: "make the check at the start of [Upgrading and rolling back]"
    "(#upgrading-and-rolling-back), and go on only if it finds nothing.",
}
"""How the first step of the restore and of the rename asks for that check."""


def warns_first(text: str) -> bool:
    """Whether the check stands before the first numbered step and the first move of
    ``text``, covers every name and the backup's own completeness, and ends in a stop that
    keeps each set of files whole."""
    before, step, _ = text.partition("\n1. ")
    return bool(step) and in_order(
        flat(before),
        COMPANIONS,
        "Stop Blossom, and keep anything that restarts it on its own from doing so.",
        "the one in place, the name it is kept under, the staged or dated copy, and the new name",
        "`-journal`, `-wal` or `-shm`",
        "For a rollback or a restore, be sure that the backup stands alone",
        "or you are not sure of any of this, stop there. Do not move, rename, copy over or "
        "delete a database or a file beside it, and do not start Blossom on them",
        "each database stays together with its own files",
    )


def test_every_hand_move_of_a_database_checks_for_sqlites_own_files_first() -> None:
    """The check comes before the first move, and a guide without it, or with it after the
    first list, would be refused here. The upgrade copy, the rollback, the restore and the
    rename each ask for it before they move anything, and the restore's signal stays its
    fourth step."""
    text = part(ROLLBACK)
    start = text.index(COMPANIONS)
    end = text.index("An upgrade can move data")
    check = text[start:end]
    after = text.index("To roll back, stop the new version")

    assert warns_first(text)
    assert not warns_first(text[:start] + text[end:])
    assert not warns_first(text[:start] + text[end:after] + check + text[after:])
    assert in_order(flat(text), "2. With it stopped, make the check above.", "3. Copy")
    assert in_order(flat(text), "To roll back, stop the new version, make the check above, set its")
    restore = procedure(ROLLBACK, "Stop Blossom, and keep")
    assert CHECKED[ROLLBACK] in restore[0]
    assert restore_is_in_order(restore)
    assert CHECKED[MARK] in procedure(MARK, "Stop Blossom")[0]
    assert "start and stop the current version once" not in flat(text)
