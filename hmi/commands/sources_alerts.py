"""Incoming data sources and downtime alerts (contacts, digests, tests)."""
import re

from hmi.engine import Need, audit, cmd, need
from plant import netsafety
from plant.models import Machine, PlantSettings
from plant.util import ms


def _src_json(x):
    from hmi import inbound
    return {"id": x.id, "name": x.name, "kind": x.kind, "line": x.line, "mode": x.mode, "url": x.url, "every": x.every,
            "mapping": x.mapping or {}, "enabled": x.enabled, "hasKey": bool(x.key_hash), "lastAt": ms(x.last_at), "lastOk": x.last_ok,
            "lastMsg": x.last_msg, "received": x.received, "sample": x.sample, "fields": inbound.field_paths(x.sample or {})}


@cmd("srcList", "connections.edit")
def src_list(p, ctx):
    from hmi.models import DataSource
    return {"data": [_src_json(x) for x in DataSource.objects.all()]}


@cmd("srcSave", "connections.edit")
def src_save(p, ctx):
    from hmi import inbound
    from hmi.models import DataSource
    f = p.get("src") if isinstance(p.get("src"), dict) else {}
    x = DataSource.objects.filter(pk=f.get("id")).first() if f.get("id") else DataSource()
    need(x is not None, "That data source no longer exists.")
    name = str(f.get("name") or "").strip()
    need(inbound.NAME_RE.match(name), "Name the source with 2 to 60 letters, numbers, - or _ (it becomes part of its address), for example vision-barbara.")
    need(not DataSource.objects.filter(name__iexact=name).exclude(pk=x.pk).exists(), f"There is already a data source named {name}.")
    kind = f.get("kind") if f.get("kind") in ("qc", "readings") else "qc"
    mode = f.get("mode") if f.get("mode") in ("push", "poll") else "push"
    line = str(f.get("line") or "").strip()
    need(not line or Machine.objects.filter(name=line).exists(), "Pick a line from the list.")
    url = str(f.get("url") or "").strip()
    if mode == "poll":
        need(url, "Type the address to collect the data from.")
        try:
            url = netsafety.check_url(url, "The data source address")
        except netsafety.NotPrivate as e:
            raise Need(str(e))
    try:
        every = max(10, min(86400, int(float(f.get("every") or 60))))
    except (TypeError, ValueError):
        every = 60
    allowed = set(inbound.MEASURES) | {"time", "line", "part", "mo", "passed", "units", "id", "fields"}
    mapping = {}
    for k, v in (f.get("mapping") or {}).items() if isinstance(f.get("mapping"), dict) else []:
        if k not in allowed:
            continue
        if k == "fields":
            mapping[k] = [str(i).strip()[:120] for i in (v if isinstance(v, list) else str(v).split(",")) if str(i).strip()][:50]
        elif str(v or "").strip():
            mapping[k] = str(v).strip()[:120]
    if mapping.get("units") not in (None, "in", "mm"):
        mapping.pop("units")
    new = not x.pk
    x.name, x.kind, x.mode, x.line, x.url, x.every, x.mapping = name, kind, mode, line, url if mode == "poll" else "", every, mapping
    x.enabled = f.get("enabled") is not False
    key = None
    if mode == "push" and not x.key_hash:
        key = inbound.new_key()
        x.key_hash = inbound.key_hash(key)
    x.next_poll = None
    x.save()
    audit(ctx, f"{'Added' if new else 'Changed'} data source {name} ({kind}, {mode})")
    return {"msg": f"Data source {name} saved.", "data": _src_json(x), "key": key}


@cmd("srcNewKey", "connections.edit")
def src_new_key(p, ctx):
    from hmi import inbound
    from hmi.models import DataSource
    x = DataSource.objects.filter(pk=p.get("id")).first()
    need(x, "That data source no longer exists.")
    key = inbound.new_key()
    x.key_hash = inbound.key_hash(key)
    x.save(update_fields=["key_hash"])
    audit(ctx, f"New key for data source {x.name}")
    return {"msg": "New key made. The old key stops working now.", "key": key, "data": _src_json(x)}


@cmd("srcDelete", "connections.edit")
def src_delete(p, ctx):
    from hmi.models import DataSource
    x = DataSource.objects.filter(pk=p.get("id")).first()
    need(x, "That data source no longer exists.")
    name = x.name
    x.delete()  # data it already sent is kept (marked with the source's name)
    audit(ctx, f"Removed data source {name}")
    return {"msg": f"Data source {name} removed. The data it already sent is kept."}


