"""Quality: the quality report (what went wrong on the floor: QC checks out of spec, machine vision fails, quality
holds) and Quality › Tolerances (how far under and over the drawing each measurement may be, for every filter).
People with "Open Quality" (Admin › Permissions) only; changing its settings needs "Quality settings"."""
import csv
from collections import Counter
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from django.db.models import Count, Q, Sum
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from hmi import qc
from hmi.models import AutoQC, Downtime, MoRun, QCCheck
from hmi.views import current_person, touch
from plant import perms
from plant.models import Machine, PlantSettings, part_key
from plant.util import local, part_spec

PERM = "section.quality"
TOL_PERM = "quality.tolerances"
TABS = [("report", "Quality report"), ("spc", "SPC"), ("trace", "Traceability"), ("checks", "QC check setup"), ("parts", "Filter catalog"), ("tol", "Tolerances"),
        ("viewer", "3D viewer"), ("wi", "Work instructions")]
TAB_GROUPS = [("Performance", ["report", "spc", "trace"]), ("Inspection setup", ["checks", "tol"]), ("Product & specs", ["parts", "viewer"]),
              ("Documentation", ["wi", "setup-checks"])]


def quality_tabs(current, tabq=None):
    """Quality's grouped tab bar (Work instructions has its own pages)."""
    from suite.nav import tab_groups
    return tab_groups(TAB_GROUPS, TABS + [("setup-checks", "Setup checks")], current,
                      lambda k: "/instructions/" if k == "wi" else "/quality/setup-checks/" if k == "setup-checks" else ("?" + tabq[k] if tabq and k in tabq else f"/quality/{k}/"))
ACTIONS = {"qcTolSet": "tol", "qcItemAdd": "checks", "qcItemDel": "checks", "qcItemMove": "checks", "qcItemName": "checks", "qualityIssuesSet": "checks", "scrapReasonsSet": "checks", "listReplace": "checks", "flagLimitsSet": "report", "qualityIssueReview": "report",
           "partsSave": "parts", "partSet": "parts", "partsImport": "parts", "partAdd": "parts", "partDel": "parts", "assetUnitsSet": "parts", "partsRefresh": "parts",
           "specFeatureAdd": "tol", "specFeatureDel": "tol", "rollTagSet": "trace", "rollTagReset": "trace"}
PART_FIELDS = [("pleats", "Pleats/unit", "1"), ("speed", "Own speed, all lines", "1"), ("len", "Length", ".001"), ("wid", "Width", ".001"), ("ph", "Pleat ht", ".001"),
               ("sb", "Side band", ".001"), ("tol", "Tol ±", ".001")]
def speed_lines():
    """{machine name: its speed unit, short}: a filter's own speed can be set for each line (Filter catalog)."""
    from plant import units
    return {m.name: units.short(m) for m in Machine.objects.filter(Machine.kiosk_q(), active=True).order_by("sort", "id")}


KINDS = [("", "All problems"), ("qc", "QC checks out of spec"), ("vision", "Machine vision fails"), ("hold", "Quality holds"),
         ("issue", "Submitted quality issues")]
MAX_ROWS = 500
VISION = [("len", "Length", "len"), ("wid", "Width", "wid"), ("ph", "Pleat height", "ph"), ("sbl", "Side band L", "sb"), ("sbr", "Side band R", "sb")]


def _gate(request):
    me, note = current_person(request)
    if perms.can(me, PERM):
        touch(request)
        return me, None
    msg = note or (f"{me.name} doesn't have permission to open Quality (Admin › Permissions › Open Quality)." if me else None)
    return None, render(request, "supervisor/login.html", {"mode": "quality", "note": msg, "title": "Quality", "perm": PERM,
                                                           "blurb": "Quality problems from the floor, and the tolerances every filter is checked against."})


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
    a = max(a, b - timedelta(days=366))
    first = timezone.make_aware(datetime(a.year, a.month, a.day))
    A = since(first)   # (records from before Supervisor › Rules › Old records are left out)
    return {"tab": q.get("tab") if q.get("tab") in dict(TABS) else "report", "line": str(q.get("line") or "")[:60], "q": str(q.get("q") or "").strip()[:80],
            "kind": q.get("kind") if q.get("kind") in dict(KINDS) else "", "part": str(q.get("part") or "").strip()[:40],
            "m": str(q.get("m") or "len")[:12],
            "from": a, "to": b, "A": A, "hidden": day() if A > first else None,
            "B": timezone.make_aware(datetime(b.year, b.month, b.day)) + timedelta(days=1)}


