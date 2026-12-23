"""Line Display: one line's screen for the operators at the machine, by link like the Live Production Board
(/display/<line>/, view only with ?view=1). It shows the filter being run: its 3D model (or drawing), the tooling, the
MO and the dimensions. It changes over by itself: as soon as a changeover picks the next MO, the screen shows that
filter, so the setup can be done from it. Built on the server; the page re-loads it when the plant changes."""
from urllib.parse import quote

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.http import require_GET

from plant.util import ms, now

from . import screen


def _machine(line):
    m = screen.machine_named(line)
    if not m:
        raise Http404("No pleating line by that name")
    return m


def build(request, m):
    """What the screen shows for machine m: the MO the line is set up for (the next MO while a changeover is under
    way, else the running one, else the first one queued) and that filter's model, tooling and dimensions. With no MO
    at all, the filter the recipe loaded in the machine is for (hmi/recipes.py)."""
    from hmi import runinfo
    from hmi.engine import machine_params
    from hmi.kscreen import Screen, part_info
    from hmi.recipes import part_for_recipe
    from hmi.stagework import queue
    s = Screen(request, lock=m.name)
    sh = s.shift
    nxt = s.co_mo("newMo")
    changing = bool(sh and sh.state == "changeover")
    queued = [x for x in queue(m) if x.part][:3]
    mo = nxt if changing and nxt else s.cur_mo
    state = ("changeover" if changing else sh.state if sh else "idle")
    if not mo and not changing and queued:
        mo, state = queued[0], "next"
    out = {"line": m.name, "state": state, "pill": {"running": ("ok", "RUNNING"), "stopped": ("bad", "STOPPED"),
                                                     "changeover": ("warn", "CHANGEOVER"), "next": ("idle", "UP NEXT"),
                                                     "idle": ("idle", "IDLE")}.get(state, ("idle", state.upper())),
           "coTo": bool(changing and nxt), "mo": None, "upNext": [x for x in queued if not mo or x.pk != mo.pk][:2], "t": s.t}
    if changing and not nxt:
        out["note"] = "Changeover under way: the screen shows the next filter as soon as its MO is picked."
    if not mo and not changing:   # no MO running or queued: the filter the recipe loaded in the machine is for
        rx = str(s.feed.get("recipe") or "").strip()
        part, how = part_for_recipe(rx, m.name) if rx else ("", "")
        if part:
            out.update(state="recipe", pill=("idle", "FROM RECIPE"), recipe={"rx": rx, "part": part, "how": how},
                       P=part_info(s, part), tool=runinfo.tooling(part, m.name, machine_params(m), s.t, bool(s.settings.get("useDb"))))
            out["mo"] = {"part": part}
        elif how == "shared":
            from plant import specs as on_file
            names = ", ".join(on_file.label(x) + (f" ({mt})" if (mt := str(((x.data or {}).get("info") or {}).get("mtype") or "").strip()) else "")
                              for x in on_file.shared(rx))
            out["note"] = (f"No MO is scheduled. {m.name} has recipe {rx} loaded, which is the base number of more than one filter: {names}. "
                           f"Schedule or scan the MO and this screen shows the right one.")
        elif rx:
            out["note"] = f"No MO is scheduled. {m.name} has recipe {rx} loaded, which isn't matched to a filter yet."
        return out
    if not mo:
        return out
    good = max(0, mo.produced - mo.scrap)
    out["mo"] = {"number": mo.floor_number, "part": mo.part, "qty": mo.qty, "good": good, "left": max(0, mo.qty - good),
                 "pct": min(100, round(good / mo.qty * 100)) if mo.qty else 0, "due": mo.due, "hot": mo.hot}
    out["P"] = part_info(s, mo.part)
    out["tool"] = runinfo.tooling(mo.part, m.name, machine_params(m), s.t, bool(s.settings.get("useDb")))
    return out


def _ctx(request, m):
    view = request.GET.get("view", "") in ("1", "only", "true")
    return {"D": build(request, m), "view": view, "q": "view=1" if view else ""}


@require_GET
def page(request, line):
    m = _machine(line)
    ctx = {**_ctx(request, m), "mode": "data", "thin": True, "now_ms": ms(now()),
           "share": request.build_absolute_uri(f"/display/{quote(m.name)}/?view=1")}
    if ctx["view"]:
        ctx["kiosk_lock"] = True   # no menu bar
    return render(request, "datakiosk/display.html", ctx)


@require_GET
def region(request, line):
    return render(request, "datakiosk/_display.html", _ctx(request, _machine(line)))
