"""Connector builder: every piece of data the suite needs from the plant's databases, what each one is linked to now,
and saving a set of links (a "group": one machine's readings, S2K's open MOs, or one changeover data query).

It is a visual front end over the settings the rest of Admin already uses, so nothing is stored twice:
- a machine's readings go into its feed settings (feed_type "db", feed_src, ppm/count/recipe fields, run signal,
  error fields), exactly as Maintenance › Machines sets them;
- S2K's open MOs and the changeover queries are saved as the same SQL the S2K and Changeover data builders make.
Table and column names are always checked against the database's own list before anything is saved.
"""
import re

from plant.models import Machine

from . import integrations, machinedata

DB_LABEL = {"machines": "Machine data database", "assets": "Asset database", "s2k": "S2K database", "viewer": "3D viewer part library"}
MACHINE_SLOTS = [("orderCol", "Newest row (time stamp or ID)", True, "Which row is the latest reading"),
                 ("ppm", "Speed (in the machine's speed unit)", True, "Pleats per minute, mm per second or parts per minute: Maintenance › Machines › Speed unit"),
                 ("count", "Filters made (counter)", False, "Without it, filters are worked out from the speed"),
                 ("recipe", "Recipe loaded", False, ""),
                 ("pleats", "Pleats per filter (the machine's recipe)", False, "When the machine reports its pleat count: Throughput uses it instead of Part data's"),
                 ("run", "Run signal (High = running)", False, "Without it, running = speed above the stop speed"),
                 ("run2", "Second run signal (a machine running with it)", False, "Two machines running together: the line runs only while both do; name it below"),
                 ("errCode", "Current error code (a column that always holds it)", False,
                  "A table with one row per reading and a column that holds the machine's error now. For a table with a row per alarm, use the Alarm inputs"),
                 ("errText", "Current error text (a column that always holds it)", False, "With Current error code"),
                 # a table with one value per row (the Mec-Vil loggers): alarms on every line, and a belt line's inputs
                 ("alarm", "Alarm: active (1 = in alarm, 0 = clear)", False, "How long the line sat in alarm"),
                 ("alarmOn", "Alarm: code, a row each time one comes on", False, "Code 0 is a real alarm"),
                 ("alarmText", "Alarm: code and text, a row each time (\"1005: REPAIR OPEN\")", False, "When the machine sends a description"),
                 ("setSpeed", "Belt: set speed (mm/s, from the recipe)", False, "Belt lines (Admin › Connections › Machine data › Goal worked out from: Belt): the goal's speed"),
                 ("filterMm", "Belt: filter size along the belt (mm)", False, "Belt lines: the goal is set speed ÷ (filter + maximum gap)"),
                 ("gap", "Belt: gap between filters (mm, measured)", False, "Belt lines: warned when 5 or more in a row are out of range"),
                 ("made", "Belt: filters made in each report", False, "Belt lines: counts gaps, and checks the filter size"),
                 ("runSec", "Belt: seconds in cycle in each report", False, "Belt lines: checks the filter size"),
                 ("auto", "Auto mode (1 = auto, 0 = manual)", False, "The kiosk and the wall screen say when the line is in manual"),
                 ("cpm", "Cycles per minute (measured)", False, "Shown on the kiosk; nothing is counted from it")]


def _q(name):
    return "`" + str(name).replace("`", "``") + "`"


def ready_dbs():
    integrations.liveconfig.refresh()
    # the 3D viewer's part library is the suite's own (Quality › 3D viewer): always there
    return [d for d in ("machines", "assets", "s2k") if d in integrations.connections.databases] + ["viewer"]


_ID = r"(?:`(?:[^`]|``)+`|\"(?:[^\"]|\"\")+\"|\[(?:[^\]]|\]\])+\])"   # `mysql`, "postgres" or [sql server]


def _unq(x):
    x = x.strip()
    if x[:1] == "`":
        return x[1:-1].replace("``", "`")
    if x[:1] == '"':
        return x[1:-1].replace('""', '"')
    if x[:1] == "[":
        return x[1:-1].replace("]]", "]")
    return x


_LIT = r"'((?:[^'\\]|''|\\.)*)'"


def _unlit(v):
    return v.replace("''", "'").replace("\\\\", "\\")


