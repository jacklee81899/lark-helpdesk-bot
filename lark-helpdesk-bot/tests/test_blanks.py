"""No reply column is left silently empty - each blank says which kind it is."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S

from test_engine import env, fields  # noqa: F401


def _cols(eng, store, rec):
    f = fields(store, rec)
    return [f.get(F[k]) for k in eng.BLANK_COLUMNS]


def test_an_open_ticket_reads_awaiting_reply(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    eng.tick()
    assert _cols(eng, store, r) == [eng.AWAITING] * 4


def test_a_real_answer_replaces_the_placeholder(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    eng.tick()
    advance(10)
    eng.agent_reply(r, "ou_a1", "cleared", via_dm=False)
    f = fields(store, r)
    assert f[F["first_responder"]] == "Agent 1"
    assert f[F["frt_sla_work"]] in ("Met", "Breached")
    assert eng.AWAITING not in _cols(eng, store, r)


def test_a_later_tick_never_overwrites_a_real_answer(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    advance(10)
    eng.agent_reply(r, "ou_a1", "cleared", via_dm=False)
    eng.tick()
    assert fields(store, r)[F["first_responder"]] == "Agent 1"


def test_a_follow_up_row_reads_not_applicable(env):
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "cc Trading Support EN",
                               F["requester_name"]: "Grace Ho",
                               F["status"]: S.PENDING, F["created_at"]: 1})
    eng.tick()
    f = fields(store, row)
    assert f[F["status"]] == S.NOT_INQUIRY
    assert f[F["first_responder"]] == eng.NOT_APPLICABLE


def test_a_closed_ticket_with_no_reply_reads_not_recorded(env):
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    eng.close_backlog()
    assert fields(store, r)[F["first_responder"]] == eng.UNKNOWN


def test_the_three_labels_are_distinct(env):
    eng, store, msg, advance, ask, _ = env
    assert len({eng.AWAITING, eng.UNKNOWN, eng.NOT_APPLICABLE}) == 3


def test_closed_rows_are_reached_too(env):
    """The startup pass covers every row, not only the open ones."""
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    eng.close_backlog()
    store.update_ticket(r["record_id"], {F["first_responder"]: None,
                                         F["response_time"]: None,
                                         F["work_response_time"]: None,
                                         F["frt_sla_work"]: None})
    assert r["record_id"] not in {t["record_id"] for t in store.open_tickets()}
    eng.fill_blanks(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == eng.UNKNOWN


# ------------------------------------------------- category and chat link
def test_a_row_from_another_workflow_gets_a_category(env):
    """Rows arriving with a status set never passed through adopt_unprocessed."""
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "client has a negative balance on IB 959312",
                               F["requester_name"]: "Bety Getachew",
                               F["status"]: S.PENDING, F["created_at"]: 1})
    assert not fields(store, row).get(F["category"])
    eng.fill_blanks(store.all_tickets())
    assert fields(store, row)[F["category"]] == "Negative Balance"


def test_a_row_gets_a_link_back_to_its_group(env):
    eng, store, msg, advance, ask, _ = env
    row = store.create_ticket({F["question"]: "please check", F["chat_id"]: "oc_abc123",
                               F["group_name"]: "Broker Back Office Broker F",
                               F["status"]: S.PENDING, F["created_at"]: 1})
    eng.fill_blanks(store.all_tickets())
    link = fields(store, row)[F["chat_link"]]
    assert "oc_abc123" in link["link"]
    assert link["text"] == "Broker Back Office Broker F"


def test_an_existing_link_is_never_replaced(env):
    eng, store, msg, advance, ask, _ = env
    teams = {"link": "https://teams.microsoft.com/l/message/19:abc", "text": "Open Teams message"}
    row = store.create_ticket({F["question"]: "please check", F["chat_id"]: "oc_abc123",
                               F["chat_link"]: teams, F["status"]: S.PENDING,
                               F["created_at"]: 1})
    eng.fill_blanks(store.all_tickets())
    assert fields(store, row)[F["chat_link"]] == teams


def test_a_placeholder_is_relabelled_when_the_status_changes(env):
    """Awaiting reply must not survive the ticket being closed."""
    eng, store, msg, advance, ask, _ = env
    r = ask()[0]
    eng.fill_blanks(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == eng.AWAITING
    store.update_ticket(r["record_id"], {F["status"]: S.CLOSED})
    eng.fill_blanks(store.all_tickets())
    assert fields(store, r)[F["first_responder"]] == eng.UNKNOWN


def test_a_catch_all_category_is_revisited(env):
    """Rows filed as Other before 'clear nb' was a keyword get re-read."""
    eng, store, msg, advance, ask, _ = env
    r = ask("Trading Support EN please clear nb")[0]
    store.update_ticket(r["record_id"], {F["category"]: "Other Trading Inquiry"})
    eng.fill_blanks(store.all_tickets())
    assert fields(store, r)[F["category"]] == "Negative Balance"


def test_a_real_category_is_never_overwritten(env):
    eng, store, msg, advance, ask, _ = env
    r = ask("Trading Support EN please clear nb")[0]
    store.update_ticket(r["record_id"], {F["category"]: "Slippage"})
    eng.fill_blanks(store.all_tickets())
    assert fields(store, r)[F["category"]] == "Slippage"
