"""The trunk-recorder live tap's datagrams (#1036): sizeup/radio/trlive.py, the reference decoder, against the format
deploy/trunk-recorder/README.md ("Live tap") gives and the patch (install-linux.sh tr_patch) writes. The patch itself is
tested on the real sink in CI (.github/scripts/tr_split_test.cc), whose datagrams the decoder then checks
(tr-split-test.sh). Invented talkgroups and stems."""

from __future__ import annotations

import json
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from sizeup.radio import trlive
from tests.test_p25_transmissions import the_patch

ROOT = Path(__file__).resolve().parents[1]
STEM = "9211-1790954731.970_770181250.0-call_1"


def head(kind: int, sid: int) -> bytes:
    return b"SZLV" + bytes([1, kind, 0, 0]) + struct.pack("<I", sid)


def start(sid=1, tg=9211, k=0, offset=0, ms=1_790_954_731_970, rate=8000, slot=0, emergency=0, system=b"test",
          stem=STEM.encode()) -> bytes:
    return head(1, sid) + struct.pack("<IIIqIbBBB", tg, k, offset, ms, rate, slot, emergency, len(system),
                                      len(stem)) + system + stem


def audio(sid=1, offset=0, samples=(0, 1, -1, 32767, -32768)) -> bytes:
    return head(2, sid) + struct.pack("<IHH", offset, len(samples), 0) + struct.pack(f"<{len(samples)}h", *samples)


def end(sid=1, samples=5, reason=0) -> bytes:
    return head(3, sid) + struct.pack("<IB3x", samples, reason)


def dump(path: Path, dgs: list[bytes]) -> Path:
    path.write_bytes(b"".join(struct.pack("<I", len(d)) + d for d in dgs))
    return path


def test_each_type_decodes_as_the_readme_lays_it_out():
    s = trlive.decode(start(sid=7, tg=9211, k=2, offset=6000, slot=-1, emergency=1))
    assert s == trlive.Start(7, "test", 9211, STEM, 2, 6000, 1_790_954_731_970, 8000, -1, True)
    assert s.sid == STEM + "-t2"                                  # the part's id (#986): <call>-t<k>
    assert len(start()) == 40 + 4 + len(STEM)
    a = trlive.decode(audio(sid=7, offset=6000))
    assert (a.id, a.offset, a.n) == (7, 6000, 5)
    assert struct.unpack("<5h", a.pcm) == (0, 1, -1, 32767, -32768)
    assert len(audio(samples=[0] * trlive.MAX_SAMPLES)) == 20 + 2 * 2000 <= trlive.MAX_DATAGRAM
    for reason, word in enumerate(("normal", "encrypted", "ignored", "dropped")):
        assert trlive.decode(end(sid=7, samples=12000, reason=reason)) == trlive.End(7, 12000, word)
    assert len(end()) == 20


@pytest.mark.parametrize("bad", [
    b"", b"SZLV", b"XXXX" + start()[4:], start()[:4] + b"\x02" + start()[5:],   # magic, version
    start()[:-1], start() + b"x", audio()[:-1], audio() + b"\0\0", end()[:-1], end() + b"\0",
    end(reason=4), head(4, 1) + b"\0" * 8,
    head(2, 1) + struct.pack("<IHH", 0, 2001, 0) + b"\0" * 4002,                 # over 2000 samples
])
def test_anything_else_is_a_bad_datagram(bad):
    with pytest.raises(trlive.BadDatagram):
        trlive.decode(bad)


def test_streams_follow_on_by_offset_and_count_gaps_and_orphans():
    st = trlive.Streams()
    for d in (start(sid=1), audio(sid=1, offset=0), audio(sid=1, offset=5), end(sid=1, samples=10),
              start(sid=2, offset=6000), audio(sid=2, offset=6000), audio(sid=2, offset=6010),   # 6005..6010 lost
              audio(sid=3), end(sid=1)):                                                       # no start; after its end
        st.feed(trlive.decode(d))
    one, two = st.order
    assert (one.next, len(one.pcm), one.gaps, one.end.reason) == (10, 20, 0, "normal")
    assert (two.start.offset, two.next, two.gaps, two.end) == (6000, 6015, 1, None)
    assert st.orphans == 2


