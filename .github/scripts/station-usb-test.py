#!/usr/bin/env python3
"""The station USB image in a virtual machine (.github/workflows/station-usb.yml). Root, Linux, QEMU with KVM.

    station-usb-test.py --image ISO --work DIR --firmware uefi|bios [--stop-after boot] [--repo URL --ref REF]
                        [--builds DIR]

The shipped image is booted as it is, as a USB stick: the question is answered on the virtual keyboard. Only the
INSTALLED disk gets test-only changes, between the install and its first boot: a root shell on the serial port, the
branch under test for the first start, the hub's name pointed at nothing (no request reaches it), and the programs an
earlier run compiled (a cache). Every password and key typed here is made up.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

HUB = "sizeup.actualsecurity.org"
PASSWORD = "inventedpass1"
TOKEN = "0123456789abcdef" * 4
CLIENT_ID = "inventedclientid.access"
CLIENT_SECRET = "inventedsecret0000"
OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.fd"
SSH_FWD, WEB_FWD = 12022, 18091


def log(text: str) -> None:
    print(f"::notice::{text}" if os.environ.get("GITHUB_ACTIONS") else text, flush=True)


def sh(*argv: str) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()


def keys(text: str) -> list[str]:
    """QEMU monitor key names for what is typed."""
    names = {" ": "spc", "\n": "ret", "-": "minus", ".": "dot"}
    out = []
    for ch in text:
        if ch in names:
            out.append(names[ch])
        elif ch.isupper():
            out.append("shift-" + ch.lower())
        elif ch.isalnum():
            out.append(ch)
        else:
            raise ValueError(f"no key for {ch!r}")
    return out


class Machine:
    def __init__(self, work: Path, firmware: str, stick: Path | None, disks: list[tuple[Path, str]], name: str,
                 link: bool = True, no_reboot: bool = False):
        self.work, self.name = work, name
        self.serial_log = work / f"serial-{name}.log"
        self.serial_log.write_bytes(b"")
        self.mon_path, self.ser_path = work / "mon.sock", work / "ser.sock"
        for p in (self.mon_path, self.ser_path):
            p.unlink(missing_ok=True)
        argv = ["qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "Haswell-noTSX", "-smp", "4", "-m", "8192",
                "-display", "none", "-vga", "std",
                "-monitor", f"unix:{self.mon_path},server=on,wait=off",
                "-chardev", f"socket,id=s0,path={self.ser_path},server=on,wait=off,logfile={self.serial_log}",
                "-serial", "chardev:s0",
                "-netdev", f"user,id=net0,hostfwd=tcp:127.0.0.1:{SSH_FWD}-:22,hostfwd=tcp:127.0.0.1:{WEB_FWD}-:8091",
                "-device", "e1000e,netdev=net0,id=nic0", "-device", "qemu-xhci,id=xhci"]
        if firmware == "uefi":
            vars_ = work / "ovmf-vars.fd"
            if not vars_.exists():
                shutil.copy(OVMF_VARS, vars_)
            argv += ["-drive", f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}",
                     "-drive", f"if=pflash,format=raw,file={vars_}"]
        else:                                             # what the BIOS itself says about each disk it tries
            argv += ["-chardev", f"file,id=bios,path={work / f'serial-{name}-bios.log'}",
                     "-device", "isa-debugcon,iobase=0x402,chardev=bios"]
        argv += ["-device", "ahci,id=ahci"]
        for i, (disk, serial) in enumerate(disks):
            argv += ["-drive", f"if=none,id=d{i},format=raw,file={disk}"]
            # (a PC with a BIOS starts from SATA; many can't from NVMe)
            nvme = i == 0 and firmware == "uefi"
            dev = f"nvme,drive=d{i}" if nvme else f"ide-hd,drive=d{i},bus=ahci.{i}"
            argv += ["-device", f"{dev},serial={serial},bootindex={1 if stick else i}" if i == 0 else
                     f"{dev},serial={serial}"]
        if stick:
            argv += ["-drive", f"if=none,id=stick,format=raw,readonly=on,file={stick}",
                     "-device", "usb-storage,drive=stick,bus=xhci.0,removable=on,bootindex=0"]
        if no_reboot:
            argv.append("-no-reboot")
        if not link:
            argv.append("-S")
        self.proc = subprocess.Popen(argv)
        self._wait_socket(self.mon_path)
        self.mon = socket.socket(socket.AF_UNIX)
        self.mon.connect(str(self.mon_path))
        self.mon.settimeout(30)
        self._prompt()
        self.ser = socket.socket(socket.AF_UNIX)
        self.ser.connect(str(self.ser_path))
        self.ser.setblocking(False)
        self.n = 0
        if not link:
            self.link(False)
            self.hmp("cont")

    def _wait_socket(self, path: Path) -> None:
        for _ in range(300):
            if path.exists():
                return
            if self.proc.poll() is not None:
                raise SystemExit("qemu did not start")
            time.sleep(0.1)
        raise SystemExit("qemu: no monitor socket")

    def _prompt(self) -> None:
        got = b""
        while b"(qemu) " not in got:
            got += self.mon.recv(4096)

    def hmp(self, command: str) -> None:
        self.mon.sendall((command + "\n").encode())
        self._prompt()

    def type(self, text: str) -> None:
        for key in keys(text):
            self.hmp(f"sendkey {key} 30")
            time.sleep(0.06)

    def link(self, up: bool) -> None:
        log(f"{self.name}: network {'on' if up else 'CUT'}")
        self.hmp(f"set_link net0 {'on' if up else 'off'}")

    def on_screen(self, words: str, timeout: float = 180) -> None:
        """Until these words are ON the machine's first screen (its text memory, read over the serial shell)."""
        self.until(f"grep -qaF '{words}' /dev/vcs1", timeout, every=3)

    def shot(self, what: str) -> None:
        """A picture of the machine's screen, kept with the logs."""
        self.hmp(f"screendump {self.work / f'screen-{self.name}-{what}.ppm'}")

    def serial(self) -> str:
        self._drain()
        return self.serial_log.read_text(errors="replace")

    def _drain(self) -> None:
        try:
            while self.ser.recv(65536):
                pass
        except (BlockingIOError, OSError):
            pass

    def wait_serial(self, pattern: str, timeout: float, after: int = 0) -> str:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            text = self.serial()
            if re.search(pattern, text[after:]):
                return text
            if self.proc.poll() is not None:
                break
            time.sleep(1)
        self.shot("stuck")
        print(self.serial()[-8000:])
        raise SystemExit(f"{self.name}: waited {timeout:.0f} s for {pattern!r}")

    def run(self, command: str, timeout: float = 90, check: bool = True) -> str:
        """A command in the root shell on the serial port."""
        self.n += 1
        tag = f"T{self.n}"
        start = len(self.serial())
        # (the marks are split in what is typed, so the shell's echo of the line never looks like them)
        line = f'echo "<<""{tag}"; {command}; echo ">>""{tag} $?"\n'
        self.ser.setblocking(True)
        self.ser.sendall(line.encode())
        self.ser.setblocking(False)
        text = self.wait_serial(rf">>{tag} \d+", timeout, start)[start:]
        m = re.search(rf"<<{tag}\r?\n(.*?)>>{tag} (\d+)", text, re.S)
        out, code = (m.group(1).replace("\r", "").strip(), int(m.group(2))) if m else ("", -1)
        if check and code != 0:
            raise SystemExit(f"{self.name}: {command!r} exit {code}:\n{out}")
        return out

    def shell(self, timeout: float = 600, after: int = 0) -> None:
        """Wait for the installed system's serial root shell (a getty that logs in by itself)."""
        self.wait_serial(r"\(automatic login\)", timeout, after)
        time.sleep(5)
        self.run("stty -echo; set +H; export SYSTEMD_PAGER=cat PAGER=cat; dmesg -n 1", timeout=60)

    def reboot(self) -> None:
        start = len(self.serial())
        self.ser.setblocking(True)
        self.ser.sendall(b"sync; systemctl reboot\n")
        self.ser.setblocking(False)
        self.shell(after=start)

    def until(self, command: str, timeout: float, every: float = 10) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.run(command + " >/dev/null 2>&1 && echo yes || echo no", check=False).endswith("yes"):
                return
            time.sleep(every)
        self.shot("timeout")
        print(self.run("cat /run/sizeup-usb/state /run/sizeup-usb/screen.txt; tail -n 80 /var/log/sizeup-install.log;"
                       " journalctl -u sizeup-usb-first-start --no-pager -n 80", check=False))
        raise SystemExit(f"{self.name}: never true in {timeout:.0f} s: {command}")

    def power_off(self) -> None:
        """The plug is pulled."""
        log(f"{self.name}: power PULLED")
        self.proc.kill()
        self.proc.wait()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


