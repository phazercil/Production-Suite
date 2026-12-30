"""Supervisor › History: every shift log (each opens its full End of Shift report), QC check, downtime entry and
changeover piece, filtered by line, dates, person, MO and result, with a CSV of each list. Read only. People with
"Open Supervisor" (Admin › Permissions) only."""
import csv
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlencode

from django.db.models import Count, Q, Sum
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cameras.models import Camera
from hmi.models import ChangeoverPiece, Downtime, QCCheck, ShiftRun, Ticket
from hmi.views import current_person, touch
from plant import perms
from plant.models import MO, Machine, PlantSettings
from plant.util import local

PERM = "section.supervisor"
EDIT_PERM = "history.edit"   # Correct history: change, split or delete past records (supervisor/edit.py)
PER_PAGE = 100
TABS = [("status", "Line status"), ("review", "Review & approve"), ("flags", "Red flags"), ("logs", "Shift logs"), ("qc", "QC records"), ("down", "Downtime"), ("co", "Changeovers"), ("morun", "MO runs"),
        ("events", "Timeline")]
TAB_GROUPS = [("Now", ["status", "review", "flags", "events"]), ("Shift history", ["logs", "qc", "down", "co", "morun", "recipes", "build", "dropouts"]),
              ("Setup", ["reasons", "rules", "raci"])]
HOSTED = [("reasons", "Downtime reasons"), ("rules", "Rules")]   # plant setup kept here, not in Admin (suite/hosted.py)
NOBODY = "Nobody logged in"


def _tabs(f):
    """The tab links, and the tab bar in groups: what's going on now, and the shift history (with the History builder,
    where any of it is corrected)."""
    from suite.nav import tab_groups
    tabq = {k: _query(f, tab=k, result="", page="") for k, _ in TABS}
    return {"tabq": tabq, "tabgroups": sv_tabgroups(f["tab"], tabq)}


def sv_tabgroups(current, tabq=None):
    """Supervisor's tab bar, the plant setup pages included."""
    from suite.nav import tab_groups
    tabq = tabq or {k: f"tab={k}" for k, _ in TABS}
    hosted = dict(HOSTED)
    return tab_groups(TAB_GROUPS, TABS + [("build", "History builder"), ("raci", "RACI"), ("recipes", "Recipe names"), ("dropouts", "Pi dropouts")] + HOSTED, current,
                      lambda k: "/supervisor/build/" if k == "build" else f"/supervisor/{k}/" if k in hosted or k in ("raci", "recipes", "dropouts") else ("/supervisor/?" + tabq[k]))


def _gate(request):
    me, note = current_person(request)
    if perms.can(me, PERM):
        touch(request)
        return me, None
    msg = note or (f"{me.name} doesn't have permission to open Supervisor (Admin › Permissions › Open Supervisor)." if me else None)
    return None, render(request, "supervisor/login.html", {"mode": "supervisor", "note": msg})


def _day(v, default):
    try:
        return date.fromisoformat(str(v))
    except (TypeError, ValueError):
        return default


def filters(q):
    from plant.oldrecords import day, since
    today = timezone.localdate()
    b = _day(q.get("to"), today)
    a = _day(q.get("from"), b - timedelta(days=6))
    if a > b:
        a, b = b, a
    a = max(a, b - timedelta(days=366))   # at most a year at a time
    tab = q.get("tab") if q.get("tab") in dict(TABS) else "status"
    try:
        pg = max(1, int(q.get("page") or 1))
    except ValueError:
        pg = 1
    first = timezone.make_aware(datetime(a.year, a.month, a.day))
    A = since(first)   # (records from before Supervisor › Rules › Old records are left out)
    return {"tab": tab, "line": str(q.get("line") or "")[:60], "from": a, "to": b, "who": str(q.get("who") or "").strip()[:60],
            "mo": str(q.get("mo") or "").strip()[:40], "result": str(q.get("result") or "")[:12], "empty": q.get("empty") == "1", "page": pg,
            "kind": str(q.get("kind") or "")[:12], "q": str(q.get("q") or "").strip()[:80],
            "A": A, "hidden": day() if A > first else None, "B": timezone.make_aware(datetime(b.year, b.month, b.day)) + timedelta(days=1)}


def _query(f, **change):
    keep = {"tab": f["tab"], "line": f["line"], "from": f["from"].isoformat(), "to": f["to"].isoformat(), "who": f["who"], "mo": f["mo"],
            "result": f["result"], "empty": "1" if f["empty"] else "", "kind": f.get("kind", ""), "q": f.get("q", "")}
    keep.update(change)
    return urlencode({k: v for k, v in keep.items() if v not in ("", None)})


# ------------------------------------------------------------------ the lists
def logs(f):
    qs = ShiftRun.objects.filter(start__gte=f["A"], start__lt=f["B"])
    if f["line"]:
        qs = qs.filter(line=f["line"])
    if f["who"]:
        qs = qs.filter(user_name__icontains=f["who"])
    if f["mo"]:
        qs = qs.filter(Q(mo__number__icontains=f["mo"]) | Q(morun__mo__icontains=f["mo"])).distinct()
    if not f["empty"]:   # left out: time between shifts with nobody logged in and nothing made (nights, weekends);
        # every scheduled shift's log shows, with or without an operator, so it can be looked at and corrected
        from hmi.engine import NO_SHIFT
        qs = qs.exclude(Q(person__isnull=True) & Q(count=0) & Q(shift_name__in=[NO_SHIFT, ""]))
    qs = qs.annotate(qc_n=Count("qccheck", distinct=True), qc_fail=Count("qccheck", filter=Q(qccheck__passed=False), distinct=True))
    tot = qs.aggregate(units=Sum("count"))
    return qs.order_by("-start"), {"Logs": None, "Units": tot["units"] or 0}


def _qc_labels():
    from hmi import qc
    lab = {k: v["label"] for k, v in qc.BUILTIN.items()}
    lab.update({x["key"]: x["label"] for x in qc.features()})
    for items in (PlantSettings.load().config.get("qcItems") or {}).values():
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("key") and it.get("label"):
                lab.setdefault(it["key"], it["label"])
    return lab


def qc_values(q, labels):
    vals = q.values or {k: getattr(q, k) for k in ("len", "wid", "ph", "sbl", "sbr", "glue", "cut", "scrap") if getattr(q, k) not in (None, "")}
    bad = set(q.fails or [])
    return [{"k": labels.get(k, k), "v": v, "bad": k in bad} for k, v in vals.items() if v not in (None, "")]


def qcs(f):
    qs = QCCheck.objects.filter(t__gte=f["A"], t__lt=f["B"]).select_related("shift", "recheck")
    if f["line"]:
        qs = qs.filter(line=f["line"])
    if f["who"]:
        qs = qs.filter(by__icontains=f["who"])
    if f["mo"]:
        qs = qs.filter(Q(mo__icontains=f["mo"]) | Q(item__icontains=f["mo"]))
    r = f["result"]
    if r == "pass":
        qs = qs.filter(passed=True)
    elif r == "fail":
        qs = qs.filter(passed=False)
    elif r in ("pending", "approved", "disapproved"):
        qs = qs.filter(review=r)
    elif r == "late":
        qs = qs.exclude(late_reason="")
    agg = qs.aggregate(n=Count("id"), fail=Count("id", filter=Q(passed=False)), pend=Count("id", filter=Q(review="pending")), scrap=Sum("scrap"))
    return qs.order_by("-t"), {"Checks": None, "Failed": agg["fail"], "Waiting for review": agg["pend"], "Scrap": agg["scrap"] or 0}


def downs(f):
    qs = Downtime.objects.filter(start_time__gte=f["A"], start_time__lt=f["B"]).select_related("shift")
    if f["line"]:
        qs = qs.filter(line=f["line"])
    if f["who"]:
        qs = qs.filter(Q(shift__user_name__icontains=f["who"]) | Q(by__icontains=f["who"]))
    if f["mo"]:
        qs = qs.filter(mo__icontains=f["mo"])
    if f["result"] == "none":
        qs = qs.filter(Q(reason__isnull=True) | Q(reason=""))
    elif f["result"] == "changeover":
        qs = qs.filter(reason="Changeover")
    agg = qs.aggregate(mins=Sum("minutes"))
    return qs.order_by("-start_time"), {"Stops": None, "Minutes": agg["mins"] or 0}


def down_groups(qs, rows, open_all=False):
    """Downtime grouped into one card per line: the line's stops on this page, with its totals for the whole filter
    (stops, minutes, how many have no reason). Lines in name order; a card opens by itself when one line is picked."""
    tot = {x["line"]: x for x in qs.order_by().values("line").annotate(
        n=Count("id"), mins=Sum("minutes"), none=Count("id", filter=Q(reason__isnull=True) | Q(reason="")))}
    by = {}
    for d in rows:
        by.setdefault(d.line, []).append(d)
    return [{"line": ln, "rows": by[ln], "n": tot.get(ln, {}).get("n", len(by[ln])), "mins": tot.get(ln, {}).get("mins") or 0,
             "none": tot.get(ln, {}).get("none", 0), "open": open_all} for ln in sorted(by)]


