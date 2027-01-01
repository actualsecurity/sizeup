"""Station auto-update (issue #58): a Linux station installed by deploy/station/install-linux.sh runs
the exact commit the hub runs, and moves to the hub's new build by itself, within about a minute,
side by side: the new release is built and checked next to the running one, then one switch.

    hub      POST /api/station/state answers {ok, build}: its SIZEUP_BUILD, the git sha CI built the
             image from (.github/workflows/deploy.yml)
    station  StationLink hands every answer to Watch.hub(). Once the hub has said the same build for
             STABLE_S (a rolling deploy answers with old and new for a while) it goes into
             /run/sizeup/update-wanted ($SIZEUP_UPDATE_DIR: the one thing the sizeup user writes for
             this). Rewritten every REFRESH_S while the hub answers; the updater ignores a want older
             than WANT_MAX_AGE_S (the hub out of reach that long: stay put). An empty or unknown build
             removes it: nothing happens.
    updater  sizeup-update.service (root, oneshot), started by sizeup-update.path the moment that file
             changes and by sizeup-update.timer as a safety net. This file, installed as
             /usr/local/lib/sizeup/autoupdate.py, run by the system python3 (stdlib only), outside the
             sizeup process: restarting sizeup can't kill it half-way.
               1. nothing to do: no want, already on it, paused, or this sha failed before
               2. git fetch into /opt/sizeup/repo.git (root's bare clone; HTTPS, or SSH with its deploy key); the
                  sha must be on origin/main (git merge-base --is-ancestor): only what the hub can run
               3. stage: that commit's own install-linux.sh --stage SHA builds
                  /opt/sizeup/releases/<sha> (the code from git; the current venv as hard links unless
                  pyproject.toml changed; trunk-recorder / whisper.cpp / rtl-sdr into builds/<pin> only
                  when a pin changed) and preflights it (imports, the config loads, the databases come
                  up in a scratch dir, the units parse, the programs run). The running station is not
                  touched; a failed preflight = no switch, the sha recorded as failed
               4. the moment to switch (moment(), pick_moment(); the station's GET /api/station-mode, "update" ->
                  "hold"): one switch per burst of hub deploys, never mid-page. In order:
                    settle  the hub's build held still SETTLE_S (a newer one meanwhile: that one is staged and
                            waited for instead, the older one never switched to: "N hub builds in between skipped")
                    call    no call of ours is open (the hub's count, "open_calls" in its answers; no count for a
                            while: waited for UNKNOWN_MAX_S at most)
                    busy    nothing the station would cut off: a page coming in or held for its continuation, an
                            emergency event of ours dispatched in the last few minutes, an emergency window, a
                            carrier open, someone talking, a page / Fire-EMS clip waiting for speech-to-text
                    stt     few transcriptions waiting (STT_FEW: 5 at first, more the longer it has waited)
                  CEILING_S behind the hub: no more settling or waiting for a short queue, and no chasing a newer
                  hub build (the staged one goes; the newer one after it); radio traffic alone then holds it QUIET_MAX_S
                  from when that traffic began, then it goes anyway. A page being received and an open call (the hub
                  says which count) hold it past that; a page on the air 10 min is stuck and doesn't. A fix (urgent, or
                  the hub went back to an older build) waits FIX_MAX_S for them, then for a moment without a page,
                  QUIET_MAX_S more at most. After an hour of a call the run ends (its unit's time limit) and the
                  timer's next one waits on; an adapter's change ends its run at once. What it waits for is on Health
                  and in `autoupdate status`; the hub's status and the result line say only "a quiet moment".
                  sizeup-station autoupdate off while it waits: nothing switches (looked at each poll). Urgent (sizeup-station autoupdate now, or a commit
                  since the running build with a "Station-Update: now" line): no settling, no queue, radio traffic holds
                  it QUIET_MAX_S at most; the person's "now" goes past an open call at once. Each reason is said once in the journal, then every NOTE_S (state.json:
                  state "deferred", "hold", shown as "staged, switching by HH:MM" on the station's Hub row and the
                  hub, which the deploy check accepts); the result line says what it
                  waited for, why it went and what was in flight at the switch. Clips still waiting for
                  speech-to-text at the restart are handed over by the station itself (App._stt_handoff)
               5. activate: install-linux.sh --activate SHA: the build links and /opt/sizeup/current
                  are swapped by rename, one restart of sizeup-station (whisper-server and trunk-recorder
                  are services of their own: the model stays loaded, P25 stays on its control channel,
                  unless what they run changed). Going to a release from before trunk-recorder's own
                  service (#71), that service is stopped and removed first: its sizeup runs trunk-recorder
                  itself, and would find the dongle claimed
               6. /healthz must answer with the new build within HEALTH_S, else the same swap back to
                  the release that ran before (nothing rebuilt), and the sha is remembered as failed:
                  not tried again until the hub moves on to another one
               7. the last KEEP_RELEASES releases are kept, older ones and unused builds removed
               8. WSL: deploy/station/windows/*.ps1 differ from C:\\ProgramData\\sizeup: copied over
                  through /mnt/c, or "Windows scripts out of date: run install-windows.ps1"
             One line per attempt and result: the journal (sizeup-update) and /var/log/sizeup-update.log.
             What it did: /var/lib/sizeup-update/state.json (root's, world-readable), shown on the
             station's Hub row, by sizeup-station status / doctor and, in the station's status, on the hub.
             Its "phase" while "updating": "build" (fetch, build, preflight: the radios keep running) or
             "switch" (from step 5 until the result: services stop and restart); last.switch_at is when the
             switch began. The hub holds its dispatch coverage alert only for the switch (health.py).
    paused   install.conf SIZEUP_AUTO_UPDATE=off (sizeup-station autoupdate off), [station]
             auto_update = false in the config, a station installed with another --ref than main
             (testing a branch: the hub runs main), or one installed from a folder (--from-dir).
    adapter  the station's private, read-only incident-source adapter (#301; the interface: #297), kept in a repo
             of its own and never on the hub. Only with its deploy key (/etc/sizeup/adapter-deploy-key) and
             [adapter] repo in the config (sudo sizeup-station adapter setup); without them nothing here changes.
             Each update (and each run while the station stays on its build) fetches [adapter] ref from GitHub over
             SSH (StrictHostKeyChecking=yes) into /opt/sizeup/adapter.git. Its wheels (and its dependencies') are
             built ONCE per commit as the sizeup user, checked (no .pth, no scripts) and kept root's in
             /opt/sizeup/adapter-wheels/<commit>-<cpXY>; root unpacks them itself (no pip, no interpreter; refused:
             .pth, site/usercustomize, .data/, anything the venv already has or another RECORD claims) into a
             hard-linked copy of the staged release, releases/<sha>-a<commit12>, and the sizeup user runs its
             self-check (it imports, has a sizeup.incident_sources entry point, its module's self_check() returns ""
             or None) with no credentials. No adapter or dependency code ever runs as root.
             An adapter problem never holds up or fails a sizeup update: the commit at the ref, else the one that
             runs (its cached wheels), else none (the paging decoder is the primary meanwhile), each failure only in
             state.json "adapter" (retried like a build, RETRY_S / MAX_STAGES, then failed until the ref moves); a
             release with it that doesn't come up is retried without it before sizeup's sha is blamed. A
             new adapter commit alone is a side-by-side rebuild of the same sha; a rollback goes back to the previous
             release, its adapter with it. Its credentials: /etc/credstore/sizeup-adapter.<NAME> (root 0600), handed to the
             station service from systemd's credstore only (ImportCredential= / LoadCredential=, sizeup/procenv.py),
             never in an environment.

    python3 autoupdate.py run | now | status | doctor | on | off | prune | rollback
    python3 autoupdate.py adapter setup | status | remove | stage RELEASE
"""

from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import time
import tomllib
import urllib.request
import zipfile
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

STABLE_S = 30.0            # the hub says the same build this long before the station asks for it
REFRESH_S = 600.0          # the want is rewritten this often while the hub answers
TURN_REFRESH_S = 20.0      # the hub's word on this station's turn (turns.py) is rewritten this often while it answers
TURN_MAX_AGE_S = 60.0      # an older one says nothing: no switch without the hub's word
TURN_WAIT_S = 3600.0       # waited this long for its turn: the run ends (its unit has 3 h), the next one goes on
TURN_LATE_S = 6 * 3600.0   # behind for this long and still waiting for its turn: "behind", which Health says
PASS_AGAIN_S, PASS_LEFT_S = 60.0, 2700.0       # a pass for the builds: asked for this often at most, with less than this left
NO_PASS_S = 3600.0         # ... this often from a hub that has none to give
WANT_MAX_AGE_S = 3600.0    # an older want (the hub out of reach): ignored
QUIET_MAX_S = 300.0        # urgent or past the ceiling: radio chatter holds it this long at most (a page or an open call: no such end)
FIX_MAX_S = 600.0          # a fix (an urgent build, the hub gone back) waits this long for a page or an open call, in all
NO_WORD_S = 120.0          # the station silent: its last word on a page or an open call stands this long
UNKNOWN_MAX_S = 3600.0     # no count of open calls from the hub (the station says for how long): waited for this long at most
QUIET_POLL_S = 5.0
SETTLE_S = 600.0           # the hub's build held still this long before the switch: a burst of deploys, one restart
SETTLE_POLL_S = 15.0       # (settling: the want file is looked at this often)
CEILING_S = 2700.0         # behind the hub this long: no more settling, no more waiting for a short STT queue
STT_FEW = ((0.0, 5), (600.0, 20), (1200.0, 60))   # (s since it settled, transcriptions waiting it switches with)
HOLD_SAVE_S = 60.0         # the wait's reason in state.json this often (and at a change of phase, 15 s apart at most)
NOTE_S = 600.0             # ... and in the journal: each reason once, then where it stands this often
RUNS = 20                  # run(): the hub moved on while this ran, again at most this often (one switch: the newest)
URGENT_LINE = re.compile(r"(?im)^station-update:[ \t]*now[ \t]*$")   # in a commit message: switch without waiting
HEALTH_S = 90.0            # /healthz with the new build within this after the switch, or back
RADIOS_S = 60.0            # how long to watch for the radios coming back (measured, not required)
STALE_ATTEMPT_S = 3 * 3600.0
KEEP_FAILED = 20
KEEP_RELEASES = 3
MAIN = "main"
SHA = re.compile(r"[0-9a-f]{7,40}")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
PORT = 8090                # [web] port when the config has none (sizeup/config.py's default)
PREFLIGHT_EXIT = 87        # install-linux.sh --stage: the release was built but its preflight failed (set only there)
RETRY_S = (300.0, 900.0, 3600.0, 3600.0)   # a stage that broke for another reason (apt lock, network, disk)
MAX_STAGES = 5             # ... is tried this often per sha, then recorded as failed
KEEP_EQUIVALENT = 10
# Changes here don't change what the station runs: the hub's build moves on, the station stays as it is
# (no restart) and counts as up to date. Conservative: anything not listed restarts. api/ is the mobile app's API spec
# (read by tests only); the example config is documentation (the station's own is deploy/station/config.station.toml).
NOT_RUNTIME = ("docs/", "tests/", ".github/", "api/", "config.example.toml",
               "deploy/hub/", "deploy/aws/", "Dockerfile", ".dockerignore",
               ".gitignore", "deploy/station/install-windows.ps1", "deploy/station/uninstall-windows.ps1")
NOT_RADIOS = ("Hub", "STT")
TR_UNIT = "sizeup-trunk-recorder.service"      # trunk-recorder's own service (#71, sizeup/radio/trunkrecd.py)
WINDOWS_STALE = "Windows scripts out of date: run install-windows.ps1"
SVC_USER = "sizeup"

# -- the incident-source adapter (#301) ---------------------------------------------------------------
ADAPTER_GROUP = "sizeup.incident_sources"   # the entry-point group adapters register in (#297: sizeup/sources)
ADAPTER_FILE = "ADAPTER.json"               # in a release built with an adapter: what its venv has
ADAPTER_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}")
ADAPTER_ENV = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
# the station's own variables (station.env, the unit): never an adapter's credential
RESERVED_ENV = {"SIZEUP_STATION_TOKEN", "SIZEUP_ACCESS_CLIENT_ID", "SIZEUP_ACCESS_CLIENT_SECRET", "SIZEUP_BUILD",
                "SIZEUP_STATE_DIR", "SIZEUP_UPDATE_DIR", "SIZEUP_STT_EXTERNAL", "SIZEUP_TRUNK_RECORDER_UNIT",
                "SIZEUP_INCIDENT_SOURCES", "SIZEUP_INCIDENT_SOURCES_PATH", "SIZEUP_INCIDENT_SOURCES_SNAPSHOT",
                "HOME", "PATH", "USER", "SHELL", "LANG"}
RESERVED_PREFIX = ("LD_", "PYTHON", "SYSTEMD_", "GIT_", "SSH_")
ADAPTER_CHECK_S = 120.0
HUB_REFUSED = "incident-source adapters run on the station only, never on the hub"
# A credential in AWS SSM (sizeup/cloud/adapterssm.py, which the adapter imports; this file never imports sizeup: the
# same names, tests/test_adapter_ssm.py checks they match): PREFIX + NAME, read with the station's key, kept here
SSM_PREFIX = "/sizeup-station/adapter/"
SSM_KEY_ID, SSM_SECRET, SSM_REGION = "SIZEUP_SSM_KEY_ID", "SIZEUP_SSM_SECRET", "SIZEUP_SSM_REGION"
SSM_NAMES = (SSM_KEY_ID, SSM_SECRET, SSM_REGION)
SSM_DEFAULT_REGION = "us-east-1"
SSM_PROVIDED = "ssm.json"     # in an adapter's state dir: {"names": [...], "at": t}, the names SSM gave at its last fetch
SSM_REMOVABLE = re.compile(r".*_PASS(?:WORD)?")   # a password: setup offers to drop the copy kept here once SSM has it
SSM_CHECKS = {SSM_REGION: (re.compile(r"[a-z]{2}(?:-gov)?-[a-z]+-\d{1,2}"), "a region such as us-east-1"),
              SSM_KEY_ID: (re.compile(r"AKIA[A-Z0-9]{16}"), "an access key id (AKIA...)"),
              SSM_SECRET: (re.compile(r"[A-Za-z0-9/+=]{16,128}"), "a secret access key (40 characters)")}
FILES = "SIZEUP-FILES"                      # in an adapter's .dist-info: what root unpacked (all an uninstall removes)
CRED_PREFIX = "sizeup-adapter."             # its credentials' names in the credstore and $CREDENTIALS_DIRECTORY
# GitHub's published SSH host key (= install-linux.sh GITHUB_HOSTKEY): the adapter's repo is on GitHub, never TOFU
GITHUB_HOSTKEY = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
# Run by the release's venv python, as the sizeup user, no credentials: the adapter imports and passes its self-check.
# The self-check contract: an adapter module MAY define a module-level self_check(), called with no arguments, no
# credentials and no network expected. It passes by returning None, "", True or an empty list/tuple; it fails by
# returning anything else (a string: the reason; a list/tuple: the reasons, joined with "; "), or by raising (only the
# exception's type is kept). Its reason is the adapter's own words: it goes to state.json "adapter" and the Health
# page only, never to the update's result line (the public deploy check, #305).
ADAPTER_CHECK = r'''
import importlib, importlib.metadata as md, json, sys
dist, role, group = sys.argv[1], sys.argv[2], sys.argv[3]
def done(ok, why="", **kw):
    print("\n" + json.dumps(dict(kw, ok=ok, why=str(why)[:300])))
    sys.exit(0 if ok else 3)
if role.strip().lower() == "hub":
    done(False, "incident-source adapters run on the station only, never on the hub")
try:
    d = md.distribution(dist)
except md.PackageNotFoundError:
    done(False, f"{dist} isn't installed")
eps = [e for e in d.entry_points if e.group == group]
if not eps:
    done(False, f"{dist} has no {group} entry point")
names = []
for e in eps:
    try:
        f = e.load()
        mod = sys.modules.get(e.module) or importlib.import_module(e.module)
    except Exception as x:
        done(False, f"{e.name}: import: {type(x).__name__}")
    if not callable(f):
        done(False, f"{e.name}: {e.value} isn't callable")
    chk = getattr(mod, "self_check", None)
    if callable(chk):
        try:
            r = chk()
        except Exception as x:
            done(False, f"{e.name}: self_check: {type(x).__name__}")
        if isinstance(r, (list, tuple)):
            r = "; ".join(str(x) for x in r if str(x).strip())        # a list of problems: empty = none
        if r not in (None, "", True):
            done(False, f"{e.name}: self_check: {str(r)[:200]}")       # (the adapter's own reason)
    names.append(e.name)
done(True, version=d.version, sources=names)
'''


PART = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
ALLOW_LOCAL = "SIZEUP_ADAPTER_ALLOW_LOCAL"     # =1: a local repository path is accepted (CI and tests only)


def adapter_repo_problem(url) -> str:
    """Why this isn't an adapter repo ("" when it is): GitHub over SSH only (git@github.com:OWNER/REPO.git or
    ssh://git@github.com/OWNER/REPO.git), or with SIZEUP_ADAPTER_ALLOW_LOCAL=1 an absolute local path (CI, tests). Every
    part starts with a letter or digit (never an option, never ..)."""
    u = str(url or "").strip()
    if re.fullmatch(rf"(?:git@github\.com:|ssh://git@github\.com/){PART}/{PART}", u):
        return ""
    if re.fullmatch(rf"(?:/{PART})+", u):
        if os.environ.get(ALLOW_LOCAL) == "1":
            return ""
        return f"a local path only with {ALLOW_LOCAL}=1 (CI, tests): git@github.com:OWNER/REPO.git"
    return "git@github.com:OWNER/REPO.git"


def repo_name(url) -> str:
    """The repo's short name (no host, no owner): what status and the hub show."""
    tail = re.split(r"[/:]", str(url or "").rstrip("/"))[-1]
    return (tail[:-4] if tail.endswith(".git") else tail)[:40] or "?"


def github_slug(url) -> str:
    """OWNER/REPO for a GitHub SSH URL ("" otherwise): for the gh command printed at setup."""
    m = re.fullmatch(rf"(?:git@github\.com:|ssh://git@github\.com/)({PART})/({PART})", str(url or "").strip())
    if not m:
        return ""
    repo = m.group(2)[:-4] if m.group(2).endswith(".git") else m.group(2)
    return f"{m.group(1)}/{repo}"


def env_problem(name: str) -> str:
    if not ADAPTER_ENV.fullmatch(name):
        return f"{name!r}: A-Z, 0-9 and _, starting with a letter"
    if name in RESERVED_ENV or name.startswith(RESERVED_PREFIX):
        return f"{name}: the station's own (pick another name)"
    return ""


def _norm_dist(name) -> str:
    return re.sub(r"[-_.]+", "-", str(name)).lower()


def _dist_of(wheel: Path) -> str:
    """A wheel's (or a .dist-info directory's) distribution name, normalized."""
    return _norm_dist(wheel.name.split("-", 1)[0])


