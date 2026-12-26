"""Limits on a picture's structure (sizeup/docfiles.py) and on the map cells of one box (sizeup/cad/preplan.py,
footprints.py). Pictures made here; points invented."""
from __future__ import annotations

import io
import struct
import tracemalloc
import zlib

import pytest

from sizeup import docfiles
from sizeup.cad import preplan
from sizeup.cad.footprints import Grid
from tests.test_cad import make_cad
from tests.test_preplan_docs import jpeg_with_gps, png, png_chunk


def picture(fmt: str, size=(640, 480), mode="RGB", **how) -> bytes:
    Image = pytest.importorskip("PIL.Image")
    im = Image.effect_noise(size, 40).convert(mode)
    buf = io.BytesIO()
    im.save(buf, fmt, **how)
    return buf.getvalue()


def same_pixels(a: bytes, b: bytes) -> bool:
    Image = pytest.importorskip("PIL.Image")
    return Image.open(io.BytesIO(a)).tobytes() == Image.open(io.BytesIO(b)).tobytes()


@pytest.mark.parametrize("how", [{}, {"progressive": True}, {"progressive": True, "optimize": True}, {"restart_marker_blocks": 1},
                                 {"restart_marker_rows": 1, "progressive": True}, {"quality": 100, "subsampling": 0},
                                 {"icc_profile": b"p" * 300_000}, {"dpi": (300, 300)}])
def test_ordinary_jpegs_go_through_with_the_same_pixels(how):
    data = picture("JPEG", **how)
    clean, w, h = docfiles.clean_jpeg(data)
    assert (w, h) == (640, 480) and same_pixels(clean, data) and isinstance(clean, bytes)


@pytest.mark.parametrize("mode", ["L", "CMYK"])
def test_grey_and_print_jpegs_go_through(mode):
    data = picture("JPEG", mode=mode)
    assert same_pixels(docfiles.clean_jpeg(data)[0], data)


@pytest.mark.parametrize("fmt,mode,size", [("JPEG", "L", (10_000, 7_000)), ("PNG", "L", (10_000, 7_000)),
                                           ("PNG", "RGB", (2_000, 1_500)), ("PNG", "P", (640, 480))])
def test_a_large_plan_goes_through(fmt, mode, size):
    data = picture(fmt, size, mode)
    assert docfiles.clean_image(data, "image/jpeg" if fmt == "JPEG" else "image/png")[1:] == size


def test_fill_bytes_and_what_follows_the_end_are_dropped_as_before():
    data = jpeg_with_gps(orientation=1)
    clean = docfiles.clean_jpeg(data)[0]
    assert docfiles.clean_jpeg(data[:2] + b"\xff" * 50 + data[2:])[0] == clean
    assert b"ExampleCam" not in clean and clean.endswith(b"\xff\xd9")


@pytest.mark.parametrize("marker", [b"\xff\xd0", b"\xff\xd7", b"\xff\x01", b"\xff\xd8"])
def test_a_marker_that_belongs_inside_a_scan_is_refused_outside_one(marker):
    data = jpeg_with_gps()
    with pytest.raises(docfiles.Refused):
        docfiles.clean_jpeg(data[:2] + marker + data[2:])


def test_a_picture_in_more_parts_than_the_limit_is_refused(monkeypatch):
    monkeypatch.setattr(docfiles, "MAX_SEGMENTS", 30)
    monkeypatch.setattr(docfiles, "MAX_CHUNKS", 30)
    data = jpeg_with_gps()
    comment = b"\xff\xfe" + struct.pack(">H", 2)
    with pytest.raises(docfiles.Refused, match="too many parts"):
        docfiles.clean_jpeg(data[:2] + comment * 40 + data[2:])
    with pytest.raises(docfiles.Refused, match="too many parts"):
        docfiles.clean_png(png(extra=png_chunk(b"tEXt", b"") * 40))
    assert docfiles.clean_png(png(extra=png_chunk(b"tEXt", b"") * 5))[0] == png()


def test_cleaning_takes_little_more_than_the_file():
    scan = picture("JPEG", (3_000, 2_000), quality=95)
    tracemalloc.start()
    try:
        docfiles.clean_jpeg(scan)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(scan) > 1_000_000 and peak < len(scan) * 1.3, (peak, len(scan))


def test_a_damaged_chunk_is_still_refused():
    data = png()
    bad = data[:-13] + bytes((data[-13] ^ 1,)) + data[-12:]                 # the last byte of the IDAT's CRC
    assert zlib and bad != data
    with pytest.raises(docfiles.Refused, match="damaged"):
        docfiles.clean_png(bad)


def test_a_box_has_at_most_so_many_cells():
    assert len(preplan.cells(-73.70, 41.00, -73.65, 41.05)) < preplan.MAX_CELLS          # the widest the layer asks
    for box in ((-1e12, 89.9999, 1e12, 90.0), (-180, -90, 180, 90), (float("-inf"), 0, 0, 0), (float("nan"), 0, 0, 0)):
        assert preplan.cells(*box) == []


def test_a_grid_answers_a_very_wide_box_from_what_is_filled():
    grid = Grid(0.002)
    for i in range(5):
        grid.add((i * 0.01, 1.0, i * 0.01 + 0.001, 1.001), i)
    assert grid.query((-1e12, 0.9, 1e12, 1.1)) == [0, 1, 2, 3, 4]
    assert grid.query((0.0, 1.0, 0.001, 1.001)) == [0] and grid.query((5, 5, 6, 6)) == []


def test_a_point_at_the_end_of_the_world_reads_nothing():
    cad = make_cad()
    at = {"bldg_key": "", "lat": 90.0, "lon": 0.0}
    assert cad.preplan.for_incident(at) == [] and cad.preplan_docs.for_incident(at, "admin") == []