def parse_sql(sql):
    """Table and column links back out of SQL the suite's own builders made (any of the three dialects):
    FROM `t` / "s"."t" / [t], `col` AS role, `col` = :part / :machine / :from_part, `col` = 'value', and for a table
    with one value per row and a tag, MAX(CASE WHEN `tag` = 'value' THEN `col` END) AS role (that input's own rows)."""
    sql = sql or ""
    out = {"table": "", "map": {}, "fval": "", "where": [], "slotWhere": {}}
    for tag, val, col, role in re.findall(rf"MAX\(\s*CASE\s+WHEN\s+({_ID})\s*=\s*{_LIT}\s+THEN\s+({_ID})\s+END\s*\)\s+AS\s+(\w+)", sql, re.I):
        if role.lower().endswith("_uom"):   # a dimension's unit, read from the same rows as the dimension
            continue
        out["map"][role.lower()] = _unq(col)
        out["slotWhere"][role.lower()] = [{"col": _unq(tag), "val": _unlit(val)}]
    sql = re.sub(rf"MAX\(\s*CASE\s+WHEN\s+{_ID}\s*=\s*{_LIT}\s+THEN\s+{_ID}\s+END\s*\)", "", sql, flags=re.I)
    sql = re.sub(rf"MAX\(\s*({_ID})\s*\)", r"\1", sql, flags=re.I)
    m = re.search(rf"FROM\s+({_ID})(?:\.({_ID}))?", sql, re.I)
    if m:
        out["table"] = _unq(m.group(1)) + ("." + _unq(m.group(2)) if m.group(2) else "")
    for col, role in re.findall(rf"({_ID})\s+AS\s+(\w+)", sql, re.I):
        out["map"][role.lower()] = _unq(col)
    for col, par in re.findall(rf"({_ID})\s*=\s*:(part|machine|from_part)\b", sql, re.I):
        out["map"]["f_" + {"part": "part", "machine": "machine", "from_part": "from"}[par.lower()]] = _unq(col)
    out["where"] = [{"col": _unq(c), "val": _unlit(v)} for c, v in re.findall(rf"({_ID})\s*=\s*{_LIT}", sql, re.I)]
    if out["where"]:
        out["map"]["fcol"], out["fval"] = out["where"][0]["col"], out["where"][0]["val"]
    return out


def _slots(defs, current):
    return [{"k": k, "label": lbl, "req": req, "help": hlp, "col": current.get(k, "")} for k, lbl, req, hlp in defs]


BELT_SLOTS = {"setSpeed", "filterMm", "gap", "made", "runSec"}
MP = "mp:"   # a machine parameter's live value (Maintenance › Machine parameters): "mp:glue_temperature"


def mp_key(name):
    """The input a machine parameter's live value is wired to."""
    return MP + "_".join(str(name or "").lower().split())[:60]


def param_slots(machine):
    """One input per machine parameter: its actual value, shown beside the target on the machine's kiosk."""
    from .machineparams import params_of
    return [(mp_key(p["name"]), f"Parameter: {p['name']}", False, "The machine's actual value, shown beside its target on the kiosk")
            for p in params_of(machine)]


def tidy(slots, belt=True):
    """What a box shows: the wired and needed inputs, and the rest folded under "more inputs". A line that isn't a belt
    line (Admin › Connections › Machine data › Goal worked out from) has no belt inputs unless one is already wired."""
    out = [dict(x, more=not x["col"] and not x["req"]) for x in slots if belt or x["k"] not in BELT_SLOTS or x["col"]]
    return out, sum(1 for x in out if x["more"])


# The builder's pages: each data need is on one
PAGES = [("machines", "Machines"), ("mos", "MOs & schedule"), ("filters", "Filter dimensions"), ("changeover", "Tooling")]
QUERY_PAGE = {"part_spec": "filters", "part_drawing": "filters", "filter_3d": "filters",
              "part_tooling": "changeover"}


def page_of(g):
    if g["kind"] == "machine":
        return "machines"
    if g["kind"] == "s2k":
        return "mos"
    return QUERY_PAGE.get(g["key"].split(":", 1)[-1], "changeover")


