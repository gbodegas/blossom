# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Parent routes: review the plan she has, and start one for her when asked.

A parent is a collaborator who sets goals, corrects information and reviews
drafts, so these routes expose a queue and a checkpoint rather than a live
feed. A live feed would turn collaboration into monitoring.

The plan is hers from the moment it is made: it is on her page before anyone
here has seen it, and nothing she does with it waits for this page. What a
parent records here is a review, looks good or a change asked for, and the
review shows on her page under the plan. The pause at the gate is the same
mechanism that will one day hold a note to a teacher until a person decides;
for an evening's plan it holds only the review.

Three routes drive the plan graph. ``POST /parent/plans`` starts a run for one
evening, the same run her page starts, and reports how it ended: at the gate
with a draft, or before it with a reason. ``GET /parent/approvals`` lists the
drafts waiting for a review, read from the drafts table rather than from graph
state, because the table is the record across threads and needs no model to
read. ``POST /parent/approvals/{draft_id}`` resumes the paused run with the
review; the graph's gate node records it in saved state and the node after the
gate records it in the table.

Starting a run needs the model seam, which needs a key, and says so with a
503 when there is none. Reading the queue and deciding do not: nothing past
the gate asks a model, so a graph built without a key can still resume a
paused thread and record the decision. The graph is built inside the handler,
after the table has been consulted, because a dependency is resolved before a
handler runs: a draft that does not exist is a 404 with or without a key, and
one already decided is a 409.

Two decisions about one draft cannot both land. The handler holds the
application's decision lock from the table check through the resume, and the
table refuses a second, different decision even if a request arrives from
another process.

The page at ``/parent`` is the same three things as a form, for a person
rather than a client: a date to plan for her, the drafts waiting with their
text and two buttons, and what has been reviewed. Its two form actions call
the same functions the JSON routes call and redirect back to the page, so
there is one way to start a run and one way to review, whichever door it
comes through.

Not yet implemented: when the system notifies a parent that a deadline is at
risk, the parent needs to be able to see that the notification happened.
Without that, the visibility policy is stated but not observable.
"""

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Annotated, Any, Final

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Query, Request, Response, status
from fastapi.openapi.constants import REF_PREFIX
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from langgraph.types import Command, StateSnapshot
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from blossom.agent.retention import draft_id_of, saved_thread, unresumable_threads
from blossom.agent.runs import (
    DURABILITY,
    RunBudget,
    StaleGraphVersion,
    Unfinished,
    awaited_to_the_end,
    bounded,
    ensure_current_version,
    run_config,
    worker_to_the_end,
)
from blossom.anthropic_client import model_configured
from blossom.assignment_status import AssignmentStatus, basis_parts, statuses_for
from blossom.captures import what_remains
from blossom.clock import local_now
from blossom.dependencies import ApplicationState, get_application_state
from blossom.drafts import Decision, DraftStatus
from blossom.evening import PlanUpdates, Staleness, limit_now, plan_updates, staleness
from blossom.hand_in import NEEDS_HAND_IN
from blossom.intake import NOTE_MAX_LENGTH as ENTRY_NOTE_MAX_LENGTH
from blossom.intake import TEXT_MAX_LENGTH
from blossom.noticing import Everything, read_everything
from blossom.pairing import pair
from blossom.plan_dates import DatesNow, dates_now
from blossom.plan_reading import DoneMark, PlanReading, read_plan
from blossom.routes.check_in_parent import link as check_in_reminders_link
from blossom.routes.forms import TOKEN_MAX_LENGTH, FormRoute, fields_of
from blossom.routes.imports import screenshot_entry
from blossom.routes.navigation import (
    ADDED_NOTES_PAGE,
    ARCHIVED_NOTES_PAGE,
    EVIDENCE,
    FAMILY_PAGE,
    address,
    asked_address,
    details_href,
    instructions_review_href,
    segment,
)
from blossom.routes.runs import (
    CHECK_AGAIN,
    CHECK_ON_IT,
    CHECK_ON_THAT_REQUEST,
    COULD_NOT_START,
    COULD_NOT_START_SENTENCES,
    EVENING,
    FAMILY_PLAN_ANSWERS,
    NOT_A_FAMILY_PLAN,
    NOT_USED,
    OPENED_A_WEEK_AGO,
    PLAN_FORM_FIELDS,
    RUN_STATUS_ANSWERS,
    STORE_FAILURES,
    UNCONFIRMED,
    AlreadyPlanning,
    AnsweredAtAdmission,
    Clause,
    CouldNotStart,
    FamilyPlanRefusalView,
    FamilyPlanRequest,
    FamilyPlanRoute,
    Graphs,
    Needs,
    NewRequestRefused,
    NotSaved,
    PlanAnswer,
    PlanGraphBuilder,
    PlanRow,
    RunCheck,
    RunNotice,
    RunUnread,
    SameRun,
    Sentences,
    Unconfirmed,
    a_week_old,
    admitted,
    answered_by_its_run,
    being_made,
    calendar_date,
    ended_sentences,
    ended_without_a_plan,
    evening_named,
    evening_refused,
    expired_request,
    fact,
    fresh_plan_form,
    graph_for_a_run,
    issue_time_from,
    json_newer_plan,
    landed,
    make_plan,
    not_saved,
    not_saved_sentences,
    plan_form_from,
    plan_refusal,
    planning_sentences,
    refuse_an_empty_run,
    require_model,
    require_work,
    run_admitted,
    run_check,
    run_notice,
    run_of_the_form,
    run_of_the_request,
    run_replaced,
    run_status_view,
    saved_sentence,
    tidy_later,
    tidy_thread,
    unknown_outcome,
)
from blossom.routes.store_refusals import RECORDS_UNREAD, busy_file
from blossom.routes.student import (
    FAMILY_HELP,
    HELP_SHE_ASKED_FOR,
    REQUEST_UNREADABLE,
    UNREADABLE_COUNT,
    help_view,
    set_apart,
    subjects_named_by,
)
from blossom.settings import CALENDAR_MARGIN
from blossom.stores.drafts import (
    INTERRUPTED,
    OVERTAKEN,
    STORE_WAIT_SECONDS,
    AlreadyDecided,
    DraftRecord,
    NotPublished,
    RunState,
    StaleBasis,
    StoreBusy,
    UnknownBasis,
    WriterBusy,
)
from blossom.stores.help_requests import (
    HELP_RETENTION_DAYS,
    NOTE_MAX_LENGTH,
    AlreadyTakenUp,
    HelpRequest,
    NotARequestId,
    NotTakenUp,
    RequestClosed,
    UnreadableHelpRequest,
    UpdateFormUsed,
    UpdateTooLong,
    UpdateWithoutWords,
    WrittenUnreadable,
    kept_words,
    new_update_id,
    update_id_from,
)
from blossom.stores.project_state import (
    CHECKED,
    AlreadyChecked,
    Assignment,
    CheckConflict,
    Checked,
    CouldNotSave,
    NoteTooLong,
    Reopened,
    UnknownAssignment,
    UnknownCheck,
    normalize_note,
)
from blossom.stores.project_state import NOTE_MAX_LENGTH as CHECK_NOTE_MAX_LENGTH
from blossom.templating import answering, page_templates
from blossom.views import (
    ApprovalQueueView,
    ApprovalView,
    AssignmentUpdatesView,
    AssignmentUpdateView,
    DecisionView,
    HandInRowView,
    HandInView,
    HelpRequestView,
    NamedAssignmentView,
    NewestPlanView,
    ParentCheckpointAssignmentView,
    ParentCheckpointView,
    PlanRunView,
    ProblemView,
    RunStatusView,
    RunView,
    SchoolStatementView,
    SchoolWordsView,
    school_words,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/parent", tags=["parent"])
templates = page_templates()

State = Annotated[ApplicationState, Depends(get_application_state)]


REFRESH_REQUESTS: Final = address(FAMILY_PAGE, fragment=HELP_SHE_ASKED_FOR, refreshed="1")
"""Refresh requests: the family page read again, landing on its Help section."""

REASON_MAX_LENGTH: Final = 500
"""The most that is kept of a reason: a sentence or two she would recognize.
The form and the JSON route hold to the same number, so a reason that fits
one fits the other."""


class DecisionRequest(BaseModel):
    """What the parent decided.

    ``approved`` is strict: a JSON ``true`` or ``false`` and nothing else. The
    gate already reads only the boolean ``True``, and the default coercion here
    would have read the string ``"yes"`` as approval before the gate ever saw
    it, so the same rule is applied at the boundary.
    """

    model_config = ConfigDict(extra="forbid")

    approved: StrictBool
    reason: str | None = Field(default=None, max_length=REASON_MAX_LENGTH)


SIGNALED_SINCE: Final = (
    "She has said today is too much, and this plan was made for the full evening. "
    "Plan again before approving."
)
SIGNAL_ENDED: Final = (
    "Her signal for this evening is gone, taken back or past its week, and this plan "
    "was kept short for it. Plan again for the full evening."
)
ASSIGNMENTS_CHANGED: Final = (
    "The assignments or her updates differ from the work this plan used: the work in its "
    "window, a date, a type, a note, a status the school reports, what she reports about "
    "her part, or what a source says about a date. The plan does not cover the week as it "
    "stands. Plan again before approving."
)


def over_the_limit(minutes: int) -> str:
    """The family page's notice for a waiting plan whose blocks are over today's limit of
    ``minutes``, which is not approved as it stands."""
    return f"This plan is longer than today's {minutes}-minute limit. Plan again before approving."


PLAN_INCLUDES_DONE: Final = "This plan includes work she now reports as Done."
PLAN_WINDOW_DONE: Final = "Some work in this plan's window is now reported Done."
FAMILY_UNREADABLE_WHY: Final = (
    "The record cannot be read right now, so reviews, updates and current date information "
    "are not shown. Try again in a moment."
)
ACTIVITY_DAYS: Final = 7
"""How many household days, today included, the family page's Recent activity lists by
the day Blossom recorded each entry: today minus six days to today. Entries recorded with
a later date are listed apart below them, and older entries under Earlier activity."""
OVERVIEW_ENTRIES: Final = 10
"""The most entries of those days that Recent activity shows unless all of them are asked
for, the newest first."""
ACTIVITY_CHOICES: Final = frozenset({"all", "earlier"})
"""What the ``activity`` query can ask for: every entry of the days, or the entries older
than them. Any other value is ignored."""
CHECK_FIELDS: Final = frozenset({"basis", "expected_check_id", "note"})
AGAIN_FIELDS: Final = frozenset({"check_id", "basis"})
"""The fields each check form sends, each once. Anything else, or anything twice, is refused."""
BASIS_MAX_LENGTH: Final = 500
"""Longer than any basis the page makes: an assignment id, a report id, and a statement or two."""
CHECK_RECORDED: Final = (
    "Marked checked. This records the check here; her update and the school's report are "
    "as they were."
)
CHECK_ALREADY: Final = (
    "Already marked checked, from this device or another, so nothing was written. The note "
    "on record is the one shown."
)
CHECK_REOPENED: Final = "Open to check again. The earlier check stays in the record."
CHECK_MOVED_ON: Final = (
    "This row was marked checked or reopened from another device since this page was made. "
    "Nothing was written; the row shows what stands now."
)
CHECK_FACTS_CHANGED: Final = (
    "What this row rests on has changed since this page was made: her update, or the "
    "school's report. Nothing was written; the row shows what stands now."
)
CHECK_NOTE_TOO_LONG: Final = f"A note is at most {CHECK_NOTE_MAX_LENGTH} characters."
BAD_CHECK_FORM: Final = "The form did not arrive whole. Nothing was written."
NOT_THIS_ROWS: Final = (
    "The form does not fit this row: it names a check, or a basis, that is not this "
    "assignment's as shown. Nothing was written."
)
NOT_ON_RECORD: Final = "No assignment with that id is on record. Nothing was written."
CHECK_NOT_SAVED: Final = "The check could not be saved. Nothing was written."
CHECK_NOT_REOPENED: Final = "The check could not be reopened. Nothing was written."
NEW_DONE: Final = "her Done is a new one"
NEW_MISSING: Final = "the school's report listed is not the one checked then"
DONE_GONE: Final = "her update is not Done"
MISSING_GONE: Final = "no school channel reports it missing"
"""What can differ from the facts a check was made against, as the row says it."""
CHECK_CONFIRMATIONS: Final[dict[str, str]] = {
    "checked": CHECK_RECORDED,
    "checked_already": CHECK_ALREADY,
    "reopened": CHECK_REOPENED,
}
"""What the address says happened to a row's check, and the sentence the row shows for it:
the server chooses which, the address only carries the choice."""
PLAN_INTERRUPTED: Final = ended_without_a_plan(INTERRUPTED, parent=True)
"""What the family's plan form says of a run that failed on the way: a plan Blossom couldn't
finish, as the record keeps it, in a parent's words."""
FAMILY_NOT_SHOWN: Final = "Family review can't be shown right now."
"""The line the family page's stand-in adds after a refusal's own words when the family
page can't be read."""
HELP_STEP_NOT_SAVED: Final = (
    "That could not be saved, and nothing was changed. Your reply is below. Try again."
)
STEP_NOT_SAVED: Final = "That could not be saved, and nothing was changed. Try again."
"""What a parent's move on her request the file refused says, with and without words: the
store rolls back a write it could not finish, a refused commit included."""
ALREADY_TAKEN_UP: Final = (
    "This request was already taken up. Your words weren't added; they're below in Add an update."
)
CLOSED_BEFORE_UPDATE: Final = "This request was closed before your update was added."
ALREADY_CLOSED: Final = "This request is already closed."
FORM_ADDED_OTHER_WORDS: Final = (
    "This page already sent a different update. Your new message wasn't added. It is below in "
    "Add an update."
)
NOT_TAKEN_UP_YET: Final = (
    "Choose I can help before adding an update. Your message wasn't added and is kept below."
)
UPDATE_NEEDS_WORDS: Final = "Enter a message before adding an update."
"""What a move on her request says when the request's state or the form refuses it. Each
writes nothing, and the family page keeps the words as typed."""
WORDS_BELOW: Final = frozenset({ALREADY_TAKEN_UP, FORM_ADDED_OTHER_WORDS, NOT_TAKEN_UP_YET})
"""The refusals that say the words are below, in the request's own box, with a way to it."""
WITHOUT_THE_PAGE: Final[dict[str, str]] = {
    CHECK_MOVED_ON: (
        "This row was marked checked or reopened from another device since this page was made. "
        "Nothing was written."
    ),
    CHECK_FACTS_CHANGED: (
        "What this row rests on has changed since this page was made: her update, or the "
        "school's report. Nothing was written."
    ),
    CHECK_NOTE_TOO_LONG: (
        f"Nothing was written, because the note is longer than {CHECK_NOTE_MAX_LENGTH} characters."
    ),
    ALREADY_TAKEN_UP: "This request was already taken up. Your words weren't added.",
    FORM_ADDED_OTHER_WORDS: (
        "This page already sent a different update. Your new message wasn't added."
    ),
    NOT_TAKEN_UP_YET: "Choose I can help before adding an update. Your message wasn't added.",
}
"""Each refusal written for the family page, as it reads where that page is not shown: on its
stand-in, and in a JSON answer, which names no place on a page. Any other refusal reads the
same in every place."""


@dataclass(frozen=True)
class FamilyKept:
    """What a parent typed into a refused form, shown on the family page's stand-in to copy:
    a check's note, a reply to her request, or the reason for a decision."""

    note: str = ""
    reply: str = ""
    reason: str = ""


