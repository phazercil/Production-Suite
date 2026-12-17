// Work instruction editor: add, remove and reorder steps, cases and parameters. Each step's photo checkboxes are named
// s_media_<its position>, so they are renumbered after every change (and before saving). Each step keeps an id
// (s_id) so a case's "Go to step" follows the step when steps move; s_ncases says how many cases are the step's.
(function () {
  "use strict";
  function newId() { return "s" + Math.random().toString(36).slice(2, 8); }
  function stepLabel(row) {
    var card = row.querySelector('select[name="s_card"]');
    if (card) return card.value ? "Special card " + card.value : "Special card";
    var t = row.querySelector('textarea[name="s_text"]');
    t = t ? t.value.replace(/\s+/g, " ").trim() : "";
    if (row.querySelector('input[name="s_ask"][value="1"]')) t = "❓ " + t;
    return t.length > 50 ? t.slice(0, 49) + "…" : t;
  }
  function renumber(form) {
    var rows = Array.prototype.slice.call(form.querySelectorAll('[data-wi-list="step"] > [data-wi-row]'));
    var seen = {};
    rows.forEach(function (row, i) {
      var n = row.querySelector(".wi-n");
      if (n) n.textContent = String(i + 1);
      row.querySelectorAll("[data-wi-media]").forEach(function (cb) { cb.name = "s_media_" + i; });
      row.querySelectorAll("[data-wi-sign]").forEach(function (cb) { cb.name = "s_signs_" + i; });
      row.querySelectorAll("[data-wi-files]").forEach(function (inp) { inp.name = "s_files_" + i; });
      var id = row.querySelector("[data-wi-id]");
      if (id && (!id.value || seen[id.value])) id.value = newId();   // a new or copied step
      if (id) seen[id.value] = 1;
      var cases = row.querySelectorAll("[data-wi-case]"), nc = row.querySelector("[data-wi-ncases]");
      if (nc) nc.value = String(cases.length);
      cases.forEach(function (c, k) { var b = c.querySelector("[data-wi-case-n]"); if (b) b.textContent = String(k + 1); });
    });
    // each case's "Go to a later step": only the steps after its own
    rows.forEach(function (row, i) {
      var later = rows.slice(i + 1).map(function (r, k) { var id = r.querySelector("[data-wi-id]"); return id ? { id: id.value, n: i + k + 2, t: stepLabel(r) } : null; }).filter(Boolean);
      row.querySelectorAll("select[data-wi-go]").forEach(function (sel) {
        var v = sel.value || sel.getAttribute("data-value") || "", grp = sel.querySelector("[data-wi-go-steps]");
        if (!grp) return;
        var html = later.map(function (g) { return '<option value="step:' + g.id + '">Step ' + g.n + (g.t ? " · " + esc(g.t) : "") + "</option>"; }).join("");
        if (v.indexOf("step:") === 0 && !later.some(function (g) { return "step:" + g.id === v; }))
          html += '<option value="' + esc(v) + '">⚠ The step it went to is now above this one or removed: pick again</option>';
        grp.innerHTML = html;
        sel.value = v;
        sel.setAttribute("data-value", v);
      });
    });
  }
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  document.addEventListener("change", function (e) {   // a step's wording or card changed: the go-to lists show it
    var form = e.target.closest && e.target.closest("[data-wi-form]");
    if (!form) return;
    if (e.target.matches("select[data-wi-go]")) e.target.setAttribute("data-value", e.target.value);
    else if (e.target.matches('textarea[name="s_text"], select[name="s_card"]')) renumber(form);
  });
  document.addEventListener("click", function (e) {   // cases: add one, remove one
    var btn = e.target.closest("[data-wi-case-add], [data-wi-case-remove]");
    var form = btn && btn.closest("[data-wi-form]");
    if (!form) return;
    e.preventDefault();
    if (btn.hasAttribute("data-wi-case-add")) {
      var box = btn.closest(".wi-cases").querySelector("[data-wi-cases]"), c = fresh("case");
      if (box && c) { box.appendChild(c); renumber(form); focusFirst(c); }
    } else {
      var cs = btn.closest("[data-wi-case]");
      if (rowHasContent(cs) && !window.confirm("Remove this case? It's gone once you save the draft.")) return;
      cs.remove(); renumber(form);
    }
  });
  document.querySelectorAll("[data-wi-form]").forEach(function (f) { renumber(f); });
  function fresh(kind) {
    var tpl = document.getElementById("wi-tpl-" + kind);
    return tpl ? tpl.content.firstElementChild.cloneNode(true) : null;
  }
  function focusFirst(row) {
    var f = row && row.querySelector("textarea, input:not([type=checkbox])");
    if (f) f.focus();
  }
  function rowHasContent(row) {
    var any = false;
    row.querySelectorAll("textarea, input").forEach(function (el) {
      if (el.type === "checkbox" ? el.checked : el.value.trim()) any = true;
    });
    return any;
  }
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-wi-add], [data-wi-insert], [data-wi-remove], [data-wi-up], [data-wi-down]");
    if (!btn) return;
    var form = btn.closest("[data-wi-form]");
    if (!form) return;
    e.preventDefault();
    if (btn.hasAttribute("data-wi-add")) {
      var kind = btn.getAttribute("data-wi-add");
      var list = form.querySelector('[data-wi-list="' + (btn.getAttribute("data-wi-into") || kind) + '"]');
      var row = fresh(kind);
      if (list && row) { list.appendChild(row); renumber(form); focusFirst(row); }
      return;
    }
    var cur = btn.closest("[data-wi-row]");
    if (!cur) return;
    if (btn.hasAttribute("data-wi-insert")) {
      var nrow = fresh("step");
      if (nrow) { cur.after(nrow); renumber(form); focusFirst(nrow); }
    } else if (btn.hasAttribute("data-wi-remove")) {
      if (rowHasContent(cur) && !window.confirm("Remove this " + (cur.tagName === "TR" ? "parameter" : "step") + "? It's gone once you save the draft.")) return;
      var parent = cur.parentNode;
      cur.remove();
      if (!parent.querySelector("[data-wi-row]")) {   // keep one empty row to type into
        var kind2 = parent.getAttribute("data-wi-list");
        var empty = fresh(kind2);
        if (empty) parent.appendChild(empty);
      }
      renumber(form);
    } else if (btn.hasAttribute("data-wi-up")) {
      var prev = cur.previousElementSibling;
      if (prev) { cur.parentNode.insertBefore(cur, prev); renumber(form); btn.focus(); }
    } else if (btn.hasAttribute("data-wi-down")) {
      var next = cur.nextElementSibling;
      if (next) { cur.parentNode.insertBefore(next, cur); renumber(form); btn.focus(); }
    }
  });
  // Insert variable: [name] into the Target / Min / Max box last in (the first Target if none yet)
  var lastFormula = null;
  document.addEventListener("focusin", function (e) {
    if (e.target.matches && e.target.matches("[data-wi-formula]")) lastFormula = e.target;
  });
  document.addEventListener("change", function (e) {
    var sel = e.target.closest && e.target.closest("[data-wi-var]");
    if (!sel || !sel.value) return;
    var form = sel.closest("form");
    var mine = lastFormula && document.body.contains(lastFormula) && (!form || form.contains(lastFormula)) ? lastFormula : null;
    var box = mine || (form && form.querySelector("[data-wi-formula]"));
    var token = "[" + sel.value + "]";
    sel.value = "";
    if (!box) return;
    var a = box.selectionStart == null ? box.value.length : box.selectionStart;
    var b = box.selectionEnd == null ? box.value.length : box.selectionEnd;
    box.value = box.value.slice(0, a) + token + box.value.slice(b);
    box.focus();
    var at = a + token.length;
    try { box.setSelectionRange(at, at); } catch (err) { /* not a text box */ }
  });
  // Add photo / video on a step: show what was picked (photos as thumbnails); they're saved with the draft
  document.addEventListener("change", function (e) {
    var inp = e.target.closest && e.target.closest("[data-wi-files]");
    if (!inp) return;
    var out = inp.closest("[data-wi-row]").querySelector("[data-wi-picked]");
    if (!out) return;
    out.textContent = "";
    Array.prototype.forEach.call(inp.files, function (f) {
      var chip = document.createElement("span");
      chip.className = "wi-new";
      if (f.type.indexOf("image/") === 0) {
        var img = document.createElement("img");
        img.src = URL.createObjectURL(f);
        img.alt = f.name;
        chip.appendChild(img);
      } else {
        chip.textContent = "▶ " + f.name;
      }
      out.appendChild(chip);
    });
    if (inp.files.length) {
      var note = document.createElement("span");
      note.className = "note";
      note.textContent = inp.files.length === 1 ? "added when you save the draft" : inp.files.length + " added when you save the draft";
      out.appendChild(note);
    }
  });
  document.addEventListener("submit", function (e) {
    var form = e.target.closest && e.target.closest("[data-wi-form]");
    if (form) renumber(form);
  }, true);
})();

