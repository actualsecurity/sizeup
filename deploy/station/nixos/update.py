"""Updates of a NixOS station: it follows the hub's build like every station (sizeup/cloud/autoupdate.py, whose rules for
when to switch are used here as they are), but downloads the whole finished system instead of building a release.

    where    /etc/sizeup-builds.json (part of the system): {"url", "key"}: the storage GitHub puts every build of main in
             (.github/workflows/station-builds.yml), and the key that signs them. No url: no updates, and it says so.
             The storage is private: the station asks the hub for a pass of an hour (sizeup/cloud/buildspass.py)
    which    URL/builds/<commit>.json: {"build", "n", "urgent", "runs": {ARCH: hash}, "systems": {ARCH: /nix/store/...}}.
             n: how many commits main had; urgent: the n of the newest one with a "Station-Update: now" line; runs: the
             same for two commits that change nothing a station runs. Signed (<commit>.json.sig, sign.py): nix lets
             everything named after its own content pass without a signature, so what it names is only as good as the note.
    get      nix-store --realise: only what this disk doesn't have, each path refused without a valid signature
    check    that system's own sizeup loads this station's config and makes its databases, its programs start
    moment   autoupdate.py: never into a page or an open call of ours; a quiet radio first
    switch   the system's own switch-to-configuration: only services whose text changed are restarted. Another kernel (or
             what it starts with) needs a restart of the PC, at that same moment
    or back  sizeup must answer with the new build, else the system before is switched to again. After a restart of the PC
             the boot loader does that: a new system has three starts to prove itself (good.py)

The incident-source adapter (autoupdate.py "adapter") is private and a system is public, so it is never in one: the station
that has it keeps it in /opt/sizeup/adapters/<commit>, made from its own repo there, with autoupdate.py's checks, and
/opt/sizeup/adapter-for/<build of sizeup> points at the one it runs with (start-station puts it on Python's path, after sizeup). It follows its own ref;
an update of sizeup leaves it alone. ONE station has it: "adapter setup" asks whether it is off everywhere else.

The way back to an older system never needs the network: the last KEEP_SYSTEMS are on the disk. Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import platform
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import autoupdate as base  # noqa: E402

PLACE = Path("/etc/sizeup-builds.json")
STORE = Path("/nix/store")
PROFILE = Path("/nix/var/nix/profiles/system")
RUNNING = Path("/run/current-system")
BOOTED = Path("/run/booted-system")
NEXT = Path("/nix/var/nix/gcroots/sizeup-next")               # what is downloaded and not yet switched to is kept
SYSTEM = re.compile(r"/nix/store/([0-9a-z]{32}-nixos-system-[A-Za-z0-9._+-]{1,150})(?<!\.drv)")
PUBLIC = bytes.fromhex("302a300506032b6570032100")            # what openssl wants before a key's 32 public bytes
ROOM = 4 * 1024**3                                           # less than this free on the disk: old downloads go first
ADAPTER_DIR = re.compile(r"[0-9a-f]{40}-[a-z0-9_.]{1,20}")
NO_NETWORK = "no network with it"
REACH_S, REACH_BOOT_S = 120.0, 600.0                         # how long the storage may not be reachable after a switch, a restart
NET_TRIES, NET_WAIT_S = 3, 3600.0                            # an outage looks the same: such a build gets this many tries, this far apart
CUTS = 3                                                     # a switch cut off this often (a power cut each time?): enough
KEEP_SYSTEMS = 3
NO_PLACE = "this build doesn't say where updates come from"
STARTS_WITH = ("kernel", "initrd", "kernel-modules", "kernel-params")          # another one: only a restart uses it


class NotThere(base.StepError):
    """GitHub hasn't finished that build (or never will)."""


