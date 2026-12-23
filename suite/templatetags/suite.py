"""Display helpers for the server-built screens."""
from django import template
from django.utils import timezone

register = template.Library()


@register.filter
def clock(dt):
    """2:05 pm (plant time)."""
    if not dt:
        return ""
    t = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


@register.filter
def num(v):
    """1,234 for counts; blanks stay blank."""
    if v is None or v == "":
        return ""
    try:
        return f"{int(v):,}"
    except (TypeError, ValueError):
        return v


ICONS = {
    "path": '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="12" r="2"/><path d="M6 7v10M6 12h10"/>',
    "start": '<path d="M8 5v14l11-7Z"/>', "end": '<rect x="6" y="6" width="12" height="12" rx="1"/>', "co": '<path d="M4 7h13l-3-3M20 17H7l3 3"/>',
    "maint": '<path d="M14 6l4 4-8 8H6v-4zM12 8l4 4"/>', "camera": '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
    "draw": '<path d="M5 5h14v14H5zM9 9h6M9 13h6"/>', "qc": '<circle cx="11" cy="11" r="6"/><path d="m20 20-4.5-4.5M8.5 11l2 2 3.5-4"/>',
    "rolls": '<ellipse cx="8" cy="12" rx="3" ry="6"/><path d="M8 6h9a3 6 0 0 1 0 12H8"/>', "notes": '<path d="M6 4h9l3 3v13H6zM9 10h6M9 14h6"/>',
    "down": '<circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/>', "menu": '<path d="M4 7h16M4 12h16M4 17h16"/>',
    "gauge": '<path d="M4 17a8 8 0 1 1 16 0"/><path d="m12 17 4-5"/>', "calendar": '<rect x="4" y="5" width="16" height="15" rx="1"/><path d="M4 10h16M9 3v4M15 3v4"/>',
    "book": '<path d="M5 4h10a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z"/><path d="M5 17a3 3 0 0 1 3-3h10"/>',
    "status": '<path d="M5 20V12M10 20V6M15 20v-9M20 20V4"/>', "flag": '<path d="M5 21V4M5 4h11l-2 4 2 4H5"/>', "team": '<circle cx="9" cy="8" r="3"/><path d="M3 20c.8-3.5 3-5 6-5s5.2 1.5 6 5M16 5a3 3 0 0 1 0 6M18 15c1.6.6 2.6 2.2 3 5"/>',
}


@register.simple_tag
def icon(name):
    from django.utils.safestring import mark_safe
    return mark_safe('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
                     f'stroke-linejoin="round" aria-hidden="true">{ICONS.get(name, "")}</svg>')


@register.filter
def hm(minutes):
    """90 -> 1:30"""
    try:
        m = max(0, int(round(float(minutes))))
    except (TypeError, ValueError):
        return ""
    return f"{m // 60}:{m % 60:02d}"


@register.filter
def dur(minutes):
    """130 -> 2 h 10 min, 45 -> 45 min"""
    try:
        m = max(0, int(round(float(minutes))))
    except (TypeError, ValueError):
        return ""
    if m < 60:
        return f"{m} min"
    return f"{m // 60} h {m % 60:02d} min" if m % 60 else f"{m // 60} h"


@register.filter
def saved(minutes):
    """Time saved or lost: 130 -> +2 h 10 min, -45 -> −45 min"""
    return ("−" if minutes < 0 else "+" if minutes > 0 else "") + dur(abs(minutes))


@register.filter
def saved_cls(minutes):
    return "lost" if minutes < 0 else "saved" if minutes > 0 else ""


@register.filter
def day(dt):
    """11/3/2026 (plant date)."""
    if not dt:
        return ""
    t = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    return f"{t.month}/{t.day}/{t.year}"


@register.filter
def plan(t, ref):
    """When something is planned: "2:30 pm" today, "Tue 2:30 pm" this week, else "4/9 2:30 pm"."""
    from hmi.kscreen import plan_label
    if isinstance(t, (int, float)):
        from datetime import datetime
        t = datetime.fromtimestamp(t / 1000, timezone.get_current_timezone())
    elif isinstance(t, str):
        from datetime import datetime
        try:
            t = datetime.fromisoformat(t.replace("Z", "+00:00"))
        except ValueError:
            return t
        if timezone.is_naive(t):
            t = timezone.make_aware(t)
    return plan_label(t, ref)


@register.filter
def ms(dt):
    """Milliseconds since 1970, for clocks and timers the page ticks."""
    from plant.util import ms as to_ms
    return to_ms(dt) if dt else ""


@register.filter
def pairs(spec):
    """"a:A,b:B" -> [("a", "A"), ("b", "B")], for small fixed choice lists in templates."""
    return [tuple(x.split(":", 1)) for x in str(spec).split(",") if ":" in x]


@register.filter
def split(spec, sep=","):
    return [x.strip() for x in str(spec).split(sep)]


@register.filter
def fields(spec):
    """"a|b|c|d,e|f|g|h" -> [("a","b","c","d"), ...] for a fixed list of inputs in a template."""
    return [tuple((x.split("|") + ["", "", "", ""])[:4]) for x in str(spec).split(",") if x]


