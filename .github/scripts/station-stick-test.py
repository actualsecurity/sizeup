#!/usr/bin/env python3
"""The NixOS station's USB stick in a virtual PC (.github/workflows/station-nixos.yml). Root, Linux, QEMU with KVM.

    station-stick-test.py --image ISO --work DIR            the stick made for this test: all of it
    station-stick-test.py --image ISO --work DIR --shipped  the stick for stations: install, start, look at its disk

The stick is started as a USB stick and its question is answered on the virtual keyboard. The one made for this test has
a root shell on the serial port of what it installs, and the hub's name pointed at the machine itself
(deploy/station/nixos/test-access.nix). Every password and key typed here is made up.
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
import threading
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
                "-chardev", f"socket,id=s0,path={self.ser_path},server=on,wait=off",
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
        # read all the time, and kept here: when its small buffer fills, QEMU sends a letter again and its own log has it twice
        self.heard = bytearray()
        threading.Thread(target=self._listen, daemon=True).start()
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
        return bytes(self.heard).decode(errors="replace")

    def _listen(self) -> None:
        with open(self.serial_log, "ab", buffering=0) as f:
            try:
                while got := self.ser.recv(65536):
                    self.heard += got
                    f.write(got)
            except OSError:                               # (the machine is gone)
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
        self.ser.sendall(line.encode())
        text = self.wait_serial(rf">>{tag} \d+", timeout, start)[start:]
        m = re.search(rf"<<{tag}\r?\n(.*?)>>{tag} (\d+)", text, re.S)
        out, code = (m.group(1).replace("\r", "").strip(), int(m.group(2))) if m else ("", -1)
        if check and code != 0:
            raise SystemExit(f"{self.name}: {command!r} exit {code}:\n{out}")
        return out

    def check(self, command: str, timeout: float = 90) -> None:
        """A command that must succeed. When it doesn't, it is noted and the test goes on: a round here takes long."""
        try:
            self.run(command, timeout)
        except SystemExit as e:
            wrong(str(e))

    def soon(self, command: str, timeout: float) -> None:
        """until(), noted the same way."""
        try:
            self.until(command, timeout)
        except SystemExit as e:
            wrong(str(e))

    def shell(self, timeout: float = 600, after: int = 0) -> None:
        """Wait for the installed system's serial root shell (a getty that logs in by itself)."""
        self.wait_serial(r"\(automatic login\)", timeout, after)
        time.sleep(5)
        self.run("stty -echo; set +H; export SYSTEMD_PAGER=cat PAGER=cat; dmesg -n 1", timeout=60)

    def reboot(self) -> None:
        start = len(self.serial())
        self.ser.sendall(b"sync; systemctl reboot\n")
        self.shell(after=start)

    def until(self, command: str, timeout: float, every: float = 10, give_up: str = "false") -> None:
        """Until command succeeds; at once a failure when give_up does (what it waits for will not come)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.run(command + " >/dev/null 2>&1 && echo yes || echo no", check=False).endswith("yes"):
                return
            if self.run(f"{give_up} >/dev/null 2>&1 && echo yes || echo no", check=False).endswith("yes"):
                break
            time.sleep(every)
        self.shot("timeout")
        print(self.run("cat /run/sizeup-screen/screen.txt; systemctl --failed --no-pager;"
                       " journalctl -b --no-pager -n 80 -u sizeup-setup -u sizeup-station -u sizeup-screen", check=False))
        raise SystemExit(f"{self.name}: not true (at most {timeout:.0f} s): {command}")

    def power_off(self) -> None:
        """The plug is pulled."""
        log(f"{self.name}: power PULLED")
        self.proc.kill()
        self.proc.wait()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


WRONG: list[str] = []


def wrong(what: str) -> None:
    log(f"WRONG: {what}")
    WRONG.append(what)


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
            if subprocess.run(["mount", "-o", "ro", str(part), str(mnt)], capture_output=True).returncode != 0:
                continue
            if (mnt / "nix" / "store").exists():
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


def blank(path: Path, gigabytes: int) -> Path:
    path.unlink(missing_ok=True)
    with open(path, "wb") as f:
        f.truncate(gigabytes * 1000 ** 3)
    return path


def old_linux(path: Path) -> None:
    """What Ubuntu Server leaves on a disk: a boot partition and the rest in LVM volumes."""
    loop = sh("losetup", "-fP", "--show", str(path))
    try:
        sh("sgdisk", "-n1:1M:+1G", "-t1:ef00", "-n2:0:+2G", "-n3:0:0", "-t3:8e00", loop)
        sh("partprobe", loop)
        sh("udevadm", "settle")
        sh("mkfs.vfat", f"{loop}p1")
        sh("mkfs.ext4", "-q", f"{loop}p2")
        sh("pvcreate", "-y", f"{loop}p3")
        sh("vgcreate", "old-vg", f"{loop}p3")
        sh("lvcreate", "-y", "-L", "20G", "-n", "old-lv", "old-vg")
        sh("mkfs.ext4", "-q", "/dev/old-vg/old-lv")
        sh("vgchange", "-an", "old-vg")
    finally:
        sh("losetup", "-d", loop)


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
        began = time.monotonic()
        text = m.wait_serial("sizeup-usb: (installed|failed)", 1500)
        if "sizeup-usb: failed" in text:
            m.shot("failed")
            print(text[-4000:])
            raise SystemExit("the install failed")
        log(f"installed in {time.monotonic() - began:.0f} s")
        m.shot("installed")
        assert refused(SSH_FWD), "something answers on port 22 while installing"
        end = time.monotonic() + 900
        while m.proc.poll() is None:                      # "take the USB stick out, then press Enter"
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
    """The settings machine.nix promises, on the running station."""
    cmdline = m.run("cat /proc/cmdline")
    for word in ("usbcore.autosuspend=-1", "fsck.repair=yes", "usbcore.usbfs_memory_mb=0"):
        if word not in cmdline:
            wrong(f"no {word}: {cmdline}")
    for t in ("sleep", "suspend", "hibernate"):
        m.check(f"! systemctl start {t}.target")
    m.check("! systemctl cat sshd.service && ! systemctl cat sshd.socket && ! pgrep -x sshd")
    m.check("test \"$(cat /sys/module/usbcore/parameters/usbfs_memory_mb)\" = 0")
    m.check("! lsmod | grep -q dvb_usb_rtl28xxu")


def assert_ports(m: Machine) -> None:
    """Nothing listens beyond the machine itself (a DHCP client's own socket aside)."""
    out = m.run("ss -H -tulnp")
    print(out)
    for line in out.splitlines():
        proto, local = line.split()[0], line.split()[4]
        addr, _, port = local.rpartition(":")
        loopback = addr.startswith(("127.", "[::1]")) or addr.endswith("%lo")
        dhcp = proto == "udp" and port in ("68", "546")
        if not (loopback or dhcp):
            wrong(f"listening beyond localhost: {line}")
    if not (refused(SSH_FWD) and refused(WEB_FWD)):
        wrong("a port answers from the network")


NETCHECK = "python3 -I $(dirname $(systemctl show -p ExecStart sizeup-screen.service | grep -oE '/nix/store/[^ ;]*screen.py' | head -n 1))/netcheck.py"
OUTSIDE = "curl -fsS --max-time 10 -o /dev/null https://cache.nixos.org/nix-cache-info"
FIXED = "/etc/systemd/network/10-sizeup-fixed.network"


def network_settings(m: Machine) -> None:
    """What a person can set on the screen: kept when it works, put back when it doesn't."""
    m.check(f"{NETCHECK} fixed 10.0.2.15/24 10.0.2.2 10.0.2.3", timeout=600)
    m.check(f"grep -q 10.0.2.15/24 {FIXED}")
    m.soon(OUTSIDE, 120)
    out = m.run(f"{NETCHECK} fixed 192.0.2.5/24 192.0.2.1 192.0.2.1", timeout=900, check=False)
    if "put back" not in out:
        wrong(out)
    m.check(f"grep -q 10.0.2.15/24 {FIXED} && test ! -e /var/lib/sizeup-net/trial.json")
    m.soon(OUTSIDE, 120)
    out = m.run(f"{NETCHECK} time 192.0.2.1", timeout=120, check=False)
    if "nothing changed" not in out:
        wrong(out)
    m.check(f"{NETCHECK} auto")
    m.check(f"test ! -e {FIXED}")
    m.soon(OUTSIDE, 120)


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


SCREEN = "/run/sizeup-screen/screen.txt"
SECRETS = f"{TOKEN}|{CLIENT_SECRET}|{PASSWORD}"


def full(a: argparse.Namespace, disks: list[tuple[Path, str]]) -> None:
    def boot(name: str, link: bool = True) -> Machine:
        m = Machine(a.work, "uefi", None, disks, name, link=link)
        m.shell()
        if not link:                                      # (the card's reset at boot shows a cable again)
            m.link(False)
        return m

    # the first start, with no network: the station runs anyway, and the screen says what is wrong
    m = boot("first", link=False)
    try:
        m.until(HEALTH, 300)
        print(m.run("systemd-analyze", check=False))
        assert_system(m)
        m.check(SHADOW_LOCKED)
        m.check("test ! -e /etc/sizeup/station.env")
        m.soon(f"grep -q 'No network: check the cable' {SCREEN}", 60)
        m.soon(f"grep -q \"enter the station's keys\" {SCREEN}", 60)
        m.shot("no-network")
        m.link(True)
        m.soon(OUTSIDE, 180)
        m.soon(f"! grep -q 'No network' {SCREEN}", 180)
        assert_ports(m)

        enter_password_and_keys(m)
        m.soon(f"grep -qx 'SIZEUP_STATION_TOKEN={TOKEN}' /etc/sizeup/station.env", 120)
        m.check("grep -q '^station:\\$' /etc/shadow")
        m.on_screen("Press Enter to go on")
        m.shot("keys-entered")
        m.check(f"! grep -qaE '{SECRETS}' /dev/vcs1")
        m.type("\n")
        m.soon(f"grep -q 'This station is set up' {SCREEN}", 120)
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
        # a dongle's job (this PC has none): behind the password too, and it says so
        m.type("d\n")
        m.on_screen("Password:")
        time.sleep(1)
        m.type(PASSWORD + "\n")
        m.on_screen("No dongle found. Plug one in")
        m.type("\n")
        m.on_screen("This station is set up", 60)
        m.check(f"grep -qi 'Card 52:54:00' {SCREEN}")
        m.check(f"! grep -qE '{SECRETS}' {SCREEN}")
        m.check(f"! journalctl -b --no-pager | grep -E '{SECRETS}'", timeout=180)
        network_settings(m)

        # it started well: the system is marked good, and stays the one that is started
        m.soon("systemctl is-active boot-complete.target", 60)
        print(m.run("ls /boot/loader/entries"))
        m.check("! ls /boot/loader/entries | grep -F +")
        m.check("echo '# mine' >> /etc/sizeup/config.toml && sync")

        m.reboot()
        m.soon(HEALTH, 300)
        m.check("grep -qx '# mine' /etc/sizeup/config.toml")

        # a new system on which sizeup never starts: three starts, then back to this one by itself
        ours = m.run("readlink -f /run/current-system")
        m.run("nix-env -p /nix/var/nix/profiles/system --set $(readlink -f /etc/sizeup-test-broken)"
              " && /etc/sizeup-test-broken/bin/switch-to-configuration boot", timeout=300)
        print(m.run("ls /boot/loader/entries; cat /boot/loader/loader.conf"))
        start = len(m.serial())
        m.reboot()
        if m.run("readlink -f /run/current-system") == ours:
            wrong("the broken system was never started")
        m.wait_serial(r"(?s)(\(automatic login\).*?){4}", 900, start)
        m.shell(after=m.serial().rindex("(automatic login)") - 5)
        print(m.run("ls /boot/loader/entries"))
        if m.run("readlink -f /run/current-system") != ours:
            wrong("the station did not go back to the system before")
        m.soon(HEALTH, 300)
        m.check("grep -qx '# mine' /etc/sizeup/config.toml")

        # the network goes and comes back on a running station
        m.link(False)
        m.soon(f"grep -q 'No network' {SCREEN}", 120)
        m.check(HEALTH)
        m.link(True)
        m.soon(OUTSIDE, 180)
        m.soon(f"grep -q 'This station is set up' {SCREEN}", 120)
        m.power_off()
    finally:
        m.close()

    m = boot("after-power-cut")
    try:
        m.soon(HEALTH, 300)
        m.soon(f"grep -q 'This station is set up' {SCREEN}", 120)
        m.check(f"grep -qx '# mine' /etc/sizeup/config.toml && grep -qx 'SIZEUP_STATION_TOKEN={TOKEN}' /etc/sizeup/station.env")
        assert_ports(m)
        print(m.run("sizeup-station status", timeout=180, check=False))
        print(m.run("sizeup-station doctor", timeout=180, check=False))
        print(m.run("df -h / /boot; free -m", check=False))
        if failed := m.run("systemctl --failed --no-legend --plain"):
            wrong(f"a service failed: {failed}")
    finally:
        m.close()


def shipped(a: argparse.Namespace, disks: list[tuple[Path, str]]) -> None:
    """The stick for stations has no way in: start what it installed, switch it off, read its disk."""
    m = Machine(a.work, "uefi", None, disks, "shipped")
    try:
        time.sleep(180)
        m.shot("screen")
        assert refused(SSH_FWD) and refused(WEB_FWD), "a port answers from the network"
        m.hmp("system_powerdown")                         # the power button
        m.proc.wait(180)
    finally:
        m.close()
    with mounted(disks[0][0], a.work) as root:
        shadow = (root / "etc/shadow").read_text()
        assert not [ln for ln in shadow.splitlines() if ln.split(":")[1].startswith("$") or not ln.split(":")[1]], \
            "an account anybody can use"
        for gone in ("etc/sizeup/station.env", "root/.ssh", "home/station/.ssh"):
            assert not (root / gone).exists(), gone
        said = sh("journalctl", "-D", str(root / "var/log/journal"), "--no-pager", "-o", "cat")
        assert "automatic login" not in said and "station page http://localhost:8091/" in said, said[-4000:]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--shipped", action="store_true")
    a = ap.parse_args()
    a.firmware = "uefi"
    a.work.mkdir(parents=True, exist_ok=True)
    disks = [(blank(a.work / "target.raw", 48), "TARGETDISK")]
    if not a.shipped:
        old_linux(disks[0][0])
    other = blank(a.work / "other.raw", 40)                # a second disk that must not be touched
    with open(other, "r+b") as f:
        f.write(os.urandom(1 << 20))
    disks.append((other, "OTHERDISK"))
    untouched = head_sum(other)
    install(a, disks)
    assert head_sum(other) == untouched, "the other disk was changed"
    (shipped if a.shipped else full)(a, disks)
    assert head_sum(other) == untouched, "the other disk was changed"
    if WRONG:
        print("\n".join(["", f"{len(WRONG)} wrong:", *WRONG]))
        return 1
    log("passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
