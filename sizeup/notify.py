"""Push notifications out through ntfy (https://ntfy.sh): the one place sizeup publishes anything.

    publish(server, topic, title, body, priority=3, tags=(), click="", who=None)   one message, now;
                                     NotifyError with the reason when ntfy didn't take it
    Notifier(server, topic, log)     the same from a background thread (send() never blocks the caller,
                                     a few retries on a network error), for the hub's station-health alerts
                                     (sizeup/cloud/health.py) and anything else that pages a person (#128)

Who (user, 2026-10-14: "we want it to include info on who was called or mentioned"): every message
can carry a Who (or a dict of the same fields): the units (code and name), the talker, the channel, the
incident (number, address), the station, the dongle, and a short detail. who_line() renders it the same
way for every caller, after the title, so a phone's lock screen says who and where:

    MAYDAY · E64 P1 (Engine 64) on FG1 · 26-000015 100 S Ridge St
    Station silent 4 min · Port Chester FD · last heard 14:32
    FG1 not running · SDR 00000102 on FG1

Publishing is ntfy's JSON form (POST <server>/ with {topic, title, message, priority, tags, click}), so
titles and bodies can be any UTF-8. ntfy topics are public by name: whoever knows the name can read and
post, so a topic of ours is a long random name (docs/cloud.md "Station health and alerts").

Three topics, by kind (route(), Pushes; user, 2026-11-01; intel's own only: admin, 2026-11-17):

    ALERTS  [alerts] ntfy_topic / SIZEUP_ALERT_TOPIC (the hub: SSM /sizeup-hub/alert-topic): incident-level
            alarms: the emergency buttons (P25, MDC, FleetSync) and the fireground mayday (sizeup/cad/alarms.py),
            aircraft emergency squawks (sizeup/aircraft.py through the alarms), their acknowledgements, all
            clears and "Ended" notices; the airport pre-alerts (sizeup/cad/airport_alerts.py, #233: HPN ATC), once each
    STATUS  [alerts] status_topic / SIZEUP_STATUS_TOPIC (the hub: SSM /sizeup-hub/status-topic): the system's
            own health: station health (sizeup/cloud/health.py: silent, behind, update failed, a dongle gone, a
            job / whisper / trunk-recorder down, a stuck channel, the outbox, the disk, the whisper queue), Amazon
            Transcribe failing, its monthly budget at 80 % / 100 %, the hub's own error spikes (sizeup/errwatch.py,
            #285), and their recovery notices

    INTEL   [alerts] intel_topic / SIZEUP_INTEL_TOPIC: radio-intelligence pre-alerts (sizeup/intel: what the police
            or fire chatter said, where), the "intel thread". ONLY its own topic, a different channel from sizeup's
            own pre-alerts (admin, 2026-11-17): never the alerts or status topic. Not set: intel pushes are not sent
            (the engine counts each event "held", unsent), the startup line says "intel → off (no intel topic set)" and
            Settings > Station > Health has a warning row (Pushes.intel_health(); never a push about it). An intel
            topic equal to the alerts or status topic (case aside) is refused: Settings won't save it (nor an alerts /
            status topic equal to the intel one), the config drops it at startup with a log line, and effective()
            refuses it again at every send (source "same").

Only one of alerts / status set: both of those kinds go there (as before the split; FALLBACK). Neither: no alarms or
status pushes. The app logs at startup where each kind goes (Pushes.line(): "topic set (SSM)", "off", never a topic's
name).

Settings > Platform > Alerts > Pushes (admins only) can change either topic and the server (Pushes, the CAD
settings' section "notify"): Settings win over env / SSM, which win over the config file; empty = that default;
Turn off = no pushes of that kind. Read at every send: no restart. A test push ("sizeup test: status topic")
goes to the topic in effect. The names are shown to admins only: never in the audit log (a fingerprint),
the activity, the settings export, the status endpoint or the logs.

NEVER a protected topic: the ones sizeup SUBSCRIBES to (Tapout's pre-alert feed, sizeup/prealert.py: one pages the
fire crew's phones) are only read. No topic name is in the code or the repo: the protected set is DERIVED, every
topic the app is configured to subscribe to ([prealert] in the config, SIZEUP_PREALERT_*_TOPIC, or Settings >
Platform > Alerts > Pushes > Phone pre-alert topics), plus the extra ones an admin lists there (Pushes.protected()). topic_problem()
refuses them (and anything that isn't a plain topic name), the config refuses them ([alerts] ntfy_topic), and the Notifier
refuses them again right before every request is made: a mistake in one place can't page the crew. The match is the
whole name (case aside): a topic of ours that merely contains one of those names is fine.

Under the derived set, a static backstop (PROTECTED_SHA256, always_protected()): the SHA-256 of a few names refused
everywhere and always, whatever was derived (nothing yet, Settings unread, a caller that passes no protected set):
topic_problem(), publish() itself before any request, the Notifier, the replica watch (sizeup/replicawatch.py).
"""

