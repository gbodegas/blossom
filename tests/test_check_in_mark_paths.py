# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests for the check-in mark's names, its classes and its durable write.

The mark is the file beside a database that holds the check-in's restore counter, or the
signal a restore leaves there. These tests pin, on temporary folders and with no store and
no application: the mark and temporary names each database maps to, through a link too;
the one class every content of the mark path falls in; the four steps of the write, each
failed in turn, with the files that are actually there afterward; that a leftover
temporary file is discarded only when it is a plain file with one name and is never
truncated; and that the files of another database in the same folder are left alone.
"""

import os
import pathlib
import stat
import sys
from typing import Final

import pytest

from blossom.stores import paths
from blossom.stores.paths import (
    MARK_MAXIMUM,
    MarkClass,
    MarkKind,
    check_in_mark_paths,
    classify_mark,
    flush_to_disk,
    write_mark_durably,
)

EVENT: Final = "0123456789abcdef0123456789abcdef"
"""A made-up event identifier in its form: 32 lowercase hexadecimal digits."""
STEPS: Final = ("write", "sync", "rename", "sync-folder")
"""The four steps of a durable mark write, in order, as the fault hook is told them."""
FULL_FLUSH: Final = 51
"""What macOS calls ``F_FULLFSYNC``."""
HARMLESS: Final = b"harmless bytes of another file\n"
"""What a file that must not be touched holds."""

needs_links = pytest.mark.skipif(os.name == "nt", reason="links are made as POSIX makes them")


def mark_in(folder: pathlib.Path) -> pathlib.Path:
    """The mark path of the default database in ``folder``."""
    return folder / "check-in.mark"


@pytest.mark.parametrize(
    ("name", "mark", "temporary"),
    [
        ("blossom.sqlite3", "check-in.mark", "check-in.mark.tmp"),
        ("a.sqlite3", "a.sqlite3.check-in.mark", "a.sqlite3.check-in.mark.tmp"),
    ],
)
def test_a_database_maps_to_one_mark_and_one_temporary_name_in_its_folder(
    tmp_path: pathlib.Path, name: str, mark: str, temporary: str
) -> None:
    """The default database keeps the established names; any other is named after its
    own file. Both files sit beside the database."""
    real = pathlib.Path(os.path.realpath(tmp_path))
    assert check_in_mark_paths(tmp_path / name) == (real / mark, real / temporary)


@needs_links
@pytest.mark.parametrize(
    ("name", "mark"),
    [("blossom.sqlite3", "check-in.mark"), ("a.sqlite3", "a.sqlite3.check-in.mark")],
)
def test_a_link_to_a_database_maps_to_the_real_files_names_in_the_real_folder(
    tmp_path: pathlib.Path, name: str, mark: str
) -> None:
    """A database reached through a link has one identity, the real file's."""
    home = tmp_path / "home"
    elsewhere = tmp_path / "elsewhere"
    home.mkdir()
    elsewhere.mkdir()
    (home / name).write_bytes(b"")
    (elsewhere / "link.sqlite3").symlink_to(home / name)
    real = pathlib.Path(os.path.realpath(home))
    assert check_in_mark_paths(elsewhere / "link.sqlite3") == (
        real / mark,
        real / (mark + ".tmp"),
    )


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"restored\n", MarkClass(MarkKind.SIGNAL)),
        (b"restored " + EVENT.encode() + b"\n", MarkClass(MarkKind.SIGNAL, event=EVENT)),
        (b"0\n", MarkClass(MarkKind.COUNTER, counter=0)),
        (b"1\n", MarkClass(MarkKind.COUNTER, counter=1)),
        (b"999999999999999998\n", MarkClass(MarkKind.COUNTER, counter=999999999999999998)),
        (b"999999999999999999\n", MarkClass(MarkKind.COUNTER, counter=999999999999999999)),
        (b"1000000000000000000\n", MarkClass(MarkKind.COUNTER, counter=10**18)),
        (b"%d\n" % MARK_MAXIMUM, MarkClass(MarkKind.COUNTER, counter=MARK_MAXIMUM)),
        (b"%d\n" % (MARK_MAXIMUM + 1), MarkClass(MarkKind.MALFORMED)),
        (b"12345678901234567890\n", MarkClass(MarkKind.MALFORMED)),
        (b"01\n", MarkClass(MarkKind.MALFORMED)),
        (b"-1\n", MarkClass(MarkKind.MALFORMED)),
        (b"", MarkClass(MarkKind.MALFORMED)),
        (b"\n", MarkClass(MarkKind.MALFORMED)),
        (b"5", MarkClass(MarkKind.MALFORMED)),
        (b"5\n\n", MarkClass(MarkKind.MALFORMED)),
        (b"5\r\n", MarkClass(MarkKind.MALFORMED)),
        (b" 5\n", MarkClass(MarkKind.MALFORMED)),
        (b"restored", MarkClass(MarkKind.MALFORMED)),
        (b"restored \n", MarkClass(MarkKind.MALFORMED)),
        (b"restored  " + EVENT.encode() + b"\n", MarkClass(MarkKind.MALFORMED)),
        (b"restored " + EVENT.upper().encode() + b"\n", MarkClass(MarkKind.MALFORMED)),
        (b"restored " + EVENT[:31].encode() + b"\n", MarkClass(MarkKind.MALFORMED)),
        (b"restored " + EVENT.encode() + b"0\n", MarkClass(MarkKind.MALFORMED)),
        (b"restored " + EVENT[:31].encode() + b"g\n", MarkClass(MarkKind.MALFORMED)),
        (b"Restored\n", MarkClass(MarkKind.MALFORMED)),
        (b"restored\n" * 4000, MarkClass(MarkKind.MALFORMED)),
    ],
)
def test_a_plain_file_at_the_mark_path_is_a_signal_a_counter_or_malformed(
    tmp_path: pathlib.Path, content: bytes, expected: MarkClass
) -> None:
    """Both signal forms are one kind, the identifier a field of it; a counter is at most
    the largest mark, with no leading zero; everything else that was read is malformed."""
    mark = mark_in(tmp_path)
    mark.write_bytes(content)
    assert classify_mark(mark) == expected
    assert mark.read_bytes() == content


