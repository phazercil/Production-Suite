"""Pi dropouts: a line's logger stopped reporting to aps.dev, and getting back what it kept (Supervisor › Pi dropouts).

Detecting (watch, once a minute from the ticker). While a Pi can read its machine it sends <LINE>_run_seconds about every 10 seconds,
even when the machine is idle. No new row for Rules › dropoutMin minutes is a dropout, each line on its own, from the last minute one
was seen until the next one comes. New rows are timed by the suite's own clock, so neither the table's time zone nor values that arrive late in a burst matter. A minute the table itself can't be read says nothing about the Pi.
A line that never sent the tag isn't watched.

Kept in the machine errors table with source "dropout" (HIDDEN: never listed as a machine error): start, end (empty: still down), code
(""; "ignored"; "imported") and text (JSON: the lifetime counter before and after, whether the inkjet still sent). Who ignored or
imported it, when and why is in HistoryEdit (kind "dropout").

Importing (load) the CSV the Pi makes with `local_log.py missing`. The report table is read-only and stays so: the values go into the
suite's own minute readings, and only into minutes that have none. So a file can be loaded any number of times, and a value aps.dev
has after all can't be counted twice. Each value goes to the shift log it was read in, not the one it's loaded in; a shift with no log gets
one. Filters come from the counter's steps inside the file. When the line came back in the same shift log, the counter's jump was already
counted in the first minute back: what the file places earlier is taken off that minute."""
import csv
import io
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone as dt_tz

from django.db.models import Q, Sum
from django.utils import timezone

from plant.models import MO, Machine
from plant.util import local

from . import engine, machinedata, stagework
from .engine import cmd, need
from .models import Downtime, LineState, MachineError, MoRun, PpmReading, ShiftRun

SOURCE = "dropout"
PERM = "history.edit"
COMMAND = "cd ~/plc && python3 local_log.py missing"
EXPORT = 'cd ~/plc && python3 local_log.py export "{}" "{}"'
AROUND = timedelta(minutes=5)                                   # added before and after a dropout when exporting everything from it
KEPT_SINCE = datetime(2026, 12, 30, 17, 52, tzinfo=dt_tz.utc)   # 12:52 pm Eastern: the Pis kept no record of their own before this
KEPT_DAYS = 45                                                  # how long a value stays in the Pi's file
TOGETHER = timedelta(minutes=3)                                 # lines that stopped this close to each other stopped together
COLUMNS = {"source", "reportedname", "reportedvalue", "utc", "submitted_at", "clock_ok"}
MIN = timedelta(minutes=1)


# ------------------------------------------------------------------ watching
def code_of(m):
    """The line's code in the report table's tags (BARB for BARB_ppm), "" for a line that isn't read from one."""
    if m.feed_type != "db" or not machinedata.tagged(m):
        return ""
    val = str(((m.feed_src or {})["slotWhere"]["ppm"][0] or {}).get("val") or "")
    return val.split("_", 1)[0].upper() if "_" in val else ""


def lines():
    """{code: machine} for every line a Pi reports."""
    return {c: m for m in Machine.objects.filter(active=True, feed_type="db").order_by("sort", "id") if (c := code_of(m))}


def _extra(d):
    try:
        return json.loads(d.text or "{}")
    except ValueError:
        return {}


def watch(t):
    """One look at every line (the ticker, once a minute)."""
    limit = timedelta(minutes=max(1, float(engine.rules().get("dropoutMin") or 2)))
    tables = defaultdict(dict)
    for code, m in lines().items():
        s = machinedata._src(m)
        col = machinedata.slot_fields(m).get("ppm")
        tables[(s["db"], s.get("table"), s["slotWhere"]["ppm"][0]["col"], col, s.get("orderCol"))][code] = m
    for (db, table, key, value, order), ms_ in tables.items():
        tags = [f"{c}_{x}" for c in ms_ for x in ("run_seconds", "inkjet_count", "lifetime_count")]
        got = machinedata.latest_tags(db, table, key, value, tags, order)   # (can't be read: raises, and nothing is concluded)
        for code, m in ms_.items():
            _look(m, code, got, t, limit)


