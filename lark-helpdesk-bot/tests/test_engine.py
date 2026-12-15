"""Run with:  python -m pytest -q   (from the project folder)"""
import itertools
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from helpdesk import config, timeutil
from helpdesk.classifier import classify
from helpdesk.config import F, S, AgentStatus as A
from helpdesk.engine import Engine
from helpdesk.store import MemoryStore

MIN = 60_000
T0 = 1_795_000_000_000  # fixed start time


class FakeMsg:
    def __init__(self):
        self.sent = []
        self._ids = itertools.count(1)

    def _rec(self, kind, *args):
        self.sent.append((kind,) + args)
        return f"om_{next(self._ids)}"

    def dm_card(self, oid, card): return self._rec("dm_card", oid, card)
    def dm_text(self, oid, text): return self._rec("dm_text", oid, text)
    def group_text(self, cid, text): return self._rec("group", cid, text)
    def reply_thread(self, mid, text): return self._rec("thread", mid, text)
    def delete_card(self, mid):
        self.sent.append(("delete", mid, None))

    def update_card(self, mid, card): return self._rec("update", mid, card)
    def teams_reply(self, f, text): return self._rec("teams", f.get(F["message_id"]), text)

    def texts(self, kind):
        return [s[-1] for s in self.sent if s[0] == kind]


@pytest.fixture
def env(monkeypatch):
    clock = {"t": T0}
    timeutil.set_clock(lambda: clock["t"])
    monkeypatch.setattr(config, "AGENT_ALERT_CHAT_ID", "oc_alerts")
    monkeypatch.setattr(config, "ANSWERED_COUNTS_AS_ACTIVE", True)
    store, msg = MemoryStore(), FakeMsg()
    eng = Engine(store, msg)
    for i in range(1, 4):
        store.add_agent(f"ou_a{i}", f"Agent {i}")

    def advance(minutes):
        clock["t"] += int(minutes * MIN)

    _seq = itertools.count(1)

    def ask(text="Please check IB 959312", n=1):
        # A distinct requester per inquiry: repeat tags from ONE person are
        # deliberately folded into one ticket (see test_dedupe.py), which is
        # not what these tests are exercising.
        return [eng.new_inquiry(question=f"{text} #{i}", requester_id=f"ou_sales{next(_seq)}",
                                requester_name=f"Seren {next(_seq)}",
                                chat_id="oc_sales", group_name="Sales group",
                                message_id=f"om_q{clock['t']}_{i}")
                for i in range(n)]

    return eng, store, msg, advance, ask, clock


def status(store, rec):
    return store.get_ticket(rec["record_id"])["fields"][F["status"]]


def fields(store, rec):
    return store.get_ticket(rec["record_id"])["fields"]


# ------------------------------------------------------------------ classifier
@pytest.mark.parametrize("text,cat", [
    ("I would like to have the BA application status", "BA"),
    ("client applied for BlackArrow license, any update?", "BA"),
    ("Black Arrow licence approved?", "BA"),
    ("why this have so much slippage on XAUUSD", "Slippage"),
    ("rebate for IB 959312 is showing a negative balance", "Negative Balance"),
    ("client cannot close the order, it says off quotes", "Order Failed"),
    ("Order failed with invalid volume", "Order Failed"),
    ("Is there server maintenance this weekend?", "Maintenance"),
    ("PAMM investor wants to withdraw", "PAMM"),
    ("Please check the IB commission for partner code 123", "IB"),
    ("客户滑点很大", "Slippage"),
    ("Can you check the leverage for account 1234?", "Other Trading Inquiry"),
    ("my abandoned basket", "Other Trading Inquiry"),   # 'ba' inside words must not match
])
def test_classifier(text, cat):
    assert classify(text)[0] == cat


def test_secondary_categories_kept():
    main, all_cats = classify("rebate for IB 959312 is showing a negative balance")
    assert main == "Negative Balance" and "IB" in all_cats


# ------------------------------------------------------------------ routing
def test_no_agent_online_everything_queues(env):
    eng, store, msg, advance, ask, _ = env
    recs = ask(n=2)
    assert [status(store, r) for r in recs] == [S.PENDING, S.PENDING]
    # Queue position notes in the Sales thread are off by default now.
    assert not msg.texts("thread")


