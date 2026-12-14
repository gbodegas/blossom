# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The daily homework check-in: its pages, its status, her saves, her reminders.

These routes are mounted only on a check-in trial copy, a sample week started with
``BLOSSOM_CHECK_IN_TRIAL`` on. Anywhere else none of their addresses answers, and her week
is handed nothing to draw a check-in with.

Everything here decides by the rules in ``blossom.check_in`` and writes through
``blossom.stores.check_in_saves``, whose Save, All good!, Stop that save and Undo are each
one transaction of the record store. A press that writes runs under the application's
decision lock, in a worker, as her update does. Locks are taken in one order: the decision
lock, the record's, the check-in store's.

Every page is an ordinary form. What a page shows it also carries, in bounded hidden
fields read by one function and written by one other: the household day, the day's
check-in version, each row's id, heads and digest, which rows are picked, every draft
answer, and a save key made as the page is drawn. Nothing of a draft is kept here between
pages, and no homework text is put in an address. A page drawn from a POST writes nothing:
it compares what the form carried with the record and draws the next page from the form.
A form is asked about a receipt before it is called stale, from another day or changed.

A card holds two answers of hers, about the work and about turning it in, each apart. Its
form carries the saved statuses the card was drawn over, its inputs, and a mark for each
part that is hers. The rules read them and draw them, ``answers_read`` and
``answers_drawn``, through ``over_the_record`` here, and nothing else in these routes
decides whether an answer is hers. A mark writes nothing: a Save stores only what the
inputs say over the record, inside its own transaction.

Only All good!, or a Save made through today's list, is a check-in. The Save of one
homework's card is a correction: it is kept as a Save is and never makes, replaces or
changes the day's check-in, through every page its form passes. A form also carries its
sitting, the save key of the first page drawn from an address, which every page drawn from
a press carries on unchanged and a save keeps with its key. A sitting writes nothing and
refuses nothing. It is put in one address only, the one a browser with scripts off reads
an outcome at, beside the key.

Whether a form is told that a save happened is decided in one place, ``confirmed``, from
the whole form: the receipt of the form's own key when the digest kept with it is the
digest of this form's answers, or an earlier save of the same sitting that by itself
holds every answer of the form while each still stands. Another sitting's or another
device's save is never offered, and a key saved with other answers gets its page back
under a new key. Whether a form is told that nothing changed is decided in one other
place, ``nothing_changed``: only while the form still fits the record. A form that
cannot be read is told neither: it is answered a plain error.

The status answer is what her page's script asks for. The badge is the enrolled device's
alone: any other device is answered none. A reminder is handed to the transport the
application was started with, in three steps: the rule and the send's row under the lock,
the request outside it, the answer under it again. It opens the address the trial copy was
set to, whoever sent it. A transport says whether it reaches Apple, each send is kept with
that, and every answer said of one names Apple or says it was simulated.
No address of a device, no key and no homework text is logged.
"""

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Annotated, Final
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from blossom.agent.runs import worker_to_the_end
from blossom.authored_text import TextRefused
from blossom.check_in import (
    ALREADY_REMINDED,
    CHECKED_IN,
    HAND_IN_STATES,
    HAND_IN_WORDS,
    NO_DEVICE,
    NO_UPDATE,
    SEND,
    TWO_FINISHED,
    TWO_TURN_INS,
    UNTOUCHED,
    UP_TO_DATE,
    WEEKEND,
    WORK_STATES,
    WORK_WORDS,
    Answers,
    CardInputs,
    CheckIn,
    Difference,
    Intent,
    Page,
    Refused,
    Row,
    ShownRow,
    Untouched,
    answer_apart,
    answers_drawn,
    answers_read,
    badge,
    card_says,
    compare,
    count_words,
    due_words,
    not_possible,
    pending,
    reminder_decision,
    row_of,
    row_words,
    shown_row,
    todays_check_in,
)
from blossom.clock import spoken_day, spoken_time
from blossom.dependencies import ApplicationState, get_application_state
from blossom.hand_in import NEEDS_HAND_IN, NOT_REQUIRED, TURNED_IN, UNKNOWN
from blossom.household import role_for, wants_a_page
from blossom.noticing import Everything, read_everything
from blossom.principals import Principal
from blossom.routes.forms import (
    FormUnreadable,
    WithinBytes,
    bounded_body,
    declared_length,
    form_of,
)
from blossom.routes.hand_in import words_refused
from blossom.routes.household import WAIT, WRONG, take_passphrase
from blossom.routes.navigation import TO_TURN_IN_PAGE, WEEK_PAGE, address, segment
from blossom.routes.student import HersAlone
from blossom.stores.check_in import CORRECTION, CheckInStore, DayRecord, Device
from blossom.stores.check_in_saves import (
    CardsRefused,
    CheckInRecord,
    CheckInSaves,
    KeyStopped,
    ListChanged,
    Malformed,
    NoCheckIn,
    NotKnown,
    Receipt,
    SavedAlready,
    SavedRow,
    SaveWritten,
    new_key,
    well_formed,
)
from blossom.stores.drafts import StoreBusy, WriterBusy
from blossom.stores.project_state import DONE, NOT_YET, CouldNotSave
from blossom.templating import page_templates
from blossom.web_push import (
    APPLE,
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
"""The template that draws the check-in's card and the reminders controls on her week."""
TEMPLATE: Final = "student_check_in_page.html"
"""The template that draws every page of the check-in."""
SCRIPT_FILE: Final = Path(__file__).resolve().parent.parent / "templates" / "check_in.js"
"""The page's script, kept beside the templates so that only this module's route serves it."""
STYLE_FILE: Final = Path(__file__).resolve().parent.parent / "templates" / "check_in.css"
"""The pages' style, kept beside the templates so that only this module's route serves it."""
HOME: Final = "/student/check-in"
"""The check-in's own address: the opening question, or the result once she is checked in."""
STATUS: Final = f"{HOME}/status"
SCRIPT: Final = f"{HOME}/script.js"
STYLE: Final = f"{HOME}/style.css"
PAGE_ACTION: Final = f"{HOME}/page"
SAVE_ACTION: Final = f"{HOME}/save"
ALL_GOOD_ACTION: Final = f"{HOME}/all-good"
RESULT: Final = f"{HOME}/result"
OUTCOME: Final = f"{HOME}/outcome"
STOP_SAVE_ACTION: Final = f"{HOME}/stop-save"
UNDO_ACTION: Final = f"{HOME}/undo"
CARD: Final = f"{HOME}/homework"
SIGN_IN_TEMPLATE: Final = "sign_in.html"
"""The sign-in page, which keeps a check-in's fields when it is handed them."""
SIGN_IN_ACTION: Final = "/sign-in/check-in"
"""Where the sign-in page that keeps a check-in's fields sends its passphrase. It is under
the sign-in's own address, so it is open to a device with no sign-in."""
PRESSES_KEPT: Final = frozenset({PAGE_ACTION, SAVE_ACTION, ALL_GOOD_ACTION})
"""The presses whose form a sign-in page keeps when the sign-in has ended: the three that
send a check-in page's whole form. No other press, and no other page's form, is kept."""
DRAWS_AGAIN: Final = {"picker": "picker", "update": "update", "card": "update"}
"""The press that only draws a page again, by the page a form says it came from; any
other page is drawn by ``DRAWS_OPENING``."""
DRAWS_OPENING: Final = "open"
"""The press that draws the opening question, or the result once she is checked in."""
DRAWS_CHANGED: Final = "changed"
"""The press that draws the changed page again while a changed row is not settled."""
REMINDERS_ANCHOR: Final = "reminders"
"""The id of the reminders controls on her week, where a Stop press lands."""
DEVICE_HEADER: Final = "X-Check-In-Device"
"""The header a page's script names its own device in: the SHA-256 of its push endpoint."""
DEVICE_ID: Final = re.compile(r"[0-9a-f]{64}")
SUBSCRIPTION_LIMIT: Final = 4096
"""The most bytes a subscription's JSON may be."""
SUBSCRIPTION_FIELDS: Final = frozenset({"endpoint", "p256dh", "auth"})
ROWS_CARRIED: Final = 100
"""The most rows a page's form may carry, on the list and off it together."""
ROWS_BYTES: Final = 48 * 1024
"""The most bytes any one field of a page's form may be."""
BODY_BYTES: Final = 160 * 1024
"""The most bytes a page's form may be, as sent."""
FIELDS_CARRIED: Final = 11 * ROWS_CARRIED + 9
"""The most fields a page's form may carry."""
ID_LENGTH: Final = 200
"""The most characters of an id a carried row may hold."""
KEY_LENGTH: Final = 64
"""The most characters a carried save key may be; its shape is checked where it is used."""
STEP_LENGTH: Final = 2000
"""The most characters of a next step a form may carry; the record's own limit is lower
and decides what is kept."""
PLAIN_FIELDS: Final = frozenset({"day", "version", "rows", "key", "go", "from", "saved", "sitting"})
"""The fields a page's form sends once each, beside the indexed ones. ``saved`` is the key
of the save a one-assignment card was opened from. ``sitting`` is the save key of the
first page of the sitting the form belongs to."""
SAVE_PRESS: Final = "save"
"""The press of a Save, as its button's ``go`` names it."""
ALL_GOOD_PRESS: Final = "good"
"""The press of an All good!, as its button's ``go`` names it."""
PAGE_PRESS: Final = "page"
"""Any press that only draws a page."""
ASK_FOR_THE_PAGE: Final = "page"
"""What a look-up or a stop answers when the form is to be sent plainly to the address
that only draws, which draws her page with her answers compared."""
LIST_SAVE: Final = "update"
"""The one word of ``from`` whose Save is made through the day's list and so can be a
check-in: the update page reached from the picker. A Save from one homework's card, and
one whose ``from`` is missing or any other word, is a correction."""
INDEXED: Final = re.compile(r"([pdwhfnqmsxcat])\.(0|[1-9][0-9]{0,2})")
"""An indexed field: a letter and the position of its row among the carried rows. ``p``
picked, ``d`` the card was drawn, ``w`` the saved work status it was drawn over, ``h`` the
saved turn-in state it was drawn over, ``f`` the square, ``n`` not finished, ``q`` the quick
turn-in answer, ``m`` the answer inside More, ``s`` the next step, ``x`` the next step was
offered, ``c`` a changed row still to be settled, ``a`` the mark of an answer of hers
about the work, ``t`` the mark of a turn-in answer of hers."""
STATES_OF: Final = {
    "w": WORK_STATES,
    "a": WORK_STATES,
    "h": HAND_IN_STATES,
    "q": HAND_IN_STATES,
    "m": HAND_IN_STATES,
    "t": HAND_IN_STATES,
}
"""The closed values of each indexed field that carries a status. A field of these with
any other value is no form these pages make."""
GO: Final = re.compile(r"([a-z]{1,12})(?:\.(0|[1-9][0-9]{0,2}|[a-z]{1,12}))?")
QUICK_STATES: Final = (TURNED_IN, NEEDS_HAND_IN, NOT_REQUIRED)
"""The three turn-in answers of the row under the square, in the order shown."""
QUICK_WORDS: Final = {TURNED_IN: "Yes", NEEDS_HAND_IN: "Not yet", NOT_REQUIRED: "No need"}
MORE_WORDS: Final = {**QUICK_WORDS, UNKNOWN: "Not sure"}
SAVED_SHOWN: Final = 3
"""How many saved rows the result shows before "Show all"."""
WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LEAVE_TO: Final = {"week": WEEK_PAGE, "find": WEEK_PAGE, "turnin": TO_TURN_IN_PAGE, "home": HOME}
"""Where each link out of a page of the check-in goes."""
CHIPS: Final = {
    "Not yet": "not-yet",
    "Still to turn in": "to-turn-in",
    NO_UPDATE: "quiet",
    "Not sure": "quiet",
}
"""The look of a status chip by its words; any other status looks done."""
TEST_SECONDS: Final = 60
"""How long the push service may hold a test message."""
LEAST_SECONDS: Final = 60
"""The least time the push service is asked to hold a reminder."""
REMINDERS_END: Final = time(21, 0)
"""When a day's undelivered reminder stops being worth showing, in the household's zone."""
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
    CHECKED_IN: "Today's check-in is completed, so nothing was sent.",
    ALREADY_REMINDED: "Blossom already tried to send today's reminder.",
}
"""What a press for today's reminder is told when the rule sends nothing."""
TOO_SOON: Final = "too_soon"
"""The decision for a test message asked for within a minute of the last."""
NOT_MADE: Final = "not_made"
"""The decision for a device whose kept key or address no message can be made for."""
DROPPED: Final = (
    "This response was dropped on purpose by the trial page. Open My week to see what was saved."
)

