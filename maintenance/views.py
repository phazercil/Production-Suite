"""Maintenance: every pending request from the lines (with its status and the parts used on it), what was
completed, planned maintenance (PM schedule and PM history), the inventory, and the parts used on each machine.

  PM schedule   planned maintenance by machine: every so many days, run hours or filters made; what is due, due
                soon and open, with an estimate of when each falls due. Tasks are added and changed here.
  PM history    planned maintenance done, by whom, and whether it was done on time.

People with "Open Maintenance" (Admin › Permissions). Changing the PM schedule needs "PM schedule", logging a job
done needs "Work maintenance requests". PM rules are in hmi/pm.py and hmi/engine.py."""
from datetime import timedelta
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods, require_POST

from hmi import engine, pm
from maintenance.reliability import done
from hmi.models import Downtime, PMTask, Ticket, TicketNote, TicketPhoto
from hmi.views import current_person, touch
from plant import perms
from plant.models import Machine

from .actions import machines
from .models import InventoryItem, InventoryMove

PERM = "section.maintenance"
TABS = [("requests", "Work orders"), ("board", "Board"), ("workload", "Workload"), ("done", "Completed"), ("pm", "PM schedule"), ("history", "PM history"),
        ("windows", "Windows"), ("assets", "Assets"), ("meters", "Meters & readings"), ("calibration", "Calibration"), ("errors", "Error log"),
        ("inventory", "Inventory"), ("machines", "Parts by machine"), ("reliability", "Reliability"), ("procedures", "Repair guides"),
        ("setup", "Maintenance setup")]
# the tab bar in groups, by what the work is (every tab in one group)
TAB_GROUPS = [("Work", ["requests", "board", "workload", "done"]), ("Preventive", ["pm", "history", "windows"]),
              ("Equipment", ["assets", "meters", "calibration", "errors"]), ("Parts", ["inventory", "machines"]),
              ("Reliability", ["reliability"]), ("Setup", ["procedures", "setup", "machine-setup", "parameters", "lists"])]
# plant setup kept here, not in Admin (suite/hosted.py): their own addresses
HOSTED = [("machine-setup", "Machines"), ("parameters", "Machine parameters"), ("lists", "Maintenance lists")]


def maint_tabgroups(current, tabq=None, extra=None):
    """Maintenance's tab bar, the plant setup pages included."""
    from suite.nav import tab_groups
    tabq = tabq or {k: urlencode({"tab": k}) for k, _ in TABS}
    hosted = dict(HOSTED)
    return tab_groups(TAB_GROUPS, TABS + HOSTED, current, lambda k: f"/maintenance/{k}/" if k in hosted else "?" + tabq[k], extra)
PM_ACTIONS = {"pmSave", "pmDelete", "pmDone", "pmOpenNow"}   # posted to the page itself, so a refused PM task form keeps what was typed
STATE = {"due": ("bad", "DUE"), "open": ("warn", "REQUEST OPEN"), "soon": ("warn", "DUE SOON"), "ok": ("ok", "OK"), "off": ("idle", "PAUSED")}
ORDER = {"due": 0, "open": 1, "soon": 2, "ok": 3, "off": 4}
POSTS = {"listReplace", "ticketSet", "itemSave", "itemArchive", "itemStock", "itemUse", "itemUseUndo", "itemPolicy", "itemUseBom", "pmPartSet", "lockout",
         "returnService", "woSet", "woCheck", "laborAdd", "laborDelete", "reserve", "reserveRelease", "assetSave", "assetEvent", "calRecord",
         "assetDelete", "assetSettings", "meterSave", "meterRead", "windowSave", "windowCancel", "caOpen", "ticketAdd", "errorFix", "errorFixDelete", "errorPartSet", "errorPartRemove", "errorCodeOnOff", "typeFrom", "typeLink", "typePush", "typeFollow", "typeUnlink", "assetNumbers", "procDelete", "woProcedure"}
PRIORITY = {"High": 0, "Medium": 1, "Low": 2}


def _gate(request):
    me, note = current_person(request)
    if perms.can(me, PERM):
        touch(request)
        return me, None
    msg = note or (f"{me.name} doesn't have permission to open Maintenance (Admin › Permissions › Open Maintenance)." if me else None)
    return None, render(request, "supervisor/login.html", {"mode": "maintenance", "note": msg, "perm": PERM, "title": "Maintenance",
                                                           "blurb": "Pending requests from the lines, their status and the parts used, planned maintenance, "
                                                                    "and the inventory."})


