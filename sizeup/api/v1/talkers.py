"""Who is talking, on a phone's live listen (docs/mobile-api.md section 5.1): which of the station's talkers is the one
on a stream, and the words for them. No name is better than a wrong one.

The station says who is talking at the grant (P25) or when the radio's ID is decoded (analog), a second or more before
the sound of it arrives, so "the newest talker on the channel" may be the next transmission: a talker is matched to a
stream by channel (a talkgroup with its system) and by time. Times are the station's clock on both."""
from __future__ import annotations

from bisect import bisect_right

from sizeup.cad.radios import fm_system
from sizeup.cloud.statusshape import talker_channel
from sizeup.sourcekeys import COUNTY

from .serialize import UNIDENTIFIED, radio_row

BEFORE_S = 1.5        # P25: a transmission's talker is known at most this long before its stream's first sound
AFTER_S = 0.5         # ... and this long after it at the latest, unless the stream goes on:
PAST_S = 2.0          # a later talker is this stream's only once it has sent this much air time past them
FM_EARLY_S = 0.2
FM_END_S = 0.5        # (an analog ID sent as the key is let go)


def _time(e: dict) -> float:
    t = e.get("talk_since")
    return float(t) if isinstance(t, (int, float)) else 0.0


def pick(heard: list[dict], channel: str, start: float, until: float, ended: bool, streams: list) -> dict | None:
    """The talker to name on the stream that began at `start` on `channel` and has sent sound up to `until`: an entry of
    `heard`, that channel's (radio_id "" when that one can't be named), else None. streams: (start, until) of the other
    streams there."""
    mine = [e for e in heard if _time(e)]
    if channel.startswith("fm:"):                                     # several key-ups in one stream: the newest
        last = until + (FM_END_S if ended else 0.0)
        return max((e for e in mine if start - FM_EARLY_S <= _time(e) <= last), key=_time, default=None)
    named = [e for e in mine if e.get("radio_id")]
    calls = {str(e.get("key")).rsplit(":", 1)[0] for e in named}
    # (a call just opened says nobody yet; its talker's own entry replaces that)
    mine = named + [e for e in mine if not e.get("radio_id") and str(e.get("key")).rsplit(":", 1)[0] not in calls
                    and not any(abs(_time(e) - _time(n)) < 0.3 for n in named)]

    def ours(t: float) -> bool:
        return not any(abs(s - t) < abs(start - t) or (s < start and u >= t + PAST_S) for s, u in streams)
    mine = [e for e in mine if _time(e) >= start - BEFORE_S and ours(_time(e))]
    later = [e for e in mine if _time(e) > start + AFTER_S and until >= _time(e) + PAST_S]
    if later:
        return max(later, key=_time)
    return min((e for e in mine if _time(e) <= start + AFTER_S), key=lambda e: abs(_time(e) - start), default=None)


def mark(times: tuple, channel: str, until: float) -> int:
    """How many of a channel's talker times (sorted) a stream's sound has got to: pick() answers the same while this,
    the talkers and the stream's end stay as they are."""
    return bisect_right(times, until if channel.startswith("fm:") else until - PAST_S)


def words(radios, system: str, radio_id: str, alias: str = "", rig: str = "") -> str:
    """The unit as the radio rows name it (serialize.radio_row), "" when nothing does: never a bare radio ID. system:
    the radio registry's (radios.row_system of a row; live_system of a talker)."""
    try:
        said = radios.shown_talker(system, radio_id, alias, rig)
        got = radio_row({"talker": said, "rig": rig, "radio_id": radio_id})["unit"].strip()
    except Exception:  # noqa: BLE001 - the radio goes on
        return ""
    return "" if UNIDENTIFIED in got or got.lower().startswith("unknown ") else got


def of_talker(radios, channel: str, e: dict) -> str:
    """words() for a talker on the air, its rig as the registry has it now (a row gets it when it is recorded)."""
    rid, alias, parts = str(e.get("radio_id") or ""), str(e.get("alias") or ""), channel.split(":")
    system = "fm" if parts[0] == "fm" else "p25" if parts[1] == COUNTY else parts[1]
    try:
        reg = fm_system(rid) if system == "fm" else system
        rig = (radios.resolve(reg, rid, alias) or {}).get("unit", "") if system in ("p25", "fm") else ""
    except Exception:  # noqa: BLE001
        return ""
    return words(radios, system, rid, alias, rig)
