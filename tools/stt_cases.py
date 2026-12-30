#!/usr/bin/env python3
"""The speech-to-text hard cases, read by a model before a channel is switched to it (#1497, #1664).

    python tools/stt_cases.py --model qwen3-asr-1.7b-q8_0 [--model large-v3-turbo-q5_0 ...] [--download] [--show]

One command, on a Mac or a PC with llama.cpp and whisper.cpp installed; the hub and the GPU worker are never touched. A
model is an id of deploy/stt-worker/models.json: its pinned files (--models DIR; --download gets the missing ones), its
server started here with the worker's own flags, each clip sent with the worker's own request (deploy/stt-worker/
worker.py) and the hub's half second of silence on each side.

Each clip is read several ways (WAYS): as the hub sends it, then a little louder or quieter and with a little more or
less silence before it; a model that takes a context list (Qwen3-ASR) reads it all again with the case's. A borderline
word comes and goes with such changes: the false mayday of #1664 was gone in a single plain reading by the very model
that wrote it live. --quick: the plain reading only (a look, not a check).

The cases are PRIVATE radio audio, kept outside the repo: --cases DIR (or $SIZEUP_STT_CASES; default: sizeup-data/
stt-hard-cases beside the repo), every cases.jsonl under it. A line of one:

    {"clip": id, "file": "clips/x.flac" (or .wav), "sha256": its hash, "end": unix seconds,
     "kind": "hard" | "control" | "not_a_time" | "alarm", "number": "1628" (the time or number said),
     "alarm": true (a real or staged alarm word is in it), "context": ["Engine 1", ...] (optional: like the live list),
     "read": {"<model> (live)": the text the hub had}}

What decides:
    invented   an alarm phrase (sizeup/cad/alarms.py KEYWORDS) read, any way, in a clip that has none: FAILS
    missed     no alarm phrase read, some way, in a clip that has one ("alarm": true): FAILS
Shown, never deciding: "emergency" alone read in a clip without an alarm, and the numbers right in the plain reading, by
kind. The hard ones were picked because the live model missed them and the
controls because it didn't, so the counts compare a model with its own earlier run, not two models with each other.

Exit: 0 passed, 1 an alarm phrase invented or missed, 2 it could not be run whole (no cases, a file missing or changed,
a server that didn't start, a clip that failed). Prints counts only; --show prints the texts too (this terminal only:
never paste them into an issue or a PR)."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sizeup import stt_time  # noqa: E402
from sizeup.cad import alarms  # noqa: E402
from sizeup.cloud import flac  # noqa: E402

WORKER_DIR = ROOT / "deploy" / "stt-worker"
RATE = 16000
PAD_S = 0.5                                # the hub's silence on each side of a pool clip (HubApp._pool_audio_of)
# (silence before, loudness): the first is the hub's own
WAYS = ((PAD_S, 1.0), *((a, g) for a in (0.4, 0.5, 0.6) for g in (0.7, 1.0, 1.4) if (a, g) != (PAD_S, 1.0)))
START_S = 180.0                            # a server loads its model and answers a test decode in this long
CLIP_S = 60.0
PROGRAMS = {"whisper-ggml": "whisper-server", "llama-asr": "llama-server"}


class CannotRun(Exception):
    """The check could not be made whole: exit 2, never a pass."""


def worker():
    """deploy/stt-worker/worker.py as a module (its folder isn't a package)."""
    name = "sizeup_stt_worker"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, WORKER_DIR / "worker.py")
        mod = sys.modules[name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return sys.modules[name]


# -- the cases -------------------------------------------------------------------------------------------------------

def load_cases(root: Path) -> list[dict]:
    files = sorted(root.rglob("cases.jsonl")) if root.is_dir() else []
    out = []
    for f in files:
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip():
                try:
                    c = json.loads(line)
                    c["path"] = f.parent / c["file"]
                    c["clip"], c["kind"], c["end"] = str(c["clip"]), str(c["kind"]), float(c["end"])
                except (ValueError, KeyError, TypeError) as e:
                    raise CannotRun(f"{f.parent.name}/{f.name} line {n}: {type(e).__name__}") from None
                out.append(c)
    if not out:
        raise CannotRun(f"no cases.jsonl under {root} (--cases DIR or $SIZEUP_STT_CASES)")
    return out


def clip_pcm(case: dict) -> np.ndarray:
    """The clip's own audio (16 kHz, 16-bit mono), checked against its saved hash."""
    try:
        data = case["path"].read_bytes()
    except OSError as e:
        raise CannotRun(f"{case['clip']}: its audio: {type(e).__name__}") from None
    if case.get("sha256") and hashlib.sha256(data).hexdigest() != case["sha256"]:
        raise CannotRun(f"{case['clip']}: its audio isn't the one that was saved (SHA-256)")
    try:
        if data[:4] == b"fLaC":
            pcm, rate = flac.decode(data)
        else:
            with wave.open(io.BytesIO(data)) as w:
                if w.getnchannels() != 1 or w.getsampwidth() != 2:
                    raise ValueError("not 16-bit mono")
                pcm, rate = np.frombuffer(w.readframes(w.getnframes()), "<i2"), w.getframerate()
    except (flac.FlacError, wave.Error, EOFError, ValueError) as e:
        raise CannotRun(f"{case['clip']}: its audio can't be read ({type(e).__name__})") from None
    if rate != RATE:
        raise CannotRun(f"{case['clip']}: {rate} Hz, not {RATE}")
    return np.asarray(pcm, dtype=np.int16)


def clip_wav(pcm: np.ndarray, before_s: float = PAD_S, gain: float = 1.0) -> bytes:
    """The WAV a worker gets: the hub's (half a second of silence on each side) unless told another way."""
    x = np.clip(np.asarray(pcm, dtype=np.float64) * gain, -32768, 32767).astype("<i2")
    pads = [np.zeros(int(RATE * s), dtype="<i2") for s in (before_s, PAD_S)]
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.concatenate([pads[0], x, pads[1]]).tobytes())
    return out.getvalue()


