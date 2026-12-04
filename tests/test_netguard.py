"""tests/netguard.py: no test reaches the network (only this machine), in any thread; @pytest.mark.network opts in."""

import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests import netguard

OUTSIDE = "192.0.2.1"            # TEST-NET-1: documentation only, never routed (and refused before a packet leaves)


@pytest.fixture
def refused():
    """The reaches the guard refuses in this test, taken so they don't fail it (they are what it checks)."""
    yield netguard.take
    netguard.take()


def test_an_outside_connect_is_refused_in_the_test_and_in_its_threads(refused):
    with pytest.raises(netguard.NetworkBlocked) as e:
        socket.create_connection((OUTSIDE, 443), timeout=1)
    assert isinstance(e.value, OSError) and "tests never reach the network" in str(e.value)
    errs = []

    def reach():
        s = socket.socket()
        try:
            errs.append(s.connect_ex((OUTSIDE, 80)))
        except OSError as x:
            errs.append(x)
        finally:
            s.close()
    t = threading.Thread(target=reach, name="leaky")
    t.start()
    t.join()
    assert isinstance(errs[0], netguard.NetworkBlocked)
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    with pytest.raises(netguard.NetworkBlocked):
        u.sendto(b"x", (OUTSIDE, 53))
    u.close()
    hits = refused()
    assert len(hits) == 3 and f"connect to {OUTSIDE}:443" in hits[0] and "tests/test_netguard.py" in hits[0]
    assert "'leaky'" in hits[1] and f"sendto {OUTSIDE}:53" in hits[2]


def test_a_dns_lookup_is_refused_and_urlopen_sees_it_as_an_unknown_name(refused):
    with pytest.raises(netguard.DnsBlocked):
        socket.getaddrinfo("example.com", 443)
    with pytest.raises(socket.gaierror):
        socket.gethostbyname("example.com")
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen("https://example.com/", timeout=1)
    assert [h.split(" (")[0] for h in refused()] == ["DNS lookup of example.com"] * 3


def test_this_machine_is_always_allowed():
    for host in ("localhost", "LOCALHOST.", "127.0.0.1", "127.8.9.10", "::1", "[::1]", "0.0.0.0", "::", "::ffff:127.0.0.1",
                 "a.localhost", None):
        assert netguard.local_host(host), host
    for host in ("example.com", OUTSIDE, "10.0.0.1", "169.254.169.254", "::ffff:192.0.2.1", "localhost.example.com"):
        assert not netguard.local_host(host), host
    assert not netguard.needs_dns(OUTSIDE) and not netguard.needs_dns(socket.gethostname())    # no name server asked
    assert netguard.needs_dns("example.com")
    socket.getaddrinfo("localhost", 80)
    socket.getaddrinfo(OUTSIDE, 80)                                       # an IP literal: no DNS (its connect is refused)

    class Hello(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"hi")

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Hello)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for host in ("127.0.0.1", "localhost"):
            with urllib.request.urlopen(f"http://{host}:{srv.server_address[1]}/", timeout=5) as r:
                assert r.read() == b"hi"
    finally:
        srv.shutdown()
        srv.server_close()
    a, b = socket.socketpair()                                            # a unix socket pair: not the network
    a.sendall(b"x")
    assert b.recv(1) == b"x"
    a.close()
    b.close()


@pytest.mark.network
def test_a_marked_test_may_reach_out():
    """(Checks the switch only: no test in the suite reaches a real site.)"""
    assert netguard._state["allow"]


@pytest.fixture(scope="module")
def module_roads(tmp_path_factory):
    """Built as a module-scoped app builds its own (tests/test_audio_range.py's hub): before any per-test fixture runs."""
    from sizeup.config import load
    from sizeup.roads import Roads
    p = tmp_path_factory.mktemp("roads") / "config.toml"
    p.write_text("")
    return Roads.from_config(load(p), log=lambda m: None)


def test_a_module_scoped_app_gets_no_real_data_source(module_roads):
    """CI run 47309030010: a module-scoped hub's roads were built with 511NY's, the Thruway's and the county's real
    addresses (the per-test fixtures hadn't run yet), so its thread fetched the real camera list and swept nyssnapshot.com.
    conftest.py's session fixture turns the default addresses off before any fixture of any scope."""
    assert not module_roads.configured and not [p.name for p in module_roads.providers if p.configured]
