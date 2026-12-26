"""Lark Approval requests as tickets: card open = first response,
first agent comment = resolution time, Resolve sets neither."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from helpdesk import config
from helpdesk.approvals import ApprovalSync
from helpdesk.config import F, S, AgentStatus as A
from helpdesk.timeutil import now_ms

from test_engine import env, fields, MIN  # noqa: F401

FORM = json.dumps([{"name": "Department", "value": "CFD"},
                   {"name": "Country", "value": "Vietnam"},
                   {"name": "Empty", "value": ""}])
BA_FORM = json.dumps([{"name": "Request Type", "value": "Deactivation"},
                      {"name": "CRM ID", "value": "1000116"}])


class FakeLark:
    def __init__(self, clock):
        self.clock = clock
        self.tasks = {}          # (open_id, topic) -> [task]
        self.instances = {}
        self.comments_posted = []

    def approval_tasks(self, oid, topic):
        return self.tasks.get((oid, topic), [])

    def approval_instance(self, code):
        return self.instances[code]

    def approval_comment(self, code, oid, text):
        cid = f"c{len(self.comments_posted) + 100}"
        self.comments_posted.append((code, oid, text))
        self.instances[code]["comment_list"].append(
            {"id": cid, "open_id": oid, "comment": json.dumps({"text": text}),
             "create_time": str(self.clock["t"])})
        return cid

    def user_name(self, oid):
        return {"ou_tim": "Tim Hall"}.get(oid, "")

    def add(self, code, name, to="ou_a1", topic="1", form=FORM, cc=False):
        t = self.clock["t"]
        self.tasks.setdefault((to, topic), []).append(
            {"definition_name": name, "process_code": code, "urls": {"pc": f"https://x/{code}"}})
        inst = {"approval_name": name, "open_id": "ou_tim", "status": "PENDING",
                "start_time": str(t - 60 * MIN), "form": form, "comment_list": [],
                "task_list": [] if cc else [{"open_id": to, "start_time": str(t)}],
                "timeline": [{"type": "CC", "create_time": str(t),
                              "cc_user_list": [{"open_id": to}]}] if cc else []}
        self.instances[code] = inst
        return inst


@pytest.fixture
def ap(env, monkeypatch):
    eng, store, msg, advance, ask, clock = env
    monkeypatch.setattr(config, "APPROVALS", True)
    monkeypatch.setattr(config, "APPROVAL_SINCE", 1)
    lark = FakeLark(clock)
    sync = ApprovalSync(eng, lark)
    eng.approvals = sync
    eng.set_status("ou_a1", A.ONLINE)
    return eng, store, msg, advance, lark, sync


def only(store):
    rows = [t for t in store.all_tickets() if t["fields"].get(F["source"]) == config.APPROVAL_SOURCE]
    assert len(rows) == 1
    return rows[0]


def test_new_approval_becomes_a_queued_ticket_with_a_card(ap):
    eng, store, msg, advance, lark, sync = ap
    lark.add("I1", "Broker C Global | Showcase Account Application")
    sync.poll()
    t = only(store)
    f = t["fields"]
    assert f[F["status"]] == S.ASSIGNED and f[F["assignee_id"]] == "ou_a1"
    assert f[F["approval_type"]] == "Showcase Account"
    assert f[F["inquiry_type"]] == "Broker Back Office"
    assert f[F["approval_notice"]] == "Awaiting attention"
    assert "Country: Vietnam" in f[F["question"]] and "Empty" not in f[F["question"]]
    assert f[F["requester_name"]] == "Tim Hall"
    cards = [s for s in msg.sent if s[0] == "dm_card"]
    body = json.dumps(cards[-1][2])
    assert "Open in Approval" in body and "https://x/I1" in body
    sync.poll()                       # seen again next minute: no second ticket
    only(store)


def test_cc_and_partner_license_type(ap):
    eng, store, msg, advance, lark, sync = ap
    lark.add("I2", "Partner License Request", topic="17", form=BA_FORM, cc=True)
    lark.add("X", "Leave Request")    # another form: ignored
    sync.poll()
    f = only(store)["fields"]
    assert f[F["approval_notice"]] == "CC'd"
    assert f[F["category"]] == "BA" and f[F["ba_request_type"]] == "Deactivation"


def test_old_approvals_are_not_tickets(ap, monkeypatch):
    eng, store, msg, advance, lark, sync = ap
    monkeypatch.setattr(config, "APPROVAL_SINCE", now_ms() + 1)
    lark.add("I3", "VIP Swap-Free Application Request")
    sync.poll()
    assert not [t for t in store.all_tickets() if t["fields"].get(F["source"]) == config.APPROVAL_SOURCE]


def test_open_is_first_response_comment_is_resolution_resolve_sets_neither(ap):
    eng, store, msg, advance, lark, sync = ap
    lark.add("I4", "Broker B | MT Live Test Account Request")
    sync.poll()
    rid = only(store)["record_id"]
    advance(10)
    sync.opened(rid, "ou_a1")
    f = fields(store, {"record_id": rid})
    assert f[F["first_responder"]] == "Agent 1"
    assert f[F["card_opened_at"]] == f[F["first_reply_at"]]
    assert f[F["status"]] == S.ASSIGNED          # not answered until a comment
    eng.tick()                                   # mark_answered must leave it alone
    assert fields(store, {"record_id": rid})[F["status"]] == S.ASSIGNED
    advance(20)
    sync.opened(rid, "ou_a1")                    # a second press changes nothing
    assert fields(store, {"record_id": rid})[F["card_opened_at"]] == f[F["card_opened_at"]]
    # an agent comments in the Approval app 30 min after arrival
    lark.instances["I4"]["comment_list"].append(
        {"id": "c1", "open_id": "ou_a1", "comment": "Account created", "create_time": str(now_ms())})
    advance(5)                                   # bot sees it a few minutes later
    sync.poll()
    f = fields(store, {"record_id": rid})
    assert f[F["status"]] == S.ANSWERED
    assert f[F["first_comment_at"]] == now_ms() - 5 * MIN
    created = f[F["created_at"]]
    assert f[F["first_comment_at"]] - created == 30 * MIN
    res = f[F["resolution_min"]]
    advance(60)
    eng.resolve(rid, "ou_a1")
    f = fields(store, {"record_id": rid})
    assert f[F["status"]] == S.RESOLVED
    assert f[F["resolution_min"]] == res                     # Resolve did not move it
    assert f[F["resolved_at"]] == f[F["first_comment_at"]]
    eng.stamp_manual_resolutions()
    assert fields(store, {"record_id": rid})[F["resolution_min"]] == res


def test_resolve_without_comment_leaves_resolution_empty_and_warns(ap, monkeypatch):
    eng, store, msg, advance, lark, sync = ap
    monkeypatch.setattr(config, "RESOLVE_STAMP_SINCE", 0)
    lark.add("I5", "Showcase Account Application")
    sync.poll()
    rid = only(store)["record_id"]
    sync.opened(rid, "ou_a1")
    advance(15)
    eng.resolve(rid, "ou_a1")
    eng.stamp_manual_resolutions()
    f = fields(store, {"record_id": rid})
    assert f[F["status"]] == S.RESOLVED
    assert not f.get(F["resolved_at"]) and not f.get(F["resolution_min"])
    assert any("resolution time is still empty" in t for t in msg.texts("dm_text"))
    # a comment made after Resolve still records the resolution time
    advance(5)
    lark.instances["I5"]["comment_list"].append(
        {"id": "c9", "open_id": "ou_a1", "comment": "done", "create_time": str(now_ms())})
    sync.poll()
    f = fields(store, {"record_id": rid})
    assert f[F["resolution_min"]] and f[F["resolved_at"]] == f[F["first_comment_at"]]
    assert f[F["status"]] == S.RESOLVED


def test_card_reply_is_posted_as_a_comment_and_counted_once(ap):
    eng, store, msg, advance, lark, sync = ap
    lark.add("I6", "VIP Swap-Free Application Request")
    sync.poll()
    t = only(store)
    advance(12)
    err = eng.agent_reply(t, "ou_a1", "Swap-free enabled", via_dm=True)
    assert err is None
    assert lark.comments_posted == [("I6", "ou_a1", "Swap-free enabled")]
    sync.poll()                                  # the bot sees its own comment: not twice
    f = fields(store, t)
    assert f[F["agent_reply_count"]] == 1
    assert f[F["first_comment_at"]] and f[F["first_reply_at"]] == f[F["first_comment_at"]]
    assert "Swap-free enabled" in f[F["answer"]]


def test_requester_comment_is_shown_not_counted(ap):
    eng, store, msg, advance, lark, sync = ap
    lark.add("I7", "Showcase Account Application")
    sync.poll()
    lark.instances["I7"]["comment_list"].append(
        {"id": "r1", "open_id": "ou_tim", "comment": "any update?", "create_time": str(now_ms())})
    sync.poll()
    f = only(store)["fields"]
    assert "any update?" in f[F["follow_ups"]]
    assert not f.get(F["first_comment_at"])


def test_withdrawn_approval_closes_the_ticket(ap):
    eng, store, msg, advance, lark, sync = ap
    lark.add("I8", "Showcase Account Application")
    sync.poll()
    lark.instances["I8"]["status"] = "CANCELED"
    sync.poll()
    f = only(store)["fields"]
    assert f[F["status"]] == S.CLOSED and "withdrawn" in f[F["close_reason"]]


def test_paused_time_not_counted_in_resolution(ap):
    """Same rule as every other ticket: Pending other team pauses the clocks."""
    eng, store, msg, advance, lark, sync = ap
    lark.add("I9", "Showcase Account Application")
    sync.poll()
    rid = only(store)["record_id"]
    sync.opened(rid, "ou_a1")
    eng.pending_other(rid, "ou_a1", "waiting on dealing")
    advance(40)
    eng.resume(rid, "ou_a1")
    advance(10)
    lark.instances["I9"]["comment_list"].append(
        {"id": "c2", "open_id": "ou_a1", "comment": "ok", "create_time": str(now_ms())})
    sync.poll()
    f = fields(store, {"record_id": rid})
    assert f[F["resolution_min"]] <= 11
