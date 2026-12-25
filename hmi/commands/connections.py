"""Admin › Connections: database connections, the connection builder and saved queries."""
import re
from django.conf import settings as dj_settings
from django.db.models import Max

from hmi import engine
from hmi.engine import Need, audit, cmd, need, settings_obj
from hmi.machinedata import counter_source
from hmi.models import LineState, SavedQuery, ShiftRun
from plant import netsafety
from plant.models import Machine, PlantSettings
from plant.util import ms


def _db_fields(group, f):
    """The fields typed on the Admin page for a database; a blank password keeps the saved one."""
    from plant import liveconfig
    from plant.envfile import read_env
    prefix, what = liveconfig.DB_GROUPS[group]
    saved = read_env(liveconfig.env_path())
    f = f if isinstance(f, dict) else {}
    out = {"host": str(f.get("host") or "").strip(), "port": str(f.get("port") or "3306").strip(), "name": str(f.get("name") or "").strip(),
           "user": str(f.get("user") or "").strip(), "password": str(f.get("password") or ""), "internet": f.get("internet") in (True, "1", "on", "true"),
           "kind": str(f.get("kind") or "auto") if str(f.get("kind") or "auto") in ("auto", "mysql", "mssql", "postgres") else "auto"}
    if not out["password"] and saved.get(f"{prefix}_HOST"):
        out["password"] = saved.get(f"{prefix}_PASSWORD", "")
    need("\n" not in out["password"] and "\r" not in out["password"] and '"' not in out["password"],
         "That password has a character the settings file can't hold (a line break or a double quote).")
    return prefix, what, out


def _records_db():
    from django.db import connections
    db = connections.settings.get("default", {})
    return (db.get("HOST", ""), str(db.get("PORT", "")), str(db.get("NAME", ""))) if "mysql" in db.get("ENGINE", "") else None


def _db_bad(group, f):
    """Why this database login can never be used (it isn't saved); None if it can be saved."""
    from plant.dbcheck import precheck
    _, what, v = _db_fields(group, f)
    return precheck(v["host"], v["port"], v["name"], v["user"], what, records=_records_db(), internet=v["internet"])


def _db_test(group, f):
    from plant.dbcheck import test_read_only
    prefix, what, v = _db_fields(group, f)
    return prefix, what, v, test_read_only(v["host"], v["port"], v["name"], v["user"], v["password"], what, records=_records_db(), internet=v["internet"],
                                           kind=v["kind"])


@cmd("connInfo", "connections.edit")
def conn_info(p, ctx):
    from plant import liveconfig
    return {"data": liveconfig.info()}


def _influx_fields(f):
    """The InfluxDB settings typed on the Admin page; a blank token or password keeps the saved one."""
    from plant import liveconfig
    from plant.envfile import read_env
    from plant.liveconfig import TEXT_RE

    from hmi import influx
    saved = read_env(liveconfig.env_path())
    f = f if isinstance(f, dict) else {}
    c = {"url": str(f.get("url") or "").strip().rstrip("/"), "version": "1" if str(f.get("version")) == "1" else "2",
         "org": str(f.get("org") or "").strip(), "token": str(f.get("token") or "").strip(), "user": str(f.get("user") or "").strip(),
         "db": str(f.get("db") or "").strip(), "out": str(f.get("out") or "").strip()}
    need(c["url"], "Type the InfluxDB address, for example http://192.168.100.40:8086.")
    try:
        c["url"] = netsafety.check_url(c["url"], "The InfluxDB address").rstrip("/")
    except netsafety.NotPrivate as e:
        raise Need(str(e))
    if not c["token"] and saved.get("INFLUX_URL"):
        c["token"] = saved.get("INFLUX_TOKEN", "")
    for k, label in (("org", "organization"), ("token", "token"), ("user", "user name"), ("db", "database")):
        need(not c[k] or TEXT_RE.match(c[k]), f"That {label} has a character the settings file can't hold.")
    need(not c["out"] or influx.NAME_RE.match(c["out"]), "Use letters, numbers, _ - . or / for the bucket the suite writes to.")
    if c["version"] == "2":
        need(c["org"], "Type the InfluxDB organization (name or ID).")
        need(c["token"], "Paste an InfluxDB API token.")
    return c


