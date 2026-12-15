"""A re-tag in the same Teams thread within 30 minutes is not a new inquiry."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import config
from helpdesk.config import F, S
from helpdesk.timeutil import now_ms

from test_engine import env, fields  # noqa: F401

ROOT = "1795415369959"


def _link(msg_id, root=ROOT):
    return ("https://teams.microsoft.com/l/message/19%3Aabc%40thread.skype/"
            f"{msg_id}?groupId=g&createdTime={msg_id}&parentMessageId={root}")


def _tag(store, msg_id, root=ROOT, **extra):
    f = {F["question"]: "Trading Support EN please check", F["status"]: S.PENDING,
         F["source"]: "Teams", F["created_at"]: now_ms(), F["message_id"]: msg_id,
         F["chat_link"]: {"link": _link(msg_id, root), "text": "Open Teams message"}}
    f.update(extra)
    return store.create_ticket(f)


def test_a_retag_inside_30_minutes_is_not_counted(env):
    eng, store, msg, advance, ask, _ = env
    first = _tag(store, "1")
    advance(12)
    again = _tag(store, "2")
    merged = eng.merge_repeat_tags()
    assert len(merged) == 1
    # Folded into the first ticket: the row goes, the message is kept there.
    assert again["record_id"] not in store.tables["tickets"]
    assert "Trading Support EN please check" in fields(store, first)[F["follow_ups"]]
    assert fields(store, first)[F["status"]] == S.PENDING


def test_a_retag_after_30_minutes_is_a_new_inquiry(env):
    eng, store, msg, advance, ask, _ = env
    _tag(store, "1")
    advance(31)
    later = _tag(store, "2")
    assert eng.merge_repeat_tags() == []
    assert fields(store, later)[F["status"]] == S.PENDING


def test_the_window_runs_from_the_last_counted_tag(env):
    # 14:30 counted, 14:50 folded, 15:05 counted (35 min after 14:30),
    # 15:20 folded (15 min after 15:05).
    eng, store, msg, advance, ask, _ = env
    a = _tag(store, "1")
    advance(20); b = _tag(store, "2")
    advance(15); c = _tag(store, "3")
    advance(15); d = _tag(store, "4")
    eng.merge_repeat_tags()
    left = [x["record_id"] in store.tables["tickets"] for x in (a, b, c, d)]
    assert left == [True, False, True, False]


def test_tags_in_different_threads_are_separate(env):
    eng, store, msg, advance, ask, _ = env
    _tag(store, "1")
    advance(5)
    other = _tag(store, "9", root="9")
    assert eng.merge_repeat_tags() == []
    assert fields(store, other)[F["status"]] == S.PENDING


def test_an_answered_ticket_is_never_closed(env):
    eng, store, msg, advance, ask, _ = env
    _tag(store, "1")
    advance(5)
    answered = _tag(store, "2", **{F["first_reply_at"]: now_ms()})
    assert eng.merge_repeat_tags() == []
    assert fields(store, answered)[F["status"]] == S.PENDING


def test_the_rule_can_be_turned_off(env, monkeypatch):
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "REPEAT_TAG_MIN", 0)
    _tag(store, "1")
    advance(5)
    _tag(store, "2")
    assert eng.merge_repeat_tags() == []
