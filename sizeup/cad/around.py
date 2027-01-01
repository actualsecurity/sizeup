"""What is happening around a call that changes how a crew arrives or works (#1262): wind, temperature and precipitation,
NWS alerts, road closures near it or on the drive in, a railroad or a highway beside it. The phone app's size-up reads it
(`around` in api/openapi/v1/schemas/SizeUp.yaml).

It reads only what the hub already has in memory. Nothing here fetches, or asks a provider that is read on demand to
start reading (RoadProjects.ask, Trains.near): a phone asking costs no outside request.

A part is None when it is not known (no map point, a source not read lately, a place the source doesn't cover); an empty
list means looked, and there is none. The distinction is what a responder acts on, so every doubt is None.

Cost: the drive from each firehouse (a route on the road graph) and which of its blocks a closure shuts are pure Python,
up to hundreds of ms, so both are worked out off the request and kept; until then way_in_checked is False. The rest is a
few look-ups."""
from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict

from sizeup import roadprojects as rp
from sizeup import weather as wx
from sizeup.cad.surroundings import Loading, Surroundings
from sizeup.logerr import kind as errkind

M_FT = 3.28084
# weather
STATION_KM = 25.0                       # the observation speaks for a call this close to the hub's weather point
FREEZING_F, HEAT_F = 32, 85
PRECIP = re.compile(r"rain|drizzle|snow|sleet|ice|hail|thunder|fog|freezing|squall", re.I)
ALERTS_STALE_S = 900.0                  # read every 2 min
ALERTS_MAX = 3
ALERTS_AHEAD_S = 6 * 3600.0             # one issued and not yet in effect is said when it starts within this
TIME_STEP_S = 900.0                     # a last-read time is rounded down to this, so the answer's rev holds
# roads
EVENTS_STALE_S = 1800.0                 # roads.py reads 511NY every 5 min, the Thruway every 2
FEED_STALE_S = 3600.0                   # a feed read only while someone looks: its items this long after a read
LOCAL_SOURCE = "511ny"                  # only with this one read is "no closures" a fact for a local street
WAY_M = 3000.0                          # how far from the call a closure on the drive in is looked for
ROADS_MAX = 3
WAY_CLOSURES = ("full", "ramp", "detour")       # what changes the way in (a lane closure on the way doesn't)
FIRST = ("full", "ramp")
DRIVE_RETRY_S = 60.0                    # a drive in that missed a firehouse is tried again after this
# beside the address
BESIDE_M = 100.0
RAIL = "rail"
NEW_HAVEN = "12.5 kV overhead wires, third rail at stations: treat as live"
OTHER_RAIL = "Treat any wires as live"
TOWNS = "municipalities"
RAMP_NAME = "Highway ramp"


def _ft(m: float) -> int:
    return int(round(m * M_FT / 10.0) * 10)


def _step(t: float) -> float:
    return math.floor(t / TIME_STEP_S) * TIME_STEP_S


