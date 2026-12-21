# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests of her press of Remind on her week, and of the neutral state, as pinned text of the
check-in's script: whether the press asks to take another device's place is read at the
tap, a tap while one is on its way does nothing, the subscription and the request each get
the script's wait, a request not yet sent when the wait is over is never sent, the turn
moves at the tap and again when the request is answered or outlasts the wait, each of the
server's three answers is drawn as it says, a 422 only with its documented refusal, and any
other outcome draws the neutral state and asks the status one time. A request that outlasts
the wait and later answers that reminders are on here asks the status one more time, only
while no press of Remind, Send a test or Stop has come since. A status answer is drawn only
when both its flags are true or false and it never says this device while none is
enrolled. Also the neutral state's sentence and the refusal's, carried on the page. What
the script does with those lines in a browser is shown by browser journeys, not here."""

import re
from collections.abc import Iterator
from html import unescape
from typing import Final

import pytest
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from tests.support import (
    HERS,
    THEIRS,
    fixture_settings,
    line_start,
    pinned,
    signed_in,
    spaces_folded,
    times_standing,
)

COULD_NOT_TELL: Final = "We couldn't tell if reminders are on."
"""The neutral state's sentence, with the straight apostrophe of the module's others."""
NOT_ENROLLED: Final = "That device could not be enrolled, so nothing was changed."
"""The documented refusal of a press: the one 422 the press says as it is."""
THE_PRESS: Final = """\
    const remind = async () => {
      const replace = shows === "other";
      if (pressing) return;
      pressing = true;
      turn += 1;
      presses += 1;
      const counted = presses;
      reminds += 1;
      try {
        if (!canSubscribe() || typeof Notification === "undefined") return say(words.homeScreen);
        if ((await Notification.requestPermission()) !== "granted") return say(words.denied);
        const text = words.publicKey.replace(/-/g, "+").replace(/_/g, "/");
        const key = Uint8Array.from(atob(text), (letter) => letter.charCodeAt(0));
        if (ending && !(await within(ending))) return say(words.failed);
        const subscribed = await within(
          window.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }),
        );
        if (!subscribed) return say(words.failed);
        const given = subscribed.toJSON();
        let waiting = true;
        const sent = post(words.remind, {
          endpoint: given.endpoint,
          p256dh: given.keys.p256dh,
          auth: given.keys.auth,
          ...(replace ? { replace: true } : {}),
        }, () => waiting);
        const answer = await within(sent);
        waiting = false;
        turn += 1;
        if (answer && answer.code === 200 && answer.said === words.on) {
          say(answer.said);
          owed = false;
          return go(words.week);
        }
        if (answer && answer.code === 409 && answer.said === words.other) return redraw("other");
        if (answer && answer.code === 422 && answer.said === words.notEnrolled) {
          return say(answer.said);
        }
        neutral();
        owed = false;
        refresh();
        if (answer) return;
        sent.then((late) => {
          if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();
        });
      } catch (error) {
        // Only what comes before the request can fail here: nothing was sent.
        say(words.failed);
      } finally {
        pressing = false;
        if (owed) settled();
      }
    };
