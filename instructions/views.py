"""Quality › Work instructions: the list, one instruction (its approved revision, the draft being written, and every
revision before), the photos and videos, and the form posts. Writing needs "Write work instructions"; approving
needs "Approve work instructions"; anyone who may open Quality can read them (and every operator on the kiosk)."""
import copy
import json
import mimetypes
import os
import uuid
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from hmi import engine
from hmi.views import current_person, touch
from plant import perms
from plant.models import Machine

from .cmds import for_station
from .signs import choices as sign_choices
from .translate import second as second_language
from .capture import KINDS as CAP_KINDS
from .skills import warning as skill_warning
from .formula import fill_steps, resolve_params, variables
from .models import Ack, Instruction, Media, Revision, TsNode

PERM = "section.quality"
VIDEO_MAX = 300 * 1024 * 1024
VIDEO_TYPES = {"video/mp4", "video/webm", "video/quicktime", "video/ogg"}
POSTS = {"wiImportSaved", "wiSaveAll", "wiCreate", "wiMeta", "wiDraft", "wiSave", "wiDiscard", "wiApprove",
         "skillSave", "skillGrant", "skillRevoke", "tsSave", "tsRemove"}
BACK = {"skillSave": "/instructions/skills/", "skillGrant": "/instructions/skills/", "skillRevoke": "/instructions/skills/",
        "tsSave": "/instructions/troubleshoot/", "tsRemove": "/instructions/troubleshoot/"}   # pages of their own


def media_dir():
    d = Path(settings.BASE_DIR) / "media" / "instructions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _gate(request, need_section=True):
    me, note = current_person(request)
    if me and (not need_section or perms.can(me, PERM)):
        touch(request)
        return me, None
    return None, render(request, "supervisor/login.html", {"mode": "quality", "note": note or (f"{me.name} can't open Quality." if me else None),
                                                           "perm": PERM, "title": "Work instructions",
                                                           "blurb": "Changeover and operating instructions, revision-controlled."})


def _ctx(me, **kw):
    from quality.views import TABS, quality_tabs
    return {"mode": "quality", "me": me, "tabs": TABS, "tabgroups": quality_tabs("wi"), "canEdit": perms.can(me, "wi.edit"), "canApprove": perms.can(me, "wi.approve"),
            "kinds": Instruction.KINDS, "machines": list(Machine.objects.order_by("sort", "id")),
            # what Also read suggests as you type (wi.js)
            "wiDocs": [{"doc": d, "title": t, "kind": k} for d, t, k in Instruction.objects.filter(active=True, revisions__status="approved").distinct().values_list("doc_no", "title", "kind")], **kw}


def index(request):
    me, denied = _gate(request)
    if denied:
        return denied
    q = request.GET
    qs = Instruction.objects.prefetch_related("machines", "revisions")
    if q.get("kind") in dict(Instruction.KINDS):
        qs = qs.filter(kind=q["kind"])
    if str(q.get("machine") or "").isdigit():
        qs = qs.filter(machines__pk=int(q["machine"])) | qs.filter(machines__isnull=True)
    s = str(q.get("q") or "").strip()[:60]
    if s:
        qs = qs.filter(title__icontains=s) | qs.filter(doc_no__icontains=s) | qs.filter(parts__icontains=s)
    rows = []
    for x in qs.distinct().order_by("doc_no"):
        revs = list(x.revisions.all())
        cur = next((r for r in revs if r.status == "approved"), None)
        rows.append({"x": x, "cur": cur, "draft": next((r for r in revs if r.status == "draft"), None),
                     "acks": cur.acks.count() if cur else 0})
    from hmi.models import ChangeoverCache
    saved = ChangeoverCache.objects.count() if perms.can(me, "wi.edit") else 0
    show = "drafts" if q.get("show") == "drafts" else "effect"
    in_effect = [r for r in rows if r["cur"]]
    drafts = [r for r in rows if r["draft"]]   # a new one, or a change to one in effect, waiting for approval
    # the tabs keep the search and filters; the empty list says why it's empty
    keep = {k: str(q.get(k) or "").strip() for k in ("q", "machine", "kind") if str(q.get(k) or "").strip()}
    tabq = {k: urlencode({"show": k, **keep}) for k in ("effect", "drafts")}
    if keep:
        empty = "No drafts match this search and these filters." if show == "drafts" else \
            "No instructions in effect match this search and these filters." + (
                f" See Drafts not approved yet: {len(drafts)} there {'matches' if len(drafts) == 1 else 'match'}." if drafts else "")
    elif show == "drafts":
        empty = "No drafts waiting for approval."
    elif drafts:
        empty = f"None approved yet: {len(drafts)} draft{'s' if len(drafts) != 1 else ''} under Drafts not approved yet."
    else:
        empty = "No work instructions yet." + (" Press New + to write the first one." if perms.can(me, "wi.edit") else "")
    return render(request, "instructions/index.html", _ctx(me, rows=drafts if show == "drafts" else in_effect, show=show,
                                                           nEffect=len(in_effect), nDrafts=len(drafts), f=q, tabq=tabq, emptyMsg=empty,
                                                           newMachines=[m for m in str(q.get("m") or "").split(",") if m], fvars=variables() if perms.can(me, "wi.edit") else [], msg=q.get("msg", ""), err=q.get("err", ""), savedCo=saved))


