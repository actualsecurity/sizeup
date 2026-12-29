"""The county GIS layers' cache files at a hub's start: read while the hub stands by, in bites that let the other threads
in, and used after the takeover only while each file is the same.

Synthetic only: made-up layers' features, names and places."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from sizeup import app as app_mod
from sizeup import gis as gis_mod
from sizeup.cad import footprints
from sizeup.gis import Gis
from tests import test_handover_overlap as overlap
from tests.test_cloud import hub_cfg, station_cfg
from tests.test_gis import BY_KEY

LAYERS = tuple(BY_KEY[k] for k in ("hydrants", "parcels", "buildings"))
NAMES = [l.key for l in LAYERS]
AT = 1_700_000_000.0


@pytest.fixture(autouse=True)
def no_warm_left():
    app_mod._WARM.clear()
    yield
    app_mod._WARM.clear()


def feature(i: int, kind: str, name: str = "Example") -> dict:
    x, y = -73.6 + i * 1e-4, 41.0
    g = {"type": "Point", "coordinates": [x, y]} if kind == "point" else {
        "type": "Polygon", "coordinates": [[[x, y], [x + 5e-5, y], [x + 5e-5, y + 5e-5], [x, y + 5e-5], [x, y]]]}
    return {"type": "Feature", "properties": {"NAME": f"{name} {i}"}, "geometry": g, "id": i}


def save(cfg, layer, n: int = 5, name: str = "Example", **meta) -> Path:
    """The layer's cache file as Gis._save writes it."""
    g = Gis.from_config(cfg, load=False)
    p = g._path(layer.key)
    g._write(p, {"type": "FeatureCollection", "features": [feature(i, layer.kind, name) for i in range(n)],
                 "sizeup": {"at": AT, "signature": g._signature(layer), "kind": layer.kind, **meta}})
    return p


def hub(tmp_path, **kw):
    return hub_cfg(tmp_path, gis_layers=LAYERS, **kw)


def warmed(cfg, stop=lambda: False) -> tuple[Gis, str]:
    prov = app_mod.make_providers(cfg, None)
    app_mod._WARM.update({"_for": app_mod._warm_for(cfg), "providers": prov})
    return prov["gis"], app_mod.warm_layers(cfg, stop)


@pytest.fixture
def reads(monkeypatch):
    """The names of the layers' files read, in order."""
    got: list[str] = []
    real = Path.read_text

    def read_text(self, *a, **k):
        if self.suffix == ".geojson" and self.stem in NAMES:
            got.append(self.stem)
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)
    return got


def names(g: Gis, key: str) -> list[str]:
    return [f["properties"]["NAME"] for f in g.data[key]]


# -- the hub, as its supervisor starts it ----------------------------------------------------------------------------


def test_after_the_takeover_no_map_cache_is_read_and_no_footprint_indexed(tmp_path, monkeypatch, capsys, reads):
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l)
    monkeypatch.setattr(overlap, "hub_cfg", lambda tp, **kw: hub_cfg(tp, **{**kw, "gis_layers": LAYERS}))
    start_layers = app_mod.App.start_layers
    monkeypatch.setenv("SIZEUP_WARM_LAYERS", "1")
    frozen: list[tuple[int, bool]] = []            # (layers read by then, the takeover begun)
    cfg, gate, th, _result, servers, made = overlap._gated(
        tmp_path, monkeypatch, freeze=lambda: frozen.append((len(reads), (tmp_path / "run" / "app-gate").exists())))
    monkeypatch.setattr(app_mod.App, "start_layers", start_layers)
    monkeypatch.setattr(app_mod.App, "_start_providers", lambda self: None)        # no network
    out: list[str] = []

    def said(text: str) -> bool:
        out.append(capsys.readouterr().out)
        return text in "".join(out)
    try:
        assert overlap.soon(lambda: said("warm-up: street twins"), 60)
        assert overlap.soon(lambda: sorted(reads) == sorted(NAMES), 20), "not read while standing by"
        assert overlap.soon(lambda: said("warm-up: map layers: 3 ready in "), 20)
        # what was read is out of the collector's sight before the takeover: no full pass over it in the middle of one
        assert overlap.soon(lambda: frozen == [(3, False)], 20), frozen

        def again(*a, **k):
            raise AssertionError("indexed again")
        monkeypatch.setattr(footprints, "index_layer", again)
        gate.write_text("init\n")
        assert overlap.soon(lambda: overlap._answer(gate) == "ok", 30)
        gate.write_text("run\n")
        assert made.wait(60)
        app = servers[0][0]
        assert app.layers_ready.wait(30)
        assert sorted(reads) == sorted(NAMES)                      # once each: none after the takeover
        assert [app.gis.status[k]["n"] for k in NAMES] == [5, 5, 5]
        assert [len(app.cad.footprints._grid(k)[1]) for k in ("buildings", "parcels")] == [5, 5]
        assert not any(l["loading"] for l in app.gis.public()["layers"])
    finally:
        if not gate.exists():
            gate.write_text("run\n")
            made.wait(60)
        for _app, s in servers:
            s.shutdown()
        th.join(20)


