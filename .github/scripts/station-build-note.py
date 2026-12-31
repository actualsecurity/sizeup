"""The storage's note about one build of main: what a station reads first (deploy/station/nixos/update.py `pointer`).

    station-build-note.py /nix/store/...-nixos-system-... RUNS      in a full clone, at the commit that was built
"""

import json
import subprocess
import sys


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def note(system: str, runs: str, arch: str = "x86_64-linux") -> dict:
    # a commit message with "Station-Update: now" on a line of its own (sizeup/cloud/autoupdate.py URGENT_LINE)
    urgent = git("log", "-1", "-i", "-E", "--grep=^station-update:[[:blank:]]*now[[:blank:]]*$", "--format=%H")
    return {"build": git("rev-parse", "HEAD"), "n": int(git("rev-list", "--count", "HEAD")),
            "urgent": int(git("rev-list", "--count", urgent)) if urgent else 0,
            "runs": {arch: runs}, "systems": {arch: system}}


if __name__ == "__main__":
    print(json.dumps(note(sys.argv[1], sys.argv[2])))
