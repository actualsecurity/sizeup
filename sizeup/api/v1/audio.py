"""Radio recordings for the app (#564, docs/mobile-api.md section 5.1): who may hear what, the channels, a channel's
newest transmissions and a clip's audio. Live listening is listen.py.

The rule is one function, Heard.may(source): an encrypted talkgroup, Record off, tier off or activity only, and a
talkgroup the station has not listed (nothing says it may be played) are refused: not listed, `has_audio` false, and the
clip a 404 by its own id. A clip is only ever a row of the radio log, so dispatch voices and speech-to-text inputs are
not clips here.

A download holds no v1 request slot and no lock, and never the whole file: the clip is put in an unnamed temporary file
(gone when closed) and sent in pieces; the mu-law form is converted piece by piece as it goes and is stored nowhere."""
from __future__ import annotations

import hashlib
import io
import re
import struct
import tempfile
import time
import wave
from urllib.parse import unquote

import numpy as np

from sizeup import sourcekeys, tiers
from sizeup.config import P25_JOB
from sizeup.cloud import liveaudio

from . import paging
from .errors import error
from .paging import BadRequest

CLIP_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._ -]{0,159}")
PIECE = 32 * 1024                  # bytes sent at a time: what one download holds in memory
# One write may block this long before the phone counts as gone. Long on purpose: a socket reports room again only after
# much of its buffer has drained, so a phone that reads steadily at 16 KB/s showed waits of 35 s (measured): at 15 s
# every such download was cut part way. A stalled one costs a thread and a file, and the caps bound them.
WRITE_TIMEOUT_S = 120.0
RECHECK_S = 5.0                    # how often a running download asks again whether it may go on
MIN_WHOLE_S, MIN_RATE = 600.0, 4000   # a whole download: at least 10 minutes, or its size at 4 KB/s
RECENT_DEFAULT, RECENT_MAX = 20, 50
CACHE = "private, max-age=86400"
BLOCKED_TIERS = (tiers.IGNORE, tiers.ACTIVITY)
NOT_LIVE = ("after", "none")       # a `hear` that nothing is streamed for (#1394)
NO_RECEIVER = ("off", "absent", "ambiguous", "down")    # a radio row's state: nothing receives it


class Heard:
    """What may be played now, for one request: the station's talkgroup rows and the hub's channel switches."""

    def __init__(self, cad):
        self._cad = cad
        self._tg = {str(r.get("source")): r for r in (cad.source_rows() or []) if isinstance(r, dict) and r.get("source")}

    def known(self, source: str) -> bool:
        """A channel there is: listed by the station, or heard (the log, or its activity). An FM label nobody has is not
        one, though its Record switch reads on."""
        return source in self._tg or any(r["source"] == source for r in self._cad.comms.sources_seen())

    def may(self, source: str) -> bool:
        got = sourcekeys.parse(source)
        if got is not None:
            r = self._tg.get(sourcekeys.p25(*got))
            return (r is not None and not r.get("encrypted") and r.get("record") is True
                    and r.get("tier") not in BLOCKED_TIERS)
        if not source.startswith(("fm:", "air:")):
            return False
        try:
            return self._cad.channel_record(source.split(":", 1)[1]) is True
        except Exception:  # noqa: BLE001 - a switch that can't be read is off
            return False


def source_of(row: dict) -> str:
    return str(row.get("source") or "") or sourcekeys.of_row(row.get("channel") or "", row.get("talkgroup"),
                                                             row.get("system") or "")


def row_audio(row: dict, heard: Heard, has_clip) -> dict:
    """The audio half of a radio row (serialize.radio_row): has_audio, its length, the channel to key it by and where a
    page's voice starts."""
    source = source_of(row)
    may = heard.may(source)
    start, end, voice = row.get("start"), row.get("end"), row.get("voice_at")
    return {"has_audio": may and bool(has_clip(row["id"])),
            "duration_s": round(max(0.0, float(end) - float(start)), 2) if start and end else 0.0,
            "channel_key": source if may else None,
            "voice_at_s": round(float(voice), 2) if isinstance(voice, (int, float)) and voice > 0 else None}


