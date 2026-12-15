"""A re-tag folded into an earlier ticket never takes a reply, and the
Trading Support person who answered is the one recorded (TS-00083 / TS-00084)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, RF, S

from test_engine import env, fields  # noqa: F401

ROOT = "1794302846128"
LINK = f"https://teams.microsoft.com/l/message/19:abc@thread.skype/{ROOT}?tenantId=x"
T0 = 1_795_000_000_000
MIN = 60_000


def _ticket(store, created, status="Pending"):
    return store.create_ticket({
        F["question"]: "Trading Support EN please clear", F["status"]: status,
        F["source"]: "Teams", F["created_at"]: created, F["message_id"]: ROOT,
        F["requester_name"]: "Bety Getachew",
        F["chat_link"]: {"link": LINK, "text": "Open Teams message"}})


def _reply(store, who, at):
    store.add_teams_reply({RF["thread_key"]: ROOT, RF["responder"]: who,
                           RF["reply_at"]: at})


def test_a_merged_repeat_never_takes_a_reply(env):
    eng, store, msg, advance, ask, _ = env
    first = _ticket(store, T0)
    repeat = _ticket(store, T0 + 4 * MIN)
    advance(5)
    eng.merge_repeat_tags()
    assert repeat["record_id"] not in store.tables["tickets"]
    _reply(store, "Agent 1", T0 + 7 * MIN)
    eng.drain_teams_replies()
    _reply(store, "Bety Getachew", T0 + 40 * MIN)
    _reply(store, "Agent 1", T0 + 41 * MIN)
    eng.drain_teams_replies()
    assert fields(store, first)[F["first_responder"]] == "Agent 1"
    assert fields(store, first)[F["first_reply_at"]] == T0 + 7 * MIN


def test_support_reply_beats_an_earlier_outsider_in_the_same_batch(env):
    eng, store, msg, advance, ask, _ = env
    t = _ticket(store, T0)
    _reply(store, "Bety Getachew", T0 + 5 * MIN)
    _reply(store, "Someone Else", T0 + 6 * MIN)
    _reply(store, "Agent 2", T0 + 7 * MIN)
    _reply(store, "Bety Getachew", T0 + 8 * MIN)
    eng.drain_teams_replies()
    f = fields(store, t)
    assert f[F["first_responder"]] == "Agent 2"
    assert f[F["first_reply_at"]] == T0 + 7 * MIN


def test_first_support_reply_is_kept(env):
    eng, store, msg, advance, ask, _ = env
    t = _ticket(store, T0)
    _reply(store, "Agent 1", T0 + 5 * MIN)
    _reply(store, "Agent 2", T0 + 6 * MIN)
    eng.drain_teams_replies()
    assert fields(store, t)[F["first_responder"]] == "Agent 1"


def test_repair_clears_a_reply_already_on_a_merged_repeat(env):
    eng, store, msg, advance, ask, _ = env
    rep = _ticket(store, T0, status=S.NOT_INQUIRY)
    store.update_ticket(rep["record_id"], {
        F["close_reason"]: "Repeat tag within 30 min of TS-00083",
        F["first_responder"]: "Bety Getachew (Other team)",
        F["first_reply_at"]: T0 + 38 * MIN})
    assert eng.clear_repeat_replies(store.all_tickets())
    f = fields(store, rep)
    assert not f.get(F["first_responder"]) and not f.get(F["first_reply_at"])