from __future__ import annotations

import hashlib
import json
import queue
import re
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from typing import Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

DEFAULT_SERVER = "https://ntfy.sh"
# No topic name is written here or anywhere in the repo: the topics never published to are derived (Pushes.protected()).
TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")
# A backstop, not the mechanism: the SHA-256 (of the name, stripped and lowercased) of topics that are never published
# to even when the derived set is empty or was not passed (a fresh install before an admin fills Settings; the replica
# watch, which never reads Settings; a direct publish() call). These are names that were once public in this
# repository's history, so a hash gives nothing away that the history doesn't; the names themselves stay out of the
# code. The derived set (Pushes.protected(): whatever the app subscribes to, plus Settings' list) remains the main
# mechanism and covers any topic subscribed to later: do not grow this list instead of deriving.
PROTECTED_SHA256 = frozenset({
    "3b22c9d680acd78cc304eb48198373baf3945c93237275506cce4e3cf5db7fc1",
    "a12ee8b929f57c479d30c4970a460764933b683fce54a56850899d2d5be71347",
})
PROTECTED_WHY = ("that is a protected topic (one sizeup subscribes to, or that Settings lists as protected): never "
                 "publish there; choose a new, long random topic of our own")
MIN_TOPIC_LEN = 12          # a short name is easy to guess (and to read along with)
PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5, "max": 5}
ALERTS, STATUS = "alerts", "status"     # the kinds of push (route()): incident alarms; the system's own health
INTEL = "intel"                         # radio-intelligence pre-alerts (sizeup/intel)
KINDS = (ALERTS, STATUS, INTEL)
# A kind with no topic of its own goes where this one goes: alerts and status share the one set. Turned off: no fallback
# for that kind. INTEL has none: no topic of its own, no intel pushes (never the alerts' or status' channel, 2026-11-17).
FALLBACK = {STATUS: ALERTS, ALERTS: STATUS}
INTEL_SAME_WHY = "the intel topic must differ from the alerts and status topics"
TIMEOUT_S = 10.0
RETRIES = (2.0, 10.0, 30.0)     # Notifier: waits between attempts after a network error or a 5xx/429


# (#1764) Which alert of the app's ("emergency:5") the sends of this thread are about, and who is told how long each
# took: on_told(alert, queued at, sent at, answered at), on the notify thread once ntfy took it
_about = threading.local()
on_told: Callable[[str, float, float, float], None] | None = None


@contextmanager
def about(alert: str):
    _about.alert = alert
    try:
        yield
    finally:
        _about.alert = ""


class NotifyError(RuntimeError):
    pass


class NotifyOff(NotifyError):
    """Outbound is off in this process (sizeup/outbound.py): never retried, the message is dropped at once."""
    final = True
    code = "outbound off"          # what failure() says of it


@dataclass(frozen=True)
class Who:
    """Who and where a notification is about; every field optional."""
    units: tuple = ()          # ("E64 P1", "Engine 64") pairs (code, name), or plain codes
    talker: str = ""           # who keyed up, when not one of the units (a radio ID, an alias)
    channel: str = ""          # "FG1", "Fire/EMS 15"
    incident: str = ""         # the CAD's event number "26-000015"
    address: str = ""          # "100 S Ridge St"
    station: str = ""          # the station's name (station health)
    dongle: str = ""           # "SDR 00000102"
    detail: str = ""           # "last heard 14:32"

    @classmethod
    def of(cls, x) -> Who | None:
        """A Who from a Who, a dict with these keys (others ignored) or None."""
        if x is None or isinstance(x, Who):
            return x
        if not isinstance(x, dict):
            raise TypeError("who: a Who or a dict")
        names = {f.name for f in fields(cls)}
        d = {k: v for k, v in x.items() if k in names}
        units = d.get("units") or ()
        d["units"] = tuple(tuple(u)[:2] if isinstance(u, (list, tuple)) else (str(u),) for u in units)
        return cls(**{k: (v if k == "units" else str(v or "")) for k, v in d.items()})

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v}


def _unit(u) -> str:
    code, name = (tuple(u) + ("", ""))[:2] if isinstance(u, (list, tuple)) else (str(u), "")
    code, name = str(code).strip(), str(name).strip()
    return f"{code} ({name})" if name and code and name.lower() != code.lower() else (code or name)


def who_line(who) -> str:
    """The Who as one line: units (or the talker) on the channel · the incident and address · the station ·
    the dongle · the detail. "" for nobody."""
    w = Who.of(who)
    if w is None:
        return ""
    head = ", ".join(x for x in (_unit(u) for u in w.units) if x) or w.talker.strip()
    if w.units and w.talker.strip() and w.talker.strip() not in head:
        head += f" ({w.talker.strip()})"
    dongle = w.dongle.strip()
    if w.channel.strip():
        on = f"on {w.channel.strip()}"
        if head:
            head = f"{head} {on}"
        elif dongle:
            dongle, head = f"{dongle} {on}", ""
        else:
            head = w.channel.strip()
    inc = " ".join(x for x in (w.incident.strip(), w.address.strip()) if x)
    return " · ".join(x for x in (head, inc, w.station.strip(), dongle, w.detail.strip()) if x)


