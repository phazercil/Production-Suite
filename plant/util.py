"""Shared helpers: time conversions, shift windows, cost sheet lookups and part specs.

Times cross the API as epoch milliseconds so the browser can do arithmetic on them directly.
"""
from datetime import datetime, timedelta

from django.utils import timezone

from .models import CostItem, Shift, part_key

MIN = 60_000
HOUR = 3_600_000
DAY = 86_400_000


def now():
    return timezone.now()


def strf(d, fmt):
    """strftime that also takes %-d, %-m, %-I and %-H (no leading zero) on every server: those codes are glibc-only,
    and Windows' Python refuses them."""
    for code, val in (("%-d", lambda: str(d.day)), ("%-m", lambda: str(d.month)), ("%-I", lambda: str(int(d.strftime("%I")))),
                      ("%-H", lambda: str(d.hour))):
        if code in fmt:
            fmt = fmt.replace(code, val().replace("%", "%%"))
    return d.strftime(fmt)


def ms(dt):
    return int(dt.timestamp() * 1000) if dt else None


def from_ms(v):
    if v in (None, ""):
        return None
    return datetime.fromtimestamp(int(v) / 1000, tz=timezone.get_current_timezone())


def local(dt):
    return timezone.localtime(dt)


def hm(s):
    try:
        h, m = str(s or "0:0").split(":")[:2]
        return int(h) * 60 + int(m)
    except ValueError:
        return 0


def sod_ms(t):
    """Local midnight at or before t (ms)."""
    d = local(from_ms(t)).replace(hour=0, minute=0, second=0, microsecond=0)
    return ms(d)


def add_days_ms(t, n):
    d = local(from_ms(t))
    nd = (d.replace(tzinfo=None) + timedelta(days=n))
    return ms(timezone.make_aware(nd))


def at_local_minutes(day_ms, minutes):
    """Local wall-clock time `minutes` after midnight of the day starting at day_ms (handles DST)."""
    d = local(from_ms(day_ms)).replace(tzinfo=None) + timedelta(minutes=minutes)
    return ms(timezone.make_aware(d))


def at_wall(day, minutes):
    """The local wall-clock time `minutes` after midnight on `day` (a date), as an aware datetime. Adding the minutes
    before making it aware keeps 6:00 at 6:00 across a daylight-saving change (after midnight + 6 h it would be 5:00
    or 7:00 that day). Minutes past 24 h land on the next days, also by the clock."""
    from datetime import datetime, timedelta

    from django.utils import timezone
    return timezone.make_aware(datetime(day.year, day.month, day.day) + timedelta(minutes=minutes))


def iso_date(t_ms):
    return local(from_ms(t_ms)).date().isoformat()


def extra_breaks(start, end):
    """Extra breaks (Admin-scheduled) between two aware datetimes: [{id, s, e, label, machines: set of ids or None}]."""
    from datetime import timedelta

    from django.db.models import Q

    from .models import ExtraBreak
    a, b = local(start).date(), local(end).date()
    a0 = a - timedelta(days=1)   # a break late in a shift that started yesterday
    out = []
    for x in ExtraBreak.objects.filter(day__lte=b).filter(Q(until__gte=a0) | Q(until__isnull=True, day__gte=a0)).prefetch_related("machines"):
        ids = {m.pk for m in x.machines.all()} or None
        d = max(x.day, a0)
        while d <= min(x.last_day, b):
            s = at_wall(d, hm(x.start))
            e = at_wall(d, hm(x.start) + x.minutes)
            if s < end and e > start and not (x.cancelled_at and s >= x.cancelled_at):   # (a cancelled break's earlier times stay)
                out.append({"id": x.pk, "s": s, "e": e, "label": x.label or "Break", "machines": ids, "by": x.by})
            d += timedelta(days=1)
    try:   # maintenance windows (Maintenance › Windows): planned time on their machine, like a break
        from maintenance.cmms import windows
        out += windows(start, end)
    except Exception:  # noqa: BLE001 - (before the maintenance tables exist)
        pass
    return sorted(out, key=lambda w: w["s"])


def is_lunch(label):
    return "lunch" in str(label or "").lower()


def shift_list():
    return list(Shift.objects.prefetch_related("breaks").all())


