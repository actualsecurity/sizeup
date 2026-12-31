"""tools/deploy_check.py: the deploy waits for the station to run the new build (#79)."""
import importlib.util
import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("deploy_check", ROOT / "tools" / "deploy_check.py")
dc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dc)

NEW, OLD = "c" * 40, "d" * 40


def status(hub=NEW, build=OLD, state="updating", text="updating", reported=True, silent=False, last=None):
    return {"ok": True, "hub_build": hub, "alerts": [],
            "station": {"reported": reported, "connected": True, "silent": silent, "build": build, "state": state,
                        "text": text, "last": last}}


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run(answers, timeout=900.0, every=15.0):
    """wait_for over a list of (status, err, code) answers (the last one repeats)."""
    c, said, n = Clock(), [], [0]

    def get():
        a = answers[min(n[0], len(answers) - 1)]
        n[0] += 1
        return a
    ok, msg = dc.wait_for(get, NEW, timeout, every, clock=c, sleep=c.sleep, out=said.append)
    return ok, msg, said, c.t, n[0]


def test_success_once_the_hub_and_then_the_station_are_on_the_new_build():
    line = f"update ddddddd -> ccccccc: ok in 74 s (built 40 s, waited 0 s for a quiet moment, web back 6 s after the switch)"
    ok, msg, said, t, polls = run([
        (None, "connection refused", 0),
        (status(hub=OLD, state="ok", text="up to date"), "", 200),
        (status(), "", 200),
        (status(build=NEW, state="ok", text="up to date (ccccccc)", last={"to": NEW, "line": line}), "", 200)])
    assert ok and msg == line and polls == 4 and t == 45
    assert [s.split("] ", 1)[1] for s in said] == ["no answer from the hub yet (connection refused)",
                                                   "the hub still answers with ddddddd, waiting for ccccccc",
                                                   "station: updating", line]


def test_a_docs_only_deploy_counts_as_success():
    ok, msg, *_ = run([(status(build=OLD, state="ok", text="up to date: ccccccc (no runtime change since ddddddd)",
                               last={"to": NEW, "result": "no runtime change", "line": "update ddddddd -> ccccccc: nothing the station runs changed"}), "", 200)])
    assert ok and "nothing the station runs changed" in msg


def test_a_deferred_switch_counts_once_the_station_has_built_it():
    text = "updating ddddddd -> ccccccc: staged, switching by 18:40 (the hub's build is 2 min old: ...)"
    ok, msg, _s, t, polls = run([(status(), "", 200), (status(state="deferred", text=text), "", 200)])
    assert ok and msg == f"station: {text}" and polls == 2 and t == 15


def test_failed_or_paused_fails_at_once_and_bad_credentials_too():
    ok, msg, _s, t, _n = run([(status(state="failed", text="update to ccccccc failed (preflight)",
                                      last={"to": NEW, "line": "update ...: not switched"}), "", 200)])
    assert not ok and "failed" in msg and "not switched" in msg and t == 0
    ok, msg, *_ = run([(status(state="paused", text="auto-update is off"), "", 200)])
    assert not ok and "paused" in msg
    ok, msg, *_ = run([(None, "HTTP 401", 401)])
    assert not ok and "SIZEUP_STATUS_TOKEN" in msg


def test_times_out_after_fifteen_minutes_saying_where_it_got_to():
    ok, msg, said, t, polls = run([(status(state="updating", text="updating ddddddd -> ccccccc"), "", 200)])
    assert not ok and t == 900 and "within 15 min" in msg and "updating ddddddd -> ccccccc" in msg
    assert len(said) == 1 and polls == 61                                 # each change said once
    ok, msg, *_ = run([(status(reported=False), "", 200)], timeout=60)
    assert not ok and "no station has reported" in msg
    ok, msg, *_ = run([(status(silent=True), "", 200)], timeout=60)
    assert not ok and "silent" in msg


