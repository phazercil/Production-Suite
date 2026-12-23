"""Part commands: specs and drawings from the library, recipe overrides, and Admin › Parts."""
import json
import re

from hmi import engine
from hmi.commands import machines
from hmi.engine import Ctx, active_run, audit, cmd, config, event, fmt_t, line_of, log, need, settings_obj, shift_of, spec_for, to_number
from hmi.models import SavedQuery
from plant import specs as on_file
from plant.models import MO, part_key


def _spec_number(v):
    """A drawing value as a number: 12.5, "12.5", "12.5 in" or "±0.06" (attribute tables keep them as text); None if
    there's no number in it."""
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(?:\.\d+)?|-?\.\d+", str(v or "").replace(",", ""))
    return float(m.group()) if m else None


def _drawing_link(v):
    """A drawing link worth an Open drawing button: a web address (http/https), else ""."""
    v = str(v or "").strip()
    return v if re.match(r"(?i)^https?://[^\s]+$", v) and len(v) <= 2048 else ""


def _first_row(name, key, ctx):
    q = SavedQuery.objects.filter(name=name).first()
    if not q:
        return None
    rows = engine.integrations.run_saved(q.sql, {"part": key, "machine": ctx.line or "", "from_part": "", "mo": "",
                                          **machines.machine_params(line_of(ctx.line) if ctx.line else None)})["rows"]
    return {str(k).lower(): v for k, v in rows[0].items()} if rows else {}


SPEC_NUMS = ("pleats", "len", "wid", "ph", "sb", "tol")


def specs_from_library():
    """Filter dimensions come from the 3D filter library (in the suite), not the asset database (Admin › Part data)."""
    return on_file.from_library()


def _drawing_file(key, ctx):
    """(link, rev) of the drawing file from the asset database when Drawing file is wired there, else ("", "")."""
    if not engine.integrations.query_ready("part_drawing"):
        return "", ""
    try:
        dr = _first_row("part_drawing", key, ctx) or {}
    except Exception as e:  # noqa: BLE001 - the dimensions still load
        log.warning("drawing file lookup for %s failed: %s", key, e)
        return "", ""
    return _drawing_link(dr.get("url")) or "", str(dr.get("rev") or "").strip()[:20]


def pull_specs_3d(key, ctx=None):
    """A filter's dimensions are its 3D design's (Quality › Filter catalog), worked out as the viewer does, so there
    is nothing to copy: this checks the filter is there, says which sizes its design doesn't have yet (they stay as
    typed for it, else blank: never a guess), and reads the drawing file's link and rev from the asset database when
    Drawing file is wired there. Returns what happened in a sentence."""
    from quality import viewer
    ctx = ctx or Ctx()
    x = viewer.find(key)
    if not x:
        return f"{key} isn't in the 3D filter library. Showing the dimensions on file."
    url, rev = _drawing_file(key, ctx)
    sp = x.spec or {}
    if (url and url != sp.get("url")) or (rev and rev != sp.get("rev")):
        on_file.save(x, **({"url": url} if url else {}), **({"rev": rev} if rev else {}))
    d = viewer.dims(x)
    s = on_file.get(key)
    lib = {"pleats": d["pleats"], "len": d["olen"], "wid": d["wid"], "ph": d["ph"], "sb": d["sb"]}
    missing = [SPEC_LABEL[f] for f in lib if (getattr(s, f) if s else lib[f]) is None and not (f == "sb" and not d["side_on"])]
    return f"{key}: dimensions loaded from the 3D filter library ({fmt_t(ctx.now)})." + (
        f" Not in the library (left blank): {', '.join(missing)}." if missing else "")