def cos(f):
    qs = ChangeoverPiece.objects.filter(start__gte=f["A"], start__lt=f["B"])
    if f["line"]:
        qs = qs.filter(line=f["line"])
    if f["who"]:
        qs = qs.filter(by__icontains=f["who"])
    if f["mo"]:
        qs = qs.filter(Q(old_mo__icontains=f["mo"]) | Q(new_mo__icontains=f["mo"]))
    agg = qs.aggregate(mins=Sum("minutes"), n=Count("co_id", distinct=True))
    return qs.order_by("-start"), {"Pieces": None, "Changeovers": agg["n"], "Minutes": agg["mins"] or 0}


def moruns(f):
    from hmi.models import MoRun
    qs = MoRun.objects.filter(start_time__gte=f["A"], start_time__lt=f["B"]).select_related("shift")
    if f["line"]:
        qs = qs.filter(line=f["line"])
    if f["who"]:
        qs = qs.filter(shift__user_name__icontains=f["who"])
    if f["mo"]:
        qs = qs.filter(Q(mo__icontains=f["mo"]) | Q(item__icontains=f["mo"]))
    agg = qs.aggregate(q=Sum("qty"), s=Sum("scrap"))
    return qs.order_by("-start_time"), {"Runs": None, "Pieces": agg["q"] or 0, "Scrap": agg["s"] or 0}


def ran_rows(days, t):
    """The Scheduler's Ran without an MO, for Supervisor › MO runs: what the machines made with no MO, and what was counted to an MO on another
    filter's recipe, newest first (scheduler/unassigned.py listing)."""
    from plant.util import from_ms
    from scheduler.unassigned import listing
    x = listing(days, t)
    out = [{**r, "src": r.get("from") or "", "guess": r["mos"][0]["number"] if len(r["mos"]) == 1 else ""} for r in [*x["wrong"], *x["rows"]]]
    out += [{**r, "wait": True} for r in x["held"]]
    return sorted([{**r, "at": from_ms(r["start"]), "till": from_ms(r["end"])} for r in out], key=lambda r: r["at"], reverse=True)


def floor_runs():
    """Runs by filter number (NOMO-…) still waiting for their MO: running now, or made something and not assigned."""
    from hmi.models import MoRun, ShiftRun
    out = []
    for m in MO.objects.filter(source="floor").filter(Q(status="OPEN") | Q(produced__gt=0)).order_by("-added", "-id")[:50]:
        runs = list(MoRun.objects.filter(mo=m.number).order_by("start_time"))
        live = ShiftRun.objects.filter(active=True, mo=m).first()
        out.append({"m": m, "line": live.line if live else (runs[-1].line if runs else (m.line.name if m.line else "")), "live": bool(live),
                    "made": m.produced, "start": runs[0].start_time if runs else (live.mo_start if live else None),
                    "end": runs[-1].end_time if runs and not live else None})
    return out


@require_POST
def floor_assign(request):
    """Supervisor › MO runs › Assign MO: the real MO for a run by filter number (hmi.engine floorAssign)."""
    from hmi import engine
    me, _ = current_person(request)
    if not perms.can(me, PERM):
        return _gate(request)[1]
    touch(request)
    if request.POST.get("start"):   # what a machine made with no MO, or on another MO's count (scheduler/unassigned.py): a reason says yes to a different filter
        from scheduler import unassigned  # noqa: F401 - registers the commands
        why = (request.POST.get("why") or "").strip()
        r = engine.execute("ranFix" if request.POST.get("from") else "ranAssign",
                           {**{k: request.POST.get(k) for k in ("line", "start", "from", "mo")}, "why": why, "rxOk": "1" if why else ""}, engine.Ctx(user=me))
    else:
        r = engine.execute("floorClear" if request.POST.get("clear") else "floorAssign", {"id": request.POST.get("id"), "mo": request.POST.get("mo"), "why": request.POST.get("why")}, engine.Ctx(user=me))
    if re.fullmatch(r"/supervisor/build/\d+/", request.POST.get("back") or ""):   # from a log's page
        return _to_builder(request.POST["back"] + "#sec-morun", r)
    q = {"msg": r.get("msg")} if r.get("ok") else {"err": r.get("error") or "That didn't save."}
    return HttpResponseRedirect("/supervisor/?" + urlencode({"tab": "morun", **q}))


LISTS = {"logs": logs, "qc": qcs, "down": downs, "co": cos, "morun": moruns}


def _who(name):
    return name or NOBODY


def csv_rows(tab, qs):
    fmt = lambda dt: local(dt).strftime("%Y-%m-%d %H:%M") if dt else ""   # noqa: E731
    if tab == "logs":
        yield ["Line", "Shift", "Operator", "Start", "End", "Units", "OEE %", "Scrap %", "Uptime %", "Downtime min", "QC checks", "QC failed",
               "Start issue", "End issue"]
        from hmi.engine import shift_stats, uptime_down
        from hmi.logoee import for_logs
        batch = []

        def out(xs):
            figs = for_logs(xs)
            for x in xs:
                yield [x.line, x.shift_name, _who(x.user_name), fmt(x.start), fmt(x.end) if not x.active else "running", x.count,
                       figs[x.pk]["oee"], figs[x.pk]["scrapPct"], x.uptime, x.down_mins, x.qc_n, x.qc_fail, x.issues, x.end_issues]
        for x in qs:
            if x.active or x.uptime is None or x.down_mins is None:
                x.uptime, x.down_mins = uptime_down(shift_stats(x))
            batch.append(x)
            if len(batch) == 200:
                yield from out(batch)
                batch = []
        yield from out(batch)
    elif tab == "qc":
        labels = _qc_labels()
        yield ["Time", "Line", "MO", "Item", "By", "Result", "Out of spec", "Values", "Scrap", "Review", "Reviewed by", "Late reason"]
        for q in qs:
            vals = qc_values(q, labels)
            yield [fmt(q.t), q.line, q.mo, q.item, q.by, "Pass" if q.passed else "Fail", "; ".join(v["k"] for v in vals if v["bad"]),
                   "; ".join(f"{v['k']} {v['v']}" for v in vals), q.scrap, q.review, q.reviewed_by, q.late_reason]
    elif tab == "down":
        yield ["Line", "Start", "End", "Minutes", "Reason", "Notes", "MO", "Operator", "Shift"]
        for d in qs:
            yield [d.line, fmt(d.start_time), fmt(d.end_time), d.minutes, d.reason or "Not entered", d.notes, d.mo,
                   _who(d.shift.user_name if d.shift else ""), d.shift.shift_name if d.shift else ""]
    elif tab == "morun":
        yield ["Line", "MO", "Item", "Qty", "Scrap", "Start", "End", "Operator", "Shift"]
        for r in qs:
            yield [r.line, r.mo, r.item, r.qty, r.scrap, fmt(r.start_time), fmt(r.end_time), _who(r.shift.user_name if r.shift else ""),
                   r.shift.shift_name if r.shift else ""]
    else:
        yield ["Changeover", "Line", "From MO", "To MO", "Who", "Shift", "Start", "End", "Minutes", "Steps checked off", "Steps in all", "How it ended", "Note"]
        for c in qs:
            yield [c.co_id[:8], c.line, c.old_mo, c.new_mo, _who(c.by), c.shift_name, fmt(c.start), fmt(c.end), c.minutes, "; ".join(c.steps),
                   c.steps_total, c.ended, c.note]


