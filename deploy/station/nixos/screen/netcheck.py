#!/usr/bin/env python3
"""The station's network, for its own screen (screen.py): each card's address, why the hub can't be reached, and what can
be set by hand (a fixed address, the network's own time server, Wi-Fi: wifi.py), tried first and put back when it doesn't
work. A certificate that isn't the site's own is only ever reported: checking is never turned off and nothing is added.

    netcheck.py status | auto | fixed ADDRESS/PREFIX GATEWAY DNS[,DNS] | time [SERVER] | rejoin        (root)
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))     # (python3 -I: its own folder is not there)
import wifi  # noqa: E402

SYS = Path("/sys/class/net")
FIXED = Path("/etc/systemd/network/10-sizeup-fixed.network")
TRIAL = Path("/var/lib/sizeup-net/trial.json")
CHRONY = Path("/var/lib/sizeup-net/site.sources")
AWAY = Path("/run/sizeup-screen/wifi-away")             # Wi-Fi was not joined at the last look (rejoin)
CHECK_URL = "http://cp.cloudflare.com/generate_204"      # answers 204, unless a sign-in page sits in the way
# what a running station needs; the hub first
HUB = "sizeup.actualsecurity.org"
HOSTS = ((HUB, 443), ("cache.nixos.org", 443))


def read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def ip_json(*args: str) -> list[dict]:
    try:
        out = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, check=False).stdout
        return json.loads(out or "[]")
    except (OSError, ValueError):
        return []


def cards() -> list[dict]:
    """The wired and Wi-Fi cards: name, MAC, whether a cable is in (Wi-Fi: joined to a network), its addresses."""
    addrs = {i.get("ifname"): i.get("addr_info") or [] for i in ip_json("addr")}
    out = []
    for card in [*sorted(SYS.glob("e*")), *sorted(SYS.glob("wl*"))]:
        mine = [a for a in addrs.get(card.name, []) if a.get("scope") == "global"]
        out.append({"name": card.name, "mac": read(card / "address"), "cable": read(card / "carrier") == "1",
                    "wifi": card.name.startswith("wl"),
                    "addresses": [f"{a['local']}/{a['prefixlen']}" for a in mine if a.get("family") == "inet"],
                    "addresses6": [a["local"] for a in mine if a.get("family") == "inet6"]})
    return out


def wired(card_list: list[dict]) -> list[dict]:
    return [c for c in card_list if not c.get("wifi")]


def radios(card_list: list[dict]) -> list[str]:
    return [c["name"] for c in card_list if c.get("wifi")]


def describe(card_list: list[dict], fixed: bool) -> list[str]:
    """What a network's owner asks for, one line a card."""
    out = []
    for c in card_list:
        radio = c.get("wifi")
        nothing = "no address" if c["cable"] else "not connected" if radio else "no cable"
        where = ", ".join(c["addresses"] or c["addresses6"][:1]) or nothing
        how = " (fixed)" if fixed and c["addresses"] and not radio else ""
        out.append(f"{'Wi-Fi' if radio else 'Card'} {c['mac']}   {where}{how}")
    return out or ["No network card found"]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def portal() -> bool:
    """A sign-in page: the check address answers something else than its empty 204."""
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(CHECK_URL, timeout=8) as r:
            return r.status != 204
    except urllib.error.HTTPError as e:
        return 300 <= e.code < 400 or e.code == 511
    except OSError:
        return False                                     # not reachable is not a sign-in page


def challenged(tls) -> bool:
    """Asked as the station asks, without its keys (whatever else is answered is fine): is it a challenge for browsers?"""
    try:
        tls.sendall(f"GET /api/station/hello HTTP/1.1\r\nHost: {HUB}\r\nUser-Agent: sizeup station\r\n"
                    "Accept: application/json\r\nConnection: close\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head and len(head) < 32768 and (part := tls.recv(4096)):
            head += part
    except OSError:
        return False
    lines = head.split(b"\r\n\r\n")[0].lower().split(b"\r\n")
    return any(name.strip() == b"cf-mitigated" and value.strip() == b"challenge"
               for name, _, value in (ln.partition(b":") for ln in lines))


def connect(host: str, port: int, card: str = "") -> socket.socket:
    """card: over this card whatever the routes say (host is an address then)."""
    if not card:
        return socket.create_connection((host, port), timeout=8)
    s = socket.socket()
    try:
        s.settimeout(8)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, card.encode())
        s.connect((host, port))
    except BaseException:
        s.close()
        raise
    return s


