"""#1181: random towns, random changes. Two hubs get the same county and the same points; one also gets an admin's
buildings (edits, merges, splits, retires, restores, undos) and both get the county's refreshes. The one without, read
by address alone, is what an address has as its own. After every step:

  A  a county building is off the map only while its outline is one an admin put under one of ours;
  D  a call at an address shows every point and document that is its own, and shows it as its own (no at_address).

"Its own" leaves out what atbuilding.py's outline step adds from the other addresses under the same roof, always with
their address: that depends on which building the roof is, and an admin who splits one, or draws it smaller than the
county's, has said it is not the same roof.

Fixed seeds in the suite (SEEDS); by hand, longer: SIZEUP_FUZZ=1000:200 (first seed : how many). Invented addresses."""
from __future__ import annotations

import os
import random
from unittest import mock

import pytest

from sizeup.cad import atbuilding
from sizeup.cad.ownbuildings import STATES, same_shape
from sizeup.docstore import FsDocStore
from sizeup.cad.store import CadError
from sizeup.gis import contains, geometry_bbox
from tests.test_address_history import fake_geocode
from tests.test_cad import make_cad
from tests.test_own_buildings_review import Gaz
from tests.test_preplan import LON, fake_gis, lat_of, square
from tests.test_preplan_docs import png

SEEDS = (*range(14), 1016, 1038, 1189, 1306)          # (the last four each found something)
STEPS = 30
LOTS = 5


def seeds():
    first, _, n = os.environ.get("SIZEUP_FUZZ", "").partition(":")
    return range(int(first), int(first) + int(n or 1)) if first else SEEDS


def key(n):
    return f"{n}|example ave|port chester"


def mid(g):
    w, s, e, n = geometry_bbox(g)
    return (s + n) / 2, (w + e) / 2


