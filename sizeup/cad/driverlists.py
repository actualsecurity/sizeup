"""Driver lists (#1393, docs/mobile-api.md section 10.5): the rigs a person drives, set by an admin in Settings > Users
and held as board codes in operators.rigs (comma-joined). The list is who may pick a rig and who drives it (rights()):
it puts nobody in a rig, gives no permission, and nothing about recommendations reads it.

[mobile] features "driver_lists" (off by default): Cad.driver_lists."""

from __future__ import annotations

import json
from typing import NamedTuple

from sizeup.cad import profiles

SECTION = "driver_lists"


def ours(units: list[dict], unit_kinds) -> list[dict]:
    """The department's own apparatus of these units, in their order: no chief's car, placeholder or other agency's
    unit, none that is off the boards."""
    return [u for u in profiles.our_units(units, unit_kinds) if u["kind"] != "chief"]


class Rights(NamedTuple):
    pick: frozenset[str]        # the board codes they may pick: to the station, or "Responding with the rig"
    drives: frozenset[str]      # of those, the rigs they drive: what manning reads


def rights(listed: set[str]) -> Rights:
    """The one place that says who drives what (#1678): the rigs on their driver list, and nothing else makes somebody
    a driver: no company, rank, qualification or unit shown with their name. A chief's own car is apart (its tie, 6.1).
    "May pick" and "drives" are two questions with one answer today: somebody who rides a rig without driving it will be
    in the first alone (#1679)."""
    return Rights(frozenset(listed), frozenset(listed))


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
