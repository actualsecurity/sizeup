"""Wi-Fi on the NixOS station's own screen (deploy/station/nixos/screen/): iwd's files, the trial and the words. The real
thing, with an access point, runs in virtual machines on GitHub (test-wifi.nix)."""

from __future__ import annotations

import importlib.util
import json
import os
import pty
import select
import subprocess
import sys
import termios
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NIXOS = ROOT / "deploy" / "station" / "nixos"

spec = importlib.util.spec_from_file_location("screen_wifi", NIXOS / "screen" / "screen.py")
screen = importlib.util.module_from_spec(spec)
was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
spec.loader.exec_module(screen)
sys.dont_write_bytecode = was
net, wifi = screen.netcheck, screen.wifi

SECRET = "pretend secret 42"
WIRED = {"name": "eth0", "mac": "02:00:00:00:00:01", "wifi": False, "cable": True, "addresses": ["192.0.2.10/24"], "addresses6": []}
RADIO = {"name": "wlan0", "mac": "02:00:00:00:00:02", "wifi": True, "cable": False, "addresses": [], "addresses6": []}
NO_CABLE = {**WIRED, "cable": False, "addresses": []}
JOINED = {**RADIO, "cable": True, "addresses": ["192.0.2.20/24"]}


@pytest.fixture
def station(tmp_path, monkeypatch):
    """A PC with a wired and a Wi-Fi card; what is run is noted, not run."""
    ran: list[tuple] = []
    monkeypatch.setattr(wifi, "IWD", tmp_path / "iwd")
    monkeypatch.setattr(wifi, "LOOKING", tmp_path / "run" / "wifi-looking")
    monkeypatch.setattr(net, "TRIAL", tmp_path / "net" / "trial.json")
    monkeypatch.setattr(net, "FIXED", tmp_path / "fixed")
    monkeypatch.setattr(net, "cards", lambda: [NO_CABLE, RADIO])
    monkeypatch.setattr(wifi, "command", lambda *argv, **kw: ran.append(argv) or "")
    return ran


def files() -> dict:
    return {p.name: p.read_text() for p in wifi.IWD.iterdir()} if wifi.IWD.is_dir() else {}


def join(name="Home", password=SECRET, why="", hidden=False, kind="psk", hub=True) -> str:
    """"" when it is kept, else what the screen says."""
    kept, words = net.set_wifi(name, kind, password, hidden, tried=lambda *a: why, reaches=lambda: hub)
    return "" if kept else words


@pytest.mark.parametrize("name,kind,file", [
    ("Station 2_east-wing", "psk", "Station 2_east-wing.psk"), ("Cafe", "open", "Cafe.open"),
    ("Bay's Wi-Fi", "psk", "=42617927732057692d4669.psk"), ("../up", "psk", "=2e2e2f7570.psk"),
    ("Café", "open", "=436166c3a9.open"), ("a\x1bb", "psk", "=611b62.psk"),
])
def test_iwds_file_names(name, kind, file):
    assert wifi.file_name(name, kind) == file and wifi.name_of(file) == name and wifi.SAVED.fullmatch(file)


def test_names_and_kinds_that_are_refused():
    for name, kind in (("", "psk"), ("x" * 33, "psk"), ("é" * 17, "psk"), ("a\0b", "psk"), ("Corp", "8021x"), ("Old", "wep")):
        with pytest.raises(ValueError):
            wifi.file_name(name, kind)


def test_a_strangers_name_cannot_steer_the_terminal():
    assert wifi.shown("a\x1b[2Jb\r\n\x07\x9b\u202ec") == "a?[2Jb?????c"


def test_what_goes_in_the_file():
    assert wifi.contents("psk", "eight ch", False) == "[Security]\nPassphrase=eight ch\n"
    assert wifi.contents("psk", " lead\\back ", False) == "[Security]\nPassphrase=\\slead\\\\back \n"
    assert wifi.contents("psk", "aB" * 32, True) == f"[Security]\nPreSharedKey={'aB' * 32}\n[Settings]\nHidden=true\n"
    assert wifi.contents("open", "", False) == ""
    for bad in ("", "seven77", "x" * 64, "line\nbreak!", "tab\there!!", "pässword-long"):
        with pytest.raises(ValueError) as e:
            wifi.contents("psk", bad, False)
        assert not bad or bad not in str(e.value)