# ------------------------------------------------------------------ pages
def line_status():
    """Supervisor › Line status: each machine now: running, stopped or in a changeover, who's logged in, the MO and how
    many are made, the speed and today's shift count."""
    from hmi import qc
    from hmi.engine import shift_stats
    from hmi.models import PpmReading
    from plant.models import MO
    now = timezone.now()
    pills = {"running": ("ok", "Running"), "changeover": ("warn", "Changeover"), "stopped": ("bad", "Stopped")}
    cards = []
    for m in Machine.objects.filter(Machine.kiosk_q()).order_by("sort", "id"):
        sh = ShiftRun.objects.filter(machine=m, active=True).select_related("mo").first()
        last = PpmReading.objects.filter(machine=m).order_by("-t").values("t", "ppm").first()
        fresh = bool(last and (now - last["t"]).total_seconds() < 180)
        pill = pills.get(sh.state, ("idle", sh.state.title())) if sh else (("idle", "No shift") if m.active else ("bad", "Out of service"))
        # Running / stopped come from the machine's readings: none for 3 minutes (or never) and the state is only the last
        # one known, so say so instead of showing it running (a changeover is the operator's, not the machine's).
        nodata = bool(sh and sh.state in ("running", "stopped") and not fresh)
        if nodata:
            pill = ("warn", "No machine data")
        mo = sh.mo if sh else None
        nxt = None
        if sh and sh.state == "changeover" and (sh.co or {}).get("newMo"):
            nxt = MO.objects.filter(pk=sh.co["newMo"]).first()
        co_since = None
        if sh and sh.co and sh.co.get("step", 1) >= 2:
            from plant.util import from_ms
            co_since = from_ms(sh.co.get("first") or sh.co.get("start")) if (sh.co.get("first") or sh.co.get("start")) else None
        stats = shift_stats(sh) if sh else None
        made = max(0, mo.produced - mo.scrap) if mo else 0
        target = None
        if sh and sh.machine_id:
            from hmi.engine import config, pleats_for, rules
            from hmi.targets import target_so_far
            sched = PpmReading.objects.filter(shift=sh, planned=False).count()   # scheduled minutes so far (breaks left out)
            target = target_so_far(sh, m, sched, config(), now, pleats_for(sh) if m.ppm else 0, float(rules().get("eff", 85) or 85))
        cards.append({"m": m, "sh": sh, "pill": pill, "mo": mo, "next": nxt, "made": made, "qty": mo.qty if mo else 0,
                      "pct": min(100, round(100 * made / mo.qty)) if mo and mo.qty else None,
                      "ppm": last["ppm"] if fresh else None, "since": last["t"] if last else None, "stale": bool(last) and not fresh,
                      "who": (sh.user_name or "") if sh else "", "stats": stats, "recheck": qc.recheck_for(m.name),
                      "co": bool(sh and sh.co and sh.co.get("step", 1) >= 2), "coSince": co_since,
                      "coMin": round((now - co_since).total_seconds() / 60) if co_since else None, "nodata": nodata,
                      "target": target, "behind": bool(target and sh.count < 0.9 * target),
                      "tickets": Ticket.objects.filter(machine=m.name).exclude(status="Closed").count(),
                      "cams": Camera.objects.filter(enabled=True, machines=m).exists()})
    run = sum(1 for c in cards if c["sh"] and c["sh"].state == "running" and not c["nodata"])
    tot = {"Running": run, "Stopped": sum(1 for c in cards if c["sh"] and c["sh"].state == "stopped" and not c["nodata"]),
           "No machine data": sum(1 for c in cards if c["nodata"]),
           "Changeover": sum(1 for c in cards if c["sh"] and c["sh"].state == "changeover"),
           "Made this shift": sum(c["sh"].count for c in cards if c["sh"])}
    if not tot["No machine data"]:
        del tot["No machine data"]
    from plant.oldrecords import since
    # what needs someone now, plant-wide (only shown when there is any)
    need_ = {"Failed QC waiting": QCCheck.objects.filter(passed=False, review="pending", t__gte=since(timezone.make_aware(datetime(2000, 1, 1)))).count(),
             "High-priority requests": Ticket.objects.exclude(status="Closed").filter(priority="High").count()}
    try:
        from sensors.models import SensorAlarm
        need_["Sensor alarms"] = SensorAlarm.objects.filter(end__isnull=True).count()
    except Exception:  # noqa: BLE001
        pass
    tot.update({k: v for k, v in need_.items() if v})
    return cards, tot


def open_changeovers():
    """Every line with a changeover open now (the order ended), longest-open first: for the Force end buttons."""
    from plant.util import from_ms
    now = timezone.now()
    out = []
    for sh in ShiftRun.objects.filter(active=True, co__isnull=False).select_related("machine"):
        co = sh.co or {}
        if co.get("step", 1) < 2:
            continue
        t = co.get("first") or co.get("start")
        since = from_ms(t) if t else None
        out.append({"sh": sh, "since": since, "min": round((now - since).total_seconds() / 60) if since else None,
                    "who": sh.user_name or "", "picked": bool(co.get("newMo"))})
    return sorted(out, key=lambda x: x["since"] or now)


