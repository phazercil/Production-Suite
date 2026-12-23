/* Production Suite: keeps the Labor Calculator's budgets on the server instead of in one browser.
   Budget A is the plant's plan (the Scheduler uses it); budget B is a second budget to compare.
   The calculator calls LaborSync.boot() when it starts, LaborSync.save(state, budget) after every change,
   and LaborSync.read(budget) / write(budget, data) where it used to read and write this browser's storage. */
(function () {
  'use strict';
  var S = { user: '', timer: null, retry: null, blocked: false, migrate: null,
            B: { A: { version: 0, data: null, pending: null, inflight: null }, B: { version: 0, data: null, pending: null, inflight: null } } };

  function csrf() { var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ''; }
  function fmt(iso) { try { return new Date(iso).toLocaleString([], { month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' }); } catch (e) { return ''; } }
  function status(kind, text) {
    var el = document.getElementById('labor-sync');
    if (el) { el.textContent = text; el.setAttribute('data-state', kind); }
  }
  function toast(msg, kind) {
    if (typeof window.showToast === 'function') window.showToast(msg, kind || 'info'); else console.log(msg);
  }
  function post(url, obj) {
    return fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify(obj) }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { j.status = r.status; return j; }); });
  }

  // ---- bars and the PIN box (plain DOM; the page's own styles don't reach them)
  function bar(id, text, buttons, tone) {
    var old = document.getElementById(id); if (old) old.remove();
    var d = document.createElement('div');
    d.id = id;
    d.setAttribute('role', 'alert');
    d.style.cssText = 'position:fixed;left:50%;top:60px;transform:translateX(-50%);z-index:9999;max-width:min(680px,94vw);padding:12px 16px;border-radius:10px;' +
      'font:600 14px system-ui,Segoe UI,sans-serif;display:flex;gap:10px;align-items:center;flex-wrap:wrap;box-shadow:0 8px 24px rgba(0,0,0,.25);' +
      (tone === 'bad' ? 'background:#7f1d1d;color:#fff' : 'background:#78350f;color:#fff');
    var t = document.createElement('span'); t.textContent = text; t.style.flex = '1 1 260px'; d.appendChild(t);
    (buttons || []).forEach(function (b) {
      var x = document.createElement('button'); x.type = 'button'; x.textContent = b[0];
      x.style.cssText = 'background:#fff;color:#111;border:0;border-radius:7px;padding:7px 12px;font:600 13px system-ui,sans-serif;cursor:pointer';
      x.addEventListener('click', b[1]); d.appendChild(x);
    });
    document.body.appendChild(d);
    return d;
  }
  function clearBar(id) { var o = document.getElementById(id); if (o) o.remove(); }

  function askPin(note) {
    if (document.getElementById('labor-pin')) return;
    var w = document.createElement('div');
    w.id = 'labor-pin';
    w.style.cssText = 'position:fixed;inset:0;z-index:10000;background:rgba(15,23,42,.6);display:flex;align-items:center;justify-content:center;padding:16px';
    w.innerHTML = '<form style="background:#fff;color:#0f172a;border-radius:12px;padding:22px;width:min(360px,94vw);font:14px system-ui,Segoe UI,sans-serif;box-shadow:0 12px 40px rgba(0,0,0,.35)">' +
      '<div style="font-weight:700;font-size:16px;margin-bottom:6px">Shift lead PIN</div>' +
      '<div id="labor-pin-note" style="color:#475569;margin-bottom:12px"></div>' +
      '<input id="labor-pin-in" type="password" inputmode="numeric" autocomplete="off" style="width:100%;font-size:20px;padding:10px;border:1px solid #cbd5e1;border-radius:8px">' +
      '<div id="labor-pin-err" style="color:#b91c1c;min-height:20px;margin-top:6px"></div>' +
      '<button type="submit" style="width:100%;margin-top:4px;background:#2563eb;color:#fff;border:0;border-radius:8px;padding:11px;font-weight:700;font-size:15px;cursor:pointer">Log in and save</button></form>';
    document.body.appendChild(w);
    w.querySelector('#labor-pin-note').textContent = note || 'You were logged out. Your changes are kept on this screen; log in to save them.';
    var inp = w.querySelector('#labor-pin-in'); inp.focus();
    w.querySelector('form').addEventListener('submit', function (e) {
      e.preventDefault();
      post('/api/hmi/login', { pin: inp.value, perm: 'labor.edit' }).then(function (r) {
        if (r.ok && r.me) { w.remove(); S.blocked = false; flushAll(); }
        else { w.querySelector('#labor-pin-err').textContent = r.error || 'That PIN is not a shift lead PIN.'; inp.select(); }
      }).catch(function () { w.querySelector('#labor-pin-err').textContent = 'The server is not answering. Try again.'; });
    });
  }

  // ---- the Team list, offered for the names on crew slots
  function peopleList(suite) {
    var people = (suite && suite.people) || [];
    var add = function () {
      var dl = document.getElementById('suite-people') || document.createElement('datalist');
      dl.id = 'suite-people'; dl.innerHTML = '';
      people.forEach(function (n) { var o = document.createElement('option'); o.value = n; dl.appendChild(o); });
      document.body.appendChild(dl);
    };
    if (document.body) add(); else document.addEventListener('DOMContentLoaded', add);
  }
  function active() { try { return localStorage.getItem('MFG_AB_ACTIVE') === 'B' ? 'B' : 'A'; } catch (e) { return 'A'; } }
  function copy(o) { return o == null ? null : JSON.parse(JSON.stringify(o)); }

  // ---- saving (each budget on its own)
  function send(which, force) {
    var b = S.B[which];
    if (b.inflight) return b.inflight.then(function () { return send(which, force); });
    if (!b.pending || S.blocked) return Promise.resolve(!b.pending);
    var data = b.pending; b.pending = null;
    clearTimeout(S.retry);
    status('saving', 'Saving…');
    b.inflight = post('/api/labor/save', { budget: which, version: b.version, data: data, force: !!force }).then(function (r) {
      b.inflight = null;
      if (r.ok) {
        b.version = r.version; b.data = data;
        clearBar('labor-conflict'); clearBar('labor-offline');
        status('saved', 'Saved ' + fmt(r.updatedAt));
        if (S.migrate && which === 'A') { try { S.migrate.forEach(function (k) { localStorage.removeItem(k); }); } catch (e) {} S.migrate = null; }
        if (r.suiteChanged && !b.pending && which === active()) {   // the server put the suite's lines / shifts back in: show them
          toast('Line names, stages and shifts come from the suite (Scheduler › Lines & Shifts). Showing the current ones. Each line keeps the hourly rate of this plan.', 'info');
          setTimeout(function again() {   // not while something is being typed or still has to be saved
            var el = document.activeElement;
            if (S.B.A.pending || S.B.B.pending || S.B.A.inflight || S.B.B.inflight || S.blocked || (el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) { setTimeout(again, 1000); return; }
            window.onbeforeunload = null; location.reload();
          }, 1500);
        }
        return b.pending ? send(which) : true;
      }
      if (!b.pending) b.pending = data;
      if (r.conflict) {
        S.blocked = true;
        status('error', 'Not saved');
        bar('labor-conflict', (r.updatedBy || 'Someone') + ' changed budget ' + which + ' on another screen' + (r.updatedAt ? ' at ' + fmt(r.updatedAt) : '') +
          '. Your latest change is not saved.', [
          ['Load their version', function () { b.pending = null; window.onbeforeunload = null; location.reload(); }],
          ['Keep mine', function () { S.blocked = false; clearBar('labor-conflict'); send(which, true); }]], 'warn');
        return false;
      }
      if (r.login || r.status === 403) { S.blocked = true; status('error', 'Not saved'); askPin(r.error); return false; }
      if (r.status === 400) { status('error', 'Not saved'); toast('Not saved: ' + (r.error || 'the server refused the plan.'), 'error'); b.pending = null; return false; }
      throw new Error(r.error || ('HTTP ' + r.status));
    }).catch(function () {
      b.inflight = null;
      if (!b.pending) b.pending = data;
      status('error', 'Not saved, retrying');
      bar('labor-offline', 'The server is not answering, so your latest change is not saved yet. It will keep trying.', [['Try now', flushAll]], 'bad');
      S.retry = setTimeout(flushAll, 10000);
      return false;
    });
    return b.inflight;
  }
  function flushAll() { clearTimeout(S.timer); return send('A').then(function (a) { return send('B').then(function (b) { return a && b; }); }); }

  window.LaborSync = {
    boot: function (oldKey) {
      var b = JSON.parse(document.getElementById('labor-boot').textContent || '{}');
      S.user = b.user || '';
      ['A', 'B'].forEach(function (k) { var x = (b.budgets || {})[k] || {}; S.B[k].version = x.version || 0; S.B[k].data = x.data || null; });
      peopleList((S.B.A.data || b.starter || {}).suite);
      (b.syncNotes || []).forEach(function (n) { setTimeout(function () { toast(n, 'info'); }, 800); });
      // Nothing on the server yet: bring over budgets the stand-alone calculator saved in this browser, if any.
      if (!S.B.A.version) {
        try {
          var keys = [], found = false;
          [['A', oldKey], ['B', oldKey + '__B']].forEach(function (p) {
            var t = localStorage.getItem(p[1]);
            if (t) { S.B[p[0]].data = JSON.parse(t); S.B[p[0]].pending = S.B[p[0]].data; keys.push(p[1]); found = true; }
          });
          if (found) {
            S.migrate = keys;
            setTimeout(function () { flushAll().then(function (ok) { if (ok) toast('Moved the labor budgets saved in this browser to the server. Every shift lead now sees the same budgets.', 'success'); }); }, 300);
          }
        } catch (e) { }
      }
      var cur = S.B[active()];
      var x = (b.budgets || {})[active()] || {};
      status('saved', cur.version ? 'Saved ' + (x.updatedAt ? fmt(x.updatedAt) : '') + (x.updatedBy ? ' by ' + x.updatedBy : '') : 'Not saved yet');
      return copy(cur.data) || copy(b.starter) || null;
    },
    read: function (which) { return copy(S.B[which === 'B' ? 'B' : 'A'].data); },
    write: function (which, data) { which = which === 'B' ? 'B' : 'A'; S.B[which].data = copy(data); S.B[which].pending = copy(data); return send(which); },
    save: function (state, which) {
      which = which === 'B' ? 'B' : (which === 'A' ? 'A' : active());
      S.B[which].pending = copy(state); S.B[which].data = copy(state);
      clearTimeout(S.timer);
      if (S.importing) {   // an imported file: save it now and say whether the server has it
        S.importing = false;
        status('saving', 'Saving…');
        flushAll().then(function (ok) {
          if (ok) toast('Imported plan saved on the server (budget ' + which + ').', 'success');
          else toast('The imported plan is on this screen but NOT saved on the server yet. See the message at the top before leaving this page.', 'error');
        });
        return;
      }
      status('pending', 'Saving…');
      S.timer = setTimeout(flushAll, 1200);
    },
    flush: flushAll,
    showHistory: function () {
      flushAll().then(function () { return fetch('/api/labor/history?budget=' + active(), { credentials: 'same-origin' }); })
        .then(function (r) { return r.json(); }).then(function (r) {
          if (!r.ok) { toast(r.error || 'Could not load the saved versions.', 'error'); if (r.login) askPin(r.error); return; }
          var w = document.createElement('div');
          w.id = 'labor-history';
          w.style.cssText = 'position:fixed;inset:0;z-index:10000;background:rgba(15,23,42,.6);display:flex;align-items:center;justify-content:center;padding:16px';
          var c = document.createElement('div');
          c.style.cssText = 'background:#fff;color:#0f172a;border-radius:12px;padding:20px;width:min(520px,94vw);max-height:80vh;overflow:auto;font:14px system-ui,Segoe UI,sans-serif';
          var h = document.createElement('div'); h.style.cssText = 'font-weight:700;font-size:16px;margin-bottom:4px'; h.textContent = 'Saved versions of budget ' + active();
          var sub = document.createElement('div'); sub.style.cssText = 'color:#475569;margin-bottom:12px';
          sub.textContent = 'Every save is kept (the last 200). Restoring one makes it the current plan; the plan you have now stays in this list.';
          c.appendChild(h); c.appendChild(sub);
          if (!r.items.length) { var e = document.createElement('div'); e.textContent = 'No saves yet.'; c.appendChild(e); }
          r.items.forEach(function (it, i) {
            var row = document.createElement('div');
            row.style.cssText = 'display:flex;gap:10px;align-items:center;padding:8px 0;border-top:1px solid #e2e8f0';
            var t = document.createElement('span'); t.style.flex = '1';
            t.textContent = 'v' + it.version + ' · ' + fmt(it.at) + ' · ' + (it.by || '') + (i === 0 ? '  (current)' : '');
            row.appendChild(t);
            if (i > 0) {
              var b = document.createElement('button'); b.type = 'button'; b.textContent = 'Restore';
              b.style.cssText = 'background:#2563eb;color:#fff;border:0;border-radius:7px;padding:6px 12px;font-weight:600;cursor:pointer';
              b.addEventListener('click', function () {
                if (!confirm('Restore version ' + it.version + ' from ' + fmt(it.at) + '?')) return;
                post('/api/labor/restore', { id: it.id }).then(function (x) {
                  if (x.ok) { window.onbeforeunload = null; location.reload(); } else toast(x.error || 'Could not restore.', 'error');
                });
              });
              row.appendChild(b);
            }
            c.appendChild(row);
          });
          var close = document.createElement('button'); close.type = 'button'; close.textContent = 'Close';
          close.style.cssText = 'margin-top:12px;background:#e2e8f0;border:0;border-radius:7px;padding:8px 14px;font-weight:600;cursor:pointer';
          close.addEventListener('click', function () { w.remove(); });
          c.appendChild(close); w.appendChild(c);
          w.addEventListener('click', function (ev) { if (ev.target === w) w.remove(); });
          document.body.appendChild(w);
        }).catch(function () { toast('The server is not answering.', 'error'); });
    }
  };

  window.addEventListener('beforeunload', function (e) {
    if (S.B.A.pending || S.B.B.pending || S.B.A.inflight || S.B.B.inflight) { flushAll(); e.preventDefault(); e.returnValue = ''; return ''; }
  });
  document.addEventListener('DOMContentLoaded', function () {
    // Import JSON: the next save is the imported plan, sent at once (not after the usual pause)
    var imp = window.importJSONState;
    if (typeof imp === 'function') window.importJSONState = function (e) {
      S.importing = true; setTimeout(function () { S.importing = false; }, 15000);
      return imp.apply(this, arguments);
    };
    var out = document.getElementById('labor-logout');
    if (out) out.addEventListener('click', function () {
      flushAll().then(function () { return post('/api/hmi/logout', {}); }).then(function () { window.onbeforeunload = null; location.href = location.pathname; });
    });
  });
})();
