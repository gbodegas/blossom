# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Runtime configuration, resolved once from the environment.

Reads the ``BLOSSOM_*`` variables documented in ``.env.example``. Relative
values resolve against the repository root, not the current working directory,
so ``.local/blossom.sqlite3`` names the same file wherever the process is
launched; absolute values are used as given.

The template and static directories come from ``__file__`` and are not
configurable: they ship with the package, and a deployment that needs to
relocate them has a packaging problem, not a configuration problem.

The two minute budgets are the household's numbers, not rules of the system:
no evening length is right for every family, so both are read here with
defaults rather than fixed in the planner.

Homework screenshot import is off unless ``BLOSSOM_SCREENSHOT_IMPORT`` turns it on. While
it is off, every screenshot import address answers as an address that doesn't exist, and no
page offers it.

There is no settings library. A few paths and two numbers do not justify a
dependency, and ``.env`` files can be loaded with ``uv run --env-file .env``.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from blossom.check_in_schedule import HOUSEHOLD, PRIVATE_CHECK, DaysOff, days_off
from blossom.web_push import a_contact, check_in_address

PACKAGE_ROOT = Path(__file__).resolve().parent
REPOSITORY_ROOT = PACKAGE_ROOT.parent

# Packaged assets. Module-level so importers do not need to read the
# environment just to locate a template directory that cannot be configured.
STATIC_PATH = PACKAGE_ROOT / "static"
TEMPLATE_PATH = PACKAGE_ROOT / "templates"

# Where anything this machine writes goes when no variable says otherwise. A
# module constant rather than a literal inside the reader, so a test can point
# the whole set of defaults somewhere temporary in one move.
LOCAL_STATE_PATH = REPOSITORY_ROOT / ".local"
SAMPLE_STATE_FOLDER = "sample"
"""The folder under ``LOCAL_STATE_PATH`` that holds all of a sample week's state: its defaults
sit there, and a start with the sample flag on refuses any state file that lands elsewhere."""

FIXTURE_PATH_VARIABLE = "BLOSSOM_FIXTURE_PATH"
DATABASE_PATH_VARIABLE = "BLOSSOM_DATABASE_PATH"
CHECKPOINT_PATH_VARIABLE = "BLOSSOM_CHECKPOINT_PATH"
TRACE_PATH_VARIABLE = "BLOSSOM_TRACE_PATH"
TODAY_VARIABLE = "BLOSSOM_TODAY"
TIMEZONE_VARIABLE = "BLOSSOM_TIMEZONE"
EVENING_MINUTES_VARIABLE = "BLOSSOM_EVENING_MINUTES"
TOO_MUCH_MINUTES_VARIABLE = "BLOSSOM_TOO_MUCH_MINUTES"
SAMPLE_VARIABLE = "BLOSSOM_SAMPLE"
TEST_COPY_VARIABLE = "BLOSSOM_TEST_COPY"
SCREENSHOT_IMPORT_VARIABLE = "BLOSSOM_SCREENSHOT_IMPORT"
# The names of the variables, not their values, so the lint rule does not apply.
STUDENT_PASSPHRASE_VARIABLE = "BLOSSOM_STUDENT_PASSPHRASE"  # noqa: S105
PARENT_PASSPHRASE_VARIABLE = "BLOSSOM_PARENT_PASSPHRASE"  # noqa: S105
PASSPHRASE_MINIMUM = 12
"""The fewest characters a passphrase may have: every device on the home network can try one."""
ANTHROPIC_API_KEY_VARIABLE = "ANTHROPIC_API_KEY"
CHECK_IN_VARIABLE = "BLOSSOM_CHECK_IN"
CHECK_IN_TRIAL_VARIABLE = "BLOSSOM_CHECK_IN_TRIAL"
CHECK_IN_PUSH_VARIABLE = "BLOSSOM_CHECK_IN_PUSH"
CHECK_IN_CONTACT_VARIABLE = "BLOSSOM_CHECK_IN_CONTACT"
CHECK_IN_ADDRESS_VARIABLE = "BLOSSOM_CHECK_IN_ADDRESS"
CHECK_IN_STAND_IN = "stand-in"
"""The push setting that sends nothing: what would have been sent is recorded instead."""
CHECK_IN_APPLE = "apple"
"""The push setting that sends a reminder to Apple's push service."""
CHECK_IN_PUSH_VALUES = (CHECK_IN_STAND_IN, CHECK_IN_APPLE)
CHECK_IN_SEND_VARIABLE = "BLOSSOM_CHECK_IN_SEND"
CHECK_IN_DAYS_OFF_VARIABLE = "BLOSSOM_CHECK_IN_DAYS_OFF"
CHECK_IN_LAUNCH_VARIABLE = "BLOSSOM_CHECK_IN_LAUNCH"
CHECK_IN_LAUNCHES = (HOUSEHOLD, PRIVATE_CHECK)
"""The two launch modes a start can be given. Any other word leaves it not established."""
HOUSEHOLD_COOKIE = "blossom_household"
"""The name of the cookie a household's sign-in is remembered in."""
TRIAL_COOKIE = "__Host-blossom_trial"
"""The name of the sign-in cookie on a check-in trial copy. The prefix makes a browser keep
it only when it is marked secure, has the path ``/`` and names no domain, so it is sent to
the trial copy's own host over TLS and nowhere else."""
LAST_USED_SUFFIX = "_used"
"""What follows a sign-in cookie's name in the name of the cookie that says when her device
was last used."""