def _look(m, code, got, t, limit):
    ls, _ = LineState.objects.get_or_create(machine=m)
    st = dict(ls.err_state or {})
    x = dict(st.get("pi") or {})
    mark = lambda tag: str(got[f"{code}_{tag}"][1]) if f"{code}_{tag}" in got else ""
    now_on, ink = mark("run_seconds"), mark("inkjet_count")
    life = got.get(f"{code}_lifetime_count", (None,))[0]
    cur = MachineError.objects.filter(line=m.name, source=SOURCE, end__isnull=True).order_by("-start").first()
    if now_on and now_on != x.get("mark"):   # reporting
        if cur:
            cur.end, cur.text = t, json.dumps({**_extra(cur), "after": machinedata.text(life, 20) if life is not None else ""})
            cur.save(update_fields=["end", "text"])
        x = {"mark": now_on, "at": t.isoformat(), "life": machinedata.text(life, 20) if life is not None else x.get("life", ""), "ink": ink}
    elif x.get("mark"):
        since = datetime.fromisoformat(x["at"])
        if not cur and t - since >= limit:
            cur = MachineError.objects.create(machine=m, line=m.name, start=since, source=SOURCE, text=json.dumps({"before": x.get("life", "")}))
        if cur:   # the inkjet still sending, looked at twice: a last row that came with the Pi's own last ones isn't it
            x["inkN"] = x.get("inkN", 0) + 1 if ink and ink != x.get("ink") else 0
            e = _extra(cur)
            if bool(e.get("ink")) != (x["inkN"] >= 2):
                cur.text = json.dumps({**e, "ink": x["inkN"] >= 2})
                cur.save(update_fields=["text"])
        x["ink"] = ink or x.get("ink", "")
    st["pi"] = x
    LineState.objects.filter(pk=ls.pk).update(err_state=st)


# ------------------------------------------------------------------ what the page shows
def listed(days=KEPT_DAYS, open_only=False):
    """The dropouts, still down first, then newest first, each with what to say about it."""
    from supervisor.models import HistoryEdit
    now = timezone.now()
    qs = MachineError.objects.filter(source=SOURCE).filter(Q(end__isnull=True) | Q(end__gte=now - timedelta(days=days)))
    every, codes = list(qs), {m.name: c for c, m in lines().items()}
    rows = [d for d in every if d.end is None and d.code != "ignored"] if open_only else every
    edits = {}
    for e in HistoryEdit.objects.filter(kind=SOURCE, obj_id__in=[d.pk for d in rows]).order_by("t"):
        edits[e.obj_id] = e
    out = []
    for d in rows:
        e = _extra(d)
        with_it = {x.line for x in every if abs(x.start - d.start) <= TOGETHER}
        n = max(1, round(((d.end or now) - d.start).total_seconds() / 60))
        a, b = engine.to_number(e.get("before")), engine.to_number(e.get("after"))
        stamp = lambda t: local(t).strftime("%Y-%m-%d %H:%M")
        out.append({"d": d, "export": EXPORT.format(stamp(d.start - AROUND), stamp(d.end + AROUND + timedelta(seconds=59))) if d.end else "", "code": codes.get(d.line, ""), "mins": n, "long": f"{n // 60} h {n % 60} min" if n >= 60 else f"{n} min", "down": d.end is None,
                    "ink": bool(e.get("ink")), "all": len(codes) > 1 and with_it >= set(codes), "edit": edits.get(d.pk),
                    "before": a, "after": b, "made": int(b - a) if a is not None and b is not None and b >= a else None,
                    "lost": d.end is not None and (d.end <= KEPT_SINCE or d.end < now - timedelta(days=KEPT_DAYS)),
                    "partly": d.start < KEPT_SINCE and (d.end is None or d.end > KEPT_SINCE)})
    return sorted(out, key=lambda x: (not x["down"], -x["d"].start.timestamp()))


def ignored(line, a, b):
    """[(start, end)] of the dropouts on a line someone chose to ignore, touching a…b."""
    return [(s, e or b) for s, e in MachineError.objects.filter(line=line, source=SOURCE, code="ignored", start__lt=b)
            .filter(Q(end__isnull=True) | Q(end__gt=a)).values_list("start", "end")]


