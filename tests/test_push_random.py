"""The sound rule under random orders (fixed seeds): a model of what the CAD does to calls feeds the push service the
alerts its readers would, sends end in every way at any moment, and what two phones received is checked. The CAD's own
paths are tested for real in test_push_merges.py; this is for the orders nobody thought of."""
from __future__ import annotations

import random

import pytest

from sizeup.push import rule, service, sns, sources
from sizeup.push.store import Store
from tests.test_push import ARN, TOKEN, Clock, SignIn

PHONES = ("d1", "d2")
TTL = sources.TTL["dispatch"]
SEEDS = 500                                    # per block, 8 blocks


class Incident:
    def __init__(self, n, born, emergency, card):
        self.n, self.born, self.emergency, self.card = n, born, emergency, card
        self.ended = False
        self.into = None                       # merged into (an Incident)
        self.paged = None                      # (at, by) an emergency page made it urgent for alerts
        self.upgraded = 0.0
        self.reopened = 0.0
        self.gen = 0                           # an undone merge makes it a new call

    @property
    def urgent(self):
        return self.emergency or self.paged is not None

    def raised(self):
        return 0.0 if not self.urgent else self.upgraded if self.emergency else self.paged[0]

    def alert(self):
        aid = f"dispatch:{self.n}"
        if self.into is not None:
            return sources.Alert(aid, "dispatch", "", "", self.born, born=self.born, merged_into=f"dispatch:{self.into.n}")
        raised = self.raised()
        return sources.Alert(aid, "dispatch", "Call closed" if self.ended else "Fire", f"call {self.n}",
                             max(self.born, raised), self.ended, str(self.n), born=self.born, quiet=not self.urgent,
                             raised=raised)


