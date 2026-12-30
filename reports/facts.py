"""A report's records, read from the database once. The report asks the same questions of the whole period, of each part
of it (every day of a month) and of every MO run; asking the database each time took thousands of queries, so the
records are read once and added up here.

Machine readings are kept as cells: readings next to each other in time that are alike (same line, log, recipe, pleats,
running, planned) added together. A cell never crosses the edge of a part of the period or of an MO run, so any of
those is a whole number of cells and the sums are exactly what the database would give."""
from bisect import bisect_left, bisect_right
from collections import namedtuple
from datetime import UTC, datetime, time, timedelta

from django.db import connections, router
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.utils import timezone

from hmi.models import Downtime, MoRun, PlannedTime, PpmReading, ShiftRun
from plant.models import Machine

# at: the start of its stretch of time. n: readings (minutes); units: filters made; speed: the readings' speeds added up
Cell = namedtuple("Cell", "at line shift__shift_name shift__user_name pleats run planned startup recipe n units speed")
Run = namedtuple("Run", "line part start end scrap")
# a changeover, on the shift and operator it ended with. mins: its Changeover downtime or kiosk time, scheduled breaks out
Changeover = namedtuple("Changeover", "line mo end mins shift__shift_name shift__user_name")


KEEP_DAYS = 1100   # days of cells kept (about 40 KB each)
_kept = {}   # {(database, from, to): (what they were worked out from, the day's sums)}: see Facts._days


HOLE = timedelta(minutes=5)   # readings further apart than this have data missing between them (reports.engine.GAP_MIN)


def stretches(times):
    """Readings' times, in order, as the stretches they cover without a HOLE: [(first, last)]."""
    out = []
    for t in times:
        if out and t - out[-1][1] <= HOLE:
            out[-1][1] = t
        else:
            out.append([t, t])
    return out


def _add_up(a, b, cuts, starting):
    """The readings in [a, b): (added up into cells (keys and values as in Facts._read), {line: stretches})."""
    sums, ends, times = {}, {}, {}
    rows = PpmReading.objects.filter(t__gte=a, t__lt=b).order_by().values_list(
        "t", "line", "shift_id", "pleats", "run", "planned", "recipe", "units", "ppm")
    for t, line, sid, pleats, run, planned, recipe, units, ppm in rows.iterator(chunk_size=5000):
        c = ends.get(line)
        if c is None:
            c = ends[line] = (a, *cuts.get(line, cuts[None]))
            times[line] = []
        times[line].append(t)
        up = run and planned and any(s < t <= e for s, e in starting.get(sid, ()))
        k = (c[bisect_right(c, t) - 1], line, sid, pleats, run, planned, up, recipe)
        got = sums.get(k)
        if got is None:
            sums[k] = [1, units or 0, ppm or 0]
        else:
            got[0] += 1
            got[1] += units or 0
            got[2] += ppm or 0
    return sums, {ln: stretches(sorted(x)) for ln, x in times.items()}


