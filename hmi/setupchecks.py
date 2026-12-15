"""Setup checks (Quality › Setup checks): the machine's setup checked against the filter it's making, automatically.

Each check compares one value the machine already sends (its recipe, pleats per filter, speed, a belt line's set
speed, filter size or gap, the inkjet's job or print orientation) with one value of the filter's design: the 3D
filter library (pleats, pleat height, pack and overall length, width, height, side band, all in mm; the inkjet job
and orientation), Part data (pleats, own speed) or the recipe on file. Text matches ignoring case; a number matches
within the check's ± tolerance (blank: exactly), optionally converting the design's mm to inches.

The filter is the MO being set up while a changeover is under way (once its MO is picked), otherwise the running MO.
A check with nothing to compare (the machine doesn't send it, or the design doesn't have it) says nothing.

When a check doesn't match, the operator is told on the kiosk:
  - "warn": shown while it doesn't match;
  - "verify": shown until the operator checks it and taps Verified (that mismatch, on that MO; a different value
    asks again), and who verified it is kept;
and with "log" each mismatch is kept as a period in the machine errors table (source "setup"), for the Error log and
Reports. Worked out once a minute by the ticker; the kiosk shows what the ticker found (thin client)."""
import re

from django.core.cache import cache

from .models import MachineError

MACHINE = [("recipe", "Recipe loaded", "text"), ("pleats", "Pleats per filter", "num"), ("ppm", "Speed", "num"),
           ("setSpeed", "Belt: set speed (mm/s)", "num"), ("filterMm", "Belt: filter size (mm)", "num"),
           ("gap", "Belt: gap between filters (mm)", "num"), ("ink.job", "Inkjet: print job", "text"),
           ("ink.orient", "Inkjet: print orientation", "orient"), ("ink.message", "Inkjet: printed message", "text")]
DESIGN = [("recipe", "Recipe on file for the filter (else its part number)", "text"), ("part", "The MO's part number", "text"),
          ("pleats", "Pleats (3D library, else Part data)", "num"), ("ph", "Pleat height, mm (3D library)", "num"),
          ("len", "Pack length, mm (3D library)", "num"), ("olen", "Overall length, mm (3D library)", "num"),
          ("wid", "Width, mm (3D library)", "num"), ("hgt", "Height, mm (3D library)", "num"),
          ("sb", "Side band height, mm (3D library)", "num"), ("speed", "The filter's own speed (Part data)", "num"),
          ("ink.job", "Inkjet job (3D library › Inkjet)", "text"), ("ink.orient", "Inkjet orientation (3D library › Inkjet)", "orient")]
MACHINE_LABEL, DESIGN_LABEL = {k: n for k, n, _ in MACHINE}, {k: n for k, n, _ in DESIGN}
KIND = {k: t for k, _, t in MACHINE}


def checks(cfg=None):
    from .engine import config
    return [c for c in ((cfg or config()).get("setupChecks") or []) if isinstance(c, dict)]


def _num(v):
    try:
        n = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if n == n else None


def machine_value(key, feed, ink):
    """What the machine sends now (None when it doesn't)."""
    if key.startswith("ink."):
        if not ink or not ink.get("ok"):
            return None
        return ink.get("orient") if key == "ink.orient" else (ink.get("v") or {}).get(key[4:])
    v = (feed.get("vals") or {}).get(key)
    return None if v in (None, "") else v


def design_values(part, line):
    """Everything a check can compare with, for a part: {key: value} (missing ones left out)."""
    from plant.util import part_spec
    from quality.viewer import dims, find

    from .recipes import recipe_for
    out = {"part": part}
    x = find(part)
    if x:
        d = dims(x)
        out.update({k: d[k] for k in ("pleats", "ph", "len", "olen", "wid", "hgt", "sb") if d.get(k) is not None})
        ui = ((x.data or {}).get("config") or {}).get("ui") or {}
        if ui.get("c_ink") is not False:
            if str(ui.get("i_job") or "").strip():
                out["ink.job"] = str(ui["i_job"]).strip()
            if ui.get("s_orient"):
                out["ink.orient"] = ui["s_orient"]
    spec = part_spec(part)
    if "pleats" not in out and spec.get("pleats"):
        out["pleats"] = spec["pleats"]
    from plant.util import own_speed
    if own_speed(spec, line):
        out["speed"] = own_speed(spec, line)
    r, _ = recipe_for(part, line)
    out["recipe"] = r or part
    return out


