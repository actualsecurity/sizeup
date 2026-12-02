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
