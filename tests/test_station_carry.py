"""sizeup-station carry (sizeup/cloud/carry.py): a station's settings to the machine that takes its place."""

from __future__ import annotations

import io
import json
import os
import tarfile

import pytest

from sizeup.cloud import carry
from sizeup.cloud.outbox import open_outbox

CONFIG = '[station]\nid = "test-one"\nname = "Test one"\n[cloud]\nrole = "station"\n'
MODES = {"00000101": "fm", "_set_by": {"00000101": "person"}}


def machine(path, config=CONFIG, **files):
    (path / "etc/sizeup").mkdir(parents=True)
    (path / "var/lib/sizeup/captures").mkdir(parents=True)
    (path / "var/lib/sizeup/state").mkdir()
    (path / carry.CONFIG).write_text(config)
    for name, d in files.items():
        full = next(n for n in carry.FILES if n.endswith(f"/{name}.json"))
        (path / full).write_text(d if isinstance(d, str) else json.dumps(d))
    return path


def unpack(file, root, answer="YES", running=False):
    said = []
    done = carry.unpack(file, root, ask=lambda q: answer, out=said.append, owner=(os.getuid(), os.getgid()), running=lambda: running)
    return done, "\n".join(said)


@pytest.fixture
def old(tmp_path):
    return machine(tmp_path / "old", sdr_modes=MODES, antenna_groups={"groups": []}, cloud={"forward": True})


@pytest.fixture
def file(old, tmp_path):
    carry.pack(tmp_path / "carry", old, out=lambda s: None)
    return tmp_path / "carry"


def test_there_and_back(file, tmp_path):
    new = machine(tmp_path / "new", config='[station]\nid = "spare"\n', live_gains={"x": 1})
    done, said = unpack(file, new)
    assert done and "secrets" in said
    assert (new / carry.CONFIG).read_text() == CONFIG
    assert json.loads((new / "var/lib/sizeup/captures/sdr_modes.json").read_text()) == MODES
    assert '"spare"' in (new / (carry.CONFIG + ".before-carry")).read_text()
    gains = new / "var/lib/sizeup/captures/live_gains.json"                  # the spare's own: not mixed in
    assert not gains.exists() and gains.with_name(gains.name + ".before-carry").exists()


def test_nothing_without_the_word_or_while_it_runs(file, tmp_path):
    new = machine(tmp_path / "new", config="[station]\n")
    assert unpack(file, new, answer="yes")[0] is False
    with pytest.raises(carry.Problem, match="stop first"):
        unpack(file, new, running=True)
    assert (new / carry.CONFIG).read_text() == "[station]\n"


@pytest.mark.parametrize("line", ['token = "sz1.x.y"', 'access_client_secret = "s"', 'access_client_id = "c"', 'google_key = "k"', 'ntfy_topic = "t"'])
def test_a_config_with_a_secret_is_not_packed(tmp_path, line):
    m = machine(tmp_path / "m", config=CONFIG + line + "\n")
    with pytest.raises(carry.Problem, match="secrets"):
        carry.pack(tmp_path / "f", m)
    assert not (tmp_path / "f").exists()


def test_the_file_is_only_its_owners(file):
    assert file.stat().st_mode & 0o777 == 0o600


def test_it_says_what_still_waits_for_the_hub(old, tmp_path):
    said = []
    carry.pack(tmp_path / "f", old, out=said.append)
    assert "can't tell" in said[-1]
    box = open_outbox(old / "var/lib/sizeup/state/outbox.sqlite")
    carry.pack(tmp_path / "f", old, out=said.append)
    assert said[-1] == "Waiting for the hub: nothing"
    box.add("traffic", {"id": "x"})
    box.add_stt({"id": "y"}, b"flac", {})
    carry.pack(tmp_path / "f", old, out=said.append)
    assert "2. Let it send" in said[-1]


def test_a_damaged_side_file_is_left_out_and_said(tmp_path):
    m, said = machine(tmp_path / "m", sdr_modes="{", cloud={"forward": True}), []
    carry.pack(tmp_path / "f", m, out=said.append)
    assert any("each dongle's job" in s and "Left out" in s for s in said)
    assert not any(n.endswith("sdr_modes.json") for n in carry.read(tmp_path / "f"))


def made(path, *entries):
    with tarfile.open(path, "w:gz") as t:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            info.type, info.size = kind, len(data) if kind == tarfile.REGTYPE else 0
            info.linkname = "/etc/shadow" if kind != tarfile.REGTYPE else ""
            t.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
    return path


@pytest.mark.parametrize("entry", [("../../etc/passwd", b"x", tarfile.REGTYPE), ("/etc/passwd", b"x", tarfile.REGTYPE),
                                   ("etc/sizeup/station.env", b"x", tarfile.REGTYPE), (carry.CONFIG, b"", tarfile.SYMTYPE),
                                   ("var/lib/sizeup/state/cloud.json", b"[1]", tarfile.REGTYPE)])
def test_any_other_file_is_refused(tmp_path, entry):
    ours = [(carry.ABOUT, b"{}", tarfile.REGTYPE)] + ([] if entry[0] == carry.CONFIG else [(carry.CONFIG, CONFIG.encode(), tarfile.REGTYPE)])
    with pytest.raises(carry.Problem):
        carry.read(made(tmp_path / "f", *ours, entry))


def test_not_a_carry_file(tmp_path):
    (tmp_path / "f").write_bytes(b"hello")
    with pytest.raises(carry.Problem):
        carry.read(tmp_path / "f")
