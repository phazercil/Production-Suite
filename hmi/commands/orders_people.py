"""Orders from S2K, people from Paycom, users, extra breaks and the people list."""
import re
from datetime import timedelta

from hmi import engine
from hmi.engine import Need, audit, cmd, log, need, notify, refresh_schedule, settings_obj, to_number
from hmi.models import SavedQuery
from plant import perms
from plant.models import Machine, Person
from plant.util import ms


def import_mos(ctx, rows, source="s2k"):
    """Open MOs from S2K: new ones added and merged into their orders (one MO per stage, plant/mofamily.py), a
    newer revision of one on file updates it. A bad row is skipped; the rest still come in. The pull runs every few
    minutes, so the planner is told about a bad row once, and again only when the bad rows change. An MO closed here that S2K
    still lists, or one with nothing left to make, is left out without a warning (left_out says so on the connection)."""
    from django.core.cache import cache

    from plant import mofamily
    left = {}
    added, updated, _ = mofamily.upsert(rows, source, left)
    ctx.left = left
    if updated:
        log.info("MO import updated %s MOs to S2K's latest revision", updated)
    if added:
        notify(f"{added} new MO{'s' if added > 1 else ''} from S2K are waiting in the Scheduler", "planner")
        audit(ctx, f"Imported {added} MOs")
    if added:
        from hmi.commands import pending
        pending.tell_planner()
    if source == "s2k":   # what S2K cut from an order comes off the rest that's on hold
        from scheduler.onhold import follow_s2k
        if follow_s2k(ctx):
            refresh_schedule("a smaller quantity from S2K")
    bad, key = left["bad"], f"moimport:bad:{source}"
    if bad and (source != "s2k" or cache.get(key) != bad):
        words = _some(bad, "; ")
        log.warning("MO import skipped %s row%s: %s", len(bad), "" if len(bad) == 1 else "s", words)
        notify(f"{len(bad)} MO row{'s' if len(bad) > 1 else ''} from S2K skipped. {words}", "planner")
    cache.set(key, bad, None)
    return added


def _some(items, sep=", "):
    return sep.join(items[:5]) + (f" and {len(items) - 5} more" if len(items) > 5 else "")


def left_out(ctx):
    """What the last import left out, for the S2K connection's detail ("" when nothing)."""
    x = getattr(ctx, "left", None) or {}
    return "".join(f" · {text}: {_some(x[k], sep)}" for k, text, sep in (("bad", "skipped", "; "), ("closed", "closed here, still open in S2K", ", "),
                                                                         ("done", "nothing left to make", ", ")) if x.get(k))


@cmd("importMOs", "schedule.edit")
def cmd_import(p, ctx):
    n = import_mos(ctx, p.get("list"), "import")
    return {"msg": f"{n} new MO{'s' if n != 1 else ''} added to the Scheduler" if n else "No new MOs found"}


def s2k_rows():
    """Open MOs from S2K: from the read-only S2K database (saved query) or from the export URL."""
    s = settings_obj().settings
    if s.get("s2kSource") == "db":
        q = SavedQuery.objects.filter(name="s2k_mos").first()
        if not q:
            raise engine.integrations.ConnError("Save the S2K query in Admin › Connections › S2K first.")
        rows, truncated = engine.integrations.s2k_db_rows(q.sql)
        if truncated:
            log.warning("S2K query returned more than 5000 rows; only the first 5000 were read")
        return rows
    if s.get("s2kSource") == "api":
        return engine.integrations.s2k_api_rows()
    if not s.get("s2kUrl"):
        raise engine.integrations.ConnError("Set the S2K export URL in Admin › Connections first.")
    rows = engine.integrations.get_json(s["s2kUrl"])
    if not isinstance(rows, list):
        raise engine.integrations.ConnError("S2K did not send a list of MOs.")
    return rows


def s2k_on(s):
    src = s.get("s2kSource")
    return engine.integrations.s2k_db_ready() if src == "db" else engine.integrations.s2k_api_ready() if src == "api" else bool(s.get("s2kUrl"))