def _tickets(qs, now):
    tickets = list(qs)
    notes, pics, used = {}, {}, {}
    for n in TicketNote.objects.filter(ticket__in=tickets):
        notes.setdefault(n.ticket_id, []).append(n)
    for p in TicketPhoto.objects.filter(ticket__in=tickets).values("id", "ticket_id"):
        pics.setdefault(p["ticket_id"], []).append(p["id"])
    for m in InventoryMove.objects.filter(ticket__in=tickets, kind="used").select_related("item"):
        used.setdefault(m.ticket_id, []).append(m)
    stops = {}
    for d in Downtime.objects.filter(ticket__in=tickets).order_by("start_time"):   # the stops attached on Call maintenance
        stops.setdefault(d.ticket_id, []).append(d)
    from .models import PMPart
    bom = {}
    for b in PMPart.objects.filter(task_id__in={t.pm_id for t in tickets if t.pm_id}).select_related("item"):
        bom.setdefault(b.task_id, []).append(b)
    mnames = set(Machine.objects.values_list("name", flat=True))
    from .cmms import ticket_cost, ticket_down
    from .models import Reservation, TicketLabor
    labor, resv, occ = {}, {}, {}
    for x in TicketLabor.objects.filter(ticket__in=tickets):
        labor.setdefault(x.ticket_id, []).append(x)
    for r in Reservation.objects.filter(ticket__in=tickets, status="reserved").select_related("item"):
        resv.setdefault(r.ticket_id, []).append(r)
    for o in Ticket.objects.filter(ca__in=tickets).order_by("t"):
        occ.setdefault(o.ca_id, []).append(o)
    return [{"t": t, "notes": notes.get(t.id, []), "photos": pics.get(t.id, []), "used": used.get(t.id, []),
             "labor": labor.get(t.id, []), "resv": resv.get(t.id, []), "occ": occ.get(t.id, []),
             "cost": ticket_cost(t, labor.get(t.id, []), used.get(t.id, [])), "down": round(ticket_down(t, now)), "stops": stops.get(t.id, []),
             "late": bool(t.due and t.status != "Closed" and t.due < timezone.localdate()),
             "bom": bom.get(t.pm_id, []), "bomUsed": any(u.note.startswith("PM parts list") for u in used.get(t.id, [])),
             "isMachine": t.machine in mnames,
             "age": round((now - t.t).total_seconds() / 60),
             "took": round((done(t) - t.t).total_seconds() / 60) if t.status == "Closed" and done(t) else None} for t in tickets]


def techs():
    """Who requests can be assigned to: maintenance people, then shift leads and admins."""
    from plant.models import Person
    return list(Person.objects.filter(active=True, role__in=("maintenance", "lead", "admin")).order_by("role", "name").values_list("name", flat=True))


def _asset_choices():
    from .cmms import asset_tree
    return [(r["a"].pk, ("· " * r["depth"]) + r["a"].name, r["a"].machine) for r in asset_tree() if r["a"].active]


def _list(key):
    return [str(x) for x in (engine.config().get(key) or []) if str(x).strip()]


def schedule(t, machine=""):
    """Every PM task with where it stands, the ones that need doing first (not an equipment type's own: they come due
    on the assets that follow the type)."""
    tasks = PMTask.objects.exclude(asset__template=True)
    if machine:
        tasks = tasks.filter(machine=machine)
    opened = {}
    for x in Ticket.objects.filter(pm__isnull=False).exclude(status="Closed").order_by("t"):
        opened.setdefault(x.pm_id, x)
    rows = []
    from .models import PMPart
    bom = {}
    for b in PMPart.objects.filter(task__in=tasks).select_related("item"):
        bom.setdefault(b.task_id, []).append(b)
    for task in tasks:
        st = pm.status(task, t, opened.get(task.id))
        parts = bom.get(task.id, [])
        rows.append({"task": task, **st, "pill": STATE[st["state"]], "usedTxt": pm.fmt_amount(st["used"], task.unit, task.meter),
                     "parts": parts, "short": [b for b in parts if b.item.qty < b.qty],
                     "everyTxt": pm.fmt_amount(task.every, task.unit, task.meter),
                     "leftTxt": pm.fmt_amount(abs(st["left"]), task.unit, task.meter) + (" over" if st["left"] < 0 else " left")})
    rows.sort(key=lambda r: (ORDER[r["state"]], -r["pct"], r["task"].machine, r["task"].title))
    return rows


