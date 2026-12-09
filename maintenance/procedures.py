"""Maintenance › Procedures: fix guides (step by step for a problem) and checklists. Suggested on a work order for its
issue, its equipment (or anything it's under, or the equipment type that follows) or an error code named in it; added
to a work order, the steps become its checklist."""
import re

from hmi.engine import audit, cmd, need
from hmi.models import Ticket

from .models import Asset, Procedure

MAX_STEPS = 60


def _up(a):
    """The asset, everything it's under, and the equipment type pieces they follow: what a procedure can be for."""
    out = set()
    while a:
        out.add(a.pk)
        f = a.follows
        while f:
            out.add(f.pk)
            f = f.parent
        a = a.parent
    return out


def for_ticket(t):
    """The procedures that fit a work order, fix guides first, each with why it fits."""
    ids = _up(t.asset) if t.asset_id else set()
    text = f"{t.type} {t.notes}".lower()
    out = []
    for p in Procedure.objects.filter(active=True).prefetch_related("assets"):
        why = []
        if t.type and t.type in (p.issues or []):
            why.append(f"issue {t.type}")
        on = {a.pk for a in p.assets.all()} & ids
        if on:
            why.append("this equipment")
        code = next((c for c in p.codes or [] if re.search(rf"\b{re.escape(c.lower())}\b", text)), None)
        if code:
            why.append(f"error {code}")
        if why:
            out.append({"p": p, "why": ", ".join(why)})
    out.sort(key=lambda r: (r["p"].kind != "fix", r["p"].name.lower()))
    return out


def read_steps(post):
    """The steps typed on the procedure form: [{text, kind, unit}], blank ones left out."""
    kinds = dict(Procedure.STEP_KINDS)
    out = []
    for text, kind, unit in zip(post.getlist("step_text"), post.getlist("step_kind"), post.getlist("step_unit")):
        text = str(text or "").strip()[:500]
        if text:
            out.append({"text": text, "kind": kind if kind in kinds else "check", "unit": str(unit or "").strip()[:20]})
    return out[:MAX_STEPS]


def _lines(v):
    return list(dict.fromkeys(x.strip()[:80] for x in str(v or "").replace(",", "\n").splitlines() if x.strip()))[:40]


@cmd("procSave", "pm.edit")
def proc_save(p, ctx):
    """Add or change a procedure."""
    pk = str(p.get("id") or "")
    x = Procedure.objects.filter(pk=pk).first() if pk.isdigit() else None
    need(x or not pk, "That procedure is no longer on file.")
    name = str(p.get("name") or "").strip()[:160]
    need(name, "Name the procedure.")
    steps = p.get("steps") if isinstance(p.get("steps"), list) else []
    need(steps, "Add at least one step.")
    x = x or Procedure()
    x.name, x.kind = name, p.get("kind") if p.get("kind") in dict(Procedure.KINDS) else "fix"
    x.description = str(p.get("description") or "").strip()[:4000]
    x.steps, x.issues, x.codes = steps, _lines(p.get("issues")), _lines(p.get("codes"))
    x.active = str(p.get("active", "1")) in ("1", "true", "on")
    x.updated, x.updated_by = ctx.now, ctx.by
    x.save()
    ids = [int(i) for i in (p.get("assets") or []) if str(i).isdigit()]
    x.assets.set(Asset.objects.filter(pk__in=ids))
    audit(ctx, f"Procedures: saved {x.name}")
    return {"msg": f"{x.name} saved.", "data": {"id": x.pk}}


@cmd("procDelete", "pm.edit")
def proc_delete(p, ctx):
    x = Procedure.objects.filter(pk=p.get("id") or 0).first()
    need(x, "That procedure is no longer on file.")
    audit(ctx, f"Procedures: deleted {x.name}")
    x.delete()
    return {"msg": "Procedure deleted. Work orders it was added to keep their steps."}


@cmd("woProcedure", "tickets.work")
def wo_procedure(p, ctx):
    """Add a procedure's steps to a work order's checklist (after any steps it has)."""
    t = Ticket.all_objects.select_for_update().filter(pk=p.get("id") or 0).first()
    need(t, "That work order is no longer on file.")
    need(t.status not in ("Closed", "Cancelled"), "It's closed: reopen it to add steps.")
    x = Procedure.objects.filter(pk=p.get("proc") or 0, active=True).first()
    need(x, "Pick the procedure.")
    have = list(t.checklist or [])
    need(not any(c.get("proc") == x.pk for c in have), f"{x.name} is already on it.")
    t.checklist = have + [{"text": s["text"], "kind": s.get("kind", "check"), "unit": s.get("unit", ""), "proc": x.pk,
                           "procName": x.name, "done": s.get("kind") == "note", "by": "", "t": ""} for s in x.steps]
    t.save(update_fields=["checklist"])
    audit(ctx, f"Maintenance request #{t.id}: added procedure {x.name}")
    return {"msg": f"{x.name}: {len(x.steps)} step{'s' if len(x.steps) != 1 else ''} added to the checklist."}
