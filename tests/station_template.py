"""deploy/station/config.station.toml is what a NEW station starts from (no id, name or place of its own, dongles Off).
first_station() is the first station's config as the installer made it before that split: what an installed station has
in /etc/sizeup/config.toml, for the tests of its one-time config updates."""

from __future__ import annotations

from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "deploy" / "station" / "config.station.toml"

STATION = '''[station]
id = "pcfd-hq"                     # the hub keys this station's token, history and outbox on it: never change it
name = "Port Chester FD South End"  # shown in Settings, health and alerts
# Where the station PC and its antennas are: the South End firehouse, 51-53 Grace Church St (#271), not HQ. Our ADS-B
# receiver's position (readsb --lat/--lon). Leave out for these defaults.
lat = 40.99600
lon = -73.66453
'''
NAMES = 'sdr_names = { v4 = "V4", adsb = "V3", "00000001" = "V3 #2" }   # names in the web app (by serial)'


def first_station(template: str | None = None) -> str:
    t = TEMPLATE.read_text() if template is None else template
    a, b = t.index("[station]\n"), t.index("# Follow the hub's build by itself")
    t = t[:a] + STATION + t[b:]
    off = "auto_assign = false               # true:"
    assert t.count(off) == 1
    t = t.replace(off, "auto_assign = true                # true:")
    names = [ln for ln in t.splitlines() if ln.startswith("sdr_names = {}")]
    assert len(names) == 1
    return t.replace(names[0], NAMES)
