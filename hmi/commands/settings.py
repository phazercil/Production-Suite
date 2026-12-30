"""Admin lists, rules and settings, permissions, updates, the network lock, and configuration import and reset."""
from django.db import transaction

from hmi.engine import LISTS, Need, _list, audit, cmd, need, notify, settings_obj, to_number
from hmi.models import ChangeoverCache, Downtime, Event, LineState, MachineError, MoRun, Notice, PpmReading, QCCheck, RollTag, ShiftNote, ShiftRun, Ticket, ToolingCache
from plant import netsafety, perms
from plant import specs as on_file
from plant.models import DEFAULT_CONFIG, Machine, MO, Person, part_key


@cmd("listAdd", "lists.edit")
def list_add(p, ctx):
    st, L = _list(p.get("k"))
    v = str(p.get("v") or "").strip()
    need(v, "Type the new item.")
    need(v.lower() not in [x.lower() for x in L], f'"{v}" is already on the list.')
    L.append(v)
    st.save(update_fields=["config"])
    audit(ctx, f'Added "{v}" to {p['k']}')


def _item(L, p):
    """The item a list screen acted on: its position, checked against the text the screen showed ("was") so a screen
    that wasn't refreshed can't change the item that moved into that place."""
    i = to_number(p.get("i"))
    ok = i is not None and float(i).is_integer() and 0 <= i < len(L)
    need(ok and (p.get("was") is None or L[int(i)] == str(p.get("was"))), "The list changed on another screen. Refresh and try again.")
    return int(i)


@cmd("listDel", "lists.edit")
def list_del(p, ctx):
    st, L = _list(p.get("k"))
    i = _item(L, p)
    need(len(L) > 1, "Keep at least one item on this list.")
    v = L.pop(i)
    st.save(update_fields=["config"])
    audit(ctx, f'Removed "{v}" from {p['k']}')
    return {"msg": f'Removed "{v}"'}


@cmd("listMove", "lists.edit")
def list_move(p, ctx):
    st, L = _list(p.get("k"))
    i = _item(L, p)
    j = i + (1 if to_number(p.get("d")) == 1 else -1)
    need(0 <= j < len(L), "Cannot move further.")
    L[i], L[j] = L[j], L[i]
    st.save(update_fields=["config"])
    audit(ctx, f"Reordered {p['k']}")


MAINT_LISTS = {"issueTypes": "Issue types", "equipment": "Other equipment", "failureCodes": "Failure codes", "causeCodes": "Root causes",
               "remedyCodes": "Remedies", "pm": "Shift PM checklist"}
# the plant-wide checklists and lists edited one item per line where they're used (Day-to-day lists): the maintenance
# lists and the shift PM checklist in Maintenance › Maintenance setup, the QC and safety checklist in Quality › QC checks
LINE_LISTS = {**MAINT_LISTS, "safety": "QC and safety checklist"}
MAY_BE_EMPTY = {"equipment", "pm", "safety"}


@cmd("listReplace", "lists.edit")
def list_replace(p, ctx):
    """A whole plant-wide list or checklist from one item per line (blank lines and repeats left out), edited where it's
    used: Maintenance › Maintenance setup, Quality › QC checks. Records that used an item keep its text."""
    k = p.get("k")
    need(k in LINE_LISTS, "That list isn't edited here.")
    items = list(dict.fromkeys(x.strip()[:200] for x in str(p.get("items") or "").splitlines() if x.strip()))
    need(items or k in MAY_BE_EMPTY, f"Keep at least one item in {LINE_LISTS[k]}.")
    need(len(items) <= 300, "That's more than 300 items: keep the list to the ones people pick from.")
    st = settings_obj()
    old = list(st.config.get(k) or [])
    if old == items:
        return {"msg": "Nothing changed."}
    st.config[k] = items
    st.save(update_fields=["config"])
    gone, new = [x for x in old if x not in items], [x for x in items if x not in old]
    audit(ctx, f"{LINE_LISTS[k]}: " + "; ".join(x for x in (f"added {', '.join(new)}" if new else "", f"removed {', '.join(gone)}" if gone else "",
                                                             "reordered" if not new and not gone else "") if x))
    return {"msg": f"{LINE_LISTS[k]} saved: {len(items)} item{'s' if len(items) != 1 else ''}."}


