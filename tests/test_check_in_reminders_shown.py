# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 Gerardo Bodegas Martinez
"""Tests that her week shows Stop reminders only once the server says this device is the
enrolled one, and offers no test message: what the page draws while a device is enrolled, what it
draws for scripts off, and, as pinned text, the lines of the check-in's script that set
the part from each status answer and from no answer, that name the device on each press,
that enroll only from her press and that set the badge on her list and her week. What the
script does with those lines in a browser is shown by browser journeys, not here."""

import base64
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from html import unescape

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from blossom.app import create_app
from blossom.routes import check_in as routes
from blossom.routes import check_in_parent as parent
from blossom.settings import (
    CHECK_IN_TRIAL_VARIABLE,
    PARENT_PASSPHRASE_VARIABLE,
    SAMPLE_VARIABLE,
    STUDENT_PASSPHRASE_VARIABLE,
)
from blossom.stores.check_in import CheckInStore, device_id_of
from tests.support import HERS, THEIRS, fixture_clock, fixture_settings, signed_in, state_of

ORIGIN = "https://testserver"
TODAY = date(2026, 8, 19)
"""A Wednesday: a school day, and the day the fixtures are pinned to."""
FOUR_O_CLOCK = datetime(2026, 8, 19, 20, 0, tzinfo=UTC)
PHONE = "https://web.push.apple.com/MadeUpShownPhoneSentinel"
"""A made-up address on the one push host accepted. Nothing is ever sent to it."""
HOME = "/student/check-in"
WEEK = "/student/due-this-week"
REMIND = f"{HOME}/remind"
STOP = f"{HOME}/stop"
PAGE = {"Accept": "text/html"}

NEUTRAL = "Reminders are on for a phone."
INSTEAD = "Remind me on this device instead"
TO_CHECK_IN = "Remind me to check in"
PLAIN_STOP = (
    f'<form method="post" action="{STOP}" class="action">'
    '<button type="submit" class="secondary">Stop reminders</button></form>'
)
"""The Stop form a browser with scripts off shows: one with no id, which no script takes."""
BELL = (
    '<svg class="line-drawing bell" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
    '<path d="M5.4 10.1a6.6 6.6 0 1 1 13.2 0c0 3.75 1.35 4.72 2.05 6.05.43.8-.03 1.55-1.02 1.55'
    "H4.37c-.99 0-1.45-.75-1.02-1.55.7-1.33 2.05-2.3 2.05-6.05ZM10 20.5c1.12 1.45 2.88 1.45 4 0"
    'M12 3.3v-1.6"/></svg>'
)
"""The row's bell, a decoration a screen reader is not told of."""
FOLD_MARK = (
    '<svg class="line-drawing fold-mark" viewBox="0 0 24 24" aria-hidden="true"'
    ' focusable="false"><path d="m6 9 6 6 6-6"/></svg>'
)
"""The mark that the row opens, a decoration too."""
CLOSED = '<div id="reminders" tabindex="-1"><details class="reminders-row">'
"""How the part begins while its row is closed."""
OPEN = '<div id="reminders" tabindex="-1"><details class="reminders-row" open>'
"""How the part begins while its row is open."""
STOP_HIDDEN = (
    f'<form method="post" action="{STOP}" class="action" id="stop-reminders" hidden>'
    '<button type="submit" class="secondary">Stop reminders</button></form>'
)
"""The Stop form a status answer can show, as every page draws it."""


def part_drawn(row: str, said: str, remind: str, after: str = "", plain: str = "") -> str:
    """The whole part, closed, without its data attributes and the space between its tags:
    the row's words, what it says inside, the button that enrolls and what stands after
    the line or the Stop form."""
    return (
        f'{CLOSED}<summary id="reminders-summary">{BELL}'
        f'<h2>Reminders <span id="reminders-state">{row}</span></h2>{FOLD_MARK}</summary>'
        f'<div class="reminders-open"><p id="reminders-said" role="status">{said}</p>{after}'
        f'<div class="actions">{remind}{STOP_HIDDEN}{plain}</div></div></details></div>'
    )


OFFER_HIDDEN = f'<button type="button" class="secondary" id="remind-me" hidden>{INSTEAD}</button>'
ENROLLED_PART = part_drawn(
    "On for a phone", NEUTRAL, OFFER_HIDDEN, plain=f"<noscript>{PLAIN_STOP}</noscript>"
)
"""The whole part as drawn while a device is enrolled: nothing says which device, each
control a script shows is drawn hidden, and the plain Stop form is drawn for a browser with
scripts off alone."""
NOT_STOPPED_LINE = f'<p id="reminders-not-stopped" role="status">{routes.NOT_STOPPED}</p>'
NOT_STOPPED_PART = part_drawn(
    "On for a phone",
    NEUTRAL,
    OFFER_HIDDEN,
    after=NOT_STOPPED_LINE,
    plain=f"<noscript>{PLAIN_STOP}</noscript>",
).replace(CLOSED, OPEN)
"""The same after a plain Stop stopped nothing: open, with the line that says so."""
NONE_ENROLLED_PART = part_drawn(
    "Off",
    routes.HOME_SCREEN,
    f'<button type="button" class="secondary" id="remind-me">{TO_CHECK_IN}</button>',
)
"""The whole part as drawn while no device is enrolled: the button that enrolls this device
under the sentence on what it needs first, with the stop drawn hidden so that a status
answer can show it, and no plain Stop for scripts off."""

