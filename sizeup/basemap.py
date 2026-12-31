"""The app's own base map (#1709, docs/mobile-api.md section 5.7): one PMTiles file in the OpenMapTiles schema, cut
from OpenFreeMap's weekly planet PMTiles for one box, zoom 0 to 14, without the `building` and `poi` layers. The hub
serves it (sizeup/api/v1/basemap.py); the phone keeps it and draws it with no signal.

THE BOX IS PRIVATE (it says where the hub's users are): [mobile] map_box, on the hub env SIZEUP_MAP_BOX. It is never
logged, and no message here carries it, a tile's coordinates or a byte offset.

The source is read by HTTP ranges (standard library only): its header and root directory, the leaf directories the
box's tiles are in, then those tiles. One connection, paced (RATE), and within OpenFreeMap's limits for offline
downloads (https://openfreemap.org/tos/: at most 3,000 tiles and 50 MB, a User-Agent of our app's own that names
nobody). Data (c) OpenStreetMap contributors (ODbL), schema (c) OpenMapTiles (CC-BY): CREDIT goes with the file.

On the hub: Settings > Data sources' "base_map" row (sizeup/datasources.py), monthly in the quiet hours, only while
the app's `map_base` feature is on; due at once when there is no file or the box or format changed. The build runs in
a process of its own (nice, its memory and CPU limited, at most TOTAL_S). What it writes is read back and checked
before it replaces the file in use; a failure keeps that file. sizeup/cachesync.py keeps a copy in S3.

    python -m sizeup.basemap --out FILE [--box W,S,E,N] [--source URL.pmtiles]
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import http.client
import json
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import zlib
from bisect import bisect_right
from pathlib import Path
from typing import Callable

USER_AGENT = "offline-basemap/1.0"          # this app's own, and naming nobody
INDEX_URL = "https://tiles.openfreemap.org/planet"                  # TileJSON: names the run now served
PLANET_URL = "https://btrfs.openfreemap.com/areas/planet/{version}/tiles.pmtiles"
SOURCE, LINK = "OpenFreeMap", "https://openfreemap.org/"
CREDIT = "© OpenMapTiles © OpenStreetMap contributors"
CACHE_NAME = "basemap/base.pmtiles"         # in the state dir (sizeup/cachesync.py FILES)
BOX_ENV = "SIZEUP_MAP_BOX"
FORMAT = 1                                  # raise it when what is written changes: the file is built again
MAX_ZOOM = 14
DROP = frozenset({"building", "poi"})
REQUIRED = frozenset({"transportation"})    # a file without streets is a bad one

MAX_TILES = 3000                            # OpenFreeMap's limit for an offline download, and ...
MAX_FETCH = 50 * 1000 * 1000                # ... its bytes
MAX_FILE = 20 * 1000 * 1000                 # expected about 4.5 MB
SHRINK = 0.6                                # a new file for the same box smaller than this share of the old: refused
MAX_REQUESTS = 600
RATE = 2_000_000                            # bytes a second, on average
GAP_S = 0.1                                 # at least this from one request to the next
TRIES = 3
RETRY_S = 2.0
SOCKET_S = 30.0
FETCH_S = 420.0                             # every request together
TOTAL_S = 600.0                             # the build's process
CPU_S = 240
MEMORY_MB = 512
JOIN_GAP, JOIN_MAX = 32 * 1024, 1024 * 1024  # tiles this close in the source are one request, at most this big
ROOT_BYTES = 16384                          # header and root directory are within these (PMTiles v3)
MAX_PART = 4 * 1024 * 1024                  # a leaf directory, the metadata, a tile: as stored
MAX_OPEN = 16 * 1024 * 1024                 # ... and unpacked
FAILED_S = 86400.0                          # after a file that was refused, the source is left alone this long

HEADER = struct.Struct("<7sB11QBBBBBBiiiiBii")        # 127 bytes
NONE, GZIP, MVT = 1, 2, 1


class BaseMapError(Exception):
    """Why there is no new file. Its text is logged: never a box, a tile's coordinates or an offset in it."""


# -- the box and its tiles ----------------------------------------------------------------------------------------

