"""QC checks: which items each stage checks (Quality › QC checks), when a check is due, and pass / fail.

Each stage has its own list of items. Built-in items are the drawing measurements (checked against the
part's specs and the tolerances in Quality › Tolerances), the glue and cut checks and the scrap count; Admin can add its own pass/fail
checks and numbers (with an allowed range). Stored in PlantSettings.config["qcItems"] = {stage: [item, ...]},
where an item is {"key": built-in key[, "label": its name here]}, {"key": "c...", "label", "type": "check" | "number",
"min", "max"} or a value from the filter's 3D library: {"key": "f...", "label", "type": "fv", "var": the variable's
name, "minus", "plus"} (mm), measured against that filter's own value. Any item can have "only": a filter feature
(quality.viewer.FEATURES); it's then asked only on filters that have it (items_for_part).

A check is due right after a changeover, as soon as the machine runs, and then every "QC check interval"
minutes. One saved more than "QC late after" minutes after it was due needs a reason. A check that fails
waits for a supervisor to approve it, or to disapprove it and scrap filters from the count. A disapproved (or
processed-out) check makes a re-check due on its line straight away, to prove the issue was corrected; it is due
even with QC reminders off, and the next check saved on the line is that re-check.
"""
from collections import OrderedDict
from datetime import timedelta

BUILTIN = OrderedDict([
    ("len", {"label": "Length", "type": "measure", "spec": "len"}),
    ("wid", {"label": "Width", "type": "measure", "spec": "wid"}),
    ("ph", {"label": "Pleat height", "type": "measure", "spec": "ph"}),
    ("sbl", {"label": "Side band height L", "type": "measure", "spec": "sb"}),
    ("sbr", {"label": "Side band height R", "type": "measure", "spec": "sb"}),
    ("glue", {"label": "Glue", "type": "check"}),
    ("cut", {"label": "Cut", "type": "check"}),
    ("scrap", {"label": "Scrap count, past 30 min", "type": "count"}),
])
# The drawing measurements Quality › Tolerances sets for every filter: how far under and over the drawing a
# measurement may be. Stored in PlantSettings.config["qcTol"] = {spec: {"minus": in, "plus": in}}. A spec with no
# tolerance set there uses the part's own tolerance (its old Tol ±, plant/specs.py) both ways.
TOL_SPECS = [("len", "Length"), ("wid", "Width"), ("ph", "Pleat height"), ("sb", "Side band height")]
EPS = 1e-9


def features(cfg=None):
    """Measurements added in Quality › Tolerances (frame thickness, gasket width…): each part has a value for it in
    the Filter catalog (read from the asset database's Part specs, role = its key), QC checks can measure it, and it has a
    tolerance like the drawing's own. config["specFeatures"] = [{"key": "x1", "label": "Frame thickness"}]."""
    from plant.models import PlantSettings
    cfg = cfg if cfg is not None else PlantSettings.load().config
    return [f for f in (cfg.get("specFeatures") or []) if isinstance(f, dict) and str(f.get("key", "")).startswith("x") and f.get("label")]


def tol_specs(cfg=None):
    """Every measurement with a tolerance: the drawing's own and the ones added."""
    return TOL_SPECS + [(f["key"], f["label"]) for f in features(cfg)]


def feature_item(f):
    return {"key": f["key"], "label": f["label"], "type": "measure", "spec": f["key"], "builtin": True, "feature": True}


def plant_tols(cfg=None):
    """{spec: {"minus", "plus"}} for the specs Quality › Tolerances sets (the rest follow the part)."""
    from plant.models import PlantSettings
    cfg = cfg if cfg is not None else PlantSettings.load().config
    out = {}
    for k, _ in tol_specs(cfg):
        t = (cfg.get("qcTol") or {}).get(k)
        if isinstance(t, dict):
            try:
                out[k] = {"minus": abs(float(t["minus"])), "plus": abs(float(t["plus"]))}
            except (KeyError, TypeError, ValueError):
                pass
    return out


def tol_for(spec, part, tols=None):
    """(under, over): how far below and above the drawing a measurement of this spec may be. The filter's own
    tolerance from its information sheet (3D viewer library) first; else Quality › Tolerances, for every filter; else
    the part's Tol ±."""
    st = (part.get("sheetTol") or {}).get(spec) if isinstance(part, dict) else None
    if isinstance(st, dict) and st.get("minus") is not None and st.get("plus") is not None:
        return abs(float(st["minus"])), abs(float(st["plus"]))
    t = (plant_tols() if tols is None else tols).get(spec)
    if t:
        return t["minus"], t["plus"]
    own = abs(float(part.get("tol") or 0))
    return own, own


def in_tol(v, target_v, spec, part, tols=None):
    under, over = tol_for(spec, part, tols)
    return target_v - under - EPS <= v <= target_v + over + EPS


# Filter sizes are kept in inches. With Supervisor › Rules › Show filter sizes in mm on, the operator screens show them in
# mm and QC measurements are typed in mm (converted back to inches as they're read).
_MM = {"t": -1e9, "v": False}