def probe(host: str, port: int, address: str = "", card: str = "") -> str:
    """ok | name | blocked | certificate | clock | challenge (Cloudflare's bot protection answers, not the hub)"""
    try:
        with connect(address or host, port, card) as s:
            if port == 443:
                with ssl.create_default_context().wrap_socket(s, server_hostname=host) as t:
                    if host == HUB and challenged(t):
                        return "challenge"
        return "ok"
    except socket.gaierror:
        return "name"
    except ssl.SSLCertVerificationError as e:
        return "clock" if e.verify_code in (9, 10) else "certificate"   # not yet valid, expired
    except OSError:                                                     # refused, reset, silent, not TLS
        return "blocked"


def why_no_wifi(saved: dict) -> tuple[str, str]:
    """No cable, and the saved Wi-Fi network isn't joined."""
    if not saved["found"] and saved["looking"]:
        return "wifi-looking", "Looking for the Wi-Fi network"
    if not saved["found"]:
        return "wifi-not-found", "No network: the Wi-Fi network is not found, and no cable"
    if saved["joining"] or saved["connected"]:
        return "wifi-joining", "Joining the Wi-Fi network"
    if saved["kind"] == "open":
        return "wifi-refused", "No network: the Wi-Fi network does not let this PC in"
    return "wifi-password", "No network: Wi-Fi does not let this PC in (wrong password?)"


def diagnose(card_list: list[dict], portal_there, probe_one, wifi_state=lambda: None) -> tuple[str, str]:
    """(code, plain words) of the first thing wrong; ("", "") when all is well."""
    if not card_list:
        return "no-card", "No network card found"
    linked = [c for c in card_list if c["cable"]]
    if not linked:
        if not radios(card_list):
            return "no-cable", "No network: check the cable"
        saved = wifi_state()
        return why_no_wifi(saved) if saved else ("no-cable", "No network: plug in a cable, or type N for Wi-Fi")
    if not any(c["addresses"] or c["addresses6"] for c in linked):
        what = "Wi-Fi is connected" if not wired(linked) else "the cable is in"
        return "no-address", f"No address: {what}, the network gave none"
    if portal_there():
        return "portal", "This network has a sign-in page: ask its owner to let this card through"
    results = {host: probe_one(host, port) for host, port in HOSTS}
    for code, words in (("clock", "The clock is wrong: set the network's time server"),
                        ("certificate", "The certificate of {} is not the site's own (the network inspects traffic)")):
        for host, got in results.items():
            if got == code:
                return code, words.format(host)
    bad = [host for host, got in results.items() if got not in ("ok", "challenge")]
    if not bad and "challenge" in results.values():
        return "challenge", "Cloudflare is blocking this station (bot protection): tell the sizeup admin"
    if not bad:
        return "", ""
    if len(bad) == len(HOSTS):
        if all(results[h] == "name" for h in bad):
            return "dns", "Names are not found: the network's DNS does not answer"
        return "no-internet", "No internet: the network answers, the internet does not"
    return "blocked", f"Blocked: this network does not let {bad[0]} through" + \
        (f" (and {len(bad) - 1} more)" if len(bad) > 1 else "")


def check() -> tuple[str, str]:
    return diagnose(cards(), portal, probe, wifi.state)


def parse_fixed(address: str, gateway: str, dns: str) -> tuple[str, str, list[str]]:
    """Checked and tidied, or ValueError in plain words."""
    if "/" not in address:
        raise ValueError("The address needs its size, for example 192.168.1.50/24")
    iface = ipaddress.IPv4Interface(address.strip())
    gw = ipaddress.IPv4Address(gateway.strip())
    net = iface.network
    if not 8 <= net.prefixlen <= 30:
        raise ValueError("The size after the / must be from 8 to 30 (most networks: 24)")
    for what, ip in (("address", iface.ip), ("gateway", gw)):
        if not usable(ip) or ip in (net.network_address, net.broadcast_address):
            raise ValueError(f"That {what} cannot be used by a computer")
    if gw not in net or gw == iface.ip:
        raise ValueError("The gateway must be another address in the same network")
    servers = []
    for text in (x for x in re.split(r"[ ,]+", dns.strip()) if x):
        server = ipaddress.ip_address(text)
        if "%" in text or not usable(server) or getattr(server, "ipv4_mapped", None):
            raise ValueError(f"Not a DNS server's address: {text}")
        servers.append(str(server))
    if not servers:
        raise ValueError("At least one DNS server")
    return str(iface), str(gw), servers


