"""Pending other team pauses the clocks; On hold (internal check) does not."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S, AgentStatus as A
from helpdesk.timeutil import business_minutes, now_ms

from test_engine import env, fields  # noqa: F401


def _mine(eng, store):
    eng.set_status("ou_a1", A.ONLINE)
    r = store.create_ticket({F["question"]: "x", F["status"]: S.ASSIGNED, F["source"]: "Lark",
                             F["created_at"]: now_ms(), F["assignee_id"]: "ou_a1",
                             F["assignee"]: [{"id": "ou_a1"}]})
    return r


def test_hold_then_pick_up_then_resolve_skips_the_held_time(env):
    eng, store, msg, advance, ask, _ = env
    r = _mine(eng, store)
    created = fields(store, r)[F["created_at"]]
    advance(10)
    eng.pending_other(r["record_id"], "ou_a1")
    advance(60)                                   # on hold for an hour
    eng.resume(r["record_id"], "ou_a1")
    advance(5)
    eng.resolve(r["record_id"], "ou_a1")
    f = fields(store, r)
    total = business_minutes(created, f[F["resolved_at"]])
    assert abs(f[F["resolution_min"]] - (total - f[F["hold_min"]])) < 0.2
    assert f[F["hold_min"]] > 0 or total == 0
    assert not f.get(F["hold_started_at"])


def test_resolving_while_still_on_hold_skips_the_running_hold(env):
    eng, store, msg, advance, ask, _ = env
    r = _mine(eng, store)
    created = fields(store, r)[F["created_at"]]
    advance(10)
    eng.pending_other(r["record_id"], "ou_a1")
    advance(60)
    eng.resolve(r["record_id"], "ou_a1")
    f = fields(store, r)
    total = business_minutes(created, f[F["resolved_at"]])
    held = business_minutes(f[F["hold_started_at"]], f[F["resolved_at"]])
    assert abs(f[F["resolution_min"]] - (total - held)) < 0.2


def test_on_hold_keeps_counting(env):
    eng, store, msg, advance, ask, _ = env
    r = _mine(eng, store)
    created = fields(store, r)[F["created_at"]]
    advance(10)
    eng.hold(r["record_id"], "ou_a1", "checking MT5 logs")
    f = fields(store, r)
    assert f[F["status"]] == S.ON_HOLD and f[F["hold_remark"]] == "checking MT5 logs"
    assert not f.get(F["hold_started_at"])
    advance(60)
    eng.resolve(r["record_id"], "ou_a1")
    f = fields(store, r)
    total = business_minutes(created, f[F["resolved_at"]])
    assert abs(f[F["resolution_min"]] - total) < 0.2


def test_pending_other_team_keeps_its_remark_and_pauses(env):
    eng, store, msg, advance, ask, _ = env
    r = _mine(eng, store)
    note = eng.pending_other(r["record_id"], "ou_a1", "waiting Risk team")
    f = fields(store, r)
    assert f[F["status"]] == S.PENDING_OTHER and f[F["hold_remark"]] == "waiting Risk team"
    assert f.get(F["hold_started_at"]) and "paused" in note


def test_a_reply_while_pending_other_team_keeps_it_pending(env):
    eng, store, msg, advance, ask, _ = env
    r = _mine(eng, store)
    eng.pending_other(r["record_id"], "ou_a1", "Risk")
    eng.agent_reply(store.get_ticket(r["record_id"]), "ou_a1", "checking with Risk", via_dm=False)
    assert fields(store, r)[F["status"]] == S.PENDING_OTHER


def test_park_card_lists_my_tickets_with_both_buttons(env):
    eng, store, msg, advance, ask, _ = env
    _mine(eng, store)
    card = str(eng.park_card("ou_a1", "other"))
    assert "Pending other team" in card and "On hold (internal check)" in card


def test_on_hold_keeps_the_slot_but_pending_other_team_frees_it(env, monkeypatch):
    from helpdesk import config
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "MAX_TICKETS_PER_AGENT", 1)
    eng.set_status("ou_a1", A.ONLINE)
    first = ask()[0]
    eng.hold(first["record_id"], "ou_a1")
    second = ask()[0]
    assert fields(store, second)[F["status"]] == S.PENDING          # waits in the queue
    eng.pending_other(first["record_id"], "ou_a1")
    assert fields(store, second)[F["assignee_id"]] == "ou_a1"        # now assigned


def test_picking_up_from_on_hold_is_not_blocked_by_its_own_slot(env, monkeypatch):
    from helpdesk import config
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "MAX_TICKETS_PER_AGENT", 1)
    eng.set_status("ou_a1", A.ONLINE)
    first = ask()[0]
    eng.hold(first["record_id"], "ou_a1")
    assert "resumed" in eng.resume(first["record_id"], "ou_a1")
