"""
One-off setup: create the Base tables the bot needs but that don't exist yet
(Status Log, Roster, Attendance), then write their ids into .env.

Run it once, from the project folder:

    python setup_tables.py

Safe to run again: tables that already exist are left alone.
"""
import re
import sys

from helpdesk import config
from helpdesk.config import F
from helpdesk.lark import LarkClient, LarkError

TEXT, NUMBER, SELECT, DATE, USER = 1, 2, 3, 5, 11


def text(name):
    return {"field_name": name, "type": TEXT}


def number(name):
    return {"field_name": name, "type": NUMBER, "property": {"formatter": "0.0"}}


def date(name):
    return {"field_name": name, "type": DATE,
            "property": {"date_formatter": "yyyy/MM/dd HH:mm", "auto_fill": False}}


def user(name):
    return {"field_name": name, "type": USER, "property": {"multiple": False}}


def select(name, options):
    return {"field_name": name, "type": SELECT,
            "property": {"options": [{"name": o} for o in options]}}


# The first field becomes the table's primary column, so it has to be text.
TABLES = [
    ("TABLE_STATUS_LOG", "Status Log", [
        text(F["log_agent_id"]),
        user(F["log_agent"]),
        select(F["log_status"], ["Online", "Break", "Offline"]),
        date(F["log_start"]),
        date(F["log_end"]),
        number(F["log_minutes"]),
        date(F["log_date"]),
    ]),
    ("TABLE_ROSTER", "Roster", [
        text("Shift"),
        user(F["roster_agent"]),
        date(F["roster_date"]),
        date(F["roster_start"]),
        date(F["roster_end"]),
    ]),
    ("TABLE_ATTENDANCE", "Attendance", [
        text(F["att_key"]),
        user(F["att_agent"]),
        date(F["att_date"]),
        date(F["att_planned_start"]),
        date(F["att_planned_end"]),
        date(F["att_first_online"]),
        date(F["att_last_offline"]),
        number(F["att_online_min"]),
        number(F["att_online_hours"]),
        number(F["att_break_min"]),
        number(F["att_late_min"]),
        number(F["att_early_min"]),
        number(F["att_adherence"]),
        number(F["att_tickets"]),
        select(F["att_on_duty"], ["On time", "Late", "Left early", "Not online", "No roster"]),
    ]),
]


def existing_tables(client):
    out, token = {}, None
    while True:
        q = {"page_size": 100}
        if token:
            q["page_token"] = token
        data = client._http("GET", f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables", query=q)
        for t in data.get("items") or []:
            out[t.get("name")] = t.get("table_id")
        if not data.get("has_more"):
            return out
        token = data.get("page_token")


def create_table(client, name, fields):
    data = client._http("POST", f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables",
                        {"table": {"name": name, "default_view_name": "Grid", "fields": fields}})
    return data.get("table_id")


def update_env(values, path=".env"):
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        print(f"! {path} not found - copy the ids in by hand.")
        return
    for key, tid in values.items():
        for i, line in enumerate(lines):
            if re.match(rf"^\s*{key}\s*=", line):
                lines[i] = f"{key}={tid}"
                break
        else:
            lines.append(f"{key}={tid}")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"\nUpdated {path} with {len(values)} table id(s).")


def main():
    if not config.APP_ID or not config.APP_SECRET:
        sys.exit("LARK_APP_ID / LARK_APP_SECRET are missing from .env")
    if not config.BASE_APP_TOKEN:
        sys.exit("BASE_APP_TOKEN is missing from .env")

    client = LarkClient()
    try:
        have = existing_tables(client)
    except LarkError as e:
        sys.exit(f"Could not read the Base. Check the app is published and has Base access.\n{e}")

    print("Tables already in the Base: " + ", ".join(sorted(have)) + "\n")
    found = {}
    for env_key, name, fields in TABLES:
        if name in have:
            print(f"= {name}: already there ({have[name]})")
            found[env_key] = have[name]
            continue
        try:
            tid = create_table(client, name, fields)
            print(f"+ {name}: created ({tid})")
            found[env_key] = tid
        except LarkError as e:
            print(f"! {name}: could not create - {e}")

    if found:
        update_env(found)
    print("\nDone. Now start the bot with:  python app.py")


if __name__ == "__main__":
    main()
