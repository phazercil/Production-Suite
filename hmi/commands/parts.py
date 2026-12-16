"""Part commands: specs and drawings from the library, recipe overrides, and Admin › Parts."""
import json
import re

from hmi import engine
from hmi.commands import machines
from hmi.engine import Ctx, active_run, audit, cmd, config, event, fmt_t, line_of, log, need, settings_obj, shift_of, spec_for, to_number
from hmi.models import SavedQuery
from plant.models import MO, PartSpec, part_key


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
    return (settings_obj().settings.get("specsFrom") or "3d") == "3d"


def pull_specs_3d(key, ctx=None):
    """Parts & specs from the 3D filter library (Quality › 3D viewer): pleats, overall length, width, pleat height and
    side band height, in inches, worked out as the viewer does. A value the library doesn't have (or still flags as
    needing review) stays as typed in Parts & specs, else blank: never a guess. Tolerance, drawing rev, media and the
    measurements added in Quality › Tolerances stay as they are on file; the drawing file's link and rev still come
    from the asset database when Drawing file is wired there. Returns what happened in a sentence."""
    from quality import viewer
    ctx = ctx or Ctx()
    x = viewer.find(key)
    if not x:
        return f"{key} isn't in the 3D filter library. Showing the dimensions on file."
    d = viewer.dims(x)
    lib = {"pleats": d["pleats"], "len": d["olen"], "wid": d["wid"], "ph": d["ph"], "sb": d["sb"]}
    vals = {f: (round(v, 0) if f == "pleats" else round(v / 25.4, 4)) for f, v in lib.items() if v is not None}
    ps = PartSpec.objects.filter(key=key).first()
    hand = set(ps.hand or []) if ps else set()
    keep = {f: (vals[f] if f in vals else getattr(ps, f) if ps and f in hand else None) for f in lib}
    keep["tol"] = ps.tol if ps else None
    defaults = {**keep, "rev": ps.rev if ps else "", "sheet_tol": viewer.sheet_tols(x)}
    if not (ps and "media" in hand):
        mtype = str(((x.data or {}).get("info") or {}).get("mtype") or "").strip()[:80]
        if mtype:
            defaults["media"] = mtype
    if engine.integrations.query_ready("part_drawing"):   # the drawing file itself (a link to the PDF) when wired
        try:
            dr = _first_row("part_drawing", key, ctx) or {}
        except Exception as e:  # noqa: BLE001 - the dimensions still load
            log.warning("drawing file lookup for %s failed: %s", key, e)
            dr = {}
        url = _drawing_link(dr.get("url"))
        if url:
            defaults["drawing_url"] = url
        if str(dr.get("rev") or "").strip():
            defaults["rev"] = str(dr["rev"]).strip()[:20]
    PartSpec.objects.update_or_create(key=key, defaults=defaults)
    missing = [SPEC_LABEL[f] for f in lib if keep[f] is None and not (f == "sb" and not d["side_on"])]
    return f"{key}: dimensions loaded from the 3D filter library ({fmt_t(ctx.now)})." + (
        f" Not in the library (left blank): {', '.join(missing)}." if missing else "")


