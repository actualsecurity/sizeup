#!/usr/bin/env python3
"""The station's Wi-Fi (netcheck.py, screen.py): iwd's saved network, and what iwd says is on the air. The password is
only ever in iwd's own file (root, 0600): never in a command line, the environment, a log or an error's text. iwd runs only
while a network is saved, or while somebody looks for one (machine.nix): until then nothing is sent."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

IWD = Path("/var/lib/iwd")
LOOKING = Path("/run/sizeup-screen/wifi-looking")       # iwd may start for this too (machine.nix)
SERVICE = "iwd.service"
BUS = "net.connman.iwd"
NET, STATION = f"{BUS}.Network", f"{BUS}.Station"
SAVED = re.compile(r"(?:[A-Za-z0-9 _-]{1,32}|=(?:[0-9a-f]{2}){1,32})\.(?:psk|open|8021x)")
PLAIN = re.compile(r"[A-Za-z0-9 _-]+")                  # iwd writes such a name as it is, any other as =hex
ASIDE = ".before"                                       # iwd reads no file that ends so


# -- names and iwd's files ---------------------------------------------------------------------------------------

def file_name(name: str, kind: str) -> str:
    """iwd.network(5). ValueError for what can't be a network's name."""
    raw = name.encode()
    if not 1 <= len(raw) <= 32 or "\0" in name:
        raise ValueError("A network's name has 1 to 32 characters")
    if kind not in ("psk", "open"):
        raise ValueError("That kind of network is not supported")
    return f"{name if PLAIN.fullmatch(name) else '=' + raw.hex()}.{kind}"


def name_of(file: str) -> str:
    stem = file.rsplit(".", 1)[0]
    return bytes.fromhex(stem[1:]).decode(errors="replace") if stem.startswith("=") else stem


def shown(name: str) -> str:
    """A stranger chose this name: nothing in it may steer the terminal."""
    return "".join(c if c.isprintable() else "?" for c in name)[:32]


def contents(kind: str, password: str, hidden: bool) -> str:
    """The file's text. ValueError, never with the password in it."""
    lines = []
    if kind == "psk":
        if re.fullmatch(r"[0-9A-Fa-f]{64}", password):
            lines = ["[Security]", f"PreSharedKey={password}"]
        elif 8 <= len(password) <= 63 and all(" " <= c <= "~" for c in password):
            value = password.replace("\\", "\\\\")
            if value.startswith(" "):                    # (iwd skips the spaces before a value)
                value = "\\s" + value[1:]
            lines = ["[Security]", f"Passphrase={value}"]
        else:
            raise ValueError("A Wi-Fi password has 8 to 63 characters (or is 64 of 0-9 and a-f)")
    if hidden:
        lines += ["[Settings]", "Hidden=true"]
    return "".join(ln + "\n" for ln in lines)


def saved() -> list[str]:
    try:
        return sorted(p.name for p in IWD.iterdir() if SAVED.fullmatch(p.name))
    except OSError:
        return []


def sync() -> None:
    fd = os.open(IWD, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def keep_aside() -> list[str]:
    """A second name for each saved file, to come back to. Returns which."""
    IWD.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(IWD, 0o700)
    drop_aside()
    names = saved()
    for name in names:
        os.link(IWD / name, IWD / (name + ASIDE))
    sync()
    return names


def drop_aside() -> None:
    for p in IWD.glob("*" + ASIDE):
        p.unlink(missing_ok=True)


def only(name: str, text: str) -> None:
    """This network and no other: a station has one. Whole or not at all, and never readable by others."""
    for old in saved():
        (IWD / old).unlink()
    tmp = IWD / ".new"
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, IWD / name)
    sync()


