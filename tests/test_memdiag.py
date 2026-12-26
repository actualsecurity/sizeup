"""What grows in the hub's memory (sizeup/memdiag.py): off by default, a diff by line and type with numbers only, the
container's memory, and admins only on the hub."""

import json
import subprocess
import sys
import tracemalloc
from pathlib import Path

import pytest

from sizeup import memdiag
from sizeup.memdiag import MemDiag, cgroup_memory
from tests.test_access import AUD, TEAM, jwks, jwt, keys, req  # noqa: F401  (fixtures)
from tests.test_cloud import HubRun, hub_cfg
from tests.test_roles import CASEY, JORDAN, VAL, people

SECRET = "a-value-nobody-may-see-7f3a"
HOARD: list = []


class Leak:                     # (a dict of plain values isn't tracked by gc: a class instance is)
    def __init__(self, v):
        self.v = v


@pytest.fixture
def diag():
    d = MemDiag(cgroup=lambda: None)
    yield d
    d.stop()
    HOARD.clear()


def test_it_is_off_until_started_and_a_snapshot_without_it_says_so(diag):
    assert not tracemalloc.is_tracing() and diag.status()["tracing"] is False
    assert "error" in diag.snap() and not tracemalloc.is_tracing()


def test_the_diff_names_the_growing_line_and_type_and_nothing_of_the_data():
    """In a process of its own: tracemalloc sees every thread, and whatever earlier tests left running in this one can
    allocate more than the "leak" and push it out of the first lines."""
    r = subprocess.run([sys.executable, "-c", "from tests.test_memdiag import diff_of_a_leak; diff_of_a_leak()"],
                       cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr


def diff_of_a_leak():
    diag = MemDiag(cgroup=lambda: None)
    diag.start()
    assert diag.snap()["traced"] >= 0 and "lines" not in diag.last      # the first: nothing to diff against yet
    HOARD.extend(Leak(SECRET + str(i)) for i in range(20000))           # the "leak": this file, Leak objects
    out = diag.snap()
    assert any(x["where"].startswith("tests/test_memdiag.py:") and x["bytes"] > 500_000 for x in out["lines"][:3])
    assert any(t["type"] == "Leak" and t["count"] >= 20000 for t in out["types"])
    assert len(out["lines"]) <= memdiag.TOP and len(out["types"]) <= memdiag.TOP
    text = json.dumps(out)
    assert SECRET not in text and "/Users/" not in text and "/home/" not in text


def test_it_stops_itself_after_the_limit(diag, monkeypatch):
    t = [1000.0]
    diag.mono = lambda: t[0]
    diag.start()
    t[0] += memdiag.MAX_ON_S + 1
    assert diag.status()["tracing"] is False and not tracemalloc.is_tracing()      # a GET alone stops it


def test_the_containers_memory_from_cgroup_v2_v1_or_none(tmp_path):
    (tmp_path / "memory.current").write_text("1073741824\n")
    (tmp_path / "memory.max").write_text("2147483648\n")
    assert cgroup_memory(str(tmp_path)) == {"used": 1 << 30, "working": 1 << 30, "limit": 1 << 31, "pct": 50.0}
    (tmp_path / "memory.stat").write_text("anon 1\nactive_file 2\ninactive_file 536870912\nfile 3\n")
    m = cgroup_memory(str(tmp_path))                     # the working set: inactive file cache doesn't count
    assert m["used"] == 1 << 30 and m["working"] == 1 << 29 and m["pct"] == 25.0
    (tmp_path / "memory.stat").unlink()
    (tmp_path / "memory.max").write_text("max\n")
    assert cgroup_memory(str(tmp_path))["limit"] is None
    v1 = tmp_path / "v1"
    (v1 / "memory").mkdir(parents=True)
    (v1 / "memory" / "memory.usage_in_bytes").write_text("512\n")
    (v1 / "memory" / "memory.limit_in_bytes").write_text("1024\n")
    assert cgroup_memory(str(v1))["pct"] == 50.0
    (v1 / "memory" / "memory.stat").write_text("cache 400\ntotal_inactive_file 256\n")
    assert cgroup_memory(str(v1)) == {"used": 512, "working": 256, "limit": 1024, "pct": 25.0}
    assert cgroup_memory(str(tmp_path / "nothing")) is None


@pytest.fixture
def access_hub(tmp_path, jwks):  # noqa: F811
    h = HubRun(hub_cfg(tmp_path, cloud_access_team=TEAM, cloud_access_aud=AUD))
    h.server.access.certs_url = jwks.url
    h.server.access.log = lambda m: None
    yield h
    h.close()
    memdiag.DIAG.stop()


def test_only_an_admin_reads_or_runs_it_and_it_is_in_the_activity(keys, access_hub, monkeypatch):  # noqa: F811
    h = access_hub
    # the diff itself is tested above: here a quick one, since a real snapshot of a whole test worker (tracing on)
    # can take longer than the request's 10 s
    monkeypatch.setattr(memdiag.DIAG, "snap", lambda: setattr(memdiag.DIAG, "last", {"lines": [], "types": []})
                        or memdiag.DIAG.last)
    people(h.app.cad)
    path = h.url + "/api/cad/perf/mem"
    assert req(path)[0] == 401
    for who in (JORDAN, VAL):
        hdr = {"Cf-Access-Jwt-Assertion": jwt(keys[0], email=who)}
        assert req(path, headers=hdr)[0] == 403
        assert req(path, "POST", {"do": "start"}, hdr)[0] == 403
    assert not tracemalloc.is_tracing()
    admin = {"Cf-Access-Jwt-Assertion": jwt(keys[0], email=CASEY)}
    assert req(path, "POST", {"do": "nope"}, admin)[0] == 400
    code, out = req(path, "POST", {"do": "start"}, admin)
    assert code == 200 and out["tracing"] is True
    assert req(path, "POST", {"do": "snap"}, admin)[0] == 200
    code, out = req(path, "POST", {"do": "snap"}, admin)
    assert code == 200 and "lines" in out and "types" in out
    code, out = req(path, headers=admin)
    assert code == 200 and out["tracing"] is True and out["last"]["lines"] == out["last"]["lines"]
    assert req(path, "POST", {"do": "stop"}, admin)[1]["tracing"] is False and not tracemalloc.is_tracing()
    said = {(r["email"], r["summary"]) for r in h.app.cad.activity.rows()}
    assert (CASEY, "Hub memory tracing: start") in said
