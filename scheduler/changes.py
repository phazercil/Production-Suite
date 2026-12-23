"""The record of schedule changes, and the board's version.

Every change to where a run is (its line, requested start or split) is written to ScheduleChange by comparing the
board before and after whatever changed it, so a new way of changing the board is recorded without its own code:
wrap it in `recording(by, via)`. The same picture of the board gives its version: a board loaded before someone
else's change has an older version, and its moves are refused (views.mutate) instead of overwriting that change."""
import hashlib
from contextlib import contextmanager

from django.utils.timezone import now

from plant.util import from_ms, ms

from .models import Job, ScheduleChange


def snapshot():
    """{job key: where it is} for every run on the board."""
    return {j.key: {"mo": j.mo_id, "no": j.mo.s2k_number, "item": j.mo.part, "op": j.op, "part": j.part, "m": j.machine_id,
                    "start": ms(j.req_start), "split": {"mode": j.split_mode, "at": ms(j.split_at) if j.split_at else None,
                                                        "qty": j.split_qty} if j.split_mode else {}}
            for j in Job.objects.select_related("mo")}


def version(snap=None):
    """The board's version: changes whenever any run's line, start or split does (not with counts or check-ins)."""
    snap = snapshot() if snap is None else snap
    sig = sorted((k, v["m"], v["start"], sorted((v["split"] or {}).items(), key=str)) for k, v in snap.items())
    return hashlib.sha1(repr(sig).encode()).hexdigest()[:12]


@contextmanager
def recording(by="", via="", why=""):
    """Record what the wrapped code changes on the board. Use inside the change's own transaction, so a change that
    is rolled back leaves no record."""
    before = snapshot()
    yield
    after = snapshot()
    t = now()
    from plant.models import Machine
    there = set(Machine.objects.values_list("pk", flat=True))   # a line removed in the change: its record can't point at it

    def line(v):
        return v["m"] if v and v["m"] in there else None
    rows = []
    for k in sorted(set(before) | set(after)):
        a, b = before.get(k), after.get(k)
        if a and b and (a["m"], a["start"], a["split"]) == (b["m"], b["start"], b["split"]):
            continue
        x = b or a
        action = "placed" if not a else "removed" if not b else "moved" if (a["m"], a["start"]) != (b["m"], b["start"]) else "split"
        rows.append(ScheduleChange(
            t=t, by=str(by or "")[:120], via=str(via or "")[:40], action=action, mo_id=x["mo"] if b else None, mo_number=str(x["no"])[:40],
            item=str(x["item"] or "")[:40], op=x["op"], part=x["part"], machine_from_id=line(a),
            machine_to_id=line(b), start_from=from_ms(a["start"]) if a else None, start_to=from_ms(b["start"]) if b else None,
            split_from=(a or {}).get("split") or {}, split_to=(b or {}).get("split") or {}, why=str(why or "")[:300]))
    if rows:
        ScheduleChange.objects.bulk_create(rows)
    return rows


def _when(t):
    from .engine import fmt_dt   # (the board's own way of writing a time)
    return fmt_dt(ms(t)) if t else ""


def _split_words(sp):
    if not sp:
        return "not split"
    if sp.get("mode") == "qty":
        return f"split by quantity: part 1 makes {float(sp.get('qty') or 0):,.0f}"
    if sp.get("mode") == "time":
        return f"split at {_when(from_ms(sp['at'])) if sp.get('at') else 'a time'}"
    return "split when the operator ends the MO"


def words(c):
    """One change in a sentence, as the Changes page shows it."""
    gone = "a line since removed"
    frm, to = (c.machine_from.name if c.machine_from else gone), (c.machine_to.name if c.machine_to else gone)
    if c.action == "placed":
        s = f"Put on {to}, to start {_when(c.start_to)}"
    elif c.action == "removed":
        s = f"Taken off the board (was on {frm}, {_when(c.start_from)})"
    elif c.action == "moved":
        s = (f"Start moved from {_when(c.start_from)} to {_when(c.start_to)} on {to}" if c.machine_from_id == c.machine_to_id
             else f"Moved from {frm} ({_when(c.start_from)}) to {to} ({_when(c.start_to)})")
    else:
        s = ""
    if (c.split_from or {}) != (c.split_to or {}) and c.action != "removed":
        s += ("; " if s else "") + (f"split undone (was {_split_words(c.split_from)})" if not c.split_to else _split_words(c.split_to))
    return s[:1].upper() + s[1:]


def recent(limit=200, mo=""):
    """The latest changes, newest first, as rows for the Changes page; `mo`: only runs of MOs whose number or part has it."""
    from django.db.models import Q

    from plant.models import STAGES
    qs = ScheduleChange.objects.select_related("machine_from", "machine_to")
    if mo:
        qs = qs.filter(Q(mo_number__icontains=mo) | Q(item__icontains=mo))
    stage = dict(STAGES)
    return [{"id": c.pk, "t": ms(c.t), "by": c.by or "—", "mo": c.mo_number, "item": c.item, "moId": c.mo_id,
             "stage": stage.get(c.op, c.op) + (f" · part {c.part}" if c.part > 1 else ""), "action": c.action, "text": words(c),
             "why": c.why, "via": c.via} for c in qs[:max(1, min(1000, limit))]]
