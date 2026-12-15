"""Sales often type the team name instead of @-mentioning the bot."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import addressed_to_us


def test_plain_text_mentions_count():
    assert addressed_to_us("Hello Trading Support EN, please clear negative balance")
    assert addressed_to_us("cc Trading Support EN")
    assert addressed_to_us("kindly check this trading support")


def test_an_at_mention_still_counts():
    assert addressed_to_us("@Trading Support En client ID 2223 cannot withdraw")


def test_ordinary_chatter_is_ignored():
    assert not addressed_to_us("Thank you for your assistance.")
    assert not addressed_to_us("Amin NematpourM / Omid Kazemi / CG Risk")
    assert not addressed_to_us("the client is unable to withdraw funds")
    assert not addressed_to_us("")
    assert not addressed_to_us(None)
