"""The replicas verified all the time, and a task that fails said at once (sizeup/replicawatch.py, the supervisor's hooks in
sizeup/handoff.py, Settings > Station > Health's Replicas row, tools/deploy_check.py replicas). 2026-11-13: a corrupt cad.sqlite
replica sat unnoticed ~110 min, then every new task crash-looped ~35 min. No AWS: the fake S3 of tests/test_handoff.py
(conditional writes), a local fake ntfy (tests/test_alarms.py), synthetic SQLite files made corrupt on purpose."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sizeup import replicawatch as rw
from sizeup.leaderlock import S3Object
from sizeup.replicawatch import Pusher, ReplicaWatch, WatchStore, integrity
from tests.test_alarms import FakeNtfy
from tests.test_handoff import CREDS, FakeS3, Task, World, finish, no_thread_outlives_its_test, until  # noqa: F401

TOPIC = "sizeup-test-status-0000"        # made up: never a real topic
KEY = "sizeup-hub/replica-watch.json"
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _notify_stays_local(monkeypatch):
    """Pushes only ever reach the local fake ntfy, never a Tapout topic."""
    from urllib.parse import urlsplit

    import sizeup.notify as notify
    real = notify.urlopen

    def local_only(req, *a, **kw):
        assert urlsplit(req.full_url).hostname in ("127.0.0.1", "localhost"), req.full_url
        assert json.loads(req.data)["topic"] == TOPIC
        return real(req, *a, **kw)
    monkeypatch.setattr(notify, "urlopen", local_only)


@pytest.fixture
def ntfy():
    f = FakeNtfy()
    yield f
    f.close()


class Clock:
    def __init__(self, t: float = 1_763_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def make_db(path: Path, rows: int = 2000) -> Path:
    """A hub-shaped file: a radio log table with an index (made-up rows), checkpointed."""
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE transmissions(id TEXT PRIMARY KEY, start REAL, source TEXT, text TEXT)")
    con.execute("CREATE INDEX tx_start ON transmissions(start)")
    con.executemany("INSERT INTO transmissions VALUES (?,?,?,?)",
                    [(f"FG1-{i}", 1_763_000_000 + i * 7.5, "FG1", f"Engine 99 on scene, test row {i}") for i in range(rows)])
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    return path


def corrupt(path: Path, page: int = 5) -> Path:
    """A b-tree page's cell pointers overwritten: what quick_check reports as "*** in database main ***"."""
    b = bytearray(path.read_bytes())
    off = (page - 1) * 4096
    b[off + 8:off + 72] = b"\xa5" * 64
    path.write_bytes(bytes(b))
    return path


def store_for(s3: FakeS3, who: str) -> WatchStore:
    return WatchStore(S3Object("bucket", KEY, "us-east-1", endpoint="https://s3.test", send=s3.sender(who), creds=lambda: CREDS))


def watch_for(s3: FakeS3, who: str, tmp: Path, ntfy, clock=None, logs=None, **kw) -> ReplicaWatch:
    store = store_for(s3, who)
    lg = logs.append if logs is not None else (lambda m: None)
    pusher = Pusher(store, ntfy.url, TOPIC, wall=clock or time.time, log=lg)
    kw.setdefault("check", lambda p, full, cancel: integrity(p, full))
    kw.setdefault("standby_first_s", 0.0)
    kw.setdefault("follow_s", 0.2)                    # (each follower is stopped half a poll past its last: short here)
    kw.setdefault("restorer", _same_restore)          # a fresh restore gives what the followers have (standby())
    return ReplicaWatch(store, pusher, who, tmp / who / "run", tmp / who / "work", wall=clock or time.time, log=lg,
                        poll_s=0.02, **kw)


def _same_restore(db, db_path, out, cancel):
    """A fresh restore of what standby()'s followers hold (its db_path + ".sqlite": the staged file)."""
    src = Path(f"{db_path}.sqlite")
    if not src.exists():
        raise RuntimeError("no such replica in this test")
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(src, out)
    return 0x2b


class Proc:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


def standby(tmp: Path, files: dict[str, Path]) -> SimpleNamespace:
    """What the watcher reads of a standby Supervisor: its followed files, their -txid sidecars, its role."""
    d = tmp / "standby"
    d.mkdir(parents=True, exist_ok=True)
    for i, (db, src) in enumerate(files.items()):
        shutil.copy(src, d / f"{db}.sqlite")
        (d / f"{db}.sqlite-txid").write_text(f"{100 + i:016x}\n")

    def applied(out):
        try:
            return int(Path(f"{out}-txid").read_text(), 16)
        except OSError:
            return None
    return SimpleNamespace(role="standby", followers={db: Proc() for db in files}, follow_done=set(files), no_replica=set(),
                           staged=lambda db: d / f"{db}.sqlite", env=SimpleNamespace(applied=applied, db_path=lambda db: d / db))


# -- the check itself --------------------------------------------------------------------------------------------------

def test_integrity_tells_ok_corrupt_and_unreadable_apart(tmp_path):
    good = make_db(tmp_path / "good.sqlite")
    assert integrity(good) == {"ok": True, "result": "ok"} and integrity(good, full=True)["ok"] is True
    bad = corrupt(make_db(tmp_path / "bad.sqlite"))
    r = integrity(bad)
    assert r["ok"] is False and "*** in database main ***" in r["result"]
    hdr = tmp_path / "hdr.sqlite"
    hdr.write_bytes(b"\0" * 100 + good.read_bytes()[100:])
    assert integrity(hdr)["ok"] is False                       # "file is not a database": corrupt too
    before = good.read_bytes()
    assert integrity(tmp_path / "missing.sqlite")["ok"] is None    # can't open: not corruption
    integrity(good, full=True)
    assert good.read_bytes() == before                                     # read-only: untouched


def test_the_check_runs_in_a_child_process_and_says_the_same(tmp_path):
    bad = corrupt(make_db(tmp_path / "bad.sqlite"))
    r = rw.run_check(bad, full=False, timeout=60)
    assert r["ok"] is False and "in database main" in r["result"]
    assert rw.run_check(make_db(tmp_path / "good.sqlite"), full=True, timeout=60) == {"ok": True, "result": "ok"}
    t0 = time.monotonic()
    r = rw.run_check(bad, full=True, cancel=lambda: True, timeout=60)      # the role changed: killed, nothing said
    assert r.get("cancelled") and r["ok"] is None and time.monotonic() - t0 < 10


def test_a_snapshot_is_taken_only_while_the_follower_holds_still(tmp_path):
    src = make_db(tmp_path / "cad.sqlite")
    pos = iter([5, 6, 6, 6])                      # moved during the first copy, still during the second
    got = rw.snapshot(src, tmp_path / "snap" / "cad.sqlite", lambda: next(pos), sleep=lambda s: None)
    assert got == 6 and (tmp_path / "snap" / "cad.sqlite").read_bytes() == src.read_bytes()
    moving = iter(range(100))
    with pytest.raises(RuntimeError, match="kept changing"):
        rw.snapshot(src, tmp_path / "snap" / "cad.sqlite", lambda: next(moving), tries=3, sleep=lambda s: None)
    assert not (tmp_path / "snap" / "cad.sqlite").exists()
    with pytest.raises(RuntimeError, match="taking over"):                 # a takeover starting: the copy stops
        rw.snapshot(src, tmp_path / "snap" / "cad.sqlite", lambda: 1, abort=lambda: True)


# -- the standby -------------------------------------------------------------------------------------------------------

def test_the_standby_catches_a_corrupt_replica_and_pushes_once_then_ok_again(tmp_path, ntfy):
    s3, clock, logs = FakeS3(), Clock(), []
    good, bad = make_db(tmp_path / "hub.sqlite"), corrupt(make_db(tmp_path / "cad.sqlite"))
    sup = standby(tmp_path / "B", {"cad": bad, "hub": good, "audio": make_db(tmp_path / "audio.sqlite", 50)})
    w = watch_for(s3, "B", tmp_path, ntfy, clock, logs)
    out = w.standby_round(sup)
    assert out["cad"]["ok"] is False and out["hub"]["ok"] is True and out["audio"]["ok"] is True
    assert out["cad"]["by"] == "standby" and out["cad"]["txid"] == f"{0x2b:016x}" and out["cad"]["confirmed"]  # (the fresh restore's)
    assert [m["title"] for m in ntfy.got] == ["Replica corrupt: cad.sqlite"]
    assert ntfy.got[0]["priority"] == 5 and "in database main" in ntfy.got[0]["message"]
    assert any("replica check FAILED: cad.sqlite" in m for m in logs)       # the CloudWatch metric filter's line
    doc = s3.doc(KEY)
    assert doc["checks"]["cad"]["ok"] is False and "cad" in doc["failing"] and doc["checks"]["hub"]["ok"] is True
    state = json.loads((tmp_path / "B" / "run" / rw.STATE_FILE).read_text())    # what the app's Health reads
    assert state["checks"]["cad"]["ok"] is False and "cad" in state["failing"]
    assert not list((tmp_path / "B" / "work").glob("*.sqlite"))              # the copies are deleted

    clock.t += 600
    w.standby_round(sup)                                                    # still bad 10 min later: not pushed again
    assert len(ntfy.got) == 1 and any("not pushed (one replica_corrupt push per 30 min)" in m for m in logs)
    shutil.copy(good, sup.staged("cad"))                                    # fixed
    clock.t += 600
    w.standby_round(sup)
    assert [m["title"] for m in ntfy.got] == ["Replica corrupt: cad.sqlite", "Replica OK again: cad.sqlite"]
    assert s3.doc(KEY)["failing"] == {}


def test_the_standby_never_checks_a_file_its_follower_hasnt_restored_or_lost(tmp_path, ntfy):
    s3 = FakeS3()
    sup = standby(tmp_path / "B", {"cad": corrupt(make_db(tmp_path / "cad.sqlite"))})
    sup.follow_done = set()
    w = watch_for(s3, "B", tmp_path, ntfy)
    assert w.standby_round(sup) == {} and ntfy.got == []
    sup.follow_done, sup.followers["cad"] = {"cad"}, Proc(code=1)          # the follower exited: restarting
    assert w.standby_round(sup) == {} and ntfy.got == []


def test_a_standby_supervisor_runs_the_checks_and_pushes_before_any_takeover(world, tmp_path, ntfy):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path)
    b.sup.watch = watch_for(world.s3, "B", tmp_path, ntfy, leader_interval_s=0,
                            check=lambda p, full, cancel: {"ok": False, "result": "*** in database main ***"} if p.name.startswith("cad.")
                            else {"ok": True, "result": "ok"},
                            restorer=lambda db, p, out, cancel: (out.write_bytes(b"made up"), 0x2b)[1])
    b.start()
    until(lambda: len(ntfy.got) >= 1, what="the standby's push")
    assert b.sup.role == "standby" and ntfy.got[0]["title"] == "Replica corrupt: cad.sqlite"
    assert world.s3.doc()["holder"] == "A"                                   # the leader untouched
    finish(b)
    assert finish(a) == 0 and world.violations == []


# -- the leader --------------------------------------------------------------------------------------------------------

class FakeFollower:
    """`litestream restore -f` as the leader's watcher sees it: restores src into out (its -txid sidecar), runs until
    stopped; code 0 with no file: no backup (-if-replica-exists); another code: a failed restore, its stderr logged."""

    started: list = []

    def __init__(self, src: Path | None, out: Path, code=None, err: str = "", hold: bool = False,
                 apply_err: Path | None = None):
        self.pid, self.code = None, code
        out.parent.mkdir(parents=True, exist_ok=True)
        if src is not None and code is None and not hold and not Path(f"{out}-txid").exists():   # (else: resumes)
            shutil.copy(src, out)
            Path(f"{out}-txid").write_text(f"{0x2a:016x}\n")
        if err:
            Path(f"{out}.log").write_text(err)
        if apply_err is not None and code is None:    # a poll that can't apply an LTX file: part of it written
            shutil.copy(apply_err, out)
            t = Path(f"{out}-txid").stat().st_mtime_ns
            os.utime(out, ns=(t + 10**9, t + 10**9))
            Path(f"{out}.log").write_text(
                'level=ERROR msg="follow: error applying updates" err="apply ltx file (level=0): decode page: '
                'checksum mismatch" consecutive_errors=3\n')
        FakeFollower.started.append(out.name)

    def poll(self):
        return self.code

    def terminate(self):
        self.code = 0 if self.code is None else self.code

    def wait(self, timeout=None):
        return self.code


