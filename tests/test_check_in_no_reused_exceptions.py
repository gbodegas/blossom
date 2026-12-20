# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""No check-in test module holds an exception instance that outlives one test.

An exception instance kept by a module, or by a parametrize mark, is raised again by every
test that uses it, and each raise adds that test's frames to its traceback. The frames hold
the request and so the whole test app, and pytest keeps parametrize values for the session,
so every later garbage collection walks those apps. Those modules hand out factories, and
each test makes its own exception.

The check reads the imported module objects and their test functions' marks, over every
module of the tests folder named ``test_check_in_*.py``. A test that makes an instance in
its own body is not reached: that instance lives only as long as the test.
"""

import importlib
import inspect
import pathlib
import sys
from collections.abc import Iterable
from types import ModuleType
from typing import Final

import pytest

ANCHORS: Final = ("test_check_in_script", "test_check_in_sends", "test_check_in_store")
"""Check-in test modules a whole discovery always finds: the script's, the reminders' and
the store's."""
TESTS: Final = pathlib.Path(__file__).resolve().parent
PARAM: Final = type(pytest.param(None))
"""What ``pytest.param(...)`` makes: a tuple whose ``values`` are the parameters."""


def inside(value: object) -> tuple[object, ...]:
    """The values one level inside a list, tuple, set, frozenset, dict or pytest.param."""
    if isinstance(value, PARAM):
        return tuple(value.values)
    if isinstance(value, dict):
        return tuple(value.values())
    if isinstance(value, list | tuple | set | frozenset):
        return tuple(value)
    return ()


def holds_an_exception(value: object) -> bool:
    """Whether ``value`` is an exception instance or holds one a level inside, counting the
    values of a pytest.param at that level too."""
    parts = inside(value)
    params = tuple(held for part in parts if isinstance(part, PARAM) for held in part.values)
    return any(isinstance(held, BaseException) for held in (value, *parts, *params))


def discovered(folder: pathlib.Path) -> list[str]:
    """The names of the check-in test modules in ``folder``, sorted."""
    return sorted(path.stem for path in folder.glob("test_check_in_*.py"))


def check_in_modules(folder: pathlib.Path, package: str) -> list[ModuleType]:
    """The check-in test modules of ``folder``, imported from ``package`` the way the suite
    imports them."""
    return [importlib.import_module(f"{package}.{name}") for name in discovered(folder)]


def kept_by_modules(modules: Iterable[ModuleType]) -> list[str]:
    """The module-level names that hold an exception instance, each with its module."""
    return [
        f"{module.__name__}.{name}"
        for module in modules
        for name, value in vars(module).items()
        if holds_an_exception(value)
    ]


def kept_by_marks(modules: Iterable[ModuleType]) -> list[str]:
    """The functions with a parametrize mark that holds an exception instance, each with its
    module."""
    return [
        f"{module.__name__}.{name}"
        for module in modules
        for name, function in vars(module).items()
        if inspect.isfunction(function)
        for mark in getattr(function, "pytestmark", [])
        if mark.name == "parametrize" and any(map(holds_an_exception, mark.args[1]))
    ]


def test_discovery_finds_the_modules_it_must() -> None:
    found = discovered(TESTS)

    assert [name for name in (*ANCHORS, pathlib.Path(__file__).stem) if name not in found] == []


def test_a_new_check_in_module_is_found_and_its_exception_is_reported(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = "planted_check_in_modules"
    folder = tmp_path / package
    folder.mkdir()
    (folder / "test_check_in_planted.py").write_text(
        'KEPT = ValueError("kept by the module")\n', encoding="utf-8"
    )
    (folder / "test_planted_elsewhere.py").write_text(
        'KEPT = ValueError("not a check-in module")\n', encoding="utf-8"
    )
    monkeypatch.syspath_prepend(tmp_path)

    try:
        assert discovered(folder) == ["test_check_in_planted"]
        kept = kept_by_modules(check_in_modules(folder, package))
    finally:
        for name in [name for name in sys.modules if name.startswith(package)]:
            del sys.modules[name]

    assert kept == [f"{package}.test_check_in_planted.KEPT"]


def test_no_check_in_module_keeps_an_exception_instance() -> None:
    kept = kept_by_modules(check_in_modules(TESTS, "tests"))

    assert kept == [], f"module-level exception instances, pass factories instead: {kept}"


def test_no_check_in_parametrize_mark_holds_an_exception_instance() -> None:
    kept = kept_by_marks(check_in_modules(TESTS, "tests"))

    assert kept == [], f"parametrize values that are exception instances: {kept}"