// Preview, inserting a parameter into a step, and never losing unsaved work.
(function () {
  "use strict";
  var form = document.querySelector("[data-wi-form]");
  function csrf() { var m = document.cookie.match(/csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ""; }

  // ---- unsaved changes: shown by the Save button, and asked about before leaving the page
  var saved = form ? snap() : "", submitting = false;
  if (form && form.hasAttribute("data-wi-unsaved")) { saved = ""; setTimeout(show, 0); }   // a refused save: what's on the page isn't saved
  function snap() {
    var parts = [];
    new FormData(form).forEach(function (v, k) {
      if (k === "csrfmiddlewaretoken") return;
      parts.push(k + "=" + (typeof v === "string" ? v : (v && v.name) || ""));
    });
    return parts.join("&");
  }
  function dirty() { return !!form && snap() !== saved; }
  function show() {
    if (!form) return;
    var d = dirty();
    var a = form.querySelector("[data-wi-dirty]"), b = form.querySelector("[data-wi-clean]"), c = form.querySelector("[data-wi-discard]");
    if (a) a.hidden = !d;
    if (b) b.hidden = d;
    if (c) c.hidden = !d;
    var bar = form.querySelector("[data-wi-savebar]");
    if (bar) bar.classList.toggle("on", d);
  }
  if (form) {
    form.addEventListener("input", show);
    form.addEventListener("change", show);
    form.addEventListener("click", function () { setTimeout(show, 0); });   // steps added, moved or removed
    form.addEventListener("submit", function () { submitting = true; });
    window.addEventListener("beforeunload", function (e) {
      if (submitting || !dirty()) return;
      e.preventDefault();
      e.returnValue = "";
    });
    var disc = form.querySelector("[data-wi-discard]");
    if (disc) disc.addEventListener("click", function () {
      if (!window.confirm("Discard your unsaved changes to this draft?")) return;
      submitting = true;
      location.assign(location.pathname);
    });
    show();
  }

  // ---- insert a parameter ({Name}) into the step last typed in
  var lastStep = null;
  document.addEventListener("focusin", function (e) {
    if (e.target.matches && e.target.matches('textarea[name="s_text"], input[name="s_caution"]')) lastStep = e.target;
  });
  function fillParams(sel) {
    var keep = sel.value, names = [];
    document.querySelectorAll('input[name="p_name"]').forEach(function (i) { var v = i.value.trim(); if (v && names.indexOf(v) < 0) names.push(v); });
    sel.textContent = "";
    var o = document.createElement("option");
    o.value = ""; o.textContent = names.length ? "Pick a parameter…" : "Add a parameter below first";
    sel.appendChild(o);
    names.forEach(function (n) {
      [["", n], [":range", n + " (range)"]].forEach(function (x) {
        var op = document.createElement("option");
        op.value = n + x[0]; op.textContent = x[1];
        sel.appendChild(op);
      });
    });
    sel.value = keep;
  }
  document.addEventListener("pointerdown", function (e) { var s = e.target.closest && e.target.closest("[data-wi-param]"); if (s) fillParams(s); });
  document.addEventListener("focusin", function (e) { if (e.target.matches && e.target.matches("[data-wi-param]")) fillParams(e.target); });
  document.addEventListener("change", function (e) {
    var sel = e.target.closest && e.target.closest("[data-wi-param]");
    if (!sel || !sel.value) return;
    var box = lastStep && document.body.contains(lastStep) ? lastStep : document.querySelector('textarea[name="s_text"]');
    var token = "{" + sel.value + "}";
    sel.value = "";
    if (!box) return;
    var a = box.selectionStart == null ? box.value.length : box.selectionStart, b = box.selectionEnd == null ? box.value.length : box.selectionEnd;
    box.value = box.value.slice(0, a) + token + box.value.slice(b);
    box.focus();
    try { box.setSelectionRange(a + token.length, a + token.length); } catch (err) { /* not a text box */ }
    box.dispatchEvent(new Event("input", { bubbles: true }));
  });

  // ---- preview: what's in the editor now (or a revision), for a part, step by step; nothing is saved
  var modal = document.querySelector("[data-wi-modal]"), opener = null;
  function close() { if (modal) { modal.hidden = true; modal.textContent = ""; } if (opener) opener.focus(); }
  function step(pv, d) {
    var all = pv.querySelector("[data-wi-pv-all]");
    var items = pv.querySelectorAll("[data-wi-pv-step]");
    if (!items.length) return;
    var at = +(pv.getAttribute("data-at") || 0);
    if (d === "all") at = at; else at = Math.max(0, Math.min(items.length - 1, at + d));
    pv.setAttribute("data-at", at);
    var showAll = all && all.checked;
    items.forEach(function (li, i) { li.hidden = !showAll && i !== at; });
    var lbl = pv.querySelector("[data-wi-pv-at]");
    if (lbl) lbl.textContent = showAll ? "All " + items.length + " steps" : "Step " + (at + 1) + " of " + items.length;
    var p = pv.querySelector("[data-wi-pv-prev]"), n = pv.querySelector("[data-wi-pv-next]");
    if (p) p.disabled = showAll || at === 0;
    if (n) n.disabled = showAll || at === items.length - 1;
  }
  var lastBar = null, answers = {};
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-wi-preview], [data-wi-pv-close], [data-wi-pv-prev], [data-wi-pv-next], [data-wi-pv-answer]");
    if (!b) return;
    if (b.hasAttribute("data-wi-pv-close")) { close(); return; }
    var pv = b.closest("[data-wi-pv]");
    if (b.hasAttribute("data-wi-pv-prev")) { step(pv, -1); return; }
    if (b.hasAttribute("data-wi-pv-next")) { step(pv, 1); return; }
    e.preventDefault();
    var atQ = "";
    if (b.hasAttribute("data-wi-pv-answer")) {   // a yes / no answer: the preview again, the steps for that answer
      if (!lastBar) return;
      answers[b.getAttribute("data-q")] = b.getAttribute("data-a");
      atQ = b.getAttribute("data-q");
      var opener0 = opener; run(lastBar, b, atQ); opener = opener0; return;
    }
    answers = {};
    run(b.closest("[data-wi-preview-bar]"), b, "");
  });
  function run(bar, b, atQ) {
    lastBar = bar;
    var fd = new FormData(), rev = bar.getAttribute("data-rev");
    if (rev) fd.append("rev", rev);
    else if (form) {
      var n = 0;
      new FormData(form).forEach(function (v, k) {
        if (/^s_files_/.test(k)) { if (v && v.name) n += 1; return; }   // picked photos aren't uploaded just to preview
        fd.append(k, v);
      });
      fd.append("new_files", n);
    }
    fd.append("part", (bar.querySelector("[data-wi-part]") || {}).value || "");
    fd.append("from_part", (bar.querySelector("[data-wi-from]") || {}).value || "");
    fd.append("answers", JSON.stringify(answers));
    if (atQ) fd.append("at_q", atQ);
    opener = b;
    b.disabled = true;
    fetch(bar.getAttribute("data-url"), { method: "POST", body: fd, headers: { "X-CSRFToken": csrf() }, credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(r.status === 403 ? "Sign in again to preview." : "The preview couldn't be made (" + r.status + ")."); return r.text(); })
      .then(function (html) {
        modal.innerHTML = html;
        modal.hidden = false;
        var pv = modal.querySelector("[data-wi-pv]");
        if (pv) step(pv, 0);
        var c = atQ ? modal.querySelector("[data-wi-pv-step]:not([hidden]) button, [data-wi-pv-next]") : modal.querySelector("[data-wi-pv-close]");
        if (c) c.focus();
      })
      .catch(function (err) { window.alert(err.message); })
      .then(function () { b.disabled = false; });
  }
  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("[data-wi-pv-all]")) step(e.target.closest("[data-wi-pv]"), "all");
  });
  document.addEventListener("keydown", function (e) {
    if (!modal || modal.hidden) return;
    if (e.key === "Escape") close();
    var pv = modal.querySelector("[data-wi-pv]");
    if (pv && e.key === "ArrowRight") step(pv, 1);
    if (pv && e.key === "ArrowLeft") step(pv, -1);
  });
  // Enter in the part number box previews (and never submits the draft form)
  document.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target.matches && e.target.matches("[data-wi-part], [data-wi-from]")) {
      e.preventDefault();
      var b = e.target.closest("[data-wi-preview-bar]").querySelector("[data-wi-preview]");
      if (b) b.click();
    }
  });
  if (modal) modal.addEventListener("click", function (e) { if (e.target === modal) close(); });
})();