def fake_restorer(s3src: dict, calls: list | None = None):
    """`litestream restore` (no follow) as the watcher's confirm() sees it: the file "in S3" (s3src[db]) into out at
    txid 0x2b; None: no backup; an Exception: Litestream failed."""
    def restore(db, db_path, out, cancel):
        if calls is not None:
            calls.append(db)
        x = s3src.get(db)
        if isinstance(x, Exception):
            raise x
        if x is None:
            return None
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(x, out)
        return 0x2b
    return restore


def leader(tmp_path, s3, ntfy, src: dict, clock=None, logs=None, s3src: dict | None = None, **kw):
    """A watcher on an active Supervisor with FakeFollowers of src ({db: path | None (no backup) | ("fail", text)});
    a fresh restore (confirm) gives s3src (default: what the followers got)."""
    def follower(db, db_path, out):
        x = src.get(db)
        if isinstance(x, tuple) and x[0] == "signal":
            return FakeFollower(None, out, code=-9)
        if isinstance(x, tuple):
            return FakeFollower(None, out, code=1, err=x[1])
        return FakeFollower(x, out, code=0 if x is None else None)
    kw.setdefault("restorer", fake_restorer(s3src if s3src is not None else src))
    w = watch_for(s3, "A", tmp_path, ntfy, clock, logs, follower=follower, **kw)
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: tmp_path / "data" / f"{db}.sqlite"))
    w.start_followers(sup)
    for _ in rw.DBS:                                    # one at a time, each once the one before has restored
        w.tend_followers(sup)
    w.serving_at = w.mono()
    return w, sup


def test_the_leader_checks_its_own_followers_files_pausing_each(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    FakeFollower.started.clear()
    w, sup = leader(tmp_path, s3, ntfy, {"cad": corrupt(make_db(tmp_path / "cad.sqlite")), "hub": make_db(tmp_path / "hub.sqlite"),
                                         "audio": make_db(tmp_path / "audio.sqlite", 50)}, clock)
    w.tend_followers(sup)
    assert w.leader_round(sup) is False
    doc = s3.doc(KEY)
    assert doc["checks"]["cad"]["ok"] is False and doc["checks"]["cad"]["by"] == "leader"
    assert doc["checks"]["cad"]["txid"] == f"{0x2b:016x}" and doc["checks"]["hub"]["ok"] is True   # (the fresh restore's)
    assert [m["title"] for m in ntfy.got] == ["Replica corrupt: cad.sqlite"] and ntfy.got[0]["priority"] == 5
    assert "a fresh restore from S3 fails it too" in ntfy.got[0]["message"] and doc["checks"]["cad"]["confirmed"]
    # each follower was stopped for its check and started again (it resumes from its -txid)
    assert FakeFollower.started.count("cad.sqlite") == 2 and set(w.followers) == set(rw.DBS)
    assert not Path(f"{w._out('hub')}-shm").exists()                      # nothing of our read left beside it


def test_the_leaders_first_round_waits_for_its_followers_then_says_not_verifiable(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}, clock)
    Path(f"{w._out('audio')}-txid").unlink()                               # audio still restoring
    assert w.leader_round(sup) is True and s3.doc(KEY)["checks"].keys() == {"cad", "hub"}
    w.serving_at = w.mono() - rw.RESTORE_S - 1                             # ten minutes on, still not
    w.leader_round(sup)
    assert s3.doc(KEY)["checks"]["audio"]["ok"] is None and "not restored" in s3.doc(KEY)["checks"]["audio"]["result"]


def test_a_missing_backup_is_not_verifiable_and_pushed_after_two_rounds(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {"cad": None, "hub": make_db(tmp_path / "hub.sqlite", 50),
                                         "audio": make_db(tmp_path / "audio.sqlite", 50)}, clock)
    w.tend_followers(sup)
    w.leader_round(sup)
    assert s3.doc(KEY)["checks"]["cad"]["result"] == "no backup in S3" and ntfy.got == []
    clock.t += 900
    w.leader_round(sup)
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Replica not verifiable: cad.sqlite", 4)]
    assert "cad" in s3.doc(KEY)["failing"]


def test_a_failed_restore_is_pushed_at_once_as_possible_corruption(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {"cad": ("fail", "level=ERROR msg=\"restore\" error=\"ltx checksum mismatch\"\n"),
                                         "hub": make_db(tmp_path / "hub.sqlite", 50), "audio": make_db(tmp_path / "audio.sqlite", 50)},
                     clock)
    w.tend_followers(sup)
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Replica restore failed (possible corruption): cad.sqlite", 5)]
    assert "checksum mismatch" in ntfy.got[0]["message"] and "cad" in s3.doc(KEY)["failing"]
    assert "cad" not in w.followers and w.fstate["cad"]["restart_at"] is not None     # started again after a backoff


def test_the_leaders_followers_start_late_and_one_at_a_time(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    files = {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}
    held = {}

    def follower(db, db_path, out):                    # restores only when the test says so
        held[db] = (files[db], out)
        return FakeFollower(files[db], out, hold=True)
    w = watch_for(s3, "A", tmp_path, ntfy, clock, follower=follower)
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: tmp_path / "data" / f"{db}.sqlite"))
    w.start_followers(sup, at=w.mono() + 3600)          # not yet: the new leader's busiest minute
    assert held == {}
    w.start_at = w.mono()
    w.tend_followers(sup)
    w.tend_followers(sup)
    assert list(held) == ["cad"]                        # hub waits while cad does its first restore
    src, out = held["cad"]
    shutil.copy(src, out)
    Path(f"{out}-txid").write_text("2a\n")
    w.tend_followers(sup)
    assert list(held) == ["cad", "hub"]


def test_after_a_retake_the_leaders_followers_start_again(tmp_path, ntfy):
    s3 = FakeS3()
    FakeFollower.started.clear()
    files = {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}
    w = watch_for(s3, "A", tmp_path, ntfy, follower=lambda db, p, out: FakeFollower(files[db], out),
                  leader_first_s=0.0, leader_interval_s=3600.0)
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: tmp_path / "data" / f"{db}.sqlite"),
                          follow_done=set(), followers={}, no_replica=set())
    w.start(sup)
    try:
        until(lambda: len(w.followers) == 3, what="the followers")
        sup.role = "draining"
        until(lambda: not w.followers, what="stopped while draining")
        n = len(FakeFollower.started)
        sup.role = "active"                              # taken back
        until(lambda: len(w.followers) == 3 and len(FakeFollower.started) >= n + 3, what="started again")
        assert s3.doc(KEY)["leader"]["task"] == "A"
    finally:
        w.stop.set()
        w.thread.join(5)


def test_a_follower_killed_by_a_signal_is_not_verifiable_not_corruption(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {"cad": ("signal", ""), "hub": make_db(tmp_path / "hub.sqlite", 50),
                                         "audio": make_db(tmp_path / "audio.sqlite", 50)}, clock)
    w.tend_followers(sup)
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["ok"] is None and c["result"] == "the follower killed by signal 9" and not c.get("restore_failed")
    assert ntfy.got == [] and "cad" not in s3.doc(KEY)["failing"]       # (pushed as "not verifiable" after 2, at 4)


def test_a_drifted_check_copy_is_reseeded_from_a_fresh_restore_not_pushed(tmp_path, ntfy):
    """2026-11-15: the leader's follower copy failed quick_check, a fresh restore of the same replica passed. The copy
    is replaced by the fresh one (the follower resumes from its txid), the result is ok, counted, never pushed, and
    no "replica check FAILED" line (the CloudWatch alarm's) is logged."""
    s3, clock, logs, calls = FakeS3(), Clock(), [], []
    good = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    drifted = corrupt(make_db(tmp_path / "cad-drifted.sqlite", 300))
    w, sup = leader(tmp_path, s3, ntfy, dict(good, cad=drifted), clock, logs, s3src=good,
                    restorer=fake_restorer(good, calls))
    w.tend_followers(sup)
    assert w.leader_round(sup) is False
    doc = s3.doc(KEY)
    c = doc["checks"]["cad"]
    assert c["ok"] is True and c["txid"] == f"{0x2b:016x}" and "wrong" not in c["result"]
    assert c["reseeded"].startswith("failed *** in database main") and doc["failing"] == {}
    assert doc["reseeds"]["cad"]["n"] == 1 and "hub" not in doc.get("reseeds", {})
    assert ntfy.got == [] and calls == ["cad"]                               # hub and audio: no restore
    assert not any("FAILED" in m for m in logs)
    assert any("cad.sqlite: the check copy drifted" in m and "re-seeded" in m for m in logs)
    out = w._out("cad")
    assert out.read_bytes() == good["cad"].read_bytes() and w.applied("cad") == 0x2b and rw.settled(out)
    assert not list(w.work.glob("*.fresh.sqlite*"))
    state = json.loads((tmp_path / "A" / "run" / rw.STATE_FILE).read_text())
    assert state["reseeds"]["cad"]["n"] == 1
    clock.t += 930
    w.leader_round(sup)                                                       # the next round: the follower's copy, ok
    assert s3.doc(KEY)["checks"]["cad"]["ok"] is True and calls == ["cad"]
    assert "reseeded" not in s3.doc(KEY)["checks"]["cad"] and s3.doc(KEY)["reseeds"]["cad"]["n"] == 1


def test_a_copy_written_after_its_txid_is_never_checked_as_it_is(tmp_path, ntfy):
    """A follower stopped part way through a round (pages written, its -txid not yet; no errors in its log: our
    SIGTERM): the copy holds two positions, so it isn't checked as such; a fresh restore is (here ok: re-seeded,
    "stopped mid-apply", silent)."""
    s3, clock, checked = FakeS3(), Clock(), []
    files = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    w, sup = leader(tmp_path, s3, ntfy, files, clock,
                    check=lambda p, full, cancel: (checked.append(p.name), integrity(p, full))[1])
    w.tend_followers(sup)
    assert w.leader_round(sup) is False                                       # a first round: all settled, checked
    checked.clear()
    out = w._out("cad")
    t = Path(f"{out}-txid").stat().st_mtime_ns
    os.utime(out, ns=(t + 10**9, t + 10**9))                                  # written after the sidecar
    assert not rw.settled(out) and rw.settled(w._out("hub"))
    w.leader_round(sup)
    assert "cad.sqlite" not in checked and "cad.fresh.sqlite" in checked and "hub.sqlite" in checked
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["ok"] is True and c["reseeded"] == "stopped mid-apply" and ntfy.got == []
    assert rw.settled(out)