@cmd("listSet", "lists.edit")
def list_set(p, ctx):
    st, L = _list(p.get("k"))
    i, v = _item(L, p), str(p.get("v") or "").strip()
    need(v, "An item cannot be blank. Use ✕ to remove it.")
    if L[i] != v:
        old, L[i] = L[i], v
        st.save(update_fields=["config"])
        audit(ctx, f'Renamed "{old}" to "{v}" in {p['k']}')


@cmd("targetSet", "lists.edit")
def target_set(p, ctx):
    """Supervisor › Rules › Target so far: how one line's target on Supervisor › Line status is worked out."""
    from hmi.targets import MODES
    m = str(p.get("m") or "")
    need(Machine.objects.filter(name=m).exists(), "That machine is no longer on file. Reload the page.")
    mode = p.get("mode") if p.get("mode") in dict(MODES) else None
    need(mode, "Pick how the target is worked out.")
    raw = str(p.get("fpm") if p.get("fpm") is not None else "").strip()
    try:
        fpm = float(raw) if raw else None
    except ValueError:
        fpm = -1
    need(fpm is None or 0 < fpm <= 1000, "Filters per minute: a number above 0.")
    need(mode != "set" or fpm, f"Enter the filters per minute {m} should make.")
    st = settings_obj()
    st.config.setdefault("targets", {})[m] = {"mode": mode, "fpm": fpm}
    st.save(update_fields=["config"])
    audit(ctx, f"Target so far on {m}: {dict(MODES)[mode].lower()}" + (f", {fpm:g} filters/min" if mode == "set" else ""))
    return {"msg": f"{m}: target saved."}


@cmd("ruleSet", "lists.edit")
def rule_set(p, ctx):
    st = settings_obj()
    need(p.get("k") in st.config["rules"], "Unknown rule.")
    try:
        v = max(0, float(p.get("v")))
    except (TypeError, ValueError):
        v = 0
    st.config["rules"][p["k"]] = int(v) if v == int(v) else v
    st.save(update_fields=["config"])
    audit(ctx, f"Rule {p['k']} set to {v:g}")


@cmd("hideBefore", "lists.edit")
def hide_before(p, ctx):
    """Leave records from before a day out of lists, totals and averages (plant/oldrecords.py). p: {d: "YYYY-MM-DD", blank shows everything}"""
    from datetime import date

    from hmi.runinfo import _avg_cache
    from plant.util import local
    raw = str(p.get("d") or "").strip()
    try:
        d = date.fromisoformat(raw) if raw else None
    except ValueError:
        raise Need("Pick a date, or clear it to show everything.")
    need(not d or d <= local(ctx.now).date(), "Pick today or a day in the past.")
    st = settings_obj()
    st.config["hideBefore"] = d.isoformat() if d else ""
    st.save(update_fields=["config"])
    _avg_cache.clear()
    audit(ctx, f"Records from before {d.isoformat()} hidden" if d else "Every record shown again")
    return {"msg": f"Records from before {d.month}/{d.day}/{d.year} are hidden. Nothing was deleted." if d else "Every record is shown."}


SETTINGS = {"autoQC": "b", "dimsMm": "b", "wiLang": "s", "qcEvery": "n", "s2kUrl": "s", "s2kSource": "s", "s2kEvery": "n", "peopleUrl": "s", "peopleEvery": "n", "assetsEvery": "n", "influxEvery": "n", "webhook": "s", "useDb": "b", "specsFrom": "s",
            "grafana.on": "b", "grafana.url": "s", "grafana.uid": "s", "grafana.slug": "s", "grafana.org": "n", "grafana.ppm": "n",
            "grafana.uptime": "n", "grafana.count": "n", "grafana.refresh": "s", "grafana.lineVar": "s",
            "paycom.auto": "b", "paycom.every": "n", "paycom.dept": "s", "paycom.position": "s", "paycom.positionExact": "b", "paycom.pinFrom": "s",
            "kiosk.layout": "s", "kiosk.range": "s", "kiosk.cols": "n", "kiosk.rotate": "n", "kiosk.panels": "j",
            "grafana.report": "j", "liveUpdates": "b"}