def usable(ip) -> bool:
    """An address another computer can be reached at."""
    zero = ip.version == 4 and int(ip) >> 24 == 0
    return not (zero or ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local or ip.is_reserved)


def network(mac: str, address: str, gateway: str, dns: list[str]) -> str:
    """Its name sorts before 50-wired (machine.nix), so it wins for this card."""
    return "\n".join(["[Match]", f"MACAddress={mac}", "", "[Network]", "DHCP=no", f"Address={address}",
                      f"Gateway={gateway}", *(f"DNS={d}" for d in dns), "Domains=~."]) + "\n"


def apply() -> bool:
    """The wired cards' settings, taken up."""
    try:
        ok = subprocess.run(["networkctl", "reload"], check=False).returncode == 0
        for c in wired(cards()):
            ok = subprocess.run(["networkctl", "reconfigure", c["name"]], check=False).returncode == 0 and ok
        return ok
    except OSError:
        return False


def sync_dir(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path: Path, text: str) -> None:
    """Whole or not at all, and on the disk when this returns (the power may go at any moment). Not secret: networkd
    and chrony read them as users of their own."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")             # (networkd reads *.network only)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), "w") as f:
        os.fchmod(f.fileno(), 0o644)
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    sync_dir(path.parent)


def remove(path: Path) -> None:
    if path.exists():
        path.unlink()
        sync_dir(path.parent)


def works() -> bool:
    """The new setting reaches the outside: a sign-in page or a foreign certificate still means the path works."""
    end = time.monotonic() + 60
    while True:
        time.sleep(5)
        code, _ = check()
        if code in ("", "portal", "certificate", "clock", "blocked", "challenge"):
            return True
        if time.monotonic() > end:
            return False


def revert_trial() -> bool:
    """A setting that was being tried when the power went: taken out again. The marker says what was there before; one
    that says nothing (empty, unreadable) changes nothing."""
    if not TRIAL.exists():
        return False
    try:
        marker = json.loads(TRIAL.read_text())
        radio = "wifi" in marker
        old = (str(marker["wifi"]), [str(n) for n in marker["kept"]]) if radio else marker["old"]
        if not radio and old is not None and not isinstance(old, str):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        remove(TRIAL)
        return False
    if radio:
        return revert_wifi(*old)                             # (an error of the disk leaves the marker: tried again)
    if old is None:
        remove(FIXED)
    else:
        write(FIXED, old)
    remove(TRIAL)
    apply()
    return True


def revert_wifi(new: str, kept: list[str]) -> bool:
    names = radios(cards())
    wifi.stop(names)
    wifi.put_back(new, kept)
    remove(TRIAL)
    if wifi.saved():
        wifi.start()
    return True


def on_wifi() -> str:
    """The Wi-Fi card that is joined and has an address, or ""."""
    return next((c["name"] for c in cards() if c["wifi"] and c["cable"] and c["addresses"]), "")


def over_wifi(wait: float = 30) -> bool:
    """The hub answers over Wi-Fi itself: its DNS, its way out, the cable left aside. (A wrong clock is not its fault.)"""
    end = time.monotonic() + wait
    while True:
        if card := on_wifi():
            said = wifi.command("resolvectl", f"--interface={card}", "-4", "--legend=no", "query", HUB, timeout=15)
            for address in re.findall(r"\b\d+\.\d+\.\d+\.\d+\b", said)[:2]:
                if probe(HUB, 443, address, card) in ("ok", "challenge", "clock"):
                    return True
        if time.monotonic() > end:
            return False
        time.sleep(3)


def joined(name: str, kind: str, wait: float = 60) -> str:
    """"" once the network is joined and gave an address, else what went wrong."""
    wifi.start()
    end, found, got_in = time.monotonic() + wait, False, False
    while True:
        saved = wifi.state() or {}
        found = found or bool(saved.get("found"))
        if saved.get("connected"):
            got_in = True
            if on_wifi():
                return ""
        if time.monotonic() > end:
            break
        time.sleep(2)
    if got_in:
        return "Joined, but the network gave no address"
    if not found:
        return "That network was not found"
    return "It did not let this PC in" + (": check the password" if kind == "psk" else "")


NO_HUB = "the hub can't be reached through it (a sign-in page, or no internet)"


def set_wifi(name: str, kind: str, password: str, hidden: bool = False, tried=joined, reaches=over_wifi) -> tuple[bool, str]:
    """Join this network. (kept, plain words); not kept: what was there before is put back. One that doesn't reach the
    hub never replaces a saved one. With none saved it is kept, and said: its owner may still have to let this PC in."""
    file, text = wifi.file_name(name, kind), wifi.contents(kind, password, hidden)
    names = radios(cards())
    if not names:
        raise ValueError("This PC has no Wi-Fi card")
    wifi.somebody()                                          # (rejoin keeps off while this is tried)
    revert_trial()                                           # (one left over, before its way back is overwritten)
    wifi.stop(names)
    kept = wifi.keep_aside()
    write(TRIAL, json.dumps({"wifi": file, "kept": kept}))
    why = "It did not work"
    try:
        wifi.only(file, text)
        said = tried(name, kind)
        out = not said and reaches()
        why = said or (f"Joined, but {NO_HUB}" if kept and not out else "")
    finally:
        if why:
            revert_trial()
    if why:
        return False, f"{why}. Put back as before."
    remove(TRIAL)                                            # first: from here on the new one stays
    wifi.drop_aside()
    return True, "Kept." if out else f"Kept, but {NO_HUB}."


def rejoin() -> bool:
    """Every few minutes (machine.nix): a saved network that isn't joined at two looks in a row gets iwd started afresh.
    iwd itself never tries a network again after one failed handshake (a router that is starting, say)."""
    if not wifi.busy() and '"wifi"' in read(TRIAL):
        return revert_trial()                                # (a try that could not be put back: a disk error)
    if not wifi.saved() or TRIAL.exists() or wifi.busy() or ((wifi.state() or {}).get("connected") and on_wifi()):
        AWAY.unlink(missing_ok=True)
        return False
    if not AWAY.exists():
        AWAY.parent.mkdir(parents=True, exist_ok=True)
        AWAY.touch()
        return False
    AWAY.unlink()
    wifi.start()
    return True


def forget_wifi() -> None:
    revert_trial()
    wifi.stop(radios(cards()))
    wifi.forget()


def set_fixed(address: str, gateway: str, dns: str, tried=works) -> bool:
    address, gateway, servers = parse_fixed(address, gateway, dns)
    with_cable = [c for c in wired(cards()) if c["cable"]]
    if not with_cable:
        raise ValueError("Plug the cable in first")
    revert_trial()                                           # (one left over, before its way back is overwritten)
    write(TRIAL, json.dumps({"old": FIXED.read_text() if FIXED.exists() else None}))     # what to go back to
    write(FIXED, network(with_cable[0]["mac"], address, gateway, servers))
    if apply() and tried():
        remove(TRIAL)
        return True
    revert_trial()
    return False


def set_auto() -> None:
    revert_trial()
    remove(FIXED)
    apply()


def time_answers(server: str) -> bool:
    """One NTP question."""
    for _ in range(3):
        try:
            family, _, _, _, where = socket.getaddrinfo(server, 123, type=socket.SOCK_DGRAM)[0]
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.settimeout(5)
                s.sendto(b"\x23" + bytes(47), where)
                reply = s.recv(48)
            if len(reply) == 48 and reply[0] & 7 == 4 and struct.unpack("!I", reply[40:44])[0]:
                return True
        except OSError:
            time.sleep(1)
    return False


def set_time(server: str, answers=time_answers) -> bool:
    """The network's own time server; "" goes back to the usual ones. Kept only when it answers."""
    server = server.strip()
    if server:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}", server):
            raise ValueError("A name or an address")
        if not answers(server):
            return False
        write(CHRONY, f"server {server} iburst prefer\n")
    else:
        remove(CHRONY)
    subprocess.run(["systemctl", "try-restart", "chronyd.service"], check=False)
    return True


def main(argv: list[str]) -> int:
    what, args = (argv[0] if argv else "status"), argv[1:]
    try:
        if what == "status" and not args:
            print("\n".join(describe(cards(), FIXED.exists()) + [check()[1] or "All reachable"]))
        elif what == "auto" and not args:
            set_auto()
        elif what == "rejoin" and not args:
            if rejoin():
                print("Wi-Fi was not joined: started again")
        elif what == "fixed" and len(args) == 3:
            if not set_fixed(*args):
                print("That did not work: put back as before.")
                return 1
        elif what == "time" and len(args) <= 1:
            if not set_time(args[0] if args else ""):
                print("That server does not answer: nothing changed.")
                return 1
        else:
            print(__doc__.split("\n\n")[-1].strip(), file=sys.stderr)
            return 2
    except ValueError as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
