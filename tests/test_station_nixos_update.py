"""Updates of a NixOS station (deploy/station/nixos/update.py): which system, which is refused, and every way back. The
real download and the real switch run in virtual machines (test.nix, .github/scripts/station-stick-test.py)."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from sizeup.cloud import autoupdate

ROOT = Path(__file__).resolve().parents[1]
NIXOS = ROOT / "deploy" / "station" / "nixos"
A, B, C = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture(autouse=True)
def todays_updater(monkeypatch):
    """main() puts the NixOS updater in the place of today's: back again after each test, for the other files' tests."""
    monkeypatch.setattr(autoupdate, "Updater", autoupdate.Updater)


@pytest.fixture(scope="module")
def update():
    before = sys.modules.get("autoupdate"), list(sys.path)
    sys.modules["autoupdate"] = autoupdate                   # (on a station it lies beside update.py)
    spec = importlib.util.spec_from_file_location("nixos_update", NIXOS / "update.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    yield m
    sys.path[:] = before[1]
    sys.modules.pop("autoupdate") if before[0] is None else sys.modules.update(autoupdate=before[0])


class Restarted(Exception):
    """The PC restarts: this run ends here."""


@pytest.fixture
def pc(update, tmp_path):
    """A station's disk, its storage and its boot loader; every command it runs is on record."""

    class Pc(update.NixUpdater):
        def __init__(self):
            for d in ("store", "profiles", "run", "work"):
                (tmp_path / d).mkdir(exist_ok=True)
            place = tmp_path / "builds.json"
            if not place.exists():
                place.write_text(json.dumps({"url": "https://builds.example/", "key": "k:1"}))
            self.t, self.made = 10_000.0, 0
            super().__init__(
                autoupdate.Paths(opt=tmp_path / "opt", want=tmp_path / "run/update-wanted", work=tmp_path / "work",
                                 state=tmp_path / "state.json", log=tmp_path / "log", install_conf=tmp_path / "install.conf",
                                 config=tmp_path / "config.toml"),
                place=place, store=tmp_path / "store", profile=tmp_path / "profiles/system",
                running=tmp_path / "current-system", booted=tmp_path / "booted-system", keep=tmp_path / "keep",
                settle_s=0.0, clock=lambda: self.t, sleep=self.wait, out=lambda line: self.lines.append(line))
            self.lines, self.ran, self.storage, self.sick, self.checks = [], [], {}, set(), None
            self.forged, self.room = False, 10 * update.ROOM
            self.offline = set()                             # builds with which the network doesn't work
            self.arch = "x86_64-linux"

        def wait(self, s):
            self.t += s

        def system(self, sha, kernel="1", n=1, runs=None, urgent=0, there=True, python="cp314"):
            name = f"{sha[0] * 32}-nixos-system-sizeup-station-26.11"
            d = self.store / name
            if there:
                (d / "etc").mkdir(parents=True)
                (d / "bin").mkdir()
                (d / "etc/sizeup-build").write_text(sha + "\n")
                (d / "etc/sizeup-builds.json").write_text(json.dumps({"url": "https://builds.example", "key": "k:1"}))
                rel = self.store / f"{sha[0] * 32}-sizeup"
                rel.mkdir()
                (rel / "PYTHON").write_text(python + "\n")
                (d / "etc/sizeup-release").symlink_to(rel)
                (d / "bin/switch-to-configuration").touch()
                (d / "kernel-params").write_text("quiet")
                for part in ("kernel", "initrd", "kernel-modules"):
                    (d / part).symlink_to(self.store / f"linux-{kernel}" / part)
            self.storage[f"https://builds.example/builds/{sha}.json"] = {
                "build": sha, "n": n, "urgent": urgent, "runs": {self.arch: runs or sha}, "systems": {self.arch: f"/nix/store/{name}"}}
            return name

        def point(self, link, name):
            link.unlink(missing_ok=True)
            link.symlink_to(self.store / name)

        def generation(self, name):
            if self.history()[-1:] != [name]:
                self.made += 1
                self.point(self.profile.with_name(f"system-{self.made}-link"), name)

        def start(self, sha):
            name = self.system(sha)
            self.generation(name)
            self.point(self.running, name)
            self.point(self.booted, name)

        def fetch(self, url):
            if self.current()[1] in self.offline:
                raise autoupdate.StepError("can't reach the storage (timed out)")
            if url.removesuffix(".sig") not in self.storage:
                raise update.NotThere("not built yet")
            return json.dumps(self.storage[url.removesuffix(".sig")]).encode()

        def there(self):
            return self.current()[1] not in self.offline

        def signed(self, data, sig, key=""):
            if self.forged:
                raise autoupdate.StepError("the storage's note isn't signed with our key")

        def free(self):
            return self.room

        def command(self, argv, timeout=600, ok=(0,), **kw):
            self.ran.append([Path(argv[0]).name, *argv[1:]])
            if "--set" in argv:
                self.generation(Path(argv[-1]).name)
            elif "--delete-generations" in argv:
                for n in argv[argv.index("--delete-generations") + 1:]:
                    self.profile.with_name(f"system-{n}-link").unlink()
            elif argv[-1] == "switch":
                self.point(self.running, Path(argv[0]).parents[1].name)
            elif argv[:2] == ["systemctl", "reboot"]:
                raise Restarted
            return ""

        def preflight(self, system):
            if self.checks:
                raise autoupdate.StepError(self.checks, autoupdate.PREFLIGHT_EXIT)

        def _get(self, path, timeout=5.0):
            build = self.current()[1]
            return None if build in self.sick else {"build": build} if path == "/healthz" else {}

        def wants(self, sha):
            self.p.want.write_text(sha + "\n")

        def boots(self, name):
            self.point(self.running, name)
            self.point(self.booted, name)

        def did(self, word):
            return [c for c in self.ran if word in c]

    p = Pc()
    p.start(A)
    return p