def _say(ctx, d, field, old, new, why):
    from supervisor.models import HistoryEdit
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind=SOURCE, obj_id=d.pk, line=d.line, field=field, old=old, new=new, why=why)


@cmd("dropIgnore", PERM)
def drop_ignore(p, ctx):
    """Ignore a dropout (the machine was switched off, say): it isn't flagged any more, and its shift logs don't ask for its missing time.
    p: {id, why, undo}"""
    d = MachineError.objects.select_for_update().filter(pk=engine.to_number(p.get("id")) or 0, source=SOURCE).first()
    need(d, "That dropout is no longer on file.")
    why = " ".join(str(p.get("why") or "").split())[:200]
    if p.get("undo"):
        need(d.code == "ignored", "It isn't ignored.")
        d.code = ""
        _say(ctx, d, "Ignored", "Yes", "Taken back", why)
    else:
        need(why, "Say why it can be ignored (e.g. machine off).")
        need(d.code != "imported", "Its data has been imported, so there's nothing to ignore.")
        d.code = "ignored"
        _say(ctx, d, "Ignored", "", "Yes", why)
    d.save(update_fields=["code"])
    engine.audit(ctx, f"{d.line}: Pi dropout from {engine.fmt_t(d.start)} " + ("isn't ignored any more" if p.get("undo") else f"ignored ({why})"))
    return {"msg": f"{d.line}'s dropout " + ("is flagged again." if p.get("undo") else "is ignored.")}


def _blocks(mins):
    """Minutes (each named by its end) as [(start, end)]."""
    out = []
    for t in mins:
        if out and t - MIN == out[-1][1]:
            out[-1][1] = t
        else:
            out.append([t - MIN, t])
    return out


def _down(sh, mins, reason, ctx, why):
    """A finished log's minutes with no data become downtime with this reason, the ones in a stop or on break left out. Returns the minutes logged."""
    from supervisor.build import kept
    from supervisor.edit import follow, restat, snap, summary
    n, known = 0, [*engine.planned_windows(sh), *Downtime.objects.filter(shift=sh).values_list("start_time", "end_time")]
    for s, e in _blocks(mins):
        for a, b in engine.minus_planned(max(s, sh.start), min(e, sh.end), known):
            d = Downtime.objects.create(shift=sh, line=sh.line, start_time=a, end_time=b, minutes=max(1, round((b - a).total_seconds() / 60)), reason=reason, by=ctx.by)
            follow("downtime", None, snap("downtime", d))
            kept(ctx, "downtime", d, "Added", "", summary("downtime", d), why or "the machine sent no data")
            n += d.minutes
    if n:
        restat(sh)
        engine.audit(ctx, f"{sh.line} log #{sh.pk}: {n} min with no machine data logged as downtime, {reason}" + (f" ({why})" if why else ""))
    return n


def _reason(p):
    said = " ".join(str(p.get("reason") or "").split())[:120]
    need(said, "Pick the reason.")
    return next((r for r in engine.config().get("reasons") or [] if r.lower() == said.lower()), said)


@cmd("histGapDown", PERM)
def hist_gap_down(p, ctx):
    """The machine was switched off, or not run, in the time a finished log has no data for: that time is downtime. p: {id, reason, why}"""
    from supervisor.build import silent
    sh = ShiftRun.objects.select_for_update().select_related("machine").filter(pk=engine.to_number(p.get("id")) or 0).first()
    need(sh, "That shift log is no longer on file.")
    need(not sh.active and sh.end, "That log is still running: this can be done once its shift has ended.")
    reason = _reason(p)
    n = _down(sh, silent(sh), reason, ctx, str(p.get("why") or "").strip()[:200])
    need(n, "All of this log's missing time is in a stop or a break already.")
    return {"msg": f"{n:,} minutes logged as downtime: {reason}."}


