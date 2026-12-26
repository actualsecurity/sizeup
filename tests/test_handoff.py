"""The hub's hot/cold deploy (GitHub #247): the S3 single-writer lock (sizeup/leaderlock.py), the supervisor's roles
and handoff (sizeup/handoff.py), the app's fence (sizeup/fence.py). No AWS: a fake S3 with S3's conditional-write
semantics (If-None-Match: * / If-Match: <ETag> -> 412), fake Litestream / app processes in a shared "world" that
records every writer, so a test fails the moment two tasks would write at once."""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from sizeup import aws, handoff
from sizeup.fence import EXIT_FENCED, Fence
from sizeup.handoff import DBS, Env, Supervisor
from sizeup.leaderlock import LeaderLock, LockError, LockLost, S3Object, is_free, txid

CREDS = aws.Credentials("AKIDEXAMPLE", "not-a-secret")


# -- a fake S3 with conditional writes ---------------------------------------------------------------------------

class FakeS3:
    def __init__(self):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.mu = threading.Lock()
        self.n = 0
        self.down: set[str] = set()          # who can't reach it (a partition)
        self.lose_answer: set[str] = set()   # who's next PUT lands but whose answer is lost
        self.unconditional = 0
        self.puts: list[dict] = []

    def sender(self, who: str):
        def send(method, url, headers, body, timeout):
            if who in self.down:
                raise OSError("network unreachable")
            key = urlsplit(url).path.lstrip("/")
            assert headers.get("Authorization", "").startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
            with self.mu:
                cur = self.objects.get(key)
                if method == "GET":
                    if cur is None:
                        return 404, {}, b"<Error><Code>NoSuchKey</Code></Error>"
                    return 200, {"ETag": cur[1]}, cur[0]
                assert method == "PUT"
                inm, im = headers.get("If-None-Match"), headers.get("If-Match")
                if inm is None and im is None:
                    self.unconditional += 1
                if inm == "*" and cur is not None:
                    return 412, {}, b"<Error><Code>PreconditionFailed</Code></Error>"
                if im is not None:
                    if cur is None:
                        return 404, {}, b"<Error><Code>NoSuchKey</Code></Error>"
                    if cur[1] != im:
                        return 412, {}, b"<Error><Code>PreconditionFailed</Code></Error>"
                self.n += 1
                etag = f'"{self.n:032x}"'
                self.objects[key] = (bytes(body), etag)
                self.puts.append({"who": who, **json.loads(body)})
                if who in self.lose_answer:
                    self.lose_answer.discard(who)
                    raise OSError("timed out (the write landed)")
                return 200, {"ETag": etag}, b""
        return send

    def doc(self, key="sizeup-hub/leader.json") -> dict | None:
        cur = self.objects.get(key)
        return json.loads(cur[0]) if cur else None

    def overwrite(self, doc: dict, key="sizeup-hub/leader.json") -> None:
        with self.mu:
            self.n += 1
            self.objects[key] = (json.dumps(doc).encode(), f'"{self.n:032x}"')


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def wall(self) -> float:
        return self.t

    def mono(self) -> float:
        return self.t - 999_000.0      # another epoch, the same rate


def lock_for(s3: FakeS3, who: str, clock: Clock | None = None, **kw) -> LeaderLock:
    obj = S3Object("bucket", "sizeup-hub/leader.json", "us-east-1", endpoint="https://s3.test", send=s3.sender(who),
                   creds=lambda: CREDS)
    if clock is not None:
        kw.update(wall=clock.wall, mono=clock.mono)
    return LeaderLock(obj, who, "sha", log=lambda m: None, **kw)


# -- the lock ------------------------------------------------------------------------------------------------------

def test_acquire_on_a_new_bucket_creates_generation_1_and_a_second_task_stands_by():
    s3, c = FakeS3(), Clock()
    a, b = lock_for(s3, "A", c), lock_for(s3, "B", c)
    assert a.try_take() == {"_created": True}
    assert a.generation == 1 and a.held()
    assert b.try_take() is None and not b.held()
    d = s3.doc()
    assert d["holder"] == "A" and d["state"] == "held" and d["generation"] == 1 and d["expires_at"] == c.t + 30
    assert s3.unconditional == 0                      # every write is conditional


def test_renew_extends_the_lease_and_without_renewal_it_runs_out_on_the_holders_side_first():
    s3, c = FakeS3(), Clock()
    a, b = lock_for(s3, "A", c), lock_for(s3, "B", c)
    a.try_take()
    c.t += 9
    a.renew()
    assert s3.doc()["expires_at"] == c.t + 30
    c.t += 19.9
    assert a.held()                                   # 20 s after the last renew was sent: still ours
    c.t += 0.2
    assert not a.held()                               # ... no more: the holder stops writing here
    assert b.try_take() is None                       # the taker still waits (expires_at + 5 s grace)
    c.t += 14.8
    assert b.try_take() is None
    c.t += 0.3                                        # 35 s after the renew was sent
    prev = b.try_take()
    assert prev["holder"] == "A" and b.generation == 2
    with pytest.raises(LockLost):                     # the stale holder can't renew: fenced
        a.renew()
    assert not a.held()


def test_release_records_positions_and_the_next_taker_gets_them_with_generation_plus_one():
    s3, c = FakeS3(), Clock()
    a, b = lock_for(s3, "A", c), lock_for(s3, "B", c)
    a.try_take()
    tag = a.release({"cad": "0000000000000064"}, clean=True)
    d = s3.doc()
    assert d["state"] == "released" and d["clean"] is True and d["positions"] == {"cad": "0000000000000064"}
    assert d["generation"] == 1 and tag and not a.held()
    prev = b.try_take()
    assert prev["positions"] == {"cad": "0000000000000064"} and b.generation == 2
    with pytest.raises(LockLost):
        a.release(None, clean=False)                  # not ours: never written


def test_fencing_a_stale_writer_refuses_renew_and_release():
    s3, c = FakeS3(), Clock()
    a = lock_for(s3, "A", c)
    a.try_take()
    s3.overwrite({"state": "held", "holder": "Z", "generation": 9, "expires_at": c.t + 30})   # someone else wrote it
    with pytest.raises(LockLost):
        a.renew()
    assert a.generation == 0 and not a.held()
    with pytest.raises(LockLost):
        a.release({}, clean=True)
    assert s3.doc()["holder"] == "Z"


def test_two_takers_at_once_exactly_one_wins():
    s3, c = FakeS3(), Clock()
    a, b = lock_for(s3, "A", c), lock_for(s3, "B", c)
    real = s3.sender("B")
    raced = {}

    def b_send(method, url, headers, body, timeout):     # A writes between B's read and B's write
        if method == "PUT" and not raced:
            raced["a"] = a.try_take()
        return real(method, url, headers, body, timeout)
    b.obj.send = b_send
    assert b.try_take() is None
    assert raced["a"] == {"_created": True} and a.generation == 1 and s3.doc()["holder"] == "A"


