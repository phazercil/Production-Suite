"""What the Data Kiosk wall screen shows, worked out on the server. The page only displays it."""
import time
from urllib.parse import urlencode, quote

from django.db.models import Count, Sum
from django.utils import timezone

from hmi.engine import shift_stats, uptime_down
from reports.engine import oee_level
from hmi.kscreen import goal_bar, unit_words
from hmi.recipes import recipe_marks
from hmi.models import LineState, PpmReading, ShiftRun
from plant.models import MO, Machine, PlantSettings
from suite.svg import speed_chart
from plant.util import strf

STATE_PILL = {"running": ("ok", "Running"), "changeover": ("warn", "Changeover"), "stopped": ("bad", "Stopped")}



def target_speed(m, mo):
    """The running filter's own speed (Part data), else the machine's rated speed."""
    from plant.util import own_speed, part_spec
    return own_speed(part_spec(mo.part), m.name) or float(m.ppm or 0) if mo else float(m.ppm or 0)


def throughput(m, sh, mo):
    """The running MO's filters made per running minute against what its target speed makes of that part (the pleats
    the machine reported, else Part data's; or mm per part), as a %: None when it can't be told."""
    from plant import units
    from plant.util import part_spec
    if not (mo and sh and m.ppm):
        return None
    spec, speed = part_spec(mo.part, stage=m.stage), target_speed(m, mo)
    made = ideal = 0.0
    for r in PpmReading.objects.filter(shift=sh, run=True, t__gte=sh.mo_start or sh.start).values("pleats").annotate(u=Sum("units"), n=Count("id")):
        pl = r["pleats"] if r["pleats"] and units.unit(m) == "ppm" else None
        if units.unit(m) == "ppm" and not (pl or (spec or {}).get("pleats")):
            continue
        per = units.per_part(m, spec, pl)
        if per:
            made += r["u"] or 0
            ideal += r["n"] * speed / per
    return min(150.0, 100 * made / ideal) if ideal else None

def grafana(settings):
    g = settings.get("grafana") or {}
    return g if g.get("on") and g.get("url") and g.get("uid") else None


def panel_src(g, k, panel, line):
    q = {"orgId": g.get("org") or 1, "panelId": panel, "from": k.get("range") or "now-12h", "to": "now", "refresh": g.get("refresh") or "10s",
         "theme": "dark"}
    if g.get("lineVar"):
        q["var-" + g["lineVar"]] = line
    return f"{g['url'].rstrip('/')}/d-solo/{quote(g['uid'], safe='')}/{quote(g.get('slug') or '_', safe='')}?{urlencode(q)}"


def dash_src(g, k):
    q = {"orgId": g.get("org") or 1, "from": k.get("range") or "now-12h", "to": "now", "refresh": g.get("refresh") or "10s", "theme": "dark",
         "kiosk": ""}
    return f"{g['url'].rstrip('/')}/d/{quote(g['uid'], safe='')}/{quote(g.get('slug') or '_', safe='')}?{urlencode(q)}"


def machine_named(name):
    """The pleating line /data/<name>/ is about (any letter case), or None."""
    return Machine.objects.filter(Machine.kiosk_q(), name__iexact=str(name or "").strip()).first()


