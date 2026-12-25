"""PushService (#563, docs/mobile-api.md section 4.3): registered phones, each person's choices, and the outbox.

The rule: a new call, pre-alert or mayday reaches every phone that should get it, with its sound, or an admin can see
that it did not. A duplicate is better than a miss.

One thread ("push-watch") looks every TICK_S at what the CAD wrote (sources.py) and compares it with push_alerts:

    a new alert             one outbox row for each phone that may have it
    changed or ended        the same rows, rev + 1: silent for a phone that was sent it, still sounding for one that wasn't
    reopened, escalated     it sounds again
    merged into another     carried over to that one; never "Cancelled"
    not to be sent          recorded with why (stale, late, switched off, capped), and counted in Health

Sending picks the most urgent row each time a slot is free (POOL, and RESERVED more for emergencies only). Everything
but a few permanent refusals is tried again until the alert expires. A phone SNS rejects is marked, not deleted.

Restarts and the hot/cold hand-off: the outbox and push_alerts are in hub.sqlite. Only the leader works it, and a
draining task sends nothing new. A row left "sending" by a process that died is sent again under the same collapse id:
still one notification, but it can sound twice (chosen over missing an alert).

Fail closed: no platform application, no sign-in, the `push` feature off or not the leader: nothing is read, written or
sent. "accepted" means SNS took it; nothing here knows what reached a phone."""
from __future__ import annotations