def test_cap_of_three_per_agent_and_queue(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    eng.set_status("ou_a2", A.ONLINE)
    eng.set_status("ou_a3", A.ONLINE)
    recs = ask(n=11)
    sts = [status(store, r) for r in recs]
    assert sts.count(S.ASSIGNED) == 9 and sts.count(S.PENDING) == 2
    load = eng.loads(store.open_tickets())
    assert load == {"ou_a1": 3, "ou_a2": 3, "ou_a3": 3}
    # resolving one frees a slot -> oldest queued ticket gets it
    eng.resolve(recs[0]["record_id"], "ou_a1")
    assert status(store, recs[9]) == S.ASSIGNED
    assert fields(store, recs[9])[F["assignee_id"]] == "ou_a1"
    assert status(store, recs[10]) == S.PENDING


def test_balanced_round_robin(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    eng.set_status("ou_a2", A.ONLINE)
    recs = []
    for _ in range(4):
        advance(1)
        recs += ask()
    owners = [fields(store, r)[F["assignee_id"]] for r in recs]
    assert owners.count("ou_a1") == 2 and owners.count("ou_a2") == 2


def test_break_gets_no_new_tickets_and_online_pulls_queue(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    eng.set_status("ou_a1", A.BREAK)
    r = ask()[0]
    assert status(store, r) == S.PENDING
    eng.set_status("ou_a1", A.ONLINE)
    assert status(store, r) == S.ASSIGNED


def test_offline_returns_unanswered_tickets(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    a, b = ask(n=2)
    eng.agent_reply(store.get_ticket(a["record_id"]), "ou_a1", "Checking", via_dm=True)
    eng.set_status("ou_a2", A.ONLINE)
    eng.set_status("ou_a1", A.OFFLINE)
    assert fields(store, a)[F["assignee_id"]] == "ou_a1"           # answered: stays
    assert fields(store, b)[F["assignee_id"]] == "ou_a2"           # unanswered: moved


def test_release_goes_to_another_agent(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.set_status("ou_a2", A.ONLINE)
    eng.release(r["record_id"], "ou_a1")
    assert fields(store, r)[F["assignee_id"]] == "ou_a2"


# ------------------------------------------------------------------ SLA
def test_first_reply_fields_and_sla(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    advance(12)
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Hi, checking", via_dm=False)
    f = fields(store, r)
    assert f[F["first_reply_min"]] == 12 and f[F["frt_sla"]] == "Met"
    # "First support responder" is a Text column in the Base, so the name is stored
    assert f[F["first_responder"]] == "Agent 1" and f[F["status"]] == S.ANSWERED
    advance(150)
    eng.resolve(r["record_id"], "ou_a1")
    f = fields(store, r)
    assert f[F["resolution_min"]] == 162 and f[F["res_sla"]] == "Breached"


def test_frt_breach_and_alert(env, monkeypatch):
    """The warning still works - but only once someone switches it on."""
    monkeypatch.setattr(config, "FRT_ALERTS", True)
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    advance(26)
    eng.tick()
    assert any("no first reply" in t for t in msg.texts("group"))
    eng.set_status("ou_a1", A.ONLINE)
    advance(10)
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Sorry for the wait", via_dm=True)
    f = fields(store, r)
    assert f[F["frt_sla"]] == "Breached" and f[F["queue_min"]] == 26
    assert "Sorry for the wait" in msg.texts("thread")[-1]


def test_unassigned_agent_can_jump_in(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]                                   # nobody online
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a2", "I'll take it", via_dm=False)
    f = fields(store, r)
    assert f[F["assignee_id"]] == "ou_a2" and f[F["status"]] == S.ANSWERED


# ------------------------------------------------------------------ reopen / close
def test_reopen_after_answer(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Done", via_dm=True)
    advance(60)
    res, _ = eng.requester_followup(store.get_ticket(r["record_id"]), "ou_sales", "Still negative?")
    f = fields(store, r)
    assert res == "reopened" and f[F["status"]] == S.REOPENED and f[F["reopen_count"]] == 1
    assert any("REOPENED" in t for t in msg.texts("group"))


def test_reopen_when_agent_offline_goes_to_front_of_queue(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Done", via_dm=True)
    eng.resolve(r["record_id"], "ou_a1")
    eng.set_status("ou_a1", A.OFFLINE)
    advance(5)
    newer = ask()[0]
    eng.requester_followup(store.get_ticket(r["record_id"]), "ou_sales", "Not fixed")
    assert status(store, r) == S.PENDING
    eng.set_status("ou_a2", A.ONLINE)
    # reopened ticket assigned first, and keeps showing as Reopened
    assert status(store, r) == S.REOPENED and fields(store, r)[F["assignee_id"]] == "ou_a2"
    assert status(store, newer) == S.ASSIGNED


def test_auto_close_after_24h_and_locked(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    advance(10)
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Here is the answer", via_dm=True)
    advance(23 * 60)
    eng.tick()
    assert status(store, r) == S.ANSWERED
    advance(61)
    eng.tick()
    f = fields(store, r)
    assert f[F["status"]] == S.CLOSED and "Auto-closed" in f[F["close_reason"]]
    assert f[F["resolution_min"]] == 10 and f[F["res_sla"]] == "Met"
    res, note = eng.requester_followup(store.get_ticket(r["record_id"]), "ou_sales", "one more question")
    assert res == "closed" and "new inquiry" in note
    assert status(store, r) == S.CLOSED
    assert eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "x", True).endswith("closed and can no longer be updated.")


def test_ticket_numbers_unique(env):
    eng, store, msg, advance, ask, _ = env
    recs = ask(n=30)
    nos = [fields(store, r)[F["ticket_no"]] for r in recs]
    assert len(set(nos)) == 30


# ------------------------------------------------------------------ attendance
def test_attendance_hours_late_and_adherence(env):
    eng, store, msg, advance, ask, clock = env
    d0 = timeutil.day_start(T0) + 24 * 60 * MIN            # next local midnight
    clock["t"] = d0 + 9 * 60 * MIN                           # 09:00
    store.add_roster("ou_a1", d0 + 9 * 60 * MIN, d0 + 18 * 60 * MIN)
    advance(15)                                              # online at 09:15 -> 15 min late
    eng.set_status("ou_a1", A.ONLINE)
    advance(3 * 60)
    eng.set_status("ou_a1", A.BREAK)                         # 12:15
    advance(60)
    eng.set_status("ou_a1", A.ONLINE)                        # 13:15
    advance(4 * 60 + 45)
    eng.set_status("ou_a1", A.OFFLINE)                       # 18:00
    row = eng.compute_attendance(d0)["ou_a1"]
    assert row[F["att_online_min"]] == "7h 45m" and row[F["att_break_min"]] == "1h 0m"
    assert row[F["att_online_hours"]] == "7h 45m"
    assert row[F["att_late_min"]] == "15m" and row[F["att_early_min"]] == "0m"
    assert row[F["att_adherence"]] == round(465 / 540 * 100, 1)
    assert row[F["att_on_duty"]] == "Late"


def test_overnight_session_split_at_midnight(env):
    eng, store, msg, advance, ask, clock = env
    d0 = timeutil.day_start(T0) + 24 * 60 * MIN
    clock["t"] = d0 + 22 * 60 * MIN                          # 22:00
    eng.set_status("ou_a1", A.ONLINE)
    advance(4 * 60)                                          # 02:00 next day
    eng.tick()
    eng.set_status("ou_a1", A.OFFLINE)
    day1 = eng.compute_attendance(d0)["ou_a1"]
    day2 = eng.compute_attendance(d0 + 24 * 60 * MIN)["ou_a1"]
    assert day1[F["att_online_min"]] == "2h 0m" and day2[F["att_online_min"]] == "2h 0m"


def test_answered_frees_slot_when_configured(env, monkeypatch):
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "ANSWERED_COUNTS_AS_ACTIVE", False)
    eng.set_status("ou_a1", A.ONLINE)
    recs = ask(n=4)
    assert status(store, recs[3]) == S.PENDING
    eng.agent_reply(store.get_ticket(recs[0]["record_id"]), "ou_a1", "answer", via_dm=True)
    assert status(store, recs[3]) == S.ASSIGNED


def test_adopts_rows_from_existing_workflow(env):
    eng, store, msg, advance, ask, _ = env
    rec = store.create_ticket({F["question"]: "why so much slippage on gold?", F["message_id"]: "om_wf"})
    eng.set_status("ou_a1", A.ONLINE)
    eng.tick()
    f = fields(store, rec)
    assert f[F["category"]] == "Slippage" and f[F["status"]] == S.ASSIGNED


def test_agent_reply_text_is_recorded_in_the_answer_column(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Spread widened at rollover", via_dm=False)
    advance(5)
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "Refund processed", via_dm=False)
    answer = fields(store, r)[F["answer"]]
    assert "Agent 1: Spread widened at rollover" in answer
    assert "Agent 1: Refund processed" in answer
    assert answer.count("Agent 1") == 2


def test_blank_agent_reply_does_not_write_an_answer(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "   ", via_dm=False)
    assert F["answer"] not in fields(store, r)


def test_matched_categories_is_written_as_text_not_a_list(env):
    eng, store, msg, advance, ask, _ = env
    r = eng.new_inquiry(question="IB rebate shows negative balance", source="Lark",
                        requester_id="ou_sales", requester_name="Sales",
                        chat_id="oc_1", group_name="Test", message_id="om_x")
    value = fields(store, r).get(F["all_categories"])
    assert isinstance(value, str)
    assert "Negative Balance" in value and "IB" in value


def test_joined_handles_empty_and_string_input():
    from helpdesk.engine import joined
    assert joined(None) is None
    assert joined([]) is None
    assert joined("IB") == "IB"
    assert joined(["IB", "PAMM"]) == "IB, PAMM"


def test_team_overview_sorts_online_first_and_counts_load(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    eng.set_status("ou_a2", A.BREAK)
    ask(); ask()
    rows, queue_len = eng.team_overview()
    assert [r["status"] for r in rows[:2]] == [A.ONLINE, A.BREAK]
    assert rows[-1]["status"] == A.OFFLINE
    online = next(r for r in rows if r["name"] == "Agent 1")
    assert online["open"] == 2 and online["since"] is not None
    assert queue_len == 0


def test_team_overview_with_everyone_offline(env):
    eng, store, msg, advance, ask, _ = env
    ask()
    rows, queue_len = eng.team_overview()
    assert rows and all(r["status"] == A.OFFLINE for r in rows)
    assert all(r["open"] == 0 for r in rows)
    assert queue_len == 1


def test_team_card_renders_counts():
    from helpdesk import cards
    rows = [{"name": "Jack", "status": A.ONLINE, "open": 2, "since": None},
            {"name": "Grace", "status": A.OFFLINE, "open": 0, "since": None}]
    card = cards.team_card(rows, 3)
    body = card["body"]["elements"][0]["content"]
    assert "Jack" in body and "2/3 open" in body
    assert "**1** online" in body and "**3** waiting in queue" in body
    assert card["header"]["template"] == "green"


def test_team_card_handles_no_agents():
    from helpdesk import cards
    card = cards.team_card([], 0)
    assert "No agents" in card["body"]["elements"][0]["content"]
    assert card["header"]["template"] == "grey"


def test_ticket_card_has_a_reply_box_and_a_clean_link(env):
    from helpdesk import cards
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    store.update_ticket(r["record_id"], {
        F["chat_link"]: {"link": "https://example.com/chat", "text": "Open"},
        F["answer"]: "[11/24 22:00] Agent 1: already refunded"})
    card = cards.ticket_card(store.get_ticket(r["record_id"]))
    # The reply box, then the remark box for On hold / Pending other team.
    forms = [e for e in card["body"]["elements"] if e.get("tag") == "form"]
    assert [f["name"] for f in forms][0] == "reply_form" and len(forms) == 2
    inputs = [e for e in forms[0]["elements"] if e.get("tag") == "input"]
    assert inputs and inputs[0]["name"] == "reply"
    body = card["body"]["elements"][0]["content"]
    assert "(https://example.com/chat)" in body and "'link'" not in body
    assert "already refunded" in body


def test_closed_ticket_card_has_no_reply_box(env):
    from helpdesk import cards
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["status"]: S.CLOSED})
    card = cards.ticket_card(store.get_ticket(r["record_id"]))
    assert not [e for e in card["body"]["elements"] if e.get("tag") == "form"]


def test_card_inputs_stay_within_larks_1000_char_cap():
    """Lark rejects the whole card with ErrCode 11310 above max_length 1000."""
    from helpdesk import cards

    def inputs(card):
        out = []
        for el in card["body"]["elements"]:
            if el.get("tag") == "form":
                out += [c for c in el["elements"] if c.get("tag") == "input"]
        return out

    rec = {"record_id": "rec1", "fields": {F["status"]: S.ASSIGNED, F["ticket_no"]: "TS-1"}}
    for card in (cards.ticket_card(rec), cards.helpdesk_card()):
        found = inputs(card)
        assert found, "expected a text input on this card"
        for inp in found:
            assert inp["max_length"] <= 1000, f"{inp['name']} exceeds Lark's cap"


def test_undeliverable_reply_is_saved_but_reported(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]

    def boom(*a, **kw):
        raise RuntimeError("no Teams reply channel is set up yet")
    msg.reply_thread = boom

    err = eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "we refunded it", via_dm=True)
    assert err and "NOT delivered" in err and "no Teams reply channel" in err
    f = fields(store, r)
    assert "we refunded it" in f[F["answer"]]      # still recorded on the ticket
    assert f[F["status"]] == S.ANSWERED


def test_successful_reply_reports_nothing(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    assert eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "done", via_dm=True) is None


def test_reply_falls_back_to_the_group_when_there_is_no_thread(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["message_id"]: None, F["chat_id"]: "oc_group"})
    err = eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "sorted now", via_dm=True)
    assert err is None
    posted = [m for m in msg.sent if m[0] == "group" and m[1] == "oc_group"]
    assert posted and "sorted now" in posted[0][2]


def test_reply_explains_when_there_is_nowhere_to_post(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["message_id"]: None, F["chat_id"]: None})
    err = eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "sorted now", via_dm=True)
    assert err and "nowhere to post the reply" in err
    assert "sorted now" in fields(store, r)[F["answer"]]


def test_pending_other_team_frees_a_slot_and_keeps_the_ticket_assigned(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    a, b, c = ask(), ask(), ask()
    held = eng.store.open_tickets()[0]
    assert eng.loads(eng.store.open_tickets()).get("ou_a1") == 3

    eng.pending_other(held["record_id"], "ou_a1")
    f = store.get_ticket(held["record_id"])["fields"]
    assert f[F["status"]] == S.PENDING_OTHER
    assert f[F["assignee_id"]] == "ou_a1"          # still theirs
    assert eng.loads(eng.store.open_tickets()).get("ou_a1") == 2


def test_a_pending_other_team_ticket_lets_the_next_queued_one_through(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    ask(); ask(); ask()
    fourth = ask()[0]
    assert store.get_ticket(fourth["record_id"])["fields"][F["status"]] == S.PENDING

    held = eng.store.open_tickets()[0]
    eng.pending_other(held["record_id"], "ou_a1")
    assert store.get_ticket(fourth["record_id"])["fields"][F["status"]] == S.ASSIGNED


def test_held_tickets_are_not_auto_closed_or_sla_chased(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "looking into it", via_dm=False)
    eng.hold(r["record_id"], "ou_a1")
    advance(60 * 48)
    eng.tick()
    assert store.get_ticket(r["record_id"])["fields"][F["status"]] == S.ON_HOLD


def test_resume_puts_it_back_in_the_agents_hands(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.hold(r["record_id"], "ou_a1")
    assert eng.resume(r["record_id"], "ou_a1").endswith("resumed.")
    assert store.get_ticket(r["record_id"])["fields"][F["status"]] == S.ASSIGNED


def test_resume_refuses_when_the_agent_is_already_full(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.pending_other(r["record_id"], "ou_a1")
    ask(); ask(); ask()
    err = eng.resume(r["record_id"], "ou_a1")
    assert "already have 3 open tickets" in err
    assert store.get_ticket(r["record_id"])["fields"][F["status"]] == S.PENDING_OTHER


def test_hold_card_offers_pick_back_up(env):
    from helpdesk import cards
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["status"]: S.ON_HOLD})
    card = cards.ticket_card(store.get_ticket(r["record_id"]))
    labels = [c["elements"][0]["text"]["content"]
              for e in card["body"]["elements"] if e.get("tag") == "column_set"
              for c in e["columns"]]
    assert any("Pick back up" in l for l in labels)
    assert not any("Hold" in l for l in labels)
    assert card["header"]["template"] == "orange"


def test_resolved_card_collapses_to_one_line(env):
    from helpdesk import cards
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    eng.resolve(r["record_id"], "ou_a1")
    card = cards.ticket_card(store.get_ticket(r["record_id"]))
    assert len(card["body"]["elements"]) == 1
    body = card["body"]["elements"][0]["content"]
    assert body.startswith("Resolved ·")
    assert "Question" not in body
    assert not [e for e in card["body"]["elements"] if e.get("tag") in ("form", "column_set")]


def test_open_card_is_still_the_full_one(env):
    from helpdesk import cards
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    card = cards.ticket_card(store.get_ticket(r["record_id"]))
    assert [e for e in card["body"]["elements"] if e.get("tag") == "form"]
    assert "Question" in card["body"]["elements"][0]["content"]


def test_support_staff_are_recognised_by_name():
    from helpdesk.engine import Engine
    assert Engine.is_support_staff("Grace Ho")
    assert Engine.is_support_staff("  sam teo ")
    assert not Engine.is_support_staff("Georgia Kyprianou")
    assert not Engine.is_support_staff("")
    assert not Engine.is_support_staff(None)


def test_support_staff_reply_is_recorded_without_taking_the_ticket(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]                                   # unassigned, still Pending
    advance(10)
    err = eng.agent_reply(store.get_ticket(r["record_id"]), "ou_grace",
                          "We have escalated this to the relevant team",
                          via_dm=False, responder_name="Grace Ho")
    assert err is None
    f = fields(store, r)
    assert f[F["first_responder"]] == "Grace Ho"      # credited to her
    assert f.get(F["assignee_id"]) is None             # but not assigned to her
    assert f[F["status"]] == S.ANSWERED
    assert "Grace Ho: We have escalated" in f[F["answer"]]
    assert f[F["first_reply_min"]] == 10               # her reply stops the SLA clock


def test_a_support_follow_up_row_is_closed_not_queued(env):
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "Hi Elvina, we have escalated this",
                               F["requester_name"]: "Grace Ho"})
    eng.adopt_unprocessed()
    f = fields(store, row)
    assert f[F["status"]] == S.NOT_INQUIRY
    assert "follow-up" in f[F["close_reason"]]
    assert row["record_id"] not in [t["record_id"] for t in eng.queue_of(eng.store.open_tickets())]


def test_a_real_sales_row_is_still_adopted(env):
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "Client has slippage on EURUSD",
                               F["requester_name"]: "Jose Tom"})
    eng.adopt_unprocessed()
    f = fields(store, row)
    assert f[F["status"]] == S.PENDING
    assert f[F["category"]] == "Slippage"


