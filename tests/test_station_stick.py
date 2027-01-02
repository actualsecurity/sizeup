"""The NixOS station's USB stick and screen (deploy/station/nixos/stick, .../screen): the one question, the network
checks and settings, the password and keys. The install itself runs in a virtual PC on GitHub
(.github/workflows/station-nixos.yml)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import select
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NIXOS = ROOT / "deploy" / "station" / "nixos"


def load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_") + "_usb", path)
    mod = importlib.util.module_from_spec(spec)
    was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = was
    return mod


ask = load(NIXOS / "stick" / "install.py")
screen = load(NIXOS / "screen" / "screen.py")
net = screen.netcheck
vm = load(ROOT / ".github" / "scripts" / "station-stick-test.py")


GB = 1000 ** 3


def disk(name: str, gb: int = 500, tran: str | None = "sata", **kw) -> dict:
    return {"name": name, "path": f"/dev/{name}", "type": "disk", "size": gb * GB, "model": "Invented Disk",
            "serial": f"SN-{name}", "tran": tran, "rm": False, "ro": False, **kw}


TREE = [
    disk("sda", 8, "usb", rm=True, children=[{"name": "sda1", "type": "part", "mountpoints": ["/iso"]}]),
    disk("sdb", 2000, "usb"),                                                  # a USB drive left plugged in
    disk("nvme0n1", 500, "nvme", children=[{"name": "nvme0n1p3", "type": "part", "fstype": "ntfs"}]),
    disk("sdc", 16),                                                           # too small
    disk("zram0", 64, None),
    disk("sdd", 1000),
    {"name": "loop0", "type": "loop", "size": 100 * GB},
]


CARD = {"name": "eth0", "mac": "02:00:00:00:00:01", "cable": True, "addresses": ["192.0.2.10/24"], "addresses6": []}


def diagnose(card=CARD, portal=False, **hosts) -> tuple[str, str]:
    return net.diagnose([card] if card else [], lambda: portal,
                        lambda host, port: hosts.get(host.split(".")[-2].replace("-", "_"), hosts.get("all", "ok")))


def test_the_stick_and_usb_drives_are_never_offered():
    assert [d["name"] for d in ask.candidates(TREE)] == ["nvme0n1", "sdd"]
    # the installer running from a disk that doesn't call itself USB
    assert ask.candidates([disk("sde", children=[{"name": "sde1", "type": "part", "mountpoints": ["/iso"]}])]) == []


def test_one_disk_takes_erase_several_take_a_number():
    one, two = ask.candidates(TREE)[:1], ask.candidates(TREE)
    assert ask.answer(" ERASE ", one) is one[0]
    for wrong in ("", "yes", "y", "erase it", "erase 2", "1"):
        assert ask.answer(wrong, one) is None, wrong
    assert ask.answer("erase 2", two)["name"] == "sdd"
    for wrong in ("erase", "erase 0", "erase 3", "2", "yes"):
        assert ask.answer(wrong, two) is None, wrong
    text = ask.screen(two, "abc1234def5678")
    assert "Network card: 02:00:00:00:00:01" in ask.screen(two, "abc", ["02:00:00:00:00:01"])
    assert "stick made from abc1234def56" in text and "1.  500 GB  Invented Disk" in text and "now has: Windows" in text


def test_each_kind_of_network_trouble_is_told_apart():
    assert diagnose() == ("", "")
    assert diagnose(None)[0] == "no-card"
    assert diagnose({**CARD, "cable": False})[0] == "no-cable"
    assert diagnose({**CARD, "addresses": []})[0] == "no-address"
    assert diagnose(portal=True)[0] == "portal"
    assert diagnose(nixos="blocked") == ("blocked", "Blocked: this network does not let cache.nixos.org through")
    code, words = diagnose(actualsecurity="certificate")
    assert code == "certificate" and "sizeup.actualsecurity.org is not the site's own" in words
    assert diagnose(all="certificate")[0] == "certificate"
    assert diagnose(all="clock")[0] == "clock"
    assert diagnose(all="name")[0] == "dns"
    assert diagnose(all="blocked")[0] == "no-internet"
    code, words = diagnose(actualsecurity="challenge")
    assert code == "challenge" and "Cloudflare is blocking this station" in words
    assert diagnose(actualsecurity="challenge", nixos="blocked")[0] == "blocked"
    for _, words in (diagnose(all="certificate"), diagnose(all="blocked"), diagnose(portal=True),
                     diagnose(nixos="blocked")):
        assert len(words) <= 110


def test_a_certificate_is_never_accepted_and_checking_never_turned_off():
    for p in [*(NIXOS / "stick").iterdir(), *(NIXOS / "screen").iterdir()]:
        if p.is_file():
            text = p.read_text()
            for bad in ("CERT_NONE", "_create_unverified", "check_hostname = False", "--insecure", "curl -k",
                        "sslVerify", "NO_SSL_VERIFY", "update-ca-certificates"):
                assert bad not in text, (p.name, bad)


def test_the_probe_says_certificate_not_blocked(monkeypatch):
    class Sock:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Context:
        def __init__(self, code):
            self.code = code

        def wrap_socket(self, s, server_hostname):
            e = net.ssl.SSLCertVerificationError("invented")
            e.verify_code = self.code
            raise e

    monkeypatch.setattr(net.socket, "create_connection", lambda *a, **kw: Sock())
    for code, want in ((19, "certificate"), (20, "certificate"), (9, "clock"), (10, "clock")):
        monkeypatch.setattr(net.ssl, "create_default_context", lambda code=code: Context(code))
        assert net.probe("example.invalid", 443) == want


@pytest.mark.parametrize("answer,want", [
    (b"HTTP/1.1 403 Forbidden\r\nCF-Mitigated: challenge\r\nContent-Type: text/html\r\n\r\n<html>", True),
    (b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/html\r\n\r\ncf-mitigated: challenge\r\n", False),     # in the page's text
    (b"HTTP/1.1 401 Unauthorized\r\n\r\n{}", False), (b"", False)])
def test_a_bot_challenge_is_read_from_the_answers_header(answer, want):
    class Tls:
        sent, left = b"", answer

        def sendall(self, data):
            self.sent += data

        def recv(self, n):                      # (a header cut in two)
            part, self.left = self.left[:30], self.left[30:]
            return part

    t = Tls()
    assert net.challenged(t) is want
    assert t.sent.startswith(b"GET /api/station/hello HTTP/1.1\r\nHost: ") and b"Authorization" not in t.sent


@pytest.fixture
def netfiles(tmp_path, monkeypatch):
    for name in ("FIXED", "TRIAL", "CHRONY"):
        monkeypatch.setattr(net, name, tmp_path / name.lower())
    monkeypatch.setattr(net, "cards", lambda: [CARD])
    monkeypatch.setattr(net, "apply", lambda: True)
    monkeypatch.setattr(net.subprocess, "run", lambda *a, **kw: None)
    return tmp_path


def test_a_fixed_address_is_tried_and_put_back_when_it_does_not_work(netfiles):
    assert net.set_fixed("192.0.2.20/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)
    assert net.FIXED.read_text().splitlines() == [
        "[Match]", f"MACAddress={CARD['mac']}", "", "[Network]", "DHCP=no", "Address=192.0.2.20/24", "Gateway=192.0.2.1",
        "DNS=192.0.2.53", "Domains=~."]
    assert not net.TRIAL.exists()
    before = net.FIXED.read_text()
    assert not net.set_fixed("198.51.100.5/24", "198.51.100.1", "198.51.100.1", tried=lambda: False)
    assert net.FIXED.read_text().strip() == before.strip() and not net.TRIAL.exists()
    net.set_auto()
    assert not net.FIXED.exists()
    assert not net.set_fixed("198.51.100.5/24", "198.51.100.1", "198.51.100.1", tried=lambda: False)
    assert not net.FIXED.exists()                          # back to automatic, as before


def test_a_setting_being_tried_when_the_power_went_is_taken_out(netfiles):
    net.TRIAL.write_text(json.dumps({"old": None}))
    net.FIXED.write_text("half tried")
    assert net.revert_trial() and not net.FIXED.exists() and not net.revert_trial()


def test_what_a_person_types_is_checked():
    assert net.parse_fixed(" 192.0.2.20/24", "192.0.2.1", "192.0.2.53, 192.0.2.54")[2] == ["192.0.2.53", "192.0.2.54"]
    for bad in (("192.0.2.20", "192.0.2.1", "192.0.2.1"), ("192.0.2.20/24", "198.51.100.1", "192.0.2.1"),
                ("192.0.2.20/24", "192.0.2.20", "192.0.2.1"), ("192.0.2.20/24", "192.0.2.1", ""),
                ("192.0.2.20/24", "192.0.2.1", "dns.example")):
        with pytest.raises(ValueError):
            net.parse_fixed(*bad)


def test_a_time_server_is_kept_only_when_it_answers(netfiles):
    assert not net.set_time("ntp.example", answers=lambda s: False) and not net.CHRONY.exists()
    assert net.set_time("ntp.example", answers=lambda s: True)
    assert net.CHRONY.read_text() == "server ntp.example iburst prefer\n"
    assert net.set_time("") and not net.CHRONY.exists()
    with pytest.raises(ValueError):
        net.set_time("x; rm -rf /", answers=lambda s: True)


def test_the_screen_knows_a_set_password_and_token():
    assert not screen.password_set("station:!:20000:0:99999:7:::\nroot:*:1::::::\n")
    assert screen.password_set("station:$y$j9T$invented$hash:20000:0:99999:7:::\n")
    assert screen.token_set("# x\nSIZEUP_STATION_TOKEN=" + "0" * 32 + "\n")
    assert not screen.token_set("SIZEUP_STATION_TOKEN=\n")


def test_the_vm_test_types_what_qemu_understands():
    assert vm.keys("Erase 1\n") == ["shift-e", "r", "a", "s", "e", "spc", "1", "ret"]
    assert vm.keys(vm.CLIENT_ID)[-7:] == ["dot", "a", "c", "c", "e", "s", "s"]
    for text in (vm.PASSWORD, vm.TOKEN, vm.CLIENT_SECRET):
        assert vm.keys(text)


# -- the review's findings --------------------------------------------------------------------------------------

def test_a_command_on_the_screen_sends_its_errors_to_the_screen(capfd):
    """PAM writes "New password:" to stderr; the screen service's stderr is the journal."""
    assert screen.run([sys.executable, "-c", "import sys; sys.stderr.write('New password: ')"])
    got = capfd.readouterr()
    assert "New password: " in got.out and "New password" not in got.err


