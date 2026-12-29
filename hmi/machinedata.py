"""Machine readings from a database table, and the values every machine source can give.

Each pleater gives three values every minute, whatever its source (URL, push, InfluxDB or a database table):
  - pleats per minute (required),
  - filters cut: the machine's counter (optional; without it filters come from speed / pleats per filter),
  - the recipe loaded in the machine (optional; shown on the screens and kept with each minute).

A second, optional place gives the run signal for uptime: High = running, Low = stopped (or the other way round
for an active-low signal). It can be another field of the same reading, or a column of a table in a database.
Without it, the line counts as stopped when the speed is at or below the stop speed (Admin > Rules).

Database tables are read through the read-only connections (machine data database or asset database): the
connection is opened read-only, the query is a single SELECT the suite builds itself, and table and column
names are only ever ones the database itself listed, so nothing typed on the Admin page reaches the SQL.
"""
import time

from . import integrations
from .integrations import ConnError

TABLE_DBS = ("machines", "assets")  # databases a machine's table can be in
HIGH = {"1", "true", "high", "on", "run", "running", "yes", "y", "t", "start", "started", "auto"}
LOW = {"0", "false", "low", "off", "stop", "stopped", "no", "n", "f", "idle", "fault", "down"}
_cols_cache = {}


class FeedError(ConnError):
    """No usable reading. .state keeps the newest-row tracking so a stale table is still timed correctly."""

    def __init__(self, msg, state=None):
        super().__init__(msg)
        self.state = state


def signal(v):
    """High (True), Low (False), or None when the value can't be read as either."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (bytes, bytearray)):
        if len(v) == 1 and v[0] in (0, 1):  # MySQL BIT(1)
            return bool(v[0])
        v = v.decode("utf-8", "replace")
    if isinstance(v, (int, float)):
        return v > 0 if v == v else None
    s = str(v).strip().lower()
    if s in HIGH:
        return True
    if s in LOW:
        return False
    try:
        return float(s) > 0
    except ValueError:
        return None


def is_running(v, run_when="high"):
    s = signal(v)
    if s is None:
        return None
    return s if run_when != "low" else not s


def text(v, n=80):
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray)):
        v = v.decode("utf-8", "replace")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()[:n]


def run2_of(machine):
    """The second run signal, for two machines that run together as one line (feed_src.run2: field, name, runWhen)."""
    r = (machine.feed_src or {}).get("run2") or {}
    return r if r.get("field") else None


def add_extras(machine, out, get, slot=None):
    """Recipe, errors and the run signal when they are fields of the same reading. get(field) reads the source's
    record; slot(name, field) instead when each input has its own row (a table with a tag per value)."""
    def val(name, field):
        return slot(name, field) if slot else get(field)
    if machine.feed_recipe_field:
        r = val("recipe", machine.feed_recipe_field)
        if r is not None:
            out["recipe"] = text(r)
    pf = (machine.feed_src or {}).get("pleatsField")
    if pf:   # the machine's own pleats per filter: kept with the minute's reading, for throughput
        try:
            n = float(val("pleats", pf))
            out["pleats"] = n if 0 < n < 10000 else None
        except (TypeError, ValueError):
            pass
    e = machine.error_src or {}
    if e.get("type") == "feed" and e.get("field"):
        out["error"] = val("errCode", e["field"])
        if e.get("textField"):
            out["errorText"] = val("errText", e["textField"])
    u = machine.uptime_src or {}
    if u.get("type") == "feed" and u.get("field"):
        out["run"] = is_running(val("run", u["field"]), u.get("runWhen"))
        if out["run"] is None:
            out["runErr"] = f'The run signal "{u["field"]}" is missing or isn\'t High/Low'
    r2 = run2_of(machine)
    if r2:
        out["run2"] = is_running(val("run2", r2["field"]), r2.get("runWhen"))
        out["run2Name"] = r2.get("name") or "Second machine"
    if get is not None:   # Sensors › "Extra field of the machine's own reading" (taken off again before the minute is counted)
        try:
            from sensors.engine import feed_fields
            fs = feed_fields(machine)
        except Exception:  # noqa: BLE001 - sensors never stop a machine's reading
            fs = []
        if fs:
            out["sensors"] = {f: get(f) for f in fs}
    return out


# ------------------------------------------------------------------ tables
def tables(db):
    """[{name, columns: [{name, type}]}] for the picker on the Admin page."""
    if db not in TABLE_DBS:
        raise ConnError("Pick the machine data database or the asset database.")
    return integrations.schema(db)["tables"]


def columns(db, table):
    """The table's column names, straight from the database (cached for a minute)."""
    key = (db, table)
    hit = _cols_cache.get(key)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    if db not in TABLE_DBS:
        raise ConnError("Pick the machine data database or the asset database.")
    if integrations.kind_of(db) == "mysql":
        conn = integrations._db(db)
        with conn.cursor() as c:
            c.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
                      [conn.settings_dict["NAME"], table])
            cols = [r[0] for r in c.fetchall()]
    else:   # SQL Server / PostgreSQL: from the schema listing (names there are schema-qualified outside dbo/public)
        cols = next(([c["name"] for c in t["columns"]] for t in integrations.schema(db)["tables"] if t["name"] == table), [])
    if not cols:
        raise ConnError(f'There is no table "{table}" in {integrations.DB_NAMES[db].replace("The ", "the ")}.')
    _cols_cache[key] = (time.monotonic(), cols)
    return cols


