# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The daily homework check-in on her week: its status, her review, her reminders.

These routes are mounted only on a check-in trial copy, a sample week started with
``BLOSSOM_CHECK_IN_TRIAL`` on. Anywhere else none of their addresses answers, and her week
is handed nothing to draw a check-in with.

Everything here decides by the rules in ``blossom.check_in`` and keeps what it keeps in the
check-in store, beside her reports and never among them. One evaluation serves her week, the
status answer, her review press and a reminder: one reading of the record, today's
acknowledgments, the device, and the day's marks; an evaluation that finds the day complete
records it once. All of it happens under one hold of the record's own lock, so homework
saved meanwhile, by whatever route, lands before the reading or after the mark and never
between them. A press of hers and a send also run under the application's decision lock, the
lock her update holds around its own compare and write. Locks are taken in one order: the
decision lock, the record's, the check-in store's.

The status answer is what her page's script asks for: it carries the badge, the folded line
and the check-in as the server draws it, so the list and the badge follow one answer. The
badge is the enrolled device's alone: any other device is answered none. A reminder is
handed to the transport the application was started with, in three steps: the rule and the
send's row under the lock, the request outside it, the answer under it again. It opens the
address the trial copy was set to, whoever sent it. A transport says whether it reaches
Apple, each send is kept with that, and every answer said of one names Apple or says it was
simulated.
No address of a device, no key and no homework text is logged or sent to any page.
"""

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Final
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.datastructures import QueryParams

from blossom.agent.runs import worker_to_the_end
from blossom.check_in import (
    ALREADY_REMINDED,
    COMPLETED,
    NO_DEVICE,
    SEND,
    STALE_LINES,
    STILL_OPEN,
    UP_TO_DATE,
    WEEKEND,
    CheckIn,
    Reviewed,
    Row,
    added_line,
    badge,
    changed_line,
    completes,
    done_line,
    folded_line,
    reminder_decision,
    reviewed_rows,
    row_words,
    stale_line,
    todays_check_in,
)
from blossom.dependencies import ApplicationState, get_application_state
from blossom.household import wants_a_page
from blossom.noticing import Everything, read_everything
from blossom.routes.forms import bounded_body, declared_length, fields_of
from blossom.routes.navigation import WEEK_PAGE, address, update_choice_anchor
from blossom.routes.student import (
    CHECK_IN_ANCHOR,
    CHECK_IN_VIEW,
    HersAlone,
    ReturnLink,
    report_actions,
    student_page,
    unavailable_page,
)
from blossom.stores.check_in import CheckInStore, DayRecord, Device
from blossom.stores.drafts import StoreBusy, WriterBusy
from blossom.templating import page_templates
from blossom.web_push import (
    APPLE,
    CHECK_IN_PATH,
    PushAnswer,
    PushRequest,
    apple_push_endpoint,
    check_in_address,
    device_keys,
    key_from_text,
    public_key_text,
    push_request,
    reminder_message,
)

logger = logging.getLogger(__name__)
templates = page_templates()

State = Annotated[ApplicationState, Depends(get_application_state)]

PARTIAL: Final = "student_check_in.html"
"""The template that draws the check-in and the reminders controls, on her week and alone."""
SCRIPT_FILE: Final = Path(__file__).resolve().parent.parent / "templates" / "check_in.js"
"""The page's script, kept beside the templates so that only this module's route serves it."""
STATUS: Final = "/student/check-in/status"
SCRIPT: Final = "/student/check-in/script.js"
REMINDERS_ANCHOR: Final = "reminders"
"""The id of the reminders controls on her week, where a Stop press lands."""
DEVICE_HEADER: Final = "X-Check-In-Device"
"""The header a page's script names its own device in: the SHA-256 of its push endpoint."""
DEVICE_ID: Final = re.compile(r"[0-9a-f]{64}")
SUBSCRIPTION_LIMIT: Final = 4096
"""The most bytes a subscription's JSON may be."""
SUBSCRIPTION_FIELDS: Final = frozenset({"endpoint", "p256dh", "auth"})
REVIEW_FIELDS: Final = frozenset({"day", "shown"})
"""The fields her review form sends, each once."""
SHOWN_ROWS: Final = 64
"""The most rows a review form may show."""
SHOWN_BYTES: Final = 16 * 1024
"""The most bytes a review form's rows may be."""
ID_LENGTH: Final = 200
"""The most characters of an id a review form's row may carry."""
TEST_SECONDS: Final = 60
"""How long the push service may hold a test message."""
LEAST_SECONDS: Final = 60
"""The least time the push service is asked to hold a reminder."""
REMINDERS_END: Final = time(21, 0)
"""When a day's undelivered reminder stops being worth showing, in the household's zone."""
REMINDER_TOPIC: Final = "check-in"
TEST_TOPIC: Final = "check-in-test"
"""A newer message of a topic replaces an undelivered one, so each kind has its own."""
STAND_IN_CONTACT: Final = "mailto:stand-in@blossom.invalid"
"""Who a message says it is from when no contact is set, which only the stand-in transport
allows: a reserved name nothing can be written to, in a message that is never sent."""