def _changes(revs, shown, cur, draft, vs=None, this=None):
    """What changed, for the page: against the revision picked to compare with (vs), when there is one; otherwise a past
    revision against the one before it; otherwise the draft against the approved one (what the approver is asked to
    approve); otherwise the approved one against the one it replaced."""
    from .diff import compare
    by = sorted(revs, key=lambda v: v.rev)
    if vs and this and vs.rev != this.rev:
        return compare(*sorted((vs, this), key=lambda v: v.rev))

    def before(v):
        return next((o for o in reversed(by) if o.rev < v.rev), None)
    if shown:
        b = before(shown)
        return compare(b, shown) if b else None
    if draft and cur:
        return compare(cur, draft)
    if cur and before(cur):
        return compare(before(cur), cur)
    return None


def detail(request, pk, rev=None, posted=None):
    """An instruction: its approved revision, or the draft in the editor. posted: a save that was refused comes back
    here with everything as it was typed (nothing saved), and why."""
    me, denied = _gate(request)
    if denied:
        return denied
    x = Instruction.objects.filter(pk=pk).prefetch_related("machines").first()
    if not x:
        raise Http404
    revs = list(x.revisions.all())
    shown = next((r for r in revs if r.rev == rev), None) if rev else None
    if rev and not shown:
        raise Http404
    cur = next((r for r in revs if r.status == "approved"), None)
    draft = next((r for r in revs if r.status == "draft"), None)
    vs = next((r for r in revs if str(r.rev) == request.GET.get("vs", "")), None)   # Compare with, from the Revisions list
    media = {m.pk: m for m in Media.objects.filter(instruction=x).defer("data", "thumb")}
    edit = draft and perms.can(me, "wi.edit") and not rev and request.GET.get("view") != "1"
    r = shown or (draft if edit else cur or draft)
    mids = None
    if posted and edit:   # nothing is saved: the page shows what was typed, to fix and save again
        for f in ("title", "kind", "parts", "condition", "exclude", "except_parts", "see_also"):
            if f in posted["meta"]:
                setattr(x, f, str(posted["meta"][f] or "")[:Instruction._meta.get_field(f).max_length])
        mids = [int(m) for m in posted["machines"] if str(m).isdigit()]
        r = copy.copy(r)
        r.steps = [{**s, "media": [int(m) for m in s.get("media") or [] if str(m).isdigit()]} for s in posted["steps"]]
        r.params = [q for q in posted["params"] if any(str(v or "").strip() for v in q.values())]
        r.change_note = posted["change_note"]
        draft = r
    steps = [{**s, "id": s.get("id") or f"s{i + 1}", "m": [media[i] for i in s.get("media", []) if i in media]} for i, s in enumerate(r.steps if r else [])]
    if edit and not steps:   # an empty draft: one step and one parameter to type into (Add step / Add parameter for more)
        steps = [{"id": "s1", "text": "", "caution": "", "media": [], "m": []}]
    params = list(r.params if r else []) + ([{}] if edit and not (r and r.params) else [])
    acks = list(cur.acks.all()[:200]) if cur else []
    return render(request, "instructions/detail.html", _ctx(
        me, x=x, revs=revs, r=r, cur=cur, draft=draft, edit=edit, steps=steps, params=params, media=list(media.values()),
        changes=_changes(revs, shown, cur, draft, vs, r), open=bool(vs),
        acks=acks, mids=mids if mids is not None else [m.pk for m in x.machines.all()], 
        noteCards=list(Instruction.objects.filter(kind="note", active=True).exclude(pk=x.pk)) if edit else [],
        signChoices=sign_choices() if edit else [], trLang=second_language(), capKinds=list(CAP_KINDS.items()),
        captures=list(x.captures.all()[:50]),
        goWis=list(Instruction.objects.filter(active=True).exclude(kind="note").exclude(pk=x.pk)) if edit else [],
        goSteps=[{"id": s["id"], "n": i + 1, "t": (f"Special card {s['card']}" if s.get("card") else ("❓ " if s.get("ask") else "") + " ".join(str(s.get("text") or "").split()))[:50]}
                 for i, s in enumerate(steps)] if edit else [],
        fvars=variables() if edit else [], allvars=variables() if perms.can(me, "wi.edit") else [],
        seeAlso=list(Instruction.objects.filter(doc_no__in=x.see_also_list())), **_extra_choices(x, edit),
        msg=request.GET.get("msg", "") if not posted else "",
        unsaved=bool(posted), err=(posted["err"] + " Nothing was saved: what you typed is still here. Fix it and save again.") if posted else request.GET.get("err", ""),
        mine=bool(draft and me and me.name in [a.strip() for a in draft.author.split(",")])))