def _query(f, **change):
    keep = {"tab": f["tab"], "line": f["line"], "kind": f["kind"], "part": f["part"], "m": f.get("m", ""), "q": f.get("q", ""), "from": f["from"].isoformat(),
            "to": f["to"].isoformat()}
    keep.update(change)
    return urlencode({k: v for k, v in keep.items() if v not in ("", None)})


def _labels():
    lab = {k: v["label"] for k, v in qc.BUILTIN.items()}
    lab.update({x["key"]: x["label"] for x in qc.features()})
    for items in (PlantSettings.load().config.get("qcItems") or {}).values():
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("key") and it.get("label"):
                lab.setdefault(it["key"], it["label"])
    return lab


def _fmt(v):
    return f"{v:.3f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def report(f):
    """The quality problems in the filters, newest first, and what they add up to."""
    labels, tols, specs = _labels(), qc.plant_tols(), {}

    def spec(item):
        k = part_key(item)
        if k not in specs:
            specs[k] = part_spec(k)
        return specs[k]

    rows, by_what, by_part, by_issue = [], Counter(), Counter(), Counter()
    checks = QCCheck.objects.filter(t__gte=f["A"], t__lt=f["B"]).select_related("recheck")
    vision = AutoQC.objects.filter(t__gte=f["A"], t__lt=f["B"])
    holds = Downtime.objects.filter(start_time__gte=f["A"], start_time__lt=f["B"], reason__icontains="quality")
    if f["line"]:
        checks, vision, holds = checks.filter(line=f["line"]), vision.filter(line=f["line"]), holds.filter(line=f["line"])
    if f["part"]:
        checks = checks.filter(Q(item__icontains=f["part"]) | Q(mo__icontains=f["part"]))
        vision = vision.filter(Q(item__icontains=f["part"]) | Q(mo__icontains=f["part"]))
        holds = holds.filter(mo__icontains=f["part"])
    agg = checks.aggregate(n=Count("id"), fail=Count("id", filter=Q(passed=False)), pend=Count("id", filter=Q(review="pending")),
                           scrap=Sum("scrap", filter=Q(passed=False)), taken=Sum("scrapped"))
    vagg = vision.aggregate(n=Count("id"), fail=Count("id", filter=Q(passed=False)))
    hold_min = holds.aggregate(m=Sum("minutes"))["m"] or 0
    if f["kind"] in ("", "qc"):
        feats = {x["key"]: qc.feature_item(x) for x in qc.features()}
        for q in checks.filter(passed=False).select_related("shift").order_by("-t")[:MAX_ROWS]:
            sp = qc.check_spec(q)   # as it was judged: at the stage kept with the check
            vals = q.values or {k: getattr(q, k) for k in ("len", "wid", "ph", "sbl", "sbr", "glue", "cut") if getattr(q, k) not in (None, "")}
            detail = []
            for k in q.fails or []:
                v, it = vals.get(k), qc.BUILTIN.get(k) or feats.get(k)
                note = ""
                if it and it["type"] == "measure" and isinstance(v, (int, float)) and sp.get(it["spec"]) is not None:
                    t = sp[it["spec"]]
                    note = f"drawing {_fmt(float(t))} {qc.fmt_tol(it['spec'], sp, tols)} · {'over' if v > t else 'under'} by {_fmt(round(abs(v - t), 4))}"
                detail.append({"k": labels.get(k, k), "v": _fmt(v) if v is not None else "", "note": note})
                by_what[labels.get(k, k)] += 1
            by_part[part_key(q.item)] += 1
            if q.issue:
                by_issue[q.issue] += q.scrapped or 0
            rows.append({"t": q.t, "line": q.line, "kind": "QC check", "mo": q.mo, "item": q.item, "who": q.by, "detail": detail,
                         "scrap": q.scrap, "status": q.review or "", "reviewedBy": q.reviewed_by, "scrapped": q.scrapped,
                         "issue": q.issue, "issueNote": q.issue_note, "recheck": q.recheck_status(), "late": q.late_reason, "shift": q.shift_id,
                         "edit": f"/supervisor/build/{q.shift_id}/#rec-qc-{q.pk}" if q.shift_id else f"/supervisor/edit/qc/{q.pk}/", "editBack": not q.shift_id, "processOut": f"/supervisor/processout/{q.pk}/"})
    if f["kind"] in ("", "vision"):
        for a in vision.filter(passed=False).order_by("-t")[:MAX_ROWS]:
            sp = spec(a.item) if a.item else {}
            detail = []
            for k, label, s_ in VISION:
                v = getattr(a, k)
                if v is None:
                    continue
                t = sp.get(s_)
                bad = t is not None and not qc.in_tol(v, t, s_, sp, tols)
                if bad:
                    by_what[label] += 1
                detail.append({"k": label, "v": _fmt(v), "note": f"drawing {_fmt(float(t))}" if bad else "", "ok": not bad})
            by_part[part_key(a.item)] += 1
            rows.append({"t": a.t, "line": a.line, "kind": "Machine vision", "mo": a.mo, "item": a.item, "who": a.source_name, "detail": detail,
                         "status": "", "shift": a.shift_id})
    if f["kind"] in ("", "hold"):
        for d in holds.select_related("shift").order_by("-start_time")[:MAX_ROWS]:
            rows.append({"t": d.start_time, "line": d.line, "kind": "Quality hold", "mo": d.mo, "item": "",
                         "who": (d.shift.user_name if d.shift else "") or d.by or "", "detail": [{"k": d.reason, "v": f"{d.minutes} min", "note": d.notes}],
                         "status": "", "shift": d.shift_id, "edit": f"/supervisor/build/{d.shift_id}/#rec-downtime-{d.pk}" if d.shift_id else f"/supervisor/edit/downtime/{d.pk}/", "editBack": not d.shift_id})
            by_what[d.reason] += 1
    if f["kind"] in ("", "issue"):   # Submit quality issue on the run screen: with pictures and the feature picked on the model
        from hmi.models import QualityIssue
        qi = QualityIssue.objects.filter(t__gte=f["A"], t__lt=f["B"]).prefetch_related("photos")
        if f["line"]:
            qi = qi.filter(line=f["line"])
        if f["part"]:
            qi = qi.filter(Q(part__icontains=f["part"]) | Q(mo__icontains=f["part"]))
        for x in qi[:MAX_ROWS]:
            rows.append({"t": x.t, "line": x.line, "kind": "Quality issue", "mo": x.mo, "item": x.part, "who": x.by,
                         "detail": [{"k": x.issue, "v": x.feature, "note": x.notes}], "shift": x.shift_id,
                         "status": "approved" if x.reviewed_at else "pending", "reviewedBy": x.reviewed_by,
                         "photos": [ph.pk for ph in x.photos.all()], "qi": x.pk, "qiOpen": not x.reviewed_at})
            by_what[x.issue] += 1
    rows.sort(key=lambda r: r["t"], reverse=True)
    n = agg["n"] or 0
    kpis = [("QC checks", n), ("Out of spec", agg["fail"] or 0), ("Fail rate", f"{round(100 * (agg['fail'] or 0) / n, 1)}%" if n else "—"),
            ("Waiting for review", agg["pend"] or 0), ("Scrap on failed checks", agg["scrap"] or 0),
            ("Machine vision fails", f"{vagg['fail'] or 0} of {vagg['n'] or 0}"), ("Quality hold", f"{hold_min} min")]
    po = checks.filter(passed=False).exclude(issue="").aggregate(n=Sum("scrapped"))["n"] or 0
    kpis.insert(5, ("Processed out", po))
    # scrap by reason (Quality › QC checks › Scrap reasons): every QC check's breakdown, and the scrap with none
    from hmi import scrapby
    runs = MoRun.objects.filter(end_time__gte=f["A"], end_time__lt=f["B"]).exclude(scrap_by={})   # runs with their own breakdown
    if f["line"]:
        runs = runs.filter(line=f["line"])
    if f["part"]:
        runs = runs.filter(Q(item__icontains=f["part"]) | Q(mo__icontains=f["part"]))
    by_scrap = scrapby.total(checks, list(runs))
    return {"rows": rows[:MAX_ROWS], "more": len(rows) > MAX_ROWS, "kpis": kpis, "byWhat": by_what.most_common(8), "byPart": by_part.most_common(8),
            "byIssue": by_issue.most_common(8), "byScrap": by_scrap.most_common(12), "scrapTotal": sum(by_scrap.values())}