def test_a_renew_whose_answer_was_lost_is_recognised_and_the_lease_stays_conservative():
    s3, c = FakeS3(), Clock()
    a = lock_for(s3, "A", c)
    a.try_take()
    c.t += 10
    s3.lose_answer.add("A")
    with pytest.raises(LockError):
        a.renew()                                     # landed, but we don't know
    c.t += 2
    a.renew()                                         # 412 on the old ETag: it is our own write -> carry on, then renew
    assert a.held() and s3.doc()["holder"] == "A" and s3.doc()["generation"] == 1


def test_a_take_whose_answer_was_lost_is_adopted():
    s3, c = FakeS3(), Clock()
    a = lock_for(s3, "A", c)
    s3.lose_answer.add("A")
    with pytest.raises(LockError):
        a.try_take()
    assert a.try_take() == {"_adopted": True} and a.generation == 1 and a.held()


def test_retake_only_our_own_untouched_release():
    s3, c = FakeS3(), Clock()
    a, b = lock_for(s3, "A", c), lock_for(s3, "B", c)
    a.try_take()
    tag = a.release({}, clean=True)
    assert a.retake(tag) and a.generation == 2 and a.held()
    tag = a.release({}, clean=True)
    b.try_take()
    assert not a.retake(tag) and s3.doc()["holder"] == "B"


def test_is_free_and_txid():
    assert is_free(None, 0) and is_free({"state": "released"}, 0)
    assert not is_free({"state": "held", "expires_at": 100}, 104) and is_free({"state": "held", "expires_at": 100}, 105.1)
    assert not is_free({"state": "held", "expires_at": "?"}, 1e12)
    assert txid("00000000000000ff") == 255 and txid(7) == 7 and txid("zz") is None and txid(True) is None


def test_the_s3_requests_are_signed_conditional_puts(monkeypatch):
    seen = []

    def send(method, url, headers, body, timeout):
        seen.append((method, url, dict(headers)))
        return (404, {}, b"") if method == "GET" else (200, {"ETag": '"e1"'}, b"")
    obj = S3Object("sizeup-hub-backups-x", "sizeup-hub/leader.json", "us-east-1", send=send, creds=lambda: CREDS)
    assert obj.put({"a": 1}, if_none_match=True) == '"e1"'
    m, url, h = seen[-1]
    assert m == "PUT" and url == "https://sizeup-hub-backups-x.s3.us-east-1.amazonaws.com/sizeup-hub/leader.json"
    assert h["If-None-Match"] == "*" and "if-none-match" in h["Authorization"]
    obj.put({"a": 2}, if_match='"e1"')
    assert seen[-1][2]["If-Match"] == '"e1"' and "if-match" in seen[-1][2]["Authorization"]
    with pytest.raises(ValueError):
        obj.put({"a": 3})                             # never unconditional


# -- the world: fake Litestream and app, shared by every task -------------------------------------------------------

class World:
    def __init__(self, replica: dict | None = None):
        self.s3 = FakeS3()
        self.replica: dict[str, int | None] = dict(replica or {db: 100 for db in DBS})
        self.mu = threading.Lock()
        self.alive: dict[str, set] = {"app": set(), "litestream": set()}
        self.violations: list[str] = []
        self.log: list[tuple[float, str, str]] = []
        self.restore_delay: dict[str, float] = {}
        self.warm_delay: dict[str, float] = {}      # the gated app's warm-up, per task (inf: never warm)
        self.build_delay: dict[str, float] = {}     # after "run": answering "updating" this long, then the CAD serves
        self.connector_down: set[str] = set()       # whose cloudflared never connects
        self.app_fails: set[str] = set()
        self.rogue = False                  # something else moves the replica (a writer from before the lock)
        self.rogue_at: float | None = None  # ... once, at this time (monotonic): its Litestream's next sync
        self.truncate_busy: dict[str, float] = {}   # db -> until when (monotonic) a TRUNCATE checkpoint of it is busy
        self.checkpoint_fails: set[str] = set()     # ... and whose checkpoint with the app stopped fails too
        self.ls_first: dict[str, int] = {}  # Litestream's first position past the replica's (+1: its own snapshot)
        self.follower_hangs: set[str] = set()   # whose followers need a SIGKILL to stop
        self.ls_version = (0, 5, 18)
        self.init_fails: dict[str, int] = {}    # whose app's migration fails at "init", after writing this many changes
        self.pids = 1000

    def event(self, task: str, what: str) -> None:
        with self.mu:
            self.log.append((time.monotonic(), task, what))

    def when(self, task: str, what: str) -> float:
        return next(t for t, k, w in self.log if k == task and w == what)

    def up(self, task: str, kind: str) -> None:
        with self.mu:
            self.alive[kind].add(task)
            if kind in self.alive and len(self.alive[kind]) > 1:
                self.violations.append(f"two {kind}s at once: {sorted(self.alive[kind])}")
            self.log.append((time.monotonic(), task, f"{kind} up"))

    def down(self, task: str, kind: str) -> None:
        with self.mu:
            self.alive[kind].discard(task)
            self.log.append((time.monotonic(), task, f"{kind} down"))


class FakeProc:
    def __init__(self, world: World, task: str, kind: str, on_poll=None, track: bool = True):
        world.pids += 1
        self.pid, self.world, self.task, self.kind, self.on_poll = world.pids, world, task, kind, on_poll
        self.code = None
        self.track = track
        if track:
            world.up(task, kind)

    def poll(self):
        if self.code is None and self.on_poll:
            self.on_poll(self)
        return self.code

    def _end(self, code):
        if self.code is None:
            self.code = code
            if self.track:
                self.world.down(self.task, self.kind)

    def stop(self, timeout, sig=None):
        if self.kind.startswith("follower") and self.task in self.world.follower_hangs:
            self._end(-9)                     # didn't stop on SIGTERM: SIGKILLed (maybe half way through a file)
        self._end(0)
        return self.code

    def kill(self):
        self._end(-9)