SET_FROM_THE_ANSWER = """\
    const redraw = (state) => {
      if (!remindButton || !stopForm || state === shows) return;
      shows = state;
      mark(state);
      say(about(state));
      shown(stopForm, state === "mine");
      shown(remindButton, state === "other" || state === "off");
      if (state === "other") remindButton.textContent = words.instead;
      if (state === "off") remindButton.textContent = words.toCheckIn;
    };
    // The neutral state, drawn whenever nothing is known of this device's
    // reminders, whatever the part showed or a press said before: a sentence
    // that says so and claims neither on nor off, the stop and the offer
    // hidden, and the ordinary button, which never asks to take another
    // device's place.
    const neutral = () => {
      if (!remindButton || !stopForm) return;
      shows = "unknown";
      mark("unknown");
      say(words.couldNotTell);
      shown(stopForm, false);
      shown(remindButton, true);
      remindButton.textContent = words.toCheckIn;
    };

    const refresh = async () => {
      turn += 1;
      const asked = turn;
      // Only the last asking's answer is drawn: none once the status is asked
      // again, or Remind or Stop is pressed or answered, after this asking,
      // and none while her press of Remind is on its way. A stop's answer
      // that is not a success and comes after a newer press does not count
      // here. No answer in time, a request that fails, any answer but the
      // status itself, and a status whose flags are not both true or false or
      // that says this device while none is enrolled leave nothing known of
      // this device. Each answer drawn here uses kept up, if any. Each answer
      // that says what this device's reminders are keeps the enrollment it
      // gives for this device, or none, before anything is drawn, also when
      // the part already shows that state.
      const status = await within(statusAt(place.dataset.status));
      if (asked !== turn || pressing) return;
      const live = kept.at === presses;
      kept.at = -1;
      if (!status) return neutral();
      if (!known(status)) return neutral();
      enrollment =
        status.this_device && Number.isInteger(status.enrollment) ? status.enrollment : null;
      if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");
      else redraw("off");
      if (live) say(shows === "off" ? kept.text : about(shows));
      try {
        if (typeof status.block === "string") {
          const drawn = document.createElement("template");
          drawn.innerHTML = status.block;
          if (drawn.innerHTML !== place.innerHTML) {
            const held = holds(place);
            place.innerHTML = status.block;
            const link = place.querySelector("a");
            if (held && link) link.focus({ preventScroll: true });
            else if (held) toRow();
          }
        }
      } catch (error) {
        // A card that cannot be drawn stays as it was.
      }
      badgeFrom(status);
    };
"""
"""The three functions of the script that set the part, as exact text: what each state says
and shows, and that a status request with no answer draws the neutral state, whatever the
part showed before. Only the last asking's answer, with no press on its way, uses up the
sentence a superseded stop kept, and only while no press of hers came since: an answer that
leaves nothing known draws the neutral state and says it no more; one that says none is
enrolled says the press's sentence after drawing; one that says a device is enrolled says
that state's sentence, also when the state was already shown. Every answer that is the last
asking's, with no press on its way, and says what this device's reminders are keeps the
enrollment it gives for this device, or none, before anything is drawn, also when the state
was already shown; any other answer keeps the one held."""
THE_ROWS_WORDS = """\
    const mark = (state) => {
      if (!stateWords) return;
      stateWords.textContent = {
        mine: words.rowMine,
        other: words.rowOther,
        off: words.rowOff,
        unknown: words.rowUnknown,
      }[state];
      stateWords.dataset.state = state;
    };
"""
"""How the closed row's words are set, as exact text: each state has its own words, and the
state itself beside them for the style."""
THE_EXPLANATION = """\
    const about = (state) => {
      if (state === "mine") return words.aboutMine;
      if (state === "other") return words.aboutOther;
      if (!canSubscribe()) return words.homeScreen;
      const denied = typeof Notification !== "undefined" && Notification.permission === "denied";
      return denied ? words.denied : words.aboutOff;
    };
"""
"""What the open row says under each state, as exact text: with none enrolled, what this device
needs first comes before the offer."""
THE_FOCUS_KEPT = """\
    const holds = (element) => element.contains(document.activeElement);
    const toRow = () => {
      if (summary) summary.focus({ preventScroll: true });
    };
    const shown = (control, whether) => {
      const held = !whether && holds(control);
      control.hidden = !whether;
      if (held) toRow();
    };
"""
"""How a control is shown or hidden, as exact text: one that holds the focus hands it to the
row as it is hidden."""
THE_CARD_REDRAWN = """\
          if (drawn.innerHTML !== place.innerHTML) {
            const held = holds(place);
            place.innerHTML = status.block;
            const link = place.querySelector("a");
            if (held && link) link.focus({ preventScroll: true });
            else if (held) toRow();
          }
"""
"""How the card is redrawn, as exact text: only when it changed, and a focus inside it goes to
the new card's link, or to the row when the new card has none."""
THE_WAY_TO_THE_ROW = """\
    const arrived = () => {
      if (location.hash === "#reminders") reveal();
    };
    arrived();
    window.addEventListener("hashchange", arrived);
"""
"""How an address that leads to her reminders opens the row, as exact text: as the page is made
ready, and when the address changes on it."""
THE_WAY_BACK = """\
    const go = (address) => {
      if (location.pathname + location.search !== address) {
        return location.assign(address + "#reminders");
      }
      history.replaceState(history.state, "", address + "#reminders");
      location.reload();
    };
"""
"""How a press goes to an address of her week, as exact text: always at her reminders, by a
reload when the page is already there."""
ASKED_WITHIN_THE_WAIT = """\
  const within = (asked) =>
    Promise.race([
      Promise.resolve(asked).catch(() => null),
      new Promise((done) => setTimeout(() => done(null), WAIT)),
    ]);
"""
"""The script's wait, as exact text: a request that fails or outlasts it comes to null."""
ONLY_THE_STATUS = """\
  const statusAt = async (address) => {
    const headers = await named();
    const answer = await fetch(address, { headers, credentials: "same-origin" });
    return answer.status === 200 ? answer.json() : null;
  };
"""
"""The script's status request, as exact text: any answer but 200 comes to null."""
SHOWN_AGAIN = (
    'window.addEventListener("pageshow", refresh);',
    'if (document.visibilityState === "visible") refresh();',
)
"""The two lines that ask again when the page is shown again or comes back into view."""