def pm_history(t, machine=""):
    rows = []
    for x in pm.history(since=t - timedelta(days=365)):
        task = x.pm
        late = None
        fin = done(x)
        prev = Ticket.objects.filter(pm=task, status="Closed", closed_at__lt=fin).order_by("-closed_at").first() if task and fin else None
        if task and task.unit == "days" and fin:
            start = done(prev) if prev else task.created
            late = (fin - start).total_seconds() / 86400 - task.every
        rows.append({"t": x, "task": task, "late": late, "waited": round((fin - x.t).total_seconds() / 60) if fin else None,
                     "note": (x.repairs.filter(kind="closed").order_by("-t").values_list("text", flat=True).first() or "")})
    return [r for r in rows if r["t"].machine == machine] if machine else rows


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def page(request):
    me, denied = _gate(request)
    if denied:
        return denied
    now = timezone.now()
    q = request.GET
    tab = q.get("tab") if q.get("tab") in dict(TABS) else "requests"
    mach, st = str(q.get("machine") or "")[:60], str(q.get("status") or "")[:20]
    err, form = q.get("err", ""), None
    if request.method == "POST":   # a PM schedule form ("machine" there is the task's own; the list filter comes as "m")
        a = request.POST.get("action") or ""
        mach = str(request.POST.get("m") or "")[:60]
        tab = "pm"
        if a in PM_ACTIONS:
            p = {k: request.POST.get(k) for k in request.POST if k not in ("csrfmiddlewaretoken", "action", "m")}
            if a == "pmSave":
                p["active"] = request.POST.get("active") == "1"
                p["shifts"] = request.POST.getlist("shifts")
                p["also"] = request.POST.getlist("also")
            r = engine.execute(a, p, engine.Ctx(user=me))
            if r.get("ok"):
                return HttpResponseRedirect("/maintenance/?" + urlencode({"tab": "pm", **({"machine": mach} if mach else {}), "msg": r.get("msg") or "Saved."}))
            err = r.get("error") or "That didn't save."
            form = p if a == "pmSave" else None
        else:
            err = "Unknown action."
    ctx = {"mode": "maintenance", "me": me, "tab": tab, "tabs": TABS, "now": now, "msg": q.get("msg", ""), "err": err,
           "fmachine": mach, "fstatus": st, "statuses": Ticket.STATUSES, "machines": machines(),
           "machineChoices": engine.machine_choices(machines()),   # lines, and the machines on them (Barbara › P7 Pleater)
           "canWork": perms.can(me, "tickets.work"), "canStock": perms.can(me, "inventory.edit"),
           "here": request.get_full_path(),
           "items": list(InventoryItem.objects.filter(active=True)),
           "canPlan": perms.can(me, "maint.plan"), "canAssets": perms.can(me, "assets.edit"),
           "techs": techs(), "assetList": _asset_choices(), "today": timezone.localdate(),
           "failures": _list("failureCodes"), "causes": _list("causeCodes"), "remedies": _list("remedyCodes"),
           "counts": {"open": Ticket.objects.filter(status="Open").count(),
                      "work": Ticket.objects.filter(status__in=("Reviewed", "In progress")).count(),
                      "parts": Ticket.objects.filter(status="Waiting on parts").count(),
                      "done": Ticket.objects.filter(status="Closed", closed_at__gte=now - timedelta(days=7)).count()}}
    if tab in ("requests", "done"):
        cancelled = tab == "done" and q.get("show") == "cancelled"   # requests cancelled as entered by mistake, to put one back
        qs = Ticket.objects.exclude(status="Closed") if tab == "requests" else Ticket.all_objects.filter(status="Cancelled") if cancelled \
            else Ticket.objects.filter(status="Closed", closed_at__gte=now - timedelta(days=30))
        ctx["fshow"] = "cancelled" if cancelled else ""
        ctx["nCancelled"] = Ticket.all_objects.filter(status="Cancelled").count()
        if mach:
            qs = qs.filter(machine=mach)
        if st and tab == "requests":
            qs = qs.filter(status=st)
        who = str(q.get("who") or "")[:120]
        if who:
            qs = qs.filter(assigned="" if who == "-" else who)
        rows = _tickets(qs.order_by("-closed_at" if tab == "done" else "t")[:300], now)
        if tab == "requests":
            rows.sort(key=lambda r: (PRIORITY.get(r["t"].priority, 1), r["t"].t))
            down = [r for r in rows if r["t"].priority == "High"]   # line down first, under their own heading
            ctx["groups"] = [("Line down · high priority", down), ("Other requests", [r for r in rows if r["t"].priority != "High"])] if down else [("", rows)]
            from .cmms import suggestions
            ctx["suggest"] = suggestions(now, mach)
            from .actions import config
            ctx["issues"] = [str(x) for x in config().get("issueTypes") or []]
        ctx["rows"], ctx["fwho"] = rows, who
        ctx["reqMachines"] = sorted(set(Ticket.objects.values_list("machine", flat=True)) | set(ctx["machines"]))
        # the work order open in the panel beside the list: the one picked (even if the filters hide it), else the first
        wid = _int(q.get("wo"))
        sel = next((r for r in rows if r["t"].id == wid), None) or (_tickets(Ticket.all_objects.filter(pk=wid), now) or [None])[0] if wid else None
        sel = sel or (ctx.get("groups", [("", rows)])[0][1] or rows or [None])[0]
        ctx["sel"], ctx["woq"] = sel, urlencode([(k, v) for k, v in q.items() if k not in ("wo", "msg", "err")])
        if sel:
            from .models import Procedure
            from .procedures import for_ticket
            from .readiness import for_ticket as ready_for
            ctx["guides"] = for_ticket(sel["t"])
            ctx["procs"] = list(Procedure.objects.filter(active=True).exclude(pk__in=[g["p"].pk for g in ctx["guides"]]))
            sel["ready"] = ready_for(sel["t"])
        if request.headers.get("HX-Target") == "mt-wo":   # a work order picked in the list: just the panel
            return render(request, "maintenance/_wo_panel.html", ctx)
    elif tab == "board":   # the status board: a column per status, a card per work order (drag one to change its status)
        from .readiness import for_ticket as ready_for
        cards = _tickets(Ticket.objects.exclude(status="Closed").filter(**({"machine": mach} if mach else {})).order_by("t")[:400], now)
        cards += _tickets(Ticket.objects.filter(status="Closed", closed_at__gte=now - timedelta(days=7), **({"machine": mach} if mach else {}))
                          .order_by("-closed_at")[:60], now)
        for x in cards:
            x["ready"] = ready_for(x["t"])
        cols = [(k, label, [x for x in cards if x["t"].status == k]) for k, label in Ticket.STATUSES if k != "Cancelled"]
        for _, _, xs in cols:
            xs.sort(key=lambda x: (PRIORITY.get(x["t"].priority, 1), x["t"].due or now.date() + timedelta(days=3650), x["t"].t))
        ctx.update(cols=cols)
    elif tab == "procedures":
        from .actions import config
        from .cmms import asset_tree
        from .models import Procedure
        pid = _int(q.get("p"))
        P = Procedure.objects.filter(pk=pid).first() if pid else None
        ctx.update(procs=list(Procedure.objects.prefetch_related("assets")), P=P, Passet=set(P.assets.values_list("pk", flat=True)) if P else set(),
                   pnew=q.get("p") == "new", kinds=Procedure.KINDS, stepKinds=Procedure.STEP_KINDS, canProc=perms.can(me, "pm.edit"),
                   assetOpts=[(r["a"].pk, ("· " * r["depth"]) + r["a"].name + (f" ({r['a'].tag})" if r["a"].tag else ""), r["a"].machine)
                              for r in asset_tree() if not r["a"].retired],
                   issueOpts=[str(x) for x in config().get("issueTypes") or []])
    elif tab == "inventory":
        month = now - timedelta(days=30)
        show_all = q.get("all") == "1"
        qs = InventoryItem.objects.all() if show_all else InventoryItem.objects.filter(active=True)
        s = str(q.get("q") or "").strip()[:60]
        items = list(qs.prefetch_related("fit_assets").annotate(used30=Sum("moves__qty", filter=Q(moves__kind="used", moves__t__gte=month))))
        kind = q.get("kind") if q.get("kind") in dict(InventoryItem.KINDS) else ""
        if kind:   # spare parts, consumables or tools
            items = [i for i in items if i.kind == kind]
        if s:   # name, part #, location, or a machine or assembly it goes on
            low_s = s.lower()
            items = [i for i in items if any(low_s in str(v).lower() for v in (i.code, i.name, i.part_no, i.location, *i.fits()))]
        on = {}
        for r in InventoryMove.objects.filter(kind="used", item__in=items).values("item_id", "machine").annotate(n=Sum("qty")).order_by("-n"):
            on.setdefault(r["item_id"], []).append((r["machine"], r["n"]))
        from .actions import stock_below_zero
        tree = fit_tree(ctx["machines"])
        edit = int(q.get("edit")) if str(q.get("edit") or "").isdigit() else None
        ctx.update(inv=[{"i": i, "on": on.get(i.pk, []), "fits": i.fits(),
                         # Use on a machine: the machines it goes on first
                         "use": sorted(ctx["machineChoices"], key=lambda c, i=i: not i.fits_machine(c["machine"])),
                         "fitsOn": [m for m in ctx["machines"] if i.fits_machine(m)],
                         "tree": fit_tree(ctx["machines"], i) if i.pk == edit else None} for i in items],
                   fitTree=tree, q=s, showAll=show_all, belowZero=stock_below_zero(), kinds=InventoryItem.KINDS, kind=kind,
                   kindLabel=dict(InventoryItem.KINDS),
                   low=sum(1 for i in items if i.active and i.low),
                   edit=edit,
                   moves=list(InventoryMove.objects.select_related("item", "ticket")[:60]),
                   pending=list(Ticket.objects.exclude(status="Closed").order_by("machine", "t")))
        if _int(q.get("part")):   # one part opened: the list beside it, its Details and Usage history
            from . import parts
            ctx.update(PT=parts.detail(_int(q.get("part")), now), ptab="usage" if q.get("pt") == "usage" else "details")
    elif tab == "pm":
        rows = schedule(now, mach)
        from .readiness import for_tasks
        ready = for_tasks([r["task"] for r in rows])
        for r in rows:
            r["ready"] = ready.get(r["task"].pk)
        from plant.models import Shift, ShiftBreak
        from .models import Meter
        ctx.update(rows=rows, edit=_int(q.get("edit")), canEdit=perms.can(me, "pm.edit"), units=PMTask.UNITS, meterList=list(Meter.objects.filter(active=True)),
                   operatorAt=PMTask.OPERATOR_AT, shiftNames=list(dict.fromkeys(Shift.objects.order_by("sort", "start").values_list("name", flat=True))),
                   breakNames=sorted({b.strip() for b in ShiftBreak.objects.values_list("label", flat=True) if b.strip()}, key=str.lower),
                   alsoMachines=list(Machine.objects.filter(active=True).order_by("name").values_list("name", flat=True)),
                   pmcounts={k: sum(1 for r in rows if r["state"] == k) for k in ("due", "open", "soon")},
                   form={**{k: "" for k in ("machine", "title", "every", "unit", "priority", "steps", "operator_at", "at_break")}, "shifts": [], "also": [], **(form or {})})
    elif tab == "history":
        ctx["hist"] = pm_history(now, mach)
    elif tab == "setup":   # the maintenance lists (the same ones operators and technicians pick from)
        from hmi.commands.settings import MAINT_LISTS
        from hmi.kadmin import LISTS
        cfg = engine.config()
        ctx["lists"] = [{"k": k, "title": t, "help": h, "items": cfg.get(k) or [], "text": "\n".join(cfg.get(k) or [])}
                        for k, t, h in LISTS["maintenance"] + LISTS["checklists"] if k in MAINT_LISTS]
        ctx["canLists"] = perms.can(me, "lists.edit")
    elif tab == "reliability":
        from . import cmms, reliability
        days = _int(q.get("days")) if _int(q.get("days")) in (30, 90, 180, 365) else 90
        ctx.update(R=reliability.build(now, days, mach), days=days, byAsset=cmms.by_asset(now, days, mach), suggest=cmms.suggestions(now, mach))
    elif tab == "workload":
        from .cmms import workload
        ctx["load"] = workload(now)
    elif tab == "assets":
        from . import assets, types
        from .actions import config
        from .cmms import issues_for as cmms_issues
        from .models import Asset, AssetEvent
        sel = Asset.objects.select_related("parent").filter(pk=_int(q.get("a")) or 0).first()
        fq, ff = str(q.get("q") or "").strip()[:60], q.get("f") if q.get("f") in dict(assets.FILTERS) else ""
        sched = schedule(now)
        ctx.update(X=assets.explorer(now, sched, fq, ff, sel), filters=assets.FILTERS, fq=fq, ff=ff, sel=sel,
                   D=assets.detail(sel, now, sched) if sel else None, events=AssetEvent.KINDS, T=types.info(sel) if sel else None,
                   dt=q.get("dt") if q.get("dt") in ("work", "pm", "parts", "events", "cal") else "overview",
                   keep="".join(f"&{k}={quote(v)}" for k, v in (("q", fq), ("f", ff)) if v),
                   issues=cmms_issues(sel, [str(x) for x in config().get("issueTypes") or []]))
        part = {"mt-detail": "_asset_detail.html", "mt-explorer": "_asset_explorer.html"}.get(request.headers.get("HX-Target"))
        if part:   # picking an asset or searching swaps just that panel (the page stays where it is)
            return render(request, "maintenance/" + part, ctx)
    elif tab == "meters":
        from . import assets
        from .models import Meter
        fq = str(q.get("q") or "").strip()[:60]
        selm = Meter.objects.select_related("asset").filter(pk=_int(q.get("m")) or 0).first()
        ctx.update(mrows=assets.meter_list(now, fq, mach), fq=fq, sources=Meter.SOURCES,
                   M=assets.meter_detail(selm, now, schedule(now)) if selm else None)
    elif tab == "calibration":
        from .cmms import calibration_rows
        from .models import Calibration
        ctx.update(cal=calibration_rows(timezone.localdate()), results=Calibration.RESULTS,
                   recent=list(Calibration.objects.select_related("asset")[:50]))
    elif tab == "errors":   # Error log: the codes, and one opened with every time it showed and the replies on file
        from . import errorlog
        days = _int(q.get("days")) if _int(q.get("days")) in errorlog.DAYS else 30
        code = str(q.get("code") or "")[:80]
        on = mach or str(q.get("on") or "")[:60]   # the line the opened code is on
        fq = str(q.get("q") or "")[:80]
        view = q.get("view") if q.get("view") in ("order", "master") else ""
        keep = {k: v for k, v in (("machine", mach), ("days", days), ("q", fq), ("view", view)) if v}
        link = lambda **kw: "?" + urlencode({"tab": "errors", **keep, **kw})   # noqa: E731
        rows = [{**r, "href": link(code=r["code"], on=r["line"])} for r in errorlog.codes(now, days, mach, fq)]
        E = errorlog.detail(code, now, days, on) if code else None
        for x in (E or {}).get("seen", []):
            x["replyHref"] = link(code=code, on=x["e"].line, error=x["e"].pk) + "#reply"
        log = [{**x, "href": link(code=x["key"], on=x["e"].line)} for x in errorlog.in_order(now, days, mach, fq)] if view == "order" else []
        ctx.update(days=days, dayChoices=errorlog.DAYS, fq=fq, code=code, codes=rows, E=E, canReply=perms.can(me, "tickets.work"),
                   pickError=str(q.get("error") or ""), view=view, log=log,
                   master=errorlog.master(mach) if view == "master" else {}, canOff=perms.can(me, "machines.edit"))
        if E:   # the parts that fix it, every machine's, and what can be added
            from plant.models import Machine as _Machine
            from .models import ErrorPart as _ErrorPart, InventoryItem as _Item
            ctx.update(codeTickets=[t for t in Ticket.objects.exclude(codes=[]).order_by("-t")[:500] if code in (t.codes or [])][:20],
                       errParts=list(_ErrorPart.objects.filter(code=code).select_related("item")),
                       partItems=list(_Item.objects.filter(active=True).order_by("name")),
                       machineNames=list(_Machine.objects.order_by("name").values_list("name", flat=True)))
    elif tab == "windows":
        from .models import MaintWindow
        ctx.update(wins=list(MaintWindow.objects.filter(end__gte=now - timedelta(days=7)).select_related("machine", "ticket").order_by("start")),
                   lines=list(Machine.objects.filter(active=True).order_by("sort", "id")),
                   openReq=list(Ticket.objects.exclude(status="Closed").order_by("machine", "t")))
    else:   # parts by machine
        names = list(dict.fromkeys(ctx["machines"] + list(InventoryMove.objects.exclude(machine="").values_list("machine", flat=True).distinct())))
        sel = mach if mach in names else ""
        per = {r["machine"]: r for r in InventoryMove.objects.filter(kind="used").values("machine").annotate(n=Count("id"), last=Max("t"))}
        ctx["mrows"] = [{"m": m, "n": per.get(m, {}).get("n", 0), "last": per.get(m, {}).get("last"),
                         "open": Ticket.objects.filter(machine=m).exclude(status="Closed").count()} for m in names]
        if sel:
            ctx["sel"] = sel
            ctx["byItem"] = list(InventoryMove.objects.filter(kind="used", machine=sel).values("item__name", "item__part_no", "item__unit")
                                 .annotate(n=Sum("qty"), last=Max("t"), times=Count("id")).order_by("-last"))
            ctx["uses"] = list(InventoryMove.objects.filter(kind="used", machine=sel).select_related("item", "ticket")[:200])
    ctx["tabq"] = {k: urlencode({"tab": k}) for k, _ in TABS}
    ctx["tabgroups"] = maint_tabgroups(tab, ctx["tabq"],
                                       {"requests": ctx["counts"]["open"] + ctx["counts"]["work"] + ctx["counts"]["parts"]} if ctx.get("counts") else None)
    if tab in ("pm", "history"):
        ctx["pmq"] = {k: urlencode({"tab": k, **({"machine": mach} if mach else {})}) for k in ("pm", "history")}
    return render(request, "maintenance/page.html", ctx)


