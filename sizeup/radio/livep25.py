"""Live audio for P25 (#1036): the station's receiver of the trunk-recorder live tap, and the wanted file it writes.

The patched trunk-recorder (deploy/trunk-recorder/README.md, "Live tap"; sizeup/radio/trlive.py, the datagrams) runs
with SIZEUP_TR_LIVE=<run dir> for a system whose config.json says "sizeup": {"live": "on"} (trunkrecd.sizeup_env). One
run dir serves every system (trunkrecd.LIVE_DIR, in sizeup-station's own RuntimeDirectory): the stream ids are u64 with
a random per-process high half, so the trunk-recorders sharing the socket never meet.

    <run dir>/live_want.json    written here: {"until": <epoch s>, "tgs": {"<short_name>": [tg, ...]}} (mkstemp in the
                                same dir, fsync, os.replace). What it lists (wanted_now): the hub's live_want keys
                                "p25:<system>:<tg>" (LiveWant), with the lane on (the hub has the route), ∩ Record on ∩ a
                                tier that records (never off / activity) ∩ not encrypted ∩ the system has live "on" AND
                                per_tx "on" (a stream's sid is its part's id, <call>-t<k>). Its `until` is the lease's
                                end, so a station that stops writing lapses there. Nothing wanted or the lease over: an
                                empty tgs with `until` now. Written at once on a change of the set (LiveWant.on_change:
                                poke) and again when the lease is renewed (at most every RENEW_S).
    <run dir>/live.sock         bound here (a stale file removed first). ONE reader thread decodes each datagram
                                (trlive.decode); any failure is counted and skipped, the thread never dies.
                                trunk-recorder never waits: it sends with MSG_DONTWAIT, so a slow reader only makes the
                                kernel drop (trunk-recorder counts them). On Linux what an AF_UNIX datagram socket queues
                                is bounded by net.unix.max_dgram_qlen datagrams (the kernel's default 10; systemd's
                                sysctl defaults set 512) more than by SO_RCVBUF, which is raised here all the same.

System names: a key's <system> is sourcekeys' name (the county's COUNTY, "westchester"; another system's directory name,
"mrrs", which systems.load holds equal to its shortName). trunk-recorder names a system by its config's shortName; the
county's is read from its config.json (SystemLive.tr), so the two never have to be the same word.

Each trunk-recorder stream (one transmission of a wanted talkgroup, followed by its u64 id) becomes one LiveLane stream:

    sid         "<stem>-t<k>" (trlive.Start.sid): the id its per_tx part gets (#986), so #1028's no-double-play rule
                holds. One that isn't a contract sid (SID) is never announced.
    meta        kind "p25", key = source = "p25:<system>:<tg>", system, channel (the talkgroup's label), talkgroup,
                start (start_time_ms / 1000), provisional false, emergency (from the first post, contract #1037)
    announced   (lane.admit) only after ANNOUNCE_S of voice (20 ms blocks over VOICE_DBFS): a kerchunk or
                a stream with no voice at all (an encrypted Phase 2 call decodes to silence) never is. What came before
                is held (HOLD_S at most) and goes as the first chunks.
    chunks      one per trunk-recorder audio datagram (at most 2000 samples, 250 ms): seq from 0, t0 = start +
                offset / rate (no pre-roll: digital audio starts at the transmission's start; a want added
                mid-transmission starts at its offset > 0), ms from the samples, mulaw8k as the FM lane makes it
                (liveaudio.mulaw_encode) after a slow AGC for 8 kHz vocoder audio (Agc: no voice filter). A datagram
                lost before one (its offset jumps) skips a seq number, so the player sees the gap (never "heard
                whole"). Only 8 kHz streams (P25 / DMR): another rate is never announced (no resampling here).
    sid         unique per stream: the same transmission streamed again (its want gone and back mid-way) gets
                "<stem>-t<k>.2", ".3" (as the FM lane does), so the lane never takes a new stream over one whose end
                is still to be posted.
    ends        trunk-recorder's end datagram:
                    normal      `closed: true` (lane.close: with its last chunk, or alone), then its end is the clip
                                hand-off's (ClipHandoff, below: the hook on_closed and closed_ended), `clip` naming the
                                clip it became. A lane that had already dropped one of its chunks (close() False: a
                                gap) ended it `lost` itself: counted lost, never held, never handed off. With no hook
                                (or one that won't take it) the stream ends `lost` once a post the hub answered has
                                carried `closed` and CLOSE_LOST_S has gone by (the sweep, every TICK_S), never in the
                                same post: the hub's GET then answers a listener with {"closed": true} (the audio
                                complete, heard whole), and the player, its end `lost`, counts the clip whose id is its
                                sid as heard (lostHeard: no replay). A stream the hook holds and never ends ends `lost`
                                after CLOSED_HOLD_S (the hub's hold).
                    encrypted   `dropped` at once (never a clip). Its `samples` can exceed the last audio sent (the
                                patch drops what it held): that is not a gap.
                    ignored     (the want left) `lost`; also `dropped` (no part follows: a new call on its recorder)
                The station's own look: a stream whose key is no longer wanted ends `lost` at its next datagram; one
                with no datagram for IDLE_S (its end datagram lost) ends `lost`.

The clip hand-off (#1036 PR 3, ClipHandoff; as the FM lane's mark_clip / settle): the app hands it each P25 transmission
row it makes (App._call / _call_system: the pieces of radio/p25.py split_call) and each call's end, and it ends each
closed stream with what its transmission became:

    clip        the piece(s) whose own transmission is k (Piece.own_tx: the kept turn's; each piece of a cut one),
                {id, offset_s, dur_s}. offset_s is the contract's: the clip's air start minus the stream's `start` (the
                transmission's). A call's transmissions are back to back in its WAV (the gaps between them left out),
                so a clip's air start is placed in its own audio time: its audio start minus the transmission's.
                per_tx on: its part "<call>-t<k>" (id == sid), offset 0 (a held no-ID key-up joined in front: that
                key-up's length before, Call.part_lens, < 0); per_tx log / off (and with on, an emergency or a part not
                taken, all left to the call's end): the call's pieces, "<call>" for a one-piece call, "<call>-t<j>"
                renumbered after a merge, a cut's offset within its transmission (Piece.pos - the transmission's turn
                pos). A fragment carried in front counts at most CARRY_MAX_S (< 0: never more than a key-up).
    dropped     no clip of its own: a fragment in another transmission's clip (a held key-up joined to the next part, a
                silent fragment merged into a neighbour; VOICE_DBFS keeps an announced stream from being one), the
                call's end came and nothing of it became a row (Record off, a tier that records nothing, a reception
                test's), or the transmission was the held key-up dropped at the call's end (Call.parts, no piece)
    lost        the call's end came with rows but none placed for this transmission (an old JSON shape with no
                positions), or nothing came for it within CLOSED_HOLD_S (the sweep)
What a transmission became is kept (MARK_KEEP_S) for its (system, stem, k), whatever the receiver knows of its stream
then, on a wanted talkgroup of a streamed system: a piece that comes before its stream's end datagram, or before the
receiver has read the stream at all (the reader behind), is its end as it closes, and the call's end gives a stream
waiting then the clips its k already got (its own part) before anything else: a stream whose transmission got a clip
ends `clip`, whatever the order of its part, its end datagram and its call's end (its stream again, ".2", too). A call
whose JSON is named otherwise than its parts (Call.part_stem) ends the streams under both stems. Ends
go from the app's thread through closed_ended (the hold let go, the end sent once), never under the hand-off's lock (the
reader calls on_closed under its own).

Where the encoding happens: in the reader thread, as the FM lane encodes on its receiver's reader thread. It is cheap
(about 0.1 ms for 2000 samples: an AGC over 20 ms blocks and the mu-law table, no filter) next to the ~180 ms of audio
each datagram carries, so 8 streams take well under 1% of a core, and the lane's chunk() is a bounded deque under a lock
held for a few dict operations (drop-oldest). The lane's own cap and pause decide admit(); a stream it refuses or cuts
is not encoded again, unless that was as a phones' stream and a console has asked for the channel since (#1291: offered
again, a cut one under a new sid). trunk-recorder is never waited for: the kernel's queue takes bursts (net.unix.max_dgram_qlen
datagrams on Linux), and if the reader falls behind the patch's sendto fails and is counted there.

Counts (stats(), the station's live_audio state; an hourly line, no talkgroup and no radio ID): datagrams, bad ones,
streams announced, never announced (silent), refused, ended by reason.

Nothing here touches the recording path: CallIngest, the per_tx parts and the clips are the same with this on or off.
"""

