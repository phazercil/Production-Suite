"""Stops and machine error codes attached to a maintenance request (kiosk: Call maintenance).

The operator ticks which of this shift's stops on the line the request is about; the stop going on now is ticked to
start. Each ticked stop is linked to the request (Downtime.ticket); the stop going on now is linked when the line
runs again (Ticket.stop_from, its start). The error codes the machine showed during the ticked stops, or is showing
now, are kept on the request (Ticket.codes).

A linked stop with no reason yet gets one: the request's type when that's one of the downtime reasons (Admin), else
"Maintenance" when that is one; a reason already given is kept."""
from .engine import config


def stops_for(sh):
    """This shift's stops on the line, newest first, for the Call maintenance window: [{"d", "codes", "free"}]; free:
    not attached to another request."""
    from .models import Downtime
    if not sh:
        return []
    out = []
    for d in Downtime.objects.filter(shift=sh).order_by("-start_time")[:30]:
        out.append({"d": d, "codes": codes_between(sh.line, d.start_time, d.end_time), "free": d.ticket_id is None})
    return out


def codes_between(line, a, b):
    """The machine error codes that showed on the line at some time between a and b (codes switched off left out)."""
    from .machineerrors import HIDDEN, hide_off
    from .models import MachineError
    from django.db.models import Q
    qs = hide_off(MachineError.objects.filter(line=line, start__lt=b).filter(Q(end__isnull=True) | Q(end__gt=a)).exclude(code="").exclude(source__in=HIDDEN))
    return list(dict.fromkeys(qs.order_by("start").values_list("code", flat=True)))


def reason_for(t):
    """The downtime reason a linked stop with none gets (see the module's docstring), or None."""
    reasons = config().get("reasons") or []
    if t.type in reasons:
        return t.type
    return "Maintenance" if "Maintenance" in reasons else None


def attach(t, stops):
    """Link these stops to the request, giving the ones with no reason one. Returns how many were linked."""
    why = reason_for(t)
    n = 0
    for d in stops:
        d.ticket = t
        fields = ["ticket"]
        if not d.reason and why:
            d.reason = why
            fields.append("reason")
        d.save(update_fields=fields)
        n += 1
    return n


def stop_ended(sh, start):
    """The stop that began at `start` has been logged: link its downtime to the requests sent while it was going on."""
    from .models import Downtime, Ticket
    for t in Ticket.objects.filter(shift=sh, stop_from=start):
        attach(t, Downtime.objects.filter(shift=sh, start_time__gte=start, ticket__isnull=True))
