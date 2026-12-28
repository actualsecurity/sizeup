#!/usr/bin/env python3
"""Fill a LOCAL sizeup with a few invented calls, so the pages have something on them (docs/development.md).

    python tools/dev_seed.py                                  all-in-one or a local hub on :8090: the incidents
    python tools/dev_seed.py --base http://127.0.0.1:8090 --token "$SIZEUP_STATION_TOKEN"
                                                              a local hub: also radio traffic, as the station sends it
    python tools/dev_seed.py --building                       also what a size-up shows at the first call's building:
                                                              address notes, pre-plan points, hydrants, an earlier call

Everything is invented: the addresses (Example Ave, Sample St), the remarks and the transcripts. Through the same HTTP
API the pages use (POST /api/cad/incident, /dispatch (in PCFD mode, the mode put back after), /note, /close) and, with --token, the station's
POST /api/station/events (sizeup/cloud/hub.py): FG1 transmissions from the units on a call, so they land on its radio
log. Run it again for more. Only ever to this machine: any other host (or a user:password@) is refused, the
environment's proxy is never used and a redirect is never followed, so the token can't leave it.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import secrets
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
import zlib

LOCAL = ("127.0.0.1", "localhost", "::1")
OPERATOR = "dev-seed"

# Invented calls near the map's home (config.example.toml [map]): never a real address or caller.
CALLS = [
    {"type": "STRU", "subtype": "RESD", "address": "100 Example Ave", "lat": 41.0118, "lon": -73.6652,
     "remarks": "Smoke from the second floor, occupants out", "units": ["E60", "E63", "L31"], "close": "",
     "radio": [("E60", "Engine 60 on scene, two story frame, smoke showing from the second floor"),
               ("E63", "Engine 63 is on scene, we'll take the hydrant at the corner"),
               ("L31", "Ladder 31 on location, going to the roof")]},
    {"type": "ALARM", "subtype": "COMM", "address": "25 Sample St", "lat": 41.0062, "lon": -73.6701,
     "remarks": "General alarm, keyholder en route", "units": ["E61"], "close": "FALSE",
     "radio": [("E61", "Engine 61 on scene, nothing showing, checking the panel")]},
    {"type": "MVA", "subtype": "NOINJ", "address": "Example Ave / Sample St", "lat": 41.0151, "lon": -73.6612,
     "remarks": "Two cars, no injuries reported", "units": [], "close": "", "radio": []},
]

# --building: what is known at the first call's building (a size-up, #797): all invented, all by its map point.
BUILDING = {
    "earlier": {"type": "ALARM", "subtype": "COMM", "remarks": "Panel fault, reset by the keyholder", "close": "FALSE"},
    "notes": [("hazard", 1, "Lightweight truss roof. Ceiling height <7 ft in the basement"),
              ("access", 1, "Knox box right of the front door"),
              ("medical", 2, "Home oxygen, second floor rear")],
    "points": [("knox_box", "Knox box", "", 41.01172, -73.66515), ("fdc", "FDC", "Side A, left of the door", 41.01171, -73.66528),
               ("gas_shutoff", "Gas shutoff", "Side D", 41.01182, -73.66501),
               ("solar_disconnect", "Solar disconnect", "Panels on side C", 41.01188, -73.66522)],
    "hydrants": [("EX-1", "in_service", 1250, 41.01150, -73.66560), ("EX-2", "oos", None, 41.01215, -73.66470),
                 ("EX-3", "in_service", 620, 41.01235, -73.66600)],
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error here, never followed: a POST turned into a GET could carry the token elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Straight to this machine: no proxy from the environment (http_proxy would get the token), no redirects.
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def local_base(url: str) -> str:
    """The base URL when it is http(s) to this machine with no user:password@ in it, else ""."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or "@" in u.netloc or (u.hostname or "") not in LOCAL:
        return ""
    return url.rstrip("/")


def call(base: str, path: str, body: dict | None = None, token: str = "", raw: bytes | None = None,
         headers: dict | None = None) -> dict:
    data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, method="POST" if data is not None else "GET", data=data,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with DIRECT.open(req, timeout=30) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        text = e.read()[:300].decode(errors="replace")
        if e.code == 409 and "this is the station" in text:
            raise SystemExit(f"{base} is a station (its CAD is on the hub): point --base at the hub") from None
        if 300 <= e.code < 400:
            raise SystemExit(f"{req.method} {path}: HTTP {e.code} redirect to {e.headers.get('Location', '?')}: "
                             "not followed (point --base at sizeup itself)") from None
        raise SystemExit(f"{req.method} {path}: HTTP {e.code} {text}") from None
    except (urllib.error.URLError, OSError) as e:
        why = getattr(e, "reason", e)
        raise SystemExit(f"{base}: can't reach it ({why}): is sizeup running there?") from None


