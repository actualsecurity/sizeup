"""PushService (#563, docs/mobile-api.md section 4.3): registered phones, each person's choices, and the outbox.

One thread ("push-watch") looks every TICK_S at what the CAD wrote (sources.py) and compares it with push_alerts:

    a new alert             one outbox row for each phone that may have it: it sounds
    changed or ended        the same rows, rev + 1, silent: only for phones that were (or are still to be) sent it
    seen first when stale   recorded as skipped, never sent

then sends what is due, a few at a time. Nothing on a dispatch, console or ntfy path calls in here.

Restarts and the hot/cold hand-off: the outbox and push_alerts are in hub.sqlite. Only the leader works it, and a
draining task claims nothing new (close() waits for what is in flight). A row left "sending" by a process that died is
sent again under the same collapse id: still one notification, but it can sound twice (chosen over missing an alert).

Fail closed: no platform application, no sign-in, the `push` feature off or not the leader: nothing is read, written or
sent. "accepted" means SNS took it; nothing here knows what reached a phone."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from sizeup import rbac
from sizeup.fence import FencedWrite
from sizeup.push import payload, sns as snsmod, sources
from sizeup.push.store import Store

ENVIRONMENTS = ("sandbox", "production")
NOTIFICATIONS = ("authorized", "provisional", "denied", "not_determined")
CRITICAL_STATES = ("authorized", "denied", "not_determined", "not_supported")
TOKEN = re.compile(r"[0-9a-fA-F]{64,400}")
KEY = re.compile(r"[A-Za-z0-9-]{8,36}")
LOUD = ("dispatch", "prealert", "emergency")          # critical by default; a person may lower them
KINDS = (*LOUD, "aircraft", "radio")
DEFAULT_CHOICES = {"dispatch": "critical", "prealert": "critical", "emergency": "critical",
                   "aircraft": "ordinary", "radio": "off"}
RADIO_ROLES = {"viewer": "read", "dispatcher": "dispatch", "admin": "app"}   # policy min_role -> the level it needs
MAX_PHONES = 200
TICK_S = 1.0
POOL = 8
BACKOFF_S = (1, 3, 10, 30, 60)                        # then give up
UPDATE_MIN_S = 120                                    # a change or ending lives at least this long
MAX_REVS = 10                                         # a row that keeps flapping stops updating phones
KEEP_S = 2 * 86400
STALE = frozenset({"EndpointDisabled", "NotFound"})   # the token is dead: the phone is removed
RETRYABLE = frozenset({"Network", "Throttling", "ThrottledException", "InternalError"})
EXISTING = re.compile(r"Endpoint (arn:aws:sns:[^\s]+) already exists", re.I)    # SNS's own words (unproven, docs)
DEFAULT_POLICY = {"dispatch": {"on": True, "per_hour": 40}, "prealert": {"on": True, "per_hour": 30},
                  "emergency": {"on": True, "per_hour": 60}, "aircraft": {"on": True, "per_hour": 20},
                  "radio": {"on": True, "per_hour": 30, "min_role": "admin"}}
MAX_CAP = 10000


class PushError(Exception):
    """A request that can't be done: status, machine code, message (the app's error envelope)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def policy(ov) -> dict:
    """The settings' notify > devices section over the defaults; a bad value is the default. {"off": true}: all off."""
    out = {k: dict(v) for k, v in DEFAULT_POLICY.items()}
    ov = ov if isinstance(ov, dict) else {}
    for kind, cur in out.items():
        mine = ov.get(kind)
        if isinstance(mine, dict):
            if isinstance(mine.get("on"), bool):
                cur["on"] = mine["on"]
            v = mine.get("per_hour")
            if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= MAX_CAP:
                cur["per_hour"] = v
            if kind == "radio" and mine.get("min_role") in RADIO_ROLES:
                cur["min_role"] = mine["min_role"]
    if ov.get("off") is True:
        for cur in out.values():
            cur["on"] = False
    return out