class World:
    def __init__(self, seed, monkeypatch):
        self.r = random.Random(seed)
        self.clock = Clock()
        self.calls: list[Incident] = []
        self.inflight: list = []
        self.outcome = "accept"
        self.got: list[dict] = []              # what reached a phone
        self.groups: dict = {}                 # union of merged calls, by (call, generation)
        self.allowed: dict = {}                # extra loud sounds an accepted exception gives (phone, call)
        self.joined: list = []                 # CAD joins the watcher has not looked at yet
        self.log: list[str] = []
        self.checked = self.urgent = 0                 # (calls the end checks looked at)
        monkeypatch.setattr(sources, "current", lambda cad, now, since=None: ([c.alert() for c in self.calls], []))
        self.store = Store(":memory:")
        self.svc = self.make()
        for d in PHONES:
            self.svc.register(d, f"{d}@example.org", "production", TOKEN + d.encode().hex(), "authorized", "authorized")

    def make(self):
        return service.PushService(
            self.store, sns.Apps(apns=ARN), None, lambda e: {"active": True, "may": "viewer"}, signin=SignIn(), sns=self,
            active=lambda: True, critical_on=True, clock=self.clock, log=lambda m: None, submit=self.inflight.append)

    # -- SNS --------------------------------------------------------------------------------------------------------
    def create_endpoint(self, app, token, user_data=""):
        return app.replace(":app/", ":endpoint/") + "/x/" + user_data

    def set_attributes(self, arn, attrs):
        pass

    def delete_endpoint(self, arn):
        pass

    def publish(self, endpoint, message, attributes=None):
        import json
        if self.outcome == "fail":
            raise sns.SnsError("Throttling", "x")
        p = json.loads(message["APNS"])
        aps, info = p["aps"], p["sizeup"]
        self.got.append({"phone": endpoint.rsplit("/", 1)[1], "call": self.key(int(info["incident"])),
                         "loud": aps.get("interruption-level") == "critical" and "sound" in aps,
                         "sound": "sound" in aps, "phase": info["phase"], "title": aps["alert"]["title"],
                         "unsure": self.outcome == "timeout", "at": self.clock.t})
        if self.outcome == "timeout":
            raise sns.SnsError("Timeout", "x")

    # -- the model --------------------------------------------------------------------------------------------------
    def key(self, n):
        c = self.calls[n]
        return (n, c.gen)

    def root(self, k):
        while self.groups.get(k, k) != k:
            k = self.groups[k]
        return k

    def open(self, card=None):
        return [c for c in self.calls if not c.ended and c.into is None and (card is None or c.card is card)]

    def deliver(self, outcome=None):
        if not self.inflight:
            return
        fn = self.inflight.pop(self.r.randrange(len(self.inflight)))
        self.outcome = outcome or self.r.choices(["accept", "fail", "timeout"], [6, 3, 1])[0]
        self.log.append(f"deliver {self.outcome}")
        fn()

    def look(self, dt=None):
        dt = self.r.choice([1, 2, 5]) if dt is None else dt
        self.clock.t += dt
        # both sides already told as emergencies (or being told) before the watcher knew they were one: two sounds
        for card, into in self.joined:
            for d in PHONES:
                if self.told_loud(d, card) and self.told_loud(d, into):
                    self.allowed[d, card[0]] = self.allowed.get((d, card[0]), 0) + 1
        self.joined = []
        # an opening again counts from when the watcher sees it (one it never saw closed is none to it)
        for c in self.calls:
            r = self.store.one("SELECT ended FROM push_alerts WHERE id = ?", (f"dispatch:{c.n}",))
            if r and r["ended"] and not c.ended and c.into is None:
                c.reopened = self.clock.t
                k = self.root(self.key(c.n))
                for d in PHONES:                                  # long after it last sounded: it sounds again
                    last = max((g["at"] for g in self.got
                                if g["phone"] == d and g["sound"] and self.root(g["call"]) == k), default=None)
                    if last is not None and self.clock.t - last >= rule.RESOUND_S - 10:
                        self.allowed[d, k] = self.allowed.get((d, k), 0) + 1
        self.log.append(f"look +{dt}")
        self.svc.tick()

    def told_loud(self, phone, keys):
        """Any of these calls (one, with what was merged into it) heard loudly by this phone, or being sent it so."""
        if any(g["loud"] and g["phone"] == phone and g["call"] in keys for g in self.got):
            return True
        return any(self.store.one(
            "SELECT 1 AS x FROM push_outbox o JOIN push_alerts a ON a.id = o.alert WHERE o.alert = ? AND o.device_id = ? "
            "AND o.state = 'sending' AND a.level = ?", (f"dispatch:{k[0]}", phone, rule.LOUD)) for k in keys)

    def members(self, key):
        top = self.root(key)
        return [(c.n, g) for c in self.calls for g in range(c.gen + 1) if self.root((c.n, g)) == top]

    def join(self, card, into):
        """The CAD folds a card into a call, as its own transaction does (cad/store.py _merged)."""
        card.into = into
        if card.urgent and not into.emergency and not into.paged:
            into.paged = (self.clock.t, card.n)
        self.joined.append((self.members(self.key(card.n)), self.members(self.key(into.n))))
        self.groups[self.root(self.key(card.n))] = self.root(self.key(into.n))

    def step(self):
        r, now = self.r, self.clock.t
        op = r.choices(["county", "page", "merge", "upgrade", "downgrade", "close", "reopen", "undo", "look", "deliver",
                        "restart", "later"], [5, 6, 5, 5, 3, 4, 4, 2, 22, 28, 2, 1])[0]
        if op == "county" and not [c for c in self.calls if not c.card]:
            c = Incident(len(self.calls), now, r.random() < 0.35, card=False)
            c.upgraded = now if c.emergency else 0.0
            self.calls.append(c)
        elif op == "page" and len([c for c in self.calls if c.card]) < 2:
            urgent, county = r.random() < 0.6, self.open(card=False)
            if county and r.random() < 0.4:                       # it attaches: no card
                if urgent and not county[0].emergency and not county[0].paged:
                    county[0].paged = (now, None)
            else:
                c = Incident(len(self.calls), now, urgent, card=True)
                c.upgraded = now if urgent else 0.0
                self.calls.append(c)
        elif op == "merge" and self.open(card=True) and self.open(card=False):
            self.join(r.choice(self.open(card=True)), self.open(card=False)[0])
        elif op == "upgrade" and self.open():
            c = r.choice(self.open())
            if not c.emergency:
                c.emergency, c.upgraded = True, now
        elif op == "downgrade" and self.open():
            r.choice(self.open()).emergency = False
        elif op == "close" and self.open():
            r.choice(self.open()).ended = True
        elif op == "reopen" and [c for c in self.calls if c.ended and c.into is None]:
            c = r.choice([c for c in self.calls if c.ended and c.into is None])
            c.ended = False
        elif op == "undo" and [c for c in self.calls if c.into is not None]:
            c = r.choice([c for c in self.calls if c.into is not None])
            if c.into.paged and c.into.paged[1] == c.n:
                c.into.paged = None
            seen = self.store.one("SELECT 1 AS x FROM push_alerts WHERE id = ? AND into_id != ''", (f"dispatch:{c.n}",))
            if seen:
                c.gen += 1                                        # told as merged: a new call from here
            else:                                                 # the watcher never saw the two as one
                self.joined = [j for j in self.joined if (c.n, c.gen) not in j[0]]
                self.groups.pop((c.n, c.gen), None)
            c.into, c.ended = None, False
        elif op == "deliver":
            return self.deliver()
        elif op == "restart":
            for _ in range(len(self.inflight)):                   # the process died with these out: some arrived
                if r.random() < 0.5:
                    self.deliver("timeout")
            self.inflight.clear()
            self.svc = self.make()
            op = "restart"
        elif op == "later":
            if r.random() < 0.5:                                  # a long quiet: the reopen rule
                self.clock.t += rule.RESOUND_S + 30
        else:
            return self.look()
        self.log.append(f"{op} -> " + " ".join(
            f"{c.n}{'c' if c.card else ''}:{'E' if c.urgent else 'n'}{'x' if c.ended else ''}"
            f"{'>' + str(c.into.n) if c.into else ''}" for c in self.calls))

    def settle(self):
        """Sends work again: everything goes out."""
        for _ in range(3):                      # (longer than any backoff, far shorter than a call stays news)
            self.look(31)
            while self.inflight:
                self.deliver("accept")

    def check(self):
        story = "\n".join(self.log)
        assert not [g for g in self.got if g["sound"] and (g["phase"] == "ended" or g["title"] == "Call closed")], story
        for d in PHONES:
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
                assert len(sure) <= 1 + allowed.get(k, 0), (d, k, story)
                if sure and not allowed.get(k):            # after one SNS confirmed, not even one that times out
                    assert sure[0] == len(louds) - 1, (d, k, story)
            for c in self.calls:                                  # nobody silenced who never heard it
                fresh = max(c.born, c.raised(), c.reopened)
                if c.into is not None or c.ended or self.clock.t - fresh >= TTL:
                    continue
                self.checked += 1
                self.urgent += c.urgent
                sent = mine.get(self.root(self.key(c.n)), [])
                assert any(g["sound"] for g in sent), ("never heard it", d, c.n, story)
                if c.urgent:
                    assert any(g["loud"] for g in sent), ("never heard the emergency", d, c.n, story)


@pytest.mark.parametrize("block", range(8))
def test_random_orders_keep_the_sound_rule(block, monkeypatch):
    loud = checked = urgent = 0
    for seed in range(block * SEEDS, (block + 1) * SEEDS):
        with monkeypatch.context() as m:
            w = World(seed, m)
            for _ in range(w.r.randrange(8, 40)):
                w.step()
            w.settle()
            try:
                w.check()
            except AssertionError as e:
                raise AssertionError(f"seed {seed}: {e}") from None
            loud += sum(g["loud"] for g in w.got)
            checked, urgent = checked + w.checked, urgent + w.urgent
            w.store.close()
    assert loud > SEEDS and checked > SEEDS and urgent > SEEDS / 2    # (the orders do reach what is checked)
