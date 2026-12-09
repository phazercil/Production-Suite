"""Supervisor › Review & approve and Supervisor › Red flags.

Review & approve: each closed shift log with the operator's numbers beside the machine data's (each MO run's final
count at End order against what the machine counted, and the counter read at End shift against what the machine
data last read), so a difference can be corrected (History › Edit) before the log is approved.

Red flags: shift logs with high downtime, long changeovers and stops close together, by the limits set in Quality ›
Quality report › Red flag limits. A limit left blank is a flag that's off.
"""
from django.db.models import Q, Sum

from hmi.engine import NO_SHIFT, audit, cmd, need, settings_obj, shift_stats, uptime_down
from hmi.models import ChangeoverPiece, Downtime, MoRun, ShiftRun

PERM = "history.edit"
LIMITS = (("downPct", "Downtime in a shift log above", "%", 100), ("coMin", "A changeover longer than", "min", 1440),
          ("gapMin", "Stops closer together than", "min", 1440))
KINDS = (("High downtime", "downPct"), ("Long changeover", "coMin"), ("Stops close together", "gapMin"))   # each flag and its limit


def limits():
    """{key: number or None}: None is a flag that's off."""
    raw = (settings_obj().config or {}).get("flagLimits") or {}
    out = {}
    for k, *_ in LIMITS:
        try:
            out[k] = float(raw[k]) if raw.get(k) not in (None, "") else None
        except (TypeError, ValueError):
            out[k] = None
    return out


# ------------------------------------------------------------------ review & approve
def review(f):
    """Closed shift logs in the filter's days: [{x, runs: [{run, diff}], counterDiff, differs}], and the totals."""
    qs = ShiftRun.objects.filter(active=False, start__gte=f["A"], start__lt=f["B"])
    qs = qs.exclude(Q(person__isnull=True) & Q(count=0) & Q(shift_name__in=[NO_SHIFT, ""]))   # nobody on it, nothing made
    if f["line"]:
        qs = qs.filter(line=f["line"])
    if f["result"] != "all":
        qs = qs.filter(approved_at__isnull=f["result"] != "done")
    logs = list(qs.order_by("start")[:300])
    runs = {}
    for r in MoRun.objects.filter(shift__in=logs).order_by("start_time"):
        runs.setdefault(r.shift_id, []).append({"r": r, "diff": None if r.machine_qty is None else r.qty - r.machine_qty})
    rows = []
    for x in logs:
        if x.uptime is None or x.down_mins is None:
            x.uptime, x.down_mins = uptime_down(shift_stats(x))
        cd = None if x.op_counter is None or x.log_counter is None else x.op_counter - x.log_counter
        rr = runs.get(x.pk, [])
        rows.append({"x": x, "runs": rr, "counterDiff": cd, "differs": bool(cd) or any(r["diff"] for r in rr)})
    todo = ShiftRun.objects.filter(active=False, approved_at__isnull=True, start__gte=f["A"], start__lt=f["B"]).exclude(
        Q(person__isnull=True) & Q(count=0) & Q(shift_name__in=[NO_SHIFT, ""])).count()
    return rows, {"Logs": len(rows), "Waiting for approval": todo, "Differences": sum(1 for r in rows if r["differs"])}


@cmd("logsApprove", PERM)
def logs_approve(p, ctx):
    """Approve the ticked shift logs (or take an approval back): who and when are kept on the log."""
    ids = [int(x) for x in (p.get("ids") or []) if str(x).isdigit()][:500]
    need(ids, "Tick the shift logs to approve first.")
    undo = str(p.get("undo") or "") == "1"
    qs = ShiftRun.objects.filter(pk__in=ids, active=False)
    n = qs.update(approved_by="" if undo else ctx.by, approved_at=None if undo else ctx.now)
    need(n, "Those logs are still running or no longer on file.")
    audit(ctx, f"{'Took back approval of' if undo else 'Approved'} {n} shift log{'s' if n != 1 else ''}: {', '.join(map(str, ids[:20]))}")
    return {"msg": f"{'Approval taken back on' if undo else 'Approved'} {n} shift log{'s' if n != 1 else ''}."}