def pull_drawing(key, ctx=None):
    """The part's drawing into Parts & specs: from the 3D filter library (specs_from_library), else from the asset
    database: Part specs (dimensions, rev) and Drawing file (rev, link). The drawing file's rev wins: it comes with
    the file operators open. Returns what happened in a sentence, or None when no drawing queries are set up. Raises
    when the database can't be read."""
    if specs_from_library():
        return pull_specs_3d(key, ctx)
    if not engine.integrations.query_ready("part_spec", "part_drawing"):
        return None
    ctx = ctx or Ctx()
    o, d = _first_row("part_spec", key, ctx), _first_row("part_drawing", key, ctx)
    if not (o or d):
        return f"The asset database has nothing for {key}."
    o, d = o or {}, d or {}
    ps = PartSpec.objects.filter(key=key).first()
    hand = set(ps.hand or []) if ps else set()
    vals = {f: n for f in SPEC_NUMS if (n := _spec_number(o.get(f))) is not None}
    vals = {f: to_inches(v, o.get(f + "_uom") or o.get("uom"), f) for f, v in vals.items()}
    rev = str(d.get("rev") or o.get("rev") or (ps.rev if ps and "rev" in hand else "")).strip()[:20]
    url = _drawing_link(d.get("url")) or (ps.drawing_url if ps else "") or ""
    if not (vals or ps):   # a drawing file but no dimensions: nothing to check against
        return (f"Drawing rev {rev} found, but the asset database has no dimensions for {key}. Add them in Quality › Parts & specs "
                f"(or wire Part specs in the Connector builder) to keep the drawing.")
    # What the asset database has, as it has it. What it doesn't have stays blank (never a guess), unless someone
    # typed it in Parts & specs.
    keep = {f: (vals[f] if f in vals else getattr(ps, f) if ps and f in hand else None) for f in SPEC_NUMS}
    media = str(o.get("media") or "").strip()[:80] or (ps.media if ps and "media" in hand else "")
    from hmi import qc
    extra = {}
    for f in qc.features():   # measurements added in Quality › Tolerances
        k = f["key"]
        n = _spec_number(o.get(k))
        if n is not None:
            extra[k] = to_inches(n, o.get(k + "_uom") or o.get("uom"), k)
        elif ps and k in hand and (ps.extra or {}).get(k) is not None:
            extra[k] = ps.extra[k]
    if ps and (ps.extra or {}).get("speedBy"):   # its own speed on each line is typed in the Filter catalog: kept
        extra["speedBy"] = ps.extra["speedBy"]
    PartSpec.objects.update_or_create(key=key, defaults={**keep, "rev": rev, "media": media, "drawing_url": url, "extra": extra})
    missing = [SPEC_LABEL[f] for f in SPEC_NUMS if keep[f] is None]
    return f"Drawing rev {rev or '—'} loaded from the asset database ({fmt_t(ctx.now)})." + (
        f" Not in the asset database (left blank): {', '.join(missing)}." if missing else "")


UNIT_IN = {"mm": 1 / 25.4, "millimeter": 1 / 25.4, "millimeters": 1 / 25.4, "millimetre": 1 / 25.4, "millimetres": 1 / 25.4,
           "cm": 1 / 2.54, "centimeter": 1 / 2.54, "centimeters": 1 / 2.54, "m": 1 / 0.0254,
           "in": 1, "inch": 1, "inches": 1, '"': 1, "''": 1, "ft": 12, "feet": 12, "foot": 12}


def to_inches(v, unit, spec=""):
    """A dimension from the asset database in inches: by its unit of measure column when wired (mm, cm, in…),
    else by Quality › Parts & specs › units (which values the asset database keeps in mm). Pleats aren't lengths."""
    if spec == "pleats":
        return v
    u = str(unit or "").strip().lower().rstrip(".")
    f = UNIT_IN.get(u)
    if f is None:
        f = 1 / 25.4 if (config().get("assetUnits") or {}).get(spec) == "mm" else 1
    return round(v * f, 4) if f != 1 else v


