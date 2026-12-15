# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The check-in trial page: what a parent testing the daily homework check-in reads, and
the few presses a tester needs.

These routes are mounted only on a check-in trial copy, a sample week started with
``BLOSSOM_CHECK_IN_TRIAL`` on. Anywhere else none of their addresses answers. They sit in
the family's tree, so the gate keeps them to a parent and refuses a press from another
origin.

The page is read under the application's decision lock: one evaluation by the rules her
pages use, the day's check-in and saved homework as her pages record them, and what the
check-in store keeps. It names the
enrolled device by its push service's host, the first characters of its id and when it was
enrolled; the address, the key and the secret of a device are never handed to the template.
Titles of assignments are shown, as any family page shows them, and nothing here logs.

Each press does its work under the decision lock and answers with a redirect back to the
page, carrying one word from a closed set that picks the sentence the page says. The press
for today's reminder goes through the same send her own routes use, which takes the lock
itself, applies the rule first, and says when it sent nothing.
"""

import re
from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Final
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from blossom.agent.runs import worker_to_the_end
from blossom.check_in import SEND, Row, badge, row_words
from blossom.clock import spoken_day, spoken_time
from blossom.dependencies import ApplicationState, get_application_state
from blossom.routes.check_in import (
    CANNOT_BE_MADE,
    NO_REASON,
    NOT_MADE,
    NOT_SENT,
    REMINDER,
    evaluate,
    kept,
    read_record,
    said_of,
    saves_of,
    send_reminder,
)
from blossom.routes.navigation import address
from blossom.stores.check_in import LIST, UNKNOWN, Device, Send
from blossom.stores.check_in_saves import SavedRow
from blossom.stores.project_state import Assignment
from blossom.templating import page_templates
from blossom.web_push import APPLE

templates = page_templates()

State = Annotated[ApplicationState, Depends(get_application_state)]

TEMPLATE: Final = "parent_check_in_trial.html"
PAGE: Final = "/parent/check-in-trial"
"""The trial page's address, which the trial's steps give: no page links to it."""
HTTPS: Final = "https://"
HOST: Final = re.compile(r"[A-Za-z0-9.-]{1,253}")
"""A host name as the page will show one: letters, digits, hyphens and dots."""
AFTER_THE_HOST: Final = re.compile(r"[/?#]")
ID_SHOWN: Final = 8
"""How many characters of a device's id the page shows."""
SENDS_SHOWN: Final = 5
"""How many of the last sends the page lists."""
ADDED_ID: Final = "assignment-check-in-trial-added-"
"""What the id of every assignment this page adds starts with; a count follows."""
ADDED_COURSE: Final = "Trial"
ADDED_TITLE: Final = "Added assignment {count}"

NO_DEVICE: Final = "No device is enrolled."
NO_HOST: Final = "The kept address has no host that can be shown."
ROW_SAYS: Final = "Work: {work}. Turn-in: {hand_in}."
"""Both statuses of a row of today's list, in the words her pages show them with."""
NO_ANSWER: Final = "no answer"
"""The turn-in status of work she has given no turn-in answer about."""
ROW_UNREADABLE: Final = "Blossom can't read this one, so it is not part of the check-in."
"""What the page says of work left out of today's list because it cannot be read."""
HOW_SAID: Final = {LIST: "the button under her list."}
"""How she checked in, by the word the record keeps, as the page ends its sentence."""
SAVED_SAYS: Final = "saved {when}: {parts}."
"""One save of a homework's card made today: when, and which reports it wrote."""
KEPT_SAYS: Final = " Kept on today's list."
"""Said after a save that keeps its homework on today's list."""
TAKEN_BACK_SAYS: Final = " Taken back {when}."
"""Said after a save her Undo took back."""
WORK_PART: Final = "work"
TURN_IN_PART: Final = "turn-in"
BOTH_PARTS: Final = "work and turn-in"
"""The reports one save wrote about an assignment."""
NO_SUBSCRIPTION: Final = "no subscription"
"""A status refresh from a device that named no subscription."""
ACCEPTED: Final = "accepted"
REFUSED: Final = "refused"
ANSWERS: Final = frozenset({ACCEPTED, REFUSED, UNKNOWN})
"""What a message handed over can come to."""
SENDS_ARE_REAL: Final = (
    "Real sends: this copy hands reminders and tests to Apple for the enrolled device."
)
SENDS_ARE_SIMULATED: Final = (
    "Simulated: this copy sends nothing to Apple. "
    "Reminders and tests are only recorded here, and no device will show one."
)
"""What the page says about the transport in use, before any press."""

