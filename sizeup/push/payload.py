"""One outbox row -> what SNS is given: the APNs payload (api/openapi/v1/schemas/PushPayload.yaml) and the message
attributes. UNPROVEN against real SNS and Apple: that SNS passes `interruption-level` and the critical `sound` object
through unchanged (its documentation names neither)."""
from __future__ import annotations

import json
import math

CRITICAL, TIME_SENSITIVE, ACTIVE, PASSIVE = "critical", "time-sensitive", "active", "passive"
CRITICAL_SOUND = {"critical": 1, "name": "default", "volume": 1.0}
APNS_MAX = 4096


def aps(row: dict, level: str) -> dict:
    out: dict = {"alert": {"title": row["title"], "body": row["body"]}, "interruption-level": level,
                 "thread-id": row["kind"]}
    if phase(row) == "new":                # a change or an ending replaces the notification silently
        out["sound"] = CRITICAL_SOUND if level == CRITICAL else "default"
    return out


def phase(row: dict) -> str:
    """"new" (it sounds) until the phone has been sent the alert's latest sounding; then "changed". "ended" is never
    "new": an ending makes no sound, whatever the phone has had."""
    if row["ended"]:
        return "ended"
    return "new" if row["accepted_rev"] < row["sound_rev"] else "changed"


def build(row: dict, level: str) -> dict:
    info = {"v": 1, "kind": row["kind"], "id": row["push_id"], "rev": row["rev"], "phase": phase(row),
            "at": row["at"], "expires_at": row["expires"], "drill": bool(row["drill"]), "test": bool(row["test"])}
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
