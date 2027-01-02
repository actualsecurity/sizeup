# trunk-recorder for Fire/EMS 15

Westchester County P25 Phase II (system A66 / WACN BEE00), South simulcast site. trunk-recorder writes one
WAV + JSON per call into `captures/p25/`, which sizeup ingests (`[p25] capture_dir`).

| File | What |
|---|---|
| `config.json` | The county system: one source, the control channels, `shortName` `westchester`. |
| `talkgroups.csv` | The county talkgroups (80), in trunk-recorder's format. Fire/EMS 15 is 307, 60 Control 301, Airport Incident 333. |
| `unit-event.sh` | The unit script: prints every voice grant for sizeup ([below](#who-is-talking-live-sizeups-talking-highlight)). |
| `systems/<name>/` | Another P25 system with its own trunk-recorder ([below](#more-systems-409)). `systems/mrrs/` is MTA MRRS. |

- `center` 477.19375 MHz at 2.4 MS/s covers the control-channel candidates 476.075 / 476.1125 /
  476.2125 / 476.2375 and the voice channels 478.1875 / 478.3125 (span 2.24 MHz, at the edge of one
  RTL-SDR). Bench check 2026-10-01 on the Mac's V4: 476.2375 +28 dB, 476.1125 +24 dB, 476.075
  +21 dB continuous carriers.
- `modulation: qpsk` = CQPSK/LSM for the simulcast site.
- `device`: `rtl=v4` in the file. sizeup never passes it as written: it runs trunk-recorder on a copy,
  `config.runtime.json`, whose source says `rtl=<index>`, the current index of the dongle that was given Fire/EMS 15
  in Settings > Radios (looked up by its exact serial right before each start).
- `recordUnknown: true`: trunk-recorder records every talkgroup. **sizeup decides what is kept**: each talkgroup has
  a Record switch (Settings > Radios; off = its calls are dropped on arrival). By default every talkgroup is recorded
  except encrypted ones, and the Main ones are `[p25] incident_talkgroups` (307 and 333 in the station's config).

## How it runs

| Where | Who runs trunk-recorder |
|---|---|
| The Linux station | `sizeup-trunk-recorder.service` (`sizeup/radio/trunkrecd.py`), on the dongle sizeup names. It keeps running through a restart or a Python-only update of sizeup. [deploy/station/README.md](../station/README.md#trunk-recorder-its-own-service). |
| A Mac or a bench | sizeup itself, as its child (`[p25] recorder` and `recorder_dir`), started and stopped with the dongle's job. |

On the station `install-linux.sh` copies `talkgroups.csv` and `unit-event.sh` to `/var/lib/sizeup/trunk-recorder/` and
makes `config.json` there from this one at every install and update (capture paths absolute, under
`/var/lib/sizeup/captures`). Change the files here, not there. A change to `config.json` or `talkgroups.csv` restarts
the trunk-recorder service at the next update; nothing else does.

By hand, from this directory (paths in `config.json` are relative to it), with your own build of trunk-recorder
5.2.0:

```sh
trunk-recorder --config=config.json
```

`rtl=v4` then means the dongle with serial `v4`: edit it to your dongle's serial or index. On a one-dongle bench,
stop sizeup's paging/fireground receivers first (they use the same dongle).

## One row per key-up (issue #62)

trunk-recorder keeps a talkgroup's back-to-back transmissions in one call WAV until `callTimeout`
(3 s) of quiet, but it ends a *transmission* on every P25 terminator (the TDU at PTT release), and
5.2.0's call JSON lists every transmission in order: one `srcList` entry (`src`, `time`, `pos`, `tag`,
...) and one `freqList` entry (`pos`, `len`, `error_count`, ...) each, at the same `pos` in the WAV.
`src` is `-1` when no radio ID was decoded for that transmission. sizeup (`sizeup/radio/p25.py`)
cuts the call at every entry: the same radio keying twice is two rows, a `-1` is its own row with
the talker unknown (named by the live grant that opened it, if there was one), and a transmission
that ran into the next talker's (no terminator decoded: trunk-recorder credits it all to the later
radio) is cut where the live grants say the next radio keyed. Each piece is its own clip
(`<call>-t0`, `-t1`, ...), transcript and comms row.

**The station's trunk-recorder is patched for that last case (#638).** In 5.2.0 a transmission ends only on a
terminator: Phase 1's TDU, or on Phase 2 (MRRS) `MAC_HANGTIME` (it leaves `MAC_END_PTT` alone). When the terminator
isn't decoded and the next radio keys up on the same voice channel, stock 5.2.0 goes on writing the same
transmission and the new radio's ID (from the voice channel's link control, or Phase 2's `MAC_PTT`) only replaces the
old one, so both talkers end up in one `srcList` entry credited to the later radio, and the live grants can't help
when the next radio keyed without one. `install-linux.sh` applies `deploy/station/trunk-recorder.patch` to `gr_blocks/transmission_sink.*`; what
it does is set per system, in that system's `config.json`:

```json
"sizeup": {"split": "log"}
```

| `split` | trunk-recorder |
|---|---|
| `off` | stock 5.2.0 |
| `log` (default) | stock, and it logs `sizeup split (log): would split: prev <id> -> new <id>, <n> samples into transmission` where it would cut, plus `ID flip` / `ID alias` where one key-up showed two IDs |
| `on` | ends the transmission where the new talker's ID came in: the call JSON lists each talker at its own `pos`, and it logs `Unit ID changed on Voice Channel, ext: <id>` (sizeup names that radio as talking at once) |

A new ID counts as a new talker only when the current talker's ID came from the voice channel (a grant alone
doesn't count: grant and voice IDs can differ), at least 1 s into its turn, and the new ID is heard again (or 1 s
passes) with no flip back to the current talker's ID. A flip back is one radio's two IDs (a roaming radio's home
and local IDs on Phase 2), never a cut. sizeup's supervisor passes the mode as `SIZEUP_TR_SPLIT` when it starts that
system's trunk-recorder, so a change takes effect at the next update that restarts it. CI tests the patch on the
real sink (`.github/scripts/tr_split_test.cc`) and switches between patched and stock builds.

Rollout (#638): `log` on every system for about a week. Then count, per system, the `would split` lines, the short
leading pieces (a cut under ~1.5 s into a transmission) and the `ID flip` / `ID alias` pairs. If they look like real
turns, MRRS goes `on` first, then the county. A bench's own unpatched build ignores the setting: such transmissions
stay merged unless a grant names the next radio.

Now: **MRRS and the county `on`** (`systems/mrrs/config.json`, `config.json`; the county went `on` at step C of #647). With `on` each talker of a call is its own
`srcList` entry, so sizeup makes one row per talker as it does for a key-up after a terminator: `<call id>-t<k>`,
its own clip, speech-to-text (PD Dispatch: the alert tier's class, the pre-alert lane), radio log row and pre-alert
hooks. Rolling back is `"split": "log"` in the same file. A change to a system's `config.json` (or `talkgroups.csv`)
alone restarts only that system's trunk-recorder (the county's is restarted only when its own files, `trunkrecd.py`,
its unit or a build change: `install-linux.sh` `tr_sig`), and only between calls: the supervisor waits while it
records one, 5 min at most (`trunkrecd.py` `OpenCalls`, `CONFIG_WAIT_S`), on top of the updater's own quiet moment.

Those lines are info level and name radios, so they stay in `trunk-recorder.log`; the station log (and CloudWatch)
gets their counts instead (#647), one line per system an hour and when trunk-recorder stops, counts only:
`p25 mrrs: split (log) last hour: 3 would split, 1 ID flips, 2 aliases, in 120 calls (2.5% of calls)` (the % is the
calls with at least one cut; with `on`, `N splits`). Settings > Radios shows the same counts since sizeup started in
the system's hover.

**The grant split (#819), sizeup's own.** A turn can still hold several talkers when the next radio's ID is never
decoded on the voice channel: the patch has nothing to cut at. The control channel still grants it, and
trunk-recorder logs `Unit ID externally set from GRANT: <id> ... doesn't match current: <id>` (a grant for the
talkgroup naming another radio while it records the call). sizeup cuts the turn there (`sizeup/radio/p25.py`
`plan_grant_cuts`) when the grant is at least 0.5 s into the current talker's turn and no voice-ID cut (a turn's
start, a `Unit ID changed on Voice Channel` or `would split` line) is within 1 s of it: at the quietest run of 0.15 s
or more from 1.5 s before the grant to 0.5 s after it, else 0.3 s before the grant. The new part is the granted
radio's, and its row has `cut: "grant"`. Grant updates repeating the current talker are ignored, grants for one radio
within 1 s are one, no part is shorter than 0.4 s, and nothing is cut within 1 s of the call's end. The unit script's
grants count only for a radio coming back (A, B, A: the GRANT line never names the call's first radio again), and a
GRANT line with `state: idle` or `samples: 0` (the sink's stale talker) is left out. It is set per system and read by
sizeup-station only, at its next start. What a change restarts: for another system (`systems/<name>/config.json`) the
supervisor's digest leaves out the two grant keys, so changing their values restarts no trunk-recorder, but adding or
removing them (rather than `"off"`) changes the digest and restarts that system's trunk-recorder once; for the county,
`install-linux.sh` `tr_sig` hashes its whole `config.json`, so any change to its grant keys restarts the whole
`sizeup-trunk-recorder` service (the county's and the other systems') at the update. The deploy that brought the grant
split (#821) restarted both: MRRS's trunk-recorder (the old supervisor hashed the rewritten file) and, with
`trunkrecd.py` changed, the whole service once.

```json
"sizeup": {"grant_split": "log", "grant_split_tune": {"before_s": 1.5, "after_s": 0.5, "latency_s": 0.3, "min_gap_s": 0.15}}
```

`off` (the default) does nothing. `log` (MRRS) only logs each cut it would make, with no radio ID, and with what tuning
needs: the gap's length, level and kind (digital silence, or a talker's pause), or the no-gap fallback, and the grant's
source (`p25 MRRS: grant split (log): PD Dispatch: would cut at 3.1 of 6.0 s, gap 0.25 s at -99 dBFS (silence), -0.4 s
from the grant (log line)`); it adds them to the hourly line (`..., in 120 calls (2.5% of calls), 3 grant cuts (log)`).
`on` makes each part its own row, like the patch's. `grant_split_tune` is optional (`before_s` up to 3 s). A call
written while sizeup was down (#747) gets its grants from `trunk-recorder.log`.

Known limit, to tune from the `log` data before `on`: when a terminator is missed, the idle time before the next radio
keys is not in the WAV, so its grant maps late in the audio by that pause. With a pause of 1.5 s or more the cut lands
1.2-2.2 s into the next talker, and past about 3.5 s it is missed. `before_s` (up to 3.0) widens the search back.

**Each transmission as it ends (#986).** Without it a transmission's row waits for its whole call: trunk-recorder writes
the call WAV and JSON only at the call's end (every later turn, plus `callTimeout`'s 3 s of quiet), so a first turn
waits for all the others. Measured on the hub (from air start, median / p90): county first turn 13.3 / 30.6 s, later
turns 26.4 / 52.6 s, MRRS 9.4 / 22.5 s. Yet the sink closes each transmission's own WAV when it ends (its header's
lengths written, `close_wav`; the call WAV is a new file ffmpeg makes from them, so nothing rewrites it). The patch
can hand that file on there and then, per system:

```json
"sizeup": {"per_tx": "log"}
```

| `per_tx` | trunk-recorder (`SIZEUP_TR_PERTX`) | sizeup |
|---|---|---|
| `off` (the default) | stock: nothing written | as before |
| `log` | `1`: each transmission's WAV hard-linked into `<captureDir>/sizeup-tx/<call>-t<k>.wav`, then `<call>-t<k>.json` beside it (tmp + rename) | notes each one and removes it; an hourly line says what it would gain (`p25 MRRS: per-tx (log) last hour: 40 transmissions in 12 calls; ready 0.21 s after the release (p90 0.30), 9.8 s before the call's file (p90 24.0)`) |
| `on` | the same | each one is its row at once: id `<call>-t<k>`, its radio ID, clip, speech-to-text, radio log row and pre-alert hooks, as the call's end would make it (#931's pending row comes with it). The call's JSON still comes at its end: a transmission taken already makes no second row, any other is made then under the same id |

`<call>` is the call file's own stem (talkgroup, the first transmission's start to the ms, frequency, TDMA slot, call
number: the default `filenameFormat`) and `k` the transmission's index in the call, which is its `srcList` index in the
call JSON (`minTransmissionDuration` 0: none is dropped). The JSON holds the system, talkgroup, call number, `k`, `src`,
the start and stop in ms, the sample count and rate, the error counts, the frequency and slot, and the call's
`emergency` / `encrypted` flags. A part that can't be linked or written is left to the call's end (an error line).

What sizeup leaves to the call's end, as before: an emergency call (its alarm, window and evidence come from the whole
call), an encrypted one, a talkgroup whose Record switch is off (or tier doesn't record), and another system's call
while a reception test could claim it. A part is never cut: `apply_grants` only names one with no radio ID from the
live grant that opened it, and the grant split (#819) still plans and counts its cuts on the whole call but cuts nothing
that was taken as a part. So a system should go `per_tx: on` only after its `split` is `on` (with `log`, two talkers share one transmission when a
terminator is missed): MRRS went first, the county's `split` is `on` too now. A part
written after its call's JSON was taken is dropped; at a restart of sizeup the parts on disk are removed (their calls'
JSON brings them in).

What `on` does the way the call's end does:

- A key-up under 0.3 s with no radio ID and nothing said is never a row of its own (the call's end merges it into a
  neighbour): it is held and joined to the next part (one clip from its start, named and numbered as that one); the
  call's last one is dropped.
- Times: a part starts at its sidecar's `start_time_ms` (a joined key-up's: the next part's real stop, less the clip's
  length, as the call's end places a merged piece). At the call's end, a turn whose part was seen starts there
  too (not at `srcList`'s whole second), so a call's rows share one time basis. A call none of whose parts were seen
  is placed as before.
- Turns: a part's turn is its `k`, so is a row made at the call's end for a transmission not taken as a part. A
  transmission cut in two (the grant split) makes `<call>-t<k>` and `<call>-t<k>c1`, both turn `k`: the radio log's
  "answering" and dispatcher links look at a call's rows in air order (turn, then start) by id, never by turn alone.
- Parts are taken in air order (start, then `k`; never `t10` before `t2`), across calls too.

Restarts and crashes: the ingest keeps a journal beside its mark (`p25_ingest_mark.parts.json`, MRRS `p25_mrrs_ingest_mark.parts.json`; tmp + rename): each
call's transmissions taken as parts, written as each is taken and again (all of them) once the call is in, kept 2 h.
A call going on at a restart looks for its rows taken before (the journal and the store's `<call>-t<k>`); one that
ended while sizeup was down comes in late (#747) with the same, and what is left is made by transmission (never by
comparing ids, which a merged key-up shifts); all of it taken: dropped. A journal that is missing, corrupt or cut short
is said once and left out: the store's rows still say what was taken (a late emergency or encrypted call, never taken
as parts, is matched by its ids as before). So a crash (not a clean stop), which can lose
the store's last coalesced save (1.5 s) and the mark's (5 s), still makes no second row of anything the journal holds.
A clean stop flushes both. The one window left: a crash between a part's row and its journal line (one write).

Rollout, as #647's: `off` → `log` on MRRS (a restart of only its trunk-recorder, between calls) to see the gain, then
`on`; the county the same once its `split` is `on`. The capture dir is polled every 0.25 s (was 1 s); a call WAV whose
header says it is whole is taken at once (else once its size held 1 s, as before), so every P25 clip gains about a
second whatever `per_tx` says.

`pos` (both lists) is the sum of the earlier transmissions' lengths, each from its sample count: exactly where the
transmission starts in the call WAV, which ffmpeg makes by concatenating them. 5.2.0 runs the call WAV through
loudnorm by default (a short call then comes out at 192 kHz); that changes its level, never its length. sizeup cuts
the WAV at `pos` as it is.

Settings, kept as they are on purpose:

- `minTransmissionDuration: 0` (the default, written out): no key-up is dropped for being short.
  sizeup decides (a piece under 0.3 s with no ID and no sound is merged into the one before it; one
  under 0.3 s with no voice is kept, not transcribed).
- `transmissionArchive: false` (the default): each transmission's own WAV is not kept. The call
  JSON already places every transmission in the call WAV to 10 ms, so the extra files (with no
  sidecar of their own, and timestamps only in their names) add nothing.
- `callTimeout` stays 3 s: a shorter one splits a conversation into more calls but still puts a
  quick reply in the same call, and it ends calls on control-channel gaps.

**Live tap (#1036).** Live audio for P25: the patch sends each transmission of a wanted talkgroup as it is written,
and the station feeds it to the same live lane as FM. Off by default. It is on when trunk-recorder runs with
`SIZEUP_TR_LIVE=<run dir>` in its environment. sizeup's supervisor sets that per system, like `split` and
`per_tx`, from the system's `config.json`:

```json
"sizeup": {"live": "on"}
```

`live` is `off` (the default) or `on` (the county and MRRS as shipped). With `on` the supervisor (`trunkrecd.py
sizeup_env`) starts that system's trunk-recorder with `SIZEUP_TR_LIVE=/run/sizeup/p25-live` (`LIVE_DIR`): one run dir
for every system, in sizeup-station's own RuntimeDirectory (kept across its restarts; both services run as `sizeup`).
A change to it is a change to `config.json`, so it restarts trunk-recorder as `split` and `per_tx` do: MRRS's own
config restarts only MRRS's trunk-recorder, between calls (the supervisor); the county's config restarts the whole
sizeup-trunk-recorder service at the update that installs it (the installer's `tr_sig`), MRRS's with it, not waiting
for a call to end. The station (`sizeup/radio/livep25.py`) binds the socket there and writes the
wanted file. It streams a system only with `live: on` **and** `per_tx: on`, because a stream's id is its part's
(`<call>-t<k>`); a system with `live: on` and `per_tx` not `on` gets the env but is never in the wanted file.

- **One write path.** Every sample a transmission's WAV gets (stock, and the patch's cut and hold) is written by one
  helper. The helper writes the WAV exactly as before and, when the talkgroup is wanted, adds the sample to the
  stream. So a stream's offsets are its WAV's, and it never has what the WAV drops: a group mismatch's ignored
  stretch, or samples held at a talker-change candidate until they are settled (up to 1 s late then). Audio is sent
  at the end of each `work()` (one block, ~180 ms on air), and before an end. CI checks that the WAVs are the same
  bytes with the tap on or off.
- **What is wanted:** `<run dir>/live_want.json`, written by the station (tmp + rename):
  `{"until": <epoch s>, "tgs": {"<system short_name>": [tg, ...]}}`. One thread looks at it every 200 ms. It reads
  the file again when its inode, size or mtime changes, then publishes it and bumps a version number. `until` passed,
  no file, or a file that doesn't parse means nothing is wanted.
  - **Cost per `work()`:** with nothing wanted, one relaxed atomic load. With something wanted: a relaxed load of the
    version, the clock, and one hash lookup. A sink keeps its own reference to the published want and loads it again
    (a locked atomic load) only when the version changed, so once per change of the file, never per block.
  - **No frees in `work()`:** an old version is freed by the watcher thread, only once no sink holds it.
  - **Lapse:** a sink also checks `until` itself, so a station that stops writing lapses at its `until`, even before
    the watcher says so.
  - A talkgroup that becomes wanted mid-transmission streams from there (offset > 0). One that stops being wanted
    gets an end (`ignored`).
- **Encrypted:** the call's `get_encrypted()` is checked at every `work()` and at every flush. A call that turns
  encrypted gets an end (`encrypted`) at once; the samples not sent yet are not sent, and none of the rest of that
  transmission is.
- **Socket:** each datagram is one `sendto(MSG_DONTWAIT)` on a non-blocking Unix datagram socket to
  `<run dir>/live.sock` (the station binds it).
  - If the socket doesn't take a datagram at once, it is dropped and counted: EAGAIN (full), ENOENT or ECONNREFUSED
    (no receiver), or anything else. It is never retried or waited for: capture never waits.
  - A receiver detects a lost audio datagram by its offset (a gap). A lost start or end loses that stream.
  - Linux queues at most `net.unix.max_dgram_qlen` datagrams (512 on Ubuntu), so the receiver reads on a thread of
    its own.
  - The trunk-recorders of all systems (one per system) may share the run dir and the socket. Stream ids are unique
    across them: each process draws a random 32-bit number at start for the id's high half, and counts in the low
    half.
- **Which talkgroups, and what the station does with a stream** (`sizeup/radio/livep25.py`): a talkgroup is wanted when a
  listener has it at Priority or Normal; an emergency streams only on a wanted talkgroup. A stream ends with its clip
  (`clip`, `offset_s` at least -0.3 s); a key-up or fragment that is no row of its own, or an encrypted call, ends
  dropped. The lane holds 8 streams, FM and P25 together (lane cap 8, #1145): Priority before Normal, then paging > FM =
  P25 > airband. The station logs `p25 live: ...` lines; Settings > Station > Stations, Live column. See
  `docs/cloud.md`, "P25 live".
- **Turning it on or off:** set `live` to `on` / `off` in the system's `config.json` (with `per_tx: on`) and deploy.
  That restarts that system's trunk-recorder (MRRS: between calls; the county: the whole service, via `tr_sig`).
- **Counts:** hourly, in trunk-recorder's log, with no radio IDs: `sizeup live: last hour: 812 datagrams sent, 0
  dropped, 14 streams (0 ended encrypted)`.

The datagrams, all little-endian. Every datagram starts with the same 16 bytes:

| Bytes | Field |
|---|---|
| 0-3 | magic `SZLV` |
| 4 | version, `1` |
| 5 | type: `1` start, `2` audio, `3` end |
| 6-7 | reserved, 0 |
| 8-15 | stream id, u64: this trunk-recorder process's random 32-bit number (high half), then its own count from 1 (low half). A start with a known id replaces that stream |

Then, by type:

| Type | Bytes | Fields |
|---|---|---|
| start | 16-19 | talkgroup, u32 |
| (44 + the two strings) | 20-23 | `k`, u32: the transmission's index in the call, as `per_tx` numbers it |
| | 24-27 | offset, u32: the sample where this stream begins in the transmission (0, or more when wanted mid-way) |
| | 28-35 | `start_time_ms`, i64: the transmission's start (its part's `start_time_ms`) |
| | 36-39 | rate, u32: samples a second (8000 on P25) |
| | 40 | TDMA slot, i8 (-1: none) |
| | 41 | emergency, u8 (0 / 1) |
| | 42, 43 | the lengths of the two strings, u8 each (at most 255 bytes, cut where a UTF-8 character starts) |
| | 44- | the system's `short_name`, then the call's stem (`per_tx`'s `<call>`, made by the same helper, so `<stem>-t<k>` is the part's id), UTF-8 |
| audio | 16-19 | offset, u32: the first sample's index in the transmission's WAV |
| (24 + 2n, at most 4024) | 20-21 | n, u16: at most 2000 (250 ms); a longer block is sent in several datagrams |
| | 22-23 | reserved, 0 |
| | 24- | n samples, int16 PCM, mono |
| end | 16-19 | samples, u32: the transmission's samples so far. For `normal` that is all of its WAV |
| (24) | 20 | reason, u8: `0` normal (the transmission ended and its WAV is whole: its part follows with `per_tx`), `1` encrypted, `2` ignored (no longer wanted: its talkgroup left the file, or the file lapsed), `3` dropped (no part of it follows: a new call on the recorder while it was open, or its file replaced). For `encrypted`, `samples` can exceed the last audio sent (the samples held when it turned encrypted are never sent): that is not a gap |
| | 21-23 | reserved, 0 |

The reference decoder is `sizeup/radio/trlive.py`: standard library only, and `python3 -I trlive.py check DUMP` checks
a dump of datagrams. Names that aren't valid UTF-8 decode with replacement characters.

The harness on the real sink (`.github/scripts/tr_split_test.cc`) binds a spy at `live.sock`, and its audio is
non-periodic, so a shifted sample shows. It checks:

- **The WAVs are the same bytes** with the tap on or off: stock, split `log`, split `on` with a hold and a cut or a
  hold kept, two cuts, and a group mismatch.
- **Nothing wanted sends nothing:** no file, expired, unparseable, another talkgroup or system.
- **A wanted transmission's stream** has the part's name and `k`, offsets from 0 with no gap, and the WAV's own
  samples. This includes a hold kept while streaming.
- **Wants that change:** a want added and removed mid-transmission; the watcher thread alone (nothing else polls)
  picking up a written file, a removed one and an `until` that passes.
- **Encrypted:** a call that turns encrypted at a `work()`, or at a flush.
- **A new call while streaming** gets end (`dropped`).
- **No receiver, or a full socket:** `work()` goes on as before and the drops are counted.

CI then runs the decoder over every datagram the spy got.

## Who is talking, live (sizeup's "talking" highlight)

The talker is named at the keypress: trunk-recorder's unit_script plugin runs `unit-event.sh` for
every voice grant (and every re-grant with a new source on a call in progress, i.e. the next
key-up), on every talkgroup of the system:

    unit-event.sh <shortName> <radioID> call <talkgroup> [patches]

The script prints `SIZEUP-UNIT westchester <radioID> call 307` to trunk-recorder's stdout, which sizeup
reads line by line (`sizeup/radio/live.py`; on the station, from `trunk-recorder.log`, which the service writes): the radio ID is resolved to its rig (CAD radio
registry) and pushed to the pages and the hub at once (bench: ~8 ms from the grant to "talking").

sizeup turns it on by itself: the `config.runtime.json` it generates from `config.json` sets
`"unitScript"` on each system to this directory's `unit-event.sh` by absolute path (`./unit-event.sh`
if that path is too long for the plugin's 200-byte command line; `"unitScript": ""` in config.json
turns it off). It takes effect when trunk-recorder (re)starts: switch the dongle Off and back to
Fire/EMS 15 (on the station a restart of sizeup alone leaves trunk-recorder running). trunk-recorder's log should then list
`- [westchester]: /…/unit-event.sh` under PLUGINS, and sizeup's log
`live p25: Fire/EMS 15 (TG 307) radio … talking via grant: published N ms after the grant` per
key-up on a main talkgroup.

Without it, the talker comes from trunk-recorder's log only: the alias line 3-4 s into the call, or
the "Transmission src" lines when the call ends (station log, 2026-10-08: median 3.9 s on Fire/EMS 15,
a third of the calls named only at the end). Those lines are still read (they fill in aliases, and
a talker never shown live is flashed as "just transmitted"); the finished call's JSON stays the
record of who said what, checked against the grants seen live (above). The plugin forks a tiny
shell per unit event on the system (registrations and affiliations too); only grants print.

## More systems (#409)

`systems/<name>/` is another P25 system with its own trunk-recorder, its own log and its own capture directory
(`captures/p25-<name>`). The county's trunk-recorder is never restarted for its sake. `systems/mrrs/` is Metro-25 /
MTA MRRS, Zone 3 Simulcast: two sources, 770.521875 and 772.721875 MHz at 2.4 MS/s, covering the seven listed
frequencies and the voice channels heard (771.13–773.22 MHz) with at least 150 kHz to spare from each dongle's edge
(docs/cloud.md, "Tuning"). The jobs keep their names, `MRRS 770` and `MRRS 773`.

| File | What |
|---|---|
| `config.json` | trunk-recorder's config for the system, plus a `"sizeup"` block trunk-recorder never sees: `label`, `name`, `jobs` (one dongle job per source, in order: `MRRS 770`, `MRRS 773`), `site` (the site as listed) and `reception` (the reception test's: `watch`, `antenna`, `caveat`; `watch_log`: talkgroups seldom or never heard, no part of that test's verdict; a `watch` or `watch_log` talkgroup's grant that isn't recorded (encrypted, no recorder, off, no source) is said in the station log, at most a line a talkgroup a minute, and every grant is counted in Settings > Radios). |
| `talkgroups.csv` | trunk-recorder's columns plus `Tier`, `Service` and `Department`, which sizeup leaves out of the copy it hands trunk-recorder. |

Adding a talkgroup is one line in the csv; adding a system is one directory (`sizeup/radio/systems.py`).

**How it runs.** Each source is a job a dongle can be given in Settings > Radios, by a person only (never by
auto-assign). The system runs only the sources that have a dongle, with the control channels those cover, and
nothing while none has. On the station it is a second trunk-recorder under `sizeup-trunk-recorder.service`, at a
lower CPU priority than the county's.

**Tiers** (`sizeup/tiers.py`): the `Tier` column is each talkgroup's default; Settings > Radios changes it.

| Tier | Recorded | Transcribed | Notes |
|---|---|---|---|
| `alert` | yes | yes | May raise a pre-alert. Under every class of ours in the whisper queue: fire traffic never waits behind it. |
| `text` | yes | yes | No alerts. In the lowest live class of the station's whisper queue: skipped when it waits 15 min. |
| `record` | yes | no | The default for a talkgroup with no tier. |
| `off` | no | no | Dropped on arrival. |
| `activity` | no | no | Encrypted: never decoded or recorded. Only that it was active is kept. An encrypted talkgroup is only ever `activity` or `off`. |

**Rules for every such system:**

- Its traffic is context: never Main, never on our incident, never an incident source.
- Its radio IDs are never looked up in our radio registry.
- A talkgroup ID must be unique across the systems here (checked when the config loads).
- A talkgroup granted on the system that isn't in the file is counted as unknown, not recorded
  (`"recordUnknown": false`).

**Source keys** (`sizeup/sourcekeys.py`): a talkgroup is named with its system, `p25:<system>:<tg>`
(`p25:mrrs:9211`). The county's keep their older form too, `tg:307`, which is what its settings are saved under.

Details and who may see another system's traffic: [docs/cloud.md](../../docs/cloud.md), "More P25 systems".

Before giving MRRS dongles for good, try it with one you have: Settings > Radios > Receivers > **Reception test**
([docs/reception-test.md](../../docs/reception-test.md), #410, #436). MRRS's `config.json` sets
`"controlWarnRate": -1`, so trunk-recorder logs the control channel's decode rate every 3 s (the test and the status
read it). The county's own system can be tested too, from another dongle: sizeup makes a probe-only copy of its
config (`systems/probe-<site>/` in the recorder's working directory, never in this repo) that never touches the
live recorder.