NOT_HERS: Final = "Sign in as the student to use the check-in."
ON: Final = "Reminders are on for this device."
OTHER_DEVICE: Final = "Reminders are on for another device."
OFF: Final = "Reminders are off for this device."
DENIED: Final = "Reminders are off. To turn them on, allow notifications for Blossom in Settings."
HOME_SCREEN: Final = "To get reminders, add Blossom to your Home Screen and open it from there."
DID_NOT_GO_THROUGH: Final = "That did not go through. Try again."
"""What the page's script says when a press of hers got no answer it could read."""
NOT_ENROLLED: Final = "That device could not be enrolled, so nothing was changed."
TEST_TOO_SOON: Final = "The last test was less than a minute ago. Try again in a minute."
APPLE_ACCEPTED: Final = "Apple accepted the {kind}."
APPLE_REFUSED: Final = "Apple refused the {kind}: {reason}."
APPLE_UNKNOWN: Final = "Blossom could not tell whether Apple accepted the {kind}."
SHOULD_ARRIVE: Final = " It should arrive within a minute."
"""What is said after an accepted test, for her to watch for it."""
SIMULATED_ACCEPTED: Final = "Simulated: nothing was sent to Apple, and no {kind} will arrive."
SIMULATED_REFUSED: Final = "Simulated refusal of the {kind}: {reason}. Nothing was sent to Apple."
SIMULATED_UNKNOWN: Final = "Simulated: the {kind} got no answer. Nothing was sent to Apple."
NO_REASON: Final = "no reason given"
REMINDER: Final = "reminder"
TEST: Final = "test"
"""The two kinds of message a send is kept as."""
CANNOT_BE_MADE: Final = "A message could not be made for the enrolled device, so nothing was sent."
NOT_SENT: Final = {
    NO_DEVICE: "No device is enrolled, so nothing was sent.",
    WEEKEND: "There is no check-in on a weekend, so nothing was sent.",
    UP_TO_DATE: "Nothing is open today, so nothing was sent.",
    COMPLETED: "Today's check-in is completed, so nothing was sent.",
    ALREADY_REMINDED: "Today already had its reminder, so nothing more was sent.",
}
"""What a press for today's reminder is told when the rule sends nothing."""
TOO_SOON: Final = "too_soon"
"""The decision for a test message asked for within a minute of the last."""
NOT_MADE: Final = "not_made"
"""The decision for a device whose kept key or address no message can be made for."""
FORM_NOT_READ: Final = "That form could not be read, so nothing was reviewed."
REVIEW_NOT_SAVED: Final = "Review not saved"
DROPPED: Final = (
    "This response was dropped on purpose by the trial page. Open My week to see what was saved."
)
UPDATE_FIRST: Final = "Update anything that changed, then review the rest."
KEEPS: Final = "This keeps your updates and notes as they are."


class HersToCheckIn(HersAlone):
    """The check-in's status, her review and her reminders: hers alone."""

    refusal = NOT_HERS


router = APIRouter(prefix="/student/check-in", tags=["check-in"])
hers = APIRouter(route_class=HersToCheckIn)


@dataclass(frozen=True)
class Evaluation:
    """Today's check-in at one reading of the record, with the device and the day's marks."""

    check_in: CheckIn
    device: Device | None
    day: DayRecord

    @property
    def completed(self) -> bool:
        """Whether the day's check-in has been found complete."""
        return self.day.completed_at is not None

    @property
    def shown(self) -> bool:
        """Whether there is a check-in to show: a device enrolled, on a school day."""
        return self.device is not None and self.check_in.school_day


