"""The app's base map file (#1709, sizeup/basemap.py): cut from a tiny invented PMTiles source on a local test server.
The box, the tiles and every name are made up."""
from __future__ import annotations

import gzip
import json
import random
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sizeup import basemap as bm

BOX = (10.000, 50.000, 10.060, 50.040)          # nowhere in particular
RUN = "20300106_000000_pt"


# -- an invented vector tile and source -----------------------------------------------------------------------

def varint(v: int) -> bytes:
    out = bytearray()
    while v > 0x7F:
        out.append(v & 0x7F | 0x80)
        v >>= 7
    return bytes(out + bytes([v]))


def field(number: int, body: bytes) -> bytes:
    return varint(number << 3 | 2) + varint(len(body)) + body


def layer(name: str, filler: str = "") -> bytes:
    # name (1), a feature (2), version (15, a varint): the writer must keep every byte of it
    return field(3, field(1, name.encode()) + field(2, filler.encode() or b"\x18\x01") + varint(15 << 3) + varint(2))


LAYERS = ("water", "transportation", "building", "housenumber", "poi", "place")


def tile(ident: int, names=LAYERS) -> bytes:
    return b"".join(layer(n, f"{n}-{ident}") for n in names)


def directory(entries) -> bytes:
    out = bytearray(varint(len(entries)))
    last = 0
    for e in entries:
        out += varint(e[0] - last)
        last = e[0]
    for col in (1, 2):
        for e in entries:
            out += varint(e[col])
    for e in entries:
        out += varint(e[3] + 1)
    return gzip.compress(bytes(out))


def make_source(box=BOX, *, leaf=7, missing=(), names=LAYERS, meta=None, tile_type=1) -> bytes:
    """A planet of just these tiles (and one far away), in leaf directories of `leaf` entries, tiles gzipped."""
    ids = [i for i in bm.box_tiles(box) if i not in missing]
    ids.append(ids[-1] + 5000)
    data, entries = bytearray(), []
    for i in ids:
        blob = gzip.compress(tile(i, names), mtime=0)
        entries.append((i, 1, len(blob), len(data)))
        data += blob + bytes(64)                                # (not back to back, as in a whole planet)
    leaves, root = bytearray(), []
    for at in range(0, len(entries), leaf):
        d = directory(entries[at:at + leaf])
        root.append((entries[at][0], 0, len(d), len(leaves)))
        leaves += d
    rootd = directory(root)
    metab = gzip.compress(json.dumps(meta if meta is not None else {
        "planetiler:osm:osmosisreplicationtime": "2030-01-05T00:00:00Z",
        "vector_layers": [{"id": n, "fields": {}} for n in names]}).encode())
    meta_at = 127 + len(rootd)
    leaf_at = meta_at + len(metab)
    data_at = leaf_at + len(leaves)
    header = struct.pack("<7sB11QBBBBBBiiiiBii", b"PMTiles", 3, 127, len(rootd), meta_at, len(metab), leaf_at,
                         len(leaves), data_at, len(data), len(ids), len(ids), len(ids), 1, 2, 2, tile_type, 0, 14,
                         -1800000000, -850000000, 1800000000, 850000000, 0, 0, 0)
    return header + rootd + metab + bytes(leaves) + bytes(data)


