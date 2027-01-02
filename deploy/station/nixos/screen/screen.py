#!/usr/bin/env python3
"""The machine's own screen (tty1): the admin password and the station's keys, then how it is doing, each dongle's
job, and the network's settings. Run as root by sizeup-screen.service (machine.nix): whoever stands at the machine has it. What it shows is also
in /run/sizeup-screen/screen.txt. It never shows a password or a key."""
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
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))     # (python3 -I: its own folder, root's, is not there)
import netcheck  # noqa: E402
import wifi  # noqa: E402

USER = "station"
RUN = Path("/run/sizeup-screen")
ENVFILE = Path("/etc/sizeup/station.env")
BUILD = Path("/opt/sizeup/current/BUILD")
SHADOW = Path("/etc/shadow")
CLI = "sizeup-station"
WEB = "http://127.0.0.1:8091"                              # sizeup's own page, reachable only on this machine
DONGLES_S = 15.0
SURE = "confirm:"                                          # sizeup asks once more (App.CONFIRM)


def read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def password_set(shadow: str) -> bool:
    return any(ln.startswith(USER + ":$") for ln in shadow.splitlines())


def token_set(env: str) -> bool:
    return bool(re.search(r"^SIZEUP_STATION_TOKEN=.+", env, re.M))


def render(info: dict) -> list[str]:
    out = [f"sizeup station            {info.get('commit', '?')[:12]}", "-" * 66, ""]
    _code, problem = info.get("problem", ("", ""))
    if problem:
        out += [problem, ""]
    if not info["password"]:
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
                "", *(dongle_lines(info.get("dongles")) or ["No dongle found"]), "",
                "To give a dongle its job: type D and press Enter.",
                "To enter the keys again: type K and press Enter (asks for the password)."]
    out += ["", *info.get("cards", []), "Network settings: type N and press Enter."]
    return out


def web(path: str, body: dict | None = None) -> dict:
    """sizeup's answer; {"error": ...} when it says no or doesn't answer."""
    req = urllib.request.Request(WEB + path, None if body is None else json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20 if body else 3) as r:
            got = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            got = json.load(e)
        except ValueError:
            got = {"error": f"sizeup said {e.code}"}
    except (OSError, ValueError):
        got = {"error": "sizeup doesn't answer yet"}
    return got if isinstance(got, dict) else {}


def dongles() -> dict:
    """{"rows": each dongle's serial, job and how that job does, "jobs": what one can do}"""
    state = web("/api/state")
    sdr = state.get("sdr") if isinstance(state.get("sdr"), dict) else {}
    doing = {r.get("label"): str(r.get("word") or r.get("state") or "") for r in state.get("radios") or [] if isinstance(r, dict)}
    rows = [{"serial": str(d.get("serial")), "job": str(d.get("mode") or "off"), "doing": doing.get(d.get("mode"), ""),
             "in": bool(d.get("present"))} for d in sdr.get("sdrs") or [] if isinstance(d, dict)]
    return {"rows": rows, "jobs": [str(m) for m in sdr.get("modes") or []]}


def dongle_lines(found: dict | None) -> list[str]:
    return [f"Dongle {d['serial']}: {d['job'] if d['in'] else 'not plugged in'}"
            + (f" ({d['doing']})" if d["in"] and d["doing"] and d["doing"].lower() != d["job"].lower() else "")
            for d in (found or {}).get("rows", [])]


def pick(text: str, options: list) -> object | None:
    n = int(text) if text.strip().isdigit() else 0
    return options[n - 1] if 1 <= n <= len(options) else None


def dongle_menu() -> None:
    found = dongles()
    rows = [d for d in found["rows"] if d["in"]]
    print("\033[2J\033[HDongles\n")
    if not rows or not found["jobs"]:
        ask("No dongle found. Plug one in, wait a few seconds, try again. Press Enter to go on. ")
        return
    dongle = rows[0]
    if len(rows) > 1:
        print("\n".join(f"  {i}  {line}" for i, line in enumerate(dongle_lines({"rows": rows}), 1)) + "\n  Enter  back\n")
        dongle = pick(ask("Which dongle? "), rows)
        if dongle is None:
            return
    print(f"\nDongle {dongle['serial']} now: {dongle['job']}\n")
    print("\n".join(f"  {i:2}  {job}" for i, job in enumerate(found["jobs"], 1)) + "\n  Enter  back\n")
    job = pick(ask("Which job? "), found["jobs"])
    if job is None:
        return
    said = web("/api/mode", {"mode": job, "sdr": dongle["serial"]}).get("error")
    if said and str(said).startswith(SURE):
        if ask(f"{str(said)[len(SURE):].strip()} Type YES to do it: ").strip() != "YES":
            return
        said = web("/api/mode", {"mode": job, "sdr": dongle["serial"], "confirm": True}).get("error")
    ask(f"\n{'Not changed: ' + str(said) if said else 'Done: ' + str(job)}. Press Enter to go on. ")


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


def gather(problem: tuple[str, str], seen: dict | None = None) -> dict:
    cards = netcheck.cards()
    if not any(c["cable"] for c in cards):                  # (said at once, not at the next probe)
        problem = netcheck.diagnose(cards, lambda: False, lambda *a: "ok", wifi.state)
    info = {"commit": read(BUILD).strip() or "?", "problem": problem,
            "cards": netcheck.describe(cards, netcheck.FIXED.exists()), "token": token_set(read(ENVFILE))}
    info["password"] = password_set(read(SHADOW))
    if info["password"] and info["token"]:
        info["service"], info["hub"] = station_status()
        seen = {} if seen is None else seen
        if time.monotonic() - seen.get("at", -1e9) > DONGLES_S:     # (its whole state: not at every look)
            seen.update(at=time.monotonic(), found=dongles())
        info["dongles"] = seen["found"]
    return info


