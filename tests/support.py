# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Shared test helpers.

Anything two test modules need lives here rather than in one of them, so the
modules do not import each other; cross-imports between test files make the
suite's collection order matter, which it should not. That covers the source
records, the scripted models, the two-assignment graph the plan graph tests
drive, the fixture-week plans and route override the application tests
drive, the browser on her page with its cards and forms, the small store
her reports and the family's checks are tested in, the reading of a page
and its stylesheet that the layout and link color tests work out the cascade
with, the cards and headings of a screenshot's reading, the screenshot
review driven through its routes with made-up images and a stand-in reader,
and the made-up weeks her week's page is read on, with the reading of its
cards, folds and sections.

This is a plain module rather than `conftest.py`: importing from a conftest
makes the same file reachable under two module names, which mypy rejects.
"""

import asyncio
import contextlib
import dataclasses
import faulthandler
import hashlib
import html
import io
import json
import os
import pathlib
import re
import socket
import sqlite3
import sys
import threading
import types
from collections.abc import Callable, Collection, Coroutine, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from functools import partial
from html import unescape
from html.parser import HTMLParser
from time import monotonic, sleep
from typing import Annotated, Any, Final, NoReturn, Protocol, cast
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
import uvicorn
from fastapi import Depends
from fastapi.testclient import TestClient
from langchain_core.callbacks.manager import CallbackManager
from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.tracers.langchain import LangChainTracer
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from markupsafe import escape
from PIL import Image
from pydantic import BaseModel
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Receive, Scope, Send

from blossom import screenshot_posts, screenshot_reading
from blossom.agent.compose import Composition, compose
from blossom.agent.graph import (
    Ask,
    CompiledPlanGraph,
    ModelAnswer,
    build_plan_graph,
    plan_graph_for,
)
from blossom.agent.runs import RUN_DEADLINE_SECONDS, RunBudget
from blossom.agent.steps import StepRecord
from blossom.anthropic_client import ScreenshotAnswer
from blossom.app import create_app
from blossom.assignment_status import AssignmentStatus, statuses_for
from blossom.candidates import candidate_readings, reader, readings_for, row_reader
from blossom.captures import (
    STUDENT,
    CaptureChanged,
    CaptureCreated,
    CaptureDetails,
    CapturePromoted,
    CaptureUnlinked,
    candidate_basis,
    new_capture_id,
)
from blossom.clock import Clock, FrozenClock
from blossom.dependencies import STATE_ATTRIBUTE, ApplicationState, get_application_state
from blossom.drafts import Draft
from blossom.grades.draft import GradeReportDraft, capture_key
from blossom.grades.identity import IdentityStatus
from blossom.grades.projection import ActionOutcome, CurrentPage, CurrentPreview
from blossom.grades.review import (
    GradeAnswers,
    GradeReview,
    IdentityAnswer,
    ReviewPage,
    SaveOutcome,
)
from blossom.hand_in import NEEDS_HAND_IN, NOT_REQUIRED, TURNED_IN, UNKNOWN, HandInState
from blossom.heuristic_relevance import Criterion, CriterionFinding, CriticVerdict, Judgment
from blossom.intake import PASTE_DAY, identity
from blossom.noticing import Noticing, Verdict
from blossom.plan_checks import check_plan
from blossom.plan_reading import anchor_for
from blossom.plans import DailyPlan, Deferral, PlanBlock
from blossom.reconciliation import SourceChannel, SourceConfidence, SourceRecord
from blossom.routes.navigation import assignment_anchor, details_href
from blossom.routes.runs import (
    ISSUED_AT,
    ISSUED_AT_FORM,
    RUN_ID,
    PlanGraphs,
    fresh_plan_form,
    make_plan,
    plan_graphs,
)
from blossom.school_instructions import InstructionSeen
from blossom.screenshot_prompt import PROMPT_VERSION, SCHEMA_VERSION
from blossom.screenshot_save import correction_digest
from blossom.screenshots import homework_reading
from blossom.settings import (
    ANTHROPIC_API_KEY_VARIABLE,
    DEFAULT_EVENING_MINUTES,
    DEFAULT_TOO_MUCH_MINUTES,
    FIXTURE_PATH_VARIABLE,
    REPOSITORY_ROOT,
    SCREENSHOT_IMPORT_VARIABLE,
    TIMEZONE_VARIABLE,
    Settings,
)
from blossom.stores.drafts import (
    STORE_WAIT_SECONDS,
    DraftRecord,
    DraftsStore,
    Outcome,
    RunState,
    Settled,
)
from blossom.stores.gradebook import CorrectionPage, new_correction_id
from blossom.stores.import_drafts import AnswerToKeep, StoredReading, new_creation_token
from blossom.stores.project_state import (
    Assignment,
    AssignmentKind,
    ClaimReadings,
    ProjectStateStore,
    Saved,
    StatusReport,
    StudentStatus,
)
from blossom.stores.reflections import Reflection, ReflectionsStore, ReflectionSubject
from blossom.stores.support_rules import SupportRule, SupportRulesStore
from blossom.stores.workload_signals import WorkloadSignalsStore
from blossom.views import PlanRunView
from tests.state_guard import require_protection

FIXTURE_TIMEZONE = "America/New_York"
"""The zone the synthetic fixtures are written in. A fictional household's."""
FIXTURES = REPOSITORY_ROOT / "data" / "synthetic"
"""The synthetic set the suite runs against; the household's default is no fixture."""
ORIGIN = "http://testserver"
"""Where the test client's requests come from, as the app reads them: its own address."""
SAME_ORIGIN = {"Origin": ORIGIN}
"""The header every test client sends with every request, as a browser sends it with a
form or a script call: a request that would change something is refused without one
naming this server, so a client without it stands for a request made from elsewhere."""


class OffsetlessTimeZone(tzinfo):
    """A zone that names itself and returns no offset.

    Python reads a datetime carrying this as naive, because aware means having
    a ``tzinfo`` that answers with an offset. A guard that only tests
    ``tzinfo is not None`` lets it through, and ``astimezone`` then treats it
    as the running machine's local time.
    """

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        """No offset, which is what makes a datetime carrying this naive."""
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        """No daylight-saving information either."""
        return None

    def tzname(self, dt: datetime | None) -> str:
        """A name, so the value looks aware at a glance."""
        return "offsetless"


NAIVE_INSTANTS = [
    # Naive on purpose: this list exists to prove the guards refuse it.
    datetime(2026, 8, 19, 9, 0),  # noqa: DTZ001
    datetime(2026, 8, 19, 9, 0, tzinfo=OffsetlessTimeZone()),
]
"""The two shapes Python calls naive: no zone at all, and a zone with no offset."""

OBSERVED_AT = datetime(2026, 8, 19, 9, 0, tzinfo=UTC)


def fixture_clock(instant: datetime | None = None) -> FrozenClock:
    """A clock in the fixtures' zone, pinned to their week unless told otherwise."""
    return FrozenClock(instant or OBSERVED_AT, ZoneInfo(FIXTURE_TIMEZONE))


def fixture_settings(**environ: str) -> Settings:
    """Settings for a test that starts the app, in the fixtures' time zone.

    The application has no default zone, so a test that builds settings from an
    explicit mapping has to supply one. This keeps that from being repeated,
    and keeps the value in one place if the fixtures ever move. The synthetic
    set is named the same way, since the household's default is no fixture.

    For a run the state guard stands behind. Anywhere else the paths these
    settings name are the defaults, the checkout's own record, so it refuses
    before it builds them.
    """
    require_protection("fixture_settings")
    return Settings.from_environment(
        {TIMEZONE_VARIABLE: FIXTURE_TIMEZONE, FIXTURE_PATH_VARIABLE: str(FIXTURES), **environ}
    )


def record(channel: SourceChannel, value: str, *, confidence: float = 0.8) -> SourceRecord:
    """Build a source record with a fixed observation time."""
    return SourceRecord(
        channel=channel,
        asserted_value=value,
        observed_at=OBSERVED_AT,
        confidence=confidence,
    )


class Scripted[T: BaseModel]:
    """A model callable that answers from a list and keeps every brief it was sent.

    Stands in for the planner or the critic. It raises rather than inventing an
    answer when the script runs out, so a test that makes one call too many
    fails there and not on a later assertion.
    """

    def __init__(self, *answers: ModelAnswer[T]) -> None:
        self.answers = list(answers)
        self.briefs: list[list[BaseMessage]] = []

    async def __call__(self, messages: Sequence[BaseMessage]) -> ModelAnswer[T]:
        self.briefs.append(list(messages))
        if not self.answers:
            msg = f"the script ran out after {len(self.briefs) - 1} calls"
            raise AssertionError(msg)
        return self.answers.pop(0)

    @property
    def calls(self) -> int:
        """How many times the graph asked."""
        return len(self.briefs)


def ok[T: BaseModel](parsed: T) -> ModelAnswer[T]:
    """A complete, parsed answer, the shape a healthy model call produces."""
    return ModelAnswer(parsed=parsed, stop_reason="end_turn", parsing_error=None)


def hosted_tracer_attached() -> bool:
    """Ask the framework's real consumer whether it would attach a hosted tracer."""
    handlers = CallbackManager.configure().handlers
    return any(isinstance(handler, LangChainTracer) for handler in handlers)


# ------------------------------------------------ the two-assignment scripted graph


ZONE = ZoneInfo(FIXTURE_TIMEZONE)


PLAN_DATE = date(2026, 8, 19)


OBSERVED = datetime(2026, 8, 18, 9, 0, tzinfo=UTC)


ESSAY = Assignment(
    assignment_id="assignment-canal-essay",
    course="World History",
    title="Canal Era comparison essay",
    due_date=date(2026, 8, 21),
    dependencies=[],
    reported_submission_status="in_progress",
)


PROBLEM_SET = Assignment(
    assignment_id="assignment-algebra-set",
    course="Algebra II",
    title="Quadratic modeling problem set",
    due_date=date(2026, 8, 24),
    dependencies=[],
    reported_submission_status="not_started",
)


def block(assignment: str, start: str, end: str) -> PlanBlock:
    return PlanBlock(
        assignment_id=assignment,
        starts_at=time.fromisoformat(start),
        ends_at=time.fromisoformat(end),
        rationale="the hardest thing first, while she is fresh",
    )


def good_plan() -> DailyPlan:
    return DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[block("assignment-canal-essay", "16:30", "17:30")],
        deferred=[Deferral(assignment_id="assignment-algebra-set", reason="not due until Monday")],
    )


def finding(
    judgment: Judgment, criterion: Criterion = Criterion.ORDER, critique: str = "reads well"
) -> CriterionFinding:
    return CriterionFinding(criterion=criterion, critique=critique, judgment=judgment)


def accepting() -> CriticVerdict:
    return CriticVerdict(findings=[finding(Judgment.PASSES, criterion) for criterion in Criterion])


class TwoChannelSource:
    """Deadline records for the two fixture assignments: one corroborated, one disputed."""

    def assignments(self) -> list[Assignment]:
        return [ESSAY, PROBLEM_SET]

    def deadline_records(self, assignment_id: str) -> list[SourceRecord]:
        if assignment_id == ESSAY.assignment_id:
            return [
                self.record(SourceChannel.LMS, "2026-08-21"),
                self.record(SourceChannel.PARENT_ENTRY, "2026-08-21"),
            ]
        if assignment_id == PROBLEM_SET.assignment_id:
            return [
                self.record(SourceChannel.LMS, "2026-08-24"),
                self.record(SourceChannel.PARENT_ENTRY, "2026-08-25"),
            ]
        return []

    def deadline_records_by_assignment(
        self, assignment_ids: Iterable[str] | None = None
    ) -> dict[str, list[SourceRecord]]:
        """The same answers asked for together, so a subclass changes one method."""
        named = (
            [item.assignment_id for item in self.assignments()]
            if assignment_ids is None
            else assignment_ids
        )
        return {name: claims for name in named if (claims := self.deadline_records(name))}

    def read_claims(self, assignment_ids: Iterable[str] | None = None) -> ClaimReadings:
        """The same answers, with nothing that cannot be read."""
        return ClaimReadings(self.deadline_records_by_assignment(assignment_ids), frozenset())

    def support_rules(self) -> list[SupportRule]:
        """The graph tests seed rules through the store, not the source."""
        return []

    def reflections(self) -> list[Reflection]:
        """The graph tests seed notes through the store, not the source."""
        return []

    @staticmethod
    def record(channel: SourceChannel, value: str) -> SourceRecord:
        return SourceRecord(
            channel=channel,
            asserted_value=value,
            observed_at=OBSERVED,
            confidence=0.8,
        )


def stores(
    assignments: Sequence[Assignment] = (ESSAY, PROBLEM_SET),
) -> tuple[ProjectStateStore, SupportRulesStore, ReflectionsStore]:
    project_state = ProjectStateStore(
        sqlite3.connect(":memory:", check_same_thread=False), fixture_clock()
    )
    project_state.upsert_assignments(list(assignments))
    return project_state, SupportRulesStore(), ReflectionsStore()


def graph_with(
    planner: Ask[DailyPlan],
    critic: Ask[CriticVerdict],
    *,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
    drafts: DraftsStore | None = None,
    assignments: Sequence[Assignment] = (ESSAY, PROBLEM_SET),
    rules: Sequence[str] = (),
    notes: Sequence[str] = (),
    source: TwoChannelSource | None = None,
    signals: WorkloadSignalsStore | None = None,
    evening_minutes: int = DEFAULT_EVENING_MINUTES,
    too_much_minutes: int = DEFAULT_TOO_MUCH_MINUTES,
    reports: Sequence[tuple[str, StudentStatus, str | None]] = (),
    on_record: ProjectStateStore | None = None,
    clock: Clock | None = None,
) -> CompiledPlanGraph:
    """The graph over in-memory stores. ``reports`` are what she has said about her part
    of each assignment named, status and note, saved before the run reads the week.
    ``on_record`` is a store the test made itself, from ``stores``, so it can change the
    record while a run is on its way."""
    project_state, support_rules, reflections = stores(assignments)
    if on_record is not None:
        project_state = on_record
    for assignment_id, status, note in reports:
        saved = project_state.report_status(
            assignment_id, status, note, expected_head=None, now=OBSERVED, today=PLAN_DATE
        )
        assert isinstance(saved, Saved)
    for index, rule in enumerate(rules):
        support_rules.add_rule(
            SupportRule(rule_id=f"rule-{index}", instruction=rule, asserted_at=OBSERVED)
        )
    for index, note in enumerate(notes):
        reflections.write(
            Reflection(
                reflection_id=f"note-{index}",
                subject=ReflectionSubject.SYSTEM,
                observation=note,
                observed_at=OBSERVED,
            )
        )
    return build_plan_graph(
        project_state=project_state,
        support_rules=support_rules,
        reflections=reflections,
        drafts=drafts or drafts_in_memory(),
        signals=signals or signals_in_memory(),
        clock=clock or fixture_clock(),
        planner=planner,
        critic=critic,
        checkpointer=checkpointer or InMemorySaver(),
        source=source or TwoChannelSource(),
        evening_minutes=evening_minutes,
        too_much_minutes=too_much_minutes,
    )


def drafts_in_memory() -> DraftsStore:
    return DraftsStore(sqlite3.connect(":memory:", check_same_thread=False), fixture_clock())


def changed_by_hand(drafts: DraftsStore, sql: str, parameters: Sequence[object] = ()) -> None:
    """Run one write straight on the drafts file's connection and commit it, holding the
    store's own lock, so it never interleaves with a call the store makes on another thread."""
    with drafts._lock:
        drafts._connection.execute(sql, parameters)
        drafts._connection.commit()


def settled_run(
    drafts: DraftsStore,
    draft: Draft,
    *,
    thread_id: str,
    plan_date: date,
    outcome: Outcome = "accepted",
    steps: Sequence[StepRecord] = (),
    too_much: bool = False,
    inputs_digest: str | None = None,
    plan_assignment_ids: Sequence[str] | None = None,
    now: Callable[[], float] = monotonic,
) -> Settled:
    """Admit a run, save its draft and settle it, as a run that ends well does.

    ``now`` is the store's monotonic clock, from which the run's deadline is set.
    """
    blocking = drafts.admit_run(
        thread_id, plan_date=plan_date, deadline_mono=now() + RUN_DEADLINE_SECONDS
    )
    if blocking is not None:
        msg = f"run {blocking.run_id!r} is still running"
        raise AssertionError(msg)
    drafts.record_waiting(
        draft,
        thread_id=thread_id,
        plan_date=plan_date,
        outcome=outcome,
        steps=steps,
        too_much=too_much,
        inputs_digest=inputs_digest,
        plan_assignment_ids=plan_assignment_ids,
    )
    return drafts.settle_run(thread_id)


def ended_run(
    drafts: DraftsStore,
    *,
    thread_id: str,
    plan_date: date,
    outcome: str,
    steps: Sequence[StepRecord] = (),
    now: Callable[[], float] = monotonic,
) -> RunState:
    """Admit a run and end it without a plan, as a run that stops before the gate does."""
    blocking = drafts.admit_run(
        thread_id, plan_date=plan_date, deadline_mono=now() + RUN_DEADLINE_SECONDS
    )
    if blocking is not None:
        msg = f"run {blocking.run_id!r} is still running"
        raise AssertionError(msg)
    ended = drafts.end_run(thread_id, reason=outcome, steps=steps)
    if ended is None:
        msg = f"run {thread_id!r} was not admitted"
        raise AssertionError(msg)
    return ended


async def plan_evening(
    graph: CompiledPlanGraph,
    plan_date: date,
    state: ApplicationState,
    *,
    budget: RunBudget | None = None,
) -> PlanRunView:
    """Plan one evening through ``make_plan``, as a planning route does, and answer with
    the run as the parent reads it."""
    return (await make_plan(graph, plan_date, state, budget=budget)).view


def signals_in_memory() -> WorkloadSignalsStore:
    return WorkloadSignalsStore(
        sqlite3.connect(":memory:", check_same_thread=False), fixture_clock()
    )


# ------------------------------------------------- the fixture week through the app


def fixture_week_plan() -> DailyPlan:
    """A plan that passes every check against the fixture week."""
    return DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[
            PlanBlock(
                assignment_id="assignment-canal-essay",
                starts_at=time(16, 30),
                ends_at=time(17, 30),
                rationale="the essay first, while she is fresh",
            ),
            PlanBlock(
                assignment_id="assignment-science-fair-proposal",
                starts_at=time(18, 0),
                ends_at=time(18, 30),
                rationale="nobody has confirmed this date, so it gets done tonight",
            ),
        ],
        deferred=[
            Deferral(assignment_id="assignment-algebra-set", reason="not due until Monday"),
            Deferral(
                assignment_id="assignment-textbook-cover", reason="five minutes on the weekend"
            ),
            Deferral(assignment_id="assignment-reading-log", reason="a page a night is on track"),
            Deferral(assignment_id="assignment-signed-syllabus", reason="ask what the date is"),
            Deferral(assignment_id="assignment-vocabulary-quiz", reason="the portal says Friday"),
        ],
    )


def light_fixture_plan() -> DailyPlan:
    """The fixture week's plan cut to fit a reduced evening: the essay, and the rest put off."""
    whole = fixture_week_plan()
    return DailyPlan(
        plan_date=PLAN_DATE,
        blocks=whole.blocks[:1],
        deferred=[
            *whole.deferred,
            Deferral(
                assignment_id="assignment-science-fair-proposal", reason="tonight is too much"
            ),
        ],
    )


def forgetful_fixture_plan() -> DailyPlan:
    """Leaves two assignments unmentioned, so tier one fails every round."""
    return DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[
            PlanBlock(
                assignment_id="assignment-canal-essay",
                starts_at=time(16, 30),
                ends_at=time(17, 30),
                rationale="the essay first",
            )
        ],
    )


def scripted_graphs(
    planner: Callable[[], list[DailyPlan]],
    critic: Callable[[], list[CriticVerdict]],
    *,
    planners: list[Scripted[DailyPlan]] | None = None,
    critics: list[Scripted[CriticVerdict]] | None = None,
) -> Callable[..., PlanGraphs]:
    """A replacement for the route's graphs dependency, over the app's own stores.

    Scripted models, and permission to start, so a run can be driven in an
    application that has no key; the models are never asked for one. Each
    planner built is added to ``planners`` when a test hands a list in, so
    it can read how often a run asked and what it was sent, and each critic
    to ``critics`` the same way.
    """

    def override(
        state: Annotated[ApplicationState, Depends(get_application_state)],
    ) -> PlanGraphs:
        def build() -> CompiledPlanGraph:
            asked = Scripted(*[ok(plan) for plan in planner()])
            if planners is not None:
                planners.append(asked)
            reviewer = Scripted(*[ok(verdict) for verdict in critic()])
            if critics is not None:
                critics.append(reviewer)
            return plan_graph_for(state, planner=asked, critic=reviewer)

        return PlanGraphs(build=build, may_start=True)

    return override


def model_graphs(
    planner: Callable[[], Ask[DailyPlan]],
    critic: Callable[[], Ask[CriticVerdict]],
    *,
    budget: Callable[[], RunBudget] = RunBudget,
) -> Callable[..., PlanGraphs]:
    """The graphs dependency over the app's own stores, with the model callables and the run
    budget each build is given: for a model that is slow, busy, or answers badly."""

    def override(
        state: Annotated[ApplicationState, Depends(get_application_state)],
    ) -> PlanGraphs:
        return PlanGraphs(
            build=lambda: plan_graph_for(state, planner=planner(), critic=critic()),
            may_start=True,
            budget=budget,
        )

    return override


class FakeTime:
    """A monotonic clock a test moves by hand, and a sleep that moves it instead of waiting.

    ``run`` drives a coroutine on an event loop whose ``time()`` reads this clock, so
    ``asyncio.timeout``, ``asyncio.wait(timeout=)`` and ``call_later`` expire when the
    test moves the clock, never by waiting.
    """

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.loop: asyncio.AbstractEventLoop | None = None

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds

    def advance(self, seconds: float) -> None:
        """Move the clock on, from any thread, and wake the loop that reads it."""
        self.now += seconds
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: None)

    def budget(self, seconds: float = RUN_DEADLINE_SECONDS) -> RunBudget:
        """A run's time limit read from this clock."""
        return RunBudget(seconds=seconds, clock=self, sleep=self.sleep)

    def run[T](self, main: Coroutine[Any, Any, T]) -> T:
        """What ``main`` returns, run on an event loop whose ``time()`` reads this clock."""

        def made() -> asyncio.AbstractEventLoop:
            loop = asyncio.new_event_loop()
            loop.time = self  # type: ignore[method-assign]
            self.loop = loop
            return loop

        try:
            with asyncio.Runner(loop_factory=made) as runner:
                return runner.run(main)
        finally:
            self.loop = None


type Turn[T: BaseModel] = tuple[float, ModelAnswer[T] | Exception | None]
"""Seconds a request takes on a ``FakeTime``, then its answer, the error it raises, or
``None`` for a request that never answers."""


class Spending[T: BaseModel]:
    """A model callable whose requests each take some seconds of a ``FakeTime``.

    The clock moves on as the request is made, and then the turn's answer is returned or
    its error raised; a turn with no answer waits until the run's own limit ends it. Like
    ``Scripted``, it keeps every brief and raises when its turns run out.
    """

    def __init__(self, time: FakeTime, *turns: Turn[T]) -> None:
        self.time = time
        self.turns = list(turns)
        self.briefs: list[list[BaseMessage]] = []

    async def __call__(self, messages: Sequence[BaseMessage]) -> ModelAnswer[T]:
        self.briefs.append(list(messages))
        if not self.turns:
            msg = f"the script ran out after {len(self.briefs) - 1} calls"
            raise AssertionError(msg)
        seconds, answer = self.turns.pop(0)
        self.time.now += seconds
        if answer is None:
            await asyncio.Event().wait()
            msg = "a request that never answers answered"
            raise AssertionError(msg)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def calls(self) -> int:
        """How many requests the run made."""
        return len(self.briefs)


