"""The NixOS station sets up a wired card that lost its address or gateway (deploy/station/nixos/netheal.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("nixos_netheal", ROOT / "deploy/station/nixos/netheal.py")
netheal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(netheal)

UP = netheal.Card(True, 1, True, False)
LOST = netheal.Card(True, 1, False, False)
OUT = netheal.Card(False, 2, False, False)
RECONFIGURE = ("networkctl", "reconfigure", "eth0")
RESTART = ("systemctl", "restart", "systemd-networkd.service")


def healer():
    done, said = [], []
    h = netheal.Healer(180, act=lambda *a: done.append((h.now, a)), log=said.append)

    def run(start, end, cards, other=False):
        for t in range(start, end, 15):
            h.now = t
            h.turn(t, cards, other)

    return run, done, said


def test_a_working_card_is_never_touched():
    run, done, said = healer()
    run(0, 36000, {"eth0": UP})
    assert not done and not said


def test_growing_waits_card_first_then_the_network_service():
    run, done, _ = healer()
    run(0, 60, {"eth0": UP})
    run(60, 15000, {"eth0": LOST})
    assert [a for _, a in done[:5]] == [RECONFIGURE, RECONFIGURE, RESTART, RECONFIGURE, RESTART]
    at = [t for t, _ in done]
    assert [b - a for a, b in zip([60, *at], at)][:7] == [180, 300, 600, 1200, 2400, 3600, 3600]
    assert not any("reboot" in a for _, a in done)


def test_back_again_starts_over():
    run, done, said = healer()
    run(0, 60, {"eth0": UP})
    run(60, 300, {"eth0": LOST})
    run(300, 360, {"eth0": UP})
    assert said[-1] == "network: eth0 has its address and gateway again"
    run(360, 600, {"eth0": LOST})
    assert [t for t, _ in done] == [240, 540]


def test_no_cable_nothing_done_and_the_link_is_said():
    run, done, said = healer()
    run(0, 60, {"eth0": UP})
    run(60, 7200, {"eth0": OUT})
    assert not done and said == ["<4>network: eth0 link is DOWN (changed 1 times)"]


def test_a_second_network_without_a_gateway_is_left_alone():
    run, done, _ = healer()
    run(0, 7200, {"eth0": UP, "eth1": LOST})
    run(7200, 14400, {"eth1": LOST}, other=True)                # (eth0 gone, Wi-Fi works)
    assert not done


def test_while_something_else_works_the_network_service_stays():
    run, done, _ = healer()
    run(0, 60, {"eth0": UP})
    run(60, 15000, {"eth0": LOST}, other=True)
    assert done and {a for _, a in done} == {RECONFIGURE}


def test_never_an_address_and_nothing_else_works():
    run, done, _ = healer()
    run(0, 300, {"eth0": LOST})
    assert [a for _, a in done] == [RECONFIGURE]


def test_losing_ipv4_counts_though_ipv6_stays():
    run, done, _ = healer()
    run(0, 60, {"eth0": netheal.Card(True, 1, True, True)})
    run(60, 300, {"eth0": netheal.Card(True, 1, False, True)})
    assert done


def test_with_ipv6_still_working_the_card_is_set_up_twice_at_most():
    run, done, _ = healer()
    run(0, 60, {"eth0": netheal.Card(True, 1, True, True)})
    run(60, 36000, {"eth0": netheal.Card(True, 1, False, True)})
    assert [a for _, a in done] == [RECONFIGURE, RECONFIGURE]


def test_a_gateway_among_several_ways(tmp_path):
    (tmp_path / "eth0/device").mkdir(parents=True)
    (tmp_path / "eth0/carrier").write_text("1")
    several = [{"dst": "default", "nexthops": [{"dev": "eth0", "gateway": "x"}, {"dev": "eth0", "gateway": "y"}]}]
    cards, _ = netheal.look(tmp_path, lambda *a: several if a[0] == "-6" else [] if a[0] == "-4" else [
        {"ifname": "eth0", "addr_info": [{"family": "inet6", "scope": "global"}]}])
    assert cards["eth0"].v6


def test_looking(tmp_path):
    for name, extra in (("eth0", "device"), ("enp9", "device"), ("eth7", None), ("wlan0", "device")):
        d = tmp_path / name
        d.mkdir()
        (d / "carrier").write_text("1\n")
        (d / "carrier_changes").write_text("3\n")
        if extra:
            (d / extra).mkdir()

    def ip(*args):
        if args[0] == "addr":
            return [{"ifname": "eth0", "addr_info": [{"family": "inet", "scope": "global"}]},
                    {"ifname": "enp9", "addr_info": [{"family": "inet", "scope": "link"}]}]
        return [{"dev": "eth0", "gateway": "x"}, {"dev": "wlan0", "gateway": "x"}] if args[0] == "-4" else []

    cards, other = netheal.look(tmp_path, ip)
    assert cards == {"eth0": netheal.Card(True, 3, True, False), "enp9": netheal.Card(True, 3, False, False)} and other