def test_a_failing_copy_whose_fresh_restore_fails_is_a_restore_failure(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    files = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    w, sup = leader(tmp_path, s3, ntfy, dict(files, cad=corrupt(make_db(tmp_path / "c2.sqlite", 300))), clock,
                    s3src=dict(files, cad=RuntimeError("litestream restore exited 1: Error: ltx checksum mismatch")))
    w.tend_followers(sup)
    w.leader_round(sup)
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["ok"] is None and c["restore_failed"] and "checksum mismatch" in c["result"]
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Replica restore failed (possible corruption): cad.sqlite", 5)]
    assert "cad" in s3.doc(KEY)["failing"]


def test_the_standby_confirms_a_failing_copy_without_touching_its_followers(tmp_path, ntfy):
    s3, clock, calls = FakeS3(), Clock(), []
    good = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    sup = standby(tmp_path / "B", dict(good, cad=corrupt(make_db(tmp_path / "c3.sqlite", 300))))
    before = sup.staged("cad").read_bytes()
    w = watch_for(s3, "B", tmp_path, ntfy, clock, restorer=fake_restorer(good, calls))
    out = w.standby_round(sup)
    assert out["cad"]["ok"] is None and out["cad"]["follow_failed"] and calls == ["cad"]      # (pushed: see below)
    assert sup.staged("cad").read_bytes() == before                       # the takeover's copy: never ours to change
    w2 = watch_for(s3, "B", tmp_path, ntfy, clock, restorer=fake_restorer({"cad": corrupt(make_db(tmp_path / "c4.sqlite", 300))}))
    assert w2.standby_round(sup)["cad"]["ok"] is False
    assert [m["title"] for m in ntfy.got] == ["Replica follower failing: cad.sqlite", "Replica corrupt: cad.sqlite"]


def test_each_follower_is_stopped_half_a_poll_past_its_own_last_poll(tmp_path):
    """Not the round's delay (that phases only the last follower restarted): each one's own anchor, its -txid's last
    write when newer than its start (a poll that applied), else its start plus a second."""
    w = ReplicaWatch(WatchStore(None), SimpleNamespace(), "A", tmp_path, tmp_path / "work", follow_s=60.0)
    w.work.mkdir()
    sidecar = Path(f"{w._out('cad')}-txid")
    sidecar.write_text("2a\n")
    t = sidecar.stat().st_mtime
    w.fstate = {"cad": {"started": t - 100.0}, "hub": {"started": t + 5.0}}
    assert w.phase_delay("cad", t) == pytest.approx(30.0)                   # 30 s past its last poll
    assert w.phase_delay("cad", t + 50.0) == pytest.approx(40.0)            # (next poll at +60: stop at +90)
    assert w.phase_delay("hub", t + 5.0) == pytest.approx(31.0)             # no -txid of its own: started + 1 s
    w.follow_s = 0.0
    assert w.phase_delay("cad", t) == 0.0


def test_the_first_round_after_a_deploy_only_looks_again_at_a_copy_stopped_mid_apply(tmp_path, ntfy):
    """No full restore in the deploy's minutes for a copy merely stopped mid-apply: looked at again a minute later."""
    s3, clock, calls = FakeS3(), Clock(), []
    files = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    w, sup = leader(tmp_path, s3, ntfy, files, clock, restorer=fake_restorer(files, calls))
    w.tend_followers(sup)
    out = w._out("cad")
    t = Path(f"{out}-txid").stat().st_mtime_ns
    os.utime(out, ns=(t + 10**9, t + 10**9))
    assert w.leader_round(sup) is True and calls == [] and "cad" not in s3.doc(KEY)["checks"]
    assert s3.doc(KEY)["checks"]["hub"]["ok"] is True and "cad" in w.followers


def test_a_follower_with_apply_errors_is_pushed_though_a_fresh_restore_passes(tmp_path, ntfy):
    """An LTX file the follower can't apply (L1 already covers it, so a fresh restore passes): not a drift."""
    s3, clock, logs = FakeS3(), Clock(), []
    files = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    torn = corrupt(make_db(tmp_path / "torn.sqlite", 300))
    w, sup = leader(tmp_path, s3, ntfy, files, clock, logs)
    w.tend_followers(sup)
    w.leader_round(sup)
    w.followers["cad"] = FakeFollower(files["cad"], w._out("cad"), apply_err=torn)    # its next polls fail
    clock.t += 900
    w.leader_round(sup)
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["ok"] is None and c["follow_failed"] and "follower apply errors; a fresh restore" in c["result"]
    assert "cad" in s3.doc(KEY)["failing"] and not c.get("reseeded")
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Replica follower failing: cad.sqlite", 4)]
    assert any(m.startswith("handoff: replica check FAILED: cad.sqlite") and "follower apply errors" in m for m in logs)


def test_the_standbys_own_copy_failing_is_pushed_though_a_fresh_restore_passes(tmp_path, ntfy):
    s3, clock, logs = FakeS3(), Clock(), []
    good = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    sup = standby(tmp_path / "B", dict(good, cad=corrupt(make_db(tmp_path / "c5.sqlite", 300))))
    w = watch_for(s3, "B", tmp_path, ntfy, clock, logs, restorer=fake_restorer(good))
    out = w.standby_round(sup)
    assert out["cad"]["ok"] is None and out["cad"]["follow_failed"] and "restart the standby task" in out["cad"]["result"]
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Replica follower failing: cad.sqlite", 4)]
    assert "restart the standby task" in ntfy.got[0]["message"]
    assert any(m.startswith("handoff: replica check FAILED: cad.sqlite (standby") for m in logs)


def test_a_restore_failure_writes_the_alarms_line(tmp_path, ntfy):
    """The CloudWatch metric filter (sizeup-aws 28) matches "replica check FAILED": a fresh restore that fails is
    said with it, like a follower's failed restore."""
    s3, clock, logs = FakeS3(), Clock(), []
    files = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    w, sup = leader(tmp_path, s3, ntfy, dict(files, cad=corrupt(make_db(tmp_path / "c6.sqlite", 300))), clock, logs,
                    s3src=dict(files, cad=RuntimeError("litestream restore exited 1: decode page: unexpected EOF")))
    w.tend_followers(sup)
    w.leader_round(sup)
    line = [m for m in logs if "replica check FAILED: cad.sqlite" in m]
    assert line and line[0].startswith("handoff: replica check FAILED: cad.sqlite (leader, quick_check")
    assert ": restore failed (possible corruption): check copy failed" in line[0]
    assert "a fresh restore failed: litestream restore exited 1" in line[0]


def test_a_check_copy_re_seeded_two_rounds_running_is_pushed(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    files = {db: make_db(tmp_path / f"{db}.sqlite", 300) for db in rw.DBS}
    w, sup = leader(tmp_path, s3, ntfy, files, clock)
    w.tend_followers(sup)
    w.leader_round(sup)

    def drift():
        out = w._out("cad")
        t = Path(f"{out}-txid").stat().st_mtime_ns
        os.utime(out, ns=(t + 10**9, t + 10**9))
        clock.t += 900
        w.leader_round(sup)
    drift()
    assert ntfy.got == [] and s3.doc(KEY)["reseeds"]["cad"]["streak"] == 1      # once: a drift, silent
    clock.t += 900
    w.leader_round(sup)                                                       # a plain ok round: the streak ends
    assert s3.doc(KEY)["reseeds"]["cad"]["streak"] == 0
    drift()
    drift()
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Replica check copy keeps drifting: cad.sqlite", 4)]
    assert "re-seeded 2 rounds running" in ntfy.got[0]["message"] and s3.doc(KEY)["failing"] == {}


@pytest.mark.skipif(shutil.which("litestream") is None, reason="needs litestream on PATH")
def test_with_real_litestream_a_drifted_copy_is_reseeded_and_a_corrupt_replica_still_alerts(tmp_path, ntfy):
    """Real `litestream replicate` into a local file replica, the leader's real followers and real fresh restores:
    the follower's copy damaged locally (the replica fine): re-seeded, ok, no push. Then a replica of a database that is
    itself corrupt (Litestream replicates what SQLite wrote, damage included): the copy fails, the fresh restore too:
    "Replica corrupt", pushed (5)."""
    import subprocess
    data, rep = tmp_path / "data", tmp_path / "rep"
    data.mkdir()
    cfg = tmp_path / "ls.yml"
    cfg.write_text("logging:\n  stderr: true\ndbs:\n" + "".join(
        f"  - path: {data}/{db}.sqlite\n    replica:\n      type: file\n      path: {rep}/{db}.sqlite\n" for db in rw.DBS))
    for db in rw.DBS:
        make_db(data / f"{db}.sqlite", 3000)

    def replicate():
        ls = subprocess.Popen(["litestream", "replicate", "-config", str(cfg)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        try:
            until(lambda: all(list((rep / f"{db}.sqlite").rglob("*.ltx")) for db in rw.DBS), timeout=30, what="the replica")
            time.sleep(2)
        finally:
            ls.terminate()
            ls.wait(30)
    replicate()
    s3, clock, logs = FakeS3(), Clock(), []
    w = watch_for(s3, "A", tmp_path, ntfy, clock, logs, follow_s=1.0, check=rw.run_check, restorer=None)   # (real restores)
    w.ls_config = str(cfg)
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: data / f"{db}.sqlite"))

    def restored():
        w.tend_followers(sup)
        return all(w.applied(db) is not None for db in rw.DBS)
    w.start_followers(sup)
    w.serving_at = w.mono()
    try:
        until(restored, timeout=60, what="the followers' first restores")
        rw._stop(w.followers.pop("cad"))
        out = w._out("cad")
        b = bytearray(out.read_bytes())                                   # the copy drifts: a b-tree page of it
        b[4096 * 2 + 8:4096 * 2 + 72] = b"\xa5" * 64
        out.write_bytes(bytes(b))
        Path(f"{out}-txid").write_text(Path(f"{out}-txid").read_text())   # (its sidecar after it: a settled copy)
        assert rw.integrity(out)["ok"] is False
        w._start_follower(sup, "cad")
        until(lambda: w.followers["cad"].poll() is None and w.applied("cad") is not None, timeout=30, what="cad resumed")
        time.sleep(0.5)
        assert w.leader_round(sup) is False
        doc = s3.doc(KEY)
        assert {db: c["ok"] for db, c in doc["checks"].items()} == {db: True for db in rw.DBS}, doc["checks"]["cad"]["result"]
        assert doc["checks"]["cad"]["reseeded"] and doc["reseeds"]["cad"]["n"] == 1 and ntfy.got == []
        assert rw.integrity(out)["ok"] is True and not any("FAILED" in m for m in logs)

        w.stop_followers()                                                # a genuinely corrupt replica
        shutil.rmtree(rep)
        for db in rw.DBS:
            for p in data.glob(f"{db}.sqlite*"):
                p.unlink()
            make_db(data / f"{db}.sqlite", 3000)
        corrupt(data / "cad.sqlite", page=3)
        assert rw.integrity(data / "cad.sqlite")["ok"] is False
        replicate()
        w.start_followers(sup)
        until(restored, timeout=60, what="the followers' restores of the new replica")
        clock.t += 930
        w.leader_round(sup)
    finally:
        w.stop_followers()
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["ok"] is False and c.get("confirmed") and "cad" in s3.doc(KEY)["failing"]
    assert [m["title"] for m in ntfy.got] == ["Replica corrupt: cad.sqlite"] and ntfy.got[0]["priority"] == 5
    assert "a fresh restore from S3 fails it too" in ntfy.got[0]["message"]
    assert any("replica check FAILED: cad.sqlite" in m for m in logs)


@pytest.mark.skipif(shutil.which("litestream") is None, reason="needs litestream on PATH")
def test_with_real_litestream_the_leaders_follower_verifies_then_a_corrupt_ltx_is_possible_corruption(tmp_path, ntfy):
    """A local file replica made by `litestream replicate`, followed by the leader's real `restore -f`: verified; then one
    of the replica's LTX files damaged: the follower exits with Litestream's checksum error, pushed at once (5)."""
    import subprocess
    data, rep = tmp_path / "data", tmp_path / "rep"
    data.mkdir()
    cfg = tmp_path / "ls.yml"
    cfg.write_text("logging:\n  stderr: true\ndbs:\n" + "".join(
        f"  - path: {data}/{db}.sqlite\n    replica:\n      type: file\n      path: {rep}/{db}.sqlite\n" for db in rw.DBS))
    for db in rw.DBS:
        make_db(data / f"{db}.sqlite", 300)
    ls = subprocess.Popen(["litestream", "replicate", "-config", str(cfg)], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
    try:
        until(lambda: all(list((rep / f"{db}.sqlite").rglob("*.ltx")) for db in rw.DBS), timeout=30, what="the replica")
        time.sleep(2)
    finally:
        ls.terminate()
        ls.wait(30)
    s3, clock = FakeS3(), Clock()
    w = watch_for(s3, "A", tmp_path, ntfy, clock, follow_s=1.0, check=rw.run_check)
    w.ls_config = str(cfg)
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: data / f"{db}.sqlite"))
    w.start_followers(sup)
    w.serving_at = w.mono()

    def restored():
        w.tend_followers(sup)
        return all(w.applied(db) is not None for db in rw.DBS)
    try:
        until(restored, timeout=60, what="the followers' first restores")
        assert w.leader_round(sup) is False
        assert {db: c["ok"] for db, c in s3.doc(KEY)["checks"].items()} == {db: True for db in rw.DBS}
        assert ntfy.got == []
        ltx = sorted((rep / "cad.sqlite").rglob("*.ltx"))[-1]
        b = bytearray(ltx.read_bytes())
        b[len(b) // 2:len(b) // 2 + 32] = b"\xa5" * 32
        ltx.write_bytes(bytes(b))
        w.start_followers(sup)                                     # a fresh restore of the damaged replica
        until(lambda: (w.tend_followers(sup), bool(ntfy.got))[1], timeout=60, what="the push")
    finally:
        w.stop_followers()
    assert ntfy.got[0]["title"] == "Replica restore failed (possible corruption): cad.sqlite" and ntfy.got[0]["priority"] == 5
    assert "litestream restore failed: Error: " in ntfy.got[0]["message"]      # (its words depend on where the damage is)


def test_each_push_kind_has_its_own_slot(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {"cad": None, "hub": make_db(tmp_path / "hub.sqlite", 50),
                                         "audio": make_db(tmp_path / "audio.sqlite", 50)}, clock,
                    s3src={"hub": corrupt(make_db(tmp_path / "hub-s3.sqlite"))})      # (read only if hub's copy fails)
    w.tend_followers(sup)
    w.leader_round(sup)
    clock.t += 60
    w.leader_round(sup)                                                    # cad not verifiable: pushed (4)
    shutil.copy(corrupt(make_db(tmp_path / "hub2.sqlite")), w._out("hub"))
    clock.t += 60
    w.leader_round(sup)                                                    # then hub corrupt: never held back by it
    assert [m["title"] for m in ntfy.got] == ["Replica not verifiable: cad.sqlite", "Replica corrupt: hub.sqlite"]


# -- a task that fails ------------------------------------------------------------------------------------------------

def test_a_failed_takeover_is_recorded_and_pushed_before_the_task_exits(world, tmp_path, ntfy):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path)
    b.sup.watch = watch_for(world.s3, "B", tmp_path, ntfy, interval_s=0, leader_interval_s=0)
    b.start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    b.env.quick_check = lambda path: "*** in database main ***"             # tonight's: the replica's copy is bad
    a.sup.on_term()
    until(lambda: b.code is not None, what="B gives up")
    assert b.code == 1
    # synchronous: by the time the task's run() returned, the push had reached ntfy and the event S3
    assert [m["title"] for m in ntfy.got] == ["Hub takeover failed"]
    assert "cad.sqlite quick_check" in ntfy.got[0]["message"] and "exit 1" in ntfy.got[0]["message"]
    ev = world.s3.doc(KEY)["events"][-1]
    assert ev["kind"] == "takeover_failed" and ev["task"] == "B" and ev["code"] == 1
    assert a.wait(10) == 0 and world.violations == []


def test_an_unclean_release_is_pushed(world, tmp_path, ntfy):
    a = Task(world, "A", tmp_path)
    a.sup.watch = watch_for(world.s3, "A", tmp_path, ntfy, interval_s=0, leader_interval_s=0)
    a.start()
    until(lambda: a.sup.role == "active")

    def sync(db, timeout):
        raise RuntimeError("litestream sync cad: timed out")
    a.env.sync = sync
    assert finish(a) == 0
    assert [m["title"] for m in ntfy.got] == ["Hub released unclean"]
    assert world.s3.doc(KEY)["events"][-1]["kind"] == "unclean_release"


def test_a_crash_loop_pushes_once_then_says_it_loops_then_serving_again(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    why = "RuntimeError: cad.sqlite quick_check: *** in database main ***"
    for i in range(5):                                       # five fresh tasks, a minute apart, each failing its takeover
        watch_for(s3, f"T{i}", tmp_path, ntfy, clock).task_failed("takeover_failed", why, 1)
        clock.t += 60
    assert [m["title"] for m in ntfy.got] == ["Hub takeover failed", "Hub crash-looping: 3 failed tasks in 10 min"]
    assert ntfy.got[1]["priority"] == 5 and len(s3.doc(KEY)["events"]) == 5
    watch_for(s3, "T5", tmp_path, ntfy, clock).serving()      # one serves at last
    assert ntfy.got[-1]["title"] == "Hub serving again" and "after 5 failed task(s)" in ntfy.got[-1]["message"]
    watch_for(s3, "T6", tmp_path, ntfy, clock).serving()      # the next deploy: nothing to say
    assert len(ntfy.got) == 3
    clock.t += 31 * 60                                         # past the limit: a new failure is pushed again
    watch_for(s3, "T7", tmp_path, ntfy, clock).task_failed("app_exited", "the app exited 1 while serving", 1)
    assert ntfy.got[-1]["title"] == "Hub app exited"


def test_the_rate_limit_is_per_kind_shared_by_every_task_and_kept_in_s3(tmp_path, ntfy):
    s3, clock, logs = FakeS3(), Clock(), []
    p1 = Pusher(store_for(s3, "A"), ntfy.url, TOPIC, wall=clock, log=logs.append, every_s=1800)
    p2 = Pusher(store_for(s3, "B"), ntfy.url, TOPIC, wall=clock, log=logs.append, every_s=1800)
    assert p1.push("task", "one", "x") is True
    assert p2.push("task", "two", "x") is False                # another task, the same kind, within 30 min
    assert p1.push("replica", "three", "x") is True            # another kind: its own limit
    clock.t += 1799
    assert p1.push("task", "four", "x") is False
    clock.t += 2
    assert p2.push("task", "five", "x") is True
    assert p2.push("replica_ok", "six", "x", limit=False) is True and p2.push("replica_ok", "seven", "x", limit=False)
    assert [m["title"] for m in ntfy.got] == ["one", "three", "five", "six", "seven"]
    assert s3.doc(KEY)["pushed"]["task"] == clock.t


def test_a_push_is_recorded_only_once_ntfy_took_it_with_one_retry(tmp_path):
    s3, clock, calls = FakeS3(), Clock(), []

    def down(*a, **kw):
        calls.append(a[2])
        raise rw.notify.NotifyError("can't reach ntfy")
    p = Pusher(store_for(s3, "A"), "http://127.0.0.1:1", TOPIC, wall=clock, log=lambda m: None, publish=down, sleep=lambda s: None)
    assert p.push("replica_corrupt", "Replica corrupt: cad.sqlite", "x") is False
    assert calls == ["Replica corrupt: cad.sqlite"] * 2 and (s3.doc(KEY) or {}).get("pushed") is None   # slot still free
    p.publish = lambda *a, **kw: calls.append("ok")
    assert p.push("replica_corrupt", "Replica corrupt: cad.sqlite", "x") is True
    assert s3.doc(KEY)["pushed"]["replica_corrupt"] == clock.t


def test_the_failure_report_never_outlasts_its_deadline(tmp_path, ntfy):
    """The report thread left behind is let go and finished here: left hanging, it pushed "Hub takeover failed" ~6 s
    later to this test's ntfy port, by then a later test's fake ntfy in the same xdist worker (main, 2026-11-18)."""
    s3, release = FakeS3(), threading.Event()
    slow = s3.sender("A")

    def hang(*a, **kw):
        release.wait(3)
        return slow(*a, **kw)
    store = WatchStore(S3Object("bucket", KEY, "us-east-1", endpoint="https://s3.test", send=hang, creds=lambda: CREDS))
    w = ReplicaWatch(store, Pusher(store, ntfy.url, TOPIC, log=lambda m: None), "A", tmp_path / "run", tmp_path / "w",
                     log=lambda m: None)
    before = set(threading.enumerate())
    try:
        t0 = time.monotonic()
        assert w.report("takeover_failed", "RuntimeError: x", 1, deadline_s=0.5) is False
        assert time.monotonic() - t0 < 1.5
    finally:
        release.set()
        for t in set(threading.enumerate()) - before:
            t.join(10)
    assert [m["title"] for m in ntfy.got] == ["Hub takeover failed"]       # (late, but to this test's ntfy)


def test_s3_unreachable_still_pushes_and_no_topic_never_does(tmp_path, ntfy):
    s3, logs = FakeS3(), []
    s3.down.add("A")
    assert Pusher(store_for(s3, "A"), ntfy.url, TOPIC, log=logs.append).push("task", "Hub takeover failed", "x") is True
    assert any("pushing anyway" in m for m in logs) and len(ntfy.got) == 1
    assert Pusher(store_for(s3, "B"), ntfy.url, "", log=logs.append).push("task", "t", "x") is False
    for refused in ("example-ring-topic", "example-status-topic"):
        p = Pusher(store_for(s3, "C"), ntfy.url, refused, forbid=("example-ring-topic", "example-status-topic"), log=logs.append)
        assert not p.on and p.push("replica", "t", "x") is False
    assert len(ntfy.got) == 1 and not any(TOPIC in m for m in logs)       # never a topic's name in the log


def test_the_status_topic_comes_from_the_env_over_the_config_and_subscribed_topics_are_refused(tmp_path):
    cfg = tmp_path / "c.toml"
    cfg.write_text('[alerts]\nstatus_topic = "sizeup-test-from-config"\n[prealert]\nring_topic = "sizeup-test-ring-topic"\n')
    assert rw.status_topic(str(cfg), {})[1] == "sizeup-test-from-config"
    assert rw.status_topic(str(cfg), {"SIZEUP_STATUS_TOPIC": TOPIC})[1] == TOPIC
    assert rw.status_topic("", {"SIZEUP_ALERT_TOPIC": TOPIC})[1] == TOPIC        # only one set: it gets both kinds
    assert rw.status_topic(str(cfg), {"SIZEUP_STATUS_TOPIC": "sizeup-test-ring-topic"})[1] == ""      # [prealert]'s: refused
    assert rw.status_topic("", {"SIZEUP_STATUS_TOPIC": "example-status-topic"})[1] != ""   # nothing subscribed here: fine
    env = {"SIZEUP_PREALERT_STATUS_TOPIC": "example-status-topic"}                       # subscribed (env): refused
    assert rw.status_topic("", {**env, "SIZEUP_STATUS_TOPIC": "Example-Status-Topic"})[1] == ""
    w = rw.from_env("A", tmp_path / "run", tmp_path, "ls.yml", str(cfg),
                    env={"SIZEUP_REPLICA_CHECK_MIN": "5", "SIZEUP_REPLICA_LEADER_CHECK_MIN": "0", "SIZEUP_REPLICA_PUSH_MIN": "60"},
                    log=lambda m: None)
    assert (w.interval_s, w.leader_interval_s, w.pusher.every_s, w.store.obj) == (300, 0, 3600, None)


# -- Settings > Station > Health ---------------------------------------------------------------------------------------------------

def test_health_shows_the_replicas_row_and_a_quiet_alert_even_with_the_station_silent():
    from tests.test_health import Rig
    r = Rig()
    now = r.hub.now
    state = {"checks": {"cad": {"at": now - 60, "ok": False, "result": "*** in database main ***", "mode": "quick_check",
                                "by": "standby", "txid": "0000000000000064", "bad_since": now - 60},
                        "hub": {"at": now - 60, "ok": True, "result": "ok", "mode": "integrity_check", "by": "leader"}},
             "failing": {"cad": now - 60}, "leader_interval_s": 900,
             "events": [{"at": now - 30, "kind": "takeover_failed", "why": "RuntimeError: cad.sqlite quick_check", "code": 1}]}
    r.h.replicas = lambda: state
    r.at(3600, post=False)                                          # the station silent: the hub's own still judged
    a = r.h.active["replica:cad"]
    assert a["severity"] == "critical" and a["title"] == "Replica corrupt: cad.sqlite" and a.get("quiet")
    assert not [m for m in r.n.msgs if "Replica" in m["title"]]     # the supervisor pushed it: never twice
    rows = {x["db"]: x for x in r.h.panel()["replicas"]["rows"]}
    assert rows["cad"]["state"] == "corrupt" and rows["hub"]["state"] == "stale" and rows["audio"]["state"] == "none"
    assert r.h.panel()["replicas"]["events"][0]["kind"] == "takeover_failed"
    state["checks"]["cad"] = {"at": r.hub.now, "ok": True, "result": "ok", "mode": "quick_check", "by": "leader"}
    state["failing"] = {}
    r.at(3700, post=False)
    assert "replica:cad" not in r.h.active
    assert Rig().h.panel()["replicas"] is None                       # not on ECS: no row


# -- Litestream started again under the serving app (sizeup/handoff.py _restart_litestream) --------------------------------

def test_a_litestream_restart_is_always_recorded_and_pushed_and_is_no_failed_task(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w = watch_for(s3, "A", tmp_path, ntfy, clock)
    for _ in range(4):                                         # (never a crash loop: the task serves)
        w.litestream_restarted("Litestream exited 1 while the app served", {})
        clock.t += 31 * 60
    assert [(m["title"], m["priority"]) for m in ntfy.got] == [("Hub Litestream restarted", 4)] * 4
    assert "a full snapshot of each follows" in ntfy.got[0]["message"]
    d = s3.doc(KEY)
    assert [e["kind"] for e in d["events"]] == ["litestream_restarted"] * 4 and d["suspect"] == {}
    watch_for(s3, "B", tmp_path, ntfy, clock).task_failed("takeover_failed", "made-up", 1)
    assert [m["title"] for m in ntfy.got[4:]] == ["Hub takeover failed"]


def test_a_restart_without_the_checkpoint_marks_the_file_suspect_until_it_is_done(tmp_path, ntfy):
    s3, clock, logs = FakeS3(), Clock(), []
    w = watch_for(s3, "A", tmp_path, ntfy, clock, logs)
    w.litestream_restarted("Litestream exited 1 while the app served", {"cad": "busy (a reader or a writer in its way)"})
    assert (ntfy.got[-1]["title"], ntfy.got[-1]["priority"]) == ("Replica not verifiable: cad.sqlite", 4)
    assert "WITHOUT a TRUNCATE checkpoint" in ntfy.got[-1]["message"]
    assert any("replica check FAILED" in m for m in logs)      # the CloudWatch metric filter's words
    d = s3.doc(KEY)
    assert set(d["suspect"]) == {"cad"} and d["suspect"]["cad"]["task"] == "A" and d["events"][-1]["kind"] == "replica_suspect"
    state = json.loads((tmp_path / "A" / "run" / "replica-watch.json").read_text())
    assert set(state["suspect"]) == {"cad"}                    # the app's Health reads it
    # a check of the file passing changes nothing: a stale page passes quick_check
    w.record({"cad": w._result("cad", {"ok": True, "result": "ok"}, False, "leader", 5, 0.1, "")})
    assert set(s3.doc(KEY)["suspect"]) == {"cad"}
    clock.t += 60
    w.litestream_restarted("another TRUNCATE checkpoint of the suspect files", {}, ["cad"])
    assert s3.doc(KEY)["suspect"] == {} and ntfy.got[-1]["title"] == "Replica OK again: cad.sqlite"


def test_another_task_serving_turns_a_suspect_file_into_history(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    watch_for(s3, "A", tmp_path, ntfy, clock).litestream_restarted("Litestream exited 1 while the app served", {"hub": "busy"})
    clock.t += 300
    watch_for(s3, "B", tmp_path, ntfy, clock).serving()
    d = s3.doc(KEY)
    assert d["suspect"] == {} and d["events"][-1]["kind"] == "replica_suspect" and "took over" in d["events"][-1]["why"]


def test_health_shows_a_suspect_replica_as_unverified_whatever_its_last_check_said():
    from tests.test_health import Rig
    r = Rig()
    now = r.hub.now
    state = {"checks": {"cad": {"at": now - 60, "ok": True, "result": "ok", "mode": "quick_check", "by": "leader"}},
             "failing": {}, "leader_interval_s": 900,
             "suspect": {"cad": {"at": now - 30, "why": "busy (a reader or a writer in its way)", "task": "A"}},
             "events": [{"at": now - 30, "kind": "replica_suspect", "why": "made-up", "code": None},
                        {"at": now - 20, "kind": "litestream_restarted", "why": "made-up", "code": None}]}
    r.h.replicas = lambda: state
    r.at(60, post=False)
    a = r.h.active["replica:cad"]
    assert a["severity"] == "critical" and a["title"] == "Replica not verifiable: cad.sqlite" and a.get("quiet")
    rep = r.h.panel()["replicas"]
    rows = {x["db"]: x for x in rep["rows"]}
    assert rows["cad"]["state"] == "suspect" and "busy" in rows["cad"]["error"]
    assert [e["kind"] for e in rep["events"]] == ["litestream_restarted", "replica_suspect"]
    state["suspect"] = {}
    r.at(120, post=False)
    assert "replica:cad" not in r.h.active and {x["db"]: x for x in r.h.panel()["replicas"]["rows"]}["cad"]["state"] == "ok"


# -- the deploy's check ---------------------------------------------------------------------------------------------------

spec = importlib.util.spec_from_file_location("deploy_check", ROOT / "tools" / "deploy_check.py")
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)


BUILD = "c" * 40


def record(**kw):
    """replica-watch.json as the new leader writes it (made-up times and task ids)."""
    d = {"leader": {"task": "t-new", "build": BUILD, "serving_at": 1000.0}, "failing": {},
         "checks": {db: {"at": 1130.0, "ok": True, "result": "ok", "mode": "quick_check", "by": "leader"} for db in rw.DBS}}
    d.update(kw)
    return d


def test_the_deploy_check_reads_only_the_record_and_waits_for_the_new_leaders_checks():
    v = dc.replica_verdict
    assert v(None, BUILD)[0] == dc.WAIT
    assert v(record(leader={"build": "d" * 40, "serving_at": 1}), BUILD)[0] == dc.WAIT     # the old leader still
    old = record()
    old["checks"]["audio"]["at"] = 900.0                                   # verified before this leader served
    assert v(old, BUILD) == (dc.WAIT, "the leader (serving since 00:16:40 UTC) hasn't verified audio yet")
    assert v(record(), BUILD)[0] == dc.OK
    bad = record()
    bad["checks"]["cad"].update(ok=False, result="*** in database main ***\nTree 7 page 4183 cell 12: bad")
    assert v(bad, BUILD) == (dc.FAIL, "cad.sqlite: corrupt (quick_check by the leader at 00:18:50 UTC): "
                                     "*** in database main *** · Tree 7 page 4183 cell 12: bad")
    unv = record(failing={"hub": 1100.0})
    unv["checks"]["hub"].update(ok=None, result="no backup in S3")
    assert v(unv, BUILD)[0] == dc.FAIL and "hub.sqlite: not verifiable" in v(unv, BUILD)[1]   # never "corrupt"


def test_the_deploy_check_waits_past_the_old_leaders_failing_record_and_judges_only_the_new_leaders():
    """2026-11-15: the old leader's "corrupt" (before the deploy) was still in the record; the deploy failed in 0 s
    while the new leader, serving since, hadn't checked yet (its first check passed 3 min later)."""
    v = dc.replica_verdict
    stale = record(failing={"cad": 800.0})
    stale["checks"]["cad"].update(at=800.0, ok=False, result="wrong # of entries in index made_up_idx", task="t-old")
    assert v(stale, BUILD) == (dc.WAIT, "the leader (serving since 00:16:40 UTC) hasn't verified cad yet")
    stale["leader"]["build"] = "d" * 40                                    # (the old build's leader: waited for)
    assert v(stale, BUILD)[0] == dc.WAIT
    c = Clock(0.0)
    passed = record()                                                       # the new leader's first check: ok
    got = iter([stale, stale, passed] + [passed] * 5)
    ok, msg = dc.wait_replicas(lambda: next(got), BUILD, timeout=600, every=20, clock=c,
                               sleep=lambda s: setattr(c, "t", c.t + s), out=lambda m: None)
    assert ok and "cad.sqlite: ok" in msg
    still = record(failing={"cad": 800.0})                                  # the new leader finds it corrupt too
    still["checks"]["cad"].update(ok=False, result="*** in database main ***")
    got = iter([stale, still] + [still] * 5)
    ok, msg = dc.wait_replicas(lambda: next(got), BUILD, timeout=600, every=20, clock=c,
                               sleep=lambda s: setattr(c, "t", c.t + s), out=lambda m: None)
    assert not ok and msg.startswith("cad.sqlite: corrupt (quick_check by the leader at 00:18:50 UTC)")
    unv = record(failing={"audio": 1100.0})                                  # not verifiable twice, since it serves
    unv["checks"]["audio"].update(ok=None, result="not restored after 10 min")
    assert v(unv, BUILD)[0] == dc.FAIL and "audio.sqlite: not verifiable" in v(unv, BUILD)[1]
    unv["checks"]["audio"]["at"] = 900.0                                    # ... the old leader's: waited past
    assert v(unv, BUILD)[0] == dc.WAIT


def test_the_deploy_check_polls_until_verified_or_times_out(monkeypatch, capsys):
    c = Clock(0.0)
    seq = [None, record(leader={"build": "d" * 40, "serving_at": 1}), record()]
    got = iter(seq + [seq[-1]] * 10)
    ok, msg = dc.wait_replicas(lambda: next(got), BUILD, timeout=600, every=20, clock=c, sleep=lambda s: setattr(c, "t", c.t + s),
                               out=lambda m: None)
    assert ok and "cad.sqlite: ok" in msg
    ok, msg = dc.wait_replicas(lambda: None, BUILD, timeout=60, every=20, clock=c, sleep=lambda s: setattr(c, "t", c.t + s),
                               out=lambda m: None)
    assert not ok and msg.startswith("not verified within 1 min")
    bad = record(failing={"cad": 1100.0})
    bad["checks"]["cad"].update(ok=False, result="*** in database main ***")
    monkeypatch.setattr(dc, "fetch_watch", lambda bucket, key: bad)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert dc.main(["replicas", "--build", BUILD, "--taskdef", str(ROOT / "deploy/aws/taskdef.json"), "--every", "0"]) == 1
    assert "::error title=Replica check failed::cad.sqlite: corrupt (quick_check by the leader" in capsys.readouterr().out
    keys = []
    monkeypatch.setattr(dc, "fetch_watch", lambda bucket, key: keys.append((bucket, key)) or record())
    assert dc.main(["replicas", "--build", BUILD, "--taskdef", str(ROOT / "deploy/aws/taskdef.json")]) == 0
    assert keys[0][0].startswith("sizeup-hub-backups-") and keys[0][1] == "sizeup-hub/replica-watch.json"   # one key only


def test_the_workflow_reads_the_record_and_never_restores_a_database():
    wf = (ROOT / ".github/workflows/deploy-checks.yml").read_text()
    step = wf[wf.index("- name: The new leader verified the replicas"):wf.index("- name: Wait for the station")]
    assert 'python3 tools/deploy_check.py replicas --build "$SHA"' in step
    for text in (wf, (ROOT / ".github/workflows/deploy.yml").read_text()):      # no database ever reaches a runner
        assert "litestream" not in text.lower() and "integrity_check" not in text


@pytest.fixture
def world():
    return World()


# -- the static backstop (notify.PROTECTED_SHA256): the supervisor never reads Settings, so nothing is derived here ----
BACKSTOP = "invented-backstop-topic-0001"        # made up: its hash is put in the set for the test


@pytest.fixture
def backstop(monkeypatch):
    import hashlib

    import sizeup.notify as notify
    monkeypatch.setattr(notify, "PROTECTED_SHA256", frozenset({hashlib.sha256(BACKSTOP.encode()).hexdigest()}))
    return BACKSTOP


def test_a_backstop_topic_is_never_the_status_topic_and_the_log_says_refused(tmp_path, backstop):
    logs = []
    assert rw.status_topic("", {"SIZEUP_STATUS_TOPIC": BACKSTOP}, logs.append)[1] == ""        # nothing subscribed here
    assert rw.status_topic("", {"SIZEUP_ALERT_TOPIC": BACKSTOP.upper()}, logs.append)[1] == ""
    assert len(logs) == 2 and all("REFUSED" in m and "protected" in m for m in logs)
    assert rw.status_topic("", {"SIZEUP_STATUS_TOPIC": BACKSTOP, "SIZEUP_ALERT_TOPIC": TOPIC}, logs.append)[1] == TOPIC
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'[alerts]\nstatus_topic = "{BACKSTOP}"\n')
    assert rw.status_topic(str(cfg), {}, logs.append)[1] == "" and rw.status_topic(str(cfg), {})[1] == ""
    w = rw.from_env("A", tmp_path / "run", tmp_path, "ls.yml", str(cfg), env={}, log=logs.append)
    assert w.pusher.topic == "" and not w.pusher.on
    assert not any(BACKSTOP in m.lower() for m in logs)


def test_the_pusher_refuses_a_backstop_topic_without_a_request_or_a_retry(ntfy, backstop, monkeypatch):
    import sizeup.notify as notify
    s3, logs, slept, asked = FakeS3(), [], [], []
    p = Pusher(store_for(s3, "A"), ntfy.url, BACKSTOP, log=logs.append, sleep=slept.append)    # forbid: nothing derived
    assert p.refused and not p.on
    assert p.push("task", "Hub takeover failed", "x") is False and p.push("replica_ok", "t", "x", limit=False) is False
    assert slept == [] and p.sent == [] and ntfy.got == []
    assert all("refused" in m for m in logs) and not any(BACKSTOP in m for m in logs)
    # and were the Pusher's own check gone: notify.publish (what it calls) refuses before any request
    monkeypatch.setattr(Pusher, "refused", property(lambda self: False))
    monkeypatch.setattr(notify, "urlopen", lambda *a, **k: asked.append(a))
    assert p.on and p.push("task", "Hub takeover failed", "x") is False
    assert asked == [] and ntfy.got == [] and p.sent == [] and not any(BACKSTOP in m for m in logs)
    assert "pushed" not in (store_for(s3, "A").read() or {})


def test_a_check_over_its_budget_skips_itself_and_is_no_fault(tmp_path):
    db = make_db(tmp_path / "big.sqlite", 20000)
    r = integrity(db, budget=0.0)                          # no time at all: aborted by the progress handler
    assert r["ok"] is None and r["skipped"] is True and "too slow" in r["result"]
    assert integrity(db)["ok"] is True                     # the default budget is ample
    c = rw.run_check(db, full=False, timeout=60)
    assert c["ok"] is True and not c.get("skipped")


def test_a_skipped_check_resumes_the_follower_and_never_counts_as_unverifiable(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    FakeFollower.started.clear()
    w, sup = leader(tmp_path, s3, ntfy, {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}, clock)
    w.check = lambda path, full, cancel: {"ok": None, "skipped": True, "result": "skipped: too slow (over 90 s)"}
    w.tend_followers(sup)
    for _ in range(rw.ERRORS_ALERT + 1):
        w.leader_round(sup)
    doc = s3.doc(KEY)
    assert doc["checks"]["cad"]["skipped"] is True and not doc.get("errors")
    assert not [m for m in ntfy.got if "not verifiable" in m["title"]]
    assert set(w.followers) == set(rw.DBS) and FakeFollower.started.count("cad.sqlite") >= 2   # paused, then resumed


def test_skips_go_neutral_then_push_after_a_day_without_a_verdict_and_never_rewrite_a_corrupt_verdict(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}, clock)

    def res(at, **kw):
        return {"at": at, "ok": None, "result": "skipped: too slow (over 90 s)", "mode": "quick_check", "by": "leader",
                "task": "t", "txid": None, "secs": 90.0, "skipped": True, **kw}
    w.record({"cad": res(1000.0)})
    doc = s3.doc(KEY)
    assert doc["checks"]["cad"]["skipped"] and "cad" not in doc.get("failing", {}) and not ntfy.got
    w.record({"cad": res(1000.0 + rw.SKIP_ALERT_S + 1)})                 # a file always too slow: surfaced
    doc = s3.doc(KEY)
    assert "cad" in doc["failing"] and [m["title"] for m in ntfy.got] == ["Replica not verifiable: cad.sqlite"]
    w.record({"hub": {**res(5000.0), "ok": False, "skipped": False, "result": "corrupt page"}})
    w.record({"hub": res(5100.0)})                                         # a skip never rewrites a corrupt verdict
    c = s3.doc(KEY)["checks"]["hub"]
    assert c["ok"] is False and c["result"] == "corrupt page"
    w.record({"cad": {**res(9000.0), "skipped": False, "ok": True, "result": "ok"}})
    assert "cad" not in s3.doc(KEY)["failing"] and "cad" not in s3.doc(KEY)["skips"]


def test_a_skipped_full_check_is_not_marked_done(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}, clock)
    w.last_full["cad"] = w.wall() - rw.FULL_S - 1
    assert w._full("cad") and w._full("cad")                   # asking changes nothing: only a finished one does
    w._result("cad", {"ok": None, "skipped": True, "result": "skipped"}, True, "leader", None, 1.0, "")
    assert not w._full("cad")                                  # quick checks now ...
    w.last_full["cad"] -= rw.FULL_RETRY_S + 1
    assert w._full("cad")                                      # ... the full one again an hour on
    w._result("cad", {"ok": True, "result": "ok"}, True, "leader", None, 1.0, "")
    assert not w._full("cad")


# -- never starving the serving leader (2026-12-02: checks every 15 min, ~75 s of full-file reads each; clients fell to
# polling, CAD writes "database is locked", a drain of 14.9 s with a check in flight) ------------------------------------

def _files(tmp_path):
    return {db: make_db(tmp_path / f"{db}.sqlite", 50) for db in rw.DBS}


def test_the_leader_checks_no_sooner_than_its_interval_and_the_defaults_are_hours(tmp_path, ntfy):
    mono, rounds = Clock(1000.0), []
    files = _files(tmp_path)
    w = watch_for(FakeS3(), "A", tmp_path, ntfy, follower=lambda db, p, out: FakeFollower(files[db], out),
                  leader_first_s=0.0, leader_interval_s=6 * 3600.0, mono=mono, rng=lambda: 1.0)
    w.leader_round = lambda sup: rounds.append(mono.t) and False
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: tmp_path / "data" / f"{db}.sqlite"),
                          follow_done=set(), followers={}, no_replica=set())
    w.start(sup)
    try:
        time.sleep(0.2)
        assert rounds == []                                   # not in its first minute (+ jitter)
        mono.t += 61
        until(lambda: len(rounds) == 1, what="the first round")
        mono.t += 6 * 3600.0                                  # the interval, but not its jitter (rng 1.0: +10 %)
        time.sleep(0.3)
        assert len(rounds) == 1
        mono.t += 0.1 * 6 * 3600.0 + 1
        until(lambda: len(rounds) == 2, what="the second round")
    finally:
        w.stop.set()
        w.thread.join(5)
    d = rw.from_env("A", tmp_path / "r", tmp_path / "s", "", env={})
    assert d.leader_interval_s == 6 * 3600.0 and d.leader_first_s == rw.LEADER_FIRST_S and d.jitter > 0
    assert d.pressure.max_mem == 85.0 and d.pressure.max_cpu == 60.0 and d.pressure.max_psi == 10.0
    e = rw.from_env("A", tmp_path / "r", tmp_path / "s", "", env={"SIZEUP_REPLICA_LEADER_CHECK_MIN": "30",
                                                                  "SIZEUP_REPLICA_LEADER_FIRST_MIN": "10",
                                                                  "SIZEUP_REPLICA_MAX_MEM_PCT": "0",
                                                                  "SIZEUP_REPLICA_MAX_PSI": "0"})
    assert e.leader_interval_s == 1800.0 and e.leader_first_s == 600.0 and e.pressure.max_mem is None
    assert e.pressure.max_psi is None


