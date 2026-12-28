"""The station USB stick (deploy/station/usb/, issue #1573): what goes on the image, the one question, the system's
settings, the first start's retries and what the screen says. The install itself runs in a virtual machine on GitHub
(.github/workflows/station-usb.yml)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import select
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
USB = ROOT / "deploy" / "station" / "usb"
STICK = USB / "stick"
USER_DATA = USB / "autoinstall" / "user-data"


def load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem.replace("-", "_") + "_usb", path)
    mod = importlib.util.module_from_spec(spec)
    was, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = was
    return mod


make = load(USB / "make-image.py")
ask = load(STICK / "ask-disk.py")
screen = load(STICK / "screen.py")
net = screen.netcheck
vm = load(ROOT / ".github" / "scripts" / "station-usb-test.py")


def autoinstall() -> dict:
    text = USER_DATA.read_text()
    assert text.startswith("#cloud-config\n")
    return yaml.safe_load(text)["autoinstall"]


def test_the_unattended_setup_locks_the_password_and_opens_nothing():
    a = autoinstall()
    assert a["version"] == 1 and a["identity"]["password"] == "!"
    assert a["ssh"] == {"install-server": False}
    assert "packages" not in a and "user-data" not in a      # nothing that needs a network, no other account
    assert a["apt"]["fallback"] == "offline-install"
    assert a["network"]["ethernets"]["wired"] == {"match": {"name": "e*"}, "dhcp4": True, "optional": True}
    assert a["storage"]["layout"]["match"] == {"path": ask.PLACEHOLDER}    # nothing is erased until the answer
    assert a["storage"]["grub"] == {"reorder_uefi": False}
    assert a["early-commands"] == ["openvt -s -w -- python3 -I /cdrom/sizeup/ask-disk.py /autoinstall.yaml"]


def test_the_boot_menu_masks_ssh_and_leaves_the_question_to_us():
    line = next(ln for ln in (USB / "autoinstall" / "grub.cfg").read_text().splitlines() if "linux /casper" in ln)
    for word in (" autoinstall ", '"ds=nocloud;s=/cdrom/nocloud/"', "systemd.mask=ssh.service", "systemd.mask=ssh.socket"):
        assert word in line
    assert line.endswith("---")                              # none of it goes to the installed system


def test_no_secret_no_real_station_on_the_stick():
    for p in USB.rglob("*"):
        if not p.is_file() or p.suffix == ".pyc" or p.name == "README.md":
            continue
        text = p.read_text()
        assert "PRIVATE KEY" not in text and not re.search(r"ssh-(rsa|ed25519) AAAA", text), p.name
        assert not re.search(r"SIZEUP_(STATION_TOKEN|ACCESS_CLIENT_\w+)=[A-Za-z0-9]", text), p.name
        assert "pcfd" not in text.lower() and "South End" not in text, p.name


def test_the_image_is_the_pinned_iso_plus_our_files(tmp_path):
    assert make.UBUNTU.startswith("24.04") and re.fullmatch(r"[0-9a-f]{64}", make.ISO_SHA256)
    files = make.stage(tmp_path, "abc123", "2026-01-02T03:04:05+00:00")
    assert {"nocloud/user-data", "nocloud/meta-data", "boot/grub/grub.cfg", "sizeup/VERSION"} <= set(files)
    for p in STICK.iterdir():
        if p.is_file():
            assert f"sizeup/{p.name}" in files
    assert files["sizeup/VERSION"].read_text() == "commit=abc123\ndate=2026-01-02T03:04:05+00:00\nubuntu=" \
        + make.UBUNTU + "\n"
    argv = make.xorriso_argv(Path("in.iso"), Path("out.iso"), files)
    assert argv[:5] == ["xorriso", "-indev", "in.iso", "-outdev", "out.iso"]
    assert argv[-3:] == ["-boot_image", "any", "replay"]     # BIOS and UEFI boot as Ubuntu made them


def test_md5sum_txt_gets_our_files(tmp_path):
    ours = tmp_path / "grub.cfg"
    ours.write_text("ours\n")
    old = "aaaa  ./boot/grub/grub.cfg\nbbbb  ./casper/vmlinuz\n"
    new = make.md5sums(old, {"boot/grub/grub.cfg": ours})
    assert new == f"bbbb  ./casper/vmlinuz\n{hashlib.md5(b'ours' + bytes([10])).hexdigest()}  ./boot/grub/grub.cfg\n"


def test_a_wrong_iso_is_refused(tmp_path):
    iso = tmp_path / "x.iso"
    iso.write_bytes(b"not ubuntu")
    with pytest.raises(SystemExit, match="refusing"):
        make.check_iso(iso)
    make.check_iso(iso, hashlib.sha256(b"not ubuntu").hexdigest())


GB = 1000 ** 3


def disk(name: str, gb: int = 500, tran: str | None = "sata", **kw) -> dict:
    return {"name": name, "path": f"/dev/{name}", "type": "disk", "size": gb * GB, "model": "Invented Disk",
            "serial": f"SN-{name}", "tran": tran, "rm": False, "ro": False, **kw}


TREE = [
    disk("sda", 8, "usb", rm=True, children=[{"name": "sda1", "type": "part", "mountpoints": ["/cdrom"]}]),
    disk("sdb", 2000, "usb"),                                                  # a USB drive left plugged in
    disk("nvme0n1", 500, "nvme", children=[{"name": "nvme0n1p3", "type": "part", "fstype": "ntfs"}]),
    disk("sdc", 16),                                                           # too small
    disk("zram0", 64, None),
    disk("sdd", 1000),
    {"name": "loop0", "type": "loop", "size": 100 * GB},
]


def test_the_stick_and_usb_drives_are_never_offered():
    assert [d["name"] for d in ask.candidates(TREE)] == ["nvme0n1", "sdd"]
    # the installer running from a disk that doesn't call itself USB
    assert ask.candidates([disk("sde", children=[{"name": "sde1", "type": "part", "mountpoints": ["/cdrom"]}])]) == []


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


def test_the_answer_goes_into_the_autoinstall_file(tmp_path):
    conf = tmp_path / "autoinstall.yaml"
    conf.write_text(yaml.safe_dump(autoinstall()))
    ask.choose(conf, disk("nvme0n1"))
    assert yaml.safe_load(conf.read_text())["storage"]["layout"]["match"] == {"path": "/dev/nvme0n1"}
    with pytest.raises(SystemExit, match="nothing is erased"):
        ask.choose(conf, disk("sdd"))


def shim(folder: Path, name: str, body: str) -> None:
    p = folder / name
    p.write_text("#!/bin/bash\n" + body)
    p.chmod(0o755)


def test_the_new_system_gets_its_services_and_settings(tmp_path):
    src, target, bin_ = tmp_path / "stick", tmp_path / "target", tmp_path / "bin"
    bin_.mkdir()
    files = make.stage(tmp_path / "stage", "abc123", "now")
    (tmp_path / "stage" / "sizeup").rename(src)
    assert files
    shim(bin_, "curtin", f'echo "$*" >> "{tmp_path}/curtin.log"\n')
    (target / "etc" / "netplan").mkdir(parents=True)
    (target / "etc" / "netplan" / "00-installer.yaml").write_text("x")
    env = {"PATH": f"{bin_}:{os.environ['PATH']}"}
    subprocess.run(["bash", str(src / "install-target.sh"), str(target)], check=True, env=env, capture_output=True)
    etc = target / "etc"
    assert [p.name for p in (etc / "netplan").iterdir()] == ["50-sizeup-station.yaml"]
    assert yaml.safe_load((etc / "netplan" / "50-sizeup-station.yaml").read_text())["network"] == autoinstall()["network"]
    for t in ("sleep", "suspend", "hibernate", "hybrid-sleep", "suspend-then-hibernate"):
        assert os.readlink(etc / "systemd" / "system" / f"{t}.target") == "/dev/null"
    assert os.readlink(etc / "systemd" / "system" / "getty@tty1.service") == "/dev/null"
    grub = (etc / "default" / "grub.d" / "99-sizeup-station.cfg").read_text()
    for want in ("usbcore.autosuspend=-1", "fsck.repair=yes", "GRUB_RECORDFAIL_TIMEOUT=1", "GRUB_TIMEOUT_STYLE=hidden"):
        assert want in grub
    assert 'Automatic-Reboot "false"' in (etc / "apt" / "apt.conf.d" / "99-sizeup-station").read_text()
    lib = target / "usr" / "local" / "lib" / "sizeup-usb"
    assert os.access(lib / "first-start", os.X_OK) and (lib / "screen.py").is_file() and (lib / "netcheck.py").is_file()
    assert (etc / "sizeup-usb" / "first-start.conf").read_text() == \
        "REPO=https://github.com/actualsecurity/sizeup.git\nREF=main\n"
    calls = (tmp_path / "curtin.log").read_text()
    assert "systemctl enable sizeup-usb-first-start.service sizeup-usb-screen.service" in calls and "update-grub" in calls


def first_start(tmp_path: Path, clone_fails: int = 0, done: bool = False, install_fails: int = 0,
                answers_early: bool = False, broken: str = "") -> tuple[subprocess.CompletedProcess, str]:
    """The real first-start, with stand-ins for the network, git, apt and the installer it fetches. The station answers
    once the installer has succeeded (or, answers_early, from the start: one that has run)."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls, up = tmp_path / "calls", tmp_path / "up"
    calls.write_text("")
    if answers_early:
        up.write_text("")
    grep = shutil.which("grep")
    shim(bin_, "ip", "echo default via 192.0.2.1\n")
    shim(bin_, "grep", f'case "$*" in *carrier*) exit 0;; esac\nexec {grep} "$@"\n')
    shim(bin_, "curl", f'case "$*" in *healthz*) [ -e "{up}" ] || exit 7;; esac\nexit 0\n')
    shim(bin_, "sync", "exit 0\n")
    for name in ("dpkg", "apt-get"):
        shim(bin_, name, f'echo "{name} $*" >> "{calls}"\n')
    shim(bin_, "dpkg-query", f"printf '{broken}'\n")
    shim(bin_, "timeout", "shift 2\nexec \"$@\"\n")
    shim(bin_, "git", f'''echo "git $*" >> "{calls}"
n=$({grep} -c '^git ' "{calls}")
[ "$n" -gt {clone_fails} ] || exit 128
for a; do dst=$a; done
mkdir -p "$dst/deploy/station"
cat > "$dst/deploy/station/install-linux.sh" <<'SH'
echo "install $*" >> "{calls}"
[ "$({grep} -c '^install ' "{calls}")" -gt {install_fails} ] || exit 1
: > "{up}"
SH
''')
    shim(bin_, "sleep", "exit 0\n")
    conf = tmp_path / "first-start.conf"
    conf.write_text("REPO=https://example.invalid/x.git\nREF=some/branch\n")
    if done:
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / "done").write_text("")
    for folder in ("builds/half", "releases/half", "src"):
        (tmp_path / "opt" / folder).mkdir(parents=True)
    env = {"PATH": f"{bin_}:{os.environ['PATH']}", "SIZEUP_USB_STATE": str(tmp_path / "state"),
           "SIZEUP_USB_RUN": str(tmp_path / "run"), "SIZEUP_USB_CONF": str(conf),
           "SIZEUP_USB_OPT": str(tmp_path / "opt"), "SIZEUP_USB_POLL": "0",
           "SIZEUP_USB_BACKOFF": "1" if clone_fails else "0"}
    r = subprocess.run(["bash", str(STICK / "first-start")], env=env, capture_output=True, text=True, timeout=120)
    return r, calls.read_text()