def test_it_follows_the_hub(pc):
    pc.system(B, n=2)
    pc.wants(B)
    assert pc.run() == 0
    assert pc.current()[1] == B and pc.load()["state"] == "current"
    get = pc.did("--realise")[0]
    assert get[get.index("trusted-public-keys") + 1] == "k:1" and get[get.index("require-sigs") + 1] == "true"
    assert not pc.did("reboot")
    assert pc.run() == 0 and len(pc.did("switch")) == 1                      # nothing more to do


def test_nothing_happens_without_a_place_for_builds(pc, tmp_path):
    (tmp_path / "builds.json").write_text('{"url": "", "key": ""}')
    pc.url = ""
    pc.system(B)
    pc.wants(B)
    assert pc.run() == 0 and pc.ran == [] and "where updates come from" in pc.report()["paused"]


def test_a_build_github_has_not_finished_is_waited_for(pc):
    pc.wants(B)
    assert pc.run() == 0
    assert pc.ran == [] and pc.load()["state"] == "behind" and not pc.load().get("failed")
    pc.system(B, n=2)
    assert pc.run() == 0 and pc.current()[1] == B


def test_a_commit_that_changes_nothing_here_restarts_nothing(pc):
    pc.storage[f"https://builds.example/builds/{A}.json"]["runs"] = {"x86_64-linux": "same"}
    pc.system(B, n=2, runs="same")
    pc.wants(B)
    assert pc.run() == 0 and pc.ran == [] and pc.report()["state"] == "ok"


def test_a_system_that_is_not_the_hubs_build_is_refused(pc):
    pc.system(B, n=2)
    pc.system(C, n=3)
    note = pc.storage[f"https://builds.example/builds/{B}.json"]
    note["systems"] = pc.storage[f"https://builds.example/builds/{C}.json"]["systems"]       # signed, but another build
    pc.wants(B)
    assert pc.run() == 1 and pc.current()[1] == A and not pc.did("--set") and B in pc.load()["failed"]


def test_a_note_without_our_signature_is_not_used(pc):
    pc.system(B, n=2)
    pc.forged = True
    pc.wants(B)
    assert pc.run() == 1 and pc.ran == [] and "signed" in "".join(pc.lines)


@pytest.mark.parametrize("path", [f"/nix/store/{'d' * 32}-nixos-system-x.drv", "/etc/passwd", "/nix/store/../../etc/x", "--option", f"/nix/store/{'d' * 32}-bash-5"])
def test_a_note_that_names_anything_else_is_not_used(pc, path):
    pc.system(B, n=2)
    pc.storage[f"https://builds.example/builds/{B}.json"]["systems"] = {"x86_64-linux": path}
    pc.wants(B)
    assert pc.run() == 1 and pc.ran == [] and pc.current()[1] == A


def test_a_system_that_fails_its_check_is_never_switched_to(pc):
    pc.system(B, n=2)
    pc.checks = "this station's config doesn't load"
    pc.wants(B)
    assert pc.run() == 1 and not pc.did("--set") and "config doesn't load" in pc.load()["failed"][B]["why"]
    pc.ran.clear()
    assert pc.run() == 0 and pc.ran == []                                    # not again until the hub moves on


