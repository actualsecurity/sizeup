"""The reader of a notice's comments (sizeup/cad/noticeread.py): what is out and until when. Invented wordings."""
from __future__ import annotations

import random
import string
from datetime import datetime

import pytest

from sizeup.cad import noticeread
from sizeup.tz import TZ


def at(month, day, hour=0, minute=0, year=2027, fold=0):
    return datetime(year, month, day, hour, minute, tzinfo=TZ, fold=fold).timestamp()


SAID = at(3, 1, 14, 0)                         # a Monday, 14:00


def read(*comments, said=SAID):
    return noticeread.read([(said + 60 * i, c) for i, c in enumerate(comments)], TZ)


@pytest.mark.parametrize("text, what, until", [
    ("~ALARM OFFLINE UNTIL 1800HRS", "Alarm offline", at(3, 1, 18)),
    ("SYSTEM OFFLINE UNTIL 1800 HRSZS", "System offline", at(3, 1, 18)),
    ("OFFLINE UNTIL 1500", "Offline", at(3, 1, 15)),
    ("alarm off line till 18:00", "Alarm offline", at(3, 1, 18)),
    ("ALARM OFF-LINE TIL 6PM", "Alarm offline", at(3, 1, 18)),
    ("ALARM OFFLINE THRU 6 PM", "Alarm offline", at(3, 1, 18)),
    ("ALARM OFFLINE THROUGH 6:30 P.M.", "Alarm offline", at(3, 1, 18, 30)),
    ("ALARM OFFLINE UNTIL APPROX 1600 HRS", "Alarm offline", at(3, 1, 16)),
    ("ALARM OFFLINE UNTIL 0900", "Alarm offline", at(3, 2, 9)),                  # earlier: the next day
    ("ALARM OFFLINE UNTIL 1400", "Alarm offline", at(3, 2, 14)),                 # this minute: the next day
    ("ALARM OFFLINE UNTIL MIDNIGHT", "Alarm offline", at(3, 2, 0)),
    ("ALARM OFFLINE UNTIL NOON", "Alarm offline", at(3, 2, 12)),
    ("ALARM OFFLINE UNTIL TOMORROW 0800", "Alarm offline", at(3, 2, 8)),
    ("ALARM OFFLINE UNTIL 0800 TOMORROW", "Alarm offline", at(3, 2, 8)),
    ("ALARM OFFLINE UNTIL TOMORROW", "Alarm offline", at(3, 2, 23, 59)),
    ("ALARM OFFLINE UNTIL FRIDAY", "Alarm offline", at(3, 5, 23, 59)),
    ("ALARM OFFLINE UNTIL FRI AT 1700", "Alarm offline", at(3, 5, 17)),
    ("ALARM OFFLINE UNTIL MONDAY 0800", "Alarm offline", at(3, 8, 8)),
    ("ALARM OFFLINE UNTIL 3/12", "Alarm offline", at(3, 12, 23, 59)),
    ("ALARM OFFLINE UNTIL 3/12 0800", "Alarm offline", at(3, 12, 8)),
    ("ALARM OFFLINE UNTIL 0800 ON 3/12/27", "Alarm offline", at(3, 12, 8)),
    ("SPRINKLER SYSTEM SHUT DOWN UNTIL 1700HRS", "Sprinkler offline", at(3, 1, 17)),
    ("ALARM PANEL OUT OF SERVICE UNTIL 1700", "Alarm offline", at(3, 1, 17)),
    ("ALARM ON TEST UNTIL 1600", "Alarm on test", at(3, 1, 16)),
    ("E99 IS COVERING SAMPLEVILLE AND EXAMPLETON UNTIL 2300", "Coverage", at(3, 1, 23)),
    ("ALARM WILL BE BACK ONLINE AT 1700, OFFLINE NOW", "Alarm offline", at(3, 1, 17)),
    ("ALARM OFFLINE, WILL BE BACK IN SERVICE BY 1700", "Alarm offline", at(3, 1, 17)),
])
def test_an_end_time_is_read(text, what, until):
    got = read(text)
    assert (got.what, got.until, got.open_ended, got.ended) == (what, until, False, False)