@cmd("histGapIgnore", PERM)
def hist_gap_ignore(p, ctx):
    """Stop asking for the time a finished log has no data for. It stays uncounted as running, with no downtime logged. Kept as ignored dropouts,
    which Pi dropouts lists and can take back. p: {id, why}"""
    from supervisor.build import silent
    sh = ShiftRun.objects.select_related("machine").filter(pk=engine.to_number(p.get("id")) or 0).first()
    need(sh, "That shift log is no longer on file.")
    need(not sh.active and sh.end, "That log is still running: this can be done once its shift has ended.")
    why = " ".join(str(p.get("why") or "").split())[:200]
    need(why, "Say why it can be ignored (e.g. machine off).")
    known = [*Downtime.objects.filter(shift=sh).values_list("start_time", "end_time"), *ignored(sh.line, sh.start, sh.end)]
    got = [x for s, e in _blocks(silent(sh)) for x in engine.minus_planned(max(s, sh.start), min(e, sh.end), known)]
    need(got, "None of this log's time is missing any more.")
    for s, e in got:
        d = MachineError.objects.create(machine=sh.machine, line=sh.line, start=s, end=e, source=SOURCE, code="ignored", text="{}")
        _say(ctx, d, "Ignored", "", "Yes", why)
    engine.audit(ctx, f"{sh.line} log #{sh.pk}: missing machine data ignored ({why})")
    return {"msg": "The missing time is ignored. The warning is gone."}


@cmd("dropDown", PERM)
def drop_down(p, ctx):
    """A dropout was the machine being off: its time is downtime on the shift logs it falls in. p: {id, reason, why}"""
    from supervisor.build import silent
    d = MachineError.objects.select_for_update().filter(pk=engine.to_number(p.get("id")) or 0, source=SOURCE).first()
    need(d, "That dropout is no longer on file.")
    need(d.end, "It's still down. Log it as downtime once the line reports again and its shift has ended.")
    need(d.code != "imported", "Its data has been imported, so its stops are on the shift log already.")
    reason, n = _reason(p), 0
    logs = list(ShiftRun.objects.select_for_update().select_related("machine").filter(line=d.line, start__lt=d.end).filter(Q(end__isnull=True) | Q(end__gt=d.start)))
    need(not any(sh.active for sh in logs), "Its shift is still running. Log it as downtime once the shift has ended.")
    for sh in logs:
        n += _down(sh, [t for t in silent(sh) if d.start < t <= d.end], reason, ctx, str(p.get("why") or "").strip()[:200])
    need(n, "None of it is missing from a shift's working time: it's in a stop or a break already, or no shift log covers it.")
    d.code = "ignored"
    d.save(update_fields=["code"])
    _say(ctx, d, "Logged as downtime", "", f"{n} min, {reason}", "")
    return {"msg": f"{n:,} minutes logged as downtime on {d.line}: {reason}."}


# ------------------------------------------------------------------ the CSV
def _utc(v):
    try:
        d = datetime.fromisoformat(str(v or "").strip())
    except ValueError:
        return None
    return d.replace(tzinfo=dt_tz.utc) if d.tzinfo is None else d.astimezone(dt_tz.utc)


def parse(text, trust=False):
    """({line: [(time, tag, value)] in time order}, notes: {why rows were left out: how many}, [(time, line, the logger's own message)])."""
    rows = csv.DictReader(io.StringIO(str(text or "").lstrip("\ufeff")))
    have = {str(c or "").strip().lower() for c in rows.fieldnames or []}
    need(COLUMNS <= have, "This isn't the Pi's file: it has no " + ", ".join(sorted(COLUMNS - have)) + " column. Make it with: " + COMMAND)
    codes, out, notes, said = lines(), defaultdict(list), defaultdict(int), []
    now = timezone.now()
    for r in rows:
        r = {str(k or "").strip().lower(): str(v or "").strip() for k, v in r.items() if k}
        code, _, tag = r["source"].partition("_")
        m, t = codes.get(code.upper()), _utc(r["utc"])
        if r["reportedname"].lower() == "event" or tag == "pi_event":
            if t:
                said.append((t, m.name if m else code, r["reportedvalue"][:200]))
        elif not m:
            notes["unknown"] += 1
        elif r["submitted_at"]:
            notes["there"] += 1
        elif not t or t > now or _off(r.get("reporteddatetime"), t):
            notes["time"] += 1
        elif r["clock_ok"].lower() in ("no", "0", "false") and not trust:
            notes["clock"] += 1
        else:
            out[m.name].append((t, r["source"], r["reportedvalue"]))
    for x in out.values():
        x.sort(key=lambda v: v[0])
    return out, dict(notes), sorted(said)


