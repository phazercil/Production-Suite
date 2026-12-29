"""Maintenance › Machines: lines, their data feeds and tag systems."""
import json
import re

from hmi import engine, machinedata
from hmi.engine import Need, active_run, audit, cmd, config, line_of, need, refresh_schedule, rename_machine_records, settings_obj, to_number
from hmi.models import LineState, ShiftRun
from plant import netsafety
from plant.models import Machine, PALETTE, Shift


@cmd("lineAdd", "machines.edit")
def line_add(p, ctx):
    n = Machine.objects.filter(stage="s1").count() + 1
    while Machine.objects.filter(name=f"Machine {n}").exists():
        n += 1
    m = Machine.objects.create(name=f"Machine {n}", code=f"M{n}", stage="s1", speed_mode="fixed", ppm=200,
                               color=PALETTE[Machine.objects.count() % len(PALETTE)], feed_type="none",
                               sort=Machine.objects.count())
    m.shifts.set(Shift.objects.all())
    audit(ctx, f"Added machine {m.name}")
    return {"data": {"id": m.name}}


SOURCE_KEYS = {"db", "table", "orderCol", "keyCol", "keyVal", "maxAge"}


# prefix of the Admin field -> (Machine attribute, extra keys it takes, columns cleared when the table changes)
SOURCES = {"feed.src.": ("feed_src", {"timeCol"}, ("timeCol",)),
           "uptime.": ("uptime_src", {"type", "field", "runWhen"}, ("field",)),
           "err.": ("error_src", {"type", "field", "textField", "timeCol", "codeCol", "textCol", "ok"}, ("timeCol", "codeCol", "textCol"))}


def _set_source(m, f, v):
    """Admin > Machine data: one setting of the machine's table (feed.src.<key>), its run signal (uptime.<key>) or
    its errors and alarms (err.<key>). Table and column names are only stored here; they are checked against the
    database's own list whenever they are read."""
    from hmi import machinedata
    pre = next(x for x in SOURCES if f.startswith(x))
    attr, extra, cols = SOURCES[pre]
    key = f[len(pre):]
    cur = dict(getattr(m, attr) or {})
    need(key in SOURCE_KEYS | extra, "Unknown field.")
    clear = {c: "" for c in ("orderCol", "keyCol", *cols)}
    if attr == "feed_src" and key in ("db", "table", "keyCol", "keyVal"):
        cur.pop("where", None)    # set by hand here: no longer the connector builder's source card
        cur.pop("source", None)
    if key == "db":
        need(v in machinedata.TABLE_DBS, "Pick the machine data database or the asset database.")
        if cur.get("db") != v:
            cur.update(table="", **clear)
    elif key == "type":
        need(v in ("", "feed", "db"), "Unknown source.")
        if v == "db":
            cur.setdefault("db", "machines")
    elif key == "runWhen":
        need(v in ("high", "low"), "Pick High or Low.")
    elif key == "maxAge":
        try:
            v = max(0.0, min(1440.0, float(v or 0)))
        except (TypeError, ValueError):
            raise Need("Type the minutes as a number (0 = never).")
    else:
        v = str(v or "").strip()
        need(len(v) <= (200 if key == "ok" else 80 if key in ("keyVal", "field", "textField") else 64), "That is too long.")
        if key == "table" and cur.get("table") != v:
            cur.update(**clear)
    cur[key] = v
    if not cur.get("timeCol") and attr == "feed_src":
        cur.pop("timeCol", None)   # blank: the newest-row column is the time too
    setattr(m, attr, cur)


@cmd("lineFeedTest", "machines.edit")
def line_feed_test(p, ctx):
    """Admin > Machine data > Test: the newest row of the machine's table, run signal or alarm log, and what the
    suite reads from it. Changes nothing."""
    from hmi import machinedata, machineerrors
    m = line_of(p.get("id"))
    need(m, "Machine not found.")
    which = p.get("which") if p.get("which") in ("uptime", "err") else "feed"
    try:
        if which == "feed":
            need(m.feed_type == "db", "Test reads a database table; set the source to Database table first.")
        elif which == "uptime":
            need((m.uptime_src or {}).get("type") == "db", "Set the run signal to come from a database table first.")
        else:
            need((m.error_src or {}).get("type") == "db", "Set errors to come from an alarm log table first.")
            return {"data": {"rows": machineerrors.preview(m)}}
        return {"data": machinedata.preview(m, which)}
    except engine.integrations.ConnError as e:
        raise Need(str(e))
    except Need:
        raise
    except Exception as e:  # noqa: BLE001
        raise Need(f"Couldn't read it: {str(e)[:200]}")