def test_already_queued_support_followups_get_closed(env):
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "We have escalated this",
                               F["requester_name"]: "Grace Ho",
                               F["status"]: S.PENDING, F["created_at"]: 1})
    eng.tick()
    f = fields(store, row)
    assert f[F["status"]] == S.NOT_INQUIRY
    assert "follow-up" in f[F["close_reason"]]


def test_a_real_pending_inquiry_is_left_alone(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    eng.tick()
    assert fields(store, r)[F["status"]] == S.PENDING


def test_resolving_takes_the_card_out_of_the_chat(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["card_msg_id"]: "om_card"})
    eng.resolve(r["record_id"], "ou_a1")
    assert ("delete", "om_card", None) in msg.sent
    assert fields(store, r)[F["card_msg_id"]] == ""


def test_holding_keeps_the_card(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["card_msg_id"]: "om_card"})
    eng.hold(r["record_id"], "ou_a1")
    assert not [m for m in msg.sent if m[0] == "delete"]


def test_newest_inquiry_is_handed_out_first(env):
    eng, store, msg, advance, ask, _ = env
    old = ask()[0]
    advance(60)
    new = ask()[0]
    order = [t["record_id"] for t in eng.queue_of(eng.store.open_tickets())]
    assert order[0] == new["record_id"]
    eng.set_status("ou_a1", A.ONLINE)
    assert fields(store, new)[F["status"]] == S.ASSIGNED