@require_POST
def procedure(request):
    """Maintenance › Procedures: save the procedure form (its steps come as lists)."""
    from .procedures import read_steps
    me, denied = _gate(request)
    if denied:
        return denied
    P = request.POST
    p = {"id": P.get("id"), "name": P.get("name"), "kind": P.get("kind"), "description": P.get("description"), "active": P.get("active") or "0",
         "steps": read_steps(P), "issues": "\n".join(P.getlist("issues")), "codes": P.get("codes"), "assets": P.getlist("assets")}
    r = engine.execute("procSave", p, engine.Ctx(user=me))
    q = {"tab": "procedures"}
    if r.get("ok"):
        q.update(p=r["data"]["id"], msg=r.get("msg") or "Saved.")
    else:
        q.update(p=P.get("id") or "new", err=r.get("error") or "That didn't save.")
    return HttpResponseRedirect("/maintenance/?" + urlencode(q))


@require_POST
def do(request, name):
    """A form on the Maintenance page: runs the command, then back to the page with what happened."""
    me, denied = _gate(request)
    if denied:
        return denied
    back = request.POST.get("back") or "/maintenance/"
    if not back.startswith("/maintenance/"):
        back = "/maintenance/"
    if name == "ticketBulk":   # Pending requests: several ticked, one status (and note) for all of them
        r = _bulk_status(request, me)
    elif name not in POSTS:
        r = {"ok": False, "error": "Unknown action."}
    else:
        p = {k: request.POST.get(k) for k in request.POST if k not in ("csrfmiddlewaretoken", "back", "fit_machine", "fit_asset")}
        if name == "ticketAdd":   # New request (Pending requests): the same as the kiosk's, made here
            p = {k: str(request.POST.get(k) or "") for k in ("machine", "type", "priority", "notes")}
        if name == "itemSave" and request.POST.get("fits"):   # the Goes on checklist: every ticked box
            p["fit_machines"], p["fit_assets"] = request.POST.getlist("fit_machine"), request.POST.getlist("fit_asset")
        r = engine.execute(name, p, engine.Ctx(user=me))
        if name == "ticketAdd" and r.get("ok"):
            r["msg"] = _request_photos(request, r, me) or f"Request #{r['data']['id']} added."
    u = urlsplit(back)
    q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k not in ("msg", "err", "edit")]   # the last answer goes
    q.append(("msg", r.get("msg") or "Saved.") if r.get("ok") else ("err", r.get("error") or "That didn't save."))
    if not r.get("ok") and name == "itemSave" and request.POST.get("id"):
        q.append(("edit", str(request.POST.get("id"))))
    anchor = request.POST.get("anchor") or ""
    return HttpResponseRedirect(urlunsplit(("", "", u.path, urlencode(q), anchor)))


