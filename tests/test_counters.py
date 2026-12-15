"""A counter the Base hands back as text must not break the whole write.

The bug this guards: "Agent Replies" came back as "1", and ("1" or 0) + 1
raised TypeError. The reply had already been delivered, so the answer went
to the requester while the ticket silently kept no record of it.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F
from helpdesk.engine import as_int

from test_engine import env, fields  # noqa: F401


def test_a_text_counter_is_read_as_a_number():
    assert as_int("3") == 3
    assert as_int(3) == 3
    assert as_int(" 7 ") == 7


def test_junk_counts_as_zero():
    assert as_int(None) == 0
    assert as_int("") == 0
    assert as_int("   ") == 0
    assert as_int("not a number") == 0
    assert as_int([]) == 0


def test_a_reply_records_even_when_the_count_is_text(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["agent_reply_count"]: "2"})
    advance(5)
    eng.agent_reply(r, "ou_a1", "cleared on our side", via_dm=False)
    f = fields(store, r)
    assert f[F["first_responder"]] == "Agent 1"
    assert f[F["agent_reply_count"]] == 3
    assert "cleared on our side" in f[F["answer"]]


def test_a_reopen_counts_from_text(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    store.update_ticket(r["record_id"], {F["reopen_count"]: "4"})
    advance(5)
    eng.agent_reply(r, "ou_a1", "done", via_dm=False)
    eng.requester_followup(store.get_ticket(r["record_id"]), "ou_req1", "still broken")
    assert fields(store, r)[F["reopen_count"]] == 5
