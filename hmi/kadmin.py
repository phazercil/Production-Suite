"""Operator Kiosk > Admin, built on the server.

Each tab is a template under templates/hmi/k/admin/. Settings change field by field (each field posts on change);
forms with several fields (a database login, an alert contact, the plant network, a query) post as a whole and get
their panel back with the result. Nothing is decided in the browser: building SQL from picked columns, checking a
query, testing a connection and every rule are done here or in hmi/engine.py.
"""
import json
import time
from urllib.parse import quote

from django.conf import settings
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.html import escape

from plant.models import MO, Machine, Person, PlantSettings
from suite import thin

from . import engine, integrations

LEAD_TABS = {"shifts", "reasons", "checklists", "maintenance", "parts", "rules"}   # a shift lead can change these; the rest need an Admin
TABS = [("overview", "Overview"), ("machines", "Machines"), ("connections", "Connections"), ("connector", "Connector builder"), ("codata", "Part data"), ("shifts", "Machine schedule"),
        ("reasons", "Downtime reasons"), ("checklists", "Changeover steps"), ("maintenance", "Maintenance lists"),
        ("rules", "Rules"), ("setupchecks", "Setup checks"), ("machineparams", "Machine parameters"), ("health", "Health"), ("datacheck", "Data check"), ("alerts", "Alerts"), ("sensors", "Sensors & alarms"), ("cameras", "Cameras"), ("network", "Network"), ("updates", "Updates"), ("backup", "Backup"),
        ("permissions", "Permissions"), ("audit", "Audit log")]
# The Admin sidebar: the tabs by what they're for (every tab is in one group), with a line on each for the page and
# the Admin search (words people might look for, beyond the name)
GROUPS = [("home", "", ["overview"]),   # no heading: the landing page, above the groups
          # machines, machine schedule, downtime reasons, rules, maintenance lists, setup checks and machine parameters are
          # kept in their own sections now (suite/hosted.py); Admin keeps what connects the suite to things
          # (the changeover checklists are work instructions now: Quality › Work instructions)
          ("setup", "Plant data", ["codata"]),
          ("integrations", "Integrations", ["connections", "connector"]),
          ("people", "People & access", ["permissions"]),
          ("monitoring", "Monitoring", ["health", "datacheck", "sensors", "cameras", "audit"]),
          ("notifications", "Notifications", ["alerts"]),
          ("system", "System", ["network", "updates", "backup"])]
DESC = {"overview": "How the suite is doing right now: what needs a look, each part's status, and quick actions.",
        "machines": "The machines: name, S2K code, rated speed, speed unit, in service and each machine's screen address.",
        "shifts": "Each machine's shifts, breaks and lunches at a glance: edited on the Plant Calendar.",
        "codata": "Where filter dimensions come from, and the asset-database lookups for part specs, drawings, tooling and 3D data.",
        "reasons": "The downtime reasons operators pick from when the line stops.",
        "checklists": "End-of-order, changeover and inkjet-only changeover steps (each machine can have its own). QC and safety checklist: Quality › QC checks; shift PM: Maintenance › Maintenance setup.",
        "maintenance": "Issue types, other equipment, and failure, cause and remedy codes: edited in Maintenance › Maintenance setup.",
        "setupchecks": "Automatic checks of each machine's setup against the filter it's making: recipe, pleats, sizes, the inkjet.",
        "machineparams": "Each machine's own settings for the operators (target, limits, unit), shown on its kiosk beside the machine's actual value, and usable in work instructions.",
        "rules": "How the plant runs: stop speed, short stops, changeover times, QC timing, idle sign-out and more.",
        "connections": "Machine data, databases and accounts, S2K, Paycom, Grafana, the people list and copying records out.",
        "connector": "Wire database columns to what the suite needs, by dragging.",
        "permissions": "Who can do what: each permission, by role.",
        "health": "The ticker, machine feeds, connections, backups and cameras right now.",
        "datacheck": "Where the filter and machine data disagree with itself: pleat counts, part numbers, speeds and open MOs.",
        "sensors": "Sensors, their alarm limits and what happens when one trips.",
        "cameras": "Cameras and live video.",
        "alerts": "Who is told about what, and how.",
        "network": "The server's network address and the plant networks allowed in.",
        "updates": "Install an update, schedule one, or go back to the version before.",
        "backup": "Database backups: when, where, and restoring one.",
        "audit": "Every change made in the suite: who, when and what, by date, person and kind, and as CSV."}
WORDS = {"overview": "overview dashboard home status summary health", "machines": "line pleater speed s2k code screen station", "shifts": "shift break lunch calendar holiday schedule",
         "codata": "part data tooling drawing specs 3d filter library asset", "reasons": "downtime stop reason",
         "checklists": "checklist safety pm changeover inkjet end of order", "maintenance": "failure cause remedy issue equipment codes",
         "rules": "oee red green threshold colour color pull materials tooling next order minDown startGrace adminTimeout timeout idle sign out stopPpm changeover qc grace rate efficiency mm millimetres inches units sizes rolls pictures",
         "connections": "database s2k paycom grafana influx webhook people machine data feed counter",
         "connector": "connector builder wire columns sql", "permissions": "users roles pin access who can",
         "health": "ticker heartbeat feed status errors", "datacheck": "data integrity conflict pleats alias customer number speed catalog cost sheet", "sensors": "sensor alarm temperature pressure", "cameras": "camera video",
         "alerts": "email text sms notify notification contacts", "network": "ip address dhcp plant networks",
         "updates": "update version install upgrade rollback go back", "backup": "backup restore offsite",
         "audit": "audit log history changes who changed what record compliance export",
         "machineparams": "machine parameters settings target min max unit operator work instruction variable formula",
         "setupchecks": "setup check verify verification recipe pleat count width length orientation inkjet 3d filter design tolerance"}


def admin_nav(tab):
    """The sidebar's groups for the open tab: [{key, label, on, items: [{k, label, desc, words, on}]}], and the group
    the tab is in (for the breadcrumb). A tab missing from GROUPS still gets listed, under Other."""
    labels = dict(TABS)
    placed = {k for _, _, ks in GROUPS for k in ks}
    groups = [(g, lbl, [k for k in ks if k in labels]) for g, lbl, ks in GROUPS]
    from suite import hosted
    rest = [k for k, _ in TABS if k not in placed and not hosted.where(k)]   # (plant setup is in its own sections)
    if rest:
        groups.append(("other", "Other", rest))
    out, here = [], None
    for g, lbl, ks in groups:
        items = [{"k": k, "label": labels[k], "desc": DESC.get(k, ""), "words": WORDS.get(k, ""), "on": k == tab} for k in ks]
        on = any(i["on"] for i in items)
        if on:
            here = lbl
        out.append({"key": g, "label": lbl, "items": items, "on": on})
    return out, here


LISTS = {"reasons": [("reasons", "Downtime reasons", "The list operators pick from when the downtime prompt asks why the line stopped. Add, rename, "
                      "reorder or remove reasons here; the order here is the order on the screen. Maintenance and shift leads can also type a "
                      "reason that isn't listed, or change a reason already entered. Removing a reason keeps it on stops already logged. "
                      "When the prompt appears is set in Rules.")],
         "checklists": [("safety", "QC and safety checklist", "Every item must be checked before the line can start."),
                        ("pm", "Shift PM checklist", "Recorded at start of shift; not required to start."),
                        ("endSteps", "End-of-order checklist", "Checked off with the final count when an order ends (End order), before the changeover starts."),
                        ("coSteps", "Changeover steps", "Shown in order during a changeover. All must be checked before running. An approved "
                                                        "changeover work instruction for the machine and part (Quality › Work instructions) is used instead when there is one."),
                        ("inkjetSteps", "Inkjet-only changeover", "Used instead of the changeover steps when the next filter has the same base "
                                                                  "part (AQ1278 → AQ1278C; set in Scheduler › Lines & Shifts): only the inkjet branding changes. An approved "
                                                                  "Inkjet change work instruction for the machine is used instead when there is one."),
                        ("rxSteps", "Same-recipe changeover", "A short changeover, used instead of the changeover steps when the next MO's filter runs on the same "
                                                              "recipe as the last one (its Recipe in the 3D viewer, or what the line ran it on before). "
                                                              "The inkjet-only steps are added after these when the part number changes.")],
         "maintenance": [("issueTypes", "Issue types", "Choices on a maintenance ticket."),
                         ("equipment", "Other equipment", "Listed after the machines when someone opens a ticket."),
                         ("failureCodes", "Failure codes", "What failed, picked when a repair is worked (Maintenance › request › Work order). Repeats of the same failure on a machine lead to a corrective action."),
                         ("causeCodes", "Root causes", "Why it failed."),
                         ("remedyCodes", "Remedies", "What fixed it.")]}
FEED_LABEL = [("db", "Database table"), ("http", "Read from URL"), ("push", "Pushed to server"), ("influx", "InfluxDB query"),
              ("demo", "Demo replay"), ("none", "Not connected")]
TABLE_DBS = [("machines", "Machine data database"), ("assets", "Asset database")]
S2K_ROLES = [("mo", "MO number", True), ("item", "Item / part number", True), ("qty", "Quantity open", True), ("due", "Due date", False)]
# (which line runs an MO is set in the Scheduler, not taken from S2K)
# Commands a field or button can run as they are (the engine checks the person and every value)
PASSTHROUGH = {"inkjetSet", "feedById", "listAdd", "listDel", "listMove", "listSet", "lineAdd", "lineSet", "lineDel", "shiftAdd", "shiftSet", "shiftDel", "breakAdd",
               "breakSet", "breakDel", "listReset", "tagSysAdd", "tagSysDel", "varAdd", "varSet", "varBreak", "varDel", "partAdd", "partSet", "partDel", "ruleSet", "targetSet", "settingSet", "configReset", "dataReset", "testAll",
               "s2kPull", "peoplePull", "paycomImport", "networkFirewallSync", "srcDelete", "alertContactDelete", "updCancel", "updGoBack",
               "updFolder", "updWhen", "permRole", "permPerson", "permReset", "qcItemAdd", "qcItemDel", "qcItemMove", "errorsClear"}
_tables_cache = {}


def q(name):
    return "`" + str(name).replace("`", "``") + "`"


def run(request, s, name, p):
    return engine.execute(name, p, engine.Ctx(user=s.actor, line=s.station, client_ip=request.META.get("REMOTE_ADDR", "")))


def tables(db):
    """Tables and columns of a read-only database, for the pickers (kept a minute; never fails the page)."""
    hit = _tables_cache.get(db)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    try:
        integrations.liveconfig.refresh()
        if db == "viewer":
            out = {"err": "", "tables": integrations.schema(db)["tables"], "ready": True}
        elif db not in integrations.connections.databases:
            out = {"err": "", "tables": [], "ready": False}
        else:
            out = {"err": "", "tables": integrations.schema(db)["tables"], "ready": True}
    except Exception as e:  # noqa: BLE001 - a database being down never stops Admin from opening
        out = {"err": str(e)[:200], "tables": [], "ready": True}
    _tables_cache[db] = (time.monotonic(), out)
    return out


def columns_of(t, table):
    return [c["name"] for c in next((x["columns"] for x in t["tables"] if x["name"] == table), [])]