@cmd("s2kPull", "schedule.edit")
def s2k_pull(p, ctx):
    try:
        rows = s2k_rows()
    except engine.integrations.ConnError as e:
        raise Need(str(e))
    n = import_mos(ctx, rows)
    engine.integrations.set_conn("s2k", True, f"{len(rows)} rows · {n} new" + left_out(ctx))
    return {"msg": f"{n} new MOs from S2K" if n else "No new MOs in S2K"}


def apply_people(ctx, rows):
    need(isinstance(rows, list), "The people list must be a JSON list of people.")
    add = upd = 0
    for r in rows:
        if not isinstance(r, dict) or not r.get("id") or not r.get("name"):
            continue
        u = Person.objects.filter(ext_id=str(r["id"])).first()
        r = dict(r, name=str(r["name"])[:120])
        if u:
            u.name = r["name"]
            if r.get("role") in ("operator", "maintenance", "lead", "admin"):
                u.role = r["role"]
            if r.get("pin") and not Person.objects.filter(pin__iexact=str(r["pin"])).exclude(pk=u.pk).exists():
                u.pin = str(r["pin"])[:12]
            u.save()
            upd += 1
        else:
            u = Person.objects.create(ext_id=str(r["id"]), name=r["name"], role=r.get("role") if r.get("role") in ("operator", "maintenance", "lead", "admin") else "operator",
                                      pin=str(r.get("pin") or "")[:12] if r.get("pin") and not Person.objects.filter(pin__iexact=str(r["pin"])[:12]).exists() else "",
                                      source="list")
            add += 1
        u.trained.set(Machine.objects.filter(name__in=r.get("trained") or []))
    if add:
        audit(ctx, f"People list: {add} added, {upd} updated")
    return f"{add} added, {upd} updated"


@cmd("peoplePull", "team.import")
def people_pull(p, ctx):
    url = settings_obj().settings.get("peopleUrl")
    need(url, "Set the people list URL in Admin › Connections first.")
    msg = apply_people(ctx, engine.integrations.get_json(url))
    engine.integrations.set_conn("people", True, msg)
    return {"msg": "People list: " + msg}


def apply_paycom(ctx, employees, stale=False):
    st = settings_obj()
    P = st.settings["paycom"]

    def inc(v, f, exact=False):
        lst = [x.strip().lower() for x in str(f or "").split(",") if x.strip()]
        v = " ".join(str(v or "").lower().split())
        return not lst or any((x == v) if exact else (x in v) for x in lst)

    if not isinstance(employees, list):
        raise Need("Paycom did not send an employee list. Nobody was changed.")
    lst = [e for e in employees if isinstance(e, dict) and e.get("code") and inc(e.get("department"), P.get("dept")) and inc(e.get("position"), P.get("position"), bool(P.get("positionExact")))]
    known = Person.objects.filter(source="paycom", active=True).count()
    if known and (not lst or len(lst) < known * 0.5):
        P["msg"] = (f"Paycom sent {len(lst)} matching people but {known} are active here, so nothing was changed. "
                    "Check the department and position filters, or Paycom itself.")
        st.save(update_fields=["settings"])
        raise Need(P["msg"])
    seen, add, upd, off, back, no_pin = set(), 0, 0, 0, 0, 0
    for e in lst:
        seen.add(e["code"])
        u = Person.objects.filter(eecode=e["code"]).first()
        if u:
            was = u.active
            u.name, u.dept, u.position, u.active, u.left_list = (str(e["name"])[:120], str(e.get("department") or "")[:120],
                                                                 str(e.get("position") or "")[:120], bool(e.get("active")), False)
            u.save()
            off += was and not u.active
            back += (not was) and u.active
            upd += 1
            continue
        if not e.get("active"):
            continue
        pin = e.get("badge") if P.get("pinFrom") == "badge" else e["code"] if P.get("pinFrom") == "code" else ""
        ok = bool(pin) and not Person.objects.filter(pin__iexact=str(pin)).exists()
        no_pin += not ok
        Person.objects.create(name=str(e["name"])[:120], pin=str(pin)[:12] if ok else "", role="operator", eecode=str(e["code"])[:40], source="paycom",
                              dept=str(e.get("department") or "")[:120], position=str(e.get("position") or "")[:120])
        add += 1
    for u in Person.objects.filter(source="paycom", active=True).exclude(eecode__in=seen):
        u.active, u.left_list = False, True
        u.save()
        off += 1
    P["last"] = ms(ctx.now)
    P["msg"] = (f"{len(lst)} matched · {add} added · {upd} checked · {off} set inactive" + (f" · {back} back to active" if back else "") +
                (f" · {no_pin} need a PIN" if no_pin else "") + (" · Paycom unreachable, used the last list" if stale else ""))
    st.save(update_fields=["settings"])
    if add or off or back:
        audit(ctx, "Paycom import: " + P["msg"])
        if add:
            notify(f"{add} new operator{'s' if add > 1 else ''} imported from Paycom — set their training", "team")
    return P["msg"]


