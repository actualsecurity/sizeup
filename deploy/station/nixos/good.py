"""sizeup-good.service: is this start a good one? systemd asks it before it marks a new system as good (boot-complete.target).

A new system has a few starts to prove itself (machine.nix). Good: sizeup answers on this machine. When it doesn't, and
another system is there to go back to, the PC is restarted: the last failed start hands over to that one. A system that has
been marked good is never asked again, and with nothing to go back to it stays up: P25 and the screen may still work.
Standard library only.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

CONFIG = Path("/etc/sizeup/config.toml")
ENTRIES = Path("/boot/loader/entries")
COUNTING = Path("/sys/firmware/efi/efivars/LoaderBootCountPath-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f")
COUNT = re.compile(r"\+(\d+)(?:-\d+)?(?=\.conf$)")            # nixos-generation-7+2-1.conf: 2 starts left, 1 used


def port(config: Path = CONFIG) -> int:
    try:
        return int(tomllib.loads(config.read_text())["web"]["port"])
    except (OSError, ValueError, KeyError, TypeError):
        return 8090                                          # (sizeup/config.py's default)


def answers() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port()}/healthz", timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def started(variable: Path = COUNTING) -> str:
    """The name of the entry this start came from, without its count; "" when its starts are not counted."""
    try:
        path = variable.read_bytes()[4:].decode("utf-16-le", "replace").rstrip("\0")
    except OSError:
        return ""
    return COUNT.sub("", path.replace("\\", "/").rsplit("/", 1)[-1])


def another(mine: str, entries: Path = ENTRIES) -> bool:
    """A system other than this one that has not used up its starts."""
    try:
        names = [p.name for p in entries.glob("nixos*.conf")]
    except OSError:
        return False
    return any(COUNT.sub("", n) != mine and not ((m := COUNT.search(n)) and m[1] == "0") for n in names)


def main() -> int:
    end = time.monotonic() + float(os.environ.get("SIZEUP_GOOD_WAIT_S", "720"))     # (update.py has its turn first: station.nix)
    while time.monotonic() < end:
        if answers():
            print("sizeup answers: this system is good")
            return 0
        time.sleep(5)
    mine = started()
    if mine and another(mine):
        print("sizeup does not answer: restarting (after its last start the previous system is used)", flush=True)
        subprocess.run(["systemctl", "reboot"], check=False)
    else:
        print("sizeup does not answer, and there is no other system to go back to")
    return 1


if __name__ == "__main__":
    sys.exit(main())