"""
"""Her press of Remind, as exact text: a request that outlasts the wait is still heard, and
its later answer that reminders are on here asks the status one more time, only while no
press of Remind, Send a test or Stop has come since. The press is counted among her presses
of Remind only when no other is on its way, and it waits, within the wait and in its own
flow, for an unsubscribe in progress on the page before it subscribes: when that outlasts
the wait, it subscribes and sends nothing. A press that went to her week or asked the status
itself owes a superseded stop nothing; any other end of the press asks the status a
superseded stop is owed."""
REMINDS: Final = (
    "let reminds = 0;",
    "reminds += 1;",
    "const remindsAtStop = reminds;",
    "if (reminds !== remindsAtStop) return superseded();",
    "if (reminds !== remindsAtStop) return superseded();",
    "if (reminds !== remindsAtStop) return superseded();",
)
"""Every line that names the count of her presses of Remind, in order: made, raised by her
press, read when a stop starts, and compared when the stop's successful answer comes, just
before it unsubscribes and after the unsubscribe settles."""
LATE: Final = (
    "if (answer) return;",
    "sent.then((late) => {",
    "if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();",
)
"""The lines that follow a request that outlasted the wait, in order: only a request with no
answer in time is followed, by the one request it made, and only its documented success with
no newer press asks the status, once."""
PRESSES: Final = (
    "let presses = 0;",
    "const live = kept.at === presses;",
    "presses += 1;",
    "const counted = presses;",
    "if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();",
    "presses += 1;",
    "const counted = presses;",
    "if (counted !== presses) return;",
    "if (said && own.includes(said.textContent)) kept = { text: said.textContent, at: presses };",
    "presses += 1;",
    "const counted = presses;",
    "if (counted !== presses && !answer.ok) return;",
)
"""Every line that names the count of her presses, in order: made, compared with the count
kept beside a press's sentence when a status answer is drawn, raised by her press of Remind
and read at it, compared when its late answer comes, raised by a test, read at it and
compared when its answer comes, read when a superseded stop keeps a press's sentence, and
raised by a stop, read at it and compared when an answer that is not a success comes."""
COUNTED: Final = (
    "const counted = presses;",
    "if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();",
    "const counted = presses;",
    "if (counted !== presses) return;",
    "const counted = presses;",
    "if (counted !== presses && !answer.ok) return;",
)
"""Every line that names a press's own count, in order: her press of Remind's, read at the
tap and compared at its late answer, a test's, read at the tap and compared at its answer,
and a stop's, read at the tap and compared at an answer that is not a success."""
OWED: Final = (
    "let owed = false;",
    "owed = false;",
    "owed = false;",
    "if (owed) settled();",
    "owed = false;",
    "if (pressing) owed = true;",
)
"""Every line that names whether a superseded stop is owed the status, in order: made
false, cleared by a press that went to her week or asked the status itself, read when her
press of Remind ends, cleared when the status is asked for it, and set by a stop superseded
while her press of Remind is on its way."""
KEPT: Final = (
    'let kept = { text: "", at: -1 };',
    "const live = kept.at === presses;",
    "kept.at = -1;",
    'if (live) say(shows === "off" ? kept.text : words[shows === "mine" ? "on" : "other"]);',
    "if (said && own.includes(said.textContent)) kept = { text: said.textContent, at: presses };",
    'if (got.answer.status === 401 && read.querySelector("form[data-check-in-kept]")) {',
)
"""Every line that names the press's sentence a superseded stop keeps, in order: made empty
and unused, read against the count of her presses by each status answer drawn and used up
there before anything is drawn, said by that answer after it draws, as the press's own over
none enrolled and as that state's own over a confirmed device, and set from a sentence of
the press's own when the status is asked for a superseded stop. The last line shares the
word alone: the form a page keeps for a press that met an ended sign-in."""
SENT: Final = (
    "const sent = post(words.remind, {",
    "const answer = await within(sent);",
    "sent.then((late) => {",
)
"""Every line that names her press of Remind's request, in order: made once, waited for
within the wait, and followed after it."""
THE_REQUEST: Final = """\
    const post = async (address, body, wanted = () => true, against = null) => {
      try {
        const device = await named();
        if (!wanted()) return null;
        if (Number.isInteger(against)) device["X-Check-In-Enrollment"] = String(against);
        const answer = await fetch(address, {
"""
"""How a press's request begins, as exact text: this device's headers first, then the
caller's check, then the enrollment the caller handed in, named only from that, then the
request itself. A request whose caller has stopped waiting by the time the headers are
ready is never sent; one already sent is left as it is."""
WAITING: Final = (
    "let waiting = true;",
    "}, () => waiting);",
    "waiting = false;",
)
"""Every line that names whether her press still waits for its request, in order: set before
the request, read by the request's check, and cleared once the wait is over."""
WANTED: Final = (
    "const post = async (address, body, wanted = () => true, against = null) => {",
    "if (!wanted()) return null;",
)
"""Every line that names the request's check, in order: a test gives none and a stop gives
one that always holds, so theirs always holds."""
THE_NEUTRAL_STATE: Final = """\
    const neutral = () => {
      if (!remindButton || !testButton || !stopForm) return;
      shows = "unknown";
      say(words.couldNotTell);
      testButton.hidden = true;
      stopForm.hidden = true;
      remindButton.hidden = false;
      remindButton.textContent = words.toCheckIn;
    };
"""
"""The neutral state, as exact text: its sentence, the test and the stop hidden, and the
ordinary button shown under its own words, never the offer's. It is drawn whatever the part
showed before, since it sets what the part shows to a state no answer gives."""
ASKED: Final = (
    "const status = await within(statusAt(place.dataset.status));",
    "if (asked !== turn || pressing) return;",
    "if (!status) return neutral();",
    "if (!known(status)) return neutral();",
)
"""The status request's lines, in order: within the wait, nothing drawn unless it is the
last asking and no press is on its way, and the neutral state when it gets no answer or an
answer that does not say what this device's reminders are."""
THE_STATUS_KNOWN: Final = """\
  const known = (status) =>
    typeof status.enrolled === "boolean" &&
    typeof status.this_device === "boolean" &&
    (status.enrolled || !status.this_device);
"""
"""Whether a status answer says what this device's reminders are, as exact text: both flags
true or false, and this device's own never while none is enrolled. Both pages share it."""
KNOWN: Final = (
    "const known = (status) =>",
    "if (!status || !known(status)) return;",
    "if (!known(status)) return neutral();",
)
"""Every line that names the status check, in order: where it is made, where the badge is
read, and where her week's answer is read."""
PRESSING: Final = (
    "let pressing = false;",
    "if (asked !== turn || pressing) return;",
    "if (pressing) return;",
    "pressing = true;",
    "pressing = false;",
    "if (pressing) owed = true;",
)
"""Every line that names whether a press is on its way, in order."""
TURN: Final = (
    "let turn = 0;",
    "turn += 1;",
    "const asked = turn;",
    "if (asked !== turn || pressing) return;",
    "turn += 1;",
    "turn += 1;",
    "turn += 1;",
    "turn += 1;",
    "turn += 1;",
    "turn += 1;",
    "turn += 1;",
)
"""Every line that names the turn, in order: the status request's three, her press of
Remind's and a test's, each at the tap and again at its answer, the superseded stop's, and
a stop's at the tap and again at its answer, so a status asked before a press, or while it
is on its way, is never drawn after its answer. A test's answer that comes after a newer
press moves nothing, and neither does a stop's answer that is not a success."""
NEUTRAL: Final = (
    "const neutral = () => {",
    "if (!status) return neutral();",
    "if (!known(status)) return neutral();",
    "neutral();",
)
"""Every line that names the neutral state, in order."""
SHOWING: Final = (
    'testButton.hidden = state !== "mine";',
    'stopForm.hidden = state !== "mine";',
    'remindButton.hidden = state !== "other" && state !== "off";',
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    "remindButton.hidden = false;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
    "testButton.hidden = true;",
    "stopForm.hidden = true;",
)
"""Every line that shows or hides a control, in order: the test and the stop are shown only
by a status answer that says this device; the neutral state, a refusal and a confirmed stop
only hide them."""
REDRAWN: Final = (
    'if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");',
    'else redraw("off");',
    'if (answer && answer.code === 409 && answer.said === words.other) return redraw("other");',
)
"""Every line that sets the part from an answer: the status answer's two, and the 409 that
says another device is enrolled."""
ASKING: Final = (
    "const refresh = async () => {",
    "refresh();",
    "if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();",
    "refresh();",
    "refresh();",
    'window.addEventListener("pageshow", refresh);',
    'if (document.visibilityState === "visible") refresh();',
)
"""Every line that names the status request, in order: the press's one recovery request,
the one after its late success, the one after a refused test or stop, the one a successful
stop that her press of Remind came after is owed once both have ended, and the two when the
page is shown again."""
CODES: Final = (
    "if (answer && answer.code === 200 && answer.said === words.on) {",
    'if (answer && answer.code === 409 && answer.said === words.other) return redraw("other");',
    "if (answer && answer.code === 422 && answer.said === words.notEnrolled) {",
    "if (late && late.code === 200 && late.said === words.on && counted === presses) refresh();",
)
"""Every line that reads a press's code, in order: her press of Remind's three answers and
its late success."""
REFUSAL_READ: Final = (
    "if (answer && answer.code === 422 && answer.said === words.notEnrolled) {",
    "const own = [words.homeScreen, words.denied, words.failed, words.notEnrolled];",
)
"""Every line that reads the refusal's words, in order: the press's 422, and the sentences
of a press's own that the status a superseded stop is owed keeps."""
STARTS: Final = 'let shows = remindButton && !remindButton.hidden ? "off" : "";'
"""What the part shows as drawn: "off" when the button is drawn shown, which is with no
device enrolled, and nothing known otherwise."""
CODE: Final = "code: answer.status,"
"""The one field a press's result carries for Remind alone."""
BREAKS: Final = {
    "a superseded stop owed the status from the start": (
        "    let owed = false;\n",
        "    let owed = true;\n",
    ),
    "the replacement read after the permission": (
        '      const replace = shows === "other";\n      if (pressing) return;\n',
        "      if (pressing) return;\n",
    ),
    "a tap while one is on its way not ignored": (
        "      if (pressing) return;\n      pressing = true;\n",
        "      pressing = true;\n",
    ),
    "the press not cleared when the request outlasts the wait": (
        "        pressing = false;\n        if (owed) settled();\n",
        "        if (owed) settled();\n",
    ),
    "the turn not moved when the request settles": (
        "        waiting = false;\n        turn += 1;\n        if (answer",
        "        waiting = false;\n        if (answer",
    ),
    "the request without the wait": (
        "        const answer = await within(sent);\n",
        "        const answer = await sent;\n",
    ),
    "the subscription without the wait": (
        "        const subscribed = await within(\n",
        "        const subscribed = await (\n",
    ),
    "a failed subscription that goes on to post": (
        "        if (!subscribed) return say(words.failed);\n",
        "",
    ),
    "an unknown outcome said as failed": (
        "        neutral();\n        owed = false;\n        refresh();\n",
        "        say(words.failed);\n        owed = false;\n        refresh();\n",
    ),
    "the neutral sentence replaced by the old one": (
        "      say(words.couldNotTell);\n",
        "      say(words.unconfirmed);\n",
    ),
    "the recovery request sent twice": (
        "        neutral();\n        owed = false;\n        refresh();\n",
        "        neutral();\n        owed = false;\n        refresh();\n        refresh();\n",
    ),
    "a status answer drawn while a press is on its way": (
        "if (asked !== turn || pressing) return;",
        "if (asked !== turn) return;",
    ),
    "a 409 that does not draw the offer": (
        'answer.said === words.other) return redraw("other");',
        "answer.said === words.other) return say(answer.said);",
    ),
    "a status with no answer that keeps what was shown": (
        "if (!status) return neutral();",
        "if (!status) return;",
    ),
    "a replacement asked on every press": (
        "          ...(replace ? { replace: true } : {}),\n",
        "          replace: true,\n",
    ),
    "the test shown in the neutral state": (
        "      say(words.couldNotTell);\n      testButton.hidden = true;\n",
        "      say(words.couldNotTell);\n      testButton.hidden = false;\n",
    ),
    "the offer shown in the neutral state": (
        "      remindButton.textContent = words.toCheckIn;\n    };\n",
        "      remindButton.textContent = words.instead;\n    };\n",
    ),
    "a 200 that is not the server's ON taken as on": (
        "answer.code === 200 && answer.said === words.on) {",
        "answer.code === 200) {",
    ),
    "asking on a timer": (
        "        neutral();\n        owed = false;\n        refresh();\n",
        "        neutral();\n        owed = false;\n        setInterval(refresh, WAIT);\n",
    ),
    "a confirmation dialog": (
        "      pressing = true;\n",
        "      pressing = true;\n      if (!confirm(words.instead)) return;\n",
    ),
    "a status answer drawn without its flags known": (
        "      if (!known(status)) return neutral();\n",
        "",
    ),
    "the enrolled flag not known to be true or false": (
        '    typeof status.enrolled === "boolean" &&\n',
        "",
    ),
    "this device's flag not known to be true or false": (
        '    typeof status.this_device === "boolean" &&\n',
        "",
    ),
    "this device's own drawn while none is enrolled": (
        '    typeof status.this_device === "boolean" &&\n'
        "    (status.enrolled || !status.this_device);\n",
        '    typeof status.this_device === "boolean";\n',
    ),
    "any 422 said as the refusal": (
        "answer.code === 422 && answer.said === words.notEnrolled) {",
        "answer.code === 422) {",
    ),
    "a request sent after the wait is over": (
        "        if (!wanted()) return null;\n",
        "",
    ),
    "the end of the wait never marked": (
        "        waiting = false;\n        turn += 1;\n",
        "        turn += 1;\n",
    ),
    "the check made before the headers are ready": (
        "        const device = await named();\n        if (!wanted()) return null;\n",
        "        if (!wanted()) return null;\n        const device = await named();\n",
    ),
    "a new element made for the part": (
        "      remindButton.hidden = false;\n",
        '      remindButton.hidden = false;\n      said.append(document.createElement("p"));\n',
    ),
    "a late success never followed": (
        "        if (answer) return;\n"
        "        sent.then((late) => {\n"
        "          if (late && late.code === 200 && late.said === words.on && counted === presses)"
        " refresh();\n"
        "        });\n",
        "",
    ),
    "a late success followed after a newer press": (
        " && late.said === words.on && counted === presses) refresh();",
        " && late.said === words.on) refresh();",
    ),
    "any late answer followed": (
        "if (late && late.code === 200 && late.said === words.on && counted === presses)",
        "if (counted === presses)",
    ),
    "a late success that asks twice": (
        "&& counted === presses) refresh();\n",
        "&& counted === presses) {\n            refresh();\n            refresh();\n          }\n",
    ),
    "a late success that asks on a timer": (
        "&& counted === presses) refresh();\n",
        "&& counted === presses) setTimeout(refresh, WAIT);\n",
    ),
    "a late answer that sends the press again": (
        "        sent.then((late) => {\n",
        "        sent.then((late) => {\n"
        "          if (!late || late.code !== 200) post(words.remind, given, () => true);\n",
    ),
    "a later press of Remind not counted": (
        "      turn += 1;\n      presses += 1;\n      const counted = presses;\n",
        "      turn += 1;\n      const counted = presses;\n",
    ),
    "a later test not counted": (
        "    const test = async () => {\n      presses += 1;\n",
        "    const test = async () => {\n",
    ),
    "a later stop not counted": (
        "      const against = enrollment;\n      presses += 1;\n",
        "      const against = enrollment;\n",
    ),
    "a test that does not raise the turn": (
        "      const counted = presses;\n"
        "      turn += 1;\n"
        "      const answer = await post(words.test);\n",
        "      const counted = presses;\n      const answer = await post(words.test);\n",
    ),
    "a stop that does not raise the turn": (
        "      const remindsAtStop = reminds;\n"
        "      turn += 1;\n"
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n",
        "      const remindsAtStop = reminds;\n"
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n",
    ),
    "a test whose answer does not raise the turn": (
        "      if (counted !== presses) return;\n      turn += 1;\n      say(answer.said);\n",
        "      if (counted !== presses) return;\n      say(answer.said);\n",
    ),
    "a test whose superseded answer is still used": (
        "      const answer = await post(words.test);\n      if (counted !== presses) return;\n",
        "      const answer = await post(words.test);\n",
    ),
    "a stop whose answer does not raise the turn": (
        "      if (reminds !== remindsAtStop) return superseded();\n"
        "      turn += 1;\n"
        "      say(answer.said);\n",
        "      if (reminds !== remindsAtStop) return superseded();\n      say(answer.said);\n",
    ),
    "a stop whose superseded unsuccessful answer is still used": (
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n"
        "      if (counted !== presses && !answer.ok) return;\n",
        "      const answer = await guarded(post(words.stop, null, () => true, against));\n",
    ),
    "a request that never names the enrollment it was made against": (
        '        if (Number.isInteger(against)) device["X-Check-In-Enrollment"]'
        " = String(against);\n",
        "",
    ),
    "a request that names the enrollment as the page holds it, not as the press read it": (
        '        if (Number.isInteger(against)) device["X-Check-In-Enrollment"]'
        " = String(against);\n",
        '        if (Number.isInteger(enrollment)) device["X-Check-In-Enrollment"]'
        " = String(enrollment);\n",
    ),
    "a stop that drops a superseded successful answer": (
        "if (counted !== presses && !answer.ok) return;",
        "if (counted !== presses) return;",
    ),
    "a tap while one is on its way counted among her presses of Remind": (
        "      if (pressing) return;\n"
        "      pressing = true;\n"
        "      turn += 1;\n"
        "      presses += 1;\n"
        "      const counted = presses;\n"
        "      reminds += 1;\n",
        "      reminds += 1;\n"
        "      if (pressing) return;\n"
        "      pressing = true;\n"
        "      turn += 1;\n"
        "      presses += 1;\n"
        "      const counted = presses;\n",
    ),
    "a press that subscribes without waiting for an unsubscribe in progress": (
        "        if (ending && !(await within(ending))) return say(words.failed);\n",
        "",
    ),
    "the subscription chained onto the unsubscribe in progress": (
        "        if (ending && !(await within(ending))) return say(words.failed);\n"
        "        const subscribed = await within(\n"
        "          window.pushManager.subscribe("
        "{ userVisibleOnly: true, applicationServerKey: key }),\n"
        "        );\n",
        "        const subscribed = await within(\n"
        "          Promise.resolve(ending).then(() =>\n"
        "            window.pushManager.subscribe("
        "{ userVisibleOnly: true, applicationServerKey: key }),\n"
        "          ),\n"
        "        );\n",
    ),
    "a subscription tried again after the wait for an unsubscribe runs out": (
        "        if (ending && !(await within(ending))) return say(words.failed);\n",
        "        if (ending && !(await within(ending))) {\n"
        "          ending.then(() =>\n"
        "            window.pushManager.subscribe("
        "{ userVisibleOnly: true, applicationServerKey: key }),\n"
        "          );\n"
        "          return say(words.failed);\n"
        "        }\n",
    ),
    "a press that subscribes once the wait for an unsubscribe runs out": (
        "        if (ending && !(await within(ending))) return say(words.failed);\n",
        "        if (ending) await within(ending);\n",
    ),
    "a press that ends without asking the status it is owed": (
        "        pressing = false;\n        if (owed) settled();\n",
        "        pressing = false;\n",
    ),
    "a press that asked the status itself asking it again": (
        "        neutral();\n        owed = false;\n",
        "        neutral();\n",
    ),
    "a press that went to her week asking the status again": (
        "          owed = false;\n          return go(words.week);\n",
        "          return go(words.week);\n",
    ),
    "a press's own sentence not kept": (
        '      if (live) say(shows === "off" ? kept.text'
        ' : words[shows === "mine" ? "on" : "other"]);\n',
        "",
    ),
    "a press's own sentence said after her next press": (
        "      const live = kept.at === presses;\n",
        "      const live = kept.at !== -1;\n",
    ),
    "a confirmed device's sentence not said when its state was already shown": (
        '      if (live) say(shows === "off" ? kept.text'
        ' : words[shows === "mine" ? "on" : "other"]);\n',
        '      if (live) say(shows === "off" ? kept.text : said.textContent);\n',
    ),
    "a press's own sentence said over the neutral state": (
        "      if (!known(status)) return neutral();\n",
        "      if (!known(status)) return live ? say(kept.text) : neutral();\n",
    ),
    "a press's own sentence said over a confirmed enrollment": (
        '      if (live) say(shows === "off" ? kept.text'
        ' : words[shows === "mine" ? "on" : "other"]);\n',
        '      if (live) say(shows !== "unknown" ? kept.text'
        ' : words[shows === "mine" ? "on" : "other"]);\n',
    ),
    "the press's sentence outliving the first answer drawn": (
        "      kept.at = -1;\n",
        "",
    ),
}
"""Changes to the script's text that each undo one part of the behavior, as the text before
and the text after. Each is refused by the pins below."""


