"""Machine parameters (Maintenance › Machine parameters): each machine's own settings for the operators, like a work
instruction's process parameters: a name, a target, a minimum and maximum, a unit and what it is. The target and
limits can be numbers or formulas on the filter being run ([Pleat height (mm)] + 1; instructions/formula.py).
Operators see them on the kiosk's Controls screen; work instructions use them as [Machine · Name] in a formula and
{Machine · Name} in a step's text, worked out for the machine the instruction is shown on. Kept in the plant
settings (no table)."""
from .engine import config


def params_of(machine):
    """A machine's parameters, as saved: [{name, target, min, max, unit, desc}]."""
    return list((config().get("machineParams") or {}).get(machine or "") or [])


def all_names():
    """Every machine parameter's name, across the machines (the variables a work instruction can use)."""
    seen, out = set(), []
    for rows in (config().get("machineParams") or {}).values():
        for p in rows or []:
            k = " ".join(str(p.get("name") or "").lower().split())
            if k and k not in seen:
                seen.add(k)
                out.append(p["name"])
    return out


def for_screen(machine, part):
    """A machine's parameters worked out for the filter being run: [{name, desc, unit, target, min, max, missing, err}]."""
    rows = params_of(machine)
    if not rows:
        return []
    from instructions.formula import on_machine, resolve_params
    with on_machine(machine):
        return resolve_params(rows, part or "")
