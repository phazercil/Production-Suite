"""Machine speed units (Maintenance › Machines › Speed unit).

A machine reports its speed in one of:
- "ppm": pleats per minute (pleaters): one part = the part's pleat count;
- "mms": linear millimetres per second of a belt the filters ride (John Sr): one part = the belt it takes, which is
  the filter's size along the belt (its width, or its length: Machine.travel_side) plus the gap to the next filter;
- "pcs": parts per minute: one part = 1.
per_part() gives the speed-minutes one part takes, so parts per minute = speed / per_part(): it turns speed into
counts (machines without a counter), the run rate and the Scheduler's hourly rate.
"""
UNITS = {"ppm": ("Pleats per minute", "P/m"), "mms": ("Linear mm per second", "mm/s"), "pcs": ("Parts per minute", "parts/min")}
MM_PER_INCH = 25.4


def unit(m):
    u = getattr(m, "speed_unit", None) if not isinstance(m, dict) else m.get("unit")
    return u if u in UNITS else "ppm"


def short(m):
    return UNITS[unit(m)][1]


def name(m):
    return UNITS[unit(m)][0]


SIDES = {"wid": "width", "len": "length"}   # which size of the filter lies along the belt


def side(m):
    s = m.get("travel") if isinstance(m, dict) else getattr(m, "travel_side", None)
    return s if s in SIDES else "wid"


def gap(m):
    """The gap between filters on a machine's belt, in mm: its maximum gap, the one the belt's goal is worked out with
    (hmi/belt.py cfg: Admin › Connections › Machine data)."""
    if isinstance(m, dict):   # (the Scheduler's copy of a machine carries it: scheduler.engine.load_world)
        return float(m.get("gap") or 0)
    from hmi.belt import cfg
    return float(cfg(m)["maxGap"] or 0)


def mm_per_part(m, spec):
    """mm of belt one filter takes on an mm/s machine: the machine's own "mm per part" when one is typed (the whole
    travel, gap included), else the filter's width or length (inches in `spec`, from the Filter catalog at the
    machine's stage) plus the gap. 0 when that size isn't on file: never worked out from another one."""
    fixed = m.get("mmPerPart") if isinstance(m, dict) else getattr(m, "mm_per_part", None)
    if fixed:
        return float(fixed)
    size = float((spec or {}).get(side(m)) or 0)
    return size * MM_PER_INCH + gap(m) if size else 0.0


def per_part(m, spec, pleats=None):
    """Speed-minutes one part takes (0 when it can't be told, e.g. no width for an mm/s machine)."""
    u = unit(m)
    if u == "pcs":
        return 1.0
    if u == "mms":
        return mm_per_part(m, spec) / 60.0   # mm/s × 60 = mm per minute
    p = float(pleats or (spec or {}).get("pleats") or 0)
    return p or 24.0


def basis(m, spec, pleats=None):
    """How a part's rate comes from the speed, in words (Scheduler tooltips)."""
    u = unit(m)
    if u == "pcs":
        return "parts per minute × 60"
    if u == "mms":
        mm = mm_per_part(m, spec)
        if not mm:
            return f"no {SIDES[side(m)]} on file for this filter (Quality › Filter catalog)"
        if m.get("mmPerPart") if isinstance(m, dict) else m.mm_per_part:
            return f"mm/s × 3600 ÷ {mm:,.0f} mm per part (typed for this machine)"
        g = gap(m)
        return f"mm/s × 3600 ÷ {mm:,.0f} mm per part (filter {SIDES[side(m)]} {mm - g:,.0f} + gap {g:,.0f})"
    return f"P/m × 60 ÷ {float(pleats or (spec or {}).get('pleats') or 0):,.0f} pleats"
