"""The sound rule under random orders (fixed seeds): a model of what the CAD does to calls and alarms feeds the push
service the alerts its readers would, sends end in every way at any moment, and what the phones received is checked at
every publish and again once sends work. The CAD's own paths are tested for real in test_push.py and
test_push_merges.py; this is for the orders nobody thought of."""
from __future__ import annotations

import json
import random

import pytest

from sizeup.push import rule, service, sns, sources
from sizeup.push.store import Store
from tests.test_push import ARN, TOKEN, Clock, SignIn

TTL = sources.TTL
SEEDS = 450                                    # per block, 8 blocks
MAX_REVS = 3                                   # (so that orders this short pass the change limit)


class Item:
    """One CAD row: a dispatch (a county call or a page's card), one of our alarms, or an airport pre-alert."""

    def __init__(self, n, kind, born, emergency=False, card=False, late=False, drill=False):
        self.n, self.kind, self.born, self.emergency, self.card = n, kind, born, emergency, card
        self.late, self.drill = late, drill            # late: first seen long after (never sent unless upgraded)
        self.ended = False
        self.into = None                               # merged into (an Item)
        self.paged = None                              # (at, by) an emergency page made it urgent for alerts
        self.upgraded = 0.0
        self.reopened = 0.0                            # when the watcher saw it open again
        self.step = 0                                  # a mayday; an airport alert level
        self.stepped = 0.0
        self.heard = 0.0                               # a mayday: when
        self.edits = 0
        self.gen = 0                                   # an undone merge makes it a new call
        self.undone = self.unmerged = 0.0              # (not yet looked at; when the watcher saw it)

    @property
    def urgent(self):
        return self.emergency or self.paged is not None

    @property
    def loud(self):                                    # a call that sounds critically
        return self.kind != "aircraft" and self.urgent and not self.drill

    @property
    def held(self):                                    # until when an open mayday is news
        return self.heard + rule.HOLD_S if self.heard and not self.ended and not self.drill else 0.0

    def raised(self):
        if self.kind != "dispatch":
            return self.stepped
        return 0.0 if not self.urgent else self.upgraded if self.emergency else self.paged[0]

    def news(self):                                    # when it last became something to hear
        return max(self.born, self.raised(), self.reopened)

    def last_news(self):                               # (an emergency since downgraded was news when it was one)
        return max(self.news(), self.upgraded, self.paged[0] if self.paged else 0.0, self.stepped, self.unmerged)

    def alert(self):
        aid, body = f"{self.kind}:{self.n}", f"call {self.n}"
        if self.into is not None:
            return sources.Alert(aid, self.kind, "", "", self.born, born=self.born,
                                 merged_into=f"dispatch:{self.into.n}")
        title = "Over" if self.ended else f"Alert {self.edits}"
        if self.kind == "dispatch":
            raised = self.raised()
            return sources.Alert(aid, "dispatch", title, body, max(self.born, raised), self.ended, str(self.n),
                                 born=self.born, quiet=not self.urgent, skip="late" if self.late and not raised else "",
                                 raised=raised)
        return sources.Alert(aid, self.kind, title, body, self.born, self.ended, "", self.drill, born=self.born,
                             escalation=self.step, raised=self.stepped,
                             heard=self.heard if self.held else 0.0)