# -- the score -------------------------------------------------------------------------------------------------------

def number_right(case: dict, text: str) -> bool | None:
    """Is the number said in the text, however it is written ("sixteen twenty-eight", "16:28"); None: no number."""
    want = str(case.get("number") or "")
    if not want:
        return None
    got = {stt_time.canonical(r.hhmm) for r in stt_time.readings(text or "")}
    chk = stt_time.check(text or "", case["end"])          # (a 12-hour reading of a time that fits the clock)
    if chk is not None and chk.result == stt_time.MATCH:
        got.add(chk.said)
    return want in got


def score(cases: list[dict], texts: dict[str, list[str]]) -> dict:
    """texts {clip: its readings, the plain one first} -> {invented, missed, emergency: {clip: readings with (missed:
    without) it}, numbers: {kind: [right, of]}}."""
    out: dict = {"invented": {}, "missed": {}, "emergency": {}, "numbers": {}}
    for c in cases:
        got = texts.get(c["clip"])
        if not got:
            continue
        n = sum(bool(alarms.find(t, alarms.KEYWORDS)[0]) for t in got)
        if c.get("alarm"):
            if n < len(got):
                out["missed"][c["clip"]] = len(got) - n
        else:
            if n:
                out["invented"][c["clip"]] = n
            m = sum(bool(alarms.find(t, ("emergency",))[0]) for t in got)
            if m:
                out["emergency"][c["clip"]] = m
        ok = number_right(c, got[0])
        if ok is not None:
            k = out["numbers"].setdefault(c["kind"], [0, 0])
            k[0] += ok
            k[1] += 1
    return out


def live_texts(cases: list[dict]) -> dict[str, dict[str, list[str]]]:
    """What the hub had for each clip when it was saved, by model: {"<model> (live)": {clip: [text]}}."""
    out: dict = {}
    for c in cases:
        for name, text in (c.get("read") or {}).items():
            if name.endswith("(live)"):
                out.setdefault(name, {})[c["clip"]] = [str(text)]
    return out


def report(name: str, s: dict, texts: dict[str, list[str]], took: list[float]) -> str:
    kinds = " · ".join(f"{k} {a}/{b}" for k, (a, b) in sorted(s["numbers"].items())) or "none"
    n = sum(map(len, texts.values()))
    pace = f" · {sorted(took)[len(took) // 2]:.2f} s a reading (median, here)" if took else ""

    def said(d: dict) -> str:
        return f"{len(d)} clips, {sum(d.values())} readings" if d else "none"
    return (f"{name}: {len(texts)} clips, {n} readings{pace}\n"
            f"  alarm phrase invented: {said(s['invented'])} · missed: {said(s['missed'])}\n"
            f"  \"emergency\" invented (never decides): {said(s['emergency'])}\n"
            f"  numbers right, plain reading (never decides): {kinds}")


# -- a model's server, as the worker runs it -------------------------------------------------------------------------

def catalog() -> dict:
    return worker().check_catalog(json.loads((WORKER_DIR / "models.json").read_text(encoding="utf-8")))