def mm_on():
    import time
    if time.monotonic() - _MM["t"] > 2:   # read at most every 2 s (pages show many sizes)
        from plant.models import PlantSettings
        _MM.update(t=time.monotonic(), v=bool(PlantSettings.load().settings.get("dimsMm")))
    return _MM["v"]


def mm_reset():
    _MM["t"] = -1e9


def unit_label():
    return "mm" if mm_on() else "inches"


def shown(v, places=2):
    """A size in inches as it's shown: in mm (one place fewer, at least 1) when that's on. None stays None."""
    if v is None or v == "":
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return v
    if mm_on():
        return f"{v * 25.4:.{max(1, places - 1)}f}"
    return f"{v:.{places}f}"


def typed(n):
    """A measurement as typed on a screen, in inches."""
    return n / 25.4 if n is not None and mm_on() else n


def fmt_tol(spec, part, tols=None):
    """"±0.06", or "+0.03 / −0.06" when under and over differ (in mm when sizes are shown in mm)."""
    under, over = tol_for(spec, part, tols)
    if mm_on():
        under, over = under * 25.4, over * 25.4
        f = lambda x: f"{x:.2f}".rstrip("0").rstrip(".") if x else "0"   # noqa: E731
    else:
        f = lambda x: f"{x:.3f}".rstrip("0").rstrip(".") if x else "0"   # noqa: E731
    return f"±{f(over)}" if abs(under - over) < EPS else f"+{f(over)} / −{f(under)}"


DEFAULTS = {"s1": list(BUILTIN), "eb": ["glue", "scrap"], "ac": ["scrap"], "gb": ["glue", "scrap"]}
TYPES = {"check": "Pass / fail", "number": "Number (with an allowed range)"}


def items_for(stage, cfg=None):
    """The QC items a stage checks, in order, each a full item dict."""
    from plant.models import PlantSettings
    cfg = cfg if cfg is not None else PlantSettings.load().config
    raw = (cfg.get("qcItems") or {}).get(stage)
    if not isinstance(raw, list):
        raw = [{"key": k} for k in DEFAULTS.get(stage, ["scrap"])]
    out = []
    feats = {f["key"]: f for f in features(cfg)}
    for it in raw:
        if not isinstance(it, dict):
            continue
        k = it.get("key")
        name = str(it.get("label") or "").strip()
        if k in BUILTIN:
            out.append({"key": k, **BUILTIN[k], "builtin": True, **({"label": name, "std": BUILTIN[k]["label"]} if name else {})})
        elif k in feats:
            f = feature_item(feats[k])
            out.append({**f, **({"label": name, "std": f["label"]} if name else {})})
        elif k and it.get("type") == "fv" and it.get("var"):
            out.append({"key": k, "label": name or it["var"], "type": "fv", "var": it["var"], "minus": _f(it.get("minus")),
                        "plus": _f(it.get("plus")), "builtin": False})
        elif k and it.get("type") in TYPES:
            out.append({"key": k, "label": it.get("label") or k, "type": it["type"], "min": it.get("min"), "max": it.get("max"), "builtin": False})
        else:
            continue
        if it.get("only"):   # asked only on filters with this feature (quality.viewer.FEATURES)
            out[-1]["only"] = it["only"]
    return out


def feature_of(item):
    """The filter feature a measurement belongs to by itself ("side"), or the 3D library setting it measures
    ("band.end.0.sb"); "" when it's for every filter."""
    if item.get("spec") == "sb":
        return "side"
    if item["type"] == "fv":
        from instructions import formula
        return next((v.get("path") or "" for v in formula.variables() if formula._norm(v["name"]) == formula._norm(item["var"])), "")
    return ""


def items_for_part(stage, part, cfg=None, vals=None):
    """The QC items a stage checks on this filter: the stage's list without the checks for a feature the filter
    doesn't have (switched off in its 3D design). A measurement knows its feature (feature_of); the rest have the one
    picked for them in Quality › QC checks ("only"). A filter with no 3D design, or whose switch isn't known, is asked
    everything. vals: a saved check's values, when changing one: what it recorded is always kept."""
    from quality import viewer
    items = items_for(stage, cfg)
    x = viewer.find(part)
    if not x:
        return items
    state, off = viewer.feature_state(x)

    def there(it):
        f = feature_of(it)
        return state.get(it.get("only")) is not False and state.get(f) is not False and f not in off
    return [it for it in items if there(it) or (vals or {}).get(it["key"]) not in (None, "")]


def _f(v):
    try:
        return abs(float(v))
    except (TypeError, ValueError):
        return 0.0