LEAD_SETTINGS = {"autoQC", "qcEvery", "dimsMm", "wiLang"}   # floor settings (day-to-day lists); the rest are connection settings


@cmd("errorsClear", "connections.edit")
def errors_clear(p, ctx):
    """Admin › Overview and Health: clear the list of warnings and errors the server logged (they come back if the
    fault does)."""
    from django.core.cache import cache

    from plant.health import KEY
    n = len(cache.get(KEY) or [])
    cache.set(KEY, [], 7 * 86400)
    audit(ctx, f"Cleared the server error list ({n})")
    return {"msg": f"Cleared {n} server warning{'s' if n != 1 else ''} and error{'s' if n != 1 else ''}."}


@cmd("settingSet", "user")
def setting_set(p, ctx):
    k = p.get("k")
    t = SETTINGS.get(k)
    need(t, "Unknown setting.")
    need(perms.can(ctx.user, "lists.edit" if k in LEAD_SETTINGS else "connections.edit"),
         f"{ctx.user.name} doesn't have permission to change this setting (Admin › Permissions).")
    v = p.get("v")
    if t == "b":
        v = bool(v)
    elif t == "n":
        try:
            v = max(0, float(v))
        except (TypeError, ValueError):
            v = 0
        v = int(v) if v == int(v) else v
    elif t == "j":
        need(isinstance(v, list), "Expected a list.")
    else:
        v = str("" if v is None else v).strip()
    if k == "specsFrom":
        need(v in ("3d", "db"), "Filter dimensions come from the 3D filter library or the asset database.")
    if k == "wiLang":
        from instructions.translate import NAMES
        need(v == "" or v in NAMES, "Pick a language from the list, or Off.")
    if k == "dimsMm":
        from hmi.qc import mm_reset
        mm_reset()
    if k == "qcEvery":
        v = max(5, v or 30)
        if v != settings_obj().settings.get("qcEvery"):
            notify(f"QC checks are now every {v:g} minutes ({ctx.by})", "qc", go="qc-log")
    if k == "paycom.every":
        v = max(15, v or 60)
    if k in ("s2kEvery", "peopleEvery", "assetsEvery", "influxEvery"):
        need(v is not None and 0 <= v <= 24 * 60, "Enter a number of minutes from 0 to 1440.")
        v = round(v)
    if k == "influxEvery":
        v = max(1, v)
    if k in ("s2kUrl", "peopleUrl", "webhook", "grafana.url") and v:
        try:
            v = netsafety.check_url(v, {"s2kUrl": "The S2K address", "peopleUrl": "The people list address", "webhook": "The webhook address",
                                        "grafana.url": "The Grafana address"}[k])
        except netsafety.NotPrivate as e:
            raise Need(str(e))
    if k == "s2kSource":
        need(v in ("url", "db", "api"), "Unknown S2K source.")
    if k == "paycom.pinFrom":
        need(v in ("code", "badge", "none"), "Unknown PIN source.")
    if k == "kiosk.layout":
        need(v in ("panels", "dashboard"), "Unknown layout.")
    st = settings_obj()
    o = st.settings
    parts = k.split(".")
    for part in parts[:-1]:
        o = o[part]
    o[parts[-1]] = v
    conn_key = {"s2kUrl": "s2k", "s2kSource": "s2k", "peopleUrl": "people", "webhook": "webhook"}.get(k) or ("grafana" if k.startswith("grafana.") else "paycom" if k.startswith("paycom.") else None)
    if conn_key:
        st.conn.pop(conn_key, None)
    st.save(update_fields=["settings", "conn"])
    audit(ctx, f"Setting {k} set to {'(blank)' if v == '' else v}")


