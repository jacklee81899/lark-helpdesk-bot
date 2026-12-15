"""Clearing a column must actually reach Lark, not be silently dropped.

The bug this guards: _clean() stripped None from every payload, so
"empty this cell" became a write of nothing. The command reported success
and the old value stayed on the ticket.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.store import _clean


def test_an_update_keeps_none_so_the_cell_is_emptied():
    assert _clean({"First support responder": None, "Ticket Status": "Pending"},
                  keep_none=True) == {"First support responder": None,
                                      "Ticket Status": "Pending"}


def test_a_create_still_drops_none():
    assert _clean({"First support responder": None,
                   "Ticket Status": "Pending"}) == {"Ticket Status": "Pending"}


def test_calculated_columns_are_stripped_either_way():
    ro = next(iter(config.READ_ONLY_FIELDS))
    assert ro not in _clean({ro: "x"}, keep_none=True)
    assert ro not in _clean({ro: "x"})


def test_update_ticket_forwards_the_none(monkeypatch):
    """The real store must send the None through to the API call."""
    from helpdesk import store as store_mod

    sent = {}

    class FakeClient:
        def update_record(self, table, rid, fields):
            sent.update(fields)
            return {"record_id": rid, "fields": fields}

    s = store_mod.BaseStore(FakeClient())
    s.update_ticket("rec1", {"First support responder": None})
    assert "First support responder" in sent
    assert sent["First support responder"] is None