class Town:
    """Lots along Example Ave, one behind the other; each has one building, or two (a shared lot), and may have an
    address point in each."""

    def __init__(self, rng, path):
        self.rng, self.next_id, self.labels, self.log = rng, 1000, 0, []
        self.county, self.lots, self.points, self.numbers = [], [], {}, []
        for i in range(LOTS):
            n = 100 + 4 * i
            lat = lat_of(n)
            shared = rng.random() < 0.4
            self.lots.append({"type": "Feature", "properties": {"PARCEL_ADDR": f"{n} Example Ave", "MUNI_NAME": "Port Chester"},
                              "geometry": square(lat, LON, 0.00017, 0.0002)})
            self.numbers.append(n)
            for j, off in enumerate((-0.00007, 0.00007) if shared else (0.0,)):
                self.county.append(self.feature(square(lat + off, LON, 0.00004, 0.00006)))
                if rng.random() < 0.5:
                    number = n + j
                    self.points[number] = lat + off
                    if number not in self.numbers:
                        self.numbers.append(number)
        self.extra = 500
        self.real, self.main = self.hub(path / "real"), self.hub(path / "main")

    def feature(self, geometry):
        self.next_id += 1
        return {"type": "Feature", "id": self.next_id, "properties": {"ACTUAL_HEIGHT": self.rng.choice((20, 30, 40))},
                "geometry": geometry}

    def hub(self, path):
        c = make_cad(path, geocoder=fake_geocode)
        c.gis = fake_gis(numbers=(), parcels=False, more_buildings=self.county, more_lots=self.lots)
        c.footprints.gaz = Gaz(self.points)
        c.preplan_docs.store = FsDocStore(path / "docs")
        return c

    # -- what happens -------------------------------------------------------------------------------------------------

    def refresh(self):
        rng, feats = self.rng, [dict(f) for f in self.county]
        how = rng.choice(("renumber", "redraw", "fuse", "remove", "add"))
        if how == "renumber":
            ids = [f["id"] for f in feats]
            rng.shuffle(ids)
            feats = [{**f, "id": i} for f, i in zip(feats, ids)]
        elif how == "redraw" and feats:
            k = rng.randrange(len(feats))
            lat, lon = mid(feats[k]["geometry"])
            w, s, e, n = geometry_bbox(feats[k]["geometry"])
            grow = rng.choice((0.97, 1.05, 1.4))
            feats[k] = {**feats[k], "geometry": square(lat, lon, (n - s) / 2 * grow, (e - w) / 2 * grow)}
        elif how == "fuse" and len(feats) > 1:
            feats.sort(key=lambda f: mid(f["geometry"]))
            k = rng.randrange(len(feats) - 1)
            a, b = geometry_bbox(feats[k]["geometry"]), geometry_bbox(feats[k + 1]["geometry"])
            lat, lon = (min(a[1], b[1]) + max(a[3], b[3])) / 2, (min(a[0], b[0]) + max(a[2], b[2])) / 2
            feats[k:k + 2] = [self.feature(square(lat, lon, (max(a[3], b[3]) - min(a[1], b[1])) / 2,
                                                  (max(a[2], b[2]) - min(a[0], b[0])) / 2))]
        elif how == "remove" and len(feats) > 2:
            feats.pop(rng.randrange(len(feats)))
        else:
            lat = lat_of(100 + 4 * rng.randrange(LOTS)) + rng.uniform(-0.00012, 0.00012)
            g = square(lat, LON + 0.00013, 0.00002, 0.00003)
            feats.append(self.feature(g))
        self.county = feats
        for c in (self.real, self.main):
            c.gis.data["buildings"] = feats
            c.gis._boxes["buildings"] = [geometry_bbox(f["geometry"]) for f in feats]
            with c.gis._lock:
                c.gis._changed("buildings")
        self.real.own_buildings.settle()
        return f"county {how}"

    def add_point(self):
        rng = self.rng
        shown = [f["geometry"] for f in self.real.gis.features("buildings")] + [f["geometry"] for f in self.county]
        if not shown:
            return "no point"
        w, s, e, n = geometry_bbox(rng.choice(shown))
        out = rng.choice((0.0, 0.0, 0.00005))                   # in it, or up to some metres outside
        lat = rng.uniform(s - out, n + out) if out else rng.uniform(s + (n - s) * .1, n - (n - s) * .1)
        lon = rng.uniform(w - out, e + out) if out else rng.uniform(w + (e - w) * .1, e - (e - w) * .1)
        body = {"kind": "fdc", "lat": lat, "lon": lon}
        if rng.random() < 0.2:
            body["where"] = f"{rng.choice(self.numbers)} Example Ave"
        self.labels += 1
        label = f"p{self.labels}"
        drawn = not any(contains(f["geometry"], lat, lon) for f in self.county) and any(
            r["state"] == "live" and r["geometry"] and contains(r["geometry"], lat, lon)
            for r in self.real.own_buildings._rows().values())
        for c in (self.real, self.main):
            c.preplan.create({**body, "label": label})
        if drawn and "where" not in body:
            self.free.add(label)          # (in an outline an admin drew, on no county building: ours to key)
        if rng.random() < 0.3:
            self.add_document(label, lat, lon, body.get("where"), drawn)
        return f"point {label} {'where ' + body['where'] if 'where' in body else ''}"

    def add_document(self, label, lat, lon, where, drawn):
        """A document at the same spot: for an address, for the building there, or by the spot alone."""
        how = self.rng.choice(("building", "spot"))
        for c in (self.real, self.main):
            ctx = None if where else {"bldg_key": "", "addr_key": None, "label": "", "lat": lat, "lon": lon,
                                      "spot": how == "spot"}
            c.preplan_docs.upload({"kind": "floor_plan", "title": label, "where": where, "_ctx": ctx, "_may": "admin",
                                   "operator": "x"}, png())

    def documents(self, c, number, pin):
        lat, lon = (lat_of(number - number % 4), LON) if pin else (None, None)
        return {d["title"] for d in c.preplan_docs._at(key(number), lat, lon) if not d.get("at_address")}

    def targets(self):
        """Every building that can be changed, as the editor would name it."""
        own = self.real.own_buildings
        out = [{"id": r["id"], "version": r["version"]} for r in own._rows().values() if r["state"] == "live"]
        s = own.snap()
        for f in self.real.gis.features("buildings"):
            if not str(f["id"]).startswith("own-"):
                out.append({"ref": f"buildings/{f['id']}"})
        assert s is not None
        return out

    def geometry_of(self, t):
        if "ref" in t:
            return next(f["geometry"] for f in self.county if f"buildings/{f['id']}" == t["ref"])
        return self.real.own_buildings._rows()[t["id"]]["geometry"]

    def change(self):
        rng, own = self.rng, self.real.own_buildings
        op = rng.choice(("name", "shape", "address", "merge", "merge", "split", "split", "retire", "restore", "undo", "undo",
                         "decide", "decide", "add"))
        targets = self.targets()
        rows = own._rows()
        if op in ("name", "shape", "address", "retire") and targets:
            t = rng.choice(targets)
            if op == "retire":
                own.act("retire", t)
            elif op == "name":
                own.act("edit", {**t, "name": "Sample"})
            elif op == "address":
                self.extra += 2
                had = own.at({"ref": [t["ref"]]})["county"]["addresses"] if "ref" in t else \
                    own.one(t["id"])["building"]["addresses"]
                self.numbers.append(self.extra)
                own.act("edit", {**t, "addresses": [f"{self.extra} Example Ave", *had]})
            else:
                w, s, e, n = geometry_bbox(self.geometry_of(t))
                k = rng.choice((0.9, 1.15))
                own.act("edit", {**t, "geometry": square((s + n) / 2, (w + e) / 2, (n - s) / 2 * k, (e - w) / 2 * k)})
        elif op == "merge" and len(targets) > 1:
            first = rng.choice(targets)
            at = mid(self.geometry_of(first))
            near = sorted((t for t in targets if t != first and self.geometry_of(t)),
                          key=lambda t: abs(mid(self.geometry_of(t))[0] - at[0]))
            own.act("merge", {"sources": [first, *near[:rng.choice((1, 1, 2))]]})
        elif op == "split" and targets:
            t = rng.choice(targets)
            w, s, e, n = geometry_bbox(self.geometry_of(t))
            lat, lon, half = (s + n) / 2, (w + e) / 2, (n - s) / 2
            parts = [{"geometry": square(lat - half / 2, lon, half / 2 * .98, (e - w) / 2)},
                     {"geometry": square(lat + half / 2, lon, half / 2 * .98, (e - w) / 2)}]
            try:
                own.act("split", {"source": t, "parts": parts})
            except CadError as err:
                if not hasattr(err, "assign"):
                    raise
                for p in parts:
                    p["addresses"] = [a for a in err.assign if rng.random() < 0.6]
                for a in err.assign:
                    if not any(a in p["addresses"] for p in parts):
                        rng.choice(parts)["addresses"].append(a)
                own.act("split", {"source": t, "parts": parts})
        elif op == "restore":
            gone = [r for r in rows.values() if r["state"] == "retired"]
            if gone:
                r = rng.choice(gone)
                own.act("restore", {"id": r["id"], "version": r["version"]})
        elif op == "undo":
            can = [c for c in own.history({})["changes"] if c["can_undo"]]
            if can:
                own.act("undo", {"change": rng.choice(can[:3])["id"]})
        elif op == "decide":
            asked = own.listing("decision")["buildings"]
            if asked:
                b = rng.choice(asked)
                own.act("decide", {"id": b["id"], "version": b["version"], "take": rng.choice(("ours", "theirs"))})
        elif op == "add":
            lat = lat_of(100 + 4 * rng.randrange(LOTS)) + rng.uniform(-0.00012, 0.00012)
            own.act("add", {"geometry": square(lat, LON - 0.00013, 0.00002, 0.00003), "name": "New"})
        own.settle()
        return op

    # -- the rules ------------------------------------------------------------------------------------------------------

    def check_a(self):
        under = [b["geometry"] for r in self.real.own_buildings._rows().values() if r["state"] in STATES for b in r["base"]]
        shown = [f["geometry"] for f in self.real.gis.features("buildings")]
        for f in self.county:
            g = f["geometry"]
            assert g in shown or any(same_shape(g, b) for b in under), \
                f"A: county building {f['id']} at {mid(g)} is hidden; no admin put it under ours\n" + "\n".join(self.log)

    def shows(self, c, number, pin):
        lat, lon = (lat_of(number - number % 4), LON) if pin else (None, None)
        got = c.preplan.for_incident({"bldg_key": key(number), "lat": lat, "lon": lon}, "admin")
        return {p["label"] for p in got if not p.get("at_address")}

    def by_address(self, read, number, pin):
        """What the hub without our buildings has for the address by itself: no outline step."""
        with mock.patch.object(atbuilding, "outlines", lambda *a: {}):
            return read(self.main, number, pin)

    def check_d(self):
        rows = {r["label"]: r for r in self.main.store.q("SELECT * FROM preplan_points")}
        real = {r["label"]: r for r in self.real.store.q("SELECT * FROM preplan_points")}
        for number in self.numbers:
            for pin in (False, True):
                if pin and number >= 500:
                    continue
                lost = self.by_address(self.documents, number, pin) - self.documents(self.real, number, pin) - self.free
                assert not lost, f"D: a call at {number} (pin {pin}) lost the documents {sorted(lost)}\n" + "\n".join(self.log)
                missing = self.by_address(self.shows, number, pin) - self.shows(self.real, number, pin) - self.free
                assert not missing, (f"D: a call at {number} (pin {pin}) lost {sorted(missing)}; main: "
                                     f"{ {m: rows[m]['bldg_key'] for m in missing} } ours: "
                                     f"{ {m: (real[m]['bldg_key'], real[m]['lat']) for m in missing} }\n" + "\n".join(self.log))


@pytest.mark.parametrize("seed", list(seeds()))
def test_random_changes_hide_nothing(tmp_path, seed):
    town = Town(random.Random(seed), tmp_path)
    town.free = set()
    for _ in range(3):
        town.log.append(town.add_point())
    for step in range(STEPS):
        what = town.rng.random()
        try:
            town.log.append(town.add_point() if what < 0.35 else town.refresh() if what < 0.45 else town.change())
        except CadError as e:                         # (a change that may not be made is refused: fine)
            town.log.append(f"refused: {e}")
        town.real.own_buildings.settle()
        town.check_a()
        town.check_d()
    town.real.shutdown()
    town.main.shutdown()
