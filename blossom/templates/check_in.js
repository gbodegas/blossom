// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 Gerardo Bodegas Martinez
/*
  The homework check-in's part of her week, loaded only on a check-in trial
  copy. The page works with this file absent, except that enrolling a device
  needs it: a browser's push subscription can only be made by a script.

  It asks the server for the check-in's status when the page is shown and when
  it comes back into view, puts the check-in as the server draws it in place of
  the one on the page, and then sets or clears the app's badge from that same
  answer. Nothing waits for the badge, so a device that can't change it still
  gets the list. A refresh that fails changes nothing. Every sentence it shows
  is read from the page or from the server's answer.
*/
(() => {
  "use strict";
  const place = document.getElementById("todays-check-in");
  const reminders = document.getElementById("reminders");
  if (!place || !reminders) return;
  const words = reminders.dataset;
  const said = document.getElementById("reminders-said");
  const remindButton = document.getElementById("remind-me");
  const testButton = document.getElementById("send-test");
  const stopForm = document.getElementById("stop-reminders");
  const query = new URLSearchParams(location.search);
  const unfolded = query.get("check_in") === "open";
  // The page that answers a press says what the press did; the first refresh leaves it.
  let answering = ["changed", "added", "stale"].some((name) => query.has(name));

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
  const inUse = () => {
    const active = document.activeElement;
    const focused = active && place.contains(active) && active.closest("form");
    return Boolean(focused || place.querySelector("form[data-sent]"));
  };

  // Called without waiting: one that fails or never answers holds up nothing, and the badge
  // may be wrong until the next refresh.
  const showBadge = async (count) => {
    try {
      if (count === 1 && navigator.setAppBadge) await navigator.setAppBadge(1);
      if (count === 0 && navigator.clearAppBadge) await navigator.clearAppBadge();
    } catch (error) {}
  };

  const refresh = async () => {
    try {
      const headers = {};
      const mine = await subscription();
      if (mine) headers["X-Check-In-Device"] = await hex(mine.endpoint);
      const address = place.dataset.status + (unfolded ? "?unfolded=1" : "");
      const answer = await fetch(address, { headers, credentials: "same-origin" });
      if (answer.status !== 200) return;
      const status = await answer.json();
      if (!answering && !inUse()) place.innerHTML = status.block;
      answering = false;
      if (status.enrolled && !status.this_device && remindButton && testButton) {
        say(words.other);
        remindButton.hidden = false;
      }
      showBadge(status.badge);
    } catch (error) {
      // A refresh that fails leaves the badge and the check-in as they were.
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
      const made = await window.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: key,
      });
      const given = made.toJSON();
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
  place.addEventListener("submit", (event) => event.target.setAttribute("data-sent", ""));
  if (said && said.textContent === words.homeScreen && canSubscribe()) {
    const denied = typeof Notification !== "undefined" && Notification.permission === "denied";
    say(denied ? words.denied : "");
  }
  window.addEventListener("pageshow", refresh);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refresh();
  });
})();
