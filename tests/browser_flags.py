"""Audio-free test browsers. A test Chromium must never open a CoreAudio output stream: two runs of live-player tests next
to heavy pytest load wedged the Mac's coreaudiod at ~216% CPU (IO overloads feeding OverloadReporter and AudioAnalytics).
AUDIO_FREE_ARGS goes onto every Chromium launch in tests/: conftest.py installs it into Playwright's BrowserType.launch
and launch_persistent_context, so even a launch that forgets it is covered (pytest-playwright's fixtures launch through the
same calls). tests/test_browser_flags.py guards it."""

from __future__ import annotations

import os

# --disable-audio-output alone: Chromium's audio service then opens no CoreAudio output stream and an AudioContext still
# runs (currentTime advances) on a fake sink. Do NOT add --mute-audio: with it Chromium opens the real device (muted),
# measured with `sample` on the browser processes (HALC_ProxyIOContext::IOWorkLoop present 6 of 6 runs with it, 0 of 6 without).
AUDIO_FREE_ARGS = ["--disable-audio-output"]
NO_DEFAULT_ARGS = ["--mute-audio"]       # Playwright adds this to headless Chromium by default

# Firefox (tests/test_firefox_audio_ui.py): cubeb's null context, so it opens no audio device at all (no CoreAudio
# IOWorkLoop thread in `sample` of its processes, 0 of 3 runs; media.cubeb.force_mock_context DID start one). Its cost:
# an AudioContext never runs and a media element never gets past its metadata (play() stays pending), which the tests
# stand in for. Nothing else in Firefox's prefs mutes audio without opening the device.
FIREFOX_AUDIO_FREE_PREFS = {"media.cubeb.force_null_context": True}


# Software WebGL for the map tests (a CI runner has no GPU): ANGLE's SwiftShader, which current Chromium wants (--use-gl is gone).
WEBGL_ARGS = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]


def with_audio_free(args):
    """args plus the audio-free flags (once each)."""
    out = list(args or [])
    return out + [a for a in AUDIO_FREE_ARGS if a not in out]


def without_default_mute(ignore):
    """ignore_default_args that also drops Playwright's own --mute-audio (it opens the real device); True stays True."""
    if ignore is True:
        return True
    return list(ignore or []) + [a for a in NO_DEFAULT_ARGS if a not in (ignore or [])]


def with_firefox_audio_free(prefs):
    """Firefox prefs plus the audio-free ones (which win)."""
    return {**(prefs or {}), **FIREFOX_AUDIO_FREE_PREFS}


def install():
    """Wrap Playwright's Chromium and Firefox launches (sync and async) to add the flags / prefs. Idempotent; no-op without Playwright."""
    for mod in ("playwright.sync_api", "playwright.async_api"):
        try:
            bt = __import__(mod, fromlist=["BrowserType"]).BrowserType
        except Exception:  # noqa: BLE001  (Playwright not installed, as on CI)
            continue
        for name in ("launch", "launch_persistent_context"):
            orig = getattr(bt, name)
            if getattr(orig, "_audio_free", False):
                continue

            def wrapped(self, *a, __orig=orig, **kw):
                if getattr(self, "name", "") == "chromium":
                    kw["args"] = with_audio_free(kw.get("args"))
                    kw["ignore_default_args"] = without_default_mute(kw.get("ignore_default_args"))
                elif getattr(self, "name", "") == "firefox":
                    kw["firefox_user_prefs"] = with_firefox_audio_free(kw.get("firefox_user_prefs"))
                return __orig(self, *a, **kw)
            wrapped._audio_free = True
            setattr(bt, name, wrapped)


# A CI runner is slower than a Mac (software WebGL, two browsers on four cores): the tests' own waits, which were
# tuned on a Mac, run 3 times as long there (a wait only costs its time when it fails).
CI_WAIT_SCALE = 3


def in_ci() -> bool:
    return os.environ.get("CI", "").lower() in ("true", "1")


def scale_waits():
    """In CI: Page.set_default_timeout and wait_for_function's timeout are CI_WAIT_SCALE times what a test says."""
    if not in_ci():
        return
    try:
        from playwright.sync_api import Page
    except Exception:  # noqa: BLE001
        return
    for name, pos in (("set_default_timeout", 0), ("wait_for_function", None)):
        orig = getattr(Page, name)
        if getattr(orig, "_scaled", False):
            continue

        def wrapped(self, *a, __orig=orig, __pos=pos, **kw):
            if __pos is not None and len(a) > __pos:
                a = (*a[:__pos], a[__pos] * CI_WAIT_SCALE, *a[__pos + 1:])
            elif kw.get("timeout"):
                kw["timeout"] = kw["timeout"] * CI_WAIT_SCALE
            return __orig(self, *a, **kw)
        wrapped._scaled = True
        setattr(Page, name, wrapped)


def skip_reason(report) -> str:
    """The reason of a skipped report (its longrepr is (file, line, "Skipped: reason"))."""
    lr = report.longrepr
    text = lr[2] if isinstance(lr, tuple) and len(lr) == 3 else str(lr)
    return text.removeprefix("Skipped: ")


def missing_browser_skip(report) -> bool:
    """True for a skip because Playwright or a browser of it (Chromium, WebKit) is not there (not for a WebGL-less browser)."""
    reason = skip_reason(report).lower()
    return any(w in reason for w in ("playwright", "chromium", "webkit")) and "webgl" not in reason and "firefox" not in reason
