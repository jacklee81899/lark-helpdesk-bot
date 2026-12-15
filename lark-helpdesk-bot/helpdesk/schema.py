"""
Columns the bot needs in the Base, and a check that adds any that are missing.

Run at startup so a new build never depends on someone remembering to run a
setup script first. Existing columns are never renamed, retyped or removed,
and the Base's own formula columns are left alone.
"""
import logging

from . import config
from .config import CATEGORIES, INQUIRY_TYPES, F, S

log = logging.getLogger("helpdesk.schema")

TEXT, NUMBER, SELECT, DATE, CHECKBOX, USER = 1, 2, 3, 5, 7, 11


def text(n):
    return {"field_name": n, "type": TEXT}


def number(n):
    return {"field_name": n, "type": NUMBER, "property": {"formatter": "0.0"}}


def date(n):
    return {"field_name": n, "type": DATE,
            "property": {"date_formatter": "yyyy/MM/dd HH:mm", "auto_fill": False}}


def checkbox(n):
    return {"field_name": n, "type": CHECKBOX}


def user(n):
    return {"field_name": n, "type": USER, "property": {"multiple": False}}


def select(n, options):
    return {"field_name": n, "type": SELECT,
            "property": {"options": [{"name": o} for o in options]}}


WANTED = {
    "TABLE_TICKETS": [
        select(F["category"], CATEGORIES),
        select(F["inquiry_type"], INQUIRY_TYPES),
        text(F["all_categories"]),
        text(F["follow_ups"]),
        text(F["answer"]),
        text(F["response_time"]),
        text(F["work_response_time"]),
        text(F["resolution_time"]),
        date(F["hold_started_at"]),
        number(F["hold_min"]),
        text(F["hold_remark"]),
        select(F["frt_sla_work"], ["Met", "Breached"]),
        user(F["requester"]),
        text(F["requester_id"]),
        text(F["chat_id"]),
        text(F["assignee_id"]),
        number(F["queue_min"]),
        date(F["last_requester_reply_at"]),
        number(F["agent_reply_count"]),
        user(F["resolved_by"]),
        number(F["resolution_min"]),
        select(F["res_sla"], ["Met", "Breached"]),
        text(F["close_reason"]),
        text(F["card_msg_id"]),
        checkbox(F["frt_alerted"]),
        checkbox(F["res_alerted"]),
        # Lark Approval tickets
        select(F["approval_type"], config.APPROVAL_TYPES),
        select(F["ba_request_type"], ["Reactivation", "Deactivation"]),
        select(F["approval_notice"], config.APPROVAL_NOTICES),
        text(F["approval_code"]),
        select(F["approval_status"], config.APPROVAL_STATUSES),
        text(F["approval_link"]),
        date(F["card_opened_at"]),
        date(F["first_comment_at"]),
        text(F["approval_comment_ids"]),
    ],
    "TABLE_AGENTS": [date(F["last_assigned_at"])],
    "TABLE_ROSTER": [text(F["roster_key"]), text(F["roster_code"])],
    "TABLE_ATTENDANCE": [text(F["att_week"])],
}


def _fields(client, table_id):
    base = f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables/{table_id}/fields"
    names, token = set(), None
    while True:
        q = {"page_size": 100}
        if token:
            q["page_token"] = token
        data = client._http("GET", base, query=q)
        for f in data.get("items") or []:
            names.add(f.get("field_name"))
        if not data.get("has_more"):
            return names
        token = data.get("page_token")


def ensure_columns(client):
    """Add any missing column. Returns the names it created."""
    created = []
    for env_key, specs in WANTED.items():
        table_id = getattr(config, env_key, "")
        if not table_id:
            continue
        base = f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables/{table_id}/fields"
        have = _fields(client, table_id)
        for spec in specs:
            if spec["field_name"] in have:
                continue
            try:
                client._http("POST", base, spec)
                created.append(spec["field_name"])
            except Exception as e:
                log.warning("could not add the column %s: %s", spec["field_name"], e)
    return created
