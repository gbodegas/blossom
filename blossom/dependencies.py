# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Application-scoped objects, built once at startup and injected per request.

Construction happens once, in the application lifespan, and routes receive
what they need through ``Depends``. Building stores inside a request handler
would open a connection and re-seed fixtures on every call, and every new
route would copy the pattern. The lifespan also gives tests a seam: overriding
``get_application_state`` swaps the whole backing world without touching the
environment or the filesystem.

Two stores, two disciplines. The project state connection is shared across
FastAPI's worker threads, which run synchronous path operations, so it is
opened with ``check_same_thread=False`` and ``ProjectStateStore`` serializes
access with a lock. The saved-state store is the asynchronous saver from
``blossom/stores/checkpoints.py``: it binds to the event loop it is built on,
so it is opened inside the lifespan and must be used only from asynchronous
handlers. A route that drives a graph is ``async def``; a route that reads
project state need not be.
"""

import asyncio
import logging
import os
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Final, cast

from fastapi import FastAPI, Request
from langgraph.checkpoint.base import BaseCheckpointSaver

from blossom.agent.retention import sweep_saved_state
from blossom.agent.runs import worker_to_the_end
from blossom.agent.trace import LocalRunTracer
from blossom.anthropic_client import quiet_the_model_client
from blossom.check_in import already_has_key
from blossom.check_in_schedule import (
    HELD_LINE,
    HOUSEHOLD,
    MARK_NOT_REPAIRED,
    NONE_ON_RECORD,
    ON_RECORD,
    PRIVATE_CHECK,
    SUSPENDED,
    SUSPENSION_NOT_FLUSHED,
    recovery_line,
)
from blossom.clock import Clock, SystemClock, clock_from
from blossom.grades.identity import name_form_key
from blossom.household import SIGN_INS_END_ATTRIBUTE, SignInAttempts, keys_for, secret_beside
from blossom.routes.forms import quiet_the_parser
from blossom.sample_notes import plant_notes
from blossom.screenshot_review import carry, piece_names
from blossom.screenshots import homework_rows
from blossom.settings import CHECK_IN_APPLE, Settings, enforce_local_only_tracing
from blossom.sources import FixtureSource, read_whole
from blossom.stores.check_in import (
    BASE_BELOW,
    BASE_FROM,
    BOTH_OFF,
    NOT_STARTED,
    START_REFUSED,
    SUSPENDED_START,
    CheckInStore,
    StartState,
    UnsafeCheckInStart,
    unsafe_start,
)
from blossom.stores.checkpoints import open_checkpointer
from blossom.stores.drafts import DraftsStore
from blossom.stores.help_requests import HelpRequestsStore
from blossom.stores.household_claim import claim_household
from blossom.stores.import_drafts import ImportDraftsStore
from blossom.stores.paths import (
    MARK_UNREADABLE,
    CheckInMarkRefusal,
    MarkClass,
    MarkKind,
    check_in_mark_paths,
    classify_mark,
    refuse_mismarked_state,
)
from blossom.stores.project_state import ProjectStateStore
from blossom.stores.reflections import ReflectionsStore
from blossom.stores.support_rules import SupportRulesStore
from blossom.stores.traces import TraceStore
from blossom.stores.workload_signals import WorkloadSignalsStore
from blossom.uploads import quiet_the_image_library
from blossom.web_push import (
    ApplePushTransport,
    PushTransport,
    SenderTokens,
    StandInTransport,
    key_text,
    vapid_keypair,
)

logger = logging.getLogger(__name__)

PUSH_CLIENT_LOGGER: Final = "httpx"
"""The logger the HTTP client writes each request's whole address to, at INFO."""


def quiet_the_push_client() -> None:
    """Hold the HTTP client's logger above INFO, where it writes the address of every request
    it makes. A push endpoint is the device's own secret address, so where the check-in is
    served those lines stay out of the log."""
    logging.getLogger(PUSH_CLIENT_LOGGER).setLevel(logging.WARNING)


