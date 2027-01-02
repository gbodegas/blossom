// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Gerardo Bodegas Martinez
/*
  The homework check-in's script, loaded only where the check-in is served: on
  her week and on every page of the check-in. Each page works with this file
  absent, except that enrolling a device needs it, and so does a stop of its
  reminders: a browser's push subscription can only be made, and named, by a
  script.

  It decides nothing. Every rule is the server's, applied again to whatever a
  form sends, and every sentence and address used here is read from the page
  or from the server's answer.

  On her week it asks for the check-in's status when the page is shown and
  when it comes back into view, puts the check-in's card as the server draws
  it in place of the one on the page, and sets or clears the app's badge. Her
  check-in list asks the same and sets or clears the badge alone.

  Every request for the status and every press about reminders names this
  device in one header, by the digest of its push subscription's address. The
  server lets only the enrolled device stop its reminders. A press of Stop
  also names, in a second header, the enrollment that the last status answer
  used here gave for this device, read at the tap: the server stops nothing
  for an enrollment that is not the current one, or for none, and says that
  reminders are on. Her week holds Stop drawn hidden whatever is enrolled,
  and while a device is enrolled it is drawn without saying which device it
  is. Each status answer sets that part, the few words on its closed row and
  what is inside it: on the enrolled device Stop is shown; on any other
  device it is not, and the button that offers to enroll this one instead
  is; with none enrolled the page says so and offers the button that enrolls
  this one. A status request that fails, gets no answer within the wait or
  gets any answer but the status itself draws the neutral state, whatever
  the part showed before: a sentence that says it could not tell whether
  reminders are on, Stop and the offer hidden, and the ordinary button
  shown. A stop the server refuses because this device is not the enrolled
  one, or because it names no enrollment or one that is not the current one,
  hides Stop at once under the server's sentence and asks the status one
  time: its answer sets the part, and with no answer the neutral state is
  drawn. A stop the server confirms hides Stop at once too, before this
  device's subscription is ended, unless her press of Remind came after it.

  The row is hers to open and close. The script opens it in two cases alone:
  when the page's address leads to it, and when a press of hers has come to
  something, so that what is said of it is never out of sight. No status
  answer opens or closes it. When a control that holds the focus is hidden,
  the row takes the focus.

  A device is enrolled only by her press of the button that says so: nothing
  else here subscribes or sends a subscription. The press asks to take
  another device's place only when the part offered that at the tap. A tap
  while a press is on its way does nothing. The subscription and the request
  each get the wait; a subscription that fails sends nothing, and a request
  not yet sent when the wait is over is never sent. An answer that
  reminders are on here goes to her week; one that another device is enrolled
  draws the offer; one that the device could not be enrolled is said. Any
  other outcome, no answer within the wait among them, draws the neutral
  state and asks the status one time. A request that outlasts the wait and
  later answers that reminders are on here asks the status one more time,
  unless she pressed Remind or Stop since. No status answer is drawn while
  her press of Remind is on its way, or once the status was asked again, or
  Remind or Stop pressed or answered, after it was asked. A stop's answer
  that comes after a newer press of Remind or Stop and is not a success, a
  refusal among them, changes nothing; a successful one is
  carried through unless her press of Remind came after it: then the status
  is asked once both have ended, and the first answer drawn after that keeps
  her sentence only with none enrolled. Her press of Remind waits for every
  Stop request and every unsubscribe in progress on the page, and sends
  nothing past the wait.

  On a homework's card it keeps the inputs the way one answer leaves them: the
  square and its opposite clear each other, so do the two turn-in rows, a
  second tap on a chosen turn-in answer goes back, and the two presses inside
  More that only change the card work without a page load. Each of these
  leaves the form as a plain submit would send it.

  Four presses are sent from here, each once and with its whole form: a card's
  Save, the look-up and the stop of a save that got no answer, and the button
  under the list. While one is on its way its form takes no input. An answer
  is the application's own in two cases only. It is the way to the
  application's list, which the browser then opens; when that address names a
  save, it has to name this press's key. Or it is a page of the check-in the
  server drew, which is put on the page as drawn. The server's own answer that
  the sign-in ended, made before anything could run, sends a card's form
  plainly to the form's own address, which writes nothing, and opens the list
  for the button under it.

  No answer in ten seconds, a broken connection or any other answer leaves
  the outcome not known. The page then says only that, in the words the page
  carries. For a card it names the homework by the title the form carried
  and, under it, says the answers the press sent: a line looked up in a table
  the server wrote on the page, by the four answer controls as the press sent
  them. A state the table has no line for gets none, and no line is made up
  here. It offers the look-up, which sends what the press sent to the address
  that only reads, and the way to her week; the card's form is kept whole
  meanwhile. For the button under the list it offers the list itself. A Save
  is never sent again from here, nothing here says that a save happened or
  did not, and a request that got no answer is never taken as canceled.

  Every other press is the browser's own: Back, the presses that only draw a
  page, and taking a save back from the list or from a card.
*/
(() => {
  "use strict";
  const WAIT = 10000;
  const CERTAIN = [200, 409, 422, 500];

  // Called without waiting: one that fails or never answers holds up nothing.
  const showBadge = async (count) => {
    try {
      if (count === 1 && navigator.setAppBadge) await navigator.setAppBadge(1);
      if (count === 0 && navigator.clearAppBadge) await navigator.clearAppBadge();
    } catch (error) {}
  };
  // What was asked for, or null when it fails or takes longer than the wait.
  const within = (asked) =>
    Promise.race([
      Promise.resolve(asked).catch(() => null),
      new Promise((done) => setTimeout(() => done(null), WAIT)),
    ]);
  const subscription = async () =>
    window.pushManager ? window.pushManager.getSubscription() : null;
  // The headers that name this device: the SHA-256 of its push subscription's
  // address, in hex. A device with no subscription names none.
  const named = async () => {
    const headers = {};
    const mine = await subscription();
    if (!mine) return headers;
    const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(mine.endpoint));
    headers["X-Check-In-Device"] = Array.from(new Uint8Array(digest), (octet) =>
      octet.toString(16).padStart(2, "0"),
    ).join("");
    return headers;
  };
  // The status answer for this device, or null when the server gives none.
  const statusAt = async (address) => {
    const headers = await named();
    const answer = await fetch(address, { headers, credentials: "same-origin" });
    return answer.status === 200 ? answer.json() : null;
  };
  // Whether a status answer says what this device's reminders are: both flags
  // true or false, and this device's own never while none is enrolled.
  const known = (status) =>
    typeof status.enrolled === "boolean" &&
    typeof status.this_device === "boolean" &&
    (status.enrolled || !status.this_device);
  // The badge a status reply allows: set only by a numeric 1 for this device,
  // cleared only by a numeric 0 with flags that agree, and otherwise kept.
  const badgeFrom = (status) => {
    if (!status || !known(status)) return;
    if (status.badge === 1 && status.enrolled && status.this_device) return showBadge(1);
    if (status.badge === 0) return showBadge(0);
  };
  // Her check-in list: the app's badge, set or cleared from the status answer.
  // Only the answer to its newest asking is used: one that comes after a
  // newer asking changes nothing.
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
  const made = (tag, look, text) => {
    const element = document.createElement(tag);
    if (look) element.className = look;
    if (text) element.textContent = text;
    return element;
  };
  const land = (scope) => {
    const heading = scope.querySelector("#check-in-title");
    if (heading) heading.focus();
  };

  const week = () => {
    const place = document.getElementById("todays-check-in");
    const reminders = document.getElementById("reminders");
    if (!place || !reminders) return;
    const words = reminders.dataset;
    const said = document.getElementById("reminders-said");
    const row = reminders.querySelector("details");
    const summary = document.getElementById("reminders-summary");
    const stateWords = document.getElementById("reminders-state");
    const remindButton = document.getElementById("remind-me");
    const stopForm = document.getElementById("stop-reminders");
    // What the part shows: "off" as drawn with no device enrolled, which is
    // when the button is drawn shown, and nothing known of this device, as the
    // page drew it, while one is, until a status answer says more.
    let shows = remindButton && !remindButton.hidden ? "off" : "";
    // How many times the status was asked, Remind or Stop was pressed, or a
    // press of either was answered: a status answer is drawn only when none
    // of these came after its asking. A stop's answer that is not a success
    // and comes after a newer press is not counted.
    let turn = 0;
    // Whether her press of Remind is on its way: a tap meanwhile does nothing.
    let pressing = false;
    // How many times she pressed Remind or Stop: a late answer to
    // her press of Remind is followed only while no press came after it.
    let presses = 0;
    // How many times she pressed Remind while no press of it was on its way:
    // a successful stop that one came after ends nothing more.
    let reminds = 0;
    // Every Stop request and every unsubscribe in progress on the page, as one
    // promise that settles once each of them has, either way; null while none
    // is.
    let ending = null;
    // The enrollment of this device, by its number, from the last status
    // answer used here: a number when that answer said this device and gave
    // one, and null otherwise. An answer that is not used, or that leaves
    // nothing known, keeps it. A press of Stop names the one held at the tap.
    let enrollment = null;
    // Whether a superseded stop is owed the status when her press of Remind ends.
    let owed = false;
    // Her press's sentence that a superseded stop found, and the presses then.
    let kept = { text: "", at: -1 };

    const say = (text) => {
      if (said) said.textContent = text;
    };
    const standalone = () =>
      navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
    const canSubscribe = () => standalone() && Boolean(window.pushManager);
    // The few words the closed row says, for a state an answer gives or for
    // "unknown".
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
    // What the open row says under a state an answer gives. With none
    // enrolled it is what this device needs first, if anything.
    const about = (state) => {
      if (state === "mine") return words.aboutMine;
      if (state === "other") return words.aboutOther;
      if (!canSubscribe()) return words.homeScreen;
      const denied = typeof Notification !== "undefined" && Notification.permission === "denied";
      return denied ? words.denied : words.aboutOff;
    };
    const reveal = () => {
      if (row) row.open = true;
    };
    // The focus given to the row when what held it is hidden or taken away.
    const holds = (element) => element.contains(document.activeElement);
    const toRow = () => {
      if (summary) summary.focus({ preventScroll: true });
    };
    const shown = (control, whether) => {
      const held = !whether && holds(control);
      control.hidden = !whether;
      if (held) toRow();
    };

    // The part set to one of the three states an answer gives: this device's
    // own reminders, with the stop that is its alone; another device's, with
    // the button that offers to enroll this one instead; or nobody's, with
    // the button that enrolls this one. A state already shown is left alone
    // here, with whatever a press said under it. After a refused press, and in
    // the neutral state, the part shows a state no answer gives, so the next
    // answer always sets it.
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

    // A press's request, with this device's headers and, when the press gives
    // one, the enrollment it was made against, by its number, as the press
    // read it: nothing here reads it again.
    const post = async (address, body, wanted = () => true, against = null) => {
      try {
        const device = await named();
        if (!wanted()) return null;
        if (Number.isInteger(against)) device["X-Check-In-Enrollment"] = String(against);
        const answer = await fetch(address, {
          method: "POST",
          credentials: "same-origin",
          headers: { ...device, "Content-Type": "application/json", Accept: "application/json" },
          body: body ? JSON.stringify(body) : undefined,
        });
        const read = await answer.json();
        return {
          ok: answer.ok,
          code: answer.status,
          refused:
            Boolean(read.said) &&
            (answer.status === 403 ||
              (answer.status === 409 && (read.said === words.off || read.said === words.on))),
          said: read.said || words.failed,
        };
      } catch (error) {
        return { ok: false, said: words.failed };
      }
    };
    // To an address of her week, at her reminders, which arrive open.
    const go = (address) => {
      if (location.pathname + location.search !== address) {
        return location.assign(address + "#reminders");
      }
      history.replaceState(history.state, "", address + "#reminders");
      location.reload();
    };

    // Her press of Remind. Whether it asks to take another device's place is
    // read at the tap, from what the part shows then, and nothing read later
    // changes it. A tap while a press is on its way does nothing. The
    // permission is asked first and is never timed. While a Stop request or
    // an unsubscribe is in progress on the page, the press then waits for
    // every one of them, within a wait of its own, before it subscribes: when
    // that outlasts the wait, the press says it did not go through and
    // subscribes and sends nothing, then or later. The subscription and the
    // request each get the wait, and a subscription that fails or outlasts it
    // sends nothing. A request still waiting on this device's headers when the
    // wait is over is never sent; one already sent is left as it is. When the
    // request is answered or outlasts the wait, the turn moves before anything
    // is drawn. Any outcome but the server's three answers, a 422 among them
    // unless it says the page's own refusal, leaves nothing known: the neutral
    // state, and the status asked one time, whose answer is drawn only if
    // nothing newer came first. A request that outlasts the wait is still
    // heard: if it later answers that reminders are on here, and no press of
    // Remind or Stop has come since this one, the status is asked
    // one more time and its answer drawn by the same rules. Any other late
    // answer, and a request never sent, asks nothing. Nothing sends the press
    // again. Whatever the press came to, the row is open when it ends.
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
          mark("mine");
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
        reveal();
        if (owed) settled();
      }
    };

    // A stop the server refused, in a sentence of its own, with 403: this
    // device is not the enrolled one. One refused with 409 saying reminders
    // are on here named no enrollment or one that is not the current one. Stop
    // is hidden, and the row says its state is not known, before anything is
    // asked. Then the status is asked one time and the part set from its
    // answer, whatever it showed before; with no answer, the neutral state.
    const afterRefusal = () => {
      shows = "refused";
      mark("unknown");
      shown(stopForm, false);
      refresh();
    };

    // Asks the status once both end, unless her press ended later, asking it or leaving.
    const settled = () => {
      owed = false;
      const own = [words.homeScreen, words.denied, words.failed, words.notEnrolled];
      if (said && own.includes(said.textContent)) kept = { text: said.textContent, at: presses };
      refresh();
    };
    const superseded = () => {
      turn += 1;
      if (pressing) owed = true;
      else settled();
    };
    // A Stop request or this device's unsubscribe, added to the guard her
    // press of Remind waits for, and handed back as it is. The guard settles
    // once everything in it has, each either way, and one settling clears it
    // only when nothing was added since.
    const guarded = (work) => {
      const every = Promise.allSettled([ending, work]);
      ending = every;
      every.then(() => {
        if (ending === every) ending = null;
      });
      return work;
    };
    // A press of Stop reads the enrollment it was made against at the tap,
    // before anything is awaited, and hands it to its request, so no status
    // answer that comes later changes it. The request joins the guard in the
    // same step, before this device's headers are made. A stop's answer that
    // is not a success, a refusal among them, and comes after a newer press
    // of Remind or Stop changes nothing. A successful one is carried through
    // unless her press of Remind came after it, which is checked when the
    // answer comes, just before this device's subscription is ended and once
    // that settles. From the first check that finds one, the stop says and
    // unsubscribes nothing more, clears no badge and stays on the page.
    const stop = async (event) => {
      event.preventDefault();
      const against = enrollment;
      presses += 1;
      const counted = presses;
      const remindsAtStop = reminds;
      turn += 1;
      const answer = await guarded(post(words.stop, null, () => true, against));
      if (counted !== presses && !answer.ok) return;
      if (reminds !== remindsAtStop) return superseded();
      turn += 1;
      reveal();
      say(answer.said);
      if (answer.refused) afterRefusal();
      if (!answer.ok) return;
      mark("off");
      shown(stopForm, false);
      try {
        const mine = await subscription();
        if (reminds !== remindsAtStop) return superseded();
        if (mine) await guarded(mine.unsubscribe());
      } catch (error) {
        // The server has stopped; what this device could not undo ends with its next start.
      }
      if (reminds !== remindsAtStop) return superseded();
      showBadge(0);
      go(words.stopped);
    };

    if (remindButton) remindButton.addEventListener("click", remind);
    if (stopForm) stopForm.addEventListener("submit", stop);
    if (said && said.textContent === words.homeScreen) say(about("off"));
    // A way that leads to her reminders finds them open.
    const arrived = () => {
      if (location.hash === "#reminders") reveal();
    };
    arrived();
    window.addEventListener("hashchange", arrived);
    // A page shown again, from the browser's own keeping too, asks before it looks current.
    window.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") refresh();
    });
  };

  // One homework's card: its inputs as one answer leaves them, and its notes
  // as the server would draw them over the same inputs.
  const card = (section, form) => {
    const words = form.dataset;
    const one = (selector) => section.querySelector(selector);
    const all = (selector) => Array.from(section.querySelectorAll(selector));
    const box = one(".finished-box");
    const opposite = one('input[type="checkbox"][name="n"]');
    const quick = all('input[type="radio"][name="q"]');
    const more = all('input[type="radio"][name="m"]');
    const over = form.querySelector('input[type="hidden"][name="h"]');
    const saved = over ? over.value : "";
    const savedDone = section.classList.contains("saved-done");
    const mine = one('button[name="go"][value="mine"]');
    const clear = one('button[name="go"][value="clear"]');
    const first = one("label.finished");
    if (!box || !first) return;

    const chosen = (group) => {
      const found = group.find((input) => input.checked);
      return found ? found.value : "";
    };
    const choose = (group, value) =>
      group.forEach((input) => {
        input.checked = value !== "" && input.value === value;
      });
    const asSaved = () => (quick.some((input) => input.value === saved) ? saved : "");
    // Only a card of unfinished work draws its saved answer chosen inside More.
    const moreSaved = savedDone ? "" : saved;
    const was = { quick: "", more: "" };

    // What the card says as its inputs stand, read the way the server reads them.
    const says = () => {
      const ticked = box.checked && !savedDone;
      const unticked = !box.checked && savedDone;
      const notFinished = Boolean(opposite && opposite.checked);
      let fast = chosen(quick);
      if (fast === saved || (!ticked && !savedDone)) fast = "";
      let slow = chosen(more);
      if (slow === saved) slow = "";
      return { unticked, notFinished, turnIn: fast || slow };
    };
    const note = (text, shown) => {
      if (!text) return;
      const there = all("p.note").find((line) => line.textContent === text);
      if (shown && !there) {
        const line = made("p", "note");
        line.setAttribute("role", "status");
        first.before(line);
        line.textContent = text;
      }
      if (!shown && there) there.remove();
    };
    const render = () => {
      const said = says();
      note(words.backToNotYet, said.unticked && !said.notFinished);
      note(words.offTheList, saved === words.toTurnIn && said.turnIn !== "");
      was.quick = chosen(quick);
      was.more = chosen(more);
    };

    box.addEventListener("change", () => {
      if (box.checked && opposite) opposite.checked = false;
      if (!box.checked) choose(quick, asSaved());
      render();
    });
    if (opposite) {
      opposite.addEventListener("change", () => {
        if (opposite.checked) {
          box.checked = false;
          choose(quick, asSaved());
        }
        render();
      });
    }
    // A radio button's click comes after it is chosen and before its change,
    // so a tap on the chosen one is known only by what was chosen before it.
    quick.forEach((input) => {
      input.addEventListener("click", () => {
        if (was.quick !== input.value) return;
        choose(quick, asSaved());
        render();
      });
      input.addEventListener("change", () => {
        choose(more, moreSaved);
        render();
      });
    });
    more.forEach((input) => {
      input.addEventListener("click", () => {
        if (was.more !== input.value) return;
        choose(more, moreSaved);
        choose(quick, asSaved());
        render();
      });
      input.addEventListener("change", () => {
        choose(quick, "");
        render();
      });
    });
    // The marks of her answers, as the page drew them: taken out with the
    // answers they mark, so the form is what a plain submit of the press leaves.
    const unmark = (letters) =>
      letters.forEach((letter) =>
        form
          .querySelectorAll('input[type="hidden"][name="' + letter + '"]')
          .forEach((mark) => mark.remove()),
      );
    // Each of the two presses stays a plain submit until its own work is done.
    if (mine) {
      mine.addEventListener("click", (event) => {
        unmark(["a", "t"]);
        box.checked = savedDone;
        if (opposite) opposite.checked = false;
        choose(quick, asSaved());
        choose(more, moreSaved);
        all("p.problem").forEach((line) => line.remove());
        all(".changed-box").forEach((box) => box.remove());
        render();
        event.preventDefault();
      });
    }
    if (clear) {
      clear.addEventListener("click", (event) => {
        unmark(["t"]);
        choose(quick, "");
        choose(more, "");
        all(".changed-box").forEach((box) => box.remove());
        render();
        event.preventDefault();
      });
    }
    render();
  };

  const pages = (root) => {
    root.querySelectorAll("form .check-in-update").forEach((section) => {
      card(section, section.closest("form"));
    });
    const states = root.querySelector("#check-in-states");
    if (!states) return;
    const words = states.dataset;
    let flight = false;
    // The page's own content while the page says an outcome is not known.
    let away = null;

    // Her answers as one press sends them, in the server's words: the line
    // the page's table holds for the four answer controls as they are sent,
    // or nothing when the page has no table or the table no such line.
    const lineOf = (body) => {
      try {
        const line = JSON.parse(words.answerLines)[
          ["f", "n", "q", "m"].map((name) => body.get(name) || "").join("|")
        ];
        return typeof line === "string" ? line : "";
      } catch (error) {
        return "";
      }
    };
    // What one press sends, read before anything of the page is changed.
    const prepared = (form, button, address) => {
      const body = new URLSearchParams();
      new FormData(form).forEach((value, name) => {
        if (typeof value === "string") body.append(name, value);
      });
      if (button.name) body.append(button.name, button.value);
      return {
        form,
        body,
        address,
        key: body.get("key"),
        title: body.get("title") || "",
        line: lineOf(body),
      };
    };
    const rest = (form) => {
      flight = false;
      form.inert = false;
      form.removeAttribute("aria-busy");
    };
    const back = () => {
      if (away) root.replaceChildren(away);
      away = null;
    };
    const pressed = (text, look, work) => {
      const button = made("button", "check-in-button " + look, text);
      button.type = "button";
      button.addEventListener("click", work);
      return button;
    };

    // The page for a press whose outcome is not known, in the page's words.
    // For a card it names the homework, says the answers the press sent in
    // the line looked up for them, and offers the look-up, which sends what
    // the press sent to the address that only reads. For the button under
    // the list it offers the list itself.
    const unknown = (attempt) => {
      const next = made("div", "check-in-form");
      const heading = made("h1", "", words.unknown);
      heading.id = "check-in-title";
      heading.tabIndex = -1;
      const bar = made("div", "check-in-bar");
      next.append(heading);
      if (attempt.address === words.finish) {
        const list = made("a", "check-in-button filled", words.checkAgain);
        list.href = words.home;
        bar.append(list);
      } else {
        if (attempt.title) {
          const about = made("div", "check-in-update");
          about.append(made("h2", "", attempt.title));
          if (attempt.line) about.append(made("p", "facts", attempt.line));
          next.append(about);
        }
        const toWeek = made("a", "check-in-button outlined", words.backToWeek);
        toWeek.href = words.week;
        bar.append(
          pressed(words.checkAgain, "outlined", () => send({ ...attempt, address: words.outcome })),
          toWeek,
        );
      }
      next.append(bar);
      if (!away) {
        away = document.createDocumentFragment();
        away.append(...root.childNodes);
      }
      root.replaceChildren(next);
      land(next);
    };

    // A page of the check-in as the server drew it, in place of this one.
    const shown = (drawn) => {
      const next = document.adoptNode(drawn);
      root.replaceWith(next);
      pages(next);
      land(next);
      listBadge();
    };
    // The sign-in ended, and the server asked who is there before anything
    // ran. A card's form goes plainly to its own address, which writes
    // nothing, with the press that draws the same page, and the browser shows
    // the sign-in page that keeps its fields. The button under the list gives
    // way to the list's address. No press is sent again.
    const ended = (attempt) => {
      if (attempt.address === words.finish) return location.replace(words.home);
      back();
      rest(attempt.form);
      const drawn = attempt.form.querySelector('button[type="submit"][name="go"]');
      const go = made("input");
      go.type = "hidden";
      go.name = "go";
      go.value = drawn ? drawn.value : "";
      attempt.form.append(go);
      attempt.form.submit();
    };

    const send = async (attempt) => {
      if (flight) return;
      flight = true;
      attempt.form.inert = true;
      attempt.form.setAttribute("aria-busy", "true");
      const got = await within(
        (async () => {
          const answer = await fetch(attempt.address, {
            method: "POST",
            body: attempt.body,
            credentials: "same-origin",
            redirect: "follow",
            headers: { Accept: "text/html" },
          });
          return { answer, text: await answer.text() };
        })(),
      );
      if (got && got.answer.redirected) {
        // The way to the list is followed only when it is this application's
        // list. One that names a save has to name this press's key.
        const answer = got.answer;
        const at = new URL(answer.url);
        const named = at.searchParams.get("saved");
        const list = at.origin === location.origin && at.pathname === words.home;
        if (list && (named === null || named === attempt.key)) {
          return location.replace(answer.url);
        }
      } else if (got) {
        const read = new DOMParser().parseFromString(got.text, "text/html");
        const drawn = read.querySelector(".check-in[data-kind]");
        if (CERTAIN.includes(got.answer.status) && drawn) return shown(drawn);
        if (got.answer.status === 401 && read.querySelector("form[data-check-in-kept]")) {
          return ended(attempt);
        }
      }
      rest(attempt.form);
      return unknown(attempt);
    };

    // Last, so that nothing stands between a press and a plain submit before
    // all of the above is in place. Only the four presses named on the page
    // are taken; every other stays the browser's own.
    root.querySelectorAll("form").forEach((form) => {
      form.addEventListener("submit", (event) => {
        const button = event.submitter;
        if (flight) return event.preventDefault();
        if (!button) return;
        const address = button.getAttribute("formaction") || form.getAttribute("action");
        if (![words.save, words.outcome, words.stop, words.finish].includes(address)) return;
        event.preventDefault();
        send(prepared(form, button, address));
      });
    });
  };

  week();
  // The list asks when it is shown, from the browser's own keeping too, and
  // when it comes back into view. On any other page this does nothing.
  window.addEventListener("pageshow", listBadge);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") listBadge();
  });
  const root = document.querySelector(".check-in[data-kind]");
  if (root) pages(root);
})();
