"""The daily email report (Admin › Alerts › Daily report): what happened in the plant for the day, built from the
same numbers as Reports. The plant chooses what goes in it (which sections, in which period, a subject and a note at
the top); it goes out once a day at a set time to everyone ticked for it, as a formatted email with a plain-text copy."""
from datetime import timedelta

from django.template.loader import render_to_string
from django.utils import timezone

from plant.models import PlantSettings
from plant.oldrecords import since
from plant.util import strf

# key, what Admin calls it, what it holds (in the order they appear in the email)
SECTIONS = [
    ("summary", "Plant summary", "Filters made, OEE (uptime × speed × good), downtime and scrap for the whole plant"),
    ("lines", "By line", "Each line's filters made, OEE, uptime, downtime, scrap and failed QC checks"),
    ("shifts", "By line and shift", "The same for each shift on each line"),
    ("downtime", "Top downtime reasons", "The five reasons that cost the most minutes, with the number of stops"),
    ("mos", "MO runs", "Every MO run in the period: line, MO, filter, quantity made and scrapped"),
    ("quality", "Quality", "QC checks done and failed, automatic checks failed, scrap"),
    ("startup", "Running during start-up", "How many start-up minutes each line ran"),
    ("attention", "Needs attention", "Failed QC checks waiting for review, high-priority maintenance, PMs due, parts to reorder, lines not reporting"),
]
KEYS = [k for k, _, _ in SECTIONS]
PERIODS = [("last24", "The 24 hours before it's sent"), ("yesterday", "Yesterday (midnight to midnight)"),
           ("today", "Today so far (for an end-of-day send)")]
DEFAULT = {"at": "", "sections": KEYS, "period": "last24", "subject": "", "note": ""}


def config():
    """The saved report settings, with the defaults filled in (older plants saved only the time)."""
    cfg = {**DEFAULT, **((PlantSettings.load().settings or {}).get("digest") or {})}
    cfg["sections"] = [k for k in KEYS if k in (cfg.get("sections") or [])]
    if cfg["period"] not in dict(PERIODS):
        cfg["period"] = "last24"
    return cfg


def window(now, period):
    """(start, end, words) of the period the report covers."""
    loc = timezone.localtime(now)
    midnight = loc.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "yesterday":
        a = midnight - timedelta(days=1)
        return a, midnight, f"{strf(a, '%A %b %-d')}"
    if period == "today":
        return midnight, now, f"{strf(loc, '%A %b %-d')}, to {strf(loc, '%-I:%M %p')}"
    return now - timedelta(hours=24), now, f"The 24 hours to {strf(loc, '%a %b %-d, %-I:%M %p')}"


def _pct(v):
    return "—" if v is None else f"{v:.0f}%"


