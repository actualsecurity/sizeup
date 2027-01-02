"""The NixOS station says how its last run ended (deploy/station/nixos/alive.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("nixos_alive", ROOT / "deploy/station/nixos/alive.py")
alive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alive)

T0 = 1_800_000_000.0


@pytest.fixture
def pc(tmp_path, capsys):
    (tmp_path / "pstore").mkdir()
    (tmp_path / "watchdog/watchdog0").mkdir(parents=True)

    class PC:
        state, traces, card = tmp_path / "alive.json", tmp_path / "pstore", tmp_path / "watchdog/watchdog0/bootstatus"

        def start(self, boot, now, uptime=30.0):
            stamp = alive.start(boot, now, uptime, self.state, self.traces, tmp_path / "watchdog")
            return stamp, capsys.readouterr().out.strip()

        def trace(self, name, text):
            (self.traces / name).mkdir()
            (self.traces / name / "dmesg.txt").write_text(text)

    return PC()


def test_the_first_start_claims_nothing(pc):
    pc.trace("old", "Kernel panic - not syncing: long ago\n")
    assert pc.start("one", T0)[1] == "<6>no record of an earlier run"


def test_shut_down_properly(pc):
    stamp, _ = pc.start("one", T0)
    alive.save({**stamp, "at": T0 + 60, "clean": True}, pc.state)
    line = pc.start("two", T0 + 60 + 600 + 30)[1]
    assert line.startswith("<6>the last run was shut down properly; last alive ") and line.endswith("gone about 10 min")


def test_a_pulled_plug_or_a_freeze_are_not_told_apart(pc):
    pc.start("one", T0)
    line = pc.start("two", T0 + 3 * 3600 + 30)[1]
    assert line.startswith("<4>the last run was NOT shut down: power lost, frozen or reset (nothing shows which);")
    assert line.endswith("gone about 3 h 0 min")


def test_a_panic_is_named_once(pc):
    pc.start("one", T0)
    pc.trace("1", "Panic#1 Part1\n[ 12.0] Kernel panic - not syncing: hung_task: blocked tasks\n")
    assert "NOT shut down: kernel panic (hung_task: blocked tasks);" in pc.start("two", T0 + 100)[1]
    assert "power lost, frozen or reset" in pc.start("three", T0 + 200)[1]      # the old trace is not news


def test_a_trace_without_a_panic_and_one_during_a_shutdown(pc):
    stamp, _ = pc.start("one", T0)
    alive.save({**stamp, "clean": True}, pc.state)
    pc.trace("1", "Oops#1 Part1\n")
    assert "shut down properly, and a crash was recorded since: the kernel left a crash trace" in pc.start("two", T0 + 100)[1]


def test_the_watchdog_only_when_its_card_says_so(pc):
    pc.start("one", T0)
    pc.card.write_text("0\n")
    assert "watchdog" not in pc.start("two", T0 + 100)[1]
    pc.card.write_text("32\n")
    assert "NOT shut down: restarted by the hardware watchdog;" in pc.start("three", T0 + 200)[1]


def test_a_restart_of_the_service_says_nothing(pc):
    pc.start("one", T0)
    assert pc.start("one", T0 + 100)[1] == ""


def test_a_damaged_record_and_a_clock_behind(pc):
    pc.state.write_text("\0\0\0")
    assert pc.start("one", T0)[1] == "<4>how the last run ended is not known: its record can't be read"
    assert pc.start("two", T0 - 3600)[1].endswith("how long it was gone is not known (the clock is behind)")


@pytest.mark.parametrize("state,clean", [("stopping\n", True), ("running\n", False), ("degraded\n", False)])
def test_marked_only_when_the_system_goes_down(monkeypatch, state, clean):
    monkeypatch.setattr(alive.subprocess, "run", lambda *a, **k: alive.subprocess.CompletedProcess(a, 0, state, ""))
    assert alive.shutting_down() is clean


def test_asked_again_when_the_stop_signal_hit_the_question_too(monkeypatch):
    said = ["stopping\n", ""]
    monkeypatch.setattr(alive.subprocess, "run", lambda *a, **k: alive.subprocess.CompletedProcess(a, 0, said.pop(), ""))
    assert alive.shutting_down() is True and not said
    monkeypatch.setattr(alive.subprocess, "run", lambda *a, **k: alive.subprocess.CompletedProcess(a, -15, "", ""))
    assert alive.shutting_down() is False


def test_a_full_disk_says_the_line_once_and_goes_on(pc, monkeypatch, capsys):
    def full(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(alive, "save", full)
    stamp = alive.start("b1", 1_800_000_000.0, 30.0, pc.state, pc.traces, pc.traces)
    assert stamp["boot"] == "b1" and "not stamped: OSError" in capsys.readouterr().err
