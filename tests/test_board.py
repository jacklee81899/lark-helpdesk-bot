"""The whole board: which agent has which ticket, and what it is about."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import AgentStatus as A

from test_engine import env  # noqa: F401


def test_empty_board_says_so(env):
    eng, store, msg, advance, ask, _ = env
    assert "Nobody is holding a ticket" in eng.board_summary()


def test_board_groups_tickets_under_the_agent_holding_them(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    ask(text="client cannot withdraw from PAMM", n=2)
    out = eng.board_summary()
    assert "Agent 1 (2)" in out
    assert "TS-000001" in out
    assert "client cannot withdraw from PAMM" in out
    assert "Assigned" not in out        # status and category stay out of the list


def test_unassigned_tickets_are_listed_under_in_queue(env):
    eng, store, msg, advance, ask, _ = env
    ask(n=2)                      # nobody online, so both queue
    out = eng.board_summary()
    assert "In queue: 2" in out   # the queue is counted, not listed
    assert "Agent 1" not in out


def test_long_inquiries_are_shortened(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    ask(text="x" * 300)
    out = eng.board_summary()
    assert "…" in out
    assert "x" * 300 not in out


def test_the_list_is_capped_and_says_so(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    eng.set_status("ou_a2", A.ONLINE)
    ask(n=6)                      # 3 each: everything is held, nothing queued
    out = eng.board_summary(limit=3)
    assert "and 3 more" in out
