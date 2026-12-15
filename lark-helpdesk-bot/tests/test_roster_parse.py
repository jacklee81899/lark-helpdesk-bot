"""Parsing the manager's Time Schedule sheet."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import roster

# A block shaped exactly like the real sheet.
GRID = [
    ["", "", "", "", "", "", "", "", "Deepavali"],
    ["Name/Date", "Team", "Monday", "Tuesday", "Wednesday", "Thursday",
     "Friday", "Saturday", "Sunday"],
    ["", "", "2 November", "3 November", "4 November", "5 November",
     "6 November", "7 November", "8 November"],
    ["Sam Teo", "BBO", "08:30 - 17:30", "RL", "08:30 - 17:30",
     "08:30 - 17:30", "08:30 - 17:30", "OFF", "REST"],
    ["Grace Ho", "TS", "10:00 - 19:00", "10:00 - 19:00", "10:00 - 19:00",
     "10:00 - 19:00", "10:00 - 19:00", "OFF", "REST"],
    ["Ben Lim", "TS", "15:00 - 00:00", "15:00 - 00:00", "MC",
     "15:00 - 00:00", "15:00 - 00:00", "OFF", "REST"],
    ["Chris Wong", "TS", "", "", "08:30 - 12:30 (4HR RL)", "PH", "AL",
     "OFF", "REST"],
]


def _find(rows, name, day):
    return next(r for r in rows if r["name"] == name and r["date"] == day)


def test_dates_come_from_the_tab_and_the_date_row():
    rows = roster.parse_month(GRID, "November26")
    assert {r["date"] for r in rows} == {dt.date(2026, 11, d) for d in range(2, 9)}


def test_a_normal_shift_is_read_as_start_and_end():
    r = _find(roster.parse_month(GRID, "November26"), "Grace Ho", dt.date(2026, 11, 2))
    assert (r["start"], r["end"]) == (dt.time(10, 0), dt.time(19, 0))
    assert r["code"] == "Shift"
    assert not r["ends_midnight"]


def test_a_shift_ending_at_midnight_is_flagged():
    r = _find(roster.parse_month(GRID, "November26"), "Ben Lim", dt.date(2026, 11, 2))
    assert (r["start"], r["end"]) == (dt.time(15, 0), dt.time(0, 0))
    assert r["ends_midnight"]            # 15:00-00:00 ends the following day


def test_leave_codes_are_kept_without_a_shift():
    rows = roster.parse_month(GRID, "November26")
    mc = _find(rows, "Ben Lim", dt.date(2026, 11, 4))
    assert mc["code"] == "MC" and mc["start"] is None
    for name, day, code in [("Chris Wong", dt.date(2026, 11, 5), "PH"),
                            ("Chris Wong", dt.date(2026, 11, 6), "AL"),
                            ("Grace Ho", dt.date(2026, 11, 7), "OFF"),
                            ("Grace Ho", dt.date(2026, 11, 8), "REST")]:
        assert _find(rows, name, day)["code"] == code


def test_a_partial_shift_keeps_its_note():
    r = _find(roster.parse_month(GRID, "November26"), "Chris Wong", dt.date(2026, 11, 4))
    assert (r["start"], r["end"]) == (dt.time(8, 30), dt.time(12, 30))
    assert "4HR RL" in r["code"]


def test_blank_days_produce_no_row():
    rows = roster.parse_month(GRID, "November26")
    assert not [r for r in rows if r["name"] == "Chris Wong"
                and r["date"] == dt.date(2026, 11, 2)]


def test_other_teams_are_kept_so_they_can_be_filtered_later():
    rows = roster.parse_month(GRID, "November26")
    assert {r["team"] for r in rows} == {"BBO", "TS"}


def test_midnight_end_lands_on_the_next_day():
    day = dt.date(2026, 11, 2)
    same = roster.ms(day, dt.time(0, 0))
    after = roster.ms(day, dt.time(0, 0), next_day=True)
    assert after - same == 24 * 60 * 60 * 1000
