"""Resource caps of /api/v1 (#619, docs/mobile-api.md section 8): all in memory, no thread of its own and no database,
so v1 load cannot starve the console on the hub's one small task (#446).

- a token bucket per principal: reads 10/s burst 30, writes 2/s burst 10 (the design); a request with no principal
  is limited per client address first, then by one shared bucket (so a spoofed address does not buy more, and one
  flooder cannot drain the shared bucket: it is only taken once its own address passes). `meta` has a shared bucket
  of its own, so a flood of bad-token requests cannot starve an app's launch. Address buckets live apart from the
  device buckets, so a flood of made-up addresses never evicts a device's;
- the sign-in (#558) has its own: a station house shares one address and its phones open the app at once, so an
  address (an IPv6 one by its /64) gets 120 at once and 2 a second. A POST carrying a token the hub issued counts
  against that device alone (10 a minute), whatever else comes from its address, and so does a genuine access token
  that has expired. The sign-in's POSTs also have a small pool of slots of their own, and wait briefly for one; how
  many of their bodies are being read at once is capped too, per address and in all (a read holds a thread);
- `meta` is what every phone asks for as it opens, so it counts an address the same generous way;
- a cap on v1's concurrent requests, and on its open streams, apart from the console's. A signed-in request that finds
  every slot taken waits up to WAIT_S for one before the 503 (every phone reads at once after a change); at most
  MAX_WAITING wait, so a flood cannot pile up threads, and a request with no sign-in never waits;
- at most 2 concurrent streams per device.

The address is Cf-Connecting-Ip, which is only trustworthy when the origin is reachable only through Cloudflare (the
hub's tunnel); anywhere else a client can pick it, and only the shared buckets hold. Without Cloudflare in front, a
client that rotates the header can starve `meta` and the anonymous bucket, and one flooder with no header shares the
tunnel's single address bucket with every other such caller."""
from __future__ import annotations

import ipaddress
import math
import threading
import time
from typing import Callable

from .switches import DEFAULT_MAX_REQUESTS, DEFAULT_MAX_STREAMS

READ_RATE, READ_BURST = 10.0, 30.0
WRITE_RATE, WRITE_BURST = 2.0, 10.0
ANON_RATE, ANON_BURST = 5.0, 15.0            # one client address with no principal
ALL_ANON_RATE, ALL_ANON_BURST = 50.0, 100.0  # every such client together
STREAMS_PER_DEVICE = 2
DOWNLOADS_PER_DEVICE, DOWNLOADS = 4, 64       # clip downloads being sent at once (#564): a thread and a file each
DOCUMENTS_PER_DEVICE, DOCUMENTS = 4, 16       # site documents being sent: a share of their own, never the recordings'
OUTLINES_PER_DEVICE, OUTLINES = 2, 16          # the whole area's map outlines being sent (#1709)
STORE_READS = 3                               # clips being fetched from the store at once, each holding a request slot;
                                              # the next is told 503 at once: a slow store can't take all 8
DOCUMENT_READS = 2                            # ... and site documents' files, counted apart: a plan never takes a clip's
META_RATE, META_BURST = 50.0, 600.0           # `meta`, from every address together
SIGNIN_RATE, SIGNIN_BURST = 50.0, 600.0       # anonymous sign-in requests, every address together: their own
SIGNIN_ADDR_RATE, SIGNIN_ADDR_BURST = 2.0, 120.0          # ... one address's (IPv6: one /64)
SIGNIN_DEVICE_RATE, SIGNIN_DEVICE_BURST = 10 / 60, 10.0   # ... one device's, once its token is known
READS_PER_NETWORK, READS_TOTAL = 80, 200                  # sign-in POST bodies being read at once
SIGNIN_SLOTS, SIGNIN_WAIT_S = 4, 2.0                      # sign-in POSTs at once, and how long one waits for a slot
# looking places up (#1257): a search carries no history, so it has only a rate; a place's size-up does, so each person
# (every device of theirs together) has so many different places in 10 minutes and in a day
SEARCH_RATE, SEARCH_BURST = 4.0, 20.0
PLACES_SHORT, SHORT_S = 30, 600.0
PLACES_DAY, DAY_S = 150, 86400.0
DEVICE_BODIES, DEVICE_BODIES_TOTAL = 2, 200               # signed-in PUT bodies being read at once: per device, in all
# An alert goes out and every phone opens the app in the same second or two, each asking four or five things at once
# (tools/mobile_burst.py): the waiting line holds all of that. Each waiter is a thread its connection already has.
WAIT_S = 2.0                                  # a signed-in request waits this long for one of the request slots
MAX_WAITING = 512                             # ... and at most this many at once (100 phones, five reads each)
MAX_KEYS = 4096                               # buckets kept (devices, and addresses, each): the memory bound
IDLE_FULL_S = 60                              # a bucket idle this long is full again: nothing is lost by dropping it