def _q(name, db="machines"):
    """A column name quoted for that database's dialect."""
    from plant import dbkinds
    return dbkinds.quote(integrations.kind_of(db), name)


def latest_row(db, table, want, order_col, key_col="", key_val="", where=None):
    """The newest row (by order_col) of the table, limited to one machine when key_col is set, and to the rows of a
    source card's filters (where: [{"col", "val"}]). want: column names to read. Returns ({column: value}, order value)."""
    where = [f for f in (where or []) if f.get("col")]
    if where:
        key_col = key_val = ""
    if not table:
        raise ConnError("Pick the table the machine's readings are in.")
    cols = columns(db, table)
    for c in [*want, order_col, *([key_col] if key_col else []), *(f["col"] for f in where)]:
        if c not in cols:
            raise ConnError(f'The table "{table}" has no column "{c}".' if c else "Pick the column that tells which row is newest.")
    from plant import dbkinds
    qc, qt = integrations.quoters(db)
    pick = list(dict.fromkeys([*want, order_col]))
    rest = f"{', '.join(qc(c) for c in pick)} FROM {qt(table)}"
    params = []
    if key_col:
        where = [{"col": key_col, "val": key_val}]
    if where:
        rest += " WHERE " + " AND ".join(f"{qc(f['col'])} = %s" for f in where)
        params += [str(f.get("val", "")) for f in where]
    sql = dbkinds.top(integrations.kind_of(db), rest + f" ORDER BY {qc(order_col)} DESC", 1)
    conn = integrations._db(db)
    with conn.cursor() as c:
        c.execute(sql, params)
        r = c.fetchone()
    if not r:
        raise ConnError(f'No rows in "{table}"' + (" where " + " and ".join(f"{f['col']} is {f.get('val', '')}" for f in where) if where else ""))
    row = dict(zip(pick, r))
    return row, row[order_col]


TAG_WINDOW = 200_000   # how many of the table's newest rows are looked through for tags (over an hour of the plant's)


