from sizeup.radio import trunkrecd as sl


def _proc(root, pid, comm, argv0, jiffies, raw=False):
    d = root / str(pid)
    d.mkdir(exist_ok=True)
    (d / "comm").write_text(comm + "\n")
    (d / "cmdline").write_bytes(argv0.encode() + (b"\0" if raw else b"\0--x\0"))
    # pid (comm) S ppid ... utime=field 14, stime=field 15
    f = ["S"] + ["0"] * 10 + [str(jiffies[0]), str(jiffies[1])] + ["0"] * 10
    (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(f))


def _stat(root, idle, busy):
    (root / "stat").write_text(f"cpu {busy} 0 0 {idle} 0 0 0 0 0 0\n")


def test_cpu_shares_delta():
    assert sl.cpu_shares({1: 100, 2: 50}, {1: 700, 2: 50, 3: 999}, 60, 100) == 10.0   # 600 jiffies / 60 s / 100 Hz
    assert sl.cpu_shares({1: 100}, {1: 100}, 60, 100) == 0.0
    assert sl.cpu_shares({1: 500}, {1: 100}, 60, 100) == 0.0                           # a counter going back
    assert sl.cpu_shares({}, {1: 100}, 0, 100) == 0.0


def test_scan_groups(tmp_path):
    _proc(tmp_path, 10, "trunk-recorder", "/usr/bin/trunk-recorder", (30, 12))
    _proc(tmp_path, 11, "whisper-server", "/opt/w/whisper-server", (5, 5))
    _proc(tmp_path, 12, "python3", "/usr/bin/python3", (1, 1))
    _proc(tmp_path, 13, "bash", "/bin/bash", (1, 1))
    _proc(tmp_path, 14, "python", "/opt/sizeup/current/venv/bin/python\0-m\0sizeup\0--config\0/etc/x", (7, 3), raw=True)
    _proc(tmp_path, 15, "python", "/usr/bin/python3\0-m\0other", (9, 9), raw=True)
    _proc(tmp_path, 16, "rtl_fm", "rtl_fm", (2, 1))
    _proc(tmp_path, 17, "rtl_fm", "/usr/bin/rtl_fm", (1, 1))
    s = sl.scan(str(tmp_path), me=12)
    assert s == {"trunk-recorder": {10: 42}, "whisper": {11: 10}, "station": {14: 10}, "rtl_fm": {16: 3, 17: 2},
                 "supervisor": {12: 2}}
    assert sl.scan(str(tmp_path / "none"))["whisper"] == {}


def test_overrun_counter():
    c = sl.OverrunCount()
    c.line("mrrs", "OOOO[2026-01-01] (error) [mrrs] x")
    c.line("mrrs", "O[2026-01-01] y")
    c.line("mrrs", "[2026-01-01] no O at start OOO")
    c.line("county", "OO[x]")
    assert c.take() == {"mrrs": (5, 2), "county": (2, 1)}
    assert c.take() == {}                                   # hourly reset
    c.line("mrrs", "Opening device")
    c.line("mrrs", "Output OOO")
    c.line("mrrs", "OOO")                                   # a bare burst
    assert c.take() == {"mrrs": (3, 1)}
    c.line("mrrs", "OOO[2026-01-01] (error) x")
    assert c.take() == {"mrrs": (3, 1)}
    c.line("mrrs", "")                                      # nothing, no error
    assert c.take() == {}


def test_line_format():
    t = sl.fmt_line((2.1, 1.95, 1.8), 4, {"trunk-recorder": (182.0, 260.0), "whisper": 35.0, "station": 22.0, "rtl_fm": 12.0, "supervisor": 1.0}, 61.0,
                    (1.2, 7.8), {"mrrs": (41, 12), "county": (17, 6)})
    assert t == ("station load last hour: load 1/5/15 2.10/1.95/1.80 (4 CPUs); CPU trunk-recorder 182% (avg) / max 5-min "
                 "260%, whisper 35%, station 22%, rtl_fm 12%, supervisor 1%, all 61% busy; mem free 1.2 of 7.8 GB; overruns county 17 (6 bursts), "
                 "mrrs 41 (12 bursts)")
    assert sl.fmt_line(None, None, {}, None, None, {}) == "station load last hour: overruns 0"


