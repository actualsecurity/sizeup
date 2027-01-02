"""The hub asks two engines about one of our pages and keeps the better reading (sizeup/pagepick.py).

The first text goes as it always did (the channel's engine: a GPU worker, Amazon Transcribe, the station's whisper)
and is shown as fast as before. The second is asked beside it and never waited for:
    first from a whisper (GPU or station)  -> Amazon Transcribe, on a stream of its own, within the monthly limit
                                              (never its reserve)
    first from Amazon Transcribe           -> a GPU worker when one can start it; else the station's whisper, asked
                                              once AWS's text is in (never both at once on the station)
When both are in, the choice goes through the re-read path (App._retext): a queued, untouched card may be corrected
or join the county's call; an accepted or edited card's address is never changed; nothing alerts twice. Settings >
Radios: "2nd reading" on the paging channel (on unless off). The page keeps both readings (page.second, saved with
it: a restart between the two asks again); stt_runs keeps them too (role "second", its score the outcome)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from sizeup import pagepick, stt_quality, sttmodels, sttpool
from sizeup.app import App, AwsJob
from sizeup.cad import runcards
from sizeup.stt import LIVE, judge

SECOND_MAX_S = 10 * 60.0     # a reading this long after the page aired changes nothing (and is not asked again)
LANE = "second"              # the AWS stream the second readings go in
JOB_TAIL = "~2nd"            # a GPU worker's job for one: "<page id>~2nd"


class SecondReading:
    """Mixin of HubApp. Everything here is extra: an error is logged and the page goes on with its one reading."""

    def _second_init(self) -> None:
        self._second_lock = threading.RLock()
        # (#1585) the pages whose second reading this process asked for and has not settled, and those being settled
        # now. In memory only: after a restart or a takeover nothing is waited for
        self._second_asked: dict[str, object] = {}
        self._second_applying: set[str] = set()

    def second_owed(self, source_ref: str) -> bool:
        """This page card's ("monitor:<incident>") second reading is on its way, or being put on the card now. No
        lock taken (the phones' look holds the CAD's); any doubt is False."""
        try:
            mid = str(source_ref or "").removeprefix("monitor:")
            inc = next((i for i in list(self.store.incidents) if str(i.id) == mid), None)
            return inc is not None and any(self._second_coming(pid) for pid in list(inc.pages))
        except Exception as e:  # noqa: BLE001 - nothing is waited for
            self.hub.log(f"second reading: owed: {type(e).__name__}")
            return False

    def _second_coming(self, pid: str) -> bool:
        page = self._second_asked.get(pid)
        if page is None:
            return False
        if pid in self._second_applying:
            return True
        st = page.second
        if st["done"]:
            return False
        if st["second"] is not None:
            return True
        want = st.get("want", "")
        if want == "station":            # asked once AWS's own text is in, and only of a station that is here
            return bool(st.get("asked")) or (self.hub.connected() and stt_quality.engine_of(
                str(getattr(page, "model", "") or "")) == "aws")
        return want in ("gpu", "aws")

    # -- asking -----------------------------------------------------------------------------------------------

    def _second_depts(self, page) -> tuple[list[str], str]:
        """(the departments whose tones this page's message answers, the tones-only page before it) as
        _transcribed_one reads them, nothing consumed."""
        depts = page.message_departments
        if page.kind == "voice" and not page.carrier:
            prev = self._last_tones_only
            from sizeup.app import SPLIT_PAGE_S
            if prev and prev.label == page.label and page.start - prev.end < SPLIT_PAGE_S:
                return prev.message_departments, prev.id
        return depts, ""

    def _second_ask(self, page) -> None:
        """A page just in, its first reading on its way: ask the other engine when the page is ours."""
        try:
            pref = self.channel_pref(page.label)
            if (not pref.get("second", True) or not pref.get("transcribe", True) or pref.get("engine") == "both"
                    or not self._may_write_audio()):
                return
            depts, half = self._second_depts(page)
            if not self.store.is_ours(depts) or self._second_old(page):
                return
            st = {"depts": list(depts), "tones_half": half, "first": None, "second": None, "done": False}
            page.second = st
            self._second_send(page, st)
            if st.get("want"):
                for old in [k for k, p in list(self._second_asked.items()) if self._second_old(p)]:
                    self._second_asked.pop(old, None)
                self._second_asked[page.id] = page
            self._save_page(page)
            self._second_first(page)                    # (the first may be in already; a no-op while it isn't)
        except Exception as e:  # noqa: BLE001 - one reading then
            self.hub.log(f"second reading {page.id}: {type(e).__name__}")

    def _second_old(self, page) -> bool:
        """Aired too long ago (a station's backlog after an outage) for a second reading to change anything."""
        end = self._hub_time(page.end)
        return end is not None and time.time() - end > SECOND_MAX_S

    def _second_send(self, page, st: dict) -> None:
        """To the engine that hasn't the first: who has it now decides which."""
        pid, key = page.id, page.label
        on_gpu = self.sttpool.has(pid)
        on_aws = not on_gpu and pid in self._aws_since and pid not in self._aws_asked
        first = (st.get("first") or {}).get("engine", "")
        if first:
            on_aws = first == "aws"
        pcm = self._second_pcm(page)
        if pcm is None:
            return
        if not on_aws:
            seconds = len(pcm) / 8000.0
            if self.aws is None or not self.aws.available()[0] or not self.aws.budget_ok(seconds)[0]:
                return                                  # (the monthly limit, the breaker: one reading)
            st["want"] = "aws"
            self.aws.submit(key, AwsJob("page", pid, key, second=True), pcm, lane=LANE)
            return
        cls, avoid = LIVE, self._guard_avoid()              # (never ahead of another page's first reading)
        from sizeup import sttroute
        if self.sttpool.norm_place(len(pcm) / 8000.0, avoid, sttroute.NORM_GPU_BUDGET_S)[0]:
            prompt, vocab_v = self._pool_prompt_v(page)
            job = sttpool.Job(pid + JOB_TAIL, cls, key, "page", len(pcm) / 8000.0, audio_wait=True,
                              audio=self._pool_audio_of(pid, page, pcm), on_done=self._second_pool_done,
                              on_fallback=self._second_pool_fell, prompt=prompt, forced=True, gpu_only=True,
                              norm=True, avoid=frozenset(avoid), clip_end=self._hub_time(page.end),
                              extra={"clip": pid, "vocab_v": vocab_v,
                                     "claim_wait": sttroute.NORM_GPU_BUDGET_S})
            self._pool_models(job, page, key)
            if self.sttpool.submit(job):
                st["want"] = "gpu"
                return
        st["want"] = "station"                          # (asked once AWS's own text is in: _second_first)

    def _second_pcm(self, page):
        from sizeup.transcribe import wav_pcm
        wav = self.audio.get(page.id)
        return wav_pcm(wav, getattr(page, "voice_offset_s", 0.0)) if wav else None

    def _second_station(self, pid: str) -> None:
        """The station's whisper for the second reading (its answer comes as "alt_text"), off the caller's thread."""
        page = self._second_page_of(pid)
        if page is None or not self.hub.connected():
            return
        page.second["asked"] = True                     # (only then is an "alt_text" its answer)

        def ask() -> None:
            try:
                self._station_rerun([pid], True)
            except ValueError as e:
                self.hub.log(f"second reading {pid}: {str(e)[:120]}")
        threading.Thread(target=ask, name="second-reading-station", daemon=True).start()

    # -- the answers ------------------------------------------------------------------------------------------

    def _second_page_of(self, pid: str):
        with self._lock:
            page = next((p for p in self.pages if p.id == pid), None)
        return page if page is not None and getattr(page, "second", None) else None

    def _second_got(self, pid: str, text: str, conf, engine: str, model: str, vocab_v: str = "") -> None:
        """The second engine's words."""
        try:
            page = self._second_page_of(pid)
            if page is None:
                return
            text, status = (text, "done") if text else ("", "no_speech")
            if text and stt_quality.assess(text, App._clip_seconds(page), model=model):
                status = stt_quality.UNCLEAR
            with self._second_lock:
                st = page.second
                if st["done"] or st["second"] is not None:
                    return
                st["second"] = {"text": text if status == "done" else "", "status": status, "engine": engine,
                                "model": model, "conf": conf, "vocab_v": vocab_v, "heard": text}
            self._save_page(page)
            if st["first"] is None and page.status == "error":       # the first never came: today it stays empty
                self._second_first(page)
                return
            if not self._second_settle(page):
                if st["first"] is None:                            # kept until the first is in
                    return
                self._second_run(page, "")
        except Exception as e:  # noqa: BLE001 - one reading then
            self.hub.log(f"second reading {pid}: {type(e).__name__}")

    def _second_first(self, page) -> None:
        """The page's first reading is on it (HubApp._transcribed, after everything it set off)."""
        try:
            st = getattr(page, "second", None)
            if not st or st["done"] or page.status not in ("done", "no_speech", stt_quality.UNCLEAR, "error"):
                return
            engine = stt_quality.engine_of(str(getattr(page, "model", "") or ""))
            with self._second_lock:
                if st["first"] is not None:
                    return
                st["first"] = {"text": page.raw if page.status == "done" else "", "status": page.status,
                               "engine": engine, "model": str(getattr(page, "model", "") or "")}
            self._save_page(page)
            if st["second"] is not None:
                if not self._second_settle(page):
                    self._second_run(page, "")
            elif st.get("want") == "station" and engine == "aws" and page.status != "error":
                self._second_station(page.id)
        except Exception as e:  # noqa: BLE001 - one reading then
            self.hub.log(f"second reading {page.id}: {type(e).__name__}")

    def _second_pool_done(self, job: sttpool.Job, res: dict) -> None:
        raw = str(res.get("text") or "")
        ctx = str(res.get("context") or "") or ("prompt" if job.prompt else "none")
        vocab_v = str(job.extra.get("vocab_v") or "")
        if ctx == "list":
            vocab_v = str(job.extra.get("list_vocab_v") or "")
        elif ctx == "none":
            vocab_v = ""                                # (no prompt reached it: no term list in it, #1730)
        sent = job.prompt if ctx == "prompt" else ", ".join(job.context) if ctx == "list" else ""
        text, _ = judge(raw, job.seconds, prompt=sent, vocab_v=(vocab_v or "list") if ctx == "list" and sent
                        else vocab_v if ctx == "prompt" else "")
        if ctx == "list" and sttmodels.context_echo(raw, job.context, job.seconds):
            text = ""                                   # (its context list read back)
        self._second_got(job.extra["clip"], text, None, "gpu-worker",
                         sttpool.model_label(str(res.get("model") or ""), job.worker, "gpu"), vocab_v)
        self.sync()

    def _second_pool_fell(self, job: sttpool.Job, why: str) -> None:
        """The GPU didn't: one reading (the station is asked when AWS's text is in, or now that it is)."""
        pid = job.extra["clip"]
        self.hub.log(f"second reading {pid}: the GPU didn't ({why[:80]}): the station")
        page = self._second_page_of(pid)
        if page is None or page.second["done"]:
            return
        page.second["want"] = "station"
        first = page.second["first"]
        if first is not None and first["engine"] == "aws":
            self._second_station(pid)
        elif page.status == stt_quality.UNCLEAR:        # (its re-ask was held for this reading: ask now)
            self._unclear(page, page.label)

    def _second_station_text(self, pid: str, text: str, model: str) -> bool:
        """An "alt_text" event: True when it is the second reading asked of the station (never the row's alt)."""
        page = self._second_page_of(pid)
        if page is None or page.second.get("want") != "station" or not page.second.get("asked") \
                or page.second["done"] or page.second["second"] is not None:
            return False
        self._second_got(pid, text, None, "station-whisper", model)
        return True

    def _second_aws_failed(self, pid: str, why: str) -> None:
        """AWS didn't give the second reading: one reading (an unclear first is asked again as any is)."""
        self.hub.log(f"second reading {pid}: AWS didn't ({why[:80]})")
        page = self._second_page_of(pid)
        if page is None or page.second["done"]:
            return
        page.second["want"] = ""
        if page.status == stt_quality.UNCLEAR:
            self._unclear(page, page.label)

    def _second_owed(self, item) -> bool:
        """An unclear first reading whose other one is on its way: not asked again beside it."""
        st = getattr(item, "second", None)
        if not st or st.get("done") or st.get("second") is not None:
            return False
        want = st.get("want", "")
        engine = stt_quality.engine_of(str(getattr(item, "model", "") or ""))
        return want == "gpu" or (want == "aws" and engine != "aws") or (want == "station" and engine == "aws")

    def _second_late_first(self, pid: str, text: str, model: str, status: str, conf) -> bool:
        """The first reading's words after it was given up on and the second one is the page's text: kept as a run
        only. Applying them would overwrite the choice, and could queue a second card."""
        page = self._second_page_of(pid)
        st = page.second if page is not None else None
        if not st or not st["done"] or st.get("pick") != pagepick.USED or (st.get("first") or {}).get("status") != "error" \
                or st.get("late_seen") or pid in self._rerun_ids:
            return False
        st["late_seen"] = True                              # (once: what comes later is a person's re-run)
        self._save_page(page)
        self._stt_ran(pid, stt_quality.engine_of(model), model, text, status, conf, item=page, role="late")
        return True

    # -- the choice -------------------------------------------------------------------------------------------

    def _second_reading_of(self, page, st: dict, one: dict) -> tuple[pagepick.Reading, object]:
        usable = one["status"] == "done" and bool(one["text"])
        d = self._dispatch(one["text"]) if usable else None
        r = pagepick.Reading(one["engine"], usable)
        if d is None:
            return r, None
        r.location = d.location or ""
        r.typed = d.incident_type != "Unknown"
        if d.location:
            try:
                r.geo = self.store._geocode(d, list(st["depts"]))
                agrees = self._second_county(page, st, d, r.geo)
                r.county, r.county_open = bool(agrees), agrees == "open"
            except Exception as e:  # noqa: BLE001 - no proof for this reading then
                self.hub.log(f"second reading {page.id}: evidence: {type(e).__name__}")
        return r, d

    def _second_county(self, page, st: dict, d, geo) -> str:
        cad = self.cad
        towns = cad._page_towns(SimpleNamespace(tone_departments=st["depts"], departments=st["depts"]))
        sure = bool(geo and geo.get("label")) and geo.get("confirmed", True) is not False
        heard = (d.location or "").title()
        address = geo.get("label") if sure and geo.get("kind") in ("address", "intersection", "landmark", "street") \
            else heard
        typ = runcards.from_page(d.incident_type, d.category, d.text)[0]
        data = {"f": {"type": typ}, "towns": list(towns), "lines": [f"60 Control page: {d.text}"]}
        return cad.sources.page_agrees(page.start, address, list(d.units or []), typ, data)

    def _second_settle(self, page) -> bool:
        """Both readings in: choose, and apply. False: not both yet, or nothing to compare (the same engine twice,
        too late, changed meanwhile). True: settled, here or already (another thread's)."""
        with self._second_lock:
            st = page.second
            first, second = st["first"], st["second"]
            if st["done"]:
                return True
            if first is None or second is None:
                return False
            self._second_applying.add(page.id)          # (before "done": second_owed never sees a gap)
            st["done"] = True
        try:
            settled = self._second_choose(page, st, first, second)
            if self.cad.tests.has(page.id):          # a test notice, and the other engine heard something else (#1682)
                self._page_test_reread(page.id, self._dispatch(page.raw))
            return settled
        finally:
            self._second_applying.discard(page.id)
            self._second_asked.pop(page.id, None)

    def _second_choose(self, page, st: dict, first: dict, second: dict) -> bool:
        if (first["engine"] == second["engine"] and first["status"] != "error") or self._second_old(page) \
                or (page.status == "done" and page.raw != first["text"]):     # (read again by someone since)
            self._save_page(page)
            return False
        a, _ = self._second_reading_of(page, st, first)
        b, d = self._second_reading_of(page, st, second)
        ch = pagepick.choose(a, b)
        st.update(pick=ch.outcome, why=ch.why)
        self._save_page(page)
        card = self._second_card(page)
        route = self._second_route(page.id)
        if ch.second:
            self._second_apply(page, st, ch, d, card, had=a.usable)
        self._second_also_heard(page, st, a, b, ch)
        self._second_route_write(page.id, route if not ch.second else self._second_route(page.id) or route, ch.why)
        self._second_run(page, ch.outcome)
        self.hub.log(f"second reading {page.id}: {ch.outcome} ({first['engine']} then {second['engine']})")
        self.sync()
        return True

    def _second_also_heard(self, page, st: dict, a, b, ch) -> None:
        """The reading the card does not show never vanishes when it named another place with a number and street:
        "Also heard" on the card (Cad.page_other_address decides which cards take it). Not when an open county call
        decided between them."""
        won, lost = (b, a) if ch.second else (a, b)
        if not (a.usable and b.usable) or (won.county_open and not lost.county) or not pagepick.another_place(a, b):
            return
        card = self._second_card(page)
        if card is None:
            return
        towns = self.cad._page_towns(SimpleNamespace(tone_departments=st["depts"], departments=st["depts"]))
        for r in (a, b):
            if r.heard < 2:
                continue
            if r.real:
                g = r.geo
                alt = {"label": g["label"], "lat": g.get("lat"), "lon": g.get("lon"), "town": g.get("town", ""),
                       "confidence": g.get("confidence", 0), "why": "the other reading"}
            else:                                      # not on the map: its words only, never a point
                alt = {"label": self.cad._page_address(r.location.title(), {}, towns), "lat": None, "lon": None,
                       "town": "", "why": "the other reading"}
            self.cad.page_other_address(card, alt, r.location)
            card = self._second_card(page) or card

    def _second_card(self, page) -> dict | None:
        inc = next((i for i in list(self.store.incidents) if page.id in i.pages), None)
        try:
            return self.cad.page_card(inc.id if inc else "", [page.id])
        except Exception as e:  # noqa: BLE001
            self.hub.log(f"second reading {page.id}: card: {type(e).__name__}")
            return None

    def _second_apply(self, page, st: dict, ch: pagepick.Choice, d, card: dict | None, had: bool) -> None:
        """The second reading becomes the page's text. had: the first said something (its hooks ran: these words are
        quiet). A fixed card keeps its location; a page whose first words made no incident makes it now."""
        one = st["second"]
        movable = card is None or not self.cad.page_card_fixed(card)
        known = any(page.id in i.pages for i in list(self.store.incidents))
        page.flagged = False  # type: ignore[attr-defined]   (given up on before: this is its text now)
        self._retext(page.id, one["text"], "done", one.get("conf"), one["model"], why="second reading", quiet=had,
                     vocab_v=one.get("vocab_v") or "", reread_page=movable and known, picked=ch.on)
        if not known and movable and card is None and d is not None and self._second_card(page) is None:
            with self._lock:
                half = next((p for p in self.pages if p.id == st.get("tones_half")), None)
            if self._last_tones_only is half:
                self._last_tones_only = None
            self._page_incident(page, list(st["depts"]), d, half)

    def _second_route(self, pid: str) -> str:
        try:
            r = self.cad.store.one("SELECT stt_route FROM radio_traffic WHERE id = ?", (pid,))
        except Exception:  # noqa: BLE001
            return ""
        return str((r or {}).get("stt_route") or "").split(SAID)[0]

    def _second_route_write(self, pid: str, base: str, why: str) -> None:
        """The transcript's hover: the way it went, then what the two readings came to."""
        self._stt_route_row(pid, base + SAID + why if base else "second reading: " + why)

    def _second_run(self, page, pick: str) -> None:
        """The second reading kept in stt_runs (role "second"; score: the outcome, "" when not compared)."""
        one = page.second.get("second") or {}
        if not self._may_write_audio():
            return
        self.stt_runs.add(page.id, one.get("engine", ""), text=one.get("heard", ""), status=one.get("status", ""),
                          model=one.get("model", ""), role="second", channel=page.label,
                          clip_end=self._hub_time(page.end), vocab_v=one.get("vocab_v") or "",
                          score={"pick": pick} if pick else None)

    def _second_recover(self) -> int:
        """After a restart: a page still owed its second reading is asked again. How many."""
        n = 0
        with self._lock:
            pages = [p for p in self.pages if getattr(p, "second", None) and not p.second.get("done")]
        for page in pages:
            st = page.second
            try:
                if self._second_old(page):
                    continue
                if st["first"] is None and page.status in ("done", "no_speech", stt_quality.UNCLEAR):
                    self._second_first(page)
                if st["second"] is not None:
                    self._second_settle(page)
                    continue
                self._second_send(page, st)
                if st.get("want") == "station" and st["first"] is not None and st["first"]["engine"] == "aws":
                    self._second_station(page.id)
                n += 1
            except Exception as e:  # noqa: BLE001
                self.hub.log(f"second reading {page.id}: {type(e).__name__}")
        return n


SAID = " · 2nd reading: "
