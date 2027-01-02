"""PushService (#563, docs/mobile-api.md section 4.3): registered phones, each person's choices, and the outbox.

The rule: a new call, pre-alert or mayday reaches every phone that should get it, with its sound, or an admin can see
that it did not. A duplicate is better than a miss.

One thread ("push-watch") looks at what the CAD wrote (sources.py) and compares it with push_alerts. It is woken by
the commit itself (the CAD connection's `watch`, sizeup/fence.py), and looks every TICK_S whether woken or not. What is
new goes at once (_first); the look at everything, changes too, waits until the commits pause (_settle):

    a new alert             one outbox row for each phone that may have it
    changed, ended, again   the alert rewritten and its rows queued
    merged into another     the phones' rows and facts go to that one; never "Cancelled"
    not to be sent          recorded with why (stale, late, switched off, capped), and counted in Health

Whether a send sounds is decided when it is made (rule.py), from what that phone has been given (push_given) and what
the call is now (push_alerts). A row holds neither words nor a sound.

Sending picks the most urgent row each time a slot is free (POOL, and RESERVED more for emergencies only). Everything
but a few permanent refusals is tried again until the alert expires. A phone SNS rejects is marked, not deleted.

Restarts and the hot/cold hand-off: the outbox and push_alerts are in hub.sqlite. Only the leader works it, and a
draining task sends nothing new. A row left "sending" by a process that died is sent again under the same collapse id:
still one notification, but it can sound twice (chosen over missing an alert). A phone is sent one thing of a call at a
time.

Fail closed: no platform application, no sign-in, the `push` feature off or not the leader: nothing is read, written or
sent. "accepted" means SNS took it; nothing here knows what reached a phone."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import secrets
import sqlite3
import statistics
import threading
import time
from collections import deque
from typing import Callable

from sizeup import rbac
from sizeup.fence import FencedWrite
from sizeup.push import payload, rule, sns as snsmod, sources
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
TICK_S = 1.0                                          # a look at least this often, woken or not
# woken: what is new goes at once (_first, #1764). The look at everything starts once SETTLE_S has passed with no other
# commit, SETTLE_MAX_S after the first at the latest, so a burst of changes is read as one
SETTLE_S = 0.15
SETTLE_MAX_S = 0.6
FIRST_REST = 3                                        # after a look for what is new, a rest this many times as long ...
FIRST_REST_MAX_S = 0.15                               # ... at most: commits without end never keep the watcher reading
WARM_EVERY_S = 5.0                                    # how often the connections waiting for an alert are seen to
POOL = 16                                             # publishes at once ...
RESERVED = 8                                          # ... and this many more that only an emergency may use
BACKOFF_S = (1, 2, 5, 10, 20, 30)                     # then every 30 s, until the alert expires
UPDATE_MIN_S = 120                                    # a change or ending lives at least this long
# A silent send waits until this long after the last send with a sound of the same alert to the same phone: Apple keeps
# only the newest per collapse id for a phone out of reach, so one straight after would take the sound's place
QUIET_AFTER_LOUD_S = 3.0
READER_NAMES = {read.__name__ for read in sources.READERS}
WORDS_EVERY_S = 60.0                                  # an airport alert's newer words: silently, this often at most,
MAX_WORDS = 10                                        # this many times after each sound,
WORDS_AFTER_LOUD_S = 300.0                            # and this long after one (as QUIET_AFTER_LOUD_S, for what can wait)
MAX_REVS = 10                                         # a row that keeps flapping stops updating (never its end)
KEEP_S = 2 * 86400                                    # sends; what was composed is kept longer than a gap is read back
DISABLED_KEEP_S = 7 * 86400                           # a rejected phone that never registered again
# how fast alerts reach the phone (#1431): the reports kept, the stretch Health reads, and what a time may be: this much
# before sent_at counts as sent_at (clocks, iOS's rounding), and no later than this after it
TIMES_KEEP_S = 30 * 86400
TIMES_SHOWN_S = 7 * 86400
EARLY_S = 2.0
LATE_S = 3600.0
TIMES_WAIT_S = 0.2                                    # a phone's report waits this long for a busy database, then 503
STEPS_AFTER_S = 30.0                                  # an alert's steps are put together this long after its first
STEPS_MAX_S = 600.0                                   # a step further from the alert than this is no step of it
TIMES_HINT = ("Last 7 days. Each step's median after the one before; sent, taken and answered after the alert was raised "
              "(how many). From the send: median / slowest (how many). Arrived: the app was on screen. At Apple: iOS's own "
              "date on the alert. Woken: iOS woke the app, maybe long after.")
WAITING = ("notice", "not_ours")           # skipped until the alarm becomes one to tell
PRESS_AGAIN_S = 120.0                      # between two critical sounds for one person's incoming pages
ASK_AGAIN_S = 5.0                          # a queued alarm that should not alert just now
MANY_REFUSED = 3                           # this many phones refused within REFUSED_S: said as one fault
REFUSED_S = 600
WORKING_S = 30 * 86400                                # a registration counts as working this long (working())
GAP_MAX_S = 7 * 86400                                 # how far back a gap in watching is counted
LOOKED_EVERY_S = 60                                   # how often the watcher's last look is written down
LONG_EVERY_S = 300                                    # a reader that owes a long stretch is asked for it this often
SEEN_S = 86400                                        # how far back Health counts what was not sent
CAPPED_KINDS = ("aircraft", "radio")                  # no cap drops a call, a pre-alert or an emergency
PAGE_LATE_S = 30.0                                    # a pre-alert with nothing taken this long after it: not sent
PAGE_SETTLE_S = 5.0                                   # this soon after it, an earlier "over" may not be the last word
SENT_KEPT = 200                                       # pre-alerts whose "sent" is remembered
STALE = frozenset({"EndpointDisabled", "NotFound"})   # SNS rejects the phone (or everything, if the key is bad)
PERMANENT = frozenset({"InvalidParameter", "InvalidParameterValue", "ValidationError"})   # the message itself
REFUSED = STALE | PERMANENT | {"AuthorizationError"}      # SNS said no: not on its way (it may heal, and then counts)
EXISTING = re.compile(r"Endpoint (arn:aws:sns:[^\s]+) already exists", re.I)    # SNS's own words (unproven, docs)
DEFAULT_POLICY = {"dispatch": {"on": True, "per_hour": 40}, "prealert": {"on": True, "per_hour": 30},
                  "emergency": {"on": True, "per_hour": 60}, "aircraft": {"on": True, "per_hour": 20},
                  "radio": {"on": True, "per_hour": 30, "min_role": "admin"}}
MAX_CAP = 10000


class PushError(Exception):
    """A request that can't be done: status, machine code, message (the app's error envelope)."""

    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.retry_after = status, code, message, retry_after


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
                 submit: Callable | None = None, respond: Callable[[], bool] = lambda: False,
                 notice: Callable[[str], bool] = lambda iid: False,
                 timing: Callable[[], bool] = lambda: False):
        """signin: the app's sign-in, the only three things asked of it: device_active(device_id) -> bool (not revoked,
        its person active), session_live(device_id) -> bool (not run out) and add_revoke_hook(fn(device)). None: nothing
        is registered or sent.
        standing(email) -> {active, may}: the person in Settings, read only. submit(fn): runs a publish (tests)."""
        self.store, self.apps, self.cad, self.standing, self.signin = store, apps, cad, standing, signin
        self.respond = respond                 # does the hub take answers to a call now (`responders`)
        self.notice = notice                   # is that incident a notice: its alert offers Acknowledge instead (#1349)
        self.timing = timing                   # are alert times kept (`alert_times`, #1431)
        self._times_pruned = 0.0
        self._steps: dict[str, dict] = {}      # alert -> when it was sent and taken, until they are kept (_keep_steps)
        self._steps_lock = threading.Lock()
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
        self._wake = threading.Event()                 # something was committed (wake)
        self._thread: threading.Thread | None = None
        self.problem = ""                              # the last thing that went wrong, for Health
        self.problem_at = 0.0
        self._unread: dict[str, float] = {}            # rows that could not be read, already told -> when
        self._pruned = 0.0
        self._looked: dict[str, float] = {}            # per reader: its last look at the CAD that read everything
        self._looked_saved: dict[str, float] = {}
        self._long_next: dict[str, float] = {}         # per reader: when it may next be asked for a long stretch
        self._owes: set[str] = set()                   # readers asked for less than they owe this time
        self._due: deque = deque(maxlen=1000)          # the CAD's yeses (due) not yet written
        self._sent: dict[int, int] = {}                # per pre-alert: the phones last answered as handed_off
        if signin is not None:
            signin.add_revoke_hook(lambda device: self.unregister(str(device["id"])))

    # -- switches ---------------------------------------------------------------------------------------------------

    def ready(self) -> bool:
        return self.signin is not None and self.apps.configured()

    def on(self) -> bool:
        return self.ready() and self.active()

    # -- the CAD says an alarm's alert is due (Alarms.on_push) ------------------------------------------------------

    def due(self, alarm: dict, decision) -> None:
        """Only queued here: this is the CAD's thread, on its way to ntfy, which never waits for the app (hub.sqlite may
        be locked). The watcher writes it, and tries again. Kept so that a later change of the facts (a call closed, a
        restart) never takes back a yes the CAD acted on before a phone was sent it. Aircraft alarms are told as their
        own kind and need no record."""
        if self.on() and alarm["source"] != "adsb":
            self._due.append((self._due_key(alarm["id"], alarm["created_at"]), self.clock()))
            self.wake()

    @staticmethod
    def _due_key(num, created_at) -> str:      # (with its time: a restored CAD gives an alarm's number out again)
        return f"due:emergency:{int(num)}:{int(created_at)}"

    def _write_due(self, briefly: bool = False) -> None:
        """What due queued, written: also while the hub drains (the next leader reads it), never once this one may not
        write. briefly: at shutdown, which this never holds up."""
        if not (self.on() and self.store.writable()):
            return
        write = self.store.run_briefly if briefly else self.store.run
        try:
            for item in list(self._due):
                write("INSERT OR IGNORE INTO push_state (key, at) VALUES (?, ?)", item)
                if item in self._due:                  # (close and the watcher may both be here)
                    self._due.remove(item)
        except FencedWrite:
            raise
        except Exception as e:  # noqa: BLE001 - kept in memory, tried at the next look
            self._fail(f"due: {type(e).__name__}")

    def _was_due(self, alert: str) -> bool:
        num = alert.partition(":")[2]
        r = self.cad.store.one("SELECT created_at FROM alarms WHERE id = ?", (int(num),)) \
            if alert.startswith("emergency:") and num.isdigit() else None
        if not r:
            return False
        key = self._due_key(num, r["created_at"])
        return any(k == key for k, _ in list(self._due)) \
            or self.store.one("SELECT 1 AS x FROM push_state WHERE key = ?", (key,)) is not None

    def _fail(self, what: str) -> None:
        self.problem, self.problem_at = what, self.clock()
        try:
            self.log(f"push: {what}")
        except Exception:  # noqa: BLE001
            pass

    def _many_refused(self) -> None:
        """Many phones refused together is the hub's push key or application, not the phones: say so (Health)."""
        n = self.store.one("SELECT COUNT(*) AS n FROM push_phones WHERE refused > ? AND refused > COALESCE(accepted, 0)",
                           (self.clock() - REFUSED_S,))["n"]
        if n >= MANY_REFUSED:
            self._fail(f"{n} registrations refused at once: check the push key and application")

    def _client(self) -> snsmod.Sns:
        if self.sns is None:
            self.sns = snsmod.Sns(self.apps.region(), self.apps.endpoint)
        return self.sns

    def _may(self, device_id: str, email: str) -> tuple[bool | None, str]:
        """(may this phone get alerts: yes, no, or None: can't tell now; the person's level)."""
        try:
            st = self.standing(email)
            return bool(st["active"] and self.signin.device_active(device_id)
                        and self.signin.session_live(device_id)), st["may"]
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

    def working(self, device_id: str) -> bool:
        """Does this device have a registration that works? Push is on; SNS has not disabled or refused it since the app
        last registered or a send to it was last accepted; the phone allows notifications; and within WORKING_S the app registered it or SNS accepted a
        send to it. Reads one row. It says nothing about the sign-in (which asks this, and must not be asked back)."""
        if not self.on():
            return False
        r = self.store.one("SELECT * FROM push_phones WHERE device_id = ?", (device_id,))
        return r is not None and self._setup(r) == "ok"

    def _setup(self, r: dict) -> str:
        """One registration: "denied" (the phone turned notifications off), "failing" (disabled, refused since, or
        neither registered nor accepted within WORKING_S) or "ok"."""
        if r["notifications"] == "denied":
            return "denied"
        if r["disabled"] is not None or (r["refused"] and r["refused"] >= r["updated"]
                                         and not (r["accepted"] or 0) > r["refused"]):
            return "failing"
        return "ok" if self.clock() - max(r["updated"], r["accepted"] or 0) < WORKING_S else "failing"

    def setups(self) -> dict[str, str] | None:
        """Every registered phone's state (_setup), by device id, in one read, for Settings > Users. None: push is off.
        It says only what the hub knows (registered and accepted), not that alerts arrive."""
        if not self.on():
            return None
        return {r["device_id"]: self._setup(r) for r in self.store.q(
            "SELECT device_id, notifications, disabled, refused, accepted, updated FROM push_phones")}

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
                    self.store.run("DELETE FROM push_given WHERE device_id = ?", (other["device_id"],))
                    self.store.run("DELETE FROM push_sends WHERE device_id = ?", (other["device_id"],))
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
        self.store.run("DELETE FROM push_given WHERE device_id = ?", (device_id,))
        self.store.run("DELETE FROM push_sends WHERE device_id = ?", (device_id,))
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
            self.store.run("INSERT INTO push_outbox (alert, device_id, kind, rev, test, expires, state, updated) VALUES "
                           "(?, ?, 'dispatch', 1, ?, ?, 'queued', ?)",
                           (alert, device_id, level, now + sources.TTL["prealert"], now))
            row = {"state": "queued", "test": level}
            self.wake()
        state = {"sending": "queued"}.get(row["state"], row["state"])
        return {"key": key, "level": row["test"], "state": state}

    # -- the watcher ------------------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            db = getattr(getattr(self.cad, "store", None), "db", None)
            if db is not None:
                db.watch = (sources.WATCHED, self.wake)
            self._thread = threading.Thread(target=self._run, name="push-watch", daemon=True)
            self._thread.start()
            threading.Thread(target=self._warm, name="push-warm", daemon=True).start()

    def _warm(self) -> None:
        """Connections to SNS open before there is anything to send. Whatever fails here, a send opens its own."""
        while not self._stop.wait(WARM_EVERY_S):
            try:
                if self._may_send() and hasattr(client := self._client(), "warm"):
                    n = self.store.one("SELECT COUNT(*) AS n FROM push_phones WHERE disabled IS NULL")
                    client.warm(min(POOL, n["n"] if n else 0), WARM_EVERY_S)
            except Exception:  # noqa: BLE001 - a send says so if it matters
                pass

    def wake(self) -> None:
        """Look soon. Called on the writers' threads: it sets an event and nothing else (no lock of push's)."""
        self._wake.set()

    def _settle(self) -> None:
        end = time.monotonic() + SETTLE_MAX_S
        while not self._stop.is_set():
            self._wake.clear()                         # before the look: a commit during it means another
            t0 = time.monotonic()
            self._first()
            self._stop.wait(min(FIRST_REST_MAX_S, FIRST_REST * (time.monotonic() - t0)))
            left = end - time.monotonic()
            if left <= 0 or not self._wake.wait(min(SETTLE_S, left)):
                return

    def _first(self) -> None:
        """What no phone has been told anything of goes now, never behind SETTLE_S (#1764); all else is left to the look
        after it, which also finds what this one missed. Emergencies first: reading the calls may wait for a county event
        being applied."""
        try:
            for readers in ((sources.alarms,), [read for read in sources.READERS if read is not sources.alarms]):
                if not self._may_send() or not (phones := self.store.q("SELECT * FROM push_phones")):
                    return
                now = self.clock()
                alerts = self._as_due(sources.current(self.cad, now, readers=readers)[0])
                recs = {a.id: self._alert(a.id) for a in alerts}
                # a call that took in a card phones were told of is that card's change, no new alert
                known = {a.merged_into for a in alerts if a.merged_into and recs[a.id] and not recs[a.id]["into_id"]}
                for a in alerts:
                    rec = recs[a.id]
                    if (a.skip or a.ended or a.merged_into or a.told_only or a.id in known
                            or not (rec is None or rec["skipped"] in WAITING)):
                        continue
                    try:
                        if sources.whole(self.cad, a) or a.kind == "emergency" and self._was_due(a.id):
                            self._reconcile(a, phones, now)
                    except FencedWrite:
                        raise
                    except Exception as e:  # noqa: BLE001 - one bad row never stops the others
                        self._fail(f"{a.kind}: {type(e).__name__}")
                self._pick()
        except FencedWrite:
            pass                                       # no longer the leader: the next one carries on
        except Exception as e:  # noqa: BLE001 - the look after this one tells it
            self._fail(f"first look: {type(e).__name__}")

    def _as_due(self, alerts: list) -> list:
        """An alarm the CAD said yes to stays one to tell, whatever the facts say since (due)."""
        return [dataclasses.replace(a, skip="") if a.skip == "not_ours" and self._was_due(a.id) else a for a in alerts]

    def _wait_s(self) -> float:
        """Until the next look: TICK_S, or less when a queued send's own time comes first."""
        try:
            if self._may_send():
                now = self.clock()
                r = self.store.one("SELECT MIN(next_at) AS at FROM push_outbox WHERE state = 'queued' AND next_at > ?",
                                   (now,))
                if r and r["at"]:
                    return min(TICK_S, max(0.05, r["at"] - now))
        except Exception as e:  # noqa: BLE001 - the tick finds it
            self._fail(f"watch: {type(e).__name__}")
        return TICK_S

    def _run(self) -> None:
        while True:
            if self._wake.wait(self._wait_s()):
                self._settle()
            if self._stop.is_set():
                return
            self._wake.clear()                         # before the look: a commit during it means another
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
        self._wake.set()
        end = time.monotonic() + wait_s
        while self._busy and time.monotonic() < end:
            time.sleep(0.02)
        try:
            self._write_due(briefly=True)          # before the lease goes: the next leader has the CAD's yeses
        except FencedWrite:
            pass

    def _may_send(self) -> bool:
        return not self._stop.is_set() and not self.draining() and self.on() and self.store.writable()

    def tick(self) -> None:
        try:
            self._tick()
        finally:                        # (last: after the pick, with no phone registered, and with push switched off)
            self._prune_times()
            self._keep_steps()

    def _tick(self) -> None:
        self._write_due()                          # (before the check below: a draining hub sends nothing, but keeps)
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
            # (a bad row stays for hours: told once, so it never hides what goes wrong after it)
            new = [f for f in failed if f not in self._unread]
            self._unread.update((f, now) for f in new if f.split(":")[0] not in READER_NAMES)
            if new:
                self._fail("not read: " + "; ".join(new[:5]) + (" …" if len(new) > 5 else ""))
        alerts = self._as_due(alerts)
        # merges undone first, then merges (before their survivors are looked at): so nothing is carried to where a
        # call no longer is
        gone = {r["id"] for r in self.store.q("SELECT id FROM push_alerts WHERE into_id != ''")}
        for a in sorted(alerts, key=lambda a: 1 if a.merged_into else 0 if a.id in gone else 2):
            try:
                self._reconcile(a, phones, now)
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
        self._unread = {f: at for f, at in self._unread.items() if now - at < KEEP_S}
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

    def _prune_times(self) -> None:
        """The log of sends (2 days) and the kept times (30), hourly, whenever this hub may write. Never raises, and
        never waits long for the database: a send may need the store's lock."""
        try:
            now = self.clock()
            if now - self._times_pruned <= 3600 or self._stop.is_set() or self.draining() or not self.store.writable():
                return
            self._times_pruned = now - 3540            # (a failure is tried again in a minute)
            for table, column, keep in (("push_sends", "sent_at", KEEP_S), ("push_times", "day", TIMES_KEEP_S),
                                        ("push_steps", "day", TIMES_KEEP_S)):
                if self.store.has(table) and self.store.one(f"SELECT 1 AS x FROM {table} WHERE {column} < ? LIMIT 1",
                                                            (now - keep,)):
                    self.store.run_briefly(f"DELETE FROM {table} WHERE {column} < ?", (now - keep,))
            self._times_pruned = now
        except Exception as e:  # noqa: BLE001
            try:                        # (logged only: a prune tried again is no fault of the alerts' Health row)
                self.log(f"push: prune: {type(e).__name__}")
            except Exception:  # noqa: BLE001
                pass

    def _prune(self, now: float) -> None:
        self.store.run("DELETE FROM push_alerts WHERE created < ?", (now - GAP_MAX_S - 86400,))
        self.store.run("DELETE FROM push_given WHERE call NOT IN (SELECT id FROM push_alerts)")
        self.store.run("DELETE FROM push_outbox WHERE updated < ?", (now - KEEP_S,))
        self.store.run("DELETE FROM push_state WHERE key LIKE 'due:%' AND at < ?", (now - GAP_MAX_S - 86400,))
        phones = (self.store.one("SELECT COUNT(*) AS n FROM push_phones") or {"n": 0})["n"]
        dead = self.store.q("SELECT device_id FROM push_phones WHERE disabled < ?", (now - DISABLED_KEEP_S,))
        if len(dead) * 2 <= phones:                    # most of them at once is a fault of ours, not dead phones
            for p in dead:
                self.unregister(p["device_id"])

    # -- what there is to tell --------------------------------------------------------------------------------------

    @staticmethod
    def _level(a: sources.Alert) -> int:
        return rule.LOUD if a.kind in LOUD and not a.drill and not a.quiet else rule.NORMAL

    def _alert(self, alert: str) -> dict | None:
        return self.store.one("SELECT * FROM push_alerts WHERE id = ?", (alert,))

    def _call_of(self, alert: str) -> str:
        """The alert this one is now part of (itself, unless it was merged)."""
        seen = set()
        while alert not in seen:
            seen.add(alert)
            r = self.store.one("SELECT into_id FROM push_alerts WHERE id = ?", (alert,))
            if not r or not r["into_id"]:
                break
            alert = r["into_id"]
        return alert

    def _given(self, device: str, call: str) -> dict | None:
        return self.store.one("SELECT * FROM push_given WHERE device_id = ? AND call = ?", (device, call))

    def _give(self, device: str, call: str, level: int, step: int, sound_at: float, rev: int, push_id: str) -> None:
        """Add to what a phone has been given of a call: the most of each is kept. Its notification stays the one it
        has."""
        self.store.run("INSERT INTO push_given (device_id, call, level, step, sound_at, rev, push_id) VALUES "
                       "(?, ?, ?, ?, ?, ?, ?) ON CONFLICT(device_id, call) DO UPDATE SET level = MAX(level, "
                       "excluded.level), step = MAX(step, excluded.step), sound_at = MAX(sound_at, excluded.sound_at), "
                       "rev = MAX(rev, excluded.rev)", (device, call, level, step, sound_at, rev, push_id))

    def _loud(self, device: str, call: str, at: float) -> None:
        """When a send with a sound was last made to this phone of this call (QUIET_AFTER_LOUD_S): only ever later."""
        self.store.run("UPDATE push_given SET loud_at = MAX(loud_at, ?) WHERE device_id = ? AND call = ?",
                       (at, device, call))

    def _hold_silent(self, key: tuple[str, str], row: dict, view: dict, now: float) -> bool:
        """A send with no sound, too soon after one with a sound of the same alert to this phone: queued again for when
        the time is up, to be decided afresh then (so it goes once, as things stand by then). Under the store's lock."""
        if payload.phase(view) == "new":
            return False
        got = self._given(key[1], key[0])
        loud = (got or {}).get("loud_at") or 0.0
        if not sources.within(now, loud, QUIET_AFTER_LOUD_S):       # (a clock set back never holds it longer)
            return False
        until = min(loud + QUIET_AFTER_LOUD_S, row["expires"] - 1)         # (and never past its life)
        if until <= now:
            return False
        self.store.run("UPDATE push_outbox SET state = 'queued', next_at = ? WHERE alert = ? AND device_id = ?",
                       (until, *key))
        self.wake()                                        # (the watcher waits for that time: _wait_s)
        return True

    @staticmethod
    def _held(a: sources.Alert) -> float:
        return a.heard + rule.HOLD_S if a.heard else 0.0

    @staticmethod
    def _keep(kind: str, held: float, news: float, now: float) -> float:
        """Until when a send of it is tried. An open mayday stays past its 4 h, to be shown silently after them."""
        return (max(held, now) if held else news) + sources.TTL[kind]

    def _record(self, a: sources.Alert, now: float, skipped: str = "", push_id: str = "", into: str = "") -> None:
        self.store.run("INSERT OR IGNORE INTO push_alerts (id, push_id, kind, rev, level, step, fresh, held, title, "
                       "body, incident, ended, drill, skipped, into_id, born, expires, created, matter, matter_at) VALUES "
                       "(?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (a.id, push_id or a.id, a.kind, self._level(a), a.escalation, a.at, self._held(a), a.title, a.body,
                        a.incident, int(a.ended), int(a.drill), skipped, into, a.born,
                        max(self._keep(a.kind, self._held(a), a.at, now),
                            a.newest + sources.TTL[a.kind] if a.newest else 0.0), now, a.matter, now))

    def _forget(self, alert: str) -> None:
        self.store.run("DELETE FROM push_outbox WHERE alert = ?", (alert,))
        self.store.run("DELETE FROM push_given WHERE call = ?", (alert,))
        self.store.run("DELETE FROM push_alerts WHERE id = ?", (alert,))

    def _reconcile(self, a: sources.Alert, phones: list[dict], now: float) -> None:
        rec = self._alert(a.id)
        if a.told_only and (rec is None or rec["skipped"] or rec["into_id"]
                            or (rec["born"] >= 0 and abs(rec["born"] - a.born) > 1)):
            return                                     # no phone was given it: never told as new
        if a.merged_into:
            return self._merge(a, rec, now)
        if rec is not None and rec["born"] >= 0 and abs(rec["born"] - a.born) > 1:
            self._forget(a.id)                         # a restored database gave the number to another call
            rec = None
        if rec is None:
            return self._new(a, phones, now)
        if rec["into_id"]:
            self._forget(a.id)                         # a merge undone: a call of its own again, told as new
            return self._new(dataclasses.replace(a, at=now), phones, now, push_id=f"{a.id}~{int(now)}")
        level, step = self._level(a), max(rec["step"], a.escalation)
        rose = level > rec["level"] or step > rec["step"]
        # a call made an emergency again since (the CAD's own time) is news to a phone that has not heard it
        again = a.kind == "dispatch" and level == rule.LOUD           # (an alarm's time moves at every change to it)
        fresh = (a.raised or now) if rose else max(rec["fresh"], a.raised) if again else rec["fresh"]
        first = rec["born"] < 0                        # the first look at a call another was merged into before it
        opened = bool(rec["ended"]) and not a.ended and not first      # (that card's closing was not this call's)
        if first:
            fresh = max(fresh, a.at)
        news = rose or fresh > rec["fresh"]
        # an alarm that should not alert after all, before any phone was given it: held, as if never composed
        if a.skip == "not_ours" and not rec["skipped"] and not self.store.one(
                "SELECT 1 AS x FROM push_given WHERE call = ?", (a.id,)):
            self._forget(a.id)
            return self._record(a, now, a.skip)
        if rec["skipped"]:
            # never composed: a notice that is an alarm now, a button that is ours now, or something to hear that there
            # was not before
            # (or: a button cleared before its words were read as a mayday)
            if a.poor and rec["skipped"] in ("not_ours", "over"):
                return                                 # (what can't be read any more is no reason to tell it now)
            if rec["skipped"] in WAITING or (rec["skipped"] == "over" and a.tell):
                if not a.skip:
                    self._forget(a.id)
                    self._new(dataclasses.replace(a, at=now), phones, now)
            elif not a.ended:
                again = opened and rec["skipped"] == "over"        # closed before it was told, and open: news now
                if news or again:
                    self._forget(a.id)
                    self._new(dataclasses.replace(a, at=now if again else fresh), phones, now)
            return
        if a.poor and not a.ended and not rec["ended"] and set(self._marks(a.title)) <= set(self._marks(rec["title"])):
            # (it can't be read any more: the better words it was told in stay)
            a = dataclasses.replace(a, title=rec["title"], body=rec["body"], matter=rec.get("matter") or "",
                                    drill=a.drill or bool(rec["drill"]))
        if a.matter and a.ended == bool(rec["ended"]) and not news and self._only_words(a, rec, now):
            return
        # (an airport alert that comes this far has something to send, though its words may be kept already)
        same = not a.matter and (rec["title"], rec["body"], rec["incident"], bool(rec["ended"]), rec["level"], rec["step"]) == \
            (a.title, a.body, a.incident, a.ended, level, step)
        held = self._held(a)
        if same and not opened and not news and held == rec["held"]:
            if rec["born"] < 0:
                self.store.run("UPDATE push_alerts SET born = ? WHERE id = ?", (a.born, a.id))
            return
        # over and told so: other words for it are no news. Kept for a phone still to be sent the closing, not sent again
        if (a.kind == "dispatch" and a.ended and rec["ended"] and not (first or news)
                and (level, step, a.title) == (rec["level"], rec["step"], rec["title"])):
            self.store.run("UPDATE push_alerts SET body = ?, incident = ? WHERE id = ?", (a.body, a.incident, a.id))
            return
        # past the limit a change is still recorded, and sent only to phones that have heard less than the call now is
        # (an airport alert's words have a limit of their own, so another level or a call for it always goes)
        capped = rec["rev"] >= MAX_REVS and not (news or opened or a.ended or first or a.matter)
        words = 0 if news else (rec.get("words") or 0) + int(self._head(a.matter) == self._head(rec.get("matter")))
        rev = rec["rev"] + 1
        reopened = now if opened else rec["reopened"]
        expires = max(rec["expires"], self._keep(a.kind, held, max(fresh, reopened), now), now + UPDATE_MIN_S,
                      a.newest + sources.TTL[a.kind] if a.newest else 0.0)
        with self.store.locked():                      # (no send reads half of it)
            if news or opened or first:                # (a phone that has no row for it yet)
                self._fan(a.id, a.kind, rev, max(fresh, reopened), expires, phones, now)
            self.store.run("UPDATE push_outbox SET rev = ?, expires = ?, state = CASE WHEN state = 'sending' THEN state "
                           "ELSE 'queued' END, attempts = 0, next_at = 0, updated = ? WHERE alert = ? AND NOT (? AND "
                           "device_id IN (SELECT device_id FROM push_given WHERE call = ? AND level >= ? AND step >= ?))",
                           (rev, expires, now, a.id, int(capped), a.id, level, step))
            # (last, so a crash above is redone at the next look)
            self.store.run("UPDATE push_alerts SET rev = ?, level = ?, step = ?, fresh = ?, reopened = ?, held = ?, "
                           "title = ?, body = ?, incident = ?, ended = ?, drill = ?, born = ?, expires = ?, matter = ?, "
                           "matter_at = ?, words = ? WHERE id = ?",
                           (rev, level, step, fresh, reopened, held, a.title, a.body, a.incident, int(a.ended), int(a.drill),
                            a.born, expires, a.matter, now, words, a.id))

    @staticmethod
    def _marks(title: str) -> list[str]:
        """What a title says of how it stands: the alert level, acknowledged."""
        return re.findall(r"level \d|^(?:DRILL: )?Acknowledged", title)

    @staticmethod
    def _head(matter: str | None) -> str:
        return (matter or "").partition("/")[0]

    def _only_words(self, a: sources.Alert, rec: dict, now: float) -> bool:
        """An alert whose words move all the time (Alert.matter), neither ended nor opened since: True when nothing is
        sent for it now; its newest words are kept for a phone still to be sent it. Another title (the level) goes at
        once. Anything else waits until WORDS_AFTER_LOUD_S after the last sound, whose notification it would take the
        place of on a phone out of reach, and WORDS_EVERY_S after the last send; what is only words goes MAX_WORDS
        times."""
        was, matter = rec.get("matter") or "", a.matter    # (no such column before this release's first write)
        if matter.endswith("/") and was:               # (the words last sent for were pushed out by ordinary talk)
            matter += was.rpartition("/")[2]
        # over, the same, or told by a release before this one in its own words (but for another level)
        level = [re.findall(r"level \d", x) for x in (a.title, rec["title"])]
        same = a.ended or matter == was or not was and level[0] == level[1]
        if not same:
            if a.title != rec["title"]:
                return False
            loud = (self.store.one("SELECT MAX(loud_at) AS at FROM push_given WHERE call = ?", (a.id,)) or {}).get("at") or 0.0
            # (a clock set back never holds it longer)
            wait = sources.within(now, loud, WORDS_AFTER_LOUD_S) or sources.within(now, rec["matter_at"], WORDS_EVERY_S)
            if self._head(matter) == self._head(was):
                wait = wait or rec["words"] >= MAX_WORDS
            if not wait:
                return False
            matter = was                               # (still to be sent: a later look finds it)
        if (rec["title"], rec["body"], was) != (a.title, a.body, matter):
            self.store.run("UPDATE push_alerts SET title = ?, body = ?, matter = ? WHERE id = ?",
                           (a.title, a.body, matter, a.id))
        return True

    def _merge(self, a: sources.Alert, rec: dict | None, now: float) -> None:
        """a's call is now part of a.merged_into: what its phones were given counts for that one, and what was still to
        be sent of it is sent of that one instead (a send already on the wire is left to finish; the phone's next waits
        for it). Nothing says "Cancelled"."""
        if rec is None:
            return self._record(dataclasses.replace(a, title="", body=""), now, "merged", into=a.merged_into)
        if rec["into_id"]:
            return
        with self.store.locked():
            into = self._call_of(a.merged_into)
            other = self._alert(into)
            own_reopening = other["reopened"] if other else 0.0       # before this card's is carried over
            if other is None:                          # not composed yet: as this one stands, until its own look
                self.store.run("INSERT INTO push_alerts (id, push_id, kind, rev, level, step, fresh, reopened, title, "
                               "body, incident, ended, drill, skipped, born, expires, created) SELECT ?, push_id, kind, "
                               "rev, level, step, fresh, reopened, title, body, incident, ended, drill, skipped, -1, "
                               "expires, ? FROM push_alerts WHERE id = ?", (into, now, a.id))
                other = self._alert(into)
            else:                      # what was still news of this one is news of that one; composed now if it was not
                self.store.run("UPDATE push_alerts SET skipped = CASE WHEN ? THEN skipped ELSE '' END, fresh = "
                               "MAX(fresh, ?), reopened = MAX(reopened, ?), expires = MAX(expires, ?) WHERE id = ?",
                               (int(bool(rec["skipped"])), rec["fresh"], rec["reopened"], rec["expires"], into))
            for g in self.store.q("SELECT * FROM push_given WHERE call = ?", (a.id,)):
                # a phone that heard nothing of that call: its reopening before the two were one is no reason to sound
                # again. One that did keeps what it is owed
                own = self._given(g["device_id"], into)
                sound_at = g["sound_at"] if own and own["level"] else max(g["sound_at"], own_reopening)
                self._give(g["device_id"], into, g["level"], g["step"], sound_at, g["rev"], g["push_id"])
                if own is None:        # (the survivor takes this one's notification, so its sound is the one to keep)
                    self._loud(g["device_id"], into, g.get("loud_at") or 0.0)
            devices = {r["device_id"] for r in self.store.q(
                "SELECT device_id FROM push_outbox WHERE alert = ? UNION SELECT device_id FROM push_given WHERE call = ?",
                (a.id, a.id))}
            expires = max(other["expires"], rec["expires"], now + UPDATE_MIN_S)
            for device in devices:
                self.store.run("INSERT INTO push_outbox (alert, device_id, kind, rev, expires, state, updated) VALUES "
                               "(?, ?, ?, ?, ?, 'queued', ?) ON CONFLICT(alert, device_id) DO UPDATE SET expires = "
                               "MAX(expires, excluded.expires), state = CASE WHEN state IN ('sending', 'dropped') THEN "
                               "state ELSE 'queued' END, attempts = 0, next_at = 0, updated = excluded.updated",
                               (into, device, other["kind"], other["rev"], expires, now))
            self.store.run("DELETE FROM push_outbox WHERE alert = ? AND state != 'sending'", (a.id,))
            self.store.run("DELETE FROM push_given WHERE call = ?", (a.id,))
            self.store.run("UPDATE push_alerts SET into_id = ?, skipped = 'merged' WHERE id = ?", (into, a.id))

    def _new(self, a: sources.Alert, phones: list[dict], now: float, push_id: str = "") -> None:
        pol = policy(self.settings())[a.kind]
        late = bool(a.first_until) and now > a.first_until
        if a.first_until and not late:          # a radio alarm's first alert may still start: its life counts from now
            a = dataclasses.replace(a, at=now)
        expires = max(self._keep(a.kind, self._held(a), a.at, now), a.newest + sources.TTL[a.kind] if a.newest else 0.0)
        # (after its All clear, words heard are still told: _view)
        skipped = a.skip or ("over" if a.ended and not a.tell else "stale" if late or expires <= now else
                             "" if pol["on"] else "off")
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
        with self.store.locked():
            if not skipped:
                self._fan(a.id, a.kind, 1, a.at, expires, phones, now)
            # (after the rows: a crash between leaves no record, and the next look adds what is missing)
            self._record(a, now, skipped, push_id)

    def _fan(self, alert: str, kind: str, rev: int, at: float, expires: float, phones: list[dict], now: float) -> None:
        """A row for each phone that may have this alert and has none. Can't tell about a person: queued, and asked
        again when it is sent."""
        rows = []
        have = {r["device_id"] for r in self.store.q("SELECT device_id FROM push_outbox WHERE alert = ?", (alert,))}
        for p in phones:
            if p["device_id"] in have or p["created"] > at + 1 or p["notifications"] == "denied":
                continue
            ok, may = self._may(p["device_id"], p["email"])
            if (ok is False or self.choices(p["email"])[kind] == "off"
                    or (kind == "radio" and ok and not self._radio_ok(may))):
                continue
            rows.append((alert, p["device_id"], kind, rev, expires, now))
        self.store.run_all("INSERT OR IGNORE INTO push_outbox (alert, device_id, kind, rev, expires, state, updated) "
                           "VALUES (?, ?, ?, ?, ?, 'queued', ?)", rows)      # (one commit, however many phones)

    # -- sending ----------------------------------------------------------------------------------------------------

    def level(self, view: dict, phone: dict) -> str:
        if view["test"]:
            return payload.CRITICAL if view["test"] == "critical" else payload.ACTIVE
        if not view["sound"]:
            return payload.PASSIVE if view["ended"] else payload.ACTIVE
        if view["sound"] < rule.LOUD or self.choices(phone["email"])[view["kind"]] != "critical":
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
        only = "o.kind = 'emergency' AND " if ordinary >= POOL else ""     # the reserved slots
        rows = self.store.q(
            f"SELECT o.alert, o.device_id, o.kind FROM push_outbox o LEFT JOIN push_given g ON g.device_id = o.device_id "
            f"AND g.call = o.alert WHERE {only}o.state = 'queued' AND o.next_at <= ? "
            "ORDER BY CASE o.kind WHEN 'emergency' THEN 0 WHEN 'dispatch' THEN 1 WHEN 'prealert' THEN 2 ELSE 3 END, "
            "g.call IS NOT NULL, o.updated LIMIT 500", (self.clock(),))
        # one thing of a call at a time to a phone, a merged card's included
        out = {(self._call_of(alert), device) for alert, device in busy}
        row = next((r for r in rows if (self._call_of(r["alert"]), r["device_id"]) not in out), None)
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
        sent = None                                    # what to log of it (_log_send)
        try:
            sent = self._send(key)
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
        if sent is not None:                           # (last: the slot is free and the next send picked)
            self._log_send(*sent)

    def _row(self, key) -> dict | None:
        return self.store.one("SELECT * FROM push_outbox WHERE alert = ? AND device_id = ?", key)

    def _set(self, key, state: str, error: str = "") -> None:
        self.store.run("UPDATE push_outbox SET state = ?, error = ?, updated = ? WHERE alert = ? AND device_id = ?",
                       (state, error, self.clock(), *key))

    def _view(self, key: tuple[str, str], row: dict, now: float,
              words: bool = False, page: dict | None = None) -> tuple[dict | None, dict | None]:
        """What this send says and whether it sounds, decided now; (None, None) when there is nothing to send (the row
        says why, or is gone)."""
        if row["test"]:
            title = "TEST: critical alert" if row["test"] == "critical" else "TEST: alert"
            return {"title": title, "body": "A test from sizeup. Nothing has happened.", "kind": row["kind"],
                    "push_id": row["alert"], "rev": 1, "at": row["expires"] - sources.TTL["prealert"],
                    "expires": row["expires"], "drill": False, "test": row["test"], "incident": "", "ended": False,
                    "sound": rule.LOUD}, None
        rec = self._alert(row["alert"])
        if rec is None or rec["into_id"]:              # part of another alert now: that one's row carries it
            self.store.run("DELETE FROM push_outbox WHERE alert = ? AND device_id = ?", key)
            return None, None
        got = self._given(key[1], row["alert"])
        given = rule.Given(got["level"], got["step"], got["sound_at"]) if got else rule.Given()
        sound = rule.sound(given, rule.Call(rec["level"], rec["step"], rec["fresh"], rec["reopened"], bool(rec["ended"]),
                                            sources.TTL[rec["kind"]], rec["held"]), now)
        # an alarm with words heard, cleared before this phone heard anything of it: told all the same, never critically
        title = rec["title"]
        cleared = bool(words and rec["ended"] and not (got and got["level"]) and now - rec["born"] < rule.HOLD_S)
        if cleared:
            sound = rule.NORMAL
            title = title.replace("All clear: ", "Already cleared: ", 1)[:sources.TITLE_MAX]
        # a press matched to its call at once still warns: silent on a phone that has heard that call critically
        ended, told, heard_as, body = bool(rec["ended"]), False, None, rec["body"]
        if page and page["status"] == "matched" and ended and not (got and got["level"]):
            call = self._given(key[1], self._call_of(f"dispatch:{page['incident_id']}"))
            ended = False
            # (unless the sender said it is another call: then it alerts, whatever this one was matched to)
            if call and call["level"] >= rule.LOUD and not page["another_call"]:
                sound, told = rule.SILENT, True
            else:
                sound, title, body = rule.LOUD, page["title"], page["body"]    # (in the words of one still open)
        # a press that joined a ring, heard by a phone that has the ring: not once it is over or the press withdrawn
        joins = bool(page and got and got["level"] and rec["step"] > got["step"])
        if joins and (page["cancelled_at"] or page["status"] != "open"):     # (read now, maybe after the watcher's look)
            sound = rule.SILENT
        # one person's presses sound critically once in PRESS_AGAIN_S; the next still sounds, ordinarily. Never a ring
        if page and sound == rule.LOUD and page["others"] and (joins or (page["ring_at"] is None and not got)):
            marks = ",".join("?" * len(page["others"]))
            if self.store.one(f"SELECT 1 AS x FROM push_given WHERE device_id = ? AND call IN ({marks}) AND level >= ? "
                              "AND sound_at > ?", (key[1], *page["others"], rule.LOUD, now - PRESS_AGAIN_S)):
                sound, heard_as = rule.NORMAL, rule.LOUD       # (and no critical sound for it later)
        # nothing of it to update and no news any more: not sent, unless it is a mayday still open (shown silently)
        if not sound and not got and not told and not (rec["held"] and not rec["ended"]):
            if rec["ended"]:
                self._set(key, "failed", "over before it was sent")
            else:
                self._set(key, "expired")
            return None, None
        # a critical sound waiting at Apple for a phone that is off is not to arrive past a mayday's 4 h
        expires = min(row["expires"], rec["held"]) if rec["held"] and sound == rule.LOUD else row["expires"]
        return {"title": title, "body": body, "kind": rec["kind"],
                "push_id": got["push_id"] if got else rec["push_id"],
                "rev": max(rec["rev"], got["rev"] + 1) if got else rec["rev"],     # (it ignores an older one)
                "at": max(rec["fresh"], rec["reopened"]), "expires": expires, "drill": bool(rec["drill"]),
                "test": "", "incident": rec["incident"], "ended": ended and not cleared, "sound": sound,
                "given": heard_as or sound,
                # (the step this send's sound is for, when it is a joining press's: see _send)
                "joins": rec["step"] if joins and sound else 0, "respond": self.respond()}, rec

    def _is_notice(self, incident) -> bool:
        try:
            return bool(incident) and self.notice(incident)
        except Exception:  # noqa: BLE001 - the alert goes either way
            return False

    def _send(self, key: tuple[str, str]) -> tuple[str, dict, str] | None:
        """One row's send, and what became of it recorded. Returns (device, view, level) for the log of sends when SNS
        took it or may have."""
        row = self._row(key)                           # as it is now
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
        now = self.clock()
        if row["expires"] <= now:
            return self._set(key, "expired")
        if row["kind"] == "emergency" and not row["test"]:
            wait = 0.0
            if not (self._given(key[1], row["alert"]) or self._was_due(row["alert"])
                    or sources.should_alert(self.cad, row["alert"])):
                wait = ASK_AGAIN_S
            elif not (self._alert(row["alert"]) or {"ended": 1})["ended"] and sources.is_cleared(self.cad, row["alert"]):
                wait = 1.0                         # cleared since it was last read: the next look says so, then it goes
            if wait:
                self.store.run("UPDATE push_outbox SET state = 'queued', next_at = ? WHERE alert = ? AND device_id = ?",
                               (now + wait, *key))
                return
        words = row["kind"] == "emergency" and sources.has_words(self.cad, row["alert"])
        page = sources.page_on(self.cad, row["alert"]) if row["kind"] == "prealert" and not row["test"] else None
        with self.store.locked():                      # (one state of the call, not half of a change)
            view, rec = self._view(key, row, now, words, page)
            if rec is not None and self._hold_silent(key, row, view, now):
                return
        if view is None:
            return
        view["notice"] = self._is_notice(view.get("incident"))     # (asks the CAD: never inside the lock above)
        if row["kind"] == "emergency" and not words and not row["test"]:
            # a button with nothing heard: no FIRST alert after ntfy's own limit, however late it was composed or
            # however often it failed; nor kept at Apple past it
            got = self._given(key[1], row["alert"])
            until = sources.button_until(self.cad, row["alert"]) if not (got and got["level"]) else 0.0
            if until:
                if now >= until:
                    return self._set(key, "expired")
                view["expires"] = min(view["expires"], until)
        level = self.level(view, phone)
        had = None
        if rec is not None:            # from here the phone may have it, whatever becomes of the answer
            had = self._given(key[1], key[0])
            self._give(key[1], key[0], 0, 0, 0.0, view["rev"], view["push_id"])
        stamp = None                   # set once a send with a sound is about to be published
        joins = 0                      # set once a joining press's sound is about to be published
        try:
            if phone["disabled"]:                      # the fault may be gone: ask SNS to use it again
                self._client().set_attributes(phone["endpoint"], {"Enabled": "true"})
            if rec is not None and payload.phase(view) == "new":     # before it goes: not knowing counts as made
                stamp = self.clock()
                self._loud(key[1], key[0], stamp)
            # one press is never heard twice: counted as heard before it goes, so no answer, a restart or another
            # hub taking over sends it again without the sound (the phone has the ring's). Taken back when refused
            if rec is not None and view["joins"]:
                joins = view["joins"]
                self._give(key[1], key[0], 0, joins, 0.0, view["rev"], view["push_id"])
            view["sent_at"] = round(self.clock(), 3)   # this attempt's own, a retry's too
            self._client().publish(phone["endpoint"], payload.message(view, level, phone["env"]),
                                   payload.attributes(view, level, phone["env"], self.clock()))
            view["taken_at"], view["alert"] = self.clock(), key[0]
        except snsmod.SnsError as e:
            if joins and not (snsmod.transient(e) or e.code == "BadAnswer"):
                self.store.run("UPDATE push_given SET step = ? WHERE device_id = ? AND call = ?",
                               (had["step"], key[1], self._call_of(key[0])))
            if rec is not None and had is None and not (snsmod.transient(e) or e.code == "BadAnswer"):
                self.store.run("DELETE FROM push_given WHERE device_id = ? AND call = ? AND level = 0",
                               (key[1], key[0]))          # refused: it has nothing
            if stamp is not None:      # (else no sound was tried: SNS failed at what comes before the publish)
                if snsmod.transient(e) or e.code == "BadAnswer":      # it may have gone, as late as now
                    self._loud(key[1], self._call_of(key[0]), self.clock())
                elif had is not None:                                 # refused: no sound was made, its stamp goes
                    self.store.run("UPDATE push_given SET loud_at = ? WHERE device_id = ? AND call = ? AND "
                                   "loud_at = ?", (had.get("loud_at") or 0.0, key[1], key[0], stamp))
            if e.code in STALE:                        # marked, never deleted here: a bad key rejects every phone
                self.store.run("UPDATE push_phones SET disabled = COALESCE(disabled, ?), refused = ? WHERE device_id = ? "
                               "AND endpoint = ?", (self.clock(), self.clock(), phone["device_id"], phone["endpoint"]))
            self._fail(f"not accepted: {e.code}")
            if e.code in STALE:
                self._many_refused()
            if e.code in PERMANENT:
                self._set(key, "failed", e.code)
            else:
                self._retry(key, e.code)
            if "sent_at" in view and (snsmod.transient(e) or e.code == "BadAnswer"):     # not known: it may have arrived
                return key[1], view, level
            return None
        # (a refusal stands until the app registers again or, as here, a later send is taken: working())
        self.store.run("UPDATE push_phones SET disabled = NULL, accepted = ? WHERE device_id = ?",
                       (self.clock(), phone["device_id"]))
        with self.store.locked():
            if rec is not None:                        # what the phone has now (of the call it is part of by now)
                call = self._call_of(key[0])
                sounded = view["sound"]
                got = self._given(key[1], call)
                self._give(key[1], call, view["given"], rec["step"] if sounded else (got or {"step": 0})["step"],
                           self.clock() if sounded else 0.0, view["rev"], view["push_id"])
                if payload.phase(view) == "new":      # counted from when SNS took it, however slow (merged since too)
                    self._loud(key[1], call, self.clock())
            self.store.run("UPDATE push_outbox SET attempts = 0, next_at = 0, error = '', updated = ?, state = CASE WHEN "
                           "rev = ? THEN 'accepted' ELSE 'queued' END WHERE alert = ? AND device_id = ?",
                           (self.clock(), row["rev"], *key))     # (changed while in flight: the newer goes next)
        return key[1], view, level

    def _log_send(self, device_id: str, view: dict, level: str) -> None:
        """This send, for the phone's report of it (#1431). Last, after the send is recorded and its slot freed, and best
        effort: whatever fails here, no send fails, waits or goes again for it. Never raises."""
        try:
            if self.timing():
                if view.get("taken_at") and not (view["drill"] or view["test"]) and payload.phase(view) == "new":
                    self._step(view["alert"], app=(view["sent_at"], view["taken_at"]))
                self.store.run_briefly(          # (only for a phone still registered: none comes back after unregister)
                    "INSERT OR IGNORE INTO push_sends (device_id, push_id, rev, sent_at, kind, level, drill, test) "
                    "SELECT ?, ?, ?, ?, ?, ?, ?, ? FROM push_phones WHERE device_id = ?",
                    (device_id, view["push_id"], view["rev"], view["sent_at"], view["kind"], level,
                     int(bool(view["drill"])), int(bool(view["test"])), device_id))
        except Exception as e:  # noqa: BLE001
            try:
                self.log(f"push: send not logged: {type(e).__name__}")
            except Exception:  # noqa: BLE001
                pass

    def ntfy_told(self, alert: str, queued: float, sent: float, answered: float) -> None:
        """ntfy took its push about this alert (notify.py on_told, on its thread): only remembered here."""
        if self.timing() and self.active():
            self._step(alert, ntfy=(sent, answered), queued=queued)

    def _step(self, alert: str, **times) -> None:
        """The first of each counts: the phones of a call are sent to side by side."""
        with self._steps_lock:
            mine = self._steps.setdefault(alert, {"since": self.clock()})
            for k, v in times.items():
                mine.setdefault(k, v)

    def _keep_steps(self) -> None:
        """One row for each alert sent a moment ago (#1764). By then its page is on the call. Best effort: a restart
        before that loses them. What was kept is remembered a while, so that a phone told later is no second alert."""
        now = self.clock()
        with self._steps_lock:
            self._steps = {a: m for a, m in self._steps.items() if now - m["since"] < STEPS_MAX_S}
            due = [(a, m) for a, m in self._steps.items() if "kept" not in m and now - m["since"] >= STEPS_AFTER_S]
            for _, m in due:
                m["kept"] = True
        for alert, m in due:
            try:
                got = sources.moments(self.cad, alert)
                raised = got and (m.get("queued") if alert.startswith("aircraft:") else None) or got and got["raised"]
                if not raised or not self._may_send():
                    continue
                steps = [None if t is None else t - raised for t in (got["heard"], got["text"], *m.get("app", (None, None)),
                                                                    *m.get("ntfy", (None, None)))]
                # before it: how long before (a button is raised while it is still being heard: no step)
                steps = [None if s is None or not -1.0 <= s <= STEPS_MAX_S else round(max(0.0, s), 3)
                         for s in (*(None if s is None else -s for s in steps[:2]), *steps[2:])]
                if any(s is not None for s in steps[2:]):
                    steps.append(got["held"] and round(max(0.0, got["held"] - raised), 3))
                    self.store.run_briefly("INSERT INTO push_steps (id, kind, day, heard_s, text_s, app_sent_s, app_taken_s, "
                                           "ntfy_sent_s, ntfy_taken_s, held_s) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                           (secrets.randbits(62), alert.partition(":")[0], int(raised // 86400) * 86400,
                                            *steps))
            except Exception as e:  # noqa: BLE001 - only a measure
                with contextlib.suppress(Exception):
                    self.log(f"push: steps not kept: {type(e).__name__}")

    def take_times(self, device_id: str, clock_offset: float, items: list[dict]) -> None:
        """What a phone says of alerts it was sent (PUT /me/alert-times; the items are the schema's). An item counts
        only if this phone was sent it, it was no drill or test and its times make sense; anything else is dropped
        without a word. A later report of a send fills in a time that was missing, never overwrites one. PushError(503)
        when the database stays busy; a write refused (FencedWrite) is the caller's."""
        try:
            version = str(self.signin.app_version(device_id))
        except Exception as e:  # noqa: BLE001 - the times count without it
            self.log(f"push: app version not read: {type(e).__name__}")
            version = ""
        try:
            for it in items:
                with self.store.briefly(TIMES_WAIT_S):
                    self._take_time(device_id, version, clock_offset, it)
        except (TimeoutError, sqlite3.OperationalError) as e:
            if isinstance(e, sqlite3.OperationalError) and not re.search("locked|busy", str(e)):
                raise
            raise PushError(503, "busy", "the hub is busy: try again", retry_after=1) from None

    def _take_time(self, device_id: str, version: str, clock_offset: float, it: dict) -> None:
        if not self.store.has("push_sends"):
            return
        where = "device_id = ? AND push_id = ? AND rev = ? AND ABS(sent_at - ?) < 0.0005"    # (to the ms)
        args = (device_id, it["push_id"], it["rev"], it["sent_at"])
        s = self.store.one(f"SELECT sent_at, kind, level, kept FROM push_sends WHERE {where} AND NOT drill AND NOT test",
                           args)
        if s is None:
            return
        by = it.get("received_by") or "wake"
        took = [None if it[k] is None else round(it[k] - clock_offset - s["sent_at"], 3)
                for k in ("received_at", "delivered_at")]
        if by not in ("screen", "wake"):           # (a newer app's word: that time says nothing we can count)
            took[0], by = None, "wake"
        if took == [None, None] or any(t is not None and not -EARLY_S <= t <= LATE_S for t in took):
            return
        row = s["kept"]
        if row is None:          # the link first: a hub that dies here loses a time, and can never count one twice
            row = secrets.randbits(62)
            if not self.store.run(f"UPDATE push_sends SET kept = ? WHERE {where} AND kept IS NULL", (row, *args)):
                return
        # (on screen is when it came, a wake-up maybe long after: the first replaces the second, never the other way)
        better = "(received_s IS NULL OR (excluded.received_by = 'screen' AND received_by != 'screen'))"
        self.store.run("INSERT INTO push_times (id, kind, level, app_version, day, received_s, delivered_s, received_by) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                       f"received_by = CASE WHEN excluded.received_s IS NOT NULL AND {better} THEN excluded.received_by "
                       "ELSE received_by END, "
                       f"received_s = CASE WHEN excluded.received_s IS NOT NULL AND {better} THEN excluded.received_s "
                       "ELSE received_s END, "
                       "delivered_s = COALESCE(delivered_s, excluded.delivered_s)",
                       (row, s["kind"], s["level"], version, int(s["sent_at"] // 86400) * 86400,
                        *(None if t is None else max(0.0, t) for t in took), by if took[0] is not None else "wake"))

    def time_rows(self) -> list[dict]:
        """Health's rows of how fast alerts go and arrive, one per kind (admins only), over the last 7 UTC days; []
        while the flag is off or with nothing to show. Read aside: never behind a send's lock."""
        try:
            if not (self.active() and self.timing()):
                return []
            with self.store.aside() as q:
                tables = {r["name"] for r in q("SELECT name FROM sqlite_master WHERE type = 'table'")}
                first = (int(self.clock() // 86400) - TIMES_SHOWN_S // 86400 + 1) * 86400
                # (* : a hub that has not written yet since its update has no received_by there)
                rows = q("SELECT * FROM push_times WHERE day >= ?", (first,)) if "push_times" in tables else []
                steps = q("SELECT * FROM push_steps WHERE day >= ?", (first,)) if "push_steps" in tables else []
            out = []
            for kind in KINDS:
                why = self._steps_line([r for r in steps if r["kind"] == kind])
                mine = [r for r in rows if r["kind"] == kind]
                screen = [r for r in mine if r.get("received_by") == "screen"]
                for word, key, of in (("arrived", "received_s", screen), ("at Apple", "delivered_s", mine),
                                      ("woken", "received_s", [r for r in mine if r not in screen])):
                    if v := [r[key] for r in of if r[key] is not None]:
                        why.append(f"{word} {statistics.median(v):.1f} / {max(v):.1f} s ({len(v)})")
                if why:
                    out.append({"key": f"push_times_{kind}", "label": f"Alert time: {kind}", "at": None, "untimed": True,
                                "state": "ok", "title": TIMES_HINT, "why": " · ".join(why)})
            return out
        except Exception as e:  # noqa: BLE001
            return [{"key": "push_times", "label": "Alert times", "at": None, "untimed": True, "state": "error",
                     "why": type(e).__name__}]

    @staticmethod
    def _steps_line(rows: list[dict]) -> list[str]:
        """The steps as Health says them: "heard to text 5.1 s, to raised 0.9 s (4)", "app sent 0.02, taken 0.11 s (8)",
        "app alone sent ..." (no ntfy to compare), "held 20.0 s, sent 0.02 s after (2)"."""
        out = []
        both = [(r["heard_s"] - r["text_s"], r["text_s"]) for r in rows if r["heard_s"] is not None and r["text_s"] is not None]
        alone = [r["heard_s"] for r in rows if r["heard_s"] is not None and r["text_s"] is None]
        if both:
            a, b = (statistics.median(v) for v in zip(*both))
            out.append(f"heard to text {a:.1f} s, to raised {b:.1f} s ({len(both)})")
        elif alone:
            out.append(f"heard to raised {statistics.median(alone):.1f} s ({len(alone)})")
        # side by side only over the alerts both sent; an alert held back on purpose is not the app's slowness
        held = [r for r in rows if r["held_s"] is not None and r["app_sent_s"] is not None]
        rest = [r for r in rows if r["held_s"] is None]
        def went(r: dict, way: str) -> bool:
            return r[f"{way}_sent_s"] is not None and r[f"{way}_taken_s"] is not None
        same, others = [], []
        for r in rest:
            (same if went(r, "app") and went(r, "ntfy") else others).append(r)
        for of, alone in ((same, ""), (others, " alone")):
            for way, word in (("app", "taken"), ("ntfy", "answered")):
                if got := [r for r in of if went(r, way)]:
                    a, b = (statistics.median(r[f"{way}_{k}_s"] for r in got) for k in ("sent", "taken"))
                    out.append(f"{way}{alone} sent {a:.2f}, {word} {b:.2f} s ({len(got)})")
        if held:
            out.append(f"held {statistics.median(r['held_s'] for r in held):.1f} s, sent "
                       f"{statistics.median(max(0.0, r['app_sent_s'] - r['held_s']) for r in held):.2f} s after ({len(held)})")
        return out

    def _retry(self, key, error: str) -> None:
        row = self._row(key)
        if row is None:
            return
        now = self.clock()
        next_at = now + BACKOFF_S[min(row["attempts"], len(BACKOFF_S) - 1)]
        next_at = max(now + 0.5, min(next_at, row["expires"] - 1))       # one more try before it expires
        self.store.run("UPDATE push_outbox SET state = 'queued', attempts = attempts + 1, next_at = ?, error = ?, "
                       "updated = ? WHERE alert = ? AND device_id = ?", (next_at, error, now, *key))

    # -- what the app is told of a pre-alert -------------------------------------------------------------------------

    def delivery(self, pid: int) -> dict:
        """`delivery` of pre-alert `pid` (docs/mobile-api.md section 4.1): {state, phones}. handed_off: the phones SNS
        took a message for. queued: the phones one is still going to (None: not worked out). none: no phone has one or
        is going to. Called inside a press: reads only, never waits for a send or the watcher, never raises. What was
        sent stays sent (the phone may sign out after), and what cannot be read is never none."""
        try:
            out = self._delivery(pid)
        except Exception as e:  # noqa: BLE001 - a press is answered whatever happens here
            if not isinstance(e, TimeoutError):            # (a moment's wait for another read is no fault)
                self._fail(f"delivery: {type(e).__name__}")
            out = {"state": "queued", "phones": None}
            if pid not in self._sent:
                return out
        if out["state"] == "handed_off":
            self._sent[pid] = out["phones"]
            while len(self._sent) > SENT_KEPT:
                self._sent.pop(next(iter(self._sent)), None)
        elif pid in self._sent and (out["state"] == "none" or out["phones"] is None):
            return {"state": "handed_off", "phones": self._sent[pid]}
        return out

    def _delivery(self, pid: int) -> dict:
        alert, out = f"prealert:{pid}", {"state": "none", "phones": None}
        # the 30 s count from when the hub took the press, which may be well after the tap (MAX_AGE_S)
        r = self.cad.store.one("SELECT p.at, i.last_at, (SELECT MAX(accepted_at) FROM incoming_page_keys k WHERE "
                               "k.prealert_id = p.id) AS taken FROM prealerts p LEFT JOIN incoming_pages i ON "
                               "i.prealert_id = p.id WHERE p.id = ?", (pid,))
        if r is None:
            return out
        age = self.clock() - max(r["last_at"] or r["at"], r["taken"] or 0.0)
        wanted = policy(self.settings())["prealert"]["on"]
        with self.store.aside() as q:
            taken = {x["device_id"] for x in q(
                "SELECT device_id FROM push_given WHERE call = ? AND level > 0 UNION SELECT device_id FROM "
                "push_outbox WHERE alert = ? AND state = 'accepted'", (alert, alert))}
            going = [x for x in q(
                "SELECT device_id, attempts, error FROM push_outbox WHERE alert = ? AND state IN ('queued', "
                "'sending')", (alert,)) if x["device_id"] not in taken and x["error"] not in REFUSED]
            # a phone not tried yet is waited for; one being tried again is not, once another has the message
            untried = any(not x["attempts"] for x in going)
            if taken and not (untried and self.on() and age <= PAGE_LATE_S):
                return {"state": "handed_off", "phones": len(taken)}
            if not self.on() or age > PAGE_LATE_S:
                return out
            if going:
                return {"state": "queued", "phones": len(taken) + len(going)}
            rec = q("SELECT skipped FROM push_alerts WHERE id = ?", (alert,))
            if rec:                      # looked at, and no phone is left for it
                early = rec[0]["skipped"] == "over" and age <= PAGE_SETTLE_S
                return {"state": "queued", "phones": None} if early else out
            # the watcher has not looked yet: who could be sent it
            off = {c["email"] for c in q("SELECT email, choices FROM push_choices")
                   if json.loads(c["choices"]).get("prealert") == "off"}
            may = [p for p in q("SELECT email, notifications, created FROM push_phones")
                   if p["notifications"] != "denied" and p["created"] <= r["at"] + 1 and p["email"].lower() not in off]
        return {"state": "queued", "phones": len(may)} if wanted and may else out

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
