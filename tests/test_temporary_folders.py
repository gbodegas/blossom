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
from typing import NoReturn

import pytest

from tests.conftest import case_folder, refuse_other_retention

CROWD = 2000
OWNER_ONLY = 0o700

_folders_so_far: list[pathlib.Path] = []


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


@pytest.mark.parametrize("policy", ["failed", "none", ""])
def test_a_policy_that_would_remove_folders_is_refused(policy: str) -> None:
    with pytest.raises(pytest.fail.Exception, match="tmp_path_retention_policy"):
        refuse_other_retention(policy)


def test_the_policy_that_keeps_every_folder_is_allowed() -> None:
    refuse_other_retention("all")
