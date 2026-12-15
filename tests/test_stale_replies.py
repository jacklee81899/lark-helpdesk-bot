"""Staged replies that can never match a ticket are eventually given up on.

The older per-channel notification flows send subjects that name the channel
rather than the thread, so their rows carry no thread id. Left alone they
would be rescanned on every tick for the life of the base.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.config import RF
from helpdesk.timeutil import now_ms

from test_engine import env  # noqa: F401

HOUR = 3600 * 1000


def test_a_fresh_unmatched_row_is_kept(env):
    eng, store, *_ = env
    store.add_teams_reply({RF["thread_key"]: "[Teams-Reply] B-Broker B - EN",
                           RF["responder"]: "Bety Getachew",
                           RF["reply_at"]: now_ms()})
    assert eng.drain_teams_replies() == []
    assert len(store.teams_replies()) == 1


def test_an_old_row_with_no_thread_id_is_abandoned(env):
    eng, store, *_ = env
    store.add_teams_reply({RF["thread_key"]: "[Teams-Reply] B-Broker B - EN",
                           RF["responder"]: "Bety Getachew",
                           RF["reply_at"]: now_ms() - 3 * HOUR})
    assert eng.drain_teams_replies() == []
    assert store.teams_replies() == []


def test_an_old_row_whose_ticket_never_arrived_is_abandoned(env):
    eng, store, *_ = env
    store.add_teams_reply({RF["thread_key"]: "[Teams-Reply] 9999999999999",
                           RF["responder"]: "Danny Goh",
                           RF["reply_at"]: now_ms() - 3 * HOUR})
    assert eng.drain_teams_replies() == []
    assert store.teams_replies() == []


def test_a_row_with_no_timestamp_is_never_abandoned(env):
    # Without a time there is no way to tell how old it is, so it waits.
    eng, store, *_ = env
    store.add_teams_reply({RF["thread_key"]: "[Teams-Reply] 9999999999999",
                           RF["responder"]: "Danny Goh"})
    assert eng.drain_teams_replies() == []
    assert len(store.teams_replies()) == 1


def test_the_cutoff_is_configurable(env):
    eng, store, *_ = env
    store.add_teams_reply({RF["thread_key"]: "[Teams-Reply] B-CG - EN",
                           RF["responder"]: "Bety Getachew",
                           RF["reply_at"]: now_ms() - 3 * HOUR})
    original = config.REPLY_STALE_HOURS
    config.REPLY_STALE_HOURS = 24
    try:
        eng.drain_teams_replies()
        assert len(store.teams_replies()) == 1
    finally:
        config.REPLY_STALE_HOURS = original