class Screen:
    """The machine as the VM test sees it: what it waits for and what it types, in order."""

    def __init__(self):
        self.did = []

    def type(self, text):
        self.did.append(("type", text))

    def on_screen(self, words, timeout=0):
        self.did.append(("see", words))

    def shot(self, what):
        self.did.append(("shot", what))


def test_the_vm_test_waits_for_each_prompt_on_the_screen(monkeypatch):
    monkeypatch.setattr(vm.time, "sleep", lambda s: None)
    m = Screen()
    vm.enter_password_and_keys(m)
    seen = [w for kind, w in m.did if kind == "see"]
    assert seen == ["New password:", "Retype new password:", "Station token:", "Access Client ID:",
                    "Access Client Secret:"]
    for i, (kind, _) in enumerate(m.did[1:], 1):
        if kind == "type":
            assert m.did[i - 1][0] in ("see", "shot"), m.did[i]
    assert ("shot", "password-prompt") in m.did


@pytest.mark.parametrize("password,token,line,right,asked,entered", [
    (False, False, "", False, 0, True),       # the first time: nothing to ask for
    (True, False, "", False, 1, False),       # a password, no token yet: asked
    (True, False, "", True, 1, True),
    (True, True, "", True, 0, False),         # set up: Enter does nothing
    (True, True, "k", False, 1, False),
    (True, True, "k", True, 1, True),
])
def test_once_a_password_is_set_the_keys_need_it(tmp_path, monkeypatch, password, token, line, right, asked, entered):
    shadow = tmp_path / "shadow"
    shadow.write_text("station:$y$invented:1::::::\n" if password else "station:!:1::::::\n")
    did = []
    monkeypatch.setattr(screen, "SHADOW", shadow)
    monkeypatch.setattr(screen, "may_change", lambda: did.append("asked") or right)
    monkeypatch.setattr(screen, "enter_keys", lambda: did.append("keys"))
    monkeypatch.setattr(screen, "ask", lambda *a: "")
    screen.act(line, {"password": False, "token": token})   # (the last redraw's word isn't taken)
    assert did.count("asked") == asked and ("keys" in did) == entered