def refresh_part(item, force=False):
    """Make sure Parts & specs has the asset database's latest for this part before it's used (a QC check judged, a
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
    k = part_key(p.get("k"))
    need(k, "Type a part number.")
    need(not PartSpec.objects.filter(key=k).exists(), f"{k} is already listed.")
    g = spec_for(k)
    PartSpec.objects.create(key=k, pleats=g["pleats"], hand=["pleats"] if g["pleats"] else [])   # the cost sheet's pleat count
    audit(ctx, f"Added part {k}")
    refresh_part(k, force=True)   # the asset database's drawing, when it has one
    return {"msg": f"{k} added. Its specs come from the asset database when it has the part; type in what it doesn't have."}


@cmd("partSet", "quality.tolerances")
def part_set(p, ctx):
    ps = PartSpec.objects.filter(key=p.get("k")).first()
    need(ps, "Part not found.")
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
    setattr(ps, f, v)
    ps.hand = sorted(set(ps.hand or []) | {f} if v not in (None, "") else set(ps.hand or []) - {f})
    ps.save()
    audit(ctx, f"{ps.key} {f} set to {v}")


SPEC_LABEL = dict(zip(SPEC_NUMS, ("pleats", "length", "width", "pleat height", "side band", "tolerance")))


@cmd("partsSave", "quality.tolerances")
def parts_save(p, ctx):
    """Quality › Parts & specs: the whole table at once. rows: [{k, pleats, len, wid, ph, sb, tol, rev, media}]; only
    the parts that changed are saved."""
    rows = p.get("rows") if isinstance(p.get("rows"), list) else []
    changed = []
    for r in rows[:2000]:
        ps = PartSpec.objects.filter(key=str(r.get("k") or "")).first()
        if not ps:
            continue
        new = {}
        for f in SPEC_NUMS:
            if str(r.get(f) if r.get(f) is not None else "").strip() == "":
                new[f] = None   # not known: blank
                continue
            v = to_number(r.get(f))
            need(v is not None and v > 0, f"{ps.key}: enter a number above 0 for {SPEC_LABEL[f]}, or leave it blank.")
            new[f] = v
        if "speed" in r:   # the filter's own speed (overrides the machine's rated speed); not from the asset database
            if str(r.get("speed") if r.get("speed") is not None else "").strip() == "":
                new["speed"] = None
            else:
                v = to_number(r.get("speed"))
                need(v is not None and 0 < v < 100000, f"{ps.key}: enter its own speed as a number above 0, or leave it blank to use the machine's.")
                new["speed"] = v
        by = dict((ps.extra or {}).get("speedBy") or {})   # its own speed on each line (Filter catalog)
        for k in [k for k in r if str(k).startswith("speed@")]:
            line, raw = k[6:], str(r.get(k) if r.get(k) is not None else "").strip()
            if raw == "":
                by.pop(line, None)
                continue
            v = to_number(raw)
            need(v is not None and 0 < v < 100000, f"{ps.key}: enter its speed on {line} as a number above 0, or leave it blank.")
            by[line] = v
        new["rev"] = str(r.get("rev") or "").strip()[:20] or ps.rev
        new["media"] = str(r.get("media") or "").strip()[:80]
        from hmi import qc
        ext = dict(ps.extra or {})
        for x in qc.features():   # measurements added in Quality › Tolerances
            k = x["key"]
            if k not in r:
                continue
            if str(r.get(k) if r.get(k) is not None else "").strip() == "":
                new[k] = None
            else:
                v = to_number(r.get(k))
                need(v is not None and v > 0, f"{ps.key}: enter a number above 0 for {x['label'].lower()}, or leave it blank.")
                new[k] = v
        diff = [f for f, v in new.items() if (ext.get(f) if f.startswith("x") else getattr(ps, f)) != v]
        if by != ((ps.extra or {}).get("speedBy") or {}):
            ext["speedBy"] = by
            if not by:
                ext.pop("speedBy")
            diff.append("speedBy")
        if diff:
            for f, v in new.items():
                if f.startswith("x"):
                    if v is None:
                        ext.pop(f, None)
                    else:
                        ext[f] = v
                else:
                    setattr(ps, f, v)
            ps.extra = ext
            # typed by hand: kept when the asset database doesn't have it (blanked: not known any more)
            ps.hand = sorted((set(ps.hand or []) | {f for f in diff if f in new and new[f] not in (None, "")}) - {f for f in diff if f in new and new[f] in (None, "")})
            ps.save()
            changed.append(f"{ps.key} ({', '.join(diff)})")
    if changed:
        audit(ctx, "Parts & specs changed: " + "; ".join(changed)[:900])
    return {"msg": f"Saved {len(changed)} part{'s' if len(changed) != 1 else ''}." if changed else "Nothing changed."}


@cmd("partsImport", "quality.tolerances")
def parts_import(p, ctx):
    """Quality › Parts & specs: part numbers pasted in (one per line, or separated by commas, spaces or tabs), each
    read from the asset database (Part specs and Drawing file in the Connector builder) into Parts & specs."""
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
    """Quality › Parts & specs › Refresh: connect to the asset database again and re-read every part listed (and every
    part an open MO runs), so the dimensions, rev and drawing link are the database's latest."""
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
    keys = list(PartSpec.objects.values_list("key", flat=True))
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
    ps = PartSpec.objects.filter(key=p.get("k")).first()
    need(ps, "Part not found.")
    ps.delete()
    audit(ctx, f"Removed part {p['k']}")
    return {"msg": f"{p['k']} removed. Open MOs for it use the cost sheet pleat count and estimated specs until it is added back."}