@ensure_csrf_cookie
@require_GET
def page(request):
    me, denied = _gate(request)
    if denied:
        return denied
    if request.GET.get("tab") == "s2k":   # S2K posting moved to the Scheduler
        q = request.GET.copy()
        q.pop("tab")
        return HttpResponseRedirect("/scheduler/s2k/" + (f"?{q.urlencode()}" if q else ""))
    f = filters(request.GET)
    if f["tab"] == "status":
        from hmi import dropouts
        cards, totals = line_status()
        return render(request, "supervisor/page.html", {
            "mode": "supervisor", "me": me, "f": f, "tabs": TABS, "piDown": dropouts.listed(open_only=True), "cards": cards, "totals": totals, "now": timezone.now(), "openCo": open_changeovers(),
            **_tabs(f), "nobody": NOBODY, "msg": request.GET.get("msg", "")[:200]})
    if f["tab"] == "events":
        from . import timeline
        cut = {}
        evs = timeline.events(f, f["kind"], f["q"], info=cut)
        if request.GET.get("csv") == "1":
            resp = HttpResponse(content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="timeline-{f["from"]}-to-{f["to"]}.csv"'
            w = csv.writer(resp)
            for row in timeline.csv_rows(evs):
                w.writerow(row)
            return resp
        n = len(evs)
        first = (f["page"] - 1) * PER_PAGE
        by_kind = {}
        for e in evs:
            by_kind[e["label"]] = by_kind.get(e["label"], 0) + 1
        lines = sorted({m.name for m in Machine.objects.all()} | ({f["line"]} if f["line"] else set()))
        return render(request, "supervisor/page.html", {
            "mode": "supervisor", "me": me, "f": f, "tabs": TABS, "rows": evs[first:first + PER_PAGE], "n": n, "lines": lines, "cut": cut,
            "totals": {"Events": n, **dict(sorted(by_kind.items(), key=lambda kv: -kv[1])[:4])}, "kinds": timeline.KINDS, "openCo": open_changeovers(),
            "first": first + 1 if n else 0, "last": min(n, first + PER_PAGE),
            "prev": _query(f, page=f["page"] - 1) if f["page"] > 1 else None,
            "next": _query(f, page=f["page"] + 1) if first + PER_PAGE < n else None,
            "csv": _query(f, csv="1"), "here": _query(f), **_tabs(f),
            "nobody": NOBODY, "canEdit": perms.can(me, EDIT_PERM), "msg": request.GET.get("msg", "")[:200]})
    if f["tab"] in ("review", "flags"):
        from . import review
        lines = sorted({m.name for m in Machine.objects.all()} | ({f["line"]} if f["line"] else set()))
        data, totals = review.review(f) if f["tab"] == "review" else review.flags(f)
        return render(request, "supervisor/page.html", {
            "mode": "supervisor", "me": me, "f": f, "tabs": TABS, "lines": lines, "totals": totals, "openCo": open_changeovers(),
            "R": data if f["tab"] == "flags" else None, "rows": data if f["tab"] == "review" else [], "n": 0,
            "here": _query(f), "backq": quote("/supervisor/?" + _query(f), safe=""), **_tabs(f),
            "nobody": NOBODY, "canEdit": perms.can(me, EDIT_PERM), "msg": request.GET.get("msg", "")[:200], "err": request.GET.get("err", "")[:200]})
    qs, totals = LISTS[f["tab"]](f)
    if request.GET.get("csv") == "1":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="{f["tab"]}-{f["from"]}-to-{f["to"]}.csv"'
        w = csv.writer(resp)
        for row in csv_rows(f["tab"], qs.iterator() if hasattr(qs, "iterator") else qs):
            w.writerow(row)
        return resp
    n = qs.count()
    first = (f["page"] - 1) * PER_PAGE
    rows = list(qs[first:first + PER_PAGE])
    totals = {k: (n if v is None else v) for k, v in totals.items()}
    if f["tab"] == "logs":   # logs closed before their figures were kept: work them out
        from hmi.engine import shift_stats, uptime_down
        for x in rows:
            if x.active or x.uptime is None or x.down_mins is None:
                x.uptime, x.down_mins = uptime_down(shift_stats(x))
        from hmi.logoee import for_logs
        figs = for_logs(rows)
        for x in rows:
            x.oee, x.scrap_pct = figs[x.pk]["oee"], figs[x.pk]["scrapPct"]
    if f["tab"] == "qc":
        labels = _qc_labels()
        for q in rows:
            q.vals = qc_values(q, labels)
    lines = sorted({m.name for m in Machine.objects.all()} | ({f["line"]} if f["line"] else set()))
    groups = down_groups(qs, rows, open_all=bool(f["line"])) if f["tab"] == "down" else []
    co_rep = None
    if f["tab"] == "co":
        from scheduler import cohist
        co_rep = cohist.report(f["A"], f["B"], f["line"])
    floor = floor_runs() if f["tab"] == "morun" else []
    ran = ran_rows(14, timezone.now()) if f["tab"] == "morun" else []
    return render(request, "supervisor/page.html", {
        "floor": floor, "ran": ran, "canAssign": perms.can(me, "runs.nomo"), "canRan": perms.can(me, "schedule.edit"),
        "mode": "supervisor", "me": me, "f": f, "tabs": TABS, "rows": rows, "n": n, "totals": totals, "lines": lines, "openCo": open_changeovers(),
        "coRep": co_rep, "groups": groups, "reasons": _reasons() if f["tab"] == "down" else [],
        "first": first + 1 if n else 0, "last": min(n, first + PER_PAGE),
        "prev": _query(f, page=f["page"] - 1) if f["page"] > 1 else None,
        "next": _query(f, page=f["page"] + 1) if first + PER_PAGE < n else None,
        "csv": _query(f, csv="1"), "here": _query(f), "backq": quote("/supervisor/?" + _query(f), safe=""), **_tabs(f),
        "nobody": NOBODY, "canEdit": perms.can(me, EDIT_PERM), "msg": request.GET.get("msg", "")[:200], "err": request.GET.get("err", "")[:200]})


@ensure_csrf_cookie
@require_GET
def log(request, pk):
    me, denied = _gate(request)
    if denied:
        return denied
    sh = ShiftRun.objects.select_related("mo", "machine").filter(pk=pk).first()
    if not sh:
        raise Http404("No such log")
    from hmi.kscreen import report_for
    P = report_for(sh)
    labels = _qc_labels()
    for q in P["qcList"]:
        q.vals = qc_values(q, labels)
    back = request.GET.get("back") or ""
    back = back if back.startswith("tab=") or not back else ""
    from .models import HistoryEdit
    P["charts"] = shift_charts(sh)
    edits = list(HistoryEdit.objects.filter(kind="log", obj_id=sh.pk)[:50])
    P.update(review_for(P, edits))
    return render(request, "supervisor/log.html", {"mode": "supervisor", "me": me, "P": P, "back": back, "nobody": NOBODY,
                                                   "canEdit": perms.can(me, EDIT_PERM), "here": f"/supervisor/log/{sh.pk}/" + (f"?back={quote(back)}" if back else ""),
                                                   "msg": request.GET.get("msg", "")[:200],
                                                   "edits": edits})


def review_for(P, edits):
    """The End of Shift report's review summary, from the records as they stand: failed QC checks with no decision
    yet, stops with no reason, operator notes nobody has acknowledged, maintenance requests still open and an
    unfinished changeover. Also the failed checks first in the QC list, and the downtime totals and section counts."""
    fails = [q for q in P["qcList"] if not q.passed]
    undecided = [q for q in fails if q.review in ("", "pending")]
    no_reason = [d for d in P["downs"] if not d.reason]
    unread = [n for n in P["notes"] if not n.acked_by]
    open_t = [x for x in P["tickets"] if x["t"].status not in ("Closed", "Cancelled")]
    co_open = [c for c in P["changeovers"] if not c.get("finished")]
    items = [
        {"n": len(undecided), "label": "Failed QC check" + ("s" if len(undecided) != 1 else "") + " with no decision yet", "go": "quality"},
        {"n": len(no_reason), "label": "Stop" + ("s" if len(no_reason) != 1 else "") + " with no reason entered", "go": "downtime"},
        {"n": len(unread), "label": "Operator note" + ("s" if len(unread) != 1 else "") + " nobody has acknowledged", "go": "notes"},
        {"n": len(open_t), "label": "Maintenance request" + ("s" if len(open_t) != 1 else "") + " still open", "go": "notes"},
        {"n": len(co_open), "label": "Changeover not finished", "go": "changeovers"},
    ]
    todo = [x for x in items if x["n"]]
    sections = [("overview", "Overview", None), ("production", "Production", len(P["mos"])),
                ("downtime", "Downtime", len(P["downs"])), ("quality", "Quality", P["qc"]),
                ("changeovers", "Changeovers", len(P["changeovers"])), ("materials", "Materials", len(P["rolls"])),
                ("notes", "Maintenance & notes", len(P["tickets"]) + len(P["notes"])), ("corrections", "Corrections", len(edits))]
    return {"review": {"todo": todo, "all": items, "edits": len(edits),
                       "status": ("warn", "NEEDS REVIEW") if todo else ("ok", "NOTHING TO REVIEW")},
            "qcList": fails + [q for q in P["qcList"] if q.passed],
            "noReason": len(no_reason),
            "sections": [{"id": a, "label": b, "n": c} for a, b, c in sections]}


def shift_charts(sh):
    """The shift report's two charts, for reference: the speed against the rated speed (Speed – Goal) and the filters
    made against the goal (QTY – Goal), over the log's own time, the same charts as the Operator Kiosk's."""
    import math

    from hmi.filtergoal import filter_goal, why_no_goal
    from hmi.kscreen import unit_words
    from hmi.models import PpmReading
    from suite.svg import count_chart, speed_chart
    rows = list(PpmReading.objects.filter(shift=sh).order_by("t").values_list("t", "ppm"))
    end = sh.end or max(rows[-1][0] if rows else timezone.now(), sh.start + timedelta(hours=1))   # running: up to its last reading
    if len(rows) > 1000:   # (averaged into at most ~1,000 points, as on the kiosk)
        k = math.ceil(len(rows) / 1000)
        rows = [(rows[i][0], round(sum(v for _, v in rows[i:i + k]) / len(rows[i:i + k]))) for i in range(0, len(rows), k)]
    m = sh.machine
    from hmi.recipes import recipe_marks
    kw = {"start": sh.start, "end": end, "now": None if sh.end else end, "marks": [(sh.start, sh.shift_name)],
          "rx": recipe_marks(sh.line, sh.start, end, starts=[sh.start])}
    out = {"speed": speed_chart(rows, m.ppm if m else 0, empty="No machine readings on this log", label=f"Speed of {sh.line}, {sh.shift_name}",
                                **kw, **unit_words(m))}
    g = filter_goal(sh, end)
    if g and g.get("series"):
        out["count"] = count_chart(g["series"], label=f"Filters made on {sh.line}, {sh.shift_name}", **kw)
        out["lost"] = g.get("lostWords", "")
    else:
        out["countWhy"] = why_no_goal(sh)
    from hmi import startup
    out["startup"] = startup.words(startup.summary(sh))
    return out


# ------------------------------------------------------------------ corrections
def _local_input(dt):
    return local(dt).strftime("%Y-%m-%dT%H:%M") if dt else ""


def _fields(kind, x, known=None):
    """The form for a record: [{name, label, type, value, options?, help?}]."""
    from hmi import engine

    from .edit import shift_names
    if kind == "downtime":
        reasons = list(engine.config().get("reasons") or [])
        if x.reason and x.reason not in reasons:
            reasons.append(x.reason)
        return [{"name": "start", "label": "Start", "type": "datetime-local", "value": _local_input(x.start_time)},
                {"name": "end", "label": "End", "type": "datetime-local", "value": _local_input(x.end_time)},
                {"name": "reason", "label": "Reason", "type": "select", "value": x.reason or "", "options": [("", "Not entered")] + [(r, r) for r in reasons]},
                {"name": "notes", "label": "Notes", "type": "textarea", "value": x.notes},
                {"name": "mo", "label": "MO", "type": "text", "value": _mo(x, known), "list": "mo-0"}]
    if kind == "log":
        from plant.models import Person
        names = list(Person.objects.order_by("name").values_list("name", flat=True))
        if x.user_name and x.user_name not in names:
            names.append(x.user_name)
        out = [{"name": "operator", "label": "Operator", "type": "select", "value": x.user_name or "",
                "options": [("", NOBODY)] + [(n, n) for n in names]},
               {"name": "shift_name", "label": "Shift", "type": "select", "value": x.shift_name, "options": [(n, n) for n in shift_names(x.shift_name)]},
               {"name": "count", "label": "Units made", "type": "number", "value": x.count},
               {"name": "start", "label": "Start", "type": "datetime-local", "value": _local_input(x.start)}]
        if not x.active:
            out += [{"name": "end", "label": "End", "type": "datetime-local", "value": _local_input(x.end)},
                    {"name": "op_counter", "label": "Counter at End shift", "type": "number", "value": "" if x.op_counter is None else x.op_counter,
                     "help": "What the operator read off the machine's counter when the shift ended."}]
        return out + [{"name": "issues", "label": "Start-of-shift issue", "type": "textarea", "value": x.issues},
                      {"name": "end_issues", "label": "End-of-shift issue", "type": "textarea", "value": x.end_issues}]
    if kind == "qc":
        from hmi import qc
        vals = x.recorded()
        items = qc.items_for_part(x.shift.machine.stage if x.shift and x.shift.machine else "s1", x.item, vals=vals)
        out = [{"name": "t", "label": "Time", "type": "datetime-local", "value": _local_input(x.t)},
               {"name": "mo", "label": "MO", "type": "text", "value": _mo(x, known), "list": "mo-0"}]
        reasons = engine.config().get("scrapReasons") or []
        for it in items:
            if it["key"] == "scrap" and reasons:   # scrap by reason: one box each, the scrap is their total
                by = vals.get("scrapBy") or {}
                out += [{"name": f"scrapBy{i}", "label": f"Scrap · {r}", "type": "number", "value": by.get(r, "")} for i, r in enumerate(reasons)]
                if vals.get("scrap") and not by:
                    out[-1]["help"] = f"This check had {vals['scrap']} scrap with no reason: put it under one."
                continue
            if it["type"] == "check":
                out.append({"name": it["key"], "label": it["label"], "type": "select", "value": vals.get(it["key"], ""),
                            "options": [("Pass", "Pass"), ("Fail", "Fail")]})
            else:
                out.append({"name": it["key"], "label": it["label"] + (" (in)" if it["type"] == "measure" else ""), "type": "number",
                            "step": "any", "value": "" if vals.get(it["key"]) is None else vals.get(it["key"])})
        out.insert(2, {"name": "item", "label": "Part (filter number)", "type": "text", "value": x.item,
                       "help": "Judged against this part's drawing, read fresh from the asset database." if x.item else
                       "Missing: the check was saved with no MO running. Enter the part so it's judged against its drawing."})
        return out + [{"name": "by", "label": "Checked by", "type": "text", "value": x.by},
                      {"name": "review", "label": "Review", "type": "select", "value": x.review,
                       "options": [("", "Not needed"), ("pending", "Waiting for review"), ("approved", "Approved"), ("disapproved", "Disapproved")],
                       "help": "Pass or fail follows the values, the part's drawing and Quality › Tolerances."},
                      {"name": "late_reason", "label": "Late reason", "type": "textarea", "value": x.late_reason}]
    if kind == "co":
        return [{"name": "by", "label": "Who", "type": "text", "value": x.by, "help": "Blank: nobody logged in"},
                {"name": "shift_name", "label": "Shift", "type": "select", "value": x.shift_name, "options": [(n, n) for n in shift_names(x.shift_name)]},
                {"name": "start", "label": "Start", "type": "datetime-local", "value": _local_input(x.start)},
                {"name": "end", "label": "End", "type": "datetime-local", "value": _local_input(x.end)},
                {"name": "ended", "label": "How it ended", "type": "select", "value": x.ended,
                 "options": [(k, k.capitalize()) for k in ("finished", "passed over", "shift change", "operator change", "picked up", "shift ended")]},
                {"name": "note", "label": "Note", "type": "textarea", "value": x.note}]
    if kind == "roll":
        return [{"name": "roll", "label": "Roll", "type": "text", "value": x.roll}, {"name": "material", "label": "Material", "type": "text", "value": x.material},
                {"name": "lot", "label": "Lot", "type": "text", "value": x.lot}, {"name": "feet", "label": "Feet", "type": "number", "value": "" if x.feet is None else x.feet},
                {"name": "mo", "label": "MO", "type": "text", "value": _mo(x, known), "list": "mo-0"}, {"name": "by", "label": "Loaded by", "type": "text", "value": x.by},
                {"name": "t", "label": "Loaded", "type": "datetime-local", "value": _local_input(x.t)},
                {"name": "off_t", "label": "Taken off", "type": "datetime-local", "value": _local_input(x.off_t), "help": "Blank: on until the next roll."}]
    from hmi import scrapby
    rs = scrapby.reasons()
    if rs:   # scrap by reason: one box each; its total is the run's scrap
        by = scrapby.of_run(x) if x.pk else {}
        scrap = [{"name": f"scrapBy{i}", "label": f"Scrap · {r}", "type": "number", "value": by.get(r, "")} for i, r in enumerate(rs)]
        if x.pk and not x.scrap_by and by:
            scrap[-1]["help"] = "From the operator's QC checks in this run. Changing it here keeps it with the run instead."
        if x.pk and x.scrap and sum(by.values()) < x.scrap:
            scrap[-1]["help"] = (scrap[-1].get("help", "") + f" The run's scrap is {x.scrap}: {x.scrap - sum(by.get(r, 0) for r in rs)} of it has no reason.").strip()
    else:
        scrap = [{"name": "scrap", "label": "Scrap", "type": "number", "value": x.scrap}]
    from .edit import seen
    no, part = seen(x, known)
    return [{"name": "mo", "label": "MO", "type": "text", "value": no, "list": "mo-0"}, {"name": "item", "label": "Item", "type": "text", "value": part,
             "help": "Blank: the MO's part."},
            {"name": "qty", "label": "Qty", "type": "number", "value": x.qty}, *scrap,
            {"name": "start", "label": "Start", "type": "datetime-local", "value": _local_input(x.start_time)},
            {"name": "end", "label": "End", "type": "datetime-local", "value": _local_input(x.end_time)}]


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def edit(request, kind, pk):
    from hmi import engine

    from . import edit as E
    from .models import HistoryEdit
    me, denied = _gate(request)
    if denied:
        return denied
    if kind not in E.KINDS:
        raise Http404("No such record")
    x = E.KINDS[kind].objects.filter(pk=pk).first()
    back = request.GET.get("back") or request.POST.get("back") or ""
    back = back if back.startswith(("/supervisor/", "/quality/")) else "/supervisor/"
    if not x:
        return HttpResponseRedirect(back)
    can = perms.can(me, EDIT_PERM)
    err = ""
    if request.method == "POST":
        if not can:
            err = "You don't have permission to correct history (Admin › Permissions › Correct history)."
        else:
            a = request.POST.get("action")
            p = {k: request.POST.get(k) for k in request.POST if k not in ("csrfmiddlewaretoken", "action", "back")}
            p.update(kind=kind, id=x.pk)
            if a == "delete" and request.POST.get("sure") != "1":
                r = {"ok": False, "error": "Tick “Yes, delete it” to delete."}
            else:
                r = engine.execute({"save": "histEdit", "delete": "histDelete", "split": "downSplit", "move": "runMove"}.get(a, "histEdit"), p, engine.Ctx(user=me))
            if back.startswith("/supervisor/build/"):   # edited on the log's page in the History builder: back to it
                return _to_builder(back, r)
            if r.get("ok"):
                msg = (r.get("msg") or "Saved.")[:200]
                if a == "delete" or (kind == "log" and a == "delete"):
                    sep = "&" if "?" in back else "?"
                    return HttpResponseRedirect(f"{back}{sep}{urlencode({'msg': msg})}")
                return HttpResponseRedirect(f"/supervisor/edit/{kind}/{x.pk}/?{urlencode({'back': back, 'msg': msg})}")
            err = r.get("error") or "That didn't save."
            x = E.KINDS[kind].objects.get(pk=pk)
    sh = x if kind == "log" else getattr(x, "shift", None)
    return render(request, "supervisor/edit.html", {
        "mode": "supervisor", "me": me, "kind": kind, "label": E.LABEL[kind], "x": x, "summary": E.summary(kind, x), "fields": _fields(kind, x),
        "can": can, "err": err, "msg": request.GET.get("msg", "")[:200], "back": back, "sh": sh,
        "canDelete": not (kind == "log" and x.active), "split": kind == "downtime", "move": kind == "morun",
        "edits": HistoryEdit.objects.filter(kind=kind, obj_id=x.pk)[:50]})


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def co_force_end(request, pk):
    """Force-end a changeover nobody finished, from Supervisor › Line status. Needs "Supervisor override"."""
    from hmi import engine
    from plant.util import from_ms
    me, denied = _gate(request)
    if denied:
        return denied
    sh = ShiftRun.objects.select_related("mo").filter(pk=pk, active=True).first()
    back = "/supervisor/?tab=status"
    if not sh or not sh.co:
        return HttpResponseRedirect(f"{back}&{urlencode({'msg': 'That changeover has already ended.'})}")
    can = perms.can(me, "floor.override")
    err = ""
    if request.method == "POST":
        r = engine.execute("coForceEnd", {"line": sh.line, "why": request.POST.get("why"), "run": request.POST.get("run") == "1"},
                           engine.Ctx(user=me, line=sh.line))
        if r.get("ok"):
            return HttpResponseRedirect(f"{back}&{urlencode({'msg': r.get('msg', 'Changeover ended.')})}")
        err = r.get("error") or "That didn't save."
    from plant.models import MO
    co = sh.co
    steps = engine.co_steps(co, sh.line)
    done = set(co.get("done") or [])
    start = co.get("first") or co.get("start")
    return render(request, "supervisor/coforce.html", {
        "mode": "supervisor", "me": me, "sh": sh, "co": co, "can": can, "err": err, "back": back,
        "old": MO.objects.filter(pk=co.get("oldMo")).first() if co.get("oldMo") else None,
        "new": MO.objects.filter(pk=co.get("newMo")).first() if co.get("newMo") else None,
        "steps": [{"text": s.get("text", ""), "done": i in done} for i, s in enumerate(steps)],
        "since": from_ms(start) if start else None, "why": request.POST.get("why", "") if err else "",
        "pieces": co.get("pieces") or []})


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def process_out(request, pk):
    """Process Out a failed QC check: how many filters failed the QC (taken off the count) and what the quality issue
    was. From Supervisor › History and Quality › Quality report; doing it needs "Approve out-of-spec QC"."""
    from hmi import engine
    me, _ = current_person(request)
    if not (perms.can(me, PERM) or perms.can(me, "section.quality")):
        return _gate(request)[1]
    touch(request)
    back = request.GET.get("back") or request.POST.get("back") or ""
    back = back if back.startswith(("/supervisor/", "/quality/")) else "/supervisor/?tab=qc"
    q = QCCheck.objects.select_related("shift").filter(pk=pk).first()
    if not q:
        return HttpResponseRedirect(back)
    can = perms.can(me, "qc.approve")
    err = ""
    if request.method == "POST":
        r = engine.execute("qcProcessOut", {"id": q.pk, "qty": request.POST.get("qty"), "issue": request.POST.get("issue"),
                                            "note": request.POST.get("note")}, engine.Ctx(user=me))
        if r.get("ok"):
            sep = "&" if "?" in back else "?"
            return HttpResponseRedirect(f"{back}{sep}{urlencode({'msg': r.get('msg', 'Processed out.')})}")
        err = r.get("error") or "That didn't save."
    issues = PlantSettings.load().config.get("qualityIssues") or []
    labels = _qc_labels()
    return render(request, "supervisor/processout.html", {
        "mode": "supervisor", "me": me, "q": q, "vals": qc_values(q, labels), "issues": issues, "can": can, "err": err, "back": back,
        "form": {"qty": request.POST.get("qty") if err else (q.scrapped or ""), "issue": request.POST.get("issue") if err else q.issue,
                 "note": request.POST.get("note") if err else q.issue_note}})


# ------------------------------------------------------------------ History builder (supervisor/build.py)
def _to_builder(back, r):
    """Back to a log's page in the History builder with what happened (at the record changed, when it's still there)."""
    path, _, anchor = back.partition("#")
    q = urlencode({"msg": (r.get("msg") or "Saved.")[:200]} if r.get("ok") else {"err": (r.get("error") or "That didn't save.")[:200]})
    return HttpResponseRedirect(f"{path.split('?')[0]}?{q}" + (f"#{anchor}" if anchor and r.get("ok") else ""))


@require_http_methods(["POST"])
def build_new(request, pk, kind):
    """Add a stop, MO run, QC check or roll tag to a log by hand, from its page in the History builder."""
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    back = f"/supervisor/build/{pk}/"
    if not perms.can(me, EDIT_PERM):
        return _to_builder(back, {"ok": False, "error": "You don't have permission to correct history (Admin › Permissions › Correct history)."})
    p = {k: request.POST.get(k) for k in request.POST if k != "csrfmiddlewaretoken"}
    r = engine.execute("histNew", {**p, "kind": kind, "shift": pk}, engine.Ctx(user=me))
    return _to_builder(back + (f"#rec-{kind}-{r['data']['id']}" if r.get("ok") else ""), r)


@require_http_methods(["POST"])
def build_not_scheduled(request, pk):
    """Mark a log as not scheduled to run (or take it back) from its page in the History builder."""
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    name = "logScheduled" if request.POST.get("undo") == "1" else "logNotScheduled"
    r = engine.execute(name, {"id": pk, "reason": request.POST.get("reason"), "why": request.POST.get("why")}, engine.Ctx(user=me))
    return _to_builder(f"/supervisor/build/{pk}/", r)


@require_http_methods(["POST"])
def build_do(request, pk, what):
    """Corrections to a whole log, from its page: another operator took over at a time (handover), the minutes the machine sent nothing for
    filled in from its MO runs and stops (gap), logged as downtime (gapdown) or ignored (gapignore), and the whole shift down for one reason (down)."""
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    r = engine.execute({"handover": "histHandover", "gap": "histFillGap", "down": "logDown", "gapdown": "histGapDown", "gapignore": "histGapIgnore"}[what],
                       {"id": pk, **{k: request.POST.get(k, "") for k in ("at", "who", "why", "reason")}}, engine.Ctx(user=me))
    return _to_builder(f"/supervisor/build/{pk}/", r)


@require_http_methods(["POST"])
def build_rejoin(request, pk):
    """Join the log after this one onto it, up to the shift's real end (supervisor/rejoin.py)."""
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    r = engine.execute("logRejoin", {"id": pk, "end": request.POST.get("end"), "why": request.POST.get("why")}, engine.Ctx(user=me))
    return _to_builder(f"/supervisor/build/{pk}/", r)


@require_http_methods(["POST"])
def build_approve(request, pk):
    """Approve a log (or take the approval back) from its page in the History builder."""
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    r = engine.execute("logsApprove", {"ids": [pk], "undo": request.POST.get("undo")}, engine.Ctx(user=me))
    return _to_builder(f"/supervisor/build/{pk}/", r)

def _rows_posted(post):
    from .build import MAX_ROWS
    from hmi.scrapby import reasons
    keys = ("who", "from", "to", "mo", "item", "qty", "scrap", "recipe") + tuple(f"scrapBy{j}" for j in range(len(reasons())))
    return [{k: post.get(f"{k}_{i}", "") for k in keys} for i in range(MAX_ROWS)]


def _builder_ctx(me, rows, msg="", err="", offer=None):
    from plant.models import Person

    from .build import MAX_ROWS
    rows = list(rows or [])
    shown = max(3, sum(1 for r in rows if any(str(v).strip() for v in r.values())) + 1)
    rows += [{} for _ in range(MAX_ROWS - len(rows))]
    from hmi.scrapby import reasons
    rs = reasons()   # scrap by reason: one box each in every row, the scrap is their total
    return {"mode": "supervisor", "me": me, "can": perms.can(me, EDIT_PERM), "msg": msg, "err": err, "nobody": NOBODY,
            "people": list(Person.objects.order_by("name").values_list("name", flat=True)), "scrapReasons": rs,
            "choices": [{"i": i, "mos": offer["mo"][rx][:400], "parts": offer["part"][rx]} for i, rx in enumerate(offer["mo"])] if offer else [],
            "rows": [{"i": i, "r": r, "hide": i >= shown, "list": list(offer["mo"]).index(r.get("recipe") or "") if offer else None, "by": [(j, x, r.get(f"scrapBy{j}", "")) for j, x in enumerate(rs)]}
                     for i, r in enumerate(rows[:MAX_ROWS])]}


def _build_logs(line, want, empty, needs):
    """The logs the History builder lists for these filters, whatever the dates. `needs`: {log id: what it's missing}, for want operator or parts."""
    from plant.oldrecords import since
    qs = ShiftRun.objects.filter(start__gte=since(timezone.make_aware(datetime(2000, 1, 1))))
    if line:
        qs = qs.filter(line=line)
    if not empty:   # as in History: time between shifts with nobody on and nothing made isn't listed
        from hmi.engine import NO_SHIFT
        qs = qs.exclude(Q(person__isnull=True) & Q(count=0) & Q(shift_name__in=[NO_SHIFT, ""]))
    if want in ("operator", "parts"):
        qs = qs.filter(pk__in=[k for k, v in needs.items() if v == want])
    elif want == "approve":
        qs = qs.filter(active=False, approved_at__isnull=True)
    return qs


def _build_beside(request, sh):
    """(the log before this one, the one after it, the list to go back to), by start time, among those the History builder last listed for
    this person (its line and Needs). With no list opened yet: every line's. Looks 60 days either way."""
    from .build import fill_logs
    x = request.session.get("build.list") or {}
    want, line = x.get("need") or "", x.get("line") or ""
    from plant.oldrecords import since
    lo, hi = since(sh.start - timedelta(days=60)), sh.start + timedelta(days=60)
    if want in ("operator", "parts"):   # (asked for the two beside it only, not worked out for every log in the 120 days)
        qs = fill_logs(line, lo, hi).filter(user_name="") if want == "operator" else fill_logs(line, lo, hi).exclude(user_name="")
    else:
        qs = _build_logs(line, want, x.get("empty"), {}).filter(start__gte=lo, start__lte=hi)
    qs = qs.exclude(pk=sh.pk)
    before = qs.filter(Q(start__lt=sh.start) | Q(start=sh.start, pk__lt=sh.pk)).order_by("-start", "-pk").first()
    after = qs.filter(Q(start__gt=sh.start) | Q(start=sh.start, pk__gt=sh.pk)).order_by("start", "pk").first()
    return before, after, "/supervisor/build/" + (f"?{x['q']}" if x.get("q") else "")


@ensure_csrf_cookie
@require_GET
def build_list(request):
    """Supervisor › History builder: every shift log, to open and check or correct; Needs picks the ones still missing
    an operator or parts (from the paper log) or waiting for approval."""
    from .build import to_fill
    me, denied = _gate(request)
    if denied:
        return denied
    q = dict(request.GET.items())
    q.setdefault("from", (timezone.localdate() - timedelta(days=13)).isoformat())
    f = filters(q)
    want = request.GET.get("need") or ""
    request.session["build.list"] = {"q": request.GET.urlencode(), "line": f["line"], "need": want, "empty": bool(f["empty"])}   # for a log's Previous and Next
    needs = {x.pk: x.need for x in to_fill(f["line"], f["A"], f["B"])}
    qs = _build_logs(f["line"], want, f["empty"], needs).filter(start__gte=f["A"], start__lt=f["B"]).order_by("-start")
    n = qs.count()
    rows = list(qs[:300])
    for x in rows:
        x.need = needs.get(x.pk, "")
    lines = sorted({m.name for m in Machine.objects.all()} | ({f["line"]} if f["line"] else set()))
    return render(request, "supervisor/build_list.html", {
        "mode": "supervisor", "me": me, "f": f, "need": want, "rows": rows, "n": n, "lines": lines, "nobody": NOBODY, "can": perms.can(me, EDIT_PERM),
        **_tabs({**f, "tab": "build"}),
        "totals": {"Logs": n, "No operator": sum(1 for v in needs.values() if v == "operator"), "No parts": sum(1 for v in needs.values() if v == "parts")},
        "msg": request.GET.get("msg", "")[:200]})


def _mo(x, known=None):
    """A record's MO number as people see it (edit.seen)."""
    from .edit import seen
    return seen(x, known)[0]


def _span(a, b):
    from suite.templatetags.suite import clock
    return f"{clock(a)} – {clock(b)}" if b else f"{clock(a)} – running"


def _cols(kind, x, known=None):
    """The one-line summary of a record on a log's page: [(text, style)], style "" | "warn" | "ok" | "bad" | "muted"."""
    from suite.templatetags.suite import clock, num
    if kind == "downtime":
        return [(_span(x.start_time, x.end_time), ""), (f"{x.minutes} min", ""), (x.reason or "Not entered", "" if x.reason else "warn"), (x.notes, "muted")]
    if kind == "morun":
        from hmi import scrapby
        by = scrapby.of_run(x) if scrapby.reasons() else {}
        from .edit import seen
        no, part = seen(x, known)
        return [(f"MO {no}", ""), (part, ""), (f"{num(x.qty)} made", ""),
                (f"{num(x.scrap)} scrap" + (" (" + ", ".join(f"{k} {v}" for k, v in by.items()) + ")" if by else ""), ""), (_span(x.start_time, x.end_time), "muted")]
    if kind == "qc":
        from .edit import seen
        return [(clock(x.t), ""), (f"{seen(x, known)[0]} · {x.item}", ""), (x.by, ""), ("Pass" if x.passed else "Fail", "ok" if x.passed else "bad"), (f"{num(x.scrap)} scrap", "")]
    if kind == "roll":
        return [(f"Roll {x.roll}", ""), (x.material, ""), (f"Lot {x.lot}" if x.lot else "", ""), (f"MO {_mo(x, known)}" if x.mo else "", ""),
                (f"loaded {clock(x.t)}" + (f", off {clock(x.off_t)}" if x.off_t else ""), "muted")]
    return [(x.by or NOBODY, "" if x.by else "muted"), (_span(x.start, x.end), ""), (f"{x.minutes} min", ""), (x.ended, "muted")]


def _new_forms(sh, add_runs=True):
    """Blank forms to add a stop, MO run, QC check or roll tag to this log by hand (times start at the log's end). A
    finished log's MO runs are entered in one place, its Machine operator log (add_runs False): no second form for them."""
    from hmi.models import MoRun, RollTag
    at = sh.end or timezone.now()
    mo = sh.mo.number if sh.mo else ""
    blank = {"downtime": Downtime(shift=sh, line=sh.line, mo=mo, start_time=at, end_time=at, minutes=0),
             "morun": MoRun(shift=sh, line=sh.line, mo=mo, item="", start_time=sh.start, end_time=at),
             "qc": QCCheck(shift=sh, line=sh.line, mo=mo, item=sh.mo.part if sh.mo else "", by="", t=at, passed=True),
             "roll": RollTag(shift=sh, line=sh.line, mo=mo, roll="", by="", t=sh.start)}
    return {k: _fields(k, x) for k, x in blank.items() if add_runs or k != "morun"}


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def build_fill(request, pk):
    """A shift log's page in the History builder: the one place to check and correct everything on it (its details,
    MO runs, downtime, QC checks and scrap, roll tags, changeovers), add what the operator missed, fill it in from
    the paper log, and approve it."""
    from hmi import engine
    from hmi.models import MoRun, RollTag

    from .build import blank, hours, not_scheduled
    from .rejoin import offer as rejoin_offer
    from .edit import LABEL, summary
    from .models import HistoryEdit
    me, denied = _gate(request)
    if denied:
        return denied
    sh = ShiftRun.objects.select_related("mo", "machine").filter(pk=pk).first()
    if not sh:
        raise Http404("No such log")
    err, rows = request.GET.get("err", "")[:200], None
    if request.method == "POST":
        rows = _rows_posted(request.POST)
        if not perms.can(me, EDIT_PERM):
            err = "You don't have permission to correct history (Admin › Permissions › Correct history)."
        elif request.POST.get("split", "").isdigit():   # work out where a second part on the same recipe started; saves nothing
            from .build import split_row
            try:
                rows = [r for r in split_row(sh, rows, int(request.POST["split"])) if not blank(r)]
            except engine.Need as e:
                err = str(e)
        else:
            r = engine.execute("histFill", {"id": sh.pk, "rows": rows, "why": request.POST.get("why", "")}, engine.Ctx(user=me))
            if r.get("ok"):
                return HttpResponseRedirect(f"/supervisor/build/{sh.pk}/?{urlencode({'msg': r.get('msg') or 'Saved.'})}")
            err = r.get("error") or "That didn't save."
    from hmi.logoee import for_logs
    from hmi.recipes import part_for_recipe
    from scheduler.unassigned import on_log
    by_recipe = []
    if not sh.active:   # one row per recipe the machine had loaded, when it sends its recipe (also shown as a summary)
        from .build import recipe_rows
        by_recipe = recipe_rows(sh)
    if rows is None:
        rows = [dict(r) for r in by_recipe] or None
    if rows is None:   # otherwise one row for the whole log: its operator and MO, if it has them
        rows = [{"who": sh.user_name, "from": local(sh.start).strftime("%H:%M"), "to": local(sh.end).strftime("%H:%M") if sh.end else "",
                 "mo": sh.mo.number if sh.mo else "", "item": sh.mo.part if sh.mo else "", "qty": "", "scrap": ""}]
    st = engine.shift_stats(sh)
    recs = {"morun": MoRun.objects.filter(shift=sh).order_by("start_time"), "downtime": Downtime.objects.filter(shift=sh).order_by("start_time"),
            "qc": QCCheck.objects.filter(shift=sh).order_by("t"), "roll": RollTag.objects.filter(shift=sh).order_by("t"),
            "co": ChangeoverPiece.objects.filter(shift=sh).order_by("start")}
    recs = {k: list(v) for k, v in recs.items()}
    from .build import choices, missing
    offer = choices(sh, [r.get("recipe") or "" for r in rows]) if perms.can(me, EDIT_PERM) else None
    sections, known = [], {}
    for kind, title in (("morun", "MO runs and counts"), ("downtime", "Downtime"), ("qc", "QC checks and scrap"), ("roll", "Roll tags"), ("co", "Changeovers")):
        items = [{"x": x, "kind": kind, "cols": _cols(kind, x, known), "fields": _fields(kind, x, known), "split": kind == "downtime", "move": kind == "morun"} for x in recs[kind]]
        sections.append({"kind": kind, "title": title, "items": items, "label": LABEL[kind].lower()})
    ids = {k: [x.pk for x in v] for k, v in recs.items()}
    q = Q(kind="log", obj_id=sh.pk)
    for k, v in ids.items():
        if v:
            q |= Q(kind=k, obj_id__in=v)
    here = f"/supervisor/build/{sh.pk}/"
    loose, small = on_log(sh, timezone.now())
    for x in loose:
        x["part"] = part_for_recipe(x["recipe"], sh.line)[0] if x["recipe"] else ""
        x["list"] = list(offer["mo"]).index(x["recipe"]) if offer and x["recipe"] in offer["mo"] else 0   # the orders for that recipe, as you type
    if sh.uptime is None or sh.active:   # (worked out for the figures only, not saved)
        sh.uptime = engine.uptime_down(st)[0]
    oee = for_logs([sh])[sh.pk]
    ctx = _builder_ctx(me, rows, request.GET.get("msg", "")[:200], err, offer)
    ctx.update({"charts": shift_charts(sh), "idle": not (sh.active or sh.user_name or sh.count or recs["morun"]) and not all(d.reason for d in recs["downtime"] or [Downtime()]),
                "loose": loose, "looseN": sum(x["made"] for x in loose) + small, "looseSmall": small, "oee": oee, "canAssign": perms.can(me, "schedule.edit"),
                "missing": missing(sh), "gapReasons": engine.config().get("reasons") or [], "atLocal": _local_input(sh.start), "endLocal": _local_input(sh.end), "sh": sh, "hours": hours(sh), "st": st, "here": here, "sections": sections, "logFields": _fields("log", sh),
                "newForms": _new_forms(sh, add_runs=sh.active), "hasRuns": bool(recs["morun"]), "scrap": sum(x.scrap or 0 for x in recs["qc"]),
                "units": sum(x.qty or 0 for x in recs["morun"]), "summary": summary("log", sh),
                "edits": HistoryEdit.objects.filter(q).order_by("-t")[:80], "labels": LABEL,
                "notScheduled": not_scheduled(sh), "byRecipe": by_recipe, "rejoin": rejoin_offer(sh)})
    ctx["before"], ctx["after"], ctx["listUrl"] = _build_beside(request, sh)
    ctx["paperOpen"] = request.method == "POST" or (not sh.active and not ctx["units"] and (sh.count or 0) > 0)   # nothing on an MO yet
    return render(request, "supervisor/build_fill.html", ctx)


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def build_add(request):
    """Add a log by hand for time with no record at all."""
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    err, rows = "", [{}]
    form = {"machine": request.GET.get("machine", ""), "day": timezone.localdate().isoformat(), "start": "", "end": "", "shift_name": "", "why": ""}
    if request.method == "POST":
        rows = _rows_posted(request.POST)
        form.update({k: request.POST.get(k, "") for k in form})
        if not perms.can(me, EDIT_PERM):
            err = "You don't have permission to correct history (Admin › Permissions › Correct history)."
        else:
            r = engine.execute("histAdd", {**form, "rows": rows}, engine.Ctx(user=me))
            if r.get("ok"):
                return HttpResponseRedirect(f"/supervisor/build/?{urlencode({'msg': r.get('msg') or 'Saved.'})}")
            err = r.get("error") or "That didn't save."
    ctx = _builder_ctx(me, rows, "", err)
    ctx.update({"form": form, "machines": list(Machine.objects.order_by("sort", "id").values_list("name", flat=True))})
    return render(request, "supervisor/build_add.html", ctx)


def _reasons():
    from hmi import engine
    return list(engine.config().get("reasons") or [])


@require_http_methods(["POST"])
def down_batch(request):
    """Supervisor › Review & approve: approve the ticked logs (or take the approval back)."""
    me, denied = _gate(request)
    if denied:
        return denied
    back = request.POST.get("back") or "tab=review"
    if not back.startswith("tab="):
        back = "tab=review"
    from hmi import engine
    r = engine.execute("logsApprove", {"ids": request.POST.getlist("ids"), "undo": request.POST.get("undo")}, engine.Ctx(user=me))
    return HttpResponseRedirect("/supervisor/?" + back + "&" + urlencode({"msg": r.get("msg") if r["ok"] else r["error"]}))


def recipes_page(request):
    """Supervisor › Recipe names: every recipe the machines recorded, and one form to correct a name that was wrong
    (supervisor/edit.py recipeRename). Anyone in Supervisor sees it; Correct history changes it."""
    from django.db.models import Count, Max, Min, Sum

    from hmi import engine
    from hmi.models import PpmReading

    from .models import HistoryEdit
    me, denied = _gate(request)
    if denied:
        return denied
    can, err = perms.can(me, EDIT_PERM), ""
    if request.method == "POST":
        r = engine.execute("recipeRename", {k: request.POST.get(k, "") for k in ("line", "old", "new", "from", "to", "why")}, engine.Ctx(user=me))
        if r.get("ok"):
            return HttpResponseRedirect("/supervisor/recipes/?" + urlencode({"msg": r["msg"]}))
        err = r.get("error") or "That didn't save."
    line = request.GET.get("line", "")[:60]
    from plant.oldrecords import since
    qs = PpmReading.objects.filter(t__gte=since(timezone.make_aware(datetime(2000, 1, 1)))).exclude(recipe="")
    rows = (qs.filter(line=line) if line else qs).order_by().values("line", "recipe").annotate(n=Count("id"), made=Sum("units"), a=Min("t"), b=Max("t")).order_by("line", "-b")
    return render(request, "supervisor/recipes.html", {
        "mode": "supervisor", "me": me, "can": can, "err": err, "msg": request.GET.get("msg", "")[:300], "rows": list(rows[:500]), "line": line,
        "lines": list(Machine.objects.values_list("name", flat=True)), "p": request.POST if err else {},
        "edits": HistoryEdit.objects.filter(kind="recipe")[:30], "tabgroups": sv_tabgroups("recipes")})


def dropouts_page(request):
    """Supervisor › Pi dropouts: when a line's Pi stopped reporting, loading what it kept, and ignoring one (hmi/dropouts.py).
    Anyone in Supervisor sees it; Correct history changes it."""
    from hmi import dropouts, engine
    me, denied = _gate(request)
    if denied:
        return denied
    err, done = "", None
    if request.method == "POST":
        f, p = request.FILES.get("file"), {}
        if request.POST.get("do") == "ignore":
            name = "dropDown" if request.POST.get("as") == "down" else "dropIgnore"
            p = {k: request.POST.get(k, "") for k in ("id", "why", "undo", "reason")}
        else:
            name = "dropImport"
            if not f:
                err = "Pick the CSV file you copied from the Pi."
            elif f.size > 60_000_000:
                err = "That file is over 60 MB. Export a shorter period on the Pi."
            else:
                p = {"text": f.read().decode("utf-8", "replace"), "trust": request.POST.get("trust") == "1"}
        r = None if err else engine.execute(name, p, engine.Ctx(user=me))
        if r and r.get("ok"):
            if name != "dropImport":
                return HttpResponseRedirect("/supervisor/dropouts/?" + urlencode({"msg": r["msg"]}))
            done = {"msg": r["msg"], **r["data"]}
        elif r:
            err = r.get("error") or "That didn't save."
    return render(request, "supervisor/dropouts.html", {
        "mode": "supervisor", "me": me, "can": perms.can(me, EDIT_PERM), "err": err, "done": done, "msg": request.GET.get("msg", "")[:300],
        "rows": dropouts.listed(), "command": dropouts.COMMAND, "watched": dropouts.lines(), "reasons": engine.config().get("reasons") or [], "limit": engine.rules().get("dropoutMin", 2),
        "tabgroups": sv_tabgroups("dropouts")})


def raci_page(request):
    """Supervisor › RACI: who is Responsible, Accountable, Consulted and Informed for each task (supervisor/raci.py).
    Anyone in Supervisor sees it; Manage the team changes it. The form keeps what was typed when it can't be saved."""
    from hmi import engine

    from . import raci
    me, denied = _gate(request)
    if denied:
        return denied
    can = perms.can(me, "team.manage")
    data, err, msg = raci.get(), "", request.GET.get("msg", "")[:200]
    if request.method == "POST":
        roles = [r for r in (request.POST.get("roles") or "").replace("\n", ",").split(",")]
        n = int(request.POST.get("n") or 0)
        old = data["roles"]
        new = [" ".join(x.split()) for x in roles if x.strip()]
        cols = new if len(new) == len(old) else old   # same number of roles: renamed in place, so each column keeps its letters
        tasks = [{"area": request.POST.get(f"area_{i}", ""), "task": request.POST.get(f"task_{i}", ""),
                  "cells": {role: request.POST.get(f"c_{i}_{j}", "") for j, role in enumerate(cols)}} for i in range(min(n, 400))]
        r = engine.execute("raciSave", {"roles": roles, "tasks": tasks}, engine.Ctx(user=me))
        if r.get("ok"):
            return HttpResponseRedirect("/supervisor/raci/?" + urlencode({"msg": r.get("msg") or "Saved."}))
        err = r.get("error") or "That didn't save."
        data = {"roles": cols, "tasks": tasks}
    rows = [{"i": i, "t": t, "cells": [(j, role, (t.get("cells") or {}).get(role, "")) for j, role in enumerate(data["roles"])]}
            for i, t in enumerate(data["tasks"] + ([{"area": "", "task": "", "cells": {}}] * 5 if can else []))]
    return render(request, "supervisor/raci.html", {
        "mode": "supervisor", "me": me, "can": can, "roles": data["roles"], "rows": rows, "n": len(rows), "letters": raci.LETTERS,
        "words": raci.WORDS, "err": err, "msg": msg, "problems": raci.problems(raci.get()["tasks"]), "tabgroups": sv_tabgroups("raci")})