def refused(port: int) -> bool:
    """Nothing answers on a forwarded port of the machine (seen from the network)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.settimeout(5)
            s.sendall(b"GET /healthz HTTP/1.0\r\n\r\n")
            return s.recv(100) == b""
    except OSError:
        return True


@contextmanager
def mounted(disk: Path, work: Path):
    """The installed system's root filesystem, from the disk file."""
    loop = sh("losetup", "-fP", "--show", str(disk))
    mnt = work / "mnt"
    mnt.mkdir(exist_ok=True)
    try:
        sh("udevadm", "settle")
        for part in sorted(Path("/dev").glob(Path(loop).name + "p*")):
            if subprocess.run(["mount", str(part), str(mnt)], capture_output=True).returncode != 0:
                continue
            if (mnt / "etc" / "os-release").exists():
                break
            sh("umount", str(mnt))
        else:
            raise SystemExit(f"{disk}: no installed system on it")
        try:
            yield mnt
        finally:
            sh("umount", str(mnt))
    finally:
        sh("losetup", "-d", loop)


def prepare(disk: Path, work: Path, a: argparse.Namespace) -> None:
    """What only the test adds, to the installed disk; and what must already be true of it."""
    with mounted(disk, work) as root:
        shadow = (root / "etc/shadow").read_text()
        assert not [ln for ln in shadow.splitlines() if ln.split(":")[1].startswith("$")], "a password is set"
        for gone in ("usr/sbin/sshd", "etc/sizeup/station.env", "root/.ssh/authorized_keys"):
            assert not (root / gone).exists(), gone
        assert (root / "etc/sizeup-usb/VERSION").read_text().startswith("commit="), "no commit on the system"
        assert (root / "etc/systemd/system/sleep.target").readlink() == Path("/dev/null")
        conf = f"REPO={a.repo}\nREF={a.ref}\n"
        (root / "etc/sizeup-usb/first-start.conf").write_text(conf)
        with open(root / "etc/hosts", "a") as f:
            f.write(f"127.0.0.1 {HUB}\n::1 {HUB}\n")
        drop = root / "etc/systemd/system/serial-getty@ttyS0.service.d"
        drop.mkdir(parents=True)
        (drop / "test.conf").write_text("[Service]\nExecStart=\nExecStart=-/sbin/agetty --autologin root "
                                        "--keep-baud 115200,57600,38400,9600 - vt100\n")
        wants = root / "etc/systemd/system/getty.target.wants"
        wants.mkdir(parents=True, exist_ok=True)
        (wants / "serial-getty@ttyS0.service").symlink_to("/usr/lib/systemd/system/serial-getty@.service")
        if a.builds and (a.builds / "builds.tar").is_file():
            log("using the programs an earlier run compiled")
            (root / "opt/sizeup").mkdir(parents=True, exist_ok=True)
            sh("tar", "-C", str(root / "opt/sizeup"), "-xf", str(a.builds / "builds.tar"))