class FakeApp(FakeProc):
    """The gated app (sizeup/app.py run_gated) as its supervisor sees it, moved on by poll(): "warm" after its
    warm-up; the gate's "init" -> the databases made (only with a fresh lease, like the app's fence) and "ok";
    "run" -> it writes (an app in the world) and its port answers ("updating" for build_delay, then it serves)."""

    def __init__(self, env: FakeEnv, gate: Path, lease: Path):
        self.env, self.gate, self.lease = env, gate, lease
        self.answer = Path(f"{gate}.answer")
        self.t0, self.phase = time.monotonic(), "warming"
        super().__init__(env.world, env.task, "app", self._step, track=False)

    def _say(self, text: str) -> None:
        self.answer.write_text(text + "\n")

    def _step(self, _p) -> None:
        try:
            said = self.gate.read_text().strip()
        except OSError:
            said = ""
        if self.phase == "warming":
            if time.monotonic() - self.t0 < self.world.warm_delay.get(self.task, 0.0):
                return
            self._say("warm")
            self.phase = "warm"
        if said in ("init", "run") and self.phase == "warm":
            if not Fence(self.lease, log=lambda m: None).ok():
                self._say("error: no fresh lease")
                self._end(75)
                return
            self.track = True                                  # a writer from here: it opens the databases
            self.world.up(self.task, "app")
            if said == "init":
                self.env.calls.append("init_state")
                # the ordering rule: nothing migrates a file Litestream hasn't confirmed (a file with a replica)
                unseen = sorted(db for db in DBS if self.world.replica[db] is not None and db not in self.env.confirmed)
                if unseen or self.task not in self.world.alive["litestream"]:
                    self.world.violations.append(f"{self.task} migrated {unseen or 'everything'} before Litestream "
                                                 "replicated it")
                if self.task in self.world.init_fails:
                    n = self.world.init_fails[self.task]
                    if n:
                        self.env.written = {"cad": n}              # a migration in autocommit, part of it applied
                    self._say("error: OperationalError: a made-up migration failed")
                    self._end(1)
                    return
                for db in DBS:
                    self.env.db_path(db).touch()
                self._say("ok")
                self.phase = "ready"
        if said == "run" and self.phase in ("warm", "ready"):
            self.env.calls.append("app")
            self.env.written = {db: 5 for db in DBS}         # what it writes while it runs
            self.phase, self.run_at = "listening", time.monotonic()
        if self.phase == "listening" and time.monotonic() - self.run_at >= self.world.build_delay.get(self.task, 0.0):
            self.phase = "serving"


class FakeEnv(Env):
    def __init__(self, world: World, task: str, root: Path):
        super().__init__("cfg.toml", root / "data", "ls.yml", "sock", port=0)
        self.state_dir.mkdir(parents=True)
        self.world, self.task = world, task
        self.calls: list[str] = []
        self.app: FakeProc | None = None
        self.written: dict[str, int] = {}
        self.confirmed: set[str] = set()      # the files this task's Litestream has confirmed in S3

    def plan(self, db):
        self.calls.append(f"plan {db}")
        if self.world.rogue and self.world.replica[db] is not None:
            self.world.replica[db] += 1
        if self.world.rogue_at is not None and time.monotonic() >= self.world.rogue_at and db == "cad":
            self.world.rogue_at = None
            self.world.replica[db] += 1
        return self.world.replica[db]

    def follower(self, db, out):
        self.calls.append(f"follower {db}")
        out.parent.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        delay = self.world.restore_delay.get(self.task, 0.0)

        def follow(p):
            if self.world.replica[db] is None:
                p._end(0)                             # -if-replica-exists: none
                return
            if time.monotonic() - start < delay:
                return
            out.write_bytes(b"SQLite format 3\0")
            Path(f"{out}-txid").write_text(f"{self.world.replica[db]:016x}\n")
        return FakeProc(self.world, self.task, f"follower {db}", follow, track=False)

    def restore(self, db, out):
        self.calls.append(f"restore {db}")
        out.write_bytes(b"SQLite format 3\0")
        return self.world.replica[db]

    def litestream_version(self):
        return self.world.ls_version

    def checkpoint(self, path):
        self.calls.append(f"checkpoint {Path(path).stem}")
        assert self.task not in self.world.alive["litestream"] and self.task not in self.world.alive["app"]
        if Path(path).stem in self.world.checkpoint_fails:
            raise RuntimeError(f"{Path(path).name}: the checkpoint was blocked")

    def truncate_wal(self, path, busy_s=2.0):
        db = Path(path).stem
        self.calls.append(f"truncate {db}")
        assert self.task not in self.world.alive["litestream"]      # never under a running Litestream
        return "busy (a reader or a writer in its way)" if time.monotonic() < self.world.truncate_busy.get(db, 0) else ""

    def replicate(self):
        self.calls.append("replicate")
        self.confirmed = set()
        self.snapshotted: set[str] = set()
        return FakeProc(self.world, self.task, "litestream")

    def position(self, db, timeout, wait=True):
        """`litestream sync -wait` while the app may run: Litestream's first sync of a promoted file is its own
        snapshot, one past the replica (ls_first overrides it); a file with no replica yet once the app made it; a
        Litestream with its own state of the file (a retake: the .<db>.sqlite-litestream dir) takes none."""
        self.calls.append(f"position {db}")
        assert self.task in self.world.alive["litestream"]
        if self.world.replica[db] is None:
            if not self.db_path(db).exists():
                raise RuntimeError(f"litestream sync {db}: database not found")
            self.world.replica[db] = 0
        meta = self.db_path(db).with_name(f".{db}.sqlite-litestream")    # Litestream's own state of the file
        if db not in self.snapshotted and not meta.exists():  # none (a promoted file): its own snapshot first
            meta.mkdir(parents=True, exist_ok=True)
            self.snapshotted.add(db)
            self.world.replica[db] = self.world.ls_first.pop(db, self.world.replica[db] + 1)
        self.confirmed.add(db)
        return self.world.replica[db], self.world.replica[db]

    def sync(self, db, timeout):
        self.calls.append(f"sync {db}")
        assert self.task in self.world.alive["litestream"] and self.task not in self.world.alive["app"]
        n = self.written.pop(db, 0)
        if self.world.replica[db] is None:
            self.world.replica[db] = 0
        self.world.replica[db] += n
        return self.world.replica[db]

    def start_app(self, env):
        self.calls.append("app start")
        assert env.get("SIZEUP_LEASE_FILE") and env.get("SIZEUP_APP_GATE")
        self.app = FakeApp(self, Path(env["SIZEUP_APP_GATE"]), Path(env["SIZEUP_LEASE_FILE"]))
        return self.app

    def _serving(self) -> bool:
        return self.app is not None and self.app.poll() is None and self.app.phase == "serving"

    def app_answers(self):
        return self.app is not None and self.app.poll() is None and self.app.phase in ("listening", "serving")

    def app_healthy(self):
        return self._serving() and self.task not in self.world.app_fails

    def connector_ready(self):
        return self.task not in self.world.connector_down

    def quick_check(self, path):
        return "ok"

    def warm_caches(self, deadline_s):
        self.calls.append("warm_caches")


FAST = dict(POLL_S=0.05, CATCHUP_S=2.0, RESTORE_S=4.0, APP_READY_S=1.5, CONNECTOR_READY_S=0.2, APP_STOP_S=1.0,
            SYNC_S=2.0, LITESTREAM_STOP_S=1.0, OVERLAP_S=3.0, RETAKE_S=0.8, STOP_TIMEOUT_S=6.0, REDRAIN_S=1.5,
            RENEW_S=0.15, RETAKE_MIN_LEFT_S=1.0, CREATED_WAIT_S=0.1, KILL_MARGIN_S=0.3, INIT_S=2.0, APP_LISTEN_S=1.0,
            WARM_APP_RETRY_S=0.3, REPLICATING_S=1.0)