ADAPTER_SUFFIX = re.compile(r"(?<=[0-9a-f]{7})-a[0-9a-f]{7,12}\b")


def public(text) -> str:
    """Text the hub's GET /api/station/status passes on, and so the deploy check prints into the public GitHub Actions
    log: the adapter's commit taken out of a release name (releases/<sha>-a<commit> -> <sha>+adapter). The adapter's
    reasons, repo and commit are never put in it at all (only in state.json "adapter" and last.adapter_why: the
    Access-protected Health page)."""
    return ADAPTER_SUFFIX.sub("+adapter", str(text or ""))


def release_name(sha: str, commit: str = "") -> str:
    """releases/<sha>, or releases/<sha>-a<adapter commit, 12> for one built with an adapter."""
    return f"{sha}-a{commit[:12]}" if commit else sha


def adapter_view(installed: dict | None, rec: dict | None) -> dict:
    """{state, repo, commit, text}: the adapter as status, the station page and the hub show it (no credentials, no
    URL). state: off | installed | failing | pending. installed: the running release's ADAPTER.json; rec: state.json's.
    (Whether it runs is the runner's: the station adds that, sizeup/cloud/station.py.) Set up but not in the running
    release, or a newer commit that failed: failing (the paging decoder is the primary meanwhile, #297)."""
    rec = rec if isinstance(rec, dict) else {}
    installed = installed if isinstance(installed, dict) else None
    if installed is None and not rec.get("configured"):
        return {"state": "off", "repo": "", "commit": "", "text": ""}
    name = str(rec.get("repo") or repo_name((installed or {}).get("repo")))
    failed = rec.get("failed") if isinstance(rec.get("failed"), dict) else {}
    retry = rec.get("retry") if isinstance(rec.get("retry"), dict) else {}
    remote = str(rec.get("remote") or "")
    f = failed.get(remote) if remote else None
    r = retry.get(remote) if remote else None
    why = (f"{remote[:7]} failed: {str(f.get('why') or '?')[:200]}" if isinstance(f, dict) else
           f"{remote[:7]} not built yet: {str(r.get('why') or '?')[:200]}" if isinstance(r, dict) else "")
    err = str(rec.get("error") or "")[:200]
    if installed is not None:
        c = str(installed.get("commit") or "")
        text = f"{name} {c[:7]} installed"
        if why and not remote.startswith(c or "-"):
            text += f" · {why}"
        else:
            why = ""
        if err:
            text += f" · {err}"
        return {"state": "failing" if why else "installed", "repo": name, "commit": c[:12], "text": text}
    return {"state": "failing" if rec.get("configured") else "pending", "repo": name, "commit": "",
            "text": f"{name} not installed" + (f": {why or err}" if why or err else "")}


def _console_tz():
    """The console's time zone (sizeup/tz.py, #200; this file is stdlib only, so its own copy): times in the
    update lines the hub shows are in America/New_York, not the machine's zone. No tz data: the machine's."""
    try:
        return ZoneInfo("America/New_York")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


CONSOLE_TZ = _console_tz()


def _clock(t, fmt: str = "%H:%M") -> str:
    try:
        return datetime.fromtimestamp(float(t), CONSOLE_TZ).strftime(fmt) if t else "?"
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


# -- builds ------------------------------------------------------------------------------------------

def norm(build) -> str:
    """A git sha (7 to 40 hex digits), lower case; "" for anything else (empty, "dev", None)."""
    b = str(build or "").strip().lower()
    return b if SHA.fullmatch(b) else ""


def same_build(a, b) -> bool:
    """The same commit: one sha is a prefix of the other (a short sha against the hub's full one)."""
    a, b = norm(a), norm(b)
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def short(build) -> str:
    return norm(build)[:7] or "?"


def failed_entry(failed: dict | None, sha: str) -> dict | None:
    for k, v in (failed.items() if isinstance(failed, dict) else ()):
        if same_build(k, sha):
            return v if isinstance(v, dict) else {"why": str(v)}
    return None


def runtime_changes(changed: list[str]) -> list[str]:
    """The changed paths the station runs ([] = docs, tests, CI, the hub's own files: no restart)."""
    return [f for f in changed if not f.startswith(NOT_RUNTIME)
            and not (f.endswith(".md") and not f.startswith(("sizeup/", "data/")))]


def equivalent_to(upd: dict | None, want: str, current: str) -> bool:
    """want differs from current only in what the station doesn't run (recorded by the updater)."""
    eq = (upd or {}).get("equivalent") if isinstance((upd or {}).get("equivalent"), dict) else {}
    return any(same_build(k, want) and same_build(v, current) for k, v in eq.items())


def failed_for(failed: dict | None, upd: dict | None, want: str) -> dict | None:
    """want failed before, or runs the same code as a build that did (equivalent: only docs etc.
    differ): a manual rollback from A holds while the hub sits on a docs-only descendant of A."""
    f = failed_entry(failed, want)
    if f is not None:
        return f
    eq = (upd or {}).get("equivalent") if isinstance((upd or {}).get("equivalent"), dict) else {}
    for k, v in eq.items():
        if same_build(k, want) and (f := failed_entry(failed, v)) is not None:
            return dict(f, why=f"the same code as {short(v)}, which failed: {f.get('why') or '?'}")
    return None


def plan(want: str, current: str, paused: str, failed: dict | None, upd: dict | None = None) -> tuple[str, str]:
    """What to do about the hub's build: (action, why). Actions: "none" (the hub's build isn't
    known), "current", "paused", "failed-before", "update"."""
    if not norm(want):
        return "none", "the hub's build isn't known"
    if same_build(want, current):
        return "current", f"on the hub's build {short(want)}"
    if equivalent_to(upd, want, current):
        return "current", f"on {short(current)}: the hub's {short(want)} changes nothing it runs"
    if paused:
        return "paused", paused
    f = failed_for(failed, upd, want)
    if f is not None:
        return "failed-before", f"{short(want)} failed before ({f.get('why') or '?'}): waiting for the hub to move on"
    return "update", f"{short(current)} -> {short(want)}"


def _mins(s: float) -> str:
    s = max(0.0, float(s))
    return f"{s:.0f} s" if s < 90 else f"{s / 60:.0f} min"


def hold_of(upd: dict | None) -> dict:
    """What the station says a restart would cut off now (its GET /api/station-mode "update"): {hard: [what never to
    switch during], stt: transcriptions waiting, text}. A station that says only "busy" (before "hold"): all of it holds,
    as it always did. Nothing (it doesn't answer): quiet."""
    upd = upd if isinstance(upd, dict) else {}
    busy = str(upd.get("busy") or "")[:300]
    h = upd.get("hold")
    if not isinstance(h, dict):
        return {"hard": [busy] if busy else [], "stt": 0, "text": busy}
    n, calls = h.get("stt"), h.get("calls")
    out = {"hard": [str(x)[:120] for x in (h.get("hard") or []) if x][:10],
           "stt": int(n) if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0 else 0, "text": busy}
    if isinstance(calls, int) and not isinstance(calls, bool):       # (none: the station doesn't know)
        out["calls"] = max(0, calls)
    unknown = h.get("calls_unknown_s")
    if isinstance(unknown, (int, float)) and not isinstance(unknown, bool):
        out["calls_unknown_s"] = max(0, unknown)
    if isinstance(h.get("stuck"), list) and h["stuck"]:
        out["stuck"] = [str(x)[:120] for x in h["stuck"]][:10]
    return out


def moment(now: float, seen: float, behind: float, hold: dict, urgent_at: float | None = None, *,
           settle_s: float = SETTLE_S, ceiling_s: float = CEILING_S, quiet_max_s: float = QUIET_MAX_S,
           few: tuple = STT_FEW, asked_at: float | None = None, fix_at: float | None = None,
           traffic_at: float | None = None, fix_max_s: float = FIX_MAX_S) -> tuple[str, str]:
    """Switch now? ("", why it goes) or (phase, why it waits): "settle" (the hub's build, seen at `seen`, hasn't held
    still settle_s), "call" (hold["calls"]: a call of ours is open; or, for UNKNOWN_MAX_S, the hub hasn't said), "busy"
    (hold["hard"]: a page, a dispatch, a carrier, someone talking), "stt" (more transcriptions waiting than STT_FEW
    allows yet). behind: since when the station has been behind the hub; past ceiling_s neither settling nor the queue
    holds it. urgent_at: since when it is urgent (no settling, no queue). Past the ceiling or urgent, radio traffic
    alone holds it quiet_max_s from when that traffic began (traffic_at); a page and an open call are not overruled that
    way. fix_at: since when a fix waits (an urgent build, the hub gone back): after fix_max_s no call holds it, and a
    page quiet_max_s more. asked_at: since when a person asked for now: no call holds it, a page or carrier quiet_max_s."""
    hard = [h for h in hold.get("hard") or [] if h]
    stt = int(hold.get("stt") or 0)
    late = now - behind >= ceiling_s
    if urgent_at is None and not late and now - seen < settle_s:
        return "settle", f"the hub's build is {_mins(now - seen)} old: switching once it has held still {_mins(settle_s)}"
    if asked_at is None:
        page = any(h.startswith("page on ") for h in hard)
        if fix_at is not None and now - fix_at >= fix_max_s:
            if page and now - fix_at < fix_max_s + quiet_max_s:
                return "busy", ", ".join(hard)
            return "", f"a fix has waited {_mins(now - fix_at)}: switching" + (f" with {', '.join(hard)}" if hard else "")
        if hold.get("calls"):
            return "call", "an open call of ours"
        unknown = hold.get("calls_unknown_s")
        if "calls" not in hold and unknown is not None and unknown < UNKNOWN_MAX_S:
            return "call", "no word from the hub on open calls"
        if page:
            return "busy", ", ".join(hard)
    if hard:
        since = asked_at if asked_at is not None else None
        if since is None and (urgent_at is not None or late):
            since = now if traffic_at is None else traffic_at
        if since is None or now - since < quiet_max_s:
            return "busy", ", ".join(hard)
        what = "asked for now" if asked_at is not None else "only radio traffic"
        return "", f"still {', '.join(hard)} after {_mins(now - since)}, {what}: switching anyway"
    waiting = f", {stt} transcription(s) waiting" if stt else ""
    if urgent_at is not None:
        return "", f"urgent{waiting}"
    if late:
        return "", f"{_mins(now - behind)} behind the hub (the most it waits: {_mins(ceiling_s)}){waiting}"
    after = now - (seen + settle_s)
    allowed = max((n for at, n in few if after >= at), default=0)
    if stt > allowed:
        return "stt", f"{stt} transcription(s) waiting: switching at {allowed} or fewer"
    return "", f"a quiet moment{waiting}"


def paused_reason(s: dict) -> str:
    """Why auto-update is off for these settings, "" when it is on."""
    if s.get("source", "git") != "git":
        return "installed from a folder (--from-dir), not from git"
    if s.get("switch", "on") == "off":
        return "auto-update is off (sizeup-station autoupdate on)"
    if s.get("config") is False:
        return "auto-update is off in /etc/sizeup/config.toml ([station] auto_update = false)"
    if s.get("ref", MAIN) != MAIN:
        return f"this station runs --ref {s.get('ref')}, not {MAIN} (sizeup-station update --ref {MAIN} to follow the hub again)"
    return ""


def describe(build: str, hub: str, upd: dict | None, now: float | None = None) -> dict:
    """{state, text}: this station's version against the hub's, for the station's Hub row and the
    hub's Station row. state: ok | deferred (staged, the switch waiting for its moment, bounded) | updating | failed |
    paused | behind | unknown."""
    upd = upd if isinstance(upd, dict) else {}
    now = time.time() if now is None else now
    win = f" · {upd['windows']}" if upd.get("windows") else ""
    if not norm(hub):
        return {"state": "unknown", "text": f"version {short(build)} (the hub's build isn't known: not updating){win}"}
    if same_build(build, hub):
        return {"state": "ok", "text": f"up to date ({short(build)}){win}"}
    if equivalent_to(upd, hub, build):
        return {"state": "ok", "text": f"up to date: {short(hub)} (no runtime change since {short(build)}){win}"}
    hold = upd.get("hold") if isinstance(upd.get("hold"), dict) else {}
    until = float(hold.get("until") or 0) if isinstance(hold.get("until"), (int, float)) else 0.0
    if upd.get("state") == "deferred" and same_build(upd.get("to"), hub) and now < until + 120:
        # built and checked, the switch waits for its moment (moment()): bounded, so not "behind"
        why = str(hold.get("why") or "").split("; stuck")[0][:100]      # (a stuck page: not for the public log)
        if hold.get("phase") == "turn":
            behind = hold.get("behind")
            long = isinstance(behind, (int, float)) and now - behind >= TURN_LATE_S
            return {"state": "behind" if long else "deferred", "text": f"updating {short(build)} -> {short(hub)}: ready, one station at a time"
                                                 + (f" ({why})" if why else "") + win}
        # (the deploy check prints this into a public log: never what it waits for. Health and status say: waiting_text)
        by = "" if hold.get("phase") == "call" else f", switching by {_clock(until)}"
        return {"state": "deferred", "text": f"updating {short(build)} -> {short(hub)}: staged{by} "
                                             f"(waiting for a quiet moment){win}"}
    if (upd.get("state") in ("waiting", "updating") and same_build(upd.get("to"), hub)
            and now - (float(upd["since"]) if isinstance(upd.get("since"), (int, float)) else 0.0) < STALE_ATTEMPT_S):
        wait = " (waiting for a quiet moment)" if upd.get("state") == "waiting" else ""
        return {"state": "updating", "text": f"updating {short(build)} -> {short(hub)}{wait}{win}"}
    f = failed_for(upd.get("failed"), upd, hub)
    if f is not None:
        return {"state": "failed", "text": f"update to {short(hub)} failed ({f.get('why') or '?'}): "
                                           f"staying on {short(build)} until the hub moves on{win}"}
    r = (upd.get("retry") or {}) if isinstance(upd.get("retry"), dict) else {}
    rt = next((v for k, v in r.items() if same_build(k, hub) and isinstance(v, dict)), None)
    if rt is not None:
        at = _clock(rt.get("next_at") or now)
        return {"state": "updating", "text": f"update to {short(hub)} not built yet (try {rt.get('n', '?')} of "
                                             f"{MAX_STAGES}: {rt.get('why') or '?'}); again after {at}{win}"}
    if upd.get("paused"):
        return {"state": "paused", "text": f"on {short(build)}, the hub runs {short(hub)}: {upd['paused']}{win}"}
    return {"state": "behind", "text": f"on {short(build)}, the hub runs {short(hub)}{win}"}


def waiting_text(upd: dict | None) -> str:
    """What a staged update waits for and since when, for Health and `autoupdate status` only ("" = not waiting)."""
    upd = upd if isinstance(upd, dict) else {}
    h = upd.get("hold") if isinstance(upd.get("hold"), dict) else {}
    if upd.get("state") != "deferred" or not h.get("why"):
        return ""
    return f"waiting since {_clock(h.get('since'), '%a %H:%M')}: {str(h['why'])[:200]}"


def quiet_words(how: dict) -> str:
    """What the switch waited for and why it went: the station's log only, never the result line."""
    return ((f"{how['held']}; " if how.get("held") else "") + f"went: {how['why']}"
            + (f"; at the switch: {how['busy']}" if how.get("busy") else ""))


def read_state(path: Path | str) -> dict:
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _newest_failed(failed: dict, n: int) -> dict:
    def at(kv) -> float:
        v = kv[1]
        return -float(v.get("at") or 0) if isinstance(v, dict) else 0.0
    return dict(sorted(failed.items(), key=at)[:n])


# -- the station process's side ----------------------------------------------------------------------

def builds_pass() -> bool:
    """A NixOS station (station.nix), whose builds lie in a private storage."""
    return os.environ.get("SIZEUP_BUILDS_PASS") == "1"


