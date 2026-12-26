# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Where a state file may live, and where it may not.

Every file the household's state lives in goes through one guard at startup:
not in memory, not on a network share whether named as one or mapped to a
drive letter, and not inside a folder a sync client owns. A write-ahead log on
a share or in a synced folder is a documented way to corrupt a database, and a
synced copy would carry the family's record somewhere it was never meant to
go. The saved-state store, the record of assignments, the drafts, the traces,
her signals, her requests for help, the household's claim on its files, and
the sign-in secret all open through it.

A ``TEST-COPY`` file declares that its folder holds a test copy: files copied from the
household's, never linked to them. Before a start opens anything, with the test-copy flag
on, the folder each state file really lands in must hold one, and no existing state file
may be a link or anything but a plain file; with the flag off, a marker in a configured or
real folder is refused. The check can't tell where the data came from. It holds for copies
on local storage that no other process changes while Blossom checks or uses them. A marker
put in the household's own folder, files swapped by another process, network mounts, and,
with the flag off, a state file in an unmarked folder that is a hard link to a file
elsewhere are outside it.

A sample week keeps its state in the sample's own folder. With the sample flag on, a
configured state path that walks through ``..`` is refused as typed, when the settings are
read. Then, before a start opens anything, the folder must not be a link, and every state
file, every SQLite file named after a database's real file, and the folder each configured
path names must really land in it. So a household path set in the terminal, a link, or a
walk through ``..`` in place at the start can't put the sample on the household's files.
Outside that check: a hard link placed in the folder, a folder mounted at or below it, a
link changed after the startup check, and a link that leads back to itself, which this
check doesn't refuse by name.
"""

import contextlib
import ctypes
import os
import re
import stat
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from blossom.settings import CHECKPOINT_PATH_VARIABLE, DATABASE_PATH_VARIABLE, TRACE_PATH_VARIABLE

# Folder names a sync client uses, matched case-insensitively against a whole
# path component, or against one that starts with the name and a separator,
# since a work account's folder is called "OneDrive - <organization>" and the
# macOS mount is "OneDrive-Personal". Matching a bare substring instead would
# read an ordinary folder called "MyOneDriveBackups" as a synced one.
SYNCED_FOLDER_MARKERS: Final[frozenset[str]] = frozenset(
    {
        "onedrive",
        "dropbox",
        "google drive",
        "googledrive",
        "icloud drive",
        "iclouddrive",
        "com~apple~clouddocs",
        "mobile documents",
    }
)
SYNC_ROOT_VARIABLES: Final[tuple[str, ...]] = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")

DRIVE_REMOTE: Final = 4
"""What Windows calls a drive letter mapped to a network share."""


class UnsafeCheckpointPath(ValueError):
    """Raised at startup for a path that cannot hold a state file safely."""


def drive_is_network(text: str) -> bool:
    """True when a Windows path sits on a drive letter mapped to a share.

    A mapped drive is a network share wearing a local name, so the letter has
    to be asked about rather than read. Returns False anywhere but Windows.
    """
    if os.name != "nt":
        return False
    drive = os.path.splitdrive(text)[0]
    if not drive.endswith(":"):
        return False
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    return int(windll.kernel32.GetDriveTypeW(drive + os.sep)) == DRIVE_REMOTE


def is_synced_folder(part: str) -> bool:
    """True when one path component is a folder a sync client owns."""
    lowered = part.lower()
    return any(
        lowered == marker or lowered.startswith((f"{marker} -", f"{marker}-"))
        for marker in SYNCED_FOLDER_MARKERS
    )


def without_extended_prefix(text: str) -> str:
    """The same path with the Windows extended-length prefix removed.

    ``\\\\?\\C:\\...`` is a local path spelled the long way, and only
    ``\\\\?\\UNC\\...`` is a share, so the prefix comes off before anything
    reads the shape of what is left.
    """
    if text.startswith("\\\\?\\"):
        text = text[4:]
        if text.startswith("UNC\\"):
            text = "\\\\" + text[4:]
    return text


def looks_like_a_share(text: str) -> bool:
    """True for a path named as a network share, in either slash."""
    return without_extended_prefix(text).startswith(("\\\\", "//"))


def local_form(path: Path) -> str:
    """Where the path really lands, with any extended-length prefix removed."""
    return without_extended_prefix(os.path.realpath(path))


def refuse_unsafe_path(path: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Return ``path`` if it may hold one of the household's state files; raise otherwise.

    Refused: an in-memory database (nothing survives the process, which defeats
    the point of saving state), a network share whether named as one or mapped
    to a drive letter, and any location inside a folder a sync client owns.

    A share and a mapped drive letter are asked about before the path is
    resolved, since resolving it reaches the share. The rest runs against the
    resolved path, because a junction or a symlink can point a plainly named
    folder at a synced one, and the sync client follows where the folder really
    is rather than how it was spelled.
    """
    text = str(path)
    if text == ":memory:":
        msg = "state must live in a file; an in-memory database survives nothing"
        raise UnsafeCheckpointPath(msg)
    # A share is read from the configured text before anything resolves it: it
    # is named the same way everywhere, while resolving a Windows path on
    # another platform turns it into an ordinary local name. The drive letter a
    # path lands on, relative or not, is asked about without resolving it too.
    absolute = without_extended_prefix(os.path.abspath(text))
    if looks_like_a_share(text) or drive_is_network(absolute):
        msg = f"the household's state may not live on a network share: {text}"
        raise UnsafeCheckpointPath(msg)
    real = local_form(path)
    if looks_like_a_share(real) or drive_is_network(real):
        msg = f"the household's state may not live on a network share: {text}"
        raise UnsafeCheckpointPath(msg)
    if any(is_synced_folder(part) for part in Path(real).parts):
        msg = f"the household's state may not live inside a synced folder: {text}"
        raise UnsafeCheckpointPath(msg)
    env = os.environ if environ is None else environ
    normalized = os.path.normcase(real)
    for variable in SYNC_ROOT_VARIABLES:
        root = env.get(variable, "").strip()
        if root and normalized.startswith(os.path.normcase(os.path.realpath(root)) + os.sep):
            msg = f"the household's state may not live under {variable}: {text}"
            raise UnsafeCheckpointPath(msg)
    return path