def layout(focus=None):
    """The page's shape: which lines are on screen (rotation), and which panels each one has. `focus`: one machine
    only (/data/<name>/), never rotated and never the whole Grafana dashboard."""
    st = PlantSettings.load()
    s = st.settings
    g, k = grafana(s), s.get("kiosk") or {}
    lines = list(Machine.objects.filter(Machine.kiosk_q(), active=True).order_by("sort", "id"))
    rotate = 0 if focus else int(float(k.get("rotate") or 0))
    show = [focus] if focus else lines
    if rotate > 0 and len(lines) > 1:
        show = [lines[int(time.time() // rotate) % len(lines)]]
    dash = bool(g and k.get("layout") == "dashboard" and not focus)
    if g and not dash:
        panels = [{"title": p.get("title") or "", "panel": p.get("panel")} for p in (k.get("panels") or []) if p.get("panel")]
    else:
        panels = [] if g else [{"title": "Line rate · this shift", "builtin": True}]
    cols = max(1, min(int(float(k.get("cols") or 3)), len(panels) or 1))
    bands = [{"name": m.name, "panels": [{**p, "src": panel_src(g, k, p["panel"], m.name)} if not p.get("builtin") else p for p in panels]}
             for m in show]
    return {"grafana": bool(g), "dash": dash, "dashSrc": dash_src(g, k) if dash else "", "bands": bands, "any": bool(lines),
            "rotate": rotate if rotate > 0 and len(lines) > 1 else 0, "minCol": 260 if cols > 2 else 340, "demo": st.demo,
            "planAt": st.plan_at, "focus": focus.name if focus else "", "lines": [m.name for m in lines]}


CHART_HOURS = 8   # the charts' width when no line is in a shift


def chart_window(t):
    """The time axis every line's chart shares, so they read across: (start, end) of the shift now. Lines on different
    shifts: from the first to start to the last to end. No line in a shift: the last CHART_HOURS hours."""
    from datetime import timedelta

    from hmi.engine import machine_window
    wins = [machine_window(m, t) for m in Machine.objects.filter(Machine.kiosk_q(), active=True)]
    on = [w for w in wins if not w["noShift"]]
    if on:
        return min(w["s"] for w in on), max(w["e"] for w in on)
    return t - timedelta(hours=CHART_HOURS), t


def line_card(name):
    m = Machine.objects.filter(Machine.kiosk_q(), name=name).first()
    if not m:
        return None
    sh = ShiftRun.objects.filter(machine=m, active=True).select_related("mo").first()
    ls = LineState.objects.filter(machine=m).first()
    feed = (ls.feed if ls else {}) or {}
    on = bool(sh)
    lock = None
    if not on:
        from hmi.kscreen import lockout_for
        lock = lockout_for(m.name) if not m.active else None
        pill = ("bad", "Locked out") if lock else ("bad", "Out of service") if not m.active else ("idle", "Idle")
    else:
        pill = STATE_PILL.get(sh.state, ("idle", sh.state.title()))
    now = timezone.now()
    start, end = chart_window(now)
    pts = list(PpmReading.objects.filter(machine=m, t__gte=start, t__lte=end).order_by("t").values_list("t", "ppm")[:3000])
    mo = sh.mo if on and sh.mo_id else None
    nxt = MO.objects.filter(line=m, status="OPEN").exclude(pk=mo.pk if mo else None).order_by("seq").first()
    st = shift_stats(sh) if on else None
    good = max(0, mo.produced - mo.scrap) if mo else 0
    no_data = bool(on and feed.get("t") and not feed.get("ok"))
    if no_data:
        pill = ("warn", "Not reporting")   # not the same as stopped: the machine's data isn't coming in
    perf = tput = oee = None
    if on and m.ppm:
        agg = PpmReading.objects.filter(shift=sh, run=True).aggregate(s=Sum("ppm"), n=Count("id"))
        if agg["n"]:
            perf = min(150.0, 100 * (agg["s"] or 0) / (agg["n"] * target_speed(m, mo)))   # against the filter's own speed
            tput = throughput(m, sh, mo)
            qual = 100 * good / mo.produced if mo and mo.produced else 100.0 if not (mo and mo.scrap) else None
            p = tput if tput is not None else perf
            if st and qual is not None:
                oee = st["uptime"] * p * qual / 10000
    goal = None
    from hmi.filtergoal import filter_goal, has_goal
    if on and has_goal(m):
        goal = goal_bar(filter_goal(sh, timezone.now()))
    up, down = uptime_down(st) if st else (None, None)   # nothing measured yet: —, not 100%
    return {
        "goal": goal, "manual": bool(on and not no_data and feed.get("manual")),
        "name": m.name, "color": m.color, "rated": int(m.ppm), "on": on, "pill": pill, "unitName": unit_words(m)["unit_name"].lower(),
        "speed": pts[-1][1] if on and pts else 0,
        "mo": {"number": mo.number, "item": mo.part, "good": good, "qty": mo.qty, "pct": min(100, good / mo.qty * 100) if mo.qty else 0} if mo else None,
        "changeover": on and sh.state == "changeover",
        "next": {"number": nxt.number, "item": nxt.part} if nxt else None,
        "count": sh.count if on else None,
        "uptime": up, "down": down, "uptimeBad": up is not None and up < 80, "downBad": down is not None and down > 30,
        "who": sh.user_name if on else "", "since": timezone.localtime(sh.start) if on else None,
        "lockout": f"Maintenance request #{lock.pk}: {lock.type} · {lock.lockout_by}" if lock else "",
        "recipe": feed.get("recipe") or "", "alarm": _alarm_words(feed.get("alarm") or {}),
        "gap": _gap_words(feed.get("belt") or {}),
        "noData": no_data, "perf": round(perf) if perf is not None else None, "tput": round(tput) if tput is not None else None, "oee": round(oee) if oee is not None else None,
        "oeeBad": oee_level(oee) == "bad",   # Rules › OEE shown red below
        "chart": speed_chart(pts, target_speed(m, mo) if on else m.ppm, label=f"Speed of {m.name}", start=start, end=end, now=now, **unit_words(m),
                             rx=recipe_marks(m.name, pts[0][0], pts[-1][0], starts=[sh.start] if on else []) if pts else ()),
    }


def _alarm_words(al):
    """The line's alarm now (hmi/alarms.py): "In alarm since 12:31 · 1005: REPAIR OPEN 74FC1", or ""."""
    if not al.get("since"):
        return ""
    from plant.util import from_ms
    what = f"{al['code']}: {al['text']}" if al.get("code") and al.get("text") else al.get("code") or al.get("text") or ""
    return f"In alarm since {strf(timezone.localtime(from_ms(al['since'])), '%-I:%M %p')}" + (f" · {what}" if what else "")


def _gap_words(b):
    """A belt line's gap against its range (hmi/belt.py): {"text", "bad"} or None."""
    if b.get("gap") is None:
        return None
    return {"text": f"Gap {b['gap']:g} mm ({b['min']:g}–{b['max']:g})" + (f" · {b['outN']} filters out of range" if b.get("warn") else ""),
            "bad": bool(b.get("out"))}