def test_the_standby_reads_no_map_cache_unless_told_to(tmp_path, monkeypatch, reads):
    """2026-12-28: reading them ahead doubled the hub's takeover (its check of the databases waited for the disk)."""
    monkeypatch.delenv("SIZEUP_WARM_LAYERS", raising=False)
    monkeypatch.setattr(overlap, "hub_cfg", lambda tp, **kw: hub_cfg(tp, **{**kw, "gis_layers": LAYERS}))
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l)
    waiting, wait_gate = threading.Event(), app_mod._wait_gate

    def wait(*a, **k):
        waiting.set()
        return wait_gate(*a, **k)
    monkeypatch.setattr(app_mod, "_wait_gate", wait)
    frozen: list[int] = []
    cfg, gate, th, _result, servers, made = overlap._gated(tmp_path, monkeypatch, freeze=lambda: frozen.append(1))
    try:
        assert waiting.wait(60)                                   # warm, and waiting for the takeover
        assert reads == [] and frozen == []
    finally:
        gate.write_text("run\n")
        made.wait(60)
        for _app, s in servers:
            s.shutdown()
        th.join(20)


def test_until_the_takeover_a_layer_read_ahead_says_loading(tmp_path):
    cfg = hub(tmp_path)
    save(cfg, BY_KEY["hydrants"])
    g, said = warmed(cfg)
    assert said.startswith("1 ready in ")
    assert all(l["loading"] for l in g.public()["layers"]) and g.get("/api/cad/gis/hydrants", "")[0] == 503
    g.load_cache()
    assert g.get("/api/cad/gis/hydrants", "")[0] == 200 and g._ahead == {}


@pytest.mark.parametrize("ahead", [False, True])
def test_read_ahead_or_not_the_layers_are_the_same(tmp_path, ahead):
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l, n=700, edit=5, edit_max=7, skipped=[3], full_at=AT - 9)
    g = warmed(cfg)[0] if ahead else app_mod.make_providers(cfg, None)["gis"]
    g.load_cache()
    want = Gis.from_config(cfg)                                    # read whole, at once
    assert g.data == want.data and g._boxes == want._boxes and g.status == want.status and g.meta == want.meta
    assert g.meta["parcels"]["skipped"] == [3] and set(g.indexed) == {"buildings", "parcels"}


# -- cut short, or the files not the same ------------------------------------------------------------------------------


def test_a_takeover_keeps_what_was_read_and_the_app_reads_the_rest(tmp_path, reads):
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l)
    g, said = warmed(cfg, lambda: "buildings" in reads)               # the takeover comes during the last
    assert said.startswith("cut short by the takeover")
    assert reads == NAMES and set(g._ahead) == {"hydrants", "parcels"}
    g.load_cache()
    assert reads == NAMES + ["buildings"] and [g.status[k]["n"] for k in NAMES] == [5, 5, 5]


def test_a_file_changed_meanwhile_is_read_again(tmp_path, reads):
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l)
    g, _ = warmed(cfg)
    p = save(cfg, BY_KEY["buildings"], name="Another")
    os.utime(p, ns=(1, 1))                                            # (the same size: known by its time and inode)
    g.load_cache()
    assert reads == NAMES + ["buildings"]
    assert names(g, "buildings")[0] == "Another 0" and names(g, "parcels")[0] == "Example 0"
    assert g.indexed["buildings"][0] is g.data["buildings"]


@pytest.mark.parametrize("text", ['{"type":"FeatureCollection","features":[', "[]", ""])
def test_a_file_broken_meanwhile_or_from_the_first_is_only_that_layers_trouble(tmp_path, text):
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l)
    save(cfg, BY_KEY["hydrants"]).write_text(text)                    # broken when the standby reads it
    g, said = warmed(cfg)
    assert said.startswith("2 ready in ")
    save(cfg, BY_KEY["parcels"]).write_text(text)                     # ... and by the takeover
    g.load_cache()
    assert [g.status[k]["n"] for k in NAMES] == [0, 0, 5]
    assert g.cache_loaded and g.status["parcels"]["at"] is None        # fetched afresh, at once


def test_a_file_gone_or_another_configs_is_not_used(tmp_path):
    cfg = hub(tmp_path)
    for l in LAYERS:
        save(cfg, l, **({"signature": "another"} if l.key == "parcels" else {}))
    g, said = warmed(cfg)
    assert said.startswith("2 ready in ")
    g._path("hydrants").unlink()
    g.load_cache()
    assert [g.status[k]["n"] for k in NAMES] == [0, 0, 5]


