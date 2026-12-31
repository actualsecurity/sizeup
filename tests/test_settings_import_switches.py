"""A settings file made here goes back in, whichever of the dispatch section's switches is off. Invented data only."""
import json

import pytest

from sizeup.cad.store import CadError
from sizeup.cad.service import Cad, Settings

SWITCHES = {"full_department": "full_dept_rigs", "test_pages": "test_pages_quiet", "radio_responding": "talking_on",
            "radio_onscene": "talking_onscene_on"}


@pytest.fixture
def cad():
    return Cad(Settings(), log=lambda m: None)


@pytest.mark.parametrize("key", SWITCHES)
def test_a_switch_that_is_off_is_exported_and_imported(cad, key):
    cad.settings.post("dispatch", {"action": "set", "key": key, "value": False})
    doc = json.loads(json.dumps(cad.settings.export()))
    assert doc["overrides"]["dispatch"][key] is False
    cad.settings.post("dispatch", {"action": "set", "key": key, "value": True})
    cad.settings.post("import", {"action": "dry_run", "settings": doc})
    assert getattr(cad, SWITCHES[key]) is True
    cad.settings.post("import", {"action": "apply", "settings": doc})
    assert getattr(cad, SWITCHES[key]) is False


@pytest.mark.parametrize("key", [*SWITCHES, "weather_speak"])
def test_only_true_or_false_is_taken(cad, key):
    doc = cad.settings.export()
    doc["overrides"]["dispatch"] = {key: "off"}
    with pytest.raises(CadError, match=key):
        cad.settings.post("import", {"action": "dry_run", "settings": doc})