class Awaited:
    """A planner whose one request is awaited until it is canceled. It says when it is
    asked, and whether a cancel reached it."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.canceled = False

    async def __call__(self, messages: Sequence[BaseMessage]) -> ModelAnswer[DailyPlan]:
        self.asked.set()
        try:
            await asyncio.Event().wait()
        except Exception:
            raise
        except BaseException:
            self.canceled = True
            raise
        msg = "a request that never answers answered"
        raise AssertionError(msg)


def admissions_refused(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """From here on, the worker thread an admission asks for is refused, as an executor that
    can't start a thread refuses it; every other call gets its thread. The list names each
    run_id whose admission was refused. Both modules that hand work to a thread see it."""
    refused: list[str] = []

    class Refusing:
        def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
            self.loop = loop

        def run_in_executor(self, executor: Any, call: Callable[..., Any], *args: Any) -> Any:  # noqa: ANN401
            if isinstance(call, partial) and getattr(call.func, "__name__", "") == "admit_run":
                refused.append(str(call.args[0]))
                msg = "can't start new thread"
                raise RuntimeError(msg)
            return self.loop.run_in_executor(executor, call, *args)

        def __getattr__(self, name: str) -> Any:  # noqa: ANN401
            return getattr(self.loop, name)

    shim = types.SimpleNamespace(**vars(asyncio))
    shim.get_running_loop = lambda: Refusing(asyncio.get_running_loop())
    for module in ("blossom.routes.runs", "blossom.agent.runs"):
        monkeypatch.setattr(f"{module}.asyncio", shim)
    return refused


class Gated:
    """Wraps one store method: each call says it began, then waits on its worker thread
    until the test lets it go, and says when it returned.

    It stands for a write waiting for the store, so a test orders the write against the
    clock and a cancel with events, never by sleeping. Only one event loop's thread calls
    ``began`` and ``returned``; a call never let go fails after ``STORE_WAIT_SECONDS``."""

    def __init__(self, call: Callable[..., Any], loop: asyncio.AbstractEventLoop) -> None:
        self.call = call
        self.loop = loop
        self.began = asyncio.Event()
        self.returned = asyncio.Event()
        self.go = threading.Event()
        self.calls = 0

    def __call__(self, *args: object, **kwargs: object) -> Any:  # noqa: ANN401
        self.calls += 1
        self.loop.call_soon_threadsafe(self.began.set)
        try:
            if not self.go.wait(STORE_WAIT_SECONDS):
                msg = "the test never let the call go"
                raise AssertionError(msg)
            return self.call(*args, **kwargs)
        finally:
            self.loop.call_soon_threadsafe(self.returned.set)


def work_listed(brief: Sequence[BaseMessage]) -> str:
    """The assignments a brief lists, whole: what the model was given to plan or review."""
    text = human_text(brief)
    return text[text.index("<assignments>") : text.index("</assignments>")]


def human_text(brief: Sequence[BaseMessage]) -> str:
    human = [message for message in brief if isinstance(message, HumanMessage)]
    assert len(human) == 1
    return str(human[0].content)


# ------------------------------------------------------------- her page, driven through the app

HER_PAGE = "/student/due-this-week"
ESSAY_ID = "assignment-canal-essay"
ESSAY_TITLE = "Canal Era comparison essay"
FIXTURE_WEEK = "2026-08-17"
"""The Monday of the fixture week her page shows on the pinned day."""
HERS = "the blue bicycle in the hallway"
THEIRS = "coffee before the school run"
PAGE_HEADERS = {"Accept": "text/html"}
MISSING_EMAIL = (
    "Assignments:\n08/19 World History - A: Homework: Canal Era comparison essay Grade: Missing\n"
)


class Answer(Protocol):
    """What these tests read of a response, whatever client library made it."""

    @property
    def status_code(self) -> int: ...

    @property
    def text(self) -> str: ...

    @property
    def headers(self) -> Mapping[str, str]: ...


def browser(*, key: bool = False, **environ: str) -> TestClient:
    """Her page on the pinned day, with scripted models when ``key`` is set. For a run
    the state guard stands behind, like the settings it is built on."""
    require_protection("browser")
    with_key = {ANTHROPIC_API_KEY_VARIABLE: "not-a-key-and-never-sent"} if key else {}
    app = create_app(fixture_settings(BLOSSOM_TODAY=PLAN_DATE.isoformat(), **with_key, **environ))
    if key:
        app.dependency_overrides[plan_graphs] = scripted_graphs(
            lambda: [fixture_week_plan()], lambda: [accepting()]
        )
    return TestClient(app, follow_redirects=False, headers=SAME_ORIGIN)


PATHS = ("BLOSSOM_DATABASE_PATH", "BLOSSOM_CHECKPOINT_PATH", "BLOSSOM_TRACE_PATH")
"""The settings that place one household's three files."""


def every_route(routes: Iterable[BaseRoute]) -> Iterator[BaseRoute]:
    """Every route the application answers on, each included router opened up."""
    for route in routes:
        included = getattr(route, "original_router", None)
        if included is None:
            yield route
        else:
            yield from every_route(included.routes)


def files_in(folder: pathlib.Path) -> dict[str, str]:
    """The three files of one household under ``folder``, so a second app can open them
    on another day or with the sign-in on."""
    return {name: str(folder / f"{name.lower()}.sqlite3") for name in PATHS}


def signed_in_household(tmp_path: pathlib.Path) -> Settings:
    """The pinned day with the sign-in on, its files under ``tmp_path``. For a run the
    state guard stands behind: a folder handed in is the caller's word, not a check."""
    require_protection("signed_in_household")
    return fixture_settings(
        BLOSSOM_TODAY=PLAN_DATE.isoformat(),
        BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
        BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
        BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
        BLOSSOM_STUDENT_PASSPHRASE=HERS,
        BLOSSOM_PARENT_PASSPHRASE=THEIRS,
    )


def linked_to(folder: pathlib.Path, link: pathlib.Path) -> pathlib.Path | None:
    """A junction on Windows, a symlink elsewhere, or None where neither can be made."""
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(folder), str(link))
        else:
            link.symlink_to(folder, target_is_directory=True)
    except OSError:
        return None
    return link


def state_of(client: TestClient) -> ApplicationState:
    state: ApplicationState = getattr(client.app.state, STATE_ATTRIBUTE)  # type: ignore[attr-defined]
    return state


def store_of(client: TestClient) -> ProjectStateStore:
    """The record's store the application on this client holds."""
    return state_of(client).project_state


def client_for(settings: Settings) -> TestClient:
    """The application on these settings as its own pages reach it: every form from this
    origin, and no redirect followed."""
    return TestClient(create_app(settings), follow_redirects=False, headers=SAME_ORIGIN)


def signed_in(client: TestClient, passphrase: str) -> None:
    """Sign in on this client with a passphrase that must open the door."""
    came_in = client.post("/sign-in", data={"passphrase": passphrase})
    assert came_in.status_code == 303, came_in.text


def sent_raw(client: TestClient, query: bytes) -> TestClient:
    """A client for the same app whose requests carry ``query`` as their query bytes, as a
    client that escapes nothing would send them."""
    app = client.app

    async def raw(scope: Scope, receive: Receive, send: Send) -> None:
        await app({**scope, "query_string": query}, receive, send)

    return TestClient(raw, follow_redirects=False, raise_server_exceptions=False)


@contextmanager
def serving(browser: TestClient) -> Iterator[int]:
    """The app this client holds, on a free loopback port for this block: the port."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(
            browser.app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            log_config=None,
            lifespan="off",
            ws="none",
            http="h11",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(400):
        if server.started:
            break
        sleep(0.05)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=30)


def as_a_browser_sends(form: Mapping[str, str]) -> dict[str, str]:
    """A form as a browser submits it: every line break in a name or a value, a line feed or
    a carriage return alone, sent as a carriage return and a line feed."""

    def crlf(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")

    return {crlf(name): crlf(value) for name, value in form.items()}


class PathAsServed:
    """The path as a real server hands it to the application: the raw path, its escapes
    undone once.

    The test client undoes them twice: the path it takes from its request is
    already decoded, and it decodes that again. Nothing shows for any id but
    one that holds an escaped percent sign, where the second pass turns
    ``unit%2F3`` into ``unit/3``, which is another assignment. Uvicorn
    decodes once. A test about such an id puts this in front of the
    application, so what reaches the routes is what reaches them at home.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope = {**scope, "path": unquote(scope["raw_path"].decode("ascii"))}
        await self.app(scope, receive, send)


def as_served(client: TestClient) -> TestClient:
    """The same client over the same application, with paths decoded as a server decodes
    them. Called before the client is entered, while the application can still be wrapped."""
    client.app.add_middleware(PathAsServed)  # type: ignore[attr-defined]
    return client


def with_clock(client: TestClient, clock: Clock) -> None:
    """Give a running application another clock, as a day turning over does."""
    state = state_of(client)
    setattr(client.app.state, STATE_ATTRIBUTE, dataclasses.replace(state, clock=clock))  # type: ignore[attr-defined]


def with_real_clock(client: TestClient, clock: Clock) -> None:
    """Give a running application another real clock, the one a form's issue time is read from."""
    state = state_of(client)
    setattr(client.app.state, STATE_ATTRIBUTE, dataclasses.replace(state, real_clock=clock))  # type: ignore[attr-defined]


class SetClock:
    """A clock whose household day is whatever the test last set."""

    def __init__(self, day: date, at: datetime) -> None:
        self.day = day
        self.at = at
        self._zone = ZoneInfo(FIXTURE_TIMEZONE)

    @property
    def zone(self) -> ZoneInfo:
        return self._zone

    def now(self) -> datetime:
        return self.at

    def today(self) -> date:
        return self.day


class ReportsWhileAsked[T: BaseModel]:
    """A model callable whose first answer comes only after her Done has landed, as a save
    does that arrives while the call is pending. It takes the decision lock for the save,
    as her page's route does, so a run that held the lock through the call would never
    answer."""

    def __init__(self, state: ApplicationState, *answers: T) -> None:
        self.state = state
        self.answers = list(answers)
        self.briefs: list[list[BaseMessage]] = []
        self.lock_was_free = False
        self.saved: object = None

    async def __call__(self, messages: Sequence[BaseMessage]) -> ModelAnswer[T]:
        self.briefs.append(list(messages))
        if self.saved is None:
            self.lock_was_free = not self.state.decision_lock.locked()
            async with self.state.decision_lock:
                self.saved = self.state.project_state.report_status(
                    ESSAY_ID,
                    "done",
                    None,
                    expected_head=None,
                    now=self.state.clock.now(),
                    today=self.state.clock.today(),
                )
        return ok(self.answers.pop(0))


def card_for(page: str, assignment_id: str) -> str:
    """One card or list entry, whole: from its id to the next card's, or the page's end."""
    start = page.index(f'id="{assignment_anchor(assignment_id)}"')
    following = page.find('id="assignment-', start + 1)
    return page[start:] if following < 0 else page[start:following]


UPDATE_FOLD: Final = '<details class="card-update"'
"""How a card's Update fold starts, as her week's page writes it."""


def in_the_open(card: str) -> str:
    """A card of her week up to its Update fold: what it shows with every fold closed."""
    return card[: card.index(UPDATE_FOLD)]


SCHOOL_PILL: Final = '<span class="pill">The school reports this'
"""How a card's pill for a school channel's report starts, whatever it reports."""
SCHOOL_SAYS: Final = SCHOOL_PILL + " {}</span>"
"""What a school channel reports, as a card of her week says it, with a place for the
status."""
SCHOOL_REPORTS_MISSING: Final = SCHOOL_SAYS.format("missing")
"""A school channel's report that the work is missing, as a card of her week says it."""


def hidden(html: str, name: str) -> str:
    """The value of the hidden field ``name`` in a piece of a page."""
    match = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert match is not None, name
    return match.group(1)


def outside_earlier_work(page: str) -> str:
    """Her page without its Earlier homework to check section, which lists work due before
    today on every week shown: the week shown and everything else."""
    start = page.find('<section class="panel assigned earlier-work"')
    if start < 0:
        return page
    return page[:start] + page[page.index("</section>", start) + len("</section>") :]


def main_of(page: str) -> str:
    """The page's main part, where every fact and control of the page is."""
    return page.split('<main id="main">', 1)[1].split("</main>", 1)[0]


def words(html: str) -> str:
    """A piece of a page as the words it reads, with tags dropped and entities undone."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split()).replace(" .", ".")


def lands_on(page: str, address: str) -> str:
    """The opening tag of the element a browser lands on for an address: the element whose
    id is the fragment as written, or failing that the fragment with its escapes undone,
    which is the order a browser tries them in. Empty when the fragment names nothing."""
    fragment = urlsplit(address).fragment
    tags = {
        unescape(found.group(1)): found.group(0)
        for found in re.finditer(r'<\w+\b[^>]*?\sid="([^"]*)"[^>]*>', page)
    }
    return tags.get(fragment) or tags.get(unquote(fragment)) or ""


class _FormReader(HTMLParser):
    """Every form of a page with what each would send: inputs of every kind but the ones a
    browser leaves out, text areas, and lists, their values as a browser reads them. A
    list sends the option marked as selected, or its first option when none is."""

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[tuple[str, dict[str, str]]] = []
        self._fields: dict[str, str] | None = None
        self._area: str | None = None
        self._list: str | None = None
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "form":
            self._fields = {}
            self.forms.append((given.get("action") or "", self._fields))
        elif self._fields is None or "disabled" in given:
            return
        elif tag == "option":
            if self._list is not None and ("selected" in given or self._list not in self._fields):
                self._fields[self._list] = given.get("value") or ""
        elif not given.get("name"):
            return
        elif tag == "select":
            self._list = str(given["name"])
        elif tag == "input" and (
            given.get("type") not in ("radio", "checkbox", "submit") or "checked" in given
        ):
            self._fields[str(given["name"])] = given.get("value") or ""
        elif tag == "textarea":
            self._area = str(given["name"])
            self._fields[self._area] = ""

    def handle_data(self, data: str) -> None:
        if self._area is not None and self._fields is not None:
            self._fields[self._area] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            if self._area is not None and self._fields is not None:
                # A browser drops one line break that opens a textarea's text.
                text = self._fields[self._area]
                self._fields[self._area] = text[1:] if text.startswith("\n") else text
            self._area = None
        elif tag == "select":
            self._list = None
        elif tag == "form":
            self._fields = None


class _Names(HTMLParser):
    """Each button, link and summary of a page, or each element of ``named``: the words it
    shows, and the name a screen reader or voice control uses, which is its label when it
    has one and else its words, visually hidden ones included. Visually hidden words are
    laid out apart from the words beside them, so a browser's name sets them off with a
    space: hidden words that start with punctuation read with a space before it."""

    def __init__(self, page: str, named: tuple[str, ...] = ("button", "a", "summary")) -> None:
        super().__init__(convert_charrefs=True)
        self.controls: list[tuple[str, str]] = []
        self._named = named
        self._open: list[tuple[str, str | None, list[str], list[str]]] = []
        self._hidden = 0
        self._spans: list[bool] = []
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag in self._named:
            self._open.append((tag, given.get("aria-label"), [], []))
        elif tag == "span":
            hides = "visually-hidden" in (given.get("class") or "").split()
            self._spans.append(hides)
            self._hidden += hides
            if hides:
                self._set_off()

    def handle_data(self, data: str) -> None:
        for _, _, shown, heard in self._open:
            heard.append(data)
            if not self._hidden:
                shown.append(data)

    def _set_off(self) -> None:
        for _, _, _, heard in self._open:
            heard.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._spans:
            hid = self._spans.pop()
            self._hidden -= hid
            if hid:
                self._set_off()
        elif self._open and self._open[-1][0] == tag:
            _, label, shown, heard = self._open.pop()
            words = " ".join("".join(shown).split())
            name = " ".join((label if label is not None else "".join(heard)).split())
            if words:
                self.controls.append((words, name))


def control_names(page: str) -> list[tuple[str, str]]:
    """Each button, link and summary of a page as (the words it shows, its name)."""
    return _Names(page).controls


def field_names(page: str) -> list[tuple[str, str]]:
    """Each legend and label of a page as (the words it shows, the name it gives its group
    or field)."""
    return _Names(page, ("legend", "label")).controls


def names_without_their_words(page: str) -> list[tuple[str, str]]:
    """The controls whose name leaves out the words they show, as (shown, name). WCAG 2.5.3
    asks that a control's name contain its visible label."""
    return [
        (words, name)
        for words, name in _Names(page).controls
        if words.casefold() not in name.casefold()
    ]


def names_not_led_by_their_words(page: str) -> list[tuple[str, str]]:
    """The controls whose name doesn't start with the words they show: Blossom's convention,
    which is stricter than WCAG, so a name reads the way the control looks."""
    return [
        (words, name)
        for words, name in _Names(page).controls
        if not name.casefold().startswith(words.casefold())
    ]


@dataclasses.dataclass
class _Owned:
    """One form of a page by the form-owner rule: its id and action, and the controls it
    owns, nested in its markup with no ``form`` attribute, or anywhere naming its id."""

    form_id: str | None
    action: str
    controls: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    buttons: list[tuple[int, dict[str, str | None]]] = dataclasses.field(default_factory=list)


class _OwnerReader(HTMLParser):
    """Read a page's forms the way a browser assigns controls to them, refusing what these
    pages never write rather than interpreting it: a form inside another, ``formmethod``,
    ``formenctype``, and a ``form`` attribute naming no form or several. Only hidden and
    text inputs, checked radio buttons, textareas and submit buttons are read."""

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[_Owned] = []
        self._loose: list[tuple[str, str, str]] = []
        self._loose_buttons: list[tuple[str, tuple[int, dict[str, str | None]]]] = []
        self._at = 0
        self._open: _Owned | None = None
        self._area: tuple[str, str | None, list[str]] | None = None
        self.feed(page)
        for owner, name, value in self._loose:
            self._owner(owner).controls.append((name, value))
        for owner, button in self._loose_buttons:
            self._owner(owner).buttons.append(button)
        for form in self.forms:
            form.buttons.sort(key=lambda placed: placed[0])

    def _owner(self, form_id: str) -> _Owned:
        named = [form for form in self.forms if form.form_id == form_id]
        assert len(named) == 1, (form_id, len(named))
        return named[0]

    def _keep(self, owner: str | None, name: str, value: str) -> None:
        if owner is not None:
            self._loose.append((owner, name, value))
        elif self._open is not None:
            self._open.controls.append((name, value))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        assert "formmethod" not in given, given
        assert "formenctype" not in given, given
        owner = given.get("form")
        if tag == "form":
            assert self._open is None, "a form inside another"
            self._open = _Owned(given.get("id"), given.get("action") or "")
            self.forms.append(self._open)
        elif tag == "input":
            kind = (given.get("type") or "text").lower()
            name = given.get("name")
            if name is None or kind not in ("hidden", "text", "radio"):
                return
            if kind == "radio" and "checked" not in given:
                return
            self._keep(owner, name, given.get("value") or "")
        elif tag == "textarea" and given.get("name"):
            self._area = (given["name"] or "", owner, [])
        elif tag == "button" and (given.get("type") or "submit") == "submit":
            self._at += 1
            if owner is not None:
                self._loose_buttons.append((owner, (self._at, given)))
            elif self._open is not None:
                self._open.buttons.append((self._at, given))

    def handle_data(self, data: str) -> None:
        if self._area is not None:
            self._area[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea" and self._area is not None:
            name, owner, text = self._area
            # A browser drops one line break that opens a textarea's text.
            value = "".join(text)
            self._keep(owner, name, value[1:] if value.startswith("\n") else value)
            self._area = None
        elif tag == "form":
            self._open = None


def owner_of(page: str, button: str) -> _Owned:
    """The one form that owns the submit button named ``button`` on the page."""
    found = [
        form
        for form in _OwnerReader(page).forms
        if any(given.get("name") == button for _, given in form.buttons)
    ]
    assert len(found) == 1, (button, len(found))
    return found[0]


def pressed_form(page: str, button: str) -> tuple[str, dict[str, str]]:
    """Where a press of the submit button named ``button`` goes and what it sends, as a
    browser makes it: every control its form owns, by the form-owner rule, with the pressed
    button's own name and value and no other button's, to its ``formaction`` when it has
    one and to its form's action otherwise."""
    form = owner_of(page, button)
    (given,) = [given for _, given in form.buttons if given.get("name") == button]
    sent: dict[str, str] = {}
    for name, value in form.controls:
        assert name not in sent, name
        sent[name] = value
    sent[button] = given.get("value") or ""
    return unescape(given.get("formaction") or form.action), sent


def first_button_of(page: str, form_id: str) -> dict[str, str | None]:
    """The first submit button in tree order that the form with this id owns: the one a
    browser presses for Enter in one of its fields."""
    (form,) = [form for form in _OwnerReader(page).forms if form.form_id == form_id]
    return form.buttons[0][1]


def whole_form(html: str, action: str) -> dict[str, str]:
    """Everything the one form with this action would send with no button pressed, hidden
    and visible alike, read the way a browser reads the page."""
    found = [fields for where, fields in _FormReader(html).forms if where == action]
    assert len(found) == 1, (action, len(found))
    return dict(found[0])


class _ValueReader(HTMLParser):
    """Every control of every form with each value it may send: each radio's, checkbox's and
    option's value, checked or not, and each other input's and text area's. A control it
    doesn't know, an option with no value or a named button is refused, not read."""

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.controls: list[tuple[str, str, str, str]] = []
        self._action: str | None = None
        self._list: str | None = None
        self._area: list[str] | None = None
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "form":
            self._action = given.get("action") or ""
            return
        if self._action is None:
            return
        name = given.get("name")
        if tag == "option":
            assert self._list is not None, given
            assert given.get("value") is not None, given
            self.controls.append((self._action, "option", self._list, str(given["value"])))
        elif tag == "select":
            assert name, given
            self._list = name
        elif tag == "input":
            kind = given.get("type") or "text"
            assert kind in ("hidden", "text", "radio", "checkbox"), given
            assert name, given
            self.controls.append((self._action, kind, name, given.get("value") or ""))
        elif tag == "textarea":
            assert name, given
            self._area = [self._action, "textarea", name, ""]
        elif tag == "button":
            assert name is None, given

    def handle_data(self, data: str) -> None:
        if self._area is not None:
            self._area[3] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea" and self._area is not None:
            action, kind, name, value = self._area
            self.controls.append((action, kind, name, value))
            self._area = None
        elif tag == "select":
            self._list = None
        elif tag == "form":
            self._action = None


def form_values(html: str, action: str) -> list[tuple[str, str, str]]:
    """Every control of the forms with this action as (its kind, its name, a value it may
    send): each radio's, checkbox's and option's value, not only the checked ones."""
    return [
        (kind, name, value)
        for where, kind, name, value in _ValueReader(html).controls
        if where == action
    ]


def form_fields(html: str, action: str) -> dict[str, str]:
    """The hidden fields of the form with this action, as a browser would send them back:
    each value read out of its attribute, so what the page escaped arrives as it was."""
    start = html.index(f'action="{action}"')
    form = html[start : html.index("</form>", start)]
    found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form)
    return {name: unescape(value) for name, value in found}


FAMILY_PLAN_ACTION = "/parent/actions/plan"
HER_PLAN_ACTION = "/student/actions/plan"


def plan_form(client: TestClient, page: str = HER_PAGE, **changed: str) -> dict[str, str]:
    """The hidden fields of the plan form on ``page`` as it renders now, her week or the
    family page, read the way a browser sends them back, with ``changed`` over them. Fails
    when the page shows no plan button."""
    action = FAMILY_PLAN_ACTION if page.startswith("/parent") else HER_PLAN_ACTION
    shown = client.get(page, headers=PAGE_HEADERS)
    assert f'action="{action}"' in shown.text, f"{page} shows no plan button"
    return {**form_fields(shown.text, action), **changed}


def fresh_plan_fields(client: TestClient, **changed: str) -> dict[str, str]:
    """The fields a fresh page's plan form would carry for today, built from the state
    without showing a page, for presses a test makes where no page offers the button."""
    state = state_of(client)
    fresh = fresh_plan_form(state, state.clock.today(), state.drafts.newest_published())
    return {**fresh.fields(), **changed}


def family_plan(client: TestClient, plan_date: str, **changed: str) -> dict[str, str]:
    """The family page's plan form as it renders now, with ``plan_date`` chosen."""
    return plan_form(client, "/parent", plan_date=plan_date, **changed)


TOO_MUCH_ACTION = "/student/actions/too-much"


def signal_form(client: TestClient, **changed: str) -> dict[str, str]:
    """The hidden fields of her Too much right now form as her week renders it now, read the
    way a browser sends them back, with ``changed`` over them. Fails when her week shows no
    Too much right now button."""
    shown = client.get(HER_PAGE, headers=PAGE_HEADERS)
    assert f'action="{TOO_MUCH_ACTION}"' in shown.text, "her week shows no Too much right now"
    return {**form_fields(shown.text, TOO_MUCH_ACTION), **changed}


def fresh_signal_fields(client: TestClient, **changed: str) -> dict[str, str]:
    """The fields a fresh Too much right now form would carry for today, made from the state
    without showing a page, for presses a test makes where no page offers the button."""
    state = state_of(client)
    issued = state.real_clock.now().astimezone(UTC).strftime(ISSUED_AT_FORM)
    fields = {"signal_id": uuid4().hex, "evening": state.clock.today().isoformat()}
    return {**fields, "issued_at": issued, **changed}


def her_plan_body(client: TestClient, **changed: str) -> dict[str, str]:
    """A JSON request for today's plan as a caller makes one: a fresh run_id and issue time,
    today's evening, and today's newest plan, with ``changed`` over them."""
    return {**her_plan_request(state_of(client)), **changed}


def her_plan_request(state: ApplicationState) -> dict[str, str]:
    """``her_plan_body`` made from the state itself, for a caller with no test client."""
    today = state.clock.today()
    return {
        "run_id": uuid4().hex,
        "evening": today.isoformat(),
        "issued_at": state.real_clock.now().astimezone(UTC).strftime(ISSUED_AT_FORM),
        "newest_plan": newest_plan_for(state, today),
    }


def newest_plan_for(state: ApplicationState, evening: date | str) -> str:
    """The newest_plan a caller sends for ``evening``: the draft_id the queue's newest_plans
    lists for it, which is today's plan's on her route, or empty when none is listed."""
    try:
        day = evening if isinstance(evening, date) else date.fromisoformat(evening)
    except ValueError:
        return ""
    return next(
        (draft_id for listed, draft_id in state.drafts.newest_published_from(day) if listed == day),
        "",
    )


def family_plan_body(
    client: TestClient, plan_date: date | str | None = None, **changed: str
) -> dict[str, str]:
    """A JSON request for an evening's plan as a caller makes one: a fresh run_id and issue
    time, ``plan_date`` or today, and that evening's newest plan, with ``changed`` over them."""
    state = state_of(client)
    evening = state.clock.today() if plan_date is None else plan_date
    body = {
        "run_id": uuid4().hex,
        "plan_date": evening if isinstance(evening, str) else evening.isoformat(),
        "issued_at": state.real_clock.now().astimezone(UTC).strftime(ISSUED_AT_FORM),
        "newest_plan": newest_plan_for(state, evening),
    }
    return {**body, **changed}