def compose(title: str, who=None) -> str:
    """The push title: the title, then who_line() ("MAYDAY · E64 P1 (Engine 64) on FG1 · 26-000015 ...")."""
    line = who_line(who)
    return f"{title} · {line}" if line and title else (title or line)


def always_protected(topic: str) -> bool:
    """True for a topic of the static backstop (PROTECTED_SHA256): never published to, whatever the derived set says."""
    t = str(topic or "").strip().lower()
    return bool(t) and hashlib.sha256(t.encode("utf-8", "replace")).hexdigest() in PROTECTED_SHA256


def topic_problem(topic: str, protected: Iterable[str] = ()) -> str:
    """"" for a topic sizeup may publish to, else why not. protected: the topics it never publishes to (the ones it
    subscribes to, and any an admin added), by whole name, case aside. The static backstop (always_protected()) is
    refused too, whatever protected holds. Never the name in the answer."""
    t = (topic or "").strip()
    if always_protected(t):
        return PROTECTED_WHY
    if not TOPIC.fullmatch(t):
        return "an ntfy topic name: letters, digits, - and _ (at most 64)"
    banned = {str(x).strip().lower() for x in protected if str(x).strip()}
    if t.lower() in banned:
        return PROTECTED_WHY
    if len(t) < MIN_TOPIC_LEN:
        return f"at least {MIN_TOPIC_LEN} characters: ntfy topics are public by name, so make it long and random"
    return ""


def same_topic(topic: str, others: Iterable[str]) -> bool:
    """True when topic (trimmed, case aside) is one of others: an intel topic that is an alerts or status one."""
    t = (topic or "").strip().lower()
    return bool(t) and t in {str(o or "").strip().lower() for o in others}


def route(alert_topic: str = "", status_topic: str = "", intel_topic: str = "") -> dict[str, str]:
    """Which topic each kind of push goes to: {ALERTS, STATUS, INTEL: topic}, "" for none. Only one of alerts /
    status set: both kinds go to it. Neither: no pushes of those kinds. Intel: its own only, never the alerts' or the
    status' (no fallback); one that is the alerts or status topic (case aside) is refused ("")."""
    a, s, i = (alert_topic or "").strip(), (status_topic or "").strip(), (intel_topic or "").strip()
    return {ALERTS: a or s, STATUS: s or a, INTEL: "" if same_topic(i, (a, s)) else i}


def server_problem(server: str) -> str:
    """"" for a usable ntfy server URL (https, or plain http only to this machine: a test server)."""
    m = re.fullmatch(r"(https?)://([^/:?#\s]+)(:\d+)?/?", server or "")
    if not m:
        return 'the ntfy server, "https://ntfy.sh"'
    if m.group(1) == "http" and m.group(2) not in ("127.0.0.1", "localhost", "::1"):
        return "https:// (plain http only to this machine)"
    return ""


def _priority(p) -> int:
    if isinstance(p, str):
        if p.strip().lower() in PRIORITIES:
            return PRIORITIES[p.strip().lower()]
        p = int(p) if p.strip().isdigit() else 3
    return min(5, max(1, int(p or 3)))


def publish(server: str, topic: str, title: str, body: str, priority: int | str = 3,
            tags: Iterable[str] = (), click: str = "", timeout: float = TIMEOUT_S, who=None, actions=(),
            protected: Iterable[str] = ()) -> dict:
    """One message to ntfy: its answer ({id, time, ...}). NotifyError when it can't be sent or was refused.
    who: a Who / dict: rendered into the title (compose()). actions: ntfy "view" buttons, [{label, url}] (https only,
    at most 3: a radio pre-alert's "Listen", sizeup/intel/listen.py). protected: topics refused by whole name
    (Pushes.protected()). The static backstop (always_protected()) is refused here whatever protected is: this is the
    function that makes the request, so no caller can reach such a topic through it."""
    if always_protected(topic):
        err = NotifyError(PROTECTED_WHY)
        err.code = "a protected topic"  # type: ignore[attr-defined]
        raise err
    server = (server or DEFAULT_SERVER).rstrip("/")
    from sizeup import outbound
    if off := outbound.check("ntfy", server):     # a hub on a restored copy never pushes (sizeup/outbound.py)
        raise NotifyOff(off)
    why = server_problem(server) or topic_problem(topic, protected)
    if why:
        raise NotifyError(why)
    title = compose(str(title), who)
    msg = {"topic": topic.strip(), "title": title[:250], "message": str(body)[:4000] or title[:250],
           "priority": _priority(priority), "tags": [str(t)[:40] for t in tags if str(t).strip()][:5]}
    if click and urlsplit(click).scheme in ("https", "http"):
        msg["click"] = click
    acts = [{"action": "view", "label": str(a.get("label") or "Open")[:40], "url": str(a["url"]), "clear": False}
            for a in actions or () if isinstance(a, dict) and urlsplit(str(a.get("url") or "")).scheme == "https"][:3]
    if acts:
        msg["actions"] = acts
    req = Request(server + "/", data=json.dumps(msg).encode(), method="POST",
                  headers={"Content-Type": "application/json", "User-Agent": "sizeup-notify"})
    try:
        with urlopen(req, timeout=timeout) as r:
            raw = r.read(65536)
    except HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read(4096) or b"{}").get("error", "")
        except (ValueError, AttributeError, OSError):
            pass
        err = NotifyError(f"ntfy refused it: HTTP {e.code}" + (f" ({detail})" if detail else ""))
        err.status = e.code  # type: ignore[attr-defined]
        raise err from None
    except (URLError, OSError, TimeoutError) as e:
        err = NotifyError(f"can't reach {urlsplit(server).hostname}: {getattr(e, 'reason', e)}")
        err.code = f"unreachable ({type(e).__name__})"  # type: ignore[attr-defined]
        raise err from None
    try:
        out = json.loads(raw or b"{}")
    except ValueError:
        out = {}
    return out if isinstance(out, dict) else {}