class FakeHub:
    def __init__(self, answer, ctype="application/json", code=200):
        self.answer, self.ctype, self.code, self.headers = answer, ctype, code, []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                me.headers.append(dict(self.headers))
                body = json.dumps(me.answer).encode() if me.ctype == "application/json" else b"<html>sign in</html>"
                self.send_response(me.code)
                self.send_header("Content-Type", me.ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_fetch_sends_the_bearer_and_the_access_service_token():
    h = FakeHub(status(build=NEW, state="ok"))
    try:
        d, err, code = dc.fetch(h.url, "tok-123", "id.access", "secret")
        assert code == 200 and d["hub_build"] == NEW
        sent = {k.lower(): v for k, v in h.headers[0].items()}
        assert sent["authorization"] == "Bearer tok-123" and sent["cf-access-client-id"] == "id.access"
        assert sent["cf-access-client-secret"] == "secret"
        h.ctype = "text/html"                                            # Access's sign-in page
        assert dc.fetch(h.url, "tok-123")[2] == 403
        h.ctype, h.code = "application/json", 401
        assert dc.fetch(h.url, "bad")[2] == 401
    finally:
        h.close()


def test_main_needs_a_token_and_says_so(monkeypatch, capsys):
    monkeypatch.delenv("SIZEUP_STATUS_TOKEN", raising=False)
    assert dc.main(["--url", "https://hub.example", "--build", NEW]) == 2
    h = FakeHub(status(build=NEW, state="ok", last={"to": NEW, "line": "update x -> y: ok in 9 s"}))
    try:
        monkeypatch.setenv("SIZEUP_STATUS_TOKEN", "tok-123")
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        assert dc.main(["--url", h.url, "--build", NEW, "--every", "0"]) == 0
        assert "::notice title=Station updated::update x -> y: ok in 9 s" in capsys.readouterr().out
    finally:
        h.close()


def test_a_newer_build_on_the_hub_ends_the_station_check_well_an_older_one_does_not():
    newer, older, c, over = "e" * 40, OLD, Clock(), []
    seq = [status(), status(hub=newer, state="failed", text="made up")]           # (the state is the newer build's)
    ok, msg = dc.wait_for(lambda: (seq.pop(0) if len(seq) > 1 else seq[0], "", 200), NEW, 900.0, 15.0, clock=c,
                          sleep=c.sleep, out=lambda m: None, newer=lambda b: b == newer, over=over)
    assert ok and c.t == 15 and over == [msg] and "the newer eeeeeee" in msg
    c, over = Clock(), []                                                         # rolled back: waited out, red
    ok, msg = dc.wait_for(lambda: (status(hub=older), "", 200), NEW, 900.0, 15.0, clock=c, sleep=c.sleep,
                          out=lambda m: None, newer=lambda b: b == newer, over=over)
    assert not ok and c.t == 900 and over == []


def test_newer_than_is_by_ancestry_asked_once_and_no_when_github_does_not_answer(capsys):
    gh = FakeGitHub(C, side={"e" * 40})
    newer = dc.newer_than(REPO, C[3], gh)
    assert newer(C[5]) and newer(C[5]) and len(gh.paths) == 1
    assert not newer(C[1]) and not newer("e" * 40) and not newer("") and not newer(C[3])      # older, off main, itself
    assert not newer("f" * 40) and "can't ask GitHub" in capsys.readouterr().out              # unknown: goes on waiting
    n = len(gh.paths)
    assert not newer("f" * 40) and len(gh.paths) == n + 1                                     # ... and asked again
    assert not dc.newer_than("", C[3], gh)(C[5])                                              # no --repo: never


def test_main_says_a_newer_build_took_over(monkeypatch, capsys):
    h = FakeHub(status(hub=C[5]))
    try:
        monkeypatch.setenv("SIZEUP_STATUS_TOKEN", "tok-123")
        monkeypatch.setenv("GITHUB_ACTIONS", "true")
        monkeypatch.setattr(dc, "github_get", lambda token, tries=5: FakeGitHub(C))
        assert dc.main(["--url", h.url, "--build", C[3], "--repo", REPO]) == 0
        assert "::notice title=A newer build took over::" in capsys.readouterr().out
    finally:
        h.close()


def test_the_workflow_runs_it_after_the_deploy_and_skips_without_the_secret():
    wf = (ROOT / ".github" / "workflows" / "deploy-checks.yml").read_text()
    step = wf.split("- name: Wait for the station to run this build", 1)[1]
    assert "secrets.SIZEUP_STATUS_TOKEN" in step and "secrets.SIZEUP_ACCESS_CLIENT_ID" in step
    assert '-z "$SIZEUP_STATUS_TOKEN"' in step and "::warning" in step and "exit 0" in step
    assert "tools/deploy_check.py" in step and "--timeout 900" in step


@pytest.mark.parametrize("a,b,same", [(NEW, NEW[:7], True), (NEW, OLD, False), ("", NEW, False), ("abc", "abc", False)])
def test_same_build(a, b, same):
    assert dc.same_build(a, b) is same


# -- pick: the newest tested commit on main (back-to-back merges) -------------------------------------------------------

REPO = "o/r"


class FakeGitHub:
    """The GitHub API as pick reads it: main's first-parent chain (oldest first), the commits whose `test` push run
    passed, and the deploy runs, newest first: (run id, conclusion, the sha its "deploy <sha>" job named, rolled)."""

    def __init__(self, chain, passed=(), deploys=(), side=()):
        self.chain, self.passed, self.deploys, self.paths = list(chain), set(passed), list(deploys), []
        self.side = set(side)                                              # commits off main (a branch's): diverged

    def __call__(self, path):
        from urllib.parse import parse_qs, urlsplit
        self.paths.append(path)
        u = urlsplit(path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        parts = u.path.split("/")
        if parts[3] == "branches":
            return {"commit": {"sha": self.chain[-1]}}
        if parts[3] == "compare":
            a, b = parts[4].split("...")
            if {a, b} & self.side:
                return {"status": "diverged", "total_commits": 1, "commits": [{"sha": b}]}
            if a not in self.chain or b not in self.chain:
                raise dc.GitHubError(f"HTTP 404 for {path}")               # github_get: an unknown commit
            ia, ib = self.chain.index(a), self.chain.index(b)
            status = "identical" if ia == ib else "ahead" if ib > ia else "behind"
            between = self.chain[ia + 1:ib + 1] if ib > ia else []
            per, page = int(q.get("per_page", 250)), int(q.get("page", 1))
            return {"status": status, "total_commits": len(between),
                    "commits": [{"sha": s} for s in between[(page - 1) * per:page * per]]}
        if parts[4:6] == ["workflows", "test.yml"]:
            assert q == {"branch": "main", "event": "push", "status": "success", "per_page": "100"}
            return {"workflow_runs": [{"head_sha": s} for s in sorted(self.passed)]}
        if parts[4:6] == ["workflows", "deploy.yml"]:
            return {"workflow_runs": [{"id": i, "conclusion": c} for i, c, *_ in self.deploys]}
        if parts[4] == "runs" and parts[6] == "jobs":
            for i, c, sha, rolled in self.deploys:
                if str(i) == parts[5]:
                    steps = [{"name": "Nothing newer is deployed", "conclusion": "success"},
                             {"name": dc.ROLL_STEP, "conclusion": "success" if rolled else "failure"}]
                    return {"jobs": [{"name": "pick", "conclusion": "success"},
                                     {"name": f"deploy {sha}" if sha else "deploy", "steps": steps}]}
            return {"jobs": []}
        raise AssertionError(path)


C = [f"{i:x}" * 40 for i in range(1, 8)]            # main: C[0] (oldest) .. C[6] (the tip)


def test_pick_deploys_the_newest_tested_commit_on_main_not_the_one_that_started_the_run():
    gh = FakeGitHub(C, passed={C[1], C[3], C[4]})                      # C[5], C[6]: still testing (or failed)
    sha, why = dc.pick(gh, REPO, C[1])
    assert sha == C[4] and "3 commit(s) after" in why
    assert dc.pick(gh, REPO, C[4])[0] == C[4]                          # the newest one itself
    gh.passed = {C[3]}
    assert dc.pick(gh, REPO, C[4])[0] == C[4]   # the run's own commit passed even if the listing hasn't caught up
    assert dc.pick(gh, REPO, C[6])[0] == C[6]


def test_pick_never_deploys_a_commit_older_than_or_the_same_as_the_last_deploy():
    gh = FakeGitHub(C, passed={C[1], C[2]}, deploys=[(9, "success", C[4], True)])
    sha, why = dc.pick(gh, REPO, C[1])           # a late test run for an older commit
    assert sha == "" and "is already deployed" in why and C[4][:7] in why
    gh.deploys = [(9, "success", C[2], True)]
    sha, why = dc.pick(gh, REPO, C[1])
    assert sha == "" and why.startswith(f"{C[2][:7]} is already deployed (deploy run 9)")
    gh.passed.add(C[5])
    assert dc.pick(gh, REPO, C[1])[0] == C[5]                          # something newer passed: that one
    assert dc.pick(gh, REPO, C[5], run_id="9")[0] == C[5]              # (this run itself never counts)


def test_the_last_deploy_is_what_ecs_runs_whatever_the_checks_after_said():
    gh = FakeGitHub(C, passed={C[3]}, deploys=[
        (12, "skipped", None, False),                                  # a failed test run's deploy: no job ran
        (11, "success", C[6], False),                                  # (impossible, but: never rolled, never counts)
        (10, "failure", C[3], True),                                   # rolled, then the station check failed
        (9, "success", C[2], True)])
    assert dc.last_deployed(gh, REPO) == (C[3], "10")
    assert not any("/runs/12/jobs" in p for p in gh.paths)
    assert dc.pick(gh, REPO, C[3])[0] == ""                            # not again
    gh.deploys = [(8, "success", None, True)]                         # before pick existed: "deploy", no sha
    assert dc.last_deployed(gh, REPO) == ("", "") and dc.pick(gh, REPO, C[3])[0] == C[3]


def test_rolled_names_the_commit_a_deploy_run_rolled_or_nothing(monkeypatch, tmp_path, capsys):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    gh = FakeGitHub(C, deploys=[(12, "success", None, False),               # pick chose nothing
                                (11, "failure", C[4], False),               # the roll failed
                                (10, "failure", C[3], True)])               # rolled, a later step failed
    monkeypatch.setattr(dc, "github_get", lambda token: gh)
    for run, sha in (("12", ""), ("11", ""), ("10", C[3])):
        out.write_text("")
        assert dc.main(["rolled", "--repo", REPO, "--run-id", run]) == 0
        assert out.read_text() == f"sha={sha}\n"
    assert "::notice title=Nothing to check::" in capsys.readouterr().out

    def down(path):
        raise dc.GitHubError(f"HTTP 502 for {path}")
    monkeypatch.setattr(dc, "github_get", lambda token: down)
    out.write_text("")
    assert dc.main(["rolled", "--repo", REPO, "--run-id", "10"]) == 1       # red, never "nothing to check"
    assert out.read_text() == "" and "::error title=Deploy not checked::" in capsys.readouterr().out


def test_pick_deploys_nothing_that_is_not_on_main_and_fails_closed_on_an_unknown_commit():
    gh = FakeGitHub(C, passed=set(C), side={"e" * 40})
    sha, why = dc.pick(gh, REPO, "e" * 40)                             # a commit off main (force-pushed away)
    assert sha == "" and "is not on main" in why
    with pytest.raises(dc.GitHubError):                                # unknown to GitHub: red, never "nothing"
        dc.pick(gh, REPO, "f" * 40)
    with pytest.raises(dc.GitHubError, match="no compare status"):     # an answer without a status: the same
        dc.compare(lambda path: {}, REPO, C[0], C[1])
    with pytest.raises(dc.GitHubError, match="no compare status"):
        dc.newer_on(lambda path: {"commits": []}, REPO, C[0], C[1])


def test_pick_reads_every_page_of_a_long_compare():
    chain = [f"{i:040x}" for i in range(1, 260)]
    gh = FakeGitHub(chain, passed={chain[0], chain[230]})
    assert dc.pick(gh, REPO, chain[0])[0] == chain[230]
    assert sum("page=" in p and "/compare/" in p for p in gh.paths) == 3


def test_the_guard_deploys_only_what_ecs_runs_or_a_descendant_of_it():
    # whatever the run history says (it says C[1] here): ECS runs C[4]
    gh = FakeGitHub(C, deploys=[(9, "success", C[1], True)], side={"e" * 40})
    ok, why = dc.guard(gh, REPO, C[2], C[4])
    assert not ok and f"ECS runs {C[4][:7]}; {C[2][:7]} is older than it" in why
    assert dc.guard(gh, REPO, C[4], C[4])[0]                           # the same commit again (a re-run): fine
    assert dc.guard(gh, REPO, C[5], C[4])[0]
    assert dc.guard(gh, REPO, C[2], None)[0]                           # no service yet: nothing to roll back
    ok, why = dc.guard(gh, REPO, C[5], "e" * 40)                       # ECS runs a branch's commit (by hand)
    assert not ok and "not a descendant of" in why
    with pytest.raises(dc.GitHubError):
        dc.guard(gh, REPO, C[5], "f" * 40)                             # unknown: fails closed (pick_main: exit 1)
    assert not any("actions" in p for p in gh.paths)                   # never the run history


def ecs(services, image=None, primary="arn:aws:ecs:r:1:task-definition/sizeup-hub:42", failures=()):
    """A fake `aws ecs ...` (the guard's two reads) and the calls it was asked."""
    asked = []

    def aws(args):
        asked.append(args)
        if args[1] == "describe-services":
            return {"failures": list(failures), "services": services if services is not None else [
                {"status": "ACTIVE", "deployments": [{"status": "ACTIVE", "taskDefinition": "old:41"},
                                                     {"status": "PRIMARY", "taskDefinition": primary}]}]}
        assert args[1] == "describe-task-definition" and args[3] == primary
        return {"taskDefinition": {"containerDefinitions": [{"name": "cloudflared", "image": "x/y:" + "0" * 40},
                                                            {"name": "hub", "image": image}]}}
    return aws, asked


def test_ecs_running_reads_the_primary_deployments_hub_image_tag():
    aws, asked = ecs(None, f"123.dkr.ecr.us-east-1.amazonaws.com/sizeup-hub:{C[3]}")
    assert dc.ecs_running("sizeup-hub", "sizeup-hub", aws=aws) == C[3]
    assert [a[1] for a in asked] == ["describe-services", "describe-task-definition"]
    missing = [{"arn": "arn:aws:ecs:r:1:service/c/s", "reason": "MISSING"}]
    assert dc.ecs_running("c", "s", aws=ecs([], failures=missing)[0]) is None                 # no service yet
    for gone in ("DRAINING", "INACTIVE"):
        assert dc.ecs_running("c", "s", aws=ecs([{"status": gone}])[0]) is None
    for odd in (ecs([])[0], ecs([], failures=[{"reason": "ACCESS_DENIED"}])[0], lambda args: {},
                ecs([{"status": "PENDING"}])[0]):
        with pytest.raises(dc.EcsError):                               # never "nothing runs" by default
            dc.ecs_running("c", "s", aws=odd)
    for image in ("123.dkr.ecr.us-east-1.amazonaws.com/sizeup-hub:latest", None, "host:5000/repo"):
        with pytest.raises(dc.EcsError, match="not tagged with a full sha"):              # fails closed
            dc.ecs_running("c", "s", aws=ecs(None, image)[0])
    with pytest.raises(dc.EcsError, match="no PRIMARY"):
        dc.ecs_running("c", "s", aws=ecs([{"status": "ACTIVE", "deployments": []}])[0])


def test_the_guard_fails_closed_when_aws_cannot_be_read(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    gh = FakeGitHub(C)
    monkeypatch.setattr(dc, "github_get", lambda token: gh)

    def refused(cluster, service):
        raise dc.EcsError("aws ecs describe-services: AccessDeniedException")
    monkeypatch.setattr(dc, "ecs_running", refused)
    assert dc.main(["pick", "--guard", "--repo", REPO, "--sha", C[5]]) == 1
    assert "::error title=Not deployed::could not check what ECS runs" in capsys.readouterr().out
    monkeypatch.setattr(dc, "ecs_running", lambda cluster, service: C[4])
    assert dc.main(["pick", "--guard", "--repo", REPO, "--sha", C[5]]) == 0
    assert dc.main(["pick", "--guard", "--repo", REPO, "--sha", C[3]]) == 1
    assert "is older than it" in capsys.readouterr().out


def test_pick_main_writes_the_output_and_says_why(monkeypatch, tmp_path, capsys):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    gh = FakeGitHub(C, passed={C[1], C[3]})
    monkeypatch.setattr(dc, "github_get", lambda token: gh)
    assert dc.main(["pick", "--repo", REPO, "--sha", C[1], "--run-id", "5"]) == 0
    assert out.read_text() == f"sha={C[3]}\n" and "::notice title=Deploying::" in capsys.readouterr().out
    gh.deploys = [(4, "success", C[3], True)]
    assert dc.main(["pick", "--repo", REPO, "--sha", C[1], "--run-id", "5"]) == 0
    assert out.read_text().endswith("sha=\n") and "::notice title=Not deploying::" in capsys.readouterr().out

    def down(path):
        raise dc.GitHubError(f"HTTP 502 for {path}")
    monkeypatch.setattr(dc, "github_get", lambda token: down)
    out.write_text("")
    assert dc.main(["pick", "--repo", REPO, "--sha", C[1]]) == 1
    assert out.read_text() == "" and "nothing was deployed" in capsys.readouterr().out   # no output: deploy skipped
    assert dc.main(["pick", "--repo", REPO, "--sha", "abc1234"]) == 2


T0 = 1_800_000_000.0


class Merges(FakeGitHub):
    """GitHub over time (minutes after T0): tests = {commit: (merged, ended, conclusion)}, by_hand = (from, until) a deploy
    by hand waits, down = (from, until) GitHub doesn't answer. Sleeping moves the clock."""

    hand_down = False

    def __init__(self, tests, by_hand=None, down=None, **kw):
        super().__init__(C, **kw)
        self.tests, self.by_hand, self.down, self.now, self.said = tests, by_hand, down, T0, []

    def at(self, span):
        return bool(span) and span[0] <= (self.now - T0) / 60 < span[1]

    def iso(self, minutes):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(T0 + minutes * 60))

    def __call__(self, path):
        if self.at(self.down):
            raise dc.GitHubError("HTTP 502")
        if "event=workflow_dispatch" in path:
            assert path == f"repos/{REPO}/actions/workflows/deploy.yml/runs?branch=main&event=workflow_dispatch&per_page=10"
            if self.hand_down:
                raise dc.GitHubError("HTTP 502")
            return {"workflow_runs": [{"id": 76, "status": "completed"}, {"id": 75, "status": "in_progress"}]     # (a lag)
                    + ([{"id": 77, "status": "pending"}] if self.at(self.by_hand) else [])}
        if "test.yml/runs" in path:
            m, runs = (self.now - T0) / 60, []
            for i, (s, (merged, ended, how)) in enumerate(self.tests.items()):
                if merged <= m:
                    done = ended <= m
                    runs.append({"id": i, "head_sha": s, "status": "completed" if done else "in_progress",
                                 "conclusion": how if done else None, "created_at": self.iso(merged), "run_started_at": self.iso(merged),
                                 "updated_at": self.iso(ended if done else m)})
            return {"workflow_runs": runs[::-1]}
        return super().__call__(path)

    def pick(self, sha, at, hold=20, run_id="5"):
        """((commit, why), the minute it was decided)."""
        self.now = T0 + at * 60

        def sleep(s):
            assert s > 0
            self.now += s
        got = dc.pick_held(self, REPO, sha, hold * 60, run_id=run_id, clock=lambda: self.now, sleep=sleep, out=self.said.append)
        return got, round((self.now - T0) / 60, 1)


def test_a_group_of_merges_is_one_deploy():
    """2026-12-28 (#1600): seven merges in 19 minutes restarted the hub three times."""
    gh = Merges({C[0]: (0, 37, "failure"), C[1]: (0.2, 46, "success"), C[2]: (0.4, 46, "failure"), C[3]: (0.6, 47, "failure"),
                 C[4]: (2, 48, "success"), C[5]: (5, 52, "failure"), C[6]: (19, 59, "success")})
    (sha, why), at = gh.pick(C[1], 46)
    assert sha == C[6] and "5 commit(s) after" in why and 59 <= at <= 59.5
    assert "To deploy now: Actions > deploy > Run workflow" in gh.said[0]
    gh.deploys = [(5, "success", C[6], True)]
    (sha, why), at = gh.pick(C[4], 66, run_id="6")                       # the others' own runs: nothing left to do
    assert sha == "" and "already deployed" in why and at == 66


@pytest.mark.parametrize("how", ["failure", "cancelled", "timed_out"])
def test_the_wait_ends_at_once_when_the_newer_run_fails(how):
    (sha, _why), at = Merges({C[1]: (0, 40, "success"), C[2]: (5, 44, how)}).pick(C[1], 40)
    assert sha == C[1] and 44 <= at <= 44.5


def test_the_wait_has_a_hard_limit_from_when_the_tests_passed():
    slow = {C[1]: (0, 40, "success"), C[2]: (5, 300, "success")}
    (sha, _why), at = Merges(slow).pick(C[1], 40)
    assert (sha, at) == (C[1], 60)
    assert Merges(slow).pick(C[1], 52)[1] == 60                          # time in the queue counts
    assert Merges(slow).pick(C[1], 75)[1] == 75
    # merging on and on: only what merged within the limit after the first is waited for (C[4]: 24 min after)
    (sha, _why), at = Merges({s: (6 * i, 40 + 6 * i, "success") for i, s in enumerate(C)}).pick(C[0], 40)
    assert (sha, at) == (C[3], 58)


def test_nothing_to_wait_for_deploys_at_once():
    assert Merges({C[1]: (0, 40, "success")}).pick(C[1], 40)[1] == 40
    # merged so much later that its tests can't end in time; or an older commit's run
    assert Merges({C[1]: (0, 40, "success"), C[2]: (21, 61, "success")}).pick(C[1], 40)[1] == 40
    assert Merges({C[0]: (0, 90, "success"), C[1]: (1, 40, "success")}).pick(C[1], 40)[0][0] == C[1]
    gh = Merges({C[2]: (5, 45, "success")})                              # its own run isn't listed: no times to go by
    assert gh.pick(C[1], 40)[0][0] == C[1] and gh.now == T0 + 2400


def test_a_deploy_by_hand_gets_the_queue_at_once():
    slow = {C[1]: (0, 40, "success"), C[2]: (5, 300, "success")}
    (sha, why), at = Merges(slow, by_hand=(43, 999)).pick(C[1], 40)
    assert sha == "" and "made way for a deploy by hand (run 77)" in why and 43 <= at <= 43.5
    assert Merges(slow, by_hand=(43, 999)).pick(C[1], 40, run_id="77")[1] == 60      # (itself never counts)


def test_a_deploy_by_hand_goes_before_an_automatic_one_that_has_nothing_to_wait_for(monkeypatch, tmp_path, capsys):
    gh = Merges({C[1]: (0, 40, "success")}, by_hand=(0, 999))
    assert gh.pick(C[1], 75)[0][0] == ""                                 # past its limit too
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setattr(dc, "github_get", lambda token: gh)
    assert dc.main(["pick", "--repo", REPO, "--sha", C[1], "--run-id", "5", "--hold", "20"]) == 0
    said = capsys.readouterr().out                                       # a warning: if that one fails, nothing went out
    assert "::warning title=Not deploying::" in said and "start it again" in said
    gh.hand_down = True                                                  # can't tell: the deploy goes on
    assert gh.pick(C[1], 40) == ((C[1], gh.pick(C[1], 40)[0][1]), 40)


def test_a_deploy_by_hand_keeps_its_place_and_a_rerun_of_one_is_guarded():
    wf = workflow("deploy.yml")
    assert wf["concurrency"]["queue"] == "max" and wf["concurrency"]["cancel-in-progress"] is False
    guard = next(s for s in wf["jobs"]["deploy"]["steps"] if s.get("name") == "Nothing newer is deployed")
    assert guard["if"] == "github.event_name != 'workflow_dispatch' || github.run_attempt > 1"


def test_github_failing_during_the_wait_never_loses_the_deploy():
    slow = {C[1]: (0, 40, "success"), C[2]: (5, 50, "success")}
    assert Merges(slow, down=(42, 45)).pick(C[1], 40)[0][0] == C[2]      # back in time: the newer one after all
    (sha, _why), at = Merges(slow, down=(42, 999)).pick(C[1], 40)
    assert (sha, at) == (C[1], 60)                                       # the guard still checks it against ECS
    with pytest.raises(dc.GitHubError):                                  # nothing known yet: red, as before
        Merges(slow, down=(0, 999)).pick(C[1], 40)


def test_the_pick_job_has_time_for_its_wait():
    import re
    job = workflow("deploy.yml")["jobs"]["pick"]
    hold = float(re.search(r"--hold (\d+)", job["steps"][-1]["run"]).group(1))
    assert 0 < hold <= 30 and job["timeout-minutes"] >= hold + 10


def test_the_deploy_workflow_picks_first_and_names_the_job_after_the_commit():
    wf = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()
    assert 'python3 tools/deploy_check.py pick --repo "$GITHUB_REPOSITORY" --sha "$TESTED"' in wf
    assert "name: deploy ${{ needs.pick.outputs.sha }}" in wf and "if: needs.pick.outputs.sha != ''" in wf
    assert f"name: {dc.ROLL_STEP}" in wf
    guard = wf.index("deploy_check.py pick --guard")
    assert wf.index("needs: pick") < wf.index("aws-actions/configure-aws-credentials") < guard   # it reads ECS
    for later in ("taskdef_params.py", "amazon-ecr-login", "docker/build-push-action", "amazon-ecs-deploy-task-definition"):
        assert guard < wf.index(later), later
    assert "github.event.workflow_run.event == 'push'" in wf and "cancel-in-progress: false" in wf
    assert "&& 'deploy' || format('deploy-skipped-{0}', github.run_id)" in wf   # skipped runs: their own group
    # paused: pick still runs (to warn), outside the deploy queue
    assert wf.count("vars.DEPLOY_PAUSED != 'true' && github.event.workflow_run.conclusion == 'success'") == 1
    group = wf[wf.index("concurrency:"):wf.index("jobs:")]
    assert "github.event_name == 'workflow_dispatch' || (vars.DEPLOY_PAUSED != 'true'" in group
    assert "DEPLOY_PAUSED" not in wf[wf.index("  pick:"):wf.index("    runs-on:", wf.index("  pick:"))]


def workflow(name):
    import yaml
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
    wf["on"] = wf.pop(True, None) or wf.get("on")                    # (YAML 1.1 reads the key `on` as true)
    return wf


def test_nothing_waits_in_the_deploy_queue_after_the_roll():
    """#1515: the whole of deploy.yml holds the "deploy" group, so no check may be in it: only pick and its guard."""
    wf = workflow("deploy.yml")
    assert "&& 'deploy' ||" in wf["concurrency"]["group"] and wf["concurrency"]["cancel-in-progress"] is False
    assert set(wf["jobs"]) == {"pick", "deploy"}
    assert not any("concurrency" in j for j in wf["jobs"].values())
    for job in wf["jobs"].values():
        for step in job["steps"]:
            for line in step.get("run", "").splitlines():
                if "deploy_check.py" in line:
                    assert "deploy_check.py pick " in line, f"{step.get('name')}: a check inside the deploy queue: {line}"
    steps = wf["jobs"]["deploy"]["steps"]
    names = [s.get("name") for s in steps]
    assert names.count(dc.ROLL_STEP) == 1                            # pick and rolled read "deployed" from this name
    roll = names.index(dc.ROLL_STEP)
    assert steps[roll]["uses"].startswith("aws-actions/amazon-ecs-deploy-task-definition@")
    after = steps[roll + 1:]                                         # only the no-service-yet step
    assert len(after) == 1 and after[0]["if"] == "steps.svc.outputs.exists != '1'"
    assert dc.DEPLOY_JOB.fullmatch(wf["jobs"]["deploy"]["name"].replace("${{ needs.pick.outputs.sha }}", NEW))


def test_the_checks_run_in_a_workflow_of_their_own_outside_every_queue():
    wf = workflow("deploy-checks.yml")
    assert "concurrency" not in wf and not any("concurrency" in j for j in wf["jobs"].values())
    run = wf["on"]["workflow_run"]
    assert list(wf["on"]) == ["workflow_run"] and run["types"] == ["completed"] and run["branches"] == ["main"]
    assert run["workflows"] == [workflow("deploy.yml")["name"]]      # renamed: these checks would silently never run
    jobs = wf["jobs"]
    assert set(jobs) == {"rolled", "replicas", "station"}
    assert "deploy_check.py rolled" in jobs["rolled"]["steps"][-1]["run"]
    assert jobs["rolled"]["permissions"]["actions"] == "read"
    for name in ("replicas", "station"):                             # side by side: neither waits for the other
        job, step = jobs[name], jobs[name]["steps"][-1]
        assert job["needs"] == "rolled" and job["if"] == "needs.rolled.outputs.sha != ''"
        assert '--repo "$GITHUB_REPOSITORY"' in step["run"] and step["env"]["GITHUB_TOKEN"] == "${{ github.token }}"
        assert not any("continue-on-error" in x for x in (job, *job["steps"]))         # a failed check: a red run
        assert job["timeout-minutes"] > step["timeout-minutes"]
    assert jobs["replicas"]["permissions"] == {"id-token": "write", "contents": "read"}


def pick_step(tmp_path, **env):
    """Runs the pick step's own shell script from deploy.yml (python3 there: a stub that records it was asked)."""
    import os
    import subprocess

    import yaml
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text())
    step = next(s for s in wf["jobs"]["pick"]["steps"] if s.get("id") == "pick")
    assert set(step["env"]) == {"GITHUB_TOKEN", "TESTED", "DEPLOY_PAUSED"}
    assert step["env"]["DEPLOY_PAUSED"] == "${{ vars.DEPLOY_PAUSED }}"
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "python3").write_text("#!/bin/sh\necho \"python3 $*\" >> \"$CALLS\"\necho sha=PICKED >> \"$GITHUB_OUTPUT\"\n")
    (stub / "python3").chmod(0o755)
    out, calls = tmp_path / "out", tmp_path / "calls"
    out.write_text(""), calls.write_text("")
    r = subprocess.run(["bash", "-e", "-c", step["run"]], capture_output=True, text=True, timeout=30, env={
        "PATH": f"{stub}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(out), "CALLS": str(calls),
        "GITHUB_REPOSITORY": REPO, "GITHUB_RUN_ID": "5", "GITHUB_SHA": C[6], "GITHUB_REF_NAME": "main",
        "TESTED": C[3], **env})
    assert r.returncode == 0, r.stderr
    return r.stdout, out.read_text(), calls.read_text()