SWEEP_INTERVAL_SECONDS: Final = 60 * 60
"""How often a running process sweeps what has aged out. Retention is stated in
days, so an hour is often enough for a signal's week or a draft's fortnight to
end within the hour it ends, and rare enough to cost nothing."""

Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]

STATE_ATTRIBUTE = "blossom_state"

REMINDERS_ATTRIBUTE: Final = "check_in_reminders"
"""Where an application carries the check-in's evening schedule for its lifespan to start:
a function that takes the application's state and runs until it is stopped."""


@dataclass(frozen=True)
class ApplicationState:
    """Everything a request handler may need, assembled once."""

    settings: Settings
    clock: Clock
    project_state: ProjectStateStore
    """Assignments and every channel's claim about their dates, in the file at
    ``BLOSSOM_DATABASE_PATH``. Read from a fixture only when one is named and
    the file is blank; what the family enters is never written over."""
    support_rules: SupportRulesStore
    reflections: ReflectionsStore
    drafts: DraftsStore
    """The record of every draft and decision, in the file at
    ``BLOSSOM_DATABASE_PATH``. Durable on purpose: the parent's queue has to
    survive a restart, and the saved-state store answers questions about one
    thread, not across them."""
    checkpointer: BaseCheckpointSaver[str]
    """Where a graph's state and pauses are persisted. Opened and closed by the
    lifespan around this object, so ``close`` does not touch it."""
    traces: TraceStore
    """The framework's trace of every run, in the file at ``BLOSSOM_TRACE_PATH``,
    kept for two weeks."""
    tracer: LocalRunTracer
    """The callback that writes each run's tree to ``traces``. Attached to every
    run the routes start or resume; never saved with the run."""
    workload_signals: WorkloadSignalsStore
    """Her signals that a day is too much, in the drafts file, kept for a week."""
    help_requests: HelpRequestsStore
    """Her requests for help and what a parent did with each, in the drafts file,
    kept until resolved and for two weeks after."""
    import_drafts: ImportDraftsStore
    """Screenshot import drafts, in the drafts file, kept until the review finishes and never
    past 48 hours: unavailable from that instant, and removed from the file by the first sweep
    after it or the next start. Homework drafts read their rows with ``homework_rows``; no
    grade rows function is wired, so no grade draft can be made yet."""
    real_clock: Clock
    """The real clock, whatever day the household's is pinned to: the traces, her signals and
    her requests are stamped and swept by it, and a page's forms carry the instant it issued
    them, so a form's age is real time."""
    monotonic: Callable[[], float] = time.monotonic
    """The process's one monotonic clock: every run's time limit and the drafts
    store's deadline checks read it, so a test that moves it moves both."""
    detached: set["asyncio.Future[Any]"] = field(default_factory=set)
    """Work a request stopped waiting for, such as a plan graph still unwinding, held
    only so it is not lost before it ends. Nothing reads it to decide anything; each
    piece leaves the set as it ends."""
    decision_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    """Held while a decision is checked against the table and carried into the
    paused thread, so two decisions about one draft cannot both pass the check.
    Also held while her signal is recorded or taken back, while a run publishes
    its draft, and while the scheduled sweep runs, since a decision is checked
    against the evening as signaled and that must not change before the
    decision lands. One lock for all of it: each section is short and none of
    them is frequent. It serializes within this process, and one process serves
    a household, held to that by the claim on its files taken at startup; the
    table's own refusal of a second, different decision stands as a backstop
    all the same."""
    attempts: SignInAttempts = field(default_factory=SignInAttempts)
    """Wrong passphrases counted per device, so guessing is slowed; empty at every start."""
    result_key: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    """The key that signs what a save carries to the page it returns to, and the answers a
    paste review was made with, drawn afresh at every start and never written anywhere: a
    result worked out from the address, or one signed before a restart, says nothing."""
    check_in: CheckInStore | None = None
    """What the homework check-in keeps, in tables of its own in the file at
    ``BLOSSOM_DATABASE_PATH``. Opened only while ``BLOSSOM_CHECK_IN`` or
    ``BLOSSOM_CHECK_IN_TRIAL`` is on; ``None`` otherwise, and then no table of it is made."""
    push_transport: PushTransport | None = None
    """What a check-in reminder is handed to: a stand-in that sends nothing, or Apple's push
    service in the two cases ``reminders_reach_apple`` names, the trial whose
    ``BLOSSOM_CHECK_IN_PUSH`` says so and the household's own start whose
    ``BLOSSOM_CHECK_IN_SEND`` says so. Made only while the check-in or its trial is on."""
    push_key: str | None = None
    """The key reminders are signed with, as the check-in store keeps it. Read only while the
    check-in or its trial is on, and never shown or logged."""
    push_tokens: SenderTokens = field(default_factory=SenderTokens)
    """The sender token reminders go out with, made at the first message of a start and used
    again for the next ones. Kept in memory alone, and never shown or logged. The transport
    that reaches Apple holds the same object, and has it forget its token when Apple
    answers 403, so the next message is signed afresh."""

    def close(self) -> None:
        """Release resources held for the lifetime of the application.

        The close of every store is attempted, in the order listed below, whether the closes
        before it returned or raised an ordinary error. Each failure is logged with its
        store's name, and the first is raised once the last close has been attempted. A close
        that never returns, a process that is ended, and an interrupt or exit raised inside a
        close, which is not held back, leave the stores after it unattempted."""
        closes: tuple[tuple[str, Callable[[], None]], ...] = (
            ("project state", self.project_state.close),
            ("drafts", self.drafts.close),
            ("traces", self.traces.close),
            ("workload signals", self.workload_signals.close),
            ("help requests", self.help_requests.close),
            ("import drafts", self.import_drafts.close),
        )
        if self.check_in is not None:
            closes = (*closes, ("check-in", self.check_in.close))
        first: Exception | None = None
        for name, close in closes:
            try:
                close()
            except Exception as error:
                logger.error("the %s store could not be closed", name, exc_info=error)
                if first is None:
                    first = error
        if first is not None:
            raise first