def test_sizeup_does_not_answer_so_it_goes_back(pc):
    pc.system(B, n=2)
    pc.sick = {B}
    pc.wants(B)
    assert pc.run() == 1
    assert pc.current()[1] == A and pc.load()["last"]["result"] == "rolled back" and B in pc.load()["failed"]
    pc.ran.clear()
    assert pc.run() == 0 and pc.ran == []


def test_another_kernel_restarts_the_pc(pc):
    b = pc.system(B, kernel="2", n=2)
    pc.wants(B)
    with pytest.raises(Restarted):
        pc.run()
    assert pc.did("boot") and not pc.did("switch") and pc.current()[1] == A
    pc.boots(b)
    assert pc.run() == 0 and pc.load()["state"] == "current" and "after a restart" in pc.load()["last"].get("line", "") + pc.lines[-1]


def test_the_boot_loader_went_back_so_that_build_is_not_tried_again(pc):
    pc.system(B, kernel="2", n=2)
    pc.wants(B)
    with pytest.raises(Restarted):
        pc.run()
    pc.ran.clear()                                                           # it starts with the old system again
    assert pc.run() == 0
    assert B in pc.load()["failed"] and not pc.did("reboot") and pc.history()[-1] == pc.current()[0]
    assert pc.load()["last"]["result"] == "rolled back" and pc.load()["last"]["to"] == B


def test_a_new_kernel_with_a_sick_sizeup_restarts_twice_and_never_again(pc):
    b, a = pc.system(B, kernel="2", n=2), pc.current()[0]
    pc.sick = {B}
    pc.wants(B)
    with pytest.raises(Restarted):
        pc.run()
    pc.boots(b)
    with pytest.raises(Restarted):                                           # back: that needs a restart too
        pc.run()
    pc.boots(a)
    pc.ran.clear()
    assert pc.run() == 0 and pc.ran == [] and B in pc.load()["failed"] and pc.load()["last"]["result"] == "rolled back"


def test_a_power_cut_before_the_switch_tries_again(pc):
    pc.system(B, n=2)
    pc.wants(B)
    a = pc.current()[0]
    pc.save({}, state="updating", phase="switch", to=B, **{"from": a})
    pc.generation(f"{'b' * 32}-nixos-system-sizeup-station-26.11")           # it was made the newest, and not more
    assert pc.run() == 0 and pc.current()[1] == B and not pc.load().get("failed")


def test_cut_off_again_and_again_is_given_up(pc):
    b, a = pc.system(B, n=2), pc.current()[0]
    pc.wants(B)
    pc._run()                                                                # (the boot menu names what runs each time)
    pc.boots(a)
    st = {"cuts": 2}
    pc.save(st, state="updating", phase="switch", to=B, **{"from": a})
    pc.ran.clear()
    pc.run()
    assert B in pc.load()["failed"] and b not in pc.history() and pc.history()[-1] == a
    assert pc.ran[-1] == ["switch-to-configuration", "boot"]


def test_a_failed_system_is_nothing_to_go_back_to(pc):
    b = pc.system(B, n=2)
    pc.sick = {B}
    pc.wants(B)
    pc.run()
    assert b not in pc.history()                                             # and so not in the boot menu either


def test_a_build_with_which_the_network_is_gone_goes_back(pc):
    pc.system(B, n=2)
    pc.offline = {B}
    pc.wants(B)
    assert pc.run() == 1 and pc.current()[1] == A
    assert B in pc.load()["failed"] and "network" in pc.load()["last"]["why"]


def test_an_outage_during_the_switch_costs_an_hour_not_the_build(pc, update):
    pc.system(B, n=2)
    pc.wants(B)
    activate = pc.activate

    def cable_out(*a, **k):
        pc.offline = {A, B}
        activate(*a, **k)

    pc.activate = cable_out
    assert pc.run() == 1 and pc.current()[1] == A
    pc.offline, pc.activate = set(), activate
    pc.t += 900
    assert pc.run() == 0 and pc.current()[1] == A                             # (not at once: no loop)
    pc.t += update.NET_WAIT_S
    assert pc.run() == 0 and pc.current()[1] == B


def test_a_build_that_breaks_the_network_is_given_up(pc, update):
    pc.system(B, n=2)
    pc.offline = {B}
    pc.wants(B)
    for _ in range(40):
        pc.run()
        pc.t += 900
    assert len(pc.did("switch")) == 2 * update.NET_TRIES                      # there and back
    assert pc.current()[1] == A and B in pc.load()["failed"]