def filter_numbers(x):
    """The part numbers a 3D library filter goes by, as Parts & specs keys: its customer / OE numbers (what MOs run)
    first, then its own."""
    custs = re.split(r"[,;\n]+", str(((x.data or {}).get("info") or {}).get("cust") or ""))
    out = []
    for k in [*custs, x.part]:
        k = part_key(k)
        if k and k not in out:
            out.append(k)
    return out


PLAN_FIELDS = [("pieces", "pieces"), ("s2", "Stage 2 per hour"), ("mask", "mask quantity"), ("s3", "Stage 3 per hour")]


@cmd("partSpeeds", "quality.tolerances")
def part_speeds(p, ctx):
    """Quality › Filter catalog › a filter's Speed goal: its own speed for every line and on each line, in each
    machine's speed unit (blank: the machine's rated speed). Saved in Parts & specs under each number the filter goes
    by, so an MO on any of them uses it. p: {id (the filter), speed, by: {line: speed}}."""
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
    saved, skipped = [], []
    for k in filter_numbers(x):
        ps = PartSpec.objects.filter(key=k).first()
        if not ps:
            try:
                pull_drawing(k, ctx)   # puts it in Parts & specs with its dimensions, where it can
            except Exception as e:  # noqa: BLE001 - the speed is still saved on the numbers already listed
                log.warning("adding %s to Parts & specs failed: %s", k, e)
            ps = PartSpec.objects.filter(key=k).first()
        if not ps:
            skipped.append(k)
            continue
        ext = dict(ps.extra or {})
        if ps.speed == speed and (ext.get("speedBy") or {}) == by and (ext.get("plan") or {}) == plan:
            saved.append(k)
            continue
        ps.speed = speed
        for name, v in (("speedBy", by), ("plan", plan)):
            if v:
                ext[name] = v
            else:
                ext.pop(name, None)
        ps.extra = ext
        ps.hand = sorted(set(ps.hand or []) | {"speed"}) if speed is not None else sorted(set(ps.hand or []) - {"speed"})
        ps.save()
        saved.append(k)
    need(saved, f"{x.part} isn't in Parts & specs and couldn't be added (" + ", ".join(skipped) + "). Add it under What QC checks use › "
                "Parts & QC specs first.")
    from django.core.cache import cache

    from plant.util import LIB_GEN
    cache.set(LIB_GEN, ctx.now.timestamp(), None)   # the scheduler's parts list reads it again
    words = ", ".join(f"{ln} {v:g}" for ln, v in [*by.items(), *plan.items()])
    audit(ctx, f"Speed goal for {x.part} ({', '.join(saved)}): every line {speed if speed is not None else 'rated'}" + (f"; {words}" if words else ""))
    return {"msg": f"Speed goal saved for {', '.join(saved)}." + (f" Not in Parts & specs, so not saved: {', '.join(skipped)}." if skipped else ""),
            "speeds": {"all": speed, "by": by, "plan": plan}}