def test_hourly_line_end_to_end(tmp_path):
    said = []
    over = sl.OverrunCount()
    ll = sl.LoadLine(said.append, proc=str(tmp_path), overruns=over, me=12, hz=100)
    over.line("mrrs", "OOO x")
    t = 0.0
    for i in range(61):
        _proc(tmp_path, 10, "trunk-recorder", "/usr/bin/trunk-recorder", (i * 12000, 0))  # 200%: 12000 jiffies per 60 s at 100 Hz
        _proc(tmp_path, 12, "python3", "/usr/bin/python3", (i * 600, 0))
        _proc(tmp_path, 14, "python", "/v/python\0-m\0sizeup", (i * 3000, 0), raw=True)
        _proc(tmp_path, 16, "rtl_fm", "rtl_fm", (i * 1200, 0))
        _stat(tmp_path, 100 * i, 100 * i)
        ll.tick(t)
        t += 60
    assert len(said) == 1
    assert "trunk-recorder 200% (avg) / max 5-min 200%" in said[0]
    assert "station 50%, rtl_fm 20%, supervisor 10%" in said[0]
    assert "all 50% busy" in said[0]
    assert "overruns mrrs 3 (1 bursts)" in said[0]
    assert ll.series == {} and ll.start == 3600.0


def test_never_raises(tmp_path):
    def boom(m):
        raise RuntimeError("x")
    ll = sl.LoadLine(boom, proc=str(tmp_path / "missing"))
    for t in (0, 60, 3600, 3700):
        ll.tick(float(t))                                  # no /proc, a failing log: nothing raised


def test_a_failing_log_is_not_retried(tmp_path):
    calls = []

    def boom(m):
        calls.append(m)
        raise RuntimeError("x")
    ll = sl.LoadLine(boom, proc=str(tmp_path))
    for t in (0, 3600, 3660, 3720):
        ll.tick(float(t))
    assert len(calls) == 2                                 # the line, then the one error line (also failing)


def test_one_sample_window_is_the_average():
    ll = sl.LoadLine(lambda m: None, proc="/nonexistent", overruns=sl.OverrunCount())
    ll.series = {"trunk-recorder": [100.0]}
    assert "trunk-recorder 100% (avg) / max 5-min 100%" in ll.text()
    ll.series = {"trunk-recorder": [100.0, 300.0]}
    assert "200% (avg) / max 5-min 200%" in ll.text()


def test_a_failing_sample_does_not_hide_the_hourly_line_and_is_said_once_an_hour(monkeypatch, tmp_path):
    """Production: no station load line in 2.5 h and no reason (every error swallowed; a failing sample also kept the
    hourly check from running)."""
    said = []
    ll = sl.LoadLine(said.append, proc=str(tmp_path), overruns=sl.OverrunCount())

    def boom(*a, **k):
        raise RuntimeError("bad /proc")
    monkeypatch.setattr(sl, "scan", boom)
    for i in range(0, 7300, 60):
        ll.tick(float(i))
    errs = [x for x in said if x.startswith("station load: RuntimeError: bad /proc (at ")]
    assert len(errs) == 3 and "test_stationload.py:" in errs[0]
    assert sum(x.startswith("station load last hour:") for x in said) == 2     # the line still comes, hourly


def test_a_failing_text_is_said_once_an_hour(monkeypatch, tmp_path):
    said = []
    ll = sl.LoadLine(said.append, proc=str(tmp_path))
    monkeypatch.setattr(ll, "text", lambda: 1 / 0)
    for i in range(0, 3600 * 3 + 60, 60):
        ll.tick(float(i))
    assert len(said) == 3 and all(x.startswith("station load: ZeroDivisionError: division by zero (at ") for x in said)