def test_a_setting_networkd_does_not_take_is_not_kept(netfiles, monkeypatch):
    net.FIXED.write_text("good before")
    monkeypatch.setattr(net, "apply", lambda: "192.0.2.20" not in net.FIXED.read_text())
    assert not net.set_fixed("192.0.2.20/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)
    assert net.FIXED.read_text() == "good before" and not net.TRIAL.exists()


@pytest.mark.parametrize("address,gateway,dns", [
    ("192.0.2.20/0", "192.0.2.1", "192.0.2.53"), ("192.0.2.20/32", "192.0.2.1", "192.0.2.53"),
    ("192.0.2.20/31", "192.0.2.21", "192.0.2.53"), ("10.1.2.3/7", "10.0.0.1", "192.0.2.53"),
    ("192.0.2.0/24", "192.0.2.1", "192.0.2.53"), ("192.0.2.255/24", "192.0.2.1", "192.0.2.53"),
    ("192.0.2.20/24", "192.0.2.255", "192.0.2.53"), ("127.0.0.5/8", "127.0.0.1", "192.0.2.53"),
    ("192.0.2.20/24", "192.0.2.1", "fe80::1%eth0"), ("192.0.2.20/24", "192.0.2.1", "fe80::1"),
    ("192.0.2.20/24", "192.0.2.1", "0.0.0.0"), ("192.0.2.20/24", "192.0.2.1", "127.0.0.1"),
    ("192.0.2.20/24", "192.0.2.1", "224.0.0.1"), ("192.0.2.20/24", "192.0.2.1", "::ffff:192.0.2.1"),
])
def test_senseless_addresses_are_refused(address, gateway, dns):
    with pytest.raises(ValueError):
        net.parse_fixed(address, gateway, dns)


def test_an_empty_marker_takes_no_good_setting_away(netfiles):
    for nothing in ("", "{", "[]", '{"old": 3}'):
        net.FIXED.write_text("good from before")
        net.TRIAL.write_text(nothing)
        assert not net.revert_trial()
        assert net.FIXED.read_text() == "good from before" and not net.TRIAL.exists()


def test_the_network_files_are_written_whole_and_synced(netfiles, monkeypatch):
    net.FIXED.write_text("good before")
    synced = []
    monkeypatch.setattr(net.os, "fsync", lambda fd: synced.append(fd))
    net.write(net.FIXED, "new")
    assert net.FIXED.read_text() == "new" and len(synced) == 2          # the file and its folder
    assert net.FIXED.stat().st_mode & 0o777 == 0o644

    def power_cut(*a):
        raise OSError("cut")

    monkeypatch.setattr(net.os, "replace", power_cut)
    with pytest.raises(OSError):
        net.set_fixed("192.0.2.20/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)
    assert net.FIXED.read_text() == "new" and not net.TRIAL.exists()


def test_what_was_typed_before_the_question_does_not_answer_it(monkeypatch):
    did = []
    monkeypatch.setattr(ask, "lsblk", lambda: [disk("sda")])
    monkeypatch.setattr(ask, "macs", lambda: [])
    monkeypatch.setattr(ask, "say", lambda text: did.append(text))
    monkeypatch.setattr(ask, "flush", lambda: did.append("flush"))
    monkeypatch.setattr("builtins.input", lambda *a: did.append("asked") or "erase")
    assert ask.ask_disk("0" * 40)["name"] == "sda"
    assert "ERASED" in did[0] and did[1:] == ["flush", "sizeup-usb: waiting for the answer", "asked"]


@pytest.mark.parametrize("path,boot,root", [("/dev/nvme0n1", "/dev/nvme0n1p1", "/dev/nvme0n1p2"),
                                            ("/dev/mmcblk1", "/dev/mmcblk1p1", "/dev/mmcblk1p2"),
                                            ("/dev/sda", "/dev/sda1", "/dev/sda2")])
def test_only_the_chosen_disk_is_written(monkeypatch, tmp_path, path, boot, root):
    ran = []
    monkeypatch.setattr(ask, "TARGET", tmp_path / "mnt")
    monkeypatch.setattr(ask, "run", lambda *a: ran.append(a))
    monkeypatch.setattr(ask.subprocess, "run", lambda *a, **kw: None)
    ask.install(path, "/nix/store/invented")
    assert {w for a in ran for w in a if w.startswith("/dev/")} == {path, boot, root}
    assert ran[-3][:5] == ("nixos-install", "--root", str(tmp_path / "mnt"), "--system", "/nix/store/invented")


def test_a_failed_install_shows_the_kernels_last_words(monkeypatch):
    out = "".join(f"line {i} {'x' * 300}\n" for i in range(40))
    monkeypatch.setattr(ask.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=out))
    said = ask.kernel_said().splitlines()
    assert len(said) == 8 and said[-1].startswith("  line 39 ") and max(map(len, said)) <= 152


def test_every_program_the_stick_calls_is_on_it():
    """(A service's path on NixOS holds what is named, and nothing else but the five of systemd's default.)"""
    where = {"udevadm": "systemd", "systemctl": "systemd", "sgdisk": "gptfdisk", "mkfs.vfat": "dosfstools", "mkfs.ext4": "e2fsprogs",
             "nixos-install": "nixos-install", "sync": "coreutils",
             **dict.fromkeys(("lsblk", "wipefs", "blockdev", "mount", "umount", "dmesg"), "util-linux")}
    called = set(re.findall(r'\brun\(\[?"([^"]+)"', (NIXOS / "stick" / "install.py").read_text()))
    assert called and not called - set(where), called - set(where)
    path = re.search(r"path = \[(.*?)\];", (NIXOS / "stick" / "stick.nix").read_text(), re.S)[1].replace("pkgs.", "").split()
    assert {where[c] for c in called} - set(path) <= {"coreutils"}


def test_two_disks_with_sizeup_are_refused(monkeypatch):
    """The PC finds its disk by the partitions' names."""
    old = disk("sdb", children=[{"name": "sdb2", "type": "part", "fstype": "ext4", "label": "sizeup"}])
    usb = disk("sdc", tran="usb", children=[{"name": "sdc1", "type": "part", "fstype": "vfat", "label": "SIZEUPBOOT"}])
    assert ask.another_station(disk("sda"), [disk("sda"), disk("sdd")]) is None
    assert ask.another_station(old, [disk("sda"), old]) is None                    # the same one again: fine
    assert ask.another_station(disk("sda"), [disk("sda"), usb])["name"] == "sdc"
    said, typed = [], iter(["erase 1", "erase 2"])
    monkeypatch.setattr(ask, "lsblk", lambda: [disk("sda"), old])
    monkeypatch.setattr(ask, "macs", lambda: [])
    monkeypatch.setattr(ask, "say", said.append)
    monkeypatch.setattr(ask, "flush", lambda: None)
    monkeypatch.setattr(ask.time, "sleep", lambda s: None)
    monkeypatch.setattr("builtins.input", lambda *a: next(typed))
    assert ask.ask_disk("0" * 40)["name"] == "sdb"
    assert any("already has sizeup" in s and "sdb" in s for s in said)
    assert "LABEL" in (NIXOS / "stick" / "install.py").read_text().split("def lsblk")[1][:400]


def test_the_tests_stick_says_so_on_its_screen():
    assert "TEST ONLY" in ask.screen([disk("sda")], "0" * 40, note="TEST ONLY: x") and "TEST" not in ask.screen([disk("sda")], "0" * 40)


good = load(NIXOS / "good.py")


@pytest.mark.parametrize("entries,there", [
    ([], False), (["nixos-generation-2+1-2.conf"], False),                          # only this one
    (["nixos-generation-2+0-3.conf", "nixos-generation-1.conf"], True),             # the one before, marked good
    (["nixos-generation-2+0-3.conf", "nixos-generation-1+0-3.conf"], False),        # the one before never came up either
    (["nixos-generation-2+0-3.conf", "nixos-generation-1+2-1.conf"], True), (["nixos-generation-2+2-1.conf", "other.conf"], False)])
def test_there_is_a_system_to_go_back_to(tmp_path, entries, there):
    for name in entries:
        (tmp_path / name).touch()
    assert good.another("nixos-generation-2.conf", tmp_path) is there


def test_a_system_where_sizeup_does_not_answer_restarts_only_when_that_helps(tmp_path, monkeypatch):
    var = tmp_path / "LoaderBootCountPath"
    var.write_bytes(b"\x06\0\0\0" + "\\loader\\entries\\nixos-generation-2+2-1.conf\0".encode("utf-16-le"))
    assert good.started(var) == "nixos-generation-2.conf" and good.started(tmp_path / "none") == ""
    ran = []
    monkeypatch.setenv("SIZEUP_GOOD_WAIT_S", "0.01")
    monkeypatch.setattr(good.time, "sleep", lambda s: None)
    monkeypatch.setattr(good.subprocess, "run", lambda argv, **kw: ran.append(argv))
    for answers, mine, another, code, restarts in ((True, "x", True, 0, 0), (False, "x", True, 1, 1), (False, "x", False, 1, 0),
                                                   (False, "", True, 1, 0)):
        ran.clear()
        monkeypatch.setattr(good, "answers", lambda a=answers: a)
        monkeypatch.setattr(good, "started", lambda m=mine: m)
        monkeypatch.setattr(good, "another", lambda m, a=another: a)
        assert good.main() == code and len(ran) == restarts


def test_the_labels_are_the_ones_the_system_looks_for():
    machine, install = (NIXOS / "machine.nix").read_text(), (NIXOS / "stick" / "install.py").read_text()
    for label in ("SIZEUPBOOT", "sizeup"):
        assert f'"/dev/disk/by-label/{label}"' in machine and f'"{label}", ' in install


def test_the_way_in_for_the_test_is_only_on_the_tests_stick():
    flake = (NIXOS / "flake.nix").read_text()
    made = flake[flake.index("stick-for-tests = stick"):]
    made = made[:made.index("];")]
    assert flake.count("./test-access.nix") == made.count("./test-access.nix") == 2
    assert flake.count("./test-broken.nix") == made.count("./test-broken.nix") == 1 and "TEST ONLY" in made
    assert 'stick = stick "" [ ];' in flake and "nixosConfigurations.pc = pc [ ];" in flake


def test_the_question_says_what_is_on_each_disk():
    def parts(*kinds):
        return disk("sda", children=[{"name": f"sda{i}", "type": "part", "fstype": k} for i, k in enumerate(kinds)])

    for kind, words in (("BitLocker", "Windows (BitLocker)"), ("LVM2_member", "Linux volumes (LVM)"),
                        ("linux_raid_member", "part of a RAID"), ("isw_raid_member", "part of a RAID"),
                        ("xfs", "data"), (None, "data"), ("vfat", "data")):
        assert f"now has: {words}" in ask.describe(parts(kind)), kind
    assert "now has: data" in ask.describe(disk("sda", fstype="btrfs"))
    assert "now has" not in ask.describe(disk("sda"))


def test_sd_cards_are_never_offered_emmc_is():
    cards = {"mmcblk0": "SD", "mmcblk1": "MMC", "mmcblk2": ""}
    tree = [disk(name, 64, None) for name in cards]
    assert [d["name"] for d in ask.candidates(tree, kind=cards.get)] == ["mmcblk1"]


def test_every_question_shows_on_the_screen_not_in_the_journal():
    """On a terminal, as the service runs it: stderr elsewhere. input() would send its prompt there."""
    import pty
    main, sub = pty.openpty()
    code = f"import sys; sys.path.insert(0, {str(NIXOS / "screen")!r}); import screen; print('got', screen.ask('Which? '))"
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stdin=sub, stdout=sub, stderr=subprocess.PIPE)
    os.close(sub)
    seen = b""
    while b"Which? " not in seen:
        assert select.select([main], [], [], 20)[0], f"no question on the screen: {seen!r}"
        seen += os.read(main, 1000)
    os.write(main, b"2\n")
    while b"got 2" not in seen:
        assert select.select([main], [], [], 20)[0], seen
        seen += os.read(main, 1000)
    assert p.wait(20) == 0 and p.stderr.read() == b""
    p.stderr.close()
    os.close(main)
    assert "input(" not in re.sub(r'""".*?"""', "", (NIXOS / "screen" / "screen.py").read_text(), flags=re.S)