from __future__ import annotations

import json
import os
import re
import socket
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from sizeup import sourcekeys, tiers
from sizeup.logerr import kind as errkind
from sizeup.radio import trlive
from sizeup.cloud.livelane import NORMAL
from sizeup.radio.liveaudio import CODEC, CODEC_PCM16, TARGET, encode

SOCK = "live.sock"
WANT = "live_want.json"
RCVBUF = 1 << 20                # bytes (Linux caps it at rmem_max; the datagram count is net.unix.max_dgram_qlen's)
RECV_TIMEOUT_S = 0.5            # the reader looks at its stop (and a socket file gone) this often
ANNOUNCE_S = 0.16               # non-silent audio before a stream is announced (a kerchunk never is)
BLOCK_S = 0.02                  # the level is judged per 20 ms
SILENT_DBFS = -50.0             # the AGC: a block under this is silence (a vocoder's silence frames decode to ~0)
VOICE_DBFS = -45.0              # announcing: a 20 ms block over this is voice (= p25.NO_VOICE_DBFS, has_voice: a stream
                                # announced is never a no-voice key-up the ingest merges into a neighbour's clip)
HOLD_S = 1.0                    # before it is announced, at most this much is held (the oldest goes)
IDLE_S = 10.0                   # an announced stream with no datagram this long ends lost (its end datagram lost)
AGAIN_S = 0.25                  # a stream refused for a phone's standing is offered again this often (#1291)
CLOSED_HOLD_S = 180.0           # the hub's hold of a closed stream (cloud/liveaudio.py CLOSED_HOLD_S)
CLOSE_LOST_S = 1.5              # (no hand-off hook) closed, posted, then this long before its end goes as lost
CARRY_MAX_S = 0.3               # (ClipHandoff) a clip's offset at most this far before its stream (p25.SHORT_TURN_S)
MARK_KEEP_S = 60.0              # (ClipHandoff) a piece for a stream not closed yet, or a call's end, kept this long
MARKS_MAX = 512                 # ... at most this many of each
RATE = 8000                     # the only rate streamed (the lane's mulaw8k; nothing resampled)
SIDS_KEPT = 256                 # sids streamed, remembered (a transmission streamed again gets ".2")
TICK_S = 0.5                    # the want thread: the wanted file, the sweeps
RENEW_S = 1.0                   # the wanted file written again when its until moved this far (a renewed lease)
PREF_TTL_S = 1.0                # a talkgroup's Record / tier looked at again this often
REPORT_S = 3600.0
MAX_TRACKED = 64                # streams followed at once (the oldest let go of first)
GAIN_MIN, GAIN_MAX = 0.1, 8.0   # the AGC's range: vocoder audio is level-held by the radio already
SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,79}")    # contracts/schemas/station-live: a stream's sid
_SILENT = 10 ** (SILENT_DBFS / 20)
_VOICE = 10 ** (VOICE_DBFS / 20)


