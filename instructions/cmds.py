"""Work-instruction commands (registered with the engine: checked, logged and rolled back like every other), and
which instructions a machine and part get (for the kiosk)."""
import fnmatch

from django.db.models import Max

from hmi.engine import Need, audit, cmd, need, notify
from plant import perms
from plant.models import Machine

from .models import Ack, Done, Instruction, Media, Revision

MAX_STEPS = 80
MAX_CASES = 12   # cases per "only if it changes" step
MAX_ASKS = 8     # yes / no questions in one instruction (each answer's steps are worked out ahead)
MAX_PARAMS = 40


def _instruction(p, lock=False):
    qs = Instruction.objects.select_for_update() if lock else Instruction.objects
    x = qs.filter(pk=p.get("id") or p.get("instruction") or 0).first()
    need(x, "That work instruction is no longer on file.")
    return x


def _meta(x, p):
    title = " ".join(str(p.get("title") or "").split())[:160]
    need(title, "Give it a title, e.g. P7 pleaters changeover for MG filters.")
    x.title = title
    x.kind = p.get("kind") if p.get("kind") in dict(Instruction.KINDS) else "changeover"
    pats = [s.strip().upper() for s in str(p.get("parts") or "").replace("\n", ",").split(",") if s.strip()]
    need(all(len(s) <= 40 for s in pats), "Part numbers: 40 characters each at most.")
    x.parts = ", ".join(dict.fromkeys(pats))[:400]
    if "condition" in p:   # Show when: a condition on the filter's data (checked here, worked out per part)
        from .formula import FormulaError, check
        from .formula import correct_formula
        cond = correct_formula(" ".join(str(p.get("condition") or "").split()), _fixes(p))[:400]
        if cond:
            try:
                check(cond)
            except FormulaError as e:
                need(False, f"Show when: {e}")
        x.condition = cond
    if "exclude" in p:   # Not for filters where: the same kind of condition, the other way
        from .formula import FormulaError, check
        from .formula import correct_formula
        exc = correct_formula(" ".join(str(p.get("exclude") or "").split()), _fixes(p))[:400]
        if exc:
            try:
                check(exc)
            except FormulaError as e:
                need(False, f"Not for filters where: {e}")
        x.exclude = exc
    if "except_parts" in p:
        ex = [s.strip().upper() for s in str(p.get("except_parts") or "").replace("\n", ",").split(",") if s.strip()]
        need(all(len(s) <= 40 for s in ex), "Except parts: 40 characters each at most.")
        x.except_parts = ", ".join(dict.fromkeys(ex))[:400]
    if "see_also" in p:
        docs = [d.strip().upper() for d in str(p.get("see_also") or "").replace(";", ",").replace("\n", ",").split(",") if d.strip()]
        docs = list(dict.fromkeys(d for d in docs if d != x.doc_no))
        unknown = [d for d in docs if not Instruction.objects.filter(doc_no=d).exists()]
        need(not unknown, f"Also read: there's no {', '.join(unknown)} (use the WI numbers on the list, e.g. WI-004).")
        x.see_also = ", ".join(docs)[:200]
    picked = p.get("machines") if isinstance(p.get("machines"), list) else [i for i in str(p.get("machines") or "").split(",") if i]
    need(x.kind != "note" or x.condition or x.parts or picked, "A special note card needs a Show when condition, the parts it's for or "
         "the machines it's for, or it would show on every changeover.")
    _extra(x, p)


def _words_list(v, n=40):
    return list(dict.fromkeys(w.strip() for w in str(v or "").replace(";", ",").replace("\n", ",").split(",") if w.strip()))[:n]


def _extra(x, p):
    """Only on machines with an asset, the machine error codes that bring it up, its tools and consumables, who does a
    maintenance instruction, and how often it's due (Instruction.extra)."""
    from maintenance.models import InventoryItem
    e = dict(x.extra or {})
    if "assets" in p:
        e["assets"] = [a[:120] for a in _words_list(p.get("assets"))]
    if "errors" in p:
        e["errors"] = [c[:80] for c in _words_list(p.get("errors"), 60)]
    if "every" in p:
        v = str(p.get("every") or "").strip()
        try:
            n = int(float(v)) if v else None
        except ValueError:
            raise Need("Every: type the minutes as a whole number (e.g. 30), or leave it blank.")
        need(n is None or 5 <= n <= 7 * 24 * 60, "Every: from 5 minutes to a week (10,080 minutes).")
        e["every"] = n
    if "doer" in p:
        e["doer"] = "request" if p.get("doer") == "request" and x.kind == "maintenance" else "operator"
    if "skills" in p:   # the skills it needs (instructions/skills.py)
        from .models import Skill
        ids = p.get("skills") if isinstance(p.get("skills"), list) else [i for i in str(p.get("skills") or "").split(",") if i]
        e["skills"] = list(Skill.objects.filter(pk__in=[int(i) for i in ids if str(i).isdigit()]).values_list("pk", flat=True))
    for key, kind in (("tools", "tool"), ("consumables", "consumable")):
        if key in p:
            ids = p.get(key) if isinstance(p.get(key), list) else [i for i in str(p.get(key) or "").split(",") if i]
            ok = set(InventoryItem.objects.filter(pk__in=[int(i) for i in ids if str(i).isdigit()], kind=kind).values_list("pk", flat=True))
            e[key] = [int(i) for i in ids if str(i).isdigit() and int(i) in ok]
    x.extra = {k: v for k, v in e.items() if v not in (None, [], "")}