@require_POST
def do(request, name):
    me, denied = _gate(request)
    if denied:
        return denied
    if name not in POSTS:
        raise Http404
    P = request.POST
    p = {k: P.get(k) for k in P if k not in ("csrfmiddlewaretoken",)}
    p["machines"] = P.getlist("machines")
    if "x_extra" in P:   # the Details form's tools and consumables (ticked boxes: none ticked is none)
        p["tools"], p["consumables"], p["skills"] = P.getlist("tools"), P.getlist("consumables"), P.getlist("skills")
    skipped = 0
    if name in ("wiSave", "wiSaveAll"):   # the editor: one list per field, in row order
        p["steps"], p["params"] = editor_fields(P)
        # photos and videos picked on a step (Add photo / video): kept with the instruction and put on that step
        x = Instruction.objects.filter(pk=p.get("id") or 0).first()
        added = 0
        if x and x.draft() and perms.can(me, "wi.edit"):
            for i, st in enumerate(p["steps"]):
                for f in request.FILES.getlist(f"s_files_{i}")[:20]:
                    m = store_media(x, f, me)
                    if m:
                        st["media"] = list(st["media"]) + [str(m.pk)]
                        added += 1
                    else:
                        skipped += 1
            if added:
                engine.audit(engine.Ctx(user=me), f"Work instructions: {x.doc_no}: {added} photo(s)/video(s) added on steps")
    r = engine.execute(name, p, engine.Ctx(user=me))
    if name in ("wiSave", "wiSaveAll") and r.get("ok") and skipped:
        r["msg"] = f"{r.get('msg') or 'Saved.'} {skipped} file{'s' if skipped != 1 else ''} not added: photos (JPEG, PNG…) up to 25 MB, videos (MP4, WebM, MOV) up to 300 MB."
    if name in ("wiSave", "wiSaveAll") and not r.get("ok") and str(p.get("id") or "").isdigit():   # keep what was typed
        return detail(request, int(p["id"]), posted={"steps": p["steps"], "params": p["params"], "machines": P.getlist("machines"),
                                                     "meta": {k: P.get(k) for k in P}, "change_note": str(P.get("change_note") or ""),
                                                     "err": r.get("error") or "That didn't save."})
    pk = (r.get("data") or {}).get("id") or p.get("id")
    base = f"/instructions/{pk}/" if pk else "/instructions/"
    frag = ""
    if name in BACK:
        base = BACK[name]
        frag = str(p["back"])[:40] if str(p.get("back") or "").startswith("#") else ""
    from urllib.parse import urlencode
    if name == "wiCreate" and not r.get("ok"):   # the New + form comes back open with what was typed
        keep = {k: str(P.get(k) or "")[:400] for k in ("title", "kind", "parts", "condition", "exclude", "except_parts", "see_also")}
        return HttpResponseRedirect("/instructions/?" + urlencode({"new": "1", "err": r.get("error") or "That didn't save.", **keep}
                                                                  | {"m": ",".join(P.getlist("machines"))}))
    return HttpResponseRedirect(base + "?" + urlencode({"msg": r.get("msg") or "Saved."} if r.get("ok") else {"err": r.get("error") or "That didn't save."}) + frag)