@dataclass(frozen=True)
class RowView:
    """One open row of the check-in as the page draws it."""

    assignment_id: str
    course: str
    title: str
    words: str
    due: str
    update: str
    seen: str
    standing_id: str | None
    head_id: str
    reported: bool
    note: str
    unreadable: bool
    report_action: str
    change_href: str


@dataclass(frozen=True)
class Sent:
    """What a press for a reminder or a test message came to."""

    decision: str
    """``send`` when a message was handed to the transport; otherwise why none was."""
    outcome: str | None
    """``accepted``, ``refused`` or ``unknown`` for a message handed over; never that it
    arrived."""
    said: str
    """One sentence about it, for the page that asked."""


@dataclass(frozen=True)
class Ready:
    """A message made and its send kept, ready to hand to the transport."""

    request: PushRequest
    send_id: int
    device_id: str
    today: date


def kept(state: ApplicationState) -> CheckInStore:
    """The check-in store, which a check-in trial copy always has."""
    store = state.check_in
    if store is None:
        msg = "the check-in store is opened only on a check-in trial copy"
        raise RuntimeError(msg)
    return store


def read_record(state: ApplicationState) -> Everything:
    """One reading of the record, for one evaluation."""
    with state.project_state.reading():
        return read_everything(state.project_state, state.project_state)


def evaluate(state: ApplicationState, today: date, *, record: bool = True) -> Evaluation:
    """Today's check-in from one reading of the record, with completion recorded when this
    evaluation is the one that finds the day complete. With ``record`` false nothing is
    written: the trial page looks at the day without being the one that completes it.

    The record's own lock is held from the reading to the mark, so no writer of the record
    puts homework on it in between, the screenshot save included, which takes no decision
    lock. The reading's transaction has ended by the mark: the two stores share a file, and
    one left open there would keep the mark waiting.

    Her week calls this from a worker thread, where the decision lock cannot be taken. The
    completion write is safe without it: the store keeps the first completion of a day and
    ignores every later one in a single statement, so two evaluations that both find the day
    complete leave the first one's time and list, whichever order they land in.
    """
    store = kept(state)
    with state.project_state.exclusively():
        everything = read_record(state)
        device = store.device()
        check_in = todays_check_in(everything, today, store.acknowledged(today))
        day = store.day(today)
        if record and completes(
            check_in, enrolled=device is not None, already_completed=day.completed_at is not None
        ):
            store.mark_completed(today, state.real_clock.now(), check_in.listed)
            day = store.day(today)
    return Evaluation(check_in=check_in, device=device, day=day)


def row_view(row: Row, today: date) -> RowView:
    """One open row as the page draws it: its three lines, and where its buttons go."""
    said = row_words(row, today)
    name = row.assignment.assignment_id
    report, _ = report_actions(name)
    return RowView(
        assignment_id=name,
        course=row.assignment.course,
        title=row.assignment.title,
        words=said.title,
        due=said.due,
        update=said.update,
        seen=said.seen,
        standing_id=row.standing_id,
        head_id=row.head_id or "",
        reported=row.status is not None,
        note=row.note or "",
        unreadable=row.unreadable,
        report_action=report,
        change_href=address(WEEK_PAGE, fragment=update_choice_anchor(name), change=name),
    )


def block_of(
    found: Evaluation, today: date, *, unfolded: bool, said: Sequence[str] = ()
) -> dict[str, object] | None:
    """What the check-in's template draws: the folded line, or the block unfolded with its
    open rows and the form that reviews them. ``None`` when there is no check-in to show."""
    if not found.shown:
        return None
    rows = [row_view(row, today) for row in found.check_in.open]
    return {
        "unfolded": unfolded,
        "line": folded_line(
            found.check_in,
            completed=found.completed,
            listed_at_completion=found.day.listed_at_completion,
        ),
        "rows": rows,
        "said": list(said),
        "since": found.completed and bool(rows),
        "done": done_line(found.check_in.updated, found.check_in.reviewed)
        if found.completed and not rows
        else None,
        "day": today.isoformat(),
        "shown": json.dumps(
            [[row.assignment_id, row.standing_id, row.seen] for row in rows],
            separators=(",", ":"),
        ),
        "open_href": CHECK_IN_PATH,
        "review_action": f"{router.prefix}/review",
        "view": CHECK_IN_VIEW,
        "anchor": CHECK_IN_ANCHOR,
        "update_first": UPDATE_FIRST,
        "keeps": KEEPS,
    }