// Work instructions list: New + opens the new-instruction form over the list
(function () {
  "use strict";
  var dlg = document.querySelector("[data-wi-newdlg]");
  if (!dlg) return;
  function open() { if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", ""); var t = dlg.querySelector('input[name="title"]'); if (t) t.focus(); }
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest("[data-wi-new]")) open();
    if (e.target.closest && e.target.closest("[data-wi-newclose]")) dlg.close();
    if (e.target === dlg) dlg.close();   // a click on the backdrop
  });
  if (dlg.hasAttribute("data-open")) open();
})();

// Insert variable (by Save): one picker for every field. It goes into the field you were last in, written the way
// that field takes it: [Name] in a Target / Min / Max box or a condition; {Parameter} or {[Name]} in a step.
(function () {
  "use strict";
  var STEP = 'textarea[name="s_text"], input[name="s_caution"], textarea[name="s_same"], textarea[name$="_text"][name^="s_c"]';
  var FIELDS = STEP + ', [data-wi-watch], [data-wi-formula]';
  var last = null;
  var side = document.querySelector("[data-wi-ins-side]");   // the editor: the list is always open on the left
  document.addEventListener("focusin", function (e) {
    if (e.target.matches && e.target.matches(FIELDS)) { last = e.target; if (side) refresh(side); }
  });
  function panel(from) {
    if (side) return side;
    var root = from && from.closest("form, .wi-actions") || document; return root.querySelector("[data-wi-ins]") || document.querySelector("[data-wi-ins]");
  }
  function refresh(box) {   // the side list: this instruction's parameters, and where a click puts a variable
    params(box);
    box.querySelector("[data-wi-ins-into]").textContent = label(last && document.body.contains(last) ? last : null);
    filter(box);
  }
  function isStep(el) { return !!el && el.matches(STEP); }
  function label(el) {
    if (!el) return "Click into a step, a Target / Min / Max box or a condition first.";
    if (isStep(el)) return "Into the step you were last in.";
    if (el.matches("[data-wi-watch]")) return "Added to what this step compares (names are comma-separated).";
    var n = el.getAttribute("name") || "";
    return "Into " + ({ p_target: "the Target box", p_min: "the Min box", p_max: "the Max box", condition: "Show when", exclude: "Not for filters where" }[n] || "the box you were last in") + ".";
  }
  function params(box) {
    var g = box.querySelector("[data-wi-ins-params]");
    if (!g) return;
    g.querySelectorAll("button").forEach(function (b) { b.remove(); });
    var names = [];
    document.querySelectorAll('input[name="p_name"]').forEach(function (i) { var v = i.value.trim(); if (v && names.indexOf(v) < 0) names.push(v); });
    names.forEach(function (n) {
      [["", n], [":range", n + " (range)"]].forEach(function (x) {
        var b = document.createElement("button");
        b.type = "button"; b.className = "wi-ins-i"; b.setAttribute("data-wi-ins-param", n + x[0]); b.textContent = x[1];
        g.appendChild(b);
      });
    });
    g.hidden = !names.length || !(side || isStep(last) || (last && last.matches("[data-wi-watch]")));   // a parameter goes into a step
    g.querySelectorAll("button").forEach(function (b) { b.draggable = true; });
  }
  function filter(box) {
    var q = (box.querySelector("[data-wi-ins-find]").value || "").trim().toLowerCase();
    box.querySelectorAll(".wi-ins-g").forEach(function (g) {
      var any = false;
      g.querySelectorAll(".wi-ins-i").forEach(function (b) { var ok = !q || b.textContent.toLowerCase().indexOf(q) >= 0; b.hidden = !ok; any = any || ok; });
      if (!g.hasAttribute("data-wi-ins-params") || !g.hidden) g.style.display = any ? "" : "none";
    });
  }
  function open(btn) {
    var box = panel(btn);
    if (!box) return;
    params(box);
    box.querySelector("[data-wi-ins-into]").textContent = label(last && document.body.contains(last) ? last : null);
    box.hidden = false;
    btn.setAttribute("aria-expanded", "true");
    var f = box.querySelector("[data-wi-ins-find]");
    f.value = ""; filter(box); f.focus();
  }
  function close(box) {
    if (!box || box.hasAttribute("data-wi-ins-side")) return;   // the side list stays open
    box.hidden = true;
    document.querySelectorAll("[data-wi-ins-open]").forEach(function (b) { b.setAttribute("aria-expanded", "false"); });
  }
  function insert(token) {
    var el = last && document.body.contains(last) ? last : document.querySelector('textarea[name="s_text"]');
    if (!el) return;
    var a = el.selectionStart == null ? el.value.length : el.selectionStart, b = el.selectionEnd == null ? el.value.length : el.selectionEnd;
    el.value = el.value.slice(0, a) + token + el.value.slice(b);
    el.focus();
    try { el.setSelectionRange(a + token.length, a + token.length); } catch (err) { /* not a text box */ }
    el.dispatchEvent(new Event("input", { bubbles: true }));
  }
  document.addEventListener("click", function (e) {
    var t = e.target.closest && e.target.closest("[data-wi-ins-open], [data-wi-ins-var], [data-wi-ins-param]");
    if (t && t.hasAttribute("data-wi-ins-open")) {
      var box = panel(t);
      if (box && !box.hidden) close(box); else open(t);
      return;
    }
    if (t) {
      var box2 = t.closest("[data-wi-ins]"), v = t.getAttribute("data-wi-ins-var"), p = t.getAttribute("data-wi-ins-param");
      var step = isStep(last);
      var watch = last && last.matches && last.matches("[data-wi-watch]");
      if (watch) {   // a name added to the list it compares (not replacing what's there)
        var name = (p || v).replace(/:range$/, ""), have = last.value.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
        if (have.map(function (x) { return x.toLowerCase(); }).indexOf(name.toLowerCase()) < 0) have.push(name);
        last.value = have.join(", "); last.dispatchEvent(new Event("input", { bubbles: true })); close(box2); return;
      }
      insert(p ? "{" + p + "}" : step ? "{" + v + "}" : "[" + v + "]");
      close(box2);
      return;
    }
    document.querySelectorAll("[data-wi-ins]").forEach(function (box) {
      if (!box.hidden && !(e.target.closest && e.target.closest("[data-wi-ins]"))) close(box);
    });
  });
  document.addEventListener("input", function (e) {
    if (e.target.matches && e.target.matches("[data-wi-ins-find]")) filter(e.target.closest("[data-wi-ins]"));
    if (side && e.target.matches && e.target.matches('input[name="p_name"]')) params(side);   // a parameter named or renamed
  });
  function fit() {   // the side column: as tall as the part of the page you can see
    var col = side.closest(".wi-side"), sc = col.parentNode;
    while (sc && sc !== document.body && !/(auto|scroll)/.test(getComputedStyle(sc).overflowY)) sc = sc.parentNode;
    var top = sc && sc !== document.body ? sc.getBoundingClientRect().top : 0, h = (sc && sc !== document.body ? sc.clientHeight : window.innerHeight);
    if (getComputedStyle(col).position === "sticky") col.style.height = Math.max(320, h - 24 - Math.max(0, top - (sc === document.body ? 0 : top))) + "px";
    else col.style.height = "";
  }
  if (side) { refresh(side); fit(); window.addEventListener("resize", fit); document.addEventListener("click", function (e) { if (e.target.closest && e.target.closest("[data-wi-add], [data-wi-remove]")) setTimeout(function () { params(side); }, 0); }); }

  // Drag a variable into a step, what a step compares, or a Target / Min / Max box or condition. The browser drops
  // it where the mouse is as {Name}; then it's written the way that box takes it.
  var dragging = null;
  document.addEventListener("dragstart", function (e) {
    var t = e.target.closest && e.target.closest("[data-wi-ins-var], [data-wi-ins-param]");
    if (!t) return;
    dragging = { name: t.getAttribute("data-wi-ins-param") || t.getAttribute("data-wi-ins-var"), param: t.hasAttribute("data-wi-ins-param") };
    e.dataTransfer.effectAllowed = "copy";
    e.dataTransfer.setData("text/plain", "{" + dragging.name + "}");
    t.classList.add("dragging");
  });
  document.addEventListener("dragend", function (e) {
    var t = e.target.closest && e.target.closest(".wi-ins-i"); if (t) t.classList.remove("dragging");
    document.querySelectorAll(".wi-drop").forEach(function (el) { el.classList.remove("wi-drop"); });
    setTimeout(function () { dragging = null; }, 0);
  });
  document.addEventListener("dragover", function (e) {
    if (!dragging || !(e.target.matches && e.target.matches(FIELDS))) return;
    e.dataTransfer.dropEffect = "copy";
    document.querySelectorAll(".wi-drop").forEach(function (el) { if (el !== e.target) el.classList.remove("wi-drop"); });
    e.target.classList.add("wi-drop");
  });
  document.addEventListener("dragleave", function (e) { if (e.target.classList) e.target.classList.remove("wi-drop"); });
  document.addEventListener("drop", function (e) {
    var el = e.target;
    if (!dragging || !(el.matches && el.matches(FIELDS))) return;
    el.classList.remove("wi-drop");
    var d = dragging, tok = "{" + d.name + "}";
    if (el.matches("[data-wi-watch]")) {   // a name added to what it compares
      e.preventDefault();
      var name = d.name.replace(/:range$/, ""), have = el.value.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
      if (have.map(function (x) { return x.toLowerCase(); }).indexOf(name.toLowerCase()) < 0) have.push(name);
      el.value = have.join(", "); el.focus(); last = el; el.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }
    if (!isStep(el) && d.param) { e.preventDefault(); return; }   // a parameter only goes into a step
    var want = isStep(el) ? tok : "[" + d.name + "]";
    if (want === tok) { last = el; return; }   // the browser puts {Name} where it was dropped
    var before = el.value;   // a formula box takes [Name]: swap it in once the browser has dropped it
    setTimeout(function () {
      var i = el.value.indexOf(tok);
      if (el.value !== before && i >= 0) {
        el.value = el.value.slice(0, i) + want + el.value.slice(i + tok.length);
        try { el.setSelectionRange(i + want.length, i + want.length); } catch (err) { /* not a text box */ }
        el.dispatchEvent(new Event("input", { bubbles: true }));
      }
      el.focus(); last = el;
    }, 0);
  });
  document.addEventListener("keydown", function (e) {
    if (!(e.target.matches && e.target.matches("[data-wi-ins-find]"))) return;
    var box = e.target.closest("[data-wi-ins]");
    if (e.key === "Escape") { close(box); if (last) last.focus(); }
    if (e.key === "Enter") {
      e.preventDefault();
      var q = e.target.value.trim().toLowerCase();
      var shown = Array.prototype.filter.call(box.querySelectorAll(".wi-ins-i"), function (b) { return !b.hidden && b.closest(".wi-ins-g").style.display !== "none" && !b.closest(".wi-ins-g").hidden; });
      var rank = function (b) { var t = b.textContent.trim().toLowerCase(); return t === q ? 0 : t.indexOf(q) === 0 ? 1 : 2; };   // exact, then starts with
      shown.sort(function (a, b) { return rank(a) - rank(b); });
      if (shown[0]) shown[0].click();
    }
  });
})();