@cmd("srcTest", "connections.edit")
def src_test(p, ctx):
    """Collect once without storing (poll), or show what the last data received would be read as (push)."""
    from hmi import inbound, integrations
    from hmi.models import DataSource
    x = DataSource.objects.filter(pk=p.get("id")).first()
    need(x, "Save the data source first.")
    if x.mode == "poll":
        try:
            data = integrations.get_json(x.url)
        except integrations.ConnError as e:
            raise Need(str(e))
        items = data if isinstance(data, list) else (data.get("items") or data.get("data") or data.get("results") or [data]) if isinstance(data, dict) else []
        sample = items[-1] if items and isinstance(items[-1], dict) else None
        if sample:
            x.sample = {k: v for k, v in list(sample.items())[:60]}
            x.save(update_fields=["sample"])
        return {"data": {"count": len(items), "preview": inbound.preview(x, items[-10:]), "src": _src_json(x)}}
    need(x.sample, "Nothing received yet. Send a test from the other system, then try again.")
    return {"data": {"count": 1, "preview": inbound.preview(x, x.sample), "src": _src_json(x)}}


def _contact_json(c):
    return {"id": c.id, "name": c.name, "email": c.email, "phone": c.phone, "lines": c.lines or [], "downAfter": c.down_after,
            "notifyBack": c.notify_back, "qcLate": c.qc_late, "qcFail": c.qc_fail, "pmDue": c.pm_due, "digest": c.digest, "lowStock": c.low_stock, "active": c.active}


@cmd("alertInfo", "alerts.edit")
def alert_info(p, ctx):
    from plant import liveconfig

    from hmi.models import AlertContact, AlertLog
    info = liveconfig.info()
    return {"data": {"contacts": [_contact_json(c) for c in AlertContact.objects.all()], "smtp": info["smtp"], "sms": info["sms"],
                     "digestAt": _digest()["at"], "digest": _digest(),
                     "log": [{"t": ms(x.t), "kind": x.kind, "line": x.line, "contact": x.contact, "channel": x.channel, "to": x.to, "ok": x.ok,
                              "msg": x.msg} for x in AlertLog.objects.exclude(channel="none")[:40]]}}


@cmd("alertContactSave", "alerts.edit")
def alert_contact_save(p, ctx):
    from hmi import alerts
    from hmi.models import AlertContact
    f = p.get("contact") if isinstance(p.get("contact"), dict) else {}
    c = AlertContact.objects.filter(pk=f.get("id")).first() if f.get("id") else AlertContact()
    need(c is not None, "That person is no longer on the list.")
    name = str(f.get("name") or "").strip()[:120]
    need(name, "Type the person's name.")
    email = str(f.get("email") or "").strip()[:200]
    need(not email or alerts.EMAIL_RE.match(email), f"{email} doesn't look like an email address.")
    try:
        phone = alerts.phone_e164(f.get("phone"))
    except alerts.AlertError as e:
        raise Need(str(e))
    need(email or phone, "Enter an email address, a mobile number, or both.")
    names = set(Machine.objects.values_list("name", flat=True))
    lines = [x for x in (f.get("lines") or []) if x in names] if isinstance(f.get("lines"), list) else []
    def minutes(v, default):
        try:
            return max(0, min(1440, int(float(v if v not in (None, "") else default))))
        except (TypeError, ValueError):
            return default
    after = minutes(f.get("downAfter"), 15)   # 0 = not told about stops
    c.name, c.email, c.phone, c.lines, c.down_after = name, email, phone, lines, after
    c.qc_late = minutes(f.get("qcLate"), 0)   # 0 = not told about overdue QC checks
    c.qc_fail, c.pm_due, c.digest, c.low_stock = bool(f.get("qcFail")), bool(f.get("pmDue")), bool(f.get("digest")), bool(f.get("lowStock"))
    need(not c.digest or email, "The daily digest goes by email: enter an email address.")
    need(after or c.qc_late or c.qc_fail or c.pm_due or c.digest or c.low_stock, "Pick at least one thing to tell this person about.")
    c.notify_back, c.active = f.get("notifyBack") is not False, f.get("active") is not False
    c.save()
    audit(ctx, f"Downtime alerts: saved {name}")
    return {"msg": f"{name} saved.", "data": _contact_json(c)}