ASSET_FIELDS = ("name", "kind", "parent", "machine", "tag", "make", "model", "serial", "installed", "status", "retired", "cal_every",
                "cal_spec", "notes")


@require_http_methods(["GET", "POST"])
def asset_form(request):
    """Maintenance › Assets › Add / Edit asset, shown in the page's side panel. A form that can't be saved comes back
    as it was typed, with what's wrong under each field. Taking an asset out of service or retiring it asks first."""
    from . import cmms
    from .models import Asset
    me, denied = _gate(request)
    if denied:
        return denied
    if not perms.can(me, "assets.edit"):
        return HttpResponse("Adding and changing assets needs the Assets, meters and calibration permission (Admin › Permissions).", status=403)
    src = request.POST if request.method == "POST" else request.GET
    a = Asset.objects.select_related("parent").filter(pk=_int(src.get("id")) or 0).first()
    errors, ask = {}, False
    if request.method == "POST":
        v = {f: str(request.POST.get(f) or "").strip() for f in ASSET_FIELDS}
        errors = cmms.asset_problems(v, a)[0]
        ask = v["status"] in ("out", "retired") and (a.state if a else "in") in ("in", "hold")
        if ask and request.POST.get("confirm") != "1":
            errors["status"] = ("Tick the box below to confirm. " + ("Retiring it" if v["status"] == "retired" else "Taking it out of service")
                                + " keeps all of its history; it stops being offered for new requests and parts.")
        v["specs"], v["issues"] = cmms.read_specs(request.POST), cmms.read_issues(request.POST.get("issues"))
        if not errors:
            r = engine.execute("assetSave", {**v, **({"id": a.pk} if a else {})}, engine.Ctx(user=me))
            if r.get("ok"):
                resp = HttpResponse(status=204)   # saved: the page reloads on that asset, with what happened
                resp["HX-Redirect"] = "/maintenance/?" + urlencode({"tab": "assets", "a": r["data"]["id"], "msg": r.get("msg") or "Saved.",
                                                                   **{k: request.POST.get(k) for k in ("q", "f") if request.POST.get(k)}})
                return resp
            errors["form"] = r.get("error") or "That didn't save."
    elif a:
        v = {**{f: getattr(a, f, "") or "" for f in ASSET_FIELDS}, "parent": a.parent_id or "", "machine": "" if a.parent_id else a.machine,
             "installed": a.installed.isoformat() if a.installed else "", "retired": a.retired.isoformat() if a.retired else "",
             "status": "in" if a.state == "hold" else a.state, "cal_every": a.cal_every or "", "specs": a.specs, "issues": a.issues}
    else:   # a new one: under the asset it was added from, or on the machine picked
        par = Asset.objects.filter(pk=_int(request.GET.get("parent")) or 0).first()
        v = {**{f: "" for f in ASSET_FIELDS}, "parent": par.pk if par else "", "machine": "" if par else str(request.GET.get("machine") or ""),
             "kind": "component" if par else "machine", "status": "in"}
    skip = cmms.below(a.pk) if a else set()
    parents = {}
    for r in cmms.asset_tree():   # where it can go: not itself or anything under it, nor a retired asset (unless it's there now)
        x = r["a"]
        if x.pk not in skip and (not x.retired or str(x.pk) == str(v["parent"])):
            parents.setdefault(x.machine, []).append((x.pk, "· " * r["depth"] + x.name + (f" ({x.tag})" if x.tag else "")))
    return render(request, "maintenance/_asset_form.html",
                  {"a": a, "v": v, "errors": errors, "ask": ask, "kinds": Asset.KINDS, "parents": parents, "machines": machines(),
                   "specRows": cmms.spec_rows(v.get("specs")), "issuesText": "\n".join(v.get("issues") or []),
                   "inherited": cmms.issues_for(a.parent if a else Asset.objects.filter(pk=_int(v.get("parent")) or 0).first(), []),
                   "q": src.get("q", ""), "f": src.get("f", ""), "blockers": cmms.delete_blockers(a) if a else [],
                   "unused": cmms.unused(a) if a else None})


