"""Radio IDs -> rigs: which unit (the CAD's board code, "E63") a transmission came from.

    FG1 (analog)  MDC-1200 PTT-ID, 4 hex digits as decoded ("6301", "0611")    system "mdc"
                  Kenwood FleetSync PTT-ID, fleet-unit ("167-1002")               system "fleetsync"
                  (radio/fleetsync.py; shown raw until a row here names its unit, never guessed)
    county P25    the radio's numeric ID ("41228") and the talker alias the     system "p25"
                  system sends with it ("77A4", "E60", "60 Ctrl OP 3")

The registry is the `radios` table in the CAD database, seeded once per version of
data/radio_ids.json: the IDs the department confirmed, the IDs heard on the air, and guesses
from the user's numbering pattern (new APX radios <unit number>01-10, old ones 0<unit number>1-9).
An ID two units would both get by the pattern (M40 / R40 -> 4001) is left unmapped and listed
as a conflict; a unit the pattern doesn't fit (TL2, U239, the chiefs) is listed too.

Other P25 systems (OTHER_P25: MTA MRRS, "mrrs", #409) are keyed under their own system: MRRS radio 1234 is not county
radio 1234. Their radios are another agency's, so never on a rig (resolve() never names a unit for them); an entry
names the talker instead (`label`, an agency or role: officers swap radios). An admin can also name a whole block of
IDs at once (radio_ranges: lo-hi inclusive -> label; ranges of one system never overlap, refused when saved). An exact
ID's label always beats a range. name() / talker() give the talker label rows carry: the label, else the system's
talker alias, else "unknown MRRS radio" (the raw ID stays in the row's radio_id). The keys from before stay as they
were: "p25" is the county's system ("westchester"), "mdc" / "fleetsync" are the fireground's (FG1, FG2).

Talker labels follow the table (#977): a row keeps its radio IDs (radio_traffic.system, talkgroup, radio_id) and the
label it was recorded with, but every reader is shown the label the table gives NOW (shown_talker / show_talkers,
cached per `rev`): another system's rows by talker()'s order (the radio's learned alias in place of the one its call
sent; an ID with no entry and no range as recorded); the county's and the fireground's rows with no rig by a label a
person set (label_shown). A label added, changed or removed, an ID range's too, calls the on_change() hooks after the
commit (the CAD: the Radio pages reload their rows, the state is built again; intel: its own cache). A unit changed
or cleared moves the radio's recent rows with it only when the admin ticks "Also fix past transmissions" for that
edit (off by default: Comms.rerig). The one label function is name(system, radio_id): the entry's label, else its range's, else "".

P25 needs no table to work: a talker alias that is a board code ("E60", "2398", "77A4") or starts
with one ("E60 P2") names that unit. Every (radio ID, alias) pair heard is kept, so a radio heard
once with its alias is known later without it.

Heard on the air (heard()), P25 and FG1 alike (#163): an ID not in the table gets a row, source "heard",
no unit (P25: the unit its alias names, if any); every ID heard, confirmed and guessed ones too, gets
its last-heard time and the channel it was heard on (last_channel: FG1, Fire/EMS 15), written at most
once a minute per radio (HEARD_WRITE_S) unless the channel or alias changed. An FG1 ID with no unit is
asked about on the console (sizeup/cad/newids.py: "Radio 1234 on FG1: who is this?"); naming it there is
an edit like any other here. A person's edit in the Radios panel always wins
over what is heard (rows they touched are never overwritten) and every edit goes in settings_audit
(who, section 'radios', key 'mdc:0611/unit', old -> new).
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

from sizeup.logerr import kind as errkind
from sizeup import sourcekeys

ROOT = Path(__file__).resolve().parent.parent.parent
SEED = ROOT / "data" / "radio_ids.json"
OTHER_P25 = {"mrrs": "MRRS"}      # another P25 system's key (its trunk-recorder shortName) -> as shown: names only
SYSTEMS = ("mdc", "p25", "fleetsync", *OTHER_P25)
SOURCES = ("confirmed", "guessed", "heard")
PCFD_KINDS = ("chief", "engine", "ladder", "tower", "rescue", "utility", "marine")
DISPATCHER = re.compile(r"\bCtrl\b|\bControl\b|\bDispatch", re.I)
MDC_ID = re.compile(r"[0-9A-F]{4}")
P25_ID = re.compile(r"\d{1,9}")
FS_ID = re.compile(r"\d{3}-\d{4}")
ID_OF = {"mdc": MDC_ID, "p25": P25_ID, "fleetsync": FS_ID, **{k: P25_ID for k in OTHER_P25}}
RANGE_SPAN_MAX = 10_000_000  # a range wider than this is a typo, not an agency's block
HINT_DAYS = 14               # the "likely agency" hint: the radio log's rows of this many days
HINT_MIN = 3                 # ... and only for a radio heard on at least this many of them
HINT_CACHE_S = 300.0         # ... worked out again at most this often (Cad.radio_hints)
P25_ID_MAX = 16_777_215      # a P25 radio ID is 24 bits
RANGE_ID = re.compile(r"[0-9]{1,9}")   # a range's ends as typed: ASCII digits only (never "+5", " 12 ", other scripts)
RANGES_SCHEMA = """CREATE TABLE IF NOT EXISTS radio_ranges (
  id INTEGER PRIMARY KEY,
  system TEXT NOT NULL,                 -- another P25 system's key (OTHER_P25: mrrs)
  lo INTEGER NOT NULL, hi INTEGER NOT NULL,   -- radio IDs lo..hi, inclusive
  label TEXT NOT NULL,                  -- the talker label of every ID in it without an entry of its own
  notes TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL
)"""


def fm_system(radio_id: str) -> str:
    """The registry system of an ID decoded on an analog channel: FleetSync "167-1002", else MDC "0611"."""
    return "fleetsync" if FS_ID.fullmatch(str(radio_id or "").strip()) else "mdc"
HEARD_WRITE_S = 60.0        # last-heard times are written at most this often per radio
SHOWN_CACHE_MAX = 4096      # shown_talker's cache: cleared past this many rows' ID lists (and on every rev)


def unknown_talker(system: str) -> str:
    """The talker label of another system's radio nothing names: "unknown MRRS radio"."""
    return f"unknown {OTHER_P25.get(system, system.upper())} radio"