def _machines(x, p):
    ids = p.get("machines")
    ids = ids if isinstance(ids, list) else [i for i in str(ids or "").split(",") if i]
    ms = list(Machine.objects.filter(pk__in=[int(i) for i in ids if str(i).isdigit()]))
    x.machines.set(ms)
    return ms


@cmd("wiCreate", "wi.edit")
def wi_create(p, ctx):
    n = (Instruction.objects.count() or 0) + 1
    while Instruction.objects.filter(doc_no=f"WI-{n:03d}").exists():
        n += 1
    x = Instruction(doc_no=f"WI-{n:03d}", created=ctx.now, created_by=ctx.by)
    _meta(x, p)
    x.save()
    _machines(x, p)
    Revision.objects.create(instruction=x, rev=1, author=ctx.by, created=ctx.now, updated=ctx.now, change_note="First issue")
    audit(ctx, f"Work instructions: {x} created (draft rev 1)")
    return {"msg": f"{x.doc_no} created as a draft. Add its steps, then have it approved.", "data": {"id": x.pk}}


@cmd("wiMeta", "wi.edit")
def wi_meta(p, ctx):
    """Title, kind, machines and parts it's for, and whether it's in use. Kept in the audit log."""
    x = _instruction(p, lock=True)
    before = (f"{x.title} · {x.kind} · {x.parts or 'every part'} · {', '.join(m.name for m in x.machines.all()) or 'every machine'}"
              f"{' · when ' + x.condition if x.condition else ''}{' · not when ' + x.exclude if x.exclude else ''}"
              f"{' · except ' + x.except_parts if x.except_parts else ''}{' · also read ' + x.see_also if x.see_also else ''}")
    _meta(x, p)
    if "active" in p:
        x.active = str(p.get("active")) in ("1", "true", "on")
    x.save()
    ms = _machines(x, p)
    after = (f"{x.title} · {x.kind} · {x.parts or 'every part'} · {', '.join(m.name for m in ms) or 'every machine'}"
             f"{' · when ' + x.condition if x.condition else ''}{' · not when ' + x.exclude if x.exclude else ''}"
             f"{' · except ' + x.except_parts if x.except_parts else ''}{' · also read ' + x.see_also if x.see_also else ''}")
    audit(ctx, f"Work instructions: {x.doc_no} details changed: {before} → {after}" + ("" if x.active else " (withdrawn)"))
    return {"msg": "Saved."}


@cmd("wiDraft", "wi.edit")
def wi_draft(p, ctx):
    """Start a new revision from the approved one (its steps, photos and parameters), to change; or from an earlier
    revision (from_rev), to go back to how it was."""
    x = _instruction(p, lock=True)
    need(not x.draft(), f"{x.doc_no} already has a draft (rev {x.draft().rev if x.draft() else ''}): change that one.")
    cur = x.current()
    if str(p.get("from_rev") or "").isdigit():
        cur = x.revisions.filter(rev=int(p["from_rev"])).exclude(status="draft").first()
        need(cur, "That revision isn't there.")
    rev = (x.revisions.aggregate(n=Max("rev"))["n"] or 0) + 1
    Revision.objects.create(instruction=x, rev=rev, author=ctx.by, created=ctx.now, updated=ctx.now,
                            steps=list(cur.steps) if cur else [], params=list(cur.params) if cur else [])
    audit(ctx, f"Work instructions: {x.doc_no} draft rev {rev} started" + (f" from rev {cur.rev}" if cur else ""))
    return {"msg": f"Draft rev {rev} started from rev {cur.rev if cur else '—'}."}