def test_paused_pick_warns_and_deploys_nothing_and_by_hand_still_deploys(tmp_path):
    said, out, calls = pick_step(tmp_path, GITHUB_EVENT_NAME="workflow_run", DEPLOY_PAUSED="true")
    assert said.startswith("::warning title=Deploys paused::DEPLOY_PAUSED is true: " + C[3][:7]) and "nothing was deployed" in said
    assert out == "sha=\n" and calls == ""                            # no sha: the deploy job is skipped
    said, out, calls = pick_step(tmp_path, GITHUB_EVENT_NAME="workflow_dispatch", DEPLOY_PAUSED="true")
    assert out == f"sha={C[6]}\n" and "by hand" in said and calls == ""
    for unpaused in ("", "false"):
        said, out, calls = pick_step(tmp_path, GITHUB_EVENT_NAME="workflow_run", DEPLOY_PAUSED=unpaused)
        assert "paused" not in said and out == "sha=PICKED\n"
        assert calls == f'python3 tools/deploy_check.py pick --repo {REPO} --sha {C[3]} --run-id 5 --hold 30\n'


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self, *a):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body=b"", headers=None):
    import email.message
    import io
    import urllib.error
    h = email.message.Message()
    for k, v in (headers or {}).items():
        h[k] = v
    return urllib.error.HTTPError("https://api.github.com/x", code, "x", h, io.BytesIO(body))


