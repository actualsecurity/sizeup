"""The hub's hook (sizeup/app.py make_server). Builds the service; reads and writes nothing. Without the app's sign-in,
a platform application, the master switch and the `push` feature it stays idle."""
from __future__ import annotations

from pathlib import Path

from sizeup import notify
from sizeup.cad.settings import NOTIFY_SECTION
from sizeup.push import service, sns
from sizeup.push.store import Store


def _has_log(store: Store) -> bool:
    """Is there a log of sends from before? Read only: a hub that never had one starts nothing."""
    try:
        with store.aside() as q:
            return bool(q("SELECT 1 AS x FROM sqlite_master WHERE name = 'push_sends'"))
    except Exception:  # noqa: BLE001
        return False


def wire(app, switches, signin=None, draining=None, log=print, env=None):
    """signin: the app's sign-in service (device_active, session_live, add_revoke_hook, has_alerts), or None: push stays off.
    switches: api.v1 Switches. draining: () -> bool, the server is handing over."""
    cfg, cad = app.cfg, app.cad
    if not cfg.cad_db:
        return None
    store = Store(Path(cfg.cad_db).parent / "hub.sqlite", may_write=app.fence.ok if app.fence is not None else None)
    svc = service.PushService(
        store, sns.Apps.from_env(env), cad, cad.settings.standing_readonly, signin=signin,
        active=lambda: switches.allows("push"), respond=lambda: switches.allows("responders"),
        notice=lambda iid: cad.store.notice(int(iid)), timing=lambda: switches.allows("alert_times"),
        critical_on=cfg.mobile_critical_alerts,
        settings=lambda: (cad.settings.section(NOTIFY_SECTION) or {}).get("devices") or {},
        draining=draining, log=log)
    service.install(svc)
    notify.on_told = svc.ntfy_told
    page = getattr(getattr(app, "prealert", None), "page", None)    # the incoming-page button: what it says was sent
    if page is not None:
        page.delivery = svc.delivery
    cad.alarms.on_push = svc.due           # (does nothing, and writes nothing, while push is off)
    if signin is not None:                 # (#1252: a phone with working alerts is not signed out for being idle)
        signin.has_alerts = svc.working
    health = getattr(app, "health", None)
    if health is not None and getattr(health, "feeds", None) is not None:
        rows = health.feeds
        health.feeds = lambda: rows() + [r for r in [svc.health_row()] if r] + svc.time_rows()
    if svc.ready() or _has_log(store):      # (with push switched off the alert times of before still age out)
        svc.start()
    return svc
