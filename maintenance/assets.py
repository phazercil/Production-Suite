"""Maintenance › Assets and Meters & readings, the read side: the equipment explorer (the asset tree by machine, with
search, filters and what needs attention), one asset's workspace (requests, PMs, parts, events, calibration) and each
meter's health and history. Everything shown is worked out here from the records; the templates only display it.
The rules for saving are in cmms.py."""
from collections import Counter
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from hmi.models import PMTask, Ticket

from .actions import machines
from .cmms import CAL, below, cal_state, history, ticket_cost
from .models import AssetEvent, InventoryItem, InventoryMove, Meter
from plant.util import strf

FILTERS = [("", "All equipment"), ("in", "In service"), ("out", "Out of service"), ("retired", "Retired"), ("pm", "PM due"),
           ("cal", "Calibration due")]
STATE_BADGE = {"in": "ok", "hold": "failed", "out": "offline", "retired": "disabled"}   # {% stat %} kinds: icon and words, not colour alone
KIND_MARK = {"machine": "M", "assembly": "A", "component": "C", "instrument": "I"}
SEARCHED = ("name", "tag", "serial", "make", "model")
STALE_DAYS = 30      # a meter read by hand and not read in this long is stale
SILENT_MIN = 15      # a meter from a machine's data with no data in this long: the machine isn't sending


def flags(now, sched):
    """What needs attention, by asset id: open requests, PMs due (due, or a request open for it) and due soon."""
    open_ = Counter(Ticket.objects.exclude(status="Closed").exclude(asset=None).values_list("asset_id", flat=True))
    due, soon = Counter(), Counter()
    for r in sched:
        if r["task"].asset_id and r["state"] in ("due", "open"):
            due[r["task"].asset_id] += 1
        elif r["task"].asset_id and r["state"] == "soon":
            soon[r["task"].asset_id] += 1
    return open_, due, soon


def explorer(now, sched, q="", flt="", sel=None):
    """The equipment explorer: {groups: [{machine, nodes, n, attention}], counts, shown, total}. A node is
    {a, kids, match, n (assets under it), open, pm, cal, problem, badge}. Searching or filtering keeps each match in its
    place: the assets above it stay, marked as context (match False), so nothing moves to the top by itself."""
    from .cmms import asset_tree
    today = timezone.localdate()
    open_, due, _ = flags(now, sched)
    q = q.strip().lower()

    def hit(a):
        if flt in ("in", "out", "retired") and (a.state if a.state != "hold" else "out") != flt:
            return False
        if flt == "pm" and not due[a.pk]:
            return False
        if flt == "cal" and cal_state(a, today) not in ("fail", "due", "never"):
            return False
        return not q or any(q in str(getattr(a, f) or "").lower() for f in SEARCHED)

    open_path = below_up(sel) if sel else set()
    roots, stack = [], []
    rows = asset_tree()
    small = len(rows) <= 60   # a short list opens fully; a long one opens to each machine's top level and the asset picked
    for r in rows:
        a = r["a"]
        cal = cal_state(a, today)
        node = {"a": a, "kids": [], "match": hit(a), "n": 0, "open": open_[a.pk], "pm": due[a.pk], "cal": cal,
                "calBadge": (CAL[cal][0], "Cal: " + CAL[cal][1].lower()) if cal in ("fail", "due", "never") else None,
                "openTxt": f"{open_[a.pk]} request{'s' if open_[a.pk] != 1 else ''} open", "problem": r["problem"],
                "badge": STATE_BADGE[a.state], "mark": KIND_MARK.get(a.kind, "C"), "depth": r["depth"],
                "expand": small or bool(q or flt) or r["depth"] == 0 or a.pk in open_path}
        node["attention"] = bool(node["open"] or node["pm"] or node["calBadge"] or node["problem"])
        del stack[r["depth"]:]
        (stack[-1]["kids"] if stack else roots).append(node)
        for up in stack:
            up["n"] += 1
        stack.append(node)

    def prune(nodes):   # a match, or the way down to one
        out = []
        for n in nodes:
            n["kids"] = prune(n["kids"])
            if n["match"] or n["kids"]:
                out.append(n)
        return out

    def flat(nodes):
        for n in nodes:
            yield n
            yield from flat(n["kids"])
    everything = [n for n in flat(roots) if not n["a"].template]   # an equipment type's pieces aren't equipment
    counts = {"total": len(everything), "in": sum(1 for n in everything if n["a"].state == "in"),
              "out": sum(1 for n in everything if n["a"].state in ("out", "hold")),
              "retired": sum(1 for n in everything if n["a"].state == "retired"),
              "open": sum(1 for n in everything if n["open"]), "pm": sum(1 for n in everything if n["pm"]),
              "cal": sum(1 for n in everything if n["cal"] in ("fail", "due"))}
    roots = prune(roots) if (q or flt) else roots
    from .types import TYPES
    names = list(dict.fromkeys(machines() + sorted({n["a"].machine for n in roots} - {TYPES}) + [TYPES]))   # the types last
    groups = []
    for m in names:
        nodes = [n for n in roots if n["a"].machine == m]
        inside = list(flat(nodes))
        if nodes:
            groups.append({"machine": m, "nodes": nodes, "n": len(inside), "attention": sum(1 for n in inside if n["attention"])})
    return {"groups": groups, "counts": counts, "shown": sum(1 for g in groups for n in flat(g["nodes"]) if n["match"]),
            "filtered": bool(q or flt)}


