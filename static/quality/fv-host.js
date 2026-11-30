/* Production Suite host for the Pleated Filter 3D Viewer (Quality › 3D viewer, and the Operator Kiosk's 3D Model).
   The viewer was built to ask its host for two things: a "db" (its part library, collection "parts") and
   "downloads" (STL and Excel files). This gives it both: the part library is the suite's own database
   (/api/quality/fv/...), read by anyone on the plant network and saved only with the Quality settings permission;
   downloads are ordinary browser downloads. */
(function () {
  "use strict";
  var H = window.FV_HOST || {};
  var csrf = function () { var m = document.cookie.match(/csrftoken=([^;]+)/); return m ? m[1] : ""; };
  var docs = [], ver = null, subs = [], loaded = false, readyRes, lastRev = null, flagOpen = false, barMsg = "";
  var ready = new Promise(function (r) { readyRes = r; });
  var copy = function (o) { return JSON.parse(JSON.stringify(o)); };
  // a filter as the viewer sees it: its saved settings, with its asset database row (if any) laid over them
  var flat = function (d) { try { return window.__fvFlat ? window.__fvFlat(d) : undefined; } catch (e) { console.error(e); return undefined; } };
  var view = function (d) { var v = copy(d); try { return window.__fvMerge ? window.__fvMerge(v) : v; } catch (e) { console.error(e); return v; } };

  function snapFor(s) {
    var arr = docs.slice().sort(function (a, b) { return String(a.data[s.field] == null ? "" : a.data[s.field]).localeCompare(String(b.data[s.field] == null ? "" : b.data[s.field])); });
    return { metadata: { fromCache: false }, size: arr.length, empty: !arr.length,
             docs: arr.map(function (d) { return { id: d.id, exists: true, data: function () { var v = view(d.data); v._meta = d.meta || {}; return v; } }; }) };
  }
  function emit() { subs.forEach(function (s) { try { s.cb(snapFor(s)); } catch (e) { console.error(e); } }); }
  async function pull(force) {
    try {
      var r = await fetch("/api/quality/fv/parts" + (ver && !force ? "?v=" + encodeURIComponent(ver) : ""), { credentials: "same-origin", cache: "no-store" });
      var j = await r.json();
      if (!j.ok) throw new Error(j.error || "The part library can't be read.");
      if (!j.same) { docs = j.docs; ver = j.v; emit(); backfill(); }
      else if (!loaded) emit();
      loaded = true; readyRes();
    } catch (e) {
      subs.forEach(function (s) { if (s.err) s.err({ code: "unavailable", message: String(e.message || e) }); });
    }
  }
  // parts saved before the viewer sent flat rows (the Connector builder's "3D viewer part library"): fill them in once
  var filling = false;
  async function backfill() {
    if (filling || !H.canEdit || H.view || !window.__fvFlat) return;
    var rows = {}, n = 0;
    docs.forEach(function (d) { if (!d.flat) { var f = flat(d.data); if (f) { rows[d.id] = f; n++; } } });
    if (!n) return;
    filling = true;
    try {
      await fetch("/api/quality/fv/parts/flat", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() }, body: JSON.stringify({ rows: rows }) });
      docs.forEach(function (d) { if (rows[d.id]) d.flat = true; });
    } catch (e) { console.error(e); } finally { filling = false; }
  }
  async function post(path, body) {
    if (!H.canEdit) {
      var e0 = new Error(H.view ? "This screen is view only." : "Saving to the part library needs the Quality settings permission.");
      e0.code = "permission-denied"; throw e0;
    }
    var r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() }, body: JSON.stringify(body) });
    var j = await r.json().catch(function () { return { ok: false, error: "The server is not answering." }; });
    if (!j.ok) { var e = new Error(j.error || "Not saved."); e.code = r.status === 403 ? "permission-denied" : "failed"; throw e; }
    await pull(true);
    if (j.rev) { lastRev = j.rev; drawBar(); }
    return j;
  }
  function collection() {
    var api = {
      doc: function (id) {
        return {
          id: id,
          set: function (data) { return post("/api/quality/fv/parts/set", { id: id, data: data, flat: flat(data) }); },
          update: function (data) { var d = docs.find(function (x) { return x.id === id; }); var all = Object.assign({}, d ? d.data : {}, data); return post("/api/quality/fv/parts/set", { id: id, data: all, flat: flat(all) }); },
          delete: function () { return post("/api/quality/fv/parts/delete", { id: id }); },
          get: async function () { await ready; var d = docs.find(function (x) { return x.id === id; }); return { id: id, exists: !!d, data: function () { return d ? view(d.data) : undefined; } }; }
        };
      },
      orderBy: function (field) {
        return {
          onSnapshot: function (cb, err) {
            var s = { cb: cb, err: err, field: field || "part" }; subs.push(s);
            if (loaded) cb(snapFor(s));
            return function () { subs = subs.filter(function (x) { return x !== s; }); };
          },
          get: async function () { await ready; return snapFor({ field: field || "part" }); }
        };
      }
    };
    api.onSnapshot = function (cb, err) { return api.orderBy("part").onSnapshot(cb, err); };
    api.get = function () { return api.orderBy("part").get(); };
    return api;
  }
  /* The loaded filter's design revision and flag, on a small bar over the model. After a save that changed the
     design it asks for a note on the new revision. (Not on the kiosk's Part Info, which shows the model only.) */
  function curId() { try { return window.__fvLoaded ? window.__fvLoaded() : null; } catch (e) { return null; } }
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  async function call(path, body) {
    var r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() }, body: JSON.stringify(body) });
    return r.json().catch(function () { return { ok: false, error: "The server is not answering." }; });
  }
  var shownFor = null;
  function drawBar() {
    if (H.embed) return;
    var host = document.getElementById("canvasWrap");
    if (!host) return;
    var bar = document.getElementById("ps-bar");
    if (!bar) { bar = document.createElement("div"); bar.id = "ps-bar"; host.appendChild(bar); bar.addEventListener("click", onBar); }
    var id = curId(), d = id && docs.find(function (x) { return x.id === id; }), m = (d && d.meta) || {};
    shownFor = id;
    if (!d && !lastRev) { bar.hidden = true; return; }
    var h = "";
    if (d) {
      h += '<div class="ps-row"><span class="ps-rev" title="Design revision: goes up each time its design is saved changed">Rev ' + esc(m.rev || 0) + "</span>";
      if (m.flag) h += '<span class="ps-flag" title="Flagged by ' + esc(m.flagBy) + '">⚑ ' + esc(m.flagNote) + '</span>' + (H.canEdit ? '<button data-ps="clear">Clear flag</button>' : "");
      else if (!flagOpen) h += '<button data-ps="flag" title="Mark something on this filter that needs changing">⚑ Flag…</button>';
      h += '<a href="/quality/?tab=parts&amp;open=' + encodeURIComponent(id) + '" target="_top" title="Revision history and full details in the Filter catalog">History</a></div>';
      if (flagOpen && !m.flag) h += '<div class="ps-row"><input id="ps-fnote" maxlength="1000" placeholder="What needs changing?"><button data-ps="flagsave">Flag it</button><button data-ps="flagx">Cancel</button></div>';
    }
    if (lastRev && H.canEdit) h += '<div class="ps-row ps-new">Saved ' + esc(lastRev.part) + ' as <b>rev ' + esc(lastRev.rev) + "</b>: " + esc(lastRev.changes.slice(0, 3).join("; ")) + (lastRev.changes.length > 3 ? " …" : "") +
      '</div><div class="ps-row"><input id="ps-rnote" maxlength="1000" placeholder="Why it changed (revision note)"><button data-ps="note">Save note</button><button data-ps="notex" title="Skip the note">×</button></div>';
    if (barMsg) h += '<div class="ps-row ps-msg">' + esc(barMsg) + "</div>";
    bar.innerHTML = h; bar.hidden = !h;
    var f = document.getElementById(flagOpen ? "ps-fnote" : "ps-rnote"); if (f && (flagOpen || lastRev)) f.focus();
  }
  async function onBar(e) {
    var b = e.target.closest("[data-ps]"); if (!b) return;
    var a = b.getAttribute("data-ps"), id = curId(), j;
    barMsg = "";
    if (a === "flag") { flagOpen = true; }
    else if (a === "flagx") { flagOpen = false; }
    else if (a === "flagsave") {
      j = await call("/api/quality/fv/parts/flag", { id: id, on: 1, note: (document.getElementById("ps-fnote") || {}).value || "" });
      if (j.ok) { flagOpen = false; await pull(true); } else barMsg = j.error || "Not flagged.";
    } else if (a === "clear") {
      j = await call("/api/quality/fv/parts/flag", { id: id, on: 0 });
      if (j.ok) await pull(true); else barMsg = j.error || "Not cleared.";
    } else if (a === "note") {
      j = await call("/api/quality/fv/revisions/note", { id: lastRev.id, note: (document.getElementById("ps-rnote") || {}).value || "" });
      if (j.ok) { lastRev = null; barMsg = "Note saved."; } else barMsg = j.error || "Not saved.";
    } else if (a === "notex") { lastRev = null; }
    drawBar();
  }
  setInterval(function () { if (curId() !== shownFor && !flagOpen) drawBar(); }, 600);
  subs.push({ cb: function () { if (!flagOpen) drawBar(); }, field: "part" });

  var db = { collection: collection };
  var downloads = {
    save: async function (o) {
      var data = o.data, blob = data instanceof Blob ? data : new Blob([data], { type: o.type || "application/octet-stream" });
      var a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = o.filename || "download";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 4000);
      return { ok: true };
    }
  };
  window.claude = { use: function (cap) {
    if (cap === "db") return Promise.resolve(db);
    if (cap === "downloads") return Promise.resolve(downloads);
    return Promise.reject(new Error(cap + " isn't available here"));
  } };
  window.__fvHost = { ready: ready, reload: function () { return pull(true); } };
  pull(true);
  setInterval(function () { if (!document.hidden) pull(false); }, 6000);
})();
