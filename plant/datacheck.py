"""Admin › Data check: where the suite's filter and machine data disagree with itself, so it's found before it
shows up in a plan, a goal or a report. Read only: each row says what's wrong and where it's fixed."""
from collections import defaultdict

SHOWN = 50   # rows shown per check (the count says how many there are)


def _sec(key, title, fix, rows):
    return {"key": key, "title": title, "fix": fix, "n": len(rows), "rows": rows[:SHOWN]}


def build():
    from hmi.commands.parts import filter_numbers
    from quality.viewer import dims

    from .models import MO, CostItem, FilterModel3D, Machine, PartSpec, part_key
    from .util import part_spec
    lib = list(FilterModel3D.objects.order_by("part"))
    specs = {p.key: p for p in PartSpec.objects.all()}
    machines = set(Machine.objects.values_list("name", flat=True))
    nums = {x.pid: filter_numbers(x) for x in lib}
    out = []

    rows = []   # 1. the catalog's pleat count against Parts & specs, for each number the filter goes by
    for x in lib:
        pl = dims(x)["pleats"]
        for k in nums[x.pid]:
            ps = specs.get(k)
            if pl and ps and ps.pleats and float(ps.pleats) != float(pl):
                rows.append({"what": f"{x.part} · {k}", "detail": f"{pl:g} pleats in the Filter catalog, {ps.pleats:g} in Parts & specs"})
    out.append(_sec("pleats", "Pleat counts that disagree", "Check the filter in Quality › Filter catalog, then Refresh it in Parts & specs "
                    "(What QC checks use) so Parts & specs takes the catalog's count.", rows))

    rows, owners = [], defaultdict(list)   # 2. one number on more than one catalog filter
    for x in lib:
        for k in nums[x.pid]:
            owners[k].append(x.part)
    for k, parts in sorted(owners.items()):
        if len(set(parts)) > 1:
            rows.append({"what": k, "detail": "on " + ", ".join(sorted(set(parts)))})
    out.append(_sec("alias", "Part numbers on more than one filter", "A customer number should be on one filter: remove it from the others "
                    "in the 3D viewer's information sheet.", rows))

    rows = []   # 3. a filter's numbers with different speeds or scheduling values
    for x in lib:
        have = [specs[k] for k in nums[x.pid] if k in specs]
        vals = {(p.speed, tuple(sorted(((p.extra or {}).get("speedBy") or {}).items())), tuple(sorted(((p.extra or {}).get("plan") or {}).items())))
                for p in have}
        if len(vals) > 1:
            rows.append({"what": x.part, "detail": "speed or scheduling differs between " + ", ".join(p.key for p in have)})
    out.append(_sec("speeds", "Filters whose numbers have different speeds", "Open the filter in Quality › Filter catalog and save its Speed "
                    "goal and Scheduling once: every number gets the same values.", rows))

    rows = []   # 4. speeds kept for a machine that isn't there (a machine renamed before speeds moved with it, or removed)
    for p in specs.values():
        gone = sorted(set(((p.extra or {}).get("speedBy") or {})) - machines)
        if gone:
            rows.append({"what": p.key, "detail": "a speed for " + ", ".join(gone) + ", which isn't a machine"})
    out.append(_sec("machines", "Speeds for machines that don't exist", "Open the filter in Quality › Filter catalog and save its Speed goal: "
                    "only the machines there now are kept.", rows))

    rows = []   # 5. open MOs the suite can't plan or set a goal for
    known = {k for v in nums.values() for k in v}
    for mo in MO.objects.filter(status="OPEN").order_by("due", "number")[:2000]:
        sp = part_spec(mo.part, specs={k: p.as_dict() for k, p in specs.items()})
        missing = []
        if lib and part_key(mo.part) not in known:
            missing.append("not in the Filter catalog")
        if not sp.get("pleats") and not mo.pleats:
            missing.append("no pleat count")
        if missing:
            rows.append({"what": f"MO {mo.number} · {mo.part}", "detail": " and ".join(missing)})
    out.append(_sec("mos", "Open MOs missing filter data", "Add the filter (or its customer number) in Quality › Filter catalog.", rows))

    rows = []   # 6. the old cost sheet against the catalog, while both are there
    if lib and CostItem.objects.exists():
        pl = {}
        for x in lib:
            p = dims(x)["pleats"]
            for k in nums[x.pid]:
                pl[k] = (x.part, p)
        for c in CostItem.objects.all():
            k = part_key(c.cust or c.aq)
            if k in pl and pl[k][1] and c.pleats and float(c.pleats) != float(pl[k][1]):
                rows.append({"what": f"{c.cust or c.aq}", "detail": f"{c.pleats:g} pleats on the cost sheet, {pl[k][1]:g} in the Filter catalog ({pl[k][0]})"})
    out.append(_sec("costsheet", "Cost sheet rows that disagree with the catalog", "The scheduler uses the Filter catalog; the cost sheet is "
                    "kept only for reference. Correct the catalog if the cost sheet is right.", rows))
    return {"sections": out, "problems": sum(s["n"] for s in out)}