def below_up(a):
    """The ids of the assets above one (so the explorer opens down to it)."""
    out, seen = set(), set()
    while a and a.pk not in seen:
        seen.add(a.pk)
        out.add(a.parent_id)
        a = a.parent
    return out


def detail(a, now, sched):
    """One asset's workspace. Requests, PMs, parts and events are its own and those of everything under it."""
    today = timezone.localdate()
    ids = below(a.pk)
    tickets = list(Ticket.objects.filter(asset_id__in=ids).select_related("asset").prefetch_related("labor").order_by("-t")[:200])
    used = {}
    for m in InventoryMove.objects.filter(kind="used", ticket__in=tickets).select_related("item"):
        used.setdefault(m.ticket_id, []).append(m)
    work = [{"t": t, "cost": ticket_cost(t, list(t.labor.all()), used.get(t.id, []))["total"],
             "on": t.asset.name if t.asset_id != a.pk else "", "tab": "done" if t.status == "Closed" else "requests"} for t in tickets]
    pms = [r for r in sched if r["task"].asset_id in ids]
    parts = [{"m": m, "cost": None if (m.unit_cost if m.unit_cost is not None else m.item.unit_cost) is None
              else round(m.qty * (m.unit_cost if m.unit_cost is not None else m.item.unit_cost), 2)}
             for m in InventoryMove.objects.filter(Q(asset_id__in=ids) | Q(ticket__asset_id__in=ids), kind="used").select_related("item", "ticket")[:200]]
    cal = cal_state(a, today)
    par = a.parent
    year = now - timedelta(days=365)
    from .assetsettings import get, rows_text
    st = get(a.pk)
    return {"a": a, "badge": STATE_BADGE[a.state], "kids": len(ids) - 1, "settings": st, "settingsText": rows_text(st),
            "problem": (f"It's listed under {par.name}, which is on {par.machine}, not {a.machine}. Pick the asset it goes under again."
                        if par and par.machine != a.machine else ""),
            "work": work, "pms": pms, "parts": parts, "bom": list(InventoryItem.objects.filter(fit_assets__in=ids, active=True).distinct().order_by("name")),
            "events": list(AssetEvent.objects.filter(asset_id__in=ids).select_related("asset", "ticket")[:200]),
            "recent": history(a)[:8],
            "nOpen": sum(1 for t in tickets if t.status != "Closed"),
            "pmDue": sum(1 for r in pms if r["state"] in ("due", "open")), "pmSoon": sum(1 for r in pms if r["state"] == "soon"),
            "repairs": Ticket.objects.filter(asset_id__in=ids, pm__isnull=True, t__gte=year).count(),
            "cal": cal, "calBadge": CAL.get(cal), "calLast": a.calibrations.first(), "cals": list(a.calibrations.all()[:50]),
            "showCal": bool(a.cal_every or a.cal_hold or a.calibrations.exists()),
            "meters": [meter_row(m, now) for m in Meter.objects.filter(asset_id__in=ids)],
            "newMachine": f"{a.machine}|{a.pk}"}


