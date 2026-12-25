"""A filter's specs: what QC checks, the kiosk, Reports and the Scheduler read about a part (plant.util.part_spec).

Everything about a filter lives on the filter in the Filter catalog / 3D library (FilterModel3D):
- its 3D design (`data`, written by the 3D viewer): pleats, sizes, materials, its information sheet (recipe, screw
  and helix numbers, tolerances, drawing rev and link);
- `spec`, the values that aren't part of the design, kept by the server (the viewer never writes it):
    typed     {pleats, len, wid, ph, sb}: sizes typed by a person, in inches (used where the design has no value)
    db        the sizes (and media, added measurements) as the asset database has them, when Admin › Part data
              reads dimensions from there: they come before what was typed
    tol       the filter's old single Tol ± (inches): the last fallback in hmi/qc.tol_for; no editor any more
    media     media typed by a person (else the information sheet's media type; mediaOld: what the old Parts &
              specs row had, used only while the sheet has no media type)
    rev, url  the drawing's rev and link as the asset database's Drawing file has them (else the sheet's rows
              Drawing rev and Drawing link)
    extra     {x…: inches}: measurements added in Quality › Tolerances
    speed, speedBy, plan   the Speed goal and planning rates set in the Filter catalog
    noDesign  True: a part on file with no 3D design yet (Filter catalog › No 3D design yet)

Which filter a part number means (find, get), in order; 1MG… and 2MG… share MG… (part_key):
  1. a customer / OE number on a filter's information sheet (what MOs run);
  2. a filter's base number (information sheet), when exactly one filter has it;
  3. a filter's part name in the library (a label such as "AQ1241-Particulate"; kept so older links still open).
A base number shared by several filters (the Particulate and HEPA versions of one AQ number) means none of them:
`shared()` lists them, and nothing is picked by guessing. A filter with a 3D design comes before a part with none.

Sizes are in inches. Missing is None: never a default. Where a size comes from, in order: the 3D design (or the
asset database's copy when dimensions are read from there), then what was typed.
"""
import re

from .models import FilterModel3D, part_key

SIZES = ("pleats", "len", "wid", "ph", "sb")
_CACHE = {"sig": None, "all": {}, "shared": {}}


def from_library():
    """Filter dimensions come from the 3D design (the default), not the asset database (Admin › Part data)."""
    from .models import PlantSettings
    return (PlantSettings.load().settings.get("specsFrom") or "3d") == "3d"


def customers(x):
    """A filter's customer / OE numbers as keys (what MOs run), in the order typed."""
    out = []
    for k in re.split(r"[,;\n]+", str(((x.data or {}).get("info") or {}).get("cust") or "")):
        k = part_key(k)
        if k and k not in out:
            out.append(k)
    return out


def base(x):
    """A filter's base number as a key ("" when its information sheet has none)."""
    return part_key(((x.data or {}).get("info") or {}).get("base"))


def numbers(x):
    """The keys a filter is its own under: its customer / OE numbers first, then its part name in the library. (Its
    base number is looked up too, but may be shared with other filters: see the module's rule.)"""
    out = customers(x)
    k = part_key(x.part)
    if k and k not in out:
        out.append(k)
    return out


def label(x):
    """How screens name a filter: the number MOs run it under (its first customer / OE number), else its base
    number, else its part name."""
    info = (x.data or {}).get("info") or {}
    c = [t.strip() for t in re.split(r"[,;\n]+", str(info.get("cust") or "")) if t.strip()]
    return (c[0] if c else str(info.get("base") or "").strip() or x.part or "").upper()


def _design_sizes(x):
    """(the finished filter's dims, its stage names, viewer.stage_sizes) for a filter with a 3D design, worked out once
    per filter object: a filter is known by several numbers and each gets its own Spec."""
    from quality import viewer
    got = getattr(x, "_design_sizes", None)
    if got is None:
        got = x._design_sizes = (viewer.dims(x), list(viewer.stages(viewer.resolved(x).get("config") or {})["names"]),
                                 viewer.stage_sizes(x))
    return got