LEASE = dict(ttl=1.0, safety=0.4, grace=0.3)        # holder: 0.6 s after a renew; taker: 1.3 s
# For tests that never let a lease run out (no takeover, no partition): the holder may write 3 s after a renew, so a
# loaded CI runner starving the process for over 0.6 s doesn't fence it (2026-12-02: a Litestream-restart test fenced
# in its drain on a busy shard, "the lease wasn't renewed in time", exit 3).
ROOMY_LEASE = dict(ttl=4.0, safety=1.0, grace=0.3)
# For tests where every change of leader is a release: no lease can run out, however long the runner stalls.
ENDLESS_LEASE = dict(ttl=600.0, safety=1.0, grace=0.3)


class Task:
    def __init__(self, world: World, name: str, tmp: Path, lease: dict | None = None, **timing):
        self.world, self.name = world, name
        root = tmp / name
        self.env = FakeEnv(world, name, root)
        obj = S3Object("bucket", "sizeup-hub/leader.json", "us-east-1", endpoint="https://s3.test",
                       send=world.s3.sender(name), creds=lambda: CREDS)
        self.lock = LeaderLock(obj, name, "sha", log=lambda m: None, **(lease or LEASE))
        self.sup = Supervisor(self.lock, self.env, root / "run", root / "shared", control_port=0, timing={**FAST, **timing})
        self.code = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        self.code = self.sup.run()

    def start(self) -> Task:
        self.thread.start()
        return self

    def wait(self, timeout=15.0) -> int | None:
        self.thread.join(timeout)
        return self.code

    @property
    def leader_file(self) -> Path:
        return self.sup.leader_file


def close(task: Task, timeout: float = 10.0) -> None:
    """Fully stop a Task (a no-op if it ended): the supervisor told to end, its thread joined, bounded."""
    if task.thread.is_alive():
        task.sup.t.update(RETAKE_S=1e9, OVERLAP_S=0.1)
        task.sup.on_term()
        task.thread.join(timeout)
    for srv in (getattr(task.sup, "control_srv", None), task.sup.updating_srv):
        if srv is not None:
            srv.shutdown()
            srv.server_close()
    close_watch = getattr(task.sup.watch, "close", None)
    if close_watch is not None:
        close_watch(5.0)


@pytest.fixture(autouse=True)
def no_thread_outlives_its_test(monkeypatch):
    """#1087: every Task a test started is stopped and joined (its watch too), then any thread the test started must be
    gone (bounded wait): a leftover supervisor thread keeps writing into the deleted tmp dir during the next test
    on the worker (tests/test_live_ab.py's write watcher caught one)."""
    before = {t.ident for t in threading.enumerate()}
    tasks: list[Task] = []
    real = Task.start

    def start(self):
        tasks.append(self)
        return real(self)
    monkeypatch.setattr(Task, "start", start)
    yield
    for t in tasks:
        close(t)
    end = time.monotonic() + 5.0
    while True:
        left = [t for t in threading.enumerate() if t.ident not in before and t.is_alive()]
        if not left or time.monotonic() > end:
            break
        time.sleep(0.02)
    assert not left, f"threads outlived the test: {[t.name for t in left]}"


def finish(task: Task) -> int | None:
    """The end of a test: stop it quickly (no retake, a short overlap)."""
    task.sup.t.update(RETAKE_S=1e9, OVERLAP_S=0.1)
    task.sup.on_term()
    return task.wait()


def until(cond, timeout=10.0, what="condition") -> None:
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.02)


def health(task: Task) -> int:
    port = task.sup.control_srv.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.fixture
def world():
    return World()


