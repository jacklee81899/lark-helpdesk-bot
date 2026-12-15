"""Weekly report tests. Run with:  python -m pytest -q"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from helpdesk import config, timeutil
from helpdesk.config import F, S
from helpdesk.report import build_weekly_report, _num as ws_num
from helpdesk.store import MemoryStore
from helpdesk.engine import Engine
from tests.test_engine import FakeMsg

DAY = 24 * 3600000


def ms(y, mo, d, h=0):
    return int(datetime(y, mo, d, h, tzinfo=timeutil.TZ).timestamp() * 1000)


WEEK_START = ms(2026, 11, 16)   # Monday
WEEK_END = ms(2026, 11, 23)     # next Monday 00:00
names = {"ou_a1": "Agent 1", "ou_a2": "Agent 2"}
agent_name = lambda oid: names.get(oid, oid)


def tk(created, category="IB", requester="Seren", frt=None, res=None, responder="ou_a1", assignee="ou_a1"):
    return {"fields": {F["created_at"]: created, F["category"]: category, F["requester_name"]: requester,
                       F["first_reply_min"]: frt, F["res_sla"]: res,
                       F["first_responder"]: responder, F["assignee_id"]: assignee}}


def test_totals_categories_and_sla():
    tickets = [
        tk(WEEK_START + DAY, "IB", "Seren", frt=10, res="Met"),
        tk(WEEK_START + 2 * DAY, "PAMM", "Seren", frt=45, res="Breached"),
        tk(WEEK_START + 3 * DAY, "IB", "Kai", frt=None, res=None),
        tk(WEEK_START - DAY, "IB", "Old", frt=5, res="Met"),       # outside the week
        tk(WEEK_END + DAY, "IB", "Future", frt=5, res="Met"),      # outside the week
    ]
    text = build_weekly_report(tickets, WEEK_START, WEEK_END, agent_name, 30)
    assert "Total inquiries: 3" in text
    assert "• IB: 2" in text and "• PAMM: 1" in text
    assert "First response SLA (30 min): 50% met (1 met, 1 breached, 1 no reply yet)" in text
    assert "Resolution SLA: 50% met (1 met, 1 breached, 1 still open)" in text
    assert "• Seren (2)" in text
    assert "Old" not in text and "Future" not in text


def test_empty_week_does_not_crash():
    text = build_weekly_report([], WEEK_START, WEEK_END, agent_name, 30)
    assert "Total inquiries: 0" in text
    assert "n/a" in text


def test_per_agent_uses_first_responder_then_assignee():
    # The responder column holds a name; the assignee column holds an open id.
    tickets = [tk(WEEK_START + DAY, responder="Agent 2", assignee="ou_a1"),
               tk(WEEK_START + DAY, responder=None, assignee="ou_a1")]
    text = build_weekly_report(tickets, WEEK_START, WEEK_END, agent_name, 30)
    assert "• Agent 2: 1" in text and "• Agent 1: 1" in text


@pytest.fixture
def eng(monkeypatch):
    monkeypatch.setattr(config, "REPORT_CHAT_IDS", ["oc_mgmt"])
    monkeypatch.setattr(config, "REPORT_USER_OPEN_IDS", ["ou_jack"])
    clock = {"t": ms(2026, 11, 24, 10)}
    timeutil.set_clock(lambda: clock["t"])
    store, msg = MemoryStore(), FakeMsg()
    e = Engine(store, msg)
    return e, store, msg, clock


def test_report_sent_friday_once(eng):
    e, store, msg, clock = eng          # 2026-11-27 is a Friday
    clock["t"] = ms(2026, 11, 27, 16)
    e.tick()
    e.tick()
    kinds = [s[0] for s in msg.sent]
    assert kinds.count("group") == 1 and kinds.count("dm_text") == 1
    assert msg.sent[0][1] == "oc_mgmt"


def test_no_report_before_hour_or_on_other_days(eng):
    e, store, msg, clock = eng
    clock["t"] = ms(2026, 11, 27, 15)   # Friday, before 16:00
    e.tick()
    clock["t"] = ms(2026, 11, 26, 17)   # Thursday
    e.tick()
    assert msg.sent == []


def test_report_resends_the_following_friday(eng):
    e, store, msg, clock = eng
    clock["t"] = ms(2026, 11, 27, 16)
    e.tick()
    clock["t"] = ms(2026, 12, 4, 16)
    e.tick()
    assert [s[0] for s in msg.sent].count("group") == 2


def test_formula_values_are_coerced_to_numbers():
    assert ws_num(12) == 12
    assert ws_num("18") == 18.0
    assert ws_num([25]) == 25
    assert ws_num(None) is None
    assert ws_num("Reply unverified") is None
    assert ws_num([]) is None


def test_report_uses_the_responder_name_column():
    tickets = [tk(WEEK_START + DAY, responder=None, assignee=None)]
    tickets[0]["fields"][F["first_responder"]] = "Chris Wong"
    text = build_weekly_report(tickets, WEEK_START, WEEK_END, agent_name, 30)
    assert "• Chris Wong: 1" in text


def test_report_falls_back_to_the_formula_category():
    t = tk(WEEK_START + DAY, category=None)
    t["fields"][F["detected_category"]] = "Slippage"
    text = build_weekly_report([t], WEEK_START, WEEK_END, agent_name, 30)
    assert "• Slippage: 1" in text
