"""Audio-free test browsers. A test Chromium must never open a CoreAudio output stream: two runs of live-player tests next
to heavy pytest load wedged the Mac's coreaudiod at ~216% CPU (IO overloads feeding OverloadReporter and AudioAnalytics).
AUDIO_FREE_ARGS goes onto every Chromium launch in tests/: conftest.py installs it into Playwright's BrowserType.launch
and launch_persistent_context, so even a launch that forgets it is covered (pytest-playwright's fixtures launch through the
same calls). tests/test_browser_flags.py guards it."""

from __future__ import annotations

# --disable-audio-output alone: Chromium's audio service then opens no CoreAudio output stream and an AudioContext still
# runs (currentTime advances) on a fake sink. Do NOT add --mute-audio: with it Chromium opens the real device (muted),
# measured with `sample` on the browser processes (HALC_ProxyIOContext::IOWorkLoop present 6 of 6 runs with it, 0 of 6 without).
AUDIO_FREE_ARGS = ["--disable-audio-output"]
NO_DEFAULT_ARGS = ["--mute-audio"]       # Playwright adds this to headless Chromium by default


def with_audio_free(args):
    """args plus the audio-free flags (once each)."""
    out = list(args or [])
    return out + [a for a in AUDIO_FREE_ARGS if a not in out]


def without_default_mute(ignore):
    """ignore_default_args that also drops Playwright's own --mute-audio (it opens the real device); True stays True."""
    if ignore is True:
        return True
    return list(ignore or []) + [a for a in NO_DEFAULT_ARGS if a not in (ignore or [])]


def install():
    """Wrap Playwright's Chromium launches (sync and async) to add the flags. Idempotent; no-op without Playwright."""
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
                return __orig(self, *a, **kw)
            wrapped._audio_free = True
            setattr(bt, name, wrapped)
