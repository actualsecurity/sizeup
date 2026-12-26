"""Member profiles (#1273, docs/mobile-api.md 10.5): a person's company (with its home firehouse), rank and
qualifications, and the app roles. The person is Settings > Users' row (operators.company / rank / quals: ids, quals comma-joined; app_role: an app role's id, '' for the
default); the four lists are the admins' (settings section "profiles", keys "companies" | "ranks" | "quals" |
"app_roles", each the whole list). A title gives no permission: nothing here is read by sizeup/rbac.py, and what an
app role may do is rbac.APP_MAY, by id, in code.

[mobile] features "profiles" (off by default): Cad.profiles."""

from __future__ import annotations

import json
import re

from sizeup import rbac
from sizeup.cad import mapview

SECTION = "profiles"
LISTS = ("companies", "ranks", "quals", "app_roles")
MAX_ITEMS, NAME_MAX, SHORT_MAX = 40, 60, 8
ADDED_ROLE = "added-"
# until the admins save their own (ranks: most senior first; app roles: lowest first). Companies start empty.
DEFAULTS = {
    "companies": [],
    "ranks": [{"id": "chief", "short": "CHIEF", "name": "Chief"},
              {"id": "assistant-chief", "short": "A/C", "name": "Assistant Chief"},
              {"id": "captain", "short": "CPT", "name": "Captain"},
              {"id": "lieutenant", "short": "LT", "name": "Lieutenant"}],
    "quals": [{"id": "ecc", "short": "ECC", "name": "Engine Company Chauffeur"},
              {"id": "lcc", "short": "LCC", "name": "Ladder Company Chauffeur"},
              {"id": "rcc", "short": "RCC", "name": "Rescue Company Chauffeur"}],
    "app_roles": [{"id": "firefighter", "name": "Firefighter"}, {"id": "chauffeur", "name": "Chauffeur"},
                  {"id": "officer", "name": "Officer"}],
}
DRIVERS = ("ecc", "lcc", "rcc")       # the qualifications that count as a driver until an admin says otherwise


def lists(overrides: dict) -> dict:
    """{companies, ranks, quals, app_roles} from the section's overrides. A rank or qualification saved without
    `suggest` (the app role to suggest with it) or `driver` gets the start: Lieutenant and up officer, a chauffeur
    qualification chauffeur, DRIVERS drive. A suggestion of a role that is gone is ""."""
    out = {k: [dict(x) for x in overrides.get(k, DEFAULTS[k])] for k in LISTS}
    lt = next((i for i, r in enumerate(out["ranks"]) if r["id"] == "lieutenant"), len(out["ranks"]))
    for i, r in enumerate(out["ranks"]):
        r.setdefault("suggest", "officer" if i <= lt else "")
    for q in out["quals"]:
        q.setdefault("suggest", "chauffeur" if "chauffeur" in q["name"].lower() else "")
        q.setdefault("driver", q["id"] in DRIVERS)
    roles = {r["id"] for r in out["app_roles"]}
    for x in out["ranks"] + out["quals"]:
        if x["suggest"] not in roles:
            x["suggest"] = ""
    return out


def sites() -> list[dict]:
    """The firehouses a company can be at: duty's (those with an id of their own), in the file's order."""
    return [{"id": f["id"], "name": f["name"], "lat": f["ll"][1], "lon": f["ll"][0]}
            for f in mapview.load_firehouses() if f.get("id")]


def role_id(name: str, taken: set[str]) -> str:
    """An added app role's id: a form rbac.APP_MAY never lists, so no name gives a role a power."""
    n = len(ADDED_ROLE)
    return ADDED_ROLE + new_id(name, {t[n:] for t in taken if t.startswith(ADDED_ROLE)})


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
            "app_role": row.get("app_role") if row.get("app_role") in ids["app_roles"] else rbac.APP_DEFAULT}


def title(item: dict) -> dict:
    """A rank or qualification as others see it: not what it suggests or counts as."""
    return {k: item[k] for k in ("id", "short", "name")}


def role_name(role: str, have: dict) -> str:
    return next((r["name"] for r in have["app_roles"] if r["id"] == role), role)


def person_fields(row: dict, have: dict) -> dict:
    """What others see of them, as /api/v1's Person adds it: company {id, name}, rank and quals {id, short, name},
    each left out when there is nothing to say."""
    got, out = stored(row, have), {}
    for c in have["companies"]:
        if c["id"] == got["company"]:
            out["company"] = {"id": c["id"], "name": c["name"]}
    for r in have["ranks"]:
        if r["id"] == got["rank"]:
            out["rank"] = title(r)
    if got["quals"]:
        out["quals"] = [title(q) for q in have["quals"] if q["id"] in got["quals"]]
    return out


def redact_app_roles(rows: list[dict], own: set[str]) -> None:
    """The Settings audit log for someone who is not an admin: nobody's app role but their own, and no row at all
    where that was all that changed."""
    kept = []
    for r in rows:
        if r["section"] == "users" and r["key"] not in own:
            sides, took = [], False
            for side in ("old", "new"):
                try:
                    v = json.loads(r[side])
                except (TypeError, ValueError):
                    v = None
                if isinstance(v, dict) and v.pop("app_role", None) is not None:
                    r[side], took = json.dumps(v), True
                sides.append(v)
            if took and not any(sides):
                continue
        kept.append(r)
    rows[:] = kept
