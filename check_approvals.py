"""
One-off check: can the bot's Lark app read Approval tasks?

Run it with check-approvals.bat. It only READS from Lark (nothing is sent,
approved or changed) and writes what it finds to approval_check.txt.
"""
import json
import sys
import traceback

from helpdesk import config
from helpdesk.lark import LarkClient
from helpdesk.store import BaseStore, person_id

FORMS = ("showcase account", "live test account", "swap-free", "swap free",
         "partner license", "partner licence")
out = open("approval_check.txt", "w", encoding="utf-8")


def say(*a):
    line = " ".join(str(x) for x in a)
    print(line)
    out.write(line + "\n")


c = LarkClient()
store = BaseStore(c)
agents = []
for a in store.agents():
    oid = person_id(a["fields"].get(config.F["agent"]))
    if oid:
        agents.append((oid, a["fields"].get(config.F["agent_name"])))
say("Agents:", [n for _, n in agents])

sample = None
for oid, name in agents:
    for topic in ("1", "2", "17", "18"):
        try:
            data = c._http("GET", "/open-apis/approval/v4/tasks/query",
                           query={"page_size": 50, "user_id": oid, "topic": topic,
                                  "user_id_type": "open_id"})
        except Exception as e:
            say(f"[{name}] topic {topic}: ERROR {e}")
            continue
        tasks = data.get("tasks") or []
        say(f"[{name}] topic {topic}: {len(tasks)} task(s), keys={sorted(data.keys())}")
        for t in tasks[:50]:
            dn = (t.get("definition_name") or t.get("title") or "")
            hit = any(k in dn.lower() for k in FORMS)
            say("   ", "*" if hit else " ", dn[:70], "|", (t.get("title") or "")[:60],
                "| status", t.get("status"), t.get("process_status"),
                "| code", t.get("process_code") or t.get("process_id"))
            if hit and sample is None:
                sample = t
if sample:
    say("\nSAMPLE TASK:", json.dumps(sample, ensure_ascii=False, indent=1)[:3000])
    code = sample.get("process_code") or sample.get("process_id")
    for q in ({"user_id_type": "open_id"}, {}):
        try:
            inst = c._http("GET", f"/open-apis/approval/v4/instances/{code}", query=q)
            say("\nINSTANCE keys:", sorted(inst.keys()))
            show = dict(inst)
            say(json.dumps(show, ensure_ascii=False, indent=1)[:6000])
            break
        except Exception as e:
            say("instance read failed:", e)
else:
    say("\nNo task from the 4 approval forms found for any agent.")
out.close()
print("\nDone - saved to approval_check.txt. You can close this window.")