def _cgroup(root: Path, current: int, limit: int, inactive: int = 0) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "memory.current").write_text(f"{current}\n")
    (root / "memory.max").write_text(f"{limit}\n")
    (root / "memory.stat").write_text(f"anon {current - inactive}\nactive_file 0\ninactive_file {inactive}\n")
    return root


def test_no_check_while_the_container_memory_is_high_said_once_then_unverifiable_after_a_day(tmp_path, ntfy):
    cg = _cgroup(tmp_path / "cg", current=1_850_000_000, limit=2_000_000_000, inactive=50_000_000)
    assert rw.container_memory(str(cg))["pct"] == 90.0               # the working set, as memwatch (#1010) counts it
    cache = rw.container_memory(str(_cgroup(tmp_path / "cg2", 1_900_000_000, 2_000_000_000, 800_000_000)))
    assert cache["pct"] == 55.0 and cache["used"] == 1_900_000_000      # raw 95 %, mostly cache: not busy
    assert rw.container_memory(str(tmp_path / "none")) is None         # no cgroup (a Mac): never busy
    s3, clock, logs = FakeS3(), Clock(), []
    pressure = rw.Pressure(rw.MAX_MEM_PCT, 60.0, memory=lambda: rw.container_memory(str(cg)), cpu_s=lambda: None)
    assert rw.Pressure(rw.MAX_MEM_PCT, memory=lambda: {"pct": 79.0}).busy() == ""   # prod's normal (the leak): quiet
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock, logs, pressure=pressure)
    w.urgent = False                                                    # (past its first round: the full gate)
    w.record({db: {"at": clock.t, "ok": True, "result": "ok", "mode": "quick_check", "by": "leader", "task": "A",
                   "txid": None, "secs": 1.0} for db in rw.DBS})       # verified now
    ran = []
    w.check = lambda path, full, cancel: ran.append(1) or integrity(path, full)
    for _ in range(3):
        assert w.leader_due(sup) >= rw.DEFER_S
    assert ran == [] and len([m for m in logs if "deferred" in m]) == 1     # never checked; said once
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["skipped"] and c["deferred"] and "memory 90%" in c["result"] and not ntfy.got
    clock.t += rw.SKIP_ALERT_S + 1                                      # a day without a verdict: surfaced
    w.leader_due(sup)
    assert [m["title"] for m in ntfy.got] == ["Replica not verifiable: cad.sqlite, hub.sqlite, audio.sqlite"]
    assert "deferred" in s3.doc(KEY)["checks"]["cad"]["result"]
    _cgroup(cg, current=1_000_000_000, limit=2_000_000_000)             # quiet again: checked, and OK again
    assert w.leader_due(sup) >= 6 * 3600.0 and len(ran) == 3
    assert s3.doc(KEY)["checks"]["cad"]["ok"] is True and "cad" not in s3.doc(KEY)["failing"]
    assert any("quiet again" in m for m in logs)


