"""The practice plant switch (plant/practice.py): plain form posts from the top bar, then back to the page."""
from django.http import HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from plant import practice
from plant.context import _me


def _back(request):
    nxt = request.POST.get("next") or "/"
    return nxt if url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}) else "/"


def _allowed(request):
    from plant import perms
    me = _me(request)
    return me is not None and perms.can(me, practice.PERM)


def _refused(request):
    from django.http import HttpResponseForbidden
    if request.method == "POST" and _me(request) is None:
        # Nobody is signed in on this screen any more (a shift lead or admin is signed out after the idle time in
        # Rules, while a page left open still shows the name): back to the page, which opens the sign-in and says why.
        return HttpResponseRedirect(_back(request).split("#")[0] + "#practice-signin")
    return HttpResponseForbidden("Only shift leads and admins can open or reset the practice plant (Admin › Permissions: "
                                 "Open Supervisor). Sign in as one of them on the live plant first.")


@require_POST
def practice_on(request):
    """Switch this screen to the practice plant, building it from the live setup the first time."""
    if not _allowed(request):
        return _refused(request)
    if not practice.ready():
        practice.reset()
    resp = HttpResponseRedirect(_back(request))
    resp.set_cookie(practice.COOKIE, "1", max_age=60 * 60 * 24 * 30, samesite="Lax")
    return resp


@require_POST
def practice_off(request):
    """Back to the live plant: anyone on a practice screen can do this."""
    resp = HttpResponseRedirect(_back(request))
    resp.delete_cookie(practice.COOKIE, samesite="Lax")
    return resp


@require_POST
def practice_reset(request):
    """Start the practice plant over from the live setup (everything done in practice is removed)."""
    if not _allowed(request):
        return _refused(request)
    practice.reset()
    return HttpResponseRedirect(_back(request))