ENDED: Final = "ended"
CLEARED: Final = "cleared"
DROP_SET: Final = "drop-set"
ADDED: Final = "added"
TESTER_SAID: Final = {
    ENDED: "Every student sign-in made before this press has ended.",
    CLEARED: "Today's check-in, its saves and its reminder mark are cleared.",
    DROP_SET: (
        "Her next Save, All good! or Finish check-in will be saved and answered with an "
        "error on purpose."
    ),
    ADDED: "One made-up assignment was added, due today.",
}
"""What the page says a tester's press did, by the word its redirect carried."""
SEND_SAID: Final = {NOT_MADE: CANNOT_BE_MADE, **NOT_SENT}
"""What the page says a press for today's reminder came to when nothing was handed over, by
the word its redirect carried: the sentence the send itself gave. An answer is said from the
send that was kept, with what carried it."""

router = APIRouter(prefix=PAGE, tags=["check-in"])


def host_of(endpoint: str) -> str | None:
    """The host of a kept push address, in lowercase, and nothing else of it: no path, no
    port, no user name. ``None`` for an address that is not https or whose host is not a
    plain name."""
    if not endpoint.startswith(HTTPS):
        return None
    authority = AFTER_THE_HOST.split(endpoint[len(HTTPS) :], maxsplit=1)[0]
    host = authority.partition(":")[0]
    return host.lower() if HOST.fullmatch(host) else None


def when(moment: datetime, zone: ZoneInfo, today: date) -> str:
    """A kept time as the page says it: its day and clock time in the household's zone."""
    local = moment.astimezone(zone)
    return f"{spoken_day(local.date(), today)} at {spoken_time(local)}"


def device_shown(device: Device | None, zone: ZoneInfo, today: date) -> dict[str, str] | None:
    """What the page says about the enrolled device, or ``None`` with none enrolled: its
    push service's host, the start of its id, and when it was enrolled."""
    if device is None:
        return None
    return {
        "host": host_of(device.endpoint) or "",
        "id": device.device_id[:ID_SHOWN],
        "enrolled": when(device.enrolled_at, zone, today),
    }


def named(assignment: Assignment) -> str:
    """An assignment as the page names it: its class, then its title."""
    return f"{assignment.course}: {assignment.title}"


def row_says(row: Row, today: date) -> str:
    """Both statuses of a row of today's list, in the words her pages show."""
    shown = row_words(row, today)
    return ROW_SAYS.format(work=shown.work, hand_in=shown.hand_in or NO_ANSWER)


def saved_says(saved: SavedRow, zone: ZoneInfo, today: date) -> str:
    """One save of a homework's card made today: when it was saved, whether it wrote a
    work report, a turn-in report or both, whether it keeps the homework on today's list,
    and when it was taken back if it was. No answer of hers is said."""
    if saved.work_report_id is None:
        parts = TURN_IN_PART
    elif saved.hand_in_event_id is None:
        parts = WORK_PART
    else:
        parts = BOTH_PARTS
    said = SAVED_SAYS.format(when=when(saved.saved_at, zone, today), parts=parts)
    if saved.kept:
        said += KEPT_SAYS
    if saved.undone_at is not None:
        said += TAKEN_BACK_SAYS.format(when=when(saved.undone_at, zone, today))
    return said