def _digest():
    """The daily report settings and the choices, for Admin › Alerts."""
    from hmi import digest as report
    cfg = report.config()
    return {**cfg, "choices": [{"k": k, "name": n, "what": w, "on": k in cfg["sections"]} for k, n, w in report.SECTIONS],
            "periods": report.PERIODS}


@cmd("digestSet", "alerts.edit")
def digest_set(p, ctx):
    """Admin › Alerts › Daily report: when it goes out (blank = off), what's in it, the period it covers, its subject
    and a note at the top."""
    import re

    from hmi import digest as report
    at = str(p.get("at") or "").strip()
    need(not at or re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", at), "Type the time like 06:30.")
    cfg = report.config()
    if "sections" in p:   # the builder; a form with only the time keeps what's in it
        secs = [k for k in report.KEYS if k in (p.get("sections") or [])]
        need(secs, "Tick at least one section for the report.")
        period = str(p.get("period") or "last24")
        need(period in dict(report.PERIODS), "Pick the period the report covers.")
        subject, note = str(p.get("subject") or "").strip(), str(p.get("note") or "").strip()
        need(len(subject) <= 120, "Keep the subject under 120 characters.")
        need(len(note) <= 2000, "Keep the note under 2,000 characters.")
        cfg.update(sections=secs, period=period, subject=subject, note=note)
    cfg["at"] = at
    st = PlantSettings.load()
    st.settings = {**st.settings, "digest": cfg}
    st.save(update_fields=["settings"])
    audit(ctx, f"Daily report: {('at ' + at) if at else 'off'}; {', '.join(cfg['sections'])}; {cfg['period']}")
    return {"msg": f"Saved. The daily report goes out at {at}." if at else "Saved. The daily report is off (no send time)."}


@cmd("digestSend", "alerts.edit")
def digest_send(p, ctx):
    """Send the digest now to the people who get it (to check how it looks)."""
    from hmi import alerts
    from hmi.models import AlertContact
    people = list(AlertContact.objects.filter(active=True, digest=True).exclude(email=""))
    need(people or p.get("to"), "Nobody gets the daily report yet: tick it for someone with an email address, or type an address to send a test to.")
    subject, body = alerts.digest(ctx.now)
    to = str(p.get("to") or "").strip()
    if to:   # just to one address, to see how it looks
        need("@" in to and len(to) <= 200, "Type an email address to send the test to.")
        res = alerts.deliver(ctx.by or "test", to, "", subject, body, "digest", stop_key=f"digest-test|{ms(ctx.now)}")
        bad = [r for r in res if not r["ok"]]
        need(not bad, f"Not sent: {bad[0]['msg']}" if bad else "")
        return {"msg": f"Report sent to {to}."}
    res = [r for c in people for r in alerts.deliver(c.name, c.email, "", subject, body, "digest", stop_key=f"digest-test|{ms(ctx.now)}")]
    bad = [r for r in res if not r["ok"]]
    need(not bad, f"Not sent: {bad[0]['msg']}" if bad else "")
    return {"msg": f"Report sent to {len(res)} {'person' if len(res) == 1 else 'people'}."}


@cmd("alertContactDelete", "alerts.edit")
def alert_contact_delete(p, ctx):
    from hmi.models import AlertContact
    c = AlertContact.objects.filter(pk=p.get("id")).first()
    need(c, "That person is no longer on the list.")
    c.delete()
    audit(ctx, f"Downtime alerts: removed {c.name}")
    return {"msg": f"{c.name} removed."}


@cmd("alertToggle", "alerts.edit")
def alert_toggle(p, ctx):
    """Turn one person's downtime alerts on or off without changing anything else (Admin › Alerts)."""
    from hmi.models import AlertContact
    c = AlertContact.objects.filter(pk=p.get("id")).first()
    need(c, "That person is no longer on the list.")
    c.active = bool(p.get("on"))
    c.save(update_fields=["active"])
    audit(ctx, f"Downtime alerts for {c.name} turned {'on' if c.active else 'off'}")
    return {"msg": f"Alerts for {c.name} {'on' if c.active else 'off'}."}


@cmd("alertTest", "alerts.edit")
def alert_test(p, ctx):
    from hmi import alerts
    from hmi.models import AlertContact
    c = AlertContact.objects.filter(pk=p.get("id")).first()
    need(c, "Save the person first.")
    res = alerts.deliver(c.name, c.email, c.phone, "Production Suite test", f"Test message from Production Suite, sent by {ctx.by}. "
                         "Downtime alerts will look like this.", "test")
    need(res, "This person has no email or mobile number.")
    bad = [r for r in res if not r["ok"]]
    if bad:
        raise Need("; ".join(f"{r['channel']} to {r['to']}: {r['msg']}" for r in bad))
    return {"msg": "Test sent: " + ", ".join(f"{r['channel']} to {r['to']}" for r in res)}


@cmd("alertConfigSave", "alerts.edit")
def alert_config_save(p, ctx):
    from plant import liveconfig
    from plant.liveconfig import TEXT_RE

    from hmi import alerts
    group = p.get("group")
    f = p.get("fields") if isinstance(p.get("fields"), dict) else {}
    if group == "smtp":
        host = str(f.get("host") or "").strip()
        need(re.match(r"^[A-Za-z0-9._-]{1,253}$", host), "Type the mail server's name or address.")
        port = str(f.get("port") or "25").strip()
        need(port.isdigit() and 0 < int(port) < 65536, "Use a port number like 25, 587 or 465.")
        sec = f.get("security") if f.get("security") in ("starttls", "ssl", "none") else "starttls"
        frm = str(f.get("from") or "").strip()
        need(alerts.EMAIL_RE.match(frm), "Type the address messages come from, e.g. plant-alerts@yourcompany.com.")
        user = str(f.get("user") or "").strip()
        pw = str(f.get("password") or "")
        need(not user or TEXT_RE.match(user), "That user name has a character the settings file can't hold.")
        need(not pw or TEXT_RE.match(pw), "That password has a character the settings file can't hold (a line break or a double quote).")
        internet = bool(f.get("internet"))
        if not internet:
            try:
                netsafety.check_host(host, "The mail server")
            except netsafety.NotPrivate as e:
                raise Need(f"{e} If your mail server is a cloud service (for example Office 365), tick \"the mail server is on the internet\".")
        changes = {"ALERT_SMTP_HOST": host, "ALERT_SMTP_PORT": port, "ALERT_SMTP_SECURITY": sec, "ALERT_FROM": frm,
                   "ALERT_SMTP_USER": user or None, "ALERT_SMTP_INTERNET": "1" if internet else None}
        if pw:
            changes["ALERT_SMTP_PASSWORD"] = pw
        elif not user:
            changes["ALERT_SMTP_PASSWORD"] = None
        liveconfig.save(changes)
        audit(ctx, f"Downtime alerts: mail server set to {host}:{port}" + (" (internet)" if internet else ""))
        return {"msg": "Mail server saved. Use Send a test on a person to check it.", "data": liveconfig.info()}
    if group == "sms":
        sid = str(f.get("sid") or "").strip()
        need(re.match(r"^AC[0-9a-fA-F]{32}$", sid), "The Twilio Account SID starts with AC followed by 32 letters and numbers.")
        tok = str(f.get("token") or "").strip()
        need(tok or liveconfig.info()["sms"]["hasToken"], "Type the Twilio auth token.")
        need(not tok or re.match(r"^[0-9a-zA-Z]{20,64}$", tok), "That doesn't look like a Twilio auth token.")
        try:
            frm = alerts.phone_e164(f.get("from"))
        except alerts.AlertError as e:
            raise Need(str(e))
        need(frm, "Type the Twilio phone number texts come from.")
        liveconfig.save({"TWILIO_SID": sid, "TWILIO_FROM": frm, **({"TWILIO_TOKEN": tok} if tok else {})})
        audit(ctx, "Downtime alerts: Twilio text messages set up")
        return {"msg": "Twilio saved. Use Send a test on a person to check it.", "data": liveconfig.info()}
    if group in ("smtp-remove", "sms-remove"):
        keys = (["ALERT_SMTP_HOST", "ALERT_SMTP_PORT", "ALERT_SMTP_SECURITY", "ALERT_SMTP_USER", "ALERT_SMTP_PASSWORD", "ALERT_FROM", "ALERT_SMTP_INTERNET"]
                if group == "smtp-remove" else ["TWILIO_SID", "TWILIO_TOKEN", "TWILIO_FROM"])
        liveconfig.save({k: None for k in keys})
        audit(ctx, f"Downtime alerts: {'mail server' if group == 'smtp-remove' else 'Twilio'} removed")
        return {"msg": "Removed.", "data": liveconfig.info()}
    raise Need("Unknown setting.")
