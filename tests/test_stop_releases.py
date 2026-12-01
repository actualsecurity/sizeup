"""An app's threads end with its stop (#984). Each one left running kept the whole app reachable (its CAD, stores,
caches and layers: ~35-70 MB a hub), and a test worker that made hundreds of apps grew to GBs: CI's shard 1 reached
~14 GB of the runner's 16 and the runner died with no log. The ones left were the intel model backing's thread, the
janitor's sleep, the stopped speech-to-text worker's loop, the intel engine (App.stop never stopped it) and the
address history (HubApp.stop never stopped it); intel's module-level live engine held the last app too."""

import threading
import time
from dataclasses import replace

from sizeup import app as appmod
from sizeup.intel import engine as intel_engine
from tests.test_app import cfg as app_cfg
from tests.test_cloud import HubRun, call, hub_cfg


def left_after(before: set, within_s: float = 15.0) -> list[str]:
    """The threads started since `before` still running after within_s (a layer's may finish its last wait first)."""
    end = time.monotonic() + within_s
    while True:
        left = sorted(t.name for t in threading.enumerate() if t not in before and t.is_alive())
        if not left or time.monotonic() > end:
            return left
        time.sleep(0.2)


def test_a_stopped_hubs_threads_all_end(tmp_path):
    before = set(threading.enumerate())
    h = HubRun(hub_cfg(tmp_path))
    call(h.url + "/api/cad/health", token=None, timeout=5.0)        # (Health starts the intel model's thread)
    h.close()
    assert left_after(before) == []
    assert intel_engine._live is not h.app.cad.intel


def test_a_stopped_station_apps_threads_all_end(tmp_path):
    (tmp_path / "state").mkdir()
    before = set(threading.enumerate())
    app = appmod.App(replace(app_cfg(tmp_path), rtl_fm=str(tmp_path / "no-rtl_fm"),
                             cad_db=str(tmp_path / "state" / "cad.sqlite"))).start()
    app.stop()
    assert left_after(before) == []
    assert intel_engine._live is not app.cad.intel
