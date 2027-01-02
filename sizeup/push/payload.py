"""One send (the alert as it is now, and whether it sounds) -> what SNS is given: the APNs payload (api/openapi/v1/schemas/PushPayload.yaml) and the message
attributes. UNPROVEN against real SNS and Apple: that SNS passes `interruption-level` and the critical `sound` object
through unchanged (its documentation names neither)."""
from __future__ import annotations

import json
import math

CRITICAL, TIME_SENSITIVE, ACTIVE, PASSIVE = "critical", "time-sensitive", "active", "passive"
CRITICAL_SOUND = {"critical": 1, "name": "default", "volume": 1.0}
APNS_MAX = 4096
# What the app's lock screen card shows: a call, a mayday, an aircraft emergency.
WAKES = frozenset({"dispatch", "emergency", "aircraft"})


def aps(row: dict, level: str) -> dict:
    out: dict = {"alert": {"title": row["title"], "body": row["body"]}, "interruption-level": level,
                 "thread-id": row["kind"]}
    # the app's answers on the alert itself (#1268): an open call, never a drill or a test, and only while the hub takes them
    if (row.get("respond") and row["kind"] == "dispatch" and row["incident"]
            and not (row["ended"] or row["drill"] or row["test"])):
        out["category"] = "notice" if row.get("notice") else "call"
    if sounds(row):                        # a change or an ending replaces the notification silently
        out["sound"] = CRITICAL_SOUND if level == CRITICAL else "default"
    if row["kind"] in WAKES:               # iOS also wakes the app, which reads the call again for its lock screen card
        out["content-available"] = 1
    return out


def sounds(row: dict) -> bool:
    """A new thing to hear, or the one ending that sounds (rule.py Call.loss)."""
    return phase(row) == "new" or bool(row["ended"] and row["sound"])


def phase(row: dict) -> str:
    """"new" when this send sounds (rule.py), else "changed". "ended" for a call that is over (sounds())."""
    if row["ended"]:
        return "ended"
    return "new" if row["sound"] else "changed"


def build(row: dict, level: str) -> dict:
    info = {"v": 1, "kind": row["kind"], "id": row["push_id"], "rev": row["rev"], "phase": phase(row),
            "at": row["at"], "expires_at": row["expires"], "drill": bool(row["drill"]), "test": bool(row["test"])}
    if row.get("sent_at") is not None:     # when the hub handed this send to SNS: `at` is when it happened
        info["sent_at"] = row["sent_at"]
    if row["incident"]:
        info["incident"] = row["incident"]
    return {"aps": aps(row, level), "sizeup": info}


def message(row: dict, level: str, env: str) -> dict:
    """MessageStructure=json: the platform's key, and the "default" SNS insists on."""
    key = "APNS_SANDBOX" if env == "sandbox" else "APNS"
    return {"default": row["title"], key: json.dumps(build(row, level), separators=(",", ":"), ensure_ascii=False)}


def attributes(row: dict, level: str, env: str, now: float) -> dict:
    ttl = "AWS.SNS.MOBILE.APNS_SANDBOX.TTL" if env == "sandbox" else "AWS.SNS.MOBILE.APNS.TTL"
    return {"AWS.SNS.MOBILE.APNS.PUSH_TYPE": "alert",
            "AWS.SNS.MOBILE.APNS.PRIORITY": "5" if level == PASSIVE else "10",
            "AWS.SNS.MOBILE.APNS.COLLAPSE_ID": row["push_id"][:64],
            ttl: str(max(1, math.ceil(row["expires"] - now)))}
