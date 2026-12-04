"""Guard: no test browser opens an audio output (see tests/browser_flags.py)."""

import re
from pathlib import Path

import pytest

from tests.browser_flags import AUDIO_FREE_ARGS, with_audio_free, without_default_mute


def test_flags_added_once():
    assert with_audio_free(["--x"]) == ["--x", *AUDIO_FREE_ARGS]
    assert with_audio_free(with_audio_free(None)) == AUDIO_FREE_ARGS
    assert "--disable-audio-output" in AUDIO_FREE_ARGS and "--mute-audio" not in AUDIO_FREE_ARGS   # mute opens the real device


def test_firefox_gets_the_null_audio_context():
    """Firefox opens no audio device: cubeb's null context, whatever prefs a test passes."""
    from tests.browser_flags import with_firefox_audio_free
    assert with_firefox_audio_free(None) == {"media.cubeb.force_null_context": True}
    assert with_firefox_audio_free({"media.autoplay.default": 1, "media.cubeb.force_null_context": False}) == {
        "media.autoplay.default": 1, "media.cubeb.force_null_context": True}


def test_every_launch_is_wrapped():
    """Playwright's launches carry the flags (conftest installs them), so a new launch in any test is covered."""
    sync_api = pytest.importorskip("playwright.sync_api")
    for name in ("launch", "launch_persistent_context"):
        assert getattr(getattr(sync_api.BrowserType, name), "_audio_free", False), name


def test_no_test_builds_its_own_launcher():
    """Launching through anything but Playwright's BrowserType (subprocess chrome, CDP) would dodge the wrapper."""
    pat = re.compile(r"subprocess[^\n]*(chrom|google-chrome)|connect_over_cdp|executable_path", re.I)
    me = Path(__file__).name
    bad = [f"{p.name}:{i}" for p in Path(__file__).parent.glob("*.py") if p.name != me
           for i, line in enumerate(p.read_text().splitlines(), 1) if pat.search(line)]
    assert not bad, f"launch Chromium via pw.chromium.launch(), which gets the audio-free flags: {bad}"


def _skipped(reason):
    from types import SimpleNamespace
    return SimpleNamespace(longrepr=("tests/x.py", 1, f"Skipped: {reason}"))


def test_the_ci_guard_names_only_a_missing_browser():
    """#1093: in CI a skip for no Playwright / no Chromium is a failure; a WebGL-less browser or other skip is not."""
    from tests.browser_flags import missing_browser_skip
    assert missing_browser_skip(_skipped("needs Playwright"))
    assert missing_browser_skip(_skipped("could not import 'playwright.sync_api': No module named 'playwright'"))
    assert missing_browser_skip(_skipped("no Chromium for Playwright: Executable doesn't exist"))
    assert not missing_browser_skip(_skipped("no WebGL in this Chromium"))
    assert not missing_browser_skip(_skipped("needs the radio"))
    assert not missing_browser_skip(_skipped("no Firefox for Playwright: x"))     # (only the ui-firefox job installs it)


def test_the_ci_guard_turns_the_skip_into_a_failure_only_with_ci_set(monkeypatch):
    from types import SimpleNamespace

    from tests import conftest
    for ci, outcome in (("true", "failed"), ("", "skipped")):
        monkeypatch.setenv("CI", ci)
        report = SimpleNamespace(skipped=True, outcome="skipped", longrepr=_skipped("no Chromium for Playwright: x").longrepr)
        gen = conftest.pytest_runtest_makereport.__wrapped__(None, None) if hasattr(conftest.pytest_runtest_makereport, "__wrapped__") \
            else conftest.pytest_runtest_makereport(None, None)
        next(gen)
        with pytest.raises(StopIteration):
            gen.send(report)
        assert report.outcome == outcome


def test_ignore_default_args_merge():
    assert without_default_mute(None) == ["--mute-audio"]
    assert without_default_mute(["--x"]) == ["--x", "--mute-audio"]
    assert without_default_mute(["--mute-audio"]) == ["--mute-audio"]
    assert without_default_mute(True) is True


def test_launched_chromium_has_no_mute_and_no_audio_output():
    """The command line of the real browser: --disable-audio-output present, --mute-audio (Playwright's default) gone."""
    import subprocess
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"no chromium: {e}")
        try:
            import os
            rows = [l.split(None, 2) for l in subprocess.run(["ps", "-axww", "-o", "pid,ppid,command"], capture_output=True,
                                                             text=True).stdout.splitlines()[1:]]
            kin = {os.getpid()}                                     # only this test's own process tree
            for _ in range(5):
                kin |= {int(r[0]) for r in rows if int(r[1]) in kin}
            mine = [r[2] for r in rows if int(r[0]) in kin and "--type=" not in r[2] and "chrom" in r[2].lower()]
            assert mine, "browser process not found"
            assert all("--disable-audio-output" in l and "--mute-audio" not in l for l in mine), mine
        finally:
            b.close()


def test_the_ci_guard_leaves_an_xfail_alone(monkeypatch):
    """An xfailed report is "skipped" with the traceback as its longrepr: a Playwright frame in it is not a missing browser."""
    from types import SimpleNamespace

    from tests import conftest
    monkeypatch.setenv("CI", "true")
    report = SimpleNamespace(skipped=True, outcome="skipped", wasxfail="reason",
                             longrepr="File playwright/_impl/x.py: TimeoutError waiting for chromium")
    gen = conftest.pytest_runtest_makereport(None, None)
    next(gen)
    with pytest.raises(StopIteration):
        gen.send(report)
    assert report.outcome == "skipped"