class Hearing:
    """How each channel can be heard now (#1394, docs/mobile-api.md section 5.1), from the station's last report to this
    hub process. of(): (live | after | none | None for not known, no_receiver | station_away | None)."""

    def __init__(self, cad):
        report = getattr(cad, "station_report", None)
        self.status = report() if report is not None else None
        if not isinstance(self.status, dict):
            return
        self.here = bool(cad.station_here())
        relay = cad.live_relay
        self.streams = relay is not None and bool(relay.station_live())
        rows = self.status.get("radios")
        self.rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
        lane = self.status.get("live_audio")
        p25 = lane.get("p25") if isinstance(lane, dict) else None
        on = p25.get("systems") if isinstance(p25, dict) else None
        self.p25_live = {x for x in on if isinstance(x, str)} if isinstance(on, list) else set()

    def _receivers(self, channel: str) -> list:
        """The states of the radio rows that receive this channel."""
        got = sourcekeys.parse(channel)
        if got is not None:
            if got[0] == sourcekeys.COUNTY:
                return [r.get("state") for r in self.rows if r.get("label") == P25_JOB and not r.get("system")]
            return [r.get("state") for r in self.rows if r.get("system") == got[0]]
        label = channel.split(":", 1)[1]
        out = []
        for r in self.rows:
            if r.get("system"):
                continue
            carried = r.get("freqs") if channel.startswith("airband:") else None   # (one dongle, several channels)
            if r.get("label") == label or (isinstance(carried, list) and any(
                    isinstance(f, dict) and f.get("label") == label and not f.get("elsewhere") for f in carried)):
                out.append(r.get("state"))
        return out

    def of(self, channel: str) -> tuple:
        if not isinstance(self.status, dict) or not channel:
            return None, None
        if not self.here:
            return "none", "station_away"
        states = self._receivers(channel)
        if "ok" not in states:
            return ("none", "no_receiver") if states and all(s in NO_RECEIVER for s in states) else (None, None)
        got = sourcekeys.parse(channel)
        return ("live" if self.streams and (got is None or got[0] in self.p25_live) else "after"), None


def channels(cad, principal, headers, clock, listening: bool, hearing: bool = False) -> tuple:
    """The console's source tree (Cad.comms_sources: names, services, another system's gate), only what may be played."""
    with sourcekeys.request_context(principal):
        tree = cad.comms_sources(None)
    heard = Heard(cad)
    here = bool(cad.station_here())
    on_air = set(tree.get("live") or ())
    relay = cad.live_relay if listening else None            # (the `listen` feature off: nothing is live for the app)
    available = here and relay is not None and bool(relay.station_live())
    streaming = relay.on_air_channels() if available else set()
    items = [{"key": s["key"], "name": s["name"], "group": s["group"], "system_label": s["system_label"],
              "service": s["service"] or "", "ours": bool(s["ours"]),
              "live": liveaudio.channel_of_source(s["key"]) in streaming,
              "busy": s["key"] in on_air if here else None, "last_heard_at": s["last"]}
             for s in tree["sources"] if heard.may(s["key"])]
    if hearing and listening:                                 # (#1394, the listen_clips feature)
        how = Hearing(cad)
        for item in items:
            hear, why = how.of(liveaudio.channel_of_source(item["key"]))
            if hear:
                item["hear"] = hear
            if why:
                item["hear_why"] = why
    rev = paging.rev_of(items)
    return paging.answer(headers, {"items": items, "live_available": available, "server_time": clock(), "rev": rev}, rev)