@cmd("paycomImport", "team.import")
def paycom_import(p, ctx):
    need(engine.integrations.paycom_ready(), "Paycom is not set up. Add PAYCOM_SID and PAYCOM_TOKEN to the server .env.")
    return {"msg": "Paycom: " + apply_paycom(ctx, engine.integrations.paycom_employees())}


@cmd("paycomPositions", "connections.edit")
def paycom_positions(p, ctx):
    """Every position title Paycom has for active employees (in the department filter), with how many people hold it."""
    from collections import Counter
    need(engine.integrations.paycom_ready(), "Paycom is not set up. Add PAYCOM_SID and PAYCOM_TOKEN to the server .env.")
    P = settings_obj().settings.get("paycom") or {}
    depts = [x.strip().lower() for x in str(P.get("dept") or "").split(",") if x.strip()]
    c = Counter()
    for e in engine.integrations.paycom_employees():
        if not e.get("active") or (depts and not any(d in str(e.get("department") or "").lower() for d in depts)):
            continue
        c[" ".join(str(e.get("position") or "").split()) or "(no position)"] += 1
    return {"data": sorted(c.items(), key=lambda x: (-x[1], x[0].lower()))}


@cmd("paycomPositionsSet", "connections.edit")
def paycom_positions_set(p, ctx):
    pos = [" ".join(str(x).split()) for x in (p.get("positions") or []) if str(x).strip() and str(x) != "(no position)"]
    need(all("," not in x and len(x) <= 120 for x in pos), "A position title can't contain a comma.")
    st = settings_obj()
    P = st.settings.setdefault("paycom", {})
    P["position"], P["positionExact"] = ", ".join(pos), bool(pos)
    st.save(update_fields=["settings"])
    audit(ctx, "Paycom import limited to positions: " + (", ".join(pos) if pos else "all positions"))
    return {"msg": f"Importing {len(pos)} position{'s' if len(pos) != 1 else ''}" if pos else "Importing every position"}


@cmd("paycomFields", "connections.edit")
def paycom_fields(p, ctx):
    need(engine.integrations.paycom_ready(), "Paycom is not set up. Add PAYCOM_SID and PAYCOM_TOKEN to the server .env.")
    return {"data": engine.integrations.paycom_fields()}


@cmd("userAdd", "team.manage")
def user_add(p, ctx):
    name, pin = str(p.get("name") or "").strip(), str(p.get("pin") or "").strip()
    need(name and pin, "Name and PIN are both needed.")
    need(re.match(r"^[A-Za-z0-9]{3,12}$", pin), "PINs are 3–12 letters or digits.")
    need(not Person.objects.filter(pin__iexact=pin).exists(), "That PIN is already used.")
    role = p.get("role") if p.get("role") in ("operator", "maintenance", "lead", "admin") else "operator"
    need(role != "admin" or perms.can(ctx.user, "permissions.manage"), "Only someone who manages permissions can add an Admin.")
    Person.objects.create(name=name, pin=pin, role=role)
    audit(ctx, f"Added {name}")


