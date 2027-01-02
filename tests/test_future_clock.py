"""tools/future_clock.py (#1744): the clock it moves, the dates it picks, and that its workflow can block nothing."""
import importlib.util
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("future_clock", ROOT / "tools" / "future_clock.py")
clock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clock)


def _day(d):
    return d.strftime("%Y-%m-%d %H:%M")


def test_the_dates_follow_from_today():
    got = {k: _day(v) for k, v in clock.dates(date(2027, 1, 1)).items()}
    assert got == {"new-year": "2028-01-04 12:00", "leap-day": "2028-02-29 12:00", "spring-forward": "2027-03-14 01:58",
                   "fall-back": "2027-11-07 01:58", "new-years-eve": "2027-12-31 23:58"}
    later = {k: _day(v) for k, v in clock.dates(date(2028, 3, 12)).items()}     # the day of a change, after Feb 29
    assert later["leap-day"] == "2032-02-29 12:00" and later["spring-forward"] == "2029-03-11 01:58"
    assert all(v.date() > date(2031, 12, 31) for v in clock.dates(date(2031, 12, 31)).values())


@pytest.mark.skipif(shutil.which("cc") is None, reason="no C compiler")
def test_a_command_runs_on_the_date_asked_for():
    # `run` itself first checks Python's clock, SQLite's, a child's, file times and the monotonic clock
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "future_clock.py"), "run", "2037-02-27T12:00", "--",
                        sys.executable, "-c", "from datetime import datetime; print(datetime.now().year)"],
                       capture_output=True, text=True, timeout=90)
    assert r.returncode == 0 and r.stdout.strip() == "2037", r.stderr


def test_the_issue_names_the_date_and_the_tests_and_none_of_their_output(tmp_path):
    part = tmp_path / "leap-day_shard-2"
    part.mkdir()
    (part / "junit.xml").write_text(
        '<testsuites><testsuite><testcase file="tests/test_a.py" name="test_bad"><failure message="secret words"/>'
        '</testcase><testcase file="tests/test_a.py" name="test_good"/></testsuite></testsuites>')
    text = clock.report(tmp_path, {"leap-day": "2028-02-29T12:00"}, "leap-day pytest (2/4)", "https://example.test/1")
    assert "## leap-day (2028-02-29T12:00 New York)" in text and "`tests/test_a.py::test_bad`" in text
    assert "test_good" not in text and "secret words" not in text


def test_the_workflow_can_block_no_pull_request_and_no_deploy():
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "future-dates.yml").read_text())
    assert set(wf[True]) == {"schedule", "workflow_dispatch"}            # (YAML reads the key `on` as true)
    assert wf["name"] != "test" and "pytest" not in wf["jobs"]           # what deploy.yml and the branch check go by
    assert wf["permissions"] == {"contents": "read"} and wf["concurrency"]["group"] == "future-dates"
