"""Broker Back Office groups: Lark groups from other departments."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.config import F
from helpdesk.report import build_weekly_report

from test_engine import T0, env, fields  # noqa: F401


def test_the_five_broker_groups_are_recognised():
    for g in ["Broker Back Office Broker F", "Broker Back Office Broker A",
              "Broker Back Office Broker E", "Broker Back Office Broker D",
              "Broker Back Office Broker C"]:
        assert config.inquiry_type(g) == "Broker Back Office", g


def test_a_renamed_broker_group_still_matches():
    assert config.inquiry_type("Broker Back Office Broker E (archived)") == "Broker Back Office"
    assert config.inquiry_type("broker back office broker f") == "Broker Back Office"


def test_sales_groups_are_not_mistaken_for_broker():
    for g in ["B-Broker B - EN - Trading Related", "CE EN x BBO x Payment",
              "Direct message", ""]:
        assert config.inquiry_type(g) == "Sales Group", g


def test_new_ticket_is_tagged_with_its_side_of_the_house(env):
    eng, store, msg, advance, ask, clock = env
    rec = eng.new_inquiry(question="client cannot withdraw", requester_id="ou_other",
                          requester_name="Nadia", chat_id="oc_dp",
                          group_name="Broker Back Office Broker F", message_id="om_dp1")
    assert fields(store, rec)[F["inquiry_type"]] == "Broker Back Office"


def _row(group, cat="PAMM", when=T0):
    return {"fields": {F["created_at"]: when, F["group_name"]: group,
                       F["category"]: cat, F["requester_name"]: "X",
                       F["inquiry_type"]: config.inquiry_type(group)}}


def test_report_splits_sales_from_broker_and_names_the_groups():
    rows = [_row("B-Broker B - EN - Trading Related"),
            _row("Broker Back Office Broker F"),
            _row("Broker Back Office Broker F"),
            _row("Broker Back Office Broker E")]
    out = build_weekly_report(rows, T0 - 1, T0 + 1, lambda o: o, 30)
    assert "Sales Group: 1" in out
    assert "Broker Back Office: 3" in out
    assert "Broker Back Office Broker F: 2" in out
    assert "Broker Back Office Broker E: 1" in out


def test_report_omits_the_broker_breakdown_when_there_is_none():
    out = build_weekly_report([_row("B-Broker B - EN - Trading Related")],
                              T0 - 1, T0 + 1, lambda o: o, 30)
    assert "Broker Back Office, by group" not in out
