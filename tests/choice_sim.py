"""Two invented stations and a hub round sizeup/cloud/choice.py (#1071, step 3): what is said on the air is known, so what
was lost, alerted twice or put on the log twice can be counted. Used by tests/test_choice.py; by hand, over many runs:

    python -m tests.choice_sim 300

Modelled: clocks off by seconds and corrected to within 0.1 s, late squelches, missed transmissions (a station that hears a
channel badly), two transmissions in one event and one in two, delays, a link that is down (its outbox comes later), a
receiver that dies and is only noticed later, a station that starts again, a hub that is taken over or dies between
decide(), applying, done() and the ack, two radios on the air at once (each station gets one of them, or both), tones read
wrong, without a name or not at all, texts with no words, maydays that only some of the texts have. Not modelled: clocks
that are wrong by more than the hub knows, audio."""

from __future__ import annotations

import random
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass

from sizeup.cloud.choice import APPLY, AUTO, JOIN, Choice
from sizeup.cloud.hubstore import MonitorDb

T0 = 1_800_000_000.0
A, B = "st-a", "st-b"
PAGING, FIRE, P25 = "fm:Test Page", "fm:Test 1", "p25:westchester"
UNITS = (PAGING, FIRE, P25)
NOTICED = {PAGING: 8.0, FIRE: 8.0, P25: 120.0}
TONES = [(600 + 41 * i, 900 + 53 * i) for i in range(12)]


@dataclass(frozen=True)
class Said:
    """One transmission (or one department's page), as it was."""
    n: int
    unit: str
    key: str
    start: float
    end: float
    who: int
    emergency: bool = False
    mayday: bool = False
    over: int = -1              # the other one of two radios at once

    @property
    def page(self) -> bool:
        return self.unit == PAGING


def air(rng: random.Random, secs: float) -> list[Said]:
    out: list[Said] = []
    for key, unit, quiet in ((PAGING, PAGING, 200.0), (FIRE, FIRE, 14.0), *((f"{P25}:{9001 + i}", P25, 30.0) for i in range(3))):
        t = T0 + 30 + rng.uniform(0, 20)
        while t < T0 + secs:
            dur = rng.uniform(10, 30) if unit == PAGING else rng.uniform(1.2, 9)
            press = unit != PAGING and rng.random() < 0.015
            n, who = len(out), rng.randrange(1000, 1400)
            if unit != PAGING and rng.random() < 0.01:          # two radios at once
                cry = rng.random() < 0.4                        # (two buttons, or two maydays)
                out.append(Said(n, unit, key, t, t + dur, who, not cry and rng.random() < 0.7, cry, over=n + 1))
                out.append(Said(n + 1, unit, key, t + rng.uniform(0, 0.8), t + dur + rng.uniform(-0.3, 0.3), who + 500,
                                not cry and rng.random() < 0.7, cry, over=n))
            else:
                out.append(Said(n, unit, key, t, t + dur, who, press, unit != PAGING and not press and rng.random() < 0.015))
            t += dur + (rng.uniform(0.4, 1.5) if rng.random() < 0.4 else rng.expovariate(1 / quiet) + 1.5)
    return out


def spans(rng: random.Random, secs: float, n: int, lo: float, hi: float) -> list[tuple[float, float]]:
    return [(a, a + rng.uniform(lo, hi)) for a in (T0 + rng.uniform(60, secs * 0.9) for _ in range(n))]


def inside(t: float, rows: list[tuple[float, float]]) -> tuple[float, float] | None:
    return next((r for r in rows if r[0] <= t < r[1]), None)