class Watch:
    """In the sizeup process (StationLink): the hub's build from each answer -> the want file the
    root updater acts on. Never runs git, never restarts anything."""

    def __init__(self, own: str | None = None, run_dir: str | None = None,
                 state_path: str = "/var/lib/sizeup-update/state.json", clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print, release: str | Path | None = None):
        self.own = norm(os.environ.get("SIZEUP_BUILD", "") if own is None else own)
        # the release this process runs (rel/sizeup/cloud/autoupdate.py): its ADAPTER.json, if it has an adapter
        self.release = Path(release) if release is not None else Path(__file__).resolve().parents[2]
        self._installed: dict | None = None
        d = os.environ.get("SIZEUP_UPDATE_DIR", "") if run_dir is None else run_dir
        self.want = Path(d) / "update-wanted" if d else None
        self.state_path = Path(state_path)
        self.clock, self.log = clock, log
        self.hub_build = ""            # the hub's build, once it held still for STABLE_S
        self._cand: str | None = None
        self._since = 0.0
        self._written: str | None = None
        self._at = 0.0
        self._read: tuple[float, dict] = (-1.0, {})
        self._turn: tuple[str, float] = ("", 0.0)
        self._pass_asked = self._pass_until = -1e18

    def turn(self, word) -> None:
        """One answer from the hub: its word on this station's turn to switch (turns.py; None: a hub that gives none)."""
        if self.want is None or not self.want.parent.is_dir():
            return
        d = word if isinstance(word, dict) and word.get("on") else {"on": False}
        left = d.get("left")
        text = json.dumps({"on": bool(d["on"]), "for": norm(d.get("for")), "why": public(str(d.get("why") or ""))[:200],
                           "until": round(self.clock() + left) if isinstance(left, (int, float)) else 0})
        now, (was, at) = self.clock(), self._turn
        if text == was and now - at < TURN_REFRESH_S:
            return
        file = self.want.with_name("update-turn")
        tmp = file.with_name(".update-turn.new")
        try:
            tmp.write_text(text + "\n")
            os.replace(tmp, file)
            self._turn = (text, now)
        except OSError as e:
            if self._turn[0]:
                self.log(f"auto-update: can't write {file}: {e}")
            self._turn = ("", 0.0)

    def hub(self, build) -> None:
        """One answer from the hub: its build (None / "" = it didn't say)."""
        b, now = norm(build), self.clock()
        if b != self._cand:
            self._cand, self._since = b, now
        if now - self._since < STABLE_S:
            return
        if b != self.hub_build:
            self.hub_build = b
            if b and self.own and not same_build(b, self.own):
                self.log(f"auto-update: the hub runs {short(b)}, this station {short(self.own)}")
        if self.want is None or not self.want.parent.is_dir():
            return
        try:
            if not b:
                if self._written != "":
                    self.want.unlink(missing_ok=True)
                    self._written = ""
                return
            if b != self._written or now - self._at >= REFRESH_S:
                self.want.write_text(b + "\n")      # (closed after the write: sizeup-update.path fires)
                self._written, self._at = b, now
        except OSError as e:
            if self._written is not None:
                self.log(f"auto-update: can't write {self.want}: {e}")
            self._written = None

    def behind(self) -> bool:
        """The hub runs another build, one with something in it for this station."""
        return bool(self.hub_build and self.own and not same_build(self.hub_build, self.own)
                    and not equivalent_to(self.state(), self.hub_build, self.own))

    def pass_wanted(self) -> bool:
        """On NixOS the builds lie in a private storage ($SIZEUP_BUILDS_PASS): time to ask the hub for a pass?"""
        now = self.clock()
        if self.want is None or not builds_pass() or now - self._pass_asked < PASS_AGAIN_S \
                or self._pass_until - now > PASS_LEFT_S or not self.behind():
            return False
        self._pass_asked = now
        return True

    def no_pass(self) -> None:
        self._pass_asked = self.clock() + NO_PASS_S - PASS_AGAIN_S

    def keep_pass(self, d) -> None:
        """The hub's answer, for the updater (root) alone to read; then it looks again."""
        try:
            text = json.dumps({k: str(d[k]) for k in ("key", "secret", "token")} | {"until": float(d["until"])})
            file = self.want.with_name("builds-pass")
            tmp = file.with_name(".builds-pass.new")
            tmp.unlink(missing_ok=True)
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                f.write(text)
            os.replace(tmp, file)
        except (OSError, KeyError, TypeError, ValueError) as e:
            self.log(f"auto-update: no pass for the builds kept: {type(e).__name__}")
            return
        self._pass_until, self._at = float(d["until"]), 0.0           # (the want file written again: sizeup-update.path)

    def state(self) -> dict:
        """The updater's state.json, as the station reports it (the last few failures only)."""
        try:
            mtime = self.state_path.stat().st_mtime
        except OSError:
            mtime = 0.0
        if mtime != self._read[0]:
            self._read = (mtime, read_state(self.state_path) if mtime else {})
        st = self._read[1]
        out = {k: st[k] for k in ("state", "phase", "since", "to", "from", "paused", "windows", "last", "equivalent",
                                  "retry", "hold") if k in st}
        for k in ("last", "equivalent", "retry", "hold"):     # (one shape, whatever an older run wrote: as report())
            if k in out and not isinstance(out[k], dict):
                out[k] = {}
        for k in ("state", "phase", "to", "from"):
            if k in out and not isinstance(out[k], str):
                del out[k]
        if "since" in out and not (isinstance(out["since"], (int, float)) and not isinstance(out["since"], bool)):
            del out["since"]
        out["failed"] = _newest_failed(st.get("failed") if isinstance(st.get("failed"), dict) else {}, 5)
        return out

    def adapter(self) -> dict:
        """The incident-source adapter this release runs, and what the updater last saw (adapter_view: no URL, no
        credentials)."""
        if self._installed is None:          # (a release never changes under a running process: read once)
            # (NixOS: it lies beside the system, deploy/station/nixos/update.py; start-station says where)
            self._installed = read_state(os.environ.get("SIZEUP_ADAPTER_FILE") or self.release / ADAPTER_FILE)
        self.state()
        return adapter_view(self._installed or None, self._read[1].get("adapter"))

    def status(self) -> dict:
        """{build, hub, update, state, text, adapter}: in the station's status to the hub, and its Hub row."""
        upd = self.state()
        return dict({"build": self.own, "hub": self.hub_build, "update": upd, "adapter": self.adapter()},
                    **describe(self.own, self.hub_build, upd, self.clock()))


# -- the updater (root) --------------------------------------------------------------------------------

class StepError(RuntimeError):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code             # PREFLIGHT_EXIT: built, but the preflight failed (not worth retrying)


@dataclass
class Paths:
    opt: Path = Path("/opt/sizeup")
    want: Path = Path("/run/sizeup/update-wanted")
    work: Path = Path("/run/sizeup-update")                    # the extracted installer, the lock
    state: Path = Path("/var/lib/sizeup-update/state.json")
    log: Path = Path("/var/log/sizeup-update.log")
    install_conf: Path = Path("/etc/sizeup/install.conf")
    config: Path = Path("/etc/sizeup/config.toml")
    deploy_key: Path = Path("/etc/sizeup/deploy_key")
    known_hosts: Path = Path("/etc/sizeup/known_hosts")
    windows: Path = Path("/mnt/c/ProgramData/sizeup")
    systemd: Path = Path("/etc/systemd/system")
    adapter_key: Path = Path("/etc/sizeup/adapter-deploy-key")          # the adapter repo's read-only deploy key
    adapter_pending: Path = Path("/etc/sizeup/adapter-pending.json")    # setup's [adapter], until the config has it
    env: Path = Path("/etc/sizeup/station.env")
    marks: Path = Path("/etc/sizeup/config-updates")
    credentials: Path = Path("/etc/credstore")                       # the adapter's: sizeup-adapter.<NAME>, root 0600
    sources_state: Path = Path("/var/lib/sizeup/sources")            # each adapter's state dir (its ssm.json)
    dropin: Path = Path("/etc/systemd/system/sizeup-station.service.d/adapter-credentials.conf")

    @property
    def now_mark(self) -> Path:
        """sizeup-station autoupdate now: the update waiting for its moment goes now (root's runtime dir)."""
        return self.work / "now"

    @property
    def adapter_wheels(self) -> Path:
        return self.opt / "adapter-wheels"

    @property
    def adapter_repo(self) -> Path:
        return self.opt / "adapter.git"

    @property
    def repo(self) -> Path:
        return self.opt / "repo.git"

    @property
    def releases(self) -> Path:
        return self.opt / "releases"

    @property
    def current(self) -> Path:
        return self.opt / "current"

    @property
    def builds(self) -> Path:
        return self.opt / "builds"


def read_kv(path: Path) -> dict:
    """install.conf: KEY=value lines (written by install-linux.sh), read without sourcing."""
    out = {}
    try:
        for line in path.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and re.fullmatch(r"[A-Z_]+", k.strip()):
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def set_kv(path: Path, key: str, value: str) -> None:
    lines, done = [], False
    try:
        lines = path.read_text().splitlines()
    except OSError:
        pass
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip() == key:
            lines[i], done = f"{key}={value}", True
    if not done:
        lines.append(f"{key}={value}")
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.chmod(0o644)
    tmp.replace(path)


def same_text(a: Path, b: Path) -> bool:
    """The same script, line endings aside (a copy made on Windows may have CRLF)."""
    try:
        return a.read_bytes().replace(b"\r\n", b"\n") == b.read_bytes().replace(b"\r\n", b"\n")
    except OSError:
        return False


def prune_plan(releases: list[str], history: list[str], current: str, keep: int = KEEP_RELEASES) -> list[str]:
    """The releases to remove: all but the current one and the most recently switched-to others,
    keep in all (the newest first in history; a release never switched to counts as oldest)."""
    kept: list[str] = []
    for name in [current, *reversed(history)]:
        if name and name in releases and name not in kept:
            kept.append(name)
        if len(kept) >= keep:
            break
    return [r for r in releases if r not in kept]


