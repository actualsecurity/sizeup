#!/usr/bin/env python3
"""The machine's own screen (tty1): plain words and progress while sizeup installs, then the admin password and the
station's keys. Run as root by sizeup-usb-screen.service: whoever stands at the machine has it. What it shows is also
in /run/sizeup-usb/screen.txt. It never shows a password or a key."""
from __future__ import annotations

import json
import re
import select
import signal
import subprocess
import sys
import termios
import time
import urllib.request
from pathlib import Path

USER = "station"
RUN = Path("/run/sizeup-usb")
DONE = Path("/var/lib/sizeup-usb/done")
LOG = Path("/var/log/sizeup-install.log")
ENVFILE = Path("/etc/sizeup/station.env")
VERSION = Path("/etc/sizeup-usb/VERSION")
SHADOW = Path("/etc/shadow")
CLI = "/usr/local/bin/sizeup-station"

# install-linux.sh's "== <step>" lines, in plain words
STEPS = (("packages", "Getting system programs"), ("time sync", "Setting the clock"), ("user ", "Preparing folders"),
         ("rtl-sdr", "Building the radio driver"), ("trunk-recorder", "Building the P25 recorder (the long one)"),
         ("whisper.cpp", "Building speech-to-text"), ("readsb", "Building the aircraft receiver"),
         ("whisper model", "Downloading the speech model"), ("sizeup code", "Getting sizeup"),
         ("fetch ", "Getting sizeup"), ("release", "Installing sizeup"), ("config", "Writing the settings"),
         ("preflight", "Checking it"), ("volk_profile", "Tuning for this processor"), ("dongles", "Setting up the radios"),
         ("switch to release", "Starting sizeup"))


def read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def progress(log: str) -> str:
    """The step the installer is in, and the compiler's percentage when it says one."""
    step, percent = "", ""
    for line in log.splitlines():
        m = re.match(r"^\S+ \S+  == (.*)", line)
        if m:
            step = next((words for key, words in STEPS if m.group(1).startswith(key)), step)
            percent = ""
            continue
        p = re.match(r"^\[\s*(\d+)%\]", line)
        if p:
            percent = p.group(1)
    return f"{step} ({percent}%)" if step and percent else step


def password_set(shadow: str) -> bool:
    return any(ln.startswith(USER + ":$") for ln in shadow.splitlines())


def token_set(env: str) -> bool:
    return bool(re.search(r"^SIZEUP_STATION_TOKEN=.+", env, re.M))


def render(info: dict) -> list[str]:
    out = [f"sizeup station            made from {info.get('commit', '?')[:12]}", "-" * 60, ""]
    if not info["done"]:
        state, _, arg = info.get("state", "").partition(" ")
        if not info["online"]:
            out += ["No network: check the cable", "", "It goes on by itself when the network is back."]
        elif state == "no-internet":
            out += ["No internet: the network answers, but GitHub does not", "", "It goes on by itself."]
        elif state == "retrying":
            out += ["Something went wrong. It tries again by itself.",
                    f"Next try in about {max(1, int(arg or 60) // 60)} min.", "", info.get("step", ""),
                    "Still the same after an hour: take a photo of this screen and call the admin."]
        elif state == "installing":
            out += ["Installing (about 30 minutes)", "", info.get("step", "") or "Starting", "",
                    f"{info.get('minutes', 0)} min so far. Leave it on."]
        else:
            out += ["Starting"]
    elif not info["password"] or not info["token"]:
        out += ["Ready: enter the station's keys", "",
                "You need: a new password for this computer, the station token and",
                "the Cloudflare Client ID and Client Secret (from the admin).", "", "Press Enter to start."]
    else:
        out += ["This station is set up." if info["online"] else "No network: check the cable", "",
                f"sizeup: {info.get('service', '?')}", f"Hub:    {info.get('hub', '?')}", "",
                "To enter the keys again: type K and press Enter (asks for the password)."]
    return out


def online() -> bool:
    """A wired card with a cable, and a way out."""
    if not any(read(card / "carrier").strip() == "1" for card in Path("/sys/class/net").glob("e*")):
        return False
    for args in (["-4"], ["-6"]):
        r = subprocess.run(["ip", *args, "route", "show", "default"], capture_output=True, text=True, check=False)
        if r.stdout.strip():
            return True
    return False


def station_status() -> tuple[str, str]:
    active = subprocess.run(["systemctl", "is-active", "sizeup-station.service"], capture_output=True, text=True,
                            check=False).stdout.strip()
    try:
        with urllib.request.urlopen("http://127.0.0.1:8091/api/station-mode", timeout=3) as r:
            hub = json.load(r)["status"]["text"]
    except (OSError, ValueError, KeyError, TypeError):
        hub = "no answer yet"
    return ("running" if active == "active" else active or "not running"), str(hub)


def gather(started: float) -> dict:
    version = dict(ln.split("=", 1) for ln in read(VERSION).splitlines() if "=" in ln)
    info = {"commit": version.get("commit", "?"), "done": DONE.exists(), "online": online(),
            "state": read(RUN / "state").strip()}
    if info["done"]:
        info["password"] = password_set(read(SHADOW))
        info["token"] = token_set(read(ENVFILE))
        if info["password"] and info["token"]:
            info["service"], info["hub"] = station_status()
    else:
        info["step"] = progress(read(LOG)[-200_000:])
        info["minutes"] = int((time.monotonic() - started) // 60)
    return info


def run(argv: list[str]) -> bool:
    """A command on this screen, with Ctrl-C working for it (not for us)."""
    return subprocess.run(argv, check=False, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)
                          ).returncode == 0


def may_change() -> bool:
    """The admin password, asked by su itself (run as nobody, so that it has to ask)."""
    print("The computer's password:", flush=True)
    return run(["runuser", "-u", "nobody", "--", "su", "-s", "/bin/true", USER])


def enter_keys() -> None:
    if not password_set(read(SHADOW)):
        print("\nFirst, a new password for this computer (typing stays hidden). Write it down.\n", flush=True)
        if not run(["passwd", USER]):
            print("\nThe password was not set.")
            return
    print("\nNow the station's keys (typing stays hidden).\n", flush=True)
    if run([CLI, "secrets"]):
        print("\nSaved.")


def act(line: str, info: dict) -> None:
    if not info["done"]:
        return
    if not info["password"] or not info["token"]:
        enter_keys()
    elif line.strip().lower() == "k" and may_change():
        enter_keys()
    else:
        return
    input("\nPress Enter to go on. ")


def main() -> int:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    started = time.monotonic()
    shown: list[str] = []
    drawn_at = 0.0
    RUN.mkdir(parents=True, exist_ok=True)
    while True:
        info = gather(started)
        lines = render(info)
        if lines != shown or time.monotonic() - drawn_at > 30:      # (again now and then: boot messages over it)
            print("\033[2J\033[H" + "\n".join("  " + ln for ln in lines), flush=True)
            (RUN / "screen.txt").write_text("\n".join(lines) + "\n")
            shown, drawn_at = lines, time.monotonic()
        if select.select([sys.stdin], [], [], 3)[0]:
            line = sys.stdin.readline()
            if not line:
                return 1
            try:
                act(line, info)
            except EOFError:
                return 1
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
            shown = []


if __name__ == "__main__":
    sys.exit(main())
