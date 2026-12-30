"""A station's settings in one file, to carry to the machine that takes its place (#1571; sudo sizeup-station carry).

    carry.py pack FILE        this station's config, its dongles' jobs, its antenna groups and what Settings changed here
    carry.py show FILE        what a file holds
    carry.py unpack FILE      onto this machine, in place of its own; the ones it replaces are kept beside them (.before-carry)

Never in the file: the token, the Cloudflare key, the incident-source adapter's key and sign-in (they are entered on the new
machine), recordings, and what still waits for the hub (the old station sends that before it is switched off: `pack` says
how much waits). The new machine takes the OLD station's id with this: one of the two may run at a time, so unpack asks.

Nothing here restarts anything. Standard library only, run by the system python3 as root.
"""

from __future__ import annotations

import io
import json
import os
import pwd
import re
import sqlite3
import sys
import tarfile
import time
import tomllib
from pathlib import Path

CONFIG = "etc/sizeup/config.toml"
FILES = {CONFIG: "the config",
         "var/lib/sizeup/captures/sdr_modes.json": "each dongle's job",
         "var/lib/sizeup/captures/sdr_products.json": "which dongle is which",
         "var/lib/sizeup/captures/antenna_groups.json": "the antenna groups",
         "var/lib/sizeup/captures/live_gains.json": "the live sound's levels",
         "var/lib/sizeup/state/adsb_receiver.json": "the ADS-B dongle",
         "var/lib/sizeup/state/cloud.json": "the hub's address, sending on or off",
         "var/lib/sizeup/state/source_starts.json": "the incident source's recent log-ons"}
ABOUT = "about.json"
MOST = 2 * 1024 * 1024
SECRET = re.compile(r"(?i)(token|secret|password|passwd|api_?key|private_?key|client_id)$")


class Problem(Exception):
    pass


def secrets_in(config: dict, at: str = "") -> list[str]:
    """Names of settings that hold a secret (they belong in station.env, never in the config)."""
    out = []
    for k, v in config.items():
        if isinstance(v, dict):
            out += secrets_in(v, f"{at}{k}.")
        elif isinstance(v, str) and v.strip() and SECRET.search(k):
            out.append(f"{at}{k}")
    return out


def parsed(name: str, data: bytes) -> dict:
    try:
        d = tomllib.loads(data.decode()) if name.endswith(".toml") else json.loads(data)
    except ValueError as e:
        raise Problem(f"{name} can't be read ({type(e).__name__})") from None
    if not isinstance(d, dict):
        raise Problem(f"{name} isn't what it should be")
    return d


def waiting(root: Path) -> int | None:
    """What the hub hasn't got yet (None: can't tell)."""
    path = root / "var/lib/sizeup/state/outbox.sqlite"
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return int(con.execute("SELECT (SELECT count(*) FROM outbox) + (SELECT count(*) FROM stt_inputs)").fetchone()[0])
        finally:
            con.close()
    except sqlite3.Error:
        return None


def pack(file: Path, root: Path = Path("/"), out=print) -> None:
    held: dict[str, bytes] = {}
    for name in FILES:
        try:
            data = (root / name).read_bytes()
        except FileNotFoundError:
            continue
        try:
            if parsed(name, data) and len(data) <= MOST:
                held[name] = data
        except Problem as e:
            if name == CONFIG:
                raise
            out(f"Left out: {FILES[name]}: {e}")
    if CONFIG not in held:
        raise Problem("this machine has no config: nothing to carry")
    config = parsed(CONFIG, held[CONFIG])
    if found := secrets_in(config):
        raise Problem(f"the config holds secrets ({', '.join(found)}): move them to /etc/sizeup/station.env first")
    station = config.get("station") if isinstance(config.get("station"), dict) else {}
    about = {"station": str(station.get("id") or ""), "name": str(station.get("name") or ""), "at": time.time()}
    held[ABOUT] = json.dumps(about).encode()
    tmp = file.with_name(f".{file.name}.new")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        with tarfile.open(fileobj=f, mode="w:gz") as t:
            for name, data in held.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode, info.mtime = len(data), 0o600, int(about["at"])
                t.addfile(info, io.BytesIO(data))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, file)
    show(file, out)
    n = waiting(root)
    out("Waiting for the hub: " + ("can't tell (sizeup-station status)" if n is None else "nothing" if n == 0 else
                                   f"{n}. Let it send them before this station is switched off."))


