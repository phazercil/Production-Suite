"""Parts & specs moves onto the filters in the Filter catalog / 3D library (plant/specs.py).

Each plant_part_spec row is copied to the filter that answers to its part number (its own number or one of its
customer / OE numbers; 1MG… and 2MG… share MG…), into that filter's new `spec` column. A row with no filter in the
library becomes a library entry with no 3D design yet, holding its values as typed. Then the table is dropped.

What goes where:
- sizes (pleats, length, width, pleat height, side band): a filter with a design keeps only the ones a person typed
  (the rest come from its design); when dimensions are read from the asset database (Admin › Part data), the others
  are kept as the asset database's copy; a part with no design keeps them all as typed;
- Tol ±, added measurements, the Speed goal and planning rates: as they are. Media a person typed wins as before;
  other media is only used while the information sheet has no media type.
- the drawing's rev and link go onto the filter's information sheet (Drawing rev, Drawing link) where it has none.
- Where a filter answers to several rows, the first that has a value gives it (customer numbers first, as the Filter
  catalog showed them); a different value on another row is kept under spec["conflicts"] for a person to look at.

Going back (reverse) recreates the rows from the filters' specs as the readers see them.
"""
import re

from django.db import migrations, models

SIZES = ("pleats", "len", "wid", "ph", "sb")


def part_key(item):
    return re.sub(r"^\d(?=[A-Z])", "", str(item or "").strip().upper())


def numbers(x):
    custs = re.split(r"[,;\n]+", str(((x.data or {}).get("info") or {}).get("cust") or ""))
    out = []
    for k in [*custs, x.part]:
        k = part_key(k)
        if k and k not in out:
            out.append(k)
    return out


def row_spec(r, with_design, lib):
    """One old row as (`spec` dict, drawing rev, drawing link)."""
    hand = set(r.hand or [])
    ex = dict(r.extra or {})
    sp = {}
    sizes = {f: getattr(r, f) for f in SIZES if getattr(r, f) is not None}
    if not with_design:
        sp["typed"] = sizes
    else:
        sp["typed"] = {f: v for f, v in sizes.items() if f in hand}
        if not lib:
            sp["db"] = {f: v for f, v in sizes.items() if f not in hand}
    if r.tol is not None:
        sp["tol"] = r.tol
    if r.media:   # typed: it wins; otherwise only used when the information sheet (or the asset database) has none
        sp["media" if (not with_design or "media" in hand) else "mediaOld"] = r.media
    if r.speed:
        sp["speed"] = r.speed
    for k in ("speedBy", "plan"):
        if ex.get(k):
            sp[k] = ex[k]
    for k, v in ex.items():   # measurements added in Quality › Tolerances
        if isinstance(k, str) and k.startswith("x") and v is not None:
            sp.setdefault("db" if (with_design and not lib and k not in hand) else "extra", {})[k] = v
    return {k: v for k, v in sp.items() if v not in (None, "", {})}, str(r.rev or "").strip(), str(r.drawing_url or "").strip()


def merge(into, sp, key):
    for k, v in sp.items():
        if k in ("typed", "db", "extra", "speedBy", "plan"):
            cur = dict(into.get(k) or {})
            for f, val in v.items():
                if f not in cur:
                    cur[f] = val
                elif cur[f] != val:
                    into.setdefault("conflicts", []).append({"key": key, "what": f"{k}.{f}", "value": val})
            into[k] = cur
        elif k not in into:
            into[k] = v
        elif into[k] != v:
            into.setdefault("conflicts", []).append({"key": key, "what": k, "value": v})


def forwards(apps, schema_editor):
    PartSpec = apps.get_model("plant", "PartSpec")
    Filter = apps.get_model("plant", "FilterModel3D")
    Settings = apps.get_model("plant", "PlantSettings")
    st = Settings.objects.first()
    lib = ((st.settings if st else {}) or {}).get("specsFrom") or "3d"
    lib = lib == "3d"
    rows = {r.key: r for r in PartSpec.objects.all()}
    used = set()

    def sheet(info, sp, key, rev, url):
        """The drawing's rev and link go on the information sheet (rows Drawing rev, Drawing link)."""
        for k, v in (("drev", rev), ("drawing", url)):
            if not v:
                continue
            if not str(info.get(k) or "").strip():
                info[k] = v
            elif str(info[k]).strip() != v:
                sp.setdefault("conflicts", []).append({"key": key, "what": k, "value": v})

    for x in Filter.objects.order_by("part"):
        sp, info = {}, dict((x.data or {}).get("info") or {})
        for k in numbers(x):
            if k in rows and k not in used:
                one, rev, url = row_spec(rows[k], True, lib)
                merge(sp, one, k)
                sheet(info, sp, k, rev, url)
                used.add(k)
        if sp or info != ((x.data or {}).get("info") or {}):
            x.spec = sp
            x.data = {**(x.data or {}), "info": info}
            x.save()   # (updated moves on: open 3D viewers read the library again)
    for k, r in rows.items():
        if k in used:
            continue
        pid = re.sub(r"[^A-Z0-9_\-.~:@+]+", "-", k)[:120]
        if not pid or Filter.objects.filter(pid=pid).exists():
            pid = ("NODESIGN-" + pid)[:120]
        sp, rev, url = row_spec(r, False, lib)
        info = {"part": k}
        sheet(info, sp, k, rev, url)
        Filter.objects.create(pid=pid, part=k, data={"part": k, "info": info}, spec={**sp, "noDesign": True}, by="Parts & specs")


def backwards(apps, schema_editor):
    PartSpec = apps.get_model("plant", "PartSpec")
    Filter = apps.get_model("plant", "FilterModel3D")
    for x in Filter.objects.exclude(spec={}):
        sp, info = x.spec or {}, (x.data or {}).get("info") or {}
        sizes = {**(sp.get("db") or {}), **(sp.get("typed") or {})}
        ex = {**(sp.get("extra") or {}), **{k: sp[k] for k in ("speedBy", "plan") if sp.get(k)}}
        for k in numbers(x)[-1:]:
            PartSpec.objects.update_or_create(key=k, defaults={**{f: sizes.get(f) for f in SIZES}, "tol": sp.get("tol"), "speed": sp.get("speed"),
                                                               "hand": sorted(sp.get("typed") or {}), "extra": ex, "rev": sp.get("rev") or info.get("drev") or "",
                                                               "media": sp.get("media") or sp.get("mediaOld") or "",
                                                               "drawing_url": sp.get("url") or info.get("drawing") or ""})
        if sp.get("noDesign"):
            x.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("plant", "0029_partspec_speed"),
    ]

    operations = [
        migrations.AddField(model_name="filtermodel3d", name="spec", field=models.JSONField(blank=True, default=dict)),
        migrations.RunPython(forwards, backwards),
        migrations.DeleteModel(name="PartSpec"),
    ]
