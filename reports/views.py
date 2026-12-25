from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from hmi.views import current_person
from plant.api import json_api
from plant.models import PlantSettings

from . import engine, grafana


KEEP_LAST = 300
_last = {}   # {who may see what, scope, period: the report as last worked out}, with the time in its "asOf"


@ensure_csrf_cookie
def board(request):
    return render(request, "reports/board.html", {"mode": "reports"})


def _lead(request):
    me, _ = current_person(request)
    from plant import perms
    return perms.can(me, "costs.view")


def _ops(request):
    """May see each operator's numbers (Reports › Break down by: Operator)."""
    me, _ = current_person(request)
    from plant import perms
    return perms.can(me, "reports.operators")


@json_api
@require_GET
def report(request):
    today = timezone.localdate()
    scope = request.GET.get("scope") or "plant"
    period = request.GET.get("period") or f"month:{today.year}-{today.month:02d}"
    ops = _ops(request)
    by = "operator" if ops and request.GET.get("by") == "operator" else None
    who = request.GET.get("who") if ops and request.GET.get("who") not in (None, "") else None
    from plant import practice
    key = (practice.on(), _lead(request), ops, scope, period, by, who)   # (what someone may see is part of it)
    if request.GET.get("last"):   # the figures as last worked out, to show while the new ones are being worked out
        return JsonResponse(_last.get(key) or {"ok": True, "none": True})
    try:
        data = engine.report(scope, period, lead=_lead(request), by=by, who=who)
    except engine.BadPeriod as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)
    g = PlantSettings.load().settings.get("grafana") or {}
    data["grafana"] = {"ready": grafana.ready(), "panels": g.get("report") or [], "lineVar": g.get("lineVar") or "line"}
    data["lead"] = _lead(request)
    data["ops"] = ops
    t = timezone.localtime()   # when these figures were worked out (they change every minute while lines run)
    data["asOf"] = f"{t:%a} {t.month}/{t.day}/{t:%Y} {t.hour % 12 or 12}:{t:%M} {'am' if t.hour < 12 else 'pm'}"
    if len(_last) >= KEEP_LAST:
        _last.clear()
    _last[key] = {"ok": True, **data}
    return JsonResponse(_last[key])


@json_api
@require_GET
def grafana_panels(request):
    if not _lead(request):
        return JsonResponse({"ok": False, "login": True, "error": "Log in as a shift lead to choose Grafana panels."}, status=403)
    try:
        return JsonResponse({"ok": True, "panels": [{"id": p["id"], "title": p["title"], "type": p["type"]} for p in grafana.panels()]})
    except grafana.GrafanaError as e:
        return JsonResponse({"ok": False, "error": str(e)})


@json_api
@require_GET
def grafana_data(request):
    """The chosen Grafana panels' data for the report's period, for one line (or the whole plant)."""
    g = PlantSettings.load().settings.get("grafana") or {}
    chosen = [int(x) for x in (g.get("report") or []) if str(x).isdigit()]
    if not chosen:
        return JsonResponse({"ok": True, "panels": []})
    try:
        per = engine.parse_period(request.GET.get("period") or "")
        sc = engine.parse_scope(request.GET.get("scope") or "plant")
    except engine.BadPeriod as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)
    variables = {g.get("lineVar") or "line": sc.get("line") or "All"}
    try:
        ps = {p["id"]: p for p in grafana.panels()}
    except grafana.GrafanaError as e:
        return JsonResponse({"ok": False, "error": str(e)})
    out = []
    for pid in chosen:
        p = ps.get(pid)
        if not p:
            out.append({"id": pid, "title": f"Panel {pid}", "error": "This panel is no longer on the dashboard."})
            continue
        try:
            out.append({"id": pid, "title": p["title"], "series": grafana.panel_data(p, per["start"].timestamp() * 1000,
                                                                                         min(per["end"], timezone.now()).timestamp() * 1000, variables)})
        except grafana.GrafanaError as e:
            out.append({"id": pid, "title": p["title"], "error": str(e)})
    return JsonResponse({"ok": True, "panels": out})