def signal_kept_before(
    client: TestClient,
    evening: date,
    detail: str | None = None,
    *,
    signal_id: str | None = None,
    given_at: datetime | None = None,
) -> str:
    """A signal about ``evening`` as a file kept it before a press recorded one per evening:
    written straight to the table, at ``given_at`` or a second after the latest one kept, with
    its id kept as used, as opening that file does. Its id."""
    store = state_of(client).workload_signals
    connection = store._connection
    (kept,) = connection.execute("SELECT count(*) FROM workload_signals").fetchone()
    at = store._clock.now() + timedelta(seconds=int(kept)) if given_at is None else given_at
    given = at.isoformat()
    signal_id = uuid4().hex if signal_id is None else signal_id
    with connection:
        connection.execute(
            "INSERT INTO workload_signals (signal_id, evening, given_at, detail) "
            "VALUES (?, ?, ?, ?)",
            (signal_id, evening.isoformat(), given, detail),
        )
        connection.execute(
            "INSERT INTO workload_signal_ids (signal_id, used_at) VALUES (?, ?)", (signal_id, given)
        )
    return signal_id


MINTED_FIELD = re.compile(
    rf'(<input type="hidden" name="(?:{RUN_ID}|{ISSUED_AT}|signal_id)" value=")[^"]*"'
)


def without_minted_fields(html: str) -> str:
    """``html`` with the id and issue time each render of a plan or signal form mints left
    blank, so two renders of the same state compare equal."""
    return MINTED_FIELD.sub(r'\g<1>"', html)


def runs_recorded(client: TestClient) -> list[tuple[str, str, str]]:
    """Every run the drafts file records, oldest first: its id, evening and status, read
    through a connection of its own."""
    connection = sqlite3.connect(state_of(client).settings.database_path)
    try:
        rows = connection.execute(
            "SELECT thread_id, plan_date, status FROM runs ORDER BY rowid"
        ).fetchall()
    finally:
        connection.close()
    return [(str(run), str(evening), str(status)) for run, evening, status in rows]


# ------------------------------------------------- what the plan presses answer

# Every sentence and clause the two plan presses answer with, written out here and never
# read from the application, so a change to the words is a change these tests see.
HER_NEWER_PLAN = "A newer plan for today was made. This press did not replace it."
HER_FORM_NOT_WHOLE = "Blossom couldn't use that plan request. No plan was started."
HER_FORM_EXPIRED = "That page was opened a week or more ago. No new plan was started."
HER_FORM_FROM_AUGUST_18 = "That plan button was for Tuesday, August 18. No new plan was started."
HER_FORM_FROM_AUGUST_20 = "That plan button was for Thursday, August 20. No new plan was started."
HER_PLAN_ALREADY_MADE = "That request made a plan for today. No new plan was started."
HER_FOR_A_NEW_PLAN = "For a new plan, press Plan again."
HER_FOR_A_NEW_PLAN_TODAY = "For a new plan, press Plan today."
YOUR_WEEK_NOT_SHOWN_LINE = "Your week can't be shown right now."
FAMILY_FORM_NOT_WHOLE = "Blossom couldn't use that plan request. No plan was started."
FAMILY_FORM_EXPIRED = "That page was opened a week or more ago. No new plan was started."
FAMILY_NEWER_PLAN_AUGUST_19 = (
    "A newer plan for Wednesday, August 19 was made. This press did not replace it."
)
FAMILY_PLAN_ALREADY_MADE_TODAY = "That request made a plan for today. No new plan was started."
FAMILY_PLAN_ALREADY_MADE_AUGUST_20 = (
    "That request made a plan for Thursday, August 20. No new plan was started."
)
FAMILY_ASKED_FOR_AUGUST_19 = "This form was used for Wednesday, August 19."
SHOWN_BELOW_WAITING = "That plan is shown below, waiting for review."
SHOWN_BELOW_UNDER_TODAYS_REVIEWED_PLAN = "That plan is shown below, under Today's reviewed plan."
THAT_PLAN_SHOWN_BELOW = "That plan is shown below."
FAMILY_FOR_A_NEW_PLAN = "For a new plan, press Plan it."
FAMILY_DATE_NOT_READ = "The new date couldn't be read. No new plan was started."
NOTHING_FOR_AUGUST_20 = "No plan was started for Thursday, August 20."
HER_UPDATES_SAVED = "Her homework updates are saved."
FAMILY_REVIEW_SHOWS = "Family review shows what happened."
FAMILY_NOT_SHOWN_LINE = "Family review can't be shown right now."
ENDED_REASONS = {
    "timed_out": "Planning took too long, so Blossom stopped.",
    "service_failed": "Blossom couldn't get a plan from the planning service this time.",
    "date_problem": (
        "Blossom can't make today's plan. Some work has a due date that already passed, so "
        "no plan can finish it on time."
    ),
    "checks_failed": "Blossom couldn't finish a reliable plan this time.",
}
"""How a run that ended without a plan says why, by the reason it ended for."""


@dataclasses.dataclass(frozen=True)
class AnswerRow:
    """One answer a plan press gives on a page: its row, its status, how its line begins, the
    words its stand-in says, and whether it offers a plan form; or, for a press that lands on
    the page it planned for, the address it lands on."""

    row: str
    status: int
    fact: str = ""
    stand_in: str = ""
    form: bool = True
    lands: str = ""


HER_UNCONFIRMED = (
    "Blossom couldn't confirm that the new plan was saved. Your homework updates are saved."
)
FAMILY_UNCONFIRMED = (
    "Blossom couldn't confirm that the new plan was saved. Her homework updates are saved."
)
HER_INTERRUPTED = (
    "Blossom couldn't finish a reliable plan this time. Your homework updates are saved."
)
HER_PLAN_SHOWN = "/student/due-this-week?show_plan=1"
FAMILY_NEWER_PLAN_AUGUST_20 = (
    "A newer plan for Thursday, August 20 was made. This press did not replace it."
)
SHOWN_BELOW_UNDER_EARLIER_PLANS = "That plan is shown below, under Earlier plans."
BEING_MADE_AUGUST_19 = "The plan request for Wednesday, August 19 is still being finished."
FAMILY_NOT_A_DATE = "'someday' is not a date. Use the form YYYY-MM-DD."
FAMILY_EVENING_PASSED = (
    "The evening of 2026-08-18 has passed. Plans are for today or a later evening."
)
FAMILY_PAST_THE_CALENDAR = (
    "The evening of 9999-12-25 is past the edge of the calendar. "
    "Plans reach no later than 9999-12-24."
)
FAMILY_ALREADY_PLANNING = (
    "A plan for Thursday, August 20 is being made. Try again in about 41 seconds. Her "
    "homework updates are saved."
)
FAMILY_NOT_SAVED = (
    "Blossom made a plan but couldn't save it. Try again in a moment. Her homework updates "
    "are saved."
)
FAMILY_COULD_NOT_START = (
    "Blossom couldn't start a plan this time. Try again in a moment. Her homework updates are "
    "saved."
)
FAMILY_NOTHING_TO_SCHEDULE = "Nothing to schedule from the work in this planning window."
FAMILY_INTERRUPTED = (
    "Blossom couldn't finish a reliable plan this time. Her homework updates are saved."
)
HER_ROWS = (
    AnswerRow("her-not-whole", 422, HER_FORM_NOT_WHOLE, HER_FORM_NOT_WHOLE),
    AnswerRow("her-another-evening", 409, HER_FORM_FROM_AUGUST_18, HER_FORM_FROM_AUGUST_18),
    AnswerRow("her-expired", 409, HER_FORM_EXPIRED, HER_FORM_EXPIRED),
    AnswerRow("her-running", 202, BEING_MADE_AUGUST_19, BEING_MADE_AUGUST_19, form=False),
    AnswerRow("her-newer-plan", 409, HER_NEWER_PLAN, HER_NEWER_PLAN),
    AnswerRow("her-plan-made", 409, HER_PLAN_ALREADY_MADE, HER_PLAN_ALREADY_MADE),
    AnswerRow(
        "her-ended",
        409,
        "Planning took too long, so Blossom stopped. Your homework updates are saved.",
        "Planning took too long, so Blossom stopped. Your homework updates are saved.",
    ),
    AnswerRow("her-unconfirmed", 202, HER_UNCONFIRMED, HER_UNCONFIRMED, form=False),
    AnswerRow("her-before", 409, HER_INTERRUPTED, HER_INTERRUPTED),
    AnswerRow("her-made", 303, lands=HER_PLAN_SHOWN),
    AnswerRow("her-plan-latest", 303, lands=HER_PLAN_SHOWN),
)
"""Her plan button's answers and landings."""
FAMILY_ROWS = (
    AnswerRow("family-not-whole", 422, FAMILY_FORM_NOT_WHOLE, FAMILY_FORM_NOT_WHOLE),
    AnswerRow("family-expired", 409, FAMILY_FORM_EXPIRED, FAMILY_FORM_EXPIRED),
    AnswerRow(
        "family-another-evening",
        409,
        FAMILY_ASKED_FOR_AUGUST_19,
        f"{FAMILY_ASKED_FOR_AUGUST_19} That plan was made. {NOTHING_FOR_AUGUST_20}",
    ),
    AnswerRow(
        "family-unreadable-date",
        409,
        FAMILY_ASKED_FOR_AUGUST_19,
        f"{FAMILY_ASKED_FOR_AUGUST_19} That plan was made. {FAMILY_DATE_NOT_READ}",
    ),
    AnswerRow("family-running", 202, BEING_MADE_AUGUST_19, BEING_MADE_AUGUST_19, form=False),
    AnswerRow("family-newer-plan", 409, FAMILY_NEWER_PLAN_AUGUST_19, FAMILY_NEWER_PLAN_AUGUST_19),
    AnswerRow(
        "family-newer-plan-unread",
        409,
        FAMILY_NEWER_PLAN_AUGUST_19,
        FAMILY_NEWER_PLAN_AUGUST_19,
    ),
    AnswerRow(
        "family-plan-made",
        409,
        FAMILY_PLAN_ALREADY_MADE_TODAY,
        FAMILY_PLAN_ALREADY_MADE_TODAY,
    ),
    AnswerRow(
        "family-ended",
        409,
        f"{ENDED_REASONS['timed_out']} {HER_UPDATES_SAVED} {FAMILY_REVIEW_SHOWS}",
        f"{ENDED_REASONS['timed_out']} {HER_UPDATES_SAVED}",
    ),
    AnswerRow("family-unconfirmed", 202, FAMILY_UNCONFIRMED, FAMILY_UNCONFIRMED, form=False),
    AnswerRow("family-not-a-date", 422, FAMILY_NOT_A_DATE, FAMILY_NOT_A_DATE),
    AnswerRow("family-passed", 422, FAMILY_EVENING_PASSED, FAMILY_EVENING_PASSED),
    AnswerRow("family-beyond", 422, FAMILY_PAST_THE_CALENDAR, FAMILY_PAST_THE_CALENDAR),
    AnswerRow("family-already-planning", 409, FAMILY_ALREADY_PLANNING, FAMILY_ALREADY_PLANNING),
    AnswerRow("family-not-saved", 503, FAMILY_NOT_SAVED, FAMILY_NOT_SAVED),
    AnswerRow("family-could-not-start", 503, FAMILY_COULD_NOT_START, FAMILY_COULD_NOT_START),
    AnswerRow("family-refused", 409, FAMILY_NOTHING_TO_SCHEDULE, FAMILY_NOTHING_TO_SCHEDULE),
    AnswerRow(
        "family-interrupted",
        409,
        f"{FAMILY_INTERRUPTED} {FAMILY_REVIEW_SHOWS}",
        FAMILY_INTERRUPTED,
    ),
    AnswerRow("family-made", 303, lands="/parent"),
    AnswerRow("family-plan-latest", 303, lands="/parent"),
    AnswerRow("family-ended-first", 303, lands="/parent"),
)
"""The family Plan it's answers and landings."""


def her_line(page: str) -> str:
    """The words of the line her week answers a press with, links and all, or empty."""
    found = re.search(r'<p class="problem week-problem"[^>]*>(.*?)</p>', page, re.S)
    return "" if found is None else words(found.group(1))


def family_line(page: str) -> str:
    """The words of the line the family page answers a press with, links and all, or empty."""
    found = re.search(r'<p class="problem" role="alert" id="problem"[^>]*>(.*?)</p>', page, re.S)
    return "" if found is None else words(found.group(1))


OPENING = '<span class="opening" tabindex="-1" autofocus>'
"""How a plan answer's line begins: its first sentence, which takes the focus in place of the
line, so the opening is on the screen however long the rest is."""
FAMILY_LINE = '<p class="problem" role="alert" id="problem">'
HER_TOP_LINE = '<p class="problem week-problem" role="alert">'
STAND_IN_LINE = '<p class="problem" role="alert" id="problem-summary">'
"""The tags of a plan answer's line on the family page, her week and a page that reads no
store, each taking no focus of its own."""


def first_sentence(said: str) -> str:
    """The first sentence of words written out here, each of whose sentences ends at a
    period."""
    head, stop, _ = said.partition(". ")
    return f"{head}." if stop else said


def opening_focused(page: str, line: str) -> str:
    """The words the line whose tag is ``line`` opens with and gives the focus to, or empty
    when it gives none: nothing else on the page asks for the focus, and the rest of the line
    follows after a space. Which sentence that is, a test compares with the words it expects."""
    found = re.search(re.escape(line + OPENING) + r"(.*?)</span>(.*?)</p>", page, re.S)
    if found is None or page.count("autofocus") != 1:
        return ""
    rest = found.group(2)
    return words(found.group(1)) if not rest or rest.startswith(" ") else ""


def unwrapped(html: str) -> str:
    """``html`` with a plan answer's opening read as part of its line, the tags that give the
    focus to its first sentence left out, so the line compares as written."""
    return re.sub(re.escape(OPENING) + r"(.*?)</span>", r"\1", html, count=1, flags=re.S)


def family_line_focused(page: str) -> bool:
    """Whether the family page's line gives the focus to its first sentence."""
    return bool(opening_focused(page, FAMILY_LINE))


def plan_fold_open(page: str) -> bool | None:
    """Whether the family page's Help with a plan is open, or ``None`` when it isn't there."""
    found = re.search(
        r'<details class="steps panel-fold" id="help-with-a-plan"( open)?>\s*'
        r"<summary>Help with a plan</summary>",
        page,
    )
    return None if found is None else found.group(1) is not None


def earlier_plans_open(page: str) -> bool | None:
    """Whether the family page's Earlier plans is open, or ``None`` when it isn't there."""
    found = re.search(
        r'<details class="steps panel-fold"( open)?>\s*<summary>Earlier plans</summary>', page
    )
    return None if found is None else found.group(1) is not None


def earlier_plans_unfolded(page: str) -> list[bool]:
    """Whether each plan listed under the family page's Earlier plans has its own fold open,
    in the page's order."""
    folds = re.findall(r"<details( open)?>\s*<summary>The plan as it was", page)
    return [opened == " open" for opened in folds]


def given_the_focus(page: str) -> list[str]:
    """Each element the page asks a browser to give the focus to when it arrives, by its id,
    or by its class where it has no id."""
    named = []
    for tag in re.findall(r"<[a-z0-9]+\b[^>]*\sautofocus\b[^>]*>", page):
        found = re.search(r'\sid="([^"]*)"', tag) or re.search(r'\sclass="([^"]*)"', tag)
        named.append(tag if found is None else found.group(1))
    return named


def plan_date_shown(page: str) -> str | None:
    """The date the family page's plan form holds, or ``None`` when it shows no form."""
    found = re.search(r'<input type="date" name="plan_date" value="([^"]*)">', page)
    return None if found is None else found.group(1)


def report(client: TestClient, assignment_id: str, status: str, note: str = "", **more: str) -> str:
    """Send her update from the card as it stands on the week ``week`` names, the fixture
    week unless it names another, and return the address it goes back to."""
    week = more.pop("week", FIXTURE_WEEK)
    page = client.get(
        HER_PAGE, params={"week": week, "change": assignment_id}, headers=PAGE_HEADERS
    ).text
    head = hidden(card_for(page, assignment_id), "expected_report_id")
    answer = client.post(
        f"/student/actions/assignments/{assignment_id}/report",
        data={"status": status, "note": note, "expected_report_id": head, "week": week, **more},
    )
    assert answer.status_code == 303, (answer.status_code, answer.text[:400])
    return answer.headers["location"]


def school_said(status: str, channel: SourceChannel, day: date) -> StatusReport:
    """One report of the school's, dated by the day it was pasted."""
    return StatusReport(
        status=status,
        channel=channel,
        reported_on=day,
        dated_by=PASTE_DAY,
        observed_at=datetime(2026, 8, 19, 22, 30, tzinfo=UTC),
    )


# ------------------------------------------------------------- her week's cards, press by press

NOW = datetime(2026, 8, 19, 20, 0, tzinfo=UTC)
"""The pinned day's evening, when the updates and choices these tests keep are made."""
READING_LOG_ID = "assignment-reading-log"
"""The fixture's reading log, given out this week and due later: a row under the cards."""
QUIZ_ID = "assignment-vocabulary-quiz"
SYLLABUS_ID = "assignment-signed-syllabus"
ESCAPED = "set/2 it's #1? é"
"""An assignment id that holds a slash, an apostrophe, a hash, a question mark, and a letter a
browser escapes, so every address and place on a page has to escape it too."""
LATER_WEEK = "2026-08-24"
"""The Monday of the week after the fixture week."""
DETAILS = f"/student/assignments/{ESSAY_ID}"
REPORT = f"/student/actions/assignments/{ESSAY_ID}/report"
UNDO = f"/student/actions/assignments/{ESSAY_ID}/undo-report"
"""The essay's details, and the routes her update on it and its Undo go through."""
NONE_APPLIES = '<p class="source">No instruction from the school applies now.</p>'
KEY = "not-a-key-and-never-sent"
"""A key that lets the plan button show for scripted graphs; nothing is ever sent with it."""
UNDONE_TO_NOTHING = "Last update undone. No update is recorded."
UNDONE_TO_NOT_YET = "Last update undone. This is marked Not yet."
UNDONE_STILL_DONE = "Last update undone. This is still Done."
UNDONE_DONE_AGAIN = "Last update undone. This is Done again."
"""What Undo last update says where it lands, by what it restored: no update, a Not yet, the
Done a note edit was made on, or a Done that a Not yet was saved over."""
NOTHING_TO_PLAN = "<strong>Nothing to plan right now.</strong>"
"""How Today begins on her week when nothing in today's planning window is left to plan."""
ARRIVAL_CUE = (
    "outline: 3px solid transparent; outline-offset: 4px; "
    "background-color: var(--arrival-tint); "
    "box-shadow: 0 0 0 0.375rem var(--arrival-tint), -0.25rem 0 0 0.375rem var(--blue-action);"
)
"""The declarations of a rule that marks a place a press or a link lands on, spaces folded: a
soft tint around the place, a bar of the action blue at its left, and an outline that only
forced colors draws. How it looks is measured in a browser."""
PROBLEM_CUE = (
    "outline: 3px solid transparent; outline-offset: 4px; "
    "box-shadow: inset 0.25rem 0 0 var(--rose-ink);"
)
"""The same for a problem line a press lands on, which keeps its own tint and widens its edge."""


@contextmanager
def reading(
    reader: str, tmp_path: pathlib.Path, *, graphs: Callable[..., PlanGraphs] | None = None
) -> Iterator[TestClient]:
    """The pinned day as one reader has it: her device or a parent's, signed in, or the
    household with the sign-in off. ``graphs`` gives the household a key and scripted
    graphs, so the plan button is offered and answers without a model."""
    if reader == "sign-in off":
        settings = fixture_settings(
            BLOSSOM_TODAY=PLAN_DATE.isoformat(), **({"ANTHROPIC_API_KEY": KEY} if graphs else {})
        )
    else:
        settings = signed_in_household(tmp_path)
        if graphs:
            settings = dataclasses.replace(settings, anthropic_api_key=KEY)
    app = create_app(settings)
    if graphs:
        app.dependency_overrides[plan_graphs] = graphs
    with TestClient(app, follow_redirects=False, headers=SAME_ORIGIN) as client:
        if reader != "sign-in off":
            signed_in(client, HERS if reader == "her" else THEIRS)
        yield client


def reported(store: ProjectStateStore, status: str, assignment_id: str = ESSAY_ID) -> None:
    """Her update, saved over whatever stands, as a card showing the latest saves it."""
    events = store.student_reports(assignment_id)
    store.report_status(
        assignment_id,
        status,  # type: ignore[arg-type]
        None,
        expected_head=events[-1].report_id if events else None,
        now=NOW,
        today=PLAN_DATE,
    )


def due(name: str, title: str, on: date, *, assigned: date | None = None) -> Assignment:
    """Homework in Geometry due on ``on``, given out on ``assigned`` when it says."""
    return Assignment(
        assignment_id=name,
        course="Geometry",
        title=title,
        due_date=on,
        dependencies=[],
        reported_submission_status="not_started",
        assigned_on=assigned,
        kind=AssignmentKind.HOMEWORK,
    )


def page_of(client: TestClient, **params: str) -> str:
    """Her week, as the address with these values shows it."""
    return client.get(HER_PAGE, params=params, headers=PAGE_HEADERS).text


def week_card(client: TestClient, assignment_id: str = ESSAY_ID, **params: str) -> str:
    """One card of her week with its update form open, as Change opens it."""
    return card_for(page_of(client, change=assignment_id, **params), assignment_id)


def save(
    client: TestClient,
    card: str,
    status: str | None,
    note: str = "",
    assignment_id: str = ESSAY_ID,
    **over: str,
) -> Answer:
    """Her update sent from a card as the card shows it, with fields in ``over`` written over
    the ones the form carries."""
    action = f"/student/actions/assignments/{assignment_id}/report"
    fields = form_fields(card, action)
    chosen = {} if status is None else {"status": status}
    return client.post(
        action, data={**fields, **chosen, "note": note, **over}, headers=PAGE_HEADERS
    )


def after(client: TestClient, answer: Answer) -> Answer:
    """The page a redirect sends her to."""
    assert answer.status_code == 303, answer.text[:300]
    return client.get(answer.headers["location"], headers=PAGE_HEADERS)


def landing_in(address: str) -> str:
    """The landing a redirect to her week names, which is new for every redirect."""
    named = parse_qs(urlsplit(address).query, keep_blank_values=True).get("landing", [])
    assert len(named) == 1, address
    return named[0]


def refuse_writes(client: TestClient) -> None:
    """Make the file refuse every new update of hers, as a failed write does."""
    store = store_of(client)
    store._connection.execute(
        "CREATE TRIGGER refuse_reports BEFORE INSERT ON student_reports "
        "BEGIN SELECT RAISE(ABORT, 'refused'); END"
    )
    store._connection.commit()


# Her presses on the essay's card, each answered on her week: a refusal, a save, or an Undo.


def conflict(client: TestClient) -> Answer:
    card = week_card(client)
    reported(store_of(client), "not_yet")
    return save(client, card, "done", "Mine.")


def stale_undo(client: TestClient) -> Answer:
    reported(store_of(client), "done")
    card = card_for(page_of(client), ESSAY_ID)
    reported(store_of(client), "not_yet")
    return client.post(UNDO, data=form_fields(card, UNDO), headers=PAGE_HEADERS)


def already_undone(client: TestClient) -> Answer:
    reported(store_of(client), "done")
    card = card_for(page_of(client), ESSAY_ID)
    assert client.post(UNDO, data=form_fields(card, UNDO)).status_code == 303
    return client.post(UNDO, data=form_fields(card, UNDO), headers=PAGE_HEADERS)


def malformed(client: TestClient) -> Answer:
    fields = form_fields(week_card(client), REPORT)
    return client.post(
        REPORT, data={**fields, "status": "done", "note": ["one", "two"]}, headers=PAGE_HEADERS
    )


def bad_return(client: TestClient) -> Answer:
    return save(client, week_card(client), "done", week="not a day")


def not_this_cards(client: TestClient) -> Answer:
    return save(client, week_card(client), "done", expected_report_id="x" * 201)


def failed_write(client: TestClient) -> Answer:
    card = week_card(client)
    refuse_writes(client)
    return save(client, card, "not_yet", "kept")


def failed_undo(client: TestClient) -> Answer:
    reported(store_of(client), "done")
    card = card_for(page_of(client), ESSAY_ID)
    refuse_writes(client)
    return client.post(UNDO, data=form_fields(card, UNDO), headers=PAGE_HEADERS)


def no_choice(client: TestClient) -> Answer:
    return save(client, week_card(client), None, "kept")


def note_too_long(client: TestClient) -> Answer:
    return save(client, week_card(client), "done", "x" * 501)


def saved(client: TestClient) -> Answer:
    return save(client, week_card(client), "done")


def saved_again(client: TestClient) -> Answer:
    card = week_card(client)
    assert save(client, card, "done").status_code == 303
    return save(client, card, "done")


def undone(client: TestClient) -> Answer:
    reported(store_of(client), "done")
    card = card_for(page_of(client), ESSAY_ID)
    return client.post(UNDO, data=form_fields(card, UNDO), headers=PAGE_HEADERS)


# ------------------------------------------------------------- her reports, in a store alone

SAID_AT = datetime(2026, 9, 16, 23, 30, tzinfo=UTC)
SAID_ON = date(2026, 9, 16)
"""Half past four in the afternoon in the fixtures' zone, on the day the report is made."""
PRACTICE = "assignment-practice"
PRACTICE_LOG = "assignment-log"


def a_row(assignment_id: str, title: str) -> Assignment:
    return Assignment(
        assignment_id=assignment_id,
        course="Math",
        title=title,
        due_date=date(2026, 9, 18),
        dependencies=[],
        reported_submission_status="not_started",
        kind=AssignmentKind.HOMEWORK,
    )