@pytest.mark.parametrize("text, what", [
    ("ALARM ON TEST", "Alarm on test"),
    ("ALARM TESTING TAKEN OFFLINE", "Alarm offline"),
    ("UNABLE TO RESET, OFFLINE", "Offline"),
    ("SYSTEM PLACED ON TEST", "System on test"),
    ("ALARM OFFLINE UNTIL FURTHER NOTICE", "Alarm offline"),
    ("ALARM OFFLINE UFN", "Alarm offline"),
    ("ALARM OFFLINE UNTIL REPAIRS ARE MADE", "Alarm offline"),
    ("ALARM OFFLINE UNTIL BACK IN SERVICE", "Alarm offline"),
    ("ALARM OFFLINE SHOULD BE FOR A COUPLE HRS", "Alarm offline"),
    ("ALARM OFFLINE, NOT BACK ONLINE YET", "Alarm offline"),
])
def test_offline_with_no_end_time(text, what):
    got = read(text)
    assert (got.what, got.until, got.open_ended, got.ended) == (what, None, True, False)


@pytest.mark.parametrize("text", [
    "ALARM OFFLINE UNTIL 6",
    "ALARM OFFLINE UNTIL 6:00",
    "ALARM OFFLINE UNTIL 600",
    "ALARM OFFLINE UNTIL 6 HRS",
    "ALARM OFFLINE UNTIL 1500-1600",
    "ALARM OFFLINE UNTIL 3 OR 4 PM",
    "ALARM OFFLINE UNTIL 6ISH",
    "ALARM OFFLINE UNTIL MORNING",
    "ALARM OFFLINE UNTIL TONIGHT",
    "ALARM OFFLINE UNTIL END OF DAY",
    "ALARM OFFLINE UNTIL NEXT WEEK",
    "ALARM OFFLINE THROUGH THE WEEKEND",
    "ALARM OFFLINE UNTIL 2575",
    "ALARM OFFLINE UNTIL 13/45",
    "ALARM OFFLINE UNTIL 2/30",
    "ALARM OFFLINE UNTIL 2/15",                 # past: next year, over 30 days
    "ALARM OFFLINE UNTIL 6/1",                  # over 30 days
])
def test_offline_with_a_time_that_cannot_be_settled_is_up_with_no_end(text):
    got = read(text)
    assert got.until is None and got.open_ended and not got.ended and got.what == "Alarm offline"


@pytest.mark.parametrize("text", ["ALARM OFFLINE FOR A COUPLE HRS", "OFFLINE UNTIL MORNING"])
def test_more_of_the_same(text):
    assert read(text).open_ended


@pytest.mark.parametrize("text", ["ROAD CLOSED UNTIL MORNING", "CREW THERE UNTIL 6", "E99 IS COVERING SAMPLEVILLE UNTIL 6"])
def test_nothing_vague_stays_up_without_offline_test_or_shut_words(text):
    got = read(text)
    assert got is None or (got.until is None and not got.open_ended)


# -- any clear "until", whatever it is about, named only when the words say it ----------------------------------------------

@pytest.mark.parametrize("text, what, until", [
    ("ACME GAS VENTING UNTIL 1430HRS", "Gas / utility work", at(3, 1, 14, 30)),
    ("UTILITY WORK UNTIL 1800", "Gas / utility work", at(3, 1, 18)),
    ("ROAD CLOSED UNTIL 1800", "Road closure", at(3, 1, 18)),
    ("HYD 12 OOS UNTIL 1800", "Hydrants OOS", at(3, 1, 18)),
    ("WATER SHUT OFF TILL 5PM", "Water main", at(3, 1, 17)),
    ("COMPANY DRILL UNTIL 2100", "Drill / training", at(3, 1, 21)),
    ("ROAD CLOSED FOR WATER MAIN BREAK UNTIL 1800", "Notice", at(3, 1, 18)),
    ("UNTIL 1800", "", at(3, 1, 18)),
])
def test_any_clear_until_is_read(text, what, until):
    got = read(text)
    assert (got.what, got.until, got.open_ended, got.ended, got.tied) == (what, until, False, False, True)


