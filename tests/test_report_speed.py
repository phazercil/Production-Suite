"""Reports: average speed in each machine's unit and filters per running hour."""
from django.core.cache import cache
from django.test import TestCase

from plant.demo import seed_demo


class SpeedUnits(TestCase):
    """Reports: each line's average speed in its own unit (P/m, mm/s), filters per running hour; lines in different
    units get no plant-wide average."""
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)

    def test_units_and_throughput(self):
        from datetime import timedelta

        from django.utils import timezone

        from hmi.models import PpmReading
        from plant.models import Machine
        from reports import engine as rep
        PpmReading.objects.all().delete()
        t = timezone.now().replace(second=0, microsecond=0) - timedelta(hours=3)
        if timezone.localtime(t).date() != timezone.localdate():
            t = timezone.now() - timedelta(hours=12)
        for name, ppm in (("Barbara", 200), ("Salvatore", 32)):
            PpmReading.objects.bulk_create([PpmReading(line=name, t=t + timedelta(minutes=i), ppm=ppm, units=5, run=True) for i in range(60)])
        Machine.objects.filter(name="Salvatore").update(speed_unit="mms")
        day = f"day:{timezone.localtime(t).date().isoformat()}"
        r = rep.report("plant", day)
        by = {x["label"]: x for x in r["rows"]}
        self.assertEqual((by["Barbara"]["ppmAvg"], by["Barbara"]["speedUnit"], by["Barbara"]["fph"]), (200.0, "P/m", 300))
        self.assertEqual((by["Salvatore"]["ppmAvg"], by["Salvatore"]["speedUnit"]), (32.0, "mm/s"))
        self.assertIsNone(r["total"]["ppmAvg"])   # P/m and mm/s: no one average
        self.assertEqual(r["total"]["fph"], 300)