def test_no_file_in_a_folder_that_can_be_listed_is_absent(tmp_path: pathlib.Path) -> None:
    """Absence is a missing file in a folder that answered."""
    assert classify_mark(mark_in(tmp_path)) == MarkClass(MarkKind.ABSENT)
    assert os.listdir(tmp_path) == []


def test_a_folder_at_the_mark_path_is_not_plain(tmp_path: pathlib.Path) -> None:
    """A folder under the mark's name is never read as a mark."""
    mark_in(tmp_path).mkdir()
    assert classify_mark(mark_in(tmp_path)) == MarkClass(MarkKind.NOT_PLAIN)


@needs_links
@pytest.mark.parametrize("content", [b"3\n", b"restored\n"])
def test_a_link_at_the_mark_path_is_not_plain_whatever_it_leads_to(
    tmp_path: pathlib.Path, content: bytes
) -> None:
    """A symbolic link is not followed, to a file in the mark's form either, and one that
    leads nowhere is not taken for absence."""
    target = tmp_path / "target"
    target.write_bytes(content)
    mark_in(tmp_path).symlink_to(target)
    assert classify_mark(mark_in(tmp_path)) == MarkClass(MarkKind.NOT_PLAIN)
    target.unlink()
    assert classify_mark(mark_in(tmp_path)) == MarkClass(MarkKind.NOT_PLAIN)


@needs_links
def test_a_file_with_two_names_at_the_mark_path_is_not_plain(tmp_path: pathlib.Path) -> None:
    """A hard-linked file is regular and is refused all the same."""
    other = tmp_path / "other"
    other.write_bytes(b"3\n")
    os.link(other, mark_in(tmp_path))
    assert classify_mark(mark_in(tmp_path)) == MarkClass(MarkKind.NOT_PLAIN)
    assert other.read_bytes() == b"3\n"


def test_an_error_examining_the_mark_path_is_uninspectable_and_never_absent(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any error but "no such file" proves neither absence nor a fresh start."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"3\n")
    real_lstat = os.lstat

    def refused(path: object, *args: object, **kwargs: object) -> os.stat_result:
        if pathlib.Path(str(path)) == mark:
            raise PermissionError(13, "made up")
        return real_lstat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "lstat", refused)
    assert classify_mark(mark) == MarkClass(MarkKind.UNINSPECTABLE)