class Notifier:
    """publish() from one background thread, in order: send() returns at once. Off (send() does nothing,
    enabled False) without a topic. A message that can't go after a few tries is logged and dropped."""

    def __init__(self, server: str, topic: str, log: Callable[[str], None] = print,
                 sleep: Callable[[float], None] = time.sleep, retries: tuple[float, ...] = RETRIES,
                 protected: Callable[[], Iterable[str]] | None = None, lane: str = ""):
        self.server, self.topic, self.log = (server or DEFAULT_SERVER).rstrip("/"), (topic or "").strip(), log
        self.lane = lane                                # what a log line calls it ("main", "intel"): never the topic
        self.sleep, self.retries = sleep, retries
        self.protected = protected or (lambda: ())      # asked again at every request: Settings can add to it any time
        why = (server_problem(self.server) or topic_problem(self.topic, self._protected())) if self.topic else ""
        if why:
            log(f"notify: off: {why}")
            self.topic = ""
        self.sent = self.failed = 0
        self.last_error = ""
        self.last_at, self.last_ok = 0.0, False     # the last push delivered or given up on: when, and whether it went
        self._q: queue.Queue = queue.Queue(maxsize=200)
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def _protected(self) -> tuple[str, ...]:
        try:
            return tuple(self.protected())
        except Exception:  # noqa: BLE001 - can't tell what is protected: publish nowhere (a caller's refusal below)
            return (UNKNOWN,)

    @property
    def enabled(self) -> bool:
        return bool(self.topic)

    def send(self, title: str, body: str, priority: int | str = 3, tags: Iterable[str] = (), click: str = "",
             who=None, actions=(), done: Callable[[dict], None] | None = None) -> bool:
        """Queued for sending: True; off or the queue full: False. who: a Who / dict (compose()). done: called once on
        the notify thread with the outcome, {ok, at, status, id} when ntfy took it, {ok: False, at, status (0: none),
        error} when given up on (an intel event's delivery, sizeup/intel/engine.py)."""
        if not self.enabled:
            return False
        alert = getattr(_about, "alert", "")
        try:
            self._q.put_nowait((title, body, priority, tuple(tags), click, Who.of(who), tuple(actions or ()), done,
                                (alert, time.time()) if alert else None))
        except queue.Full:
            self.log(f"notify: too many waiting: a push dropped ({self._what(title)})")   # never its title
            return False
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="notify", daemon=True)
                self._thread.start()
        return True

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait until everything queued was sent or given up on (tests)."""
        end = time.time() + timeout
        while time.time() < end:
            if self._q.unfinished_tasks == 0:
                return True
            time.sleep(0.02)
        return False

    def _run(self) -> None:
        while True:
            try:
                item = self._q.get(timeout=30.0)
            except queue.Empty:
                return
            try:
                self._deliver(*item)
            finally:
                self._q.task_done()

    def _deliver(self, title, body, priority, tags, click, who=None, actions=(), done=None,
                 told=None) -> None:
        status, began = 0, time.time()
        for attempt in range(len(self.retries) + 1):
            try:
                prot = self._protected()
                # protected since this Notifier was made (or, the static backstop, always)
                if UNKNOWN in prot or always_protected(self.topic) or topic_problem(self.topic, prot):
                    err = NotifyError("not sent: a protected topic (one sizeup subscribes to)")
                    err.code = "a protected topic"  # type: ignore[attr-defined]
                    raise err
                out = publish(self.server, self.topic, title, body, priority, tags, click, who=who, actions=actions)
                self.sent += 1
                self.last_error = ""
                self.last_at, self.last_ok = time.time(), True
                # urlopen raises on anything but 2xx; ntfy answers 200 with the message's JSON
                _done(done, {"ok": True, "at": self.last_at, "status": 200, "id": str((out or {}).get("id") or "")[:64]})
                if told is not None and on_told is not None:
                    try:
                        on_told(*told, began, self.last_at)
                    except Exception as e:  # noqa: BLE001 - it went
                        self.log(f"notify: times: {type(e).__name__}")
                return
            except NotifyError as e:
                self.last_error = failure(e)
                status = getattr(e, "status", 0)
                if getattr(e, "final", False) or (status and status != 429 and status < 500):   # refused for good
                    break
                if attempt < len(self.retries):
                    self.sleep(self.retries[attempt])
        self.failed += 1
        self.last_at, self.last_ok = time.time(), False
        self.log(f"notify: not sent ({self.last_error}): {self._what(title)}")   # never its title: an address, a name
        _done(done, {"ok": False, "at": self.last_at, "status": status, "error": self.last_error[:200]})


    def _what(self, title) -> str:
        """A push as a log line names it: its lane and its title's length. Never the title (an intel pre-alert's holds
        the town or the highway, sizeup/intel/push.py compose()): the hub's log goes to CloudWatch."""
        return f"{self.lane or 'push'}, {len(str(title or ''))} chars"