# -- a dongle's job, at the machine ---------------------------------------------------------------------------------------

STATE = {"radios": [{"label": "FG2", "state": "listening"}],
         "sdr": {"modes": ["South 2", "FG2", "off"],
                 "sdrs": [{"serial": "00000101", "mode": "FG2", "present": True}, {"serial": "00000102", "mode": "off", "present": True},
                          {"serial": "00000103", "mode": "South 2", "present": False}]}}


@pytest.fixture
def at_the_machine(monkeypatch):
    """sizeup's answers, what the person types, and what was asked of sizeup."""
    typed, posted, said, answers = [], [], [], []

    def web(path, body=None):
        if body is None:
            return STATE
        posted.append(body)
        return answers.pop(0) if answers else {"ok": True}

    monkeypatch.setattr(screen, "web", web)
    monkeypatch.setattr(screen, "ask", lambda q: said.append(q) or (typed.pop(0) if typed else ""))
    return typed, posted, said, answers


def test_the_screen_says_what_each_dongle_does(at_the_machine):
    assert screen.dongle_lines(screen.dongles()) == ["Dongle 00000101: FG2 (listening)", "Dongle 00000102: off",
                                                     "Dongle 00000103: not plugged in"]
    info = {"password": True, "token": True, "dongles": {"rows": []}}
    assert "No dongle found" in screen.render(info) and any("type D" in ln for ln in screen.render(info))