@dataclass(frozen=True)
class HelpReplyKept:
    """Words for her request that a refused press sends back to the family page as typed: the
    request they were for, the words, whether the words are what was refused, and whether
    the refusal says they are below, in the request's own box."""

    request_id: str
    reply: str
    at_reply: bool = False
    below: bool = False


@dataclass(frozen=True)
class ReasonKept:
    """A note about a plan that a refused decision sends back to the family page as typed:
    the plan it was for, the words, whether the words are what was refused, and whether
    Looks good was refused because the plan went stale, so the problem leads to its box."""

    draft_id: str
    reason: str
    at_reason: bool = False
    stale: bool = False


@dataclass(frozen=True)
class ActivityEntry:
    """One entry of Recent activity: her latest event on an assignment (``update``), a
    family check that stands (``check``), or her latest word on turning it in (``hand_in``),
    with the household day and the moment Blossom recorded it. ``row`` is the assignment's
    row for the first two and ``hand_in`` the hand-in row for the third. ``plain`` is true
    when the row that holds the entry's fact is in a list of its own (the row worth checking
    together, a school report, a record that can't be read, or a card still to turn in): the
    entry is then a plain row that links to it, with no id and no form."""

    kind: str
    day: date
    at: datetime
    assignment_id: str
    row: AssignmentUpdateView | None = None
    hand_in: HandInRowView | None = None
    plain: bool = False


@dataclass(frozen=True)
class RecentActivity:
    """The family page's Recent activity, from the page's one reading.

    ``still_to_turn_in``, ``school`` and the two unreadable lists are Still open: rows shown
    whatever their age, outside the bound. ``entries`` are the events of the days from
    ``first_day`` to today, the newest first, an event of a Still open row or of a row
    worth checking together among them as a plain entry; ``shown`` is what the page lists
    of them, the ten newest unless all are asked for or a row the page names is an entry
    past the ten. ``later`` is every event recorded with a day after today, the newest
    first, always listed, apart from the days and outside the ten and their counts.
    ``earlier`` is every older event, the newest first,
    listed when asked for or when a row the page names is an entry among them. ``unread``
    is whether her updates, the family's checks or her hand-in records can't be read for
    some assignment, so the page never says the days hold nothing."""

    first_day: date
    span: str
    still_to_turn_in: list[HandInRowView]
    school: list[AssignmentUpdateView]
    unreadable: list[AssignmentUpdateView]
    hand_ins_unreadable: list[HandInRowView]
    entries: list[ActivityEntry]
    shown: list[ActivityEntry]
    later: list[ActivityEntry]
    earlier: list[ActivityEntry]
    earlier_shown: bool
    checking: frozenset[str] = frozenset()
    """The assignments worth checking together, whose rows are above this section."""
    unread: bool = False

    @property
    def rows_listed(self) -> list[ActivityEntry]:
        """The entries the page lists that are rows themselves, the plain ones left out."""
        listed = [*self.shown, *self.later, *(self.earlier if self.earlier_shown else [])]
        return [entry for entry in listed if not entry.plain]

    @property
    def update_ids(self) -> frozenset[str]:
        """The assignments with a row of their own on the page, which a hand-in row of the
        same assignment leaves its plain id to, so no id is on the page twice."""
        return frozenset(
            {
                *self.checking,
                *(entry.assignment_id for entry in self.rows_listed if entry.row is not None),
                *(item.assignment_id for item in (*self.school, *self.unreadable)),
            }
        )

    @property
    def listed_ids(self) -> frozenset[str]:
        """Every assignment with a row of any kind on the page, a hand-in row included."""
        return self.update_ids | {
            *(row.assignment_id for row in (*self.still_to_turn_in, *self.hand_ins_unreadable)),
            *(entry.assignment_id for entry in self.rows_listed),
        }


def span_said(first: date, last: date) -> str:
    """Two days as the family page says a span: "August 13 to 19" in one month, "November 28
    to December 4" across two, and each with its year across two years."""
    if first.year != last.year:
        return f"{first:%B} {first.day}, {first.year} to {last:%B} {last.day}, {last.year}"
    if first.month != last.month:
        return f"{first:%B} {first.day} to {last:%B} {last.day}"
    return f"{first:%B} {first.day} to {last.day}"


def card_href(prefix: str, ident: str) -> str:
    """A link to a card on the family page, from the same page: the card's id is the prefix
    and the id as it is, and the link escapes the id as one segment, as a row's link does."""
    return f"#{prefix}{segment(ident)}"


@dataclass(frozen=True)
class CheckState:
    """What one row of the assignment updates shows beyond the record: what a check form did,
    a problem with it, which field the problem is about, and the note typed, kept."""

    assignment_id: str
    said: str | None = None
    problem: str | None = None
    field: str | None = None
    note: str = ""


def stale_reason(
    state: ApplicationState,
    record: DraftRecord,
    *,
    today: date | None = None,
    everything: Everything | None = None,
) -> str | None:
    """Why a waiting draft has stopped fitting the evening, or ``None`` while it fits.

    A draft is made for the evening as she had described it when the run
    read it. When her signal as it stands is not that one, or its blocks as
    saved are over the limit set now, the plan on the page is not the plan the
    checks held to the current budget, so it is not approved as it stands.
    Neither message about her signal says which came first: her signal can
    change while a run is still on its way to the draft, so the pages say
    only that the two do not match.
    Refusing it is still allowed; refusing never sends anything. Only a
    waiting draft can be stale: a decided one is a record of what was decided,
    and is not measured against the evening again.

    A signal that is gone was either taken back or aged out of the store, and
    the store does not say which, so the message names both rather than
    putting an action on her that she may not have taken. A draft for an
    evening that has passed is never stale: it cannot be planned again, since
    the pages refuse a past evening, and it reaches no page of hers, so there
    is nothing a fresh plan would put right. ``everything`` is the record as
    the caller's page read it, which the week is measured from; left out,
    the record is read when the week is reached.
    """
    today = state.clock.today() if today is None else today
    if not record.waiting or record.plan_date < today:
        return None
    match staleness(
        state.workload_signals,
        record,
        state.project_state,
        settings=state.settings,
        zone=state.clock.zone,
        today=today,
        everything=everything,
    ):
        case Staleness.SIGNALED_SINCE:
            return SIGNALED_SINCE
        case Staleness.SIGNAL_ENDED:
            return SIGNAL_ENDED
        case Staleness.OVER_THE_LIMIT:
            return over_the_limit(limit_now(record, state.settings))
        case Staleness.ASSIGNMENTS_CHANGED:
            return ASSIGNMENTS_CHANGED
        case None:
            return None


def is_current(record: DraftRecord, today: date, latest: DraftRecord | None) -> bool:
    """Whether ``record`` is today's working plan: the last draft published for today that
    no later one displaced, whatever was decided about it. Never the newest by a clock,
    a decision, or a title; an earlier plan for today is history, and so is every plan
    for another day."""
    return latest is not None and record.plan_date == today and latest.draft_id == record.draft_id


def done_in(
    found: PlanUpdates | None,
) -> tuple[str, list[NamedAssignmentView]] | None:
    """That today's plan includes work she reports as done as things stand, and which work.

    Said only for the plan her page shows as today's, whatever was decided
    about it: earlier plans are history and get no notice from an update
    made today, and a plan a later one took the place of is one of those;
    for those nothing was read and ``found`` is ``None``. What is compared
    is the plan's ids and her updates as they stand, never the time of
    either.
    """
    if found is None or found.done is None:
        return None
    if not found.done.known:
        return PLAN_WINDOW_DONE, []
    return PLAN_INCLUDES_DONE, [
        NamedAssignmentView(assignment_id=name, title=title) for name, title in found.done.named
    ]


@dataclass(frozen=True)
class PlanRead:
    """One plan read once for the family page: the parent's view of it, and how the page
    shows it."""

    view: ApprovalView
    reading: PlanReading


def read_a_plan(
    state: ApplicationState,
    record: DraftRecord,
    *,
    current: bool,
    everything: Everything | None = None,
    today: date | None = None,
    dates: DatesNow | None = None,
) -> PlanRead:
    """A draft as the parent sees it, whether it still fits the evening, and its reading.

    The notice, the stale state, and the marks beside the rows come from
    one reading of the record, ``everything``, so a report landing between
    them cannot leave them at odds and her reports are read once for all
    three. The family page reads it once for every plan it shows and for
    the assignment updates below them; a caller with one plan leaves it out,
    and the record is read here when today's working plan or a waiting one
    needs it. Her updates are shown only for today's working plan; any
    other plan is history, read with no updates at all, and takes from the
    reading only which ids are on record. ``today`` is the household day
    the caller's page read, once, so which plan is current and whether a
    plan has passed are about the same day. ``dates`` is what stands about
    the dates in the same reading, handed in for a plan in force for its
    evening, today's or a later one's, whatever was decided about it.
    """
    store = state.project_state
    with store.exclusively():
        if everything is None and (current or record.waiting):
            everything = read_everything(store, store, also=record.plan_assignment_ids or ())
        updates = plan_updates(store, record, everything=everything) if current else None
        included = done_in(updates)
        stale = stale_reason(state, record, today=today, everything=everything)
    marks = (
        {}
        if updates is None
        else {
            name: DoneMark(reported_on=found.reported_on, restored_on=found.restored_on)
            for name, found in updates.statuses.items()
            if not found.needs_homework and found.reported_on is not None
        }
    )
    unread = frozenset() if updates is None else updates.unread
    view = ApprovalView.from_record(
        record,
        stale=stale,
        reported_done=None if included is None else included[0],
        reported_done_work=[] if included is None else included[1],
    )
    reading = read_plan(
        record,
        reader="family",
        current=current,
        link_for=lambda name: details_href(name, return_to="family", plan_id=record.draft_id),
        evidence_for=lambda name: details_href(
            name, fragment=EVIDENCE, return_to="family", plan_id=record.draft_id
        ),
        on_record=None if everything is None else everything.ids,
        done=marks,
        unread=unread,
        now=dates,
    )
    return PlanRead(view=view, reading=reading)


def approval_view(state: ApplicationState, record: DraftRecord) -> ApprovalView:
    """A draft as the parent sees it, with whether it still fits the evening."""
    today = state.clock.today()
    current = is_current(record, today, state.drafts.latest_for(today))
    return read_a_plan(state, record, current=current, today=today).view


def passed(evening: date) -> Sentences:
    """Why a plan for a past evening is refused: no page of hers would ever show it."""
    return (
        f"The evening of {evening.isoformat()} has passed.",
        "Plans are for today or a later evening.",
    )


def beyond(evening: date) -> Sentences:
    """Why a plan for an evening past the calendar's edge is refused: its week cannot be read."""
    return (
        f"The evening of {evening.isoformat()} is past the edge of the calendar.",
        f"Plans reach no later than {(date.max - CALENDAR_MARGIN).isoformat()}.",
    )


COULD_NOT_START_FOR_A_PARENT: Final = f"{COULD_NOT_START} {saved_sentence(parent=True)}"
"""What the family's JSON route answers, 503, when a run couldn't start."""


async def family_press_answered(
    error: Exception, state: ApplicationState, evening: date, run_id: str, budget: RunBudget
) -> PlanRunView | JSONResponse:
    """What the family's JSON route answers when a step from the graph's build to the end of
    the run raises ``error``, or when admission answers the press: an answer the error names,
    the error itself when it is one, and otherwise the run's record, interrupted."""
    try:
        raise error
    except SameRun as same:
        return await answered_by_its_run(state, same.run, evening, FamilyPlanRefusalView)
    except StaleBasis:
        return plan_refusal(json_newer_plan(evening, FamilyPlanRefusalView))
    except UnknownBasis:
        return plan_refusal(NOT_A_FAMILY_PLAN)
    except AlreadyPlanning as planning:
        raise AlreadyPlanning(planning.run, parent=True) from None
    except NotSaved as refused:
        raise HTTPException(
            refused.status_code, detail=not_saved(parent=True, kept=refused.kept)
        ) from None
    except CouldNotStart as stopped:
        raise HTTPException(stopped.status_code, detail=COULD_NOT_START_FOR_A_PARENT) from None
    except Unconfirmed as unconfirmed:
        return JSONResponse(
            unconfirmed.view().model_dump(mode="json"), status_code=status.HTTP_202_ACCEPTED
        )
    except HTTPException:
        raise
    except Exception:
        # The run's record, interrupted, like any run that ended without a plan. A run that
        # was admitted has been ended interrupted; a failure before admission left no run.
        logger.exception("the plan for %s failed on the way", evening)
        return PlanRunView(
            thread_id=run_id,
            plan_date=evening,
            outcome=INTERRUPTED,
            draft_id=None,
            waiting=False,
            steps=list(budget.steps),
        )


async def start_plan(
    request: Annotated[FamilyPlanRequest, Body()], state: State, graphs: Graphs
) -> PlanRunView | JSONResponse:
    """Run the plan graph for one evening, once for each request, up to the gate or to the
    reason it stopped.

    The caller makes two values for each request: run_id, a new id of 32 lowercase
    hexadecimal characters such as uuid.uuid4().hex, and issued_at, the moment the request
    is made, in ISO 8601 with its offset. plan_date is the evening to plan, YYYY-MM-DD, and
    newest_plan is the draft_id newest_plans in GET /parent/approvals lists for that evening,
    or an empty string when it lists none. A retry sends the same run_id and issued_at; a new
    request gets new ones.

    A run_id already used answers its run as it stands now, 200, at any age, or, for another
    evening, used_for_another_evening, 409. A new request made a week or more ago is expired,
    409; one for an evening that has passed is passed, 409, and one past the edge of the
    calendar is beyond_calendar, 409, each naming today; one whose newest_plan is behind the
    evening's newest plan is newer_plan, 409. When the record can't be read in time to say
    whether the run_id is used, a request that ends before admission has read the run_id again
    and given its answer is a 503 instead, since its run may exist: one refused by the first
    three refusals or for an evening with nothing left to plan, and one stopped on the way by a
    week that couldn't be read, no model key, a graph that couldn't be built, an admission that
    failed, ran late or couldn't commit, or any other failure. A body that decodes but isn't a
    plan request is not_valid, 422, the route's only 422: plan_date must be written YYYY-MM-DD,
    and a nonempty newest_plan must name a published plan for that evening. One the framework
    can't decode at all is its 400. None of these starts a run, though an admission that ran
    late can still record one, which refuses presses until its deadline.

    An evening with nothing left to plan is a 409, before and after the run: a report of hers
    can land between the question and the run's reading, and such a run made no plan. Any
    other run that ended without a plan is answered 201 with its record, since the page lists
    those, a run that ended on a date problem before any model was asked, or one that failed
    on the way, included. A request while the household's run is still running is a 409
    naming it, in a parent's words; a plan whose saving couldn't be confirmed in time is a 202
    with its run's id; and a plan not saved or a run that couldn't start is a 503 that says
    her updates are saved.
    """
    budget = graphs.budget()
    now = state.real_clock.now()
    evening = calendar_date(request.plan_date)
    if evening is None:
        return plan_refusal(NOT_A_FAMILY_PLAN)
    issued_at = issue_time_from(request.issued_at, now)
    if issued_at is None:
        return plan_refusal(NOT_A_FAMILY_PLAN)
    today = state.clock.today()
    run_id = request.run_id
    # A run_id already used is answered by its run, whatever its age or the evening's.
    try:
        found, unread = await run_of_the_request(state, run_id), False
    except RunUnread:
        found, unread = None, True
    if found is not None:
        return await answered_by_its_run(state, found, evening, FamilyPlanRefusalView)
    checking = admitting = False
    try:
        # Up to admission's own read of the run_id. With the lookup unread, every way out of
        # here but an answer admission gives after that read leaves the outcome unknown.
        refused = (
            a_week_old(FamilyPlanRefusalView)
            if expired_request(issued_at, now)
            else evening_refused("passed", passed(evening), today)
            if evening < today
            else evening_refused("beyond_calendar", beyond(evening), today)
            if evening > date.max - CALENDAR_MARGIN
            else None
        )
        if refused is not None:
            raise NewRequestRefused(refused)
        checking = True
        await require_work(state, evening, budget)
        require_model(graphs)
        admitting = True
        graph = graph_for_a_run(graphs)
        await admitted(state, run_id, evening, budget, request.newest_plan)
    except AnsweredAtAdmission as answered:
        return await family_press_answered(answered.answer, state, evening, run_id, budget)
    except Exception as error:
        if unread:
            raise unknown_outcome(error) from None
        if isinstance(error, NewRequestRefused):
            return plan_refusal(error.refusal)
        if admitting:
            return await family_press_answered(error, state, evening, run_id, budget)
        if checking and isinstance(error, CouldNotStart):
            raise HTTPException(error.status_code, detail=COULD_NOT_START_FOR_A_PARENT) from None
        # The checks' other failures reach the framework.
        raise
    try:
        made = await run_admitted(graph, evening, state, budget, run_id)
    except Exception as error:
        return await family_press_answered(error, state, evening, run_id, budget)
    refuse_an_empty_run(made.view)
    return made.view