def recordings(cad, raw_key: str, query: dict, principal, headers, clock, to_row) -> tuple:
    """A channel's newest transmissions: what a phone that was out of signal missed."""
    key = unquote(raw_key)
    limit = paging.limit_of(query, RECENT_DEFAULT, RECENT_MAX)
    since = paging.one(query, "since")
    if since and not re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,6})?", since):
        raise BadRequest("bad_request", "since: unix seconds")
    heard = Heard(cad)
    if not (heard.may(key) and heard.known(key)):
        return error(404, "no_channel", "no such channel")
    with sourcekeys.request_context(principal):
        rows = cad.comms.on_source(key, limit, float(since) if since else None)
    items = [{**to_row(r), **row_audio(r, heard, cad.has_clip)} for r in rows]
    rev = paging.rev_of(items)
    return paging.answer(headers, {"items": items, "server_time": clock(), "rev": rev}, rev)


# -- a clip's audio ---------------------------------------------------------------------------------------------------
def _ulaw_table() -> np.ndarray:
    """G.711 mu-law for every int16, by its bits read unsigned."""
    x = np.arange(65536, dtype=np.uint16).view(np.int16).astype(np.int32)
    sign = np.where(x < 0, 0x80, 0)
    mag = np.minimum(np.abs(x), 32635) + 0x84
    exp = np.clip(np.frexp(mag.astype(np.float64))[1] - 8, 0, 7)
    mant = (mag >> (exp + 3)) & 0x0F
    return (~(sign | (exp << 4) | mant) & 0xFF).astype(np.uint8)


_ULAW = _ulaw_table()


def ulaw(pcm: bytes) -> bytes:
    """int16 little-endian to mu-law (bit-exact with the live relay's to_mulaw); a look-up, so a piece costs little."""
    return _ULAW[np.frombuffer(pcm, "<u2")].tobytes()


