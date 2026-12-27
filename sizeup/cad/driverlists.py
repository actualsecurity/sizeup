"""Driver lists (#1393, docs/mobile-api.md section 10.5): the rigs a person drives, set by an admin in Settings > Users
and held as board codes in operators.rigs (comma-joined). A list is only who may be offered what: it puts nobody in a
rig, gives no permission, and nothing about recommendations reads it.

[mobile] features "driver_lists" (off by default): Cad.driver_lists."""

from __future__ import annotations

import json

SECTION = "driver_lists"


def ours(units: list[dict], unit_kinds) -> list[dict]:
    """The department's own apparatus of these units, in their order: no chief's car, placeholder or other agency's
    unit, none that is off the boards."""
    no = {k["id"] for k in unit_kinds if k.get("by_name") or k.get("attach_only")} | {"chief"}
    return [u for u in units if u["board"] == "main" and u["response"] == "fire" and u["kind"] not in no
            and not u["placeholder"]]


def codes(stored: str | None) -> list[str]:
    return [c for c in (stored or "").split(",") if c]


def redact_audit(rows: list[dict]) -> None:
    """The Settings audit log for someone who is not an admin: nobody's driver list, their own neither."""
    def listed(v) -> bool:
        try:
            got = json.loads(v)
        except (TypeError, ValueError):
            return False
        return isinstance(got, dict) and "rigs" in got
    rows[:] = [r for r in rows if not (r["section"] == "users" and (listed(r["old"]) or listed(r["new"])))]
