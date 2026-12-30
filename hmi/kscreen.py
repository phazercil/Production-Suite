"""What an Operator Kiosk screen shows, worked out on the server.

Everything a kiosk page used to decide in the browser lives here: which machine the screen is for, whether a
downtime reason or a QC check is due, the alarm list and menu badges, the banner, the run screen's numbers,
what is up next and whether it needs a changeover, part specs, and the changeover step list. Templates only
display what this returns; every button posts to hmi/kviews.py, which runs the plant rules in hmi/engine.py.
"""
import math
from datetime import timedelta
from urllib.parse import quote, urlencode

from django.db import models
from django.db.models import Q
from django.utils import timezone

from plant.models import MO, STAGES, Machine, Person, PlantSettings, part_key
from plant.util import Catalog, from_ms, local, ms, now, part_spec, shift_at
from suite.svg import count_chart, speed_chart

from . import integrations
from .engine import fmt_t, shift_stats
from .models import Downtime, LineState, MachineError, Notice, PpmReading, ShiftRun, Ticket

PAGES = [("controls", "Run screen"), ("schedule", "Schedule"), ("part-info", "Part Info"), ("instructions", "Instructions"), ("cameras", "Cameras"), ("qc-log", "QC Log"), ("downtime", "Downtime"), ("maintenance", "Maintenance"),
         ("status", "Status"), ("end-of-shift", "End of Shift"), None, ("team", "Team")]
def machinedata_is_belt(m):
    from .machinedata import is_belt
    return is_belt(m)


def unit_words(machine):
    """The chart's unit: the machine's speed unit (Maintenance › Machines), short (P/m) and in words (Pleats per minute)."""
    from plant import units
    k = units.unit(machine) if machine else "ppm"
    return {"unit": units.UNITS[k][1], "unit_name": units.UNITS[k][0]}


NAV_ICONS = {"controls": "gauge", "schedule": "calendar", "part-info": "draw", "instructions": "book", "cameras": "camera", "qc-log": "qc",
             "downtime": "down", "maintenance": "maint", "status": "status", "end-of-shift": "end", "team": "team"}   # the menu's icons
LOCKED_OUT = {"team", "admin"}           # not on a machine's own screen (/station/<machine>/)
ADMIN_PAGES = {"admin"}
STATE_PILL = {"running": ("ok", "Running"), "changeover": ("warn", "Changeover"), "stopped": ("bad", "Stopped")}
PHOTO_LIMIT = 6




def _error_parts(s):
    """The parts that fix the codes the machine shows now (Maintenance › Error log › a code's parts), never failing the screen."""
    try:
        from maintenance.errorlog import parts_now
        return parts_now(s.station, [e.code for e in s.current_errors()])
    except Exception:  # noqa: BLE001 - a screen never fails over this
        return []

def goal_bar(g):
    """The shift goal bar: filters made against the goal so far (hmi/filtergoal.py). None with no goal.
    pct is made ÷ goal, capped at 100; behind is the filters short, 0 when on or ahead of the goal."""
    if not g or not g.get("goal"):
        return None
    return {"made": g["made"], "goal": g["goal"], "behind": g.get("behind", 0), "pct": min(100.0, 100 * g["made"] / g["goal"])}