def shift_windows(day_ms, shifts=None, all_days=False):
    """Shift windows starting on the local day `day_ms`: [{name, s, e, brk:[{name, s, e}]}] in ms. Each shift as it
    was (or will be) worked that day: its seasonal variant, or how it was before a later change (plant/schedule.py)."""
    from .schedule import book
    d = local(from_ms(day_ms)).date()
    dow = (d.weekday() + 1) % 7  # 0 = Sunday
    ids = None if shifts is None else {x.id for x in shifts}
    out = []
    for sh in book().all_on(d, ids):
        if not all_days and dow not in (sh.get("days") or []):  # a shift with no days ticked is not worked (same as the Scheduler)
            continue
        s0 = hm(sh["start"])
        e = hm(sh["end"])
        if e <= s0:
            e += 1440
        brk = []
        for b in sh.get("breaks") or []:
            bs = hm(b["start"])
            if bs < s0:
                bs += 1440
            be = hm(b["end"])
            if be < hm(b["start"]):
                be += 1440
            ln = be - hm(b["start"])
            brk.append({"name": b.get("label") or "Break", "s": at_local_minutes(day_ms, bs), "e": at_local_minutes(day_ms, bs + ln), "sid": sh.get("id")})
        out.append({"sid": sh.get("id"), "name": sh["name"], "s": at_local_minutes(day_ms, s0), "e": at_local_minutes(day_ms, e), "brk": brk,
                    "variant": sh.get("variant")})
    return sorted(out, key=lambda w: w["s"])


def shift_at(t_ms, shifts=None):
    shifts = shifts if shifts is not None else shift_list()
    day = sod_ms(t_ms)
    for off in (0, -1):
        for w in shift_windows(add_days_ms(day, off), shifts):
            if w["s"] <= t_ms < w["e"]:
                return w
    return None


# ---------------------------------------------------------------- the scheduler's parts
_LIB = {"sig": None, "items": []}
LIB_GEN = "suite:libItemsGen"   # bumped when a filter's scheduling values change (hmi.commands.parts partSpeeds)


def library_items():
    """The scheduler's parts from the 3D filter catalog (Quality › Filter catalog), one row per customer number
    like the cost sheet's: AQ number, customer number, media, pleat count, and the pieces, Stage 2 and 3 rates and
    mask quantity entered on the filter. No PPM: Stage 1 runs at the machine's rated speed unless the filter has
    its own speed goal. None when the library has no filters (the cost sheet is used)."""
    import re

    from django.core.cache import cache
    from django.db.models import Count, Max

    from .models import FilterModel3D
    agg = FilterModel3D.objects.aggregate(n=Count("id"), t=Max("updated"))
    if not agg["n"] or not FilterModel3D.designs.exists():
        return None   # (parts on file with no 3D design aren't a catalog: the cost sheet still applies)
    sig = (agg["n"], agg["t"], cache.get(LIB_GEN))
    if _LIB["sig"] == sig:
        return _LIB["items"]
    from quality.viewer import dims
    items = []
    for x in FilterModel3D.designs.order_by("part"):
        info = (x.data or {}).get("info") or {}
        plan = (x.spec or {}).get("plan") or {}
        custs = [c.strip() for c in re.split(r"[,;\n]+", str(info.get("cust") or "")) if c.strip()] or [""]
        pleats = dims(x)["pleats"]
        for c in custs:
            items.append({"uid": f"3d|{x.pid}|{c}", "aq": x.part, "cust": c[:40], "cat": str(info.get("mtype") or ""), "pleats": pleats,
                          "ppm": None, "nppm": None, **{f: plan.get(f) for f in ("pieces", "s2", "s3", "mask")}})
    _LIB.update(sig=sig, items=items)
    return items