def test_an_outage_after_a_restart_of_the_pc_is_no_ban(pc, update):
    name = pc.system(B, kernel="2", n=2)
    pc.wants(B)
    with pytest.raises(Restarted):
        pc.run()
    pc.boots(name)
    pc.offline = {A, B}
    with pytest.raises(Restarted):                                           # back, with another restart
        pc.run()
    pc.boots(pc.history()[-1])
    pc.offline = set()
    assert pc.run() == 0 and pc.current()[1] == A
    pc.t += update.NET_WAIT_S
    with pytest.raises(Restarted):
        pc.run()


@pytest.mark.parametrize("place, taken", [({"url": "", "key": ""}, False), ({"url": "https://typo.example", "key": "k:1"}, False),
                                          ({"url": "https://new.example", "key": "k:2"}, True), ({}, False)])
def test_a_build_must_find_itself_where_it_looks_for_updates(pc, place, taken):
    name = pc.system(B, n=2)
    (pc.store / name / "etc/sizeup-builds.json").write_text(json.dumps(place))
    pc.storage[f"https://new.example/builds/{B}.json"] = pc.storage[f"https://builds.example/builds/{B}.json"]
    pc.wants(B)
    pc.run()
    assert (pc.current()[1] == B) is taken
    assert bool(pc.load().get("failed")) is (place.get("url") in ("", None))         # (not there yet: tried again)


def test_a_full_disk_never_stops_the_way_back(pc):
    pc.system(B, n=2)
    pc.sick = {B}
    pc.wants(B)
    save, full = pc.save, []

    def fills_up(st, **kw):
        if pc.current()[1] == B:
            full.append(1)
            raise OSError(28, "No space left on device")
        return save(st, **kw)

    pc.save = fills_up
    assert pc.run() == 1 and full and pc.current()[1] == A


def test_little_room_is_cleared_before_a_download(pc):
    pc.system(B, n=2)
    pc.room = 1
    pc.wants(B)
    pc.run()
    assert pc.ran[0] == ["nix-store", "--gc"] and "--realise" in pc.ran[1]


def test_back_by_hand(pc):
    pc.system(B, n=2)
    pc.wants(B)
    pc.run()
    assert pc.rollback() == 0 and pc.current()[1] == A
    pc.ran.clear()
    assert pc.run() == 0 and pc.ran == []                                    # B stays off until the hub moves on
    pc.system(C, n=3)
    pc.wants(C)
    assert pc.run() == 0 and pc.current()[1] == C


def test_never_during_a_page(pc):
    pc.system(B, n=2)
    pc.wants(B)
    busy = {"busy": "a page coming in", "hold": {"hard": ["a page coming in"], "stt": 0}}
    until = pc.t + 120
    real = pc._get
    pc._get = lambda path, timeout=5.0: {"update": busy if pc.t < until else {}} if path == "/api/station-mode" else real(path)
    assert pc.run() == 0 and pc.current()[1] == B and pc.t >= until


def test_urgent_is_what_came_after_the_running_build(pc):
    pc.storage[f"https://builds.example/builds/{A}.json"].update(n=5, urgent=4)
    pc.system(B, n=7, urgent=4)
    pc.system(C, n=8, urgent=6)
    assert not pc.urgent(A, B) and "urgent" in pc.urgent(A, C)
    assert pc.descends(C, B) and not pc.descends(A, B)


def test_old_systems_leave_the_disk_and_the_running_one_stays(pc):
    for i, sha in enumerate((B, C, "d" * 40, "e" * 40), 2):
        pc.system(sha, n=i)
        pc.wants(sha)
        assert pc.run() == 0
    assert len(pc.releases()) == 3 and pc.history()[-1] == pc.current()[0]
    assert pc.did("--gc")


def test_the_build_leaves_out_what_no_station_runs():
    text = (NIXOS / "station.nix").read_text()
    left_out = set(re.findall(r'"([^"]+)"', re.search(r"notHere = \[(.*?)\];", text, re.S)[1]))
    known = {p.rstrip("/") for p in autoupdate.NOT_RUNTIME}
    assert left_out - known == {"deploy/station/nixos"}                      # (it IS the system: used, not carried)
    assert known - left_out == {"deploy/station/install-windows.ps1", "deploy/station/uninstall-windows.ps1"}


# -- the private adapter, beside the system (a made-up one here) ---------------------------------------------------------

AD = {"repo": "git@github.com:example/adapter.git", "ref": "main", "env": [], "why": ""}