# ------------------------------------------------------------------ tab data
def tab_data(s, tab, request):
    cfg = s.cfg
    if tab in LISTS:
        from .commands.settings import LINE_LISTS
        # (the plant-wide checklists and maintenance lists are edited where they're used: shown here with a link)
        out = {"lists": [{"k": k, "title": t, "help": h, "items": cfg.get(k, [])} for k, t, h in LISTS[tab] if k not in engine.PER_MACHINE and k not in LINE_LISTS],
               "moved": [{"k": k, "title": t, "items": cfg.get(k, [])} for k, t, h in LISTS[tab] if k in LINE_LISTS and tab == "checklists"]}
        if tab == "checklists":   # each machine can have its own end-of-order, changeover and inkjet checklists
            from .kviews import page_option
            names = [m.name for m in Machine.objects.filter(Machine.kiosk_q()).order_by("sort", "id")]
            lm = page_option(request, "listm", None, "")
            lm = lm if lm in names else ""
            own = cfg.get("machineLists") or {}
            out.update(machines=names, listm=lm, perMachine=[{"k": k, "title": t, "help": h, "m": lm,
                                                              "items": engine.machine_list(k, lm, cfg),
                                                              "own": bool(lm and (own.get(k) or {}).get(lm))}
                                                             for k, t, h in LISTS[tab] if k in engine.PER_MACHINE])
            out["pmw"] = {"lists": out["perMachine"]}
        if tab == "reasons":   # earlier shifts' stops still without a reason: here, not on the operator screens
            from .kviews import downtime_rows
            out["older"] = downtime_rows(s, s.older_reasons())
            for i, x in enumerate(out["older"]):
                x["letter"] = chr(65 + i % 26)
        return out
    if tab == "machines":
        from plant import units
        base = request.build_absolute_uri("/station/")
        unit_opts = [(k, v[0]) for k, v in units.UNITS.items()]
        rows = []
        from plant.models import STAGES as STAGE_NAMES
        for m in s.lines:
            rows.append({"m": m, "gap": units.gap(m), "sides": list(units.SIDES.items()), "stage": dict(STAGE_NAMES).get(m.stage, m.stage), "queued": MO.objects.filter(line=m, status="OPEN").count(), "trained": m.trained_people.count(),
                         "url": base + quote(m.name) + "/", "units": unit_opts})
        from .engine import tag_param, tag_systems
        systems = [{"name": x, "param": tag_param(x)} for x in tag_systems()]
        for r in rows:
            r["tags"] = [{"sys": x["name"], "v": (r["m"].tags or {}).get(x["name"], "")} for x in systems]
        later = list(Machine.objects.exclude(stage="s1").order_by("stage", "sort", "id"))
        from plant.models import STAGES
        return {"rows": rows, "systems": systems, "later": [{"m": m, "stage": dict(STAGES).get(m.stage, m.stage)} for m in later],
                "ink": inkjet_rows(s, [m.name for m in s.lines] + [m.name for m in later if m.operated])}
    if tab == "shifts":
        out = []
        from plant.util import hm
        from plant.models import Shift
        from django.utils import timezone as _tz
        week = [(1, "Mon"), (2, "Tue"), (3, "Wed"), (4, "Thu"), (5, "Fri"), (6, "Sat"), (0, "Sun")]
        today = _tz.localdate()

        def card(start, end, days, breaks):
            ln = (hm(end) - hm(start)) % 1440 or 1440
            brs = [{"name": b["label"], "start": b["start"], "mins": (hm(b["end"]) - hm(b["start"])) % 1440} for b in breaks]
            return {"start": start, "end": end, "len": ln, "paid": ln - sum(b["mins"] for b in brs), "breaks": brs,
                    "week": [{"d": d, "n": n, "on": d in (days or [])} for d, n in week],
                    "lunch": any("lunch" in (b["name"] or "").lower() for b in brs)}
        for i, x in enumerate(Shift.objects.prefetch_related("breaks", "variants")):   # same order the shift commands number them in
            c = card(x.start, x.end, x.days, [{"label": b.label, "start": b.start, "end": b.end} for b in x.breaks.all()])
            vs = []
            for v in x.variants.all():
                vs.append({"v": v, **card(v.start, v.end, v.days, v.breaks or []),
                           "state": "in effect now" if v.date_from <= today <= v.date_to else "over" if v.date_to < today else "coming up"})
            out.append({"i": i, "sh": {"name": x.name}, **c, "variants": vs})
        return {"shifts": out}
    if tab == "health":
        from plant import health
        return {"H": health.build()}
    if tab == "datacheck":
        from plant import datacheck
        return {"D": datacheck.build()}
    if tab == "audit":
        return audit_page(request.GET)
    if tab == "overview":
        return overview(s)
    if tab == "rules":
        r = s.rules
        from .targets import MODES, average_fpm, setting
        targets = [{"m": m.name, **setting(s.cfg, m.name), "avg": average_fpm(m.name, s.t), "rated": m.ppm, "unit": m.speed_unit}
                   for m in Machine.objects.filter(active=True, stage="s1").order_by("sort", "id")]
        return {"groups": rule_groups(r, s.settings), "targets": targets, "targetModes": MODES}
    if tab == "backup":
        from .snapshot import build
        snap = build(s.me)
        exp = {"app": "pleat-line-hmi", "exported": s.t.isoformat(), "config": snap["config"], "lines": snap["lines"],
               "users": [{k: v for k, v in u.items() if k != "pin"} for u in snap["users"]]}
        from plant import dbbackup
        from plant import offsite
        return {"export": json.dumps(exp, indent=1, default=str), "DB": {"list": dbbackup.listing(), "engine": dbbackup.engine(), "off": offsite.status(),
                                                                       "keep": dbbackup.KEEP, "name": settings.DATABASES["default"].get("NAME")}}
    if tab == "network":
        # the same list the panel shows after an edit, every range editable
        return {**network_rows(s), "ip": request.META.get("REMOTE_ADDR", ""), "port": request.get_port()}
    if tab == "updates":
        try:
            from plant import updates
            from labor import calcupdate
            return {"U": updates.info(), "GH": github_data(s), "LC": calcupdate.info()}
        except Exception as e:  # noqa: BLE001
            return {"U": None, "err": str(e)}
    if tab == "setupchecks":
        return setup_checks_data(s)
    if tab == "machineparams":
        return machine_params_data(s, request.GET.get("pm") or "")
    if tab == "alerts":
        r = run(request, s, "alertInfo", {}) if s.can("alerts.edit") else {"ok": False}
        return {"I": r.get("data") if r.get("ok") else None}
    if tab == "sensors":
        from sensors.models import Sensor, SensorAlarm
        return {"sensors": list(Sensor.objects.all()[:200]), "on": list(SensorAlarm.objects.filter(end__isnull=True)[:50]),
                "canEdit": s.can("sensors.edit")}
    if tab == "cameras":
        from cameras.models import Camera
        return {"cams": list(Camera.objects.prefetch_related("machines")), "canEdit": s.can("cameras.edit")}
    if tab == "connections":
        return connections_data(s, request)
    if tab == "connector":
        return connector_data(s, focus=request.GET.get("focus", ""), request=request)
    if tab == "permissions":
        return permissions_data(s, request)
    if tab == "codata":
        return codata_data(s, request)
    return {}


def permissions_data(s, request):
    from plant import perms
    from .kviews import page_option
    cfg = perms._cfg()
    people = list(Person.objects.filter(active=True).order_by("name"))
    overrides = {str(k): v for k, v in (cfg.get("people") or {}).items() if v}
    groups = []
    for key, d in perms.PERMS.items():
        row = {"key": key, "label": d["label"], "help": d["help"],
               "roles": [{"role": r, "on": perms.role_has(key, r, cfg), "locked": (key, r) in perms.LOCKED,
                          "default": r in d["roles"]} for r, _ in perms.ROLES]}
        if not groups or groups[-1]["name"] != d["group"]:
            groups.append({"name": d["group"], "rows": []})
        groups[-1]["rows"].append(row)
    who = page_option(request, "who", {str(p.pk) for p in people} | {""}, "")
    person = next((p for p in people if str(p.pk) == who), None)
    detail = None
    if person:
        detail = [{"name": g["name"], "rows": [{**r, "rule": perms.person_rule(r["key"], person.pk, cfg),
                                                 "role": perms.role_has(r["key"], person.role, cfg), "eff": perms.can(person, r["key"], cfg),
                                                 "locked": (r["key"], person.role) in perms.LOCKED} for r in g["rows"]]} for g in groups]
    return {"groups": groups, "roles": perms.ROLES, "people": people, "person": person, "detail": detail,
            "withRules": [{"p": p, "n": len(overrides.get(str(p.pk), {}))} for p in people if overrides.get(str(p.pk))],
            "roleLabel": dict(perms.ROLES)}


def connections_data(s, request):
    from plant import liveconfig

    from .snapshot import server_info
    srv = server_info()
    st = s.settings
    g = st.get("grafana") or {}
    feed_label = dict(FEED_LABEL)
    rows = [("store", "Records database", "MariaDB (DB_* in .env)" if srv["store"] == "mariadb" else "The server's database file")]
    for m in s.lines:
        if m.feed_type == "http":
            addr = m.feed_url
        elif m.feed_type == "db":
            addr = dict(TABLE_DBS).get((m.feed_src or {}).get("db") or "machines", "") + (f" · {(m.feed_src or {}).get('table')}" if (m.feed_src or {}).get("table") else "")
        else:
            addr = feed_label.get(m.feed_type, "")
        rows.append(("feed:" + m.name, "Machine data · " + m.name, addr))
    if srv["machinesdb"]:
        rows.append(("machines", "Machine data database", "Set up in .env"))
    if srv["influx"]["url"]:
        rows.append(("influx", "InfluxDB", srv["influx"]["url"]))
    if srv["influx"]["out"]:
        rows.append(("influxOut", "Suite records copied to InfluxDB", "bucket " + srv["influx"]["out"]))
    pc = st.get("paycom") or {}
    rows += [("grafana", "Grafana", g.get("url") if g.get("on") and g.get("url") else ""), ("assets", "Asset database (MariaDB)", "Set up in .env" if srv["assets"] else ""),
             ("paycom", "Paycom", (f"automatic every {pc.get('every')} min" if pc.get("auto") else "manual") if srv["paycom"] else ""),
             ("s2k", "S2K schedule", ("S2K database (read-only)" if srv["s2kdb"] else "") if st.get("s2kSource") == "db" else
              (integrations.s2k_api_url() if integrations.s2k_api_ready() else "") if st.get("s2kSource") == "api" else st.get("s2kUrl", "")),
             ("people", "People & training list", st.get("peopleUrl", "")), ("webhook", "Copy records to another system", st.get("webhook", ""))]
    conn = s.st.conn or {}
    # How often each connection is read: (setting, lowest, what 0 means) for the ones that pull on a timer, else a note
    every = {"s2k": ("s2kEvery", 0, "0 = only with Pull MOs now"), "people": ("peopleEvery", 0, "0 = only by hand"),
             "paycom": ("paycom.every", 15, "at least 15; turn automatic on in Paycom below"),
             "assets": ("assetsEvery", 0, "how old a part's drawing may get before it's read again (0 = every time)"),
             "influxOut": ("influxEvery", 1, "how often new records are copied")}
    fixed = {"store": "always", "machines": "every minute, with each line", "grafana": f"screens refresh every {g.get('refresh') or '30s'}",
             "webhook": "as records are made", "influx": "when a line reads it"}
    vals = {"s2kEvery": st.get("s2kEvery", 0), "peopleEvery": st.get("peopleEvery", 0), "paycom.every": pc.get("every", 60),
            "assetsEvery": st.get("assetsEvery", 1), "influxEvery": st.get("influxEvery", 1)}
    status = [{"k": k, "label": lbl, "addr": addr, "c": conn.get(k),
               "every": {"key": every[k][0], "min": every[k][1], "help": every[k][2], "v": vals[every[k][0]]} if k in every else None,
               "fixed": fixed.get(k) or ("every minute (each minute is counted)" if k.startswith("feed:") else ""),
               "kind": kind_of(k), "kindLabel": {"machine": "Machine", "database": "Database", "service": "Connection"}[kind_of(k)],
               "machine": k[5:] if k.startswith("feed:") else ""}
              for k, lbl, addr in rows]
    out = {"status": status, "srv": srv, "g": g, "kiosk": st.get("kiosk") or {}, "pc": pc, "st": st,
           "panelsText": "\n".join(f"{x.get('title')} = {x.get('panel')}" for x in (st.get("kiosk") or {}).get("panels", [])),
           "queries": grafana_queries(s, srv)}
    if s.can("connections.edit"):
        info = liveconfig.info()
        out["I"] = info
        out["dbBoxes"] = [db_box(info, "s2k", "S2K database (read-only)", "Open MOs for the Scheduler. After saving, set up the query under S2K schedule below."),
                          db_box(info, "machines", "Machine data database (read-only)", "The database the machines (PLCs, data loggers) write their readings to. Pick each machine's table under Machine data below."),
                          db_box(info, "assets", "Asset database (read-only)", "Part specs, drawings, tooling and 3D filter data. Queries are set up on the Part data tab.")]
        out["influxBox"] = influx_box(info)
        out["sources"] = sources_data(s, request)
        out["s2k"] = s2k_data(s, request)
    out["machineCards"] = [machine_card(s, m) for m in s.lines]
    return out


def db_box(info, g, title, help_, form=None, msg=None):
    d = info[g]
    f = form or {"host": d["host"], "port": d["port"] or "3306", "name": d["name"], "user": d["user"], "internet": d.get("internet"),
                 "kind": d.get("kind") or "auto"}
    return {"g": g, "title": title, "help": help_, "d": d, "f": f, "msg": msg}


def influx_box(info, form=None, msg=None):
    d = info["influx"]
    f = form or {"url": d["url"], "version": d["version"], "org": d["org"], "user": d["user"], "db": d["db"], "out": d["out"]}
    return {"d": d, "f": f, "v2": str(f.get("version")) != "1", "msg": msg}