class Updater:
    def __init__(self, paths: Paths | None = None, *, quiet_max_s: float = QUIET_MAX_S, health_s: float = HEALTH_S,
                 radios_s: float = RADIOS_S, settle_s: float = SETTLE_S, ceiling_s: float = CEILING_S,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, out: Callable[[str], None] | None = None):
        self.p = paths or Paths()
        self.quiet_max_s, self.health_s, self.radios_s = quiet_max_s, health_s, radios_s
        self.settle_s, self.ceiling_s = settle_s, ceiling_s
        self.clock, self.sleep = clock, sleep
        self.out = out or (lambda line: print(line, flush=True))
        self._settings: dict | None = None
        self._line = ""                 # the last result() line: saved with "last" (the hub's deploy check prints it
        #                                 into the PUBLIC GitHub Actions log: never the adapter's reason, repo or commit)

    # -- the outside world (tests replace these) ---------------------------------------------------------

    def git(self, *args: str, check: bool = True, timeout: float = 600) -> str:
        """git in /opt/sizeup/repo.git, as root (root's clone; over SSH, root's copy of the deploy key; over HTTPS
        no key, and it never prompts). A run past timeout (or
        one that can't start) is a StepError like any failure ("" with check=False): never an exception that would
        leave a run half-way (the network down while an update waits)."""
        ssh = (f"ssh -i {self.p.deploy_key} -o IdentitiesOnly=yes -o UserKnownHostsFile={self.p.known_hosts} "
               "-o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=15")
        try:
            r = subprocess.run(["git", "--no-replace-objects", f"--git-dir={self.p.repo}", *args], capture_output=True,
                               text=True, timeout=timeout,
                               env=dict(os.environ, GIT_SSH_COMMAND=ssh, GIT_TERMINAL_PROMPT="0"))
        except subprocess.TimeoutExpired:
            if check:
                raise StepError(f"git {args[0]}: timed out after {timeout:g} s") from None
            return ""
        except OSError as e:
            if check:
                raise StepError(f"git {args[0]}: {e}") from None
            return ""
        if check and r.returncode != 0:
            lines = (r.stderr or r.stdout).strip().splitlines()
            raise StepError(f"git {args[0]}: {lines[-1] if lines else 'failed'}")
        return r.stdout.strip() if r.returncode == 0 else ""

    def installer(self, args: list[str], script: Path) -> None:
        """bash SCRIPT ARGS, its output passed through (the journal); StepError with its last
        FAILED / WARNING lines when it fails."""
        tail: deque[str] = deque(maxlen=40)
        # (this run holds the update lock: the installer must not take it again)
        proc = subprocess.Popen(["bash", str(script), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", env=dict(os.environ, SIZEUP_UPDATE_LOCKED="1"))
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\n")
            tail.append(line)
            self.out(line)
        if proc.wait() != 0:
            said = [ln.split("  ", 1)[-1] for ln in tail if "FAILED" in ln or "WARNING" in ln]
            raise StepError("; ".join(said[-3:]) or f"{script.name} {args[0]} failed (exit {proc.returncode})",
                            proc.returncode)

    def stage(self, sha: str) -> None:
        """That commit's own installer builds and preflights releases/<sha> (nothing switches)."""
        self.p.work.mkdir(parents=True, exist_ok=True)
        script = self.p.work / "install-linux.sh"
        script.write_text(self.git("show", f"{sha}:deploy/station/install-linux.sh") + "\n")
        script.chmod(0o700)
        self.installer(["--stage", sha], script)

    def systemctl(self, *args: str) -> bool:
        try:
            r = subprocess.run(["systemctl", *args], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as e:
            self.note(f"auto-update: systemctl {' '.join(args)}: {type(e).__name__}: {e}")
            return False
        if r.returncode != 0:
            self.note(f"auto-update: systemctl {' '.join(args)}: {(r.stderr or r.stdout).strip()[-200:]}")
        return r.returncode == 0

    def before_switch(self, name: str) -> None:
        """A release from before #71 runs trunk-recorder inside sizeup-station, and its installer doesn't know the
        service: stop, disable and remove it before that release's sizeup starts (the service holds the dongle's claim,
        and that sizeup would leave Fire/EMS 15 Off rather than fight for it). Switching forward again installs it."""
        unit = self.p.systemd / TR_UNIT
        rel = self.p.releases / name
        if not unit.exists() or not rel.is_dir() or (rel / "deploy" / "station" / "systemd" / TR_UNIT).is_file():
            return
        b = self.build_of(name)
        self.note(f"auto-update: release {short(b) if norm(b) else name} runs trunk-recorder inside sizeup-station: "
                  f"{TR_UNIT} stopped and removed")
        self.systemctl("disable", "--now", TR_UNIT)
        try:
            unit.unlink()
        except OSError as e:
            self.note(f"auto-update: {unit} not removed: {e}")
        self.systemctl("daemon-reload")

    def activate(self, name: str, leaving: str = "") -> None:
        """install-linux.sh --activate NAME: links swapped, one restart. The release's own installer;
        one from before side-by-side releases has none that can, so the one we leave does it."""
        self.before_switch(name)
        for cand in (name, leaving, *reversed(self.history())):
            script = self.p.releases / cand / "deploy/station/install-linux.sh" if cand else None
            if script is not None and script.is_file() and "--activate)" in script.read_text(errors="replace"):
                self.installer(["--activate", name], script)
                return
        raise StepError(f"no installer that can switch to {name}")

    def _get(self, path: str, timeout: float = 5.0) -> dict | None:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.settings()['port']}{path}", timeout=timeout) as r:
                d = json.loads(r.read(16 * 1024 * 1024) or b"{}")      # (the sizeup process answers: bounded)
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def hold(self) -> dict:
        """What the station is in the middle of (hold_of(): {hard, stt, text}; quiet when it doesn't answer)."""
        d = self._get("/api/station-mode")
        if d is None:
            return dict(hold_of({}), silent=True)
        return hold_of(d.get("update") if isinstance(d.get("update"), dict) else {})

    def asked_now(self) -> str:
        """sizeup-station autoupdate now (looked at each poll)."""
        return "asked for now (sizeup-station autoupdate now)" if self.p.now_mark.exists() else ""

    def urgent(self, build: str, sha: str) -> str:
        """Why this update may not wait ("" = it may): a commit since the running build (or sha itself, when that
        isn't known) says "Station-Update: now" on a line of its own (looked at once per update), or asked_now()."""
        rng = f"{build}..{sha}" if FULL_SHA.fullmatch(build or "") and self.is_ancestor(build, sha) else sha
        args = ("log", "--format=%H%n%B%x00", rng) if ".." in rng else ("log", "-1", "--format=%H%n%B%x00", rng)
        for msg in self.git(*args, check=False).split("\0"):
            head, _, body = msg.strip().partition("\n")
            if URGENT_LINE.search(body):
                return f"urgent build (Station-Update: now in {short(head)})"
        return self.asked_now()

    def radios_ok(self) -> set[str] | None:
        """The radio rows that are "ok" right now (None: the station doesn't answer)."""
        d = self._get("/api/state", timeout=10.0)
        if d is None:
            return None
        return {str(r.get("label")) for r in d.get("radios") or [] if isinstance(r, dict) and r.get("state") == "ok"
                and r.get("label") not in NOT_RADIOS and "voice" not in str(r.get("label")).lower()}

    def healthy(self, sha: str) -> str:
        """"" once /healthz answers with this build; else why not, after health_s."""
        t0, said = self.clock(), ""
        while self.clock() - t0 < self.health_s:
            h = self._get("/healthz", timeout=3.0)
            if h is not None:
                if same_build(h.get("build"), sha):
                    return ""
                said = str(h.get("build") or "none")
            self.sleep(1.0)
        if said:
            return f"/healthz said build {short(said)}, not {short(sha)}, for {self.health_s:g} s"
        return f"/healthz didn't answer within {self.health_s:g} s of the switch"

    def radios_back(self, before: set[str] | None, t0: float) -> float | None:
        """Seconds from t0 until every radio that was ok before the switch is ok again (None: not
        within radios_s, or nothing to watch)."""
        if not before:
            return None
        while self.clock() - t0 < self.radios_s:
            now = self.radios_ok()
            if now is not None and before <= now:
                return self.clock() - t0
            self.sleep(1.0)
        return None

    def is_wsl(self) -> bool:
        try:
            return bool(re.search("microsoft|wsl", Path("/proc/sys/kernel/osrelease").read_text(), re.I))
        except OSError:
            return False

    # -- settings, releases and state -----------------------------------------------------------------------

    def settings(self) -> dict:
        if self._settings is None:
            kv = read_kv(self.p.install_conf)
            try:
                cfg = tomllib.loads(self.p.config.read_text())
            except (OSError, tomllib.TOMLDecodeError):
                cfg = {}
            station, web = cfg.get("station") or {}, cfg.get("web") or {}
            cloud, adapter = cfg.get("cloud") or {}, cfg.get("adapter") or {}
            self._settings = {"ref": kv.get("SIZEUP_REF", MAIN), "source": kv.get("SIZEUP_SOURCE", "git"),
                              "switch": kv.get("SIZEUP_AUTO_UPDATE", "on"),
                              "config": station.get("auto_update", True) if isinstance(station, dict) else True,
                              "port": int(web.get("port", PORT)) if isinstance(web, dict) else PORT,
                              "role": str(cloud.get("role") or "") if isinstance(cloud, dict) else "",
                              "adapter": adapter if isinstance(adapter, dict) else {}}
        return self._settings

    # -- the incident-source adapter (#301) ----------------------------------------------------------------------

    def adapter(self) -> dict:
        """The adapter this station is set up for: {repo, ref, env, why}; {} = none (no key and no repo: nothing
        changes). why: set up, but not usable ("" = go). setup's values (adapter-pending.json) until the config has
        them (configupdate.py: [adapter] waits while a rollback would go to a release that can't read it)."""
        s = self.settings()
        a = read_state(self.p.adapter_pending) or s["adapter"]
        repo, ref = str(a.get("repo") or "").strip(), str(a.get("ref") or MAIN).strip()
        env = [str(x) for x in a.get("env") or [] if isinstance(x, str)] if isinstance(a.get("env"), list) else []
        key = os.path.isfile(self.p.adapter_key)          # (never raises: a user who can't look sees none)
        if not key and not repo:
            return {}
        out = {"repo": repo, "ref": ref, "env": env, "why": ""}
        if str(s.get("role") or "").strip().lower() == "hub":
            out["why"] = HUB_REFUSED
        elif not key:
            out["why"] = f"no deploy key ({self.p.adapter_key}): sudo sizeup-station adapter setup"
        elif not repo:
            out["why"] = "no [adapter] repo: sudo sizeup-station adapter setup"
        elif adapter_repo_problem(repo):
            out["why"] = f"[adapter] repo: {adapter_repo_problem(repo)}"
        elif not ADAPTER_REF.fullmatch(ref):
            out["why"] = "[adapter] ref: a branch or tag name"
        return out

    def key_open(self) -> str:
        """Why the adapter's deploy key is readable by others ("" when it is root's alone, or not there)."""
        try:
            st = self.p.adapter_key.stat()
        except OSError:
            return ""
        if st.st_mode & 0o077 or (os.geteuid() == 0 and st.st_uid != 0):
            return f"{self.p.adapter_key} is {stat.filemode(st.st_mode)} uid {st.st_uid} (want root 600)"
        return ""

    def adapter_ssh(self) -> str:
        """GitHub only, its host key pinned in known_hosts (install-linux.sh): never a host seen for the first time."""
        return (f"ssh -i {self.p.adapter_key} -o IdentitiesOnly=yes -o UserKnownHostsFile={self.p.known_hosts} "
                "-o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=20")

    def adapter_git(self, *args: str, check: bool = True, timeout: float = 300) -> str:
        """git in /opt/sizeup/adapter.git, as root, over SSH with the adapter's own deploy key."""
        r = subprocess.run(["git", "--no-replace-objects", f"--git-dir={self.p.adapter_repo}", *args], capture_output=True,
                           text=True, timeout=timeout, env=dict(os.environ, GIT_SSH_COMMAND=self.adapter_ssh(),
                                                                GIT_TERMINAL_PROMPT="0"))
        if check and r.returncode != 0:
            lines = (r.stderr or r.stdout).strip().splitlines()
            raise StepError(f"adapter git {args[0]}: {lines[-1][:200] if lines else 'failed'}")
        return r.stdout.strip() if r.returncode == 0 else ""

    def fetch_adapter(self, ad: dict) -> str:
        """The commit [adapter] ref names on its repo now (fetched into /opt/sizeup/adapter.git). StepError if not."""
        if not (self.p.adapter_repo / "HEAD").is_file():
            self.p.adapter_repo.mkdir(parents=True, exist_ok=True)
            self.adapter_git("init", "-q", "--bare")
        try:
            self.adapter_git("fetch", "-q", "--force", "--no-tags", "--", ad["repo"], f"+{ad['ref']}:refs/sizeup/adapter")
        except subprocess.TimeoutExpired:
            raise StepError("adapter git fetch: timed out") from None
        sha = self.adapter_git("rev-parse", "--verify", "--quiet", "refs/sizeup/adapter^{commit}", check=False)
        if not FULL_SHA.fullmatch(sha):
            raise StepError(f"adapter: no commit at {ad['ref']}")
        return sha

    def adapter_reach(self, ad: dict) -> str:
        """"" when the adapter's repo answers with its key (git ls-remote), else what it said."""
        if not ad or ad.get("why"):
            return (ad or {}).get("why") or "not set up"
        try:
            r = subprocess.run(["git", "ls-remote", "--", ad["repo"], ad["ref"]], capture_output=True, text=True,
                               timeout=60, env=dict(os.environ, GIT_SSH_COMMAND=self.adapter_ssh(), GIT_TERMINAL_PROMPT="0"))
        except (OSError, subprocess.SubprocessError) as e:
            return type(e).__name__
        if r.returncode != 0:
            lines = [ln for ln in r.stderr.strip().splitlines() if ln.strip()]
            return lines[-1][:200] if lines else f"git ls-remote: exit {r.returncode}"
        return "" if r.stdout.strip() else f"no {ad['ref']} on the repo"

    def release_adapter(self, name: str) -> dict | None:
        """What release NAME has installed (its ADAPTER.json), None when it has no adapter."""
        d = read_state(self.p.releases / name / ADAPTER_FILE) if name else {}
        return d if d.get("commit") else None

    def adapter_rec(self, st: dict) -> dict:
        rec = st.get("adapter")
        if not isinstance(rec, dict):
            rec = st["adapter"] = {}
        for k in ("failed", "retry"):
            if not isinstance(rec.get(k), dict):
                rec[k] = {}
        return rec

    def adapter_blocked(self, st: dict, commit: str) -> bool:
        """That adapter commit failed, or broke for another reason and its next try hasn't come yet."""
        rec = self.adapter_rec(st)
        r = rec["retry"].get(commit)
        return commit in rec["failed"] or (isinstance(r, dict) and self.clock() < float(r.get("next_at") or 0))

    def adapter_attempt(self, st: dict, commit: str) -> int:
        """Count a build of that adapter commit before it starts: the n-th try."""
        rec = self.adapter_rec(st)
        r = rec["retry"].get(commit) if isinstance(rec["retry"].get(commit), dict) else {}
        n = int(r.get("n") or 0) + 1
        rec["retry"] = dict(list(rec["retry"].items())[-KEEP_EQUIVALENT:])
        rec["retry"][commit] = {"n": n, "next_at": self.clock() + RETRY_S[min(n, len(RETRY_S)) - 1],
                                "why": r.get("why", "")}
        self.save(st)
        return n

    def adapter_fail(self, st: dict, commit: str, e: Exception, sha: str = "") -> str:
        """An adapter commit didn't build, install or pass its preflight: retried (RETRY_S, MAX_STAGES in all) unless
        it can't work (its preflight, its wheels), then in adapter.failed. Never sizeup's failed. What it says."""
        rec = self.adapter_rec(st)
        why = (str(e) if isinstance(e, StepError) else type(e).__name__)[:300]
        r = rec["retry"].get(commit) if isinstance(rec["retry"].get(commit), dict) else {"n": MAX_STAGES}
        if (isinstance(e, StepError) and e.code == PREFLIGHT_EXIT) or int(r.get("n") or 0) >= MAX_STAGES:
            rec["retry"].pop(commit, None)
            rec["failed"][commit] = {"at": self.clock(), "why": why, "sha": sha}
            rec["failed"] = _newest_failed(rec["failed"], KEEP_FAILED)
            return f"adapter {commit[:7]} failed ({why}); not tried again until its ref moves"
        r["why"] = why
        rec["retry"][commit] = r
        return (f"adapter {commit[:7]} not built yet ({why}); again after {_clock(r.get('next_at'))} "
                f"(try {r.get('n')} of {MAX_STAGES})")

    def adapter_failed(self, st: dict, commit: str, why: str, sha: str = "") -> None:
        """That adapter commit failed (with sizeup's sha: where; a rollback may still go to a release that ran it on
        another sha)."""
        rec = self.adapter_rec(st)
        rec["retry"].pop(commit, None)
        rec["failed"][commit] = {"at": self.clock(), "why": why[:300], "sha": sha}
        rec["failed"] = _newest_failed(rec["failed"], KEEP_FAILED)

    def as_user(self) -> list[str]:
        """The adapter's code (its build, its dependencies' builds, its import and self-check) never runs as root."""
        if os.geteuid() != 0:
            return []
        return ["runuser", "-u", SVC_USER, "--"]

    @staticmethod
    def py_tag(rel: Path) -> str:
        """cp312 for a venv on Python 3.12 (pyvenv.cfg): wheels are cached per Python."""
        try:
            m = re.search(r"^version(?:_info)?\s*=\s*(\d+)\.(\d+)", (rel / "venv" / "pyvenv.cfg").read_text(), re.M)
        except OSError:
            m = None
        return f"cp{m.group(1)}{m.group(2)}" if m else f"cp{sys.version_info[0]}{sys.version_info[1]}"

    @staticmethod
    def wheel_problem(path: Path) -> str:
        """Why root won't install this wheel ("" = fine): anything that runs code at an interpreter's start or lands
        outside site-packages: a .pth, sitecustomize / usercustomize, any .data/ directory (scripts, headers, data
        into the venv), an absolute or .. path; or not exactly one .dist-info."""
        try:
            with zipfile.ZipFile(path) as z:
                names = z.namelist()
        except (OSError, zipfile.BadZipFile):
            return f"{path.name}: not a wheel"
        infos = {n.split("/")[0] for n in names if n.split("/")[0].endswith(".dist-info")}
        if len(infos) != 1:
            return f"{path.name}: {len(infos)} .dist-info directories"
        for n in names:
            parts = n.split("/")
            if n.startswith("/") or "\\" in n or ".." in parts or ":" in parts[0]:
                return f"{path.name}: a path outside site-packages ({n[:80]})"
            if parts[0].endswith(".data"):
                return f"{path.name}: has a .data directory ({n[:80]})"
            if n.endswith(".pth"):
                return f"{path.name}: has a .pth file ({n[:80]})"
            if Updater._module(parts[0]) in ("sitecustomize", "usercustomize"):   # (a module, a package, an .so)
                return f"{path.name}: has {parts[0]}"
        return ""

    @staticmethod
    def _module(name: str) -> str:
        """The import name a top-level site-packages entry gives (pkg, pkg.py, pkg.cpython-312-x86_64-linux-gnu.so)."""
        return name.split(".")[0].lower()

    @staticmethod
    def site_of(rel: Path) -> Path:
        got = sorted((rel / "venv").glob("lib/python*/site-packages"))
        if len(got) != 1:
            raise StepError(f"adapter: {rel.name}: no single site-packages in its venv")
        return got[0]

    def taken(self, site: Path) -> set[str]:
        """The top-level import names site-packages has already: what's there, and what any dist's RECORD claims."""
        out = {self._module(e.name) for e in site.iterdir()
               if not e.name.endswith((".dist-info", ".egg-info", ".pth")) and e.name != "__pycache__"}
        for rec in site.glob("*.dist-info/RECORD"):
            try:
                for line in rec.read_text(errors="replace").splitlines():
                    top = line.split(",", 1)[0].split("/", 1)[0]
                    if top and not top.endswith((".dist-info", ".data")) and top not in ("..", "__pycache__"):
                        out.add(self._module(top))
            except OSError:
                pass
        return out

    def wheel_tops(self, path: Path) -> set[str]:
        with zipfile.ZipFile(path) as z:
            return {self._module(n.split("/")[0]) for n in z.namelist() if not n.split("/")[0].endswith(".dist-info")}

    def install_wheel(self, site: Path, path: Path) -> None:
        """A checked wheel unpacked into site-packages by this (root's) process: no interpreter, no pip, nothing run."""
        root = site.resolve()
        done: list[str] = []
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                dest = (site / info.filename).resolve()
                if root not in dest.parents:
                    raise StepError(f"adapter: {path.name}: {info.filename[:80]} outside site-packages", PREFLIGHT_EXIT)
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.unlink(missing_ok=True)       # (a hard link the release was copied with: a new file, never written through)
                with z.open(info) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(dest, 0o644)
                done.append(dest.relative_to(root).as_posix())
            info_dir = next(n.split("/")[0] for n in z.namelist() if n.split("/")[0].endswith(".dist-info"))
        (site / info_dir / "INSTALLER").write_text("sizeup\n")
        # root's own list of what it unpacked: the only thing an uninstall ever removes (never the wheel's RECORD)
        (site / info_dir / FILES).write_text("".join(f"{f}\n" for f in [*done, f"{info_dir}/INSTALLER"]))

    def uninstall_dist(self, site: Path, dist: str) -> None:
        """A distribution root installed out of site-packages: only the files in its SIZEUP-FILES (root's own list,
        written when it unpacked them; never the wheel's RECORD), unlinked (the release it was linked from keeps its
        own). One without that list wasn't installed by root here: left alone."""
        root = site.resolve()
        for di in [d for d in site.glob("*.dist-info") if _dist_of(d) == _norm_dist(dist)]:
            try:
                lines = (di / FILES).read_text(errors="replace").splitlines()
            except OSError:
                self.note(f"auto-update: {di.name}: no {FILES} (not installed by the updater): left as it is")
                continue
            dirs = set()
            for rel_ in lines:
                if not rel_ or rel_.startswith("/") or ".." in rel_.split("/"):
                    continue
                f = site / rel_
                if root not in f.resolve().parents:
                    continue
                if f.is_file() or f.is_symlink():
                    f.unlink()
                    dirs.update(p for p in f.parents if root in p.resolve().parents)
            (di / FILES).unlink(missing_ok=True)
            for d in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
                shutil.rmtree(d / "__pycache__", ignore_errors=True)
                try:
                    d.rmdir()                      # (only once empty: another package's directory never goes)
                except OSError:
                    pass

    def wheels(self, ad: dict, commit: str, rel: Path) -> tuple[Path, str]:
        """(directory, distribution): the adapter's wheels and its dependencies', built ONCE per commit (and Python) as
        the sizeup user, checked, and kept root's in /opt/sizeup/adapter-wheels/<commit>-<cpXY>. A sizeup update reuses
        them: no rebuild, no PyPI. StepError (PREFLIGHT_EXIT for a wheel root won't install: never retried)."""
        cache = self.p.adapter_wheels / f"{commit}-{self.py_tag(rel)}"
        meta = read_state(cache / "wheels.json")
        if meta.get("dist") and meta.get("files"):
            return cache, str(meta["dist"])
        work = Path(self.p.work) / f"adapter-build-{commit[:12]}"
        shutil.rmtree(work, ignore_errors=True)
        src, out = work / "src", work / "wheels"
        try:
            src.mkdir(parents=True)
            out.mkdir()
            self.archive(commit, src)
            dist = self.adapter_dist(src)
            self.build_wheels(rel, src, out)
            got = sorted(out.glob("*.whl"))
            if not any(_dist_of(w) == _norm_dist(dist) for w in got):
                raise StepError(f"adapter: no {dist} wheel was built", PREFLIGHT_EXIT)
            for w in got:                          # (checked again against the venv when installed)
                if (bad := self.wheel_problem(w)):
                    raise StepError(f"adapter: wheel refused: {bad}", PREFLIGHT_EXIT)
            tmp = self.p.adapter_wheels / f".tmp-{commit}"
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            os.chmod(self.p.adapter_wheels, 0o755)
            for w in got:                          # root's copies: the sizeup user built them, can't change these
                shutil.copyfile(w, tmp / w.name)
                os.chmod(tmp / w.name, 0o644)
            (tmp / "wheels.json").write_text(json.dumps({"dist": dist, "files": [w.name for w in got],
                                                         "commit": commit}, indent=1) + "\n")
            os.chmod(tmp, 0o755)
            shutil.rmtree(cache, ignore_errors=True)
            os.replace(tmp, cache)
        except subprocess.SubprocessError as e:
            raise StepError(f"adapter: {type(e).__name__}") from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return cache, dist

    def archive(self, commit: str, src: Path) -> None:
        """The adapter's tree at commit, from /opt/sizeup/adapter.git, into src."""
        arch = subprocess.run(["git", f"--git-dir={self.p.adapter_repo}", "archive", "--format=tar", commit],
                              capture_output=True, timeout=300)
        if arch.returncode != 0:
            raise StepError(f"adapter: git archive {commit[:12]} failed (exit {arch.returncode})")
        subprocess.run(["tar", "-x", "-C", str(src)], input=arch.stdout, check=True, capture_output=True, timeout=300)

    def build_wheels(self, rel: Path, src: Path, out: Path) -> None:
        """pip wheel (the adapter and its dependencies) as the sizeup user: whatever builds runs as that user."""
        if os.geteuid() == 0:
            pw = pwd.getpwnam(SVC_USER)
            for p in (src.parent, out, src, *src.rglob("*")):
                os.lchown(p, pw.pw_uid, pw.pw_gid)
        r = subprocess.run([*self.as_user(), "env", f"HOME={src.parent}", str(rel / "venv" / "bin" / "python"), "-m",
                            "pip", "wheel", "-q", "--no-cache-dir", "--disable-pip-version-check", "-w", str(out),
                            str(src)], capture_output=True, text=True, timeout=1800, cwd=str(src.parent))
        if r.returncode != 0:                      # (its output is the build's, the adapter's: not passed on)
            raise StepError(f"adapter: wheel build failed (exit {r.returncode})")

    def pip_install(self, rel: Path, wheels: Path, dist: str, drop: list[str]) -> None:
        """The adapter into rel's venv from its checked wheels, by root WITHOUT any interpreter (no pip, nothing from
        that venv run): the adapters it replaces (drop) and its own older version out by their RECORDs, then its wheel
        and those of its dependencies the venv lacks unpacked. A wheel that would shadow anything there (a module or
        package name the venv has, or another dist's RECORD claims) is refused, as is one wheel_problem() refuses."""
        site = self.site_of(rel)
        for d in dict.fromkeys([*drop, dist]):
            self.uninstall_dist(site, d)
        have = self.venv_dists(rel)
        files = [w for w in sorted(Path(wheels).glob("*.whl")) if _dist_of(w) == _norm_dist(dist) or _dist_of(w) not in have]
        taken = self.taken(site)
        for w in files:
            if (bad := self.wheel_problem(w)):
                raise StepError(f"adapter: wheel refused: {bad}", PREFLIGHT_EXIT)
            if (clash := self.wheel_tops(w) & taken):
                raise StepError(f"adapter: wheel refused: {w.name} would replace {', '.join(sorted(clash))[:120]}",
                                PREFLIGHT_EXIT)
            taken |= self.wheel_tops(w)
        for w in files:
            self.install_wheel(site, w)

    def venv_dists(self, rel: Path) -> set[str]:
        """The distributions a release's venv has (their dist-info directories: nothing run)."""
        return {_dist_of(di) for di in (rel / "venv").glob("lib/python*/site-packages/*.dist-info")}

    def pip_uninstall(self, rel: Path, dists: list[str]) -> None:
        """The adapters a release's venv may have from the venv it was linked from: out (none wanted). No interpreter."""
        if dists:
            site = self.site_of(rel)
            for d in dists:
                self.uninstall_dist(site, d)

    def self_check(self, rel: Path, dist: str) -> dict:
        """The adapter imports in that release, as the sizeup user, with no credentials: {version, sources}.
        StepError(PREFLIGHT_EXIT) when it doesn't (the adapter's own reason, or only the exception's type)."""
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/var/lib/sizeup" if os.geteuid() == 0 else str(rel),
               "PYTHONPATH": str(rel), "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        try:
            r = subprocess.run([*self.as_user(), "env", "-i", *(f"{k}={v}" for k, v in env.items()),
                                str(rel / "venv" / "bin" / "python"), "-c", ADAPTER_CHECK, dist,
                                self.settings().get("role") or "station", ADAPTER_GROUP],
                               capture_output=True, text=True, timeout=ADAPTER_CHECK_S, cwd=str(rel))
        except subprocess.TimeoutExpired:
            raise StepError(f"adapter self-check: no answer in {ADAPTER_CHECK_S:g} s", PREFLIGHT_EXIT) from None
        except OSError as e:
            raise StepError(f"adapter self-check: {type(e).__name__}", PREFLIGHT_EXIT) from None
        lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
        try:
            d = json.loads(lines[-1]) if lines else {}
        except ValueError:
            d = {}
        if r.returncode != 0 or not d.get("ok"):
            raise StepError(f"adapter self-check: {d.get('why') or f'exit {r.returncode}'}"[:300], PREFLIGHT_EXIT)
        return {"version": str(d.get("version") or "")[:40], "sources": [str(x)[:40] for x in d.get("sources") or []][:20]}

    def _run_out(self, argv: list[str], what: str, cwd: str | None = None) -> None:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=900, cwd=cwd)
        except (OSError, subprocess.SubprocessError) as e:
            raise StepError(f"{what}: {type(e).__name__}") from None
        if r.returncode != 0:
            lines = [ln for ln in (r.stderr or r.stdout or "").strip().splitlines() if ln.strip()]
            raise StepError(f"{what}: {lines[-1] if lines else f'exit {r.returncode}'}"[:300])

    def adapter_dist(self, src: Path) -> str:
        """The adapter's distribution name: [project] name in its pyproject.toml."""
        try:
            name = tomllib.loads((src / "pyproject.toml").read_text()).get("project", {}).get("name", "")
        except (OSError, tomllib.TOMLDecodeError, AttributeError) as e:
            raise StepError(f"adapter: pyproject.toml: {type(e).__name__}", PREFLIGHT_EXIT) from None
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name):
            raise StepError("adapter: no [project] name in its pyproject.toml", PREFLIGHT_EXIT)
        return name

    def build_adapter(self, base: str, ad: dict, commit: str, st: dict) -> str:
        """releases/<base>-a<commit12>: releases/<base> as hard links, the adapter at commit installed into its venv from
        its cached wheels, then its self-check. The name; StepError (PREFLIGHT_EXIT: it can't work) if not."""
        name = release_name(base, commit)
        rel, tmp = self.p.releases / name, self.p.releases / f".staging-{name}"
        if (rel / ".complete").is_file() and (self.release_adapter(name) or {}).get("commit") == commit:
            self.note(f"auto-update: release {name}: already staged")
            return name
        for d in (tmp, rel):
            shutil.rmtree(d, ignore_errors=True)
        try:
            self._run_out(["cp", "-al", str(self.p.releases / base), str(tmp)], "adapter: copy the release")
            for f in tmp.iterdir():               # (the release's own small files: copies, never shared)
                if f.is_file() and not f.is_symlink():
                    data = f.read_bytes()
                    f.unlink()
                    f.write_bytes(data)
            (tmp / ".complete").unlink(missing_ok=True)
            wheels, dist = self.wheels(ad, commit, tmp)
            rec = self.adapter_rec(st)
            drop = [d for d in rec.get("dists") or [] if isinstance(d, str) and d != dist]
            self.note(f"auto-update: release {name}: adapter {repo_name(ad['repo'])} {commit[:7]} ({dist}) into its venv")
            self.pip_install(tmp, wheels, dist, drop)
            rec["dists"] = sorted({*[d for d in rec.get("dists") or [] if isinstance(d, str)], dist})[-10:]
            got = self.self_check(tmp, dist)
            (tmp / ADAPTER_FILE).write_text(json.dumps(
                {"repo": ad["repo"], "ref": ad["ref"], "commit": commit, "dist": dist, "at": self.clock(), **got},
                indent=1, sort_keys=True) + "\n")
            (tmp / ADAPTER_FILE).chmod(0o644)
            os.replace(tmp, rel)
            (rel / ".complete").touch()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.note(f"auto-update: release {name}: adapter preflight ok ({', '.join(got['sources'])})")
        return name

    def clean_base(self, base: str, st: dict) -> None:
        """No adapter in this release: its venv (linked from one that had one) without it."""
        dists = [d for d in self.adapter_rec(st).get("dists") or [] if isinstance(d, str)]
        if dists and base != self.current()[0]:
            self.pip_uninstall(self.p.releases / base, dists)

    def adapter_check(self, st: dict, name: str, build: str) -> int:
        """Staying on this build: a new adapter commit (or one set up, or removed) is a side-by-side rebuild of the same
        sha. Nothing without an adapter, as before."""
        ad, have = self.adapter(), self.release_adapter(name)
        if not ad and have is None:
            return 0
        if not FULL_SHA.fullmatch(build or ""):
            return 0
        rec = self.adapter_rec(st)
        if ad.get("why") and ad.get("repo") and os.path.isfile(self.p.adapter_key) and \
                str(self.settings().get("role") or "").lower() != "hub":
            if rec.get("error") != ad["why"]:
                self.save(st, adapter=dict(rec, error=ad["why"], configured=True))
                self.note(f"auto-update: adapter: {ad['why']}")
            return 0
        want = None if ad.get("why") or not ad else ad
        if want is None:
            if have is None:
                return 0
            return self.update(st, name, build, build, adapter=(None, ""))
        try:
            commit = self.fetch_adapter(want)
        except StepError as e:
            if rec.get("error") != str(e):
                self.save(st, adapter=dict(rec, error=str(e)[:300], configured=True, repo=repo_name(want["repo"]),
                                           ref=want["ref"]))
                self.note(f"auto-update: {e}: staying as it is")
            return 0
        rec.update(configured=True, repo=repo_name(want["repo"]), ref=want["ref"], remote=commit, error="",
                   checked=self.clock())
        if have is not None and have.get("commit") == commit and have.get("repo") == want["repo"]:
            self.save(st)
            return 0
        if self.adapter_blocked(st, commit):
            self.save(st)
            return 0
        return self.update(st, name, build, build, adapter=(want, commit))

    def pick_adapter(self, st: dict, current: str) -> tuple[dict | None, str, str]:
        """(settings, commit, known) for a new sizeup release: the commit at the ref now (unless it failed or waits for
        its next try), and the one that runs now (its wheels are cached: the fallback). (None, "", "") without one."""
        ad = self.adapter()
        if not ad or ad.get("why"):
            return None, "", ""
        have = self.release_adapter(current)
        known = have.get("commit", "") if have is not None and have.get("repo") == ad["repo"] else ""
        if known and self.adapter_blocked(st, known):
            known = ""
        rec = self.adapter_rec(st)
        try:
            commit = self.fetch_adapter(ad)
            rec.update(configured=True, repo=repo_name(ad["repo"]), ref=ad["ref"], remote=commit, error="",
                       checked=self.clock())
        except StepError as e:
            rec.update(configured=True, repo=repo_name(ad["repo"]), ref=ad["ref"], error=str(e)[:300])
            self.note(f"auto-update: {e}" + (f": keeping adapter {known[:7]}" if known else ""))
            return ad, "", known
        if self.adapter_blocked(st, commit):
            commit = ""
        return ad, commit, known

    # The adapter's credentials (#301): /etc/credstore/sizeup-adapter.<NAME> (root 0700 / 0600), never an environment.
    # systemd 254+ (Ubuntu 24.04 / WSL2: 255): ImportCredential=sizeup-adapter.* in a drop-in: a missing file is just
    # missing (the adapter says so), never a station that won't start. Older (Debian 12: 252): LoadCredential= for each
    # file there now (regenerated whenever setup / remove change them; doctor checks it matches).

    def cred_file(self, name: str) -> Path:
        return self.p.credentials / f"{CRED_PREFIX}{name}"

    def cred_dir_ok(self) -> None:
        self.p.credentials.mkdir(parents=True, exist_ok=True)
        os.chmod(self.p.credentials, 0o700)
        if os.geteuid() == 0:
            os.chown(self.p.credentials, 0, 0)

    def cred_names(self) -> list[str]:
        try:
            return sorted(f.name[len(CRED_PREFIX):] for f in self.p.credentials.iterdir()
                          if f.name.startswith(CRED_PREFIX) and f.is_file())
        except OSError:
            return []

    def cred_has(self, name: str) -> bool | None:
        """Whether the adapter's credential name is stored (None: can't be looked at here). Never its value."""
        try:
            return self.cred_file(name).stat().st_size > 0
        except FileNotFoundError:
            return False
        except OSError:
            return None

    def cred_from(self, name: str, ssm: bool, provided: set[str] = frozenset()):
        """cred_has(name), or "ssm" for one SSM actually gave the adapter at its last fetch (ssm_provided()) while the
        station reads its credentials from AWS SSM."""
        if ssm and name in provided and name not in SSM_NAMES:
            return "ssm"
        return self.cred_has(name)

    def ssm_provided(self) -> set[str]:
        """The credential names SSM gave the adapter at its last fetch: each adapter's SSM_PROVIDED (names only)."""
        out: set[str] = set()
        try:
            files = list(self.p.sources_state.glob(f"*/{SSM_PROVIDED}"))
        except OSError:
            return out
        for f in files:
            try:
                names = json.loads(f.read_text()).get("names") or []
            except (OSError, ValueError, AttributeError):
                continue
            out.update(n for n in names if isinstance(n, str) and ADAPTER_ENV.fullmatch(n))
        return out

    def ssm_check(self, key_id: str, secret: str, region: str, name: str) -> str:
        """One signed GetParameter of SSM_PREFIX + name with this pair, by the running release's
        sizeup/cloud/adapterssm.py (sizeup's own code, stdlib, -I -S: no venv), the pair on its stdin: "" when it
        reads, "not checked: ..." when it can't be run here, else AWS's error code. Never a value."""
        rel = Path(os.path.realpath(self.p.current))
        if not (rel / "sizeup" / "cloud" / "adapterssm.py").is_file():
            return "not checked: this release has no adapterssm.py"
        code = (f"import sys; sys.path.insert(0, {str(rel)!r}); "
                "from sizeup.cloud.adapterssm import _main; sys.exit(_main())")
        try:
            r = subprocess.run([sys.executable, "-I", "-S", "-c", code], cwd="/", capture_output=True, text=True,
                               timeout=30, input=json.dumps({"key_id": key_id, "secret": secret, "region": region,
                                                             "name": name}))
        except (OSError, subprocess.SubprocessError) as e:
            return f"not checked: {type(e).__name__}"
        out = (r.stdout.strip().splitlines() or [""])[-1]
        if r.returncode == 0 and out.startswith("ok "):
            return ""
        return out[len("error "):] if out.startswith("error ") and re.fullmatch(r"error [A-Za-z0-9 ]{1,64}", out) \
            else "no answer"

    def ssm_key_tail(self) -> str:
        """The last 4 characters of the station's SSM access key id ("" without one, or not readable here): enough to
        tell which key is in use (sizeup-aws 17-adapter-rotate-key.sh), never the id itself."""
        try:
            kid = self.cred_file(SSM_KEY_ID).read_text().strip()
        except OSError:
            return ""
        return kid[-4:] if len(kid) >= 16 else ""

    def write_creds(self, values: dict[str, str], drop: set[str] = frozenset()) -> None:
        """The adapter's credentials as root-only files, handed to the station service by systemd (its
        $CREDENTIALS_DIRECTORY), never its environment. New ones first, then the drop-in (without the dropped ones) and
        a daemon-reload that must succeed, and only then are the dropped files deleted: a service is never asked for a
        file that's gone (LoadCredential=, systemd < 254)."""
        self.cred_dir_ok()
        for k, v in values.items():
            if any(c in v for c in "\n\r\0"):
                raise ValueError("one line, please")
        for k, v in values.items():
            tmp = self.p.credentials / f".{CRED_PREFIX}{k}.{os.getpid()}"
            tmp.unlink(missing_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, v.encode())
                if os.geteuid() == 0:
                    os.fchown(fd, 0, 0)
            finally:
                os.close(fd)
            os.replace(tmp, self.cred_file(k))
        gone = set(drop) - set(values)
        if not self.write_dropin(exclude=gone):
            raise StepError("systemctl daemon-reload failed: the old credentials are left in place")
        for k in gone:
            self.cred_file(k).unlink(missing_ok=True)

    def systemd_version(self) -> int:
        try:
            out = subprocess.run(["systemctl", "--version"], capture_output=True, text=True, timeout=10).stdout
            return int(re.match(r"systemd (\d+)", out).group(1))
        except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
            return 0

    def dropin_text(self, exclude: set[str] = frozenset()) -> str:
        """What sizeup-station.service.d/adapter-credentials.conf should say now ("": no drop-in)."""
        names = [n for n in self.cred_names() if n not in exclude]
        if not names:
            return ""
        head = ("# The incident-source adapter's credentials (#301, sudo sizeup-station adapter setup): files under\n"
                "# $CREDENTIALS_DIRECTORY for this service only, never in its environment or its children's.\n[Service]\n")
        if self.systemd_version() >= 254:
            return head + f"ImportCredential={CRED_PREFIX}*\n"
        return head + "".join(f"LoadCredential={CRED_PREFIX}{n}:{self.cred_file(n)}\n" for n in names)

    def dropin_problem(self) -> str:
        """Why the drop-in doesn't match the credential files ("" = it does): doctor."""
        want = self.dropin_text()
        try:
            have = self.p.dropin.read_text()
        except FileNotFoundError:
            have = ""
        except OSError:
            return ""
        if have == want:
            return ""
        return f"{self.p.dropin} doesn't match {self.p.credentials}: sudo sizeup-station adapter setup (Enter keeps them)"

    def write_dropin(self, exclude: set[str] = frozenset()) -> bool:
        """The drop-in as dropin_text() says, then daemon-reload: whether systemd took it."""
        text = self.dropin_text(exclude)
        if text:
            self.p.dropin.parent.mkdir(parents=True, exist_ok=True)
            self.p.dropin.write_text(text)
            os.chmod(self.p.dropin, 0o644)
        else:
            self.p.dropin.unlink(missing_ok=True)
        return self.systemctl("daemon-reload")

    def env_has(self, key: str) -> bool | None:
        """Whether station.env sets key (None: it can't be read here). Names only: a value is never read out."""
        try:
            text = self.p.env.read_text()
        except OSError:
            return None
        return any(ln.startswith(f"{key}=") and ln[len(key) + 1:].strip() not in ("", '""', "''")
                   for ln in text.splitlines())

    def drop_env(self, drop: set[str]) -> None:
        """Lines for these names out of station.env (an adapter's credentials kept there before LoadCredential=),
        everything else kept: root 0600, one rename."""
        try:
            lines = self.p.env.read_text().splitlines()
        except FileNotFoundError:
            return
        out = [ln for ln in lines if ln.split("=", 1)[0].strip() not in drop or ln.lstrip().startswith("#")]
        if out == lines:
            return
        tmp = self.p.env.with_name(f".{self.p.env.name}.{os.getpid()}")
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, ("\n".join(out) + "\n").encode())
            if os.geteuid() == 0:
                os.fchown(fd, 0, 0)
        finally:
            os.close(fd)
        os.replace(tmp, self.p.env)

    def configupdate(self, *extra: str) -> tuple[int, str]:
        """The running release's configupdate.py on the config: [adapter] from adapter-pending.json now, unless a
        rollback would go to a release that can't read it (then at the next update), or extra (--remove-adapter)."""
        script = self.p.current / "sizeup" / "cloud" / "configupdate.py"
        if not script.is_file():
            return 1, f"no {script}"
        prev = self.previous()
        leaving = str(self.p.releases / prev) if prev else ""
        r = subprocess.run([sys.executable, "-I", str(script), str(self.p.config), str(self.p.marks), "--leaving", leaving,
                            *extra], capture_output=True, text=True, timeout=60)
        return r.returncode, (r.stdout + r.stderr).strip()

    def current(self) -> tuple[str, str]:
        """(release name, its build) /opt/sizeup/current points at; ("", "") before releases."""
        if not self.p.current.is_symlink():
            return "", ""
        rel = Path(os.path.realpath(self.p.current))
        try:
            build = (rel / "BUILD").read_text().split()[0]
        except (OSError, IndexError):
            build = ""
        return rel.name, build

    def history(self) -> list[str]:
        try:
            return [ln.strip() for ln in (self.p.releases / ".history").read_text().splitlines() if ln.strip()]
        except OSError:
            return []

    def releases(self) -> list[str]:
        try:
            return sorted(d.name for d in self.p.releases.iterdir() if d.is_dir() and (d / ".complete").is_file())
        except OSError:
            return []

    def previous(self) -> str:
        """The release that ran before the current one (a rollback's target; never one that failed),
        "" if none is left."""
        cur, have = self.current()[0], set(self.releases())
        st = self.load()
        failed = st.get("failed") or {}
        afailed = (st.get("adapter") or {}).get("failed") if isinstance(st.get("adapter"), dict) else {}
        for name in reversed(self.history()):
            if name != cur and name in have and failed_entry(failed, self.build_of(name)) is None \
                    and not self._adapter_failed_here(afailed or {}, name):
                return name
        return ""

    def _adapter_failed_here(self, afailed: dict, name: str) -> bool:
        """Release name's adapter commit failed ON ITS sha (or nobody said where): not a rollback's target. One that
        failed only with another sizeup (e.g. a newer one that didn't come up with it) still is."""
        f = afailed.get((self.release_adapter(name) or {}).get("commit", ""))
        if not isinstance(f, dict):
            return False
        return not f.get("sha") or same_build(f.get("sha"), self.build_of(name))

    def build_of(self, name: str) -> str:
        try:
            return (self.p.releases / name / "BUILD").read_text().split()[0]
        except (OSError, IndexError):
            return ""

    def load(self) -> dict:
        return read_state(self.p.state)

    def save(self, st: dict, **kw) -> None:
        if isinstance(kw.get("last"), dict):
            kw["last"] = dict(kw["last"], **({"line": self._line[:500]} if self._line else {}))
            if kw["last"].get("why"):
                kw["last"]["why"] = public(kw["last"]["why"])
        for k in [k for k, v in kw.items() if v is None]:      # (None: that key goes)
            st.pop(k, None)
            del kw[k]
        if "state" in kw and "phase" not in kw:
            st.pop("phase", None)                   # (a phase is only ever the one "updating" was saved with)
        st.update(kw)
        if "state" in kw:
            st["since"] = self.clock()
        self.p.state.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.p.state.with_name(".state.json.tmp")
        tmp.write_text(json.dumps(st, indent=1, sort_keys=True) + "\n")
        tmp.chmod(0o644)
        tmp.replace(self.p.state)

    def note(self, line: str) -> None:
        """Progress: the journal only."""
        self.out(line)

    def result(self, line: str, detail: str = "") -> None:
        """The one line per attempt: the journal and /var/log/sizeup-update.log (and state.json's "last", which the
        hub's deploy check prints into the public GitHub Actions log). detail: the adapter's own words (its reason,
        repo, commit, #301): the journal and the log on the station only, never "last"."""
        self._line = public(line)
        line += f" · {detail}" if detail else ""
        self.out(line)
        try:
            with self.p.log.open("a") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.clock()))}  {line}\n")
        except OSError:
            pass

    def read_want(self) -> str:
        """The hub's build as the station last heard it; "" if none, malformed or too old."""
        text, at = self._from_station(self.p.want, 64)
        words = text.split()
        return norm(words[0]) if words and time.time() - at <= WANT_MAX_AGE_S else ""

    @staticmethod
    def _from_station(path: Path, most: int) -> tuple[str, float]:
        """(what it says, when it was written); ("", 0.0) without one. The sizeup user writes that file: no symlink
        followed, no FIFO waited on, `most` bytes at most."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return "", 0.0
        try:
            st = os.fstat(fd)
            return (os.read(fd, most).decode("utf-8", "replace"), st.st_mtime) if stat.S_ISREG(st.st_mode) else ("", 0.0)
        except OSError:
            return "", 0.0
        finally:
            os.close(fd)

    def read_turn(self, sha: str) -> tuple[str, str]:
        """("", "") when this station may switch to sha now as far as the other stations go; else ("turn", why not). A
        station process from before turns never writes the file (none, or one its predecessor left: older than the
        build it does write): as ever. No answer from the hub: no switch."""
        text, at = self._from_station(self.p.want.with_name("update-turn"), 1024)
        if not at or self._from_station(self.p.want, 64)[1] > at + TURN_MAX_AGE_S:
            return "", ""
        now = time.time()
        try:
            d = json.loads(text)
            on, whose, until, why = bool(d["on"]), str(d["for"]), float(d["until"]), str(d["why"])
        except (ValueError, KeyError, TypeError):
            return "turn", "the hub's word can't be read"
        if not on:                                           # (one station: with or without the hub, as ever)
            return "", ""
        if not -5 <= now - at <= TURN_MAX_AGE_S:             # (from the future: the clock was set back)
            return "turn", "no word from the hub"
        if same_build(whose, sha) and now < until:
            return "", ""
        return "turn", why or "waiting for its turn"

    def retry_later(self, st: dict, sha: str) -> bool:
        """A stage of sha broke for a reason worth retrying, and its time hasn't come yet."""
        r = (st.get("retry") or {}).get(sha) if isinstance(st.get("retry"), dict) else None
        return isinstance(r, dict) and self.clock() < float(r.get("next_at") or 0)

    def _attempt(self, st: dict, sha: str) -> int:
        """Count a stage of sha before it starts (a run killed half-way counts too): the n-th try."""
        retry = st.get("retry") if isinstance(st.get("retry"), dict) else {}
        retry = {k: v for k, v in retry.items() if k == sha}          # only the hub's current build
        n = int((retry.get(sha) or {}).get("n") or 0) + 1
        retry[sha] = {"n": n, "next_at": self.clock() + RETRY_S[min(n, len(RETRY_S)) - 1],
                      "why": (retry.get(sha) or {}).get("why", "")}
        self.save(st, retry=retry)
        return n

    def _failed(self, st: dict, sha: str, why: str) -> None:
        failed = st.get("failed") if isinstance(st.get("failed"), dict) else {}
        failed[sha] = {"at": self.clock(), "why": public(why)[:300]}     # (the hub's status shows it: describe)
        st["failed"] = _newest_failed(failed, KEEP_FAILED)

    # -- the work -----------------------------------------------------------------------------------------------

    def locked(self, fn: Callable[[], int], busy_rc: int = 0) -> int:
        if os.environ.get("SIZEUP_UPDATE_LOCKED") == "1":     # (run by an installer that holds it)
            return fn()
        self.p.work.mkdir(parents=True, exist_ok=True)
        with (self.p.work / "lock").open("w") as lk:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.note("auto-update: another run is in progress" + (": try again when it's done" if busy_rc else ""))
                return busy_rc
            return fn()

    fix_since: float | None = None      # in this run: since when a fix waits (FIX_MAX_S is for all its builds)
    turn_waited = 0.0                   # for its turn or an open call, in this run over all builds (its unit has 3 h)

    def run(self) -> int:
        rc = 0
        for _ in range(RUNS):           # the hub moved again while this ran (or while it waited: update()): once more
            want_before = self.read_want()
            rc = self.locked(self._run)
            if self.read_want() == want_before or self.turn_waited >= TURN_WAIT_S:
                break
        return rc

    def _run(self) -> int:
        st = self.load()
        if st.get("state") in ("waiting", "updating"):
            self._interrupted(st)
        win = self.windows()
        if win != st.get("windows", ""):
            self.save(st, windows=win)
        name, build = self.current()
        want = self.read_want()
        paused = paused_reason(self.settings())
        if not name and not paused:
            paused = "this station isn't on side-by-side releases yet: sudo sizeup-station update"
        action, why = plan(want, build, paused, st.get("failed"), st)
        if action in ("current", "paused", "failed-before", "none"):
            # (failed-before: it stays put on purpose, so the ceiling starts again once the hub moves on; and a "now"
            # left from before never makes a later, unrelated update urgent)
            if st.get("adapter_waiting"):       # (its run ended on a call: a "now" since then is for it)
                self.save(st, adapter_waiting=None)
            else:
                self.p.now_mark.unlink(missing_ok=True)
            if "pending" in st:
                self.save(st, pending=None)
        if action == "none":
            # the hub's build unknown: the release that runs stays, but its adapter follows its ref (#301)
            return self.adapter_check(st, name, build) if name and not paused else 0
        if action == "update" and not FULL_SHA.fullmatch(want):
            action = "paused"
            why = paused = f"the hub's build {want} isn't a full git sha: not updating"
        if action == "update" and self.retry_later(st, want):
            return 0
        if action == "update":
            self.pending(st, want)
        if action == "current":
            if st.get("state") != "current" or st.get("current") != build or st.get("paused") != paused:
                self.save(st, state="current", current=build, hub=want, paused=paused)
            return self.adapter_check(st, name, build) if not paused else 0
        if action in ("paused", "failed-before"):
            if st.get("state") != action or not same_build(st.get("hub"), want) or st.get("paused") != paused:
                self.save(st, state=action, current=build, hub=want, paused=paused)
                self.note(f"auto-update: not updating to {short(want)}: {why}")
            # staying on this build: its adapter still follows its ref (#301); paused: nothing moves
            return self.adapter_check(st, name, build) if action == "failed-before" else 0
        return self.update(st, name, build, want)

    def pending(self, st: dict, want: str) -> dict:
        """state.json "pending": the hub build this station is on its way to, since when (seen: what settling counts
        from), since when it has been behind the hub at all (behind: the ceiling's start; kept while the hub moves on)
        and the hub builds it has skipped in between (a burst of deploys: one switch, to the newest)."""
        pend = st.get("pending") if isinstance(st.get("pending"), dict) else {}
        if same_build(pend.get("sha"), want):
            return pend
        now = self.clock()
        skipped = [x for x in (pend.get("skipped") or []) if isinstance(x, str)]
        if pend.get("sha"):
            skipped = (skipped + [str(pend["sha"])])[-20:]
        behind = pend.get("behind")
        pend = {"sha": want, "seen": now, "skipped": skipped,
                "behind": float(behind) if isinstance(behind, (int, float)) and behind <= now else now}
        self.save(st, pending=pend)
        return pend

    def pick_moment(self, st: dict, tag: str, build: str, want: str, sha: str, only: bool) -> tuple[bool, dict]:
        """Wait for the moment to switch (moment()): (True, what it waited for) to switch now; (False, ...) when the
        hub moved on meanwhile (the release staged for this one is left for prune; run() goes on to the newer build).
        Each phase is said once in the journal and kept in state.json "hold" (its reason, by when at the latest)."""
        t0 = self.clock()
        pend = st.get("pending") if isinstance(st.get("pending"), dict) and not only else {}
        seen = float(pend.get("seen") or t0) if not only else t0 - self.settle_s     # (an adapter rebuild: no settling)
        behind = min(float(pend.get("behind") or seen), seen) if not only else t0
        urgent, urgent_at, asked_at = "", None, None
        back = not only and self.older(build, sha)
        fix = False                      # (this build is itself a fix: only then does fix_since count)
        heard, silent_since = False, None    # (has the station answered a look of this wait)
        traffic_at = None                # (since when radio traffic alone has been on)
        calls_said, pages_said = (0, -1e18), ([], -1e18)      # (the station's last word, and when)
        was = st.get("hold") if isinstance(st.get("hold"), dict) else {}      # (a run before this one: the same wait)
        since = float(was["since"]) if was.get("for") == tag and float(was.get("until") or 0) > t0 else t0
        spent: dict[str, float] = {}
        noted: set[str] = set()
        ahead: set[str] = set()          # newer hub builds after the staged one, not chased once late
        phase, why, prev, hold = "", "", t0, {"hard": [], "stt": 0, "text": ""}
        saved_ph, saved, said = "", -1e18, -1e18
        while True:
            now = self.clock()
            if phase:
                spent[phase] = spent.get(phase, 0.0) + now - prev
                if phase in ("turn", "call"):
                    self.turn_waited += now - prev
            prev = now
            # sizeup-station autoupdate off (or [station] auto_update = false) while it waits: nothing switches
            self._settings = None
            paused = paused_reason(self.settings())
            if paused:
                self.note(f"auto-update: {tag}: not switching: {paused}")
                self.save(st, state="paused", current=build, paused=paused, hold=None, pending=None)
                return False, {"waited": now - t0}
            late = now - behind >= self.ceiling_s
            # the hub moved on: wait for the newer one instead. Once late, a newer build AFTER the staged one isn't
            # chased (the staged one goes first); the hub going back (to this station's build) or elsewhere still
            # stops this switch
            w = self.read_want() if not only else ""
            chase = phase in ("turn", "call")     # (that can hold it for hours: always the newest build then)
            if w and not same_build(w, want) and (chase or not (late and w in ahead)):
                if late and not chase and not same_build(w, build) and self.descends(w, sha):
                    ahead.add(w)
                    self.note(f"auto-update: {tag}: the hub moved on to {short(w)}: {_mins(now - behind)} behind, "
                              f"so {short(sha)} (staged) goes first")
                else:
                    if same_build(w, build):
                        said = f"the hub went back to {short(w)}, the build this station runs: not switching"
                    elif late and not chase:
                        said = f"the hub moved to {short(w)}, not a build after {short(sha)}: not switching to it"
                    else:
                        said = (f"the hub moved on to {short(w)} while this waited: {short(want)} skipped, "
                                "one switch to the newer one")
                    self.note(f"auto-update: {tag}: {said}")
                    self.save(st, state="behind", current=build, hold=None)
                    return False, {"waited": now - t0}
            if urgent_at is None:
                urgent = self.asked_now() if phase else self.urgent(build, sha)    # (git: on the first look only)
                if back and not urgent.startswith("urgent"):
                    urgent = "the hub went back to an older build"
                if urgent:
                    urgent_at = now
                    self.note(f"auto-update: {tag}: {urgent}: no settling, no waiting for the queue")
                    fix = not only and (back or urgent.startswith("urgent"))
                if not phase:            # (fixes in a row share one limit; any other build ends it)
                    self.fix_since = (now if self.fix_since is None else self.fix_since) if fix else None
            if asked_at is None and self.asked_now():
                asked_at, urgent_at = now, now if urgent_at is None else urgent_at
            if urgent_at is not None or late or now - seen >= self.settle_s:
                hold = self.hold()
                if not hold.get("silent"):
                    heard = True
                elif silent_since is None:
                    silent_since = now
                if "calls" in hold:
                    calls_said = (hold["calls"], now)
                elif hold.get("silent") and now - calls_said[1] < NO_WORD_S:
                    hold = dict(hold, calls=calls_said[0])
                pages = [h for h in hold["hard"] if h.startswith("page on ")]
                if pages:
                    pages_said = (pages, now)
                elif hold.get("silent") and now - pages_said[1] < NO_WORD_S:
                    hold = dict(hold, hard=pages_said[0])
                if not hold["hard"] or pages or hold.get("calls"):
                    traffic_at = None
                elif traffic_at is None:
                    traffic_at = now
            ph, why = moment(now, seen, behind, hold, urgent_at, settle_s=self.settle_s, ceiling_s=self.ceiling_s,
                             quiet_max_s=self.quiet_max_s, asked_at=asked_at,
                             fix_at=self.fix_since if fix else None, traffic_at=traffic_at)
            # never asked yet: a call or a page may be on (a service that stays down holds it NO_WORD_S only)
            if not ph and not heard and asked_at is None and silent_since is not None and now - silent_since < NO_WORD_S:
                ph, why = "busy", "no word from the station yet"
            stuck = f"; stuck, not waited for: {', '.join(hold['stuck'])}" if hold.get("stuck") else ""
            if not ph:                                       # (last, so a turn is asked for only by who is ready)
                ph, not_yet = self.read_turn(sha)
                if not ph:
                    break
                why = not_yet
                if self.turn_waited >= TURN_WAIT_S:
                    self.note(f"auto-update: {tag}: still waiting for its turn ({why}): going on at the next check")
                    self.save(st, state="behind", current=build, hold=None)
                    return False, {"waited": now - t0}
            why += stuck
            # the journal: each reason the first time, then where it stands every NOTE_S (a carrier coming and going
            # every few seconds is not a line each time); state.json: a change of reason, at most every 15 s
            if ph not in noted or now - said >= NOTE_S:
                self.note(f"auto-update: {tag}: {'still ' if ph in noted else ''}waiting ({ph}): {why}")
                noted.add(ph)
                said = now
            until = now + 3600.0 if ph in ("call", "turn") else max(behind + self.ceiling_s, t0) + self.quiet_max_s
            held_by = {"phase": ph, "why": public(why)[:200], "since": since, "until": until, "behind": behind, "for": tag}
            if ph == "call" and only:     # (an adapter's change never holds the lock for a call: an urgent build may come)
                self.note(f"auto-update: {tag}: {why}: the timer's next run tries again")
                self.save(st, hold=held_by, adapter_waiting=True)
                return False, {"waited": now - t0}
            if not saved_ph or (ph != saved_ph and now - saved >= 15) or now - saved >= HOLD_SAVE_S:
                self.save(st, hold=held_by)
                saved_ph, saved = ph, now
            phase = ph
            if ph == "call" and self.turn_waited >= TURN_WAIT_S:     # (its unit has 3 h: the timer's next run waits on)
                self.save(st, hold=held_by)
                return False, {"waited": now - t0}
            self.sleep(SETTLE_POLL_S if ph == "settle" else QUIET_POLL_S)
        self.p.now_mark.unlink(missing_ok=True)
        why += stuck
        self.fix_since = None            # (switching: the next fix has its own limit)
        st.pop("adapter_waiting", None)
        if hold.get("calls"):
            hold = dict(hold, text=", ".join(x for x in ("an open call of ours", hold.get("text")) if x))
        waited = self.clock() - t0
        held = ", ".join(f"{k} {_mins(v)}" for k, v in spent.items() if v >= 1)
        skipped = [short(x) for x in pend.get("skipped") or []]
        self.note(f"auto-update: {tag}: switching after {_mins(waited)}"
                  + (f" ({held})" if held else "") + f": {why}"
                  + (f"; at the switch: {hold['text']}" if hold.get("text") else "")
                  + (f"; {len(skipped)} hub build(s) in between skipped: {', '.join(skipped)}" if skipped else ""))
        return True, {"waited": waited, "held": held, "why": why, "busy": hold.get("text") or "",
                      "stt": hold.get("stt", 0), "skipped": skipped}

    def ran_before(self, sha: str) -> bool:
        return any(same_build(self.build_of(name), sha) for name in self.history())

    def older(self, build: str, sha: str) -> bool:
        """The hub went back: sha is from before build on main. Where git can't tell: a build this station ran before."""
        if not norm(build) or same_build(build, sha):
            return False
        if FULL_SHA.fullmatch(build):
            if self.is_ancestor(build, sha):
                return False
            if self.is_ancestor(sha, build):
                return True
        return self.ran_before(sha)

    def descends(self, w: str, sha: str) -> bool:
        """The hub's build w comes after sha on main (fetched first, briefly, when this clone doesn't have it yet). A
        fetch that fails (the network down): taken as after it, so the staged build, checked already, still goes; the
        newer one is just not chased."""
        if not self.git("rev-parse", "--verify", "--quiet", f"{w}^{{commit}}", check=False):
            try:
                self.git("fetch", "--force", "origin", f"+refs/heads/{MAIN}:refs/remotes/origin/{MAIN}", timeout=60)
            except (StepError, subprocess.TimeoutExpired, OSError) as e:
                self.note(f"auto-update: can't look up the hub's {short(w)} ({e}): switching to the staged build")
                return True
        full = self.git("rev-parse", "--verify", "--quiet", f"{w}^{{commit}}", check=False)
        return bool(full) and self.is_ancestor(sha, full)

    def _interrupted(self, st: dict) -> None:
        """A run that stopped half-way (reboot, killed): keep the new release only if it is healthy."""
        name, build = self.current()
        frm, to = st.get("from", ""), st.get("to", "")
        if not (same_build(build, to) and frm and frm != name):
            self.save(st, state="current" if name else "", current=build)
            return
        why = self.healthy(build)
        if not why:
            self.result(f"update {short(frm)} -> {short(to)}: interrupted, but {short(to)} runs fine")
            self.save(st, state="current", current=build)
            return
        back = self._switch_back(frm, name)
        if same_build(self.build_of(frm), to) and st.get("adapter_to"):     # an adapter-only rebuild (#301)
            self.adapter_failed(st, str(st["adapter_to"]), f"interrupted; then {why}", build)
        elif (c := (self.release_adapter(name) or {}).get("commit")) and not back \
                and not self._try_plain(st, frm, build, name):
            # sizeup's own release came up without the adapter: the adapter is what didn't (#301)
            self.adapter_failed(st, c, f"interrupted; then {why}; {short(build)} runs without it", build)
            self.result(f"update {short(frm)} -> {short(to)}: interrupted, unhealthy with the adapter ({why}): "
                        f"{short(build)} runs without it", detail=f"adapter {c[:7]} not tried again until its ref moves")
            self.save(st, state="current", current=build)
            return
        else:
            self._failed(st, to, f"interrupted; then {why}")
        self.result(f"update {short(frm)} -> {short(to)}: interrupted and unhealthy ({why}): back on {short(frm)}: "
                    + ("ok" if not back else f"FAILED: {back}"))
        self.save(st, state="failed", current=self.current()[1])

    def _try_plain(self, st: dict, back_to: str, sha: str, failed_rel: str) -> str:
        """releases/<sha>-a<c> didn't come up (we're back on back_to): the same sizeup WITHOUT the adapter, before sha is
        blamed. "" when it answers (it runs now); else why not (and back on back_to again)."""
        self.note(f"auto-update: {failed_rel} didn't come up: trying {short(sha)} without the adapter")
        try:
            self.clean_base(sha, st)
            self.activate(sha, back_to)
            why = self.healthy(sha)
        except StepError as e:
            why = str(e)[:300]
        if why:
            back = self._switch_back(back_to, sha)
            return why + (f"; going back: {back}" if back else "")
        return ""

    def _switch_back(self, name: str, leaving: str) -> str:
        """Back to release NAME (a rename and a restart: nothing rebuilt): "" when it answers."""
        try:
            self.activate(name, leaving)
        except StepError as e:
            return str(e)[:300]
        return self.healthy(self.build_of(name) or name)

    def update(self, st: dict, name: str, build: str, want: str,
               adapter: tuple[dict | None, str] | None = None) -> int:
        """To the hub's build want, side by side. adapter: (settings, commit) for a rebuild of the running build
        with another incident-source adapter commit (or none: (None, "")); None: a sizeup update, which keeps the
        adapter set up (pick_adapter)."""
        t0 = self.clock()
        only = adapter is not None
        have = self.release_adapter(name)
        have_c = (have or {}).get("commit", "")
        if only:
            ad, ac = adapter
            tag = f"adapter rebuild of {short(build)}"             # (public: no repo, no commit)
            self.note(f"auto-update: {tag}: adapter {repo_name((ad or have or {}).get('repo'))} "
                      f"{have_c[:7] or 'none'} -> {ac[:7] or 'none'}")
            last = {"at": t0, "from": build, "to": build, "adapter": ac[:12], "adapter_from": have_c[:12]}
            self.save(st, state="updating", phase="build", to=build, paused="", adapter_to=ac, **{"from": name})
            sha = build
        else:
            tag = f"update {short(build)} -> {short(want)}"
            last = {"at": t0, "from": build, "to": want}
            self.save(st, state="updating", phase="build", to=want, hub=want, paused="", adapter_to="",
                      **{"from": name})
            try:
                self.git("fetch", "--force", "origin", f"+refs/heads/{MAIN}:refs/remotes/origin/{MAIN}")
            except (StepError, subprocess.TimeoutExpired, OSError) as e:     # (git() makes the last two StepErrors)
                self.result(f"{tag}: can't fetch ({e}): staying on {short(build)}; trying again at the next check")
                self.save(st, state="behind", current=build, last=dict(last, result="no fetch", why=str(e)[:300]))
                return 1
            sha = self.git("rev-parse", "--verify", "--quiet", f"{want}^{{commit}}", check=False)
            on_main = bool(sha) and self.is_ancestor(sha, f"refs/remotes/origin/{MAIN}")
            if not on_main:
                why = f"not on origin/{MAIN}" if sha else "no such commit in the repository"
                self._failed(st, sha or want, why)
                self.result(f"{tag}: refused: {short(want)} is {why} (the station only runs what {MAIN} has)")
                self.save(st, state="failed", current=build, last=dict(last, result="refused", why=why))
                return 1
            last["to"] = sha
            ad, ac, known = self.pick_adapter(st, name)
            self.save(st, to=sha, adapter_to=ac or known)
            if build and FULL_SHA.fullmatch(build) and (ac or known) == have_c \
                    and not runtime_changes(self.changed(build, sha)):
                eq = dict(st.get("equivalent") or {}) if isinstance(st.get("equivalent"), dict) else {}
                eq[sha] = build
                st["equivalent"] = dict(list(eq.items())[-KEEP_EQUIVALENT:])
                self.result(f"{tag}: nothing the station runs changed (docs, tests, CI, the hub's files): "
                            f"no restart; up to date")
                self.save(st, state="current", current=build, hub=want,
                          last=dict(last, result="no runtime change", why="", seconds=0))
                return 0
        n = 1 if only else self._attempt(st, sha)
        self.note(f"auto-update: {tag}: building the release beside the running one"
                  + ("" if only else f" (try {n} of {MAX_STAGES})"))
        try:
            self.stage(sha)
        except (StepError, OSError) as e:
            return self._not_built(st, e, tag, sha, build, n, only, last)
        # The adapter: never in the way of a sizeup update. The commit at its ref, else the one that runs (its wheels are
        # cached), else none (the paging decoder is the primary meanwhile, #297); each failure only in adapter.failed.
        target, said = sha, []
        tries = ([ac] if ac else []) if only else list(dict.fromkeys(c for c in (ac, known) if c))
        for c in tries:
            self.adapter_attempt(st, c)
            try:
                target = self.build_adapter(sha, ad, c, st)
                self.adapter_rec(st)["retry"].pop(c, None)
                break
            except (StepError, OSError) as e:
                said.append(self.adapter_fail(st, c, e, sha))
                self.note(f"auto-update: {said[-1]}")
        if only and ac and target == sha:
            self.result(f"{tag}: not switched: the adapter didn't build; still on {short(build)}",
                        detail="; ".join(said))
            self.save(st, state="current", current=build,
                      last=dict(last, result="adapter not built", why="the adapter didn't build",
                                adapter_why="; ".join(said)[:300],
                                seconds=round(self.clock() - t0)))
            return 1
        if target == sha:
            try:
                self.clean_base(sha, st)
            except StepError as e:
                self.note(f"auto-update: {e}")
        got = (self.release_adapter(target) or {}).get("commit", "")
        if ad is not None or have_c:
            last.update(adapter=got[:12], adapter_from=have_c[:12])
        if said:
            last["adapter_why"] = "; ".join(said)[:300]
        st.pop("retry", None)
        staged = self.clock() - t0
        self.save(st, state="deferred", to_release=target)
        go, how = self.pick_moment(st, tag, build, want, sha, only)
        if not go:
            return 0                     # the hub moved on while this waited: run() goes on to the newer build
        waited = how["waited"]
        self._settings = None
        paused = paused_reason(self.settings())
        if paused:                       # (sizeup-station autoupdate off at the last moment: nothing switches)
            self.note(f"auto-update: {tag}: not switching: {paused}")
            self.save(st, state="paused", current=build, paused=paused, hold=None, pending=None)
            return 0
        before = self.radios_ok()
        t1 = self.clock()
        last["switch_at"] = round(t1, 1)            # (the hub holds its dispatch coverage alert from here: health.py)
        self.save(st, state="updating", phase="switch", hold=None)
        try:
            self.activate(target, name)
            why = self.healthy(sha)
        except StepError as e:
            why = str(e)[:300]
        up = self.clock() - t1
        if not why:
            radios = self.radios_back(before, t1)
            self.prune()
            win = self.windows()
            secs = self.clock() - t0
            gap = f"web back {up:.0f} s after the switch" + (f", radios {radios:.0f} s" if radios is not None else "")
            self.result(f"{tag}: ok in {secs:.0f} s (built {staged:.0f} s, waited {_mins(waited)} for a quiet moment"
                        + (f"; {len(how['skipped'])} hub build(s) in between skipped" if how.get("skipped") else "")
                        + f"; {gap})" + (f" · {win}" if win else "")
                        + ((" · the adapter's newer commit didn't build; " + ("the one before runs" if got else
                                                                            "running without it"))
                           if last.get("adapter_why") else ""),
                        detail="; ".join(x for x in (
                            quiet_words(how),
                            f"{last['adapter_why']}; adapter {got[:7] or 'none'} runs" if last.get("adapter_why") else "") if x))
            self.save(st, state="current", current=sha, windows=win, **({} if only else {"hub": want, "pending": None}),
                      last=dict(last, result="ok", why="", seconds=round(secs), staged_s=round(staged),
                                waited_s=round(waited), held=how.get("held") or "", went=public(how["why"])[:200],
                                stt_at_switch=how.get("stt", 0), skipped=how.get("skipped") or [], up_s=round(up, 1),
                                radios_s=None if radios is None else round(radios, 1)))
            return 0
        back = self._switch_back(name, target)
        if not only and target != sha and not back:
            # the release with the adapter didn't come up: sizeup's own without it, before sizeup is blamed (#301)
            c = (self.release_adapter(target) or {}).get("commit", "")
            plain = self._try_plain(st, name, sha, target)
            if not plain:
                self.adapter_failed(st, c, f"the release with it didn't come up ({why})", sha)
                self.prune()
                secs = self.clock() - t0
                self.result(f"{tag}: ok in {secs:.0f} s without the adapter (with it: {public(why)})",
                            detail=f"adapter {c[:7]} not tried again until its ref moves")
                self.save(st, state="current", current=sha, hub=want, pending=None,
                          last=dict(last, result="ok", adapter="", adapter_why=f"adapter {c[:7]}: {why}"[:300],
                                    why="", seconds=round(secs)))
                return 0
            why += f"; without the adapter too: {plain}"
        if only:
            if ac:
                self.adapter_failed(st, ac, why, sha)
            again = "not trying that adapter commit again until its ref moves" if ac else "trying again at the next check"
        else:
            self._failed(st, sha, why)
            again = f"not trying {short(sha)} again until the hub moves on"
        secs = self.clock() - t0
        self.result(f"{tag}: FAILED ({why}): back on {short(build)}"
                    + f": {'ok' if not back else 'FAILED TOO: ' + back}; {again}",
                    detail="; ".join(x for x in (f"adapter {ac[:7]} failed" if only and ac else "",
                                                 f"adapter {have_c[:7]} runs" if have_c else "") if x))
        self.save(st, state="current" if only else "failed", current=self.current()[1] or build,
                  last=dict(last, result="rolled back" if not back else "rollback failed",
                            why=why + ("" if not back else f"; going back: {back}"), seconds=round(secs)))
        return 1

    def _not_built(self, st: dict, e: Exception, tag: str, sha: str, build: str, n: int, only: bool,
                   last: dict) -> int:
        """sizeup's release couldn't be built or failed its own preflight: nothing switched."""
        secs = round(self.clock() - t0) if (t0 := last.get("at")) else 0
        preflight = isinstance(e, StepError) and e.code == PREFLIGHT_EXIT
        why_e = str(e) if isinstance(e, StepError) else f"{type(e).__name__}: {e}"
        if only:
            self.result(f"{tag}: not built ({why_e}); still on {short(build)}; trying again at the next check")
            self.save(st, state="current", current=build,
                      last=dict(last, result="build failed, will retry", why=why_e[:300], seconds=secs))
            return 1
        if preflight or n >= MAX_STAGES:
            why = (f"preflight: {why_e}" if preflight else f"couldn't build it {n} times: {why_e}")[:300]
            self._failed(st, sha, why)
            st.pop("retry", None)
            self.result(f"{tag}: not switched ({why}); still on {short(build)}; not trying {short(sha)} again "
                        "until the hub moves on")
            self.save(st, state="failed", current=build,
                      last=dict(last, result="preflight failed" if preflight else "build failed", why=why, seconds=secs))
            return 1
        st["retry"][sha]["why"] = why_e[:200]
        at = _clock(st["retry"][sha]["next_at"])
        self.result(f"{tag}: couldn't build it yet ({why_e}); still on {short(build)}; trying again after {at} "
                    f"(try {n} of {MAX_STAGES})")
        self.save(st, state="behind", current=build,
                  last=dict(last, result="build failed, will retry", why=why_e[:300], seconds=secs))
        return 1

    def changed(self, a: str, b: str) -> list[str]:
        """The paths that differ between two commits (unknown: one that isn't there = everything)."""
        try:
            return [f for f in self.git("diff", "--name-only", a, b).splitlines() if f.strip()]
        except StepError:
            return ["?"]

    def is_ancestor(self, sha: str, ref: str) -> bool:
        try:
            self.git("merge-base", "--is-ancestor", sha, ref)
            return True
        except StepError:
            return False

    def prune(self) -> list[str]:
        """Keep KEEP_RELEASES releases (the current one and the last ones switched to); remove the
        rest, the builds none of the kept ones use, and leftovers of an interrupted stage."""
        name = self.current()[0]
        if not name:
            return []
        gone = prune_plan(self.releases(), self.history(), name)
        for r in gone:
            shutil.rmtree(self.p.releases / r, ignore_errors=True)
        for d in self.p.releases.glob(".staging-*"):
            shutil.rmtree(d, ignore_errors=True)
        used = set()
        for r in self.releases():
            for line in (self.p.releases / r / "BUILDS").read_text().splitlines() \
                    if (self.p.releases / r / "BUILDS").is_file() else []:
                used.add(os.path.realpath(line.partition("=")[2].strip()))
        for link in ("rtl-sdr", "trunk-recorder", "whisper"):
            used.add(os.path.realpath(self.p.opt / link))
        if self.p.builds.is_dir():
            for d in self.p.builds.iterdir():
                if d.is_dir() and os.path.realpath(d) not in used:
                    shutil.rmtree(d, ignore_errors=True)
                    gone.append(f"builds/{d.name}")
        legacy = (self.p.releases / ".legacy")
        if legacy.is_file() and legacy.read_text().strip() not in self.releases():
            # the release made from the checkout that ran before releases is gone: so can that be
            for old in (self.p.opt / "app", self.p.opt / "venv"):
                if old.is_dir() and not old.is_symlink():
                    shutil.rmtree(old, ignore_errors=True)
                    gone.append(old.name)
            legacy.unlink(missing_ok=True)
        # the adapter's cached wheels (#301): only the commits a kept release has, and the one at its ref now
        if self.p.adapter_wheels.is_dir():
            keep = {(self.release_adapter(r) or {}).get("commit", "") for r in self.releases()}
            keep.add(str((self.load().get("adapter") or {}).get("remote") or ""))
            for d in self.p.adapter_wheels.iterdir():
                if d.name.split("-", 1)[0] not in keep:
                    shutil.rmtree(d, ignore_errors=True)
                    gone.append(f"adapter-wheels/{d.name[:12]}")
        hist = [h for h in self.history() if h in self.releases()]
        try:
            (self.p.releases / ".history").write_text("".join(f"{h}\n" for h in hist[-50:]))
        except OSError:
            pass
        if gone:
            self.note(f"auto-update: pruned {', '.join(gone)}")
        return gone

    def rollback(self, force: bool = False) -> int:
        """sizeup-station rollback: back to the release that ran before; the one left is not tried again until the hub
        moves on (or, the same sizeup with another adapter commit, that adapter commit until its ref moves)."""
        st = self.load()
        name, build = self.current()
        prev = self.previous()
        if not prev:
            print("No earlier release to go back to.", file=sys.stderr)
            return 1
        to_ad = (self.release_adapter(prev) or {}).get("commit", "")
        ad = self.adapter()
        if to_ad and (not ad or ad.get("why")) and not force:
            print(f"Release {prev} has the incident-source adapter ({to_ad[:7]}), which isn't set up now: the next check "
                  "would take it out again. Set it up first (sudo sizeup-station adapter setup), then roll back; or "
                  "sudo sizeup-station rollback --force (the next check removes the adapter).", file=sys.stderr)
            return 1
        why = self._switch_back(prev, name)
        new = self.current()[1]
        left = (self.release_adapter(name) or {}).get("commit", "")
        if same_build(build, self.build_of(prev)):
            if left and left != to_ad:          # the same sizeup, another adapter: that adapter commit is the one left
                self.adapter_failed(st, left, "rolled back by hand (sizeup-station rollback)", build)
        else:
            self._failed(st, build, "rolled back by hand (sizeup-station rollback)")
        self.result(f"rollback {short(build)} -> {short(new)}: " + ("ok" if not why else f"FAILED: {why}"))
        self.save(st, state="failed", current=new,
                  last={"at": self.clock(), "from": build, "to": new, "result": "rolled back by hand", "why": why})
        return 0 if not why else 1

    def windows(self) -> str:
        """WSL: C:\\ProgramData\\sizeup\\*.ps1 like the current release's deploy/station/windows/ (copied
        over when they differ), else WINDOWS_STALE. "" when they match or this isn't WSL."""
        if not self.is_wsl() or not self.p.windows.is_dir():
            return ""
        stale = []
        for src in sorted((self.p.current / "deploy" / "station" / "windows").glob("*.ps1")):
            dst = self.p.windows / src.name
            if same_text(src, dst):
                continue
            tmp = dst.with_name(f".{dst.name}.tmp")
            try:
                shutil.copyfile(src, tmp)
                os.replace(tmp, dst)               # (a task starting now sees the old one or the new one)
                self.note(f"auto-update: refreshed {dst}")
                continue
            except OSError as e:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                self.note(f"auto-update: can't write {dst}: {e}")
            stale.append(src.name)
        return f"{WINDOWS_STALE} ({', '.join(stale)})" if stale else ""

    # -- what people read (sizeup-station status / doctor) ---------------------------------------------------

    def report(self) -> dict:
        st = self.load()
        for k in ("last", "failed", "retry", "equivalent"):          # (one shape, whatever an older run wrote)
            if k in st and not isinstance(st[k], dict):
                st[k] = {}
        name, build = self.current()
        want = self.read_want()
        paused = paused_reason(self.settings())
        d = describe(build, want, dict(st, paused=paused))
        win = st.get("windows", "") if os.geteuid() != 0 else self.windows()
        installed = self.release_adapter(name)
        ad = self.adapter()
        rec = dict(st.get("adapter") or {}) if isinstance(st.get("adapter"), dict) else {}
        if ad:
            rec.setdefault("configured", True)
            rec.setdefault("repo", repo_name(ad.get("repo")))
            if ad.get("why"):
                rec["error"] = ad["why"]
        ssm = bool(self.cred_has(SSM_KEY_ID) and self.cred_has(SSM_SECRET))
        provided = self.ssm_provided() if ssm else set()
        adapter = dict(adapter_view(installed, rec), ref=(ad or installed or {}).get("ref", ""),
                       env=[(k, self.cred_from(k, ssm, provided)) for k in (ad or {}).get("env") or []],
                       ssm_key=self.ssm_key_tail(),
                       key=os.path.isfile(self.p.adapter_key), sources=(installed or {}).get("sources") or [],
                       key_open=self.key_open(), dropin=self.dropin_problem() if os.geteuid() == 0 else "")
        missing = [k for k, has in adapter["env"] if has is False]
        if missing and adapter["state"] in ("installed", "running"):
            adapter.update(state="failing", text=adapter["text"] + f" · {', '.join(missing)} missing")
        return {"build": build, "release": name, "hub": want, "paused": paused, "record": st, "windows": win,
                "releases": self.releases(), "previous": self.previous(), "adapter": adapter, **d}


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _when(t) -> str:
    return _clock(t, "%Y-%m-%d %H:%M")


