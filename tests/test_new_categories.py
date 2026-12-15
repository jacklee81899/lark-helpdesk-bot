"""Categories added to the Base on 27 Nov: MT5, transfer wallet, bonus, password, swap."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.classifier import classify
from helpdesk.config import CATEGORIES


@pytest.mark.parametrize("text,cat", [
    ("client forgot password for account 1234567, please reset", "password"),
    ("Client cannot login to his account", "password"),
    ("please help transfer from wallet to trading account 556677", "transfer wallet"),
    ("internal transfer stuck for client", "transfer wallet"),
    ("why is swap charged on this position", "swap"),
    ("client requests swap-free islamic account", "swap"),
    ("deposit bonus not credited", "bonus"),
    ("client asking about MT5 account details", "MT5"),
    ("MetaTrader 5 question from client", "MT5"),
])
def test_new_categories(text, cat):
    assert classify(text)[0] == cat


def test_problem_still_beats_platform():
    # MT5 is mentioned in passing; the problem decides the category.
    assert classify("MT5 order rejected for client")[0] == "Order Failed"
    assert classify("please clear nb on MT5 account 123")[0] == "Negative Balance"


def test_names_match_the_base_options():
    for name in ("MT5", "transfer wallet", "bonus", "password", "swap"):
        assert name in CATEGORIES
    assert CATEGORIES[-1] == "Other Trading Inquiry"
