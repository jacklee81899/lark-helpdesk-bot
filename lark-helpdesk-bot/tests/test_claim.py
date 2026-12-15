"""Recording a reply that happened in Teams, where the bot cannot see it."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import timeutil
from helpdesk.config import F, S
from helpdesk.timeutil import parse_hhmm

from test_engine import MIN, T0, env, fields  # noqa: F401  (pytest fixture)


def _no(rec, store):
    return store.get_ticket(rec["record_id"])["fields"][F["ticket_no"]]


def test_claim_fills_responder_and_working_hours_sla(env):
    eng, store, msg, advance, ask, clock = env
    t = ask()[0]
    advance(20)
    out = eng.claim_reply(_no(t, store), "ou_a1")
    f = fields(store, t)
    assert f[F["first_responder"]] == "Agent 1"
    assert f[F["first_reply_at"]] == clock["t"]
    assert f[F["frt_sla_work"]] in ("Met", "Breached")
    assert "Agent 1" in out


def test_claim_accepts_a_time_you_type(env):
    eng, store, msg, advance, ask, clock = env
    t = ask()[0]
    advance(600)
    when = clock["t"] - 300 * MIN
    eng.claim_reply(_no(t, store), "ou_a1", when_ms=when)
    assert fields(store, t)[F["first_reply_at"]] == when


def test_claim_refuses_a_time_before_the_question(env):
    eng, store, msg, advance, ask, clock = env
    t = ask()[0]
    out = eng.claim_reply(_no(t, store), "ou_a1", when_ms=clock["t"] - 5 * MIN)
    assert "before" in out.lower()
    assert not fields(store, t).get(F["first_responder"])


def test_claim_does_not_overwrite_a_real_first_reply(env):
    eng, store, msg, advance, ask, clock = env
    t = ask()[0]
    advance(10)
    eng.agent_reply(t, "ou_a2", "already handled", via_dm=True)
    out = eng.claim_reply(_no(t, store), "ou_a1")
    assert "already shows" in out
    assert fields(store, t)[F["first_responder"]] == "Agent 2"


def test_claim_rejects_an_unknown_ticket_number(env):
    eng, store, msg, advance, ask, clock = env
    assert "No ticket" in eng.claim_reply("TS-99999", "ou_a1")


def test_parse_hhmm_reads_a_past_time_as_today():
    base = timeutil.day_start(T0) + 15 * 60 * MIN          # 15:00 local
    assert parse_hhmm("10:48", base) == timeutil.day_start(T0) + (10 * 60 + 48) * MIN
    assert parse_hhmm("1048", base) == parse_hhmm("10:48", base)


def test_parse_hhmm_reads_a_future_time_as_yesterday():
    base = timeutil.day_start(T0) + 9 * 60 * MIN           # 09:00 local
    assert parse_hhmm("23:50", base) < base


def test_parse_hhmm_rejects_rubbish():
    assert parse_hhmm("banana") is None
    assert parse_hhmm("25:00") is None
    assert parse_hhmm("") is None