def status_lines(r: dict) -> list[str]:
    last = _dict(_dict(r.get("record")).get("last"))
    out = [f"version:   {short(r['build'])} (release {r['release'] or 'none yet: sudo sizeup-station update'})",
           f"hub:       {short(r['hub']) if r['hub'] else 'not known yet (the station passes it on once the hub answers)'}"
           f" · {r['text']}",
           f"auto-update: {'off: ' + r['paused'] if r['paused'] else 'on (follows the hub build)'}",
           f"releases:  {len(r['releases'])} kept" + (f", rollback goes to {short(r['previous'])}" if r["previous"] else "")]
    if last:
        out.append(f"last update: {_when(last.get('at'))} {short(last.get('from'))} -> {short(last.get('to'))}: "
                   f"{last.get('result', '?')}" + (f" ({last['why']})" if last.get("why") else "")
                   + (f" in {last['seconds']} s" if last.get("seconds") is not None else "")
                   + (f"; web back after {last['up_s']} s" if last.get("up_s") is not None else "")
                   + (f", radios after {last['radios_s']} s" if last.get("radios_s") is not None else ""))
        went = str(last.get("went", ""))
        if went.startswith(("still ", "a fix ")) or "stuck" in went:      # (it went ahead of something: why)
            out.append(f"went ahead:  {went}")
    if waiting := waiting_text(r.get("record")):
        out.append(f"update:    {waiting}")
    if r.get("windows"):
        out.append(f"windows:   {r['windows']}")
    ad = _dict(r.get("adapter"))
    if ad.get("state", "off") != "off":
        out.append(f"adapter:   {ad.get('text')}" + (f" (ref {ad['ref']})" if ad.get("ref") else "")
                   + (f"; sources {', '.join(ad['sources'])}" if ad.get("sources") else ""))
    return out