def read(file: Path) -> dict[str, bytes]:
    """The file's contents: only the names above, each once, plain files of a sane size, each one readable."""
    held: dict[str, bytes] = {}
    try:
        with tarfile.open(file, "r:gz") as t:
            for info in t:
                if info.name not in FILES and info.name != ABOUT or info.name in held or not info.isreg() or info.size > MOST:
                    raise Problem(f"not a file made by carry pack ({info.name[:60]})")
                held[info.name] = t.extractfile(info).read()
    except (OSError, tarfile.TarError, EOFError) as e:
        raise Problem(f"{file} can't be read ({type(e).__name__})") from None
    if CONFIG not in held or ABOUT not in held:
        raise Problem("not a file made by carry pack")
    for name, data in held.items():
        parsed(name, data)
    return held


def show(file: Path, out=print) -> dict[str, bytes]:
    held = read(file)
    about = parsed(ABOUT, held[ABOUT])
    out(f"Station {about.get('station') or '(id from its token)'} {about.get('name') or ''}".rstrip()
        + time.strftime(", packed %Y-%m-%d %H:%M", time.localtime(float(about.get("at") or 0))))
    for name, what in FILES.items():
        if name in held:
            out(f"  {what}")
    return held


def put(path: Path, data: bytes, mode: int, uid: int, gid: int) -> None:
    if path.exists() and not path.is_symlink():
        os.replace(path, path.with_name(path.name + ".before-carry"))
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fchown(f.fileno(), uid, gid)
        os.fchmod(f.fileno(), mode)
        os.fsync(f.fileno())
    os.replace(tmp, path)


def unpack(file: Path, root: Path = Path("/"), ask=input, out=print, owner: tuple[int, int] | None = None, running=None) -> bool:
    held = show(file, out)
    if (running or station_runs)():
        raise Problem("sizeup runs here: sudo sizeup-station stop first (it would write its own settings back)")
    out("This machine becomes that station. The old one must be OFF: two with one name disturb each other.")
    if ask("Type YES to go on: ").strip() != "YES":
        out("Nothing changed.")
        return False
    uid, gid = owner or pwd.getpwnam("sizeup")[2:4]
    for name in FILES:                                       # (what the old one didn't have goes here too: not a mix of two)
        path = root / name
        if name in held:
            for d in reversed([p for p in path.parents if root in p.parents and not p.exists()]):
                d.mkdir(mode=0o750)
                os.chown(d, uid, gid)
            put(path, held[name], *((0o640, 0 if owner is None else uid, gid) if name == CONFIG else (0o640, uid, gid)))
        elif path.is_file():
            os.replace(path, path.with_name(path.name + ".before-carry"))
    os.sync()
    out("Done. Now: sudo sizeup-station secrets (its token and Cloudflare key), then sudo sizeup-station start.")
    return True


def station_runs() -> bool:
    import subprocess

    said = subprocess.run(["systemctl", "is-active", "sizeup-station.service"], capture_output=True, text=True, check=False)
    return said.stdout.strip() not in ("inactive", "failed")


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("pack", "show", "unpack"):
        print("sizeup-station carry pack|show|unpack FILE", file=sys.stderr)
        return 2
    try:
        done = {"pack": pack, "show": show, "unpack": unpack}[argv[0]](Path(argv[1]))
    except (Problem, OSError) as e:
        print(f"carry: {e}", file=sys.stderr)
        return 1
    return 1 if done is False else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
