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


def test_one_word_short_names_need_a_locative_cue_and_scope(gaz):
    rows = [row("JORDAN STORE"), row("MEDIC RESTAURANT", lat=LAT + 0.0061), row("QUILLTON THEATER", lat=LAT + 0.0081)]
    assert said(gaz, rows, "michael jordan copy that, on the radio") is None
    assert said(gaz, rows, "medic 5 responding to the call") is None
    assert said(gaz, rows, "I'm at Quillton, front exit") is not None
    assert said(gaz, rows, "closer to the Quillton, report of a fight") is not None
    assert said(gaz, rows, "the Quillton is a mess, report of a fight") is None          # no cue


def test_a_short_name_is_said_with_a_possessive_or_plural(gaz):
    rows = [row("QUILLTON'S WHOLESALE CLUB")]
    for text in ("units at Quillton's for a fight", "units at Quillton for a fight", "units near the Quilltons"):
        assert "Wholesale Club" in (said(gaz, rows, text) or ""), text


def test_a_short_name_that_is_a_landmark_elsewhere_is_none(gaz):
    def shorts(rows):
        loc = locator(gaz_rows(gaz, rows))
        loc.places = [*loc.places, {"name": "Quillton", "muni": PC, "lat": LAT + 0.0041, "lon": SAMPLE + 0.0002,
                                    "category": "park", "words": ["quillton"], "key": ["quillton"]}]
        loc._landmark_names = None
        return [p for p in loc.locals() if p.get("short")]
    assert shorts([row("QUILLTON THEATER")])                                  # the landmark is this very place
    assert not shorts([row("QUILLTON THEATER", lat=LAT + 0.0141)])           # a landmark of the name ~1 km away


def test_the_short_names_build_is_not_quadratic(gaz):
    """The build scales about linearly: 4x the places costs well under 9x the CPU (quadratic would be ~16x). A ratio, best
    of 3 each, never a wall-clock bound: a loaded CI runner slows both sizes alike (main's CI, 1.12 s against 1.0 s)."""
    import time

    def rows(n):
        return [row(f"ZQ{chr(97 + i % 26)}{chr(97 + i // 26 % 26)}{chr(97 + i // 676)}ton THEATER",
                    lat=LAT + 0.001 * (i % 70), lon=SAMPLE + 0.001 * (i // 70)) for i in range(n)]

    def cost(n):
        best, loc = None, None
        for _ in range(3):
            loc = locator(gaz_rows(gaz, rows(n)))
            t = time.process_time()
            loc.locals()
            took = time.process_time() - t
            best = took if best is None else min(best, took)
        return max(best, 0.005), loc            # (a floor: a too-fast small build never makes the ratio noise)

    small, _ = cost(1000)
    big, loc = cost(4000)
    assert big / small < 9.0, (small, big)
    assert loc.short_stats[0] > 3000


def test_a_trial_build_leaves_the_stats(gaz):
    loc = locator(gaz_rows(gaz, [row("QUILLTON THEATER")]))
    loc.locals()
    assert loc.short_stats == (1, 0)
    loc.local_said("at quillton", rows=[row("ZORBEL CLUB"), row("ZORBEL INC", lat=LAT + 0.02)])
    assert loc.short_stats == (1, 0)


def test_by_is_no_cue_followed_by_a_name_never_places():
    """"followed by <name> units" is no location: "by" is not a cue for a one-word short name (review of #1012)."""
    from sizeup.geo import pagegeo
    assert ("by",) not in pagegeo.SHORT_CUES