def doctor_lines(r: dict) -> list[str]:
    out = [f"  note  auto-update off: {r['paused']}" if r["paused"] else "  ok    auto-update on: follows the hub's build"]
    if not r["release"]:
        out.append("  FAIL  not on side-by-side releases yet: sudo sizeup-station update")
    if r["state"] == "ok":
        out.append(f"  ok    version {short(r['build'])}: the hub's")
    elif r["state"] == "failed":
        out.append(f"  FAIL  {r['text']} (journalctl -u sizeup-update; /var/log/sizeup-update.log)")
    else:
        out.append(f"  note  version: {r['text']}")
    if r["windows"]:
        out.append(f"  FAIL  {r['windows']}")
    ad = _dict(r.get("adapter"))
    if ad.get("state", "off") != "off":
        if ad["state"] == "installed":
            out.append(f"  ok    adapter {ad.get('text')}")
        elif ad["state"] == "failing":
            out.append(f"  FAIL  adapter {ad.get('text')} (journalctl -u sizeup-update)")
        else:
            out.append(f"  note  adapter {ad.get('text')} (sudo sizeup-station autoupdate now)")
        if not ad.get("key"):
            out.append("  FAIL  adapter: no deploy key: sudo sizeup-station adapter setup")
        elif ad.get("key_open"):
            out.append(f"  FAIL  adapter: {ad['key_open']}: sudo chmod 600 /etc/sizeup/adapter-deploy-key")
        if ad.get("dropin"):
            out.append(f"  FAIL  adapter: {ad['dropin']}")
        for k, has in ad.get("env") or []:
            out.append(f"  ok    {k}: from AWS SSM ({SSM_PREFIX}{k})" if has == "ssm" else f"  ok    {k} is set" if has
                       else f"  FAIL  {k} is not set: sudo sizeup-station adapter setup"
                       if has is False else f"  note  {k}: /etc/credstore not readable here")
    return out