@cmd("connTest", "connections.edit")
def conn_test(p, ctx):
    group = p.get("group")
    if group == "influx":
        from hmi import influx
        try:
            r = influx.test(_influx_fields(p.get("fields")))
        except influx.InfluxError as e:
            r = {"ok": False, "msg": str(e)}
        return {"data": r}
    need(group in ("assets", "s2k", "machines"), "Unknown connection.")
    *_, r = _db_test(group, p.get("fields"))
    return {"data": r}


@cmd("connSave", "connections.edit")
def conn_save(p, ctx):
    from plant import liveconfig
    from plant.liveconfig import TEXT_RE
    group, f = p.get("group"), p.get("fields") if isinstance(p.get("fields"), dict) else {}
    if group in ("assets", "s2k", "machines"):
        # saved even when the server doesn't answer yet (it can be fixed on the database side and tested later);
        # only a login that could never be used is refused
        prefix, what, v = _db_fields(group, f)
        need(not _db_bad(group, f), _db_bad(group, f))
        _, _, _, r = _db_test(group, f)
        from plant.dbkinds import KINDS
        kind = r.get("kind") or (v["kind"] if v["kind"] in KINDS else "mysql")
        liveconfig.save({f"{prefix}_HOST": v["host"], f"{prefix}_PORT": v["port"], f"{prefix}_NAME": v["name"],
                         f"{prefix}_USER": v["user"], f"{prefix}_PASSWORD": v["password"], f"{prefix}_INTERNET": "1" if v["internet"] else None,
                         f"{prefix}_KIND": kind})
        engine.integrations.set_conn(group, r["ok"], f"{r.get('tables', 0)} tables (read-only)" if r["ok"] else r["msg"])
        audit(ctx, f"{what} connection set to {v['name']} on {v['host']}:{v['port']} as {v['user']} ({KINDS[kind]['label']})"
                   + (" (outside the plant network, allowed by this login)" if v["internet"] else "") + ("" if r["ok"] else " — not connecting yet"))
        if not r["ok"]:
            return {"msg": f"{what} saved, but it isn't connecting yet: {r['msg']}", "data": {**liveconfig.info(), "warn": True}}
        return {"msg": f"{what} saved. {r['msg']}" + (" Note: this login is allowed to change data; a read-only login is safer." if r.get("writable") else ""),
                "data": liveconfig.info()}
    if group == "s2kapi":
        from urllib.parse import urlsplit
        url = str(f.get("url") or "").strip()
        u = urlsplit(url)
        need(u.scheme == "https" and u.hostname and not (u.username or u.password) and len(url) <= 500,
             "Type the S2K API address, starting with https:// (e.g. https://api.aps.dev/datalake/api/open-mos/).")
        comp, loc = str(f.get("company") or "").strip(), str(f.get("location") or "").strip()
        need(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", comp), "Type the company (e.g. 1).")
        need(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", loc), "Type the location (e.g. 07).")
        token = str(f.get("token") or "").strip()
        saved = liveconfig.info()["s2kapi"]
        need(token or saved["hasToken"], "Paste the S2K API token.")
        need(not token or TEXT_RE.match(token), "That token has a character the settings file can't hold.")
        base = url.split("?")[0]
        liveconfig.save({"S2K_API_URL": base, "S2K_API_COMPANY": comp, "S2K_API_LOCATION": loc, **({"S2K_API_TOKEN": token} if token else {})})
        audit(ctx, f"S2K API set to {base} (company {comp}, location {loc})" + (", new token" if token else ""))
        return {"msg": "S2K API saved. Test it to see the open MOs it sends.", "data": liveconfig.info()}
    if group == "paycom":
        sid = str(f.get("sid") or "").strip()
        token = str(f.get("token") or "")
        saved = liveconfig.info()["paycom"]
        need(TEXT_RE.match(sid), "Type the Paycom SID.")
        need(token or saved["hasToken"], "Type the Paycom API token.")
        need(not token or TEXT_RE.match(token), "That token has a character the settings file can't hold.")
        liveconfig.save({"PAYCOM_SID": sid, **({"PAYCOM_TOKEN": token} if token else {})})
        audit(ctx, "Paycom login changed")
        return {"msg": "Paycom login saved. Use Test on the Paycom row to check it.", "data": liveconfig.info()}
    if group == "grafana":
        tok = str(f.get("token") or "").strip()
        need(re.match(r"^[A-Za-z0-9_=.-]{20,300}$", tok), "Paste the Grafana service account token (it starts with glsa_).")
        liveconfig.save({"GRAFANA_TOKEN": tok})
        audit(ctx, "Grafana token changed")
        return {"msg": "Grafana token saved. Reports can now show Grafana panels.", "data": liveconfig.info()}
    if group == "influx":
        from hmi import influx
        c = _influx_fields(f)
        try:
            r = {"ok": True, "msg": influx.test(c)["msg"]}
        except influx.InfluxError as e:
            r = {"ok": False, "msg": str(e)}
        liveconfig.save({"INFLUX_URL": c["url"], "INFLUX_VERSION": c["version"], "INFLUX_ORG": c["org"], "INFLUX_TOKEN": c["token"],
                         "INFLUX_USER": c["user"], "INFLUX_DB": c["db"], "INFLUX_WRITE_BUCKET": c["out"]})
        engine.integrations.set_conn("influx", r["ok"], r["msg"])
        PlantSettings.bump()
        st = settings_obj()
        if (st.conn.get("influxOut") or {}).get("bucket") != c["out"]:
            st.conn["influxOut"] = {"bucket": c["out"]}  # a new bucket starts from the last 7 days again
            st.save(update_fields=["conn"])
        audit(ctx, f"InfluxDB connection set to {c['url']}" + (f", writing suite records to {c['out']}" if c["out"] else "")
                   + ("" if r["ok"] else " — not connecting yet"))
        if not r["ok"]:
            return {"msg": f"InfluxDB saved, but it isn't connecting yet: {r['msg']}", "data": {**liveconfig.info(), "warn": True}}
        return {"msg": f"InfluxDB saved. {r['msg']}." + (f" Suite records will be copied to {c['out']} every minute." if c["out"] else ""),
                "data": liveconfig.info()}
    if group == "github":
        from plant import ghupdates
        repo = str(f.get("repo") or "").strip() or ghupdates.DEFAULT_REPO
        token = str(f.get("token") or "").strip()
        saved = liveconfig.info()["github"]
        need(ghupdates.REPO_RE.match(repo), "The repository should look like owner/name, e.g. phazercil/Production-Suite.")
        need(token or saved["hasToken"], "Paste a GitHub token that can read the repository.")
        need(not token or re.match(r"^[A-Za-z0-9_]{20,255}$", token), "That doesn't look like a GitHub token (they start with github_pat_ or ghp_).")
        err = ""
        try:
            ghupdates.check({"repo": repo, "token": token or dj_settings.SUITE.get("GITHUB_UPDATES_TOKEN", ""), "daily": False})
        except ghupdates.GHError as e:
            err = str(e)
        liveconfig.save({"GITHUB_UPDATES_REPO": repo, "GITHUB_UPDATES_CHECK": "1" if f.get("daily") else None, **({"GITHUB_UPDATES_TOKEN": token} if token else {})})
        audit(ctx, f"Updates from GitHub set up ({repo}{', checked daily' if f.get('daily') else ''})" + (" — not working yet" if err else ""))
        if err:
            return {"msg": f"Updates from GitHub saved, but it isn't working yet: {err}", "data": {**liveconfig.info(), "warn": True}}
        return {"msg": "Updates from GitHub saved. The token works.", "data": liveconfig.info()}
    if group == "feed":
        key = str(f.get("key") or "").strip() or liveconfig.new_feed_key()
        need(re.match(r"^[A-Za-z0-9_-]{16,128}$", key), "Use 16 to 128 letters, numbers, - or _ for the feed key.")
        liveconfig.save({"FEED_KEY": key})
        audit(ctx, "Machine feed key changed")
        return {"msg": "Feed key saved. Machines that push readings must send it in the X-Feed-Key header.", "data": liveconfig.info(), "key": key}
    raise Need("Unknown connection.")


@cmd("connRemove", "connections.edit")
def conn_remove(p, ctx):
    from plant import liveconfig
    group = p.get("group")
    keys = {"assets": ["ASSET_DB_HOST", "ASSET_DB_PORT", "ASSET_DB_NAME", "ASSET_DB_USER", "ASSET_DB_PASSWORD", "ASSET_DB_INTERNET", "ASSET_DB_KIND"],
            "s2k": ["S2K_DB_HOST", "S2K_DB_PORT", "S2K_DB_NAME", "S2K_DB_USER", "S2K_DB_PASSWORD", "S2K_DB_INTERNET", "S2K_DB_KIND"],
            "machines": ["MACHINE_DB_HOST", "MACHINE_DB_PORT", "MACHINE_DB_NAME", "MACHINE_DB_USER", "MACHINE_DB_PASSWORD", "MACHINE_DB_INTERNET", "MACHINE_DB_KIND"],
            "paycom": ["PAYCOM_SID", "PAYCOM_TOKEN"], "s2kapi": ["S2K_API_URL", "S2K_API_COMPANY", "S2K_API_LOCATION", "S2K_API_TOKEN"], "feed": ["FEED_KEY"], "grafana": ["GRAFANA_TOKEN"],
            "github": ["GITHUB_UPDATES_REPO", "GITHUB_UPDATES_TOKEN", "GITHUB_UPDATES_CHECK"],
            "influx": ["INFLUX_URL", "INFLUX_VERSION", "INFLUX_ORG", "INFLUX_TOKEN", "INFLUX_USER", "INFLUX_DB", "INFLUX_WRITE_BUCKET"]}.get(group)
    need(keys, "Unknown connection.")
    liveconfig.save({k: None for k in keys})
    st = settings_obj()
    if group in st.conn or (group == "influx" and "influxOut" in st.conn):
        st.conn.pop(group, None)
        if group == "influx":
            st.conn.pop("influxOut", None)
        st.save(update_fields=["conn"])
    audit(ctx, f"Removed the {group} connection")
    return {"msg": "Connection removed.", "data": liveconfig.info()}


@cmd("testConn", "connections.edit")
def test_conn(p, ctx):
    ok, msg = engine.integrations.test(p.get("k"))
    return {"data": {"ok": ok, "msg": msg}}


@cmd("testAll", "connections.edit")
def test_all(p, ctx):
    keys = ["store", "grafana", "assets", "paycom", "s2k", "people", "webhook"] + [f"feed:{m.name}" for m in Machine.objects.filter(Machine.kiosk_q())]
    res = [engine.integrations.test(k) for k in keys]
    return {"msg": f"{sum(1 for ok, _ in res if ok)} of {len(res)} connections OK"}


QUERY_DB = {"part_spec": "assets", "part_drawing": "assets", "part_tooling": "assets", "filter_3d": "assets", "s2k_mos": "s2k"}


def _which_db(p):
    db = p.get("db") or "assets"
    need(db in engine.integrations.DB_NAMES, "Unknown database.")
    need(db in engine.integrations.connections.databases, f"{engine.integrations.DB_NAMES[db]} is not set up on the server. Run the installer again to add it.")
    return db


@cmd("dbSchema", "connections.edit")
def db_schema(p, ctx):
    try:
        return {"data": engine.integrations.schema(_which_db(p))}
    except engine.integrations.ConnError as e:
        raise Need(str(e))


@cmd("dbPreview", "connections.edit")
def db_preview(p, ctx):
    try:
        return {"data": engine.integrations.preview(str(p.get("table") or ""), _which_db(p))}
    except engine.integrations.ConnError as e:
        raise Need(str(e))


@cmd("dbTest", "connections.edit")
def db_test(p, ctx):
    db = _which_db(p)
    try:
        return {"data": engine.integrations.run_saved(str(p.get("sql") or ""), p.get("params") or {}, limit=500, db=db)}
    except Need:
        raise
    except Exception as e:
        raise Need(str(e))


def _schema_of(db):
    try:
        return {t["name"]: {c["name"] for c in t["columns"]} for t in engine.integrations.schema(db)["tables"]}
    except engine.integrations.ConnError as e:
        raise Need(str(e))


def _apply_group(g, c, mp, ctx, slot_where=None, run2_name=None):
    """Save one data need as reading source card c (its table and filters) with these column links."""
    from hmi import connector
    db, table = c.db, c.table
    slots = {s_["k"]: s_ for s_ in g["slots"]}
    mp = {k: str(v) for k, v in (mp or {}).items() if k in slots and str(v or "").strip()}
    need(db in g["dbs"], f"{g['title']} needs a column from the {' or '.join(connector.DB_LABEL[d] for d in g['dbs'])}.")
    need(db in connector.ready_dbs(), f"{connector.DB_LABEL[db]} isn't set up yet (Admin › Connections).")
    sch = _schema_of(db)
    need(table in sch, f'There is no table "{table}" in the {connector.DB_LABEL[db]}.')
    bad = [x for x in [*mp.values(), *(f["col"] for f in c.filters or [])] if x not in sch[table]]
    need(not bad, f'The table "{table}" has no column ' + ", ".join(f'"{x}"' for x in dict.fromkeys(bad)) + ".")
    miss = [slots[k]["label"] for k in slots if slots[k]["req"] and not mp.get(k)]
    need(not miss, f"{g['title']}: still needed: " + ", ".join(miss) + ".")
    filters = [{"col": f["col"], "val": str(f.get("val", ""))} for f in c.filters or []]
    if g["kind"] == "machine":
        m = Machine.objects.select_for_update().get(pk=int(g["key"][2:]))
        sw = connector.clean_slot_where(g["state"].get("where") if slot_where is None else slot_where)
        sw = {k: v for k, v in sw.items() if mp.get(k)}
        bad = sorted({f["col"] for v in sw.values() for f in v if f["col"] not in sch[table]})
        need(not bad, f'The table "{table}" has no column ' + ", ".join(f'"{x}"' for x in bad) + ".")
        empty = [slots[k]["label"].split(" (")[0] for k, v in sw.items() if any(not f["val"] for f in v)]
        need(not empty, "Type the value to keep for: " + ", ".join(empty) + ".")

        def rows_of(f_card, f_slots):   # what tells a machine's own rows apart: its card's filter and its speed's own filter
            return connector.norm_filters(list(f_card or []) + list((f_slots or {}).get("ppm") or []))
        # one table can log every machine: each machine reads only its own rows
        mine = rows_of(filters, sw)
        others = [o for o in Machine.objects.filter(active=True, feed_type="db").exclude(pk=m.pk)
                  if (o.feed_src or {}).get("db", "machines") == db and (o.feed_src or {}).get("table") == table]
        need(not others or mine, f"{', '.join(o.name for o in others)} also read{'s' if len(others) == 1 else ''} {table}. "
                                 f"Give {m.name} a card with a filter for its rows (e.g. machine = {m.name}), or a filter on its speed "
                                 f"(e.g. tag = {m.name}_Speed).")
        same = [o.name for o in others if rows_of((o.feed_src or {}).get("where") or (
            [{"col": o.feed_src["keyCol"], "val": o.feed_src.get("keyVal", "")}] if (o.feed_src or {}).get("keyCol") else []),
            (o.feed_src or {}).get("slotWhere")) == mine]
        need(not same, f"{', '.join(same)} already read{'s' if len(same) == 1 else ''} exactly these rows of {table}. "
                       f"Give {m.name} its own card or speed filter for its rows (e.g. machine = {m.name}).")
        was = counter_source(m)
        src = dict(m.feed_src or {}) if m.feed_type == "db" else {}
        src["slotWhere"] = sw
        if mp.get("run2"):   # a second machine running with this one: the line runs only while both do
            name = re.sub(r"\s+", " ", str(g["state"].get("run2Name", "") if run2_name is None else run2_name)).strip()[:60]
            need(name, "Name the second run signal (e.g. the machine running with " + m.name + ").")
            src["run2"] = {"field": mp["run2"], "name": name, "runWhen": (src.get("run2") or {}).get("runWhen") or "high"}
        else:
            src.pop("run2", None)
        if mp.get("pleats"):   # the machine's own pleats per filter (its recipe), for throughput
            src["pleatsField"] = mp["pleats"]
        else:
            src.pop("pleatsField", None)
        from hmi.machinedata import EXTRA
        src["fields"] = {k: mp[k] for k in mp if (k in EXTRA or k.startswith(connector.MP)) and mp.get(k)}   # alarms, a belt line's inputs, parameters
        src.update(db=db, table=table, orderCol=mp["orderCol"], source=c.pk, where=filters,
                   keyCol=filters[0]["col"] if len(filters) == 1 else "", keyVal=filters[0]["val"] if len(filters) == 1 else "")
        src.setdefault("maxAge", 3)
        if src.get("timeCol") not in sch[table]:   # the row's time, when the newest row is found by an id
            src.pop("timeCol", None)
        m.feed_type, m.feed_src = "db", src
        m.feed_ppm_field, m.feed_count_field, m.feed_recipe_field = mp["ppm"], mp.get("count", ""), mp.get("recipe", "")
        up = dict(m.uptime_src or {})
        if mp.get("run"):
            m.uptime_src = {"type": "feed", "field": mp["run"], "runWhen": up.get("runWhen") or "high"}
        elif up.get("type") == "feed":
            m.uptime_src = {}
        er = dict(m.error_src or {})
        if mp.get("errCode") or mp.get("errText"):
            m.error_src = {"type": "feed", "field": mp.get("errCode", ""), "textField": mp.get("errText", ""), "ok": er.get("ok", "")}
        elif er.get("type") == "feed":
            m.error_src = {}
        m.save()
        LineState.objects.filter(machine=m).update(feed={})
        if counter_source(m) != was:   # the counter is read from somewhere else now: its next value starts afresh
            ShiftRun.objects.filter(machine=m, active=True).update(acc=0.0, last_count=None, count_drop=None)
        audit(ctx, f"Connector builder: {m.name} reads card \"{c.title}\" ({table}" + "".join(f", {f['col']} = {f['val']}" for f in filters)
                   + " in the " + connector.DB_LABEL[db] + "): " + ", ".join(f"{slots[k]['label'].split(' (')[0]} = {v}" for k, v in mp.items()))
        return f"{m.name} now reads its data from {c.title}"
    from hmi import kadmin
    try:
        if g["kind"] == "s2k":
            sql = kadmin.s2k_build_sql({"table": table, **mp, "where": filters})
            name = "s2k_mos"
        else:
            name = g["key"][2:]
            sw = connector.clean_slot_where(g["state"].get("where") if slot_where is None else slot_where, keys=set(g.get("filterable") or []))
            bad = sorted({f["col"] for v in sw.values() for f in v if f["col"] not in sch[table]})
            need(not bad, f'The table "{table}" has no column ' + ", ".join(f'"{x}"' for x in bad) + ".")
            sql = kadmin.build_codata_sql(name, {"table": table, **mp, "where": filters, "slotWhere": sw}, engine.integrations.kind_of(db))
            if db == "viewer":
                sql = engine.integrations.VIEWER_TAG + sql
    except ValueError as e:
        raise Need(str(e))
    db_save({"name": name, "sql": sql, "params": {"source": c.pk}}, ctx)
    if g["kind"] == "s2k":
        st = settings_obj()
        st.settings["s2kSource"] = "db"
        st.save(update_fields=["settings"])
    return f"{g['title']} saved: {c.title}"


def _disconnect(g, ctx):
    """Take a data need off the database: a machine stops reading its table (no machine data until it gets another
    source), S2K's open MOs and changeover queries go back to having no query."""
    if g["kind"] == "machine":
        m = Machine.objects.select_for_update().get(pk=int(g["key"][2:]))
        if m.feed_type != "db":   # it reads its data some other way (URL, push, InfluxDB): leave that alone
            return f"{m.name} isn't wired to a database table; nothing to disconnect."
        m.feed_type, m.feed_src = "none", {}
        if (m.uptime_src or {}).get("type") == "feed":
            m.uptime_src = {}
        if (m.error_src or {}).get("type") == "feed":
            m.error_src = {}
        m.save()
        LineState.objects.filter(machine=m).update(feed={})
        audit(ctx, f"Connector builder: {m.name} disconnected from its table")
        return f"{m.name} disconnected: it has no machine data until it's wired again."
    name = "s2k_mos" if g["kind"] == "s2k" else g["key"][2:]
    SavedQuery.objects.filter(name=name).delete()
    if g["kind"] == "s2k":
        st = settings_obj()
        if st.settings.get("s2kSource") == "db":
            st.settings["s2kSource"] = ""
            st.save(update_fields=["settings"])
    audit(ctx, f"Connector builder: {g['title']} disconnected")
    return f"{g['title']} disconnected."


@cmd("connectorSave", "connections.edit")
def connector_save(p, ctx):
    """Save one data need from the connector builder: a machine's readings, S2K's open MOs or a changeover query,
    reading the source card its columns were wired from."""
    from hmi import connector
    from hmi.models import SourceCard
    gs = {g["key"]: g for g in connector.groups()}
    g = gs.get(str(p.get("group") or ""))
    need(g, "Unknown data need.")
    mp = p.get("map") if isinstance(p.get("map"), dict) else {}
    if not any(str(v or "").strip() for v in mp.values()):   # every wire taken off: disconnect this need
        return {"msg": _disconnect(g, ctx)}
    c = SourceCard.objects.filter(pk=p.get("src") or 0).first() if str(p.get("src") or "").isdigit() else None
    need(c, "Drag a column in first: the box reads the card its columns come from.")
    return {"msg": _apply_group(g, c, p.get("map") if isinstance(p.get("map"), dict) else {}, ctx,
                                slot_where=p.get("where") if isinstance(p.get("where"), dict) else {},
                                run2_name=str(p.get("run2Name") or ""))}


def _clean_filters(raw, cols):
    out = []
    for f in raw if isinstance(raw, list) else []:
        col, val = str((f or {}).get("col") or "").strip(), str((f or {}).get("val") or "").strip()[:120]
        if not col and not val:
            continue
        need(col in cols, f'Pick the column for the filter "{val}".' if not col else f'The table has no column "{col}".')
        need(val, f'Type the value to keep in "{col}", or remove that filter.')
        out.append({"col": col, "val": val})
    return out


@cmd("sourceCardSave", "connections.edit")
def source_card_save(p, ctx):
    """Add or change a source card of the connector builder: its title, the columns it shows and the rows it keeps.
    The data needs wired to it are saved again with its new filters."""
    from hmi import connector
    from hmi.models import SourceCard
    c = SourceCard.objects.select_for_update().filter(pk=p["id"]).first() if str(p.get("id") or "").isdigit() else None
    need(c or not p.get("id"), "That card was removed. Reload the page.")
    db, table = (c.db, c.table) if c else (str(p.get("db") or ""), str(p.get("table") or ""))
    need(db in connector.ready_dbs(), f"{connector.DB_LABEL.get(db, 'That database')} isn't set up yet (Admin › Connections).")
    sch = _schema_of(db)
    need(table in sch, f'There is no table "{table}" in the {connector.DB_LABEL[db]}.')
    cols = sch[table]
    title = re.sub(r"\s+", " ", str(p.get("title") or "")).strip()[:80] if "title" in p else (c.title if c else table)
    need(title, "Give the card a title.")
    pick = [x for x in (p.get("columns") if isinstance(p.get("columns"), list) else (c.columns if c else [])) if x in cols]
    pick = [] if set(pick) == cols else list(dict.fromkeys(pick))
    filters = _clean_filters(p["filters"], cols) if "filters" in p else (c.filters if c else [])
    gs = connector.groups()
    connector.link_cards(gs, create=False)
    users = [g for g in gs if c and g.get("src") == c.pk]
    if pick:
        gone = sorted({f"{g['title']} uses {v}" for g in users for v in g["state"]["map"].values() if v not in pick})
        need(not gone, "Keep the columns that are wired: " + "; ".join(gone) + ".")
    if not c:
        c = SourceCard(db=db, table=table, sort=(SourceCard.objects.aggregate(m=Max("sort"))["m"] or 0) + 1)
    old_filters = connector.norm_filters(c.filters) if c.pk else None
    c.title, c.columns, c.filters, c.updated_by, c.updated_at = title, pick, filters, ctx.by, ctx.now
    c.save()
    again = []
    if old_filters is not None and old_filters != connector.norm_filters(filters):
        for g in users:   # the boxes reading this card follow its new filters
            _apply_group(g, c, g["state"]["map"], ctx)
            again.append(g["title"])
    audit(ctx, f"Connector builder: card \"{title}\" ({table} in the {connector.DB_LABEL[db]}"
               + "".join(f", {f['col']} = {f['val']}" for f in filters) + ")" + (f"; saved again: {', '.join(again)}" if again else ""))
    return {"msg": f"Card \"{title}\" saved" + (f"; {', '.join(again)} now read{'s' if len(again) == 1 else ''} its new filter." if again else "."),
            "id": c.pk}


@cmd("sourceCardDelete", "connections.edit")
def source_card_delete(p, ctx):
    from hmi import connector
    from hmi.models import SourceCard
    c = SourceCard.objects.filter(pk=p.get("id") or 0).first() if str(p.get("id") or "").isdigit() else None
    need(c, "That card was already removed.")
    gs = connector.groups()
    connector.link_cards(gs, create=False)
    users = [g["title"] for g in gs if g.get("src") == c.pk]
    need(not users, f"{', '.join(users)} read{'s' if len(users) == 1 else ''} this card. Wire {'it' if len(users) == 1 else 'them'} to another card first.")
    audit(ctx, f"Connector builder: removed card \"{c.title}\" ({c.table})")
    c.delete()
    return {"msg": f"Card \"{c.title}\" removed."}


@cmd("dbSave", "connections.edit")
def db_save(p, ctx):
    name = p.get("name")
    need(name in QUERY_DB, "Unknown query.")
    if not p.get("sql"):
        SavedQuery.objects.filter(name=name).delete()
        audit(ctx, f"Stopped using the {name} query")
        return
    db = "viewer" if engine.integrations.is_viewer_sql(p["sql"]) else _which_db({"db": QUERY_DB[name]})
    try:
        r = engine.integrations.run_saved(p["sql"], p.get("params") or {}, limit=1, db=db)
    except Exception as e:
        raise Need(f"The query failed: {e}")
    if name == "s2k_mos":
        cols = {c.lower() for c in r["columns"]}
        missing = [c for c in ("mo", "item", "qty") if c not in cols]
        need(not missing, "The S2K query needs columns named " + ", ".join(missing) + " (use AS to rename them).")
    SavedQuery.objects.update_or_create(name=name, defaults={"sql": p["sql"], "params": p.get("params") or {}, "saved_by": ctx.by, "saved_at": ctx.now})
    audit(ctx, f"Saved the {name} query")


@cmd("dbQueries", "connections.edit")
def db_queries(p, ctx):
    return {"data": {q.name: {"sql": q.sql, "savedBy": q.saved_by, "savedAt": ms(q.saved_at)} for q in SavedQuery.objects.all()}}