router.add_api_route(
    "/plans",
    start_plan,
    methods=["POST"],
    response_model=PlanRunView,
    status_code=status.HTTP_201_CREATED,
    responses=FAMILY_PLAN_ANSWERS,
    route_class_override=FamilyPlanRoute,
)


@router.get("/plans/runs/{run_id}", response_model=RunStatusView, responses=RUN_STATUS_ANSWERS)
async def plan_run(run_id: str, state: State) -> RunStatusView:
    """Where one planning run stands, after ending any run past its deadline."""
    return await run_status_view(state, run_id)


@router.get("/approvals", response_model=ApprovalQueueView)
def approvals(state: State) -> ApprovalQueueView:
    """Every draft waiting for a decision, oldest first, and the newest plan of each evening
    from today on that has one, which a request for that evening names as newest_plan. Needs
    no model to read."""
    waiting, newest = state.drafts.queue_from(state.clock.today())
    return ApprovalQueueView(
        generated_at=state.clock.now(),
        waiting=[approval_view(state, record) for record in waiting],
        newest_plans=[
            NewestPlanView(plan_date=evening, draft_id=draft_id) for evening, draft_id in newest
        ],
    )


@router.get("/approvals/{draft_id}", response_model=ApprovalView)
def approval(draft_id: str, state: State) -> ApprovalView:
    """One draft, waiting or decided, as the table records it."""
    record = state.drafts.get(draft_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"no draft {draft_id!r}")
    return approval_view(state, record)


@router.post("/approvals/{draft_id}", response_model=DecisionView)
async def decide(
    draft_id: str, request: DecisionRequest, state: State, graphs: Graphs
) -> DecisionView:
    """Resume the paused run with the decision, and report what was recorded."""
    return await decide_draft(state, graphs.build, draft_id, request)


def unresumable(plan_date: date, today: date) -> str:
    """What a decision on a published plan answers, 409, when its saved review step is
    missing or was written by another version of the graph, so nothing can resume it: why,
    and what becomes of the plan, which stays on her page only for today's evening."""
    then = (
        "It stays on her page until a new plan replaces it, and closes as expired two weeks "
        "after its evening."
        if plan_date == today
        else "It closes as expired two weeks after its evening."
    )
    return (
        "This plan can't be approved or refused here, because Blossom can't finish its saved "
        f"review step. {then}"
    )


RECORD_TOO_SLOW: Final = "The record couldn't be read in time. Try again in a moment."


async def read_for_the_decision[T](call: Callable[[], T]) -> T:
    """What ``call`` returns, read on a worker thread for at most the store's wait, so the
    server goes on answering while the decision lock is held; 503 past it."""
    try:
        return await bounded(call, STORE_WAIT_SECONDS)
    except Unfinished as error:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=RECORD_TOO_SLOW) from error


DECISION_STORE_FAILURES: Final = (sqlite3.Error, StoreBusy, WriterBusy)
"""The failures of a store that a decision from the family page is answered for."""


@dataclass
class DecisionTrace:
    """How far a decision from the family page went, for its answer when a store fails: whether
    its write began, whether that write finished a decision the thread held, whether it
    returned and its record was read back, and, after a write that raised, the record as read
    once more, or the kind of failure that left it unread."""

    began: bool = False
    resumed: bool = False
    returned: bool = False
    read_back: bool = False
    record: DraftRecord | None = None
    unread: str | None = None


async def read_again(state: ApplicationState, draft_id: str, trace: DecisionTrace) -> None:
    """The draft's record read once more into ``trace``, within the store's wait, after the
    decision's write raised a store's failure. A read the store refuses, or one that runs past
    the wait, leaves it unread. Any other failure isn't caught here."""
    try:
        trace.record = await bounded(partial(state.drafts.get, draft_id), STORE_WAIT_SECONDS)
    except (Unfinished, *DECISION_STORE_FAILURES) as error:
        trace.unread = type(error).__name__


class PlanGoneStale(HTTPException):
    """Looks good refused for a waiting plan that has stopped fitting the evening: 409, with
    the words that say why."""

    def __init__(self, stale: str) -> None:
        super().__init__(status.HTTP_409_CONFLICT, detail=stale)


async def review_the_gate_left(
    state: ApplicationState, record: DraftRecord, snapshot: StateSnapshot
) -> tuple[Decision, str | None] | None:
    """The review the thread's approval gate finished and saved while the checkpoint after
    the gate was never saved, its decision and its reason, and ``None`` for any other thread.

    A thread with no next step is not enough. The one task left must be the gate, finished
    without an error; the draft it wrote must be this record's; and the saved thread, read
    as the sweep reads it (``saved_thread``), must hold a review the gate saved, on the
    checkpoint this snapshot describes. That reader accepts only a task whose writes are
    just a finished gate's, and the decision and reason it read are the ones returned.
    A decision in the checkpoint's own values is not this case and is left as it is.
    """
    if snapshot.next != ():
        return None
    if [(task.name, task.error) for task in snapshot.tasks] != [("require_human_approval", None)]:
        return None
    if draft_id_of(snapshot.values.get("draft")) != record.draft_id:
        return None
    saved = await saved_thread(state.checkpointer, record.thread_id)
    described = snapshot.config.get("configurable", {}).get("checkpoint_id")
    if saved is None or not saved.gate_saved or saved.checkpoint_id != described:
        return None
    return saved.held


async def decide_draft(
    state: ApplicationState,
    build: PlanGraphBuilder,
    draft_id: str,
    request: DecisionRequest,
    *,
    trace: DecisionTrace | None = None,
) -> DecisionView:
    """The decision, from the table check to its write, under one lock.

    The table is read first, so an unknown, already decided or unpublished draft
    is refused without a graph and therefore without a key. The graph is built
    only after that, and asked whether the thread is still waiting at the gate
    and was written by this version, since the table can say a draft waits while
    the thread has moved on; one that can't be resumed is refused with
    ``unresumable``'s words. The lock spans the whole sequence: two requests about one
    draft cannot both see it waiting, and the table's own refusal covers a
    second process. Every read of the record runs on a worker thread.

    A thread past the gate with its record unwritten is a review that reached
    the thread and then failed to land in the table. So is a thread whose gate
    saved its review while the checkpoint after the gate was never saved
    (``review_the_gate_left``). Either is finished with the
    decision the thread holds rather than given a new one, whatever the request
    says and whatever the evening's signal says now, since the review was
    checked against the evening when it was given; a request that disagrees
    with what stood is told so. The first is finished by resuming the thread.
    The second is not resumed: the decision and reason read from the gate's
    writes are sent to the table from here, as the sweep sends them, so what is
    recorded is what was read.

    ``trace``, which only the family page passes, is marked as the decision goes.
    When the decision's write raises a store's failure, the record is read once more
    for it, once every write the press started has ended and still under the lock,
    and the failure is then raised as it was. Without one, nothing more is read.
    """
    async with state.decision_lock:
        record = await read_for_the_decision(partial(state.drafts.get, draft_id))
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"no draft {draft_id!r}")
        if not record.waiting:
            if record.decision == "superseded":
                # Nothing can resume a superseded draft's thread, and a settle this process
                # stopped waiting for may have left it; it goes without a wait.
                tidy_later(record.thread_id, state)
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=f"draft {draft_id!r} was already {record.decision}",
            )
        if not record.published:
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail=f"draft {draft_id!r} is not on the pages"
            )
        graph = build()
        config = run_config(record.thread_id, callbacks=[state.tracer])
        snapshot = await graph.aget_state(config)
        resume: Command[Any] | None
        held: tuple[Decision, str | None] | None = None
        if snapshot.next == ("require_human_approval",):
            stale = await read_for_the_decision(partial(stale_reason, state, record))
            if request.approved and stale is not None:
                raise PlanGoneStale(stale)
            resume = Command(resume={"approved": request.approved, "reason": request.reason})
        elif snapshot.next == ("record_decision",):
            resume = None
        else:
            held = await review_the_gate_left(state, record, snapshot)
            if held is None:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    detail=unresumable(record.plan_date, state.clock.today()),
                )
            resume = None
        try:
            ensure_current_version(snapshot)
        except StaleGraphVersion as error:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail=unresumable(record.plan_date, state.clock.today()),
            ) from error
        if trace is not None:
            trace.began, trace.resumed = True, resume is None
        try:
            if held is None:
                await awaited_to_the_end(
                    graph.ainvoke(resume, config=config, durability=DURABILITY)
                )
            else:
                decision, reason = held
                approved = decision == "approved"
                await worker_to_the_end(
                    partial(
                        state.drafts.record_decision,
                        draft_id,
                        status=DraftStatus.APPROVED_FOR_MANUAL_SEND
                        if approved
                        else DraftStatus.DRAFT,
                        decision=decision,
                        reason=reason,
                    )
                )
        except (AlreadyDecided, NotPublished) as error:
            # The review reached the thread, so the gate is passed and the
            # thread cannot pause again, and the table refused because the
            # draft was closed meanwhile: a later plan published from another
            # process, or from a settle this process stopped waiting for. Nothing
            # can resume the thread, so it goes, and a thread that cannot be
            # cleared now is left to the sweep.
            await tidy_thread(record.thread_id, state)
            raise HTTPException(status.HTTP_409_CONFLICT, detail=str(error)) from error
        except DECISION_STORE_FAILURES:
            # The write may have landed or not, and the thread may hold the decision for
            # the sweep or the next press: only the record, read once more, can tell.
            if trace is not None:
                await read_again(state, draft_id, trace)
            raise
        if trace is not None:
            trace.returned = True
        decided = await read_for_the_decision(partial(state.drafts.get, draft_id))
        if trace is not None:
            trace.read_back = True
        if held is None or (decided is not None and not decided.waiting):
            # The decision is in the table; the loop is over and its state is cleared. A
            # review the gate saved is kept while the row read back shows no decision.
            await tidy_thread(record.thread_id, state)
    if decided is None or decided.waiting:
        did = "the run resumed" if held is None else "the review the gate saved was sent"
        msg = f"{did} but no decision was recorded for {draft_id!r}"
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=msg)
    if resume is None and (
        (decided.decision == "approved") != request.approved or decided.reason != request.reason
    ):
        # The review that reached the thread first stands, words and all, as
        # it would had it been recorded at once; a request that differs in
        # either is told so rather than reported as its own success.
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"draft {draft_id!r} was already {decided.decision}"
        )
    return DecisionView.from_record(decided)


@router.get("/checkpoint", response_model=ParentCheckpointView)
def checkpoint(state: State) -> ParentCheckpointView:
    """Return the parent checkpoint as a fixed placeholder response."""
    return ParentCheckpointView(
        checkpoint_at=state.clock.now(),
        assignments=[
            ParentCheckpointAssignmentView(
                course="World History",
                title="Canal Era comparison essay",
                aggregate_status="in_progress",
                has_schedule_conflict=True,
            )
        ],
    )


# ------------------------------------------------------------ requests for help


class HelpStep(BaseModel):
    """A parent's move on a request, with words if any, and the id of the form that sends it.
    Without an id, every call moves as a form of its own, so retrying one isn't safe. The words
    are held to the cap as the store keeps them, as the family page's are."""

    model_config = ConfigDict(extra="forbid")

    response: str | None = None
    update_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


def reply_too_long(length: int) -> str:
    """What both routes say of a parent's words past the cap, counted as they would be kept."""
    return f"A reply is at most {NOTE_MAX_LENGTH} characters; this one is {length}."


def move_request(
    state: ApplicationState,
    request_id: str,
    step: str,
    response: str | None,
    update_id: str | None = None,
) -> HelpRequest:
    """Take a request up, add an update to it, or close it. Words past the cap are 422 before
    anything is read; then an unknown request is 404, an update with no words 422, a move its
    state or its form refuses 409, and one on a request read as unreadable before anything is
    written 500. Any other step is 422."""
    store = state.help_requests
    try:
        if step == "accept":
            return store.accept(request_id, response, update_id=update_id)
        if step == "update":
            return store.add_update(request_id, response, update_id=update_id)
        if step == "resolve":
            return store.resolve(request_id, response, update_id=update_id)
    except UpdateTooLong as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=reply_too_long(error.length)
        ) from error
    except KeyError as error:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail=f"no help request {request_id!r}"
        ) from error
    except RequestClosed as error:
        said = CLOSED_BEFORE_UPDATE if step == "update" else ALREADY_CLOSED
        raise HTTPException(status.HTTP_409_CONFLICT, detail=said) from error
    except AlreadyTakenUp as error:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=ALREADY_TAKEN_UP) from error
    except UpdateFormUsed as error:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=FORM_ADDED_OTHER_WORDS) from error
    except NotTakenUp as error:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=NOT_TAKEN_UP_YET) from error
    except UpdateWithoutWords as error:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail=UPDATE_NEEDS_WORDS
        ) from error
    except UnreadableHelpRequest as error:
        logger.warning(
            "a parent's move on her request could not be saved: %s", type(error).__name__
        )
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail=REQUEST_UNREADABLE
        ) from error
    raise HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail=f"{step!r} is not one of the three moves, accept, update or resolve.",
    )


def step_of(payload: HelpStep | None) -> tuple[str | None, str | None]:
    """The words and the form's id a JSON move carries, none when it carries no body."""
    return (None, None) if payload is None else (payload.response, payload.update_id)


def moved_over_json(
    state: ApplicationState, request_id: str, step: str, payload: HelpStep | None
) -> HelpRequestView:
    """A move a JSON route makes, as the request reads after it, with a refusal said as it
    reads where the family page is not shown."""
    try:
        moved = move_request(state, request_id, step, *step_of(payload))
    except HTTPException as error:
        said = str(error.detail)
        raise HTTPException(error.status_code, detail=WITHOUT_THE_PAGE.get(said, said)) from error
    return help_view(state, moved, subjects_named_by(state, [moved]))