def test_a_dongle_gets_its_job(at_the_machine):
    typed, posted, said, _ = at_the_machine
    typed += ["2", "1"]
    screen.dongle_menu()
    assert posted == [{"mode": "South 2", "sdr": "00000102"}] and "Done: South 2" in said[-1]


@pytest.mark.parametrize("typing", [[""], ["3"], ["0"], ["x"], ["1", ""], ["1", "9"], ["-1"]])
def test_any_other_answer_changes_nothing(at_the_machine, typing):
    typed, posted, _, _ = at_the_machine
    typed += typing
    screen.dongle_menu()
    assert posted == []


@pytest.mark.parametrize("sure, posts", [("YES", 2), ("y", 1)])
def test_a_job_sizeup_asks_about_needs_a_yes(at_the_machine, sure, posts):
    typed, posted, _, answers = at_the_machine
    typed += ["1", "1", sure]
    answers.append({"error": "confirm: SDR A runs FG2."})
    screen.dongle_menu()
    assert len(posted) == posts and (posts == 1 or posted[-1]["confirm"] is True)


def test_a_no_from_sizeup_is_said(at_the_machine):
    typed, _, said, answers = at_the_machine
    typed += ["1", "1"]
    answers.append({"error": "in use"})
    screen.dongle_menu()
    assert "Not changed: in use" in said[-1]


@pytest.mark.parametrize("right", [True, False])
def test_the_dongle_menu_asks_for_the_password(monkeypatch, tmp_path, right):
    did = []
    (tmp_path / "shadow").write_text("station:$y$x:1::::::\n")
    monkeypatch.setattr(screen, "SHADOW", tmp_path / "shadow")
    monkeypatch.setattr(screen, "may_change", lambda: right)
    monkeypatch.setattr(screen, "dongle_menu", lambda: did.append("menu"))
    monkeypatch.setattr(screen, "ask", lambda *a: "")
    screen.act("d", {"password": True, "token": True})
    assert did == (["menu"] if right else [])


def test_the_screen_asks_what_sizeup_answers():
    """The paths and names screen.py uses are the ones sizeup has."""
    server = (ROOT / "sizeup/web/server.py").read_text()
    app = (ROOT / "sizeup/app.py").read_text()
    assert 'path == "/api/mode"' in server and 'path == "/api/state"' in server and 'CONFIRM = "confirm: "' in app