@cmd("machineTables", "machines.edit")
def machine_tables(p, ctx):
    """Tables and their columns, for the machine-data pickers."""
    from hmi import machinedata
    db = p.get("db") or "machines"
    need(db in machinedata.TABLE_DBS, "Pick the machine data database or the asset database.")
    engine.integrations.liveconfig.refresh()
    need(db in engine.integrations.connections.databases, f"{engine.integrations.DB_NAMES[db]} is not set up yet. Add it under Databases and accounts above.")
    try:
        return {"data": {"db": db, "tables": machinedata.tables(db)}}
    except engine.integrations.ConnError as e:
        raise Need(str(e))


def tag_systems():
    """The other systems machines have a tag in (besides S2K's process code), e.g. PIM: Maintenance › Machines."""
    return [str(x) for x in config().get("tagSystems") or []]


def tag_param(name):
    """The placeholder a saved query uses for a system's tag: PIM → :tag_pim."""
    return "tag_" + (re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_") or "x")


def machine_params(m):
    """The machine's codes for a saved query: :line_code (S2K process code) and :tag_<system> for each system."""
    out = {"line_code": (m.code if m else "") or ""}
    for name in tag_systems():
        out[tag_param(name)] = ((m.tags or {}).get(name, "") if m else "") or ""
    return out


@cmd("tagSysAdd", "machines.edit")
def tag_sys_add(p, ctx):
    name = str(p.get("v") or "").strip()
    need(name, "Type the system's name, e.g. PIM.")
    need(len(name) <= 30, "System names can be up to 30 characters.")
    have = tag_systems()
    need(name.lower() not in [x.lower() for x in have] and name.upper() != "S2K", f"{name} is already there.")
    need(tag_param(name) not in [tag_param(x) for x in have], f"{name} would share a query placeholder with another system: pick another name.")
    st = settings_obj()
    st.config["tagSystems"] = have + [name]
    st.save()
    audit(ctx, f"Added the system {name} to machine tags (queries use :{tag_param(name)})")


@cmd("tagSysDel", "machines.edit")
def tag_sys_del(p, ctx):
    name = str(p.get("sys") or "")
    need(name in tag_systems(), "Unknown system.")
    st = settings_obj()
    st.config["tagSystems"] = [x for x in tag_systems() if x != name]
    st.save()
    for m in Machine.objects.all():
        if name in (m.tags or {}):
            m.tags = {k: v for k, v in m.tags.items() if k != name}
            m.save(update_fields=["tags"])
    audit(ctx, f"Removed the system {name} from machine tags")


@cmd("lineOperated", "machines.edit")
def line_operated(p, ctx):
    """An End Band / Arts & Crafts / Glue Bead line is a machine with operators (Operator Kiosk) or a station (Stations)."""
    m = Machine.objects.filter(name=p.get("id") or "").exclude(stage="s1").first()
    need(m, "That line isn't an End Band, Arts & Crafts or Glue Bead line.")
    on = bool(p.get("v"))
    need(on or not active_run(m), f"A shift is running on {m.name} at the Operator Kiosk. End it first.")
    if on:
        from scheduler.models import Job
        need(not Job.objects.filter(machine=m, op=m.stage, wip_started__isnull=False, wip_done__isnull=True).exists(),
             f"An MO is started on {m.name} at Stations. Complete it there first (or log what's done), then switch it to the Operator Kiosk.")
    m.operated = on
    m.save(update_fields=["operated"])
    audit(ctx, f"{m.name} is now " + ("a machine with operators (Operator Kiosk)" if on else "a station (Stations)"))
    return {"msg": f"{m.name} now runs from the " + ("Operator Kiosk" if on else "Stations screen") + "."}


@cmd("lineSet", "machines.edit")
def line_set(p, ctx):
    m = line_of(p.get("id"))
    need(m, "Machine not found.")
    busy = bool(active_run(m))
    was = machinedata.counter_source(m)
    f, v = p.get("f"), p.get("v")
    if f == "id":
        v = str(v or "").strip()
        need(v, "A machine needs a name.")
        need(len(v) <= 60, "Machine names can be up to 60 characters.")
        if v == m.name:
            return
        need(not Machine.objects.filter(name=v).exists(), f"{v} already exists.")
        old = m.name
        m.name = v
        m.save()
        rename_machine_records(old, v)
        audit(ctx, f"Renamed machine {old} to {v}")
        return
    if f == "code":
        m.code = str(v or "").strip().upper()
        need(len(m.code) <= 12, "Process codes can be up to 12 characters.")
    elif f == "tag":   # this machine's tag in another system (Maintenance › Machines, one column per system)
        sysname = str(p.get("sys") or "")
        need(sysname in tag_systems(), "Unknown system.")
        tag = str(v or "").strip()
        need(len(tag) <= 60, "Tags can be up to 60 characters.")
        tags = dict(m.tags or {})
        if tag:
            tags[sysname] = tag
        else:
            tags.pop(sysname, None)
        m.tags = tags
    elif f == "rated":
        need(float(v or 0) > 0, "Rated speed must be above 0.")
        m.ppm = float(v)
    elif f == "changeover":   # the changeover goal (also on Scheduler › Lines & Shifts)
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise Need("Type the changeover time in minutes.")
        need(0 <= n <= 1440, "The changeover time must be 0 to 1,440 minutes.")
        m.changeover_min = n
    elif f == "unit":
        from plant import units
        need(v in units.UNITS, "Pick pleats per minute, linear mm per second or parts per minute.")
        m.speed_unit = v
    elif f == "mmpp":
        try:
            n = float(v) if str(v or "").strip() else None
        except (TypeError, ValueError):
            raise Need("Type the mm per part as a number, or leave it blank.")
        need(n is None or 0 < n < 100000, "mm per part must be above 0.")
        m.mm_per_part = n
    elif f == "travel":   # an mm/s machine: which size of the filter lies along the belt
        from plant import units
        need(v in units.SIDES, "Pick the filter's width or length.")
        m.travel_side = v
    elif f == "color":
        need(re.match(r"^#[0-9a-fA-F]{6}$", str(v or "")), "Pick a color.")
        m.color = v
    elif f == "active":
        need(v or not busy, f"A shift is running on {m.name}. End it first.")
        m.active = bool(v)
    elif f == "feed.type":
        need(v in ("demo", "http", "push", "influx", "db", "none"), "Unknown feed type.")
        m.feed_type = v
        if v == "db":
            m.feed_src = {"db": "machines", "maxAge": 3, **(m.feed_src or {})}
        if v == "influx" and not m.feed_query:
            from hmi import influx
            m.feed_query = influx.default_query(m.name, influx.config()["version"])
    elif f == "feed.url":
        url = str(v or "").strip()
        if url:
            try:
                url = netsafety.check_url(url, f"The machine data address for {m.name}")
            except netsafety.NotPrivate as e:
                raise Need(str(e))
        need(len(url) <= 300, "That address is too long.")
        m.feed_url = url
    elif f == "feed.query":
        from hmi import influx
        q = str(v or "").strip()
        if q:
            try:
                influx.check_query(q, influx.config()["version"])
            except influx.InfluxError as e:
                raise Need(str(e))
        m.feed_query = q
    elif f == "feed.poll":
        m.feed_poll = max(2, int(float(v or 10)))
    elif f == "feed.ppmField":
        m.feed_ppm_field = str(v or "ppm").strip() or "ppm"
    elif f == "feed.countField":
        m.feed_count_field = str(v or "").strip()[:80]
    elif f == "countKind":
        need(v in ("total", "lifetime", "minute"), "Pick what the counter value is.")
        m.count_kind = v   # (the running log starts its counting afresh: see the end)
    elif f == "feed.utc":   # the report table's times are UTC with no zone (the Mec-Vil loggers)
        m.feed_src = {**(m.feed_src or {}), "utc": bool(v) and str(v).lower() not in ("0", "false", "off")}
    elif f == "belt":   # how the goal is worked out: pleats per minute (and pleats per filter), or a belt line
        need(v in ("ppm", "belt"), "Pick pleats per minute or belt.")
        src = dict(m.feed_src or {})
        src["belt"] = {"minGap": 15, "maxGap": 20, **(src.get("belt") or {}), "on": v == "belt"}
        m.feed_src = src
    elif f in ("belt.minGap", "belt.maxGap", "belt.sizeTol"):
        key = f.split(".")[1]
        txt = str(v or "").strip()
        try:
            n = float(txt) if txt else None
        except ValueError:
            raise Need("Type the size in mm as a number.")
        need(n is not None or key == "sizeTol", "Type the gap in mm.")
        need(n is None or 0 <= n <= 5000, "Type a size from 0 to 5,000 mm.")
        src = dict(m.feed_src or {})
        b = {"on": False, "minGap": 15, "maxGap": 20, **(src.get("belt") or {}), key: n}
        need(b["minGap"] <= b["maxGap"], "The minimum gap can't be more than the maximum.")
        src["belt"] = b
        m.feed_src = src
    elif f == "countFromSpeed":
        m.count_from_speed = bool(v) and str(v).lower() not in ("0", "false", "off")
    elif f == "feed.recipeField":
        m.feed_recipe_field = str(v or "").strip()[:80]
    elif f.startswith(("feed.src.", "uptime.", "err.")):
        _set_source(m, f, v)
    else:
        raise Need("Unknown field.")
    m.save()
    LineState.objects.filter(machine=m).update(feed={})
    if machinedata.counter_source(m) != was:   # the counter is read from somewhere else now: its next value starts afresh
        ShiftRun.objects.filter(machine=m, active=True).update(acc=0.0, last_count=None, count_drop=None)
    audit(ctx, f"{m.name} {f} set to {m.feed_url or '(blank)' if f == 'feed.url' else '(query changed)' if f == 'feed.query' else json.dumps(v)}")
    if f in ("rated", "active", "unit", "mmpp", "travel"):
        refresh_schedule("a machine change")


@cmd("feedById", "machines.edit")
def feed_by_id(p, ctx):
    """Admin › Connections › Machine data: find the newest row by the table's id instead of its time, on every line that
    reads this line's table, keeping the time column for when things happened. Rows that came in the same second (a
    logger catching up after an outage) are then never mixed up or missed."""
    first = line_of(p.get("id"))
    need(first, "Machine not found.")
    table = ((first.feed_src or {}).get("db", "machines"), (first.feed_src or {}).get("table"))
    done = []
    for m in Machine.objects.select_for_update().filter(feed_type="db"):
        if ((m.feed_src or {}).get("db", "machines"), (m.feed_src or {}).get("table")) != table:
            continue
        got = machinedata.by_id(m)
        if got:
            m.feed_src = {**m.feed_src, "orderCol": got[0], "timeCol": got[1]}
            m.save(update_fields=["feed_src"])
            LineState.objects.filter(machine=m).update(feed={})   # what it kept was by time: it finds its place again
            done.append(m.name)
    need(done, "These lines read by id already, or the table has no id column.")
    audit(ctx, f"Newest row found by id on {', '.join(done)} ({table[1]})")
    return {"msg": f"{', '.join(done)}: the newest row is now found by its id."}


@cmd("lineDel", "machines.edit")
def line_del(p, ctx):
    """Remove a machine or a line after the pleater (a station too: Maintenance › Machines lists both). Its runs on
    the Scheduler come off the board with it, recorded in Scheduler › Changes."""
    m = Machine.objects.filter(name=p.get("id") or "").first()
    need(m, "Machine not found.")
    need(not active_run(m), f"A shift is running on {m.name}. End it first.")
    from scheduler import changes
    from scheduler.models import Job
    need(not Job.objects.filter(machine=m, wip_started__isnull=False, wip_done__isnull=True).exists(),
         f"An MO is started on {m.name} at Stations. Complete it there first (or log what's done), then remove the line.")
    name = m.name
    with changes.recording(by=ctx.user.name if ctx.user else "", via="lineDel", why=f"{name} was removed"):
        m.delete()
    audit(ctx, f"Removed machine {name}")
    refresh_schedule("removing a machine")


@cmd("inkjetSet", "machines.edit")
def inkjet_set(p, ctx):
    """Maintenance › Machines › Inkjet: where a line's inkjet data is (database, table, newest-row column, the printer's
    row if the table has several), which column holds what, and which values mean right side up / upside down."""
    from hmi import inkjet
    from hmi.machinedata import TABLE_DBS
    line = str(p.get("m") or "")
    need(Machine.objects.filter(name=line).exists(), "That machine is no longer on file. Reload the page.")
    st = settings_obj()
    all_ = st.config.setdefault("inkjet", {})
    if str(p.get("off") or "") == "1":
        all_.pop(line, None)
        st.save(update_fields=["config"])
        audit(ctx, f"Inkjet on {line}: not read any more")
        return {"msg": f"{line}: the inkjet isn't read any more."}
    db = p.get("db") if p.get("db") in TABLE_DBS else "machines"
    clip = lambda k, n=80: str(p.get(k) or "").strip()[:n]   # noqa: E731
    s = {"db": db, "table": clip("table", 120), "order": clip("order"), "key": clip("key"), "keyVal": clip("keyVal"),
         "cols": {k: clip(f"col_{k}") for k, _ in inkjet.FIELDS if clip(f"col_{k}")},
         "up": clip("up", 200), "down": clip("down", 200)}
    if clip("tags"):   # one value per row (the Mec-Vil loggers' report table): each field has rows of its own
        s.update(tags=clip("tags"), value=clip("value"), cols={})
        need(s["key"], "Pick the tag column (source in the report table).")
        need(s["value"], "Pick the value column (reportedvalue in the report table).")
        s["keyVal"] = ""
        if clip("full"):
            s["full"] = to_number(clip("full"))
            need(s["full"] and s["full"] > 0, "A full ink level: a number above 0.")
    need(s["table"], "Pick the table the inkjet's data is in.")
    need(s["order"], "Pick the column that tells which row is newest (a time or an id).")
    need(s["cols"] or s.get("tags"), "Pick at least one column to show (message, job, count…).")
    need(not s["key"] or s["keyVal"] or s.get("tags"), "Say which printer's rows to read (the value in the printer column).")
    need("orient" not in s["cols"] or s["up"] or s["down"], "Say which values mean right side up and upside down.")
    try:
        s["low"] = max(0.0, min(100.0, float(p.get("low") or 15)))
    except ValueError:
        raise Need("Low level warning: a number (percent).")
    raw = str(p.get("transit") or "").strip()
    if raw:   # filters between the cutter and the inkjet: the misprint alert's allowance (blank: no alert)
        try:
            s["transit"] = int(raw)
        except ValueError:
            raise Need("Filters between the cutter and the inkjet: a whole number.")
        need(0 <= s["transit"] <= 200, "Filters between the cutter and the inkjet: 0 to 200.")
        need("count" in s["cols"] or s.get("tags"), "The misprint alert needs the inkjet's print count: pick its column.")
    all_[line] = s
    st.save(update_fields=["config"])
    r = inkjet.read(line, st.config, fresh=True)
    audit(ctx, f"Inkjet on {line}: read from {s['table']}")
    return {"msg": f"{line}: inkjet saved." + ("" if r.get("ok") else f" Reading it failed: {r.get('err')}")}


@cmd("machineParamsSave", "machines.edit")
def machine_params_save(p, ctx):
    """Maintenance › Machine parameters: one machine's whole list. rows: [{name, target, min, max, unit, desc}]; a row with
    no name is dropped. Targets and limits can be formulas on the filter's data (as in a work instruction)."""
    from instructions.cmds import _clean_params
    m = str(p.get("machine") or "")
    need(m and m in machine_names(), "Pick a machine.")
    rows = _clean_params(p.get("rows") or [])
    names = [" ".join(r["name"].lower().split()) for r in rows]
    need(len(names) == len(set(names)), "Two parameters have the same name: give each its own.")
    st = settings_obj()
    cfg = st.config
    by = dict(cfg.get("machineParams") or {})
    if rows:
        by[m] = rows
    else:
        by.pop(m, None)
    cfg["machineParams"] = by
    st.config = cfg
    st.save()
    audit(ctx, f"Machine parameters for {m}: {len(rows)} saved")
    return {"msg": f"{m}: {len(rows)} parameter{'s' if len(rows) != 1 else ''} saved."}


def machine_names():
    from plant.models import Machine
    return set(Machine.objects.filter(active=True).values_list("name", flat=True))


@cmd("setupCheckSave", "machines.edit")
def setup_check_save(p, ctx):
    """Quality › Setup checks: add or change a check (a machine value against the filter's design)."""
    import uuid

    from hmi import setupchecks as sc
    from plant.models import Machine
    name = str(p.get("name") or "").strip()[:80]
    mk, dk = str(p.get("machine") or ""), str(p.get("design") or "")
    need(mk in sc.MACHINE_LABEL, "Pick what the machine sends.")
    need(dk in sc.DESIGN_LABEL, "Pick what to check it against.")
    kinds = {k: t for k, _, t in sc.DESIGN}
    need(sc.KIND[mk] == kinds[dk] or {sc.KIND[mk], kinds[dk]} <= {"text"},
         f"{sc.MACHINE_LABEL[mk]} can't be checked against {sc.DESIGN_LABEL[dk].split(' (')[0].lower()}: one is a number, the other text or an orientation.")
    tol = str(p.get("tol") or "").strip()
    if tol:
        try:
            need(0 <= float(tol) <= 100000, "The tolerance must be 0 or more.")
        except ValueError:
            raise Need("Type the tolerance as a number, or leave it blank for an exact match.")
    need(not tol or sc.KIND[mk] == "num", "A tolerance only applies to numbers.")
    action = p.get("action") or "warn"
    need(action in ("warn", "verify"), "Pick what happens when it doesn't match.")
    known = set(Machine.objects.values_list("name", flat=True))
    lines = [x for x in (p.get("lines") or []) if x in known]
    st = settings_obj()
    cks = list(st.config.get("setupChecks") or [])
    cid = str(p.get("id") or "") or uuid.uuid4().hex[:8]
    c = {"id": cid, "name": name or f"{sc.MACHINE_LABEL[mk]} vs {sc.DESIGN_LABEL[dk].split(' (')[0].lower()}", "machine": mk, "design": dk,
         "tol": float(tol) if tol else None, "toInches": bool(p.get("toInches")) and sc.KIND[mk] == "num", "action": action,
         "log": bool(p.get("log")), "lines": lines, "on": p.get("on", True) not in (False, "0", "false", "")}
    i = next((n for n, x in enumerate(cks) if x.get("id") == cid), None)
    if i is None:
        cks.append(c)
    else:
        cks[i] = c
    st.config["setupChecks"] = cks
    st.save()
    audit(ctx, f"Setup check {'added' if i is None else 'changed'}: {c['name']} ({mk} against {dk}"
               + (f" ± {c['tol']:g}" if c["tol"] else "") + f", {action}{', logged' if c['log'] else ''}; {', '.join(lines) or 'every line'})")
    return {"msg": f"Saved: {c['name']}."}


@cmd("setupCheckDelete", "machines.edit")
def setup_check_delete(p, ctx):
    st = settings_obj()
    cks = list(st.config.get("setupChecks") or [])
    c = next((x for x in cks if x.get("id") == str(p.get("id") or "")), None)
    need(c, "That check isn't there any more.")
    st.config["setupChecks"] = [x for x in cks if x is not c]
    st.save()
    audit(ctx, f"Setup check removed: {c.get('name')}")
    return {"msg": f"Removed: {c.get('name')}."}


@cmd("setupVerify")
def setup_verify(p, ctx):
    """The operator checked a setup check that doesn't match (hmi/setupchecks.py) and it's right, or was fixed: it stops
    asking for this mismatch on this MO. Logged with who."""
    from hmi import setupchecks
    from hmi.engine import shift_of
    from hmi.models import LineState
    sh = shift_of(p, ctx)
    ls = LineState.objects.filter(machine=sh.machine).first()
    r = setupchecks.verify(sh.line, ((ls.feed if ls else {}) or {}).get("setup"), str(p.get("id") or ""), ctx.by)
    need(r, "That check matches now, or doesn't need verifying: nothing to verify.")
    engine.event("setup_verified", {"line": sh.line, "mo": r["mo"], "check": r["name"], "got": r["got"], "want": r["want"], "by": ctx.by})
    audit(ctx, f"Setup check on {sh.line} verified: {r['name']}, machine {r['got']}, filter {r['want']} (MO {r['mo']})")
    return {"msg": "Verified. Thanks for checking."}


@cmd("inkjetVerify", "floor.override")
def inkjet_verify(p, ctx):
    """A supervisor confirms that an inkjet that doesn't match the filter is right as it is: the check is cleared until
    the MO or what's printed changes. Logged with who, and who was running the line. (Fixed at the printer, the check
    clears by itself.)"""
    from hmi import inkjet
    from hmi.engine import shift_of
    sh = shift_of(p, ctx)
    problems = inkjet.check(sh.line, config(), sh.mo)
    need(problems, "The inkjet matches the filter now: nothing to verify.")
    inkjet.verified(sh.line, sh.mo, problems)
    what = "; ".join(f"{x['what']} {x['printed']} (filter: {x['wanted']})" for x in problems)
    engine.event("inkjet_verified", {"line": sh.line, "mo": sh.mo.number if sh.mo else "", "what": what, "by": ctx.by})
    audit(ctx, f"Inkjet check on {sh.line} confirmed by {ctx.by}" + (f" (operator: {sh.user_name})" if sh.user_name else "") + f": {what}")
    return {"msg": f"Confirmed by {ctx.by}."}