def groups():
    """Everything the suite can take from a database, with what each is linked to now."""
    from .kadmin import S2K_ROLES
    from .models import SavedQuery
    from .snapshot import qdef
    QDEF = qdef()
    saved = {x.name: x for x in SavedQuery.objects.all()}
    out = []
    for m in Machine.objects.filter(Machine.kiosk_q(), active=True).order_by("sort", "id"):
        src, up, err = dict(m.feed_src or {}), dict(m.uptime_src or {}), dict(m.error_src or {})
        cur, other = {}, ""
        if m.feed_type == "db":
            cur = {"orderCol": src.get("orderCol", ""), "ppm": m.feed_ppm_field or "",
                   "count": m.feed_count_field, "recipe": m.feed_recipe_field, "pleats": src.get("pleatsField", ""),
                   "run": up.get("field", "") if up.get("type") == "feed" else "",
                   "run2": (src.get("run2") or {}).get("field", ""),
                   "errCode": err.get("field", "") if err.get("type") == "feed" else "",
                   "errText": err.get("textField", "") if err.get("type") == "feed" else "",
                   **(src.get("fields") or {})}
        elif m.feed_type not in ("none", ""):
            other = dict(Machine._meta.get_field("feed_type").choices).get(m.feed_type, m.feed_type)
        out.append({"key": f"m:{m.pk}", "kind": "machine", "title": m.name, "sub": "Machine readings", "color": m.color,
                    "belt": machinedata.is_belt(m),
                    "dbs": ["machines", "assets"], "db": src.get("db") or "machines", "table": src.get("table", "") if m.feed_type == "db" else "",
                    "slots": _slots(MACHINE_SLOTS + param_slots(m.name), cur), "other": other,
                    "run2Name": (src.get("run2") or {}).get("name", "") if m.feed_type == "db" else "",
                    "slotWhere": clean_slot_where(src.get("slotWhere")) if m.feed_type == "db" else {}, "filterable": sorted(SLOT_FILTERABLE | {k for k, *_ in param_slots(m.name)}),
                    "src": src.get("source") if m.feed_type == "db" else None,
                    "filters": (src.get("where") or ([{"col": src["keyCol"], "val": src.get("keyVal", "")}] if src.get("keyCol") else []))
                    if m.feed_type == "db" else []})
    sv = saved.get("s2k_mos")
    p = parse_sql(sv.sql) if sv else {"table": "", "map": {}, "fval": "", "where": [], "slotWhere": {}}
    s2k_defs = [(k, lbl, req, "") for k, lbl, req in S2K_ROLES]
    out.append({"key": "s2k", "kind": "s2k", "title": "Open MOs", "sub": "From S2K: what the Scheduler plans", "color": "",
                "dbs": ["s2k"], "db": "s2k", "table": p["table"], "slots": _slots(s2k_defs, p["map"]), "filters": p["where"],
                "src": (sv.params or {}).get("source") if sv else None, "custom": bool(sv and not p["table"]), "other": ""})
    for name, D in QDEF.items():
        sv = saved.get(name)
        p = parse_sql(sv.sql) if sv else {"table": "", "map": {}, "fval": "", "where": [], "slotWhere": {}}
        keys = query_filterable(name)
        defs = [("f_part", "Part number (to look the part up)", True, "")]
        if not D.get("perPart"):
            defs.append(("f_machine", "Machine (blank rows = every machine)", False, ""))
        defs += [(r[0], r[1], bool(len(r) > 2 and r[2]), "") for r in D["roles"]]
        out.append({"key": f"q:{name}", "kind": "query", "title": D["title"], "sub": D["help"], "color": "",
                    "dbs": ["assets"] if name == "filter_3d" else ["assets", "viewer"], "db": "viewer" if sv and integrations.is_viewer_sql(sv.sql) else "assets",
                    "table": p["table"], "slots": _slots(defs, p["map"]), "filters": p["where"],
                    "src": (sv.params or {}).get("source") if sv else None, "custom": bool(sv and not p["table"]), "other": "",
                    "filterable": sorted(keys), "slotWhere": clean_slot_where(p["slotWhere"], keys=keys)})
    for g in out:
        g["slots"], g["moreN"] = tidy(g["slots"], g.get("belt", True))
        req = [s for s in g["slots"] if s["req"]]
        done = [s for s in g["slots"] if s["col"]]
        g["missing"] = [s["label"] for s in req if not s["col"]]
        g["status"] = ("custom" if g.get("custom") else "other" if g["other"] else
                       "done" if g["table"] and not g["missing"] else "partial" if done else "missing")
        g["state"] = {"src": g["src"], "db": g["db"], "table": g["table"], "map": {s["k"]: s["col"] for s in g["slots"] if s["col"]},
                      "where": g.get("slotWhere") or {}, "run2Name": g.get("run2Name", "")}
    return out


