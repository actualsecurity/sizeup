"""HubApp.stop stops the writers to cad.sqlite that App.stop() stops too (address history, radio log)."""
from sizeup.cloud import hub as hub_mod


def test_stop_steps_include_the_address_history_and_radio_log():
    import inspect
    src = inspect.getsource(hub_mod.HubApp.stop)
    assert "self.cad.addrs.stop" in src and "self.cad.radiolog.stop" in src