def csv_rows(rows):
    yield ["Time", "Line", "Kind", "MO", "Item", "By", "Problem", "Scrap", "Review", "Processed out", "Quality issue"]
    for r in rows:
        yield [local(r["t"]).strftime("%Y-%m-%d %H:%M"), r["line"], r["kind"], r["mo"], r["item"], r["who"],
               "; ".join(f"{d['k']} {d['v']}" + (f" ({d['note']})" if d.get("note") else "") for d in r["detail"] if not d.get("ok")),
               r.get("scrap", ""), r.get("status", ""), r.get("scrapped") if r.get("issue") else "",
               (r.get("issue") or "") + (f": {r['issueNote']}" if r.get("issueNote") else "")]


def tol_rows(cfg=None):
    t = qc.plant_tols(cfg)
    return [{"k": k, "label": label, "minus": t[k]["minus"] if k in t else "", "plus": t[k]["plus"] if k in t else "", "set": k in t,
             "added": k.startswith("x")}
            for k, label in qc.tol_specs(cfg)]


def _yes(v):
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on") if v is not None else False


def features(x):
    """What a filter has beyond its pleat pack, from the 3D library: foam, glue beads, pull tab, scored or folded
    bands, end bands, inkjet (its saved settings with its asset database row laid over them)."""
    from .viewer import feature_state
    data, st = x.data or {}, feature_state(x)[0]
    f = {**(x.flat or {}), **{k: v for k, v in ((data.get("db") or {}).get("row") or {}).items()}}
    ui = (data.get("config") or {}).get("ui") or {}
    out = []
    foams = data.get("foams") or [k for k in ("foam_1_placed_on", "foam_2_placed_on", "foam_3_placed_on", "foam_4_placed_on") if f.get(k)]
    if foams:
        out.append("Foam" + (f" ×{len(foams)}" if len(foams) > 1 else ""))
    if _yes(f.get("glue_beads")) or ui.get("c_glue") is True:
        n = f.get("glue_bead_count")
        out.append("Glue beads" + (f" ×{int(float(n))}" if n not in (None, "") and str(n).replace(".", "", 1).isdigit() else ""))
    if _yes(f.get("pull_tab")) or ui.get("c_tab") is True:
        out.append("Pull tab")
    if st["score"]:
        out.append("Scoring")
    if st["fold"]:
        out.append("Fold-over")
    if _yes(f.get("end_bands")) or ui.get("end_c_on") is True:
        out.append("End bands")
    if _yes(f.get("inkjet")) or ui.get("c_ink") is True:
        out.append("Inkjet")
    if data.get("inkjets"):
        out.append(f"Customer inkjet ×{len(data['inkjets'])}")
    return out