@register.filter
def get(d, k):
    try:
        return d.get(k, "")
    except AttributeError:
        return ""


@register.filter
def jsonattr(v):
    """Any value as JSON text for a data- attribute (autoescape makes it safe inside the quotes)."""
    import json
    return json.dumps(v)


@register.filter
def jsonlist(v):
    """A list as JSON text, for a hidden field that carries it back to the server."""
    import json
    return json.dumps(list(v or []))


@register.filter
def names(items):
    """[{"name": ...}, ...] -> the names, for a picker."""
    return [x.get("name") for x in (items or [])]


@register.filter
def mo_in(text):
    """The MO number a notice is about ("MO 306856 (MG3686HP) moved from …" gives 306856), or ""."""
    import re
    m = re.search(r"\bMO\s+([A-Za-z0-9-]+)", str(text or ""))
    return m.group(1) if m else ""


# One status vocabulary across the suite, each with its own icon and word (never colour alone): {% stat "stale" %}
STATS = {"ok": ("✓", "OK"), "warning": ("!", "WARNING"), "stale": ("◷", "STALE"), "offline": ("○", "OFFLINE"),
         "failed": ("✕", "FAILED"), "held": ("❚❚", "HELD"), "running": ("▶", "RUNNING"), "disabled": ("–", "DISABLED"),
         "na": ("?", "NOT AVAILABLE"), "info": ("i", "INFO")}


@register.simple_tag
def stat(kind, text=None):
    """<span class="sbadge sbadge-ok"><i>✓</i>OK</span>; text replaces the word (still with the kind's icon)."""
    from django.utils.html import format_html
    k = str(kind or "na").lower()
    icon, word = STATS.get(k, STATS["na"])
    return format_html('<span class="sbadge sbadge-{}"><i aria-hidden="true">{}</i>{}</span>', k if k in STATS else "na", icon, text or word)


@register.filter
def dim(v, places=2):
    """A filter size kept in inches, as the operator screens show it: inches, or mm with Supervisor › Rules › Show filter
    sizes in mm. {{ p.len|dim }} → 7.68 or 195.1; {{ d.v|dim:3 }} for 3 places in inches."""
    from hmi.qc import shown
    s = shown(v, int(places))
    return "—" if s is None else s


@register.simple_tag
def dim_unit(short=False):
    """inches / mm, or ″ / mm with short."""
    from hmi.qc import mm_on
    if mm_on():
        return "mm"
    return "″" if short else "inches"


@register.filter
def slots(items, n):
    """A list padded with None to n entries (a form's fixed rows): {% for c in s.cases|slots:3 %}."""
    items = list(items or [])[: int(n)]
    return items + [None] * (int(n) - len(items))


@register.filter
def at_least(items, n):
    """A list padded with None to at least n entries, none cut off (rows that can be added and removed)."""
    items = list(items or [])
    return items + [None] * max(0, int(n) - len(items))


@register.filter
def wi_signs(keys):
    """A work instruction step's safety signs as pictures with their names (instructions/signs.py)."""
    from django.utils.html import format_html, format_html_join
    from instructions.signs import for_step
    signs = for_step(keys)
    if not signs:
        return ""
    return format_html('<div class="wi-signs">{}</div>', format_html_join("", '<span class="wi-signbox">{}<small>{}</small></span>',
                                                                       ((s["svg"], s["label"]) for s in signs)))


@register.filter
def wi_tr(tr):
    """A work instruction step's text in the plant's second language, under the English (instructions/translate.py).
    Nothing when the step has none in the current second language."""
    from django.utils.html import format_html, linebreaks, mark_safe
    from instructions.translate import second, shown
    if not tr:   # no translation: the settings aren't read (the pattern library renders with no database)
        return ""
    lang = second()
    t = shown(tr, lang)
    if not t:
        return ""
    caution = format_html('<div class="wi-kcaution">⚠ {}</div>', t["caution"]) if t.get("caution") else ""
    return format_html('<div class="wi-trtext" lang="{}"><small>{}</small>{}{}</div>', lang["code"], lang["name"], caution,
                       mark_safe(linebreaks(t.get("text") or "", autoescape=True)) if t.get("text") else "")


@register.simple_tag
def wi_capture(cap, xid, sid, station, in_co=False):
    """What a kiosk step that asks for a value shows (instructions/capture.py): the limits in words and the latest
    value recorded at that step on this line (in a changeover: since it started; else: in the running shift)."""
    from hmi.models import ShiftRun
    from instructions.capture import KINDS, last, limits
    from plant.util import from_ms
    sh = ShiftRun.objects.filter(line=station, active=True).first() if station else None
    since = None
    if sh:
        since = from_ms(sh.co["start"]) if in_co and (sh.co or {}).get("start") else sh.start
    got = last(xid, sid, station, since) if station and since else None
    return {"kind": cap.get("kind"), "kindName": KINDS.get(cap.get("kind"), ""), "label": cap.get("label") or "", "unit": cap.get("unit") or "",
            "limits": limits(cap), "last": got, "lastOk": None if not got else got.ok}
