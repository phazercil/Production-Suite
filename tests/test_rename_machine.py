"""Renaming a machine carries every record that names it (text fields and lists of names) to the new name."""
from django.apps import apps
from django.db import models
from django.test import TestCase
from django.utils import timezone

from hmi import engine
from hmi.models import AlertContact, Notice
from maintenance.models import Asset, InventoryItem
from plant.demo import seed_demo

NAME_FIELDS = {"line", "machine"}
LIST_FIELDS = {"lines", "fit_machines"}


class RenameCoverageTests(TestCase):
    def test_every_name_field_is_renamed(self):
        covered = set(engine.RENAMED) | {(l, f) for l, f, _ in engine.RENAMED_ONCE}
        lists = set(engine.RENAMED_LISTS)
        for m in apps.get_models():
            for f in m._meta.concrete_fields:
                if f.name in NAME_FIELDS and isinstance(f, models.CharField):
                    self.assertIn((m._meta.label, f.name), covered, f"rename_machine_records misses {m._meta.label}.{f.name}")
                if f.name in LIST_FIELDS and isinstance(f, models.JSONField):
                    self.assertIn((m._meta.label, f.name), lists, f"rename_machine_records misses the list {m._meta.label}.{f.name}")


class RenameTests(TestCase):
    def setUp(self):
        seed_demo(reset=True)

    def test_assets_and_lists_follow_the_new_name(self):
        a = Asset.objects.create(name="P7 Pleater", machine="Barbara")
        item = InventoryItem.objects.create(name="Pleat blade", fit_machines=["Barbara", "William"])
        c = AlertContact.objects.create(name="Maintenance lead", lines=["Barbara"])
        n = Notice.objects.create(t=timezone.now(), text="Guard off", lines=["Barbara", "Barbara P7"])
        engine.rename_machine_records("Barbara", "Barbara P7")
        self.assertEqual(Asset.objects.get(pk=a.pk).machine, "Barbara P7")
        self.assertEqual(InventoryItem.objects.get(pk=item.pk).fit_machines, ["Barbara P7", "William"])
        self.assertEqual(AlertContact.objects.get(pk=c.pk).lines, ["Barbara P7"])
        self.assertEqual(Notice.objects.get(pk=n.pk).lines, ["Barbara P7"])   # no duplicate

    def test_filter_speeds_follow_the_new_name(self):
        """A filter's own speed on the machine (Quality › Filter catalog) moves to its new name."""
        from plant.models import PartSpec
        from plant.util import own_speed, part_spec
        PartSpec.objects.update_or_create(key="MG7001", defaults={"speed": 30, "extra": {"speedBy": {"Barbara": 24, "Salvatore": 20}, "plan": {"s2": 400}}})
        engine.rename_machine_records("Barbara", "Barbara P7")
        ex = PartSpec.objects.get(key="MG7001").extra
        self.assertEqual(ex, {"speedBy": {"Salvatore": 20, "Barbara P7": 24}, "plan": {"s2": 400}})
        self.assertEqual(own_speed(part_spec("MG7001"), "Barbara P7"), 24)