def _perm_cfg(st):
    cfg = dict(st.config)
    p = cfg.get("perms") if isinstance(cfg.get("perms"), dict) else {}
    p = {"roles": dict(p.get("roles") or {}), "people": {k: dict(v) for k, v in (p.get("people") or {}).items()}}
    cfg["perms"] = p
    return cfg, p


@cmd("permRole", "permissions.manage")
def perm_role(p, ctx):
    key, role, on = p.get("key"), p.get("role"), bool(p.get("v"))
    need(key in perms.PERMS, "Unknown permission.")
    need(role in dict(perms.ROLES), "Unknown role.")
    need((key, role) not in perms.LOCKED or on, "The Admin role always keeps Manage permissions.")
    st = settings_obj()
    cfg, pc = _perm_cfg(st)
    roles = [r for r, _ in perms.ROLES if (r == role and on) or (r != role and perms.role_has(key, r, cfg["perms"]))]
    pc["roles"][key] = roles
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, f"Permission {perms.PERMS[key]['label']}: {dict(perms.ROLES)[role]} {'allowed' if on else 'not allowed'}")


@cmd("permPerson", "permissions.manage")
def perm_person(p, ctx):
    key, v = p.get("key"), p.get("v") or ""
    u = Person.objects.filter(pk=p.get("id")).first()
    need(u, "Person not found.")
    need(key in perms.PERMS, "Unknown permission.")
    need(v in ("", "allow", "deny"), "Pick allow, deny or follow the role.")
    st = settings_obj()
    cfg, pc = _perm_cfg(st)
    rules = pc["people"].setdefault(str(u.pk), {})
    if v:
        rules[key] = v == "allow"
    else:
        rules.pop(key, None)
    if not rules:
        pc["people"].pop(str(u.pk), None)
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, f"Permission {perms.PERMS[key]['label']} for {u.name}: {'allowed' if v == 'allow' else 'denied' if v == 'deny' else 'follows their role'}")


@cmd("permReset", "permissions.manage")
def perm_reset(p, ctx):
    st = settings_obj()
    cfg = dict(st.config)
    cfg.pop("perms", None)
    st.config = cfg
    st.save(update_fields=["config"])
    audit(ctx, "Permissions reset to the defaults")


def _upd():
    from plant import updates
    return updates


def _upd_call(fn, *a):
    up = _upd()
    try:
        fn(*a)
    except up.UpdError as e:
        raise Need(str(e))
    return {"data": up.info()}


@cmd("updInfo", "updates.install")
def upd_info(p, ctx):
    return {"data": _upd().info()}


@cmd("updWhen", "updates.install")
def upd_when(p, ctx):
    r = _upd_call(_upd().schedule, str(p.get("when") or ""), str(p.get("at") or ""), ctx.by)
    audit(ctx, f"Update set to install {p.get('when')} {p.get('at') or ''}".strip())
    return r


@cmd("updCancel", "updates.install")
def upd_cancel(p, ctx):
    r = _upd_call(_upd().cancel, ctx.by)
    audit(ctx, "Waiting update removed")
    return r


@cmd("updGoBack", "updates.install")
def upd_goback(p, ctx):
    r = _upd_call(_upd().request_goback, ctx.by)
    audit(ctx, "Asked to go back to the previous version")
    return {**r, "msg": "Going back to the previous version within a minute. Screens reconnect by themselves."}


@cmd("updFolder", "updates.install")
def upd_folder(p, ctx):
    r = _upd_call(_upd().set_policy, str(p.get("when") or ""))
    audit(ctx, f"Update folder files install: {p.get('when')}")
    return r