def silence_wav(seconds: float = 1.0, rate: int = 8000) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(int(seconds * rate) * 2))
    return base64.b64encode(buf.getvalue()).decode()


def traffic(seq: int, rig: str, radio_id: str, text: str, at: float) -> dict:
    """One FG1 transmission as the station sends it; its MDC radio ID (from this CAD's own registry) names the rig."""
    tid = f"FG1-seed-{secrets.token_hex(4)}"
    data = {"id": tid, "source": "FG1", "start": at, "end": at + 3, "text": text, "raw": text, "status": "done",
            "unit": rig, "rig": rig, "talkgroup": None, "radio_id": radio_id, "confidence": 0.9, "model": "dev-seed",
            "attach": True, "pairs": None}
    return {"seq": seq, "at": at, "type": "traffic", "data": data, "audio": silence_wav()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://127.0.0.1:8090", help="the local sizeup (default %(default)s)")
    ap.add_argument("--token", default=os.environ.get("SIZEUP_STATION_TOKEN", ""),
                    help="a station token of the local hub, from python -m sizeup.cloud.stations add (default: "
                         "$SIZEUP_STATION_TOKEN): adds radio traffic")
    ap.add_argument("--building", action="store_true", help="also notes, pre-plan points, hydrants and an earlier call "
                                                            "at the first call's building")
    args = ap.parse_args(argv)
    base = local_base(args.base)
    if not base:
        print(f"refused: {args.base} is not http(s) to this machine, with no user:password@ "
              "(dev_seed only fills a local instance)", file=sys.stderr)
        return 2
    role = call(base, "/healthz").get("role", "")
    state = call(base, "/api/cad/state")
    units = {u["name"]: u["id"] for u in state.get("units", [])}
    mode = (state.get("dispatch_mode") or {}).get("mode", "")
    switch = bool(mode) and mode != "pcfd"         # 60 Control dispatching refuses a dispatch from here: PCFD meanwhile
    if switch:
        call(base, "/api/cad/dispatch-mode", {"mode": "pcfd", "operator": OPERATOR})
    try:
        if args.building:
            building(base)
        return seed(base, args.token, role, units)
    finally:                                      # put back, whatever happened
        if switch:
            call(base, "/api/cad/dispatch-mode", {"mode": mode, "operator": OPERATOR})


def building(base: str) -> None:
    """What a size-up shows at the first call's building. Before the calls: the earlier one is really earlier."""
    at = {k: CALLS[0][k] for k in ("address", "lat", "lon")}
    e = BUILDING["earlier"]
    inc = call(base, "/api/cad/incident", at | {k: e[k] for k in ("type", "subtype", "remarks")} | {"operator": OPERATOR})
    iid = inc.get("id") or inc.get("incident", {}).get("id")
    try:                                          # each only where an earlier run left none: never twice
        if not call(base, f"/api/cad/incident/{iid}/here").get("notes"):
            for category, priority, text in BUILDING["notes"]:
                call(base, "/api/cad/premise", {"incident_id": iid, "category": category, "priority": priority,
                                                "text": text, "operator": OPERATOR})
        if not call(base, f"/api/cad/preplan?incident={iid}").get("points"):
            for kind, label, note, lat, lon in BUILDING["points"]:
                call(base, "/api/cad/preplan", {"kind": kind, "label": label, "note": note, "lat": lat, "lon": lon,
                                                "incident_id": iid, "link": "call", "operator": OPERATOR})
        placed = hydrants(base)
        shown = documents(base, iid)
    finally:                                      # the earlier call is over, whatever happened
        call(base, f"/api/cad/incident/{iid}/close", {"disposition": e["close"], "operator": OPERATOR})
    print(f"building {at['address']}: {len(BUILDING['notes'])} notes, {len(BUILDING['points'])} pre-plan points, "
          f"{placed}, {shown}, earlier incident {iid}")


def drawing(w: int = 1600, h: int = 1100) -> bytes:
    """An invented floor plan as a PNG: white, an outer wall and two inner ones."""
    rows = bytearray()
    for y in range(h):
        line = bytearray(b"\xff" * w)
        if 60 <= y < h - 60:
            for x in (60, w // 2, w - 68):
                line[x:x + 8] = bytes(8)
        if y in range(60, 68) or y in range(h // 2, h // 2 + 8) or y in range(h - 68, h - 60):
            line[60:w - 60] = bytes(w - 120)
        rows += b"\0" + line

    def chunk(t: bytes, b: bytes) -> bytes:
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def sheet(pages: int = 2) -> bytes:
    """An invented pre-plan sheet as a PDF: a framed box on each page."""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [" + " ".join(f"{3 + 2 * i} 0 R" for i in range(pages)).encode()
            + b"] /Count " + str(pages).encode() + b" >>"]
    for i in range(pages):
        ink = f"0.2 g 50 50 500 {600 - 200 * i} re S".encode()
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {4 + 2 * i} 0 R >>".encode())
        objs.append(b"<< /Length " + str(len(ink)).encode() + b" >>\nstream\n" + ink + b"\nendstream")
    out, offs = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{n} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


def documents(base: str, iid: int) -> str:
    """The building's site documents, once; in words, for the line printed."""
    try:
        if call(base, f"/api/cad/preplan/docs?incident={iid}").get("docs"):
            return "documents there already"
        made = [("floor_plan", "Example first floor", "1", drawing()), ("preplan", "Example pre-plan sheet", "", sheet())]
        for kind, title, floor, data in made:
            meta = {"kind": kind, "title": title, "floor": floor, "incident_id": iid, "operator": OPERATOR}
            call(base, "/api/cad/preplan/docs", raw=data, headers={
                "Content-Type": "application/octet-stream", "X-Sizeup-Doc": urllib.parse.quote(json.dumps(meta))})
    except SystemExit as e:                  # no document storage, or no PDF or picture library here
        return f"no documents ({e})"
    return f"{len(made)} documents"


def hydrants(base: str) -> str:
    """The building's hydrants, once each (a second run finds the first's); in words, for the line printed."""
    for number, status, flow, lat, lon in BUILDING["hydrants"]:
        q = urllib.parse.urlencode({"q": number})
        if any(h.get("number") == number for h in call(base, f"/api/cad/hydrants/search?{q}").get("rows", [])):
            continue
        body = {"number": number, "status": status, "lat": lat, "lon": lon, "operator": OPERATOR}
        try:
            call(base, "/api/cad/hydrants", body | ({"flow_gpm": flow} if flow else {}))
        except SystemExit as e:
            if "no hydrant layer" not in str(e):
                raise
            return "no hydrants (no hydrant layer here: [gis])"
    return f"{len(BUILDING['hydrants'])} hydrants"


def seed(base: str, token: str, role: str, units: dict) -> int:
    """The calls, their dispatches, notes and closes; with a local hub's token, their radio traffic."""
    radio_ids: dict[str, str] = {}                # unit -> an MDC radio ID of its (confirmed ones first)
    for r in sorted(call(base, "/api/cad/radios").get("radios", []), key=lambda r: r.get("source") != "confirmed"):
        if r.get("system") == "mdc" and r.get("unit"):
            radio_ids.setdefault(r["unit"], r["radio_id"])
    radio: list[tuple[int, dict]] = []            # (incident id, transmission)
    closes: list[tuple[int, str]] = []
    now = time.time()
    for c in CALLS:
        inc = call(base, "/api/cad/incident", {k: c[k] for k in ("type", "subtype", "address", "lat", "lon", "remarks")}
                   | {"operator": OPERATOR})
        iid = inc.get("id") or inc.get("incident", {}).get("id")
        ids = [units[n] for n in c["units"] if n in units]
        if ids:
            call(base, f"/api/cad/incident/{iid}/dispatch", {"unit_ids": ids, "operator": OPERATOR})
            call(base, f"/api/cad/incident/{iid}/note", {"text": "Command established",
                                                          "units": c["units"][:1], "operator": OPERATOR})
        for rig, text in c["radio"]:
            radio.append((iid, traffic(len(radio) + 1, rig, radio_ids.get(rig, ""), text, now + len(radio))))
        if c["close"]:
            closes.append((iid, c["close"]))
        print(f"incident {iid}: {c['type']}/{c['subtype']} {c['address']}" + (f" · {', '.join(c['units'])}" if ids else ""))
    if radio and token and role == "hub":
        r = call(base, "/api/station/events", {"epoch": f"dev-seed-{secrets.token_hex(4)}",
                                               "events": [ev for _, ev in radio]}, token=token)
        for iid, ev in radio:                     # a rig with no radio ID in the registry: put on its call by hand
            if not ev["data"]["radio_id"]:
                call(base, f"/api/cad/incident/{iid}/link", {"traffic_id": ev["data"]["id"], "operator": OPERATOR})
        print(f"radio traffic: {r.get('applied', 0)} transmission(s)")
    elif radio:
        print("radio traffic: skipped (a local hub and --token / SIZEUP_STATION_TOKEN add it)")
    for iid, disposition in closes:
        call(base, f"/api/cad/incident/{iid}/close", {"disposition": disposition, "operator": OPERATOR})
        print(f"incident {iid}: closed {disposition}")
    print(f"open {base}/cad")
    return 0


if __name__ == "__main__":
    sys.exit(main())