def grafana_queries(s, srv):
    out = [("Uptime % (leaves out breaks, lunch and start-up, like the suite)", "SELECT $__timeGroupAlias(t, '1h'),\n  100 * SUM(run) / NULLIF(SUM(run OR planned = 0), 0) AS \"Uptime %\"\nFROM hmi_ppm\nWHERE line = '$line' AND $__timeFilter(t)\nGROUP BY 1 ORDER BY 1"),
           ("Downtime minutes (planned time is never in this table)", "SELECT $__timeGroupAlias(start_time, '1d'), SUM(minutes) AS \"Down min\"\nFROM hmi_downtime\nWHERE line = '$line' AND $__timeFilter(start_time)\nGROUP BY 1 ORDER BY 1"),
           ("Downtime by reason", "SELECT COALESCE(reason, 'No reason given') AS reason, SUM(minutes) AS \"Minutes\"\nFROM hmi_downtime\nWHERE line = '$line' AND $__timeFilter(start_time)\nGROUP BY 1 ORDER BY 2 DESC"),
           ("Speed without planned stops", "SELECT t AS time, ppm AS \"P/m\"\nFROM hmi_ppm\nWHERE line = '$line' AND planned = 0 AND $__timeFilter(t)\nORDER BY t"),
           ("Filters made", "SELECT $__timeGroupAlias(t, '1h'), SUM(units) AS \"Filters\"\nFROM hmi_ppm\nWHERE line = '$line' AND $__timeFilter(t)\nGROUP BY 1 ORDER BY 1"),
           ("Planned breaks as shaded regions (dashboard annotation)", "SELECT start AS time, end AS timeend, kind AS text\nFROM hmi_planned\nWHERE line = '$line' AND $__timeFilter(start)"),
           ("Machine errors and alarms (table panel)", "SELECT start AS time, code AS \"Code\", text AS \"Message\", TIMESTAMPDIFF(MINUTE, start, COALESCE(end, NOW())) AS \"Min\"\nFROM hmi_machine_errors\nWHERE line = '$line' AND $__timeFilter(start)\nORDER BY start DESC"),
           ("Machine vision QC pass %", "SELECT $__timeGroupAlias(t, '1h'), 100 * AVG(passed) AS \"Pass %\"\nFROM hmi_qc_auto\nWHERE line = '$line' AND $__timeFilter(t)\nGROUP BY 1 ORDER BY 1")]
    b = srv["influx"]["out"]
    if b:
        if srv["influx"]["version"] != "1":
            out += [("InfluxDB · Uptime % (same rule as the suite)", f'from(bucket: "{b}")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n  |> filter(fn: (r) => r._measurement == "suite_minute" and r.line == "${{line}}")\n  |> filter(fn: (r) => r._field == "run" or r._field == "counted")\n  |> group(columns: ["_field"])\n  |> aggregateWindow(every: 1h, fn: sum, createEmpty: false)\n  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n  |> map(fn: (r) => ({{_time: r._time, "Uptime %": if r.counted > 0 then 100.0 * float(v: r.run) / float(v: r.counted) else 0.0}}))'),
                    ("InfluxDB · Downtime minutes (planned time left out)", f'from(bucket: "{b}")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n  |> filter(fn: (r) => r._measurement == "suite_minute" and r.line == "${{line}}" and r._field == "down")\n  |> group()\n  |> aggregateWindow(every: 1h, fn: sum, createEmpty: false)'),
                    ("InfluxDB · Downtime by reason", f'from(bucket: "{b}")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n  |> filter(fn: (r) => r._measurement == "suite_downtime" and r.line == "${{line}}")\n  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n  |> group(columns: ["reason"])\n  |> sum(column: "minutes")'),
                    ("InfluxDB · Speed without planned stops", f'from(bucket: "{b}")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n  |> filter(fn: (r) => r._measurement == "suite_minute" and r.line == "${{line}}")\n  |> filter(fn: (r) => r._field == "ppm" or r._field == "planned")\n  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n  |> filter(fn: (r) => r.planned == 0)\n  |> keep(columns: ["_time", "ppm"])')]
        else:
            out += [("InfluxDB · Uptime % (same rule as the suite)", 'SELECT 100 * sum("run") / sum("counted") AS "Uptime %" FROM "suite_minute"\nWHERE "line" = \'$line\' AND $timeFilter GROUP BY time(1h) fill(none)'),
                    ("InfluxDB · Downtime minutes (planned time left out)", 'SELECT sum("down") AS "Down min" FROM "suite_minute"\nWHERE "line" = \'$line\' AND $timeFilter GROUP BY time(1h) fill(none)'),
                    ("InfluxDB · Speed without planned stops", 'SELECT "ppm" FROM "suite_minute"\nWHERE "line" = \'$line\' AND "planned" = 0 AND $timeFilter')]
    return [{"i": i, "t": t, "sql": sql} for i, (t, sql) in enumerate(out)]


def machine_card(s, m, test=None):
    """Admin > Connections > Machine data: one machine's sources, with table and column choices from the database."""
    from . import machinedata
    src, up, es = {"maxAge": 3, **(m.feed_src or {})}, {"maxAge": 0, **(m.uptime_src or {})}, m.error_src or {}
    feed_db = src.get("db") or "machines"
    T = tables(feed_db) if m.feed_type == "db" else None
    cols = columns_of(T, src.get("table")) if T else []
    UT = tables(up.get("db") or "machines") if up.get("type") == "db" else None
    ET = tables(es.get("db") or "machines") if es.get("type") == "db" else None
    from .models import LineState
    ls = LineState.objects.filter(machine=m).first()
    live = (ls.feed if ls else {}) or {}
    conn = (s.st.conn or {}).get("feed:" + m.name)
    own = {k: " and ".join(f"{w['col']} = {w.get('val', '')}" for w in (v or []) if w.get("col"))
           for k, v in ((src.get("slotWhere") or {}) if m.feed_type == "db" else {}).items()}   # each input's own filter (Connector builder)
    return {"m": m, "src": src, "up": up, "es": es, "db": m.feed_type == "db", "T": T, "cols": cols, "mixed": machinedata.mixed_inputs(m),
            "byId": machinedata.by_id(m),
            "own": {k: v for k, v in own.items() if v}, "pleatsField": src.get("pleatsField", "") if m.feed_type == "db" else "",
            "extra": [{"k": k, "label": machinedata.LABELS[k], "col": col, "own": own.get(k, "")}
                      for k, col in (src.get("fields") or {}).items() if m.feed_type == "db" and k in machinedata.LABELS],
            "belt": {"on": False, "minGap": 15, "maxGap": 20, "sizeTol": None, **(src.get("belt") or {})},
            "tables": [t["name"] for t in T["tables"]] if T else [], "UT": UT, "ucols": columns_of(UT, up.get("table")) if UT else [],
            "utables": [t["name"] for t in UT["tables"]] if UT else [], "ET": ET, "ecols": columns_of(ET, es.get("table")) if ET else [],
            "etables": [t["name"] for t in ET["tables"]] if ET else [], "live": live, "conn": conn, "test": test or {},
            "feedLabels": FEED_LABEL, "tableDbs": TABLE_DBS, "stop": s.rules.get("stopPpm"),
            "influxOn": bool(integrations.settings.SUITE.get("INFLUX_URL"))}


def sources_data(s, request, edit=None, key=None, test=None, err=None):
    r = run(request, s, "srcList", {})
    return {"list": r.get("data") or [] if r.get("ok") else [], "edit": edit, "key": key, "test": test, "err": err,
            "origin": request.build_absolute_uri("/").rstrip("/")}


def s2k_data(s, request, sql=None, msg=None, err=False, res=None, show=False, bld=None):
    from .models import SavedQuery
    saved = SavedQuery.objects.filter(name="s2k_mos").first()
    out = {"saved": saved, "msg": msg, "err": err, "res": res, "show": show, "bld": bld or {}, "roles": S2K_ROLES,
           "sql": sql if sql is not None else (saved.sql if saved else "SELECT mo_number AS mo, item_number AS item, qty_open AS qty, due_date AS due\nFROM open_orders\nWHERE status = 'OPEN'")}
    from plant import liveconfig
    out["api"] = liveconfig.info()["s2kapi"]
    out["apiUrl"] = integrations.s2k_api_url() if out["api"]["url"] else ""
    if show or bld:
        T = tables("s2k")
        out["T"] = T
        out["cols"] = columns_of(T, (bld or {}).get("table"))
    return out


def s2k_build_sql(b, kind=None):
    from plant import dbkinds
    kind = kind or integrations.kind_of("s2k")
    q = lambda n: dbkinds.quote(kind, n)   # noqa: E731 - quoting for that database's dialect
    qt = lambda n: dbkinds.table(kind, n)  # noqa: E731
    if not b.get("table"):
        raise ValueError("Pick a table.")
    miss = [lbl for k, lbl, req in S2K_ROLES if req and not b.get(k)]
    if miss:
        raise ValueError("Pick a column for: " + ", ".join(miss))
    sel = ",\n       ".join(f"{q(b[k])} AS {k}" for k, _, _ in S2K_ROLES if b.get(k))
    w = where_sql(kind, b.get("where") if b.get("where") is not None else
                  ([{"col": b["fcol"], "val": b.get("fval")}] if b.get("fcol") else []))
    return f"SELECT {sel}\nFROM {qt(b['table'])}" + ("\nWHERE " + "\n  AND ".join(w) if w else "")


def where_sql(kind, filters):
    """Only rows where each column equals its value (a source card's filters)."""
    from plant import dbkinds
    out = []
    for f in filters or []:
        v = str(f.get("val") if f.get("val") is not None else "").strip()
        if not f.get("col"):
            continue
        if not v:
            raise ValueError(f'Type the value to keep in "{f["col"]}", or remove that filter.')
        out.append(f"{dbkinds.quote(kind, f['col'])} = {dbkinds.literal(kind, v)}")
    return out


# ------------------------------------------------------------------ changeover data (asset database queries)
GUESS = {"step": ["step", "instruction", "step_text", "description", "text"], "seq": ["seq", "step_no", "step_number", "sort", "sort_order", "sequence"],
         "detail": ["detail", "details", "note", "notes"], "setting": ["setting", "setting_name", "parameter"], "value": ["value", "setting_value", "target"],
         "kind": ["kind", "tool_type", "tooling_type", "category", "type"], "screws": ["screws", "screw", "screw_set"], "helix": ["helix", "helix_set"],
         "sideband": ["sideband", "sidebands", "side_band", "side_band_material"],
         "unit": ["unit", "units", "uom"], "asset": ["asset", "asset_id", "tool", "tool_id"], "image": ["image", "image_url", "photo", "photo_url"],
         "url": ["url", "link", "drawing_url", "drawing_link", "file_url", "pdf", "s3_url", "aws_url"], "newest": ["updated", "updated_at", "modified", "created", "date"],
         "uom": ["uom", "unit", "units", "unit_of_measure"],
         "name": ["name", "setting", "setting_name", "parameter"], "rev": ["rev", "revision", "drawing_rev"], "pleats": ["pleats", "pleat_count", "pleats_per_unit"],
         "len": ["length", "len", "length_in"], "wid": ["width", "wid", "width_in"], "ph": ["pleat_height", "ph"], "sb": ["side_band", "side_band_height", "sb"],
         "tol": ["tol", "tolerance"], "media": ["media", "media_type", "material"], "f_part": ["part", "part_no", "part_number", "item", "sku"],
         "f_machine": ["machine", "machine_name", "line", "asset_line"], "f_from": ["from_part", "from_part_no", "previous_part"]}


def guess_columns(qname, cols):
    from .snapshot import qdef
    QDEF = qdef()
    roles = [r[0] for r in QDEF[qname]["roles"]]
    low = [c.lower() for c in cols]
    out = {}
    for k, names in GUESS.items():
        if k == "f_from":
            continue
        if k == "f_machine" and QDEF[qname].get("perPart"):
            continue
        if not k.startswith("f_") and k not in roles:
            continue
        hit = next((n for n in names if n in low), None)
        if hit:
            out[k] = cols[low.index(hit)]
    return out


UOM_SPECS = ("len", "wid", "ph", "sb", "tol")   # dimensions a unit of measure applies to


def build_codata_sql(qname, b, kind=None):
    from plant import dbkinds
    kind = kind or integrations.kind_of("assets")
    q = lambda n: dbkinds.quote(kind, n)   # noqa: E731 - quoting for that database's dialect
    qt = lambda n: dbkinds.table(kind, n)  # noqa: E731
    from .snapshot import qdef
    QDEF = qdef()
    D = QDEF[qname]
    if not b.get("table"):
        raise ValueError("Pick a table.")
    miss = [r[1] for r in D["roles"] if len(r) > 2 and r[2] and not b.get(r[0])]
    if miss:
        raise ValueError("Pick a column for: " + ", ".join(miss))
    if not b.get("f_part"):
        raise ValueError("Pick the column that holds the part number.")
    if not any(b.get(r[0]) for r in D["roles"]):
        raise ValueError("Pick at least one column to show.")
    from .connector import clean_slot_where, query_filterable
    sw = {k: v[0] for k, v in clean_slot_where(b.get("slotWhere"), keys=query_filterable(qname)).items() if b.get(k)}
    empty = [r[1] for r in D["roles"] if r[0] in sw and not sw[r[0]]["val"]]
    if empty:
        raise ValueError("Type the value to keep for: " + ", ".join(empty) + ".")
    if sw:
        # a table with one value per row and a code saying which it is (PAID = 30: length): each input reads the
        # rows with its own code, folded into one row for the part
        sel = ",\n       ".join((f"MAX(CASE WHEN {q(sw[r[0]]['col'])} = {dbkinds.literal(kind, sw[r[0]]['val'])} THEN {q(b[r[0]])} END)"
                                 if r[0] in sw else f"MAX({q(b[r[0]])})") + f" AS {r[0]}" for r in D["roles"] if b.get(r[0]))
        if b.get("uom"):   # each dimension's unit, from its own rows (e.g. PAID 30's uom for the length)
            sel += "".join(f",\n       MAX(CASE WHEN {q(sw[k]['col'])} = {dbkinds.literal(kind, sw[k]['val'])} THEN {q(b['uom'])} END) AS {k}_uom"
                           for k in UOM_SPECS if k in sw)
    else:
        sel = ",\n       ".join(f"{q(b[r[0]])} AS {r[0]}" for r in D["roles"] if b.get(r[0]))
    w = [f"{q(b['f_part'])} = :part"]
    if b.get("f_machine"):
        w.append(f"({q(b['f_machine'])} = :machine OR {q(b['f_machine'])} IS NULL)")
    if b.get("f_from"):
        w.append(f"({q(b['f_from'])} = :from_part OR {q(b['f_from'])} IS NULL)")
    w += where_sql(kind, b.get("where"))
    order = f"\nORDER BY {q(b['seq'])}" if D.get("order") and b.get("seq") else ""
    if b.get("newest") and not sw:   # a row per rev: the newest one first (the suite reads the first row)
        order = f"\nORDER BY {q(b['newest'])} DESC"
    if sw:   # no rows for the part: no row (not one of blanks)
        order = f"\nGROUP BY {q(b['f_part'])}"
    return f"SELECT {sel}\nFROM {qt(b['table'])}\nWHERE " + "\n  AND ".join(w) + order


