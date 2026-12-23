/* Quality › Filter catalog: every filter in the 3D viewer's part library, searched, filtered and sorted here, with
   one filter's full details (specifications, tolerances, information sheet, 3D model, flag and design revisions) in
   the panel beside the list. The data is in the page (quality/views.py catalog()); flags and revision notes save to
   /api/quality/fv/... */
(function () {
  "use strict";
  var root = document.getElementById("fc");
  if (!root) return;
  var ALL = JSON.parse(document.getElementById("fc-data").textContent || "[]");
  var canEdit = root.dataset.canEdit === "1";
  var PLAN = [["pieces", "Pieces"], ["s2", "Stage 2 /hr"], ["mask", "Mask qty"], ["s3", "Stage 3 (A&amp;C) /hr"]];
  var LINES = JSON.parse((document.getElementById("fc-lines") || {}).textContent || "[]");   // [[line, speed unit]]
  var $ = function (id) { return document.getElementById(id); };
  var esc = function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };
  var csrf = function () { var m = document.cookie.match(/csrftoken=([^;]+)/); return m ? m[1] : ""; };
  // a saved time shown in plant time (the top bar's clock carries the plant's time zone), not this screen's own zone
  var TZ = (document.querySelector("[data-clock]") || { dataset: {} }).dataset.tz;
  var when = function (v) { var d = new Date(v); try { return d.toLocaleString(undefined, { timeZone: TZ || undefined }); } catch (e) { return d.toLocaleString(); } };
  var n1 = function (v) { return v == null || v === "" ? "—" : (Math.round(Number(v) * 10) / 10).toString(); };
  var STATUS = { complete: ["ok", "✓", "Complete"], review: ["warning", "!", "Needs review"], incomplete: ["na", "?", "Incomplete"] };
  var badge = function (kind, icon, text) { return '<span class="sbadge sbadge-' + kind + '"><i aria-hidden="true">' + icon + "</i>" + esc(text) + "</span>"; };
  var statusBadge = function (r) { var s = STATUS[r.status]; return badge(s[0], s[1], s[2]); };

  // columns: key, heading, value for sorting, numeric
  var COLS = [
    ["part", "Part / customer", function (r) { return r.part; }],
    ["media", "Media", function (r) { return r.media; }],
    ["pleats", "Pleats", function (r) { return r.pleats; }, true],
    ["dims", "L × W × H (mm)", function (r) { return r.len; }, true],
    ["ph", "Pleat ht", function (r) { return r.ph; }, true],
    ["sb", "Side band", function (r) { return r.sides ? r.sb : -1; }, true],
    ["features", "Features", function (r) { return r.features.length; }, true],
    ["rev", "Rev", function (r) { return r.rev; }, true],
    ["status", "Status", function (r) { return (r.flag ? "0" : "1") + { incomplete: "0", review: "1", complete: "2" }[r.status]; }]
  ];
  var st = { q: "", media: "", feat: "", chip: "all", sort: "part", dir: 1, sel: null, tab: "spec" };

  // search: words match part, customer, media, features, glue, screw, helix, flag note; key>value compares a size
  var KEYS = { pleats: "pleats", pleat: "pleats", pc: "pleats", ph: "ph", height: "hgt", hgt: "hgt", h: "hgt", length: "len", len: "len", l: "len",
               width: "wid", wid: "wid", w: "wid", sb: "sb", side: "sb", band: "sb", rev: "rev" };
  function parse(q) {
    var conds = [], words = [];
    (q.match(/"[^"]*"|\S+/g) || []).forEach(function (t) {
      var m = t.match(/^([a-z]+)(>=|<=|>|<|:|=)(-?[\d.]+)(?:-([\d.]+))?$/i);
      if (m && KEYS[m[1].toLowerCase()]) { conds.push({ k: KEYS[m[1].toLowerCase()], op: m[2], a: +m[3], b: m[4] != null ? +m[4] : null }); return; }
      words.push(t.replace(/"/g, "").toLowerCase());
    });
    return { conds: conds, words: words };
  }
  function hay(r) {
    return [r.part, r.base, r.oe, r.media, r.glue, r.screw, r.helix, r.features.join(" "), r.flag ? "flagged " + r.flagNote : "", r.needs.length ? "needs review" : ""]
      .join(" ").toLowerCase();
  }
  function test(c, v) {
    if (v == null) return false;
    if (c.b != null) return v >= c.a && v <= c.b;
    return c.op === ">" ? v > c.a : c.op === "<" ? v < c.a : c.op === ">=" ? v >= c.a : c.op === "<=" ? v <= c.a : Math.abs(v - c.a) < 0.05;
  }
  function matches(r, p) {
    if (st.media && r.media !== st.media) return false;
    if (st.feat && !r.features.some(function (f) { return f.split(" ×")[0] === st.feat; })) return false;
    if (st.chip === "flagged" ? !r.flag : st.chip !== "all" && r.status !== st.chip) return false;
    var h = hay(r);
    return p.words.every(function (w) { return h.indexOf(w) >= 0; }) && p.conds.every(function (c) { return test(c, r[c.k]); });
  }
  function list() {
    var p = parse(st.q), col = COLS.filter(function (c) { return c[0] === st.sort; })[0];
    return ALL.filter(function (r) { return matches(r, p); }).sort(function (a, b) {
      var x = col[2](a), y = col[2](b);
      if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;
      return (col[3] ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true })) * st.dir || a.part.localeCompare(b.part);
    });
  }

  function chips() {
    var c = { all: ALL.length, complete: 0, review: 0, incomplete: 0, flagged: 0 };
    ALL.forEach(function (r) { c[r.status]++; if (r.flag) c.flagged++; });
    var def = [["all", "All filters", ""], ["complete", "Complete", "ok"], ["review", "Needs review", "warn"], ["incomplete", "Incomplete", "idle"], ["flagged", "Flagged", "flag"]];
    $("fc-chips").innerHTML = def.map(function (d) {
      return '<button type="button" class="fc-chip ' + d[2] + '" data-chip="' + d[0] + '" aria-pressed="' + (st.chip === d[0]) + '"><b>' + c[d[0]] + "</b><span>" + d[1] + "</span></button>";
    }).join("");
  }
  function head() {
    $("fc-th").innerHTML = COLS.map(function (c) {
      var on = st.sort === c[0];
      return '<th class="' + (c[3] ? "n" : "") + '" aria-sort="' + (on ? (st.dir > 0 ? "ascending" : "descending") : "none") + '"><button type="button" class="fc-sort" data-sort="' + c[0] + '">' +
        esc(c[1]) + (on ? (st.dir > 0 ? " ▲" : " ▼") : "") + "</button></th>";
    }).join("");
  }
  function rows() {
    var L = list();
    $("fc-count").textContent = "Showing " + L.length + " of " + ALL.length;
    $("fc-rows").innerHTML = L.length ? L.map(function (r) {
      return '<tr tabindex="0" data-id="' + esc(r.id) + '" class="' + (st.sel === r.id ? "on" : "") + '">' +
        '<td><b>' + esc(r.part) + "</b>" + (r.flag ? ' <span class="fc-flagmark" title="' + esc(r.flagNote) + '">⚑</span>' : "") + '<br><span class="muted">' + esc(r.oe || r.base || "—") + "</span></td>" +
        "<td>" + esc(r.media || "—") + '</td><td class="n num">' + (r.pleats == null ? "—" : Math.round(r.pleats)) + "</td>" +
        '<td class="n num">' + n1(r.len) + " × " + n1(r.wid) + '<br><span class="muted">H ' + n1(r.hgt) + "</span></td>" +
        '<td class="n num">' + n1(r.ph) + '</td><td class="n num">' + (r.sides ? n1(r.sb) : '<span class="muted">none</span>') + "</td>" +
        "<td>" + (r.features.length ? '<div class="fc-feats">' + r.features.map(function (f) { return '<span class="fc-tag">' + esc(f) + "</span>"; }).join("") + "</div>" : '<span class="muted">—</span>') + "</td>" +
        '<td class="n num">' + r.rev + "</td><td>" + statusBadge(r) + "</td></tr>";
    }).join("") : '<tr><td colspan="' + COLS.length + '" class="empty">' + (ALL.length
      ? "<b>No filter matches.</b><br>Clear the search or pick another filter above."   // a search or filter left nothing
      : "<b>No filters in the library yet.</b><br>Filters are added in the 3D viewer: model one there, or import a batch from Excel, and it shows here with its sizes, features and revisions.") + "</td></tr>";
    $("fc-csv").disabled = !L.length;
  }

  // Download CSV: exactly the rows showing (the search, filters and sort as they are), as on screen
  function csv() {
    var mm = function (v) { return v == null || isNaN(v) ? "" : Math.round(v * 10) / 10; };   // one decimal, as on screen
    var L = list(), q = function (v) { v = v == null ? "" : String(v); return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; };
    var head = ["Part", "Customer part", "Media", "Pleats", "Length (mm)", "Width (mm)", "Height (mm)", "Pleat height (mm)", "Side band (mm)", "Features", "Rev", "Status", "Flag"];
    var out = [head.join(",")].concat(L.map(function (r) {
      return [r.part, r.oe || r.base || "", r.media || "", r.pleats == null ? "" : Math.round(r.pleats), mm(r.len), mm(r.wid), mm(r.hgt), mm(r.ph), r.sides ? mm(r.sb) : "",
              r.features.join("; "), r.rev, r.status, r.flag ? (r.flagNote || "flagged") : ""].map(q).join(",");
    }));
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([out.join("\r\n")], { type: "text/csv" }));
    a.download = "filter-catalog.csv"; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  }

  // ---- the panel: one filter
  function kv(pairs) {
    var p = pairs.filter(function (x) { return x[1] != null && x[1] !== ""; });
    return p.length ? '<dl class="fc-kv">' + p.map(function (x) { return "<dt>" + esc(x[0]) + "</dt><dd>" + esc(x[1]) + "</dd>"; }).join("") + "</dl>" : '<p class="muted">Nothing on file.</p>';
  }
  function panel() {
    var r = ALL.filter(function (x) { return x.id === st.sel; })[0], P = $("fc-panel");
    if (!r) { P.innerHTML = '<p class="muted">Pick a filter to see its specifications, tolerances, information sheet, 3D model and revisions.</p>'; return; }
    var tabs = [["spec", "Specifications"], ["tol", "Tolerances"], ["info", "Info sheet"], ["3d", "3D"], ["rev", "Revisions"]];
    var h = '<div class="fc-ph"><div><h3>' + esc(r.part) + '</h3><span class="muted">' + esc([r.oe, r.media].filter(Boolean).join(" · ") || "—") + "</span></div>" +
      '<button type="button" class="btn ghost sm" data-close aria-label="Close details">✕</button></div>' +
      '<div class="fc-badges">' + statusBadge(r) + ' <span class="fc-rev">Rev ' + r.rev + "</span>" + (r.flag ? " " + badge("warning", "⚑", "Flagged") : "") + "</div>";
    if (r.needs.length) h += '<p class="fc-note warn">To review: ' + esc(r.needs.join(", ")) + "</p>";
    if (r.flag) h += '<div class="fc-flag"><b>⚑ ' + esc(r.flagNote) + '</b><span class="muted">' + esc(r.flagBy) + (r.flagAt ? " · " + when(r.flagAt) : "") + "</span>" +
      (canEdit ? '<button type="button" class="btn sm" data-unflag>Clear flag (it\'s been changed)</button>' : "") + "</div>";
    else h += '<details class="fc-flagform" id="fc-ff"><summary>⚑ Flag something to change</summary><textarea id="fc-fnote" maxlength="1000" rows="2" placeholder="What needs changing? e.g. pleat height should be 21 per the new drawing"></textarea><button type="button" class="btn sm" data-flag>Flag it</button></details>';
    h += '<nav class="fc-tabs" role="tablist">' + tabs.map(function (t) { return '<button type="button" role="tab" data-tab="' + t[0] + '" aria-selected="' + (st.tab === t[0]) + '">' + t[1] + "</button>"; }).join("") + "</nav><div class=\"fc-tab\">";
    if (st.tab === "spec") {
      h += '<div class="fc-dims">' + [["Length", r.len], ["Width", r.wid], ["Height", r.hgt]].map(function (x) { return "<div><span>" + x[0] + "</span><b>" + n1(x[1]) + " mm</b></div>"; }).join("") + "</div>" +
        "<h4>Construction</h4>" + kv([["Pleats", r.pleats == null ? null : Math.round(r.pleats)], ["Pleat height", r.ph == null ? null : n1(r.ph) + " mm"],
          ["Side band", r.sides ? (r.sb == null ? null : n1(r.sb) + " mm") : "none"], ["Glue", r.glue || "—"], ["Screw #", r.screw || "—"], ["Helix #", r.helix || "—"]]) +
        "<h4>Features</h4>" + (r.features.length ? '<div class="fc-feats">' + r.features.map(function (f) { return '<span class="fc-tag">' + esc(f) + "</span>"; }).join("") + "</div>" : '<p class="muted">None: a plain pleat pack.</p>') +
        speedBox(r) +
        '<p class="muted fc-small">Last saved ' + (r.updated ? when(r.updated) : "—") + (r.by ? " by " + esc(r.by) : "") + "</p>";
    } else if (st.tab === "tol") {
      h += r.tols.length ? kv(r.tols) + '<p class="muted fc-small">From the filter\'s information sheet. QC checks use these first, then Quality › Tolerances.</p>' : '<p class="muted">No tolerances on its information sheet: QC checks use Quality › Tolerances.</p>';
    } else if (st.tab === "info") {
      h += kv(r.info);
    } else if (st.tab === "3d") {
      h += '<iframe class="fc-3d" src="/quality/viewer/app/?view=1&amp;embed=1&amp;part=' + encodeURIComponent(r.part) + '" title="3D model of ' + esc(r.part) + '"></iframe>';
    } else {
      h += '<div id="fc-revs"><p class="muted">Loading…</p></div>';
    }
    h += '</div><div class="fc-actions"><a class="btn go" href="/quality/viewer/?part=' + encodeURIComponent(r.part) + '">' + (canEdit ? "Open in 3D viewer to edit" : "Open in 3D viewer") + "</a></div>";
    P.innerHTML = h;
    if (st.tab === "rev") revisions(r);
  }
  // Speed goal: the filter's own speed for every line and on each line (kept on the filter; hmi/commands/parts.py partSpeeds)
  function speedBox(r) {
    var sp = r.speeds || { all: null, by: {} }, v = function (x) { return x == null ? "" : esc(x); };
    var box = function (name, label, val, ph) {
      return '<label class="fc-speed"><span>' + label + "</span>" + (canEdit ? '<input type="number" step="any" min="0" data-speed="' + esc(name) + '" value="' + v(val) + '" placeholder="' + ph + '">' : "<b>" + (val == null ? ph : esc(val)) + "</b>") + "</label>";
    };
    return "<h4>Speed goal</h4>" + '<div class="fc-speeds">' + box("", "Every line", sp.all, "rated speed") +
      LINES.map(function (l) { return box(l[0], esc(l[0]) + ' <small class="muted">' + esc(l[1]) + "</small>", sp.by[l[0]], sp.all == null ? "rated speed" : "every line"); }).join("") + "</div>" +
      '<p class="muted fc-small">The speed this filter should run at, in each machine\'s unit. Blank: the every-line value, else the machine\'s rated speed (Maintenance › Machines). The kiosk\'s goal and Reports use it.</p>' +
      "<h4>Scheduling</h4>" + '<div class="fc-speeds">' + PLAN.map(function (f) { return box("plan:" + f[0], f[1], (sp.plan || {})[f[0]], "—"); }).join("") + "</div>" +
      '<p class="muted fc-small">What the scheduler plans this filter with (Planning › Scheduler › Parts). Stage 2 and 3 are filters per hour on those lines; blank: the line\'s own rate.</p>' +
      (canEdit ? '<button type="button" class="btn sm" data-speeds>Save speed and scheduling</button>' : "");
  }
  async function revisions(r) {
    var box = $("fc-revs");
    var j = await fetch("/api/quality/fv/revisions?id=" + encodeURIComponent(r.id), { credentials: "same-origin", cache: "no-store" }).then(function (x) { return x.json(); }).catch(function () { return { ok: false }; });
    if (!box || st.sel !== r.id) return;
    if (!j.ok) { box.innerHTML = '<p class="muted">The revisions can\'t be read right now.</p>'; return; }
    box.innerHTML = j.revs.length ? j.revs.map(function (v) {
      return '<div class="fc-revrow"><div class="fc-revhd"><b>Rev ' + v.rev + '</b><span class="muted">' + when(v.t) + " · " + esc(v.by || "—") + "</span></div>" +
        '<ul class="fc-changes">' + v.changes.map(function (c) { return "<li>" + esc(c) + "</li>"; }).join("") + "</ul>" +
        (canEdit ? '<div class="fc-revnote"><input type="text" maxlength="1000" data-rid="' + v.id + '" value="' + esc(v.note) + '" placeholder="Why it changed (note)"><button type="button" class="btn sm" data-note="' + v.id + '">Save note</button></div>'
          : v.note ? '<p class="fc-note">' + esc(v.note) + "</p>" : "") + "</div>";
    }).join("") : '<p class="muted">No revisions yet. Each time its design is saved changed in the 3D viewer it gets the next revision, with what changed.</p>';
  }
  async function post(path, body) {
    var r = await fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() }, body: JSON.stringify(body) });
    return r.json().catch(function () { return { ok: false, error: "The server is not answering." }; });
  }
  function toast(msg, bad) {
    var t = $("fc-toast"); if (!t) { t = document.createElement("div"); t.id = "fc-toast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
    t.className = bad ? "bad" : ""; t.textContent = msg; t.hidden = false; clearTimeout(t._h); t._h = setTimeout(function () { t.hidden = true; }, 3500);
  }

  function draw() { chips(); head(); rows(); }
  // the selects' choices come from the filters themselves
  (function () {
    var m = {}, f = {};
    ALL.forEach(function (r) { if (r.media) m[r.media] = 1; r.features.forEach(function (x) { f[x.split(" ×")[0]] = 1; }); });
    $("fc-media").innerHTML += Object.keys(m).sort().map(function (x) { return "<option>" + esc(x) + "</option>"; }).join("");
    $("fc-feat").innerHTML += Object.keys(f).sort().map(function (x) { return "<option>" + esc(x) + "</option>"; }).join("");
  })();
  var qT;
  $("fc-q").addEventListener("input", function (e) { clearTimeout(qT); qT = setTimeout(function () { st.q = e.target.value; rows(); }, 120); });

  // Suggestions as you type: the sizes you can compare (with their range in the library) and the words that match
  // something (media, features, glue, screws, helix, parts). The list is made on the server (quality/views.py
  // catalog_hints). Up/down to move, Enter or Tab to use one, Esc to close.
  (function () {
    var H = JSON.parse(($("fc-hints") || {}).textContent || '{"keys":[],"words":[]}');
    var q = $("fc-q"), box = $("fc-sug"), items = [], on = -1;
    var num = function (v) { return v == null ? "—" : String(v); };
    var range = function (k) { return k.min == null ? "no values yet" : num(k.min) + "–" + num(k.max) + (k.unit ? " " + k.unit : ""); };
    function token() {   // the word the caret is in: [start, end, text]
      var v = q.value, c = q.selectionStart == null ? v.length : q.selectionStart, a = c, b = c;
      while (a > 0 && !/\s/.test(v[a - 1])) a--;
      while (b < v.length && !/\s/.test(v[b])) b++;
      return [a, b, v.slice(a, b)];
    }
    function close() { box.hidden = true; box.innerHTML = ""; items = []; on = -1; q.setAttribute("aria-expanded", "false"); q.removeAttribute("aria-activedescendant"); }
    function show() {
      var t = token()[2].replace(/^"/, "").toLowerCase(), out = [], note = "";
      var m = t.match(/^([a-z]+)(>=|<=|>|<|:|=)(.*)$/);
      var key = m && H.keys.filter(function (k) { return k.k === m[1]; })[0];
      if (key) {   // a size being typed: say what it takes
        note = key.label + ": " + range(key) + ". Type a number (" + key.k + ":" + (key.min != null ? Math.round(key.max) : 20) + "), more or less (" + key.k + ">" +
               (key.min != null ? Math.round(key.min) : 10) + ") or a range (" + key.k + ":" + (key.min != null ? Math.round(key.min) + "-" + Math.round(key.max) : "10-20") + ").";
      } else {
        H.keys.forEach(function (k) { if (!t || k.k.indexOf(t) === 0 || k.label.toLowerCase().indexOf(t) === 0) out.push({ ins: k.k + ":", main: k.k, sub: k.label + " · " + range(k), key: 1 }); });
        if (t) {
          var starts = [], has = [];
          H.words.forEach(function (w) {
            var l = w.t.toLowerCase(), i = l.indexOf(t);
            if (i < 0 || l === t) return;
            (i === 0 ? starts : has).push({ ins: /\s/.test(w.t) ? '"' + w.t + '"' : w.t, main: w.t, sub: w.kind });
          });
          out = out.concat(starts, has);
        } else out.push({ ins: "flagged", main: "flagged", sub: "Has a flag" });
      }
      items = out.slice(0, 9); on = items.length && t ? 0 : -1;
      if (!items.length && !note) { close(); return; }
      box.innerHTML = (note ? '<li class="fc-sug-note" role="presentation">' + esc(note) + "</li>" : "") + items.map(function (s, i) {
        return '<li role="option" id="fc-sug-' + i + '" data-i="' + i + '" aria-selected="' + (i === on) + '"><b' + (s.key ? ' class="k"' : "") + ">" + esc(s.main) + "</b><span>" + esc(s.sub) + "</span></li>";
      }).join("");
      box.hidden = false; q.setAttribute("aria-expanded", "true");
      if (on >= 0) q.setAttribute("aria-activedescendant", "fc-sug-" + on); else q.removeAttribute("aria-activedescendant");
    }
    function mark() {
      box.querySelectorAll("[role=option]").forEach(function (li) { li.setAttribute("aria-selected", String(+li.dataset.i === on)); });
      if (on >= 0) { q.setAttribute("aria-activedescendant", "fc-sug-" + on); var li = $("fc-sug-" + on); if (li) li.scrollIntoView({ block: "nearest" }); }
    }
    function use(i) {
      var s = items[i]; if (!s) return;
      var t = token(), v = q.value, tail = v.slice(t[1]), add = s.key ? s.ins : s.ins + (tail[0] === " " ? "" : " ");
      q.value = v.slice(0, t[0]) + add + tail;
      var c = t[0] + add.length; q.setSelectionRange(c, c); q.focus();
      st.q = q.value; rows(); show();
    }
    q.addEventListener("input", show);
    q.addEventListener("focus", show);
    q.addEventListener("click", show);
    q.addEventListener("blur", function () { setTimeout(close, 150); });
    q.addEventListener("keydown", function (e) {
      if (box.hidden) { if (e.key === "ArrowDown") { show(); e.preventDefault(); } return; }
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        if (!items.length) return;
        on = e.key === "ArrowDown" ? (on + 1) % items.length : (on <= 0 ? items.length : on) - 1; mark(); e.preventDefault();
      } else if ((e.key === "Enter" || e.key === "Tab") && on >= 0) { e.preventDefault(); use(on); }
      else if (e.key === "Escape") { close(); e.preventDefault(); }
    });
    box.addEventListener("mousedown", function (e) { var li = e.target.closest("[data-i]"); if (li) { e.preventDefault(); use(+li.dataset.i); } });
  })();
  $("fc-media").addEventListener("change", function (e) { st.media = e.target.value; rows(); });
  $("fc-feat").addEventListener("change", function (e) { st.feat = e.target.value; rows(); });
  $("fc-csv").addEventListener("click", csv);
  $("fc-clear").addEventListener("click", function () { st.q = st.media = st.feat = ""; st.chip = "all"; $("fc-q").value = ""; $("fc-media").value = ""; $("fc-feat").value = ""; draw(); });
  $("fc-chips").addEventListener("click", function (e) { var b = e.target.closest("[data-chip]"); if (b) { st.chip = b.dataset.chip; chips(); rows(); } });
  $("fc-th").addEventListener("click", function (e) {
    var b = e.target.closest("[data-sort]"); if (!b) return;
    if (st.sort === b.dataset.sort) st.dir = -st.dir; else { st.sort = b.dataset.sort; st.dir = 1; }
    head(); rows();
  });
  function pick(id) { st.sel = id; rows(); panel(); if (window.innerWidth < 1100) $("fc-panel").scrollIntoView({ behavior: "smooth", block: "start" }); }
  $("fc-rows").addEventListener("click", function (e) { var tr = e.target.closest("tr[data-id]"); if (tr) pick(tr.dataset.id); });
  $("fc-rows").addEventListener("keydown", function (e) {
    var tr = e.target.closest("tr[data-id]"); if (!tr) return;
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(tr.dataset.id); }
    if (e.key === "ArrowDown" && tr.nextElementSibling) { e.preventDefault(); tr.nextElementSibling.focus(); }
    if (e.key === "ArrowUp" && tr.previousElementSibling) { e.preventDefault(); tr.previousElementSibling.focus(); }
  });
  $("fc-panel").addEventListener("click", async function (e) {
    var r = ALL.filter(function (x) { return x.id === st.sel; })[0], b, j;
    if (e.target.closest("[data-close]")) { st.sel = null; rows(); panel(); return; }
    if ((b = e.target.closest("[data-tab]"))) { st.tab = b.dataset.tab; panel(); return; }
    if (!r) return;
    if (e.target.closest("[data-flag]")) {
      var note = ($("fc-fnote") || {}).value || "";
      j = await post("/api/quality/fv/parts/flag", { id: r.id, on: 1, note: note });
      if (j.ok) { r.flag = true; r.flagNote = j.meta.flagNote; r.flagBy = j.meta.flagBy; r.flagAt = j.meta.flagAt; if (j.status) r.status = j.status; draw(); panel(); toast(r.part + " flagged."); }
      else toast(j.error || "Not flagged.", true);
    } else if (e.target.closest("[data-unflag]")) {
      j = await post("/api/quality/fv/parts/flag", { id: r.id, on: 0 });
      if (j.ok) { r.flag = false; r.flagNote = ""; if (j.status) r.status = j.status; draw(); panel(); toast("Flag cleared."); } else toast(j.error || "Not cleared.", true);
    } else if (e.target.closest("[data-speeds]")) {
      var by = {}, all = "";
      var plan = {};
      document.querySelectorAll("#fc-panel [data-speed]").forEach(function (i) {
        var k = i.dataset.speed;
        if (k.indexOf("plan:") === 0) plan[k.slice(5)] = i.value; else if (k) by[k] = i.value; else all = i.value;
      });
      j = await post("/api/hmi/cmd", { name: "partSpeeds", p: { id: r.id, speed: all, by: by, plan: plan } });
      if (j.ok) { r.speeds = j.speeds; panel(); }
      toast(j.ok ? j.msg : (j.error || "Not saved."), !j.ok);
    } else if ((b = e.target.closest("[data-note]"))) {
      var inp = document.querySelector('[data-rid="' + b.dataset.note + '"]');
      j = await post("/api/quality/fv/revisions/note", { id: +b.dataset.note, note: inp ? inp.value : "" });
      toast(j.ok ? "Note saved." : (j.error || "Not saved."), !j.ok);
    }
  });
  draw();
  // ?open=<part> (the 3D viewer's History link) opens its revisions; ?q= starts with a search
  var want = (root.dataset.open || "").toUpperCase();
  var hit = want && ALL.filter(function (r) { return r.id.toUpperCase() === want || r.part.toUpperCase() === want; })[0];
  if (hit) { st.tab = "rev"; pick(hit.id); }
  else if (root.dataset.open || root.dataset.q) { st.q = root.dataset.open || root.dataset.q; $("fc-q").value = st.q; rows(); }
})();