def help_move_answers(conflicts: str, sentences: str) -> dict[int | str, dict[str, Any]]:
    """Every body one JSON move on a request answers a caller that doesn't ask for a page
    with, besides the request: ``conflicts`` says what its 409 refuses, and ``sentences`` what
    its 422 says in a sentence. A caller that asks for a page is answered by the sign-in gate
    with a page or a redirect, as on every family route, and those aren't listed here."""
    return {
        status.HTTP_400_BAD_REQUEST: {
            "model": ProblemView,
            "description": (
                "A body the framework can't decode at all, in its own answer: one not in a JSON "
                "text encoding, or nested too deeply. Nothing was written."
            ),
        },
        status.HTTP_401_UNAUTHORIZED: {
            "model": ProblemView,
            "description": (
                "No sign-in, with the household sign-in on, for a caller that doesn't ask for a "
                "page. Nothing was read."
            ),
        },
        status.HTTP_403_FORBIDDEN: {
            "model": ProblemView,
            "description": (
                "A student's sign-in, before the body is read, for a caller that doesn't ask "
                "for a page; or, in plain text, a request that doesn't show it comes from this "
                "site: from another origin, or naming no origin at all."
            ),
            "content": {"text/plain": {"schema": {"type": "string"}}},
        },
        status.HTTP_404_NOT_FOUND: {
            "model": ProblemView,
            "description": (
                "No request kept under that id, in a sentence; a request resolved more than "
                f"{HELP_RETENTION_DAYS} days ago is not kept. Nothing was written."
            ),
        },
        status.HTTP_409_CONFLICT: {
            "model": ProblemView,
            "description": f"In a sentence: {conflicts}. Nothing was written.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                f"In a sentence: {sentences}. Or FastAPI's list of field errors for a body that "
                "isn't a move, such as JSON that doesn't parse, a field no move takes, or an "
                "update_id that isn't 32 lowercase hexadecimal characters. Nothing was written."
            ),
            "content": {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": f"{REF_PREFIX}{ProblemView.__name__}"},
                            {"$ref": f"{REF_PREFIX}HTTPValidationError"},
                        ]
                    }
                }
            },
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "model": ProblemView,
            "description": (
                "In a sentence: a kept request that can't be read, refused before anything was "
                "written. Or, in plain text, the server's own error, as for any route."
            ),
            "content": {"text/plain": {"schema": {"type": "string"}}},
        },
    }


PAST_THE_CAP: Final = f"words past the {NOTE_MAX_LENGTH}-character cap, counted as they'd be kept"
"""What a 422 on every move says in a sentence."""
ACCEPT_ANSWERS: Final = help_move_answers(
    "a request already closed, unless this update_id added these words to it; or one a parent "
    "took up already, sent words not among its updates",
    PAST_THE_CAP,
)
"""Every body I can help over JSON answers with besides the request."""
UPDATE_ANSWERS: Final = help_move_answers(
    "a request already closed, unless this update_id added these words to it; one nobody has "
    "taken up yet; or an update_id that already added other words",
    f"{PAST_THE_CAP}, or no words at all",
)
"""Every body Add an update over JSON answers with besides the request."""
RESOLVE_ANSWERS: Final = help_move_answers(
    "words for a request already closed, unless this update_id added them; or an update_id "
    "that already added other words",
    PAST_THE_CAP,
)
"""Every body Close request over JSON answers with besides the request."""


def numbered_by_minute(asks: Sequence[HelpRequestView], kept: Sequence[str]) -> dict[str, str]:
    """What each request's link in Needs you adds after the day and time she asked it:
    " (k of n)" when n of these requests read the same household day and minute, k in the
    order Blossom kept them, which ``kept`` gives by id, whatever times were stored; nothing
    for a request alone in its minute. A request ``kept`` leaves out counts after those it
    names, in the order given."""
    turns = {request_id: turn for turn, request_id in enumerate(kept)}
    in_order = sorted(asks, key=lambda ask: turns.get(ask.request_id, len(turns)))
    minutes = [ask.asked_local.replace(tzinfo=None, second=0, microsecond=0) for ask in in_order]
    numbers: dict[str, str] = {}
    for place, (ask, minute) in enumerate(zip(in_order, minutes, strict=True)):
        same = minutes.count(minute)
        turn = minutes[: place + 1].count(minute)
        numbers[ask.request_id] = f" ({turn} of {same})" if same > 1 else ""
    return numbers


@router.get("/help-requests")
def help_requests(state: State, response: Response) -> list[HelpRequestView]:
    """Every request she has open, oldest first, then those resolved within two weeks, each
    with the note it is about, read once for all of them. One that can't be read is left out
    and counted in the ``Help-Requests-Unreadable`` header."""
    listed = state.help_requests.listed()
    response.headers[UNREADABLE_COUNT] = str(listed.unreadable)
    asked = listed.every()
    named = subjects_named_by(state, asked)
    return [help_view(state, request, named) for request in asked]


@router.post("/help-requests/{request_id}/accept", responses=ACCEPT_ANSWERS)
def accept_help_request(
    request_id: str, state: State, payload: Annotated[HelpStep | None, Body()] = None
) -> HelpRequestView:
    """Take a request up, so her page says a parent is on it, any words its first update."""
    return moved_over_json(state, request_id, "accept", payload)


@router.post("/help-requests/{request_id}/update", responses=UPDATE_ANSWERS)
def update_help_request(
    request_id: str, state: State, payload: Annotated[HelpStep | None, Body()] = None
) -> HelpRequestView:
    """Add an update to a request a parent has taken up; it stays open."""
    return moved_over_json(state, request_id, "update", payload)


@router.post("/help-requests/{request_id}/resolve", responses=RESOLVE_ANSWERS)
def resolve_help_request(
    request_id: str, state: State, payload: Annotated[HelpStep | None, Body()] = None
) -> HelpRequestView:
    """Close a request, any words its last update; her page shows it for two weeks."""
    return moved_over_json(state, request_id, "resolve", payload)


# --------------------------------------------------------------------- the page

DECISIONS: Final = ("approve", "refuse")
"""The two buttons. Anything else in the field is a 422 page, not a guess."""


BELOW_EARLIER_PLANS: Final = "below, under Earlier plans"
PROBLEM_FIELDS: Final = frozenset(
    {"text", "course", "title", "assigned_on", "due_date", "kind", "note"}
)
"""The fields of Add assignments a problem can be about, each always on the family page: the
pasted text and the entry's own."""


OPENING_LIMIT: Final = 100
"""The most characters of a refusal's line that take the focus. A browser brings a focused
element into view by its middle when it is taller than the screen, so a long opening would
arrive with its first lines above a narrow screen with large text."""


def opening_of(said: str) -> tuple[str, str]:
    """A refusal's line, written as one string, as its opening, which takes the focus, and the
    rest. The opening is the first sentence, cut after the first period a space follows,
    when that is within ``OPENING_LIMIT``. A longer one ends at its last colon before the
    limit, failing that its last semicolon, then its last comma, then its last space, so
    the opening is short whatever the sentence. The opening, a space and the rest are the
    line as written. One unbroken run longer than the limit can't be cut and is left whole.

    The lines a refused decision, check or reply says are the app's own sentences. A value
    no button of the page sends, quoted in one, could hold a period and a space, and the
    opening would end there; the line's words are the same either way."""
    first, stop, _ = said.partition(". ")
    opening = f"{first}." if stop else said
    if len(opening) > OPENING_LIMIT:
        head = opening[: OPENING_LIMIT + 1]
        marks = [head.rfind(mark) for mark in (": ", "; ", ", ")]
        cut = next((found + 1 for found in marks if found >= 0), head.rfind(" "))
        if cut > 0:
            opening = opening[:cut]
    return opening, said[len(opening) :].removeprefix(" ")


def where_shown(
    draft_id: str | None,
    waiting: Sequence[ApprovalView],
    todays: ApprovalView | None,
    decided: Sequence[ApprovalView],
) -> str | None:
    """Where the family page shows a plan, measured from its line at the top: waiting for
    review, under today's own heading, or under Earlier plans; ``None`` when it isn't shown."""
    if draft_id is None:
        return None
    if any(view.draft_id == draft_id for view in waiting):
        return "below, waiting for review"
    if todays is not None and todays.draft_id == draft_id:
        heading = (
            "Today's reviewed plan"
            if todays.decision in ("approved", "rejected")
            else "Today's saved plan"
        )
        return f"below, under {heading}"
    if any(view.draft_id == draft_id for view in decided):
        return BELOW_EARLIER_PLANS
    return None


def review_page(
    request: Request,
    state: ApplicationState,
    *,
    problem: str | None = None,
    problem_field: str | None = None,
    refreshed: bool = False,
    added: int | None = None,
    updated: int | None = None,
    unchanged: int | None = None,
    kept_note: bool = False,
    linked: int | None = None,
    paste: str | None = None,
    entry: Mapping[str, str] | None = None,
    entry_open: bool = False,
    check: CheckState | None = None,
    open_plan: str | None = None,
    problem_check: RunCheck | None = None,
    run_notice: RunNotice | None = None,
    run_asked: str | None = None,
    help_reply: HelpReplyKept | None = None,
    reason_kept: ReasonKept | None = None,
    status_code: int = status.HTTP_200_OK,
    plan_date_kept: str | None = None,
    offers_plan: bool = True,
    plan_answer: PlanAnswer | None = None,
    activity: str | None = None,
    planning: bool = False,
) -> HTMLResponse:
    """Render what needs a parent, the ways to add or plan, the queue, the decisions, Recent
    activity, the forms to add assignments and to plan an evening, and the history below.

    ``activity`` is what the address asks of Recent activity: ``all`` for every entry of its
    days, ``earlier`` for the older ones. ``planning`` opens Help with a plan and changes
    nothing else.

    ``problem`` is what a form action could not do, shown once at the top with
    ``status_code``; ``problem_field`` names the entry field it is about, so the
    page can mark it and put the cursor there. ``paste`` and ``entry`` are a
    draft to show again, as it was, with the section open. ``check`` is what
    one row of the assignment updates shows beyond the record, a check made
    or a problem with one; a row's problem is said at the top too, with a
    link to the row, so it is met on a page that opens at its top.
    ``open_plan`` is a plan a link came back to, or the one a refused decision was about,
    whose folds are opened where it is listed with folds. A refusal gives the focus to one
    place: the field its problem is about when the page shows that field, and the problem
    line's first sentence otherwise.
    ``problem_check`` links the problem to the run it names, and ``run_notice`` is what
    the page says about a planning run. ``run_asked`` is the run the address asked about:
    its own line takes the focus, or, with none, the plan that run published. ``plan_answer``
    is a plan press's answer, whose first sentence takes the focus, so the press lands on
    its opening. A waiting plan no
    review could resume says so in place of its two buttons, as the decision itself refuses
    it. ``help_reply`` is the
    words a refused press sent back, shown in its request's box while that request is
    open on the page, and under the problem otherwise. Each open request's form gets a
    fresh id of its own, so the same form sent again is known as one. ``reason_kept`` is
    the note a refused decision sent back, in its plan's box while that plan waits here
    with its form, and under the problem otherwise.

    The household day is read once, and today's working plan with it: the
    last draft published for today that no later one displaced. That one
    plan is read as current, with her updates beside its rows, whatever was
    decided about it. While it waits it stays in the review queue; once it
    is decided it is shown under a heading of its own after the queue, and
    left out of the earlier plans for that render, so it is on the page
    once. Every other plan is history and shows none of her updates.
    """
    if plan_answer is not None:
        offers_plan = plan_answer.offers_form
        open_plan = plan_answer.open_plan
        problem_check = plan_answer.check
    problem_opening: tuple[str, str] | None = None
    about_a_row = check is not None and check.problem is not None and problem is None
    # The household day is read once for the page. The drafts are read once
    # too, in one reading of the table: what waits, what was decided, and
    # which draft is today's working plan, so every list below is made from
    # records in hand and the page agrees with itself whatever is published
    # or decided while it is being built. The record is read once as well,
    # with today's working plan's assignments named to it: her updates
    # beside that plan, whether each waiting plan still fits the week, which
    # ids are on record for the plans shown as history, and the assignment
    # updates below them all come out of that reading.
    today = state.clock.today()
    records = state.drafts.review_snapshot(today)
    shown = (*records.waiting, *records.decided)
    # Kept for a page that cannot read the record after this, which shows them as saved.
    request.state.plans_read = [record for record in shown if record.draft_id in records.operative]
    working = next((record for record in shown if record.draft_id == records.current_id), None)
    # What she added as homework notes is read beside the record, in the same snapshot,
    # and is no part of it. The notes her requests are about come in one more statement.
    listed = state.help_requests.listed()
    asked = listed.every()
    with state.project_state.reading():
        everything = read_everything(
            state.project_state,
            state.project_state,
            also=() if working is None else working.plan_assignment_ids or (),
        )
        notes = state.project_state.outstanding_captures()
        named = subjects_named_by(state, asked)
    help_open = [help_view(state, r, named) for r in asked if r.open]
    # What stands about the dates is worked out once, from the same reading, for every
    # assignment the plans in force speak about: today's and each later evening's.
    live = [record for record in shown if record.draft_id in records.operative]
    dates = dates_now(
        everything, [name for record in live for name in record.plan_assignment_ids or ()]
    )
    plans = {
        record.draft_id: read_a_plan(
            state,
            record,
            current=record.draft_id == records.current_id,
            everything=everything,
            today=today,
            dates=dates if record.draft_id in records.operative else None,
        )
        for record in shown
    }
    waiting = [plans[record.draft_id].view for record in records.waiting]
    # A check on a run that has nothing more to say lands on the plan that run published.
    landing_plan = next(
        (
            record.draft_id
            for record in (*records.waiting, *records.decided)
            if run_asked
            and (run_notice is None or run_notice.asked_for != run_asked)
            and record.thread_id == run_asked
        ),
        None,
    )
    stuck = unresumable_threads(
        state.checkpointer, [record.thread_id for record in records.waiting], STORE_WAIT_SECONDS
    )
    every_decided = [plans[record.draft_id].view for record in records.decided]
    todays = next((view for view in every_decided if view.draft_id == records.current_id), None)
    decided = [view for view in every_decided if view is not todays]
    without_a_draft = state.drafts.runs_without_a_draft()
    ended = [RunView.from_record(run) for run in without_a_draft]
    unresumable_now = {
        record.draft_id: unresumable(record.plan_date, today)
        for record in records.waiting
        if record.thread_id in stuck
    }
    # The kept note's box, by the position the template numbers each waiting plan's box with.
    reason_at = next(
        (
            position
            for position, view in enumerate(waiting, 1)
            if reason_kept is not None
            and view.draft_id == reason_kept.draft_id
            and view.draft_id not in unresumable_now
        ),
        None,
    )
    # The run a check link named, when it is the newest of an evening still ahead and ended
    # without a plan, refills the plan form with that evening, as the ended fold opens for it.
    named_run = None if run_notice is None else run_notice.run
    if (
        plan_date_kept is None
        and named_run is not None
        and any(
            record.thread_id == named_run.run_id
            and record.newest
            and record.plan_date >= today
            and record.outcome != OVERTAKEN
            for record in without_a_draft
        )
    ):
        plan_date_kept = named_run.plan_date.isoformat()
    plan_open = plan_date_kept is not None
    if plan_answer is not None:
        # The answer's line is made from what this page shows: the plan form, the date it
        # keeps, and the section that holds the plan the answer is about.
        form_shown = offers_plan and model_configured(state.settings)
        kept = plan_answer.keeps
        plan_date_kept = None if kept is None else kept.isoformat()
        plan_open = form_shown
        place = where_shown(open_plan, waiting, todays, decided)

        def shows(needs: Needs) -> bool:
            held = {
                "nothing": True,
                "button": form_shown,
                "place": place is not None,
                "shown": place is not None and place != BELOW_EARLIER_PLANS,
            }
            return held.get(needs, False)

        problem = plan_answer.said(shows).replace(PLACE_MARK, place or "")
        first, rest = plan_answer.opening(shows)
        problem_opening = (
            first.replace(PLACE_MARK, place or ""),
            rest.replace(PLACE_MARK, place or ""),
        )
    updates = assignment_updates(everything, today)
    # A row the page names is always listed, wherever its entry falls. A row worth checking
    # together or Still open is listed whatever its age; its events are plain entries.
    landing = frozenset(() if check is None else (check.assignment_id,))
    activity_listed = recent_activity(
        everything,
        today,
        updates,
        asked=activity if activity in ACTIVITY_CHOICES else None,
        landing=landing,
    )
    reply_listed = help_reply is not None and any(
        r.open and r.request_id == help_reply.request_id for r in asked
    )
    # A refusal gives the focus to one place: the field its problem is about, where this
    # page shows that field and marks it, and the problem line's opening everywhere else, as
    # a plan answer's line gives it to its first sentence.
    at_a_field = (
        problem_field in PROBLEM_FIELDS
        or (
            check is not None
            and check.field == "note"
            and any(
                item.assignment_id == check.assignment_id and not item.checks_unavailable
                for item in updates.check
            )
        )
        or (help_reply is not None and help_reply.at_reply and reply_listed)
        or (reason_kept is not None and reason_kept.at_reason and reason_at is not None)
    )
    said_at_the_top = check.problem if about_a_row and check is not None else problem
    if problem_opening is None and said_at_the_top is not None and not at_a_field:
        problem_opening = opening_of(said_at_the_top)
    # Each assignment with school instructions waiting for review, those in the order kept:
    # one review card each.
    to_review = [
        (item, everything.instructions[item.assignment_id].awaiting)
        for item in everything.assignments
        if item.assignment_id in everything.instructions
        and everything.instructions[item.assignment_id].awaiting
    ]
    return templates.TemplateResponse(
        request,
        "parent_review.html",
        {
            "screenshots": screenshot_entry(request, state),
            # The way to the page of the check-in's reminders, only where the check-in is
            # served.
            "check_in_reminders": check_in_reminders_link(state),
            "today": today,
            # The date the plan form is filled with: the one a refused press chose, kept,
            # or today; with Help with a plan open on a plan press's answer, or when a
            # check link's run keeps its evening.
            "plan_date_value": today.isoformat() if plan_date_kept is None else plan_date_kept,
            "plan_open": plan_open or planning,
            # A fresh form for every page, its newest plan from the same reading as the
            # plans shown, except one that answers a run that may still publish.
            "plan_form": fresh_plan_form(state, today, records.newest).fields()
            if offers_plan
            else None,
            "model_available": model_configured(state.settings),
            "waiting": waiting,
            "decided": decided,
            "todays_decided": todays,
            "open_plan": open_plan if open_plan in plans else None,
            "readings": {name: found.reading for name, found in plans.items()},
            "ended": ended,
            "unresumable": unresumable_now,
            "problem_check": problem_check,
            "problem_opening": problem_opening,
            "run_notice": run_notice,
            "landing_plan": landing_plan,
            # Open when the latest run of an evening still ahead made no plan, so the
            # parent sees why without looking for it.
            "ended_open": any(run.newest and run.plan_date >= today for run in ended),
            "problem": said_at_the_top,
            "problem_target": check.assignment_id if about_a_row and check is not None else None,
            "reason_max_length": REASON_MAX_LENGTH,
            "help_open": help_open,
            "help_numbers": numbered_by_minute(help_open, listed.kept),
            "help_resolved": [help_view(state, r, named) for r in asked if not r.open],
            "help_set_apart": set_apart(listed.unreadable),
            "update_ids": {r.request_id: new_update_id() for r in asked if r.open},
            "help_reply": help_reply,
            "help_reply_listed": reply_listed,
            "reason_kept": reason_kept,
            "reason_at": reason_at,
            "homework_notes": notes.notes,
            "homework_notes_unreadable": notes.unreadable,
            "remains": what_remains(
                notes.notes, {pair(item.course, item.title) for item in everything.assignments}
            ),
            "archived_notes_page": ARCHIVED_NOTES_PAGE,
            "added_notes_page": ADDED_NOTES_PAGE,
            "note_max_length": NOTE_MAX_LENGTH,
            "marks": state.settings.page_marks,
            "zone": state.clock.zone,
            "refreshed_at": local_now(state.clock.zone) if refreshed else None,
            "refresh_requests": REFRESH_REQUESTS,
            "added": added,
            "updated": updated,
            "unchanged": unchanged,
            "kept_note": kept_note,
            "linked": linked,
            "problem_field": problem_field,
            "paste": paste or "",
            "entry": dict(entry or {}),
            "entry_open": entry_open or bool(paste) or bool(entry),
            "text_max_length": TEXT_MAX_LENGTH,
            "entry_note_max_length": ENTRY_NOTE_MAX_LENGTH,
            "updates": updates,
            "activity": activity_listed,
            "card_href": card_href,
            "instructions_to_review": to_review,
            # Each of those instructions with its assignment, for a Needs you row of its own.
            # The store keeps one row per text for an assignment, so each is a distinct one.
            "instructions_waiting": [
                (item, instruction) for item, awaiting in to_review for instruction in awaiting
            ],
            "instructions_review_href": instructions_review_href,
            "instructions_unreadable": [
                item
                for item in everything.assignments
                if item.assignment_id in everything.instructions_unavailable
            ],
            "check": check,
            "check_note_max_length": CHECK_NOTE_MAX_LENGTH,
            "check_routes": check_actions,
        },
        status_code=status_code,
    )