def folded(script: str) -> str:
    """A script with the spaces of its code folded outside its strings: the comment the
    file opens with as written, then what follows it through ``spaces_folded``. A script
    already folded comes back as it is."""
    head, code = script.split("\n(() => {\n", 1)
    return f"{head}\n(() => {{\n{spaces_folded(code)}"


def lines_of(script: str) -> list[str]:
    """A script's lines of code with their spaces folded outside strings: what follows
    the comment the file opens with, less every line that is a comment alone."""
    code = folded(script).split("\n(() => {\n", 1)[1]
    return [line for line in code.splitlines() if not line.startswith("//")]


def naming(lines: list[str], name: str) -> list[str]:
    """The lines that name ``name`` as a whole word."""
    return [line for line in lines if name in line and re.search(rf"\b{name}\b", line)]


def press_problems(script: str) -> list[str]:
    """What is wrong with a script's text against the pinned text of her press and the
    neutral state. Empty when each pinned block stands exactly once and each name is used
    in the pinned lines alone. A block and the script are compared with the spaces of
    their code folded outside strings, and a block is counted only where it starts a line."""
    whole = folded(script)
    problems = [
        f"{name} stands {times_standing(whole, pinned(text))} times"
        for name, text in (
            ("the press", THE_PRESS),
            ("the neutral state", THE_NEUTRAL_STATE),
            ("the status check", THE_STATUS_KNOWN),
            ("the request", THE_REQUEST),
        )
        if times_standing(whole, pinned(text)) != 1
    ]
    lines = lines_of(script)
    for line in (*ASKED, STARTS, CODE, *LATE):
        if lines.count(line) != 1:
            problems.append(f"{line!r} stands {lines.count(line)} times")
    listed = {
        "pressing": PRESSING,
        "turn": TURN,
        "neutral": NEUTRAL,
        "known": KNOWN,
        "refresh": ASKING,
        "waiting": WAITING,
        "wanted": WANTED,
        "presses": PRESSES,
        "reminds": REMINDS,
        "owed": OWED,
        "kept": KEPT,
        "counted": COUNTED,
        "sent": SENT,
    }
    for name, expected in listed.items():
        found = naming(lines, name)
        if found != list(expected):
            problems.append(f"{name} is named in {found!r}")
    showing = [line for line in lines if ".hidden = " in line]
    if showing != list(SHOWING):
        problems.append(f"a control is shown or hidden in {showing!r}")
    redrawn = [line for line in lines if "redraw(" in line and "const redraw" not in line]
    if redrawn != list(REDRAWN):
        problems.append(f"the part is set in {redrawn!r}")
    if [line for line in lines if ".code" in line] != list(CODES):
        problems.append("a press's code is read outside her press of Remind")
    if lines.count('const replace = shows === "other";') != 1 or script.count("replace: true") != 1:
        problems.append("the replacement is asked outside the one guarded place")
    code = "\n".join(lines)
    for text in ("words.unconfirmed", "setInterval", "confirm("):
        if text in code:
            problems.append(f"the script holds {text}")
    if code.count("createElement(") != 2:
        problems.append("the script makes an element of its own for the part")
    if code.count("words.couldNotTell") != 1:
        problems.append("the neutral sentence is said outside the neutral state")
    if [line for line in lines if "words.notEnrolled" in line] != list(REFUSAL_READ):
        problems.append("the refusal's words are read outside the press's 422 and the kept ones")
    return problems