def small_count(text: str | None) -> int:
    """A count an address carries, read only to choose a sentence: 0 to ``SHOWN_ROWS``."""
    if text is None or not (text.isascii() and text.isdigit()) or len(text) > 2:
        return 0
    return min(int(text), SHOWN_ROWS)


def review_said(query: QueryParams) -> list[str]:
    """The sentences a review press's answer says, chosen by the small values its redirect
    carried and by nothing else."""
    stale = query.get("stale")
    if stale in STALE_LINES:
        return [stale_line(stale)]
    changed, added = small_count(query.get("changed")), small_count(query.get("added"))
    return [
        *([changed_line(changed)] if changed else []),
        *([added_line(added)] if added else []),
    ]


def her_week(
    request: Request,
    state: ApplicationState,
    today: date,
    *,
    unfolded: bool | None = None,
) -> Mapping[str, object]:
    """The check-in's part of her week, from an evaluation made as the page is drawn, so
    homework saved since the page read the record is on it: the reminders controls, and the
    check-in while a device is enrolled on a school day, folded unless the address or the
    caller asks for it unfolded."""
    asked = request.query_params.get("check_in")
    opened = asked == "open" if unfolded is None else unfolded
    found = evaluate(state, today)
    key = state.push_key
    return {
        "still_open": None,
        "block": block_of(
            found, today, unfolded=opened, said=review_said(request.query_params) if opened else ()
        ),
        "status": STATUS,
        "script": SCRIPT,
        "reminders": {
            "anchor": REMINDERS_ANCHOR,
            "enrolled": found.device is not None,
            "said": OFF if asked == "stopped" else HOME_SCREEN,
            "on": ON,
            "other": OTHER_DEVICE,
            "denied": DENIED,
            "home_screen": HOME_SCREEN,
            "failed": DID_NOT_GO_THROUGH,
            "public_key": "" if key is None else public_key_text(key_from_text(key)),
            "remind": f"{router.prefix}/remind",
            "test": f"{router.prefix}/test",
            "stop": f"{router.prefix}/stop",
            "stopped": address(WEEK_PAGE, check_in="stopped"),
            "week": WEEK_PAGE,
        },
    }


def status_now(state: ApplicationState, asking: str | None, unfolded: bool) -> dict[str, object]:
    """The status answer at one reading of the record, with this device's asking remembered."""
    today = state.clock.today()
    found = evaluate(state, today)
    kept(state).note_refresh(asking, state.real_clock.now())
    block = block_of(found, today, unfolded=unfolded)
    this_device = found.device is not None and asking == found.device.device_id
    return {
        "day": today.isoformat(),
        "enrolled": found.device is not None,
        "this_device": this_device,
        "line": None if block is None else block["line"],
        "open": len(found.check_in.open) if found.shown else 0,
        "done": found.shown and found.completed and not found.check_in.open,
        "badge": badge(
            found.check_in,
            enrolled=this_device,
            reminded=found.day.reminded_at is not None,
            completed=found.completed,
        ),
        "block": ""
        if block is None
        else templates.get_template(PARTIAL).render(part="block", block=block).strip(),
    }


@hers.get("/status")
async def check_in_status(request: Request, state: State) -> JSONResponse:
    """What her page's script asks for on load and when the page comes back into view: the
    day, whether a device is enrolled and whether it is this one, the folded line, how many
    rows are open, whether the check-in is done, the badge, and the check-in as the server
    draws it, unfolded when ``unfolded=1``. On a weekend, or with no device, there is no
    line, nothing open, no badge and no block. The badge is 1 only by the rule and only for
    the enrolled device: a refresh never raises it, and any other device, or one that names
    no subscription, is answered 0."""
    header = request.headers.get(DEVICE_HEADER, "")
    asking = header if DEVICE_ID.fullmatch(header) else None
    unfolded = request.query_params.get("unfolded") == "1"
    async with state.decision_lock:
        answer = await worker_to_the_end(lambda: status_now(state, asking, unfolded))
    return JSONResponse(answer)