def validate_policy(d) -> dict:
    """What Settings may store under notify > devices. ValueError(message) for anything else."""
    if not isinstance(d, dict) or set(d) - set(DEFAULT_POLICY) - {"off"}:
        raise ValueError("devices: off, or " + " / ".join(DEFAULT_POLICY))
    out: dict = {}
    if "off" in d:
        if not isinstance(d["off"], bool):
            raise ValueError("devices.off: true or false")
        out["off"] = d["off"]
    for kind, default in DEFAULT_POLICY.items():
        if kind not in d:
            continue
        mine = d[kind]
        if not isinstance(mine, dict) or set(mine) - set(default):
            raise ValueError(f"devices.{kind}: {', '.join(default)}")
        for k, v in mine.items():
            if k == "on" and not isinstance(v, bool):
                raise ValueError(f"devices.{kind}.on: true or false")
            if k == "min_role" and v not in RADIO_ROLES:
                raise ValueError(f"devices.{kind}.min_role: viewer, dispatcher or admin")
            if k == "per_hour" and (not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= MAX_CAP):
                raise ValueError(f"devices.{kind}.per_hour: a whole number, 1 to {MAX_CAP}")
        out[kind] = dict(mine)
    return out


class PushService:
    def __init__(self, store: Store, apps: snsmod.Apps, cad, standing: Callable[[str], dict], signin=None,
                 sns: snsmod.Sns | None = None, active: Callable[[], bool] | None = None,
                 critical_on: bool = False, settings: Callable[[], dict] | None = None,
                 draining: Callable[[], bool] | None = None, clock=time.time, log=print,
                 submit: Callable | None = None):
        """signin: the app's sign-in, the only two things asked of it: device_active(device_id) -> bool (not revoked,
        its person active) and add_revoke_hook(fn(device)). None: nothing is registered or sent.
        standing(email) -> {active, may}: the person in Settings, read only. submit(fn): runs a publish (tests: inline)."""
        self.store, self.apps, self.cad, self.standing, self.signin = store, apps, cad, standing, signin
        self.sns, self.critical_on, self.clock, self.log = sns, bool(critical_on), clock, log
        self.active = active or (lambda: False)
        self.settings = settings or (lambda: {})
        self.draining = draining or (lambda: False)
        self._submit = submit
        self._pool: ThreadPoolExecutor | None = None
        self.boot = uuid.uuid4().hex                   # which process claimed a row
        self._busy: set[tuple[str, str]] = set()       # rows being published now
        self._busy_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.problem = ""                              # the last thing that went wrong, for Health
        self.problem_at = 0.0
        self._pruned = 0.0
        if signin is not None:
            signin.add_revoke_hook(lambda device: self.unregister(str(device["id"])))

    # -- switches ---------------------------------------------------------------------------------------------------

    def ready(self) -> bool:
        return self.signin is not None and self.apps.configured()

    def on(self) -> bool:
        return self.ready() and self.active()

    def _fail(self, what: str) -> None:
        self.problem, self.problem_at = what, self.clock()
        try:
            self.log(f"push: {what}")
        except Exception:  # noqa: BLE001
            pass

    def _client(self) -> snsmod.Sns:
        if self.sns is None:
            self.sns = snsmod.Sns(self.apps.region(), self.apps.endpoint)
        return self.sns

    def _later(self, fn: Callable[[], None]) -> None:
        if self._submit is not None:
            return self._submit(fn)
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=POOL, thread_name_prefix="push-pub")
        self._pool.submit(fn)

    def _may_receive(self, device_id: str, email: str) -> dict | None:
        """The person's standing when this phone may get alerts now, else None (can't tell: None)."""
        try:
            st = self.standing(email)
            return st if st["active"] and self.signin.device_active(device_id) else None
        except Exception as e:  # noqa: BLE001
            self._fail(f"person not checked: {type(e).__name__}")
            return None

    # -- registration and choices -----------------------------------------------------------------------------------

    def choices(self, email: str) -> dict:
        r = self.store.one("SELECT choices FROM push_choices WHERE email = ?", (email.lower(),))
        return {**DEFAULT_CHOICES, **(json.loads(r["choices"]) if r else {})}

    def set_choices(self, email: str, choices: dict) -> None:
        for k in KINDS:
            allowed = ("critical", "ordinary", "off") if k in LOUD else ("ordinary", "off")
            if choices.get(k) not in allowed:
                raise PushError(400, "bad_request", f"{k}: one of {', '.join(allowed)}")
        if set(choices) != set(KINDS):
            raise PushError(400, "bad_request", "choices: " + ", ".join(KINDS))
        self.store.run("INSERT INTO push_choices (email, choices, updated) VALUES (?, ?, ?) ON CONFLICT(email) "
                       "DO UPDATE SET choices = excluded.choices, updated = excluded.updated",
                       (email.lower(), json.dumps(choices, sort_keys=True), self.clock()))

    def _radio_ok(self, may: str) -> bool:
        need = RADIO_ROLES[policy(self.settings())["radio"]["min_role"]]
        return rbac.reaches(may, need)

    def state(self, device_id: str, email: str) -> dict:
        r = self.store.one("SELECT * FROM push_phones WHERE device_id = ?", (device_id,))
        st = self.standing(email)
        return {"registered": r is not None, "environment": r["env"] if r else None,
                "notifications": r["notifications"] if r else None, "critical": r["critical"] if r else None,
                "choices": self.choices(email),
                "available": {"critical": self.critical_on, "radio": self._radio_ok(st["may"])}}

    def register(self, device_id: str, email: str, env: str, token: str, notifications: str, critical: str) -> None:
        """Register or replace this phone. PushError: not set up (503), SNS refused (502), full (409)."""
        if not self.ready() or not self.apps.app(env):
            raise PushError(503, "push_unavailable", "push is not set up on this hub")
        if not self.store.writable():                  # before SNS makes an endpoint nobody keeps
            raise FencedWrite("push: not the leader")
        app = self.apps.app(env)
        old = self.store.one("SELECT * FROM push_phones WHERE device_id = ?", (device_id,))
        if old is None and (self.store.one("SELECT COUNT(*) AS n FROM push_phones") or {"n": 0})["n"] >= MAX_PHONES:
            raise PushError(409, "push_full", "too many phones are registered")
        try:
            arn = self._endpoint(app, token, device_id)
        except snsmod.SnsError as e:
            self._fail(f"register: {e.code}")
            if e.code == "OutboundOff":
                raise PushError(503, "push_unavailable", "push is not set up on this hub") from None
            raise PushError(502, "push_failed", "the push service refused it: try again") from None
        now = self.clock()
        with self.store.locked():
            # one phone, one row: a token that moved to another sign-in stops reaching the old one
            self.store.run("DELETE FROM push_phones WHERE endpoint = ? AND device_id != ?", (arn, device_id))
            self.store.run("INSERT INTO push_phones (device_id, email, env, endpoint, app, notifications, critical, "
                           "created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE SET "
                           "email = excluded.email, env = excluded.env, endpoint = excluded.endpoint, "
                           "app = excluded.app, notifications = excluded.notifications, "
                           "critical = excluded.critical, updated = excluded.updated",
                           (device_id, email.lower(), env, arn, app, notifications, critical,
                            old["created"] if old else now, now))
        if old and old["endpoint"] != arn:
            self._delete(old["endpoint"])

    def _endpoint(self, app: str, token: str, device_id: str) -> str:
        """The SNS endpoint for this token, enabled. A token SNS already has under other attributes answers
        InvalidParameter naming the endpoint (from AWS's docs, not seen from a real SNS): that one is taken over."""
        sns = self._client()
        try:
            arn = sns.create_endpoint(app, token, device_id)
        except snsmod.SnsError as e:
            m = EXISTING.search(str(e)) if e.code == "InvalidParameter" else None
            arn = m.group(1).rstrip(".,") if m else ""
            # only an endpoint of THIS application: an ARN out of an error message is trusted no further
            if not arn.startswith(app.replace(":app/", ":endpoint/") + "/"):
                raise
        sns.set_attributes(arn, {"Token": token, "Enabled": "true", "CustomUserData": device_id})
        return arn

    def _delete(self, endpoint: str) -> None:
        def go() -> None:
            try:
                self._client().delete_endpoint(endpoint)
            except Exception as e:  # noqa: BLE001 - an orphan costs nothing: no row, so nothing is published to it
                self._fail(f"delete endpoint: {getattr(e, 'code', type(e).__name__)}")
        self._later(go)

    def unregister(self, device_id: str) -> bool:
        """Remove the phone and what is waiting for it. Never raises but FencedWrite."""
        r = self.store.one("SELECT endpoint FROM push_phones WHERE device_id = ?", (device_id,))
        if r is None:
            return False
        self.store.run("DELETE FROM push_phones WHERE device_id = ?", (device_id,))
        self.store.run("DELETE FROM push_outbox WHERE device_id = ?", (device_id,))
        self._delete(r["endpoint"])
        return True

    # -- the test alert ---------------------------------------------------------------------------------------------

    def send_test(self, key: str, device_id: str, email: str, level: str) -> dict:
        """One alert to this phone only. A repeat of the key answers what became of it."""
        if not self.ready():
            raise PushError(503, "push_unavailable", "push is not set up on this hub")
        alert = f"test:{key}"
        row = self.store.one("SELECT state, test FROM push_outbox WHERE alert = ? AND device_id = ?", (alert, device_id))
        if row is None:
            phone = self.store.one("SELECT critical FROM push_phones WHERE device_id = ?", (device_id,))
            if phone is None:
                raise PushError(409, "not_registered", "this phone is not registered for alerts")
            if level == "critical" and phone["critical"] != "authorized":
                raise PushError(409, "critical_not_allowed", "this phone has not allowed critical alerts")
            now = self.clock()
            title = "TEST: critical alert" if level == "critical" else "TEST: alert"
            self.store.run("INSERT INTO push_outbox (alert, device_id, kind, rev, phase, title, body, test, at, expires, "
                           "state, updated) VALUES (?, ?, 'dispatch', 1, 'new', ?, ?, ?, ?, ?, 'queued', ?)",
                           (alert, device_id, title, "A test from sizeup. Nothing has happened.", level, now,
                            now + sources.TTL["prealert"], now))
            row = {"state": "queued", "test": level}
        state = {"sending": "queued"}.get(row["state"], row["state"])
        return {"key": key, "level": row["test"], "state": state}

    # -- the watcher ------------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="push-watch", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(TICK_S):
            try:
                self.tick()
            except FencedWrite:
                pass                                   # no longer the leader: the next one carries on
            except Exception as e:  # noqa: BLE001 - whatever it is, it stays in push
                self._fail(f"watch: {type(e).__name__}")

    def close(self, wait_s: float = 8.0) -> None:
        """Stop claiming, and let what is in flight record its answer."""
        self._stop.set()
        end = time.monotonic() + wait_s
        while self._busy and time.monotonic() < end:
            time.sleep(0.02)

    def tick(self) -> None:
        if self._stop.is_set() or self.draining() or not self.on() or not self.store.writable():
            return
        now = self.clock()
        phones = self.store.q("SELECT * FROM push_phones")
        if not phones:
            return
        alerts, failed = sources.current(self.cad, now)
        if failed:
            self._fail("not read: " + "; ".join(failed))
        for a in alerts:
            try:
                self._reconcile(a, phones, now)
            except FencedWrite:
                raise
            except Exception as e:  # noqa: BLE001 - one bad row never stops the others
                self._fail(f"{a.kind}: {type(e).__name__}")
        self._send_due(now)
        if now - self._pruned > 3600:
            self._pruned = now
            self.store.run("DELETE FROM push_alerts WHERE created < ?", (now - KEEP_S,))
            self.store.run("DELETE FROM push_outbox WHERE updated < ?", (now - KEEP_S,))

    def _reconcile(self, a: sources.Alert, phones: list[dict], now: float) -> None:
        rec = self.store.one("SELECT * FROM push_alerts WHERE id = ?", (a.id,))
        if rec is None:
            return self._new(a, phones, now)
        if rec["skipped"] or rec["ended"] or rec["rev"] >= MAX_REVS:
            return
        if (rec["title"], rec["body"], bool(rec["ended"])) == (a.title, a.body, a.ended):
            return
        rev = rec["rev"] + 1
        expires = max(rec["expires"], now + UPDATE_MIN_S)
        phase = "ended" if a.ended else "changed"
        # a phone that has it: a silent update. One still waiting for the first: the new words, and it still sounds,
        # unless the alert is over (then there is nothing to tell it)
        if a.ended:
            self.store.run("DELETE FROM push_outbox WHERE alert = ? AND accepted_rev = 0 AND state != 'sending'", (a.id,))
        self.store.run("UPDATE push_outbox SET rev = ?, title = ?, body = ?, incident = ?, expires = ?, "
                       "phase = CASE WHEN accepted_rev = 0 AND state != 'sending' THEN 'new' ELSE ? END, "
                       "state = CASE WHEN state = 'sending' THEN state ELSE 'queued' END, attempts = 0, next_at = 0, "
                       "updated = ? WHERE alert = ? AND state IN ('queued', 'sending', 'accepted')",
                       (rev, a.title, a.body, a.incident, expires, phase, now, a.id))
        # (last, so a crash above is redone at the next look)
        self.store.run("UPDATE push_alerts SET rev = ?, title = ?, body = ?, ended = ? WHERE id = ?",
                       (rev, a.title, a.body, int(a.ended), a.id))

    def _new(self, a: sources.Alert, phones: list[dict], now: float) -> None:
        pol = policy(self.settings())[a.kind]
        skipped = ("over" if a.ended else "stale" if a.expires <= now else "off" if not pol["on"] else "")
        if not skipped:
            n = self.store.one("SELECT COUNT(*) AS n FROM push_alerts WHERE kind = ? AND skipped = '' AND created > ?",
                               (a.kind, now - 3600))
            if n and n["n"] >= pol["per_hour"]:
                skipped = "capped"
                self._fail(f"{a.kind}: over {pol['per_hour']} an hour: not sent to phones")
        if not skipped:
            for p in phones:
                st = self._may_receive(p["device_id"], p["email"])
                if (st is None or p["created"] > a.at + 1 or p["notifications"] == "denied"
                        or self.choices(p["email"])[a.kind] == "off"
                        or (a.kind == "radio" and not self._radio_ok(st["may"]))):
                    continue
                self.store.run("INSERT OR IGNORE INTO push_outbox (alert, device_id, kind, rev, phase, title, body, "
                               "incident, drill, at, expires, state, updated) VALUES (?, ?, ?, 1, 'new', ?, ?, ?, ?, ?, "
                               "?, 'queued', ?)", (a.id, p["device_id"], a.kind, a.title, a.body, a.incident,
                                                   int(a.drill), a.at, a.expires, now))
        # (after the rows: a crash between leaves no record, and the next look adds what is missing)
        self.store.run("INSERT OR IGNORE INTO push_alerts (id, kind, rev, title, body, ended, skipped, at, expires, "
                       "created) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
                       (a.id, a.kind, a.title, a.body, int(a.ended), skipped, a.at, a.expires, now))

    # -- sending ----------------------------------------------------------------------------------------------------

    def level(self, row: dict, phone: dict) -> str:
        if row["test"]:
            return payload.CRITICAL if row["test"] == "critical" else payload.ACTIVE
        if row["phase"] != "new":
            return payload.PASSIVE if row["phase"] == "ended" else payload.ACTIVE
        if row["kind"] not in LOUD or row["drill"] or self.choices(phone["email"])[row["kind"]] != "critical":
            return payload.ACTIVE
        return payload.CRITICAL if self.critical_on and phone["critical"] == "authorized" else payload.TIME_SENSITIVE

    def _send_due(self, now: float) -> None:
        # rows left in flight that nobody here is publishing (a dead process; a lease lost while recording the answer)
        for r in self.store.q("SELECT alert, device_id FROM push_outbox WHERE state = 'sending'"):
            with self._busy_lock:
                if (r["alert"], r["device_id"]) not in self._busy:
                    self.store.run("UPDATE push_outbox SET state = 'queued' WHERE alert = ? AND device_id = ? AND "
                                   "state = 'sending'", (r["alert"], r["device_id"]))
        self.store.run("UPDATE push_outbox SET state = 'expired', updated = ? WHERE state = 'queued' AND expires <= ?",
                       (now, now))
        order = "CASE kind WHEN 'emergency' THEN 0 WHEN 'dispatch' THEN 1 WHEN 'prealert' THEN 2 ELSE 3 END"
        rows = self.store.q(f"SELECT * FROM push_outbox WHERE state = 'queued' AND next_at <= ? "
                            f"ORDER BY (phase != 'new'), {order}, updated LIMIT ?", (now, MAX_PHONES * 2))
        for row in rows:
            key = (row["alert"], row["device_id"])
            with self._busy_lock:
                if key in self._busy:
                    continue
                self._busy.add(key)
            try:
                self.store.run("UPDATE push_outbox SET state = 'sending', claimed_by = ? WHERE alert = ? AND "
                               "device_id = ?", (self.boot, *key))
                self._later(lambda row=row: self._publish(row))
            except BaseException:
                with self._busy_lock:
                    self._busy.discard(key)
                raise

    def _publish(self, row: dict) -> None:
        key = (row["alert"], row["device_id"])
        try:
            phone = self.store.one("SELECT * FROM push_phones WHERE device_id = ?", (row["device_id"],))
            if phone is None or self._may_receive(phone["device_id"], phone["email"]) is None:
                self.store.run("DELETE FROM push_outbox WHERE alert = ? AND device_id = ?", key)
                return
            if row["expires"] <= self.clock():
                return self._settle(row, "expired", "")
            level = self.level(row, phone)
            try:
                self._client().publish(phone["endpoint"], payload.message(row, level, phone["env"]),
                                       payload.attributes(row, level, phone["env"], self.clock()))
            except snsmod.SnsError as e:
                return self._refused(row, phone, e)
            self._settle(row, "accepted", "")
        except FencedWrite:
            pass                                       # the next leader finds it "sending" and sends it
        except Exception as e:  # noqa: BLE001
            self._fail(f"send: {type(e).__name__}")
            try:
                self._settle(row, "failed", type(e).__name__)
            except Exception:  # noqa: BLE001
                pass
        finally:
            with self._busy_lock:
                self._busy.discard(key)

    def _settle(self, row: dict, state: str, error: str) -> None:
        """Record what became of rev row["rev"]. The alert may have changed while it was in flight: then the newer words
        are queued, silent if this one was accepted."""
        key = (row["alert"], row["device_id"])
        with self.store.locked():
            now = self.clock()
            done = self.store.run("UPDATE push_outbox SET state = ?, error = ?, updated = ?, accepted_rev = "
                                  "CASE WHEN ? = 'accepted' THEN rev ELSE accepted_rev END WHERE alert = ? AND "
                                  "device_id = ? AND rev = ?", (state, error, now, state, *key, row["rev"]))
            if not done:
                self.store.run("UPDATE push_outbox SET state = 'queued', phase = CASE WHEN ? = 'accepted' AND "
                               "phase = 'new' THEN 'changed' ELSE phase END, accepted_rev = CASE WHEN ? = 'accepted' "
                               "THEN ? ELSE accepted_rev END WHERE alert = ? AND device_id = ?",
                               (state, state, row["rev"], *key))

    def _refused(self, row: dict, phone: dict, e: snsmod.SnsError) -> None:
        key = (row["alert"], row["device_id"])
        if e.code in STALE:
            self._fail("a phone's token is dead: removed")
            # only THIS registration: the phone may have registered again meanwhile
            if self.store.run("DELETE FROM push_phones WHERE device_id = ? AND endpoint = ? AND updated = ?",
                              (phone["device_id"], phone["endpoint"], phone["updated"])):
                self.store.run("DELETE FROM push_outbox WHERE device_id = ?", (phone["device_id"],))
                self._delete(phone["endpoint"])
            return
        attempts = row["attempts"] + 1
        if (e.code in RETRYABLE or e.status >= 500) and attempts <= len(BACKOFF_S):
            self.store.run("UPDATE push_outbox SET state = 'queued', attempts = ?, next_at = ?, error = ? WHERE "
                           "alert = ? AND device_id = ?",
                           (attempts, self.clock() + BACKOFF_S[attempts - 1], e.code, *key))
            return
        self._fail(f"not accepted: {e.code}")
        self._settle(row, "failed", e.code)

    # -- what an admin sees -----------------------------------------------------------------------------------------

    def health_row(self) -> dict | None:
        """Settings > Station > Health's "Phone alerts" row (admins only), None while the feature is off."""
        if not self.active():
            return None
        row = {"key": "push", "label": "Phone alerts (app)", "at": None, "state": "ok", "why": ""}
        if not self.ready():
            return {**row, "state": "not configured",
                    "why": "No push application or no app sign-in on this hub"}
        try:
            now = self.clock()
            phones = self.store.q("SELECT email, critical FROM push_phones ORDER BY email")
            without = sorted({p["email"] for p in phones if p["critical"] != "authorized"})
            lost = self.store.one("SELECT COUNT(*) AS n, MAX(updated) AS at FROM push_outbox WHERE "
                                  "state IN ('failed', 'expired') AND updated > ?", (now - 3600,)) or {"n": 0}
            why = [f"{len(phones)} phone(s)", "critical on" if self.critical_on else "critical off (time-sensitive)"]
            if without:
                names = [e.split("@")[0] for e in without[:10]]
                why.append(f"critical not allowed: {', '.join(names)}" + (" …" if len(without) > 10 else ""))
            if lost.get("n"):
                why.append(f"{lost['n']} alert(s) not sent in the last hour")
            bad = bool(lost.get("n")) or (self.problem and now - self.problem_at < 3600)
            if bad and self.problem:
                why.append(self.problem)
            return {**row, "state": "error" if bad else "ok", "why": " · ".join(why), "at": lost.get("at")}
        except Exception as e:  # noqa: BLE001
            return {**row, "state": "error", "why": type(e).__name__}


_service: PushService | None = None


def install(service: PushService | None) -> None:
    """The routes are plain functions with no hub object to hold the service: the hub's start installs it once."""
    global _service
    _service = service


def installed() -> PushService | None:
    return _service