def recorded(prefs, system: str, tg: int) -> bool:
    """The station's gate (R2): Record on, a tier that records (never off / activity), not encrypted. A county
    talkgroup by its own Record switch; another system's only when its file lists it (as CallIngest records it)."""
    s = "" if system in ("", prefs.county) else system
    if prefs.encrypted(tg, s) or (s and not prefs.known(tg, s)) or not prefs.record(tg, s):
        return False
    t = prefs.tier(tg, s)
    return t is None or t in tiers.RECORDED


@dataclass(frozen=True)
class SystemLive:
    key: str            # its name in the keys (p25:<key>:<tg>)
    tr: str             # trunk-recorder's shortName for it
    live: str = "off"
    per_tx: str = "off"

    @property
    def on(self) -> bool:
        return self.live == "on" and self.per_tx == "on"


def systems_of(recorder_dir: str | Path, p25_systems=(), county: str = sourcekeys.COUNTY) -> list[SystemLive]:
    """Every P25 system's live and per_tx switches: the county's from the config.json in recorder_dir, each other's
    from its own (systems.P25System)."""
    from sizeup.radio.systems import live_of, per_tx_of
    out = []
    try:
        conf = json.loads((Path(recorder_dir) / "config.json").read_text())
    except (OSError, ValueError):
        conf = None
    if isinstance(conf, dict):
        mine = conf.get("sizeup") if isinstance(conf.get("sizeup"), dict) else {}
        sy = conf.get("systems") if isinstance(conf.get("systems"), list) else []
        tr = sy[0].get("shortName") if sy and isinstance(sy[0], dict) else None
        out.append(SystemLive(county, str(tr or county), live_of(mine), per_tx_of(mine)))
    for x in p25_systems:
        out.append(SystemLive(x.name, x.name, getattr(x, "live", "off"), getattr(x, "per_tx", "off")))
    return out


def voiced(pcm: np.ndarray, rate: int = trlive.RATE) -> int:
    """Samples in 20 ms blocks (the last may be short) whose level is over VOICE_DBFS."""
    if not len(pcm):
        return 0
    b = max(1, int(rate * BLOCK_S))
    x = pcm.astype(np.float64) / 32768.0
    n = 0
    for i in range(0, len(x), b):
        blk = x[i:i + b]
        if np.sqrt(np.mean(blk * blk)) >= _VOICE:
            n += len(blk)
    return n


class Agc:
    """A slow AGC for 8 kHz vocoder audio (IMBE / AMBE+2: the voice band already, level-held by the radio): the speech
    level followed over the louder 20 ms blocks (silence moves nothing), the gain held to GAIN_MIN..GAIN_MAX and ramped
    across a chunk, a soft knee over 0.6. No filter."""

    def __init__(self, rate: int = trlive.RATE):
        self.block = max(1, int(rate * BLOCK_S))
        self.speech: float | None = None
        self.gain: float | None = None

    def __call__(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, np.float64)
        n = len(x) // self.block
        if n:
            e = np.sqrt((x[:n * self.block].reshape(n, self.block) ** 2).mean(axis=1))
            e = e[e >= _SILENT]
            if len(e):
                lvl = float(np.percentile(e, 90))
                s = self.speech
                self.speech = lvl if s is None else (0.5 * s + 0.5 * lvl if lvl > s else 0.95 * s + 0.05 * lvl)
        g = float(min(max(TARGET / self.speech, GAIN_MIN), GAIN_MAX)) if self.speech else 1.0
        g0 = g if self.gain is None else self.gain
        self.gain = g
        z = x * np.linspace(g0, g, len(x)) if len(x) else x
        knee = 0.6
        a = np.abs(z)
        over = a > knee
        z[over] = np.sign(z[over]) * (knee + (1 - knee) * np.tanh((a[over] - knee) / (1 - knee)))
        return z


def write_want(run_dir: str | Path, tgs: dict[str, list[int]], until: float) -> None:
    """live_want.json, atomically: a temp file in the same directory, fsync, os.replace."""
    d = Path(run_dir)
    fd, tmp = tempfile.mkstemp(prefix=".live_want.", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"until": round(float(until), 3), "tgs": {k: sorted(v) for k, v in sorted(tgs.items())}}, f,
                      separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, d / WANT)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


@dataclass
class _St:
    start: trlive.Start
    key: str                        # p25:<system>:<tg> ("" for a system not streamed)
    system: str                     # the key's system
    t_start: float                  # the transmission's start, epoch s
    next: int                       # the offset the next audio should have
    last: float                     # (monotonic) its last datagram
    skip: bool = False              # never streamed (not wanted, not allowed, not ours): followed only to count it
    announced: bool = False
    refused: bool = False           # the lane refused or cut it: nothing more encoded
    done: bool = False              # ended by the station (no longer wanted): its later datagrams are ignored
    voiced: int = 0                 # non-silent samples seen
    held: list = field(default_factory=list)       # [(offset, int16 array)] before it is announced
    seq: int = 0
    agc: Agc | None = None
    codec: str = CODEC                 # fixed when the stream is announced (the hub's live_pcm16 cap then)
    sent_next: int | None = None    # the offset after the last audio sent (a jump: a seq number skipped)
    sid: str = ""                   # start.sid, or start.sid + ".<n>" for the same transmission streamed again
    phones: bool = False            # (#1291) its key was wanted by phones alone when the lane last took or refused it
    again: bool = False             # refused or cut as a phone's, or for the phones: a console's want offers it again
    tried: float = 0.0              # ... when last refused (monotonic)


