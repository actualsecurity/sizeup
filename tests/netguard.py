"""Tests never reach the network: every socket a test (or any thread in the test process) opens goes to this machine.

This repository is public and its CI runs on shared runners: a test that reaches a real site leaks what it sends, leans
on a data provider's rate limits and terms, and passes or fails with someone else's server. tests/conftest.py installs
this guard once per process, at import (the pytest controller and every pytest-xdist worker import it), by patching the
socket module at the class and module level, so it covers threads a test starts and threads an earlier test left
running alike (the per-source urlopen guards in conftest.py are put back after each test; this one never is):

    socket.socket.connect / connect_ex / sendto    refused unless the address is this machine: 127.0.0.0/8, ::1 (and
                                                   ::ffff:127.x), 0.0.0.0 / :: (which mean this machine), "localhost"
                                                   (and *.localhost), or not an internet address at all (a unix socket)
    socket.getaddrinfo / gethostbyname(_ex)        DNS is the network too: a name is resolved only when it is this
                                                   machine's (the above, or its own hostname); an IP literal needs no DNS

A refused connect is NetworkBlocked (an OSError: the code under test sees what it would see offline, ENETUNREACH), a
refused lookup is DnsBlocked (a socket.gaierror: an unknown name). Either is also recorded, and the test it happened in
fails at teardown naming each one (conftest.py's _no_network: code that swallows the error can't hide it). A reach made
between tests (a thread left running) is charged to the next test.

A test that genuinely needs the network opts in with @pytest.mark.network (none in the suite today). While it runs,
every thread may reach out. Not covered: a child process a test starts (its own interpreter), and Chromium under
Playwright (a process of its own; the tests point it at this machine's servers, and Playwright's driver talks over pipes).
"""

from __future__ import annotations

import errno
import ipaddress
import os
import socket
import threading
import traceback

MARK = "network"
HINT = "tests never reach the network (tests/netguard.py): use a local fake or a fixture, or mark the test @pytest.mark.network"
LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})

_state = {"installed": False, "allow": False}
_lock = threading.Lock()
_hits: list[str] = []
_real: dict = {}


class NetworkBlocked(OSError):
    """A connect (or sendto) to an address that isn't this machine's, refused by the test guard."""


class DnsBlocked(socket.gaierror):
    """A name lookup for a name that isn't this machine's, refused by the test guard."""


def _ip(host: str):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    return ip.ipv4_mapped or ip if ip.version == 6 else ip


def _clean(host) -> str:
    if isinstance(host, (bytes, bytearray)):
        host = bytes(host).decode("ascii", "replace")
    h = str(host).strip().lower().rstrip(".")
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h.split("%", 1)[0]                   # an IPv6 scope id (fe80::1%en0)


def local_host(host) -> bool:
    """host (a name or an address) is this machine."""
    if host is None:
        return True                             # (getaddrinfo(None, port): the wildcard, for a bind)
    h = _clean(host)
    if h in LOCAL_NAMES or h.endswith(".localhost"):
        return True
    ip = _ip(h)
    return ip is not None and (ip.is_loopback or ip.is_unspecified)


def _own_name(host) -> bool:
    try:
        return _clean(host) in {_clean(_real["gethostname"]()), ""}
    except OSError:
        return False


def needs_dns(host) -> bool:
    """Resolving host asks a name server (not an IP literal, not this machine's own name)."""
    return not (local_host(host) or _ip(_clean(host)) is not None or _own_name(host))


_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + os.sep


def _where() -> str:
    """The innermost frame of this repository's own code (sizeup/, tests/, tools/) that made the call: where to look."""
    for f in reversed(traceback.extract_stack()):
        p = os.path.abspath(f.filename)
        if p.startswith(_ROOT) and p != os.path.abspath(__file__) and "site-packages" not in p:
            return f"{os.path.relpath(p, _ROOT)}:{f.lineno}"
    return "?"


def _refuse(what: str, exc: type[OSError], code: int) -> OSError:
    line = f"{what} (thread {threading.current_thread().name!r}, at {_where()})"
    with _lock:
        _hits.append(line)
    return exc(code, f"{line}: {HINT}")


def _inet(sock, address) -> bool:
    return sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and len(address) >= 2


def install() -> None:
    """Patch the socket module, once per process."""
    if _state["installed"]:
        return
    _state["installed"] = True
    S = socket.socket
    _real.update(connect=S.connect, connect_ex=S.connect_ex, sendto=S.sendto, getaddrinfo=socket.getaddrinfo,
                 gethostbyname=socket.gethostbyname, gethostbyname_ex=socket.gethostbyname_ex,
                 gethostname=socket.gethostname)

    def connect(self, address):
        if not _state["allow"] and _inet(self, address) and not local_host(address[0]):
            raise _refuse(f"connect to {address[0]}:{address[1]}", NetworkBlocked, errno.ENETUNREACH)
        return _real["connect"](self, address)

    def connect_ex(self, address):
        if not _state["allow"] and _inet(self, address) and not local_host(address[0]):
            raise _refuse(f"connect to {address[0]}:{address[1]}", NetworkBlocked, errno.ENETUNREACH)
        return _real["connect_ex"](self, address)

    def sendto(self, data, *args):
        address = args[-1] if args else None
        if not _state["allow"] and _inet(self, address) and not local_host(address[0]):
            raise _refuse(f"sendto {address[0]}:{address[1]}", NetworkBlocked, errno.ENETUNREACH)
        return _real["sendto"](self, data, *args)

    def getaddrinfo(host, *a, **kw):
        if not _state["allow"] and needs_dns(host):
            raise _refuse(f"DNS lookup of {_clean(host)}", DnsBlocked, socket.EAI_NONAME)
        return _real["getaddrinfo"](host, *a, **kw)

    def gethostbyname(host):
        if not _state["allow"] and needs_dns(host):
            raise _refuse(f"DNS lookup of {_clean(host)}", DnsBlocked, socket.EAI_NONAME)
        return _real["gethostbyname"](host)

    def gethostbyname_ex(host):
        if not _state["allow"] and needs_dns(host):
            raise _refuse(f"DNS lookup of {_clean(host)}", DnsBlocked, socket.EAI_NONAME)
        return _real["gethostbyname_ex"](host)

    S.connect, S.connect_ex, S.sendto = connect, connect_ex, sendto
    socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex = getaddrinfo, gethostbyname, gethostbyname_ex


def allow(on: bool) -> None:
    """Let every thread reach the network (a test marked @pytest.mark.network), or not."""
    _state["allow"] = bool(on)


def take() -> list[str]:
    """The reaches refused since the last take()."""
    with _lock:
        out = list(_hits)
        _hits.clear()
    return out
