"""/api/v1/map/base (#1709, docs/mobile-api.md section 5.7): the app's own base map file (sizeup/basemap.py): what there
is, and the file. Behind the `map_base` feature. Nothing is built here: a request only reads the file the hub has.

The file is sent as recordings are (audio.py): no v1 request slot while the bytes go, pieces read from the open file
(no copy of it anywhere, and a rebuild that replaces it meanwhile changes nothing for this download), a cap of its own,
cut off when the phone's sign-in ends. Range takes up a broken download where it stopped."""
from __future__ import annotations

import threading

from . import paging
from .audio import Download
from .errors import error

PER_DEVICE, IN_ALL = 2, 8                    # files being sent at once
INFO_CACHE = "private, no-cache"             # asked again each time, and a 304 when it is the same
FILE_CACHE = "private, max-age=31536000, immutable"      # a version's bytes never change
CTYPE = "application/vnd.pmtiles"


class MapFiles:
    def __init__(self, base_map=None):
        self.base_map = base_map                 # sizeup.basemap.BaseMap, None where the hub has none
        self._mu = threading.Lock()
        self._sending: dict[str, int] = {}

    def _open(self, device: str) -> bool:
        with self._mu:
            if self._sending.get(device, 0) >= PER_DEVICE or sum(self._sending.values()) >= IN_ALL:
                return False
            self._sending[device] = self._sending.get(device, 0) + 1
            return True

    def _close(self, device: str) -> None:
        with self._mu:
            self._sending[device] -= 1
            if not self._sending[device]:
                del self._sending[device]

    def info(self) -> dict | None:
        return self.base_map.info() if self.base_map is not None else None

    def send(self, version: str, principal, headers, alive) -> tuple:
        missing = error(404, "not_found", "no such map")
        info = self.info()
        if info is None or info["version"] != version:
            return missing
        etag = f'"{info["version"]}"'
        h = {"ETag": etag, "Cache-Control": FILE_CACHE, "Accept-Ranges": "bytes"}
        if paging.matches(headers, info["version"]):
            return 304, b"", CTYPE, h
        size = info["bytes"]
        first, last, status = 0, size - 1, 200
        rng = (headers.get("Range") or "").strip().replace(" ", "")
        if rng and (headers.get("If-Range") or etag) == etag:
            from sizeup.web.server import byte_range           # the console's own reading of RFC 9110
            part = byte_range(rng, size)
            if part == ():
                return 416, b"", CTYPE, {"Content-Range": f"bytes */{size}", "Cache-Control": "no-store"}
            if part is not None:
                first, last, status = *part, 206
                h["Content-Range"] = f"bytes {first}-{last}/{size}"
        if not self._open(principal.device):
            return error(503, "busy", "too many downloads at once: try again", 2)
        release = lambda: self._close(principal.device)          # noqa: E731
        try:
            f = open(self.base_map.path, "rb")
        except OSError:
            release()
            return error(503, "unavailable", "the map can't be read now: try again", 5)
        if f.seek(0, 2) != size:                               # replaced since it was looked at
            f.close()
            release()
            return missing
        return status, Download(f, b"", 0, False, b"", size, first, last, release, alive), CTYPE, h


def _public(info: dict) -> dict:
    from sizeup.basemap import CREDIT
    return {"version": info["version"], "date": info["date"], "bytes": info["bytes"], "sha256": info["sha256"],
            "credit": CREDIT, "min_zoom": info["min_zoom"], "max_zoom": info["max_zoom"]}


def get_info(ctx):
    info = ctx.map_files.info() if ctx.map_files is not None else None
    if info is None:
        return error(404, "not_found", "no map yet")
    body = _public(info)
    etag = f'"{body["version"]}"'
    h = {"ETag": etag, "Cache-Control": INFO_CACHE}
    if paging.matches(ctx.headers, body["version"]):
        return 304, None, h
    return 200, body, h


def get_file(ctx):
    if ctx.map_files is None:
        return error(404, "not_found", "no such map")
    return ctx.map_files.send(ctx.params["version"], ctx.principal, ctx.headers, ctx.alive or (lambda: True))