def pull_drawing(key, ctx=None):
    """The part's drawing onto its filter: from its 3D design (specs_from_library), else from the asset database:
    Part specs (dimensions, rev) and Drawing file (rev, link), kept as the asset database's copy on the filter
    (plant/specs.py `db`). The drawing file's rev wins: it comes with the file operators open. A part with no filter
    in the catalog gets an entry with no 3D design yet. Returns what happened in a sentence, or None when no drawing
    queries are set up. Raises when the database can't be read."""
    if specs_from_library():
        return pull_specs_3d(key, ctx)
    if not engine.integrations.query_ready("part_spec", "part_drawing"):
        return None
    ctx = ctx or Ctx()
    o, d = _first_row("part_spec", key, ctx), _first_row("part_drawing", key, ctx)
    if not (o or d):
        return f"The asset database has nothing for {key}."
    o, d = o or {}, d or {}
    had = on_file.get(key)
    vals = {f: n for f in SPEC_NUMS if (n := _spec_number(o.get(f))) is not None}
    vals = {f: to_inches(v, o.get(f + "_uom") or o.get("uom"), f) for f, v in vals.items()}
    rev = str(d.get("rev") or o.get("rev") or "").strip()[:20]
    url = _drawing_link(d.get("url")) or ""
    if not (vals or had):   # a drawing file but no dimensions: nothing to check against
        return (f"Drawing rev {rev} found, but the asset database has no dimensions for {key}. Add the filter in Quality › Filter catalog "
                f"(or wire Part specs in the Connector builder) to keep the drawing.")
    # What the asset database has, as it has it. What it doesn't have stays blank (never a guess), unless someone
    # typed it for the filter.
    from hmi import qc
    db = {f: v for f, v in vals.items() if f != "tol"}
    media = str(o.get("media") or "").strip()[:80]
    if media:
        db["media"] = media
    for f in qc.features():   # measurements added in Quality › Tolerances
        n = _spec_number(o.get(f["key"]))
        if n is not None:
            db[f["key"]] = to_inches(n, o.get(f["key"] + "_uom") or o.get("uom"), f["key"])
    x = on_file.ensure(key, ctx.by)
    sp = dict(x.spec or {})
    sp["db"] = db
    if "tol" in vals:
        sp["tol"] = vals["tol"]
    if rev:
        sp["rev"] = rev
    if url:
        sp["url"] = url
    x.spec = {k: v for k, v in sp.items() if v not in (None, "", {})}
    x.save(update_fields=["spec", "updated"])
    s = on_file.get(key)
    missing = [SPEC_LABEL[f] for f in SPEC_NUMS if getattr(s, f) is None]
    return f"Drawing rev {s.rev or '—'} loaded from the asset database ({fmt_t(ctx.now)})." + (
        f" Not in the asset database (left blank): {', '.join(missing)}." if missing else "")


UNIT_IN = {"mm": 1 / 25.4, "millimeter": 1 / 25.4, "millimeters": 1 / 25.4, "millimetre": 1 / 25.4, "millimetres": 1 / 25.4,
           "cm": 1 / 2.54, "centimeter": 1 / 2.54, "centimeters": 1 / 2.54, "m": 1 / 0.0254,
           "in": 1, "inch": 1, "inches": 1, '"': 1, "''": 1, "ft": 12, "feet": 12, "foot": 12}


def to_inches(v, unit, spec=""):
    """A dimension from the asset database in inches: by its unit of measure column when wired (mm, cm, in…),
    else by Quality › Filter catalog › Asset database › units (which values the asset database keeps in mm). Pleats aren't lengths."""
    if spec == "pleats":
        return v
    u = str(unit or "").strip().lower().rstrip(".")
    f = UNIT_IN.get(u)
    if f is None:
        f = 1 / 25.4 if (config().get("assetUnits") or {}).get(spec) == "mm" else 1
    return round(v * f, 4) if f != 1 else v


def refresh_part(item, force=False):
    """Make sure the part's filter has the asset database's latest before it's used (a QC check judged, a
    drawing or Part Info shown). At most every "assetsEvery" minutes per part (Admin › Connections › Pulls every; also
    when the database can't be reached), unless force. Never raises: the dimensions on file are used when the database can't be read."""
    from django.core.cache import cache
    key = part_key(item)
    if not key:
        return
    ck = "spec-fresh:" + key
    if not force and cache.get(ck):
        return
    every = settings_obj().settings.get("assetsEvery", 1)   # Admin › Connections › Pulls every (0: every time)
    if every:
        cache.set(ck, 1, int(float(every) * 60))
    try:
        pull_drawing(key)
    except Exception as e:  # noqa: BLE001 - the dimensions on file still work
        log.warning("Couldn't read the drawing for %s from the asset database: %s", key, e)


@cmd("getDrawing")
def get_drawing(p, ctx):
    m = line_of(ctx.line)
    sh = active_run(m) if m else None
    key = part_key(p.get("part"))
    try:
        msg = pull_drawing(key, ctx)
    except Exception as e:  # noqa: BLE001
        msg = f"Asset database not reachable ({e}). Showing the drawing on file."
    if sh:
        sh.draw_checked = ctx.now
        sh.save(update_fields=["draw_checked"])
    return {"msg": msg or f"Rev {spec_for(key)['rev']} is current (checked {fmt_t(ctx.now)})."}


