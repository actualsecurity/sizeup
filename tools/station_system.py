"""The NixOS stations' system version (deploy/station/nixos/flake.lock), for .github/workflows/station-system.yml (#1773).

    station_system.py check OLD.lock NEW.lock            exit 1 when anything but the pinned commit differs
    station_system.py text OLD.lock NEW.lock OLD.json NEW.json    the issue's text: what changes (json: {program: version})

Standard library only.
"""

from __future__ import annotations

import copy
import datetime
import json
import re
import sys
from pathlib import Path

REV = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"sha256-[A-Za-z0-9+/]{43}=")


def pin(lock: dict) -> dict:
    return lock["nodes"]["nixpkgs"]["locked"]


def problem(old: dict, new: dict) -> str:
    """Why the new lock file can't be offered, "" when only the commit of the same source moved forward."""
    try:
        a, b = pin(old), pin(new)
        if not (REV.fullmatch(b["rev"]) and HASH.fullmatch(b["narHash"]) and type(b["lastModified"]) is int):
            return "the new pin isn't a commit with its hash"
        same = copy.deepcopy(new)
        pin(same).update({k: a[k] for k in ("rev", "narHash", "lastModified")})
    except (KeyError, TypeError) as e:
        return f"not a lock file as expected: {type(e).__name__} {e}"
    if same != old:
        return "more than the pinned commit changed"
    if b["lastModified"] <= a["lastModified"]:
        return "the new pin isn't newer"
    return ""


def day(lock: dict) -> str:
    return datetime.datetime.fromtimestamp(pin(lock)["lastModified"], datetime.timezone.utc).strftime("%Y-%m-%d")


def text(old: dict, new: dict, was: dict, now: dict) -> str:
    moved = [f"- {k}: {was.get(k, '?')} → {now[k]}" for k in sorted(now) if was.get(k) != now[k]]
    kernel = was.get("linux") != now.get("linux")
    a, b = pin(old)["rev"], pin(new)["rev"]
    return "\n".join([
        f"The stations' system: {day(old)} → {day(new)}, the same NixOS release.", "",
        "**What changes** (of the programs looked at):", *(moved or ["- none of them"]), "",
        "A new kernel: each station restarts its PC for it, one at a time, at a quiet moment." if kernel
        else "The same kernel.",
        "The radio programs and speech-to-text keep their versions (`programs.nix`); they are built afresh.", "",
        f"Everything: https://github.com/NixOS/nixpkgs/compare/{a[:12]}...{b[:12]}", ""])


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 5) or argv[0] != ("check" if len(argv) == 3 else "text"):
        print(__doc__, file=sys.stderr)
        return 2
    files = [json.loads(Path(p).read_text()) for p in argv[1:]]
    if why := problem(files[0], files[1]):
        print(why, file=sys.stderr)
        return 1
    if argv[0] == "text":
        print(text(*files))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