class Station:
    def __init__(self, rng: random.Random, sid: str, said: list[Said], secs: float, faults: bool, deaf: float):
        self.id, self.rng = sid, rng
        self.skew, self.off = rng.uniform(-5, 5), rng.uniform(-0.1, 0.1)    # its clock, and how well the hub knows it
        f = (lambda n, lo, hi: spans(rng, secs, rng.randint(0, n), lo, hi)) if faults else lambda *_a: []
        self.cut = f(2, 10, 900)                                # its link is down
        self.gone = f(1, 20, 400)                               # it is off
        self.dead = {u: f(1, 30, 700) for u in UNITS}           # a receiver is
        self.deaf = {u: deaf * rng.random() for u in UNITS}
        self.out: list[tuple[float, int, str, dict, float, tuple[Said, ...], int]] = []
        self.heard: set[int] = set()
        self.said: set[int] = set()                             # ... pages and maydays whose words it has
        self.sent = 0
        by = defaultdict(list)
        for s in said:
            by[s.key].append(s)
        for rows in by.values():
            self._hear(rows)
        self.out.sort(key=lambda e: e[0])

    def _hear(self, rows: list[Said]) -> None:
        i = 0
        while i < len(rows):
            part = [rows[i]]
            i += 1
            if part[0].over >= 0:
                part, i = self.rng.choice(([rows[i - 1]], [rows[i]], [rows[i - 1], rows[i]])), i + 1
            elif i < len(rows) and rows[i].over < 0 and rows[i].start - part[0].end < 1.5 and self.rng.random() < 0.3:
                part.append(rows[i])                            # two of them in one event
                i += 1
            got = [s for s in part if not inside(s.start, self.gone) and not inside(s.end, self.gone)
                   and not inside(s.start, self.dead[s.unit]) and not inside(s.end, self.dead[s.unit])]
            if len(got) < len(part) or self.rng.random() < self.deaf[part[0].unit]:
                continue
            self.heard |= {s.n for s in part}
            s = part[0]
            if len(part) == 1 and not s.page and not s.emergency and s.end - s.start > 4 and self.rng.random() < 0.15:
                mid = (s.start + s.end) / 2
                self._send(s.start, mid - 0.1, part, 1)         # one of them in two
                self._send(mid + 0.1, s.end, part, 2)
            else:
                self._send(s.start, part[-1].end, part, 3)

    def _send(self, start: float, end: float, part: list[Said], half: int) -> None:
        """half: 1 the first half, 2 the second, 3 all of it."""
        rng, s = self.rng, part[0]
        start += rng.uniform(0, 0.3)
        cid = f"{self.id[-1]}{len(self.out)}"
        d = {"id": cid, "start": start - self.skew, "end": end - self.skew, "q": {"q20": rng.uniform(8, 25), "q50": 25}}
        def put(at, kind, data):
            at = r[1] + 0.001 * (at - r[0]) if (r := inside(at, self.gone)) else at     # (kept over its restart)
            self.out.append((at, len(self.out), kind, data, start + self.off, tuple(part), half))
        if s.page:
            tones = []
            for x in part:
                how = rng.random()                              # read wrong, without a name, not at all
                a, b = TONES[x.n % 12]
                if how > 0.02:
                    tones.append({"a_hz": a + 90 * (how < 0.04), "b_hz": b, "names": [] if how < 0.12 else [f"Dept {x.n % 12}"],
                                  "start": x.start - start + rng.uniform(0, 0.2)})
                half |= 8 * (how < 0.04)
            d.update(label="Test Page", status="pending", tones=tones)
            put(end + 5 + rng.uniform(0, 0.5), "page", d)
            none = rng.random() < 0.1
            self.said |= set() if none else {x.n for x in part}
            put(end + 7 + rng.expovariate(1 / 8), "page_text",
                dict(d, status="no_speech" if none else "done", raw="" if none else "words"))
            return
        d.update(source="Test 1" if s.unit == FIRE else "TG", talkgroup=int(s.key.rsplit(":", 1)[1]) if s.unit == P25 else None,
                 radio_id=", ".join(str(x.who) for x in part) if rng.random() < 0.8 or any(x.emergency for x in part) else "",
                 transcript_pending="station")
        if any(x.emergency for x in part):
            d["emergency"] = True
            put(end + rng.uniform(0.2, 1), "alarm", d)
        put(end + rng.uniform(1, 2), "traffic", d)
        cry = any(x.mayday for x in part) and rng.random() < 0.8
        self.said |= {x.n for x in part if x.mayday} if cry else set()
        put(end + 3 + rng.expovariate(1 / 10), "retext",
            {"id": cid, "text": " ".join(f"mayday {x.who}a {x.who}b" for x in part if x.mayday) if cry else "words", "status": "done", "fill": True})

    def view(self, now: float) -> dict:
        off = inside(now, self.cut) or inside(now, self.gone)
        if off and now - off[0] > 15:
            return {"connected": False, "reported": True, "jobs": None}
        if not off and any(g[1] <= now < g[1] + 15 for g in self.gone):
            return {"connected": True, "reported": True, "jobs": None}
        return {"connected": True, "reported": True, "jobs": {
            u: {"assigned": True, "working": not any(a + NOTICED[u] <= now < b for a, b in self.dead[u]), "why": "x"} for u in UNITS}}

    def post(self, now: float) -> list[tuple]:
        if inside(now, self.cut) or inside(now, self.gone):
            return []
        n = self.sent
        while self.sent < len(self.out) and self.out[self.sent][0] + self.rng.uniform(0, 1) <= now:
            self.sent += 1
        return self.out[n:self.sent]