@cmd("overrideSet", "runs.override")
def override_set(p, ctx):
    sh = shift_of(p, ctx)
    o = {}
    for k in ("ppm", "pleats", "ph", "glue"):
        try:
            v = float(p.get(k))
            if v > 0:
                o[k] = v
        except (TypeError, ValueError):
            pass
    if p.get("why"):
        o["why"] = str(p["why"])
    sh.override = dict(o, by=ctx.by) if o else None
    sh.save(update_fields=["override"])
    event("setting_override", {"line": sh.line, **o})
    audit(ctx, f"Temporary settings on {sh.line}: {json.dumps(o)}")
    return {"msg": "Setting applied to this MO"}


@cmd("overrideClear", "runs.override")
def override_clear(p, ctx):
    sh = shift_of(p, ctx)
    sh.override = None
    sh.save(update_fields=["override"])
    audit(ctx, f"Cleared temporary settings on {sh.line}")


@cmd("partAdd", "quality.tolerances")
def part_add(p, ctx):
    """A part that has no filter in the catalog yet (Quality › Filter catalog › No 3D design yet)."""
    k = part_key(p.get("k"))
    need(k, "Type a part number.")
    need(not on_file.exists(k), f"{k} is already on file.")
    same = on_file.shared(k)
    need(not same, f"{k} is the base number of {len(same)} filters in the catalog ({', '.join(on_file.label(x) for x in same)}). "
                   "MOs run under their customer numbers, which are already on file.")
    g = spec_for(k)
    on_file.put(k, ctx.by, **({"pleats": g["pleats"]} if g["pleats"] else {}))   # the cost sheet's pleat count
    audit(ctx, f"Added part {k}")
    refresh_part(k, force=True)   # the asset database's drawing, when it has one
    return {"msg": f"{k} added with no 3D design yet. Type the sizes QC should check until its design is in the Filter catalog."}


SPEC_LABEL = dict(zip(SPEC_NUMS, ("pleats", "length", "width", "pleat height", "side band", "tolerance")))


def _typed(s, f, v, ctx):
    """One value typed for a filter: a size (kept as typed: used where its design has none), Tol ±, rev or media."""
    if f in on_file.SIZES:   # (typed over the asset database's copy: it shows until the database is read again)
        on_file.save(s.x, typed={f: v}, db={f: None})
    else:
        on_file.save(s.x, **{f: v})


@cmd("partSet", "quality.tolerances")
def part_set(p, ctx):
    s = on_file.get(p.get("k"))
    need(s, "Part not found.")
    f, v = p.get("f"), p.get("v")
    need(f != "speed", "A filter's speed is set in Quality › Filter catalog: pick the filter, then Speed goal.")
    need(f in ("pleats", "len", "wid", "ph", "sb", "tol", "rev", "media"), "Unknown field.")
    if f in ("rev", "media"):
        v = str(v or "").strip()
    elif str(v or "").strip() == "":
        v = None   # not known
    else:
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = 0
        need(v > 0, "Enter a number above 0, or leave it blank.")
    _typed(s, f, v, ctx)
    audit(ctx, f"{s.key} {f} set to {v}")


