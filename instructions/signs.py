"""Safety signs on a work instruction step: what to wear (blue circle), what to watch for (yellow triangle) and what not
to do (red circle). A step keeps their keys ("signs": ["gloves", "pinch"]); the pictures are drawn here, so the kiosk
and the editor show the same thing and nothing is loaded from outside the plant network."""
from django.utils.html import format_html, mark_safe

# key: (label, kind, the symbol inside the shape: SVG drawn on a 0–100 box, in white for "must", black otherwise)
SIGNS = {
    "glasses": ("Wear safety glasses", "must",
                '<circle cx="34" cy="52" r="12"/><circle cx="66" cy="52" r="12"/><path d="M46 50 Q50 45 54 50 M22 50 L14 44 M78 50 L86 44"/>'),
    "gloves": ("Wear gloves", "must",
               '<path d="M36 80 V50 M36 50 V30 M46 50 V24 M56 50 V26 M66 54 V34 M36 50 Q30 60 26 56 M36 80 H64 Q70 66 66 54"/>'),
    "ears": ("Wear hearing protection", "must",
             '<path d="M28 60 V46 Q28 22 50 22 Q72 22 72 46 V60"/><rect x="20" y="56" width="14" height="20" rx="5"/><rect x="66" y="56" width="14" height="20" rx="5"/>'),
    "shoes": ("Wear safety shoes", "must",
              '<path d="M30 30 V62 Q30 72 40 72 H74 Q80 72 80 64 Q80 58 70 56 L50 52 V30 Z"/>'),
    "lockout": ("Lock out before you start", "must",
                '<rect x="30" y="46" width="40" height="32" rx="4"/><path d="M38 46 V36 Q38 24 50 24 Q62 24 62 36 V46"/><circle cx="50" cy="60" r="3"/>'),
    "pinch": ("Pinch point", "warn",
              '<path d="M30 74 L50 52 L70 74 M40 46 Q50 36 60 46"/><circle cx="50" cy="50" r="3"/>'),
    "hot": ("Hot surface", "warn",
            '<path d="M30 76 H70 M38 68 Q32 58 38 50 Q44 42 38 34 M50 68 Q44 58 50 50 Q56 42 50 34 M62 68 Q56 58 62 50 Q68 42 62 34"/>'),
    "electric": ("Electrical hazard", "warn", '<path d="M56 30 L40 56 H54 L44 78 L64 50 H50 Z"/>'),
    "blade": ("Sharp blade", "warn", '<path d="M28 72 L70 34 L74 40 L36 76 Z M58 46 L66 54"/>'),
    "moving": ("Moving parts: keep hands clear", "warn",
               '<circle cx="50" cy="60" r="14"/><circle cx="50" cy="60" r="4"/><path d="M50 40 V46 M50 74 V80 M30 60 H36 M64 60 H70"/>'),
    "noreach": ("Don't reach in while it runs", "no",
                '<path d="M36 74 V50 L42 34 M42 50 V30 M50 50 V28 M58 52 V32 M36 74 H60 Q66 64 60 52"/>'),
    "nojewel": ("No loose clothing or jewelry", "no", '<circle cx="50" cy="46" r="12"/><path d="M50 58 V74 M40 78 H60"/>'),
}
KINDS = {"must": "Must", "warn": "Warning", "no": "Not allowed"}


def clean(raw):
    """A step's signs as typed or ticked: known keys only, each once, in the order of SIGNS."""
    keys = {str(k).strip().lower() for k in (raw or []) if k}
    return [k for k in SIGNS if k in keys]


def picture(key, size=44):
    """One sign as inline SVG with its label for screen readers."""
    label, kind, body = SIGNS[key]
    if kind == "must":
        shape, ink = '<circle cx="50" cy="50" r="46" fill="#1d5fb4"/>', "#fff"
    elif kind == "warn":
        shape, ink = '<path d="M50 6 L96 90 H4 Z" fill="#f2c200" stroke="#111" stroke-width="5" stroke-linejoin="round"/>', "#111"
    else:
        shape, ink = '<circle cx="50" cy="50" r="42" fill="#fff" stroke="#c8102e" stroke-width="9"/>', "#111"
    cross = '<path d="M22 22 L78 78" stroke="#c8102e" stroke-width="9"/>' if kind == "no" else ""
    return format_html('<svg class="wi-sign wi-sign-{}" viewBox="0 0 100 100" width="{}" height="{}" role="img" aria-label="{}"><title>{}</title>{}'
                       '<g fill="none" stroke="{}" stroke-width="5" stroke-linecap="round" stroke-linejoin="round">{}</g>{}</svg>',
                       kind, size, size, label, label, mark_safe(shape), ink, mark_safe(body), mark_safe(cross))


def for_step(keys, size=44):
    """[{key, label, kind, svg}] for the step's signs, to show above its text."""
    return [{"key": k, "label": SIGNS[k][0], "kind": SIGNS[k][1], "svg": picture(k, size)} for k in clean(keys)]


def choices():
    """Every sign for the editor's tick boxes, grouped by kind."""
    return [{"kind": KINDS[kind], "signs": [{"key": k, "label": v[0], "svg": picture(k, 28)} for k, v in SIGNS.items() if v[1] == kind]}
            for kind in KINDS]