def keep_builds(disk: Path, work: Path, into: Path) -> None:
    with mounted(disk, work) as root:
        builds = root / "opt/sizeup/builds"
        if builds.is_dir():
            into.mkdir(parents=True, exist_ok=True)
            sh("tar", "-C", str(builds.parent), "-cf", str(into / "builds.tar"), "builds")
            os.chmod(into / "builds.tar", 0o644)


def blank(path: Path, gigabytes: int) -> Path:
    path.unlink(missing_ok=True)
    with open(path, "wb") as f:
        f.truncate(gigabytes * 1000 ** 3)
    return path


def head_sum(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read(64 << 20)).hexdigest()


def install(a: argparse.Namespace, disks: list[tuple[Path, str]]) -> None:
    """Boot the stick, answer the question on the keyboard, wait for the installer's end."""
    m = Machine(a.work, a.firmware, a.image, disks, "install", no_reboot=True)
    try:
        text = m.wait_serial("sizeup-usb: waiting for the answer", 900)
        m.shot("question")
        assert refused(SSH_FWD), "something answers on port 22 while installing"
        offered = 1 if len(disks) == 1 else len(re.findall(r"^\s+\d+\.\s+\d+ GB", text, re.M))
        assert offered == len(disks), f"{offered} disks offered: the stick must not be one"
        before = [head_sum(d) for d, _ in disks]
        m.type("yes\n")                                   # not the word: nothing happens
        m.wait_serial("Nothing was erased", 60)
        time.sleep(20)
        assert [head_sum(d) for d, _ in disks] == before, "a disk changed without the answer"
        text = m.wait_serial(r"(?s)Nothing was erased.*sizeup-usb: waiting", 60)
        if len(disks) > 1:
            n = re.findall(r"^\s*(\d+)\.\s.*serial \S*TARGETDISK", text, re.M)[-1]
            m.type(f"erase {n}\n")
        else:
            m.type("erase\n")
        m.wait_serial("sizeup-usb: chosen /dev/", 60)
        m.wait_serial("sizeup-usb: installed", 2400)
        m.shot("installed")
        assert refused(SSH_FWD), "something answers on port 22 while installing"
        end = time.monotonic() + 900
        while m.proc.poll() is None:                      # "remove the installation medium, then press ENTER"
            if time.monotonic() > end:
                m.shot("no-reboot")
                raise SystemExit("the installer never restarted")
            time.sleep(20)
            if m.proc.poll() is None:
                try:
                    m.type("\n")
                except OSError:
                    break
    finally:
        m.close()