class Facts:
    """f, g: the scope's filters for readings and for everything else (reports.engine._filters). edges: where the parts
    of the period begin and end."""

    def __init__(self, f, g, a, b, edges=()):
        self.a, self.b, self.f, self.g = a, b, f, g
        self.edges = sorted({a, b, *(e for e in edges if a < e < b)})
        self.now = timezone.now()
        self.machines = {m.name: m for m in Machine.objects.all()}
        # each operated line's rated speed (Maintenance › Machines), in the same unit its minute readings are in
        self.rated = {m.name: float(m.ppm or 0) for m in Machine.objects.filter(Machine.kiosk_q())}
        self.mo_runs = list(MoRun.objects.filter(start_time__lt=b, end_time__gt=a, **g).values(
            "line", "mo", "item", "qty", "scrap", "start_time", "end_time", "shift__shift_name", "shift__user_name"))
        self.stops = list(Downtime.objects.filter(start_time__lt=b, end_time__gt=a, **g).values(
            "line", "mo", "reason", "start_time", "end_time", "shift__shift_name", "shift__user_name"))
        self._live = self._cells = self._specs = self._cos = None
        self._checks = {}

    # ---- the MO runs under way
    @property
    def live(self):
        """[(running log, its MO's scrap so far)]"""
        if self._live is None:
            from hmi.commands.changeover import run_scrap
            f = {(k[len("shift__"):] if k.startswith("shift__") else k): v for k, v in self.g.items() if k != "mo"}
            if "mo" in self.g:
                f["mo__number"] = self.g["mo"]
            self._live = [(sh, run_scrap(sh, sh.mo)) for sh in
                          ShiftRun.objects.filter(active=True, mo__isnull=False, **f).select_related("mo")]
        return self._live

    def runs(self, a, b):
        """The MO runs in [a, b): the finished ones (MoRun) and the ones under way (each running log's MO since it
        started, with the scrap logged in it so far)."""
        out = [Run(r["line"], r["item"], r["start_time"], r["end_time"], r["scrap"] or 0)
               for r in self.mo_runs if r["start_time"] < b and r["end_time"] > a]
        upto = min(b, self.now)
        return out + [Run(sh.line, sh.mo.part, sh.mo_start or sh.start, upto, scrap) for sh, scrap in self.live if (sh.mo_start or sh.start) < upto]

    # ---- changeovers
    @property
    def changeovers(self):
        """Every changeover that ended in the period, in the scope. Counted once, where it ended, however many shifts or people worked on it:
        - one done at the kiosk is all the pieces with its id (ChangeoverPiece);
        - one nobody pressed is the Changeover stops outside any kiosk changeover (the machine came back on another recipe, or a
          supervisor gave that reason). Stops on a line with no filters made between them are one changeover: a break, or the end of a
          shift, only cut it in two."""
        if self._cos is None:
            from hmi.models import ChangeoverPiece
            early, line = self.a - timedelta(days=2), {k: v for k, v in self.g.items() if k == "line"}   # (one that began before the period)
            keys = ("line", "end", "minutes", "shift__shift_name", "shift__user_name")
            pieces = list(ChangeoverPiece.objects.filter(end__gt=early, start__lt=self.b, **line).order_by("start").values(*keys, "co_id", "start", "new_mo"))
            by_id, out = {}, []
            for p in pieces:
                by_id.setdefault(p["co_id"], []).append(p)
            for ps in by_id.values():
                z = max(ps, key=lambda p: p["end"])
                out.append(Changeover(z["line"], z["new_mo"], z["end"], sum(p["minutes"] or 0 for p in ps), z["shift__shift_name"], z["shift__user_name"]))
            last = {}
            for d in (Downtime.objects.filter(reason="Changeover", end_time__gt=early, start_time__lt=self.b, **line).order_by("start_time")
                      .values("line", "mo", "minutes", "start_time", "end_time", "shift__shift_name", "shift__user_name")):
                if any(p["line"] == d["line"] and p["start"] < d["end_time"] and p["end"] > d["start_time"] for p in pieces):
                    continue
                was = last.get(d["line"])
                if was is not None and not PpmReading.objects.filter(line=d["line"], t__gt=out[was].end, t__lte=d["start_time"], units__gt=0).exists():
                    out[was] = Changeover(d["line"], d["mo"], d["end_time"], out[was].mins + (d["minutes"] or 0), d["shift__shift_name"], d["shift__user_name"])
                else:
                    last[d["line"]] = len(out)
                    out.append(Changeover(d["line"], d["mo"], d["end_time"], d["minutes"] or 0, d["shift__shift_name"], d["shift__user_name"]))
            self._cos = [c for c in out if self.a <= c.end < self.b and all((getattr(c, k) or "") == v for k, v in self.g.items())]
        return self._cos

    # ---- machine readings
    def _read(self):
        cuts = {}
        for r in MoRun.objects.filter(start_time__lt=self.b, end_time__gt=self.a).values_list("line", "start_time", "end_time"):
            cuts.setdefault(r[0], set()).update(r[1:])
        for sh in ShiftRun.objects.filter(active=True, mo__isnull=False):
            cuts.setdefault(sh.line, set()).update((sh.mo_start or sh.start, self.now))
        starting = {}   # each log's start-up windows (hmi.startup.in_startup)
        for sid, s, e in PlannedTime.objects.filter(kind__istartswith="start", start__lt=self.b, end__gte=self.a).order_by("pk").values_list("shift", "start", "end"):
            starting.setdefault(sid, []).append((s, e))
        covered, sums = {}, {}   # {(start of its stretch, line, log, pleats, run, planned, start-up, recipe): [n, units, speed]}
        for a, b, mark in self._days():
            edges = set(self.edges)
            if mark:   # its midnight, whatever the period's parts are: a year's days serve a month's report too
                edges.add(timezone.make_aware(datetime.combine(timezone.localtime(b - timedelta(seconds=1)).date(), time(0))))
            inside = {ln: tuple(sorted(x for x in {*edges, *v} if a < x < b)) for ln, v in {None: (), **cuts}.items()}
            ups = tuple(sorted((sid, s, e) for sid, w in starting.items() if sid for s, e in w if s < b and e >= a)) if mark else ()
            key = (router.db_for_read(PpmReading), a, b)
            sign = (mark, tuple(sorted((ln or "", c) for ln, c in inside.items() if ln is None or c != inside[None])), ups)
            got = _kept.get(key) if mark else None
            if got and got[0] == sign:
                day = got[1]
            else:
                day = _add_up(a, b, inside, starting)
                if mark:
                    if len(_kept) >= KEEP_DAYS:
                        _kept.clear()
                    _kept[key] = (sign, day)
            sums.update(day[0])
            for ln, x in day[1].items():
                covered.setdefault(ln, []).extend(x)
        ids, logs = list({k[2] for k in sums if k[2]}), {None: (None, None)}
        for i in range(0, len(ids), 500):
            logs.update((pk, (name, who)) for pk, name, who in ShiftRun.objects.filter(pk__in=ids[i:i + 500]).values_list("pk", "shift_name", "user_name"))
        cells = {}
        for (at, line, sid, pleats, run, planned, up, recipe), (n, units, speed) in sums.items():
            c = Cell(at, line, *logs.get(sid, (None, None)), pleats, run, planned, up, recipe, n, units, speed)
            if all(getattr(c, k) == v for k, v in self.f.items()):   # the scope: its line, shift or operator
                cells.setdefault(line, []).append(c)
        for x in cells.values():
            x.sort(key=lambda c: c.at)
        self.covered = {}   # {line: the stretches of time its readings cover}
        for ln, x in covered.items():
            y = self.covered[ln] = []
            for p, q in sorted(x):   # (joined up again where a day's edge cut them)
                if y and p - y[-1][1] <= HOLE:
                    y[-1][1] = q
                else:
                    y.append([p, q])
        self._cells = cells
        self._at = {ln: [c.at for c in x] for ln, x in cells.items()}

    def _days(self):
        """[(from, to, mark)] over the period: the stretches to add up on their own. A past day is one, with a mark that
        changes whenever any of its readings does (a checksum of every value in every one of them, which the database works
        out about ten times faster than it can send them), so what was added up before can be used again only while it is
        still exactly right. Everything else (today, an hour-by-hour report, a database with no checksum) is read each
        time: mark None."""
        old = self.now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        db = connections[router.db_for_read(PpmReading) or "default"]   # (the practice plant has a database of its own)
        if db.vendor != "mysql" or any(timezone.localtime(e).time() != time(0) for e in self.edges[1:-1]) or self.b - self.a < timedelta(days=2):
            return [(self.a, self.b, None)]
        table = db.ops.quote_name(PpmReading._meta.db_table)
        with db.cursor() as c:
            c.execute(f"SELECT DATE(t), COUNT(*), SUM(CRC32(CONCAT_WS('|', id, t, line, COALESCE(shift_id, -1), COALESCE(pleats, -1), run, planned, "
                      f"recipe, units, ppm))) FROM {table} WHERE t >= %s AND t < %s GROUP BY DATE(t) ORDER BY 1",
                      [x.astimezone(UTC).replace(tzinfo=None) for x in (self.a, self.b)])
            marks = c.fetchall()
        out = []
        for day, n, crc in marks:
            d = datetime.combine(day, time(0), UTC)
            out.append((max(d, self.a), min(d + timedelta(days=1), self.b), (n, int(crc)) if d < old else None))
        return out

    def cells(self, a, b, line=None):
        """The readings in [a, b), which must be edges of the period's parts or of an MO run on that line."""
        if self._cells is None:
            self._read()
        out = []
        for ln in ([line] if line is not None else self._cells):
            if ln in self._cells:
                at = self._at[ln]
                out += self._cells[ln][bisect_left(at, a):bisect_left(at, b)]
        return out

    # ---- QC checks (operators' and machine vision)
    def checks(self, model, group, a, b):
        """[(group value, checks, failed)] in [a, b), one part of the period or all of it."""
        key = (model, group)
        if key not in self._checks:
            part = Case(*(When(t__lt=e, then=Value(i)) for i, e in enumerate(self.edges[1:])), output_field=IntegerField())
            keys = ["slot", *([group] if group else [])]
            self._checks[key] = list(model.objects.filter(t__gte=self.a, t__lt=self.b, **self.g).annotate(slot=part).order_by().values(*keys)
                                     .annotate(n=Count("id"), fails=Count("id", filter=Q(passed=False))))
        return [(r.get(group) if group else None, r["n"], r["fails"]) for r in self._checks[key] if a <= self.edges[r["slot"]] < b]

    # ---- a part's own speed and size on a line
    def spec(self, part, m):
        from plant import specs
        from plant.util import Catalog, part_spec
        if self._specs is None:
            self._specs = {}
            self._on_file, self._catalog = specs.dicts(), Catalog()
        k = (part, m.stage)
        if k not in self._specs:
            self._specs[k] = part_spec(part, self._on_file, self._catalog, stage=m.stage)
        return self._specs[k]
