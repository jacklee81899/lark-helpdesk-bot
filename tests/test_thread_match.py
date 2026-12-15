"""A Teams thread reply is credited to the ticket raised in that same thread."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.config import F, RF, thread_root

from test_engine import env, fields  # noqa: F401

ROOT = "1795669594475"
MENTION = "1795672533625"

# The launcher URL Lark stores, percent-encoded (ids made up).
LINK = ("https://teams.microsoft.com/dl/launcher/launcher.html?url=%2F_%23%2Fl"
        "%2Fmessage%2F19%3A0000aaaabbbbccccddddeeeeffff1111%40thread.skype"
        f"%2F{MENTION}%3FgroupId%3D00000000-0000-0000-0000-000000000001"
        "%26tenantId%3D00000000-0000-0000-0000-000000000002"
        f"%26createdTime%3D{MENTION}%26parentMessageId%3D{ROOT}&type=message")


def test_an_in_thread_mention_resolves_to_the_thread_root():
    assert thread_root(LINK, MENTION) == ROOT


def test_a_thread_starter_is_its_own_root():
    plain = f"https://teams.microsoft.com/l/message/19:abc@thread.skype/{ROOT}?tenantId=x"
    assert thread_root(plain, ROOT) == ROOT


def test_no_link_falls_back_to_the_message_id():
    assert thread_root(None, MENTION) == MENTION
    assert thread_root("", "") is None


def _ticket(store, link, message_id, created=1795000000000):
    return store.create_ticket({
        F["question"]: "Clear NB", F["status"]: "Pending",
        F["source"]: "Teams", F["created_at"]: created,
        F["message_id"]: message_id,
        F["chat_link"]: {"link": link, "text": "Open Teams message"}})


def test_the_reply_lands_on_the_ticket_from_its_own_thread(env):
    eng, store, msg, advance, ask, _ = env
    mine = _ticket(store, LINK, MENTION)
    other = _ticket(store, LINK.replace(ROOT, "1700000000000"), "1700000000001")
    store.add_teams_reply({RF["thread_key"]: ROOT,
                           RF["responder"]: "Danny Goh",
                           RF["reply_at"]: 1795672600000})
    assert eng.drain_teams_replies()
    assert fields(store, mine)[F["first_responder"]] == "Danny Goh"
    assert not fields(store, other).get(F["first_responder"])


def test_a_reply_with_no_ticket_yet_is_left_for_the_next_tick(env):
    eng, store, msg, advance, ask, _ = env
    store.add_teams_reply({RF["thread_key"]: "9999999999999",
                           RF["responder"]: "Danny Goh"})
    assert eng.drain_teams_replies() == []
    assert len(store.teams_replies()) == 1


def test_a_processed_row_is_never_applied_twice(env):
    eng, store, msg, advance, ask, _ = env
    _ticket(store, LINK, MENTION)
    store.add_teams_reply({RF["thread_key"]: ROOT, RF["responder"]: "Danny Goh"})
    assert eng.drain_teams_replies()
    assert eng.drain_teams_replies() == []


def test_an_already_answered_ticket_keeps_its_first_responder(env):
    eng, store, msg, advance, ask, _ = env
    rid = _ticket(store, LINK, MENTION)
    store.update_ticket(rid["record_id"], {F["first_responder"]: "Chris Wong",
                                           F["first_reply_at"]: 1795672000000})
    store.add_teams_reply({RF["thread_key"]: ROOT, RF["responder"]: "Danny Goh"})
    eng.drain_teams_replies()
    assert fields(store, rid)[F["first_responder"]] == "Chris Wong"


def test_a_blank_responder_is_ignored(env):
    eng, store, msg, advance, ask, _ = env
    _ticket(store, LINK, MENTION)
    store.add_teams_reply({RF["thread_key"]: ROOT, RF["responder"]: ""})
    assert eng.drain_teams_replies() == []