SECRET_NAME: Final = "household.secret"  # noqa: S105  (a file name, not a secret)
"""The sign-in secret's file, beside the household's database."""
SQLITE_SIDECARS: Final = ("-journal", "-wal", "-shm")
"""What SQLite opens beside a database by name: its journal, its write-ahead log, and the
log's index. Each database is checked for all three, whatever journal mode it runs in."""
TEST_COPY_MARKER: Final = "TEST-COPY"
"""The empty file that declares a folder holds a test copy, put there by whoever makes the
copy. It belongs in no folder of the household's own."""


class CopyMarkError(ValueError):
    """Raised at startup when the test-copy flag and the state folders disagree."""


class SampleStateError(ValueError):
    """Raised at startup when a sample week's state would land outside the sample's folder."""


def lock_path_for(state_path: Path) -> Path:
    """The lock file beside a state file, named for the file as it really is.

    ``blossom.sqlite3`` is claimed through ``blossom.lock`` in the same
    folder. The path is resolved first, so a file reached by two spellings,
    through a link or a relative path, is claimed through one lock.
    """
    return state_path.resolve().with_suffix(".lock")


def state_files(database: Path, checkpoint: Path, trace: Path) -> list[Path]:
    """Every file a start opens in a state folder: the three databases with their SQLite
    files, the two locks the claim holds, and the sign-in secret.

    A lock is named as ``lock_path_for`` names it, but through ``os.path.realpath``, which
    stops at a link loop where ``Path.resolve`` raises, so a loop meets the same checks as
    any other link instead of ending them with an error of its own.
    """
    files = [
        path.with_name(path.name + suffix)
        for path in (database, checkpoint, trace)
        for suffix in ("", *SQLITE_SIDECARS)
    ]
    files += [Path(os.path.realpath(path)).with_suffix(".lock") for path in (database, checkpoint)]
    files.append(database.with_name(SECRET_NAME))
    return list(dict.fromkeys(files))