def test_a_mark_that_cannot_be_opened_or_read_is_uninspectable(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plain file whose open fails is not malformed: nothing of it was read."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"3\n")
    real_open = os.open

    def refused(path: object, *args: object, **kwargs: object) -> int:
        if pathlib.Path(str(path)) == mark:
            raise PermissionError(13, "made up")
        return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", refused)
    assert classify_mark(mark) == MarkClass(MarkKind.UNINSPECTABLE)


def test_a_missing_mark_in_a_folder_that_cannot_be_listed_is_uninspectable(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no file, absence still needs the folder's own answer."""

    def refused(path: object) -> list[str]:
        raise PermissionError(13, "made up")

    monkeypatch.setattr(os, "listdir", refused)
    assert classify_mark(mark_in(tmp_path)) == MarkClass(MarkKind.UNINSPECTABLE)


def test_a_mark_under_a_file_taken_for_a_folder_is_uninspectable(tmp_path: pathlib.Path) -> None:
    """A path through something that is not a folder is an error, not an absence."""
    (tmp_path / "plain").write_bytes(b"")
    assert classify_mark(tmp_path / "plain" / "check-in.mark") == MarkClass(MarkKind.UNINSPECTABLE)


@pytest.mark.parametrize("value", [0, 1, 999999999999999999, 10**18, MARK_MAXIMUM])
def test_a_written_mark_reads_back_as_the_counter_written(
    tmp_path: pathlib.Path, value: int
) -> None:
    """Every counter up to the largest is written in the mark's form, whole, with no
    temporary file left, over a signal too."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"restored " + EVENT.encode() + b"\n")
    write_mark_durably(mark, value)
    assert mark.read_bytes() == b"%d\n" % value
    assert classify_mark(mark) == MarkClass(MarkKind.COUNTER, counter=value)
    assert os.listdir(tmp_path) == ["check-in.mark"]


@pytest.mark.parametrize("value", [MARK_MAXIMUM + 1, -1])
def test_a_number_outside_the_marks_range_is_refused_and_the_mark_stays(
    tmp_path: pathlib.Path, value: int
) -> None:
    """The writer refuses a number no mark can hold, before it touches a file."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"7\n")
    with pytest.raises(ValueError, match="mark"):
        write_mark_durably(mark, value)
    assert mark.read_bytes() == b"7\n"
    assert os.listdir(tmp_path) == ["check-in.mark"]


def test_the_write_tells_its_hook_the_four_steps_in_order(tmp_path: pathlib.Path) -> None:
    """Write the temporary file, sync it, rename it over the mark, sync the folder."""
    told: list[str] = []
    write_mark_durably(mark_in(tmp_path), 4, fault=told.append)
    assert tuple(told) == STEPS
    assert mark_in(tmp_path).read_bytes() == b"4\n"


@pytest.mark.parametrize("old", [None, b"7\n", b"restored\n"])
@pytest.mark.parametrize("step", STEPS)
def test_a_write_that_fails_at_a_step_leaves_the_old_whole_file_or_the_new(
    tmp_path: pathlib.Path, step: str, old: bytes | None
) -> None:
    """A failure before the rename leaves what was there, a signal's bytes included, or
    no file; a failure of the folder's sync leaves the new mark whole and visible. The
    failure is raised either way and no temporary file stays behind."""
    mark = mark_in(tmp_path)
    if old is not None:
        mark.write_bytes(old)

    def failing(at: str) -> None:
        if at == step:
            raise OSError(5, "made up")

    with pytest.raises(OSError, match="made up"):
        write_mark_durably(mark, 8, fault=failing)
    if step == "sync-folder":
        assert mark.read_bytes() == b"8\n"
    elif old is None:
        assert not mark.exists()
    else:
        assert mark.read_bytes() == old
    assert "check-in.mark.tmp" not in os.listdir(tmp_path)


@needs_links
@pytest.mark.parametrize("system", ["darwin", "linux", "win32"])
def test_each_system_flushes_a_mark_its_own_way(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    """macOS takes its full flush for the temporary file and for the folder and never the
    ordinary one. Linux takes the ordinary one for both, and Windows for the file alone. The
    file is flushed before it has the mark's name and the folder after."""
    mark = mark_in(tmp_path)
    did: list[tuple[str, bool, bool]] = []

    def flushed(how: str, descriptor: int) -> None:
        did.append((how, stat.S_ISDIR(os.fstat(descriptor).st_mode), mark.exists()))

    def full(descriptor: int, asked: int) -> None:
        assert asked == FULL_FLUSH
        flushed("full", descriptor)

    monkeypatch.setattr(paths, "flush_to_disk", flush_to_disk)
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(os, "name", "nt" if system == "win32" else "posix")
    monkeypatch.setattr("fcntl.F_FULLFSYNC", FULL_FLUSH, raising=False)
    monkeypatch.setattr("fcntl.fcntl", full)
    monkeypatch.setattr(os, "fsync", lambda descriptor: flushed("ordinary", descriptor))
    write_mark_durably(mark, 8)
    monkeypatch.undo()

    how = "full" if system == "darwin" else "ordinary"
    folder = [] if system == "win32" else [(how, True, True)]
    assert did == [(how, False, False), *folder]
    assert mark.read_bytes() == b"8\n"


def test_this_systems_own_flush_takes_a_mark_and_its_folder(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flush the application uses here, with nothing modeled, accepts both."""
    monkeypatch.setattr(paths, "flush_to_disk", flush_to_disk)
    write_mark_durably(mark_in(tmp_path), 8)
    assert mark_in(tmp_path).read_bytes() == b"8\n"


def test_a_plain_leftover_temporary_file_is_discarded_and_never_read(
    tmp_path: pathlib.Path,
) -> None:
    """A leftover with one name under this mark's temporary name is removed, and the
    temporary file is then made afresh."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"7\n")
    (tmp_path / "check-in.mark.tmp").write_bytes(b"99999\n")
    write_mark_durably(mark, 8)
    assert mark.read_bytes() == b"8\n"
    assert os.listdir(tmp_path) == ["check-in.mark"]


def test_a_temporary_file_that_appears_after_the_discard_fails_the_write_untruncated(
    tmp_path: pathlib.Path,
) -> None:
    """The temporary file is created only where none is: one planted between the discard
    and the create fails the write, keeps its bytes, and the mark stays."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"7\n")
    temporary = tmp_path / "check-in.mark.tmp"
    temporary.write_bytes(b"an older leftover\n")

    def planting(at: str) -> None:
        if at == "write":
            assert not temporary.exists()
            temporary.write_bytes(HARMLESS)

    with pytest.raises(FileExistsError):
        write_mark_durably(mark, 8, fault=planting)
    assert temporary.read_bytes() == HARMLESS
    assert mark.read_bytes() == b"7\n"


@needs_links
@pytest.mark.parametrize("linked", ["check-in.mark", "check-in.mark.tmp"])
@pytest.mark.parametrize("how", ["hard", "symbolic"])
def test_a_link_at_either_path_fails_the_write_and_keeps_the_other_names_bytes(
    tmp_path: pathlib.Path, linked: str, how: str
) -> None:
    """A file with a second name, or a symbolic link, at the mark path or the temporary
    path is neither replaced, removed nor written through."""
    other = tmp_path / "other"
    other.write_bytes(HARMLESS)
    if how == "hard":
        os.link(other, tmp_path / linked)
    else:
        (tmp_path / linked).symlink_to(other)
    told: list[str] = []
    with pytest.raises(OSError, match="check-in mark"):
        write_mark_durably(mark_in(tmp_path), 8, fault=told.append)
    assert told == []
    assert other.read_bytes() == HARMLESS
    assert sorted(os.listdir(tmp_path)) == sorted(["other", linked])
    assert os.path.samefile(other, tmp_path / linked)


def test_a_folder_at_the_temporary_path_fails_the_write(tmp_path: pathlib.Path) -> None:
    """A folder under the temporary name is not removed and the mark stays."""
    mark = mark_in(tmp_path)
    mark.write_bytes(b"7\n")
    (tmp_path / "check-in.mark.tmp").mkdir()
    with pytest.raises(OSError, match="check-in mark"):
        write_mark_durably(mark, 8)
    assert mark.read_bytes() == b"7\n"
    assert (tmp_path / "check-in.mark.tmp").is_dir()


def test_the_files_of_another_database_in_the_folder_are_left_alone(
    tmp_path: pathlib.Path,
) -> None:
    """Every write for one database, a failed one included, leaves the mark and the
    temporary file named after another byte for byte."""
    mark, temporary = check_in_mark_paths(tmp_path / "a.sqlite3")
    theirs, their_temporary = check_in_mark_paths(tmp_path / "b.sqlite3")
    default, default_temporary = check_in_mark_paths(tmp_path / "blossom.sqlite3")
    for path in (theirs, their_temporary, default, default_temporary):
        path.write_bytes(HARMLESS)

    def failing(at: str) -> None:
        if at == "rename":
            raise OSError(5, "made up")

    write_mark_durably(mark, 3)
    with pytest.raises(OSError, match="made up"):
        write_mark_durably(mark, 4, fault=failing)
    assert mark.read_bytes() == b"3\n"
    assert not temporary.exists()
    for path in (theirs, their_temporary, default, default_temporary):
        assert path.read_bytes() == HARMLESS


def the_three(folder: pathlib.Path, database: str = "blossom.sqlite3") -> list[pathlib.Path]:
    """The database, saved-state and trace paths of a household in ``folder``."""
    return [folder / database, folder / "checkpoints.sqlite3", folder / "traces.sqlite3"]


def refused_word(paths_given: list[pathlib.Path]) -> str:
    """The word of the refusal a start with the check-in on meets before it opens
    anything, and a check that the refusal names no path and no folder of the household."""
    with pytest.raises(paths.CheckInMarkRefusal) as refusal:
        paths.refuse_mismarked_state(*paths_given, test_copy=False, check_in_marks=True)
    for path in paths_given:
        assert str(path.parent) not in str(refusal.value)
    word = refusal.value.word
    assert isinstance(word, str)
    return word


def listing(folder: pathlib.Path) -> dict[str, bytes | None]:
    """Every entry of ``folder`` with a plain file's bytes, ``None`` for anything else."""
    return {
        name: (folder / name).read_bytes()
        if (folder / name).is_file() and not (folder / name).is_symlink()
        else None
        for name in sorted(os.listdir(folder))
    }


@pytest.mark.parametrize("leftover", [None, b"99\n"])
@pytest.mark.parametrize("mark", [None, b"7\n", b"restored\n", b"not a mark"])
@pytest.mark.parametrize("database", ["blossom.sqlite3", "a.sqlite3"])
def test_plain_files_at_the_mark_and_temporary_paths_pass_the_check_unread(
    tmp_path: pathlib.Path, database: str, mark: bytes | None, leftover: bytes | None
) -> None:
    """The check before a start reads names and file details only: a mark of any content
    and a plain leftover temporary file pass, and nothing is created or changed."""
    mark_path, temporary = check_in_mark_paths(tmp_path / database)
    if mark is not None:
        mark_path.write_bytes(mark)
    if leftover is not None:
        temporary.write_bytes(leftover)
    before = listing(tmp_path)
    paths.refuse_mismarked_state(
        *the_three(tmp_path, database), test_copy=False, check_in_marks=True
    )
    assert listing(tmp_path) == before


@needs_links
@pytest.mark.parametrize("how", ["symbolic", "dangling", "hard", "folder"])
@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("database", ["blossom.sqlite3", "a.sqlite3"])
def test_anything_but_a_plain_file_at_the_mark_or_temporary_path_is_refused(
    tmp_path: pathlib.Path, database: str, which: int, how: str
) -> None:
    """A link, a link that leads nowhere, a file with a second name and a folder, at the
    mark path or the temporary path, each refuse the start; the other name's bytes stay."""
    home = tmp_path / "home"
    home.mkdir()
    other = tmp_path / "other"
    other.write_bytes(HARMLESS)
    path = check_in_mark_paths(home / database)[which]
    if how == "symbolic":
        path.symlink_to(other)
    elif how == "dangling":
        path.symlink_to(tmp_path / "nowhere")
    elif how == "hard":
        os.link(other, path)
    else:
        path.mkdir()
    assert refused_word(the_three(home, database)) == "mark-unsafe"
    assert other.read_bytes() == HARMLESS
    assert os.listdir(home) == [path.name]


@needs_links
def test_with_the_check_in_off_a_link_at_the_mark_path_is_not_looked_at(
    tmp_path: pathlib.Path,
) -> None:
    """Without the argument the check is the one a start with the check-in off runs."""
    mark_in(tmp_path).symlink_to(tmp_path / "nowhere")
    paths.refuse_mismarked_state(*the_three(tmp_path), test_copy=False)
    paths.refuse_mismarked_state(*the_three(tmp_path), test_copy=False, check_in_marks=False)


@pytest.mark.parametrize(
    "name",
    [
        "check-in.mark",
        "x.check-in.mark",
        "check-in.mark.tmp",
        "x.check-in.mark.tmp",
        "Check-In.Mark",
        "X.CHECK-IN.MARK.TMP",
    ],
)
@pytest.mark.parametrize(
    ("position", "variable"),
    [
        (0, "BLOSSOM_DATABASE_PATH"),
        (1, "BLOSSOM_CHECKPOINT_PATH"),
        (2, "BLOSSOM_TRACE_PATH"),
    ],
)
def test_a_state_file_under_a_name_kept_for_a_mark_is_refused_by_its_variable(
    tmp_path: pathlib.Path, position: int, variable: str, name: str
) -> None:
    """No database, saved-state or trace file may bear a mark's or a temporary file's
    name, in any letter case."""
    given = the_three(tmp_path)
    given[position] = tmp_path / name
    with pytest.raises(paths.CheckInMarkRefusal, match=variable) as refusal:
        paths.refuse_mismarked_state(*given, test_copy=False, check_in_marks=True)
    assert refusal.value.word == "name-reserved"
    assert os.listdir(tmp_path) == []


@pytest.mark.parametrize("name", ["Blossom.sqlite3", "BLOSSOM.SQLITE3"])
def test_a_database_named_like_the_default_in_another_letter_case_is_refused(
    tmp_path: pathlib.Path, name: str
) -> None:
    """Two such files would otherwise share the default mark where case is told apart."""
    with pytest.raises(paths.CheckInMarkRefusal, match="BLOSSOM_DATABASE_PATH") as refusal:
        paths.refuse_mismarked_state(
            *the_three(tmp_path, name), test_copy=False, check_in_marks=True
        )
    assert refusal.value.word == "name-reserved"


@needs_links
def test_a_database_file_with_a_second_name_is_refused(tmp_path: pathlib.Path) -> None:
    """One database under two names would have two marks."""
    (tmp_path / "a.sqlite3").write_bytes(b"")
    os.link(tmp_path / "a.sqlite3", tmp_path / "b.sqlite3")
    assert refused_word(the_three(tmp_path, "a.sqlite3")) == "name-reserved"


@needs_links
def test_a_database_reached_through_a_link_is_checked_as_its_real_file(
    tmp_path: pathlib.Path,
) -> None:
    """The mark that counts is the real file's, in the real folder."""
    home = tmp_path / "home"
    elsewhere = tmp_path / "elsewhere"
    home.mkdir()
    elsewhere.mkdir()
    (home / "a.sqlite3").write_bytes(b"")
    (elsewhere / "blossom.sqlite3").symlink_to(home / "a.sqlite3")
    given = the_three(elsewhere)
    paths.refuse_mismarked_state(*given, test_copy=False, check_in_marks=True)
    (home / "a.sqlite3.check-in.mark").mkdir()
    assert refused_word(given) == "mark-unsafe"


@pytest.mark.parametrize("entry", ["Check-In.Mark", "CHECK-IN.MARK.TMP"])
def test_a_folder_entry_that_differs_from_a_mark_name_only_by_case_is_refused(
    tmp_path: pathlib.Path, entry: str
) -> None:
    """Told from a listing of names alone, so it holds on a file system that tells case
    apart and on one that does not."""
    real_listdir = os.listdir

    def with_variant(folder: pathlib.Path) -> list[str]:
        return [*real_listdir(folder), entry]

    paths.refuse_mismarked_state(*the_three(tmp_path), test_copy=False, check_in_marks=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "listdir", with_variant)
        assert refused_word(the_three(tmp_path)) == "name-reserved"


@needs_links
def test_a_test_copy_whose_mark_is_a_link_is_refused_as_its_other_files_are(
    tmp_path: pathlib.Path,
) -> None:
    """With the argument the mark and its temporary file are state files of the copy."""
    (tmp_path / "TEST-COPY").write_bytes(b"")
    other = tmp_path / "other"
    other.write_bytes(HARMLESS)
    mark_in(tmp_path).symlink_to(other)
    with pytest.raises(paths.CopyMarkError, match="never links"):
        paths.refuse_mismarked_state(*the_three(tmp_path), test_copy=True, check_in_marks=True)
    assert other.read_bytes() == HARMLESS


@needs_links
def test_a_sample_week_whose_mark_lands_outside_its_folder_is_refused_as_its_files_are(
    tmp_path: pathlib.Path,
) -> None:
    """A link at the mark path that leads out of the sample's folder is named as one."""
    sample = tmp_path / "sample"
    sample.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "mark").write_bytes(HARMLESS)
    mark_in(sample).symlink_to(outside / "mark")
    with pytest.raises(paths.SampleStateError, match="Remove the link"):
        paths.refuse_mismarked_state(
            *the_three(sample), test_copy=False, sample=sample, check_in_marks=True
        )
    assert (outside / "mark").read_bytes() == HARMLESS
