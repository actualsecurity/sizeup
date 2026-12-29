"""sizeup-setup.service: a NixOS station's own files, made or brought up to date before its services start.

    setup.py system RELEASE NAME=PATH...   as root: /opt/sizeup/NAME -> PATH, /etc/sizeup/config.toml when there is none
    setup.py state RELEASE                 as the sizeup user: everything under /var/lib/sizeup

The same as install-linux.sh does at a switch. Standard library only. Files are replaced whole (written beside, on the
disk, then renamed): a power cut leaves the old one or the new one.
"""

from __future__ import annotations

import grp
import json
import os
import re
import subprocess
import sys
from pathlib import Path

OPT = Path("/opt/sizeup")
ETC = Path("/etc/sizeup")
STATE = Path("/var/lib/sizeup")


def put(path: Path, data: bytes, mode: int, group: int = -1) -> None:
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        os.fchown(f.fileno(), -1, group)
        os.fchmod(f.fileno(), mode)
    os.replace(tmp, path)
    d = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(d)
    finally:
        os.close(d)


def link(path: Path, to: str) -> None:
    if path.is_symlink() and os.readlink(path) == to:
        return
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(to)
    os.replace(tmp, path)


def system(release: Path, links: list[str], opt: Path = OPT, etc: Path = ETC, group: str = "sizeup") -> None:
    for pair in links:
        name, _, to = pair.partition("=")
        link(opt / name, to)
    gid = grp.getgrnam(group).gr_gid
    conf, template = etc / "config.toml", (release / "deploy/station/config.station.toml").read_bytes()
    put(etc / "config.toml.dist", template, 0o640, gid)
    if not conf.exists() or conf.stat().st_size == 0:          # an empty one would load as nothing but defaults
        print("config: new, from the template")
        put(conf, template, 0o640, gid)
        return
    # what this release adds to an older config, each once (sizeup/cloud/configupdate.py). Never fatal: the config stays
    r = subprocess.run([sys.executable, "-I", str(release / "sizeup/cloud/configupdate.py"), str(conf),
                        str(etc / "config-updates"), "--leaving", ""], capture_output=True, text=True, check=False)
    print(f"config: {(r.stdout if r.returncode == 0 else 'additions not applied: ' + r.stderr).strip()[-500:] or 'kept'}")


def recorder(src: Path, dst: Path, captures: str, script: str) -> None:
    """A P25 system's config.json from the repo's, with this station's places in it, and its talkgroups."""
    c = json.loads((src / "config.json").read_text())
    c["captureDir"], c["tempDir"] = captures, f"{captures}-tmp"
    for s in c.get("systems", []):
        s["talkgroupsFile"], s["unitScript"] = "talkgroups.csv", script
    for d in (dst, Path(captures), Path(f"{captures}-tmp")):
        d.mkdir(mode=0o750, parents=True, exist_ok=True)
    put(dst / "config.json", json.dumps(c, indent=2).encode(), 0o644)
    put(dst / "talkgroups.csv", (src / "talkgroups.csv").read_bytes(), 0o644)


def state(release: Path, home: Path = STATE) -> None:
    src, dst, captures = release / "deploy/trunk-recorder", home / "trunk-recorder", home / "captures"
    for d in (home / "state", captures / "clips"):
        d.mkdir(mode=0o750, parents=True, exist_ok=True)
    recorder(src, dst, f"{captures}/p25", "./unit-event.sh")
    put(dst / "unit-event.sh", (src / "unit-event.sh").read_bytes(), 0o755)
    for s in sorted((src / "systems").glob("*/config.json")):
        name = s.parent.name
        if re.fullmatch(r"[a-z0-9_-]+", name) and not (s.parent / "probe.json").exists():    # (a probe: sizeup makes it)
            recorder(s.parent, dst / "systems" / name, f"{captures}/p25-{name}", "../../unit-event.sh")


if __name__ == "__main__":
    if sys.argv[1] == "system":
        system(Path(sys.argv[2]), sys.argv[3:])
    else:
        state(Path(sys.argv[2]))
