# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""The daily homework check-in: its list, the press under it, its status, her reminders.

These routes are mounted only where the check-in is served: on a household's server
started with ``BLOSSOM_CHECK_IN`` on, or on a check-in trial copy, a sample week started
with ``BLOSSOM_CHECK_IN_TRIAL`` on. Anywhere else none of their addresses answers, and her
week is handed nothing to draw a check-in with.

Everything here decides by the rules in ``blossom.check_in`` and writes through
``blossom.stores.check_in_saves``, whose check-in press is one transaction of the record
store. A press that writes runs under the application's decision lock, in a worker, as her
update does. Locks are taken in one order: the decision lock, the record's, the check-in
store's.

The list is today's homework, one row for each, in the one order the rules give. A row is
a link to its homework's card, and shows the class on a line of its own, the title, the
due day and what Blossom has. The page is worked out afresh each time it is drawn, from
the record and the day's saves: nothing remembers that a check-in was started. Asked with
a save key, the list says what came of that save at this reading: that it stands, with
Undo; that it was taken back; or that it was changed since. No homework text is put in an
address.

The button under the list is one ordinary form. It carries, in two bounded hidden fields
read by one function and written by one other, the household day and each shown row's id,
both heads and the digest of its words. The press checks her in only over exactly the
list the page showed: a page of another day is answered with today's list and what day
the page was for, and a list that differs in any row is drawn again with the rows that
are new or changed marked, and nothing is written by either. A store that fails at the
press is answered only that it is not sure the press saved. A form these pages do not make
is answered a plain error.

A homework's card is one ordinary form about that one homework. It carries a save key
made as the card is drawn, the day, both heads and the digest of the words it was drawn
over, and her answers with a mark for each part that is hers. Its Save is stored once
under the key, in the store's one transaction, and never makes a check-in: a key that is
settled, a card of another day, and a homework whose heads or words moved store nothing
and draw the card again with her answers kept, or send her to the list when the homework
is gone or Blossom already has her answers. The digest that tells her own save from
another is worked out here from the form's fields. Undo takes back everything one save
wrote, or nothing. Back, "Keep editing" and the presses inside More only draw.

Three states of a card's homework are kept apart. One that is not on record is gone, and
the list says so. One that is on record while her updates or her hand-in record cannot be
read gets its card back from every press as the form carried it, with her answers, under
the sentence that says Blossom cannot read it, and nothing is written. And a store or a
reading that fails never drops her answers: a card's form also carries the title, class
and due words it was drawn with, for display alone, so a press that would write is
answered only that it is not sure it saved, with the whole card carried, and a press that
writes nothing draws the card from its form alone.

A press that meets an ended sign-in is answered by the sign-in page, which keeps the
form's fields. Her passphrase then opens the list, or draws the card with her answers,
and the press is not carried out.

The status answer is what her page's script asks for. The badge is the enrolled device's
alone: any other device is answered none. Her Remind me press is decided in one
transaction of the check-in store, under the decision lock: it enrolls her device when
none is enrolled, keeps it with its minute between tests when it is the one enrolled
already, and while another device is enrolled it is answered that reminders are on for
another device, 409, and nothing is written, unless the press says ``"replace": true``,
her press of "Remind me on this device instead", which takes the other's place. A reminder
is handed to the transport the application was started with, in three steps: the rule and
the send's row under the lock, the request outside it, the answer under it again. It
opens the address the server was set to, whoever sent it. Only the enrolled device sends
itself a test or stops its reminders: each of the two presses names its device in a
header, which is compared with the enrolled one under the decision lock, and any other
press changes and sends nothing.
A Stop sent as a plain form names no device, so it never stops. A transport says whether
it reaches Apple, each send is kept with that, and every answer said of one names Apple or
says it was simulated.
No address of a device, no key and no homework text is logged.
"""

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from hmac import compare_digest
from pathlib import Path
from typing import Annotated, Final, overload
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from blossom.agent.runs import worker_to_the_end
from blossom.authored_text import TextRefused
from blossom.check_in import (
    ALREADY_REMINDED,
    CHECKED_IN,
    DUE_TODAY,
    DUE_TOMORROW,
    HAND_IN_STATES,
    HAND_IN_WORDS,
    NEAR_TODAY,
    NEAR_TOMORROW,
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
    Named,
    Page,
    Refused,
    Row,
    ShownRow,
    already_has_digest,
    answer_apart,
    answers_digest,
    answers_drawn,
    answers_read,
    badge,
    card_says,
    compare,
    not_possible,
    pending,
    reminder_decision,
    row_of,
    row_words,
    shown_row,
    still_to_save,
    todays_check_in,
    unreadable_named,
)
from blossom.check_in_schedule import (
    EXPIRES,
    Evaluated,
    HandOver,
    Reading,
    Reminders,
    Scheduled,
    Step,
    Unhanded,
    Window,
    at_the_call,
    at_the_lock,
    held_seconds,
    reading_at,
)
from blossom.clock import day_at, spoken_time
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
from blossom.routes.household import WAIT, WRONG, take_passphrase
from blossom.routes.navigation import WEEK_PAGE, address, segment
from blossom.routes.student import HersAlone
from blossom.stores.check_in import (
    CheckInStore,
    CounterExhausted,
    DayRecord,
    Device,
    Enrolled,
    NotBegun,
    Send,
    StoredValueUnreadable,
    Subscription,
    kept_from,
)
from blossom.stores.check_in_saves import (
    CardRefused,
    CheckedIn,
    CheckInRecord,
    CheckInSaves,
    HomeworkGone,
    HomeworkUnreadable,
    KeyStopped,
    ListChanged,
    Malformed,
    NotKnown,
    NotSaved,
    SavedAlready,
    SavedRow,
    SaveWritten,
    TakenBack,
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
    PushTransport,
    apple_push_endpoint,
    check_in_address,
    device_keys,
    held_for,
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
"""The check-in's own address: today's list, which says so once she is checked in."""
STATUS: Final = f"{HOME}/status"
SCRIPT: Final = f"{HOME}/script.js"
STYLE: Final = f"{HOME}/style.css"
FINISH_ACTION: Final = f"{HOME}/finish"
"""Where the button under the list sends its form."""
UNDO_ACTION: Final = f"{HOME}/undo"
"""Where the Undo of one saved row sends its form."""
CARD: Final = f"{HOME}/homework"
"""The address of one homework's card, before the homework's id."""
SIGN_IN_TEMPLATE: Final = "sign_in.html"
"""The sign-in page, which keeps a check-in's fields when it is handed them."""
SIGN_IN_ACTION: Final = "/sign-in/check-in"
"""Where the sign-in page that keeps a check-in's fields sends its passphrase. It is under
the sign-in's own address, so it is open to a device with no sign-in."""
SAVE_ACTION: Final = f"{HOME}/save"
"""Where a card's Save sends its form."""
PAGE_ACTION: Final = f"{HOME}/page"
"""Where a card's form goes for a press that only draws a page."""
OUTCOME_ACTION: Final = f"{HOME}/outcome"
"""Where "Check again" sends a card's form, to ask what came of its Save."""
STOP_SAVE_ACTION: Final = f"{HOME}/stop-save"
"""Where "Stop that save" sends a card's form."""
PRESSES_KEPT: Final = frozenset(
    {FINISH_ACTION, SAVE_ACTION, UNDO_ACTION, PAGE_ACTION, OUTCOME_ACTION, STOP_SAVE_ACTION}
)
"""The presses whose form a sign-in page keeps when the sign-in has ended. No other
press, and no other page's form, is kept."""
UNDO_FIELDS: Final = ("key", "assignment")
"""The fields the Undo of the list's line sends, once each, and no other."""
CARD_STATES: Final = {
    "w": WORK_STATES,
    "a": WORK_STATES,
    "h": HAND_IN_STATES,
    "q": HAND_IN_STATES,
    "m": HAND_IN_STATES,
    "t": HAND_IN_STATES,
}
"""The closed values of each field of a card that carries a status: ``w`` the saved work
status the card was drawn over, ``h`` the saved turn-in state it was drawn over, ``a`` the
mark of an answer of hers about the work, ``t`` the mark of a turn-in answer of hers,
``q`` the turn-in answer under the square and ``m`` the one inside More."""
CARD_MARKS: Final = ("d", "f", "n")
"""The fields of a card that are 1 or absent: ``d`` the card was drawn, ``f`` the square,
``n`` not finished."""
CARD_WORDS: Final = ("title", "course", "due")
"""The fields of a card that carry the words it was drawn with: its title, its class and
its due words. They are for display alone, when no reading of the record can be made:
nothing compares them, trusts them or stores them."""
WORDS_LENGTH: Final = 500
"""The most characters a card carries of its title, of its class or of its due words."""
CARD_FIELDS: Final = frozenset(
    {
        "key",
        "assignment",
        "day",
        "work_head",
        "hand_in_head",
        "seen",
        "saved",
        "go",
        *CARD_WORDS,
        *CARD_MARKS,
        *CARD_STATES,
    }
)
"""Every field a card's form may send, each once: the save key, the homework, the day the
card was drawn, both heads and the digest of the words it was drawn over, the key of the
save whose Undo it offers, the press, the words the card was drawn with, and the answers.
A card holds no next step: that stays on the homework's own page."""
GO: Final = frozenset(
    {"save", "back", "keep", "undo", "mine", "clear", "blossoms", "check", "stop"}
)
"""The presses a card's form names."""
QUICK_WORDS: Final = {TURNED_IN: "Yes", NEEDS_HAND_IN: "Not yet", NOT_REQUIRED: "No need"}
"""The three turn-in answers of the row under the square, in the order shown."""
MORE_WORDS: Final = {**QUICK_WORDS, UNKNOWN: "Not sure"}
"""The turn-in answers inside More."""
REMINDERS_ANCHOR: Final = "reminders"
"""The id of the reminders controls on her week, where a Stop press lands."""
DEVICE_HEADER: Final = "X-Check-In-Device"
"""The header a page's script names its own device in: the SHA-256 of its push endpoint."""
DEVICE_ID: Final = re.compile(r"[0-9a-f]{64}")
ENROLLMENT_HEADER: Final = "X-Check-In-Enrollment"
"""The header a Stop press of the page's script names, beside its device, the enrollment
version the press was made against: the one the last status answer for this device gave."""
ENROLLMENT_VERSION: Final = re.compile(r"[0-9]{1,18}")
"""The shape of an enrollment version a Stop may name: a decimal number of at most 18
digits. Any other header names none."""
SUBSCRIPTION_LIMIT: Final = 4096
"""The most bytes a subscription's JSON may be."""
SUBSCRIPTION_FIELDS: Final = frozenset({"endpoint", "p256dh", "auth"})
REPLACE: Final = "replace"
"""The one key a Remind me press may carry beside its subscription, with the JSON value
true alone: her press of "Remind me on this device instead"."""
ROWS_CARRIED: Final = 100
"""The most rows a list's form may carry."""
ROWS_BYTES: Final = 48 * 1024
"""The most bytes any one field of a list's form may be."""
BODY_BYTES: Final = 160 * 1024
"""The most bytes a list's form may be, as sent."""
LIST_FIELDS: Final = ("day", "rows")
"""The fields a list's form sends, once each, and no other."""
ID_LENGTH: Final = 200
"""The most characters of an id, a head or a digest a carried row may hold."""
WEEKDAYS: Final = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CHIPS: Final = {
    "Not yet": "not-yet",
    "Still to turn in": "to-turn-in",
    NO_UPDATE: "quiet",
    "Not sure": "quiet",
}
"""The look of a status chip by its words; any other status looks done."""
NEAR_WORDS: Final = {NEAR_TODAY: "Today", NEAR_TOMORROW: "Tomorrow"}
"""The word a row's due line says in her week's tint for a date that is near."""
NEAR_OF: Final = {DUE_TODAY: NEAR_TODAY, DUE_TOMORROW: NEAR_TOMORROW}
"""Which near date a card's carried due words say, for a card drawn from its form alone."""
HAS_DIGEST: Final = re.compile(r"[0-9a-f]{64}")
"""The shape of the digest an address carries for answers Blossom already has."""
TEST_SECONDS: Final = 60
"""How long the push service may hold a test message."""
LEAST_SECONDS: Final = 60
"""The least time the push service is asked to hold a reminder."""
REMINDERS_END: Final = EXPIRES
"""When a day's undelivered reminder stops being worth showing, in the household's zone:
the schedule's own expiry, seven in the evening."""
STAND_IN_CONTACT: Final = "mailto:stand-in@blossom.invalid"
"""Who a message says it is from when no contact is set, which only the stand-in transport
allows: a reserved name nothing can be written to, in a message that is never sent."""

