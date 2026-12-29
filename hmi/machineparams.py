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


def for_screen(machine, part, live=None):
    """A machine's parameters worked out for the filter being run: [{name, desc, unit, target, min, max, missing, err,
    actual, off}]. live: the machine's live values this minute ({"mp:<name>": value}, wired in Admin › Connector
    builder); off: "low" / "high" when the actual value is outside the limits."""
    rows = params_of(machine)
    if not rows:
        return []
    from instructions.formula import on_machine, resolve_params
    with on_machine(machine):
        return [_live(p, live) for p in resolve_params(rows, part or "")]


def _live(p, live):
    """The machine's value now for a parameter, by its name, and whether it's outside the limits."""
    from .connector import mp_key
    a = (live or {}).get(mp_key(p["name"]))
    p["actual"], p["off"] = a, ""
    v, lo, hi = _num(a), _num(p.get("min")), _num(p.get("max"))
    if v is not None:
        p["actual"] = f"{v:g}" if v == round(v, 3) else f"{v:.3f}".rstrip("0")
        p["off"] = "low" if lo is not None and v < lo else "high" if hi is not None and v > hi else ""
    return p


def for_filter(machine, part, live=None):
    """The settings to run this filter on this machine, shown beside the filter (run screen, Part Info): the parameters
    of the changeover work instruction a changeover to it would use (instructions.cmds.changeover_for), then the
    machine's own (Maintenance › Machine parameters) it doesn't name. The instruction wins on a name both have; the
    machine's live value shows on either. {"rows", "live" (any has a value from the machine), "wi": {"id", "label", "title"} or None}, rows as for_screen."""
    from instructions.cmds import changeover_for
    from instructions.formula import on_machine, resolve_params
    x, r = changeover_for(machine, part) if part else (None, None)
    rows = []
    if r and r.params:
        with on_machine(machine.name):
            rows = [_live(p, live) for p in resolve_params(r.params, part)]
    named = {" ".join(p["name"].lower().split()) for p in rows}
    own = [p for p in for_screen(machine.name, part, live) if " ".join(p["name"].lower().split()) not in named]
    return {"rows": rows + own, "live": any(p["actual"] is not None for p in rows + own), "wi": {"id": x.pk, "label": r.label, "title": x.title} if rows else None}


def _num(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return None