def latest_tags(db, table, tag_col, value_col, tags, order_col):
    """The newest value of several tags in a table with one value per row: {tag: (value, order value)}, without the tags
    that sent nothing lately. With an id column only the table's newest TAG_WINDOW rows are read, by id: looking for a
    tag that is never sent otherwise reads the whole table when it has no index on the tags (minutes on the plant's
    119 million rows). Without an id column, each tag is looked up by order_col (latest_row)."""
    cols = columns(db, table)
    for c in (tag_col, value_col, order_col):
        if c not in cols:
            raise ConnError(f'The table "{table}" has no column "{c}".')
    ident = next((c for c in cols if c.lower() == "id"), None)
    out = {}
    if ident:
        qc, qt = integrations.quoters(db)
        with integrations._db(db).cursor() as c:
            c.execute(f"SELECT MAX({qc(ident)}) FROM {qt(table)}")
            top = c.fetchone()[0]
            if top is None:
                return {}
            if isinstance(top, int):
                marks = ", ".join(["%s"] * len(tags))
                c.execute(f"SELECT {qc(tag_col)}, MAX({qc(ident)}) FROM {qt(table)} WHERE {qc(ident)} > %s AND {qc(tag_col)} IN ({marks}) "
                          f"GROUP BY {qc(tag_col)}", [top - TAG_WINDOW, *tags])
                ids = [r[1] for r in c.fetchall()]
                if ids:
                    c.execute(f"SELECT {qc(tag_col)}, {qc(value_col)}, {qc(order_col)} FROM {qt(table)} WHERE {qc(ident)} IN ({', '.join(['%s'] * len(ids))})", ids)
                    asked = {str(t).lower(): t for t in tags}   # (the database may ignore capitals)
                    out = {asked.get(str(t).lower(), t): (v, o) for t, v, o in c.fetchall()}
                return out
    for t in tags:
        try:
            row, at = latest_row(db, table, [value_col], order_col, tag_col, t)
        except ConnError as e:
            if str(e).startswith("No rows"):
                continue
            raise
        out[t] = (row[value_col], at)
    return out


def check_fresh(prev, order_val, t_ms, max_age):
    """A table that stops getting new rows means the machine (or its logger) stopped sending: after max_age
    minutes with the same newest row, the reading counts as missing, like any other dropped feed.
    Comparing the newest row with the one seen before avoids clock and time-zone differences between servers.
    Returns the state to keep for next minute."""
    mark = text(order_val, 60)
    since = prev["since"] if prev.get("row") == mark and isinstance(prev.get("since"), (int, float)) else t_ms
    if max_age and t_ms - since > max_age * 60000:
        raise FeedError(f"No new row for {round((t_ms - since) / 60000)} min (newest: {mark})", {"row": mark, "since": since})
    return {"row": mark, "since": since}


def _src(machine):
    s = dict(machine.feed_src or {})
    s.setdefault("db", "machines")
    try:
        s["maxAge"] = max(0, float(s.get("maxAge", 3) or 0))
    except (TypeError, ValueError):
        s["maxAge"] = 3
    return s


# Inputs read only from a table with one value per row (the Mec-Vil loggers' report table), kept in feed_src["fields"]:
# the alarm state and events (every line), and a belt line's set speed, filter size, gap and 10-second reports
# (hmi/alarms.py, hmi/belt.py). Event and series inputs are read row by row since the last minute, not newest only.
EXTRA = ("alarm", "alarmOn", "alarmText", "setSpeed", "filterMm", "gap", "made", "runSec", "auto", "cpm")
ROW_BY_ROW = {"alarmOn", "alarmText", "gap", "made", "runSec"}
SLOTS = ("ppm", "count", "recipe", "pleats", "run", "run2", "errCode", "errText", *EXTRA)
LABELS = {"ppm": "speed", "count": "filters cut", "recipe": "recipe", "pleats": "pleats per filter", "run": "run signal", "run2": "second run signal",
          "alarm": "alarm active", "alarmOn": "alarm code (each alarm)", "alarmText": "alarm text (each alarm)", "setSpeed": "set speed",
          "filterMm": "filter size", "gap": "gap between filters", "made": "filters per report", "runSec": "seconds in cycle per report",
          "auto": "auto mode", "cpm": "cycles per minute", "errCode": "error code", "errText": "error text"}


def counter_source(machine):
    """Where the machine's counter is read from. When it changes, the next value is a new baseline, not filters made:
    a lifetime total of 14 million read after another column's 300 isn't 14 million filters."""
    s = machine.feed_src or {}
    return (machine.feed_type, machine.feed_count_field, machine.count_kind, s.get("db"), s.get("table"), s.get("keyCol"),
            s.get("keyVal"), str(s.get("where") or ""), str((s.get("slotWhere") or {}).get("count") or ""))


