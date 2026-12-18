"""Skills and certifications (Quality › Work instructions › Skills).

A person holds a skill on a day when they have a PersonSkill for it that started on or before that day, hasn't run out
(expires blank, or on or after the day) and wasn't taken away before it. A work instruction lists the skills it needs
in Instruction.extra["skills"] (skill ids). The kiosk shows who is missing which, and with the rule
"Only certified people sign off steps" (Supervisor › Rules › Changeovers: skillsBlock) on, a changeover step, a recorded value or an
instruction done on a timer needs the person to hold them."""
from datetime import timedelta

from hmi.engine import Need, audit, cmd, need, rules
from plant.models import Person
from plant.util import local, strf

from .models import Instruction, PersonSkill, Skill

SOON_DAYS = 30   # a certification running out within this many days is shown as running out


def needs(x):
    """The skills an instruction needs, as Skill rows (ones since removed or switched off left out)."""
    ids = [i for i in ((x.extra or {}).get("skills") or []) if isinstance(i, int)]
    return list(Skill.objects.filter(pk__in=ids, active=True)) if ids else []


def held(person, skill, day):
    """The certification that covers this person for this skill on this day, or None."""
    if not person:
        return None
    for c in PersonSkill.objects.filter(person=person, skill=skill, since__lte=day).order_by("-since"):
        if (c.expires is None or c.expires >= day) and (c.revoked is None or local(c.revoked).date() > day):
            return c
    return None


def missing(person, skills, now):
    """[{"skill", "why"}] for each needed skill this person doesn't hold today: "not certified" or "ran out 3/1/2027"."""
    day = local(now).date()
    out = []
    for s in skills:
        if held(person, s, day):
            continue
        last = PersonSkill.objects.filter(person=person, skill=s, revoked__isnull=True).order_by("-since").first() if person else None
        why = "ran out " + strf(last.expires, "%-m/%-d/%Y") if last and last.expires and last.expires < day else "not certified"
        out.append({"skill": s.name, "why": why})
    return out


def warning(x, person, now):
    """The kiosk's line for an instruction someone isn't certified for, or "": names the person and each skill."""
    if not x:
        return ""
    miss = missing(person, needs(x), now)
    if not miss:
        return ""
    who = person.name if person else "Nobody signed in"
    return f"{who} isn't certified for " + ", ".join(f"{m['skill']} ({m['why']})" for m in miss) + "."


def check(x, person, now):
    """With the rule on, Need when the person doesn't hold what the instruction needs."""
    if rules().get("skillsBlock") and x:
        w = warning(x, person, now)
        need(not w, w + " Ask a lead to certify you, or to do this step.")


def board(now):
    """Every skill with its holders for the Skills page: [{"s", "people": [{"c", "state"}]}], state ok / soon / out."""
    day = local(now).date()
    out = []
    for s in Skill.objects.all():
        rows = []
        for c in PersonSkill.objects.filter(skill=s, revoked__isnull=True).select_related("person").order_by("person__name", "-since"):
            if rows and rows[-1]["c"].person_id == c.person_id:
                continue   # the latest for each person
            state = "out" if c.expires and c.expires < day else "soon" if c.expires and c.expires <= day + timedelta(days=SOON_DAYS) else "ok"
            rows.append({"c": c, "state": state})
        out.append({"s": s, "people": rows,
                    "wis": [x for x in Instruction.objects.filter(active=True).exclude(extra={}) if s.pk in ((x.extra or {}).get("skills") or [])]})
    return out


def _date(v, what):
    from datetime import date
    v = str(v or "").strip()
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise Need(f"{what}: pick a date.")


@cmd("skillSave", "wi.approve")
def skill_save(p, ctx):
    """Add a skill or change its name, notes, how long a certification lasts and whether it's in use."""
    name = str(p.get("name") or "").strip()[:120]
    need(name, "Give the skill a name.")
    days = str(p.get("valid_days") or "").strip()
    need(not days or days.isdigit() and 1 <= int(days) <= 3650, "Lasts: a number of days from 1 to 3,650, or blank if it doesn't run out.")
    s = Skill.objects.filter(pk=p.get("id") or 0).first() if str(p.get("id") or "").isdigit() else None
    need(not Skill.objects.filter(name__iexact=name).exclude(pk=s.pk if s else 0).exists(), f"There's already a skill called {name}.")
    before = f"{s.name} · {s.valid_days or 'no end'} days · {'in use' if s.active else 'not in use'}" if s else ""
    s = s or Skill()
    s.name, s.notes, s.valid_days = name, str(p.get("notes") or "").strip()[:400], int(days) if days else None
    if "active" in p:
        s.active = str(p.get("active")) in ("1", "true", "on")
    s.save()
    after = f"{s.name} · {s.valid_days or 'no end'} days · {'in use' if s.active else 'not in use'}"
    audit(ctx, f"Skills: {'changed ' + before + ' → ' if before else 'added '}{after}")
    return {"msg": f"{s.name} saved."}


@cmd("skillGrant", "wi.approve")
def skill_grant(p, ctx):
    """Certify someone for a skill from a date; it runs out after the skill's days unless another end date is given."""
    s = Skill.objects.filter(pk=p.get("skill") or 0, active=True).first()
    need(s, "Pick a skill that's in use.")
    person = Person.objects.filter(pk=p.get("person") or 0, active=True).first()
    need(person, "Pick who to certify.")
    since = _date(p.get("since"), "Certified on") or local(ctx.now).date()
    expires = _date(p.get("expires"), "Runs out")
    if expires is None and s.valid_days:
        expires = since + timedelta(days=s.valid_days)
    need(expires is None or expires >= since, "It can't run out before it starts.")
    PersonSkill.objects.create(person=person, skill=s, since=since, expires=expires, by=ctx.by, t=ctx.now, note=str(p.get("note") or "").strip()[:200])
    audit(ctx, f"Skills: {person.name} certified for {s.name} from {since}" + (f" to {expires}" if expires else " (no end)"))
    return {"msg": f"{person.name} certified for {s.name}" + (" until " + strf(expires, "%-m/%-d/%Y") + "." if expires else ".")}


@cmd("skillRevoke", "wi.approve")
def skill_revoke(p, ctx):
    """Take a certification away from today. The row stays, with when and who."""
    c = PersonSkill.objects.filter(pk=p.get("id") or 0, revoked__isnull=True).select_related("person", "skill").first()
    need(c, "That certification is already gone.")
    c.revoked, c.revoked_by = ctx.now, ctx.by
    c.save(update_fields=["revoked", "revoked_by"])
    audit(ctx, f"Skills: {c.person.name}'s {c.skill.name} certification taken away")
    return {"msg": f"{c.person.name} is no longer certified for {c.skill.name}."}