CARD_TITLE: Final = "Time for your check-in"
NOT_POSSIBLE: Final = "Check-in not possible"
CHECKED_IN_AT: Final = "Checked in at {time}."
"""What her week says once she is checked in, beside the link to the result."""
QUESTION: Final = "Does this list look right?"
PICKER: Final = "What needs updating?"
PICKED: Final = "{count} picked"
UPDATE: Final = "Update homework"
HELP: Final = "Done means you have finished your part. It does not turn work in."
SAVED_LINE: Final = "Saved: {status}"
NOTHING_CHANGED: Final = "Nothing changed here. Update it or skip."
PICK_ONE_FINISHED: Final = "Pick one: finished or not finished."
PICK_ONE_TURN_IN: Final = "Pick one turn-in answer."
CARD_REFUSALS: Final = {
    UNTOUCHED: NOTHING_CHANGED,
    TWO_FINISHED: PICK_ONE_FINISHED,
    TWO_TURN_INS: PICK_ONE_TURN_IN,
}
"""What a card says when a Save is refused for it."""
BACK_TO_NOT_YET: Final = "Back to Not yet. Your turn-in answer stays."
OFF_THE_LIST: Final = "This comes off your turn-in list."
CHECKED_IN_TITLE: Final = "You're checked in"
OTHER_DAY_SAVED: Final = "{then}'s check-in saved"
"""The title of a receipt of another day, which never reads as today's check-in."""
SAVED_ALONE: Final = "Saved"
"""The title of a result on a day that has no check-in, a weekend's save."""
SHOW_ALL: Final = "Show all {count}"
CHANGED_AFTER: Final = "This was changed after your check-in. Here is what Blossom has now."
LIST_CHANGED: Final = "Your list just changed"
CANNOT_BE_SAVED: Final = "{count} of your answers can't be saved. That homework is not in Blossom."
"""What the changed page says of drafts whose assignment has left the record."""
LEAVE: Final = "Leave without saving?"
NOT_CHECKED_IN: Final = "You're not checked in yet."
STILL_CHECKED_IN: Final = "You're still checked in from {time}."
NOT_SAVED_YET: Final = "You have changes that are not saved."
CHANGES: Final = "{count} not saved."
"""The count of her unsaved cards, said after ``NOT_SAVED_YET``."""
EARLIER_DAY: Final = (
    "That page was for {then}. Today is {today}. That page can't check you in for today."
)
SEE_IF_SAVED: Final = "See if {then}'s check-in saved"
DID_NOT_SAVE: Final = "That didn't save. Nothing was changed."
STOPPED_SAID: Final = "Stopped. Nothing changed. Your answers are still here."
STOPPED_ALONE: Final = "Stopped. Nothing changed."
"""What a stopped key is said to be on a page that carries no answers of hers."""
STILL_CHECKING: Final = "Still checking"
NOT_SURE_SAVED: Final = "Not sure that saved"
"""What the page's script says when a Save or an All good! got no answer it can trust."""
CANNOT_READ_ONE: Final = (
    "Blossom can't read this one. A parent can help. It is not part of this check-in."
)
CANNOT_READ_LIST: Final = "Blossom can't read your list right now. A parent can help."


class HersToCheckIn(HersAlone):
    """The check-in's pages, its status, her saves and her reminders: hers alone."""

    refusal = NOT_HERS


router = APIRouter(tags=["check-in"])
hers = APIRouter(prefix=HOME, route_class=HersToCheckIn)


@dataclass(frozen=True)
class Evaluation:
    """Today's check-in at one reading of the record, with the device and the day's marks."""

    check_in: CheckIn
    device: Device | None
    day: DayRecord
    record: CheckInRecord | None
    """The day's check-in, or ``None`` while she has not checked in."""

    @property
    def checked_in(self) -> bool:
        """Whether she has checked in today."""
        return self.record is not None


@dataclass(frozen=True)
class Draft:
    """One card's unsaved answers, as a form carries them."""

    drawn: bool = False
    over_work: str | None = None
    """The saved work status the card was drawn over, or ``None`` for work with no update."""
    over_hand_in: str | None = None
    """The saved turn-in state the card was drawn over, which its quick row came chosen as."""
    finished: bool = False
    not_finished: bool = False
    quick: str | None = None
    more: str | None = None
    next_step: str = ""
    offered: bool = False
    """Whether the card shows the next step's field."""
    hers: Answers = field(default_factory=Answers)
    """The marks the form carried: each part that was hers when the page was drawn, as the
    page drew it. Untrusted, and read only by ``answers_read``."""

    def inputs(self) -> CardInputs:
        """The draft as the rules read a card."""
        return CardInputs(
            drawn=self.drawn,
            finished=self.finished,
            not_finished=self.not_finished,
            quick=self.quick,
            more=self.more,
            next_step=self.next_step or None,
        )


@dataclass(frozen=True)
class Carried:
    """What a page's form carried: the record as the page showed it, her drafts by
    assignment, the changed rows still to be settled, the save key, and the press."""

    page: Page
    drafts: Mapping[str, Draft]
    conflicts: frozenset[str] = frozenset()
    key: str = ""
    go: str = ""
    came_from: str = ""
    opened_from: str = ""
    """The key of the save whose result row opened a one-assignment card, or nothing."""
    sitting: str = ""
    """The save key of the first page of the sitting, or nothing for a form that carried
    none with a key's shape. A page drawn with none starts a sitting."""


@dataclass(frozen=True)
class Said:
    """One card's answers as a form states them: the assignment, whether its card was
    picked or set aside, her answer about the work, her turn-in answer, and the next step
    when it goes with a still to turn in answer."""

    name: str
    picked: bool
    work: str | None
    hand_in: str | None
    step: str | None


@dataclass(frozen=True)
class Look:
    """One reading of the record for one page: the record, today's check-in, the day's
    version, its check-in if she has one, and the rows saved in it."""

    today: date
    everything: Everything
    check_in: CheckIn
    version: int
    record: CheckInRecord | None
    saved: tuple[SavedRow, ...]

    def row(self, assignment_id: str) -> Row | None:
        """The row of one assignment, on the list or off it, or ``None`` when it cannot be
        read or is not on record."""
        return row_of(self.everything, assignment_id, self.today)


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


@dataclass(frozen=True)
class Drawn:
    """What one page is drawn from: its kind, what it shows, and what its form carries."""

    kind: str
    shows: Mapping[str, object] = field(default_factory=dict)
    carried: Carried | None = None
    cards: frozenset[str] = frozenset()
    """The assignments whose drafts the page draws as inputs, not as hidden fields."""
    status_code: int = status.HTTP_200_OK


def kept(state: ApplicationState) -> CheckInStore:
    """The check-in store, which a check-in trial copy always has."""
    store = state.check_in
    if store is None:
        msg = "the check-in store is opened only on a check-in trial copy"
        raise RuntimeError(msg)
    return store


def saves_of(state: ApplicationState) -> CheckInSaves:
    """The check-in's saves, on the record store's own connection."""
    return CheckInSaves(state.project_state)


def read_record(state: ApplicationState) -> Everything:
    """One reading of the record, for one evaluation."""
    with state.project_state.reading():
        return read_everything(state.project_state, state.project_state)


def evaluate(state: ApplicationState, today: date) -> Evaluation:
    """Today's check-in from one reading of the record, with the device, the day's marks
    and the day's check-in. Nothing is written. The record's own lock is held across the
    readings, so they are about one record."""
    store = kept(state)
    with state.project_state.exclusively():
        everything = read_record(state)
        record = saves_of(state).record(today)
        device = store.device()
        day = store.day(today)
    return Evaluation(
        check_in=todays_check_in(everything, today), device=device, day=day, record=record
    )


def look_at(state: ApplicationState, today: date, also: tuple[str, ...] = ()) -> Look:
    """One reading of the record and of the check-in's own tables, in one read block."""
    saves = saves_of(state)
    with state.project_state.reading():
        everything = read_everything(state.project_state, state.project_state, also=also)
        return Look(
            today=today,
            everything=everything,
            check_in=todays_check_in(everything, today),
            version=saves.version(today),
            record=saves.record(today),
            saved=saves.saved_on(today),
        )


def time_of(state: ApplicationState, moment: datetime) -> str:
    """A kept moment as a clock time in the household's zone."""
    return spoken_time(moment.astimezone(state.clock.zone))


def page_from(look: Look, picked: tuple[str, ...]) -> Page:
    """What a page drawn from this reading carries: every row of the list, and each picked
    row that is off the list and can be read. A picked row that cannot be read is left out."""
    today = look.today
    listed = look.check_in.listed
    off = [(name, look.row(name)) for name in picked if name not in listed]
    return Page(
        day=today,
        version=look.version,
        rows=tuple(shown_row(row, today) for row in look.check_in.rows),
        picked=tuple(name for name in picked if name in listed or look.row(name) is not None),
        off_list=tuple(shown_row(row, today) for _, row in off if row is not None),
    )


def carried_rows(page: Page) -> tuple[ShownRow, ...]:
    """Every row a page carries, on the list first, in the order its indexed fields count."""
    return (*page.rows, *page.off_list)


