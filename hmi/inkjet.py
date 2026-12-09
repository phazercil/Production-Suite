"""The inkjet: what it's printing, its count, ink and makeup levels and faults, read from the database its data goes
into (Admin › Machines › Inkjet, per line), shown on the line's kiosk. The automatic check compares its job name and
print orientation with the running MO's filter in the 3D viewer (Inkjet: Print job name, Orientation): when they
don't match, the kiosk asks the operator to check, and Verified (logged, with who) clears it until something changes.
The set-up is kept in the plant settings (config "inkjet"), nothing on the machine."""
from django.core.cache import cache

FIELDS = [("message", "Printed message"), ("job", "Job name"), ("orient", "Print orientation"), ("count", "Print count"),
          ("ink", "Ink level"), ("makeup", "Makeup level"), ("status", "Status"), ("fault", "Fault")]
ORIENT = {"up": "Right side up", "down": "Upside down"}
READ_EVERY = 30   # seconds a reading is kept before the database is asked again


def setting(cfg, line):
    s = dict((cfg.get("inkjet") or {}).get(line) or {})
    s.setdefault("db", "machines")
    s.setdefault("cols", {})
    s.setdefault("low", 15)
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
    can't be checked (no reading, no filter, nothing set for it). Each: {what, printed, wanted}."""
    want = expected(mo)
    r = read(line, cfg)
    if not want or not r.get("ok"):
        return []
    out = []
    job = str(r["v"].get("job") or "").strip()
    if want["job"] and "job" in setting(cfg, line)["cols"] and job.lower() != want["job"].lower():
        out.append({"what": "Print job", "printed": job or "(none)", "wanted": want["job"]})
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