def test_no_check_while_the_hub_cpu_is_high_and_a_busy_hub_cuts_a_round_short(tmp_path, ntfy):
    mono, used = Clock(0.0), [0.0]
    p = rw.Pressure(75.0, 60.0, memory=lambda: None, cpu_s=lambda: used[0], vcpu=0.5, mono=mono)
    for _ in range(7):                                    # 0.4 CPU-s per 10 s of a 0.5 vCPU task: 80 %
        p.sample()
        mono.t += 10
        used[0] += 4.0
    p.sample()
    assert p.cpu_pct() == 80.0 and "CPU 80%" in p.busy() and p.busy(cpu=False) == ""
    used[0] += 0.5
    mono.t += 61
    p.sample()
    mono.t += 30
    used[0] += 1.5
    p.sample()
    assert p.busy() == ""                                 # 10 % now: quiet
    s3, clock = FakeS3(), Clock()
    busy = rw.Pressure(75.0, 60.0, memory=lambda: None, cpu_s=lambda: None)
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock, pressure=busy)
    w.urgent = False                                      # (past its first round)
    w.pressure.busy = lambda cpu=True, psi=True: "CPU 90% of 0.5 vCPU (over 60%)"
    assert w.leader_due(sup) >= rw.DEFER_S and "checks" in s3.doc(KEY) and s3.doc(KEY)["checks"]["cad"]["deferred"]
    # memory rising during a round: the files left wait (the ones done aren't checked again)
    calls = []
    w.pressure.busy = lambda cpu=True, psi=True: "memory 88% (over 85%)" if calls else ""
    w.check = lambda path, full, cancel: calls.append(Path(path).name) or {"ok": True, "result": "ok"}
    assert w.leader_due(sup) >= rw.DEFER_S and calls == ["hub.sqlite"] and w.cut
    assert not w.urgent                                   # a later round's remainder: the full gate, never only 92 %
    assert w.leader_due(sup) >= rw.DEFER_S and calls == ["hub.sqlite"]   # 88 % < 92 %: still waits
    w.pressure.busy = lambda cpu=True, psi=True: ""
    w.leader_due(sup)
    assert calls == ["hub.sqlite", "cad.sqlite", "audio.sqlite"] and w.round_done == set()