def ask(prompt: str) -> str:
    """A question on this screen. Not input(): on a terminal Python writes its prompt to stderr, which is the journal."""
    print(prompt, end="", flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def ask_hidden(prompt: str) -> str:
    """A question whose answer is not shown."""
    fd = sys.stdin.fileno()
    before = termios.tcgetattr(fd)
    quiet = list(before)
    quiet[3] &= ~termios.ECHO
    try:
        termios.tcsetattr(fd, termios.TCSAFLUSH, quiet)
        return ask(prompt)
    except UnicodeDecodeError:                               # (its text would name what was typed)
        raise ValueError("Only plain characters can be typed") from None
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, before)
        print()


def run(argv: list[str]) -> bool:
    """A command on this screen, with Ctrl-C working for it (not for us). Its errors go to the screen too (fd 1): the
    password prompts are written there (PAM), and the service's own stderr is the journal."""
    sys.stdout.flush()
    return subprocess.run(argv, check=False, stderr=1,
                          preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)).returncode == 0


def may_change() -> bool:
    """The admin password, asked by su itself (run as nobody, so that it has to ask)."""
    print("The computer's password:", flush=True)
    return run(["runuser", "-u", "nobody", "--", "su", USER, "-c", "true"])


def enter_keys() -> None:
    if not password_set(read(SHADOW)):
        print("\nFirst, a new password for this computer (typing stays hidden). Write it down.\n", flush=True)
        if not run(["passwd", USER]):
            print("\nThe password was not set.")
            return
    print("\nNow the station's keys (typing stays hidden).\n", flush=True)
    if run([CLI, "secrets"]):
        print("\nSaved.")


KINDS = {"psk": "password", "open": "no password"}


def wifi_menu() -> bool:
    """Look, choose, try. False: went back without trying anything."""
    print("\033[2J\033[HWi-Fi\n\nLooking for networks...", flush=True)
    names = netcheck.radios(netcheck.cards())
    try:
        found = wifi.look()[:20]
        print()
        for i, n in enumerate(found, 1):
            print(f"  {i:2}  {wifi.shown(n['name']):32}  {KINDS.get(n['kind'], 'not supported yet')}")
        if not found:
            print("  None found.")
        print("\n  Enter  back\n")
        typed = ask("A number, or the name of a hidden network: ")
        if not typed:
            return False
        net = pick(typed, found)
        hidden = net is None
        if hidden and re.fullmatch(r"\s*\d{1,2}\s*", typed):       # (a mistyped number, not a network's name)
            print("No such number.")
            return True
        name, kind = (typed, "psk") if hidden else (net["name"], net["kind"])
        if kind not in KINDS:
            user = " (networks with a user name)" if kind == "8021x" else ""
            print(f"That kind of network is not supported yet{user}.")
            return True
        password = ""
        if kind == "psk":
            password = ask_hidden("Password (typing stays hidden" + (", empty if it has none" if hidden else "") + "): ")
            if hidden and not password:
                kind = "open"
        print("Trying it (up to a minute)...", flush=True)
        kept, words = netcheck.set_wifi(name, kind, password, hidden)
        print(words)
        if not kept and netcheck.NO_HUB in words:
            print("To use it anyway, forget the saved one first (5).")
        return True
    finally:
        wifi.done_looking(names)


def network_menu() -> None:
    print("\033[2J\033[HNetwork\n")
    card_list = netcheck.cards()
    print("\n".join(netcheck.describe(card_list, netcheck.FIXED.exists())))
    radio, saved = bool(netcheck.radios(card_list)), wifi.saved()
    if saved:
        print(f"Wi-Fi network: {wifi.shown(wifi.name_of(saved[0]))}")
    print("\n  1  Automatic address\n  2  Fixed address\n  3  This network's own time server")
    if radio:
        print("  4  Wi-Fi" + ("\n  5  Forget Wi-Fi" if saved else ""))
    print("  Enter  back\n")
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
        elif choice == "4" and radio:
            if not wifi_menu():
                return
        elif choice == "5" and radio and saved:
            netcheck.forget_wifi()
            print("Wi-Fi forgotten.")
        else:
            return
    except ValueError as e:
        print(e)
    except OSError as e:
        print(f"That did not work: {e.strerror or type(e).__name__}")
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
    if password and info["token"] and word == "d":
        if may_change():
            dongle_menu()
        else:
            refused()
        return
    if password and info["token"] and word != "k":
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
    shown: list[str] = []
    drawn_at = 0.0
    RUN.mkdir(parents=True, exist_ok=True)
    try:
        netcheck.revert_trial()                                 # the power went while a setting was being tried
    except OSError as e:                                        # (its marker stays; the screen goes on)
        print(f"netcheck: {e}", file=sys.stderr)
    wifi.done_looking(netcheck.radios(netcheck.cards()))        # (the screen went while looking for networks)
    network, seen = Network(), {}
    while True:
        info = gather(network.problem, seen)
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
            seen.clear()


if __name__ == "__main__":
    sys.exit(main())
