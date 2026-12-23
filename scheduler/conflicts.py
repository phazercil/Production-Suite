"""The Scheduler's conflict list: everything wrong or worth knowing about the plan, in one place and with a level.

`conflicts(world, sch)` is the one list the board, Preview, every move and the kiosk read. Nothing here stops a
change: an error is shown in red and stays until it is fixed (the owner's rule, 12/2026).

- error: the run can't be right as planned (it can't be timed, or its split makes nothing).
- warning: it can run, but something is a guess or at risk (a pleat count or speed that isn't the filter's own,
  finishing after its due date, a later stage planned with no Stage 1 on the board).
- info: why the run sits where it does (the line was busy, held back behind Stage 1, a maintenance window in it).

The engine raises most of them while it places each run (`issues` on its result: scheduler/engine.py). Added here:
maintenance windows (Maintenance › Windows) that fall inside a run, and screw and helix sets needed by more runs at
once than there are (scheduler/tooling.py)."""
from .engine import fmt_dt, issue

LEVELS = ("error", "warning", "info")
LEVEL_NAME = {"error": "Error", "warning": "Warning", "info": "Information"}


def _maintenance(world, r):
    """A run's maintenance windows on its line, between its start and end: the run pauses for them."""
    out = []
    for w in world.get("extraBreaks") or []:
        if w.get("maint") and (not w.get("machines") or r["machineId"] in w["machines"]) and w["s"] < r["end"] and w["e"] > r["start"]:
            out.append(issue("info", "maintenance", f"Pauses for {w.get('label') or 'Maintenance'}, {fmt_dt(w['s'])} to {fmt_dt(w['e'])}"))
    return out


def by_run(world, sch):
    """{job key: its issues, worst first} for every run on the board. Worked out for the whole board at once: a
    tooling conflict is between runs on different machines."""
    from . import tooling
    tools = tooling.conflicts(world, sch)
    out = {}
    for key, r in sch["res"].items():
        got = list(r.get("issues") or []) + ([] if r.get("unplanned") else _maintenance(world, r)) + tools.get(key, [])
        out[key] = sorted(got, key=lambda x: LEVELS.index(x["level"]))
    return out


def conflicts(world, sch, per=None):
    """[{level, levelName, code, text, key, moId, machineId, mo, part, line, start}] for the whole board: errors first,
    then warnings, then information; within a level, the earliest run first. `per`: by_run(world, sch), when the
    caller already has it."""
    names = {m["id"]: m["name"] for m in world["cfg"]["machines"]}
    per = by_run(world, sch) if per is None else per
    out = []
    for key, r in sch["res"].items():
        mo = world["mos"].get(r["moId"]) or {}
        for x in per.get(key, []):
            out.append({**x, "levelName": LEVEL_NAME[x["level"]], "key": key, "moId": r["moId"], "machineId": r["machineId"],
                        "mo": mo.get("mo", ""), "part": mo.get("part", ""), "line": names.get(r["machineId"], ""), "start": r["start"]})
    out.sort(key=lambda x: (LEVELS.index(x["level"]), x["start"], x["key"]))
    return out


def worst(items):
    """The worst level among issues ("" when there are none)."""
    return next((lv for lv in LEVELS if any(x["level"] == lv for x in items)), "")


def counts(items):
    return {lv: sum(1 for x in items if x["level"] == lv) for lv in LEVELS}