DEVICE_ON_EACH_PRESS = (
    "const device = await named();",
    'headers: { ...device, "Content-Type": "application/json", Accept: "application/json" },',
    'if (stopForm) stopForm.addEventListener("submit", stop);',
    "const answer = await guarded(post(words.stop, null, () => true, against));",
)
"""The lines that put this device's header on a Stop press."""
ENROLLS = (
    "const remind = async () => {",
    'if (remindButton) remindButton.addEventListener("click", remind);',
)
"""Every line of the script that may name the function that enrolls: where it is made,
and where it is given to the button's click."""
LIST_BADGE = (
    "if (count === 1 && navigator.setAppBadge) await navigator.setAppBadge(1);",
    "if (count === 0 && navigator.clearAppBadge) await navigator.clearAppBadge();",
)
"""The lines that set and clear the app's badge: 1 sets it and 0 clears it."""
THE_BADGE_ALLOWED = """\
  // The badge a status reply allows: set only by a numeric 1 for this device,
  // cleared only by a numeric 0 with flags that agree, and otherwise kept.
  const badgeFrom = (status) => {
    if (!status || !known(status)) return;
    if (status.badge === 1 && status.enrolled && status.this_device) return showBadge(1);
    if (status.badge === 0) return showBadge(0);
  };
"""
"""The one function both pages set the badge through, as exact text: no answer, or flags
that are not both true or false or that say this device while none is enrolled, keep the
badge; the number 1 sets it only for this device enrolled; the number 0 clears it; any
other value keeps it."""
BADGE_FROM = (
    "const badgeFrom = (status) => {",
    "badgeFrom(status);",
    "badgeFrom(status);",
)
"""Every line that names that function, in order: where it is made, the list's status
answer, and her week's."""
SHOW_BADGE = (
    "const showBadge = async (count) => {",
    "if (status.badge === 1 && status.enrolled && status.this_device) return showBadge(1);",
    "if (status.badge === 0) return showBadge(0);",
    "showBadge(0);",
)
"""Every line that names the function that sets or clears the badge, in order: where it is
made, the two the status answers reach it through, and the stop she confirmed."""
THE_LIST_BADGE = """\
  let listTurn = 0;
  const listBadge = async () => {
    const list = document.querySelector('.check-in[data-kind="list"]');
    if (!list || !list.dataset.status) return;
    listTurn += 1;
    const asked = listTurn;
    try {
      const status = await statusAt(list.dataset.status);
      if (asked !== listTurn) return;
      badgeFrom(status);
    } catch (error) {
      // An answer that fails leaves the badge as it was.
    }
  };
"""
"""Her list's status asking, as exact text: the count of its askings is raised once at each
asking, before the request, and an answer is handed to the badge, whatever it is, only when
no newer asking came after its own."""
LIST_TURN = (
    "let listTurn = 0;",
    "listTurn += 1;",
    "const asked = listTurn;",
    "if (asked !== listTurn) return;",
)
"""Every line that names the count of her list's askings, in order: made, raised once at an
asking, read then, and compared when the answer comes."""
LIST_SHOWN_AGAIN = """\
  window.addEventListener("pageshow", listBadge);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") listBadge();
  });
"""
"""Her list asking the status again when it is shown again and when it comes back into view,
as exact text."""
LIST_IN_VIEW_AGAIN = 'if (document.visibilityState === "visible") listBadge();'
"""The line that asks her list's status when the list comes back into view."""
LIST_ASKING = (
    "const listBadge = async () => {",
    "listBadge();",
    'window.addEventListener("pageshow", listBadge);',
    LIST_IN_VIEW_AGAIN,
)
"""Every line that names her list's status asking, in order: where it is made, a page of the
check-in put in place, the list shown again, and the list back in view."""
BARE_REMIND = re.compile(r'(?<![\w.$"-])remind(?![\w"-])')
"""The enrolling function's name standing alone: not a property, a word of a longer name
or text between quotes."""
BREAKS = {
    "no device header on a press": (
        'headers: { ...device, "Content-Type"',
        'headers: { "Content-Type"',
    ),
    "a stop sent past the one place that names the device": (
        "const answer = await guarded(post(words.stop, null, () => true, against));",
        'const answer = await fetch(words.stop, { method: "POST" });',
    ),
    "enrolling when the page is shown": (
        'window.addEventListener("pageshow", refresh);',
        'window.addEventListener("pageshow", remind);',
    ),
    "enrolling as the script starts": (
        "  week();\n",
        "  week();\n  remind();\n",
    ),
    "a badge of 0 never handed on": (
        "      if (asked !== listTurn) return;\n      badgeFrom(status);\n",
        "      if (asked !== listTurn) return;\n"
        "      if (status && status.badge) badgeFrom(status);\n",
    ),
    "a badge of 0 never cleared": (
        "      if (count === 0 && navigator.clearAppBadge) await navigator.clearAppBadge();\n",
        "",
    ),
    "a badge read without the flags known": (
        "    if (!status || !known(status)) return;\n",
        "    if (!status) return;\n",
    ),
    "a badge of 1 set for another device": (
        "status.badge === 1 && status.enrolled && status.this_device) return showBadge(1);",
        "status.badge === 1 && status.enrolled) return showBadge(1);",
    ),
    "a badge of 1 read loosely": (
        "if (status.badge === 1 && status.enrolled",
        "if (status.badge == 1 && status.enrolled",
    ),
    "a badge cleared for off or another device whatever its value": (
        "    if (!status || !known(status)) return;\n",
        "    if (!status || !known(status)) return;\n"
        "    if (!status.enrolled || !status.this_device) return showBadge(0);\n",
    ),
    "the list handing its badge on directly": (
        "      if (asked !== listTurn) return;\n      badgeFrom(status);\n",
        "      if (asked !== listTurn) return;\n      if (status) showBadge(status.badge);\n",
    ),
    "an older list answer drawn after a newer asking": (
        "      if (asked !== listTurn) return;\n",
        "",
    ),
    "the list's asking counted after its answer": (
        "    listTurn += 1;\n"
        "    const asked = listTurn;\n"
        "    try {\n"
        "      const status = await statusAt(list.dataset.status);\n",
        "    try {\n"
        "      const status = await statusAt(list.dataset.status);\n"
        "      listTurn += 1;\n"
        "      const asked = listTurn;\n",
    ),
    "her week handing its badge on directly": (
        "        // A card that cannot be drawn stays as it was.\n"
        "      }\n      badgeFrom(status);\n",
        "        // A card that cannot be drawn stays as it was.\n"
        "      }\n      showBadge(status.badge);\n",
    ),
    "a stale answer using the press's sentence up": (
        "      if (asked !== turn || pressing) return;\n"
        "      const live = kept.at === presses;\n"
        "      kept.at = -1;\n",
        "      const live = kept.at === presses;\n"
        "      kept.at = -1;\n"
        "      if (asked !== turn || pressing) return;\n",
    ),
    "an answer with nothing known leaving the press's sentence for a later one": (
        "      kept.at = -1;\n"
        "      if (!status) return neutral();\n"
        "      if (!known(status)) return neutral();\n",
        "      if (!status) return neutral();\n"
        "      if (!known(status)) return neutral();\n"
        "      kept.at = -1;\n",
    ),
    "the enrollment kept from an answer before it is known to be the last asking's": (
        "      const status = await within(statusAt(place.dataset.status));\n"
        "      if (asked !== turn || pressing) return;\n"
        "      const live = kept.at === presses;\n"
        "      kept.at = -1;\n"
        "      if (!status) return neutral();\n"
        "      if (!known(status)) return neutral();\n"
        "      enrollment =\n"
        "        status.this_device && Number.isInteger(status.enrollment)"
        " ? status.enrollment : null;\n",
        "      const status = await within(statusAt(place.dataset.status));\n"
        "      enrollment =\n"
        "        status && status.this_device && Number.isInteger(status.enrollment)"
        " ? status.enrollment : null;\n"
        "      if (asked !== turn || pressing) return;\n"
        "      const live = kept.at === presses;\n"
        "      kept.at = -1;\n"
        "      if (!status) return neutral();\n"
        "      if (!known(status)) return neutral();\n",
    ),
    "the enrollment kept only when the part's state changes": (
        "      enrollment =\n"
        "        status.this_device && Number.isInteger(status.enrollment)"
        " ? status.enrollment : null;\n"
        '      if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");\n'
        '      else redraw("off");\n',
        "      const was = shows;\n"
        '      if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");\n'
        '      else redraw("off");\n'
        "      if (shows !== was) {\n"
        "        enrollment =\n"
        "          status.this_device && Number.isInteger(status.enrollment)"
        " ? status.enrollment : null;\n"
        "      }\n",
    ),
    "her list not asked when it comes back into view": (
        '    if (document.visibilityState === "visible") listBadge();\n',
        "",
    ),
}
"""Changes to the script's text that each undo one of the four behaviors, or the way a
status answer is drawn, as the text before and the text after. Each is refused by the pins
below."""