class World:
    def __init__(self, seed, monkeypatch):
        self.r = random.Random(seed)
        self.clock = Clock()
        self.items: list[Item] = []
        self.inflight: list = []                       # (key, fn)
        self.outcome = "accept"
        self.got: list[dict] = []                      # what reached a phone
        self.groups: dict = {}                         # union of merged calls, by (row, generation)
        self.allowed: dict = {}                        # extra loud sounds an accepted exception gives (phone, call)
        self.expect: dict = {}                         # (phone, call) -> it must get a sound after this
        self.joined: list = []                         # CAD joins the watcher has not looked at yet
        self.log: list[str] = []
        self.wrong: list[str] = []                     # seen at a publish
        self.checked = self.urgent = 0                 # (what the end checks looked at)
        monkeypatch.setattr(sources, "current", lambda cad, now, since=None: ([i.alert() for i in self.items], []))
        monkeypatch.setattr(service, "MAX_REVS", MAX_REVS)
        self.store = Store(":memory:")
        self.policy = {"aircraft": {"per_hour": 2}}
        self.svc = self.make()
        self.phones: dict[str, float] = {}             # name -> registered
        self.choice: dict[str, dict] = {}
        for d in ("d1", "d2"):
            self.register(d)
        if self.r.random() < 0.3:
            self.choose("d2", {"dispatch": self.r.choice(["ordinary", "off"])})

    def register(self, d):
        self.svc.register(d, f"{d}@example.org", "production", TOKEN + d.encode().hex(), "authorized", "authorized")
        self.phones[d] = self.clock.t

    def choose(self, d, choices):
        self.svc.set_choices(f"{d}@example.org", {**self.svc.choices(f"{d}@example.org"), **choices})
        self.choice[d] = choices

    def make(self):
        def submit(fn):
            key = list(self.svc._busy)[-1]             # the one just started
            call = (self.svc._call_of(key[0]), key[1])
            if any((self.svc._call_of(k[0]), k[1]) == call for k, _ in self.inflight):
                self.wrong.append(f"two sends of one call at once: {call}")
            self.inflight.append((key, fn))
        return service.PushService(
            self.store, sns.Apps(apns=ARN), None, lambda e: {"active": True, "may": "viewer"}, signin=SignIn(), sns=self,
            active=lambda: True, critical_on=True, clock=self.clock, log=lambda m: None, submit=submit,
            settings=lambda: self.policy)

    # -- SNS --------------------------------------------------------------------------------------------------------
    def create_endpoint(self, app, token, user_data=""):
        return app.replace(":app/", ":endpoint/") + "/x/" + user_data

    def set_attributes(self, arn, attrs):
        pass

    def delete_endpoint(self, arn):
        pass

    def publish(self, endpoint, message, attributes=None):
        if self.outcome == "fail":
            raise sns.SnsError("x", "Throttling", 400)
        p = json.loads(message["APNS"])
        aps, info = p["aps"], p["sizeup"]
        item = self.items[int(aps["alert"]["body"].split()[1])]
        d, sound, loud = endpoint.rsplit("/", 1)[1], "sound" in aps, aps.get("interruption-level") == "critical"
        if sound and (info["phase"] == "ended" or aps["alert"]["title"] == "Over"):
            self.wrong.append(f"a sound on an ending: {d} {item.n}")
        if sound:                                      # only while it is news (its own, or what was merged into it)
            members = self.members(self.key(item.n))
            fresh = any(self.clock.t < (i.heard + rule.HOLD_S if i.heard and not i.drill else i.last_news() + TTL[i.kind])
                        for i in (self.items[n] for n, _ in members))
            if not fresh:
                self.wrong.append(f"a sound for old news: {d} {item.n}")
        if loud and self.choice.get(d, {}).get(item.kind) == "ordinary":
            self.wrong.append(f"critical against the person's choice: {d} {item.n}")
        self.got.append({"phone": d, "call": self.key(item.n), "loud": loud and sound, "sound": sound,
                         "unsure": self.outcome == "timeout", "at": self.clock.t})
        if self.outcome == "timeout":
            raise sns.SnsError("x", "Network")

    # -- the model --------------------------------------------------------------------------------------------------
    def key(self, n):
        return (n, self.items[n].gen)

    def root(self, k):
        while self.groups.get(k, k) != k:
            k = self.groups[k]
        return k

    def members(self, key):
        top = self.root(key)
        return [(i.n, g) for i in self.items for g in range(i.gen + 1) if self.root((i.n, g)) == top]

    def add(self, kind, **kw):
        i = Item(len(self.items), kind, self.clock.t, **kw)
        i.upgraded = i.born if i.emergency else 0.0
        self.items.append(i)
        return i

    def open(self, kind="dispatch", card=None):
        return [i for i in self.items if i.kind == kind and not i.ended and i.into is None
                and (card is None or i.card is card)]

    def told_loud(self, phone, keys):
        """Any of these calls heard loudly by this phone, or being sent to it."""
        if any(g["loud"] and g["phone"] == phone and g["call"] in keys for g in self.got):
            return True
        return any(k[1] == phone and any(k[0].endswith(f":{n}") for n, _ in keys) for k, _ in self.inflight)

    def last_sound(self, phone, k):
        return max((g["at"] for g in self.got if g["phone"] == phone and g["sound"] and self.root(g["call"]) == k),
                   default=None)

    def deliver(self, outcome=None):
        if not self.inflight:
            return
        _, fn = self.inflight.pop(self.r.randrange(len(self.inflight)))
        self.outcome = outcome or self.r.choices(["accept", "fail", "timeout"], [6, 3, 1])[0]
        self.log.append(f"deliver {self.outcome}")
        fn()

    def look(self, dt=None):
        dt = self.r.choice([1, 2, 5]) if dt is None else dt
        self.clock.t += dt
        # both sides already told as emergencies (or being told) before the watcher knew they were one: two sounds
        for card, into in self.joined:
            for d in self.phones:
                if self.told_loud(d, card) and self.told_loud(d, into):
                    self.allowed[d, card[0]] = self.allowed.get((d, card[0]), 0) + 1
        self.joined = []
        for i in self.items:
            if i.undone:
                i.undone, i.unmerged = 0.0, self.clock.t
            r = self.store.one("SELECT ended, step FROM push_alerts WHERE id = ?", (f"{i.kind}:{i.n}",))
            if not r or i.into is not None:
                continue
            k = self.root(self.key(i.n))
            if r["ended"] and not i.ended:             # opened again: an opening counts from when the watcher sees it
                i.reopened = self.clock.t
                for d in self.phones:                  # long after it last sounded: it sounds again
                    last = self.last_sound(d, k)
                    if last is not None and self.clock.t - last >= rule.RESOUND_S - 10:
                        self.allowed[d, k] = self.allowed.get((d, k), 0) + 1
                        if self.clock.t - last >= rule.RESOUND_S:
                            self.expect[d, k] = self.clock.t
            if i.kind == "emergency" and i.step > r["step"]:           # a mayday now: heard again, and it must be
                for d in self.phones:
                    if self.told_loud(d, self.members(k)):
                        self.allowed[d, k] = self.allowed.get((d, k), 0) + 1
                        self.expect[d, k] = self.clock.t
        self.log.append(f"look +{dt}")
        self.svc.tick()

    def join(self, card, into):
        """The CAD folds a call into another, as its own transaction does (cad/store.py _merged)."""
        card.into = into
        if card.urgent and not into.emergency and not into.paged:
            into.paged = (self.clock.t, card.n)
        self.joined.append((self.members(self.key(card.n)), self.members(self.key(into.n))))
        self.groups[self.root(self.key(card.n))] = self.root(self.key(into.n))

    def step(self):
        r, now = self.r, self.clock.t
        ops = {"county": 5, "page": 6, "merge": 6, "upgrade": 5, "downgrade": 3, "close": 4, "reopen": 4, "undo": 2,
               "edit": 6, "alarm": 3, "mayday": 3, "ack": 1, "air": 2, "level": 1, "phone": 1, "look": 24,
               "deliver": 30, "restart": 2, "later": 1, "outage": 1}
        op = r.choices(list(ops), list(ops.values()))[0]
        dispatches = [i for i in self.items if i.kind == "dispatch"]
        if op == "county" and len([i for i in dispatches if not i.card]) < 3:
            self.add("dispatch", emergency=r.random() < 0.35, late=r.random() < 0.15)
        elif op == "page" and len([i for i in dispatches if i.card]) < 2:
            urgent, county = r.random() < 0.6, self.open(card=False)
            if county and r.random() < 0.3:                       # it attaches: no card
                if urgent and not county[0].emergency and not county[0].paged:
                    county[0].paged = (now, None)
            else:
                self.add("dispatch", emergency=urgent, card=True)
        elif op == "merge" and len(self.open()) > 1:              # a card or a duplicate into any other: chains too
            a, b = r.sample(self.open(), 2)
            self.join(a, b)
        elif op == "upgrade" and self.open():
            i = r.choice(self.open())
            if not i.emergency:
                i.emergency, i.upgraded = True, now
        elif op == "downgrade" and self.open():
            r.choice(self.open()).emergency = False
        elif op == "close" and [i for i in self.items if not i.ended and i.into is None]:
            r.choice([i for i in self.items if not i.ended and i.into is None]).ended = True
        elif op == "reopen" and self.ended():
            r.choice(self.ended()).ended = False
        elif op == "undo" and [i for i in self.items if i.into is not None]:
            i = r.choice([i for i in self.items if i.into is not None])
            if i.into.paged and i.into.paged[1] == i.n:
                i.into.unmerged = max(i.into.unmerged, i.into.paged[0])     # (it was news while it was so)
                i.into.paged = None
            seen = self.store.one("SELECT 1 AS x FROM push_alerts WHERE id = ? AND into_id != ''", (f"dispatch:{i.n}",))
            if seen:
                i.gen += 1                                        # told as merged: a new call from here
                i.undone = now
            else:                                                 # the watcher never saw the two as one
                self.joined = [j for j in self.joined if (i.n, i.gen) not in j[0]]
                self.groups.pop((i.n, i.gen), None)
            i.into, i.ended = None, False
        elif op == "edit" and self.items:
            i = r.choice(self.items)
            for _ in range(r.choice([1, 1, MAX_REVS + 1])):
                i.edits += 1
                self.look(1)
        elif op == "alarm" and len([i for i in self.items if i.kind == "emergency"]) < 2:
            i = self.add("emergency", emergency=True, drill=r.random() < 0.15)
            if r.random() < 0.5:
                i.step, i.heard = 1, now
        elif op == "mayday" and [i for i in self.open("emergency") if not i.step]:
            i = r.choice([i for i in self.open("emergency") if not i.step])
            i.step, i.stepped, i.heard = 1, now, i.born
        elif op == "ack" and self.open("emergency"):
            r.choice(self.open("emergency")).edits += 1
        elif op == "air" and len([i for i in self.items if i.kind == "aircraft"]) < 4:
            self.add("aircraft")
        elif op == "level" and self.open("aircraft"):
            i = r.choice(self.open("aircraft"))
            i.step, i.stepped = i.step + 1, now
        elif op == "phone" and "d3" not in self.phones:
            self.register("d3")
        elif op == "deliver":
            return self.deliver()
        elif op == "restart":
            for _ in range(len(self.inflight)):                   # the process died with these out: some arrived
                if r.random() < 0.5:
                    self.deliver("timeout")
            self.inflight.clear()
            self.svc = self.make()
        elif op == "later":                                       # a long quiet: the reopen rule
            self.clock.t += rule.RESOUND_S + 30
        elif op == "outage":                                      # nothing gets through for a long while
            for _ in range(r.choice([2, 4, 8])):
                self.look(r.choice([200, 500, 4000]))
                while self.inflight:
                    self.deliver("fail")
        else:
            return self.look()
        self.log.append(f"{op} -> " + " ".join(
            f"{i.n}{i.kind[0]}{'c' if i.card else ''}:{'E' if i.urgent else 'n'}{i.step}{'x' if i.ended else ''}"
            f"{'>' + str(i.into.n) if i.into else ''}" for i in self.items))

    def ended(self):
        return [i for i in self.items if i.ended and i.into is None]

    def settle(self):
        """Sends work again: everything goes out."""
        for _ in range(3):                      # (longer than any backoff, far shorter than a call stays news)
            self.look(31)
            while self.inflight:
                self.deliver("accept")

    def check(self):
        story = "\n".join(self.log)
        assert not self.wrong, (self.wrong[0], story)
        for d, registered in self.phones.items():
            mine: dict = {}
            for g in self.got:
                if g["phone"] == d:
                    mine.setdefault(self.root(g["call"]), []).append(g)
            allowed: dict = {}
            for (phone, k), n in self.allowed.items():
                if phone == d:
                    allowed[self.root(k)] = allowed.get(self.root(k), 0) + n
            for k, sent in mine.items():                          # a timed-out send that arrived may be heard again
                louds = [g for g in sent if g["loud"]]
                sure = [i for i, g in enumerate(louds) if not g["unsure"]]
                assert len(sure) <= 1 + allowed.get(k, 0), ("twice", d, k, story)
                if sure and not allowed.get(k):            # after one SNS confirmed, not even one that times out
                    assert sure[0] == len(louds) - 1, ("after it was told", d, k, story)
            for i in self.items:                                  # nobody silenced who never heard it
                if i.into is not None or i.ended or self.clock.t >= (i.held or i.news() + TTL[i.kind]):
                    continue
                choice = self.choice.get(d, {}).get(i.kind)
                if registered >= i.news() - 1 or choice == "off" or (i.late and not i.raised()):
                    continue
                rec = self.store.one("SELECT skipped FROM push_alerts WHERE id = ?", (f"{i.kind}:{i.n}",))
                if rec and rec["skipped"] == "capped":
                    continue
                k = self.root(self.key(i.n))
                sent = mine.get(k, [])
                self.checked += 1
                self.urgent += i.loud
                assert any(g["sound"] for g in sent), ("never heard it", d, i.n, story)
                if i.loud and choice != "ordinary":
                    assert any(g["loud"] for g in sent), ("never heard the emergency", d, i.n, story)
                for (phone, key), since in self.expect.items():
                    if phone == d and self.root(key) == k and choice != "off":
                        assert any(g["sound"] and g["at"] >= since for g in sent), ("not told again", d, i.n, story)