def parse_box(value) -> tuple[float, float, float, float]:
    """(west, south, east, north) from "w,s,e,n" or a list; ValueError, which never repeats the value."""
    try:
        parts = value.split(",") if isinstance(value, str) else list(value)
        w, s, e, n = (float(x) for x in parts)
    except (TypeError, ValueError):
        raise ValueError("a box: west, south, east, north in degrees") from None
    if not (-180 <= w < e <= 180 and -85 <= s < n <= 85):
        raise ValueError("a box: west < east and south < north")
    if len(box_tiles((w, s, e, n))) > MAX_TILES:
        raise ValueError(f"a box of at most {MAX_TILES} tiles to zoom {MAX_ZOOM} (about half a degree a side)")
    return w, s, e, n


def _column(lon: float, z: int) -> int:
    return min((1 << z) - 1, max(0, int((lon + 180.0) / 360.0 * (1 << z))))


def _row(lat: float, z: int) -> int:
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * (1 << z)
    return min((1 << z) - 1, max(0, int(y)))


def tile_id(z: int, x: int, y: int) -> int:
    """PMTiles' id: the tiles of the zooms before, then the place along this zoom's Hilbert curve."""
    out, s = ((1 << (2 * z)) - 1) // 3, (1 << z) >> 1
    while s:
        rx, ry = x & s, y & s
        out += ((3 * rx) ^ ry) * s
        if not ry:
            if rx:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        s >>= 1
    return out


def box_tiles(box) -> list[int]:
    """The ids of every tile of zoom 0..MAX_ZOOM the box touches, in order. Stops counting once over MAX_TILES."""
    w, s, e, n = box
    out: list[int] = []
    for z in range(MAX_ZOOM + 1):
        xs, ys = range(_column(w, z), _column(e, z) + 1), range(_row(n, z), _row(s, z) + 1)
        if len(out) + len(xs) * len(ys) > MAX_TILES:
            return out + [-1] * (MAX_TILES + 1 - len(out))
        out += [tile_id(z, x, y) for x in xs for y in ys]
    return sorted(out)


def _e7(box) -> tuple[int, int, int, int]:
    return tuple(round(v * 1e7) for v in box)


# -- PMTiles v3 ---------------------------------------------------------------------------------------------------

def _unpack(data: bytes, compression: int, limit: int = MAX_OPEN) -> bytes:
    if compression == NONE:
        out = data
    elif compression == GZIP:
        d = zlib.decompressobj(31)
        try:
            out = d.decompress(data, limit + 1)
        except zlib.error:
            raise BaseMapError("a part of the file does not unpack") from None
        if len(out) <= limit and not d.eof:
            raise BaseMapError("a part of the file is cut short")
    else:
        raise BaseMapError("a compression this can't read")
    if len(out) > limit:
        raise BaseMapError("a part of the file is too big")
    return out


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if at >= len(data) or shift > 63:
            raise BaseMapError("a broken number in the file")
        b = data[at]
        at += 1
        value |= (b & 0x7F) << shift
        if not b & 0x80:
            return value, at
        shift += 7


def _put_varint(out: bytearray, value: int) -> None:
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)


def read_directory(data: bytes) -> tuple[list, list]:
    """(the entries' tile ids, [(tile id, run length, length, offset)]) of an unpacked directory."""
    n, at = _varint(data, 0)
    if n > len(data):
        raise BaseMapError("a broken directory")
    cols = []
    for _ in range(4):
        col = []
        for _ in range(n):
            v, at = _varint(data, at)
            col.append(v)
        cols.append(col)
    deltas, runs, lengths, offsets = cols
    ids, entries, ident = [], [], 0
    for i in range(n):
        ident += deltas[i]
        if offsets[i] == 0 and not entries:
            raise BaseMapError("a broken directory")
        offset = entries[-1][3] + entries[-1][2] if offsets[i] == 0 else offsets[i] - 1
        ids.append(ident)
        entries.append((ident, runs[i], lengths[i], offset))
    return ids, entries