def compare(c, got, want):
    """(matches, words for the machine's value, words for the design's)."""
    kind = KIND.get(c["machine"], "text")
    if kind == "orient":
        from .inkjet import ORIENT
        return got == want, ORIENT.get(got, str(got)), ORIENT.get(want, str(want))
    if kind == "num":
        g, w = _num(got), _num(want)
        if g is None or w is None:
            return None, str(got), str(want)
        if c.get("toInches"):
            w = w / 25.4
        tol = _num(c.get("tol")) or 0
        fmt = (lambda n: f"{n:.3f}".rstrip("0").rstrip(".")) if c.get("toInches") else (lambda n: f"{n:g}")
        return abs(g - w) <= tol + 1e-9, fmt(g), fmt(w) + (f" ± {fmt(tol)}" if tol else "")
    norm = lambda v: re.sub(r"\s+", " ", str(v or "").strip()).upper()   # noqa: E731
    return norm(got) == norm(want), str(got), str(want)


def evaluate(line, mo, feed, ink, cfg=None):
    """[{"id", "name", "ok", "got", "want", "action"}] for the checks on this line that can be compared now."""
    if not mo:
        return []
    want_all = None
    out = []
    for c in checks(cfg):
        if not c.get("on", True) or (c.get("lines") and line not in c["lines"]):
            continue
        got = machine_value(c.get("machine", ""), feed, ink)
        if got is None:
            continue
        if want_all is None:
            want_all = design_values(mo.part, line)
        want = want_all.get(c.get("design", ""))
        if want is None:
            continue
        ok, g, w = compare(c, got, want)
        if ok is None:
            continue
        out.append({"id": c["id"], "name": c.get("name") or MACHINE_LABEL.get(c["machine"], c["machine"]), "ok": ok, "got": g, "want": w,
                    "action": c.get("action") or "warn", "log": bool(c.get("log")), "mo": mo.floor_number, "part": mo.part})
    return out


def run(m, sh, feed, t, cfg=None):
    """Once a minute (the ticker): evaluate the line's checks against the filter being made or set up, keep mismatch
    periods for the checks that log them, and return what the kiosk shows."""
    mo = None
    if sh:
        from plant.models import MO
        nxt = (sh.co or {}).get("newMo") if sh.co else None
        mo = MO.objects.filter(pk=nxt).first() if nxt else sh.mo
    ink = None
    if any(c.get("machine", "").startswith("ink.") for c in checks(cfg)):
        from . import inkjet
        from .engine import config
        icfg = cfg or config()
        ink = inkjet.read(m.name, icfg) if inkjet.configured(icfg, m.name) else None
    res = evaluate(m.name, mo, feed, ink, cfg)
    bad = {r["id"]: r for r in res if not r["ok"] and r["log"]}
    still = set()
    for e in MachineError.objects.filter(line=m.name, source="setup", end__isnull=True):
        cid = e.code.split("|")[0]
        if cid in bad and e.text == _words(bad[cid]):
            still.add(cid)   # the same mismatch goes on
        else:
            e.end = t        # matches now, or a different value: this period ends
            e.save(update_fields=["end"])
    for cid, r in bad.items():
        if cid not in still:
            MachineError.objects.create(machine=m, line=m.name, start=t, code=f"{cid}|{r['name']}"[:80], text=_words(r)[:300], source="setup")
    return res


def _words(r):
    return f"{r['name']}: the machine has {r['got']}, the filter ({r['part']}) says {r['want']}"


# ------------------------------------------------------------------ the kiosk
def _sig(line, r):
    return f"setupok:{line}:{r['id']}:{r['mo']}:{r['got']}:{r['want']}"


def to_show(line, res):
    """The mismatches to show the operator: "warn" ones while they last; "verify" ones until verified."""
    return [{**r, "words": _words(r)} for r in (res or []) if not r["ok"] and not (r["action"] == "verify" and cache.get(_sig(line, r)))]


def verify(line, res, check_id, by):
    """The operator checked it: this mismatch on this MO stops asking. Returns the check verified, or None."""
    r = next((x for x in res or [] if x["id"] == check_id and not x["ok"] and x["action"] == "verify"), None)
    if r:
        cache.set(_sig(line, r), by or "operator", 60 * 60 * 24 * 30)
    return r