ROW_BREAKS = {
    "the row's words of another state": (
        "        mine: words.rowMine,\n",
        "        mine: words.rowOther,\n",
    ),
    "another state's explanation": ("return words.aboutMine;", "return words.aboutOther;"),
    "an offer on a device that cannot be enrolled": (
        "      if (!canSubscribe()) return words.homeScreen;\n",
        "",
    ),
    "a focus lost with its control": ("      if (held) toRow();\n    };\n", "    };\n"),
    "a focus lost with its card": ("            else if (held) toRow();\n", ""),
    "a link to her reminders that leaves the row closed": ("    arrived();\n", ""),
    "an address changed on the page that leaves the row closed": (
        '    window.addEventListener("hashchange", arrived);\n',
        "",
    ),
    "a reload that closes the row": (
        '      history.replaceState(history.state, "", address + "#reminders");\n',
        "",
    ),
}
"""Changes to the script's text that each undo one part of how the row reads, opens or takes
the focus, as the text before and the text after."""


def row_problems(script: str) -> list[str]:
    """The pinned blocks of the row that do not stand exactly once in a script's text."""
    blocks = (
        THE_ROWS_WORDS,
        THE_EXPLANATION,
        THE_FOCUS_KEPT,
        THE_CARD_REDRAWN,
        THE_WAY_TO_THE_ROW,
        THE_WAY_BACK,
    )
    return [text for text in blocks if script.count(text) != 1]