def _off(eastern, t):
    """The row's two times don't agree (plant time and UTC, more than 2 minutes apart): neither can be trusted."""
    try:
        d = datetime.fromisoformat(eastern or "")
    except ValueError:
        return bool(eastern)
    return d.tzinfo is None and abs((d - local(t).replace(tzinfo=None)).total_seconds()) > 120


def _minute(t):
    """The minute a value belongs to, named by its end, as the readings are."""
    m = t.replace(second=0, microsecond=0)
    return m if m == t else m + MIN


def _slots(m):
    """{tag: [the inputs read from it]}"""
    out = defaultdict(list)
    for slot in machinedata.slot_fields(m):
        for f in ((m.feed_src or {}).get("slotWhere") or {}).get(slot) or []:
            out[str(f.get("val") or "").upper()].append(slot)
    return out


def minutes(m, rows):
    """The file's values as minutes: {minute: {"ppm", "run", "recipe", "pleats", "units", "rows"}}, and the alarms in it [(time, code, text)]. A minute
    with none of the line's values isn't there; a value not sent in a minute is the last one before it in the file. units: the
    counter's steps (a counter that went down was reset, so it counts from there), from the second value in the file on."""
    from .alarms import split
    tags, now, cnt, out, alarms, last = _slots(m), {}, None, {}, [], None
    for t, tag, v in rows:
        if last and t - last > timedelta(minutes=2):   # another dropout: what ran in between was reported, so isn't this file's to count
            now, cnt = {}, None
        last = t
        slots = tags.get(tag.upper(), [])
        x = out.setdefault(_minute(t), {"units": 0, "rows": 0})
        x["rows"] += 1
        for slot in slots:
            if slot == "count":
                n = engine.to_number(v)
                if n is None or n < 0:
                    continue
                if m.count_kind == "minute":
                    x["units"] += int(n)
                else:
                    x["units"] += 0 if cnt is None else int(n - cnt if n >= cnt else n)
                    cnt = n
            elif slot in ("alarmText", "alarmOn") and v:
                alarms.append((t, *(split(v) if slot == "alarmText" else (v[:80], ""))))
            else:
                now[slot] = v
        x.update({k: now.get(k) for k in ("ppm", "run", "run2", "recipe", "pleats")})
    return {t: x for t, x in out.items() if engine.to_number(x.get("ppm")) is not None}, alarms


@cmd("dropImport", PERM)
def drop_import(p, ctx):
    """Load the CSV a Pi made with `local_log.py missing`. p: {text, trust: also the values read while the Pi's clock wasn't sure}"""
    by_line, notes, said = parse(p.get("text"), trust=bool(p.get("trust")))
    words, total, shifts = [], 0, []
    for m in lines().values():
        if m.name in by_line:
            n, w, into = _load(m, by_line[m.name], ctx)
            total += n
            words.append(w)
            shifts += into
    if not words and not notes and not said:
        return {"msg": "The file is empty: the Pi has nothing aps.dev doesn't.", "data": {"notes": [], "events": [], "shifts": []}}
    say = {"there": "were already in aps.dev, so they were left out", "unknown": "are for a line that isn't set up here",
           "time": "have a time that can't be right, so they were left out",
           "clock": "were read while the Pi wasn't sure of its clock, so they were left out. If the times look right, load the file again with the box ticked"}
    out = [f"{n:,} value{'s' if n != 1 else ''} {say[k]}." for k, n in notes.items()]
    if p.get("trust"):
        out.append("Values from when the Pi wasn't sure of its clock were included. Check the times on the shift logs.")
    engine.audit(ctx, "Pi dropout file loaded: " + (" ".join(words) or "nothing new"))
    if total:
        engine.refresh_schedule("a Pi's missing data")
    return {"msg": " ".join(words) or "Nothing in the file could be used.",
            "data": {"notes": out, "shifts": shifts, "events": [f"{local(t):%m/%d} {engine.fmt_t(t)} · {ln}: {v}" for t, ln, v in said[-50:]]}}


