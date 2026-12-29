#!/usr/bin/env python3
"""The USB stick's installer (stick.nix, on the first screen): one question, which disk is erased; then the finished
station is copied from the stick to it. The stick, any other USB or removable drive and small disks are never offered.

    install.py STATION BUILD [NOTE]     STATION: the system in the stick's /nix/store; BUILD: the commit it was made from;
                                        NOTE: a line at the top of the screen
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import termios
import time
from pathlib import Path

TARGET = Path("/mnt")
LABELS = ("SIZEUPBOOT", "sizeup")                            # its two partitions (machine.nix finds them by these names)
MIN_BYTES = 30 * 1000 ** 3
SKIP = ("loop", "ram", "zram", "fd", "sr", "nbd", "dm-", "md")
FOUND = {"ntfs": "Windows", "BitLocker": "Windows (BitLocker)", "crypto_LUKS": "encrypted data", "ext4": "Linux",
         "LVM2_member": "Linux volumes (LVM)", "apfs": "macOS", "hfsplus": "macOS"}


def mounts(node: dict) -> set[str]:
    got = {m for m in (node.get("mountpoints") or [node.get("mountpoint")]) if m}
    for child in node.get("children") or []:
        got |= mounts(child)
    return got


def contents(node: dict, part: bool = False) -> set[str]:
    """What is on a disk, in words. A partition or a signature that isn't known is still "data"."""
    kind = node.get("fstype") or ""
    got = set()
    if kind in FOUND:
        got.add(FOUND[kind])
    elif kind.endswith("_raid_member"):
        got.add("part of a RAID")
    elif kind or part:
        got.add("data")
    for child in node.get("children") or []:
        got |= contents(child, True)
    return got


def card_type(name: str) -> str:
    """"SD" or "MMC" (eMMC, soldered in), for an mmcblk disk; lsblk doesn't say."""
    try:
        return Path(f"/sys/block/{name}/device/type").read_text().strip()
    except OSError:
        return ""


def candidates(tree: list[dict], kind=card_type) -> list[dict]:
    """The disks that may be erased, from `lsblk -J -b` (a tree)."""
    out = []
    for d in tree:
        name = d.get("name") or ""
        if d.get("type") != "disk" or name.startswith(SKIP) or (name.startswith("mmcblk") and "boot" in name):
            continue
        if name.startswith("mmcblk") and kind(name) != "MMC":    # an SD card (or one that doesn't say): never
            continue
        if d.get("tran") == "usb" or d.get("rm") in (True, "1") or d.get("ro") in (True, "1"):
            continue
        if mounts(d) & {"/iso", "/"}:          # where the installer itself is running from
            continue
        if int(d.get("size") or 0) < MIN_BYTES:
            continue
        out.append(d)
    return sorted(out, key=lambda d: d["name"])


def describe(d: dict) -> str:
    size = int(d.get("size") or 0) / 1000 ** 3
    model = " ".join((d.get("model") or "disk").split())
    serial = (d.get("serial") or "").strip()
    has = sorted(contents(d))
    return (f"{size:.0f} GB  {model}{'  serial ' + serial if serial else ''}  ({d['path']})"
            f"{'  now has: ' + ', '.join(has) if has else ''}")


def holds_sizeup(disk: dict) -> bool:
    return (disk.get("label") or "") in LABELS or any(holds_sizeup(c) for c in disk.get("children") or [])


def another_station(chosen: dict, tree: list[dict]) -> dict | None:
    """Another disk with sizeup on it: the PC finds its disk by name, so which of the two it runs would be chance."""
    return next((d for d in tree if d["path"] != chosen["path"] and holds_sizeup(d)), None)


def answer(text: str, disks: list[dict]) -> dict | None:
    """One disk: ERASE. Several: ERASE and its number. Anything else: nothing is erased."""
    words = text.strip().lower().split()
    if len(disks) == 1 and words in (["erase"], ["erase", "1"]):
        return disks[0]
    if len(disks) > 1 and len(words) == 2 and words[0] == "erase" and words[1].isdigit():
        n = int(words[1])
        if 1 <= n <= len(disks):
            return disks[n - 1]
    return None


def macs() -> list[str]:
    """The wired cards' addresses: a managed network may want one registered before anything works."""
    out = []
    for card in sorted(Path("/sys/class/net").glob("e*")):
        try:
            out.append((card / "address").read_text().strip())
        except OSError:
            pass
    return out


def screen(disks: list[dict], commit: str, cards: list[str] = (), note: str = "") -> str:
    lines = ["", "=" * 70, f"  sizeup station installer   (stick made from {commit[:12]})", "=" * 70, ""]
    lines += [f"  {note}", ""] if note else []
    if len(disks) == 1:
        lines += ["  This computer's disk will be ERASED and sizeup installed on it:", "",
                  "      " + describe(disks[0]), "", "  Everything on it is lost.", "",
                  "  Type  ERASE  and press Enter."]
    else:
        lines += ["  Which disk should be ERASED and get sizeup? The others are not touched.", ""]
        lines += [f"    {i}.  {describe(d)}" for i, d in enumerate(disks, 1)]
        lines += ["", "  Everything on that disk is lost.", "", "  Type  ERASE 1  (or its number) and press Enter."]
    lines += ["", "  To stop: hold the power button until it turns off, then take the stick out.",
              "  Already installed? Turn it off, take the stick out, turn it on.", ""]
    lines += [f"  Network card: {mac}" for mac in cards]
    return "\n".join(lines)


