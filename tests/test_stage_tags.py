"""The stage tags on the Scheduler's order cards: green on the board or finished, yellow not scheduled, red when the
filter needs a stage the order has no MO for."""
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from plant import mofamily
from plant.demo import seed_demo
from plant.models import MO, Machine
from scheduler.models import Job

from .test_scheduler_split import post
from .test_viewer_stages import filt


class StageTags(TestCase):
    def setUp(self):
        cache.clear()
        seed_demo(reset=True)
        self.c = Client()
        post(self.c, "/api/hmi/login", {"pin": "9999"})
        filt("TG1")                                                                   # end bands, added at stage 2
        filt("TG2", end=False)
        filt("TG3", stages={"names": ["Pleat", "Pack"], "a": {"end": 1, "tab": 2}})   # end bands go on at the pleater
        self.s1 = Machine.objects.filter(stage="s1").first()

    def pull(self, *rows):
        mofamily.upsert([{"mo": n, "item": p, "qty": 1000} for n, p in rows])
        return MO.objects.filter(number__in=[n for n, _ in rows], parent__isnull=True).get()

    def tags(self, mo):
        return {t["st"]: t["state"] for t in self.c.get("/api/scheduler/state").json()["stageTags"][str(mo.pk)]}

    def test_yellow_until_scheduled_then_green(self):
        mo = self.pull(("810001-001", "1TG1"), ("810002-001", "2TG1"), ("810003-001", "TG1"))
        self.assertEqual(self.tags(mo), {"s1": "open", "eb": "open", "pk": "open"})
        Job.objects.create(mo=mo, op="s1", machine=self.s1, req_start=timezone.now())
        self.assertEqual(self.tags(mo), {"s1": "on", "eb": "open", "pk": "open"})
        MO.objects.filter(pk=mo.pk).update(produced=mo.qty)
        self.assertEqual(self.tags(mo)["s1"], "done")
        MO.objects.filter(number="810002-001").update(status="CLOSE")                 # the end band MO is closed
        self.assertEqual(self.tags(mo)["eb"], "done")

    def test_red_when_a_later_stage_the_filter_needs_has_no_mo(self):
        self.assertEqual(self.tags(self.pull(("820001-001", "1TG1"))), {"s1": "open", "eb": "missing", "pk": "missing"})
        self.assertEqual(self.tags(self.pull(("820011-001", "1TG2"))), {"s1": "open", "pk": "missing"})       # no end bands
        self.assertEqual(self.tags(self.pull(("820021-001", "1TG3"))), {"s1": "open", "pk": "missing"})       # put on at the pleater
        self.assertEqual(self.tags(self.pull(("820031-001", "1ZZNOPE"))), {"s1": "open", "pk": "missing"})    # not on file: not guessed

    def test_earlier_stages_are_not_missing(self):
        self.assertEqual(self.tags(self.pull(("830003-001", "TG1"))), {"pk": "open"})
        self.assertEqual(self.tags(self.pull(("830012-001", "2TG1"))), {"eb": "open", "pk": "missing"})

    def test_the_cost_sheet_decides_for_a_part_with_no_design(self):
        from scheduler.stagetags import needs_end_bands
        self.assertEqual([needs_end_bands("ZZNOPE", x) for x in ({"s2": 300}, {"mask": 4}, {"s2": None}, None)], [True, True, False, None])

    def test_a_parked_rest_is_not_fully_on_the_board(self):
        mo = self.pull(("840001-001", "1TG2"))
        j = Job.objects.create(mo=mo, op="s1", machine=self.s1, req_start=timezone.now())
        self.assertTrue(post(self.c, "/api/scheduler/job/split", {"key": j.key, "mode": "qty", "qty": 400})["ok"])
        self.assertEqual(self.tags(mo)["s1"], "on")
        self.assertTrue(post(self.c, "/api/scheduler/job/park", {"key": j.key + "__2"})["ok"])
        self.assertEqual(self.tags(mo)["s1"], "open")

    def test_the_tags_do_not_ask_the_database_per_order(self):
        """A plant has hundreds of open orders, and the board asks for these on every refresh."""
        from scheduler.engine import compute, load_world
        from scheduler.stagetags import tags
        from plant import specs
        for i in range(30):
            MO.objects.create(number=f"85{i:04d}", part=("1TG1", "TG2", "1ZZNOPE")[i % 3], qty=100, status="OPEN")
        world = load_world()
        sch = compute(world)
        specs.all()   # the filter library, read once per change to it
        with self.assertNumQueries(2):   # only "has the library changed?"
            tags(world, sch)
