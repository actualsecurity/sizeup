"""sizeup-network.service: a wired card with its cable in that has no address or gateway is set up afresh.

After some minutes `networkctl reconfigure` for that card, later also a restart of systemd-networkd, with growing waits. Never
a restart of the PC. It looks only at the card's own address and gateway: an internet outage beyond the gateway changes
nothing. A card with both is never touched, nor is Wi-Fi; networkd is restarted only when nothing at all has a gateway.
It also says when a card's link goes down and up. Standard library only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

SYS = Path("/sys/class/net")
FIRST_S = 180.0                                  # how long a card may be without, before the first try
WAITS = (1, 5 / 3, 10 / 3, 20 / 3, 40 / 3, 20)   # ... and before each next one, in those (3 min to 1 h)
LOOK_S = 15.0


class Card(NamedTuple):
    link: bool                  # the cable is in and the other end is there
    changes: int                # how often the link went down or up
    v4: bool                    # an address and a gateway
    v6: bool


def ip(*args: str) -> list:
    r = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, timeout=20, check=True)
    return json.loads(r.stdout or "[]")


def look(sys_net: Path = SYS, run=ip) -> tuple[dict[str, Card], bool]:
    """The wired cards, and whether anything else (Wi-Fi) has a gateway."""
    addresses = {a.get("ifname"): a.get("addr_info") or [] for a in run("addr", "show")}
    routes = {f: {hop.get("dev") for r in run(f, "route", "show", "default")
                  for hop in (r, *(r.get("nexthops") or [])) if hop.get("gateway")} for f in ("-4", "-6")}
    cards = {}
    for d in sys_net.glob("e*"):                 # (the names machine.nix sets up)
        if not (d / "device").exists() or (d / "wireless").exists() or (d / "phy80211").exists():
            continue
        try:
            link = (d / "carrier").read_text().strip() == "1"
        except OSError:                          # (the card is switched off)
            link = False
        try:
            changes = int((d / "carrier_changes").read_text())
        except (OSError, ValueError):
            changes = 0
        has = {a.get("family") for a in addresses.get(d.name, []) if a.get("scope") == "global" and not a.get("tentative")}
        cards[d.name] = Card(link, changes, "inet" in has and d.name in routes["-4"], "inet6" in has and d.name in routes["-6"])
    return cards, any(dev not in cards for devs in routes.values() for dev in devs)


def command(*args: str) -> None:
    subprocess.run(list(args), timeout=60, check=False)


class Healer:
    def __init__(self, first: float = FIRST_S, act=command, log=print):
        self.first, self.act, self.log = first, act, log
        self.cards: dict[str, dict] = {}

    def turn(self, now: float, cards: dict[str, Card], other: bool) -> None:
        for name in [n for n in self.cards if n not in cards]:
            del self.cards[name]
            self.log(f"<4>network: {name} is gone (the system no longer has this card)")
        # (a card has a gateway when it has v4; v6 alone counts only where v4 was never seen)
        good = {n for n, c in cards.items() if c.v4 or (c.v6 and not self.cards.get(n, {}).get("v4"))}
        restarted = False
        for name, c in cards.items():
            s = self.cards.setdefault(name, {"had": False, "v4": False, "since": None, "step": 0, "link": None, "changes": 0})
            if s["link"] is not None and (c.link, c.changes) != (s["link"], s["changes"]):
                times = max(0, c.changes - s["changes"])
                self.log(f"<4>network: {name} link is {'up' if c.link else 'DOWN'} (changed {times} times)")
            s["link"], s["changes"] = c.link, c.changes
            if name in good:
                if s["step"]:
                    self.log(f"network: {name} has its address and gateway again")
                s.update(had=True, v4=s["v4"] or c.v4, since=None, step=0)
                continue
            # no cable; or it never had a gateway and something else has one (a second, local network)
            if not c.link or not (s["had"] or not (good or other)):
                s["since"] = None
                continue
            if c.v6 and s["step"] >= 2:          # (the station still has a way out: not cut again and again)
                continue
            if s["since"] is None:
                s["since"] = now
            if now - s["since"] < self.first * WAITS[min(s["step"], len(WAITS) - 1)]:
                continue
            minutes = round((now - s["since"]) / 60)
            said = f"<4>network: {name} has had no address or gateway for {minutes} min with the cable in"
            if s["step"] >= 2 and s["step"] % 2 == 0 and not (good or other):
                if not restarted:
                    self.log(f"{said}: restarting the network service")
                    self.act("systemctl", "restart", "systemd-networkd.service")
                    restarted = True
            else:
                self.log(f"{said}: setting the card up afresh")
                self.act("networkctl", "reconfigure", name)
            s["since"], s["step"] = now, s["step"] + 1


def main() -> int:
    first = float(os.environ.get("SIZEUP_NET_WAIT_S", FIRST_S))          # (test.nix waits less)
    healer = Healer(first, log=lambda m: print(m, flush=True))
    while True:
        try:
            healer.turn(time.monotonic(), *look())
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            print(f"<4>network: not looked at: {type(e).__name__}", file=sys.stderr, flush=True)
        time.sleep(min(LOOK_S, first / 4))


if __name__ == "__main__":
    sys.exit(main())