def _load(m, rows, ctx):
    """One line's part of the file: (minutes filled in, what to say)."""
    from supervisor.build import refigure
    from supervisor.edit import restat
    from supervisor.models import HistoryEdit
    from supervisor.rejoin import stops_from_readings
    got, alarms = minutes(m, rows)
    if not got:
        return 0, f"{m.name}: no speed in the file, so nothing could be filled in.", []
    lo, hi = min(got), max(got)
    have = {t.replace(second=0, microsecond=0) for t in PpmReading.objects.filter(line=m.name, t__gte=lo - MIN, t__lte=hi + MIN).values_list("t", flat=True)}
    logs = list(ShiftRun.objects.select_for_update().filter(line=m.name, start__lte=hi).filter(Q(end__isnull=True) | Q(end__gte=lo)).order_by("start"))
    log_at = lambda t: next((s for s in logs if s.start < t and (s.end is None or t <= s.end)), None)
    free = [t for t in sorted(got) if t not in have]
    # stretches with no reading, each between two readings the suite has
    gaps = []
    for t in free:
        if gaps and (gaps[-1]["next"] is None or t < gaps[-1]["next"].t):
            gaps[-1]["t"].append(t)
        else:
            gaps.append({"t": [t], "next": PpmReading.objects.filter(line=m.name, t__gt=t).order_by("t").first()})
    new, rows_in, made_in, waiting, filters = [], defaultdict(int), defaultdict(list), 0, 0
    stop, win = engine.rules()["stopPpm"], {}
    for g in gaps:
        if g["next"] is None:
            waiting += len(g["t"])   # still down: its counter's jump isn't in yet, and would count these again
            continue
        before = PpmReading.objects.filter(line=m.name, t__lt=g["t"][0]).order_by("-t").first()
        x, top = sum(got[t]["units"] for t in g["t"]), max(got[t]["units"] for t in g["t"])
        # What was made meanwhile is already counted when the counter went on in the same log: all of it in the first minute back. It's moved to
        # the minutes it was made in. (In a new log counting starts afresh, so there it only is when the log was cut in two later.)
        for r in PpmReading.objects.filter(line=m.name, t__gte=g["next"].t).order_by("t")[:5] if x else []:
            if r.units >= x and r.shift_id and (before and before.shift_id == r.shift_id or r.units > 3 * max(top, 1)):
                PpmReading.objects.filter(pk=r.pk).update(units=r.units - x)
                made_in[r.shift_id].append((r.t, -x))
                break
        for t in g["t"]:
            v = got[t]
            sh = log_at(t) or _log_for(m, t, g["t"], logs, ctx)
            if sh.pk not in win:
                win[sh.pk] = engine.planned_windows(sh)
            ppm = max(0, round(engine.to_number(v["ppm"])))
            on = machinedata.signal(v.get("run"))
            up = (on if on is not None else ppm > stop) and machinedata.signal(v.get("run2")) is not False
            pl = engine.to_number(v.get("pleats"))
            new.append(PpmReading(machine=m, line=m.name, shift=sh, t=t, ppm=ppm, units=v["units"], run=up, planned=any(a < t <= b for a, b in win[sh.pk]),
                                  recipe=str(v.get("recipe") or "")[:80], pleats=pl if pl and 0 < pl < 10000 else None))
            made_in[sh.pk].append((t, v["units"]))
            rows_in[sh.pk] += v["rows"]
            filters += v["units"]
    PpmReading.objects.bulk_create(new, batch_size=500)
    by_hand, out = 0, []
    for sh in ShiftRun.objects.select_for_update().filter(pk__in=list(made_in)).order_by("start"):
        ts, net = sorted(made_in[sh.pk]), sum(n for _, n in made_in[sh.pk])
        by_hand += _credit(m, sh, ts)
        mine = [r for r in new if r.shift_id == sh.pk]
        if mine:
            stops_from_readings(sh, mine[0].t - MIN, mine[-1].t)
        typed = False
        if sh.active:
            ShiftRun.objects.filter(pk=sh.pk).update(count=sh.count + net)
        else:
            sh.refresh_from_db()
            typed = (PpmReading.objects.filter(shift=sh).aggregate(n=Sum("units"))["n"] or 0) - net != sh.count   # a count someone corrected stays
            restat(sh) if typed else refigure(sh)
        if mine:
            n = sum(r.units for r in mine)
            out.append({"line": m.name, "id": sh.pk, "shift": sh.shift_name or engine.NO_SHIFT, "start": sh.start, "rows": rows_in[sh.pk], "mins": len(mine),
                        "made": n, "typed": typed})
            HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="log", obj_id=sh.pk, line=m.name, field="Pi data imported", old="", why="Pi dropout",
                                       new=f"{len(mine)} min from {engine.fmt_t(mine[0].t - MIN)} to {engine.fmt_t(mine[-1].t)}, {n:,} filters in them")
    for t, code, text in alarms:
        if not MachineError.objects.filter(line=m.name, source="log", code=code[:80], start__gte=t - timedelta(seconds=15), start__lte=t + timedelta(seconds=15)).exists():
            MachineError.objects.create(machine=m, line=m.name, start=t, end=t, code=code[:80], text=text[:300], source="log")
    if new:
        a, b = new[0].t, new[-1].t
        for d in MachineError.objects.filter(line=m.name, source=SOURCE, start__lte=b).filter(Q(end__isnull=True) | Q(end__gte=a)):
            if not any(d.start < r.t and (d.end is None or r.t <= d.end + MIN) for r in new):
                continue
            d.code = "imported"
            d.save(update_fields=["code"])
            _say(ctx, d, "Imported", "", f"{len(new)} min, {filters:,} filters", "")
    w = f"{m.name}: {len(new):,} minutes filled in, {filters:,} filters in them." if new else f"{m.name}: nothing new, those minutes have their data already."
    if by_hand:
        w += f" {by_hand:,} of them are in MO runs typed in by hand, so those runs were left as they are."
    if waiting:
        w += f" {waiting:,} minutes are waiting: load the file again once {m.name} is reporting."
    return len(new), w, out