def slot_fields(machine):
    """Each input the machine reads from its table: {input: column}."""
    out = {"ppm": machine.feed_ppm_field or "ppm"}
    if machine.feed_count_field:
        out["count"] = machine.feed_count_field
    if machine.feed_recipe_field:
        out["recipe"] = machine.feed_recipe_field
    if (machine.feed_src or {}).get("pleatsField"):
        out["pleats"] = machine.feed_src["pleatsField"]
    u, e = machine.uptime_src or {}, machine.error_src or {}
    if u.get("type") == "feed" and u.get("field"):
        out["run"] = u["field"]
    r2 = run2_of(machine)
    if r2:
        out["run2"] = r2["field"]
    if e.get("type") == "feed":
        if e.get("field"):
            out["errCode"] = e["field"]
        if e.get("textField"):
            out["errText"] = e["textField"]
    for k, col in ((machine.feed_src or {}).get("fields") or {}).items():
        if (k in EXTRA or k.startswith("mp:")) and col:   # (mp: a machine parameter's live value)
            out[k] = col
    return out


def is_belt(machine):
    """A belt line (Admin › Connections › Machine data › Goal worked out from: Belt): whole filters ride a belt and are cut apart at the gap, so its
    goal is set speed ÷ (filter size + gap), with no pleats and no part data (hmi/belt.py)."""
    return bool(((machine.feed_src or {}).get("belt") or {}).get("on"))


def utc_times(machine):
    """The table's newest-row column holds UTC times with no zone (Maintenance › Machines › Times are UTC)."""
    return bool((machine.feed_src or {}).get("utc"))


def tagged(machine):
    """The table keeps one value per row with a tag (source = BARB_ppm), as the Mec-Vil loggers' report table does. Such a
    logger reports its speed and counter every few seconds, so a minute with no new row is a minute with no data."""
    return bool(((machine.feed_src or {}).get("slotWhere") or {}).get("ppm"))


def by_id(machine):
    """What to read instead when the newest row is found by a time: (the table's id column, the time column), or None when
    it is read by an id already or the table has none. Rows that arrive in the same second can only be told apart by id."""
    s = _src(machine)
    if machine.feed_type != "db" or not tagged(machine) or not s.get("table") or str(s.get("orderCol") or "").lower() in ("", "id"):
        return None
    try:
        got = next((c for c in columns(s["db"], s["table"]) if c.lower() == "id"), None)
    except Exception:  # noqa: BLE001 - the database can't be reached now: nothing to suggest
        return None
    return (got, s["orderCol"]) if got else None


def as_time(machine, v):
    """A newest-row value as a time (None when the column is an ID, not a time)."""
    from datetime import datetime, timezone as dt_tz

    from django.utils import timezone
    if not isinstance(v, datetime):
        return None
    if timezone.is_aware(v):
        return v
    return v.replace(tzinfo=dt_tz.utc) if utc_times(machine) else timezone.make_aware(v)


def _slot_where(machine, slot, s=None):
    s = s or _src(machine)
    base = [f for f in (s.get("where") or []) if f.get("col")] or (
        [{"col": s["keyCol"], "val": s.get("keyVal", "")}] if s.get("keyCol") else [])
    return base + [f for f in ((s.get("slotWhere") or {}).get(slot) or []) if f.get("col")]


def rows_since(machine, slot, mark=None, limit=500, cond=None):
    """The input's rows after `mark` (a newest-row value), oldest first: ([(mark, time or None, value)], new mark).
    With no mark: none, and the mark of its newest row (history before the suite started reading isn't imported);
    "" when it has no rows yet, so its first ones are all read.
    cond: an extra (column operator) test on the value column, e.g. ("<>", "1"). Read-only, like every machine read."""
    s = _src(machine)
    col = slot_fields(machine).get(slot)
    order, clock = s.get("orderCol"), s.get("timeCol") or s.get("orderCol")
    if not col or not order or not s.get("table"):
        return [], mark
    from plant import dbkinds
    qc, qt = integrations.quoters(s["db"])
    kind = integrations.kind_of(s["db"])
    where, params = [], []
    for f in _slot_where(machine, slot, s):
        where.append(f"{qc(f['col'])} = %s")
        params.append(str(f.get("val", "")))
    with integrations._db(s["db"]).cursor() as c:
        if mark is None:
            c.execute(f"SELECT MAX({qc(order)}) FROM {qt(s['table'])}" + (" WHERE " + " AND ".join(where) if where else ""), params)
            top = c.fetchone()[0]
            return [], ("" if top is None else top)   # no rows yet: its first rows will be read from the start
        if mark != "":
            where.append(f"{qc(order)} > %s")
            params.append(mark)
        c.execute(dbkinds.top(kind, f"{qc(order)}, {qc(clock)}, {qc(col)} FROM {qt(s['table'])}" + (" WHERE " + " AND ".join(where) if where else "")
                              + f" ORDER BY {qc(order)}", int(limit)), params)
        rows = [(r[0], as_time(machine, r[1]), r[2]) for r in c.fetchall()]
    return rows, (rows[-1][0] if rows else mark)