@cmd("networkSet", "network.edit")
def network_set(p, ctx):
    """Change the plant network: the addresses screens may connect from, and that the server may connect to."""
    raw = p.get("allowed")
    need(isinstance(raw, list) and all(isinstance(x, str) for x in raw), "Expected a list of network ranges.")
    try:
        nets = netsafety.parse_networks(raw)
    except netsafety.BadNetwork as e:
        raise Need(str(e))
    # Never let a save lock out the screen making it (the server itself is always allowed, so it can fix anything).
    if not netsafety.is_loopback(ctx.client_ip):
        need(netsafety.is_allowed_ip(ctx.client_ip, nets),
             f"This device ({ctx.client_ip or 'unknown address'}) is not inside those ranges, so saving would lock it out. "
             "Include its range, or make this change on the server itself.")
    old = [str(n) for n in netsafety.current()]
    netsafety.save(nets, by=ctx.by, sync=False)
    new = [str(n) for n in nets]
    transaction.on_commit(netsafety.invalidate)
    transaction.on_commit(lambda: netsafety.sync_and_record(nets))
    audit(ctx, f"Plant network changed from {', '.join(old)} to {', '.join(new)}")
    return {"msg": "Plant network saved: " + ", ".join(new)}


@cmd("networkFirewallSync", "network.edit")
def network_firewall_sync(p, ctx):
    transaction.on_commit(lambda: netsafety.sync_and_record())
    return {"msg": "Checking Windows Firewall…"}


@cmd("configImport", "backup.manage")
def config_import(p, ctx):
    o = p.get("data") or {}
    need(isinstance(o.get("config"), dict) and isinstance(o.get("lines"), list), "Settings text is missing the machines or config section.")
    st = settings_obj()
    cfg = dict(o["config"])
    for k in LISTS:
        if isinstance(cfg.get(k), list):
            st.config[k] = cfg[k]
    if isinstance(cfg.get("rules"), dict):
        st.config["rules"].update(cfg["rules"])
    st.save(update_fields=["config"])
    for k, v in (cfg.get("parts") or {}).items():
        on_file.put(k, **{f: v[f] for f in ("pleats", "len", "wid", "ph", "sb", "tol", "rev", "media") if f in v})
    for ln in o["lines"]:
        m = Machine.objects.filter(name=ln.get("id")).first()
        if m:
            m.code, m.ppm, m.color = ln.get("code", m.code), ln.get("rated", m.ppm), ln.get("color", m.color)
            m.save()
    for u in o.get("users") or []:
        ex = Person.objects.filter(name=u.get("name")).first()
        if not ex:
            ex = Person.objects.create(name=u.get("name"), role=u.get("role") or "operator", pin="")
        ex.trained.set(Machine.objects.filter(name__in=u.get("trained") or []))
    audit(ctx, "Loaded settings from another station")
    return {"msg": "Settings loaded"}


@cmd("configReset", "backup.manage")
def config_reset(p, ctx):
    st = settings_obj()
    rules_ = DEFAULT_CONFIG["rules"]
    # only the lists and rules go back to the defaults; permissions, QC items, tolerances, inkjet set-up, targets
    # and per-machine checklists stay as they are
    st.config = {**(st.config or {}), **{k: list(DEFAULT_CONFIG[k]) for k in LISTS}, "rules": dict(rules_)}
    st.save(update_fields=["config"])
    audit(ctx, "Restored default lists and rules")


def clear_records(keep_open_mos=False):
    """Removes the shift logs, production, QC, tickets and notes (Clear demo data, and the practice plant's reset)."""
    from hmi.models import RollTagPhoto
    for model in (ShiftRun, PpmReading, Downtime, QCCheck, RollTagPhoto, RollTag, Ticket, ShiftNote, MoRun, Notice, Event, ChangeoverCache, ToolingCache,
                  MachineError):
        model.objects.all().delete()
    (MO.objects.exclude(status="OPEN") if keep_open_mos else MO.objects.all()).delete()
    LineState.objects.all().delete()


@cmd("dataReset", "backup.manage")
def data_reset(p, ctx):
    if p.get("mode") == "demo":
        from plant.demo import seed_demo
        seed_demo(reset=True)
        return {"msg": "Demo data loaded", "relogin": True}
    clear_records()
    Machine.objects.filter(feed_type="demo").update(feed_type="none")
    st = settings_obj()
    st.demo = False
    st.save(update_fields=["demo"])
    audit(ctx, "Cleared MOs and records and went live")
    return {"msg": "Records cleared"}