def _extra_choices(x, edit):
    """The Details form's tools, consumables and asset names (Maintenance), and what this instruction has picked."""
    from maintenance.models import Asset, InventoryItem
    e = x.extra or {}
    items = list(InventoryItem.objects.filter(active=True, kind__in=("tool", "consumable")).order_by("name")) if edit else \
        list(InventoryItem.objects.filter(pk__in=(e.get("tools") or []) + (e.get("consumables") or [])))
    from .models import Skill
    return {"xe": e, "toolItems": [i for i in items if i.kind == "tool"], "consumableItems": [i for i in items if i.kind == "consumable"],
            "skillItems": list(Skill.objects.filter(active=True) if edit else Skill.objects.filter(pk__in=e.get("skills") or [])),
            "assetNames": sorted(set(Asset.objects.values_list("name", flat=True))) if edit else []}


def editor_fields(P):
    """The draft editor's steps and parameters as posted: one list per field, in row order. Cases ("only if it
    changes") are one list for the whole form, s_ncases saying how many belong to each step."""
    texts, cautions = P.getlist("s_text"), P.getlist("s_caution")
    cards, watch, same, ids, ncases = P.getlist("s_card"), P.getlist("s_watch"), P.getlist("s_same"), P.getlist("s_id"), P.getlist("s_ncases")
    at = lambda xs, i: xs[i] if i < len(xs) else ""   # noqa: E731
    cs, cc, ct, cg = P.getlist("s_c_same"), P.getlist("s_c_changed"), P.getlist("s_c_text"), P.getlist("s_c_go")
    ask, yes, no = P.getlist("s_ask"), P.getlist("s_yes"), P.getlist("s_no")
    tr_text, tr_caution = P.getlist("s_tr_text"), P.getlist("s_tr_caution")   # the second language, when it's on
    cap = {k: P.getlist(f"s_cap_{k}") for k in ("kind", "label", "unit", "min", "max", "expect")}   # a value to record
    steps, k = [], 0
    for i in range(len(texts)):
        n = int(at(ncases, i)) if str(at(ncases, i)).isdigit() else 0
        steps.append({"id": at(ids, i), "text": texts[i], "caution": at(cautions, i), "media": P.getlist(f"s_media_{i}"), "signs": P.getlist(f"s_signs_{i}"), "card": at(cards, i),
                      "tr": {"text": at(tr_text, i), "caution": at(tr_caution, i)},
                      "cap": {k: at(v, i) for k, v in cap.items()},
                      "watch": at(watch, i), "same": at(same, i),
                      "cases": [{"same": at(cs, j), "changed": at(cc, j), "text": at(ct, j), "go": at(cg, j)} for j in range(k, k + n)],
                      **({"ask": True, "yes": at(yes, i), "no": at(no, i)} if at(ask, i) == "1" else {})})
        k += n
    cols = {k: P.getlist(f"p_{k}") for k in ("name", "desc", "target", "min", "max", "unit")}
    params = [{k: (v[i] if i < len(v) else "") for k, v in cols.items()} for i in range(len(cols["name"]))]
    return steps, params