def hidden_fields(carried: Carried, cards: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """Everything a page's form carries, as hidden fields: the one writer of a draft. The
    drafts of ``cards`` are left out, since the page draws those as inputs of the same
    names; so is a pick the page draws as a control, which the caller names in ``cards``
    with the letter ``p``."""
    page = carried.page
    rows = carried_rows(page)
    fields = [
        ("day", page.day.isoformat()),
        ("version", str(page.version)),
        (
            "rows",
            json.dumps(
                [
                    [row.assignment_id, row.work_head, row.hand_in_head, row.seen, on]
                    for on, group in ((1, page.rows), (0, page.off_list))
                    for row in group
                ],
                separators=(",", ":"),
            ),
        ),
        ("key", carried.key),
        ("from", carried.came_from),
    ]
    if carried.opened_from:
        fields.append(("saved", carried.opened_from))
    if carried.sitting:
        fields.append(("sitting", carried.sitting))
    for at, row in enumerate(rows):
        name = row.assignment_id
        if name in page.picked and "p" not in cards:
            fields.append((f"p.{at}", "1"))
        if name in carried.conflicts:
            fields.append((f"c.{at}", "1"))
        draft = carried.drafts.get(name)
        if draft is None or name in cards:
            continue
        marks = (("d", draft.drawn), ("f", draft.finished), ("n", draft.not_finished))
        fields.extend((f"{letter}.{at}", "1") for letter, given in marks if given)
        statuses = (
            ("w", draft.over_work),
            ("h", draft.over_hand_in),
            ("q", draft.quick),
            ("m", draft.more),
            ("a", draft.hers.work),
            ("t", draft.hers.hand_in),
        )
        fields.extend(
            (f"{letter}.{at}", answer) for letter, answer in statuses if answer is not None
        )
        if draft.next_step:
            fields.append((f"s.{at}", draft.next_step))
        if draft.offered:
            fields.append((f"x.{at}", "1"))
    return fields


def rows_read(text: str) -> tuple[tuple[ShownRow, ...], tuple[ShownRow, ...]] | None:
    """The rows a form carried, on the list and off it, or ``None`` when they are not a
    bounded list of an id, two heads or none, a digest, and whether the row was listed."""
    try:
        read = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(read, list) or len(read) > ROWS_CARRIED:
        return None
    listed: list[ShownRow] = []
    off: list[ShownRow] = []
    named: set[str] = set()
    for row in read:
        if not isinstance(row, list) or len(row) != 5:
            return None
        name, work_head, hand_in_head, seen, on = row
        if not (isinstance(name, str) and isinstance(seen, str)):
            return None
        if type(on) is not int or on not in (0, 1) or name in named:
            return None
        named.add(name)
        heads = (work_head, hand_in_head)
        if not all(head is None or isinstance(head, str) for head in heads):
            return None
        if max(len(name), len(seen), *(len(head or "") for head in heads)) > ID_LENGTH:
            return None
        if off and on:
            return None
        (listed if on else off).append(ShownRow(name, work_head, hand_in_head, seen))
    return tuple(listed), tuple(off)


def carried_read(fields: Mapping[str, str]) -> Carried | None:
    """A page's form as what it carried, or ``None`` when it is not a form these pages
    make: a field of another name, a day that is no date, a version that is no small
    number, rows that cannot be read, an indexed field past the rows, or an answer, a
    saved status or a mark that is none of its closed values. Every value is untrusted
    and bounded here; the save key's shape is checked where the key is used. A sitting
    that has no key's shape is read as none. Read from what ``hidden_fields`` wrote, a
    form is the same form: nothing of a draft is added, dropped or changed."""
    version = fields.get("version", "")
    key = fields.get("key", "")
    sitting = fields.get("sitting", "")
    if not (version.isascii() and version.isdigit() and len(version) <= 9):
        return None
    if len(key) > KEY_LENGTH or GO.fullmatch(fields.get("go", "")) is None:
        return None
    try:
        day = date.fromisoformat(fields.get("day", ""))
    except ValueError:
        return None
    rows = rows_read(fields.get("rows", ""))
    if rows is None:
        return None
    every = (*rows[0], *rows[1])
    said: dict[str, dict[str, str]] = {}
    for name, value in fields.items():
        if name in PLAIN_FIELDS:
            continue
        indexed = INDEXED.fullmatch(name)
        if indexed is None or int(indexed[2]) >= len(every):
            return None
        letter = indexed[1]
        if letter in STATES_OF and value not in STATES_OF[letter]:
            return None
        if letter == "s" and len(value) > STEP_LENGTH:
            return None
        if letter not in STATES_OF and letter != "s" and value != "1":
            return None
        said.setdefault(every[int(indexed[2])].assignment_id, {})[letter] = value
    drafts = {
        name: Draft(
            drawn="d" in marks,
            over_work=marks.get("w"),
            over_hand_in=marks.get("h"),
            finished="f" in marks,
            not_finished="n" in marks,
            quick=marks.get("q"),
            more=marks.get("m"),
            next_step=marks.get("s", ""),
            offered="x" in marks,
            hers=Answers(work=marks.get("a"), hand_in=marks.get("t")),
        )
        for name, marks in said.items()
        if marks.keys() & set("dfnqmsxat")
    }
    return Carried(
        page=Page(
            day=day,
            version=int(version),
            rows=rows[0],
            picked=tuple(
                row.assignment_id for row in every if "p" in said.get(row.assignment_id, {})
            ),
            off_list=rows[1],
        ),
        drafts=drafts,
        conflicts=frozenset(name for name, marks in said.items() if "c" in marks),
        key=key,
        go=fields.get("go", ""),
        came_from=fields.get("from", "")
        if fields.get("from", "") in ("picker", "update", "card")
        else "",
        opened_from=fields.get("saved", "")[:KEY_LENGTH],
        sitting=sitting if len(sitting) <= KEY_LENGTH and well_formed(sitting) else "",
    )


async def fields_of(request: Request, *, beside: int = 0) -> dict[str, str] | None:
    """What a form sent, bounded as a whole and in every field, each field once and text,
    or ``None``. ``beside`` is how many fields the form may hold beside a page's own. A
    body the parser cannot read is the application's own refusal of a form."""
    form = await form_of(
        WithinBytes(request, BODY_BYTES),
        most_fields=FIELDS_CARRIED + beside,
        most_field_bytes=ROWS_BYTES,
    )
    fields: dict[str, str] = {}
    for name, value in form.multi_items():
        if name in fields or not isinstance(value, str):
            return None
        fields[name] = value
    return fields


async def carried_of(request: Request) -> Carried | None:
    """The one reader of a page's form: bounded as a whole and in every field, each field
    once and text, or ``None``. A body the parser cannot read is the application's own
    refusal of a form."""
    fields = await fields_of(request)
    return None if fields is None else carried_read(fields)


def draws_again(carried: Carried) -> str:
    """The press that only draws again the page a form came from, whatever press the form
    was sent with."""
    if carried.conflicts:
        return DRAWS_CHANGED
    return DRAWS_AGAIN.get(carried.came_from, DRAWS_OPENING)


def sign_in_page_keeping(
    request: Request,
    carried: Carried,
    *,
    status_code: int,
    problem: str | None = None,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """The sign-in page with what a check-in's form carried as hidden fields, written by
    the one writer and escaped by the page: the same key, her drafts, and in place of the
    press that was sent, the one that only draws the page again. Nothing of them is kept
    here, logged, or put in an address or a cookie."""
    kept = [*hidden_fields(carried), ("go", draws_again(carried))]
    return templates.TemplateResponse(
        request,
        SIGN_IN_TEMPLATE,
        {
            "next": None,
            "problem": problem,
            "sign_in": True,
            "marks": get_application_state(request).settings.page_marks,
            "kept": kept,
            "keeps": SIGN_IN_ACTION,
        },
        status_code=status_code,
        headers=headers,
    )


async def sign_in_keeping(request: Request) -> Response | None:
    """The gate's answer to a browser's press of a check-in page's own form that met no
    sign-in: 401 with the sign-in page that keeps the form's fields. ``None`` for any
    other press, and for a form these pages do not make or the parser cannot read, which
    the gate answers as it answers every form. The gate has already refused a press from
    another origin, and no route has run, so nothing was written."""
    if request.method != "POST" or request.url.path not in PRESSES_KEPT:
        return None
    try:
        fields = await fields_of(request)
    except (FormUnreadable, HTTPException):
        return None
    carried = None if fields is None else carried_read(fields)
    if carried is None:
        return None
    return sign_in_page_keeping(request, carried, status_code=status.HTTP_401_UNAUTHORIZED)


def says(look: Look, name: str, draft: Draft) -> Untouched | Intent | str | None:
    """What a draft says over what stands: nothing, an intent, the reason it is refused, or
    ``None`` for an assignment that cannot be read or is not on record."""
    row = look.row(name)
    if row is None:
        return None
    said = card_says(row.work, row.hand_in, draft.inputs())
    return said if isinstance(said, Untouched | Intent) else said.reason


def statements(carried: Carried) -> tuple[Said, ...] | None:
    """Every answer a form holds, as its own fields state it: each card, picked or set
    aside, read by ``answers_read`` over the saved statuses it was drawn over, never over
    the record. So one form states the same answers before and after its save, after a
    sign-in and whatever the record does. A card with no answer of hers is left out; a
    next step goes with a still to turn in answer. ``None`` for a form with a card that
    contradicts itself, which states nothing that can be held."""
    said: list[Said] = []
    for name in sorted(carried.drafts):
        draft = carried.drafts[name]
        read = answers_read(draft.over_work, draft.over_hand_in, draft.inputs(), draft.hers)
        if isinstance(read, Refused):
            return None
        if read.work is None and read.hand_in is None:
            continue
        step = draft.next_step.strip() or None if read.hand_in == NEEDS_HAND_IN else None
        said.append(Said(name, name in carried.page.picked, read.work, read.hand_in, step))
    return tuple(said)


def digest_of(said: tuple[Said, ...] | None) -> str | None:
    """The digest kept with a save's key: a hash of the answers its form held, each with
    its assignment, whether its card was picked or set aside, both answers, and the next
    step only as a hash of its own. ``None`` for a form that states nothing that can be
    held, which no save keeps."""
    if said is None:
        return None
    lines = [
        [
            one.name,
            one.picked,
            one.work,
            one.hand_in,
            None if one.step is None else hashlib.sha256(one.step.encode("utf-8")).hexdigest(),
        ]
        for one in said
    ]
    text = json.dumps(lines, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def holds(state: ApplicationState, look: Look, receipt: Receipt, said: tuple[Said, ...]) -> bool:
    """Whether one save by itself holds every answer a form states, and each still stands:
    for each answer, a row of that save, not taken back, whose status right after the save
    equals the answer and equals the record as it is. A next step is the one that save
    wrote, and the one the record has when that save wrote one."""
    rows = {row.assignment_id: row for row in receipt.rows}
    saves = saves_of(state)
    for one in said:
        kept_row = rows.get(one.name)
        stands = look.row(one.name)
        if kept_row is None or stands is None or kept_row.undone_at is not None:
            return False
        if one.work is not None and not kept_row.work_after == one.work == stands.work:
            return False
        if one.hand_in is None:
            continue
        if not kept_row.hand_in_after == one.hand_in == stands.hand_in:
            return False
        if one.hand_in == NEEDS_HAND_IN:
            if not saves.wrote_step(kept_row, one.step):
                return False
            if kept_row.hand_in_event_id is not None and stands.next_step != one.step:
                return False
    return True


def confirmed(
    state: ApplicationState, look: Look, carried: Carried, found: object, press: str
) -> str | None:
    """The receipt that may be shown for a form, by its key, or ``None``: the one place a
    form is answered that a save happened, asked in front of anything else about it.

    ``found`` is what is kept under the form's own key, read before ``look`` in the same
    read or the same hold of the decision lock, and ``press`` is the press the form was
    sent with. In this order:

    The same attempt: the key is saved and the digest kept with it equals the digest of
    this form's answers. Its receipt, whatever changed since.

    An earlier save of the same interaction: for a form that states an answer, the saves
    of its sitting and of its own key, newest first, and the first that ``holds`` every
    answer of the form.

    A form that states no answer: on the address that only draws, the newest save of its
    sitting, for a form that is of another day or does not fit the record. On a Save,
    none: a Save that says nothing confirms nothing. On an All good!, whose press is what
    she says, the newest save of the sitting that was a check-in and was made today, for
    a page of today.

    Anything else is ``None``: a form with a card that contradicts itself, a save of
    another sitting or another device even with the same answers, a correction for an All
    good!. It only reads."""
    said = statements(carried)
    if said is None:
        return None
    if isinstance(found, SavedAlready) and found.receipt.digest == digest_of(said):
        return carried.key
    kept_with = saves_of(state).kept_with(carried.sitting, carried.key)
    if said:
        return next((one.key for one in kept_with if holds(state, look, one, said)), None)
    sitting = [one for one in kept_with if carried.sitting and one.sitting == carried.sitting]
    if press == PAGE_PRESS:
        fits = nothing_changed(look, carried)
        return None if fits or not sitting else sitting[0].key
    if press == ALL_GOOD_PRESS and carried.page.day == look.today:
        today = (one for one in sitting if one.how != CORRECTION and one.day == look.today)
        return next((one.key for one in today), None)
    return None


def nothing_changed(look: Look, carried: Carried) -> bool:
    """Whether a form may be told that nothing changed: the one answer to that question,
    asked by every place that says "Stopped. Nothing changed. Your answers are still
    here.", "Stopped. Nothing changed." or "That didn't save. Nothing was changed." over a
    form. It is so only while the form still fits the record: its day is today, and its
    version, its list and every row it carries are what stands. Every accepted Save, an
    All good! that checks her in and every Undo raise the version, so a save she was not
    told of makes the form not fit."""
    if carried.page.day != look.today:
        return False
    return compare(carried.page, look.check_in, look.everything, version=look.version).same


def changes(look: Look, carried: Carried) -> int:
    """How many of her drafts say anything that does not already stand, picked or set
    aside, for a form whose drafts were drawn over the record by ``against_the_record``.
    An answer of hers that the record agrees with is not counted."""
    return sum(
        not isinstance(says(look, name, draft), Untouched) for name, draft in carried.drafts.items()
    )


def chips(*statuses: str | None) -> list[dict[str, str]]:
    """Status chips, each with its words and its look."""
    return [
        {"words": words, "look": CHIPS.get(words, "done")}
        for words in statuses
        if words is not None
    ]


def row_shown(look: Look, row: Row, at: int) -> dict[str, object]:
    """One row of the list as a page draws it: title, class and due day, status chips."""
    said = row_words(row, look.today)
    return {
        "at": at,
        "title": said.title,
        "course": said.course,
        "due": said.due,
        "chips": chips(said.work, said.hand_in),
    }


def status_words(work: str | None, hand_in: str | None) -> str:
    """Both statuses in one line, as a card's "Saved" line says them."""
    first = NO_UPDATE if work is None else WORK_WORDS[work]
    return first if hand_in is None else f"{first} \N{MIDDLE DOT} {HAND_IN_WORDS[hand_in]}"


def first_draft(row: Row) -> Draft:
    """A card as it is first drawn: the square as saved, and the saved turn-in answer
    chosen where the card shows it, so that an answer left as it is says nothing."""
    shown = answers_drawn(row.work, row.hand_in, Answers())
    return Draft(
        drawn=True,
        over_work=row.work,
        over_hand_in=row.hand_in,
        finished=shown.finished,
        quick=shown.quick,
    )


def over_the_record(draft: Draft, row: Row) -> Draft:
    """One draft over a row as it stands: the one place a form's card becomes her answers
    and her answers become a card. The draft is read by ``answers_read`` over the saved
    statuses it was drawn over, and her two answers are drawn by ``answers_drawn`` over
    the row, with each part that is hers as its mark. So a part of hers stays hers over
    whatever the record has, and a part that is not hers follows the record. On a card that
    contradicts itself the part the contradiction is about keeps its inputs as they came,
    with no mark, and a Save refuses it; the other part is read and drawn as ever."""
    read = answers_read(draft.over_work, draft.over_hand_in, draft.inputs(), draft.hers)
    if isinstance(read, Refused):
        apart = answer_apart(draft.over_work, draft.over_hand_in, draft.inputs(), draft.hers)
        over = replace(draft, over_work=row.work, over_hand_in=row.hand_in, hers=apart)
        if read.reason == TWO_FINISHED:
            shown = answers_drawn(row.work, row.hand_in, replace(apart, work=DONE))
            return replace(over, quick=shown.quick, more=shown.more)
        shown = answers_drawn(row.work, row.hand_in, apart)
        return replace(over, finished=shown.finished, not_finished=shown.not_finished)
    shown = answers_drawn(row.work, row.hand_in, read)
    return replace(
        draft,
        drawn=True,
        over_work=row.work,
        over_hand_in=row.hand_in,
        finished=shown.finished,
        not_finished=shown.not_finished,
        quick=shown.quick,
        more=shown.more,
        hers=read,
    )


def undo_shown(
    state: ApplicationState, row: Row, saved: SavedRow | None
) -> dict[str, object] | None:
    """What a card opened from a result row says of that row's save: the Undo it offers,
    named by the save's own key, or that it was changed after her check-in. A save taken
    back says neither."""
    if saved is None or saved.undone_at is not None:
        return None
    parts = saves_of(state).undo_parts(saved.save_key, row.assignment_id)
    then = (saved.work_after, saved.hand_in_after)
    return {
        "key": saved.save_key,
        "label": {0: None, 1: "Undo", 2: "Undo both"}[parts],
        "changed": CHANGED_AFTER if not parts and then != (row.work, row.hand_in) else None,
    }


def saved_row(state: ApplicationState, key: str, name: str) -> SavedRow | None:
    """What the save under ``key`` kept for one assignment, on any day its receipt is kept,
    or ``None``."""
    receipt = saves_of(state).receipt(key) if key else None
    rows = () if receipt is None else receipt.rows
    return next((one for one in rows if one.assignment_id == name), None)


def card_shown(
    state: ApplicationState,
    look: Look,
    row: Row,
    at: int,
    draft: Draft | None,
    problem: str | None,
    saved: SavedRow | None = None,
) -> dict[str, object]:
    """One card of the update page: what is saved, her draft as its inputs, and what the
    card says about it. The card carries the row's statuses as the ones it was drawn over,
    so a draft that was drawn over others is first drawn over the row by
    ``over_the_record``; one drawn over the row is shown as it is, a turn-in answer she
    cleared with nothing chosen. ``saved`` is the save a one-assignment card was opened
    from. More is folded unless an answer of hers is drawn inside it, her draft inside it
    differs from what is saved, or a problem is shown."""
    shown = first_draft(row) if draft is None else draft
    if (shown.over_work, shown.over_hand_in) != (row.work, row.hand_in):
        shown = over_the_record(shown, row)
    said = card_says(row.work, row.hand_in, shown.inputs())
    notes: list[str] = []
    if isinstance(said, Intent):
        if said.work == NOT_YET and row.work == DONE and not shown.not_finished:
            notes.append(BACK_TO_NOT_YET)
        if row.hand_in == NEEDS_HAND_IN and said.hand_in is not None:
            notes.append(OFF_THE_LIST)
    words = row_words(row, look.today)
    return {
        "at": at,
        "name": row.assignment_id,
        "title": words.title,
        "course": words.course,
        "due": words.due,
        "saved": SAVED_LINE.format(status=status_words(row.work, row.hand_in)),
        "saved_done": row.work == DONE,
        "saved_work": row.work,
        "saved_hand_in": row.hand_in,
        "may_say_not_finished": row.work != NOT_YET,
        "draft": shown,
        "offered": shown.offered or bool(shown.next_step),
        "more_open": (
            shown.more is not None
            and (shown.more != row.hand_in or shown.hers.hand_in == shown.more)
        )
        or shown.not_finished
        or problem is not None,
        "problem": problem,
        "notes": notes,
        "undo": undo_shown(state, row, saved),
    }


def states_carried() -> dict[str, str]:
    """Everything the page's script says and asks while a save's outcome is not known: each
    sentence, each button's words and each address, written once here and carried by every
    page that holds a Save or an All good!, so the script holds none of them."""
    return {
        "outcome": OUTCOME,
        "stop": STOP_SAVE_ACTION,
        "result": RESULT,
        "week": WEEK_PAGE,
        "unknown": NOT_SURE_SAVED,
        "checking": STILL_CHECKING,
        "stopped": STOPPED_SAID,
        "stopped-alone": STOPPED_ALONE,
        "check-again": "Check again",
        "back-to-week": "Back to my week",
        "stop-save": "Stop that save",
        "save": "Save",
        "make-changes": "Make changes",
    }


def draw(request: Request, state: ApplicationState, drawn: Drawn) -> HTMLResponse:
    """One page of the check-in, with what its form carries written by the one writer and
    a save key made here. A form that carries no sitting starts one, named by that key: a
    page drawn from an address, and every result. A page drawn from a press carries the
    sitting its form came with."""
    carried = drawn.carried
    hidden = []
    if carried is not None:
        key = new_key()
        hidden = hidden_fields(
            replace(carried, key=key, sitting=carried.sitting or key), drawn.cards
        )
    return templates.TemplateResponse(
        request,
        TEMPLATE,
        {
            **drawn.shows,
            "kind": drawn.kind,
            "hidden": hidden,
            "page": "student",
            "marks": state.settings.page_marks,
            "style": STYLE,
            "script": SCRIPT,
            "status": STATUS,
            "states": states_carried(),
            "actions": {
                "page": PAGE_ACTION,
                "save": SAVE_ACTION,
                "all_good": ALL_GOOD_ACTION,
                "undo": UNDO_ACTION,
                "stop": STOP_SAVE_ACTION,
            },
            "week": WEEK_PAGE,
            "home": HOME,
        },
        status_code=drawn.status_code,
    )


def unreadable_shown(look: Look) -> list[str]:
    """The titles of the work left out of today's check-in because it cannot be read."""
    return [item.title for item in look.check_in.unreadable]


def question_drawn(
    state: ApplicationState,
    look: Look,
    carried: Carried,
    *,
    said: str | None = None,
    status_code: int = 200,
) -> Drawn:
    """The opening question over the list as it stands: the list, the way to her week, and
    Make changes beside All good!. With drafts it says they are not saved and offers to
    resume or discard them, and All good! is not offered. A day with no check-in to make
    shows only the way back, and a list that cannot be read says so. ``said`` is what the
    page says of an All good! that was stopped."""
    count = changes(look, carried)
    return Drawn(
        "question",
        {
            "title": QUESTION,
            "rows": [row_shown(look, row, at) for at, row in enumerate(look.check_in.rows)],
            "unreadable": unreadable_shown(look),
            "cannot_read_one": CANNOT_READ_ONE,
            "not_possible": CANNOT_READ_LIST if not_possible(look.check_in) else None,
            "no_check_in": not look.check_in.rows,
            "not_saved": NOT_SAVED_YET if count else None,
            "count": CHANGES.format(count=count_words(count).capitalize()) if count else None,
            "resume": "update" if carried.page.picked else "picker",
            "said": said,
        },
        carried,
        status_code=status_code,
    )


def picker_drawn(look: Look, carried: Carried) -> Drawn:
    """The picker: the same rows, each with its round control, and the count of the picked."""
    listed = look.check_in.listed
    picked = [name for name in carried.page.picked if name in listed]
    return Drawn(
        "picker",
        {
            "title": PICKER,
            "rows": [
                {**row_shown(look, row, at), "picked": row.assignment_id in picked}
                for at, row in enumerate(look.check_in.rows)
            ],
            "unreadable": unreadable_shown(look),
            "cannot_read_one": CANNOT_READ_ONE,
            "count": PICKED.format(count=count_words(len(picked)).capitalize()) if picked else None,
            "counts": [
                PICKED.format(count=count_words(count).capitalize())
                for count in range(1, len(look.check_in.rows) + 1)
            ],
        },
        replace(carried, came_from="picker"),
        cards=frozenset({"p"}),
    )


def update_drawn(
    state: ApplicationState,
    look: Look,
    carried: Carried,
    *,
    problems: Mapping[str, str] | None = None,
    said: str | None = None,
    step_problem: str | None = None,
    single: bool = False,
    status_code: int = 200,
) -> Drawn:
    """The update page: one card for each picked assignment and one Save. Only a
    one-assignment card opened from a result row offers that row's Undo. ``problems``
    says what a refused Save found on a card, ``said`` what the page says above them, and
    ``step_problem`` what the record said of a next step it will not keep. A page opened
    as one assignment's card stays that card through every redrawing."""
    single = single or carried.came_from == "card"
    at_of = {row.assignment_id: at for at, row in enumerate(carried_rows(carried.page))}
    cards = []
    for name in carried.page.picked:
        row = look.row(name)
        if row is None:
            continue
        cards.append(
            card_shown(
                state,
                look,
                row,
                at_of[name],
                carried.drafts.get(name),
                (problems or {}).get(name),
                saved_row(state, carried.opened_from, name) if single else None,
            )
        )
    return Drawn(
        "update",
        {
            "title": UPDATE,
            "help": HELP,
            "cards": cards,
            "said": said,
            "step_problem": step_problem,
            "quick": QUICK_WORDS,
            "more": MORE_WORDS,
            "single": single,
            "live": {
                "back-to-not-yet": BACK_TO_NOT_YET,
                "off-the-list": OFF_THE_LIST,
                "not-yet": WORK_WORDS[NOT_YET],
                "to-turn-in": NEEDS_HAND_IN,
            },
        },
        replace(carried, came_from="card" if single else "update"),
        cards=frozenset(carried.page.picked),
        status_code=status_code,
    )


def against_the_record(look: Look, carried: Carried, *, said_on: date | None = None) -> Carried:
    """A form's drafts over the record as it stands: the one reading, comparison and
    drawing of her answers, for every page a form comes back to, for a Save and for an All
    good!. Each draft, picked or set aside, on the list or off it, goes through
    ``over_the_record``: a part that is hers stays her answer over whatever the record
    has, and a part that is not hers follows the record. Nothing else decides whether an
    answer is hers. A row moved when the card was drawn over other saved statuses than
    stand, or when the form carried other heads or words for it than it has; the words are
    compared as said on ``said_on``, the form's own day, when that is not today, so that a
    new day alone moves nothing. A draft whose row moved and whose answers are not what
    stands is a question, and a question the form carried stays one while that is so,
    whatever else changed since. An answer equal to the record asks nothing while they are
    equal and stays in the form, to be asked about when the record moves away from it.
    A draft for work that cannot be read or is not on record is left as it came and asks
    nothing here; the changed page names it."""
    shown = {row.assignment_id: row for row in carried_rows(carried.page)}
    day = look.today if said_on is None else said_on
    drafts = dict(carried.drafts)
    asked: set[str] = set()
    for name, draft in carried.drafts.items():
        row = look.row(name)
        if row is None:
            continue
        over = over_the_record(draft, row)
        drafts[name] = over
        drawn_over = (draft.over_work, draft.over_hand_in)
        moved = drawn_over != (row.work, row.hand_in) or shown.get(name) != shown_row(row, day)
        if (moved or name in carried.conflicts) and not isinstance(
            says(look, name, over), Untouched
        ):
            asked.add(name)
    return replace(carried, drafts=drafts, conflicts=frozenset(asked))


def of_today(look: Look, carried: Carried) -> Carried | None:
    """One homework's card of another day as a form of today, or ``None`` for any other
    form, which stays a form of its day. The homework is read afresh: her answers are
    compared with the row as it stands, with the words the card showed compared as said
    on the card's own day, and the form carries today's list, today's version and the
    same sitting. Nothing is written, and the form stays a card's, so a Save of it is a
    correction. A homework that cannot be read or has left the record is not picked in
    it."""
    if carried.came_from != "card" or not carried.page.picked:
        return None
    compared = against_the_record(look, carried, said_on=carried.page.day)
    return replace(compared, page=page_from(look, carried.page.picked))


def pressed_on(carried: Carried, fresh: Carried) -> str:
    """The press a form was sent with, for the same form over other rows: a press on one
    card names its row by position, so it is named again by the row's position in
    ``fresh``. A press on a row that ``fresh`` does not carry only draws the page."""
    pressed = GO.fullmatch(carried.go)
    if pressed is None or not (pressed[2] or "").isdigit():
        return carried.go
    rows = carried_rows(carried.page)
    names = [row.assignment_id for row in carried_rows(fresh.page)]
    at = int(pressed[2])
    if at >= len(rows) or rows[at].assignment_id not in names:
        return DRAWS_AGAIN["card"]
    return f"{pressed[1]}.{names.index(rows[at].assignment_id)}"


def another_day(
    request: Request, state: ApplicationState, look: Look, carried: Carried
) -> HTMLResponse:
    """The answer to a Save of a form of another day, after no receipt was found for it. A
    list's form is told the day it was for. One homework's card becomes a form of today
    and is drawn again with her answers, or, when an answer of hers is on a row that
    moved or the homework cannot be drawn, as the changed page. This Save writes nothing;
    the next one is compared in full."""
    fresh = of_today(look, carried)
    if fresh is None:
        return draw(request, state, earlier_drawn(look, carried))
    if fresh.conflicts or not fresh.page.picked:
        return draw(request, state, changed_drawn(look, fresh, None))
    return draw(
        request, state, update_drawn(state, look, fresh, status_code=status.HTTP_409_CONFLICT)
    )


def picker_or_card(state: ApplicationState, look: Look, carried: Carried) -> Drawn:
    """What a press that asks for the picker draws: the picker, or, for one homework's
    card whose homework can be drawn, that card again, whether or not it holds an answer.
    So a correction never passes the day's list on its way back to a Save."""
    if carried.came_from == "card" and any(look.row(name) for name in carried.page.picked):
        return update_drawn(state, look, carried)
    return picker_drawn(look, carried)


def answer_words(row: Row, said: Untouched | Intent | str | None) -> str:
    """Her answer on a changed row, as the statuses it would leave standing."""
    if not isinstance(said, Intent):
        return status_words(row.work, row.hand_in).replace(" \N{MIDDLE DOT} ", ", ")
    work = row.work if said.work is None else said.work
    hand_in = row.hand_in if said.hand_in is None else said.hand_in
    return status_words(work, hand_in).replace(" \N{MIDDLE DOT} ", ", ")


def changed_drawn(
    look: Look,
    carried: Carried,
    difference: Difference | None,
    *,
    status_code: int = status.HTTP_409_CONFLICT,
) -> Drawn:
    """The changed page: nothing was saved. It carries the list as it stands, with her
    drafts kept and compared with the record by ``against_the_record``, whatever made the
    page fall behind. Each answer of hers on a row that moved shows what Blossom has beside
    it, for her to keep hers or use Blossom's, and stays asked until she does; a new row is
    marked; a draft whose assignment cannot be read or has left the record is named as one
    that cannot be saved, and only then left out of the form."""
    carried = against_the_record(look, carried)
    lost = [name for name in carried.drafts if look.row(name) is None]
    on_record = {item.assignment_id: item.title for item in look.everything.assignments}
    drafts = {name: draft for name, draft in carried.drafts.items() if name not in lost}
    conflicts = set(carried.conflicts)
    new: frozenset[str] = frozenset() if difference is None else frozenset(difference.new)
    fresh = replace(
        carried,
        page=page_from(look, tuple(name for name in carried.page.picked if name not in lost)),
        drafts=drafts,
        conflicts=frozenset(conflicts),
    )
    at_of = {row.assignment_id: at for at, row in enumerate(carried_rows(fresh.page))}
    both = []
    for name in sorted(conflicts & at_of.keys(), key=at_of.__getitem__):
        row = look.row(name)
        if row is None:
            continue
        both.append(
            {
                "at": at_of[name],
                "title": row.assignment.title,
                "course": row.assignment.course,
                "now": status_words(row.work, row.hand_in).replace(" \N{MIDDLE DOT} ", ", "),
                "hers": answer_words(row, says(look, name, drafts[name])),
            }
        )
    unsaved = [name for name in lost if name not in on_record]
    return Drawn(
        "changed",
        {
            "title": LIST_CHANGED,
            "both": both,
            "rows": [
                {**row_shown(look, row, at), "new": row.assignment_id in new}
                for at, row in enumerate(look.check_in.rows)
            ],
            "unreadable": [on_record[name] for name in lost if name in on_record],
            "cannot_read_one": CANNOT_READ_ONE,
            "cannot_be_saved": CANNOT_BE_SAVED.format(count=count_words(len(unsaved)).capitalize())
            if unsaved
            else None,
        },
        fresh,
        status_code=status_code,
    )


def leave_drawn(state: ApplicationState, look: Look, carried: Carried, to: str) -> Drawn:
    """The page that asks before she leaves with unsaved answers, and says whether she is
    checked in. Keep editing is its first button, so Enter keeps her answers."""
    record = look.record
    return Drawn(
        "leave",
        {
            "title": LEAVE,
            "said": NOT_CHECKED_IN
            if record is None
            else STILL_CHECKED_IN.format(time=time_of(state, record.checked_in_at)),
            "keep": "update" if carried.came_from in ("update", "card") else "picker",
            "leave": LEAVE_TO[to],
        },
        carried,
    )


def earlier_drawn(look: Look, carried: Carried) -> Drawn:
    """The page for a form of another day: it cannot check her in for today. One link reads
    whether that day's save was kept, by the form's key and then by its sitting, and one
    starts today's check-in."""
    then = WEEKDAYS[carried.page.day.weekday()]
    see = address(OUTCOME, key=carried.key, sitting=carried.sitting)
    return Drawn(
        "earlier",
        {
            "title": EARLIER_DAY.format(then=then, today=WEEKDAYS[look.today.weekday()]),
            "see": SEE_IF_SAVED.format(then=then),
            "see_href": see if carried.key else None,
        },
        status_code=status.HTTP_409_CONFLICT,
    )


def refused_drawn(carried: Carried | None, *, status_code: int) -> Drawn:
    """The certain refusal: that didn't save, and nothing was changed. With her drafts it
    offers Save under a new key and Make changes; a form that could not be read has none."""
    return Drawn("refused", {"title": DID_NOT_SAVE}, carried, status_code=status_code)


def result_drawn(
    state: ApplicationState,
    look: Look,
    receipt: Receipt | None,
    saved: tuple[SavedRow, ...],
    *,
    every: bool,
) -> Drawn:
    """The result. With a check-in today it says she is checked in and that check-in's own
    time, whatever was saved since; without one it says "Saved" and no time. A receipt of
    another day says that day's check-in saved when its save was a check-in and "Saved"
    when it was a correction, with the save's day and time in both. Each of ``saved``, the
    rows to show, says the two statuses that stood right after its save, kept with the
    row, and, apart, what Blossom has when that differs. A saved row whose homework is on
    record but cannot be read stays, with its title, class, due words and the statuses
    kept with it, with no link and no word of what Blossom has, and is not named again
    as left out of the check-in; one whose homework has left the record has no title to
    show and is left out. Then the work still to turn in, and the ways on. The page's
    form starts a sitting."""
    today = look.today
    other_day = receipt is not None and receipt.day != today
    title = CHECKED_IN_TITLE
    line: str | None = None
    if receipt is not None and other_day:
        title = (
            SAVED_ALONE
            if receipt.how == CORRECTION
            else OTHER_DAY_SAVED.format(then=WEEKDAYS[receipt.day.weekday()])
        )
        line = f"{spoken_day(receipt.day, today)}, {time_of(state, receipt.at)}"
    elif look.record is None:
        title = SAVED_ALONE
    else:
        line = time_of(state, look.record.checked_in_at)
    standing = (look.row(item.assignment_id) for item in look.everything.assignments)
    on_record = {item.assignment_id: item for item in look.everything.assignments}
    kept_unread: set[str] = set()
    rows: list[dict[str, object]] = []
    for one in saved:
        row = look.row(one.assignment_id)
        then = status_words(one.work_after, one.hand_in_after)
        if row is None:
            item = on_record.get(one.assignment_id)
            if item is None:
                continue
            kept_unread.add(item.assignment_id)
            rows.append(
                {
                    "title": item.title,
                    "course": item.course,
                    "due": due_words(item.due_date, today),
                    "chips": chips(*then.split(" \N{MIDDLE DOT} ")),
                    "now": None,
                    "href": None,
                    "options": None,
                }
            )
            continue
        stands = status_words(row.work, row.hand_in)
        words = row_words(row, today)
        card = f"{CARD}/{segment(one.assignment_id)}"
        rows.append(
            {
                "title": words.title,
                "course": words.course,
                "due": words.due,
                "chips": chips(*then.split(" \N{MIDDLE DOT} ")),
                "now": chips(*stands.split(" \N{MIDDLE DOT} ")) if stands != then else None,
                "href": address(card, saved=one.save_key),
                "options": {
                    "add_href": address(card, saved=one.save_key, turn_in="add"),
                    "update_href": address(card, saved=one.save_key, turn_in="update"),
                }
                if row.work == DONE and row.hand_in in (None, UNKNOWN)
                else None,
            }
        )
    return Drawn(
        "result",
        {
            "title": title,
            "time": line,
            "rows": rows if every else rows[:SAVED_SHOWN],
            "show_all": SHOW_ALL.format(count=count_words(len(rows)))
            if len(rows) > SAVED_SHOWN and not every
            else None,
            "show_all_href": address(
                RESULT if receipt else HOME, key=receipt.key if receipt else None, all="1"
            ),
            "to_turn_in": [
                row.assignment.title
                for row in standing
                if row is not None and row.hand_in == NEEDS_HAND_IN
            ],
            "to_turn_in_href": TO_TURN_IN_PAGE,
            "unreadable": [
                item.title
                for item in look.check_in.unreadable
                if item.assignment_id not in kept_unread
            ],
            "cannot_read_one": CANNOT_READ_ONE,
            "may_change": not other_day,
        },
        Carried(page=page_from(look, ()), drafts={}),
    )


def week_card(state: ApplicationState, found: Evaluation) -> dict[str, object]:
    """What the check-in's place on her week holds at one evaluation: the card while a
    check-in is pending, that a check-in is not possible, or the time and the way to the
    result once she is checked in."""
    record = found.record
    return {
        "card": {"title": CARD_TITLE, "start": HOME}
        if pending(found.check_in, checked_in=found.checked_in)
        else None,
        "not_possible": NOT_POSSIBLE
        if not_possible(found.check_in) and not found.checked_in
        else None,
        "checked_in": None
        if record is None
        else {
            "said": CHECKED_IN_AT.format(time=time_of(state, record.checked_in_at)),
            "href": HOME,
        },
    }


def her_week(request: Request, state: ApplicationState, today: date) -> Mapping[str, object]:
    """The check-in's part of her week, from an evaluation made as the page is drawn: the
    card while a check-in is pending, the time and the way to the result once she is
    checked in, that a check-in is not possible when no row can be read, and the reminders
    controls."""
    asked = request.query_params.get("check_in")
    found = evaluate(state, today)
    key = state.push_key
    return {
        **week_card(state, found),
        "status": STATUS,
        "script": SCRIPT,
        "style": STYLE,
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
            "remind": f"{HOME}/remind",
            "test": f"{HOME}/test",
            "stop": f"{HOME}/stop",
            "stopped": address(WEEK_PAGE, check_in="stopped"),
            "week": WEEK_PAGE,
        },
    }


def status_now(state: ApplicationState, asking: str | None) -> dict[str, object]:
    """The status answer at one reading of the record, with this device's asking remembered."""
    today = state.clock.today()
    found = evaluate(state, today)
    kept(state).note_refresh(asking, state.real_clock.now())
    this_device = found.device is not None and asking == found.device.device_id
    block = templates.get_template(PARTIAL).render(part="card", check_in=week_card(state, found))
    return {
        "day": today.isoformat(),
        "version": found.day.version,
        "enrolled": found.device is not None,
        "this_device": this_device,
        "pending": pending(found.check_in, checked_in=found.checked_in),
        "checked_in": found.checked_in,
        "block": block,
        "badge": badge(
            found.check_in,
            enrolled=this_device,
            reminded=found.day.reminded_at is not None,
            checked_in=found.checked_in,
        ),
    }


@hers.get("/status")
async def check_in_status(request: Request, state: State) -> JSONResponse:
    """What her page's script asks for on load and when the page comes back into view: the
    day and its check-in version, whether a device is enrolled and whether it is this one,
    whether a check-in is pending, whether she is checked in, the check-in's place on her
    week as that page draws it, and the badge. The badge is 1 only by the rule and
    only for the enrolled device: a refresh never raises it, and any other device, or one
    that names no subscription, is answered 0."""
    header = request.headers.get(DEVICE_HEADER, "")
    asking = header if DEVICE_ID.fullmatch(header) else None
    async with state.decision_lock:
        answer = await worker_to_the_end(lambda: status_now(state, asking))
    return JSONResponse(answer)


def result_address(key: str, attempt: str = "") -> str:
    """The address of the result a save key names. For a form answered the receipt of
    another key than its own, by ``confirmed`` alone, the address names the attempt's key
    beside the receipt's, so that the page's script can tell this answer is to its own
    attempt. The result itself reads only ``key``."""
    beside = attempt if attempt != key and well_formed(attempt) else None
    return address(RESULT, attempt=beside, key=key)


def to_result(key: str, attempt: str = "") -> RedirectResponse:
    """The answer to an accepted Save or All good!, and to a form ``confirmed`` named a
    receipt for: on to the result the key names."""
    return RedirectResponse(result_address(key, attempt), status_code=status.HTTP_303_SEE_OTHER)


def her_page(
    request: Request,
    state: ApplicationState,
    look: Look,
    carried: Carried,
    press: str,
    *,
    compared: Carried | None = None,
) -> HTMLResponse:
    """Her page again, under a new key, for a form that is told neither that it saved nor
    that nothing changed: nothing was written for it. A form of another day goes by
    ``another_day``. One that does not fit the record, or holds an answer on a row that
    moved, gets the changed page with her answers compared. One that fits is drawn as the
    page it came from: the update page for a Save, the opening question for an All good!.
    ``compared`` is the form after ``against_the_record``, when the caller has it."""
    if carried.page.day != look.today:
        return another_day(request, state, look, carried)
    difference = compare(carried.page, look.check_in, look.everything, version=look.version)
    compared = against_the_record(look, carried) if compared is None else compared
    if not difference.same or compared.conflicts:
        changed = changed_drawn(look, compared, None if difference.same else difference)
        return draw(request, state, changed)
    conflict = status.HTTP_409_CONFLICT
    if press == SAVE_PRESS:
        return draw(request, state, update_drawn(state, look, compared, status_code=conflict))
    return draw(request, state, question_drawn(state, look, compared, status_code=conflict))


def unreadable() -> HTTPException:
    """The answer to a form these pages do not make, or one whose fit to the record
    cannot be judged: a plain error and no page of the check-in's, so that nothing is said
    of a save. The page's script shows it as a save it is not sure of, and a browser as
    its own error."""
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)


def to(place: str) -> RedirectResponse:
    """The answer to a press that only leaves: on to another address."""
    return RedirectResponse(place, status_code=status.HTTP_303_SEE_OTHER)


def card_press(carried: Carried, verb: str, at: int) -> Carried:
    """What a press on one card does to the form, and nothing else: Skip takes the card off
    the page and keeps its drafts set aside; "Undo my changes" drops its drafts; "Clear
    turn-in answer" drops both turn-in answers and keeps the square; "Keep mine" and "Use
    Blossom's" settle a changed row, the second by dropping her answer and taking the card
    off the page."""
    rows = carried_rows(carried.page)
    if at >= len(rows):
        return carried
    name = rows[at].assignment_id
    drafts = dict(carried.drafts)
    page = carried.page
    conflicts = carried.conflicts
    if verb == "skip":
        page = replace(page, picked=tuple(one for one in page.picked if one != name))
    elif verb == "undo":
        drafts.pop(name, None)
    elif verb == "clear" and name in drafts:
        draft = drafts[name]
        drafts[name] = replace(
            draft,
            drawn=True,
            quick=None,
            more=None,
            next_step="",
            hers=replace(draft.hers, hand_in=None),
        )
    elif verb in ("mine", "blossoms"):
        conflicts = conflicts - {name}
        if verb == "blossoms":
            drafts.pop(name, None)
            page = replace(page, picked=tuple(one for one in page.picked if one != name))
    return replace(carried, page=page, drafts=drafts, conflicts=conflicts)


def page_drawn(request: Request, state: ApplicationState, carried: Carried) -> Response:
    """The page a press asks for, drawn from what its form carried; nothing is written.

    ``confirmed`` is asked first, with the key's outcome, the sitting's saves and the
    record read in one read block, the key's outcome first: a form it names a receipt for
    goes to that result. A form whose key is saved with other answers, or stopped, gets
    its page as any other form does, under a new key. Otherwise
    a list's form of another day is told so, and one that does not fit the record gets the
    changed page with her drafts. One homework's card of another day becomes a form of
    today by ``of_today``: an answer of hers on a row that moved is asked about first, and
    otherwise the press is carried out on that form. A form that fits the record is still
    compared draft by draft, and one whose draft was drawn over other answers than stand
    gets the changed page too. A press that asks for the picker from one homework's card
    draws that card.
    Then the press: the picker, the update page, the opening question, a card's own press,
    a changed row settled, or a link out, which asks first only when a draft says
    something. "Use Blossom's" on the last card goes where Skip does, and on one
    homework's own card back where the card was opened from. While a changed row is not
    settled, only the opening question, leaving and discarding are open; every other press
    draws the changed page again.
    """
    today = state.clock.today()
    also = tuple(row.assignment_id for row in carried_rows(carried.page))
    with state.project_state.reading():
        found = saves_of(state).outcome(carried.key)
        look = look_at(state, today, also)
        named = confirmed(state, look, carried, found, PAGE_PRESS)
    if named is not None:
        return to_result(named, carried.key)
    difference = compare(carried.page, look.check_in, look.everything, version=look.version)
    if carried.page.day != today or not difference.same:
        if carried.page.day == today:
            return draw(request, state, changed_drawn(look, carried, difference))
        fresh = of_today(look, carried)
        if fresh is None:
            return draw(request, state, earlier_drawn(look, carried))
        if fresh.conflicts or not fresh.page.picked:
            return draw(request, state, changed_drawn(look, fresh, None))
        carried = replace(fresh, go=pressed_on(carried, fresh))
    compared = against_the_record(look, carried)
    if compared.conflicts - carried.conflicts:
        return draw(request, state, changed_drawn(look, compared, None))
    carried = compared
    pressed = GO.fullmatch(carried.go)
    verb, which = (pressed[1], pressed[2] or "") if pressed else ("", "")
    if which.isdigit():
        carried = card_press(carried, verb, int(which))
    drafted = changes(look, carried)
    checked_in = look.record is not None
    if carried.conflicts and verb not in ("leave", "discard", "open"):
        return draw(request, state, changed_drawn(look, carried, None, status_code=200))
    if verb == "leave" and which in LEAVE_TO:
        if drafted:
            return draw(request, state, leave_drawn(state, look, carried, which))
        return to(LEAVE_TO[which])
    if verb == "discard":
        carried = Carried(page=page_from(look, ()), drafts={}, sitting=carried.sitting)
        drafted = 0
    used = verb == "blossoms"
    if used and carried.came_from == "card" and not carried.page.picked:
        opened = carried.opened_from
        return to(address(RESULT, key=opened) if well_formed(opened) else HOME)
    settled = verb in ("again", "mine", "blossoms", "changed") and checked_in
    if verb in ("picker", "pick") or (settled and not used and not carried.page.picked):
        return draw(request, state, picker_or_card(state, look, carried))
    if (settled or verb in ("next", "update", "skip", "undo", "clear")) and carried.page.picked:
        return draw(request, state, update_drawn(state, look, carried))
    if verb == "next":
        return draw(request, state, picker_or_card(state, look, carried))
    if checked_in:
        if drafted:
            return draw(request, state, leave_drawn(state, look, carried, "home"))
        return to(HOME)
    return draw(request, state, question_drawn(state, look, carried))


@hers.get("", response_class=HTMLResponse, include_in_schema=False)
async def check_in_home(request: Request, state: State) -> Response:
    """The check-in's own address: the opening question over today's list, or the result
    once she is checked in. A weekend, or a day with no list, shows the way back to her
    week and no check-in button."""

    def drawn() -> Response:
        look = look_at(state, state.clock.today())
        if look.record is not None:
            every = request.query_params.get("all") == "1"
            return draw(request, state, result_drawn(state, look, None, look.saved, every=every))
        return draw(
            request,
            state,
            question_drawn(state, look, Carried(page=page_from(look, ()), drafts={})),
        )

    return await asyncio.to_thread(drawn)


@hers.post("/page", response_class=HTMLResponse, include_in_schema=False)
async def check_in_page(request: Request, state: State) -> Response:
    """Every press that only draws: the picker, the update page, the changed page, the
    page that asks before leaving. It writes nothing. A form these pages do not make is
    refused, 422."""
    carried = await carried_of(request)
    if carried is None:
        raise unreadable()
    return await asyncio.to_thread(lambda: page_drawn(request, state, carried))


def dropped(request: Request, state: ApplicationState) -> HTMLResponse:
    """The answer the trial page's switch puts in place of one: a bare 503 with its
    sentence and the way back to her week. The write it follows was made."""
    return draw(
        request,
        state,
        Drawn("dropped", {"title": DROPPED}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE),
    )


def save_now(request: Request, state: ApplicationState, carried: Carried) -> Response:
    """Her Save, under the decision lock: the store's one transaction, and the page its
    outcome asks for.

    Her answers are read from the form as it came, for the digest kept with the key and
    for ``confirmed``, before the form is compared with the record. ``confirmed`` is asked
    first: a form it names a receipt for goes to that result, and nothing is written. A
    form of another day is never saved: ``another_day`` answers it, also when it is the
    store that finds the day has changed since this press read it, and the day is then
    read again for the page. A form whose key is saved with other answers, a form whose
    key is stopped and that does not fit the record, and a form with an answer of hers on
    a row that moved, asked about on this press or carried as not settled, are never
    saved either: ``her_page`` draws her page again with her answers compared.

    Then the store. A written save goes to its result. A refused card and words the
    record will not keep draw the update page again with every draft; a changed record
    asks ``confirmed`` again and then draws her page. A stopped key and a refusal that is
    certain say that nothing changed only while ``nothing_changed`` says so, from a fit
    read in this hold of the lock. Only a form from the update page of today's list is
    saved as a check-in; a card's form, and one that does not say where it came from, is
    saved as a correction.

    Every way this can answer with a result: ``confirmed`` in front, ``confirmed`` again
    after the store found the record changed, and the store's own write of this key."""
    today = state.clock.today()
    saves = saves_of(state)
    also = tuple(row.assignment_id for row in carried_rows(carried.page))
    sent = carried
    digest = digest_of(statements(sent))
    found = saves.outcome(carried.key)
    look = look_at(state, today, also)
    named = confirmed(state, look, sent, found, SAVE_PRESS)
    if named is not None:
        return to_result(named, sent.key)
    if carried.page.day != today:
        return another_day(request, state, look, carried)
    fits = nothing_changed(look, sent)
    carried = against_the_record(look, carried)
    told_nothing = isinstance(found, SavedAlready) or (isinstance(found, KeyStopped) and not fits)
    if carried.conflicts or told_nothing:
        return her_page(request, state, look, sent, SAVE_PRESS, compared=carried)
    picked = carried.page.picked
    cards = {name: carried.drafts.get(name, Draft()).inputs() for name in picked}
    step_problem: str | None = None
    try:
        outcome = saves.save(
            carried.key,
            carried.page,
            cards,
            correction=carried.came_from != LIST_SAVE,
            sitting=carried.sitting or None,
            read=lambda: read_everything(state.project_state, state.project_state, also=also),
            now=state.real_clock.now(),
            today=today,
            digest=digest,
        )
    except TextRefused as refusal:
        outcome = None
        step_problem = words_refused(refusal, next_action=True)
    except (CouldNotSave, sqlite3.Error, StoreBusy, WriterBusy):
        if not fits:
            return her_page(request, state, look, sent, SAVE_PRESS, compared=carried)
        return draw(
            request,
            state,
            refused_drawn(carried, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR),
        )
    if isinstance(outcome, SaveWritten):
        if kept(state).take_drop():
            return dropped(request, state)
        return to_result(outcome.receipt.key, sent.key)
    if isinstance(outcome, ListChanged) and outcome.difference.day:
        today = state.clock.today()
    look = look_at(state, today, also)
    unprocessable = status.HTTP_422_UNPROCESSABLE_CONTENT
    if step_problem is not None:
        return draw(
            request,
            state,
            update_drawn(
                state, look, carried, step_problem=step_problem, status_code=unprocessable
            ),
        )
    if isinstance(outcome, CardsRefused):
        problems = {name: CARD_REFUSALS[reason] for name, reason in outcome.cards}
        return draw(
            request,
            state,
            update_drawn(state, look, carried, problems=problems, status_code=unprocessable),
        )
    if isinstance(outcome, ListChanged | SavedAlready) or not nothing_changed(look, sent):
        named = confirmed(state, look, sent, saves.outcome(sent.key), SAVE_PRESS)
        if named is not None:
            return to_result(named, sent.key)
        return her_page(request, state, look, sent, SAVE_PRESS)
    if isinstance(outcome, KeyStopped):
        return draw(
            request,
            state,
            update_drawn(
                state, look, carried, said=STOPPED_SAID, status_code=status.HTTP_409_CONFLICT
            ),
        )
    code = unprocessable if isinstance(outcome, Malformed) else status.HTTP_409_CONFLICT
    return draw(request, state, refused_drawn(carried, status_code=code))


@hers.post("/save", response_class=HTMLResponse, include_in_schema=False)
async def save(request: Request, state: State) -> Response:
    """Her Save: everything the picked cards say, once, or nothing. The answer to a kept
    save is a 303 to its result; when the trial page's switch is set, the write is made
    and this one answer is a 503 page that says so."""
    carried = await carried_of(request)
    if carried is None:
        raise unreadable()
    async with state.decision_lock:
        return await worker_to_the_end(lambda: save_now(request, state, carried))


def all_good_now(request: Request, state: ApplicationState, carried: Carried) -> Response:
    """Her All good!, under the decision lock: one check-in over exactly the list the page
    showed, and no homework report. Her drafts are compared with the record first, by
    ``against_the_record``: an answer of hers on a row that moved draws the changed page,
    and with a draft that says something All good! is not offered, so the opening question
    is drawn again; nothing is written by either. An answer of hers that the record agrees
    with is not counted, and the check-in ends it.

    ``confirmed`` is asked first, as for a Save, and again when the store finds the record
    changed. A form whose key is saved with other answers, or stopped while the form does
    not fit the record, gets ``her_page``. "Stopped. Nothing changed." and the certain
    refusal are said only while ``nothing_changed`` says so. Every way this can answer
    with a result: ``confirmed`` in front, ``confirmed`` again after the store found the
    record changed, and the store's own write of this key."""
    today = state.clock.today()
    saves = saves_of(state)
    also = tuple(row.assignment_id for row in carried_rows(carried.page))
    sent = carried
    digest = digest_of(statements(sent))
    found = saves.outcome(carried.key)
    look = look_at(state, today, also)
    named = confirmed(state, look, sent, found, ALL_GOOD_PRESS)
    if named is not None:
        return to_result(named, sent.key)
    fits = nothing_changed(look, sent)
    if carried.page.day == today:
        carried = against_the_record(look, carried)
        if carried.conflicts:
            return draw(request, state, changed_drawn(look, carried, None))
        if changes(look, carried):
            return draw(request, state, question_drawn(state, look, carried, status_code=409))
    if isinstance(found, SavedAlready) or (isinstance(found, KeyStopped) and not fits):
        return her_page(request, state, look, sent, ALL_GOOD_PRESS)
    try:
        outcome = saves.all_good(
            carried.key,
            replace(carried.page, picked=(), off_list=()),
            sitting=carried.sitting or None,
            read=lambda: read_everything(state.project_state, state.project_state),
            now=state.real_clock.now(),
            today=today,
            digest=digest,
        )
    except (CouldNotSave, sqlite3.Error, StoreBusy, WriterBusy):
        if not fits:
            return her_page(request, state, look, sent, ALL_GOOD_PRESS)
        return draw(
            request,
            state,
            refused_drawn(None, status_code=status.HTTP_500_INTERNAL_SERVER_ERROR),
        )
    if isinstance(outcome, SaveWritten):
        if kept(state).take_drop():
            return dropped(request, state)
        return to_result(outcome.receipt.key, sent.key)
    if isinstance(outcome, ListChanged) and outcome.difference.day:
        today = state.clock.today()
    look = look_at(state, today, also)
    if isinstance(outcome, NoCheckIn):
        return draw(request, state, question_drawn(state, look, carried, status_code=409))
    if isinstance(outcome, ListChanged | SavedAlready) or not nothing_changed(look, sent):
        named = confirmed(state, look, sent, saves.outcome(sent.key), ALL_GOOD_PRESS)
        if named is not None:
            return to_result(named, sent.key)
        return her_page(request, state, look, sent, ALL_GOOD_PRESS)
    if isinstance(outcome, KeyStopped):
        return draw(
            request,
            state,
            question_drawn(state, look, carried, said=STOPPED_ALONE, status_code=409),
        )
    return draw(request, state, refused_drawn(None, status_code=422))


@hers.post("/all-good", response_class=HTMLResponse, include_in_schema=False)
async def all_good(request: Request, state: State) -> Response:
    """Her All good!: one check-in record and no homework report, accepted only over the
    exact list the page showed. The answer is a 303 to the result; when the trial page's
    switch is set, the write is made and this one answer is a 503 page that says so."""
    carried = await carried_of(request)
    if carried is None:
        raise unreadable()
    async with state.decision_lock:
        return await worker_to_the_end(lambda: all_good_now(request, state, carried))


@hers.get("/result", response_class=HTMLResponse, include_in_schema=False)
async def result(request: Request, state: State) -> Response:
    """The result a save key names, read from its receipt, so a reload, another device or
    a link shows the same thing. The newest save of its day, with no row taken back, shows
    every homework saved that day; any other shows its own rows. A key with no receipt
    goes to the check-in's own address, which shows the day as the record has it."""
    key = request.query_params.get("key", "")

    def drawn() -> Response:
        receipt = saves_of(state).receipt(key)
        if receipt is None:
            return to(HOME)
        shown = saves_of(state).shown_with(receipt)
        also = tuple(row.assignment_id for row in shown)
        look = look_at(state, state.clock.today(), also)
        every = request.query_params.get("all") == "1"
        return draw(request, state, result_drawn(state, look, receipt, shown, every=every))

    return await asyncio.to_thread(drawn)


def attempt_answer(
    state: ApplicationState, look: Look, carried: Carried, found: object, press: str
) -> dict[str, str]:
    """What a page's script is told of an attempt it holds the whole form of, asked as the
    press the attempt was. ``found`` is what is kept under the attempt's key, read before
    ``look``. It only reads.

    While the form still fits the record, ``nothing_changed``: a key with nothing kept is
    not known, and a stopped key is stopped, with a new key made here and kept nowhere,
    for a fresh Save of the same form, which the server compares in full when it arrives.
    Otherwise ``confirmed`` is asked as that press would ask it: a receipt it names is
    saved, with the address of that result naming the attempt. A key saved with other
    answers, and a form that does not fit the record and has no receipt, is told to ask
    for the page: the script sends the form plainly to the address that only draws."""
    if nothing_changed(look, carried):
        if isinstance(found, KeyStopped):
            return {"outcome": "stopped", "key": new_key()}
        if isinstance(found, NotKnown):
            return {"outcome": "not_known"}
    named = confirmed(state, look, carried, found, press)
    if named is not None:
        return {"outcome": "saved", "result": result_address(named, carried.key)}
    return {"outcome": ASK_FOR_THE_PAGE}


async def attempt_of(request: Request) -> Carried:
    """The whole form of an attempt, as a look-up and a stop carry it: a form these pages
    make, sent with the press of a Save or an All good!, under a key of a key's shape.
    Anything else cannot be judged and is answered by ``unreadable``."""
    carried = await carried_of(request)
    presses = (SAVE_PRESS, ALL_GOOD_PRESS)
    if carried is None or carried.go not in presses or not well_formed(carried.key):
        raise unreadable()
    return carried


@hers.post("/outcome", include_in_schema=False)
async def look_up(request: Request, state: State) -> Response:
    """The look-up of an attempt, for a page's script: its whole form, and in JSON whether
    it is saved, with the address of the receipt ``confirmed`` named, stopped, not known,
    or to be sent plainly for its page. It only reads: the key's outcome, the sitting's
    saves and the record in one read block, the key's outcome first."""
    carried = await attempt_of(request)

    def read() -> dict[str, str]:
        also = tuple(row.assignment_id for row in carried_rows(carried.page))
        with state.project_state.reading():
            found = saves_of(state).outcome(carried.key)
            look = look_at(state, state.clock.today(), also)
            return attempt_answer(state, look, carried, found, carried.go)

    return JSONResponse(await asyncio.to_thread(read))


@hers.get("/outcome", include_in_schema=False)
async def outcome(request: Request, state: State) -> Response:
    """What a browser with no form at hand is shown of a save key and its sitting. It only
    reads, and it confirms no answers: a receipt is shown by its name and day. A saved
    key goes to its result; otherwise the newest save of the sitting goes to its result;
    a key that has no key's shape goes to the check-in's own address. A stopped key whose
    sitting has no save is shown "Stopped. Nothing changed." and the way back to her
    week. A key with nothing kept is shown that Blossom is still checking, with Check
    again and Stop that save, since a key with nothing kept proves nothing."""
    key = request.query_params.get("key", "")
    named = request.query_params.get("sitting", "")[:KEY_LENGTH]
    sitting = named if well_formed(named) else ""

    def read() -> tuple[object, str | None]:
        saves = saves_of(state)
        with state.project_state.reading():
            found = saves.outcome(key)
            return found, saves.newest_of(sitting)

    found, newest = await asyncio.to_thread(read)
    if isinstance(found, SavedAlready):
        return to_result(key)
    if isinstance(found, Malformed):
        return to(HOME)
    if newest is not None:
        return to_result(newest)
    return draw(
        request,
        state,
        Drawn(
            "checking",
            {
                "title": STOPPED_ALONE if isinstance(found, KeyStopped) else STILL_CHECKING,
                "stopped": isinstance(found, KeyStopped),
                "again": address(OUTCOME, key=key, sitting=sitting),
                "key": key,
                "sitting": sitting,
            },
        ),
    )


@hers.post("/stop-save", include_in_schema=False)
async def stop_save(request: Request, state: State) -> Response:
    """Her "Stop that save": settle a key whose save is not known to have arrived, in one
    transaction. A save that was kept first is not stopped; a key stopped first refuses
    every later arrival.

    A page's script sends the attempt's whole form and is answered in JSON by
    ``attempt_answer``, in the same hold of the decision lock: the key is settled first,
    and the fit and ``confirmed`` are read after it. A browser with scripts off sends the
    key and its sitting from the page that says Blossom is still checking, and is sent to
    the result of a saved key, or to what the outcome address shows of the key and the
    sitting."""
    if not wants_a_page(request):
        carried = await attempt_of(request)

        def settle() -> dict[str, str]:
            today = state.clock.today()
            found = saves_of(state).stop(carried.key, now=state.real_clock.now(), today=today)
            also = tuple(row.assignment_id for row in carried_rows(carried.page))
            look = look_at(state, today, also)
            return attempt_answer(state, look, carried, found, carried.go)

        async with state.decision_lock:
            return JSONResponse(await worker_to_the_end(settle))
    form = await form_of(WithinBytes(request, BODY_BYTES), most_fields=FIELDS_CARRIED)
    key, sitting = form.get("key", ""), form.get("sitting", "")
    if not isinstance(key, str) or len(key) > KEY_LENGTH:
        key = ""
    if not isinstance(sitting, str) or not well_formed(sitting[:KEY_LENGTH]):
        sitting = ""
    async with state.decision_lock:
        found = await worker_to_the_end(
            lambda: saves_of(state).stop(key, now=state.real_clock.now(), today=state.clock.today())
        )
    if isinstance(found, SavedAlready):
        return to_result(key)
    if isinstance(found, Malformed):
        return to(HOME)
    return to(address(OUTCOME, key=key, sitting=sitting[:KEY_LENGTH]))


@hers.get("/homework/{assignment_id}", response_class=HTMLResponse, include_in_schema=False)
async def homework_card(request: Request, state: State, assignment_id: str) -> Response:
    """The card of one assignment, on the list or off it, on any day: what Blossom has.
    Opened from a result row, ``saved`` names that row's save, on any day the saves are
    kept, and the card offers the Undo that save still has or says it was changed after.
    ``turn_in=add`` opens it with "Not yet" chosen as a draft and the next step's field;
    ``turn_in=update`` opens it as saved. Opening writes nothing."""
    turn_in = request.query_params.get("turn_in")
    key = request.query_params.get("saved", "")[:KEY_LENGTH]

    def drawn() -> Response:
        look = look_at(state, state.clock.today(), (assignment_id,))
        row = look.row(assignment_id)
        if len(assignment_id) > ID_LENGTH or row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        drafts: dict[str, Draft] = {}
        if turn_in == "add" and row.work == DONE:
            drafts[assignment_id] = replace(
                first_draft(row),
                quick=NEEDS_HAND_IN,
                more=None,
                offered=True,
                hers=Answers(hand_in=NEEDS_HAND_IN),
            )
        carried = Carried(page=page_from(look, (assignment_id,)), drafts=drafts, opened_from=key)
        return draw(request, state, update_drawn(state, look, carried, single=True))

    return await asyncio.to_thread(drawn)


@hers.post("/undo", include_in_schema=False)
async def undo(request: Request, state: State) -> Response:
    """Her Undo on a saved row: take back what one save wrote for one assignment, when
    every part it wrote still stands, in one transaction. A stale or repeated Undo writes
    nothing. Either way the answer is that assignment's card under the same save, which
    shows what stands."""
    form = await form_of(WithinBytes(request, BODY_BYTES), most_fields=FIELDS_CARRIED)
    key, name = form.get("key", ""), form.get("assignment", "")
    if not (isinstance(key, str) and isinstance(name, str)) or len(name) > ID_LENGTH:
        return to(HOME)
    async with state.decision_lock:
        await worker_to_the_end(
            lambda: saves_of(state).undo(
                key[:KEY_LENGTH], name, now=state.real_clock.now(), today=state.clock.today()
            )
        )
    return to(address(f"{CARD}/{segment(name)}", saved=key[:KEY_LENGTH]))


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
    to her week; the page's script is answered in JSON."""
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
            checked_in=found.checked_in,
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
            tokens=state.push_tokens,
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

    A reminder is sent only when the rule says so: a device enrolled, a school day, a
    check-in pending with a row that can cause a reminder, and the day not reminded
    already. A test needs a device and a minute since the last. The send is three steps.
    Under the decision lock, the rule is applied and, when it sends, the send is kept with
    its answer unknown and a reminder's day is marked reminded. The lock is let go and the
    message is handed to the transport, once. Under the lock again the answer is kept: a
    refused reminder clears the day's mark, and a subscription that is gone removes the
    device if it is still the same one. A transport that fails, or a request that ends
    before its answer, leaves the answer unknown and the day reminded, so nothing is sent
    twice.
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


@router.post(SIGN_IN_ACTION, response_class=HTMLResponse, include_in_schema=False)
async def sign_in_kept(request: Request, state: State) -> Response:
    """The passphrase from a sign-in page that kept a check-in's fields. The try is the
    sign-in's own, counted with every other from the device. A wrong one, or a wait,
    shows the page again with the fields. A parent's goes to the parent's home, and the
    fields are dropped. Hers draws the page the form came from, through the one function
    that only draws: the key is looked up first, the day, list and record are compared
    afresh, and whatever press the form was first sent with, a Save or an All good!
    included, is not carried out. Fields these pages do not make are dropped, and the
    sign-in answers as it does alone."""
    fields = await fields_of(request, beside=1)
    passphrase = "" if fields is None else fields.pop("passphrase", "")
    carried = None if fields is None else carried_read(fields)
    answer = await asyncio.to_thread(take_passphrase, request, state, passphrase, None)
    if carried is None:
        return answer
    if answer.status_code != status.HTTP_303_SEE_OTHER:
        waiting = answer.headers.get("retry-after")
        return sign_in_page_keeping(
            request,
            carried,
            status_code=answer.status_code,
            problem=WRONG if waiting is None else WAIT,
            headers=None if waiting is None else {"Retry-After": waiting},
        )
    if role_for(passphrase, state.settings) is not Principal.STUDENT:
        return answer
    request.state.household = Principal.STUDENT
    again = replace(carried, go=draws_again(carried))
    page = await asyncio.to_thread(lambda: page_drawn(request, state, again))
    for cookie in answer.headers.getlist("set-cookie"):
        page.headers.append("set-cookie", cookie)
    return page


@router.get(SCRIPT, include_in_schema=False)
def script() -> Response:
    """The script her week loads on a check-in trial copy. It holds no data, so a parent
    may read it too."""
    return Response(SCRIPT_FILE.read_bytes(), media_type="text/javascript")


@router.get(STYLE, include_in_schema=False)
def style() -> Response:
    """The style of the check-in's pages, served only on a check-in trial copy. It holds
    no data, so a parent may read it too."""
    return Response(STYLE_FILE.read_bytes(), media_type="text/css")


router.include_router(hers)