def hms(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"



def lockout_for(machine_name):
    """The maintenance request that has this machine locked out (Maintenance › Lock out), if any."""
    from .models import Ticket
    return Ticket.objects.filter(machine=machine_name, lockout_t__isnull=False, returned_t__isnull=True).order_by("-lockout_t").first()

class Screen:
    """One kiosk screen at one moment: the person logged in, the machine it is for, and what follows from them."""

    def __init__(self, request, me=None, lock="", sup=None):
        self.request = request
        self.t = now()
        self.me = me
        self.sup = sup   # a supervisor who has taken over this screen (Supervisor button)
        self.lock = lock
        self.st = PlantSettings.load()
        self.cfg = self.st.config
        self.settings = self.st.settings
        self.rules = self.cfg["rules"]
        self.lines = list(Machine.objects.filter(Machine.kiosk_q()).order_by("sort", "id"))
        self.active_lines = [m for m in self.lines if m.active]
        names = {m.name for m in self.lines}
        want = lock or request.session.get("station") or ""
        if want not in names:
            want = (self.active_lines or self.lines or [None])[0]
            want = want.name if want else ""
        self.station = want
        self.machine = next((m for m in self.lines if m.name == want), None)
        self.shift = ShiftRun.objects.filter(machine=self.machine, active=True).select_related("mo").first() if self.machine else None
        self.ls = LineState.objects.filter(machine=self.machine).first() if self.machine else None
        self.feed = (self.ls.feed if self.ls else {}) or {}
        self._cat = None
        self._specs = None

    @property
    def line_names(self):
        return [m.name for m in self.lines]

    # ------------------------------------------------------------ who
    @property
    def perms(self):
        """What the person on this screen may do (Admin › Permissions): S.perms.lists_edit in a template."""
        if not hasattr(self, "_perms"):
            from plant.perms import PermView
            self._perms = PermView(self.actor)
        return self._perms

    @property
    def actor(self):
        """Who this screen acts as: the supervisor during an override, otherwise the person logged in."""
        return self.sup or self.me

    def can(self, key):
        return bool(self.perms[key.replace(".", "_")])

    @property
    def is_lead(self):
        """Can open Admin and change the day-to-day lists."""
        return self.can("section.admin")

    @property
    def is_admin(self):
        """Holds Admin-level permissions (used for labels; each feature checks its own permission)."""
        return bool(self.me and self.me.role == "admin")

    @property
    def can_override(self):
        return self.can("downtime.reason")

    @property
    def shift_on(self):
        return bool(self.shift)

    @property
    def unattended(self):
        """The machine is being recorded during its shift with nobody logged in (hmi/engine.unattended)."""
        from .engine import unattended
        return unattended(self.shift)

    # ------------------------------------------------------------ parts
    def part(self, item):
        """The part's spec as this kiosk shows and checks it: its sizes as the filter leaves this machine's stage."""
        if self._specs is None:
            from plant import specs as on_file
            self._specs = on_file.dicts()
            self._cat = Catalog()
        p = part_spec(item or "", self._specs, self._cat, stage=self.machine.stage if self.machine else None)
        if p.get("stageMm"):   # said in words wherever this machine's screens show or check the sizes
            p["stageNote"] = (f"These sizes are {item} as it leaves {p['stageName']} (stage {p['stage']} of {len(p['stages'])}), "
                              "not the finished filter: what is added at a later stage isn't on it yet.")
        return p

    def fresh_part(self, item):
        """part(), after reading the asset database's latest for it (at most once a minute per part)."""
        from .engine import refresh_part
        if item:
            refresh_part(item)
            self._specs = None
        return self.part(item)

    def mo(self, pk):
        return MO.objects.filter(pk=pk).first() if pk else None

    @property
    def cur_mo(self):
        return self.shift.mo if self.shift and self.shift.mo_id else None

    def co_mo(self, key):
        co = (self.shift.co or {}) if self.shift else {}
        return self.mo(co.get(key))

    def current_item(self):
        """The part the screen is working on: the running MO, else the one being set up."""
        if self.cur_mo:
            return self.cur_mo.part
        nm = self.co_mo("newMo")
        return nm.part if nm else ""

    # ------------------------------------------------------------ the rules that drive prompts and badges
    def need_reason(self):
        """Stops still waiting for a reason on the operator screens: this line's current shift only, whoever is
        logged in. Earlier shifts' are on the Admin page (older_reasons)."""
        if not self.shift:
            return []
        return list(Downtime.objects.filter(reason__isnull=True, line=self.station, shift=self.shift).order_by("start_time"))

    def older_reasons(self):
        """Supervisor › Downtime reasons: every line's stops still without a reason from shifts that are over (or with
        no shift), the ones the operator screens no longer show."""
        from .models import ShiftRun
        live = ShiftRun.objects.filter(active=True).values("pk")
        return list(Downtime.objects.filter(reason__isnull=True).exclude(shift__in=live).order_by("line", "start_time"))

    def unexplained_mins(self):
        return sum(d.minutes or 0 for d in self.need_reason())

    def reason_due(self):
        nr = self.need_reason()
        return bool(nr) and sum(d.minutes or 0 for d in nr) >= (self.rules.get("reasonAfter") or 0)

    def reason_prompt(self):
        """Open the "Why did the line stop?" dialog by itself? Not while it was put off a few minutes ago."""
        if self.unattended:   # nobody on the log: the reasons wait for whoever fills them in later
            return False
        snooze = self.request.session.get("down_snooze", 0)
        return self.reason_due() and ms(self.t) > snooze

    def qc_recheck(self):
        """Disapproved checks on this line waiting for their re-check (one is due now)."""
        if not hasattr(self, "_recheck"):
            from . import qc
            self._recheck = qc.recheck_for(self.station) if self.shift_on else []
        return self._recheck

    def qc_due_at(self):
        from . import qc
        return qc.due_at(self.shift, self.settings, self.t, self.qc_recheck()) if self.shift_on else None

    def qc_due(self):
        d = self.qc_due_at()
        return d is not None and self.t >= d

    def qc_late(self):
        """Minutes a due QC check is past its allowance (Rules › QC late after); 0 if it isn't late."""
        from . import qc
        return qc.late_by(self.shift, self.settings, self.rules, self.t, self.qc_recheck()) if self.shift_on else 0

    def qc_next(self):
        if self.qc_recheck():
            return "Re-check due now"
        if not self.settings.get("autoQC"):
            return "Auto QC off"
        if not self.shift_on:
            return "—"
        d = self.qc_due_at()
        if d is None:
            return "When the machine runs"   # after a changeover
        left = (d - self.t).total_seconds() / 60
        m = int(round(abs(left)))
        return f"Overdue {m // 60}:{m % 60:02d}" if left <= 0 else f"in {m // 60}:{m % 60:02d}"

    def qc_pending(self):
        """Out-of-spec QC checks on this line waiting for a supervisor (approve, or disapprove and scrap)."""
        from .models import QCCheck
        return list(QCCheck.objects.filter(line=self.station, review="pending").order_by("-t")[:20]) if self.station else []

    def unread_notices(self):
        """Notices for this machine's operators that this machine's screen hasn't acknowledged, newest first."""
        if hasattr(self, "_notices"):
            return self._notices
        from .engine import OPERATOR_KINDS
        since = self.t - timedelta(days=3)
        qs = Notice.objects.filter(read=False, kind__in=OPERATOR_KINDS, t__gte=since).exclude(reads__line=self.station).order_by("-t")[:60]
        self._notices = [n for n in qs if not n.lines or self.station in n.lines][:30]
        return self._notices

    def line_tickets(self):
        """Maintenance requests for this screen's line only (requests from before tickets kept their line: by machine)."""
        return Ticket.objects.filter(Q(line=self.station) | Q(line="", machine=self.station))

    def open_tickets(self):
        return list(self.line_tickets().exclude(status="Closed").order_by("t"))

    def current_errors(self, line=None):
        """Errors still showing on a machine, plus alarm-log entries since its current stop began (or the last 10 min)."""
        line = line or self.station
        m = next((x for x in self.lines if x.name == line), None)
        from . import machinedata
        if not m or not ((m.error_src or {}).get("type") or machinedata.slot_fields(m).keys() & {"alarm", "alarmOn", "alarmText", "gap"}):
            return []
        sh = self.shift if line == self.station else ShiftRun.objects.filter(machine=m, active=True).first()
        since = (sh.stop_start - timedelta(minutes=2)) if sh and sh.stop_start else self.t - timedelta(minutes=10)
        from .machineerrors import HIDDEN, hide_off
        return list(hide_off(MachineError.objects.filter(line=line).exclude(source__in=HIDDEN)).filter(Q(end__isnull=True) | Q(end__gte=since)).order_by("-start")[:12])

    def wi_alerts(self):
        """Work instructions to point the operator to now (Quality › Work instructions): one on a timer that's due, and one
        that lists an error code the machine is showing (Maintenance does it: ask them)."""
        if not (self.shift_on and self.machine):
            return []
        from instructions.cmds import for_errors, timed_for
        part = self.shift.mo.part if self.shift and self.shift.mo else ""
        out = []
        for d in timed_for(self.machine, part, self.shift, self.t):
            out.append({"sev": "warn", "go": "instructions", "text": f"{d['x'].doc_no} {d['x'].title} is due (every {d['due']['every']} min). "
                        "Do it and tap Done on Instructions."})
        for h in for_errors(self.machine, part, [e.code for e in self.current_errors()]):
            x = h["x"]
            ask = x.kind == "maintenance" and (x.extra or {}).get("doer") == "request"
            out.append({"sev": "bad", "go": "instructions", "text": f"Error {', '.join(h['codes'])} on {self.station}: see {x.doc_no} {x.title}"
                        + (". Maintenance does it: request it on Instructions." if ask else ".")})
        return out

    def setup_problems(self):
        """The setup checks that don't match the filter now (worked out by the ticker), less the verified ones."""
        if not self.shift_on:
            return []
        from .setupchecks import to_show
        return to_show(self.station, self.feed.get("setup"))

    def recipe_mismatch(self):
        """The recipe the machine has loaded doesn't match the running MO's filter: words for the operator, or ""."""
        sh, rx = self.shift, str(self.feed.get("recipe") or "").strip()
        if not (self.shift_on and sh and sh.mo and rx and not sh.co):
            return ""
        from .recipes import recipe_for, recipe_ok
        part = sh.mo.part
        if recipe_ok(part, self.station, rx) is not False:
            return ""   # right, or nothing on file to compare it with
        want, _ = recipe_for(part, self.station)
        return (f"{self.station} has recipe {rx} loaded, but MO {sh.mo.floor_number} is for {part}"
                + (f" (recipe {want})" if want and want.upper() != part.upper() else "") + ". Check the recipe.")

    def inkjet(self):
        """This line's inkjet (if it's set up): its reading, and what doesn't match the running MO's filter yet."""
        if not hasattr(self, "_ink"):
            from . import inkjet
            cfg = self.cfg
            if not inkjet.configured(cfg, self.station):
                self._ink = None
            else:
                mo = self.shift.mo if self.shift else None
                self._ink = {"r": inkjet.read(self.station, cfg), "problems": inkjet.needs_check(self.station, cfg, mo) if self.shift else [],
                             "want": inkjet.expected(mo), "fields": dict(inkjet.FIELDS), "orient": inkjet.ORIENT}
        return self._ink

    def alarms(self):
        """Everything that needs someone's attention on this screen, most serious first."""
        from .snapshot import server_info
        a = []
        srv = server_info()
        if not srv["storeOk"]:
            a.append({"sev": "bad", "text": f"The server cannot save records: {srv['storeErr']}", "go": "admin", "href": "/admin/"})
        if self.shift_on and self.feed.get("type") and not self.feed.get("ok", True):
            a.append({"sev": "bad", "text": f"No machine data from {self.station}: {self.feed.get('err') or 'feed offline'}", "go": "status"})
        if self.shift_on and self.feed.get("error"):
            a.append({"sev": "warn", "text": f"{self.station} reports: {self.feed['error']}", "go": "downtime"})
        al = self.feed.get("alarm") or {}
        if al.get("since"):   # the line's alarm (hmi/alarms.py)
            what = f"{al['code']}: {al['text']}" if al.get("code") and al.get("text") else al.get("code") or al.get("text")
            a.append({"sev": "bad", "go": "downtime", "text": f"{self.station} is in alarm since {fmt_t(from_ms(al['since']))}: {what}"})
        b = self.feed.get("belt") or {}
        if b.get("warn"):   # a belt line's gap out of range, 5 filters or more in a row (hmi/belt.py)
            a.append({"sev": "bad", "go": "status", "text": f"Gap {b['gap']:g} mm is outside {b['min']:g}–{b['max']:g} mm for "
                      f"{b['outN']} filters in a row. Check the gap between filters."})
        if b.get("sizeOff"):
            a.append({"sev": "warn", "go": "status", "text": f"The recipe's filter size is {b['filterMm']:g} mm, but the belt measures about "
                      f"{b['measured']} mm per filter (less the gap). Check the filter size in the recipe."})
        rx = self.recipe_mismatch()
        if rx:
            a.append({"sev": "warn", "go": "status", "text": rx})
        for x in self.wi_alerts():   # work instructions due on their timer, or for an error the machine shows
            a.append(x)
        for x in self.setup_problems():   # Quality › Setup checks (hmi/setupchecks.py)
            a.append({"sev": "bad" if x["action"] == "verify" else "warn", "go": "status",
                      "text": f"Setup check: {x['words']}." + (" Check it and tap Verified." if x["action"] == "verify" else "")})
        ink = self.inkjet()
        if ink and ink["problems"]:
            a.append({"sev": "bad", "go": "status", "text": "Inkjet doesn't match the filter: "
                      + "; ".join(f"{x['what']} is {x['printed']}, the filter says {x['wanted']}" for x in ink["problems"]) + ". Check it and tap Verified."})
        if ink and ink["r"].get("fault"):
            a.append({"sev": "warn", "go": "status", "text": f"Inkjet fault: {ink['r']['fault']}"})
        if ink and (ink["r"].get("lowInk") or ink["r"].get("lowMakeup")):
            a.append({"sev": "warn", "go": "status", "text": "Inkjet " + " and ".join(w for w, on in (("ink", ink["r"].get("lowInk")), ("makeup", ink["r"].get("lowMakeup"))) if on) + " low"})
        if self.reason_due():
            n = len(self.need_reason())
            a.append({"sev": "bad", "text": f"{n} downtime {'entries need' if n > 1 else 'entry needs'} a reason", "go": "downtime"})
        if self.qc_due():
            late = self.qc_late()
            first = self.shift.qc_after_co
            rc = self.qc_recheck()
            a.append({"sev": "bad" if late or rc else "warn", "go": "qc", "modal": "qc",
                      "text": (f"QC re-check due: prove the issue from the failed check at {fmt_t(rc[0].t)} is corrected" if rc
                               else "QC check after the changeover" if first else f"QC check due (every {self.settings.get('qcEvery')} min)")
                      + (f" · {late} min late: a reason is needed" if late else "")})
        n = len(self.qc_pending())
        if n:
            a.append({"sev": "bad", "text": f"{n} QC check{'s' if n > 1 else ''} out of spec: a supervisor needs to approve or disapprove", "go": "qc-log"})
        for n in self.unread_notices():
            a.append({"sev": "warn", "text": n.text, "go": n.go or "schedule", "notice": n.id})
        from .models import QualityIssue
        for q in QualityIssue.objects.filter(line=self.station, reviewed_at__isnull=True, t__gte=self.t - timedelta(hours=12))[:5]:
            # Submit quality issue: on the line's screen until Quality reviews it (or for 12 hours)
            a.append({"sev": "warn", "text": f"Quality issue {fmt_t(q.t)}: {q.issue}{' · ' + q.feature if q.feature else ''} (sent to Quality)",
                      "go": "controls"})
        for tk in self.open_tickets():
            if tk.priority == "High":
                a.append({"sev": "bad", "text": f"Maintenance: {tk.machine} — {tk.type}", "go": "maintenance"})
        try:   # custom alarms from sensors (Admin › Sensors & alarms)
            from sensors.engine import kiosk_alarms
            for x in kiosk_alarms(self.station):
                a.append({"sev": x.severity if x.severity in ("bad", "warn") else "warn", "text": x.text + ("" if x.end is None else " (cleared)"),
                          "sensorAlarm": x.pk, "go": "status"})
        except Exception:  # noqa: BLE001 - the kiosk always draws
            pass
        order = {"bad": 0, "warn": 1}
        a.sort(key=lambda x: order.get(x["sev"], 2))
        return a

    # ------------------------------------------------------------ shell
    def nav(self, page):
        flags = {"schedule": "!" if any(n.kind in ("schedule", "break") for n in self.unread_notices()) else "", "downtime": len(self.need_reason()) if self.reason_due() else "",
                 "qc-log": "!" if self.qc_due() else "", "maintenance": len(self.open_tickets()) or ""}
        out = []
        for p in PAGES:
            if p is None:
                if not self.lock:
                    out.append(None)
                continue
            key, label = p
            if self.lock and key in LOCKED_OUT:
                continue
            f = flags.get(key, "")
            out.append({"key": key, "label": label, "icon": NAV_ICONS.get(key, "notes"), "on": key == page, "badge": f, "flag": key in ("schedule", "downtime", "qc-log") and bool(f),
                        "locked": key in ADMIN_PAGES and not self.is_lead})
        return out

    def stop_alerts(self):
        """Machines of the operator on this screen that have stopped and nobody has acknowledged here yet: the machine
        this screen is for, and any other machine the person logged in is running. Stops in planned time (breaks,
        lunch, start-up) and during a changeover don't pop up."""
        from .engine import planned_for_tick, unattended
        runs = []
        if self.shift and not unattended(self.shift):
            runs.append(self.shift)
        if self.me:
            runs += [r for r in ShiftRun.objects.filter(active=True, person=self.me).select_related("mo") if r.pk not in {x.pk for x in runs}]
        acked = set(self.request.session.get("stopAck") or [])
        out = []
        for sh in runs:
            if sh.state != "stopped" or not sh.stop_start:
                continue
            key = f"{sh.pk}:{ms(sh.stop_start)}"
            if key in acked or any(a < self.t <= b for a, b, _ in planned_for_tick(sh, self.t)):
                continue
            out.append({"key": key, "line": sh.line, "what": sh.stop_what if sh.stop_what and sh.stop_what != sh.line else "",
                        "since": sh.stop_start, "mins": max(1, round((self.t - sh.stop_start).total_seconds() / 60)),
                        "mo": sh.mo.number if sh.mo else ""})
        return out

    def notibar(self, all_=False):
        """The notification bar under the banner: the newest unread notice for this machine and how many more."""
        ns = self.unread_notices()
        now_brk = self.break_now()
        return {"top": ns[0] if ns else None, "more": max(0, len(ns) - 1), "all": ns if all_ else [], "brk": now_brk, "stops": self.stop_alerts(),
                "icon": {"schedule": "📅", "break": "☕", "maint": "🔧", "qc": "✔", "info": "ℹ"}}

    def break_now(self):
        """An extra break this machine is in right now, or the next one starting within 15 minutes."""
        from plant.util import extra_breaks
        if not self.machine:
            return None
        for w in extra_breaks(self.t - timedelta(hours=4), self.t + timedelta(minutes=15)):
            if w["e"] > self.t and (w["machines"] is None or self.machine.pk in w["machines"]):
                return {**w, "now": w["s"] <= self.t, "inMins": max(0, round((w["s"] - self.t).total_seconds() / 60))}
        return None

    def banner(self):
        parts = []
        lock = lockout_for(self.machine.name) if self.machine and not self.machine.active else None
        if lock:
            parts.append({"page": "maintenance", "pre": "LOCKED OUT by maintenance · ", "text": f"#{lock.pk} {lock.type}",
                          "post": f" ({lock.lockout_by}). Don't run it until it's returned to service."})
        if self.reason_due():
            n = len(self.need_reason())
            parts.append({"modal": "downPrompt", "text": f"{n} downtime {'entries need' if n > 1 else 'entry needs'} a reason"})
        if self.qc_due():
            parts.append({"modal": "qc", "text": "QC check", "post": " due"})
        try:
            from instructions.views import unread
            new = unread(self)
        except Exception:  # noqa: BLE001 - the banner never fails over this
            new = []
        if new:
            parts.append({"page": "instructions", "pre": "Work instruction" + ("s" if len(new) > 1 else "") + " to read · ",
                          "text": ", ".join(f"{d['x'].doc_no} rev {d['r'].rev}" for d in new[:3]) + ("…" if len(new) > 3 else ""),
                          "post": ": open Instructions and tap Read and understood."})
        try:
            from .pm import due_in_break
            brk = due_in_break(self.shift, self.t) if self.shift and self.shift_on else []
        except Exception:  # noqa: BLE001 - the banner never fails over this
            brk = []
        if brk:
            parts.append({"modal": "pmbreak", "pre": f"PM during {brk[0].at_break} · ", "text": ", ".join(t.title for t in brk[:3]) + ("…" if len(brk) > 3 else ""),
                          "post": ": tap to tick it off when it's done."})
        try:
            from .pull import due
            pull = due(self)
        except Exception:  # noqa: BLE001 - the banner never fails over this
            pull = None
        if pull:
            what = " and ".join(k for k in pull["kinds"])
            parts.append({"modal": "pull", "pre": f"Pull {what} · ", "text": f"MO {pull['m'].floor_number} ({pull['m'].part})",
                          "post": f": this MO finishes in about {pull['mins']} min."})
        sh = self.shift
        if sh and (sh.rx or {}).get("check") and sh.rx.get("off") and sh.mo_id and not sh.co:
            parts.append({"pre": "Wrong recipe · ", "text": f"{sh.rx.get('to')} is loaded", "page": "run",
                          "post": f": nothing counts for MO {sh.mo.floor_number} ({sh.mo.part}) until its recipe is loaded "
                                  f"({int(sh.rx.get('held') or 0):,} held so far)."})
        elif sh and (sh.rx or {}).get("off") and sh.mo_id and not sh.co:
            cut = from_ms(sh.rx["changed"])
            parts.append({"modal": "changeover", "pre": "Inkjet changed · " if sh.rx.get("ink") else "Recipe changed · ",
                          "text": f"{sh.rx.get('to')} since {local(cut).strftime('%H:%M')}",
                          "post": f": MO {sh.mo.number} ended then. End order and pick the next MO ({int(sh.rx.get('held') or 0):,} made for it so far)."})
        state = ("Changeover in progress" if sh.state == "changeover" else "Line stopped" if sh.state == "stopped" else "Running") if sh else "No shift running"
        w = shift_at(ms(self.t))
        from .snapshot import server_info
        srv = server_info()
        from .models import LineState
        q = LineState.objects.filter(machine=self.machine) if self.machine else LineState.objects.all()
        last = max((x for x in q.values_list("last_tick", flat=True) if x), default=None)   # the last machine data pull
        return {"pulled": ms(last) if last else None, "parts": parts, "state": state, "shiftName": w["name"] if w else "Off shift",
                "operator": (sh.user_name if sh and sh.user_name else (self.me.name if self.me else "")),
                "lineOp": bool(sh and sh.user_name and not self.unattended),
                "relief": sh.relief_for.name if sh and sh.relief_for_id and sh.relief_for else "",   # Tap In: who is being covered
                "storeOk": srv["storeOk"], "storeErr": srv["storeErr"], "demo": self.st.demo, "admin": self.is_lead, "sysadmin": self.is_admin,
                "choose": [m.name for m in self.active_lines] if not self.lock and len(self.active_lines) > 1 else []}

    # ------------------------------------------------------------ run screen
    def grafana_src(self, panel):
        g = self.settings.get("grafana") or {}
        if not (g.get("on") and g.get("url") and g.get("uid") and panel):
            return ""
        q = {"orgId": g.get("org") or 1, "panelId": panel, "from": str(ms(self.shift.start)) if self.shift else "now-12h", "to": "now",
             "refresh": g.get("refresh") or "10s", "theme": "dark"}
        if g.get("lineVar") and self.shift:
            q["var-" + g["lineVar"]] = self.shift.line
        return f"{g['url'].rstrip('/')}/d-solo/{quote(g['uid'], safe='')}/{quote(g.get('slug') or '_', safe='')}?{urlencode(q)}"

    def history(self, start=None, end=None):
        """Speed readings: this shift's, or (start, end) the machine's over that stretch, whatever log they were in,
        averaged into at most ~1,000 points."""
        if start and self.machine:
            rows = list(PpmReading.objects.filter(machine=self.machine, t__gte=start, t__lte=min(end, self.t)).order_by("t").values_list("t", "ppm"))
        elif self.shift:
            rows = list(PpmReading.objects.filter(shift=self.shift).order_by("t").values_list("t", "ppm")[:1500])
        else:
            return []
        if len(rows) <= 1000:
            return rows
        k = math.ceil(len(rows) / 1000)
        return [(rows[i][0], round(sum(v for _, v in rows[i:i + k]) / len(rows[i:i + k]))) for i in range(0, len(rows), k)]

    def chart_window(self):
        """The run screen's speed chart: an operator sees their whole shift plus the last half of the shift before it
        (half its length); a shift lead or admin sees the whole day. Returns start, end, marks, shade."""
        from datetime import datetime as _dt

        from . import engine
        if not self.machine:
            return None
        t = self.t
        if self.is_lead:
            day = timezone.make_aware(_dt.combine(timezone.localdate(t), _dt.min.time()))
            end, marks, x = day + timedelta(days=1), [], day
            for _ in range(12):   # each shift (and stretch with no shift) that starts in the day
                w = engine.machine_window(self.machine, x + timedelta(seconds=30))
                if w["s"] > day:
                    marks.append((w["s"], "No shift" if w.get("noShift") else w["name"]))
                if w["e"] >= end or w["e"] <= x:
                    break
                x = w["e"]
            return day, end, marks, None
        w = engine.log_window(self.shift, t) if self.shift else None
        if not w or not (w["s"] <= t <= w["e"]):
            w = engine.machine_window(self.machine, t)   # the shift going on now
        prev, x = None, w["s"]
        for _ in range(4):   # the shift before (skipping stretches with no shift)
            p = engine.machine_window(self.machine, x - timedelta(seconds=30))
            if not p.get("noShift") or p["s"] >= x:
                prev = p
                break
            x = p["s"]
        lead = (prev["e"] - prev["s"]) / 2 if prev and not prev.get("noShift") else timedelta(hours=4)
        start = w["s"] - lead
        marks = [(w["s"], w["name"])]
        if prev and not prev.get("noShift") and prev["e"] < w["s"]:
            marks.append((prev["e"], "No shift"))
        return start, w["e"], marks, (start, w["s"])

    def fgoal(self):
        """Filters made against the goal on the running log (hmi/filtergoal.py), worked out once per screen."""
        if not hasattr(self, "_fgoal"):
            from .filtergoal import filter_goal, has_goal
            sh = self.shift if self.shift_on else None
            self._fgoal = filter_goal(sh, self.t) if sh and has_goal(sh.machine) else None
        return self._fgoal

    def count_why(self):
        """Why the Filters made chart has nothing to show yet (shown in its place)."""
        from .filtergoal import has_goal, why_no_goal
        sh = self.shift
        return "" if self.fgoal() or not sh or not has_goal(sh.machine) else why_no_goal(sh)

    def count_chart(self):
        """The shift's filters made against the goal, minute by minute, under the speed chart on the same time axis."""
        g = self.fgoal()
        if not g or not g.get("series"):
            return None
        win = self.chart_window()
        if not win:
            return count_chart(g["series"], label=f"Filters made on {self.station}")
        start, end, marks, shade = win
        return count_chart(g["series"], start=start, end=end, now=self.t, marks=marks, shade=shade, label=f"Filters made on {self.station}, this shift",
                           rx=self.rx_marks(start, end, marks))

    def rx_marks(self, start, end, marks):
        """The charts' recipe lines: each recipe change, and the recipe running at each shift start in view."""
        from .recipes import recipe_marks
        starts = [t for t, _ in marks] + ([self.shift.start] if self.shift else [])
        return recipe_marks(self.station, start, min(end, self.t), starts=sorted(set(starts)))

    def speed_chart(self, empty="No readings yet"):
        win = self.chart_window()
        rated = self.machine.ppm if self.machine else 0
        if self.cur_mo and self.machine:   # the running filter's own speed on this line, when it has one
            from plant.util import own_speed, part_spec
            rated = own_speed(part_spec(self.cur_mo.part), self.station) or rated
        u = unit_words(self.machine)
        if not win:
            return speed_chart(self.history(), rated, empty=empty, label=f"Speed of {self.station}", **u)
        start, end, marks, shade = win
        return speed_chart(self.history(start, end), rated, empty=empty, start=start, end=end, now=self.t, marks=marks, shade=shade,
                           rx=self.rx_marks(start, end, marks),
                           label=f"Speed of {self.station}, {'today' if self.is_lead else 'this shift'}", **u)

    def up_next(self, line=None):
        """Open MOs planned for the line in order, and whether each one needs a changeover first."""
        line = line or self.station
        run = self.cur_mo if line == self.station else None
        from .stagework import queue
        mach = next((x for x in self.lines if x.name == line), None)
        qs = queue(mach, exclude=run.pk if run else None) if mach else MO.objects.none()   # its Stage 1 queue, or its stage's jobs
        prev = run.part if run else (self.co_mo("oldMo").part if self.shift and (self.shift.co or {}).get("oldMo") and self.co_mo("oldMo") else None)
        from plant.models import inkjet_only
        bases = PlantSettings.load().planner.get("inkjetBases") or []
        out = []
        for m in qs:
            out.append({"m": m, "co": prev is None or part_key(prev) != part_key(m.part), "ink": bool(prev) and inkjet_only(prev, m.part, bases),
                        "left": max(0, m.qty - (m.produced - m.scrap))})
            prev = m.part
        return out

    def next_short(self):
        """The next MO on the schedule when it runs on the same recipe as the one running (or just ended): its
        changeover is the short one. {"m", "recipe"}, or None."""
        if not self.shift or (self.shift.co or {}).get("newMo"):
            return None
        from .recipes import same_recipe
        nxt = self.up_next()
        prev = self.cur_mo or ((self.shift.co or {}).get("oldMo") and self.co_mo("oldMo"))
        if not nxt or not prev:
            return None
        rx = same_recipe(prev.part, nxt[0]["m"].part, self.station)
        return {"m": nxt[0]["m"], "recipe": rx} if rx and not nxt[0]["ink"] else None

    def eta(self):
        if not (self.shift and self.cur_mo and self.shift.state != "changeover"):
            return None
        from scheduler.engine import eta, load_world
        world = load_world()
        mo = world["mos"].get(self.cur_mo.pk)
        if not mo:
            return None
        left = max(0, self.cur_mo.qty - self.cur_mo.produced)
        fin = eta(self.machine, left, ms(self.t), world, Catalog().item_for(mo), mo)
        return fin

    def run_screen(self):
        sh, mo = self.shift, self.cur_mo
        hist = self.history()
        last_ppm = hist[-1][1] if hist else 0
        st = shift_stats(sh) if sh else {"mins": 0, "run": 0, "down": 0, "uptime": 100}
        nx = self.up_next()
        offer = Person.objects.filter(pk=int(sh.offer)).values_list("name", flat=True).first() if sh and sh.offer.isdigit() and self.unattended else None
        handoff = None
        if sh and self.unattended and sh.state == "changeover" and sh.co:
            from . import engine as _e
            h = sh.co.get("handoff") or {}
            new = self.mo(sh.co.get("newMo")) if sh.co.get("newMo") else None
            handoff = {"by": h.get("by") or "", "at": _e.fmt_t(from_ms(h["t"])) if h.get("t") else "", "note": h.get("note") or "",
                       "done": _e.co_counts(sh.co, sh.line)[1], "n": _e.co_counts(sh.co, sh.line)[0], "new": new}
        from .machineparams import for_filter
        mp_part = (self.co_mo("newMo").part if sh and (sh.co or {}).get("newMo") and self.co_mo("newMo") else mo.part if mo else "")
        out = {"filterSettings": for_filter(self.machine, mp_part, (self.feed or {}).get("mp")) if self.machine else None, "next_short": self.next_short(), "on": bool(sh), "unattended": self.unattended, "offerName": offer, "coHandoff": handoff, "sh": sh, "stats": st, "lastPpm": last_ppm, "unit": self.machine.speed_short if self.machine else "P/m", "next": nx[:4], "more": max(0, len(nx) - 4), "first": nx[0] if nx else None,
               "feedWarn": bool(sh and self.feed.get("t") and not self.feed.get("ok", True)), "feedErr": self.feed.get("err", ""),
               "recipe": self.feed.get("recipe", ""), "planAt": self.st.plan_at,
               "manual": bool(self.feed.get("ok") and self.feed.get("manual")), "cpm": self.feed.get("cpm") if self.feed.get("ok") else None,
               "belt": self.feed.get("belt") or None, "setup": self.setup_problems(), "inAlarm": bool((self.feed.get("alarm") or {}).get("since")),
               "grafana": self.grafana_src((self.settings.get("grafana") or {}).get("ppm")),
               "chart": self.speed_chart(empty="Waiting for the first reading…" if sh else "No readings yet"),
               "countChart": self.count_chart() if sh else None,
               "countWhy": self.count_why() if sh else "",
               "lostWords": (self.fgoal() or {}).get("lostWords", "") if sh else "",
               "goalHow": "set speed ÷ (filter + maximum gap)" if self.machine and machinedata_is_belt(self.machine) else
               "target speed ÷ (filter + gap)" if self.machine and self.machine.speed_unit == "mms" else "target speed ÷ pleats per filter",
               "unitName": unit_words(self.machine)["unit_name"],
               "chartDay": self.is_lead,
               "alert": self.reason_due() or bool(sh and sh.stop_start), "qcDue": self.qc_due(), "reasonDue": self.reason_due(),
               "ink": self.inkjet()}
        if sh:
            out["pill"] = STATE_PILL.get(sh.state, ("idle", sh.state.title()))
            co = sh.co or {}  # the changeover start is kept as milliseconds
            out["timerSince"] = (co.get("first") or co["start"]) if sh.state == "changeover" and co.get("start") else (ms(sh.mo_start) if mo and sh.mo_start else None)
        if mo:
            p = self.part(mo.part)
            from . import stagework
            mach = self.machine or sh.machine
            if stagework.is_stage(mach):   # an End Band / A&C / Glue Bead machine: its stage's progress on the order
                good, goal = stagework.made(mach, mo), stagework.total(mach, mo)
                out.update(stageName=dict(STAGES).get(mach.stage, ""), goal=goal)
            else:
                good, goal = max(0, mo.produced - mo.scrap), mo.qty
            from plant import units
            try:
                ov = float((sh.override or {}).get("pleats") or 0) or None
            except (TypeError, ValueError):
                ov = None
            per = units.per_part(self.machine or sh.machine, p, ov)   # speed-minutes per part (plant/units.py)
            from .engine import has_counter
            if self.machine and has_counter(self.machine):
                # a machine with a counter: parts per minute are what the counter added (last 5 minutes), not the speed
                last = list(PpmReading.objects.filter(shift=sh).order_by("-t").values_list("units", flat=True)[:5])
                rate = f"{sum(u or 0 for u in last) / len(last):.1f}" if last else "—"
            else:
                rate = f"{last_ppm / per:.1f}" if per else "—"
            out.update(mo=mo, p=p, good=good, goal=goal, pct=min(100, good / goal * 100) if goal else 0, rate=rate, eta=self.eta())
        out["fgoal"] = self.fgoal()   # filters made against the goal (e.g. 580 / 600); a stage machine's is its share of the order
        out["goalBar"] = goal_bar(out["fgoal"])
        from . import runinfo
        use_db = bool(self.settings.get("useDb"))
        from .engine import machine_params
        code = machine_params(self.machine)   # :line_code and each system's :tag_…
        if mo:
            out["tool"] = runinfo.tooling(mo.part, self.station, code, self.t, use_db)
            out["avg"] = runinfo.averages(mo.part, self.station, self.t)
            if out["avg"]:
                out["avg_rows"] = [(f"On {self.station}", out["avg"]["here"]), ("Any machine", out["avg"]["all"])]
        nco = self.next_changeover(nx)
        if nco:
            nco["tool"] = runinfo.tooling(nco["m"].part, self.station, code, self.t, use_db)
        out["nextCo"] = nco
        out["reports"] = runinfo.report_history(self.station, self.t)
        return out

    def next_changeover(self, nx):
        """The next MO on this line that needs a changeover, however far off it's planned: its tooling can be got ready."""
        return next(({**x, "n": i + 1, "unplanned": x["m"].plan_start is None} for i, x in enumerate(nx) if x["co"]), None)


def plan_label(t, ref):
    """When a planned run starts: "2:30 pm" today, "Tue 2:30 pm" this week, else "4/9 2:30 pm"."""
    from django.utils import timezone

    from suite.templatetags.suite import clock
    if not t:
        return ""
    lt, lr = timezone.localtime(t), timezone.localtime(ref)
    days = (lt.date() - lr.date()).days
    if days == 0:
        return clock(t)
    if 0 < days < 6:
        return f"{lt:%a} {clock(t)}"
    return f"{lt.month}/{lt.day} {clock(t)}"


def people_for_login(perm=""):
    """Who can log in for this: anyone, or the people who have permission `perm` (Admin › Permissions)."""
    from plant import perms
    qs = Person.objects.filter(active=True)
    return perms.who_can(perm, qs) if perm in perms.PERMS else list(qs)


# ------------------------------------------------------------------ the other operator pages
def _local_ms(t_ms):
    from datetime import datetime

    from django.utils import timezone
    return timezone.localtime(datetime.fromtimestamp(t_ms / 1000, timezone.get_current_timezone()))


def _dt_hm(hhmm):
    from datetime import datetime
    return datetime(2000, 1, 1, int(hhmm[:2]), int(hhmm[3:5]))


def schedule_page(s, view="timeline", status="OPEN", sort=None, week=0):
    """Schedule page, for this screen's line only: today's timeline (positions in pixels), the week's runs day by day,
    and the MO list of the week (what runs on the line this week, or next week with week=1)."""
    from datetime import date, timedelta as td

    from plant.util import is_lunch, shift_windows, sod_ms
    from suite.templatetags.suite import clock
    t_ms = ms(s.t)
    from plant.models import ExtraBreak
    from plant.util import local
    today = local(s.t).date()
    up = []
    for x in ExtraBreak.objects.filter(models.Q(until__gte=today) | models.Q(until__isnull=True, day__gte=today)).filter(cancelled_at__isnull=True).prefetch_related("machines")[:30]:
        from suite.templatetags.suite import clock
        up.append({"x": x, "lines": ", ".join(m.name for m in x.machines.all()) or "Every line",
                   "from": clock(_dt_hm(x.start)), "to": clock(_dt_hm(x.start) + timedelta(minutes=x.minutes))})
    out = {"view": view, "status": status, "sort": sort, "notices": s.unread_notices(), "extras": up}
    if view == "timeline":
        wins = shift_windows(sod_ms(t_ms))
        ds = wins[0]["s"] if wins else sod_ms(t_ms) + 360 * 60000
        de = max(w["e"] for w in wins) if wins else ds + 16 * 3600000
        # the board always shows now (with what is going on, a changeover included), even between shifts
        if t_ms < ds:
            ds = t_ms - t_ms % 1800000 - 3600000
        if t_ms > de - 1800000:
            de = t_ms + 2 * 3600000
        SLOT, SW, LW = 30 * 60000, 66, 190
        slots = max(1, -(-(de - ds) // SLOT))
        total, end = LW + slots * SW, ds + slots * SLOT

        def X(t):
            return LW + (t - ds) / SLOT * SW
        head = [{"x": X(ds + i * SLOT) - LW, "label": clock(_local_ms(ds + i * SLOT)).replace(" am", "").replace(" pm", "")} for i in range(slots)]
        days = [{"x": X(w["s"]) + 4, "label": w["name"] + ("" if i else f" · {_local_ms(ds).month}/{_local_ms(ds).day}/{_local_ms(ds).year}")}
                for i, w in enumerate(wins)]
        brks = [b for w in wins for b in w["brk"]]
        from plant.util import extra_breaks
        extras = extra_breaks(_local_ms(ds), _local_ms(end))
        lanes = []
        for m in ([s.machine] if s.machine else s.active_lines):
            blocks = []
            sh = ShiftRun.objects.filter(machine=m, active=True).select_related("mo").first()
            for b in line_blocks(s, m, sh, t_ms):
                if b["start"] >= end or b["end"] <= ds:
                    continue
                l0 = max(X(b["start"]), LW)
                w = max(30, min(X(b["end"]), total) - l0 - 4)
                blocks.append({**b, "left": round(l0), "width": round(w), "right": round(l0 + w), "more": b["end"] > end,
                               "hours": f"{(b['end'] - b['start']) / 3600000:.1f}", "from": clock(_local_ms(b["start"])), "to": clock(_local_ms(b["end"])),
                               "finish": plan_label(_local_ms(b["end"]), _local_ms(t_ms))})
            for i, b in enumerate(blocks):
                if b["kind"] == "co" and i + 1 < len(blocks):
                    b["eta"] = {"left": round(max(LW, X(blocks[i + 1]["start"]) - 110)), "at": blocks[i + 1]["from"]}
            runs = [b for b in blocks if b["kind"] == "mo"]
            lane_breaks = []
            for b in brks:
                lunch = is_lunch(b["name"])
                thru = lunch and b.get("sid") in (m.lunch_shifts or [])   # runs through lunch on this shift
                busy = any(r["start"] < b["e"] and r["end"] > b["s"] for r in runs)
                lane_breaks.append({"left": round(X(b["s"]) + 2), "width": round(max(24, X(b["e"]) - X(b["s"]) - 4)), "name": b["name"],
                                    "from": clock(_local_ms(b["s"])), "to": clock(_local_ms(b["e"])), "lunch": lunch, "thru": thru,
                                    "state": ("running" if busy else "relief cover") if thru else ("stopped" if lunch and busy else "")})
            for w in extras:
                if w["machines"] is not None and m.pk not in w["machines"]:
                    continue
                a, b2 = ms(w["s"]), ms(w["e"])
                lane_breaks.append({"left": round(X(a) + 2), "width": round(max(24, X(b2) - X(a) - 4)), "name": w["label"], "extra": True,
                                    "from": clock(w["s"]), "to": clock(w["e"]), "lunch": False, "thru": False, "state": f"{clock(w['s'])}"})
            lanes.append({"m": m, "blocks": blocks, "breaks": lane_breaks})
        out["gantt"] = {"total": total, "LW": LW, "SW": SW, "head": head, "days": days, "lanes": lanes,
                        "now": round(X(t_ms)) if ds < t_ms < end else None, "scrollTo": max(0, round(X(t_ms)) - 320) if ds < t_ms < end else 0}
    # the week (Monday to Sunday) on this line: each day's runs and changeovers, and the MOs in it
    from datetime import datetime as _dt

    from django.utils import timezone as _tz
    today = _local_ms(t_ms).date()
    monday = today - td(days=today.weekday()) + td(days=7 * week)
    wk0 = ms(_tz.make_aware(_dt.combine(monday, _dt.min.time())))
    wk1 = ms(_tz.make_aware(_dt.combine(monday + td(days=7), _dt.min.time())))
    m = s.machine
    sh = ShiftRun.objects.filter(machine=m, active=True).select_related("mo").first() if m else None
    blocks = [b for b in (line_blocks(s, m, sh, t_ms) if m else []) if b["start"] < wk1 and b["end"] > wk0]
    days = []
    for i in range(7):
        d = monday + td(days=i)
        d0 = ms(_tz.make_aware(_dt.combine(d, _dt.min.time())))
        d1 = d0 + 86_400_000
        items = []
        for b in blocks:
            if b["start"] < d1 and b["end"] > d0:
                items.append({**b, "from": clock(_local_ms(b["start"])) if b["start"] >= d0 else "cont.",
                              "to": clock(_local_ms(b["end"])) if b["end"] <= d1 else "next day"})
        days.append({"d": d, "today": d == today, "past": d < today, "items": items})
    out.update(week=week, weekDays=days, weekLabel=f"{monday:%b} {monday.day} – {(monday + td(days=6)):%b} {(monday + td(days=6)).day}",
               line=m.name if m else "", lineColor=m.color if m else "")
    ids = {b["m"].pk for b in blocks if b["kind"] == "mo"}
    if m:   # what ran on the line this week and has been closed since
        from .models import MoRun
        ran = set(MoRun.objects.filter(line=m.name, end_time__gt=_local_ms(wk0), start_time__lt=_local_ms(wk1)).values_list("mo", flat=True))
        ids |= set(MO.objects.filter(number__in=ran).values_list("pk", flat=True))
    base = MO.objects.select_related("line").filter(parent__isnull=True)   # an S2K order's stage MOs show with their order
    if m:
        base = base.filter(pk__in=ids)   # this line's MOs this week only
    rows = list(base if status == "ALL" else base.filter(status=status))
    keys = {"added": lambda m: m.added or date.min, "mo": lambda m: m.number, "due": lambda m: m.due or date.max, "qty": lambda m: m.qty,
            "item": lambda m: m.part, "produced": lambda m: m.produced,
            "scrap": lambda m: m.scrap, "final": lambda m: m.produced - m.scrap, "status": lambda m: m.status, "line": lambda m: m.line.name if m.line else ""}
    if sort and sort.lstrip("-") in keys:
        rows.sort(key=keys[sort.lstrip("-")], reverse=sort.startswith("-"))
    today = _local_ms(t_ms).date()
    out["rows"] = [{"m": m, "late": m.status == "OPEN" and m.due and m.due < today, "final": m.produced - m.scrap} for m in rows]
    starts = {b["m"].pk: b["start"] for b in reversed(blocks) if b["kind"] == "mo"}
    for r in out["rows"]:
        st = starts.get(r["m"].pk)
        r["when"] = plan_label(_local_ms(st), _local_ms(t_ms)) if st else ""
    if not sort:   # in run order
        out["rows"].sort(key=lambda r: starts.get(r["m"].pk, 0))
    out["cols"] = [("added", "Added to sheet"), ("mo", "MO No."), ("due", "Due date"), ("qty", "Make qty"), ("item", "Item"), ("produced", "Produced qty"), ("scrap", "Scrap qty"), ("final", "Final qty"), ("status", "Open/Close"), ("line", "Runs")]
    return out


def line_blocks(s, m, sh, t_ms):
    """A line's runs on the timeline: the running MO from its actual start to the live finish estimate, planned runs
    with their changeovers, and a changeover in progress (the MO being set up starts when it is due to finish)."""
    out = []
    eta_ms = None
    live = None
    if sh and sh.state == "changeover" and (sh.co or {}).get("start"):
        cs = sh.co["start"]
        new = MO.objects.filter(pk=sh.co.get("newMo")).first() if sh.co.get("newMo") else None
        allot = round((new.plan_co if new and new.plan_co else 0) or m.changeover_min or s.rules.get("coMins", 45))
        from .engine import co_minutes, from_ms
        took = co_minutes(sh, from_ms(cs), from_ms(t_ms))   # (scheduled breaks and lunch don't count)
        live = {"kind": "co", "live": True, "start": cs, "end": max(t_ms, cs + allot * 60000), "mins": allot, "took": took,
                "over": took > allot, "overBy": took - allot, "new": new}
        out.append(live)
    from scheduler.engine import compute, eta, load_world

    from .stagework import is_stage
    world = load_world()
    if sh and sh.mo and sh.state != "changeover":   # the running MO: from its real start to the live finish estimate
        wm = world["mos"].get(sh.mo_id)
        eta_ms = eta(m, max(0, sh.mo.qty - sh.mo.produced), t_ms, world, Catalog().item_for(wm), wm) if wm else None
        out.append({"kind": "mo", "m": sh.mo, "start": ms(sh.mo_start) or t_ms, "end": max(t_ms, eta_ms or ms(sh.mo.plan_end) or t_ms), "running": True})
    if not is_stage(m):   # (a later-stage machine's planned runs are its stage's jobs on the Scheduler board)
        # the planned runs as the Scheduler works them out now (from the running MO's live progress), so they line
        # up with each other. An MO in this line's queue that has no run on the board (step 2) is drawn from the
        # times stored on it when the queue was last written.
        sch = compute(world)
        from scheduler import conflicts   # the Scheduler's errors and warnings for each run, as its board shows them
        per = conflicts.by_run(world, sch)
        mos = {x.pk: x for x in MO.objects.filter(pk__in={sch["res"][k]["moId"] for k in sch["byM"].get(m.pk, [])}, status="OPEN")}
        for key in sch["byM"].get(m.pk, []):
            r = sch["res"][key]
            mo = mos.get(r["moId"])
            if not mo or r.get("rest") or r.get("running") or r.get("behind") or (sh and sh.mo_id == mo.pk and sh.state != "changeover"):
                continue
            if live and live["new"] and mo.pk == live["new"].pk:
                out.append({"kind": "mo", "m": mo, "start": live["end"], "end": live["end"] + max(r["end"] - r["runStart"], 60000), "running": False})
                continue
            if live and r["start"] < live["end"]:
                continue   # planned before the changeover now under way; the Scheduler moves it on its next pass
            if r["coMin"]:
                out.append({"kind": "co", "start": r["start"], "end": r["runStart"], "mins": round(r["coMin"])})
            iss = [x for x in per.get(key, []) if x["level"] != "info"]
            out.append({"kind": "mo", "m": mo, "start": r["runStart"], "end": r["end"], "running": False,
                        "level": conflicts.worst(iss), "why": " · ".join(f"{conflicts.LEVEL_NAME[x['level']]}: {x['text']}" for x in iss)})
        for mo in MO.objects.filter(line=m, status="OPEN", plan_start__isnull=False).exclude(pk__in=mos).order_by("seq"):
            if (sh and sh.mo_id == mo.pk) or (live and ms(mo.plan_start) < live["end"]):
                continue
            ps = ms(mo.plan_start)
            if mo.plan_co:
                out.append({"kind": "co", "start": ps, "end": ps + mo.plan_co * 60000, "mins": round(mo.plan_co)})
            out.append({"kind": "mo", "m": mo, "start": ps + (mo.plan_co or 0) * 60000, "end": ms(mo.plan_end), "running": False})
    out.sort(key=lambda b: b["start"])
    return out


def qc_log_page(s):
    from . import qc
    from .models import QCCheck
    items = qc.items_for(s.machine.stage if s.machine else "s1", s.cfg)
    since = s.t - timedelta(days=3)
    checks = list(QCCheck.objects.filter(line=s.station, t__gte=since).select_related("recheck").prefetch_related("rechecked").order_by("-t"))
    rows = []
    for q in checks:
        s.part(q.item)   # (loads the specs once for the page)
        p = {**qc.check_spec(q, s._specs, s._cat), "item": q.item}   # as it was judged: the stage kept with the check
        vals = q.values or {k: getattr(q, k) for k in ("len", "wid", "ph", "sbl", "sbr", "glue", "cut", "scrap")}
        fails = q.fails if q.values else qc.judge(items, vals, p)[1]   # checks saved before QC items were set per stage
        cells = [{"v": vals.get(it["key"]), "type": it["type"], "ok": it["key"] not in fails, "target": qc.target(it, p)} for it in items]
        rows.append({"q": q, "cells": cells})
    from .snapshot import autoqc_summary
    auto = autoqc_summary(s.t).get(s.station)
    if auto:
        auto["pct"] = round(100 * (auto["n"] - auto["fails"]) / auto["n"]) if auto["n"] else 100
    return {"items": items, "rows": rows, "fails": sum(1 for q in checks if not q.passed), "scrap": sum(q.scrap for q in checks), "next": s.qc_next(),
            "pending": sum(1 for q in checks if q.review == "pending"), "scrapped": sum(q.scrapped for q in checks), "recheck": s.qc_recheck(),
            "auto": auto, "autoQC": s.settings.get("autoQC"), "every": s.settings.get("qcEvery"), "late": s.rules.get("qcLate", 10)}


def downtime_page(s):
    from collections import Counter

    from .kviews import downtime_rows
    sh = s.shift
    mine = list(Downtime.objects.filter(shift=sh).order_by("start_time")) if sh else []
    older = []   # earlier shifts' stops still without a reason are on the Admin page (Downtime reasons)
    by = Counter()
    for d in mine:
        by[d.reason or "Not entered"] += d.minutes or 0
    top = (max(by.values()) if by else 0) or 1   # (stops of 0 minutes: no division by zero)
    rows = downtime_rows(s, mine)
    for i, x in enumerate(rows):
        x["letter"] = chr(65 + i % 26)
    stopped_mins = round((s.t - sh.stop_start).total_seconds() / 60) if sh and sh.stop_start else 0
    head = None
    if sh:
        st = shift_stats(sh)
        logged = sum(d.minutes or 0 for d in mine)
        head = {"run": st["run"], "down": logged + stopped_mins, "stops": len(mine) + (1 if sh.stop_start else 0), "uptime": st["uptime"],
                "since": sh.start}
    return {"head": head, "rows": rows, "older": downtime_rows(s, older), "byReason": [{"k": k, "v": v, "pct": v / top * 100} for k, v in by.most_common()],
            "stopped": sh.stop_start if sh else None, "stoppedMins": round((s.t - sh.stop_start).total_seconds() / 60) if sh and sh.stop_start else 0,
            "errorsNow": s.current_errors() if sh and sh.stop_start else [],
            "errorParts": _error_parts(s) if sh and sh.stop_start else []}


def maintenance_page(s, show="open"):
    """Maintenance requests with their repair notes: open and in progress, completed, or all of the last 30 days."""
    from django.db.models import Q

    from .models import TicketNote, TicketPhoto
    month = s.t - timedelta(days=30)
    qs = s.line_tickets()   # only this line's requests: other lines don't see them
    if show == "open":
        qs = qs.exclude(status="Closed")
    elif show == "done":
        qs = qs.filter(status="Closed", closed_at__gte=month)
    else:
        qs = qs.filter(Q(t__gte=month) | ~Q(status="Closed"))
    tickets = list(qs.order_by("-t")[:200])
    pics, notes = {}, {}
    for p in TicketPhoto.objects.filter(ticket__in=tickets).values("id", "ticket_id"):
        pics.setdefault(p["ticket_id"], []).append(p["id"])
    for n in TicketNote.objects.filter(ticket__in=tickets):
        notes.setdefault(n.ticket_id, []).append(n)
    week = s.t - timedelta(days=7)
    rows = []
    for t in tickets:
        took = round((t.updated - t.t).total_seconds() / 60) if t.status == "Closed" and t.updated else None
        rows.append({"t": t, "photos": pics.get(t.id, []), "notes": notes.get(t.id, []), "took": took,
                     "age": round((s.t - t.t).total_seconds() / 60)})
    if show == "open":
        order = {"High": 0, "Medium": 1, "Low": 2}
        rows.sort(key=lambda r: (order.get(r["t"].priority, 1), r["t"].t))
    return {"tickets": rows, "limit": PHOTO_LIMIT, "show": show,
            "counts": {"open": s.line_tickets().filter(status="Open").count(),
                       "work": s.line_tickets().filter(status__in=("Reviewed", "In progress", "Waiting on parts")).count(),
                       "done": s.line_tickets().filter(status="Closed", closed_at__gte=week).count()},
            "canWork": s.can("tickets.work")}


def status_page(s):
    g = s.settings.get("grafana") or {}
    gon = bool(g.get("on") and g.get("url") and g.get("uid"))
    cards = []
    for m in s.lines:
        sh = ShiftRun.objects.filter(machine=m, active=True).select_related("mo").first()
        ls = LineState.objects.filter(machine=m).first()
        f = (ls.feed if ls else {}) or {}
        last = PpmReading.objects.filter(shift=sh).order_by("-t").values_list("ppm", flat=True).first() if sh else None
        from .stagework import queue
        nxt = next(iter(queue(m, exclude=sh.mo_id if sh and sh.mo_id else None)), None)
        pill = (("bad", "Out of service") if not m.active else ("idle", "Idle")) if not sh else STATE_PILL.get(sh.state, ("idle", sh.state))
        cards.append({"m": m, "sh": sh, "f": f, "pill": pill, "ppm": last or 0, "stats": shift_stats(sh) if sh else None, "next": nxt,
                      "errs": s.current_errors(m.name) if (m.error_src or {}).get("type") else None,
                      "errLog": (ls.err_state or {}) if ls else {}, "uptimeSrc": (m.uptime_src or {}).get("type"),
                      "feedLabel": dict(FEED_LABELS).get(m.feed_type, "—")})
    try:   # live values of the machines' own sensors (Admin › Sensors & alarms › Show on the kiosk)
        from sensors.models import Sensor
        sens = {}
        for x in Sensor.objects.filter(enabled=True, show_kiosk=True).exclude(machine=""):
            sens.setdefault(x.machine, []).append(x)
        for c in cards:
            c["sensors"] = sens.get(c["m"].name, [])
    except Exception:  # noqa: BLE001 - the kiosk always draws
        pass
    panels = [(t, s.grafana_src(p)) for t, p in (("Pleater speed", g.get("ppm")), ("Uptime", g.get("uptime")), ("Count", g.get("count"))) if p] if gon else []
    from .snapshot import server_info
    return {"cards": cards, "grafana": g if gon else None, "panels": panels, "dash": f"{g.get('url', '').rstrip('/')}/d/{g.get('uid', '')}" if gon else "",
            "chart": s.speed_chart(), "srv": server_info()}


FEED_LABELS = [("demo", "Demo replay"), ("http", "Read from URL"), ("push", "Pushed to the server"), ("influx", "InfluxDB query"),
               ("db", "Database table"), ("none", "Not connected")]


def first_start(sh, breaks=()):
    """When the line first ran in this shift against the shift's scheduled start (Plant Calendar, as worked that day):
    {"t", "sched", "late" (minutes, negative = early), "words"}, or None when it hasn't run or the time isn't a
    scheduled shift. Already running at the start: when that run began (an early start). With a start-up at the top
    of the shift, also how it stood against the end of start-up."""
    from plant.util import shift_at
    w = shift_at(ms(sh.start))
    if not w:
        return None
    sched = from_ms(w["s"])
    first = PpmReading.objects.filter(shift=sh, run=True).order_by("t").values_list("t", flat=True).first()
    if not first:
        return None
    t = first - timedelta(minutes=1)   # a reading covers the minute before it
    if t <= max(sched, sh.start):   # running as the shift began: when did that run start?
        stop = (PpmReading.objects.filter(line=sh.line, run=False, t__lte=sched, t__gt=sched - timedelta(hours=3))
                .order_by("-t").values_list("t", flat=True).first())
        ran = PpmReading.objects.filter(line=sh.line, run=True, t__lte=sched, t__gt=stop or sched - timedelta(hours=3)).order_by("t").values_list("t", flat=True).first()
        t = (ran - timedelta(minutes=1)) if ran else sched
    late = round((t - sched).total_seconds() / 60)
    words = ("on time" if late == 0 else f"{late} min late" if late > 0 else f"{-late} min early") + f" against the {fmt_t(sched)} start"
    su = next((b for b in breaks if b["label"].lower().startswith("start") and b["s"] <= sched + timedelta(minutes=1)), None)
    if su and late > 0:
        after = round((t - su["e"]).total_seconds() / 60)
        words += f" ({after} min after start-up ended at {fmt_t(su['e'])})" if after > 0 else f" (within start-up, which ends at {fmt_t(su['e'])})"
    return {"t": t, "sched": sched, "late": late, "words": words}


def shift_report(s):
    """The End of Shift report for this screen's current (or last) shift run."""
    sh = s.shift or ShiftRun.objects.filter(machine=s.machine).order_by("-start").first() if s.machine else None
    if not sh:
        return None
    return report_for(sh, need_reason=len(s.need_reason()))


def report_for(sh, need_reason=0):
    """The End of Shift report of any log (the kiosk's, or a past one opened from Supervisor › History)."""
    from collections import Counter

    from .models import MoRun, QCCheck, RollTag, ShiftNote, TicketPhoto
    downs = list(Downtime.objects.filter(shift=sh).order_by("start_time"))
    qc = list(QCCheck.objects.filter(shift=sh))
    rolls = list(RollTag.objects.filter(shift=sh).order_by("t"))
    from .models import RollTagPhoto
    rpics = list(RollTagPhoto.objects.filter(shift=sh).exclude(kind="").defer("data", "thumb").order_by("t", "what"))
    tickets = list(Ticket.objects.filter(shift=sh).order_by("t"))
    npics = {}
    for p in TicketPhoto.objects.filter(ticket__in=tickets).values("ticket_id"):
        npics[p["ticket_id"]] = npics.get(p["ticket_id"], 0) + 1
    notes = list(ShiftNote.objects.filter(shift=sh).order_by("t"))
    mos = [{"id": r.pk, "mo": r.mo, "item": r.item, "qty": r.qty, "scrap": r.scrap, "rolls": r.rolls, "start": r.start_time, "end": r.end_time}
           for r in MoRun.objects.filter(shift=sh).order_by("start_time")]
    if sh.active and sh.mo_id:
        mos.append({"mo": sh.mo.number, "item": sh.mo.part, "qty": sh.mo_count, "scrap": 0, "start": sh.mo_start, "end": None})
    from plant.mofamily import shown   # the S2K MO of this machine's stage (1MG…), the one to post against; records keep the order's
    stage, known = sh.machine.stage if sh.machine else "s1", {}
    for m in mos:
        m["mo"], m["item"] = shown(m["mo"], m["item"], stage, known)
    for x in (*downs, *qc, *rolls):   # (only as shown: none of these is saved from here)
        x.mo = shown(x.mo, "", stage, known)[0]
    by = Counter()
    for d in downs:
        by[d.reason or "Not entered"] += d.minutes or 0
    top = (max(by.values()) if by else 0) or 1   # (stops of 0 minutes: no division by zero)
    st = shift_stats(sh)
    person = Person.objects.filter(pk=sh.person_id).first() if sh.person_id else None
    from .models import ChangeoverPiece
    ids = list(ChangeoverPiece.objects.filter(shift=sh).values_list("co_id", flat=True).distinct())
    cos = []
    for cid in ids:   # every changeover this shift worked on, with each person's and shift's part of it
        ps = list(ChangeoverPiece.objects.filter(co_id=cid).order_by("start"))
        cos.append({"new": shown(ps[-1].new_mo, "", stage, known)[0], "old": shown(ps[0].old_mo, "", stage, known)[0], "mins": sum(x.minutes for x in ps), "pieces": ps,
                    "finished": any(x.ended == "finished" for x in ps)})
    # every planned stretch in the shift: the shift's own lunch and breaks, start-up, and breaks added from Schedule a break
    from plant.util import extra_breaks
    from .engine import planned_windows
    end_t = sh.end or now()
    added = [w for w in extra_breaks(sh.start, end_t) if w["machines"] is None or sh.machine_id in w["machines"]]
    breaks = []
    for a0, b0, kind in planned_windows(sh, kinds=True):
        if kind == "No shift scheduled" or b0 <= sh.start or a0 >= end_t:
            continue
        x = next((w for w in added if w["label"] == kind and w["s"] < b0 and w["e"] > a0), None)
        a0, b0 = max(a0, sh.start), min(b0, end_t)
        breaks.append({"label": kind, "s": a0, "e": b0, "mins": round((b0 - a0).total_seconds() / 60),
                       "src": f"Scheduled by {x['by']}" if x and x.get("by") else "Scheduled" if x else "Shift schedule"})
    started = first_start(sh, breaks)
    r = {"started": started, "rollPicSets": [("Roll started with", [x for x in rpics if x.kind == "start"]),
                         ("Roll left for the next shift", [x for x in rpics if x.kind == "end"])],
         "sh": sh, "who": person.name if person else sh.user_name, "st": st, "changeovers": cos, "breaks": breaks, "qc": len(qc), "qcFail": sum(1 for q in qc if not q.passed),
         "scrap": sum(q.scrap for q in qc) + sum(m["scrap"] or 0 for m in mos), "rolls": rolls, "mos": mos,
         "byReason": [{"k": k, "v": v, "pct": v / top * 100} for k, v in by.most_common()],
         "tickets": [{"t": t, "pics": npics.get(t.id, 0)} for t in tickets], "notes": notes, "needReason": need_reason, "downs": downs, "qcList": sorted(qc, key=lambda q: q.t)}
    from suite.templatetags.suite import clock, day
    L = [f"END OF SHIFT — {sh.line} — {day(sh.start)}", f"Operator: {r['who']}",
         f"Time: {clock(sh.start)} – {'running' if sh.active else clock(sh.end)}",
         f"Units: {sh.count}  Uptime: {st['uptime']}%  Downtime: {st['down']} min  Scrap: {r['scrap']}",
         *([f"First running: {clock(started['t'])}, {started['words']}"] if started else []), "", "MOs:"]
    L += [f"  {m['mo']} {m['item']}: {m['qty']}" for m in mos]
    L += ["Downtime:"] + [f"  {x['k']}: {x['v']} min" for x in r["byReason"]]
    L += [f"QC: {r['qc']} checks, {r['qcFail']} fail", "Rolls:"] + [f"  {x.roll} {x.material} lot {x.lot}" for x in rolls]
    if sh.issues:
        L.append("Start-of-shift issue: " + sh.issues)
    if sh.end_roll:
        L.append("Roll left off on: " + sh.end_roll)
    if sh.end_issues:
        L.append("End-of-shift issues or notes: " + sh.end_issues)
    L += [f"Ticket: {x['t'].machine} {x['t'].type} ({x['t'].status})" for x in r["tickets"]]
    L += [f"Note {clock(n.t)}: {n.text}" for n in notes]
    r["text"] = "\n".join(L)
    return r


def team_page(s, show_inactive=False):
    people = list(Person.objects.prefetch_related("trained").order_by("name"))
    lines = s.active_lines
    rows = []
    for u in people:
        if not show_inactive and not u.active:
            continue
        tr = {m.name for m in u.trained.all()}
        rows.append({"u": u, "trained": [(m.name, m.name in tr) for m in lines], "you": bool(s.me and u.id == s.me.id),
                     # a shift lead manages everyone but Admins; an Admin manages everyone
                     "edit": s.can("team.manage") and (u.role != "admin" or s.can("permissions.manage"))})
    act = [u for u in people if u.active]
    return {"rows": rows, "lines": lines, "inactive": sum(1 for u in people if not u.active), "showInactive": show_inactive,
            "needPin": sum(1 for u in act if not u.pin), "untrained": sum(1 for u in act if not u.trained.exists()),
            "paycom": s.settings.get("paycom") or {}, "paycomReady": integrations.paycom_ready()}


def part_info(s, want=""):
    """Part Info: a part's drawing and its dimensions, each with the tolerance QC checks use and the smallest and
    largest it may measure. The running MO's part (or the one being set up), else the one asked for, with the next
    parts on this line's schedule to switch to."""
    from . import qc
    cur = s.current_item()
    from .stagework import queue as line_queue
    queue = [m for m in line_queue(s.machine) if m.part][:6] if s.machine else []
    item = (want or "").strip().upper()[:40] or cur or (queue[0].part if queue else "")
    if not item:
        return {"item": "", "cur": cur, "queue": queue}
    p = s.fresh_part(item)
    tols = qc.plant_tols(s.cfg)
    dims = []
    for k, label in qc.TOL_SPECS:
        t = p.get(k)
        if t is None:
            continue
        under, over = qc.tol_for(k, p, tols)
        dims.append({"label": label, "v": t, "tol": qc.fmt_tol(k, p, tols), "lo": round(t - under, 4), "hi": round(t + over, 4),
                     "plant": k in tols})
    tol_txt = {k: qc.fmt_tol(k, p, tols) for k in ("len", "wid")}
    tol_txt["other"] = qc.fmt_tol("ph", p, tols)
    choices = []
    for x in ([cur] if cur else []) + [m.part for m in queue]:
        if x and x not in choices:
            choices.append(x)
    fv, sheet = filter_sheet(item)
    from .machineparams import for_filter
    settings = for_filter(s.machine, item, (s.feed or {}).get("mp") if item == cur else None) if s.machine else None
    return {"item": item, "cur": cur, "p": p, "dims": dims, "tolTxt": tol_txt, "choices": choices, "fv": fv, "sheet": sheet, "settings": settings,
            "mos": [m for m in queue if m.part == item][:3], "pleat_xs": [70 + i * 14 for i in range(16)]}


def filter_sheet(part):
    """(in the 3D library?, [{group, rows: [(name, value)]}]): the filter's information sheet and other values from the
    3D viewer's library, as the library groups them, without the features it doesn't have. Its size and tolerance limits are left out (Dimensions shows
    those); values the library still flags for review aren't shown."""
    try:
        from instructions import formula
        from quality import viewer
        x = viewer.find(part)
        if not x:
            return False, []
        vals, off = formula.values_for(part), viewer.feature_state(x)[1]
    except Exception:   # noqa: BLE001 - the library is optional on this page
        return False, []
    groups = {}
    for v in formula.variables():
        g = v["group"].replace("3D viewer · ", "")
        if g in ("Filter size", "Tolerances as numbers"):
            continue
        got = vals.get(formula._norm(v["name"]))
        if got is None or got == "" or v.get("path") in off:   # (a feature this filter doesn't have isn't listed, not even as No)
            continue
        shown = ("Yes" if got else "No") if v["type"] == "yes/no" else formula.fmt(got) if isinstance(got, (int, float)) else str(got)
        groups.setdefault(g, []).append((v["name"].replace("Info sheet · ", ""), shown))
    return True, [{"group": g, "rows": rows} for g, rows in groups.items()]
