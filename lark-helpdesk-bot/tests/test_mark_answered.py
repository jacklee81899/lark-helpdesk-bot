"""A ticket whose first reply is already recorded leaves the queue."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S, AgentStatus
from helpdesk.timeutil import now_ms

from test_engine import env, fields  # noqa: F401


def _teams(store, **extra):
    f = {F["question"]: "Trading Support EN please check", F["status"]: S.PENDING,
         F["source"]: "Teams", F["created_at"]: now_ms(), F["message_id"]: "1"}
    f.update(extra)
    return store.create_ticket(f)


def test_a_teams_reply_moves_the_ticket_to_answered(env):
    eng, store, msg, advance, ask, _ = env
    rid = _teams(store)
    advance(3)
    store.update_ticket(rid["record_id"], {F["first_reply_at"]: now_ms(),
                              F["first_responder"]: "Agent 1"})
    eng.tick()
    f = fields(store, rid)
    assert f[F["status"]] == S.ANSWERED
    assert f[F["last_agent_reply_at"]] == f[F["first_reply_at"]]


def test_an_answered_ticket_is_not_handed_to_an_agent_going_online(env):
    eng, store, msg, advance, ask, _ = env
    rid = _teams(store, **{F["first_reply_at"]: now_ms(),
                           F["first_responder"]: "Agent 1"})
    eng.tick()
    eng.set_status("ou_a1", AgentStatus.ONLINE)
    assert not fields(store, rid).get(F["assignee_id"])


def test_an_unanswered_ticket_still_waits_in_the_queue(env):
    eng, store, msg, advance, ask, _ = env
    rid = _teams(store)
    eng.tick()
    assert fields(store, rid)[F["status"]] == S.PENDING


def test_a_reopened_ticket_is_left_for_a_new_answer(env):
    eng, store, msg, advance, ask, _ = env
    rid = _teams(store, **{F["status"]: S.REOPENED, F["first_reply_at"]: now_ms(),
                           F["first_responder"]: "Agent 1"})
    eng.mark_answered(store.open_tickets())
    assert fields(store, rid)[F["status"]] == S.REOPENED