def _clean_steps(raw, x, param_names=None, fixes=None):
    """Each step: its text, caution and photos; or a special card (a note card's WI number) placed between steps.
    A step can be "only if it changes": compared (watch) with the filter run before, with other wording (same) for
    when it's the same. Every {…} must be a parameter, one of the filter's values or a formula; a mistyped name is
    corrected to the one meant when it's close to just one (fixes: a list that gets (as typed, corrected))."""
    from .formula import FormulaError, _norm, check_text, variables
    import re
    import secrets

    from .formula import watch_names
    ok_media = set(Media.objects.filter(instruction=x).values_list("pk", flat=True))
    out = []
    known = None
    used = set()

    def step_id(s):   # kept when steps move, so "go to step" follows the step
        v = str(s.get("id") or "").strip().lower()
        while not re.fullmatch(r"[a-z0-9]{1,12}", v) or v in used:
            v = "s" + secrets.token_hex(3)
        used.add(v)
        return v
    for s in raw if isinstance(raw, list) else []:
        s = s or {}
        sid = step_id(s)
        card = str(s.get("card") or "").strip().upper()[:20]
        if card:
            need(x.kind != "note", "A special note card can't hold other cards.")
            need(Instruction.objects.filter(doc_no=card, kind="note").exists(), f"Step {len(out) + 1}: there's no special note card {card}.")
            out.append({"id": sid, "card": card, "text": "", "caution": "", "media": []})
            continue
        if s.get("ask"):   # a yes/no question answered on the kiosk; each answer says where to carry on
            need(x.kind != "note", "A special note card can't ask questions.")
            q = str(s.get("text") or "").strip()[:1000]
            if param_names is not None:
                from .formula import correct_text
                q = correct_text(q, param_names, fixes if fixes is not None else [])
            if not q:
                need(not (s.get("yes") or s.get("no")), f"Step {len(out) + 1}: the yes / no question needs its question.")
                continue
            if param_names is not None:
                try:
                    check_text(q, param_names)
                except FormulaError as e:
                    need(False, f"Step {len(out) + 1}: {e}")
            row = {"id": sid, "ask": True, "text": q, "caution": "", "media": []}
            for a in ("yes", "no"):
                go = _go(s.get(a), x, len(out) + 1, ask=True)
                if go:
                    row[a] = go
            out.append(row)
            need(sum(1 for r in out if r.get("ask")) <= MAX_ASKS, f"{MAX_ASKS} yes / no questions at most in one instruction.")
            continue
        if param_names is not None:   # typos in names: corrected before anything is checked
            from .formula import closest_name, correct_text

            def fix_list(v):
                out_names = []
                for n in watch_names(v):
                    c = closest_name(n, param_names)
                    if c and (n, c) not in fixes_:
                        fixes_.append((n, c))
                    out_names.append(c or n)
                return ", ".join(out_names)
            fixes_ = fixes if fixes is not None else []
            tr0 = s.get("tr") if isinstance(s.get("tr"), dict) else {}
            s = {**s, **{k: correct_text(s.get(k), param_names, fixes_) for k in ("text", "caution", "same")},
                 "tr": {k: correct_text(tr0.get(k), param_names, fixes_) for k in ("text", "caution")},
                 "watch": fix_list(s.get("watch")),
                 "cases": [{**c, "same": fix_list(c.get("same")), "changed": fix_list(c.get("changed")),
                            "text": correct_text(c.get("text"), param_names, fixes_)} for c in (s.get("cases") or []) if isinstance(c, dict)]}
        text = str(s.get("text") or "").strip()[:4000]
        caution = str(s.get("caution") or "").strip()[:500]
        media = [int(m) for m in (s.get("media") or []) if str(m).isdigit() and int(m) in ok_media]
        watch = ", ".join(watch_names(s.get("watch")))[:300]
        same = str(s.get("same") or "").strip()[:2000]
        cases = []
        for c in (s.get("cases") or [])[:MAX_CASES]:   # "these stay the same and these change: say this, then go to" (instructions/formula.py)
            cs, cc = ", ".join(watch_names(c.get("same")))[:300], ", ".join(watch_names(c.get("changed")))[:300]
            ct = str(c.get("text") or "").strip()[:2000]
            go = _go(c.get("go"), x, len(out) + 1)
            if cs or cc:
                cases.append({"same": cs, "changed": cc, "text": ct, **({"go": go} if go else {})})
            else:
                need(not (ct or go), f"Step {len(out) + 1}: a case needs what stays the same or what changes.")
        tr_in = s.get("tr") if isinstance(s.get("tr"), dict) else {}
        tr = {"text": str(tr_in.get("text") or "").strip()[:4000], "caution": str(tr_in.get("caution") or "").strip()[:500]}
        if text or media:
            if param_names is not None:
                try:
                    check_text(text, param_names)
                    check_text(caution, param_names)
                    check_text(tr["text"], param_names)
                    check_text(tr["caution"], param_names)
                    check_text(same, param_names)
                    for c in cases:
                        check_text(c["text"], param_names)
                except FormulaError as e:
                    need(False, f"Step {len(out) + 1}: {e}")
            need(watch or not cases, f"Step {len(out) + 1}: Only if it changes: say what it compares first.")
            if watch:
                if known is None:
                    known = {_norm(n) for n in param_names or []} | {_norm(v["name"]) for v in variables()}
                for n in watch_names(watch) + [n for c in cases for n in watch_names(c["same"]) + watch_names(c["changed"])]:
                    need(_norm(n) in known, f"Step {len(out) + 1}: Only if it changes: there's no parameter or filter value called {n}.")
            row = {"id": sid, "text": text, "caution": caution, "media": media}
            from .signs import clean as clean_signs
            if clean_signs(s.get("signs")):
                row["signs"] = clean_signs(s.get("signs"))   # safety signs shown above the step (instructions/signs.py)
            from .capture import clean as clean_cap
            try:
                cap = clean_cap(s.get("cap"))
            except Need as e:
                raise Need(f"Step {len(out) + 1}: {e}")
            if cap:
                row["cap"] = cap   # a value to record on the kiosk (instructions/capture.py)
            from .translate import second
            lang = second()
            if tr["text"] or tr["caution"]:
                need(lang, f"Step {len(out) + 1}: there's a translation but no second language is set (Admin › Rules › Screens).")
                row["tr"] = {"lang": lang["code"], **tr}   # typed by the writer (instructions/translate.py)
            elif isinstance(s.get("tr"), dict) and s["tr"].get("lang") and s["tr"].get("lang") != (lang or {}).get("code"):
                row["tr"] = dict(s["tr"])   # a translation in a language since switched off: kept as it was, not shown
            if watch:
                row.update(watch=watch, same=same)
                if cases:
                    row["cases"] = cases
            out.append(row)
    need(len(out) <= MAX_STEPS, f"{MAX_STEPS} steps at most.")
    at = {r["id"]: i for i, r in enumerate(out)}
    for i, r in enumerate(out):
        for k, c in enumerate(r.get("cases") or [], 1):
            if str(c.get("go") or "").startswith("step:"):
                need(at.get(c["go"][5:], -1) > i, f"Step {i + 1}, case {k}: Then go to step: pick a step after this one (the one it went to was moved above it or removed).")
        for a in ("yes", "no"):
            if str(r.get(a) or "").startswith("step:"):
                need(at.get(r[a][5:], -1) > i, f"Step {i + 1}: If {a.capitalize()}: pick a step after the question (the one it went to was moved above it or removed).")
    return out