class Server:
    """The invented source, and its index. cut: that many range answers end early; short: they say less than asked;
    whole: a range is answered with the whole file."""

    def __init__(self, data: bytes):
        self.data, self.seen, self.cut, self.short, self.whole, self.status = data, [], 0, False, False, 0
        server = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):
                server.seen.append((self.path, self.headers.get("Range"), self.headers.get("User-Agent")))
                if self.path == "/planet":
                    return self.answer(200, json.dumps({"tiles": [f"https://x.example.org/planet/{RUN}/{{z}}.pbf"]}).encode())
                if server.status:
                    return self.answer(server.status, b"no")
                if server.whole:
                    return self.answer(200, server.data)
                first, last = (int(v) for v in self.headers["Range"][6:].split("-"))
                body = server.data[first:last + 1]
                said = {"Content-Range": f"bytes {first}-{first + len(body) - 1}/{len(server.data)}", "ETag": '"a"'}
                if server.short and first:
                    body = body[:-1]                        # (says one size, sends another)
                if server.cut and first:
                    server.cut -= 1
                    self.send_response(206)
                    for k, v in {**said, "Content-Length": str(len(body))}.items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(body[:len(body) // 2])
                    self.close_connection = True
                    return
                self.answer(206, body, said)

            def answer(self, status, body, headers=None):
                self.send_response(status)
                for k, v in {**(headers or {}), "Content-Length": str(len(body))}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server(make_source())
    yield s
    s.close()


def web():
    return bm.Web(rate=1e9, gap=0, retry_s=0)


def make(server, out, box=BOX, **kw):
    return bm.build(box, out, source=f"{server.url}/planet/{RUN}/tiles.pmtiles", web=web(), **kw)


def read_back(path):
    f = open(path, "rb")
    a = bm.Archive(bm._local(f))

    def get(ident):
        offset, length = a.find(ident)
        f.seek(a.data_at + offset)
        return gzip.decompress(f.read(length))
    return a, get, f


# -- tile ids and boxes ---------------------------------------------------------------------------------------

def test_tile_ids_are_pmtiles_own():
    assert [bm.tile_id(*t) for t in ((0, 0, 0), (1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0), (2, 0, 0))] == [0, 1, 2, 3, 4, 5]
    assert bm.tile_id(12, 3423, 1763) == 19078479          # the specification's own example
    assert sorted(bm.tile_id(3, x, y) for x in range(8) for y in range(8)) == list(range(21, 85))


def test_a_box_is_checked_and_never_repeated():
    assert bm.parse_box("10,50,10.06,50.04") == BOX
    for bad in ("", "10,50,11", "a,b,c,d", "11,50,10,51", "10,50,14,54", [1, 2], "10,50,nan,51"):
        with pytest.raises(ValueError) as e:
            bm.parse_box(bad)
        assert "10" not in str(e.value)


# -- the build ------------------------------------------------------------------------------------------------

def test_the_file_has_the_boxs_tiles_without_buildings_and_pois(server, tmp_path):
    out = tmp_path / "base.pmtiles"
    said = make(server, out, now=1_900_000_000)
    wanted = bm.box_tiles(BOX)
    assert said["tiles"] == len(wanted) and said["bytes"] == out.stat().st_size and said["date"] == "2030-01-05"
    a, get, f = read_back(out)
    with f:
        assert a.bounds == bm._e7(BOX) and (a.min_zoom, a.max_zoom, a.tile_type, a.tile_packing) == (0, 14, 1, 2)
        for i in wanted:
            # the other layers' bytes, untouched
            assert get(i) == b"".join(layer(n, f"{n}-{i}") for n in ("water", "transportation", "housenumber", "place"))
        assert a.find(wanted[-1] + 5000) is None
        meta = a.metadata()
    assert meta["attribution"] == "© OpenMapTiles © OpenStreetMap contributors" and meta["name"] == "base map"
    assert meta["source_date"] == "2030-01-05" and meta["built"] == 1_900_000_000
    assert [v["id"] for v in meta["vector_layers"]] == ["water", "transportation", "housenumber", "place"]
    info = bm.describe(out)
    assert info["bytes"] == said["bytes"] and info["version"] == info["sha256"][:16] and info["date"] == "2030-01-05"


def test_only_ranges_are_read_joined_and_under_a_name_that_says_nothing(server, tmp_path):
    said = make(server, tmp_path / "base.pmtiles")
    assert all(r for _, r, _ in server.seen) and {ua for _, _, ua in server.seen} == {"offline-basemap/1.0"}
    assert said["requests"] == len(server.seen) < said["tiles"]             # neighbours asked for as one
    assert said["fetched"] <= len(server.data) + bm.ROOT_BYTES


def test_the_index_says_which_run(server, tmp_path):
    bm.build(BOX, tmp_path / "f", web=web(), index_url=f"{server.url}/planet",
             planet_url=server.url + "/planet/{version}/tiles.pmtiles")
    assert server.seen[1][0] == f"/planet/{RUN}/tiles.pmtiles"


def test_a_cut_connection_is_asked_again(server, tmp_path):
    server.cut = 2
    assert make(server, tmp_path / "f")["tiles"] == len(bm.box_tiles(BOX))


@pytest.mark.parametrize("fault, why", [("cut", "wrong size"), ("short", "wrong size"), ("whole", "answered 200"),
                                        ("status", "answered 503"), ("limited", "answered 429")])
def test_a_source_that_goes_wrong_gives_no_file(server, tmp_path, fault, why):
    if fault == "cut":
        server.cut = 99
    elif fault in ("short", "whole"):
        setattr(server, fault, True)
    else:
        server.status = 503 if fault == "status" else 429
    out = tmp_path / "f"
    with pytest.raises(bm.BaseMapError, match=why):
        make(server, out)
    assert not out.exists()


def test_a_missing_tile_is_refused_without_saying_which(server, tmp_path):
    server.data = make_source(missing=(bm.box_tiles(BOX)[-3],))
    with pytest.raises(bm.BaseMapError, match="lacks a tile") as e:
        make(server, tmp_path / "f")
    assert not any(c.isdigit() for c in str(e.value)) and not (tmp_path / "f").exists()


def test_a_file_without_streets_or_too_big_or_much_smaller_is_refused(server, tmp_path, monkeypatch):
    good = tmp_path / "good"
    make(server, good)
    server.data = make_source(names=("water", "building"))
    with pytest.raises(bm.BaseMapError, match="layers"):
        make(server, tmp_path / "f")
    server.data = make_source()
    monkeypatch.setattr(bm, "MAX_FILE", 1000)
    with pytest.raises(bm.BaseMapError, match="bigger"):
        make(server, tmp_path / "f")
    monkeypatch.undo()
    monkeypatch.setattr(bm, "SHRINK", 2.0)
    with pytest.raises(bm.BaseMapError, match="smaller"):
        make(server, tmp_path / "f", previous=good)
    assert not (tmp_path / "f").exists()


def test_a_download_over_the_limit_stops(server, tmp_path, monkeypatch):
    monkeypatch.setattr(bm, "MAX_FETCH", 2000)
    with pytest.raises(bm.BaseMapError, match="more to download"):
        make(server, tmp_path / "f")


def test_not_vector_tiles_is_refused(server, tmp_path):
    server.data = make_source(tile_type=2)
    with pytest.raises(bm.BaseMapError, match="vector tiles"):
        make(server, tmp_path / "f")


def test_many_tiles_go_into_leaf_directories(tmp_path):
    out = tmp_path / "f"
    rng = random.Random(1)                                  # sizes that don't repeat: the directory can't squeeze them
    tiles = [(i * 2, rng.randbytes(rng.randrange(1, 40)) + i.to_bytes(4, "big")) for i in range(40000)]
    bm.write_pmtiles(out, tiles, {}, BOX)
    a, _, f = read_back(out)
    with f:
        assert a.leaf_len and 127 + a.root_len <= bm.ROOT_BYTES
        offset, length = a.find(77000)
        f.seek(a.data_at + offset)
        assert f.read(length) == dict(tiles)[77000] and a.find(77001) is None


def test_the_same_tile_twice_is_stored_once(tmp_path):
    out = tmp_path / "f"
    blob = gzip.compress(tile(1), mtime=0)
    bm.write_pmtiles(out, [(5, blob), (6, blob), (9, blob)], {}, BOX)
    a, _, f = read_back(out)
    with f:
        assert a.data_len == len(blob) and a.find(6) == a.find(9) == (0, len(blob)) and a.find(7) is None


# -- the command and its process ------------------------------------------------------------------------------

def test_the_command_in_its_own_process(server, tmp_path, monkeypatch):
    monkeypatch.setenv("SIZEUP_ALERT_TOPIC", "secret")
    said = bm.build_in_child(BOX, tmp_path / "f", None, timeout=60, source=f"{server.url}/planet/{RUN}/tiles.pmtiles")
    assert said["tiles"] == len(bm.box_tiles(BOX)) and bm.describe(tmp_path / "f")["bounds"] == bm._e7(BOX)


def test_the_commands_failure_names_no_box(server, tmp_path, capsys):
    server.status = 404
    assert bm.main(["--out", str(tmp_path / "f"), "--box", "10,50,10.06,50.04",
                    "--source", f"{server.url}/x.pmtiles"]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "the source answered 404"}
    assert bm.main(["--out", str(tmp_path / "f"), "--box", "10,50,99,50"]) == 1
    assert "99" not in capsys.readouterr().out


# -- the hub's copy -------------------------------------------------------------------------------------------

def hub_map(server, tmp_path, box=BOX, **kw):
    def builder(b, out, previous):
        return make(server, out, box=b, previous=previous)
    return bm.BaseMap(tmp_path / "state" / "basemap" / "base.pmtiles", box, builder=builder, **kw)


def test_the_hub_makes_it_keeps_it_on_failure_and_knows_a_changed_box(server, tmp_path):
    m = hub_map(server, tmp_path, clock=lambda: 1000.0)
    assert m.info() is None and m.row()["at"] is None
    assert m.refresh()
    info, row = m.info(), m.row()
    assert row["at"] == info["built"] and row["bytes"] == info["bytes"] and row["note"] == "data of 2030-01-05"
    server.status = 500
    assert not m.refresh()
    assert m.info() == info and m.row()["error"] == "the source answered 500"
    assert m.row()["retry_at"] == 1000.0 + bm.FAILED_S
    assert [p.name for p in m.path.parent.iterdir()] == ["base.pmtiles"]
    other = hub_map(server, tmp_path, box=(10.0, 50.0, 10.02, 50.02))     # the box changed: due at once ...
    assert other.row()["at"] is None and other.info() == info              # ... and the old file still served


def test_not_the_leader_and_not_configured(server, tmp_path):
    m = hub_map(server, tmp_path, may_write=lambda: False)
    assert not m.refresh() and m.info() is None and "leader" in m.status["error"]
    assert hub_map(server, tmp_path, box=None).row()["on"] is False
    server.seen.clear()
    assert not hub_map(server, tmp_path, enabled=False).refresh() and not server.seen


def test_the_registry_runs_it_monthly_and_a_restart_fetches_nothing(server, tmp_path):
    from sizeup.datasources import DataSources, base_map_source
    now = [2_000_000_000.0]
    server_map = hub_map(server, tmp_path, clock=lambda: now[0])

    def registry(m):
        ds = DataSources(log=lambda s: None, clock=lambda: now[0], rng=lambda: 0.0)
        ds.register(base_map_source(m))
        return ds
    assert registry(server_map).due() == ["base_map"]
    assert registry(server_map).tick() == 1
    built = server_map.info()["built"]
    now[0] = built + 60
    server.seen.clear()
    again = registry(hub_map(server, tmp_path))
    assert again.due() == [] and not server.seen
    assert again.next_due("base_map") >= built + 30 * 86400


def test_the_copy_kept_in_s3_is_this_file():
    from sizeup import cachesync
    assert cachesync.gap_for("basemap/base.pmtiles") == 0.0 and "basemap" in cachesync.DIRS
    assert cachesync.gap_for("basemap/base.new") is None


# -- the setting ----------------------------------------------------------------------------------------------

def test_the_box_comes_from_the_file_or_the_environment_and_a_bad_one_costs_only_itself(monkeypatch):
    from sizeup.config import ConfigError, _mobile_with_env
    on = {"mobile": {"enabled": True, "features": ["auth", "map_base"], "map_box": [10, 50, 10.06, 50.04]}}
    assert _mobile_with_env(on, "hub", False)["mobile_map_box"] == BOX
    monkeypatch.setenv("SIZEUP_MAP_BOX", "10,50,10.02,50.02")
    assert _mobile_with_env(on, "hub", False)["mobile_map_box"] == (10, 50, 10.02, 50.02)
    monkeypatch.setenv("SIZEUP_MOBILE_FEATURES", "auth,map_base")
    assert _mobile_with_env(on, "hub", False)["mobile_map_box"] == (10, 50, 10.02, 50.02)
    monkeypatch.setenv("SIZEUP_MAP_BOX", "77.5,oops")
    got = _mobile_with_env(on, "hub", False)
    assert got["mobile_enabled"] and got["mobile_map_box"] == BOX and "77.5" not in got["mobile_note"]
    monkeypatch.delenv("SIZEUP_MAP_BOX")
    with pytest.raises(ConfigError, match="needs"):
        _mobile_with_env({"mobile": {"features": ["map_base"]}}, "all", False)
