"""Writing the parsed sheet into the Roster table."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config, roster
from helpdesk.config import F
from helpdesk.store import MemoryStore

from test_roster_parse import GRID


class FakeClient:
    def __init__(self):
        self.reads = 0

    def spreadsheet_token(self, token):
        return "shtABC", "sheet"

    def sheets_of(self, ss):
        return [{"sheet_id": "SHEET01", "title": "November26"},
                {"sheet_id": "PH1", "title": "2026 Public Holiday"}]

    def sheet_values(self, ss, sheet_id, cell_range="A1:AZ300"):
        self.reads += 1
        assert sheet_id != "PH1", "the public-holiday tab is not a rota"
        return GRID


AGENTS = {"Ben Lim": "ou_ben", "Chris Wong": "ou_chris", "danny goh": "ou_danny"}


def _sync(store, **kw):
    client = FakeClient()
    # the sheet covers 2-8 Nov 2026; widen the window so "today" does not matter
    kw.setdefault("days_back", 3650)
    kw.setdefault("days_forward", 3650)
    return roster.sync(client, store, AGENTS, **kw), client


def test_only_agents_in_the_agents_table_are_written():
    store = MemoryStore()
    out, _ = _sync(store)
    names = {r["fields"][F["roster_agent"]][0]["id"] for r in store._all("roster")}
    assert names == {"ou_ben", "ou_chris"}
    assert out["written"] == len(store._all("roster"))


def test_excluded_people_are_skipped_silently():
    """Grace and Ryan are on the TS rota but are not tracked agents."""
    store = MemoryStore()
    out, _ = _sync(store)
    assert "grace ho" in config.ROSTER_EXCLUDE
    assert not any("Grace" in u for u in out["unmatched"])


def test_an_unknown_name_is_reported_not_guessed():
    store = MemoryStore()
    out, _ = _sync(store)
    assert any("Sam Teo" in u for u in out["unmatched"])


def test_a_leave_day_is_written_with_no_planned_hours():
    store = MemoryStore()
    _sync(store)
    mc = next(r["fields"] for r in store._all("roster")
              if r["fields"].get(F["roster_code"]) == "MC")
    assert not mc.get(F["roster_start"])
    assert not mc.get(F["roster_end"])


def test_an_overnight_shift_ends_the_next_day():
    store = MemoryStore()
    _sync(store)
    shift = next(r["fields"] for r in store._all("roster")
                 if r["fields"].get(F["roster_agent"])[0]["id"] == "ou_ben"
                 and r["fields"].get(F["roster_code"]) == "Shift")
    assert shift[F["roster_end"]] - shift[F["roster_start"]] == 9 * 3600 * 1000


def test_running_it_twice_updates_rather_than_duplicates():
    store = MemoryStore()
    _sync(store)
    first = len(store._all("roster"))
    _sync(store)
    assert len(store._all("roster")) == first


def test_the_public_holiday_tab_is_not_treated_as_a_rota():
    store = MemoryStore()
    _, client = _sync(store)
    assert client.reads == 1