class Bucket:
    __slots__ = ("tokens", "at")

    def __init__(self, burst: float, now: float):
        self.tokens, self.at = burst, now


def network(peer: str) -> str:
    """The address a sign-in's limit counts: an IPv6 one by its /64 (one line holds a whole one)."""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer or "-"
    if ip.version == 4:
        return peer
    return str(ip.ipv4_mapped or ipaddress.ip_network((ip.packed, 64), strict=False))


class Limits:
    def __init__(self, max_requests: int = DEFAULT_MAX_REQUESTS, max_streams: int = DEFAULT_MAX_STREAMS,
                 clock: Callable[[], float] = time.monotonic):
        self.max_requests, self.max_streams, self.clock = max_requests, max_streams, clock
        self._lock = threading.Lock()
        self._devices: dict[str, Bucket] = {}
        self._ips: dict[str, Bucket] = {}
        self._signin_ips: dict[str, Bucket] = {}
        self._meta_ips: dict[str, Bucket] = {}
        self._reads: dict[str, int] = {}
        self._bodies: dict[str, int] = {}
        self._signin_slots = threading.BoundedSemaphore(SIGNIN_SLOTS)
        self._shared = {"anon": Bucket(ALL_ANON_BURST, clock()), "meta": Bucket(META_BURST, clock()),
                        "signin": Bucket(SIGNIN_BURST, clock())}
        self._busy = 0
        self._slot = threading.Condition(self._lock)     # a request left: one waiter may go on
        self._waiting = 0
        self._streams: dict[str, int] = {}
        self._downloads: dict[str, int] = {}
        self._documents: dict[str, int] = {}
        self._outlines: dict[str, int] = {}
        self._store_reads = threading.BoundedSemaphore(STORE_READS)
        self._document_reads = threading.BoundedSemaphore(DOCUMENT_READS)

    def _take(self, buckets: dict, key: str, rate: float, burst: float, now: float) -> int:
        """0: taken. Else the seconds until a token is back. Caller holds the lock."""
        b = buckets.get(key)
        if b is None:
            if len(buckets) >= MAX_KEYS:
                self._evict(buckets, now)
            b = buckets[key] = Bucket(burst, now)
        b.tokens = min(burst, b.tokens + (now - b.at) * rate)
        b.at = now
        if b.tokens >= 1.0:
            b.tokens -= 1.0
            return 0
        return max(1, math.ceil((1.0 - b.tokens) / rate))

    @staticmethod
    def _evict(buckets: dict, now: float) -> None:
        """Full: drop the buckets idle long enough to be full again (they lose nothing); else the oldest quarter."""
        idle = [k for k, b in buckets.items() if now - b.at > IDLE_FULL_S]
        if not idle:
            idle = sorted(buckets, key=lambda k: buckets[k].at)[:MAX_KEYS // 4]
        for k in idle:
            del buckets[k]

    def signin(self, device: str, peer: str) -> int:
        """A sign-in request: 0, or the Retry-After seconds. device: the one whose token it carries ("": none known)."""
        now = self.clock()
        with self._lock:
            if device:
                return self._take(self._devices, f"s:{device}", SIGNIN_DEVICE_RATE, SIGNIN_DEVICE_BURST, now)
            wait = self._take(self._signin_ips, network(peer), SIGNIN_ADDR_RATE, SIGNIN_ADDR_BURST, now)
            return wait or self._take(self._shared, "signin", SIGNIN_RATE, SIGNIN_BURST, now)

    def start_read(self, peer: str) -> int:
        """A sign-in POST's body is about to be read: 0 (end_read when it is done), else the status to answer at once,
        429 (its address has its share of reads going) or 503 (the hub has)."""
        key = network(peer)
        with self._lock:
            n = self._reads.get(key, 0)
            if n >= READS_PER_NETWORK:
                return 429
            if sum(self._reads.values()) >= READS_TOTAL:
                return 503
            self._reads[key] = n + 1
            return 0

    def end_read(self, peer: str) -> None:
        key = network(peer)
        with self._lock:
            if self._reads.get(key, 0) > 1:
                self._reads[key] -= 1
            else:
                self._reads.pop(key, None)

    def start_body(self, device: str) -> int:
        """A signed-in PUT's body is about to be read: 0 (end_body when it is done), else 429 (this device has its share
        going) or 503 (all devices have). Counted apart from the sign-in's reads, so neither holds up the other, and by
        device, so the phones of one network share nothing here."""
        with self._lock:
            n = self._bodies.get(device, 0)
            if n >= DEVICE_BODIES:
                return 429
            if sum(self._bodies.values()) >= DEVICE_BODIES_TOTAL:
                return 503
            self._bodies[device] = n + 1
            return 0

    def end_body(self, device: str) -> None:
        with self._lock:
            if self._bodies.get(device, 0) > 1:
                self._bodies[device] -= 1
            else:
                self._bodies.pop(device, None)

    def enter_signin(self) -> bool:
        """A sign-in POST (its body already read) takes a slot, waiting up to SIGNIN_WAIT_S for one."""
        return self._signin_slots.acquire(timeout=SIGNIN_WAIT_S)

    def leave_signin(self) -> None:
        self._signin_slots.release()

    def admit(self, device: str | None, write: bool, peer: str = "", public: bool = False, shared: str = "meta",
              expired: str = "") -> int:
        """0: go on. Else the Retry-After seconds (a 429). device: the device's key, None: unauthenticated.
        public: the route needs no token, so it has a shared bucket of its own: `meta` for meta (the app's launch),
        `signin` for the sign-in's public routes, so a flood on one never drains the other. expired: the device of a
        genuine access token past its time, counted against that device and not the address."""
        if public and shared == "signin":
            return self.signin("", peer)
        now = self.clock()
        with self._lock:
            if device:
                rate, burst = (WRITE_RATE, WRITE_BURST) if write else (READ_RATE, READ_BURST)
                return self._take(self._devices, f"{'w' if write else 'r'}:{device}", rate, burst, now)
            if expired:
                return self._take(self._devices, f"x:{expired}", READ_RATE, READ_BURST, now)
            if public:                                                                # meta: its own address first
                wait = self._take(self._meta_ips, network(peer), SIGNIN_ADDR_RATE, SIGNIN_ADDR_BURST, now)
                return wait or self._take(self._shared, "meta", META_RATE, META_BURST, now)
            wait = self._take(self._ips, peer or "-", ANON_RATE, ANON_BURST, now)     # its own address first
            return wait or self._take(self._shared, "anon", ALL_ANON_RATE, ALL_ANON_BURST, now)

    def enter(self, wait: bool = True) -> bool:
        """A request starts: False when v1 has its share of concurrent requests and none ends within WAIT_S (at once
        if not `wait`, or if MAX_WAITING already wait)."""
        with self._slot:
            if self._busy >= self.max_requests:
                if not wait or self._waiting >= MAX_WAITING:
                    return False
                self._waiting += 1
                try:
                    if not self._slot.wait_for(lambda: self._busy < self.max_requests, WAIT_S):
                        return False
                finally:
                    self._waiting -= 1
            self._busy += 1
            return True

    def leave(self) -> None:
        with self._slot:
            self._busy = max(0, self._busy - 1)
            self._slot.notify()

    def waiting(self) -> int:
        with self._lock:
            return self._waiting

    def open_stream(self, device: str) -> bool:
        """A stream opens for `device`: False at 2 for that device or at the global cap. close_stream when it ends."""
        with self._lock:
            if self._streams.get(device, 0) >= STREAMS_PER_DEVICE or sum(self._streams.values()) >= self.max_streams:
                return False
            self._streams[device] = self._streams.get(device, 0) + 1
            return True

    def close_stream(self, device: str) -> None:
        with self._lock:
            n = self._streams.get(device, 0) - 1
            if n > 0:
                self._streams[device] = n
            else:
                self._streams.pop(device, None)

    def streams(self) -> int:
        with self._lock:
            return sum(self._streams.values())

    def open_download(self, device: str) -> bool:
        """A clip download starts: apart from the request slots, so a slow phone holds none of those. close_download
        when its last byte is sent or the phone is gone."""
        with self._lock:
            if (self._downloads.get(device, 0) >= DOWNLOADS_PER_DEVICE
                    or sum(self._downloads.values()) >= DOWNLOADS):
                return False
            self._downloads[device] = self._downloads.get(device, 0) + 1
            return True

    def close_download(self, device: str) -> None:
        with self._lock:
            n = self._downloads.get(device, 0) - 1
            if n > 0:
                self._downloads[device] = n
            else:
                self._downloads.pop(device, None)

    def downloads(self) -> int:
        with self._lock:
            return sum(self._downloads.values())

    def open_outlines(self, device: str) -> bool:
        """The whole area's outlines start being sent (#1709): counted apart, so a background copy never holds up a
        document. close_outlines when the last byte is sent or the phone is gone."""
        with self._lock:
            if (self._outlines.get(device, 0) >= OUTLINES_PER_DEVICE or sum(self._outlines.values()) >= OUTLINES):
                return False
            self._outlines[device] = self._outlines.get(device, 0) + 1
            return True

    def close_outlines(self, device: str) -> None:
        with self._lock:
            n = self._outlines.get(device, 0) - 1
            if n > 0:
                self._outlines[device] = n
            else:
                self._outlines.pop(device, None)

    def open_document(self, device: str) -> bool:
        """A site document's file or page starts being sent: counted apart from the recordings, so slow ones never
        block those. close_document when its last byte is sent or the phone is gone."""
        with self._lock:
            if (self._documents.get(device, 0) >= DOCUMENTS_PER_DEVICE
                    or sum(self._documents.values()) >= DOCUMENTS):
                return False
            self._documents[device] = self._documents.get(device, 0) + 1
            return True

    def close_document(self, device: str) -> None:
        with self._lock:
            n = self._documents.get(device, 0) - 1
            if n > 0:
                self._documents[device] = n
            else:
                self._documents.pop(device, None)

    def documents(self) -> int:
        with self._lock:
            return sum(self._documents.values())

    def open_document_read(self) -> bool:
        """A site document is about to be fetched from the store: False, without waiting, when DOCUMENT_READS are
        already. close_document_read after."""
        return self._document_reads.acquire(blocking=False)

    def close_document_read(self) -> None:
        self._document_reads.release()

    def open_store_read(self) -> bool:
        """A clip is about to be fetched from the store: False, without waiting, when STORE_READS are already.
        close_store_read after."""
        return self._store_reads.acquire(blocking=False)

    def close_store_read(self) -> None:
        self._store_reads.release()


class Lookups:
    """The limits on looking places up, per person, in memory: opening a place again within a day is free."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._searches: dict[str, Bucket] = {}
        self._opened: dict[str, dict[str, list[float]]] = {}      # person -> place -> [counted at, recorded at]
        self._refused: dict[str, float] = {}                      # person -> when a refusal was last recorded

    def search(self, person: str) -> int:
        """0: search. Else the Retry-After seconds."""
        now = self.clock()
        with self._lock:
            b = self._searches.get(person)
            if b is None:
                b = self._searches[person] = Bucket(SEARCH_BURST, now)
            b.tokens, b.at = min(SEARCH_BURST, b.tokens + (now - b.at) * SEARCH_RATE), now
            if b.tokens >= 1.0:
                b.tokens -= 1.0
                return 0
            return max(1, math.ceil((1.0 - b.tokens) / SEARCH_RATE))

    def open(self, person: str, place: str) -> tuple[int, bool]:
        """(0 to answer, else the Retry-After seconds; True when this is one for the person's activity)."""
        now = self.clock()
        with self._lock:
            mine = self._opened.setdefault(person, {})
            for k in [k for k, (at, _) in mine.items() if now - at >= DAY_S]:
                del mine[k]
            got = mine.get(place)
            if got is not None:
                record = now - got[1] >= SHORT_S
                if record:
                    got[1] = now
                return 0, record
            recent = [at for at, _ in mine.values() if now - at < SHORT_S]
            wait = 0.0
            if len(recent) >= PLACES_SHORT:
                wait = SHORT_S - (now - min(recent))
            if len(mine) >= PLACES_DAY:
                wait = max(wait, DAY_S - (now - min(at for at, _ in mine.values())))
            if wait:
                record = now - self._refused.get(person, -SHORT_S) >= SHORT_S
                if record:
                    self._refused[person] = now
                return max(1, math.ceil(wait)), record
            mine[place] = [now, now]
            return 0, True