def norm_steps(rows):
    out = []
    for i, r in enumerate(rows or []):
        o = {str(k).lower(): v for k, v in r.items()}
        out.append((o, i))
    out.sort(key=lambda x: ((float(x[0]["seq"]) if x[0].get("seq") not in (None, "") and str(x[0]["seq"]).replace(".", "", 1).isdigit() else 0), x[1]))
    steps = []
    for o, _ in out:
        text = str(o.get("step") or o.get("instruction") or o.get("text") or "").strip()
        if text:
            steps.append({"text": text, "detail": o.get("detail") or "", "setting": o.get("setting") or "", "value": o.get("value") if o.get("value") is not None else "",
                          "unit": o.get("unit") or "", "asset": o.get("asset") or "", "image": o.get("image") or ""})
    return steps


def norm_settings(rows):
    out = []
    for r in rows or []:
        o = {str(k).lower(): v for k, v in r.items()}
        name = str(o.get("name") or o.get("setting") or "").strip()
        if name:
            out.append({"name": name, "value": o.get("value") or "", "unit": o.get("unit") or "", "asset": o.get("asset") or ""})
    return out


def kind_of(k):
    """What a Connection status row is, for its Show filter: a machine's data, a database, or another connection."""
    if k.startswith("feed:"):
        return "machine"
    return "database" if k in ("store", "machines", "assets", "s2kdb", "influx", "influxOut") else "service"


def codata_data(s, request, states=None):
    from .models import SavedQuery
    from .snapshot import qdef
    QDEF = qdef()
    srv_assets = integrations.assets_ready()
    out = {"assets": srv_assets, "useDb": s.settings.get("useDb"), "specsFrom": s.settings.get("specsFrom") or "3d",
           "specsChoices": [("3d", "3D filter library (in the suite)"), ("db", "Asset database (Part specs in the Connector builder)")]}
    if not srv_assets or not s.can("connections.edit"):
        return out
    T = tables("assets")
    out["T"] = T
    saved = {x.name: x for x in SavedQuery.objects.filter(name__in=list(QDEF))}
    cur = s.cur_mo
    nm = s.co_mo("newMo")
    om = s.co_mo("oldMo")
    from plant.models import part_key
    tp_default = {"part": part_key((nm or cur).part) if (nm or cur) else "MG4062HP", "machine": s.station or (s.lines[0].name if s.lines else ""),
                  "from_part": part_key(om.part) if om else ""}
    states = states or {}
    qs = []
    for name, D in QDEF.items():
        st = states.get(name) or {}
        b = st.get("bld") or {}
        sv = saved.get(name)
        q_ = {"name": name, "D": D, "saved": sv, "perPart": bool(D.get("perPart")), "sql": st.get("sql") if st.get("sql") is not None else (sv.sql if sv else ""),
              "tp": st.get("tp") or (sv.params if sv and isinstance(getattr(sv, "params", None), dict) and sv.params else tp_default),
              "bld": b, "cols": columns_of(T, b.get("table")), "res": st.get("res"), "msg": st.get("msg"),
              "required": ", ".join(r[0] for r in D["roles"] if len(r) > 2 and r[2])}
        res = st.get("res")
        if res and not res.get("error"):
            if name == "part_tooling":
                from .runinfo import norm_tooling
                q_["tooling"] = [g for g in norm_tooling(res["rows"]) if g["items"]]
            q_["preview"] = res["rows"]
        qs.append(q_)
    out["queries"] = qs
    out["browse"] = (states or {}).get("_browse")
    out["hold"] = bool(states)
    return out


# ------------------------------------------------------------------ actions
def render_panel(request, template, **ctx):
    resp = HttpResponse(render_to_string(template, ctx, request=request))
    return resp


def act_run(request, s, p):
    """A field or button that runs one engine command as it is."""
    name = p.pop("c", "")
    if name not in PASSTHROUGH:
        return thin.refused("Unknown action.")
    if "v:j" in request.POST:
        pass
    r = run(request, s, name, p)
    if not r["ok"]:
        if r.get("admin") or r.get("login"):
            from .kviews import login_needed
            return login_needed(request, s, r)
        return thin.refused(r["error"])
    return thin.done(toast=r.get("msg"))


ACTIONS = {}


def action(name):
    def deco(fn):
        ACTIONS[name] = fn
        return fn
    return deco


ACTIONS["run"] = act_run


def _need(request, s, perm):
    """None if the person on this screen has permission `perm`; otherwise the login dialog for someone who has."""
    if s.can(perm):
        return None
    from .kviews import login_needed
    return login_needed(request, s, {"perm": perm})


def connector_data(s, focus="", edit=None, msg=None, request=None):
    """The data needs of one page of the builder (the boxes on the right: Machines, MOs & schedule, Filter dimensions,
    Changeover & tooling) and the source cards they can use (on the left: a table, the columns picked from it and the
    rows it keeps): the cards wired to this page's boxes, and cards no box uses yet."""
    from . import connector
    from .kviews import page_option
    dbs = connector.ready_dbs()
    gs = connector.groups()
    cards = connector.link_cards(gs) if dbs else []
    keys = [k for k, _ in connector.PAGES]
    page = page_option(request, "cpage", set(keys), "machines") if request else "machines"
    fg = next((g for g in gs if g["key"] == focus), None)
    if fg:   # a box asked for by name ("Still needed"): its page
        page = connector.page_of(fg)
        if request:
            request.session["k.cpage"] = page
    mine = [g for g in gs if connector.page_of(g) == page]
    used_here = {g.get("src") for g in mine}
    used = {g.get("src") for g in gs}
    pages = []
    for k, label in connector.PAGES:
        pg = [g for g in gs if connector.page_of(g) == k]
        done = sum(1 for g in pg if g["status"] in ("done", "other", "custom"))
        pages.append({"key": k, "label": label, "on": k == page, "done": done, "total": len(pg)})
    return {"dbs": [(d, connector.DB_LABEL[d]) for d in dbs], "allDbs": connector.DB_LABEL, "groups": mine, "sum": connector.summary(gs),
            "pages": pages, "page": page, "here": [g["key"] for g in mine],
            "sources": connector.arrange([connector.card(c, gs) for c in cards if c.db in dbs and (c.pk in used_here or c.pk not in used)], mine),
            "tables": {d: [x["name"] for x in tables(d).get("tables", [])] for d in dbs}, "focus": focus,
            "edit": int(edit) if str(edit or "").isdigit() else None, "msg": msg}


def _connector_page(request, s, edit=None, msg=None):
    return render_panel(request, "hmi/k/admin/_connector.html", C=connector_data(s, edit=edit, msg=msg, request=request), tabCan=True, S=s)


@action("connectorSave")
def a_connector_save(request, s, p):
    """Save one box; the answer is that box again (with its message) and the summary, so the other boxes keep
    their unsaved wires."""
    import json as _json

    from . import connector
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    try:
        mp = _json.loads(p.get("map") or "{}")
    except ValueError:
        mp = {}
    key = p.get("group", "")
    try:
        where = _json.loads(p.get("where") or "{}")
    except ValueError:
        where = {}
    r = run(request, s, "connectorSave", {"group": key, "src": p.get("src", ""), "map": mp, "where": where,
                                          "run2Name": p.get("run2Name", "")})
    msg = {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}
    gs = connector.groups()
    connector.link_cards(gs, create=False)
    g = next((x for x in gs if x["key"] == key), None)
    if not g:
        return thin.refused(msg["text"])
    if not r["ok"]:   # keep what was wired, so it can be fixed and saved again (still unsaved: refreshes leave it alone)
        g = {**g, "saved": g["state"], "state": {"src": int(p["src"]) if str(p.get("src", "")).isdigit() else None, "db": p.get("db", ""),
                            "table": p.get("table", ""), "map": mp, "where": where, "run2Name": p.get("run2Name", "")}}
    C = {"groups": gs, "sum": connector.summary(gs), "allDbs": connector.DB_LABEL, "focus": key,
         "here": [x["key"] for x in gs if connector.page_of(x) == connector.page_of(g)]}
    html = render_to_string("hmi/k/admin/_cgroup.html", {"g": g, "C": C, "msg": msg, "tabCan": True, "S": s}, request=request)
    html += render_to_string("hmi/k/admin/_csum.html", {"C": C, "oob": True}, request=request)
    return HttpResponse(html)


def _card_run(request, s, cmd, args, edit_new=False, edit_same=None):
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    r = run(request, s, cmd, args)
    if not r["ok"]:
        return _connector_page(request, s, edit=edit_same, msg={"ok": False, "text": r["error"], "card": edit_same})
    edit = (r.get("data") or r).get("id") if edit_new else None
    return _connector_page(request, s, edit=edit, msg={"ok": True, "text": r.get("msg", ""), "card": (r.get("data") or r).get("id")})


@action("sourceCardAdd")
def a_source_card_add(request, s, p):
    """A new card for a table (another card for a table that already has one is fine: each keeps its own rows)."""
    from .models import SourceCard
    table = p.get("table", "")
    n = SourceCard.objects.filter(db=p.get("db", ""), table=table).count()
    return _card_run(request, s, "sourceCardSave", {"db": p.get("db", ""), "table": table, "title": f"{table} ({n + 1})" if n else table},
                     edit_new=True)


@action("sourceCardSave")
def a_source_card_save(request, s, p):
    cols = request.POST.getlist("col")
    fc, fv = request.POST.getlist("fcol"), request.POST.getlist("fval")
    return _card_run(request, s, "sourceCardSave", {"id": p.get("id", ""), "title": p.get("title", ""), "columns": cols,
                                                    "filters": [{"col": c, "val": v} for c, v in zip(fc, fv)]}, edit_same=p.get("id"))


@action("sourceCardCopy")
def a_source_card_copy(request, s, p):
    """Another card like this one (same table, columns and filters) to change, e.g. one per machine."""
    from .models import SourceCard
    c = SourceCard.objects.filter(pk=p.get("id") or 0).first() if str(p.get("id", "")).isdigit() else None
    if not c:
        return _connector_page(request, s, msg={"ok": False, "text": "That card was removed."})
    return _card_run(request, s, "sourceCardSave", {"db": c.db, "table": c.table, "title": (c.title + " (copy)")[:80], "columns": c.columns,
                                                    "filters": c.filters}, edit_new=True)


@action("sourceCardDelete")
def a_source_card_delete(request, s, p):
    return _card_run(request, s, "sourceCardDelete", {"id": p.get("id", "")}, edit_same=p.get("id"))


def accounts_panel(request, s, g=None, form=None, msg=None, key=None):
    from plant import liveconfig
    info = liveconfig.info()
    boxes = []
    for k, t, h in (("s2k", "S2K database (read-only)", "Open MOs for the Scheduler. After saving, set up the query under S2K schedule below."),
                    ("machines", "Machine data database (read-only)", "The database the machines (PLCs, data loggers) write their readings to. Pick each machine's table under Machine data below."),
                    ("assets", "Asset database (read-only)", "Part specs, drawings, tooling and 3D filter data. Queries are set up on the Part data tab.")):
        boxes.append(db_box(info, k, t, h, form if g == k else None, msg if g == k else None))
    ctx = {"S": s, "I": info, "dbBoxes": boxes, "influxBox": influx_box(info, form if g == "influx" else None, msg if g == "influx" else None),
           "msgs": {g: msg} if g and msg else {}, "hold": bool(msg or key or form), "pcForm": form if g == "paycom" else None, "newKey": key}
    return render_panel(request, "hmi/k/admin/_accounts.html", **ctx)


def _conn_fields(p, g):
    if g == "influx":
        return {k: p.get(k, "") for k in ("url", "version", "org", "token", "user", "db", "out")}
    if g == "paycom":
        return {k: p.get(k, "") for k in ("sid", "token")}
    if g == "grafana":
        return {"token": p.get("token", "")}
    return {k: p.get(k, "") for k in ("host", "port", "name", "user", "password", "kind")} | {"internet": bool(p.get("internet"))}


