"""Member profiles (#1273, docs/mobile-api.md 10.5): a person's company (with its home firehouse), rank and
qualifications, and the app roles. The person is Settings > Users' row (operators.company / rank / quals: ids, quals comma-joined; app_role: an app role's id, '' for the
default); the four lists are the admins' (settings section "profiles", keys "companies" | "ranks" | "quals" |
"app_roles", each the whole list). A title gives no permission: nothing here is read by sizeup/rbac.py, and what an
app role may do is rbac.APP_MAY, by id, in code.

A person's primary unit (#1438, primary_units()) is the unit shown with their name, and nothing else: no permission,
location, recommendation or status comes from it. #1441 (which rigs are manned) will use it. A company also has `rigs`,
board codes in order (the first, then the one used while it is out of service, ...); a person may have
operators.primary_unit set.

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
# the unit kinds each starting qualification stands for (#1475); the admins set their own beside it in Settings
KINDS = {"ecc": ("engine",), "lcc": ("ladder", "tower"), "rcc": ("rescue",)}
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
UNMANNED = "UNMANNED"               # out of service, but still its members' rig: they are the ones who would man it


def lists(overrides: dict) -> dict:
    """{companies, ranks, quals, app_roles} from the section's overrides. A rank or qualification saved without
    `suggest` (the app role to suggest with it) or `driver` gets the start: Lieutenant and up officer, a chauffeur
    qualification chauffeur, DRIVERS drive. A suggestion of a role that is gone is ""."""
    out = {k: [dict(x) for x in overrides.get(k, DEFAULTS[k])] for k in LISTS}
    for c in out["companies"]:
        c["rigs"] = list(c.get("rigs") or [])
    lt = next((i for i, r in enumerate(out["ranks"]) if r["id"] == "lieutenant"), len(out["ranks"]))
    for i, r in enumerate(out["ranks"]):
        r.setdefault("suggest", "officer" if i <= lt else "")
    for q in out["quals"]:
        q.setdefault("suggest", "chauffeur" if "chauffeur" in q["name"].lower() else "")
        q.setdefault("driver", q["id"] in DRIVERS)
        q.setdefault("kinds", list(KINDS.get(q["id"], ())))       # the unit kinds it stands for (#1475)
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


def our_units(units: list[dict], unit_kinds) -> list[dict]:
    """The department's own units of these, chiefs' cars too: no placeholder, other agency's unit or one off a board."""
    no = {k["id"] for k in unit_kinds if k.get("by_name") or k.get("attach_only")}
    return [u for u in units if u["board"] == "main" and u["response"] == "fire" and u["kind"] not in no
            and not u["placeholder"]]


def _board(store) -> dict[str, dict]:
    """code -> {kind, status} of the units that can be shown with a name: on a board now (a retired one isn't), no
    placeholder."""
    return {r["name"]: r for r in store.q("SELECT name, kind, status FROM units WHERE board != ''")
            if not store.lists.placeholder(r["name"])}


def company_rigs(store, companies: list[dict], board: dict | None = None) -> dict[str, str]:
    """company id -> the rig it has now: the first on its list that is not out of service (an unmanned one isn't), the
    first if all are. A company with none that can be shown is left out."""
    board, out = _board(store) if board is None else board, {}
    for c in companies:
        have = [r for r in c.get("rigs") or [] if r in board and board[r]["kind"] != "chief"]
        if have:
            out[c["id"]] = next((r for r in have if board[r]["status"] == UNMANNED
                                 or store.lists.role(board[r]["status"]) != "oos"), have[0])
    return out


def primary_units(store, companies: list[dict], rows: list[dict] | None = None) -> dict[int, str]:
    """{operator id: the unit they show and count for}, nobody without one. In order: a chief officer's car (set for them,
    else tied to them), their company's rig (company_rigs), one set for them, any other tie. rows: operators rows with
    id, company, primary_unit and rig_unit; None: every active person. Two reads for any number of people."""
    if rows is None:
        rows = store.q("SELECT id, company, primary_unit, rig_unit FROM operators WHERE active = 1")
    board = _board(store)
    rigs, out = company_rigs(store, companies, board), {}
    for r in rows:
        own = [c for c in (r.get("primary_unit"), r.get("rig_unit")) if c and c in board]
        unit = next((c for c in own if board[c]["kind"] == "chief"), None) or rigs.get(r.get("company")) \
            or next(iter(own), None)
        if unit:
            out[r["id"]] = unit
    return out


def stored(row: dict, have: dict) -> dict:
    """A person's {company, rank, quals} as ids that are on the lists now ('' / [] for none; quals in the list's order),
    their app_role, and the primary unit as set (kept while its unit is off the boards)."""
    ids = {k: {x["id"] for x in have[k]} for k in LISTS}
    mine = set((row.get("quals") or "").split(","))
    return {"company": row.get("company") if row.get("company") in ids["companies"] else "",
            "rank": row.get("rank") if row.get("rank") in ids["ranks"] else "",
            "quals": [q["id"] for q in have["quals"] if q["id"] in mine],
            "app_role": row.get("app_role") if row.get("app_role") in ids["app_roles"] else rbac.APP_DEFAULT,
            "primary_unit": row.get("primary_unit") or ""}


def title(item: dict) -> dict:
    """A rank or qualification as others see it: not what it suggests or counts as."""
    return {k: item[k] for k in ("id", "short", "name")}


def role_name(role: str, have: dict) -> str:
    return next((r["name"] for r in have["app_roles"] if r["id"] == role), role)


def person_fields(row: dict, have: dict, unit: str = "") -> dict:
    """What others see of them, as /api/v1's Person adds it: company {id, name}, rank and quals {id, short, name} and
    primary_unit (unit: primary_units()'s for them), each left out when there is nothing to say."""
    got, out = stored(row, have), {}
    for c in have["companies"]:
        if c["id"] == got["company"]:
            out["company"] = {"id": c["id"], "name": c["name"]}
    for r in have["ranks"]:
        if r["id"] == got["rank"]:
            out["rank"] = title(r)
    if got["quals"]:
        out["quals"] = [title(q) for q in have["quals"] if q["id"] in got["quals"]]
    if unit:
        out["primary_unit"] = unit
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