def review_read(fields: Mapping[str, str]) -> tuple[date, list[tuple[str, str | None, str]]] | None:
    """Her review form as its day and the rows it showed, or ``None`` when either cannot be
    read: a day that is no date, or rows that are not a bounded list of an assignment's id,
    the id of a report or none, and a row's digest."""
    shown = fields.get("shown", "")
    if len(shown.encode("utf-8")) > SHOWN_BYTES:
        return None
    try:
        day = date.fromisoformat(fields.get("day", ""))
        read = json.loads(shown)
    except (ValueError, RecursionError):
        return None
    if not isinstance(read, list) or len(read) > SHOWN_ROWS:
        return None
    rows: list[tuple[str, str | None, str]] = []
    for row in read:
        if not isinstance(row, list) or len(row) != 3:
            return None
        name, standing, seen = row
        if not (isinstance(name, str) and isinstance(seen, str)):
            return None
        if not (standing is None or isinstance(standing, str)):
            return None
        if max(len(name), len(seen), len(standing or "")) > ID_LENGTH:
            return None
        rows.append((name, standing, seen))
    return day, rows


def review_now(
    state: ApplicationState, day: date, shown: Sequence[tuple[str, str | None, str]]
) -> Reviewed:
    """Her review press, under the decision lock: what the form may acknowledge of the
    check-in as it stands, the acknowledgments, then the completion check, all under one hold
    of the record's lock, so the three are about one record."""
    store = kept(state)
    today = state.clock.today()
    with state.project_state.exclusively():
        check_in = evaluate(state, today, record=False).check_in
        reviewed = reviewed_rows(check_in, form_day=day, today=today, shown=shown)
        if reviewed.acknowledge:
            store.acknowledge(today, reviewed.acknowledge, state.real_clock.now())
        evaluate(state, today)
    return reviewed


