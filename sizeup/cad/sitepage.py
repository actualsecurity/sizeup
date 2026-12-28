"""What a call's page and Site information's page show of a building besides its notes, points and documents (#1478):
our own record of it, the county's, the notices up there and, for an address, the earlier calls. Reads only.

GET /api/cad/site?incident=<id> | where=<address or a place's name>."""
from __future__ import annotations

from sizeup.cad.store import CadError
from sizeup.logerr import kind as errkind


def read(cad, q: dict) -> dict:
    def one(k: str) -> str:
        return ((q.get(k) or [""])[0] or "").strip()[:120]
    if one("incident"):
        try:
            row = cad.store.incident(int(one("incident")))
        except ValueError:
            raise CadError("incident: a number") from None
        past = False                                  # (the call's page has History here of its own)
    elif one("where"):
        where = cad.own_buildings.site_address(one("where"))
        if not cad.premise._key_text(where).bldg_key:
            return {"own": None, "county": None, "notices": [], "history": None}
        at = cad.preplan._point_of(where) or (None, None)
        row = {"id": None, "type": "", "address": where, "place_address": "", "geo_label": "", "lat": at[0], "lon": at[1]}
        row.update(cad.addrs.key_of(row, fed=False).as_dict())
        past = True
    else:
        raise CadError("incident or where: the building")

    def part(what: str, make, none=None):
        try:
            return make()
        except Exception as e:  # noqa: BLE001 - one part not read is not the page's end
            cad.log(f"CAD site page {what}: {errkind(e)}")
            return none

    history = part("history", lambda: cad.addrs.past(row, before=False), {"error": True}) if past else None
    return {"own": part("our record", lambda: cad.own_buildings.facts(row)),
            "county": part("county record", lambda: cad.surroundings.county_only(row)),
            "notices": [n for n in part("notices", lambda: cad.notices.at_place(row), []) if n["incident_id"] != row["id"]],
            "history": history if not history or history.get("error") else history | {"key": {"bldg_key": row["bldg_key"], "addr_how": row.get("addr_how", ""),
                                                      "addr_label": row.get("addr_label", "")}}}
