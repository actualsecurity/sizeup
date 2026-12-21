"""The trunk-recorder live tap's datagrams (#1036): the reference decoder.

The station's trunk-recorder patch (deploy/station/install-linux.sh tr_patch), with SIZEUP_TR_LIVE=<run dir> in its
environment, sends each transmission of a wanted talkgroup as it is written to its WAV, in datagrams on the Unix
datagram socket <run dir>/live.sock; what is wanted is <run dir>/live_want.json. The format is
deploy/trunk-recorder/README.md, "Live tap". All little-endian:

    header (16) magic b"SZLV", version u8 (1), type u8 (1 start, 2 audio, 3 end), 2 bytes reserved (0),
                the stream id u64 (a random 32-bit number per trunk-recorder process, then its own count: unique
                across the trunk-recorders, one per system, that share the socket)
    start       tg u32, k u32, offset u32, start_time_ms i64, rate u32, slot i8, emergency u8,
                len(system) u8, len(stem) u8, system, stem (UTF-8)                          44 + the two strings
    audio       offset u32, n u16, 2 bytes reserved, n samples int16                         24 + 2n (n <= 2000)
    end         samples u32, reason u8 (0 normal, 1 encrypted, 2 ignored, 3 dropped), 3 bytes reserved   24

Standard library only, so it also runs as a script (CI, after the patch's harness on the real sink):

    python3 -I trlive.py check DUMP     every datagram in DUMP (u32 LE length + bytes, each) decoded and followed
"""

from __future__ import annotations

import json
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

MAGIC = b"SZLV"
VERSION = 1
START, AUDIO, END = 1, 2, 3
REASONS = ("normal", "encrypted", "ignored", "dropped")   # end's reason, by its number
RATE = 8000                                               # P25 / DMR: 8 kHz (start says it)
MAX_SAMPLES = 2000                                        # in one audio datagram
MAX_DATAGRAM = 4096

_HEAD = struct.Struct("<4sBBHQ")                          # magic, version, type, reserved, stream id
_START = struct.Struct("<IIIqIbBBB")                      # tg, k, offset, start_time_ms, rate, slot, emergency, two lengths
_AUDIO = struct.Struct("<IHH")                            # offset, n, reserved
_END = struct.Struct("<IB3x")                             # samples, reason


def errkind(e: BaseException | None) -> str:
    """What a log line says about an exception: its type and a status, code or errno, never its text (it can quote what
    it was working on). This file runs alone with the system python3, so it is sizeup/logerr.py kind()'s copy (the same
    answers: tests/test_radio_log_privacy.py). Never raises."""
    try:
        if e is None:
            return "Error: none"
        parts = ["Error:", type(e).__name__]
        code, status, err = getattr(e, "code", None), getattr(e, "status", None), getattr(e, "errno", None)
        if (isinstance(code, str) and 0 < len(code) <= 40 and code.isascii() and code[0].isalpha()
                and code.replace(".", "_").isidentifier()):
            parts.append(code)
        if not (isinstance(status, int) and not isinstance(status, bool)) and isinstance(code, int) \
                and not isinstance(code, bool):
            status = code
        if isinstance(status, int) and not isinstance(status, bool) and status:
            parts.append(str(status))
        if isinstance(err, int) and not isinstance(err, bool):
            parts.append(f"errno {err}")
        return " ".join(parts)
    except Exception:  # noqa: BLE001 - a log call never raises
        return "Error: error"


class BadDatagram(ValueError):
    """Not one of ours, another version, or a size its own fields don't add up to."""


@dataclass(frozen=True)
class Start:
    id: int
    system: str          # the system's short_name
    tg: int
    stem: str            # the call file's stem (#986's <call>)
    k: int               # the transmission's index in the call
    offset: int          # samples into the transmission where this stream begins (> 0: wanted mid-transmission)
    start_time_ms: int   # the transmission's start
    rate: int
    slot: int            # TDMA slot, -1 none
    emergency: bool

    @property
    def sid(self) -> str:
        """The part's clip id, as #986 hands it on: <call>-t<k>."""
        return f"{self.stem}-t{self.k}"


@dataclass(frozen=True)
class Audio:
    id: int
    offset: int          # samples into the transmission (its WAV's)
    pcm: bytes           # int16 LE mono

    @property
    def n(self) -> int:
        return len(self.pcm) // 2


@dataclass(frozen=True)
class End:
    id: int
    samples: int         # the transmission's samples at the end (normal: all of its WAV's)
    reason: str          # normal | encrypted | ignored | dropped