def answer_words(send: Send) -> str:
    """A send's answer in the page's words: what Apple answered, or that the send was
    simulated, which is never called accepted."""
    apples = send.via == APPLE
    if send.answer == REFUSED:
        reason = send.reason or NO_REASON
        return f"refused by Apple: {reason}" if apples else f"simulated refusal: {reason}"
    if send.answer == ACCEPTED:
        return "accepted by Apple" if apples else "simulated"
    return "no answer from Apple" if apples else "simulated, no answer"


def send_shown(send: Send, zone: ZoneInfo, today: date) -> str:
    """One send as a line of the page: its kind, when, its answer, and when it expires."""
    return (
        f"{send.kind}, {when(send.sent_at, zone, today)}, {answer_words(send)}, "
        f"expires {when(send.expires_at, zone, today)}."
    )


def send_said(word: str | None, sends: list[Send]) -> str | None:
    """The sentence for a reminder press, chosen by the word its redirect carried, or
    ``None`` for any other word. An answer is said only with a reminder kept that got it, the
    newest, and by what carried that one, whatever the copy sends with when the page is read."""
    if word in ANSWERS:
        return next(
            (
                said_of(REMINDER, send.via, send.answer, send.reason)
                for send in sends
                if send.kind == REMINDER and send.answer == word
            ),
            None,
        )
    return None if word is None else SEND_SAID.get(word)


def page_now(state: ApplicationState, did: str | None, sent: str | None) -> dict[str, object]:
    """Everything the page shows, read under the decision lock and writing nothing: one
    evaluation, the day's saves of homework cards, newest first, with the titles the
    record has for them, and what the check-in store keeps."""
    store = kept(state)
    today = state.clock.today()
    zone = state.clock.zone
    found = evaluate(state, today)
    saved = saves_of(state).saved_on(today)
    titles = {item.assignment_id: named(item) for item in read_record(state).assignments}
    transport = state.push_transport
    sends = store.sends()
    said = [
        line
        for line in (TESTER_SAID.get(did) if did is not None else None, send_said(sent, sends))
        if line is not None
    ]
    record = found.record
    reminded = found.day.reminded_at
    return {
        "said": said,
        "device": device_shown(found.device, zone, today),
        "no_device": NO_DEVICE,
        "no_host": NO_HOST,
        "today": spoken_day(today, today),
        "school_day": found.check_in.school_day,
        "rows": [
            *(
                {"title": named(row.assignment), "state": row_says(row, today)}
                for row in found.check_in.rows
            ),
            *(
                {"title": named(item), "state": ROW_UNREADABLE}
                for item in found.check_in.unreadable
            ),
        ],
        "checked_in": None if record is None else when(record.checked_in_at, zone, today),
        "how": None if record is None else HOW_SAID.get(record.how, record.how),
        "version": found.day.version,
        "saved": [
            {
                "title": titles.get(row.assignment_id, row.assignment_id),
                "state": saved_says(row, zone, today),
            }
            for row in saved
        ],
        "reminded": None if reminded is None else when(reminded, zone, today),
        "badge": badge(
            found.check_in,
            enrolled=found.device is not None,
            reminded=reminded is not None,
            checked_in=found.checked_in,
        ),
        "sending": SENDS_ARE_REAL
        if transport is not None and transport.via == APPLE
        else SENDS_ARE_SIMULATED,
        "sends": [send_shown(send, zone, today) for send in sends[:SENDS_SHOWN]],
        "refreshes": [
            f"{NO_SUBSCRIPTION if name is None else name[:ID_SHOWN]}, {when(at, zone, today)}"
            for name, at in store.refreshes()
        ],
        "send": f"{PAGE}/send",
        "end_sign_ins": f"{PAGE}/end-sign-ins",
        "clear_today": f"{PAGE}/clear-today",
        "drop_next": f"{PAGE}/drop-next",
        "add_assignment": f"{PAGE}/add-assignment",
    }