def wheel(path: Path, files: dict[str, str]) -> Path:
    import zipfile

    path.mkdir(parents=True, exist_ok=True)
    w = path / "example_adapter-1.0-py3-none-any.whl"
    with zipfile.ZipFile(w, "w") as z:
        for name, text in {**files, "example_adapter-1.0.dist-info/METADATA": "Name: example-adapter\nVersion: 1.0\n",
                           "example_adapter-1.0.dist-info/RECORD": ""}.items():
            z.writestr(name, text)
    return w


@pytest.fixture
def adapter(pc, tmp_path):
    """The station has an adapter whose repo is at commit pc.at, whose wheels hold pc.files."""
    pc.at, pc.files, pc.broken = "1" * 40, {"example_adapter/__init__.py": "x = 1\n"}, set()
    pc.p.opt.mkdir()
    pc.adapter = lambda: dict(AD)
    pc.fetch_adapter = lambda ad: pc.at

    def wheels(ad, commit, rel):
        d = tmp_path / "wheels" / commit
        wheel(d, pc.files)
        return d, "example-adapter"

    pc.wheels = wheels
    pc.self_check = lambda rel, dist, site=None: {"version": "1.0", "sources": ["example"]}
    healthy = pc.healthy
    pc.healthy = lambda sha: "sizeup doesn't answer" if (pc.release_adapter("") or {}).get("commit") in pc.broken else healthy(sha)
    pc.wants(A)
    return pc


def test_the_adapter_lies_beside_the_system_and_not_in_it(adapter):
    assert adapter.run() == 0
    assert adapter.release_adapter("")["commit"] == "1" * 40
    assert (adapter.adapter_link(adapter.release_of("")) / "example_adapter/__init__.py").read_text() == "x = 1\n"
    assert ["systemctl", "restart", "sizeup-station.service"] in adapter.ran and not adapter.did("--set")
    adapter.ran.clear()
    assert adapter.run() == 0 and adapter.ran == []                          # nothing new at its ref: no restart


def test_an_update_of_sizeup_leaves_the_adapter_alone(adapter):
    adapter.run()
    adapter.system(B, n=2)
    adapter.wants(B)
    assert adapter.run() == 0 and adapter.current()[1] == B and adapter.release_adapter("")["commit"] == "1" * 40


def test_an_adapter_with_which_sizeup_does_not_start_goes_back(adapter):
    adapter.run()
    adapter.at, adapter.broken = "2" * 40, {"2" * 40}
    adapter.run()
    assert adapter.release_adapter("")["commit"] == "1" * 40 and "2" * 40 in adapter.load()["adapter"]["failed"]
    adapter.ran.clear()
    assert adapter.run() == 0 and adapter.ran == []                          # not again until its ref moves


@pytest.mark.parametrize("files", [{"json/__init__.py": ""}, {"sizeup/app.py": ""}, {"numpy.py": ""}, {"x.pth": "import os"},
                                   {"../out.py": ""}, {"sitecustomize.py": ""}])
def test_an_adapter_that_would_replace_something_is_refused(adapter, files):
    adapter.files = files
    adapter.run()
    assert adapter.release_adapter("") is None and not adapter.did("restart") and adapter.load()["adapter"]["failed"]


def test_a_power_cut_while_a_bad_adapter_starts(adapter, update):
    adapter.run()
    adapter.at, adapter.broken = "2" * 40, {"2" * 40}

    def cut(sha):
        raise KeyboardInterrupt

    healthy, adapter.healthy = adapter.healthy, cut
    with pytest.raises(KeyboardInterrupt):
        adapter.run()
    assert adapter.release_adapter("")["commit"] == "2" * 40
    adapter.healthy = healthy
    adapter.run()
    assert adapter.release_adapter("")["commit"] == "1" * 40 and "2" * 40 in adapter.load()["adapter"]["failed"]
    assert not adapter.load().get("adapter_switch")


def test_another_name_for_the_same_adapter_restarts_nothing(adapter):
    adapter.run()
    adapter.ran.clear()
    adapter.adapter = lambda: dict(AD, repo="git@github.com:example/moved.git")
    adapter.run()
    adapter.run()
    assert adapter.ran == [] and adapter.release_adapter("")["repo"].endswith("moved.git")