def test_reopened_tickets_still_jump_ahead(env):
    eng, store, msg, advance, ask, _ = env
    first = ask()[0]
    store.update_ticket(first["record_id"], {F["reopen_count"]: 1})
    advance(60)
    ask()
    order = [t["record_id"] for t in eng.queue_of(eng.store.open_tickets())]
    assert order[0] == first["record_id"]


def test_response_time_is_written_in_readable_form(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["first_reply_min"]: 2703.07})
    eng.sync_response_times(eng.store.open_tickets())
    assert fields(store, r)[F["response_time"]] == "1d 21h"


def test_weekend_inquiry_is_not_counted_as_late(env):
    """Asked Saturday, answered Monday morning: the SLA clock only runs Mon-Fri."""
    from helpdesk import timeutil
    from datetime import datetime
    eng, store, msg, advance, ask, _ = env

    def at(y, mo, d, h, mi=0):
        return int(datetime(y, mo, d, h, mi, tzinfo=timeutil.TZ).timestamp() * 1000)

    saturday, monday = at(2026, 11, 28, 9), at(2026, 11, 30, 10, 20)
    clock = {"t": saturday}
    timeutil.set_clock(lambda: clock["t"])
    r = eng.new_inquiry(question="Weekend slippage", source="Lark", requester_id="ou_s",
                        requester_name="Sales", chat_id="oc_1", group_name="G", message_id="om_w")
    clock["t"] = monday
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "sorted", via_dm=False)
    f = fields(store, r)
    assert f[F["frt_sla_work"]] == "Met"          # 20 working minutes
    assert f[F["work_response_time"]] == "20m"
    assert f[F["frt_sla"]] == "Breached"          # raw clock still says 2 days


