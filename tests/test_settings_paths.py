"""Every "Settings > A > B > C" a string in sizeup/ says names a place Settings has (static/settings.js S_NAV), so a
refusal, a Health line, a push or a hover never sends anyone to a section that is gone. Comments and docstrings are not
read, except that no file may still say "Settings > System"."""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEP = r"\s*(?:>|→|›|&gt;)\s*"

# The System panel's cards (S_NAV `cards`) by their titles, and parts of them a text may name.
CARDS = {"about": [], "aircraft": ["Aircraft area"], "map": ["Map display"], "premise": ["Site notes"],
         "camera": ["Camera wall"], "alarms": ["Emergency alarms"], "records": ["Records"],
         "stt_fix": ["Transcript corrections"], "audit": ["Audit log"], "retention": ["Audio retention"],
         "datafile": ["Data file"], "pushes": ["Push notifications", "Mute alerts"], "hub_errors": ["Hub error alerts"],
         "intel": ["Intel"], "atc": ["ATC talkers"], "backup": ["Backup"], "styleguide": ["Style guide"]}
NOT_OURS = ("Secrets and variables", "Deploy keys", "Accounts")          # GitHub's and Windows' Settings


# The installer restarts the receiver's own service when its file changes, and the P25 radio is off for up to 30 s
# (install-linux.sh tr_sig, adsb_sig): their old texts wait for a real change to the file, then leave this list.
WAIT = ("sizeup/radio/trunkrecd.py", "sizeup/radio/adsbd.py")


def nav() -> list:
    js = (ROOT / "sizeup/web/static/settings.js").read_text()
    body = js[js.index("const S_NAV = [") + len("const S_NAV = "):]
    body = body[:body.index("\n];") + 2]
    body = re.sub(r"([{,]\s*)(\w+):", r'\1"\2":', body)
    return json.loads(re.sub(r",(\s*[\]}])", r"\1", body))


def tree() -> dict:
    """label -> node; a node is {label: node}, or None where a panel has parts of its own (anything may follow)."""
    def node(spec):
        if isinstance(spec, list):
            return {label: node(s) for _, label, s in spec}
        if "cards" not in spec:
            return None
        assert set(spec["cards"]) <= set(CARDS), "a new card: give CARDS its title"
        return {title: None for card in spec["cards"] for title in CARDS[card]}
    groups = {label: node(secs) for _, label, secs in nav()}
    # a section may be named without its group where only one group has it ("Settings > Users")
    names = [name for g in groups.values() for name in g]
    return {**{name: sub for g in groups.values() for name, sub in g.items() if names.count(name) == 1}, **groups}


def wrong(text: str, places: dict) -> list[str]:
    out = []
    for m in re.finditer(r"\bSettings(?=" + SEP + r"\S)", text):
        at, node = m.end(), places
        while node is not None and (sep := re.compile(SEP).match(text, at)):
            at = sep.end()
            rest = text[at:]
            if not rest or rest[0] in "{$<\"'":           # the rest is filled in by the code
                break
            label = next((k for k in sorted(node, key=len, reverse=True)
                          if re.match(re.escape(k) + r"(?![A-Za-z])", rest)), None)
            if label is None:
                if not (node is places and rest.startswith(NOT_OURS)):
                    out.append(" ".join(text[m.start():at + 40].split()))
                break
            at, node = at + len(label), node[label]
    return out


def strings(path: Path) -> list[str]:
    """What a file says, without its comments and docstrings."""
    src = path.read_text()
    if path.suffix == ".py":
        mod = ast.parse(src)
        docs = {id(n.body[0].value) for n in ast.walk(mod)
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        return [n.value for n in ast.walk(mod)
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    if path.suffix == ".js":
        keep = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|/\*.*?\*/|//[^\n]*""", re.S)
        src = keep.sub(lambda m: m.group(1) or "", src)
        return [re.sub(r"""["'`]\s*\+\s*["'`]""", "", src)]
    if path.suffix in (".html", ".css"):
        return [re.sub(r"<!--.*?-->|/\*.*?\*/", "", src, flags=re.S)]
    return []


def test_every_settings_path_in_sizeup_names_a_place_there_is():
    places = tree()
    bad = [f"{p.relative_to(ROOT)}: {w}" for p in sorted((ROOT / "sizeup").rglob("*"))
           if p.suffix in (".py", ".js", ".html", ".css") and str(p.relative_to(ROOT)) not in WAIT for s in strings(p) for w in wrong(s, places)]
    assert not bad, "\n".join(bad)


def test_the_check_knows_a_place_from_one_that_is_gone():
    places = tree()
    for good in ("Settings > Users", "Settings > App > Console > Alerts > Emergency alarms.",
                 "Settings → Platform → Alerts → Pushes (admins)", "Settings > Platform > Alerts > Intel > ATC talkers",
                 "Settings > Lists > Feed types", "Settings > Secrets and variables > Actions"):
        assert wrong(good, places) == [], good
    for bad in ("Settings > System > Alarms", "Settings > Station > Health", "Settings > Radios > Channels",
                "Settings > Platform > Alerts > Push notifications",
                "Settings > App > Console > Alerts > Intel", "Settings > Platform > Storage > Backup"):
        assert wrong(bad, places), bad


def test_nothing_still_says_settings_system():
    files = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout
    old = re.compile(r"Settings" + SEP + r"(?:[#*]\s*)?System\b")
    bad = [f for f in files.split() if not f.startswith("tests/") and (ROOT / f).suffix != ".png"
           and old.search((ROOT / f).read_bytes().decode("utf-8", "ignore"))]
    assert not bad, bad