def _go(v, x, n, ask=False):
    """Where a case or a question's answer carries on: "" (the next step), "step:<id>" (a later step, checked once
    every step is in), "wi:<WI number>" (another work instruction) or, for a question, "end" (skip the rest)."""
    go = str(v or "").strip()
    if ask and go == "end":
        return "end"
    go = ("step:" + go[5:].strip().lower()[:12]) if go.startswith("step:") else ("wi:" + go[3:].strip().upper()[:20]) if go.startswith("wi:") else ""
    if go.startswith("wi:"):
        need(go[3:] != x.doc_no and Instruction.objects.filter(doc_no=go[3:], active=True).exclude(kind="note").exists(),
             f"Step {n}: it goes to work instruction {go[3:]}, which isn't there (or is this one, or a special note card).")
    return go


def _fixes(p):
    """The list a save adds its name corrections to (shared by the details and the draft in one Save)."""
    if not isinstance(p.get("_fixes"), list):
        p["_fixes"] = []
    return p["_fixes"]


def _clean_params(raw, fixes=None):
    """Each parameter: a name, what it is in words (desc), and target / min / max as numbers or formulas using the
    filter's data ([Pleat height (mm)] + 1; instructions/formula.py)."""
    from .formula import FormulaError, check, correct_formula, is_formula
    out = []
    for r in raw if isinstance(raw, list) else []:
        name = str((r or {}).get("name") or "").strip()[:80]
        if not name:
            continue
        row = {"name": name, "unit": str(r.get("unit") or "").strip()[:20], "desc": " ".join(str(r.get("desc") or "").split())[:200]}
        for k in ("target", "min", "max"):
            v = str(r.get(k) or "").strip()[:200]
            if v and is_formula(v):
                v = correct_formula(v, fixes)[:200]
                try:
                    check(v)
                except FormulaError as e:
                    need(False, f"{name}, {k}: {e}")
            row[k] = v
        num = {k: float(row[k]) for k in ("target", "min", "max") if row.get(k) and not is_formula(row[k])}
        if "min" in num and "max" in num:
            need(num["min"] <= num["max"], f"{name}: the minimum is above the maximum.")
        if "target" in num and "min" in num:
            need(num["target"] >= num["min"], f"{name}: the target is below the minimum.")
        if "target" in num and "max" in num:
            need(num["target"] <= num["max"], f"{name}: the target is above the maximum.")
        out.append(row)
    need(len(out) <= MAX_PARAMS, f"{MAX_PARAMS} parameters at most.")
    return out


@cmd("wiSave", "wi.edit")
def wi_save(p, ctx):
    """Save the draft's steps, parameters and change note. Only a draft can change."""
    x = _instruction(p, lock=True)
    r = x.draft()
    need(r, f"{x.doc_no} has no draft. Start one (New revision) to change it.")
    fixes = _fixes(p)
    r.params = _clean_params(p.get("params"), fixes)
    r.steps = _clean_steps(p.get("steps"), x, [q["name"] for q in r.params], fixes)
    r.change_note = str(p.get("change_note") or "").strip()[:4000]
    r.updated = ctx.now
    if ctx.by not in r.author.split(", "):
        r.author = f"{r.author}, {ctx.by}"[:120]
    r.save()
    fixed = "; ".join(f"{a} → {b}" for a, b in fixes[:8]) + (f" and {len(fixes) - 8} more" if len(fixes) > 8 else "")
    return {"msg": f"Draft rev {r.rev} saved." + (f" Corrected: {fixed}." if fixes else ""), "fixes": fixes}


@cmd("wiSaveAll", "wi.edit")
def wi_save_all(p, ctx):
    """The editor's one Save: its details (title, kind, machines, parts, conditions) and the draft together, both or
    neither (one command: an error in either changes nothing)."""
    p["_fixes"] = []   # name corrections in the details and the draft, said once
    wi_meta(p, ctx)
    r = wi_save(p, ctx)
    return {"msg": r.get("msg") or "Saved."}


@cmd("wiDiscard", "wi.edit")
def wi_discard(p, ctx):
    x = _instruction(p, lock=True)
    r = x.draft()
    need(r, "There's no draft to discard.")
    need(x.revisions.count() > 1, "This is its only revision: withdraw the instruction instead (Details › In use).")
    audit(ctx, f"Work instructions: {x.doc_no} draft rev {r.rev} discarded")
    r.delete()
    return {"msg": "Draft discarded."}


