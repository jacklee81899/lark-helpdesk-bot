"""Grace and Sam both CC us and answer for us. Telling those apart."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S

from test_engine import env, fields  # noqa: F401

GROUP = "B-Broker B - EN - Trading Related"


def _sales_question(store, text="client cannot withdraw", group=GROUP, when=1):
    return store.create_ticket({F["question"]: text, F["requester_name"]: "Lucia Amorim",
                                F["group_name"]: group, F["status"]: S.PENDING,
                                F["created_at"]: when})


def _senior_message(store, text, who="Grace Ho", group=GROUP, when=2):
    return store.create_ticket({F["question"]: text, F["requester_name"]: who,
                                F["group_name"]: group, F["status"]: S.PENDING,
                                F["created_at"]: when})


def test_a_senior_answer_is_credited_to_the_open_ticket(env):
    eng, store, msg, advance, ask, _ = env
    q = _sales_question(store)
    a = _senior_message(store, "Hi Lucia Amorim, thank you for your patience - cleared now.")
    eng.tick()

    answered = fields(store, q)
    assert answered[F["first_responder"]] == "Grace Ho"
    assert "thank you for your patience" in answered[F["answer"]]
    assert answered[F["status"]] == S.ANSWERED

    row = fields(store, a)
    assert row[F["status"]] == S.NOT_INQUIRY
    assert "Senior answer by Grace Ho" in row[F["close_reason"]]
    assert answered[F["ticket_no"]] in row[F["close_reason"]]   # traceable


def test_a_plain_cc_with_nothing_open_stays_a_follow_up(env):
    eng, store, msg, advance, ask, _ = env
    a = _senior_message(store, "cc Trading Support EN")
    eng.tick()
    row = fields(store, a)
    assert row[F["status"]] == S.NOT_INQUIRY
    assert row[F["close_reason"]] == "Trading Support follow-up, not a question"


def test_the_bot_does_not_guess_when_two_tickets_are_waiting(env):
    """Two open questions in one group: a person decides, not the bot."""
    eng, store, msg, advance, ask, _ = env
    q1 = _sales_question(store, "first question")
    q2 = _sales_question(store, "second question")
    a = _senior_message(store, "Hi, this is sorted.")
    eng.tick()
    for q in (q1, q2):
        assert fields(store, q)[F["first_responder"]] == eng.AWAITING
    assert fields(store, a)[F["close_reason"]] == "Trading Support follow-up, not a question"


def test_a_question_in_another_group_is_never_credited(env):
    eng, store, msg, advance, ask, _ = env
    q = _sales_question(store, group="B-Broker E - EN - Trading Related")
    a = _senior_message(store, "Hi, this is sorted.", group=GROUP)
    eng.tick()
    assert fields(store, q)[F["first_responder"]] == eng.AWAITING
    assert fields(store, a)[F["close_reason"]] == "Trading Support follow-up, not a question"


def test_an_already_answered_ticket_is_not_overwritten(env):
    eng, store, msg, advance, ask, _ = env
    q = _sales_question(store)
    eng.agent_reply({"record_id": q["record_id"]}, "ou_a1", "already done", via_dm=False)
    a = _senior_message(store, "Hi, adding to this.")
    eng.tick()
    assert fields(store, q)[F["first_responder"]] == "Agent 1"
    assert fields(store, a)[F["close_reason"]] == "Trading Support follow-up, not a question"