def holds_a_marker(folder: Path) -> bool:
    """Whether ``folder`` holds ``TEST-COPY`` in any case, for a file system that tells case
    apart. A folder that isn't there, or a link that leads back to itself, holds nothing; one
    that is there but can't be listed raises, so it is never taken for unmarked."""
    if not folder.is_dir():
        return False
    return any(name.casefold() == TEST_COPY_MARKER.casefold() for name in os.listdir(folder))


def not_plain(path: Path) -> str | None:
    """What makes an existing state file unfit for a test copy, or ``None`` when it is absent
    or a plain file with one name. A link count that can't be read counts against it."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(status.st_mode):
        return "a symbolic link"
    if not stat.S_ISREG(status.st_mode):
        return "not a plain file"
    if status.st_nlink != 1:
        return f"a file whose link count is {status.st_nlink}, not 1"
    return None


DEFAULT_DATABASE_NAME: Final = "blossom.sqlite3"
"""The database file name whose check-in mark keeps the plain names."""
MARK_NAME: Final = "check-in.mark"
"""The check-in mark beside a database named ``DEFAULT_DATABASE_NAME``. A database with
any other name has its own, its file name followed by a dot and this name."""
MARK_TEMPORARY_SUFFIX: Final = ".tmp"
"""What a mark's temporary file adds to the mark's name, in the same folder."""
MARK_MAXIMUM: Final = 9_223_372_036_854_775_807
"""The largest counter a mark holds: the largest integer SQLite stores."""
MARK_COUNTER_FORM: Final = re.compile(rb"(?:0|[1-9][0-9]{0,18})\n")
"""A counter mark: ASCII decimal digits, at most nineteen, with no leading zero, then one
line end, and nothing else. A number above ``MARK_MAXIMUM`` in this form is no mark."""
MARK_SIGNAL_FORM: Final = re.compile(rb"restored(?: ([0-9a-f]{32}))?\n")
"""A restore's signal: the word alone, or the word, one space and an event identifier of
32 lowercase hexadecimal digits, then one line end, and nothing else."""
MARK_READ_LIMIT: Final = 64
"""How many bytes of a mark are read at most. No mark and no signal is that long."""
MARK_STEPS: Final = ("write", "sync", "rename", "sync-folder")
"""The four steps of a durable mark write, in order, as its fault hook is told them."""
OWNER_READ_WRITE: Final = 0o600
"""The mode a mark's temporary file is made with."""


class MarkKind(StrEnum):
    """What is at a check-in mark's path, one member for each class a start tells apart."""

    ABSENT = "absent"
    """No such file, in a folder that could be listed."""
    SIGNAL = "signal"
    """A plain file with one name that holds a restore's signal, in either form."""
    COUNTER = "counter"
    """A plain file with one name that holds a counter in the mark's form."""
    MALFORMED = "malformed"
    """A plain file with one name that was read and is neither."""
    NOT_PLAIN = "not plain"
    """A link, a folder, any other file that is not regular, or a file with a link count
    other than 1."""
    UNINSPECTABLE = "uninspectable"
    """An error other than "no such file" from examining, opening or reading it, or a
    folder that cannot be listed."""


@dataclass(frozen=True)
class MarkClass:
    """The class of what is at a check-in mark's path."""

    kind: MarkKind
    counter: int | None = None
    """The number a ``COUNTER`` holds, from 0 to ``MARK_MAXIMUM``; ``None`` for every other
    kind."""
    event: str | None = None
    """The event identifier a ``SIGNAL`` carries, or ``None`` for the signal's short form
    and for every other kind."""


