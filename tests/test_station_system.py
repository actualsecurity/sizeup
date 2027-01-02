"""The stations' system version moves forward, and nothing else with it (tools/station_system.py, #1773)."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("station_system", ROOT / "tools/station_system.py")
ss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ss)

OLD = json.loads((ROOT / "deploy/station/nixos/flake.lock").read_text())


def newer(**kw) -> dict:
    lock = copy.deepcopy(OLD)
    ss.pin(lock).update({"rev": "a" * 40, "narHash": "sha256-" + "A" * 43 + "=",
                         "lastModified": ss.pin(OLD)["lastModified"] + 14 * 86400} | kw)
    return lock


def test_a_newer_commit_of_the_same_release_is_fine():
    assert ss.problem(OLD, newer()) == ""


@pytest.mark.parametrize("kw,why", [
    ({"lastModified": 1}, "the new pin isn't newer"),
    ({"owner": "somebody"}, "more than the pinned commit changed"),
    ({"rev": "main"}, "the new pin isn't a commit with its hash"),
    ({"narHash": ""}, "the new pin isn't a commit with its hash"),
])
def test_anything_else_is_refused(kw, why):
    assert ss.problem(OLD, newer(**kw)) == why


def test_another_release_or_source_is_refused():
    lock = newer()
    lock["nodes"]["nixpkgs"]["original"]["ref"] = "nixos-unstable"
    assert ss.problem(OLD, lock) == "more than the pinned commit changed"
    lock = newer()
    lock["nodes"]["more"] = {}
    assert ss.problem(OLD, lock) == "more than the pinned commit changed"
    assert ss.problem(OLD, {}).startswith("not a lock file")


def test_the_text_names_what_changes_and_a_restart_for_a_new_kernel():
    said = ss.text(OLD, newer(), {"linux": "6.1", "openssl": "3.1"}, {"linux": "6.2", "openssl": "3.1"})
    assert "- linux: 6.1 → 6.2" in said and "openssl" not in said and "restarts its PC" in said
    assert "The same kernel." in ss.text(OLD, newer(), {"linux": "6.1"}, {"linux": "6.1"})