@cmd("partsSave", "quality.tolerances")
def parts_save(p, ctx):
    """Quality › Filter catalog › No 3D design yet: the whole list at once. rows: [{k, pleats, len, wid, ph, sb, tol,
    rev, media, x…}]; only the parts that changed are saved. Values are kept as typed for the part."""
    from hmi import qc
    rows = p.get("rows") if isinstance(p.get("rows"), list) else []
    changed = []
    for r in rows[:2000]:
        s = on_file.get(str(r.get("k") or ""))
        if not s:
            continue
        new = {}
        for f in SPEC_NUMS:
            if f not in r:
                continue
            if str(r.get(f) if r.get(f) is not None else "").strip() == "":
                new[f] = None   # not known: blank
                continue
            v = to_number(r.get(f))
            need(v is not None and v > 0, f"{s.key}: enter a number above 0 for {SPEC_LABEL[f]}, or leave it blank.")
            new[f] = v
        if "rev" in r:
            new["rev"] = str(r.get("rev") or "").strip()[:20]
        if "media" in r:
            new["media"] = str(r.get("media") or "").strip()[:80]
        for x in qc.features():   # measurements added in Quality › Tolerances
            k = x["key"]
            if k not in r:
                continue
            if str(r.get(k) if r.get(k) is not None else "").strip() == "":
                new[k] = None
            else:
                v = to_number(r.get(k))
                need(v is not None and v > 0, f"{s.key}: enter a number above 0 for {x['label'].lower()}, or leave it blank.")
                new[k] = v
        now = {**{f: getattr(s, f) for f in SPEC_NUMS}, "rev": s.rev, "media": s.media, **s.extra}
        diff = [f for f, v in new.items() if (now.get(f) or None) != (v or None)]
        if diff:
            # typed over the asset database's copy of a value: it shows until the database is read again
            on_file.save(s.x, typed={f: new[f] for f in diff if f in on_file.SIZES}, extra={f: new[f] for f in diff if f.startswith("x")},
                         db={f: None for f in diff if f in on_file.SIZES or f.startswith("x") or f == "media"},
                         **{f: new[f] for f in diff if f in ("tol", "rev", "media")})
            changed.append(f"{s.key} ({', '.join(diff)})")
    if changed:
        audit(ctx, "Filter values typed: " + "; ".join(changed)[:900])
    return {"msg": f"Saved {len(changed)} part{'s' if len(changed) != 1 else ''}." if changed else "Nothing changed."}


@cmd("partsImport", "quality.tolerances")
def parts_import(p, ctx):
    """Part numbers (one per line, or separated by commas, spaces or tabs), each read again: the drawing file's link
    and rev, and with dimensions from the asset database (Admin › Part data) its Part specs, onto the part's filter."""
    raw = p.get("parts")
    words = re.split(r"[\s,;]+", " ".join(raw) if isinstance(raw, list) else str(raw or ""))
    keys = list(dict.fromkeys(k for k in (part_key(w) for w in words) if k))
    need(keys, "Paste the part numbers to import.")
    need(len(keys) <= 500, f"That's {len(keys)} parts: import 500 or fewer at a time.")
    lib = specs_from_library()
    if not lib:
        need(SavedQuery.objects.filter(name__in=("part_spec", "part_drawing")).exists(),
             "Wire Part specs (and Drawing file) to the asset database or the 3D viewer part library first (Admin › Connector builder).")
        need(engine.integrations.query_ready("part_spec", "part_drawing"), "The asset database isn't set up yet (Admin › Connections).")
    src = "the 3D filter library" if lib else "the asset database"
    done, missing, failed = [], [], []
    for k in keys:
        try:
            msg = pull_drawing(k, ctx) or ""
        except Exception as e:  # noqa: BLE001 - one part's trouble doesn't stop the rest
            failed.append(f"{k} ({str(e)[:80]})")
            continue
        loaded = "loaded from the 3D filter library" in msg if lib else (msg.startswith("Drawing rev") and "loaded" in msg)
        (done if loaded else missing).append(k)
    audit(ctx, f"Parts imported from {src}: {len(done)} of {len(keys)}" + (f"; not found: {', '.join(missing)[:400]}" if missing else ""))
    out = f"Imported {len(done)} of {len(keys)} part{'s' if len(keys) != 1 else ''}."
    if missing:
        out += f" No dimensions in {src} for: {', '.join(missing[:30])}{'…' if len(missing) > 30 else ''}."
    if failed:
        out += f" Couldn't read: {', '.join(failed[:5])}."
    return {"msg": out, "data": {"done": done, "missing": missing, "failed": failed}}


@cmd("partsRefresh", "quality.tolerances")
def parts_refresh(p, ctx):
    """Quality › Filter catalog › Refresh: connect to the asset database again and re-read every part on file (and
    every part an open MO runs), so the rev and drawing link (and asset-database dimensions) are the latest."""
    lib = specs_from_library()
    need(lib or engine.integrations.assets_ready() or engine.integrations.query_ready("part_spec", "part_drawing"), "The asset database isn't set up yet (Admin › Connections).")
    from django.core.cache import cache
    from django.db import connections
    for alias in ("assets",):   # a fresh connection: settings or the server may have changed
        if alias in connections.databases:
            try:
                connections[alias].close()
            except Exception:  # noqa: BLE001
                pass
    keys = list(on_file.all())
    keys += [part_key(x) for x in MO.objects.filter(status="OPEN").values_list("part", flat=True)]
    keys = list(dict.fromkeys(k for k in keys if k))[:2000]
    r = parts_import({"parts": keys}, ctx) if keys else {"msg": "No parts to refresh.", "data": {}}
    for k in keys:
        cache.delete("spec-fresh:" + k)
    if not lib:
        engine.integrations.set_conn("assets", not (r.get("data") or {}).get("failed"), f"Refreshed {len(keys)} parts")
    return {"msg": ("Refreshed from the 3D filter library. " if lib else "Refreshed from the asset database. ") + r["msg"], "data": r.get("data")}


