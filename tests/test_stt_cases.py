"""tools/stt_cases.py: the private speech-to-text hard cases read by a model before a switch (#1497, #1664). Synthetic
tones and made-up texts only; the servers are fakes."""

import hashlib
import io
import json
import sys
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from tests.stt_worker_module import W

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import stt_cases as sc  # noqa: E402

END = 1793741312.0            # 16:28:32 at the department (made up)


def wav(rate=16000, seconds=0.5):
    x = (np.sin(np.arange(int(rate * seconds)) / 8) * 8000).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.tobytes())
    return out.getvalue()


def case_dir(tmp_path, *extra, audio=None):
    d = tmp_path / "set"
    d.mkdir()
    audio = audio or wav()
    (d / "a.wav").write_bytes(audio)
    base = {"file": "a.wav", "sha256": hashlib.sha256(audio).hexdigest(), "end": END}
    rows = [{**base, "clip": "c1", "kind": "hard", "number": "1628", "context": ["Engine 1"],
             "read": {"m (live)": "Mayday, sixteen twenty.", "other": "x"}}, *({**base, **e} for e in extra)]
    (d / "cases.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return tmp_path


class Server:
    """Answers say(context, number of the call) for every clip."""

    def __init__(self, say, kind="llama-asr"):
        self.id, self.kind, self.say, self.calls = "m", kind, say, []

    def call(self, data, prompt, context, fast):
        self.calls.append((data, context))
        text = self.say(context, len(self.calls))
        return SimpleNamespace(run=lambda: {"text": text})


def go(monkeypatch, tmp_path, say, *args, kind="llama-asr"):
    server = Server(say, kind)

    class Ctx:
        def __enter__(self):
            return server

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(sc, "serving", lambda *a: Ctx())
    monkeypatch.setattr(sc, "model_files", lambda *a: {})
    monkeypatch.setattr(sc, "find_program", lambda name: name)
    rc = sc.main(["--model", "qwen3-asr-1.7b-q8_0", "--cases", str(tmp_path), *args])
    return rc, server


def test_an_alarm_word_in_one_reading_fails(monkeypatch, tmp_path, capsys):
    """The false mayday of #1664: gone in the plain reading, there in one of the others."""
    say = lambda context, n: "Mayday, sixteen twenty." if n == 5 else "Maybe a sixteen twenty."   # noqa: E731
    rc, server = go(monkeypatch, case_dir(tmp_path), say)
    out = capsys.readouterr().out
    assert rc == 1 and "FAILED" in out and "invented: c1 (1 of 18)" in out
    assert len(server.calls) == 18 and [c for _w, c in server.calls].count(["Engine 1"]) == 9
    assert "Maybe a" not in out                    # texts only with --show


def test_quick_is_not_called_a_pass(monkeypatch, tmp_path, capsys):
    rc, server = go(monkeypatch, case_dir(tmp_path), lambda c, n: "1628", "--quick")
    out = capsys.readouterr().out.split("\nm (live)")[-1]
    assert rc == 0 and len(server.calls) == 1 and "not a check" in out and "  passed" not in out


def test_whisper_gets_no_context_list(monkeypatch, tmp_path):
    rc, server = go(monkeypatch, case_dir(tmp_path), lambda c, n: "1628.", kind="whisper-ggml")
    assert rc == 0 and len(server.calls) == 9 and not any(c for _w, c in server.calls)


def test_a_real_alarm_word_missed_fails(monkeypatch, tmp_path, capsys):
    alarm = {"clip": "c2", "kind": "alarm", "alarm": True}
    root = case_dir(tmp_path, alarm)
    assert go(monkeypatch, root, lambda c, n: "copy")[0] == 1
    assert "missed: c2 (9 of 9)" in capsys.readouterr().out


def test_score():
    cases = [{"clip": "a", "kind": "hard", "number": "1628", "end": END},
             {"clip": "b", "kind": "alarm", "alarm": True, "end": END}]
    s = sc.score(cases, {"a": ["Sixteen twenty-eight.", "Emergency sixteen twenty."], "b": ["Mayday mayday mayday"]})
    assert s == {"invented": {}, "missed": {}, "emergency": {"a": 1}, "numbers": {"hard": [1, 1]}}
    assert sc.number_right(cases[0], "16:28") and not sc.number_right(cases[0], "Sixteen twenty.")
    assert sc.number_right(cases[1], "anything") is None


def test_the_plain_reading_is_the_hubs_wav():
    pcm = np.arange(1, 1601, dtype=np.int16)
    with wave.open(io.BytesIO(sc.clip_wav(pcm, *sc.WAYS[0]))) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
    assert not x[:8000].any() and not x[-8000:].any() and np.array_equal(x[8000:-8000], pcm)
    assert len(set(sc.WAYS)) == len(sc.WAYS) == 9
    loud = np.array([30000, -30000], dtype=np.int16)
    assert max(np.frombuffer(sc.clip_wav(loud, gain=1.4)[44:], "<i2")) == 32767        # clipped, never wrapped


@pytest.mark.parametrize("broken", ["none", "hash", "rate", "gone", "line"])
def test_a_set_that_cannot_be_read_whole_is_no_pass(monkeypatch, tmp_path, capsys, broken):
    root = tmp_path if broken == "none" else case_dir(tmp_path, audio=wav(rate=8000) if broken == "rate" else None)
    if broken == "hash":
        (root / "set" / "a.wav").write_bytes(wav(seconds=0.6))
    if broken == "gone":
        (root / "set" / "a.wav").unlink()
    if broken == "line":
        (root / "set" / "cases.jsonl").write_text("{\n")
    assert go(monkeypatch, root, lambda c, n: "1628")[0] == 2
    assert "not run:" in capsys.readouterr().err


def test_an_unknown_model_and_a_failed_clip_are_no_pass(monkeypatch, tmp_path, capsys):
    root = case_dir(tmp_path)
    assert sc.main(["--model", "nope", "--cases", str(root)]) == 2

    def fail(context, n):
        raise sc.worker().WhisperError("llama-server said 500")
    assert go(monkeypatch, root, fail)[0] == 2


def test_the_servers_run_with_the_workers_own_flags():
    """Models.argv, called without a worker: a change to the live flags changes the check with it."""
    cat = sc.catalog()
    paths = {"model": Path("m.gguf"), "mmproj": Path("p.gguf")}
    a = sc.server_argv(cat["qwen3-asr-1.7b-q8_0"], paths, "llama-server", 9)
    assert a[:9] == ["llama-server", "-m", "m.gguf", "--mmproj", "p.gguf", "--host", "127.0.0.1", "--port", "9"]
    b = sc.server_argv(cat["large-v3-turbo-q5_0"], paths, "whisper-server", 9)
    assert b[:3] == ["whisper-server", "-m", "m.gguf"] and b[b.index("-l") + 1] == W.STT_LANGUAGE


def test_a_file_that_is_not_the_pinned_one_is_refused(tmp_path):
    entry = {"files": {"model": {"file": "m.bin", "url": "https://example.com/m", "bytes": 3, "sha256": "0" * 64}}}
    with pytest.raises(sc.CannotRun, match="--download"):
        sc.model_files(entry, tmp_path, False)
    (tmp_path / "m.bin").write_bytes(b"abc")
    with pytest.raises(sc.CannotRun, match="not the pinned file"):
        sc.model_files(entry, tmp_path, False)