def fv_value(var, part):
    """A number from the filter's 3D library (mm), or None when it isn't on file."""
    from instructions import formula
    item = (part or {}).get("item") or (part or {}).get("key") or ""
    if not item:
        return None
    if (part or {}).get("stageMm"):   # judged at a machine's stage: the filter's size there (part_spec's stageMm)
        size = {formula._norm(n): k for k, n in formula.SIZE_VARS}.get(formula._norm(var))
        if size:
            return part["stageMm"].get(size)
    v = formula.values_for(item).get(formula._norm(var))
    try:
        return float(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def fv_choices():
    """The 3D library's numbers a QC check can measure: [(name, group)] (not the tolerance limits)."""
    from instructions import formula
    return [(v["name"], v["group"].replace("3D viewer · ", "")) for v in formula.variables()
            if v["type"] == "number" and "Tolerances as numbers" not in v["group"]]


def fmt_fv_tol(item):
    f = lambda x: f"{x:.2f}".rstrip("0").rstrip(".") if x else "0"   # noqa: E731
    lo, hi = item.get("minus") or 0, item.get("plus") or 0
    return (f"±{f(hi)}" if abs(lo - hi) < EPS else f"+{f(hi)} / −{f(lo)}") + " mm"


def check_spec(q, specs=None, catalog=None):
    """The spec a saved check was judged against: the part's, at the machine stage the check recorded ("sizesAt" in
    its values). A check saved before sizes went by stage has none and was judged against the finished filter."""
    from plant.util import part_spec
    return part_spec(q.item, specs, catalog, stage=(q.values or {}).get("sizesAt") or "pk")   # "pk": the finished filter


def target(item, part):
    if item["type"] == "fv":
        return fv_value(item["var"], part)
    return part.get(item["spec"]) if item["type"] == "measure" else None


def item_ok(item, v, part, tols=None, t=None):
    """A measured value against this item's target: True / False, None when there's nothing to judge it by."""
    t = target(item, part) if t is None else t
    if v is None or t is None:
        return None
    if item["type"] == "fv":
        return t - (item.get("minus") or 0) - EPS <= v <= t + (item.get("plus") or 0) + EPS
    return in_tol(v, t, item_spec(item), part, tols)


def item_spec(item):
    return item.get("spec") or BUILTIN.get(item.get("key"), {}).get("spec")


def parse(items, raw):
    """{key: value} from a submitted form; raises ValueError with what to fix."""
    vals = {}
    for it in items:
        k, v = it["key"], raw.get(it["key"])
        if it["type"] == "check":
            if v not in ("Pass", "Fail"):
                raise ValueError(f"Pick Pass or Fail for {it['label']}.")
            vals[k] = v
            continue
        s = str(v if v is not None else "").strip()
        try:
            n = float(s)
        except ValueError:
            n = None
        if it["type"] == "count":
            if s == "":
                n = 0
            if n is None or n < 0 or n > 1_000_000 or n != int(n):
                raise ValueError(f"Enter {it['label'].lower()} as a whole number (0 if none).")
            vals[k] = int(n)
        else:
            if n is None or not (-1e6 < n < 1e6):
                raise ValueError(f"Enter {it['label']}" + (f" in {unit_label()}." if it["type"] == "measure" else " in mm." if it["type"] == "fv" else "."))
            vals[k] = typed(n) if it["type"] == "measure" else n
    return vals


def judge(items, vals, part, tols=None):
    """(passed, [keys out of spec]). Measurements: the drawing ± Quality › Tolerances (else the part's own)."""
    tols = plant_tols() if tols is None else tols
    fails = []
    for it in items:
        k, v = it["key"], vals.get(it["key"])
        if it["type"] == "check" and v == "Fail":
            fails.append(k)
        elif it["type"] in ("measure", "fv") and v is not None:
            if item_ok(it, v, part, tols) is False:
                fails.append(k)
        elif it["type"] == "number" and v is not None:
            if (it.get("min") not in (None, "") and v < float(it["min"])) or (it.get("max") not in (None, "") and v > float(it["max"])):
                fails.append(k)
    return not fails, fails


def recheck_for(line):
    """The disapproved checks on this line still waiting for their re-check, oldest first."""
    from .models import QCCheck
    if not line:
        return []
    return list(QCCheck.objects.filter(line=line, review="disapproved", recheck_due__isnull=False, recheck__isnull=True)
                .order_by("recheck_due"))


def due_at(sh, settings, now, recheck=None):
    """When this shift's next QC check is (or was) due; None when none is due (QC reminders off, or waiting for the
    machine to run after a changeover). A re-check after a disapproved check is due from the disapproval.
    `recheck`: recheck_for(sh.line), if the caller already has it."""
    if not sh or not sh.active or (sh.person_id is None and not sh.user_name):
        return None   # (no QC reminders while nobody is logged in: the run is only being recorded)
    rc = recheck_for(sh.line) if recheck is None else recheck
    if rc:
        return rc[0].recheck_due
    if not settings.get("autoQC"):
        return None
    if sh.qc_after_co:
        return sh.qc_due_at   # set by the minute tick when the machine first runs after the changeover
    every = timedelta(minutes=float(settings.get("qcEvery") or 30))
    return (sh.qc_last or sh.start) + every


def late_by(sh, settings, rules, now, recheck=None):
    """Minutes a due check is past its "QC late after" allowance (0 if it isn't late)."""
    d = due_at(sh, settings, now, recheck)
    if d is None:
        return 0
    over = (now - d).total_seconds() / 60 - float(rules.get("qcLate", 10) or 0)
    return max(0, int(over + 0.999)) if over > 0 else 0
