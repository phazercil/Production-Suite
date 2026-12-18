"""Data capture in work instruction steps: a step can ask for a value on the kiosk, and what's typed is kept as a
Capture with the line, shift, MO, part, person and time.

A step keeps what it asks for as "cap": {"kind", "label", "unit", "min", "max", "expect"}:
- number: a measurement; min / max are its limits (either may be blank: no limit that side). Outside them is kept and
  marked out of limits; nothing is rounded.
- yesno: a yes / no answer; "expect" (yes or no, or blank) is the answer that's in order.
- text: a serial or lot number, typed or scanned.
- signoff: the person signs that the step is done; the value is their name.
A changeover step that asks for a value can't be ticked until it's recorded in that changeover."""
from hmi.engine import Need, need

KINDS = {"number": "Measurement", "yesno": "Yes / no", "text": "Serial or lot number", "signoff": "Sign-off"}


def _num(v, what):
    v = str(v if v is not None else "").strip().replace(",", ".")
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        raise Need(f"{what} must be a number.")


def clean(raw):
    """What a step asks for, from the editor: None when it asks for nothing."""
    if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
        return None
    cap = {"kind": raw["kind"], "label": str(raw.get("label") or "").strip()[:160] or KINDS[raw["kind"]]}
    if raw["kind"] == "number":
        lo, hi = _num(raw.get("min"), "The lower limit"), _num(raw.get("max"), "The upper limit")
        need(lo is None or hi is None or lo <= hi, f"{cap['label']}: the lower limit is above the upper limit.")
        cap.update(unit=str(raw.get("unit") or "").strip()[:20], min="" if lo is None else str(raw.get("min")).strip(),
                   max="" if hi is None else str(raw.get("max")).strip())
    if raw["kind"] == "yesno" and raw.get("expect") in ("yes", "no"):
        cap["expect"] = raw["expect"]
    return cap


def judge(cap, value, who):
    """(value, number, lo, hi, ok) for what was typed at a step, or Need with what's wrong."""
    kind = cap["kind"]
    value = str(value if value is not None else "").strip()[:200]
    if kind == "signoff":
        need(who and who != "system", "Sign in to sign off this step.")
        return who, None, None, None, None
    need(value, f"Type the {cap['label'].lower()} first." if kind != "yesno" else "Pick Yes or No.")
    if kind == "number":
        n = _num(value, cap["label"])
        lo, hi = _num(cap.get("min"), "The lower limit"), _num(cap.get("max"), "The upper limit")
        ok = None if lo is None and hi is None else (lo is None or n >= lo) and (hi is None or n <= hi)
        return value, n, lo, hi, ok
    if kind == "yesno":
        need(value in ("yes", "no"), "Pick Yes or No.")
        return value, None, None, None, (value == cap["expect"]) if cap.get("expect") else None
    return value, None, None, None, None


def limits(cap):
    """The limits as words: "12–14 Nm", "≥ 12 Nm", "" with none."""
    u = f" {cap['unit']}" if cap.get("unit") else ""
    lo, hi = cap.get("min") or "", cap.get("max") or ""
    return f"{lo}–{hi}{u}" if lo and hi else f"≥ {lo}{u}" if lo else f"≤ {hi}{u}" if hi else ""


def last(xid, step, machine, since=None):
    """The latest value recorded at this step on this machine (since a time, e.g. the changeover's start), or None."""
    from .models import Capture
    q = Capture.objects.filter(instruction_id=xid, step=step, machine=machine)
    if since:
        q = q.filter(t__gte=since)
    return q.first()