def check_in_mark_paths(database: Path) -> tuple[Path, Path]:
    """The check-in mark of ``database`` and the temporary file a mark is written to,
    both in the folder the database's real file is in. The real file named
    ``DEFAULT_DATABASE_NAME`` maps to ``MARK_NAME``; any other maps to its own file name,
    a dot and ``MARK_NAME``. The path is resolved with ``os.path.realpath``, as the lock's
    is, so a database reached through a link has the real file's names."""
    real = Path(os.path.realpath(database))
    name = MARK_NAME if real.name == DEFAULT_DATABASE_NAME else f"{real.name}.{MARK_NAME}"
    return real.with_name(name), real.with_name(name + MARK_TEMPORARY_SUFFIX)


def classify_mark(path: Path) -> MarkClass:
    """The class of what is at ``path``, a check-in mark's path. Nothing is written, no
    link is followed, and at most ``MARK_READ_LIMIT`` bytes and one more are read, as they
    are on the disk on every system."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        try:
            os.listdir(path.parent)
        except OSError:
            return MarkClass(MarkKind.UNINSPECTABLE)
        return MarkClass(MarkKind.ABSENT)
    except OSError:
        return MarkClass(MarkKind.UNINSPECTABLE)
    if not stat.S_ISREG(status.st_mode) or status.st_nlink != 1:
        return MarkClass(MarkKind.NOT_PLAIN)
    try:
        descriptor = os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        )
    except OSError:
        return MarkClass(MarkKind.UNINSPECTABLE)
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
            return MarkClass(MarkKind.NOT_PLAIN)
        text = os.read(descriptor, MARK_READ_LIMIT + 1)
    except OSError:
        return MarkClass(MarkKind.UNINSPECTABLE)
    finally:
        os.close(descriptor)
    signal = MARK_SIGNAL_FORM.fullmatch(text)
    if signal is not None:
        event = signal.group(1)
        return MarkClass(MarkKind.SIGNAL, event=None if event is None else event.decode("ascii"))
    if MARK_COUNTER_FORM.fullmatch(text) and int(text) <= MARK_MAXIMUM:
        return MarkClass(MarkKind.COUNTER, counter=int(text))
    return MarkClass(MarkKind.MALFORMED)


def write_mark_durably(
    path: Path, value: int, *, fault: Callable[[str], None] | None = None
) -> None:
    """Replace the check-in mark at ``path`` with the counter ``value``, so that the mark
    is on the disk when this returns. The four steps, in the order of ``MARK_STEPS``: the
    temporary file beside the mark is written, then synced, then renamed over the mark,
    then the folder is synced.

    Before the first step the mark path and the temporary path must each be absent or a
    plain file with one name. A plain leftover temporary file is removed, never read and
    never truncated, and the temporary file is then created only where none is. ``fault``,
    when given, is called with each step's name immediately before the step; what it
    raises is raised here, as a failure of that step.

    A failure raises ``OSError``. Before the rename it leaves the mark that was there, or
    none, and the temporary file is removed where it can be; at the folder's sync it
    leaves the new mark whole and visible, its durability unconfirmed. A ``value`` outside
    0 to ``MARK_MAXIMUM`` raises ``ValueError`` before any file is touched."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MARK_MAXIMUM:
        msg = f"a check-in mark holds a whole number from 0 to {MARK_MAXIMUM}"
        raise ValueError(msg)
    temporary = path.with_name(path.name + MARK_TEMPORARY_SUFFIX)
    for checked in (path, temporary):
        if not_plain(checked) is not None:
            msg = "the check-in mark or its temporary file is not a plain file with one name"
            raise OSError(msg)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(temporary)
    hook: Callable[[str], None] = fault if fault is not None else _no_fault
    made = False
    try:
        hook("write")
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            OWNER_READ_WRITE,
        )
        made = True
        with os.fdopen(descriptor, "wb") as file:
            file.write(f"{value}\n".encode("ascii"))
            file.flush()
            hook("sync")
            flush_to_disk(file.fileno())
        hook("rename")
        os.replace(temporary, path)
        made = False
    except BaseException:
        if made:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
        raise
    hook("sync-folder")
    sync_folder(path.parent)