def changed_at(machine, slot, value):
    """When the input took its current value: the first row with it after the newest row with any other value
    (an on-change value is also repeated every few minutes, so its newest row is not when it changed)."""
    s = _src(machine)
    col, order = slot_fields(machine).get(slot), s.get("orderCol")
    if not col or not order:
        return None
    from plant import dbkinds
    qc, qt = integrations.quoters(s["db"])
    kind = integrations.kind_of(s["db"])
    where, params = [], []
    for f in _slot_where(machine, slot, s):
        where.append(f"{qc(f['col'])} = %s")
        params.append(str(f.get("val", "")))
    with integrations._db(s["db"]).cursor() as c:
        c.execute(dbkinds.top(kind, f"{qc(order)} FROM {qt(s['table'])} WHERE " + " AND ".join(where + [f"{qc(col)} <> %s"])
                              + f" ORDER BY {qc(order)} DESC", 1), params + [str(value)])
        other = c.fetchone()
        c.execute(dbkinds.top(kind, f"{qc(s.get('timeCol') or order)} FROM {qt(s['table'])} WHERE " + " AND ".join(
            where + [f"{qc(col)} = %s"] + ([f"{qc(order)} > %s"] if other else [])) + f" ORDER BY {qc(order)}", 1),
            params + [str(value)] + ([other[0]] if other else []))
        first = c.fetchone()
    return as_time(machine, first[0]) if first else None


def mixed_inputs(machine):
    """Inputs that would read another input's rows: in a table that keeps one value per row (source = BARB_ppm,
    BARB_filter_count…), every input on the same column needs its own filter. Returns the inputs that don't have one
    (or share one with another input): their values would be whatever row came in last."""
    if machine.feed_type != "db":
        return []
    own = (machine.feed_src or {}).get("slotWhere") or {}
    by_col = {}
    for name, col in slot_fields(machine).items():
        by_col.setdefault(col, []).append((name, str(own.get(name) or "")))
    out = []
    for ins in by_col.values():
        if len(ins) < 2:
            continue
        seen = set()
        for name, w in ins:
            if w in seen or (not w and len(ins) > 1):
                out.append(name)
            seen.add(w)
    return out