def run(seed, monkeypatch) -> World:
    w = World(seed, monkeypatch)
    for _ in range(w.r.randrange(8, 45)):
        w.step()
    w.log.append("--- settle")
    w.settle()
    w.check()
    return w


@pytest.mark.parametrize("block", range(8))
def test_random_orders_keep_the_sound_rule(block, monkeypatch):
    loud = checked = urgent = 0
    for seed in range(block * SEEDS, (block + 1) * SEEDS):
        with monkeypatch.context() as m:
            m.setattr(sources, "should_alert", lambda cad, alert: True)     # (no CAD behind the model's alarms)
            m.setattr(sources, "is_cleared", lambda cad, alert: False)
            m.setattr(sources, "has_words", lambda cad, alert: False)
            m.setattr(sources, "button_until", lambda cad, alert: 0.0)
            m.setattr(service.PushService, "_was_due", lambda self, alert: False)
            try:
                w = run(seed, m)
            except AssertionError as e:
                raise AssertionError(f"seed {seed}: {e}") from None
            loud += sum(g["loud"] for g in w.got)
            checked, urgent = checked + w.checked, urgent + w.urgent
            w.store.close()
    assert loud > SEEDS and checked > SEEDS and urgent > SEEDS / 2    # (the orders do reach what is checked)