def test_check_a_dump_as_ci_does_with_the_system_python(tmp_path):
    good = dump(tmp_path / "good.dump", [start(sid=1), audio(sid=1), end(sid=1, samples=5),
                                         start(sid=2, k=1, offset=8), audio(sid=2, offset=8), end(sid=2, reason=1)])
    run = subprocess.run([sys.executable, "-I", str(ROOT / "sizeup" / "radio" / "trlive.py"), "check", str(good)],
                         capture_output=True, text=True, cwd=tmp_path)       # -I: the standard library only
    assert run.returncode == 0, run.stderr
    got = json.loads(run.stdout)
    assert got == {"datagrams": 6, "start": 2, "audio": 2, "end": 2, "streams": 2, "open": 0, "gaps": 0, "orphans": 0,
                   "ends": {"normal": 1, "encrypted": 1}, "samples": 10}
    for name, dgs in (("open", [start(), audio()]), ("gap", [start(), audio(offset=3), end()]),
                      ("orphan", [audio(), end()]), ("empty", []), ("bad", [start()[:-1]])):
        assert trlive.main(["check", str(dump(tmp_path / f"{name}.dump", dgs))]) == 1, name
    (tmp_path / "cut.dump").write_bytes(struct.pack("<I", 40) + start()[:10])
    assert trlive.main(["check", str(tmp_path / "cut.dump")]) == 1
    assert trlive.main(["nope"]) == 2


def test_the_patch_writes_what_the_decoder_reads():
    patch = the_patch()
    added = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+"))
    assert "static const size_t LIVE_MAX = 2000;" in added and trlive.MAX_SAMPLES == 2000
    assert "{'S', 'Z', 'L', 'V'}" in added and trlive.MAGIC == b"SZLV"
    assert "static const unsigned char LIVE_VERSION = 1;" in added and trlive.VERSION == 1
    assert "enum { LIVE_START = 1, LIVE_AUDIO = 2, LIVE_END = 3 };" in added
    assert (trlive.START, trlive.AUDIO, trlive.END) == (1, 2, 3)
    assert "enum { LIVE_NORMAL = 0, LIVE_ENCRYPTED = 1, LIVE_IGNORED = 2, LIVE_DROPPED = 3 };" in added
    assert trlive.REASONS == ("normal", "encrypted", "ignored", "dropped")
    # the start's fields at the offsets the decoder unpacks them from (12 + "<IIIqIbBBB")
    for field in ("live_le32(b + 12, (std::uint32_t)d_current_call_talkgroup);",
                  "live_le32(b + 16, (std::uint32_t)transmission_list.size());",
                  "live_le32(b + 20, (std::uint32_t)(d_sample_count - 1));",
                  "live_le64(b + 24, (std::uint64_t)d_start_time_ms);", "live_le32(b + 32, d_sample_rate);",
                  "b[36] = (unsigned char)(signed char)d_current_call->get_tdma_slot();",
                  "b[37] = d_current_call->get_emergency() ? 1 : 0;", "b[38] = (unsigned char)sys_n;",
                  "b[39] = (unsigned char)stem_n;", "live_le32(b + 12, d_live_off);",
                  "live_le16(b + 16, (std::uint16_t)n);", "live_le32(b + 12, d_sample_count);",
                  "b[16] = (unsigned char)reason;"):
        assert field in added, field


def test_one_write_path_and_a_tap_that_never_waits():
    patch = the_patch()
    added = [line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
    # the WAV is written in one place: the helper (the stock write replaced by it, test_p25_transmissions)
    assert [line.strip() for line in added if "wav_write_sample(" in line] == [
        "wav_write_sample(d_fp, sample, d_bytes_per_sample);"]
    body = "\n".join(added)
    helper = body[body.index("inline void transmission_sink::sizeup_write"):]
    helper = helper[:helper.index("\n}\n")]
    assert "d_sample_count++;" in helper and "if (d_live_want) {" in helper
    send = body[body.index("void live_send("):]
    send = send[:send.index("\n}\n")]
    assert "MSG_DONTWAIT" in send and "dropped++" in send and "while" not in send   # one try, never again
    assert "O_NONBLOCK" in body and "std::call_once(g_live_once" in body
    # the stem is one helper, shared by the per-transmission hand-off (#986) and the live start
    assert body.count("sizeup_stem(stem, sizeof stem, ") == 2
    assert 'std::getenv("SIZEUP_TR_LIVE")' in body and "SIZEUP_TR_LIVE" not in re.sub(r"(?m)^\+.*$", "", patch)


def test_the_readme_documents_the_format():
    doc = (ROOT / "deploy" / "trunk-recorder" / "README.md").read_text()
    live = doc[doc.index("**Live tap (#1036).**"):doc.index("## Who is talking")]
    for want in ('"sizeup": {"live": "on"}', "`SIZEUP_TR_LIVE=<run dir>`", "`<run dir>/live_want.json`",
                 '`{"until": <epoch s>, "tgs": {"<system short_name>": [tg, ...]}}`', "`<run dir>/live.sock`",
                 "magic `SZLV`", "| 24-31 | `start_time_ms`, i64", "n, u16: at most 2000", "`2` ignored",
                 "`3` dropped", "sizeup/radio/trlive.py", "sizeup live: last hour: "):
        assert want in live, want