# -- sizeup-station adapter setup | status | remove (#301) -----------------------------------------------------

def keygen(key: Path) -> None:
    """A new ed25519 key at key (root 0600) and key.pub."""
    host = os.uname().nodename.split(".")[0] or "station"
    key.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"sizeup-adapter@{host}", "-f", str(key)],
                   check=True, capture_output=True, timeout=60)


def public_key(key: Path) -> str:
    try:
        pub = key.with_name(key.name + ".pub").read_text().strip()
    except OSError:
        pub = subprocess.run(["ssh-keygen", "-y", "-f", str(key)], capture_output=True, text=True, timeout=30).stdout.strip()
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: [A-Za-z0-9@._-]+)?", pub):
        raise StepError(f"{key}.pub isn't an ed25519 public key")
    return pub


def adapter_gather(u: Updater, repo: str = "", ref: str = "", env: str | None = None,
                   ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass,
                   out: Callable[[str], None] = print) -> dict | None:
    """setup's questions, all before the update lock is taken: {repo, ref, names, values}; None (said why) if not."""
    s = u.settings()
    if str(s.get("role") or "").strip().lower() == "hub":
        out(f"Refused: {HUB_REFUSED} ([cloud] role = \"hub\" in {u.p.config}).")
        return None
    cur = u.adapter() or {}

    def pick(given: str, prompt: str, default: str, problem: Callable[[str], str]) -> str | None:
        for _ in range(3):
            v = given or ask(prompt + (f" [{default}]" if default else "") + ": ").strip() or default
            why = problem(v) if v else "required"
            if not why:
                return v
            out(f"  {why}")
            if given:
                return None
        return None

    repo = pick(repo, "Adapter repo (git@github.com:OWNER/REPO.git)", cur.get("repo", ""), adapter_repo_problem)
    if repo is None:
        return None
    ref = pick(ref, "Branch or tag", cur.get("ref") or MAIN,
               lambda v: "" if ADAPTER_REF.fullmatch(v) else "a branch or tag name")
    if ref is None:
        return None
    if env is None:
        known = ",".join(n for n in cur.get("env") or [] if n not in SSM_NAMES)   # (SSM's key: asked below)
        env = ask(f"Credential names, comma-separated [{known}]: ").strip() or known
    names = list(dict.fromkeys(n.strip() for n in env.split(",") if n.strip()))
    bad = [p for p in map(env_problem, names) if p]
    if bad:
        out("  " + "; ".join(bad))
        return None
    values, remove = {}, set()
    ssm_names = list(SSM_NAMES)
    names = [n for n in names if n not in ssm_names]
    if names:
        # the credentials may live in AWS SSM, /sizeup-station/adapter/<NAME>, read with a station-only key kept here
        # (sizeup/cloud/adapterssm.py); a value set here too stays the fallback while SSM can't be reached
        had = all(u.cred_has(n) for n in (SSM_KEY_ID, SSM_SECRET))
        try:                                     # (no answer at all, e.g. answers piped in by a script: as before)
            a = ask(f"Read them from AWS SSM ({SSM_PREFIX}NAME)? [{'Y/n' if had else 'y/N'}]: ").strip().lower()
        except EOFError:
            a = ""
        if a in ("y", "yes") or (had and a not in ("n", "no")):
            ssm = adapter_gather_ssm(u, ask, secret, out, names)
            if ssm is None:
                return None
            values.update(ssm)
            out(f"  from SSM: {', '.join(SSM_PREFIX + n for n in names)} where it has one; a name it has no parameter "
                "for (e.g. the user) is read here. While SSM can't be read the adapter waits rather than try an old "
                "password.")
            local = [n for n in names if SSM_REMOVABLE.fullmatch(n) and u.cred_has(n)]     # passwords only
            if local:
                try:
                    a = ask(f"Remove the copy kept here of {', '.join(local)} (SSM has it)? [Y/n]: ").strip().lower()
                except EOFError:
                    a = "n"                      # (no answer: nothing removed)
                if a not in ("n", "no"):
                    remove = set(local)
            names = names + ssm_names
    for k in names:
        if k in ssm_names or k in remove:
            continue
        has = u.cred_has(k)
        for _ in range(3):
            v = secret(f"{k} (hidden" + ("; Enter keeps it" if has else "") + "): ")
            if not v:
                if not has:
                    out(f"  {k}: not set")
                break
            if any(c in v for c in "\n\r\0"):
                out("  one line, please")
                continue
            values[k] = v
            break
    return {"repo": repo, "ref": ref, "names": names, "values": values, "old": set(cur.get("env") or []) - set(names),
            "remove": remove}