def test_github_get_retries_rate_limits_and_server_errors_and_fails_on_the_rest(monkeypatch):
    answers, slept = [], []

    def urlopen(req, timeout=None):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return FakeResponse(a)
    monkeypatch.setattr(dc.urllib.request, "urlopen", urlopen)
    get = dc.github_get("tok", sleep=slept.append)
    answers[:] = [http_error(403, b'{"message":"You have exceeded a secondary rate limit"}'),
                  http_error(403, b"{}", {"Retry-After": "7"}), http_error(502), b'{"ok": 1}']
    assert get("repos/o/r") == {"ok": 1} and slept == [10.0, 7.0, 6.0]
    for refusal in (http_error(404), http_error(403, b'{"message":"Resource not accessible by integration"}'),
                    http_error(401)):
        answers[:], slept[:] = [refusal], []
        with pytest.raises(dc.GitHubError, match=f"HTTP {refusal.code}"):                  # final at once
            get("repos/o/r/compare/a...b")
        assert slept == []
    answers[:], slept[:] = [http_error(429)] * 5, []
    with pytest.raises(dc.GitHubError, match="rate limited"):
        get("repos/o/r")
    assert len(slept) == 4


def test_main_test_runs_are_never_cancelled_only_a_prs():
    ci = (ROOT / ".github" / "workflows" / "test.yml").read_text()
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in ci
    assert "format('test-{0}-{1}', github.ref, github.run_id)" in ci                # main: a group per run