def reminders_reach_apple(
    *,
    check_in: bool,
    trial: bool,
    send: str,
    push: str,
    launch: str | None,
    sample: bool,
    test_copy: bool,
    pinned: bool,
) -> bool:
    """Whether a start's reminders are handed to Apple's push service and not the stand-in.

    True in two cases and no other. Under the trial, when its push setting
    names Apple: the trial reads nothing else here. With the check-in on, when
    the send setting names Apple, the launch mode is the household's own, and
    the start is not a sample, a test copy, or one with a pinned day. A private
    deployment check, a launch mode that was not given, and any other word for
    it get the stand-in, so a file of settings and a database carried to
    another start cannot send by themselves.
    """
    if trial:
        return push == CHECK_IN_APPLE
    return (
        check_in
        and send == CHECK_IN_APPLE
        and launch == HOUSEHOLD
        and not (sample or test_copy or pinned)
    )


NOTHING_CREATED: Final = "Blossom did not start. No file was created or opened for the check-in."
"""What a refusal says when the check before the claim found the mark unsafe."""
ONLY_LOCKS: Final = (
    "Blossom did not start. This start created or changed no file other than lock files; "
    "lock files that already existed were left in place."
)
"""What a refusal says when the same check, repeated under the claim, found it unsafe."""
NO_DATABASE: Final = (
    "No check-in recovery was started. This start created and removed no database file. "
    "The mark file is as it was."
)
"""What a refusal says for a mark beside no database, found before any store opened."""
BLANK_REMOVED: Final = (
    "No check-in recovery was started. The database file held no tables when this start "
    "began, so this start removed it. The mark file is as it was."
)
"""What a refusal says for a mark beside a database file that held no table at all."""
BLANK_NOT_REMOVED: Final = (
    "No check-in recovery was started. The database file held no tables when this start "
    "began and could not be removed. The mark file is as it was."
)
"""What the same refusal says where removing that file failed."""
DATABASE_MISSING: Final = "database-missing"
"""The word of a refusal for a mark, other than one at 0, beside no database."""