@cmd("assetUnitsSet", "quality.tolerances")
def asset_units_set(p, ctx):
    """Which dimensions the asset database keeps in millimetres: converted to inches as they're read."""
    from hmi import qc
    units = {f: "mm" for f in ("len", "wid", "ph", "sb", "tol", *(x["key"] for x in qc.features())) if p.get(f) == "mm"}
    st = settings_obj()
    st.config = {**st.config, "assetUnits": units}
    st.save(update_fields=["config"])
    audit(ctx, "Asset database units: " + (", ".join(f"{f} in mm" for f in units) or "all inches"))
    return {"msg": "Units saved. Parts read from the asset database from now on are converted; use Import again to re-read parts already on file."}


@cmd("partDel", "quality.tolerances")
def part_del(p, ctx):
    s = on_file.get(p.get("k"))
    need(s, "Part not found.")
    need(s.no_design, f"{s.key} is a filter in the catalog: delete it in the 3D viewer (Quality › 3D viewer) instead.")
    on_file.remove(s.key)
    audit(ctx, f"Removed part {s.key}")
    return {"msg": f"{s.key} removed. Open MOs for it use the cost sheet pleat count and no sizes until it is in the Filter catalog."}


def filter_numbers(x):
    """The part numbers a 3D library filter goes by, as spec keys: its customer / OE numbers (what MOs run) first,
    then its own (plant/specs.numbers)."""
    return on_file.numbers(x)


PLAN_FIELDS = [("pieces", "pieces"), ("s2", "Stage 2 per hour"), ("mask", "mask quantity"), ("s3", "Stage 3 per hour")]


@cmd("partSpeeds", "quality.tolerances")
def part_speeds(p, ctx):
    """Quality › Filter catalog › a filter's Speed goal: its own speed for every line and on each line, in each
    machine's speed unit (blank: the machine's rated speed). Saved on the filter, so an MO on any number it goes by
    uses it. p: {id (the filter), speed, by: {line: speed}}."""
    from plant.models import FilterModel3D
    x = FilterModel3D.objects.filter(pid=str(p.get("id") or "")).first()
    need(x, "That filter is no longer in the library.")

    def val(raw, where):
        raw = str(raw if raw is not None else "").strip()
        if raw == "":
            return None
        v = to_number(raw)
        need(v is not None and 0 < v < 100000, f"Enter {x.part}'s speed {where} as a number above 0, or leave it blank to use the machine's rated speed.")
        return v
    speed = val(p.get("speed"), "for every line")
    by = {}
    for line, raw in (p.get("by") if isinstance(p.get("by"), dict) else {}).items():
        v = val(raw, f"on {line}")
        if v is not None:
            by[str(line)[:60]] = v
    plan = {}   # scheduling (Planning › Scheduler › Parts): pieces, Stage 2 and 3 rates per hour, mask quantity
    for f, words in PLAN_FIELDS:
        v = val((p.get("plan") or {}).get(f) if isinstance(p.get("plan"), dict) else None, f"({words})")
        if v is not None:
            plan[f] = v
    on_file.save(x, speed=speed, speedBy=by, plan=plan)   # on the filter: every number it goes by uses it
    saved = filter_numbers(x)
    from django.core.cache import cache

    from plant.util import LIB_GEN
    cache.set(LIB_GEN, ctx.now.timestamp(), None)   # the scheduler's parts list reads it again
    words = ", ".join(f"{ln} {v:g}" for ln, v in [*by.items(), *plan.items()])
    audit(ctx, f"Speed goal for {x.part} ({', '.join(saved)}): every line {speed if speed is not None else 'rated'}" + (f"; {words}" if words else ""))
    return {"msg": f"Speed goal saved for {', '.join(saved)}.",
            "speeds": {"all": speed, "by": by, "plan": plan}}
