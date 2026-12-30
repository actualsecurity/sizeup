"""The list of plugged-in dongles when a serial can't be read for a moment (#1633): the hub said a dongle was unplugged
while its receiver ran on. Invented serials; a stand-in librtlsdr."""

from __future__ import annotations

import pytest

from sizeup.radio import sdr


class Lib:
    """librtlsdr's two calls. at: the dongles in index order; bad: serials whose strings fail (how often: -1 = always)."""

    def __init__(self, *at):
        self.at, self.bad, self.asked = list(at), {}, 0

    def rtlsdr_get_device_count(self):
        return len(self.at)

    def rtlsdr_get_device_usb_strings(self, i, m, p, s):
        self.asked += 1
        left = self.bad.get(self.at[i], 0)
        if left:
            self.bad[self.at[i]] = left - 1
            return -1
        p.value, s.value = b"Blog V4", self.at[i].encode()
        return 0


@pytest.fixture
def usb(monkeypatch):
    lib, clock = Lib("11110001", "11110002", "11110003"), [100.0]
    monkeypatch.setattr(sdr, "_load", lambda rtl_fm="": lib)
    monkeypatch.setattr(sdr, "_cache", (0.0, []))
    monkeypatch.setattr(sdr, "_read", {})
    monkeypatch.setattr(sdr, "time", type("T", (), {"monotonic": staticmethod(lambda: clock[0]),
                                                    "sleep": staticmethod(lambda s: clock.__setitem__(0, clock[0] + s))}))
    lib.clock = clock

    def look(after=sdr.CACHE_S + 0.1, **k):
        clock[0] += after
        return [(i, s) for i, _p, s in sdr.devices(**k)]
    lib.look = look
    assert look() == [(0, "11110001"), (1, "11110002"), (2, "11110003")]
    return lib


ALL = [(0, "11110001"), (1, "11110002"), (2, "11110003")]


def test_a_serial_that_fails_once_is_read_again(usb):
    usb.bad = {"11110002": 1}
    assert usb.look(fresh=True) == ALL


def test_a_dongle_still_counted_but_unread_for_seconds_is_still_plugged_in(usb):
    usb.bad = {"11110002": -1}
    assert usb.look() == ALL and usb.look() == ALL
    assert usb.look(fresh=True) == [ALL[0], ALL[2]]        # nothing is opened by a remembered index
    assert usb.look(0.0) == ALL                            # and that look doesn't take it out of the list
    assert sdr.lookup("11110002") == (None, "")
    usb.bad = {}
    assert usb.look() == ALL and sdr.lookup("11110002") == (1, "")


def test_a_dongle_pulled_out_is_gone_at_the_next_look(usb):
    usb.at.remove("11110002")
    assert usb.look() == [(0, "11110001"), (1, "11110003")]
    usb.at.append("11110002")                              # back, but unreadable: not taken for the one it was
    usb.bad = {"11110002": -1}
    assert usb.look() == [(0, "11110001"), (1, "11110003")]


def test_one_pulled_out_while_another_is_unread_is_not_hidden(usb):
    usb.at.remove("11110001")
    usb.bad = {"11110002": -1}
    assert usb.look() == [(1, "11110003")]


def test_a_dongle_unread_for_long_is_reported(usb):
    usb.bad = {"11110002": -1}
    n = 0
    while len(usb.look()) == 3:
        n += 1
        assert n < 20
    assert 5 <= n <= 10                                    # about KEEP_S
    t = usb.clock[0]
    assert len(usb.look(3.5)) == 2 and usb.clock[0] == t + 3.5      # and not waited for from then on


def test_a_dongle_that_can_never_be_read_is_not_waited_for(usb):
    usb.at.append("locked")
    usb.bad = {"locked": -1}
    was, t = usb.asked, usb.clock[0]
    assert usb.look(3.5) == ALL and usb.asked == was + 4 and usb.clock[0] == t + 3.5