@cmd("flagLimitsSet", "quality.tolerances")
def flag_limits_set(p, ctx):
    """Quality › Quality report › Red flag limits. Blank turns that flag off."""
    out = {}
    for k, label, unit, top in LIMITS:
        raw = str(p.get(k) if p.get(k) is not None else "").strip()
        if raw == "":
            out[k] = None
            continue
        try:
            v = float(raw)
        except ValueError:
            v = -1
        need(0 < v <= top, f"{label}: enter a number of {'percent' if unit == '%' else 'minutes'} above 0 and up to {top}, or leave it blank.")
        out[k] = v
    st = settings_obj()
    st.config = {**(st.config or {}), "flagLimits": out}
    st.save(update_fields=["config"])
    audit(ctx, "Red flag limits set: " + ", ".join(f"{k} {'off' if v is None else v}" for k, v in out.items()))
    return {"msg": "Red flag limits saved."}


# ------------------------------------------------------------------ red flags
def flags(f):
    """The red flags in the filter's days: ({"rows": [...], "byLine": [...], "limits": {...}}, totals)."""
    lim = limits()
    rows = []
    if lim["downPct"] is not None:
        qs = ShiftRun.objects.filter(start__gte=f["A"], start__lt=f["B"])
        if f["line"]:
            qs = qs.filter(line=f["line"])
        for x in qs.exclude(Q(person__isnull=True) & Q(count=0) & Q(shift_name__in=[NO_SHIFT, ""]))[:2000]:
            st = shift_stats(x)
            if st["mins"] and 100 - st["uptime"] > lim["downPct"]:
                rows.append({"kind": "High downtime", "line": x.line, "t": x.start, "shift": x.pk,
                             "text": f"{x.shift_name or 'Shift'}{' · ' + x.user_name if x.user_name else ''}: down {100 - st['uptime']}% "
                                     f"({st['down']} of {st['mins']} min)"})
    if lim["coMin"] is not None:
        qs = ChangeoverPiece.objects.filter(start__gte=f["A"], start__lt=f["B"])
        if f["line"]:
            qs = qs.filter(line=f["line"])
        for c in qs.values("co_id", "line").annotate(mins=Sum("minutes")).order_by():
            if (c["mins"] or 0) > lim["coMin"]:
                first = ChangeoverPiece.objects.filter(co_id=c["co_id"]).order_by("start").first()
                rows.append({"kind": "Long changeover", "line": c["line"], "t": first.start, "shift": first.shift_id,
                             "text": f"{c['mins']} min" + (f": MO {first.old_mo} → MO {first.new_mo}" if first.old_mo or first.new_mo else "")
                                     + (f" · {first.by}" if first.by else "")})
    if lim["gapMin"] is not None:
        qs = Downtime.objects.filter(start_time__gte=f["A"], start_time__lt=f["B"]).exclude(reason="Changeover")
        if f["line"]:
            qs = qs.filter(line=f["line"])
        prev = {}
        for d in qs.order_by("line", "start_time")[:20000]:
            p = prev.get(d.line)
            if p:
                gap = (d.start_time - p.end_time).total_seconds() / 60
                if 0 <= gap < lim["gapMin"]:
                    rows.append({"kind": "Stops close together", "line": d.line, "t": d.start_time, "shift": d.shift_id,
                                 "text": f"ran {round(gap)} min between stops ({p.minutes} min, then {d.minutes} min)"
                                         + (f" · {d.reason}" if d.reason else "")})
            prev[d.line] = d
    rows.sort(key=lambda r: r["t"], reverse=True)
    by = {}
    for r in rows:
        b = by.setdefault(r["line"], {"line": r["line"], "High downtime": 0, "Long changeover": 0, "Stops close together": 0})
        b[r["kind"]] += 1
    by_line = sorted(by.values(), key=lambda b: -(b["High downtime"] + b["Long changeover"] + b["Stops close together"]))
    return {"rows": rows[:500], "byLine": by_line, "limits": lim, "off": all(v is None for v in lim.values())}, {
        "Red flags": len(rows), **{k: sum(1 for r in rows if r["kind"] == k) for k, key in KINDS if lim[key] is not None}}