def assignment_updates(everything: Everything, today: date) -> AssignmentUpdatesView:
    """What she and the school have reported, in the family page's groups.

    Each assignment is in one group, the first that fits. Her "done" beside
    any school channel's current "missing", with no check of the family's
    standing against it, is worth checking together, and comes first, open,
    however old. Every other assignment the school has a current statement
    about follows, in the record's order, whatever its age and whatever her
    update or a check on it. Next, every other row whose updates or checks
    cannot be read, in the record's order, so it is never out of sight and
    the row itself is never a dated entry. Of the rest, the rows a parent
    marked checked in the last ``ACTIVITY_DAYS`` household days, today minus
    six to today with any later day counted in, by the check's day, the
    latest check first,
    while the check stands against the facts as they are. Then the
    assignments with an event of hers in those days, a correction included,
    by that latest event, most recent first, each showing the day of the
    update that stands, or that none does. The rest with a check that stands
    or an event of hers older than those days are earlier activity, the
    latest first. Every row whose updates cannot be read, and every row
    whose checks cannot be, is named once. Whichever group
    a row is in, it shows her update when she has one, what each school
    channel says now, every channel, and the check that stands, so a row
    never leaves out a fact it was grouped by. The rows, her events, the school's reports, and
    the family's checks are the ones the page read, once, for everything it
    says about the record, ``everything``: one snapshot, as her page reads
    them, in a few batched reads whatever the number of rows, so a row here
    and a mark beside a plan's row never disagree.
    """
    rows = everything.assignments
    statuses = everything.statuses
    views = {
        item.assignment_id: update_view(
            item,
            statuses[item.assignment_id],
            school_words(
                item,
                everything.instructions.get(item.assignment_id),
                item.assignment_id in everything.instructions_unavailable,
            ),
        )
        for item in rows
    }
    check = [view for view in views.values() if statuses[view.assignment_id].needs_a_check]
    shown = {view.assignment_id for view in check}
    first_day = activity_start(today)
    school = [
        view
        for view in views.values()
        if view.assignment_id not in shown and view.school_statements
    ]
    shown |= {view.assignment_id for view in school}
    unreadable = [
        view
        for view in views.values()
        if view.assignment_id not in shown and (view.updates_unavailable or view.checks_unavailable)
    ]
    shown |= {view.assignment_id for view in unreadable}

    checked = sorted(
        (
            view
            for view in views.values()
            if view.assignment_id not in shown
            and view.checked_on is not None
            and view.checked_on >= first_day
        ),
        key=lambda view: recorded_at(everything, view, CHECK_ENTRY),
        reverse=True,
    )
    shown |= {view.assignment_id for view in checked}

    def lately(view: AssignmentUpdateView) -> bool:
        """Whether her latest event under the assignment, a correction included, falls in
        the window: an old update she puts back today is recent activity, dated as the
        old update it is, and so is taking back her only update, which leaves none."""
        head = statuses[view.assignment_id].head
        return head is not None and head.reported_on >= first_day

    recent = sorted(
        (view for view in views.values() if view.assignment_id not in shown and lately(view)),
        key=lambda view: recorded_at(everything, view, UPDATE_ENTRY),
        reverse=True,
    )
    shown |= {view.assignment_id for view in recent}
    earlier = sorted(
        (
            view
            for view in views.values()
            if view.assignment_id not in shown
            and (view.checked_on is not None or statuses[view.assignment_id].head is not None)
        ),
        key=lambda view: recorded_at(everything, view, entry_kind(view)),
        reverse=True,
    )
    # What she has said about turning work in rides along on a row worth checking
    # together, as context, and decides nothing about the check.
    check = [
        view.model_copy(update={"hand_in": hand_in_shown(everything, view.assignment_id)})
        for view in check
    ]
    return AssignmentUpdatesView(
        check=check,
        checked=checked,
        recent=recent,
        school=school,
        earlier=earlier,
        unreadable=unreadable,
        updates_unreadable=[view for view in views.values() if view.updates_unavailable],
        checks_unreadable=[view for view in views.values() if view.checks_unavailable],
    )


UPDATE_ENTRY: Final = "update"
CHECK_ENTRY: Final = "check"
HAND_IN_ENTRY: Final = "hand_in"
"""The three kinds of entry Recent activity lists, each said in its own words."""


def activity_start(today: date) -> date:
    """The first household day Recent activity lists: today minus six days."""
    return today - timedelta(days=ACTIVITY_DAYS - 1)


def entry_kind(view: AssignmentUpdateView) -> str:
    """The entry a row is outside the window: the family check that stands, when one does,
    and her latest event otherwise."""
    return CHECK_ENTRY if view.checked_on is not None else UPDATE_ENTRY


def recorded_at(everything: Everything, view: AssignmentUpdateView, kind: str) -> datetime:
    """When Blossom recorded a row's entry of ``kind``: the check that stands, or her latest
    event, a correction included."""
    status = everything.statuses[view.assignment_id]
    if kind == CHECK_ENTRY:
        standing = status.check
        return datetime.min.replace(tzinfo=UTC) if standing is None else standing.checked_at
    head = status.head
    return datetime.min.replace(tzinfo=UTC) if head is None else head.reported_at


def recorded_on(everything: Everything, view: AssignmentUpdateView, kind: str) -> date:
    """The household day Blossom recorded a row's entry of ``kind`` on."""
    if kind == CHECK_ENTRY and view.checked_on is not None:
        return view.checked_on
    head = everything.statuses[view.assignment_id].head
    return date.min if head is None else head.reported_on


def newest_first(
    rows: Sequence[ActivityEntry], hand_ins: Sequence[ActivityEntry]
) -> list[ActivityEntry]:
    """Two lists of entries, each newest first already, as one: by the moment each was
    recorded, with the hand-in entries kept in the order the file gave them."""
    merged: list[ActivityEntry] = []
    left, right = list(rows), list(hand_ins)
    while left and right:
        merged.append(left.pop(0) if left[0].at >= right[0].at else right.pop(0))
    return [*merged, *left, *right]


def recent_activity(
    everything: Everything,
    today: date,
    updates: AssignmentUpdatesView,
    *,
    asked: str | None = None,
    landing: frozenset[str] = frozenset(),
) -> RecentActivity:
    """The family page's Recent activity, from the page's one reading and its groups.

    Still open comes first, whatever its age and outside the bound:
    everything she reports as still to turn in, the longest standing first
    and however old, every assignment the school reports on that is not
    worth checking together, and the records that can't be read, her
    hand-in records after the rows. The entries are the events: for every
    assignment, her latest event, a family check that stands, and her latest
    word on turning work in, still to turn in included, her taking back a
    report that leaves none standing among them, by the day she took it
    back. An event whose fact is held by a row worth checking together or a
    Still open row is a plain entry that links to that row; any other event
    is the row itself, one entry for her update and a check that stands, by
    the check, and a hand-in entry beside it. Those recorded from today
    minus six days to today are the window's, newest first; those recorded
    with a later day are listed apart, every one, newest first; older ones are
    earlier activity, newest first. The page shows ``OVERVIEW_ENTRIES`` of
    the window unless ``asked`` is ``all``, and earlier activity when
    ``asked`` is ``earlier``. An assignment the page names in ``landing``
    is always shown: when its row is an entry past the ten, the whole window
    is; when it is an older entry, earlier activity is. There is no form for
    her words here: what she turned in is hers to say.
    """
    first_day = activity_start(today)
    waiting: list[tuple[int, HandInRowView]] = []
    said_on: list[tuple[int, ActivityEntry]] = []
    hand_ins_unreadable: list[HandInRowView] = []
    for item in everything.assignments:
        said = hand_in_shown(everything, item.assignment_id)
        kept = everything.hand_ins.get(item.assignment_id)
        if said is None and kept is not None and kept.head is not None:
            said = HandInView.of(kept)
        if said is None:
            continue
        row = HandInRowView(
            assignment_id=item.assignment_id, course=item.course, title=item.title, hand_in=said
        )
        if said.unavailable:
            hand_ins_unreadable.append(row)
            continue
        reading = everything.hand_ins[item.assignment_id]
        head = reading.head
        entered = reading.entered
        still = False
        if reading.state == NEEDS_HAND_IN and entered is not None:
            waiting.append((entered.sequence or 0, row))
            still = True
        if head is not None:
            entry = ActivityEntry(
                HAND_IN_ENTRY,
                head.reported_on,
                head.reported_at,
                item.assignment_id,
                hand_in=row,
                plain=still,
            )
            said_on.append((head.sequence or 0, entry))
    hand_ins = [entry for _, entry in sorted(said_on, key=lambda pair: pair[0], reverse=True)]

    def entry_of(view: AssignmentUpdateView, kind: str, *, plain: bool = False) -> ActivityEntry:
        return ActivityEntry(
            kind,
            recorded_on(everything, view, kind),
            recorded_at(everything, view, kind),
            view.assignment_id,
            row=view,
            plain=plain,
        )

    def held_by(view: AssignmentUpdateView) -> list[ActivityEntry]:
        """The events a row in a list of its own holds, each a plain entry: her latest event
        and a check that stands. Her updates that can't be read have none to date."""
        made = []
        if everything.statuses[view.assignment_id].head is not None:
            made.append(entry_of(view, UPDATE_ENTRY, plain=True))
        if view.checked_on is not None:
            made.append(entry_of(view, CHECK_ENTRY, plain=True))
        return made

    def by_time(made: Iterable[ActivityEntry]) -> list[ActivityEntry]:
        return sorted(made, key=lambda entry: entry.at, reverse=True)

    held = [
        entry
        for view in (*updates.check, *updates.school, *updates.unreadable)
        for entry in held_by(view)
    ]
    rows = by_time(
        [
            *(entry_of(view, CHECK_ENTRY) for view in updates.checked),
            *(entry_of(view, UPDATE_ENTRY) for view in updates.recent),
            *(entry for entry in held if entry.day >= first_day),
        ]
    )
    older_rows = by_time(
        [
            *(entry_of(view, entry_kind(view)) for view in updates.earlier),
            *(entry for entry in held if entry.day < first_day),
        ]
    )
    dated = newest_first(rows, [entry for entry in hand_ins if entry.day >= first_day])
    entries = [entry for entry in dated if entry.day <= today]
    later = [entry for entry in dated if entry.day > today]
    earlier = newest_first(older_rows, [entry for entry in hand_ins if entry.day < first_day])

    def lands_in(listed: Sequence[ActivityEntry]) -> bool:
        """Whether a row the page names is an entry of ``listed``; a plain entry is not its
        row, which is in its own list already."""
        return any(not entry.plain and entry.assignment_id in landing for entry in listed)

    whole = asked == "all" or lands_in(entries[OVERVIEW_ENTRIES:])
    return RecentActivity(
        first_day=first_day,
        span=span_said(first_day, today),
        still_to_turn_in=[row for _, row in sorted(waiting, key=lambda pair: pair[0])],
        school=updates.school,
        unreadable=updates.unreadable,
        hand_ins_unreadable=hand_ins_unreadable,
        entries=entries,
        shown=entries if whole else entries[:OVERVIEW_ENTRIES],
        later=later,
        earlier=earlier,
        earlier_shown=bool(earlier) and (asked == "earlier" or lands_in(earlier)),
        checking=frozenset(view.assignment_id for view in updates.check),
        unread=bool(updates.updates_unreadable or updates.checks_unreadable or hand_ins_unreadable),
    )


