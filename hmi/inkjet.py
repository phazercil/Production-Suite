"""The inkjet: what it's printing, its count, ink and makeup levels and faults, read from the database its data goes
into (Maintenance › Machines › Inkjet, per line), shown on the line's kiosk. The automatic check compares its job name and
print orientation with the running MO's filter in the 3D viewer (Inkjet: Print job name, Orientation): when they
don't match, the kiosk asks the operator to check, and Verified (logged, with who) clears it until something changes.
The set-up is kept in the plant settings (config "inkjet"), nothing on the machine."""
import re

from django.core.cache import cache

FIELDS = [("message", "Printed message"), ("job", "Job name"), ("orient", "Print orientation"), ("count", "Print count"),
          ("ink", "Ink level"), ("makeup", "Makeup level"), ("status", "Status"), ("fault", "Fault")]
ORIENT = {"up": "Right side up", "down": "Upside down"}
# The Mec-Vil loggers' report table keeps one value per row (source = TONE_inkjet_label): the tag's ending says which
# field it is. label is what's printed for the part number, as text ("3047", "3752HP").
TAGS = {"job": "label", "message": "prints_as", "orient": "upside_down", "count": "count", "ink": "ink", "makeup": "makeup",
        "status": "status", "code": "status_code", "online": "online"}
QUIET_MIN = 3     # minutes with no new row before the inkjet counts as offline (its count is sent every 10 seconds)
IDLE = 200        # status code: on, but not printing ("print inhibited: printer ready"); 0 is ready, neither is a fault
READ_EVERY = 30   # seconds a reading is kept before the database is asked again


def setting(cfg, line):
    s = dict((cfg.get("inkjet") or {}).get(line) or {})
    s.setdefault("db", "machines")
    s.setdefault("cols", {})
    s.setdefault("low", 15)
    if s.get("tags"):   # one value per row: every field is in the value column, in its own rows
        s["cols"] = {k: s.get("value") or "" for k, _ in FIELDS if k in TAGS}
        if not s.get("up") and not s.get("down"):
            s["up"], s["down"] = "0", "1"   # upside_down
        s["full"] = _num(s.get("full")) or 8   # its ink and makeup levels go from 0 to 8
    return s


def configured(cfg, line):
    s = setting(cfg, line)
    return bool(s.get("table") and s.get("order") and any(s["cols"].values()))


def _words(v):
    return {x.strip().lower() for x in str(v or "").split(",") if x.strip()}


def orient_of(raw, s):
    """The inkjet's orientation value as up / down, by the values set up for it (blank: not known)."""
    v = str(raw if raw is not None else "").strip().lower()
    if v and v in _words(s.get("up")):
        return "up"
    if v and v in _words(s.get("down")):
        return "down"
    return ""


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def read(line, cfg, fresh=False):
    """The inkjet's newest reading: {ok, err, v: {field: value}, orient, lowInk, lowMakeup, newest}. Kept 30 s."""
    key = f"inkjet:{line}"
    got = None if fresh else cache.get(key)
    if got is not None:
        return got
    s = setting(cfg, line)
    if not configured(cfg, line):
        return {"ok": False, "off": True}
    if s.get("tags"):
        got = _read_tags(line, s)
        cache.set(key, got, READ_EVERY)
        return got
    from . import machinedata
    cols = {k: c for k, c in s["cols"].items() if c and k in dict(FIELDS)}
    try:
        row, newest = machinedata.latest_row(s["db"], s["table"], list(dict.fromkeys(cols.values())), s["order"],
                                             s.get("key", ""), s.get("keyVal", ""))
        v = {k: row.get(c) for k, c in cols.items()}
        ink, makeup, low = _num(v.get("ink")), _num(v.get("makeup")), _num(s.get("low")) or 0
        got = {"ok": True, "v": v, "orient": orient_of(v.get("orient"), s), "newest": machinedata.text(newest, 40),
               "lowInk": ink is not None and ink <= low, "lowMakeup": makeup is not None and makeup <= low,
               "fault": machinedata.text(v.get("fault"), 120) if v.get("fault") not in (None, "", 0, "0") else ""}
    except Exception as e:  # noqa: BLE001 - the inkjet never stops the kiosk (ConnError: the database said why)
        got = {"ok": False, "err": str(e)[:200]}
    cache.set(key, got, READ_EVERY)
    return got


