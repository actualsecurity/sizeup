"""The station USB stick (deploy/station/usb/, issue #1573): what goes on the image, the one question, the system's
settings, the first start's retries and what the screen says. The install itself runs in a virtual machine on GitHub
(.github/workflows/station-usb.yml)."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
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
    assert os.access(lib / "first-start", os.X_OK) and (lib / "screen.py").is_file()
    assert (etc / "sizeup-usb" / "first-start.conf").read_text() == \
        "REPO=https://github.com/actualsecurity/sizeup.git\nREF=main\n"
    calls = (tmp_path / "curtin.log").read_text()
    assert "systemctl enable sizeup-usb-first-start.service sizeup-usb-screen.service" in calls and "update-grub" in calls


def first_start(tmp_path: Path, clone_fails: int = 0, done: bool = False) -> tuple[subprocess.CompletedProcess, str]:
    """The real first-start, with stand-ins for the network, git and the installer it fetches."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    calls = tmp_path / "calls"
    calls.write_text("")
    shim(bin_, "ip", "echo default via 192.0.2.1\n")
    shim(bin_, "grep", f'case "$*" in *carrier*) exit 0;; esac\nexec {subprocess.run(["bash", "-c", "command -v grep"], capture_output=True, text=True).stdout.strip()} "$@"\n')
    for name in ("curl", "dpkg", "sync"):
        shim(bin_, name, "exit 0\n")
    shim(bin_, "timeout", "shift 2\nexec \"$@\"\n")
    shim(bin_, "git", f'''echo "git $*" >> "{calls}"
n=$(grep -c '^git ' "{calls}")
[ "$n" -gt {clone_fails} ] || exit 128
for a; do dst=$a; done
mkdir -p "$dst/deploy/station"
echo 'echo "install $*" >> "{calls}"' > "$dst/deploy/station/install-linux.sh"
''')
    shim(bin_, "sleep", "exit 0\n")
    conf = tmp_path / "first-start.conf"
    conf.write_text("REPO=https://example.invalid/x.git\nREF=some/branch\n")
    if done:
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / "done").write_text("")
    env = {"PATH": f"{bin_}:{os.environ['PATH']}", "SIZEUP_USB_STATE": str(tmp_path / "state"),
           "SIZEUP_USB_RUN": str(tmp_path / "run"), "SIZEUP_USB_CONF": str(conf),
           "SIZEUP_USB_OPT": str(tmp_path / "opt"), "SIZEUP_USB_POLL": "0", "SIZEUP_USB_BACKOFF": "1"}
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


LOG = """2026-01-02 03:04:05  == packages (apt)
2026-01-02 03:14:05  == trunk-recorder v5.2.0
[ 41%] Building CXX object
[ 45%] Building CXX object
"""


def test_the_screen_says_it_in_plain_words():
    assert screen.progress(LOG) == "Building the P25 recorder (the long one) (45%)"
    assert screen.progress("") == ""
    base = {"commit": "abc1234def5678", "done": False, "online": True, "state": "installing", "step": "", "minutes": 3}
    assert "Installing (about 30 minutes)" in screen.render(base)
    assert "No network: check the cable" in screen.render({**base, "online": False})
    assert any("try" in ln for ln in screen.render({**base, "state": "retrying 120"}))
    ready = {**base, "done": True, "password": False, "token": False}
    assert "Ready: enter the station's keys" in screen.render(ready)
    up = screen.render({**ready, "password": True, "token": True, "service": "running", "hub": "connected"})
    assert "This station is set up." in up and "Hub:    connected" in up
    assert all(len(ln) <= 76 for ln in up)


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


