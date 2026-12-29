"""Tooling sets: how many runs can use the same screw set or helix set at the same time.

A filter's information sheet in the 3D library says which sets it needs (Screw #, Helix #: the library owns this).
Scheduler › Lines & Shifts keeps how many of each set the plant has (blank: not limited). After the engine has placed
every run, `conflicts()` adds up the sets in use across all Stage 1 machines over time and raises an error on every
run in a stretch where more runs need a set than there are. Nothing is refused: the error stays red until it is fixed.

No serial numbers, locations or check-out: only how many runs can use a set at once."""
import time

from .engine import fmt_dt, issue

KINDS = (("screw", "Screw"), ("helix", "Helix"))
_NEEDS = {"t": 0.0, "d": {}}


def needs_by_part():
    """{part key: {"screw": "8.1", "helix": "3"}} for every number that means one filter (plant/specs.py), from its
    information sheet as the viewer shows it (with the asset database's row laid over it). A blank field isn't there.
    Read once every 30 seconds for the whole board."""
    if time.monotonic() - _NEEDS["t"] > 30:
        from plant import specs as on_file
        from quality import viewer
        per_filter, out = {}, {}
        for k, s in on_file.all().items():
            if s.no_design:
                continue
            if s.x.pk not in per_filter:
                info = viewer.resolved(s.x).get("info") or {}
                per_filter[s.x.pk] = {kind: str(info.get(kind) or "").strip()[:40] for kind, _ in KINDS if str(info.get(kind) or "").strip()}
            out[k] = per_filter[s.x.pk]
        _NEEDS.update(t=time.monotonic(), d=out)
    return _NEEDS["d"]


def needs(part):
    """The sets a part's filter names: {"screw": …, "helix": …}; {} when it names none; None when the part has no
    filter in the 3D library."""
    from plant.util import part_key
    return needs_by_part().get(part_key(part or ""))


def sets_named():
    """Every set the library names, for Lines & Shifts: {"screw": [{"name", "filters"}], "helix": […]}, by name."""
    from plant import specs as on_file
    count = {kind: {} for kind, _ in KINDS}
    seen = set()
    all_needs = needs_by_part()
    for k, s in on_file.all().items():
        if s.no_design or s.x.pk in seen:
            continue
        seen.add(s.x.pk)
        for kind, name in (all_needs.get(k) or {}).items():
            count[kind][name] = count[kind].get(name, 0) + 1
    return {kind: [{"name": n, "filters": c} for n, c in sorted(d.items(), key=lambda x: _natural(x[0]))] for kind, d in count.items()}


def _natural(s):
    """Sort key that puts 8.1 before 10 and names with letters after numbers."""
    import re
    return [(0, float(x), "") if re.fullmatch(r"\d+(?:\.\d+)?", x) else (1, 0.0, x) for x in re.findall(r"\d+(?:\.\d+)?|\D+", str(s))]


def clean_counts(raw):
    """Lines & Shifts' set counts as saved: {"screw": {"8.1": 2}, "helix": {}}. A blank count isn't kept (not limited).
    Raises ValueError with what to fix."""
    out = {kind: {} for kind, _ in KINDS}
    if not isinstance(raw, dict):
        return out
    for kind, label in KINDS:
        for name, v in (raw.get(kind) or {}).items() if isinstance(raw.get(kind), dict) else []:
            if v in (None, ""):
                continue
            try:
                n = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{label} set {name}: type how many sets there are as a whole number, or leave it blank.")
            if n != int(n) or not 0 <= n <= 99:
                raise ValueError(f"{label} set {name}: the count has to be a whole number from 0 to 99, or blank for not limited.")
            out[kind][str(name).strip()[:40]] = int(n)
    return out


def conflicts(world, sch):
    """{job key: [issue]} for tooling. A set is in use by a Stage 1 run from the start of its changeover to its end
    (the running MO from now), nights and breaks in between included: the set stays on the machine. Each run counts
    once. Where more runs need a set at the same moment than Lines & Shifts says there are, every one of them gets an
    error naming the set, the count, the stretch of time and the runs. A set with no count isn't limited. A run whose
    filter names no set, or has no filter in the library, says so (information): it is counted as needing none."""
    cfg = world["cfg"]
    counts = cfg.get("toolSets") or {}
    lines = {m["id"]: m["name"] for m in cfg["machines"] if m["stage"] == "s1"}
    out, using = {}, {}
    for key, r in sch["res"].items():
        if r["op"] != "s1" or r["machineId"] not in lines or r.get("rest") or r.get("unplanned") or r.get("passed") or r["end"] <= r["start"]:
            continue
        mo = world["mos"].get(r["moId"]) or {}
        need = needs(mo.get("part"))
        if not need:
            out.setdefault(key, []).append(issue("info", "tooling-none", "Tooling not on file: this filter's information sheet names no screw or helix set"
                                                 if need is not None else "Tooling not on file: this part has no filter in the 3D library"))
            continue
        for kind, name in need.items():
            using.setdefault((kind, name), []).append((r["start"], r["end"], key, mo.get("mo", ""), lines[r["machineId"]]))
    label = dict(KINDS)
    for (kind, name), runs in using.items():
        have = (counts.get(kind) or {}).get(name)
        if have is None or len(runs) <= have:
            continue
        # sweep the starts and ends: each stretch where more runs hold the set than there are sets
        marks = sorted({t for a, b, *_ in runs for t in (a, b)})
        stretch = None   # (from, to, keys in it)
        found = []
        for a, b in zip(marks, marks[1:]):
            inside = [x for x in runs if x[0] < b and x[1] > a]
            if len(inside) > have:
                keys = {x[2] for x in inside}
                if stretch and stretch[1] == a and stretch[2] == keys:   # the same runs, on through the next start or end
                    stretch = (stretch[0], b, keys)
                else:
                    if stretch:
                        found.append(stretch)
                    stretch = (a, b, keys)
        if stretch:
            found.append(stretch)
        by_key = {x[2]: x for x in runs}
        for a, b, keys in found:
            who = ", ".join(f"MO {by_key[k][3]} on {by_key[k][4]}" for k in sorted(keys, key=lambda k: by_key[k][0]))
            text = f"{label[kind]} set {name}: {len(keys)} runs need it {fmt_dt(a)} to {fmt_dt(b)}, {have} on hand ({who})"
            for k in keys:
                out.setdefault(k, []).append({**issue("error", f"tooling-{kind}", text), "set": name, "from": a, "to": b})
    return out