YES_VALUES = frozenset({"1", "true", "yes", "on"})
NO_VALUES = frozenset({"0", "false", "no", "off"})

# What an evening of schoolwork is held to, and what it is held to once she
# has said today is too much, when the household has not said otherwise.
DEFAULT_EVENING_MINUTES = 150
DEFAULT_TOO_MUCH_MINUTES = 75

# Her page links to the weeks either side of the one shown, and a plan looks
# six days ahead, so a clock within a week of the calendar's first or last day
# cannot be served. The real clock is never there; a pinned one is refused.
CALENDAR_MARGIN = timedelta(days=7)

# LangChain and langsmith decide whether to ship traces to a hosted service by
# reading TRACING and TRACING_V2 under both the LANGSMITH and LANGCHAIN
# prefixes, LANGSMITH first. All four spellings are written, because leaving
# any one of them alone leaves a way to turn hosted tracing on. This system
# handles a child's school planning, so traces stay on this machine.
HOSTED_TRACING_VARIABLES = (
    "LANGSMITH_TRACING",
    "LANGSMITH_TRACING_V2",
    "LANGCHAIN_TRACING",
    "LANGCHAIN_TRACING_V2",
)

# A second lock. If hosted tracing were ever enabled by a route the variables
# above do not govern, langsmith honors these two and sends runs without their
# inputs and outputs, so a student's assignments would still not leave.
TRACE_PAYLOAD_VARIABLES = (
    "LANGSMITH_HIDE_INPUTS",
    "LANGSMITH_HIDE_OUTPUTS",
)


def enforce_local_only_tracing(environ: "os._Environ[str] | dict[str, str] | None" = None) -> None:
    """Force hosted tracing off in ``environ`` (the process environment by default).

    Called at application startup, in the lifespan, before any store or model
    client is built, so a tracing variable set in a shell cannot turn on remote
    tracing. Not called at import or construction time: importing
    ``blossom.app`` or calling ``create_app`` leaves the environment alone.

    Writing ``false`` rather than deleting the variables matters: the framework
    treats ``false`` as unset, and a legacy ``LANGCHAIN_TRACING=true`` left in
    place would make every model call raise. The payload variables are written
    ``true`` as a second lock behind the first.
    """
    target = os.environ if environ is None else environ
    for variable in HOSTED_TRACING_VARIABLES:
        target[variable] = "false"
    for variable in TRACE_PAYLOAD_VARIABLES:
        target[variable] = "true"
    if environ is not None:
        return
    # langsmith caches environment reads for the life of the process, so a
    # check that ran before this call would keep reporting the old value.
    # Clearing that cache is what makes the setting take effect regardless of
    # ordering. The import is local and tolerant: it is only here to reach the
    # cache, and settings must import cleanly without the model framework.
    try:
        from langsmith import utils as langsmith_utils
    except ImportError:
        return
    cache_clear = getattr(getattr(langsmith_utils, "get_env_var", None), "cache_clear", None)
    if cache_clear is not None:
        cache_clear()