def practice_store(path: pathlib.Path) -> ProjectStateStore:
    """A store of two assignments, the weekly practice and the reading log, and nothing
    said. It opens and writes the file it is given, so it is for a run the state guard
    stands behind."""
    require_protection("practice_store")
    store = ProjectStateStore.open(path, fixture_clock())
    store.put_on_record(
        [a_row(PRACTICE, "Weekly practice"), a_row(PRACTICE_LOG, "Reading log")], {}
    )
    return store


def school_missing(day: date) -> StatusReport:
    """The school's email saying missing, as of ``day``."""
    return StatusReport(
        status="missing",
        channel=SourceChannel.EMAIL,
        reported_on=day,
        dated_by="the day it was pasted",
        observed_at=SAID_AT,
    )


def status_of(store: ProjectStateStore, assignment_id: str) -> AssignmentStatus:
    return statuses_for(store, [assignment_id])[assignment_id]


# ------------------------------------------------------------- a composition with every shape

SYLLABUS = Assignment(
    assignment_id="assignment-signed-syllabus",
    course="Geometry",
    title="Syllabus, signed",
    due_date=None,
    dependencies=[],
    reported_submission_status="not_started",
)
NAMESAKE_ESSAY = Assignment(
    assignment_id="assignment-canal-essay-english",
    course="English",
    title="Canal Era comparison essay",
    due_date=date(2026, 8, 21),
    dependencies=[],
    reported_submission_status="not_started",
)


def plan_block(
    assignment_id: str, start: str, end: str, why: str = "while it is fresh"
) -> PlanBlock:
    return PlanBlock(
        assignment_id=assignment_id,
        starts_at=time.fromisoformat(start),
        ends_at=time.fromisoformat(end),
        rationale=why,
    )


def two_sittings() -> DailyPlan:
    """The essay in two sittings, its namesake in one, the problem set put off, and the
    undated syllabus put off too."""
    return DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[
            plan_block(ESSAY.assignment_id, "18:00", "18:30", "the second half\nafter a break"),
            plan_block(ESSAY.assignment_id, "16:30", "17:00", "the outline first"),
            plan_block(NAMESAKE_ESSAY.assignment_id, "17:15", "17:45"),
        ],
        deferred=[
            Deferral(assignment_id=PROBLEM_SET.assignment_id, reason="not due until Monday"),
            Deferral(assignment_id=SYLLABUS.assignment_id, reason="ask what the date is"),
        ],
    )


SITTINGS_WINDOW = [ESSAY, NAMESAKE_ESSAY, PROBLEM_SET, SYLLABUS]


def contested() -> list[Noticing]:
    """The portal gives the problem set another date than the record's."""
    return [
        Noticing(
            assignment_id=PROBLEM_SET.assignment_id,
            expected=PROBLEM_SET.due_date,
            observed=("LMS says 2026-08-26",),
            spoken=("the school portal says August 26",),
            observed_dates=(date(2026, 8, 26),),
            verdict=Verdict.CONTRADICTED,
        )
    ]


def dissent() -> CriticVerdict:
    """One criterion judged and failed, the rest not considered."""
    return CriticVerdict(
        findings=[finding(Judgment.FAILS, Criterion.ORDER, "the hard one\tcomes  late")]
    )


def composed_plan(plan: DailyPlan | None = None, **over: object) -> Composition:
    plan = plan or two_sittings()
    given: dict[str, object] = {
        "draft_id": "draft:plan:2026-08-19:abc12345",
        "plan": plan,
        "assignments": SITTINGS_WINDOW,
        "verification": check_plan(
            plan, due_in_window=SITTINGS_WINDOW, zone=ZONE, requested_evening=PLAN_DATE
        ),
        "verdict": dissent(),
        "settled": False,
        "noticings": contested(),
        "confidence": {ESSAY.assignment_id: SourceConfidence.SOURCES_DISAGREE},
        "too_much": True,
        "budget_minutes": 45,
    }
    given.update(over)
    return compose(**given)  # type: ignore[arg-type]


# ------------------------------------------------------------- a plan to follow through the pages

NAMESAKE_COURSE = "English"


def walkthrough_plan(namesake_id: str) -> DailyPlan:
    """The fixture week's plan with the essay in two sittings and its namesake, another
    course's assignment of the same title, put off: two rows for one id, a row for a
    neighbor with the same words, and work put off beside them."""
    whole = fixture_week_plan()
    return whole.model_copy(
        update={
            "blocks": [
                PlanBlock(
                    assignment_id=ESSAY_ID,
                    starts_at=time(16, 30),
                    ends_at=time(17, 0),
                    rationale="the outline first, while she is fresh",
                ),
                PlanBlock(
                    assignment_id="assignment-science-fair-proposal",
                    starts_at=time(17, 0),
                    ends_at=time(17, 30),
                    rationale="nobody has confirmed this date, so it gets done tonight",
                ),
                PlanBlock(
                    assignment_id=ESSAY_ID,
                    starts_at=time(18, 0),
                    ends_at=time(18, 30),
                    rationale="the first two paragraphs after a break",
                ),
            ],
            "deferred": [
                *whole.deferred,
                Deferral(assignment_id=namesake_id, reason="the other essay comes first"),
            ],
        }
    )


def walkthrough(client: TestClient) -> str:
    """Put the namesake on record, script the walkthrough plan for the next run, and return
    the namesake's id. Nothing is planned yet, and the shared fixtures are left as they are."""
    entered = client.post(
        "/parent/inbox/keep",
        data={"course": NAMESAKE_COURSE, "title": ESSAY_TITLE, "due_date": "2026-08-21"},
    )
    assert entered.status_code == 303, entered.text[:300]
    namesake = next(
        item.assignment_id
        for item in state_of(client).project_state.all_assignments()
        if item.title == ESSAY_TITLE and item.course == NAMESAKE_COURSE
    )
    client.app.dependency_overrides[plan_graphs] = scripted_graphs(  # type: ignore[attr-defined]
        lambda: [walkthrough_plan(namesake)], lambda: [accepting()]
    )
    return namesake


def planned(client: TestClient) -> DraftRecord:
    """Make today's plan from her page and return its record."""
    made = client.post("/student/actions/plan", data=plan_form(client))
    assert made.status_code == 303, made.text[:300]
    record = state_of(client).drafts.latest_for(PLAN_DATE)
    assert record is not None
    return record


def background_work_ended(client: TestClient, seconds: float = 10.0) -> None:
    """Return once the work the requests went on without has ended, within ``seconds``.

    A run keeps its time on a worker thread after its answer. A test that holds the file or
    the store next would meet that write: held up at its commit it keeps the store for its
    whole wait, and a read the press makes before its own write is refused as busy."""
    state = state_of(client)
    ends = monotonic() + seconds
    while state.detached and monotonic() < ends:
        sleep(0.01)
    assert not state.detached


def to_details(assignment_id: str) -> str:
    """The address a row of today's plan links to for one assignment."""
    return details_href(assignment_id, return_to="today")


def plan_on(page: str, record: DraftRecord) -> str:
    """One plan's container on a page, whole: from its anchor to the end of its own element,
    whichever reading it holds, and nothing the page shows after it."""
    start = page.index(f'id="{anchor_for(record.draft_id)}"')
    depth = 1
    for tag in re.finditer(r"<div\b|</div>", page[start:]):
        depth += 1 if tag.group() == "<div" else -1
        if depth == 0:
            return page[start : start + tag.end()]
    msg = f"the container of {record.draft_id} never ends"
    raise AssertionError(msg)


NOTE_AT = datetime(2026, 9, 14, 21, 0, tzinfo=UTC)
NOTE_DAY = date(2026, 9, 14)