@cmd("wiApprove", "wi.approve")
def wi_approve(p, ctx):
    """Approve the draft: it's the one the kiosks show from now on, and the one before it becomes obsolete."""
    x = _instruction(p, lock=True)
    r = x.draft()
    need(r, "There's no draft to approve.")
    need(r.steps, "Add the steps first.")
    need(r.change_note.strip(), "Say what changed and why (the change note) before approving.")
    authors = [a.strip() for a in r.author.split(",")]
    need(ctx.by not in authors or (ctx.user and ctx.user.role == "admin"),
         "Someone other than its author approves a revision (an Admin can approve their own).")
    old = list(x.revisions.filter(status="approved"))
    for o in old:
        o.status, o.obsolete_at = "obsolete", ctx.now
        o.save(update_fields=["status", "obsolete_at"])
    r.status, r.approved_by, r.approved_at = "approved", ctx.by, ctx.now
    r.save(update_fields=["status", "approved_by", "approved_at"])
    lines = [m.name for m in x.machines.all()] or None
    notify(f"Work instruction {x.doc_no} {x.title} rev {r.rev} is in effect: read it on the Instructions page.", "quality",
           **({"lines": lines} if lines else {}), go="instructions")
    audit(ctx, f"Work instructions: {x.doc_no} rev {r.rev} approved" + (f" (rev {', '.join(str(o.rev) for o in old)} obsolete)" if old else ""))
    return {"msg": f"{x.doc_no} rev {r.rev} approved: the kiosks show it now."}


@cmd("wiAck")
def wi_ack(p, ctx):
    """Read and understood, by the person signed in."""
    need(ctx.user, "Sign in first.")
    r = Revision.objects.filter(pk=p.get("rev") or 0, status="approved").select_related("instruction").first()
    need(r, "That revision isn't the approved one any more: open it again.")
    Ack.objects.get_or_create(revision=r, who=ctx.user.name, defaults={"person": ctx.user, "machine": (ctx.line or "")[:60], "t": ctx.now})
    return {"msg": f"{r.label}: read and understood."}


def has_asset(x, machine_name):
    """Only on a machine with one of its assets (Maintenance › Assets, by name): True when it names none."""
    names = {a.strip().lower() for a in (x.extra or {}).get("assets") or [] if a.strip()}
    if not names:
        return True
    if not machine_name:
        return False
    from maintenance.models import Asset
    return any(n.strip().lower() in names for n in Asset.objects.filter(machine=machine_name).values_list("name", flat=True))


def matches(x, machine_id, part, machine_name=None):
    """Is this instruction for this machine and part (and, when it names assets, does the machine have one)?"""
    ms = {m.pk for m in x.machines.all()}
    if ms and machine_id not in ms:
        return False
    if (x.extra or {}).get("assets") and machine_name is not None and not has_asset(x, machine_name):
        return False
    p = (part or "").upper()
    if p and any(fnmatch.fnmatchcase(p, pat) for pat in x.except_patterns()):
        return False
    pats = x.part_patterns()
    if not pats:
        return True
    return bool(p) and any(fnmatch.fnmatchcase(p, pat) for pat in pats)


class _Vals:
    """The filter's data for conditions, read once per part and only when an instruction has a condition."""
    def __init__(self, part):
        self.part, self._v = part, None

    def get(self):
        if self._v is None:
            from .formula import values_for
            self._v = values_for(self.part) if self.part else {}
        return self._v


def applies(x, part, vals):
    """Its Show when and Not for filters where conditions for this filter: (True / False / None when it can't be
    checked, what's missing). An exclusion that can't be checked doesn't hide it: it shows, marked unchecked."""
    if not (x.condition or x.exclude):
        return True, []
    from .formula import condition
    ok, missing, err = condition(x.condition, vals.get()) if x.condition else (True, [], "")
    if ok is False:
        return False, []
    missing = list(missing or ([err] if err else []))
    if x.exclude:
        ex, exmiss, exerr = condition(x.exclude, vals.get())
        if ex is True:
            return False, []
        if ex is None:
            missing += [m for m in (exmiss or [exerr]) if m and m not in missing]
            return None, missing
    return ok, missing


def for_station(machine, part, who=None):
    """The approved instructions for a machine and part, each with whether this person has read its revision. One
    whose Show when condition can't be checked for the filter (its data isn't on file) is listed, marked unchecked."""
    out = []
    vals = _Vals(part)
    for x in Instruction.objects.filter(active=True).prefetch_related("machines"):
        if not matches(x, machine.pk if machine else None, part, machine.name if machine else ""):
            continue
        ok, missing = applies(x, part, vals)
        if ok is False:
            continue
        r = x.current()
        if not r:
            continue
        read = bool(who) and Ack.objects.filter(revision=r, who=who).exists()
        out.append({"x": x, "r": r, "read": read, "unchecked": missing if ok is None else []})
    order = {k: i for i, (k, _) in enumerate(Instruction.KINDS)}
    return sorted(out, key=lambda d: (d["read"], order.get(d["x"].kind, 9), d["x"].doc_no))


def due(x, line, sh, now):
    """An instruction on a timer (every N minutes): {"every", "last", "at", "due"}; the first is due N minutes into the
    shift. None when it isn't on a timer or no shift is running."""
    every = (x.extra or {}).get("every")
    if not every or not sh:
        return None
    from datetime import timedelta
    last = Done.objects.filter(instruction=x, machine=line, t__gte=sh.start).values_list("t", flat=True).first()
    at = (last or sh.start) + timedelta(minutes=int(every))
    return {"every": int(every), "last": last, "at": at, "due": now >= at}


def for_errors(machine, part, codes):
    """Approved instructions that list one of these machine error codes (shown to the operator when one shows)."""
    codes = {str(c).strip().upper() for c in codes if str(c).strip()}
    if not codes or not machine:
        return []
    out = []
    for x in Instruction.objects.filter(active=True).exclude(extra={}).prefetch_related("machines"):
        hit = sorted(codes & {str(c).strip().upper() for c in (x.extra or {}).get("errors") or []})
        if hit and matches(x, machine.pk, part, machine.name) and x.current():
            out.append({"x": x, "codes": hit})
    return out