NOT_HERS: Final = "Sign in as the student to use the check-in."
ON: Final = "Reminders are on for this device."
ON_FOR_A_PHONE: Final = "Reminders are on for a phone."
"""What her week says while a device is enrolled and the status has not said which: the
sentence of the parent's page, which takes its routes from this module and so holds its
own copy. A test keeps the two the same."""
OTHER_DEVICE: Final = "Reminders are on for another device."
OFF: Final = "Reminders are off for this device."
COULD_NOT_TELL: Final = "We couldn't tell if reminders are on."
"""What her week's script says when a status request or her Remind me press leaves it not
known whether reminders are on: it claims neither on nor off."""
ROW_SAYS: Final = {
    "mine": "On this device",
    "other": "On another device",
    "off": "Off",
    "unconfirmed": "On for a phone",
    "unknown": "Status unknown",
}
"""The few words her week's closed Reminders row says, by what is known: this device is the
enrolled one, another is, none is, one is and the status has not said which, or nothing."""
ROW_ABOUT: Final = {
    "mine": "You can still check in if you turn reminders off.",
    "other": "Switching moves reminders here. Your other device will stop getting them.",
    "off": "You can get reminders on this device.",
}
"""What the open row says over its button, by what the status answered. With none enrolled
it is said only on a device that can be enrolled; any other is told what it needs first."""
DENIED: Final = "To get reminders on this device, allow notifications for Blossom in Settings."
"""What her week says on a device whose notifications are not allowed. It claims neither on
nor off, since reminders may be on for another device then."""
HOME_SCREEN: Final = "To get reminders, add Blossom to your Home Screen and open it from there."
DID_NOT_GO_THROUGH: Final = "That did not go through. Try again."
"""What the page's script says when a press of hers got no answer it could read."""
NOT_ENROLLED: Final = "That device could not be enrolled, so nothing was changed."
TEST_REFUSED: Final = "Only the phone that gets reminders can send a test."
"""What a test press is told when it did not come from the enrolled device."""
STOP_REFUSED: Final = (
    "Only the phone that gets reminders can stop them here. A parent can turn them off."
)
"""What a Stop press of the page's script is told when it did not come from the enrolled
device."""
NOT_STOPPED: Final = (
    "Reminders were not stopped. To stop them, open this page on the phone that gets them "
    "and press Stop reminders there, or ask a parent to turn them off."
)
"""What her week says after a Stop sent as a plain form, which names no device."""
NOT_THE_DEVICE: Final = "not_the_device"
"""Why a test or a Stop did nothing: its press did not name the enrolled device."""
NONE_ENROLLED: Final = "none_enrolled"
"""What a Stop came to when no device was enrolled."""
OLDER_ENROLLMENT: Final = "older_enrollment"
"""Why a Stop from the enrolled device did nothing: it named no enrollment version, or one
that is not the current one."""
STOPPED_MARK: Final = "stopped"
"""What a Stop that removed the device came to, and the word her week's address carries
to say reminders are off."""
NOT_STOPPED_MARK: Final = "not-stopped"
"""The word her week's address carries to say reminders were not stopped."""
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
START: Final = "Start check-in"
"""What the link of her week's card reads while a rule lists a row."""
NOT_POSSIBLE: Final = "Check-in not possible"
CHECKED_IN_AT: Final = "Checked in at {time}."
"""What her week says once she is checked in, beside the link to the list."""
QUESTION: Final = "Does this list look right?"
TAP_A_HOMEWORK: Final = "Tap a homework to update it."
ALL_GOOD: Final = "All good!"
"""The button under a list that no save of today keeps a row on."""
FINISH: Final = "Finish check-in"
"""The button under a list that a save of today keeps a row on. It makes the same press.
Also what the link of her week's card reads when every row is only kept; that link only
opens the list."""
CHECKED_IN_TITLE: Final = "You're checked in"
NOTHING_TODAY: Final = "Nothing on your list today"
LIST_CHANGED: Final = "Your list just changed"
NOT_CHECKED_IN: Final = "You're not checked in yet."
NEW: Final = "New"
"""The mark of a row that the page she pressed did not show."""
CHANGED: Final = "Changed"
"""The mark of a row whose heads or words differ from what the page she pressed showed."""
OTHER_DAY: Final = "That page was for {then}. Today is {today}."
OTHER_DAY_SAVED: Final = "{then}'s check-in saved."
"""Said under ``OTHER_DAY`` only when the day the page was for has its check-in."""
SAVED_LINE: Final = "Saved: {title}"
UNDONE_LINE: Final = "Undone: {title}"
CHANGED_AFTER: Final = "This was changed after you saved it."
UNDO: Final = "Undo"
UNDO_NAMED: Final = "Undo: {title}"
"""The name a screen reader says for an Undo button, with its homework."""
CANNOT_BE_SAVED: Final = "This can't be saved. That homework is not in Blossom."
ALREADY_HAS: Final = "Blossom already has this: {title}"
"""The list's line for answers of hers that equal what Blossom has."""
UPDATE: Final = "Update homework"
HELP: Final = "Done means you have finished your part. It does not turn work in."
CARD_SAVED: Final = "Saved: {status}"
"""What a card says Blossom has, on a line of its own."""
YOU_SAVED: Final = "You saved {status} at {time}."
YOU_SAVED_ON: Final = "You saved {status} on {day} at {time}."
"""What a card says of its homework's newest save, made today or on an earlier day."""
NOTHING_YET: Final = "You haven't changed anything yet."
CARD_REFUSALS: Final = {
    UNTOUCHED: NOTHING_YET,
    TWO_FINISHED: "Pick one: finished or not finished.",
    TWO_TURN_INS: "Pick one turn-in answer.",
}
"""What a card says when a Save is refused for it."""
BACK_TO_NOT_YET: Final = "Back to Not yet. Your turn-in answer stays."
OFF_THE_LIST: Final = "This comes off your turn-in list."
CHANGED_HERE: Final = "This changed while you were here."
BLOSSOM_HAS: Final = "Blossom now has: {status}"
YOUR_ANSWER: Final = "Your answer: {status}"
WORDS_CHANGED: Final = "Its title, class or due day changed."
STARTED_ON: Final = "You started this on {day}. Press Save to keep it."
LEAVE: Final = "Leave without saving?"
STOP_THAT_SAVE: Final = "Stop that save"
STOPPED_SAID: Final = "Stopped. Nothing changed. Your answers are still here."
STILL_CHECKING: Final = "Still checking"
NOT_SURE_SAVED: Final = "Not sure that saved"
"""What a press is told when the store failed under it, and what the page's script says
when a press got no answer it can trust."""
CHECK_AGAIN: Final = "Check again"
CANNOT_READ_CARD: Final = "Blossom can't read this one. A parent can help."
"""What a card, a save's line and the list say of one homework that is on record while her
updates or her hand-in record cannot be read."""
CANNOT_READ_ONE: Final = f"{CANNOT_READ_CARD} It is not part of this check-in."
"""What the list says of each unreadable homework it names apart."""
CANNOT_READ_LIST: Final = "Blossom can't read your list right now. A parent can help."


class HersToCheckIn(HersAlone):
    """The check-in's pages, its status, her press and her reminders: hers alone."""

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
class Look:
    """One reading of the record for one page: the record, the homework the day's saves
    keep on the list, today's check-in, its record if she has one, and what came of the
    save a page was asked about."""

    today: date
    everything: Everything
    kept: frozenset[str]
    check_in: CheckIn
    record: CheckInRecord | None
    line: Mapping[str, object] | None = None
    """The line of the save the page was asked about, or ``None`` when it was asked about
    none, or about a key that names no save of homework on record."""

    def row(self, assignment_id: str) -> Row | None:
        """The row of one assignment, on the list or off it, or ``None`` when it cannot be
        read or is not on record."""
        return row_of(self.everything, assignment_id, self.today, self.kept)

    def unreadable(self, assignment_id: str) -> Named | None:
        """How the record names one assignment that is on record and cannot be read, or
        ``None`` for one that can be read or is not on record."""
        return unreadable_named(self.everything, assignment_id, self.today)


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
    reason: str | None = None
    """The push service's reason for a refusal, when it gave one: its status code first."""


@dataclass(frozen=True)
class Ready:
    """A message made and its send kept, ready to hand to the transport."""

    request: PushRequest
    send_id: int
    device_id: str
    today: date
    made_for: Subscription
    """The enrollment the message was made for, asked about again as the send begins."""
    scheduled: Scheduled | None = None
    """The schedule's attempt the send was kept for; ``None`` for a press."""


@dataclass(frozen=True)
class Handed:
    """What the last step before the transport came to."""

    answer: PushAnswer | None
    """What the transport answered, ``unknown`` when it raised; ``None`` when the
    transport was not called."""
    at: datetime | None = None
    """The instant read immediately before the transport was called for a scheduled
    reminder; ``None`` for a press."""
    why: Step | None = None
    """Why the transport was not called, when the last reading says so."""
    error: Exception | None = None
    """What kept the call from being reached, when it was anything else."""
    closed: bool = False
    """Whether the application was shutting down, so the store is not to be asked again."""


@dataclass(frozen=True)
class Drawn:
    """What one page is drawn from: its kind, what it shows, and what its form carries."""

    kind: str
    shows: Mapping[str, object] = field(default_factory=dict)
    hidden: tuple[tuple[str, str], ...] = ()
    """The hidden fields of the page's own form, written by ``page_fields``."""
    status_code: int = status.HTTP_200_OK


@dataclass(frozen=True)
class Draft:
    """One card's unsaved answers, as its form carries them."""

    drawn: bool = False
    over_work: str | None = None
    """The saved work status the card was drawn over, or ``None`` for work with no update."""
    over_hand_in: str | None = None
    """The saved turn-in state the card was drawn over, which its quick row came chosen as."""
    finished: bool = False
    not_finished: bool = False
    quick: str | None = None
    more: str | None = None
    hers: Answers = field(default_factory=Answers)
    """The marks the form carried: each part that was hers when the card was drawn, as the
    card drew it. Untrusted, and read only by ``answers_read``."""

    def inputs(self) -> CardInputs:
        """The draft as the rules read a card."""
        return CardInputs(
            drawn=self.drawn,
            finished=self.finished,
            not_finished=self.not_finished,
            quick=self.quick,
            more=self.more,
        )


@dataclass(frozen=True)
class Card:
    """What one homework's card carries in its form: the save key, the homework, the day
    it was drawn, the heads and the words it was drawn over, her answers, and the press."""

    key: str
    assignment_id: str
    day: date
    work_head: str | None
    hand_in_head: str | None
    seen: str
    """The digest of the row's words the card was drawn with."""
    draft: Draft
    go: str = ""
    """The press the form was sent with, or nothing."""
    saved: str = ""
    """The key of the save whose Undo the card offered, or nothing."""
    title: str = ""
    course: str = ""
    due: str = ""
    """The title, the class and the due words the card was drawn with, each cut to its
    bound. For display alone, by a page that can make no reading of the record."""

    @property
    def named(self) -> Named:
        """How the card's own form names its homework: the words it was drawn with."""
        return Named(title=self.title, course=self.course, due=self.due, near=NEAR_OF.get(self.due))


def kept(state: ApplicationState) -> CheckInStore:
    """The check-in store, which is open wherever the check-in is served."""
    store = state.check_in
    if store is None:
        msg = "the check-in store is opened only where the check-in is served"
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
    """Today's check-in from one reading of the record, with the homework the day's saves
    keep on the list, the device, the day's marks and the day's check-in. Nothing is
    written. The record's own lock is held across the readings, so they are about one
    record."""
    store = kept(state)
    saves = saves_of(state)
    with state.project_state.exclusively():
        everything = read_record(state)
        kept_today = saves.kept_on(today)
        record = saves.record(today)
        device = store.device()
        day = store.day(today)
    return Evaluation(
        check_in=todays_check_in(everything, today, kept_today),
        device=device,
        day=day,
        record=record,
    )


def status_words(work: str | None, hand_in: str | None) -> str:
    """Both statuses in one line, as the line of a save says them."""
    first = NO_UPDATE if work is None else WORK_WORDS[work]
    return first if hand_in is None else f"{first}, {HAND_IN_WORDS[hand_in]}"


def you_saved(saved: SavedRow, today: date, zone: ZoneInfo) -> str:
    """What a save stored and when, from what is kept with its row: the two statuses that
    stood right after it, the time, and the day when it was made on an earlier one."""
    then = saved.saved_at.astimezone(zone)
    return (YOU_SAVED if then.date() == today else YOU_SAVED_ON).format(
        status=status_words(saved.work_after, saved.hand_in_after),
        day=WEEKDAYS[then.weekday()],
        time=spoken_time(then),
    )


