"""Logs whose Units were corrected before the minute readings followed the correction (supervisor/edit.py
match_readings): their readings are scaled to the corrected count once, so the reports match. Data only."""
from django.db import migrations


def match(apps, schema_editor):
    HistoryEdit = apps.get_model("supervisor", "HistoryEdit")
    ShiftRun = apps.get_model("hmi", "ShiftRun")
    PpmReading = apps.get_model("hmi", "PpmReading")
    ids = set(HistoryEdit.objects.filter(kind="log", field="Units").values_list("obj_id", flat=True))
    for sh in ShiftRun.objects.filter(pk__in=ids):
        rows = list(PpmReading.objects.filter(shift_id=sh.pk, units__gt=0).only("id", "units"))
        total = sum(r.units for r in rows)
        if not rows or total == sh.count:
            continue
        if sh.count == 0:
            for r in rows:
                r.units = 0
        else:
            exact = [(r, r.units * sh.count / total) for r in rows]
            for r, e in exact:
                r.units = int(e)
            left = sh.count - sum(r.units for r, _ in exact)
            for r, e in sorted(exact, key=lambda x: x[1] - int(x[1]), reverse=True)[:left]:
                r.units += 1
        PpmReading.objects.bulk_update(rows, ["units"], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("supervisor", "0003_s2k_post_ledger"), ("hmi", "0035_reading_pleats")]
    operations = [migrations.RunPython(match, migrations.RunPython.noop)]
