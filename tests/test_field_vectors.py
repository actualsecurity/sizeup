"""One list of cases (tests/fixtures/field_vectors.json: invented values) for the apartment / suite and phone checks, run
against the server's validators (sizeup/addrunit.py, sizeup/phone.py: the source of truth) and the console's as-you-type
copies (static/fieldcheck.js), so the two can't drift."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from sizeup import addrunit, phone

HERE = Path(__file__).parent
VECTORS = json.loads((HERE / "fixtures" / "field_vectors.json").read_text())
FIELDCHECK = HERE.parent / "sizeup" / "web" / "static" / "fieldcheck.js"
NODE = shutil.which("node") or shutil.which("node", path="/opt/homebrew/bin:/usr/local/bin")


@pytest.mark.parametrize("text,want", VECTORS["unit"])
def test_server_unit(text, want):
    if want is None:
        with pytest.raises(addrunit.UnitError, match="^unit: "):
            addrunit.normalize(text)
    else:
        assert addrunit.normalize(text) == want
        assert addrunit.normalize(want) == want                # stored form is stable


@pytest.mark.parametrize("text,want", VECTORS["phone"])
def test_server_phone(text, want):
    if want is None:
        with pytest.raises(phone.PhoneError, match="^phone: "):
            phone.normalize(text)
    else:
        assert phone.normalize(text) == want
        assert phone.normalize(want) == want                   # stored form is stable


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_the_console_copy_agrees_with_the_server():
    script = (
        "const fs=require('fs');global.window={};require(process.argv[1]);const F=window.FieldCheck;"
        "const v=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));const bad=[];"
        "for(const [k,fn] of [['unit',F.unit],['phone',F.phone]]){for(const [t,w] of v[k]){let got=null;"
        "try{got=fn(t)}catch(e){if(!e.message.startsWith(k+': '))bad.push([k,t,'message',e.message])}"
        "if(got!==w)bad.push([k,t,w,got])}}"
        "if(F.showPhone('+15555550123 x45')!=='(555) 555-0123 x45'||F.showPhone('junk')!=='junk')bad.push('show');"
        "console.log(JSON.stringify(bad));")
    r = subprocess.run([NODE, "-e", script, str(FIELDCHECK), str(HERE / "fixtures" / "field_vectors.json")],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == []


FORMAT_CASES = [                                    # (raw, shown, over?)  invented 555 numbers
    ("", "", False), ("2", "(2", False), ("203", "(203", False), ("2034", "(203) 4", False),
    ("203455", "(203) 455", False), ("2034555", "(203) 455-5", False), ("2034555555", "(203) 455-5555", False),
    ("1", "", False), ("+1 203.455.5555", "(203) 455-5555", False), ("1-203-455-5555", "(203) 455-5555", False),
    ("(203) 455-5555", "(203) 455-5555", False), ("203 455 5555 ext. 123", "(203) 455-5555 x123", False),
    ("2034555555 #45", "(203) 455-5555 x45", False), ("2034555555x", "(203) 455-5555 x", False),
    ("203455555 x", "(203) 455-555", False),            # no marker before 10 digits: x is ignored
    ("20345555555555", "(203) 455-5555", True), ("2034555555 x1234567", "(203) 455-5555 x123456", True),
    ("abc", "", False),
]


@pytest.mark.skipif(not NODE, reason="node not installed")
def test_the_console_phone_formatter():
    script = ("global.window={};require(process.argv[1]);const F=window.FieldCheck;"
              "console.log(JSON.stringify(JSON.parse(process.argv[2]).map(([r])=>{const f=F.formatPhone(r);"
              "return [f.text,!!f.over,F.formatPhone(f.text).text]})));")
    r = subprocess.run([NODE, "-e", script, str(FIELDCHECK), json.dumps(FORMAT_CASES)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    for (raw, shown, over), (text, flagged, again) in zip(FORMAT_CASES, json.loads(r.stdout)):
        assert (text, flagged) == (shown, over), raw
        assert again == text, raw                    # formatting twice changes nothing
    f = json.loads(subprocess.run([NODE, "-e", "global.window={};require(process.argv[1]);console.log(JSON.stringify("
                                   "window.FieldCheck.formatPhone('(203 455',4)))", str(FIELDCHECK)],
                                  capture_output=True, text=True, timeout=60).stdout)
    assert f["text"] == "(203) 455" and f["caret"] == 4