def write_directory(entries: list) -> bytes:
    out = bytearray()
    _put_varint(out, len(entries))
    last = 0
    for e in entries:
        _put_varint(out, e[0] - last)
        last = e[0]
    for col in (1, 2):
        for e in entries:
            _put_varint(out, e[col])
    for i, e in enumerate(entries):
        follows = i and e[3] == entries[i - 1][3] + entries[i - 1][2]
        _put_varint(out, 0 if follows else e[3] + 1)
    return gzip.compress(bytes(out), 9, mtime=0)


class Archive:
    """A PMTiles v3 file read through read(offset, length): the source over HTTP, or a file here."""

    def __init__(self, read: Callable[[int, int], bytes]):
        self.read = read
        first = read(0, ROOT_BYTES)
        if len(first) < HEADER.size:
            raise BaseMapError("not a PMTiles file")
        (magic, version, self.root_at, self.root_len, self.meta_at, self.meta_len, self.leaf_at, self.leaf_len,
         self.data_at, self.data_len, _, _, _, _, self.packing, self.tile_packing, self.tile_type, self.min_zoom,
         self.max_zoom, *bounds, _, _, _) = HEADER.unpack_from(first)
        self.bounds = tuple(bounds)                    # west, south, east, north, in 1e-7 degrees
        if magic != b"PMTiles" or version != 3:
            raise BaseMapError("not a PMTiles version 3 file")
        if self.root_at + self.root_len > len(first):
            raise BaseMapError("a root directory out of place")
        self.root = read_directory(_unpack(first[self.root_at:self.root_at + self.root_len], self.packing))
        self._leaves: dict = {}

    def metadata(self) -> dict:
        if not 0 < self.meta_len <= MAX_PART:
            raise BaseMapError("metadata of a wrong size")
        try:
            out = json.loads(_unpack(self.read(self.meta_at, self.meta_len), self.packing))
        except ValueError:
            raise BaseMapError("metadata that is not JSON") from None
        if not isinstance(out, dict):
            raise BaseMapError("metadata that is not JSON")
        return out

    def find(self, ident: int) -> tuple[int, int] | None:
        """(offset in the tile data, length) of a tile; None: the file hasn't it."""
        ids, entries = self.root
        for _ in range(4):
            i = bisect_right(ids, ident) - 1
            if i < 0:
                return None
            first, run, length, offset = entries[i]
            if run:
                if ident >= first + run:
                    return None
                if not 0 < length <= MAX_PART or offset + length > self.data_len:
                    raise BaseMapError("a tile of a wrong size")
                return offset, length
            if offset not in self._leaves:
                if not 0 < length <= MAX_PART or offset + length > self.leaf_len:
                    raise BaseMapError("a directory of a wrong size")
                self._leaves[offset] = read_directory(_unpack(self.read(self.leaf_at + offset, length), self.packing))
            ids, entries = self._leaves[offset]
        raise BaseMapError("directories nested too deep")


