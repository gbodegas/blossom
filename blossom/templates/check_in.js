// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Gerardo Bodegas Martinez
/*
  The homework check-in's script, loaded only on a check-in trial copy: on her
  week and on every page of the check-in. Each page works with this file
  absent, except that enrolling a device needs it: a browser's push
  subscription can only be made by a script.

  It decides nothing. Every rule is the server's, applied again to whatever a
  form sends, and every sentence and address used here is read from the page
  or from the server's answer.

  On her week it asks for the check-in's status when the page is shown and
  when it comes back into view, puts the check-in's card as the server draws
  it in place of the one on the page, and sets or clears the app's badge.

  On the picker it keeps the count under Next. On the update page it keeps a
  card's inputs the way one answer leaves them: the square and its opposite
  clear each other, so do the two turn-in rows, a second tap on a chosen
  turn-in answer goes back, and a card's own two presses work without a page
  load. Each of these leaves the form as a plain submit would send it.

  A save press is sent once, with the form's one-time key. While it is on its
  way the form takes no input. An answer that is this application's own is
  shown. The server's own answer that the sign-in ended, made before anything
  could be written, sends the form plainly to the address that only draws a
  page, whether it answers the save, a look at what was kept or a press to
  close the key. No answer in ten seconds, a broken connection or any other
  answer leaves the outcome not known: the page then only reads what was
  kept, or asks the server to close that key. The same key is never sent as a
  save again, and a request that got no answer is never taken as canceled. A
  key for a fresh save comes from the server.

  A page the browser shows again from its own keeping, whose day or version
  the record has moved past, sends its form the same plain way, so her
  answers are kept and compared with what stands.
*/
(() => {
  "use strict";
  const WAIT = 10000;
  const CERTAIN = [409, 422, 500];

  // Called without waiting: one that fails or never answers holds up nothing.
  const showBadge = async (count) => {
    try {
      if (count === 1 && navigator.setAppBadge) await navigator.setAppBadge(1);
      if (count === 0 && navigator.clearAppBadge) await navigator.clearAppBadge();
    } catch (error) {}
  };
  // A request's answer, or null when it fails or takes longer than the wait.
  const within = (asked) =>
    Promise.race([
      Promise.resolve(asked).catch(() => null),
      new Promise((done) => setTimeout(() => done(null), WAIT)),
    ]);
  const made = (tag, look, text) => {
    const element = document.createElement(tag);
    if (look) element.className = look;
    if (text) element.textContent = text;
    return element;
  };
  // Takes an element out of the page and puts it back where it was. What is
  // out of the page is not seen, not reached and not sent with its form.
  const places = new WeakMap();
  const fold = (element, away) => {
    if (!element) return;
    if (away && !places.has(element) && element.parentNode) {
      const place = document.createComment("");
      places.set(element, place);
      element.replaceWith(place);
    } else if (!away && places.has(element)) {
      const place = places.get(element);
      places.delete(element);
      if (place.parentNode) place.replaceWith(element);
    }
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
    const remindButton = document.getElementById("remind-me");
    const testButton = document.getElementById("send-test");
    const stopForm = document.getElementById("stop-reminders");

    const say = (text) => {
      if (said) said.textContent = text;
    };
    const standalone = () =>
      navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
    const canSubscribe = () => standalone() && Boolean(window.pushManager);
    const subscription = async () =>
      window.pushManager ? window.pushManager.getSubscription() : null;
    const hex = async (text) => {
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
      return Array.from(new Uint8Array(digest), (octet) => octet.toString(16).padStart(2, "0")).join("");
    };

    const refresh = async () => {
      try {
        const headers = {};
        const mine = await subscription();
        if (mine) headers["X-Check-In-Device"] = await hex(mine.endpoint);
        const answer = await fetch(place.dataset.status, { headers, credentials: "same-origin" });
        if (answer.status !== 200) return;
        const status = await answer.json();
        if (typeof status.block === "string") {
          const drawn = document.createElement("template");
          drawn.innerHTML = status.block;
          if (drawn.innerHTML !== place.innerHTML) place.innerHTML = status.block;
        }
        if (status.enrolled && !status.this_device && remindButton && testButton) {
          say(words.other);
          remindButton.hidden = false;
        }
        showBadge(status.badge);
      } catch (error) {
        // A refresh that fails leaves the badge and the card as they were.
      }
    };

    const post = async (address, body) => {
      try {
        const answer = await fetch(address, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: body ? JSON.stringify(body) : undefined,
        });
        const read = await answer.json();
        return { ok: answer.ok, said: read.said || words.failed };
      } catch (error) {
        return { ok: false, said: words.failed };
      }
    };
    const go = (address) => {
      if (location.pathname + location.search === address) location.reload();
      else location.assign(address + "#reminders");
    };

    const remind = async () => {
      if (!canSubscribe() || typeof Notification === "undefined") return say(words.homeScreen);
      if ((await Notification.requestPermission()) !== "granted") return say(words.denied);
      try {
        const text = words.publicKey.replace(/-/g, "+").replace(/_/g, "/");
        const key = Uint8Array.from(atob(text), (letter) => letter.charCodeAt(0));
        const subscribed = await window.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: key,
        });
        const given = subscribed.toJSON();
        const answer = await post(words.remind, {
          endpoint: given.endpoint,
          p256dh: given.keys.p256dh,
          auth: given.keys.auth,
        });
        say(answer.said);
        if (answer.ok) go(words.week);
      } catch (error) {
        say(words.failed);
      }
    };

    const stop = async (event) => {
      event.preventDefault();
      const answer = await post(words.stop);
      say(answer.said);
      if (!answer.ok) return;
      try {
        const mine = await subscription();
        if (mine) await mine.unsubscribe();
      } catch (error) {
        // The server has stopped; what this device could not undo ends with its next start.
      }
      showBadge(0);
      go(words.stopped);
    };

    if (remindButton) remindButton.addEventListener("click", remind);
    if (testButton) {
      testButton.addEventListener("click", async () => say((await post(words.test)).said));
    }
    if (stopForm) stopForm.addEventListener("submit", stop);
    if (said && said.textContent === words.homeScreen && canSubscribe()) {
      const denied = typeof Notification !== "undefined" && Notification.permission === "denied";
      say(denied ? words.denied : "");
    }
    // A page shown again, from the browser's own keeping too, asks before it looks current.
    window.addEventListener("pageshow", refresh);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") refresh();
    });
  };

  // The count under Next, from the counts the page carries.
  const picker = (form) => {
    const counts = JSON.parse(form.dataset.counts);
    const bar = form.querySelector(".check-in-bar");
    const boxes = Array.from(form.querySelectorAll('input[type="checkbox"][name^="p."]'));
    if (!bar || !boxes.length) return;
    let line = bar.querySelector(".count");
    const count = () => {
      const ticked = boxes.filter((box) => box.checked).length;
      const text = ticked ? counts[ticked - 1] : "";
      if (!text) {
        if (line) line.remove();
        line = null;
        return;
      }
      if (!line) {
        line = made("p", "count");
        line.setAttribute("role", "status");
        bar.append(line);
      }
      if (line.textContent !== text) line.textContent = text;
    };
    boxes.forEach((box) => box.addEventListener("change", count));
    count();
  };

  // One card of the update page. It answers what the card says as its inputs
  // stand, read the way the server reads them, for the list of her choices.
  const card = (section, form) => {
    const words = form.dataset;
    const one = (selector) => section.querySelector(selector);
    const all = (selector) => Array.from(section.querySelectorAll(selector));
    const box = one(".finished-box");
    const opposite = one('input[type="checkbox"][name^="n."]');
    const quick = all('input[type="radio"][name^="q."]');
    const more = all('input[type="radio"][name^="m."]');
    const over = one('input[type="hidden"][name^="h."]');
    const saved = over ? over.value : "";
    const savedDone = section.classList.contains("saved-done");
    const skip = one('button[name="go"][value^="skip."]');
    const undo = one('button[name="go"][value^="undo."]');
    const clear = one('button[name="go"][value^="clear."]');
    const savedUndo = one("button[form]");
    const first = one("label.finished");
    let step = one(".next-step");
    if (!box || !first) return null;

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

    const says = () => {
      const ticked = box.checked && !savedDone;
      const unticked = !box.checked && savedDone;
      const notFinished = Boolean(opposite && opposite.checked);
      let fast = chosen(quick);
      if (fast === saved || (!ticked && !savedDone)) fast = "";
      let slow = chosen(more);
      if (slow === saved) slow = "";
      return { ticked, unticked, notFinished, turnIn: fast || slow, from: fast ? quick : more };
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
      const changed = said.ticked || said.unticked || said.notFinished || said.turnIn !== "";
      fold(skip, changed);
      fold(savedUndo, changed);
      note(words.backToNotYet, said.unticked && !said.notFinished);
      note(words.offTheList, saved === words.toTurnIn && said.turnIn !== "");
      if (step) fold(step, said.turnIn !== words.toTurnIn);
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
        all('input[type="hidden"][name^="' + letter + '."]').forEach((mark) => mark.remove()),
      );
    // Each of the card's two presses stays a plain submit until its own work is done.
    if (undo) {
      undo.addEventListener("click", (event) => {
        unmark(["a", "t"]);
        box.checked = savedDone;
        if (opposite) opposite.checked = false;
        choose(quick, asSaved());
        choose(more, moreSaved);
        fold(step, true);
        step = null;
        all("p.problem").forEach((line) => line.remove());
        render();
        event.preventDefault();
      });
    }
    if (clear) {
      clear.addEventListener("click", (event) => {
        unmark(["t"]);
        choose(quick, "");
        choose(more, "");
        const typed = step && step.querySelector('input[type="text"]');
        if (typed) typed.value = "";
        render();
        event.preventDefault();
      });
    }
    render();

    return () => {
      const said = says();
      const answers = [];
      const label = (input) => {
        const text = input.closest("label").querySelector("span");
        return text ? text.textContent.trim() : "";
      };
      if (said.ticked) answers.push(label(box));
      if (said.notFinished) answers.push(label(opposite));
      else if (said.unticked) answers.push(words.notYet);
      if (said.turnIn) {
        const given = said.from.find((input) => input.checked);
        const asked = given.closest("fieldset").querySelector("legend span");
        answers.push(((asked ? asked.textContent.trim() + " " : "") + label(given)).trim());
      }
      const title = one("h2");
      return { title: title ? title.textContent.trim() : "", answers: answers.join(", ") };
    };
  };

  const pages = (root) => {
    const kind = root.dataset.kind;
    const states = root.querySelector("#check-in-states");
    let flight = false;
    let panel = null;

    const pickerForm = root.querySelector("form[data-counts]");
    if (pickerForm) picker(pickerForm);
    const choices = [];
    root.querySelectorAll("form .check-in-update").forEach((section) => {
      const told = card(section, section.closest("form"));
      if (told) choices.push(told);
    });

    // What one press would send, read before anything of the page is changed.
    const prepared = (form, button) => {
      const body = new URLSearchParams();
      new FormData(form).forEach((value, name) => {
        if (typeof value === "string") body.append(name, value);
      });
      body.append(button.name, button.value);
      const key = body.get("key");
      if (!key || !states.dataset.outcome || !states.dataset.stop) throw new Error("not ready");
      const listed = choices.length
        ? choices.map((told) => told()).filter((line) => line.answers)
        : [{ title: button.textContent.trim(), answers: "" }];
      return { form, button, body, key, address: button.getAttribute("formaction"), listed };
    };
    const rest = (form) => {
      flight = false;
      form.inert = false;
      form.removeAttribute("aria-busy");
    };
    const put = (next, attempt) => {
      const old = panel || attempt.form;
      if (old !== next) old.replaceWith(next);
      panel = next === attempt.form ? null : next;
      land(next);
    };
    const pressed = (text, look, work) => {
      const button = made("button", "check-in-button " + look, text);
      button.type = "button";
      let busy = false;
      button.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        try {
          await work();
        } finally {
          busy = false;
        }
      });
      return button;
    };
    const state = (name, attempt) => {
      const words = states.dataset;
      const next = made("section", "check-in-form");
      next.dataset.state = name;
      const heading = made("h1", name === "stopped" ? "sentence" : "", words[name]);
      heading.id = "check-in-title";
      heading.tabIndex = -1;
      const bar = made("div", "check-in-bar");
      next.append(heading);
      if (name === "unknown") {
        const list = made("ul", "check-in-rows");
        attempt.listed.forEach((line) => {
          const row = made("li", "check-in-row");
          const what = made("span", "what");
          what.append(made("span", "title", line.title));
          if (line.answers) what.append(made("span", "facts", line.answers));
          row.append(what);
          list.append(row);
        });
        const back = made("a", "check-in-button outlined", words.backToWeek);
        back.href = words.week;
        next.append(list);
        bar.append(pressed(words.checkAgain, "filled", () => check(attempt)), back);
      } else if (name === "checking") {
        bar.append(
          pressed(words.checkAgain, "outlined", () => check(attempt)),
          pressed(words.stopSave, "outlined", () => stop(attempt)),
        );
      } else {
        bar.append(
          pressed(words.makeChanges, "outlined", () => again(attempt, false)),
          pressed(words.save, "filled", () => again(attempt, true)),
        );
      }
      next.append(bar);
      put(next, attempt);
    };

    // What the server says of the attempt, asked or stopped with the attempt's
    // whole form: saved with the address of the receipt the server named for
    // it, stopped with a new key, not known, to be sent plainly for its page,
    // or null. Nothing here decides that a save happened or that nothing
    // changed. The server's own answer that the sign-in ended is told apart:
    // it asks who is there before any of its routes runs, so nothing was read
    // or written.
    const asked = async (address, options) => {
      const answer = await within(
        fetch(address, {
          credentials: "same-origin",
          headers: { Accept: "application/json" },
          ...options,
        }),
      );
      if (answer && !answer.redirected && answer.status === 401) {
        const gate = await within(answer.json());
        return gate && typeof gate.detail === "string" ? { outcome: "ended" } : null;
      }
      if (!answer || answer.redirected || answer.status !== 200) return null;
      const read = await within(answer.json());
      return read && typeof read.outcome === "string" ? read : null;
    };
    const settled = (attempt, read) => {
      if (read && (read.outcome === "ended" || read.outcome === "page")) {
        plainly(attempt);
        return true;
      }
      if (read && read.outcome === "saved" && typeof read.result === "string") {
        location.replace(read.result);
        return true;
      }
      if (read && read.outcome === "stopped") {
        stopped(attempt, typeof read.key === "string" ? read.key : "");
        return true;
      }
      return false;
    };
    const check = async (attempt) => {
      const read = await asked(states.dataset.outcome, { method: "POST", body: attempt.body });
      if (settled(attempt, read)) return;
      state(read && read.outcome === "not_known" ? "checking" : "unknown", attempt);
    };
    const stop = async (attempt) => {
      const read = await asked(states.dataset.stop, { method: "POST", body: attempt.body });
      if (!settled(attempt, read)) state("unknown", attempt);
    };
    // The form as it stands, sent by the browser itself to its own address,
    // the one that only draws a page, with the press that draws the same page.
    // It is never a save: a button's own address is not used.
    const plain = (form) => {
      const drawn = form.querySelector('button[type="submit"][name="go"]');
      const go = made("input");
      go.type = "hidden";
      go.name = "go";
      go.value = drawn ? drawn.value : "";
      form.append(go);
      form.submit();
    };
    const plainly = (attempt) => {
      put(attempt.form, attempt);
      plain(attempt.form);
    };
    // The form with every answer, back on the page under a key the server made.
    // With no such key the form asks the server for its page afresh.
    const fresh = (attempt, key) => {
      const field = attempt.form.querySelector('input[type="hidden"][name="key"]');
      if (!key || !field) {
        plainly(attempt);
        return false;
      }
      field.value = key;
      return true;
    };
    const stopped = (attempt, key) => {
      attempt.next = key;
      if (attempt.form.querySelector(".check-in-update") || kind === "refused") {
        state("stopped", attempt);
        return;
      }
      if (!fresh(attempt, key)) return;
      const heading = attempt.form.querySelector("#check-in-title");
      const line = made("p", "said", states.dataset.stoppedAlone);
      line.setAttribute("role", "alert");
      attempt.form.querySelectorAll("p.said").forEach((old) => old.remove());
      if (heading) heading.after(line);
      rest(attempt.form);
      put(attempt.form, attempt);
    };
    const again = async (attempt, save) => {
      if (!fresh(attempt, attempt.next)) return;
      if (!save) {
        rest(attempt.form);
        put(attempt.form, attempt);
        return;
      }
      put(attempt.form, attempt);
      await send(prepared(attempt.form, attempt.button));
    };

    const shown = (drawn) => {
      const next = document.adoptNode(drawn);
      root.replaceWith(next);
      pages(next);
      land(next);
    };
    const send = async (attempt) => {
      flight = true;
      attempt.form.inert = true;
      attempt.form.setAttribute("aria-busy", "true");
      const answer = await within(
        fetch(attempt.address, {
          method: "POST",
          body: attempt.body,
          credentials: "same-origin",
          redirect: "follow",
          headers: { Accept: "text/html" },
        }),
      );
      if (answer && answer.redirected) {
        // A redirect is the result only when it is this application's result
        // page and its address names this attempt: by the receipt's own key,
        // or beside it, where only the server puts it.
        const at = new URL(answer.url);
        const result =
          at.origin === location.origin &&
          at.pathname === states.dataset.result &&
          (at.searchParams.get("key") === attempt.key ||
            at.searchParams.get("attempt") === attempt.key);
        if (result) return location.replace(answer.url);
      } else if (answer && CERTAIN.includes(answer.status)) {
        const text = await within(answer.text());
        const drawn =
          typeof text === "string"
            ? new DOMParser().parseFromString(text, "text/html").querySelector(".check-in[data-kind]")
            : null;
        if (drawn && drawn.dataset.kind !== "dropped") return shown(drawn);
      } else if (answer && answer.status === 401) {
        // The sign-in ended. The server asks who is there before any of its
        // routes runs, so this status with the sign-in page that keeps the
        // form's fields means nothing was written. The key is not sent as a
        // save again: the browser sends the form to the address that only
        // draws, and the sign-in page it gets keeps the fields.
        const text = await within(answer.text());
        const asks =
          typeof text === "string"
            ? new DOMParser().parseFromString(text, "text/html").querySelector("form[data-check-in-kept]")
            : null;
        if (asks) return plainly(attempt);
      }
      return state("unknown", attempt);
    };

    // Shown again from the browser's own keeping, a page asks the server
    // before it looks current. One the record has moved past sends its form
    // plainly to the address that only draws, so her answers go with it and
    // the server compares them with what stands. A result, and a page with
    // no form, gives way to the check-in's own address.
    const current = async () => {
      if (flight || panel) return;
      const day = root.querySelector('input[type="hidden"][name="day"]');
      const version = root.querySelector('input[type="hidden"][name="version"]');
      if (!day || !version) {
        if (["result", "checking", "earlier"].includes(kind)) location.reload();
        return;
      }
      const held = document.activeElement;
      fold(root, true);
      const answer = await within(fetch(root.dataset.status, { credentials: "same-origin" }));
      const status = answer && answer.status === 200 ? await within(answer.json()) : null;
      const moved =
        status &&
        (status.day !== day.value ||
          String(status.version) !== version.value ||
          (kind === "question" && status.checked_in === true));
      fold(root, false);
      if (moved) {
        const form = kind === "result" ? null : day.closest("form");
        if (form) return plain(form);
        return location.replace(root.dataset.home);
      }
      if (held && root.contains(held)) held.focus();
    };
    if (root.dataset.status && root.dataset.home) {
      window.addEventListener("pageshow", (event) => {
        if (event.persisted && root.isConnected) current();
      });
    }

    // Last, so that nothing stands between a press and a plain submit before
    // all of the above is in place. A press this cannot prepare stays plain.
    if (!states) return;
    root.querySelectorAll("form").forEach((form) => {
      form.addEventListener("submit", (event) => {
        const button = event.submitter;
        if (flight) return event.preventDefault();
        if (!button || !button.hasAttribute("formaction")) return;
        let attempt;
        try {
          attempt = prepared(form, button);
        } catch (error) {
          return;
        }
        event.preventDefault();
        send(attempt);
      });
    });
  };

  week();
  const root = document.querySelector(".check-in[data-kind]");
  if (root) pages(root);
})();