class LiveP25:
    """The receiver and the wanted file. sink: the LiveLane (admit / chunk / close / end, on() for the hub's route);
    want: its LiveWant; allowed(system, tg): the gate (recorded); label(system, tg): the talkgroup's name. Both set by
    the hub link (sizeup/cloud/station.py); None: nothing is wanted or streamed."""

    def __init__(self, run_dir: str | Path, systems: list[SystemLive], allowed: Callable[[str, int], bool],
                 label: Callable[[str, int], str] = lambda s, tg: f"TG {tg}", log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic):
        self.dir = Path(run_dir)
        self.systems = list(systems)
        self.by_key = {s.key: s for s in self.systems if s.on}
        self.by_tr = {s.tr: s for s in self.systems if s.on}
        self.allowed, self.label, self.log, self.clock, self.mono = allowed, label, log, clock, mono
        self.sink = None
        self.codec: Callable[[], str] = lambda: CODEC      # the station: pcm16_8k once the hub has live_pcm16
        self.want = None
        # (#1036 PR 3, ClipHandoff.closed) a closed stream's end: True = it ends it later (closed_ended), a dict = this
        # end now, False / None = not taken (lost after CLOSE_LOST_S)
        self.on_closed: Callable[[str, dict], bool | dict] | None = None
        self._lock = threading.Lock()
        self._streams: dict[int, _St] = {}
        self._closed: dict[str, tuple[float, bool]] = {}   # sid -> ((monotonic) closed, its end PR 3's hook's)
        self._sids: dict[str, int] = {}         # sid -> streams under it so far (SIDS_KEPT at most)
        self._pref: dict[tuple[str, int], tuple[float, bool]] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._sock: socket.socket | None = None
        self._ino: int | None = None
        self._written: tuple[dict, float] | None = None
        self._report_at = 0.0
        self._reported: dict = {}
        self.counts = {"datagrams": 0, "bad": 0, "errors": 0, "orphans": 0, "starts": 0, "unwanted": 0,
                       "announced": 0, "never_announced": 0, "refused": 0, "cut": 0, "chunks": 0, "gaps": 0,
                       "overlaps": 0, "closed": 0, "closed_lost": 0, "want_writes": 0, "want_errors": 0,
                       "other_rate": 0, "close_gap": 0, "close_cut": 0}
        self.ends = {"normal": 0, "encrypted": 0, "ignored": 0, "dropped": 0, "unwanted": 0, "idle": 0,
                     "replaced": 0, "stopped": 0}
        self.outcomes = {"clip": 0, "lost": 0, "dropped": 0, "cut": 0}    # (cut: the lane's own end, not ours)
        self.encode_s = 0.0

    # -- the wanted file ---------------------------------------------------------------------------------------------

    def _ok(self, system: str, tg: int) -> bool:
        now = self.mono()
        p = self._pref.get((system, tg))
        if p is None or now - p[0] > PREF_TTL_S:
            try:
                ok = bool(self.allowed(system, tg))
            except Exception:  # noqa: BLE001 - unknown: not streamed
                ok = False
            if len(self._pref) > 4096:
                self._pref.clear()
            p = self._pref[(system, tg)] = (now, ok)
        return p[1]

    def wanted_now(self) -> tuple[dict[str, list[int]], float]:
        """({short_name: [tg]}, seconds the lease has left) to stream now: ({}, 0) for nothing."""
        want, sink = self.want, self.sink
        if want is None or sink is None or not sink.on():
            return {}, 0.0
        keys, left = want.snapshot()
        out: dict[str, list[int]] = {}
        for k in keys:
            got = sourcekeys.P25_KEY.fullmatch(k)
            if got is None:
                continue
            s, tg = self.by_key.get(got["system"]), int(got["tg"])
            if s is not None and self._ok(s.key, tg):
                out.setdefault(s.tr, []).append(tg)
        return ({k: sorted(v) for k, v in out.items()}, left) if out else ({}, 0.0)

    def write_wanted(self, force: bool = False) -> bool:
        """live_want.json when what is wanted changed, or its lease was renewed (RENEW_S). True: written."""
        tgs, left = self.wanted_now()
        now = self.clock()
        until = now + left if tgs else now
        last = self._written
        if not force and last is not None and last[0] == tgs and (not tgs or until - last[1] < RENEW_S):
            return False
        try:
            write_want(self.dir, tgs, until)
        except OSError as e:
            self.counts["want_errors"] += 1
            if self.counts["want_errors"] in (1, 10, 100):
                self.log(f"p25 live: {WANT} not written ({self.counts['want_errors']}): {errkind(e)}")
            return False
        self._written = (tgs, until)
        self.counts["want_writes"] += 1
        return True

    def poke(self) -> None:
        """LiveWant.on_change: the wanted file is looked at now."""
        self._wake.set()

    # -- the socket ---------------------------------------------------------------------------------------------------

    def _bind(self) -> None:
        path = self.dir / SOCK
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF)
        except OSError:
            pass
        s.bind(str(path))
        s.settimeout(RECV_TIMEOUT_S)
        self._sock, self._ino = s, os.stat(path).st_ino

    def _gone(self) -> bool:
        """The socket file was removed or replaced under us (nothing could reach this socket now)."""
        try:
            return os.stat(self.dir / SOCK).st_ino != self._ino
        except OSError:
            return True

    def start(self) -> LiveP25:
        if self._threads:
            return self
        self._stop.clear()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.write_wanted(force=True)               # (a crashed process's file: nothing wanted now)
        self._bind()
        self._report_at = self.mono() + REPORT_S
        self._reported = self._totals()
        self._threads = [threading.Thread(target=self._rx, name="p25-live-rx", daemon=True),
                         threading.Thread(target=self._tick_loop, name="p25-live-want", daemon=True)]
        for t in self._threads:
            t.start()
        self.log(f"p25 live: on for {', '.join(sorted(self.by_key))}: {self.dir / SOCK}")
        return self

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=2.0)
        self._threads = []
        with self._lock:
            for st in list(self._streams.values()):
                if st.announced and not st.refused and not st.done:
                    self._lane_end(st, "lost", "stopped")
            self._streams.clear()
            for sid in self._closed:
                if self.sink is not None:
                    self.sink.end(sid, {"outcome": "lost", "clips": []})
            self._closed.clear()
        self._written = None
        try:
            write_want(self.dir, {}, self.clock())
        except OSError:
            pass
        s, self._sock = self._sock, None
        if s is not None:
            s.close()
            try:
                if os.stat(self.dir / SOCK).st_ino == self._ino:
                    os.unlink(self.dir / SOCK)
            except OSError:
                pass

    def _rx(self) -> None:
        """The one reader: a datagram at a time, never dies."""
        while not self._stop.is_set():
            s = self._sock
            try:
                buf = s.recv(trlive.MAX_DATAGRAM + 1)
            except socket.timeout:
                if self._gone() and not self._stop.is_set():
                    self._rebind()
                continue
            except Exception as e:  # noqa: BLE001 - a socket in a bad way: bound again
                if self._stop.is_set():
                    break
                self._failed(e)
                self._stop.wait(0.2)
                self._rebind()
                continue
            self.feed(buf)

    def _rebind(self) -> None:
        old = self._sock
        try:
            self._bind()
            self.log("p25 live: the socket was bound again")
        except OSError as e:
            self._failed(e)
            return
        if old is not None:
            old.close()

    def _tick_loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(TICK_S)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the want thread never dies either
                self._failed(e)

    def tick(self) -> None:
        """The want thread's turn: the wanted file, the streams gone quiet, the closed ones held too long, the hour."""
        self.write_wanted()
        self.sweep()
        if self.mono() >= self._report_at:
            self._report_at = self.mono() + REPORT_S
            self.report()

    # -- the datagrams --------------------------------------------------------------------------------------------------

    def feed(self, buf: bytes) -> None:
        """One datagram (the reader's). Never raises."""
        self.counts["datagrams"] += 1
        try:
            d = trlive.decode(buf)
        except Exception:  # noqa: BLE001 - BadDatagram, or anything else: counted, skipped
            self.counts["bad"] += 1
            return
        try:
            with self._lock:
                self._take(d)
        except Exception as e:  # noqa: BLE001
            self._failed(e)

    def _failed(self, e: Exception) -> None:
        self.counts["errors"] += 1
        if self.counts["errors"] in (1, 10, 100, 1000):
            self.log(f"p25 live: error ({self.counts['errors']}): {errkind(e)}")

    def _take(self, d) -> None:
        if isinstance(d, trlive.Start):
            return self._start(d)
        st = self._streams.get(d.id)
        if st is None:
            self.counts["orphans"] += 1
            return
        st.last = self.mono()
        if isinstance(d, trlive.Audio):
            self._audio(st, d)
        else:
            self._end(st, d)

    def _start(self, d: trlive.Start) -> None:
        old = self._streams.pop(d.id, None)
        if old is not None:
            self._let_go(old, "replaced")            # (the README: a start with a known id replaces that stream)
        s = self.by_tr.get(d.system)
        key = sourcekeys.p25(s.key, d.tg) if s is not None else ""
        st = _St(d, key, s.key if s is not None else "", d.start_time_ms / 1000.0, d.offset, self.mono())
        self.counts["starts"] += 1
        if d.rate != RATE:
            st.skip = True                           # (mulaw8k with nothing resampled: never another rate)
            self.counts["other_rate"] += 1
        elif s is None or not self._wanted(st):
            st.skip = True
            self.counts["unwanted"] += 1
        else:
            n = self._sids.get(d.sid, 0)
            st.sid = d.sid if not n else f"{d.sid}.{n + 1}"
            if not SID.fullmatch(st.sid):
                st.skip = True
                self.counts["unwanted"] += 1
        self._streams[d.id] = st
        if len(self._streams) > MAX_TRACKED:
            for x in sorted(self._streams.values(), key=lambda x: x.last)[:len(self._streams) - MAX_TRACKED]:
                del self._streams[x.start.id]
                self._let_go(x, "idle")

    def _wanted(self, st: _St) -> bool:
        want, sink = self.want, self.sink
        return (want is not None and sink is not None and bool(st.key) and want.wants(st.key)
                and self._ok(st.system, st.start.tg))

    def _is_phones(self, key: str) -> bool:
        level = getattr(self.sink, "standing", None)
        return level is not None and 0 < level(key) < NORMAL

    def _offer_again(self, st: _St, a: trlive.Audio) -> None:
        """(#1291) A console took up a phones' key mid-transmission: its stream from this audio on (a cut one's under a
        new sid: the hub takes no more under the old one)."""
        level = getattr(self.sink, "standing", None)
        if level is None or level(st.key) < NORMAL or self.mono() - st.tried < AGAIN_S or not self._wanted(st):
            return
        n = self._sids.get(st.start.sid, 0)
        sid = st.start.sid if not n else f"{st.start.sid}.{n + 1}"
        if not SID.fullmatch(sid):
            return
        st.sid, st.refused, st.announced, st.seq, st.sent_next = sid, False, False, 0, None
        st.held = []

    def _audio(self, st: _St, a: trlive.Audio) -> None:
        if st.refused and st.again and not (st.skip or st.done):
            self._offer_again(st, a)
        if st.skip or st.refused or st.done:
            return
        if a.offset < st.next:
            self.counts["overlaps"] += 1             # (audio it already has: never twice)
            return
        if a.offset > st.next:
            self.counts["gaps"] += 1                 # a datagram lost before it: t0 says where this one is
        st.next = a.offset + a.n
        if not a.n:
            return
        pcm = np.frombuffer(a.pcm, "<i2")
        if not st.announced:
            st.voiced += voiced(pcm, st.start.rate)
            st.held.append((a.offset, pcm))
            excess = sum(len(x) for _o, x in st.held) - int(HOLD_S * st.start.rate)
            while excess > 0 and st.held:
                o, x = st.held[0]
                if len(x) <= excess:
                    st.held.pop(0)
                    excess -= len(x)
                else:
                    st.held[0] = (o + excess, x[excess:])
                    excess = 0
            if st.voiced >= int(ANNOUNCE_S * st.start.rate):
                self._announce(st)
            return
        if not self._wanted(st):
            self._lane_end(st, "lost", "unwanted")   # no longer wanted (or its Record switched off): the clip plays
            st.done = True
            return
        self._send(st, a.offset, pcm)

    def _announce(self, st: _St) -> None:
        held, st.held = st.held, []
        if not self._wanted(st):
            st.skip = True
            self.counts["unwanted"] += 1
            return
        d = st.start
        meta = {"sid": st.sid, "kind": "p25", "key": st.key, "source": st.key, "system": st.system,
                "channel": str(self.label(st.system, d.tg) or f"TG {d.tg}")[:60], "talkgroup": d.tg,
                "start": round(st.t_start, 3), "provisional": False, "emergency": bool(d.emergency)}
        st.phones = self._is_phones(st.key)
        if self.sink is None or not self.sink.admit(meta):
            st.refused, st.tried = True, self.mono()
            st.again = st.again or st.phones or bool(getattr(self.sink, "blames_phones", lambda: False)())
            self.counts["refused"] += 1
            return
        st.announced, st.agc = True, Agc(d.rate)
        try:
            st.codec = CODEC_PCM16 if self.codec() == CODEC_PCM16 else CODEC
        except Exception:  # noqa: BLE001 - never breaks the receiver
            st.codec = CODEC
        self.counts["announced"] += 1
        self._sids[d.sid] = self._sids.get(d.sid, 0) + 1
        while len(self._sids) > SIDS_KEPT:
            del self._sids[next(iter(self._sids))]
        for off, x in held:
            if st.refused:
                break
            self._send(st, off, x)

    def _send(self, st: _St, offset: int, pcm: np.ndarray) -> None:
        rate = st.start.rate
        if st.sent_next is not None and offset > st.sent_next:
            st.seq += 1                              # audio lost before this (a datagram dropped): a gap in seq too
        st.sent_next = offset + len(pcm)
        for i in range(0, len(pcm), trlive.MAX_SAMPLES):
            x = pcm[i:i + trlive.MAX_SAMPLES]
            t = time.perf_counter()
            data = encode(st.agc(x.astype(np.float64) / 32768.0), st.codec)
            self.encode_s += time.perf_counter() - t
            doc = {"seq": st.seq, "t0": round(st.t_start + (offset + i) / rate, 3),
                   "ms": max(1, int(round(len(x) * 1000 / rate))), "codec": st.codec, "data": data}
            st.seq += 1
            phones = self._is_phones(st.key)
            if self.sink is None or not self.sink.chunk(st.sid, doc):
                st.refused = True                    # (the lane cut it, or the hub stopped it: its end is the lane's)
                st.again = st.phones or bool(getattr(self.sink, "gave_way", lambda _s: False)(st.sid))
                st.tried = self.mono()
                self.counts["cut"] += 1
                return
            st.phones = phones
            self.counts["chunks"] += 1

    def _end(self, st: _St, e: trlive.End) -> None:
        del self._streams[e.id]
        if st.skip or st.done:
            return
        if not st.announced:
            if not st.refused:
                self.counts["never_announced"] += 1  # a kerchunk, or no voice at all
            return
        if st.refused:
            return
        if e.reason == "normal":
            self.ends["normal"] += 1
            ours = self.sink.closed_age(st.sid) is not None
            if not self.sink.close(st.sid):
                # a chunk of it already dropped (a gap: the lane ended it lost), or no longer the lane's (cut at its
                # cap, stopped by the hub: its end the lane's): never closed, never handed off, never held
                self.counts["close_gap" if ours else "close_cut"] += 1
                self.outcomes["lost" if ours else "cut"] += 1
                return
            self.counts["closed"] += 1
            taken: bool | dict = False
            hook = self.on_closed
            if hook is not None:
                d = st.start
                try:
                    taken = hook(st.sid, {"key": st.key, "system": st.system, "stem": d.stem, "k": d.k,
                                          "start": st.t_start, "offset": d.offset, "samples": e.samples})
                except Exception as x:  # noqa: BLE001
                    self._failed(x)
            if isinstance(taken, dict):              # its end known already: now (no hold)
                self.outcomes[taken["outcome"]] = self.outcomes.get(taken["outcome"], 0) + 1
                self.sink.end(st.sid, taken)
                return
            # held either way: the hook's end, or, with none, lost once `closed` has gone out on its own (sweep)
            self._closed[st.sid] = (self.mono(), bool(taken))
        elif e.reason == "encrypted":
            self._lane_end(st, "dropped", "encrypted")   # never a clip (its samples may exceed what was sent)
        else:
            self._lane_end(st, "lost", e.reason)

    def _lane_end(self, st: _St, outcome: str, reason: str | None) -> None:
        if reason is not None:
            self.ends[reason] += 1
        self.outcomes[outcome] += 1
        if self.sink is not None:
            self.sink.end(st.sid, {"outcome": outcome, "clips": []})

    def _let_go(self, st: _St, reason: str) -> None:
        """A stream no datagram will finish: ended lost if it was streaming, else counted."""
        if st.announced and not st.refused and not st.done:
            self._lane_end(st, "lost", reason)
        elif not st.announced and not st.skip and not st.refused:
            self.counts["never_announced"] += 1

    def sweep(self) -> None:
        """Streams with no datagram for IDLE_S (their end lost): ended lost. A closed one: with no hand-off hook, ended
        lost CLOSE_LOST_S after a post the hub answered carried its `closed` (never in that post); with one, lost after
        CLOSED_HOLD_S if its end never came."""
        now = self.mono()
        with self._lock:
            for k, st in list(self._streams.items()):
                if now - st.last > IDLE_S:
                    del self._streams[k]
                    self._let_go(st, "idle")
            for sid, (at, hooked) in list(self._closed.items()):
                age = self.sink.closed_age(sid) if self.sink is not None else None
                if age is None:
                    del self._closed[sid]            # not the lane's any more (cut, stopped, ended): nothing to send
                elif not hooked and age >= CLOSE_LOST_S:
                    del self._closed[sid]
                    self.outcomes["lost"] += 1
                    self.sink.end(sid, {"outcome": "lost", "clips": []})
                elif now - at > CLOSED_HOLD_S:
                    del self._closed[sid]
                    self.counts["closed_lost"] += 1
                    self.outcomes["lost"] += 1
                    self.sink.end(sid, {"outcome": "lost", "clips": []})

    def closed_ended(self, sid: str, end: dict | None = None) -> bool:
        """(#1036 PR 3) A closed stream's end: no longer held here, and `end` ({outcome, clips}) sent, once. False: not
        held (never closed here, or already ended: the hold ran out, stopped, cut): nothing sent."""
        with self._lock:
            if self._closed.pop(sid, None) is None:
                return False
            if end is not None:
                self.outcomes[end["outcome"]] = self.outcomes.get(end["outcome"], 0) + 1
                if self.sink is not None:
                    self.sink.end(sid, end)
            return True

    def keeps(self, system: str, tg: int) -> bool:
        """(ClipHandoff) A talkgroup whose transmissions' clips are kept for their streams: a system streamed here, its
        key wanted now (nothing wanted: nothing kept)."""
        want = self.want
        return system in self.by_key and want is not None and bool(want.wants(sourcekeys.p25(system, tg)))

    # -- counts -------------------------------------------------------------------------------------------------------

    def _totals(self) -> dict:
        return {**self.counts, **{f"end_{k}": v for k, v in self.ends.items()}}

    def report(self) -> None:
        """The hourly line: counts only (no talkgroup, no radio ID); nothing in an hour with no datagram."""
        now, was = self._totals(), self._reported
        self._reported = now
        d = {k: now[k] - was.get(k, 0) for k in now}
        if not d["datagrams"]:
            return
        ends = ", ".join(f"{d[f'end_{k}']} {k}" for k in self.ends if d[f"end_{k}"]) or "none"
        self.log(f"p25 live: last hour: {d['datagrams']} datagrams ({d['bad']} bad), {d['announced']} streams "
                 f"announced, {d['never_announced']} never announced (silent), {d['refused']} refused; ended: {ends}")

    def stats(self) -> dict:
        with self._lock:
            open_ = sum(1 for s in self._streams.values() if s.announced and not s.refused and not s.done)
            held = len(self._closed)
        return {**self.counts, "ends": dict(self.ends), "outcomes": dict(self.outcomes), "streams": open_,
                "closed_held": held, "encode_ms": round(self.encode_s * 1000, 1),
                "systems": sorted(self.by_key), "want": self._written[0] if self._written else {}}


