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
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))     # (python3 -I: its own folder, root's, is not there)
import netcheck  # noqa: E402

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
    out = [f"sizeup station            made from {info.get('commit', '?')[:12]}", "-" * 66, ""]
    code, problem = info.get("problem", ("", ""))
    if problem:
        out += [problem, ""]
    if not info["done"]:
        state, _, arg = info.get("state", "").partition(" ")
        if code in ("no-card", "no-cable", "no-address", "portal", "no-internet", "dns", "certificate", "clock"):
            out += ["It goes on by itself when this is put right.", info.get("step", "")]
        elif state in ("no-network", "no-internet"):
            out += ["No internet: GitHub does not answer yet", "", "It goes on by itself."]
        elif state == "retrying":
            out += ["Something went wrong. It tries again by itself.",
                    f"Next try in about {max(1, int(arg or 60) // 60)} min.", "", info.get("step", ""),
                    "Still the same after an hour: take a photo of this screen and call the admin."]
        elif state == "installing":
            out += ["Installing (about 30 minutes)", "", info.get("step", "") or "Starting", "",
                    f"{info.get('minutes', 0)} min so far. Leave it on."]
        else:
            out += ["Starting"]
    elif not info["password"]:
        out += ["Ready: enter the station's keys", "",
                "You need: a new password for this computer, the station token and",
                "the Cloudflare Client ID and Client Secret (from the admin).", "", "Press Enter to start.", "",
                "Until then, anyone at this keyboard can set the password, the keys and",
                "the network: do it before you leave the PC in a firehouse. Whoever has",
                "the PC in their hands can always get in: its disk is not encrypted."]
    elif not info["token"]:
        out += ["Ready: enter the station's keys", "",
                "You need: the station token and the Cloudflare Client ID and Client",
                "Secret (from the admin).", "", "Press Enter (it asks for this computer's password first)."]
    else:
        out += ["This station is set up.", "", f"sizeup: {info.get('service', '?')}", f"Hub:    {info.get('hub', '?')}",
                "", "To enter the keys again: type K and press Enter (asks for the password)."]
    out += ["", *info.get("cards", []), "Network settings: type N and press Enter."]
    return out


def station_status() -> tuple[str, str]:
    active = subprocess.run(["systemctl", "is-active", "sizeup-station.service"], capture_output=True, text=True,
                            check=False).stdout.strip()
    try:
        with urllib.request.urlopen("http://127.0.0.1:8091/api/station-mode", timeout=3) as r:
            hub = json.load(r)["status"]["text"]
    except (OSError, ValueError, KeyError, TypeError):
        hub = "no answer yet"
    return ("running" if active == "active" else active or "not running"), str(hub)


class Network:
    """What is wrong with the network, looked up on the side: a probe that hangs never freezes the screen."""

    def __init__(self) -> None:
        self.problem = ("", "")
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                self.problem = netcheck.check()
            except Exception as e:  # noqa: BLE001 - the screen goes on
                print(f"netcheck: {e}", file=sys.stderr)
            time.sleep(20 if self.problem[0] else 120)


def gather(started: float, problem: tuple[str, str]) -> dict:
    version = dict(ln.split("=", 1) for ln in read(VERSION).splitlines() if "=" in ln)
    cards = netcheck.cards()
    if not any(c["cable"] for c in cards):                  # (said at once, not at the next probe)
        problem = netcheck.diagnose(cards, lambda: False, lambda *a: "ok")
    info = {"commit": version.get("commit", "?"), "done": DONE.exists(), "problem": problem,
            "cards": netcheck.describe(cards, netcheck.NETPLAN.exists()), "state": read(RUN / "state").strip()}
    info["password"] = password_set(read(SHADOW))
    if info["done"]:
        info["token"] = token_set(read(ENVFILE))
        if info["password"] and info["token"]:
            info["service"], info["hub"] = station_status()
    else:
        info["step"] = progress(read(LOG)[-200_000:])
        info["minutes"] = int((time.monotonic() - started) // 60)
    return info


def ask(prompt: str) -> str:
    """A question on this screen. Not input(): on a terminal Python writes its prompt to stderr, which is the journal."""
    print(prompt, end="", flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def run(argv: list[str]) -> bool:
    """A command on this screen, with Ctrl-C working for it (not for us). Its errors go to the screen too (fd 1): the
    password prompts are written there (PAM), and the service's own stderr is the journal."""
    sys.stdout.flush()
    return subprocess.run(argv, check=False, stderr=1,
                          preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)).returncode == 0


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


def network_menu() -> None:
    print("\033[2J\033[HNetwork\n")
    print("\n".join(netcheck.describe(netcheck.cards(), netcheck.NETPLAN.exists())))
    print("\n  1  Automatic address\n  2  Fixed address\n  3  This network's own time server\n  Enter  back\n")
    choice = ask("Which? ").strip()
    try:
        if choice == "1":
            netcheck.set_auto()
            print("Automatic again.")
        elif choice == "2":
            address = ask("Address and size (like 192.168.1.50/24): ")
            gateway = ask("Gateway: ")
            dns = ask("DNS server: ")
            print("Trying it (up to a minute)...", flush=True)
            print("Kept." if netcheck.set_fixed(address, gateway, dns) else "That did not work: put back as before.")
        elif choice == "3":
            server = ask("Time server (empty: the usual ones): ")
            print("Trying it...", flush=True)
            print("Kept." if netcheck.set_time(server) else "That server does not answer: nothing changed.")
        else:
            return
    except ValueError as e:
        print(e)
    ask("\nPress Enter to go on. ")


def act(line: str, info: dict) -> None:
    word = line.strip().lower()
    password = password_set(read(SHADOW))                    # as it is now, not at the last redraw
    if word == "n":
        if not password or may_change():                     # before a password is set, whoever is at the machine
            network_menu()
        else:
            refused()
        return
    if not info["done"] or (password and info["token"] and word != "k"):
        return
    if password and not may_change():                        # once it is set, everything here asks for it
        refused()
        return
    enter_keys()
    ask("\nPress Enter to go on. ")


def refused() -> None:
    ask("\nThat is not the computer's password. Press Enter to go on. ")


def main() -> int:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    started = time.monotonic()
    shown: list[str] = []
    drawn_at = 0.0
    RUN.mkdir(parents=True, exist_ok=True)
    netcheck.revert_trial()                                     # the power went while a setting was being tried
    network = Network()
    while True:
        info = gather(started, network.problem)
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