def test_the_builder_owns_no_file_a_link_points_at(update, pc, tmp_path, monkeypatch):
    work = tmp_path / "w"
    (work / "src").mkdir(parents=True)
    (work / "out").mkdir()
    (tmp_path / "root").write_text("x")
    (work / "src/link").symlink_to(tmp_path / "root")
    owned = []
    monkeypatch.setattr(update.pwd, "getpwnam", lambda n: type("P", (), {"pw_uid": 1, "pw_gid": 1}))
    monkeypatch.setattr(update.os, "lchown", lambda p, u, g: owned.append(p))
    monkeypatch.setattr(update.os, "chown", lambda *a, **k: 1 / 0)
    monkeypatch.setattr(update.os, "chmod", lambda p, mode: owned.append((p, mode)))
    pc.build_wheels(tmp_path, work / "src", work / "out")
    assert owned[0] == (work, 0o700) and owned[-1] == work and work / "src/link" in owned


def test_every_build_has_the_adapter_that_was_checked_with_it(adapter):
    adapter.run()
    first = adapter.adapter_link(adapter.release_of("")).resolve()
    adapter.system(B, n=2, python="cp315")                                   # another Python: built again for it
    adapter.wants(B)
    adapter.run()
    second = adapter.adapter_link(adapter.release_of("")).resolve()
    assert adapter.current()[1] == B and first.name.endswith("-cp314") and second.name.endswith("-cp315")
    adapter.rollback()
    assert adapter.adapter_link(adapter.release_of("")).resolve() == first


def test_an_adapter_that_does_not_work_with_the_next_build_is_left_out(adapter, monkeypatch):
    adapter.run()
    adapter.system(B, n=2)

    def self_check(rel, dist, site=None):
        if rel == adapter.release_of(f"{'b' * 32}-nixos-system-sizeup-station-26.11"):
            raise autoupdate.StepError("adapter self-check: no", autoupdate.PREFLIGHT_EXIT)
        return {"version": "1", "sources": []}

    adapter.self_check = self_check
    adapter.wants(B)
    assert adapter.run() == 0 and adapter.current()[1] == B and adapter.release_adapter("") is None
    assert not adapter.load().get("failed") and "1" * 40 in adapter.load()["adapter"]["failed"]


def test_a_build_that_only_comes_up_without_the_adapter_stays(adapter):
    adapter.run()
    adapter.system(B, n=2)
    adapter.wants(B)
    healthy = adapter.healthy
    adapter.healthy = lambda sha: "no answer" if sha == B and adapter.release_adapter("") else healthy(sha)
    assert adapter.run() == 0 and adapter.current()[1] == B and adapter.release_adapter("") is None
    assert "1" * 40 in adapter.load()["adapter"]["failed"]


def test_when_nothing_comes_up_the_adapter_is_put_back_once(adapter):
    adapter.run()
    adapter.at = "2" * 40
    adapter.healthy = lambda sha: "sizeup doesn't answer"
    adapter.run()
    n = len(adapter.did("restart"))
    adapter.run()
    adapter.run()
    assert len(adapter.did("restart")) == n and adapter.release_adapter("")["commit"] == "1" * 40


def test_a_sick_build_leaves_the_adapter_to_the_one_before(adapter):
    adapter.run()
    name = adapter.system(B, n=2)                                            # another kernel, say: sizeup itself is the same
    (adapter.store / name / "etc/sizeup-release").unlink()
    (adapter.store / name / "etc/sizeup-release").symlink_to(adapter.release_of(""))
    adapter.sick = {B}
    adapter.wants(B)
    adapter.run()
    assert adapter.current()[1] == A and adapter.release_adapter("")["commit"] == "1" * 40
    assert not adapter.load()["adapter"]["failed"]


def test_a_removed_adapter_does_not_come_back(adapter):
    adapter.run()
    adapter.system(B, n=2)
    adapter.wants(B)
    adapter.run()
    adapter.adapter = lambda: {}
    adapter.run()
    assert adapter.release_adapter("") is None
    adapter.rollback()
    assert adapter.current()[1] == A and adapter.release_adapter("") is None


def test_the_way_back_to_the_last_adapter_waits_for_room(adapter):
    adapter.run()
    adapter.at, adapter.broken = "2" * 40, {"2" * 40}
    link = adapter.link_adapter

    def full(rel, to):
        if to is not None and to.name.startswith("1"):
            raise OSError("no space left on device")
        link(rel, to)

    adapter.link_adapter = full
    adapter.run()
    assert adapter.release_adapter("")["commit"] == "2" * 40
    adapter.link_adapter = link
    adapter.run()
    assert adapter.release_adapter("")["commit"] == "1" * 40 and not adapter.load().get("adapter_switch")


def test_adapters_no_build_has_leave_the_disk(adapter):
    adapter.run()
    adapter.at = "2" * 40
    adapter.run()
    assert [d.name[:3] for d in adapter.adapters.iterdir()] == ["222"]


