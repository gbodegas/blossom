# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The shapes a school portal shows, and what the code does with each.

An item with no due date, an item with an assigned date as well as a due date,
a task that is minutes rather than a sitting, and a source that gives two
different dates in two places. None of these are in the fixtures yet; they are
built here so the model, the store, the checks, the prompts, the draft, and the
page are each shown to carry them.
"""

import json
import pathlib
import sqlite3
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from blossom.agent.compose import compose_draft
from blossom.agent.prompts import assignments_block, critic_brief, planner_brief
from blossom.app import create_app
from blossom.heuristic_relevance import CriticVerdict
from blossom.noticing import expect_due_date, notice_due_date, reconcile_dates
from blossom.plan_checks import PlanCheck, check_plan
from blossom.plans import DailyPlan, Deferral, PlanBlock
from blossom.reconciliation import (
    Reconciler,
    SourceChannel,
    SourceConfidence,
    SourceRecord,
    classify_confidence,
)
from blossom.routes.navigation import segment
from blossom.stores.project_state import Assignment, AssignmentKind, ProjectStateStore
from blossom.views import StudentAssignmentView
from tests.support import (
    FIXTURE_TIMEZONE,
    SAME_ORIGIN,
    card_of,
    fixture_clock,
    fixture_settings,
    sources_behind,
)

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
    assigned_on=date(2026, 8, 14),
)
SYLLABUS = Assignment(
    assignment_id="assignment-signed-syllabus",
    course="Geometry",
    title="Syllabus, signed",
    due_date=None,
    dependencies=[],
    reported_submission_status="not_started",
    kind=AssignmentKind.TASK,
)


def block(
    assignment: str, start: str, end: str, why: str = "first while she is fresh"
) -> PlanBlock:
    return PlanBlock(
        assignment_id=assignment,
        starts_at=time.fromisoformat(start),
        ends_at=time.fromisoformat(end),
        rationale=why,
    )


# -------------------------------------------------------------------- the model


def test_an_assignment_may_have_no_due_date_and_defaults_to_homework() -> None:
    plain = Assignment(
        assignment_id="a",
        course="Science",
        title="Lab report",
        due_date=None,
        dependencies=[],
        reported_submission_status="not_started",
    )

    assert plain.due_date is None
    assert plain.assigned_on is None
    assert plain.kind is AssignmentKind.HOMEWORK


def test_the_due_date_must_be_stated_even_when_it_is_absent() -> None:
    """A source says ``null`` rather than leaving the key out, so an omission is a
    schema error and not a silently undated item."""
    with_key_missing = {
        "assignment_id": "a",
        "course": "Science",
        "title": "Lab report",
        "dependencies": [],
        "reported_submission_status": "not_started",
    }

    with pytest.raises(ValidationError, match="due_date"):
        Assignment.model_validate(with_key_missing)


@pytest.mark.parametrize("name", [".", ".."])
def test_an_id_that_is_a_step_in_a_path_is_refused(name: str) -> None:
    """A browser resolves a segment of one dot or two before it sends an address, escaped
    or not, so no address could name such an assignment."""
    with pytest.raises(ValidationError, match="step in a path"):
        Assignment.model_validate({**SYLLABUS.model_dump(), "assignment_id": name})


@pytest.mark.parametrize("name", ["...", ".a", "a.", "./", "../..", "unit/../3", "%2E"])
def test_an_id_that_only_holds_dots_among_other_things_is_kept(name: str) -> None:
    kept = Assignment.model_validate({**SYLLABUS.model_dump(), "assignment_id": name})

    assert kept.assignment_id == name
    assert segment(name) not in {".", ".."}


def test_the_view_carries_the_kind_and_defaults_to_homework() -> None:
    view = StudentAssignmentView(
        assignment_id="a",
        course="Science",
        title="Lab report",
        due_date=None,
        submission_status="not_started",
        deadline_confidence=SourceConfidence.UNVERIFIED,
        source_channels=[],
        disagreement=[],
    )

    assert view.kind is AssignmentKind.HOMEWORK


# -------------------------------------------------------------------- the store


def store_with(*assignments: Assignment) -> ProjectStateStore:
    store = ProjectStateStore(sqlite3.connect(":memory:", check_same_thread=False), fixture_clock())
    store.upsert_assignments(list(assignments))
    return store


def test_the_store_keeps_every_new_field_and_an_absent_date() -> None:
    store = store_with(ESSAY, SYLLABUS)
    try:
        dated = store.due_between(PLAN_DATE, date(2026, 8, 25))
        undated = store.undated()
    finally:
        store.close()

    assert dated == [ESSAY]
    assert dated[0].assigned_on == date(2026, 8, 14)
    assert undated == [SYLLABUS]
    assert undated[0].due_date is None
    assert undated[0].kind is AssignmentKind.TASK


def test_the_week_lists_dated_work_first_and_undated_work_after() -> None:
    """An undated item cannot be placed in any week, so it is in every week."""
    store = store_with(SYLLABUS, ESSAY)
    try:
        result = store.lookup("due_this_week")
    finally:
        store.close()

    assert result is not None
    listed = [item["assignment_id"] for item in result.payload["assignments"]]
    assert listed == ["assignment-canal-essay", "assignment-signed-syllabus"]
    assert result.payload["assignments"][1]["due_date"] is None


# -------------------------------------------------------------------- the checks


def test_an_undated_assignment_must_still_be_accounted_for() -> None:
    forgotten = DailyPlan(
        plan_date=PLAN_DATE, blocks=[block("assignment-canal-essay", "16:30", "17:30")]
    )

    result = check_plan(
        forgotten, due_in_window=[ESSAY, SYLLABUS], zone=ZONE, requested_evening=PLAN_DATE
    )

    assert result.failed_checks == (PlanCheck.NOTHING_OMITTED,)
    assert "assignment-signed-syllabus" in result.as_findings()[0]


def test_a_block_on_an_undated_assignment_has_no_deadline_to_miss_and_is_flagged() -> None:
    plan = DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[
            block("assignment-canal-essay", "16:30", "17:30"),
            block("assignment-signed-syllabus", "17:30", "17:40", "five minutes with a pen"),
        ],
    )

    result = check_plan(
        plan, due_in_window=[ESSAY, SYLLABUS], zone=ZONE, requested_evening=PLAN_DATE
    )

    assert result.passed
    assert result.undated == ("assignment-signed-syllabus",)


# ------------------------------------------------------------------- the prompts


def test_the_planner_is_told_the_kind_the_assigned_date_and_an_unknown_due_date() -> None:
    text = assignments_block([ESSAY, SYLLABUS], {})

    assert 'kind="HOMEWORK"' in text
    assert 'assigned="2026-08-14"' in text
    assert 'due="2026-08-21"' in text
    assert 'kind="TASK"' in text
    assert 'due="unknown"' in text


def test_the_planner_is_told_whose_words_a_note_is() -> None:
    """A teacher's instruction and a parent's guidance are different things to plan around:
    the school's instructions that apply are put as the teacher's, and a parent's note as a
    parent's. A school note left in the old note field, marked or not, is no instruction
    anyone chose, and is not put at all."""
    parents = SYLLABUS.model_copy(
        update={"note": "Signed on Sunday.", "origins": {"note": SourceChannel.PARENT_ENTRY}}
    )
    reading = ESSAY.model_copy(update={"assignment_id": "assignment-reading"})
    left_marked = ESSAY.model_copy(
        update={
            "assignment_id": "assignment-left",
            "note": "Left in the field.",
            "origins": {"note": SourceChannel.LMS},
        }
    )
    left_unmarked = ESSAY.model_copy(
        update={"assignment_id": "assignment-left-unmarked", "note": "Left unmarked."}
    )
    text = assignments_block(
        [ESSAY, parents, reading, left_marked, left_unmarked],
        {},
        school_instructions={
            ESSAY.assignment_id: ("Cite two sources.",),
            "assignment-reading": ("Read chapter two.",),
        },
    )

    assert 'teacher_wrote="Cite two sources."' in text
    assert 'parent_wrote="Signed on Sunday."' in text
    assert 'teacher_wrote="Read chapter two."' in text
    assert text.count("parent_wrote=") == 1
    assert text.count("teacher_wrote=") == 2
    assert "Left in the field." not in text
    assert "Left unmarked." not in text


def test_the_critic_is_told_which_assignments_have_no_date() -> None:
    plan = DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[block("assignment-canal-essay", "16:30", "17:30")],
        deferred=[Deferral(assignment_id="assignment-signed-syllabus", reason="ask for the date")],
    )
    verification = check_plan(
        plan, due_in_window=[ESSAY, SYLLABUS], zone=ZONE, requested_evening=PLAN_DATE
    )

    brief = critic_brief(
        plan_date=PLAN_DATE,
        zone=ZONE.key,
        budget_minutes=150,
        assignments=[ESSAY, SYLLABUS],
        confidence={},
        support_rules=[],
        reflections=[],
        plan=plan,
        verification=verification,
    )

    assert "<undated>assignment-signed-syllabus</undated>" in str(brief[1].content)


SEEN_ON_SEPTEMBER_7 = datetime(2026, 9, 7, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("due", "values", "label", "named"),
    [
        (date(2026, 9, 8), ("2026-09-08", "2026-09-09"), True, False),
        (date(2026, 9, 10), ("2026-09-08", "2026-09-09"), True, True),
        (None, ("2026-09-08", "2026-09-09"), True, True),
        (date(2026, 9, 10), ("2026-09-08", "2026-09-08"), False, True),
        (date(2026, 9, 10), ("next week", "soon"), False, False),
    ],
    ids=[
        "a-source-gives-the-record",
        "no-source-gives-the-record",
        "no-record",
        "sources-agree-on-another-date",
        "no-source-gives-a-date",
    ],
)
def test_each_source_is_named_only_when_the_dates_they_give_contradict_the_record(
    due: date | None, values: tuple[str, str], label: bool, named: bool
) -> None:
    records = [
        SourceRecord(
            channel=channel, asserted_value=value, observed_at=SEEN_ON_SEPTEMBER_7, confidence=1
        )
        for channel, value in zip((SourceChannel.LMS, SourceChannel.EMAIL), values, strict=True)
    ]
    item = Assignment(
        assignment_id="docs-date",
        course="Science",
        title="Lab write-up",
        due_date=due,
        dependencies=[],
        reported_submission_status="not_started",
    )
    evening = date(2026, 9, 7)
    confidence = {"docs-date": classify_confidence(reconcile_dates(records))}
    noticings = [notice_due_date(expect_due_date(item), records)]
    plan = DailyPlan(plan_date=evening, blocks=[], deferred=[])
    verification = check_plan(plan, due_in_window=[item], zone=ZONE, requested_evening=evening)
    planner = planner_brief(
        plan_date=evening,
        zone=ZONE.key,
        budget_minutes=120,
        assignments=[item],
        confidence=confidence,
        support_rules=[],
        reflections=[],
        feedback=[],
        round_number=1,
        noticings=noticings,
    )
    critic = critic_brief(
        plan_date=evening,
        zone=ZONE.key,
        budget_minutes=120,
        assignments=[item],
        confidence=confidence,
        support_rules=[],
        reflections=[],
        plan=plan,
        verification=verification,
        noticings=noticings,
    )

    for brief in (planner, critic):
        text = str(brief[1].content)
        assert ("SOURCES_DISAGREE" in text) is label
        for channel, value in (("LMS", values[0]), ("EMAIL", values[1])):
            assert (f"{channel}: {value}" in text) is named


# --------------------------------------------------------------------- the draft


def test_the_draft_says_when_there_is_no_due_date() -> None:
    plan = DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[block("assignment-canal-essay", "16:30", "17:30")],
        deferred=[Deferral(assignment_id="assignment-signed-syllabus", reason="ask for the date")],
    )
    verification = check_plan(
        plan, due_in_window=[ESSAY, SYLLABUS], zone=ZONE, requested_evening=PLAN_DATE
    )

    draft = compose_draft(
        draft_id="draft:test",
        plan=plan,
        assignments=[ESSAY, SYLLABUS],
        verification=verification,
        verdict=CriticVerdict(findings=[]),
        settled=False,
    )

    assert "Syllabus, signed (Geometry, no due date on record): ask for the date" in draft.body
    assert "Dates needing clarification:" in draft.body
    assert (
        "- Syllabus, signed (Geometry, no due date on record): the date needs asking about"
        in draft.body
    )
    assert draft.body.count("Syllabus, signed (Geometry, no due date on record)") == 2, (
        "once in the deferrals, once among the dates to clarify"
    )


# -------------------------------------------------------------------- the claims


def record(channel: SourceChannel, value: str, seen_in: str | None = None) -> SourceRecord:
    return SourceRecord(
        channel=channel, asserted_value=value, observed_at=OBSERVED, confidence=0.8, seen_in=seen_in
    )


def test_a_date_one_channel_gives_and_nothing_disputes_is_no_task_for_anyone() -> None:
    """The draft lists a date for clarification only when it is missing or contested."""
    plan = DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[block("assignment-canal-essay", "16:30", "17:30")],
        deferred=[],
    )
    verification = check_plan(
        plan,
        due_in_window=[ESSAY],
        zone=ZONE,
        requested_evening=PLAN_DATE,
        confidence={"assignment-canal-essay": SourceConfidence.SINGLE_SOURCE},
    )
    assert verification.uncertain_due_dates == ("assignment-canal-essay",)

    draft = compose_draft(
        draft_id="draft:test",
        plan=plan,
        assignments=[ESSAY],
        verification=verification,
        verdict=CriticVerdict(findings=[]),
        settled=True,
        noticings=[
            notice_due_date(expect_due_date(ESSAY), [record(SourceChannel.LMS, "2026-08-21")])
        ],
        confidence={"assignment-canal-essay": SourceConfidence.SINGLE_SOURCE},
    )

    assert "Dates needing clarification:" not in draft.body
    assert "worth checking" not in draft.body


@pytest.mark.parametrize(
    "claims",
    [[], [("LMS", "Friday")]],
    ids=["no source at all", "a claim that does not read as a date"],
)
def test_a_date_only_the_record_has_is_not_a_task_either(claims: list[tuple[str, str]]) -> None:
    """Lack of corroboration alone does not call for a word with the school. The
    flag on the verification stays; the draft just does not turn it into a list."""
    plan = DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[block("assignment-canal-essay", "16:30", "17:30")],
        deferred=[],
    )
    records = [record(SourceChannel(channel), value) for channel, value in claims]
    verification = check_plan(
        plan,
        due_in_window=[ESSAY],
        zone=ZONE,
        requested_evening=PLAN_DATE,
        confidence={"assignment-canal-essay": SourceConfidence.UNVERIFIED},
    )
    assert verification.uncertain_due_dates == ("assignment-canal-essay",)

    draft = compose_draft(
        draft_id="draft:test",
        plan=plan,
        assignments=[ESSAY],
        verification=verification,
        verdict=CriticVerdict(findings=[]),
        settled=True,
        noticings=[notice_due_date(expect_due_date(ESSAY), records)],
        confidence={"assignment-canal-essay": SourceConfidence.UNVERIFIED},
    )

    assert "Dates needing clarification:" not in draft.body
    assert "Friday" not in draft.body


def test_sources_that_disagree_put_the_item_once_among_the_dates_to_clarify() -> None:
    plan = DailyPlan(
        plan_date=PLAN_DATE,
        blocks=[block("assignment-canal-essay", "16:30", "17:30")],
        deferred=[],
    )
    claims = [
        record(SourceChannel.LMS, "2026-08-21"),
        record(SourceChannel.PARENT_ENTRY, "2026-08-22"),
    ]
    draft = compose_draft(
        draft_id="draft:test",
        plan=plan,
        assignments=[ESSAY],
        verification=check_plan(
            plan, due_in_window=[ESSAY], zone=ZONE, requested_evening=PLAN_DATE
        ),
        verdict=CriticVerdict(findings=[]),
        settled=True,
        noticings=[notice_due_date(expect_due_date(ESSAY), claims)],
        confidence={"assignment-canal-essay": SourceConfidence.SOURCES_DISAGREE},
    )

    assert draft.body.count("Dates needing clarification:") == 1
    assert (
        "- Canal Era comparison essay (World History, due Aug 21): the sources give different "
        "dates: school portal: 2026-08-21; family entry: 2026-08-22"
    ) in draft.body
    assert "PARENT_ENTRY" not in draft.body


def test_two_claims_from_one_channel_are_told_apart_by_where_they_were_seen() -> None:
    header = record(SourceChannel.LMS, "2026-09-09", "day header")
    inline = record(SourceChannel.LMS, "2026-09-10", "title")

    outcome = Reconciler().reconcile([header, inline])

    assert [claim.describe() for claim in outcome.conflicting_claims] == [  # type: ignore[union-attr]
        "LMS (day header): 2026-09-09",
        "LMS (title): 2026-09-10",
    ]
    assert record(SourceChannel.PARENT_ENTRY, "2026-09-09").describe() == (
        "PARENT_ENTRY: 2026-09-09"
    )


# ---------------------------------------------------------------------- the page


def test_the_page_shows_an_undated_task_and_a_self_disagreeing_source(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "assignments.json").write_text(
        json.dumps([ESSAY.model_dump(mode="json"), SYLLABUS.model_dump(mode="json")]),
        encoding="utf-8",
    )
    (tmp_path / "deadline_sources.json").write_text(
        json.dumps(
            [
                {
                    "assignment_id": "assignment-canal-essay",
                    "channel": "LMS",
                    "asserted_value": "2026-08-21",
                    "observed_at": "2026-08-18T09:00:00+00:00",
                    "confidence": 0.8,
                    "seen_in": "day header",
                },
                {
                    "assignment_id": "assignment-canal-essay",
                    "channel": "LMS",
                    "asserted_value": "2026-08-22",
                    "observed_at": "2026-08-18T09:00:00+00:00",
                    "confidence": 0.8,
                    "seen_in": "title",
                },
            ]
        ),
        encoding="utf-8",
    )
    settings = fixture_settings(
        BLOSSOM_TODAY=PLAN_DATE.isoformat(), BLOSSOM_FIXTURE_PATH=str(tmp_path)
    )

    with TestClient(create_app(settings), headers=SAME_ORIGIN) as client:
        page = client.get("/student/due-this-week").text
        essay = card_of(page, "assignment-canal-essay")
        listed = sources_behind(client, essay)

    assert "Syllabus, signed" in page
    assert "Due date not recorded" in page
    assert "a task, not a sitting" not in page
    assert "<strong>Check this date.</strong> Sources disagree about it" in essay
    assert "school portal (day header): 2026-08-21" in listed
    assert "school portal (title): 2026-08-22" in listed


def test_the_store_lists_everything_dated_work_first_then_undated() -> None:
    store = ProjectStateStore(sqlite3.connect(":memory:", check_same_thread=False), fixture_clock())
    later = ESSAY.model_copy(update={"assignment_id": "later", "due_date": date(2026, 9, 15)})
    undated = ESSAY.model_copy(update={"assignment_id": "undated", "due_date": None})
    store.upsert_assignments([later, undated, ESSAY])

    everything = store.all_assignments()

    assert [item.assignment_id for item in everything] == [ESSAY.assignment_id, "later", "undated"]
