"""Shared station setup apart from a station's own details (#1572): trunk-recorder's patch in a file of its own, the
code over HTTPS for a new station (an installed one keeps SSH), and a new station that starts empty-handed."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest

from sizeup.cloud import autoupdate, configupdate, stations
from sizeup.config import NEW_STATION_ID, STATION_TOKEN_ID, load
from tests.station_template import TEMPLATE, first_station

ROOT = Path(__file__).resolve().parent.parent
STATION = ROOT / "deploy" / "station"
PATCH = STATION / "trunk-recorder.patch"
INSTALLER = (STATION / "install-linux.sh").read_text()
SHA = "a" * 40
# The build directory every installed station has (trunk-recorder-...-p145cdd61). Change it only with the patch, on
# purpose: each station then builds trunk-recorder again.
PATCH_ID = "145cdd61"
HTTPS = "https://github.com/actualsecurity/sizeup.git"
SSH = "git@github.com:actualsecurity/sizeup.git"


def block(start: str, end: str) -> str:
    a = INSTALLER.index(start)
    return INSTALLER[a:INSTALLER.index(end, a)]


def bash(script: str, **env) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + script], capture_output=True, text=True,
                          env=dict(os.environ, **env))


# -- the patch -----------------------------------------------------------------------------------------------------------

def test_the_patch_keeps_its_id():
    data = PATCH.read_bytes()
    assert hashlib.sha256(data).hexdigest()[:8] == PATCH_ID and b"\r" not in data and data.endswith(b"\n")
    assert "deploy/station/trunk-recorder.patch -text -whitespace" in (ROOT / ".gitattributes").read_text()


def load_patch(self_dir: Path, stage: str = "", repo: str = "/nonexistent") -> subprocess.CompletedProcess:
    """install-linux.sh's own block that reads the patch and names the build."""
    code = block("TR_STOCK_MARK=", "# --rebuild: into new directories")
    return bash('die() { echo "FAILED: $*" >&2; exit 1; }\nACTIVATE_NAME="" SECRETS_ONLY=0 WSL_PREPARE=0 TR_PLAIN_B=plain\n'
                f'STAGE_SHA="{stage}" REPO="{repo}" SELF_DIR="{self_dir}"\n' + code + 'echo "$TR_B"\ntr_patch | wc -c')