def read_slots(machine, s=None):
    """The newest value of each input. Inputs with their own filter (slotWhere: a table that keeps one value per row
    with a tag, e.g. tag = Salvatore_Speed and tag = Salvatore_Count in the same value column) each read their own
    newest row; the others share one row. Returns {input: {"col", "value", "newest", "where", "err"}}."""
    s = s or _src(machine)
    fields = slot_fields(machine)
    base = [f for f in (s.get("where") or []) if f.get("col")] or (
        [{"col": s["keyCol"], "val": s.get("keyVal", "")}] if s.get("keyCol") else [])
    own = s.get("slotWhere") or {}
    groups = {}
    for name, col in fields.items():
        w = [f for f in (own.get(name) or []) if f.get("col")]
        groups.setdefault(tuple((f["col"], str(f.get("val", ""))) for f in w), []).append(name)
    out = {}
    for n in ROW_BY_ROW:   # read row by row (hmi/alarms.py, hmi/belt.py)
        for key in list(groups):
            if n in groups[key]:
                groups[key].remove(n)
                if not groups[key]:
                    del groups[key]
    for key, names in groups.items():
        where = base + [{"col": c, "val": v} for c, v in key]
        try:
            clock = s.get("timeCol")   # (without one the newest-row column is the time too)
            row, order_val = latest_row(s["db"], s.get("table", ""), [*(fields[n] for n in names), *([clock] if clock else [])], s["orderCol"], where=where)
            for n in names:
                out[n] = {"col": fields[n], "value": row[fields[n]], "newest": order_val, "at": row[clock] if clock else order_val, "where": where, "err": ""}
        except ConnError as e:
            for n in names:
                out[n] = {"col": fields[n], "value": None, "newest": None, "where": where, "err": str(e)}
        except Exception as e:  # the database's own error (timeout, lost connection, permissions)
            for n in names:
                out[n] = {"col": fields[n], "value": None, "newest": None, "where": where,
                          "err": f"{integrations.DB_NAMES.get(s['db'], 'The database')}: {str(e)[:160]}"}
    return out


def stream(machine, n=40):
    """Admin › Connections › Machine data › Data stream: the newest rows of the machine's table that are this
    machine's (its card's filter, and the rows its inputs read), every column, newest first, each marked with the
    input that reads it. Read-only, like every machine read. Returns {"cols", "rows": [{"vals", "as"}], "err"}."""
    s = _src(machine)
    table, order = s.get("table", ""), s.get("orderCol", "")
    if machine.feed_type != "db" or not table or not order:
        return {"cols": [], "rows": [], "err": "Pick the table and the newest-row column first."}
    try:
        cols = columns(s["db"], table)[:14]
        if order not in cols:
            cols = [order] + cols[:13]
        base = [f for f in (s.get("where") or []) if f.get("col")] or (
            [{"col": s["keyCol"], "val": s.get("keyVal", "")}] if s.get("keyCol") else [])
        fields = slot_fields(machine)
        own = {k: [f for f in (v or []) if f.get("col")] for k, v in (s.get("slotWhere") or {}).items() if k in fields}
        own = {k: v for k, v in own.items() if v}
        qc, qt = integrations.quoters(s["db"])
        where, params = [], []
        for f in base:
            where.append(f"{qc(f['col'])} = %s")
            params.append(str(f.get("val", "")))
        from plant import dbkinds
        raw, kind = {}, integrations.kind_of(s["db"])
        with integrations._db(s["db"]).cursor() as c:   # each input's own newest rows, one bounded read each: the table can hold 100 million
            for w in {str(w): w for w in own.values()}.values() or [[]]:
                cond = where + [f"{qc(f['col'])} = %s" for f in w]
                c.execute(dbkinds.top(kind, f"{', '.join(qc(x) for x in cols)} FROM {qt(table)}"
                                      + (" WHERE " + " AND ".join(cond) if cond else "") + f" ORDER BY {qc(order)} DESC", int(n)),
                          params + [str(f.get("val", "")) for f in w])
                for r in c.fetchall():
                    raw[tuple(text(x, 200) for x in r)] = dict(zip(cols, r))
        raw = sorted(raw.values(), key=lambda r: r[order], reverse=True)[:int(n)]
    except Exception as e:  # noqa: BLE001 - shown on the page, never raised
        return {"cols": [], "rows": [], "err": str(e)[:200]}
    rows = []
    for r in raw:
        reads = [LABELS.get(k, k) for k, w in own.items() if all(text(r.get(f["col"])) == str(f.get("val", "")) for f in w)]
        rows.append({"vals": [text(r.get(c), 60) for c in cols], "as": ", ".join(reads) if own else "every input"})
    return {"cols": cols, "rows": rows, "err": ""}


