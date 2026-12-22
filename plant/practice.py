"""The practice plant: a second, separate database for trying the floor (sign in as an operator, run a shift, do the
paperwork) without touching the live records.

A screen is in practice while its browser has the `practice` cookie (set by the Practice plant button for admins and
shift leads, cleared by Back to the live plant). For that screen's requests, `PracticeMiddleware` points Django's
"default" connection at the practice database, so every query, transaction, sign-in session and cache entry stays
there. The minute ticker does the same for the practice machines, which always run on simulated (demo) readings.

Nothing in practice reaches the outside: `blocked()` is checked before every email, text message, web request, S2K
read and InfluxDB call, and commands that act on the server itself (updates, network, backups) are refused.

Starting data (`reset()`): a copy of the live setup — machines, shifts, people and PINs, parts, work instructions, PM
tasks, settings — with no shift logs or production history (the same records Admin's "Clear demo data" removes, plus
the minute readings, audit log and corrections). Open MOs are kept so there is work to run.
"""
import contextlib
import logging
import threading
import time
from contextvars import ContextVar
from pathlib import Path

from django.conf import settings
from django.db import connections

log = logging.getLogger(__name__)

ALIAS = "practice"
COOKIE = "practice"
PERM = "section.supervisor"   # who may switch a screen to practice or reset it: shift leads and admins (Admin › Permissions)
IDLE_HOURS = 12              # the ticker stops running practice machines this long after the last practice request
# Admin commands refused in practice: they act on the server itself, not on records
SERVER_PERMS = ("updates.install", "network.edit", "backup.manage")
# Addresses that always use the live plant: machine pushes, Django's table editor, and the practice switch itself
LIVE_PATHS = ("/static/", "/api/feed/", "/api/ingest/", "/db-admin/", "/practice/")
# Addresses refused in practice (they change the server, not the practice records)
SERVER_PATHS = ("/api/updates/", "/kiosk/backup/", "/api/labor/restore")
# The largest log tables: never copied into practice (nothing points at them, tests.test_practice checks this)
SKIP = ("hmi.PpmReading", "hmi.AuditLog", "hmi.Event", "hmi.PlannedTime", "supervisor.HistoryEdit",
        "sessions.Session")

_on = ContextVar("practice", default=False)


def path():
    return Path(settings.DATABASES[ALIAS]["NAME"])


def marker():
    return path().with_name(path().name + "-used")


def ready():
    """True once Reset practice has built the practice database."""
    return path().exists()


def on():
    return _on.get()


def blocked(what):
    """For code about to reach outside the plant (email, S2K, Paycom, a web address): the reason it is skipped in
    practice, or "" when it may go ahead."""
    return f"{what} is switched off in the practice plant." if _on.get() else ""


@contextlib.contextmanager
def using():
    """Run the block against the practice database: the ORM, transactions, raw cursors and the cache table."""
    if _on.get():
        yield
        return
    store = connections._connections
    had = getattr(store, "default", None)
    setattr(store, "default", connections[ALIAS])
    tok = _on.set(True)
    try:
        yield
    finally:
        _on.reset(tok)
        if had is None:
            delattr(store, "default")
        else:
            setattr(store, "default", had)


def touch():
    """Note that practice is in use (at most once a minute), so the ticker keeps its machines running."""
    m = marker()
    try:
        if not m.exists() or time.time() - m.stat().st_mtime > 60:
            m.touch()
    except OSError:
        pass


def in_use():
    m = marker()
    try:
        return ready() and time.time() - m.stat().st_mtime < IDLE_HOURS * 3600
    except OSError:
        return False


def _models():
    from django.apps import apps
    out = []
    for m in apps.get_models(include_auto_created=True):
        o = m._meta
        if not o.managed or o.proxy or o.label in SKIP:
            continue
        out.append(m)
    return out


_migrating = []


def _pre_migrate(**kw):
    # Data migrations read and write through "default" (Model.objects, not .using(alias)): while the practice database
    # is migrated, "default" must be the practice database, or they would run against the live plant.
    if kw.get("using") == ALIAS and not _migrating:
        cm = globals()["using"]()
        cm.__enter__()
        _migrating.append(cm)