def enrollment_base() -> int:
    """An enrollment base from the system's random source."""
    return BASE_FROM + secrets.randbelow(BASE_BELOW - BASE_FROM)


def event_identifier() -> str:
    """An event identifier from the system's random source: 32 lowercase hexadecimal
    digits."""
    return secrets.token_hex(16)


def refuse_unsafe_check_in_marks(settings: Settings, sentence: str) -> None:
    """Run the check of the state files with the check-in's mark among them. A mark that
    cannot be judged safely is said in one recovery line with no date, and the start is
    refused with ``sentence``, which says what this start has created so far."""
    try:
        refuse_mismarked_state(
            settings.database_path,
            settings.checkpoint_path,
            settings.trace_path,
            test_copy=settings.test_copy,
            sample=settings.sample_state_path,
            check_in_marks=True,
        )
    except CheckInMarkRefusal as refused:
        logger.warning(recovery_line(START_REFUSED, None, refused.word))
        established = NOT_STARTED if refused.word == MARK_UNREADABLE else sentence
        msg = f"{refused} ({refused.word}). {established} {BOTH_OFF}"
        raise CheckInMarkRefusal(refused.word, msg) from None


def blank_at_start(database: Path) -> bool:
    """Whether the database file is absent or empty, by its details alone."""
    try:
        return os.lstat(os.path.realpath(database)).st_size == 0
    except FileNotFoundError:
        return True


def refuse_a_mark_without_its_database(database: Path, sentence: str) -> None:
    """Refuse a start whose database is missing while its mark path holds a signal, a
    counter other than 0, or anything else: a restore that did not finish, or a mark left
    where a database is missing. A mark that cannot be read shows neither, so it is refused
    as unreadable first. One recovery line, with no date, since no day was sampled."""
    found = classify_mark(check_in_mark_paths(database)[0])
    if found in (MarkClass(MarkKind.ABSENT), MarkClass(MarkKind.COUNTER, counter=0)):
        return
    word = MARK_UNREADABLE if found.kind is MarkKind.UNINSPECTABLE else DATABASE_MISSING
    logger.warning(recovery_line(START_REFUSED, None, word))
    raise unsafe_start(database, START_REFUSED, None, word, sentence)


def report_recovery(check_in: CheckInStore, started: StartState) -> None:
    """Write the one line a start with the check-in on says about its recovery: the
    suspension it committed, or the one on record, or that none is; and one more when a
    mark behind its database could not be written, or when the suspension could not be
    flushed to the disk. A report that fails, a log that cannot be written included, is
    not tried again and stops nothing."""
    try:
        if started.kind == SUSPENDED_START:
            logger.warning(recovery_line(SUSPENDED, started.day, started.event))
        else:
            on_record = check_in.recovery_on_record()
            if on_record is None:
                logger.warning(recovery_line(NONE_ON_RECORD))
            else:
                logger.warning(recovery_line(ON_RECORD, on_record.day, on_record.event))
        if started.mark_fault is not None:
            logger.warning(recovery_line(MARK_NOT_REPAIRED, None, started.mark_fault))
        if started.flush_fault is not None:
            logger.warning(recovery_line(SUSPENSION_NOT_FLUSHED, None, started.flush_fault))
    except (OSError, sqlite3.Error, ValueError):
        return