def pcm_span(wav: bytes) -> tuple[int, int, int] | None:
    """(where the samples start, how many, the rate) of a mono 16-bit PCM WAV; None for anything else."""
    try:
        f = io.BytesIO(wav)
        with wave.open(f) as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getcomptype() != "NONE":
                return None
            n, rate = w.getnframes(), w.getframerate()
            w.readframes(0)
            w.setpos(0)
        at = wav.index(b"data", 12) + 8
    except (wave.Error, EOFError, ValueError):
        return None
    return at, min(n, (len(wav) - at) // 2), rate


def ulaw_header(samples: int, rate: int) -> bytes:
    fmt = struct.pack("<HHIIHHH", 7, 1, rate, rate, 1, 8, 0)
    body = (b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"fact" + struct.pack("<II", 4, samples)
            + b"data" + struct.pack("<I", samples))
    return b"RIFF" + struct.pack("<I", len(body) + samples + (samples & 1)) + body


class Download:
    """A response body sent in pieces (web/server.py `_send`, a streamed body): `head` then the spool's bytes from
    `at`, converted two-to-one when `convert`; bytes `first`..`last` of that. close() frees the file and the slot."""

    write_timeout = WRITE_TIMEOUT_S

    def __init__(self, spool, head: bytes, at: int, convert: bool, tail: bytes, size: int, first: int, last: int,
                 release, allowed):
        self._allowed, self._recheck = allowed, time.monotonic() + RECHECK_S
        self.spool, self.head, self.at, self.convert, self.tail = spool, head, at, convert, tail
        self.tail_at = size - len(tail)            # (a mu-law file of odd length ends in a pad byte)
        self.first, self.length, self._release = first, last - first + 1, release
        self.deadline = time.monotonic() + max(MIN_WHOLE_S, self.length / MIN_RATE)
        self.stop = lambda: False      # the server's: a deploy is draining

    def __len__(self) -> int:
        return self.length

    def __iter__(self):
        pos, left = self.first, self.length
        while left > 0:
            if self.stop() or time.monotonic() > self.deadline:
                raise TimeoutError("download cut short")       # the connection closes; the phone resumes with Range
            if time.monotonic() >= self._recheck:               # signed out, deactivated or Record off since it began
                self._recheck = time.monotonic() + RECHECK_S
                if not self._still_allowed():
                    raise TimeoutError("download cut short")
            if pos < len(self.head):
                piece = self.head[pos:pos + min(left, PIECE)]
            elif pos >= self.tail_at and self.tail:
                piece = self.tail[:left]
            else:
                off, want = pos - len(self.head), min(left, PIECE)
                if self.tail:
                    want = min(want, self.tail_at - pos)
                if self.convert:
                    self.spool.seek(self.at + 2 * off)
                    piece = ulaw(self.spool.read(2 * want))
                else:
                    self.spool.seek(self.at + off)
                    piece = self.spool.read(want)
            if not piece:
                raise TimeoutError("download cut short")
            pos += len(piece)
            left -= len(piece)
            yield piece

    def _still_allowed(self) -> bool:
        try:
            return self._allowed()
        except Exception:  # noqa: BLE001 - a check that fails is a no
            return False

    def close(self) -> None:
        if self._release is not None:
            self._release, release = None, self._release
            self.spool.close()
            release()


def clip(cad, raw_id: str, query: dict, principal, headers, limits, alive) -> tuple:
    cid = unquote(raw_id)
    fmt = paging.one(query, "format") or "wav"
    if fmt not in ("wav", "mulaw"):
        raise BadRequest("bad_request", "format: wav or mulaw")
    missing = error(404, "not_found", "no such clip")
    if not CLIP_ID.fullmatch(cid) or ".." in cid:
        return missing
    row = cad.comms.row(cid)
    if row is None or not Heard(cad).may(source_of(row)):
        return missing
    if not limits.open_download(principal.device):
        return error(503, "busy", "too many downloads at once: try again", 2)
    release = lambda: limits.close_download(principal.device)
    spool = None
    try:
        try:
            wav = cad.clip_local(cid)
            if wav is None:                                     # only a fetch from the store is counted
                if not limits.open_store_read():
                    return error(503, "busy", "recordings are slow to read just now: try again", 2)
                try:
                    wav = cad.clip_audio(cid)
                finally:
                    limits.close_store_read()
        except OSError:
            return error(503, "unavailable", "the recording can't be read now: try again", 5)
        if not wav:
            return missing
        etag = f'"{hashlib.sha256(wav).hexdigest()[:24]}-{fmt}"'
        h = {"ETag": etag, "Cache-Control": CACHE, "Accept-Ranges": "bytes"}
        if paging.matches(headers, etag.strip('"')):
            return 304, b"", "audio/wav", h
        head, at, tail, convert, size = b"", 0, b"", False, len(wav)
        if fmt == "mulaw" and (span := pcm_span(wav)) is not None:
            at, samples, rate = span
            head, convert = ulaw_header(samples, rate), True
            tail = b"\0" * (samples & 1)
            size = len(head) + samples + len(tail)
        first, last, status = 0, size - 1, 200
        rng = (headers.get("Range") or "").strip().replace(" ", "")
        if rng and (headers.get("If-Range") or etag) == etag:
            from sizeup.web.server import byte_range           # the console's own reading of RFC 9110
            part = byte_range(rng, size)
            if part == ():
                return 416, b"", "audio/wav", {**h, "Content-Range": f"bytes */{size}"}
            if part is not None:
                first, last, status = *part, 206
                h["Content-Range"] = f"bytes {first}-{last}/{size}"
        spool = tempfile.TemporaryFile()
        spool.write(wav)
        source = source_of(row)
        body = Download(spool, head, at, convert, tail, size, first, last, release,
                        lambda: alive() and Heard(cad).may(source))
        spool = release = None                                  # the body's from here
        return status, body, "audio/wav", h
    finally:
        if spool is not None:
            spool.close()
        if release is not None:
            release()