# ------------------------------------------------------------ silence by default
def test_no_automatic_nagging_unless_switched_on(env):
    """Out of the box the bot posts nothing into a group on its own."""
    assert not config.FRT_ALERTS
    assert not config.RESOLUTION_ALERTS
    assert not config.QUEUE_ALERTS
    eng, store, msg, advance, ask, _ = env
    ask()
    advance(200)          # past both warning thresholds
    eng.tick()
    chatter = [t for t in msg.texts("group")
               if "no first reply" in t or "resolution SLA" in t or "queued (#" in t]
    assert chatter == []


# ---------------------------------------------- "Not an inquiry" is still final
def test_not_an_inquiry_is_locked_like_closed(env):
    """Different word, same finality: no replies, no reopening."""
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "cc Trading Support EN",
                               F["requester_name"]: "Sam Teo",
                               F["status"]: S.PENDING, F["created_at"]: 1})
    eng.tick()
    assert fields(store, row)[F["status"]] == S.NOT_INQUIRY
    note = eng.agent_reply(row, "ou_a1", "hello", via_dm=True)
    assert note and "no longer be updated" in note
    assert fields(store, row)[F["status"]] == S.NOT_INQUIRY


def test_not_an_inquiry_is_not_counted_as_open(env):
    eng, store, msg, advance, ask, _ = env
    store.create_ticket({F["question"]: "cc Trading Support EN",
                         F["requester_name"]: "Grace Ho",
                         F["status"]: S.PENDING, F["created_at"]: 1})
    eng.tick()
    assert S.NOT_INQUIRY not in S.OPEN
    assert all(t["fields"][F["status"]] != S.NOT_INQUIRY
               for t in store.open_tickets())


def test_the_tick_refreshes_the_roster_on_its_own(env, monkeypatch):
    """Nobody should have to remember to type 'roster'."""
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "ROSTER_SYNC_HOURS", 12)
    calls = []
    eng.roster_sync = lambda: calls.append(1) or {"written": 3}
    eng.tick()
    assert len(calls) == 1
    eng.tick()
    assert len(calls) == 1          # not again straight away
    advance(13 * 60)
    eng.tick()
    assert len(calls) == 2


def test_a_failing_roster_refresh_does_not_stop_the_tick(env, monkeypatch):
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "ROSTER_SYNC_HOURS", 12)

    def boom():
        raise RuntimeError("sheet unreachable")

    eng.roster_sync = boom
    r = ask()[0]
    eng.tick()                       # must not raise
    assert fields(store, r)[F["status"]] in (S.PENDING, S.ASSIGNED)