def agency_hints(counts: list[dict], min_n: int = HINT_MIN) -> dict[str, dict]:
    """The Radio IDs list's "likely agency" hint for another system's radios, from the radio log's rows
    ({radio_id, talkgroup, channel, dept, n}: rows per radio and talkgroup): radio ID -> {agency, channel, share, n,
    shared}. The talkgroup it is heard on most is the one hinted; its agency is the talkgroup's department
    (talkgroups.csv "Department"), and a talkgroup with none (one several agencies share, the PD dispatch) is
    `shared`: no agency, said as such. A hint only: never applied, an admin accepts it into a label or not."""
    per: dict[str, dict[tuple, list]] = {}
    for c in counts:
        for rid in [x.strip() for x in str(c.get("radio_id") or "").split(",") if x.strip()]:
            k = (c.get("talkgroup"), str(c.get("channel") or ""), str(c.get("dept") or ""))
            per.setdefault(rid, {}).setdefault(k, [0])[0] += int(c.get("n") or 0)
    out: dict[str, dict] = {}
    for rid, tgs in per.items():
        total = sum(v[0] for v in tgs.values())
        if total < min_n:
            continue
        (_tg, channel, dept), (n,) = max(tgs.items(), key=lambda kv: (kv[1][0], kv[0][1]))
        out[rid] = {"agency": dept, "channel": channel, "share": round(n / total, 2), "n": total, "shared": not dept}
    return out


def audit(db, at: float, operator: str, section: str, key: str, old: str, new: str) -> None:
    """One row of settings_audit (shared by every Settings section): who changed what, old -> new."""
    db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, ?, ?, ?, ?, ?)",
               (at, operator, section, key, old, new))


def redact_audit(rows: list[dict], sees_context: bool) -> list[dict]:
    """The Settings audit log as this reader may see it: another P25 system's radio rows (section "radios", key
    "mrrs:..."; its IDs, labels and ranges) only for a reader who may see that system's traffic (a verified sign-in,
    sourcekeys.may_see_context), else they are not there at all."""
    if sees_context:
        return rows
    return [r for r in rows if not (r.get("section") == "radios"
                                    and str(r.get("key") or "").split(":", 1)[0] in OTHER_P25)]


def audit_log(store, section: str = "", limit: int = 100) -> list[dict]:
    if section:
        return store.q("SELECT * FROM settings_audit WHERE section = ? ORDER BY at DESC, id DESC LIMIT ?", (section, limit))
    return store.q("SELECT * FROM settings_audit ORDER BY at DESC, id DESC LIMIT ?", (limit,))


class RadioError(ValueError):
    """A registry edit that can't be done as asked (a 400 with the reason)."""


def is_pcfd(u: dict) -> bool:
    """PCFD's own apparatus and chiefs (not Rye Brook's, mutual aid, PD, EMS or agencies)."""
    return (u.get("board") == "main" and not u.get("department") and not u.get("mutual_aid")
            and u.get("kind") in PCFD_KINDS)


def is_dispatcher(alias: str) -> bool:
    return bool(DISPATCHER.search(alias or ""))


def load_seed(path: str | Path | None = None) -> dict:
    return json.loads(Path(path or SEED).read_text())


def _ranges(ids: list[str]) -> str:
    """['4001', ..., '4010'] -> '4001–4010' (consecutive runs joined)."""
    out, run = [], []
    for i in sorted(ids):
        if run and i.isdigit() and run[-1].isdigit() and int(i) == int(run[-1]) + 1 and len(i) == len(run[-1]):
            run.append(i)
        else:
            if run:
                out.append(run[0] if len(run) == 1 else f"{run[0]}–{run[-1]}")
            run = [i]
    if run:
        out.append(run[0] if len(run) == 1 else f"{run[0]}–{run[-1]}")
    return ", ".join(out)


