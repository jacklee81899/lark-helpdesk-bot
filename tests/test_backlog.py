"""Clearing the pre-launch backlog without inventing history."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S

from test_engine import env, fields  # noqa: F401


def test_preview_changes_nothing(env):
    eng, store, msg, advance, ask, clock = env
    ask(n=3)
    rows, unknown = eng.backlog_preview()
    assert len(rows) == 3 and unknown == 3
    assert all(fields(store, r)[F["status"]] != S.CLOSED for r in rows)


def test_closing_clears_the_queue(env):
    eng, store, msg, advance, ask, clock = env
    recs = ask(n=3)
    assert eng.close_backlog() == 3
    for r in recs:
        assert fields(store, r)[F["status"]] == S.CLOSED
        assert fields(store, r)[F["close_reason"]] == eng.BACKLOG_NOTE


def test_unknown_responders_are_marked_not_guessed(env):
    eng, store, msg, advance, ask, clock = env
    r = ask()[0]
    eng.close_backlog()
    f = fields(store, r)
    assert f[F["first_responder"]] == eng.UNKNOWN
    assert f[F["response_time"]] == eng.UNKNOWN
    assert f[F["work_response_time"]] == eng.UNKNOWN


def test_a_real_responder_is_never_overwritten(env):
    eng, store, msg, advance, ask, clock = env
    r = ask()[0]
    advance(5)
    eng.agent_reply(r, "ou_a1", "done", via_dm=True)
    eng.close_backlog()
    f = fields(store, r)
    assert f[F["first_responder"]] == "Agent 1"
    assert f[F["response_time"]] != eng.UNKNOWN


def test_tickets_raised_after_the_cutoff_are_left_alone(env):
    eng, store, msg, advance, ask, clock = env
    old = ask()[0]
    cutoff = clock["t"] + 1
    advance(10)
    fresh = ask()[0]
    assert eng.close_backlog(before_ms=cutoff) == 1
    assert fields(store, old)[F["status"]] == S.CLOSED
    assert fields(store, fresh)[F["status"]] != S.CLOSED