def _read_tags(line, s):
    """The reading from a table with one value per row: each field's own newest row. A field never sent is left out.
    Offline (its own online value is 0, or no row at all for QUIET_MIN minutes): not ok, so nothing is checked, counted or
    matched against what it last sent; the machine's own state never depends on it."""
    import time

    from . import machinedata
    v, newest = {}, []
    try:
        for k, end in TAGS.items():
            try:
                row, at = machinedata.latest_row(s["db"], s["table"], [s["value"]], s["order"], s["key"], s["tags"] + end)
            except machinedata.ConnError as e:
                if str(e).startswith("No rows"):
                    continue
                raise
            v[k] = machinedata.text(row[s["value"]], 200)   # always text: 3047 is a label, not a quantity
            newest.append(at)
    except Exception as e:  # noqa: BLE001 - the inkjet never stops the kiosk
        return {"ok": False, "err": str(e)[:200]}
    if not v:
        return {"ok": False, "err": f"No rows whose {s['key']} starts with {s['tags']} yet."}
    mark, now = machinedata.text(max(newest), 60), time.time()
    seen = cache.get(f"inkjetseen:{line}") or {}
    if seen.get("mark") != mark:
        seen = {"mark": mark, "at": now}
        cache.set(f"inkjetseen:{line}", seen, 60 * 60 * 24 * 30)
    code = _num(v.pop("code", None))
    online = machinedata.signal(v.pop("online", None))
    out = {"v": v, "newest": mark, "lowInk": False, "lowMakeup": False, "fault": "", "warning": "", "orient": ""}
    if online is False or now - seen["at"] > QUIET_MIN * 60:
        return {**out, "ok": False, "offline": True, "err": "The inkjet is offline." if online is False else
                f"The inkjet has sent nothing for {round((now - seen['at']) / 60)} minutes."}
    pct = lambda x: None if _num(x) is None else _num(x) / s["full"] * 100   # noqa: E731
    low = _num(s.get("low")) or 0
    ink, makeup = pct(v.get("ink")), pct(v.get("makeup"))
    words = v.get("status") or (f"Status {code:g}" if code is not None else "")
    if code == IDLE:
        v["status"] = "On, not printing"
    elif code:   # 1xx a warning, 2xx printing is inhibited; any other isn't known, so it's shown as a fault
        out["warning" if 100 <= code < 200 else "fault"] = words[:120]
    return {**out, "ok": True, "orient": orient_of(v.get("orient"), s), "lowInk": ink is not None and ink <= low,
            "lowMakeup": makeup is not None and makeup <= low}


def from_wiring(m):
    """The inkjet set-up that goes with a line's own machine wiring: the same table, with its tags' first word
    (SALV_ppm → SALV_inkjet_). None when the line isn't wired by tags, its tags don't agree on that word, or no
    inkjet has sent anything under it."""
    from . import machinedata
    s = m.feed_src or {}
    if m.feed_type != "db" or not machinedata.tagged(m) or not s.get("table") or not s.get("orderCol"):
        return None
    tags = [(f.get("col"), str(f.get("val") or "")) for w in s["slotWhere"].values() for f in w if f.get("col")]
    first = {(col, v.split("_")[0]) for col, v in tags if "_" in v}
    if len(first) != 1 or not m.feed_ppm_field:
        return None
    (key, word), better = first.pop(), machinedata.by_id(m)
    got = {"db": s.get("db", "machines"), "table": s["table"], "order": better[0] if better else s["orderCol"], "key": key,
           "value": m.feed_ppm_field, "tags": f"{word}_inkjet_"}
    try:
        machinedata.latest_row(got["db"], got["table"], [got["value"]], got["order"], key, got["tags"] + TAGS["count"])
    except Exception:  # noqa: BLE001 - no rows, or the database can't be reached now: nothing to offer
        return None
    return got


def label_number(part):
    """What the plant prints for a part number: the number and the letters after it, without the letters in front
    (MG3047 → 3047, AQ1247C → 1247C, MG4062HP → 4062HP)."""
    from plant.models import part_key
    return re.sub(r"^[A-Z]+(?=\d)", "", part_key(part or ""))


def prints(text, part):
    """Whether what the inkjet prints is this part number: its label number as a word of its own, with or without its
    own letters in front. The letters at the end have to match exactly: 1247 is never AQ1247C, nor 1247C AQ1247. One or
    two letters standing right after the number (1247 C) could be its ending, so that isn't taken as 1247 either."""
    from plant.models import part_key
    key, number = part_key(part or ""), label_number(part)
    if not text or not number:
        return False
    front = re.escape(key[:len(key) - len(number)])
    return bool(re.search(rf"(?<![A-Z0-9])(?:{front})?{re.escape(number)}(?![A-Z0-9])(?!-[A-Z0-9])(?![\s_-]+[A-Z]{{1,2}}(?![A-Z0-9]))", str(text).upper()))