def web_address(url: str) -> tuple[str, str]:
    """(where to fetch it, its region: "" for a place that needs no pass) of a storage's address as nix writes it."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "s3":
        return url, ""
    q = dict(urllib.parse.parse_qsl(u.query))
    region = q.get("region", "us-east-1")
    if "endpoint" in q:                                      # (the tests' storage)
        return f"{q.get('scheme', 'https')}://{q['endpoint']}/{u.netloc}{u.path}", region
    return f"https://{u.netloc}.s3.{region}.amazonaws.com{u.path or '/'}", region


def inside(url: str, name: str) -> str:
    place, mark, query = url.partition("?")
    return f"{place}/{name}{mark}{query}"


def signature(url: str, region: str, d: dict, now: float | None = None) -> dict:
    """The headers that let this pass GET url (Amazon's Signature Version 4)."""
    u, at = urllib.parse.urlsplit(url), time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    nothing = hashlib.sha256(b"").hexdigest()
    headers = {"host": u.netloc, "x-amz-content-sha256": nothing, "x-amz-date": at, "x-amz-security-token": d["token"]}
    names, scope = ";".join(headers), f"{at[:8]}/{region}/s3/aws4_request"
    asked = "\n".join(["GET", u.path, u.query, *(f"{k}:{v}" for k, v in headers.items()), "", names, nothing])
    key = f"AWS4{d['secret']}".encode()
    for part in scope.split("/"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    text = f"AWS4-HMAC-SHA256\n{at}\n{scope}\n{hashlib.sha256(asked.encode()).hexdigest()}"
    return {**headers, "authorization": f"AWS4-HMAC-SHA256 Credential={d['key']}/{scope},SignedHeaders={names},"
                                        f"Signature={hmac.new(key, text.encode(), hashlib.sha256).hexdigest()}"}


class Unfinished(base.StepError):
    """The pass for the storage ended during a big download: what is here stays, the next try goes on. No fault of the build."""


class NixUpdater(base.Updater):
    def __init__(self, *a, place: Path = PLACE, store: Path = STORE, profile: Path = PROFILE, running: Path = RUNNING,
                 booted: Path = BOOTED, keep: Path = NEXT, **kw):
        super().__init__(*a, **kw)
        self.store, self.profile, self.running, self.booted, self.keep = store, profile, running, booted, keep
        try:
            d = json.loads(place.read_text())
            self.url, self.key = str(d["url"]).rstrip("/"), str(d["key"])
        except (OSError, ValueError, KeyError, TypeError):
            self.url = self.key = ""
        self.pass_file = self.p.want.with_name("builds-pass")
        self.arch = f"{platform.machine()}-linux"
        self._pointers: dict[str, dict] = {}
        self._bad = False                                    # the system being left failed

    # -- the outside world (tests replace these) ---------------------------------------------------------

    def command(self, argv: list[str], timeout: float = 600, ok: tuple[int, ...] = (0,), **kw) -> str:
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, errors="replace", timeout=timeout, check=False, **kw)
        except (OSError, subprocess.SubprocessError) as e:
            raise base.StepError(f"{Path(argv[0]).name}: {type(e).__name__}: {e}"[:300]) from None
        # (Amazon's refusals repeat what they were sent: a pass never goes into a log)
        text = re.sub(r"<([\w-]+)>[^<]*</\1>|<[^>]*>", " ", r.stdout) if "AWS_SESSION_TOKEN" in (kw.get("env") or {}) else r.stdout
        for name in ("AWS_SESSION_TOKEN", "AWS_SECRET_ACCESS_KEY", "AWS_ACCESS_KEY_ID"):
            text = text.replace((kw.get("env") or {}).get(name) or "\0", "...")
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if r.returncode not in ok:
            said = [ln[:250] for ln in lines if "signature" in ln][-1:] + [ln[:250] for ln in lines[-1:]]
            raise base.StepError(f"{Path(argv[0]).name}: {'; '.join(dict.fromkeys(said)) or f'exit {r.returncode}'}")
        return "\n".join(lines[-40:])

    def storage_pass(self, least: float = 60.0) -> dict:
        """The hub's pass for the storage (sizeup/cloud/buildspass.py), an hour long. The sizeup user writes that file: no
        symlink followed, no FIFO waited on, and nothing but what such a pass looks like taken from it."""
        try:
            fd = os.open(self.pass_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError
                d = json.loads(os.read(fd, 8192))
            finally:
                os.close(fd)
            if not all(re.fullmatch(r"[A-Za-z0-9/+=]{16,4096}", d[k]) for k in ("key", "secret", "token")):
                raise ValueError
            left = float(d["until"]) - time.time()
        except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RecursionError):
            raise base.StepError("no pass for the storage from the hub yet") from None
        if left < least:
            raise base.StepError("the pass for the storage is over: waiting for the hub's next one")
        return d

    def fetch(self, url: str) -> bytes:
        """This file of a storage (s3://...?region=... with the pass, or http)."""
        where, region = web_address(url)
        headers = signature(where, region, self.storage_pass()) if region else {}
        try:
            with urllib.request.urlopen(urllib.request.Request(where, headers=headers), timeout=30) as r:
                return r.read(65536)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NotThere("not built yet") from None
            raise base.StepError(f"the storage says {e.code}") from None
        except (OSError, ValueError) as e:
            raise base.StepError(f"can't reach the storage ({getattr(e, 'reason', e)})") from None

    def there(self) -> bool:
        """The storage answers, whatever it says: this station has a network."""
        try:
            urllib.request.urlopen(web_address(self.url)[0], timeout=20).close()
        except urllib.error.HTTPError:
            return True
        except (OSError, ValueError):
            return False
        return True

    def signed(self, data: bytes, sig: bytes, key: str = "") -> None:
        """StepError unless this is signed with the key of this station's own system (or this one)."""
        try:
            public = base64.b64decode((key or self.key).partition(":")[2], validate=True)
            if len(public) != 32:
                raise ValueError
        except ValueError:
            raise base.StepError("this build's key for updates can't be read") from None
        with tempfile.TemporaryDirectory(prefix="sizeup-note.") as d:
            for name, content in (("key", PUBLIC + public), ("data", data)):
                (Path(d) / name).write_bytes(content)
            # (64 bytes each: while the key changes there are two, the old key's and the new one's)
            for one in [sig[i:i + 64] for i in range(0, min(len(sig), 256), 64)]:
                (Path(d) / "sig").write_bytes(one)
                try:
                    self.command(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-keyform", "DER", "-inkey", f"{d}/key",
                                  "-in", f"{d}/data", "-sigfile", f"{d}/sig"], timeout=60)
                    return
                except base.StepError:
                    pass
        raise base.StepError("the storage's note isn't signed with our key")

    # -- systems instead of releases: a system's name is its directory in the store -----------------------------

    def current(self) -> tuple[str, str]:
        name = Path(os.path.realpath(self.running)).name
        return (name, self.build_of(name)) if self.running.exists() else ("", "")

    def build_of(self, name: str) -> str:
        try:
            return (self.store / name / "etc/sizeup-build").read_text().split()[0]
        except (OSError, IndexError):
            return ""

    def generations(self) -> list[tuple[int, str]]:
        out = []
        for p in self.profile.parent.glob(f"{self.profile.name}-*-link"):
            n = p.name[len(self.profile.name) + 1:-len("-link")]
            if n.isdigit() and p.is_symlink():
                out.append((int(n), Path(os.path.realpath(p)).name))
        return sorted(out)

    def history(self) -> list[str]:
        return [name for _, name in self.generations()]

    def releases(self) -> list[str]:
        return [name for name in dict.fromkeys(self.history()) if (self.store / name).is_dir()]

    def windows(self) -> str:
        return ""

    # -- the incident-source adapter: beside the system, never in it ---------------------------------------------

    @property
    def adapters(self) -> Path:
        return self.p.opt / "adapters"

    # Every build of sizeup has its own link to an adapter that was checked with it (start-station follows it): an update
    # never meets one made for another Python, and going back finds the one that worked there.
    def release_of(self, name: str) -> Path:
        return Path(os.path.realpath((self.store / name if name else self.running) / "etc/sizeup-release"))

    def adapter_link(self, rel: Path) -> Path:
        return self.p.opt / "adapter-for" / rel.name

    def link_adapter(self, rel: Path, to: Path | None) -> None:
        link = self.adapter_link(rel)
        if to is None:
            link.unlink(missing_ok=True)
            return
        link.parent.mkdir(exist_ok=True)
        tmp = link.with_name(f".new-{link.name}")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(to)
        os.replace(tmp, link)

    @staticmethod
    def py_tag(rel: Path) -> str:
        try:
            return (rel / "PYTHON").read_text().split()[0]
        except (OSError, IndexError):
            raise base.StepError("adapter: this build doesn't say its Python") from None

    def release_adapter(self, name: str) -> dict | None:
        """The one this system runs with ("": the running system)."""
        d = base.read_state(self.adapter_link(self.release_of(name)) / base.ADAPTER_FILE)
        return d if d.get("commit") else None

    def adapter_ready(self, st: dict, name: str, target: str, sha: str) -> None:
        """The running system's adapter for the next one too: checked with it, built again for another Python. One that
        doesn't work with it is left out there: never a reason not to update sizeup."""
        have, rel = self.release_adapter(name), self.release_of(target)
        if have is None or rel == self.release_of(name):
            return
        commit = str(have["commit"])
        self.adapter_attempt(st, commit)
        try:
            if have.get("python") == self.py_tag(rel):
                to = Path(os.path.realpath(self.adapter_link(self.release_of(name))))
                self.self_check(rel, str(have["dist"]), to)
            else:
                to = self.put_adapter(have, commit, rel)
        except (base.StepError, OSError) as e:
            self.link_adapter(rel, None)
            self.result(f"update to {base.short(sha)}: goes on without the adapter", detail=self.adapter_fail(st, commit, e, sha))
            return
        self.adapter_rec(st)["retry"].pop(commit, None)
        self.link_adapter(rel, to)

    def without_adapter(self, st: dict, sha: str, why: str) -> str:
        """sizeup doesn't come up on build sha: once more without its adapter, before the build is blamed."""
        have, link = self.release_adapter(""), self.adapter_link(self.release_of(""))
        if have is None:
            return why
        old = Path(os.path.realpath(link))
        self.note(f"auto-update: {base.short(sha)} didn't come up: trying it without the adapter")
        try:
            self.point_adapter(None)
            still = self.healthy(sha)
        except (base.StepError, OSError) as e:
            still = str(e)[:300]
        if not still:
            self.adapter_failed(st, str(have["commit"]), why, sha)
            return ""
        try:                                                 # not its fault. (the system before this may have the same sizeup)
            self.point_adapter(old)
        except (base.StepError, OSError) as e:
            self.note(f"auto-update: the adapter isn't back: {e}")
        return still

    def tidy_adapters(self) -> None:
        """Links of builds that left this disk, and adapters no build has any more."""
        links = [p for p in (self.p.opt / "adapter-for").glob("*") if p.is_symlink()] if (self.p.opt / "adapter-for").is_dir() else []
        here = {self.release_of(name).name for name in self.releases()} | {self.release_of("").name}
        for p in links:
            if p.name not in here:
                p.unlink(missing_ok=True)
        used = {os.path.realpath(p) for p in links if p.is_symlink()}
        for d in self.adapters.glob("*") if self.adapters.is_dir() else []:
            if os.path.realpath(d) not in used:
                shutil.rmtree(d, ignore_errors=True)

    def _adapter_failed_here(self, afailed: dict, name: str) -> bool:
        return False                                         # (going back to a system doesn't change the adapter)

    # its credentials: the unit always takes what is in the credstore (station.nix), so no file of ours says so
    def dropin_problem(self) -> str:
        return ""

    def write_dropin(self, exclude: set[str] = frozenset()) -> bool:
        return True

    def configupdate(self, *extra: str) -> tuple[int, str]:
        prev = self.previous()
        said = subprocess.run([sys.executable, "-I", str(self.p.current / "sizeup/cloud/configupdate.py"), str(self.p.config),
                               str(self.p.marks), "--leaving", str(self.store / prev / "etc/sizeup-release") if prev else "", *extra],
                              capture_output=True, text=True, timeout=60, check=False)
        return said.returncode, (said.stdout + said.stderr).strip()

    def build_wheels(self, rel: Path, src: Path, out: Path) -> None:
        """As the sizeup user, from what the system has: nothing is fetched, so an adapter that needs more is refused."""
        pw = pwd.getpwnam(base.SVC_USER)
        os.chmod(src.parent, 0o700)                          # (closed to everybody while its files change hands)
        for p in (*src.rglob("*"), src, out, src.parent):     # (never what a link points at; the way in last)
            os.lchown(p, pw.pw_uid, pw.pw_gid)
        try:
            self.command([str(rel / "venv/bin/build-python"), "-m", "pip", "wheel", "-q", "--no-index", "--no-build-isolation", "--no-deps",
                          "--no-cache-dir", "--disable-pip-version-check", "-w", str(out), str(src)],
                         env={"HOME": str(src.parent), "PATH": "/run/current-system/sw/bin", "TMPDIR": str(src.parent)},
                         cwd=str(src.parent), user=base.SVC_USER, group=base.SVC_USER, extra_groups=[])
        except base.StepError:                               # (its output is the adapter's: not passed on)
            raise base.StepError("adapter: wheel build failed") from None

    def put_adapter(self, ad: dict, commit: str, rel: Path) -> Path:
        """/opt/sizeup/adapters/<commit>-<python>: its checked wheels unpacked by root, its self-check passed with this sizeup."""
        python = self.py_tag(rel)
        to, tmp = self.adapters / f"{commit}-{python}", self.adapters / f".new-{commit}"
        had = base.read_state(to / base.ADAPTER_FILE)
        if had.get("commit") == commit:
            self.self_check(rel, str(had["dist"]), to)
            return to
        wheels, dist = self.wheels(ad, commit, rel)
        for d in (tmp, to):
            shutil.rmtree(d, ignore_errors=True)
        tmp.mkdir(parents=True)
        for d in (self.adapters, tmp):
            d.chmod(0o755)
        try:
            taken = {m.lower() for m in sys.stdlib_module_names} | {"sizeup", "numpy"}     # (its directory comes before Python's own)
            for w in sorted(wheels.glob("*.whl")):
                if bad := self.wheel_problem(w):
                    raise base.StepError(f"adapter: wheel refused: {bad}", base.PREFLIGHT_EXIT)
                if clash := self.wheel_tops(w) & taken:
                    raise base.StepError(f"adapter: wheel refused: it would replace {', '.join(sorted(clash))[:120]}", base.PREFLIGHT_EXIT)
                taken |= self.wheel_tops(w)
                self.install_wheel(tmp, w)
            got = self.self_check(rel, dist, tmp)
            (tmp / base.ADAPTER_FILE).write_text(json.dumps({"repo": ad["repo"], "ref": ad["ref"], "commit": commit, "dist": dist, "python": python,
                                                             "at": self.clock(), **got}, indent=1, sort_keys=True) + "\n")
            os.sync()                                        # (a power cut never leaves a half one that looks whole)
            os.replace(tmp, to)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return to

    def self_check(self, rel: Path, dist: str, site: Path | None = None) -> dict:
        """Its own check, as the sizeup user and without its credentials."""
        env = {"PATH": "/run/current-system/sw/bin", "HOME": "/var/lib/sizeup", "PYTHONPATH": f"{rel}:{site or self.adapter_link(rel)}",
               "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        said = self.command([f"{rel}/venv/bin/python", "-c", base.ADAPTER_CHECK, dist, self.settings().get("role") or "station",
                             base.ADAPTER_GROUP], timeout=base.ADAPTER_CHECK_S, ok=(0, 3), env=env, cwd=str(rel),
                            user=base.SVC_USER, group=base.SVC_USER, extra_groups=[])
        try:
            d = json.loads(said.splitlines()[-1])
        except (ValueError, IndexError):
            d = {}
        if not isinstance(d, dict) or not d.get("ok"):
            raise base.StepError(f"adapter self-check: {d.get('why') or 'no answer'}"[:300], base.PREFLIGHT_EXIT)
        return {"version": str(d.get("version") or "")[:40], "sources": [str(x)[:40] for x in d.get("sources") or []][:20]}

    def point_adapter(self, to: Path | None) -> None:
        """This adapter (none) for the running system from sizeup's next start on, and that start now."""
        self.link_adapter(self.release_of(""), to)
        self.command(["systemctl", "restart", "sizeup-station.service"])

    def change_adapter(self, st: dict, name: str, build: str, ad: dict | None, commit: str) -> int:
        """The adapter at commit (none), sizeup's build the same. Every word about it stays on the station (autoupdate.py)."""
        t0, tag = self.clock(), f"adapter change on {base.short(build)}"
        have, link = self.release_adapter(name), self.adapter_link(self.release_of(name))
        if ad is not None and have and have["commit"] == commit:          # another name for the same: nothing to restart for
            file = link / base.ADAPTER_FILE
            tmp = file.with_name(".new")
            tmp.write_text(json.dumps(dict(have, repo=ad["repo"], ref=ad["ref"]), indent=1, sort_keys=True) + "\n")
            os.replace(tmp, file)
            self.save(st, state="current", current=build)
            return 0
        old = Path(os.path.realpath(link)) if link.exists() else None
        last = {"at": t0, "from": build, "to": build, "adapter": commit[:12]}
        to = None
        if ad is not None:
            self.adapter_attempt(st, commit)
            try:
                to = self.put_adapter(ad, commit, self.release_of(name))
            except (base.StepError, OSError) as e:
                self.result(f"{tag}: not changed: it didn't build", detail=self.adapter_fail(st, commit, e, build))
                self.save(st, state="current", current=build)
                return 1
            self.adapter_rec(st)["retry"].pop(commit, None)
        self.save(st, state="deferred", to=build)
        go, how = self.pick_moment(st, tag, build, build, build, True)
        if not go:
            return 0
        last["switch_at"] = round(self.clock(), 1)
        self.save(st, adapter_switch={"old": old.name if old else "", "new": commit, "rel": link.name}, last=last)
        try:
            self.point_adapter(to)
            why = self.healthy(build)
        except base.StepError as e:
            why = str(e)[:300]
        if why:
            self.adapter_back(st, build, tag, why)
            return 1
        if to is None:                                       # taken off this station: going back to a system doesn't bring it back
            for p in (self.p.opt / "adapter-for").glob("*"):
                p.unlink(missing_ok=True)
        self.tidy_adapters()
        self.result(f"{tag}: ok in {self.clock() - t0:.0f} s", detail=base.quiet_words(how))
        self.save(st, state="current", current=build, last=dict(last, result="ok", why=""), adapter_switch=None)
        return 0

    def adapter_back(self, st: dict, build: str, tag: str, why: str) -> None:
        """The adapter before this change again, whatever the disk says to writing that down. Once: when sizeup doesn't
        answer with that one either, something else is wrong, and more restarts (each a log-on) don't help."""
        sw = st.get("adapter_switch") if isinstance(st.get("adapter_switch"), dict) else {}
        old = self.adapters / str(sw["old"]) if ADAPTER_DIR.fullmatch(str(sw.get("old") or "")) else None
        try:
            self.link_adapter(self.release_of(""), old)
        except OSError as e:                                 # (a full disk: nothing changed yet; the next run tries this again)
            self.note(f"auto-update: {tag}: {why}; the one before can't be put back yet: {e}")
            return
        try:
            self.point_adapter(old)
            back = self.healthy(build)
        except (base.StepError, OSError) as e:
            back = str(e)[:300]
        if sw.get("new"):
            self.adapter_failed(st, str(sw["new"]), why, build)
        self.result(f"{tag}: FAILED ({base.public(why)}): as it was: {'ok' if not back else 'FAILED TOO: ' + back}")
        last = st["last"] if isinstance(st.get("last"), dict) else {}
        self.save(st, state="current", current=build, adapter_switch=None,
                  last=dict(last, result="rolled back" if not back else "rollback failed", why=why))

    def adapter_cut_off(self, st: dict) -> None:
        """A run that changed the adapter was cut off (a power cut): does sizeup answer with it?"""
        build = self.current()[1]
        if st["adapter_switch"].get("rel") != self.release_of("").name:
            self.save(st, adapter_switch=None)               # (another system runs by now, with its own)
        elif why := self.healthy(build):
            self.adapter_back(st, build, f"adapter change on {base.short(build)}", f"cut off; then {why}")
        else:
            self.save(st, adapter_switch=None)

    # -- which build ---------------------------------------------------------------------------------------------

    def pointer(self, sha: str) -> dict:
        if sha not in self._pointers:
            try:
                data = self.fetch(inside(self.url, f"builds/{sha}.json"))
                self.signed(data, self.fetch(inside(self.url, f"builds/{sha}.json.sig")))
                d = json.loads(data)
                system = d["systems"][self.arch]
                if d["build"] != sha or not SYSTEM.fullmatch(system):
                    raise ValueError("it names another build")
                self._pointers[sha] = {"n": int(d["n"]), "urgent": int(d["urgent"]), "runs": str(d["runs"][self.arch]),
                                       "system": system}
            except (ValueError, KeyError, TypeError) as e:
                raise base.StepError(f"the storage's note about {base.short(sha)} can't be used ({type(e).__name__}: {e})") from None
        return self._pointers[sha]

    def _look(self, sha: str) -> dict | None:
        try:
            return self.pointer(sha) if base.FULL_SHA.fullmatch(sha or "") else None
        except base.StepError:
            return None

    def older(self, build: str, sha: str) -> bool:
        """The hub went back: fewer commits on main than this build's. No note on either: a build this station ran."""
        new, old = self._look(sha), self._look(build)
        if new and old:
            return new["n"] < old["n"]
        return not base.same_build(build, sha) and self.ran_before(sha)

    def urgent(self, build: str, sha: str) -> str:
        new, old = self._look(sha), self._look(build)
        if new and old and new["urgent"] > old["n"]:
            return "urgent build (Station-Update: now)"
        return self.asked_now()

    def descends(self, w: str, sha: str) -> bool:
        """The hub's build w comes after sha. Not known (not built yet, no network): taken as after it, as at every station."""
        new, old = self._look(w), self._look(sha)
        return new is None or old is None or new["n"] > old["n"]

    # -- get, check, switch ---------------------------------------------------------------------------------------

    def get(self, sha: str) -> str:
        """That build's system on this disk, checked: its name."""
        path = self.pointer(sha)["system"]
        name = Path(path).name
        if self.free() < ROOM:
            self.note("auto-update: little room on the disk: clearing old downloads first")
            self.command(["nix-store", "--gc"], timeout=3600)
        try:
            self.realise(path)
        except base.StepError:
            if self.url.startswith("s3://"):
                try:
                    self.storage_pass(least=30.0)
                except base.StepError:
                    raise Unfinished("the pass for the storage ended during the download") from None
            raise
        if self.build_of(name) != sha:
            raise base.StepError(f"the system the storage names isn't build {base.short(sha)}", base.PREFLIGHT_EXIT)
        self.same_place(name, sha)
        self.preflight(self.store / name)
        return name

    def realise(self, path: str) -> None:
        self.command(["nix-store", "--realise", path, "--add-root", str(self.keep), "--option", "substituters", self.url,
                      "--option", "trusted-public-keys", self.key, "--option", "require-sigs", "true",
                      "--option", "narinfo-cache-negative-ttl", "0",
                      "--option", "narinfo-cache-positive-ttl", "0", "--option", "fsync-store-paths", "true"], timeout=2 * 3600,
                     **({"env": self.with_pass()} if self.url.startswith("s3://") else {}))

    def with_pass(self) -> dict:
        """For nix: in its environment only, never in a command line or a file of its own. (A big download that outlives the
        pass goes on from there at the next try.)"""
        d = self.storage_pass()
        return {**os.environ, "AWS_ACCESS_KEY_ID": d["key"], "AWS_SECRET_ACCESS_KEY": d["secret"], "AWS_SESSION_TOKEN": d["token"],
                "AWS_EC2_METADATA_DISABLED": "true"}

    def same_place(self, name: str, sha: str) -> None:
        """A build that looks for updates elsewhere must find itself there, signed: else it would never update again."""
        try:
            d = json.loads((self.store / name / "etc/sizeup-builds.json").read_text())
            url, key = str(d["url"]).rstrip("/"), str(d["key"])
            if (url, key) == (self.url, self.key):
                return
            if not url.startswith(("https://", "s3://")):
                raise ValueError("no place")
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise base.StepError(f"it would never find updates again ({type(e).__name__}: {e})"[:300], base.PREFLIGHT_EXIT) from None
        data, sig = (self.fetch(inside(url, f"builds/{sha}.json{x}")) for x in ("", ".sig"))      # (not there now: tried again)
        try:
            self.signed(data, sig, key)
            if json.loads(data)["build"] != sha:
                raise ValueError("another build")
        except (base.StepError, ValueError, KeyError, TypeError) as e:
            raise base.StepError(f"it would never find updates again ({type(e).__name__}: {e})"[:300], base.PREFLIGHT_EXIT) from None

    def reaches(self, wait: float) -> bool:
        """The storage answers: without a network this station would never hear of the next build, nor the hub of it."""
        t0 = self.clock()
        while not self.there():
            if self.clock() - t0 >= wait:
                return False
            self.sleep(5.0)
        return True

    def works(self, st: dict, sha: str, wait: float = REACH_S) -> str:
        """"" once sizeup answers with build sha (if need be without its adapter) and the network is there; else why not."""
        if (why := self.healthy(sha)) and (why := self.without_adapter(st, sha, why)):
            return why
        return "" if self.reaches(wait) else NO_NETWORK

    def free(self) -> int:
        return shutil.disk_usage(self.store).free

    def preflight(self, system: Path) -> None:
        """The new system's own programs, on this station's config, as the sizeup user: nothing of the running one touched."""
        rel = Path(os.path.realpath(system / "etc/sizeup-release"))
        with tempfile.TemporaryDirectory(prefix="sizeup-preflight.") as d:
            shutil.chown(d, base.SVC_USER, base.SVC_USER)
            env = {"HOME": d, "SIZEUP_STATE_DIR": d, "PYTHONPATH": str(rel), "PYTHONDONTWRITEBYTECODE": "1",
                   "PATH": f"{system}/sw/bin"}
            python, conf = f"{rel}/venv/bin/python", str(self.p.config)
            for what, argv in (
                ("sizeup doesn't load", ["-c", "import sizeup.app, sizeup.cloud.station, sizeup.cloud.stationmode, sizeup.web.server"]),
                ("this station's config doesn't load", ["-c", "import sys; from sizeup.config import load; load(sys.argv[1])", conf]),
                ("its databases don't come up", ["-m", "sizeup", "--config", conf, "--init-state"]),
            ):
                try:
                    self.command([python, *argv], env=env, cwd=str(rel), user=base.SVC_USER, group=base.SVC_USER, extra_groups=[])
                except base.StepError as e:
                    raise base.StepError(f"{what}: {e}", base.PREFLIGHT_EXIT) from None

    def needs_restart(self, name: str) -> bool:
        """Its kernel, or what that starts with, isn't the one this PC was started with."""
        def of(system: Path, part: str) -> str:
            p = system / part
            return p.read_text() if part == "kernel-params" and p.is_file() else os.path.realpath(p)
        return any(of(self.store / name, part) != of(self.booted, part) for part in STARTS_WITH)

    def activate(self, name: str, leaving: str = "") -> None:
        system = self.store / name
        if not system.is_dir():
            raise base.StepError(f"{name} isn't on this disk any more")
        if not (system / "bin/switch-to-configuration").exists():
            raise base.StepError(f"{name} has nothing to switch to it with")
        self.keep_only(name, leaving if self._bad else "")
        tool, restart = str(system / "bin/switch-to-configuration"), self.needs_restart(name)
        # (4: some service didn't start, any service. Whether sizeup did is asked next, in healthy())
        said = self.command([tool, "boot" if restart else "switch"], timeout=900, ok=(0, 4))
        self.note(said)
        if restart:
            self.note("auto-update: another kernel: restarting this PC")
            try:
                self.save(self.load(), asked_restart=self.build_of(name))
            except OSError as e:                             # (a full disk: the restart matters more)
                self.note(f"auto-update: {e}")
            self.restart()

    def keep_only(self, name: str, without: str = "") -> None:
        """System NAME is the newest; one that failed (without) is nothing to go back to: out of the list of systems, and
        so out of the boot menu once that is written."""
        self.command(["nix-env", "--profile", str(self.profile), "--set", str(self.store / name)])
        gone = [str(n) for n, was in self.generations() if was == without and was != name]
        if gone:
            self.command(["nix-env", "--profile", str(self.profile), "--delete-generations", *gone])

    def restart(self) -> None:
        self.command(["systemctl", "reboot"])
        self.sleep(600)                                      # (stopped by the restart: _interrupted() goes on from there)
        raise base.StepError("the PC did not restart")

    def _back(self, st: dict, sha: str, why: str, name: str, leaving: str) -> str:
        """Back to system NAME; "" when it answers. sha is on record as failed BEFORE the switch: it may restart the PC, and
        what runs then must not try sha again."""
        self._failed(st, sha, why)
        if why == NO_NETWORK:
            seen = st.get("no_network") if isinstance(st.get("no_network"), dict) else {}
            st["no_network"] = {sha: int(seen.get(sha) or 0) + 1}
        last = st["last"] if isinstance(st.get("last"), dict) else {}
        try:
            self.save(st, state="failed", hold=None, last=dict(last, result="rolled back", why=why))
        except OSError as e:                                 # (a full disk: going back matters more)
            self.note(f"auto-update: {e}")
        self._bad = True
        try:
            return self._switch_back(name, leaving)
        finally:
            self._bad = False

    def another_try(self, st: dict) -> None:
        """A build that was left because the network was gone: that may have been an outage. Tried again, NET_TRIES in all."""
        seen = st.get("no_network") if isinstance(st.get("no_network"), dict) else {}
        for sha, n in seen.items():
            f = (st.get("failed") or {}).get(sha) or {}
            if f.get("why") == NO_NETWORK and n < NET_TRIES and not 0 <= self.clock() - float(f.get("at") or 0) < NET_WAIT_S:
                st["failed"].pop(sha)
                self.save(st)

    def _interrupted(self, st: dict) -> None:
        """The run before this one was cut off while it updated: by the restart of the PC it asked for, or a power cut."""
        name, build = self.current()
        to, frm = str(st.get("to") or ""), str(st.get("from") or "")
        tag = f"update {base.short(self.build_of(frm))} -> {base.short(to)}"
        last = st["last"] if isinstance(st.get("last"), dict) else {}
        if to and base.same_build(build, to) and frm != name:
            why = self.works(st, build, REACH_BOOT_S)
            if not why:
                self.result(f"{tag}: ok, after a restart of the PC")
                self.save(st, state="current", current=build, pending=None, last=dict(last, result="ok", why=""))
                self.prune()
                return
            back = self._back(st, to, why, frm, name)
            self.result(f"{tag}: FAILED after a restart of the PC ({why}): back on {base.short(self.build_of(frm))}: "
                        + ("ok" if not back else f"FAILED TOO: {back}"))
            self.save(st, last=dict(last, result="rolled back" if not back else "rollback failed", why=why))
        elif st.get("phase") == "switch" and to:
            # it was to run and doesn't. Started and given up by the boot loader; or cut off before it ever was started
            tried = base.same_build(st.get("asked_restart"), to)
            cuts = int(st.get("cuts") or 0) + 1 if not tried else CUTS
            why = "it did not come up after a restart of the PC" if tried else f"cut off {CUTS} times while it switched"
            if cuts >= CUTS:
                self._failed(st, to, why)
                self.result(f"{tag}: {why}: back on {base.short(build)}")
                self.save(st, state="failed", current=build, cuts=None, last=dict(last, result="rolled back", why=why))
            else:
                self.note(f"auto-update: {tag}: cut off: still on {base.short(build)}, trying again")
                self.save(st, state="current", current=build, cuts=cuts)
            try:                                             # the list of systems and the boot menu say what runs
                bad = [was for _, was in self.generations() if cuts >= CUTS and base.same_build(self.build_of(was), to)]
                self.keep_only(name, bad[0] if bad else "")
                self.command([str(self.store / name / "bin/switch-to-configuration"), "boot"], timeout=900, ok=(0, 4))
            except base.StepError as e:
                self.note(f"auto-update: {e}")
        else:
            self.save(st, state="current", current=build)

    def rollback(self, force: bool = False) -> int:
        """sizeup-station rollback: the system before this one; the one left waits for the hub to move on."""
        st, (name, build), prev = self.load(), self.current(), self.previous()
        if not prev:
            print("No earlier system to go back to.", file=sys.stderr)
            return 1
        why = self._back(st, build, "rolled back by hand (sizeup-station rollback)", prev, name)
        new = self.current()[1]
        self.result(f"rollback {base.short(build)} -> {base.short(new)}: " + ("ok" if not why else f"FAILED: {why}"))
        self.save(st, state="failed", current=new,
                  last={"at": self.clock(), "from": build, "to": new, "result": "rolled back by hand", "why": why})
        return 0 if not why else 1

    def prune(self) -> list[str]:
        """The last KEEP_SYSTEMS systems stay, the running one always; what only older ones need leaves the disk."""
        running = self.current()[0]
        keep = {running, *list(dict.fromkeys(reversed(self.history())))[:KEEP_SYSTEMS]}
        old = [str(n) for n, name in self.generations()[:-1] if name not in keep]
        try:
            if old:
                self.command(["nix-env", "--profile", str(self.profile), "--delete-generations", *old])
                # (the boot menu first, so that it never offers a system that is gone)
                self.command([str(self.running / "bin/switch-to-configuration"), "boot"], ok=(0, 4))
            self.keep.unlink(missing_ok=True)
            self.command(["nix-store", "--gc"], timeout=3600)
            self.tidy_adapters()
        except (base.StepError, OSError) as e:
            self.note(f"auto-update: old systems not removed: {e}")
        return old

    # -- the work -----------------------------------------------------------------------------------------------

    def _run(self) -> int:
        self._pointers = {}
        st = self.load()
        if st.get("adapter_switch"):
            self.adapter_cut_off(st)
        if not self.url:
            if st.get("paused") != NO_PLACE:
                self.save(st, state="paused", paused=NO_PLACE, current=self.current()[1])
                self.note(f"auto-update: off: {NO_PLACE}")
            return self.adapter_check(st, *self.current())   # (it has its own repo)
        self.another_try(st)
        return super()._run()

    def update(self, st: dict, name: str, build: str, want: str, adapter=None) -> int:
        if adapter is not None:
            return self.change_adapter(st, name, build, *adapter)
        t0 = self.clock()
        tag = f"update {base.short(build)} -> {base.short(want)}"
        last = {"at": t0, "from": build, "to": want}
        try:
            new = self.pointer(want)
            if self.url.startswith("s3://"):
                self.storage_pass(least=1800.0)              # (time enough for a big download: the station renews it well before)
        except base.StepError as e:
            self.note(f"auto-update: {tag}: {e}: staying on {base.short(build)}; trying again at the next check")
            self.save(st, state="behind", current=build, hub=want, paused="")
            return 0 if isinstance(e, NotThere) else 1
        old = self._look(build)
        if old and old["runs"] == new["runs"]:
            eq = dict(st.get("equivalent") or {}) if isinstance(st.get("equivalent"), dict) else {}
            eq[want] = build
            st["equivalent"] = dict(list(eq.items())[-base.KEEP_EQUIVALENT:])
            self.result(f"{tag}: nothing the station runs changed: no restart; up to date")
            self.save(st, state="current", current=build, hub=want, paused="", pending=None,
                      last=dict(last, result="no runtime change", why="", seconds=0))
            return 0
        self.save(st, state="updating", phase="build", to=want, hub=want, paused="", asked_restart=None, **{"from": name})
        n = self._attempt(st, want)
        if n > base.MAX_STAGES:                              # (each try ended this whole program: out of memory, say)
            return self._not_built(st, base.StepError("each try was cut off"), tag, want, build, n, False, last)
        self.note(f"auto-update: {tag}: downloading (try {n} of {base.MAX_STAGES})")
        try:
            target = self.get(want)
        except Unfinished as e:
            st["retry"][want].update(n=n - 1, next_at=0.0, why=str(e))
            self.note(f"auto-update: {tag}: {e}: going on at the next check")
            self.save(st, state="behind", current=build)
            return 1
        except (base.StepError, OSError) as e:
            return self._not_built(st, e, tag, want, build, n, False, last)
        self.adapter_ready(st, name, target, want)
        st.pop("retry", None)
        staged = self.clock() - t0
        self.save(st, state="deferred", to_release=target)
        go, how = self.pick_moment(st, tag, build, want, want, False)
        if not go:
            return 0
        before = self.radios_ok()
        t1 = self.clock()
        last["switch_at"] = round(t1, 1)
        self.save(st, state="updating", phase="switch", hold=None, last=last)
        try:
            self.activate(target, name)
            why = self.works(st, want)
        except base.StepError as e:
            why = str(e)[:300]
        up = self.clock() - t1
        if not why:
            radios = self.radios_back(before, t1)
            secs = self.clock() - t0
            self.result(f"{tag}: ok in {secs:.0f} s (downloaded {staged:.0f} s, waited {base._mins(how['waited'])} for a "
                        f"quiet moment; web back {up:.0f} s after the switch"
                        + (f", radios {radios:.0f} s" if radios is not None else "") + ")", detail=base.quiet_words(how))
            self.save(st, state="current", current=want, hub=want, pending=None, cuts=None,
                      last=dict(last, result="ok", why="", seconds=round(secs), staged_s=round(staged),
                                waited_s=round(how["waited"]), went=how["why"][:200], up_s=round(up, 1),
                                radios_s=None if radios is None else round(radios, 1)))
            self.prune()
            return 0
        back = self._back(st, want, why, name, target)
        again = why == NO_NETWORK and st["no_network"][want] < NET_TRIES
        self.result(f"{tag}: FAILED ({why}): back on {base.short(build)}: {'ok' if not back else 'FAILED TOO: ' + back}; "
                    + (f"trying it again in {NET_WAIT_S / 60:.0f} min" if again else f"not trying {base.short(want)} again until the hub moves on"))
        self.save(st, state="failed", current=self.current()[1] or build,
                  last=dict(last, result="rolled back" if not back else "rollback failed",
                            why=why + ("" if not back else f"; going back: {back}"), seconds=round(self.clock() - t0)))
        return 1

    def report(self) -> dict:
        r = super().report()
        if not self.url:
            r.update(paused=NO_PLACE, state="paused", text=f"version {base.short(r['build'])}: {NO_PLACE}")
        return r


ONE_READER = """Only ONE station may read this source, never two at once.
Is it switched off on every other station (sudo sizeup-station adapter remove, or that station is off)?
Type OFF to go on: """


def main(argv: list[str], ask=input) -> int:
    if argv[:2] == ["adapter", "setup"]:
        mine = NixUpdater().adapter()                        # (set up here already, and not removed since: no question)
        if (not mine or mine["why"]) and ask(ONE_READER).strip() != "OFF":
            print("Nothing changed.")
            return 2
    base.Updater = NixUpdater                                # (its command line: run, now, status, doctor, on, off, rollback, adapter)
    return base.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