def timed_for(machine, part, sh, now):
    """Approved instructions on a timer for this machine and part that are due now: [{"x", "due"}]."""
    if not sh or not machine:
        return []
    out = []
    for x in Instruction.objects.filter(active=True).exclude(extra={}).prefetch_related("machines"):
        if not (x.extra or {}).get("every") or not matches(x, machine.pk, part, machine.name) or not x.current():
            continue
        d = due(x, machine.name, sh, now)
        if d and d["due"]:
            out.append({"x": x, "due": d})
    return out


@cmd("wiDone")
def wi_done(p, ctx):
    """An instruction on a timer was done on this line: the next one is due that many minutes from now."""
    x = Instruction.objects.filter(pk=p.get("id") or 0, active=True).first()
    need(x and (x.extra or {}).get("every"), "That instruction isn't on a timer.")
    line = str(p.get("line") or ctx.line or "")[:60]
    need(line, "Which line? Open it on the line's screen.")
    from .skills import check
    check(x, ctx.user, ctx.now)
    Done.objects.create(instruction=x, revision=x.current(), who=ctx.by or "", machine=line, t=ctx.now)
    audit(ctx, f"Work instructions: {x.doc_no} {x.title} done on {line}")
    return {"msg": f"{x.doc_no} done. Next due in {x.extra['every']} min."}


@cmd("wiRequest")
def wi_request(p, ctx):
    """A maintenance instruction Maintenance does: the operator asks for it with a maintenance request."""
    from hmi.engine import execute
    x = Instruction.objects.filter(pk=p.get("id") or 0, active=True).first()
    need(x, "That instruction is no longer on file.")
    line = str(p.get("line") or ctx.line or "")[:60]
    codes = str(p.get("codes") or "").strip()
    r = execute("ticketAdd", {"machine": line, "type": "Work instruction", "priority": "Medium",
                              "notes": f"{x.doc_no} {x.title}" + (f" (machine error {codes})" if codes else "")}, ctx)
    need(r.get("ok"), r.get("error") or "The maintenance request didn't save.")
    audit(ctx, f"Work instructions: maintenance asked to do {x.doc_no} on {line}")
    return {"msg": f"Maintenance request made for {x.doc_no}."}


@cmd("wiImportSaved", "wi.edit")
def wi_import_saved(p, ctx):
    """The changeover steps and settings last read from the asset database (kept for when it was unreachable), as
    draft Changeover instructions, one per machine and part, to check and approve. Skips any already imported."""
    from hmi.models import ChangeoverCache
    from plant.models import Machine as M
    n = skipped = 0
    for c in ChangeoverCache.objects.order_by("machine", "part"):
        title = f"Changeover: {c.part} on {c.machine}"[:160]
        if Instruction.objects.filter(title=title).exists() or not (c.steps or c.settings):
            skipped += 1
            continue
        k = (Instruction.objects.count() or 0) + 1
        while Instruction.objects.filter(doc_no=f"WI-{k:03d}").exists():
            k += 1
        x = Instruction.objects.create(doc_no=f"WI-{k:03d}", title=title, kind="changeover", parts=c.part[:400], created=ctx.now, created_by=ctx.by)
        m = M.objects.filter(name=c.machine).first()
        if m:
            x.machines.set([m])
        steps = []
        for s in c.steps or []:
            text = str(s.get("text") or "").strip()
            extra = " ".join(t for t in (f"{s.get('setting') or ''} {s.get('value') or ''}{s.get('unit') or ''}".strip(), str(s.get("asset") or "").strip()) if t)
            detail = str(s.get("detail") or "").strip()
            body = "\n".join(t for t in (text + (f" ({extra})" if extra else ""), detail) if t)
            if body:
                steps.append({"text": body[:4000], "caution": "", "media": []})
        params = []
        for s in c.settings or []:
            val = str(s.get("value") or "").strip()
            try:
                float(val)
                tgt, desc = val, str(s.get("asset") or "")
            except ValueError:   # text settings (a blade, a die) go in the description
                tgt, desc = "", " ".join(t for t in (val, str(s.get("asset") or "")) if t)
            if str(s.get("name") or "").strip():
                params.append({"name": str(s["name"])[:80], "desc": desc[:200], "target": tgt, "min": "", "max": "", "unit": str(s.get("unit") or "")[:20]})
        Revision.objects.create(instruction=x, rev=1, author=ctx.by, created=ctx.now, updated=ctx.now, steps=steps[:MAX_STEPS], params=params[:MAX_PARAMS],
                                change_note="Imported from the steps last read from the asset database")
        n += 1
    audit(ctx, f"Work instructions: {n} changeover draft(s) imported from the saved asset-database steps")
    return {"msg": f"{n} draft changeover instruction{'s' if n != 1 else ''} made" + (f" ({skipped} already there or empty)" if skipped else "")
            + ". Check each one and have it approved: until then the kiosks use the standard checklist."}


CO_KINDS = {False: ("changeover",), True: ("inkjet",)}
LIST_OF = {"changeover": "coSteps", "inkjet": "inkjetSteps", "samerecipe": "rxSteps", "endorder": "endSteps"}   # the lists they replaced


