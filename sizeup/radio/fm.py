"""Narrowband FM channel: rtl_fm -> 16 kHz audio -> noise squelch -> transmissions.

FM squelch works the opposite way to AM: with no carrier the discriminator puts out loud hiss
across the whole audio band; a carrier "quiets" it. So we watch the energy above the voice
band (4-7.5 kHz): the hiss level is learned as the 80th percentile of the last minute (a quiet
paging channel is idle most of the time), and the squelch opens when that band drops
`open_db` below it, closing again `close_db` below (hysteresis) after a short hang.

Paging channels (South 2, a simulcast system) fade: simulcast nulls and a weak antenna put short
quieting dips in the middle of a page. There a transmission that has had tones or speech in it gets
a longer hang (`hang_s`), and for `continue_s` after it closes the squelch reopens at the close
threshold, not `open_db`; what comes back in that window is marked as a continuation (Segment.cont)
and joined to the page it belongs to (radio/page.py PageHold). GitHub #61.

Nothing keeps it open on its own (GitHub #116): a squelch open 30 s with nothing in the voice band (no tones,
speech or data, only hiss or a dead carrier) closes and relearns the hiss reference from that level; a
continuation only opens another window if it had something of its own, and never once the page and its
continuations span 2 minutes. A channel still open without a break after STUCK_S is reported ("stuck":
NfmReceiver.status, logged once).

Noise openings: one frame at open_db opens the squelch and the hang holds it 0.4 s, but under min_open_s of carrier
(first frame at open_db to the last at close_db) nothing is kept. Such an open is not "keyed" (NoiseSquelch.keyed: what
the live "talking" indicator waits for, radio/tap.py) and is counted (short_per_min: the squelch chattering on noise).
open_db, close_db and min_open_s are per channel, set live (NfmReceiver.set_squelch; Settings > Radios > Squelch).

Key-ups (keyups = "traffic" | "paging", by the channel's kind: config.ChannelCfg). The hang bridges any drop under it,
so two units talking back to back (A unkeys, B keys 0.1-0.45 s later) came out as one transmission: one clip, one
transcript, A's and B's IDs on one row (FG1 2026-10-08 to 11-17: 16 of 809 transmissions carried two radios' IDs, all
1.3-7.7 s long). With keyups set, an open transmission is cut where its carrier dropped, without waiting out the hang,
once what came back is a new key-up rather than a fade:

    gap      gone (under FULL_DB: hiss, not a sag under close_db) for at least split_s (traffic 0.2 s), then back
             RETURN_FRAMES (0.15 s) at close_db with a frame at open_db (a carrier that would open the squelch by itself). Of the 110 drops found inside FG1's
             clips, 107 were under 0.2 s (picket-fencing, a body turning): those stay one key-up, as before.
    id       under close_db SHORT_GAP_FRAMES (0.1 s) or more, and an MDC-1200 / FleetSync burst at the start of what
             came back (a pre-ID, nothing said before it) or just before the drop (a post-ID, nothing said after it).
    level    under close_db 0.1 s or more, and every frame of the carrier back jump_db (traffic 10, = drop_db) over this
             transmission's own quieting: another, stronger transmitter. Upward only: a carrier back weaker is as
             often a fade recovering as another radio (a gap or an ID still cuts it).

A cut needs speech or an ID burst before it (a dead carrier, or flutter before an APX's late pre-ID, is no key-up of its
own: it stays with what follows), and is held until the new carrier has min_open_s of its own: a reply that ends sooner
stays in the transmission, as without key-ups (no blip row, nothing lost); the piece before is delivered that much
later. A piece
that came from a cut is never dropped as a background carrier (drop_db's rise and background rules keep it).

Paging (South 2) is off by default (config: jump_db 0): a simulcast page fades to hiss and comes back stronger mid-page
(a fade inside a tone, mid-message, a continuation +13 dB), and a page must stay whole, on the same frames, for the
pre-alert. Set jump_db on a paging channel and only the level rule applies, upward, and only across a drop longer than
the short hang (HANG_FRAMES) with no tone ringing into it; never a gap or an ID. A transmission back in the
continuation window that passes it is a transmission of its own (Segment.cont stays False). Every piece is its own
Segment; Segment.split / prev_start / first_start link it to the piece before and to the first piece of the recording,
which ends with reason "key-up".

One rtl_fm per channel; if it dies, stalls or the dongle is unplugged, the loop restarts it
with backoff, forever (same pattern as shortfinal's receivers).

A finished transmission is handed off the reader (SegmentWorkers): the thread that reads rtl_fm's pipe only feeds the
squelch and the live tap (radio/tap.py: the talker, the emergency alarm, a page going out), and each channel's own
worker thread runs on_segment (App._segment: the ID decode of the whole transmission, its clip) in the order the
transmissions ended. A 2-minute transmission took about 1 s there on a fast PC (about 4 s on the station's i5), while
rtl_fm's pipe holds about 2 s of audio: the reader stalled and audio could be lost with the carrier up.

A processing error never ends the reader (radio/readerguard.py): only rtl_fm's end or a stop does. The open
transmission is closed (what was heard kept if it can be, else dropped with the reason logged), the squelch starts
over, the error is logged and counted (status: errors, faulted at readerguard.FAULT_N a minute) and reading goes on.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from sizeup.channels import static_db
from sizeup.procenv import child_env
from sizeup.radio.readerguard import ReaderErrors

RATE = 16000
FRAME = RATE // 20             # 50 ms
HISTORY_FRAMES = 20 * 60       # hiss reference: last minute
LEARN_FRAMES = 40              # 2 s before the squelch may open
HANG_FRAMES = 8                # carrier may flicker for 0.4 s inside one transmission
MIN_FRAMES = 6                 # under 0.3 s of carrier: not worth keeping (min_open_s: per channel)
OPEN_DB, CLOSE_DB = 10.0, 6.0  # quieting to open / to stay open (per channel: Settings > Radios > Squelch)
MIN_OPEN_S = MIN_FRAMES * FRAME / RATE   # 0.3 s
SHORT_WINDOW_S = 300.0         # short opens (closed with nothing kept) counted over the last 5 min, per minute
DATA_SHARE = 0.75              # a frame with this much of its voice-band energy at 1000-2100 Hz ...
DATA_OVER_DB = 15.0            # ... and this far over the dead air is an MDC-1200 data burst
EDGE_SEARCH = 20               # look for a burst within 1 s of either end of the carrier (PCFD's APX
                               # 6000s send it 0.3-0.8 s in, 2026-10-07; 0.3 s missed every one)
# A PTT-ID is the first thing on the carrier (pre-ID: only dead air before it) or the last (post-ID: the PTT is
# already released, only dead air after it). A vowel can pass the data rule too (pre-emphasised, most of an "eh" is
# at 1.5-2 kHz): FG1 2026-10-14 16:14, every clip of a conversation ended mid-word ("... conferences from 4th"),
# the speech after a vowel in its last second cut off with it. Data-like frames with this much speech between them
# and the carrier's edge are left in the transmission (an ID in them is still decoded from the audio).
SPEECH_DB = 8.0                # a speech frame: voice band this far over the dead air (speech_seconds' margin) ...
EDGE_SPEECH_FRAMES = 2         # ... 0.1 s of them between a data-like run and the edge: not a PTT-ID
MAX_FRAMES = 20 * 120          # split anything over 2 minutes (a long page is ~30-60 s)
STALL_S = 5.0
SEG_BEHIND = 4                 # a channel's finished transmissions waiting for its worker: logged from this many ...
SEG_QUEUE_MAX = 64             # ... and the reader waits for the worker at this many (never one dropped)
STUCK_S = 120.0                # open continuously this long: shown as "open 4:12 (stuck?)", logged once (#116)
HF_BAND = (4000.0, 7500.0)
# A second, weaker carrier on a simplex channel. FG1 2026-10-07 17:17-17:21: PCFD radios quiet the
# receiver ~40 dB; something else on the frequency (no tone, pulsing ~1 Hz) held it at 21-28 dB for
# 20-30 s at a time, so short key-ups were logged as 21-28 s and real key-ups were buried inside.
# With drop_db set, a transmission also ends when quieting falls this far under the level it opened
# at, and while that background stays the squelch only opens for something this much stronger.
LEVEL_FRAMES = 6               # a transmission's level: median quieting over its first 0.3 s
EDGE_DB = 3.0                  # the cut between the two carriers: where quieting reaches the weaker one's
                               # level (+ this), so an MDC burst at the edge stays with its transmission
RISE_FRAMES = 3                # a stronger carrier inside an open one: this long (0.15 s) to count
BACKGROUND_FRAMES = 80         # 4 s with no PTT-ID and no speech: the background itself (it opened the
BACKGROUND_SPEECH_S = 0.3      # squelch on its own at 17:17 and 17:20); dropped, and kept as the floor.
BACKGROUND_STEP = 10           # Looked for every 0.5 s over the last 4 s, not just once 4 s after opening
                               # (FG1 2026-10-08 16:32: E63 keyed up, MDC ID 6301, and the background came
                               # straight in after it; RX stayed lit 51 s. Checked over everything since
                               # opening, the ID made all of it "not background"). The key-up is kept.
REOPEN_FRAMES = 20             # closed on a background carrier: the last 1 s is watched for an MDC ID or
REOPEN_STEP = 5                # speech (someone keyed silently, then talked), every 0.25 s
VOICE_BAND = (300.0, 3000.0)
# Paging: the longer hang and the continuation window (GitHub #61, South 2 2026-10-13 13:04: a page cut
# after the second read of the address, its "60 Control ... time out" never recorded).
CONTENT_DB = 10.0              # a frame whose voice-band energy is this far over its own 4-7.5 kHz energy
CONTENT_FRAMES = 6             # carries tones or speech (so does one over its own dead air: content_mask's floor
                               # rules, below); 0.3 s of those: the long hang applies
CONT_FRAMES = 3                # in the continuation window, 0.15 s at the close threshold reopens
CHAIN_S = MAX_FRAMES * FRAME / RATE   # a page and its continuations: no window once they span 2 minutes
# Held open with nothing on it (GitHub #116, South 2 on the station PC: "● RX" all the time). The idle hiss
# is only learned while the squelch is closed, so anything that sat steadily above close_db relative to it
# (a hiss level learned high, a weak unmodulated carrier or a PC spur on the antenna, noise after a page
# had opened the long hang) held the squelch open with the reference frozen: split every 2 minutes and
# reopened at once. An open squelch with nothing in the voice band over the hiss band for STEADY_FRAMES is
# not a transmission: it ends where the content did, and the hiss reference is relearned from what held it. On a
# paging channel a strong keyed carrier with nothing on it (over the static line, sizeup/channels.py) is kept as a
# recording of its own (its first 30 s), never thrown away unheard; every hold is logged by the receiver. Relearned
# from a carrier, the reference would hide a page keyed on it later (or just after it goes): so the carrier is watched
# against the old reference while it lasts, and tones or speech on it open a transmission (_watch_carrier).
STEADY_FRAMES = 20 * 30        # 30 s with no tones, speech or data
PRE_CONTENT_FRAMES = 4         # a transmission opened by content on a held carrier starts 0.2 s before it
CARRIER_ROW_S = 600.0          # a strong carrier with nothing on it: one recording per channel this often at most
STEADY_DB = 3.0                # content: voice-band energy this far over the frame's own 4-7.5 kHz energy.
                               # Hiss is flat or falls toward the voice band (0 dB or under); voice under a
                               # weak carrier (8 dB of quieting, test_long_page_with_quieting_dips) 2-8 dB.
# ... or measured against the transmission's own dead air (content_mask). rtl_fm's audio is not de-emphasised, so a dead
# carrier's noise rises with frequency: its voice band reads ~8 dB under its 4-7.5 kHz band in theory, an estimated 0-6
# dB under on South 2. STEADY_DB alone put the bar for content up to ~11 dB over dead air, and weak speech (7-15 dB over
# its own dead air on real South 2 pages) and tones on a carrier at 9-13 dB of quieting never reached it: a weak carrier
# held for minutes at ~10 dB was cut every 30 s as "no tones or speech" and thrown away. A frame is also content when:
# - its voice band is SPEECH_DB over the transmission's dead air (the FLOOR_PCT percentile of its frames' voice band, as
#   speech_frames / data_frames / voice_floor_db take it), on the carrier (close_db), not under HF_GUARD_DB against its
#   own 4-7.5 kHz band, and risen RISE_DB more than that band has over its own dead air: hiss rising as a carrier fades
#   rises in both bands alike, and is flat at most (a flat hiss reads 0 +- 0.7 dB a frame: the guard alone passes
#   ~40 % of it); speech and tones rise in the voice band only;
# - or it is a tone: TONE_SHARE of its voice band within +-25 Hz of the band's peak, TONE_OVER_DB over that dead air,
#   holding its bin (+-1) TONE_RUN_FRAMES in a row (a sweep never does), and not a line that persists (_Lines). A
#   whistle, a beat note or a CTCSS tone's leakage at a constant level is the dead air itself, never over it; but one
#   whose level swings (a beat pulsing, a line +-30 %) or that sweeps sits on the floor at its low and over it at its
#   high. So a tone counts only while its bin's episode (the bin heard with gaps under LINE_GAP_S) is within
#   TONE_MAX_S in all and TONE_SPAN_S from first to last, in this transmission (and the page it continues, or the held
#   carrier it opened on: that carrier's own frames, never a page's before it). A page's tones are 1-12 s, keyed again
#   only after a message, and South 2's periodic 990 Hz is 4.7 s: never gated. A swinging, pulsing or sweeping line
#   never goes away that long: the 30 s rule (_recheck) takes its frames back. A tonal frame is never speech.
#   No HF guard on a tone: one on a weak carrier can read under its hiss band.
# A second carrier beating with ours demodulates broadband (no line) and, pulsing, can pass the speech rule for good:
# on a paging channel two minutes of only the floor rule's speech is cut as a carrier, not a recording (feed: storm),
# unless it goes straight on from a piece with tones or STEADY_DB content of its own (one piece of a long page).
HF_GUARD_DB = 0.0
RISE_DB = SPEECH_DB / 2
TONE_OVER_DB = 3.0
TONE_MAX_S = 20.0              # a line at one bin (+-1) this long in all in one episode ...
TONE_SPAN_S = 25.0             # ... or that episode this long from its first frame to its last: not a page's tone
LINE_GAP_S = 5.0               # a bin gone this long: its next tone is a new episode (a page re-toned after its message)
TONE_RUN_FRAMES = 3            # a tone holds its bin (+-1) this many frames in a row before it counts (a sweep never),
RUN_SHARE = 0.4                # ... each with this much of the voice band there (a weak tone dips under TONE_SHARE)
FLOOR_PCT = 5                  # the dead air: this percentile of the voice band since the squelch opened ...
FLOOR_FRAMES = 10              # ... once there are this many frames (before: STEADY_DB only; the 30 s rule looks at
                               # the whole transmission again against its final floor before it cuts, and every
                               # RECHECK_FRAMES once it has been open STEADY_FRAMES: _recheck)
RECHECK_FRAMES = 40            # (2 s: ~1 ms a look at a 2-minute transmission's frames)
DENSE_FRAMES = 3               # content in 3 of the last 20 frames (an MDC burst is ~3.5): not a stray frame
BUSY_GAP_FRAMES = 20           # closed this briefly (a max-length split, a flicker): still "open continuously"
# Key-ups (module doc): a transmission cut where a new key-up came in under the hang
SHORT_GAP_FRAMES = 2           # an ID or a level jump: at least 0.1 s under close_db before it
RETURN_FRAMES = 3              # the carrier back 0.15 s, every frame at close_db, one at open_db: a new carrier
ID_RUN = 2                     # an ID burst: 2 id_burst_frames in a row (75 ms; a FleetSync burst is 45-90 ms)
PRE_ID_AT = (6, 12, EDGE_SEARCH)   # a pre-ID looked for this many frames after the carrier came back (not every frame)
FULL_DB = 3.0                  # gap: a frame this little quieted is the carrier gone (hiss reads about 0 dB)
TONE_SHARE = 0.6               # a tone (content; paging: one ringing into a drop): this much of the voice band within
                               # +-25 Hz of its peak
KEYUP_MODES = ("", "traffic", "paging")


@dataclass
class Segment:
    start: float               # wall clock
    end: float
    audio: np.ndarray = field(repr=False)  # float32 -1..1, 16 kHz, as demodulated (carrier-up part only)
    quieting_db: float = 0.0   # how far the carrier quieted the hiss (signal quality)
    bursts: list = field(default_factory=list, repr=False)  # MDC-1200 data bursts cut from the edges
    # Paging (GitHub #61): why it ended, and whether it belongs with the transmission before it.
    reason: str = ""           # "quiet" (under close_db for the hang) | "max length" | "steady" | "stall" | ...
    cont: bool = False         # opened within continue_s of the last transmission closing: may continue it
    hold_until: float = 0.0    # wall clock until which the squelch watches for a continuation (0: none)
    # (start, end) s into audio of each drop the long hang held through that the short one would have
    # ended on (>= 0.4 s under close_db): muted, and where a new page's tones would start (PageHold)
    breaks: list = field(default_factory=list, repr=False)
    q_open: float | None = None    # quieting over the first / last 0.3 s of carrier
    q_close: float | None = None
    q_max: float | None = None     # its strongest quieting (a paging channel's static gate: App._static_open)
    hiss_db: float | None = None   # the idle hiss level (noise floor) it was measured against
    floor_db: float | None = None  # a background carrier's quieting, if one was on the channel
    # Key-ups (module doc): a piece cut from the transmission before it ("gap" | "id" | "level"; "" not cut), that
    # piece's start, and the start of the first piece of the recording (the first piece: its own; None: not split)
    split: str = ""
    prev_start: float | None = None
    first_start: float | None = None
    # Work left for the segment's worker (radio/am.py: the AGC and the tone notch), run by finish() before on_segment:
    # audio is the transmission's only once it has run
    pending: Callable[["Segment"], None] | None = field(default=None, repr=False, compare=False)
    # Quality (#1071 S1, radio/quality.py): the level of each 50 ms frame of audio as the squelch measured it (FM: its
    # quieting; AM: the carrier over the floor, dB) and the squelch's (open, close) levels then; AM: the fraction of its
    # envelope's samples clipped, before the AGC. The `q` block is made from them on the segment's worker.
    qs: list | None = field(default=None, repr=False, compare=False)
    q_levels: tuple | None = field(default=None, repr=False, compare=False)
    q_clip: float | None = field(default=None, repr=False, compare=False)


def finish(seg: Segment) -> Segment:
    """The segment as on_segment gets it: its pending work done (once)."""
    fn = getattr(seg, "pending", None)
    if fn is not None:
        seg.pending = None
        fn(seg)
    return seg


class SegmentWorkers:
    """A receiver's finished transmissions, off its reader thread (module doc): one worker thread per channel (an
    airband dongle hears several: radio/am.py), each running handler(channel, segment) for its channel's segments in
    the order they were put. Bounded: SEG_BEHIND waiting is logged (and when it has caught up), and at SEG_QUEUE_MAX
    the reader waits for the worker (logged): a transmission is never dropped. A reader that is stopping (put's
    stopping) stops waiting and queues it over the limit (logged). close() lets the workers finish what is queued and
    end; drain() waits for that. The App keeps one per channel for every receiver it makes of it (a dongle move makes
    a new receiver: its transmissions queue behind the old one's, in order, never two at once)."""

    def __init__(self, name: str, handler: Callable[[Channel, Segment], None], on_event: Callable[[str], None]):
        self.name, self.handler, self.on_event = name, handler, on_event
        self._cv = threading.Condition()
        self._q: dict[str, deque] = {}          # per channel label: (channel, segment), the one being handled first
        self._threads: dict[str, threading.Thread] = {}
        self._behind: set[str] = set()
        self._closed = False

    def put(self, channel: Channel, seg: Segment, stopping: Callable[[], bool] | None = None) -> None:
        label = channel.label
        with self._cv:
            q = self._q.setdefault(label, deque())
            if len(q) >= SEG_QUEUE_MAX:
                self.on_event(f"{label}: {len(q)} transmissions waiting to be handled: the receiver waits for them")
                while len(q) >= SEG_QUEUE_MAX and not self._closed:
                    if stopping is not None and stopping():
                        self.on_event(f"{label}: stopping with {len(q)} waiting: this one queued after them")
                        break
                    self._cv.wait(0.25)
            q.append((channel, seg))
            if len(q) >= SEG_BEHIND and label not in self._behind:
                self._behind.add(label)
                self.on_event(f"{label}: {len(q)} transmissions waiting to be handled (falling behind)")
            t = self._threads.get(label)
            if t is None or not t.is_alive():
                t = self._threads[label] = threading.Thread(target=self._work, args=(label,), daemon=True,
                                                            name=f"segment-{label}")
                t.start()
            self._cv.notify_all()

    def _work(self, label: str) -> None:
        while True:
            with self._cv:
                q = self._q[label]
                while not q:
                    if self._closed:
                        return
                    self._cv.wait()
                channel, seg = q[0]             # (still counted as waiting until it is handled: pending, drain)
            try:
                self.handler(channel, finish(seg))
            except Exception as e:  # noqa: BLE001 - one transmission's handler never stops the channel's worker
                self.on_event(f"segment handler error: {type(e).__name__}: {e}")
            with self._cv:
                q.popleft()
                if not q and label in self._behind:
                    self._behind.discard(label)
                    self.on_event(f"{label}: caught up with its transmissions")
                self._cv.notify_all()

    def pending(self, label: str | None = None) -> int:
        """Transmissions put and not yet handled (one channel's, or all)."""
        with self._cv:
            return sum(len(q) for k, q in self._q.items() if label is None or k == label)

    def close(self) -> None:
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    def drain(self, timeout: float) -> bool:
        """Wait (up to timeout s) until every transmission put has been handled. True if they all were."""
        end = time.monotonic() + timeout
        with self._cv:
            while any(self._q.values()):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True

def data_frames(frames: list[np.ndarray]) -> list[bool]:
    """Which 50 ms frames are an MDC-1200 burst (1200 baud MSK, 1200/1800 Hz: Motorola PTT-ID, sent
    on key-up and/or release). FG1 bench: +26 dB at 1000-3000 Hz, 14-20 dB over the voice."""
    if not frames:
        return []
    f = np.fft.rfftfreq(FRAME, 1 / RATE)
    voice = (f >= VOICE_BAND[0]) & (f <= VOICE_BAND[1])
    fsk = (f >= 1000) & (f <= 2100)
    win = np.hanning(FRAME)
    S = np.abs(np.fft.rfft(np.stack(frames) * win, axis=1)) ** 2
    ev, ef = S[:, voice].sum(axis=1) + 1e-20, S[:, fsk].sum(axis=1)
    db = 10 * np.log10(ev)
    floor = np.percentile(db, 5)
    return list((ef / ev >= DATA_SHARE) & (db >= floor + DATA_OVER_DB))


def speech_frames(frames: list[np.ndarray]) -> list[bool]:
    """Which 50 ms frames have speech (or anything else in the voice band) on them: voice band SPEECH_DB over the
    transmission's dead air (5th percentile, as data_frames) and STEADY_DB over the frame's own 4-7.5 kHz. Dead
    carrier is neither (FG1: the voice band 5-6 dB under the HF band); the hiss of a carrier coming up or going down
    is loud but flat or rising toward the HF band, so not speech either."""
    if not frames:
        return []
    S = np.abs(np.fft.rfft(np.stack(frames) * np.hanning(FRAME), axis=1)) ** 2
    hf = (_F >= HF_BAND[0]) & (_F <= HF_BAND[1])
    v, h = S[:, _VOICE].mean(axis=1) + 1e-20, S[:, hf].mean(axis=1) + 1e-20
    db = 10 * np.log10(v)
    return list((db >= np.percentile(db, 5) + SPEECH_DB) & (v >= h * 10 ** (STEADY_DB / 10)))


# A PTT-ID burst, told from anything else in the voice band (#163: "no ID sent" vs "ID not decoded" on an FG1
# key-up with no ID). MDC-1200 is 1200/1800 Hz MSK, FleetSync 1200/1800 Hz (1200 bit/s) or 1200/2400 Hz (2400 bit/s)
# FSK: most of the frame's voice-band energy is in the data band, well over the dead air, and it is both tones of a
# pair, never one (a roger beep, a talk-permit tone, a pager tone or a whistle is a single tone: not a burst). The
# synthetic bursts and the real FG1 captures (tests/fixtures/mdc, fg1) put 13-54 % of a data frame's energy on each
# tone; one tone puts 0-1 % on the other.
ID_BAND = (1000.0, 2550.0)
ID_SHARE = 0.75                 # of the voice-band energy in ID_BAND
ID_TONE_SHARE = 0.08            # ... and at least this much on each tone of a pair (+-150 Hz)
ID_OVER_DB = DATA_OVER_DB       # over the transmission's dead air
ID_PAIRS = ((1200.0, 1800.0), (1200.0, 2400.0))


def _voice_frames(audio: np.ndarray, hop: int = FRAME) -> np.ndarray:
    """Power spectra of the 50 ms frames of audio, one every hop samples (rows), or an empty array."""
    x = np.asarray(audio, np.float64)
    if len(x) < FRAME:
        return np.zeros((0, FRAME // 2 + 1))
    idx = np.arange(0, len(x) - FRAME + 1, hop)[:, None] + np.arange(FRAME)
    return np.abs(np.fft.rfft(x[idx] * np.hanning(FRAME), axis=1)) ** 2


_F = np.fft.rfftfreq(FRAME, 1 / RATE)
_VOICE = (_F >= VOICE_BAND[0]) & (_F <= VOICE_BAND[1])


def id_burst_frames(audio: np.ndarray, floor_db: float | None = None) -> list[bool]:
    """Which 50 ms frames of audio (every 25 ms: a FleetSync burst is 45-90 ms) are a PTT-ID data burst (MDC-1200
    or FleetSync), by the rule above. floor_db: the dead air's voice-band level to measure against (voice_floor_db
    of the whole transmission; default: the 5th percentile of these frames, as data_frames)."""
    S = _voice_frames(audio, FRAME // 2)
    if not len(S):
        return []
    ev = S[:, _VOICE].sum(axis=1) + 1e-20
    db = 10 * np.log10(ev)
    floor = np.percentile(db, 5) if floor_db is None else floor_db
    band = (_F >= ID_BAND[0]) & (_F <= ID_BAND[1])
    share = {hz: S[:, (_F >= hz - 150) & (_F <= hz + 150)].sum(axis=1) / ev for pair in ID_PAIRS for hz in pair}
    two = np.zeros(len(ev), bool)
    for a, b in ID_PAIRS:
        two |= (share[a] >= ID_TONE_SHARE) & (share[b] >= ID_TONE_SHARE)
    return list((S[:, band].sum(axis=1) / ev >= ID_SHARE) & two & (db >= floor + ID_OVER_DB))


def voice_floor_db(audio: np.ndarray) -> float | None:
    """The dead air's voice-band level in a transmission (5th percentile of its 50 ms frames), for id_burst_frames;
    None when there is too little of it, or it is blanked (a key-up that is only a burst: no dead air kept)."""
    S = _voice_frames(audio)
    if len(S) < 3:
        return None
    ev = S[:, _VOICE].sum(axis=1)
    if not ev.any():
        return None
    return float(np.percentile(10 * np.log10(ev + 1e-20), 5))


_HF = (_F >= HF_BAND[0]) & (_F <= HF_BAND[1])


def tone_share(S: np.ndarray) -> np.ndarray:
    """Per row of power spectra (50 ms frames): the share of the voice band's energy within +-25 Hz of its peak (the
    peak bin and its two neighbours, 20 Hz apart). A tone is ~1, speech and noise well under TONE_SHARE."""
    v = S[:, _VOICE]
    k = np.argmax(v, axis=1)
    p = np.pad(v, ((0, 0), (1, 1)))
    rows = np.arange(len(v))
    return (p[rows, k] + p[rows, k + 1] + p[rows, k + 2]) / (v.sum(axis=1) + 1e-30)


_NV = int(_VOICE.sum())                 # voice-band bins (a frame's peak: 0.._NV-1)
TONE_MAX_FRAMES = round(TONE_MAX_S * RATE / FRAME)
TONE_SPAN_FRAMES = round(TONE_SPAN_S * RATE / FRAME)
LINE_GAP_FRAMES = round(LINE_GAP_S * RATE / FRAME)


def _frame_stats(S: np.ndarray) -> np.ndarray:
    """Per row of power spectra (50 ms frames): [voice band dB, 4-7.5 kHz band dB, tone share, peak bin (voice band),
    0] (the last column: the open squelch's own speech verdict, NoiseSquelch._stats; 0 here)."""
    if not len(S):
        return np.zeros((0, 5))
    v = S[:, _VOICE]
    return np.column_stack([10 * np.log10(v.mean(axis=1) + 1e-20), 10 * np.log10(S[:, _HF].mean(axis=1) + 1e-20),
                            tone_share(S), np.argmax(v, axis=1), np.zeros(len(S))])


def _stat_floors(st: np.ndarray) -> tuple[float, float] | None:
    """The dead air in these frames (_frame_stats): (voice band, 4-7.5 kHz band), each the FLOOR_PCT percentile, dB."""
    if not len(st):
        return None
    return float(np.percentile(st[:, 0], FLOOR_PCT)), float(np.percentile(st[:, 1], FLOOR_PCT))


def _floors(S: np.ndarray) -> tuple[float, float] | None:
    """The dead air in these frames' power spectra (_stat_floors); None: no frames."""
    return _stat_floors(_frame_stats(S))


class _Lines:
    """Where single tones (lines) have been: every frame that was one (TONE_SHARE at its peak bin), as (absolute frame
    number, NoiseSquelch._n; peak bin). Taken per bin +-1, in episodes: a bin gone LINE_GAP_FRAMES starts a new one.
    A tone counts as content only while its episode is within TONE_MAX_FRAMES and TONE_SPAN_FRAMES (module doc). As
    frames come in, the episode so far (cnt / first / last, per bin); the whole episode: ok_all."""

    def __init__(self):
        self.events: list[tuple[int, int]] = []
        self.cnt = np.zeros(_NV, int)
        self.first = np.zeros(_NV, np.int64)
        self.last = np.full(_NV, -10 ** 9, np.int64)
        self.anchor, self.run, self.off = -10, 0, 0   # tone frames in a row at one bin (+-1), and the frames since one

    def copy(self) -> "_Lines":
        out = _Lines()
        out.events = list(self.events)
        out.cnt, out.first, out.last = self.cnt.copy(), self.first.copy(), self.last.copy()
        out.anchor, out.run, out.off = self.anchor, self.run, self.off
        return out

    def add(self, k: int, n: int, share: float) -> None:
        """One frame (peak bin k, absolute frame n, tone share)."""
        k, n = int(k), int(n)
        if share < RUN_SHARE:
            self.off += 1
            if self.off > 1:                            # (one frame off in a weak tone: still the run)
                self.run = 0
            return
        if self.run and abs(k - self.anchor) <= 1:
            self.run += 1
        else:
            self.anchor, self.run = k, 1
        self.off = 0
        if share < TONE_SHARE:
            return
        self.events.append((n, k))
        for b in range(max(0, k - 1), min(_NV, k + 2)):
            if n - self.last[b] > LINE_GAP_FRAMES:      # (gone that long: a new episode)
                self.cnt[b], self.first[b] = 0, n
            self.cnt[b] += 1
            self.last[b] = n

    def ok_now(self, k: int, now: int) -> bool:
        """The tone at bin k just added (now): its episode so far within both limits."""
        return bool(self.run >= TONE_RUN_FRAMES and self.cnt[k] <= TONE_MAX_FRAMES
                    and now - self.first[k] <= TONE_SPAN_FRAMES)

    def ok_all(self, ks: np.ndarray, ns: np.ndarray) -> np.ndarray:
        """Tones at bins ks, frames ns (each one of the events): their whole episodes within both limits."""
        out = np.ones(len(ks), bool)
        if not len(ks) or not self.events:
            return out
        ev = np.asarray(self.events, np.int64)
        for b in np.unique(ks):
            t = np.unique(ev[np.abs(ev[:, 1] - b) <= 1, 0])
            if not len(t):
                continue
            ep = np.concatenate([[0], np.cumsum(np.diff(t) > LINE_GAP_FRAMES)])
            cnt = np.bincount(ep)
            first = t[np.searchsorted(ep, np.arange(len(cnt)), "left")]
            last = t[np.searchsorted(ep, np.arange(len(cnt)), "right") - 1]
            q = ks == b
            e = ep[np.clip(np.searchsorted(t, ns[q], "right") - 1, 0, len(t) - 1)]
            out[q] = (cnt[e] <= TONE_MAX_FRAMES) & (last[e] - first[e] <= TONE_SPAN_FRAMES)
        return out

    def prune(self, now: int) -> "_Lines":
        """Forget frames too long ago to matter (TONE_SPAN_FRAMES + LINE_GAP_FRAMES before now): a line still going is
        over its limits on what is left all the same, and an episode that ended that long ago is no one's. Keeps a held
        carrier's (_watch_carrier, hours of it) bounded. Itself."""
        cut = now - TONE_SPAN_FRAMES - LINE_GAP_FRAMES
        if self.events and self.events[0][0] < cut:
            self.events = [e for e in self.events if e[0] >= cut]
        return self

    def since(self, n0: int) -> "_Lines":
        """Only the frames from absolute frame n0 on (a held carrier's, never the page before it)."""
        out = _Lines()
        for n, k in self.events:
            if n >= n0:
                out.add(k, n, 1.0)
        return out


def _tone_runs(share: np.ndarray, k: np.ndarray) -> np.ndarray:
    """Per frame: how many frames in a row with RUN_SHARE at their peak (one frame off between them allowed), up to
    it, have held its run's first bin (+-1) (_Lines.add's run)."""
    out = np.zeros(len(share), int)
    anchor, run, prev = -10, 0, -10
    for i in np.flatnonzero(share >= RUN_SHARE):
        if run and i - prev <= 2 and abs(int(k[i]) - anchor) <= 1:
            run += 1
        else:
            anchor, run = int(k[i]), 1
        out[i], prev = run, i
    return out


def content_flags(st: np.ndarray, qs, close_db: float, floors: tuple[float, float] | None,
                  lines: _Lines | None = None, ns: np.ndarray | None = None, parts: bool = False):
    """Which frames (_frame_stats) carry tones or speech, as the squelch counts them (STEADY_DB and the floor rules
    above). qs: each frame's quieting (the floor rule needs the carrier: close_db); floors: the transmission's dead air
    (_stat_floors), None: STEADY_DB only; lines: where lines have been, ns: these frames' absolute numbers (default:
    these frames, as one transmission). parts: (all of it, the frames that are content by STEADY_DB or as a tone)."""
    v, h, share, k = st[:, 0], st[:, 1], st[:, 2], st[:, 3].astype(int)
    out = v - h >= STEADY_DB
    if floors is None or not len(st):
        return (out, out.copy()) if parts else out
    over = v - floors[0]
    rise = over - (h - floors[1])
    tonal = share >= TONE_SHARE                 # (a tone is judged as one, never as speech: a loud whistle is no voice)
    out |= (~tonal & (np.asarray(qs, float) >= close_db) & (over >= SPEECH_DB) & (v - h >= HF_GUARD_DB)
            & (rise >= RISE_DB))
    if ns is None:
        ns = np.arange(len(st))
    if lines is None:
        lines = _Lines()
        for kk, nn, sh in zip(k, ns, share):
            lines.add(kk, nn, sh)
    tone = tonal & (over >= TONE_OVER_DB) & (_tone_runs(share, k) >= TONE_RUN_FRAMES)
    if tone.any():
        tone[tone] = lines.ok_all(k[tone], np.asarray(ns, np.int64)[tone])
    return (out | tone, (v - h >= STEADY_DB) | tone) if parts else out | tone


def content_mask(S: np.ndarray, qs, close_db: float, floors: tuple[float, float] | None) -> np.ndarray:
    """content_flags for rows of power spectra (50 ms frames)."""
    return content_flags(_frame_stats(S), qs, close_db, floors)


def _dense_last(flags) -> int:
    """The last frame that is content with DENSE_FRAMES of the 20 up to it content (the squelch's rule); -1: none."""
    f = np.asarray(flags, int)
    if not len(f):
        return -1
    c = np.cumsum(f)
    win = c - np.concatenate([np.zeros(20, int), c[:-20]])[:len(c)]
    hit = np.flatnonzero((f > 0) & (win >= DENSE_FRAMES))
    return int(hit[-1]) if len(hit) else -1


def content_note(audio: np.ndarray) -> str:
    """Calibration for the content rules (a paging recording's log line, page.recording_note): the transmission's 50 ms
    frames (blanked ones left out) as dead air (under TONE_OVER_DB over its floor), tones (TONE_SHARE, TONE_OVER_DB
    over) and speech (any other frame SPEECH_DB over), each as the 10th/50th/90th percentiles of its voice band over
    its 4-7.5 kHz band ("vh", the HF ratio) and over the floor ("over"), dB. Numbers only. "" when too short."""
    if audio is None:
        return ""
    S = _voice_frames(audio)
    S = S[S.sum(axis=1) > 0] if len(S) else S
    if len(S) < FLOOR_FRAMES:
        return ""
    v = S[:, _VOICE].mean(axis=1) + 1e-20
    vh = 10 * np.log10(v / (S[:, _HF].mean(axis=1) + 1e-20))
    over = 10 * np.log10(v)
    over = over - np.percentile(over, FLOOR_PCT)
    tone = (over >= TONE_OVER_DB) & (tone_share(S) >= TONE_SHARE)
    kinds = (("dead", over < TONE_OVER_DB), ("tone", tone), ("speech", ~tone & (over >= SPEECH_DB)))

    def pct(x):
        return "/".join(f"{p:.1f}" for p in np.percentile(x, (10, 50, 90)))
    return "content " + ", ".join(f"{k} {int(m.sum())} vh {pct(vh[m])} over {pct(over[m])}" if m.any() else f"{k} 0"
                                  for k, m in kinds)


def speech_seconds(audio: np.ndarray, rate: int = RATE, margin_db: float = 8.0) -> float:
    """How much of a transmission has sound in the voice band above its own dead-air floor.

    With the squelch trimmed to the carrier-up part, a mic click is all dead air (carrier, nobody
    talking): ~0 s. Measured on the FG1 bench: dead air ~-45 dB, voice -28..-40 dB."""
    blk = rate // 50
    n = len(audio) // blk
    if n < 3:
        return 0.0
    X = np.fft.rfft(audio[: n * blk].reshape(n, blk) * np.hanning(blk), axis=1)
    f = np.fft.rfftfreq(blk, 1 / rate)
    band = (f >= VOICE_BAND[0]) & (f <= VOICE_BAND[1])
    e = 10 * np.log10((np.abs(X[:, band]) ** 2).mean(axis=1) + 1e-20)
    floor = np.percentile(e, 5)  # dead air: the pause after key-up / between words is short
    return float((e > floor + margin_db).sum() * blk / rate)


@dataclass
class _Carrier:
    """The carrier a steady hold left on the channel (NoiseSquelch._watch_carrier)."""
    levels: deque               # the hiss reference from before it (NoiseSquelch.levels, hiss)
    hiss: float
    start: float = 0.0          # when it opened the squelch
    gone: int = 0               # frames under close_db against that reference
    # (frame, content, quieting, voice band dB, 4-7.5 kHz band dB)
    recent: deque = field(default_factory=lambda: deque(maxlen=20))
    floors: tuple | None = None  # its dead air (_floors): content on it is measured against that ...
    lines: "_Lines | None" = None  # ... and the lines on it (a whistle on it is never a page's tone)
    storm: bool = False         # cut as a storm (NoiseSquelch.feed): the floor rule's speech on it opens nothing


class NoiseSquelch:
    """Streaming FM noise squelch. feed() 50 ms frames; get finished Segments back.

    A segment is only the voice part of a transmission: no hiss before key-up, and no MDC-1200
    data burst at either end (Motorola PTT-ID on key-up / release). On the FG1 bench those were
    the loudest things in every clip, 14-25 dB over the voice, and the only content of a mic
    click. The bursts are kept on the segment (unit ID decoding)."""

    def __init__(self, open_db: float = OPEN_DB, close_db: float = CLOSE_DB,
                 clock: Callable[[], float] = time.time, drop_db: float | None = None,
                 hang_s: float | None = None, continue_s: float = 0.0, min_open_s: float | None = None,
                 shorts: deque | None = None, keyups: str = "", split_s: float = 0.0, jump_db: float | None = None):
        self.open_db, self.close_db, self.clock, self.drop_db = open_db, close_db, clock, drop_db
        # Key-ups (module doc): "" (off: the hang bridges everything under it, as before), "traffic" or "paging"
        if keyups not in KEYUP_MODES:
            raise ValueError(f"keyups: one of {KEYUP_MODES}")
        self.keyups = keyups
        self._split_frames = max(SHORT_GAP_FRAMES, round(split_s * RATE / FRAME)) if split_s and split_s > 0 else 0
        self.jump_db = jump_db if jump_db and jump_db > 0 else None
        self._cands: list[list] = []        # [first frame under close_db, frame it came back, return checked]
        self._piece: tuple[float | None, float | None, str] | None = None   # this piece: (first start, prev, why)
        self._hold: tuple[int, int, str] | None = None   # a key-up found, not cut until it held min_open_s (_hold_cut)
        # the last one closed: (start, its recording's first piece's start, quieting, a tone ringing into its end)
        self._last: tuple[float, float | None, float, bool] | None = None
        self.min_frames = min_frames(min_open_s)
        # set_params(): (open_db, close_db, min_frames) as one tuple, taken by feed() at a frame's start (_applied:
        # the one it took), so a frame never sees a mixed set
        self._pending: tuple[float, float, int] | None = None
        self._applied: tuple[float, float, int] | None = None
        # wall-clock times of opens that closed with nothing kept (the receiver's, across rtl_fm restarts)
        self.shorts: deque[float] = shorts if shorts is not None else deque(maxlen=2000)
        self._keyed = False
        # hang_s: the hang once a transmission has had tones or speech in it (None: HANG_FRAMES, as
        # before). continue_s: how long after such a transmission closes it may come back at close_db.
        self._hang_live = HANG_FRAMES if hang_s is None else max(1, round(hang_s * RATE / FRAME))
        self._cont_frames = max(0, round(continue_s * RATE / FRAME))
        self._paging = self._hang_live != HANG_FRAMES or self._cont_frames > 0   # watch for tones / speech
        f = np.fft.rfftfreq(FRAME, 1 / RATE)
        self._hf = (f >= HF_BAND[0]) & (f <= HF_BAND[1])
        self._vb = (f >= VOICE_BAND[0]) & (f <= VOICE_BAND[1])
        self._win = np.hanning(FRAME)
        self.levels: deque[float] = deque(maxlen=HISTORY_FRAMES)
        self.hiss = 0.0
        self._lvl = 0.0
        self.open = False
        self._frames: list[np.ndarray] = []
        self._qs: list[float] = []
        self._quiet_run = 0
        self._start = 0.0
        self._n = 0
        self._level: float | None = None    # this transmission's quieting (drop_db only)
        self._drop_run = 0
        self._rise_run = 0
        self.floor: float | None = None     # quieting of a background carrier still on the channel
        self._floor_gone = 0
        self._under: list[float] = []       # closed: a run of quieting well under the floor
        self._held: deque[tuple[np.ndarray, float]] = deque(maxlen=REOPEN_FRAMES)  # closed: the last 1 s
        self._up_db = open_db               # quieting that counts as carrier-up in this transmission
        self._content = 0                   # frames with tones / speech in this transmission
        self._recent: deque[bool] = deque(maxlen=20)   # content (content_mask) in the last 20 frames
        self._vdb: list[float] = []         # each frame's voice band and 4-7.5 kHz band (dB), for the dead air ...
        self._hdb: list[float] = []
        self._floors: tuple[float, float] | None = None   # ... (_floors, once there are FLOOR_FRAMES)
        self._stats: list[tuple] = []       # _frame_stats of _frames (a prefix of them: _recheck fills the rest) ...
        self._st = np.zeros((0, 5))         # ... as an array, as far as _recheck has looked
        self._last_said = -1                # the last dense content the squelch saw as speech (or STEADY_DB) ...
        self._recent_said: deque[bool] = deque(maxlen=20)   # (_recent without the tones)
        self._strong_last = -1              # ... and the last by STEADY_DB or as a tone (_recheck): a storm, if none
        self._saw_strong = False            # (as it came in: dense content by STEADY_DB or as a tone)
        # A max-length piece (or a continuation) that goes straight on from one with tones or STEADY_DB content of its
        # OWN is no storm: one piece of grace, never passed on further (a page then minutes of a beating carrier would
        # be recorded for good). _chain_had: some piece of this max-length chain had them (a storm piece of it is kept
        # whole, capped: _steady).
        self._chain_strong = self._chain_had = False
        self._prev_strong = self._prev_had = self._prev_own = False   # ... the last one closed (max length / any)
        self._lines = _Lines()              # lines in it so far (and in what it continues: _carry)
        self._carry = _Lines()
        self._prev_lines: _Lines | None = None   # the last one closed's, for a continuation of it
        self._checked = 0                   # frames there were at the last _recheck ...
        self._lines_all: _Lines | None = None   # ... and the lines it found (every frame's, the carry's)
        self._said: list[bool] = []
        self._idlike: list[bool] = []
        self._idb = (f >= ID_BAND[0]) & (f <= ID_BAND[1])
        self._last_content = -1             # frame index (in _frames) of the last dense content, -1: none yet
        # Wall clock (the end of the frame it was seen on) when tones or speech were first seen in the open transmission
        # (DENSE_FRAMES of content, as the 30 s rule counts it); None: none yet. Written by the reader thread only, one
        # plain assignment, so any thread may read it (content_seen) without a lock.
        self.content_at: float | None = None
        self._live = False                  # ... enough of them: the long hang applies
        self._breaks: list[tuple[int, int]] = []   # (first quiet frame, frame the carrier came back)
        self._cont_left = 0                 # closed: frames left in the continuation window
        self._cont_run: list[tuple[np.ndarray, float]] = []
        self._cont_live = False             # the window's transmission was live
        self.continuing = False             # open, and opened inside a continuation window
        self._chain_start = 0.0             # wall clock: the first transmission of this page and its continuations
        self._cont_chain = 0.0              # ... of the one the window is open for
        self.open_since: float | None = None   # wall clock: open continuously since (brief closes bridged)
        self._closed_n = 0                  # frame count when the squelch last closed
        self.relearned = 0                  # times the hiss reference was relearned from a steady hold (#116)
        self.carrier_opens = 0              # ... and opened again by content on the carrier that held it
        # ... the last one: (seconds open, median quieting dB, content before it, a carrier with nothing on it kept)
        self.steady_audio: np.ndarray | None = None     # the last HOLD_PL_S of that hold (a copy), for the log's PL
        self.steady: tuple[float, float, bool, bool, bool] | None = None   # (..., not kept: one row per CARRIER_ROW_S)
        self.carrier_gone: tuple[float, float] | None = None     # the held carrier went: (its length s, its start)
        self._carrier_row_at: float | None = None               # the last "carrier" recording kept (CARRIER_ROW_S)
        # After a steady hold: the carrier that held it, watched while closed (_watch_carrier): the hiss reference
        # from before it, how long it has been under close_db against that, and its last frames (frame, content, q)
        self._carrier: _Carrier | None = None

    @property
    def keyed(self) -> bool:
        """Open with carrier for at least min_open_s (its first frame at open_db to a frame at close_db that far on):
        a transmission, not a noise opening. What the live "talking" indicator shows (radio/tap.py)."""
        if not self.open:
            return False
        if not self._keyed:
            # (feed() sets it; this sees frames a reopen added in one go. Short: unkeyed, it closes within the hang)
            self._keyed = any(v >= self.close_db for v in self._qs[self.min_frames - 1:])
        return self._keyed

    def set_params(self, open_db: float, close_db: float, min_open_s: float | None) -> None:
        """New thresholds from another thread (Settings): one reference swap, taken at the next frame."""
        self._pending = (float(open_db), float(close_db), min_frames(min_open_s))

    @property
    def params(self) -> tuple[float, float, int]:
        """(open_db, close_db, min_frames) as set: the pending set if the next frame hasn't taken it yet."""
        p = self._pending
        return p if p is not None and p is not self._applied else (self.open_db, self.close_db, self.min_frames)

    def short_per_min(self, now: float | None = None) -> float:
        """Opens that closed with nothing kept (under min_open_s), per minute over the last SHORT_WINDOW_S."""
        now = self.clock() if now is None else now
        return sum(1 for t in self.shorts if now - t <= SHORT_WINDOW_S) * 60.0 / SHORT_WINDOW_S

    @property
    def content_seen(self) -> bool:
        """Open, and tones or speech seen in this transmission since it opened (content_at): not a dead carrier. For a
        reader on another thread (the live lane may wait for it before streaming a paging channel)."""
        return self.open and self.content_at is not None

    @property
    def holding(self) -> bool:
        """Closed, but still watching for the last transmission to come back (continuation window)."""
        return not self.open and self._cont_left > 0

    @property
    def busy_since(self) -> float | None:
        """When the channel went busy, while it is open (or closed for under BUSY_GAP_FRAMES, as at a
        max-length split): how long "RX" has been lit without a break. None when idle."""
        if self.open_since is None or (not self.open and self._n - self._closed_n > BUSY_GAP_FRAMES):
            return None
        return self.open_since

    @property
    def hiss_db(self) -> float | None:
        """The idle hiss reference (relative dB): quieting is measured down from it."""
        return float(10 * np.log10(self.hiss)) if self.hiss > 0 else None

    def hf_level(self, frame: np.ndarray) -> float:
        spec = np.abs(np.fft.rfft(frame * self._win)) ** 2
        return float(spec[self._hf].mean()) + 1e-12

    @property
    def carrier_held(self) -> bool:
        """Closed after a steady hold, the carrier that held it still on the channel (_watch_carrier): hiss and
        quieting are then against the reference relearned from that carrier, not the idle hiss."""
        return self._carrier is not None

    @property
    def idle_hiss_db(self) -> float | None:
        """The idle hiss (relative dB, a power level, not quieting): during a held carrier the reference from before
        it (_Carrier.hiss), never the one relearned from the carrier. What Settings and the metrics show as the hiss."""
        c = self._carrier
        if c is not None and c.hiss > 0:
            return float(10 * np.log10(c.hiss))
        return self.hiss_db

    @property
    def carrier_db(self) -> float | None:
        """During a held carrier: its quieting against the idle hiss from before it (what held the squelch), else None."""
        c = self._carrier
        if c is None or c.hiss <= 0 or not self._lvl:
            return None
        return float(10 * np.log10(c.hiss / self._lvl))

    @property
    def quieting_db(self) -> float | None:
        """Current quieting (dB below the hiss), for a live meter."""
        if not self._lvl or self.hiss <= 0:
            return None
        return float(10 * np.log10(self.hiss / self._lvl))

    def feed(self, frame: np.ndarray) -> Segment | None:
        p = self._pending
        if p is not None and p is not self._applied:
            self._applied = p
            self.open_db, self.close_db, self.min_frames = p
        spec = np.abs(np.fft.rfft(frame * self._win)) ** 2
        lvl = self._lvl = float(spec[self._hf].mean()) + 1e-12
        self._n += 1
        if not self.open and self.floor is None:
            self.levels.append(lvl)  # only idle frames teach the hiss level
        if not self.open and self._carrier is not None and self._watch_carrier(frame, spec, lvl):
            return None
        if self._n % 20 == 0 or self._n == LEARN_FRAMES:
            self.hiss = float(np.percentile(np.fromiter(self.levels, float), 80))
        q = 10 * np.log10(self.hiss / lvl) if self.hiss > 0 else 0.0
        if not self.open:
            if self.floor is not None and self._watch_floor(frame, q):
                return None
            window = self._cont_left > 0
            if window:
                self._cont_left -= 1
                self._cont_run = self._cont_run + [(frame, q)] if q >= self.close_db else []
                if len(self._cont_run) >= CONT_FRAMES and self._n >= LEARN_FRAMES:
                    # The carrier is back, under open_db (a fade, a simulcast null): the same page.
                    run, self._cont_run = self._cont_run, []
                    self._begin(run[0][0], run[0][1], self.clock() - len(run) * FRAME / RATE, up_db=self.close_db)
                    for f, v in run[1:]:
                        self._frames.append(f)
                        self._qs.append(v)
                    self._resume()
                    return None
            need = self.open_db if self.floor is None else max(self.open_db, self.floor + self.drop_db)
            if self._n >= LEARN_FRAMES and q >= need:
                self._begin(frame, q, self.clock() - FRAME / RATE)
                if window:
                    self._resume()
            return None
        self._track(frame, q, spec, lvl)
        if self._cands or self._hold is not None:
            cut, seg = self._keyup_check()
            if cut:
                return seg
        if self.drop_db is not None:
            if self._level is None and len(self._qs) >= LEVEL_FRAMES:
                self._level = float(np.median(self._qs[:LEVEL_FRAMES]))
            if self._level is not None:
                self._drop_run = self._drop_run + 1 if q < self._level - self.drop_db else 0
                self._rise_run = self._rise_run + 1 if q >= self._level + self.drop_db else 0
                if self._rise_run >= RISE_FRAMES and not any(not c[2] for c in self._cands) and self._hold is None:
                    # A stronger carrier came up over this one: what came before was the background. (Not while a
                    # drop under close_db just before it is still being looked at: that is a new key-up, keyups)
                    n = len(self._frames) - RISE_FRAMES
                    while n > 1 and self._qs[n - 1] > self._level + EDGE_DB:
                        n -= 1
                    frames, qs, start, level, up = self._frames[:n], self._qs[:n], self._start, self._level, self._up_db
                    piece = self._piece
                    rest, rest_q = self._frames[n:], self._qs[n:]
                    self._begin(rest[0], rest_q[0], start + n * FRAME / RATE)
                    for f, v in zip(rest[1:], rest_q[1:]):
                        self._frames.append(f)
                        self._qs.append(v)
                    self._set_floor(level)
                    try:
                        seg = self._segment(frames, qs, start, up)
                    except Exception as e:      # (the earlier part is out of _frames already: kept with the error)
                        _attach_raw(e, self, frames, qs, start)
                        raise
                    if seg is not None and piece is not None:   # a piece cut from a key-up before it: kept, linked
                        self._mark(seg, piece)
                        return seg
                    return seg if seg is not None and seg.bursts else None   # no ID: not a key-up
                k = len(self._frames)
                if k >= BACKGROUND_FRAMES and (k - BACKGROUND_FRAMES) % BACKGROUND_STEP == 0:
                    win = self._frames[-BACKGROUND_FRAMES:]
                    if not any(data_frames(win)) and speech_seconds(np.concatenate(win)) < BACKGROUND_SPEECH_S:
                        return self._background(k - BACKGROUND_FRAMES)
                if self._drop_run > HANG_FRAMES and self._quiet_run <= HANG_FRAMES:
                    # Fell to a weaker carrier: this transmission ended where the drop began.
                    n = len(self._frames) - self._drop_run
                    self._set_floor(float(np.median(self._qs[n:])))
                    while n < len(self._qs) and self._qs[n] > self.floor + EDGE_DB:
                        n += 1
                    return self._close(n, "drop")
        k = len(self._frames)
        if (k - 1 - self._last_content >= STEADY_FRAMES or (k >= STEADY_FRAMES and k - self._checked >= RECHECK_FRAMES)) \
                and not self._recheck():
            return self._steady(min(len(self._frames), self._last_content + 1 + HANG_FRAMES))
        if len(self._frames) >= MAX_FRAMES:
            if self._paging:
                self._recheck()
                if self._strong_last < 0 and not self._chain_strong:
                    # Two minutes of "speech" by the floor rule alone, no tone and nothing over the HF band, and not
                    # the rest of a page that had them (a long message: its next 2 minutes): a second carrier beating
                    # with ours (it demodulates broadband, pulsing; FG1's pulsed at ~1 Hz) holds the squelch open for
                    # good, and every 2 minutes would be a recording. Nothing on it, as on main (_steady, storm: a
                    # strong one's first 30 s a carrier row, one per CARRIER_ROW_S; a long page's later piece: kept
                    # whole as a carrier row); the held carrier then opens only for tones or STEADY_DB.
                    return self._steady(min(len(self._frames), HANG_FRAMES), storm=True, whole=self._chain_had)
            return self._close(len(self._frames), "max length")
        if self._quiet_run > (self._hang_live if self._live else HANG_FRAMES):
            return self._close(len(self._frames), "quiet")
        return None

    def _track(self, frame: np.ndarray, q: float, spec: np.ndarray | None = None, lvl: float | None = None) -> None:
        """One more frame of the open transmission: its carrier, hang, content and key-up bookkeeping."""
        if spec is None:
            spec = np.abs(np.fft.rfft(frame * self._win)) ** 2
            lvl = float(spec[self._hf].mean()) + 1e-12
        self._frames.append(frame)
        self._qs.append(q)
        if not self._keyed and q >= self.close_db and len(self._qs) >= self.min_frames:
            self._keyed = True
        if q >= self.close_db and self._quiet_run > HANG_FRAMES:
            k = len(self._frames) - 1                       # back inside the long hang (closed before #61)
            self._breaks.append((k - self._quiet_run, k))
        if self.keyups and q >= self.close_db and self._quiet_run >= SHORT_GAP_FRAMES:
            k = len(self._frames) - 1                       # the carrier back after a drop: a new key-up? (_keyup_check)
            self._cands.append([k - self._quiet_run, k, False, None])
        self._quiet_run = 0 if q >= self.close_db else self._quiet_run + 1
        vband = float(spec[self._vb].mean())
        vdb, hdb = 10 * np.log10(vband + 1e-20), 10 * np.log10(lvl)
        self._vdb.append(vdb)
        self._hdb.append(hdb)
        k = len(self._vdb)
        if k >= FLOOR_FRAMES and (k < 4 * FLOOR_FRAMES or k % FLOOR_FRAMES == 0):    # (then every 0.5 s: it settles)
            self._floors = (float(np.percentile(self._vdb, FLOOR_PCT)), float(np.percentile(self._hdb, FLOOR_PCT)))
        share, peak = self._peak(spec)
        self._lines.add(peak, self._n, share)
        floored = self._floor_content(vdb, hdb, share, peak, q, self._floors, self._lines, self._n, self.close_db)
        self._fill_stats(len(self._frames) - 1)       # (frames before it added without _track: a reopen's first ...)
        self._stats.append((vdb, hdb, share, peak, float(floored == "speech")))   # (its own speech verdict: kept)
        self._recent.append(bool(floored) or vband >= lvl * 10 ** (STEADY_DB / 10))
        self._recent_said.append(self._recent[-1] and floored != "tone")
        self._said.append(self._recent[-1] and q >= self.close_db)   # something on the carrier (_worth)
        if self.keyups == "traffic":    # most of the voice band in the ID band: worth a look for a burst (_idish)
            self._idlike.append(float(spec[self._idb].sum()) >= ID_SHARE * float(spec[self._vb].sum()))
        if self._recent[-1] and sum(self._recent) >= DENSE_FRAMES:
            self._last_content = len(self._frames) - 1
            if self._recent_said[-1] and sum(self._recent_said) >= DENSE_FRAMES:
                self._last_said = self._last_content    # (speech, or STEADY_DB, on its own: never taken back, _recheck)
            if floored == "tone" or vband >= lvl * 10 ** (STEADY_DB / 10):
                self._saw_strong = True
            if self.content_at is None:
                self.content_at = self._start + len(self._frames) * FRAME / RATE
        if self._paging and self._content < CONTENT_FRAMES and q >= self.close_db:
            # (counted on a continuation too, which starts live: only one with tones or speech of its own
            # may open another window, so noise at the close threshold can't chain them, #116)
            if floored or vband >= lvl * 10 ** (CONTENT_DB / 10):
                self._content += 1
                self._live = self._live or self._content >= CONTENT_FRAMES

    def _peak(self, spec: np.ndarray) -> tuple[float, int]:
        """A frame's tone share (tone_share) and its voice-band peak bin."""
        v = spec[self._vb]
        k = int(np.argmax(v))
        return float(v[max(0, k - 1):k + 2].sum() / (v.sum() + 1e-30)), k

    @staticmethod
    def _floor_content(vdb: float, hdb: float, share: float, peak: int, q: float, floors: tuple[float, float] | None,
                       lines: _Lines, now: int, close_db: float | None = None) -> str:
        """One frame against the dead air (floors: _floors; None: not known yet), by the floor rules (as content_flags,
        without its STEADY_DB rule), the line it may be judged as it comes in (lines so far, now): "speech", "tone" or
        "" (neither)."""
        if floors is None:
            return ""
        over = vdb - floors[0]
        if share >= TONE_SHARE:                         # a tone: judged as one only (content_flags)
            return "tone" if over >= TONE_OVER_DB and lines.ok_now(peak, now) else ""
        if (q >= close_db and over >= SPEECH_DB and vdb - hdb >= HF_GUARD_DB
                and over - (hdb - floors[1]) >= RISE_DB):
            return "speech"
        return ""

    def _fill_stats(self, n: int) -> None:
        """_stats for the first n frames: those added without _track (a reopen's, a continuation's, a held carrier's
        first frames) worked out now."""
        if len(self._stats) > len(self._frames):
            self._stats = []
        if len(self._stats) < n:
            rest = np.stack(self._frames[len(self._stats):n])
            self._stats += [tuple(r) for r in _frame_stats(np.abs(np.fft.rfft(rest * self._win, axis=1)) ** 2)]

    def _recheck(self) -> bool:
        """The whole transmission looked at again, against its dead air and its lines as they are now: before the 30 s
        rule cuts (its first frames were judged against a floor still settling, or none: a page keyed straight into
        its tones), and every RECHECK_FRAMES once it has been open STEADY_FRAMES (a line that has gone on too long is
        taken back from the start: a whistle that swings or sweeps is never content). _last_content is set from it
        (speech the squelch saw as it came in stays). True: tones or speech in the last STEADY_FRAMES."""
        n = len(self._frames)
        self._checked = n
        self._fill_stats(n)
        if self._st.shape[0] > n:
            self._st = np.zeros((0, 5))
        if self._st.shape[0] < n:                       # (only the rows since the last look converted)
            self._st = np.vstack([self._st, np.asarray(self._stats[self._st.shape[0]:n], float)])
        st = self._st
        ns = self._n - n + 1 + np.arange(n)
        lines = self._carry.copy()
        for k, nn, sh in zip(st[:, 3], ns, st[:, 2]):
            lines.add(k, nn, sh)
        self._lines_all = lines
        flags, strong = content_flags(st, self._qs, self.close_db, _stat_floors(st), lines, ns, parts=True)
        last = _dense_last(flags | (st[:, 4] > 0))
        self._strong_last = _dense_last(strong)
        self._last_content = last = max(last, self._last_said)     # (speech seen as it came in: never taken back)
        if last < 0:
            self.content_at = None                  # (a line taken back: nothing seen after all)
        elif self.content_at is None:
            self.content_at = self._start + n * FRAME / RATE    # (seen now)
        return n - 1 - self._last_content < STEADY_FRAMES

    # -- key-ups (module doc) ---------------------------------------------------------------------------------------

    def _keyup_check(self) -> tuple[bool, Segment | None]:
        """Each drop the carrier came back from (self._cands), as the frames after it come in: a new key-up there (gap,
        level, id: the module doc) cuts the transmission at the drop. -> (cut, the piece before it or None)."""
        k = len(self._frames)
        paging = self.keyups == "paging"
        if self._hold is not None and self._hold_frames() >= self.min_frames:
            g0, g1, why = self._hold
            self._hold = None
            return True, self._split(g0, g1, why)
        for c in list(self._cands):
            g0, g1, checked, level = c
            if k - g1 > EDGE_SEARCH or (paging and checked):
                self._cands.remove(c)
                continue
            if k - g1 <= RETURN_FRAMES:
                continue
            if not checked:
                c[2] = True
                ret = self._qs[g1:g1 + RETURN_FRAMES + 1]       # (level: without its first frame, part hiss)
                if min(ret) < self.close_db:            # a flicker, not a carrier back
                    self._cands.remove(c)
                    continue
                if paging and (self._last[3] if g1 == 0 and self._last else
                               g1 - g0 <= HANG_FRAMES or self._ringing(g0)):
                    continue                            # paging: only across a long drop with no tone ringing
                why = ""
                if (not paging and self._split_frames and max(ret) >= self.open_db
                        and sum(v < FULL_DB for v in self._qs[g0:g1]) >= self._split_frames):
                    why = "gap"
                elif self.jump_db is not None:
                    if level is None:
                        before = [v for v in self._qs[:g0] if v >= self.close_db]
                        level = float(np.median(before)) if before else None
                    if level is not None and min(ret[1:]) - level >= self.jump_db:
                        why = "level"
                if not why and not paging and g1 > 0 and self._post_id(g0):
                    why = "id"
                if why and g1 == 0:
                    return True, self._split(g0, g1, why)       # (a continuation: nothing to cut, only its link)
                if why and self._worth(g0):
                    self._hold_cut(c, why)
                    continue
            if not paging and k - g1 in PRE_ID_AT and self._pre_id(g1, k) and (g1 == 0 or self._worth(g0)):
                if g1 == 0:
                    return True, self._split(g0, g1, "id")
                self._hold_cut(c, "id")
        return False, None

    def _hold_cut(self, c: list, why: str) -> None:
        """A key-up found at candidate c: held, not cut yet, until its carrier is a transmission of its own (min_open_s
        of it, ID bursts not counted). A reply that ends sooner stays in this transmission, as without key-ups: no
        audio is lost to the minimum, and no row is a blip. A later key-up found before then takes its place (the short
        one stays with the transmission before it)."""
        self._hold = (c[0], c[1], why)
        if c in self._cands:
            self._cands.remove(c)

    def _hold_frames(self) -> int:
        """Frames of carrier (at close_db, not an ID burst) the held key-up has had since it came back, up to its own
        end (a drop of SHORT_GAP_FRAMES: what comes after is another key-up's, never counted as this one's)."""
        g1 = self._hold[1]
        idl = self._idlike if len(self._idlike) == len(self._frames) else [False] * len(self._frames)
        n = off = 0
        for v, b in zip(self._qs[g1:], idl[g1:]):
            if v < self.close_db:
                off += 1
                if off >= SHORT_GAP_FRAMES:
                    break
                continue
            off = 0
            n += not b
        return n

    def _worth(self, g0: int) -> bool:
        """What came before the drop at g0 is a key-up of its own: speech on it, or an ID burst. (Dead carrier, or
        flutter before a late pre-ID, stays with what follows: no row that is only a click.)"""
        return sum(self._said[:g0]) >= CONTENT_FRAMES or (self._idish(g0 - EDGE_SEARCH, g0) and bool(
            self._id_runs(self._frames[max(0, g0 - EDGE_SEARCH):g0])))

    def _ringing(self, g0: int) -> bool:
        """Paging: a tone (alert tone, a held single tone) ringing into the drop at g0, in the last 0.2 s of carrier
        before it: a fade inside a page's tones, never the end of a transmission."""
        on = [f for f, v in zip(self._frames[max(0, g0 - 8):g0], self._qs[max(0, g0 - 8):g0]) if v >= self.close_db]
        if len(on) < 2:
            return False
        x = np.concatenate(on[-4:])
        S = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        f = np.fft.rfftfreq(len(x), 1 / RATE)
        band = (f >= VOICE_BAND[0]) & (f <= VOICE_BAND[1])
        if not S[band].sum():
            return False
        peak = f[band][np.argmax(S[band])]
        return float(S[band & (np.abs(f - peak) <= 25)].sum() / S[band].sum()) >= TONE_SHARE

    def _idish(self, a: int, b: int) -> bool:
        """Frames a..b could hold an ID burst (a frame mostly in the ID band): a cheap look before _id_runs. True when
        it can't tell (frames added without _track)."""
        if len(self._idlike) != len(self._frames):
            return True
        return any(self._idlike[max(0, a):b])

    def _id_runs(self, frames: list[np.ndarray]) -> list[tuple[int, int]]:
        """The ID bursts in these frames: (first, last frame), ID_RUN id_burst_frames in a row or more."""
        if len(frames) < 2:
            return []
        flags = id_burst_frames(np.concatenate(frames))
        out, i, hop = [], 0, FRAME // 2
        while i < len(flags):
            if not flags[i]:
                i += 1
                continue
            e = i
            while e + 1 < len(flags) and flags[e + 1]:
                e += 1
            if e - i + 1 >= ID_RUN:
                out.append((i * hop // FRAME, min(len(frames) - 1, (e * hop + FRAME - 1) // FRAME)))
            i = e + 1
        return out

    def _pre_id(self, g1: int, k: int) -> bool:
        """An ID burst at the start of what came back at frame g1, nothing said before it: a radio keyed there
        (traffic channels only)."""
        if k - g1 < ID_RUN or self.keyups != "traffic" or not self._idish(g1, k):
            return False
        body = self._frames[g1:k]
        runs = self._id_runs(body)
        if not runs:
            return False
        talk = speech_frames(body)
        return sum(talk[:max(0, runs[0][0] - 1)]) < EDGE_SPEECH_FRAMES

    def _post_id(self, g0: int) -> bool:
        """An ID burst just before the drop at frame g0, nothing said after it: a radio unkeyed there."""
        if not self._idish(g0 - EDGE_SEARCH, g0):
            return False
        body = self._frames[max(0, g0 - EDGE_SEARCH):g0]
        runs = self._id_runs(body)
        if not runs:
            return False
        talk = speech_frames(body)
        return sum(talk[runs[-1][1] + 2:]) < EDGE_SPEECH_FRAMES

    def _split(self, g0: int, g1: int, why: str) -> Segment | None:
        """Cut the open transmission at the drop: frames before g0 are one key-up (returned), g1 on the next (still
        open), the hiss between dropped. Neither waits for the hang."""
        frames, qs, start, up = self._frames, self._qs, self._start, self._up_db
        piece, cont = self._piece, self.continuing
        if g1 == 0:                                     # a continuation that is a key-up of its own: nothing to cut
            self.continuing, self._live, self._chain_start = False, False, self._start
            last = self._last
            self._piece = (last[1] if last[1] is not None else last[0], last[0], why) if last else None
            self._cands = []
            return None
        breaks = [b for b in self._breaks if b[1] < g0]
        head = list(frames[:g0])
        for b0, b1 in breaks:
            head[b0:b1] = [np.zeros_like(f) for f in head[b0:b1]]
        seg = self._segment(head, qs[:g0], start, up, breaks, after=frames[g0])
        self._begin(frames[g1], qs[g1], start + g1 * FRAME / RATE, up_db=self.close_db)
        for f, v in zip(frames[g1 + 1:], qs[g1 + 1:]):
            self._track(f, v)
        if seg is None:
            self._piece = (piece[0], piece[1], why) if piece else None
            return None
        seg.reason, seg.cont = "key-up", cont
        self._mark(seg, piece)
        self._remember(seg, qs[:g0])
        self._piece = (seg.first_start, seg.start, why)
        return seg

    def _mark(self, seg: Segment, piece: tuple | None) -> None:
        """A piece of a split recording: linked to the piece before it and the recording's first."""
        if piece is None:
            seg.first_start = seg.start
        else:
            seg.first_start, seg.prev_start, seg.split = piece

    def _remember(self, seg: Segment, qs: list[float], ringing: bool = False) -> None:
        """The transmission just closed: its start, its recording's first piece and its quieting, for a continuation
        that may be a key-up of its own."""
        if self.keyups:
            up = [v for v in qs if v >= self.close_db]
            self._last = (seg.start, seg.first_start, float(np.median(up)) if up else seg.quieting_db, ringing)

    def _begin(self, frame: np.ndarray, q: float, start: float, up_db: float | None = None) -> None:
        if not self.open:   # (open again straight after a max-length cut: the same transmission's next piece)
            near = self._n - self._closed_n <= BUSY_GAP_FRAMES
            self._chain_strong, self._chain_had = self._prev_strong and near, self._prev_had and near
        if not self.open and (self.open_since is None or self._n - self._closed_n > BUSY_GAP_FRAMES):
            self.open_since = start
        self.open, self._start, self._chain_start = True, start, start
        self._frames, self._qs, self._quiet_run = [frame], [q], 0
        self._keyed = False
        self._level, self._drop_run, self._rise_run = None, 0, 0
        self._up_db = self.open_db if up_db is None else up_db
        self._content, self._live, self._breaks, self.continuing = 0, False, [], False
        self._recent.clear()
        self._vdb, self._hdb, self._floors = [], [], None
        self._stats, self._lines, self._carry, self._checked, self._lines_all = [], _Lines(), _Lines(), 0, None
        self._st = np.zeros((0, 5))
        self._last_said, self._strong_last, self._saw_strong = -1, -1, False
        self._recent_said.clear()
        self._said = [False]                # per frame: tones / speech on the carrier (the voice band over its hiss)
        self._idlike = [False]              # per frame: ID-band heavy (traffic key-ups only)
        self._last_content = -1
        self.content_at = None
        self._cont_left, self._cont_run = 0, []
        self._cands, self._piece, self._hold = [], None, None

    def _resume(self) -> None:
        """The transmission just opened came back inside the continuation window: it continues the last."""
        self.continuing, self._live, self._chain_start = True, self._cont_live, self._cont_chain
        self._chain_strong = self._chain_had = self._prev_own
        if self._prev_lines is not None:                # (its lines go on counting: a whistle can't requalify)
            self._carry, self._lines = self._prev_lines.prune(self._n).copy(), self._prev_lines.copy()
        if self.keyups and self._last is not None:      # a new key-up instead? (_keyup_check: level, ID)
            self._cands.append([0, 0, False, self._last[2]])

    def flush(self, reason: str = "stopped") -> Segment | None:
        """The audio stopped (rtl_fm stalled, died, or was stopped) with the squelch open: what was
        heard so far is a transmission (it used to be dropped with the squelch)."""
        self._cont_left = 0
        seg = self._close(len(self._frames), reason) if self.open else None
        self.open_since = None          # no more audio: nothing to bridge
        return seg

    def _close(self, n: int, reason: str = "") -> Segment | None:
        """Close the squelch; the transmission is its first n frames (the rest is dropped)."""
        frames, qs, start = self._frames[:n], self._qs[:n], self._start
        after = self._frames[n] if n < len(self._frames) else None     # (the end of a burst sent to the last moment)
        live, cont, breaks = self._live, self.continuing, [b for b in self._breaks if b[1] < n]
        piece, self._hold = self._piece, None         # (a key-up still held: never cut, one transmission as before)
        ring = self.keyups == "paging" and self._ringing(n)     # (a continuation after it: not a key-up of its own)
        self._frames, self._qs, self.open, self.continuing = [], [], False, False
        self._closed_n = self._n
        self._prev_lines = self._lines.copy()
        own = self._saw_strong or self._strong_last >= 0              # (its own: never what it inherited)
        cut = reason == "max length"
        self._prev_own, self._prev_strong, self._prev_had = own, own and cut, (own or self._chain_had) and cut
        for g0, g1 in breaks:   # carrier gone (hiss) inside the hang: silence, as a radio's squelch would
            frames[g0:g1] = [np.zeros_like(f) for f in frames[g0:g1]]
        try:
            seg = self._segment(frames, qs, start, self._up_db, breaks, after)
        except Exception as e:
            # (its state is already cleared: the frames go with the error, untrimmed, for the receiver to keep)
            _attach_raw(e, self, frames, qs, start)
            raise
        if seg is not None and piece is not None:
            self._mark(seg, piece)
        if seg is not None:
            self._remember(seg, qs, ring)
        if seg is None and reason == "quiet":
            self.shorts.append(self.clock())        # a noise opening (or a blip): nothing kept
        # A window only after a page (or a continuation with tones / speech of its own) went quiet, and
        # only while the page and its continuations span under 2 minutes: they can't chain on noise at
        # the close threshold (#116). After a max-length split the next part has to reach open_db.
        # A unit's key-up cut from a page (keyups: piece) is no page: nothing of it to wait for.
        window = (live and self._cont_frames > 0 and reason == "quiet" and (not cont or 0 <= self._last_content < n)
                  and self.clock() - self._chain_start < CHAIN_S and piece is None)
        self._cont_left, self._cont_run, self._cont_live = (self._cont_frames if window else 0), [], live
        self._cont_chain = self._chain_start
        if seg is not None:
            seg.reason, seg.cont = reason, cont
            if window:
                seg.hold_until = self.clock() + self._cont_frames * FRAME / RATE
        return seg

    def _steady(self, n: int, storm: bool = False, whole: bool = False) -> Segment | None:
        """The squelch has been open STEADY_FRAMES with nothing on it (#116): not a carrier anyone is using.
        The transmission, if it had tones, speech or data, ended at frame n (the last of them + the hang);
        the rest is dropped. The hiss reference is relearned from what held it open, so that level can't
        open the squelch again (it comes back up by itself, as the idle level is learned, once that goes).
        Nothing at all on it: dropped, except a strong keyed carrier on a paging channel, kept whole ("carrier").
        Either way self.steady says what it was (the receiver logs it: a hold never ends unseen). storm: two minutes
        of the floor rule's speech only (feed): nothing on it, as on main (a strong one: its first 30 s a carrier row,
        under the cap); whole: a piece of a chain that had tones or STEADY_DB (a long page's), kept whole as a carrier
        row at any level, under the same cap."""
        hold = [self.hiss * 10 ** (-v / 10) for v in self._qs[n:]]
        held = self._frames[n:] or self._frames                         # (the dead air of what held it)
        floors = _floors(np.abs(np.fft.rfft(np.stack(held) * self._win, axis=1)) ** 2) if held else None
        lines = (self._lines_all or self._lines).since(self._n - len(self._frames) + 1 + n)   # (the held part's only)
        held_s, q, start = len(self._frames) * FRAME / RATE, float(np.median(self._qs)), self._start
        content, kept, capped, now = self._last_content >= 0 and not storm, False, False, self.clock()
        # (log only) the last HOLD_PL_S of the held carrier, copied before the frames go: the receiver's CTCSS estimate
        self.steady_audio = np.concatenate(self._frames[-HOLD_PL_FRAMES:]) if self._frames else None
        strong = (self._paging and self.keyed and q >= static_db(self.open_db)) or whole
        if content:
            seg = self._close(n, "steady")
        elif strong and (self._carrier_row_at is None or now - self._carrier_row_at >= CARRIER_ROW_S):
            # A paging channel keyed by a strong carrier (a transmitter, not a spur or a hiss learned high: the
            # static line, sizeup/channels.py) with nothing heard on it: a recording all the same, never thrown
            # away unheard (a page with no audio is still something on the air someone may want to play back;
            # 29 s of it was a row already, 30 s left nothing at all). One per CARRIER_ROW_S: a carrier keyed
            # over and over with nothing on it is one row, not one every 30 s.
            seg = self._close(STEADY_FRAMES if storm and not whole else len(self._frames), "carrier")
            kept = seg is not None
            if kept:
                self._carrier_row_at = now
        else:                                       # nothing at all since it opened (strong: over the cap)
            capped = strong
            self._frames, self._qs, self.open, self.continuing = [], [], False, False
            self._closed_n, self._cont_left, self._cont_run = self._n, 0, []
            self._prev_strong = self._prev_had = self._prev_own = False
            seg = None
        if self._carrier is None and self.hiss > 0:
            # the reference from before the hold (never the relearned one: a hold opened over a held carrier, then
            # held again, keeps the first carrier's reference)
            self._carrier = _Carrier(self.levels, self.hiss, start)
        if self._carrier is not None:
            self._carrier.floors = floors               # (the carrier that held it this time)
            self._carrier.lines = lines
            self._carrier.storm = storm
        self.levels = deque(hold, maxlen=HISTORY_FRAMES)
        self.hiss = float(np.percentile(np.fromiter(self.levels, float), 80))
        self.relearned += 1
        self.steady = (held_s, q, content, kept, capped)
        return seg

    def _watch_carrier(self, frame: np.ndarray, spec: np.ndarray, lvl: float) -> bool:
        """Closed after a steady hold (the hiss reference relearned from the carrier that held it): that carrier, frame
        by frame, against the reference from before it. Content on it (tones or speech: content_mask's rules, against
        the held carrier's own dead air, in DENSE_FRAMES of the last 20, as an open squelch counts it) opens a
        transmission there, from PRE_CONTENT_FRAMES before the first of it, with the old reference back: a page keyed
        on a carrier that was already up is never lost to the relearned reference (under it, the carrier reads ~0 dB,
        and tones and speech add nothing at 4-7.5 kHz). The carrier gone (under close_db against the old reference for
        the hang): the old reference is back at once, so a page right after it opens as it would have before the hold.
        True: it opened."""
        c = self._carrier
        q = 10 * np.log10(c.hiss / lvl)
        if q < self.close_db:
            c.gone += 1
            c.recent.clear()
            if c.gone > HANG_FRAMES:
                self._restore()
                self.carrier_gone = (self.clock() - c.gone * FRAME / RATE - c.start, c.start)   # its real length
            return False
        c.gone = 0
        vband = float(spec[self._vb].mean())
        vdb, hdb = 10 * np.log10(vband + 1e-20), 10 * np.log10(lvl)
        share, peak = self._peak(spec)
        if c.lines is None:
            c.lines = _Lines()
        c.lines.add(peak, self._n, share)
        if self._n % LINE_GAP_FRAMES == 0:
            c.lines.prune(self._n)
        verdict = self._floor_content(vdb, hdb, share, peak, q, c.floors, c.lines, self._n, self.close_db)
        said = vband >= lvl * 10 ** (STEADY_DB / 10) or verdict == "tone" or (verdict == "speech" and not c.storm)
        c.recent.append((frame, said, q, vdb, hdb))
        if sum(x[1] for x in c.recent) < DENSE_FRAMES:
            return False
        run = list(c.recent)
        first = next(i for i, x in enumerate(run) if x[1])
        run = run[max(0, first - PRE_CONTENT_FRAMES):]
        self._restore()
        self._begin(run[0][0], run[0][2], self.clock() - len(run) * FRAME / RATE, up_db=self.close_db)
        self._vdb, self._hdb = [x[3] for x in run[1:]], [x[4] for x in run[1:]]
        c.lines.prune(self._n)
        self._carry, self._lines = c.lines.copy(), c.lines.copy()   # (a whistle on the held carrier stays one)
        for f, _content, v, _vdb, _hdb in run[1:]:
            self._frames.append(f)
            self._qs.append(v)
            self._said.append(_content)
            self._idlike.append(False)
            self._recent.append(_content)
        self._last_content = len(self._frames) - 1
        self.content_at = self._start + len(self._frames) * FRAME / RATE
        self.carrier_opens += 1
        return True

    def _restore(self) -> None:
        """The hiss reference from before the steady hold, back (_watch_carrier)."""
        c, self._carrier = self._carrier, None
        self.levels, self.hiss = c.levels, c.hiss

    def _set_floor(self, q: float | None) -> None:
        self.floor, self._floor_gone, self._under = q, 0, []
        self._held.clear()

    def _background(self, n: int) -> Segment | None:
        """The last 4 s (from frame n on) are the background carrier: no ID, nothing said. The
        transmission, if there was one, ended where it began: keep that part, drop the rest."""
        qs = self._qs[:n]
        self._set_floor(float(np.median(self._qs[n:])))
        floor = self.floor
        if n == 0 or not (self._piece is not None or any(data_frames(self._frames[:n]))
                          or speech_seconds(np.concatenate(self._frames[:n])) >= BACKGROUND_SPEECH_S
                          or sum(v >= floor + self.drop_db for v in qs) >= self.min_frames):
            self._frames, self._qs, self.open = [], [], False      # the background all along
            self._closed_n = self._n
            self._prev_strong = self._prev_had = self._prev_own = False
            return None
        if max(qs) >= floor + 2 * EDGE_DB:  # a stronger key-up: the background's start isn't part of it
            stop = max(1, n - BACKGROUND_STEP)
            while n > stop and qs[n - 1] < floor + EDGE_DB:
                n -= 1
        return self._close(n, "background")

    def _watch_floor(self, frame: np.ndarray, q: float) -> bool:
        """Closed, with a background carrier on the channel. Follows it: gone once it's under close_db,
        lower once it's well under the floor (so a floor set by a strong carrier can't block the
        key-ups after it). True: an ID or speech was heard on it, and a transmission opened there."""
        self._floor_gone = self._floor_gone + 1 if q < self.close_db else 0
        if self._floor_gone > HANG_FRAMES:
            self._set_floor(None)
            return False
        if q < self.floor - self.drop_db:
            self._under.append(q)
            if len(self._under) > HANG_FRAMES:
                low = float(np.median(self._under))
                self._set_floor(low if low >= self.close_db else None)
                return False
        else:
            self._under = []
        self._held.append((frame, q))
        if self._n % REOPEN_STEP:
            return False
        # The carrier at the floor's level (frames from a weaker one coming in aren't compared with it)
        lo = max(self.close_db, self.floor - self.drop_db)
        on = [i for i, (_f, v) in enumerate(self._held) if v >= lo]
        if len(on) < REOPEN_FRAMES // 2:
            return False
        frames = [self._held[i][0] for i in on]
        if not any(data_frames(frames)) and speech_seconds(np.concatenate(frames)) <= BACKGROUND_SPEECH_S:
            return False
        held = list(self._held)[on[0]:]
        self._held.clear()
        self._begin(held[0][0], held[0][1], self.clock() - len(held) * FRAME / RATE, up_db=self.close_db)
        for f, v in held[1:]:
            self._frames.append(f)
            self._qs.append(v)
        return True

    def _segment(self, frames: list[np.ndarray], qs: list[float], start: float,
                 up_db: float | None = None, breaks: list[tuple[int, int]] = (),
                 after: np.ndarray | None = None) -> Segment | None:
        # Keep the carrier-up span: first to last frame fully quieted.
        # Carrier-up span: from the first fully quieted frame to the last frame still above the
        # hold-open level. (Ending at the last *fully* quieted frame cut a 60 s South 2 page at 17 s:
        # quieting dips under open_db during long pages while the carrier is still up.)
        up_db = self.open_db if up_db is None else up_db
        up = [i for i, v in enumerate(qs) if v >= up_db]
        # (never over the level it opened at: a squelch save mid-transmission raising Close over every frame of it
        # left this empty, an IndexError that ended the channel's reader)
        held = [i for i, v in enumerate(qs) if v >= min(self.close_db, up_db)]
        if not up:
            return None
        i0, i1 = up[0], held[-1]
        quieting = float(np.median(qs[i0:i1 + 1]))
        body = frames[i0:i1 + 1]
        data = data_frames(body)
        talk = speech_frames(body)
        bursts: list[np.ndarray] = []
        # Cut data bursts off both ends. Radios hold the carrier a moment around the ID
        # (FG1 bench: up to ~0.15 s of dead air beyond it), and the frames where the burst
        # starts/ends are only partly burst, so one more frame goes with it. What lies between a
        # burst and the edge goes too, so it must be that dead air, not speech (SPEECH_DB).
        lo, hi = 0, len(body) - 1
        for _ in range(2):
            k = next((j for j in range(lo, min(lo + EDGE_SEARCH, hi + 1)) if data[j]), None)
            if k is None or sum(talk[lo:max(lo, k - 1)]) >= EDGE_SPEECH_FRAMES:
                break
            e = k
            while e + 1 <= hi and data[e + 1]:
                e += 1
            bursts.append(np.concatenate(body[max(lo, k - 1):min(hi, e + 1) + 1]))
            lo = e + 2
        for _ in range(2):
            k = next((j for j in range(hi, max(hi - EDGE_SEARCH, lo - 1), -1) if data[j]), None)
            if k is None or sum(talk[k + 2:hi + 1]) >= EDGE_SPEECH_FRAMES:
                break
            b = k
            while b - 1 >= lo and data[b - 1]:
                b -= 1
            piece = body[max(lo, b - 1):min(hi, k + 1) + 1]
            nxt = frames[i0 + len(body)] if i0 + len(body) < len(frames) else after
            if k == len(body) - 1 and nxt is not None:
                piece = piece + [nxt]       # a burst to the carrier's last moment: its end is in the frame after it
            bursts.append(np.concatenate(piece))
            hi = b - 2
        if hi - lo + 1 < self.min_frames:
            if not bursts:
                return None
            # A key-up that is only an ID burst (+ dead carrier): still a transmission (who keyed),
            # kept at its length with the audio blanked, so nothing reads the data tones as speech.
            audio = np.zeros(len(body) * FRAME, np.float32)
            t0 = start + i0 * FRAME / RATE
            return Segment(t0, t0 + len(audio) / RATE, audio, quieting, bursts, qs=qs[i0:i1 + 1],
                           q_levels=(self.open_db, self.close_db))
        audio = np.concatenate(body[lo:hi + 1]).astype(np.float32)
        t0 = start + (i0 + lo) * FRAME / RATE
        seg = Segment(t0, t0 + len(audio) / RATE, audio, quieting, bursts)
        seg.breaks = [(max(0, g0 - i0 - lo) * FRAME / RATE, (g1 - i0 - lo) * FRAME / RATE)
                      for g0, g1 in breaks if i0 + lo < g1 <= i0 + hi]
        seg.q_open = float(np.median(qs[i0:i0 + LEVEL_FRAMES]))
        seg.q_close = float(np.median(qs[max(i0, i1 - LEVEL_FRAMES + 1):i1 + 1]))
        seg.q_max = float(max(qs[i0:i1 + 1]))
        seg.hiss_db = float(10 * np.log10(self.hiss)) if self.hiss > 0 else None
        seg.floor_db = self.floor
        seg.qs, seg.q_levels = qs[i0 + lo:i0 + hi + 1], (self.open_db, self.close_db)   # (#1071: quality, its worker's)
        return seg


# The standard CTCSS (PL) tones, Hz. FG1 runs PL 100.0 (docs/PLAN.md): a carrier without it may be another user or interference.
CTCSS_HZ = (67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9,
            114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3,
            173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1,
            233.6, 241.8, 250.3, 254.1)
CTCSS_OVER_DB = 12.0           # a tone's line this far over the 60-260 Hz band's median: something is there
CTCSS_MARGIN_DB = 6.0          # ... and this far over the next tone (not its own line) and mains hum: which tone
CTCSS_TOL_HZ = 0.6             # a radio's tone this close to its nominal
HOLD_PL_S = 4.0                # a steady hold's last 4 s of audio kept for the log's CTCSS estimate (measurement only)
HOLD_PL_FRAMES = int(HOLD_PL_S * RATE / FRAME)
CTCSS_MAX_S = 4.0              # looked for in the first 4 s
CTCSS_RUN_S = 0.4              # dead air between words: runs at least this long, each its own spectrum
HUM_HZ = (60.0, 120.0, 180.0, 240.0)


def _power(x: np.ndarray, n: int) -> np.ndarray:
    w = np.hanning(len(x))
    return np.abs(np.fft.rfft((x - x.mean()) * w, n)) ** 2 / float(np.sum(w ** 2))


def ctcss_estimate(audio: np.ndarray, rate: int = RATE) -> tuple[str, float | None]:
    """An estimate of the CTCSS (PL) tone on a transmission's audio (as demodulated: the sub-audible tone is still
    in it): ("tone", Hz), ("none", None): no line stands out, or ("unsure", Hz or None).

    Only dead air is trusted: the runs of it at least CTCSS_RUN_S long (each phase-continuous, never spliced),
    their power spectra added. "tone" needs the line CTCSS_OVER_DB over the band, CTCSS_MARGIN_DB over the next
    tone (97.4 / 100.0 are 2.6 Hz apart) and over mains hum, not beside a hum line, and the same tone the strongest
    in at least two separate pieces of dead air (a voice harmonic wanders; a PL doesn't). With too little dead air
    the whole clip is looked at, and says at most "unsure": speech's harmonics sit in the same 60-260 Hz. A
    diagnostic (Settings > Radios > Squelch), never a gate."""
    a = np.asarray(audio, dtype=np.float64)[:int(CTCSS_MAX_S * rate)]
    if len(a) < rate // 2 or not np.any(a):
        return "unsure", None
    runs: list[np.ndarray] = []
    if rate == RATE:
        fr = [a[i:i + FRAME] for i in range(0, len(a) - FRAME + 1, FRAME)]
        sp = speech_frames(fr)
        k = 0
        while k < len(fr):
            if sp[k]:
                k += 1
                continue
            e = k
            while e < len(fr) and not sp[e]:
                e += 1
            if (e - k) * FRAME >= CTCSS_RUN_S * rate:
                runs.append(a[k * FRAME:e * FRAME])
            k = e
    run_len = int(CTCSS_RUN_S * rate)
    pieces = [r[i * (len(r) // m):(i + 1) * (len(r) // m)] for r in runs for m in [max(1, len(r) // run_len)]
              for i in range(m)]
    whole = len(pieces) < 2
    if whole:
        runs = [a]
    n = 1 << int(np.ceil(np.log2(max(4 * rate, 4 * max(len(r) for r in runs)))))
    f = np.fft.rfftfreq(n, 1 / rate)
    band = (f >= 60) & (f <= 260)
    near = {t: (f >= t - CTCSS_TOL_HZ) & (f <= t + CTCSS_TOL_HZ) for t in (*CTCSS_HZ, *HUM_HZ)}

    def pick(spec: np.ndarray) -> tuple[float, dict, float]:
        p = {t: float(spec[near[t]].max()) for t in CTCSS_HZ}
        return max(p, key=p.get), p, float(np.median(spec[band])) + 1e-18

    spec = sum(_power(r, n) for r in runs)
    best, p, floor = pick(spec)
    if 10 * np.log10(p[best] / floor) < CTCSS_OVER_DB:
        return "none", None
    margin = 10 ** (CTCSS_MARGIN_DB / 10)
    other = max(v for t, v in p.items() if abs(t - best) > 2 * CTCSS_TOL_HZ)
    hum = max(float(spec[near[h]].max()) for h in HUM_HZ)
    if (whole or other * margin > p[best] or hum * margin > p[best]
            or any(abs(best - h) <= 2 * CTCSS_TOL_HZ for h in HUM_HZ)):
        return "unsure", best
    if sum(1 for x in pieces if pick(_power(x, n))[0] == best) < 2:
        return "unsure", best
    return "tone", best


def pl_text(est: tuple[str, float | None]) -> str:
    """'PL est. 100', 'PL est. none', 'PL est. unsure': for a log line."""
    v, hz = est
    return f"PL est. {hz:g}" if v == "tone" else f"PL est. {v}"


def pl_tag(est: tuple[str, float | None]) -> str:
    """'PL 156.7' | 'PL none' | 'PL ?' (unsure, or no estimate): the same tokens on the recording-end and hold lines (a regex "PL \\S+" finds them)."""
    v, hz = est
    return f"PL {hz:g}" if v == "tone" and hz else "PL none" if v == "none" else "PL ?"


def safe_pl_tag(audio: np.ndarray | None) -> str:
    try:
        return pl_tag(ctcss_estimate(audio)) if audio is not None else "PL ?"
    except Exception:  # noqa: BLE001 - a diagnostic, never in the way of the log line
        return "PL ?"


def _attach_raw(e: BaseException, sq, frames: list, qs: list, start: float) -> None:
    """An error closing a transmission (NoiseSquelch._close): its frames as heard, untrimmed, on the error
    (e.segment, reason "error"), so the receiver keeps them (NfmReceiver._processing_error). Never raises."""
    try:
        if len(frames) >= max(1, sq.min_frames):
            audio = np.concatenate(frames).astype(np.float32)
            e.segment = Segment(start, start + len(audio) / RATE, audio, float(np.median(qs)), reason="error",
                                qs=list(qs), q_levels=(sq.open_db, sq.close_db))
    except Exception:  # noqa: BLE001
        pass


def min_frames(min_open_s: float | None) -> int:
    """min_open_s in whole frames (None: MIN_FRAMES)."""
    return MIN_FRAMES if min_open_s is None else max(1, round(float(min_open_s) * RATE / FRAME))


def _mmss(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def squelch_levels(sq: NoiseSquelch) -> str:
    """Quieting against the thresholds and the idle hiss it is measured from, for a log line."""
    q, hiss = sq.quieting_db, sq.hiss_db
    floor = f" · background carrier {sq.floor:.1f} dB" if sq.floor is not None else ""
    return (f"quieting {'?' if q is None else f'{q:.1f}'} dB (opens at {sq.open_db:g}, closes under {sq.close_db:g})"
            f" · idle hiss {'?' if hiss is None else f'{hiss:.1f}'} dB (relative){floor}")


@dataclass
class Channel:
    mhz: float
    label: str                 # "South 2", "FG1"
    ctcss: float | None = None


# A squelch made again after a processing error (NfmReceiver._processing_error) keeps these of the old one (_carry)
# while its reference checks out, unless the reader is faulted (readerguard): then it starts over, deaf until it has
# learned again, and Health says so at the same time
CARRY = ("levels", "hiss", "_n", "_carrier_row_at", "floor", "_floor_gone")


def _sane(hiss) -> bool:
    return isinstance(hiss, float) and bool(np.isfinite(hiss)) and hiss > 0


def readable(fd: int, wait_s: float) -> bool:
    """Something to read on fd within wait_s (audio, or its end). poll(), not select(): select() refuses a descriptor
    numbered 1024 or more (FD_SETSIZE) with a ValueError, whatever else is asked of it (#457)."""
    if not hasattr(select, "poll"):
        return bool(select.select([fd], [], [], wait_s)[0])
    p = select.poll()
    p.register(fd, select.POLLIN)
    return bool(p.poll(max(0.0, wait_s) * 1000.0))


class NfmReceiver:
    """rtl_fm on one channel, feeding a NoiseSquelch; finished segments go to on_segment."""

    def __init__(self, rtl_fm: str, device: str, gain_db: float | None, channel: Channel,
                 on_segment: Callable[[Channel, Segment], None],
                 on_event: Callable[[str], None] = lambda m: None,
                 open_db: float = OPEN_DB, drop_db: float | None = None,
                 hang_s: float | None = None, continue_s: float = 0.0,
                 close_db: float = CLOSE_DB, min_open_s: float | None = None, keyups: str = "",
                 split_s: float = 0.0, jump_db: float | None = None):
        self.rtl_fm, self.device, self.gain_db, self.channel = rtl_fm, device, gain_db, channel
        self.keyups, self.split_s, self.jump_db = keyups, split_s, jump_db    # key-ups (NoiseSquelch, module doc)
        self.on_segment, self.on_event = on_segment, on_event
        self.open_db, self.drop_db, self.hang_s, self.continue_s = open_db, drop_db, hang_s, continue_s
        self.close_db, self.min_open_s = close_db, min_open_s
        self.shorts: deque[float] = deque(maxlen=2000)     # short opens, kept across rtl_fm restarts
        self.squelch = self.new_squelch()
        self.state, self.detail, self.restarts = "starting", "", 0
        self.last_heard: float | None = None   # end of the last transmission
        self._stderr: deque[str] = deque(maxlen=20)
        self.tuner = ""                         # the tuner rtl_fm reported on its dongle ("Rafael Micro R820T")
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self.clock: Callable[[], float] = time.time
        self._stuck: float | None = None        # busy_since of the open spell logged as stuck
        self._steady_seen: tuple | None = None  # the squelch's last steady hold, logged (_watch_open)
        self._carrier_opens_seen = 0            # ... and its opens on the held carrier (a new squelch: from 0)
        self._pl_pool = None                    # (log only) the CTCSS estimate of a hold, off the reader thread
        self._hold_pl = "PL ?"                  # the last steady hold's, for the "held carrier went" line
        self._gone_seen: tuple | None = None    # ... and the held carrier going (its real length)
        self._gone: float | None = None         # when its dongle went absent (logged once; once again when back, #547)
        # when this episode of down/absent began and its restarts then: "running again" is said at the first audio after
        self._down_since: float | None = None
        self._down_restarts = 0
        # (#703) the app's: a stall with no audio at all since its rtl_fm started (on_stall), and audio (on_audio:
        # the first of each start). Each called from this receiver's own thread; one that raises is ignored.
        self.on_stall: Callable[[], None] | None = None
        self.on_audio: Callable[[], None] | None = None
        # Its finished transmissions, off the reader (SegmentWorkers, module doc): from start(), its owner's (workers:
        # the App's, the same for every receiver of the channel) or its own. One never started (the tests' receivers,
        # fed by hand) hands each to on_segment at once, as before.
        self.workers: SegmentWorkers | None = None
        self.segments: SegmentWorkers | None = None
        self._thread: threading.Thread | None = None
        # its reader's processing errors (module doc): never the end of it
        self.errors = ReaderErrors(f"{channel.label} reader", lambda m: self.on_event(m))

    def _absent(self, detail: str) -> None:
        """Its dongle isn't there (looked for again every 15 s): said once, not at every look (#547)."""
        self._went_down()
        if self._gone is None:
            self._gone = self.clock()
            self.on_event(f"{self.channel.label}: {detail} (looking again every 15 s)")
        self.state, self.detail = "absent", detail

    def _present(self) -> None:
        """Audio again after its dongle was absent: said once (#547). The first audio of each start (#703: on_audio)."""
        self._hook(self.on_audio)
        if self._gone is not None:
            self.on_event(f"{self.channel.label}: dongle '{self.device_name}' back after {_mmss(self.clock() - self._gone)}")
            self._gone = None
        if self._down_since is not None:        # (flag check only: the first chunk of a start, never per frame)
            self.on_event(f"{self.channel.label} running again after {_mmss(self.clock() - self._down_since)} "
                          f"({self.restarts - self._down_restarts} restarts)")
            self._down_since = None

    def _went_down(self, restarted: int = 0) -> None:
        """The first down (or absent) of an episode: where "running again" measures from."""
        if self._down_since is None:
            self._down_since, self._down_restarts = self.clock(), self.restarts - restarted

    def _hook(self, fn) -> None:
        try:
            if fn is not None:
                fn()
        except Exception as e:  # noqa: BLE001 - the app's hook never stops the receiver
            self.on_event(f"{self.channel.label}: hook error: {type(e).__name__}: {e}")

    def new_squelch(self) -> NoiseSquelch:
        # Fresh on every rtl_fm start. (It used to be made here without drop_db, so FG1 ran with none
        # of the weaker-carrier rules live: 16:32 on 2026-10-08 was held open 51 s by the background.)
        return NoiseSquelch(open_db=self.open_db, close_db=self.close_db, drop_db=self.drop_db, hang_s=self.hang_s,
                            continue_s=self.continue_s, min_open_s=self.min_open_s, shorts=self.shorts,
                            keyups=self.keyups, split_s=self.split_s, jump_db=self.jump_db)

    def set_squelch(self, open_db: float, close_db: float, min_open_s: float | None) -> bool:
        """Settings > Radios > Squelch, live: the running squelch and every new one (rtl_fm restarts). True if changed."""
        new = (float(open_db), float(close_db), min_open_s if min_open_s is None else float(min_open_s))
        if new == (self.open_db, self.close_db, self.min_open_s):
            return False
        self.open_db, self.close_db, self.min_open_s = new
        self.squelch.set_params(*new)       # the running one, at its next frame (new ones: from the fields above)
        return True

    def argv(self, dev: str | None = None) -> list[str]:
        cmd = [self.rtl_fm, "-M", "fm", "-f", f"{self.channel.mhz:.4f}M", "-s", str(RATE), "-E", "dc"]
        if self.gain_db is not None:
            cmd += ["-g", f"{self.gain_db:g}"]
        dev = self.device if dev is None and not callable(self.device) else dev
        if dev:
            cmd += ["-d", str(dev)]
        return cmd + ["-"]

    @property
    def device_name(self) -> str:
        return (getattr(self.device, "label", None) or getattr(self.device, "serial", None)
                or (self.device if isinstance(self.device, str) else "") or "any")

    def start(self) -> NfmReceiver:
        self._open_segments()
        self._thread = threading.Thread(target=self._run, name=f"nfm-{self.channel.label}", daemon=True)
        self._thread.start()
        return self

    def _open_segments(self) -> None:
        self.segments = self.workers or SegmentWorkers(self.channel.label, lambda ch, seg: self.on_segment(ch, seg),
                                                       lambda m: self.on_event(m))

    def pending(self, label: str | None = None) -> bool:
        """A finished transmission of this channel (label: of that one of its channels) not yet handled."""
        return self.segments is not None and self.segments.pending(label) > 0

    def drain(self, timeout: float = 10.0) -> bool:
        """After stop(): wait (up to timeout s) for its reader to end (what the squelch held goes out: _flush) and for
        every finished transmission to be handled. True if they all were."""
        end = time.monotonic() + timeout
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(max(0.0, end - time.monotonic()))
        return self.segments is None or self.segments.drain(max(0.0, end - time.monotonic()))

    def stop(self) -> None:
        self._stop.set()
        self._kill()
        self._gone = None                       # (#547) stopped while its dongle was gone: nothing left to say

    def status(self) -> dict:
        sq = self.squelch
        q = sq.quieting_db
        # the idle hiss: during a held carrier the one from before it, never the one relearned from the carrier (#1057)
        hiss = getattr(sq, "idle_hiss_db", sq.hiss_db)
        held = getattr(sq, "carrier_db", None)
        since = sq.busy_since if sq.open else None
        open_s = max(0.0, self.clock() - since) if since is not None else None
        out = {"label": self.channel.label, "mhz": self.channel.mhz, "state": self.state,
               "detail": self.detail, "restarts": self.restarts, "open": sq.open,
               "last_heard": self.last_heard,
               "quieting_db": round(q, 1) if q is not None else None,
               # how long RX has been lit without a break, and whether that's too long to be a
               # transmission (station health can alert on "stuck", #116); the squelch's thresholds,
               # in quieting dB down from the idle hiss (hiss_db: that reference, relative dB)
               "open_s": round(open_s, 1) if open_s is not None else None,
               "stuck": bool(open_s is not None and open_s >= STUCK_S and self.state == "ok"),
               "open_db": sq.params[0] if hasattr(sq, "params") else sq.open_db,
               "close_db": sq.params[1] if hasattr(sq, "params") else sq.close_db,
               "hiss_db": round(hiss, 1) if hiss is not None else None,
               "floor_db": round(sq.floor, 1) if sq.floor is not None else None}
        if held is not None:                    # a held carrier (closed, watched): its quieting against the idle hiss
            out["carrier_db"] = round(held, 1)
        if hasattr(sq, "min_frames"):           # the noise squelch (Settings > Radios > Squelch): not airband's
            out["min_open_s"] = round(sq.params[2] * FRAME / RATE, 2)
            out["short_per_min"] = round(sq.short_per_min(self.clock()), 1)
        out.update(self.errors.status())        # errors, error, faulted: from its first processing error
        if out.get("faulted") and self.state == "ok":
            out["word"] = "errors"
            out["detail"] = f"{self.detail} · processing errors: {self.errors.last}"
        elif sq.holding and self.state == "ok":
            # Between a page's carrier dropping and the continuation window ending: not "RX" (nothing
            # is on the air), but not idle either; RX comes back if the page does (GitHub #61).
            out["word"] = "RX hold"
            out["detail"] = f"{self.detail} · carrier dropped, waiting {self.continue_s:g} s for the page to continue"
        return out

    def _kill(self) -> None:
        p = self._proc
        if p and p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait(timeout=3)
            except Exception:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except Exception:
                    pass
        if p is not None:
            # The whole group gone (#275: the channelizer's rtl_sdr under it), so the dongle is closed before the next
            # program opens it: no false "busy" at a retune
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                try:
                    os.killpg(p.pid, 0)
                except (ProcessLookupError, PermissionError, OSError):
                    break
                time.sleep(0.05)

    def _drain(self, proc: subprocess.Popen) -> None:
        for line in iter(proc.stderr.readline, b""):
            text = line.decode(errors="replace").strip()
            self._stderr.append(text)
            if text.startswith("Found ") and text.endswith(" tuner"):
                self.tuner = text[6:-6]          # "Rafael Micro R820T": the dongle's tuner (sizeup/radio/replace.py)

    def _run(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            self._stderr.clear()
            self._tune()
            dev = None
            if callable(self.device):  # a configured serial, looked up right now (never passed as-is)
                dev = self.device()
                if dev is None:          # not plugged in, or two dongles share its serial (#242): never a guess
                    why = getattr(self.device, "why", "")
                    if why:
                        self.state, self.detail = "ambiguous", f"SDR '{self.device_name}': {why}"
                    else:
                        self._absent(f"SDR '{self.device_name}' not plugged in")
                    self._stop.wait(15.0)
                    continue
            try:
                self._proc = subprocess.Popen(self.argv(dev), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                              start_new_session=True, env=child_env())
                threading.Thread(target=self._drain, args=(self._proc,), daemon=True).start()
            except OSError as e:
                self._went_down()
                self.state, self.detail = "down", f"cannot start {self._program()}: {e}"
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 15)
                continue
            self.state, self.detail = "ok", self._ok_detail()
            self.squelch = self.new_squelch()
            got = self._pump(self._proc)
            stalled = self.detail if self.detail in ("rtl_fm stalled", "rtl_sdr stalled") else ""
            # Mid-transmission when the audio stopped: keep what was heard (and say why it ended). Before
            # the kill (up to 3 s for a hung rtl_fm), so RX goes out as soon as the audio is known gone.
            self._safely(lambda: self._flush("stopped" if self._stop.is_set() else
                                             "stall" if stalled else "rtl_fm ended"))
            self._safely(self._watch_open)
            self._kill()
            if self._stop.is_set():
                break
            if self._retuning():         # a scheduled retune between transmissions (radio/am.py): back up at once
                backoff = 2.0
                continue
            err = " ".join(self._stderr)
            if not got and ("No matching devices" in err or "No supported devices" in err):
                # Not plugged in (or a different serial): say so once, look again every 15 s, stay quiet.
                self._absent(f"dongle '{self.device_name}' not connected")
                self._stop.wait(15.0)
                continue
            self.restarts += 1
            self._went_down(1)
            self.state = "down"
            if not got and ("usb_claim_interface" in err or "Failed to open" in err):
                self.detail = f"dongle '{self.device_name}' busy (in use by another program?)"
            elif stalled:                # (#547) a stall is not an exit: say which it was
                self.detail = f"{stalled}: no audio for {STALL_S:g} s"
            else:
                self.detail = f"{self._program()} stopped" if got else f"no audio from {self._program()}"
            self.on_event(f"{self.channel.label} down: {self.detail}")
            if stalled == "rtl_fm stalled" and not got:
                # (#703) opened, then not a byte of audio: the app counts these per dongle. Never the airband
                # channelizer's ("rtl_sdr stalled"): radio/am.py falls back to rtl_fm by itself first
                self._hook(self.on_stall)
            self._stop.wait(2.0 if got else backoff)
            backoff = 2.0 if got else min(backoff * 2, 15)
        if self.segments is not None and self.segments is not self.workers:
            self.segments.close()       # its own workers finish what is queued, then end (drain() waits for them)

    def _program(self) -> str:
        """What this receiver runs, for its messages (radio/am.py: rtl_sdr and the channelizer for several)."""
        return "rtl_fm"

    def _ok_detail(self) -> str:
        return f"{self.channel.label} {self.channel.mhz:.4f}"

    def _flush(self, reason: str) -> None:
        """The audio stopped: what the squelch (each squelch: radio/am.py's several channels) held, delivered now."""
        self._deliver(self.squelch.flush(reason))

    def _tune(self) -> None:
        """Before each rtl_fm start: the frequency to start on (one channel, one frequency here; radio/am.py's schedule)."""

    def _retuning(self) -> bool:
        """rtl_fm was stopped to retune (radio/am.py), not because it failed."""
        return False

    def _pump(self, proc: subprocess.Popen) -> bool:
        fd = proc.stdout.fileno()
        buf, got, last = b"", False, time.monotonic()
        need = FRAME * 2
        while not self._stop.is_set() and proc.poll() is None:
            if not readable(fd, 1.0):
                if time.monotonic() - last > STALL_S:
                    self.detail = "rtl_fm stalled"
                    return got
                continue
            chunk = os.read(fd, 8192)
            if not chunk:
                return got
            if not got:
                self._present()
            got, last = True, time.monotonic()
            buf += chunk
            while len(buf) >= need:
                frame = np.frombuffer(buf[:need], dtype="<i2").astype(np.float64) / 32768.0
                buf = buf[need:]
                try:
                    self._deliver(self.squelch.feed(frame))
                except Exception as e:  # noqa: BLE001 - a processing error never ends the reader (module doc)
                    self._processing_error(e)
            self._safely(self._watch_open)
        return got

    def _processing_error(self, e: Exception, k: int = 0) -> None:
        """A processing error on the reader (k: the squelch it was in, _slots): logged and counted (self.errors), its
        open transmission ended safely (what was heard kept if it can be: an error closing it carries its frames,
        e.segment; else dropped, said why), and that squelch made again (its per-transmission state, and whatever state
        led to the error, gone) keeping its reference (_carry). The reader goes back to its pipe."""
        self.errors.hit(e)
        channel, sq = self._slots()[k]
        try:
            raw = getattr(e, "segment", None)
            if raw is not None:
                self._deliver(raw, channel)
            self._deliver(sq.flush("error"), channel)
        except Exception as e2:  # noqa: BLE001 - closing it failed too: its frames if that close carried them
            raw2 = getattr(e2, "segment", None)
            try:
                if raw2 is not None:
                    self._deliver(raw2, channel)
            except Exception:  # noqa: BLE001
                raw2 = None
            self.on_event(f"{channel.label}: closing the open transmission failed after a processing error "
                          f"({type(e2).__name__}: {e2}): " + ("kept as heard" if raw2 is not None else "dropped"))
        try:
            new = self._make_slot(k)
            if not self.errors.faulted:  # faulted: the old state may be what raises, none of it kept (Health says so)
                self._carry(sq, new)
            self._set_slot(k, new)
        except Exception as e3:  # noqa: BLE001
            self.errors.hit(e3, "squelch not made again")

    def _slots(self) -> list[tuple[Channel, object]]:
        """(channel, squelch) of each frequency this receiver hears (radio/am.py: several)."""
        return [(self.channel, self.squelch)]

    def _make_slot(self, k: int):
        return self.new_squelch()

    def _set_slot(self, k: int, sq) -> None:
        self.squelch = sq

    def _carry(self, old, new) -> None:
        """What a squelch made again after an error keeps of the old one: its hiss reference and how far it has learned
        (else it learns again from whatever is on the air: a carrier taken for the hiss, the channel deaf), a held
        carrier's watch (#1057: its pre-hold reference) and a background carrier's floor. Only a sane reference."""
        if not _sane(getattr(old, "hiss", 0.0)):
            return
        for name in CARRY:
            setattr(new, name, getattr(old, name))
        held = getattr(old, "_carrier", None)
        if held is not None and _sane(getattr(held, "hiss", 0.0)):
            new._carrier = held

    def _safely(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - _run's own processing (the flush at the audio's end): never ends it
            self._processing_error(e)

    def _pl_job(self, fn: Callable[[], None]) -> None:
        """A hold's log line, in order, on one worker (the CTCSS estimate is a few ms of FFT, never on the reader)."""
        if self._pl_pool is None:
            from concurrent.futures import ThreadPoolExecutor
            self._pl_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hold-pl")

        def run() -> None:
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - a diagnostic: said, never lost silently
                self.on_event(f"{self.channel.label}: hold log line failed: {type(e).__name__}: {e}")
        self._pl_pool.submit(run)

    def _hold_say(self, msg: str, audio: np.ndarray | None) -> None:
        self._hold_pl = safe_pl_tag(audio)
        self.on_event(f"{msg}; {self._hold_pl}; watching it for tones or speech")

    def _watch_open(self) -> None:
        """Log once when the squelch has been open continuously for STUCK_S (#116), and once when it
        closes after that, with what held it: enough to tell a long page from a squelch held by noise. And a line
        for each steady hold (NoiseSquelch._steady): what it was and whether anything of it was kept."""
        sq = self.squelch
        st = getattr(sq, "steady", None)
        if st is not None and st is not self._steady_seen:
            self._steady_seen = st
            held_s, q, content, kept, capped = st
            audio, sq.steady_audio = getattr(sq, "steady_audio", None), None
            msg = (f"{self.channel.label}: "
                   + (f"nothing heard for 30 s on the carrier ({q:.1f} dB): the recording ends at its last "
                      "sound" if content else
                      f"carrier with no tones or speech cut at {held_s:.0f} s ({q:.1f} dB): "
                      + ("kept as a recording" if kept else
                         f"not kept (one such recording per {CARRIER_ROW_S / 60:.0f} min)" if capped else
                         "dropped, not a transmission")))
            self._pl_job(lambda: self._hold_say(msg, audio))
        gone = getattr(sq, "carrier_gone", None)
        if gone is not None and gone is not self._gone_seen:
            self._gone_seen = gone
            self._pl_job(lambda: self.on_event(f"{self.channel.label}: the held carrier went after "
                                               f"{_mmss(round(gone[0]))}; {self._hold_pl}"))
        n = getattr(sq, "carrier_opens", 0)
        if n != self._carrier_opens_seen:
            if n > self._carrier_opens_seen:
                self._pl_job(lambda: self.on_event(f"{self.channel.label}: tones or speech on the held carrier: recording"))
            self._carrier_opens_seen = n
        since = sq.busy_since
        if since is None:
            if self._stuck is not None:
                self.on_event(f"{self.channel.label}: squelch closed after {_mmss(self.clock() - self._stuck)} open")
                self._stuck = None
            return
        if self._stuck != since and self.clock() - since >= STUCK_S:
            self._stuck = since
            self.on_event(f"{self.channel.label}: squelch open {_mmss(self.clock() - since)} continuously (stuck?): "
                          f"{squelch_levels(sq)}")

    def _deliver(self, seg: Segment | None, channel: Channel | None = None) -> None:
        if seg is None:
            return
        self.last_heard = seg.end
        if self.segments is not None:   # its channel's worker (module doc): the reader goes straight back to the pipe
            self.segments.put(channel or self.channel, seg, self._stop.is_set)
            return
        try:
            self.on_segment(channel or self.channel, finish(seg))
        except Exception as e:
            self.on_event(f"segment handler error: {type(e).__name__}: {e}")