@require_POST
def preview(request, pk):
    """How the instruction reads on the kiosk for a part, step by step: from what's in the editor now (saved or not;
    nothing is saved or changed), or from a revision (rev=). Returns the preview's HTML for the page to show."""
    me, denied = _gate(request)
    if denied:
        return HttpResponse(status=403)
    x = Instruction.objects.filter(pk=pk).first()
    if not x:
        raise Http404
    P = request.POST
    part = " ".join(str(P.get("part") or "").split()).upper()[:40]
    err, new_files = "", 0
    if P.get("rev"):
        r = Revision.objects.filter(instruction=x, pk=P.get("rev")).first()
        if not r:
            raise Http404
        steps, params, label = list(r.steps), list(r.params), f"rev {r.rev} ({r.get_status_display().lower()})"
    else:
        from hmi.engine import Need
        from .cmds import _clean_params, _clean_steps
        raw_steps, raw_params = editor_fields(P)
        try:
            new_files = max(0, int(P.get("new_files") or 0))
        except ValueError:
            new_files = 0
        try:
            fixes = []
            params = _clean_params(raw_params, fixes)
            steps = _clean_steps(raw_steps, x, [q["name"] for q in params], fixes)
            if fixes:
                err = "Read as: " + "; ".join(f"{a} → {b}" for a, b in fixes[:8]) + ". Saving makes these corrections."
        except Need as e:   # shown in the preview: a typo shouldn't stop you seeing the rest
            err = str(e)
            params = [q for q in raw_params if str(q.get("name") or "").strip()]
            steps = [{"id": s.get("id") or "", "text": s["text"], "caution": s["caution"], "media": [int(m) for m in s["media"] if str(m).isdigit()],
                      "signs": s.get("signs") or [], "tr": s.get("tr") or {}, "cap": s.get("cap") or {},
                      **({"ask": True, "yes": s.get("yes") or "", "no": s.get("no") or ""} if s.get("ask") else {}),
                      "card": s.get("card") or "", "watch": s.get("watch") or "", "same": s.get("same") or "", "cases": s.get("cases") or []}
                     for s in raw_steps if s["text"].strip() or s["media"] or s.get("card")]
        label = "what's in the editor now (not saved)"
    from_part = " ".join(str(P.get("from_part") or "").split()).upper()[:40]
    filled, resolved = fill_steps(steps, params, part, from_part) if part else (steps, resolve_params(params, ""))
    media = {m.pk: m for m in Media.objects.filter(instruction=x).defer("data", "thumb")}
    # yes / no questions: answered in the preview to see each way through (answers: {question's index: "yes"/"no"})
    try:
        answers = {str(k): v for k, v in json.loads(P.get("answers") or "{}").items() if v in ("yes", "no")}
    except (ValueError, AttributeError):
        answers = {}
    from .formula import answered
    shown = answered(filled, answers) if part else list(range(len(filled)))
    at_q = str(P.get("at_q") or "")
    start = shown.index(int(at_q)) + 1 if at_q.isdigit() and int(at_q) in shown else 0
    filled = [{**filled[i], "qi": i, "ans": answers.get(str(i), ""), "m": [media[k] for k in filled[i].get("media", []) if k in media]} for i in shown]
    start = min(start, max(0, len(filled) - 1))
    known = bool(part) and (viewer_has(part))
    cond = excl = None
    if part and (x.condition or x.exclude):
        from .formula import condition, values_for
        vals = values_for(part)
        if x.condition:
            ok, missing, cerr = condition(x.condition, vals)
            cond = {"ok": ok, "missing": missing, "err": cerr}
        if x.exclude:
            ok, missing, cerr = condition(x.exclude, vals)
            excl = {"ok": ok, "missing": missing, "err": cerr}
    exceptPart = bool(part) and any(__import__("fnmatch").fnmatchcase(part, p) for p in x.except_patterns())
    return render(request, "instructions/_preview.html", {"x": x, "steps": filled, "params": resolved, "part": part, "err": err, "start": start,
                                                          "label": label, "newFiles": new_files, "known": known, "cond": cond, "excl": excl, "fromPart": from_part,
                                                          "exceptPart": exceptPart})


def viewer_has(part):
    from quality import viewer
    return bool(viewer.find(part))


GIF_MAX_FRAMES = 2000


def animated_gif(data):
    """True for an animated GIF the server can read (and not too big to decode safely): kept as uploaded so it moves."""
    import io as _io

    from PIL import Image
    try:
        im = Image.open(_io.BytesIO(data))
        return im.format == "GIF" and getattr(im, "n_frames", 1) > 1 and im.width * im.height <= 4_000_000 \
            and im.n_frames <= GIF_MAX_FRAMES
    except Exception:  # noqa: BLE001 - not a GIF it can read: handled as a still picture
        return False


