"""The Mec-Vil loggers' alarm rows (<M>_alarm_on, <M>_alarm_text) wired to the Current error code/text inputs move to
the Alarm inputs: those rows are one per alarm, so read as a current error they kept the last alarm open after it
cleared, and the same alarm showed twice. Only wires filtered on a row whose tag ends in _alarm_on / _alarm_text move;
any open error from those inputs is closed. No table changes."""
from django.db import migrations
from django.utils import timezone


def tag(where):
    return str(((where or [{}])[0] or {}).get("val") or "").lower()


def move(apps, schema_editor):
    Machine = apps.get_model("plant", "Machine")
    MachineError = apps.get_model("hmi", "MachineError")
    for m in Machine.objects.filter(feed_type="db"):
        err, src = dict(m.error_src or {}), dict(m.feed_src or {})
        sw, fields = dict(src.get("slotWhere") or {}), dict(src.get("fields") or {})
        if err.get("type") != "feed" or not err.get("field") or not tag(sw.get("errCode")).endswith("_alarm_on") or fields.get("alarmOn"):
            continue
        fields["alarmOn"], sw["alarmOn"] = err["field"], sw.pop("errCode")
        if err.get("textField") and tag(sw.get("errText")).endswith("_alarm_text") and not fields.get("alarmText"):
            fields["alarmText"], sw["alarmText"] = err["textField"], sw.pop("errText")
        sw.pop("errText", None)
        src["fields"], src["slotWhere"] = fields, sw
        Machine.objects.filter(pk=m.pk).update(feed_src=src, error_src={})
        MachineError.objects.filter(machine_id=m.pk, source="feed", end__isnull=True).update(end=timezone.now())


class Migration(migrations.Migration):
    dependencies = [("hmi", "0037_shift_count_drop"), ("plant", "0029_partspec_speed")]
    operations = [migrations.RunPython(move, migrations.RunPython.noop)]