@require_http_methods(["GET", "POST"])
def asset_copy(request):
    """Maintenance › Assets › Copy to…, in the side panel: copy an asset and everything under it to another line, or
    under an asset there, with its meters, PM tasks and spare parts if ticked."""
    from hmi.models import PMTask
    from . import cmms
    from .models import Asset, InventoryItem, Meter
    me, denied = _gate(request)
    if denied:
        return denied
    if not perms.can(me, "assets.edit"):
        return HttpResponse("Copying assets needs the Assets, meters and calibration permission (Admin › Permissions).", status=403)
    src = request.POST if request.method == "POST" else request.GET
    a = Asset.objects.filter(pk=_int(src.get("id")) or 0).first()
    if not a:
        return HttpResponse("That asset is no longer on file. Reload the page.", status=404)
    err = ""
    what = "pm" if src.get("what") == "pm" else "asset"
    if request.method == "POST":
        if what == "pm":   # only its PM tasks, onto an asset that's already there
            r = engine.execute("assetCopyPm", {"id": a.pk, "to": request.POST.get("to", "")}, engine.Ctx(user=me))
        else:
            r = engine.execute("assetCopy", {"id": a.pk, "to": request.POST.get("to", ""),
                                             **{k: request.POST.get(k) == "1" for k in ("meters", "pm", "spares")}}, engine.Ctx(user=me))
        if r.get("ok"):
            resp = HttpResponse(status=204)   # copied: the page opens the copy, with what was copied
            resp["HX-Redirect"] = "/maintenance/?" + urlencode({"tab": "assets", "a": r["data"]["id"], "msg": r.get("msg") or "Copied."})
            return resp
        err = r.get("error") or "That wasn't copied."
    plan = cmms.copy_plan(a)
    ids = [x.pk for x in plan]
    skip = cmms.below(a.pk)
    places = {}
    for r in cmms.asset_tree():   # under an asset on another line (or this one), never under itself or what's under it
        x = r["a"]
        if (x.pk not in skip or (what == "pm" and x.pk != a.pk)) and not x.retired and not x.template:
            places.setdefault(x.machine, []).append((f"a:{x.pk}", "· " * (r["depth"] + 1) + x.name))
    counts = {"kids": len(plan) - 1, "meters": Meter.objects.filter(asset_id__in=ids, active=True).count(),
              "pm": PMTask.objects.filter(asset_id__in=ids, active=True).count(),
              "spares": InventoryItem.objects.filter(fit_assets__in=ids).distinct().count()}
    return render(request, "maintenance/_asset_copy.html",
                  {"a": a, "plan": plan, "counts": counts, "machines": [m for m in machines()], "places": places,
                   "to": src.get("to", ""), "err": err, "posted": request.method == "POST", "p": request.POST, "what": what,
                   "ownPm": PMTask.objects.filter(asset=a, active=True).count()})