def store_media(x, f, me):
    """Keep one uploaded photo (as a JPEG, in the database) or video (a file under media/instructions/) with an
    instruction. None if it isn't a photo or a video the suite takes, or is too big."""
    ctype = (f.content_type or mimetypes.guess_type(f.name)[0] or "").lower()
    if ctype.startswith("image/"):
        from hmi import photos
        if f.size > photos.MAX_BYTES:
            return None
        raw = f.read()
        try:
            jpeg, thumb, w, h = photos.process(raw)
        except photos.PhotoError:
            return None
        if animated_gif(raw):   # kept as it is, so it plays; the thumbnail is its first frame
            return Media.objects.create(instruction=x, kind="image", content_type="image/gif", data=raw, thumb=thumb, size=len(raw),
                                        name=f.name[:200], t=timezone.now(), by=me.name)
        return Media.objects.create(instruction=x, kind="image", content_type="image/jpeg", data=jpeg, thumb=thumb, size=len(jpeg),
                                    name=f.name[:200], t=timezone.now(), by=me.name)
    if ctype in VIDEO_TYPES and f.size <= VIDEO_MAX:
        ext = {"video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov", "video/ogg": ".ogv"}[ctype]
        fn = f"{x.pk}-{uuid.uuid4().hex}{ext}"
        with open(media_dir() / fn, "wb") as out:
            for chunk in f.chunks():
                out.write(chunk)
        return Media.objects.create(instruction=x, kind="video", content_type=ctype, file=fn, size=f.size, name=f.name[:200],
                                    t=timezone.now(), by=me.name)
    return None


@require_POST
def upload(request, pk):
    """A photo or video for an instruction's steps (on the draft's editor)."""
    me, denied = _gate(request)
    if denied:
        return denied
    x = Instruction.objects.filter(pk=pk).first()
    if not x:
        raise Http404
    back = f"/instructions/{pk}/"
    if not perms.can(me, "wi.edit"):
        return HttpResponseRedirect(back + "?err=Adding+photos+and+videos+needs+Write+work+instructions.")
    n = sum(1 for f in request.FILES.getlist("files")[:20] if store_media(x, f, me))
    engine.audit(engine.Ctx(user=me), f"Work instructions: {x.doc_no}: {n} photo(s)/video(s) added")
    msg = f"{n} added: pick them on the steps they belong to." if n else "Nothing added: photos (JPEG, PNG…) and videos (MP4, WebM, MOV, 300 MB at most)."
    return HttpResponseRedirect(back + "?" + ("msg=" if n else "err=") + msg.replace(" ", "+"))


@require_GET
def media(request, mid):
    """A photo (thumb with ?size=thumb) or video. Anyone signed in on a screen may see them (the kiosk shows them)."""
    me, _ = current_person(request)
    if not me and not request.session.get("station"):   # someone signed in, or a kiosk screen set to its machine
        return HttpResponse(status=403)
    m = Media.objects.filter(pk=mid).first()
    if not m:
        raise Http404
    if m.kind == "image":
        thumb = request.GET.get("size") == "thumb" and m.thumb
        data = bytes(m.thumb) if thumb else bytes(m.data)
        r = HttpResponse(data, content_type="image/jpeg" if thumb or m.content_type not in ("image/gif",) else "image/gif")
    else:
        path = media_dir() / os.path.basename(m.file)
        if not path.is_file():
            raise Http404("The video file is missing from media/instructions/")
        r = FileResponse(open(path, "rb"), content_type=m.content_type)
    r["Cache-Control"] = "private, max-age=86400"
    return r


def by_type(items):
    """The kiosk's instructions grouped by type, in the types' order: [(label, items)], empty types left out."""
    from .models import Instruction
    groups = [(label, [d for d in items if d["x"].kind == k]) for k, label in Instruction.KINDS]
    return [(lbl, ds) for lbl, ds in groups if ds]