def _log_for(m, t, ts, logs, ctx):
    """The log for a minute no shift log covers: a shift that was missed whole gets one of its own, with nobody on it, from the first to the last of
    its minutes in the file (up to the logs around it)."""
    from supervisor.models import HistoryEdit
    w = engine.machine_window(m, t - timedelta(seconds=30))
    end = min([w["e"]] + [s.start for s in logs if s.start >= t])
    last = max(x for x in ts if x <= end)
    sh = ShiftRun.objects.create(machine=m, line=m.name, shift_name=w["name"], start=t - MIN, end=last, active=False, state="idle", person=None, user_name="", qc_last=t - MIN)
    HistoryEdit.objects.create(t=ctx.now, by=ctx.by, kind="log", obj_id=sh.pk, line=m.name, field="Added from the Pi's file", old="",
                               new=f"{w['name']} {engine.fmt_t(sh.start)} – {engine.fmt_t(last)}", why="Pi dropout")
    logs.append(sh)
    logs.sort(key=lambda s: s.start)
    return sh



def _credit(m, sh, ts):
    """Filters the suite hadn't counted go to the MO that ran then: the running log's, or the MO run they fall in. A run someone typed in or
    corrected already has the right count and is left alone. Returns how many fell in such runs."""
    from supervisor.models import HistoryEdit
    left = 0
    if sh.active and sh.mo_id:
        n = sum(n for t, n in ts if t > (sh.mo_start or sh.start))
        if n:
            ShiftRun.objects.filter(pk=sh.pk).update(mo_count=sh.mo_count + n)
            stagework.add_made(m, sh.mo_id, n)
    for r in MoRun.objects.select_for_update().filter(shift=sh):
        n = sum(n for t, n in ts if r.start_time < t <= r.end_time)
        if not n:
            continue
        if HistoryEdit.objects.filter(kind="morun", obj_id=r.pk).exists():
            left += n
            continue
        r.qty = (r.qty or 0) + n
        r.save(update_fields=["qty"])
        stagework.add_made(m, MO.objects.filter(number=r.mo).values_list("pk", flat=True).first(), n)
    return left