def plan(seed: dict, units: list[dict]) -> dict:
    """What the seed file and the boards say: {guesses: {id: (unit, label, pattern)}, conflicts: [...],
    unfit: [...], confirmed: [...], heard: [...]} (MDC only: the pattern is about code-plug IDs)."""
    claims: dict[str, list[tuple[str, str, str]]] = {}
    unfit: list[dict] = []
    kinds = set(seed.get("pattern_kinds", []))
    skip = seed.get("not_guessed_kinds", {})
    for u in units:
        if not is_pcfd(u):
            continue
        code = u["name"]
        if u["kind"] not in kinds:
            unfit.append({"unit": code, "reason": skip.get(u["kind"], f"{u['kind']}: not in the pattern")})
            continue
        m = re.fullmatch(r"[A-Z]+(\d+)", code)
        if not m:
            unfit.append({"unit": code, "reason": "no unit number in the code"})
            continue
        n = m.group(1)
        for p in seed.get("patterns", []):
            ids = [(p["format"].format(n=n, k=k), p["label"].format(k=k)) for k in range(p["first"], p["last"] + 1)]
            if any(len(i) != 4 for i, _ in ids):
                unfit.append({"unit": code, "reason": f"the {p['name']} pattern gives {ids[0][0]}…{ids[-1][0]}, "
                                                      f"not 4-digit IDs"})
                continue
            for i, label in ids:
                claims.setdefault(i, []).append((code, label, p["name"]))
    guesses = {i: c[0] for i, c in claims.items() if len(c) == 1}
    clash: dict[tuple, list[str]] = {}
    for i, c in claims.items():
        if len(c) > 1:
            clash.setdefault((tuple(sorted({u for u, _, _ in c})), c[0][2]), []).append(i)
    conflicts = [{"units": list(us), "pattern": pat, "ids": _ranges(ids), "count": len(ids),
                  "reason": f"{' and '.join(us)} would both get these IDs: left unmapped"}
                 for (us, pat), ids in sorted(clash.items())]
    confirmed = [dict(c) for c in seed.get("confirmed", [])]
    for c in confirmed:          # a confirmed ID inside another unit's guessed range: say so
        g = guesses.get(c["id"]) if c.get("system") == "mdc" else None
        if g and g[0] != c.get("unit"):
            conflicts.append({"units": [g[0], c.get("unit") or "(no unit)"], "pattern": g[2], "ids": c["id"],
                              "count": 1, "reason": f"confirmed as {c.get('unit') or c.get('label')}, "
                                                    f"inside {g[0]}'s guessed range"})
    return {"guesses": guesses, "conflicts": conflicts, "unfit": unfit, "confirmed": confirmed,
            "heard": [dict(h) for h in seed.get("heard", [])], "version": int(seed.get("version", 1))}


