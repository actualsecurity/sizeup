"""Live listening for the app (#564, docs/mobile-api.md section 5.1): a read with a lease. One long NDJSON answer sends
each transmission of the asked channels as the station streams it; `keep` renews the lease, `end` drops it. It is the
console's live lane (#986, sizeup/cloud/liveaudio.py): the same relay and ring, nothing stored, nothing written.

The listen's demand is kept apart from the consoles' (Want.phone): a channel only phones want ranks under every
console's at the station's cap on streams flowing (#1291; a station without "live_phone" is asked for one only while
there is room beside the consoles'). Those that can't stream now are named in `waiting` (Relay.waiting). A listen
holds no v1 request slot. It ends when its lease lapses, at once on `end` or a newer listen of the same phone, and
within seconds of a sign-out or deactivation.

With `listen_clips` (#1394) a channel that can't stream is not asked of the station, and a listen opened with
`recordings=true` also names the finished transmissions it was not sent whole live (listenclips.py)."""
from __future__ import annotations

import json
import re
import secrets
import threading
import time

from sizeup import sourcekeys
from sizeup.cloud import liveaudio

from . import audio, holdstats, listenclips, listenpage, missed, paging, talkers
from .errors import error
from .paging import BadRequest

LEASE_S, KEEP_EVERY_S = liveaudio.PHONE_LEASE_S, 4.0
PER_DEVICE, PER_PERSON, TOTAL = 1, 2, 60       # apart from the consoles' listeners (liveaudio.MAX_LISTENERS)
MAX_S = 4 * 3600.0
PAGES_SAID_S = 60.0                            # a page line that can't be made: logged at most this often
TREE_S = 2.0                                   # the channel tree (names, ours), built this often for every listen together
PIECE_BYTES = 64 * 1024                        # the most written at once: a backlog goes in pieces, each with its own time
QUIET_LINE_S = 5.0                             # an empty line when there is nothing to say
CHECK_S = 3.0                                  # who it is, asked this often while it is open
ALERTS_S = 2.0                                 # what sounds an alert, read this often for every listen together
WRITE_TIMEOUT_S = 10.0
MEMORY_PCT = 80.0                              # past it no new listen: none already open is dropped
MAX_CHANNELS, MAX_HAVE = 32, 16
HAVE = re.compile(r"([A-Za-z0-9][A-Za-z0-9:._ /-]{0,79})@([0-9]{1,9})")
CODECS = ("mulaw8k", "pcm16_8k")
SINCE = re.compile(r"[0-9]{1,10}(\.[0-9]{1,6})?")
NDJSON = "application/x-ndjson"
OPEN_CALLS = ("queued", "pending", "active")


def memory_pct() -> float | None:
    from sizeup.replicawatch import container_memory
    try:
        got = container_memory()
    except Exception:  # noqa: BLE001 - not known: nothing is refused
        return None
    return float(got["pct"]) if got and got.get("pct") is not None else None