SLOT_FILTERABLE = {"ppm", "count", "recipe", "pleats", "run", "run2", "errCode", "errText",
                   "alarm", "alarmOn", "alarmText", "setSpeed", "filterMm", "gap", "made", "runSec", "auto", "cpm"}   # (not "Newest row")


def query_filterable(name):
    """The inputs of a database query that can each read their own rows. Part specs and the drawing file: a table that
    keeps one value per row with a code saying which it is (e.g. part_attribute: value, with PAID 30 = length)."""
    from .snapshot import qdef
    QDEF = qdef()
    return {r[0] for r in QDEF[name]["roles"] if r[0] not in ("newest", "uom")} if QDEF[name].get("perPart") else set()


def clean_slot_where(raw, cols=None, keys=None):
    """Each input's own rows: {input: [{"col", "val"}]} for a table that keeps one value per row with a tag
    (e.g. tag = Salvatore_Speed for the speed and tag = Salvatore_Count for the count, both in the value column; or
    PAID = 30 for a part's length and PAID = 31 for its width). Inputs with no filter are left out. cols: the
    table's columns, to drop any it doesn't have. keys: the inputs that can have one (default: a machine's)."""
    keys = SLOT_FILTERABLE if keys is None else keys
    out = {}
    for k, fs in (raw or {}).items() if isinstance(raw, dict) else []:
        if (k not in keys and not str(k).startswith(MP)) or not isinstance(fs, list):
            continue
        keep = [{"col": str(f.get("col")), "val": str(f.get("val") if f.get("val") is not None else "").strip()[:120]}
                for f in fs if isinstance(f, dict) and f.get("col") and (cols is None or f.get("col") in cols)]
        if keep:
            out[k] = keep
    return out


def norm_filters(fs):
    return sorted((str(f.get("col", "")), str(f.get("val", "")).strip()) for f in (fs or []) if f.get("col"))


def link_cards(gs, create=True):
    """Every box that reads a table is linked to a source card with that table and the same filters: the card it
    was saved with, else one that matches, else (links made before cards existed) a new card."""
    from .models import SourceCard
    cards = list(SourceCard.objects.all())
    by_id = {c.pk: c for c in cards}
    for g in gs:
        if not g["table"] or g.get("custom") or g["other"]:
            g["src"] = None
            g["state"]["src"] = None
            continue
        c = by_id.get(g["src"])
        if not (c and c.db == g["db"] and c.table == g["table"] and norm_filters(c.filters) == norm_filters(g["filters"])):
            # one table often holds every machine: a box without its own card takes the card named for it, else one
            # no other box uses yet, and only then a card another box uses (never simply the first that matches)
            fits = [x for x in cards if x.db == g["db"] and x.table == g["table"] and norm_filters(x.filters) == norm_filters(g["filters"])]
            taken = {o.get("src") for o in gs if o is not g and o.get("src")}
            name = str(g.get("title") or "").lower()
            c = (next((x for x in fits if name and name in x.title.lower()), None)
                 or next((x for x in fits if x.pk not in taken), None))
        if not c and create:
            vals = ", ".join(str(f.get("val", "")) for f in g["filters"])
            c = SourceCard.objects.create(title=(f"{g['table']} · {vals}" if vals else g["table"])[:80], db=g["db"], table=g["table"],
                                          filters=[{"col": f["col"], "val": str(f.get("val", ""))} for f in g["filters"]],
                                          sort=len(cards) + 1)
            cards.append(c)
            by_id[c.pk] = c
        g["src"] = c.pk if c else None
        g["state"]["src"] = g["src"]
        g["card"] = c.title if c else ""
    return cards