def saved_line(
    saves: CheckInSaves,
    everything: Everything,
    today: date,
    kept_today: frozenset[str],
    key: str,
    zone: ZoneInfo,
) -> Mapping[str, object] | None:
    """What came of one save, read at this moment, as the list's line says it. A save
    that stands, with every report it wrote still the head of its chain, names the
    homework, says what Blossom has and offers Undo. One that was taken back says so and
    what Blossom has. One that was changed since says that, and offers nothing. One that
    was not taken back and whose homework is on record but cannot be read says what the
    save stored and when, from what is kept with it, then that Blossom cannot read the
    homework, and offers nothing. ``None`` for a key that names no save, or a save of
    homework that is not on record."""
    receipt = saves.receipt(key, today)
    if receipt is None:
        return None
    name = receipt.row.assignment_id
    title = next(
        (item.title for item in everything.assignments if item.assignment_id == name), None
    )
    if title is None:
        return None
    row = row_of(everything, name, today, kept_today)
    has = None if row is None else status_words(row.work, row.hand_in)
    if receipt.row.undone_at is not None:
        return {"title": UNDONE_LINE.format(title=title), "statuses": has}
    if row is None:
        return {
            "title": SAVED_LINE.format(title=title),
            "statuses": you_saved(receipt.row, today, zone),
            "note": CANNOT_READ_CARD,
        }
    if has is not None and saves.undo_parts(key, name, today):
        return {
            "title": SAVED_LINE.format(title=title),
            "statuses": has,
            "undo": {"key": key, "assignment": name, "named": UNDO_NAMED.format(title=title)},
        }
    return {"title": SAVED_LINE.format(title=title), "note": CHANGED_AFTER}


def look_at(state: ApplicationState, today: date, saved: str | None = None) -> Look:
    """One reading of the record and of the check-in's own tables, in one read block.
    ``saved`` is the key of a save the page was asked about, which is read in the same
    block."""
    saves = saves_of(state)
    with state.project_state.reading():
        everything = read_everything(state.project_state, state.project_state)
        kept_today = saves.kept_on(today)
        return Look(
            today=today,
            everything=everything,
            kept=kept_today,
            check_in=todays_check_in(everything, today, kept_today),
            record=saves.record(today),
            line=None
            if saved is None
            else saved_line(saves, everything, today, kept_today, saved, state.clock.zone),
        )


def time_of(state: ApplicationState, moment: datetime) -> str:
    """A kept moment as a clock time in the household's zone."""
    return spoken_time(moment.astimezone(state.clock.zone))


def page_from(look: Look) -> Page:
    """What a list drawn from this reading carries: the day and every row it shows."""
    return Page(
        day=look.today, rows=tuple(shown_row(row, look.today) for row in look.check_in.rows)
    )


def page_fields(page: Page) -> tuple[tuple[str, str], ...]:
    """Everything a list's form carries, as hidden fields: the one writer of them."""
    rows = [[row.assignment_id, row.work_head, row.hand_in_head, row.seen] for row in page.rows]
    return (("day", page.day.isoformat()), ("rows", json.dumps(rows, separators=(",", ":"))))


def rows_read(text: str) -> tuple[ShownRow, ...] | None:
    """The rows a form carried, or ``None`` when they are not a bounded list of an id, two
    heads or none, and a digest, each id once."""
    try:
        read = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(read, list) or len(read) > ROWS_CARRIED:
        return None
    rows: list[ShownRow] = []
    named: set[str] = set()
    for row in read:
        if not isinstance(row, list) or len(row) != 4:
            return None
        name, work_head, hand_in_head, seen = row
        if not (isinstance(name, str) and isinstance(seen, str)) or name in named:
            return None
        named.add(name)
        heads = (work_head, hand_in_head)
        if not all(head is None or isinstance(head, str) for head in heads):
            return None
        if max(len(name), len(seen), *(len(head or "") for head in heads)) > ID_LENGTH:
            return None
        rows.append(ShownRow(name, work_head, hand_in_head, seen))
    return tuple(rows)


def page_read(fields: Mapping[str, str]) -> Page | None:
    """A list's form as the page it carried, or ``None`` when it is not a form the list
    makes: a field of another name, one that is missing, a day that is no date, or rows
    that cannot be read. Every value is untrusted and bounded here. Read from what
    ``page_fields`` wrote, a page is the same page."""
    if set(fields) != set(LIST_FIELDS):
        return None
    try:
        day = date.fromisoformat(fields["day"])
    except ValueError:
        return None
    rows = rows_read(fields["rows"])
    return None if rows is None else Page(day=day, rows=rows)


async def fields_of(request: Request, *, most: int = len(LIST_FIELDS)) -> dict[str, str] | None:
    """What a form sent, bounded as a whole and in every field, each field once and text,
    or ``None``. ``most`` is how many fields the form may hold: a list's own two unless
    the caller reads a larger form. A body the parser cannot read is the application's own
    refusal of a form."""
    form = await form_of(
        WithinBytes(request, BODY_BYTES), most_fields=most, most_field_bytes=ROWS_BYTES
    )
    fields: dict[str, str] = {}
    for name, value in form.multi_items():
        if name in fields or not isinstance(value, str):
            return None
        fields[name] = value
    return fields


def card_read(fields: Mapping[str, str]) -> Card | None:
    """A card's form as what it carried, or ``None`` when it is not a form a card makes: a
    field of another name, no mark that the card was drawn, a key that has no key's shape,
    a homework, a head or a digest that is empty or too long, a day that is no date, a
    press of another name, an answer, a saved status or a mark that is none of its closed
    values, or a title, a class or due words past their bound. Every value is untrusted
    and bounded here. The title, class and due words are kept for display alone. A key of
    an offered Undo that has no key's shape is read as none. Read from what
    ``card_fields`` wrote, a card is the same card: nothing of a draft is added, dropped
    or changed."""
    if not set(fields) <= CARD_FIELDS or fields.get("d") != "1":
        return None
    key, name, seen = fields.get("key", ""), fields.get("assignment", ""), fields.get("seen", "")
    heads = (fields.get("work_head"), fields.get("hand_in_head"))
    if not well_formed(key) or not 0 < len(name) <= ID_LENGTH or not 0 < len(seen) <= ID_LENGTH:
        return None
    if any(head is not None and not 0 < len(head) <= ID_LENGTH for head in heads):
        return None
    if fields.get("go", "save") not in GO:
        return None
    if any(fields.get(mark, "1") != "1" for mark in CARD_MARKS):
        return None
    if any(fields[name] not in states for name, states in CARD_STATES.items() if name in fields):
        return None
    if any(len(fields.get(name, "")) > WORDS_LENGTH for name in CARD_WORDS):
        return None
    try:
        day = date.fromisoformat(fields.get("day", ""))
    except ValueError:
        return None
    saved = fields.get("saved", "")
    return Card(
        key=key,
        assignment_id=name,
        day=day,
        work_head=heads[0],
        hand_in_head=heads[1],
        seen=seen,
        draft=Draft(
            drawn=True,
            over_work=fields.get("w"),
            over_hand_in=fields.get("h"),
            finished="f" in fields,
            not_finished="n" in fields,
            quick=fields.get("q"),
            more=fields.get("m"),
            hers=Answers(work=fields.get("a"), hand_in=fields.get("t")),
        ),
        go=fields.get("go", ""),
        saved=saved if well_formed(saved) else "",
        title=fields.get("title", ""),
        course=fields.get("course", ""),
        due=fields.get("due", ""),
    )


def card_fields(card: Card, *, inputs: bool = True) -> tuple[tuple[str, str], ...]:
    """Everything a card's form carries but its press, as hidden fields: the one writer of
    a card. With ``inputs`` off the answers a card draws as its own controls are left out,
    since the card's page draws those under the same names."""
    draft = card.draft
    fields: list[tuple[str, str | None]] = [
        ("key", card.key),
        ("assignment", card.assignment_id),
        ("day", card.day.isoformat()),
        ("work_head", card.work_head),
        ("hand_in_head", card.hand_in_head),
        ("seen", card.seen),
        ("saved", card.saved or None),
        ("title", card.title[:WORDS_LENGTH] or None),
        ("course", card.course[:WORDS_LENGTH] or None),
        ("due", card.due[:WORDS_LENGTH] or None),
        ("d", "1"),
        ("w", draft.over_work),
        ("h", draft.over_hand_in),
        ("a", draft.hers.work),
        ("t", draft.hers.hand_in),
    ]
    if inputs:
        fields += [
            ("f", "1" if draft.finished else None),
            ("n", "1" if draft.not_finished else None),
            ("q", draft.quick),
            ("m", draft.more),
        ]
    return tuple((name, value) for name, value in fields if value is not None)


def undo_read(fields: Mapping[str, str]) -> tuple[str, str] | None:
    """The save and the homework the Undo of the list's line names, or ``None`` when the
    form is not that one: another field, a key that has no key's shape, or a homework that
    is empty or too long."""
    if set(fields) != set(UNDO_FIELDS):
        return None
    key, name = fields["key"], fields["assignment"]
    return (key, name) if well_formed(key) and 0 < len(name) <= ID_LENGTH else None


def fields_kept(fields: Mapping[str, str] | None) -> tuple[tuple[str, str], ...] | None:
    """What a sign-in page keeps of a form of these pages, written again by the one writer
    of its kind: a list's page, the Undo of the list's line, or a card with her answers and
    without its press. ``None`` for a form these pages do not make."""
    if fields is None:
        return None
    page = page_read(fields)
    if page is not None:
        return page_fields(page)
    pair = undo_read(fields)
    if pair is not None:
        return tuple(zip(UNDO_FIELDS, pair, strict=True))
    card = card_read(fields)
    return None if card is None else card_fields(card)


