"""A common place's short name (sizeup/geo/pagegeo.py PageLocator._short_names): "QUILLTON WHOLESALE CLUB" heard as "at
Quillton". Invented names and points only."""

from __future__ import annotations

import pytest

from sizeup.geo.pagegeo import locate_page, locator, set_local_source
from tests.test_common_places import LAT, PC, SAMPLE, gaz  # noqa: F401  (the fixture)

OURS = ["Port Chester FD"]
M = 0.00001                      # degrees of longitude ~ 0.84 m at this latitude


def row(name, lon=SAMPLE + 0.0002, lat=LAT + 0.0041, aliases=()):
    return {"name": name, "label": name.title(), "lat": lat, "lon": lon, "muni": PC, "aliases": list(aliases)}


def gaz_rows(gaz, rows):
    set_local_source(gaz, lambda: rows)
    return gaz


def said(gaz, rows, text):
    set_local_source(gaz, lambda: rows)
    g = locate_page(gaz, text, OURS)
    return g.best.match.label if g.best else None


def test_a_wholesale_club_is_said_by_its_short_name(gaz):
    rows = [row("QUILLTON WHOLESALE CLUB")]
    assert said(gaz, rows, "respond to the Quillton Wholesale Club for an alarm") == "Quillton Wholesale Club, Port Chester"
    assert said(gaz, rows, "units at Quillton for a fight") == "Quillton Wholesale Club, Port Chester"
    assert said(gaz, [row("RESTAURANT - QUILLTON INC")], "units at Quillton for a fight") is not None


def test_entries_at_one_site_share_a_short_name(gaz):
    rows = [row("QUILLTON THEATER", SAMPLE + 0.0002 + i * 40 * M) for i in range(3)]     # ~34 m apart
    assert said(gaz, rows, "units near the Quillton for a fight") is not None


def test_a_short_name_at_two_places_is_none(gaz):
    rows = [row("QUILLTON THEATER"), row("QUILLTON JEWELERS", lat=LAT + 0.0041 + 0.018)]      # ~2 km apart
    assert said(gaz, rows, "units at Quillton for a fight") is None
    assert said(gaz, [row("QUILLTON THEATER")], "units at Quillton for a fight") is not None


def test_shared_short_names_far_apart_are_counted_dropped(gaz):
    set_local_source(gaz, lambda: [row("QUILLTON THEATER"), row("QUILLTON INC", lat=LAT + 0.02), row("ZORBEL CLUB")])
    loc = locator(gaz)
    loc.locals()
    assert loc.short_stats == (1, 2)


@pytest.mark.parametrize("name", ["SERVICE STATION WHOLESALE CLUB", "COMMUNITY THEATER", "SAMPLE THEATER",
                                  "CAR THEATER", "PORT CHESTER RESTAURANT"])
def test_a_common_street_town_or_radio_word_is_no_short_name(gaz, name):
    # "sample" is a street here, "community" a common word, "car" a radio word, "port chester" a town
    set_local_source(gaz, lambda: [row(name)])
    loc = locator(gaz)
    assert not [p for p in loc.locals() if p.get("short")]


def test_an_alias_or_a_full_name_is_never_shadowed(gaz):
    rows = [row("QUILLTON THEATER", aliases=["QUILLTON"])]                   # an admin's alias is the name already
    assert not [p for p in locator(gaz_rows(gaz, rows)).locals() if p.get("short")]
    rows = [row("QUILLTON THEATER"), row("QUILLTON", lat=LAT + 0.0141)]       # another place's full name
    assert not [p for p in locator(gaz_rows(gaz, rows)).locals() if p.get("short")]