def resolve_configured_path(value: str) -> Path:
    """Resolve a configured path, treating relative values as repository-relative."""
    candidate = Path(value).expanduser()
    if candidate.is_absolute():
        return candidate
    return (REPOSITORY_ROOT / candidate).resolve()


@dataclass(frozen=True)
class PageMarks:
    """What every page says above its own content about the instance serving it."""

    label: str | None = None
    """"Sample week" or "Test copy", or ``None`` for the family's own data."""
    today: date | None = None
    """The pinned day, or ``None`` on the real clock."""

    @property
    def pinned_line(self) -> str | None:
        """The pinned day as a sentence: ``Today is set to Monday, September 7, 2026.``"""
        if self.today is None:
            return None
        return f"Today is set to {self.today:%A, %B} {self.today.day}, {self.today.year}."


@dataclass(frozen=True)
class Settings:
    """Runtime configuration: the filesystem locations the application needs as
    absolute paths, the optional pinned clock, and the optional model API key."""

    fixture_path: Path | None
    """From ``BLOSSOM_FIXTURE_PATH``. A synthetic set that seeds an empty record
    and gives the planner its rules and notes. The sample and the tests name one;
    the household leaves it unset, so nothing synthetic reaches the family's file."""
    database_path: Path
    checkpoint_path: Path
    """From ``BLOSSOM_CHECKPOINT_PATH``. A graph's checkpoints live in their own
    SQLite file, apart from project state, so the two writers never contend and
    deleting a thread touches nothing else."""
    trace_path: Path
    """From ``BLOSSOM_TRACE_PATH``. The framework's trace of each run, in a file
    of its own because it holds prompts and answers verbatim and is kept for
    two weeks rather than the school year."""
    today: date | None = None
    """Pins the clock when set, from ``BLOSSOM_TODAY``. ``None`` means use the system clock."""
    timezone_key: str | None = None
    """The household's IANA zone, from ``BLOSSOM_TIMEZONE``. Held as the key rather
    than a resolved zone because settings are plain data and resolving reads the
    system's time zone database. ``None`` here is not a default: the clock refuses
    to build without one, so the application says so at startup."""
    anthropic_api_key: str | None = field(default=None, repr=False)
    """From ``ANTHROPIC_API_KEY``. Excluded from ``repr`` so it never reaches a log line.
    ``None`` is valid: nothing calls a model until a graph is built, and the app
    serves every fixture-backed page without a key."""
    evening_minutes: int = DEFAULT_EVENING_MINUTES
    """From ``BLOSSOM_EVENING_MINUTES``: the minutes an evening's plan may hold."""
    too_much_minutes: int = DEFAULT_TOO_MUCH_MINUTES
    """From ``BLOSSOM_TOO_MUCH_MINUTES``: what a plan is held to on an evening she
    has said is too much. Less than ``evening_minutes``, or the signal would
    change nothing."""
    sample: bool = False
    """From ``BLOSSOM_SAMPLE``. True marks every page "Sample week": what is shown
    is a synthetic scenario, not the family's own. Set by the sample launch and
    nothing else; a pinned clock on its own says nothing about whose data this is.
    Its state files default to ``sample_state_path``, and a start refuses any that
    would land outside it. A database, checkpoint or trace path set beside it that walks
    through ``..`` is refused as typed, when the settings are read, and a relative one is
    joined to the checkout without following links, so the startup check can name a link."""
    test_copy: bool = False
    """From ``BLOSSOM_TEST_COPY``. True marks every page "Test copy": the state is a copy
    of the family's own data, made for a test pass. Set by a test-copy launch and nothing
    else, and refused beside ``sample``."""
    screenshot_import: bool = False
    """From ``BLOSSOM_SCREENSHOT_IMPORT``. True turns homework screenshot import on. Off, the
    import addresses answer as missing ones and no page links to them."""
    student_passphrase: str | None = field(default=None, repr=False)
    """From ``BLOSSOM_STUDENT_PASSPHRASE``. With ``parent_passphrase`` it turns the
    household sign-in on: every page asks who is there before showing anything.
    Excluded from ``repr`` so it never reaches a log line."""
    parent_passphrase: str | None = field(default=None, repr=False)
    """From ``BLOSSOM_PARENT_PASSPHRASE``. Set both or neither: one alone would
    leave one of the two people unable to sign in, so the app refuses to start.
    Each must have at least ``PASSPHRASE_MINIMUM`` characters, refused by name."""
    check_in: bool = False
    """From ``BLOSSOM_CHECK_IN``. True serves the homework check-in on the household's own
    server: her check-in pages and their place on her week, with reminders handed to a
    stand-in that sends nothing unless ``check_in_send`` names Apple's push service. It
    needs both passphrases and ``check_in_address``, runs with or without ``sample`` or
    ``test_copy``, and is refused beside ``check_in_trial``. Off, nothing of the check-in
    is mounted, stored or served."""
    check_in_trial: bool = False
    """From ``BLOSSOM_CHECK_IN_TRIAL``. True turns the homework check-in trial on. It runs
    only as a sample with both passphrases set, and is refused beside ``test_copy``. Off,
    nothing of the trial is mounted, stored or served."""
    check_in_push: str = CHECK_IN_STAND_IN
    """From ``BLOSSOM_CHECK_IN_PUSH``, read only while the trial is on: ``stand-in``, which
    sends nothing, or ``apple``, which needs ``check_in_contact``. Anything else is refused
    by name."""
    check_in_contact: str | None = None
    """From ``BLOSSOM_CHECK_IN_CONTACT``, read only while ``check_in_contact_read`` says so:
    the ``mailto:`` or ``https:`` contact a push service is given with each reminder. While
    it is read, one the sender could not sign a token for is refused by name, and the
    refusal does not repeat it. While it is not read, a value set directly is not looked
    at."""
    check_in_address: str | None = None
    """From ``BLOSSOM_CHECK_IN_ADDRESS``, read only while the check-in or its trial is on,
    and each needs it: the https address the server is reached at, a host and an optional
    port with nothing after. Every reminder opens it, whoever sent it and from wherever."""
    check_in_send: str = CHECK_IN_STAND_IN
    """From ``BLOSSOM_CHECK_IN_SEND``, read only while the check-in is on: ``stand-in``, which
    sends nothing, or ``apple``, which sends the evening reminder to Apple's push service.
    ``apple`` needs ``check_in_contact`` and is refused beside ``sample``, ``test_copy`` and a
    pinned ``today``. Anything else is refused by name. The trial does not read it."""
    check_in_days_off: DaysOff = field(default_factory=DaysOff)
    """From ``BLOSSOM_CHECK_IN_DAYS_OFF``, read only while the check-in is on: the days no
    evening reminder is due, written as ISO dates and ``first:last`` ranges joined by commas
    and read once into a value that answers for a date. Refused by name when malformed."""
    check_in_launch: str | None = None
    """From ``BLOSSOM_CHECK_IN_LAUNCH``, read only while the check-in is on: ``household`` for
    the household's own start, ``private-check`` for a start made to check a deployment.
    The launcher puts it in the server's environment at every start. ``None`` stands for a
    launch mode that was not established: unset, blank, or any other word, none of which
    is refused. Only ``household`` schedules the evening reminder or can reach Apple."""

    @property
    def household_sign_in(self) -> bool:
        """Whether the pages ask who is there. True when both passphrases are set."""
        return self.student_passphrase is not None and self.parent_passphrase is not None

    @property
    def check_in_served(self) -> bool:
        """Whether the check-in's pages are served and its records kept: with the check-in
        on, or its trial."""
        return self.check_in or self.check_in_trial

    @property
    def check_in_contact_read(self) -> bool:
        """Whether ``check_in_contact`` is read: with the trial on, or with the check-in on
        and ``check_in_send`` naming Apple's push service. The one rule for both places the
        contact matters: it is checked at the start exactly when it is read, and a sender
        uses it only when it is read. Anywhere else the value is not looked at, whatever it
        holds."""
        return self.check_in_trial or (self.check_in and self.check_in_send == CHECK_IN_APPLE)

    @property
    def sign_in_cookie(self) -> str:
        """The name of the one cookie a sign-in is read from: the trial's own while the
        check-in trial is on, the household's otherwise."""
        return TRIAL_COOKIE if self.check_in_trial else HOUSEHOLD_COOKIE

    @property
    def last_used_cookie(self) -> str:
        """The name of the cookie that says when her device was last used, beside her
        sign-in cookie and named after it, so a trial copy's keeps the prefix its name
        requires."""
        return f"{self.sign_in_cookie}{LAST_USED_SUFFIX}"

    @property
    def sign_in_cookie_secure(self) -> bool:
        """Whether the sign-in cookie is marked secure however a request arrived: only while
        the check-in trial is on, whose cookie's name requires it. Anywhere else the mark
        follows the request: set over HTTPS, left out over a home network's plain HTTP."""
        return self.check_in_trial

    @property
    def instance_label(self) -> str | None:
        """What every page says about whose data it shows, or ``None`` for the family's own."""
        if self.sample:
            return "Sample week"
        if self.test_copy:
            return "Test copy"
        return None

    @property
    def sample_state_path(self) -> Path | None:
        """The one folder a sample week's state may land in, or ``None`` when this isn't one."""
        return LOCAL_STATE_PATH / SAMPLE_STATE_FOLDER if self.sample else None

    @property
    def page_marks(self) -> PageMarks:
        """The label and the pinned day every page shows above its own content."""
        return PageMarks(self.instance_label, self.today)

    def __post_init__(self) -> None:
        if self.sample and self.test_copy:
            msg = (
                f"{SAMPLE_VARIABLE} and {TEST_COPY_VARIABLE} cannot both be on: one marks a "
                "synthetic week, the other a copy of the family's own state"
            )
            raise ValueError(msg)
        if (self.student_passphrase is None) != (self.parent_passphrase is None):
            missing = (
                PARENT_PASSPHRASE_VARIABLE
                if self.parent_passphrase is None
                else STUDENT_PASSPHRASE_VARIABLE
            )
            msg = f"{missing} must be set too: the household sign-in needs a passphrase for each"
            raise ValueError(msg)
        if (
            self.student_passphrase is not None
            and self.student_passphrase == self.parent_passphrase
        ):
            msg = (
                f"{STUDENT_PASSPHRASE_VARIABLE} and {PARENT_PASSPHRASE_VARIABLE} must differ, "
                "or the sign-in cannot tell who is there"
            )
            raise ValueError(msg)
        for name, passphrase in (
            (STUDENT_PASSPHRASE_VARIABLE, self.student_passphrase),
            (PARENT_PASSPHRASE_VARIABLE, self.parent_passphrase),
        ):
            if passphrase is not None and len(passphrase) < PASSPHRASE_MINIMUM:
                msg = (
                    f"{name} must be at least {PASSPHRASE_MINIMUM} characters: "
                    "a few plain words is the shape"
                )
                raise ValueError(msg)
        if self.check_in:
            self._refuse_a_check_in_out_of_place()
        if self.check_in_trial:
            self._refuse_a_trial_out_of_place()
        if (
            self.check_in_contact_read
            and self.check_in_contact is not None
            and not a_contact(self.check_in_contact)
        ):
            msg = (
                f"{CHECK_IN_CONTACT_VARIABLE} must be a mailto: or https: contact with "
                "something after the scheme, at most 200 characters, with no space"
            )
            raise ValueError(msg)
        if self.today is not None and not (
            date.min + CALENDAR_MARGIN <= self.today <= date.max - CALENDAR_MARGIN
        ):
            msg = (
                f"{TODAY_VARIABLE} must be at least a week from either edge of the calendar, "
                f"got {self.today.isoformat()}"
            )
            raise ValueError(msg)
        if self.evening_minutes <= 0:
            msg = f"{EVENING_MINUTES_VARIABLE} must be a positive number of minutes"
            raise ValueError(msg)
        if not 0 < self.too_much_minutes < self.evening_minutes:
            msg = (
                f"{TOO_MUCH_MINUTES_VARIABLE} must be a positive number of minutes less than "
                f"{EVENING_MINUTES_VARIABLE}, got {self.too_much_minutes} against "
                f"{self.evening_minutes}"
            )
            raise ValueError(msg)

    def _refuse_a_check_in_out_of_place(self) -> None:
        """Refuse the check-in beside its trial, without a sign-in, and with an address no
        reminder could open, each by the variable's name."""
        if self.check_in_trial:
            msg = (
                f"{CHECK_IN_VARIABLE} cannot be on beside {CHECK_IN_TRIAL_VARIABLE}: one "
                "serves the check-in on the household's server, the other tries it on a "
                "synthetic week, so set one or the other"
            )
            raise ValueError(msg)
        if not self.household_sign_in:
            msg = (
                f"{CHECK_IN_VARIABLE} needs {STUDENT_PASSPHRASE_VARIABLE} and "
                f"{PARENT_PASSPHRASE_VARIABLE} set: the check-in is hers alone, so the "
                "server has to know who is there"
            )
            raise ValueError(msg)
        try:
            check_in_address(self.check_in_address or "")
        except ValueError:
            msg = (
                f"{CHECK_IN_VARIABLE} needs {CHECK_IN_ADDRESS_VARIABLE} set to the https "
                "address the server is reached at, such as https://blossom.example:8443, with "
                "nothing after the host and port: every reminder opens it"
            )
            raise ValueError(msg) from None
        if self.check_in_send not in CHECK_IN_PUSH_VALUES:
            msg = (
                f"{CHECK_IN_SEND_VARIABLE} must be {CHECK_IN_STAND_IN} or {CHECK_IN_APPLE}, "
                f"got {self.check_in_send!r}"
            )
            raise ValueError(msg)
        if self.check_in_send != CHECK_IN_APPLE:
            return
        for variable, marked in (
            (SAMPLE_VARIABLE, self.sample),
            (TEST_COPY_VARIABLE, self.test_copy),
            (TODAY_VARIABLE, self.today is not None),
        ):
            if marked:
                msg = (
                    f"{CHECK_IN_SEND_VARIABLE} cannot be {CHECK_IN_APPLE} beside {variable}: "
                    "a real reminder is sent only by the household's own server on the real "
                    f"clock, so unset one or set {CHECK_IN_SEND_VARIABLE} to {CHECK_IN_STAND_IN}"
                )
                raise ValueError(msg)
        if self.check_in_contact is None or not a_contact(self.check_in_contact):
            msg = (
                f"{CHECK_IN_SEND_VARIABLE} is {CHECK_IN_APPLE}, so {CHECK_IN_CONTACT_VARIABLE} "
                "must be set to a mailto: or https: contact with something after the scheme"
            )
            raise ValueError(msg)

    def _refuse_a_trial_out_of_place(self) -> None:
        """Refuse the check-in trial anywhere but a sample with a sign-in, an address no
        reminder could open, and a push setting it cannot use, each by the variable's
        name."""
        if self.test_copy:
            msg = (
                f"{CHECK_IN_TRIAL_VARIABLE} cannot be on beside {TEST_COPY_VARIABLE}: the "
                "check-in trial runs on a synthetic week, never on a copy of the family's "
                "own state"
            )
            raise ValueError(msg)
        if not self.sample:
            msg = (
                f"{CHECK_IN_TRIAL_VARIABLE} needs {SAMPLE_VARIABLE} on: the check-in trial "
                "runs only on a synthetic week"
            )
            raise ValueError(msg)
        if not self.household_sign_in:
            msg = (
                f"{CHECK_IN_TRIAL_VARIABLE} needs {STUDENT_PASSPHRASE_VARIABLE} and "
                f"{PARENT_PASSPHRASE_VARIABLE} set: the check-in is hers alone, so the trial "
                "has to know who is there"
            )
            raise ValueError(msg)
        try:
            check_in_address(self.check_in_address or "")
        except ValueError:
            msg = (
                f"{CHECK_IN_TRIAL_VARIABLE} needs {CHECK_IN_ADDRESS_VARIABLE} set to the https "
                "address the trial copy is reached at, such as https://blossom.example:8001, with "
                "nothing after the host and port: every reminder opens it"
            )
            raise ValueError(msg) from None
        if self.check_in_push not in CHECK_IN_PUSH_VALUES:
            msg = (
                f"{CHECK_IN_PUSH_VARIABLE} must be {CHECK_IN_STAND_IN} or {CHECK_IN_APPLE}, "
                f"got {self.check_in_push!r}"
            )
            raise ValueError(msg)
        if self.check_in_push == CHECK_IN_APPLE and not (
            self.check_in_contact is not None and a_contact(self.check_in_contact)
        ):
            msg = (
                f"{CHECK_IN_PUSH_VARIABLE} is {CHECK_IN_APPLE}, so {CHECK_IN_CONTACT_VARIABLE} "
                "must be set to a mailto: or https: contact with something after the scheme"
            )
            raise ValueError(msg)

    @property
    def static_path(self) -> Path:
        """Directory of packaged static assets. Not configurable; see module docstring."""
        return STATIC_PATH

    @property
    def template_path(self) -> Path:
        """Directory of packaged Jinja templates. Not configurable; see module docstring."""
        return TEMPLATE_PATH

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        """Build settings from ``environ``, defaulting to ``os.environ``.

        The ``environ`` argument exists so tests can supply a mapping instead of
        mutating process state.
        """
        source = os.environ if environ is None else environ

        def read(variable: str, default: Path) -> Path:
            value = source.get(variable)
            return default if value is None or not value.strip() else resolve_configured_path(value)

        def optional_path(variable: str) -> Path | None:
            value = source.get(variable)
            return None if value is None or not value.strip() else resolve_configured_path(value)

        pinned = source.get(TODAY_VARIABLE)
        today = None
        if pinned is not None and pinned.strip():
            try:
                today = date.fromisoformat(pinned.strip())
            except ValueError as error:
                msg = f"{TODAY_VARIABLE} must be an ISO date such as 2026-08-19, got {pinned!r}"
                raise ValueError(msg) from error

        key = source.get(ANTHROPIC_API_KEY_VARIABLE)
        anthropic_api_key = key.strip() if key is not None and key.strip() else None

        def secret(variable: str) -> str | None:
            value = source.get(variable)
            return value.strip() if value is not None and value.strip() else None

        zone = source.get(TIMEZONE_VARIABLE)
        timezone_key = zone.strip() if zone is not None and zone.strip() else None

        def minutes(variable: str, default: int) -> int:
            value = source.get(variable)
            if value is None or not value.strip():
                return default
            try:
                return int(value.strip())
            except ValueError as error:
                msg = f"{variable} must be a whole number of minutes, got {value!r}"
                raise ValueError(msg) from error

        def flag(variable: str) -> bool:
            value = source.get(variable)
            if value is None or not value.strip():
                return False
            given = value.strip().lower()
            if given in YES_VALUES:
                return True
            if given in NO_VALUES:
                return False
            msg = (
                f"{variable} must be yes or no (1, true, yes, on; 0, false, no, off), got {value!r}"
            )
            raise ValueError(msg)

        sample = flag(SAMPLE_VARIABLE)
        local = LOCAL_STATE_PATH / SAMPLE_STATE_FOLDER if sample else LOCAL_STATE_PATH

        def state(variable: str, name: str) -> Path:
            value = source.get(variable)
            if not sample or value is None or not value.strip():
                return read(variable, local / name)
            # Checked as typed: resolving a relative value would drop its "..".
            typed = Path(value).expanduser()
            if ".." in typed.parts:
                msg = (
                    f"{SAMPLE_VARIABLE} is on, but {variable} names {value}, which walks through "
                    "'..': a sample week's state paths may not walk through '..', even when the "
                    f"walk ends in the sample's folder. Unset {variable} in the terminal, then "
                    "start the sample again"
                )
                raise ValueError(msg)
            # Joined, not resolved, so the startup check finds a link in the sample's folder
            # by its own name.
            return typed if typed.is_absolute() else REPOSITORY_ROOT / typed

        # The push setting is the trial's alone and the send setting, the days off and the
        # launch mode are the check-in's alone: each is read while its own switch is on and
        # left unread, whatever it holds, while it is off, so the two never share a switch.
        # The contact is read for the trial and for a send setting that names Apple. The
        # reminders' address is read while the check-in or its trial is on.
        check_in = flag(CHECK_IN_VARIABLE)
        check_in_trial = flag(CHECK_IN_TRIAL_VARIABLE)
        push = secret(CHECK_IN_PUSH_VARIABLE) if check_in_trial else None
        address = secret(CHECK_IN_ADDRESS_VARIABLE) if check_in or check_in_trial else None
        send = secret(CHECK_IN_SEND_VARIABLE) if check_in else None
        check_in_send = CHECK_IN_STAND_IN if send is None else send.lower()
        contact_read = check_in_trial or check_in_send == CHECK_IN_APPLE
        off = secret(CHECK_IN_DAYS_OFF_VARIABLE) if check_in else None
        try:
            check_in_days_off = DaysOff() if off is None else days_off(off)
        except ValueError as error:
            msg = f"{CHECK_IN_DAYS_OFF_VARIABLE} cannot be read: {error}"
            raise ValueError(msg) from None
        # The launch mode is taken from the environment alone, and only as one of its two
        # words: anything else is a start that did not show whose it is, and is held.
        launch = secret(CHECK_IN_LAUNCH_VARIABLE) if check_in else None

        return cls(
            fixture_path=optional_path(FIXTURE_PATH_VARIABLE),
            database_path=state(DATABASE_PATH_VARIABLE, "blossom.sqlite3"),
            checkpoint_path=state(CHECKPOINT_PATH_VARIABLE, "checkpoints.sqlite3"),
            trace_path=state(TRACE_PATH_VARIABLE, "traces.sqlite3"),
            today=today,
            timezone_key=timezone_key,
            anthropic_api_key=anthropic_api_key,
            evening_minutes=minutes(EVENING_MINUTES_VARIABLE, DEFAULT_EVENING_MINUTES),
            too_much_minutes=minutes(TOO_MUCH_MINUTES_VARIABLE, DEFAULT_TOO_MUCH_MINUTES),
            sample=sample,
            test_copy=flag(TEST_COPY_VARIABLE),
            screenshot_import=flag(SCREENSHOT_IMPORT_VARIABLE),
            student_passphrase=secret(STUDENT_PASSPHRASE_VARIABLE),
            parent_passphrase=secret(PARENT_PASSPHRASE_VARIABLE),
            check_in=check_in,
            check_in_trial=check_in_trial,
            check_in_push=CHECK_IN_STAND_IN if push is None else push.lower(),
            check_in_contact=secret(CHECK_IN_CONTACT_VARIABLE) if contact_read else None,
            check_in_address=address,
            check_in_send=check_in_send,
            check_in_days_off=check_in_days_off,
            check_in_launch=launch if launch in CHECK_IN_LAUNCHES else None,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings, read from the environment on first call.

    Cached because configuration does not change while the process runs. Tests
    that need a different configuration should construct ``Settings`` directly
    rather than clearing this cache.
    """
    return Settings.from_environment()