class Around:
    """One per Cad. The providers are the app's (connect); without one, its part is None."""

    def __init__(self, cad, clock=time.time, spawn=None):
        self._cad, self.clock = cad, clock
        self.weather = self.roads = self.roadwork = None
        self._kept = Surroundings(cad)                  # its one-request-at-a-time cache, apart from the hydrants'
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name="around-way-in", daemon=True).start())
        self._lock = threading.Lock()
        self._ways: OrderedDict = OrderedDict()         # (point, the call's words, graph) -> ({station: edges}, all, at)
        self._working: set = set()
        self._edges: dict = {}                          # (graph, a road item) -> the edges it closes

    def connect(self, weather=None, roads=None, roadwork=None) -> None:
        self.weather, self.roads, self.roadwork = weather, roads, roadwork

    def read(self, inc: dict) -> dict:
        lat, lon, now = inc.get("lat"), inc.get("lon"), self.clock()
        out = dict.fromkeys(("weather", "alerts", "roads", "rail", "highways"))
        if lat is None or lon is None:
            return out
        county = self._safe("county", lambda: self._in_county(lat, lon))
        for name, part in (("weather", lambda: self._weather(lat, lon, now)),
                           ("alerts", lambda: self._alerts(county, now)),
                           ("roads", lambda: self._roads(inc, lat, lon, county, now)),
                           ("rail", lambda: self._rail(lat, lon, county)),
                           ("highways", lambda: self._highways(lat, lon))):
            out[name] = self._safe(name, part)                       # one part never costs the others
        return out

    def _safe(self, name: str, fn):
        try:
            return fn()
        except Loading:
            return None
        except Exception as e:  # noqa: BLE001 - not known; the class only, as every line here
            self._cad.log(f"CAD: around a call, {name}: {errkind(e)}")
            return None

    def _in_county(self, lat: float, lon: float) -> bool | None:
        """Is the point in one of the county's municipalities? None: the layer isn't here to say."""
        gis = self._cad.gis
        if gis is None or TOWNS not in gis.layers or gis.status[TOWNS]["at"] is None:
            return None
        return bool(self._kept._towns_at(lat, lon))

    # -- the sky ----------------------------------------------------------------------------------------------------

    def _weather(self, lat: float, lon: float, now: float) -> dict | None:
        w = self.weather
        c = w.conditions if w is not None and w.enabled else None
        if not c or not c.get("at") or now - c["at"] > wx.STALE_OBS_S \
                or rp.m_between(lat, lon, *wx.POINT) > STATION_KM * 1000:
            return None
        mph, gust, deg, temp = c.get("wind_mph"), c.get("gust_mph"), c.get("wind_deg"), c.get("temp_f")
        if mph == 0:
            deg = None                                  # calm blows from nowhere
        words = c.get("text") or ""
        return {"observed_at": c["at"], "station": c.get("station") or "",
                "wind": None if mph is None and gust is None else
                {"mph": mph, "gust_mph": gust, "from_deg": deg, "from": wx.compass(deg)},
                "temp_f": temp,
                "temp_concern": None if temp is None else
                "freezing" if temp <= FREEZING_F else "heat" if temp >= HEAT_F else "",
                "precipitation": None if not words else words if PRECIP.search(words) else ""}

    def _alerts(self, county: bool | None, now: float) -> dict | None:
        w = self.weather
        if w is None or not w.enabled or county is False:
            return None
        at = w.status["alerts"]["at"]
        if not at:
            return None
        items = [{"event": a["event"], "level": a["level"], "until": a.get("until"),
                  "starts": a["onset"] if (a.get("onset") or 0) > now else None}     # null: in effect now
                 for a in sorted(wx.active(w.alerts, now), key=lambda a: (a.get("onset") or 0) > now)     # in effect first
                 if not a.get("marine") and (a.get("onset") or 0) <= now + ALERTS_AHEAD_S][:ALERTS_MAX]
        if not items and (county is None or now - at > ALERTS_STALE_S):
            return None
        return {"checked_at": _step(at), "items": items}

    # -- the roads --------------------------------------------------------------------------------------------------

    def _fresh(self, now: float) -> dict[str, float]:
        """The road sources read lately: {a record id's prefix: when it was read}."""
        out = {}
        for name in ("511ny", "thruway"):
            p = self.roads.provider(name) if self.roads is not None else None
            at = p.status["events"]["at"] if p is not None and p.feed_on("events") else None
            if at and now - at <= EVENTS_STALE_S:
                out[name] = at
        for f in (self.roadwork.feeds if self.roadwork is not None else ()):
            at = f.status["at"]
            if f.on and at and now - at <= FEED_STALE_S:
                out[f.name] = at
        return out

    def _records(self, fresh: dict, now: float) -> list[dict]:
        """The road items in effect now from the sources read lately: the road projects' dated ones, and the incidents
        that close a road (roads.py's events, which the road projects leave out)."""
        out = [r for r in (self.roadwork.items() if self.roadwork is not None else ())
               if rp.feed_of(r) in fresh and r.get("kind") not in ("notice", "project") and rp.in_effect(r, now, now)]
        for e in (self.roads.merged("events") if self.roads is not None else ()):
            if e.get("layer") != "incidents" or not (e.get("closed") or e.get("full_closure")):
                continue
            start, end = e.get("start"), e.get("end")
            if (start is not None and start > now) or (end is not None and end <= now):
                continue
            r = rp.from_roads_event(dict(e, layer="roadwork"))
            if r is not None and rp.feed_of(r) in fresh:
                out.append(dict(r, kind="closure"))
        return out

    def local_current(self, fresh: dict) -> bool:
        """Were the local streets' closures all read lately: 511NY's events, and every work-zone feed that is on."""
        feeds = self.roadwork.feeds if self.roadwork is not None else ()
        return LOCAL_SOURCE in fresh and all(f.name in fresh for f in feeds if f.on and f.kind == "wzdx")

    def road_sources(self, fresh: dict) -> list[tuple[str, str, float | None, bool, bool]]:
        """(id, name, when last read or None, is it current, can it list a closure) of the road sources a phone is told
        of: not the capital programs, which have no closures; a village's notices are dated only in their words."""
        out = []
        for name, short in (("511ny", "511NY"), ("thruway", "Thruway")):
            p = self.roads.provider(name) if self.roads is not None else None
            if p is not None and p.feed_on("events"):
                out.append((name, short, p.status["events"]["at"], name in fresh, True))
        for f in (self.roadwork.feeds if self.roadwork is not None else ()):
            if f.on and f.kind in ("wzdx", "rss"):
                name = f"{f.short} work zones" if f.kind == "wzdx" else f.short
                out.append((f.name, name, f.status["at"], f.name in fresh, f.kind == "wzdx"))
        return out

    def not_dated(self, fresh: dict) -> int:
        """How many road items of those sources are left out because their dates are not known as data (a village
        notice's are only in its words): whether they are in effect can't be said."""
        if self.roadwork is None:
            return 0
        held = list(self.roadwork.items()) + [n for f in self.roadwork.feeds for n in getattr(f, "notices", ())]
        return sum(1 for r in held if rp.feed_of(r) in fresh and r.get("kind") != "project" and not rp.dated(r))

    def in_force(self, now: float) -> tuple[dict, list[dict]]:
        """(the road sources read lately, the items of theirs in effect now), for the app's map with no call (#1709):
        the same pick as a call's."""
        fresh = self._fresh(now)
        return fresh, self._records(fresh, now) if fresh else []

    def _roads(self, inc: dict, lat: float, lon: float, county: bool | None, now: float) -> dict | None:
        fresh = self._fresh(now)
        if not fresh:
            return None
        street = rp.street_of((inc.get("place_address") or inc.get("address") or "").split("@")[0])
        ways, all_ways, graph = self._ways_in(inc, lat, lon, now)
        found, unmatched = [], []
        for r in self._records(fresh, now):
            how = r.get("closure") or ""
            if how == "shoulder" or not r.get("geometry"):
                continue
            d = rp.distance_m(r["geometry"], lat, lon)
            stations = []
            if not (d <= rp.NEAR_M or (street and rp.street_key(r.get("road") or "") == street and d <= rp.STREET_M)):
                if not ways or d > WAY_M or not (how in WAY_CLOSURES or (r.get("kind") == "closure" and not how)):
                    continue
                closed = self._edges.get(self._edge_key(graph, r))
                if closed is None:
                    unmatched.append(r)
                    continue
                stations = [s for s, edges in ways.items() if edges & closed]
                if not stations:
                    continue
            win = rp.in_effect(r, now, now) or [r.get("start"), r.get("end")]
            found.append((how not in FIRST, bool(stations), d, str(r["id"]), {
                "text": rp.note_line(r, win, now), "closure": how, "road": r.get("road") or "",
                "where": "way_in" if stations else "near", "stations": stations, "distance_ft": _ft(d),
                "until": win[1], "updated": r.get("updated"), "source": r.get("source") or ""}))
        if unmatched:
            self._match(graph, unmatched, now)
            unmatched = [r for r in unmatched if self._edge_key(graph, r) not in self._edges]
        top = sorted(found, key=lambda x: x[:4])[:ROADS_MAX]
        items = [x[4] for x in top]
        # "none" is a fact only for a place the feeds cover, with the one that covers local streets read
        if not items and (county is not True or LOCAL_SOURCE not in fresh):
            return None
        names = {"511ny": "511NY", "thruway": "Thruway"}
        sources = [k for k in names if k in fresh]
        # the age of what is said: the listed sources' oldest read, or (none of them read) the items' own feeds'
        read_at = [fresh[k] for k in sources] or [fresh[x[3].split(":", 1)[0]] for x in top]
        return {"checked_at": _step(min(read_at)) if read_at else None,
                "sources": [names[k] for k in sources], "way_in_checked": all_ways and not unmatched,
                "items": items}

    @staticmethod
    def _edge_key(graph, r: dict) -> tuple:
        return id(graph), r["id"], r.get("updated"), str(r.get("geometry"))[:200]

    def _match(self, graph, records: list[dict], now: float) -> None:
        """Which of the road graph's edges each record closes (Graph.penalties' matching: along it, on the road it
        names), kept. Tens of ms for a long one, so off the request, one job at a time."""
        with self._lock:
            if "match" in self._working:
                return
            self._working.add("match")

        def work():
            try:
                for r in records:
                    as_closed = dict(r, closure="ramp" if r.get("closure") == "ramp" else "full", start=0, end=None,
                                     hours=[], occurrences=[])
                    got = set(graph.penalties([as_closed], now))
                    if len(self._edges) >= 512:
                        self._edges.clear()
                    self._edges[self._edge_key(graph, r)] = got
                    time.sleep(0)
            except Exception as e:  # noqa: BLE001 - that closure isn't matched to a drive: asked again next time
                self._cad.log(f"CAD: around a call, the drive in: {errkind(e)}")
            finally:
                with self._lock:
                    self._working.discard("match")
        self.spawn(work)

    def _ways_in(self, inc: dict, lat: float, lon: float, now: float) -> tuple[dict | None, bool, object]:
        """({firehouse: the edges of its usual drive to the call}, is that every firehouse's, the graph); ({} or None:
        none worked out, yet). One that missed a firehouse is kept for what it has, and tried again after a while."""
        routes = self._cad.routes
        graph = routes.graph() if routes is not None else None
        if graph is None:
            return None, False, None
        call = routes.call_of(inc)
        key = (lat, lon, call, id(graph))
        with self._lock:
            got = self._ways.get(key)
            if got is not None and (got[1] or now - got[2] < DRIVE_RETRY_S):
                return got[0], got[1], graph
            if "drive" in self._working:                    # one at a time: a tone-out storm queues nothing
                return (got[0] if got else None), False, graph
            self._working.add("drive")

        def work():
            found, missed, houses = {}, False, ()
            try:
                houses = list(self._cad.firehouses or ())
                for f in houses:
                    try:
                        gate = routes.gate(f)
                        r = gate and graph.route(gate[0], [lon, lat], self._cad.eta, call=call, a_gate=gate[1])
                        if r:                               # (route's way leaves out the two blocks it starts and ends on)
                            ends = (graph._from(gate[0], gate[1]), graph.target(lon, lat, call)[0])
                            found[f.get("short") or f.get("name") or ""] = \
                                {e for e, _ in r["way"]} | {s["edge"] for s in ends if s}
                        else:
                            missed = True
                    except Exception as e:  # noqa: BLE001 - that firehouse's drive isn't known; the others' still are
                        missed = True
                        self._cad.log(f"CAD: around a call, the drive in: {errkind(e)}")
                    time.sleep(0)                           # a request thread in between
            except Exception as e:  # noqa: BLE001 - no drive in: the address and its street only
                missed = True
                self._cad.log(f"CAD: around a call, the drive in: {errkind(e)}")
            with self._lock:
                self._ways[key] = found, bool(houses) and not missed, now
                self._ways.move_to_end(key)
                while len(self._ways) > 64:
                    self._ways.popitem(last=False)
                self._working.discard("drive")
        self.spawn(work)
        with self._lock:
            got = self._ways.get(key)
        return (got[0], got[1], graph) if got else (None, False, graph)

    # -- beside the address -----------------------------------------------------------------------------------------

    def _rail(self, lat: float, lon: float, county: bool | None) -> dict | None:
        gis = self._cad.gis
        if gis is None or RAIL not in gis.layers or gis.status[RAIL]["at"] is None:
            return None

        def build():
            dlat = BESIDE_M / 110_574.0
            dlon = BESIDE_M / (111_320.0 * math.cos(math.radians(lat)))
            near: dict[str, float] = {}
            for f in gis.features_in(RAIL, (lon - dlon, lat - dlat, lon + dlon, lat + dlat)):
                d = rp.distance_m(f.get("geometry"), lat, lon)
                if d <= BESIDE_M:
                    name = str((f.get("properties") or {}).get("NAME") or "").strip() or "Railroad"
                    near[name] = min(d, near.get(name, d))
            return [{"name": n.title(), "distance_ft": _ft(d), "note": NEW_HAVEN if "NEW HAVEN" in n.upper() else OTHER_RAIL}
                    for n, d in sorted(near.items(), key=lambda x: x[1])], True
        items = self._kept._keep(("rail", lat, lon, gis.status[RAIL]["rev"]), build)
        if not items and county is not True:
            return None
        return {"as_of": gis.layers[RAIL].asof or "", "items": items}

    def _highways(self, lat: float, lon: float) -> dict | None:
        routes = self._cad.routes
        graph = routes.graph() if routes is not None else None
        if graph is None:
            return None
        box = graph.meta.get("bbox")
        if not box or not (box[0] <= lon <= box[2] and box[1] <= lat <= box[3]):
            return None

        def build():
            x, y = graph.to_xy(lon, lat)
            near: dict[str, float] = {}
            for e in graph.near_edges(x, y, BESIDE_M):
                if not graph.ekind[e]:                  # an ordinary road
                    continue
                d = graph._onto(graph.xy(e), x, y)[0]
                if d <= BESIDE_M:
                    name = graph.name(e) or RAMP_NAME
                    near[name] = min(d, near.get(name, d))
            if len(near) > 1:
                near.pop(RAMP_NAME, None)               # the highway says it
            return [{"name": n, "distance_ft": _ft(d)} for n, d in sorted(near.items(), key=lambda x: x[1])[:3]], True
        items = self._kept._keep(("highways", lat, lon, id(graph)), build)
        return {"as_of": str(graph.meta.get("osm_base") or "")[:10], "items": items}