@action("connTest")
def a_conn_test(request, s, p):
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    g = p.get("group", "")
    f = _conn_fields(p, g)
    r = run(request, s, "connTest", {"group": g, "fields": f})
    if r["ok"]:
        d = r["data"]
        msg = {"ok": d.get("ok"), "text": d.get("msg", "") + (" Note: this login is allowed to change data; a read-only login is safer." if d.get("writable") else "")}
    else:
        msg = {"ok": False, "text": r["error"]}
    f.pop("password", None), f.pop("token", None)
    return accounts_panel(request, s, g, f, msg)


@action("connSave")
def a_conn_save(request, s, p):
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    g = p.get("group", "")
    f = _conn_fields(p, g)
    if g in ("machines", "assets"):
        _tables_cache.pop(g, None)
    r = run(request, s, "connSave", {"group": g, "fields": f if g != "feed" else {}})
    f.pop("password", None), f.pop("token", None)
    if not r["ok"]:
        return accounts_panel(request, s, g, f, {"ok": False, "text": "Not saved. " + r["error"]})
    warn = bool((r.get("data") or {}).get("warn"))
    return thin.trigger(accounts_panel(request, s, g, None, {"ok": not warn, "text": r.get("msg", "Saved")}, key=r.get("key") if g == "feed" else None),
                        changed=True)


@action("connRedraw")
def a_conn_redraw(request, s, p):
    """A choice that changes which fields a login form has (InfluxDB version): the same form again, nothing saved."""
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    g = p.get("group", "")
    f = _conn_fields(p, g)
    f.pop("password", None), f.pop("token", None)
    return accounts_panel(request, s, g, f)


@action("mdSet")
def a_md_set(request, s, p):
    """Admin > Machine data: one field of a machine's sources. The card comes back, since a choice can change its fields."""
    m = Machine.objects.filter(Machine.kiosk_q(), name=p.get("id", "")).first()
    if not m:
        return thin.refused("Machine not found.")
    v = p.get("v:b") if "v:b" in p else p.get("v", "")
    r = run(request, s, "lineSet", {"id": m.name, "f": p.get("f", ""), "v": v})
    if not r["ok"]:
        if r.get("admin") or r.get("login"):
            from .kviews import login_needed
            return login_needed(request, s, r)
        return thin.refused(r["error"])
    m.refresh_from_db()
    return thin.trigger(render_panel(request, "hmi/k/admin/_machine_card.html", S=s, c=machine_card(s, m)), changed=True)