def expected(mo):
    """What the running MO's filter says the inkjet should be on (3D viewer › Inkjet), or None if it isn't inkjetted."""
    if not mo:
        return None
    from quality.viewer import find
    x = find(mo.part)
    ui = ((x.data or {}).get("config") or {}).get("ui") or {} if x else {}
    if not x or ui.get("c_ink") is False:
        return None
    return {"job": str(ui.get("i_job") or "").strip(), "orient": ui.get("s_orient") or "", "pid": x.pid}


def check(line, cfg, mo):
    """The automatic check: what doesn't match between the inkjet and the MO's filter. [] when it all matches or
    can't be checked (no reading, no filter, nothing set for it). Each: {what, printed, wanted}.
    The job name is right when it is the order's number as printed (prints), or the Print job name set for the filter.
    With no Print job name set, only a job name that is itself a part number (1247) can be wrong."""
    want = expected(mo)
    r = read(line, cfg)
    if not want or not r.get("ok"):
        return []
    out = []
    job = str(r["v"].get("job") or "").strip()
    if "job" in setting(cfg, line)["cols"] and not prints(job, mo.asked):
        if job.lower() != want["job"].lower() if want["job"] else re.fullmatch(r"[A-Z]{0,3}\d{3,5}[A-Z]{0,3}", job.upper()):
            out.append({"what": "Print job", "printed": job or "(none)", "wanted": want["job"] or label_number(mo.asked)})
    if want["orient"] in ORIENT and r.get("orient") and r["orient"] != want["orient"]:
        out.append({"what": "Print orientation", "printed": ORIENT[r["orient"]], "wanted": ORIENT[want["orient"]]})
    return out


def signature(mo, problems):
    return f"{mo.pk if mo else ''}|" + "|".join(f"{p['what']}={p['printed']}" for p in problems)


def needs_check(line, cfg, mo):
    """The mismatches the operator hasn't verified yet (a verify holds until the MO or what's printed changes)."""
    problems = check(line, cfg, mo)
    if problems and cache.get(f"inkjet-ok:{line}") == signature(mo, problems):
        return []
    return problems


def verified(line, mo, problems):
    cache.set(f"inkjet-ok:{line}", signature(mo, problems), 60 * 60 * 24 * 30)


MISS_MINUTES = 2   # minutes in a row the gap stays past the allowance before the line is told


def watch(sh, cfg, t):
    """The misprint indicator, once a minute while a shift runs (hmi/engine.tick): the machine's count against the
    inkjet's print count. Filters in between (on their way to the inkjet) are allowed for (Maintenance › Machines › Inkjet:
    filters between the cutter and the inkjet, blank: off); when more than that were counted but not printed for
    MISS_MINUTES, the line is told some filters may not have been printed (jammed and pulled off, or went through
    without a print). An indicator only: no count moves. The gap is then taken as the new normal, so it's said once."""
    s = setting(cfg, sh.line)
    if s.get("transit") is None or not configured(cfg, sh.line) or "count" not in s["cols"]:
        return None
    r = read(sh.line, cfg)
    if r.get("offline"):   # it can't say what it printed: compare from where it is when it's back
        cache.delete(f"inkjetgap:{sh.pk}")
        return None
    printed = _num((r.get("v") or {}).get("count")) if r.get("ok") else None
    if printed is None:
        return None
    printed = int(printed)
    key = f"inkjetgap:{sh.pk}"
    w = cache.get(key)
    if not w or printed < w["printed"]:   # first look this shift, or the inkjet's count was reset: start again from here
        cache.set(key, {"made": sh.count, "printed": printed, "over": 0, "since": None}, 86400)
        return None
    gap = (sh.count - w["made"]) - (printed - w["printed"])   # counted, not printed, since the last start
    if gap > int(s["transit"]):
        w["over"] += 1
        w["since"] = w["since"] or t.isoformat()
    else:
        w.update(over=0, since=None)
    said = None
    if w["over"] >= MISS_MINUTES:
        n = gap - int(s["transit"])
        from django.utils.dateparse import parse_datetime

        from .engine import fmt_t, notify
        said = (f"{sh.line}: {n} filter{'s' if n != 1 else ''} counted but not printed by the inkjet since {fmt_t(parse_datetime(w['since']))}. "
                "Check for filters without a print, or ones pulled off in a jam.")
        notify(said, "inkjet", lines=[sh.line])
        w = {"made": sh.count, "printed": printed + int(s["transit"]), "over": 0, "since": None}   # the new normal
    cache.set(key, w, 86400)
    return said