def build(now, cfg):
    """The report's content: {"title", "period", "note", "sections": {key: data}} for the sections chosen."""
    from reports.engine import downtime_intel, parse_scope, summarize
    a, b, words = window(now, cfg["period"])
    stop = (PlantSettings.load().config.get("rules") or {}).get("stopPpm", 5)
    want = set(cfg["sections"])
    tot, rows = summarize(parse_scope("plant"), a, b, stop)
    S = {}
    if "summary" in want:
        S["summary"] = [("Filters made", f"{tot['units']:,}"), ("OEE", _pct(tot.get("oee"))), ("Uptime", _pct(tot.get("uptime"))),
                        ("Speed", _pct(tot.get("perf"))), ("Good", _pct(tot.get("quality"))), ("Downtime", f"{tot['down'] / 60:.1f} h"),
                        ("Scrap", f"{tot.get('scrap') or 0:,}")]
    line_rows = [{"name": k, "made": r["units"], "oee": _pct(r.get("oee")), "uptime": _pct(r.get("uptime")), "down": round(r["down"]),
                  "scrap": r.get("scrap") or 0, "qcFail": (r.get("qcFail") or 0) + (r.get("aqFail") or 0), "runStart": r.get("runStart") or 0}
                 for k, r in sorted(rows.items())]
    if "lines" in want:
        S["lines"] = line_rows
    if "shifts" in want:
        out = []
        for ln in rows:
            _, srows = summarize(parse_scope(f"line:{ln}"), a, b, stop)
            out += [{"line": ln, "shift": k, "made": r["units"], "oee": _pct(r.get("oee")), "down": round(r["down"])}
                    for k, r in sorted(srows.items())]
        S["shifts"] = out
    if "downtime" in want:
        di = downtime_intel(parse_scope("plant"), a, b)
        S["downtime"] = {"top": [{"reason": x["reason"], "min": round(x["min"]), "n": x["n"]} for x in di["pareto"][:5]],
                         "lost": di.get("lostFilters") or 0}
    if "mos" in want:
        from .models import MoRun
        S["mos"] = [{"line": r.line, "mo": r.mo, "part": r.item, "qty": r.qty, "scrap": r.scrap}
                    for r in MoRun.objects.filter(end_time__gt=a, end_time__lte=b).order_by("line", "end_time")[:60]]
    if "quality" in want:
        S["quality"] = [("QC checks done", f"{tot.get('qc') or 0:,}"), ("QC checks failed", f"{tot.get('qcFail') or 0:,}"),
                        ("Automatic checks failed", f"{tot.get('aqFail') or 0:,}"), ("Scrap", f"{tot.get('scrap') or 0:,}")]
    if "startup" in want:
        S["startup"] = [{"name": r["name"], "min": r["runStart"]} for r in line_rows if r["runStart"]]
    if "attention" in want:
        S["attention"] = attention(now)
    title = cfg.get("subject") or "Plant report"
    return {"title": title, "period": words, "note": cfg.get("note") or "", "sections": S, "order": [k for k in KEYS if k in S],
            "names": {k: n for k, n, _ in SECTIONS}, "made": tot["units"], "oee": _pct(tot.get("oee"))}


def attention(now):
    """What needs someone now: [(label, count, [details])]."""
    from maintenance.models import InventoryItem
    from plant import health
    from plant.models import Machine

    from . import pm
    from .models import LineState, PMTask, QCCheck, ShiftRun, Ticket
    high = list(Ticket.objects.exclude(status="Closed").filter(priority="High").order_by("t")[:10])
    overdue = [t for t in PMTask.objects.filter(active=True) if pm.status(t, now)["state"] in ("due", "open")]
    low = [i for i in InventoryItem.objects.filter(active=True) if i.low]
    lss = {x.machine_id: x for x in LineState.objects.all()}
    shs = {x.machine_id: x for x in ShiftRun.objects.filter(active=True)}
    quiet = [m.name for m in Machine.objects.filter(Machine.kiosk_q(), active=True)
             if health.machine_state(m, lss.get(m.pk), shs.get(m.pk), now)[0] == "not reporting"]
    return [("Failed QC checks waiting for a supervisor", QCCheck.objects.filter(passed=False, review="pending", t__gte=since(timezone.now() - timedelta(days=3650))).count(), []),
            ("High-priority maintenance requests open", len(high), [f"#{t.pk} {t.machine}: {t.type}" for t in high]),
            ("Planned maintenance due or overdue", len(overdue), [f"{t.machine}: {t.title}" for t in overdue[:10]]),
            ("Parts at or below their reorder point", len(low), [f"{i.name} ({i.part_no or 'no part #'}): {i.qty:g} on hand, reorder at {i.min_qty:g}" for i in low[:15]]),
            ("Lines not reporting machine data", len(quiet), quiet)]


def render(now, cfg=None):
    """(subject, plain text, html) of the report."""
    cfg = cfg or config()
    D = build(now, cfg)
    subject = f"{D['title']} · {D['made']:,} made · OEE {D['oee']}"
    return subject, render_to_string("hmi/email/digest.txt", {"D": D}).strip() + "\n", render_to_string("hmi/email/digest.html", {"D": D})
