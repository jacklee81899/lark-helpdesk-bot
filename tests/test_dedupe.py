"""Five tags in a row from one person is one inquiry, not five."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S

from test_engine import env, fields  # noqa: F401

GROUP = "B-Broker B - EN - Trading Related"


def _ask(eng, text, who="Bety Getachew", oid="ou_bety", group=GROUP, chat="oc_bd"):
    return eng.new_inquiry(question=text, requester_id=oid, requester_name=who,
                           chat_id=chat, group_name=group, message_id="om_" + text[:8])


def test_repeat_tags_fold_into_one_ticket(env):
    eng, store, msg, advance, ask, _ = env
    first = _ask(eng, "Still not cleared Trading Support EN")
    advance(2)
    again = _ask(eng, "Trading Support EN")
    advance(1)
    third = _ask(eng, "Trading Support EN")
    assert again["record_id"] == first["record_id"]
    assert third["record_id"] == first["record_id"]
    assert len(store.open_tickets()) == 1


def test_the_nudges_are_kept_as_follow_ups(env):
    eng, store, msg, advance, ask, _ = env
    first = _ask(eng, "please clear negative balance")
    advance(2)
    _ask(eng, "Could someone please assist me with this?")
    follow = fields(store, first)[F["follow_ups"]]
    assert "Could someone please assist me with this?" in follow


def test_a_different_person_still_gets_their_own_ticket(env):
    eng, store, msg, advance, ask, _ = env
    _ask(eng, "first question")
    advance(2)
    _ask(eng, "different question", who="Lucia Amorim", oid="ou_lucia")
    assert len(store.open_tickets()) == 2


def test_the_same_person_in_another_group_gets_their_own_ticket(env):
    eng, store, msg, advance, ask, _ = env
    _ask(eng, "first question")
    advance(2)
    _ask(eng, "second question", group="B-Broker E - EN - Trading Related", chat="oc_broker e")
    assert len(store.open_tickets()) == 2


def test_a_genuinely_new_inquiry_later_is_not_folded(env):
    eng, store, msg, advance, ask, _ = env
    _ask(eng, "first question")
    advance(35)                      # past the 30-minute window
    _ask(eng, "a new problem entirely")
    assert len(store.open_tickets()) == 2


def test_folding_does_not_consume_a_second_agent_slot(env):
    eng, store, msg, advance, ask, _ = env
    from helpdesk.config import AgentStatus as A
    eng.set_status("ou_a1", A.ONLINE)
    first = _ask(eng, "please clear nb")
    advance(1)
    _ask(eng, "Trading Support EN")
    assert len(store.open_tickets()) == 1
    assert fields(store, first)[F["assignee_id"]] == "ou_a1"


def test_a_teams_row_with_no_chat_id_folds_on_the_group_name(env):
    """Teams rows have no Lark chat id, so the group name is all there is."""
    eng, store, msg, advance, ask, _ = env
    first = eng.new_inquiry(question="please clear nb", source="Teams",
                            requester_name="Bety Getachew", group_name=GROUP)
    advance(2)
    again = eng.new_inquiry(question="Trading Support EN", source="Teams",
                            requester_name="Bety Getachew", group_name=GROUP)
    assert again["record_id"] == first["record_id"]


def test_teams_rows_from_different_groups_stay_apart(env):
    eng, store, msg, advance, ask, _ = env
    eng.new_inquiry(question="q1", source="Teams", requester_name="Bety Getachew",
                    group_name=GROUP)
    advance(2)
    eng.new_inquiry(question="q2", source="Teams", requester_name="Bety Getachew",
                    group_name="B-CG - EN - Trading Related")
    assert len(store.open_tickets()) == 2