def test_a_joined_network_is_kept_in_one_file_only_root_reads(station):
    assert join() == ""
    assert files() == {"Home.psk": f"[Security]\nPassphrase={SECRET}\n"}
    assert (wifi.IWD / "Home.psk").stat().st_mode & 0o777 == 0o600 and wifi.IWD.stat().st_mode & 0o777 == 0o700
    assert not net.TRIAL.exists()
    assert join("Other") == "" and list(files()) == ["Other.psk"]                      # one network, not a collection


def test_the_password_is_nowhere_but_in_iwds_file(station, tmp_path, capfd):
    assert join() == ""
    marker = []
    assert net.set_wifi("Home", "psk", SECRET + "x", tried=lambda *a: marker.append(net.TRIAL.read_text()) or "no") == \
        (False, "no. Put back as before.")
    assert SECRET not in marker[0] and not any(SECRET in a for argv in station for a in argv)
    assert SECRET not in "".join(os.environ.values()) and SECRET not in "".join(capfd.readouterr())
    assert [p for p in tmp_path.rglob("*") if p.is_file() and SECRET in p.read_text()] == [wifi.IWD / "Home.psk"]


@pytest.mark.parametrize("new", ["Home", "Neighbour"])          # another password for the same one, or another network
def test_a_failed_try_puts_back_what_was_there(station, new):
    assert join() == ""
    before = files()
    assert join(new, "another password", why="nope") == "nope. Put back as before."
    assert files() == before and not net.TRIAL.exists()
    assert station[-1] == ("systemctl", "restart", "iwd.service")


def test_a_failed_first_try_leaves_iwd_off_and_nothing_behind(station):
    assert join(why="nope") == "nope. Put back as before." and files() == {}
    assert ("systemctl", "restart", "iwd.service") not in station and ("systemctl", "stop", "iwd.service") in station


@pytest.mark.parametrize("new", ["Home", "Guest"])
def test_a_network_without_the_hub_never_replaces_a_saved_one(station, new):
    assert join() == ""
    before = files()
    assert join(new, "another password", hub=False) == f"Joined, but {net.NO_HUB}. Put back as before."
    assert files() == before and not net.TRIAL.exists() and station[-1] == ("systemctl", "restart", "iwd.service")


def test_with_none_saved_it_is_kept_and_said(station):
    got = net.set_wifi("Guest", "open", "", tried=lambda *a: "", reaches=lambda: False)
    assert got == (True, f"Kept, but {net.NO_HUB}.") and list(files()) == ["Guest.open"] and not net.TRIAL.exists()
    net.forget_wifi()
    assert net.set_wifi("Guest", "open", "", tried=lambda *a: "", reaches=lambda: True) == (True, "Kept.")


@pytest.mark.parametrize("where", ["tried", "reaches"])
def test_an_error_during_a_try_puts_back_too(station, where):
    assert join() == ""
    before = files()

    def breaks(*a):
        raise OSError("gone")

    with pytest.raises(OSError):
        net.set_wifi("Neighbour", "psk", "another password", **{"tried": lambda *a: "", "reaches": lambda: True, where: breaks})
    assert files() == before and not net.TRIAL.exists()


def test_a_disk_error_while_putting_back_keeps_the_way_back(station, monkeypatch):
    assert join() == ""
    before, real = files(), wifi.put_back

    def full(*a):
        raise OSError("no space")

    monkeypatch.setattr(wifi, "put_back", full)
    with pytest.raises(OSError):
        join("Neighbour", "another password", why="nope")
    assert net.TRIAL.exists() and "Home.psk.before" in files()
    with pytest.raises(OSError):                                         # (and nothing else is tried over it)
        join("Third", "another password")
    monkeypatch.setattr(wifi, "put_back", real)
    assert net.revert_trial() and files() == before and not net.TRIAL.exists()