import dataclasses
import json
import re
import threading
import time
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
POOL = 16                                             # publishes at once ...
RESERVED = 8                                          # ... and this many more that only an emergency may use
BACKOFF_S = (1, 2, 5, 10, 20, 30)                     # then every 30 s, until the alert expires
UPDATE_MIN_S = 120                                    # a change or ending lives at least this long
MAX_REVS = 10                                         # a row that keeps flapping stops updating (never its end)
KEEP_S = 2 * 86400                                    # sends; what was composed is kept longer than a gap is read back
DISABLED_KEEP_S = 7 * 86400                           # a rejected phone that never registered again
GAP_MAX_S = 7 * 86400                                 # how far back a gap in watching is counted
LOOKED_EVERY_S = 60                                   # how often the watcher's last look is written down
LONG_EVERY_S = 300                                    # a reader that owes a long stretch is asked for it this often
RESOUND_S = 600                                       # reopened this soon after it last sounded: updated silently
SEEN_S = 86400                                        # how far back Health counts what was not sent
CAPPED_KINDS = ("aircraft", "radio")                  # no cap drops a call, a pre-alert or an emergency
STALE = frozenset({"EndpointDisabled", "NotFound"})   # SNS rejects the phone (or everything, if the key is bad)
PERMANENT = frozenset({"InvalidParameter", "InvalidParameterValue", "ValidationError"})   # the message itself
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
        standing(email) -> {active, may}: the person in Settings, read only. submit(fn): runs a publish (tests)."""
        self.store, self.apps, self.cad, self.standing, self.signin = store, apps, cad, standing, signin
        self.sns, self.critical_on, self.clock, self.log = sns, bool(critical_on), clock, log
        self.active = active or (lambda: False)
        self.settings = settings or (lambda: {})
        self.draining = draining or (lambda: False)
        self._submit = submit or (lambda fn: threading.Thread(target=fn, name="push-pub", daemon=True).start())
        self._busy: dict[tuple[str, str], str] = {}    # rows being published now -> their kind
        self._busy_lock = threading.Lock()
        self._pick_lock = threading.Lock()
        self._picking = threading.local()
        self._endpoint_lock = threading.RLock()        # a queued delete never removes a registration made since
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.problem = ""                              # the last thing that went wrong, for Health
        self.problem_at = 0.0
        self._pruned = 0.0
        self._looked: dict[str, float] = {}            # per reader: its last look at the CAD that read everything
        self._looked_saved: dict[str, float] = {}
        self._long_next: dict[str, float] = {}         # per reader: when it may next be asked for a long stretch
        self._owes: set[str] = set()                   # readers asked for less than they owe this time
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

    def _may(self, device_id: str, email: str) -> tuple[bool | None, str]:
        """(may this phone get alerts: yes, no, or None: can't tell now; the person's level)."""
        try:
            st = self.standing(email)
            return bool(st["active"] and self.signin.device_active(device_id)), st["may"]
        except Exception as e:  # noqa: BLE001
            self._fail(f"person not checked: {type(e).__name__}")
            return None, ""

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
        """Register or replace this phone (the app does so at every launch). PushError: not set up (503), SNS refused
        (502), full (409)."""
        if not self.ready() or not self.apps.app(env):
            raise PushError(503, "push_unavailable", "push is not set up on this hub")
        if not self.store.writable():                  # before SNS makes an endpoint nobody keeps
            raise FencedWrite("push: not the leader")
        app = self.apps.app(env)
        with self._endpoint_lock:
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
                for other in self.store.q("SELECT device_id FROM push_phones WHERE endpoint = ? AND device_id != ?",
                                          (arn, device_id)):
                    self.store.run("DELETE FROM push_phones WHERE device_id = ?", (other["device_id"],))
                    self.store.run("DELETE FROM push_outbox WHERE device_id = ?", (other["device_id"],))
                self.store.run("INSERT INTO push_phones (device_id, email, env, endpoint, app, notifications, critical, "
                               "created, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id) DO UPDATE "
                               "SET email = excluded.email, env = excluded.env, endpoint = excluded.endpoint, "
                               "app = excluded.app, notifications = excluded.notifications, disabled = NULL, "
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
                with self._endpoint_lock:
                    if self.store.one("SELECT 1 AS x FROM push_phones WHERE endpoint = ?", (endpoint,)) is None:
                        self._client().delete_endpoint(endpoint)
            except Exception as e:  # noqa: BLE001 - an orphan costs nothing: no row, so nothing is published to it
                self._fail(f"delete endpoint: {getattr(e, 'code', type(e).__name__)}")
        self._submit(go)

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
            self.store.run("INSERT INTO push_outbox (alert, device_id, push_id, kind, rev, sound_rev, title, body, test, "
                           "at, expires, state, updated) VALUES (?, ?, ?, 'dispatch', 1, 1, ?, ?, ?, ?, ?, 'queued', ?)",
                           (alert, device_id, alert, title, "A test from sizeup. Nothing has happened.", level, now,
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

    def close(self, wait_s: float = 3.0) -> None:
        """Start nothing new, and give what is in flight a moment to record its answer (daemon threads: a slow SNS
        never holds up the shutdown; the next leader sends again what was not recorded)."""
        self._stop.set()
        end = time.monotonic() + wait_s
        while self._busy and time.monotonic() < end:
            time.sleep(0.02)

    def _may_send(self) -> bool:
        return not self._stop.is_set() and not self.draining() and self.on() and self.store.writable()

    def tick(self) -> None:
        if not self._may_send():
            return
        now = self.clock()
        phones = self.store.q("SELECT * FROM push_phones")
        if not phones:
            return
        self._owes.clear()
        alerts, failed = sources.current(self.cad, now, lambda name: self._since(name, now))
        held = {f.split(":")[0] for f in failed}
        if failed:
            self._fail("not read: " + "; ".join(failed))
        waiting: set[str] = set()                      # survivors of a merge that waits for a send in flight
        for a in sorted(alerts, key=lambda a: not a.merged_into):      # carried over before the survivor is looked at
            try:
                if a.id in waiting:
                    continue
                if self._reconcile(a, phones, now) is False:
                    waiting.add(a.merged_into)
                    held.update(sources.KIND_READERS[a.kind])
            except FencedWrite:
                raise
            except Exception as e:  # noqa: BLE001 - one bad row never stops the others
                held.update(sources.KIND_READERS[a.kind])
                self._fail(f"{a.kind}: {type(e).__name__}")
        for read in sources.READERS:                   # (else its same stretch is read again)
            if read.__name__ not in held | self._owes:
                self._saw(read.__name__, now)
        # rows left in flight that nobody here is publishing (a dead process; a lease lost while recording the answer)
        for r in self.store.q("SELECT alert, device_id FROM push_outbox WHERE state = 'sending'"):
            with self._busy_lock:
                if (r["alert"], r["device_id"]) not in self._busy:
                    self.store.run("UPDATE push_outbox SET state = 'queued' WHERE alert = ? AND device_id = ? AND "
                                   "state = 'sending'", (r["alert"], r["device_id"]))
        self.store.run("UPDATE push_outbox SET state = 'expired', updated = ? WHERE state = 'queued' AND expires <= ?",
                       (now, now))
        self._pick()
        if now - self._pruned > 3600:
            self._pruned = now
            self._prune(now)

    def _since(self, name: str, now: float) -> float:
        """How far back a reader reads: the usual window, or back to its last good look when that was longer ago (the
        hub was down, push was off, or it was broken): what came in then is too old to send, and is counted. The long
        read holds the CAD's lock, so a reader that keeps failing is given it only every LONG_EVERY_S."""
        if name not in self._looked:
            r = self.store.one("SELECT at FROM push_state WHERE key = ?", (f"looked:{name}",))
            self._looked[name] = self._looked_saved[name] = r["at"] if r else 0.0
        looked, usual = self._looked[name], now - sources.LOOK_S
        want = max(min(usual, looked - LOOKED_EVERY_S), now - GAP_MAX_S) if looked else usual
        if want >= usual:
            return want
        if now < self._long_next.get(name, 0.0):
            self._owes.add(name)
            return usual
        self._long_next[name] = now + LONG_EVERY_S
        return want

    def _saw(self, name: str, now: float) -> None:
        self._looked[name] = now
        if now - self._looked_saved.get(name, 0.0) >= LOOKED_EVERY_S:
            self.store.run("INSERT INTO push_state (key, at) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
                           "at = excluded.at", (f"looked:{name}", now))
            self._looked_saved[name] = now

    def _prune(self, now: float) -> None:
        self.store.run("DELETE FROM push_alerts WHERE created < ?", (now - GAP_MAX_S - 86400,))
        self.store.run("DELETE FROM push_outbox WHERE updated < ?", (now - KEEP_S,))
        phones = (self.store.one("SELECT COUNT(*) AS n FROM push_phones") or {"n": 0})["n"]
        dead = self.store.q("SELECT device_id FROM push_phones WHERE disabled < ?", (now - DISABLED_KEEP_S,))
        if len(dead) * 2 <= phones:                    # most of them at once is a fault of ours, not dead phones
            for p in dead:
                self.unregister(p["device_id"])

    # -- what there is to tell --------------------------------------------------------------------------------------

    def _record(self, a: sources.Alert, now: float, skipped: str = "", push_id: str = "") -> None:
        self.store.run("INSERT OR IGNORE INTO push_alerts (id, push_id, kind, rev, sound_rev, escalation, title, body, "
                       "incident, ended, skipped, born, at, expires, created) VALUES (?, ?, ?, 1, 1, ?, ?, ?, ?, ?, ?, "
                       "?, ?, ?, ?)", (a.id, push_id or a.id, a.kind, a.escalation, a.title, a.body, a.incident,
                                       int(a.ended), skipped, a.born, a.at, a.expires, now))

    def _forget(self, alert: str) -> None:
        self.store.run("DELETE FROM push_outbox WHERE alert = ?", (alert,))
        self.store.run("DELETE FROM push_alerts WHERE id = ?", (alert,))

    def _reconcile(self, a: sources.Alert, phones: list[dict], now: float) -> bool | None:
        rec = self.store.one("SELECT * FROM push_alerts WHERE id = ?", (a.id,))
        if a.merged_into:
            return self._carry(a, rec, now)
        if rec is not None and rec["born"] >= 0 and abs(rec["born"] - a.born) > 1:
            self._forget(a.id)                         # a restored database gave the number to another call
            rec = None
        if rec is None:
            return self._new(a, phones, now)
        if (rec["skipped"] == "notice" and not a.skip) or (rec["skipped"] == "merged" and not a.ended):
            # a notice is an alarm now, or a merge was undone: told as new, from now
            self._forget(a.id)
            return self._new(dataclasses.replace(a, at=now), phones, now,
                             push_id=f"{a.id}~{int(now)}" if rec["skipped"] == "merged" else "")
        graver = not a.ended and a.escalation > rec["escalation"]        # (the highest it has ever been)
        if rec["skipped"]:
            # never sent, and now an emergency or a mayday, or open again after being over before it could be: new
            if rec["skipped"] != "merged" and (graver or (rec["skipped"] == "over" and not a.ended)):
                self._forget(a.id)
                self._new(dataclasses.replace(a, at=(a.raised or now) if graver else now), phones, now)
            return
        reopened = not a.ended and bool(rec["ended"])
        raised = now if reopened else (a.raised or now)
        risen = graver
        graver = graver and raised + sources.TTL[a.kind] > now           # long past: updated, without a sound
        # sounds again: graver, or reopened and not just heard (closing and reopening is no run of alarms)
        anew = reopened and now - rec["at"] >= RESOUND_S
        again = graver or anew
        if not again and not reopened and not risen and (rec["title"], rec["body"], bool(rec["ended"])) == (a.title, a.body, a.ended):
            if rec["born"] < 0:
                self.store.run("UPDATE push_alerts SET born = ? WHERE id = ?", (a.born, a.id))
            return
        if rec["rev"] >= MAX_REVS and not again and not a.ended:
            return
        # a phone that has had this call as an emergency is not told it is one again
        told_once = graver and not anew and a.kind == "dispatch"
        rev = rec["rev"] + 1
        sound_rev = rev if again else rec["sound_rev"]
        at = (raised if graver else now) if again else rec["at"]
        expires = (at + sources.TTL[a.kind] if again else now + sources.TTL[a.kind] if reopened
                   else max(rec["expires"], now + UPDATE_MIN_S))
        if a.ended:       # a phone that never got it has nothing to be told now: counted, not sent
            self.store.run("UPDATE push_outbox SET state = 'failed', error = 'over before it was sent', updated = ? "
                           "WHERE alert = ? AND accepted_rev = 0 AND state = 'queued'", (now, a.id))
        if again or reopened:                          # (a phone that has no row for it yet)
            self._fan(dataclasses.replace(a, at=at if again else now), rec["push_id"], rev, sound_rev, phones, expires,
                      now)
        # one that has not sounded yet stays as loud as it was. A silent reopen still tries the phones never reached.
        # An ending notes who is still owed a sound (owed), and a reopen pays it.
        self.store.run(
            "UPDATE push_outbox SET rev = ?, "
            "sound_rev = CASE WHEN owed AND ? THEN ? WHEN ? AND heard_loud THEN sound_rev ELSE MAX(sound_rev, ?) END, "
            "owed = CASE WHEN ? THEN MAX(owed, accepted_rev < sound_rev) ELSE 0 END, title = ?, body = ?, "
            "incident = ?, ended = ?, quiet = CASE WHEN accepted_rev < sound_rev THEN MIN(quiet, ?) ELSE ? END, "
            "expires = ?, state = CASE WHEN state = 'sending' THEN state ELSE 'queued' END, attempts = 0, next_at = 0, "
            "updated = ? WHERE alert = ? AND (? OR state IN ('queued', 'sending', 'accepted') OR "
            "(? AND (owed OR accepted_rev = 0) AND state != 'dropped'))",
            (rev, int(not a.ended), rev, int(told_once), sound_rev, int(a.ended), a.title, a.body, a.incident,
             int(a.ended), int(a.quiet), int(a.quiet), expires, now, a.id, int(again), int(reopened)))
        # (last, so a crash above is redone at the next look)
        self.store.run("UPDATE push_alerts SET rev = ?, sound_rev = ?, escalation = ?, title = ?, body = ?, "
                       "incident = ?, ended = ?, born = ?, at = ?, expires = ? WHERE id = ?",
                       (rev, sound_rev, max(rec["escalation"], a.escalation), a.title, a.body, a.incident,
                        int(a.ended), a.born, at, expires, a.id))

    def _carry(self, a: sources.Alert, rec: dict | None, now: float) -> bool | None:
        """a's call is now part of a.merged_into. Its notification (its collapse id) goes on as that one's; a phone that
        already has the other keeps that. Nothing says "Cancelled". False: a send of it is on the wire, so the whole
        of it waits for the next look (moved under it, that phone would be sent it twice)."""
        if rec is None:
            self._record(dataclasses.replace(a, title="", body=""), now, "merged")
            return
        if rec["skipped"] == "merged":
            return
        into = a.merged_into
        with self.store.locked():                      # (no send starts while the rows move)
            if self.store.one("SELECT 1 AS x FROM push_outbox WHERE alert = ? AND state = 'sending'", (a.id,)):
                self.store.run("UPDATE push_outbox SET next_at = MAX(next_at, ?) WHERE alert = ? AND state = 'queued' "
                               "AND device_id IN (SELECT device_id FROM push_outbox WHERE alert = ? AND state = "
                               "'sending')", (now + 2 * TICK_S, into, a.id))
                return False
            other = self.store.one("SELECT * FROM push_alerts WHERE id = ?", (into,))
            if other is None and not rec["skipped"]:
                self.store.run("UPDATE push_outbox SET alert = ? WHERE alert = ?", (into, a.id))
                # born -1: the survivor's own is taken at its next look
                self.store.run("UPDATE push_alerts SET id = ?, born = -1 WHERE id = ?", (into, a.id))
                self._record(dataclasses.replace(a, title="", body=""), now, "merged")
                return
            if other is not None and not other["skipped"]:
                self._move_rows(a.id, other, now)
            self.store.run("UPDATE push_alerts SET skipped = 'merged' WHERE id = ?", (a.id,))

    def _move_rows(self, card: str, other: dict, now: float) -> None:
        """The card's rows, at a merge into an alert already composed. A phone that has a row for that one (sent or
        still to be) keeps it, told once that it is an emergency; unless the card is graver than it and still unsent
        (an emergency page into a quiet county call). A phone with no row for it, or one that failed or ran out unheard,
        takes the card's over: still to sound if it had not, else silently (in the notification it already has)."""
        theirs = {r["device_id"]: r for r in self.store.q("SELECT * FROM push_outbox WHERE alert = ?", (other["id"],))}
        top = other["rev"]
        for r in self.store.q("SELECT * FROM push_outbox WHERE alert = ? AND state != 'dropped'", (card,)):
            device, s = r["device_id"], theirs.get(r["device_id"])
            unheard = r["accepted_rev"] < r["sound_rev"]
            lost = s is None or (not s["accepted_rev"] and s["state"] in ("failed", "expired", "dropped"))
            graver = not lost and unheard and s["quiet"] and not r["quiet"] and not r["heard_loud"]
            if not lost and not graver:
                if r["heard_loud"]:                    # it has had the emergency: the other says no such thing again
                    self.store.run("UPDATE push_outbox SET heard_loud = 1, quiet = CASE WHEN accepted_rev < sound_rev "
                                   "THEN 1 ELSE quiet END WHERE alert = ? AND device_id = ?", (other["id"], device))
                self.store.run("DELETE FROM push_outbox WHERE alert = ? AND device_id = ?", (card, device))
                continue
            sounds = unheard and not r["heard_loud"]
            rev = max(other["rev"], r["rev"], r["accepted_rev"], s["rev"] if s else 0) + 1
            top = max(top, rev)
            quiet = r["quiet"] and not other["escalation"] and (s["quiet"] if s else 1)
            if s is not None:
                self.store.run("DELETE FROM push_outbox WHERE alert = ? AND device_id = ?", (other["id"], device))
            self.store.run(
                "UPDATE push_outbox SET alert = ?, push_id = ?, title = ?, body = ?, incident = ?, ended = ?, "
                "quiet = ?, rev = ?, sound_rev = ?, expires = ?, state = 'queued', attempts = 0, next_at = 0, "
                "updated = ? WHERE alert = ? AND device_id = ?",
                (other["id"], other["push_id"] if sounds else r["push_id"], other["title"], other["body"],
                 other["incident"], other["ended"], int(quiet), rev, rev if sounds else r["accepted_rev"],
                 max(r["expires"], other["expires"], now + UPDATE_MIN_S), now, card, device))
        if top > other["rev"]:                         # (later changes count on from it)
            self.store.run("UPDATE push_alerts SET rev = ? WHERE id = ?", (top, other["id"]))

    def _new(self, a: sources.Alert, phones: list[dict], now: float, push_id: str = "") -> None:
        pol = policy(self.settings())[a.kind]
        skipped = a.skip or ("over" if a.ended else "stale" if a.expires <= now else "" if pol["on"] else "off")
        if skipped in ("stale", "over") and all(p["created"] > a.at + 1 for p in phones):
            skipped = "before"                         # nobody was registered then: nothing was missed
        if not skipped:
            n = (self.store.one("SELECT COUNT(*) AS n FROM push_alerts WHERE kind = ? AND skipped = '' AND created > ?",
                                (a.kind, now - 3600)) or {"n": 0})["n"]
            if n >= pol["per_hour"] and a.kind in CAPPED_KINDS:
                skipped = "capped"
                self._fail(f"{a.kind}: over {pol['per_hour']} an hour: not sent to phones")
            elif n == pol["per_hour"]:                 # said once; still sent
                self._fail(f"{a.kind}: more than {pol['per_hour']} in an hour: check for a fault (still sending)")
        if not skipped:
            self._fan(a, push_id or a.id, 1, 1, phones, a.expires, now)
        # (after the rows: a crash between leaves no record, and the next look adds what is missing)
        self._record(a, now, skipped, push_id)

    def _fan(self, a: sources.Alert, push_id: str, rev: int, sound_rev: int, phones: list[dict], expires: float,
             now: float) -> None:
        """A row for each phone that may have this alert and has none. Can't tell about a person: queued, and asked
        again when it is sent."""
        have = {r["device_id"] for r in self.store.q("SELECT device_id FROM push_outbox WHERE alert = ?", (a.id,))}
        for p in phones:
            if p["device_id"] in have or p["created"] > a.at + 1 or p["notifications"] == "denied":
                continue
            ok, may = self._may(p["device_id"], p["email"])
            if (ok is False or self.choices(p["email"])[a.kind] == "off"
                    or (a.kind == "radio" and ok and not self._radio_ok(may))):
                continue
            self.store.run("INSERT OR IGNORE INTO push_outbox (alert, device_id, push_id, kind, rev, sound_rev, title, "
                           "body, incident, ended, drill, quiet, at, expires, state, updated) VALUES "
                           "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                           (a.id, p["device_id"], push_id, a.kind, rev, sound_rev, a.title, a.body, a.incident,
                            int(a.ended), int(a.drill), int(a.quiet), a.at, expires, now))

    # -- sending ----------------------------------------------------------------------------------------------------

    def level(self, row: dict, phone: dict) -> str:
        if row["test"]:
            return payload.CRITICAL if row["test"] == "critical" else payload.ACTIVE
        if payload.phase(row) != "new":
            return payload.PASSIVE if row["ended"] else payload.ACTIVE
        if (row["kind"] not in LOUD or row["drill"] or row["quiet"]
                or self.choices(phone["email"])[row["kind"]] != "critical"):
            return payload.ACTIVE
        return payload.CRITICAL if self.critical_on and phone["critical"] == "authorized" else payload.TIME_SENSITIVE

    def _pick(self) -> None:
        """Start the most urgent rows there is room for. Called by the watcher and by every publish as it ends, so what
        is urgent is chosen at each free slot, never behind a queue made earlier."""
        if getattr(self._picking, "on", False):        # a publish run inline (tests): the outer loop goes on
            return
        with self._pick_lock:
            self._picking.on = True
            try:
                while self._may_send() and self._start_one():
                    pass
            finally:
                self._picking.on = False

    def _start_one(self) -> bool:
        with self._busy_lock:
            busy = dict(self._busy)
        ordinary = sum(k != "emergency" for k in busy.values())
        if len(busy) >= POOL + RESERVED:
            return False
        only = "kind = 'emergency' AND " if ordinary >= POOL else ""       # the reserved slots
        rows = self.store.q(
            f"SELECT alert, device_id, kind FROM push_outbox WHERE {only}state = 'queued' AND next_at <= ? "
            "ORDER BY CASE kind WHEN 'emergency' THEN 0 WHEN 'dispatch' THEN 1 WHEN 'prealert' THEN 2 ELSE 3 END, "
            "(accepted_rev >= sound_rev), updated LIMIT ?", (self.clock(), POOL + RESERVED + 1))
        row = next((r for r in rows if (r["alert"], r["device_id"]) not in busy), None)
        if row is None:
            return False
        key = (row["alert"], row["device_id"])
        with self._busy_lock:
            self._busy[key] = row["kind"]
        try:
            self.store.run("UPDATE push_outbox SET state = 'sending' WHERE alert = ? AND device_id = ?", key)
            self._submit(lambda: self._publish(key))
        except BaseException:
            with self._busy_lock:
                self._busy.pop(key, None)
            raise
        return True

    def _publish(self, key: tuple[str, str]) -> None:
        try:
            self._send(key)
        except FencedWrite:
            pass                                       # the next leader finds it "sending" and sends it
        except Exception as e:  # noqa: BLE001
            self._fail(f"send: {type(e).__name__}")
            try:
                self._retry(key, type(e).__name__)
            except Exception:  # noqa: BLE001 - left "sending": the watcher queues it again
                pass
        finally:
            with self._busy_lock:
                self._busy.pop(key, None)
            try:
                self._pick()
            except Exception as e:  # noqa: BLE001 - the watcher picks at its next look
                self._fail(f"pick: {type(e).__name__}")

    def _row(self, key) -> dict | None:
        return self.store.one("SELECT * FROM push_outbox WHERE alert = ? AND device_id = ?", key)

    def _set(self, key, state: str, error: str = "") -> None:
        self.store.run("UPDATE push_outbox SET state = ?, error = ?, updated = ? WHERE alert = ? AND device_id = ?",
                       (state, error, self.clock(), *key))

    def _send(self, key: tuple[str, str]) -> None:
        row = self._row(key)                           # as it is now: the newest words
        if row is None:
            return
        phone = self.store.one("SELECT * FROM push_phones WHERE device_id = ?", (key[1],))
        if not self._may_send():                       # draining, or the lease is gone: leave it for the next one
            return self._set(key, "queued")
        ok, may = self._may(phone["device_id"], phone["email"]) if phone else (False, "")
        if ok is None:
            return self._retry(key, "person not checked")
        if not ok:
            self.store.run("DELETE FROM push_outbox WHERE alert = ? AND device_id = ?", key)
            return
        if not row["test"] and (                       # switched off since it was queued
                not policy(self.settings())[row["kind"]]["on"] or phone["notifications"] == "denied"
                or self.choices(phone["email"])[row["kind"]] == "off"
                or (row["kind"] == "radio" and not self._radio_ok(may))):
            return self._set(key, "dropped")
        if row["expires"] <= self.clock():
            return self._set(key, "expired")
        level = self.level(row, phone)
        try:
            if phone["disabled"]:                      # the fault may be gone: ask SNS to use it again
                self._client().set_attributes(phone["endpoint"], {"Enabled": "true"})
            self._client().publish(phone["endpoint"], payload.message(row, level, phone["env"]),
                                   payload.attributes(row, level, phone["env"], self.clock()))
        except snsmod.SnsError as e:
            if e.code in STALE:                        # marked, never deleted here: a bad key rejects every phone
                self.store.run("UPDATE push_phones SET disabled = COALESCE(disabled, ?) WHERE device_id = ? AND "
                               "endpoint = ?", (self.clock(), phone["device_id"], phone["endpoint"]))
            self._fail(f"not accepted: {e.code}")
            if e.code in PERMANENT:
                return self._set(key, "failed", e.code)
            return self._retry(key, e.code)
        if phone["disabled"]:
            self.store.run("UPDATE push_phones SET disabled = NULL WHERE device_id = ?", (phone["device_id"],))
        sounded = payload.phase(row) == "new"
        urgent = sounded and row["kind"] == "dispatch" and not row["quiet"] and not row["test"]
        with self.store.locked():                      # changed while in flight: the newer words go next
            # (an emergency that just sounded is not sounded again for a change made while it was on its way)
            self.store.run("UPDATE push_outbox SET accepted_rev = ?, owed = CASE WHEN ? THEN 0 ELSE owed END, "
                           "heard_loud = MAX(heard_loud, ?), sound_rev = CASE WHEN ? THEN MIN(sound_rev, ?) ELSE "
                           "sound_rev END, attempts = 0, next_at = 0, error = '', updated = ?, state = CASE WHEN rev = ? "
                           "THEN 'accepted' ELSE 'queued' END WHERE alert = ? AND device_id = ?",
                           (row["rev"], int(sounded), int(urgent), int(urgent), row["rev"], self.clock(), row["rev"], *key))

    def _retry(self, key, error: str) -> None:
        row = self._row(key)
        if row is None:
            return
        if row["ended"] and not row["accepted_rev"]:
            return self._set(key, "failed", "over before it was sent")
        now = self.clock()
        next_at = now + BACKOFF_S[min(row["attempts"], len(BACKOFF_S) - 1)]
        next_at = max(now + 0.5, min(next_at, row["expires"] - 1))       # one more try before it expires
        self.store.run("UPDATE push_outbox SET state = 'queued', attempts = attempts + 1, next_at = ?, error = ?, "
                       "updated = ? WHERE alert = ? AND device_id = ?", (next_at, error, now, *key))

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
            phones = self.store.q("SELECT email, critical, disabled FROM push_phones ORDER BY email")

            def names(mine: list[dict]) -> str:
                got = sorted({p["email"].split("@")[0] for p in mine})
                return ", ".join(got[:10]) + (" …" if len(got) > 10 else "")
            without = [p for p in phones if p["critical"] != "authorized"]
            rejected = [p for p in phones if p["disabled"]]
            lost = self.store.one("SELECT COUNT(*) AS n, MAX(updated) AS at FROM push_outbox WHERE "
                                  "state IN ('failed', 'expired') AND updated > ?", (now - SEEN_S,)) or {"n": 0}
            skipped = {r["skipped"]: r["n"] for r in self.store.q(
                "SELECT skipped, COUNT(*) AS n FROM push_alerts WHERE created > ? AND skipped IN "
                "('stale', 'late', 'capped', 'off', 'over') GROUP BY skipped", (now - SEEN_S,))}
            why = [f"{len(phones)} phone(s)", "critical on" if self.critical_on else "critical off (time-sensitive)"]
            if without:
                why.append(f"critical not allowed: {names(without)}")
            if rejected:
                why.append(f"rejected by the push service: {names(rejected)}")
            if lost.get("n"):
                why.append(f"{lost['n']} send(s) failed or expired in 24 h")
            words = {"stale": "too old when seen", "late": "first seen late", "capped": "over the hourly cap",
                     "off": "switched off", "over": "over before they could be sent"}
            why += [f"{skipped[k]} not sent: {words[k]}" for k in words if skipped.get(k)]
            recent = bool(self.problem and now - self.problem_at < 3600)
            if recent:
                why.append(self.problem)
            bad = bool(rejected or lost.get("n") or recent
                       or any(skipped.get(k) for k in ("stale", "late", "capped", "over")))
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