def test_the_installer_names_the_build_by_the_file_beside_it(tmp_path):
    (tmp_path / "trunk-recorder.patch").write_bytes(PATCH.read_bytes())
    r = load_patch(tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [f"plain-p{PATCH_ID}", str(len(PATCH.read_bytes()))]


@pytest.mark.parametrize("content", [None, "", "\n\n"])
def test_a_missing_or_empty_patch_stops_the_install(tmp_path, content):
    if content is not None:
        (tmp_path / "trunk-recorder.patch").write_text(content)
    r = load_patch(tmp_path)
    assert r.returncode != 0 and "trunk-recorder.patch is missing or empty" in r.stderr and "plain" not in r.stdout


def test_stock_is_built_only_when_the_file_says_so(tmp_path):
    ci = (ROOT / ".github" / "scripts" / "station-update.sh").read_text()
    mark = "# sizeup: no patch, build stock trunk-recorder"
    assert f'echo "{mark}" > "$SRC/deploy/station/trunk-recorder.patch"' in ci
    assert f'TR_STOCK_MARK="{mark}"' in INSTALLER
    (tmp_path / "trunk-recorder.patch").write_text(mark + "\n")
    r = load_patch(tmp_path)
    assert r.returncode == 0 and r.stdout.split()[0] == "plain", r.stderr


def test_stage_reads_the_staged_commits_patch(tmp_path):
    """The updater runs a lone copy of the installer (autoupdate.py stage): the patch is that commit's, in repo.git."""
    repo = tmp_path / "repo"
    (repo / "deploy" / "station").mkdir(parents=True)
    (repo / "deploy" / "station" / "trunk-recorder.patch").write_bytes(PATCH.read_bytes())
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    sha = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    work = tmp_path / "work"                        # no patch beside it, or a stale one: never read
    work.mkdir()
    (work / "trunk-recorder.patch").write_text("stale\n")
    r = load_patch(work, stage=sha, repo=str(repo / ".git"))
    assert r.returncode == 0, r.stderr
    assert r.stdout.split()[0] == f"plain-p{PATCH_ID}"
    assert load_patch(work, stage=SHA, repo=str(repo / ".git")).returncode != 0


def test_a_change_to_the_patch_alone_reaches_the_station():
    assert autoupdate.runtime_changes(["deploy/station/trunk-recorder.patch"]) == ["deploy/station/trunk-recorder.patch"]


def test_the_windows_installer_brings_the_patch():
    ps = (STATION / "install-windows.ps1").read_text()
    assert '@("install-linux.sh", "trunk-recorder.patch",' in ps and '".patch", ""' in ps


# -- the code over HTTPS ---------------------------------------------------------------------------------------------------

def repo_url(tmp_path: Path, conf: str | None = None, legacy: bool = False, key: bool = False) -> str:
    """install-linux.sh's saved settings, against a fake station: the repo it would fetch."""
    install_conf, deploy_key, app = tmp_path / "install.conf", tmp_path / "deploy_key", tmp_path / "app"
    if conf is not None:
        install_conf.write_text(conf)
    if legacy:
        (app / ".git").mkdir(parents=True)
    if key:
        deploy_key.write_text("not a key\n")
    code = block('SIZEUP_REPO="https://', '[ -n "$OPT_REPO" ] && SIZEUP_REPO=')
    r = bash(f'INSTALL_CONF="{install_conf}" LEGACY_APP="{app}" DEPLOY_KEY="{deploy_key}"\n{code}echo "$SIZEUP_REPO"')
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_a_new_station_reads_over_https(tmp_path):
    assert repo_url(tmp_path) == HTTPS


@pytest.mark.parametrize("station, want", [
    (dict(conf=f"SIZEUP_REPO={SSH}\nSIZEUP_REF=main\n"), SSH),
    (dict(conf="SIZEUP_REF=main\nSIZEUP_MODEL=base.en\n"), SSH),           # from before the URL was saved
    (dict(legacy=True), SSH),                                              # the old checkout, moving to releases
    (dict(key=True), SSH),
    (dict(conf="SIZEUP_REPO=git@example.com:x/y.git\n"), "git@example.com:x/y.git"),
    (dict(conf=f"SIZEUP_REPO={HTTPS}\n"), HTTPS),
])
def test_an_installed_station_keeps_its_url(tmp_path, station, want):
    assert repo_url(tmp_path, **station) == want


def test_git_never_prompts(monkeypatch, tmp_path):
    assert "export GIT_TERMINAL_PROMPT=0" in INSTALLER
    seen = {}

    def run(args, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(autoupdate.subprocess, "run", run)
    autoupdate.Updater.git(type("U", (), {"p": autoupdate.Paths()})(), "fetch", "origin")
    assert seen["GIT_TERMINAL_PROMPT"] == "0"


# -- a new station starts empty-handed -------------------------------------------------------------------------------------

def config(tmp_path, monkeypatch, text: str, token: str = ""):
    monkeypatch.setenv("SIZEUP_STATE_DIR", str(tmp_path / "state"))
    if token:
        monkeypatch.setenv("SIZEUP_STATION_TOKEN", token)
    else:
        monkeypatch.delenv("SIZEUP_STATION_TOKEN", raising=False)
    p = tmp_path / "config.toml"
    p.write_text(text.replace("/var/lib/sizeup/trunk-recorder/talkgroups.csv", f"{ROOT}/deploy/trunk-recorder/talkgroups.csv"))
    return load(p)


def test_a_new_station_has_no_jobs_and_no_one_elses_id(tmp_path, monkeypatch):
    c = config(tmp_path, monkeypatch, TEMPLATE.read_text())
    assert (c.station_id, c.station_name) == (NEW_STATION_ID, NEW_STATION_ID)
    assert not c.sdr_auto_assign and c.sdr_auto                                # dongles listed, each Off
    assert not c.aircraft_sdr and not c.vessels_receiver and not c.vessels_sdr  # no ADS-B, no AIS
    first = config(tmp_path, monkeypatch, first_station())
    assert (c.channels, c.tones, c.sdr_auto_order) == (first.channels, first.tones, first.sdr_auto_order)


def test_a_new_stations_id_is_its_tokens(tmp_path, monkeypatch):
    token = "sz1.st-second." + "a" * 43                                        # invented
    assert STATION_TOKEN_ID.pattern == stations.TOKEN.pattern and STATION_TOKEN_ID.pattern.startswith(stations.PREFIX + "\\.")
    assert config(tmp_path, monkeypatch, TEMPLATE.read_text(), token).station_id == "st-second"
    assert config(tmp_path, monkeypatch, TEMPLATE.read_text(), "b" * 64).station_id == NEW_STATION_ID   # the shared one
    # an installed station's id is what its config says, whatever the token; no id key at all is as before
    assert config(tmp_path, monkeypatch, first_station(), token).station_id == "pcfd-hq"
    assert config(tmp_path, monkeypatch, '[station]\nname = "x"\n', token).station_id == "pcfd"


@pytest.mark.parametrize("which", ["first", "new"])
def test_the_config_updates_change_neither_kind_of_station(tmp_path, which):
    conf, marks = tmp_path / "config.toml", tmp_path / "config-updates"
    conf.write_text(first_station() if which == "first" else TEMPLATE.read_text())
    before = conf.read_text()
    configupdate.run(conf, marks)
    assert conf.read_text() == before
    d = tomllib.loads(before)
    assert d["radio"]["auto_assign"] is (which == "first") and d["station"]["id"] == ("pcfd-hq" if which == "first" else "")


# -- a power cut in the middle of an install ---------------------------------------------------------------------------

def _function(name: str) -> str:
    text = (STATION / "install-linux.sh").read_text()
    m = re.search(rf"^{name}\(\) \{{.*?(?:^\}}|\}}$)", text, re.S | re.M)
    assert m, name
    return m[0]


def test_nothing_is_believed_before_its_files_are_on_the_disk():
    """The markers a later run trusts for good (a release's .complete, a build's .sizeup-build) come after on_disk."""
    lines = (STATION / "install-linux.sh").read_text().splitlines()
    markers = [i for i, ln in enumerate(lines)
               if re.search(r'touch "\$rel/\.complete"|echo "\$want" > "\$\w+/\.sizeup-build"', ln)]
    assert len(markers) == 5
    for i in markers:
        assert lines[i - 1].strip().startswith("on_disk "), lines[i]
    assert "on_disk" in _function("save_install_conf")
    assert 'say "on disk in ' in _function("on_disk")


def test_a_flush_that_fails_stops_the_install():
    """A full or failing disk: no marker after it. (A plain `sync` reports no error, so it is no way out.)"""
    text = (STATION / "install-linux.sh").read_text()
    run = "\n".join(["set -eu", re.search(r"^die\(\).*$", text, re.M)[0], 'say() { echo "$*"; }', "date() { echo 5000000; }",
                     'sync() { echo "sync $*"; [ "$1" != -f ] || return $RC; }', _function("on_disk"), "on_disk /a/b /c", "echo marker"])
    ok, bad = (subprocess.run(["bash", "-c", run], env={"RC": rc, "PATH": os.environ["PATH"]}, capture_output=True, text=True)
               for rc in ("0", "1"))
    assert ok.returncode == 0 and ok.stdout.splitlines() == ["sync -f /a/b /c", "on disk in 0 ms (b)", "marker"]
    assert bad.returncode != 0 and "marker" not in bad.stdout and "on disk in" not in bad.stdout, bad
    assert "could be written to the disk" in bad.stdout + bad.stderr


def test_an_empty_talkgroup_list_is_refilled_where_trunk_recorder_sees_the_change():
    """Refilled before activate takes trunk-recorder's signature, the running one would keep the empty list."""
    text = (STATION / "install-linux.sh").read_text()
    assert '[ -s "$TR_DIR/talkgroups.csv" ]' not in text
    act = _function("activate")
    assert act.index("tr_was=$(tr_sig)") < act.index('"$TR_DIR/talkgroups.csv"') < act.index('trunk_recorder_service "$tr_was"')


def test_put_leaves_the_whole_file_or_none(tmp_path):
    """The config's writer: the name appears only with the content, whatever fails before."""
    src, dst = tmp_path / "template", tmp_path / "etc" / "config.toml"
    src.write_text("[station]\n")
    dst.parent.mkdir()
    shims = 'install() { cp "${@: -2:1}" "${@: -1}"; }\n'
    run = f"set -eu\n{shims}{{}}\n{_function('put')}\nput {src} {dst} 0640 root root\n"
    subprocess.run(["bash", "-c", run.replace("{}", "on_disk() { :; }")], check=True)
    assert dst.read_text() == "[station]\n" and [p.name for p in dst.parent.iterdir()] == ["config.toml"]
    dst.unlink()
    r = subprocess.run(["bash", "-c", run.replace("{}", "on_disk() { exit 9; }")], check=False)       # cut before it is safe
    assert r.returncode == 9 and not dst.exists()


def test_an_empty_config_is_not_kept():
    text = (STATION / "install-linux.sh").read_text()
    assert 'if [ ! -s "$CONF" ]; then' in text and 'if [ ! -f "$CONF" ]; then' not in text