@router.get("", response_class=HTMLResponse, include_in_schema=False)
async def check_in_trial(
    request: Request, state: State, did: str | None = None, sent: str | None = None
) -> Response:
    """The trial page, as things stand: the enrolled device, today's list with both
    statuses of each row, the reminder mark, the day's check-in with its time, how it was
    made and the day's version, the day's saves of homework cards, the last sends and their
    answers, the status refreshes remembered, and the tester's buttons. ``did`` and ``sent``
    are the words a press's redirect carried; a word outside the closed sets says nothing.
    A view of this page records nothing: only her own press of the button under her list
    checks her in."""
    async with state.decision_lock:
        shown = await worker_to_the_end(lambda: page_now(state, did, sent))
    return templates.TemplateResponse(
        request, TEMPLATE, {**shown, "marks": state.settings.page_marks}
    )


def back(**word: str) -> RedirectResponse:
    """The answer to a press: back to the page, with the one word that says what was done."""
    return RedirectResponse(address(PAGE, **word), status_code=status.HTTP_303_SEE_OTHER)


async def tester_press(state: ApplicationState, work: Callable[[], None], word: str) -> Response:
    """Do one tester's press under the decision lock, to its end, and go back to the page."""
    async with state.decision_lock:
        await worker_to_the_end(work)
    return back(did=word)


@router.post("/send", response_class=HTMLResponse, include_in_schema=False)
async def send_now(state: State) -> Response:
    """The "Send today's reminder now" press: the send her own routes use, which applies
    the rule first. With no device, on a weekend, with nothing on the list that can cause a
    reminder, on a day she has checked in, or on a day already reminded, nothing is sent and
    the page says so; otherwise the page says
    whether Apple accepted or refused the reminder, that no answer came, or that the
    reminder was simulated."""
    sent = await send_reminder(state, test=False)
    return back(sent=(sent.outcome or UNKNOWN) if sent.decision == SEND else sent.decision)


@router.post("/end-sign-ins", response_class=HTMLResponse, include_in_schema=False)
async def end_sign_ins(state: State) -> Response:
    """The "End her sign-ins" press: every student sign-in on this copy made before the
    press ends. A sign-in names no device, so one device's cannot be ended alone."""
    store = kept(state)
    return await tester_press(state, lambda: store.end_her_sign_ins(state.real_clock.now()), ENDED)


@router.post("/clear-today", response_class=HTMLResponse, include_in_schema=False)
async def clear_today(state: State) -> Response:
    """The "Clear today's check-in" press: the day's check-in, its saves and their rows,
    and the day's row, so its version and its reminder mark, are removed. Her reports are
    not touched. The record's own lock is held while it clears, after the decision lock, so
    the clear cannot land between the readings of one evaluation, which holds that lock
    across them."""
    store = kept(state)

    def clear() -> None:
        with state.project_state.exclusively():
            store.clear_day(state.clock.today())

    return await tester_press(state, clear, CLEARED)


@router.post("/drop-next", response_class=HTMLResponse, include_in_schema=False)
async def drop_next(state: State) -> Response:
    """The "Drop the next response once" press: her next Save, All good! or Finish check-in is
    saved and then answered with an error on purpose, once."""
    return await tester_press(state, kept(state).drop_next_response, DROP_SET)


def add_one(state: ApplicationState) -> None:
    """Put one made-up assignment on record, due today, through the writer an import puts
    new work on record with. Its title counts the ones this page added before it."""
    count = 1 + sum(
        1 for item in read_record(state).assignments if item.assignment_id.startswith(ADDED_ID)
    )
    made = Assignment(
        assignment_id=f"{ADDED_ID}{count}",
        course=ADDED_COURSE,
        title=ADDED_TITLE.format(count=count),
        due_date=state.clock.today(),
        dependencies=[],
        reported_submission_status="not_started",
    )
    state.project_state.put_on_record([made], {})


@router.post("/add-assignment", response_class=HTMLResponse, include_in_schema=False)
async def add_assignment(state: State) -> Response:
    """The "Add one made-up assignment" press: one new assignment for the class "Trial",
    due today, so it comes onto today's list."""
    return await tester_press(state, lambda: add_one(state), ADDED)