class Registry:
    """The `radios` table, cached in memory (resolving happens on every transmission and every
    trunk-recorder log line). Writes go through the store's lock."""

    def __init__(self, store, seed_path: str | Path | None = None, clock=None):
        self.store = store
        self.clock = clock or store.clock
        self.seed_path = Path(seed_path) if seed_path else SEED
        self._lock = threading.RLock()
        self._rows: dict[tuple[str, str], dict] = {}
        self._ranges: dict[str, list[dict]] = {}      # system -> its ID ranges (radio_ranges), lo first
        self._written: dict[tuple[str, str], float] = {}
        self.rev = 0            # bumped when a row is added, named, edited or removed (not on a last-heard time)
        # bumped by a person's edit only (a label, a unit, a range: on_change); the state push's radio_labels
        self.labels_rev = 0
        self._hooks: list = []                        # on_change callbacks
        self._shown: dict[tuple[str, str], str] = {}  # (system, "id, id") -> the talker label shown, for _shown_rev
        self._shown_rev = -1
        self.say = lambda m: None                     # a line for the server log (set by the CAD; log() is the audit)
        self.refresh_units()
        try:
            self.seed_data = load_seed(self.seed_path)
        except (OSError, ValueError):
            self.seed_data = {}
        self.plan = plan(self.seed_data, self.units)
        self._reload()

    # -- units ------------------------------------------------------------------------------------

    def refresh_units(self) -> None:
        units = self.store.q("SELECT name, kind, department, mutual_aid, board, spoken FROM units")
        self.units = [dict(u, mutual_aid=bool(u["mutual_aid"])) for u in units]
        self._by_code = {u["name"].upper(): u["name"] for u in self.units if u["board"]}
        self._spoken = sorted(((u["spoken"].lower(), u["name"]) for u in self.units
                               if u["board"] and u["spoken"] and " " in u["spoken"]), key=lambda x: -len(x[0]))
        self.pcfd = [u["name"] for u in self.units if is_pcfd(u)]

    def unit_for_alias(self, alias: str) -> tuple[str, str] | None:
        """(unit code, the rest: a position) when a talker alias names a unit on the boards:
        'E60' -> E60, 'E60 P2' -> (E60, 'P2'), 'Engine 61 Portable 1' -> (E61, 'Portable 1'),
        '2398' -> 2398. '2243 P1', 'BUS527', '60 Ctrl OP 3' -> None."""
        a = " ".join(str(alias or "").split())
        if not a or is_dispatcher(a):
            return None
        first, _, rest = a.partition(" ")
        code = self._by_code.get(first.upper())
        if code:
            return code, rest
        low = a.lower()
        for spoken, code in self._spoken:
            if low == spoken or low.startswith(spoken + " "):
                return code, a[len(spoken):].strip()
        return None

    # -- rows -------------------------------------------------------------------------------------

    def _reload(self) -> None:
        # read first, then swap under the registry's lock: never this lock held while waiting for the store's (a reader
        # holding the store's lock may resolve a talker label, which takes this one: #977)
        rows = {(r["system"], r["radio_id"]): r for r in self.store.q("SELECT * FROM radios")}
        ranges: dict[str, list[dict]] = {}
        for r in self.store.q("SELECT * FROM radio_ranges ORDER BY system, lo"):
            ranges.setdefault(r["system"], []).append(r)
        with self._lock:
            self._rows, self._ranges = rows, ranges
        self.rev += 1

    def rows(self) -> list[dict]:
        with self._lock:
            return sorted((dict(r) for r in self._rows.values()),
                          key=lambda r: (r["system"], r["unit"] == "", r["unit"], r["radio_id"]))

    def get(self, system: str, radio_id: str) -> dict | None:
        with self._lock:
            r = self._rows.get((system, radio_id))
            return dict(r) if r else None

    def seed(self) -> int:
        """Add what the data file says, once per version. Never overwrites a row already there
        (an edit, or an ID heard first). Returns how many rows were added."""
        p = self.plan
        done = self.store.one("SELECT value FROM meta WHERE key = 'radio_seed_version'")
        if done and int(done["value"]) >= p["version"]:
            return 0
        now = self.clock()
        rows: list[tuple] = []
        for c in p["confirmed"]:
            rows.append((c.get("system", "mdc"), str(c["id"]).upper(), c.get("unit", ""), c.get("label", ""),
                         "confirmed", "", c.get("notes", "")))
        for h in p["heard"]:
            g = p["guesses"].get(str(h["id"]).upper()) if h.get("system", "mdc") == "mdc" else None
            rows.append((h.get("system", "mdc"), str(h["id"]).upper(), g[0] if g else h.get("unit", ""),
                         h.get("label") or (g[1] if g else ""), "guessed" if g else "heard", "", h.get("notes", "")))
        for i, (unit, label, pat) in sorted(p["guesses"].items()):
            rows.append(("mdc", i, unit, label, "guessed", "", f"{pat} pattern"))
        added = 0
        with self.store.tx() as db:
            for system, rid, unit, label, source, alias, notes in rows:
                cur = db.execute("INSERT OR IGNORE INTO radios (system, radio_id, unit, label, source, alias, notes, "
                                 "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                 (system, rid, unit, label, source, alias, notes, now))
                added += cur.rowcount
            db.execute("INSERT INTO meta (key, value) VALUES ('radio_seed_version', ?) "
                       "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(p["version"]),))
            if added:
                audit(db, now, "", "radios", f"seed:{self.seed_path.name}", "",
                      f"v{p['version']}: {added} radio IDs added ({len(p['conflicts'])} conflicts left unmapped)")
        self._reload()
        if added:
            self._changed(None)
        return added

    # -- resolving ------------------------------------------------------------------------------

    def learned(self, system: str, radio_id: str) -> str:
        """The talker alias this radio was heard with, "" none (from memory: no query)."""
        with self._lock:
            r = self._rows.get((system, radio_id))
            return (r["alias"] or "") if r else ""

    def named_talker(self, radio_id: str, talker: str, labels: bool = False) -> str:
        """A county row's talker text with each bare radio ID (one of the row's own) replaced by the alias on file;
        labels: a person's (or the department file's) label first. As given when nothing is known, or when its talkers
        and radio IDs don't pair one to one ("a, b")."""
        ids = [x.strip() for x in str(radio_id or "").split(",") if x.strip()]
        said = [x.strip() for x in str(talker or "").split(",")]
        if len(ids) != len(said):
            return talker
        out = [((self.label_shown("p25", s) if labels else "") or self.learned("p25", s) or s)
               if s in ids and s not in ("0", "-1") else s for s in said]
        return talker if out == said else ", ".join(out)

    def resolve(self, system: str, radio_id: str = "", alias: str = "") -> dict | None:
        """{unit, label, source, radio_id} for one radio, or None when nothing names a unit.
        A row with a unit wins (a person's edit, a confirmed or guessed ID); then the alias."""
        rid = str(radio_id or "").strip()
        if system in OTHER_P25:        # another agency's radio: never on one of our rigs (name() names it)
            return None
        if system == "mdc":
            rid = rid.upper()
        row = self.get(system, rid) if rid else None
        if row and row["unit"]:
            return {"unit": row["unit"], "label": row["label"], "source": row["source"], "radio_id": rid}
        if row and row["edited"]:      # a person said: this radio is on no rig
            return None
        hit = self.unit_for_alias(alias or (row["alias"] if row else ""))
        if hit:
            return {"unit": hit[0], "label": hit[1] or alias, "source": "heard", "radio_id": rid}
        return None

    def range_of(self, system: str, radio_id: str) -> dict | None:
        """The admin's range an ID is in (ranges never overlap), or None."""
        rid = str(radio_id or "").strip()
        if not rid.isdigit():
            return None
        n = int(rid)
        with self._lock:
            hit = next((r for r in self._ranges.get(system, ()) if r["lo"] <= n <= r["hi"]), None)
            return dict(hit) if hit else None

    def name(self, system: str, radio_id: str) -> str:
        """Another system's radio as the department named it: its own entry's label, else its range's, else ""."""
        rid = str(radio_id or "").strip()
        if not rid:
            return ""
        row = self.get(system, rid)
        if row and row["label"]:
            return row["label"]
        r = self.range_of(system, rid)
        return r["label"] if r else ""

    def talker(self, system: str, radio_id: str, alias: str = "") -> str:
        """The talker label of another system's radio (rows, the radio log, intel): the department's name for it,
        else the alias the system sent, else "unknown MRRS radio". "" for a key-up with no radio ID."""
        rid = str(radio_id or "").strip()
        alias = " ".join(str(alias or "").split())
        if not rid:
            return alias
        return self.name(system, rid) or (alias if alias != rid else "") or unknown_talker(system)

    def talkers(self, system: str, pairs, fallback: str = "") -> str:
        """talker() of each (radio ID, alias) of a row (one per key-up: a split part has its own), joined; fallback
        when none of them says anything."""
        out: list[str] = []
        for rid, alias in pairs or ():
            n = self.talker(system, str(rid or ""), str(alias or ""))
            if n and n not in out:
                out.append(n)
        return ", ".join(out) or fallback

    @staticmethod
    def hint_on(row: dict | None) -> bool:
        """A radio's own entry gives its name as speech-to-text context (Settings > Radios > Radio IDs, "use as hint").
        Another P25 system's (MRRS: agencies' and roles' labels, officers swap radios) only with its switch on, an
        admin's choice for a dispatch console ("908", "Headquarters"); never by default. One of ours: its switch, else on
        when the entry names a unit (a fire/EMS unit: "E63")."""
        if row is None:
            return False
        h = row.get("hint")
        if row.get("system") in OTHER_P25:
            return h == 1
        return bool(h) if h is not None else bool(row.get("unit"))

    def hints(self, system: str, radio_ids) -> tuple[list[str], list[str]]:
        """For a clip's speech-to-text context (sizeup/talkers.py hint_names): (named, blocked). named: another P25
        system's exact per-ID names with the hint switched on by an admin ("908", "Headquarters": a dispatch console;
        never by default, never a range's label, never "unknown MRRS radio"); blocked: the unit codes, aliases and IDs of
        radios whose hint is off (another system's: unless switched on)."""
        named: list[str] = []
        blocked: list[str] = []
        for rid in [str(r).strip() for r in (radio_ids.split(",") if isinstance(radio_ids, str) else radio_ids or ())]:
            if not rid:
                continue
            row = self.get(system, rid.upper() if system == "mdc" else rid)
            if row is None:
                continue
            if not self.hint_on(dict(row, system=system)) and (system in OTHER_P25 or row.get("hint") is not None):
                blocked += [x for x in (row.get("unit"), row.get("alias"), row.get("label"), rid) if x]
            elif system in OTHER_P25 and row.get("label") and row["label"] not in named:
                named.append(row["label"])
        return named, blocked

    # -- talker labels as shown (a row's own radio IDs through the table as it is now) ----------------------------

    def label_shown(self, system: str, radio_id: str) -> str:
        """The label a row of this radio is shown with ("" none). Another P25 system's: name() (its entry's label, else
        its range's). The county's and the fireground's: the entry's label when a person set it (edited) or the
        department's file did (confirmed, guessed); a heard row's label is only the alias it was first heard with,
        never shown in place of what each row heard."""
        rid = str(radio_id or "").strip()
        if system in OTHER_P25:
            return self.name(system, rid)
        row = self.get(system, rid.upper() if system == "mdc" else rid) if rid else None
        if row and row["label"] and (row["edited"] or row["source"] != "heard"):
            return row["label"]
        return ""

    @staticmethod
    def row_system(row) -> str:
        """The registry system of a radio-log row's radio IDs: another P25 system's own key; "p25" for the county's (a
        talkgroup, the county's system or none); "fm" for the fireground's (no talkgroup: each ID's own, fm_system);
        "" none (airband, an unknown system)."""
        system = str(row.get("system") or "")
        if system in OTHER_P25:
            return system
        if row.get("talkgroup") is not None:
            return "p25" if system in ("", sourcekeys.COUNTY) else ""
        return "fm" if system in ("", "analog") else ""

    def shown_talker(self, system: str, radio_id: str, stored: str = "", rig: str = "") -> str:
        """The talker label of a row as every reader is shown it, the table as it is now. system: the registry's
        (row_system: "mrrs", "p25", or "fm" for each fireground ID's own); radio_id as the row keeps it ("a, b": one
        per key-up; a split part has its own); stored: radio_traffic.talker, what it was recorded with.

        Another P25 system's: per radio ID name() (the entry's label, else its range's), else the alias the registry
        learned for that radio, else "unknown <system> radio" (talker()'s order). An ID the registry has neither an
        entry nor a range for (never kept: 0, -1, too long, a heard event lost, a row from before) leaves the whole
        row as recorded: its own alias is never thrown away.
        The county's and the fireground's (#977): a row with no rig whose every radio ID has a label a person set
        (label_shown) shows the labels in place of the alias or bare ID it heard; a row with a rig, or any ID
        without one, as recorded (the rig itself follows the table: Comms.relink / Comms.rerig), except that a
        county row's bare radio ID shows the alias since learned for it (named_talker).
        Cached per rev."""
        system = str(system or "")
        ids = [x.strip() for x in str(radio_id or "").split(",") if x.strip()]
        ours = system in ("p25", "fm")
        if not ids or (system not in OTHER_P25 and not ours) or (ours and str(rig or "").strip()):
            return stored
        key = (system, ", ".join(ids))
        rev = self.rev
        with self._lock:
            if self._shown_rev != rev or len(self._shown) > SHOWN_CACHE_MAX:
                self._shown.clear()
                self._shown_rev = rev
            hit = self._shown.get(key)
        if hit is not None:
            return hit or self._unlabelled(system, radio_id, stored)
        out: list[str] = []
        for rid in ids:
            if ours:
                n = self.label_shown(fm_system(rid) if system == "fm" else "p25", rid)
            elif rid in ("0", "-1") or len(rid) > 12:   # never in the table (heard() skips it)
                n = ""
            else:
                row = self.get(system, rid)
                n = (self.talker(system, rid, (row or {}).get("alias") or "")
                     if row is not None or self.range_of(system, rid) else "")
            if not n:                                   # nothing in the table for it: the row as it was recorded
                out = []
                break
            if n not in out:
                out.append(n)
        got = ", ".join(out)
        with self._lock:
            if self._shown_rev == rev:                  # an edit landed meanwhile: never cache an answer from before it
                self._shown[key] = got
        return got or self._unlabelled(system, radio_id, stored)

    def _unlabelled(self, system: str, radio_id: str, stored: str) -> str:
        """shown_talker of a row not every radio of which has a label: as recorded, a county row's bare IDs named."""
        return self.named_talker(radio_id, stored, labels=True) if system == "p25" else stored

    def show_talkers(self, rows) -> None:
        """Each row's `talker` as shown (shown_talker; in place, on the copies a reader is served: nothing stored
        changes). Rows of the radio log ({system, talkgroup, radio_id, rig, talker}); any other row as it is."""
        for r in rows or ():
            try:
                # (not a row judged 60 Control's, #1484: its radio ID is the rig's, its talker is not)
                if isinstance(r, dict) and r.get("radio_id") and not r.get("voice"):
                    system = self.row_system(r)
                    if system:
                        r["talker"] = self.shown_talker(system, r["radio_id"], r.get("talker") or "", r.get("rig") or "")
            except Exception as e:  # noqa: BLE001 - the row as stored
                self.say(f"radios: talker label not shown: {errkind(e)}")

    def on_change(self, callback) -> None:
        """callback(keys): after a person's edit that changed a label shown has committed (save, delete, an ID range
        saved or removed, the seed), from that writer's thread. keys: the {(system, radio_id)} edited, or None for a
        range or the seed ("many: look again at all"). Never for an edit of notes or source alone, nor a radio heard.
        Called after rev has moved. Keep it quick; whatever it raises is logged, never the edit's."""
        with self._lock:
            self._hooks.append(callback)

    def _changed(self, keys) -> None:
        self.labels_rev += 1
        with self._lock:
            hooks = list(self._hooks)
        for cb in hooks:
            try:
                cb(set(keys) if keys is not None else None)
            except Exception as e:  # noqa: BLE001 - a hook never breaks the edit (it is committed)
                self.say(f"radios: a change hook failed: {errkind(e)}")

    def rig_mdc(self, ids: list[str]) -> str:
        out: list[str] = []
        for i in ids:
            r = self.resolve(fm_system(i), i)
            if r and r["unit"] not in out:
                out.append(r["unit"])
        return ", ".join(out)

    def rig_p25(self, pairs: list[tuple[str, str]]) -> str:
        """pairs: (radio ID, alias) per talker."""
        out: list[str] = []
        for rid, alias in pairs:
            r = self.resolve("p25", rid, alias)
            if r and r["unit"] not in out:
                out.append(r["unit"])
        return ", ".join(out)

    def rig_for_names(self, names: str, fm: bool, mdc_aliases: dict[str, str] | None = None) -> tuple[str, str]:
        """(rig, radio IDs) from a traffic row's talker text alone (rows saved before this existed):
        FG1 rows hold MDC IDs or their [mdc] aliases; P25 rows hold talker aliases."""
        back = {v: k for k, v in (mdc_aliases or {}).items()}
        rigs, ids = [], []
        for n in [x.strip() for x in (names or "").split(",") if x.strip()]:
            n = n.removesuffix(" EMERGENCY")
            if fm and FS_ID.fullmatch(n):
                rid = n
                r = self.resolve("fleetsync", rid)
            elif fm:
                rid = n.upper() if MDC_ID.fullmatch(n.upper()) else back.get(n, "")
                r = self.resolve("mdc", rid, "" if rid else n)
            else:
                rid = ""
                r = self.resolve("p25", "", n)
            if rid and rid not in ids:
                ids.append(rid)
            if r and r["unit"] not in rigs:
                rigs.append(r["unit"])
        return ", ".join(rigs), ", ".join(ids)

    # -- heard on the air -----------------------------------------------------------------------

    def heard(self, system: str, radio_id: str, alias: str = "", at: float | None = None, channel: str = "") -> None:
        """A radio heard (a decoded MDC or FleetSync ID on FG1; a P25 radio with its alias), on channel.
        New radios get a row, source "heard" (unit from the alias when it names one); known ones (confirmed,
        guessed and heard alike) get their alias, last-heard time and channel, and a heard-only row its unit,
        unless a person edited it. Cheap when nothing changed."""
        rid = str(radio_id or "").strip()
        if system == "mdc":
            rid = rid.upper()
        if system not in SYSTEMS or not rid or rid in ("0", "-1") or len(rid) > 12:
            return
        alias = " ".join(str(alias or "").split())[:60]
        if alias == rid:
            alias = ""
        channel = " ".join(str(channel or "").split())[:40]
        at = self.clock() if at is None else at
        key = (system, rid)
        row = self.get(system, rid)
        # another system's alias never names one of our rigs ("E60" there is not our E60)
        hit = self.unit_for_alias(alias) if alias and system not in OTHER_P25 else None
        if row is None:
            # (another system's: no label from what is heard; its alias is kept as the alias, its name is a person's)
            unit, label = (hit[0], alias) if hit else ("", "" if system in OTHER_P25 else alias)
            with self.store.lock:
                self.store.db.execute(
                    "INSERT OR IGNORE INTO radios (system, radio_id, unit, label, source, alias, first_heard, last_heard, "
                    "heard, last_channel, updated_at) VALUES (?, ?, ?, ?, 'heard', ?, ?, ?, 1, ?, ?)",
                    (system, rid, unit, label, alias, at, at, channel, at))
            self._written[key] = at
            self._reload_one(key)
            self.rev += 1
            return
        changes: dict = {}
        if alias and alias != row["alias"]:
            changes["alias"] = alias
        if hit and not row["edited"] and row["source"] == "heard" and row["unit"] != hit[0]:
            changes["unit"], changes["label"] = hit[0], alias
        named = "unit" in changes
        # the channel goes with the last-heard time (a P25 radio moves between talkgroups all day: no extra writes)
        newest = at >= (row["last_heard"] or 0)
        if not changes and at - self._written.get(key, 0) < HEARD_WRITE_S:
            with self._lock:
                self._rows[key]["last_heard"] = max(row["last_heard"] or 0, at)
                if channel and newest:
                    self._rows[key]["last_channel"] = channel
            return
        changes["last_heard"] = max(row["last_heard"] or 0, at)
        if channel and newest:
            changes["last_channel"] = channel
        sets = ", ".join(f"{k} = ?" for k in changes)
        with self.store.lock:
            self.store.db.execute(f"UPDATE radios SET {sets}, heard = heard + 1, first_heard = COALESCE(first_heard, ?) "
                                  "WHERE system = ? AND radio_id = ?", (*changes.values(), at, system, rid))
        self._written[key] = at
        self._reload_one(key)
        if named or (system in OTHER_P25 and "alias" in changes):     # (another system's alias: its rows' label)
            self.rev += 1

    def _reload_one(self, key: tuple[str, str]) -> None:
        r = self.store.one("SELECT * FROM radios WHERE system = ? AND radio_id = ?", key)
        with self._lock:
            if r:
                self._rows[key] = r
            else:
                self._rows.pop(key, None)

    # -- the Radios panel -------------------------------------------------------------------------

    def save(self, body: dict, operator: str = "") -> dict:
        """Add or edit one radio: {system, radio_id, unit?, label?, source?, notes?}. Logged."""
        system = str(body.get("system") or "")
        if system not in SYSTEMS:
            raise RadioError(f"system: one of {', '.join(SYSTEMS)}")
        rid = str(body.get("radio_id") or "").strip()
        rid = rid.upper() if system == "mdc" else rid
        if not ID_OF[system].fullmatch(rid):
            raise RadioError({"mdc": "radio_id: 4 hex digits (MDC, as decoded: 0611)",
                              "fleetsync": "radio_id: fleet-unit (FleetSync, as decoded: 167-1002)"}.get(
                                  system, "radio_id: the P25 radio's number (digits)"))
        f: dict = {}
        if "unit" in body:
            unit = str(body.get("unit") or "").strip()
            if unit and system in OTHER_P25:
                raise RadioError(f"unit: {OTHER_P25[system]} radios are never on a rig: give it a label")
            if unit and unit.upper() not in self._by_code:
                raise RadioError(f"unit: {unit!r} is not on the boards")
            f["unit"] = self._by_code.get(unit.upper(), "")
        for k, n in (("label", 60), ("notes", 300)):
            if k in body:
                v = body.get(k)
                if v is not None and not isinstance(v, str):
                    raise RadioError(f"{k}: text")
                v = " ".join((v or "").split())
                if len(v) > n:
                    raise RadioError(f"{k}: at most {n} characters")
                f[k] = v
        if "source" in body:
            if body["source"] not in SOURCES:
                raise RadioError(f"source: one of {', '.join(SOURCES)}")
            f["source"] = body["source"]
        if "hint" in body:                     # its name as speech-to-text context (hints()): on, off, or the default
            h = body["hint"]
            if h is not None and not isinstance(h, bool):
                raise RadioError("hint: true, false or null (the default)")
            f["hint"] = None if h is None else int(h)
        now = self.clock()
        old = self.get(system, rid)
        edits = any(k != "hint" for k in f)     # (the hint switch alone is no edit: what is heard still names its unit)
        before = self.label_shown(system, rid)
        with self.store.tx() as db:
            if old is None:
                f.setdefault("source", "confirmed" if f.get("unit") or (system in OTHER_P25 and f.get("label"))
                             else "heard")
                db.execute("INSERT INTO radios (system, radio_id, unit, label, source, notes, edited, updated_at, hint) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (system, rid, f.get("unit", ""), f.get("label", ""),
                                                                f["source"], f.get("notes", ""), int(edits), now,
                                                                f.get("hint")))
                audit(db, now, operator, "radios", f"{system}:{rid}", "", self._describe(dict(f, unit=f.get("unit", ""))))
            else:
                ch = {k: v for k, v in f.items() if old.get(k) != v}
                if not ch:
                    return old
                db.execute(f"UPDATE radios SET {', '.join(f'{k} = ?' for k in ch)}, "
                           f"edited = {'1' if any(k != 'hint' for k in ch) else 'edited'}, updated_at = ? "
                           "WHERE system = ? AND radio_id = ?", (*ch.values(), now, system, rid))
                said = lambda k, v: ({None: "default", 1: "on", 0: "off"}.get(v, str(v)) if k == "hint"  # noqa: E731
                                     else str(v or ""))
                for k, v in ch.items():
                    audit(db, now, operator, "radios", f"{system}:{rid}/{k}", said(k, old.get(k)), said(k, v))
        self._reload_one((system, rid))
        self.rev += 1
        if self.label_shown(system, rid) != before:     # (notes, a source, a unit alone: no label moved)
            self._changed({(system, rid)})
        return self.get(system, rid)

    def delete(self, system: str, radio_id: str, operator: str = "") -> None:
        if system not in SYSTEMS:
            raise RadioError(f"system: one of {', '.join(SYSTEMS)}")
        rid = str(radio_id or "").strip()
        rid = rid.upper() if system == "mdc" else rid
        old = self.get(system, rid)
        if old is None:
            raise RadioError(f"no {system} radio {rid!r}")
        now = self.clock()
        before = self.label_shown(system, rid)
        # another system's radio heard on the air: its name and notes go, the row stays as heard (its learned alias,
        # last heard, channel), so its rows fall back to that alias, never to "unknown" (#977)
        keep = system in OTHER_P25 and bool(old["first_heard"] or old["heard"] or old["alias"])
        with self.store.tx() as db:
            if keep:
                db.execute("UPDATE radios SET label = '', notes = '', source = 'heard', edited = 0, updated_at = ? "
                           "WHERE system = ? AND radio_id = ?", (now, system, rid))
            else:
                db.execute("DELETE FROM radios WHERE system = ? AND radio_id = ?", (system, rid))
            audit(db, now, operator, "radios", f"{system}:{rid}", self._describe(old), "")
        self._reload_one((system, rid))
        self.rev += 1
        if self.label_shown(system, rid) != before:
            self._changed({(system, rid)})

    # -- another system's ID ranges (an admin's, Settings > Radios > Radio IDs) ------------------------

    def ranges(self) -> list[dict]:
        with self._lock:
            return [dict(r) for rs in self._ranges.values() for r in rs]

    def save_range(self, body: dict, operator: str = "") -> dict:
        """Add or edit one range: {system, lo, hi, label, notes?, id? (edit)}. Never overlapping another of the same
        system (refused: which one wins would be a guess). Logged like every edit here."""
        system = str(body.get("system") or "")
        if system not in OTHER_P25:
            raise RadioError(f"system: ranges are for {', '.join(OTHER_P25)} only")
        ends = [body.get(k) for k in ("lo", "hi")]
        ends = [str(v) if isinstance(v, (str, int)) and not isinstance(v, bool) else "" for v in ends]
        if not all(RANGE_ID.fullmatch(v) for v in ends):
            raise RadioError("lo, hi: radio IDs (digits)")
        lo, hi = (int(v) for v in ends)
        if lo > P25_ID_MAX or hi > P25_ID_MAX:
            raise RadioError(f"lo, hi: a P25 radio ID is at most {P25_ID_MAX}")
        if lo < 1 or hi < lo:
            raise RadioError("lo, hi: lo at least 1, hi at least lo")
        if hi - lo >= RANGE_SPAN_MAX:
            raise RadioError(f"lo, hi: at most {RANGE_SPAN_MAX:,} IDs in one range")
        out = {}
        for k, n in (("label", 60), ("notes", 300)):
            v = body.get(k)
            if v is not None and not isinstance(v, str):
                raise RadioError(f"{k}: text")
            v = " ".join((v or "").split())
            if len(v) > n:
                raise RadioError(f"{k}: at most {n} characters")
            out[k] = v
        if not out["label"]:
            raise RadioError("label: what to call the radios in it")
        rid = body.get("id")
        old = None
        if rid not in (None, ""):
            old = next((r for r in self.ranges() if str(r["id"]) == str(rid)), None)
            if old is None or old["system"] != system:
                raise RadioError(f"no {system} range {rid}")
        now = self.clock()
        new = {"lo": lo, "hi": hi, **out}
        changed = False
        with self.store.tx() as db:
            # the overlap looked for in the same transaction as the write: two admins saving at once never both pass
            clash = db.execute("SELECT lo, hi, label FROM radio_ranges WHERE system = ? AND id != ? AND lo <= ? AND ? <= hi "
                               "ORDER BY lo LIMIT 1", (system, old["id"] if old else -1, hi, lo)).fetchone()
            if clash:
                raise RadioError(f"lo, hi: overlaps {clash['lo']}–{clash['hi']} ({clash['label']}): ranges never overlap")
            if old is None:
                cur = db.execute("INSERT INTO radio_ranges (system, lo, hi, label, notes, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (system, lo, hi, out["label"], out["notes"], now))
                rid = cur.lastrowid
                audit(db, now, operator, "radios", f"{system}:{lo}-{hi}", "", f"range · {out['label']}")
            else:
                ch = {k: v for k, v in new.items() if old[k] != v}
                if ch:
                    db.execute(f"UPDATE radio_ranges SET {', '.join(f'{k} = ?' for k in ch)}, updated_at = ? WHERE id = ?",
                               (*ch.values(), now, old["id"]))
                    for k, v in ch.items():
                        audit(db, now, operator, "radios", f"{system}:{old['lo']}-{old['hi']}/{k}", str(old[k]), str(v))
                rid = old["id"]
                changed = bool(set(ch) & {"label", "lo", "hi"})     # (its notes alone: no row's label moves)
        self._reload()
        if old is None or changed:
            self._changed(None)
        return next(r for r in self.ranges() if r["id"] == rid)

    def delete_range(self, range_id, operator: str = "") -> None:
        old = next((r for r in self.ranges() if str(r["id"]) == str(range_id)), None)
        if old is None:
            raise RadioError(f"no range {range_id}")
        now = self.clock()
        with self.store.tx() as db:
            db.execute("DELETE FROM radio_ranges WHERE id = ?", (old["id"],))
            audit(db, now, operator, "radios", f"{old['system']}:{old['lo']}-{old['hi']}", f"range · {old['label']}", "")
        self._reload()
        self._changed(None)

    @staticmethod
    def _describe(f: dict) -> str:
        hint = {0: "no hint", 1: "hint"}.get(f.get("hint"), "")        # (its speech-to-text switch, when set)
        return " · ".join(x for x in (f.get("unit") or "no unit", f.get("label", ""), f.get("source", ""), hint) if x)

    def log(self, limit: int = 100) -> list[dict]:
        return audit_log(self.store, "radios", limit)

    def public(self) -> dict:
        return {"radios": self.rows(), "conflicts": self.plan["conflicts"], "unfit": self.plan["unfit"],
                "log": self.log(), "seed": {"file": self.seed_path.name, "version": self.plan["version"]},
                "units": [{"name": u["name"], "kind": u["kind"], "pcfd": is_pcfd(u), "department": u["department"]}
                          for u in self.units if u["board"]],
                "sources": list(SOURCES), "systems": list(SYSTEMS), "ranges": self.ranges(),
                "other_systems": dict(OTHER_P25)}
