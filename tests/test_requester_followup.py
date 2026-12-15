"""After Resolve, the same requester writing again in the thread brings the
ticket (and its card) back instead of raising a new inquiry."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.config import F, RF, S, AgentStatus as A

from test_engine import env, fields  # noqa: F401

ROOT = "1794302846128"
LINK = f"https://teams.microsoft.com/l/message/19:abc@thread.skype/{ROOT}?tenantId=x"
MIN = 60_000


def _teams_row(store, now, who="Lina Park", text="Is there anything else we can do?",
               mid=ROOT):
    return store.create_ticket({
        F["question"]: text, F["status"]: S.PENDING, F["source"]: "Teams",
        F["created_at"]: now, F["message_id"]: mid, F["requester_name"]: who,
        F["group_name"]: "B-Broker B - EN - Trading Related",
        F["chat_link"]: {"link": LINK if mid == ROOT else
                         f"https://teams.microsoft.com/l/message/19:abc@thread.skype/{mid}"
                         f"?tenantId=x&parentMessageId={ROOT}",
                         "text": "Open Teams message"}})


def _answer_and_resolve(eng, store, rec):
    eng.store.update_ticket(rec["record_id"], {F["assignee_id"]: "ou_a1",
                                               F["assignee"]: [{"id": "ou_a1"}]})
    t = store.get_ticket(rec["record_id"])
    eng.agent_reply(t, "ou_a1", "Let me have a look", via_dm=True)
    eng.resolve(rec["record_id"], "ou_a1")
    assert fields(store, rec)[F["status"]] == S.RESOLVED


def _online(eng, oid="ou_a1"):
    eng.set_status(oid, A.ONLINE)


def test_teams_retag_after_resolve_reopens_instead_of_new_ticket(env):
    eng, store, msg, advance, ask, clock = env
    _online(eng)
    first = _teams_row(store, clock["t"])
    _answer_and_resolve(eng, store, first)
    advance(120)                                    # well past the 30-min window
    again = _teams_row(store, clock["t"], text="Still not fixed, please check",
                       mid="1794399999999")
    eng.merge_repeat_tags()
    assert again["record_id"] not in store.tables["tickets"]
    f = fields(store, first)
    assert f[F["status"]] in (S.REOPENED, S.PENDING)
    assert "Still not fixed" in f[F["follow_ups"]]
    assert f[F["reopen_count"]] == 1


def test_teams_plain_reply_after_resolve_reopens(env):
    eng, store, msg, advance, ask, clock = env
    _online(eng)
    first = _teams_row(store, clock["t"])
    _answer_and_resolve(eng, store, first)
    advance(60)
    store.add_teams_reply({RF["thread_key"]: ROOT, RF["responder"]: "Lina Park",
                           RF["reply_at"]: clock["t"]})
    eng.drain_teams_replies()
    f = fields(store, first)
    assert f[F["status"]] in (S.REOPENED, S.PENDING)
    assert "replied in the Teams thread" in f[F["follow_ups"]]
    # the requester is never recorded as the responder
    assert "Lina" not in str(f.get(F["first_responder"]))
    assert store.teams_replies() == []


def test_a_different_person_tagging_later_is_still_a_new_inquiry(env):
    eng, store, msg, advance, ask, clock = env
    first = _teams_row(store, clock["t"])
    _answer_and_resolve(eng, store, first)
    advance(120)
    other = _teams_row(store, clock["t"], who="Carla Faria", mid="1794399999998")
    eng.merge_repeat_tags()
    assert fields(store, other)[F["status"]] == S.PENDING


def test_after_the_ticket_closes_a_new_tag_is_a_new_inquiry(env):
    eng, store, msg, advance, ask, clock = env
    first = _teams_row(store, clock["t"])
    store.update_ticket(first["record_id"], {F["status"]: S.CLOSED})
    advance(60)
    again = _teams_row(store, clock["t"], mid="1794399999997")
    eng.merge_repeat_tags()
    assert fields(store, again)[F["status"]] == S.PENDING


def test_lark_thread_reply_after_resolve_reopens_and_resends_card(env):
    eng, store, msg, advance, ask, clock = env
    _online(eng)
    rec = ask("Kindly clear the NB from MT 11064520")[0]
    t = store.get_ticket(rec["record_id"])
    assignee = t["fields"][F["assignee_id"]]
    eng.agent_reply(t, assignee, "Done", via_dm=True)
    eng.resolve(rec["record_id"], assignee)
    before = len(msg.texts("dm_card"))
    result, _ = eng.requester_followup(rec, t["fields"][F["requester_id"]], "Still showing NB")
    assert result == "reopened"
    assert fields(store, rec)[F["status"]] == S.REOPENED
    assert len(msg.texts("dm_card")) == before + 1
    assert len(store.all_tickets()) == 1


def test_on_hold_follow_up_stays_on_hold_pings_agent_and_shows_under_reply(env):
    eng, store, msg, advance, ask, clock = env
    _online(eng)
    rec = ask("Clear NB in both accounts")[0]
    t = store.get_ticket(rec["record_id"])
    agent = t["fields"][F["assignee_id"]]
    eng.agent_reply(t, agent, "Under review by Risk", via_dm=True)
    eng.hold(rec["record_id"], agent)
    advance(1)
    pings = len(msg.texts("dm_text"))
    updates = len(msg.texts("update"))
    result, _ = eng.requester_followup(rec, t["fields"][F["requester_id"]], "it's urgent please")
    assert result == "updated"
    f = fields(store, rec)
    assert f[F["status"]] == S.ON_HOLD
    assert len(msg.texts("dm_text")) == pings + 1
    assert "urgent" in msg.texts("dm_text")[-1]
    assert len(msg.texts("update")) == updates + 1
    from helpdesk import cards
    body = str(cards.ticket_card(store.get_ticket(rec["record_id"])))
    assert body.index("Under review by Risk") < body.index("it's urgent please")
    assert "Requester follow-ups" not in body


def test_conversation_orders_by_time():
    from helpdesk.cards import _conversation
    out = _conversation("[11/30 13:21] Alex Tan: under review",
                        "[11/30 13:22] Bety Getachew: urgent\n[11/30 13:10] Bety Getachew: hello")
    assert out.index("hello") < out.index("under review") < out.index("urgent")
    assert _conversation("[11/30 13:21] Jack: hi", "") == ""


def test_split_teams_reply_body():
    from helpdesk.engine import split_teams_reply
    assert split_teams_reply("Bety Getachew") == ("Bety Getachew", "")
    assert split_teams_reply("Bety Getachew || <p>it&#39;s urgent please</p>") == \
        ("Bety Getachew", "it's urgent please")
    assert split_teams_reply("Danny Goh\nHi, please wait a moment.") == \
        ("Danny Goh", "Hi, please wait a moment.")


def test_teams_reply_text_shows_on_the_card(env):
    eng, store, msg, advance, ask, clock = env
    _online(eng)
    rec = _teams_row(store, clock["t"], who="Bety Getachew")
    store.update_ticket(rec["record_id"], {F["assignee_id"]: "ou_a1",
                                           F["assignee"]: [{"id": "ou_a1"}]})
    eng.agent_reply(store.get_ticket(rec["record_id"]), "ou_a1", "Under review", via_dm=True)
    eng.hold(rec["record_id"], "ou_a1")
    advance(1)
    store.add_teams_reply({RF["thread_key"]: ROOT,
                           RF["responder"]: "Bety Getachew || it's urgent please",
                           RF["reply_at"]: clock["t"]})
    eng.drain_teams_replies()
    f = fields(store, rec)
    assert f[F["status"]] == S.ON_HOLD
    assert "Bety Getachew: it's urgent please" in f[F["follow_ups"]]
    advance(1)
    store.add_teams_reply({RF["thread_key"]: ROOT,
                           RF["responder"]: "Agent 1 || Risk is checking now",
                           RF["reply_at"]: clock["t"]})
    eng.drain_teams_replies()
    assert "Agent 1: Risk is checking now" in fields(store, rec)[F["answer"]]