def _no_fault(step: str) -> None:
    """The fault hook of a mark write that was given none: nothing fails."""


def flush_to_disk(descriptor: int) -> None:
    """Flush the open file or folder to the disk itself. macOS needs its full flush for
    that, since the ordinary one can leave the bytes in the drive's memory. Where macOS has
    no full flush, ``OSError`` is raised and the ordinary one never stands in for it."""
    if sys.platform == "darwin":
        import fcntl

        full = getattr(fcntl, "F_FULLFSYNC", None)
        if full is None:
            msg = "this system offers no full flush to the disk"
            raise OSError(msg)
        fcntl.fcntl(descriptor, full)
    else:
        os.fsync(descriptor)


def sync_folder(folder: Path) -> None:
    """Flush ``folder``'s own entries to the disk, so a rename inside it is kept. Where a
    folder cannot be opened for this, as on Windows, nothing is done."""
    if os.name == "nt":
        return
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        flush_to_disk(descriptor)
    finally:
        os.close(descriptor)


def landing(path: Path) -> tuple[Path, str]:
    """The folder ``path`` really lands in, and how a refusal names it: by the configured
    folder, or by the file and its real folder when the two differ."""
    real = Path(os.path.realpath(path)).parent
    if os.path.normcase(os.path.abspath(path.parent)) == os.path.normcase(real):
        return real, str(path.parent)
    return real, f"{path} lands in {real}, which"


def refuse_sample_state_elsewhere(
    sample: Path, configured: tuple[Path, Path, Path], files: list[Path]
) -> None:
    """Refuse a sample week any of whose state would be read, made or changed outside
    ``sample``. The folder must be one of its own, not a link, since a link would make every
    file land "inside" it wherever it led. Then the folder each configured path names (folders
    are made there, and beside the database the sign-in secret and its part) must really land
    in it. A path that walks through ``..`` is refused before this, when the settings are read.
    Then each state file, and each journal, write-ahead log and index named after a database's
    real file (the names SQLite uses when the configured name is a link), must really land in
    it. Only names are read.

    Each refusal says what to correct: a link at the folder, a variable that names a place
    outside it, or a link inside it that leads out. A sample's relative setting is joined to
    the checkout without following links, so a link in the folder is named as one."""
    home = Path(os.path.realpath(sample))
    if home != Path(os.path.realpath(sample.parent)) / sample.name:
        msg = (
            f"BLOSSOM_SAMPLE is on, but {sample} is a link to {home}: a sample week starts "
            "only in a folder of its own, not one that is itself a link. Remove the link at "
            f"{sample}, then start the sample again"
        )
        raise SampleStateError(msg)
    spelled = Path(os.path.abspath(sample))
    variables = (DATABASE_PATH_VARIABLE, CHECKPOINT_PATH_VARIABLE, TRACE_PATH_VARIABLE)
    for variable, path in zip(variables, configured, strict=True):
        real = Path(os.path.realpath(path.parent))
        if not real.is_relative_to(home):
            if not Path(os.path.abspath(path.parent)).is_relative_to(spelled):
                what = f"{variable} names {path}, outside {sample}"
                refusal = outside_the_sample(what, f"Unset {variable} in the terminal")
            else:
                what = f"{path.parent} leads into {real}, outside {sample}"
                correction = f"Remove the link in {sample} that leads there"
                refusal = outside_the_sample(what, correction)
            raise refusal
    auxiliary = []
    for path in configured:
        real_file = Path(os.path.realpath(path))
        auxiliary += [real_file.with_name(real_file.name + suffix) for suffix in SQLITE_SIDECARS]
    for path in [*files, *auxiliary]:
        real, _ = landing(path)
        if not real.is_relative_to(home):
            what = f"{path} leads into {real}, outside {sample}"
            refusal = outside_the_sample(what, f"Remove the link at {path}")
            raise refusal