@pytest.mark.parametrize("text", ["E99 OOS UNTIL 1800", "UNITS COMMITTED UNTIL 1800"])
def test_units_news_is_about_no_building(text):
    assert not read(text).tied


def test_offline_words_later_tie_it_and_name_it():
    got = read("CREW WORKING UNTIL 1600", "ALARM OFFLINE UNTIL 1800")
    assert (got.what, got.until, got.tied) == ("Alarm offline", at(3, 1, 18), True)


@pytest.mark.parametrize("text", ["ALL CLEAR", "ROAD BACK IN SERVICE"])
def test_an_end_word_ends_a_plain_until_unless_it_names_hydrants_or_units(text):
    first = "ROAD CLOSED UNTIL 1800"
    assert read(first, "E99 BACK IN SERVICE").until == at(3, 1, 18)
    assert read(first, "ALL CLEAR").ended


# -- "back in service" about something else --------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "HYDRANT #12 BACK IN SERVICE", "HYDRANTS #1 #2 ALL BACK IN SERVICE", "2399- UNITS BACK IN SERVICE",
    "E99 BACK IN SERVICE", "2399 BACK IN SERVICE", "R99 I/S", "ALL CLEAR ON HYDRANTS", "UNITS ALL CLEAR",
    "HYDRANT 5 CHECKED, E99 BACK IN SERVICE", "ALARM TEST NOTED. E99 BACK IN SERVICE",
])
def test_something_else_back_in_service_does_not_end_an_alarm_notice(text):
    got = read("ALARM OFFLINE UNTIL 1800", text)
    assert (got.ended, got.until, got.what) == (False, at(3, 1, 18), "Alarm offline")
    alone = read(text)
    assert alone is None or not alone.ended                       # ... nor one elsewhere at the address


@pytest.mark.parametrize("text", [
    "ALARM BACK IN SERVICE", "SYSTEM IS NOW BACK ONLINE", "PANEL RESET, BACK IN SERVICE",
    "SPRINKLERS BACK IN SERVICE", "PER ALARM CO, BACK IN SERVICE", "KEYHOLDER ADVISES ALL CLEAR",
    "IT IS BACK ONLINE AS OF 1500", "PLACED BACK IN SERVICE", "BACK IN SERVICE PER E99",
])
def test_the_alarm_back_or_no_other_subject_ends_it(text):
    assert read("ALARM OFFLINE", text).ended


@pytest.mark.parametrize("text", ["E99 BACK IN SERVICE", "UNITS BACK IN SERVICE", "2399- UNITS BACK IN SERVICE",
                                  "R99 I/S", "ALL CLEAR"])
def test_units_back_in_service_end_a_coverage_notice(text):
    assert read("E98 IS COVERING SAMPLEVILLE UNTIL 2300", text).ended


@pytest.mark.parametrize("text", [
    "** SYSTEM OFFLINE UNTIL 1800 **", "~** EVENT OFFLINE **", "(none)", "", "CALLER STATES ALL IS WELL",
    "SMOKE COVERING THE ROAD", "HYDRANT TESTING",
])
def test_nothing_of_the_kind(text):
    got = read(text)
    assert got is None or (not got.what and got.until is None and not got.open_ended)


@pytest.mark.parametrize("text", [
    "NOT OFFLINE", "BACK ONLINE", "ALARM IS BACK ON LINE", "BACK IN SERVICE", "ALL CLEAR", "ALARM OFF TEST",
    "SYSTEM NO LONGER OFFLINE",
])
def test_the_words_that_end_it(text):
    assert read(text).ended
    got = read("ALARM OFFLINE UNTIL 1800", text)
    assert got.ended and got.until is None and not got.open_ended


@pytest.mark.parametrize("text", [
    "IS IT BACK IN SERVICE?", "CANNOT BE PLACED BACK IN SERVICE", "PLEASE CALL WHEN SYSTEM IS BACK ONLINE",
    "UNABLE TO GET IT BACK ONLINE",
])
def test_words_that_only_ask_or_wait_do_not_end_it(text):
    got = read("ALARM OFFLINE", text)
    assert not got.ended and got.open_ended


