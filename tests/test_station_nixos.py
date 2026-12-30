"""The NixOS station (deploy/station/nixos/): the same versions as install-linux.sh, and its setup script."""

from __future__ import annotations

import grp
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STATION = ROOT / "deploy" / "station"
NIXOS = STATION / "nixos"
PROGRAMS = (NIXOS / "programs.nix").read_text()
INSTALLER = (STATION / "install-linux.sh").read_text()

spec = importlib.util.spec_from_file_location("nixos_setup", NIXOS / "setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def pin(name: str) -> str:
    return re.search(rf'^{name}="([^"]+)"', INSTALLER, re.M)[1]


@pytest.mark.parametrize("name", ["RTLSDR", "TR", "WHISPER"])
def test_the_versions_install_linux_pins(name):
    assert f'rev = "{pin(name + "_COMMIT")}"' in PROGRAMS
    assert f'version = "{pin(name + "_TAG").lstrip("v")}"' in PROGRAMS


def test_the_model_install_linux_pins():
    file, sha = re.search(r"small\.en-q5_1\)\s+echo \"(\S+) ([0-9a-f]{64})\"", INSTALLER).groups()
    assert f"/resolve/{pin('MODEL_REV')}/{file}" in PROGRAMS and f'sha256 = "{sha}"' in PROGRAMS


def test_every_service_file_has_its_place():
    """A service added to deploy/station/systemd is added to station.nix too, or named here with the reason."""
    elsewhere = {"sizeup-usbfs.service",                                                    # a kernel parameter there
                 "sizeup-update.path", "sizeup-update.service", "sizeup-update.timer"}      # its own: update.py
    text = (NIXOS / "station.nix").read_text()
    for f in (STATION / "systemd").glob("sizeup-*"):
        assert (f' unit "{f.name}"' in text) != (f.name in elsewhere), f.name


@pytest.fixture
def places(tmp_path):
    for d in ("opt/models", "etc", "home"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def run_system(places, *links):
    setup.system(ROOT, list(links), opt=places / "opt", etc=places / "etc", group=grp.getgrgid(os.getgid()).gr_name)


def test_a_config_only_where_there_is_none(places):
    conf, template = places / "etc/config.toml", (STATION / "config.station.toml").read_bytes()
    run_system(places)
    assert conf.read_bytes() == template and conf.stat().st_mode & 0o777 == 0o640
    conf.write_bytes(template + b"# mine\n")
    run_system(places)
    assert conf.read_bytes().endswith(b"# mine\n")
    conf.write_bytes(b"")                                                                   # what a power cut leaves
    run_system(places)
    assert conf.read_bytes() == template
    assert not [p for p in (places / "etc").iterdir() if p.name.endswith(".new")]


def test_links_follow_the_build(places):
    run_system(places, "readsb=/nix/store/a", "models/whisper.bin=/nix/store/m")
    run_system(places, "readsb=/nix/store/b", "models/whisper.bin=/nix/store/m")
    assert os.readlink(places / "opt/readsb") == "/nix/store/b"
    assert os.readlink(places / "opt/models/whisper.bin") == "/nix/store/m"


def test_trunk_recorders_directory(places):
    home = places / "home"
    setup.state(ROOT, home)
    setup.state(ROOT, home)                                                                 # (each start again)
    c = json.loads((home / "trunk-recorder/config.json").read_text())
    assert c["captureDir"] == f"{home}/captures/p25" and (home / "captures/p25-tmp").is_dir()
    assert all(s["unitScript"] == "./unit-event.sh" for s in c["systems"])
    assert os.access(home / "trunk-recorder/unit-event.sh", os.X_OK)
    for src in (ROOT / "deploy/trunk-recorder/systems").glob("*/config.json"):
        if not (src.parent / "probe.json").exists():
            c = json.loads((home / "trunk-recorder/systems" / src.parent.name / "config.json").read_text())
            assert c["captureDir"] == f"{home}/captures/p25-{src.parent.name}"
            assert all(s["unitScript"] == "../../unit-event.sh" for s in c["systems"])


def test_one_thing_that_fails_stops_none_of_the_others(places, monkeypatch):
    """A full disk, say: what can be done is done, and the service fails so that it is tried again."""
    monkeypatch.setattr(setup, "FAILED", [])
    whole = setup.put

    def full(path, *a):
        if path.name in ("config.json", "config.toml.dist"):
            raise OSError(28, "No space left on device")
        whole(path, *a)

    monkeypatch.setattr(setup, "put", full)
    setup.system(ROOT, ["whisper=/nix/store/w"], opt=places / "opt", etc=places / "etc", group=grp.getgrgid(os.getgid()).gr_name)
    assert (places / "etc" / "config.toml").stat().st_size and (places / "opt" / "whisper").is_symlink()
    setup.state(ROOT, places / "home")
    assert (places / "home" / "trunk-recorder" / "unit-event.sh").is_file()
    assert {"config.toml.dist", "P25"} <= set(setup.FAILED)
    nix = (NIXOS / "station.nix").read_text()
    assert 'Restart = "on-failure"' in nix and "Requires=sizeup-setup" not in nix


def test_a_build_holds_no_secret():
    for f in (p for p in NIXOS.iterdir() if p.is_file()):
        text = f.read_text()
        assert not re.search(r"sz1\.[\w-]+\.|PRIVATE KEY|SIZEUP_(STATION_TOKEN|ACCESS_CLIENT_\w+)=", text), f.name


def test_new_settings_wait_until_the_way_back_can_read_them(tmp_path):
    """setup.py tells configupdate.py which sizeup this PC would go back to."""
    for n, rel in ((1, "one"), (2, "two"), (10, "three")):
        (tmp_path / rel).mkdir()
        (tmp_path / f"sys-{rel}/etc").mkdir(parents=True)
        (tmp_path / f"sys-{rel}/etc/sizeup-release").symlink_to(tmp_path / rel)
        (tmp_path / f"system-{n}-link").symlink_to(tmp_path / f"sys-{rel}")
    profile = tmp_path / "system"
    assert setup.leaving(tmp_path / "three", profile) == str(tmp_path / "two")
    assert setup.leaving(tmp_path / "two", profile) == str(tmp_path / "three")
    assert setup.leaving(tmp_path / "one", tmp_path / "none/system") == ""