@cmd("userSet", "team.manage")
def user_set(p, ctx):
    u = Person.objects.filter(pk=p.get("id")).first()
    need(u, "Person not found.")
    f, v = p.get("f"), p.get("v")
    need(u.role != "admin" or perms.can(ctx.user, "permissions.manage") or f == "train", "Only someone who manages permissions can change an Admin's login.")
    if f == "name":
        v = " ".join(str(v or "").split())
        need(v, "Type a name.")
        need(len(v) <= 120, "Names can be up to 120 characters.")
        if v != u.name:
            audit(ctx, f"Renamed {u.name} to {v}")
            u.name = v
    elif f == "role":
        need(v in ("operator", "maintenance", "lead", "admin"), "Unknown role.")
        need(v != "admin" or perms.can(ctx.user, "permissions.manage"), "Only someone who manages permissions can make someone an Admin.")
        need(not (u.role == "admin" and v != "admin" and Person.objects.filter(role="admin", active=True).count() < 2),
             "This is the only Admin. Make someone else an Admin first.")
        u.role = v
        audit(ctx, f"{u.name} role set to {dict(Person.ROLES)[v].lower() if v != 'admin' else 'Admin'}")
    elif f == "train":
        m = Machine.objects.filter(name=(v or {}).get("line")).first()
        need(m, "Unknown machine.")
        (u.trained.add if v.get("on") else u.trained.remove)(m)
        audit(ctx, f"{u.name} {'trained' if v.get('on') else 'untrained'} on {m.name}")
    elif f == "pin":
        v = str(v or "").strip()
        need(not v or re.match(r"^[A-Za-z0-9]{3,12}$", v), "PINs are 3–12 letters or digits.")
        need(not v or not Person.objects.filter(pin__iexact=v).exclude(pk=u.pk).exists(), "Someone else already uses that PIN.")
        u.pin = v
        audit(ctx, f"PIN {'set' if v else 'cleared'} for {u.name}")
    elif f == "active":
        need(u.pk != ctx.user.pk, "You cannot deactivate yourself.")
        need(v or u.role != "admin" or Person.objects.filter(role="admin", active=True).count() > 1,
             "This is the only Admin. Make someone else an Admin first.")
        u.active = bool(v)
        audit(ctx, f"{u.name} set {'active' if u.active else 'inactive'}")
    else:
        raise Need("Unknown field.")
    u.save()


@cmd("extraBreakAdd", "lists.edit")
def extra_break_add(p, ctx):
    """Schedule an extra break: at a time of day, for some minutes, on one day or every day up to a date, on every
    line or only some. Runs pause through it, stops in it aren't downtime, and the lines' operators are told."""
    from datetime import date as _date

    from plant.models import ExtraBreak
    from plant.util import local

    def day(v, label):
        try:
            return _date.fromisoformat(str(v or "").strip())
        except ValueError:
            raise Need(f"Pick the {label}.")
    d = day(p.get("day"), "day")
    until = day(p.get("until"), "last day") if str(p.get("until") or "").strip() else None
    today = local(ctx.now).date()
    need(d >= today, "Pick today or a later day.")
    need(not until or until >= d, "The last day can't be before the first day.")
    need(not until or (until - d).days <= 92, "Repeat it for up to three months at a time.")
    start = str(p.get("start") or "").strip()
    need(re.match(r"^([01]\d|2[0-3]):[0-5]\d$", start), "Pick the start time.")
    need(until or d > today or start > local(ctx.now).strftime("%H:%M"), "That time has already passed today. Pick a later time or day.")
    mins = to_number(p.get("minutes"))
    need(mins is not None and mins == int(mins) and 1 <= mins <= 240, "Minutes must be a whole number from 1 to 240.")
    label = " ".join(str(p.get("label") or "").split())[:60] or "Break"
    names = [str(x) for x in (p.get("machines") or []) if str(x).strip()]
    ms_ = list(Machine.objects.filter(name__in=names))
    need(len(ms_) == len(set(names)), "One of those machines isn't on the list any more.")
    for y in ExtraBreak.objects.filter(day=d, until=until, start=start, minutes=int(mins)).prefetch_related("machines"):
        need({m.pk for m in y.machines.all()} != {m.pk for m in ms_}, "That break is already scheduled.")
    x = ExtraBreak.objects.create(day=d, until=until, start=start, minutes=int(mins), label=label, by=ctx.by, t=ctx.now)
    x.machines.set(ms_)
    from suite.templatetags.suite import clock
    from datetime import datetime as _dt
    s0 = _dt(2000, 1, 1, int(start[:2]), int(start[3:]))
    when = (f"{clock(s0)}–{clock(s0 + timedelta(minutes=int(mins)))}" +
            (" today" if d == today and not until else f" on {d:%a} {d.month}/{d.day}" if not until
             else f" every day {d.month}/{d.day}–{until.month}/{until.day}"))
    lines = [m.name for m in ms_] or list(Machine.objects.filter(Machine.kiosk_q(), active=True).values_list("name", flat=True))
    audit(ctx, f"Extra break \"{label}\" {when}, {int(mins)} min, " + (", ".join(m.name for m in ms_) if ms_ else "every line"))
    notify(f"{label}: {when}, added by {ctx.by}", "break", lines=[m.name for m in ms_] or None, go="schedule")
    refresh_schedule(f"{ctx.by} (extra break)")
    return {"msg": f"{label} scheduled {when}", "data": {"id": x.pk, "lines": lines}}


