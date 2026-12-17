"""Supervisor › RACI: who is Responsible, Accountable, Consulted and Informed for each of the plant's tasks. Tasks
down the side (with the area they belong to), roles across; each task has exactly one Accountable and at least one
Responsible ("A/R" counts as both). Kept in the plant settings (no table); each save is in the audit log."""
from hmi.engine import audit, cmd, need, settings_obj

LETTERS = ["", "R", "A", "A/R", "C", "I"]
WORDS = {"R": "Responsible: does the work", "A": "Accountable: owns the outcome (one per task)", "A/R": "Accountable and does the work",
         "C": "Consulted: asked before", "I": "Informed: told after"}
KEY = "raci"


def default_roles():
    """The suite's own roles, to start with (edited on the page)."""
    from plant.models import Person
    return [label for _, label in Person.ROLES]


def get():
    """{"roles": [role], "tasks": [{"area", "task", "cells": {role: letter}}]}."""
    r = dict(settings_obj().config.get(KEY) or {})
    return {"roles": list(r.get("roles") or default_roles()), "tasks": list(r.get("tasks") or [])}


def problems(tasks):
    """Words for each task that breaks the rules: one A, at least one R."""
    out = []
    for t in tasks:
        vals = list((t.get("cells") or {}).values())
        a = sum(1 for v in vals if v in ("A", "A/R"))
        r = sum(1 for v in vals if v in ("R", "A/R"))
        if a != 1:
            out.append(f"{t['task']}: {'no one is' if not a else f'{a} roles are'} Accountable (it needs exactly one)")
        if not r:
            out.append(f"{t['task']}: no one is Responsible (it needs at least one)")
    return out


@cmd("raciSave", "team.manage")
def raci_save(p, ctx):
    """p: {roles: [role], tasks: [{area, task, cells: {role: letter}}]}. Blank tasks are dropped."""
    roles = []
    for r in p.get("roles") or []:
        r = " ".join(str(r).split())[:40]
        if r and r.lower() not in (x.lower() for x in roles):
            roles.append(r)
    need(roles, "Add at least one role.")
    need(len(roles) <= 20, "Up to 20 roles.")
    tasks, seen = [], set()
    for t in p.get("tasks") or []:
        name = " ".join(str(t.get("task") or "").split())[:120]
        if not name:
            continue
        need(name.lower() not in seen, f"{name} is listed twice.")
        seen.add(name.lower())
        cells = {}
        for role, v in (t.get("cells") or {}).items():
            v = str(v or "").strip().upper()
            need(v in LETTERS, f"{name}: use R, A, A/R, C or I.")
            if v and role in roles:
                cells[role] = v
        tasks.append({"area": " ".join(str(t.get("area") or "").split())[:60], "task": name, "cells": cells})
    need(len(tasks) <= 300, "Up to 300 tasks.")
    bad = problems(tasks)
    need(not bad, "Not saved. " + "; ".join(bad[:5]) + ("…" if len(bad) > 5 else "") + ".")
    st = settings_obj()
    cfg = st.config
    cfg[KEY] = {"roles": roles, "tasks": tasks}
    st.config = cfg
    st.save()
    audit(ctx, f"RACI saved: {len(tasks)} task{'s' if len(tasks) != 1 else ''}, {len(roles)} role{'s' if len(roles) != 1 else ''}")
    return {"msg": f"RACI saved: {len(tasks)} task{'s' if len(tasks) != 1 else ''}."}