def homework_from_a_note(
    store: ProjectStateStore,
    *,
    by: str = STUDENT,
    channel: SourceChannel = SourceChannel.STUDENT_REPORT,
    course: str = "Geometry",
    title: str = "Questions 4-8",
    due_date: date | None = None,
    note: str | None = None,
    choice: str = "new",
) -> str:
    """A homework note promoted to new homework under this course and title, with her due
    date and note when given, as a student or a parent does it; the new assignment's id.
    ``separate`` keeps it apart from homework of the same class and title on record."""
    name = new_capture_id()
    made = store.create_capture(
        name,
        "Geometry questions 4-8, heard from a classmate",
        None,
        None,
        authored_by=STUDENT,
        channel=SourceChannel.STUDENT_REPORT,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(made, CaptureCreated)
    given = CaptureDetails(
        course=course, title=title, kind="HOMEWORK", due_date=due_date, note=note
    )
    done = store.promote_capture(
        name,
        given,
        expected_revision=1,
        basis=candidate_basis(candidate_readings(store, given)),
        candidates=reader(store),
        choice=choice,  # type: ignore[arg-type]
        authored_by=by,  # type: ignore[arg-type]
        channel=channel,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(done, CapturePromoted)
    return done.assignment_id


def waiting_note(
    store: ProjectStateStore,
    *,
    course: str,
    title: str,
    text: str,
    due_date: date | None = None,
) -> str:
    """A homework note of hers that waits, given this class, title, and day; the note's
    id."""
    name = new_capture_id()
    made = store.create_capture(
        name,
        text,
        None,
        None,
        authored_by=STUDENT,
        channel=SourceChannel.STUDENT_REPORT,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(made, CaptureCreated)
    given = CaptureDetails(course=course, title=title, kind="HOMEWORK", due_date=due_date)
    clarified = store.clarify_capture(
        name,
        given,
        expected_revision=1,
        authored_by=STUDENT,
        channel=SourceChannel.STUDENT_REPORT,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(clarified, CaptureChanged)
    return name


NOTE_DETAILS = CaptureDetails(course="Geometry", title="Questions 4-8", kind="HOMEWORK")
"""A class and a title for a note that is to become homework of its own."""


def promote_note(store: ProjectStateStore, name: str, revision: int = 1) -> str:
    """Add a waiting note to homework as new homework, as she does it; the new assignment's
    id."""
    done = store.promote_capture(
        name,
        NOTE_DETAILS,
        expected_revision=revision,
        basis=candidate_basis(candidate_readings(store, NOTE_DETAILS)),
        candidates=reader(store),
        choice="new",
        authored_by=STUDENT,
        channel=SourceChannel.STUDENT_REPORT,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(done, CapturePromoted), done
    return done.assignment_id


def link_note(store: ProjectStateStore, name: str, revision: int = 1) -> Assignment:
    """Join a waiting note to homework the school lists, put on record for it; that
    homework."""
    target = Assignment(
        assignment_id=identity("Humanities", "Summer reading log", "2026-09-25"),
        course="Humanities",
        title="Summer reading log",
        due_date=date(2026, 9, 25),
        dependencies=[],
        reported_submission_status="not_started",
        origins={"record": SourceChannel.LMS},
    )
    store.put_on_record([target], {})
    done = store.link_capture(
        name,
        target=target.assignment_id,
        expected_revision=revision,
        basis=candidate_basis(readings_for(store, [target])),
        shown=row_reader(store),
        authored_by=STUDENT,
        channel=SourceChannel.STUDENT_REPORT,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(done, CapturePromoted), done
    return target


def unlink_note(store: ProjectStateStore, name: str, revision: int = 1) -> None:
    """Join a waiting note to homework, then take it off again, so it waits once more."""
    target = link_note(store, name, revision)
    done = store.unlink_capture(
        name,
        expected_revision=revision + 1,
        leaving=target.assignment_id,
        authored_by=STUDENT,
        channel=SourceChannel.STUDENT_REPORT,
        now=NOTE_AT,
        today=NOTE_DAY,
    )
    assert isinstance(done, CaptureUnlinked), done


# ------------------------------------------------------------- a record that fails to read


def quiet_client(settings: Settings) -> TestClient:
    """The application on these settings as its pages reach it, with a failure no page
    catches answered as a server answers it, a bare 500, rather than raised into the test."""
    return TestClient(
        create_app(settings),
        follow_redirects=False,
        headers=SAME_ORIGIN,
        raise_server_exceptions=False,
    )


def refusing(
    kind: type[Exception] = sqlite3.OperationalError, marks: list[str] | None = None
) -> Callable[..., None]:
    """A store call that fails the way a file the store can't read fails, ``kind`` raised with
    the message a busy file gives; the moment it fails is marked in ``marks`` when given."""

    def refused(*_: object, **__: object) -> None:
        if marks is not None:
            marks.append("FAILED HERE")
        msg = "database is locked"
        raise kind(msg)

    return refused


def refusing_coded(name: str) -> Callable[..., None]:
    """A store call that fails as SQLite fails one: an ``OperationalError`` whose result code,
    the one ``name`` names (``"SQLITE_BUSY"``, ``"SQLITE_IOERR"``), and that name are set on
    the instance as the module sets them, with the message a busy file gives whatever the
    code, so the codes can't be told apart by their words."""
    code = getattr(sqlite3, name)

    def refused(*_: object, **__: object) -> None:
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = code
        error.sqlite_errorname = name
        raise error

    return refused


def sqlite_failure(kind: type[sqlite3.Error], words: str, name: str | None = None) -> sqlite3.Error:
    """A failure as SQLite makes one: ``kind`` with these words and, when ``name`` names a result
    code (``"SQLITE_LOCKED"``), that code and name set on it as the module sets them. With no
    name it carries no code, as an error made in Python carries none."""
    error = kind(words)
    if name is not None:
        error.sqlite_errorcode = getattr(sqlite3, name)
        error.sqlite_errorname = name
    return error


def refused_in_the_grade_write(
    record: ProjectStateStore, error: BaseException, *, ends_the_transaction: bool = False
) -> Callable[[], tuple[str, str | None, list[str]]]:
    """A stand-in for the read of her name record that raises ``error`` in SQLite's place, only
    inside a grade write, so the grade store itself wraps it for its caller. With
    ``ends_the_transaction`` it first really rolls the writer's transaction back, as SQLite does
    when it ends one, so the store finds the transaction lost."""
    real = record._her_name_record

    def read() -> tuple[str, str | None, list[str]]:
        if not record._grade_depth:
            return real()
        if ends_the_transaction:
            record._connection.rollback()
        raise error

    return read


def unreadable_claim(
    store: ProjectStateStore, assignment_id: str, value: str = "2026-10-06"
) -> None:
    """One more date claim about the assignment, the school portal's ``value``, which then
    cannot be read."""
    store.record_claims(assignment_id, [record(SourceChannel.LMS, value)])
    with store._lock, store._connection:
        store._connection.execute(
            "UPDATE date_claims SET active = 7 WHERE rowid = "
            "(SELECT MAX(rowid) FROM date_claims WHERE assignment_id = ?)",
            (assignment_id,),
        )


WEEK_PAGE_STATEMENTS: Final = 15
"""The most statements her week page runs on the record's connection: the begin and the
commit of its one hold, the eight reads of a reading, her homework notes in one, and the
gradebook's four with no report on record."""
FAMILY_PAGE_STATEMENTS: Final = 11
"""The most statements the family page runs on the record's connection: the begin and the
commit of its one hold, the eight reads of a reading, and her homework notes in one."""
TO_TURN_IN_PAGE_STATEMENTS: Final = 10
"""The most statements the To turn in page runs on the record's connection: the begin, the
eight reads of a reading, and the commit."""


def connections_of(state: ApplicationState) -> list[sqlite3.Connection]:
    """The four connections a page reads the household's file through: the record, the
    drafts, her signals, and her requests for help."""
    return [
        state.project_state._connection,
        state.drafts._connection,
        state.workload_signals._connection,
        state.help_requests._connection,
    ]


class Statements:
    """Every statement the four connections run, in the order they run, with the moment a
    store call was made to fail marked among them."""

    def __init__(self, state: ApplicationState) -> None:
        self.seen: list[str] = []
        self.connections = connections_of(state)

    def __enter__(self) -> list[str]:
        for connection in self.connections:
            connection.set_trace_callback(self.seen.append)
        return self.seen

    def __exit__(self, *_: object) -> None:
        for connection in self.connections:
            connection.set_trace_callback(None)


def after_the_failure(seen: list[str]) -> list[str]:
    """What ran after the marked failure, leaving out the rollback that ends the failed
    read itself."""
    at = seen.index("FAILED HERE")
    return [line for line in seen[at + 1 :] if line.strip().upper() != "ROLLBACK"]


def every_row(path: pathlib.Path) -> list[str]:
    """Every table of the household's file and every row in it, as the statements that would
    make them again, read through a connection of its own, so a press can be shown to have
    written nothing."""
    connection = sqlite3.connect(path)
    try:
        return list(connection.iterdump())
    finally:
        connection.close()


def closed_world(
    paths: Iterable[pathlib.Path], *, leaving_out: Collection[str]
) -> dict[str, object]:
    """Every table, index and trigger in the files at ``paths`` but those of the tables named
    in ``leaving_out``: each one's schema, and each table's rows as stored, in a fixed order.
    Read through read-only connections of its own, so a table added later is in it unnamed."""
    world: dict[str, object] = {}
    for path in paths:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            objects = connection.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            ).fetchall()
            connection.text_factory = bytes
            for kind, name, table, sql in objects:
                if table in leaving_out:
                    continue
                world[f"{path.name} {kind} {name}"] = sql
                if kind == "table":
                    rows = connection.execute(f'SELECT * FROM "{name}"').fetchall()  # noqa: S608
                    world[f"{path.name} rows of {name}"] = sorted(repr(row) for row in rows)
        finally:
            connection.close()
    return world


def grade_answers(
    review: GradeReview, identity: IdentityAnswer | None = None, *, month: int | None = 8
) -> GradeAnswers:
    """An answer to every question ``review`` asks: the match shown, "These are her grades" for
    a missing line, or else "Yes, this is her name"; the offered year and term; ``month`` as the
    year's first month, left unconfirmed when None; and the offered name for a new class."""
    if identity is None:
        identity = {
            IdentityStatus.MATCHES: IdentityAnswer.SHOWN,
            IdentityStatus.MISSING: IdentityAnswer.CONFIRMED,
        }.get(review.identity.status, IdentityAnswer.HERS)
    question = review.class_question
    first_month = None
    if review.first_month is not None and month is not None:
        first_month = (review.first_month, month)
    return GradeAnswers(
        identity=identity,
        identity_form=review.identity.form,
        setup=review.setup,
        first_month=first_month,
        new_class=None if question.matched is not None else question.offered_name,
    )


def save_grade(
    store: ProjectStateStore,
    draft: GradeReportDraft,
    *,
    key: bytes,
    review: GradeReview | None = None,
    answers: GradeAnswers | None = None,
    selection: Collection[str] | None = None,
    complete: bool = False,
) -> SaveOutcome:
    """A parent's save of ``draft`` from the page ``review`` made, a fresh review when none is
    given, with ``answers`` or an answer to every question, and every ready value selected
    unless ``selection`` says otherwise; its reading incomplete unless ``complete``."""
    review = review or store.review_grade_report(draft, capture_key(draft), key=key)
    return store.save_grade_report(
        draft,
        capture_key(draft),
        key=key,
        page=ReviewPage(review.acceptance_id, review.revision, review.source_key),
        answers=answers or grade_answers(review),
        selection=frozenset(review.ready if selection is None else selection),
        role="parent",
        complete=complete,
    )


def capture_class(store: ProjectStateStore, draft: GradeReportDraft) -> str:
    """The class the reports of ``draft``'s capture are in."""
    (class_id,) = store._connection.execute(
        "SELECT DISTINCT class_id FROM grade_reports WHERE source_key = ?", (capture_key(draft),)
    ).fetchone()
    return str(class_id)


def current_preview(store: ProjectStateStore, draft: GradeReportDraft) -> CurrentPreview:
    """The class-details preview of "Use saved values from this report as current" for the
    capture ``draft`` was read from."""
    preview = store.preview_current(
        capture_class(store, draft), draft.header.term_label, capture_key(draft)
    )
    assert isinstance(preview, CurrentPreview), preview
    return preview


def confirm_current(
    store: ProjectStateStore,
    draft: GradeReportDraft,
    preview: CurrentPreview | None = None,
    *,
    digest: str | None = None,
) -> ActionOutcome:
    """A parent's confirmation of ``preview``, a fresh one when none is given, for the capture
    ``draft`` was read from, posting ``digest`` instead of the preview's when given."""
    preview = preview or current_preview(store, draft)
    return store.use_capture_as_current(
        capture_class(store, draft),
        draft.header.term_label,
        page=CurrentPage(preview.action_id, preview.source, digest or preview.digest),
        role="parent",
    )


def correction_page(
    store: ProjectStateStore,
    class_id: str,
    kind: str,
    target: str,
    *,
    term: str = "T1",
    report_id: str | None = None,
) -> CorrectionPage:
    """A page for a value of ``target`` in her class and term: a fresh correction ID, the
    revision, and the report its current value comes from, or ``report_id`` when given."""
    current = store.current_values(class_id, term)
    value = {
        "term": current.term,
        "category": current.categories.get(target),
        "result": current.results.get(target),
    }[kind]
    (revision,) = store._connection.execute(
        "SELECT revision FROM grade_scope_revisions WHERE class_id = ? AND term_label = ?",
        (class_id, term),
    ).fetchone()
    source = report_id if report_id is not None or value is None else value.report_id
    return CorrectionPage(new_correction_id(), int(revision), str(source), kind, target)


def without_columns(text: str, category: str, *columns: str) -> str:
    """The report ``text`` with ``columns``, by their headers, left out of ``category``'s result
    table, so each of its rows has those cells not captured."""
    lines: list[str] = []
    inside, at = False, list[int]()
    for line in text.split("\n"):
        if f"**{category}**" in line:
            inside = True
        elif "Weight =" in line:
            inside = False
        cells = line.split("|")
        if inside and len(cells) == 13:
            if not at:
                names = [cell.strip() for cell in cells]
                at = sorted((names.index(f"**{column}**") for column in columns), reverse=True)
            for one in at:
                del cells[one]
            line = "|".join(cells)
        lines.append(line)
    return "\n".join(lines)


def without_the_due_column(text: str, category: str) -> str:
    """The report ``text`` with the Due column of ``category``'s result table left out, so each
    of its rows has a due date that wasn't captured."""
    return without_columns(text, category, "Due")


class HeldByAnother:
    """The household's file held by another program: a second connection that has begun an
    exclusive transaction, so every connection of the application waits for it and then
    fails. With ``reading`` it holds a read open instead, which lets reads through and
    refuses a commit."""

    def __init__(self, path: pathlib.Path, *, reading: bool = False) -> None:
        self.path = path
        self.connection = sqlite3.connect(path, isolation_level=None)
        self.reading = reading
        self.released = False

    def __enter__(self) -> None:
        if self.reading:
            self.connection.execute("BEGIN")
            self.connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        else:
            self.connection.execute("BEGIN EXCLUSIVE")

    def release(self) -> None:
        """Let the file go, once: leaving does the same, and nothing more after this."""
        if self.released:
            return
        self.released = True
        self.connection.execute("ROLLBACK")
        self.connection.close()

    def __exit__(self, *_: object) -> None:
        self.release()


HANG_LIMIT_SECONDS = 60.0
"""How long a held-file test waits for a press, or for the wait beside it, before calling it
hung: a hang detector, far above any run measured, slowed or not. It times nothing."""


class LockHeldByAnother:
    """A store's own lock held by another caller in this process, on a daemon thread of its
    own, so each call of the store waits out its whole wait and is refused as busy. Entering
    it returns once the lock is taken. It is let go on leaving, or after
    ``HANG_LIMIT_SECONDS`` should leaving never come."""

    def __init__(self, store: Any) -> None:  # noqa: ANN401
        self.lock = store._lock
        self.taken = threading.Event()
        self.leaving = threading.Event()
        self.thread = threading.Thread(target=self.hold, daemon=True)

    def hold(self) -> None:
        if not self.lock.acquire(timeout=HANG_LIMIT_SECONDS):
            return
        try:
            self.taken.set()
            self.leaving.wait(HANG_LIMIT_SECONDS)
        finally:
            self.lock.release()

    def __enter__(self) -> None:
        self.thread.start()
        assert self.taken.wait(HANG_LIMIT_SECONDS), "the store's lock was never free"

    def __exit__(self, *_: object) -> None:
        self.leaving.set()
        self.thread.join(HANG_LIMIT_SECONDS)


class WaitBeside:
    """Another connection running ``statement`` on ``held``'s file under a busy timeout of
    ``seconds``, on a daemon thread beside a press, so a delay to the process while both wait
    reaches both: ``took`` is how long it lasted, ``refused`` whether its error's primary code
    was ``SQLITE_BUSY``. Entering it returns once the thread is about to run its statement, so
    a press made next starts with it; right after a connect that failed, which leaves
    ``refused`` false; or after ``HANG_LIMIT_SECONDS``, if the thread never gets that far.
    Leaving it waits at most ``HANG_LIMIT_SECONDS`` for the thread. A wait still running then is
    interrupted and the file let go, which ends a statement running or a busy wait, and is
    given at most 5 seconds more: if it ends, the test fails as hung, before either is read;
    if it still runs, ``watch`` ends the run, naming the test."""

    def __init__(
        self, held: HeldByAnother, seconds: float, statement: str, watch: "HangWatch"
    ) -> None:
        self.held, self.path, self.watch = held, held.path, watch
        self.seconds, self.statement = seconds, statement
        self.took = 0.0
        self.refused = False
        self.connection: sqlite3.Connection | None = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.wait, daemon=True)

    def wait(self) -> None:
        try:
            connection = sqlite3.connect(self.path, timeout=self.seconds, isolation_level=None)
            self.connection = connection
        finally:
            self.ready.set()
        started = monotonic()
        try:
            connection.execute(self.statement).fetchall()
        except sqlite3.OperationalError as error:
            self.refused = (error.sqlite_errorcode & 0xFF) == sqlite3.SQLITE_BUSY
        finally:
            self.took = monotonic() - started
            connection.close()

    def __enter__(self) -> "WaitBeside":
        self.thread.start()
        self.ready.wait(HANG_LIMIT_SECONDS)
        return self

    def __exit__(self, kind: type[BaseException] | None, *_: object) -> None:
        self.thread.join(HANG_LIMIT_SECONDS)
        if not self.thread.is_alive():
            return
        hung = f"the wait beside the press still ran after {HANG_LIMIT_SECONDS:g} s: hung"
        try:
            if self.connection is not None:
                self.connection.interrupt()
        except sqlite3.ProgrammingError:
            pass
        self.held.release()
        self.thread.join(5.0)
        if self.thread.is_alive():
            self.watch.end_run(f"{hung}, and still ran once interrupted and let go")
        if kind is None:
            raise AssertionError(hung)


class HangWatch:
    """Presses made on a daemon thread, each waited for at most ``HANG_LIMIT_SECONDS``: a hang
    detector, not a timing check. A press still running then fails the test as hung. The run
    then has ``HANG_LIMIT_SECONDS`` more to clean up, the held file released, the client closed
    and the press's thread ended, before it ends itself with every thread's traceback on the
    terminal's standard error. Leaving it after the client waits for that thread until then,
    and calls the ending off only once the thread has ended, so enter it before the client."""

    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys = capsys
        self.terminal: int | None = None
        self.hung: threading.Thread | None = None
        self.ends = 0.0

    def __enter__(self) -> "HangWatch":
        return self

    def __exit__(self, *_: object) -> None:
        if self.terminal is None or self.hung is None:
            return
        self.hung.join(max(0.0, self.ends - monotonic()))
        if self.hung.is_alive():
            # The ending is due now; should it not come, end the run the same way.
            self.hung.join(5.0)
            faulthandler.dump_traceback(file=self.terminal)
            os._exit(1)
        faulthandler.cancel_dump_traceback_later()
        os.close(self.terminal)
        self.terminal = None

    def say(self, line: str) -> int:
        """The terminal's standard error, with what pytest has printed so far flushed to it and
        ``line`` written there after the test's name."""
        test = os.environ.get("PYTEST_CURRENT_TEST", "a held-file test")
        with self.capsys.disabled():
            sys.stdout.flush()
            sys.stderr.flush()
            terminal = os.dup(2)
        os.write(terminal, f"\n{test}: {line}\n".encode())
        return terminal

    def end_run(self, hung: str) -> NoReturn:
        """End the run now, naming the test, with every thread's traceback: for a thread that
        nothing could stop, so it can't outlive the test."""
        terminal = self.say(f"{hung}; the run ends now")
        faulthandler.dump_traceback(file=terminal)
        os._exit(1)

    def press[T](self, call: Callable[[], T]) -> tuple[T, float]:
        """What ``call`` returns, made on a daemon thread, and how long it took."""
        returned: list[T] = []
        raised: list[BaseException] = []
        took = 0.0

        def run() -> None:
            nonlocal took
            started = monotonic()
            try:
                returned.append(call())
            except BaseException as error:
                raised.append(error)
            finally:
                took = monotonic() - started

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(HANG_LIMIT_SECONDS)
        if thread.is_alive():
            hung = f"the press still ran after {HANG_LIMIT_SECONDS:g} s: hung"
            ending = f"the run ends in {HANG_LIMIT_SECONDS:g} s unless it cleans up"
            self.terminal = self.say(f"{hung}; {ending}")
            self.hung, self.ends = thread, monotonic() + HANG_LIMIT_SECONDS
            faulthandler.dump_traceback_later(HANG_LIMIT_SECONDS, exit=True, file=self.terminal)
            raise AssertionError(hung)
        if raised:
            raise raised[0]
        return returned[0], took


class AskedWaits:
    """What a store's calls are given and set, each beside the store's own clock reading:
    ``called``, the instant ``_session`` is called, before the store reads its clock for the
    call's deadline; ``waits``, the timeout the call then asks the store's lock for, with
    ``began``, the instant it asked, after that reading; and ``deadlines``, each deadline
    ``_wait_until`` is given, with the instants just before and just after it, around the
    store's reading of the time left. A pause anywhere moves a reading and the instants around
    it together, so no relation between them depends on how long anything took."""

    def __init__(self, store: Any) -> None:  # noqa: ANN401
        self.store = store
        self.lock = store._lock
        self.session = store._session
        self.wait_until = store._wait_until
        self.called: list[float] = []
        self.waits: list[float] = []
        self.began: list[float] = []
        self.deadlines: list[tuple[float, float, float]] = []

    def start(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        self.called.append(monotonic())
        return self.session(*args, **kwargs)

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        self.began.append(monotonic())
        self.waits.append(timeout)
        return bool(self.lock.acquire(blocking, timeout))

    def release(self) -> None:
        self.lock.release()

    def set_deadline(self, ends: float) -> None:
        before = monotonic()
        self.wait_until(ends)
        self.deadlines.append((ends, before, monotonic()))

    def __enter__(self) -> "AskedWaits":
        self.store._lock = self
        self.store._session = self.start
        self.store._wait_until = self.set_deadline
        return self

    def __exit__(self, *_: object) -> None:
        self.store._lock = self.lock
        del self.store._session
        del self.store._wait_until


_TRACED: dict[int, list[Callable[[str], None]]] = {}
"""The callbacks registered on each traced connection, by the connection's id."""


@contextmanager
def traced(connection: sqlite3.Connection, callback: Callable[[str], None]) -> Iterator[None]:
    """``callback`` given every statement ``connection`` runs, beside any other registered here.

    A connection keeps one trace callback and can't say which, so two seams that each set
    their own would put one out. Each registers here instead, before the requests it watches:
    the first puts one callback on the connection that calls them all in the order they came.
    The last to leave drops the connection's entry and leaves that callback in place, calling
    nothing. Taking it off waits for the connection while holding the interpreter lock, which
    a statement still running on a worker, in a page a canceled press left behind, needs to
    call it. A connection can't be weakly referenced and its id can be reused, so no entry
    outlives its registrations. A test that sets a callback directly can't be combined with
    one registered here."""
    callbacks = _TRACED.get(id(connection))
    if callbacks is None:
        callbacks = _TRACED[id(connection)] = []
        listed = callbacks

        def every(statement: str) -> None:
            for each in tuple(listed):
                each(statement)

        connection.set_trace_callback(every)
    callbacks.append(callback)
    try:
        yield
    finally:
        callbacks.remove(callback)
        if not callbacks:
            del _TRACED[id(connection)]


def on_an_event_loop() -> bool:
    """Whether this thread is running an event loop: the loop's thread, never a worker's."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


EVERY_STORE = (
    "project_state",
    "drafts",
    "workload_signals",
    "help_requests",
    "import_drafts",
    "traces",
)
"""Every store an application keeps a connection to."""


class OnTheLoop:
    """Every statement a store of ``state`` runs while this is entered, as the store's name and
    the statement, in the order they ran: ``loop`` holds those run on the event loop's thread,
    ``workers`` those run on any other. ``workers`` is the trace's own check that it saw the
    route: a route that reads a store and shows neither list a statement was not traced.

    Every store in ``EVERY_STORE`` must be there; one that is not fails the test rather than go
    untraced. It sees statements only: a store's lock taken with none would not show. It
    registers through ``traced``, so a test that sets a connection's callback directly can't
    be combined with it: the callback set last is the only one called."""

    def __init__(self, state: ApplicationState) -> None:
        self.state = state
        self.loop: list[tuple[str, str]] = []
        self.workers: list[tuple[str, str]] = []
        self.stack = contextlib.ExitStack()

    def __enter__(self) -> "OnTheLoop":
        # A failure partway leaves no callback behind: __exit__ doesn't run after it.
        try:
            for name in EVERY_STORE:
                store = getattr(self.state, name)
                assert store is not None, f"no {name} store to trace"
                self.stack.enter_context(traced(store._connection, partial(self.note, name)))
        except BaseException:
            self.stack.close()
            raise
        return self

    def note(self, name: str, statement: str) -> None:
        (self.loop if on_an_event_loop() else self.workers).append((name, statement))

    def __exit__(self, *_: object) -> None:
        self.stack.close()


class Parked:
    """A store call held inside itself, at the first statement ``connection`` runs that
    ``where`` picks, or with ``method`` as ``store``'s method is called, for a call that may
    run no statement. Held, it waits for ``release``: at most ``HANG_LIMIT_SECONDS``, a hang
    detector, after which the call goes on and ``hung`` says so. ``entered`` is set once the
    call is held, ``on_the_loop`` says whether it was the event loop's thread, and
    ``returned`` is set once a held ``method`` has returned or raised.

    With ``loop_parks`` false a call on the loop's thread is noted and let through at once,
    since a held loop could take neither the release nor a cancel. Only the first is held."""

    def __init__(
        self,
        connection: sqlite3.Connection | None = None,
        where: Callable[[str], bool] = lambda _: True,
        *,
        store: object = None,
        method: str = "",
        loop_parks: bool = True,
    ) -> None:
        self.connection, self.where, self.loop_parks = connection, where, loop_parks
        self.store, self.method = store, method
        self.entered = threading.Event()
        self.release = threading.Event()
        self.returned = threading.Event()
        self.on_the_loop: bool | None = None
        self.hung = False
        self.registration = contextlib.ExitStack()

    def hold(self, statement: str) -> None:
        if self.entered.is_set() or not self.where(statement):
            return
        self.on_the_loop = on_an_event_loop()
        self.entered.set()
        if self.on_the_loop and not self.loop_parks:
            return
        self.hung = not self.release.wait(HANG_LIMIT_SECONDS)

    def held[T](self, made: Callable[..., T]) -> Callable[..., T]:
        def holding(*args: Any, **kwargs: Any) -> T:  # noqa: ANN401
            self.hold("")
            try:
                return made(*args, **kwargs)
            finally:
                self.returned.set()

        return holding

    def __enter__(self) -> "Parked":
        # As OnTheLoop's: a failure partway undoes what was registered before it.
        try:
            if self.connection is not None:
                self.registration.enter_context(traced(self.connection, self.hold))
            if self.method:
                made = getattr(self.store, self.method)
                setattr(self.store, self.method, self.held(made))
                self.registration.callback(delattr, self.store, self.method)
        except BaseException:
            self.registration.close()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self.release.set()
        self.registration.close()


def first_write_to(table: str) -> Callable[[str], bool]:
    """Picks a statement that writes to ``table``."""
    written = re.compile(rf"^\s*(INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+{table}\b", re.I)
    return lambda statement: written.match(statement) is not None


LOOP_CYCLES = 200
"""Turns of the event loop a test lets pass while a canceled call is held, counting waits."""


def counted_waits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many times ``asyncio.wait`` is called from now on: a spinning wait calls it on
    every turn of the loop."""
    waits = [0]
    wait = asyncio.wait

    async def counted(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        waits[0] += 1
        return await wait(*args, **kwargs)

    monkeypatch.setattr(asyncio, "wait", counted)
    return waits


def ended_canceled(task: "asyncio.Task[Any]") -> bool:
    """Whether a task that has ended ended canceled. ``exception()`` raises asyncio's cancel
    error exactly then."""
    assert task.done()
    try:
        task.exception()
    except BaseException:
        return True
    return False


def ended_as(request: "asyncio.Task[httpx.Response]") -> str:
    """How a request that has ended ended, in words a test can compare: canceled, or raised
    and of what type, neither of which passed a response on, or answered and with what."""
    if ended_canceled(request):
        return "canceled"
    error = request.exception()
    if error is not None:
        return f"raised {type(error).__name__}"
    answer = request.result()
    return f"answered {answer.status_code}: {words(answer.text)}"


def the_alert(page: str) -> str:
    """The words of the one focused explanation on a page that reads no store, links and
    all, or empty when there is none."""
    found = re.search(
        r'<p class="problem" role="alert" id="problem-summary" tabindex="-1" autofocus>(.*?)</p>',
        page,
        re.S,
    )
    return "" if found is None else words(found.group(1))


def the_answer_alert(page: str) -> str:
    """The words of a plan answer's one explanation on a page that reads no store, links and
    all, when it gives the focus to its first sentence; empty otherwise."""
    found = re.search(re.escape(STAND_IN_LINE) + r"(.*?)</p>", page, re.S)
    if found is None or not opening_focused(page, STAND_IN_LINE):
        return ""
    return words(found.group(1))


def database_of(client: TestClient) -> pathlib.Path:
    """The household's file the application on this client keeps its record in."""
    return pathlib.Path(state_of(client).settings.database_path)


def household_client(
    reader: str, tmp_path: pathlib.Path, *, screenshot_import: bool = False
) -> TestClient:
    """The fixture week for ``reader``, its files under ``tmp_path``: the sign-in on for her
    and a parent, who sign in with ``sign_in_as``, and off for ``open``, with screenshot
    import turned on for ``open`` when asked. Entered by the caller. For a run the state guard
    stands behind."""
    require_protection("household_client")
    if reader != "open":
        return client_for(signed_in_household(tmp_path))
    turned_on = {SCREENSHOT_IMPORT_VARIABLE: "1"} if screenshot_import else {}
    return client_for(
        fixture_settings(
            BLOSSOM_TODAY=PLAN_DATE.isoformat(),
            BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
            BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
            BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
            **turned_on,
        )
    )


def sign_in_as(client: TestClient, reader: str) -> None:
    """Sign her or a parent in on this client; the household with the sign-in off needs
    nothing."""
    if reader == "her":
        signed_in(client, HERS)
    elif reader == "parent":
        signed_in(client, THEIRS)


def ways_back_of(main: str) -> list[tuple[str, str]]:
    """The ways back a page offers, in order, as href and words."""
    found = re.findall(r'<p class="return"><a href="([^"]*)">([^<]*)</a></p>', main)
    return [(href, label) for href, label in found]


STORE_FREE_NEVER = (
    "Internal Server Error",
    "is saved",
    "Already saved",
    "is undone",
    "shows what stands",
    "as it stands now",
    "Here it is",
    "Review it",
    "Choose and save again",
    "choose and save from here",
    "Archive it instead",
    "Go to the",
    "Press again from the list",
    "Check the details and add it again",
    "choose again",
)
"""What no page that reads no store says: a save, or a pointer to a page it does not show."""


HEADING_SOFT_HYPHENS = {
    "Homework": "Home\u00adwork",
    "homework": "home\u00adwork",
    "Assignment": "Assign\u00adment",
    "assignments": "assign\u00adments",
    "screenshots": "screen\u00adshots",
    "instructions": "instruc\u00adtions",
    "February": "Febru\u00adary",
    "September": "Septem\u00adber",
    "November": "Novem\u00adber",
    "December": "Decem\u00adber",
    "reminders": "remind\u00aders",
}
"""The long words of the app's page headings, each with the soft hyphen the app writes at its
natural break."""


def shown_heading(heading: str) -> str:
    """``heading`` as a page heading the app writes it: each of its long words with its soft
    hyphen."""
    return re.sub(r"\b\w+\b", lambda word: HEADING_SOFT_HYPHENS.get(word[0], word[0]), heading)


def store_free_page(
    answer: Answer,
    *,
    status: int,
    heading: str,
    alert: str,
    alert_id: str = "problem-summary",
    opening: bool = False,
) -> str:
    """What every page that reads no store holds and never holds: its status, its heading, with
    the soft hyphens the app writes in its long words, as the character or the entity, one
    focused explanation with these words, no control, and no pointer to a page it does not
    show. Its main part. With ``opening``, a plan answer's, the explanation gives the focus to
    its first sentence."""
    assert answer.status_code == status, (answer.status_code, answer.text[:600])
    main = main_of(answer.text)
    written = main.replace("&shy;", "\u00ad")
    assert f"<h1>{shown_heading(heading)}</h1>" in written, main[:600]
    focus = "" if opening else ' tabindex="-1" autofocus'
    found = re.search(
        rf'<p class="problem" role="alert" id="{alert_id}"{focus}>(.*?)</p>', main, re.S
    )
    assert found is not None, main[:600]
    assert words(found.group(1)) == alert, words(found.group(1))
    assert not opening or opening_focused(main, found.group(0)[: found.start(1) - found.start()])
    assert answer.text.count("autofocus") == 1
    assert 'tabindex="' not in main.replace('tabindex="-1"', "")
    assert "<form" not in main
    assert "<button" not in main
    for never in STORE_FREE_NEVER:
        assert never not in main, never
    return main


STORES = ("project_state", "drafts", "workload_signals", "help_requests")
"""The four stores a page reads the household's file through."""


def spy_on_stores(
    monkeypatch: pytest.MonkeyPatch, state: ApplicationState, calls: list[str]
) -> None:
    """Mark in ``calls`` every public method of the four stores as it is called, by store and
    method, so a page can be shown to call none of them after a marked failure."""
    for store_name in STORES:
        store = getattr(state, store_name)
        for name in dir(type(store)):
            if name.startswith("_") or not callable(getattr(store, name)):
                continue
            real = getattr(store, name)

            def counted(
                *given: object,
                real: Callable[..., object] = real,
                called: str = f"{store_name}.{name}",
                **named: object,
            ) -> object:
                calls.append(called)
                return real(*given, **named)

            monkeypatch.setattr(store, name, counted)


def rules_named(selector: str) -> list[str]:
    """The declarations of every rule of the stylesheet whose selector list holds
    ``selector`` itself."""
    css = (REPOSITORY_ROOT / "blossom" / "static" / "blossom.css").read_text(encoding="utf-8")
    plain = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [
        inside
        for head, inside in re.findall(r"([^{}]+)\{([^{}]*)\}", plain)
        if selector in (part.strip() for part in head.split(","))
    ]


def declared_for(selector: str) -> list[str]:
    """The declarations of every rule naming ``selector`` itself, spaces folded as
    ``ARRIVAL_CUE`` is written."""
    return [" ".join(inside.split()) for inside in rules_named(selector)]


def went_to(answer: Answer) -> str:
    """Where a press sent the browser on to: the answer is a 303, and this is its address."""
    assert answer.status_code == 303, (answer.status_code, answer.text[:400])
    return answer.headers["location"]


def help_row(page: str, request_id: str) -> str:
    """One request's row in Help, whole."""
    start = page.index(f'<li class="help-request" id="help-{request_id}" tabindex="-1">')
    return page[start : page.index("</li>", start)]


HELP_PART = re.compile(r'<(p|form)\b[^>]*?\sclass="help-(\w+)[^"]*"[^>]*>(.*?)</\1>', re.S)
"""One line of a request for help, on her week or the family page: its part, by class, and
what it holds."""


def help_group(fragment: str) -> list[tuple[str, str]]:
    """A request for help as a reader meets it, a line at a time: which part each line is,
    the state, a label, words, a time, the note it is about, or the controls, and what it
    says."""
    return [(part, words(inside)) for _, part, inside in HELP_PART.findall(fragment)]


UPDATE_LABELS = ("Parent update", "Earlier reply")
"""The labels over a parent's updates: one added with its time, and a reply kept with none."""


def help_updates(fragment: str) -> list[tuple[str, str, str | None]]:
    """Every parent update a fragment shows, in the order shown, the latest first and then the
    earlier ones as they came: its label, its words, and the line that says when it was
    added, or ``None`` for a reply kept with no time."""
    parts = help_group(fragment)
    found: list[tuple[str, str, str | None]] = []
    for at, (part, said) in enumerate(parts[:-1]):
        if part == "label" and said in UPDATE_LABELS:
            after = parts[at + 2] if at + 2 < len(parts) else ("", "")
            added = after[1] if after[0] == "when" and after[1].startswith("Added: ") else None
            found.append((said, parts[at + 1][1], added))
    return found


def help_reply(fragment: str) -> str | None:
    """What the first parent update in a fragment says, the latest of its request, or ``None``
    when the fragment shows none."""
    shown = help_updates(fragment)
    return shown[0][1] if shown else None


# ------------------------------------------------------------- the family page's rows, and a check


def row_for(page: str, assignment_id: str) -> str:
    """One row of the assignment updates, whole: from its id to the next row's, or the
    section's end."""
    start = page.index(f'id="update-{assignment_id}"')
    ends = [
        found
        for found in (page.find('id="update-', start + 1), page.find("</section>", start))
        if found >= 0
    ]
    return page[start : min(ends)] if ends else page[start:]


def family_page(client: TestClient) -> str:
    return client.get("/parent", headers=PAGE_HEADERS).text


def a_discrepancy(client: TestClient) -> None:
    """The school's email says the essay is missing; she reports it done."""
    told = client.post("/parent/inbox/keep", data={"text": MISSING_EMAIL})
    assert told.status_code == 303
    report(client, ESSAY_ID, "done", "Handed in Tuesday.")


def action_of(row: str, ending: str) -> str:
    """The address one of a row's two check forms is sent to, as the page wrote it."""
    found = re.search(rf'<form method="post" action="([^"]*/{ending})"', row)
    assert found is not None, ending
    return unescape(found.group(1))


def mark(client: TestClient, assignment_id: str, note: str = "") -> Answer:
    """Mark the row checked from the family page as it stands, with the fields it carries."""
    row = row_for(family_page(client), assignment_id)
    return client.post(
        action_of(row, "mark"),
        data={
            "basis": hidden(row, "basis"),
            "expected_check_id": hidden(row, "expected_check_id"),
            "note": note,
        },
        headers=PAGE_HEADERS,
    )


# ------------------------------------------------------------- a row the file holds damaged

NOT_UTF8 = "text bytes that are not UTF-8"
"""What ``spoil`` writes as a word followed by two bytes no UTF-8 decoder takes, which no
bound value can hold: the word, ZEBRA, is there to be looked for in a log."""


def spoil(
    store: ProjectStateStore,
    table: str,
    column: str,
    value: str,
    assignment_id: str = ESSAY_ID,
) -> list[tuple[object, ...]]:
    """Write ``value`` into one column of every row an assignment has in ``table`` with
    plain SQL, as a damaged file holds it, and hand back the table as it is stored."""
    if value == NOT_UTF8:
        store._connection.execute(
            f"UPDATE {table} SET {column} = CAST(X'5A45425241FF80' AS TEXT) "  # noqa: S608
            "WHERE assignment_id = ?",
            (assignment_id,),
        )
    else:
        store._connection.execute(
            f"UPDATE {table} SET {column} = ? WHERE assignment_id = ?",  # noqa: S608
            (value, assignment_id),
        )
    store._connection.commit()
    return as_stored(store, table)


def as_stored(store: ProjectStateStore | DraftsStore, table: str) -> list[tuple[object, ...]]:
    """Every row of ``table`` in the file's order, each text column as its stored bytes,
    so a row that is not UTF-8 can be read back and compared too."""
    connection = store._connection
    kept = connection.text_factory
    connection.text_factory = bytes
    try:
        return connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()  # noqa: S608
    finally:
        connection.text_factory = kept


# ------------------------------------------------------------- a page and its stylesheet


class UnreadCss(AssertionError):
    """A part of a stylesheet the resolver below cannot evaluate. Raised, never guessed at,
    since a guess either way could pass a page that some screen draws differently."""


CSS_SPACES = " \t\n\r\f"
"""The characters a browser reads as a space in a stylesheet."""


def plain_ascii(text: str) -> str:
    """``text``, when it holds only printable ASCII and ``CSS_SPACES``. Anything else is
    refused: Python reads some of it as a space, a digit or a letter of another case where a
    browser reads none of these."""
    if any(not (" " <= character <= "~" or character in CSS_SPACES) for character in text):
        raise UnreadCss(text)
    return text


@dataclasses.dataclass(frozen=True)
class View:
    """One reader's screen: its width, the browser's text size (what a media query's `rem`
    is measured in), the root element's text size (what a property's `rem` is measured in),
    whether it asks for less motion, and the `SUPPORTS` tests its browser fails although
    Edge passes them, for a browser without a feature. That last is left out of a view's
    name, so the views of every other test keep theirs."""

    width: int
    browser_text: int = 16
    root_text: int = 16
    reduced_motion: bool = False
    unsupported: frozenset[str] = dataclasses.field(default=frozenset(), repr=False)


@dataclasses.dataclass(eq=False)
class Element:
    """An element of a page, the same only as itself."""

    tag: str
    attributes: dict[str, str]
    parent: "Element | None"
    text: str = ""
    position: int = 0
    """Its place among its parent's elements, from 1; 0 where it is not known."""

    @property
    def classes(self) -> frozenset[str]:
        return frozenset(self.attributes.get("class", "").split())

    def ancestors(self) -> list["Element"]:
        found, above = [], self.parent
        while above is not None:
            found.append(above)
            above = above.parent
        return found

    def within(self, test: "Element") -> bool:
        return self is test or any(above is test for above in self.ancestors())


class Elements(HTMLParser):
    """Every element of a page, each with the chain of elements above it."""

    VOID = frozenset({"input", "br", "img", "meta", "link", "hr", "source"})

    def __init__(self) -> None:
        super().__init__()
        self.open: list[Element] = []
        self.found: list[Element] = []
        self.children: dict[int, int] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        parent = self.open[-1] if self.open else None
        place = self.children[id(parent)] = self.children.get(id(parent), 0) + 1
        element = Element(tag, {name: value or "" for name, value in attrs}, parent, "", place)
        self.found.append(element)
        if tag not in self.VOID:
            self.open.append(element)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.open) - 1, -1, -1):
            if self.open[index].tag == tag:
                del self.open[index:]
                return

    def handle_data(self, data: str) -> None:
        if self.open:
            self.open[-1].text += data


def elements_of(page: str) -> list[Element]:
    parser = Elements()
    parser.feed(page)
    return parser.found


NEVER_ON = frozenset({"hover", "focus", "focus-visible", "focus-within", "active"})
"""States a page at rest is never in."""
LINK_STATES = frozenset({"link", "visited"})


@dataclasses.dataclass(frozen=True)
class Compound:
    tag: str | None = None
    ids: tuple[str, ...] = ()
    classes: tuple[str, ...] = ()
    attributes: tuple[tuple[str, str | None], ...] = ()
    negated: tuple["Compound", ...] = ()
    never: bool = False
    states: tuple[str, ...] = ()
    """Each `:root`, `:link`, `:visited` and `:first-child` it asks for, as written."""
    places: tuple[int, ...] = ()
    """Each place among its parent's elements that a `:first-child` or `:nth-child(n)` asks
    for."""

    @property
    def specificity(self) -> tuple[int, int, int]:
        inner = [item.specificity for item in self.negated]
        return (
            len(self.ids) + sum(i[0] for i in inner),
            len(self.classes)
            + len(self.attributes)
            + len(self.states)
            + len(self.places)
            + sum(i[1] for i in inner),
            (1 if self.tag else 0) + sum(i[2] for i in inner),
        )

    def matches(self, element: Element, state: str = "link") -> bool:
        """Whether ``element`` is matched, a link being in ``state``. `:link` and `:visited`
        match only a link, an `a` or `area` with an `href`."""
        if self.never or ("root" in self.states and element.tag != "html"):
            return False
        if self.tag is not None and self.tag != element.tag:
            return False
        if any(element.attributes.get("id") != one for one in self.ids):
            return False
        if any(element.position != one for one in self.places):
            return False
        if not set(self.classes) <= element.classes:
            return False
        for name, wanted in self.attributes:
            if name not in element.attributes:
                return False
            if wanted is not None and element.attributes[name] != wanted:
                return False
        asked = {one for one in self.states if one in LINK_STATES}
        a_link = element.tag in ("a", "area") and "href" in element.attributes
        if asked and (not a_link or asked != {state}):
            return False
        return not any(item.matches(element, state) for item in self.negated)


ESCAPE = r"\\(?:[0-9a-fA-F]{1,6}(?:\r\n|\s)?|[^\n\r\f0-9a-fA-F])"
"""A CSS escape outside a string: up to six hex digits and the one space after them, or any
other character but a newline."""

PIECE = re.compile(
    rf"""(?P<not>:not\((?P<inner>[^()]*)\))
      | (?P<id>\#[\w-]+)
      | (?P<class>\.[\w-]+)
      | (?P<attribute>\[(?P<name>[\w-]+)(?:=(?P<value>
            "(?:[^"\\]|\\[\s\S])*" | '(?:[^'\\]|\\[\s\S])*'
            | (?:--|-?(?:[_a-zA-Z]|{ESCAPE}))(?:[\w-]|{ESCAPE})*))?\])
      | (?P<pseudo>::?[\w-]+(?:\([^()]*\))?)
      | (?P<tag>[a-zA-Z][\w-]*|\*)""",
    re.VERBOSE,
)


def unescaped(text: str) -> str:
    """``text`` with each CSS escape read as the character it stands for: up to six hex
    digits, and the one space after them, as that code point (U+FFFD for zero, a surrogate,
    or one past U+10FFFF); a newline in a string as nothing; any other character as
    itself."""

    def one(found: re.Match[str]) -> str:
        if found[1]:
            point = int(found[1], 16)
            fits = 0 < point <= 0x10FFFF and not 0xD800 <= point <= 0xDFFF
            return chr(point) if fits else "\ufffd"
        return "" if found[2] else found[3]

    return re.sub(r"\\(?:([0-9a-fA-F]{1,6})(?:\r\n|\s)?|(\r\n|[\n\r\f])|([\s\S]))", one, text)


def compound(text: str) -> Compound:
    """One compound selector. A pseudo-element, or a state a page at rest is never in, never
    matches; a pseudo-class other than `:root`, `:link`, `:visited`, `:first-child`,
    `:nth-child()` of a number, and `:not()` is refused."""
    plain_ascii(text)
    tag: str | None = None
    ids: list[str] = []
    classes: list[str] = []
    attributes: list[tuple[str, str | None]] = []
    negated: list[Compound] = []
    never = False
    states: list[str] = []
    places: list[int] = []
    position = 0
    while position < len(text):
        piece = PIECE.match(text, position)
        if piece is None:
            raise UnreadCss(text)
        position = piece.end()
        if piece["not"]:
            negated.append(compound(piece["inner"].strip()))
        elif piece["id"]:
            ids.append(piece["id"][1:])
        elif piece["class"]:
            classes.append(piece["class"][1:])
        elif piece["attribute"]:
            value = piece["value"]
            if value is not None:
                value = unescaped(value[1:-1] if value.startswith(("'", '"')) else value)
            attributes.append((piece["name"].lower(), value))
        elif piece["pseudo"]:
            name = piece["pseudo"].lstrip(":").lower()
            if piece["pseudo"].startswith("::") or name in NEVER_ON:
                never = True
            elif name in LINK_STATES | {"root"}:
                states.append(name)
            elif name == "first-child" or re.fullmatch(r"nth-child\(\s*\d+\s*\)", name):
                places.append(int(re.sub(r"\D", "", name) or 1))
            else:
                raise UnreadCss(text)
        elif piece["tag"] and piece["tag"] != "*":
            tag = piece["tag"].lower()
    return Compound(
        tag,
        tuple(ids),
        tuple(classes),
        tuple(attributes),
        tuple(negated),
        never,
        tuple(states),
        tuple(places),
    )


@dataclasses.dataclass(frozen=True)
class Selector:
    parts: tuple[tuple[str, Compound], ...]
    """Each compound with the combinator that joins it to the one before: a space or ``>``."""

    @property
    def specificity(self) -> tuple[int, int, int]:
        each = [item.specificity for _, item in self.parts]
        return (sum(i[0] for i in each), sum(i[1] for i in each), sum(i[2] for i in each))

    def matches(self, element: Element, state: str = "link") -> bool:
        """Whether ``element`` is matched, itself a link in ``state`` and any link above it
        unvisited."""

        def climb(index: int, at: Element) -> bool:
            joiner, item = self.parts[index]
            if not item.matches(at, state if index == len(self.parts) - 1 else "link"):
                return False
            if index == 0:
                return True
            above = at.ancestors()
            reach = above[:1] if joiner == ">" else above
            return any(climb(index - 1, candidate) for candidate in reach)

        return climb(len(self.parts) - 1, element)


def selector(text: str) -> Selector:
    """One complex selector, joined by spaces and ``>``; a sibling combinator is refused, and
    so is what a browser drops: an empty selector, or a ``>`` with no compound on a side. A
    selector taken from `style_rules` is passed through `unshielded` first."""
    parts: list[tuple[str, Compound]] = []
    joiner = " "
    for piece in re.findall(r"[>+~]|[^\s>+~]+", plain_ascii(text).strip()):
        if piece in ("+", "~"):
            raise UnreadCss(text)
        if piece == ">":
            if joiner == ">" or not parts:
                raise UnreadCss(text)
            joiner = ">"
            continue
        parts.append((joiner, compound(piece)))
        joiner = " "
    if joiner == ">" or not parts:
        raise UnreadCss(text)
    return Selector(tuple(parts))


SHIELD = {
    ";": "",
    "{": "",
    "}": "",
    ",": "",
    ":": "",
    "!": "",
    "(": "",
    ")": "",
    "[": "",
    "]": "",
}
"""Characters that end, split, group or weigh a part of a stylesheet, as they stand inside a
string or an unquoted ``url()``, where they are only text."""

BROKEN = ""
"""What `shielded` puts for a string a newline ends, or an unquoted ``url()`` a browser cannot
read: the declaration that holds one is dropped, as a browser drops it."""

STAND_INS = frozenset({*SHIELD.values(), BROKEN})

STRING_ESCAPE = re.compile(rf"{ESCAPE}|\\(?:\r\n|[\n\r\f])")
"""One CSS escape in a string, as `unescaped` reads it: an `ESCAPE`, or an escaped newline,
a CRLF being one."""

SUBSTITUTION = re.compile(r"(?<![\w-])(?:var|env|attr|if|--[\w-]*)\(", re.IGNORECASE)
"""A function a browser puts another value in place of once the page is styled, one of its
own names or a dashed one."""


def shielded(css: str) -> str:
    """``css`` with each comment a space, as a browser splits words at one, and each
    character of ``SHIELD`` inside a quoted string or an unquoted ``url()`` stood in for, so
    a ``/*`` or ``;`` there is read as text. A string ends at its closing quote, a newline no
    `STRING_ESCAPE` takes, or the end of ``css``, where it is closed; one a newline ends is
    `BROKEN`, and so is an unquoted ``url()`` that `unreadable_url` finds. An `ESCAPE` outside
    them is one character of text, so an escaped quote or slash opens no string or comment. A
    stand-in written outside a comment is refused, since it would be read as the character it
    stands in for, and so is a `url_named` bracket."""
    kept: list[str] = []
    index = named = 0
    while index < len(css):
        if css.startswith("/*", index):
            end = css.find("*/", index + 2)
            index = named = len(css) if end < 0 else end + 2
            kept.append(" ")
            continue
        quote = css[index] if css[index] in "\"'" else None
        url = (
            quote is None
            and css[index : index + 4].lower() == "url("
            and css[index + 4 :].lstrip()[:1] not in ("'", '"')
            and not joined_name(css, index)
        )
        if quote is None and not url:
            escape = re.compile(ESCAPE).match(css, index) if css[index] == "\\" else None
            piece = escape.group() if escape else css[index]
            if piece[-1] in STAND_INS or (piece == "(" and url_named(css[named:index])):
                raise UnreadCss(css)
            if not escape and not (piece.isalnum() or piece in "_-"):
                named = index + 1
            kept.append(piece)
            index += len(piece)
            continue
        end, closing = (index + 4, ")") if url else (index + 1, quote)
        while end < len(css) and css[end] != closing and (url or css[end] not in "\n\r\f"):
            escape = STRING_ESCAPE.match(css, end)
            end = escape.end() if escape else end + 1
        cut = not url and end < len(css) and css[end] != closing
        end = min(end + (0 if cut else 1), len(css))
        if STAND_INS.intersection(css[index:end]):
            raise UnreadCss(css)
        if cut or (url and unreadable_url(css[index + 4 : end])):
            kept.append(BROKEN)
        else:
            kept.append("".join(SHIELD.get(one, one) for one in css[index:end]))
        index = named = end
    return "".join(kept)


def url_named(name: str) -> bool:
    """Whether ``name``, right before a ``(``, is written with an `ESCAPE` and reads as ending
    in ``url``, which a browser may read as an unquoted ``url()`` the reader doesn't see."""
    return "\\" in name and unescaped(name).lower().endswith("url")


def joined_name(css: str, index: int) -> bool:
    """Whether a name, or the ``#`` or ``@`` that opens one, ends at ``index`` of ``css``, so a
    ``url(`` there is part of a longer name. An escape that ends there is refused, since the
    character it stands for may join the name."""
    before = css[max(index - 9, 0) : index]
    if re.search(r"\\(?:[^0-9a-fA-F\n\r\f]|[0-9a-fA-F]{1,6}(?:\r\n|[ \t\n\r\f]))?\Z", before):
        raise UnreadCss(before)
    return re.search(r"[\w#@-]\Z", before) is not None


def unreadable_url(inside: str) -> bool:
    """Whether an unquoted ``url()``, from after its bracket to its end, is one a browser
    cannot read: a space between two of its parts, or a quote or an opening bracket inside
    it, each unescaped, or a backslash before a newline, which no `ESCAPE` takes. A hex
    escape takes the one space after it."""
    escaped = re.sub(ESCAPE, "x", inside)
    plain = escaped.removesuffix(")").strip(CSS_SPACES)
    return bool(re.search(r"\\[\n\r\f]", escaped) or re.search(r"[ \t\n\r\f\"'(]", plain))


def unshielded(text: str) -> str:
    for character, stand_in in SHIELD.items():
        text = text.replace(stand_in, character)
    return text


def blocks(css: str) -> list[tuple[str, str]]:
    """Each outermost block of ``css`` as what comes before its brace and what is inside. A
    block still open at the end of ``css`` is closed there, as a browser closes it. A ``}``
    with no block open is part of what comes before the next block, which is passed over, as
    a browser drops a rule whose selector holds one."""
    found: list[tuple[str, str]] = []
    depth, after, opened = 0, 0, 0
    for index, character in enumerate(css):
        if character == "{":
            if depth == 0:
                opened = index
            depth += 1
        elif character == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                if "}" not in css[after:opened]:
                    found.append((css[after:opened].strip(), css[opened + 1 : index]))
                after = index + 1
    if depth > 0 and "}" not in css[after:opened]:
        found.append((css[after:opened].strip(), css[opened + 1 :]))
    return found


GROUPING = re.compile(rf"{ESCAPE}|[()\[\]{{}};]")
"""An `ESCAPE`, or a character that opens or closes a bracket, a block or a declaration."""


def grouped(css: str) -> str:
    """``css``, when no ``;`` or brace falls inside an open ``(`` or ``[`` and none is escaped.
    A browser reads one inside a bracket as part of it, up to its own closing bracket or the
    end of the sheet, and an escaped one as text, so the declarations and rules there are
    refused, not read. An `ESCAPE` is text, and a closing bracket of the other kind closes
    nothing."""
    awaited: list[str] = []
    for found in GROUPING.finditer(css):
        part = found.group()
        if (awaited or part.startswith("\\")) and not {";", "{", "}"}.isdisjoint(part):
            raise UnreadCss(css)
        if part in ("(", "["):
            awaited.append(")" if part == "(" else "]")
        elif awaited and part == awaited[-1]:
            awaited.pop()
    return css


IMPORTANT = re.compile(r"\s*!\s*important$", re.IGNORECASE)


def bracket_left_open(text: str) -> bool:
    """Whether a ``(`` or ``[`` of ``text`` is still open at its end, read as `grouped` reads
    them: an `ESCAPE` is text, and a closing bracket of the other kind closes nothing."""
    awaited: list[str] = []
    for found in GROUPING.finditer(text):
        part = found.group()
        if part in ("(", "["):
            awaited.append(")" if part == "(" else "]")
        elif awaited and part == awaited[-1]:
            awaited.pop()
    return bool(awaited)


def mismatched(value: str) -> bool:
    """Whether a closing bracket of ``value`` closes no bracket, none being open or one of the
    other kind, which a browser reads as a value it can't use. An `ESCAPE` is text."""
    awaited: list[str] = []
    for found in GROUPING.finditer(value):
        part = found.group()
        if part in ("(", "["):
            awaited.append(")" if part == "(" else "]")
        elif part in (")", "]") and (not awaited or awaited.pop() != part):
            return True
    return False


def importance_of(value: str) -> tuple[str, bool]:
    """``value`` without its ``!important``, and whether it had one. One inside a bracket left
    open at the end of the sheet is that bracket's text, as a browser reads it, and stays."""
    marker = IMPORTANT.search(value)
    if marker is None or bracket_left_open(value[: marker.start()]):
        return value, False
    return value[: marker.start()], True


def loose_bang(name: str, value: str) -> bool:
    """Whether a browser drops a declaration for a ``!`` left in its value once its
    ``!important`` is taken off: one anywhere in a property's value, and one outside any
    bracket in a custom property's. An `ESCAPE` is text, an escaped bracket too. A ``!``
    that is escaped, or with an escape in the word after it, is refused, since an escaped
    letter of ``important`` is read as the letter, and so is one inside a bracket of a
    value with a `SUBSTITUTION`, which a browser drops straight inside the substitution
    and may leave unused in a fallback."""
    if "!" not in value:
        return False
    depth = 0
    for found in re.finditer(rf"{ESCAPE}|![ \t\n\r\f]*[\w-]*\\?|[\s\S]", value):
        part = found.group()
        if part == "\\!" or (part.startswith("!") and part.endswith("\\")):
            raise UnreadCss(value)
        if part.startswith("!") and depth == 0:
            return True
        if part.startswith("!") and SUBSTITUTION.search(unescaped(value)):
            raise UnreadCss(value)
        if part.startswith("!") and not name.startswith("--"):
            return True
        depth = max(depth + (part in "([") - (part in ")]"), 0)
    return False


SUPPORTS = {
    "appearance: base-select": True,
    "appearance: auto": True,
    "appearance: none": True,
    "appearance: banana": False,
    "overflow-wrap: anywhere": True,
    "overflow-wrap: banana": False,
}
"""Each ``(property: value)`` test a `@supports` condition may hold for the resolver, in
lowercase, and whether Edge 154 passes it. Any other test is refused."""

SUPPORTS_TEST = re.compile(
    r"(?P<negated>not[ \t\n\r\f]+)?\([ \t\n\r\f]*(?P<name>[a-z-]+)[ \t\n\r\f]*:"
    r"[ \t\n\r\f]*(?P<value>[a-z-]+)[ \t\n\r\f]*\)",
    re.IGNORECASE | re.ASCII,
)
"""A `@supports` condition the resolver reads: one ``(property: value)`` test of a name and a
keyword, after ``not`` and a space where it is turned around. To a browser ``not(`` is a
function, and the condition is then false."""


@dataclasses.dataclass(frozen=True)
class Supports:
    """A `@supports` condition: its test as `SUPPORTS` names it, whether ``not`` turns it
    around, and the media condition around the block, ``None`` for none."""

    test: str
    negated: bool
    media: str | None


def supports_condition(prelude: str, media: str | None) -> Supports:
    """The `@supports` condition ``prelude`` writes, inside ``media``. Anything but one
    `SUPPORTS_TEST` whose test is in `SUPPORTS` is refused: ``and``, ``or``, ``selector()``,
    a test in doubled brackets, an escape or a string among them."""
    read = SUPPORTS_TEST.fullmatch(plain_ascii(prelude).strip(CSS_SPACES))
    if read is None:
        raise UnreadCss(prelude)
    test = f"{read['name'].lower()}: {read['value'].lower()}"
    if test not in SUPPORTS:
        raise UnreadCss(prelude)
    return Supports(test, read["negated"] is not None, media)


def supported(condition: Supports, view: View) -> bool:
    """Whether a `@supports` condition holds in ``view``'s browser: Edge's answer for its
    test, unless the view's browser fails that test, turned around by ``not``. A view that
    names a test outside `SUPPORTS` is refused."""
    if not view.unsupported <= SUPPORTS.keys():
        raise UnreadCss(str(sorted(view.unsupported)))
    passes = SUPPORTS[condition.test] and condition.test not in view.unsupported
    return passes != condition.negated


@dataclasses.dataclass(frozen=True)
class StyleRule:
    """One style rule: its selector list as written, its declarations in source order (each
    a name, lowercase unless it is a custom property's, the value as written, and whether it
    is important), its place in the sheet, and the condition it sits under: a media
    condition, a `Supports` condition holding the media condition around it, or ``None`` for
    one that holds everywhere."""

    selectors: str
    declarations: tuple[tuple[str, str, bool], ...]
    order: int
    media: str | Supports | None


def style_rules(css: str) -> list[StyleRule]:
    """Every style rule of ``css``, in source order. Font faces and keyframes hold no rules
    for elements and are passed over; a `@supports` block that `supports_condition` reads,
    at the top of the sheet or inside a media query, holds rules. A media query or
    `@supports` block inside a `@supports` block, a media query inside another, any other
    at-rule, a rule nested inside another, a character outside a comment that `plain_ascii`
    refuses, and text that is not `grouped` are refused. A declaration a browser drops for a
    `BROKEN` string, a `loose_bang` or a `mismatched` bracket is dropped, and one whose
    ``!important`` follows a backslash is refused; a selector or media query that holds a
    `BROKEN` string keeps it, which `plain_ascii` refuses where either is read."""
    found: list[StyleRule] = []

    def read(part: str, media: str | Supports | None) -> None:
        for before, inside in blocks(part):
            keyword = re.match(r"@[\w-]*", before)
            at = keyword.group().lower() if keyword else ""
            if at in ("@font-face", "@keyframes"):
                continue
            if at == "@media":
                if media is not None:
                    msg = f"a media query inside {media}"
                    raise UnreadCss(msg)
                read(inside, before[len("@media") :].strip())
                continue
            if at == "@supports":
                if isinstance(media, Supports):
                    msg = f"a @supports block inside {media}"
                    raise UnreadCss(msg)
                read(inside, supports_condition(before[len("@supports") :], media))
                continue
            if before.startswith("@") or "{" in inside:
                raise UnreadCss(before)
            declared = []
            for line in inside.split(";"):
                name, _, value = line.partition(":")
                value, important = importance_of(value.strip())
                if important and value.endswith("\\"):
                    raise UnreadCss(line)
                name = name.strip()
                if (
                    value
                    and BROKEN not in line
                    and not loose_bang(name, value)
                    and not mismatched(value)
                ):
                    named = name if name.startswith("--") else name.lower()
                    declared.append((named, unshielded(value), important))
            found.append(StyleRule(before, tuple(declared), len(found) + 1, media))

    shown = shielded(css)
    plain_ascii(unshielded(shown.replace(BROKEN, "")))
    read(grouped(shown), None)
    return found


KEYWORDS = frozenset({"inherit", "initial", "unset", "revert", "revert-layer"})
"""The values any property takes, which name another value rather than give one."""


@dataclasses.dataclass(frozen=True)
class Rule:
    """One declaration as the cascade weighs it: the selector that carries it, its value,
    its place in the sheet, the condition it sits under, as a `StyleRule` holds it, and
    whether it is important."""

    chosen: Selector
    value: str
    order: int
    media: str | Supports | None
    important: bool = False


def winner(rules: Iterable[Rule], view: View) -> Rule | None:
    """Among rules that reach one element, the one the cascade settles on for ``view``: an
    important one over a normal one, then the more specific, then the later."""
    found: Rule | None = None
    for rule in rules:
        if holds(rule.media, view) and (
            found is None
            or (rule.important, rule.chosen.specificity, rule.order)
            > (found.important, found.chosen.specificity, found.order)
        ):
            found = rule
    return found


def media_length(value: str, view: View) -> float:
    """A length in a media query, in pixels: its `rem` and `em` are the browser's text size."""
    found = re.fullmatch(r"(\d*\.?\d+)(px|rem|em)", plain_ascii(value).strip().lower())
    if found is None:
        raise UnreadCss(value)
    return float(found.group(1)) * (1 if found.group(2) == "px" else view.browser_text)


def holds(condition: str | Supports | None, view: View) -> bool:
    """Whether a media condition holds on ``view``. A rule outside any media query, or under
    an empty list, holds everywhere; a list holds when any of its queries does. A `Supports`
    condition holds when it is `supported` and its media condition holds; both are read, so
    either one the resolver refuses is refused whatever the other says."""
    if isinstance(condition, Supports):
        inside = holds(condition.media, view)
        return supported(condition, view) and inside
    if condition is None or not plain_ascii(condition).strip():
        return True
    queries = condition.split(",")
    return any(one_query_holds(query.strip(), view) for query in queries)


QUERY_PARTS = re.compile(r"[^\s()]+\(?|\([^()]*\)|[()]")
"""The parts of a media query: a word, with the bracket right after it that makes it the
name of a function, a feature in brackets, or a bracket on its own."""

QUERY_WORDS = {"only": "o", "and": "a", "screen": "t", "all": "t", "print": "t"}

QUERY_FORMS = re.compile(r"o?t(af)*|f(af)*")
"""A media query by the kind of each part, as a browser reads one: an optional `only` and a
media type, then features each after an `and`; or features alone, joined by `and`."""


def one_query_holds(query: str, view: View) -> bool:
    """Whether one media query holds on ``view``. Its words, features, values and units are
    read in any case, as a browser reads them, and a query in a form a browser drops, an
    empty one included, is refused."""
    read = plain_ascii(query).lower()
    parts = QUERY_PARTS.findall(read)
    kinds = "".join(
        "f" if len(part) > 1 and part.startswith("(") else QUERY_WORDS.get(part, "?")
        for part in parts
    )
    if not QUERY_FORMS.fullmatch(kinds):
        raise UnreadCss(query)
    result = "print" not in parts
    for part in parts:
        if part in QUERY_WORDS:
            continue
        feature = re.fullmatch(r"\(\s*([\w-]+)\s*:\s*([^)]+?)\s*\)", part)
        if feature is None:
            raise UnreadCss(query)
        name, value = feature.groups()
        if name == "min-width":
            result = result and view.width >= media_length(value, view)
        elif name == "max-width":
            result = result and view.width <= media_length(value, view)
        elif name == "prefers-reduced-motion":
            if value not in ("reduce", "no-preference"):
                raise UnreadCss(query)
            result = result and (value == "reduce") == view.reduced_motion
        else:
            raise UnreadCss(query)
    return result


# ------------------------------------------------------------- the rules that can reach an element

COMMENT_OR_STRING = re.compile(
    r"/\*.*?\*/|(\"(?:[^\"\\\n\r\f]|\\.)*\"|'(?:[^'\\\n\r\f]|\\.)*')|[\"']", re.DOTALL
)
"""A comment, a string, or a quote that opens no string a browser can read."""
GROUPS = ("@media", "@supports", "@container")
"""At-rules whose rules apply under a condition, which is pinned with each rule."""
SKIPPED = ("@keyframes", "@-webkit-keyframes")
"""At-rules that hold no rules for elements."""
FONT_FACE = "@font-face"
"""Kept with the rules that reach an element, since a font face changes how its text is drawn."""
CSS_SPACE = " \t\n\r\f"
VAR_NAME = re.compile(r"var\(\s*(--[\w-]+)")
UNQUOTED_URL = re.compile(r"url\(\s*[^\s'\"]", re.IGNORECASE)
"""A ``url()`` without quotes, in which a browser reads ``/*`` as part of the address."""


def flat(text: str) -> str:
    return " ".join(text.split())


def split_top(text: str, at: str) -> list[str]:
    """``text`` split at each ``at`` outside brackets and strings, each part flattened, empty
    ones left out."""
    shadow = COMMENT_OR_STRING.sub(lambda found: "_" * len(found.group(0)), text)
    parts, depth, start = [], 0, 0
    for index, character in enumerate(shadow):
        depth += 1 if character in "([" else -1 if character in ")]" else 0
        if character == at and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    return [flat(part) for part in [*parts, text[start:]] if part.strip()]


def uncommented(found: re.Match[str]) -> str:
    """A string as it is, or a comment as a space, which is what a comment is to a browser
    when a space is next to it. A comment between two tokens fails, and so does a quote that
    opens no string a browser can read."""
    if found.group(1):
        return found.group(1)
    text, (start, end) = found.string, found.span()
    assert found.group(0).startswith("/*"), f"unclosed string at {start}"
    assert text[start - 1 : start] in CSS_SPACE or text[end : end + 1] in CSS_SPACE, (
        f"comment between two tokens at {start}"
    )
    return " "


def css_rules(css: str) -> list[tuple[str, str, list[str]]]:
    """Every style rule as the conditions around it, its selector list, and its declarations.
    Anything else fails: a ``;`` outside every block or directly inside a group, which a
    browser reads as the end of an at-rule or as part of the next selector, a nested rule, an
    at-rule outside GROUPS and SKIPPED, a statement such as ``@import``, an unclosed brace,
    bracket, string or comment, a brace inside brackets, an escape, a ``url()`` without
    quotes, and, outside strings, ``<!--``, ``-->`` or a space a browser doesn't read as one."""
    assert "\\" not in css, "escape"
    assert not UNQUOTED_URL.search(css), "url() without quotes"
    text = COMMENT_OR_STRING.sub(uncommented, css)
    rules: list[tuple[str, str, list[str]]] = []
    heads: list[str] = []
    closers: list[str] = []
    start = index = 0
    while index < len(text):
        character = text[index]
        if character in "\"'":
            quoted = COMMENT_OR_STRING.match(text, index)
            assert quoted, f"unclosed string at {index}"
            index = quoted.end()
            continue
        assert not text.startswith(("/*", "<!--", "-->"), index), f"comment mark at {index}"
        assert not character.isspace() or character in CSS_SPACE, f"odd space at {index}"
        if character in "([":
            closers.append(")" if character == "(" else "]")
        elif character in ")]":
            assert closers[-1:] == [character], f"stray {character} at {index}"
            closers.pop()
        assert not (closers and character in "{}"), f"brace inside brackets at {index}"
        assert not (character == ";" and (not heads or heads[-1].startswith(GROUPS))), (
            f"semicolon between rules at {index}"
        )
        if character == "{":
            assert not heads or heads[-1].startswith(GROUPS + SKIPPED), (
                f"rule nested in {heads[-1]}"
            )
            heads.append(flat(text[start:index]))
            start = index + 1
        elif character == "}":
            assert heads, f"closing brace with nothing open at {index}"
            head = heads.pop()
            if any(above.startswith(SKIPPED) for above in [*heads, head]):
                pass
            elif head.startswith("@") and head != FONT_FACE:
                assert head.startswith(GROUPS), f"at-rule: {head}"
            else:
                rules.append((" / ".join(heads), head, split_top(text[start:index], ";")))
            start = index + 1
        index += 1
    assert not heads, f"the sheet ends inside {heads[-1] if heads else ''}"
    assert not text[start:].strip(), f"the sheet ends with {flat(text[start:])}"
    return rules


Chain = tuple[tuple[str, frozenset[str], str | None], ...]


def may_match(compound: str, chain: Chain) -> bool:
    """Whether one compound selector could match the element or one around it, by tag,
    classes and id alone. Everything else is set aside, which can only widen the match."""
    bare = re.sub(r"::?[\w-]+", "", compound)
    tag = re.match(r"\*|[\w-]*", bare).group(0).lower()  # type: ignore[union-attr]
    classes = set(re.findall(r"\.([\w-]+)", bare))
    ids = set(re.findall(r"#([\w-]+)", bare))
    return any(
        tag in ("", "*", name) and classes <= have and ids <= {own} for name, have, own in chain
    )


def may_reach(one: str, chain: Chain) -> bool:
    """Whether a selector could style the element or one around it. It cannot only when a
    compound that has to match the element or one above it matches none of them; a
    compound before ``+`` or ``~`` matches a sibling and is passed over. What brackets and
    strings hold is set aside first. A selector with a namespace, ``&`` or a bracket inside a
    bracket of its kind counts as reaching."""
    one = COMMENT_OR_STRING.sub('""', one)
    if re.search(r"[|&]|\([^)]*\(|\[[^\]]*\[", one):
        return True
    bare = re.sub(r"\[[^\]]*\]|\([^()]*\)", "", one)
    pieces = [piece for piece in re.split(r"\s*([>+~])\s*|\s+", bare.strip()) if piece]
    for place, piece in enumerate(pieces):
        after = pieces[place + 1] if place + 1 < len(pieces) else ""
        if piece not in (">", "+", "~") and after not in ("+", "~") and not may_match(piece, chain):
            return False
    return True


def rules_reaching(css: str, *chains: Chain) -> list[str]:
    """The rules of ``css`` that can reach the element at the start of any of ``chains``, or an
    element above it, each written as one line, with only the custom properties the others
    use, directly or through another, and the font faces."""
    reaching = [
        rule
        for rule in css_rules(css)
        if rule[1] == FONT_FACE
        or any(may_reach(one, chain) for one in split_top(rule[1], ",") for chain in chains)
    ]
    declared = [line for _, _, lines in reaching for line in lines]
    named = {
        name for line in declared if not line.startswith("--") for name in VAR_NAME.findall(line)
    }
    while (
        more := {
            name
            for line in declared
            if property_of(line) in named
            for name in VAR_NAME.findall(line)
        }
        - named
    ):
        named |= more
    found = []
    for conditions, head, lines in reaching:
        kept = [line for line in lines if not line.startswith("--") or property_of(line) in named]
        if kept:
            where = f"{conditions} / " if conditions else ""
            found.append(f"{where}{head} {{ {'; '.join(kept)} }}")
    return found


def property_of(declaration: str) -> str:
    return declaration.split(":", 1)[0].strip()


def homework_named(course: str, assignment_id: str, title: str = "Chapter review") -> Assignment:
    """Homework whose class is written ``course``, due in the fixture week."""
    return Assignment(
        assignment_id=assignment_id,
        course=course,
        title=title,
        due_date=date(2026, 9, 18),
        dependencies=[],
        reported_submission_status="not_started",
        kind=AssignmentKind.HOMEWORK,
    )


def answers_in(rows: list[tuple[object, ...]]) -> list[tuple[str, ...]]:
    """Each stored homework class answer's school year, folded name, class and who answered.
    A removal stores no class, which reads as the empty string."""
    return [
        tuple("" if cell is None else cast(bytes, cell).decode() for cell in row[1:5])
        for row in rows
    ]


# ------------------------------------------------------------------ screenshot readings


def homework_card(**fields: object) -> dict[str, Any]:
    """One homework card as the screenshot answer schema shapes it, every property present."""
    card: dict[str, Any] = {
        "badge": "ASSIGNED",
        "course": "English 8",
        "title": "Sentence Composing",
        "instruction": "Complete pages 12 to 14.",
        "footer": "Due (10/8/2026)",
        "y_top": 210,
        "y_bottom": 340,
        "clipped": False,
        "uncertain": [],
    }
    card.update(fields)
    return card


def homework_answer(**fields: object) -> dict[str, Any]:
    """A homework list's answer, as a fake reader gives it: one heading and two cards, the
    selected student Wren."""
    answer: dict[str, Any] = {
        "image_kind": "homework_list",
        "active_student": {"name": "Wren", "uncertain": None},
        "headings": [{"text": "Monday 10/5/2026", "y": 150, "uncertain": None}],
        "cards": [
            homework_card(),
            homework_card(
                badge="DUE",
                course="Science 8",
                title="Chains Reading Guide 6",
                instruction=None,
                footer=None,
                y_top=360,
                y_bottom=430,
            ),
        ],
        "report": None,
    }
    answer.update(fields)
    return answer


def stored_homework(label: str, answer: object) -> StoredReading:
    """A screenshot's validated reading as the draft store hands it on, under the SHA-256 of a
    synthetic image named ``label``."""
    checked = homework_reading(answer)
    assert checked.reading is not None
    return StoredReading(
        sha256=hashlib.sha256(f"synthetic-png-{label}".encode()).hexdigest(),
        kind=checked.reading.image_kind,
        prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
        body=checked.reading.model_dump_json(),
    )


SCREENSHOT_NOW = datetime(2026, 10, 9, 18, 0, tzinfo=UTC)
"""The time the screenshot reading tests work out rows at."""


def heading(text: str, y: int, uncertain: str | None = None) -> dict[str, object]:
    return {"text": text, "y": y, "uncertain": uncertain}


def homework(*cards: dict[str, object], headings: list[dict[str, object]]) -> dict[str, object]:
    return homework_answer(headings=headings, cards=list(cards))


def due_card(course: str, title: str, y_top: int, **fields: object) -> dict[str, object]:
    """A DUE card with no instruction unless one is given."""
    card = homework_card(badge="DUE", course=course, title=title, instruction=None, footer=None)
    card.update(y_top=y_top, y_bottom=y_top + 80, **fields)
    return card


RL, PS = ("English 8", "Reading log"), ("Math 8", "Practice set")


def card(name: tuple[str, str], y_top: int, **fields: object) -> dict[str, object]:
    return due_card(name[0], name[1], y_top, **fields)


def shot(*parts: object) -> dict[str, object]:
    """A screenshot from its parts top to bottom: a card, or a heading's text with its place
    and, for a heading read with doubt, the reader's note."""
    cards = [part for part in parts if isinstance(part, dict)]
    headings = [heading(*part) for part in parts if isinstance(part, tuple)]
    return homework(*cards, headings=headings)


THU = "Thursday 10/8/2026"


class _Trickle(httpx.SyncByteStream):
    """A response body sent eight bytes at a time, one piece every ``every`` seconds."""

    def __init__(self, body: bytes, every: float) -> None:
        self.body = body
        self.every = every

    def __iter__(self) -> Iterator[bytes]:
        for start in range(0, len(self.body), 8):
            sleep(self.every)
            yield self.body[start : start + 8]


def answer_body(answer: object) -> bytes:
    """The body of a service's message holding ``answer`` as JSON text."""
    message = {
        "id": "msg_synthetic",
        "type": "message",
        "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps(answer)}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 1500, "output_tokens": 300},
    }
    return json.dumps(message).encode()


def trickling_answer(answer: object, seconds: float, every: float = 0.05) -> httpx.MockTransport:
    """A mock service whose answer, a message holding ``answer`` as JSON text, trickles in
    eight bytes at a time for about ``seconds``, or longer when the message alone needs more
    pieces. Nothing leaves the machine."""
    body = answer_body(answer)
    body += b" " * max(0, int(seconds / every) * 8 - len(body))
    return httpx.MockTransport(
        lambda request: httpx.Response(
            200, headers={"content-type": "application/json"}, stream=_Trickle(body, every)
        )
    )


# ------------------------------------------------------------- the screenshot review's routes
#
# tests.import_review_cases imports this module, so a helper here that uses it imports it
# where it runs.

LOOPBACK = "127.0.0.1:8781"
ANSWERED = ScreenshotAnswer(homework_answer(), None, 1500, 300)


def says(page: str, text: str) -> bool:
    """Whether a page shows these words, as its template escapes them."""
    return str(escape(text)) in page


def says_each(page: str, lines: Sequence[str]) -> bool:
    """Whether a page shows each of these lines, as its template escapes them."""
    return all(says(page, line) for line in lines)


def png(width: int = 64, height: int = 48, color: tuple[int, int, int] = (200, 40, 40)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def gif() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buffer, format="GIF")
    return buffer.getvalue()


RED, BLUE, GREEN = png(color=(200, 40, 40)), png(color=(40, 40, 200)), png(color=(40, 200, 40))


def open_settings(tmp_path: pathlib.Path, *, key: bool = True, turned_on: bool = True) -> Settings:
    """Sign-in off, files under ``tmp_path``, and screenshot import on unless told otherwise."""
    return fixture_settings(
        BLOSSOM_TODAY=PLAN_DATE.isoformat(),
        BLOSSOM_DATABASE_PATH=str(tmp_path / "blossom.sqlite3"),
        BLOSSOM_CHECKPOINT_PATH=str(tmp_path / "checkpoints.sqlite3"),
        BLOSSOM_TRACE_PATH=str(tmp_path / "traces.sqlite3"),
        **({SCREENSHOT_IMPORT_VARIABLE: "1"} if turned_on else {}),
        **({ANTHROPIC_API_KEY_VARIABLE: KEY} if key else {}),
    )


@contextmanager
def here(settings: Settings, *, client: str = "127.0.0.1") -> Iterator[TestClient]:
    """The app as this computer's browser reaches it with the sign-in off."""
    from tests import import_review_cases

    with (
        TestClient(
            create_app(settings),
            follow_redirects=False,
            headers={"Host": LOOPBACK, "Origin": f"http://{LOOPBACK}"},
            client=(client, 50000),
        ) as browser,
        import_review_cases.reached_by(browser),
    ):
        yield browser


class Reader:
    """A fake reader: each image's answer by its color, counted per call."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answers: dict[bytes, ScreenshotAnswer] = {}
        self.calls: list[bytes] = []
        monkeypatch.setattr(screenshot_reading, "read_screenshot", self.read)

    def read(self, settings: Settings, png_bytes: bytes, *, timeout: float) -> ScreenshotAnswer:
        self.calls.append(png_bytes)
        return self.answers.get(png_bytes, ANSWERED)


def now_of(browser: TestClient) -> datetime:
    return state_of(browser).real_clock.now()


def first_form(browser: TestClient, issued: datetime | None = None) -> dict[str, str]:
    return {
        "token": new_creation_token(),
        "issued": (issued or now_of(browser)).isoformat(),
    }


def upload(
    browser: TestClient,
    *images: bytes,
    form: dict[str, str] | None = None,
    to: str = "/parent/imports",
) -> Answer:
    files = [("screenshots", (f"shot-{n}.png", data, "image/png")) for n, data in enumerate(images)]
    return browser.post(to, data=form if form is not None else first_form(browser), files=files)


def made(browser: TestClient, *images: bytes) -> str:
    """A first upload that commits: the draft its redirect names."""
    sent = upload(browser, *images)
    assert sent.status_code == 303, sent.text
    found = re.fullmatch(r"/parent/imports/([0-9a-f]{32})", sent.headers["location"])
    assert found is not None
    return found.group(1)


def drafts(browser: TestClient) -> int:
    connection = state_of(browser).import_drafts._connection
    return int(connection.execute("SELECT COUNT(*) FROM import_drafts").fetchone()[0])


def images_of(browser: TestClient, draft_id: str) -> list[str]:
    student = state_of(browser).project_state.student_id()
    return [
        item.image_id for item in state_of(browser).import_drafts.snapshot(student, draft_id).images
    ]


def read_form(page: str) -> dict[str, str]:
    """The Read form's fields, as the review page signs them."""
    found = re.search(r'<form method="post" action="([^"]+/read)".*?</form>', page, re.S)
    assert found is not None, page
    fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', found.group(0)))
    return fields


AGAIN_FORM: Final = re.compile(
    r'<form method="post" action="/parent/imports" enctype="multipart/form-data" '
    r'data-pending="Uploading the screenshots">(.*?)</form>',
    re.S,
)


def again_form(page: str) -> dict[str, str]:
    """The hidden fields of the upload form a page offers, as the page wrote them."""
    found = AGAIN_FORM.search(page)
    assert found is not None, page[:900]
    fields = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', found.group(1))
    return {name: html.unescape(value) for name, value in fields}


def uncertain_upload(
    browser: TestClient, *images: bytes, committed: bool, form: dict[str, str] | None = None
) -> tuple[Answer, dict[str, str]]:
    """A first upload whose write fails for a reason that isn't a busy file, by a stand-in for
    the store's failure: raised once the real write has committed, or before any write. The
    answer, and the form the upload sent."""
    store = state_of(browser).import_drafts
    real = store.create
    sent = form if form is not None else first_form(browser)

    def create(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        if committed:
            real(*args, **kwargs)
        refusing_coded("SQLITE_IOERR")()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store, "create", create)
        answer = upload(browser, *images, form=sent)
    return answer, sent


def token_of(browser: TestClient, draft_id: str) -> str:
    """The creation token a review was made with."""
    connection = state_of(browser).import_drafts._connection
    row = connection.execute(
        "SELECT creation_token FROM import_drafts WHERE draft_id = ?", (draft_id,)
    ).fetchone()
    return str(row[0])


def read_review(
    browser: TestClient, monkeypatch: pytest.MonkeyPatch, *answers: tuple[bytes, object]
) -> tuple[str, str]:
    """A review made of the given images, each read as its answer: its id and the page after
    the Read press."""
    reader = Reader(monkeypatch)
    for image, answer in answers:
        reader.answers[image] = ScreenshotAnswer(answer, None, 10, 5)
    draft_id = made(browser, *(image for image, _ in answers))
    page = browser.get(f"/parent/imports/{draft_id}").text
    pressed = browser.post(f"/parent/imports/{draft_id}/read", data=read_form(page))
    assert pressed.status_code == 200, pressed.text
    return draft_id, pressed.text


def review_form(page: str) -> str:
    found = re.search(r'<form method="post" action="[^"]+/review".*?</form>', page, re.S)
    assert found is not None, page
    return found.group(0)


def stored_answers(browser: TestClient, draft_id: str) -> dict[tuple[str, str], str]:
    student = state_of(browser).project_state.student_id()
    tables = state_of(browser).project_state.draft_for_save(student, draft_id)
    assert tables is not None
    return {key: value for key, (value, _) in tables.answers.items()}


def checked_values(form: str) -> list[tuple[str, str]]:
    return re.findall(r'name="([^"]+)" value="([^"]*)" checked', form)


def keep(browser: TestClient, draft_id: str, *answers: tuple[str, str, str]) -> None:
    """Answers kept as a press keeps them, at the review's version: (kind, subject, value)."""
    student = state_of(browser).project_state.student_id()
    drafts = state_of(browser).import_drafts
    version = drafts.snapshot(student, draft_id).version
    drafts.keep_answers(
        student,
        draft_id,
        version=version,
        answers=[
            AnswerToKeep(kind, subject, value, correction_digest(None), ())
            for kind, subject, value in answers
        ],
    )


def fields_named(form: str, prefix: str) -> list[str]:
    found = re.findall(rf'name="{re.escape(prefix)}([^"]+)"', form)
    return list(dict.fromkeys(html.unescape(name) for name in found))


def box_subject(page: str, field: str, nth: int = 0) -> str:
    """The subject of the nth box of "Correct what was read" for this field, in page order:
    ``course``, ``title``, ``instruction:{i}``, ``due`` or ``assigned``."""
    found = [s for s in fields_named(review_form(page), "correct:") if json.loads(s)[1] == field]
    return found[nth]


def her_name_answered(browser: TestClient, draft_id: str, page: str) -> str:
    [form] = fields_named(review_form(page), "answer:name:")
    keep(browser, draft_id, ("name", form, "hers"))
    return browser.get(f"/parent/imports/{draft_id}").text


def screenshot_review_of_eight(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The screenshot review of eight screenshots, each read as one homework card with a
    title of its own, her name answered and every card's Type kept as homework: the page
    a parent reads before saving, each card with its link to its screenshot."""
    answers = [
        (
            png(color=(30 * n, 90, 120)),
            homework_answer(cards=[homework_card(title=f"Practice {n}")]),
        )
        for n in range(1, 9)
    ]
    with here(open_settings(tmp_path)) as browser:
        draft_id, page = read_review(browser, monkeypatch, *answers)
        page = her_name_answered(browser, draft_id, page)
        for key in fields_named(review_form(page), "answer:kind:"):
            keep(browser, draft_id, ("kind", key, "HOMEWORK"))
        return browser.get(f"/parent/imports/{draft_id}").text


def split_answers() -> tuple[object, object]:
    """One assigned card read under two day headings: one row whose assigned days differ."""
    card = homework_card(footer="Due (10/9/2026)")
    monday = homework_answer(
        headings=[{"text": "Monday 10/5/2026", "y": 150, "uncertain": None}], cards=[card]
    )
    tuesday = homework_answer(
        headings=[{"text": "Tuesday 10/6/2026", "y": 150, "uncertain": None}], cards=[card]
    )
    return monday, tuesday


def followed(browser: TestClient, answer: Answer) -> str:
    """The page a press answers with: the review it renders, or the one it redirects to."""
    if answer.status_code != 303:
        return answer.text
    return browser.get(answer.headers["location"]).text


def units_on(page: str) -> list[str]:
    return [html.unescape(u) for u in re.findall(r'name="unit" value="([^"]+)"', page)]


def outside(page: str, form_id: str) -> tuple[str, list[tuple[str, str]]]:
    """A small form of the review page, by its id: its action and its fields."""
    from tests import import_review_cases

    found = re.search(
        rf'<form method="post" action="([^"]+)" id="{re.escape(form_id)}">(.*?)</form>',
        page,
        re.S,
    )
    assert found is not None, form_id
    return found.group(1), import_review_cases.small_form_fields(found.group(2))


def press_outside(browser: TestClient, page: str, form_id: str) -> Answer:
    from tests import import_review_cases

    action, fields = outside(page, form_id)
    return browser.post(
        action,
        content=import_review_cases.as_a_browser_sends(fields),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )


def checked_names(page: str) -> list[str]:
    return [html.unescape(name) for name, _ in checked_values(review_form(page))]


CLEARED_INTRO = "Your screenshots changed, so these rows' answers were cleared:"


def frozen_after_a_partial_save(browser: TestClient, monkeypatch: pytest.MonkeyPatch) -> str:
    from tests import import_review_cases

    draft_id, page = read_review(browser, monkeypatch, (RED, homework_answer()))
    page = her_name_answered(browser, draft_id, page)
    import_review_cases.send(
        browser, draft_id, import_review_cases.page_post(page, "save", tick=units_on(page)[:1])
    )
    return draft_id


ASK_NAME_AGAIN = "Your screenshots changed, so confirm again that these are her homework."


def unnamed(title: str) -> dict[str, Any]:
    """A homework list showing no student name, with one card of this title."""
    return homework_answer(
        active_student={"name": None, "uncertain": None}, cards=[homework_card(title=title)]
    )


def progress_on(browser: TestClient, draft_id: str) -> screenshot_posts.SavedProgress | None:
    student = state_of(browser).project_state.student_id()
    return screenshot_posts.progress_read(
        state_of(browser).import_drafts.snapshot(student, draft_id).progress
    )


def busy_store(error: type[Exception]) -> Callable[..., object]:
    def refuse(*_: object, **__: object) -> object:
        raise error

    return refuse


TOLD: Final = re.compile(r'<div role="status" id="told"[^>]*>(.*?)</div>', re.S)
PROBLEM: Final = re.compile(r'<div class="problem" role="status" id="said"[^>]*>(.*?)</div>', re.S)


def lines_in(found: re.Match[str] | None) -> list[str]:
    return (
        []
        if found is None
        else [html.unescape(t) for t in re.findall(r"<p[^>]*>([^<]*)</p>", found.group(1))]
    )


def opened_for_typing(
    browser: TestClient, draft_id: str, page: str, typed: Mapping[str, str]
) -> str:
    """The review after the family presses "Correct what was read" on each closed card that
    ``typed`` types into, in turn (``open_cards``): the page the typing is then made on. A box
    the page already shows opens nothing."""
    from tests import import_review_cases

    cards = import_review_cases.closed_cards(review_form(page), typed, ())
    return import_review_cases.open_cards(browser, draft_id, page, cards)


def note_card(course: str, words: str, y_top: int) -> dict[str, object]:
    return homework_card(
        badge=None,
        course=course,
        title=words,
        instruction=None,
        footer=None,
        y_top=y_top,
        y_bottom=y_top + 60,
    )


ESSAY_NOTE: Final = "Short essay due Wednesday, 250 words."
"""Religion 8's note under Monday 10/5/2026: due Wednesday 10/7, two days before its card."""
JOINED_TICK: Final = re.compile(
    r'<input type="checkbox" name="answer:joined:[^"]*" value="1"( checked)?>'
)


def essay_answer() -> dict[str, object]:
    """Religion 8's "Short essay" card, assigned Monday 10/5/2026 and due Friday 10/9, with
    the teacher's note for that day naming it."""
    card = homework_card(
        course="Religion 8",
        title="Short essay",
        instruction=None,
        footer="Due (10/9/2026)",
        y_top=200,
        y_bottom=280,
    )
    return homework_answer(cards=[card, note_card("Religion 8", ESSAY_NOTE, 300)])


def joined_field(page: str) -> str:
    [subject] = fields_named(review_form(page), "answer:joined:")
    return f"answer:joined:{subject}"


def essay_row(browser: TestClient) -> tuple[Any, set[tuple[str, str | None]], list[str]]:
    """The saved essay, its due-date claims and the words of its school instructions."""
    record = state_of(browser).project_state
    [row] = [a for a in record.all_assignments() if a.course == "Religion 8"]
    claims = {(c.asserted_value, c.seen_in) for c in record.deadline_records(row.assignment_id)}
    readable = record.school_instruction_readings([row.assignment_id]).readable
    found = readable.get(row.assignment_id)
    return row, claims, [] if found is None else [each.text for each in found.kept]


# ------------------------------------------------------------------ her week's page

READERS: Final = ("her", "a parent", "sign-in off")
HEADING: Final = '<h2 class="list-heading" id="homework" tabindex="-1">Due this week</h2>'
THAT_WEEK: Final = '<h2 class="list-heading" id="homework" tabindex="-1">Due that week</h2>'
EMPTY_WEEK: Final = "No assignments are recorded as due this week."
TODAY: Final = '<section class="panel today" id="today" tabindex="-1">'
ASSIGNED: Final = '<section class="panel assigned">'
HELP: Final = '<section class="panel help-panel" aria-labelledby="help">'
FOLD_STATE: Final = (
    '<span class="fold-state"><span class="fold-show">Show</span>'
    '<span class="fold-hide">Hide</span></span>'
)
"""What the summary of a fold of finished homework says it does: Show while it is closed,
Hide while it is open, one of the two shown at a time."""


def to_turn_in(
    store: ProjectStateStore, assignment_id: str = ESSAY_ID, step: str = "Print it"
) -> None:
    """Her word that the work is still to turn in, with this next step, over whatever she
    said before."""
    readings = store.hand_in_readings([assignment_id]).readable
    head = readings[assignment_id].head_id if assignment_id in readings else None
    store.record_hand_in(
        assignment_id, NEEDS_HAND_IN, step, None, expected_head=head, now=NOW, today=PLAN_DATE
    )


def turned_in(store: ProjectStateStore, assignment_id: str = ESSAY_ID) -> None:
    readings = store.hand_in_readings([assignment_id]).readable
    head = readings[assignment_id].head_id if assignment_id in readings else None
    store.record_hand_in(
        assignment_id, TURNED_IN, None, None, expected_head=head, now=NOW, today=PLAN_DATE
    )


def a_note(store: ProjectStateStore) -> None:
    waiting_note(store, course="Geometry", title="Questions 4-8", text="Questions 4-8, from class")


def off_the_record(store: ProjectStateStore, *names: str) -> None:
    for name in names:
        store._connection.execute("DELETE FROM assignments WHERE assignment_id = ?", (name,))
    store._connection.commit()


def an_empty_week(client: TestClient) -> None:
    store = store_of(client)
    off_the_record(store, *[item.assignment_id for item in store.all_assignments()])


# ------------------------------------------------------------------ the made-up weeks

PAST_WEEK: Final = "2026-08-10"
"""The Monday of the week before the pinned day's week."""

WEEK_PLAIN: Final = "week-canal-essay"
"""The card the presses are made on: due later in the week, with nothing said about it."""
WEEK_DUE_BEFORE_TODAY: Final = "week-map-quiz"
"""Due the day before the pinned day; the school reports it missing and it has no update."""
WEEK_DUE_TODAY: Final = "week-fractions"
"""Due on the pinned day, with Not sure said about turning it in."""
WEEK_DUE_TOMORROW: Final = "week-lab-notes"
"""Due the day after the pinned day: Not yet with a note, a school instruction, a next step."""
WEEK_TURNED_IN_NO_UPDATE: Final = "week-timeline"
"""Due later in the week, reported turned in, with no update."""
WEEK_DONE: Final = "week-spelling"
"""Due later in the week, with a Done update."""
WEEK_DATE_IN_DOUBT: Final = "week-poster"
"""The poster whose sources give different dates."""
WEEK_PARENT_SAYS_ANOTHER_DATE: Final = "week-vocabulary"
"""The vocabulary cards a family entry dates otherwise."""
WEEK_NO_DATE: Final = "week-reading-response"
"""The reading response with no date on record and nothing to turn in."""
WEEK_DUE_LATER: Final = "week-book-report"
"""Given out in the week and due after it; a parent entered it with a note."""
WEEK_DUE_LATER_DONE: Final = "week-unit-review"
"""Given out in the week and due after it, with a Done update."""

WEEK_INSTRUCTION: Final = "Label both axes of the graph."
"""The school's instruction on the lab notes."""
WEEK_PARENT_NOTE: Final = "Bring the library book on Monday."
"""The note a parent entered with the book report."""
WEEK_HER_NOTE: Final = "Stuck on question 2"
"""Her note with the Not yet update on the lab notes."""
WEEK_NEXT_STEP: Final = "Print it"
"""Her next step for turning the lab notes in."""
WEEK_UNREAD_CLAIM: Final = "end of next week"
"""What a family entry gives as the poster's date, which reads as no date."""
WEEK_DATE_IN_DOUBT_CLAIMS: Final = (
    (SourceChannel.LMS, "2026-08-20"),
    (SourceChannel.EMAIL, "2026-08-22"),
    (SourceChannel.PARENT_ENTRY, WEEK_UNREAD_CLAIM),
)
"""Every claim a source makes about the poster's date, by its channel, as it was given:
the school portal's, which is tomorrow, the school email's, and the family entry's."""


def week_homework(
    name: str, title: str, course: str, on: date | None, *, assigned: date | None = None
) -> Assignment:
    """Homework in ``course`` due on ``on``, or with no date on record."""
    made = due(name, title, on or PLAN_DATE, assigned=assigned)
    return made.model_copy(update={"course": course, "due_date": on})


ORDINARY_WEEK_ASSIGNMENTS: Final[tuple[Assignment, ...]] = (
    week_homework(WEEK_DUE_BEFORE_TODAY, "Map quiz corrections", "Geography", date(2026, 8, 18)),
    week_homework(WEEK_DUE_TODAY, "Fraction practice", "Math", date(2026, 8, 19)),
    week_homework(WEEK_DUE_TOMORROW, "Lab notes", "Science", date(2026, 8, 20)),
    week_homework(WEEK_PLAIN, "Canal essay outline", "World History", date(2026, 8, 21)),
    week_homework(WEEK_TURNED_IN_NO_UPDATE, "Timeline draft", "World History", date(2026, 8, 21)),
    week_homework(WEEK_DONE, "Spelling list 4", "English", date(2026, 8, 21)),
    week_homework(WEEK_DATE_IN_DOUBT, "Volcano poster", "Science", date(2026, 8, 21)),
    week_homework(WEEK_PARENT_SAYS_ANOTHER_DATE, "Vocabulary cards", "English", date(2026, 8, 22)),
    week_homework(WEEK_NO_DATE, "Reading response", "English", None),
    week_homework(
        WEEK_DUE_LATER,
        "Book report outline",
        "English",
        date(2026, 8, 27),
        assigned=date(2026, 8, 18),
    ).model_copy(
        update={
            "note": WEEK_PARENT_NOTE,
            "origins": {
                "record": SourceChannel.PARENT_ENTRY,
                "note": SourceChannel.PARENT_ENTRY,
            },
        }
    ),
    week_homework(
        WEEK_DUE_LATER_DONE, "Unit 2 review", "Math", date(2026, 8, 25), assigned=date(2026, 8, 17)
    ),
)
"""The ordinary week's assignments: nine the week holds and two given out in it for later."""

WEEK_ASSIGNMENTS_BY_ID: Final = {item.assignment_id: item for item in ORDINARY_WEEK_ASSIGNMENTS}
"""The ordinary week's assignments by their ids."""
WEEK_DUE_IN_IT: Final = tuple(item.assignment_id for item in ORDINARY_WEEK_ASSIGNMENTS[:9])
"""The ids of the nine assignments the ordinary week holds."""
WEEK_GIVEN_FOR_LATER: Final = (WEEK_DUE_LATER, WEEK_DUE_LATER_DONE)
"""The ids of the two assignments given out in the ordinary week for later."""

WEEK_CROWD: Final = tuple(
    due(f"crowd-{n}", f"Crowd set {n}", date(2026, 8, 20 + n % 3)) for n in range(14)
)
"""Fourteen more assignments due in the pinned week, the ones tests/test_week_order.py
crowds its week with."""


def said_about_turning_in(store: ProjectStateStore, assignment_id: str, state: HandInState) -> None:
    """What she said about turning one assignment in, with no next step and no note."""
    store.record_hand_in(
        assignment_id, state, None, None, expected_head=None, now=NOW, today=PLAN_DATE
    )


def ordinary_week(client: TestClient) -> None:
    """Wren's ordinary week on the pinned day, a Wednesday.

    Due in the week: map quiz corrections due yesterday that the school reports missing,
    with no update; fraction practice due today, with Not sure about turning it in; lab
    notes due tomorrow, Not yet with a note, an instruction from the school, and still to
    turn in with a next step; the essay and a timeline draft due Friday with no update,
    the draft reported turned in; a spelling list that is Done; a poster whose sources
    disagree, one of them naming tomorrow and one giving no date; vocabulary cards a
    family entry dates otherwise; and a reading response with no date and nothing to turn
    in. Given out this week for later: a book report a parent entered with a note, and a
    unit review that is Done.
    """
    store = store_of(client)
    an_empty_week(client)
    store.put_on_record(
        list(ORDINARY_WEEK_ASSIGNMENTS),
        {
            WEEK_DATE_IN_DOUBT: [
                record(channel, claim) for channel, claim in WEEK_DATE_IN_DOUBT_CLAIMS
            ],
            WEEK_PARENT_SAYS_ANOTHER_DATE: [record(SourceChannel.PARENT_ENTRY, "2026-08-25")],
        },
        {WEEK_DUE_BEFORE_TODAY: [school_missing(PLAN_DATE)]},
    )
    store.settle_school_instructions(
        WEEK_DUE_TOMORROW,
        [InstructionSeen(WEEK_INSTRUCTION, SourceChannel.LMS)],
        None,
        authored_by="parent",
        now=NOW,
        today=PLAN_DATE,
    )
    store.report_status(
        WEEK_DUE_TOMORROW, "not_yet", WEEK_HER_NOTE, expected_head=None, now=NOW, today=PLAN_DATE
    )
    reported(store, "done", WEEK_DONE)
    reported(store, "done", WEEK_DUE_LATER_DONE)
    said_about_turning_in(store, WEEK_DUE_TODAY, UNKNOWN)
    to_turn_in(store, WEEK_DUE_TOMORROW, WEEK_NEXT_STEP)
    turned_in(store, WEEK_TURNED_IN_NO_UPDATE)
    said_about_turning_in(store, WEEK_NO_DATE, NOT_REQUIRED)


def empty_week(client: TestClient) -> None:
    """A week with no assignment on record."""
    an_empty_week(client)


def crowded_week(client: TestClient) -> None:
    """The ordinary week with fourteen more assignments due in it and three homework
    notes."""
    ordinary_week(client)
    store = store_of(client)
    store.put_on_record(list(WEEK_CROWD), {})
    for _ in range(3):
        a_note(store)


def all_finished_week(client: TestClient) -> None:
    """The ordinary week with a Done update on every assignment of both lists."""
    ordinary_week(client)
    store = store_of(client)
    for item in ORDINARY_WEEK_ASSIGNMENTS:
        if item.assignment_id not in (WEEK_DONE, WEEK_DUE_LATER_DONE):
            reported(store, "done", item.assignment_id)


MADE_UP_WEEKS: Final[dict[str, Callable[[TestClient], None]]] = {
    "ordinary": ordinary_week,
    "empty": empty_week,
    "crowded": crowded_week,
    "all finished": all_finished_week,
}
"""The made-up weeks by name; each function puts its week on record for one client."""

PAST_WEEK_DUE: Final = "past-fractions"
"""Due in the week before the pinned day's, with no update."""
PAST_WEEK_DONE: Final = "past-spelling"
"""Due in the week before the pinned day's, with a Done update."""
PAST_WEEK_LATER: Final = "past-project"
"""Given out in the week before and due after the pinned day's week."""
PAST_WEEK_LATER_OLD: Final = "past-map"
"""Given out in the week before and due the day before the pinned day."""
PAST_WEEK_LATER_DONE: Final = "past-review"
"""Given out in the week before for later, with a Done update."""
FUTURE_WEEK_DUE: Final = "next-fractions"
"""Due in the week after the pinned day's, with no update."""
FUTURE_WEEK_DONE: Final = "next-spelling"
"""Due in the week after the pinned day's, with a Done update."""
FUTURE_WEEK_LATER: Final = "next-project"
"""Given out in the week after the pinned day's for later."""
FUTURE_WEEK_LATER_DONE: Final = "next-review"
"""Given out in the week after the pinned day's for later, with a Done update."""


def other_weeks(client: TestClient) -> None:
    """The week before the pinned day's and the week after it, each with a card, a Done
    card, work given out in it for later and a Done row of that work; the earlier week
    gave out one more that was due yesterday."""
    store = store_of(client)
    an_empty_week(client)
    store.put_on_record(
        [
            due(PAST_WEEK_DUE, "Fraction review", date(2026, 8, 12)),
            due(PAST_WEEK_DONE, "Spelling list 3", date(2026, 8, 13)),
            due(PAST_WEEK_LATER, "Bridge project", date(2026, 9, 3), assigned=date(2026, 8, 11)),
            due(PAST_WEEK_LATER_OLD, "Map labels", date(2026, 8, 18), assigned=date(2026, 8, 12)),
            due(
                PAST_WEEK_LATER_DONE, "Unit 1 review", date(2026, 9, 4), assigned=date(2026, 8, 12)
            ),
            due(FUTURE_WEEK_DUE, "Fraction quiz practice", date(2026, 8, 26)),
            due(FUTURE_WEEK_DONE, "Spelling list 5", date(2026, 8, 27)),
            due(FUTURE_WEEK_LATER, "Garden project", date(2026, 9, 2), assigned=date(2026, 8, 25)),
            due(
                FUTURE_WEEK_LATER_DONE,
                "Unit 3 review",
                date(2026, 9, 8),
                assigned=date(2026, 8, 26),
            ),
        ],
        {},
    )
    for name in (PAST_WEEK_DONE, PAST_WEEK_LATER_DONE, FUTURE_WEEK_DONE, FUTURE_WEEK_LATER_DONE):
        reported(store, "done", name)


SUNDAY_CASE_MONDAY_SET: Final = "sunday-monday-set"
"""Given out in the pinned week and due on the Monday after it."""
SUNDAY_CASE_DAY: Final = date(2026, 8, 23)
"""The Sunday that ends the pinned week."""


def a_sunday(client: TestClient) -> None:
    """The household's day set to the Sunday that ends the pinned week, with one
    assignment given out in that week and due on the Monday after it."""
    an_empty_week(client)
    store_of(client).put_on_record(
        [
            due(
                SUNDAY_CASE_MONDAY_SET,
                "Monday's set",
                date(2026, 8, 24),
                assigned=date(2026, 8, 19),
            )
        ],
        {},
    )
    with_clock(client, SetClock(SUNDAY_CASE_DAY, datetime(2026, 8, 23, 16, 0, tzinfo=UTC)))


# ------------------------------------------------------------------ reading her week's cards


def reads_as_parent(reader: str) -> bool:
    """Whether ``reader`` is the parent among the readers."""
    return reader == "a parent"


def element_from(page: str, start: int) -> str:
    """The element whose opening tag starts at ``start``, whole, found by counting the
    opening and closing tags of its own name."""
    opened = re.match(r"<(\w+)", page[start:])
    assert opened is not None, page[start : start + 40]
    tag = opened.group(1)
    depth = 0
    for found in re.finditer(rf"<{tag}\b|</{tag}>", page[start:]):
        depth += -1 if found.group(0).startswith("</") else 1
        if depth == 0:
            return page[start : start + found.end()]
    msg = f"<{tag}> at {start} never closes"
    raise AssertionError(msg)


def card_of(page: str, assignment_id: str) -> str:
    """One assignment's card, the element that carries its id, whole."""
    anchor = re.escape(str(escape(assignment_anchor(assignment_id))))
    found = re.search(rf'<\w+\b[^>]*\sid="{anchor}"[^>]*>', page)
    assert found is not None, assignment_id
    return element_from(page, found.start())


def top_folds(html: str) -> list[str]:
    """Each fold of a piece of a page that sits in no other fold of it, whole."""
    found, at = [], 0
    while (start := html.find("<details", at)) >= 0:
        fold = element_from(html, start)
        found.append(fold)
        at = start + len(fold)
    return found


def summary_of(fold: str) -> tuple[str, str]:
    """A fold's summary as (the words it shows, the name it is called by)."""
    found = re.search(r"<summary\b.*?</summary>", fold, re.S)
    assert found is not None, fold[:80]
    ((shown, name),) = control_names(found.group(0))
    return shown, name


def is_open(fold: str) -> bool:
    opening = fold[: fold.index(">") + 1]
    return re.search(r"\sopen(?=[\s>=])", opening) is not None


def update_fold(card: str, reader: str) -> str:
    """The card's one Update fold, which sits in no other fold of the card."""
    label = "Her update" if reads_as_parent(reader) else "Update"
    shown = [summary_of(fold)[0] for fold in top_folds(card)]
    assert shown.count(label) == 1, (label, shown)
    return top_folds(card)[shown.index(label)]


LIST_HEADING: Final = re.compile(r'<h2 class="list-heading"[^>]*>(.*?)</h2>', re.S)
SECTION_END: Final = re.compile(r'<h2 class="list-heading"|<section\b')
CARD_ID: Final = re.compile(r'\sid="assignment-([^"]+)"')
FINISHED_FOLD: Final = '<details class="steps reported-done"'


def section_of(page: str, heading: str) -> str:
    """One section of the week's work: from the end of its heading, an ``h2`` of the
    list-heading class with exactly these words, to the next such heading or panel."""
    found = [made for made in LIST_HEADING.finditer(page) if words(made.group(1)) == heading]
    assert len(found) == 1, (
        heading,
        [words(made.group(1)) for made in LIST_HEADING.finditer(page)],
    )
    rest = page[found[0].end() :]
    end = SECTION_END.search(rest)
    return rest if end is None else rest[: end.start()]


def finished_of(section: str) -> list[tuple[bool, str, list[str]]]:
    """Each fold of finished work in a section: whether it is open, its summary's HTML,
    and the cards inside it."""
    found = []
    for fold in top_folds(section):
        if fold.startswith(FINISHED_FOLD):
            summary = re.search(r"<summary>(.*?)</summary>", fold, re.S)
            assert summary is not None
            found.append((is_open(fold), summary.group(1), CARD_ID.findall(fold)))
    return found


def unfinished_of(section: str) -> str:
    """A section without its fold of finished work."""
    for fold in top_folds(section):
        if fold.startswith(FINISHED_FOLD):
            section = section.replace(fold, "", 1)
    return section


ASSIGNED_LATER: Final = '<h2 class="list-heading">Assigned this week, due later</h2>'
"""The heading of the work given out in the current week and due after it, whole."""


# ------------------------------------------------------------------ from a card to its details

SOURCES_LINK: Final = re.compile(
    r'<a href="([^"]+)" aria-label="See what the sources say: [^"]*">See what the sources say</a>'
)
"""The link a card carries to what the sources say: beside Check this date, or, on a card
with no warning, beside the quiet line about a family date that differs or is the only
one, or about a value that could not be read as a date."""


DETAILS_LINK: Final = re.compile(
    r'<a class="assignment-link" href="([^"]+)" aria-label="Details: [^"]*">Details</a>'
)
"""A card's link to its assignment's details."""


def evidence_of(details: str) -> str:
    """The details' section of what is on record, where each source's claim is listed."""
    return element_from(details, details.index('<section class="evidence" id="evidence"'))


def sources_address(card: str) -> str:
    """Where the card's one link to what the sources say goes, as a browser reads it."""
    found: list[str] = SOURCES_LINK.findall(card)
    (address,) = found
    return unescape(address)


def evidence_on_details(client: TestClient, address: str) -> str:
    """The evidence section of an assignment's details, read at ``address`` by whoever
    this client is signed in as."""
    answer = client.get(address, headers=PAGE_HEADERS)
    assert answer.status_code == 200, answer.text[:300]
    return evidence_of(main_of(answer.text))


def sources_behind(client: TestClient, card: str) -> str:
    """What the sources say about a card whose date is in doubt, read where the card's
    own link leads: the evidence of the assignment's details, for the same reader. The
    link names the evidence, so a browser lands on it."""
    address = sources_address(card)
    assert urlsplit(address).fragment == "evidence", address
    return evidence_on_details(client, address)


LONGEST_FOLDER_NAME: Final = 30
"""The longest test name a temporary folder keeps, as pytest cuts it."""


def refuse_other_retention(policy: str) -> None:
    """Fail the test unless pytest is set to keep every temporary folder.

    ``pyproject.toml`` sets no ``tmp_path_retention_policy``, so pytest's
    default ``all`` applies and its own ``tmp_path`` removes nothing after a
    test. The suite's ``tmp_path`` in ``tests/conftest.py`` removes nothing
    either. Under ``failed`` pytest would remove a passed test's folder, which
    the suite's fixture does not do, and ``none`` changes how many earlier runs
    pytest keeps. Rather than follow either in part, any policy but ``all``
    stops the test here and says why.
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


# ------------------------------------------------------------------ the check-in's one word


def one_word(words: str) -> str:
    """The words as the check-in's pages and her week's card write them in their markup:
    escaped as a page escapes text, with each "check-in" and "Check-in" inside
    ``<span class="one-word">...</span>``, the span that never wraps. A test that looks
    for such a sentence in a page's markup, or checks that it is absent, looks for this."""
    return re.sub(
        r"[Cc]heck-in",
        lambda found: f'<span class="one-word">{found.group(0)}</span>',
        str(escape(words)),
    )


# ------------------------------------------------------------------ the check-in's script

SCRIPT_SHA256: Final = "c6d4edf06389a41826a91e802682a8c127809e8d9f3e7ad04186bb27faa7a10b"
"""The SHA-256 of the check-in's script as served. Run its browser journeys again before
pinning a new value."""
REGEX_LITERALS: Final = ("/-/g", "/_/g")
"""Every regular-expression literal ``spaces_folded`` accepts, as exact text. Any other
slash outside a string and outside a line that is a comment alone is refused."""


def spaces_folded(code: str) -> str:
    """JavaScript code with each line's ends stripped of spaces and tabs and each run of
    them inside a line folded to one space. Text between a pair of ``'``, ``"`` or
    backticks is kept byte for byte, with a backslash escape honored, and so are a line
    that is a comment alone and each of ``REGEX_LITERALS``. Line breaks and line order
    stay. Raises ``ValueError`` for a quote with no pair on its line and for any other
    slash: nothing is guessed. Code already folded comes back as it is."""
    return "\n".join(_line_folded(line) for line in code.split("\n"))


def _line_folded(line: str) -> str:
    """One line of ``spaces_folded``."""
    bare = line.strip(" \t")
    if bare.startswith("//"):
        return bare
    kept: list[str] = []
    at = 0
    while at < len(bare):
        letter = bare[at]
        end = at + 1
        if letter in " \t":
            while bare[end] in " \t":
                end += 1
            kept.append(" ")
        elif letter in "\"'`":
            while end < len(bare) and bare[end] != letter:
                end += 2 if bare[end] == "\\" else 1
            if end >= len(bare):
                msg = f"a quote has no pair on its line: {line!r}"
                raise ValueError(msg)
            end += 1
            kept.append(bare[at:end])
        elif letter == "/":
            literal = next((text for text in REGEX_LITERALS if bare.startswith(text, at)), None)
            if literal is None or bare[at + len(literal) : at + len(literal) + 1].isalnum():
                msg = f"a slash stands outside a string and the known literals: {line!r}"
                raise ValueError(msg)
            end = at + len(literal)
            kept.append(literal)
        else:
            kept.append(letter)
        at = end
    return "".join(kept)


def line_start(text: str) -> str:
    """A line break when a pinned text starts with a line's indentation, two spaces or
    more, and nothing when it is a piece of a line. Put before the text through
    ``spaces_folded``, it holds the text to the start of a line of a folded script."""
    return "\n" if text.startswith("  ") else ""


def pinned(text: str) -> str:
    """A pinned text as it is counted in a script through ``spaces_folded``: folded the
    same way, behind ``line_start``. A block that starts a line stands only where a line
    starts, so code put before its first line on the same line is not the block."""
    return line_start(text) + spaces_folded(text)


def times_standing(whole: str, text: str) -> int:
    """How many times a text stands in a whole, counted at every place it starts. Two
    copies of a pinned text on adjacent lines share the line break between them, the end
    of the first and the start of the second, and are two."""
    return len(re.findall(f"(?={re.escape(text)})", whole))


def one_place(script: str, lines: str) -> tuple[str, str, str]:
    """The one place a script holds some whole lines of code: the text before them, the
    lines as the script writes them, and the text after, which joined are the script. The
    place is looked for in what follows the comment the file opens with. A line of the
    script is one of the lines when the two are equal through ``spaces_folded``: the
    spaces and tabs at a line's ends and the runs of them inside it are not compared, and
    code before or after the text on its line makes another line. Every line of the script
    is tried as the first, so copies on adjacent lines are each a place. Raises
    ``AssertionError`` unless the lines, each ended by its line break and none empty,
    stand in exactly one place."""
    wanted = spaces_folded(lines).split("\n")
    if wanted.pop() or not all(wanted):
        msg = f"not whole lines of code: {lines!r}"
        raise AssertionError(msg)
    head, code = script.split("\n(() => {\n", 1)
    written = code.split("\n")
    folded = spaces_folded(code).split("\n")
    starts = [
        at for at in range(len(folded) - len(wanted)) if folded[at : at + len(wanted)] == wanted
    ]
    if len(starts) != 1:
        msg = f"{lines!r} stands in {len(starts)} places"
        raise AssertionError(msg)
    start, end = starts[0], starts[0] + len(wanted)
    before = "".join(f"{line}\n" for line in written[:start])
    found = "".join(f"{line}\n" for line in written[start:end])
    return f"{head}\n(() => {{\n{before}", found, "\n".join(written[end:])
