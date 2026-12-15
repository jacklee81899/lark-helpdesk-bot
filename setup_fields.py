"""
One-off setup: add the columns the bot needs that the Base doesn't have yet.

    python setup_fields.py

Safe to run again - existing columns are left alone, and nothing is renamed,
removed or overwritten. Your formula columns are not touched.
"""
import sys

from helpdesk import config
from helpdesk.config import F, S, CATEGORIES
from helpdesk.lark import LarkClient, LarkError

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
        text(F["all_categories"]),
        text(F["follow_ups"]),
        text(F["answer"]),
        text(F["response_time"]),
        text(F["work_response_time"]),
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
    ],
    "TABLE_AGENTS": [
        date(F["last_assigned_at"]),
    ],
}


def existing(client, table_id):
    names, token = set(), None
    while True:
        q = {"page_size": 100}
        if token:
            q["page_token"] = token
        data = client._http(
            "GET", f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables/{table_id}/fields",
            query=q)
        for f in data.get("items") or []:
            names.add(f.get("field_name"))
        if not data.get("has_more"):
            return names
        token = data.get("page_token")


def ensure_options(client, table_id, field_name, wanted):
    """Add missing choices to a single-select column, keeping the existing ones."""
    base = f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables/{table_id}/fields"
    field = None
    for f in client._http("GET", base, query={"page_size": 100}).get("items") or []:
        if f.get("field_name") == field_name:
            field = f
            break
    if not field:
        print(f"  ! {field_name}: column not found")
        return
    options = (field.get("property") or {}).get("options") or []
    have = {o.get("name") for o in options}
    missing = [w for w in wanted if w not in have]
    if not missing:
        print(f"  = {field_name}: all choices already there")
        return
    # Existing options are sent back with their ids so nothing is renumbered.
    options = options + [{"name": m} for m in missing]
    client._http("PUT", f"{base}/{field['field_id']}",
                 {"field_name": field_name, "type": field.get("type"),
                  "property": {"options": options}})
    print(f"  + {field_name}: added {', '.join(missing)}")


def main():
    if not config.APP_ID or not config.APP_SECRET:
        sys.exit("LARK_APP_ID / LARK_APP_SECRET are missing from .env")
    client = LarkClient()
    added = skipped = failed = 0

    for env_key, fields in WANTED.items():
        table_id = getattr(config, env_key, "")
        if not table_id:
            print(f"! {env_key} is not set in .env - skipping")
            continue
        have = existing(client, table_id)
        print(f"\n{env_key} ({table_id}) - {len(have)} existing column(s)")
        for spec in fields:
            name = spec["field_name"]
            if name in have:
                print(f"  = {name}: already there")
                skipped += 1
                continue
            try:
                client._http(
                    "POST",
                    f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables/{table_id}/fields",
                    spec)
                print(f"  + {name}: added")
                added += 1
            except LarkError as e:
                print(f"  ! {name}: FAILED - {e}")
                failed += 1

    if config.TABLE_TICKETS:
        print("\nTicket Status choices")
        try:
            ensure_options(client, config.TABLE_TICKETS, F["status"], [S.ON_HOLD])
        except LarkError as e:
            print(f"  ! could not update Ticket Status - {e}")

    print(f"\nAdded {added}, already there {skipped}, failed {failed}.")
    print("Now start the bot with:  python app.py")


if __name__ == "__main__":
    main()
