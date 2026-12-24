"""Quality › 3D viewer: the Pleated Filter 3D Viewer in the suite, its part library kept in the suite's database.

The viewer page (/quality/viewer/app/) is the viewer as it was built, with three.js and SheetJS served from the suite
(the plant network has no internet) and a small stand-in for the storage and downloads it asked its host for
(static/quality/fv-host.js). Anyone on the plant network may open it to look; saving to the part library needs the
"Quality settings" permission. With ?view=1 it is view only (the Operator Kiosk's 3D Model page), and with ?part=
or ?line= it opens that filter, or the one running on that line (following it through changeovers).
"""
import hashlib
import json

from django.db.models import Max
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from hmi.views import current_person
from plant import perms
from plant.api import BadRequest, json_api
from plant.models import FilterModel3D, FilterRevision

EDIT_PERM = "quality.tolerances"
MAX_DOC = 1_000_000   # bytes: a part's document (the viewer's settings, info sheet and inkjets) is a few kB


def _version():
    a = FilterModel3D.objects.aggregate(n=Max("updated"))
    return hashlib.sha1(f"{FilterModel3D.objects.count()}|{a['n']}".encode()).hexdigest()[:16]


@ensure_csrf_cookie
@require_GET
def app(request):
    me, _ = current_person(request)
    view = request.GET.get("view") == "1"
    resp = render(request, "quality/fv_app.html", {
        "canEdit": (not view) and perms.can(me, EDIT_PERM), "view": view,
        "part": str(request.GET.get("part") or "")[:60], "line": str(request.GET.get("line") or "")[:60],
        "at": str(request.GET.get("at") or "")[:60],   # the machine whose screen this is: its stage of the filter is shown
        "newModel": request.GET.get("new") == "1", "embed": view and request.GET.get("embed") == "1",
        "pick": view and request.GET.get("pick") == "1",
        "who": me.name if me else ""})
    # The viewer is one page with its script inline (as it was built), so this page allows inline script. It still
    # can't load or send anything outside the suite (default-src / connect-src 'self'), and only the suite frames it.
    resp["Content-Security-Policy"] = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; frame-src 'none'; "
                                       "frame-ancestors 'self'; form-action 'self'; base-uri 'self'; object-src 'none'; worker-src 'self' blob:")
    return resp


@json_api
@require_GET
def parts(request):
    """The whole library: {v, docs: [{id, data}]}; with ?v= the same version, just {same: true}."""
    v = _version()
    if request.GET.get("v") == v:
        return JsonResponse({"ok": True, "v": v, "same": True})
    return JsonResponse({"ok": True, "v": v, "docs": [{"id": x.pid, "data": x.data, "flat": bool(x.flat), "meta": meta(x)}
                                                      for x in FilterModel3D.designs.all()]})


def meta(x):
    """What the viewer shows beside a filter: its design revision and flag."""
    return {"rev": x.rev, "flag": x.flag, "flagNote": x.flag_note, "flagBy": x.flag_by,
            "flagAt": int(x.flag_at.timestamp() * 1000) if x.flag_at else None}


# Settings that are only how the viewer draws a filter (colours, see-through, edge lines): changing them isn't a
# design change and makes no revision.
NOT_DESIGN_GROUPS = {"Display"}


def design_changes(old, new):
    """What changed between two flat rows of a filter's design, in words: ["Pleat count 28 → 30", …]."""
    from hmi.snapshot import fv_columns
    cols = [c for c in fv_columns() if c.get("group") not in NOT_DESIGN_GROUPS]
    old, new = old or {}, new or {}
    out = []
    for c in cols:
        a, b = old.get(c["db"]), new.get(c["db"])
        if _same(a, b):
            continue
        if a in (None, ""):
            out.append(f"{c['h']} set to {b}")
        elif b in (None, ""):
            out.append(f"{c['h']} cleared (was {a})")
        else:
            out.append(f"{c['h']} {a} → {b}")
    return out


def stage_changes(old, new):
    """What changed in a filter's production stages between two saved designs, in words (they aren't in the flat row).
    A design saved before stages and one saved with the default stages are the same."""
    co, cn = (old or {}).get("config") or {}, (new or {}).get("config") or {}
    a, b = stages(co), stages(cn)
    out = []
    if a["names"] != b["names"]:
        out.append(f"Production stages {', '.join(a['names'])} → {', '.join(b['names'])}")
    for k, label in STAGE_ELEMENTS:
        if a["a"][k] != b["a"][k]:
            out.append(f"{label} added at stage {a['a'][k]} → {b['a'][k]}")
    fo, fn = [[f for f in (c.get("foams") or []) if isinstance(f, dict)] for c in (co, cn)]
    for i, (x, y) in enumerate(zip(fo, fn)):
        was, now = _stage_no(x.get("stage"), len(a["names"])), _stage_no(y.get("stage"), len(b["names"]))
        if was != now:
            out.append(f"Foam {i + 1} added at stage {was} → {now}")
    return out


