"""Guard: no test browser opens an audio output (see tests/browser_flags.py)."""

import re
from pathlib import Path

import pytest

from tests.browser_flags import AUDIO_FREE_ARGS, with_audio_free


def test_flags_added_once():
    assert with_audio_free(["--x"]) == ["--x", *AUDIO_FREE_ARGS]
    assert with_audio_free(with_audio_free(None)) == AUDIO_FREE_ARGS
    assert "--disable-audio-output" in AUDIO_FREE_ARGS and "--mute-audio" not in AUDIO_FREE_ARGS   # mute opens the real device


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