def test_offline_again_after_an_end():
    got = read("ALARM OFFLINE UNTIL 1800", "BACK ONLINE", "ALARM OFFLINE UNTIL 2000")
    assert (got.ended, got.until) == (False, at(3, 1, 20))


def test_a_later_comment_updates_the_time_and_one_that_cannot_be_read_changes_nothing():
    got = read("ALARM OFFLINE UNTIL 1800", "NOW UNTIL 2000", "UNTIL 6", "SHOULD BE FOR A COUPLE HRS")
    assert (got.what, got.until) == ("Alarm offline", at(3, 1, 20))
    assert read("ALARM OFFLINE", "UNTIL 1700").until == at(3, 1, 17)
    got = read("ALARM OFFLINE UNTIL 1800", "OFFLINE UNTIL FURTHER NOTICE")
    assert got.open_ended and got.until is None
    got = read("ALARM OFFLINE UNTIL 1800", "ALARM STILL OFFLINE")            # said again: the time stands
    assert got.until == at(3, 1, 18) and got.what == "Alarm offline"


def test_coverage_is_about_the_department_not_a_building():
    assert not read("E99 IS COVERING SAMPLEVILLE UNTIL 2300").tied and read("ALARM OFFLINE").tied


def test_since_is_the_first_time_it_was_said():
    assert read("ALARM OFFLINE", "ALARM STILL OFFLINE").since == SAID


def test_comments_out_of_order_are_read_by_their_time():
    got = noticeread.read([(SAID + 60, "NOW UNTIL 2000"), (SAID, "ALARM OFFLINE UNTIL 1800")], TZ)
    assert got.until == at(3, 1, 20)


def test_daylight_saving():
    spring = at(3, 13, 23, 0)                                  # 2027-03-14 02:00 does not happen
    assert read("ALARM OFFLINE UNTIL 0800", said=spring).until - spring == 8 * 3600
    assert read("ALARM OFFLINE UNTIL 0230", said=spring).until == at(3, 14, 3, 30)
    fall = at(11, 6, 23, 0)                                    # 2027-11-07 01:00 happens twice
    assert read("ALARM OFFLINE UNTIL 0800", said=fall).until - fall == 10 * 3600
    second = at(11, 7, 1, 40)                                  # the first 01:40
    assert read("ALARM OFFLINE UNTIL 0130", said=second).until == at(11, 7, 1, 30, fold=1)


def test_the_new_year():
    got = read("ALARM OFFLINE UNTIL 1/2", said=at(12, 28, 9, 0, year=2026))
    assert got.until == at(1, 2, 23, 59)


def test_it_never_raises_and_never_gives_a_past_time():
    words = ("ALARM SYSTEM OFFLINE UNTIL TILL THRU BACK ONLINE NOT ON TEST COVERING IS NOON MIDNIGHT TOMORROW MONDAY "
             "HRS PM AM FURTHER NOTICE ** (none) ALL CLEAR WILL BE AT BY").split()
    odd = ["1800", "6", "0", "99", "2400", "9999", "12/28", "0/0", "99/99", "18:00", "25:61", "-", "/", ":", "~", ".",
           "\u00e9", "\x00", "1" * 40]
    rng = random.Random(7)
    for i in range(4000):
        comments = []
        for _ in range(rng.randint(1, 4)):
            text = " ".join(rng.choice(words + odd) for _ in range(rng.randint(0, 9)))
            if i % 7 == 0:
                text = "".join(rng.choice(string.printable) for _ in range(rng.randint(0, 60)))
            comments.append((SAID + rng.randint(-10**6, 10**6), text))
        got = noticeread.read(comments, TZ)
        if got is not None and got.until is not None:
            assert got.until > got.said and got.until - got.said <= 30 * 86400 + 3600, comments
    for bad in ([(float("nan"), "ALARM OFFLINE UNTIL 1800")], [(1e20, "OFFLINE UNTIL 1800")], [(-1e20, "OFFLINE")],
                [(None, "OFFLINE")], [(SAID, None)], []):
        noticeread.read(bad, TZ)


