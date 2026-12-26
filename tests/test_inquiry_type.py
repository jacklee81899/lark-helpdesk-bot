"""Inquiry type is only ever Sales Group or Broker Back Office."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.config import F, S

from test_engine import env, fields  # noqa: F401


def test_only_two_types():
    assert config.INQUIRY_TYPES == ["Sales Group", "Broker Back Office"]
    assert config.inquiry_type("B-Broker B - EN - Trading Related") == "Sales Group"
    assert config.inquiry_type("XYZ Broker Back Office") == "Broker Back Office"
    assert config.inquiry_type("") == "Sales Group"


def test_old_sales_label_is_corrected(env):
    eng, store, msg, advance, ask, _ = env
    r = store.create_ticket({F["question"]: "hi", F["group_name"]: "B-Broker G - EN - Trading Related",
                             F["inquiry_type"]: "Sales", F["status"]: S.RESOLVED,
                             F["created_at"]: 1})
    eng.fill_blanks(store.all_tickets())
    assert fields(store, r)[F["inquiry_type"]] == "Sales Group"