def hand_in_shown(everything: Everything, assignment_id: str) -> HandInView | None:
    """What she has said about turning one assignment in, when there is anything to show:
    a statement of hers, or a record that cannot be read. ``None`` while she has said
    nothing, which a family row has no need to say."""
    if assignment_id in everything.hand_ins_unavailable:
        return HandInView.of(None)
    reading = everything.hand_ins.get(assignment_id)
    return None if reading is None or reading.state is None else HandInView.of(reading)


def update_view(
    item: Assignment, status: AssignmentStatus, words: SchoolWordsView | None = None
) -> AssignmentUpdateView:
    """One row of the section: her account, the school's, and the family's check, read apart,
    with the school's instructions and anyone's note as her pages show them.

    The last check a parent marked stays on the row whatever happened to
    the facts since. While it stands against them, the row says it was
    checked. When her update or the school's report moved, the row says
    the check was made, on what day, with what note, and what differs now:
    a Done that is a new one or a school report that is not the one
    checked, on a row that is open again, or an update that is not Done
    and a school that does not say missing, on a row with nothing to
    check. The current basis decides only whether the row is open. While
    her updates can't be read, nothing is said to differ.
    """
    standing = status.check
    head = status.check_head
    marked = head if head is not None and head.operation == CHECKED else None
    before = marked if standing is None else None
    differs: list[str] = []
    new_missing = False
    if before is not None and status.check_basis is not None:
        then, now = basis_parts(before.basis), basis_parts(status.check_basis)
        new_missing = then[2] != now[2]
        differs = [
            words
            for words, applies in ((NEW_DONE, then[1] != now[1]), (NEW_MISSING, new_missing))
            if applies
        ]
    elif before is not None and not status.updates_unavailable:
        differs = [
            words
            for words, applies in (
                (DONE_GONE, status.needs_homework),
                (MISSING_GONE, not status.school_says_missing),
            )
            if applies
        ]
    return AssignmentUpdateView(
        assignment_id=item.assignment_id,
        course=item.course,
        title=item.title,
        status=status.status,
        reported_on=status.reported_on,
        restored_on=status.restored_on,
        cleared_on=status.cleared_on,
        note=status.note,
        school_statements=[
            SchoolStatementView.from_report(report) for report in status.school_statements
        ],
        check=status.check_the_school_record,
        basis=status.check_basis,
        check_head_id=status.check_head_id,
        words=SchoolWordsView() if words is None else words,
        checked=standing is not None,
        checked_on=None if standing is None else standing.checked_on,
        check_note=None if standing is None else standing.note,
        check_id=None if marked is None else marked.check_id,
        checked_before_on=None if before is None else before.checked_on,
        checked_before_note=None if before is None else before.note,
        differs=differs,
        new_missing=new_missing,
        updates_unavailable=status.updates_unavailable,
        checks_unavailable=status.checks_unavailable,
    )


@router.get("", response_class=HTMLResponse, include_in_schema=False)
def review(
    request: Request,
    state: State,
    refreshed: Annotated[
        str | None, Query(description="1 after a refresh, to say when; changes nothing else")
    ] = None,
    added: Annotated[
        str | None, Query(description="how many assignments the last save added; a note")
    ] = None,
    updated: Annotated[
        str | None, Query(description="how many saved assignments the last save changed; a note")
    ] = None,
    unchanged: Annotated[
        str | None, Query(description="how many the last save left as they were; a note")
    ] = None,
    kept_note: Annotated[
        str | None,
        Query(description="1 when the last save left a typed note off her homework; a note"),
    ] = None,
    linked: Annotated[
        str | None, Query(description="how many of her notes the last save linked; a note")
    ] = None,
    checked: Annotated[
        str | None, Query(description="the assignment whose row a check was just made on")
    ] = None,
    checked_already: Annotated[
        str | None, Query(description="the assignment whose row was checked already")
    ] = None,
    reopened: Annotated[
        str | None, Query(description="the assignment whose check was just reopened")
    ] = None,
    focus: Annotated[
        str | None, Query(description="the assignment whose row to bring into view; a note")
    ] = None,
    plan: Annotated[
        str | None, Query(description="the plan whose folds to open; changes nothing")
    ] = None,
    add: Annotated[
        str | None, Query(description="1 to open Add assignments; changes nothing")
    ] = None,
    planning: Annotated[
        str | None, Query(description="1 to open Help with a plan; changes nothing")
    ] = None,
    activity: Annotated[
        str | None,
        Query(
            description="all for every entry of the last seven days, earlier for the older "
            "ones; anything else is ignored; changes nothing"
        ),
    ] = None,
    run: Annotated[
        str | None, Query(description="a planning run to say where it stands; changes nothing")
    ] = None,
) -> HTMLResponse:
    """The parent's page: what needs a parent, what she asked for, what is waiting, Recent
    activity, and the folds below. When the
    record cannot be read, a page that says so and offers the same address again. A run the
    address names is said where it stands; otherwise a run still running is said, since the
    plans that couldn't be made are listed below."""
    if run is not None:
        answering(request)
    said = [
        (CHECK_CONFIRMATIONS[name], value)
        for name, value in (
            ("checked", checked),
            ("checked_already", checked_already),
            ("reopened", reopened),
        )
        if value
    ]
    try:
        return review_page(
            request,
            state,
            refreshed=refreshed == "1",
            added=a_count(added),
            updated=a_count(updated),
            unchanged=a_count(unchanged),
            kept_note=kept_note == "1",
            linked=a_count(linked),
            check=CheckState(said[0][1], said=said[0][0])
            if said
            else (CheckState(focus) if focus else None),
            open_plan=plan,
            entry_open=add == "1",
            run_notice=run_notice(state, run, FAMILY_PAGE, parent=True, today=None),
            run_asked=run,
            activity=activity,
            planning=planning == "1",
        )
    except (sqlite3.Error, StoreBusy, WriterBusy) as error:
        return review_unreadable(
            request,
            error,
            again=asked_address(FAMILY_PAGE, request.scope["query_string"]),
        )