# -- told to, asked to, or only in part: not ended -------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "KEYHOLDER TO PUT ALARM BACK IN SERVICE", "PLEASE CALL BACK TO PLACE SYSTEM BACK ONLINE", "PARTIAL SYSTEM BACK ONLINE",
    "SYSTEM PARTIALLY BACK ONLINE", "SYSTEM BACK ONLINE EXCEPT ZONE 3", "PLS PUT SYSTEM BACK ONLINE",
    "PLACE SYSTEM BACK IN SERVICE", "PUT ALARM BACK IN SERVICE", "CALL 60 CONTROL TO PLACE ALARM BACK IN SERVICE",
    "KEYHOLDER NEEDS TO RESET, ALARM NEEDS PUTTING BACK IN SERVICE", "ALARM CO ASKED TO CONFIRM SYSTEM BACK ONLINE",
    "SOME ZONES BACK ONLINE", "ONLY THE PANEL BACK IN SERVICE",
])
def test_an_instruction_or_a_part_restore_ends_nothing(text):
    got = read("ALARM OFFLINE UNTIL 1800", text)
    assert (got.ended, got.until) == (False, at(3, 1, 18))
    alone = read(text)
    assert alone is None or not alone.ended


@pytest.mark.parametrize("text, names", [
    ("ALARM BACK IN SERVICE", True), ("SYSTEM IS BACK ONLINE", True), ("BACK ONLINE FOR SPRINKLER", True),
    ("PER ALARM CO, BACK IN SERVICE", True), ("ALL CLEAR", False), ("PER KEYHOLDER, ALL CLEAR", False),
    ("ALL CLEAR. ALARM COMPANY NOTIFIED", False),
])
def test_whether_the_ending_words_name_the_alarm(text, names):
    got = read(text)
    assert got.ended and bool(got.alarm) == names


@pytest.mark.parametrize("text", [
    "ALARM CO CALLED TO ADVISE SYSTEM BACK ONLINE", "KEYHOLDER CALLED TO SAY ALARM IS BACK IN SERVICE",
    "PER PHONE CALL TO 60 CONTROL ALARM BACK ONLINE", "SPOKE TO KEYHOLDER ALARM BACK ONLINE", "ADVISE ALARM BACK IN SERVICE",
    "PLEASE NOTE ALARM BACK ONLINE", "CALL FROM KEYHOLDER ALARM BACK ONLINE", "ALARM RESTORED TO NORMAL",
    "ALARM RETURNED TO SERVICE", "SYSTEM HAS BEEN RESTORED TO SERVICE",
])
def test_wordings_that_say_it_has_happened(text):
    assert read("ALARM OFFLINE", text).ended


@pytest.mark.parametrize("text", [
    "KEYHOLDER TO PUT ALARM BACK IN SERVICE", "PLEASE CALL BACK TO PLACE SYSTEM BACK ONLINE", "PARTIAL SYSTEM BACK ONLINE",
    "PLEASE PUT ALARM BACK IN SERVICE", "KEYHOLDER TO HAVE ALARM RESTORED TO NORMAL", "ALARM CO TO GET SYSTEM BACK ONLINE",
    "ALARM WILL BE RETURNED TO SERVICE", "PLEASE HAVE SYSTEM RESTORED TO SERVICE",
])
def test_wordings_that_ask_for_it(text):
    assert not read("ALARM OFFLINE", text).ended


@pytest.mark.parametrize("text, names", [
    ("FIRE ALARM AND SPRINKLER BACK ONLINE", "System"), ("SPRINKLER & ALARM SYSTEMS BACK IN SERVICE", "System"),
    ("SPRINKLER SYSTEM BACK ONLINE", "Sprinkler"), ("FIRE ALARM BACK ONLINE", "Alarm"),
])
def test_both_named(text, names):
    assert read(text).alarm == names