@pytest.fixture
def week() -> Iterator[str]:
    """Her week as a running trial copy draws it with no device enrolled."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": "2026-08-19",
            "BLOSSOM_CHECK_IN_ADDRESS": "https://blossom.example.test:8001",
        }
    )
    origin = "https://testserver"
    with TestClient(
        create_app(settings), base_url=origin, follow_redirects=False, headers={"Origin": origin}
    ) as client:
        signed_in(client, HERS)
        drawn = client.get("/student/due-this-week", headers={"Accept": "text/html"})
        assert drawn.status_code == 200
        yield drawn.text


def test_the_neutral_sentence_is_its_exact_text_and_the_page_carries_it(week: str) -> None:
    assert routes.COULD_NOT_TELL == COULD_NOT_TELL
    opening = week.split('<div id="reminders"', 1)[1].split(">", 1)[0]
    carried = re.findall(r'data-could-not-tell="([^"]*)"', opening)
    assert [unescape(value) for value in carried] == [COULD_NOT_TELL]
    assert COULD_NOT_TELL not in unescape(week.replace(carried[0], "", 1))


def test_the_refusal_sentence_is_its_exact_text_and_the_page_carries_it(week: str) -> None:
    assert routes.NOT_ENROLLED == NOT_ENROLLED
    opening = week.split('<div id="reminders"', 1)[1].split(">", 1)[0]
    carried = re.findall(r'data-not-enrolled="([^"]*)"', opening)
    assert [unescape(value) for value in carried] == [NOT_ENROLLED]
    assert NOT_ENROLLED not in unescape(week.replace(carried[0], "", 1))


def test_the_script_holds_the_pinned_press_and_neutral_state() -> None:
    """Closed world, as exact text: the replacement is read before the first await and
    asked in one guarded place, a tap while a press is on its way does nothing and the
    press is cleared on every path, the permission is the first awaited call, the
    subscription and the request each run within the wait, the press stops waiting as soon
    as the wait settles, so a request not yet sent is never sent, the turn moves at the tap
    and again when the request settles, a 422 is said only with its documented refusal, and
    the neutral state with one status request follows any outcome but the server's three
    answers. After that, a request that outlasted the wait is followed, and only its later
    documented success with no newer press asks the status, once. A status answer is drawn
    only after the check of its flags."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert press_problems(script) == []
    press = THE_PRESS
    first_await = press.index("await ")
    assert press.index('const replace = shows === "other";') < first_await
    assert press.index("if (pressing) return;") < first_await
    assert press.index("turn += 1;") < first_await
    assert press[first_await:].startswith("await Notification.requestPermission()")
    assert press.count("await ") == 4
    assert press.count("await within(") == 3
    assert press.index("if (pressing) return;") < press.index("reminds += 1;") < first_await
    guarded = press.index("if (ending && !(await within(ending))) return say(words.failed);")
    assert first_await < guarded < press.index("pushManager.subscribe(")
    settled = press.index("const answer = await within(sent);")
    assert press.index("let waiting = true;") < press.index("const sent = post(") < settled
    assert "within(sent);\n        waiting = false;\n        turn += 1;\n" in press[settled:]
    assert press.index("turn += 1;", settled) < press.index("if (answer", settled)
    unknown = press.index("        neutral();\n")
    assert press.index("words.failed", unknown) > press.index("catch (error)")
    late = press.index("        if (answer) return;\n")
    assert press[unknown:late] == "        neutral();\n        owed = false;\n        refresh();\n"
    assert press[late:].count("refresh();") == 1
    assert press.index("presses += 1;") < press.index("const counted = presses;") < first_await
    assert press.index("finally {") > press.index("catch (error)")
    assert press.index("answer.said === words.notEnrolled") < unknown
    assert ASKED.index("if (!known(status)) return neutral();") == len(ASKED) - 1


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_text_refuses_each_way_to_undo_it(name: str) -> None:
    """The script, the text before and the text after are each compared with the spaces of
    their code folded outside strings; the script as it is gives no problem. A text before
    that starts with a line's indentation is looked for at the start of a line."""
    start = line_start(BREAKS[name][0])
    before, after = (start + spaces_folded(text) for text in BREAKS[name])
    script = folded(routes.SCRIPT_FILE.read_text(encoding="utf-8"))
    assert press_problems(script) == [], name
    assert times_standing(script, before) == 1, name
    assert press_problems(script.replace(before, after)) != [], name
