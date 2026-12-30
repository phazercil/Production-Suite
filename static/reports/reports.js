/* Reports: line summary with drill up / down. The server does every calculation (reports/engine.py);
   this page only draws what /api/report sends and remembers where you are in the address (#scope=...&period=...). */
(function () {
  'use strict';
  const $ = s => document.querySelector(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const n0 = v => v == null ? '—' : Math.round(v).toLocaleString();
  const n1 = v => v == null ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: 1 });
  const pct = v => v == null ? '—' : `${Number(v).toFixed(1)}%`;
  const money = (v, d = 2) => v == null ? '—' : '$' + Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  const hrs = m => m == null ? '—' : (m / 60).toLocaleString(undefined, { maximumFractionDigits: 1 }) + ' h';
  function csrf() { const m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/); return m ? decodeURIComponent(m[1]) : ''; }
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  // today's date at the plant (the top bar's clock carries the plant's time zone), not on this screen's own clock
  function plantToday() {
    const tz = document.querySelector('[data-clock]')?.dataset.tz, o = { year: 'numeric', month: '2-digit', day: '2-digit' };
    let f;
    try { f = new Intl.DateTimeFormat('en-CA', { ...o, timeZone: tz || undefined }); } catch (e) { f = new Intl.DateTimeFormat('en-CA', o); }
    const p = {}; f.formatToParts(new Date()).forEach(x => { p[x.type] = +x.value; });
    return new Date(p.year, p.month - 1, p.day);
  }

  let R = null, picking = false, gp = null, turns = 0, shown = '', updating = false;
  function state() {
    const h = new URLSearchParams(location.hash.slice(1));
    const t = plantToday();
    return { scope: h.get('scope') || 'plant', period: h.get('period') || `month:${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, '0')}`,
             by: h.get('by') || '', who: h.get('who') };   // by=operator: a row per person; who: one person's records
  }
  function go(scope, period, extra) {
    const s = { ...state(), ...(extra || {}) };
    const h = new URLSearchParams({ scope: scope || s.scope, period: period || s.period });
    if (s.by) h.set('by', s.by);
    if (s.who != null) h.set('who', s.who);
    if (location.hash.slice(1) !== h.toString()) location.hash = h.toString(); else load();
  }
  function shift(period, dir) {
    const [k, v] = period.split(':');
    if (k === 'range') {   // the same number of days, before or after
      const [a, b] = v.split('..').map(x => { const [y, m, d] = x.split('-').map(Number); return [y, m - 1, d]; });
      const n = dir * (Math.round((Date.UTC(...b) - Date.UTC(...a)) / 864e5) + 1), move = x => iso(new Date(x[0], x[1], x[2] + n));
      return `range:${move(a)}..${move(b)}`;
    }
    if (k === 'year') return `year:${+v + dir}`;
    if (k === 'month') { const [y, m] = v.split('-').map(Number); const d = new Date(y, m - 1 + dir, 1); return `month:${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`; }
    const [y, m, d] = v.split('-').map(Number); const dt = new Date(y, m - 1, d + dir * (k === 'week' ? 7 : 1)); return `${k}:${iso(dt)}`;
  }

  async function load() {
    const s = state();
    const turn = ++turns, box = $('#rp-body');
    box.style.opacity = .6;
    let r;
    const q = new URLSearchParams({ scope: s.scope, period: s.period });
    if (s.by) q.set('by', s.by);
    if (s.who != null) q.set('who', s.who);
    // the figures as last worked out show at once (with their time), until the new ones are in
    if (shown !== q.toString()) fetch(`/api/report?${q}&last=1`, { credentials: 'same-origin' }).then(x => x.json()).then(old => {
      if (turn !== turns || r || !old.ok || old.none) return;
      R = old; gp = null; updating = true; draw(); box.style.opacity = 1;
    }).catch(() => {});
    try { r = await (await fetch(`/api/report?${q}`, { credentials: 'same-origin' })).json(); }
    catch (e) { r = null; }
    if (turn !== turns) return;   // somewhere else was opened meanwhile
    updating = false;
    if (!r) { shown = ''; $('#rp-body').innerHTML = '<p class="bad">The server is not answering. Try again.</p>'; $('#rp-body').style.opacity = 1; return; }
    $('#rp-body').style.opacity = 1;
    if (!r.ok) { $('#rp-body').innerHTML = `<p class="bad">${esc(r.error)}</p>`; return; }
    R = r; shown = q.toString(); draw();
    if (r.grafana.ready && r.grafana.panels.length) loadGrafana(); else gp = null;
  }

  function crumbs(list, onKey) {
    return list.map((c, i) => i === list.length - 1 ? `<span class="cur">${esc(c.label)}</span>` : `<a href="#" data-${onKey}="${esc(c.key)}">${esc(c.label)}</a><span class="sep">›</span>`).join('');
  }

  function draw() {
    const T = R.total, L = R.labor && R.lead;
    const W = R.scope.who, byOp = R.scope.by === 'operator';
    $('#scopeCrumbs').innerHTML = crumbs(R.scope.crumbs, 'scope') + (W != null ? ` <span class="rp-who">Operator: <b>${esc(W)}</b> <button type="button" class="btn ghost" data-nowho title="Back to everyone">✕</button></span>` : '');
    // the quick button for the period on screen shows as picked (Today only when it is today)
    document.querySelectorAll('.seg [data-q]').forEach(b => b.setAttribute('aria-pressed', String(quick(b.dataset.q) === state().period)));
    const box = $('#rp-range');   // (dates being typed stay when the figures refresh)
    if (box.dataset.shown !== R.period.key) { box.dataset.shown = R.period.key; $('#rp-from').value = R.period.from; $('#rp-to').value = R.period.to; }
    $('#periodCrumbs').innerHTML = crumbs(R.period.crumbs, 'period') + (R.period.week && R.period.kind === 'day' ? ` <a href="#" data-period="${esc(R.period.week)}" style="font-size:13px">(week)</a>` : '');
    const isMo = R.scope.level === 'mo';
    // by stage (reports/engine.py by_stage): one line each when the scope has more than one stage
    const stageWords = (S, f) => S && S.length > 1 ? S.map(x => `${esc(x.label)}: ${f(x)}`).join('<br>') : '';
    const stageTput = S => {
      const ok = (S || []).filter(x => x.perHr != null);
      if (!ok.length) return kpi('Machine throughput', '—', 'filters per machine, per hour it was running');
      if (ok.length === 1) return kpi('Machine throughput', `${n0(ok[0].perHr)}/hr`, `filters per machine, per hour it was running · ${esc(ok[0].label)}`);
      return kpi('Machine throughput', 'by stage', ok.map(x => `${esc(x.label)}: <b>${n0(x.perHr)}/hr</b>`).join('<br>') + '<br>filters per machine, per hour it was running');
    };
    const kpi = (label, val, sub = '') => `<div class="kpi"><span>${label}</span><b>${val}</b>${sub ? `<small>${sub}</small>` : ''}</div>`;
    const kpis = [
      kpi('Filters made', n0(T.units), stageWords(T.byStage, x => n0(x.units))),
      isMo ? kpi('Run time', hrs(T.obs)) : T.avail != null
        ? kpi('Availability', `<span class="${T.avail >= 85 ? 'ok' : T.avail >= 70 ? 'warn' : 'bad'}">${pct(T.avail)}</span>`,
              `${hrs(T.runPlan)} running of ${hrs(T.planned)} planned` + (T.runOut ? ` · ${hrs(T.runOut)} more running outside it (between shifts, breaks${T.runStart ? `, ${n0(T.runStart)} min of it in start-up` : ''})` : '') + (T.lowCoverage ? ` · <span class="bad" title="Minutes with no readings from the line: the figures may be off">readings for only ${pct(T.coverage)} of it</span>` : ''))
        : kpi('Uptime', `<span class="${T.uptime == null ? '' : T.uptime >= 85 ? 'ok' : T.uptime >= 70 ? 'warn' : 'bad'}">${pct(T.uptime)}</span>`, `${hrs(T.run)} running of ${hrs(T.obs)} observed`),
      kpi('Downtime', hrs(T.down), T.reasons[0] ? `Top: ${esc(T.reasons[0].reason)}` : ''),
      isMo ? '' : kpi('Changeovers', n0(T.cos), T.cos ? `${hrs(T.coMin)} in all · ${n0(T.coMin / T.cos)} min each` : ''),
      isMo ? '' : kpi('OEE', `<span class="${T.oeeLevel || ''}">${pct(T.oee)}</span>`, `${T.availBasis === 'planned' ? 'availability ' + pct(T.avail) : 'uptime (observed) ' + pct(T.uptime)} × ${T.oeeBasis === 'throughput' ? 'throughput ' + pct(T.tput) + ' (speed ' + pct(T.perf) + ')' : 'speed ' + pct(T.perf) + ' (no throughput: needs a counter and each part\'s pleat count)'} × good ${pct(T.quality)}` + (T.lowCoverage ? ' · incomplete readings' : '')),
      isMo ? '' : kpi('Speed loss', T.speedLossMin == null ? '—' : hrs(T.speedLossMin), T.perf == null ? 'set each line\'s rated speed in Maintenance › Machines' : `running at ${pct(T.perf)} of rated speed`),
      isMo ? '' : stageTput(T.byStage),
      kpi('Operator QC', pct(T.qcPass), `${n0(T.qc)} checks · ${n0(T.qcFail)} failed`),
      T.aq ? kpi('Machine vision QC', pct(T.aqPass), `${n0(T.aq)} measured · ${n0(T.aqFail)} failed`) : '',
      kpi('MOs finished', n0(T.mos), `${n0(T.moQty)} filters`),
      L ? kpi('Crew wages', money(T.laborCost, 0), T.laborPerUnit != null ? `${money(T.laborPerUnit, 4)} per filter` : '') : ''
    ].join('');
    // chart
    // chart: each bar has its number on top and its uptime written underneath, so nothing needs hovering to be read
    const B = R.buckets, max = Math.max(1, ...B.map(b => b.units || 0));
    const short = v => v >= 99950 ? `${Math.round(v / 1000)}k` : v >= 1000 && B.length > 14 ? `${(v / 1000).toFixed(1).replace('.0', '')}k` : n0(v);
    const made = B.filter(b => !b.future && b.units > 0), avg = made.length > 1 ? made.reduce((a, b) => a + b.units, 0) / made.length : null;
    const level = u => u >= 85 ? 'ok' : u >= 70 ? 'warn' : 'bad';
    const chart = `<div class="card"><h2>Filters made · ${esc(R.period.label)}</h2>${R.period.hidden ? `<p class="muted" style="margin:0 0 6px;font-size:13px">Records from before ${esc(R.period.hidden.replace(/^(\d+)-0?(\d+)-0?(\d+)$/, '$2/$3/$1'))} are hidden (Supervisor › Rules).</p>` : ''}<div class="chart">${B.map(b => {
      const h = b.future ? 0 : Math.max(1, (b.units || 0) / max * 100);
      const tip = b.future ? `${b.label}: still to come` : `${b.label}: ${n0(b.units)} filters · uptime ${pct(b.uptime)} · ${hrs(b.down)} down${b.qcFail ? ` · ${b.qcFail} QC fails` : ''}`;
      return `<div class="col ${b.key && !b.future ? 'drill' : ''} ${b.future ? 'future' : ''}" ${b.key && !b.future ? `data-period="${esc(b.key)}"` : ''} title="${esc(tip)}">
        <div class="plot"><b class="v">${b.future || !b.units ? '' : short(b.units)}</b><div class="bar" style="height:${h}%"></div></div><label>${esc(b.label)}</label><span class="up ${b.future || b.uptime == null ? '' : level(b.uptime)}">${b.future ? '' : b.uptime == null ? '—' : `${Math.round(b.uptime)}%`}</span></div>`;
    }).join('')}</div><div class="legend"><span><i style="background:var(--s-accent)"></i>Filters made (number on the bar)</span><span>Under each: uptime, <b class="ok">85% or more</b>, <b class="warn">70 to 84%</b>, <b class="bad">under 70%</b></span>${avg ? `<span>Average ${n0(avg)}, where any were made</span>` : ''}${R.drill.buckets ? '<span>Click a bar to look closer</span>' : ''}</div></div>`;
    // table
    const childName = byOp ? 'Operator' : { plant: 'Line', line: 'Shift', shift: 'MO' }[R.scope.level];
    const cols = byOp ? [['Filters', r => n0(r.units)], ['Running', r => hrs(r.run)], ['Avg speed', r => r.ppmAvg == null ? '—' : `${n1(r.ppmAvg)} ${esc(r.speedUnit)}`],
      ['Uptime', r => pct(r.uptime)], ['Speed', r => pct(r.perf)], ['Throughput', r => pct(r.tput)], ['Filters/min', r => r.fpm == null ? '—' : r.fpm.toFixed(1)], ['Down', r => hrs(r.down)], ['Top reason', r => r.reasons && r.reasons[0] ? esc(r.reasons[0].reason) : '—'],
      ['Changeovers', r => n0(r.cos)], ['Scrap', r => n0(r.scrap)], ['QC pass', r => pct(r.qcPass)], ['MOs done', r => n0(r.mos)]]
      : [['Filters', r => n0(r.units)], ...(R.scope.level === 'shift' ? [['Run time', r => hrs(r.obs)]] : [['OEE', r => `<span class="${r.oeeLevel || ''}">${pct(r.oee)}</span>` + (r.lowCoverage ? ` <span class="rp-warn" tabindex="0" title="${esc(covNote(r))}" aria-label="${esc(covNote(r))}">⚠</span>` : '')], [R.scope.level === 'plant' ? 'Availability' : 'Uptime', r => pct(r.avail != null ? r.avail : r.uptime)], ['Speed', r => pct(r.perf)], ['Good', r => pct(r.quality)], ['Running', r => hrs(r.run)], ['Avg speed', r => r.ppmAvg == null ? `<span class="muted" title="${R.rows.length > 1 ? 'Lines run in different units (P/m, mm/s): no one average' : ''}">—</span>` : `${n1(r.ppmAvg)} <small class="muted">${esc(r.speedUnit)}</small>`], ['Filters/hr', r => r.fph == null ? '—' : n0(r.fph)]]),
      ['Down', r => hrs(r.down)], ['Changeovers', r => n0(r.cos)], ...(T.runStart ? [['Ran in start-up', r => r.runStart ? `${n0(r.runStart)} min` : '—']] : []), ['Top reason', r => r.reasons && r.reasons[0] ? esc(r.reasons[0].reason) : '—'], ['QC pass', r => pct(r.qcPass)],
      ...(T.aq ? [['Vision pass', r => pct(r.aqPass)]] : []), ['MOs done', r => n0(r.mos)], ...(L ? [['Wages', r => money(r.laborCost, 0)], ['$ / filter', r => money(r.laborPerUnit, 4)]] : [])];
    const table = R.rows.length ? `<div class="card"><h2>By ${childName.toLowerCase()}</h2><div class="tw"><table class="rt"><thead><tr><th>${childName}</th>${cols.map(c => `<th>${c[0]}</th>`).join('')}</tr></thead>
      <tbody>${R.rows.map(r => `<tr class="${R.drill.rows ? 'drill' : ''}" data-scope="${esc(r.key)}" ${r.who != null ? `data-who="${esc(r.who)}"` : ''} tabindex="0"><td>${esc(r.label)}</td>${cols.map(c => `<td>${c[1](r)}</td>`).join('')}</tr>`).join('')}</tbody>
      <tfoot><tr><td>Total</td>${cols.map(c => `<td>${c[1](T)}</td>`).join('')}</tr></tfoot></table></div>${R.drill.rows ? '<p class="muted" style="margin:8px 0 0;font-size:13px">Click a row to look closer; use the names at the top to go back up.</p>' : ''}</div>`
      : (isMo ? '' : `<div class="card"><p class="muted">No ${childName.toLowerCase()}s with records in this period.</p></div>`);
    const rmax = Math.max(1, ...T.reasons.map(x => x.min));
    const reasons = T.reasons.length ? `<div class="card"><h2>Downtime by reason</h2><div class="reasons">${T.reasons.map(x => `<div class="r"><span>${esc(x.reason)}</span><i style="width:${x.min / rmax * 100}%"></i><span style="text-align:right">${hrs(x.min)}</span></div>`).join('')}</div>
      <p class="muted" style="font-size:13px;margin:8px 0 0">Planned breaks, lunches and start-up time are not downtime.</p></div>` : '';
    const D = R.downtime || { pareto: [], repeats: [] };
    const pareto = D.pareto.length ? `<div class="card"><h2>Downtime Pareto</h2><table class="rt pareto"><thead><tr><th>Reason</th><th>Stops</th><th>Time</th><th>Share</th><th>Running share</th></tr></thead><tbody>${D.pareto.map(x => `<tr class="${x.cum - x.pct < 80 ? 'vital' : ''}"><td>${esc(x.reason)}</td><td>${n0(x.n)}</td><td>${hrs(x.min)}</td><td><i class="pb" style="width:${x.pct}%"></i> ${n1(x.pct)}%</td><td>${n1(x.cum)}%</td></tr>`).join('')}</tbody></table>
      <p class="muted" style="font-size:13px;margin:8px 0 0">Bold rows are the few reasons that make up the first 80% of the downtime. The stops cost about <b>${n0(D.lostFilters)}</b> filters (each line's own filters per running minute × its downtime)${D.wages != null ? `, and <b>${money(D.wages, 0)}</b> of crew wages paid while stopped` : ''}.${T.lostSpeed > 0 ? ` Running below the target speed cost about <b>${n0(T.lostSpeed)}</b> more.` : ''}</p></div>` : '';
    const CG = T.coGrid || { rows: [] };   // changeovers by machine and shift (reports/engine.py co_grid)
    const coCard = CG.rows.length ? `<div class="card"><h2>Changeovers by machine and shift</h2><div class="tw"><table class="rt"><thead><tr><th>Line</th>${CG.shifts.map(s => `<th>${esc(s)}</th>`).join('')}<th>All</th><th>Time</th><th>Each</th></tr></thead><tbody>${CG.rows.map(r => `<tr><td>${esc(r.line)}</td>${r.n.map(n => `<td>${n0(n)}</td>`).join('')}<td><b>${n0(r.total)}</b></td><td>${hrs(r.mins)}</td><td>${n0(r.mins / r.total)} min</td></tr>`).join('')}</tbody></table></div>
      <p class="muted" style="font-size:13px;margin:8px 0 0">Each changeover counts once, on the shift it finished in. The ones nobody pressed at the kiosk are counted when the machine came back on another recipe.</p></div>` : '';
    // where the line's machine data is missing (reports/engine.py missing_data): planned time with no readings
    const gaps = T.gaps && T.gaps.length ? `<div class="card"><h2>Where the machine data is missing</h2><table class="rt"><thead><tr><th>No readings</th><th>For</th></tr></thead><tbody>${T.gaps.map(g => `<tr><td>${esc(g.label)}</td><td>${hrs(g.min)}</td></tr>`).join('')}</tbody></table>
      <p class="muted" style="font-size:13px;margin:8px 0 0">Planned production time with no minute readings from the line for 5 minutes or more${T.gapsMore ? ` (the longest ${T.gaps.length}; ${n0(T.gapsMore)} shorter ones not listed)` : ''}. Those minutes count as not running. Check the machine data connection (Admin › Connections) and the line's data Pi for those times.</p></div>` : '';
    const BP = T.byPart || [], SP = T.slowParts || [];   // each filter number (reports/engine.py by_part)
    const ofGoal = x => x.speedPct != null ? `${n0(x.speedPct)}%` : '—';
    const spd = x => x.speed != null ? `${n1(x.speed)} / ${x.target != null ? n1(x.target) : '—'} ${esc(x.unit)}` : '—';
    const slow = SP.length ? `<div class="card"><h2>Filters running slower than their speed goal</h2><table class="rt"><thead><tr><th>Filter</th><th>Lines</th><th>Speed / goal</th><th>Of goal</th><th>Filters lost to speed</th><th>Filters made</th></tr></thead><tbody>${SP.map(x => `<tr><td class="mono">${esc(x.part)}</td><td>${esc(x.lines.join(', '))}</td><td>${spd(x)}</td><td>${ofGoal(x)}</td><td>${x.lostSpeed != null ? n0(x.lostSpeed) : '—'}</td><td>${n0(x.units)}</td></tr>`).join('')}</tbody></table>
      <p class="muted" style="font-size:13px;margin:8px 0 0">Average running speed against each filter's goal (its own speed on that line in Quality › Filter catalog, else the machine's rated speed), most filters lost first.</p></div>` : '';
    const parts = BP.length ? `<div class="card"><h2>By filter number</h2><div class="tw"><table class="rt"><thead><tr><th>Filter</th><th>Lines</th><th>Filters made</th><th>Scrap</th><th>Running</th><th>Per running hour</th><th>Speed / goal</th><th>Of goal</th></tr></thead><tbody>${BP.map(x => `<tr><td class="mono">${esc(x.part)}</td><td>${esc(x.lines.join(', '))}</td><td>${n0(x.units)}</td><td>${n0(x.scrap)}</td><td>${hrs(x.run)}</td><td>${x.perHr != null ? n0(x.perHr) : '—'}</td><td>${spd(x)}</td><td>${ofGoal(x)}</td></tr>`).join('')}</tbody></table></div></div>` : '';
    const RB = T.byRecipe || [];   // what was made with each recipe loaded (reports/engine.py by_recipe)
    const recipes = RB.length ? `<div class="card"><h2>Filters made by recipe</h2><table class="rt"><thead><tr><th>Line</th><th>Recipe loaded</th><th>Filters made</th><th>Running</th><th>Per running hour</th></tr></thead><tbody>${RB.map(x => `<tr><td>${esc(x.line)}</td><td class="mono">${esc(x.recipe)}</td><td>${n0(x.units)}</td><td>${hrs(x.run)}</td><td>${x.perHr != null ? n0(x.perHr) : '—'}</td></tr>`).join('')}</tbody></table>
      <p class="muted" style="font-size:13px;margin:8px 0 0">The recipe the machine had loaded each minute, with the filters it made then. Lines that don't send a recipe aren't listed.</p></div>` : '';
    const repeats = D.repeats.length ? `<div class="card"><h2>Repeat stops</h2><p class="muted" style="font-size:13px;margin:0 0 8px">The same reason ${D.repeatAt} or more times on one line in this period: worth a maintenance request or a root-cause look.</p><table class="rt"><thead><tr><th>Line</th><th>Reason</th><th>Times</th><th>Time</th><th>Last</th></tr></thead><tbody>${D.repeats.map(x => `<tr><td>${esc(x.line)}</td><td>${esc(x.reason)}</td><td>${n0(x.n)}</td><td>${hrs(x.min)}</td><td>${esc(new Date(x.last).toLocaleString([], { month: 'numeric', day: 'numeric', hour: 'numeric', minute: '2-digit' }))}</td></tr>`).join('')}</tbody></table></div>` : '';
    const gsec = R.grafana.ready ? `<div class="card"><div style="display:flex;gap:8px;align-items:center"><h2 style="flex:1;margin:0">From Grafana</h2>${R.lead ? '<button class="btn ghost" id="gpick">Choose panels</button>' : ''}</div>
      <div id="gpicker"></div><div id="gpanels">${R.grafana.panels.length ? '<p class="muted">Loading Grafana data…</p>' : `<p class="muted">${R.lead ? 'No Grafana panels chosen for reports yet.' : 'A shift lead can add Grafana panels here.'}</p>`}</div></div>` : '';
    const opsBar = R.ops ? `<div class="rp-by" role="group" aria-label="Break down by"><span>Break down by</span><button type="button" class="btn ${byOp ? 'ghost' : ''}" data-by="" aria-pressed="${!byOp}">${W != null ? 'Their machines' : 'Machine · shift · MO'}</button>${W == null ? `<button type="button" class="btn ${byOp ? '' : 'ghost'}" data-by="operator" aria-pressed="${byOp}">Operator</button>` : ''}
      ${byOp ? '<span class="muted">Each person\'s minutes, filters, downtime, scrap and QC while they were on the machine. Click a person for their own report.</span>' : W != null ? '<span class="muted">Only the minutes, stops, checks and MO runs logged while they were on the machine. Availability against planned time is per machine, so uptime of observed minutes is shown.</span>' : ''}</div>` : '';
    const A = R.alarms;   // alarms the machines reported, and a belt line's time with a bad gap (reports/engine.py alarm_intel)
    const alarms = A ? `<div class="card"><h2>Machine alarms</h2>
      <table class="rt"><thead><tr><th>Line</th><th>Alarms</th><th>Time in alarm</th>${A.gapMin ? '<th>Ran with the gap out of range</th>' : ''}</tr></thead><tbody>${A.byLine.map(x => `<tr><td>${esc(x.line)}</td><td>${n0(x.events)}</td><td>${n0(x.inAlarm)} min</td>${A.gapMin ? `<td>${x.gapMin ? n0(x.gapMin) + ' min' : '—'}</td>` : ''}</tr>`).join('')}</tbody></table>
      ${A.top.length ? `<h3 style="margin:12px 0 6px">Most frequent</h3><table class="rt"><thead><tr><th>Code</th><th>Description</th><th>Times</th><th>Lines</th></tr></thead><tbody>${A.top.map(t => `<tr><td class="mono">${esc(t.code)}</td><td>${esc(t.text || '—')}</td><td>${n0(t.n)}</td><td>${esc(t.lines.join(', '))}</td></tr>`).join('')}</tbody></table>` : ''}
      <p class="muted" style="font-size:13px;margin:8px 0 0">Codes are the PLC's alarm word × 100 + bit (0 is a real alarm). Time in alarm can be while running too: it isn't downtime. Each downtime shows the alarms during it in its record. Maintenance › Error log has every alarm in time order.</p></div>` : '';
    const asOf = R.asOf ? `<p class="rp-asof">Figures as of ${esc(R.asOf)}${updating ? ' · updating…' : ''}</p>` : '';
    $('#rp-body').innerHTML = `${asOf}<div class="kpis">${kpis}</div>${opsBar}${gaps}${chart}${table}<div class="grid2">${reasons}${repeats}</div>${coCard}${pareto}${slow}${parts}${recipes}${alarms}${gsec}`;
    if (gp) drawGrafana();
  }

  async function loadGrafana() {
    const s = state();
    try { gp = await (await fetch(`/api/report/grafana/data?scope=${encodeURIComponent(s.scope)}&period=${encodeURIComponent(s.period)}`, { credentials: 'same-origin' })).json(); }
    catch (e) { gp = { ok: false, error: 'The server is not answering.' }; }
    drawGrafana();
  }
  function spark(points) {
    if (!points || points.length < 2) return '';
    const xs = points.map(p => p[0]), ys = points.map(p => p[1]), x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const X = x => (x - x0) / Math.max(1, x1 - x0) * 300, Y = y => 56 - (y - y0) / Math.max(1e-9, y1 - y0) * 52;
    return `<svg viewBox="0 0 300 60" preserveAspectRatio="none" aria-hidden="true"><polyline fill="none" stroke="#5B9BD5" stroke-width="1.6" points="${points.map(p => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')}"/></svg>`;
  }
  function drawGrafana() {
    const box = $('#gpanels'); if (!box || !gp) return;
    if (!gp.ok) { box.innerHTML = `<p class="bad">${esc(gp.error)}</p>`; return; }
    box.innerHTML = `<div class="grid2">${gp.panels.map(p => `<div class="gp"><h3>${esc(p.title)}</h3>${p.error ? `<p class="bad">${esc(p.error)}</p>` : !p.series.length ? '<p class="muted">No data in this period.</p>' :
      p.series.map(s => `${spark(s.points)}<table><tr><th>${esc(s.name)}</th><th>Last</th><th>Avg</th><th>Min</th><th>Max</th></tr><tr><td></td><td>${n1(s.last)}</td><td>${n1(s.avg)}</td><td>${n1(s.min)}</td><td>${n1(s.max)}</td></tr></table>`).join('')}</div>`).join('')}</div>`;
  }
  async function openPicker() {
    const box = $('#gpicker'); if (!box) return;
    if (picking) { picking = false; box.innerHTML = ''; return; }
    picking = true; box.innerHTML = '<p class="muted">Loading the dashboard…</p>';
    const r = await (await fetch('/api/report/grafana/panels', { credentials: 'same-origin' })).json();
    if (!r.ok) { box.innerHTML = `<p class="bad">${esc(r.error)}</p>`; return; }
    const sel = new Set((R.grafana.panels || []).map(Number));
    box.innerHTML = `<div class="pick">${r.panels.map(p => `<label><input type="checkbox" value="${p.id}" ${sel.has(p.id) ? 'checked' : ''}> ${esc(p.title)}</label>`).join('')}</div><button class="btn" id="gsave">Save</button> <span class="muted" id="gerr"></span>`;
    $('#gsave').onclick = async () => {
      const ids = [...box.querySelectorAll('input:checked')].map(x => +x.value);
      const res = await (await fetch('/api/hmi/cmd', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
        body: JSON.stringify({ name: 'settingSet', p: { k: 'grafana.report', v: ids } }) })).json();
      if (!res.ok) { $('#gerr').textContent = res.error || 'Not saved.'; return; }
      picking = false; load();
    };
  }

  // the period each quick button picks (Today, This week, This month, This year)
  function quick(q) {
    const d = plantToday();
    return q === 'year' ? `year:${d.getFullYear()}` : q === 'month' ? `month:${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` : `${q}:${iso(d)}`;
  }
  // why an OEE has a ⚠: the readings cover too little of the planned time to trust it
  function covNote(r) {
    return `Incomplete machine data: readings for ${pct(r.coverage)} of the ${hrs(r.planned)} planned (under ${R.coverageMin || 90}%). `
      + 'Minutes with no readings count as not running, so this OEE is too low. If the machine was switched off, open that shift log in the History builder and press Log it as downtime, or Ignore. Otherwise check the machine data connection (Admin › Connections).'
      + (r.gaps && r.gaps.length ? '\n\nNo readings:\n' + r.gaps.map(g => `${g.label} (${hrs(g.min)})`).join('\n') + (r.gapsMore ? `\nand ${r.gapsMore} shorter` : '') : '');
  }
  function csv() {
    if (!R) return;
    const head = ['Name', 'Filters', 'OEE %', 'Availability %', 'Uptime %', 'Speed %', 'Throughput %', 'Filters per running min', 'Quality %', 'Speed loss min', 'Running min', 'Observed min', 'Avg speed', 'Speed unit', 'Filters per running hour', 'Down min', 'Changeovers', 'Changeover min', 'Top reason', 'QC checks', 'QC fails', 'Vision measured', 'Vision fails', 'MOs done', ...(R.labor && R.lead ? ['Crew wages', '$ per filter'] : [])];
    const line = r => [r.label, r.units, r.oee, r.avail, r.uptime, r.perf, r.tput, r.fpm, r.quality, r.speedLossMin, r.run, r.obs, r.ppmAvg, r.speedUnit, r.fph, r.down, r.cos, r.coMin, r.reasons && r.reasons[0] ? r.reasons[0].reason : '', r.qc, r.qcFail, r.aq, r.aqFail, r.mos,
      ...(R.labor && R.lead ? [r.laborCost, r.laborPerUnit] : [])];
    const rows = [head, ...R.rows.map(line), line({ ...R.total, label: 'Total' })];
    const text = rows.map(r => r.map(v => { const s = v == null ? '' : String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; }).join(',')).join('\r\n');
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
    a.download = `report ${R.scope.crumbs.map(c => c.label).join(' - ')} ${R.period.label}.csv`.replace(/[\\/:*?"<>|]/g, '');
    document.body.appendChild(a); a.click(); a.remove();
  }

  document.addEventListener('click', e => {
    const t = e.target.closest('[data-who],[data-nowho],[data-by],[data-scope],[data-period],[data-q],#prev,#next,#csv,#gpick');
    if (!t) return;
    if (t.dataset.who != null && t.closest('tr')) { e.preventDefault(); go(null, null, { by: '', who: t.dataset.who }); return; }
    if (t.hasAttribute('data-nowho')) { e.preventDefault(); go(null, null, { who: null, by: 'operator' }); return; }
    if (t.dataset.by != null) { e.preventDefault(); go(null, null, { by: t.dataset.by }); return; }
    if (t.dataset.scope) { e.preventDefault(); if (t.closest('tr') && !(R && R.drill.rows)) return; go(t.dataset.scope, null); return; }
    if (t.dataset.period) { e.preventDefault(); go(null, t.dataset.period); return; }
    if (t.dataset.q) { go(null, quick(t.dataset.q)); return; }
    if (t.id === 'prev' || t.id === 'next') { go(null, shift(state().period, t.id === 'next' ? 1 : -1)); return; }
    if (t.id === 'csv') { csv(); return; }
    if (t.id === 'gpick') { openPicker(); }
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || !e.target.matches('tr.drill')) return;
    if (e.target.dataset.who != null) go(null, null, { by: '', who: e.target.dataset.who }); else go(e.target.dataset.scope, null);
  });
  $('#rp-range').addEventListener('submit', e => {
    e.preventDefault();
    const a = $('#rp-from').value, b = $('#rp-to').value;
    if (document.activeElement) document.activeElement.blur();
    if (a && b) go(null, `range:${a < b ? a : b}..${a < b ? b : a}`);
  });
  window.addEventListener('hashchange', load);
  load();
  setInterval(() => { if (document.visibilityState === 'visible' && !picking) load(); }, 60000);
})();
