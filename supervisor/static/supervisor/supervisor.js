(function () {
  function csrf() { var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ''; }
  function post(url, body) {
    return fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify(body || {}) }).then(function (r) { return r.json(); });
  }
  var f = document.getElementById('sv-login');
  if (f) {
    var inp = document.getElementById('lpin'), err = document.getElementById('lerr');
    f.addEventListener('submit', function (e) {
      e.preventDefault(); err.textContent = '';
      post('/api/hmi/login', { pin: inp.value, perm: f.dataset.perm || 'section.supervisor' }).then(function (r) {
        if (r.ok && r.me) location.reload();
        else { err.textContent = r.error || 'That PIN cannot open ' + (f.dataset.title || 'Supervisor') + '.'; inp.select(); }
      }).catch(function () { err.textContent = 'The server is not answering. Try again.'; });
    });
  }
  var out = document.getElementById('sv-logout');
  if (out) out.addEventListener('click', function () { post('/api/hmi/logout').finally(function () { location.reload(); }); });
  document.querySelectorAll('tr.go[data-href]').forEach(function (tr) {
    tr.addEventListener('click', function (e) { if (!e.target.closest('a,button,input,label')) location.href = tr.dataset.href; });
  });
  var ar = document.querySelector('[data-autorefresh]');   // Line status: fresh every few seconds
  if (ar) setTimeout(function () { if (!document.hidden) location.reload(); else document.addEventListener('visibilitychange', function () { location.reload(); }, { once: true }); },
    1000 * (parseInt(ar.dataset.autorefresh, 10) || 20));
  var pr = document.getElementById('sv-print');
  if (pr) pr.addEventListener('click', function () { window.print(); });
  var cp = document.getElementById('sv-copy');
  if (cp) cp.addEventListener('click', function () {
    var t = cp.dataset.text || '';
    (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject()).then(function () { cp.textContent = 'Copied'; },
      function () { var a = document.createElement('textarea'); a.value = t; document.body.appendChild(a); a.select(); document.execCommand('copy'); a.remove(); cp.textContent = 'Copied'; });
    setTimeout(function () { cp.textContent = 'Copy report'; }, 2000);
  });
})();
(function () {   // Line status: fresh every 30 seconds while the page is open (only while nobody is typing)
  var g = document.getElementById('sv-lines');
  if (!g) return;
  setInterval(function () {
    if (document.hidden) return;
    fetch(location.href, { credentials: 'same-origin' }).then(function (r) { return r.text(); }).then(function (h) {
      var d = new DOMParser().parseFromString(h, 'text/html');
      var n = d.getElementById('sv-lines'), k = d.querySelector('.sv-kpis'), mk = document.querySelector('.sv-kpis');
      if (n) g.innerHTML = n.innerHTML;
      if (k && mk) mk.innerHTML = k.innerHTML;
    }).catch(function () {});
  }, (+g.dataset.refresh || 30) * 1000);
})();
(function () {   // History builder: show the next empty paper-log row
  var b = document.getElementById('sv-addrow');
  if (!b) return;
  b.addEventListener('click', function () {
    var r = document.querySelector('.sv-rows tr[hidden]');
    if (!r) { b.disabled = true; b.textContent = 'No more rows: save, then add the rest'; return; }
    r.hidden = false;
    var i = r.querySelector('input');
    if (i) i.focus();
    if (!document.querySelector('.sv-rows tr[hidden]')) b.disabled = true;
  });
})();

// Supervisor › Review & approve: tick logs (the header box ticks every one, Shift-click a range), then approve them together
(function () {
  var f = document.getElementById("dbatch");
  if (!f) return;
  var all = document.getElementById("dball"), n = document.getElementById("dbn"), go = document.getElementById("dbgo"), del = document.getElementById("dbdel");
  function boxes() { return [].slice.call(document.querySelectorAll('input[name="ids"][form="dbatch"]')); }
  function upd() {
    var list = boxes(), k = list.filter(function (b) { return b.checked; }).length;
    n.textContent = k; go.disabled = !k; if (del) del.disabled = !k;
    if (all) { all.checked = !!k && k === list.length; all.indeterminate = !!k && k < list.length; }
  }
  if (all) all.addEventListener("change", function () { boxes().forEach(function (b) { b.checked = all.checked; }); upd(); });
  document.addEventListener("change", function (e) { if (e.target.matches('input[name="ids"]')) upd(); });
  var last = null;
  document.addEventListener("click", function (e) {
    var b = e.target;
    if (!b.matches || !b.matches('input[name="ids"]')) return;
    if (e.shiftKey && last) {
      var list = boxes(), a = list.indexOf(last), c = list.indexOf(b);
      list.slice(Math.min(a, c), Math.max(a, c) + 1).forEach(function (x) { x.checked = b.checked; });
      upd();
    }
    last = b;
  });
  upd();
})();
(function () {   // History filters: a date, list or tick box changed shows the list for it (typed words wait for Enter or Show)
  document.querySelectorAll('form.sv-filter[method="get"]').forEach(function (f) {
    var t;
    f.addEventListener('change', function (e) {
      var el = e.target;
      if (!el.matches('select, input[type=date], input[type=checkbox]')) return;
      if (el.type === 'date' && !/^(19|20)\d\d-\d\d-\d\d$/.test(el.value)) return;   // a date still being typed
      clearTimeout(t);
      t = setTimeout(function () { f.requestSubmit ? f.requestSubmit() : f.submit(); }, 400);
    });
  });
})();

(function () {   // History builder › a log's page: open the record the page came back to (after saving it)
  var id = decodeURIComponent(location.hash.slice(1)), el = id && document.getElementById(id);
  for (var d = el; d; d = d.parentElement) if (d.tagName === "DETAILS") d.open = true;
  if (el) el.scrollIntoView({block: "center"});
})();

