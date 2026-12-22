"""Permissions: what each role, and each person, may do (Admin › Permissions).

Every feature that needs more than a login checks one permission here. A role gets a permission by default
(DEFAULTS); Admin › Permissions can turn it on or off for a role, and allow or deny it for one person, which
wins over their role. The Admin role always keeps "Manage permissions", so nobody can lock the plant out.
Stored in PlantSettings.config["perms"]: {"roles": {perm: [roles]}, "people": {person id: {perm: true|false}}}.
"""
from collections import OrderedDict

ROLES = [("operator", "Operator"), ("maintenance", "Maintenance"), ("lead", "Shift lead"), ("admin", "Admin")]
SUP = ["maintenance", "lead", "admin"]
LEAD = ["lead", "admin"]
ADMIN = ["admin"]

# key, label, what it covers, roles that have it by default
PERMS = OrderedDict((k, {"key": k, "group": g, "label": l, "help": h, "roles": r}) for g, items in (
    ("Floor", [
        ("floor.override", "Supervisor override", "Take over a screen with the Supervisor button to change finished entries.", SUP),
        ("downtime.reason", "Any downtime reason", "Type a reason that isn't on the list, or change a reason someone else picked.", SUP),
        ("qc.edit", "Edit finished QC checks", "Change a QC check after it was saved.", SUP),
        ("history.edit", "Correct history", "Change, split or delete past shift logs, downtime, QC checks, changeovers and MO runs in Supervisor › History. Every change is logged.", LEAD),
        ("qc.approve", "Approve out-of-spec QC", "Approve or disapprove a QC check that failed, and scrap filters from the count.", SUP),
        ("runs.nomo", "Run without an MO", "When a line has no MO to run, enter the filter number it runs by (Change over › No MO). With the Supervisor button on an operator's screen.", SUP),
        ("runs.override", "Override a running shift", "Change the speed or count settings of a shift that is running.", LEAD),
        ("tickets.work", "Work maintenance requests", "Add repair notes, change a request's status (Maintenance › Requests), log planned maintenance done and record the parts used on a machine.", SUP),
        ("pm.edit", "PM schedule", "Add, change and remove planned maintenance tasks (Maintenance › PM schedule).", SUP),
        ("inventory.edit", "Maintenance inventory", "Maintenance › Inventory: add and change items, add stock and count it.", SUP),
        ("assets.edit", "Assets, meters and calibration", "Maintenance › Assets: the equipment tree, meters and their readings, and Calibration: record a calibration.", SUP),
        ("maint.plan", "Plan maintenance", "Assign requests to technicians, set due dates and hours, plan maintenance windows (the Scheduler plans around them) and open corrective actions.", SUP),
    ]),
    ("Packaging", [
        ("pallets.verify", "Verify pallet tags", "Sign a pallet tag as the person who checked the pallet (with their PIN; not their own pallets).", ["operator", "maintenance", "lead", "admin"]),
        ("pallets.supervise", "Supervisor sign-off on pallet tags", "Sign a pallet tag as supervisor, and void anyone's tag.", LEAD),
    ]),
    ("Quality", [
        ("wi.edit", "Write work instructions", "Quality › Work instructions: write and change drafts (steps, photos, videos, process parameters).", LEAD),
        ("wi.approve", "Approve work instructions", "Approve a work instruction's revision so it's the one the kiosks show (the one before it becomes obsolete).", LEAD),
        ("quality.tolerances", "Quality settings", "Quality › QC checks, Filter catalog and Tolerances: what each stage's QC check asks, each part's drawing specs (and importing them from the asset database), how far each measurement may be under or over for every filter, and the Process Out issue list.", LEAD),
    ]),
    ("People", [
        ("team.manage", "Manage the team", "Add people and change names, PINs, roles (up to shift lead), training and status.", LEAD),
        ("team.import", "Import people", "Run the Paycom import and the people-list pull.", LEAD),
    ]),
    ("Planning", [
        ("schedule.edit", "Change the schedule", "Move, add and change MOs and how lines are planned in the Production Scheduler; pull MOs from S2K; shifts, breaks, seasonal variants and the Plant Calendar.", LEAD),
        ("reports.operators", "See operators' numbers", "Reports › Break down by Operator: each person's hours, filters made, rate, uptime, downtime, scrap and QC, and the report for one person.", LEAD),
        ("orders.close", "Close and reopen orders", "Close (cancel) an order from the Scheduler or the kiosk without starting a shift: its run on a machine ends, it and its stage MOs close and it comes off the schedule. Reopen a closed order.", LEAD),
        ("labor.view", "Open the Labor Budget", "See the Labor Budget, including wages.", LEAD),
        ("labor.edit", "Change the Labor Budget", "Save changes to the Labor Budget.", LEAD),
        ("costs.view", "See labor costs", "Labor cost per run in the Scheduler and Reports.", LEAD),
    ]),
    ("Admin", [
        ("lists.edit", "Day-to-day lists", "Downtime reasons, checklists, maintenance lists, rules.", LEAD),
        ("machines.edit", "Machines", "Add, rename and remove machines; their data sources.", ADMIN),
        ("connections.edit", "Connections", "Databases, accounts, Grafana, S2K, Paycom, incoming data, changeover data queries.", ADMIN),
        ("cameras.edit", "Cameras", "Admin › Cameras: add the plant's cameras, their logins, and the machines whose Operator Kiosk shows each one.", LEAD),
        ("sensors.edit", "Sensors & custom alarms", "Admin › Sensors & alarms: add sensors (Modbus, web address, database, InfluxDB, pushed…), their scaling and their alarm rules.", LEAD),
        ("alerts.edit", "Alerts", "Who is told when a line is down; mail server and Twilio.", ADMIN),
        ("network.edit", "Network", "The plant network and the firewall.", ADMIN),
        ("updates.install", "Updates", "Install updates, go back, updates from GitHub.", ADMIN),
        ("backup.manage", "Backup", "Copy settings, restore defaults, clear data.", ADMIN),
        ("permissions.manage", "Manage permissions", "This page. The Admin role always has it.", ADMIN),
    ]),
    ("Sections", [
        ("section.admin", "Open Admin", "The Admin section (what can be changed there follows the permissions above).", LEAD),
        ("section.supervisor", "Open Supervisor", "The Supervisor section.", LEAD),
        ("section.quality", "Open Quality", "The Quality section: the quality report and the tolerances.", LEAD),
        ("section.maintenance", "Open Maintenance", "The Maintenance section.", SUP),
        ("section.packaging", "Open Packaging Kiosk", "The Packaging Kiosk: make and print pallet tags.", ["operator", "maintenance", "lead", "admin"]),
        ("section.stations", "Open Stations", "End Band, Arts & Crafts and Glue Bead stations: start each MO, log how many are done, complete the stage.",
         ["operator", "maintenance", "lead", "admin"]),
    ]),
) for k, l, h, r in items)