def _bulk_status(request, me):
    """Each ticked request set to the status picked, one at a time through ticketSet (each with its own checks, so
    one that can't be completed yet doesn't stop the others). What happened, in one message."""
    ids = [int(x) for x in request.POST.getlist("id") if str(x).isdigit()][:200]
    st = str(request.POST.get("status") or "")
    if not ids:
        return {"ok": False, "error": "Tick the requests to change first."}
    if st not in dict(Ticket.STATUSES):
        return {"ok": False, "error": "Pick the status to set."}
    done, refused = [], []
    for i in ids:
        r = engine.execute("ticketSet", {"id": i, "status": st, "note": str(request.POST.get("note") or "")}, engine.Ctx(user=me))
        (done if r.get("ok") else refused).append((i, r.get("error", "")))
    label = dict(Ticket.STATUSES)[st].split(" (")[0]
    msg = f"{len(done)} request{'s' if len(done) != 1 else ''} set to {label}." if done else ""
    if refused:
        msg += (" " if msg else "") + "Not changed: " + "; ".join(f"#{i}: {e}" for i, e in refused[:5]) + (f" and {len(refused) - 5} more" if len(refused) > 5 else "")
    return {"ok": bool(done), "msg": msg, "error": msg}


def _request_photos(request, r, me):
    """The pictures picked on New request, kept with it (as the kiosk does). A message when one couldn't be read."""
    from hmi import photos
    from hmi.kscreen import PHOTO_LIMIT
    files = request.FILES.getlist("photo")[:PHOTO_LIMIT]
    if not files:
        return ""
    t = Ticket.objects.get(pk=r["data"]["id"])
    bad = 0
    for f in files:
        try:
            if f.size > photos.MAX_BYTES:
                raise photos.PhotoError("too large")
            photos.add(t, f.read(), me.name if me else "", timezone.now())
        except photos.PhotoError:
            bad += 1
    n = len(files) - bad
    return (f"Request #{t.id} added" + (f" with {n} picture{'s' if n != 1 else ''}" if n else "")
            + (f"; {bad} picture{'s' if bad != 1 else ''} couldn't be read" if bad else "") + ".")