def test_the_first_start_installs_over_https_and_marks_itself_done(tmp_path):
    r, calls = first_start(tmp_path, clone_fails=1)
    assert r.returncode == 0, r.stdout + r.stderr
    assert calls.count("git clone -q --depth 1 --branch some/branch https://example.invalid/x.git") == 2
    assert "install --repo https://example.invalid/x.git --ref some/branch\n" in calls
    assert "state: retrying 1" in r.stdout and "state: done" in r.stdout
    assert (tmp_path / "state" / "done").is_file()


def test_the_first_start_never_runs_again(tmp_path):
    r, calls = first_start(tmp_path, done=True)
    assert r.returncode == 0 and calls == ""


def test_after_many_failures_half_made_programs_and_releases_go_too(tmp_path):
    r, _ = first_start(tmp_path, install_fails=6)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "opt" / "builds").exists() and not (tmp_path / "opt" / "releases").exists()


def test_a_download_a_network_blocks_for_good_does_not_compile_everything_again_and_again(tmp_path):
    r, _ = first_start(tmp_path, install_fails=13)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("removing the half-made programs and releases") == 1


def test_a_few_failures_keep_the_compiled_programs(tmp_path):
    r, _ = first_start(tmp_path, install_fails=4)
    assert r.returncode == 0 and (tmp_path / "opt" / "builds" / "half").is_dir()
    assert not (tmp_path / "opt" / "src").exists()


