"""The troubleshooting guide: a tree of problems the operator narrows down on the kiosk until they reach a fix (what
to do, and the work instruction that shows how). If following it doesn't fix the problem, the operator sends it on:
a machine problem as a maintenance request, a product problem as a quality issue (or whichever the step says). Each
time is kept as a TsRun with the path taken, so the guide's editor sees which problems come up and which fixes don't
work.

Who it goes to: the step's own "send", else the nearest step above it that has one, else the top-level step's area
(machine → Maintenance, product → Quality)."""
from hmi.engine import audit, cmd, execute, need
from plant.models import Machine

from .models import Instruction, TsNode, TsRun

AREA_SEND = {"machine": "maint", "product": "qc"}
SEND_NAMES = dict(TsNode.SEND)


def path_to(n):
    """The steps from the top down to this one."""
    out = []
    while n is not None:
        out.append(n)
        n = n.parent
    return out[::-1]


def send_of(n):
    """Who a step goes to when its fix doesn't work: "maint" or "qc" (see the module's docstring)."""
    p = path_to(n)
    for x in reversed(p):
        if x.send:
            return x.send
    return AREA_SEND.get(p[0].area, "maint")


def shown_on(n, machine_id):
    """Whether a step shows on this machine: in use, and every step above it shows too."""
    for x in path_to(n):
        if not x.active or (x.machines and machine_id not in x.machines):
            return False
    return True


def choices(parent, machine_id, area=None):
    """The steps under one (or the top-level steps of an area) that show on this machine."""
    q = TsNode.objects.filter(parent=parent, active=True)
    if parent is None and area:
        q = q.filter(area=area)
    return [n for n in q.select_related("instruction") if not n.machines or machine_id in n.machines]


def kiosk(node_id, area, machine):
    """What the kiosk's Troubleshoot window shows: the path so far, the choices under the step (or the top-level ones
    for the area), and at a fix: what to do, its instruction, and who it goes to if that doesn't work."""
    mid = machine.pk if machine else None
    n = TsNode.objects.filter(pk=node_id).select_related("instruction").first() if str(node_id or "").isdigit() else None
    if n and not shown_on(n, mid):
        n = None
    area = (path_to(n)[0].area if n else area) or "machine"
    kids = choices(n, mid, area)
    x = n.instruction if n and n.instruction and n.instruction.active and n.instruction.current() else None
    return {"node": n, "path": path_to(n) if n else [], "area": area, "areaName": dict(TsNode.AREAS)[area], "choices": kids,
            "isFix": bool(n) and not kids, "wi": x, "send": send_of(n) if n else AREA_SEND[area],
            "sendName": SEND_NAMES[send_of(n) if n else AREA_SEND[area]]}


def tree(nodes=None, parent=None, runs=None):
    """Every step for the editor, nested: [{"n", "kids", "runs", "sent"}], with how often each was the end of a run in
    the last 30 days and how many of those were sent on."""
    if nodes is None:
        from datetime import timedelta
        from django.db.models import Count, Q
        from django.utils import timezone
        nodes = list(TsNode.objects.select_related("instruction").order_by("sort", "id"))
        since = timezone.now() - timedelta(days=30)
        runs = {r["node"]: r for r in TsRun.objects.filter(t__gte=since, node__isnull=False).values("node").annotate(
            n=Count("id"), sent=Count("id", filter=~Q(outcome="fixed")))}
    return [{"n": n, "kids": tree(nodes, n, runs), "runs": (runs.get(n.pk) or {}).get("n", 0), "sent": (runs.get(n.pk) or {}).get("sent", 0),
             "sendName": SEND_NAMES[send_of(n)]}
            for n in nodes if n.parent_id == (parent.pk if parent else None)]


# ------------------------------------------------------------------ editing (Quality › Work instructions)
@cmd("tsSave", "wi.edit")
def ts_save(p, ctx):
    """Add a step (under another, or at the top) or change one. Kept in the audit log."""
    n = TsNode.objects.filter(pk=p.get("id") or 0).first() if str(p.get("id") or "").isdigit() else None
    title = str(p.get("title") or "").strip()[:160]
    need(title, "Give the step a title: the problem as the operator would say it.")
    if n is None:
        parent = TsNode.objects.filter(pk=p.get("parent") or 0).first() if str(p.get("parent") or "").isdigit() else None
        need(parent or not p.get("parent"), "The step to add under is no longer on file.")
        n = TsNode(parent=parent)
    before = f"{n.title} · {n.fix[:40]} · {n.instruction.doc_no if n.instruction else 'no instruction'}" if n.pk else ""
    n.title = title
    n.hint = str(p.get("hint") or "").strip()[:400]
    n.fix = str(p.get("fix") or "").strip()[:4000]
    if n.parent_id is None:
        need(p.get("area", n.area) in dict(TsNode.AREAS), "Pick Machine or Product.")
        n.area = p.get("area", n.area)
    need(p.get("send", "") in ("", "maint", "qc"), "Pick Maintenance, Quality or As above.")
    n.send = p.get("send", "") or ""
    xid = str(p.get("instruction") or "").strip()
    n.instruction = Instruction.objects.filter(pk=int(xid)).first() if xid.isdigit() else None
    need(not xid or n.instruction, "That work instruction is no longer on file.")
    ids = p.get("machines") if isinstance(p.get("machines"), list) else [i for i in str(p.get("machines") or "").split(",") if i]
    n.machines = list(Machine.objects.filter(pk__in=[int(i) for i in ids if str(i).isdigit()]).values_list("pk", flat=True))
    sort = str(p.get("sort") or "").strip().lstrip("-")
    n.sort = int(p.get("sort")) if sort.isdigit() else n.sort
    if "active" in p:
        n.active = str(p.get("active")) in ("1", "true", "on")
    n.save()
    after = f"{n.title} · {n.fix[:40]} · {n.instruction.doc_no if n.instruction else 'no instruction'}"
    where = " › ".join(x.title for x in path_to(n))
    audit(ctx, f"Troubleshooting guide: {'changed ' + before + ' → ' + after if before else 'added ' + where}")
    return {"msg": f"{n.title} saved.", "data": {"node": n.pk}}