def test_an_index_that_fails_never_costs_the_layer(tmp_path):
    cfg = hub(tmp_path)
    save(cfg, BY_KEY["buildings"])
    g = app_mod.make_providers(cfg, None)["gis"]

    def broken(*a):
        raise ValueError
    g.indexers = {"buildings": broken}
    g.load_cache()
    assert g.status["buildings"]["n"] == 5 and g.indexed == {}


# -- no standby, and the other roles ---------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["hub", ""])
def test_without_a_standby_the_app_reads_and_indexes_them_behind_the_first_state(tmp_path, monkeypatch, reads, role):
    cfg = hub(tmp_path, cloud_role=role)
    for l in LAYERS:
        save(cfg, l)
    entered, go = threading.Event(), threading.Event()
    real = gis_mod.Gis._load

    def held(self):
        entered.set()
        assert go.wait(60)
        real(self)
    monkeypatch.setattr(gis_mod.Gis, "_load", held)
    monkeypatch.setattr(app_mod.App, "_start_providers", lambda self: None)
    app = app_mod.make_app(cfg)
    try:
        app.start_layers()
        assert entered.wait(30)
        assert app.cad.state()["incidents"] == [] and app.loading() == ["map layers"] and reads == []
        go.set()
        assert app.layers_ready.wait(30)
        assert reads == NAMES and [app.gis.status[k]["n"] for k in NAMES] == [5, 5, 5]
        assert len(app.cad.footprints._grid("buildings")[1]) == 5
        app._layers_thread.join(30)                            # its last step starts the providers: while they are patched out
        assert not app._layers_thread.is_alive()
    finally:
        go.set()
        app.stop()


def test_a_stop_after_the_reading_starts_no_provider(tmp_path, monkeypatch):
    """Stopped between "the caches are read" and the providers' start: they must not start on a stopped app."""
    app = app_mod.make_app(hub(tmp_path))
    started = []
    monkeypatch.setattr(app, "_start_providers", lambda: started.append(1))
    monkeypatch.setattr(app.cad.settings, "warm", lambda stopping: None)
    monkeypatch.setattr(app.cad.footprints, "warm", app.stop_layers)
    real = threading.Thread

    class Inline(real):                                        # the footprints' thread, started in that gap: runs there
        def start(self):
            self.run() if self.name == "footprints-warm" else super().start()
    monkeypatch.setattr(app_mod.threading, "Thread", Inline)
    try:
        app._layers_on = True
        app._load_layers()
        assert app.layers_ready.is_set() and started == []
    finally:
        app.stop()


def test_a_station_reads_no_layers(tmp_path, reads):
    cfg = station_cfg(tmp_path, "", cad_db=str(tmp_path / "st" / "cad.sqlite"), gis_layers=LAYERS)
    save(cfg, BY_KEY["hydrants"])
    assert app_mod.warm_layers(cfg) == "nothing (no layers)"
    app = app_mod.make_app(cfg)
    try:
        assert reads == [] and app.gis.data["hydrants"] == [] and app._layers_thread is None
    finally:
        app.stop()


# -- in bites ----------------------------------------------------------------------------------------------------------


def test_a_big_layer_is_never_parsed_in_one_go(tmp_path, monkeypatch):
    """json.loads lets no other thread run until it returns."""
    cfg = hub(tmp_path)
    p = save(cfg, BY_KEY["buildings"], n=9000)
    size, sizes, real = p.stat().st_size, [], json.loads

    def loads(s, *a, **k):
        sizes.append(len(s))
        return real(s, *a, **k)
    g = Gis.from_config(cfg, load=False)
    monkeypatch.setattr(gis_mod.json, "loads", loads)
    g.load_cache()
    assert g.status["buildings"]["n"] == 9000 and size > 1_000_000
    assert max(sizes) < 300_000


@pytest.mark.parametrize("bite", [1, 100, 10**9])
@pytest.mark.parametrize("n", [0, 1, 40])
def test_the_bites_make_the_same_document(monkeypatch, bite, n):
    monkeypatch.setattr(gis_mod, "BITE", bite)
    odd = ['],"sizeup":{', ',{"type":"Feature",', "caf\u00e9 \\ \"", "]}", ""]
    feats = [feature(i, "polygon", odd[i % len(odd)]) for i in range(n)]
    for f in feats[::7]:                                            # a feature within one: parsed whole, never torn
        f["properties"]["nested"] = [1, {"type": "Feature", "a": [{"b": 1}]}]
    doc = {"type": "FeatureCollection", "features": feats, "sizeup": {"at": AT, "skipped": [1, 2], "name": odd[0]}}
    text = json.dumps(doc, separators=(",", ":"))
    assert gis_mod.read_cache(text, lambda: None) == doc
    assert gis_mod.read_cache(json.dumps(doc, indent=1), lambda: None) == doc      # not as we write it: whole
    for torn in (text[:-1], text[:len(text) // 2], text.replace("[", "[,", 1)):
        with pytest.raises(ValueError):
            gis_mod.read_cache(torn, lambda: None)
