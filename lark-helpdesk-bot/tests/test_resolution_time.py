"""Resolution time is written as "2h 15m" next to the plain minutes."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk.config import F, S
from helpdesk.timeutil import now_ms

from test_engine import env, fields  # noqa: F401


def test_resolving_writes_a_readable_resolution_time(env):
    eng, store, msg, advance, ask, _ = env
    r = store.create_ticket({F["question"]: "x", F["status"]: S.ASSIGNED, F["source"]: "Lark",
                             F["created_at"]: now_ms(), F["assignee_id"]: "ou_a1"})
    advance(135)
    eng.resolve(r["record_id"], "ou_a1")
    f = fields(store, r)
    assert f[F["resolution_time"]] in ("2h 15m", "2h 14m", "2h 16m") or f[F["resolution_min"]] < 1


def test_old_rows_get_the_readable_form_filled_in(env):
    eng, store, msg, advance, ask, _ = env
    r = store.create_ticket({F["question"]: "x", F["status"]: S.RESOLVED,
                             F["resolution_min"]: 1563.4})
    eng.sync_response_times([store.get_ticket(r["record_id"])])
    assert fields(store, r)[F["resolution_time"]] == "1d 2h"
    r2 = store.create_ticket({F["question"]: "y", F["status"]: S.RESOLVED,
                              F["resolution_min"]: 95})
    eng.sync_response_times([store.get_ticket(r2["record_id"])])
    assert fields(store, r2)[F["resolution_time"]] == "1h 35m"


def test_resolved_by_hand_in_the_base_gets_a_resolve_time(env, monkeypatch):
    from helpdesk import config
    eng, store, msg, advance, ask, _ = env
    monkeypatch.setattr(config, "RESOLVE_STAMP_SINCE", 0)
    r = store.create_ticket({F["question"]: "x", F["status"]: S.ANSWERED,
                             F["created_at"]: now_ms(), F["assignee_id"]: "ou_a1"})
    advance(40)
    store.update_ticket(r["record_id"], {F["status"]: S.RESOLVED})   # typed in the Base
    eng.tick()
    f = fields(store, r)
    assert f.get(F["resolved_at"])
    assert f.get(F["resolution_time"])


def test_old_tickets_closed_by_hand_are_left_alone(env, monkeypatch):
    from helpdesk import config
    eng, store, msg, advance, ask, _ = env
    old = now_ms() - 5 * 86400000
    monkeypatch.setattr(config, "RESOLVE_STAMP_SINCE", now_ms() - 86400000)
    r = store.create_ticket({F["question"]: "x", F["status"]: S.RESOLVED, F["created_at"]: old})
    eng.stamp_manual_resolutions()
    assert not fields(store, r).get(F["resolved_at"])


def test_resolved_at_typed_by_hand_gets_minutes_worked_out(env):
    eng, store, msg, advance, ask, _ = env
    created = now_ms()
    r = store.create_ticket({F["question"]: "x", F["status"]: S.RESOLVED, F["created_at"]: created,
                             F["resolved_at"]: created + 95 * 60000})
    eng.stamp_manual_resolutions()
    f = fields(store, r)
    assert f.get(F["resolution_min"]) is not None
    assert f.get(F["resolution_time"])