def test_only_the_last_merge_of_a_group_is_tested_and_a_test_under_way_is_never_cancelled():
    import yaml
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "test.yml").read_text())["jobs"]
    settle = jobs.pop("settle")
    assert settle["if"] == "github.event_name == 'push'" and "needs" not in settle        # a pull request never waits
    assert settle["permissions"] == {"actions": "write", "contents": "read"}
    assert [list(s) for s in settle["steps"]] == [["if", "env", "run"]]                   # no code of the repo with that token
    assert not any("permissions" in j for j in jobs.values())
    assert not any("concurrency" in j for j in (settle, *jobs.values()))   # it ends its own run, never another's
    needs = {k: [j["needs"]] if isinstance(j.get("needs"), str) else j.get("needs") or [] for k, j in jobs.items()}
    through = "!cancelled() && (needs.settle.result == 'success' || needs.settle.result == 'skipped')"
    for k, j in jobs.items():                                              # nothing takes a runner for a merge that steps aside
        if k == "pytest":
            assert j["if"] == "always() && needs.settle.result != 'cancelled'" and set(needs[k]) == {"settle", *jobs} - {k}
        elif needs[k] == ["settle"]:
            assert through in j["if"], k                                   # (skipped on a pull request: not a reason to skip)
        else:
            assert needs[k] == ["shard"] and "!cancelled() && needs.shard.result == 'success'" in j["if"], k