SHADOW_LOCKED = "! grep -E '^[^:]+:\\$' /etc/shadow && test -z \"$(awk -F: '$2==\"\"' /etc/shadow)\""


def assert_system(m: Machine) -> None:
    """The settings the image promises, on the running station."""
    cmdline = m.run("cat /proc/cmdline")
    for word in ("usbcore.autosuspend=-1", "fsck.repair=yes"):
        assert word in cmdline, cmdline
    m.run(SHADOW_LOCKED)
    assert m.run("systemctl is-enabled sleep.target suspend.target hibernate.target", check=False).split() == \
        ["masked"] * 3
    m.run("grep -q 'GRUB_RECORDFAIL_TIMEOUT=1' /etc/default/grub.d/99-sizeup-station.cfg")
    m.run("! grep -q 'set timeout=30' /boot/grub/grub.cfg")
    assert '"false"' in m.run("apt-config dump Unattended-Upgrade::Automatic-Reboot")
    m.run("! systemctl is-enabled ssh.service && ! test -x /usr/sbin/sshd")
    # security updates stay on
    for unit in ("unattended-upgrades.service", "apt-daily-upgrade.timer"):   # (one at a time: together, either is enough)
        m.run(f"systemctl is-enabled {unit}")
    assert '"1"' in m.run("apt-config dump APT::Periodic::Unattended-Upgrade")


def assert_ports(m: Machine) -> None:
    """Nothing listens beyond the machine itself (a DHCP client's own socket aside)."""
    out = m.run("ss -H -tulnp")
    print(out)
    for line in out.splitlines():
        proto, local = line.split()[0], line.split()[4]
        addr, _, port = local.rpartition(":")
        loopback = addr.startswith(("127.", "[::1]")) or addr.endswith("%lo")
        dhcp = proto == "udp" and port in ("68", "546")
        assert loopback or dhcp, f"listening beyond localhost: {line}"
    assert refused(SSH_FWD) and refused(WEB_FWD), "a port answers from the network"


NETCHECK = "python3 -I /usr/local/lib/sizeup-usb/netcheck.py"
GITHUB = "curl -fsS --max-time 10 -o /dev/null https://github.com"