def make(recorder_dir: str | Path, p25_systems, prefs, log: Callable[[str], None] = print,
         run_dir: str | Path | None = None) -> LiveP25 | None:
    """The station's receiver, or None when no system has live "on" and per_tx "on" (nothing to stream)."""
    from sizeup.radio.trunkrecd import LIVE_DIR
    systems = systems_of(recorder_dir, p25_systems, prefs.county)
    if not any(s.on for s in systems):
        return None
    return LiveP25(run_dir or LIVE_DIR, systems, lambda s, tg: recorded(prefs, s, tg),
                   lambda s, tg: prefs.name(tg, "" if s == prefs.county else s), log)


# -- the clip hand-off (#1036 PR 3; the module's doc) ----------------------------------------------------------------

def clip_marks(call, pieces, rate: int = 16000) -> dict[int, list[dict]]:
    """{transmission k: [{id, offset_s, dur_s}]}: the clips the call's pieces (radio/p25.py split_call, those that
    became rows) give each of its transmissions; [] for one that is only a fragment in another's piece (a held key-up
    joined to the next part, a silent fragment merged into a neighbour: no clip of its own, its stream ends dropped). A
    stream gets a clip only from the pieces of its own transmission (Piece.own_tx; each piece of a cut one). call: a
    radio/p25.py Call (part / part_tx / part_lens / turns); pieces: its Pieces (id, audio, tx, own_tx, pos); rate: their
    audio's. A transmission the pieces can't place (no positions) is left out."""
    out: dict[int, list[dict]] = {}

    def add(k: int, cid: str, off: float, dur: float) -> None:
        off = max(off, -CARRY_MAX_S)                 # (a fragment carried in front: never more than a key-up)
        out.setdefault(k, []).append({"id": cid, "offset_s": round(off, 3) + 0.0, "dur_s": round(max(0.0, dur), 3)})

    if getattr(call, "part", None) is not None:
        txs = tuple(call.part_tx or (call.part,))
        lens = tuple(getattr(call, "part_lens", ()) or ())
        own = call.part
        for pc in pieces:
            # its transmissions are back to back: its own one starts where the ones held in front of it end
            i = txs.index(own) if own in txs else 0
            before = sum(float(n) for n in lens[:i]) if len(lens) == len(txs) else 0.0
            add(own, pc.id, -before, len(pc.audio) / rate)
        for k in txs:
            if k != own:
                out.setdefault(k, [])
        return out
    starts: dict[int, float] = {}
    turns = list(getattr(call, "turns", ()) or ())
    if not (len(turns) > 1 and all(t.pos <= 0 for t in turns)):
        for t in turns:
            if t.tx >= 0:
                starts[t.tx] = min(starts.get(t.tx, t.pos), t.pos)
    owners = {getattr(pc, "own_tx", -1) for pc in pieces}
    for pc in pieces:
        k = getattr(pc, "own_tx", -1)
        if pc.pos is None or k < 0:
            continue                                 # (not placed: its streams get nothing here, lost at the end)
        if k in starts:
            add(k, pc.id, pc.pos - starts[k], len(pc.audio) / rate)
        for x in pc.tx:
            if x >= 0 and x not in owners:
                out.setdefault(x, [])                # a fragment in this piece: no clip of its own
    for v in out.values():
        v.sort(key=lambda c: c["offset_s"])
    return out