def test_a_cold_start_with_no_lock_takes_generation_1_and_serves(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active", what="A active")
    assert a.lock.generation == 1 and world.s3.doc()["phase"] == "serving"
    assert a.leader_file.read_text().strip() == "1"
    assert a.env.calls.index("replicate") < a.env.calls.index("init_state") < a.env.calls.index("app")
    for db in DBS:
        assert a.env.db_path(db).exists() and not a.sup.staged(db).exists()      # promoted
    lease = json.loads(a.sup.lease_file.read_text())
    assert lease["generation"] == 1 and lease["litestream_pid"] and lease["valid_until"] > time.monotonic()
    assert health(a) == 200
    assert finish(a) == 0
    assert world.s3.doc()["state"] == "released" and world.s3.doc()["clean"] is True
    assert not a.leader_file.exists() and world.violations == []


def test_the_standby_never_writes_never_replicates_never_connects(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    world.restore_delay["B"] = 0.6
    b = Task(world, "B", tmp_path).start()
    until(lambda: b.sup.role == "standby", what="B standby")
    assert health(b) == 503                                   # not warm yet: ECS doesn't stop A for it
    until(lambda: b.sup.warm(), what="B warm")
    assert health(b) == 200 and b.sup.status()["role"] == "standby"
    time.sleep(0.5)
    assert not ({"replicate", "app", "init_state"} & set(b.env.calls))
    assert "B" not in world.alive["app"] and "B" not in world.alive["litestream"]
    assert not b.leader_file.exists()                         # the connector never starts
    assert not any(b.env.db_path(db).exists() for db in DBS)  # only /data/standby/ is written
    assert all(b.sup.staged(db).exists() for db in DBS)
    assert all(p["who"] != "B" for p in world.s3.puts)       # never touched the lock
    b.sup.on_term()                                           # a standby stopped: it just goes
    assert b.wait() == 0 and world.s3.doc()["holder"] == "A" and a.sup.role == "active"
    finish(a)


def test_the_handoff_old_drains_syncs_releases_new_catches_up_and_serves(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    a.sup.on_term()                                           # ECS: B is healthy, A is stopped
    assert a.wait() == 0
    until(lambda: b.sup.role == "active", what="B active")
    rel = next(p for p in world.s3.puts if p["state"] == "released" and p["who"] == "A")
    assert rel["clean"] and {db: int(v, 16) for db, v in rel["positions"].items()} == {db: 106 for db in DBS}    # 100, its snapshot, 5 writes
    assert b.lock.generation == a.lock.generation + 0 or b.lock.generation == 2
    assert world.s3.doc()["holder"] == "B" and world.s3.doc()["generation"] == 2 and world.s3.doc()["phase"] == "serving"
    # the order: A's app gone, A's Litestream gone (after its sync), the release, then B's Litestream, then B writes
    t = world.when
    assert t("A", "app down") < t("A", "litestream down") < t("B", "litestream up") < t("B", "app up")
    assert b.env.calls.index("replicate") < b.env.calls.index("init_state") < b.env.calls.index("app")
    assert [c for c in a.env.calls if c.startswith("sync")] == [f"sync {db}" for db in DBS]
    assert b.sup.positions == {db: f"{106:016x}" for db in DBS}         # caught up to the release, by the followers
    assert not any(c.startswith("restore") for c in b.env.calls)        # incremental: no full restore
    assert any("the new leader B serves" in e for e in a.sup.events)
    assert not a.leader_file.exists() and b.leader_file.exists()
    assert world.violations == []
    finish(b)


def test_a_crashed_leader_its_lease_runs_out_and_the_standby_takes_over(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    world.s3.down.add("A")                                    # A can't renew (frozen, partitioned: the same to B)
    assert a.wait() == handoff.EXIT_FENCED                    # it fences itself: app and Litestream killed
    until(lambda: b.sup.role == "active", what="B takes over")
    assert world.when("A", "app down") < world.when("B", "app up")
    assert world.when("A", "litestream down") < world.when("B", "litestream up")
    assert b.lock.generation == 2 and not a.leader_file.exists()
    assert world.violations == []
    finish(b)


def test_split_brain_the_lock_written_by_another_fences_the_old_leader_at_once(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    world.s3.overwrite({"v": 1, "state": "held", "holder": "Z", "generation": 7, "expires_at": time.time() + 60,
                        "phase": "serving", "nonce": "x"})
    t0 = time.monotonic()
    assert a.wait() == handoff.EXIT_FENCED
    assert time.monotonic() - t0 < 1.0                        # at its next renew, not when the lease runs out
    assert "A" not in world.alive["app"] and "A" not in world.alive["litestream"]
    assert not a.leader_file.exists() and not a.sup.lease_file.exists()
    assert any(e.startswith("FENCED") for e in a.sup.events)


def test_a_new_task_that_never_gets_warm_is_never_healthy_and_the_old_one_carries_on(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    world.restore_delay["B"] = 1e9
    b = Task(world, "B", tmp_path).start()
    until(lambda: b.sup.role == "standby")
    time.sleep(0.6)
    assert health(b) == 503 and a.sup.role == "active"        # ECS never stops A; the circuit breaker rolls back
    b.sup.on_term()
    assert b.wait() == 0 and world.s3.doc()["holder"] == "A" and world.s3.doc()["generation"] == 1
    finish(a)


def test_a_new_task_that_fails_before_writing_hands_back_and_the_old_one_takes_it_back(world, tmp_path):
    # RETAKE_S: A takes nothing back until B has given up (a starved B would otherwise find the lock already retaken);
    # the other bounds are out of the way, so only that order decides
    a = Task(world, "A", tmp_path, lease=ENDLESS_LEASE, RETAKE_S=1e9, OVERLAP_S=600.0, STOP_TIMEOUT_S=600.0,
             APP_READY_S=60.0)
    ahead = [0.0]                                             # A's supervisor's clock, moved on by the test
    a.sup.mono = lambda: time.monotonic() + ahead[0]
    a.start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path, lease=ENDLESS_LEASE).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    b.env.quick_check = lambda path: "*** in database main ***"     # B's copy is bad: it never starts writing
    a.sup.on_term()
    until(lambda: b.code is not None, what="B gives up")
    a.sup.t["RETAKE_S"] = 0.0
    assert b.code == 1 and "replicate" not in b.env.calls and "app" not in b.env.calls
    until(lambda: a.sup.role == "active" and "A" in world.alive["app"], what="A takes it back")
    assert any("taken back" in e for e in a.sup.events) and a.leader_file.exists()
    assert world.s3.doc()["holder"] == "A" and world.s3.doc()["generation"] == 3   # A 1, B 2, A 3
    ahead[0] = a.sup.t["STOP_TIMEOUT_S"] - a.sup.t["REDRAIN_S"]      # as late as that after the SIGTERM
    assert a.wait(10) == 0                                    # it drains again before ECS's SIGKILL
    assert any("draining again before ECS stops this task" in e for e in a.sup.events)
    assert world.s3.doc()["state"] == "released" and world.violations == []


def test_a_new_task_that_wrote_then_failed_is_never_resumed_over_the_next_task_restores(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    world.app_fails.add("B")                                  # B's app wrote, then never answered /healthz
    a.sup.on_term()
    until(lambda: b.code is not None, what="B gives up")
    assert b.code == 1 and not b.leader_file.exists()
    assert a.wait(10) == 0                                    # A's files are behind B's writes: not resumed from
    assert any("moved on since our release" in e for e in a.sup.events)
    assert "A" not in world.alive["app"]
    c = Task(world, "C", tmp_path).start()                    # ECS's next task (or the rollback) takes over
    until(lambda: c.sup.role == "active", what="C active")
    assert c.sup.positions == {db: f"{112:016x}" for db in DBS}   # with B's snapshot and writes
    assert world.violations == []
    finish(c)


def test_nobody_takes_it_within_t_the_old_leader_takes_it_back(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    a.sup.on_term()                                           # no standby at all (or it died)
    until(lambda: any("taken back" in e for e in a.sup.events), what="retake")
    until(lambda: "A" in world.alive["app"])
    assert a.wait(10) == 0 and world.violations == []


def test_no_backup_but_a_leader_ran_before_refuses_to_start_empty(world, tmp_path):
    world.s3.overwrite({"v": 1, "state": "released", "holder": "OLD", "generation": 3, "positions": None,
                        "clean": False, "nonce": "n"})
    world.replica = {db: None for db in DBS}
    a = Task(world, "A", tmp_path).start()
    assert a.wait() == 1
    assert "app" not in a.env.calls and "replicate" not in a.env.calls
    assert any("refusing to start empty" in e for e in a.sup.events)


def test_a_first_start_ever_with_no_backup_creates_the_databases(world, tmp_path):
    world.replica = {db: None for db in DBS}
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    assert a.sup.no_replica == set(DBS) and "init_state" in a.env.calls
    assert finish(a) == 0


def test_a_replica_that_moves_while_we_hold_the_lock_is_never_promoted(world, tmp_path):
    world.rogue = True                                        # a hub from before the lock, still writing
    a = Task(world, "A", tmp_path).start()
    assert a.wait() == 1
    assert "app" not in a.env.calls and any("another writer" in e for e in a.sup.events)


# -- Litestream's cadence (SIZEUP_LITESTREAM_SYNC_S: the WAL read into a file for S3 every 30 s, not every second) ---

def test_a_first_lock_waits_longer_than_one_sync_interval_for_a_writer_from_before_it(world, tmp_path):
    # a hub from before the lock syncs only every interval: the wait must be longer than one, whatever it is set to
    assert handoff.CREATED_WAIT_S > handoff.LITESTREAM_SYNC_S >= 30
    assert handoff.created_wait_s(30) == 40 and handoff.created_wait_s(120) > 120 and handoff.created_wait_s(1) > 1
    world.rogue_at = time.monotonic() + 0.6                   # its next sync lands well after the takeover's first look
    a = Task(world, "A", tmp_path, CREATED_WAIT_S=1.0).start()
    assert a.wait() == 1
    assert "app" not in a.env.calls and "replicate" not in a.env.calls
    assert any("another writer" in e for e in a.sup.events)


def test_only_a_first_lock_waits_a_takeover_from_a_release_never_does(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path, CREATED_WAIT_S=1e9).start()          # (it would never finish waiting)
    until(lambda: b.sup.warm() and b.sup.role == "standby", what="B warm")
    a.sup.on_term()
    until(lambda: b.sup.role == "active", what="B active")
    assert a.wait() == 0 and finish(b) == 0 and world.violations == []


@pytest.mark.parametrize("raw, want", [(None, 30), ("", 30), ("30", 30), (" 45 ", 45), ("1", 1), ("0", 1), ("-5", 1),
                                       ("100000", 300), ("30s", 30), ("2.5", 30), ("soon", 30)])
def test_the_sync_interval_from_the_environment_is_always_a_duration_litestream_takes(raw, want):
    assert handoff.sync_interval_s({} if raw is None else {handoff.SYNC_ENV: raw}) == want


def test_a_litestream_started_again_while_serving_is_asked_to_sync_at_once(world, tmp_path, monkeypatch):
    # by itself it would first read the WAL a whole interval after it started: what the app wrote meanwhile unreplicated
    monkeypatch.setattr(handoff, "LITESTREAM_BACKOFF", (0.1, 0.5))
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    n = len(a.env.calls)
    a.sup.litestream._end(1)                                  # Litestream dies under the serving app
    until(lambda: a.env.calls[n:].count("replicate") == 1, what="Litestream started again")
    until(lambda: [c for c in a.env.calls[n:] if c.startswith("position")] == [f"position {db}" for db in DBS],
          what="a sync of each file asked for")
    time.sleep(1.3)
    assert len([c for c in a.env.calls[n:] if c.startswith("position")]) == len(DBS)      # once each: not a poll
    # ... and only after a TRUNCATE checkpoint of every file: its first sync of each is then a full snapshot
    assert a.env.calls[n:n + 4] == [*(f"truncate {db}" for db in DBS), "replicate"]
    assert a.sup.suspect == {} and a.sup.restarts == 1
    assert a.sup.role == "active" and finish(a) == 0 and world.violations == []
    assert world.s3.doc()["clean"] is True


def test_the_truncate_checkpoint_says_done_only_when_it_completed(tmp_path):
    import sqlite3
    env = Env("cfg.toml", tmp_path, "ls.yml", "sock", port=0)
    path = env.db_path("cad")
    assert env.truncate_wal(path) == ""                                # no file: nothing was written
    app = sqlite3.connect(path, isolation_level=None)                 # the app: its connection stays open
    app.execute("PRAGMA journal_mode = WAL")
    app.execute("CREATE TABLE made_up (i INTEGER PRIMARY KEY, s TEXT)")
    app.executemany("INSERT INTO made_up (s) VALUES (?)", [("made-up",)] * 50)
    wal = Path(f"{path}-wal")
    assert wal.stat().st_size > 0
    reader = sqlite3.connect(path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM made_up").fetchone()          # a read in its way (as Litestream's would be)
    app.execute("INSERT INTO made_up (s) VALUES ('made-up')")
    assert "busy" in env.truncate_wal(path, busy_s=0.2) and wal.stat().st_size > 0
    reader.execute("COMMIT")
    assert env.truncate_wal(path, busy_s=0.2) == "" and wal.stat().st_size == 0
    app.execute("INSERT INTO made_up (s) VALUES ('made-up')")          # and the app writes on
    assert app.execute("SELECT count(*) FROM made_up").fetchone()[0] == 52
    reader.close()
    app.close()


class FakeWatch:
    """sizeup/replicawatch.py ReplicaWatch as the supervisor uses it: what it was told."""

    def __init__(self):
        self.stop, self.told, self.reports = threading.Event(), [], []

    def start(self, sup):
        pass

    def litestream_restarted(self, why, unverified, healed=()):
        self.told.append((why, dict(unverified), list(healed)))

    def report(self, kind, why, code):
        self.reports.append(kind)


def restarted(world, tmp_path, monkeypatch, busy: dict, **timing) -> tuple:
    monkeypatch.setattr(handoff, "LITESTREAM_BACKOFF", (0.1, 0.5))
    a = Task(world, "A", tmp_path, lease=ROOMY_LEASE, TRUNCATE_S=0.5, **timing)    # (one task: no lease runs out)
    a.sup.watch = FakeWatch()
    a.start()
    until(lambda: a.sup.role == "active")
    world.truncate_busy = {db: time.monotonic() + s for db, s in busy.items()}
    a.sup.litestream._end(1)
    until(lambda: a.sup.restarts == 1, what="Litestream started again")
    return a, a.sup.watch


def test_a_restart_is_always_told_to_the_replica_watch(world, tmp_path, monkeypatch):
    a, watch = restarted(world, tmp_path, monkeypatch, {})
    until(lambda: watch.told, what="told")
    assert watch.told == [("Litestream exited 1 while the app served", {}, [])]
    assert finish(a) == 0 and watch.reports == []


def _starve(seconds: float) -> None:
    """The whole process starved (no other thread runs, the renew thread included): what a loaded CI runner does."""
    old = sys.getswitchinterval()
    sys.setswitchinterval(10.0)
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            pass
    finally:
        sys.setswitchinterval(old)


def test_a_restart_test_survives_a_starved_process_in_its_drain(world, tmp_path, monkeypatch):
    """CI 2026-12-02 (#1054, shard 1/4): the drain after a Litestream restart fenced (exit 3) on a busy runner: a
    process stall over the test lease's 0.6 s. The restart tests run on ROOMY_LEASE; this stall fenced them before."""
    a, watch = restarted(world, tmp_path, monkeypatch, {})
    until(lambda: watch.told, what="told")
    stop = a.sup.app.stop                                # the stall right before the drain's must_hold()
    monkeypatch.setattr(a.sup.app, "stop", lambda timeout, sig=None: (_starve(0.8), stop(timeout))[1])
    assert finish(a) == 0 and watch.reports == [] and not any("FENCED" in e for e in a.sup.events)


def test_a_file_that_cant_be_truncated_is_suspect_and_healed_by_the_next_try(world, tmp_path, monkeypatch):
    a, watch = restarted(world, tmp_path, monkeypatch, {"hub": 1.2}, SUSPECT_RETRY_S=0.4)
    assert set(a.sup.suspect) == {"hub"} and a.sup.role == "active"          # started all the same, said loudly
    assert any("REPLICA UNVERIFIED" in e and "hub.sqlite" in e for e in a.sup.events)
    until(lambda: a.sup.suspect == {} and a.sup.restarts >= 2, what="healed")    # Litestream stopped, TRUNCATE, started
    until(lambda: len(watch.told) >= 2, what="told")
    assert set(watch.told[0][1]) == {"hub"} and watch.told[-1][1:] == ({}, ["hub"])
    assert finish(a) == 0 and world.s3.doc()["clean"] is True and world.violations == []


def test_a_file_still_suspect_at_the_drain_is_checkpointed_with_the_app_stopped(world, tmp_path, monkeypatch):
    a, _ = restarted(world, tmp_path, monkeypatch, {"cad": 60.0})
    n = len(a.env.calls)
    assert set(a.sup.suspect) == {"cad"}
    assert finish(a) == 0
    assert "checkpoint cad" in a.env.calls[n:] and a.sup.suspect == {}         # nothing in its way now
    d = world.s3.doc()
    assert d["clean"] is True and d["positions"] and world.violations == []


def test_a_file_suspect_to_the_end_makes_the_release_unclean(world, tmp_path, monkeypatch):
    world.checkpoint_fails = {"cad"}
    a, watch = restarted(world, tmp_path, monkeypatch, {"cad": 60.0})
    assert finish(a) == 0
    d = world.s3.doc()
    assert d["state"] == "released" and d["clean"] is False and not d.get("positions")
    assert any("released unclean: cad suspect" in e for e in a.sup.events) and watch.reports == ["unclean_release"]


def test_a_follower_that_falls_behind_falls_back_to_a_full_restore(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    world.restore_delay["B"] = 0.0
    b = Task(world, "B", tmp_path, CATCHUP_S=0.3).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    orig = b.env.follower

    def frozen(db, out):                                       # a restarted follower that never moves on
        p = orig(db, out)
        p.on_poll = None
        return p
    for db in DBS:
        b.sup.followers[db].on_poll = None                     # stuck at 100
    b.env.follower = frozen
    a.sup.on_term()
    until(lambda: b.sup.role == "active", what="B active")
    assert [c for c in b.env.calls if c.startswith("restore")] == [f"restore {db}" for db in DBS]
    assert world.violations == []
    finish(b)


# -- replicate before migrate (docs/cloud.md): nothing writes a file before Litestream has it ----------------------

def _wrote_before_litestream(task: Task, how: str) -> None:
    """Something writes a promoted file between the promote and `litestream replicate` (as the app's migrations did
    until 2026-11): a -wal beside it, or the main file itself changed (an autocheckpoint)."""
    orig = task.sup._check_untouched

    def first_write():
        dest = task.env.db_path("cad")
        if how == "wal":
            Path(f"{dest}-wal").write_bytes(b"\x37\x7f\x06\x82" + bytes(28))
        else:
            with open(dest, "ab") as f:
                f.write(bytes(4096))                         # pages straight into the main file
        orig()
    task.sup._check_untouched = first_write


def test_litestream_confirms_every_promoted_file_before_the_app_migrates_anything(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active", what="A active")
    c = a.env.calls
    first = [c.index(f"position {db}") for db in DBS]
    assert c.index("replicate") < min(first) and max(first) < c.index("init_state") < c.index("app")
    after = [i for i, x in enumerate(c) if x.startswith("position") and i > c.index("init_state")]
    assert len(after) == len(DBS) and max(after) < c.index("app")           # the migrations in S3 before "run"
    assert any("Litestream replicates cad, hub, audio" in e for e in a.sup.events)
    assert {db: world.replica[db] for db in DBS} == {db: 101 for db in DBS}  # Litestream's own snapshot: 100 + 1
    assert world.violations == []
    finish(a)


@pytest.mark.parametrize("how", ["wal", "main file"])
def test_a_file_written_before_litestream_replicates_it_is_refused(world, tmp_path, how):
    a = Task(world, "A", tmp_path)
    _wrote_before_litestream(a, how)
    a.start()
    assert a.wait() == 1
    assert "replicate" not in a.env.calls and "init_state" not in a.env.calls and "app" not in a.env.calls
    assert any("REFUSED: cad.sqlite was written before Litestream replicates it" in e for e in a.sup.events)
    rel = world.s3.doc()
    assert rel["state"] == "released" and rel["clean"] is False and rel["positions"] is None
    assert world.replica["cad"] == 100                                       # the replica untouched


def test_a_litestream_that_doesnt_follow_the_replica_is_never_served_from(world, tmp_path):
    world.ls_first["hub"] = 100                  # its first position isn't past the replica's: not its own snapshot
    a = Task(world, "A", tmp_path).start()
    assert a.wait() == 1
    assert "init_state" not in a.env.calls and "app" not in a.env.calls
    assert any("REFUSED: Litestream's position of hub (100" in e for e in a.sup.events)
    assert "A" not in world.alive["litestream"]                             # SIGKILLed: no last sync
    assert world.s3.doc()["clean"] is False and world.violations == []


@pytest.mark.parametrize("ev, fatal", [
    ({"db": "cad", "db_txid": 0, "replica_txid": 100}, False),             # expected: no local state, the replica as promoted
    ({"db": "cad", "db_txid": 0, "replica_txid": 104}, True),              # the replica isn't where it was promoted from
    ({"db": "hub", "db_txid": 90, "replica_txid": 100}, True),             # a local position behind the replica
])
def test_detected_database_behind_replica_is_fatal_unless_it_is_the_expected_first_one(world, tmp_path, ev, fatal):
    a = Task(world, "A", tmp_path)
    orig = a.env.replicate

    def replicate():
        p = orig()
        a.env.behind_events.append(dict(ev))
        return p
    a.env.replicate = replicate
    a.start()
    if fatal:
        assert a.wait() == 1 and "app" not in a.env.calls and "init_state" not in a.env.calls
        assert any("REFUSED: Litestream found" in e and "behind its replica" in e for e in a.sup.events)
    else:
        until(lambda: a.sup.role == "active", what="A active")
        finish(a)
    assert world.violations == []


def test_a_follower_that_needed_a_sigkill_is_never_promoted(world, tmp_path):
    world.follower_hangs.add("A")
    a = Task(world, "A", tmp_path).start()
    assert a.wait() == 1
    assert "replicate" not in a.env.calls and not any(a.env.db_path(db).exists() for db in DBS)
    assert any("REFUSED: the follower of" in e and "SIGKILLed" in e for e in a.sup.events)


def test_a_staged_copy_with_a_wal_beside_it_is_never_promoted(world, tmp_path):
    a = Task(world, "A", tmp_path)
    orig = a.env.follower

    def follower(db, out):
        p = orig(db, out)
        if db == "hub":
            Path(f"{out}-wal").write_bytes(b"x")
        return p
    a.env.follower = follower
    a.start()
    assert a.wait() == 1
    assert any("REFUSED: hub.sqlite-wal beside the staged hub.sqlite" in e for e in a.sup.events)
    assert "replicate" not in a.env.calls


def test_a_first_start_confirms_the_new_files_in_s3_before_it_serves(world, tmp_path):
    world.replica = {db: None for db in DBS}
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    c = a.env.calls
    assert c.index("replicate") < c.index("init_state") < min(c.index(f"position {db}") for db in DBS) < c.index("app")
    assert {db: world.replica[db] for db in DBS} == {db: 1 for db in DBS}
    finish(a)


def test_a_retake_confirms_litestream_at_its_own_release_before_the_app(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    a.sup.on_term()
    until(lambda: any("taken back" in e for e in a.sup.events), what="retake")
    until(lambda: "A" in world.alive["app"])
    c = a.env.calls
    second = [i for i, x in enumerate(c) if x == "replicate"][1]
    assert second < min(i for i, x in enumerate(c) if x.startswith("position") and i > second) \
        < [i for i, x in enumerate(c) if x == "app start"][-1]
    assert a.wait(10) == 0 and world.violations == []


# -- a migration that fails on the new image never takes the hub down -----------------------------------------------

def test_a_taker_whose_migration_fails_before_writing_is_taken_back_from_the_old_leaders_files(world, tmp_path):
    a = Task(world, "A", tmp_path, lease=ROOMY_LEASE).start()      # no lease runs out here: a starved runner must not
    until(lambda: a.sup.role == "active")                          # fence a task (A did, in its second drain)
    b = Task(world, "B", tmp_path, lease=ROOMY_LEASE).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    world.init_fails["B"] = 0                                 # B's migration raises at once: nothing written
    a.sup.on_term()
    until(lambda: b.code is not None, what="B gives up")
    assert b.code == 1 and any("released as pristine" in e for e in b.sup.events)
    rel = next(p for p in reversed(world.s3.puts) if p["who"] == "B" and p["state"] == "released")
    assert rel["pristine_from"] == {db: f"{106:016x}" for db in DBS}        # A's release
    assert {db: world.replica[db] for db in DBS} == {db: 107 for db in DBS}  # + B's Litestream snapshot, only
    until(lambda: a.sup.role == "active" and "A" in world.alive["app"], what="A takes it back")
    assert any("pristine" in e and "taking it back" in e for e in a.sup.events)
    c = a.env.calls
    second = [i for i, x in enumerate(c) if x == "replicate"][1]
    assert all(f"checkpoint {db}" in c[:second] for db in DBS)              # no WAL left for the fresh Litestream
    assert {db: world.replica[db] for db in DBS} == {db: 108 for db in DBS}  # A's Litestream: a fresh snapshot of its files
    assert a.wait(10) == 0 and world.violations == []


def test_a_taker_whose_migration_failed_half_way_is_not_taken_back_and_the_next_task_restores_it(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    b = Task(world, "B", tmp_path).start()
    until(lambda: b.sup.role == "standby" and b.sup.warm())
    world.init_fails["B"] = 3                                 # part of B's migration applied (autocommit), then it raised
    a.sup.on_term()
    until(lambda: b.code is not None, what="B gives up")
    assert not any("released as pristine" in e for e in b.sup.events)
    assert world.replica["cad"] == 110                        # 106, B's snapshot, its 3 changes
    assert a.wait(10) == 0                                    # as on main: A's files are behind, never resumed from
    assert any("moved on since our release" in e and "not taking it back" in e for e in a.sup.events)
    assert "A" not in world.alive["app"] and not any(c.startswith("restore") for c in a.env.calls)
    c = Task(world, "C", tmp_path).start()                    # the rollback's task: from the replica, B's changes in it
    until(lambda: c.sup.role == "active", what="C active")
    assert c.sup.positions == {"cad": f"{110:016x}", "hub": f"{107:016x}", "audio": f"{107:016x}"}
    assert world.violations == []
    finish(c)


def test_a_hung_litestream_fails_the_takeover_within_the_overall_cap(world, tmp_path):
    a = Task(world, "A", tmp_path, REPLICATING_S=30.0, REPLICATION_TOTAL_S=0.6)
    calls = []

    def hung(db, timeout, wait=True):
        calls.append(db)
        raise RuntimeError("litestream sync cad: context deadline exceeded")
    a.env.position = hung
    t0 = time.monotonic()
    a.start()
    assert a.wait() == 1 and time.monotonic() - t0 < 10
    assert any("didn't confirm cad in time" in e and "s in all" in e for e in a.sup.events)
    assert "init_state" not in a.env.calls


def test_the_operators_override_lets_a_false_positive_through_loudly(world, tmp_path):
    a = Task(world, "A", tmp_path)
    a.sup.skip_checks = True
    _wrote_before_litestream(a, "wal")
    a.start()
    until(lambda: a.sup.role == "active", what="A active")
    assert any("SIZEUP_HANDOFF_SKIP_REPLICATION_CHECKS=1" in e and "SKIPPED" in e for e in a.sup.events)
    assert any("let through" in e and "cad.sqlite" in e for e in a.sup.events)
    assert a.sup.status()["replication_checks"] == "skipped"
    finish(a)


def test_a_stale_journal_beside_the_destination_goes_before_the_promote(world, tmp_path):
    a = Task(world, "A", tmp_path)
    j = Path(f"{a.env.db_path('cad')}-journal")
    j.write_bytes(b"a stale rollback journal")
    a.start()
    until(lambda: a.sup.role == "active", what="A active")
    assert not j.exists()
    finish(a)


def test_an_old_litestream_is_said_loudly_and_reaches_the_health_panel(world, tmp_path):
    world.ls_version = (0, 5, 17)
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active", what="A active")
    assert any(e.startswith("WARNING: Litestream 0.5.17 is older than 0.5.18") for e in a.sup.events)
    assert "0.5.17" in a.sup.status()["litestream_warning"]
    assert "0.5.17" in a.sup.app_env["SIZEUP_LITESTREAM_WARNING"]
    finish(a)


# -- the app's fence ------------------------------------------------------------------------------------------------

def test_the_app_fence_kills_litestream_and_exits_the_moment_the_lease_is_stale(tmp_path):
    lease = tmp_path / "lease.json"
    now = [100.0]
    killed, exited = [], []
    f = Fence(lease, mono=lambda: now[0], log=lambda m: None, exit_fn=exited.append, kill=lambda p, s: killed.append(p))
    assert not f.ok()                                          # no lease file: never ours
    lease.write_text(json.dumps({"generation": 3, "valid_until": 120.0, "litestream_pid": 4242}))
    now[0] += 1
    assert f.ok() and f.check() and f.generation() == 3
    now[0] = 121.0
    assert not f.check()
    assert killed == [4242] and exited == [EXIT_FENCED] and not f.ok()


@pytest.mark.flaky(issue=668)
def test_the_supervisor_keeps_the_lease_file_fresh_for_the_app(world, tmp_path):
    a = Task(world, "A", tmp_path).start()
    until(lambda: a.sup.role == "active")
    f = Fence(a.sup.lease_file, log=lambda m: None)
    for _ in range(5):
        time.sleep(0.25)
        assert f.ok()
    world.s3.down.add("A")
    assert a.wait() == handoff.EXIT_FENCED
    assert not f.ok()