INFO_LABELS = None


def _info_labels():
    """The information sheet's fields in order: [(key, label)]."""
    global INFO_LABELS
    if INFO_LABELS is None:
        from hmi.snapshot import fv_columns
        INFO_LABELS = [(c["key"][5:], c["h"]) for c in fv_columns() if str(c.get("key", "")).startswith("info.")]
    return INFO_LABELS


def catalog_status(x, needs=(), empty=False):
    """A filter's review status in the catalog: incomplete (no sizes), needs review (values the viewer still has
    flagged as needing review, or someone flagged it to change), else complete."""
    return "incomplete" if empty else "review" if needs or x.flag else "complete"


def catalog(q=""):
    """Quality › Filter catalog: every filter in the 3D viewer's part library, with its size worked out as the viewer
    does (mm), its features, its information sheet, its review status, flag and design revision. The page sorts,
    searches and filters them in the browser (static/quality/catalog.js)."""
    from hmi.snapshot import fv_columns
    from plant.models import FilterModel3D
    from quality import viewer
    labels = {c["key"]: c["h"] for c in fv_columns() if c.get("key")}

    def speeds(x):   # its Speed goal and planning rates, kept on the filter (plant/specs.py)
        sp = x.spec or {}
        return {"all": sp.get("speed"), "by": dict(sp.get("speedBy") or {}), "plan": dict(sp.get("plan") or {})}
    rows = []
    for x in FilterModel3D.designs.order_by("part"):
        data = x.data or {}
        info = data.get("info") or {}
        d, off = viewer.dims(x), viewer.feature_state(x)[1]
        needs = [labels.get(k, k) for k in (data.get("needs") or [])]
        empty = all(d[k] is None for k in ("pleats", "ph", "olen", "wid"))
        rows.append({
            "id": x.pid, "part": x.part, "oe": info.get("cust") or "", "base": info.get("base") or "", "media": info.get("mtype") or "",
            "pleats": d["pleats"], "ph": d["ph"], "len": d["olen"], "wid": d["wid"], "hgt": d["hgt"],
            "sb": d["sb"] if d["side_on"] else None, "sides": bool(d["side_on"]),
            "tols": [[lbl, info.get(k)] for k, lbl in (("tol_len", "Length"), ("tol_wid", "Width"), ("tol_fh", "Height"), ("tol_ph", "Pleat height"),
                                                        ("tol_pc", "Pleats")) if str(info.get(k) or "").strip()],
            "glue": info.get("glue") or "", "screw": info.get("screw") or "", "helix": info.get("helix") or "",
            "info": [[lbl, info.get(k)] for k, lbl in [*_info_labels(), ("drev", "Drawing rev"), ("drawing", "Drawing link")]
                     if str(info.get(k) or "").strip() and not k.startswith("tol_") and f"info.{k}" not in off]
                    + [[str(r.get("label") or ""), r.get("value")] for r in (data.get("extra") or []) if isinstance(r, dict) and str(r.get("value") or "").strip()],
            "features": features(x), "needs": needs, "speeds": speeds(x),
            "status": catalog_status(x, needs, empty),
            "rev": x.rev, "flag": x.flag, "flagNote": x.flag_note, "flagBy": x.flag_by,
            "flagAt": int(x.flag_at.timestamp() * 1000) if x.flag_at else None,
            "updated": int(x.updated.timestamp() * 1000) if x.updated else None, "by": x.by})
    return {"cat": rows, "catTotal": len(rows), "catHints": catalog_hints(rows),
            "catLines": [[n, u] for n, u in speed_lines().items()]}   # each line's speed box, with its unit