def _specific(x, part):
    """How closely an instruction is aimed at a machine and part, highest first: the exact part number, then the
    longest matching pattern (MG4062* before MG*), then a named machine before every machine."""
    p = (part or "").upper()
    pats = x.part_patterns()
    exact = p in pats
    longest = max((len(pat.replace("*", "").replace("?", "")) for pat in pats if fnmatch.fnmatchcase(p, pat)), default=0)
    return (1 if exact else 0, longest, 1 if x.machines.all() else 0)


def changeover_for(machine, part, inkjet=False, kinds=None):
    """The approved changeover instruction for changing this machine over to this part (Inkjet change instructions
    for an inkjet-only change; or any kinds, e.g. ("endorder",)): the one aimed most closely at them, which replaces
    the more general ones (they are not combined). None if none."""
    kinds = kinds or CO_KINDS[bool(inkjet)]
    best = None
    vals = _Vals(part)
    for x in Instruction.objects.filter(active=True, kind__in=kinds).prefetch_related("machines"):
        if not matches(x, machine.pk if machine else None, part, machine.name if machine else ""):
            continue
        ok, missing = applies(x, part, vals)
        if ok is False or (ok is None and x.condition and not _exclusion_only(missing, x, vals)):
            continue   # a conditional checklist only when its Show when holds; an unchecked exclusion doesn't hide it
        r = x.current()
        if not r or not r.steps:
            continue
        key = (tuple(-n for n in _specific(x, part)), kinds.index(x.kind), x.doc_no)
        if best is None or key < best[0]:
            best = (key, x, r)
    return (best[1], best[2]) if best else (None, None)


def _exclusion_only(missing, x, vals):
    """True when only the exclusion couldn't be checked (its Show when held)."""
    from .formula import condition
    return condition(x.condition, vals.get())[0] is True


def notes_for(machine, part):
    """Special note cards for a changeover to this part: approved, for this machine, and the filter meets the Show
    when condition. One whose condition can't be checked (the filter's data isn't on file) is shown too, marked, so a
    note is never missed for want of data. [(x, r, missing)]."""
    out = []
    vals = _Vals(part)
    for x in Instruction.objects.filter(active=True, kind="note").prefetch_related("machines"):
        if not matches(x, machine.pk if machine else None, part, machine.name if machine else ""):
            continue
        ok, missing = applies(x, part, vals)
        r = x.current()
        if ok is False or not r or not r.steps:
            continue
        out.append((x, r, missing if ok is None else []))
    return sorted(out, key=lambda t: t[0].doc_no)


def note_cards(machine, part, old_part="", skip=()):
    """The special note cards for a changeover to this part, as checklist items to tick (kept with the changeover).
    Cards the changeover instruction already places among its steps (skip: their WI numbers) aren't repeated."""
    from .formula import fill_steps
    out = []
    for x, r, missing in notes_for(machine, part):
        if x.doc_no in skip:
            continue
        filled, _ = fill_steps(r.steps, r.params, part, old_part, cards=False)
        out.append({"text": f"Special note: {x.title}", "media": [m for s in filled for m in s.get("media") or []],
                    "note": {"id": x.pk, "doc": x.doc_no, "title": x.title, "rev": r.pk, "unchecked": missing,
                             "lines": [{"text": s.get("text") or "", "caution": s.get("caution") or ""} for s in filled]}})
    return out


ALSO_KINDS = ("safety", "quality", "operation")


def also_read(machine, part, chosen=None):
    """Instructions to read with a changeover to this part: the ones the changeover instruction names (Also read),
    then the approved Safety, Quality check and Operation instructions for this machine and part.
    [{"id", "doc", "title", "kind", "rev"}]."""
    out, seen = [], set()
    named = chosen.see_also_list() if chosen else []
    for d in named:
        x = Instruction.objects.filter(doc_no=d, active=True).first()
        r = x.current() if x else None
        if x and r and x.pk not in seen:
            seen.add(x.pk)
            out.append({"id": x.pk, "doc": x.doc_no, "title": x.title, "kind": x.get_kind_display(), "rev": r.pk})
    for d in for_station(machine, part):
        x = d["x"]
        if x.kind in ALSO_KINDS and x.pk not in seen:
            seen.add(x.pk)
            out.append({"id": x.pk, "doc": x.doc_no, "title": x.title, "kind": x.get_kind_display(), "rev": d["r"].pk})
    return out


def _step_detail(s):
    """The small line under a changeover step: which instruction it came from (a case carried on in another one) and
    why it reads the way it does."""
    bits = []
    if s.get("from"):
        bits.append(f"From {s['from']}")
    if s.get("unchanged") and s["unchanged"] is not True:
        bits.append(f"{str(s['unchanged'])[:1].upper()}{str(s['unchanged'])[1:]}, so it reads this way")
    return " · ".join(bits)