@action("kioskPanels")
def a_kiosk_panels(request, s, p):
    """Data Kiosk panels typed as "Title = panel ID", one per line."""
    panels, bad = [], []
    for n, line in enumerate(str(p.get("text") or "").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        title, sep, pid = line.rpartition("=")
        if not sep or not title.strip() or not pid.strip().isdigit():
            bad.append(str(n))
            continue
        panels.append({"title": title.strip()[:60], "panel": int(pid.strip())})
    if bad:
        return thin.refused(f"Line {', '.join(bad)} isn't \"Title = panel ID\" (for example: Speed = 2). Nothing saved.")
    r = run(request, s, "settingSet", {"k": "kiosk.panels", "v": panels})
    if not r["ok"]:
        return thin.refused(r["error"])
    return thin.done(toast=f"Saved {len(panels)} panel{'s' if len(panels) != 1 else ''}.")


@action("connRemove")
def a_conn_remove(request, s, p):
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    g = p.get("group", "")
    _tables_cache.pop(g, None)
    r = run(request, s, "connRemove", {"group": g})
    return thin.trigger(accounts_panel(request, s, g, None, {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}), changed=True)


@action("testConn")
def a_test_conn(request, s, p):
    r = run(request, s, "testConn", {"k": p.get("k", "")})
    if not r["ok"]:
        return thin.refused(r["error"])
    d = r.get("data") or {}
    return thin.done(toast=("OK · " if d.get("ok") else "Failed · ") + str(d.get("msg", "")), kind=None if d.get("ok") else "bad")


@action("mdTest")
def a_md_test(request, s, p):
    """Admin > Machine data > Test: the newest row of a machine's table, run signal or alarm log."""
    m = Machine.objects.filter(Machine.kiosk_q(), name=p.get("id", "")).first()
    if not m:
        return thin.refused("Machine not found.")
    w = p.get("which") or "feed"
    r = run(request, s, "lineFeedTest", {"id": m.name, "which": w})
    if not r["ok"]:
        test = {w: {"ok": False, "text": r["error"]}}
    else:
        d = r["data"]
        if w == "err":
            text = ("Newest alarm rows:\n" + "\n".join(f"{x.get('at') or 'row ' + str(x.get('row'))}  {x.get('code')}{' · ' if x.get('code') and x.get('text') else ''}{x.get('text')}"
                                                       for x in d.get("rows", []))) if d.get("rows") else "The alarm log table is empty."
        elif w == "uptime":
            text = f"Newest row {d.get('newest')}: {'running' if d.get('run') else 'stopped'}."
        else:
            text = (f"Newest row {d.get('newest')}: {d.get('ppm')} P/m" + (f" · filters cut counter {d['count']}" if d.get("count") is not None else "")
                    + (f" · recipe {d['recipe']}" if d.get("recipe") else "") + (f" · {'running' if d['run'] else 'stopped'}" if isinstance(d.get("run"), bool) else "")
                    + (f" · {d['runErr']}" if d.get("runErr") else "") + ".")
        test = {w: {"ok": True, "text": text}}
    return render_panel(request, "hmi/k/admin/_machine_card.html", S=s, c=machine_card(s, m, test))


# ---------------------------------------------------------------- alerts
def alerts_panel(request, s, edit=None, msgs=None, forms=None, err=None):
    r = run(request, s, "alertInfo", {})
    return render_panel(request, "hmi/k/admin/_alerts_panel.html", S=s, I=r.get("data") if r.get("ok") else None, edit=edit, msgs=msgs or {},
                        forms=forms or {}, err=err, lines=[m.name for m in s.lines])


@action("alertEdit")
def a_alert_edit(request, s, p):
    deny = _need(request, s, "alerts.edit")
    if deny:
        return deny
    edit = {"name": "", "email": "", "phone": "", "lines": [], "downAfter": 15, "notifyBack": True, "qcLate": 0, "qcFail": False, "pmDue": False,
            "active": True}
    if p.get("id"):
        r = run(request, s, "alertInfo", {})
        edit = next((c for c in (r.get("data") or {}).get("contacts", []) if str(c["id"]) == str(p["id"])), edit)
    return alerts_panel(request, s, edit=edit)


@action("alertCancel")
def a_alert_cancel(request, s, p):
    return alerts_panel(request, s)


@action("alertSave")
def a_alert_save(request, s, p):
    c = {"id": int(p["id"]) if str(p.get("id") or "").isdigit() else None, "name": p.get("name", ""), "email": p.get("email", ""),
         "phone": p.get("phone", ""), "lines": request.POST.getlist("lines"), "downAfter": p.get("downAfter") or 15,
         "notifyBack": bool(p.get("notifyBack")), "qcLate": p.get("qcLate") or 0, "qcFail": bool(p.get("qcFail")), "pmDue": bool(p.get("pmDue")),
         "digest": bool(p.get("digest")), "lowStock": bool(p.get("lowStock")), "active": bool(p.get("active"))}
    r = run(request, s, "alertContactSave", {"contact": c})
    if not r["ok"]:
        return alerts_panel(request, s, edit=c, err=r["error"])
    return alerts_panel(request, s)


@action("digestSet")
def a_digest_set(request, s, p):
    q = {"at": p.get("at", "")}
    if "period" in request.POST:   # the report builder (sections, period, subject, note)
        q.update(sections=request.POST.getlist("sections"), period=p.get("period", ""), subject=p.get("subject", ""), note=p.get("note", ""))
    r = run(request, s, "digestSet", q)
    return alerts_panel(request, s, msgs={"digest": {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}})


@action("digestSend")
def a_digest_send(request, s, p):
    r = run(request, s, "digestSend", {"to": p.get("to", "")})
    return alerts_panel(request, s, msgs={"digest": {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}})


@action("alertTest")
def a_alert_test(request, s, p):
    r = run(request, s, "alertTest", {"id": int(p.get("id") or 0)})
    return alerts_panel(request, s, msgs={"people": {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}})


@action("alertToggle")
def a_alert_toggle(request, s, p):
    r = run(request, s, "alertToggle", {"id": int(p.get("id") or 0), "on": p.get("on") == "1"})
    return alerts_panel(request, s, msgs={} if r["ok"] else {"people": {"ok": False, "text": r["error"]}})


@action("alertDelete")
def a_alert_delete(request, s, p):
    r = run(request, s, "alertContactDelete", {"id": int(p.get("id") or 0)})
    return thin.trigger(alerts_panel(request, s, msgs={} if r["ok"] else {"people": {"ok": False, "text": r["error"]}}), close=True)


@action("alertConfig")
def a_alert_config(request, s, p):
    g = p.get("group", "")
    if g == "smtp":
        f = {k: p.get(k, "") for k in ("host", "port", "security", "user", "password", "from")} | {"internet": bool(p.get("internet"))}
    elif g == "sms":
        f = {k: p.get(k, "") for k in ("sid", "token", "from")}
    else:
        f = {}
    r = run(request, s, "alertConfigSave", {"group": g, "fields": f})
    key = "smtp" if g.startswith("smtp") else "sms"
    f.pop("password", None), f.pop("token", None)
    return thin.trigger(alerts_panel(request, s, msgs={key: {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}},
                                     forms={} if r["ok"] else {key: f}), close=True)


# ---------------------------------------------------------------- machine parameters
def machine_params_data(s, pick=""):
    from .machineparams import params_of
    names = [m.name for m in s.lines]
    m = pick if pick in names else (names[0] if names else "")
    rows = params_of(m)
    return {"lineNames": names, "m": m, "rows": rows + [{} for _ in range(3)], "count": {n: len(params_of(n)) for n in names}}


def machine_params_panel(request, s, m="", err=None, msg=None, rows=None):
    A = machine_params_data(s, m)
    if rows is not None:   # refused: keep what was typed
        A["rows"] = rows + [{}]
    return render_panel(request, "hmi/k/admin/_machineparams.html", S=s, A=A, err=err, msg=msg)


@action("machineParamsSave")
def a_machine_params_save(request, s, p):
    deny = _need(request, s, "machines.edit")
    if deny:
        return deny
    cols = {k: request.POST.getlist(k) for k in ("name", "target", "min", "max", "unit", "desc")}
    rows = [{k: (v[i] if i < len(v) else "") for k, v in cols.items()} for i in range(len(cols["name"]))]
    r = run(request, s, "machineParamsSave", {"machine": p.get("machine", ""), "rows": rows})
    if not r["ok"]:
        return machine_params_panel(request, s, p.get("machine", ""), err=r["error"], rows=[x for x in rows if x["name"].strip()])
    return thin.trigger(machine_params_panel(request, s, p.get("machine", ""), msg=r.get("msg")), toast=r.get("msg"))


@action("machineParamsPick")
def a_machine_params_pick(request, s, p):
    return machine_params_panel(request, s, p.get("machine", ""))


# ---------------------------------------------------------------- setup checks
def setup_checks_data(s, edit=None):
    from . import setupchecks as sc
    rows = []
    for c in sc.checks():
        rows.append({**c, "mLabel": sc.MACHINE_LABEL.get(c.get("machine"), c.get("machine")),
                     "dLabel": sc.DESIGN_LABEL.get(c.get("design"), c.get("design"))})
    cur = next((c for c in rows if c["id"] == edit), None) if edit else None
    return {"checks": rows, "MACHINE": sc.MACHINE, "DESIGN": sc.DESIGN, "lineNames": [m.name for m in s.lines], "cur": cur, "edit": edit}


def setup_panel(request, s, edit=None, err=None, msg=None):
    return render_panel(request, "hmi/k/admin/_setupchecks.html", S=s, A=setup_checks_data(s, edit), err=err, msg=msg)


@action("setupCheckSave")
def a_setup_check_save(request, s, p):
    deny = _need(request, s, "machines.edit")
    if deny:
        return deny
    r = run(request, s, "setupCheckSave", {**{k: p.get(k, "") for k in ("id", "name", "machine", "design", "tol", "action")},
                                           "toInches": bool(p.get("toInches")), "log": bool(p.get("log")), "on": bool(p.get("on")),
                                           "lines": request.POST.getlist("lines")})
    if not r["ok"]:
        return setup_panel(request, s, edit=p.get("id") or None, err=r["error"])
    return thin.trigger(setup_panel(request, s, msg=r.get("msg")), toast=r.get("msg"))


@action("setupCheckDelete")
def a_setup_check_delete(request, s, p):
    deny = _need(request, s, "machines.edit")
    if deny:
        return deny
    r = run(request, s, "setupCheckDelete", {"id": p.get("id", "")})
    return setup_panel(request, s, err=None if r["ok"] else r["error"], msg=r.get("msg"))


@action("setupCheckEdit")
def a_setup_check_edit(request, s, p):
    return setup_panel(request, s, edit=p.get("id") or None)


# ---------------------------------------------------------------- network
def network_rows(s, draft=None):
    """The plant networks as the panel lists them: the saved ones (or the list being edited), one editable row each."""
    from .snapshot import network_info
    N = network_info(s.st)
    saved = [a["range"] for a in N["allowed"]]
    draft = draft if draft is not None else saved
    desc = {a["range"]: a["desc"] for a in N["allowed"]}
    return {"N": N, "rows": [{"i": i, "r": r, "desc": desc.get(r, "")} for i, r in enumerate(draft)], "changed": draft != saved,
            "notDefault": draft != [N["default"]]}


def network_panel(request, s, draft=None, err=None):
    return render_panel(request, "hmi/k/admin/_network_form.html", S=s, **network_rows(s, draft), err=err,
                        ip=request.META.get("REMOTE_ADDR", ""), port=request.get_port())


@action("netEdit")
def a_net_edit(request, s, p):
    """Add, remove or reset ranges in the list being edited (nothing is saved until Save)."""
    rows = [str(x).strip() for x in request.POST.getlist("range")]
    op = p.get("op", "")
    if op == "add":
        v = (p.get("add") or "").strip()
        if v and v not in rows:
            rows.append(v)
    elif op.startswith("del:"):
        i = int(op[4:]) if op[4:].isdigit() else -1
        if 0 <= i < len(rows) and len(rows) > 1:
            rows.pop(i)
    elif op == "default":
        from .snapshot import network_info
        rows = [network_info(s.st)["default"]]
    elif op == "undo":
        rows = None
    return network_panel(request, s, rows)


@action("netSave")
def a_net_save(request, s, p):
    rows = [str(x).strip() for x in request.POST.getlist("range") if str(x).strip()]
    if not rows:
        return network_panel(request, s, rows, err="Keep at least one range.")
    r = run(request, s, "networkSet", {"allowed": rows})
    if not r["ok"]:
        return network_panel(request, s, rows, err=r["error"])
    return thin.trigger(network_panel(request, s), toast=r.get("msg"), changed=True)


# ---------------------------------------------------------------- incoming data sources
def sources_panel(request, s, **kw):
    return render_panel(request, "hmi/k/admin/_sources.html", S=s, X=sources_data(s, request, **kw), lines=[m.name for m in s.lines])


def _src_from_form(request, p):
    mapping = {k: p.get("map_" + k, "") for k in ("time", "line", "part", "mo", "len", "wid", "ph", "sbl", "sbr", "passed", "id")}
    mapping["units"] = p.get("map_units") or "in"
    mapping["fields"] = [x.strip() for x in (p.get("map_fields") or "").split(",") if x.strip()]
    return {"id": int(p["id"]) if str(p.get("id") or "").isdigit() else None, "name": p.get("name", ""), "kind": p.get("kind") or "qc",
            "line": p.get("line", ""), "mode": p.get("mode") or "push", "url": p.get("url", ""), "every": p.get("every") or 60,
            "enabled": bool(p.get("enabled")), "mapping": {k: v for k, v in mapping.items() if v not in ("", [])} | {"units": mapping["units"]},
            "fields": json.loads(p.get("seen") or "[]") if p.get("seen") else []}


@action("srcEdit")
def a_src_edit(request, s, p):
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    if p.get("id"):
        lst = run(request, s, "srcList", {}).get("data") or []
        e = next((x for x in lst if str(x["id"]) == str(p["id"])), None)
    else:
        e = {"name": "", "kind": "qc", "line": "", "mode": "push", "url": "", "every": 60, "enabled": True, "mapping": {"units": "in"}, "fields": []}
    if p.get("redraw"):   # a choice that changes which fields the form has (kind, mode, line)
        e = _src_from_form(request, p)
    return sources_panel(request, s, edit=e)


@action("srcCancel")
def a_src_cancel(request, s, p):
    return sources_panel(request, s)


@action("srcSave")
def a_src_save(request, s, p):
    e = _src_from_form(request, p)
    r = run(request, s, "srcSave", {"src": e})
    if not r["ok"]:
        return sources_panel(request, s, edit=e, err=r["error"])
    key = {"name": r["data"]["name"], "key": r["key"]} if r.get("key") else None
    return thin.trigger(sources_panel(request, s, key=key), toast=r.get("msg"))


@action("srcKey")
def a_src_key(request, s, p):
    r = run(request, s, "srcNewKey", {"id": int(p.get("id") or 0)})
    if not r["ok"]:
        return thin.refused(r["error"])
    return thin.trigger(sources_panel(request, s, key={"name": r["data"]["name"], "key": r["key"]}), close=True)


@action("srcTest")
def a_src_test(request, s, p):
    r = run(request, s, "srcTest", {"id": int(p.get("id") or 0)})
    if not r["ok"]:
        return thin.refused(r["error"])
    d = r["data"]
    return sources_panel(request, s, test={"name": d["src"]["name"], **d})


@action("srcDelete")
def a_src_delete(request, s, p):
    r = run(request, s, "srcDelete", {"id": int(p.get("id") or 0)})
    return thin.trigger(sources_panel(request, s), toast=None if r["ok"] else r["error"], close=True)


# ---------------------------------------------------------------- S2K query
def s2k_panel(request, s, **kw):
    return render_panel(request, "hmi/k/admin/_s2k.html", S=s, K=s2k_data(s, request, **kw), st=s.settings, srv_s2kdb=integrations.s2k_db_ready())


def _s2k_bld(request, p):
    return {k: p.get("b_" + k, "") for k in ["table", "fcol", "fval"] + [r[0] for r in S2K_ROLES]}


@action("s2k")
def a_s2k(request, s, p):
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    op, sql, bld = p.get("op", ""), p.get("sql", ""), _s2k_bld(request, p)
    if op == "source":   # where open MOs come from changes which fields the panel has
        r = run(request, s, "settingSet", {"k": "s2kSource", "v": p.get("v", "")})
        if not r["ok"]:
            return thin.refused(r["error"])
        from plant.models import PlantSettings
        s.st = PlantSettings.load()
        s.settings, s.cfg = s.st.settings, s.st.config
        return thin.trigger(s2k_panel(request, s), changed=True)
    if op == "apiSave":
        r = run(request, s, "connSave", {"group": "s2kapi", "fields": {k: p.get(k, "") for k in ("url", "company", "location", "token")}})
        if r["ok"]:
            integrations.set_conn("s2k", True, "S2K API saved")
        return s2k_panel(request, s, msg=r.get("msg") if r["ok"] else r["error"], err=not r["ok"])
    if op == "apiTest":   # what the API sends now, nothing added
        try:
            rows = integrations.s2k_api_rows()
        except integrations.ConnError as e:
            integrations.set_conn("s2k", False, str(e)[:200])
            return s2k_panel(request, s, msg=str(e), err=True)
        integrations.set_conn("s2k", True, f"{len(rows)} open MOs from the S2K API")
        cols = list(dict.fromkeys(k for r in rows[:50] if isinstance(r, dict) for k in r))[:10]
        return s2k_panel(request, s, msg=f"{len(rows)} open MO{'s' if len(rows) != 1 else ''} from the S2K API. Showing the first 20.",
                         res={"columns": cols, "rows": [r for r in rows[:20] if isinstance(r, dict)]})
    if op == "tables":
        return s2k_panel(request, s, sql=sql, show=not p.get("shown"), bld=bld if p.get("shown") is None else bld)
    if op == "pick":   # a table or column was picked in the builder
        if p.get("changed") == "b_table":
            bld = {"table": bld["table"]}
        return s2k_panel(request, s, sql=sql, show=True, bld=bld)
    if op == "build":
        try:
            sql = s2k_build_sql(bld)
            return s2k_panel(request, s, sql=sql, show=True, bld=bld, msg="SQL written. Run test to check it.")
        except ValueError as e:
            return s2k_panel(request, s, sql=sql, show=True, bld=bld, msg=str(e), err=True)
    if op == "test":
        r = run(request, s, "dbTest", {"db": "s2k", "sql": sql})
        if r["ok"]:
            d = r["data"]
            return s2k_panel(request, s, sql=sql, bld=bld, show=bool(bld.get("table")), res={"columns": d["columns"], "rows": d["rows"][:20]},
                             msg=f"{len(d['rows'])} row{'s' if len(d['rows']) != 1 else ''} in {d['ms']} ms{' (first 500)' if d['truncated'] else ''}. Showing the first 20.")
        return s2k_panel(request, s, sql=sql, bld=bld, show=bool(bld.get("table")), msg=r["error"], err=True)
    if op == "save":
        r = run(request, s, "dbSave", {"name": "s2k_mos", "sql": sql})
        return s2k_panel(request, s, sql=sql, msg="Saved. Pulls now use this query." if r["ok"] else "Not saved: " + r["error"], err=not r["ok"])
    return s2k_panel(request, s, sql=sql)


# ---------------------------------------------------------------- changeover data queries (asset database)
def codata_panel(request, s, name=None, st=None, browse=None):
    states = {name: st} if name else {}
    if browse is not None:
        states["_browse"] = browse
    return render_panel(request, "hmi/k/admin/_codata.html", S=s, C=codata_data(s, request, states))


@action("codata")
def a_codata(request, s, p):
    from .snapshot import qdef
    QDEF = qdef()
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    op = p.get("op", "")
    if op == "reload":
        _tables_cache.pop("assets", None)
        return codata_panel(request, s)
    if op == "browse":
        t = p.get("table", "")
        prev = None
        if t:
            r = run(request, s, "dbPreview", {"table": t})
            prev = r["data"] if r["ok"] else {"columns": ["error"], "rows": [{"error": r["error"]}]}
        return codata_panel(request, s, browse={"table": t, "cols": columns_of(tables("assets"), t), "prev": prev})
    name = p.get("q", "")
    if name not in QDEF:
        return thin.refused("Unknown query.")
    bld = {k: p.get("b_" + k, "") for k in ["table", "f_part", "f_machine", "f_from"] + [r[0] for r in QDEF[name]["roles"]]}
    tp = {k: (p.get("tp_" + k) or "").strip() for k in ("part", "machine", "from_part")}
    st = {"bld": bld, "tp": tp, "sql": p.get("sql", "")}
    if op == "pick":
        if p.get("changed") == "b_table":
            st["bld"] = {"table": bld["table"], **guess_columns(name, columns_of(tables("assets"), bld["table"]))}
        return codata_panel(request, s, name, st)
    if op == "build":
        try:
            st["sql"] = build_codata_sql(name, bld)
        except ValueError as e:
            st["msg"] = {"ok": False, "text": str(e)}
        return codata_panel(request, s, name, st)
    if op == "test":
        m = Machine.objects.filter(name=tp["machine"]).first()
        r = run(request, s, "dbTest", {"sql": st["sql"], "params": {**tp, "mo": "", **engine.machine_params(m)}})
        st["res"] = r["data"] if r["ok"] else {"error": r["error"]}
        return codata_panel(request, s, name, st)
    if op == "save":
        r = run(request, s, "dbSave", {"name": name, "sql": st["sql"], "params": tp})
        st["msg"] = {"ok": r["ok"], "text": "Saved on the server." if r["ok"] else "Not saved: " + r["error"]}
        return codata_panel(request, s, name, st)
    if op == "drop":
        run(request, s, "dbSave", {"name": name, "sql": None})
        return codata_panel(request, s, name, {"bld": bld, "tp": tp, "sql": ""})
    return codata_panel(request, s, name, st)


# ---------------------------------------------------------------- updates
@action("updUpload")
def a_upd_upload(request, s, p):
    from plant import updates
    deny = _need(request, s, "updates.install")
    if deny:
        return deny
    f = request.FILES.get("file")
    if not f:
        return thin.refused("Choose the update file first.")
    if f.size > 300 * 1024 * 1024:
        return thin.refused("That file is too large to be an update file.")
    when, at = p.get("when") or "now", p.get("at") or ""
    if when == "at" and not at:
        return thin.refused("Pick the date and time.")
    tmp = updates.root() / "run" / "upload.tmp"
    with open(tmp, "wb") as out:
        for chunk in f.chunks():
            out.write(chunk)
    try:
        m = updates.receive(tmp, f.name, s.actor.name, when, at)
    except updates.UpdError as e:
        return thin.refused(str(e))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    engine.audit(engine.Ctx(user=s.actor), f"Update v{m['version']} rev {m['revision']} uploaded ({f.name})")
    return thin.done(toast=f"v{m['version']} rev {m['revision']} checked and ready.")


# ---------------------------------------------------------------- updates from GitHub
def github_data(s, msg=None, form=None):
    from plant import ghupdates, liveconfig
    return {"G": liveconfig.info()["github"], "last": ghupdates.last(), "msg": msg, "form": form}


def github_panel(request, s, msg=None, form=None, hold=False):
    return render_panel(request, "hmi/k/admin/_github.html", S=s, GH=github_data(s, msg, form), hold=hold or bool(msg))


@action("ghSave")
def a_gh_save(request, s, p):
    deny = _need(request, s, "updates.install")
    if deny:
        return deny
    f = {"repo": p.get("repo", ""), "token": p.get("token", ""), "daily": bool(p.get("daily"))}
    r = run(request, s, "connSave", {"group": "github", "fields": f})
    f.pop("token")
    return github_panel(request, s, {"ok": r["ok"], "text": r.get("msg") if r["ok"] else r["error"]}, None if r["ok"] else f)


@action("ghRemove")
def a_gh_remove(request, s, p):
    deny = _need(request, s, "updates.install")
    if deny:
        return deny
    r = run(request, s, "connRemove", {"group": "github"})
    return github_panel(request, s, {"ok": r["ok"], "text": "Updates from GitHub turned off; the token was removed." if r["ok"] else r["error"]})


@action("ghCheck")
def a_gh_check(request, s, p):
    from plant import ghupdates
    deny = _need(request, s, "updates.install")
    if deny:
        return deny
    try:
        ghupdates.check()
    except ghupdates.GHError as e:
        return github_panel(request, s, {"ok": False, "text": str(e)})
    return github_panel(request, s, hold=True)


@action("ghInstall")
def a_gh_install(request, s, p):
    from plant import ghupdates
    deny = _need(request, s, "updates.install")
    if deny:
        return deny
    when, at = p.get("when") or "idle", p.get("at") or ""
    if when == "at" and not at:
        return thin.refused("Pick the date and time.")
    try:
        m = ghupdates.install(s.actor.name, when, at)
    except ghupdates.GHError as e:
        return github_panel(request, s, {"ok": False, "text": str(e)})
    engine.audit(engine.Ctx(user=s.actor), f"Update v{m['version']} rev {m['revision']} downloaded from GitHub")
    return thin.trigger(github_panel(request, s, {"ok": True, "text": f"v{m['version']} rev {m['revision']} downloaded, checked and waiting to install (see above)."}),
                        changed=True, toast=f"v{m['version']} rev {m['revision']} downloaded from GitHub and checked.")


# ---------------------------------------------------------------- settings copy
@action("configImport")
def a_config_import(request, s, p):
    try:
        o = json.loads(p.get("data") or "")
    except ValueError:
        return thin.refused("That is not valid settings text. Copy it again from the other station.")
    if not isinstance(o, dict) or not isinstance(o.get("config"), dict) or not isinstance(o.get("lines"), list):
        return thin.refused("Settings text is missing the machines or config section.")
    r = run(request, s, "configImport", {"data": o})
    return thin.done(toast=r.get("msg") or "Settings loaded", close=True) if r["ok"] else thin.refused(r["error"])


CONFIRM = {
    "permReset": ("Reset permissions to the defaults?", "Every role gets its standard permissions back, and every allow or deny set for a person is removed.", "", "Reset permissions"),
    "lineDel": ("Remove {id}?", "{queued}Its runs on the Scheduler come off the board. Training and feed rates for this machine are deleted. Past downtime, QC and reports keep the name.",
                "To stop it temporarily, untick In service instead.", "Remove machine"),
    "shiftDel": ("Remove {name}?", "{name} and its breaks come off the schedule timeline. Past reports keep the name.", "", "Remove shift"),
    "configReset": ("Restore default settings?", "Reasons, checklists, shifts, parts and rules go back to the defaults. Machines, people, MOs and records are not changed.", "", "Restore defaults"),
    "dataReset:demo": ("Load demo data?", "Replaces everything on the server with the example plant: MOs, shifts, records and people. Use this only for training.", "", "Load demo data"),
    "dataReset:clear": ("Clear demo data and go live?", "Removes all MOs, shifts, downtime, QC, rolls, tickets and notes, and turns off the demo machine feeds. Machines, people, training, settings and connections stay.",
                        "If the server was running on demo data, its demo history is deleted too.", "Clear and go live"),
    "srcDelete": ("Remove this data source?", "The data it already sent is kept.", "", "Remove"),
    "srcKey": ("Make a new key?", "The system sending data must be given the new key; the old one stops working now.", "", "Make a new key"),
    "alertDelete": ("Remove this person from downtime alerts?", "", "", "Remove"),
    "alertConfig:smtp-remove": ("Remove the mail server?", "Email alerts stop.", "", "Remove"),
    "alertConfig:sms-remove": ("Remove Twilio?", "Text alerts stop.", "", "Remove"),
    "connRemove": ("Remove this connection?", "Anything that uses it stops until it is set up again.", "", "Remove"),
    "feedKey": ("Make a new feed key?", "Gateways using the old key stop being accepted until they get the new one.", "", "Make a new key"),
    "updWhen:now": ("Install the update now?", "The suite stops for a minute or two while it installs.", "", "Install now"),
    "updCancel": ("Remove the waiting update?", "", "", "Remove"),
    "updGoBack": ("Go back to the previous version?", "The suite stops for a minute or two.", "", "Go back"),
}


# ---------------------------------------------------------------- Labor Calculator from its own GitHub repository
def calc_panel(request, s, msg=None, hold=False):
    from labor import calcupdate
    return render_panel(request, "hmi/k/admin/_laborcalc.html", S=s, LC=calcupdate.info(), msg=msg, hold=hold or bool(msg))


def _calc(request, s, fn, done):
    from labor import calcupdate
    deny = _need(request, s, "updates.install")
    if deny:
        return deny
    try:
        r = fn()
    except calcupdate.CalcError as e:
        return calc_panel(request, s, {"ok": False, "text": str(e)})
    text = done(r)
    if text:
        engine.audit(engine.Ctx(user=s.actor), text)
    return calc_panel(request, s, {"ok": True, "text": text} if text else None, hold=True)


@action("calcCheck")
def a_calc_check(request, s, p):
    from labor import calcupdate
    return _calc(request, s, calcupdate.check, lambda r: None)


@action("calcInstall")
def a_calc_install(request, s, p):
    from labor import calcupdate
    sha = str(p.get("sha") or "") or None
    return _calc(request, s, lambda: calcupdate.install(s.actor.name, sha),
                 lambda m: f"Labor Calculator {m['short']} installed from GitHub ({m['repo']})")


@action("calcUndo")
def a_calc_undo(request, s, p):
    from labor import calcupdate
    return _calc(request, s, calcupdate.undo,
                 lambda m: f"Labor Calculator back to {m['short']} from GitHub" if m.get("sha") else "Labor Calculator back to the one that came with the suite")


@action("calcReset")
def a_calc_reset(request, s, p):
    from labor import calcupdate
    return _calc(request, s, calcupdate.reset, lambda m: "Labor Calculator back to the one that came with the suite")


@action("dbBackup")
def a_db_backup(request, s, p):
    from plant import dbbackup
    deny = _need(request, s, "backup.manage")
    if deny:
        return deny
    # not inside a transaction: the backup reads the database from its own consistent snapshot
    try:
        x = dbbackup.make()
        engine.audit(engine.Ctx(user=s.actor), f"Backed up the database: {x['name']} ({x['size'] / 1e6:.1f} MB)")
        msg = {"ok": True, "text": f"Database backed up: {x['name']} ({x['size'] / 1e6:.1f} MB)."}
    except dbbackup.BackupError as e:
        msg = {"ok": False, "text": str(e)}
    return render_panel(request, "hmi/k/admin/_dbbackup.html", S=s, msg=msg,
                        DB={"list": dbbackup.listing(), "engine": dbbackup.engine(), "keep": dbbackup.KEEP,
                            "name": settings.DATABASES["default"].get("NAME")})


def _db_panel(request, s, msg=None):
    from plant import dbbackup, offsite
    return render_panel(request, "hmi/k/admin/_dbbackup.html", S=s, msg=msg,
                        DB={"list": dbbackup.listing(), "engine": dbbackup.engine(), "keep": dbbackup.KEEP,
                            "name": settings.DATABASES["default"].get("NAME"), "off": offsite.status()})


@action("dbBackupPlan")
def a_db_backup_plan(request, s, p):
    """Admin › Backup: back up every N hours, and copy each backup to a share on another machine."""
    from plant import offsite
    deny = _need(request, s, "backup.manage")
    if deny:
        return deny
    try:
        every = float(p.get("every") or 0)
        keep = int(p.get("keep") or 30)
    except ValueError:
        return _db_panel(request, s, {"ok": False, "text": "Type the hours and the number of copies as numbers."})
    if not (every == 0 or 1 <= every <= 168) or not 0 <= keep <= 1000:
        return _db_panel(request, s, {"ok": False, "text": "Back up every 1 to 168 hours (0 = only by hand); keep 0 to 1000 copies."})
    dest = str(p.get("copyTo") or "").strip()
    if dest:
        try:
            dest = offsite.check_dest(dest)
        except offsite.OffsiteError as e:
            return _db_panel(request, s, {"ok": False, "text": str(e)})
    st = PlantSettings.load()
    st.settings = {**st.settings, "dbBackup": {"every": every, "copyTo": dest, "keep": keep}}
    st.save(update_fields=["settings"])
    engine.audit(engine.Ctx(user=s.actor), f"Scheduled backups: every {every:g} h" + (f", copied to {dest}" if dest else ", no off-server copy"))
    return _db_panel(request, s, {"ok": True, "text": "Saved." + (" Use Copy now to check the folder works." if dest else "")})


@action("dbBackupCopy")
def a_db_backup_copy(request, s, p):
    from plant import offsite
    deny = _need(request, s, "backup.manage")
    if deny:
        return deny
    try:
        return _db_panel(request, s, {"ok": True, "text": offsite.copy()})
    except offsite.OffsiteError as e:
        return _db_panel(request, s, {"ok": False, "text": str(e)})


@action("connectorTest")
def a_connector_test(request, s, p):
    """Test data: what a box would read now with the wires on screen (nothing is saved)."""
    import json as _json

    from . import connector
    from .models import SourceCard
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    try:
        mp = _json.loads(p.get("map") or "{}")
    except ValueError:
        mp = {}
    g = next((x for x in connector.groups() if x["key"] == p.get("group", "")), None)
    c = SourceCard.objects.filter(pk=p["src"]).first() if str(p.get("src", "")).isdigit() else None
    ctx = {"T": None, "err": ""}
    if not g:
        ctx["err"] = "Unknown data need."
    elif not c:
        ctx["err"] = "Drag a column in from a card first."
    else:
        try:
            try:
                where = _json.loads(p.get("where") or "{}")
            except ValueError:
                where = {}
            ctx["T"] = connector.test_data(g, c, mp, slot_where=where)
        except Exception as e:  # noqa: BLE001 - the database's own error, shown as it is
            ctx["err"] = str(e)[:300]
    return HttpResponse(render_to_string("hmi/k/admin/_ctest.html", ctx, request=request))


@action("connectorValues")
def a_connector_values(request, s, p):
    """The values a column has in a card's rows: options for a filter's value box (a <datalist>)."""
    from . import connector
    from .models import SourceCard
    deny = _need(request, s, "connections.edit")
    if deny:
        return deny
    c = SourceCard.objects.filter(pk=p["src"]).first() if str(p.get("src", "")).isdigit() else None
    vals = []
    if c and p.get("col"):
        try:
            vals = connector.column_values(c, p["col"])
        except Exception:  # noqa: BLE001 - no suggestions is fine; the value can still be typed
            vals = []
    return HttpResponse("".join(f'<option value="{escape(v)}"></option>' for v in vals))


# Supervisor › Rules, in sections. Each rule: key, name, what it does, smallest value, unit, choices (value, label) or None.
# "set:" keys are plant settings (QC interval, Auto QC reminder, sizes in mm) rather than rules.
from instructions.translate import LANGS as WI_LANGS   # noqa: E402

RULE_GROUPS = [
    ("Downtime", "When the line counts as stopped and when operators are asked why.", [
        ("stopPpm", "Stopped at or below", "Speed readings at or below this count as downtime, unless the machine has a run signal (Admin › Connections › Machine data).", 0, "P/m", None),
        ("minDown", "Log a stop as downtime after", "Shorter stops still count against uptime but need no reason.", 1, "min", None),
        ("reasonAfter", "Ask for a reason once unexplained stops add up to", "Stops without a reason are collected until they reach this; then the operator must pick a reason. 0 asks at every stop.", 0, "min", None),
        ("shiftLogout", "Log an operator out after the shift change", "An operator still logged in this long after their shift ended, who hasn't said they're working into the next one, is logged out and it's noted on their shift. The line has no operator from the shift change until someone starts their shift. 0 = never.", 0, "min", None),
        ("startGrace", "Start-up time at the start of each shift", "Stops this soon after the shift's scheduled start aren't downtime. Breaks and lunches from the Scheduler's shifts never are.", 0, "min", None)]),
    ("Changeovers", "How long changeovers are planned for and when one counts as done.", [
        ("coMins", "Changeover allowance", "Time the Scheduler reserves between different parts.", 0, "min", None),
        ("rxStopCo", "A stop with a recipe change is a changeover", "When the machine stops and starts again on another recipe, the "
         "whole stop, from going down to running again, is logged as Changeover without asking for a reason. A supervisor can split "
         "it or change its reason afterwards (maintenance or anything else that happened in it).", 0, "", "bool"),
        ("skillsBlock", "Only certified people sign off steps", "A work instruction that needs skills (its Details) can only have its "
         "changeover steps ticked, its values recorded and its timed checks marked done by someone certified for them (Work instructions › "
         "Skills). Off: the kiosk only warns.", 0, "", "bool"),
        ("coRunMin", "Done once the machine runs for", "Running this long in a row during a changeover ends its time at the minute it started running; later stops are ordinary downtime. Shorter test runs don't end it. The operator still finishes the steps and next MO on the kiosk.", 1, "min", None),
        ("coCounter", "Clear the parts counter at a changeover", "A reminder on the changeover screen to reset the machine's parts counter. Check it: Finish changeover waits until the machine's counter reads 0 (machines whose counter the suite reads; with no machine data it isn't held up).", 0, "", [(2, "Check it's cleared"), (1, "Remind only"), (0, "Off")])]),
    ("QC checks", "How often QC checks come due and when one is late.", [
        ("set:autoQC", "Auto QC reminder", "Remind the operator when a QC check is due.", 0, "", "bool"),
        ("set:qcEvery", "QC check every", "How often the QC reminder comes due.", 5, "min", None),
        ("qcLate", "A check is late after", "A QC check saved this long after it was due needs a reason. The first check after a changeover is due as soon as the machine runs.", 0, "min", None)]),
    ("Pulling for the next order", "A reminder on the kiosk to pull what the next MO needs, a set time before the running MO is predicted to "
     "finish. The operator taps Pulled. Only when the next MO is another filter.", [
        ("pullMaterials", "Pull materials", "The next filter's media, side band, end band and foam material numbers and glue, from the Filter "
         "catalog. Minutes before the running MO finishes; 0 is off.", 0, "min", None),
        ("pullTooling", "Pull tooling", "The next filter's tooling, from the asset database's tooling lookup. Minutes before the running MO "
         "finishes; 0 is off.", 0, "min", None)]),
    ("Media rolls", "What operators record about the rolls they use.", [
        ("rollPhotos", "Roll pictures at start and end of shift", "At Start of shift, a picture of the roll they start with and its tag; at End shift, of the roll and tag they leave for the next shift.", 0, "",
         [(0, "Off"), (1, "Ask (can skip)"), (2, "Require")]),
        ("rollsLog", "Rolls used at End order and End shift", "How many media rolls they used on the order in that run. The order's total shows against the rolls planned in Scheduler › Orders.", 0, "",
         [(1, "Required"), (0, "Optional")])]),
    ("Maintenance", "Repair costs, repeat failures and pictures on requests.", [
        ("maintRate", "Labor rate", "What an hour of maintenance labor costs on a request's repair cost. One plant rate (no one's own wage). 0 leaves labor out of the costs.", 0, "$ / hour", None),
        ("caCount", "Suggest a corrective action after", "The same failure this many times on one machine within the days below: Maintenance suggests fixing the cause instead of more repairs.", 2, "failures", None),
        ("caDays", "…within", "The window for repeat failures.", 7, "days", None),
        ("failRequired", "Failure code to complete a repair", "A repair request (not a PM) can't be completed without its failure code.", 0, "", [(1, "Required"), (0, "Optional")]),
        ("photoDays", "Keep pictures on closed requests for", "Pictures are kept in the records database. 0 keeps them for good.", 0, "days", None)]),
    ("Line status targets", "The target so far on Supervisor › Line status (each line's own way of working it out is below).", [
        ("oeeGood", "OEE shown green at", "OEE at or above this is shown green in Reports and on the wall screen.", 1, "%", None),
        ("oeeRed", "OEE shown red below", "OEE under this is shown red in Reports and on the wall screen; between the two it's amber.", 1, "%", None),
        ("eff", "Expected efficiency", "For lines whose target is their rated speed: the share of the rated speed a shift is expected to make, stops and slow running included.", 1, "%", None)]),
    ("Screens", "Sign-out and how sizes are shown.", [
        ("adminTimeout", "Log out a shift lead after idle", "0 keeps admin mode on until someone logs out.", 0, "min", None),
        ("set:dimsMm", "Show filter sizes in mm", "On the operator screens: the run screen, Part info, the drawing and QC checks (operators type measurements in mm). Part data stays in inches; only what's shown and typed changes.", 0, "", "bool"),
        ("set:wiLang", "Second language for work instructions", "Each step gets a box for its text in this language, and the kiosk shows it under the English. Nothing is translated automatically: the person writing the step types it. Off: English only.", 0, "", WI_LANGS)]),
]


def inkjet_rows(s, lines):
    """Maintenance › Machines › Inkjet: each line's set-up, the tables of its database and the columns of its table (to pick
    from), and what it reads now."""
    from . import inkjet, machinedata
    machines = {m.name: m for m in Machine.objects.all()}
    tables, out = {}, []
    for line in lines:
        st = inkjet.setting(s.cfg, line)
        db = st["db"]
        if db not in tables:
            try:
                tables[db] = [t["name"] for t in machinedata.tables(db)]   # (names only: the page lists them)
            except Exception:  # noqa: BLE001 - a database that can't be reached just gives no list to pick from
                tables[db] = []
        try:
            cols = machinedata.columns(db, st["table"]) if st.get("table") else []
        except Exception:  # noqa: BLE001
            cols = []
        on = inkjet.configured(s.cfg, line)
        out.append({"line": line, "wired": inkjet.from_wiring(machines[line]) if line in machines and not on else None, "s": st, "on": on, "tables": tables[db], "cols": cols, "read": inkjet.read(line, s.cfg) if on else None,
                    "fields": [(k, label, st["cols"].get(k, "")) for k, label in inkjet.FIELDS]})
    return out


def rule_groups(rules, settings):
    out = []
    for title, sub, items in RULE_GROUPS:
        rows = []
        for k, label, help_, mn, unit, choices in items:
            setting = k.startswith("set:")
            key = k[4:] if setting else k
            v = (settings or {}).get(key) if setting else rules.get(key)
            rows.append({"k": key, "setting": setting, "label": label, "help": help_, "min": mn, "unit": unit, "v": v,
                         "bool": choices == "bool", "choices": choices if isinstance(choices, list) else None})
        out.append({"title": title, "sub": sub, "rows": rows})
    return out


# ------------------------------------------------------------------ Admin › Overview (the landing page)
FEED_NAMES = None


def overview(s):
    """Admin › Overview: Health's checks (plant/health.py) summed up, with where to fix each, the update state, recent
    errors and changes, and the quick actions this person may use. Only what the suite actually knows: anything it
    can't read says "Not available"."""
    from datetime import timedelta

    from plant import health
    H = health.build()
    feeds = dict(FEED_LABEL)
    now = H["now"]
    # each problem with the page that fixes it
    todo = []
    if not H["ticker"]["ok"]:
        todo.append(("The minute ticker isn't running: machine data, downtime and alerts stop until it is.", "health"))
    for m in H["machines"]:
        if m["state"] == "not reporting":
            todo.append((f"{m['name']} isn't reporting: {m['why']}", "machines"))
    for c in H["conns"]:
        if not c["ok"]:
            todo.append((f"{c['label']} connection is failing" + (f": {c['msg']}" if c["msg"] else "."), "connections"))
    for x in H["sources"]:
        if x["enabled"] and x["last_ok"] is False:
            todo.append((f"Data source {x['name']} is failing" + (f": {x['last_msg']}" if x["last_msg"] else "."), "connections"))
    if H["webhook"]["failing"]:
        todo.append((f"{H['webhook']['failing']} webhook deliveries are failing.", "alerts"))
    if H["backup"]["old"]:
        todo.append(("No database backup in the last 2 days." if H["backup"]["last"] else "No database backup has been made yet.", "backup"))
    off = H["backup"]["offsite"] or {}
    if off.get("on") and off.get("ok") is False:
        todo.append(("The last off-server copy of the backups failed.", "backup"))
    sen = H["sensors"]
    if sen and (sen["fault"] or sen["alarms"]):
        todo.append((f"Sensors: {sen['fault']} faulty, {sen['alarms']} alarm{'s' if sen['alarms'] != 1 else ''} open.", "sensors"))
    vid = H["cameras"]["video"] or {}
    if H["cameras"]["live"] and vid.get("supported") and not vid.get("fresh"):
        todo.append(("Live video isn't running.", "cameras"))
    for d in H["disks"]:
        if d.get("err") or d.get("low"):
            todo.append((f"{d['label']}: " + (d["err"] if d.get("err") else f"only {d['free'] / 1024 ** 3:.1f} GB free."), "health"))
    try:
        from plant import updates
        u = updates.info()
        st = u.get("state") or {}
        upd = {"version": u.get("version"), "revision": u.get("revision"), "installed": u.get("installed") or "", "status": st.get("status") or "idle",
               "message": st.get("message") or "", "next": {"version": st.get("version"), "revision": st.get("revision")} if st.get("status") in ("ready", "scheduled") else None}
        if upd["status"] in ("failed", "rejected"):
            todo.append((f"The last update {'failed' if upd['status'] == 'failed' else 'was rejected'}" + (f": {upd['message']}" if upd["message"] else "."), "updates"))
    except Exception as e:  # noqa: BLE001 - the update service's files may not be there (development)
        upd = {"error": str(e)}
    errs = [e for e in H["errors"] if e["at"] >= now - timedelta(hours=24)]
    from .models import AuditLog
    can = {k: s.can(p) for k, p in (("machines", "machines.edit"), ("connections", "connections.edit"), ("permissions", "permissions.manage"),
                                     ("backup", "backup.manage"), ("alerts", "alerts.edit"), ("updates", "updates.install"), ("sensors", "sensors.edit"),
                                     ("health", "connections.edit"))}
    return {"H": H, "todo": todo, "upd": upd, "errs24": errs, "errsShown": errs[:4], "can": can,
            "machines": [{**m, "feedLabel": feeds.get(m["feed"] or "none", m["feed"] or "Not connected"),
                          "ago": health.ago_text((now - m["last"]).total_seconds()) if m["last"] else None} for m in H["machines"]],
            "conns": [{**c, "ago": health.ago_text((now - c["t"]).total_seconds()) if c["t"] else None} for c in H["conns"]],
            "backupAgo": health.ago_text((now - H["backup"]["last"]).total_seconds()) if H["backup"]["last"] else None,
            "changes": list(AuditLog.objects.all()[:8])}


@action("ovBackup")
def a_ov_backup(request, s, p):
    """Overview › Back up now: the same backup as Admin › Backup, with the result as a message."""
    from plant import dbbackup
    deny = _need(request, s, "backup.manage")
    if deny:
        return deny
    try:
        x = dbbackup.make()
        engine.audit(engine.Ctx(user=s.actor), f"Backed up the database: {x['name']} ({x['size'] / 1e6:.1f} MB)")
        return thin.done(toast=f"Database backed up: {x['name']} ({x['size'] / 1e6:.1f} MB).", changed=True)
    except dbbackup.BackupError as e:
        return thin.refused(str(e))


AUDIT_PAGE = 100   # entries a page on Admin › Audit log


def audit_query(G):
    """Admin › Audit log's entries for its filters (from / to dates, who, kind, words), newest first, and the filters
    as read back. Also what the CSV download sends."""
    from datetime import datetime, timedelta

    from django.utils import timezone

    from .models import AuditLog

    def day(v):
        try:
            return datetime.strptime(str(v or "")[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    f = {"from": day(G.get("from")), "to": day(G.get("to")), "by": str(G.get("by") or "")[:120], "kind": str(G.get("kind") or "")[:30],
         "q": str(G.get("q") or "").strip()[:100]}
    qs = AuditLog.objects.all()
    tz = timezone.get_current_timezone()
    if f["from"]:
        qs = qs.filter(t__gte=timezone.make_aware(datetime.combine(f["from"], datetime.min.time()), tz))
    if f["to"]:
        qs = qs.filter(t__lt=timezone.make_aware(datetime.combine(f["to"] + timedelta(days=1), datetime.min.time()), tz))
    if f["by"]:
        qs = qs.filter(by=f["by"])
    if f["kind"]:
        qs = qs.filter(kind__in=("Other", "")) if f["kind"] == "Other" else qs.filter(kind=f["kind"])
    if f["q"]:
        for w in f["q"].split()[:6]:
            qs = qs.filter(what__icontains=w)
    return qs, f


def audit_page(G):
    from urllib.parse import urlencode

    from .models import AuditLog
    qs, f = audit_query(G)
    n = qs.count()
    pages = max(1, -(-n // AUDIT_PAGE))
    page = min(pages, max(1, int(G.get("page")) if str(G.get("page") or "").isdigit() else 1))
    rows = list(qs[(page - 1) * AUDIT_PAGE: page * AUDIT_PAGE])
    keep = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in f.items() if v}
    return {"rows": [{"a": a, "kind": a.kind or "Other"} for a in rows], "f": f, "n": n, "page": page, "pages": pages,
            "first": (page - 1) * AUDIT_PAGE + 1 if n else 0, "last": (page - 1) * AUDIT_PAGE + len(rows),
            "people": sorted(set(AuditLog.objects.values_list("by", flat=True).distinct()[:500]) - {""}, key=str.lower),
            "kinds": [k for k, _ in engine.AUDIT_KINDS] + ["Other"], "filtered": bool(keep),
            "q": urlencode(keep), "prev": urlencode({**keep, "page": page - 1}), "next": urlencode({**keep, "page": page + 1})}