def model_files(entry: dict, folder: Path, download: bool) -> dict:
    """{role: path} of its pinned files in folder, each checked (size, SHA-256)."""
    w, out = worker(), {}
    for role, f in entry["files"].items():
        p = folder / f["file"]
        if not p.is_file():
            if not download:
                raise CannotRun(f"{f['file']} isn't in {folder}: --download gets it ({f['bytes'] / 1e6:.0f} MB)")
            print(f"getting {f['file']} ({f['bytes'] / 1e6:.0f} MB)", file=sys.stderr)
            try:
                w.download_file(f["url"], p, f["bytes"], f["sha256"])
            except (w.DownloadError, OSError) as e:
                raise CannotRun(f"{f['file']}: not downloaded ({type(e).__name__})") from None
        h = hashlib.sha256()
        with open(p, "rb") as fh:
            for chunk in iter(lambda fh=fh: fh.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != f["sha256"]:
            raise CannotRun(f"{p}: not the pinned file (SHA-256)")
        out[role] = p
    return out


def server_argv(entry: dict, paths: dict, prog: str, port: int) -> list:
    """The worker's own command line for this model (Models.argv: a change to the live flags is a change here)."""
    w = worker()
    models = SimpleNamespace(paths=lambda e: paths, _prog=lambda kind: prog, whisper_argv=list)
    return w.Models.argv(models, entry, port)


def find_program(name: str) -> str | None:
    """On the PATH, else in Homebrew's folders (a shell that never read the profile has no PATH to them)."""
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(("/opt/homebrew/bin", "/usr/local/bin")))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def serving(entry: dict, paths: dict, prog: str):
    """The model's server on a free loopback port, once it answered a test decode; stopped at the end."""
    w, port = worker(), free_port()
    s = w.ModelServer(entry, paths, port, None, CLIP_S)
    env = w.llm_env(s.key) if s.key else None
    with tempfile.TemporaryFile() as log:
        try:
            p = subprocess.Popen(server_argv(entry, paths, prog, port), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, env=env)
        except OSError as e:
            raise CannotRun(f"{prog}: {type(e).__name__}") from None
        try:
            t0 = time.monotonic()
            while True:
                try:
                    if s.alive():
                        s.test()
                        break
                except w.WhisperError:
                    pass                                    # (still loading: it refuses or says 503)
                if p.poll() is not None or time.monotonic() - t0 > START_S:
                    log.seek(max(0, log.tell() - 1500))
                    how = "exited" if p.poll() is not None else "never answered"
                    raise CannotRun(f"{entry['id']}: its server {how} ({prog}); its log ends:\n{log.read().decode(errors='replace')}")
                time.sleep(0.25)
            yield s
        finally:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


def read_all(server, cases: list[dict], pcms: dict, ways=WAYS) -> tuple[dict[str, list[str]], list[float]]:
    """Every clip by this server, every way, as the worker asks for a fire channel's (fast)."""
    texts: dict[str, list[str]] = {}
    took = []
    for c in cases:
        lists = [[]]
        if server.kind == "llama-asr" and c.get("context") and len(ways) > 1:
            lists.append([str(x) for x in c["context"]])
        for context in lists:
            for before_s, gain in ways:
                t0 = time.monotonic()
                try:
                    out = server.call(clip_wav(pcms[c["clip"]], before_s, gain), "", context, True).run()
                except worker().WhisperError as e:
                    raise CannotRun(f"{server.id}: {c['clip']}: {e}") from None
                took.append(time.monotonic() - t0)
                texts.setdefault(c["clip"], []).append(" ".join(str(out.get("text", "")).split()))
    return texts, took


def run(args) -> int:
    cases = load_cases(Path(args.cases).expanduser())
    pcms = {c["clip"]: clip_pcm(c) for c in cases}
    known = catalog()
    for mid in args.model:
        if mid not in known:
            raise CannotRun(f"{mid}: not in models.json ({', '.join(known)})")
    for name, texts in live_texts(cases).items():
        print(report(f"{name}, when saved", score(cases, texts), texts, []))
    bad = False
    for mid in args.model:
        entry = known[mid]
        name = PROGRAMS[entry["kind"]]
        prog = getattr(args, name.replace("-", "_")) or find_program(name)
        if not prog:
            raise CannotRun(f"no {name} on this machine (--{name} PATH)")
        paths = model_files(entry, Path(args.models).expanduser(), args.download)
        with serving(entry, paths, prog) as server:
            texts, took = read_all(server, cases, pcms, WAYS[:1] if args.quick else WAYS)
        s = score(cases, texts)
        failed = bool(s["invented"] or s["missed"])
        bad = bad or failed
        print(report(mid, s, texts, took))
        print("  FAILED" if failed else
              "  no alarm phrase in a plain reading: not a check" if args.quick else "  passed", flush=True)
        for what in ("invented", "missed"):
            for clip, n in s[what].items():
                print(f"  {what}: {clip} ({n} of {len(texts[clip])})")
        if args.show:
            for c in cases:
                ok = number_right(c, texts[c["clip"]][0])
                rest = sorted(set(texts[c["clip"]][1:]) - {texts[c["clip"]][0]})
                print(f"  {'  ' if ok is None else 'ok' if ok else '--'} {c['kind']:10} {c.get('number') or '':4}  "
                      + " | ".join([texts[c["clip"]][0], *rest]))
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read the private speech-to-text hard cases with a model.")
    ap.add_argument("--model", action="append", required=True,
                    help="an id of deploy/stt-worker/models.json (repeatable)")
    ap.add_argument("--cases", default=os.environ.get("SIZEUP_STT_CASES")
                    or str(ROOT.parent / "sizeup-data" / "stt-hard-cases"))
    ap.add_argument("--models", default="~/.cache/sizeup-stt-models", help="the folder with the model files")
    ap.add_argument("--download", action="store_true", help="get a model's missing files (pinned, checked)")
    ap.add_argument("--quick", action="store_true", help="one plain reading a clip: a look, not a check")
    ap.add_argument("--show", action="store_true", help="print the texts too (private)")
    ap.add_argument("--whisper-server", default="")
    ap.add_argument("--llama-server", default="")
    try:
        return run(ap.parse_args(argv))
    except CannotRun as e:
        print(f"not run: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