def fit_tree(names, item=None):
    """The Goes on checklist: each machine with its equipment, assemblies and components (Maintenance › Assets) under it, in
    tree order, ticked where item goes."""
    from .models import Asset
    on_m = set(item.fit_machines or []) if item else set()
    on_a = {a.pk for a in item.fit_assets.all()} if item else set()
    assets = list(Asset.objects.filter(active=True, kind__in=("machine", "assembly", "component")).select_related("parent"))   # not gauges
    kids = {}
    for a in assets:
        kids.setdefault((a.machine, a.parent_id if a.parent_id in {b.pk for b in assets} else None), []).append(a)
    out = []
    for m in dict.fromkeys(list(names) + sorted({a.machine for a in assets})):
        rows = []

        def walk(parent, depth, m=m, rows=rows):
            for a in sorted(kids.get((m, parent), []), key=lambda a: a.name.lower()):
                rows.append({"id": a.pk, "name": a.name, "kind": a.get_kind_display(), "depth": depth, "on": a.pk in on_a})
                walk(a.pk, depth + 1)
        walk(None, 0)
        out.append({"machine": m, "on": m in on_m, "assets": rows})
    return out


@require_http_methods(["GET"])
def reorder_csv(request):
    """Maintenance › Inventory › Reorder list: every item at or below its reorder point (or below zero)."""
    import csv

    from django.http import HttpResponse
    me, denied = _gate(request)
    if denied:
        return denied
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="reorder-{timezone.localdate().isoformat()}.csv"'
    w = csv.writer(resp)
    w.writerow(["Item", "Part #", "Location", "On hand", "Unit", "Reorder at", "Used last 30 days", "Used on"])
    month = timezone.now() - timedelta(days=30)
    for i in InventoryItem.objects.filter(active=True):
        if not i.low:
            continue
        used = InventoryMove.objects.filter(item=i, kind="used", t__gte=month).aggregate(n=Sum("qty"))["n"] or 0
        on = ", ".join(sorted(set(InventoryMove.objects.filter(item=i, kind="used").values_list("machine", flat=True)))[:8])
        w.writerow([i.name, i.part_no, i.location, f"{i.qty:g}", i.unit, "" if i.min_qty is None else f"{i.min_qty:g}", f"{used:g}", on])
    return resp