def _post_migrate(**kw):
    if kw.get("using") == ALIAS and _migrating:
        _migrating.pop().__exit__(None, None, None)


def connect():
    from django.db.models.signals import post_migrate, pre_migrate
    pre_migrate.connect(_pre_migrate, dispatch_uid="practice-pre-migrate")
    post_migrate.connect(_post_migrate, dispatch_uid="practice-post-migrate")


_current = False
_lock = threading.Lock()


def _pending():
    from django.db.migrations.executor import MigrationExecutor
    ex = MigrationExecutor(connections[ALIAS])
    return bool(ex.migration_plan(ex.loader.graph.leaf_nodes()))


def ensure_current():
    """After a server update the practice file still has the old tables: bring it up to date once per process,
    before anything uses it (a missing column would break every page that reads that table)."""
    global _current
    if _current:
        return
    with _lock:
        if not _current:
            if _pending():
                log.info("practice plant: applying this update's database changes")
                migrate()
            _current = True


def migrate():
    from django.core.management import call_command
    call_command("migrate", database=ALIAS, interactive=False, verbosity=0)
    call_command("createcachetable", database=ALIAS, verbosity=0)


def reset():
    """Build (or rebuild) the practice plant from the live setup. Run from the live plant: reads "default", writes
    "practice". Returns the number of records copied."""
    from django.db import transaction
    if _on.get():
        raise RuntimeError("reset() reads the live plant: call it outside practice.using()")
    migrate()
    models = _models()
    n = 0
    with transaction.atomic(using=ALIAS):   # SQLite checks the foreign keys at the end, so the order doesn't matter
        cur = connections[ALIAS].cursor()
        from django.apps import apps
        for m in apps.get_models(include_auto_created=True):
            if m._meta.managed and not m._meta.proxy and m._meta.label != "sessions.Session":
                cur.execute(f'DELETE FROM "{m._meta.db_table}"')
        cur.execute("DELETE FROM suite_cache")
        for m in models:
            batch = []
            for obj in m._base_manager.using("default").order_by().iterator(chunk_size=2000):
                obj._state.db = ALIAS
                batch.append(obj)
                if len(batch) >= 2000:
                    m._base_manager.using(ALIAS).bulk_create(batch)
                    n, batch = n + len(batch), []
            if batch:
                m._base_manager.using(ALIAS).bulk_create(batch)
                n += len(batch)
    with using():
        _clear_history()
    touch()
    log.info("practice plant reset: %s records copied from the live setup", n)
    return n


def _clear_history():
    from django.db import transaction

    from hmi.commands.settings import clear_records
    from plant.models import Machine
    with transaction.atomic():
        clear_records(keep_open_mos=True)
        Machine.objects.update(feed_type="demo")   # practice machines run on simulated readings


class PracticeMiddleware:
    """Sends a screen's requests to the practice database while its browser has the practice cookie."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.practice = False
        if request.COOKIES.get(COOKIE) != "1" or request.path.startswith(LIVE_PATHS) or not ready():
            return self.get_response(request)
        if request.path.startswith(SERVER_PATHS):
            from django.http import JsonResponse
            return JsonResponse({"ok": False, "error": "Not in the practice plant: go back to the live plant first."}, status=403)
        request.practice = True
        ensure_current()
        touch()
        with using():
            resp = self.get_response(request)
        if getattr(resp, "streaming", False):   # live updates (suite/thin.events) read the database while streaming
            resp.streaming_content = _streamed(resp.streaming_content)
        return resp


def _streamed(chunks):
    with using():
        yield from chunks


def tick(t, owner):
    """The ticker's minute for the practice machines (simulated readings), while practice is in use."""
    if not in_use():
        return
    from hmi import ticker
    ensure_current()
    with using():
        if ticker.claim_lease(owner, t):
            ticker.tick_machines(t, renew=lambda: ticker.claim_lease(owner), owner=owner)

