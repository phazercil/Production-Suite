"""Pulling for the next order (Supervisor › Rules › Pulling for the next order): a set time before the running MO is
predicted to finish, the kiosk reminds the operator to pull the next MO's materials (from its filter in the Filter
catalog: media, side and end band, foam material numbers and glue) and tooling (the asset database's tooling
lookup), until they tap Pulled. Each kind has its own lead time; 0 is off. Pulled is kept by MO in the plant settings
and in the audit log."""
from .engine import audit, cmd, config, need, rules, settings_obj

KINDS = [("materials", "pullMaterials", "Materials"), ("tooling", "pullTooling", "Tooling")]
MATERIALS = [("info.media", "Media"), ("info.sband", "Side band"), ("info.eband", "End band"), ("info.foam", "Foam"), ("info.glue", "Glue")]


def materials(part):
    """[(what, material)] for a filter, from the Filter catalog as the 3D viewer shows it; [] when it isn't there."""
    from quality.viewer import find, resolved
    x = find(part or "")
    if not x:
        return []
    info = (resolved(x).get("info") or {})
    return [(label, str(info.get(key.split(".", 1)[1])).strip()) for key, label in MATERIALS if str(info.get(key.split(".", 1)[1]) or "").strip()]


def pulled(mo_id):
    """{kind: {"by", "t"}} already pulled for an MO."""
    return dict((config().get("pulled") or {}).get(str(mo_id)) or {})


def due(s):
    """For the kiosk screen s: what to pull for the next MO now, or None. {"m", "kinds": [kind], "mins": minutes to
    the predicted finish, "materials", "tooling", "toolSrc"}. Only when the next MO is another filter (a changeover)."""
    lead = {k: float(rules().get(key) or 0) for k, key, _ in KINDS}
    if not any(lead.values()) or not s.shift:
        return None
    fin = s.eta()
    if not fin:
        return None
    nxt = s.up_next()
    if not nxt or not nxt[0]["co"]:
        return None
    from .engine import ms
    m = nxt[0]["m"]
    mins = max(0.0, (fin - ms(s.t)) / 60000)
    done = pulled(m.pk)
    kinds = [k for k, _, _ in KINDS if lead[k] and mins <= lead[k] and k not in done]
    if not kinds:
        return None
    out = {"m": m, "kinds": kinds, "mins": round(mins), "materials": [], "tooling": [], "toolSrc": ""}
    if "materials" in kinds:
        out["materials"] = materials(m.part)
    if "tooling" in kinds:
        from .runinfo import tooling
        t = tooling(m.part, s.station)
        out["tooling"], out["toolSrc"], out["toolinfo"] = t.get("groups") or [], t.get("src", ""), t
    return out


@cmd("pullDone")
def pull_done(p, ctx):
    """The operator pulled what the next MO needs. p: {mo, kinds: "materials,tooling"}."""
    from plant.models import MO
    need(ctx.user, "Sign in first.")
    mo = MO.objects.filter(pk=str(p.get("mo") or "0")).first() if str(p.get("mo") or "").isdigit() else None
    need(mo, "That order isn't there any more.")
    kinds = [k for k in str(p.get("kinds") or "").split(",") if k in dict((k, 1) for k, _, _ in KINDS)]
    need(kinds, "Nothing to mark pulled.")
    st = settings_obj()
    cfg = st.config
    every = dict(cfg.get("pulled") or {})
    open_ids = {str(i) for i in MO.objects.filter(status="OPEN").values_list("pk", flat=True)}
    every = {k: v for k, v in every.items() if k in open_ids}   # forget orders that are done
    mine = dict(every.get(str(mo.pk)) or {})
    for k in kinds:
        mine[k] = {"by": ctx.by, "t": ctx.now.isoformat()}
    every[str(mo.pk)] = mine
    cfg["pulled"] = every
    st.config = cfg
    st.save()
    words = " and ".join(k for k in kinds)
    audit(ctx, f"Pulled {words} for MO {mo.number} ({mo.part}) on {ctx.line or '?'}")
    return {"msg": f"Pulled {words} for MO {mo.number}."}
