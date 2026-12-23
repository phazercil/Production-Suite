"""Plant settings that change over the life of the plant, kept with the people who use them instead of in Admin
(Admin keeps the connections): each one is an Admin page's panel (hmi/kadmin.py) shown in its own section, with
that section's tab bar and top bar. Its permission is the page's own (plant/perms.py TAB_PERM); anyone who can open
the section can look at it."""
from django.http import HttpResponseRedirect
from django.shortcuts import render

from plant import perms

# address: (Admin page it shows, section (top bar), section permission, title)
PAGES = {
    "/maintenance/machine-setup/": ("machines", "maintenance", "section.maintenance", "Machines"),
    "/maintenance/parameters/": ("machineparams", "maintenance", "section.maintenance", "Machine parameters"),
    "/maintenance/lists/": ("maintenance", "maintenance", "section.maintenance", "Maintenance lists"),
    "/supervisor/reasons/": ("reasons", "supervisor", "section.supervisor", "Downtime reasons"),
    "/supervisor/rules/": ("rules", "supervisor", "section.supervisor", "Rules"),
    "/quality/setup-checks/": ("setupchecks", "quality", "section.quality", "Setup checks"),
}
WHERE = {v[0]: k for k, v in PAGES.items()}   # Admin page → its address now
WHERE["shifts"] = "/schedule/"   # shifts, breaks and lunches: the Plant Calendar, the one place for them
WHERE["checklists"] = "/instructions/?kind=endorder"   # the changeover checklists are work instructions now
NAMES = {"maintenance": "Maintenance", "supervisor": "Oversight › Supervisor", "quality": "Quality"}


def where(tab):
    """The address an Admin page moved to (None: still in Admin)."""
    return WHERE.get(tab)


def tabgroups(mode, current):
    """The section's own tab bar, with this page marked."""
    if mode == "maintenance":
        from maintenance.views import maint_tabgroups
        return maint_tabgroups(current)
    if mode == "supervisor":
        from supervisor.views import sv_tabgroups
        return sv_tabgroups(current)
    if mode == "quality":
        from quality.views import quality_tabs
        return quality_tabs(current)
    return []


def page(request):
    tab, mode, need, title = PAGES[request.path]
    from hmi.views import current_person
    me, _ = current_person(request)
    if need and not perms.can(me, need):
        return HttpResponseRedirect(f"/{mode}/")   # the section asks for a login itself
    key = request.path.strip("/").split("/")[-1]
    return render(request, "suite/hosted.html", {"mode": mode, "me": me, "title": title, "tab": tab, "thin": True,
                                                 "tabgroups": tabgroups(mode, key), "section": NAMES.get(mode, "")})
