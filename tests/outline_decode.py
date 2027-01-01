"""The reference decoder of the outlines' `delta-1` (#1709), for the tests and the worked example."""


def path(tile: dict, flat: list, ring: bool) -> list:
    x = y = 0
    out = []
    for i in range(0, len(flat), 2):
        x, y = x + flat[i], y + flat[i + 1]
        out.append(point(tile, x, y))
    return out + out[:1] if ring else out


def point(tile: dict, x: int, y: int) -> list:
    return [round(tile["origin"][0] + x / tile["scale"], 7), round(tile["origin"][1] + y / tile["scale"], 7)]


def tile(t: dict) -> dict:
    """A tile as coordinates: {kind: [{id, parts: [rings], or for a wall [line]}, numbers: [{label, at: [lon, lat]|None}]]}."""
    out = {}
    for kind in ("buildings", "driveways", "parking", "walls"):
        out[kind] = []
        for s in t[kind]:
            parts = [s["p"], *s.get("more", ())]
            item = {"id": s["id"], "parts": [path(t, p, False) if kind == "walls" else [path(t, r, True) for r in p]
                                             for p in parts]}
            if "n" in s:
                item["numbers"] = [{"label": n[0], "at": point(t, *n[1:]) if len(n) == 3 else None} for n in s["n"]]
            out[kind].append(item)
    return out