def build_application_state(
    settings: Settings,
    checkpointer: BaseCheckpointSaver[str],
    monotonic: Callable[[], float] = time.monotonic,
    real_clock: Clock | None = None,
) -> ApplicationState:
    """Open the stores, and seed the record from a fixture when one is named and it is empty.

    Project state and the drafts are one file, at ``BLOSSOM_DATABASE_PATH``,
    because a record that forgets its assignments at restart is not a record,
    and neither is a queue that forgets its contents. The planner's rules and
    notes are read from the fixture at every start, and are empty without
    one. The checkpointer is passed in because it must be opened inside a
    running event loop, which only the lifespan has. ``monotonic`` is the clock
    every run's time limit is read from, the drafts store's included.
    """
    clock = clock_from(settings.today, settings.timezone_key)
    real = SystemClock(clock.zone) if real_clock is None else real_clock
    fixture = None if settings.fixture_path is None else FixtureSource(settings.fixture_path)
    # A fixture is read only into a blank file, in one transaction with the
    # file's tables. A file with anything in it is the household's record,
    # whatever it holds, and is left alone: what the family enters outlives a
    # restart, a sample edited by hand stays edited until its folder is
    # deleted, and a household file from before the record lived in it is not
    # seeded by a fixture path left in .env.
    project_state = ProjectStateStore.initialize(
        settings.database_path,
        clock,
        seed=None if fixture is None else lambda: read_whole(fixture),
        notes=None
        if fixture is None
        else lambda store: plant_notes(store, fixture.homework_notes()),
    )
    opened: list[
        ProjectStateStore
        | DraftsStore
        | TraceStore
        | WorkloadSignalsStore
        | HelpRequestsStore
        | ImportDraftsStore
        | CheckInStore
    ] = [project_state]
    check_in: CheckInStore | None = None
    push_key: str | None = None
    push_transport: PushTransport | None = None
    push_tokens = SenderTokens()
    # A later step can refuse its path or fail to open its file. Whatever was
    # opened before it is closed on the way out, so a startup that fails and is
    # retried leaves no connection behind.
    try:
        support_rules = SupportRulesStore()
        reflections = ReflectionsStore()
        if fixture is not None:
            for rule in fixture.support_rules():
                support_rules.add_rule(rule)
            for note in fixture.reflections():
                reflections.write(note)
        drafts = DraftsStore.open(settings.database_path, clock, monotonic=monotonic)
        opened.append(drafts)
        # Retention runs on the real clock even when the household clock is
        # pinned for the fixtures: a pinned clock would stamp every trace with
        # the same day and never move the cutoff, so nothing would age out.
        traces = TraceStore.open(settings.trace_path, real)
        opened.append(traces)
        traces.sweep()
        # Her signals share the drafts file and, like the trace, are stamped and
        # swept by the real clock; which evening a signal is about comes from
        # the household clock when it is recorded.
        signals = WorkloadSignalsStore.open(settings.database_path, real)
        opened.append(signals)
        signals.sweep()
        # Her requests for help are stamped and swept the same way.
        help_requests = HelpRequestsStore.open(settings.database_path, real)
        opened.append(help_requests)
        help_requests.sweep()
        # Screenshot import drafts share the file and read its acceptance records, so they
        # open after the record. Expiry runs on the real clock and a Read attempt's deadline
        # on ``monotonic``: an attempt left by a stopped process can't be current, so every
        # attempt is cleared before anything is served, then the sweep runs. The review's
        # rules say what a change of readings clears and which pieces make up a split row.
        import_drafts = ImportDraftsStore.open(
            settings.database_path,
            real,
            monotonic,
            rows={"homework_screenshot": homework_rows},
            carries={"homework_screenshot": carry},
            pieces={"homework_screenshot": piece_names},
        )
        opened.append(import_drafts)
        import_drafts.clear_attempts()
        import_drafts.sweep()
        # The check-in's store shares the file and is opened only while the check-in or its
        # trial is on, so a file served with both off holds none of its tables. Its times are
        # the real clock's; which day a row is about, and so what the sweep keeps, is the
        # household's.
        if settings.check_in_served:
            if settings.check_in_trial:
                # The trial keeps no mark and runs no recovery.
                check_in = CheckInStore.open(settings.database_path, real)
            else:
                # Before anything else reads the store, and before anything is served or
                # scheduled, whatever the launch mode: the start's one recovery
                # transition, and one line saying what it did. A file that held no table
                # when this start began is refused beside a mark first.
                if project_state.created:
                    refuse_a_mark_without_its_database(settings.database_path, BLANK_REMOVED)
                try:
                    check_in, started = CheckInStore.open_checked(
                        settings.database_path,
                        real,
                        sample=lambda: (clock.today(), real.now()),
                        draw=enrollment_base,
                        event_id=event_identifier,
                    )
                except UnsafeCheckInStart as refused:
                    logger.warning(recovery_line(refused.kind, refused.day, refused.detail))
                    raise
                report_recovery(check_in, started)
            opened.append(check_in)
            check_in.sweep(clock.today())
            # The signing key is made at the first start and kept in the store. The one
            # transport that can reach a push service is made only in the two cases
            # ``reminders_reach_apple`` names; every other start hands every reminder to the
            # stand-in, whatever the settings and the file hold. That transport shares the
            # sender tokens the messages are signed from, so a 403 drops the one kept.
            push_key = check_in.signing_key(lambda: key_text(vapid_keypair()))
            push_transport = (
                ApplePushTransport(tokens=push_tokens)
                if reminders_reach_apple(
                    check_in=settings.check_in,
                    trial=settings.check_in_trial,
                    send=settings.check_in_send,
                    push=settings.check_in_push,
                    launch=settings.check_in_launch,
                    sample=settings.sample,
                    test_copy=settings.test_copy,
                    pinned=settings.today is not None,
                )
                else StandInTransport()
            )
    except Exception as failed:
        for store in reversed(opened[1:]):
            store.close()
        # A file that was blank at this start is removed with it, so a start
        # that fails partway leaves nothing behind and the next start begins afresh.
        try:
            project_state.discard_if_new()
        except OSError:
            # A refusal of the check-in's stands, since the removal's own error names the
            # file's path. The refusal of a mark beside such a file says that this start
            # removed it; where the removal failed, it says that instead.
            if not isinstance(failed, UnsafeCheckInStart):
                raise
            if failed.detail in (DATABASE_MISSING, MARK_UNREADABLE):
                raise unsafe_start(
                    settings.database_path,
                    START_REFUSED,
                    None,
                    failed.detail,
                    BLANK_NOT_REMOVED,
                ) from None
        raise
    return ApplicationState(
        settings=settings,
        clock=clock,
        project_state=project_state,
        support_rules=support_rules,
        reflections=reflections,
        drafts=drafts,
        checkpointer=checkpointer,
        traces=traces,
        tracer=LocalRunTracer(traces),
        workload_signals=signals,
        help_requests=help_requests,
        import_drafts=import_drafts,
        real_clock=real,
        monotonic=monotonic,
        check_in=check_in,
        push_transport=push_transport,
        push_key=push_key,
        push_tokens=push_tokens,
    )


