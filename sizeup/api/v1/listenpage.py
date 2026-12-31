"""The page going out now, on a listen that picked its paging channel (docs/mobile-api.md section 5.1): the departments
the console's live strip shows (web/static/radio.js pagingChip), in its words. Read from memory; nothing is written."""
from __future__ import annotations

import re

SERVICES = ("Fire", "EMS", "Police", "Other")


def _short(name: str) -> str:
    """radio.js shortName: a name's several places shortened to the first and "+N"."""
    parts = name.split(" · ")
    at = next((i for i, p in enumerate(parts) if i and re.sub(r" \((heard|est\.)\)$", "", p) in SERVICES), -1)
    return " · ".join([f"{parts[0]} +{at - 1}", *parts[at:]]) if at > 1 else name


def word(pair: dict) -> str:
    """radio.js pairWord: the pair's name, "(heard)" left out; one nobody's code matches is its tones, never a guess."""
    name = " / ".join(_short(re.sub(r" \(heard\)$", "", str(n))) for n in pair.get("names") or [])
    return name or "unknown " + "/".join(f"{float(x):.1f}" for x in (pair.get("a"), pair.get("b")) if x)


def _departments(pairs: list) -> list[dict]:
    """In the order heard, each name once."""
    out: dict[str, bool] = {}
    for pair in pairs:
        if isinstance(pair, dict):
            name = word(pair)
            out[name] = out.get(name, False) or bool(pair.get("ours"))
    return [{"name": n, "ours": ours} for n, ours in out.items()]


class Pages:
    """What one listen has been told of the pages going out."""

    def __init__(self):
        # id -> (the station's channel, the line last sent, the pairs it was made from)
        self.told: dict[str, tuple[str, dict, list]] = {}

    def channels(self, pages: list) -> set:
        """The station's channels these pages, and the ones told and not yet closed, are on."""
        return {f"fm:{p.get('channel')}" for p in pages} | {t[0] for t in self.told.values()}

    def due(self, pages: list, channels: dict) -> list:
        """[(channel or None, line)] to send now. channels: the station's channel -> {key, ...}, those that may be heard.
        A page is told when it starts, when its departments change and once at its end. One whose channel the listen may
        no longer hear, or that is gone without an end, is closed with a line that names nothing."""
        out, seen = [], set()
        for page in pages:
            channel, ident = f"fm:{page.get('channel')}", page.get("key")
            if channel not in channels or not isinstance(ident, str):
                continue
            pairs, ended = page.get("pairs") or [], bool(page.get("ended"))
            had = self.told.get(ident)
            if had is not None and had[2] == pairs and had[1]["ended"] == ended:     # nearly every turn: nothing to make
                seen.add(ident)
                continue
            departments = _departments(pairs)
            if not departments:
                continue
            seen.add(ident)
            if had is None and ended:                        # over before this listen knew of it
                continue
            line = {"type": "page", "id": ident, "channel": channels[channel]["key"], "departments": departments,
                    "ours": any(d["ours"] for d in departments), "ended": ended}
            self.told[ident] = (channel, line, pairs)
            if had is None or had[1] != line:
                out.append((channel, line))
        for ident in [i for i in self.told if i not in seen]:
            channel, line, _ = self.told.pop(ident)
            if line["ended"]:
                continue
            if channel not in channels:
                channel, line = None, {**line, "departments": [], "ours": False}
            out.append((channel, {**line, "ended": True}))
        return out
