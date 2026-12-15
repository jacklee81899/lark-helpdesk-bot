"""
Read-only: list every table in the Base and the exact name/type of each column,
and write it to base_schema.txt so the field map can be lined up with reality.

    python inspect_base.py
"""
import sys

from helpdesk import config
from helpdesk.lark import LarkClient, LarkError

TYPES = {1: "Text", 2: "Number", 3: "Single select", 4: "Multi select", 5: "Date",
         7: "Checkbox", 11: "Person", 13: "Phone", 15: "URL", 17: "Attachment",
         18: "Link", 19: "Lookup", 20: "Formula", 21: "Two-way link", 22: "Location",
         23: "Group chat", 1001: "Created time", 1002: "Modified time",
         1003: "Created by", 1004: "Modified by", 1005: "Auto number"}


def paged(client, path, key="items"):
    out, token = [], None
    while True:
        q = {"page_size": 100}
        if token:
            q["page_token"] = token
        data = client._http("GET", path, query=q)
        out.extend(data.get(key) or [])
        if not data.get("has_more"):
            return out
        token = data.get("page_token")


def main():
    if not config.APP_ID or not config.APP_SECRET:
        sys.exit("LARK_APP_ID / LARK_APP_SECRET are missing from .env")
    client = LarkClient()
    base = f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}"
    lines = []

    try:
        tables = paged(client, f"{base}/tables")
    except LarkError as e:
        sys.exit(f"Could not read the Base: {e}")

    lines.append(f"Base {config.BASE_APP_TOKEN} - {len(tables)} table(s)")
    for t in tables:
        tid, name = t.get("table_id"), t.get("name")
        lines.append("")
        lines.append(f"== {name}  [{tid}]")
        try:
            for f in paged(client, f"{base}/tables/{tid}/fields"):
                kind = TYPES.get(f.get("type"), f.get("type"))
                extra = ""
                opts = (f.get("property") or {}).get("options")
                if opts:
                    extra = "  options: " + ", ".join(o.get("name", "") for o in opts)
                lines.append(f"   {f.get('field_name')!r:45} {kind}{extra}")
        except LarkError as e:
            lines.append(f"   ! could not read fields: {e}")

    report = "\n".join(lines)
    print(report)
    with open("base_schema.txt", "w", encoding="utf-8") as fh:
        fh.write(report + "\n")
    print("\nWritten to base_schema.txt")


if __name__ == "__main__":
    main()