async def sweep_aged(state: ApplicationState) -> None:
    """Apply every retention rule once: expired drafts, the check-in's days, records and
    saves older than seven days while the check-in is served, old traces, old signals, old
    requests, and screenshot import drafts that expired or finished.

    The saved-state sweep records decisions, so it runs under the decision
    lock like any other decision. The check-in's sweep runs under the same lock, on the
    household's day, so it never runs inside a Save, a Stop that save or an Undo, and its
    worker is waited for to its end, a cancel included, so the lock is let go and the
    store closed only after it; with the check-in off no check-in table is touched. A
    store error from the check-in's sweep, such as the one a busy or unreadable file
    raises, is logged once by its kind alone and the sweeps after it still run; any other
    error from it ends the cleanup there. The traces, signals and requests sweeps delete
    rows nothing reads any more, since each store already leaves aged rows out of every
    read. The import drafts sweep deletes expired drafts and closes finished ones, and goes
    last, so a busy draft store leaves the others swept. Each store waits for its file on a
    worker thread, so a held file never holds the server.
    """
    async with state.decision_lock:
        await sweep_saved_state(state.checkpointer, state.drafts, state.clock)
    check_in = state.check_in
    if check_in is not None:
        async with state.decision_lock:
            try:
                await worker_to_the_end(partial(check_in.sweep, state.clock.today()))
            except sqlite3.Error as error:
                logger.warning("the check-in's cleanup failed: %s", type(error).__name__)
    await asyncio.to_thread(state.traces.sweep)
    await asyncio.to_thread(state.workload_signals.sweep)
    await asyncio.to_thread(state.help_requests.sweep)
    await asyncio.to_thread(state.import_drafts.sweep)