def write_pmtiles(path: Path, tiles: list, metadata: dict, box) -> None:
    """tiles: [(tile id, gzipped bytes)] in id order. The same bytes are stored once."""
    data, seen, entries = bytearray(), {}, []
    for ident, blob in tiles:
        at = seen.get(blob)
        if at is None:
            at = seen[blob] = len(data)
            data += blob
        last = entries[-1] if entries else None
        if last and last[3] == at and last[0] + last[1] == ident:
            entries[-1] = (last[0], last[1] + 1, last[2], at)
        else:
            entries.append((ident, 1, len(blob), at))
    root, leaves, size = write_directory(entries), bytearray(), 1024
    while HEADER.size + len(root) > ROOT_BYTES:                 # too many for the root: leaf directories
        top, leaves = [], bytearray()
        for i in range(0, len(entries), size):
            leaf = write_directory(entries[i:i + size])
            top.append((entries[i][0], 0, len(leaf), len(leaves)))
            leaves += leaf
        root, size = write_directory(top), size * 2
    meta = gzip.compress(json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode(), 9, mtime=0)
    meta_at = HEADER.size + len(root)
    leaf_at = meta_at + len(meta)
    data_at = leaf_at + len(leaves)
    w, s, e, n = _e7(box)
    header = HEADER.pack(b"PMTiles", 3, HEADER.size, len(root), meta_at, len(meta), leaf_at, len(leaves), data_at,
                         len(data), len(tiles), len(entries), len(seen), 0, GZIP, GZIP, MVT, 0, MAX_ZOOM,
                         w, s, e, n, 12, (w + e) // 2, (s + n) // 2)
    with open(path, "wb") as f:
        for part in (header, root, meta, leaves, data):
            f.write(part)


# -- a vector tile's layers ---------------------------------------------------------------------------------------

def _fields(data: bytes):
    """(field number, wire type, start, value's start, end) of each field of a protobuf message."""
    at = 0
    while at < len(data):
        start = at
        key, at = _varint(data, at)
        wire, value = key & 7, at
        if wire == 0:
            _, at = _varint(data, at)
        elif wire == 2:
            size, value = _varint(data, at)
            at = value + size
        elif wire in (1, 5):
            at += 8 if wire == 1 else 4
        else:
            raise BaseMapError("a tile that is not a vector tile")
        if at > len(data):
            raise BaseMapError("a tile cut short")
        yield key >> 3, wire, start, value, at


def layers_of(tile: bytes):
    """(name, the layer's bytes as they are in the tile: its tag and all), None as the name of anything else."""
    for number, wire, start, value, end in _fields(tile):
        name = None
        if number == 3 and wire == 2:
            body = tile[value:end]
            name = next((body[v:e].decode("utf-8", "replace") for n, w, _, v, e in _fields(body) if n == 1 and w == 2),
                        "")
        yield name, tile[start:end]


def without_layers(tile: bytes, drop=DROP) -> bytes:
    return b"".join(raw for name, raw in layers_of(tile) if name not in drop)


# -- the source over HTTP -----------------------------------------------------------------------------------------

class Web:
    """GETs on one kept connection a host, paced, counted and bounded; a cut one is asked again."""

    def __init__(self, rate: float = RATE, gap: float = GAP_S, retry_s: float = RETRY_S, sleep=time.sleep,
                 clock=time.monotonic):
        self.rate, self.gap, self.retry_s, self.sleep, self.clock = rate, gap, retry_s, sleep, clock
        self.requests = self.bytes = 0
        self._conns: dict = {}
        self._deadline = clock() + FETCH_S
        self._etags: dict = {}

    def close(self) -> None:
        for c in self._conns.values():
            c.close()
        self._conns.clear()

    def _conn(self, url):
        key = (url.scheme, url.netloc)
        if key not in self._conns:
            if url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost")):
                raise BaseMapError("the source is not https")
            kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
            self._conns[key] = kind(url.netloc, timeout=SOCKET_S)
        return self._conns[key]

    def _once(self, address: str, headers: dict, want: int) -> tuple[int, object, bytes]:
        url = urllib.parse.urlsplit(address)
        self.requests += 1
        if self.requests > MAX_REQUESTS:
            raise BaseMapError("too many requests")
        conn = self._conn(url)
        try:
            conn.request("GET", url.path + (f"?{url.query}" if url.query else ""),
                         headers={"User-Agent": USER_AGENT, **headers})
            r = conn.getresponse()
            if r.status not in (200, 206) or (r.status == 200 and "Range" in headers):
                conn.close()                       # (a 200 to a range is the whole planet: never read)
                return r.status, r.headers, b""
            body = r.read(want + 1)
            # (cut short, or more than was asked: the connection is no use for the next one)
            if str(len(body)) != r.headers.get("Content-Length") or r.will_close:
                conn.close()
            return r.status, r.headers, body
        except (OSError, http.client.HTTPException):
            conn.close()
            raise

    def _get(self, address: str, headers: dict, want: int, good) -> bytes:
        why = ""
        for attempt in range(TRIES):
            if attempt:
                self.sleep(self.retry_s * attempt)
            if self.clock() > self._deadline:
                raise BaseMapError("the download took too long")
            t0 = self.clock()
            try:
                status, said, body = self._once(address, headers, want)
            except (OSError, http.client.HTTPException) as e:
                why = f"the connection failed ({type(e).__name__})"
                continue
            self.bytes += len(body)
            if self.bytes > MAX_FETCH:
                raise BaseMapError("more to download than the limit")
            self.sleep(max(0.0, max(self.gap, len(body) / self.rate) - (self.clock() - t0)))
            if status >= 500:
                why = f"the source answered {status}"
                continue
            if status != (206 if "Range" in headers else 200):
                raise BaseMapError(f"the source answered {status}")
            why = good(said, body)
            if not why:
                return body
        raise BaseMapError(why)

    def get(self, address: str, limit: int) -> bytes:
        return self._get(address, {}, limit, lambda _, body: "" if len(body) <= limit else "an answer too big")

    def range(self, address: str, offset: int, length: int) -> bytes:
        """Exactly those bytes, fewer only where the file ends first."""
        def good(said, body) -> str:
            m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", (said.get("Content-Range") or "").strip())
            if not m or int(m[1]) != offset or int(m[2]) != min(offset + length, int(m[3])) - 1:
                return "the source gave another range"
            if len(body) != int(m[2]) - offset + 1:
                return "the source gave a wrong size"
            etag = said.get("ETag")
            if etag and self._etags.setdefault(address, etag) != etag:
                return "the source changed during the download"
            return ""
        return self._get(address, {"Range": f"bytes={offset}-{offset + length - 1}"}, length, good)


def latest(web: Web, index_url: str = INDEX_URL, planet_url: str = PLANET_URL) -> str:
    """The planet file of the run OpenFreeMap serves now (its TileJSON says which)."""
    try:
        tiles = str(json.loads(web.get(index_url, 1024 * 1024))["tiles"][0])
    except (ValueError, KeyError, IndexError, TypeError):
        raise BaseMapError("the source's index is not understood") from None
    m = re.search(r"/(\d{8}_\d{6}_[a-z]{1,8})/", tiles)
    if not m:
        raise BaseMapError("the source's index names no run")
    return planet_url.format(version=m[1])


def _date(metadata: dict, address: str) -> str:
    """The day of the source's data: what its metadata says, else the run's name."""
    said = str(metadata.get("planetiler:osm:osmosisreplicationtime") or "")
    if m := re.match(r"(\d{4}-\d{2}-\d{2})", said):
        return m[1]
    if m := re.search(r"/(\d{4})(\d{2})(\d{2})_\d{6}", address):
        return f"{m[1]}-{m[2]}-{m[3]}"
    return ""


# -- making, checking and reading the file ------------------------------------------------------------------------

def build(box, out: Path, source: str = "", web: Web | None = None, previous: Path | None = None,
          index_url: str = INDEX_URL, planet_url: str = PLANET_URL, now: float | None = None) -> dict:
    """Write the box's file to `out` and check it: its figures. BaseMapError (and no `out`) when it can't be made."""
    web = web or Web()
    t0 = time.monotonic()
    out = Path(out)
    try:
        wanted = box_tiles(box)
        if len(wanted) > MAX_TILES:
            raise BaseMapError("the box has too many tiles")
        address = source or latest(web, index_url, planet_url)
        src = Archive(lambda offset, length: web.range(address, offset, length))
        if src.tile_type != MVT or src.tile_packing not in (NONE, GZIP) or src.min_zoom > 0 or src.max_zoom < MAX_ZOOM:
            raise BaseMapError(f"the source is not vector tiles to zoom {MAX_ZOOM}")
        found = {}
        for ident in wanted:
            where = src.find(ident)
            if where is None:
                raise BaseMapError("the source lacks a tile of the box")
            found[ident] = where
        cut = {}
        for first, end, parts in _joined(sorted(set(found.values()))):
            blob = web.range(address, src.data_at + first, end - first)
            if len(blob) != end - first:
                raise BaseMapError("the source gave a wrong size")
            for offset, length in parts:
                tile = _unpack(blob[offset - first:offset - first + length], src.tile_packing)
                cut[offset, length] = gzip.compress(without_layers(tile), 9, mtime=0)
        meta = src.metadata()
        said = {"name": "base map", "type": "baselayer", "format": "pbf", "version": str(FORMAT),
                "attribution": CREDIT, "description": "Data ODbL (OpenStreetMap), schema CC-BY (OpenMapTiles)",
                "source_date": _date(meta, address), "built": int(time.time() if now is None else now),
                "vector_layers": [v for v in meta.get("vector_layers") or []
                                  if isinstance(v, dict) and v.get("id") not in DROP]}
        write_pmtiles(out, [(i, cut[found[i]]) for i in wanted], said, box)
        check(out, box)
        if previous is not None and Path(previous).is_file():
            old = describe(previous)
            if old and old["bounds"] == _e7(box) and out.stat().st_size < SHRINK * old["bytes"]:
                raise BaseMapError("much smaller than the file in use: not replacing it")
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    finally:
        web.close()
    return {"tiles": len(wanted), "bytes": out.stat().st_size, "requests": web.requests, "fetched": web.bytes,
            "date": said["source_date"], "seconds": round(time.monotonic() - t0, 1)}


def _joined(spans: list):
    """[(first, end, [(offset, length)])]: spans (in order) close enough to ask for as one."""
    first = end = None
    parts: list = []
    for offset, length in spans:
        if parts and offset - end <= JOIN_GAP and max(end, offset + length) - first <= JOIN_MAX:
            end = max(end, offset + length)
        else:
            if parts:
                yield first, end, parts
            first, end, parts = offset, offset + length, []
        parts.append((offset, length))
    if parts:
        yield first, end, parts


def _local(f) -> Callable[[int, int], bytes]:
    def read(offset: int, length: int) -> bytes:
        f.seek(offset)
        return f.read(length)
    return read


def check(path: Path, box) -> None:
    """The written file opened again: its box, its size, every tile of the box there, the layers right."""
    if Path(path).stat().st_size > MAX_FILE:
        raise BaseMapError("the file is bigger than the limit")
    names: set = set()
    with open(path, "rb") as f:
        a = Archive(_local(f))
        if a.bounds != _e7(box) or a.max_zoom != MAX_ZOOM or a.min_zoom != 0:
            raise BaseMapError("the file's box or zooms are wrong")
        a.metadata()
        for ident in box_tiles(box):
            where = a.find(ident)
            if where is None:
                raise BaseMapError("the file lacks a tile of the box")
            f.seek(a.data_at + where[0])
            raw = f.read(where[1])
            if len(raw) != where[1]:
                raise BaseMapError("the file is cut short")
            names.update(name for name, _ in layers_of(_unpack(raw, GZIP)) if name is not None)
    if names & DROP or not REQUIRED <= names:
        raise BaseMapError("the file's layers are wrong")


def describe(path: Path) -> dict | None:
    """What a file of ours is, from itself: None when there is none, or not one of this format."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for piece in iter(lambda: f.read(65536), b""):
                h.update(piece)
            size = f.tell()
            a = Archive(_local(f))
            meta = a.metadata()
        if meta.get("version") != str(FORMAT):
            return None
        sha = h.hexdigest()
        return {"version": sha[:16], "sha256": sha, "bytes": size, "date": str(meta.get("source_date") or ""),
                "built": float(meta["built"]), "bounds": a.bounds, "min_zoom": a.min_zoom, "max_zoom": a.max_zoom}
    except (OSError, BaseMapError, KeyError, TypeError, ValueError):
        return None


# -- the hub's copy -----------------------------------------------------------------------------------------------

def build_in_child(box, out: Path, previous: Path | None, timeout: float = TOTAL_S, source: str = "") -> dict:
    """build() in a process of its own, with none of the hub's environment (its secrets) but the box."""
    env = {k: os.environ[k] for k in ("PATH", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR") if k in os.environ}
    env[BOX_ENV] = ",".join(f"{v:.7f}" for v in box)
    cmd = [sys.executable, "-m", "sizeup.basemap", "--out", str(Path(out).resolve()), "--limited"]
    if previous is not None:
        cmd += ["--previous", str(Path(previous).resolve())]
    if source:
        cmd += ["--source", source]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env,
                           cwd=str(Path(__file__).resolve().parent.parent))
    except subprocess.TimeoutExpired:
        raise BaseMapError(f"the build took over {timeout:.0f} s") from None
    try:
        said = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        said = {}
    if r.returncode != 0 or said.get("error") or "bytes" not in said:
        # (never its stderr: a traceback could carry the box)
        raise BaseMapError(str(said.get("error") or f"the build stopped (exit {r.returncode})")[:200])
    return said


class BaseMap:
    """The hub's file: what it is (info), and making it again (refresh, run by Settings > Data sources)."""

    def __init__(self, path: Path | None, box=None, enabled: bool = True, builder: Callable = build_in_child,
                 may_write: Callable[[], bool] | None = None, clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else None
        self.box, self.enabled, self.builder, self.may_write, self.clock = box, enabled, builder, may_write, clock
        self.status = {"error": "", "retry_at": 0.0, "next": 0.0}
        self._mu = threading.Lock()
        self._seen: tuple = (None, None)

    @classmethod
    def from_config(cls, cfg, may_write=None) -> BaseMap:
        path = Path(cfg.cad_db).parent / CACHE_NAME if cfg.cad_db else None
        on = (path is not None and cfg.cloud_role != "station" and cfg.mobile_enabled
              and "map_base" in cfg.mobile_features)
        return cls(path, cfg.mobile_map_box or None, on, may_write=may_write)

    def info(self) -> dict | None:
        """The file in use, read again only when it changed."""
        if self.path is None:
            return None
        try:
            st = self.path.stat()
        except OSError:
            return None
        key = (st.st_ino, st.st_size, st.st_mtime_ns)
        with self._mu:
            if self._seen[0] != key:
                self._seen = (key, describe(self.path))
            return self._seen[1]

    def row(self) -> dict:
        """Settings > Data sources' status. `at` None (due at once): no file, or one of another box or format."""
        if not self.box:
            return {"on": False, "why": f"No box set ([mobile] map_box / {BOX_ENV})"}
        info = self.info()
        current = info if info and info["bounds"] == _e7(self.box) else None
        return {"at": current["built"] if current else None, "error": self.status["error"],
                "retry_at": self.status["retry_at"], "bytes": info["bytes"] if info else 0,
                "note": f"data of {info['date']}" if info else "not built yet"}

    def refresh(self) -> bool:
        """Make the file and swap it in. Never raises; on a failure the file in use stays."""
        if not (self.enabled and self.box and self.path):
            return False
        new = self.path.with_suffix(".new")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.builder(self.box, new, self.path)
            made = describe(new)
            if made is None or made["bounds"] != _e7(self.box):
                raise BaseMapError("the new file does not read back")
            if self.may_write is not None and not self.may_write():
                raise BaseMapError("not the hub's leader: not replaced")
            os.replace(new, self.path)
        except Exception as e:  # noqa: BLE001 - said on the row and in the registry's one log line
            why = str(e) if isinstance(e, BaseMapError) else type(e).__name__
            self.status.update(error=why[:200], retry_at=self.clock() + FAILED_S)
            return False
        finally:
            try:
                new.unlink(missing_ok=True)
            except OSError:
                pass
        self.status.update(error="", retry_at=0.0)
        return True


# -- the command --------------------------------------------------------------------------------------------------

def _limit() -> None:
    """Behind the radio: niced, and its memory and CPU bounded (memory: Linux only; macOS refuses the limit)."""
    import resource
    for kind, value in ((resource.RLIMIT_AS, MEMORY_MB << 20), (resource.RLIMIT_CPU, CPU_S)):
        try:
            resource.setrlimit(kind, (value, value))
        except (ValueError, OSError):
            pass
    os.nice(10)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sizeup.basemap", description="Make the app's base map file.")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--box", help=f"west,south,east,north (else the env {BOX_ENV})")
    ap.add_argument("--source", default="", help="a PMTiles URL (else OpenFreeMap's newest run)")
    ap.add_argument("--previous", type=Path, help="the file in use: a much smaller new one is refused")
    ap.add_argument("--limited", action="store_true", help="bound this process (the hub's)")
    args = ap.parse_args(argv)
    try:
        if args.limited:
            _limit()
        try:
            box = parse_box(args.box or os.environ.get(BOX_ENV, ""))
        except ValueError as e:                     # (its text never repeats the value)
            raise BaseMapError(str(e)) from None
        said = build(box, args.out, source=args.source, previous=args.previous)
    except Exception as e:  # noqa: BLE001 - a class name or our own words: never a traceback with the box
        print(json.dumps({"error": str(e) if isinstance(e, BaseMapError) else type(e).__name__}))
        return 1
    print(json.dumps(said))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
