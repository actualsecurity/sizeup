"""The radio modules log an exception's type and status, code or errno, never its text (#930; the pattern of #1200).

An exception's text can quote what it was working on (a path, a talkgroup row, the hub's answer, a line of a
decoder's output), and the station's journal goes to CloudWatch. sizeup/logerr.py kind() (imported as errkind) says
what a log line may carry; adsbd.py, aisd.py, trunkrecd.py and trlive.py run with the system python3 alone
(tests/test_system_python.py), so each has its own copy, held to the same answers here.

Static: tests/log_sentinel.py exception_text_in_logs over every radio module this covers. Dynamic: the helpers that
are handed the exception object (the checker sees only the call) are run with a marker in the exception's text, and
it must be in nothing they log. Invented words only."""

import threading
import types
from pathlib import Path
from urllib.error import HTTPError

import pytest

from sizeup.logerr import kind
from tests.log_sentinel import exception_text_in_logs

MARK = "Quillfeather"            # an invented word, nowhere in sizeup: in a log line it is a leak
ROOT = Path(__file__).resolve().parent.parent
RADIO = ("adsbd", "aisd", "am", "fm", "liveab", "liveaudio", "livep25", "p25", "probes", "quality", "readerguard",
         "reception", "recorder", "systems", "tap", "trlive", "trunkrecd", "usbreset")
STANDALONE = ("adsbd", "aisd", "trunkrecd", "trlive")


def test_no_log_call_in_the_radio_modules_carries_an_exceptions_text():
    files = [ROOT / "sizeup" / "radio" / f"{m}.py" for m in RADIO]
    assert all(f.is_file() for f in files)
    assert exception_text_in_logs(files) == []


def _boom(e: BaseException) -> BaseException:
    try:
        raise e
    except BaseException as x:  # noqa: BLE001 - a raised one: its traceback is what the helpers log
        return x


def _cases() -> list[BaseException]:
    aws = ValueError(MARK)
    aws.code = "AccessDeniedException"
    prose = ValueError(MARK)
    prose.code = f"{MARK} Road is on fire"
    return [ValueError(f"{MARK} Road"), OSError(5, MARK), OSError(2, MARK, f"/tmp/{MARK}"), KeyError(MARK),
            HTTPError("http://x", 503, MARK, {}, None), aws, prose, RuntimeError(), None]


@pytest.mark.parametrize("name", STANDALONE)
def test_the_standalone_copies_answer_as_logerr_does(name):
    import importlib
    mod = importlib.import_module(f"sizeup.radio.{name}")
    for e in _cases():
        assert mod.errkind(e) == kind(e), (name, e)
        assert MARK not in mod.errkind(e)


@pytest.mark.parametrize("name", ("adsbd", "aisd"))
def test_a_line_that_raised_is_logged_with_its_type_and_where_never_its_text(name):
    import importlib
    mod = importlib.import_module(f"sizeup.radio.{name}")
    said: list[str] = []
    owner = types.SimpleNamespace()
    mod.line_failed(owner, _boom(ValueError(f"cannot read {MARK} Road")), said.append, 0.0)
    mod.line_failed(owner, _boom(ValueError(f"cannot read {MARK} Road")), said.append, mod.LINE_ERROR_LOG_S + 1)
    assert len(said) == 2 and owner.line_errors == 2
    assert "Traceback" in said[0] and "ValueError" in said[0] and "ValueError" in said[1]
    assert not any(MARK in x for x in said)


def test_a_readers_processing_errors_say_the_type_and_where_never_the_text():
    from sizeup.radio import readerguard
    said: list[str] = []
    g = readerguard.ReaderErrors("X reader", said.append, clock=lambda: 0.0)
    for _ in range(readerguard.FAULT_N):
        g.hit(_boom(IndexError(f"{MARK} out of range")))
    assert said and "Traceback" in said[0] and "IndexError (" in g.last
    assert not any(MARK in x for x in said) and MARK not in str(g.status())


def test_the_live_lanes_errors_say_the_type_never_the_text():
    from sizeup.radio.liveaudio import LiveAudio
    from sizeup.radio.livep25 import LiveP25
    from sizeup.radio.tap import LiveTap
    said: list[str] = []
    e = _boom(RuntimeError(f"{MARK} Road"))
    LiveAudio._failed(types.SimpleNamespace(_errors=0, log=said.append), e)
    LiveP25._failed(types.SimpleNamespace(counts={"errors": 0}, log=said.append), e)
    LiveTap.failed(types.SimpleNamespace(_errors=0, log=said.append), e)
    assert len(said) == 3 and all("RuntimeError" in x for x in said)
    assert not any(MARK in x for x in said)


def test_a_failing_processing_step_on_an_fm_receiver_logs_no_text():
    from sizeup.radio.fm import Channel, NfmReceiver
    said: list[str] = []
    r = NfmReceiver("rtl_fm", "", None, Channel(453.0375, "FG1"), lambda ch, seg: None, on_event=said.append)
    r.errors.log = said.append
    r._processing_failed(_boom(RuntimeError(f"{MARK} Road")))
    assert any("RuntimeError" in x for x in said) and not any(MARK in x for x in said)
    assert MARK not in str(r.errors.status())


def test_the_station_load_line_says_the_type_and_where():
    from sizeup.radio import trunkrecd
    said: list[str] = []
    ll = trunkrecd.LoadLine.__new__(trunkrecd.LoadLine)
    ll.err_at, ll.log = None, said.append
    ll._fail(_boom(ValueError(f"{MARK} Road")), 0.0)
    assert len(said) == 1 and said[0].startswith("station load: Error: ValueError (at ") and MARK not in said[0]


def test_the_hub_link_says_the_type_and_a_refusals_reason_never_the_hubs_text():
    from sizeup.cloud.client import REFUSED_HINT, HubError
    from sizeup.cloud.station import StationLink
    said: list[str] = []
    link = StationLink.__new__(StationLink)
    link._lock, link.log, link.error_since, link.last_error = threading.Lock(), said.append, None, ""
    try:
        raise HubError(f"can't reach the hub: {MARK}") from OSError(5, MARK)
    except HubError as e:
        link._fail(e)
    link.error_since = None
    link._fail(HubError(f"hub refused this station (token_revoked): {MARK}", 401, reason="token_revoked"))
    assert said == ["hub link: Error: HubError (Error: OSError errno 5)",
                    f"hub link: Error: HubError 401: hub refused this station (token_revoked) · {REFUSED_HINT['token_revoked']}"]


def test_a_refusal_with_a_reason_we_do_not_know_logs_none_of_the_hubs_words():
    from sizeup.cloud.client import HubError
    from sizeup.cloud.station import StationLink
    said: list[str] = []
    link = StationLink.__new__(StationLink)
    link._lock, link.log, link.error_since, link.last_error = threading.Lock(), said.append, None, ""
    link._fail(HubError(f"hub refused this station ({MARK}): {MARK}", 401, reason=MARK))
    assert said == ["hub link: Error: HubError 401: hub refused this station (refused)"]


def test_a_talkgroup_file_we_cannot_use_says_our_reason_and_another_error_only_its_kind():
    from sizeup.radio.systems import SystemError_, own_reason
    assert own_reason(SystemError_("talkgroups.csv: a row without a Decimal talkgroup")) == \
        "talkgroups.csv: a row without a Decimal talkgroup"                  # our own words about the file: kept
    assert own_reason(ValueError(f"{MARK} Road")) == "Error: ValueError"
    assert own_reason(OSError(5, MARK)) == "Error: OSError errno 5"