@cmd("tsRemove", "wi.edit")
def ts_remove(p, ctx):
    """Remove a step with nothing under it. One that operators have been through is switched off instead, so the
    times it was used still say where they ended."""
    n = TsNode.objects.filter(pk=p.get("id") or 0).first()
    need(n, "That step is already gone.")
    need(not n.children.exists(), "Remove or move the steps under it first.")
    where = " › ".join(x.title for x in path_to(n))
    if n.runs.exists():
        n.active = False
        n.save(update_fields=["active"])
        audit(ctx, f"Troubleshooting guide: switched off {where} (it has been used)")
        return {"msg": f"{n.title} switched off: operators have used it, so it's kept for their records."}
    n.delete()
    audit(ctx, f"Troubleshooting guide: removed {where}")
    return {"msg": f"{n.title} removed."}


# ------------------------------------------------------------------ the kiosk
def _where(p):
    """(the step picked, the path as titles) — or, from the top of the guide (Something else), no step and the area."""
    n = TsNode.objects.filter(pk=p.get("node") or 0).first() if str(p.get("node") or "").isdigit() else None
    if n:
        return n, [x.title for x in path_to(n)]
    need(not p.get("node"), "That step is no longer in the guide. Start again.")
    need(p.get("area") in AREA_SEND, "Pick Machine or Product first.")
    return None, [f"{dict(TsNode.AREAS)[p['area']]} problem not in the guide"]


def _run(p, ctx, outcome, ticket=None, issue=None):
    from hmi.models import ShiftRun
    n, path = _where(p)
    line = str(p.get("line") or ctx.line or "")[:60]
    need(line, "Which line? Use the line's screen.")
    sh = ShiftRun.objects.filter(line=line, active=True).select_related("mo").first()
    return TsRun.objects.create(node=n, path=path, outcome=outcome, ticket=ticket, issue=issue,
                                notes=str(p.get("notes") or "").strip()[:2000], line=line, shift=sh,
                                mo=sh.mo.number if sh and sh.mo else "", part=sh.mo.part if sh and sh.mo else "", who=ctx.by, t=ctx.now)


@cmd("tsFixed")
def ts_fixed(p, ctx):
    """The fix worked: kept, so the guide's editor sees which fixes work."""
    need(str(p.get("node") or "").isdigit(), "Pick the problem first.")
    r = _run(p, ctx, "fixed")
    audit(ctx, f"Troubleshooting on {r.line}: fixed · {' › '.join(r.path)}")
    return {"msg": "Good. Kept as fixed."}


@cmd("tsSend")
def ts_send(p, ctx):
    """The fix didn't work (or nothing in the guide matched): sent on as a maintenance request or a quality issue, with
    the path taken and the operator's notes."""
    n, path = _where(p)
    notes = str(p.get("notes") or "").strip()[:2000]
    to = send_of(n) if n else AREA_SEND[p["area"]]
    need(n and not choices(n, None) or notes, "Say what's wrong in the notes: it isn't one of the problems listed.")
    trail = " › ".join(path)
    text = (f"Troubleshooting: {trail}. " + ("The guide's fix didn't solve it." if n and n.fix or n and n.instruction_id else "")).strip() + (f" Operator: {notes}" if notes else "")
    if to == "maint":
        r = execute("ticketAdd", {"machine": p.get("line") or ctx.line, "type": "Troubleshooting", "priority": "High", "notes": text}, ctx)
        need(r.get("ok"), r.get("error") or "The maintenance request didn't save.")
        run = _run(p, ctx, "maint", ticket=(r.get("data") or {}).get("id"))
        audit(ctx, f"Troubleshooting on {run.line}: sent to Maintenance · {trail}")
        return {"msg": "Sent to Maintenance as a maintenance request."}
    r = execute("qualityIssue", {"line": p.get("line") or ctx.line, "issue": "Other", "notes": text}, ctx)
    need(r.get("ok"), r.get("error") or "The quality issue didn't save.")
    run = _run(p, ctx, "qc", issue=(r.get("data") or {}).get("id"))
    audit(ctx, f"Troubleshooting on {run.line}: sent to Quality · {trail}")
    return {"msg": "Sent to Quality as a quality issue."}