def changeover_checklist(x, r, part="", old_part=""):
    """An approved revision as the kiosk's changeover steps and settings, worked out for the part being changed to and
    the one before it ({Screw #:was}, steps that only show when something changes, special cards between steps).
    Kept with the changeover, so a revision approved part-way through doesn't change what's being ticked off."""
    from .formula import fill_steps
    filled, resolved = fill_steps(r.steps, r.params, part, old_part)
    steps = [{"text": s.get("text") or "", "caution": s.get("caution") or "", "media": list(s.get("media") or []),
              **({"signs": list(s["signs"])} if s.get("signs") else {}),
              **({"tr": s["tr"]} if s.get("tr") else {}),
              **({"cap": s["cap"], "wi": x.pk, "sid": s.get("id") or ""} if s.get("cap") else {}),
              **({"note": s["note"]} if s.get("note") else {}), **({"unchanged": s["unchanged"]} if s.get("unchanged") else {}),
              **({"detail": _step_detail(s)} if _step_detail(s) else {}),
              # yes / no questions: answered on the kiosk; a step with "gate" shows only for those answers
              **({"ask": True, "yesSays": s.get("yesSays") or "", "noSays": s.get("noSays") or ""} if s.get("ask") else {}),
              **({"gate": s["gate"], "when": s.get("when") or ""} if s.get("gate") else {})} for s in filled]
    sets = []
    for p in resolved:
        lo, hi = p["min"], p["max"]
        rng = f"{lo}–{hi}" if lo and hi else f"≥ {lo}" if lo else f"≤ {hi}" if hi else ""
        note = p["desc"]
        if p["missing"]:
            note = (note + " · " if note else "") + "Not on file for this part: " + ", ".join(p["missing"])
        elif p["err"]:
            note = (note + " · " if note else "") + p["err"]
        sets.append({"name": p["name"], "value": p["target"], "range": rng, "unit": p["unit"], "desc": note,
                     "warn": bool(p["missing"] or p["err"]), "formula": " · ".join(f for f in (p["f_target"], p["f_min"], p["f_max"]) if f)})
    return steps, sets, {"id": x.pk, "rev": r.pk, "label": r.label, "title": x.title}


def kind_checklist(kind, machine, part="", old_part=""):
    """A changeover-time checklist from its work instruction (End of order, Changeover, Inkjet change, Same-recipe
    changeover): (steps, settings, wi) as changeover_checklist, or None when no approved one is for this machine and
    part. Before any instruction of that kind exists, the old list (Quality › Work instructions, kept from earlier
    versions) is used, so a plant that hasn't converted yet still has its checklist."""
    from hmi.engine import machine_list

    from .formula import on_machine
    x, r = changeover_for(machine, part, kinds=(kind,))
    if r:
        with on_machine(machine.name if machine else ""):
            return changeover_checklist(x, r, part, old_part)
    if not Instruction.objects.filter(kind=kind).exists():
        steps = machine_list(LIST_OF[kind], machine.name if machine else "")
        return ([{"text": t} for t in steps], [], None) if steps else None
    return None


def end_steps(machine, part=""):
    """The end-of-order items to check off, as text (End of order work instruction)."""
    got = kind_checklist("endorder", machine, part)
    return [s["text"] for s in got[0]] if got else []


def ack_from_changeover(co, person, machine, t):
    """Finishing a changeover from an instruction counts as reading that revision, and the special note cards
    ticked in it."""
    if not person:
        return
    revs = [((co or {}).get("wi") or {}).get("rev")] + [s["note"]["rev"] for s in (co or {}).get("steps") or [] if s.get("note")]
    for r in Revision.objects.filter(pk__in=[x for x in revs if x], status="approved"):
        Ack.objects.get_or_create(revision=r, who=person.name, defaults={"person": person, "machine": (machine or "")[:60], "t": t})


def can_edit(me):
    return perms.can(me, "wi.edit")


@cmd("wiCapture")
def wi_capture(p, ctx):
    """A value recorded at a step on the kiosk (instructions/capture.py): kept with the line, its running shift and
    MO, the part, who and when. Out of limits is kept too, and said so."""
    from hmi.models import ShiftRun
    from .capture import judge, limits
    from .models import Capture
    x = Instruction.objects.filter(pk=p.get("id") or 0).first()
    need(x, "That instruction is no longer on file.")
    sid = str(p.get("step") or "")
    r, st = None, None
    for rev in x.revisions.exclude(status="draft").order_by("-rev"):   # the approved one first, then the ones before it
        st = next((s for s in rev.steps if s.get("id") == sid and s.get("cap")), None)
        if st:
            r = rev
            break
    need(st, "That step doesn't ask for a value any more. Close the instruction and open it again.")
    line = str(p.get("line") or ctx.line or "")[:60]
    need(line, "Which line? Record it on the line's screen.")
    cap = st["cap"]
    from .skills import check
    check(x, ctx.user, ctx.now)
    value, number, lo, hi, ok = judge(cap, p.get("value"), ctx.by)
    sh = ShiftRun.objects.filter(line=line, active=True).select_related("mo").first()
    Capture.objects.create(instruction=x, revision=r, step=sid, label=cap["label"], kind=cap["kind"], value=value, number=number,
                           unit=cap.get("unit") or "", lo=lo, hi=hi, ok=ok, machine=line, shift=sh,
                           mo=(sh.mo.number if sh and sh.mo else ""), part=(sh.mo.part if sh and sh.mo else ""), who=ctx.by, t=ctx.now)
    shown = f"{value} {cap.get('unit') or ''}".strip()
    audit(ctx, f"Work instructions: {x.doc_no} {cap['label']} recorded on {line}: {shown}" + (" (out of limits)" if ok is False else ""))
    if ok is False:
        rng = limits(cap)
        return {"msg": f"{cap['label']}: {shown} is recorded, and it's out of limits{f' ({rng})' if rng else ''}. Tell your lead before you go on.", "bad": True}
    return {"msg": f"{cap['label']}: {shown} recorded."}