def run(seed: int, secs: float = 3600.0, faults: bool = True, deaf: float = 0.15, takeovers: bool = True,
        mode: str = AUTO, crashes: bool = True) -> dict:
    rng = random.Random(seed)
    said = air(rng, secs)
    st = {s: Station(rng, s, said, secs, faults, deaf) for s in (A, B)}
    db, lines = MonitorDb(":memory:"), []
    better = {u: rng.choice((None, None, A, B)) for u in UNITS}

    def make() -> Choice:
        return Choice(db, lambda: A, lambda k: {"best": better[k if k in UNITS else P25], "why": "", A: {"n": 20}},
                      lambda s: 0.1, lines.append, lambda: now)
    now = T0
    c = make()
    for u in UNITS:
        c.set(u, mode, (A, B), now=T0)
    down = spans(rng, secs, rng.randint(0, 2), 2, 40) if takeovers else []     # the hub's
    alerts, buttons, log, doubt = Counter(), Counter(), defaultdict(list), Counter()
    rows: dict[str, set] = {}
    pressed = defaultdict(list)
    when: dict[int, float] = {}
    order: dict[tuple, float] = {}
    bad: list[str] = []
    joined = died = 0
    dice = random.Random(seed + 1_000_003)
    words: set[int] = set()
    unsure: set[str] = set()
    cried = defaultdict(set)

    def dies() -> bool:
        """The hub dies here: a new one has what was written."""
        nonlocal c, died
        if crashes and dice.random() < 0.0015:
            c, died = make(), died + 1
            down.append((now, now))
            return True
        return False

    def take(d, part: tuple[Said, ...], half: int) -> bool:
        """False: the hub died on the way."""
        nonlocal joined
        if dies():
            return False
        put(d, part, half)
        if dies():
            return False
        c.done(d, now=now)
        return not dies()

    def put(d, part: tuple[Said, ...], half: int) -> None:
        nonlocal joined
        joined += d.act == JOIN
        if d.act != APPLY:
            return
        rid = d.data["id"]
        if d.kind == "alarm":
            if d.maybe:
                unsure.add(rid)
            if (rid, "alarm") not in rows:
                rows[(rid, "alarm")] = set()
                for s in part:
                    if s.emergency:
                        buttons[s.n] += 1
                        pressed[s.n].append((d.station, rid, d.maybe))
                        doubt[("button", s.n)] += bool(d.maybe) and len(part) > 1
                        when.setdefault(-s.n - 1, now)
        elif d.kind in ("page", "traffic"):
            if rid not in rows:                                 # (the app knows its ids)
                rows[rid] = set()
                for s in part:
                    log[s.n].append((d.station, half if len(part) == 1 else 7, bool(d.maybe) or rid in unsure))
                    alerts[s.n] += s.page
                    when.setdefault(s.n, now)
                    if s.emergency and d.data.get("emergency") and (rid, "alarm") not in rows:
                        rows[(rid, "alarm")] = set()
                        buttons[s.n] += 1
                        pressed[s.n].append((d.station, rid, d.maybe))
                if d.kind == "traffic" and not any(s.emergency or s.mayday for s in part):    # (those don't wait)
                    k = (d.station, part[0].key)
                    if d.heard < order.get(k, 0.0) - 0.5:
                        bad.append(f"out of order: {k} {d.heard - T0:.1f} after {order[k] - T0:.1f}")
                    order[k] = d.heard
        else:
            if rid not in rows:
                bad.append(f"a {d.kind} without its transmission")
            if d.kind == "page_text" and d.data["raw"]:
                words.update(s.n for s in part)
            if "mayday" in d.data.get("text", ""):
                for s in part:
                    if s.mayday and f"{s.who}a" in d.data["text"]:
                        cried[s.n].add((rid, d.station, bool(d.maybe)))
    parts = {(s.id, e[3]["id"]): e[5:] for s in st.values() for e in s.out}
    was_down = False
    end = T0 + secs + 2400
    while now < end:
        now += 1.0 if now < T0 + secs + 60 else 5.0
        if inside(now, down):
            was_down = True
            continue
        if was_down:
            c, was_down = make(), False
        c.step({s.id: s.view(now) for s in st.values()}, now)
        took = True
        for s in rng.sample(list(st.values()), 2):
            for d in c.due(now):
                took = took and take(d, *parts.get((d.station, d.cid), ((), 3)))
                if not took:
                    break
            got = s.post(now) if took else []
            for i, (_at, _n, kind, data, at, part, half) in enumerate(got):
                if not take(c.decide(s.id, kind, data, at, now), part, half):
                    s.sent -= len(got) - i                      # (not acked: it comes again)
                    took = False
                    break
    heard = st[A].heard | st[B].heard
    out = Counter(said=len(said), pages=sum(s.page for s in said), joined=joined, moves=sum(len(r["moves"]) for r in c.table()),
                  crashes=died)
    waits = []
    for s in said:
        if s.n not in heard:
            out["heard by nobody"] += s.over < 0
            continue
        line = c._units[s.unit]
        who = Choice._carried(line, s.start)
        got = log[s.n]                                          # [(station, 3 | 1, 2 a half | 7 with another one, may be a repeat)]
        # (a repeat that says so is let pass only when one of them is a part, or holds another transmission too)
        said_so = any(m for _s, _h, m in got) and any(h != 3 for _s, h, _m in got)
        said_it = s.n in st[A].said | st[B].said
        if s.page:
            out["page words"] += said_it
            out["page words lost"] += said_it and s.n not in words
            out["pages lost"] += not got and s.n not in words
            out["pages only in the words of another"] += not got and s.n in words
            out["pages twice"] += len(got) > 1 and not said_so
            out["pages twice, said so"] += len(got) > 1 and said_so
        else:
            twice = any(x[0] != y[0] and x[1] & y[1] for i, x in enumerate(got) for y in got[:i])
            out["twice"] += twice and not said_so
            out["partly twice, said so"] += twice and said_so
            if s.emergency:
                out["buttons"] += 1
                out["buttons lost"] += not buttons[s.n]
                out["buttons twice"] += buttons[s.n] > 1 + doubt[("button", s.n)]
                out["buttons twice, said so"] += 1 < buttons[s.n] <= 1 + doubt[("button", s.n)]
            if s.mayday and said_it:
                out["maydays"] += 1
                out["maydays lost"] += not cried[s.n]
                # (one station's two halves of it are two with the word in any case)
                again = any(x[0] != y[0] and x[1] != y[1] for x in cried[s.n] for y in cried[s.n])
                out["maydays twice"] += again and not any(x[2] for x in cried[s.n])
                out["maydays twice, said so"] += again and any(x[2] for x in cried[s.n])
            if s.over >= 0:                                     # (one of two at once: the log has one of them, mostly)
                continue
            if not got:
                out["the carrier's lost"] += s.n in st[who].heard
                out["only the standby heard"] += s.n not in st[who].heard
        off = st[who]
        out_ = inside(s.end, off.cut) or inside(s.end, off.gone) or inside(s.end, off.dead[s.unit]) \
            or inside(s.start, off.gone) or inside(s.start, off.dead[s.unit])
        other = st[B if who == A else A]
        if out_ and s.n in other.heard:
            out["in an outage"] += 1
            dead = inside(s.end, off.dead[s.unit]) or inside(s.start, off.dead[s.unit])
            unseen = dead is not None and dead[1] - dead[0] <= NOTICED[s.unit]
            near = any(a - 300 <= s.end <= b + 60 for a, b in down)
            if not got:
                out["in an outage, lost" + (" round a takeover" if near else ", too short to be noticed" if unseen else "")] += 1
            elif not inside(s.end + 5, other.cut) and not near:
                waits.append(when[s.n] - s.end)
    return {"n": out, "bad": bad, "waits": sorted(waits), "lines": lines, "said": said, "log": log, "c": c, "st": st, "down": down,
            "buttons": pressed, "cried": cried, "words": words}


def total(rows: list[dict]) -> tuple[Counter, list[str], list[float]]:
    n: Counter = Counter()
    for r in rows:
        n.update(r["n"])
    return n, [b for r in rows for b in r["bad"]], sorted(w for r in rows for w in r["waits"])


def shown(n: Counter, waits: list[float]) -> str:
    at = (lambda q: f"{waits[min(len(waits) - 1, int(q * len(waits)))]:.0f}") if waits else lambda q: "-"
    return ", ".join(f"{v} {k}" for k, v in n.items()) + \
        f"; on the log after an outage began, s: median {at(.5)}, 90 % {at(.9)}, longest {at(1)}"


if __name__ == "__main__":
    first = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    got = []
    for i in range(first, first + int(sys.argv[1])):
        got.append(run(i))
        x = got[-1]["n"]
        if got[-1]["bad"] or any(x[k] for k in ("pages lost", "pages twice", "buttons lost", "buttons twice", "twice", "maydays lost", "maydays twice",
                                         "page words lost", "the carrier's lost")):
            print(i, dict(x), got[-1]["bad"][:3])
    n, bad, waits = total(got)
    print(shown(n, waits), f"; {len(bad)} out of order or without a parent")
