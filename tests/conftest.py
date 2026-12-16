# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Session-wide guarantees for the test run itself.

Tests that drive the model framework directly run outside the application
lifespan, so nothing in the code under test forces hosted tracing off for
them. A shell with ``LANGSMITH_TRACING=true`` and a key would attach the hosted
tracer to those runs and ship a fixture student's data. The session fixture
below closes that path before the first test; the function fixture checks after
every test that no hosted tracer is attached, so a leak is pinned to the test
that caused it rather than to whichever test ran last.

The run is kept off a household's files the same way: a session fixture puts
the guard in ``tests/state_guard.py`` in place before the first test, and the
function fixture gives each test a temporary folder to keep its state in.

Each test's temporary folder is made here too, by name and counter, so that
making one never reads the folders made before it.

Only fixtures live here, and the two functions the temporary folder fixture
calls. Helpers are in ``tests/support.py``: importing from a conftest makes the
same file reachable under two module names, which mypy rejects.
"""

import itertools
import os
import pathlib
import re
from collections.abc import Iterator

import pytest

from blossom import settings as settings_module
from blossom.settings import enforce_local_only_tracing, get_settings
from tests.state_guard import RUNTIME_PATH_VARIABLES, StateGuard
from tests.support import FIXTURE_TIMEZONE, FIXTURES, hosted_tracer_attached

LONGEST_FOLDER_NAME = 30

_folders_made = itertools.count()


def refuse_other_retention(policy: str) -> None:
    """Fail the test unless pytest is set to keep every temporary folder.

    ``pyproject.toml`` sets no ``tmp_path_retention_policy``, so pytest's
    default ``all`` applies and its own ``tmp_path`` removes nothing after a
    test. The fixture below removes nothing either. Under ``failed`` or
    ``none`` that would no longer be what the setting asks for, so the test
    fails here and says why.
    """
    if policy != "all":
        pytest.fail(
            f"tmp_path_retention_policy is {policy!r}. The suite's tmp_path keeps every "
            "folder and removes none, which is only right under the policy 'all'.",
            pytrace=False,
        )


def case_folder(factory: pytest.TempPathFactory, name: str, numbers: Iterator[int]) -> pathlib.Path:
    """Make one new folder in the factory's base folder, without listing it.

    The folder is named after the test, cut and cleaned the way pytest does
    it, followed by a dash and the next number. pytest makes it with a single
    ``mkdir`` for the owner only, and refuses a name that would land anywhere
    but directly inside the base folder. A name already taken raises: the
    folder that has it is never handed out again.
    """
    cleaned = re.sub(r"[\W]", "_", name)[:LONGEST_FOLDER_NAME]
    return factory.mktemp(f"{cleaned}-{next(numbers)}", numbered=False)


@pytest.fixture(scope="session", autouse=True)
def local_only_tracing() -> None:
    """Force hosted tracing off for the whole session.

    The langsmith pytest plugin loads in every run of this suite. With test
    tracking off its helpers are no-ops and nothing is uploaded, so the
    variable is set here as well, whether or not any test uses the plugin.
    """
    enforce_local_only_tracing()
    os.environ["LANGSMITH_TEST_TRACKING"] = "false"
    assert not hosted_tracer_attached(), "a hosted tracer was attached before the suite began"


@pytest.fixture(scope="session", autouse=True)
def state_guard() -> Iterator[StateGuard]:
    """Keep the whole run away from the checkout's state folder and a household's files.

    A shell that ran Blossom can hand the suite its ``BLOSSOM_DATABASE_PATH``,
    and the application reads it into settings as it is imported. The guard
    notes where each runtime-path variable pointed, the variables are removed
    for the run, and those folders and the checkout's own ``.local`` are
    refused from then on, before anything is made or opened in them. Session
    scope puts this ahead of any fixture wider than one test, which would
    otherwise start the application before the per-test fixture below has
    moved the defaults.
    """
    guard = StateGuard()
    with pytest.MonkeyPatch.context() as patch:
        for variable in RUNTIME_PATH_VARIABLES:
            patch.delenv(variable, raising=False)
        with guard.installed():
            yield guard


@pytest.fixture
def tmp_path(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> pathlib.Path:
    """Give one test a new, empty folder, made without reading the folders before it.

    This stands in for pytest's fixture of the same name. That one numbers its
    folders by listing the whole base folder first, and every test here gets a
    folder, so each one made cost time in step with all the ones before it.
    Here the name comes from the test and a counter kept for this process, and
    the folder is made with one ``mkdir`` through pytest's own factory, in the
    same base folder and for the owner only. Each worker of a parallel run is
    its own process with its own base folder, so the counters cannot meet.

    Nothing is removed afterwards, as under pytest's default policy, and any
    other policy is refused rather than quietly ignored. pytest's shortcut
    link to the newest numbered folder is not made.
    """
    refuse_other_retention(str(request.config.getini("tmp_path_retention_policy")))
    return case_folder(tmp_path_factory, request.node.name, _folders_made)


@pytest.fixture(autouse=True)
def saved_state_in_a_temporary_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Give one test a temporary state directory and the fixtures' time zone.

    The defaults sit inside the checkout, so without this the suite writes into
    the working tree, and every test that starts the application depends on
    where the repository happens to sit and on this machine's sync-client
    variables. Moving the constant covers tests that build settings from an
    explicit mapping as well as those that read the environment. The tests that
    exercise the path guard name their own paths and are unaffected. The move
    lasts for one test, and a fixture wider than that runs before it, so the
    session's guard refuses the checkout's own folder outright.

    The zone has no default in the application, so a test that starts it has to
    supply one. It is set here rather than in each test because almost nothing
    in the suite is about time zones, and the ones that are name their own. The
    synthetic fixture set is named here for the same reason: the household's
    default is no fixture, and the suite is written against that set.
    """
    monkeypatch.setattr(settings_module, "LOCAL_STATE_PATH", tmp_path)
    monkeypatch.setenv(settings_module.TIMEZONE_VARIABLE, FIXTURE_TIMEZONE)
    monkeypatch.setenv(settings_module.FIXTURE_PATH_VARIABLE, str(FIXTURES))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def no_hosted_tracer_left_behind() -> Iterator[None]:
    """After each test, nothing along the way attached a hosted tracer."""
    yield
    assert not hosted_tracer_attached(), "this test left a hosted tracer attached"