@pytest.mark.parametrize("tips, out, cancelled", [
    (["me", "me"], 0, False),              # still main's tip after the wait
    (["me", "newer"], 1, True),            # a newer merge came meanwhile (1: the stub's cancel ends nothing: never green)
    (["newer", "newer"], 1, True),         # before it even had a runner: no wait
    (["", ""], 0, False),                  # GitHub doesn't say: tested
])
def test_a_merge_steps_aside_only_for_a_newer_tip(tmp_path, tips, out, cancelled):
    import yaml
    run = yaml.safe_load((ROOT / ".github" / "workflows" / "test.yml").read_text())["jobs"]["settle"]["steps"][0]["run"]
    sha = {"me": "a" * 40, "newer": "b" * 40, "": ""}
    (tmp_path / "tips").write_text("".join(sha[t] + "\n" for t in tips))
    (tmp_path / "gh").write_text('#!/bin/bash\ncd "$(dirname "$0")"\nif [ "$1" = api ]; then t=$(head -1 tips); '
                                 'sed 1d tips > rest; mv rest tips; echo "$t"; [ -n "$t" ]; else echo "$@" > cancel; fi\n')
    (tmp_path / "sleep").write_text('#!/bin/bash\necho "$1" >> "$(dirname "$0")/slept"\n')
    for f in ("gh", "sleep"):
        (tmp_path / f).chmod(0o755)
    r = subprocess.run(["bash", "-e", "-c", run], capture_output=True, text=True, timeout=20, env={
        "PATH": f"{tmp_path}:/usr/bin:/bin", "GITHUB_REPOSITORY": "o/r", "GITHUB_REF_NAME": "main", "GITHUB_SHA": "a" * 40,
        "GITHUB_RUN_ID": "7"})
    assert r.returncode == out, r.stderr
    assert (tmp_path / "cancel").exists() is cancelled
    assert not cancelled or (tmp_path / "cancel").read_text().split() == ["run", "cancel", "7", "-R", "o/r"]
    slept = (tmp_path / "slept").read_text().split() if (tmp_path / "slept").exists() else []
    assert ("90" in slept) is (tips[0] != "newer")