def outside_the_sample(what: str, correction: str) -> SampleStateError:
    """The refusal for a sample week's state that would land outside its folder: what lands
    where, and what to correct in that case."""
    return SampleStateError(
        f"BLOSSOM_SAMPLE is on, but {what}: a sample week starts only on state files in that "
        f"folder. {correction}, then start the sample again"
    )


class CheckInMarkRefusal(ValueError):
    """Raised before a start with the check-in on opens anything, when the check-in mark
    of its database cannot be judged safely. Its message names a variable and never a
    path or a folder."""

    def __init__(self, word: str, message: str) -> None:
        super().__init__(message)
        self.word: Final = word
        """Which refusal: ``MARK_UNSAFE``, ``NAME_RESERVED`` or ``MARK_UNREADABLE``."""


MARK_UNSAFE: Final = "mark-unsafe"
"""The refusal for a mark path or temporary path that holds anything but a plain file with
one name."""
NAME_RESERVED: Final = "name-reserved"
"""The refusal for a state file under a name kept for a mark, a database whose name is the
default's in another letter case, a database file with a second name, and a folder entry
that differs from the mark's or the temporary file's name only by letter case."""
MARK_UNREADABLE: Final = "mark-unreadable"
"""The refusal for a mark whose path or folder answers with an error other than "no such
file"."""


def named_for_a_mark(name: str) -> bool:
    """Whether a file name is one kept for a check-in mark or its temporary file, in any
    letter case."""
    folded = name.casefold()
    kept = (MARK_NAME, MARK_NAME + MARK_TEMPORARY_SUFFIX)
    return folded in kept or folded.endswith(tuple(f".{one}" for one in kept))


def said_mark(database: Path) -> str:
    """How a refusal names the mark of ``database`` without naming a file an operator
    chose."""
    if Path(os.path.realpath(database)).name == DEFAULT_DATABASE_NAME:
        return MARK_NAME
    return "the check-in mark named after the database file"


def refuse_reserved_names(database: Path, checkpoint: Path, trace: Path) -> None:
    """Refuse, by its variable, a state file whose real name is kept for a check-in mark,
    and a database whose real name is ``DEFAULT_DATABASE_NAME`` in another letter case.
    Only names are read."""
    variables = (DATABASE_PATH_VARIABLE, CHECKPOINT_PATH_VARIABLE, TRACE_PATH_VARIABLE)
    for variable, path in zip(variables, (database, checkpoint, trace), strict=True):
        if named_for_a_mark(Path(os.path.realpath(path)).name):
            msg = f"{variable} names a file under a name kept for the check-in mark"
            raise CheckInMarkRefusal(NAME_RESERVED, msg)
    name = Path(os.path.realpath(database)).name
    if name != DEFAULT_DATABASE_NAME and name.casefold() == DEFAULT_DATABASE_NAME.casefold():
        msg = (
            f"{DATABASE_PATH_VARIABLE} names a file whose name differs from "
            f"{DEFAULT_DATABASE_NAME} only by letter case"
        )
        raise CheckInMarkRefusal(NAME_RESERVED, msg)