def review_unreadable(
    request: Request, error: sqlite3.Error | StoreBusy | WriterBusy, *, again: str
) -> HTMLResponse:
    """The family page when the record cannot be read as the page is made: the failure said
    once, with the way to try again, and each evening's plan in force as saved when the plans
    were read first. Nothing is read here, and the failure is logged by its kind alone."""
    logger.warning("the family page could not be read: %s", type(error).__name__)
    read: list[DraftRecord] = getattr(request.state, "plans_read", [])
    return templates.TemplateResponse(
        request,
        "plans_unavailable.html",
        {
            "page": "parent",
            "heading": "Family review",
            "alert": FAMILY_UNREADABLE_WHY,
            "marks": get_application_state(request).settings.page_marks,
            "again": again,
            "parent": True,
            "todays": False,
            "plans": [
                (record, saved_reading(record))
                for record in sorted(read, key=lambda item: item.plan_date)
            ],
        },
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def saved_reading(record: DraftRecord) -> PlanReading:
    """A plan as the family page shows it when the record cannot be read: its rows as
    planned, with links that are only the way to each assignment's details."""
    return read_plan(
        record,
        reader="family",
        link_for=lambda name: details_href(name, return_to="family", plan_id=record.draft_id),
        evidence_for=lambda name: details_href(
            name, fragment=EVIDENCE, return_to="family", plan_id=record.draft_id
        ),
        dates_unread=True,
    )


def a_count(given: str | None) -> int | None:
    """A count from the address, or none: anything that is not a count, a number below
    zero included, is no note."""
    try:
        count = None if given is None else int(given)
    except ValueError:
        return None
    return None if count is not None and count < 0 else count


PLAN_DATE: Final = "plan_date"
FAMILY_PLAN_FIELDS: Final = frozenset({PLAN_DATE, *PLAN_FORM_FIELDS})
FOR_A_NEW_PLAN: Final = Clause("For a new plan, press Plan it.", "button")
"""The way to a new plan, said only when the page shows the plan form."""
PLACE_MARK: Final = "{place}"
PLAN_SHOWN: Final = f"That plan is shown {PLACE_MARK}."
"""Where the plan an answer is about is on the page, said only when the page shows it."""
STILL_BEING_FINISHED: Final = "That request is still being finished."
PLAN_SHOWN_BELOW: Final = "That plan is shown below."
PLAN_MADE: Final = "That plan was made."
"""What came of a used form's run when no page shows its plan."""
DATE_NOT_READ: Final = ("The new date couldn't be read.", "No new plan was started.")


def newer_plan_made(evening: date) -> Sentences:
    """Why a press from a page that didn't know an evening's newest plan replaced nothing,
    with no place on a page. Its own run may have started, so nothing says none did."""
    return f"A newer plan for {evening_named(evening)} was made.", "This press did not replace it."


def plan_made_already(evening: date, today: date) -> Sentences:
    """Why a used form whose run made a plan starts nothing, when what came after that plan
    can't be read: its evening named, or today."""
    named = "today" if evening == today else evening_named(evening)
    return f"That request made a plan for {named}.", "No new plan was started."


def what_the_run_did(run: RunState, today: date) -> tuple[tuple[Clause, ...], Sentences]:
    """A run a used form asked for, as its answer says it on the page, and without the page:
    still being made, its plan, or why it ended, in the words its reason gives for its own
    evening, named when it isn't ``today``."""
    if run.status == "running":
        return fact(STILL_BEING_FINISHED), (STILL_BEING_FINISHED,)
    if run.status == "published":
        return (Clause(PLAN_SHOWN_BELOW, "shown", otherwise=PLAN_MADE),), (PLAN_MADE,)
    ended = ended_sentences(
        run.reason,
        parent=True,
        evening=None if run.plan_date == today else run.plan_date,
        where=False,
    )
    return fact(*ended), ended


def asked_another_evening(run: RunState, chosen: date, today: date) -> PlanAnswer:
    """A used form sent with another evening: the evening it was used for, what came of it,
    and that the new evening wasn't planned."""
    asked = f"This form was used for {evening_named(run.plan_date)}."
    nothing = f"No plan was started for {evening_named(chosen)}."
    outcome, elsewhere = what_the_run_did(run, today)
    return PlanAnswer(
        "family-another-evening",
        status.HTTP_409_CONFLICT,
        (Clause(asked), *outcome, Clause(nothing)),
        (asked, *elsewhere, nothing),
        keeps=chosen,
        open_plan=run.draft.draft_id if run.status == "published" and run.draft else None,
        check=run_check(FAMILY_PAGE, run.run_id, CHECK_ON_IT) if run.status == "running" else None,
    )


def asked_with_an_unreadable_date(run: RunState, today: date) -> PlanAnswer:
    """A used form sent with a date that can't be read: the evening it was used for, what
    came of it, and that the new date couldn't be read, so nothing was started."""
    asked = f"This form was used for {evening_named(run.plan_date)}."
    outcome, elsewhere = what_the_run_did(run, today)
    return PlanAnswer(
        "family-unreadable-date",
        status.HTTP_409_CONFLICT,
        (Clause(asked), *outcome, *fact(*DATE_NOT_READ)),
        (asked, *elsewhere, *DATE_NOT_READ),
        open_plan=run.draft.draft_id if run.status == "published" and run.draft else None,
        check=run_check(FAMILY_PAGE, run.run_id, CHECK_ON_IT) if run.status == "running" else None,
    )


def refused_form(row: PlanRow, code: int, said: Sentences, kept: date | None) -> PlanAnswer:
    """A form that starts nothing as it came, keeping the date ``kept`` in the form, with the
    way to a new plan when the form is shown."""
    return PlanAnswer(
        row,
        code,
        (*fact(*said), FOR_A_NEW_PLAN),
        said,
        keeps=kept,
    )


def said_as_it_is(
    row: PlanRow,
    code: int,
    said: Sentences,
    kept: date | None,
    check: RunCheck | None = None,
    *,
    elsewhere: Sentences | None = None,
) -> PlanAnswer:
    """An answer whose words name nothing on the page, so its stand-in says them too unless it
    has words of its own; the open plan form holds the date ``kept``, or today without one."""
    return PlanAnswer(
        row,
        code,
        fact(*said),
        said if elsewhere is None else elsewhere,
        keeps=kept,
        check=check,
    )


def a_date(text: str | None) -> date | None:
    """The date ``text`` names, or ``None`` when it names none."""
    try:
        return None if text is None else date.fromisoformat(text)
    except ValueError:
        return None


async def plan_from_the_page(request: Request, state: State, graphs: Graphs) -> Response:
    """The plan form. A blank date means the evening the page was made for; a bad one is
    said, not guessed at.

    The form is read whole, and each form plans once: its id names its run, and a form whose
    run is recorded starts nothing and is answered by that run, before any date is checked,
    or, sent with another evening or one that can't be read, by the evening it asked for.
    A form missing a field or holding one of another shape, or one issued seven days ago or
    more, starts nothing and keeps the date chosen when it can be read, and so does one whose
    page didn't know the evening's newest plan, which is then shown.

    Every answer is a ``PlanAnswer``: a line of sentences whose clauses about the page are
    said only when the page sent shows what they name, sentences of its own for the stand-in,
    and what it keeps. Each line's first sentence, as the answer is built, takes the focus,
    and each answer that shows the plan form opens it holding the date chosen when it can be
    read, refusals of the date itself included.
    A run that fails on the way for any reason other than a refusal is said on the page as a
    plan Blossom couldn't finish, and the failure goes to the process log. An evening that
    has passed is refused before anything runs, and so is one past the edge of the calendar,
    as the JSON route refuses them. When the family page can't be read either, its stand-in
    says so, with the same status.
    """
    fields, whole = await fields_of(request, FAMILY_PLAN_FIELDS, may_be_absent=FAMILY_PLAN_FIELDS)
    budget = graphs.budget()
    now = state.real_clock.now()
    # The first date the form sent is kept even when the form isn't whole, so the page that
    # refuses it keeps the evening chosen, as ``fields_of`` hands it back for.
    plan_date = fields.get(PLAN_DATE) or ""

    async def not_made(answer: PlanAnswer) -> HTMLResponse:
        # The family page is read on a worker thread, for at most the store's wait; past
        # it, its stand-in that reads no store says the answer's own words for it.
        try:
            return await bounded(
                lambda: refused_on_the_page(
                    request, state, " ".join(answer.elsewhere), answer.status, plan_answer=answer
                ),
                STORE_WAIT_SECONDS,
            )
        except Unfinished:
            return family_not_shown(
                request,
                state,
                " ".join(answer.elsewhere),
                answer.status,
                line=FAMILY_NOT_SHOWN,
                opening=answer.stand_in(FAMILY_NOT_SHOWN),
            )

    def read_date(blank: date) -> date | None:
        return a_date(plan_date) if plan_date.strip() else blank

    def kept_date(blank: date | None) -> date | None:
        # The chosen date when it can be read; for a blank one, ``blank``.
        return a_date(plan_date) if plan_date.strip() else blank

    async def newer_plan(evening: date) -> HTMLResponse:
        # Where the page shows the newer plan takes one more read. When that read fails or
        # outlasts its wait, the press is refused all the same, with no place named.
        made = newer_plan_made(evening)
        try:
            latest = await bounded(partial(state.drafts.latest_for, evening), STORE_WAIT_SECONDS)
        except STORE_FAILURES as error:
            logger.warning("the newer plan could not be read: %s", type(error).__name__)
            return await not_made(
                PlanAnswer(
                    "family-newer-plan-unread",
                    status.HTTP_409_CONFLICT,
                    (*fact(*made), FOR_A_NEW_PLAN),
                    made,
                    keeps=evening,
                )
            )
        return await not_made(
            PlanAnswer(
                "family-newer-plan",
                status.HTTP_409_CONFLICT,
                (*fact(*made), Clause(PLAN_SHOWN, "place"), FOR_A_NEW_PLAN),
                made,
                keeps=evening,
                open_plan=None if latest is None else latest.draft_id,
            )
        )

    async def repeated(run: RunState, chosen: date | None) -> Response:
        # A form whose run is recorded is answered by that run, or by the evening it asked
        # for when it was sent with another.
        today = state.clock.today()
        if chosen is None:
            return await not_made(asked_with_an_unreadable_date(run, today))
        if chosen != run.plan_date:
            return await not_made(asked_another_evening(run, chosen, today))
        if run.status == "running":
            notice = being_made(run, FAMILY_PAGE)
            return await not_made(
                PlanAnswer(
                    "family-running",
                    status.HTTP_202_ACCEPTED,
                    fact(notice.said),
                    (notice.said,),
                    offers_form=False,
                    check=notice.check,
                )
            )
        try:
            replaced = await bounded(partial(run_replaced, state, run), STORE_WAIT_SECONDS)
        except STORE_FAILURES as error:
            # A published run made a plan, whatever came after it; nothing says it is the
            # newest.
            logger.warning("the plans after run %s could not be read: %s", run.run_id, error)
            said = plan_made_already(run.plan_date, today)
            return await not_made(
                PlanAnswer(
                    "family-plan-made",
                    status.HTTP_409_CONFLICT,
                    (*fact(*said), FOR_A_NEW_PLAN),
                    said,
                    keeps=run.plan_date,
                )
            )
        if replaced:
            return await newer_plan(run.plan_date)
        if run.status == "published":
            return landed(
                "family-plan-latest",
                RedirectResponse("/parent", status_code=status.HTTP_303_SEE_OTHER),
            )
        evening = None if run.plan_date == today else run.plan_date
        return await not_made(
            PlanAnswer(
                "family-ended",
                status.HTTP_409_CONFLICT,
                fact(*ended_sentences(run.reason, parent=True, evening=evening)),
                ended_sentences(run.reason, parent=True, evening=evening, where=False),
                keeps=run.plan_date,
            )
        )

    form = plan_form_from(fields, now) if whole else None
    if form is None:
        return await not_made(
            refused_form(
                "family-not-whole",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                NOT_USED,
                kept_date(a_date(fields.get(EVENING))),
            )
        )
    run = await run_of_the_form(state, form.run_id)
    if run is not None:
        return await repeated(run, read_date(form.evening))
    if form.expired(now):
        return await not_made(
            refused_form(
                "family-expired",
                status.HTTP_409_CONFLICT,
                OPENED_A_WEEK_AGO,
                kept_date(form.evening),
            )
        )
    evening = read_date(form.evening)
    if evening is None:
        return await not_made(
            said_as_it_is(
                "family-not-a-date",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                (f"{plan_date!r} is not a date.", "Use the form YYYY-MM-DD."),
                None,
            )
        )
    if evening < state.clock.today():
        return await not_made(
            said_as_it_is(
                "family-passed", status.HTTP_422_UNPROCESSABLE_CONTENT, passed(evening), evening
            )
        )
    if evening > date.max - CALENDAR_MARGIN:
        return await not_made(
            said_as_it_is(
                "family-beyond", status.HTTP_422_UNPROCESSABLE_CONTENT, beyond(evening), evening
            )
        )
    try:
        await require_work(state, evening, budget)
        require_model(graphs)
        made = await make_plan(
            graph_for_a_run(graphs),
            evening,
            state,
            budget=budget,
            run_id=form.run_id,
            basis=form.newest_plan,
        )
        refuse_an_empty_run(made.view)
    except SameRun as same:
        return await repeated(same.run, evening)
    except StaleBasis:
        return await newer_plan(evening)
    except UnknownBasis:
        return await not_made(
            refused_form(
                "family-not-whole",
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                NOT_USED,
                evening,
            )
        )
    except AlreadyPlanning as error:
        return await not_made(
            said_as_it_is(
                "family-already-planning",
                error.status_code,
                planning_sentences(error.run, parent=True),
                evening,
                run_check(FAMILY_PAGE, error.run.run_id, CHECK_ON_THAT_REQUEST),
            )
        )
    except NotSaved as error:
        return await not_made(
            said_as_it_is(
                "family-not-saved",
                error.status_code,
                not_saved_sentences(parent=True, kept=error.kept),
                evening,
            )
        )
    except CouldNotStart as error:
        return await not_made(
            said_as_it_is(
                "family-could-not-start",
                error.status_code,
                (*COULD_NOT_START_SENTENCES, saved_sentence(parent=True)),
                evening,
            )
        )
    except Unconfirmed as unconfirmed:
        said = (UNCONFIRMED, saved_sentence(parent=True))
        return await not_made(
            PlanAnswer(
                "family-unconfirmed",
                status.HTTP_202_ACCEPTED,
                fact(*said),
                said,
                offers_form=False,
                check=run_check(FAMILY_PAGE, unconfirmed.run_id, CHECK_AGAIN),
            )
        )
    except HTTPException as error:
        return await not_made(
            said_as_it_is("family-refused", error.status_code, (str(error.detail),), evening)
        )
    except Exception:
        logger.exception("the plan for %s failed on the way", evening)
        return await not_made(
            said_as_it_is(
                "family-interrupted",
                status.HTTP_409_CONFLICT,
                ended_sentences(INTERRUPTED, parent=True),
                evening,
                elsewhere=ended_sentences(INTERRUPTED, parent=True, where=False),
            )
        )
    if made.view.outcome == OVERTAKEN:
        # A newer plan for the evening was published while this one was being made; the
        # answer says so and shows that plan, never landing as if this press made it.
        return await newer_plan(evening)
    # A run that ended without a plan lands too: the page opens its ended fold, which says why.
    return landed(
        "family-made" if made.view.draft_id is not None else "family-ended-first",
        RedirectResponse("/parent", status_code=status.HTTP_303_SEE_OTHER),
    )


router.add_api_route(
    "/actions/plan",
    plan_from_the_page,
    methods=["POST"],
    response_class=HTMLResponse,
    include_in_schema=False,
    route_class_override=FormRoute,
)


def help_from_the_page(
    request: Request,
    request_id: str,
    state: State,
    step: Annotated[str, Form()] = "",
    response: Annotated[str, Form()] = "",
    update_id: Annotated[str, Form()] = "",
) -> Response:
    """The buttons under a request, I can help, Add an update and Close request, through the
    same path the JSON routes take.

    The words are read with one kind of line ending, as the box counts them, so a line
    break is one character of the cap. The form's id goes with the move, so the same form
    sent again changes nothing; a form with no id moves as one of its own, and one whose id
    no form carries is refused. A move made, or sent again, lands on the page's Help section,
    which takes the focus. A step the family page refuses is said at its top with the
    words as typed: in the request's own box while the request is open there, marked and
    focused when the words are what was refused, with a way to the box when the refusal
    says they are below, and under the problem otherwise. A request whose row can't be read
    is refused there too, 500, before anything is written. A move the file refuses, or one
    whose request can't be read back after its write, is rolled back and answered at once
    on the family page's stand-in, which reads no store, 500, with the words as typed. A
    refusal whose page can't be read keeps its status there, with the words.
    """
    typed = FamilyKept(reply=response)
    try:
        words = kept_words(response) or ""
    except UpdateTooLong as error:
        return refused_on_the_page(
            request,
            state,
            reply_too_long(error.length),
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            typed,
            help_reply=HelpReplyKept(request_id, response, at_reply=True),
        )
    try:
        form = update_id_from(update_id) if update_id else None
    except NotARequestId:
        return refused_on_the_page(
            request,
            state,
            BAD_CHECK_FORM,
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            typed,
            help_reply=HelpReplyKept(request_id, response) if words else None,
        )
    try:
        move_request(state, request_id, step, words or None, form)
    except HTTPException as error:
        said = str(error.detail)
        kept = None
        if said == UPDATE_NEEDS_WORDS:
            kept = HelpReplyKept(request_id, response, at_reply=True)
        elif words:
            kept = HelpReplyKept(request_id, response, below=said in WORDS_BELOW)
        return refused_on_the_page(request, state, said, error.status_code, typed, help_reply=kept)
    except (sqlite3.Error, WrittenUnreadable) as error:
        logger.warning(
            "a parent's move on her request could not be saved: %s", type(error).__name__
        )
        return family_not_shown(
            request,
            state,
            HELP_STEP_NOT_SAVED if words else STEP_NOT_SAVED,
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            kept=typed if words else None,
        )
    return RedirectResponse(FAMILY_HELP, status_code=status.HTTP_303_SEE_OTHER)


router.add_api_route(
    "/actions/help/{request_id}",
    help_from_the_page,
    methods=["POST"],
    response_class=HTMLResponse,
    include_in_schema=False,
    route_class_override=FormRoute,
)


def check_could_not(request: Request, state: ApplicationState, check: CheckState) -> HTMLResponse:
    """The page after a check or a reopening the file refused: the row with the note typed,
    and no word of a check. When the family page cannot be read back either, a plain page
    with the note instead, which reads no store."""
    try:
        return review_page(
            request, state, check=check, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR
        )
    except Exception:
        logger.exception("the family page could not be read back after a failed check")
        return family_not_shown(
            request,
            state,
            check.problem or "",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            kept=FamilyKept(note=check.note),
            title="Check not saved",
        )


def family_not_shown(
    request: Request,
    state: ApplicationState,
    said: str,
    status_code: int,
    *,
    line: str | None = None,
    kept: FamilyKept | None = None,
    title: str = "Family review",
    opening: tuple[str, str] | None = None,
    reason_label: str | None = None,
) -> HTMLResponse:
    """The family page's stand-in, which reads no store: what happened, which page can't be
    shown when a refusal's own page is what failed, and what a parent typed. ``opening`` is a
    plan press's answer as its first sentence, which takes the focus, and the rest.
    ``reason_label`` labels a kept reason in place of the plan box's own label."""
    typed = kept or FamilyKept()
    return templates.TemplateResponse(
        request,
        "family_check_recovery.html",
        {
            "title": title,
            "said": said,
            "line": line,
            "note": typed.note,
            "reply": typed.reply,
            "reason": typed.reason,
            "reason_label": reason_label,
            "opening": opening,
            "marks": state.settings.page_marks,
        },
        status_code=status_code,
    )


def reviewed_once(
    request: Request,
    state: ApplicationState,
    page: Callable[[], HTMLResponse],
    problem: str,
    status_code: int,
    kept: FamilyKept | None = None,
    elsewhere: str | None = None,
    *,
    opening: tuple[str, str] | None = None,
) -> HTMLResponse:
    """A refusal shown on the family page, tried once. When a read for that page fails, its
    stand-in, with the refusal's status, its words as they read without the page (``elsewhere``
    when given), and what was typed: made from what the request already held, so no store is
    called after the failure. ``opening``, a plan press's answer split after its first
    sentence, gives that sentence the focus. Any other failure is not caught here."""
    try:
        return page()
    except (sqlite3.Error, StoreBusy, WriterBusy) as error:
        logger.warning("the family page could not be read for a refusal: %s", type(error).__name__)
        return family_not_shown(
            request,
            state,
            elsewhere or WITHOUT_THE_PAGE.get(problem, problem),
            status_code,
            line=FAMILY_NOT_SHOWN,
            kept=kept,
            opening=opening,
        )


def refused_on_the_page(
    request: Request,
    state: ApplicationState,
    problem: str,
    status_code: int,
    kept: FamilyKept | None = None,
    *,
    check: RunCheck | None = None,
    help_reply: HelpReplyKept | None = None,
    reason_kept: ReasonKept | None = None,
    plan_date_kept: str | None = None,
    offers_plan: bool = True,
    open_plan: str | None = None,
    elsewhere: str | None = None,
    plan_answer: PlanAnswer | None = None,
) -> HTMLResponse:
    """A form action the family page refused, said at its top with ``status_code``,
    ``check`` the link to the run it names, ``help_reply`` a reply to her
    request as typed, and ``reason_kept`` a note about a plan as typed, tried once.
    ``plan_date_kept`` refills the plan form's date, ``offers_plan`` false leaves the plan
    form out, ``open_plan`` opens a plan, and ``elsewhere`` is the problem as its stand-in
    says it. ``plan_answer`` is a plan press's answer, its line made from the page and its
    stand-in words its own, whose first sentence as built takes the focus on both."""
    return reviewed_once(
        request,
        state,
        lambda: review_page(
            request,
            state,
            problem=problem,
            problem_check=check,
            help_reply=help_reply,
            reason_kept=reason_kept,
            status_code=status_code,
            plan_date_kept=plan_date_kept,
            offers_plan=offers_plan,
            open_plan=open_plan,
            plan_answer=plan_answer,
        ),
        problem,
        status_code,
        kept,
        elsewhere if plan_answer is None else " ".join(plan_answer.elsewhere),
        opening=None if plan_answer is None else plan_answer.stand_in(FAMILY_NOT_SHOWN),
    )


def another_rows(basis: str, assignment_id: str) -> bool:
    """Whether a basis names another assignment, or none at all.

    A basis begins with its assignment, so one that begins otherwise was not
    made for this row: a form put together wrong, refused as such, 422,
    before anything is compared, and never taken for a page the facts moved
    past, which is a 409.
    """
    return basis_parts(basis)[0] != assignment_id


def back_to_the_row(said: str, assignment_id: str) -> str:
    """Where a check or a reopening sends a parent: the page, the row, and what happened.
    The id is escaped in the query, and in the fragment too, which a browser undoes to
    find the row, so an id that holds a hash names its row in both."""
    return address(
        FAMILY_PAGE, fragment=f"update-{segment(assignment_id)}", **{said: assignment_id}
    )


def check_actions(assignment_id: str) -> tuple[str, str]:
    """The two routes a check goes through, mark checked and check again, with the id as
    one escaped segment. The server undoes the escaping before it matches, so both routes
    take the id as the rest of the path up to their own ending."""
    base = f"/parent/actions/checks/{segment(assignment_id)}"
    return f"{base}/mark", f"{base}/again"


@router.post(
    "/actions/checks/{assignment_id:path}/mark",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def mark_checked_from_the_page(
    request: Request, assignment_id: str, state: State
) -> Response:
    """Mark checked: a parent records that the discrepancy on one assignment was checked
    with her, and nothing else.

    The form is read whole before anything else: its three fields, each
    once, and nothing more. It carries the basis the row was made against,
    the assignment, the report that began her Done, and each school
    statement of missing, and the last check event the row showed. Under
    the decision lock and the store's, in one transaction that reserves the
    writer before it reads, the basis is worked out again from her events
    and the school's reports as they stand and compared with the form's,
    and the check event with the head: the same check standing already,
    note and all, is already made, with no write and no new day; a basis
    that differs, a record that moved on, or a check another parent made
    with other words, is answered 409 with the row as it stands now and
    the note typed kept; otherwise the check is appended. Whatever is
    refused, the note that could be read comes back with the page. A write
    the file refuses is answered with the page and the note, or with a
    plain page and the note when the page cannot be read either, and never
    with a word of a check. The gate admits only a parent's device to this
    path, so her device is answered 403 before this runs; with the sign-in
    off, whoever is at the keyboard is the family. Her events, the school's
    reports, the plans, and the digest are untouched by any answer here.
    A refusal whose page can't be read keeps its status and the note on the
    family page's stand-in.
    """
    fields, whole = await fields_of(request, CHECK_FIELDS)
    basis = fields.get("basis", "").strip()
    token = fields.get("expected_check_id", "").strip()
    note = fields.get("note", "")
    words = normalize_note(note)
    typed = FamilyKept(note=note)

    def refused(problem: str, code: int, *, field: str | None = None) -> Response:
        check = CheckState(assignment_id, problem=problem, field=field, note=note)
        return reviewed_once(
            request,
            state,
            lambda: review_page(request, state, check=check, status_code=code),
            problem,
            code,
            typed,
        )

    if not whole:
        return await asyncio.to_thread(
            refused, BAD_CHECK_FORM, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    if (
        not basis
        or len(basis) > BASIS_MAX_LENGTH
        or len(token) > TOKEN_MAX_LENGTH
        or another_rows(basis, assignment_id)
    ):
        return await asyncio.to_thread(
            refused, NOT_THIS_ROWS, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    if words is not None and len(words) > CHECK_NOTE_MAX_LENGTH:
        return await asyncio.to_thread(
            refused, CHECK_NOTE_TOO_LONG, status.HTTP_422_UNPROCESSABLE_CONTENT, field="note"
        )
    store = state.project_state

    def checked() -> Checked | AlreadyChecked | CheckConflict:
        return store.mark_checked(
            assignment_id,
            basis,
            words,
            expected_check=token or None,
            basis_now=lambda: statuses_for(store, [assignment_id])[assignment_id].check_basis,
            now=state.clock.now(),
            today=state.clock.today(),
        )

    try:
        async with state.decision_lock:
            result = await worker_to_the_end(checked)
    except UnknownAssignment:
        return await asyncio.to_thread(
            refused_on_the_page, request, state, NOT_ON_RECORD, status.HTTP_404_NOT_FOUND, typed
        )
    except UnknownCheck:
        return await asyncio.to_thread(
            refused, NOT_THIS_ROWS, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    except NoteTooLong:
        return await asyncio.to_thread(
            refused, CHECK_NOTE_TOO_LONG, status.HTTP_422_UNPROCESSABLE_CONTENT, field="note"
        )
    except CouldNotSave:
        logger.exception("the check on %s could not be saved", assignment_id)
        return await asyncio.to_thread(
            check_could_not,
            request,
            state,
            CheckState(assignment_id, problem=CHECK_NOT_SAVED, note=note),
        )
    match result:
        case Checked():
            return RedirectResponse(
                back_to_the_row("checked", assignment_id), status_code=status.HTTP_303_SEE_OTHER
            )
        case AlreadyChecked():
            return RedirectResponse(
                back_to_the_row("checked_already", assignment_id),
                status_code=status.HTTP_303_SEE_OTHER,
            )
        case CheckConflict(head=head):
            marked_since = head is not None and head.operation == CHECKED and head.basis == basis
            moved = marked_since or (None if head is None else head.check_id) != (token or None)
            return await asyncio.to_thread(
                refused, CHECK_MOVED_ON if moved else CHECK_FACTS_CHANGED, status.HTTP_409_CONFLICT
            )


@router.post(
    "/actions/checks/{assignment_id:path}/again",
    response_class=HTMLResponse,
    include_in_schema=False,
)
async def check_again_from_the_page(request: Request, assignment_id: str, state: State) -> Response:
    """Check again: a parent reopens the family's check on one assignment, and nothing else.

    The form carries the check it reopens and the basis its page showed,
    blank when the page showed nothing to check. The check must be this
    assignment's and at the head of its record, and the basis must be the
    one worked out from her events and the school's reports as they stand,
    inside the store's transaction under the decision lock: a record that
    moved on, or facts that moved since the page was made, is answered 409
    with the row as it stands and nothing written. The check reopened
    stays in the record; her update and the school's report are untouched,
    and the row is worth checking together again while her Done stands
    beside a Missing. The gate admits only a parent's device here. A refusal
    whose page can't be read keeps its status on the family page's stand-in.
    """
    fields, whole = await fields_of(request, AGAIN_FIELDS)
    token = fields.get("check_id", "").strip()
    basis = fields.get("basis", "").strip()

    def refused(problem: str, code: int) -> Response:
        check = CheckState(assignment_id, problem=problem)
        return reviewed_once(
            request,
            state,
            lambda: review_page(request, state, check=check, status_code=code),
            problem,
            code,
        )

    if not whole:
        return await asyncio.to_thread(
            refused, BAD_CHECK_FORM, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    if (
        not token
        or len(token) > TOKEN_MAX_LENGTH
        or len(basis) > BASIS_MAX_LENGTH
        or (basis and another_rows(basis, assignment_id))
    ):
        return await asyncio.to_thread(
            refused, NOT_THIS_ROWS, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    store = state.project_state

    def reopened() -> Reopened | CheckConflict:
        return store.check_again(
            assignment_id,
            token,
            expected_basis=basis or None,
            basis_now=lambda: statuses_for(store, [assignment_id])[assignment_id].check_basis,
            now=state.clock.now(),
            today=state.clock.today(),
        )

    try:
        async with state.decision_lock:
            result = await worker_to_the_end(reopened)
    except UnknownAssignment:
        return await asyncio.to_thread(
            refused_on_the_page, request, state, NOT_ON_RECORD, status.HTTP_404_NOT_FOUND
        )
    except UnknownCheck:
        return await asyncio.to_thread(
            refused, NOT_THIS_ROWS, status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    except CouldNotSave:
        logger.exception("the check on %s could not be reopened", assignment_id)
        return await asyncio.to_thread(
            check_could_not, request, state, CheckState(assignment_id, problem=CHECK_NOT_REOPENED)
        )
    match result:
        case Reopened():
            return RedirectResponse(
                back_to_the_row("reopened", assignment_id), status_code=status.HTTP_303_SEE_OTHER
            )
        case CheckConflict(head=head):
            same_check = head is not None and head.check_id == token and head.operation == CHECKED
            return await asyncio.to_thread(
                refused,
                CHECK_FACTS_CHANGED if same_check else CHECK_MOVED_ON,
                status.HTTP_409_CONFLICT,
            )


async def decide_from_the_page(
    request: Request,
    draft_id: str,
    state: State,
    graphs: Graphs,
    decision: Annotated[str, Form()] = "",
    reason: Annotated[str, Form()] = "",
) -> Response:
    """The two buttons under a waiting draft, through the same path the JSON route takes.

    The field is read as text and checked here rather than typed as a literal,
    because the framework's own validation would answer a bad value with a
    JSON error, and a form failure is promised as this page with the problem.
    Every refusal answers with the family page and the reason as typed: in its plan's
    box while the plan waits there with its form, marked and focused when the words are
    what was refused, and under the problem otherwise. The problem leads to the box when
    the words are what was refused or the plan went stale, and its first sentence takes the
    focus whenever the box doesn't. A plan listed under Earlier plans has its fold opened by
    a refusal about it, and no other plan's is. A refusal whose page can't be read keeps its
    status, with the reason as typed, on the family page's stand-in. A store's failure is
    answered by how far the decision went (``decision_store_answer``), and it opens no plan,
    nor does a record that couldn't be read in time.
    """
    typed = FamilyKept(reason=reason)
    words = reason.strip()
    kept = ReasonKept(draft_id, reason) if words else None
    if decision not in DECISIONS:
        return await asyncio.to_thread(
            refused_on_the_page,
            request,
            state,
            f"{decision!r} is not one of the two buttons, approve or refuse.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            typed,
            reason_kept=kept,
            open_plan=draft_id,
        )
    if len(words) > REASON_MAX_LENGTH:
        return await asyncio.to_thread(
            refused_on_the_page,
            request,
            state,
            f"A reason is at most {REASON_MAX_LENGTH} characters; this one is {len(words)}.",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            typed,
            reason_kept=ReasonKept(draft_id, reason, at_reason=True),
            open_plan=draft_id,
        )
    decided = DecisionRequest(approved=decision == "approve", reason=words or None)
    trace = DecisionTrace()
    try:
        await decide_draft(state, graphs.build, draft_id, decided, trace=trace)
    except DECISION_STORE_FAILURES as error:
        return await asyncio.to_thread(
            decision_store_answer, request, state, error, trace, decided, typed, kept
        )
    except HTTPException as error:
        if trace.returned and not trace.read_back:
            # The write returned, so its decision is recorded: only the read after it ran
            # past the store's wait.
            return await asyncio.to_thread(
                decision_store_answer,
                request,
                state,
                error.__cause__ or error,
                trace,
                decided,
                typed,
                kept,
            )
        if kept is not None and isinstance(error, PlanGoneStale):
            kept = ReasonKept(draft_id, reason, stale=True)
        # A refusal is about the plan and names it. A record that couldn't be read in time
        # is the store's failure, 503, and names none.
        refusal = error.status_code < status.HTTP_500_INTERNAL_SERVER_ERROR
        return await asyncio.to_thread(
            refused_on_the_page,
            request,
            state,
            str(error.detail),
            error.status_code,
            typed,
            reason_kept=kept,
            open_plan=draft_id if refusal else None,
        )
    return RedirectResponse("/parent", status_code=status.HTTP_303_SEE_OTHER)


DECISION_RECORDED: Final[Mapping[bool, str]] = {
    True: "Your decision was recorded: this plan is approved.",
    False: "Your decision was recorded: you asked for a change to this plan.",
}
"""What a decision this press made says, by its button, once the table is known to hold it."""
A_DECISION_RECORDED: Final = "A decision on this plan is recorded."
"""What a decision the table holds says when it isn't known to be this press's: one the thread
held from an earlier press, or another choice, or other words."""
DECISION_UNKNOWN: Final = "Blossom couldn't tell whether a decision on this plan was recorded."
"""What a decision's write that raised says when its record shows no decision as the table
records one, waiting, closed another way, gone or inconsistent, or can't be read again: a
decision the thread holds can still be recorded later, so no more is said."""
NOTE_AS_TYPED: Final = "Your note, as typed"
"""The label of a note kept on these answers, which says nothing of its being saved."""
CHOICES: Final[Mapping[bool, str]] = {True: "approved", False: "rejected"}
"""What the table records for each button."""


def decision_on_record(record: DraftRecord) -> bool:
    """Whether ``record`` holds a decision as the table records one: approved with an
    approval's status, or rejected with a draft's, published, and stamped. Anything else is
    waiting, closed another way, or a decision its other columns don't bear out."""
    return (
        record.published
        and record.decided_at is not None
        and (record.decision, record.status)
        in {
            ("approved", DraftStatus.APPROVED_FOR_MANUAL_SEND),
            ("rejected", DraftStatus.DRAFT),
        }
    )


def decision_store_answer(
    request: Request,
    state: ApplicationState,
    error: BaseException,
    trace: DecisionTrace,
    decided: DecisionRequest,
    typed: FamilyKept,
    kept: ReasonKept | None,
) -> HTMLResponse:
    """A decision whose store failed, answered by how far it went.

    Before the decision's write began, nothing can have been recorded: the record couldn't be
    read in time when the failure was busy, and the household's records couldn't be read
    otherwise, 503, on the family page tried once. After the write returned, its decision is
    recorded. After it raised, only the record read once more can show a decision recorded,
    as this press's when it finished no decision the thread held and its choice and words
    are the ones recorded. These are said on the stand-in, with nothing more read: a
    decision recorded, 503, or that it can't be told, 500. The note is kept as typed unless
    it is known to be stored. One warning names the failure's kind."""
    kind = type(error).__name__
    if not trace.began:
        logger.warning("a decision's record could not be read: %s", kind)
        busy = not isinstance(error, sqlite3.Error) or busy_file(error)
        return refused_on_the_page(
            request,
            state,
            RECORD_TOO_SLOW if busy else RECORDS_UNREAD,
            status.HTTP_503_SERVICE_UNAVAILABLE,
            typed,
            reason_kept=kept,
        )
    if trace.returned:
        logger.warning("a decision recorded could not be read back: %s", kind)
        return decision_recorded(request, state, decided, ours=not trace.resumed, typed=typed)
    unread = f"; its record could not be read again: {trace.unread}" if trace.unread else ""
    logger.warning("a decision's write failed: %s%s", kind, unread)
    record = trace.record
    if trace.unread is None and record is not None and decision_on_record(record):
        ours = (
            not trace.resumed
            and record.decision == CHOICES[decided.approved]
            and record.reason == decided.reason
        )
        return decision_recorded(request, state, decided, ours=ours, typed=typed)
    return family_not_shown(
        request,
        state,
        DECISION_UNKNOWN,
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        line=FAMILY_NOT_SHOWN,
        kept=typed,
        reason_label=NOTE_AS_TYPED,
    )


def decision_recorded(
    request: Request,
    state: ApplicationState,
    decided: DecisionRequest,
    *,
    ours: bool,
    typed: FamilyKept,
) -> HTMLResponse:
    """A decision the table holds, said on the stand-in, 503: this press's by its button, with
    no note, since its words are stored with it; or one not known to be this press's, with the
    note as typed."""
    return family_not_shown(
        request,
        state,
        DECISION_RECORDED[decided.approved] if ours else A_DECISION_RECORDED,
        status.HTTP_503_SERVICE_UNAVAILABLE,
        line=FAMILY_NOT_SHOWN,
        kept=None if ours else typed,
        reason_label=NOTE_AS_TYPED,
    )


router.add_api_route(
    "/actions/decide/{draft_id}",
    decide_from_the_page,
    methods=["POST"],
    response_class=HTMLResponse,
    include_in_schema=False,
    route_class_override=FormRoute,
)