// Also read: as you type, the work instructions that match (number or title). The list comes from the server
// (instructions/views.py _ctx wiDocs). Up/down, Enter or Tab to add one, Esc to close. Comma-separated.
(function () {
  "use strict";
  var el = document.getElementById("wi-docs");
  var DOCS = [];
  try { DOCS = JSON.parse(el ? el.textContent : "[]") || []; } catch (e) { DOCS = []; }
  var KIND = { changeover: "Changeover", note: "Special note card" };
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function seg(inp) {   // the comma-separated piece the caret is in: [start, end, text]
    var v = inp.value, c = inp.selectionStart == null ? v.length : inp.selectionStart;
    var a = v.lastIndexOf(",", c - 1) + 1, b = v.indexOf(",", c); if (b < 0) b = v.length;
    return [a, b, v.slice(a, b)];
  }
  function box(inp) { return inp.parentNode.querySelector(".wi-sug"); }
  function close(inp) { var b = box(inp); if (b) { b.hidden = true; b.innerHTML = ""; } inp.setAttribute("aria-expanded", "false"); inp._items = []; inp._on = -1; }
  function show(inp) {
    var t = seg(inp)[2].trim().toLowerCase(), self = (inp.getAttribute("data-wi-self") || "").toUpperCase();
    var have = inp.value.split(",").map(function (s) { return s.trim().toUpperCase(); });
    var items = DOCS.filter(function (d) {
      if (d.doc.toUpperCase() === self || (have.indexOf(d.doc.toUpperCase()) >= 0 && d.doc.toLowerCase() !== t)) return false;
      return !t || d.doc.toLowerCase().indexOf(t) >= 0 || d.title.toLowerCase().indexOf(t) >= 0;
    }).slice(0, 10);
    var b = box(inp);
    if (!b || !items.length) { close(inp); return; }
    inp._items = items; inp._on = t ? 0 : -1;
    b.innerHTML = items.map(function (d, i) {
      return '<li role="option" data-i="' + i + '" aria-selected="' + (i === inp._on) + '"><b>' + esc(d.doc) + "</b> " + esc(d.title) + '<span>' + esc(KIND[d.kind] || d.kind) + "</span></li>";
    }).join("");
    b.hidden = false; inp.setAttribute("aria-expanded", "true");
  }
  function mark(inp) { box(inp).querySelectorAll("[data-i]").forEach(function (li) { li.setAttribute("aria-selected", String(+li.dataset.i === inp._on)); }); }
  function use(inp, i) {
    var d = inp._items && inp._items[i]; if (!d) return;
    var s = seg(inp), v = inp.value, before = v.slice(0, s[0]), after = v.slice(s[1]);
    var add = (before && !/\s$/.test(before) ? " " : "") + d.doc;
    inp.value = before + add + (after ? after : ", ");
    var c = (before + add).length + (after ? 0 : 2); inp.setSelectionRange(c, c); inp.focus();
    inp.dispatchEvent(new Event("input", { bubbles: true }));
  }
  document.addEventListener("input", function (e) { if (e.target.matches && e.target.matches("[data-wi-docs]")) show(e.target); });
  document.addEventListener("focusin", function (e) { if (e.target.matches && e.target.matches("[data-wi-docs]")) show(e.target); });
  document.addEventListener("focusout", function (e) { var t = e.target; if (t.matches && t.matches("[data-wi-docs]")) setTimeout(function () { close(t); }, 150); });
  document.addEventListener("keydown", function (e) {
    var inp = e.target;
    if (!inp.matches || !inp.matches("[data-wi-docs]") || !inp._items || !inp._items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { inp._on = e.key === "ArrowDown" ? (inp._on + 1) % inp._items.length : (inp._on <= 0 ? inp._items.length : inp._on) - 1; mark(inp); e.preventDefault(); }
    else if ((e.key === "Enter" || e.key === "Tab") && inp._on >= 0) { e.preventDefault(); use(inp, inp._on); }
    else if (e.key === "Escape") { close(inp); e.preventDefault(); }
  });
  document.addEventListener("mousedown", function (e) {
    var li = e.target.closest && e.target.closest(".wi-sug [data-i]"); if (!li) return;
    e.preventDefault(); use(li.closest(".wi-ac").querySelector("[data-wi-docs]"), +li.dataset.i);
  });
})();