def _line(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode() + b"\n"


def _piece(lines: list) -> int:
    """How many of the (channel, line)s go in one piece: whole lines, at most PIECE_BYTES (a longer line by itself)."""
    size = 0
    for n, (_, line) in enumerate(lines):
        size += len(line)
        if n and size > PIECE_BYTES:
            return n
    return len(lines)


class Listen:
    def __init__(self, lid: str, principal, asked: list, codec: str, have: dict):
        self.id, self.device, self.email, self.principal = lid, principal.device, principal.email, principal
        self.asked, self.codec, self.have = asked, codec, have
        self.channels: dict[str, dict] = {}    # the station's channel -> {key, name, first}: what may be heard now
        self.until = 0.0                       # the lease (time.monotonic)
        self.why = ""                          # the close line's reason, once someone else decided it
        self.clips = False                     # the listen_clips feature, as it opened
        self.sent: listenclips.Sent | None = None   # ... and, asked for recordings, what it has had
        self.named: dict[str, tuple] = {}      # sid -> (the talker's time, the unit) last said of it
        self.weighed: dict[str, tuple] = {}    # sid -> what its talker was last picked from: not again until it changes
        self.pages = listenpage.Pages()        # what it has been told of the pages going out
        self.holds = missed.Holds()            # ... and, asked for recordings, what was said to be coming (#1509)
        self.opened = 0.0                      # when (the hub's clock): nothing keyed before it is held for


class Listens:
    """The open listens of one hub, in memory."""

    def __init__(self, memory=memory_pct, mono=time.monotonic, clock=time.time):
        self.memory, self.mono, self.clock = memory, mono, clock
        self.fresh = listenclips.Fresh(mono, clock)
        self._lock = threading.Lock()
        self._open: dict[str, Listen] = {}
        self._alerts: tuple[float, list] = (-1e9, [])
        self._reading = threading.Lock()       # held while the alerts are read
        self._tree: tuple[float, dict] = (-1e9, {})
        self._building = threading.Lock()      # held while the channel tree is built
        self._swept = -1e9
        self.tally = holdstats.Tally()         # how the holds end, once per transmission for all the listens (#1509)
        self.linger_s = holdstats.SETTLE_S + 1.0    # ... written this long after the last listen left (no sweep then)
        self._linger: threading.Timer | None = None
        self._log = lambda m: None
        self.pages_failed = -1e9               # when a page line that couldn't be made was last logged

    def sweep(self, relay, log=lambda m: None) -> None:
        """The relay's housekeeping (streams that went quiet end), at most once a second for all the listens together."""
        with self._lock:
            now = self.mono()
            if now - self._swept < 1.0:
                return
            self._swept = now
        relay.sweep()
        self._log = log
        self._count_holds(now)

    def _count_holds(self, now: float, last: bool = False) -> None:
        try:
            self.tally.tick(now, self._log, last)
        except Exception as e:  # noqa: BLE001 - a count, never in a listen's way
            self._log(f"api v1: listen holds not counted: {type(e).__name__}")

    def _idle(self) -> None:
        """Nobody has listened for linger_s: what the count holds is written."""
        with self._lock:
            if self._open:
                return
        self._count_holds(self.mono(), last=True)

    def flush(self) -> None:
        """The hub is closing (web/server.py drain): the process goes before a timer or a sweep would write it."""
        self._count_holds(self.mono(), last=True)

    def count(self) -> int:
        with self._lock:
            return len(self._open)

    # -- what may be heard --------------------------------------------------------------------------------------------
    def _channel_tree(self, cad, principal) -> dict:
        """{key: its row} for a signed-in person (the same tree for each of them): only names and whose it is are taken
        from here. What may be heard is asked afresh every time."""
        with self._building:
            at, tree = self._tree
            if self.mono() - at >= TREE_S:
                with sourcekeys.request_context(principal):
                    tree = {s["key"]: s for s in cad.comms_sources(None)["sources"]}
                self._tree = (self.mono(), tree)
            return tree

    def _watch(self, cad) -> None:
        """From now each row written is handed to Fresh, and the listens' waits are woken: its recording is named at
        once, not at the next read."""
        comms = getattr(cad, "comms", None)
        if comms is None:
            return

        def written(row: dict) -> None:
            relay = cad.live_relay
            if self.fresh.add(cad, row) and relay is not None:
                with relay.cond:
                    relay.cond.notify_all()
        comms.on_row = written

    def _heard(self, cad, listen: Listen) -> dict:
        """The asked channels this person may hear now, as the channel list has them and the console's live rule."""
        relay = cad.live_relay
        tree = self._channel_tree(cad, listen.principal)
        with sourcekeys.request_context(listen.principal):
            context_ok = sourcekeys.may_see_context()
        rules = audio.Heard(cad)
        out = {}
        for key in listen.asked:
            row, channel = tree.get(key), liveaudio.channel_of_source(key)
            if (row is None or not channel or not rules.may(key)
                    or (relay is not None and not relay.want.hears(channel, context_ok, listen.principal))):
                continue
            out[channel] = {"key": key, "name": row["name"],
                            "first": bool(row["ours"]) and (row["service"] or "") in ("fire", "ems")}
        return out

    @staticmethod
    def _available(cad) -> bool:
        relay = cad.live_relay
        return relay is not None and bool(cad.station_here()) and bool(relay.station_live())

    @staticmethod
    def _want(cad, listen: Listen) -> None:
        relay = cad.live_relay
        if relay is None:
            return
        channels = listen.channels
        if listen.clips:                       # (#1394) one that can't stream takes none of the station's room
            how = audio.Hearing(cad)
            channels = {c: v for c, v in channels.items() if how.of(c)[0] not in audio.NOT_LIVE}
        relay.want.phone(listen.id, channels, [c for c, v in channels.items() if v["first"]], LEASE_S)

    @staticmethod
    def _drop(cad, listen: Listen) -> None:
        if cad.live_relay is not None:
            cad.live_relay.want.phone_end(listen.id)

    @staticmethod
    def _wake(cad) -> None:
        if cad.live_relay is not None:
            with cad.live_relay.cond:
                cad.live_relay.cond.notify_all()

    # -- the three requests -------------------------------------------------------------------------------------------
    def open(self, reads, cad, query: dict, principal, alive, features: dict, method: str) -> tuple:
        asked = list(dict.fromkeys(query.get("channel") or []))
        codec = paging.one(query, "codec") or CODECS[0]
        have = [HAVE.fullmatch(h) for h in query.get("have") or []]
        if not asked or len(asked) > MAX_CHANNELS or len(query.get("priority") or []) > MAX_CHANNELS:
            raise BadRequest("bad_request", f"channel: 1 to {MAX_CHANNELS}")
        if codec not in CODECS or len(have) > MAX_HAVE or not all(have):
            raise BadRequest("bad_request", "codec or have")
        clips = features.get("listen_clips") is True
        recordings, since = paging.one(query, "recordings") if clips else None, None
        if recordings not in (None, "", "true", "false"):
            raise BadRequest("bad_request", "recordings: true or false")
        if recordings == "true" and (since := paging.one(query, "since")) and not SINCE.fullmatch(since):
            raise BadRequest("bad_request", "since: unix seconds")
        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        if method == "HEAD":                                       # opens nothing
            return 200, b"", NDJSON, headers
        listen = Listen(secrets.token_hex(16), principal, asked, codec, {m[1]: int(m[2]) for m in have})
        listen.clips = clips
        listen.opened = self.clock()
        if recordings == "true":
            now = self.clock()
            listen.sent = listenclips.Sent(max(float(since), now - listenclips.FRESH_S) if since else now)
        listen.channels = self._heard(cad, listen)
        if not listen.channels:
            return error(404, "no_channel", "no such channel")
        if listen.sent is not None:
            self._watch(cad)
        listen.until = self.mono() + LEASE_S
        with self._lock:
            old = [x for x in self._open.values() if x.device == listen.device]
            others = [x for x in self._open.values() if x.device != listen.device]
            if sum(x.email == listen.email for x in others) >= PER_PERSON or len(others) >= TOTAL:
                return error(429, "too_many_streams", "too many live listeners", 5)
            if not old and (pct := self.memory()) is not None and pct > MEMORY_PCT:
                return error(503, "busy", "the hub is busy: try again", 10)
            for x in old[:len(old) - PER_DEVICE + 1]:
                x.why = "superseded"
                del self._open[x.id]
            self._open[listen.id] = listen
            if self._linger is not None:
                self._linger.cancel()
                self._linger = None
        self._want(cad, listen)                     # (the new demand before the old goes: the station sees no gap)
        for x in old:
            self._drop(cad, x)
        self._wake(cad)
        seen = {(k, i) for k, i, _ in self._sounding(reads, principal, features, wait=True)}
        refused = [k for k in asked if k not in {v["key"] for v in listen.channels.values()}]
        return 200, Body(self, reads, cad, listen, alive, features, refused, seen), NDJSON, headers

    def _mine(self, lid: str, principal) -> Listen | None:
        with self._lock:
            x = self._open.get(lid)
        return x if x is not None and x.device == principal.device else None

    def keep(self, cad, lid: str, principal) -> tuple:
        listen = self._mine(lid, principal)
        if listen is None or listen.why or self.mono() > listen.until:
            return error(404, "listen_ended", "this listen is over: open a new one")
        listen.channels = self._heard(cad, listen)          # (one whose Record was turned off has gone)
        listen.until = self.mono() + LEASE_S
        self._want(cad, listen)
        self._wake(cad)
        return 200, {"listen_id": lid, "lease_s": LEASE_S, "keep_every_s": KEEP_EVERY_S,
                     "live_available": self._available(cad), "channels": [v["key"] for v in listen.channels.values()]}

    def end(self, cad, lid: str, principal) -> tuple:
        listen = self._mine(lid, principal)
        if listen is not None:
            listen.why = "ended"
            self.gone(listen)
            self._drop(cad, listen)
            self._wake(cad)
        return 200, {"ended": True}                 # (another's and an unknown one look the same)

    def gone(self, listen: Listen) -> None:
        with self._lock:
            self._open.pop(listen.id, None)
            if self._open or not self.tally.waiting():
                return
            if self._linger is not None:
                self._linger.cancel()
            self._linger = threading.Timer(self.linger_s, self._idle)
            self._linger.daemon = True
            self._linger.start()

    # -- what sounds an alert -----------------------------------------------------------------------------------------
    def _sounding(self, reads, principal, features: dict, wait: bool = False) -> list:
        """[(kind, id, at)]: the open calls, the emergencies standing and the incoming pages, read at most every
        ALERTS_S for all the listens together. A part that can't be read is left out. Only a finished read is ever
        answered: while another listen is reading, `wait` waits for it (what a new listen takes as already known), else
        nothing is said this time."""
        if not self._reading.acquire(blocking=wait):
            return []
        try:
            at, known = self._alerts
            if self.mono() - at < ALERTS_S:
                return known
            out = []
            for part in (
                    lambda: [("dispatch", s["id"], s["created_at"]) for _, s in reads.incidents_all()
                             if s["status"] in OPEN_CALLS],
                    lambda: [("alarm", a["id"], a["at"]) for a in reads.alarms_all()
                             if a["state"] == "open" and not a["quiet"]],
                    lambda: [("incoming_page", p["id"], p["at"])
                             for p in reads.incoming_pages().listing(principal.email)["items"] if p["status"] == "open"]
                    if features.get("incoming_page") and reads.incoming_pages() is not None else []):
                try:
                    out += part()
                except Exception as e:  # noqa: BLE001 - the radio goes on; the push still sounds
                    reads.log(f"api v1: listen alerts not read: {type(e).__name__}")
            self._alerts = (self.mono(), out)
            return out
        finally:
            self._reading.release()


def _not_coming(hold) -> tuple:
    """Sent whatever the channel's switches say by now: it names nothing."""
    return (None, _line({"type": "not_coming", "ref": hold.ref}))


class Body:
    """The listen's answer (web/server.py sends it in pieces to the end of the connection, outside v1's request slots
    and the deploy's drain)."""
    write_timeout = WRITE_TIMEOUT_S
    length = None
    deadline = None

    def __init__(self, listens: Listens, reads, cad, listen: Listen, alive, features, refused: list, seen: set):
        self.listens, self.reads, self.cad, self.listen = listens, reads, cad, listen
        self.alive, self.features, self.refused, self.seen = alive or (lambda: True), features, refused, seen
        self.stop = lambda: False              # the server's: a deploy is draining

    def _keys(self, channels) -> list:
        return [v["key"] for c, v in self.listen.channels.items() if c in channels]

    def _status(self) -> tuple[bool, list]:
        relay = self.cad.live_relay
        waiting = relay.waiting(self.listen.channels) if relay is not None else []
        return self.listens._available(self.cad), self._keys(set(waiting))

    def _closing(self, began: float) -> str:
        """The reason to close now, else ""."""
        listen, mono = self.listen, self.listens.mono()
        if listen.why:
            return listen.why
        if self.stop():
            return "handover"
        if mono > listen.until:
            return "lapsed"
        return "expired" if mono - began > MAX_S else ""

    def _close_line(self, why: str) -> bytes:
        if why == "revoked":
            self.listens._drop(self.cad, self.listen)
        return _line({"type": "close", "reason": why})

    def _recorded(self, channel: str) -> bool:
        try:
            return bool(self.cad.live_relay.want.record_ok(liveaudio.record_key(channel)))
        except Exception:  # noqa: BLE001 - a switch that can't be read is off
            return False

    def _send(self, out: list, began: float):
        """The (channel or None, line)s in pieces. A client may take a while over each, so before every further piece the
        listen is looked at again (ended, replaced, lapsed, the hub closing, signed out or access withdrawn) and before
        every piece each channel's Record switch and the listen's channels: after a stop only the closing line is sent."""
        first = True
        while out:
            if not first:
                why = self._closing(began)
                if not why and not self.alive():
                    why = self.listen.why = "revoked"
                if why:
                    yield self._close_line(why)
                    return True
            heard = {c: c in self.listen.channels and self._recorded(c) for c in {c for c, _ in out} if c is not None}
            out = [x for x in out if x[0] is None or heard[x[0]]]
            if out:
                n = _piece(out)
                yield b"".join(line for _, line in out[:n])
                out, first = out[n:], False
        return False

    def __iter__(self):
        listen, relay, mono = self.listen, self.cad.live_relay, self.listens.mono
        began = wrote = checked = looked = mono()
        status = self._status()
        # a transmission over before the listen is not replayed (unless `have` asks); one ending from here on is sent
        marks = relay.over(listen.have) if relay is not None else {}
        yield _line({"type": "listen", "listen_id": listen.id, "lease_s": LEASE_S, "keep_every_s": KEEP_EVERY_S,
                     "live_available": status[0], "channels": [v["key"] for v in listen.channels.values()],
                     "refused": self.refused, "waiting": status[1], "server_time": time.time()})
        told, opening, first = set(), True, True
        named, seen = -1e9, 0                                 # when the fresh rows were last looked at, and what of them
        fresh = self.listens.fresh
        look = False                                          # something was just said to be coming: look for it
        while True:
            why = self._closing(began)
            if not why and mono() - checked >= CHECK_S:
                checked = mono()
                if not self.alive():
                    why = listen.why = "revoked"
            if why:
                yield self._close_line(why)
                return
            out = []
            if not first and mono() - looked >= 1.0:
                looked = mono()
                now = self._status()
                if now != status:
                    status = now
                    out.append((None, _line({"type": "status", "live_available": now[0], "waiting": now[1]})))
                for kind, ident, at in self.listens._sounding(self.reads, listen.principal, self.features):
                    if (kind, ident) not in self.seen:
                        self.seen.add((kind, ident))
                        out.append((None, _line({"type": "alert", "kind": kind, "id": ident, "at": at})))
            first = False
            out += self._pages()
            rows = None                        # (#1394) read before the streams are followed: a row's stream is older
            new = listen.sent is not None and (look or fresh.news != seen)      # a row just written, or one awaited
            look = False
            if listen.sent is not None and (new or mono() - named >= listenclips.LOOK_S):
                named, seen = mono(), fresh.news
                rows = self.listens.fresh.rows(self.cad, self.reads.log)
            if relay is None:
                if rows:
                    out += self._recordings(relay, rows)
                if not out:
                    time.sleep(1.0)
            else:
                self.listens.sweep(relay, self.reads.log)
                channels = listen.channels
                with relay.cond:
                    events = self._follow(relay, channels, marks, told)
                    if not events and not out and not opening and not new and (listen.sent is None or fresh.news == seen):
                        # (rows to decide: what lands during a wait is followed first, else it would be named and sent)
                        relay.cond.wait(self._wait())
                        if rows:
                            events = self._follow(relay, channels, marks, told)
                    on_air = [(s.sid, s.channel, s.start, s.until) for s in relay.streams.values()] \
                        if events or listen.holds.open() else []
                    coming = self._missed(events, on_air)
                    recorded = self._recordings(relay, rows) if rows is not None else []
                    lapsed = listen.holds.lapsed(channels, on_air or [(s.sid, s.channel, s.start, s.until)
                                                                      for s in relay.streams.values()],
                                                 self.listens.clock()) if listen.holds.open() else []
                opening, look = False, bool(coming)
                out += self._lines(events, channels, on_air, coming) + recorded
                for h in lapsed:
                    self._ended(h, h.how)
                    out.append(_not_coming(h))
            if out:
                wrote = mono()
                if (yield from self._send(out, began)):
                    return
            elif mono() - wrote >= QUIET_LINE_S:
                wrote = mono()
                yield b"\n"

    def _pages(self) -> list:
        """The `page` lines due now (listenpage.py): from the hub's memory, so asked on every turn of the loop. They
        are words on a screen: whatever goes wrong making them, the sound goes on."""
        try:
            state, told = getattr(self.cad, "paging", None), self.listen.pages
            pages = state() if state is not None else []
            if not pages and not told.told:
                return []
            mine = self.listen.channels
            channels = {c: mine[c] for c in told.channels(pages) if c in mine and self._recorded(c)}
            return [(channel, _line(line)) for channel, line in told.due(pages, channels)]
        except Exception as e:  # noqa: BLE001
            if self.listens.mono() - self.listens.pages_failed >= PAGES_SAID_S:
                self.listens.pages_failed = self.listens.mono()
                self.reads.log(f"api v1: listen page not said: {type(e).__name__}")
            return []

    def _follow(self, relay, channels: dict, marks: dict, told: set) -> list:
        """(relay.cond held) The streams' news for this listen, noted as air time it now has (#1394)."""
        events = relay.follow(channels, marks, told, self.listen.have)
        if self.listen.sent is not None:
            for sid, st, due, chunks, _ in events:
                if st is not None:
                    self.listen.sent.follow(st, len(chunks), self.listen.have.get(sid, 0) if due else 0)
        return events

    def _ended(self, hold, how: str) -> None:
        """For the count (holdstats.py): this listen's hold is over, `how`."""
        hold.how = how
        self.listens.tally.put("end", hold.channel, hold.at, how, max(0.0, self.listens.clock() - hold.keyed))

    def _wait(self) -> float:
        """A second, or less when something said to be coming runs out of time sooner."""
        due = self.listen.holds.next_deadline()
        return 1.0 if due is None else min(1.0, max(0.01, due - self.listens.clock()))

    def _missed(self, events: list, on_air: list) -> dict:
        """(relay.cond held, #1509) sid -> what is now said to be coming before that stream, as it is first sent."""
        sent, history = self.listen.sent, getattr(self.cad, "live_talkers", None)
        out: dict = {}
        if sent is None or history is None:
            return out
        skew = getattr(self.cad, "station_skew", None)
        for sid, st, due, _, _ in events:
            if not due or st is None:
                continue
            heard = history(st.channel)
            if heard:
                known = on_air + [(s, v.channel, v.start, v.until) for s, v in sent.spans.items()]
                # (keyed before it opened: the phone may have had it live on the listen before)
                after = max(sent.after, self.listen.opened)
                if got := self.listen.holds.judge(sid, st, heard[0], known, self.listens.clock(), after,
                                                  float(skew()) if skew is not None else 0.0):
                    out[sid] = got
                    for h in got:
                        self.listens.tally.put("held", h.channel, h.at)
            parts = st.channel.split(":")
            if parts[0] == "p25" and parts[1] in missed.HOLD_S:
                self.listens.tally.put("stream", parts[1], sid, sid in out)
        return out

    def _talker(self, sid: str, st, ended: bool, heard: tuple, on_air: list) -> bytes | None:
        """The `talker` line due for a stream: who is on it, once known, and again when that changes. heard: its
        channel's (RemoteLive.heard)."""
        if not st.start:
            return None
        entries, times = heard
        others = [(start, until) for other, channel, start, until in on_air if other != sid and channel == st.channel]
        now = (ended, talkers.mark(times, st.channel, st.until),
               tuple((start, talkers.mark(times, st.channel, until)) for start, until in others))
        had = self.listen.weighed.get(sid)
        if had and had[0] is entries and had[1] == now:
            return None
        self.listen.weighed[sid] = (entries, now)
        e = talkers.pick(entries, st.channel, st.start, st.until, ended, others)
        had = self.listen.named.get(sid)
        if e is None or not e.get("radio_id") or (had and e["talk_since"] <= had[0]):
            return None
        unit = talkers.of_talker(getattr(self.cad, "radios", None), st.channel, e)
        if not unit or (had and unit == had[1]):
            return None
        self.listen.named[sid] = (e["talk_since"], unit)
        return _line({"type": "talker", "sid": sid, "unit": unit, "at": round(float(e["talk_since"]), 3)})

    def _lines(self, events: list, channels: dict, on_air: list, coming: dict) -> list:
        out = []
        history = getattr(self.cad, "live_talkers", None)          # (in memory: the station's posts, kept a while)
        if events:
            sids = {a[0] for a in on_air}
            for kept in (self.listen.named, self.listen.weighed):
                for sid in [s for s in kept if s not in sids]:
                    del kept[sid]
            self.listen.holds.forget(sids)
        for sid, st, due, chunks, end in events:
            channel = None if st is None else st.channel          # None: a stream that is gone (its closing line only)
            if due:
                out.append((channel, _line({"type": "stream", "sid": sid, "channel": channels[st.channel]["key"],
                                            "name": channels[st.channel]["name"], "at": round(st.start, 3),
                                            "emergency": st.emergency, "provisional": st.provisional,
                                            **({"quiet_s": st.quiet_s} if st.quiet_s else {})})))
            heard = history(st.channel) if st is not None and history is not None else None
            if heard and (line := self._talker(sid, st, end is not None, heard, on_air)):
                out.append((channel, line))
            for h in coming.get(sid, ()):                     # ... before the first sound of the one that follows
                out.append((channel, _line({"type": "coming", "ref": h.ref, "channel": channels[h.channel]["key"],
                                            "at": round(h.at, 3),
                                            "hold_s": missed.HOLD_S[h.channel.split(":")[1]]})))
            head = b'{"type":"audio","sid":' + json.dumps(sid).encode() + b","
            for ln in chunks:                 # the ring's own line, named: nothing is decoded or copied twice
                if self.listen.codec == "mulaw8k":
                    ln = liveaudio.to_mulaw(ln)
                out.append((channel, head + ln[1:]))
            if end is not None:
                out.append((channel, _line({"type": "end", "sid": sid, "outcome": end["outcome"], "clips": end["clips"]})))
        return out

    def _recordings(self, relay, rows: list) -> list:
        """(#1394) The `recording` lines due now among the fresh rows."""
        listen, sent, cad = self.listen, self.listen.sent, self.cad
        skew = getattr(cad, "station_skew", None)

        def sending(sid: str) -> bool:
            st = relay.streams.get(sid) if relay is not None else None
            return st is not None and st.end is None and not st.closed

        sent.prune(self.listens.clock(), float(skew()) if skew is not None else 0.0, sending)
        channels = {v["key"]: (c, v["name"]) for c, v in listen.channels.items()}
        out = []
        for row in self.listens.fresh.bare if listen.holds.open() else ():   # recorded with no audio: none is coming
            if row["source"] in channels and (h := listen.holds.of_row(channels[row["source"]][0], row)) and h.open:
                h.open = False
                self._ended(h, "no audio")
                out.append(_not_coming(h))
        for row in rows:
            if row["source"] not in channels:
                continue
            channel, name = channels[row["source"]]
            start = sent.from_s(row, channel, sending)
            if start is not None:
                h = listen.holds.of_row(channel, row)
                listen.holds.recorded(channel, row["start"])
                if h is not None:
                    if not self._recorded(channel):               # (switched off: taken back, the line isn't sent)
                        if h.open:
                            h.open = False
                            self._ended(h, "channel off")
                            out.append(_not_coming(h))
                        h = None
                    elif h.open:
                        h.open = False
                        late = self.listens.clock() >= h.deadline         # (the phone had let go already)
                        self._ended(h, "out of time" if late else "recording named")
                        if late:
                            self.listens.tally.put("late", h.channel, h.at, self.listens.clock() - h.keyed)
                    elif h.how == "out of time":
                        self.listens.tally.put("late", h.channel, h.at, self.listens.clock() - h.keyed)
                radios = getattr(cad, "radios", None)
                unit = "" if radios is None else talkers.words(radios, radios.row_system(row), row.get("radio_id") or "",
                                                               row.get("talker") or "", row.get("rig") or "")
                out.append((channel, _line({**({"unit": unit} if unit else {}), **({"ref": h.ref} if h else {}),
                    "type": "recording", "channel": row["source"], "name": name, "id": row["id"],
                    "at": round(row["start"], 3), "dur_s": round(row["stop"] - row["start"], 2), "from_s": start,
                    "emergency": row["emergency"]})))
        return out

    def close(self) -> None:
        """The connection is over. A phone that dropped keeps its demand until the lease lapses, so a new network takes
        over without the station stopping; a newer listen or `end` has already let it go."""
        self.listens.gone(self.listen)
        self.listen.why = self.listen.why or "lapsed"
