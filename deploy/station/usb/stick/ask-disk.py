#!/usr/bin/env python3
"""The one question, in the installer (an early-command, on a screen of its own): which disk is erased. It writes that
disk into /autoinstall.yaml. The USB stick, any other USB or removable drive and small disks are never offered."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import termios
import time
from pathlib import Path

PLACEHOLDER = "/dev/sizeup-the-chosen-disk"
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
        if mounts(d) & {"/cdrom", "/"}:          # where the installer itself is running from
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


def screen(disks: list[dict], commit: str, cards: list[str] = ()) -> str:
    lines = ["", "=" * 70, f"  sizeup station installer   (stick made from {commit[:12]})", "=" * 70, ""]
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
    out = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,TRAN,RM,RO,FSTYPE,MOUNTPOINTS"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)["blockdevices"]


def choose(path: Path, disk: dict) -> None:
    text = path.read_text()
    if PLACEHOLDER not in text:
        raise SystemExit(f"{path}: no {PLACEHOLDER}: nothing is erased")
    path.write_text(text.replace(PLACEHOLDER, disk["path"]))


def main() -> int:
    config = Path(sys.argv[1])
    try:
        version = dict(ln.split("=", 1) for ln in Path(__file__).with_name("VERSION").read_text().splitlines() if ln)
    except OSError:
        version = {}
    subprocess.run(["dmesg", "-n", "1"], check=False)        # no kernel messages over the question
    time.sleep(5)                                            # slow disks
    while True:
        disks = candidates(lsblk())
        if not disks:
            say("\n  No disk to install on (30 GB or more, inside the computer; USB drives are never used).\n"
                "  Turn the computer off, check its disk, and start again.  sizeup-usb: no disk")
            time.sleep(60)
            continue
        print("\033[2J\033[H", end="")
        say(screen(disks, version.get("commit", "?"), macs()))
        flush()
        say("sizeup-usb: waiting for the answer")        # (after the flush: the test types when it sees this)
        try:
            text = input("  > ")
        except (EOFError, KeyboardInterrupt):
            time.sleep(2)
            continue
        disk = answer(text, disks)
        if disk is None:
            say("\n  Nothing was erased. Type it exactly as shown.")
            time.sleep(4)
            continue
        choose(config, disk)
        say(f"\n  Erasing {describe(disk)}.\n  Installing (about 30 minutes in all). Leave the stick in until the screen"
            " says to remove it.\nsizeup-usb: chosen " + disk["path"])
        time.sleep(3)
        return 0


if __name__ == "__main__":
    sys.exit(main())
