"""An asset's settings by filter (Maintenance › Assets › an asset › Settings by filter): a dial, gauge or other
adjustment set differently for each filter, with a unit and a default. Work instructions show it in a step as
{Asset · Glue pressure dial}: the setting for the filter being run, on that machine's asset of that name
(instructions/formula.py). Kept in the plant settings by asset (no table)."""
import re

from hmi.engine import audit, cmd, need, settings_obj, to_number
from plant.models import part_key

from .models import Asset

KEY = "assetSettings"


def get(asset_id):
    """{unit, default, by: {filter key: value}} for an asset; {} when it has none."""
    return dict((settings_obj().config.get(KEY) or {}).get(str(asset_id)) or {})


def value_for(asset, part):
    """(the asset's setting for this filter, unit): the filter's own, else the default; (None, unit) when neither."""
    s = get(asset.pk)
    if not s:
        return None, ""
    v = (s.get("by") or {}).get(part_key(part or "")) if part else None
    return (v if v not in (None, "") else s.get("default") or None), s.get("unit") or ""


def rows_text(s):
    """The settings as the form shows them: one "filter = setting" a line."""
    return "\n".join(f"{k} = {v}" for k, v in sorted((s.get("by") or {}).items()))


def _clean(v):
    v = str(v if v is not None else "").strip()[:40]
    n = to_number(v)
    return (f"{n:g}" if n is not None else v) if v else ""


@cmd("assetSettings", "assets.edit")
def asset_settings(p, ctx):
    """p: {asset, unit, default, rows: "AQ1042 = 4.5" a line}. All blank: the asset has no settings by filter."""
    a = Asset.objects.filter(pk=str(p.get("asset") or "0")).first() if str(p.get("asset") or "").isdigit() else None
    need(a, "That asset isn't there any more.")
    by, bad = {}, []
    for n, line in enumerate(str(p.get("rows") or "").splitlines(), 1):
        if not line.strip():
            continue
        m = re.match(r"^\s*([^=:\t]+?)\s*[=:\t]\s*(.+?)\s*$", line)
        if not m or not part_key(m.group(1)) or not _clean(m.group(2)):
            bad.append(str(n))
            continue
        by[part_key(m.group(1))] = _clean(m.group(2))
    need(not bad, f"Line{'s' if len(bad) > 1 else ''} {', '.join(bad)}: write each as the filter number, =, then its setting (AQ1042 = 4.5).")
    s = {"unit": str(p.get("unit") or "").strip()[:20], "default": _clean(p.get("default")), "by": by}
    st = settings_obj()
    cfg = st.config
    every = dict(cfg.get(KEY) or {})
    if s["by"] or s["default"]:
        every[str(a.pk)] = s
    else:
        every.pop(str(a.pk), None)
    cfg[KEY] = every
    st.config = cfg
    st.save()
    audit(ctx, f"Settings by filter for {a.name} on {a.machine}: {len(by)} filter{'s' if len(by) != 1 else ''}"
          + (f", default {s['default']}" if s["default"] else ""))
    return {"msg": f"{a.name}: settings for {len(by)} filter{'s' if len(by) != 1 else ''} saved."}