def adapter_gather_ssm(u: Updater, ask: Callable[[str], str], secret: Callable[[str], str],
                       out: Callable[[str], None], names: list[str] = ()) -> dict | None:
    """setup's SSM answers: the region and the station's access key (the sizeup-station-adapter IAM user's), each
    checked, the key hidden; Enter keeps what's stored. A new pair (or region) must read one of the adapter's
    parameters (u.ssm_check: one signed GetParameter, the version only) or nothing is saved. {NAME: value} of those
    given; None (said why) if not."""
    got = {}
    for k, prompt, hidden in ((SSM_REGION, "AWS region", False),
                              (SSM_KEY_ID, "Station access key id", True),
                              (SSM_SECRET, "Station secret access key", True)):
        has = u.cred_has(k)
        default = "" if has else SSM_DEFAULT_REGION if k == SSM_REGION else ""
        for _ in range(3):
            if hidden:
                v = secret(f"{prompt} ({k}, hidden" + ("; Enter keeps it" if has else "") + "): ").strip()
            else:
                v = ask(f"{prompt} [{'Enter keeps it' if has else default}]: ").strip() or default
            if not v and has:
                break
            rx, want = SSM_CHECKS[k]
            why = ("" if rx.fullmatch(v) else want) if v else "required"
            if not why:
                got[k] = v
                break
            out(f"  {k}: {why}")
        else:
            out("  SSM not set up: nothing changed")
            return None
    if got:
        def now(k: str) -> str:
            if k in got:
                return got[k]
            try:
                return u.cred_file(k).read_text().strip()
            except OSError:
                return ""
        name = next((n for n in names if SSM_REMOVABLE.fullmatch(n)), names[0] if names else "")
        why = u.ssm_check(now(SSM_KEY_ID), now(SSM_SECRET), now(SSM_REGION) or SSM_DEFAULT_REGION, name) if name \
            else "not checked: no credential names"
        if why.startswith("not checked"):
            out(f"  SSM key {why}")
        elif why:
            out(f"  SSM key refused reading {SSM_PREFIX}{name}: {why}. Nothing changed (a wrong key id: "
                "UnrecognizedClientException; a wrong secret or the clock off: InvalidSignatureException).")
            return None
        else:
            out(f"  SSM key ok: it reads {SSM_PREFIX}{name}")
    return got


def adapter_setup(u: Updater, repo: str = "", ref: str = "", env: str | None = None, check: bool = True,
                  ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass,
                  out: Callable[[str], None] = print, make_key: Callable[[Path], None] = keygen,
                  reach: Callable[[dict], str] | None = None, given: dict | None = None) -> int:
    """sudo sizeup-station adapter setup: the deploy key (only its public half is printed), the repo and ref, the
    credentials (hidden; root-only files handed to the station service by LoadCredential=, never its environment),
    [adapter] in the config (now, or at the next update). 0 = saved. given: adapter_gather's answers (asked already)."""
    g = given or adapter_gather(u, repo, ref, env, ask, secret, out)
    if g is None:
        return 2
    repo, ref, names = g["repo"], g["ref"], g["names"]
    key = u.p.adapter_key
    if not os.path.isfile(key):
        make_key(key)
    os.chmod(key, 0o600)
    if os.geteuid() == 0:
        os.chown(key, 0, 0)
    pub = public_key(key)
    try:                                         # GitHub's host key pinned (a station installed from a folder has none)
        kh = u.p.known_hosts.read_text() if os.path.isfile(u.p.known_hosts) else ""
        if GITHUB_HOSTKEY not in kh:
            with u.p.known_hosts.open("a") as f:
                f.write(("" if not kh or kh.endswith("\n") else "\n") + GITHUB_HOSTKEY + "\n")
            os.chmod(u.p.known_hosts, 0o644)
    except OSError as e:
        out(f"  {u.p.known_hosts}: {type(e).__name__}")
    slug = github_slug(repo)
    host = os.uname().nodename.split(".")[0] or "station"
    out("")
    out("Deploy key (public, read-only). On your Mac:")
    if slug:
        out(f"  echo '{pub}' | gh repo deploy-key add - -R {slug} --title 'sizeup station {host}'")
    else:
        out(f"  {pub}")
        out("  (add it to the repo as a read-only deploy key)")
    out("")
    remove = set(g.get("remove") or ())          # values kept here that SSM now holds: out of the credstore
    changed = bool(g["values"] or g["old"] or remove)
    try:
        u.write_creds(g["values"], drop=g["old"] | remove)
    except StepError as e:
        out(f"credentials: {e}")
        return 1
    u.drop_env(set(names) | g["old"])           # (kept in station.env before LoadCredential=: out of the environment)
    g["values"].clear()
    u.p.adapter_pending.write_text(json.dumps({"repo": repo, "ref": ref, "env": names}, indent=1) + "\n")
    u.p.adapter_pending.chmod(0o644)
    rc, said = u.configupdate()
    for line in said.splitlines():
        if line.startswith("adapter"):
            out(f"config: {line}")
    if rc != 0:
        out(f"config: not changed ({said.splitlines()[-1] if said else '?'}); the updater uses the saved setup")
    u._settings = None
    if check:
        reach = reach or (lambda a: u.adapter_reach(a))
        a = u.adapter()
        while True:
            why = reach(a)
            if not why:
                out(f"Access: ok ({repo_name(repo)} {ref})")
                break
            out(f"Access: {why}")
            if ask("Press Enter once the key is added on GitHub (s to skip): ").strip().lower() == "s":
                break
    if changed and u.release_adapter(u.current()[0]) is not None:
        u.systemctl("try-restart", "sizeup-station.service")    # (credentials are loaded at the service's start)
        out("sizeup-station restarted with the new credentials.")
    out("Saved. Installed at the next update check (sudo sizeup-station autoupdate now).")
    return 0


def adapter_remove(u: Updater, yes: bool = False, ask: Callable[[str], str] = input,
                   out: Callable[[str], None] = print) -> int:
    """sudo sizeup-station adapter remove: the key, its credentials, [adapter]; the next update runs without it."""
    cur = u.adapter() or {}
    if not cur and not u.release_adapter(u.current()[0]):
        out("No adapter set up.")
        return 0
    if not yes and ask(f"Remove the adapter {repo_name(cur.get('repo'))} (key, credentials, config)? [y/N] ").strip().lower() != "y":
        out("Nothing changed.")
        return 1
    names = set(cur.get("env") or [])
    # the drop-in first (and systemd told), only then the files: a service never asked for a file that's gone
    u.p.dropin.unlink(missing_ok=True)
    if not u.systemctl("daemon-reload"):
        out("systemctl daemon-reload failed: the credentials are left in place; run this again")
        return 1
    for n in u.cred_names():
        u.cred_file(n).unlink(missing_ok=True)
    if names:
        u.drop_env(names)
    for f in (u.p.adapter_key, u.p.adapter_key.with_name(u.p.adapter_key.name + ".pub"), u.p.adapter_pending):
        f.unlink(missing_ok=True)
    rc, said = u.configupdate("--remove-adapter")
    for line in said.splitlines():
        out(f"config: {line}")
    shutil.rmtree(u.p.adapter_repo, ignore_errors=True)
    shutil.rmtree(u.p.adapter_wheels, ignore_errors=True)
    try:
        u.p.credentials.rmdir()                 # (only if nothing else is in the credstore)
    except OSError:
        pass
    st = u.load()
    rec = u.adapter_rec(st)
    u.save(st, adapter={"dists": rec.get("dists") or [], "configured": False, "failed": {}, "retry": {}})
    slug = github_slug(cur.get("repo"))
    out("Removed. The next update check switches to a release without it (sudo sizeup-station autoupdate now).")
    if slug:
        out(f"On your Mac: gh repo deploy-key list -R {slug}, then gh repo deploy-key delete <id> -R {slug}")
    return 0 if rc == 0 else 1


def adapter_cli(u: Updater, a) -> int:
    sub = a.sub[0] if a.sub else "status"
    if sub == "setup":
        check = not a.no_check and sys.stdin.isatty()
        g = adapter_gather(u, a.repo, a.ref, a.env)          # (the questions first: the lock only for the writes)
        if g is None:
            return 2
        return u.locked(lambda: adapter_setup(u, check=check, given=g), busy_rc=1)
    if sub == "remove":
        return u.locked(lambda: adapter_remove(u, yes=a.yes), busy_rc=1)
    if sub == "stage" and len(a.sub) == 2:
        # install-linux.sh (an update by hand): release NAME with the adapter set up; prints the release to switch to
        def stage() -> int:
            st = u.load()
            ad, commit, known = u.pick_adapter(st, u.current()[0])
            base = name = a.sub[1]
            for c in dict.fromkeys(x for x in (commit, known) if x):
                u.adapter_attempt(st, c)
                try:
                    name = u.build_adapter(base, ad, c, st)
                    u.adapter_rec(st)["retry"].pop(c, None)
                    break
                except (StepError, OSError) as e:
                    print(u.adapter_fail(st, c, e, u.build_of(base)), file=sys.stderr)
            if name == base:
                try:
                    u.clean_base(base, st)
                except StepError as e:
                    print(e, file=sys.stderr)
            u.save(st)
            print(name)
            return 0
        return u.locked(stage, busy_rc=1)
    if sub == "status":
        r = u.report()
        ad = _dict(r.get("adapter"))
        print(f"adapter:   {ad.get('text') or 'none (sudo sizeup-station adapter setup)'}"
              + (f" (ref {ad['ref']})" if ad.get("ref") else ""))
        if ad.get("state", "off") != "off":
            print(f"key:       {'yes' if ad.get('key') else 'no'} ({u.p.adapter_key})")
            env = ad.get("env") or []
            for k, has in env:
                print(f"{k}: {'from AWS SSM' if has == 'ssm' else 'set' if has else 'not set' if has is False else '?'}")
            if any(k == SSM_KEY_ID and has for k, has in env):
                tail = ad.get("ssm_key") or "?"
                print(f"remote:    AWS SSM {SSM_PREFIX}<NAME>, station key ...{tail} (what the adapter last read: its health)")
        return 0
    print("sizeup-station adapter setup | status | remove", file=sys.stderr)
    return 2


def _env_s(name: str, default: float) -> float:
    """Seconds from the updater's environment (a systemd drop-in: CI's station test runs without settling), else
    default; anything but a number from 0 to a day: default."""
    try:
        v = float(os.environ.get(name, ""))
    except ValueError:
        return default
    return v if 0.0 <= v <= 86400.0 else default


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="autoupdate.py", description="the station follows the hub's build")
    ap.add_argument("cmd", choices=["run", "now", "status", "doctor", "on", "off", "prune", "rollback", "adapter"])
    ap.add_argument("sub", nargs="*", help="adapter: setup | status | remove | stage RELEASE")
    ap.add_argument("--quiet-max", type=float, default=QUIET_MAX_S,
                    help="seconds a page / carrier / dispatch holds an urgent or overdue switch at most")
    ap.add_argument("--health-timeout", type=float, default=HEALTH_S, help="seconds for /healthz after the switch")
    ap.add_argument("--repo", default="", help="adapter setup: the adapter repo (SSH URL)")
    ap.add_argument("--ref", default="", help="adapter setup: its branch or tag (default main)")
    ap.add_argument("--env", default=None, help="adapter setup: its credential variable names, comma-separated")
    ap.add_argument("--no-check", action="store_true", help="adapter setup: don't wait for the repo to answer")
    ap.add_argument("--yes", action="store_true", help="adapter remove: don't ask")
    ap.add_argument("--force", action="store_true", help="rollback: to a release whose adapter isn't set up now")
    a = ap.parse_args(argv)
    u = Updater(quiet_max_s=a.quiet_max, health_s=a.health_timeout, settle_s=_env_s("SIZEUP_UPDATE_SETTLE_S", SETTLE_S),
                ceiling_s=_env_s("SIZEUP_UPDATE_CEILING_S", CEILING_S))
    if a.cmd == "adapter":
        return adapter_cli(u, a)
    if a.sub:
        ap.error(f"unexpected {' '.join(a.sub)}")
    if a.cmd == "run":
        return u.run()
    if a.cmd == "now":                      # the update waiting for its moment goes now (sizeup-station autoupdate now)
        u.p.work.mkdir(parents=True, exist_ok=True)
        u.p.now_mark.touch()
        h = u.hold()
        open_ = (["an open call of ours"] if h.get("calls") else []) + h["hard"]
        if open_:
            print(f"open now: {', '.join(open_)}. Switching as asked" +
                  (f" (a busy radio: {_mins(u.quiet_max_s)} at most)" if h["hard"] else ""))
        return 0
    if a.cmd == "prune":
        def prune() -> int:
            u.prune()
            return 0
        return u.locked(prune)
    if a.cmd == "rollback":
        return u.locked(lambda: u.rollback(force=a.force))
    if a.cmd in ("on", "off"):
        s = u.settings()
        if a.cmd == "on" and s["ref"] != MAIN:
            print(f"This station runs --ref {s['ref']}. Auto-update follows the hub, which runs {MAIN}: "
                  f"sizeup-station update --ref {MAIN} first (that turns it back on).", file=sys.stderr)
            return 2
        set_kv(u.p.install_conf, "SIZEUP_AUTO_UPDATE", a.cmd)
        u._settings = None
        why = paused_reason(u.settings())
        print(f"auto-update {a.cmd}" + (f" (but still off: {why})" if a.cmd == "on" and why else ""))
        return 0
    try:
        r = u.report()
        print("\n".join(status_lines(r) if a.cmd == "status" else doctor_lines(r)))
    except Exception as e:  # noqa: BLE001 - status must never take the CLI down
        print(f"version:   ? (the updater's state can't be read: {type(e).__name__}: {e})" if a.cmd == "status"
              else f"  FAIL  the updater's state can't be read ({type(e).__name__}: {e}): /var/lib/sizeup-update/state.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
