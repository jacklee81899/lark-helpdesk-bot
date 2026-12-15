"""Agents are reminded 5 min before their rostered shift starts and ends."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import AgentStatus as A
from helpdesk.timeutil import now_ms

from test_engine import env  # noqa: F401

MIN = 60_000


def _cards_to(msg, oid):
    return [str(s[2]) for s in msg.sent if s[0] == "dm_card" and s[1] == oid]


def test_reminded_before_the_shift_starts_once(env):
    eng, store, msg, advance, ask, _ = env
    t = now_ms()
    store.add_roster("ou_a1", t + 5 * MIN, t + 9 * 60 * MIN)
    assert eng.shift_reminders() == [("Agent 1", "start")]
    assert "shift starts" in _cards_to(msg, "ou_a1")[-1]
    advance(1)
    assert eng.shift_reminders() == []          # once only


def test_no_start_reminder_when_already_online(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a1", A.ONLINE)
    t = now_ms()
    store.add_roster("ou_a1", t + 3 * MIN, t + 9 * 60 * MIN)
    assert eng.shift_reminders() == []


def test_not_reminded_too_early(env):
    eng, store, msg, advance, ask, _ = env
    t = now_ms()
    store.add_roster("ou_a1", t + 30 * MIN, t + 9 * 60 * MIN)
    assert eng.shift_reminders() == []


def test_reminded_before_the_shift_ends_while_online(env):
    eng, store, msg, advance, ask, _ = env
    eng.set_status("ou_a2", A.ONLINE)
    t = now_ms()
    store.add_roster("ou_a2", t - 8 * 60 * MIN, t + 4 * MIN)
    assert eng.shift_reminders() == [("Agent 2", "end")]
    assert "shift ends" in _cards_to(msg, "ou_a2")[-1]


def test_no_end_reminder_once_offline(env):
    eng, store, msg, advance, ask, _ = env
    t = now_ms()
    store.add_roster("ou_a2", t - 8 * 60 * MIN, t + 4 * MIN)
    assert eng.shift_reminders() == []