# Admin tabs and the permission that changes them
TAB_PERM = {"machines": "machines.edit", "connections": "connections.edit", "connector": "connections.edit", "codata": "connections.edit", "shifts": "lists.edit",
            "reasons": "lists.edit", "checklists": "lists.edit", "maintenance": "lists.edit",
            "rules": "lists.edit", "setupchecks": "machines.edit", "machineparams": "machines.edit", "alerts": "alerts.edit", "sensors": "sensors.edit", "cameras": "cameras.edit", "network": "network.edit", "updates": "updates.install",
            "backup": "backup.manage", "permissions": "permissions.manage",
            "health": "connections.edit", "datacheck": "section.admin", "overview": "section.admin", "audit": "permissions.manage"}
LOCKED = {("permissions.manage", "admin")}   # (permission, role) that can't be turned off


def _cfg():
    from plant.models import PlantSettings
    return (PlantSettings.load().config or {}).get("perms") or {}


def role_has(key, role, cfg=None):
    if (key, role) in LOCKED:
        return True
    cfg = _cfg() if cfg is None else cfg
    roles = (cfg.get("roles") or {}).get(key)
    return role in (roles if isinstance(roles, list) else PERMS[key]["roles"])


def person_rule(key, person_id, cfg=None):
    """True (allowed for this person), False (denied for this person) or None (follows their role)."""
    cfg = _cfg() if cfg is None else cfg
    v = ((cfg.get("people") or {}).get(str(person_id)) or {}).get(key)
    return v if isinstance(v, bool) else None


def can(person, key, cfg=None):
    if not person or key not in PERMS or not getattr(person, "active", True):
        return False
    if getattr(person, "system", False):   # the server's own desktop tool (run by whoever administers the server)
        return True
    cfg = _cfg() if cfg is None else cfg
    if (key, getattr(person, "role", "")) in LOCKED:
        return True
    rule = person_rule(key, getattr(person, "pk", None), cfg)
    return rule if rule is not None else role_has(key, getattr(person, "role", ""), cfg)


def all_for(person):
    """{perm key: allowed} for one person (one settings read)."""
    cfg = _cfg()
    return {k: can(person, k, cfg) for k in PERMS}


def who_can(key, people=None):
    from plant.models import Person
    cfg = _cfg()
    people = people if people is not None else Person.objects.filter(active=True)
    return [p for p in people if can(p, key, cfg)]


class PermView(dict):
    """For templates: S.perms.lists_edit, S.perms.floor_override ..."""
    def __init__(self, person):
        super().__init__({k.replace(".", "_"): v for k, v in all_for(person).items()} if person else {})

    def __missing__(self, k):
        return False