@hers.post("/review", response_class=HTMLResponse, include_in_schema=False)
async def review(request: Request, state: State) -> Response:
    """Her "I reviewed the rest" press. The form carries the day its page was drawn for and
    the rows it showed. A row is acknowledged only when the form is today's, the row is
    still open, and what stands is what the form showed; nothing is written to her reports.
    The answer is her week with the check-in unfolded, told by small numbers how many rows
    changed or were added meanwhile, or that the page was from another day. A form that
    cannot be read reviews nothing, 422. A write the file refuses acknowledges nothing,
    500, and says the check-in is still open. When the trial page's switch is set, the
    acknowledgments are written and this one answer is a bare 503 that says so."""
    fields, whole = await fields_of(request, REVIEW_FIELDS)
    read = review_read(fields) if whole else None
    if read is None:
        return await asyncio.to_thread(
            lambda: student_page(
                request,
                state,
                problem=FORM_NOT_READ,
                pressed=True,
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                check_in=lambda today: her_week(request, state, today, unfolded=True),
            )
        )
    day, shown = read
    try:
        async with state.decision_lock:
            reviewed = await worker_to_the_end(lambda: review_now(state, day, shown))
    except (sqlite3.Error, StoreBusy, WriterBusy) as error:
        return unavailable_page(
            request,
            state,
            error,
            heading=REVIEW_NOT_SAVED,
            alert=STILL_OPEN,
            again=None,
            ways_back=[ReturnLink(WEEK_PAGE, "Back to my week")],
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    if kept(state).take_drop():
        return PlainTextResponse(DROPPED, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return RedirectResponse(
        address(
            WEEK_PAGE,
            fragment=CHECK_IN_ANCHOR,
            check_in="open",
            changed=str(min(len(reviewed.changed), SHOWN_ROWS)) if reviewed.changed else None,
            added=str(min(len(reviewed.added), SHOWN_ROWS)) if reviewed.added else None,
            stale=reviewed.stale,
        ),
        status_code=status.HTTP_303_SEE_OTHER,
    )


async def subscription_of(request: Request) -> tuple[str, str, str] | None:
    """A browser's push subscription from a small JSON body, or ``None``: its endpoint, an
    https address on Apple's push service, and its key and secret as the base64url text of
    a point on the curve and of 16 octets."""
    declared = declared_length(request.headers.get("content-length", ""))
    if declared is None or declared > SUBSCRIPTION_LIMIT:
        return None
    raw = await bounded_body(request, declared)
    if raw is None:
        return None
    try:
        read = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(read, dict) or read.keys() != SUBSCRIPTION_FIELDS:
        return None
    endpoint, p256dh, auth = read["endpoint"], read["p256dh"], read["auth"]
    if not (isinstance(endpoint, str) and isinstance(p256dh, str) and isinstance(auth, str)):
        return None
    if not apple_push_endpoint(endpoint):
        return None
    try:
        device_keys(p256dh, auth)
    except ValueError:
        return None
    return endpoint, p256dh, auth


@hers.post("/remind", include_in_schema=False)
async def remind(request: Request, state: State) -> JSONResponse:
    """Her "Remind me to check in" press: keep this device's push subscription as the one
    enrolled, in place of any other. A subscription that is not whole, or not on Apple's
    push service, is refused, 422, and nothing is changed."""
    read = await subscription_of(request)
    if read is None:
        return JSONResponse(
            {"said": NOT_ENROLLED}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    endpoint, p256dh, auth = read
    async with state.decision_lock:
        await worker_to_the_end(
            lambda: kept(state).enroll(endpoint, p256dh, auth, state.real_clock.now())
        )
    return JSONResponse({"said": ON})


@hers.post("/stop", include_in_schema=False)
async def stop(request: Request, state: State) -> Response:
    """Her "Stop reminders" press: remove the enrolled device. A form's press is sent back
    to her week, which then shows no check-in; the page's script is answered in JSON."""
    async with state.decision_lock:
        await worker_to_the_end(kept(state).stop)
    if wants_a_page(request):
        return RedirectResponse(
            address(WEEK_PAGE, fragment=REMINDERS_ANCHOR, check_in="stopped"),
            status_code=status.HTTP_303_SEE_OTHER,
        )
    return JSONResponse({"said": OFF})


@hers.post("/test", include_in_schema=False)
async def send_test(state: State) -> JSONResponse:
    """Her "Send me a test" press: one test message, with no badge, at most once a minute.
    With no device enrolled it says reminders are off, 409; within a minute of the last, 429.
    Otherwise the answer says Apple accepted the test, refused it, or that Blossom could
    not tell, or that the test was simulated: never that it arrived."""
    sent = await send_reminder(state, test=True)
    refusals = {
        TOO_SOON: status.HTTP_429_TOO_MANY_REQUESTS,
        NO_DEVICE: status.HTTP_409_CONFLICT,
        NOT_MADE: status.HTTP_409_CONFLICT,
    }
    return JSONResponse(
        {"said": sent.said}, status_code=refusals.get(sent.decision, status.HTTP_200_OK)
    )


def seconds_left(now: datetime, zone: ZoneInfo) -> int:
    """How long the push service may hold today's reminder: the seconds from ``now`` to nine
    at night in the household's zone, and never less than a minute."""
    local = now.astimezone(zone)
    end = datetime.combine(local.date(), REMINDERS_END, tzinfo=zone)
    return max(LEAST_SECONDS, int((end - local).total_seconds()))


def prepared(state: ApplicationState, via: str, *, test: bool) -> Ready | Sent:
    """The first step of a send, under the decision lock: apply the rule, and when it sends,
    make the message, keep the send with what carries it and its answer unknown, and for a
    reminder mark the day reminded. The message opens the address the trial copy was set
    to. Nothing is kept for a message that is not handed over."""
    store = kept(state)
    today = state.clock.today()
    now = state.real_clock.now()
    device = store.device()
    if test:
        if device is None:
            return Sent(NO_DEVICE, None, OFF)
        if not store.test_allowed(now):
            return Sent(TOO_SOON, None, TEST_TOO_SOON)
    else:
        found = evaluate(state, today)
        decision = reminder_decision(
            found.check_in,
            enrolled=device is not None,
            reminded=found.day.reminded_at is not None,
            completed=found.completed,
        )
        if decision != SEND:
            return Sent(decision, None, NOT_SENT[decision])
    if device is None or state.push_key is None:
        return Sent(NO_DEVICE, None, NOT_SENT[NO_DEVICE])
    ttl = TEST_SECONDS if test else seconds_left(now, state.clock.zone)
    try:
        # The settings refuse a start without an address a reminder can open.
        opens = check_in_address(state.settings.check_in_address or "")
        message = reminder_message(opens, badge=not test)
        ua_public, secret = device_keys(device.p256dh, device.auth)
        request = push_request(
            endpoint=device.endpoint,
            ua_public=ua_public,
            auth_secret=secret,
            message=message,
            key=key_from_text(state.push_key),
            subject=state.settings.check_in_contact or STAND_IN_CONTACT,
            ttl=ttl,
            topic=TEST_TOPIC if test else REMINDER_TOPIC,
            now=int(now.timestamp()),
        )
    except ValueError:
        return Sent(NOT_MADE, None, CANNOT_BE_MADE)
    send_id = store.record_send(TEST if test else REMINDER, via, now, now + timedelta(seconds=ttl))
    if test:
        store.note_test(now)
    else:
        store.mark_reminded(today, now)
    return Ready(request=request, send_id=send_id, device_id=device.device_id, today=today)


def answer_kept(state: ApplicationState, ready: Ready, answer: PushAnswer, *, test: bool) -> None:
    """The last step of a send, under the decision lock: keep the answer; take back the
    day's reminder mark when a reminder was refused; and remove the device when the push
    service says its subscription is gone, if it is still the one enrolled."""
    store = kept(state)
    store.record_answer(ready.send_id, answer.outcome, answer.reason)
    if not test and answer.outcome == "refused":
        store.clear_reminded(ready.today)
    if answer.gone:
        store.stop_if(ready.device_id)


def said_of(kind: str, via: str, outcome: str, reason: str | None) -> str:
    """One sentence about a message handed over, by what carried it: accepted, refused with
    the reason given, or unknown. One Apple was handed names Apple; any other says it was
    simulated."""
    apples = via == APPLE
    if outcome == "accepted":
        arrives = SHOULD_ARRIVE if apples and kind == TEST else ""
        return (APPLE_ACCEPTED if apples else SIMULATED_ACCEPTED).format(kind=kind) + arrives
    if outcome == "refused":
        refused = APPLE_REFUSED if apples else SIMULATED_REFUSED
        return refused.format(kind=kind, reason=reason or NO_REASON)
    return (APPLE_UNKNOWN if apples else SIMULATED_UNKNOWN).format(kind=kind)


async def send_reminder(state: ApplicationState, *, test: bool) -> Sent:
    """Send today's reminder, or a test message, to the enrolled device, and say what came
    of it.

    A reminder is sent only when the rule says so: a device enrolled, a school day,
    something open, the day not completed and not reminded already. A test needs a device
    and a minute since the last. The send is three steps. Under the decision lock, the rule
    is applied and, when it sends, the send is kept with its answer unknown and a reminder's
    day is marked reminded. The lock is let go and the message is handed to the transport,
    once. Under the lock again the answer is kept: a refused reminder clears the day's
    mark, and a subscription that is gone removes the device if it is still the same one.
    A transport that fails, or a request that ends before its answer, leaves the answer
    unknown and the day reminded, so nothing is sent twice.
    """
    transport = state.push_transport
    if transport is None:
        msg = "a push transport is made only on a check-in trial copy"
        raise RuntimeError(msg)
    async with state.decision_lock:
        ready = await worker_to_the_end(lambda: prepared(state, transport.via, test=test))
    if isinstance(ready, Sent):
        return ready
    try:
        answer = await asyncio.to_thread(transport.send, ready.request)
    except Exception as error:
        # Logged by its kind alone: an error's words can hold the address it was sent to.
        logger.warning("a check-in message got no answer: %s", type(error).__name__)
        answer = PushAnswer("unknown", None, gone=False)
    async with state.decision_lock:
        await worker_to_the_end(lambda: answer_kept(state, ready, answer, test=test))
    said = said_of(TEST if test else REMINDER, transport.via, answer.outcome, answer.reason)
    return Sent(SEND, answer.outcome, said)


@router.get("/script.js", include_in_schema=False)
def script() -> Response:
    """The script her week loads on a check-in trial copy. It holds no data, so a parent
    may read it too."""
    return Response(SCRIPT_FILE.read_bytes(), media_type="text/javascript")


router.include_router(hers)