def test_a_station_that_has_answered_keeps_its_programs_whatever_fails(tmp_path):
    r, _ = first_start(tmp_path, install_fails=7, answers_early=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "opt" / "builds" / "half").is_dir() and (tmp_path / "opt" / "releases" / "half").is_dir()
    assert (tmp_path / "state" / "answered").is_file()


def test_a_package_cut_mid_unpack_is_unpacked_again(tmp_path):
    r, calls = first_start(tmp_path, broken="iHR|libinvented1:amd64\\nii |fine\\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "apt-get install -y -q --reinstall libinvented1:amd64\n" in calls
    assert "apt-get -f install -y -q\n" in calls
    assert calls.index("--reinstall") < calls.index("apt-get -f install") < calls.index("git clone")


LOG = """2026-01-02 03:04:05  == packages (apt)
2026-01-02 03:14:05  == trunk-recorder v5.2.0
[ 41%] Building CXX object
[ 45%] Building CXX object
"""


def test_the_screen_says_it_in_plain_words():
    assert screen.progress(LOG) == "Building the P25 recorder (the long one) (45%)"
    assert screen.progress("") == ""
    base = {"commit": "abc1234def5678", "done": False, "problem": ("", ""), "state": "installing", "step": "", "minutes": 3,
            "cards": ["Card 02:00:00:00:00:01   192.0.2.10/24"]}
    assert "Installing (about 30 minutes)" in screen.render(base)
    cut = screen.render({**base, "problem": ("no-cable", "No network: check the cable")})
    assert "No network: check the cable" in cut and "Card 02:00:00:00:00:01   192.0.2.10/24" in cut
    assert not any("Installing" in ln for ln in cut)
    blocked = screen.render({**base, "problem": ("blocked", "Blocked: x")})
    assert "Blocked: x" in blocked and "Installing (about 30 minutes)" in blocked
    assert any("try" in ln for ln in screen.render({**base, "state": "retrying 120"}))
    ready = {**base, "done": True, "password": False, "token": False}
    assert "Ready: enter the station's keys" in screen.render(ready)
    up = screen.render({**ready, "password": True, "token": True, "service": "running", "hub": "connected"})
    assert "This station is set up." in up and "Hub:    connected" in up
    assert all(len(ln) <= 76 for ln in up)


CARD = {"name": "eth0", "mac": "02:00:00:00:00:01", "cable": True, "addresses": ["192.0.2.10/24"], "addresses6": []}


def diagnose(card=CARD, portal=False, **hosts) -> tuple[str, str]:
    return net.diagnose([card] if card else [], lambda: portal,
                        lambda host, port: hosts.get(host.split(".")[-2].replace("-", "_"), hosts.get("all", "ok")))


def test_each_kind_of_network_trouble_is_told_apart():
    assert diagnose() == ("", "")
    assert diagnose(None)[0] == "no-card"
    assert diagnose({**CARD, "cable": False})[0] == "no-cable"
    assert diagnose({**CARD, "addresses": []})[0] == "no-address"
    assert diagnose(portal=True)[0] == "portal"
    assert diagnose(github="blocked") == ("blocked", "Blocked: this network does not let github.com through")
    code, words = diagnose(actualsecurity="certificate")
    assert code == "certificate" and "sizeup.actualsecurity.org is not the site's own" in words
    assert diagnose(all="certificate")[0] == "certificate"
    assert diagnose(all="clock")[0] == "clock"
    assert diagnose(all="name")[0] == "dns"
    assert diagnose(all="blocked")[0] == "no-internet"
    for _, words in (diagnose(all="certificate"), diagnose(all="blocked"), diagnose(portal=True),
                     diagnose(github="blocked", huggingface="blocked")):
        assert len(words) <= 110


def test_a_certificate_is_never_accepted_and_checking_never_turned_off():
    for p in STICK.iterdir():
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


@pytest.fixture
def netfiles(tmp_path, monkeypatch):
    for name in ("NETPLAN", "TRIAL", "CHRONY", "TIMESYNCD"):
        monkeypatch.setattr(net, name, tmp_path / name.lower())
    monkeypatch.setattr(net, "cards", lambda: [CARD])
    monkeypatch.setattr(net, "apply", lambda: True)
    monkeypatch.setattr(net.subprocess, "run", lambda *a, **kw: None)
    return tmp_path


def test_a_fixed_address_is_tried_and_put_back_when_it_does_not_work(netfiles):
    assert net.set_fixed("192.0.2.20/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)
    good = json.loads(net.NETPLAN.read_text())["network"]["ethernets"]["fixed"]
    assert good["addresses"] == ["192.0.2.20/24"] and good["match"] == {"macaddress": CARD["mac"]} and not good["dhcp4"]
    assert not net.TRIAL.exists()
    before = net.NETPLAN.read_text()
    assert not net.set_fixed("198.51.100.5/24", "198.51.100.1", "198.51.100.1", tried=lambda: False)
    assert net.NETPLAN.read_text().strip() == before.strip() and not net.TRIAL.exists()
    net.set_auto()
    assert not net.NETPLAN.exists()
    assert not net.set_fixed("198.51.100.5/24", "198.51.100.1", "198.51.100.1", tried=lambda: False)
    assert not net.NETPLAN.exists()                          # back to automatic, as before


def test_a_setting_being_tried_when_the_power_went_is_taken_out(netfiles):
    net.TRIAL.write_text(json.dumps({"old": None}))
    net.NETPLAN.write_text("half tried")
    assert net.revert_trial() and not net.NETPLAN.exists() and not net.revert_trial()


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
    assert net.CHRONY.read_text() == "server ntp.example iburst prefer\n" and "NTP=ntp.example" in net.TIMESYNCD.read_text()
    assert net.set_time("") and not net.CHRONY.exists()
    with pytest.raises(ValueError):
        net.set_time("x; rm -rf /", answers=lambda s: True)


def test_the_network_owners_sheet_names_every_host_the_screen_probes():
    sheet = (USB / "README.md").read_text().split("## For whoever runs the network", 1)[1]
    for host, _ in net.HOSTS:
        assert host in sheet, host
    for host in ("connectivity-check.ubuntu.com", "ntp.ubuntu.com", "pool.ntp.org", "hf.co"):
        assert host in sheet, host
    installer = (ROOT / "deploy" / "station" / "install-linux.sh").read_text()
    for host in re.findall(r'(?:REPO="|url=")https://([^/"]+)', installer):
        assert host in sheet, host


def test_the_screen_knows_a_set_password_and_token():
    assert not screen.password_set("station:!:20000:0:99999:7:::\nroot:*:1::::::\n")
    assert screen.password_set("station:$y$j9T$invented$hash:20000:0:99999:7:::\n")
    assert screen.token_set("# x\nSIZEUP_STATION_TOKEN=" + "0" * 32 + "\n")
    assert not screen.token_set("SIZEUP_STATION_TOKEN=\n")


def test_the_screen_steps_are_the_installers():
    """Each step the screen translates is one install-linux.sh still says."""
    sh = (ROOT / "deploy" / "station" / "install-linux.sh").read_text()
    said = re.findall(r'^\s*step "([^"]*)"', sh, re.M)
    for key, _ in screen.STEPS:
        assert any(s.startswith(key) for s in said), key


def test_the_vm_test_types_what_qemu_understands():
    assert vm.keys("Erase 1\n") == ["shift-e", "r", "a", "s", "e", "spc", "1", "ret"]
    assert vm.keys(vm.CLIENT_ID)[-7:] == ["dot", "a", "c", "c", "e", "s", "s"]
    for text in (vm.PASSWORD, vm.TOKEN, vm.CLIENT_SECRET):
        assert vm.keys(text)


def test_the_workflow_parses_and_pins_like_the_others():
    text = (ROOT / ".github" / "workflows" / "station-usb.yml").read_text()
    wf = yaml.safe_load(text)
    assert set(wf["jobs"]) == {"image", "vm", "keep"}
    assert all(re.search(r"@v\d+$", u) for u in re.findall(r"uses: (\S+)", text))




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
    screen.act(line, {"done": True, "password": False, "token": token})   # (the last redraw's word isn't taken)
    assert did.count("asked") == asked and ("keys" in did) == entered


def test_a_setting_netplan_refuses_is_not_kept(netfiles, monkeypatch):
    monkeypatch.undo()
    for name in ("NETPLAN", "TRIAL"):
        monkeypatch.setattr(net, name, netfiles / name.lower())
    monkeypatch.setattr(net, "cards", lambda: [CARD])
    net.NETPLAN.write_text("good before")
    ran = []

    def netplan(argv, **kw):
        ran.append(argv[1])
        refuse = argv[1] == "generate" and "192.0.2.20" in net.NETPLAN.read_text()
        return subprocess.CompletedProcess(argv, 1 if refuse else 0)

    monkeypatch.setattr(net.subprocess, "run", netplan)
    assert not net.set_fixed("192.0.2.20/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)
    assert net.NETPLAN.read_text() == "good before" and not net.TRIAL.exists()
    assert ran == ["generate", "generate", "apply"]          # refused, never applied; the old one applied again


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
        net.NETPLAN.write_text("good from before")
        net.TRIAL.write_text(nothing)
        assert not net.revert_trial()
        assert net.NETPLAN.read_text() == "good from before" and not net.TRIAL.exists()


def test_the_network_files_are_written_whole_and_synced(netfiles, monkeypatch):
    net.NETPLAN.write_text("good before")
    synced = []
    monkeypatch.setattr(net.os, "fsync", lambda fd: synced.append(fd))
    net.write(net.NETPLAN, "new")
    assert net.NETPLAN.read_text() == "new" and len(synced) == 2          # the file and its folder
    assert net.NETPLAN.stat().st_mode & 0o777 == 0o600

    def power_cut(*a):
        raise OSError("cut")

    monkeypatch.setattr(net.os, "replace", power_cut)
    with pytest.raises(OSError):
        net.set_fixed("192.0.2.20/24", "192.0.2.1", "192.0.2.53", tried=lambda: True)
    assert net.NETPLAN.read_text() == "new" and not net.TRIAL.exists()


def test_what_was_typed_before_the_question_does_not_answer_it(tmp_path, monkeypatch):
    conf = tmp_path / "autoinstall.yaml"
    conf.write_text(yaml.safe_dump(autoinstall()))
    did = []
    monkeypatch.setattr(ask.sys, "argv", ["ask-disk.py", str(conf)])
    monkeypatch.setattr(ask.subprocess, "run", lambda *a, **kw: None)
    monkeypatch.setattr(ask.time, "sleep", lambda s: None)
    monkeypatch.setattr(ask, "lsblk", lambda: [disk("sda")])
    monkeypatch.setattr(ask, "serial_say", lambda t: did.append("marker") if "waiting" in t else None)
    monkeypatch.setattr(ask.termios, "tcflush", lambda f, q: did.append(("flush", q)))
    answers = iter(["no", "erase"])
    monkeypatch.setattr("builtins.input", lambda *a: did.append("input") or next(answers))
    assert ask.main() == 0
    assert did == [("flush", ask.termios.TCIFLUSH), "marker", "input"] * 2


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


def test_only_a_run_started_by_hand_on_main_keeps_an_image():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "station-usb.yml").read_text())
    by_hand_on_main = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"
    assert wf["jobs"]["keep"]["if"] == by_hand_on_main
    assert wf["env"]["IMAGE"] == "${{ " + by_hand_on_main + \
        " && 'sizeup-station-usb-untested' || 'sizeup-station-usb-for-tests-only' }}"
    for step in wf["jobs"]["image"]["steps"]:
        if "upload-artifact" in step.get("uses", ""):
            assert step["with"]["name"] == "${{ env.IMAGE }}" and step["with"]["retention-days"] == 1
    paths = wf[True]["pull_request"]["paths"]                # (yaml reads "on" as true)
    assert {"deploy/station/install-linux.sh", "deploy/station/trunk-recorder.patch"} <= set(paths)
    readme = " ".join((USB / "README.md").read_text().split())
    assert "newest green run" not in readme
    assert "only from a run on `main` that was started with \"Run workflow\"" in readme


def test_the_screen_and_the_readme_say_who_can_get_in():
    ready = screen.render({"done": True, "password": False, "token": False})
    text = " ".join(ready)
    assert "anyone at this keyboard can set the password" in text and "not encrypted" in text
    assert all(len(ln) <= 76 for ln in ready)
    half = " ".join(screen.render({"done": True, "password": True, "token": False}))
    assert "asks for this computer's password" in half
    readme = " ".join((USB / "README.md").read_text().split())
    assert "Set the password and the keys first" in readme and "not encrypted" in readme


def test_the_vm_test_checks_the_security_updates():
    asked = []

    class M:
        def run(self, command, **kw):
            asked.append(command)
            if command == "cat /proc/cmdline":
                return "usbcore.autosuspend=-1 fsck.repair=yes"
            if command.startswith("systemctl is-enabled sleep"):
                return "masked\nmasked\nmasked"
            return '"false"' if "Automatic-Reboot" in command else '"1"'

    vm.assert_system(M())
    # (asked one at a time: is-enabled with two units is content with either)
    assert "systemctl is-enabled unattended-upgrades.service" in asked
    assert "systemctl is-enabled apt-daily-upgrade.timer" in asked


def test_every_question_shows_on_the_screen_not_in_the_journal():
    """On a terminal, as the service runs it: stderr elsewhere. input() would send its prompt there."""
    import pty
    main, sub = pty.openpty()
    code = f"import sys; sys.path.insert(0, {str(STICK)!r}); import screen; print('got', screen.ask('Which? '))"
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
    assert "input(" not in re.sub(r'""".*?"""', "", (STICK / "screen.py").read_text(), flags=re.S)
