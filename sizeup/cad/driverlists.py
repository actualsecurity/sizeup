"""Driver lists (#1393, docs/mobile-api.md section 10.5): the rigs a person drives, set by an admin in Settings > Users
and held as board codes in operators.rigs (comma-joined). A list is only who may be offered what: it puts nobody in a
rig, gives no permission, and nothing about recommendations reads it.

[mobile] features "driver_lists" (off by default): Cad.driver_lists."""

from __future__ import annotations

import json

from sizeup.cad import profiles

SECTION = "driver_lists"


def ours(units: list[dict], unit_kinds) -> list[dict]:
    """The department's own apparatus of these units, in their order: no chief's car, placeholder or other agency's
    unit, none that is off the boards."""
    return [u for u in profiles.our_units(units, unit_kinds) if u["kind"] != "chief"]


def by_quals(quals: list[dict], held: set[str], units: list[dict]) -> set[str] | None:
    """Without a list (#1475): the codes of our rigs their driving qualifications stand for; None: every one (a
    qualification with no kinds set). A kind no qualification names is open to any driver. units: ours()."""
    mine = [q for q in quals if q["id"] in held and q.get("driver") is True]
    if any(not q.get("kinds") for q in mine):
        return None
    named = {k for q in quals if q.get("driver") is True for k in q.get("kinds") or ()}
    have = {k for q in mine for k in q["kinds"]}
    return {u["name"] for u in units if u["kind"] in have or u["kind"] not in named}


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