def _end_of(clips: list) -> dict:
    return {"outcome": "clip", "clips": clips} if clips else {"outcome": "dropped", "clips": []}


class ClipHandoff:
    """The P25 streams' ends (the module's doc): LiveP25.on_closed for a stream as it closes, and call() from the app
    for each transmission's rows and each call's end. Never raises into either."""

    def __init__(self, rx: LiveP25, mono: Callable[[], float] | None = None):
        self.rx = rx
        self.mono = mono or rx.mono
        rx.on_closed = self.closed
        self._lock = threading.Lock()
        self._waiting: dict[tuple[str, str, int], dict[str, float]] = {}   # closed, no clip yet: (system, stem, k) ->
        #                                                                      {sid: when}
        self._marks: dict[tuple[str, str, int], tuple[float, list]] = {}   # what each transmission became, kept
        #                                                                      MARK_KEEP_S for a stream ending later
        self._done: dict[tuple[str, str], tuple[float, str, frozenset]] = {}   # a call's end: (at, outcome, parts)
        self.counts = {"early": 0, "errors": 0}     # (the outcomes sent: the receiver's)

    def _prune(self, now: float) -> None:
        for d, keep in ((self._marks, MARK_KEEP_S), (self._done, MARK_KEEP_S)):
            while d and (len(d) > MARKS_MAX or now - next(iter(d.values()))[0] > keep):
                del d[next(iter(d))]
        for key in [x for x, v in self._waiting.items() if all(now - at > CLOSED_HOLD_S + 10 for at in v.values())]:
            del self._waiting[key]                   # (the receiver's sweep ended them lost)

    def closed(self, sid: str, info: dict) -> bool | dict:
        """LiveP25.on_closed (the reader's thread, its lock held: nothing here calls back into it)."""
        key = (str(info.get("system", "")), str(info.get("stem", "")), int(info.get("k", -1)))
        now = self.mono()
        with self._lock:
            self._prune(now)
            m = self._marks.get(key)
            if m is not None:                        # (its transmission's clip came first: kept for it, and for a
                self.counts["early"] += 1            # stream of it again)
                return _end_of(m[1])
            d = self._done.get(key[:2])
            if d is not None:                        # (its call is in, nothing of it was this transmission's)
                return {"outcome": "dropped" if key[2] in d[2] else d[1], "clips": []}
            self._waiting.setdefault(key, {})[sid] = now
            return True

    def call(self, system: str, call, pieces) -> None:
        """App: the call's rows were made (pieces: those that became rows; a part's, or the call's end's), or the call's
        end made none (pieces empty). Its streams' ends go now."""
        try:
            marks = clip_marks(call, list(pieces))
            # its streams are named by the parts' stem; a call JSON named otherwise (its first start stepped:
            # CallIngest._join_parts, Call.part_stem) covers both
            stems = list(dict.fromkeys(x for x in (str(call.id), str(getattr(call, "part_stem", "") or "")) if x))
            # kept for a stream not closed yet, or not even read yet (the reader behind): asked before the hand-off's
            # lock (the receiver's want; a stream that closes meanwhile is in _waiting)
            keep = self.rx.keeps(system, int(getattr(call, "talkgroup", -1)))
            ends = self._take(system, call, stems, marks, keep, bool(pieces))
            for sid, end in ends:
                self.rx.closed_ended(sid, end)
        except Exception as e:  # noqa: BLE001 - the recording path never waits on live
            self.counts["errors"] += 1
            self.rx._failed(e)

    def _take(self, system: str, call, stems: list[str], marks: dict[int, list], keep: bool,
              made: bool) -> list[tuple[str, dict]]:
        now, ends = self.mono(), []
        with self._lock:
            self._prune(now)
            for stem in stems:
                for k, clips in marks.items():
                    key = (system, stem, k)
                    old = self._marks.get(key)
                    if old is not None and old[1] and not clips:
                        clips = old[1]               # (a clip of its own came already: never undone by a later [])
                    w = self._waiting.pop(key, None)
                    if w:
                        ends += [(sid, _end_of(clips)) for sid in w]
                    if keep or old is not None:      # (for a stream that closes later, or is read later)
                        self._marks.pop(key, None)
                        self._marks[key] = (now, clips)
                if getattr(call, "part", None) is None:  # the call's end: nothing more comes for it
                    outcome, parts = ("lost" if made else "dropped"), frozenset(getattr(call, "parts", ()) or ())
                    for key in [x for x in self._waiting if x[:2] == (system, stem)]:
                        m = self._marks.get(key)
                        if m is not None:            # (its own part's clip, kept: never lost for want of the end's)
                            ends += [(sid, _end_of(m[1])) for sid in self._waiting.pop(key)]
                            continue
                        # (a transmission taken as a part with no clip of its own: the held key-up dropped at the end)
                        o = "dropped" if key[2] in parts else outcome
                        for sid in self._waiting.pop(key):
                            ends.append((sid, {"outcome": o, "clips": []}))
                    self._done[(system, stem)] = (now, outcome, parts)
        return ends
