"""Department announcements that only cc Trading Support must not open tickets."""
from helpdesk.config import is_announcement

NOTICE = """[Ops] Platform upgrade plan for next month

Hi @Operations Team @Back Office Team @Data Team
One. Background
The trading platform will move to a new server version next month. The
upgrade brings faster order routing and a new reporting feed for the data
team, and it retires two older plug-ins that are no longer supported.
Two. What changes
Order routing moves to the new gateway. Reports are generated hourly rather
than daily. The old plug-ins are switched off after the upgrade weekend.
Three. Plan
Step one: test the new gateway on the demo servers for one week.
Step two: move the live servers over a single weekend, one region at a time.
Four. Who does what
Operations: run the demo tests and sign off the switch.
Back Office: update the account groups to the new naming rule.
Data Team: confirm the new reporting feed matches the old one.
Five. Schedule
Demo tests: first week of the month.
Live switch: the weekend after the demo sign-off.
Six. Notes
Clients see no change to their accounts, spreads or leverage.

cc @Support Team A @Trading Support EN @Person One @Person Two @Person Three
"""


def test_cc_line_is_an_announcement():
    assert is_announcement(NOTICE)


def test_short_cc_notice_is_an_announcement():
    assert is_announcement("Server maintenance tonight 10pm.\ncc @Trading Support EN")


def test_fyi_line_counts_too():
    assert is_announcement("New sub-type added for Broker E.\nFYI @Trading Support EN")


def test_many_mentions_in_a_long_notice():
    body = "Policy update. " * 60
    assert is_announcement(body + "\n@a @b @c @d @e @f")


def test_a_real_inquiry_still_triggers():
    assert not is_announcement(
        "@Trading Support EN client 12345 cannot close his position, "
        "error 'market closed'. Please check, he has been waiting 20 minutes.")


def test_a_long_detailed_inquiry_still_triggers():
    q = ("@Trading Support EN account 998877 reports negative balance after "
         "the gold spike. " * 15)
    assert not is_announcement(q)


def test_tagging_two_teams_still_triggers():
    assert not is_announcement(
        "@Trading Support EN @Trading Support CN please help check order 55123, "
        "the client says it was filled at the wrong price.")


def test_empty_text_is_not_an_announcement():
    assert not is_announcement("")