# What can be typed in the catalog's search box, suggested as you type (static/quality/catalog.js): sizes as
# key:value / key>value / key:a-b (the key names catalog.js understands), with the range in the library; then words.
SEARCH_KEYS = [("pleats", "pleats", "Pleats", ""), ("ph", "ph", "Pleat height", "mm"), ("length", "len", "Length", "mm"),
               ("width", "wid", "Width", "mm"), ("height", "hgt", "Filter height", "mm"), ("sb", "sb", "Side band", "mm"),
               ("rev", "rev", "Design revision", "")]


def catalog_hints(rows):
    def rng(field):
        v = [r[field] for r in rows if isinstance(r.get(field), (int, float))]
        return (round(min(v), 1), round(max(v), 1)) if v else (None, None)
    keys = []
    for key, field, label, unit in SEARCH_KEYS:
        lo, hi = rng(field)
        keys.append({"k": key, "label": label, "unit": unit, "min": lo, "max": hi})
    words, seen = [], set()

    def add(text, kind):
        text = str(text or "").strip()
        if text and (kind, text.lower()) not in seen:
            seen.add((kind, text.lower()))
            words.append({"t": text, "kind": kind})
    add("flagged", "Has a flag")
    add("needs review", "Status")
    for kind, get in (("Media", lambda r: [r["media"]]), ("Feature", lambda r: [f.split(" ×")[0] for f in r["features"]]),
                      ("Glue", lambda r: [r["glue"]]), ("Screw", lambda r: [r["screw"]]), ("Helix", lambda r: [r["helix"]]),
                      ("Part", lambda r: [r["part"]]), ("Customer part", lambda r: [r["oe"], r["base"]])):
        for v in sorted({str(x).strip() for r in rows for x in get(r) if str(x or "").strip()}, key=str.lower):
            add(v, kind)
    return {"keys": keys, "words": words}