def _same(a, b):
    if a in (None, "") and b in (None, ""):
        return True
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a).strip() == str(b).strip()


def record_revision(x, changes, by, t=None):
    """A new design revision of x (call with x saved or about to be): rev + 1 and what changed."""
    x.rev = (x.rev or 0) + 1
    FilterModel3D.objects.filter(pk=x.pk).update(rev=x.rev)
    return FilterRevision.objects.create(model=x, rev=x.rev, t=t or timezone.now(), by=by[:80], changes=changes[:60])


def clean_flat(f):
    """A flat row from the viewer, kept to the batch sheet's columns (text, at most 200 characters each)."""
    from hmi.snapshot import fv_columns
    names = {c["db"] for c in fv_columns()}
    if not isinstance(f, dict):
        return {}
    return {k: (v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)[:200])
            for k, v in f.items() if k in names and v is not None and str(v).strip() != ""}


def _editor(request):
    me, _ = current_person(request)
    if not perms.can(me, EDIT_PERM):
        return None, JsonResponse({"ok": False, "error": "Saving to the 3D part library needs the Quality settings permission. "
                                                         "Log in on the Quality page first."}, status=403)
    return me, None


def _body(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        raise BadRequest("That isn't JSON.")


@json_api
@require_POST
def part_set(request):
    me, denied = _editor(request)
    if denied:
        return denied
    p = _body(request)
    pid = str(p.get("id") or "").strip()[:120]
    data = p.get("data")
    if not pid or not isinstance(data, dict):
        raise BadRequest("A part needs its id and its settings.")
    if len(request.body) > MAX_DOC:
        raise BadRequest("That part is too big to save.")
    data.pop("_meta", None)   # what the viewer was shown beside it (revision, flag), not part of its settings
    d = {"part": str(data.get("part") or pid)[:120], "data": data, "by": me.name}
    old = FilterModel3D.objects.filter(pid=pid).first()
    if "flat" in p:
        d["flat"] = clean_flat(p.get("flat"))
    x, created = FilterModel3D.objects.update_or_create(pid=pid, defaults=d)
    from plant import specs as on_file
    on_file.adopt(x)   # values typed for its part numbers while they had no 3D design move onto it
    rev = None
    if created:
        rev = FilterRevision.objects.create(model=x, rev=0, t=timezone.now(), by=me.name[:80], changes=["Added to the part library"])
    elif "flat" in p and old and old.flat:
        ch = design_changes(old.flat, d["flat"]) + stage_changes(old.data, data)
        if ch:
            rev = record_revision(x, ch, me.name)
    elif old and _design(old.data) != _design(data):   # no flat row to compare: compare the settings themselves
        rev = record_revision(x, ["Settings changed"], me.name)
    return JsonResponse({"ok": True, "v": _version(), **({"rev": {"id": rev.pk, "rev": rev.rev, "changes": rev.changes, "part": x.part}}
                                                          if rev and rev.rev else {})})


def _design(data):
    d = dict(data or {})
    for k in ("_meta", "updated", "db"):
        d.pop(k, None)
    cfg = dict(d.get("config") or {})
    cfg.pop("ui", None)
    d["config"] = cfg
    return json.dumps(d, sort_keys=True, default=str)


@json_api
@require_POST
def part_flag(request):
    """Flag a filter with what needs changing (anyone logged in), or clear the flag (Quality settings)."""
    me, note = current_person(request)
    if not me:
        return JsonResponse({"ok": False, "login": True, "error": note or "Log in to flag a filter."}, status=403)
    p = _body(request)
    x = FilterModel3D.objects.filter(pid=str(p.get("id") or "")[:120]).first() or find(str(p.get("part") or ""))
    if not x:
        raise BadRequest("That filter isn't in the part library.")
    from hmi.engine import Ctx, audit
    if p.get("on"):
        text = str(p.get("note") or "").strip()[:1000]
        if not text:
            raise BadRequest("Say what needs changing.")
        x.flag, x.flag_note, x.flag_by, x.flag_at = True, text, me.name[:80], timezone.now()
        audit(Ctx(user=me), f"3D filter {x.part} flagged: {text}")
    else:
        if not perms.can(me, EDIT_PERM):
            return JsonResponse({"ok": False, "error": "Clearing a flag needs the Quality settings permission (once the change is made)."}, status=403)
        audit(Ctx(user=me), f"3D filter {x.part} flag cleared (was: {x.flag_note})")
        x.flag, x.flag_note, x.flag_by, x.flag_at = False, "", "", None
    FilterModel3D.objects.filter(pk=x.pk).update(flag=x.flag, flag_note=x.flag_note, flag_by=x.flag_by, flag_at=x.flag_at)
    from quality.views import catalog_status
    d = dims(x)
    empty = all(d[k] is None for k in ("pleats", "ph", "olen", "wid"))
    return JsonResponse({"ok": True, "v": _version(), "meta": meta(x),
                         "status": catalog_status(x, (x.data or {}).get("needs") or [], empty)})   # the catalog's status now


@json_api
@require_POST
def rev_note(request):
    """The note on a design revision: why the design changed (Quality settings)."""
    me, denied = _editor(request)
    if denied:
        return denied
    p = _body(request)
    r = FilterRevision.objects.filter(pk=p.get("id")).select_related("model").first()
    if not r:
        raise BadRequest("That revision no longer exists.")
    r.note, r.note_by = str(p.get("note") or "").strip()[:1000], me.name[:80]
    r.save(update_fields=["note", "note_by"])
    return JsonResponse({"ok": True})


@json_api
@require_GET
def revisions(request):
    """A filter's design revisions, newest first."""
    x = FilterModel3D.objects.filter(pid=str(request.GET.get("id") or "")[:120]).first()
    if not x:
        raise BadRequest("That filter isn't in the part library.")
    return JsonResponse({"ok": True, "part": x.part, "rev": x.rev, "revs": [
        {"id": r.pk, "rev": r.rev, "t": int(r.t.timestamp() * 1000), "by": r.by, "changes": r.changes, "note": r.note, "noteBy": r.note_by}
        for r in x.revisions.all()[:200]]})


@json_api
@require_POST
def part_flat(request):
    """Fill in the flat rows of parts saved before the viewer sent them ({rows: {id: row}}); the settings stay as they are."""
    me, denied = _editor(request)
    if denied:
        return denied
    rows = _body(request).get("rows")
    if not isinstance(rows, dict):
        raise BadRequest("Send the rows.")
    n = 0
    for pid, f in list(rows.items())[:2000]:
        n += FilterModel3D.objects.filter(pid=str(pid)[:120]).update(flat=clean_flat(f), updated=timezone.now())
    return JsonResponse({"ok": True, "n": n})


@json_api
@require_POST
def part_delete(request):
    me, denied = _editor(request)
    if denied:
        return denied
    pid = str(_body(request).get("id") or "")[:120]
    FilterModel3D.objects.filter(pid=pid).delete()
    return JsonResponse({"ok": True, "v": _version()})


@json_api
@require_GET
def running(request):
    """The filter a line is making now (or setting up for), for the kiosk's 3D Model page."""
    from hmi.models import ShiftRun
    from plant.models import MO
    sh = ShiftRun.objects.filter(line=str(request.GET.get("line") or ""), active=True).select_related("mo").first()
    mo = sh.mo if sh else None
    setting_up = False
    if not mo and sh and (sh.co or {}).get("newMo"):
        mo, setting_up = MO.objects.filter(pk=sh.co["newMo"]).first(), True
    return JsonResponse({"ok": True, "part": mo.part if mo else "", "mo": mo.floor_number if mo else "", "settingUp": setting_up})


# ---------------------------------------------------------------------------------------------------------------
# Updates from the asset database: Admin › Connector builder › "3D filter data" (one row per part). Each filter is
# kept here; what the database returns replaces the stored values when the filter is opened (at most every
# "re-read drawings" minutes) or on Refresh. What it doesn't return stays as stored.
# ---------------------------------------------------------------------------------------------------------------
def db_ready():
    from hmi import integrations
    from hmi.models import SavedQuery
    return integrations.assets_ready() and SavedQuery.objects.filter(name="filter_3d").exists()


def refresh_from_db(x, ctx=None, force=False):
    """Read one stored filter's row from the asset database ("3D filter data") and keep it with the filter: the
    viewer lays it over the saved settings when it opens the filter (its own batch-sheet rules: mm unless the unit
    column says inches, Side/End B copying A, band heights to offsets). Columns it doesn't return stay as saved.
    Returns a sentence, or None when there's nothing to do (not set up, or read recently)."""
    from django.core.cache import cache
    from django.utils import timezone

    from hmi import engine
    from hmi.snapshot import fv_columns
    if not db_ready():
        return None
    key = "fv-db:" + x.pid
    every = float((engine.settings_obj().settings or {}).get("assetsEvery", 1) or 0)   # Admin › Connections › Pulls every (0: every time)
    if not force and every > 0 and cache.get(key):
        return None
    o = engine._first_row("filter_3d", engine.part_key(x.part), ctx or engine.Ctx())
    if every > 0:
        cache.set(key, 1, int(every * 60))
    known = {c["db"] for c in fv_columns()} | {"uom"}
    row = {k: (v if isinstance(v, (int, float)) else str(v)[:500]) for k, v in (o or {}).items()
           if k in known and v is not None and str(v).strip() != ""}
    data = dict(x.data or {})
    if not [k for k in row if k != "uom"]:
        if data.pop("db", None) is not None:
            x.data = data
            x.save(update_fields=["data", "updated"])
        return f"The asset database has no 3D data for {x.part}."
    db = {"row": row, "t": int(timezone.now().timestamp() * 1000)}
    if (data.get("db") or {}).get("row") != row:
        ch = design_changes({k: v for k, v in ((data.get("db") or {}).get("row") or {}).items() if k != "uom"},
                            {k: v for k, v in row.items() if k != "uom"})
        if ch and (data.get("db") or {}).get("row"):   # the first read isn't a change to the design
            record_revision(x, ch, "asset database")
        data["db"] = db
        x.data = data
        x.save(update_fields=["data", "updated"])
    n = len([k for k in row if k != "uom"])
    return f"{x.part}: {n} setting{'s' if n != 1 else ''} from the asset database."


def _n(v):
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


# The viewer's defaults (fv_app.html BAND_DEFAULT, FOAM_DEFAULT, WHERE, YES/NO), for laying the asset
# database's row over a saved design as the viewer does (window.__fvMerge).
_BAND_DEF = {"sb": 30, "bt": 1.5, "ob": 1, "ot": 1}
_FOAM_DEF = {"where": "all", "w": 10, "t": 6}
_WHERE = {"all": "all around (sides + ends)", "side0": "side a (front)", "side1": "side b (back)", "end0": "end a (right)", "end1": "end b (left)"}
_YES, _NO = ("y", "yes", "true", "1", "x", "on"), ("n", "no", "false", "0", "off")


def resolved(x):
    """A library filter's design as the 3D viewer shows it: its saved settings with the asset database's row laid
    over them by the viewer's rules (window.__fvMerge in fv_app.html), for the settings the sizes are built from:
    pleats, pitch, media width, pleat height, side and end bands, foam. A setting the row supplies is a real value,
    so it's no longer "needs review". Without a row: the saved settings as they are. Returns the data dict."""
    import copy
    data = x.data or {}
    row = (data.get("db") or {}).get("row") or {}
    if not row:
        return data
    from hmi.snapshot import fv_columns
    d = copy.deepcopy(data)
    cfg = d.setdefault("config", {})
    cfg["P"] = dict(cfg.get("P") or {})   # no defaults: a missing setting stays unknown (dims)
    ui = cfg.setdefault("ui", {})
    groups = cfg.setdefault("groups", {})
    for g in ("side", "end"):
        bs = [{**_BAND_DEF, **b} for b in ((groups.setdefault(g, {})).get("bands") or []) if isinstance(b, dict)]
        while len(bs) < 2:
            bs.append(dict(bs[0] if bs else _BAND_DEF))
        groups[g]["bands"] = bs
    foams = cfg.setdefault("foams", [])
    inch = str(row.get("uom") or "").strip().lower() in ("in", "inch", "inches", '"', "″")
    needs, heights, set_bands = set(d.get("needs") or []), {}, {"side": False, "end": False}

    def parse(c, raw):
        t = str(raw).strip()
        if c["type"] in ("num", "int"):
            v = _n(t.replace(",", "."))
            if v is None:
                return None
            v = round(v) if c["type"] == "int" else v
            return round(v * 25.4, 3) if inch and "(mm)" in c["h"] else v
        if c["type"] == "bool":
            return True if t.lower() in _YES else False if t.lower() in _NO else None
        if c["type"] == "enum" and c["key"].endswith(".where"):
            return next((k for k, lbl in _WHERE.items() if t.lower() in (k, lbl)), None)
        return None
    for c in fv_columns():
        key, raw = c.get("key") or "", row.get(c["db"])
        if raw is None or str(raw).strip() == "" or c.get("group") == "Review":
            continue
        parts = key.split(".")
        if not (key in ("P.pc", "P.pp", "P.mw", "P.ph", "ui.side_c_on", "ui.end_c_on")
                or (parts[0] == "band" and len(parts) == 4 and parts[3] in ("sb", "bt", "ob", "ot"))
                or (parts[0] == "foam" and len(parts) == 3 and parts[2] in ("where", "t"))):
            continue   # the rest doesn't change the sizes
        v = parse(c, raw)
        if v is None:
            continue
        if parts[0] == "P":
            cfg["P"][parts[1]] = v
        elif parts[0] == "ui":
            ui[parts[1]] = v
        elif parts[0] == "band":
            g, i, k = parts[1], int(parts[2]), parts[3]
            set_bands[g] = True
            if k == "sb":
                heights[(g, i)] = v   # a height sets the top offset (the viewer's _h)
            else:
                groups[g]["bands"][i][k] = v
        else:
            n = int(parts[1])
            while len(foams) <= n:
                foams.append({**_FOAM_DEF, "where": ""})
            foams[n][parts[2]] = v
        needs.discard(key)
    for g in ("side", "end"):
        bs = groups[g]["bands"]
        if not set_bands[g] and ui.get(g + "_c_sym") is not False:
            bs[1] = dict(bs[0])
        if (g, 0) in heights:
            heights.setdefault((g, 1), heights[(g, 0)])
        ph = _n(cfg["P"].get("ph"))
        for i, b in enumerate(bs):
            if ph is None:
                continue
            if (g, i) in heights:
                b["ot"] = round(heights[(g, i)] - ph - b["ob"], 2)
            b["sb"] = round(ph + b["ob"] + b["ot"], 2)
    cfg["foams"] = [f for f in foams if isinstance(f, dict) and f.get("where")]
    d["needs"] = sorted(needs)
    return d


# What a filter can have switched on or off in its design, for screens and QC checks to leave out what it hasn't got.
FEATURES = [("side", "Side bands"), ("end", "End bands"), ("tab", "Pull tab"), ("glue", "Glue beads"), ("ink", "Inkjet"), ("foam", "Foam"),
            ("score", "Scoring"), ("fold", "Fold-over")]
_SWITCHES = {"ui.side_c_on": "side", "ui.end_c_on": "end", "ui.c_tab": "tab", "ui.c_glue": "glue", "ui.c_ink": "ink"}
_GROUP_OF = {"Pull tab": "tab", "Glue beads": "glue", "Inkjet": "ink"}
_INFO_OF = {"info.sband": "side", "info.eband": "end", "info.foam": "foam"}


def feature_label(key):
    """The feature a design setting belongs to, as people name it ("band.end.0.sb" → "End bands"); "" when it belongs
    to none, so every filter has it."""
    from hmi.snapshot import fv_columns
    bits = str(key or "").split(".")
    if bits[0] == "band":
        f = "score" if bits[3] in ("fx", "fa", "ends") else "fold" if bits[3] in ("ol", "oa", "fends") else bits[1]
    elif bits[0] == "foam":
        f = "foam"
    else:
        f = key if key == "side" else _GROUP_OF.get(next((c["group"] for c in fv_columns() if c.get("key") == key), ""))
    return dict(FEATURES).get(f, "")


def feature_state(x):
    """({feature: True on / False off / None not known}, {settings that belong to something switched off}) for a library
    filter; the settings are batch-sheet keys (band.end.0.sb, P.tf…), the switches that are off included. A switch is
    read from the asset database's row, else the saved design, else its flat row (the order the viewer lays them). One
    never saved, or still flagged "needs review", is not known: nothing is left out because of it."""
    from hmi.snapshot import fv_columns
    from instructions.formula import _at
    data = resolved(x)
    row, flat, needs = (data.get("db") or {}).get("row") or {}, x.flat or {}, set(data.get("needs") or [])
    cols = {c["key"]: c for c in fv_columns() if c.get("key")}

    def raw(key):
        got = (row.get(cols[key]["db"]), _at(data, key), flat.get(cols[key]["db"]))
        return next((v for v in got if v is not None and str(v).strip() != ""), None)

    def on(key):
        v = None if key in needs else raw(key)
        if v is None or isinstance(v, (bool, int, float)):
            return None if v is None else bool(v)
        return True if str(v).strip().lower() in _YES else False if str(v).strip().lower() in _NO else None

    def any_of(vals):
        return True if True in vals else None if None in vals else False
    st = {f: on(key) for key, f in _SWITCHES.items()}
    sub = {}   # each band's own switches: a band that isn't there has neither
    for g in ("side", "end"):
        for i in (0, 1):
            for k in ("scored", "fold") if g == "end" else ("scored",):
                key = f"band.{g}.{i}.{k}"
                sub[key] = False if st[g] is False else on(key)
    placed = {}   # a foam strip is there when it says where it goes
    for n in range(4):
        key = f"foam.{n}.where"
        placed[n] = None if key in needs or "foams" not in (data.get("config") or {}) else raw(key) is not None
    st["score"] = any_of([v for k, v in sub.items() if k.endswith("scored")])
    st["fold"] = any_of([v for k, v in sub.items() if k.endswith("fold")])
    st["foam"] = any_of(list(placed.values()))

    def is_off(key, c):
        bits = key.split(".")
        if key in _SWITCHES or key in _INFO_OF:
            return st[_SWITCHES.get(key) or _INFO_OF[key]] is False
        if bits[0] == "foam":
            return placed.get(int(bits[1])) is False
        if bits[0] == "band":
            sw = "scored" if bits[3] in ("scored", "fx", "fa", "ends") else "fold" if bits[3] in ("fold", "ol", "oa", "fends") else ""
            return st[bits[1]] is False or bool(sw) and sub.get(f"band.{bits[1]}.{bits[2]}.{sw}") is False
        return st.get(_GROUP_OF.get(c.get("group"))) is False
    return st, {key for key, c in cols.items() if is_off(key, c)}


# The parts of a filter that are added at a production stage, as the viewer's "Production stages" section lists them
# (STAGE_ELEMENTS in fv_app.html), and the stage each is added at when a filter doesn't say.
STAGE_ELEMENTS = [("side", "Side bands"), ("sflap", "Side band score flaps"), ("end", "End bands"),
                  ("efold", "End band fold-overs"), ("eflap", "End band score flaps"), ("tab", "Pull tab"),
                  ("glue", "Glue beads"), ("ink", "Inkjet")]
STAGE_DEFAULT = {"names": ["Stage 1", "Stage 2"],
                 "a": {"side": 1, "sflap": 1, "end": 2, "efold": 2, "eflap": 2, "tab": 2, "glue": 2, "ink": 1}}


def _stage_no(v, count):
    """A stage number as saved, kept inside 1..count (anything unreadable is stage 1), as the viewer keeps it."""
    n = _n(v)
    return min(count, max(1, int(n + 0.5))) if n else 1


def stages(cfg):
    """A filter's production stages, {"names": [...], "a": {element: stage number}}, from its saved design
    (config.stages), read the way the viewer reads them (normStages in fv_app.html): a filter saved with no stages,
    or with the old single "Stage 1" that had everything at stage 1, has the default (side bands and inkjet at
    Stage 1; end bands, pull tab and glue beads at Stage 2); names left blank are dropped; a stage number outside
    the list is brought inside it."""
    st = (cfg or {}).get("stages")
    st = st if isinstance(st, dict) else {}
    raw = [str(n) for n in (st.get("names") or []) if isinstance(n, (str, int, float))]
    a = st.get("a") if isinstance(st.get("a"), dict) else {}
    named = [n for n in raw if n.strip()]
    old_single = (not named or (len(raw) == 1 and raw[0].strip() == "Stage 1")) and all(not v or _n(v) == 1 for v in a.values())
    if not st or old_single:
        return {"names": list(STAGE_DEFAULT["names"]), "a": dict(STAGE_DEFAULT["a"])}
    names = named or list(STAGE_DEFAULT["names"])
    return {"names": names, "a": {k: _stage_no(a.get(k, STAGE_DEFAULT["a"][k]), len(names)) for k, _ in STAGE_ELEMENTS}}


def _built(cfg, stage):
    """What gives the filter its size at a stage (None: the finished filter): (side bands on, end bands on, the foam
    strips on as [(its place in the filter's list, the strip)]). A part is on from the stage it is added at; a foam
    strip with no stage is added at stage 1."""
    ui = cfg.get("ui") or {}
    foams = [(i, f) for i, f in enumerate(cfg.get("foams") or []) if isinstance(f, dict)]
    side_on, end_on = ui.get("side_c_on") is not False, bool(ui.get("end_c_on"))
    if stage is None:
        return side_on, end_on, foams
    st = stages(cfg)
    count = len(st["names"])
    return (side_on and st["a"]["side"] <= stage, end_on and st["a"]["end"] <= stage,
            [(i, f) for i, f in foams if _stage_no(f.get("stage"), count) <= stage])


def dims(x, stage=None):
    """A library filter's size in mm, worked out as the viewer works it out (dimsOf in fv_app.html): pack length
    (pleats × pitch), overall length (plus end bands and foam), width (media width plus side bands and foam),
    height, pleat height, pleats and side band height. A value is None when anything it's built from wasn't
    entered: missing from the filter, or still flagged in the viewer's "needs review" list (a default, not a
    real value). The asset database's row, when the filter has one, is laid over it as the viewer does (resolved).
    `stage`: one of the filter's production stages (1, 2, …: stages()) gives the size as the filter leaves that
    stage, with only the bands and foam added by then; None is the finished filter."""
    data = resolved(x)   # with the asset database's row laid over it, as the viewer shows it
    cfg = data.get("config") or {}
    P = cfg.get("P") or {}
    needs = set(data.get("needs") or [])
    side_on, end_on, foams = _built(cfg, stage)

    def bands(g):
        bb = list(((cfg.get("groups") or {}).get(g) or {}).get("bands") or [])[:2]
        return bb + [{}] * (2 - len(bb))
    SB, EB = bands("side"), bands("end")
    foam_ok = not any(f"foam.{i}.t" in needs for i, _ in foams)

    def fT(w):
        ts = [(_n(f.get("t")) or 0) for _, f in foams if f.get("where") in ("all", w)]
        return max([0] + ts)

    def ok(*keys):
        return not (needs & set(keys))

    def val(d, k, key):
        return _n(d.get(k)) if ok(key) else None

    pc, pp, mw, ph = val(P, "pc", "P.pc"), val(P, "pp", "P.pp"), val(P, "mw", "P.mw"), val(P, "ph", "P.ph")
    out = {"pleats": pc, "ph": ph, "len": None, "olen": None, "wid": None, "hgt": None,
           "sb": val(SB[0], "sb", "band.side.0.sb") if side_on else None, "side_on": side_on, "end_on": end_on}
    if pc is not None and pp is not None:
        L = pc * pp
        out["len"] = L
        ebt = [val(EB[i], "bt", f"band.end.{i}.bt") for i in (0, 1)] if end_on else [0, 0]
        if None not in ebt and foam_ok:
            out["olen"] = L + sum(ebt) + fT("end0") + fT("end1")
    if mw is not None:
        sbt = [val(SB[i], "bt", f"band.side.{i}.bt") for i in (0, 1)] if side_on else [0, 0]
        if None not in sbt and foam_ok:
            out["wid"] = mw + sum(sbt) + fT("side0") + fT("side1")
    if ph is not None:
        act = [(g, i, b) for g, bb, on in (("side", SB, side_on), ("end", EB, end_on)) if on for i, b in enumerate(bb)]
        offs = [(val(b, "ot", f"band.{g}.{i}.ot"), val(b, "ob", f"band.{g}.{i}.ob")) for g, i, b in act]
        if all(o is not None for pair in offs for o in pair):
            out["hgt"] = max([ph] + [ph + ot for ot, _ in offs]) - min([0] + [-ob for _, ob in offs])
    return out



def stage_sizes(x):
    """The filter's size as it leaves each stage before its last, for the stages where that differs from the finished
    filter: [(stage number, stage name, dims(x, stage), same)]. `same`: the sizes ("olen", "wid", "sb", "hgt") built
    from exactly the same bands and foam as on the finished filter, so the finished filter's value is this stage's
    too. The last stage is the finished filter and isn't listed."""
    cfg = resolved(x).get("config") or {}
    st = stages(cfg)
    side_f, end_f, foams_f = _built(cfg, None)

    def on(foams, faces):
        return sorted(i for i, f in foams if f.get("where") in faces)
    out = []
    for n in range(1, len(st["names"])):
        side, end, foams = _built(cfg, n)
        same = set()
        if end == end_f and on(foams, ("all", "end0", "end1")) == on(foams_f, ("all", "end0", "end1")):
            same.add("olen")
        if side == side_f and on(foams, ("all", "side0", "side1")) == on(foams_f, ("all", "side0", "side1")):
            same.add("wid")
        if side == side_f:
            same.add("sb")
        if side == side_f and end == end_f:
            same.add("hgt")
        if len(same) < 4:
            out.append((n, st["names"][n - 1], dims(x, n), same))
    return out


_TOL_NUM = r"(\d+(?:\.\d+)?|\.\d+)"


def parse_tol(text):
    """A tolerance as typed on the filter information sheet, as (under, over) in mm, or None if it can't be read:
    "+1 / -2 mm" → (2, 1), "±0.5 mm" (or "+/-0.5", "+-0.5") → (0.5, 0.5), "1 mm" → (1, 1), "+0.04 / -0.06 in"
    → in mm. A number with no unit is mm, as everything on the sheet is."""
    import re
    s = str(text or "").strip().lower().replace("−", "-").replace("–", "-").replace(",", ".")
    if not s:
        return None
    units = set(re.findall(r'mm|cm|inches|inch|in\b|"', s))
    units = {"in" if u in ("inches", "inch", '"') else u for u in units}
    if len(units) > 1:   # mm and inches in one tolerance: can't tell which is meant
        return None
    unit = {"in": 25.4, "cm": 10.0}.get(next(iter(units), "mm"), 1.0)
    body = re.sub(r'mm|cm|inches|inch|in\b|"', "", s).strip()
    m = re.fullmatch(rf"(?:±|\+\s*/\s*-|\+-|-\s*/\s*\+)\s*{_TOL_NUM}", body)
    if m:
        v = float(m.group(1)) * unit
        return v, v
    m = re.fullmatch(_TOL_NUM, body)
    if m:
        v = float(m.group(1)) * unit
        return v, v
    plus = re.search(rf"\+\s*{_TOL_NUM}", body)
    minus = re.search(rf"-\s*{_TOL_NUM}", body)
    rest = re.sub(rf"[+-]\s*{_TOL_NUM}|/|\s", "", body)
    if plus and minus and not rest:
        return float(minus.group(1)) * unit, float(plus.group(1)) * unit
    return None


SHEET_TOLS = {"len": "tol_len", "wid": "tol_wid", "ph": "tol_ph"}


def sheet_tols(x):
    """The filter's tolerances from its information sheet: {spec: {"minus", "plus"}} in inches, for each one that's
    filled in and readable (the others fall back to Quality › Tolerances)."""
    info = (x.data or {}).get("info") or {}
    out = {}
    for spec, k in SHEET_TOLS.items():
        t = parse_tol(info.get(k))
        if t:
            out[spec] = {"minus": round(t[0] / 25.4, 5), "plus": round(t[1] / 25.4, 5)}
    return out


def find(part):
    """The stored filter (with a 3D design) a part number means: by its customer / OE numbers, then its base number
    when only one filter has it, then its part name (plant/specs.py has the rule). None when there is none, or the
    number is a base number several filters share."""
    from plant import specs as on_file
    return on_file.find(part) if str(part or "").strip() else None


@json_api
@require_POST
def refresh(request):
    """Before a filter opens: bring it up to date from the asset database (when that's set up), and say which filter
    the number means and which of the filter's production stages to show (`stage`: None is the finished filter):
    on a machine's screen (`at`, or the `line` being followed) the stage that machine works on, else the stage the
    number itself names (1MG4062 → stage 1)."""
    from hmi import engine
    p = _body(request)
    from plant import specs as on_file
    x = find(p.get("part"))
    if not x:   # (a base number several filters share: say which, so nobody guesses)
        same = [{"id": y.pid, "label": on_file.label(y), "media": str(((y.data or {}).get("info") or {}).get("mtype") or "")}
                for y in on_file.shared(p.get("part"))]
        return JsonResponse({"ok": True, "msg": "", "shared": same})
    who = {"id": x.pid, "label": on_file.label(x)}   # the viewer opens this filter, whatever number it was asked by
    from plant.util import viewer_stage
    m = engine.line_of(str(p.get("at") or p.get("line") or ""))   # on a machine's screen: the filter as it leaves that stage
    from plant.mofamily import stage_of   # (no machine: the stage the number asked for names, 1MG4062 → Stage 1)
    who["stage"] = viewer_stage(m.stage if m else stage_of(p.get("part")), len(stages(resolved(x).get("config") or {})["names"]))
    try:
        msg = refresh_from_db(x, engine.Ctx(line=str(p.get("line") or "")), force=bool(p.get("force")))
    except Exception as e:  # noqa: BLE001 - the stored filter still opens
        return JsonResponse({"ok": True, "msg": f"The asset database couldn't be read ({e}); showing the stored filter.", **who})
    return JsonResponse({"ok": True, "msg": msg or "", "v": _version(), **who})


@require_POST
def refresh_all(request):
    """Quality › 3D viewer › Refresh from the asset database: every stored filter, now."""
    from urllib.parse import urlencode

    from django.http import HttpResponseRedirect

    from hmi import engine
    me, _ = current_person(request)
    if not perms.can(me, EDIT_PERM):
        msg = "Refreshing the 3D library needs the Quality settings permission."
    elif not db_ready():
        msg = ("Nothing to refresh from: set up \"3D filter data\" in Admin › Connector builder (asset database) first. "
               "Until then each filter is kept as saved here.")
    else:
        n = bad = 0
        for x in FilterModel3D.designs.all():
            try:
                if refresh_from_db(x, engine.Ctx(user=me), force=True):
                    n += 1
            except Exception:  # noqa: BLE001
                bad += 1
        engine.audit(engine.Ctx(user=me), f"Refreshed the 3D filter library from the asset database ({n} read)")
        msg = f"Read {n} filter{'s' if n != 1 else ''} from the asset database." + (f" {bad} couldn't be read." if bad else "")
    return HttpResponseRedirect("/quality/?" + urlencode({"tab": "viewer", "msg": msg}))
