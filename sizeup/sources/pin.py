"""The incident-source adapter's pin (H3a of #1071): which one station of several runs the adapters.

The county CAD feed uses a shared account: only one station may poll it. A hub with the cap "adapter_pin" says in every
state answer whether THIS station holds the pin ("adapter_hold", a boolean). The station's adapters (App.start_sources,
the SourceRunner) then run:

    cap absent       as before the pin: they run (an older hub, a station with no hub, or nothing kept: a fresh install)
    cap, hold true   they run: this station is the holder
    cap, hold false  they don't: standby, pinned to another station. A holder that is told false stops them within
                     the state post's cycle (SourceRunner.stop: each adapter's close(), no request of its own)

No answer (the hub away) changes nothing: the last word stands. It is kept on disk beside the hub's caps
(hub_adapter_pin.json, written whole or not at all), so a restart while the hub is away keeps it too. The station never
starts them fresh without a true from a hub with the cap, and never stops them on silence. A cap with no adapter_hold
(or one that isn't a boolean) keeps the last hold. Standard library only.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Callable

CAP = "adapter_pin"                 # the hub's cap (its state answer's "caps")
FIELD = "adapter_hold"              # ... and the answer's field: true = this station holds the pin
FILE = "hub_adapter_pin.json"       # {"cap": bool, "hold": bool | null}, beside hub_caps.json
HOLDER, STANDBY, AS_TODAY = "holder", "standby", "as_today"
# ... and as it runs on the station (App.sources_pin): told to stop, a poll may still be under way; pinned here, none loaded
STOPPING, HOLDER_NOT_LOADED = "stopping", "holder_not_loaded"
WORDS = {HOLDER: "holder", STANDBY: "standby (pinned to another station)", AS_TODAY: "as today",
         STOPPING: "stopping", HOLDER_NOT_LOADED: "holder (not loaded)"}


ROW = "County adapter"              # the station's own screen: its row while the adapters don't run as they should


def row(mode: str) -> dict | None:
    """The monitor header's row for the pin as it runs here (App.radio_status): only standby, stopping, or pinned here
    with none loaded; None otherwise (holder, as today: nothing said). Never sent to the hub as a radio."""
    if mode not in (STANDBY, STOPPING, HOLDER_NOT_LOADED):
        return None
    return {"label": ROW, "mhz": None, "state": "off", "word": WORDS[mode].split(" (")[0],
            "detail": f"County adapter: {WORDS[mode]}", "open": False, "quieting_db": None, "restarts": 0,
            "last_heard": None}


def word(mode: str) -> str:
    """For people: "county adapter: holder" / "standby (pinned to another station)" / "stopping" / ..."""
    return f"county adapter: {WORDS.get(mode, mode)}"


def pin_path(outbox: str) -> Path | None:
    """Where the pin is kept: beside the station's outbox (as hub_caps.json is); None without one on disk."""
    return Path(outbox).with_name(FILE) if outbox and outbox != ":memory:" else None


def _write(path: Path, text: str) -> bool:
    """Whole or not at all: a temporary file in the same directory, flushed to disk, renamed over the old one."""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except OSError:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


class AdapterPin:
    def __init__(self, path: Path | str | None = None, log: Callable[[str], None] = print):
        self.path = Path(path) if path else None
        self.log = log
        self.cap = False                    # the hub said it has the cap (the last answer, or what was kept)
        self.hold: bool | None = None       # ... and its adapter_hold (None: never said)
        self.on_change: Callable[[], None] = lambda: None     # the app's gate looks again
        self._lock = threading.Lock()
        self._save_failed = False
        self._load()

    def _load(self) -> None:
        """What was kept: the cap and the hold decide from the start. Nothing kept (or a file of another shape): as if
        the cap were absent."""
        if self.path is None or not self.path.is_file():
            return
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            d = None
        if not (isinstance(d, dict) and isinstance(d.get("cap"), bool)
                and (d.get("hold") is None or isinstance(d.get("hold"), bool))):
            self.log(f"incident sources: adapter pin: {self.path.name} unreadable: as if the hub had no pin")
            return
        self.cap, self.hold = d["cap"], (d.get("hold") if d["cap"] else None)
        if self.cap:
            self.log(f"incident sources: adapter pin as last said: county adapter: {WORDS[self.mode()]}")

    def run(self) -> bool:
        """The adapters may run: no cap, or the cap and a true."""
        return not self.cap or self.hold is True

    def mode(self) -> str:
        return AS_TODAY if not self.cap else HOLDER if self.hold is True else STANDBY

    def word(self) -> str:
        """The hub's word for people: "county adapter: holder" / "standby (pinned to another station)" / "as today"."""
        return word(self.mode())

    def clear(self) -> None:
        """A person on the station forgets the hub's word (sudo sizeup-station adapter pin clear): the file deleted, as
        a fresh install (no cap: as before the pin) until a hub with the cap answers again; the gate is told."""
        with self._lock:
            if self.path is not None:
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as e:                # (kept: nothing changes until it can be deleted)
                    raise RuntimeError(f"{self.path.name} not deleted: {type(e).__name__}") from None
            was = self.mode()
            self.cap, self.hold = False, None
        if was != AS_TODAY:
            self.log(f"incident sources: county adapter: {WORDS[was]} -> {WORDS[AS_TODAY]} (cleared here)")
        try:
            self.on_change()
        except Exception as e:  # noqa: BLE001
            self.log(f"incident sources: adapter pin: the gate not told: {type(e).__name__}")

    def take(self, cap: bool, hold) -> bool:
        """One state answer's word (never called without an answer): cap, the hub has "adapter_pin"; hold, its
        adapter_hold as sent (left out, or not a boolean: the last hold stands). True when it changed; kept on disk
        first, then the gate is told."""
        cap = bool(cap)
        with self._lock:
            new = (hold if isinstance(hold, bool) else self.hold) if cap else None
            if (cap, new) == (self.cap, self.hold):
                return False
            was = self.mode()
            if self.path is not None:
                ok = _write(self.path, json.dumps({"cap": cap, "hold": new}))
                if not ok and not self._save_failed:
                    self.log(f"incident sources: adapter pin: {self.path.name} not written (kept in memory)")
                self._save_failed = not ok
            self.cap, self.hold = cap, new
            now = self.mode()
        if now != was:
            self.log(f"incident sources: county adapter: {WORDS[was]} -> {WORDS[now]}")
        try:
            self.on_change()
        except Exception as e:  # noqa: BLE001 - the gate's own trouble: never the link's
            self.log(f"incident sources: adapter pin: the gate not told: {type(e).__name__}")
        return True
