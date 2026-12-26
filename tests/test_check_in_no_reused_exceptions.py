# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""No check-in test module holds an exception instance that outlives one test.

An exception instance kept by a module, or by a parametrize mark, is raised again by every
test that uses it, and each raise adds that test's frames to its traceback. The frames hold
the request and so the whole test app, and pytest keeps parametrize values for the session,
so every later garbage collection walks those apps. Those modules hand out factories, and
each test makes its own exception.

The check reads the imported module objects and their test functions' marks, over a closed
list of module names. A test that makes an instance in its own body is not reached: that
instance lives only as long as the test.
"""

import importlib
import inspect
import pathlib
from types import ModuleType
from typing import Final

import pytest

CHECK_IN_MODULES: Final = (
    "test_check_in_answers_kept",
    "test_check_in_card",
    "test_check_in_confirmation_lines",
    "test_check_in_confirmed",
    "test_check_in_corrections",
    "test_check_in_counter_range",
    "test_check_in_current_week_responses",
    "test_check_in_documents",
    "test_check_in_enroll_safeguard",
    "test_check_in_enrolled_device",
    "test_check_in_flag",
    "test_check_in_hand_over",
    "test_check_in_her_answers",
    "test_check_in_household_switch",
    "test_check_in_key_labels",
    "test_check_in_links",
    "test_check_in_list",
    "test_check_in_lock_and_quiet",
    "test_check_in_mark_paths",
    "test_check_in_moved_record",
    "test_check_in_no_hyphen_break",
    "test_check_in_no_reused_exceptions",
    "test_check_in_overnight",
    "test_check_in_pages",
    "test_check_in_parent_page_layout",
    "test_check_in_parent_turn_off",
    "test_check_in_recovery_lines",
    "test_check_in_refused_press",
    "test_check_in_reminders_press",
    "test_check_in_reminders_shown",
    "test_check_in_restore_mark",
    "test_check_in_retention",
    "test_check_in_rules",
    "test_check_in_saves",
    "test_check_in_schedule_rule",
    "test_check_in_schedule_server",
    "test_check_in_schedule_task",
    "test_check_in_script",
    "test_check_in_script_lines",
    "test_check_in_send_setting",
    "test_check_in_sends",
    "test_check_in_sign_in",
    "test_check_in_stop_order",
    "test_check_in_stopped_week_and_style",
    "test_check_in_store",
    "test_check_in_trial_launcher",
    "test_check_in_trial_page",
    "test_check_in_unreadable",
    "test_check_in_week",
    "test_check_in_week_button",
    "test_check_in_writes_agree",
)
"""Every check-in test module, by name. A new one is added here, or the first test fails."""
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


def check_in_modules() -> list[ModuleType]:
    """The listed modules, imported the way the suite imports them."""
    return [importlib.import_module(f"tests.{name}") for name in CHECK_IN_MODULES]


def test_the_list_names_every_check_in_test_module() -> None:
    found = sorted(path.stem for path in TESTS.glob("test_check_in_*.py"))

    assert found == sorted(CHECK_IN_MODULES)


def test_no_check_in_module_keeps_an_exception_instance() -> None:
    kept = [
        f"{module.__name__}.{name}"
        for module in check_in_modules()
        for name, value in vars(module).items()
        if holds_an_exception(value)
    ]

    assert kept == [], f"module-level exception instances, pass factories instead: {kept}"


def test_no_check_in_parametrize_mark_holds_an_exception_instance() -> None:
    kept = [
        f"{module.__name__}.{name}"
        for module in check_in_modules()
        for name, function in vars(module).items()
        if inspect.isfunction(function)
        for mark in getattr(function, "pytestmark", [])
        if mark.name == "parametrize" and any(map(holds_an_exception, mark.args[1]))
    ]

    assert kept == [], f"parametrize values that are exception instances: {kept}"