def test_the_hub_is_asked_over_wifi_itself(station, monkeypatch):
    asked, answers = [], iter(["blocked", "certificate", "ok"])
    clock = iter(range(0, 10_000, 10))
    monkeypatch.setattr(net.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(net.time, "sleep", lambda s: None)
    monkeypatch.setattr(net, "cards", lambda: [WIRED, JOINED])
    monkeypatch.setattr(wifi, "command", lambda *a, **kw: asked.append(a) or "hub: 198.51.100.7 -- link: wlan0\n     198.51.100.8\n")
    monkeypatch.setattr(net, "probe", lambda *a: asked.append(a) or next(answers, "blocked"))
    assert net.over_wifi() and "--interface=wlan0" in asked[0]
    assert asked[1] == (net.HUB, 443, "198.51.100.7", "wlan0") and asked[2][2] == "198.51.100.8"
    assert not net.over_wifi()                                           # (only "blocked" from here on)
    monkeypatch.setattr(net, "cards", lambda: [WIRED, RADIO])
    asked.clear()
    assert not net.over_wifi() and not asked                             # never over the cable instead


def test_a_card_is_bound_before_it_connects(monkeypatch):
    did = []

    class Sock:
        def settimeout(self, s): pass
        def setsockopt(self, *a): did.append(a[2])
        def connect(self, where): did.append(where); raise OSError("no way")
        def close(self): did.append("closed")

    monkeypatch.setattr(net.socket, "SO_BINDTODEVICE", 25, raising=False)
    monkeypatch.setattr(net.socket, "socket", Sock)
    assert net.probe(net.HUB, 443, "198.51.100.7", "wlan0") == "blocked"
    assert did == [b"wlan0", ("198.51.100.7", 443), "closed"]


def test_wifi_that_stays_away_gets_iwd_started_afresh(station, tmp_path, monkeypatch):
    monkeypatch.setattr(net, "AWAY", tmp_path / "run" / "wifi-away")
    again = ("systemctl", "restart", "iwd.service")
    joined = {"connected": False}
    monkeypatch.setattr(wifi, "state", lambda: joined)
    assert not net.rejoin() and not net.AWAY.exists()                    # none saved
    assert join() == ""
    wifi.done_looking(["wlan0"])                                         # (as the screen does)
    station.clear()
    assert not net.rejoin() and net.AWAY.exists() and station == []      # once is not enough
    assert net.rejoin() and station == [again] and not net.AWAY.exists()
    assert not net.rejoin()
    joined["connected"] = True
    monkeypatch.setattr(net, "cards", lambda: [NO_CABLE, JOINED])
    assert not net.rejoin() and not net.AWAY.exists()                    # back: counted afresh
    monkeypatch.setattr(net, "cards", lambda: [NO_CABLE, {**JOINED, "addresses": []}])
    assert not net.rejoin() and net.rejoin()                             # joined, but without an address
    for busy in (net.TRIAL, wifi.LOOKING):                               # somebody is at the screen
        busy.parent.mkdir(parents=True, exist_ok=True)
        busy.touch()
        assert not net.rejoin() and not net.rejoin() and not net.AWAY.exists()
        busy.unlink()
    wifi.somebody()
    os.utime(wifi.LOOKING, (1, 1))                                       # who walked away from a question stops nothing
    assert not net.rejoin() and net.rejoin()


def test_a_try_that_could_not_be_put_back_is_put_back_later(station, tmp_path, monkeypatch):
    monkeypatch.setattr(net, "AWAY", tmp_path / "run" / "wifi-away")
    assert join() == ""
    before, real = files(), wifi.put_back

    def full(*a):
        raise OSError("no space")

    def looks(*a):                                                       # the timer in the middle of a slow try
        os.utime(wifi.LOOKING)
        assert not net.rejoin() and net.TRIAL.exists()
        return "nope"

    monkeypatch.setattr(wifi, "put_back", full)
    with pytest.raises(OSError):
        net.set_wifi("Neighbour", "psk", "another password", tried=looks)
    monkeypatch.setattr(wifi, "put_back", real)
    wifi.done_looking(["wlan0"])
    station.clear()
    assert net.rejoin() and files() == before and not net.TRIAL.exists()
    assert station[-1] == ("systemctl", "restart", "iwd.service")
    net.TRIAL.write_text(json.dumps({"old": None}))                      # a fixed address is being tried: not ours
    assert not net.rejoin() and net.TRIAL.exists()


def test_the_cable_comes_first_for_names_too():
    machine = (NIXOS / "machine.nix").read_text()
    assert 'networkConfig = { DHCP = "yes"; Domains = "~."; }' in machine
    assert "Domains=~." in net.network("02:00:00:00:00:01", "192.0.2.20/24", "192.0.2.1", ["192.0.2.53"]).splitlines()
    assert 'networkConfig = { DHCP = "ipv4"; IPv6AcceptRA = false; }' in machine and "Blacklist.MaximumTimeout" in machine


@pytest.mark.parametrize("new", ["Home", "Neighbour"])
def test_a_power_cut_during_a_try_puts_back(station, new):
    assert join() == ""
    before = files()

    class Cut(BaseException):
        pass

    real, net.revert_trial = net.revert_trial, lambda: False           # (nothing more runs when the power goes)

    def cut(*a):
        raise Cut

    try:
        with pytest.raises(Cut):
            net.set_wifi(new, "psk", "another password", tried=cut)
    finally:
        net.revert_trial = real
    assert net.TRIAL.exists() and files() != before
    assert net.revert_trial() and files() == before and not net.TRIAL.exists() and not net.revert_trial()


def test_a_damaged_marker_touches_no_file_outside(station, tmp_path):
    assert join() == ""
    (tmp_path / "keep").write_text("mine")
    net.TRIAL.write_text(json.dumps({"wifi": "../keep", "kept": ["../keep"]}))
    assert net.revert_trial() and (tmp_path / "keep").read_text() == "mine" and list(files()) == ["Home.psk"]
    net.TRIAL.write_text(json.dumps({"wifi": "Home.psk"}))
    assert not net.revert_trial() and list(files()) == ["Home.psk"]


def test_forgetting(station):
    assert join() == ""
    (wifi.IWD / ".known_network.freq").write_text("x")
    station.clear()
    net.forget_wifi()
    assert files() == {} and ("systemctl", "stop", "iwd.service") in station
    assert not [a for a in station if a[:2] in (("systemctl", "start"), ("systemctl", "restart"))]


def test_looking_leaves_iwd_off_when_nothing_is_saved(station, monkeypatch):
    monkeypatch.setattr(wifi, "networks", lambda: [])
    wifi.look()
    assert wifi.LOOKING.exists() and station[-1] == ("systemctl", "start", "iwd.service")
    wifi.done_looking(["wlan0"])
    assert not wifi.LOOKING.exists() and ("systemctl", "stop", "iwd.service") in station
    assert join() == ""
    station.clear()
    wifi.done_looking(["wlan0"])
    assert station == []


def bus(state="disconnected", connected="", scanning=False, on_air=(("Home", "psk", -4000),)):
    """iwd as busctl prints it."""
    v = lambda x: {"type": "s", "data": x}                                                     # noqa: E731
    objects = {"/s": {wifi.STATION: {"State": v(state), "Scanning": v(scanning), "ConnectedNetwork": v(connected)}}}
    for i, (name, kind, _) in enumerate(on_air):
        objects[f"/n{i}"] = {wifi.NET: {"Name": v(name), "Type": v(kind)}}
    ordered = [[f"/n{i}", signal] for i, (_, _, signal) in enumerate(on_air)]

    def command(*argv, **kw):
        if argv[-1] == "GetManagedObjects":
            return json.dumps({"data": [objects]})
        if argv[-1] == "GetOrderedNetworks":
            return json.dumps({"data": [ordered]})
        return ""

    return command


def test_the_list_is_strongest_first(station, monkeypatch):
    monkeypatch.setattr(wifi.time, "sleep", lambda s: None)
    monkeypatch.setattr(wifi, "command", bus(on_air=(("Weak", "open", -8000), ("Strong", "psk", -3000), ("Corp", "8021x", -5000))))
    assert [(n["name"], n["kind"]) for n in wifi.networks()] == [("Strong", "psk"), ("Corp", "8021x"), ("Weak", "open")]
    monkeypatch.setattr(wifi, "command", lambda *a, **kw: "not json")
    assert wifi.networks() == [] and wifi.objects() == {}


@pytest.mark.parametrize("air,code", [
    ({}, "wifi-password"), ({"on_air": ()}, "wifi-not-found"), ({"on_air": (), "scanning": True}, "wifi-looking"),
    ({"state": "connecting"}, "wifi-joining"), ({"state": "connected", "connected": "/n0"}, "wifi-joining"),
])
def test_what_is_wrong_with_wifi_when_there_is_no_cable(station, monkeypatch, air, code):
    assert join() == ""
    monkeypatch.setattr(wifi, "command", bus(**air))
    got, words = net.diagnose([NO_CABLE, RADIO], lambda: False, lambda *a: "ok", wifi.state)
    assert got == code and len(words) <= 80 and "Home" not in words


def test_working_wifi_without_a_cable_is_not_a_fault(station):
    ok = (lambda: False, lambda *a: "ok")
    assert net.diagnose([NO_CABLE, JOINED], *ok) == ("", "")
    assert net.diagnose([WIRED, RADIO], *ok) == ("", "")
    assert net.diagnose([NO_CABLE, JOINED], lambda: True, ok[1])[0] == "portal"
    assert net.diagnose([NO_CABLE, {**JOINED, "addresses": []}], *ok) == \
        ("no-address", "No address: Wi-Fi is connected, the network gave none")
    assert net.diagnose([NO_CABLE, RADIO], *ok)[1] == "No network: plug in a cable, or type N for Wi-Fi"
    assert net.diagnose([NO_CABLE], *ok)[1] == "No network: check the cable"


def test_the_try_says_why(station, monkeypatch):
    clock = iter(range(0, 10_000, 10))
    monkeypatch.setattr(net.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(net.time, "sleep", lambda s: None)
    there = {"found": True, "connected": False}
    for saved, cards, kind, want in (
            ({"found": False, "connected": False}, [RADIO], "psk", "That network was not found"),
            (there, [RADIO], "psk", "It did not let this PC in: check the password"),
            (there, [RADIO], "open", "It did not let this PC in"),
            ({"found": True, "connected": True}, [{**JOINED, "addresses": []}], "psk", "Joined, but the network gave no address"),
            ({"found": True, "connected": True}, [WIRED, JOINED], "psk", "")):
        monkeypatch.setattr(wifi, "state", lambda s=saved: s)
        monkeypatch.setattr(net, "cards", lambda c=cards: c)
        assert net.joined("Home", kind) == want


def test_the_cards(tmp_path, monkeypatch):
    for name, carrier in (("enp1s0", "1"), ("wlan0", "0"), ("lo", "1")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "carrier").write_text(carrier)
        (tmp_path / name / "address").write_text("02:00:00:00:00:09")
    monkeypatch.setattr(net, "SYS", tmp_path)
    monkeypatch.setattr(net, "ip_json", lambda *a: [])
    got = net.cards()
    assert [(c["name"], c["wifi"], c["cable"]) for c in got] == [("enp1s0", False, True), ("wlan0", True, False)]
    assert net.describe(got, True) == ["Card 02:00:00:00:00:09   no address", "Wi-Fi 02:00:00:00:00:09   not connected"]


def test_a_fixed_address_is_never_the_wifi_cards(station, monkeypatch):
    monkeypatch.setattr(net, "cards", lambda: [NO_CABLE, JOINED])
    with pytest.raises(ValueError, match="cable"):
        net.set_fixed("192.0.2.30/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)


@pytest.fixture
def menu(station, monkeypatch):
    typed, hidden, tried = [], [], []
    monkeypatch.setattr(wifi, "look", lambda: [{"name": "Home\x1b[2J", "kind": "psk"}, {"name": "Guest", "kind": "open"},
                                               {"name": "Corp", "kind": "8021x"}])
    monkeypatch.setattr(net, "set_wifi", lambda *a: tried.append(a) or (True, "Kept."))
    monkeypatch.setattr(screen, "ask", lambda q: typed.pop(0))
    monkeypatch.setattr(screen, "ask_hidden", lambda q: hidden.pop(0))
    return typed, hidden, tried


@pytest.mark.parametrize("line,password,want", [
    ("1", SECRET, ("Home\x1b[2J", "psk", SECRET, False)), ("2", None, ("Guest", "open", "", False)),
    ("Back room", SECRET, ("Back room", "psk", SECRET, True)), ("Back room", "", ("Back room", "open", "", True)),
    ("3", None, None), ("9", None, None), ("", None, None),
])
def test_choosing_on_the_screen(menu, capsys, line, password, want):
    typed, hidden, tried = menu
    typed.append(line)
    if password is not None:
        hidden.append(password)
    assert screen.wifi_menu() is bool(line)
    out = capsys.readouterr().out
    assert tried == ([want] if want else []) and "Home?[2J" in out and "Home\x1b" not in out and SECRET not in out
    assert "not supported yet" in out


def test_a_password_is_not_shown_as_it_is_typed():
    main, sub = pty.openpty()
    code = (f"import sys; sys.path.insert(0, {str(NIXOS / 'screen')!r}); import screen; "
            "got = screen.ask_hidden('Password: '); print('got', len(got))")
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stdin=sub, stdout=sub, stderr=subprocess.PIPE)
    seen = b""

    def until(words):
        nonlocal seen
        while words not in seen:
            assert select.select([main], [], [], 20)[0], seen
            seen += os.read(main, 1000)

    until(b"Password: ")
    os.write(main, SECRET.encode() + b"\n")
    until(b"got 17")
    assert p.wait(20) == 0 and SECRET.encode() not in seen and p.stderr.read() == b""
    assert termios.tcgetattr(sub)[3] & termios.ECHO
    os.close(sub)
    os.close(main)
    p.stderr.close()


def test_nothing_starts_before_a_network_is_chosen():
    machine = (NIXOS / "machine.nix").read_text()
    assert f'"|{wifi.LOOKING}"' in machine
    assert all(f'"|{wifi.IWD}/*.{kind}"' in machine for kind in ("psk", "open"))