def decode(buf: bytes) -> Start | Audio | End:
    """One datagram."""
    if len(buf) < _HEAD.size or len(buf) > MAX_DATAGRAM:
        raise BadDatagram(f"{len(buf)} bytes")
    magic, version, kind, _, sid = _HEAD.unpack_from(buf)
    if magic != MAGIC or version != VERSION:
        raise BadDatagram(f"magic {magic!r} version {version}")
    body = buf[_HEAD.size:]
    if kind == START and len(body) >= _START.size:
        tg, k, offset, start_ms, rate, slot, emergency, n_sys, n_stem = _START.unpack_from(body)
        if len(body) != _START.size + n_sys + n_stem:
            raise BadDatagram("start: its strings")
        text = body[_START.size:]
        return Start(sid, text[:n_sys].decode("utf-8", "replace"), tg, text[n_sys:].decode("utf-8", "replace"), k,
                     offset, start_ms, rate, slot, bool(emergency))
    if kind == AUDIO and len(body) >= _AUDIO.size:
        offset, n, _ = _AUDIO.unpack_from(body)
        if n > MAX_SAMPLES or len(body) != _AUDIO.size + 2 * n:
            raise BadDatagram(f"audio: {n} samples in {len(body) - _AUDIO.size} bytes")
        return Audio(sid, offset, bytes(body[_AUDIO.size:]))
    if kind == END and len(body) == _END.size:
        samples, reason = _END.unpack_from(body)
        if reason >= len(REASONS):
            raise BadDatagram(f"end: reason {reason}")
        return End(sid, samples, REASONS[reason])
    raise BadDatagram(f"type {kind}, {len(buf)} bytes")


@dataclass
class Stream:
    start: Start
    next: int                                   # the offset the next audio should have
    pcm: bytearray = field(default_factory=bytearray)
    gaps: int = 0                               # audio that didn't follow on (a datagram dropped before it)
    end: End | None = None


class Streams:
    """Datagrams followed per stream, as a receiver would: audio appended where it follows on, a gap counted where it
    doesn't (a dropped datagram), audio or an end with no open stream (its start dropped, or after its end) counted as
    orphans. A stream is let go of (by_id) at its end; `order` keeps them all."""

    def __init__(self) -> None:
        self.by_id: dict[int, Stream] = {}
        self.order: list[Stream] = []
        self.orphans = 0

    def feed(self, d: Start | Audio | End) -> None:
        if isinstance(d, Start):
            s = Stream(d, d.offset)
            self.by_id[d.id] = s
            self.order.append(s)
            return
        s = self.by_id.get(d.id)
        if s is None:
            self.orphans += 1
        elif isinstance(d, Audio):
            s.gaps += d.offset != s.next
            s.pcm += d.pcm
            s.next = d.offset + d.n
        else:
            s.end = d
            del self.by_id[d.id]


def read_dump(path: str | Path) -> list[bytes]:
    """A dump file: each datagram as a u32 LE length, then its bytes."""
    raw = Path(path).read_bytes()
    out, at = [], 0
    while at < len(raw):
        if at + 4 > len(raw):
            raise BadDatagram("dump: a length cut short")
        (n,) = struct.unpack_from("<I", raw, at)
        if at + 4 + n > len(raw):
            raise BadDatagram("dump: a datagram cut short")
        out.append(raw[at + 4:at + 4 + n])
        at += 4 + n
    return out


def check(path: str | Path) -> dict:
    """Every datagram in a dump decoded and followed; what was in it. BadDatagram on the first that doesn't parse."""
    streams = Streams()
    kinds = {"start": 0, "audio": 0, "end": 0}
    for buf in read_dump(path):
        d = decode(buf)
        kinds[type(d).__name__.lower()] += 1
        streams.feed(d)
    reasons: dict[str, int] = {}
    for s in streams.order:
        if s.end is not None:
            reasons[s.end.reason] = reasons.get(s.end.reason, 0) + 1
    return {"datagrams": sum(kinds.values()), **kinds, "streams": len(streams.order),
            "open": sum(s.end is None for s in streams.order), "gaps": sum(s.gaps for s in streams.order),
            "orphans": streams.orphans, "ends": reasons,
            "samples": sum(len(s.pcm) // 2 for s in streams.order)}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "check":
        print("usage: trlive.py check DUMP", file=sys.stderr)
        return 2
    try:
        got = check(argv[1])
    except (BadDatagram, OSError) as e:
        print(f"trlive: {errkind(e)}", file=sys.stderr)
        return 1
    print(json.dumps(got, sort_keys=True))
    return 1 if (got["open"] or got["gaps"] or got["orphans"] or not got["streams"]) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
