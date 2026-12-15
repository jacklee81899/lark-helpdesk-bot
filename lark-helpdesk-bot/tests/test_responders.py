"""Who gets credited when Teams reports every reply, not just ours."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S

from test_engine import env, fields  # noqa: F401


def _row(store, responder, requester="Bety Getachew"):
    return store.create_ticket({F["question"]: "please clear nb",
                                F["requester_name"]: requester,
                                F["first_responder"]: responder,
                                F["first_reply_at"]: 5_000,
                                F["status"]: S.PENDING, F["created_at"]: 1})


def test_someone_outside_the_team_is_marked_other_team(env):
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Nourma Sabagh")
    eng.label_responders(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == f"Nourma Sabagh ({eng.OTHER_TEAM})"


def test_our_own_agents_are_left_alone(env):
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Agent 1")
    eng.label_responders(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == "Agent 1"


def test_support_staff_are_left_alone(env):
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Grace Ho")
    eng.label_responders(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == "Grace Ho"


def test_the_requester_chasing_their_own_thread_is_not_an_answer(env):
    """Bety replying 'still not cleared' must not satisfy the SLA."""
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Bety Getachew", requester="Bety Getachew")
    eng.label_responders(store.all_tickets())
    f = fields(store, r)
    assert not f.get(F["first_responder"])
    assert not f.get(F["first_reply_at"])


def test_the_label_is_not_applied_twice(env):
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Nourma Sabagh")
    eng.label_responders(store.all_tickets())
    eng.label_responders(store.all_tickets())
    assert fields(store, r)[F["first_responder"]].count(eng.OTHER_TEAM) == 1


def test_placeholders_are_not_mistaken_for_a_person(env):
    eng, store, msg, advance, ask, _ = env
    r = store.create_ticket({F["question"]: "q", F["requester_name"]: "Bety Getachew",
                             F["first_responder"]: eng.AWAITING,
                             F["status"]: S.PENDING, F["created_at"]: 1})
    eng.label_responders(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == eng.AWAITING


def test_other_team_first_reply_gets_no_response_time(env):
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Nourma Sabagh")
    store.update_ticket(r["record_id"] if isinstance(r, dict) else r, {F["response_time"]: "1h 2m", F["work_response_time"]: "58m",
                            F["frt_sla_work"]: "Breached"})
    eng.label_responders(store.all_tickets())
    eng.sync_response_times(store.all_tickets())
    f = fields(store, r)
    assert f[F["response_time"]] == eng.OTHER_TEAM
    assert f[F["work_response_time"]] == eng.OTHER_TEAM
    assert f[F["frt_sla_work"]] == eng.OTHER_TEAM


def test_team_first_reply_still_gets_response_time(env):
    eng, store, msg, advance, ask, _ = env
    r = _row(store, "Grace Ho")
    eng.sync_response_times(store.all_tickets())
    f = fields(store, r)
    assert f.get(F["work_response_time"]) not in (None, eng.OTHER_TEAM)
    assert f.get(F["frt_sla_work"]) in ("Met", "Breached")
