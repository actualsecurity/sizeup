"""What phones say their automatic duty checks found (#1680, docs/mobile-api.md section 10.3): for finding faults. Its own
table in hub.sqlite and its own transaction; it decides nothing, and the area's writes never wait for it. No position."""
from __future__ import annotations

import json

from sizeup.responders import AreaOff, Invalid, OtherDevice

KEEP_S = 7 * 86400.0
KEEP = 500                     # a person
BATCH = 20                     # (a body of 4096 bytes)
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS area_checks (person TEXT NOT NULL, device TEXT NOT NULL, id INTEGER NOT NULL, made_at "
    "REAL NOT NULL, received_at REAL NOT NULL, body TEXT NOT NULL, PRIMARY KEY (person, device, id))",
    "CREATE INDEX IF NOT EXISTS area_checks_made ON area_checks (person, made_at)",
)
ENUMS = {"woke": ("circle", "record", "moved", "alert", "refresh", "opened"),
         "found": ("firehouse", "area", "outside", "unknown"),
         "told": ("taken", "unchanged", "failed", "refused", "not_sent")}
EVENTS = ("paused", "resumed")
MISSING = ("always", "precise", "off", "refresh", "low_power")
REQUIRED = {"id", "age_s", "woke", "found", "told", "app"}
KEYS = REQUIRED | {"at", "answer", "missing", "event"}


def _text(v, most: int) -> bool:
    return isinstance(v, str) and 0 < len(v) <= most and v.isprintable()


def _check(c) -> dict:
    """The check, or Invalid: the keys and values the schema names, nothing else (so no coordinate gets in)."""
    if not isinstance(c, dict) or not REQUIRED <= set(c) <= KEYS:
        raise Invalid(f"a check has {', '.join(sorted(REQUIRED))} and may have at, answer, missing, event")
    n, age = c["id"], c["age_s"]
    if type(n) is not int or not 1 <= n < 2 ** 53:
        raise Invalid("id: a whole number from 1")
    if type(age) not in (int, float) or not 0 <= age < float("inf"):
        raise Invalid("age_s: seconds, 0 or more")
    for key, allowed in ENUMS.items():
        if c[key] not in allowed:
            raise Invalid(f"{key}: {', '.join(allowed)}")
    if ("at" in c) != (c["found"] == "firehouse") or "at" in c and not _text(c["at"], 64):
        raise Invalid("at: the firehouse's id, with found firehouse only")
    answer = c.get("answer")
    if "answer" in c and not (_text(answer, 40) and all("a" <= x <= "z" or x == "_" for x in answer)):
        raise Invalid("answer: an error code")
    missing = c.get("missing", [])
    if not isinstance(missing, list) or len(missing) > len(MISSING) or any(x not in MISSING for x in missing):
        raise Invalid(f"missing: of {', '.join(MISSING)}")
    if "event" in c and c["event"] not in EVENTS:
        raise Invalid(f"event: {', '.join(EVENTS)}")
    if not _text(c["app"], 32):
        raise Invalid("app: the app's version")
    return c


class AreaChecks:
    def __init__(self, responders):
        self.r = responders

    def _write(self, statements) -> None:
        """(sql, rows) pairs in one short transaction of this table's own."""
        mdb = self.r.mdb
        with mdb._lock:
            for stmt in SCHEMA:
                mdb.db.execute(stmt)
            mdb.db.execute("BEGIN IMMEDIATE")
            try:
                for sql, rows in statements:
                    mdb.db.executemany(sql, rows)
                mdb.db.execute("COMMIT")
            except BaseException:
                if mdb.db.in_transaction:
                    mdb.db.execute("ROLLBACK")
                raise

    def add(self, person: str, device: str, body) -> int:
        """PUT /api/v1/me/area/checks: the area's rules, but a paused phone may send. -> how many were kept."""
        r = self.r
        r._leader()
        checks = body.get("checks") if isinstance(body, dict) and set(body) == {"checks"} else None
        if not isinstance(checks, list) or not 1 <= len(checks) <= BATCH:
            raise Invalid(f"checks: 1 to {BATCH} of them, and nothing else")
        checks = [_check(c) for c in checks]
        r._person(person)
        consent = r._sharing(person)
        if consent is None or consent["sharing"] == "off":
            raise AreaOff("sharing is off")
        if consent["device"] != device:
            raise OtherDevice("another of your phones reports")
        now = r.clock()
        rows = [(person, device, c["id"], now - c["age_s"], now,
                 json.dumps({k: v for k, v in c.items() if k not in ("id", "age_s")}, separators=(",", ":")))
                for c in checks if c["age_s"] <= KEEP_S]
        self._write([
            ("INSERT OR REPLACE INTO area_checks (person, device, id, made_at, received_at, body) VALUES "
             "(?, ?, ?, ?, ?, ?)", rows),
            ("DELETE FROM area_checks WHERE person = ? AND rowid NOT IN (SELECT rowid FROM area_checks WHERE "
             "person = ? ORDER BY made_at DESC LIMIT ?)", [(person, person, KEEP)])])
        return len(rows)

    def _kept(self, person: str) -> bool:
        consent = self.r._sharing(person)
        return consent is not None and consent["sharing"] != "off" and person in self.r.people.active()

    def forget(self, person: str) -> None:
        if self.r._rows("SELECT 1 FROM area_checks WHERE person = ? LIMIT 1", (person,)):
            self._write([("DELETE FROM area_checks WHERE person = ?", [(person,)])])

    def sweep(self) -> None:
        """Hourly, on the leader: what is over 7 days old, and all of somebody who turned it off or was deactivated."""
        self.r._leader()
        old = self.r.clock() - KEEP_S
        gone = [p for (p,) in self.r._rows("SELECT DISTINCT person FROM area_checks") if not self._kept(p)]
        if gone or self.r._rows("SELECT 1 FROM area_checks WHERE made_at < ? LIMIT 1", (old,)):
            self._write([("DELETE FROM area_checks WHERE made_at < ?", [(old,)]),
                         ("DELETE FROM area_checks WHERE person = ?", [(p,) for p in gone])])

    def of(self, person: str) -> list[dict]:
        """For the admins' page: newest first."""
        if not self._kept(person):
            return []
        names = {s["id"]: s["name"] for s in self.r._sites()}
        out = []
        for made, received, raw in self.r._rows(
                "SELECT made_at, received_at, body FROM area_checks WHERE person = ? AND made_at >= ? ORDER BY "
                "made_at DESC, id DESC LIMIT ?", (person, self.r.clock() - KEEP_S, KEEP)):
            c = json.loads(raw)
            out.append({"made_at": made, "received_at": received, "woke": c["woke"], "found": c["found"],
                        "house": c.get("at"), "place": names.get(c.get("at")), "told": c["told"],
                        "answer": c.get("answer"), "missing": c.get("missing", []), "event": c.get("event"),
                        "app": c["app"]})
        return out