class Catalog:
    """The scheduler's parts: the 3D filter catalog when it has filters, else the cost sheet. Customer part numbers
    match first, then AQ numbers."""

    def __init__(self, items=None):
        lib = library_items() if items is None else None
        self.library = lib is not None
        self.items = lib if lib is not None else [i.as_dict() for i in (items if items is not None else CostItem.objects.all())]
        self.by_uid = {i["uid"]: i for i in self.items}
        self.index = {}
        for it in self.items:
            for key, pri in ((it["cust"], 0), (part_key(it["cust"] or ""), 0), (it["aq"], 1)):
                k = str(key or "").strip().upper()
                if k and it not in [x for _, x in self.index.get(k, [])]:   # 2MG7002 listed: MG7002 finds it too
                    self.index.setdefault(k, []).append((pri, it))
        for v in self.index.values():
            v.sort(key=lambda x: x[0])

    def matches(self, part):
        """Cost sheet rows for a part number; a stage part (1MG4062, 2MG4062) matches its finished part's rows."""
        p = str(part or "").strip().upper()
        hit = self.index.get(p) or self.index.get(part_key(p)) or []
        return [it for _, it in hit]

    def item_for(self, mo):
        uid = mo.get("itemUid") if isinstance(mo, dict) else mo.item_uid
        if uid and uid in self.by_uid:
            return self.by_uid[uid]
        part = mo.get("part") if isinstance(mo, dict) else mo.part
        m = self.matches(part)
        return m[0] if m else None


def default_ops(item):
    return {"s1": True, "eb": bool(item and (item.get("s2") or item.get("mask"))), "ac": bool(item and item.get("s3")), "gb": False}


def viewer_stage(stage, count):
    """Which of a filter's production stages (3D viewer › Production stages, numbered from 1) a machine of this
    stage works on, by order: Stage 1 · Pleating is the filter's stage 1, Stage 2 · End Bands its stage 2, Arts &
    Crafts 3, Glue Bead 4. None means the finished filter: Packaging, no stage given, and any machine at or past the
    filter's last stage (`count` stages)."""
    from .models import STAGE_ORDER
    n = STAGE_ORDER.index(stage) + 1 if stage in STAGE_ORDER[:-1] else 0
    return n if 0 < n < count else None


def part_spec(item, specs=None, catalog=None, stage=None):
    """Drawing spec for a part: its filter in the Filter catalog / 3D library (plant/specs.py), else only the cost
    sheet's pleat count (no dimensions: they are never guessed). "estimated" marks a part that isn't on file.
    `stage`: a machine's stage ("s1", "eb", …) gives the filter as it leaves that stage (viewer_stage: before its end
    bands on a pleater, say): "stage" is the filter's stage number there and "stageName" its name, for the 3D model;
    and where the 3D design's sizes there differ from the finished filter's, the length, width and side band height
    are that stage's, with "stageMm" (the design's sizes there, in mm) saying so. A size the design can't work out at
    that stage is None there, never the finished filter's. At or past the filter's last stage (and for "pk", which
    asks for the finished filter outright), "stage" is None and the sizes are the finished filter's.
    With no `stage`, the part number says it (plant.mofamily.stage_of): 1MG4062 is MG4062 at Stage 1, 2MG4062 at
    its end band stage, MG4062 the finished filter. A machine's stage, when given, comes first. Sizes that don't come from a 3D design (typed by hand
    for a part with no design, or read from the asset database, which has one size per part) are the finished
    filter's at every stage."""
    k = part_key(item)
    if stage is None:   # no machine given: the stage the part number itself names (1MG4062 Stage 1, 2MG4062 end bands)
        from .mofamily import stage_of
        stage = stage_of(item)
    if specs is None:
        from . import specs as on_file
        specs = on_file.dicts()
    if k in specs:
        out = dict(specs[k], key=k, stage=None)
        names = out.get("stages") or []
        n = viewer_stage(stage, len(names))
        if n:
            out.update(stage=n, stageName=names[n - 1])
            at = (out.get("byStage") or {}).get(str(n))
            if at:
                out.update(len=at["len"], wid=at["wid"], sb=at["sb"], stageMm=dict(at["mm"]))
        return out
    cat = catalog or Catalog()
    m = cat.matches(k) or cat.matches(item)
    pleats = m[0]["pleats"] if m else None
    return {"key": k, "pleats": pleats, "len": None, "wid": None, "ph": None, "sb": None, "tol": None, "rev": "",
            "media": "", "url": "", "estimated": True, "stage": None}


def own_speed(spec, line=""):
    """A filter's own speed on a line (Quality › Filter catalog), in that machine's speed unit: the line's own value,
    else the one for every line, else 0 (the machine's rated speed applies)."""
    spec = spec or {}
    return float((spec.get("speedBy") or {}).get(line or "") or 0) or float(spec.get("speed") or 0)
