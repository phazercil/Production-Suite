"""What changed between two revisions of a work instruction, for the approver (and anyone looking back).

Steps are matched by their id (kept when steps move), falling back to their place for revisions saved before steps
had ids. Each step comes out as added, removed, changed (its wording marked word by word), moved, or the same; the
parameters by name. Everything here is worked out on the server; the page only shows it.
"""
import difflib
import re

WORD = re.compile(r"\s+|[^\s]+")


def words(a, b):
    """a → b marked word by word: [{"op": "=" | "+" | "-", "t": text}], joined runs."""
    a, b = str(a or ""), str(b or "")
    x, y = WORD.findall(a), WORD.findall(b)
    out = []

    def put(op, t):
        if not t:
            return
        if out and out[-1]["op"] == op:
            out[-1]["t"] += t
        else:
            out.append({"op": op, "t": t})
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if tag == "equal":
            put("=", "".join(x[i1:i2]))
        else:
            put("-", "".join(x[i1:i2]))
            put("+", "".join(y[j1:j2]))
    return out


def _label(s):
    if s.get("card"):
        return f"Special card {s['card']}"
    t = " ".join(str(s.get("text") or "").split())
    return ("❓ " if s.get("ask") else "") + (t if len(t) <= 80 else t[:79] + "…")


def _shape(s):
    """What counts as the step's content, besides its wording: caution, photos, card, the "only if it changes"
    settings and a question's answers."""
    return {"caution": str(s.get("caution") or ""), "media": sorted(s.get("media") or []), "signs": sorted(s.get("signs") or []), "tr": s.get("tr") or {}, "cap": s.get("cap") or {}, "card": s.get("card") or "",
            "watch": s.get("watch") or "", "same": s.get("same") or "", "cases": s.get("cases") or [],
            "ask": bool(s.get("ask")), "yes": s.get("yes") or "", "no": s.get("no") or ""}


def _what(a, b):
    """The parts of a step other than its wording that changed, in words."""
    out = []
    if a["caution"] != b["caution"]:
        out.append("caution")
    if a["media"] != b["media"]:
        out.append("photos / videos")
    if a["signs"] != b["signs"]:
        out.append("safety signs")
    if a["tr"] != b["tr"]:
        out.append("translation")
    if a["cap"] != b["cap"]:
        out.append("value to record")
    if (a["watch"], a["same"], a["cases"]) != (b["watch"], b["same"], b["cases"]):
        out.append("“only if it changes”")
    if (a["yes"], a["no"]) != (b["yes"], b["no"]):
        out.append("where Yes / No go")
    if a["card"] != b["card"]:
        out.append("special card")
    return out


def steps(old, new):
    """[{"kind": added|removed|changed|moved|same, "n": new number, "was": old number, "label", "text": word marks,
    "caution": word marks, "also": [other parts changed]}], in the new revision's order with removed ones where they were."""
    old, new = list(old or []), list(new or [])
    ids_old = {str(s.get("id")): i for i, s in enumerate(old) if s.get("id")}
    by_id = all(s.get("id") for s in new) and ids_old
    taken, rows = set(), []
    for j, s in enumerate(new):
        i = ids_old.get(str(s.get("id"))) if by_id else (j if j < len(old) else None)
        if i is None or i in taken:
            rows.append({"kind": "added", "n": j + 1, "was": None, "label": _label(s), "text": [{"op": "+", "t": _label(s)}]})
            continue
        taken.add(i)
        a, b = old[i], s
        text_changed = str(a.get("text") or "") != str(b.get("text") or "")
        also = _what(_shape(a), _shape(b))
        if text_changed and (b.get("tr") or {}).get("text") and "translation" not in also:
            also.append("translation not updated")   # the English changed, its translation didn't (instructions/translate.py)
        kind = "changed" if text_changed or also else "same"
        rows.append({"kind": kind, "n": j + 1, "was": i + 1, "label": _label(b),
                     "text": words(a.get("text"), b.get("text")) if text_changed else [{"op": "=", "t": _label(b)}],
                     "caution": words(a.get("caution"), b.get("caution")) if "caution" in also else None, "also": [x for x in also if x != "caution"]})
    if by_id:   # moved: not in the longest run of steps that kept their order
        kept = _in_order([r["was"] for r in rows])
        for r in rows:
            if r["kind"] == "same" and r["was"] not in kept:
                r["kind"] = "moved"
    for i, s in enumerate(old):
        if i not in taken:
            at = next((k for k, r in enumerate(rows) if r.get("was") and r["was"] > i + 1), len(rows))
            rows.insert(at, {"kind": "removed", "n": None, "was": i + 1, "label": _label(s), "text": [{"op": "-", "t": _label(s)}]})
    return rows


def _in_order(seq):
    """The old positions that kept their order: the longest increasing run in seq (None skipped)."""
    import bisect
    xs = [v for v in seq if v is not None]
    tails, prev, idx = [], [None] * len(xs), []
    for k, v in enumerate(xs):
        p = bisect.bisect_left([xs[t] for t in tails], v)
        if p == len(tails):
            tails.append(k)
        else:
            tails[p] = k
        prev[k] = tails[p - 1] if p else None
        idx.append(p)
    out, k = set(), tails[-1] if tails else None
    while k is not None:
        out.add(xs[k])
        k = prev[k]
    return out


def params(old, new):
    """[{"kind": added|removed|changed, "name", "was": "target · min–max unit", "now": …}] for each parameter that changed."""
    def key(p):
        return " ".join(str(p.get("name") or "").lower().split())

    def show(p):
        rng = f"{p.get('min') or ''}–{p.get('max') or ''}" if (p.get("min") or p.get("max")) else ""
        return " · ".join(x for x in (str(p.get("target") or ""), rng, str(p.get("unit") or "")) if x) or "(blank)"
    a = {key(p): p for p in old or [] if key(p)}
    b = {key(p): p for p in new or [] if key(p)}
    out = []
    for k, p in b.items():
        if k not in a:
            out.append({"kind": "added", "name": p.get("name"), "was": "", "now": show(p)})
        elif show(a[k]) != show(p):
            out.append({"kind": "changed", "name": p.get("name"), "was": show(a[k]), "now": show(p)})
    for k, p in a.items():
        if k not in b:
            out.append({"kind": "removed", "name": p.get("name"), "was": show(p), "now": ""})
    return out


def compare(old_rev, new_rev):
    """What changed from old_rev to new_rev: {"from", "to", "steps", "params", "n": how many changes, "counts"}."""
    st = steps(old_rev.steps, new_rev.steps)
    pa = params(old_rev.params, new_rev.params)
    counts = {k: sum(1 for r in st if r["kind"] == k) for k in ("added", "removed", "changed", "moved")}
    return {"from": old_rev.rev, "to": new_rev.rev, "steps": st, "params": pa, "counts": counts,
            "n": sum(counts.values()) + len(pa), "showSame": False}