def padless(data: bytes) -> str:
    """Octets as base64url text without padding, as a browser's subscription gives them."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def a_point() -> str:
    """The public half of a made-up device's key, as a subscription carries it."""
    numbers = ec.generate_private_key(ec.SECP256R1()).public_key().public_numbers()
    return padless(b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big"))


@pytest.fixture
def hers() -> Iterator[TestClient]:
    """A running trial copy on a school afternoon, her signed in, no device enrolled."""
    settings = fixture_settings(
        **{
            CHECK_IN_TRIAL_VARIABLE: "yes",
            SAMPLE_VARIABLE: "yes",
            STUDENT_PASSPHRASE_VARIABLE: HERS,
            PARENT_PASSPHRASE_VARIABLE: THEIRS,
            "BLOSSOM_TODAY": TODAY.isoformat(),
            "BLOSSOM_CHECK_IN_ADDRESS": "https://blossom.example.test:8001",
        }
    )
    app = create_app(settings, real_clock=fixture_clock(FOUR_O_CLOCK))
    with TestClient(
        app, base_url=ORIGIN, follow_redirects=False, headers={"Origin": ORIGIN}
    ) as client:
        signed_in(client, HERS)
        yield client


def kept(client: TestClient) -> CheckInStore:
    """The check-in store of a running copy."""
    store = state_of(client).check_in
    assert store is not None
    return store


def enrolled(client: TestClient) -> None:
    """Her own press of Remind me on the made-up phone."""
    answer = client.post(
        REMIND, json={"endpoint": PHONE, "p256dh": a_point(), "auth": padless(bytes(range(16)))}
    )
    assert answer.status_code == 200, answer.text


def part_of(page: str) -> str:
    """The reminders part of her week as the page holds it, to the end of its row."""
    assert page.count('<div id="reminders"') == 1
    inside = page.split('<div id="reminders"', 1)[1].split("</details>")[0]
    return f'<div id="reminders"{inside}</details></div>'


def drawn(part: str) -> str:
    """A part without its data attributes and without the space between its tags."""
    bare = re.sub(r'\s+data-[a-z-]+="[^"]*"', "", part)
    return re.sub(r">\s+<", "><", bare).strip()


def words_of(part: str) -> dict[str, str]:
    """What the part's first tag hands the script, by attribute name."""
    opening = part.split(">", 1)[0]
    found = re.findall(r'(data-[a-z-]+)="([^"]*)"', opening)
    return {name: unescape(value) for name, value in found}


def lines_of(script: str) -> list[str]:
    """A script's lines of code without the space around each: what follows the comment
    the file opens with, less every line that is a comment alone."""
    code = script.split("\n(() => {\n", 1)[1]
    return [line.strip() for line in code.splitlines() if not line.strip().startswith("//")]


def press_problems(script: str) -> list[str]:
    """What is wrong with a script's text against the pinned lines of the four behaviors:
    the device named on each press, enrolling only from the press, the badge allowed by a
    status answer, and both pages setting it through that alone. Empty when every pinned
    line and block stands exactly once, the block that draws a status answer among them,
    nothing else names the enrolling function, and the badge is reached only through the
    pinned lines."""
    lines = lines_of(script)
    problems = [
        f"{line!r} stands {lines.count(line)} times"
        for line in (*DEVICE_ON_EACH_PRESS, *ENROLLS, *LIST_BADGE)
        if lines.count(line) != 1
    ]
    problems.extend(
        f"{text!r} stands {script.count(text)} times"
        for text in (THE_BADGE_ALLOWED, THE_LIST_BADGE, SET_FROM_THE_ANSWER)
        if script.count(text) != 1
    )
    naming = [line for line in lines if BARE_REMIND.search(line)]
    if naming != list(ENROLLS):
        problems.append(f"the enrolling function is named in {naming!r}")
    allowed = [line for line in lines if re.search(r"\bbadgeFrom\b", line)]
    if allowed != list(BADGE_FROM):
        problems.append(f"the badge's rule is named in {allowed!r}")
    shown = [line for line in lines if re.search(r"\bshowBadge\b", line)]
    if shown != list(SHOW_BADGE):
        problems.append(f"the badge is set or cleared in {shown!r}")
    counting = [line for line in lines if re.search(r"\blistTurn\b", line)]
    if counting != list(LIST_TURN):
        problems.append(f"her list's askings are counted in {counting!r}")
    if script.count(LIST_SHOWN_AGAIN) != 1:
        problems.append(f"{LIST_SHOWN_AGAIN!r} stands {script.count(LIST_SHOWN_AGAIN)} times")
    if lines.count(LIST_IN_VIEW_AGAIN) != 1:
        problems.append(f"{LIST_IN_VIEW_AGAIN!r} stands {lines.count(LIST_IN_VIEW_AGAIN)} times")
    listing = [line for line in lines if re.search(r"\blistBadge\b", line)]
    if listing != list(LIST_ASKING):
        problems.append(f"her list's status is asked in {listing!r}")
    if script.count("fetch(") != 3:
        problems.append("a request is made outside the status, a press and a page's send")
    if "status && status.badge" in script:
        problems.append("a badge of 0 is not handed on")
    return problems


def test_the_neutral_sentence_is_the_parent_pages_own() -> None:
    assert routes.ON_FOR_A_PHONE == parent.ON_FOR_A_PHONE == NEUTRAL


@pytest.mark.parametrize("naming", [False, True], ids=["names no device", "names the enrolled"])
def test_an_enrolled_part_is_drawn_neutral_with_its_controls_hidden(
    hers: TestClient, naming: bool
) -> None:
    """The page is drawn the same whichever phone asks: only the status answer says whose
    reminders they are."""
    enrolled(hers)
    headers = {**PAGE, **({routes.DEVICE_HEADER: device_id_of(PHONE)} if naming else {})}
    part = part_of(hers.get(WEEK, headers=headers).text)
    assert drawn(part) == ENROLLED_PART
    assert routes.ON not in drawn(part)
    words = words_of(part)
    assert "data-unconfirmed" not in words
    assert words["data-on"] == routes.ON
    assert words["data-other"] == routes.OTHER_DEVICE
    assert words["data-off"] == routes.OFF
    assert words["data-instead"] == INSTEAD
    assert words["data-to-check-in"] == TO_CHECK_IN
    assert {name: words[f"data-row-{name}"] for name in ("mine", "other", "off", "unknown")} == {
        "mine": "On this device",
        "other": "On another device",
        "off": "Off",
        "unknown": "Status unknown",
    }
    assert {name: words[f"data-about-{name}"] for name in ("mine", "other", "off")} == {
        "mine": "You can still check in if you turn reminders off.",
        "other": "Switching moves reminders here. Your other device will stop getting them.",
        "off": "You can get reminders on this device.",
    }


def test_with_scripts_off_the_plain_stop_is_offered_and_stops_nothing(hers: TestClient) -> None:
    """The one Stop form outside the hidden controls is the plain one, drawn for scripts
    off; its press removes no device, and the page it lands on says so, still neutral."""
    enrolled(hers)
    part = drawn(part_of(hers.get(WEEK, headers=PAGE).text))
    assert part.count(f"<noscript>{PLAIN_STOP}</noscript>") == 1
    assert part.count("<noscript>") == 1
    before = kept(hers).device()
    pressed = hers.post(STOP, headers=PAGE)
    assert pressed.status_code == 303
    assert pressed.headers["location"] == f"{WEEK}?check_in=not-stopped#reminders"
    assert kept(hers).device() == before
    assert before is not None
    after = drawn(part_of(hers.get(f"{WEEK}?check_in=not-stopped", headers=PAGE).text))
    assert after == NOT_STOPPED_PART


def test_with_no_device_enrolled_the_part_offers_to_enroll_this_one(hers: TestClient) -> None:
    assert kept(hers).device() is None
    part = part_of(hers.get(WEEK, headers=PAGE).text)
    assert drawn(part) == NONE_ENROLLED_PART
    assert "<noscript>" not in part
    assert drawn(part).count(" hidden>") == 1


def test_the_script_sets_the_part_from_each_status_answer() -> None:
    """Closed world, as exact text: the function that sets the part and the one that asks,
    and that nothing else in the script shows or hides a control, sets the part or keeps
    what it shows."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count(SET_FROM_THE_ANSWER) == 1
    lines = lines_of(script)
    assert [line for line in lines if re.search(r"\.hidden = |\bshown\((?!drawn)", line)] == [
        "control.hidden = !whether;",
        'shown(stopForm, state === "mine");',
        'shown(remindButton, state === "other" || state === "off");',
        "shown(stopForm, false);",
        "shown(remindButton, true);",
        "shown(stopForm, false);",
        "shown(stopForm, false);",
    ]
    assert [line for line in lines if re.search(r"\bmark\(", line)] == [
        "mark(state);",
        'mark("unknown");',
        'mark("mine");',
        'mark("unknown");',
        'mark("off");',
    ]
    assert [line for line in lines if "redraw(" in line] == [
        'if (status.enrolled) redraw(status.this_device === true ? "mine" : "other");',
        'else redraw("off");',
        'if (answer && answer.code === 409 && answer.said === words.other) return redraw("other");',
    ]
    assert [line for line in lines if re.search(r"\bshows\b", line)] == [
        'let shows = remindButton && !remindButton.hidden ? "off" : "";',
        "if (!remindButton || !stopForm || state === shows) return;",
        "shows = state;",
        'shows = "unknown";',
        'if (live) say(shows === "off" ? kept.text : about(shows));',
        'const replace = shows === "other";',
        'shows = "refused";',
    ]
    assert [line for line in lines if re.search(r"\bturn\b", line)] == [
        "let turn = 0;",
        "turn += 1;",
        "const asked = turn;",
        "if (asked !== turn || pressing) return;",
        "turn += 1;",
        "turn += 1;",
        "turn += 1;",
        "turn += 1;",
        "turn += 1;",
    ]
    assert [line for line in lines if ".textContent = " in line and "remindButton" in line] == [
        'if (state === "other") remindButton.textContent = words.instead;',
        'if (state === "off") remindButton.textContent = words.toCheckIn;',
        "remindButton.textContent = words.toCheckIn;",
    ]


def test_the_script_shows_neither_control_when_the_status_gives_no_answer() -> None:
    """Closed world, as exact text: the status is asked within the script's wait, a
    request that fails, outlasts the wait or is answered anything but 200 comes to null,
    null draws the neutral state, which shows neither control, and the page asks again
    each time it is shown."""
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    for text in (ASKED_WITHIN_THE_WAIT, ONLY_THE_STATUS):
        assert script.count(text) == 1, text
    lines = lines_of(script)
    assert lines.count("const WAIT = 10000;") == 1
    assert lines.count("const status = await within(statusAt(place.dataset.status));") == 1
    asking = SET_FROM_THE_ANSWER.index("const status = await within(")
    unanswered = SET_FROM_THE_ANSWER.index("if (!status) return neutral();")
    assert asking < unanswered < SET_FROM_THE_ANSWER.index("if (status.enrolled)")
    for line in SHOWN_AGAIN:
        assert lines.count(line) == 1, line
    assert [line for line in lines if re.search(r"\brefresh\b", line)] == [
        "const refresh = async () => {",
        "refresh();",
        "if (late && late.code === 200 && late.said === words.on && counted === presses)"
        " refresh();",
        "refresh();",
        "refresh();",
        *SHOWN_AGAIN,
    ]


def test_the_script_names_its_device_enrolls_only_from_the_press_and_sets_the_badge() -> None:
    """Closed world, as exact lines: the device's header is spread into a press's request,
    a Stop is sent through it, the enrolling function is named only where it
    is made and where the button's click takes it, and both the list and her week hand
    every status answer to the one function that sets the badge only on the number 1 for
    this device enrolled, clears it only on the number 0 with flags that agree, and keeps
    it otherwise; the drawing of a status answer stands exactly once."""
    assert press_problems(routes.SCRIPT_FILE.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("name", sorted(BREAKS))
def test_the_pinned_lines_refuse_each_way_to_undo_them(name: str) -> None:
    before, after = BREAKS[name]
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count(before) == 1, name
    assert press_problems(script.replace(before, after)) != [], name


def test_her_week_offers_no_test_message_in_any_state(hers: TestClient) -> None:
    """No page and no line of the script holds the test's control, its words or its
    address, whatever is enrolled and whatever a press of Stop came to. The address itself
    still answers by its own rules, for a diagnosis made outside the page."""
    pages = [hers.get(address, headers=PAGE).text for address in (WEEK, f"{WEEK}?check_in=stopped")]
    enrolled(hers)
    named = {**PAGE, routes.DEVICE_HEADER: device_id_of(PHONE)}
    pages += [
        hers.get(address, headers=named).text
        for address in (WEEK, f"{WEEK}?check_in=not-stopped", HOME)
    ]
    for text in (*pages, routes.SCRIPT_FILE.read_text(encoding="utf-8")):
        for never in ("send-test", "Send me a test", f"{HOME}/test", "words.test", "data-test"):
            assert never not in text, never
    assert hers.post(f"{HOME}/test").status_code == 403


def test_the_row_is_drawn_open_only_to_say_what_a_stop_came_to(hers: TestClient) -> None:
    """Her week draws the row closed, except at the two addresses a press of Stop leads to;
    any other value of the mark opens nothing."""
    addresses = (WEEK, f"{WEEK}?check_in=stopped", f"{WEEK}?check_in=not-stopped")
    for _ in range(2):
        found = [
            part_of(hers.get(address, headers=PAGE).text).count(
                '<details class="reminders-row" open>'
            )
            for address in (*addresses, f"{WEEK}?check_in=made-up")
        ]
        assert found == [0, 1, 1, 0]
        enrolled(hers)


def test_the_row_stands_once_above_today_and_outside_the_card(hers: TestClient) -> None:
    """The card's place, which the page's script redraws, closes before the reminders begin,
    and both stand above Today, once each. Only her current week has them."""
    page = hers.get(WEEK, headers=PAGE).text
    place = re.search(r'<div id="todays-check-in"[^>]*>(.*?)</div>', page, re.DOTALL)
    assert place is not None
    assert "reminders" not in place.group(1)
    today = page.index('<section class="panel today" id="today"')
    assert place.end() < page.index('<div id="reminders"') < page.index("</details>") < today
    assert "reminders" not in page[today : page.index("</section>", today)]
    assert page.count('class="reminders-row"') == page.count('id="todays-check-in"') == 1
    for day in ("2026-08-12", "2026-08-26"):
        other = hers.get(f"{WEEK}?week={day}", headers=PAGE)
        assert other.status_code == 200
        for never in ("reminders-row", 'id="reminders"', "todays-check-in", "script.js"):
            assert never not in other.text, (day, never)


def test_the_script_opens_the_row_only_for_her_press_or_the_way_to_it() -> None:
    """Closed world: the row is opened in one place, called when a press of Remind ends,
    when a stop's answer is used and when the address leads to it. No status answer opens
    or closes it."""
    lines = lines_of(routes.SCRIPT_FILE.read_text(encoding="utf-8"))
    assert [line for line in lines if re.search(r"\breveal\b|\brow\b|\.open\b", line)] == [
        'const row = reminders.querySelector("details");',
        "const reveal = () => {",
        "if (row) row.open = true;",
        "reveal();",
        "reveal();",
        'if (location.hash === "#reminders") reveal();',
    ]
    assert "reveal" not in SET_FROM_THE_ANSWER
    assert "row." not in SET_FROM_THE_ANSWER


def test_the_script_holds_the_pinned_text_of_the_row() -> None:
    assert row_problems(routes.SCRIPT_FILE.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("name", sorted(ROW_BREAKS))
def test_the_rows_pinned_text_refuses_each_way_to_undo_it(name: str) -> None:
    before, after = ROW_BREAKS[name]
    script = routes.SCRIPT_FILE.read_text(encoding="utf-8")
    assert script.count(before) == 1, name
    assert row_problems(script.replace(before, after)) != [], name


def test_what_a_device_needs_first_claims_neither_on_nor_off() -> None:
    """Either sentence can stand under "On another device" after a press on a device that is
    not allowed notifications or is not on the Home Screen, so neither says on or off."""
    for said in (routes.DENIED, routes.HOME_SCREEN):
        assert said.startswith("To get reminders")
        assert "reminders are" not in said.lower()