def test_the_log_for_the_public_never_names_the_adapter(adapter):
    adapter.run()
    assert "example" not in json.dumps(adapter.load()["last"])


def test_a_station_without_one_has_no_adapter(pc):
    pc.wants(A)
    assert pc.run() == 0 and pc.release_adapter("") is None and pc.ran == []


def test_a_second_reader_needs_a_word(update, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(autoupdate, "main", lambda argv: 0)
    monkeypatch.setattr(update.NixUpdater, "adapter", lambda self: {})
    assert update.main(["adapter", "setup"], ask=lambda q: "yes") == 2 and "Nothing changed" in capsys.readouterr().out
    assert update.main(["adapter", "setup"], ask=lambda q: "OFF") == 0
    assert update.main(["adapter", "status"], ask=lambda q: 1 / 0) == 0
    monkeypatch.setattr(update.NixUpdater, "adapter", lambda self: dict(AD))         # it reads here already
    assert update.main(["adapter", "setup"], ask=lambda q: 1 / 0) == 0


# -- our signature, for real ---------------------------------------------------------------------------------------------

def test_a_note_is_signed_and_checked(update, tmp_path, monkeypatch):
    import base64
    import os
    import subprocess

    folder = next((d for d in ("/opt/homebrew/opt/openssl@3/bin", "/usr/bin")
                   if Path(d, "openssl").exists() and b"OpenSSL 3" in subprocess.run([f"{d}/openssl", "version"], capture_output=True).stdout), None)
    if folder is None:
        pytest.skip("needs openssl 3")
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-outform", "DER", "-out", tmp_path / "k"], check=True, capture_output=True)
    public = subprocess.run(["openssl", "pkey", "-inform", "DER", "-in", tmp_path / "k", "-pubout", "-outform", "DER"], check=True, capture_output=True).stdout[-32:]
    seed = (tmp_path / "k").read_bytes()[16:48]
    (tmp_path / "key").write_text("test-1:" + base64.b64encode(seed + public).decode())
    (tmp_path / "note").write_text("{}")
    subprocess.run([sys.executable, NIXOS / "sign.py", tmp_path / "key", tmp_path / "note"], check=True)
    sig = (tmp_path / "note.sig").read_bytes()
    (tmp_path / "place").write_text(json.dumps({"url": "https://x", "key": "test-1:" + base64.b64encode(public).decode()}))
    u = update.NixUpdater(place=tmp_path / "place")
    u.signed(b"{}", sig)
    u.signed(b"{}", b"\1" * 64 + sig)                                         # another key's too, while it changes
    for data, s in ((b"{ }", sig), (b"{}", b"\0" * 64), (b"{}", b"")):
        with pytest.raises(autoupdate.StepError, match="isn't signed with our key"):
            u.signed(data, s)


def test_the_check_after_a_start_asks_at_the_stations_own_port(tmp_path):
    spec = importlib.util.spec_from_file_location("nixos_good", NIXOS / "good.py")
    good = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(good)
    (tmp_path / "c").write_text("[web]\nport = 8099\n")
    assert good.port(tmp_path / "c") == 8099 and good.port(tmp_path / "none") == 8090


# -- the private storage -------------------------------------------------------------------------------------------------

PASS = {"key": "MADEUPKEYMADEUPKEY", "secret": "made/up+secret/made/up", "token": "made/up+token/made/up=="}


def test_the_storages_address(update):
    s3 = "s3://b?region=us-east-1"
    assert update.inside(s3, "builds/x.json") == "s3://b/builds/x.json?region=us-east-1"
    assert update.web_address(update.inside(s3, "builds/x.json")) == ("https://b.s3.us-east-1.amazonaws.com/builds/x.json", "us-east-1")
    assert update.web_address("https://x/y") == ("https://x/y", "") and update.inside("https://x", "y") == "https://x/y"


def test_a_pass_signs_what_it_asks_for(update):
    """Against a signature worked out by hand from Amazon's description of it."""
    import hashlib
    import hmac
    h = update.signature("https://b.s3.us-east-1.amazonaws.com/builds/x.json", "us-east-1", PASS, now=0)
    nothing = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    asked = ("GET\n/builds/x.json\n\nhost:b.s3.us-east-1.amazonaws.com\n" f"x-amz-content-sha256:{nothing}\n"
             f"x-amz-date:19700101T000000Z\nx-amz-security-token:{PASS['token']}\n\n"
             f"host;x-amz-content-sha256;x-amz-date;x-amz-security-token\n{nothing}")
    k = b"AWS4" + PASS["secret"].encode()
    for part in (b"19700101", b"us-east-1", b"s3", b"aws4_request"):
        k = hmac.digest(k, part, "sha256")
    said = "AWS4-HMAC-SHA256\n19700101T000000Z\n19700101/us-east-1/s3/aws4_request\n" + hashlib.sha256(asked.encode()).hexdigest()
    assert h["authorization"].endswith("Signature=" + hmac.digest(k, said.encode(), "sha256").hex())


def test_only_a_good_pass_is_used(update, tmp_path):
    import os
    import time
    u = update.NixUpdater(autoupdate.Paths(want=tmp_path / "update-wanted"), place=tmp_path / "none")
    good = dict(PASS, until=time.time() + 3000)

    def says(text):
        u.pass_file.unlink(missing_ok=True)
        u.pass_file.write_text(text)
        return u.storage_pass()
    assert says(json.dumps(good))["key"] == PASS["key"]
    for bad in ("", "[]", json.dumps(dict(good, key="a\nb" * 9)), json.dumps(dict(good, secret=5)), json.dumps(dict(good, until="x")),
                json.dumps(good).replace(str(good["until"]), "9" * 400), "[" * 8000,
                json.dumps(dict(good, until=time.time() + 5))):
        with pytest.raises(autoupdate.StepError):
            says(bad)
    u.pass_file.unlink()
    (tmp_path / "other").write_text(json.dumps(good))
    u.pass_file.symlink_to(tmp_path / "other")
    with pytest.raises(autoupdate.StepError):
        u.storage_pass()
    u.pass_file.unlink()
    os.mkfifo(u.pass_file)
    with pytest.raises(autoupdate.StepError):
        u.storage_pass()


def test_nix_gets_the_pass_in_its_environment_only(pc, monkeypatch):
    seen = []
    command = pc.command
    monkeypatch.setattr(pc, "command", lambda argv, **kw: (seen.append((argv, kw.pop("env", None))), command(argv, **kw))[1])
    pc.url, pc.storage_pass = "s3://b?region=us-east-1", lambda least=60.0: PASS
    monkeypatch.setattr(pc, "same_place", lambda *a: None)
    fetch = pc.fetch
    monkeypatch.setattr(pc, "fetch", lambda url: fetch(url.replace("s3://b", "https://builds.example").partition("?")[0]))
    pc.system(B, n=2)
    pc.wants(B)
    assert pc.run() == 0 and pc.current()[1] == B
    argv, env = next(x for x in seen if "--realise" in x[0])
    assert env["AWS_SESSION_TOKEN"] == PASS["token"] and PASS["secret"] not in " ".join(argv)
    assert all(e is None for a, e in seen if "--realise" not in a)


def test_a_pass_that_ends_during_the_download_is_not_the_builds_fault(pc, update):
    left = [3000.0]

    def storage_pass(least=60.0):
        if left[0] < least:
            raise autoupdate.StepError("over")
        return PASS

    def realise(path):
        left[0] = 0.0
        raise autoupdate.StepError("nix-store: HTTP error 400")
    pc.url, pc.storage_pass, pc.fetch_was = "s3://b?region=us-east-1", storage_pass, pc.fetch
    pc.fetch = lambda url: pc.fetch_was(url.replace("s3://b", "https://builds.example").partition("?")[0])
    works, pc.realise = pc.realise, realise
    pc.system(B, n=2)
    pc.wants(B)
    for _ in range(12):
        left[0] = 3000.0
        assert pc.run() == 1 and not pc.load().get("failed")
        pc.t += 900
    left[0] = 600.0                                          # too little to begin with: nothing is counted either
    assert pc.run() == 1 and not pc.load().get("failed")
    left[0], pc.realise = 3000.0, lambda path: None
    assert pc.run() == 0 and pc.current()[1] == B and works


def test_a_refusal_from_the_storage_puts_no_pass_into_the_log(update, tmp_path):
    u = update.NixUpdater(place=tmp_path / "none")
    body = f"error: HTTP 400: <Error><Code>ExpiredToken</Code><Token-0>{PASS['token']}</Token-0></Error> {PASS['token']} {PASS['secret']}"
    with pytest.raises(autoupdate.StepError) as e:
        u.command(["/bin/sh", "-c", "printf '%s' \"$BODY\"; exit 1"],
                  env={"BODY": body, "AWS_SESSION_TOKEN": PASS["token"], "AWS_SECRET_ACCESS_KEY": PASS["secret"]})
    assert "HTTP 400" in str(e.value) and "made/up" not in str(e.value)