@cmd("extraBreakDel", "lists.edit")
def extra_break_del(p, ctx):
    from plant.models import ExtraBreak
    x = ExtraBreak.objects.filter(pk=p.get("id"), cancelled_at__isnull=True).prefetch_related("machines").first()
    need(x, "That break is already gone.")
    names = [m.name for m in x.machines.all()]
    audit(ctx, f"Removed extra break \"{x.label}\" {x.start} on {x.day}")
    from suite.templatetags.suite import clock
    from datetime import datetime as _dt
    at = clock(_dt(2000, 1, 1, int(x.start[:2]), int(x.start[3:5])))
    notify(f"{x.label} at {at} on {x.day:%a} {x.day.month}/{x.day.day} was cancelled by {ctx.by}", "break", lines=names or None, go="schedule")
    from plant.util import at_wall
    first = at_wall(x.day, int(x.start[:2]) * 60 + int(x.start[3:5]))
    if first > ctx.now:
        x.delete()   # it never happened: nothing to keep
    else:            # some of its times are past: they stay on record (and stops then stay planned); the rest are off
        x.cancelled_at, x.cancelled_by = ctx.now, ctx.by
        x.save(update_fields=["cancelled_at", "cancelled_by"])
    refresh_schedule(f"{ctx.by} (extra break removed)")
    return {"msg": "Break removed"}


@cmd("personSave", "team.manage")
def person_save(p, ctx):
    """Everything from a person's Edit dialog at once: only the fields that changed are written, and if any of them
    is refused nothing is saved."""
    u = Person.objects.select_for_update().filter(pk=p.get("id")).first()
    need(u, "Person not found.")
    changed = 0
    for f in ("name", "role", "pin"):
        if f in p and str(p.get(f) or "").strip() != str(getattr(u, f) or "").strip():
            user_set({"id": u.pk, "f": f, "v": p.get(f)}, ctx)
            u.refresh_from_db()
            changed += 1
    if "active" in p and u.source != "paycom" and bool(p.get("active")) != u.active:
        user_set({"id": u.pk, "f": "active", "v": bool(p.get("active"))}, ctx)
        u.refresh_from_db()
        changed += 1
    if isinstance(p.get("trained"), list):
        want = {str(x) for x in p["trained"]}
        have = set(u.trained.values_list("name", flat=True))
        for m in Machine.objects.filter(active=True):
            if (m.name in want) != (m.name in have):
                user_set({"id": u.pk, "f": "train", "v": {"line": m.name, "on": m.name in want}}, ctx)
                changed += 1
    return {"msg": f"Saved {u.name}" if changed else "No changes to save"}