# ------------------------------------------------------------------ meters
def meter_state(m, now):
    """(badge, words, what it means). A reading that's missing, stale or wasn't a number is said so, never shown as 0."""
    if not m.active:
        return "disabled", "Not in use", "This meter is switched off."
    if m.source == "field":
        if m.fault == "invalid":
            return "failed", "Invalid reading", f"The field {m.field} in {m.machine}'s data isn't a number. The last good reading is kept."
        if m.fault == "missing":
            return "offline", "Field missing", f"{m.machine}'s data doesn't have the field {m.field}. The last good reading is kept."
        if not m.checked_at:
            return "na", "No reading yet", f"Nothing has come from {m.machine}'s data for {m.field} yet."
        mins = (now - m.checked_at).total_seconds() / 60
        if mins > SILENT_MIN:
            return "offline", "No data from the machine", f"{m.machine} hasn't sent {m.field} since {strf(timezone.localtime(m.checked_at), '%b %-d %H:%M')}."
        return "ok", "Reading", "Read from the machine's data each minute."
    if not m.read_at:
        return "na", "No reading yet", "Nobody has read this meter yet."
    days = (now - m.read_at).days
    if days >= STALE_DAYS:
        return "stale", "Stale", f"Not read in {days} days. PMs on it can't come due until it's read."
    return "ok", "Read", "Read by hand."


def meter_row(m, now):
    badge, words, why = meter_state(m, now)
    return {"m": m, "badge": badge, "words": words, "why": why, "has": bool(m.read_at or m.checked_at or m.value),
            "seen": m.checked_at if m.source == "field" else m.read_at}


def meter_list(now, q="", machine=""):
    qs = Meter.objects.select_related("asset").exclude(asset__template=True)   # an equipment type's meters aren't read
    if machine:
        qs = qs.filter(machine=machine)
    q = q.strip().lower()
    rows = [meter_row(m, now) for m in qs]
    if q:
        rows = [r for r in rows if any(q in str(v).lower() for v in (r["m"].name, r["m"].machine, r["m"].asset.name if r["m"].asset else "",
                                                                     r["m"].unit, r["m"].field, r["words"]))]
    return rows


def meter_detail(m, now, sched):
    """A meter's readings (newest first, each with the change since the one before), its resets, the PMs that go by it
    and the points of its history chart."""
    rs = list(m.readings.all()[:200])
    rows = []
    for i, r in enumerate(rs):
        prev = rs[i + 1] if i + 1 < len(rs) else None
        rows.append({"r": r, "prev": prev, "delta": None if prev is None or r.reset else r.value - prev.value,
                     "auto": r.by == "machine data"})
    by_task = {r["task"].pk: r for r in sched}
    return {**meter_row(m, now), "rows": rows, "resets": [r for r in rs if r.reset], "chart": chart(list(reversed(rs))),
            "pms": [by_task.get(t.pk) or {"task": t} for t in PMTask.objects.filter(meter=m)]}


def chart(rs, w=640, h=150, pad=6):
    """The reading history as a line: [{x, y}] scaled into a w × h box. None with fewer than two readings."""
    if len(rs) < 2:
        return None
    t0, t1 = rs[0].t, rs[-1].t
    lo, hi = min(r.value for r in rs), max(r.value for r in rs)
    span, rng = max((t1 - t0).total_seconds(), 1), (hi - lo) or 1
    pts = [(round(pad + (w - 2 * pad) * (r.t - t0).total_seconds() / span, 1), round(h - pad - (h - 2 * pad) * (r.value - lo) / rng, 1)) for r in rs]
    return {"w": w, "h": h, "points": " ".join(f"{x},{y}" for x, y in pts), "lo": lo, "hi": hi, "from": t0, "to": t1, "n": len(rs),
            "resets": [{"x": pts[i][0]} for i, r in enumerate(rs) if r.reset]}