def sign_in_page_keeping(
    request: Request,
    fields: tuple[tuple[str, str], ...],
    *,
    status_code: int,
    problem: str | None = None,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    """The sign-in page with what a form of these pages carried as hidden fields, written
    by the one writer of its kind and escaped by the page. Nothing of them is kept here,
    logged, or put in an address or a cookie."""
    return templates.TemplateResponse(
        request,
        SIGN_IN_TEMPLATE,
        {
            "next": None,
            "problem": problem,
            "sign_in": True,
            "marks": get_application_state(request).settings.page_marks,
            "kept": list(fields),
            "keeps": SIGN_IN_ACTION,
        },
        status_code=status_code,
        headers=headers,
    )


async def sign_in_keeping(request: Request) -> Response | None:
    """The gate's answer to a browser's press of a check-in page's own form that met no
    sign-in: 401 with the sign-in page that keeps the form's fields, a card's answers
    among them and its press left out. ``None`` for any other press, and for a form these
    pages do not make or the parser cannot read, which the gate answers as it answers
    every form. The gate has already refused a press from another origin, and no route
    has run, so nothing was written."""
    if request.method != "POST" or request.url.path not in PRESSES_KEPT:
        return None
    try:
        fields = await fields_of(request, most=len(CARD_FIELDS))
    except (FormUnreadable, HTTPException):
        return None
    keeps = fields_kept(fields)
    if keeps is None:
        return None
    return sign_in_page_keeping(request, keeps, status_code=status.HTTP_401_UNAUTHORIZED)


def chips(*statuses: str | None) -> list[dict[str, str]]:
    """Status chips, each with its words and its look."""
    return [
        {"words": words, "look": CHIPS.get(words, "done")}
        for words in statuses
        if words is not None
    ]


def row_shown(look: Look, row: Row, mark: str | None) -> dict[str, object]:
    """One row of the list as a page draws it: where its card is, its class, its title, its
    due line, its status chips and its mark. A date that is near and not in doubt is said
    as its word alone, which the page draws after "Due" in her week's tint."""
    said = row_words(row, look.today)
    return {
        "href": f"{CARD}/{segment(row.assignment_id)}",
        "title": said.title,
        "course": said.course,
        "due": said.due,
        "near": None if said.near is None else NEAR_WORDS[said.near],
        "mark": mark,
        "chips": chips(said.work, said.hand_in),
    }


def rows_shown(look: Look, difference: Difference | None) -> list[dict[str, object]]:
    """Today's rows in their order, each marked when the page she pressed did not show it
    or showed it otherwise."""
    marks: dict[str, str] = {}
    if difference is not None:
        marks = {**dict.fromkeys(difference.changed, CHANGED), **dict.fromkeys(difference.new, NEW)}
    return [row_shown(look, row, marks.get(row.assignment_id)) for row in look.check_in.rows]


def heading_of(
    state: ApplicationState, look: Look, pressed: Page | None
) -> Mapping[str, object] | None:
    """What stands over today's list. For a pressed page of another day: the day it was
    for and today's, that the other day's check-in saved only when that day has one and is
    on or after ``kept_from(today)``, and today's check-in when she has one. Otherwise,
    in this order: that she is checked in, with the time; that a check-in is not
    possible; nothing on a day that is no school day, ``None``; that nothing is on her
    list; that the list changed, for a pressed page of today; the question."""
    record = look.record
    checked_in = None if record is None else time_of(state, record.checked_in_at)
    if pressed is not None and pressed.day != look.today:
        then = WEEKDAYS[pressed.day.weekday()]
        says = []
        kept_then = pressed.day >= kept_from(look.today)
        if kept_then and saves_of(state).record(pressed.day) is not None:
            says.append(OTHER_DAY_SAVED.format(then=then))
        if checked_in is not None:
            says.append(CHECKED_IN_AT.format(time=checked_in))
        elif not_possible(look.check_in):
            says.append(CANNOT_READ_LIST)
        title = OTHER_DAY.format(then=then, today=WEEKDAYS[look.today.weekday()])
        return {"title": title, "sentence": True, "says": says, "back": True}
    if checked_in is not None:
        return {"title": CHECKED_IN_TITLE, "flower": True, "time": checked_in}
    if not_possible(look.check_in):
        return {"title": NOT_POSSIBLE, "says": [CANNOT_READ_LIST], "back": True, "bare": True}
    if not look.check_in.school_day:
        return None
    if not look.check_in.rows:
        return {"title": NOTHING_TODAY}
    if pressed is not None:
        return {"title": LIST_CHANGED, "says": [NOT_CHECKED_IN], "back": True}
    return {"title": QUESTION, "says": [TAP_A_HOMEWORK], "back": True}


def list_drawn(
    state: ApplicationState,
    look: Look,
    *,
    pressed: Page | None = None,
    gone: bool = False,
    status_code: int = status.HTTP_200_OK,
) -> Drawn:
    """Today's list as it stands at this reading, under its heading, with the line of a
    save the page was asked about and the button that checks her in while a check-in is
    pending. ``pressed`` is the page of a press that was not accepted: its rows that are
    new or changed are marked, and a page of another day is told so. ``gone`` says that a
    homework that was to be saved is not in Blossom. The button reads "Finish check-in"
    while a save of today keeps a row on the list and "All good!" otherwise, and carries
    the list exactly as this page draws it."""
    check_in = look.check_in
    today = pressed is not None and pressed.day == look.today
    difference = compare(pressed, check_in) if pressed is not None and today else None
    is_pending = pending(check_in, checked_in=look.record is not None)
    return Drawn(
        "list",
        {
            "over": heading_of(state, look, pressed),
            "line": look.line,
            "gone": CANNOT_BE_SAVED if gone else None,
            "rows": rows_shown(look, difference),
            "unreadable": [item.title for item in check_in.unreadable],
            "cannot_read_one": CANNOT_READ_ONE,
            "finish": (FINISH if check_in.any_kept else ALL_GOOD) if is_pending else None,
            "filled": check_in.any_kept,
            "undo": UNDO,
        },
        hidden=page_fields(page_from(look)) if is_pending else (),
        status_code=status_code,
    )


def first_draft(work: str | None, hand_in: str | None) -> Draft:
    """A card as it is first drawn over these two statuses: the square as saved, and the
    saved turn-in answer chosen where the card shows it, so that an answer left as it is
    says nothing."""
    shown = answers_drawn(work, hand_in, Answers())
    return Draft(
        drawn=True,
        over_work=work,
        over_hand_in=hand_in,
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


def answers_of(card: Card) -> Answers | Refused:
    """Her two answers as a card's own fields state them, read over the saved statuses the
    card was drawn over and never over the record. So one form states the same answers
    before and after its save, after a sign-in and whatever the record does."""
    draft = card.draft
    return answers_read(draft.over_work, draft.over_hand_in, draft.inputs(), draft.hers)


def answered(card: Card) -> bool:
    """Whether a card holds an answer of hers, or contradicts itself, which is one too."""
    read = answers_of(card)
    return isinstance(read, Refused) or read.any


def digest_of(card: Card) -> str:
    """The digest of a card's answers, worked out here from its fields and never taken
    from the form: the homework, her answer about the work and her turn-in answer, with
    no next step, which a card never holds. A card that contradicts itself states no
    answers, and has the digest of none, which no save is ever kept with."""
    read = answers_of(card)
    if isinstance(read, Refused):
        return answers_digest(card.assignment_id, None, None, None)
    return answers_digest(card.assignment_id, read.work, read.hand_in, None)


def card_for(row: Row, today: date, draft: Draft, key: str) -> Card:
    """A card to draw over a row as it stands: the day, both heads, the words and their
    digest are the row's at this reading, under the key given."""
    words = row_words(row, today)
    return Card(
        key=key,
        assignment_id=row.assignment_id,
        day=today,
        work_head=row.work_head,
        hand_in_head=row.hand_in_head,
        seen=words.seen,
        draft=draft,
        title=words.title[:WORDS_LENGTH],
        course=words.course[:WORDS_LENGTH],
        due=words.due[:WORDS_LENGTH],
    )


def receipt_shown(state: ApplicationState, today: date, row: Row) -> dict[str, object] | None:
    """What a card says of its homework's newest save that was not taken back, among the
    saves that are kept: what it saved and when, and its Undo while everything it wrote
    still stands, or that it was changed after. ``None`` when there is no such save."""
    saves = saves_of(state)
    saved = saves.newest_of(row.assignment_id, today)
    if saved is None:
        return None
    said = you_saved(saved, today, state.clock.zone)
    if saves.undo_parts(saved.save_key, row.assignment_id, today):
        named = UNDO_NAMED.format(title=row.assignment.title)
        return {"said": said, "undo": {"key": saved.save_key, "named": named}}
    return {"said": said, "changed": CHANGED_AFTER}


def card_drawn(
    state: ApplicationState,
    look: Look,
    row: Row,
    card: Card,
    *,
    said: str | None = None,
    started: str | None = None,
    box: Mapping[str, object] | None = None,
    problem: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> Drawn:
    """One homework's card over its row: its class, title and due line as the list draws
    them, read at this reading and carried by its form in place of the ones it came with,
    and the newest save of the homework with its Undo. ``said`` stands over the card,
    ``started`` says a card of another day, ``box`` what changed under it and ``problem``
    what a refused Save found."""
    words = row_words(row, look.today)
    named = Named(title=words.title, course=words.course, due=words.due, near=words.near)
    carried = replace(
        card,
        title=words.title[:WORDS_LENGTH],
        course=words.course[:WORDS_LENGTH],
        due=words.due[:WORDS_LENGTH],
    )
    return card_page(
        carried,
        named,
        receipt_shown(state, look.today, row),
        said=said,
        started=started,
        box=box,
        problem=problem,
        status_code=status_code,
    )


def card_page(
    card: Card,
    named: Named,
    receipt: Mapping[str, object] | None,
    *,
    said: str | None = None,
    started: str | None = None,
    box: Mapping[str, object] | None = None,
    problem: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> Drawn:
    """One homework's card: its class, title and due line as the list draws them, what
    Blossom had when the card was drawn, her draft as its inputs, what is said of the
    newest save of the homework, with its Undo when one is offered, and one Save. The
    statuses shown as saved are the ones the card carries as drawn over, so a card drawn
    again as its form came shows what that form was answered over; work with no update
    says so in the list's own words. ``said`` stands over the card, ``started`` says a
    card of another day, ``box`` what changed under it and ``problem`` what a refused Save
    found. Back is a press of the card's own form, so the answers on the page go with it.
    More is folded unless an answer of hers is drawn inside it or a problem is shown."""
    draft = card.draft
    work, hand_in = draft.over_work, draft.over_hand_in
    spoken = card_says(work, hand_in, draft.inputs())
    notes: list[str] = []
    if isinstance(spoken, Intent):
        if spoken.work == NOT_YET and work == DONE and not draft.not_finished:
            notes.append(BACK_TO_NOT_YET)
        if hand_in == NEEDS_HAND_IN and spoken.hand_in is not None:
            notes.append(OFF_THE_LIST)
    words = named
    undo = None if receipt is None else receipt.get("undo")
    carried = replace(card, saved=undo["key"] if isinstance(undo, dict) else "")
    return Drawn(
        "card",
        {
            "title": UPDATE,
            "help": HELP,
            "said": said,
            "started": started,
            "box": box,
            "receipt": receipt,
            "quick": QUICK_WORDS,
            "more": MORE_WORDS,
            "undo": UNDO,
            "lines": lines_carried(card),
            "live": {
                "back-to-not-yet": BACK_TO_NOT_YET,
                "off-the-list": OFF_THE_LIST,
                "not-yet": WORK_WORDS[NOT_YET],
                "to-turn-in": NEEDS_HAND_IN,
            },
            "card": {
                "title": words.title,
                "course": words.course,
                "due": words.due,
                "near": None if words.near is None else NEAR_WORDS[words.near],
                "saved": CARD_SAVED.format(status=status_words(work, hand_in)),
                "saved_done": work == DONE,
                "saved_hand_in": hand_in,
                "may_say_not_finished": work != NOT_YET,
                "draft": draft,
                "more_open": (
                    draft.more is not None
                    and (draft.more != hand_in or draft.hers.hand_in == draft.more)
                )
                or draft.not_finished
                or problem is not None,
                "problem": problem,
                "notes": notes,
            },
        },
        hidden=card_fields(carried, inputs=False),
        status_code=status_code,
    )


def gone() -> RedirectResponse:
    """The answer for a homework that is not in Blossom: the list, which says so."""
    return to(address(HOME, gone="1"))


def cannot_read(state: ApplicationState, look: Look, named: Named, card: Card) -> Drawn:
    """The card of a homework that is on record while her updates or her hand-in record
    cannot be read, exactly as its form carried it: the same key, day, heads, words'
    digest and answers, under the sentence that says Blossom cannot read it. Its title,
    class and due line are the record's. The homework's newest save that was not taken
    back is said from what is kept with it, then the same sentence, with no Undo. Nothing
    is compared and nothing is said of a save. The answer is a 409."""
    saved = saves_of(state).newest_of(card.assignment_id, look.today)
    receipt = (
        None
        if saved is None
        else {"said": you_saved(saved, look.today, state.clock.zone), "changed": CANNOT_READ_CARD}
    )
    carried = replace(
        card,
        title=named.title[:WORDS_LENGTH],
        course=named.course[:WORDS_LENGTH],
        due=named.due[:WORDS_LENGTH],
    )
    conflict = status.HTTP_409_CONFLICT
    return card_page(carried, named, receipt, said=CANNOT_READ_CARD, status_code=conflict)


def with_no_row(request: Request, state: ApplicationState, look: Look, card: Card) -> Response:
    """The answer to a card whose homework has no row at this reading. One that is on
    record and cannot be read gets its card back as the form carried it, with her answers,
    and is never called gone. One that is not on record is answered by the list."""
    named = look.unreadable(card.assignment_id)
    if named is None:
        return gone()
    return draw(request, state, cannot_read(state, look, named, card))


def from_the_form(request: Request, state: ApplicationState, card: Card) -> Response:
    """A card drawn from its form alone, for a press that writes nothing when no reading
    of the record can be made: the title, class and due words the form carried, her
    answers, the same key, no Undo, and nothing compared. The answer is a 500."""
    failed = status.HTTP_500_INTERNAL_SERVER_ERROR
    return draw(request, state, card_page(card, card.named, None, status_code=failed))


def as_carried(
    request: Request,
    state: ApplicationState,
    card: Card,
    *,
    problem: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> Response:
    """A card drawn again exactly as its form carried it: the same key, day, heads, words'
    digest and answers, compared with nothing. Its class, title and due line and the
    newest save are read afresh, so an Undo is offered only while that save stands at this
    reading. A Save of it is compared then, with everything the form was drawn over. A
    homework that has left the record is answered by the list, and one that cannot be
    read by its card under the sentence that says so. A card with a problem is answered
    422; any other with ``status_code``."""
    look = look_at(state, state.clock.today())
    row = look.row(card.assignment_id)
    if row is None:
        return with_no_row(request, state, look, card)
    code = status_code if problem is None else status.HTTP_422_UNPROCESSABLE_CONTENT
    return draw(
        request, state, card_drawn(state, look, row, card, problem=problem, status_code=code)
    )


def again(
    request: Request,
    state: ApplicationState,
    card: Card,
    *,
    stopped: bool = False,
    undone: bool = False,
    pressed_save: bool = False,
) -> Response:
    """A card drawn again over what Blossom has, with her answers kept and a new key: the
    answer to a Save that stored nothing because its key was settled, its day was another
    or its homework moved, to a look-up or a stop of such a key, and to an Undo.

    Her answers are read from the form as it came and drawn over the row as it stands, so
    the form carries the heads and words of this reading and her next Save is compared
    with them. A homework that has left the record is answered by the list, and one that
    cannot be read by its card as the form carried it, under the sentence that says so.
    When a head moved since the card was drawn and her answers equal what Blossom has, the
    list says that Blossom already has them: its address carries the homework, the card's
    key and a digest of both with the two statuses that stand, and no words. When a head
    moved and an answer of hers differs, the box says what Blossom has and what she
    answered, and offers to use Blossom's. When only the words moved, the box says so and
    offers nothing. ``undone`` says her own Undo moved the heads: nothing is compared, and
    the card says the save was taken back. A card of another day says the day it was
    started on. ``stopped`` says its key was stopped, which the card repeats only while
    the homework is exactly as the card showed it. ``pressed_save`` says a Save was
    pressed, so a card with nothing answered says that."""
    today = state.clock.today()
    look = look_at(state, today)
    row = look.row(card.assignment_id)
    if row is None:
        return with_no_row(request, state, look, card)
    read = answers_of(card)
    heads_moved = (row.work_head, row.hand_in_head) != (card.work_head, card.hand_in_head)
    # Read as of the card's own day, so a due line that reads otherwise only because the
    # day turned over is no change.
    words_moved = row_words(row, card.day).seen != card.seen
    box: dict[str, object] | None = None
    if heads_moved and not undone and (isinstance(read, Refused) or read.any):
        lines = [BLOSSOM_HAS.format(status=status_words(row.work, row.hand_in))]
        if isinstance(read, Answers):
            if not still_to_save(row.work, row.hand_in, read).any:
                signed = has_digest(request, card.key, row)
                if signed is None:
                    return to(HOME)
                return to(address(HOME, has=card.assignment_id, key=card.key, d=signed))
            hers = status_words(read.work or row.work, read.hand_in or row.hand_in)
            lines.append(YOUR_ANSWER.format(status=hers))
        box = {"title": CHANGED_HERE, "lines": lines, "use": True}
    elif words_moved and not heads_moved:
        box = {"title": CHANGED_HERE, "lines": [WORDS_CHANGED], "use": False}
    other_day = card.day != today
    unmoved = not (heads_moved or words_moved)
    fresh = card_for(row, today, over_the_record(card.draft, row), new_key())
    nothing = pressed_save and box is None and not answered(card)
    conflict = box is not None or other_day or stopped
    return draw(
        request,
        state,
        card_drawn(
            state,
            look,
            row,
            fresh,
            said=UNDONE_LINE.format(title=row.assignment.title)
            if undone
            else (STOPPED_SAID if stopped and unmoved else None),
            started=STARTED_ON.format(day=WEEKDAYS[card.day.weekday()]) if other_day else None,
            box=box,
            problem=NOTHING_YET if nothing else None,
            status_code=status.HTTP_409_CONFLICT if conflict else status.HTTP_200_OK,
        ),
    )


def has_digest(request: Request, key: str, row: Row) -> str | None:
    """The digest an address carries for answers of hers that Blossom already has: the
    card's key, the homework and the two statuses that stand, which her answers equal,
    signed with the key drawn for this line alone. It holds none of them. The list works
    it out again from the key it is asked with and what the record has then, and says the
    line only while the two are equal. ``None`` when there is no such key."""
    signing: bytes | None = getattr(request.app.state, "check_in_has_key", None)
    if signing is None:
        return None
    return already_has_digest(signing, row.assignment_id, row.work, row.hand_in, key)


def unsure(request: Request, state: ApplicationState, card: Card) -> Response:
    """The answer to a card's press whose outcome is not known, because the store failed
    under it or the reading after it did: only that it is not sure the press saved, with
    the homework's title and her answer line, "Check again", which sends the whole card
    to be looked up, and the way to her week. The title is the one the form carried and
    her answers are said over the statuses the card was drawn over, so the page needs no
    reading. A form that carried no title is named from the record when it can be read."""
    draft = card.draft
    title, work, hand_in = card.title, draft.over_work, draft.over_hand_in
    if not title:
        try:
            row = look_at(state, state.clock.today()).row(card.assignment_id)
        except STORE_FAILED:
            row = None
        if row is not None:
            title, work, hand_in = row.assignment.title, row.work, row.hand_in
    about: dict[str, str] | None = None
    line = answer_line(card, work, hand_in)
    if title:
        about = {"title": title}
        if line is not None:
            about["statuses"] = line
    shows = {
        "title": NOT_SURE_SAVED,
        "check_again": CHECK_AGAIN,
        "about": about,
        "lines": lines_carried(card),
    }
    return draw(
        request,
        state,
        Drawn(
            "unsure",
            shows,
            hidden=card_fields(card),
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        ),
    )


def answer_line(card: Card, work: str | None, hand_in: str | None) -> str | None:
    """Her answer line for a card's press whose outcome is not known: both statuses as
    her answers would leave them over ``work`` and ``hand_in``, in the words of a save's
    line. ``None`` for a card that contradicts itself, which states no answers."""
    read = answers_of(card)
    if isinstance(read, Refused):
        return None
    return status_words(read.work or work, read.hand_in or hand_in)


def lines_carried(card: Card) -> str:
    """The table of answer lines a page that carries a card hands its script, as JSON: for
    every state of the card's four answer controls, the line ``answer_line`` gives a form
    with those controls over the statuses the card was drawn over, which is the line the
    page of ``unsure`` says for it. A state the card refuses has no entry.

    The key of a state is the values of ``f``, ``n``, ``q`` and ``m`` as the form sends
    them, in that order, with a bar between them: ``1`` for the square and for "Not
    finished yet",
    the state's name for each turn-in answer, and nothing for a control the form does not
    send. So a ticked square with Yes under it is ``1||turned_in|``. The marks of her
    answers change no line: a part that is hers only by its mark has the saved value. The
    table holds the status words and nothing else, and the script only looks a line up."""
    draft = card.draft
    turn_ins = (None, *HAND_IN_STATES)
    table: dict[str, str] = {}
    for finished, not_finished, quick, more in [
        (finished, not_finished, quick, more)
        for finished in (False, True)
        for not_finished in (False, True)
        for quick in turn_ins
        for more in turn_ins
    ]:
        stated = replace(
            draft, finished=finished, not_finished=not_finished, quick=quick, more=more
        )
        line = answer_line(replace(card, draft=stated), draft.over_work, draft.over_hand_in)
        if line is not None:
            sent = ("1" if finished else "", "1" if not_finished else "", quick or "", more or "")
            table["|".join(sent)] = line
    return json.dumps(table, separators=(",", ":"))


def states_carried() -> dict[str, str]:
    """Everything the page's script says and asks while a press's outcome is not known:
    the one sentence, both buttons' words, the four addresses whose presses the script
    sends itself, and the list's and her week's addresses. Written once here and carried
    by every page that holds a Save, a look-up, a stop or the button under the list, so
    the script holds none of them. Every other sentence it shows is on a page these
    routes drew."""
    return {
        "home": HOME,
        "week": WEEK_PAGE,
        "save": SAVE_ACTION,
        "finish": FINISH_ACTION,
        "outcome": OUTCOME_ACTION,
        "stop": STOP_SAVE_ACTION,
        "unknown": NOT_SURE_SAVED,
        "check-again": CHECK_AGAIN,
        "back-to-week": "Back to my week",
    }


def draw(request: Request, state: ApplicationState, drawn: Drawn) -> HTMLResponse:
    """One page of the check-in, with what its form carries as the page's hidden fields.
    A page that carries a card for the script hands it the table of ``lines_carried``
    beside the words of ``states_carried``; any other page hands no table."""
    return templates.TemplateResponse(
        request,
        TEMPLATE,
        {
            "lines": None,
            **drawn.shows,
            "kind": drawn.kind,
            "hidden": drawn.hidden,
            "page": "student",
            "marks": state.settings.page_marks,
            "style": STYLE,
            "script": SCRIPT,
            "status": STATUS,
            "states": states_carried(),
            "actions": {
                "finish": FINISH_ACTION,
                "undo": UNDO_ACTION,
                "save": SAVE_ACTION,
                "page": PAGE_ACTION,
                "outcome": OUTCOME_ACTION,
                "stop": STOP_SAVE_ACTION,
            },
            "week": WEEK_PAGE,
            "home": HOME,
        },
        status_code=drawn.status_code,
    )


def week_card(state: ApplicationState, found: Evaluation) -> dict[str, object]:
    """What the check-in's place on her week holds at one evaluation: the card while a
    check-in is pending, that a check-in is not possible, or the time and the way to the
    list once she is checked in. The card's one link opens the list and records nothing.
    It reads "Finish check-in" when every row is on the list only because a save of today
    keeps it there, and "Start check-in" otherwise."""
    record = found.record
    reads = FINISH if found.check_in.only_kept else START
    return {
        "card": {"title": CARD_TITLE, "start": HOME, "reads": reads}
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
    card while a check-in is pending, the time and the way to the list once she is
    checked in, that a check-in is not possible when no row can be read, and the reminders
    part. Stop reminders is always drawn hidden, for the page's script to show; the remind
    button is drawn hidden while a device is enrolled, and only then is the Stop form for a
    page without scripts drawn. The part is drawn open only when the address says what a
    press of Stop came to. It carries the sentences the
    script says of the reminders; the others it says come in the server's answers. A kept
    signing key that cannot be read back raises ``StoredValueUnreadable``, carrying none
    of its text."""
    asked = request.query_params.get("check_in")
    found = evaluate(state, today)
    key = state.push_key
    try:
        signing = None if key is None else key_from_text(key)
    except ValueError:
        msg = "the kept signing key cannot be read back"
        raise StoredValueUnreadable(msg) from None
    return {
        **week_card(state, found),
        "status": STATUS,
        "script": SCRIPT,
        "style": STYLE,
        "reminders": {
            "anchor": REMINDERS_ANCHOR,
            "enrolled": found.device is not None,
            "said": OFF if asked == STOPPED_MARK else HOME_SCREEN,
            "not_stopped": NOT_STOPPED if asked == NOT_STOPPED_MARK else None,
            "open": asked in {STOPPED_MARK, NOT_STOPPED_MARK},
            "row": ROW_SAYS,
            "about": ROW_ABOUT,
            "unconfirmed": ON_FOR_A_PHONE,
            "on": ON,
            "other": OTHER_DEVICE,
            "off": OFF,
            "could_not_tell": COULD_NOT_TELL,
            "denied": DENIED,
            "home_screen": HOME_SCREEN,
            "failed": DID_NOT_GO_THROUGH,
            "not_enrolled": NOT_ENROLLED,
            "public_key": "" if signing is None else public_key_text(signing),
            "remind": f"{HOME}/remind",
            "stop": f"{HOME}/stop",
            "stopped": address(WEEK_PAGE, check_in=STOPPED_MARK),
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
        "enrollment": kept(state).enrollment() if this_device else None,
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
    the enrollment version when it is this one and null otherwise, whether a check-in is
    pending, whether she is checked in, the check-in's place on her week as that page draws
    it, and the badge. The badge is 1 only by the rule and only for the enrolled device: a
    refresh never raises it, and any other device, or one that names no subscription, is
    answered 0."""
    asking = asking_of(request)
    async with state.decision_lock:
        answer = await worker_to_the_end(lambda: status_now(state, asking))
    return JSONResponse(answer)


def unreadable() -> HTTPException:
    """The answer to a form these pages do not make: a plain error and no page of the
    check-in's, so that nothing is said of a press. The page's script shows it as a press
    it is not sure of, and a browser as its own error."""
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)


def to(place: str) -> RedirectResponse:
    """The answer to a press that is settled: on to another address."""
    return RedirectResponse(place, status_code=status.HTTP_303_SEE_OTHER)


@hers.get("", response_class=HTMLResponse, include_in_schema=False)
async def check_in_home(request: Request, state: State) -> Response:
    """The check-in's own address: today's list under its question and the button that
    checks her in, or under "You're checked in" once she is. A school day with no row says
    that nothing is on her list, a day whose work cannot be read says a check-in is not
    possible, and a weekend shows only the way back to her week. ``saved`` names a save
    whose line is read afresh and drawn over the list; anything that has no key's shape is
    ignored. ``gone=1`` says that a homework that was to be saved is not in Blossom.
    ``has`` names a homework that a Save found Blossom already had her answers for, with
    the card's ``key`` and the digest ``d`` that Save worked out. The list says so only
    when the three are well formed, the homework can be read, and the same digest worked
    out from the key and what the record has at this reading is equal; otherwise it says
    nothing of it. ``unread`` names a homework whose card was asked for while it cannot be
    read: while that is so at this reading, the list names it with the sentence that says
    so, and a name of any other homework is ignored."""
    asked = request.query_params
    saved = asked.get("saved", "")
    has, key, digest = asked.get("has", ""), asked.get("key", ""), asked.get("d", "")
    unread = asked.get("unread", "")
    is_gone = asked.get("gone") == "1"
    checked = well_formed(key) and HAS_DIGEST.fullmatch(digest) is not None

    def drawn() -> Response:
        look = look_at(state, state.clock.today(), saved if well_formed(saved) else None)
        free = look.line is None
        row = look.row(has) if 0 < len(has) <= ID_LENGTH and checked and free else None
        named = look.unreadable(unread) if 0 < len(unread) <= ID_LENGTH and free else None
        made = has_digest(request, key, row) if row is not None else None
        if row is not None and made is not None and compare_digest(made, digest):
            line = {
                "title": ALREADY_HAS.format(title=row.assignment.title),
                "statuses": status_words(row.work, row.hand_in),
            }
            look = replace(look, line=line)
        elif named is not None:
            look = replace(look, line={"title": named.title, "note": CANNOT_READ_CARD})
        return draw(request, state, list_drawn(state, look, gone=is_gone))

    return await asyncio.to_thread(drawn)


def dropped(request: Request, state: ApplicationState) -> HTMLResponse:
    """The answer the trial page's switch puts in place of one: a bare 503 with its
    sentence and the way back to her week. The write it follows was made."""
    return draw(
        request,
        state,
        Drawn("dropped", {"title": DROPPED}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE),
    )


def not_sure(request: Request, state: ApplicationState) -> HTMLResponse:
    """The answer to a press the store failed under: only that it is not sure the press
    saved, and the way to the list, which shows what is true."""
    return draw(
        request,
        state,
        Drawn(
            "unsure",
            {"title": NOT_SURE_SAVED, "check_again": CHECK_AGAIN},
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        ),
    )


def finish_now(request: Request, state: ApplicationState, page: Page) -> Response:
    """The press under the list, under the decision lock: one check-in over exactly the
    list the page showed, and no homework report.

    The store decides, in one transaction. A check-in that was made, one that stood
    already and a day with no check-in to make are all answered by the way to the list,
    which says what is true. A page of another day, or a list that differs in any row,
    wrote nothing and is answered with today's list read afresh: under what day the page
    was for, or with its new and changed rows marked. A page that is not whole is refused
    as a form these pages do not make. A store that fails is answered only that the press
    may not have saved."""
    today = state.clock.today()
    records = state.project_state
    try:
        outcome = saves_of(state).finish(
            page,
            read=lambda: read_everything(records, records),
            now=state.real_clock.now(),
            today=today,
        )
    except (CouldNotSave, sqlite3.Error, StoreBusy, WriterBusy):
        return not_sure(request, state)
    if isinstance(outcome, Malformed):
        raise unreadable()
    if isinstance(outcome, CheckedIn) and kept(state).take_drop():
        return dropped(request, state)
    if not isinstance(outcome, ListChanged):
        return to(HOME)
    look = look_at(state, today)
    conflict = status.HTTP_409_CONFLICT
    return draw(request, state, list_drawn(state, look, pressed=page, status_code=conflict))


@hers.post("/finish", response_class=HTMLResponse, include_in_schema=False)
async def finish(request: Request, state: State) -> Response:
    """Her "All good!" or "Finish check-in", which are one press: one check-in record and
    no homework report, accepted only over the exact list the page showed. The answer is
    a 303 to the list; when the trial page's switch is set, the write is made and this one
    answer is a 503 page that says so."""
    fields = await fields_of(request)
    page = None if fields is None else page_read(fields)
    if page is None:
        raise unreadable()
    async with state.decision_lock:
        return await worker_to_the_end(lambda: finish_now(request, state, page))


STORE_FAILED: Final = (CouldNotSave, sqlite3.Error, StoreBusy, WriterBusy)
"""Every error a store raises under a press, each with everything rolled back."""


async def card_of(request: Request) -> Card:
    """The card a form carried, or the plain refusal of a form these pages do not make."""
    fields = await fields_of(request, most=len(CARD_FIELDS))
    card = None if fields is None else card_read(fields)
    if card is None:
        raise unreadable()
    return card


def saved_line_of(key: str) -> RedirectResponse:
    """The answer to a save that is stored: the list, asked about that save."""
    return to(address(HOME, saved=key))


@hers.get("/homework/{assignment_id}", response_class=HTMLResponse, include_in_schema=False)
async def homework_card(request: Request, state: State, assignment_id: str) -> Response:
    """The card of one homework, on the list or off it, on any day: what Blossom has, with
    a new save key. A homework that is not on record is answered by the list, which says
    so. One that is on record and cannot be read is answered by the list too, asked to
    name it with the sentence that says so, and is never called gone. Opening writes
    nothing."""

    def drawn() -> Response:
        today = state.clock.today()
        look = look_at(state, today)
        named_at_all = len(assignment_id) <= ID_LENGTH
        row = look.row(assignment_id) if named_at_all else None
        if row is None:
            if named_at_all and look.unreadable(assignment_id) is not None:
                return to(address(HOME, unread=assignment_id))
            return gone()
        card = card_for(row, today, first_draft(row.work, row.hand_in), new_key())
        return draw(request, state, card_drawn(state, look, row, card))

    return await asyncio.to_thread(drawn)


def save_now(request: Request, state: ApplicationState, card: Card) -> Response:
    """A card's Save, under the decision lock, in this order.

    A card of a day before the cutoff, seven days before today, is drawn again before its
    key is read, and nothing is written. The key: saved with these same answers, the list
    with that save's line; saved with other answers, or stopped, or kept for a day before
    the cutoff, nothing is written and the card is drawn again with her
    answers and a new key. The day: a card drawn on another day is drawn again and nothing
    is written. Then the store, in one transaction: a homework that is gone is answered by
    the list, which says so; a head or the words that moved draw the card again over what
    Blossom has, or send her to the list when Blossom already has her answers; a card that
    says nothing or contradicts itself is drawn again as it came, with the refusal; a
    homework that cannot be read gets its card back as it came, under the sentence that
    says so, and nothing is said of a save. A stored save goes to the list with its line.
    A store that fails, a reading that fails after the store answered, words on record
    that the record will not write again, and a report the record answered as anything
    but saved, are answered only that the press may not have saved, with the card's whole
    form carried."""
    today = state.clock.today()
    saves = saves_of(state)
    records = state.project_state
    digest = digest_of(card)
    try:
        if card.day < kept_from(today):
            return again(request, state, card)
        found = saves.outcome(card.key, digest, today)
        if isinstance(found, SavedAlready):
            return saved_line_of(card.key)
        if not isinstance(found, NotKnown):
            return again(request, state, card, stopped=isinstance(found, KeyStopped))
        if card.day != today:
            return again(request, state, card)
        outcome = saves.save(
            card.key,
            card.assignment_id,
            card.draft.inputs(),
            work_head=card.work_head,
            hand_in_head=card.hand_in_head,
            seen=card.seen,
            digest=digest,
            read=lambda: read_everything(records, records),
            now=state.real_clock.now(),
            today=today,
        )
    except (TextRefused, *STORE_FAILED):
        return unsure(request, state, card)
    if isinstance(outcome, NotSaved):
        return unsure(request, state, card)
    if isinstance(outcome, Malformed):
        raise unreadable()
    if isinstance(outcome, SaveWritten) and kept(state).take_drop():
        return dropped(request, state)
    if isinstance(outcome, SaveWritten | SavedAlready):
        return saved_line_of(card.key)
    if isinstance(outcome, HomeworkGone):
        return gone()
    stopped = isinstance(outcome, KeyStopped)
    try:
        if isinstance(outcome, HomeworkUnreadable):
            return as_carried(request, state, card)
        if isinstance(outcome, CardRefused):
            return as_carried(request, state, card, problem=CARD_REFUSALS[outcome.reason])
        return again(request, state, card, stopped=stopped, pressed_save=True)
    except STORE_FAILED:
        return unsure(request, state, card)


@hers.post("/save", response_class=HTMLResponse, include_in_schema=False)
async def save(request: Request, state: State) -> Response:
    """A card's Save: her one or two reports about one homework, stored once under the
    card's key, and never a check-in. Every answer is a page or the way to one."""
    card = await card_of(request)
    async with state.decision_lock:
        return await worker_to_the_end(lambda: save_now(request, state, card))


def outcome_now(request: Request, state: ApplicationState, card: Card) -> Response:
    """What came of a card's Save, read and never written: saved with these same answers,
    the list with that save's line; saved with other answers, or stopped, the card drawn
    again with her answers and a new key; nothing kept under the key, "Still checking"
    with "Check again" and "Stop that save", each of which sends the whole card. With
    nothing kept under the key, a homework that cannot be read gets its card back as the
    form carried it, under the sentence that says so. A card of a day before the cutoff,
    seven days before today, is drawn again before its key is read. A store or a reading
    that fails is answered only that the press may not have saved, with the whole card
    carried."""
    today = state.clock.today()
    try:
        if card.day < kept_from(today):
            return again(request, state, card)
        found = saves_of(state).outcome(card.key, digest_of(card), today)
        if isinstance(found, SavedAlready):
            return saved_line_of(card.key)
        if not isinstance(found, NotKnown):
            return again(request, state, card, stopped=isinstance(found, KeyStopped))
        look = look_at(state, today)
        named = look.unreadable(card.assignment_id)
        if named is not None:
            return draw(request, state, cannot_read(state, look, named, card))
    except STORE_FAILED:
        return unsure(request, state, card)
    shows = {
        "title": STILL_CHECKING,
        "check_again": CHECK_AGAIN,
        "stop": STOP_THAT_SAVE,
        "lines": lines_carried(card),
    }
    return draw(request, state, Drawn("checking", shows, hidden=card_fields(card)))


@hers.post("/outcome", response_class=HTMLResponse, include_in_schema=False)
async def outcome(request: Request, state: State) -> Response:
    """Her "Check again" for a Save whose answer never came: the card's whole form, looked
    up by its key and the digest of its answers, which is worked out here."""
    card = await card_of(request)
    return await asyncio.to_thread(lambda: outcome_now(request, state, card))


def stop_now(request: Request, state: ApplicationState, card: Card) -> Response:
    """Her "Stop that save", under the decision lock: the key is settled as stopped unless a
    save landed under it first. A save of these same answers that landed is answered by
    the list with its line; one of other answers by the card drawn again. A stopped key is
    answered by the card with her answers, a new key, and that it was stopped. While
    nothing is kept under the key, a homework that cannot be read gets its card back as
    the form carried it, under the sentence that says so, and the key is not settled:
    nothing is written. A card of a day before the cutoff, seven days before today, is
    drawn again before its key is read, and its key is not settled. A store or a reading
    that fails is answered only that the press may not have saved, with the whole card
    carried."""
    saves = saves_of(state)
    today = state.clock.today()
    try:
        if card.day < kept_from(today):
            return again(request, state, card)
        if isinstance(saves.outcome(card.key, digest_of(card), today), NotKnown):
            look = look_at(state, today)
            named = look.unreadable(card.assignment_id)
            if named is not None:
                return draw(request, state, cannot_read(state, look, named, card))
        found = saves.stop(card.key, now=state.real_clock.now(), today=today)
        if isinstance(found, Malformed):
            raise unreadable()
        if isinstance(found, SavedAlready) and found.receipt.digest == digest_of(card):
            return saved_line_of(card.key)
        return again(request, state, card, stopped=isinstance(found, KeyStopped))
    except STORE_FAILED:
        return unsure(request, state, card)


@hers.post("/stop-save", response_class=HTMLResponse, include_in_schema=False)
async def stop_save(request: Request, state: State) -> Response:
    """Her "Stop that save" for a Save whose answer never came."""
    card = await card_of(request)
    async with state.decision_lock:
        return await worker_to_the_end(lambda: stop_now(request, state, card))


def undo_now(
    request: Request, state: ApplicationState, key: str, name: str, card: Card | None
) -> Response:
    """An Undo, under the decision lock: everything one save wrote is taken back, or
    nothing is. From the list's line the answer is the list with that line, which says
    what is true. From a card it is the card drawn again over what Blossom has after it,
    with her unsaved answers and a new key. A store that fails under the list's Undo is
    answered only that the press may not have saved, with the way to the list. Under a
    card's Undo it is answered by the card exactly as its form carried it, with her
    answers and the same key, and with the save read afresh, so the card says whether that
    save still stands and offers its Undo only then; when that reading fails too, or the
    reading after an Undo that the store answered, only that the press may not have
    saved, with the card's whole form carried. An Undo of a save whose homework cannot be
    read is refused by the store and changes nothing: the list's line says what is true,
    and a card comes back as its form carried it, under the sentence that says so."""
    try:
        found = saves_of(state).undo(
            key, name, now=state.real_clock.now(), today=state.clock.today()
        )
    except STORE_FAILED:
        if card is None:
            return not_sure(request, state)
        failed = status.HTTP_500_INTERNAL_SERVER_ERROR
        try:
            return as_carried(request, state, card, status_code=failed)
        except STORE_FAILED:
            return unsure(request, state, card)
    if card is None:
        return saved_line_of(key)
    try:
        if isinstance(found, HomeworkUnreadable):
            return as_carried(request, state, card)
        return again(request, state, card, undone=isinstance(found, TakenBack))
    except STORE_FAILED:
        return unsure(request, state, card)


@hers.post("/undo", response_class=HTMLResponse, include_in_schema=False)
async def undo(request: Request, state: State) -> Response:
    """Her Undo of one save: from the list's line, a form of the save's key and its
    homework; from a card, the card's whole form, which names the save whose Undo it
    offered. Neither ever touches a check-in."""
    fields = await fields_of(request, most=len(CARD_FIELDS))
    pair = None if fields is None else undo_read(fields)
    card = None if fields is None or pair is not None else card_read(fields)
    if pair is not None:
        key, name = pair
    elif card is not None and card.saved:
        key, name = card.saved, card.assignment_id
    else:
        raise unreadable()
    async with state.decision_lock:
        return await worker_to_the_end(lambda: undo_now(request, state, key, name, card))


def page_drawn(request: Request, state: ApplicationState, card: Card) -> Response:
    """A press of a card that only draws, by its ``go``. Back with an answer of hers asks
    whether to leave without saving, and without one goes to the list. "Use Blossom's"
    goes to the list, and her answers are dropped with the form. "Undo my changes" draws
    the card with no answer of hers, and "Clear turn-in answer" with the turn-in answers
    cleared and the square kept. Anything else, "Keep editing" and a form sent back
    plainly among them, draws the card as the form carried it. Nothing is written.

    Over a homework that is on record and cannot be read, Back with an answer asks the
    same question, and every other press that would draw the card or use what Blossom has
    gives the card back as the form carried it, under the sentence that says so. When no
    reading of the record can be made, the card is drawn from its form alone, with her
    answers as the press leaves them."""
    draft = card.draft
    if card.go == "back" and not answered(card):
        return to(HOME)
    if card.go == "mine":
        card = replace(card, draft=first_draft(draft.over_work, draft.over_hand_in))
    elif card.go == "clear":
        cleared = replace(draft.hers, hand_in=None)
        card = replace(card, draft=replace(draft, quick=None, more=None, hers=cleared))
    try:
        if card.go in ("back", "blossoms"):
            look = look_at(state, state.clock.today())
            row = look.row(card.assignment_id)
            named = None if row is not None else look.unreadable(card.assignment_id)
            if card.go == "blossoms":
                if named is None:
                    return to(HOME)
                return draw(request, state, cannot_read(state, look, named, card))
            if row is not None:
                about = row.assignment.title
            elif named is not None:
                about = named.title
            else:
                return gone()
            shows = {"title": LEAVE, "about": about}
            return draw(request, state, Drawn("leave", shows, hidden=card_fields(card)))
        return as_carried(request, state, card)
    except STORE_FAILED:
        return from_the_form(request, state, card)


@hers.post("/page", response_class=HTMLResponse, include_in_schema=False)
async def check_in_page(request: Request, state: State) -> Response:
    """A card's presses that only draw a page: Back, "Keep editing", "Use Blossom's",
    "Undo my changes", "Clear turn-in answer", and a card's form sent back plainly."""
    card = await card_of(request)
    return await asyncio.to_thread(lambda: page_drawn(request, state, card))


async def subscription_of(request: Request) -> tuple[str, str, str, bool] | None:
    """A browser's push subscription from a small JSON body, or ``None``: its endpoint, an
    https address on Apple's push service, and its key and secret as the base64url text of
    a point on the curve and of 16 octets; and whether the press asks to replace another
    device, which only ``"replace": true`` beside the three does. Any other key, and any
    other value of ``replace``, is ``None``."""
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
    if not isinstance(read, dict):
        return None
    replacing = read.keys() == SUBSCRIPTION_FIELDS | {REPLACE}
    if replacing and read[REPLACE] is not True:
        return None
    if not replacing and read.keys() != SUBSCRIPTION_FIELDS:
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
    return endpoint, p256dh, auth, replacing


@hers.post("/remind", include_in_schema=False)
async def remind(request: Request, state: State) -> JSONResponse:
    """Her "Remind me to check in" press, and with ``"replace": true`` her press of "Remind
    me on this device instead": keep this device's push subscription as the one enrolled,
    decided under the decision lock by the row the store reads in the transaction that
    writes. With none enrolled it is enrolled, and when it is the one enrolled already it
    stays, with its minute between tests; either is answered that reminders are on for
    this device, as a replacement is. While another device is enrolled, a press that does
    not say ``"replace": true`` is answered that reminders are on for another device, 409,
    and nothing is written. A subscription that is not whole, or not on Apple's push
    service, or a body with any other key or any other value of ``replace``, is refused,
    422, and nothing is changed. An enrollment the store has no room to count is answered
    the same sentence, 503, with nothing changed, and logged by its kind alone."""
    read = await subscription_of(request)
    if read is None:
        return JSONResponse(
            {"said": NOT_ENROLLED}, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT
        )
    endpoint, p256dh, auth, replacing = read
    try:
        async with state.decision_lock:
            came_to = await worker_to_the_end(
                lambda: kept(state).enroll(
                    endpoint, p256dh, auth, state.real_clock.now(), replace=replacing
                )
            )
    except CounterExhausted:
        logger.warning("a check-in enrollment was refused: CounterExhausted")
        return JSONResponse({"said": NOT_ENROLLED}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    if came_to.result is Enrolled.OTHER:
        return JSONResponse({"said": OTHER_DEVICE}, status_code=status.HTTP_409_CONFLICT)
    return JSONResponse({"said": ON})


def asking_of(request: Request) -> str | None:
    """The device a request names in its header, or ``None`` when it names none or the
    header has not the shape of a device's id."""
    header = request.headers.get(DEVICE_HEADER, "")
    return header if DEVICE_ID.fullmatch(header) else None


def is_enrolled(device: Device, asking: str | None) -> bool:
    """Whether the device a request named is the enrolled one, compared in constant time."""
    return asking is not None and compare_digest(asking, device.device_id)


def version_of(request: Request) -> int | None:
    """The enrollment version a request names in its header, or ``None`` when it names none
    or the header is not a decimal number of at most 18 digits."""
    header = request.headers.get(ENROLLMENT_HEADER, "")
    return int(header) if ENROLLMENT_VERSION.fullmatch(header) else None


def reminders_stopped(state: ApplicationState, asking: str | None, version: int | None) -> str:
    """A Stop press under the decision lock, in one reading: ``NONE_ENROLLED`` when no
    device is enrolled, ``NOT_THE_DEVICE`` when the press did not name the enrolled one,
    ``OLDER_ENROLLMENT`` when it named the enrolled one but no enrollment version or one
    that is not the current one, and nothing is changed by any of them; otherwise the
    device is removed, only if it is still the one named and the version is still the
    current one, and the answer is ``STOPPED_MARK``. A refusal is logged by its kind
    alone, never by the version named."""
    store = kept(state)
    device = store.device()
    if device is None:
        return NONE_ENROLLED
    if asking is None or not is_enrolled(device, asking):
        logger.info("a check-in stop was refused: not from the enrolled device")
        return NOT_THE_DEVICE
    if version is None or not store.stop_at(asking, version):
        logger.info("a check-in stop was refused: not for the current enrollment")
        return OLDER_ENROLLMENT
    return STOPPED_MARK


@hers.post("/stop", include_in_schema=False)
async def stop(request: Request, state: State) -> Response:
    """Her "Stop reminders" press, which only the enrolled device carries out. The page's
    script names its device in a header, and in a second one the enrollment version the
    press was made against, and is answered in JSON: reminders are off when that device
    was the enrolled one at that version, or when none was enrolled; a press from the
    enrolled device that names no version, or one that is not the current one, is
    answered that reminders are on for this device, 409, and changes nothing; any other
    press, 403, changes nothing. A form's press names no device, so it never stops: it is
    sent back to her week, which says reminders were not stopped and how to stop them, or
    that they are off when no device is enrolled."""
    page = wants_a_page(request)
    asking = None if page else asking_of(request)
    version = None if page else version_of(request)
    async with state.decision_lock:
        came_to = await worker_to_the_end(lambda: reminders_stopped(state, asking, version))
    if page:
        mark = STOPPED_MARK if came_to == NONE_ENROLLED else NOT_STOPPED_MARK
        return RedirectResponse(
            address(WEEK_PAGE, fragment=REMINDERS_ANCHOR, check_in=mark),
            status_code=status.HTTP_303_SEE_OTHER,
        )
    if came_to == NOT_THE_DEVICE:
        return JSONResponse({"said": STOP_REFUSED}, status_code=status.HTTP_403_FORBIDDEN)
    if came_to == OLDER_ENROLLMENT:
        return JSONResponse({"said": ON}, status_code=status.HTTP_409_CONFLICT)
    return JSONResponse({"said": OFF})


@hers.post("/test", include_in_schema=False)
async def send_test(request: Request, state: State) -> JSONResponse:
    """One test message, with no badge, at most once a minute, and only from the enrolled
    device, named in a header. No page of hers offers it: it is kept for a diagnosis.
    With no device enrolled it says reminders are off, 409; from any other device, or one
    that names none, 403, before the minute is looked at; within a minute of the last, 429.
    Otherwise the answer says Apple accepted the test, refused it, or that Blossom could
    not tell, or that the test was simulated: never that it arrived."""
    sent = await send_reminder(state, test=True, asking=asking_of(request))
    refusals = {
        TOO_SOON: status.HTTP_429_TOO_MANY_REQUESTS,
        NO_DEVICE: status.HTTP_409_CONFLICT,
        NOT_MADE: status.HTTP_409_CONFLICT,
        NOT_THE_DEVICE: status.HTTP_403_FORBIDDEN,
    }
    return JSONResponse(
        {"said": sent.said}, status_code=refusals.get(sent.decision, status.HTTP_200_OK)
    )


def seconds_left(now: datetime, zone: ZoneInfo) -> int:
    """How long the push service may hold today's reminder: the seconds from ``now`` to
    seven in the evening in the household's zone, and never less than a minute."""
    local = now.astimezone(zone)
    end = datetime.combine(local.date(), REMINDERS_END, tzinfo=zone)
    return max(LEAST_SECONDS, int((end - local).total_seconds()))


def hand_overs_for(state: ApplicationState, day: date, instant: datetime) -> list[HandOver]:
    """The reminders kept that count for the household ``day``, newest first, as the
    schedule reads them. One kept without a day counts when it was kept on ``day`` or on
    the real local date of ``instant``. One kept with the instants its evening opens and
    closes at carries that evening; any other carries none."""
    zone = state.clock.zone
    sends = kept(state).reminders_for(day, instant.astimezone(zone).date(), zone=zone)
    return [hand_over_of(send) for send in reversed(sends)]


def hand_over_of(send: Send) -> HandOver:
    """One kept reminder as the schedule reads it."""
    window = None
    if send.opens_at is not None and send.closes_at is not None:
        window = Window(send.opens_at, send.closes_at, send.expires_at)
    return HandOver(send.sent_at, send.answer, window, send.handed_at)


def prepared(
    state: ApplicationState,
    via: str,
    *,
    test: bool,
    asking: str | None = None,
    scheduled: Scheduled | None = None,
) -> Ready | Sent | Unhanded:
    """The first step of a send, under the decision lock: apply the rule, and when it sends,
    make the message, keep the send with what carries it and its answer unknown, and for a
    reminder mark the day reminded, for a test keep its minute, in one transaction with the
    send. The message opens the address the server was set to. Nothing is kept for a
    message that is not handed over.

    A test is her own device's alone: ``asking`` is the device its press named, compared
    here with the same reading of the enrolled device the message is made from, before the
    minute between tests is looked at and before anything is kept.

    An attempt of the schedule, ``scheduled``, is asked about first, on one fresh reading
    of the clock and the reminders kept for its day read again: unless both still say the
    same attempt in the same evening, nothing is kept and the answer that ended it is
    returned. A read that fails there ends it as a wait that names the error's class.
    Its send is kept with the attempt's day and the three instants of its evening.

    A reminder the store has no room to count raises ``CounterExhausted`` for an attempt
    of the schedule, and for a press is answered that the message could not be made."""
    store = kept(state)
    now = state.real_clock.now()
    if scheduled is None:
        today = state.clock.today()
    else:
        today = scheduled.day
        try:
            rows = hand_overs_for(state, today, now)
        except STORE_FAILED as error:
            return Unhanded(Step.WAIT, type(error).__name__)
        ended = at_the_lock(scheduled, now, day_at(state.clock, now), rows)
        if ended is not None:
            return Unhanded(ended)
    device = store.device()
    if test:
        if device is None:
            return Sent(NO_DEVICE, None, OFF)
        if not is_enrolled(device, asking):
            logger.info("a check-in test was refused: not from the enrolled device")
            return Sent(NOT_THE_DEVICE, None, TEST_REFUSED)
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
    if test:
        ttl = TEST_SECONDS
    elif scheduled is None:
        ttl = seconds_left(now, state.clock.zone)
    else:
        # Set again from the last reading before the transport is called.
        ttl = held_seconds(scheduled.window, now)
    # A contact the settings do not read is not looked at here either, whatever it holds.
    contact = state.settings.check_in_contact if state.settings.check_in_contact_read else None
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
            subject=contact or STAND_IN_CONTACT,
            ttl=ttl,
            tokens=state.push_tokens,
            now=int(now.timestamp()),
        )
    except ValueError:
        return Sent(NOT_MADE, None, CANNOT_BE_MADE)
    made_for = device.subscription(store.enrollment())
    # One transaction: a send is on record only with what holds off a second one.
    if scheduled is not None:
        window = scheduled.window
        send_id = store.begin_send(
            REMINDER,
            via,
            now,
            window.expires_at,
            day=today,
            closes_at=window.closes_at,
            opens_at=window.opens_at,
        )
    else:
        try:
            send_id = store.begin_send(
                TEST if test else REMINDER,
                via,
                now,
                now + timedelta(seconds=ttl),
                day=None if test else today,
            )
        except CounterExhausted:
            return Sent(NOT_MADE, None, CANNOT_BE_MADE)
    return Ready(
        request=request,
        send_id=send_id,
        device_id=device.device_id,
        today=today,
        made_for=made_for,
        scheduled=scheduled,
    )


def answer_kept(
    state: ApplicationState,
    ready: Ready,
    answer: PushAnswer,
    *,
    test: bool,
    handed_at: datetime | None = None,
) -> None:
    """The last step of a send, under the decision lock, in one transaction: keep the
    answer, with ``handed_at``, the instant read immediately before the transport was
    called, for a reminder of the schedule; take back the day's reminder mark when a
    reminder was refused; and remove the device when the push service says its
    subscription is gone, if it is still the one enrolled. A store that fails keeps none
    of them and is raised."""
    kept(state).keep_answer(
        ready.send_id,
        answer.outcome,
        answer.reason,
        handed_at=handed_at,
        unmark=ready.today if not test and answer.outcome == "refused" else None,
        gone=ready.device_id if answer.gone else None,
    )


def handed(state: ApplicationState, transport: PushTransport, ready: Ready) -> Handed:
    """The step of a send that calls the transport, run on a worker thread without the
    decision lock. Whether the enrollment the message was made for is still the current one
    and the call are one step, which no Stop, Turn off, replacement or shutdown comes
    between: where one of them was first, the transport is not called. What holds them off
    is let go as the transport begins, before the network is reached.

    For a scheduled reminder the real clock is read once, inside that step. Unless the
    reading is on the attempt's day, inside its evening and, for a retry, late enough after
    the refusal, the transport is not called and the answer says why. Otherwise the
    request is held for the whole seconds left to the evening's expiry at that reading and
    handed over, once, with nothing between the reading and the call. A press keeps the
    lifetime it was made with.

    A transport that raises is an answer that is not known. Anything else that keeps the
    call from being reached is returned as the error it was, with the transport not
    called."""
    scheduled = ready.scheduled

    def call(begun: Callable[[], None]) -> Handed:
        request, at = ready.request, None
        if scheduled is not None:
            at = state.real_clock.now()
            why = at_the_call(scheduled, at, day_at(state.clock, at))
            if why is not None:
                return Handed(None, why=why)
            request = held_for(request, held_seconds(scheduled.window, at))
        try:
            answer = transport.send(request, begun)
        except Exception as error:
            # Logged by its kind alone: an error's words can hold the address it was sent to.
            logger.warning("a check-in message got no answer: %s", type(error).__name__)
            answer = PushAnswer("unknown", None, gone=False)
        return Handed(answer, at)

    try:
        came = kept(state).begin_send_for(ready.made_for, call)
    except Exception as error:
        return Handed(None, error=error)
    if came is NotBegun.CLOSED:
        return Handed(None, closed=True)
    return Handed(None, why=Step.WAIT) if came is NotBegun.REVOKED else came


def taken_back(state: ApplicationState, ready: Ready, *, test: bool) -> Sent:
    """Take back a kept send the step that calls said it did not begin, under the decision
    lock, and say so to a press: reminders are off when no device is enrolled by now, and
    otherwise the message could not be made. The schedule asks nothing more: a later tick
    decides again."""
    store = kept(state)
    store.withdraw_send(ready.send_id, None if test else ready.today)
    if ready.scheduled is None and store.device() is None:
        return Sent(NO_DEVICE, None, OFF if test else NOT_SENT[NO_DEVICE])
    return Sent(NOT_MADE, None, CANNOT_BE_MADE)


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


ANSWER_FAILED: Final = (*STORE_FAILED, CounterExhausted)
"""What an answer that could not be kept raises: the send then stands as it was kept before
the hand-over."""


@overload
async def send_reminder(
    state: ApplicationState, *, test: bool, asking: str | None = None, scheduled: None = None
) -> Sent: ...


@overload
async def send_reminder(
    state: ApplicationState, *, test: bool, asking: str | None = None, scheduled: Scheduled
) -> Sent | Unhanded: ...


async def send_reminder(
    state: ApplicationState,
    *,
    test: bool,
    asking: str | None = None,
    scheduled: Scheduled | None = None,
) -> Sent | Unhanded:
    """Send today's reminder, or a test message, to the enrolled device, and say what came
    of it. A test is sent only when ``asking``, the device its press named, is the
    enrolled one.

    An attempt of the schedule, ``scheduled``, is carried through the same three steps
    with a reading of the real clock at each: one that does not find the same attempt in
    the same evening under the lock keeps nothing and is returned as ``Unhanded``;
    one whose last reading before the transport says not to call it has its kept send
    taken back, under the lock, and is returned as ``Unhanded`` too, or raises what
    kept the call from being reached. The answer is kept with the instant read
    immediately before the call.

    Any send, a press's too, is begun only while the enrollment it was made for is the
    current one and the application is not shutting down, as ``handed`` says. Where a Stop,
    a Turn off or a replacement was first, the kept send is taken back; where a shutdown
    was, nothing more is asked of the store and the kept send stands with its answer
    unknown. Only the step that would have called takes a kept send back: a call with no
    result does not.

    A reminder is sent only when the rule says so: a device enrolled, a school day, a
    check-in pending with a row that can cause a reminder, and the day not reminded
    already. A test needs a device and a minute since the last. The send is three steps.
    Under the decision lock, the rule is applied and, when it sends, the send is kept with
    its answer unknown and a reminder's day is marked reminded. The lock is let go and the
    message is handed to the transport, once. Under the lock again the answer is kept: a
    refused reminder clears the day's mark, and a subscription that is gone removes the
    device if it is still the same one. A transport that fails, or a request that ends
    before its answer, leaves the answer unknown and the day reminded, so nothing is sent
    twice. Each of the two steps under the lock is one transaction: a store that fails in
    the first keeps nothing, hands nothing over and is raised; one that fails in the last
    leaves the send as the first step kept it, and the answer says only that it is not
    known, never that nothing was sent.
    """
    transport = state.push_transport
    if transport is None:
        msg = "a push transport is made only where the check-in is served"
        raise RuntimeError(msg)
    async with state.decision_lock:
        ready = await worker_to_the_end(
            lambda: prepared(state, transport.via, test=test, asking=asking, scheduled=scheduled)
        )
    if not isinstance(ready, Ready):
        return ready
    came = await asyncio.to_thread(handed, state, transport, ready)
    if came.answer is None:
        undone = Sent(NOT_MADE, None, CANNOT_BE_MADE)
        if not came.closed:
            # The step that would have called says it did not: the kept send is taken back.
            async with state.decision_lock:
                undone = await worker_to_the_end(lambda: taken_back(state, ready, test=test))
        if came.error is not None:
            raise came.error
        return undone if scheduled is None else Unhanded(came.why or Step.WAIT)
    answer, handed_at = came.answer, came.at
    try:
        async with state.decision_lock:
            await worker_to_the_end(
                lambda: answer_kept(state, ready, answer, test=test, handed_at=handed_at)
            )
    except ANSWER_FAILED as error:
        # The message was handed over and its answer could not be kept, so the send stands
        # as it was kept before the hand-over, and that is what is said: the answer is not
        # known. Logged by its kind alone.
        logger.warning("a check-in answer could not be kept: %s", type(error).__name__)
        answer = PushAnswer("unknown", None, gone=False)
    said = said_of(TEST if test else REMINDER, transport.via, answer.outcome, answer.reason)
    return Sent(SEND, answer.outcome, said, answer.reason)


def reminders_of(state: ApplicationState) -> Reminders:
    """The evening schedule over one application's state, as a start makes it.

    A reading is one read of the real clock: its instant, the household day at that
    instant, which is a pinned clock's own day, and the evening of the instant's real
    date in the household's zone. The reminders kept for a reading's day are read from
    the store at each tick of a school day, so what a stopped process handed over or was
    refused, and the evening it kept that with, are known to the one after it. They are
    read by their kind, which the store keeps apart from the test messages, so no number
    of test messages hides a reminder of the day and none counts as one. An attempt is
    ``send_reminder`` for the day's reminder, handed the attempt: its rule and its lock
    are as they are for any other caller.
    """
    # Asked at once, so a state with no check-in store is refused before any tick.
    kept(state)

    def read() -> Reading:
        instant = state.real_clock.now()
        return reading_at(instant, state.clock.zone, day=day_at(state.clock, instant))

    async def rows(reading: Reading) -> list[HandOver]:
        return await asyncio.to_thread(hand_overs_for, state, reading.day, reading.instant)

    async def evaluate(scheduled: Scheduled) -> Evaluated | Unhanded:
        transport = state.push_transport
        sent = await send_reminder(state, test=False, scheduled=scheduled)
        if isinstance(sent, Unhanded):
            return sent
        via = "" if transport is None else transport.via
        return Evaluated(sent.decision, sent.outcome, via, sent.reason)

    settings = state.settings
    return Reminders(
        feature_on=settings.check_in and not settings.check_in_trial,
        launch=settings.check_in_launch,
        days_off=settings.check_in_days_off,
        read=read,
        rows=rows,
        evaluate=evaluate,
    )


async def keep_reminding(state: ApplicationState) -> None:
    """Run the evening schedule over ``state`` until the task is stopped."""
    await reminders_of(state).run()


@router.post(SIGN_IN_ACTION, response_class=HTMLResponse, include_in_schema=False)
async def sign_in_kept(request: Request, state: State) -> Response:
    """The passphrase from a sign-in page that kept a form of these pages. The try is the
    sign-in's own, counted with every other from the device. A wrong one, or a wait,
    shows the page again with the fields. A parent's goes to the parent's home, and the
    fields are dropped. Hers never carries out the press the form was first sent with, a
    Save and an Undo included: a list's form opens the list, read afresh; the Undo of the
    list's line opens the list asked about that save; and a card's form draws the card as
    the form carried it, with her answers, where an Undo is offered only while its save
    stands at this reading, and from the form alone when no reading can be made. Fields
    these pages do not make are dropped, and the sign-in
    answers as it does alone."""
    fields = await fields_of(request, most=len(CARD_FIELDS) + 1)
    passphrase = "" if fields is None else fields.pop("passphrase", "")
    keeps = fields_kept(fields)
    answer = await asyncio.to_thread(take_passphrase, request, state, passphrase, None)
    if fields is None or keeps is None:
        return answer
    if answer.status_code != status.HTTP_303_SEE_OTHER:
        waiting = answer.headers.get("retry-after")
        return sign_in_page_keeping(
            request,
            keeps,
            status_code=answer.status_code,
            problem=WRONG if waiting is None else WAIT,
            headers=None if waiting is None else {"Retry-After": waiting},
        )
    if role_for(passphrase, state.settings) is not Principal.STUDENT:
        return answer
    pair = undo_read(fields)
    card = None if page_read(fields) is not None or pair is not None else card_read(fields)
    back: Response = to(HOME) if pair is None else saved_line_of(pair[0])
    if card is not None:
        request.state.household = Principal.STUDENT
        drawn = card

        def restored() -> Response:
            try:
                return as_carried(request, state, drawn)
            except STORE_FAILED:
                return from_the_form(request, state, drawn)

        back = await asyncio.to_thread(restored)
    for cookie in answer.headers.getlist("set-cookie"):
        back.headers.append("set-cookie", cookie)
    return back


@router.get(SCRIPT, include_in_schema=False)
def script() -> Response:
    """The script her week loads where the check-in is served. It holds no data, so a parent
    may read it too."""
    return Response(SCRIPT_FILE.read_bytes(), media_type="text/javascript")


@router.get(STYLE, include_in_schema=False)
def style() -> Response:
    """The style of the check-in's pages, served only where the check-in is. It holds
    no data, so a parent may read it too."""
    return Response(STYLE_FILE.read_bytes(), media_type="text/css")


router.include_router(hers)