def unwired_features(cfg=None):
    """Measurements added in Tolerances that the asset database connection doesn't read yet (Part specs in the
    Connector builder has no column for them)."""
    import re
    from hmi.models import SavedQuery
    sql = getattr(SavedQuery.objects.filter(name="part_spec").first(), "sql", "") or ""
    return [x for x in qc.features(cfg) if not re.search(rf"\bAS\s+[`\"\[]?{x['key']}\b", sql, re.I)]


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def page(request):
    from hmi import engine
    me, denied = _gate(request)
    if denied:
        return denied
    if request.GET.get("tab") == "wi":   # Work instructions are their own pages
        return HttpResponseRedirect("/instructions/")
    f = filters(request.GET if request.method == "GET" else request.POST)
    can_tol = perms.can(me, TOL_PERM)
    err = ""
    if request.method == "POST":
        a = request.POST.get("action") or "qcTolSet"
        a = a if a in ACTIONS else "qcTolSet"
        p = {k: request.POST.get(k) for k in request.POST if k not in ("csrfmiddlewaretoken", "action")}
        if a == "partsSave":   # the whole table: one list per column, in row order
            cols = {f: request.POST.getlist(f) for f in ["k", *(x[0] for x in PART_FIELDS if x[0] != "speed"), *(x["key"] for x in qc.features()),
                                                         "rev", "media"]}   # speeds: Filter catalog only (one editor, every number alike)
            p = {"rows": [{f: (v[i] if i < len(v) else "") for f, v in cols.items()} for i in range(len(cols["k"]))]}
        r = engine.execute(a, p, engine.Ctx(user=me))
        if r.get("ok"):
            return HttpResponseRedirect("/quality/?" + urlencode({"tab": ACTIONS[a], "msg": r.get("msg") or "Saved."}))
        err = r.get("error") or "That didn't save."
        f["tab"] = ACTIONS[a]
    ctx = {"mode": "quality", "me": me, "f": f, "tabs": TABS, "kinds": KINDS, "canTol": can_tol, "err": err,
           "msg": request.GET.get("msg", "")[:200], "here": _query(f), "tabq": {k: _query(f, tab=k) for k, _ in TABS},
           "tabgroups": quality_tabs(f["tab"], {k: _query(f, tab=k) for k, _ in TABS}),
           "canEdit": perms.can(me, "history.edit"), "canSup": perms.can(me, "section.supervisor"), "canOut": perms.can(me, "qc.approve")}
    from supervisor import review
    ctx.update(flagLimits=review.limits(), flagDefs=review.LIMITS)
    if f["tab"] == "viewer":
        from plant.models import FilterModel3D

        from .viewer import db_ready
        ctx.update(fvDb=db_ready(), fvCount=FilterModel3D.designs.count(), fvPart=str(request.GET.get("part") or "")[:60],
                   fvNew=request.GET.get("new") == "1")
    if f["tab"] == "checks":
        from plant.models import STAGES

        from .viewer import FEATURES, feature_label
        cfg = PlantSettings.load().config
        ctx["stages"] = [{"k": k, "label": lbl, "items": qc.items_for(k, cfg),
                          "free": [(b, d["label"]) for b, d in list(qc.BUILTIN.items()) + [(x["key"], x) for x in qc.features(cfg)]
                                   if b not in {i["key"] for i in qc.items_for(k, cfg)}]}
                         for k, lbl in STAGES]
        for g in ctx["stages"]:   # a measurement of a feature is asked only on filters that have it, by itself
            for it in g["items"]:
                it["auto"] = feature_label(qc.feature_of(it))
                it["pick"] = not it["auto"] and it["key"] not in ("len", "wid", "ph", "scrap")   # (every filter has these)
        ctx["qcFeatures"] = FEATURES
        ctx["types"], ctx["qcLate"] = qc.TYPES, (cfg.get("rules") or {}).get("qcLate", 10)
        groups = {}
        for name, g in qc.fv_choices():
            groups.setdefault(g, []).append(name)
        ctx["fvGroups"] = list(groups.items())
        ctx["issues"] = "\n".join(x for x in cfg.get("qualityIssues") or [] if x != "Other")
        ctx["scrapReasons"] = "\n".join(x for x in cfg.get("scrapReasons") or [] if x != "Other")
        ctx["safety"] = "\n".join(cfg.get("safety") or [])   # the QC and safety checklist (Start shift)
        ctx["canLists"] = perms.can(me, "lists.edit")
        return render(request, "quality/page.html", ctx)
    if f["tab"] == "parts":
        from hmi import integrations
        from hmi.models import SavedQuery
        from plant import specs as on_file
        cfg = PlantSettings.load().config
        q = request.GET.get("q", "").strip().upper()[:40]
        every = on_file.all()
        # parts on file with no 3D design yet: their typed values are what QC checks until the design is added
        parts = sorted((s for k, s in every.items() if s.no_design and (not q or q in k)), key=lambda s: s.key)
        # filters with a design that still carry an old single Tol ± (the last fallback in QC; cleared here)
        old_tol = sorted({s.x.pk: s for s in every.values() if not s.no_design and s.tol}.values(), key=lambda s: s.key)
        lib = on_file.from_library()
        fields = [x for x in PART_FIELDS if x[0] != "speed"] + [(x["key"], x["label"], ".001") for x in qc.features(cfg)]   # measurements added in Tolerances
        ctx.update(parts=[{"p": x, "vals": [(f, lbl, st, getattr(x, f) if not f.startswith("x") else x.extra.get(f)) for f, lbl, st in fields]}
                          for x in parts[:500]], nParts=len(parts), q=q,
                   oldTol=[{"s": s, "have": [lbl for k, lbl in (("len", "Length"), ("wid", "Width"), ("ph", "Pleat height")) if k in s.sheet_tol]}
                           for s in old_tol[:500]],
                   fields=fields, units=cfg.get("assetUnits") or {}, unitSpecs=[(k, lbl) for k, lbl in qc.tol_specs(cfg)] + [("tol", "Tolerance")],
                   unwired=[] if lib else unwired_features(cfg), assetsReady=integrations.assets_ready(), fromLib=lib,
                   canImport=integrations.query_ready("part_drawing") if lib else integrations.query_ready("part_spec", "part_drawing"),
                   uomWired="AS uom" in (getattr(SavedQuery.objects.filter(name="part_spec").first(), "sql", "") or ""),
                   pasted=request.POST.get("parts", "") if err else "")
        ctx.update(catalog(q), canModel=perms.can(me, "quality.tolerances"), catOpen=str(request.GET.get("open") or "")[:120], qcOpen=True)
        return render(request, "quality/page.html", ctx)
    if f["tab"] == "trace":
        return trace_tab(request, f, ctx, err)
    if f["tab"] == "spc":
        return spc_tab(request, f, ctx)
    if f["tab"] == "tol":
        from hmi import integrations
        ctx["tols"] = tol_rows()
        ctx.update(unwired=unwired_features(), assetsReady=integrations.assets_ready())
        if err:   # what was typed, so it can be fixed
            for t in ctx["tols"]:
                t["minus"], t["plus"] = request.POST.get(f"{t['k']}_minus", ""), request.POST.get(f"{t['k']}_plus", "")
        return render(request, "quality/page.html", ctx)
    R = report(f)
    if request.GET.get("csv") == "1":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="quality-{f["from"]}-to-{f["to"]}.csv"'
        w = csv.writer(resp)
        for row in csv_rows(R["rows"]):
            w.writerow(row)
        return resp
    ctx.update(R=R, csv=_query(f, csv="1"), lines=sorted({m.name for m in Machine.objects.all()} | ({f["line"]} if f["line"] else set())))
    return render(request, "quality/page.html", ctx)


