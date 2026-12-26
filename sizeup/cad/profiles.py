"""Member profiles (#1273, docs/mobile-api.md 10.5): a person's company (with its home firehouse), rank and
qualifications. The person is Settings > Users' row (operators.company / rank / quals: ids, quals comma-joined; app_role: rbac.APP_ROLES); the
three lists are the admins' (settings section "profiles", keys "companies" | "ranks" | "quals", each the whole list).
A title gives no permission: nothing here is read by sizeup/rbac.py.

[mobile] features "profiles" (off by default): Cad.profiles."""

from __future__ import annotations

import json
import re

from sizeup import rbac
from sizeup.cad import mapview

SECTION = "profiles"
APP_ROLE_NAMES = {"firefighter": "Firefighter", "chauffeur": "Chauffeur", "officer": "Officer"}     # rbac.APP_ROLES
LISTS = ("companies", "ranks", "quals")
MAX_ITEMS, NAME_MAX, SHORT_MAX = 40, 60, 8
# until the admins save their own (ranks: most senior first). Companies start empty.
DEFAULTS = {
    "companies": [],
    "ranks": [{"id": "chief", "short": "CHIEF", "name": "Chief"},
              {"id": "assistant-chief", "short": "A/C", "name": "Assistant Chief"},
              {"id": "captain", "short": "CPT", "name": "Captain"},
              {"id": "lieutenant", "short": "LT", "name": "Lieutenant"}],
    "quals": [{"id": "ecc", "short": "ECC", "name": "Engine Company Chauffeur"},
              {"id": "lcc", "short": "LCC", "name": "Ladder Company Chauffeur"},
              {"id": "rcc", "short": "RCC", "name": "Rescue Company Chauffeur"}],
}


def lists(overrides: dict) -> dict:
    """{companies, ranks, quals} from the section's overrides."""
    return {k: [dict(x) for x in overrides.get(k, DEFAULTS[k])] for k in LISTS}


def sites() -> list[dict]:
    """The firehouses a company can be at: duty's (those with an id of their own), in the file's order."""
    return [{"id": f["id"], "name": f["name"], "lat": f["ll"][1], "lon": f["ll"][0]}
            for f in mapview.load_firehouses() if f.get("id")]


def new_id(text: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32] or "item"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out


def stored(row: dict, have: dict) -> dict:
    """A person's {company, rank, quals} as ids that are on the lists now ('' / [] for none; quals in the list's order),
    and their app_role."""
    ids = {k: {x["id"] for x in have[k]} for k in LISTS}
    mine = set((row.get("quals") or "").split(","))
    return {"company": row.get("company") if row.get("company") in ids["companies"] else "",
            "rank": row.get("rank") if row.get("rank") in ids["ranks"] else "",
            "quals": [q["id"] for q in have["quals"] if q["id"] in mine],
            "app_role": rbac.app_role_of(row.get("app_role"))}


def person_fields(row: dict, have: dict) -> dict:
    """What others see of them, as /api/v1's Person adds it: company {id, name}, rank and quals {id, short, name},
    each left out when there is nothing to say."""
    got, out = stored(row, have), {}
    for c in have["companies"]:
        if c["id"] == got["company"]:
            out["company"] = {"id": c["id"], "name": c["name"]}
    for r in have["ranks"]:
        if r["id"] == got["rank"]:
            out["rank"] = dict(r)
    if got["quals"]:
        out["quals"] = [dict(q) for q in have["quals"] if q["id"] in got["quals"]]
    return out


def redact_app_roles(rows: list[dict], own: set[str]) -> None:
    """The Settings audit log for someone who is not an admin: nobody's app role but their own."""
    for r in rows:
        if r["section"] != "users" or r["key"] in own:
            continue
        for side in ("old", "new"):
            try:
                v = json.loads(r[side])
            except (TypeError, ValueError):
                continue
            if isinstance(v, dict) and v.pop("app_role", None) is not None:
                r[side] = json.dumps(v)
