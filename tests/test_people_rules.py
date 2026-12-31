"""static/people-rules.js, run with node: who is shown without a driver (#1678). Invented data."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "sizeup" / "web" / "static"
NODE = shutil.which("node") or ("/opt/homebrew/bin/node" if os.path.exists("/opt/homebrew/bin/node") else None)
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def rules(js: str):
    r = subprocess.run([NODE, "-e", f"const R = require({json.dumps(str(STATIC / 'people-rules.js'))});\n{js}"],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def a(rig, crew=False, status="responding"):
    return {"rig": rig, "status": status, **({"crew": True} if crew else {})}


def test_a_rig_has_a_driver_when_somebody_coming_on_it_is_not_crew():
    calls = [[a("E91"), a("E91", True)],                      # driven
             [a("E91", True)],                                # one crew member alone, also the first
             [a("E91", True), a("E91", status="not_coming")], # the driver isn't coming
             [a("E91", True, "arrived"), a("R92"), a(None)],
             [a("E91"), a("R92")],                            # a hub from before `crew`
             []]
    out = rules(f"console.log(JSON.stringify({json.dumps(calls)}.map((c) => [...R.noDriver(c)])))")
    assert out == [[], ["E91"], ["E91"], ["E91"], [], []]


def test_a_driving_qualification_and_no_rig_ticked():
    quals = [{"id": "ecc", "driver": True}, {"id": "emt", "driver": False}]
    cases = [(["ecc"], None), (["ecc"], []), (["ecc"], ["E91"]), (["ecc"], ["E99"]), (["emt"], []), ([], []), (None, None)]
    out = rules(f"""console.log(JSON.stringify({json.dumps(cases)}.map(([held, listed]) =>
      R.drivesNone({json.dumps(quals)}, held, listed, ["E91"]))))""")
    assert out == [True, True, False, True, False, False, False]       # (E99: not one that can be given)