def kiosk_data(s):
    """The kiosk's Instructions page: what applies to this machine and the part it runs (or changes over to)."""
    from plant.models import MO
    sh = s.shift
    part = sh.mo.part if sh and sh.mo else ""
    nxt = ""
    if sh and sh.co and sh.co.get("newMo"):
        m = MO.objects.filter(pk=sh.co["newMo"]).first()
        nxt = m.part if m else ""
    who = s.me.name if s.me else ""
    items = for_station(s.machine, nxt or part, who)
    from django.utils import timezone as tz

    from maintenance.models import InventoryItem

    from .cmds import due, for_errors
    ids = {i for d in items for k in ("tools", "consumables") for i in (d["x"].extra or {}).get(k) or []}
    inv = {i.pk: i for i in InventoryItem.objects.filter(pk__in=ids)}
    codes = [e.code for e in s.current_errors()] if s.machine else []
    hits = {h["x"].pk: h["codes"] for h in for_errors(s.machine, nxt or part, codes)}
    for d in items:   # tools and consumables, a timer, who does it, and the machine error that brought it up
        e = d["x"].extra or {}
        d["tools"] = [inv[i].name for i in e.get("tools") or [] if i in inv]
        d["consumables"] = [f"{inv[i].name}" + (f" ({inv[i].location})" if inv[i].location else "") for i in e.get("consumables") or [] if i in inv]
        d["due"] = due(d["x"], s.station, sh, tz.now())
        d["request"] = d["x"].kind == "maintenance" and e.get("doer") == "request"
        d["errors"] = hits.get(d["x"].pk) or []
        d["skillWarn"] = skill_warning(d["x"], s.me or (sh.person if sh else None), tz.now()) if e.get("skills") else ""
    for d in items:
        media = {m.pk: m for m in Media.objects.filter(instruction=d["x"]).defer("data", "thumb")}
        from .formula import on_machine
        with on_machine(s.station):   # the machine's own parameters: {Machine · Glue temperature}
            filled, d["params"] = fill_steps(d["r"].steps, d["r"].params, nxt or part, part if nxt else "")
        d["steps"] = [{**st, "m": [media[i] for i in st.get("media", []) if i in media]} for st in filled]
    return {"wi": items, "wiGroups": by_type(items), "wiPart": nxt or part, "wiNext": bool(nxt),
            "wiJson": json.dumps([d["r"].pk for d in items])}


def unread(s):
    """Approved instructions for this machine and part the person signed in hasn't read (for the kiosk's banner)."""
    if not s.me or not s.machine:
        return []
    sh = s.shift
    part = sh.mo.part if sh and sh.mo else ""
    return [d for d in for_station(s.machine, part, s.me.name) if not d["read"]]


def acks_csv(request, pk):
    import csv
    me, denied = _gate(request)
    if denied:
        return denied
    x = Instruction.objects.filter(pk=pk).first()
    if not x:
        raise Http404
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{x.doc_no}-read-by.csv"'
    w = csv.writer(resp)
    w.writerow(["Document", "Revision", "Status", "Read by", "Machine", "When"])
    for a in Ack.objects.filter(revision__instruction=x).select_related("revision").order_by("revision__rev", "t"):
        w.writerow([x.doc_no, a.revision.rev, a.revision.status, a.who, a.machine, timezone.localtime(a.t).strftime("%Y-%m-%d %H:%M")])
    return resp


__all__ = ["index", "detail", "do", "upload", "preview", "media", "kiosk_data", "unread", "acks_csv", "Revision"]


def skills(request):
    """Skills and certifications: each skill, who holds it and until when, and the instructions that need it."""
    from django.utils import timezone
    from plant.models import Person
    from .skills import board
    me, denied = _gate(request)
    if denied:
        return denied
    return render(request, "instructions/skills.html", _ctx(me, board=board(timezone.now()), people=list(Person.objects.filter(active=True).order_by("name")),
                                                          today=timezone.localdate(), msg=request.GET.get("msg"), err=request.GET.get("err")))


def troubleshoot(request):
    """The troubleshooting guide's editor: every step as a tree, how often each was where an operator ended up in the
    last 30 days, and the latest runs."""
    from .models import TsRun
    from .troubleshoot import tree
    me, denied = _gate(request)
    if denied:
        return denied
    wis = list(Instruction.objects.filter(active=True).order_by("doc_no").values("pk", "doc_no", "title"))
    return render(request, "instructions/troubleshoot.html", _ctx(me, tree=tree(), wis=wis, sends=TsNode.SEND, runs=list(TsRun.objects.select_related("node")[:40]),
                                                                areas=TsNode.AREAS, msg=request.GET.get("msg"), err=request.GET.get("err")))