class Spec:
    """One filter's specs, with the names the old Parts & specs row had."""

    def __init__(self, x, key, lib):
        from quality import viewer
        sp = x.spec or {}
        info = (x.data or {}).get("info") or {}
        typed, db = sp.get("typed") or {}, {}
        if sp.get("noDesign") and lib:
            have = {}
        elif lib:
            d = _design_sizes(x)[0]
            got = {"pleats": d["pleats"], "len": d["olen"], "wid": d["wid"], "ph": d["ph"], "sb": d["sb"]}
            have = {f: (round(v, 0) if f == "pleats" else round(v / 25.4, 4)) for f, v in got.items() if v is not None}
        else:   # dimensions read from the asset database: its copy on the filter
            db = sp.get("db") or {}
            have = {f: db[f] for f in SIZES if db.get(f) is not None}
        self.x, self.key = x, key
        for f in SIZES:
            setattr(self, f, have.get(f, typed.get(f)))
        if not sp.get("noDesign") and not _design_sizes(x)[0]["side_on"]:
            self.sb, typed = None, {k: v for k, v in typed.items() if k != "sb"}   # side bands are switched off in its design
        self.hand = sorted(f for f in SIZES if f not in have and typed.get(f) is not None)
        self.tol = sp.get("tol")
        self.media = str((db.get("media") or sp.get("media") or sp.get("mediaOld")) if not lib else
                         (sp.get("media") or info.get("mtype") or sp.get("mediaOld")) or "").strip()[:80]
        self.rev = str(sp.get("rev") or info.get("drev") or "").strip()[:20]
        self.drawing_url = str(sp.get("url") or info.get("drawing") or "").strip()
        self.extra = {k: v for k, v in {**(sp.get("extra") or {}), **db}.items() if isinstance(k, str) and k.startswith("x")}
        self.speed = sp.get("speed")
        self.speed_by = dict(sp.get("speedBy") or {})
        self.plan = dict(sp.get("plan") or {})
        self.sheet_tol = {} if sp.get("noDesign") else viewer.sheet_tols(x)
        self.no_design = bool(sp.get("noDesign"))
        # the sizes as the filter leaves each production stage before its last (3D viewer › Production stages), where
        # they differ from the finished filter's: only worked out from a 3D design. A size the design can't work out
        # at a stage is the finished filter's when the same bands and foam make it there, else not on file (None): a
        # size typed by hand is the finished filter's and is never used for an earlier stage that isn't built the same.
        self.stage_names, self.by_stage = [], {}
        if not sp.get("noDesign"):
            self.stage_names = list(_design_sizes(x)[1])
        if lib and not sp.get("noDesign"):
            for n, name, d, same in _design_sizes(x)[2]:
                at = {}
                for f, k in (("len", "olen"), ("wid", "wid"), ("sb", "sb")):
                    at[f] = round(d[k] / 25.4, 4) if d[k] is not None else (getattr(self, f) if k in same else None)
                at["mm"] = {k: d[k] for k in ("olen", "len", "wid", "hgt") if d[k] is not None}
                self.by_stage[str(n)] = {"name": name, **at}

    def as_dict(self):
        return {**self.extra, "key": self.key, "pleats": self.pleats, "speed": self.speed, "len": self.len, "wid": self.wid,
                "ph": self.ph, "sb": self.sb, "tol": self.tol, "rev": self.rev, "media": self.media, "url": self.drawing_url,
                "sheetTol": self.sheet_tol, "speedBy": dict(self.speed_by), "stages": list(self.stage_names),
                "byStage": {n: dict(v) for n, v in self.by_stage.items()}}


def _sig():
    from django.db.models import Count, Max
    a = FilterModel3D.objects.aggregate(n=Count("id"), t=Max("updated"))
    return a["n"], a["t"], from_library()


def _build():
    sig = _sig()
    if _CACHE["sig"] != sig:
        lib, out, shared = sig[2], {}, {}
        every = sorted(FilterModel3D.objects.order_by(), key=lambda x: (bool((x.spec or {}).get("noDesign")), x.part))
        for keys in (customers, lambda x: [part_key(x.part)] + ([] if (x.spec or {}).get("noDesign") else [part_key(x.pid)])):   # customer numbers first, part names (and the library's id for it) last (step 3)
            for x in every:
                for k in keys(x):
                    if k and k not in out:
                        out[k] = Spec(x, k, lib)
            if keys is customers:   # step 2: a base number, when exactly one filter has it
                by_base = {}
                for x in every:
                    if base(x) and not (x.spec or {}).get("noDesign"):
                        by_base.setdefault(base(x), []).append(x)
                for k, xs in by_base.items():
                    if k in out:
                        continue
                    if len(xs) == 1:
                        out[k] = Spec(xs[0], k, lib)
                    else:
                        shared[k] = xs
        for k in shared:   # a part name equal to a shared base number doesn't settle it either
            out.pop(k, None)
        _CACHE.update(sig=sig, all=out, shared=shared)
    return _CACHE