def test_every_child_runs_at_nice_19_in_the_idle_io_class(tmp_path, monkeypatch):
    got = []

    class FakePopen:
        pid, returncode = None, 0

        def __init__(self, argv, **kw):
            got.append(argv)

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def communicate(self):
            return '{"ok": true, "result": "ok"}\n', ""
    monkeypatch.setattr(rw.shutil, "which", lambda n: f"/usr/bin/{n}" if n in ("nice", "ionice") else None)
    monkeypatch.setattr(rw.subprocess, "Popen", FakePopen)
    assert rw.run_check(tmp_path / "cad.sqlite", False) == {"ok": True, "result": "ok"}
    assert got[0][:5] == ["/usr/bin/nice", "-n", "19", "/usr/bin/ionice", "-c"] and got[0][5] == "3"
    w = ReplicaWatch(WatchStore(None), Pusher(WatchStore(None), "", ""), "A", tmp_path / "r", tmp_path / "w", "ls.yml")
    w._litestream_follower("cad", tmp_path / "cad.sqlite", tmp_path / "w" / "cad.sqlite")
    assert got[1][:6] == ["/usr/bin/nice", "-n", "19", "/usr/bin/ionice", "-c", "3"] and "litestream" in got[1]
    monkeypatch.setattr(rw.shutil, "which", lambda n: None)          # no ionice in the image: the child does it itself
    assert rw._check_argv(tmp_path / "x", False)[:3] == [rw.sys.executable, "-m", "sizeup.replicawatch"]
    assert rw.idle_io() in (True, False)                             # best effort: never raises