def fetch_feed(machine, prev, t_ms):
    """One reading from the machine's table: ({"ppm", "count", "recipe", "run"?}, freshness state)."""
    s = _src(machine)
    if not s.get("orderCol"):
        raise ConnError("Pick the column that tells which row is newest (a time stamp or an ID).")
    mixed = mixed_inputs(machine)
    if mixed:   # still being set up, or wired wrong: nothing is counted until each value reads its own rows
        raise ConnError(f"Not counted: {', '.join(LABELS.get(x, x) for x in mixed)} read the same column as another value with no "
                        "filter of its own, so they'd get each other's rows. Give each one its own filter (Connector builder).")
    vals = read_slots(machine, s)
    sp = vals["ppm"]
    if sp["err"]:
        raise ConnError(sp["err"])
    # whether data still comes: the newer of the speed's and the counter's newest rows (a belt's speed can be sent only
    # when it changes, so a steady belt would look silent)
    alive = sp
    if "count" in vals and not vals["count"]["err"]:
        alive = vals["count"] if is_belt(machine) or vals["count"]["newest"] > sp["newest"] else sp
    state = check_fresh(prev or {}, alive["newest"], t_ms, s["maxAge"])
    if tagged(machine) and s["maxAge"]:
        if state["since"] < t_ms:   # the same row as an earlier minute: its value isn't this minute's
            raise FeedError(f"No new row in the last minute (newest: {state['row']})", state)
        at = as_time(machine, alive["at"])
        if not prev and at and t_ms - at.timestamp() * 1000 > max(3, s["maxAge"]) * 60000:   # first look, and it's an old row
            raise FeedError(f"The newest row is from {at.astimezone().strftime('%b %d %H:%M')}: no data is coming in", state)
    field = sp["col"]
    try:
        out = {"ppm": float(sp["value"])}
    except (TypeError, ValueError):
        raise FeedError(f'"{field}" is not a number ({text(sp["value"], 30)})', state)
    if "count" in vals:
        out["count"] = vals["count"]["value"]
    add_extras(machine, out, None, slot=lambda name, f: (vals.get(name) or {}).get("value"))
    extra = {k: v["value"] for k, v in vals.items() if (k in EXTRA or k.startswith("mp:")) and not v["err"]}
    if extra:   # the alarm state, and a belt line's set speed and filter size (hmi/alarms.py, hmi/belt.py)
        out["extra"] = extra
    return out, state


def newest(machine, slot):
    """The input's newest value (None when it has none)."""
    s = _src(machine)
    col = slot_fields(machine).get(slot)
    if not col or not s.get("orderCol"):
        return None
    try:
        row, _ = latest_row(s["db"], s.get("table", ""), [col], s["orderCol"], where=_slot_where(machine, slot, s))
    except ConnError:
        return None
    return row[col]


def fetch_run(machine, prev, t_ms):
    """The run signal from its own table: (True = running / False = stopped, freshness state)."""
    u = dict(machine.uptime_src or {})
    u.setdefault("db", "machines")
    try:
        max_age = max(0, float(u.get("maxAge", 0) or 0))  # a run signal that is only logged when it changes stays valid
    except (TypeError, ValueError):
        max_age = 0
    if not u.get("field"):
        raise ConnError("Pick the column with the run signal.")
    if not u.get("orderCol"):
        raise ConnError("Pick the column that tells which run-signal row is newest.")
    try:
        row, order_val = latest_row(u["db"], u.get("table", ""), [u["field"]], u["orderCol"], u.get("keyCol", ""), u.get("keyVal", ""))
    except ConnError:
        raise
    except Exception as e:
        raise ConnError(f"{integrations.DB_NAMES.get(u['db'], 'The database')}: {str(e)[:160]}")
    state = check_fresh(prev or {}, order_val, t_ms, max_age)
    run = is_running(row[u["field"]], u.get("runWhen"))
    if run is None:
        raise FeedError(f'The run signal "{u["field"]}" is {text(row[u["field"]], 30) or "blank"}, not High or Low', state)
    return run, state


def preview(machine_like, which="feed"):
    """Admin > Machine data > Test: the newest row and what the suite reads from it. machine_like is a Machine
    (possibly unsaved settings). Never changes anything."""
    t_ms = int(time.time() * 1000)
    if which == "uptime":
        run, st = fetch_run(machine_like, {}, t_ms)
        return {"run": run, "newest": st["row"]}
    out, st = fetch_feed(machine_like, {}, t_ms)
    return {**out, "newest": st["row"]}
