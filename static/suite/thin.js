/* Production Suite thin client.
 *
 * The server builds every screen as HTML and decides everything on it. This script only:
 *   - asks the server every few seconds whether anything changed, and if so lets the page's regions re-load
 *     themselves (htmx swaps in the server's new HTML; regions say what to load with hx-get);
 *   - never replaces a region while someone is typing in it (it is refreshed as soon as they leave it);
 *   - shows the server's messages (toasts) and its dialogs (modals);
 *   - ticks clocks and timers the server put on the page (data-since / data-clock), so seconds move between refreshes;
 *   - keeps wall screens awake.
 * There are no plant rules here: what a screen shows, when something is due and what a button does are all
 * decided on the server.
 */
"use strict";
(function () {
  const body = document.body;
  const $ = s => document.querySelector(s);
  htmx.config.allowEval = false;          // no inline JavaScript from attributes
  htmx.config.allowScriptTags = false;    // swapped HTML never runs scripts
  htmx.config.historyCacheSize = 0;
  htmx.config.defaultSwapStyle = "outerHTML";
  htmx.config.timeout = 20000;

  // ------------------------------------------------------------ server clock
  let offset = 0;  // server time minus this screen's time
  function setNow(ms) { if (ms) offset = +ms - Date.now(); }
  setNow(body.dataset.now);
  const now = () => Date.now() + offset;

  // ------------------------------------------------------------ CSRF for every request htmx makes
  function csrf() { const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ""; }
  body.addEventListener("htmx:configRequest", e => { e.detail.headers["X-CSRFToken"] = csrf(); });
  // a field inside a dialog's form that sends itself (a reason picked on one row of the stops table) sends its own
  // value: htmx also sends every field of the dialog's form, and when several rows share the name the form's copies win
  body.addEventListener("htmx:configRequest", e => {
    const el = e.detail.elt;
    if (el && el.name && !el.name.includes(":") && el.matches("select,input:not([type=checkbox]):not([type=radio]):not([type=file]),textarea") && el.form) e.detail.parameters[el.name] = el.value;
  });

  // ------------------------------------------------------------ "has anything changed?"
  const watchUrl = body.dataset.watch;               // e.g. /thin/watch?scope=data
  const every = +(body.dataset.every || 3000);
  let data = null, config = null, online = true, timer = null;
  function setOnline(ok) {
    if (ok === online) return;
    online = ok;
    if (ok) htmx.trigger(body, "suite:changed");   // connected again: parts of the page that failed to load meanwhile load now
    body.classList.toggle("offline", !ok);
    htmx.trigger(body, "suite:online", { ok });
  }
  // One check at a time, given up after 10 seconds: a tablet or phone that slept (or changed access point) can leave a
  // request that never gets an answer, and the screen would then say Server offline until someone refreshed it.
  let asking = null;
  async function watch() {
    clearTimeout(timer);
    if (asking) asking.abort();
    const mine = asking = new AbortController(), limit = setTimeout(() => mine.abort(), 10000);
    try {
      const r = await fetch(watchUrl, { cache: "no-store", credentials: "same-origin", signal: mine.signal });
      if (r.status === 401) { location.reload(); return; }
      apply(await r.json());
    } catch (e) { if (asking === mine) setOnline(false); }
    clearTimeout(limit);
    if (asking !== mine) return;   // a newer check has taken over
    asking = null;
    timer = setTimeout(watch, every);
  }
  // Live updates (Admin › Network, off by default): the server sends a change the moment it happens; asking every
  // few seconds stays as the fallback whenever the stream isn't there.
  // a settings change and a data change in the same check each tell the regions (one listening only for data changes
  // would otherwise wait a whole extra check)
  function apply(j) {
    setOnline(true); setNow(j.now);
    if (config !== null && j.config !== config) htmx.trigger(body, "suite:config");
    if (data !== null && j.data !== data) htmx.trigger(body, "suite:changed");
    data = j.data; config = j.config;
  }
  let es = null;
  function stream() {
    if (!watchUrl || body.dataset.sse !== "1" || !window.EventSource) return false;
    try { es = new EventSource(watchUrl.replace("/thin/watch", "/thin/events")); } catch (e) { return false; }
    let opened = false;
    es.onmessage = ev => { opened = true; clearTimeout(timer); try { apply(JSON.parse(ev.data)); } catch (e) {} timer = setTimeout(watch, 60000); };
    es.onerror = () => { if (!opened || es.readyState === 2) { es.close(); es = null; watch(); } };   // off, or gone: back to asking
    return true;
  }
  if (watchUrl && !stream()) watch();
  // back on the screen, or back on the network: ask now, and show what changed meanwhile
  const back = () => { if (!watchUrl || document.visibilityState === "hidden") return; if (es) { es.close(); es = null; } if (!stream()) watch(); };
  document.addEventListener("visibilitychange", back);
  window.addEventListener("pageshow", e => { if (e.persisted) back(); });
  window.addEventListener("online", back);
  // after any action of this screen, refresh straight away instead of waiting for the next check
  body.addEventListener("suite:changed-now", () => { data = null; htmx.trigger(body, "suite:changed"); watch(); });

  const held = new Set();
  // ------------------------------------------------------------ the person's own actions come first
  // While a button or form of this screen is waiting for the server, automatic refreshes wait too: a refresh
  // replacing the dialog would make the browser drop the answer to the button that was pressed.
  let busy = 0, saves = 0;   // saves: how many this screen has sent (a refresh asked for before the last one is out of date)
  const auto = e => { const t = e.detail && e.detail.requestConfig && e.detail.requestConfig.triggeringEvent; return !!(t && t.type && t.type.startsWith("suite:")); };
  body.addEventListener("htmx:beforeRequest", e => {
    if (auto(e)) { if (busy) { e.preventDefault(); held.add("busy"); } else e.detail.xhr._saves = saves; return; }
    if ((e.detail.requestConfig.verb || "get") === "get") return;
    busy++; saves++;
    // counted on the request itself: the button that sent it may be gone from the page by the time it finishes
    e.detail.xhr.addEventListener("loadend", () => {
      busy = Math.max(0, busy - 1);
      if (!busy && held.has("busy")) { held.delete("busy"); setTimeout(() => htmx.trigger(body, "suite:changed"), 0); }
    });
  });

  // ------------------------------------------------------------ don't swap a region under someone's fingers
  const typing = el => el && el.matches && el.matches("input:not([type=checkbox]):not([type=radio]):not([type=file]),textarea,select");
  body.addEventListener("htmx:beforeSwap", e => {
    const t = e.detail.target, a = document.activeElement;
    if (auto(e) && (busy || (t && typing(a) && t.contains(a)) || (t && (t.matches("form[data-dirty],[data-hold]") || t.querySelector("form[data-dirty],[data-hold]"))))) {
      e.detail.shouldSwap = false;
      held.add(t.id || t);
      return;
    }
    // asked for before a save this screen has made since: it may show the old value, so ask again instead of showing it
    if (auto(e) && e.detail.xhr._saves !== saves) {
      e.detail.shouldSwap = false;
      setTimeout(() => htmx.trigger(body, "suite:changed"), 0);
      return;
    }
    // the answer to a field saved a moment ago, while someone is already typing in another field of the part it would
    // replace: leave their typing alone; the part is refreshed once they leave the field
    const by = e.detail.requestConfig && e.detail.requestConfig.elt;
    if (!auto(e) && by && by !== a && by.matches && by.matches("input,select,textarea") && t && t.contains(a) && typing(a)
        && !t.closest("#modal") && !t.matches("[data-hold]") && !t.querySelector("form[data-dirty],[data-hold]")) {
      e.detail.shouldSwap = false;
      held.add(t.id || t);
    }
  });
  // a form someone has typed into but not sent yet, or a panel showing a result someone asked for ([data-hold]: a test,
  // a new key, an open editor), is never replaced by an automatic refresh
  document.addEventListener("input", e => { const f = e.target.closest && e.target.closest("form"); if (f && !f.hasAttribute("data-autosave")) f.dataset.dirty = "1"; });
  // a form the server took (not one it refused) has nothing unsaved any more, so refreshes may replace it again
  body.addEventListener("htmx:afterRequest", e => {
    const d = e.detail, f = d.elt && d.elt.closest && d.elt.closest("form");
    if (!f || !d.successful || (d.requestConfig && d.requestConfig.verb === "get")) return;
    if (/"kind":\s*"bad"/.test(d.xhr.getResponseHeader("HX-Trigger") || "")) return;
    // refused with the reason in the dialog's own error line: what was typed and ticked stays, with the reason
    if (/\.err$/.test(d.xhr.getResponseHeader("HX-Retarget") || "")) return;
    delete f.dataset.dirty;
    if (f.matches("[data-reset]")) f.reset();
  });
  document.addEventListener("focusout", () => setTimeout(() => {
    if (!held.size || typing(document.activeElement)) return;
    held.clear();
    htmx.trigger(body, "suite:changed");
  }, 0));

  // ------------------------------------------------------------ a page shoved sideways goes back
  // (a phone browser can scroll a box sideways to show a field near the edge, and it can't be swiped back)
  const unshove = () => {
    for (const el of [document.scrollingElement, ...document.querySelectorAll(".mbody, .view, .sv")]) {
      if (el && el.scrollLeft && !el.closest(".tblwrap")) el.scrollLeft = 0;
    }
  };
  body.addEventListener("htmx:afterSettle", unshove);
  window.addEventListener("orientationchange", () => setTimeout(unshove, 300));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) unshove(); });

  // ------------------------------------------------------------ offline and errors
  body.addEventListener("htmx:sendError", () => { setOnline(false); toast("The server is not answering. Check the network and try again.", "bad"); });
  body.addEventListener("htmx:responseError", e => {
    if (e.detail.xhr.status === 401) { location.reload(); return; }
    toast("The server hit an error and nothing was changed. Try again; if it keeps happening, tell the shift lead.", "bad");
  });

  // ------------------------------------------------------------ messages from the server (HX-Trigger: {"suite:toast": ...})
  function toast(msg, kind) {
    if (!msg) return;
    let t = $(".toast");
    if (!t) { t = document.createElement("div"); t.className = "toast"; t.setAttribute("role", "status"); body.appendChild(t); }
    t.textContent = msg; t.className = "toast show " + (kind || "");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), kind === "bad" ? 6000 : 3200);
  }
  body.addEventListener("suite:toast", e => { const d = e.detail || {}; toast(d.value || d.text || d.msg, d.kind); });

  // ------------------------------------------------------------ dialogs: the server sends the HTML into #modal
  const modal = () => $("#modal");
  function openModal() { const m = modal(); if (!m || !m.innerHTML.trim()) { closeModal(); return; } m.hidden = false; const f = m.querySelector("[autofocus]"); if (f) setTimeout(() => f.focus(), 30); }
  function closeModal() { const m = modal(); if (!m) return; m.hidden = true; m.innerHTML = ""; }
  body.addEventListener("htmx:afterSwap", e => {
    const t = e.detail.target;
    if (t && t.id === "modal") openModal();
    // a dialog's error line sits at the end of its body: bring it into view, or a long dialog shows nothing happening
    else if (t && t.matches && t.matches("#modal .err") && t.textContent.trim()) t.scrollIntoView({ block: "center" });
    tick();
  });
  body.addEventListener("suite:closeModal", closeModal);
  // a dialog button marked data-close-after closes its dialog once the server has accepted it
  body.addEventListener("htmx:afterRequest", e => { const el = e.detail.elt; if (el && el.hasAttribute && el.hasAttribute("data-close-after") && e.detail.successful) closeModal(); });
  document.addEventListener("click", e => {
    if (e.target.closest("[data-close]")) { e.preventDefault(); closeModal(); }
    else if (e.target.id === "modal") outside();
  });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && modal() && !modal().hidden) outside(); });
  // a tap beside the dialog or Esc closes it, unless something was typed into it: then only Close throws that away
  function outside() {
    const m = modal();
    if (m && m.querySelector("form[data-dirty]")) toast("Tap Close to leave without saving what you entered.");
    else closeModal();
  }

  // ------------------------------------------------------------ a part the server marked "open this dialog" (only if none is open)
  body.addEventListener("htmx:afterSettle", () => {
    const o = document.querySelector("[data-open-modal]");
    if (!o) return;
    const url = o.dataset.openModal; o.removeAttribute("data-open-modal");
    if (modal() && modal().hidden) htmx.ajax("GET", url, { target: "#modal", swap: "innerHTML" });
  });
  // the server's verdict on a field as it is typed (e.g. a QC measurement in or out of tolerance)
  body.addEventListener("suite:mark", e => {
    const d = e.detail || {}, el = d.id && document.getElementById(d.id);
    if (el) { el.classList.remove("in", "out"); if (d.cls) el.classList.add(d.cls); }
  });
  // a part of the page sent again (e.g. a Test connection result) keeps the page where it was and the focus on the
  // button that was pressed: the browser otherwise loses its place when a block above or around it is swapped
  let keep = null;
  const scroller = el => { for (let x = el; x && x !== document.body; x = x.parentElement) { const st = getComputedStyle(x).overflowY; if ((st === "auto" || st === "scroll") && x.scrollHeight > x.clientHeight) return x; } return document.scrollingElement; };
  const sameIn = (root, el) => {   // the same control in the new copy: by id, else by name/action within the same form group
    if (!el || el === document.body) return null;
    if (el.id) return document.getElementById(el.id);
    const f = el.closest("form"), g = f && f.querySelector("input[name=group]");
    const scope = g ? [...root.querySelectorAll("form")].find(x => { const y = x.querySelector("input[name=group]"); return y && y.value === g.value; }) : root;
    if (!scope) return null;
    const sel = el.name ? `${el.tagName}[name="${CSS.escape(el.name)}"]` : el.getAttribute("hx-post") ? `${el.tagName}[hx-post="${CSS.escape(el.getAttribute("hx-post"))}"]` : null;
    const all = sel ? [...scope.querySelectorAll(sel)] : [];
    return all.find(x => (x.textContent || "").trim() === (el.textContent || "").trim()) || all[0] || null;
  };
  body.addEventListener("htmx:beforeSwap", e => {
    const t = e.detail.target;
    if (!e.detail.shouldSwap || !t || t.id === "modal" || t.id === "main" || t === document.body) { keep = null; return; }
    const sc = scroller(t);
    keep = { sc, top: sc.scrollTop, el: document.activeElement && t.contains(document.activeElement) ? document.activeElement : e.detail.requestConfig && e.detail.requestConfig.elt };
  });
  body.addEventListener("htmx:afterSettle", () => {
    if (!keep) return;
    const k = keep; keep = null;
    k.sc.scrollTop = k.top;
    // someone is already in another field (they went on while the last one was saving): the cursor stays there, or
    // what they type next would land in a different box
    const a = document.activeElement;
    if (a !== k.el && typing(a)) return;
    const again = k.el && k.el.isConnected ? k.el : sameIn(document, k.el);
    if (again && again.focus) again.focus({ preventScroll: true });
  });
  // keep a scrolled strip (e.g. the schedule timeline) where it was when the server sends it again
  const scrolls = {};
  body.addEventListener("htmx:beforeSwap", () => document.querySelectorAll("[data-keep-scroll]").forEach(el => { scrolls[el.dataset.keepScroll] = el.scrollLeft; }));
  body.addEventListener("htmx:afterSettle", () => document.querySelectorAll("[data-keep-scroll]").forEach(el => {
    const k = el.dataset.keepScroll;
    el.scrollLeft = k in scrolls ? scrolls[k] : +(el.dataset.scrollTo || 0);
  }));
  // "Copy" buttons: copy the text the server put on the page (plain http pages have no clipboard API, so fall back)
  document.addEventListener("click", e => {
    const b = e.target.closest && e.target.closest("[data-copy]");
    if (!b) return;
    const el = document.querySelector(b.dataset.copy); if (!el) return;
    const text = el.value !== undefined && el.tagName !== "PRE" ? el.value : el.textContent;
    const done = ok => toast(ok ? "Copied" : "Select the text and copy it", ok ? "" : "bad");
    if (navigator.clipboard && window.isSecureContext) { navigator.clipboard.writeText(text).then(() => done(true), () => done(legacyCopy(text))); }
    else done(legacyCopy(text));
  });
  function legacyCopy(text) {
    const ta = document.createElement("textarea"); ta.value = text; ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0";
    document.body.appendChild(ta); ta.select(); ta.setSelectionRange(0, text.length);
    let ok = false; try { ok = document.execCommand("copy"); } catch (x) { ok = false; }
    ta.remove(); return ok;
  }
  // show how many pictures (files) are picked in a form, before it is sent
  document.addEventListener("change", e => {
    const f = e.target.closest && e.target.closest("form");
    if (!f || e.target.type !== "file") return;
    const n = [...f.querySelectorAll("input[type=file]")].reduce((a, i) => a + (i.files ? i.files.length : 0), 0);
    f.querySelectorAll("[data-files-note]").forEach(el => { el.textContent = n ? `${n} picture${n > 1 ? "s" : ""} ready to send.` : el.dataset.filesNote; });
  });
  // keep a shift lead's session alive while they use the screen
  let pinged = 0;
  ["pointerdown", "keydown"].forEach(ev => document.addEventListener(ev, () => {
    if (body.dataset.ping && Date.now() - pinged > 30000) { pinged = Date.now(); fetch(body.dataset.ping, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf() } }).catch(() => {}); }
  }, true));

  // ------------------------------------------------------------ clocks and timers the server placed on the page
  const pad = n => String(n).padStart(2, "0");
  // clocks show plant time (the server's zone), whatever zone this screen's computer is set to
  let hm = null;
  try { hm = new Intl.DateTimeFormat("en-US", { timeZone: body.dataset.tz || undefined, hour: "numeric", minute: "2-digit", hour12: true }); }
  catch (e) { hm = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", hour12: true }); }
  function fmt(ms, how) {
    if (how === "clock") {
      const p = {}; hm.formatToParts(new Date(ms)).forEach(x => { p[x.type] = x.value; });
      return `${p.hour}:${p.minute}<small> ${(p.dayPeriod || "").toLowerCase()}</small>`;
    }
    const s = Math.max(0, Math.floor(ms / 1000));
    return `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`;
  }
  function tick() {
    const t = now();
    document.querySelectorAll("[data-clock]").forEach(el => { el.innerHTML = fmt(t, "clock"); });
    document.querySelectorAll("[data-since]").forEach(el => { el.textContent = fmt(t - +el.dataset.since, "timer"); });
  }
  setInterval(tick, 1000); tick();
  // milliseconds since a moment (the kiosk banner: since the last machine data pull)
  function tickMs() {
    const t = now();
    document.querySelectorAll("[data-ms-since]").forEach(el => {
      const s = Math.max(0, Math.round((t - +el.dataset.msSince) / 1000));
      el.textContent = (el.dataset.label || "") + (s < 120 ? s + " s ago" : Math.round(s / 60) + " min ago");
      el.classList.toggle("stale", s > 150);
    });
  }
  setInterval(tickMs, 1000); tickMs();

  // ------------------------------------------------------------ wall screens stay awake where the browser allows it
  if (body.dataset.awake && navigator.wakeLock) {
    const wake = () => navigator.wakeLock.request("screen").catch(() => {});
    wake(); document.addEventListener("visibilitychange", () => { if (!document.hidden) wake(); });
  }

  window.Suite = { toast, closeModal, now, state: () => ({ busy, held: [...held] }) };
})();