def card(c, gs=None):
    """A source card for the page: its columns (the ones picked, or all), each with a sample value from the rows
    its filters keep, and every column of the table for editing it."""
    from .kadmin import tables
    t = tables(c.db)
    info = next((x for x in t.get("tables", []) if x["name"] == c.table), None)
    sample, rows, err = {}, None, ""
    if info:
        try:
            prev = integrations.preview(c.table, c.db, c.filters)
            rows = len(prev.get("rows", []))
            for r in prev.get("rows", [])[:5]:
                for k, v in r.items():
                    if sample.get(k) in (None, "") and v not in (None, ""):
                        sample[k] = str(v)[:40]
        except Exception as e:  # noqa: BLE001 - the columns are still useful without samples
            err = str(e)[:160]
    pick = [x for x in (c.columns or [])]
    allc = [{"name": x["name"], "type": x.get("type", ""), "sample": sample.get(x["name"], ""), "on": not pick or x["name"] in pick}
            for x in (info["columns"] if info else [])]
    users = [g["title"] for g in (gs or []) if g.get("src") == c.pk]
    return {"id": c.pk, "title": c.title, "db": c.db, "table": c.table, "filters": c.filters or [], "pick": pick,
            "all": allc, "cols": [x for x in allc if x["on"]], "rows": rows, "err": err or t.get("err", ""),
            "found": bool(info), "users": users}


def arrange(sources, boxes):
    """Lay the source cards out so the wires don't cross: each card level with the first box it feeds (cards no box
    here uses go last), and in each card the wired columns in the order of the inputs they go to, then the rest."""
    first, rank = {}, {}
    for i, g in enumerate(boxes):
        first.setdefault(g.get("src"), i)
        for j, sl in enumerate(g.get("slots") or []):
            if sl.get("col"):
                rank.setdefault((g.get("src"), sl["col"]), (i, j))
    out = sorted(sources, key=lambda c: first.get(c["id"], len(boxes)))   # (sorted keeps the saved order for ties)
    for c in out:
        c["cols"] = sorted(c["cols"], key=lambda x: rank.get((c["id"], x["name"]), (len(boxes), 0)))
    return out


def summary(gs):
    need = [g for g in gs if g["status"] not in ("other", "custom")]
    done = [g for g in gs if g["status"] in ("done", "other", "custom")]
    return {"total": len(gs), "done": len(done), "pct": round(len(done) / len(gs) * 100) if gs else 100,
            "missing": [{"title": g["title"], "sub": g["sub"], "key": g["key"], "need": g["missing"] or ["a table"]}
                        for g in need if g["status"] != "done"]}