def all():   # noqa: A001 - specs.all() reads like PartSpec.objects.all() did
    """{key: Spec} for every key that means one filter. Worked out once per change to the library (any filter saved)."""
    return _build()["all"]


def shared(item):
    """The filters that share this base number ([] when it isn't a shared one): none is picked for it."""
    return list(_build().get("shared", {}).get(part_key(item), []))


def shared_all():
    """{base number: [filters]} for every base number several filters share."""
    return _build()["shared"]


def find(item):
    """The filter with a 3D design that a part number means (None: none, or a base number several share)."""
    s = get(item)
    return s.x if s and not s.no_design else None


def get(item):
    """The Spec for a part number (None: not on file)."""
    return all().get(part_key(item))


def exists(item):
    return part_key(item) in all()


def dicts():
    """{key: as_dict()} for every part: what part_spec() and the kiosk screens take. Built once per change to the
    library; read it, don't change it (part_spec copies the one it returns)."""
    c = _build()
    if c.get("dicts_sig") != c["sig"]:
        c.update(dicts={k: s.as_dict() for k, s in c["all"].items()}, dicts_sig=c["sig"])
    return c["dicts"]


def pid_for(key):
    """The library id of a part's entry while it has no 3D design: never the id the viewer gives a filter of that
    number, so adding the design makes its own entry and takes these values over (adopt)."""
    return ("NODESIGN:" + re.sub(r"[^A-Z0-9_\-.~:@+]+", "-", str(key or "").strip().upper()))[:120]


def ensure(item, by=""):
    """The filter a part's specs are kept on: the one it already answers to, else a new entry with no 3D design yet."""
    s = get(item)
    if s:
        return s.x
    key = part_key(item)
    x, _ = FilterModel3D.objects.get_or_create(pid=pid_for(key), defaults={"part": key, "data": {"part": key, "info": {"part": key}},
                                                                             "spec": {"noDesign": True}, "by": by[:80]})
    return x


def save(x, **changes):
    """Set values in a filter's `spec` (None or "" removes one). `typed` and `db` take {size: value} and merge."""
    sp = dict(x.spec or {})
    for k, v in changes.items():
        if k in ("typed", "db", "extra"):
            cur = dict(sp.get(k) or {})
            for f, val in (v or {}).items():
                if val is None or val == "":
                    cur.pop(f, None)
                else:
                    cur[f] = val
            v = cur
        if v in (None, "", {}) or v is False:
            sp.pop(k, None)
        else:
            sp[k] = v
    x.spec = sp
    x.save(update_fields=["spec", "updated"])   # (updated: every cache keyed on the library sees the change)
    return x


def put(item, by="", **vals):
    """Write a part's values as typed by a person, making its entry when it has none (imports, the demo, tests).
    Sizes go to `typed`; tol, rev, media, url (drawing_url), extra, speed, speedBy and plan to their own places."""
    x = ensure(item, by)
    ch = {"typed": {f: vals.pop(f) for f in SIZES if f in vals}}
    if "drawing_url" in vals:
        vals["url"] = vals.pop("drawing_url")
    vals.pop("hand", None)
    ch.update(vals)
    return save(x, **ch)


def adopt(x):
    """A filter that now has a 3D design takes over the values kept for its part numbers while they had none: its own
    entry stops being "no design", and any other no-design entry for one of its numbers is merged in (a value the
    filter already has stays) and removed."""
    sp = dict(x.spec or {})
    was = bool(sp.pop("noDesign", None))
    mine = set(numbers(x))
    gone = []
    for y in FilterModel3D.objects.filter(spec__noDesign=True).exclude(pk=x.pk):
        if part_key(y.part) not in mine:
            continue
        for k, v in (y.spec or {}).items():
            if k == "noDesign":
                continue
            if isinstance(v, dict):
                sp[k] = {**v, **(sp.get(k) or {})}
            elif k not in sp:
                sp[k] = v
        gone.append(y.pk)
    if was or gone:
        x.spec = sp
        x.save(update_fields=["spec", "updated"])
        FilterModel3D.objects.filter(pk__in=gone).delete()
    return bool(was or gone)


def remove(item):
    """Take a part with no 3D design off file. A filter with a design stays (delete it in the 3D viewer)."""
    s = get(item)
    if s and s.no_design:
        s.x.delete()
        return True
    return False