def network_settings(m: Machine) -> None:
    """What a person can set on the screen: kept when it works, put back when it doesn't."""
    m.run(f"{NETCHECK} fixed 10.0.2.15/24 10.0.2.2 10.0.2.3", timeout=600)
    m.run("grep -q 10.0.2.15/24 /etc/netplan/60-sizeup-fixed.yaml")
    m.until(GITHUB, 120)
    out = m.run(f"{NETCHECK} fixed 192.0.2.5/24 192.0.2.1 192.0.2.1", timeout=900, check=False)
    assert "put back" in out, out
    m.run("grep -q 10.0.2.15/24 /etc/netplan/60-sizeup-fixed.yaml && test ! -e /var/lib/sizeup-usb/net-trial")
    m.until(GITHUB, 120)
    out = m.run(f"{NETCHECK} time 192.0.2.1", timeout=120, check=False)
    assert "nothing changed" in out, out
    m.run(f"{NETCHECK} auto")
    m.run("test ! -e /etc/netplan/60-sizeup-fixed.yaml")
    m.until(GITHUB, 120)


def enter_password_and_keys(m: Machine) -> None:
    """The person at the screen: a password and the keys, typed hidden, each when its prompt is there to be read."""
    m.type("\n")
    m.on_screen("New password:")
    m.shot("password-prompt")
    m.type(PASSWORD + "\n")
    m.on_screen("Retype new password:")
    m.type(PASSWORD + "\n")
    for prompt, value in (("Station token:", TOKEN), ("Access Client ID:", CLIENT_ID),
                          ("Access Client Secret:", CLIENT_SECRET)):
        m.on_screen(prompt, 300)
        time.sleep(1)
        m.type(value + "\n")


HEALTH = "curl -fsS --max-time 5 http://127.0.0.1:8091/healthz"


