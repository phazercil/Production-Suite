"""The stage tags on the Scheduler's order cards (S1, EB, A&C, GB, PK): which stages an order goes through and where
each one stands. The board only draws them.

- "done": finished (Stage 1 made its quantity or was closed at the pleater, the stage's own MO is closed, or a station
  completed it). Green.
- "on": on the board. Green.
- "open": the order has this stage, but it (or the parked rest of its split) isn't on the board. Yellow.
- "missing": the filter needs this stage and the order has no MO for it. Red.

Missing is only raised for a stage after the earliest one the order has: a finished-part MO on its own has its earlier
stages behind it. Every order needs packaging. End bands: the filter's 3D design decides (end bands on, added after
its first stage); a part with no design goes by the cost sheet (a Stage 2 rate or mask quantity); a part on neither
isn't flagged. Arts & Crafts and Glue Bead have no S2K MO, so they are never missing."""
from plant.models import STAGE_ORDER, STAGES

from .engine import _stage_total, fmt_dt


def needs_end_bands(part, item, library=None):
    """True / False, or None when neither the Filter catalog nor the cost sheet has the part. `library`: specs.all(),
    read once by a caller with many orders (each read checks the database for changes)."""
    from plant import specs
    from plant.util import part_key
    from quality import viewer
    s = (specs.all() if library is None else library).get(part_key(part or ""))
    if s and not s.no_design:
        got = getattr(s.x, "_needs_eb", None)
        if got is None:   # kept with the library's copy of the filter, which is replaced when any filter changes
            cfg = viewer.resolved(s.x).get("config") or {}
            got = s.x._needs_eb = bool((cfg.get("ui") or {}).get("end_c_on")) and viewer.stages(cfg)["a"]["end"] > 1
        return got
    return bool(item.get("s2") or item.get("mask")) if item else None


def tags(world, sch, held=()):
    """{MO id: [{"st", "state", "text"}]} in stage order. `held`: {(MO id, stage)} whose split rest is parked."""
    from plant import specs
    names, library = dict(STAGES), specs.all()
    lines = {m["id"]: m["name"] for m in world["cfg"]["machines"]}
    jobs, out = {}, {}
    for j in world["jobs"].values():
        jobs.setdefault((j["moId"], j["op"]), []).append(j)
    for mo in world["mos"].values():
        ops = mo.get("ops") or {}
        has = [st for st in STAGE_ORDER if ops.get(st)]
        first = STAGE_ORDER.index(has[0]) if has else len(STAGE_ORDER)
        need = {"pk"} | ({"eb"} if needs_end_bands(mo["part"], world["catalog"].item_for(mo), library) else set())
        row = []
        for i, st in enumerate(STAGE_ORDER):
            js, no = jobs.get((mo["id"], st)) or [], ((mo.get("stageMos") or {}).get(st) or {})
            if st not in has:
                if st in need and i > first:
                    row.append({"st": st, "state": "missing", "text": f"{names[st]}: this filter needs it, but no MO for it was found for this order. It may be finished or not made yet in S2K. "
                                                                       "If S2K has none, add the stage on Orders (its {'EB' if st == 'eb' else 'PK'} button)"})
                continue
            if (st == "s1" and (mo["status"] != "OPEN" or _stage_total(mo, "s1") <= 0)) or no.get("closed") or \
                    (js and all((j.get("wip") or {}).get("done") for j in js)):
                row.append({"st": st, "state": "done", "text": f"{names[st]}: finished"})
            elif js and (mo["id"], st) not in held:
                rs = sorted((sch["res"][j["id"]] for j in js if j["id"] in sch["res"]), key=lambda r: r["start"])
                where = "; ".join(f"{lines.get(r['machineId'], '')} {fmt_dt(r['start'])} → {fmt_dt(r['end'])}" for r in rs)
                row.append({"st": st, "state": "on", "text": f"{names[st]}: on the board" + (f", {where}" if where else "")})
            else:
                row.append({"st": st, "state": "open", "text": f"{names[st]}: " + ("the rest of its split is on hold" if js else "not on the board yet")})
        out[mo["id"]] = row
    return out