def put_back(new: str, kept: list[str]) -> None:
    """What was saved before new was tried. Names that are not iwd's are left alone (a damaged marker)."""
    if not IWD.is_dir():
        return
    for name in kept:
        if SAVED.fullmatch(name) and (IWD / (name + ASIDE)).exists():
            os.replace(IWD / (name + ASIDE), IWD / name)
    if SAVED.fullmatch(new) and new not in kept:
        (IWD / new).unlink(missing_ok=True)
    (IWD / ".new").unlink(missing_ok=True)
    drop_aside()
    sync()


def forget() -> None:
    if not IWD.is_dir():
        return
    for p in [*(IWD / n for n in saved()), *IWD.glob("*" + ASIDE), IWD / ".known_network.freq", IWD / ".new"]:
        p.unlink(missing_ok=True)
    sync()


# -- iwd -----------------------------------------------------------------------------------------------------------

def command(*argv: str, timeout: float = 30) -> str:
    """Its output; "" when it fails. (Nothing secret is ever an argument.)"""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout if r.returncode == 0 else ""


def call(path: str, interface: str, method: str) -> list:
    out = command("busctl", "--system", "--auto-start=no", "--json=short", "--timeout=5", "call", BUS, path, interface, method)
    try:
        return json.loads(out)["data"]
    except (ValueError, KeyError, TypeError):
        return []


def objects() -> dict:
    """Everything iwd knows: {path: {interface: {property: value}}}."""
    data = call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    if not data or not isinstance(data[0], dict):
        return {}
    return {path: {i: {k: v.get("data") for k, v in props.items()} for i, props in faces.items()}
            for path, faces in data[0].items()}


def station_of(found: dict) -> tuple[str, dict]:
    return next(((path, faces[STATION]) for path, faces in sorted(found.items()) if STATION in faces), ("", {}))


def state() -> dict | None:
    """How the saved network does; None when none is saved."""
    names = saved()
    if not names:
        return None
    name, found = name_of(names[0]), objects()
    _path, station = station_of(found)
    mine = [path for path, faces in found.items() if faces.get(NET, {}).get("Name") == name]
    return {"name": name, "kind": names[0].rsplit(".", 1)[1], "found": bool(mine),
            "connected": station.get("State") in ("connected", "roaming") and station.get("ConnectedNetwork") in mine,
            "joining": station.get("State") == "connecting", "looking": bool(station.get("Scanning"))}


def stop(cards: list[str]) -> None:
    """iwd off and the cards down, without the address they had."""
    command("systemctl", "stop", SERVICE)
    for card in cards:
        command("ip", "link", "set", card, "down")
        command("networkctl", "reconfigure", card)


def start() -> None:
    command("systemctl", "restart", SERVICE)             # (afresh: it forgets what failed before)


def networks() -> list[dict]:
    """What is on the air, strongest first. iwd must be running."""
    path = ""
    for _ in range(15):
        path, _station = station_of(objects())
        if path:
            break
        time.sleep(1)
    if not path:
        return []
    call(path, STATION, "Scan")                          # (refused while it is looking already: fine)
    for _ in range(30):
        time.sleep(1)
        if not station_of(objects())[1].get("Scanning"):
            break
    found = objects()
    data = call(path, STATION, "GetOrderedNetworks")
    out = [{"name": str(n["Name"]), "kind": str(n.get("Type")), "signal": signal}
           for where, signal in (data[0] if data else []) if (n := found.get(where, {}).get(NET)) and n.get("Name")]
    return sorted(out, key=lambda n: -n["signal"])


def somebody() -> None:
    """Somebody is at the Wi-Fi screen from now."""
    LOOKING.parent.mkdir(parents=True, exist_ok=True)
    LOOKING.touch()


def busy(most: float = 900) -> bool:
    """Is somebody at the Wi-Fi screen? (Not one who walked away from a question on it.)"""
    try:
        return abs(time.time() - LOOKING.stat().st_mtime) < most
    except OSError:
        return False


def look() -> list[dict]:
    somebody()
    command("systemctl", "start", SERVICE)
    return networks()


def done_looking(cards: list[str]) -> None:
    LOOKING.unlink(missing_ok=True)
    if not saved():
        stop(cards)