(function () {   // S2K posting: tick entries one by one, a whole MO at once, or everything shown (Shift-click a range)
  var f = document.getElementById("s2kmark"), go = document.getElementById("s2kgo");
  if (!f || !go) return;
  var all = document.getElementById("s2kall"), n = document.getElementById("s2kn"), last = null;
  function ones(el) { return [].slice.call(el.querySelectorAll('input[name="e"]')); }
  function state(box, list) {
    var k = list.filter(function (b) { return b.checked; }).length;
    if (box) { box.checked = !!k && k === list.length; box.indeterminate = !!k && k < list.length; }
    return k;
  }
  function upd() {
    f.querySelectorAll(".s2k-row").forEach(function (r) { state(r, ones(r.closest("tr"))); });
    var k = state(all, ones(f));
    go.disabled = !k; go.textContent = k ? "Mark " + k + " as posted" : "Mark ticked as posted";
    n.textContent = k ? "only once they're in S2K" : "Tick what you've entered in S2K";
  }
  f.addEventListener("click", function (e) {
    var b = e.target;
    if (b.matches && b.matches('input[name="e"]')) {
      if (e.shiftKey && last) {
        var l = ones(f), a = l.indexOf(last), c = l.indexOf(b);
        l.slice(Math.min(a, c), Math.max(a, c) + 1).forEach(function (x) { x.checked = b.checked; });
      }
      last = b;
    }
  });
  f.addEventListener("change", function (e) {
    var b = e.target;
    if (b === all) ones(f).forEach(function (x) { x.checked = all.checked; });
    else if (b.classList.contains("s2k-row")) ones(b.closest("tr")).forEach(function (x) { x.checked = b.checked; });
    upd();
  });
  upd();
})();

(function () {   // History builder: an MO picked from the list brings its part
  document.addEventListener("change", function (e) {
    var b = e.target, l = b.matches && b.matches('input[list^="mo-"]') && b.list;
    if (!l) return;
    var o = [].slice.call(l.options).find(function (x) { return x.value === b.value.trim(); });
    var f = b.form, part = f && f.querySelector('input[name="' + b.name.replace(/^mo/, "item") + '"]');
    if (o && part && o.dataset.part) { part.value = o.dataset.part; part.dispatchEvent(new Event("input", { bubbles: true })); }
  });
})();
(function () {   // History builder › a log's page: one form is saved at a time, so what's typed in the others is kept and put back
  if (!/^\/supervisor\/build\/\d+\/$/.test(location.pathname)) return;
  var KEY = "sv-draft:" + location.pathname, forms = [].slice.call(document.querySelectorAll("form.sv-form"));
  function id(f) { var a = f.getAttribute("action") || "paper", x = f.querySelector("[name=action]"); return a + "|" + (x && f.classList.contains("sv-cut") ? x.value : ""); }
  function boxes(f) { return [].slice.call(f.elements).filter(function (b) { return b.name && (b.type !== "hidden" || /^recipe_/.test(b.name)) && b.type !== "submit" && b.tagName !== "BUTTON"; }); }
  function val(b) { return b.type === "checkbox" ? (b.checked ? "1" : "") : b.value; }
  function was(b) { return b.type === "checkbox" ? (b.defaultChecked ? "1" : "") : b.tagName === "SELECT" ? ([].slice.call(b.options).find(function (o) { return o.defaultSelected; }) || b.options[0] || { value: "" }).value : b.defaultValue; }
  function changed(f) { var o = {}; boxes(f).forEach(function (b) { if (val(b) !== was(b) || f.dataset.posted && val(b)) o[b.name] = val(b); }); return o; }
  var sent = null, skip = null;
  try { var kept = JSON.parse(sessionStorage.getItem(KEY) || "null"); sessionStorage.removeItem(KEY); } catch (e) { kept = null; }
  if (kept) {
    var n = 0;
    forms.forEach(function (f) {
      var o = kept[id(f)];
      if (!o) return;
      boxes(f).forEach(function (b) {
        if (!(b.name in o) || val(b) === o[b.name]) return;
        if (b.type === "checkbox") b.checked = !!o[b.name]; else b.value = o[b.name];
        if (b.type !== "hidden") b.classList.add("sv-unsaved"); n++;
        var tr = b.closest("tr[hidden]"); if (tr) tr.hidden = false;
        for (var d = b; d; d = d.parentElement) if (d.tagName === "DETAILS") d.open = true;
      });
    });
    if (n) {
      var p = document.createElement("div"); p.className = "flash"; p.setAttribute("role", "status");
      p.textContent = "What you had typed in the other boxes is still here (outlined). It isn't saved until you press Save there.";
      var h = document.querySelector(".sv-kpis"); h.parentNode.insertBefore(p, h);
    }
  }
  document.addEventListener("submit", function (e) {
    var o = {};
    sent = e.target; skip = id(sent);
    forms.forEach(function (f) { if (f !== sent) { var c = changed(f); if (Object.keys(c).length) o[id(f)] = c; } });
    // the operator log's own Split and a refused Save come back with its rows as typed (the server sends them)
    try { if (Object.keys(o).length) sessionStorage.setItem(KEY, JSON.stringify(o)); else sessionStorage.removeItem(KEY); } catch (x) { /* no storage: as before */ }
  });
  window.addEventListener("beforeunload", function (e) {   // leaving the page any other way with something typed: ask first
    if (sent) return;
    if (forms.some(function (f) { return Object.keys(changed(f)).length; })) { e.preventDefault(); e.returnValue = ""; }
  });
})();
