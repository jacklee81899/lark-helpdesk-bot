"""3 Dec: auto-ticket broker groups, Risk Inquiry, 10-min shift reminders,
a resigned agent, the roster following the sheet, attendance by week."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config, roster
from helpdesk.classifier import classify
from helpdesk.config import F, AgentStatus as A
from helpdesk.engine import week_label
from helpdesk.store import MemoryStore
from helpdesk.timeutil import now_ms

from test_engine import env, fields, MIN  # noqa: F401
from test_roster_sync import FakeClient, AGENTS


# ---------------------------------------------------------------- groups
def test_the_four_broker_groups_auto_ticket_and_are_broker_back_office():
    for name in ("B-Broker A Global-Trading Support", "B-Broker D Global Trading Support",
                 "B-Broker C Global-Trading Support", "B-Broker B Global-Trading Support",
                 "b-broker d global-trading support"):
        assert config.is_auto_ticket_group(name)
        assert config.inquiry_type(name) == "Broker Back Office"
    assert not config.is_auto_ticket_group("Sales group CG")


def test_thanks_and_ok_are_not_inquiries():
    for t in ("ok", "Thank you!", "noted, thanks", "收到", "[sticker]", ""):
        assert config.is_ack_only(t)
    for t in ("ok please check account 123", "client 556677 negative balance"):
        assert not config.is_ack_only(t)


# ---------------------------------------------------------------- category
def test_risk_is_a_category_agents_pick_not_auto_detected():
    assert "Risk" in config.CATEGORIES
    assert config.CATEGORIES[-1] == "Other Trading Inquiry"
    assert classify("risk team flagged account 123456")[0] != "Risk"
    assert classify("please clear nb for 123")[0] == "Negative Balance"


# ---------------------------------------------------------------- reminders
def test_shift_reminder_comes_10_minutes_before(env, monkeypatch):
    eng, store, msg, advance, ask, clock = env
    monkeypatch.setattr(config, "SHIFT_REMINDER_MIN", 10)
    start = now_ms() + 10 * MIN
    store.add_roster("ou_a1", start, start + 9 * 60 * MIN)
    out = eng.shift_reminders(now_ms())
    assert ("Agent 1", "start") in out


# ---------------------------------------------------------------- resigned
def test_a_resigned_agent_gets_no_tasks_reminders_or_attendance(env, monkeypatch):
    eng, store, msg, advance, ask, clock = env
    monkeypatch.setattr(config, "RESIGNED", {"agent 2": "2020-01-01"})
    eng.set_status("ou_a1", A.ONLINE)
    card, err = eng.set_status("ou_a2", A.ONLINE)
    assert err and "no longer" in err
    t = ask()[0]
    assert fields(store, t)[F["assignee_id"]] == "ou_a1"
    store.add_roster("ou_a2", now_ms() + 5 * MIN, now_ms() + 300 * MIN)
    assert not [r for r in eng.shift_reminders(now_ms()) if r[0] == "Agent 2"]
    rows = eng.compute_attendance(now_ms())
    assert "ou_a2" not in rows
    assert len(rows["ou_a1"][F["att_week"]]) == 10
    names = [r["name"] for r in eng.team_overview()[0]]
    assert "Agent 2" not in names


def test_retire_removes_attendance_after_last_day_and_labels_weeks(env, monkeypatch):
    eng, store, msg, advance, ask, clock = env
    from helpdesk.store import person
    last = now_ms() - 3 * 24 * 60 * MIN
    day = dt.datetime.fromtimestamp(last / 1000).strftime("%Y-%m-%d")
    monkeypatch.setattr(config, "RESIGNED", {"agent 2": day})
    store.upsert_attendance("old", {F["att_agent"]: person("ou_a2"), F["att_date"]: last - 24 * 60 * MIN})
    store.upsert_attendance("after", {F["att_agent"]: person("ou_a2"), F["att_date"]: now_ms()})
    store.upsert_attendance("mine", {F["att_agent"]: person("ou_a1"), F["att_date"]: now_ms()})
    removed, labelled = eng.retire_leavers()
    keys = set(store.tables["att"])
    assert keys == {"old", "mine"} and removed == 1
    assert store.tables["att"]["mine"][F["att_week"]]


def test_week_label_runs_monday_to_sunday():
    from helpdesk.roster import ms
    assert week_label(ms(dt.date(2026, 11, 27), dt.time(0, 0))) == "2026-11-23"
    assert week_label(ms(dt.date(2026, 12, 3), dt.time(0, 0))) == "2026-11-30"
    assert week_label(ms(dt.date(2026, 12, 6), dt.time(23, 0))) == "2026-11-30"
    assert week_label(ms(dt.date(2026, 12, 7), dt.time(0, 0))) == "2026-12-07"


# ---------------------------------------------------------------- roster
def _sync(store, client=None):
    return roster.sync(client or FakeClient(), store, AGENTS, days_back=3650, days_forward=3650)


def test_a_changed_day_loses_its_old_hours_and_unchanged_days_are_not_rewritten():
    store = MemoryStore()
    _sync(store)
    shift = next(r for r in store._all("roster") if r["fields"].get(F["roster_start"]))
    key = shift["fields"][F["roster_key"]]
    # someone typed hours onto a leave day earlier; the sheet says otherwise
    out = _sync(store)
    assert out["changed"] == 0                       # nothing new: nothing written
    store.tables["roster"][shift["record_id"]][F["roster_code"]] = "old"
    out = _sync(store)
    assert out["changed"] == 1
    assert store.tables["roster"][shift["record_id"]][F["roster_code"]] != "old"
    assert key


def test_a_day_removed_from_the_sheet_is_removed_from_the_roster():
    store = MemoryStore()
    _sync(store)
    before = len(store._all("roster"))
    from helpdesk.store import person
    store.write_roster("ou_ben|2026-11-04x", {}, {})            # hand-made key: kept
    extra = store.write_roster("ou_ben|2026-11-09", {F["roster_agent"]: person("ou_ben")}, {})
    out = _sync(store)
    assert out["removed"] == 1
    assert extra["record_id"] not in store.tables["roster"]
    assert len(store._all("roster")) == before + 1


def test_shifts_after_a_resignation_are_dropped(monkeypatch):
    store = MemoryStore()
    monkeypatch.setattr(config, "RESIGNED", {"chris wong": "2026-11-05"})
    _sync(store)
    chris = [r["fields"] for r in store._all("roster")
           if r["fields"][F["roster_agent"]][0]["id"] == "ou_chris"]
    assert sorted(f[F["roster_key"]] for f in chris) == ["ou_chris|2026-11-04", "ou_chris|2026-11-05"]


def test_a_failed_tab_deletes_nothing():
    store = MemoryStore()
    _sync(store)
    n = len(store._all("roster"))

    class Broken(FakeClient):
        def sheet_values(self, *a, **k):
            raise RuntimeError("timeout")
    out = _sync(store, Broken())
    assert out["removed"] == 0 and len(store._all("roster")) == n


def test_requester_name_falls_back_to_the_group_member_list():
    import app
    app._names.clear()
    app.client.user_name = lambda oid: ""                       # directory says nothing
    app.client.chat_member_names = lambda cid: {"ou_broker": "Mia Tan"}
    assert app.user_name("ou_broker", "oc_g") == "Mia Tan"
    assert app.user_name("ou_broker") == "Mia Tan"              # remembered
    app.client.chat_member_names = lambda cid: {}
    assert app.user_name("ou_nobody", "oc_x") == ""


def test_a_test_ticket_answered_by_its_own_agent_keeps_the_reply(env):
    eng, store, msg, advance, ask, clock = env
    r = store.create_ticket({F["question"]: "[TEST] check 123", F["requester_name"]: "Agent 1",
                             F["first_responder"]: "Agent 1", F["first_reply_at"]: now_ms()})
    eng.label_responders([store.get_ticket(r["record_id"])])
    assert fields(store, r)[F["first_reply_at"]]
    # a Sales requester chasing their own thread is still not a reply
    r2 = store.create_ticket({F["question"]: "check 456", F["requester_name"]: "Sasha",
                              F["first_responder"]: "Sasha", F["first_reply_at"]: now_ms()})
    eng.label_responders([store.get_ticket(r2["record_id"])])
    assert not fields(store, r2).get(F["first_reply_at"])