def full(a: argparse.Namespace, disks: list[tuple[Path, str]]) -> None:
    target = disks[0][0]

    def boot(name: str, link: bool = True) -> Machine:
        m = Machine(a.work, a.firmware, None, disks, name, link=link)
        m.shell()
        if not link:                                      # (the card's reset at boot shows a cable again)
            m.link(False)
        return m

    # first boot with no network: it comes up anyway and says so
    m = boot("first", link=False)
    try:
        assert_system(m)
        m.until("grep -q '^no-network' /run/sizeup-usb/state", 300)
        m.until("grep -q 'No network: check the cable' /run/sizeup-usb/screen.txt", 60)
        m.shot("no-network")
        m.link(True)
        m.until("grep -q '^installing' /run/sizeup-usb/state", 300)
        m.until("grep -q '== packages' /var/log/sizeup-install.log", 600, every=5)
        time.sleep(30)
        m.link(False)                                     # cut in the middle of the install
        m.until("grep -q 'No network' /run/sizeup-usb/screen.txt", 120)
        m.shot("cut")
        time.sleep(90)
        m.link(True)
        m.until("grep -q '^installing' /run/sizeup-usb/state || test -e /var/lib/sizeup-usb/done", 900)
        m.until("grep -qE '== (rtl-sdr|trunk-recorder|whisper)' /var/log/sizeup-install.log", 2400, every=15)
        time.sleep(45)
        assert m.run("test -e /var/lib/sizeup-usb/done && echo done || echo busy") == "busy", "done too early to test"
        m.shot("installing")
        m.power_off()
    finally:
        m.close()

    m = boot("after-power-cut")
    try:
        m.until("test -e /var/lib/sizeup-usb/done", 6600, every=60)
        m.until(HEALTH, 300)
        m.until("grep -q \"enter the station's keys\" /run/sizeup-usb/screen.txt", 60)
        m.shot("ready")
        assert_system(m)
        assert_ports(m)
        m.run("grep -q 'blacklist dvb_usb_rtl28xxu' /etc/modprobe.d/sizeup-rtlsdr-blacklist.conf")
        m.run("test \"$(cat /sys/module/usbcore/parameters/usbfs_memory_mb)\" = 0")
        m.run("test ! -e /etc/sizeup/station.env && test ! -e /etc/sizeup/deploy_key")

        enter_password_and_keys(m)
        m.until(f"grep -qx 'SIZEUP_STATION_TOKEN={TOKEN}' /etc/sizeup/station.env", 120)
        m.run("grep -q '^station:\\$' /etc/shadow")
        m.on_screen("Press Enter to go on")
        m.shot("keys-entered")
        m.run(f"! grep -qaE '{TOKEN}|{CLIENT_SECRET}|{PASSWORD}' /dev/vcs1")
        m.type("\n")
        m.until("grep -q 'This station is set up' /run/sizeup-usb/screen.txt", 120)
        m.shot("set-up")
        # network settings: the computer's password first (su asks for it), then the questions, all on the screen
        m.type("n\n")
        m.on_screen("Password:")
        time.sleep(1)
        m.type(PASSWORD + "\n")
        m.on_screen("Which?")
        m.shot("network-menu")
        m.type("\n")
        m.on_screen("This station is set up", 60)
        # what the network's owner is told: the card, and the one place this test blocks
        m.run("grep -qi 'Card 52:54:00' /run/sizeup-usb/screen.txt")
        m.until(f"grep -q 'does not let {HUB} through' /run/sizeup-usb/screen.txt", 300)
        m.run(f"! grep -qE '{TOKEN}|{CLIENT_SECRET}|{PASSWORD}' /run/sizeup-usb/screen.txt /var/log/sizeup-install.log")
        m.run(f"! journalctl -b --no-pager | grep -E '{TOKEN}|{CLIENT_SECRET}|{PASSWORD}'", timeout=180)

        # a restart
        m.reboot()
        m.until(HEALTH, 300)
        m.run("test -e /var/lib/sizeup-usb/done && ! systemctl is-active sizeup-usb-first-start.service")

        # the network goes and comes back on a running station
        m.link(False)
        m.until("grep -q 'No network' /run/sizeup-usb/screen.txt", 120)
        m.run(HEALTH)
        time.sleep(60)
        m.link(True)
        m.until(GITHUB, 180)
        m.until("grep -q 'This station is set up' /run/sizeup-usb/screen.txt", 120)
        m.run(HEALTH)
        network_settings(m)
        print("received from the network since this start, bytes:",
              m.run("cat /sys/class/net/e*/statistics/rx_bytes"))
        m.run("sync")
        m.power_off()
    finally:
        m.close()

    m = boot("after-second-power-cut")
    try:
        m.until(HEALTH, 300)
        assert_ports(m)
        m.run("systemctl is-active sizeup-station.service")
        print(m.run("sizeup-station status", timeout=180, check=False))
        # (its steps only: the whole log takes minutes over the serial port)
        print(m.run("grep -E '  (== |done|warning)' /var/log/sizeup-install.log | tail -n 40", check=False))
        m.run("sync; systemctl poweroff", check=False)
        try:
            m.proc.wait(180)
        except subprocess.TimeoutExpired:
            pass
    finally:
        m.close()
    if a.builds and not (a.builds / "builds.tar").is_file():
        keep_builds(target, a.work, a.builds)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--firmware", choices=("uefi", "bios"), default="uefi")
    ap.add_argument("--stop-after", choices=("boot", "full"), default="full")
    ap.add_argument("--repo", default="https://github.com/actualsecurity/sizeup.git")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--builds", type=Path)
    a = ap.parse_args()
    a.work.mkdir(parents=True, exist_ok=True)
    disks = [(blank(a.work / "target.raw", 48), "TARGETDISK")]
    other = None
    if a.stop_after == "full":                             # a second disk that must not be touched
        other = blank(a.work / "other.raw", 40)
        with open(other, "r+b") as f:
            f.write(os.urandom(1 << 20))
        disks.append((other, "OTHERDISK"))
    untouched = head_sum(other) if other else ""
    install(a, disks)
    if other:
        assert head_sum(other) == untouched, "the other disk was changed"
    prepare(disks[0][0], a.work, a)
    if a.stop_after == "boot":
        m = Machine(a.work, a.firmware, None, disks, "boot")
        try:
            m.shell()
            assert_system(m)
            m.until("test -s /run/sizeup-usb/screen.txt", 120)
            m.shot("screen")
        finally:
            m.close()
    else:
        full(a, disks)
        assert head_sum(other) == untouched, "the other disk was changed"
    log("passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