def spc_tab(request, f, ctx):
    """SPC: one measurement of one part on one line over time (individuals chart), and Cp / Cpk for every machine
    and part in the dates (quality/spc.py)."""
    from django.utils.safestring import mark_safe

    from plant.models import part_key

    from . import spc
    ms = spc.measures()
    if f["m"] not in {k for k, _, _ in ms}:
        f["m"] = "len"
    cap = spc.capability(f["A"], f["B"], f["m"], f["line"])
    if not f["part"] and cap:
        best = max(cap, key=lambda r: r["n"])   # the busiest line and part, to start from
        f["line"], f["part"] = f["line"] or best["line"], best["part"]
    one = None
    if f["line"] and f["part"]:
        pts = spc.series(f["line"], part_key(f["part"]), f["m"], f["A"], f["B"])
        lim = spc.limits(f["part"], f["m"], f["line"])
        st = spc.stats([v for _, v, _ in pts], lim)
        warn = []
        for i in range(max(0, len(pts) - 100), len(pts)):   # which of the last 100 set off a rule (at the time they came in)
            w = spc.warnings([v for _, v, _ in pts[:i + 1]], lim)
            if w:
                warn.append({"t": pts[i][0], "v": pts[i][1], "rules": [x[1] for x in w]})
        one = {"pts": pts, "lim": lim, "st": st, "svg": mark_safe(spc.chart_svg(pts, lim, st)), "warn": warn[-15:][::-1]}
    ctx.update(measures=ms, cap=cap, one=one, mlabel=dict((k, lb) for k, lb, _ in ms).get(f["m"]),
               lines=sorted({m.name for m in Machine.objects.filter(Machine.kiosk_q())} | ({f["line"]} if f["line"] else set())))
    return render(request, "quality/page.html", ctx)


