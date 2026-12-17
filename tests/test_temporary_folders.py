# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Each test's temporary folder is made without reading the folders made before it.

The suite's own ``tmp_path`` names a folder after the test and a counter, and
makes it with one ``mkdir``. These cases pin what that has to keep: a new,
empty, private folder directly inside the session's base folder, one per test,
never an earlier one handed out again, and nothing removed afterwards.
"""

import itertools
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from typing import NoReturn

import pytest

from tests.support import case_folder, refuse_other_retention

CROWD = 2000
OWNER_ONLY = 0o700
REPOSITORY = pathlib.Path(__file__).resolve().parent.parent

_folders_so_far: list[pathlib.Path] = []
_modes_asked: dict[str, int] = {}


@pytest.fixture(scope="module", autouse=True)
def _the_base_folder_is_never_listed(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[None]:
    """While this file's tests run, listing the session's base folder fails.

    The fixture is module-wide, so it is in place before each test's own
    ``tmp_path`` is made: a ``tmp_path`` that numbered its folder by listing the
    base folder, by whatever route, would fail here before the test starts. It
    also notes the mode each new folder is asked for, which Windows does not
    report back through ``stat``.
    """
    base = tmp_path_factory.getbasetemp()

    def refusing[T](real: Callable[..., T]) -> Callable[..., T]:
        def listing(path: object = ".", *args: object, **kwargs: object) -> T:
            if isinstance(path, str | os.PathLike) and pathlib.Path(path).resolve() == base:
                message = "the base folder was listed"
                raise AssertionError(message)
            return real(path, *args, **kwargs)

        return listing

    real_mkdir = os.mkdir

    def asking(
        path: str | os.PathLike[str], mode: int = 0o777, *, dir_fd: int | None = None
    ) -> None:
        _modes_asked[os.fspath(path)] = mode
        real_mkdir(path, mode, dir_fd=dir_fd)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "scandir", refusing(os.scandir))
        patch.setattr(os, "listdir", refusing(os.listdir))
        patch.setattr(os, "mkdir", asking)
        yield


def _a_factory_in(base: pathlib.Path) -> pytest.TempPathFactory:
    """A factory of the suite's own, whose base folder is the one given."""
    return pytest.TempPathFactory(
        given_basetemp=None,
        retention_count=3,
        retention_policy="all",
        trace=lambda *_: None,
        basetemp=base.resolve(),
        _ispytest=True,
    )


def test_a_test_gets_an_empty_private_folder_inside_the_base_folder(
    request: pytest.FixtureRequest,
    tmp_path: pathlib.Path,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    assert tmp_path.is_dir()
    assert list(tmp_path.iterdir()) == []
    assert tmp_path.parent == tmp_path_factory.getbasetemp()
    assert _modes_asked[str(tmp_path)] == OWNER_ONLY
    if os.name == "posix":
        assert tmp_path.stat().st_mode & 0o777 == OWNER_ONLY
    expected = re.sub(r"[\W]", "_", request.node.name)[:30] + "-"
    assert tmp_path.name.startswith(expected)
    assert tmp_path.name.removeprefix(expected).isdecimal()


@pytest.mark.parametrize("case", ["one", "two", "three"])
def test_each_test_gets_a_folder_of_its_own(case: str, tmp_path: pathlib.Path) -> None:
    assert list(tmp_path.iterdir()) == []
    assert tmp_path not in _folders_so_far
    for earlier in _folders_so_far:
        assert [entry.name for entry in earlier.iterdir()] == ["kept.txt"]
        assert (earlier / "kept.txt").read_text(encoding="utf-8") == earlier.name
    (tmp_path / "kept.txt").write_text(tmp_path.name, encoding="utf-8")
    _folders_so_far.append(tmp_path)


def test_a_folder_is_made_without_listing_a_crowded_base_folder(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    for number in range(CROWD):
        (base / f"earlier-{number}").touch()
    factory = _a_factory_in(base)

    def no_listing(*_args: object, **_kwargs: object) -> NoReturn:
        message = "the base folder was listed"
        raise AssertionError(message)

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", no_listing)
        patch.setattr(os, "listdir", no_listing)
        made = case_folder(factory, "a test[with a case]", itertools.count(CROWD))

    assert made == base.resolve() / f"a_test_with_a_case_-{CROWD}"
    assert made.is_dir()
    assert list(made.iterdir()) == []
    assert _modes_asked[str(made)] == OWNER_ONLY
    if os.name == "posix":
        assert made.stat().st_mode & 0o777 == OWNER_ONLY
    assert len(os.listdir(base)) == CROWD + 1


def test_a_long_name_is_cut_before_the_counter(tmp_path: pathlib.Path) -> None:
    made = case_folder(_a_factory_in(tmp_path), "n" * 40, itertools.count(7))

    assert made.name == "n" * 30 + "-7"


def test_a_name_already_taken_is_refused_and_the_folder_left_alone(
    tmp_path: pathlib.Path,
) -> None:
    factory = _a_factory_in(tmp_path)
    first = case_folder(factory, "same", itertools.count())
    (first / "kept.txt").write_text("first", encoding="utf-8")

    with pytest.raises(FileExistsError, match="same-0"):
        case_folder(factory, "same", itertools.count())

    assert [entry.name for entry in first.iterdir()] == ["kept.txt"]
    assert (first / "kept.txt").read_text(encoding="utf-8") == "first"
    assert [entry.name for entry in tmp_path.iterdir()] == ["same-0"]


@pytest.mark.parametrize("policy", ["failed", "none"])
def test_a_policy_that_would_remove_folders_is_refused(policy: str) -> None:
    with pytest.raises(pytest.fail.Exception, match="tmp_path_retention_policy"):
        refuse_other_retention(policy)


def test_the_policy_that_keeps_every_folder_is_allowed() -> None:
    refuse_other_retention("all")


def test_the_suite_refuses_a_policy_other_than_keeping_every_folder(tmp_path: pathlib.Path) -> None:
    """A run of its own under ``failed``: its tests stop at their folder, saying why.

    The inner run gets no ``PYTEST_ADDOPTS``, so options given to the outer run
    cannot select other cases or hide the lines it is judged by.
    """
    case = "tests/test_temporary_folders.py::test_the_policy_that_keeps_every_folder_is_allowed"
    inner = [case, "-q", "-p", "no:cacheprovider", "-o", "tmp_path_retention_policy=failed"]
    environ = {name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"}
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-B", "-m", "pytest", *inner, "--basetemp", str(tmp_path / "inner")],
        cwd=REPOSITORY,
        env=environ,
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode == 1, run.stdout + run.stderr
    assert "tmp_path_retention_policy is 'failed'" in run.stdout
    assert "1 error" in run.stdout