def serial_say(text: str) -> None:
    """Also to the serial port, when there is one (the test on GitHub reads it)."""
    try:
        fd = os.open("/dev/ttyS0", os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return
    try:
        os.write(fd, (text + "\n").replace("\n", "\r\n").encode())
    except OSError:
        pass
    finally:
        os.close(fd)


def say(text: str) -> None:
    print(text, flush=True)
    serial_say(text)


def flush() -> None:
    """What was typed before the question was on the screen doesn't answer it."""
    try:
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except (termios.error, OSError, ValueError):
        pass


def lsblk() -> list[dict]:
    subprocess.run(["udevadm", "settle", "--timeout=60"], check=False)
    out = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,FSTYPE,LABEL,MOUNTPOINTS"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["blockdevices"]


def partitions(disk: str) -> tuple[str, str]:
    sep = "p" if disk[-1].isdigit() else ""
    return f"{disk}{sep}1", f"{disk}{sep}2"


def run(*argv: str) -> None:
    subprocess.run(argv, check=True, stdin=subprocess.DEVNULL)


def kernel_said(lines: int = 8) -> str:
    """The end of the kernel's messages: why a disk or a mount failed is only there."""
    out = subprocess.run(["dmesg", "--notime"], capture_output=True, text=True, errors="replace", check=False).stdout
    return "\n".join("  " + ln[:150] for ln in out.splitlines()[-lines:])


def install(disk: str, station: str) -> None:
    """Erase the disk, two partitions (machine.nix finds them by their names), the station, its boot loader."""
    boot, root = partitions(disk)
    subprocess.run(["umount", "-R", str(TARGET)], check=False, capture_output=True)         # an attempt before this one
    run("wipefs", "--all", "--force", disk)
    run("sgdisk", "--zap-all", disk)
    run("sgdisk", "-n1:1M:+1G", "-t1:ef00", "-c1:sizeup-boot", "-n2:0:0", "-t2:8300", "-c2:sizeup", disk)
    run("udevadm", "settle", "--timeout=60")
    run("blockdev", "--rereadpt", disk)                     # (fails when something still uses the old partitions)
    run("udevadm", "settle", "--timeout=60")
    run("wipefs", "--all", "--force", boot, root)           # what an old system left at these places
    run("mkfs.vfat", "-F", "32", "-n", "SIZEUPBOOT", boot)
    run("mkfs.ext4", "-q", "-F", "-L", "sizeup", root)
    TARGET.mkdir(exist_ok=True)
    run("mount", "-t", "ext4", root, str(TARGET))
    (TARGET / "boot").mkdir()
    run("mount", "-t", "vfat", "-o", "umask=0077", boot, str(TARGET / "boot"))
    run("nixos-install", "--root", str(TARGET), "--system", station, "--no-root-passwd", "--no-channel-copy")
    run("sync")
    run("umount", "-R", str(TARGET))


def ask_disk(build: str, note: str = "") -> dict:
    while True:
        tree = lsblk()
        disks = candidates(tree)
        if not disks:
            say("\n  No disk to install on (30 GB or more, inside the computer; USB drives are never used).\n"
                "  Turn the computer off, check its disk, and start again.  sizeup-usb: no disk")
            time.sleep(60)
            continue
        print("\033[2J\033[H", end="")
        say(screen(disks, build, macs(), note))
        flush()
        say("sizeup-usb: waiting for the answer")        # (after the flush: the test types when it sees this)
        try:
            disk = answer(input("  > "), disks)
        except (EOFError, KeyboardInterrupt):
            time.sleep(2)
            continue
        if disk is not None and (other := another_station(disk, tree)):
            say(f"\n  Nothing was erased. Another disk in this computer already has sizeup:\n      {describe(other)}\n"
                "  Choose that one, or turn the computer off, take that disk out and start again.")
            time.sleep(20)
            continue
        if disk is not None:
            return disk
        say("\n  Nothing was erased. Type it exactly as shown.")
        time.sleep(4)


def main() -> int:
    station, build, note = (*sys.argv[1:], "")[:3]
    subprocess.run(["dmesg", "-n", "1"], check=False)        # no kernel messages over the question
    if not Path("/sys/firmware/efi").exists():
        say("\n  This computer started the stick the old way (BIOS / Legacy). In its setup, choose UEFI and start\n"
            "  the stick again. Nothing was changed.  sizeup-usb: no UEFI")
        while True:
            time.sleep(3600)
    time.sleep(5)                                            # slow disks
    disk = ask_disk(build, note)
    say(f"\n  Erasing {describe(disk)}.\n  Installing (a few minutes). Leave the stick in until the screen says to remove"
        f" it.\nsizeup-usb: chosen {disk['path']}")
    try:
        install(disk["path"], station)
    except (subprocess.CalledProcessError, OSError) as e:
        say(f"\n  The computer's last messages:\n{kernel_said()}\n\n  It did not work: {e}\n"
            "  Take a photo of this screen. It asks again in a minute; if it fails again, turn the computer off and on\n"
            "  with the stick in it.  sizeup-usb: failed")
        time.sleep(60)
        return 1
    say("\n  Installed. TAKE THE USB STICK OUT, then press Enter.\nsizeup-usb: installed")
    flush()
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass
    subprocess.run(["systemctl", "reboot", "--force"], check=False)
    time.sleep(120)
    return 0


if __name__ == "__main__":
    sys.exit(main())