def trace_tab(request, f, ctx, err):
    """Traceability: which rolls and lots went into which MOs (hmi/trace.py), and how roll tags are read from a picture."""
    from hmi import rolltag, trace
    from hmi.models import RollTagPhoto
    from plant.util import now
    t = now()
    q = f["q"]
    if request.GET.get("view") == "recall" and q:
        RC = trace.recall(q, t)
        if request.GET.get("csv") == "1" and RC and not RC.get("none"):
            resp = HttpResponse(content_type="text/csv; charset=utf-8")
            resp["Content-Disposition"] = f'attachment; filename="recall-{q}.csv"'
            w = csv.writer(resp)
            for row in trace.recall_csv(RC):
                w.writerow(row)
            return resp
        ctx.update(RC=RC, view="recall", recallCsv=_query(f, csv="1") + "&view=recall",
                   lines=sorted({m.name for m in Machine.objects.filter(Machine.kiosk_q())}))
        return render(request, "quality/page.html", ctx)
    if request.GET.get("view") == "rec":
        ctx.update(view="rec", REC=trace.reconcile(t, f["A"], f["B"], f["line"]),
                   lines=sorted({m.name for m in Machine.objects.filter(Machine.kiosk_q())} | ({f["line"]} if f["line"] else set())))
        return render(request, "quality/page.html", ctx)
    R = trace.search(q, t, None if q else f["A"], None if q else f["B"], f["line"])
    if request.GET.get("csv") == "1":
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = f'attachment; filename="traceability{"-" + q if q else ""}.csv"'
        w = csv.writer(resp)
        for row in trace.csv_rows(R):
            w.writerow(row)
        return resp
    pics = {}
    for x in RollTagPhoto.objects.filter(roll__in=[r["tag"] for r in R["rolls"]]).values("id", "roll_id"):
        pics.setdefault(x["roll_id"], x["id"])
    for r in R["rolls"]:
        r["photo"] = pics.get(r["tag"].pk)
    cfg = rolltag.settings()
    if err:   # what was typed, so it can be fixed
        cfg = {"labels": {k: [x.strip() for x in request.POST.get(f"{k}_labels", "").split(",") if x.strip()] for k, _ in rolltag.FIELDS},
               "patterns": {k: request.POST.get(f"{k}_pattern", "") for k, _ in rolltag.FIELDS}, "barcode": request.POST.get("barcode", "")}
    ctx.update(T=R, t=t, csv=_query(f, csv="1"), rt=[{"k": k, "label": lbl, "labels": ", ".join(cfg["labels"].get(k, [])),
                                                     "pattern": cfg["patterns"].get(k, "")} for k, lbl in rolltag.FIELDS],
               rtBarcode=cfg.get("barcode", ""), rtFields=rolltag.FIELDS,
               lines=sorted({m.name for m in Machine.objects.filter(Machine.kiosk_q())} | ({f["line"]} if f["line"] else set())))
    return render(request, "quality/page.html", ctx)