async def repeat(interval: float, tick: Callable[[], Awaitable[None]]) -> None:
    """Run ``tick`` every ``interval`` seconds until the task is canceled.

    A tick that fails is logged and the schedule goes on, because a sweep that
    fails once is a reason to look, not a reason to stop keeping the rules.
    """
    while True:
        await asyncio.sleep(interval)
        try:
            await tick()
        except Exception:
            logger.exception("a scheduled sweep failed; the next one runs in %s seconds", interval)


def create_lifespan(
    settings: Settings,
    monotonic: Callable[[], float] = time.monotonic,
    real_clock: Clock | None = None,
) -> Lifespan:
    """Build the lifespan handler that owns application state for one process, its runs
    timed on ``monotonic`` and its real time read from ``real_clock``, the system's unless
    given.

    The check-in's evening schedule, when the application carries one under
    ``REMINDERS_ATTRIBUTE``, runs as a task beside the hourly cleanup and is stopped with
    it. It is started only with the check-in on, never under its trial, and only on the
    household's own start. A start made to check a deployment in private starts none and
    says nothing; one whose launch mode was not given starts none and says so once, at
    WARNING."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Startup, not import, is where the process environment may be
        # changed: hosted tracing is forced off here, before any store or
        # model client exists that could read the old value.
        enforce_local_only_tracing()
        # The form parser's own log lines can quote a body it refuses; the application
        # logs each refusal by its kind, so the parser's lines stay out of the log.
        quiet_the_parser()
        # Pillow's debug lines describe the chunks of an image it reads; they stay out too.
        quiet_the_image_library()
        # The SDK's debug lines hold a whole request, a screenshot or a plan's prompt included,
        # whatever ANTHROPIC_LOG set at its import; they stay out too.
        quiet_the_model_client()
        if settings.check_in_served:
            # Where the check-in is served, the HTTP client's own request lines, which name
            # the whole address of a push endpoint, stay out too.
            quiet_the_push_client()
        # One process serves a household. The claim covers both files that
        # make up its state, is taken before either is opened, so a second
        # process is refused with a sentence rather than left to share state
        # it would then corrupt, and is released when this process stops.
        # First, a test copy is held to what it declares: it runs only where its folders are
        # marked and its files are its own, never links, and a marked folder runs only as a
        # copy; a sample week runs only on state files that land in the sample's own folder.
        # Nothing is claimed or opened until this passes.
        # With the check-in on, the same check takes in the check-in's mark; off and under
        # the trial no mark path is looked at.
        marks = settings.check_in and not settings.check_in_trial
        if marks:
            refuse_unsafe_check_in_marks(settings, NOTHING_CREATED)
        else:
            refuse_mismarked_state(
                settings.database_path,
                settings.checkpoint_path,
                settings.trace_path,
                test_copy=settings.test_copy,
                sample=settings.sample_state_path,
            )
        claim = claim_household(settings.database_path, settings.checkpoint_path)
        try:
            if marks:
                # Again under the claim, since something can change between the first
                # check and the claim; then a mark beside no database, before any store
                # can create the file.
                refuse_unsafe_check_in_marks(settings, ONLY_LOCKS)
                if blank_at_start(settings.database_path):
                    refuse_a_mark_without_its_database(settings.database_path, NO_DATABASE)
            async with open_checkpointer(settings.checkpoint_path) as checkpointer:
                state = build_application_state(settings, checkpointer, monotonic, real_clock)
                sweeper: asyncio.Task[None] | None = None
                reminding: asyncio.Future[None] | None = None
                try:
                    # A run the record holds as running belongs to a process that
                    # stopped, and its deadline was read on that process's clock: it
                    # ends interrupted before anything is served. A failure here stops
                    # the start, as a failed sweep does, since such a row would refuse
                    # every press until long after its evening.
                    await asyncio.to_thread(state.drafts.end_interrupted_runs)
                    # Whatever the last process left behind: finished threads never
                    # cleared, drafts that waited too long. Inside the block, so a
                    # sweep that fails still closes the stores.
                    await sweep_saved_state(checkpointer, state.drafts, state.clock)
                    setattr(app.state, STATE_ATTRIBUTE, state)
                    # The key that name forms are made under comes from the same read of
                    # the secret as the sign-in keys. With sign-in off, the first grade review
                    # reads it, so a household that never adds a report never makes one.
                    # So does the key the check-in's "Blossom already has this" is signed
                    # with, under its own label; with sign-in off there is no check-in.
                    app.state.grade_name_key = None
                    app.state.check_in_has_key = None
                    if settings.household_sign_in:
                        # A key per person, drawn from the secret kept beside the
                        # database and that person's passphrase: a restart keeps
                        # everyone signed in, a changed passphrase signs one person out.
                        secret = secret_beside(settings.database_path)
                        app.state.household_keys = keys_for(secret, settings)
                        app.state.grade_name_key = name_form_key(secret)
                        app.state.check_in_has_key = already_has_key(secret)
                    if state.check_in is not None:
                        # The gate reads, with each request, the time before which her
                        # sign-ins on a check-in trial copy have ended.
                        setattr(
                            app.state, SIGN_INS_END_ATTRIBUTE, state.check_in.sign_ins_end_before
                        )
                    # The same rules on a schedule, so a process that outlives a
                    # signal's week or a draft's fortnight keeps them without a restart.
                    sweeper = asyncio.create_task(
                        repeat(SWEEP_INTERVAL_SECONDS, lambda: sweep_aged(state))
                    )
                    # The evening reminder's schedule, on the household's own start alone.
                    # Any other start schedules nothing, and one that cannot show which
                    # start it is says that its reminders are held.
                    reminders: Callable[[ApplicationState], Awaitable[None]] | None = getattr(
                        app.state, REMINDERS_ATTRIBUTE, None
                    )
                    if reminders is not None and settings.check_in and not settings.check_in_trial:
                        if settings.check_in_launch == HOUSEHOLD:
                            reminding = asyncio.ensure_future(reminders(state))
                        elif settings.check_in_launch != PRIVATE_CHECK:
                            logger.warning(HELD_LINE)
                    yield
                finally:
                    # Before anything is canceled or closed: from here no message begins
                    # to be sent, a queued one included. Not on a worker thread, since a
                    # full pool would hold it up.
                    if state.check_in is not None:
                        state.check_in.close_admission()
                    for task in (reminding, sweeper):
                        if task is not None:
                            # Wait for the task to end; what ended it is not raised here.
                            task.cancel()
                            await asyncio.wait([task])
                    state.close()
        finally:
            claim.release()

    return lifespan


def get_application_state(request: Request) -> ApplicationState:
    """FastAPI dependency returning the state built at startup.

    Override this in tests with ``app.dependency_overrides`` to substitute a
    different set of stores.
    """
    state = getattr(request.app.state, STATE_ATTRIBUTE, None)
    if state is None:
        msg = (
            "application state is missing; the app was used without running its "
            "lifespan. Use `with TestClient(app) as client:` rather than "
            "`TestClient(app)`."
        )
        raise RuntimeError(msg)
    return cast(ApplicationState, state)