def test_the_check_never_locks_the_leaders_live_database(tmp_path, ntfy, monkeypatch):
    (tmp_path / "data").mkdir()
    live = {db: make_db(tmp_path / "data" / f"{db}.sqlite", 50) for db in rw.DBS}     # what leader()'s db_path names
    writer = sqlite3.connect(live["cad"], timeout=0, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")                         # the app mid-write: holds the write lock throughout
    writer.execute("INSERT INTO transmissions VALUES ('X', 1, 'FG1', 'made up')")
    seen = []
    s3 = FakeS3()
    srcs = {db: make_db(tmp_path / f"src-{db}.sqlite", 50) for db in rw.DBS}

    real_connect = sqlite3.connect

    def connect(target, *a, **kw):                            # every SQLite open the round makes (the check in-process)
        seen.append(Path(str(target).removeprefix("file:").split("?")[0]).resolve())
        return real_connect(target, *a, **kw)
    monkeypatch.setattr(sqlite3, "connect", connect)
    w, sup = leader(tmp_path, s3, ntfy, srcs, check=lambda path, full, cancel: integrity(path, full))
    w.tend_followers(sup)
    assert w.leader_round(sup) is False
    monkeypatch.setattr(sqlite3, "connect", real_connect)
    assert all(s3.doc(KEY)["checks"][db]["ok"] is True for db in rw.DBS)
    work = w.work.resolve()
    assert len(seen) == 3 and all(work in p.parents for p in seen), seen   # only the copies, never /data/<db>.sqlite
    writer.execute("COMMIT")                                     # the app's writer was never in anyone's way
    other = sqlite3.connect(live["cad"], timeout=0, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    other.execute("ROLLBACK")
    other.close()
    writer.close()


def test_a_drain_kills_a_check_in_flight_at_once(world, tmp_path, ntfy, monkeypatch):
    """2026-12-02: a check in flight at the SIGTERM; the drain took 14.9 s (~1 s normally). The drain kills it."""
    files = _files(tmp_path)
    monkeypatch.setattr(rw, "_check_argv", lambda path, full: [rw.sys.executable, "-c", "import time; time.sleep(60)"])
    def check(path, full, cancel):                       # deaf to the role: only halt() can stop it
        return rw.run_check(path, full, cancel=lambda: False, timeout=120)
    a = Task(world, "A", tmp_path)
    a.sup.watch = watch_for(world.s3, "A", tmp_path, ntfy, interval_s=0, leader_first_s=0.0,
                            leader_interval_s=3600.0, check=check, rng=lambda: 0.0,
                            follower=lambda db, p, out: FakeFollower(files[db], out))
    a.start()
    until(lambda: a.sup.role == "active")
    until(lambda: bool(rw._CHILDREN), what="a check running")
    with rw._CHILDREN_LOCK:
        kids = list(rw._CHILDREN)
    t0 = time.monotonic()
    assert finish(a) == 0
    took = time.monotonic() - t0
    assert all(k.poll() is not None for k in kids), "the check outlived the drain"
    assert took < 10, took
    until(lambda: not rw._CHILDREN, what="the check reaped")
    assert not (world.s3.doc(KEY) or {}).get("checks")          # a killed check says nothing (no verdict, no fault)


def test_real_memory_pressure_defers_and_a_missing_psi_file_is_skipped(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    assert rw.memory_psi(str(cg)) is None                                 # cgroup v1 / no PSI: gate skipped
    p = rw.Pressure(rw.MAX_MEM_PCT, None, memory=lambda: {"pct": 60.0}, max_psi=rw.MAX_PSI,
                    psi=lambda: rw.memory_psi(str(cg)))
    assert p.busy() == ""
    (cg / "memory.pressure").write_text("some avg10=3.50 avg60=1.00 avg300=0.20 total=1\n"
                                        "full avg10=1.00 avg60=0.10 avg300=0.00 total=1\n")
    assert rw.memory_psi(str(cg)) == 3.5 and p.busy() == ""
    (cg / "memory.pressure").write_text("some avg10=24.10 avg60=9.00 avg300=2.00 total=9\n"
                                        "full avg10=12.00 avg60=4.00 avg300=1.00 total=5\n")
    assert "memory pressure 24.1%" in p.busy()
    (cg / "memory.pressure").write_text("garbage\n")
    assert rw.memory_psi(str(cg)) is None and p.busy() == ""


def test_a_first_round_under_our_own_restores_load_still_verifies_within_the_deploy_window(tmp_path, ntfy):
    """The deploy waits 10 min for the new leader's verdict; its own followers' first restores load the CPU and page
    cache. The first round (and a round's retries) is held back only by memory over HARD_MEM_PCT."""
    s3, clock = FakeS3(), Clock()
    mem = [70.0]
    p = rw.Pressure(rw.MAX_MEM_PCT, 60.0, memory=lambda: {"pct": mem[0]}, cpu_s=lambda: None, max_psi=10.0,
                    psi=lambda: 40.0)
    p.cpu_pct = lambda: 95.0                                     # busy with our own restores
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock, pressure=p)
    assert w.urgent and p.busy()
    assert w.leader_due(sup) >= 6 * 3600.0                       # verified at once, not deferred
    assert all(s3.doc(KEY)["checks"][db]["ok"] is True for db in rw.DBS) and not w.urgent
    assert w.leader_due(sup) >= rw.DEFER_S and s3.doc(KEY)["checks"]["cad"]["deferred"]   # later rounds: the full gate
    (tmp_path / "b").mkdir()
    w2, sup2 = leader(tmp_path / "b", FakeS3(), ntfy, _files(tmp_path / "b"), clock, pressure=p)
    mem[0] = 93.0                                                # over the hard ceiling: even the first round waits
    assert w2.leader_due(sup2) >= rw.DEFER_S and w2.store.last["checks"]["cad"]["deferred"]


def test_a_check_killed_by_the_kernel_is_not_verifiable_never_silently_cancelled(tmp_path, ntfy, monkeypatch):
    monkeypatch.setattr(rw, "_check_argv", lambda path, full: [
        rw.sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"])   # an OOM kill
    r = rw.run_check(make_db(tmp_path / "x.sqlite", 10), False, timeout=60)
    assert r["ok"] is None and not r.get("cancelled") and "exited -9" in r["result"]
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock, check=lambda p, full, cancel: rw.run_check(p, full, cancel))
    w.leader_round(sup)
    c = s3.doc(KEY)["checks"]["cad"]
    assert c["ok"] is None and "exited -9" in c["result"] and s3.doc(KEY)["errors"]["cad"] == 1


def test_a_file_without_a_verdict_for_a_day_is_said_on_any_look_whatever_kept_it(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock)
    assert w.leader_due(sup) >= 6 * 3600.0 and s3.doc(KEY)["verified"]["cad"] == clock.t
    w.check = lambda path, full, cancel: dict(rw.CANCELLED)     # rounds that end without a word
    clock.t += rw.SKIP_ALERT_S - 60
    w.leader_due(sup)
    assert not ntfy.got
    clock.t += 61
    w.leader_due(sup)
    assert [m["title"] for m in ntfy.got] == ["Replica not verifiable: cad.sqlite, hub.sqlite, audio.sqlite"]
    assert "no verdict" in s3.doc(KEY)["checks"]["cad"]["result"] and "cad" in s3.doc(KEY)["failing"]
    w.leader_due(sup)
    assert len(ntfy.got) == 1                                    # said once
    (tmp_path / "b").mkdir()
    w2, sup2 = leader(tmp_path / "b", FakeS3(), ntfy, _files(tmp_path / "b"), clock)   # a record with no verdict at all
    w2.serving_wall = clock.t - rw.SKIP_ALERT_S - 1
    w2.check = lambda path, full, cancel: dict(rw.CANCELLED)
    w2.leader_due(sup2)
    assert "audio" in w2.store.last["failing"]


def test_halt_kills_a_follower_started_while_it_ran_and_starts_none_after(tmp_path, ntfy):
    class P:
        pid = None

        def __init__(self):
            self.killed = False

        def poll(self):
            return -9 if self.killed else None

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            return self.poll()
    made = []

    def follower(db, db_path, out):                    # halt() lands between the Popen and its registration
        made.append(P())
        w.halt()
        return made[-1]
    w = watch_for(FakeS3(), "A", tmp_path, ntfy, follower=follower)
    sup = SimpleNamespace(role="active", env=SimpleNamespace(db_path=lambda db: tmp_path / "data" / f"{db}.sqlite"))
    w._start_follower(sup, "cad")
    assert made[0].killed
    w._start_follower(sup, "hub")                        # halted: nothing new starts
    assert len(made) == 1


def test_a_look_that_finds_followers_not_restored_does_no_io_and_is_never_held_back(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock()
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock)
    w.urgent = False
    w.pressure.busy = lambda cpu=True, psi=True: "CPU 95% of 0.5 vCPU (over 60%)"
    for db in rw.DBS:
        Path(f"{w._out(db)}-txid").unlink()                  # all three still restoring
    assert w.leader_due(sup) == rw.LEADER_RETRY_S and not w.cut and w.deferred_since is None
    assert not (s3.doc(KEY) or {}).get("checks")             # nothing deferred, nothing checked


def test_the_working_set_from_cgroup_v2_and_v1(tmp_path):
    from sizeup.memdiag import cgroup_memory
    v2 = _cgroup(tmp_path / "v2", current=1_500_000_000, limit=2_000_000_000, inactive=500_000_000)
    assert cgroup_memory(str(v2)) == {"used": 1_500_000_000, "working": 1_000_000_000, "limit": 2_000_000_000,
                                      "pct": 50.0}
    v1 = tmp_path / "v1" / "memory"
    v1.mkdir(parents=True)
    (v1 / "memory.usage_in_bytes").write_text("1000\n")
    (v1 / "memory.limit_in_bytes").write_text("2000\n")
    (v1 / "memory.stat").write_text("cache 900\ninactive_file 1\ntotal_inactive_file 600\n")
    m = cgroup_memory(str(tmp_path / "v1"))
    assert m["working"] == 400 and m["pct"] == 20.0 and m["used"] == 1000


# -- a slow first round never marks a good deploy failed (2026-12-02: audio "skipped: too slow" on a saturated new task,
# the deploy red though the hub was fine) ----------------------------------------------------------------------------

def _skipped(**kw):
    d = record(**kw)
    d["checks"]["audio"].update(ok=None, skipped=True, result="skipped: too slow (over 90 s)")
    return d


def _wait(get, wall0=1140.0, **kw):
    """wait_replicas over get() on made-up clocks (record()'s leader serves at 1000, its checks are at 1130)."""
    c = Clock(0.0)
    ok, msg = dc.wait_replicas(get, BUILD, timeout=600, every=20, clock=c, sleep=lambda s: setattr(c, "t", c.t + s),
                               out=lambda m: None, wall=lambda: wall0 + c.t, **kw)
    return ok, msg, c.t


def test_the_deploy_check_stops_waiting_once_the_hub_will_not_check_again_inside_the_window():
    """#1515: audio "too slow" ends the round; the next is 6 h away, so the rest of the 10 min brought nothing."""
    first = _skipped()
    del first["checks"]["audio"]                                          # not every file yet: waited for
    got, warn = iter([first] * 5 + [_skipped()] * 50), []
    ok, msg, t = _wait(lambda: next(got), warn=warn)
    assert ok and t == 100 and len(warn) == 1 and "won't check again" in warn[0] and "audio.sqlite: skipped" in warn[0]
    deferred, warn = _skipped(), []                                       # the hub busy: looked at again in ~5 min
    deferred["checks"]["audio"].update(deferred=True)
    ok, msg, t = _wait(lambda: deferred, warn=warn)
    assert ok and t == 600 and len(warn) == 1
    assert _wait(lambda: _skipped(), interval=300.0, warn=[])[2] == 600   # a round due inside the window: waited for
    assert _wait(lambda: _skipped(), interval=0.0, warn=[])[2] == 0       # no later rounds at all


def test_the_interval_the_deploy_check_counts_with_is_the_hubs(tmp_path):
    assert dc.LEADER_CHECK_MIN * 60.0 == rw.LEADER_INTERVAL_S
    td = tmp_path / "td.json"

    def interval(*env):
        td.write_text(json.dumps({"containerDefinitions": [{"name": "hub", "environment": list(env)}]}))
        return dc.taskdef_interval(str(td))
    key = "SIZEUP_REPLICA_LEADER_CHECK_MIN"
    assert interval() == rw.LEADER_INTERVAL_S and interval({"name": key, "value": "15"}) == 900.0
    for v in ("", "x", "0", "-1", "45"):
        assert interval({"name": key, "value": v}) == rw._minutes({key: v}, key, rw.LEADER_INTERVAL_S), v


def test_a_newer_build_taking_over_ends_the_deploy_check_well_unless_a_file_is_failing():
    newer = lambda b: b == "e" * 40                                       # noqa: E731
    waiting = record()
    del waiting["checks"]["audio"]

    def over_by(build="e" * 40, **kw):
        return record(leader={"task": "t-next", "build": build, "serving_at": 2000.0}, **kw)
    got, over = iter([waiting, waiting] + [over_by()] * 50), []
    ok, msg, t = _wait(lambda: next(got), newer=newer, over=over)
    assert ok and t == 40 and over == [msg] and "the newer eeeeeee took over" in msg
    ok, msg, t = _wait(lambda: over_by(build="d" * 40), newer=newer)      # an older one (a rollback): waited out, red
    assert not ok and t == 600
    for at in (900.0, 1130.0, 2100.0):                                    # the build before's, ours, the newer one's
        corrupt, restore = over_by(), over_by(failing={"hub": at})
        corrupt["checks"]["cad"].update(at=at, ok=False, result="*** in database main ***")
        restore["checks"]["hub"].update(at=at, ok=None, restore_failed=True, result="litestream restore failed: checksum")
        for bad, name in ((corrupt, "cad.sqlite: corrupt"), (restore, "hub.sqlite: not verifiable")):
            over = []
            ok, msg, t = _wait(lambda: bad, newer=newer, over=over)
            assert not ok and t == 0 and name in msg and over == []
    stale = over_by(failing={"audio": 1100.0})                            # no verdict for 24 h: pushed by the hub, no fault
    stale["checks"]["audio"].update(ok=None, skipped=True, result="no verdict since ...")
    assert _wait(lambda: stale, newer=newer)[0]


def test_replicas_main_says_a_newer_build_took_over_and_is_red_on_a_corrupt_file(monkeypatch, capsys):
    doc = record(leader={"task": "t-next", "build": "e" * 40, "serving_at": 2000.0})
    monkeypatch.setattr(dc, "fetch_watch", lambda bucket, key: doc)
    monkeypatch.setattr(dc, "github_get", lambda token, tries=5: lambda path: {"status": "ahead"})
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    args = ["replicas", "--build", BUILD, "--taskdef", str(ROOT / "deploy/aws/taskdef.json"), "--repo", "o/r"]
    assert dc.main(args) == 0 and "::notice title=A newer build took over::" in capsys.readouterr().out
    doc["checks"]["cad"].update(ok=False, result="*** in database main ***")
    assert dc.main(args) == 1 and "::error title=Replica check failed::cad.sqlite: corrupt" in capsys.readouterr().out


def test_the_deploy_check_passes_with_a_warning_when_a_file_was_only_skipped_after_the_whole_window():
    v = dc.replica_verdict
    assert v(_skipped(), BUILD)[0] == dc.SKIP and "audio.sqlite: skipped (skipped: too slow" in v(_skipped(), BUILD)[1]
    c, warn = Clock(0.0), []
    ok, msg = dc.wait_replicas(lambda: _skipped(), BUILD, timeout=600, every=20, clock=c,
                               sleep=lambda s: setattr(c, "t", c.t + s), out=lambda m: None, warn=warn, interval=300.0,
                               wall=lambda: 1140.0 + c.t)             # (a round due inside it)
    assert ok and c.t >= 600 and len(warn) == 1 and "audio.sqlite: skipped" in warn[0]   # waited the full window
    c, warn = Clock(0.0), []
    got = iter([_skipped()] * 5 + [record()] * 50)                       # a real verdict within the window: taken
    ok, msg = dc.wait_replicas(lambda: next(got), BUILD, timeout=600, every=20, clock=c,
                               sleep=lambda s: setattr(c, "t", c.t + s), out=lambda m: None, warn=warn, interval=300.0,
                               wall=lambda: 1140.0 + c.t)
    assert ok and warn == [] and c.t < 600 and "audio.sqlite: ok" in msg
    corrupt = _skipped()
    corrupt["checks"]["cad"].update(ok=False, result="*** in database main ***")
    restore = _skipped(failing={"hub": 1100.0})
    restore["checks"]["hub"].update(ok=None, restore_failed=True, result="litestream restore failed: checksum")
    still = _skipped(failing={"audio": 1100.0})                          # skipped, and already "not verifiable"
    for bad in (corrupt, restore, still):
        assert v(bad, BUILD)[0] == dc.FAIL
        ok, _ = dc.wait_replicas(lambda: bad, BUILD, timeout=600, every=20, clock=Clock(0.0), sleep=lambda s: None,
                                 out=lambda m: None)
        assert not ok
    none = _skipped()
    del none["checks"]["hub"]                                             # no result at all for a file
    c = Clock(0.0)
    ok, msg = dc.wait_replicas(lambda: none, BUILD, timeout=600, every=20, clock=c,
                               sleep=lambda s: setattr(c, "t", c.t + s), out=lambda m: None, warn=[])
    assert not ok and "hasn't verified hub" in msg


def test_the_deploy_jobs_summary_says_the_warning(tmp_path, monkeypatch, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setattr(dc, "fetch_watch", lambda bucket, key: _skipped())
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert dc.main(["replicas", "--build", BUILD, "--taskdef", str(ROOT / "deploy/aws/taskdef.json"),
                    "--timeout", "0", "--every", "0"]) == 0
    assert "::warning title=Replicas not all verified::" in capsys.readouterr().out
    assert "passed with a warning" in summary.read_text() and "audio.sqlite: skipped" in summary.read_text()


def test_the_first_round_gives_each_file_a_longer_time_box_later_rounds_the_usual(tmp_path, ntfy, monkeypatch):
    budgets = []
    monkeypatch.setattr(rw, "run_check", lambda path, full, cancel, budget=None: budgets.append(budget)
                        or {"ok": True, "result": "ok"})
    s3, clock, mono = FakeS3(), Clock(), Clock(0.0)
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock, check=None, mono=mono)
    w.serving_at = -2000.0                                 # long enough ago: no deadline share in the way
    assert w.urgent and w.first_budget(3) == rw.FIRST_MIN_S
    w.serving_at = 0.0
    assert w.first_budget(1) == rw.FIRST_BUDGET_S == 240.0 and w.first_budget(3) == 180.0   # its share of 540 s
    w.leader_due(sup)
    assert budgets == [180.0, 240.0, 240.0] and not w.urgent   # (hub took no time: cad and audio share the rest)
    w.leader_due(sup)
    assert budgets[3:] == [None] * 3                                       # integrity()'s own: QUICK_BUDGET_S (90 s)
    assert rw.QUICK_BUDGET_S == 90.0
    monkeypatch.undo()                                                     # the real run_check from here
    assert rw._check_argv(Path("/x.sqlite"), False, 240.0)[-3:] == ["--budget", "240", "/x.sqlite"]
    assert "--budget" not in rw._check_argv(Path("/x.sqlite"), False)
    r = rw.run_check(make_db(tmp_path / "big.sqlite", 20000), False, budget=0.0)   # the box reaches the child
    assert r["ok"] is None and r.get("skipped") and "over 0 s" in r["result"]


def test_the_first_round_lands_every_result_inside_the_deploy_window_even_when_every_check_is_slow(tmp_path, ntfy):
    """Worst case: every file's check uses its whole box and is skipped. The round starts LEADER_FIRST_S + the most
    jitter after it serves; each result is recorded as it lands (cheapest first), all of them before the deploy check's
    600 s, so it passes with a warning, never "not verified" because a result was held back."""
    s3, clock, mono = FakeS3(), Clock(1_000_000.0), Clock(0.0)
    seen = []

    def as_deployed():
        doc = json.loads(json.dumps(s3.doc(KEY) or {}))
        doc["leader"] = {"task": "A", "build": BUILD, "serving_at": 1_000_000.0}
        return doc

    def verdict():
        return dc.replica_verdict(as_deployed(), BUILD)

    def slow(path, full, cancel):                        # every check: its whole box, then "too slow"
        b = w.first_budget(w.left)
        seen.append((Path(path).stem, round(mono.t), b, sorted(((s3.doc(KEY) or {}).get("checks") or {}))))
        mono.t += b
        clock.t += b
        return {"ok": None, "skipped": True, "result": f"skipped: too slow (over {b:g} s)"}
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock, check=slow, mono=mono)
    w.serving_at = 0.0
    mono.t = clock.t - 1_000_000.0 + rw.LEADER_FIRST_S + 60.0           # the latest first round (jitter at most 60 s)
    clock.t = 1_000_000.0 + mono.t
    w.leader_due(sup)
    assert [x[0] for x in seen] == ["hub", "cad", "audio"]
    assert seen[1][3] == ["hub"] and seen[2][3] == ["cad", "hub"]        # each recorded while the next one runs
    assert mono.t <= rw.FIRST_DEADLINE_S + 1 < 600
    v, msg = verdict()
    assert v == dc.SKIP and all(f"{db}.sqlite: skipped" in msg for db in rw.DBS)
    c, warn = Clock(0.0), []
    ok, _ = dc.wait_replicas(as_deployed, BUILD, timeout=600, every=20, clock=c, sleep=lambda s: setattr(c, "t", c.t + s),
                             out=lambda m: None, warn=warn)
    assert ok and warn                                                    # passes, with the warning
    assert len(s3.doc(KEY)["skips"]) == 3 and all(n["n"] == 1 for n in s3.doc(KEY)["skips"].values())   # once each


def test_an_old_leaders_corrupt_file_is_never_masked_by_the_new_leaders_skip(tmp_path, ntfy):
    s3, clock = FakeS3(), Clock(900.0)
    w, sup = leader(tmp_path, s3, ntfy, _files(tmp_path), clock)
    w.record({"cad": {"at": 900.0, "ok": False, "result": "*** in database main ***", "mode": "quick_check",
                      "by": "leader", "task": "old", "txid": None, "secs": 1.0}})
    w.record({"cad": {"at": 1100.0, "ok": None, "skipped": True, "result": "skipped: too slow (over 90 s)",
                      "mode": "quick_check", "by": "leader", "task": "new", "txid": None, "secs": 90.0}})
    doc = s3.doc(KEY)
    assert doc["checks"]["cad"]["ok"] is False and doc["checks"]["cad"]["last_skip"] == 1100.0 and "cad" in doc["failing"]
    doc["leader"] = {"task": "new", "build": BUILD, "serving_at": 1000.0}
    for db in ("hub", "audio"):
        doc["checks"][db] = {"at": 1100.0, "ok": True, "result": "ok", "mode": "quick_check", "by": "leader"}
    assert dc.replica_verdict(doc, BUILD)[0] == dc.WAIT                  # not a pass: the corrupt verdict stands
    c = Clock(0.0)
    ok, msg = dc.wait_replicas(lambda: doc, BUILD, timeout=600, every=20, clock=c,
                               sleep=lambda s: setattr(c, "t", c.t + s), out=lambda m: None, warn=[])
    assert not ok and "hasn't verified cad" in msg


def test_close_stops_and_joins_the_thread_and_is_safe_twice(tmp_path, ntfy):
    w = watch_for(FakeS3(), "A", tmp_path, ntfy)
    assert w.close() is True                                  # never started
    sup = SimpleNamespace(role="draining", env=None, follow_done=set(), followers={}, no_replica=set())
    t = w.start(sup)
    assert w.close(5.0) is True and not t.is_alive()
    assert w.close() is True