def failure(e: Exception) -> str:
    """A push not sent, as the log, Health and an intel event's delivery say it: the HTTP status, or the kind of error
    (publish()'s code, else its type). Never the error's text, a server's answer, a host or a URL."""
    status = getattr(e, "status", 0)
    return f"HTTP {status}" if status else str(getattr(e, "code", "") or type(e).__name__)


def _done(done, outcome: dict) -> None:
    """A send()'s done callback: never in the way of the next push."""
    if done is not None:
        try:
            done(outcome)
        except Exception:  # noqa: BLE001
            pass


# -- the topics in effect, live (Settings over env / SSM over the config file) ----------------------------------------
# user, 2026-11-01: "make the topics changeable in settings?". The CAD settings' section "notify" (sizeup/cad/settings.py,
# Settings > Platform > Alerts > Pushes, admins only): key "alerts" / "status" -> {"topic": name} or {"off": true},
# "server" -> the ntfy server. Not there: the config's (env / SSM over the file). Read at every send: a change takes
# effect on the next push, no restart. Never in the settings export (a topic's name is its only secret).

SECTION = "notify"
# More keys of the section (the names stay in the DB, never in the repo): the Tapout pre-alert feed's topics, which the app
# subscribes to (sizeup/prealert.py; an env var overrides), and the extra topics never published to ({"topics": [...]}).
UNKNOWN = "\0"      # in protected(): Settings could not be read, so any topic might be protected
PREALERT_RING, PREALERT_STATUS, PROTECTED = "prealert_ring", "prealert_status", "protected"
LABELS = {ALERTS: "Alerts topic", STATUS: "Status & health topic", INTEL: "Pre-alerts (intel) topic"}
SOURCES = {"settings": "Settings", "ssm": "SSM", "env": "environment", "config": "config file", "default": "default",
           "fallback": "shared", "off": "turned off in Settings", "none": "not set",
           "same": "refused: same as the alerts or status topic"}
TEST_TITLE = "sizeup test: {kind} topic"


def lane(kind: str) -> str:
    """The queue a kind's pushes wait in: INTEL its own, never ahead of (or in front of) the alarms."""
    return "intel" if kind == INTEL else "main"


def other(kind: str) -> str:
    """The kind this one falls back to when it has no topic of its own (FALLBACK); "" for INTEL, which has none."""
    return FALLBACK.get(kind, "")


def fingerprint(topic: str) -> str:
    """A topic as the audit log and the logs show it: "topic #3f9c27", never the name (anyone signed in reads those)."""
    import hashlib
    return "topic #" + hashlib.sha256(topic.strip().encode()).hexdigest()[:6] if topic.strip() else "none"


class KindNotifier:
    """One kind's pushes (ALERTS, STATUS) through Pushes: the topic in effect is looked up at every send, so a
    change in Settings takes effect on the next push. What Notifier offers its callers (send, enabled, server,
    topic, sent, failed, last_error, flush), for sizeup/cad/alarms.py and sizeup/cloud/health.py."""

    def __init__(self, pushes: Pushes, kind: str):
        self.pushes, self.kind = pushes, kind

    def current(self) -> Notifier | None:
        return self.pushes.notifier_now(self.kind)

    @property
    def enabled(self) -> bool:
        return bool(self.pushes.effective(self.kind)["topic"])

    @property
    def topic(self) -> str:
        return self.pushes.effective(self.kind)["topic"]

    @property
    def server(self) -> str:
        return self.pushes.server()[0]

    def _of(self, name: str, default):
        n = self.current()
        return getattr(n, name) if n is not None else default

    sent = property(lambda self: self._of("sent", 0))
    failed = property(lambda self: self._of("failed", 0))
    last_error = property(lambda self: self._of("last_error", ""))

    def send(self, title: str, body: str, priority: int | str = 3, tags: Iterable[str] = (), click: str = "",
             who=None, actions=(), done=None) -> bool:
        n = self.current()
        if n is None:
            return False
        return n.send(title, body, priority, tags, click, who=who, actions=actions, **({"done": done} if done else {}))

    def flush(self, timeout: float = 10.0) -> bool:
        return all(n.flush(timeout) for n in self.pushes.made(lane(self.kind)))