def refuse_unsafe_marks(database: Path) -> None:
    """Refuse a database whose check-in mark cannot be told safely from another file: a
    database file with a second name; a mark path or temporary path that holds a link, a
    folder, any other file that is not regular, or a file with a second name; and a
    folder entry that differs from either name only by letter case. Only names and file
    details are read: nothing is opened, followed, created or removed."""
    mark, temporary = check_in_mark_paths(database)
    said = said_mark(database)
    try:
        if not_plain(Path(os.path.realpath(database))) is not None:
            msg = f"{DATABASE_PATH_VARIABLE} names a database file that is not one plain file"
            raise CheckInMarkRefusal(NAME_RESERVED, msg)
        if not_plain(mark) is not None or not_plain(temporary) is not None:
            msg = (
                f"{said} beside the file {DATABASE_PATH_VARIABLE} names, or its temporary "
                "file, is not a plain file with one name"
            )
            raise CheckInMarkRefusal(MARK_UNSAFE, msg)
        try:
            entries = os.listdir(mark.parent)
        except FileNotFoundError:
            entries = []
    except OSError:
        msg = f"{said} beside the file {DATABASE_PATH_VARIABLE} names could not be examined"
        raise CheckInMarkRefusal(MARK_UNREADABLE, msg) from None
    for name in (mark.name, temporary.name):
        if any(entry != name and entry.casefold() == name.casefold() for entry in entries):
            msg = (
                f"the folder of the file {DATABASE_PATH_VARIABLE} names holds an entry that "
                f"differs from {said}, or from its temporary file, only by letter case"
            )
            raise CheckInMarkRefusal(NAME_RESERVED, msg)


def refuse_mismarked_state(
    database: Path,
    checkpoint: Path,
    trace: Path,
    *,
    test_copy: bool,
    sample: Path | None = None,
    check_in_marks: bool = False,
) -> None:
    """Refuse a test copy its marks and files don't bear out, a marked copy unlabeled, and a
    sample week whose state would land outside ``sample``, its folder, when one is given.

    The paths pass ``refuse_unsafe_path`` first. After that only names and file details are
    read, where each state file really lands: nothing is opened, created or claimed.

    ``check_in_marks`` is true only for a start with the check-in on and its trial off.
    With it the check-in mark of the database and its temporary file are state files
    too, held to the sample's folder and to a test copy's rules as the others are, and
    ``refuse_reserved_names`` and ``refuse_unsafe_marks`` apply, each raising
    ``CheckInMarkRefusal``. Without it no mark path is examined.
    """
    for path in (database, checkpoint, trace):
        refuse_unsafe_path(path)
    files = state_files(database, checkpoint, trace)
    if check_in_marks:
        refuse_reserved_names(database, checkpoint, trace)
        files += [path for path in check_in_mark_paths(database) if path not in files]
    if sample is not None:
        refuse_sample_state_elsewhere(sample, (database, checkpoint, trace), files)
    if test_copy:
        for path in files:
            real, named = landing(path)
            if not (real / TEST_COPY_MARKER).is_file():
                msg = (
                    f"BLOSSOM_TEST_COPY is on, but {named} holds no {TEST_COPY_MARKER} file: "
                    "a test copy runs only on state copied into a folder marked as one"
                )
                raise CopyMarkError(msg)
        for path in files:
            problem = not_plain(path)
            if problem is not None:
                msg = (
                    f"BLOSSOM_TEST_COPY is on, but {path} is {problem}: a test copy's state "
                    "files are its own copies, never links"
                )
                raise CopyMarkError(msg)
        if check_in_marks:
            refuse_unsafe_marks(database)
        return
    checked: set[str] = set()
    for path in files:
        real, named = landing(path)
        for folder, said in ((path.parent, str(path.parent)), (real, named)):
            key = os.path.normcase(os.path.abspath(folder))
            if key in checked:
                continue
            checked.add(key)
            if holds_a_marker(folder):
                msg = (
                    f"{said} holds a {TEST_COPY_MARKER} file, so its state is a test copy: "
                    "set BLOSSOM_TEST_COPY=1 to serve it"
                )
                raise CopyMarkError(msg)
    if check_in_marks:
        refuse_unsafe_marks(database)