def test_data(g, card, mp, rows=5, slot_where=None):
    """What the box would read now with these wires, without saving anything: the newest few rows of its card (its
    filters applied), one column per wired input. Machines: newest first by their "Newest row" column. S2K and
    changeover queries: the SQL their builders make, run for real (changeover queries for the first open MO's part)."""
    from plant import dbkinds

    from . import kadmin
    db, table = card.db, card.table
    slots = {s["k"]: s for s in g["slots"]}
    mp = {k: str(v) for k, v in (mp or {}).items() if k in slots and str(v or "").strip()}
    if not mp:
        raise integrations.ConnError("Wire at least one column first.")
    sch = {t["name"]: {c["name"] for c in t["columns"]} for t in integrations.schema(db)["tables"]}
    if table not in sch:
        raise integrations.ConnError(f'There is no table "{table}" in the {DB_LABEL[db]}.')
    bad = [c for c in mp.values() if c not in sch[table]]
    if bad:
        raise integrations.ConnError(f'The table "{table}" has no column ' + ", ".join(f'"{c}"' for c in bad) + ".")
    kind = integrations.kind_of(db)
    note = ""
    params = {}
    if g["kind"] == "machine":
        qc, qt = integrations.quoters(db)
        keys = [k for k in slots if k in mp]
        sel = ", ".join(f"{qc(mp[k])} AS {qc(k)}" for k in keys)
        w = [f"{dbkinds.quote(kind, f['col'])} = {dbkinds.literal(kind, f.get('val', ''))}" for f in card.filters or [] if f.get("col")]
        rest = f"{sel} FROM {qt(table)}" + (" WHERE " + " AND ".join(w) if w else "")
        if mp.get("orderCol"):
            rest += f" ORDER BY {qc(mp['orderCol'])} DESC"
            note = f"Newest {rows} rows by {mp['orderCol']}, the way the suite reads them each minute."
        else:
            note = "Wire “Newest row” to see the rows in the order the suite reads them."
        sql = dbkinds.top(kind, rest, rows)
    else:
        filters = [{"col": f["col"], "val": str(f.get("val", ""))} for f in card.filters or []]
        try:
            if g["kind"] == "s2k":
                sql = kadmin.s2k_build_sql({"table": table, **mp, "where": filters}, kind)
                note = "The open MOs the Scheduler would get (first rows)."
            else:
                sql = kadmin.build_codata_sql(g["key"][2:], {"table": table, **mp, "where": filters,
                                                             "slotWhere": clean_slot_where(slot_where, keys=set(g.get("filterable") or []))}, kind)
                from plant.models import MO
                mo = MO.objects.filter(status="OPEN").exclude(part="").order_by("due", "id").first()
                m = Machine.objects.filter(Machine.kiosk_q(), active=True).order_by("sort", "id").first()
                params = {"part": mo.part if mo else "", "machine": m.name if m else "", "from_part": ""}
                note = f"For part {params['part'] or '(none)'} on {params['machine'] or '(no machine)'}, as a changeover would ask."
        except ValueError as e:
            raise integrations.ConnError(str(e))
    labels = {k: slots[k]["label"].split(" (")[0] for k in slots}
    now = []
    sw = {k: v for k, v in clean_slot_where(slot_where, keys=set(g.get("filterable") or [])).items() if mp.get(k)}
    if g["kind"] == "machine" and mp.get("orderCol") and mp.get("ppm"):
        # what the suite reads each minute: per input, the newest row of its own rows (the card's filter, and the
        # input's own filter when the table keeps one value per row with a tag)
        from . import machinedata
        m = Machine(name=g["title"], feed_type="db", feed_ppm_field=mp["ppm"], feed_count_field=mp.get("count", ""),
                    feed_recipe_field=mp.get("recipe", ""),
                    feed_src={"db": db, "table": table, "orderCol": mp["orderCol"], "where": card.filters or [], "slotWhere": sw,
                              "run2": {"field": mp["run2"], "name": "Second run signal"} if mp.get("run2") else {},
                              "pleatsField": mp.get("pleats", ""),
                              "fields": {k: mp[k] for k in mp if (k in machinedata.EXTRA or k.startswith(MP)) and mp.get(k)}},
                    uptime_src={"type": "feed", "field": mp["run"]} if mp.get("run") else {},
                    error_src={"type": "feed", "field": mp.get("errCode", ""), "textField": mp.get("errText", "")}
                    if mp.get("errCode") or mp.get("errText") else {})
        for k, v in machinedata.read_slots(m).items():
            now.append({"label": labels.get(k, k), "col": v["col"], "own": sw.get(k) or [], "value": v["value"],
                        "newest": v["newest"], "err": v["err"]})
    if sw and g["kind"] == "machine":   # rows of a tag table mix every input, so the plain newest rows aren't shown
        return {"cols": [], "rows": [], "now": now, "note": f"Each input reads the newest row of its own rows, by {mp.get('orderCol', '?')}.",
                "ms": 0, "card": card.title, "filters": card.filters or [], "sql": "", "tags": True}
    r = integrations.run_saved(sql, params, limit=rows if g["kind"] == "machine" else 10, db=db)
    cols = [{"k": c, "label": labels.get(c.lower(), labels.get(c, c)), "col": mp.get(c.lower(), mp.get(c, ""))} for c in r["columns"]]
    return {"cols": cols, "rows": [[row.get(c["k"]) for c in cols] for row in r["rows"]], "note": note, "ms": r["ms"],
            "card": card.title, "filters": card.filters or [], "sql": sql, "now": now}


def column_values(card, col, limit=200):
    """The different values a column has in a card's rows (its filters applied), for the filter value dropdowns."""
    from plant import dbkinds
    sch = {t["name"]: {c["name"] for c in t["columns"]} for t in integrations.schema(card.db)["tables"]}
    if col not in sch.get(card.table, set()):
        raise integrations.ConnError(f'The table "{card.table}" has no column "{col}".')
    kind = integrations.kind_of(card.db)
    qc, qt = integrations.quoters(card.db)
    w = [f"{dbkinds.quote(kind, f['col'])} = {dbkinds.literal(kind, f.get('val', ''))}" for f in card.filters or []
         if f.get("col") and f.get("col") != col]
    rest = f"DISTINCT {qc(col)} AS v FROM {qt(card.table)}" + (" WHERE " + " AND ".join(w) if w else "") + f" ORDER BY {qc(col)}"
    r = integrations.run_saved(dbkinds.top(kind, rest, limit), {}, limit=limit, db=card.db)
    return [str(x["v"]) for x in r["rows"] if x.get("v") not in (None, "")]