class _Settings(dict):
    """One read of the CAD settings' SECTION, with whether that read failed: the state travels with the read (not on
    the Pushes, where a concurrent good read on another thread could clear a failed one's)."""
    unreadable = False


class Pushes:
    """Where each kind of push goes now, and the Notifiers that send them: one per (server, topic), so kinds that
    share a topic share its queue, in order. defaults: the config's topics with where each came from ("ssm",
    "env", "config"); settings(): the CAD settings' SECTION ({} without); also_forbidden: topics refused by exact
    name; prealert: {"ring": (topic, source), "status": ...}, the config's topics for the pre-alert feed (subscribed to,
    so refused too). Settings' own pre-alert topics and its list of protected topics are refused as well (protected())."""

    def __init__(self, server: str = DEFAULT_SERVER, alert_topic: str = "", status_topic: str = "",
                 sources: dict | None = None, server_source: str = "default", settings: Callable[[], dict] | None = None,
                 also_forbidden: Iterable[str] = (), log: Callable[[str], None] = print, intel_topic: str = "",
                 prealert: dict | None = None, **kw):
        src = sources or {}
        self.defaults = {ALERTS: ((alert_topic or "").strip(), src.get(ALERTS) or "config"),
                         STATUS: ((status_topic or "").strip(), src.get(STATUS) or "config"),
                         INTEL: ((intel_topic or "").strip(), src.get(INTEL) or "config")}
        self.default_server = ((server or DEFAULT_SERVER).rstrip("/"), server_source)
        self.settings = settings or (lambda: {})
        self.also_forbidden = tuple(str(x) for x in also_forbidden if str(x).strip())
        pa = prealert or {}      # the config's pre-alert topics: {"ring": (topic, source), "status": (topic, source)}
        self.prealert_defaults = {k: ((pa.get(k) or ("", ""))[0].strip(), (pa.get(k) or ("", ""))[1] or "config")
                                  for k in ("ring", "status")}
        self.log, self.kw = log, kw
        self.publish = publish                    # the test push (tests: a fake)
        self.tests: dict[str, dict] = {}          # kind -> the last test push {at, ok, error}
        # one Notifier (one queue, one thread) per (server, topic, lane): radio pre-alerts (INTEL) have a lane of their
        # own, so a mayday on the alerts topic never waits behind them in a queue, even when they share the topic
        self._made: dict[tuple[str, str, str], Notifier] = {}
        self._lock = threading.Lock()
        self.kinds = {k: KindNotifier(self, k) for k in KINDS}

    # -- what is in effect ---------------------------------------------------------------------------------------

    def _ov(self) -> _Settings:
        """Settings' section now. .unreadable: this read failed, so what is protected can't be known (protected())."""
        try:
            d = self.settings() or {}
        except Exception as e:  # noqa: BLE001 - the CAD's settings unreadable: the config's topics, and FAIL CLOSED
            self.log(f"notify: Settings unreadable ({type(e).__name__}): the config's topics; nothing is published")
            out = _Settings()
            out.unreadable = True
            return out
        return _Settings(d) if isinstance(d, dict) else _Settings()

    def protected(self, ov: dict | None = None) -> tuple[str, ...]:
        """Every topic never published to: the ones subscribed to (config, env, Settings' pre-alert topics) and the extra
        ones listed in Settings. Derived at every call: nothing static."""
        ov = self._ov() if ov is None else ov
        out = list(self.also_forbidden) + [t for t, _ in self.prealert_defaults.values()]
        if getattr(ov, "unreadable", False):  # Settings may protect topics we can't see: the sentinel blocks every send
            out.append(UNKNOWN)
        for k in (PREALERT_RING, PREALERT_STATUS):
            v = ov.get(k)
            if isinstance(v, dict) and v.get("topic"):
                out.append(str(v["topic"]))
        v = ov.get(PROTECTED)
        if isinstance(v, dict) and isinstance(v.get("topics"), list):
            out += [str(x) for x in v["topics"]]
        return tuple(x.strip() for x in out if x and x.strip())

    def prealert_topics(self, ov: dict | None = None) -> dict:
        """The topics sizeup SUBSCRIBES to for Tapout's pre-alert feed: {"ring": {topic, source}, "status": {...}}, source
        env | settings | config | none. The env var (SIZEUP_PREALERT_*_TOPIC) wins over Settings, which wins over the config
        file; none set: "" (the feed is off, Health says "not configured")."""
        ov = self._ov() if ov is None else ov
        out = {}
        for k, key in (("ring", PREALERT_RING), ("status", PREALERT_STATUS)):
            dt, dsrc = self.prealert_defaults[k]
            v = ov.get(key)
            mine = str(v.get("topic") or "").strip() if isinstance(v, dict) else ""
            if dt and dsrc == "env":
                out[k] = {"topic": dt, "source": "env"}
            elif isinstance(v, dict) and v.get("off"):
                out[k] = {"topic": "", "source": "off"}
            elif mine and TOPIC.fullmatch(mine):
                out[k] = {"topic": mine, "source": "settings"}
            elif dt:
                out[k] = {"topic": dt, "source": dsrc}
            else:
                out[k] = {"topic": "", "source": "none"}
        if out["ring"]["topic"] and out["ring"]["topic"].lower() == out["status"]["topic"].lower():
            out["status"] = {"topic": "", "source": "none"}      # one name for both: only the ring one is read
        return out

    def prealert_page(self, ov: dict | None = None) -> dict:
        """Settings > Platform > Alerts > Pushes, the pre-alert topics (admins: the names): in effect, from where, and
        what Settings holds."""
        ov = self._ov() if ov is None else ov
        eff = self.prealert_topics(ov)
        out = {}
        for k, key in (("ring", PREALERT_RING), ("status", PREALERT_STATUS)):
            v = ov.get(key) if isinstance(ov.get(key), dict) else {}
            dt, dsrc = self.prealert_defaults[k]
            out[k] = {"topic": eff[k]["topic"], "source": eff[k]["source"],
                      "source_text": SOURCES.get(eff[k]["source"], eff[k]["source"]),
                      "settings": str(v.get("topic") or ""), "off": bool(v.get("off")),
                      "default": {"topic": dt, "source_text": SOURCES.get(dsrc if dt else "none")}}
        return out

    def problem(self, topic: str, ov: dict | None = None) -> str:
        if always_protected(topic):           # the static backstop: whatever was derived, readable or not
            return PROTECTED_WHY
        prot = self.protected(ov)
        if UNKNOWN in prot:
            return "Settings unreadable: can't tell which topics are protected"
        return topic_problem(topic, prot)

    def server(self, ov: dict | None = None) -> tuple[str, str]:
        """(the ntfy server, where it came from)."""
        s = (self._ov() if ov is None else ov).get("server")
        if isinstance(s, str) and s.strip() and not server_problem(s.strip()):
            return s.strip().rstrip("/"), "settings"
        return self.default_server

    def _own(self, kind: str, ov: dict) -> tuple[str, str]:
        v = ov.get(kind)
        if isinstance(v, dict):
            if v.get("off"):
                return "", "off"
            t = str(v.get("topic") or "").strip()
            if t and not self.problem(t, ov):
                return t, "settings"
        t, src = self.defaults[kind]
        return (t, src) if t and not self.problem(t, ov) else ("", "none")

    def named(self, kinds: Iterable[str], ov: dict | None = None) -> set[str]:
        """Every topic name configured for these kinds, lower case: the default (SSM / env / config) and Settings' own,
        whether or not it is in effect (one turned off is still that kind's channel: phones subscribe to it)."""
        ov = self._ov() if ov is None else ov
        out = set()
        for k in kinds:
            out.add(self.defaults[k][0].lower())
            v = ov.get(k)
            if isinstance(v, dict):
                out.add(str(v.get("topic") or "").strip().lower())
        out.discard("")
        return out

    def effective(self, kind: str, ov: dict | None = None) -> dict:
        """{topic ("" = no push), source: settings | ssm | env | config | fallback (the other kind's) | off | none |
        same}. Alerts and status with none of their own share the other's. Intel: its own only (no fallback); one that
        is an alerts or status topic (any configured, case aside) is refused: "same", no push."""
        ov = self._ov() if ov is None else ov
        t, src = self._own(kind, ov)
        if kind == INTEL:
            if t and same_topic(t, self.named((ALERTS, STATUS), ov)):
                return {"topic": "", "source": "same"}
            return {"topic": t, "source": src}
        if src == "none":
            ot, _ = self._own(other(kind), ov)
            if ot:
                return {"topic": ot, "source": "fallback"}
        return {"topic": t, "source": src}

    def shared(self, kind: str, ov: dict | None = None) -> str:
        """Whose topic a kind on "fallback" is really on: the other of alerts / status (intel never falls back)."""
        return other(kind)

    def intel_health(self, ov: dict | None = None) -> dict | None:
        """Settings > Station > Health's row when intel pushes go nowhere (the intel engine's pack rows' shape): no intel
        topic set, or one refused (the alerts' or status'), a warning; turned off in Settings, plain. None: a topic is
        in effect. Shown only: never a push about it."""
        e = self.effective(INTEL, ov)
        if e["topic"]:
            return None
        text, level, title = {
            "off": ("turned off in Settings", "off", "No intel pushes until a topic is set again"),
            "same": ("intel topic refused: same as the alerts or status topic", "warn",
                     f"Not pushed: {INTEL_SAME_WHY}. Set a topic of its own"),
        }.get(e["source"], ("no intel topic set", "warn", "Pre-alerts are not pushed (counted held) until intel has a "
                            "topic of its own: never the alerts or status topic"))
        return {"pack": "push", "label": "Intel pushes", "on": True, "level": level, "text": text,
                "title": title + " (Settings > Platform > Alerts > Pushes, Pre-alerts (intel) topic)"}

    def line(self) -> str:
        """Where each kind goes, for the log: never a topic's name."""
        ov = self._ov()
        eff = {k: self.effective(k, ov) for k in KINDS}
        if not any(e["topic"] for e in eff.values()):
            return "notify: no pushes" + ("" if any(e["source"] == "off" for e in eff.values())
                                          else " (no [alerts] ntfy_topic / status_topic set)")

        def say(k: str) -> str:
            e = eff[k]
            if k == INTEL and not e["topic"]:
                return {"off": "off (Settings)", "same": f"off (intel topic refused: {INTEL_SAME_WHY})"}.get(
                    e["source"], "off (no intel topic set)")
            if e["source"] == "fallback":
                return f"the {self.shared(k, ov)} topic (no {k} topic set)"
            if e["source"] == "off":
                return "off (Settings)"
            return f"topic set ({SOURCES[e['source']]})" if e["topic"] else "off"
        return f"notify: alerts → {say(ALERTS)}, status → {say(STATUS)}, intel → {say(INTEL)}"

    # -- sending ------------------------------------------------------------------------------------------------

    def notifier(self, kind: str) -> KindNotifier:
        return self.kinds[kind]

    def notifier_now(self, kind: str) -> Notifier | None:
        ov = self._ov()
        t = self.effective(kind, ov)["topic"]
        return self._notifier(self.server(ov)[0], t, lane(kind)) if t else None

    def _notifier(self, server: str, topic: str, ln: str = "main") -> Notifier:
        with self._lock:
            n = self._made.get((server, topic, ln))
            if n is None:
                n = Notifier(server, topic, self.log, protected=self.protected, lane=ln, **self.kw)
                self._made[(server, topic, ln)] = n
            return n

    def made(self, ln: str | None = None) -> list[Notifier]:
        with self._lock:
            return [n for k, n in self._made.items() if ln is None or k[2] == ln]

    def test(self, kind: str) -> dict:
        """A clearly marked test push to the kind's topic in effect, now: {at, ok, error}. NotifyError: no topic."""
        e = self.effective(kind)
        if not e["topic"]:
            raise NotifyError(f"no {kind} topic in effect ({SOURCES[e['source']]}): nothing to test")
        srv = self.server()[0]
        if self.problem(e["topic"]):
            raise NotifyError(f"no {kind} topic in effect: {self.problem(e['topic'])}")
        out = {"at": time.time(), "ok": True, "error": "", "source": e["source"]}
        try:
            self.publish(srv, e["topic"], TEST_TITLE.format(kind=kind),
                         f"A test push from Settings > Platform > Alerts > Pushes ({LABELS[kind]}). Nothing has happened.",
                         priority=2, tags=("test_tube", "sizeup"), protected=self.protected())
        except NotifyError as x:
            out.update(ok=False, error=str(x))
        self.tests[kind] = out
        return out

    # -- Settings > Platform > Alerts > Pushes (admins only: the names) ------------------------------------------

    def page(self) -> dict:
        ov = self._ov()
        srv, ssrc = self.server(ov)
        kinds = []
        for k in (STATUS, ALERTS, INTEL):
            e = self.effective(k, ov)
            with self._lock:
                n = self._made.get((srv, e["topic"], lane(k))) if e["topic"] else None
            mine = ov.get(k) if isinstance(ov.get(k), dict) else {}
            dt, dsrc = self.defaults[k]
            kinds.append({"kind": k, "label": LABELS[k], "topic": e["topic"], "source": e["source"],
                          "source_text": SOURCES[e["source"]] + (f" (the {self.shared(k, ov)} topic)" if e["source"] == "fallback" else ""),
                          "settings": {"topic": str(mine.get("topic") or ""), "off": bool(mine.get("off"))},
                          "default": {"topic": dt, "source": dsrc if dt else "none", "source_text": SOURCES[dsrc if dt else "none"]},
                          "last": ({"at": n.last_at, "ok": n.last_ok, "error": n.last_error, "sent": n.sent, "failed": n.failed}
                                   if n is not None and n.last_at else None),
                          "test": self.tests.get(k)})
        return {"kinds": kinds, "server": {"value": srv, "source": ssrc, "settings": str(ov.get("server") or ""),
                                           "default": self.default_server[0]},
                "protected": {"listed": list(((ov.get(PROTECTED) or {}).get("topics")) or []) if isinstance(ov.get(PROTECTED), dict) else [],
                              "count": len(set(x.lower() for x in self.protected(ov)))},
                "prealert": self.prealert_page(ov), "min_len": MIN_TOPIC_LEN, "max_len": 64,
                "line": self.line()}
