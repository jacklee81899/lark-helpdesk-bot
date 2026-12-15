"""Interactive Lark message cards (card JSON schema 2.0)."""
from . import config
from .config import AgentStatus, CATEGORIES, F, S

STATUS_COLOR = {AgentStatus.ONLINE: "green", AgentStatus.BREAK: "orange", AgentStatus.OFFLINE: "grey"}
STATUS_ICON = {AgentStatus.ONLINE: "🟢", AgentStatus.BREAK: "🟠", AgentStatus.OFFLINE: "⚪"}
TICKET_COLOR = {S.PENDING: "grey", S.ASSIGNED: "blue", S.ANSWERED: "turquoise",
                S.REOPENED: "red", S.ON_HOLD: "orange", S.PENDING_OTHER: "purple", S.RESOLVED: "green",
                S.CLOSED: "grey", S.NOT_INQUIRY: "grey"}


def _txt(s):
    return {"tag": "plain_text", "content": s}


def _btn(label, value, kind="default"):
    return {"tag": "button", "text": _txt(label), "type": kind,
            "behaviors": [{"type": "callback", "value": value}]}


def _row(*elements):
    return {"tag": "column_set", "flex_mode": "flow", "horizontal_spacing": "8px",
            "columns": [{"tag": "column", "width": "auto", "elements": [e]} for e in elements]}


def _card(title, color, elements, credit=True):
    if credit and config.CREDIT_LINE:
        elements = list(elements) + [
            {"tag": "markdown", "text_size": "notation", "text_align": "right",
             "content": f"<font color='grey'>{config.CREDIT_LINE}</font>"}]
    return {"schema": "2.0", "config": {"update_multi": True},
            "header": {"title": _txt(title), "template": color},
            "body": {"elements": elements}}


# ---------------------------------------------------------------- agent status
PARK_HELP = ("<font color='grey'>⏸ **On hold** = internal check: response and resolution "
             "time keep counting, and no new task is assigned for it.  ⏳ **Pending other team** "
             "= waiting on another team: the clocks stop until you pick it back up or resolve "
             "it, and you can take a new task meanwhile.</font>")


def status_card(name, status, active, queue_len, note=""):
    btns = []
    for s, kind in ((AgentStatus.ONLINE, "primary_filled"), (AgentStatus.BREAK, "default"),
                    (AgentStatus.OFFLINE, "danger")):
        b = _btn(f"{STATUS_ICON[s]} {s}", {"a": "status", "s": s}, kind)
        if s == status:
            b["disabled"] = True
        btns.append(b)
    md = (f"**{name}** · you are **{STATUS_ICON[status]} {status}**\n"
          f"Your open tickets: **{active} / {config.MAX_TICKETS_PER_AGENT}**  ·  Waiting in queue: **{queue_len}**")
    if note:
        md += f"\n{note}"
    return _card("Trading Support · My status", STATUS_COLOR[status],
                 [{"tag": "markdown", "content": md}, _row(*btns),
                  _row(_btn("✋ Take a ticket", {"a": "takelist", "from": "status"}),
                       _btn("⏸ On hold", {"a": "parklist", "k": "hold", "from": "status"}),
                       _btn("⏳ Pending other team", {"a": "parklist", "k": "other", "from": "status"})),
                  {"tag": "markdown", "content": PARK_HELP},
                  {"tag": "markdown", "content": "<font color='grey'>You can also type online / break / offline / team / tickets / queue</font>"}])


# ---------------------------------------------------------------- team roster
def team_card(rows, queue_len):
    from .timeutil import fmt
    if not rows:
        md = "No agents are set up in the Agents table yet."
    else:
        lines = []
        for r in rows:
            icon = STATUS_ICON.get(r["status"], "⚪")
            since = f" · since {fmt(r['since'], '%H:%M')}" if r.get("since") else ""
            lines.append(f"{icon} **{r['name']}** — {r['status']} · "
                         f"{r['open']}/{config.MAX_TICKETS_PER_AGENT} open{since}")
        md = "\n".join(lines)
    online = sum(1 for r in rows if r["status"] == AgentStatus.ONLINE)
    on_break = sum(1 for r in rows if r["status"] == AgentStatus.BREAK)
    md += (f"\n\n**{online}** online · **{on_break}** on break · "
           f"**{queue_len}** waiting in queue")
    colour = "green" if online else ("orange" if on_break else "grey")
    return _card("Trading Support · Team right now", colour,
                 [{"tag": "markdown", "content": md},
                  {"tag": "markdown", "content":
                   "<font color='grey'>Type team any time to refresh this.</font>"}])


# ---------------------------------------------------------------- helpdesk form
def helpdesk_card(note=""):
    form = {"tag": "form", "name": "helpdesk_form", "elements": [
        {"tag": "input", "name": "question", "input_type": "multiline_text", "rows": 4,
         "required": True, "max_length": 1000,
         "placeholder": _txt("Describe the issue: account / IB number, ticket no., what happened…")},
        {"tag": "button", "name": "submit", "text": _txt("Send to Trading Support"),
         "type": "primary_filled", "form_action_type": "submit",
         "behaviors": [{"type": "callback", "value": {"a": "helpdesk"}}]},
    ]}
    md = ("Need help from **Trading Support**? Write your inquiry below and it will be "
          f"assigned to the next available agent.\nTargets: first reply ≤ {config.FRT_SLA_MIN} min · "
          f"resolution ≤ {config.RESOLUTION_SLA_MIN // 60} h")
    if note:
        md = note + "\n\n" + md
    return _card("🛎️ Trading Support Helpdesk", "blue", [{"tag": "markdown", "content": md}, form])


def helpdesk_sent_card(ticket_no, category):
    return _card("🛎️ Trading Support Helpdesk", "green", [{"tag": "markdown", "content":
                 f"✅ Sent as **{ticket_no}** · Category: **{category}**\nWatch the thread for the reply."}])


# ---------------------------------------------------------------- ticket card for agents
def ticket_card(rec, header_note="", assignee_name=None):
    from .config import F
    from .timeutil import fmt
    f, rid = rec["fields"], rec["record_id"]
    status = f.get(F["status"], S.PENDING)
    category = f.get(F["category"]) or f.get(F["detected_category"]) or "-"

    # Lark cards collapse a single newline, so each line needs a blank line.
    md = "\n\n".join([x for x in [
        f"**Group**  {f.get(F['group_name']) or '-'}",
        f"**Requester**  {f.get(F['requester_name']) or '-'}"
        f"   ·   **Source**  {f.get(F['source']) or 'Lark'}"
        f"   ·   **Time**  {fmt(f.get(F['created_at']))}",
        (f"**First reply**  {f.get(F['work_response_time']) or f.get(F['response_time'])}"
         f"   ·   **SLA**  {f.get(F['frt_sla_work']) or f.get(F['frt_sla']) or '-'}")
        if (f.get(F["work_response_time"]) or f.get(F["response_time"])) else "",
        f"**Category**  {category}"
        f"   ·   **Assignee**  {assignee_name or _assignee_name(f)}"
        f"   ·   **Status**  {status}",
        "---",
        f"❓ **Question**\n\n{f.get(F['question']) or ''}",
    ] if x])
    approval = f.get(F["source"]) == config.APPROVAL_SOURCE
    if approval:
        md = _approval_lines(f) + "\n\n" + md
    convo = _conversation(f.get(F["answer"]), f.get(F["follow_ups"]))
    if convo:
        md += f"\n\n💬 **Replies so far**\n\n{convo}"
    else:
        if f.get(F["answer"]):
            md += f"\n\n💬 **Replies so far**\n\n{str(f[F['answer']])[-1200:]}"
        if f.get(F["follow_ups"]):
            md += f"\n\n🔁 **Requester follow-ups**\n\n{str(f[F['follow_ups']])[-1200:]}"
    link = f.get(F["chat_link"])
    if isinstance(link, dict):            # URL columns come back as {link, text}
        link = link.get("link")
    if link:
        md += f"\n\n[Open the original chat]({link})"

    # A finished ticket collapses to one line so the chat does not fill up with
    # cards for work that is already done. The full record stays in the Base.
    if status in (S.RESOLVED,) + S.FINAL:
        from .timeutil import fmt as _fmt
        when = _fmt(f.get(F["closed_at"]) or f.get(F["resolved_at"]))
        done = {S.CLOSED: "Closed", S.NOT_INQUIRY: S.NOT_INQUIRY}.get(status, "Resolved")
        line = (f"{done} · {category} · {f.get(F['requester_name']) or '-'}"
                f" · {f.get(F['group_name']) or '-'}"
                + (f" · {when}" if when != "-" else ""))
        return _card(f"Task {f.get(F['ticket_no'], '')} · {done}",
                     TICKET_COLOR.get(status, "green"),
                     [{"tag": "markdown", "content": line}], credit=False)

    elements = [{"tag": "markdown", "content": (header_note + "\n\n" if header_note else "") + md}]
    if status not in S.FINAL:
        # Type the answer straight into the card; the bot posts it for you.
        elements.append({"tag": "form", "name": "reply_form", "elements": [
            {"tag": "input", "name": "reply", "input_type": "multiline_text", "rows": 3,
             "required": False, "max_length": 1000,
             "placeholder": _txt("Type your comment for the approval here…"
                                 if f.get(F["source"]) == config.APPROVAL_SOURCE
                                 else "Type your reply to the requester here…")},
            {"tag": "button", "name": "send", "text": _txt("📨 Send reply"),
             "type": "primary_filled", "form_action_type": "submit",
             "behaviors": [{"type": "callback", "value": {"a": "reply", "rid": rid}}]},
        ]})
        if status in S.PARKED:
            what = ("⏸ On hold (internal check) — response and resolution time keep counting"
                    if status == S.ON_HOLD else
                    "⏳ Pending other team — response and resolution time are paused")
            remark = f.get(F["hold_remark"])
            hint = (f"**{what}.**" + (f"\nRemark: {remark}" if remark else "") +
                    "\n<font color='grey'>Still yours. "
                    + ("It still takes one of your open-ticket slots. " if status == S.ON_HOLD
                       else "It does not take one of your open-ticket slots. ")
                    + "Pick it back up when you are ready.</font>")
        elif approval:
            hint = ("<font color='grey'>Press **Open in Approval** to handle it — that is your "
                    "first response. Resolution time is recorded when you comment on the "
                    "approval: type it above (posted as your comment) or comment in Approval. "
                    "✅ Resolve only closes this card.</font>")
        elif f.get(F["source"]) == "Teams":
            # The "Teams - Bot reply in thread" flow posts it under the
            # original post, from the Workflows bot with the agent's name.
            hint = ("<font color='grey'>Sending from here replies inside the original "
                    "Teams thread, posted by the Workflows bot with your name on it. "
                    "Replying in Teams yourself works too.</font>")
        else:
            hint = ("<font color='grey'>Or just reply in the group thread — "
                    "that counts as your first response too.</font>")
        elements.append({"tag": "markdown", "content": hint})
        btns = [_btn("✅ Resolve", {"a": "resolve", "rid": rid}, "primary_filled")]
        if approval:
            btns.insert(0, _open_approval_btn(f, rid))
        if status in S.PARKED:
            btns.append(_btn("▶️ Pick back up", {"a": "resume", "rid": rid}))
        elements.append(park_form(rid, f"park_{rid}", f.get(F["hold_remark"]) or ""))
        cat_select = {"tag": "select_static", "placeholder": _txt("Change category"),
                      "initial_option": f.get(F["category"]),
                      "options": [{"text": _txt(c), "value": c} for c in CATEGORIES],
                      "behaviors": [{"type": "callback", "value": {"a": "category", "rid": rid}}]}
        elements += [_row(*btns), cat_select]
    title = f"Task {f.get(F['ticket_no'], '')} · {status}"
    return _card(title, TICKET_COLOR.get(status, "blue"), elements)


def _approval_lines(f):
    """Approval details and the two times that matter for it."""
    from .timeutil import fmt
    kind = f.get(F["approval_type"]) or "Approval"
    if f.get(F["ba_request_type"]):
        kind += f" ({f[F['ba_request_type']]})"
    lines = [f"📝 **{kind}**   ·   {f.get(F['approval_notice']) or ''}"
             f"   ·   **Approval**  {f.get(F['approval_status']) or 'Pending'}"]
    if f.get(F["card_opened_at"]):
        lines.append(f"**Opened**  {fmt(f[F['card_opened_at']])}")
    if f.get(F["first_comment_at"]):
        lines.append(f"**Commented**  {fmt(f[F['first_comment_at']])}"
                     f"   ·   **Resolution time**  {f.get(F['resolution_time']) or '-'}"
                     f"   ·   **SLA**  {f.get(F['res_sla']) or '-'}")
    else:
        lines.append("<font color='grey'>Resolution time: not yet — recorded at your first "
                     "comment on the approval</font>")
    return "\n\n".join(lines)


def _open_approval_btn(f, rid):
    """Opens the approval and tells the bot it was opened, in one press."""
    link = f.get(F["approval_link"])
    if isinstance(link, dict):
        link = link.get("link")
    behaviors = [{"type": "callback", "value": {"a": "approval_open", "rid": rid}}]
    if link:
        behaviors.insert(0, {"type": "open_url", "default_url": link, "pc_url": link,
                             "android_url": link, "ios_url": link})
    label = "📂 Open in Approval" if link else "📂 Opened in Approval (bot chat)"
    return {"tag": "button", "text": _txt(label), "type": "primary", "behaviors": behaviors}


_STAMP = __import__("re").compile(r"^\[(\d\d/\d\d \d\d:\d\d)\]\s*(.*)$")


def _conversation(answer, follow_ups, limit=1500):
    """Agent replies and requester follow-ups as one thread, oldest first,
    so a message from Sales shows under the reply it answers."""
    entries = []
    for kind, raw in (("agent", answer), ("req", follow_ups)):
        for line in str(raw or "").splitlines():
            m = _STAMP.match(line.strip())
            if m:
                entries.append([m.group(1), kind, m.group(2)])
            elif line.strip() and entries and entries[-1][1] == kind:
                entries[-1][2] += "\n" + line.strip()
    if not any(k == "req" for _, k, _ in entries):
        return ""          # nothing to merge: keep the usual layout
    entries.sort(key=lambda e: e[0])
    out = []
    for stamp, kind, text in entries:
        if kind == "req":
            out.append(f"<font color='red'>↩️ [{stamp}] {text}</font>")
        else:
            out.append(f"[{stamp}] {text}")
    return "\n\n".join(out)[-limit:]


def _assignee_name(f):
    from .config import F
    a = f.get(F["assignee"])
    if isinstance(a, list) and a and isinstance(a[0], dict):
        return a[0].get("name") or a[0].get("id") or "-"
    return "-"

# ---------------------------------------------------------------- MC notice
def mc_confirm_card(message, group_name=""):
    """Shown to the agent first. Nothing is posted until they press Post."""
    where = f" to **{group_name}**" if group_name else " to the Trading Support EN group"
    return _card("Trading Support · MC notice", "orange", [
        {"tag": "markdown", "content": f"This will be posted{where}:"},
        {"tag": "markdown", "content": f"> {message}"},
        _row(_btn("Post it", {"a": "mc_send", "m": message}, "primary_filled"),
             _btn("Cancel", {"a": "mc_cancel"}, "default")),
        {"tag": "markdown", "content":
         "<font color='grey'>Nothing has been sent yet. "
         "To change the wording, type: mc &lt;your own message&gt;</font>"}])


# ---------------------------------------------------------------- backlog
def backlog_confirm_card(total, unknown, note, unknown_label):
    """Shown before anything is closed. Says plainly what cannot be known."""
    md = (f"**{total}** open ticket(s) were raised before now.\n\n"
          f"Closing them sets Close Reason to *{note}* and clears them off "
          f"the queue, so new inquiries are not stuck behind them.")
    if unknown:
        md += (f"\n\n**{unknown}** of them have no reply recorded. "
               f"The bot never saw who answered, so those get "
               f"**{unknown_label}** rather than a name it would be guessing at. "
               f"Use `took TS-xxxxx 10:48` first on any you want credited properly.")
    return _card("Trading Support · Clear the backlog", "orange", [
        {"tag": "markdown", "content": md},
        _row(_btn(f"Close {total} ticket(s)", {"a": "backlog_go"}, "danger"),
             _btn("Cancel", {"a": "backlog_cancel"}, "default")),
        {"tag": "markdown", "content":
         "<font color='grey'>Nothing has changed yet. Closed tickets cannot be reopened.</font>"}])


# ---------------------------------------------------------------- take a ticket
def take_card(rows, note=""):
    """Tickets an agent can take over from a colleague or the queue."""
    from .timeutil import fmt
    elements = []
    if note:
        elements.append({"tag": "markdown", "content": note})
    if not rows:
        elements.append({"tag": "markdown", "content": "Nothing to take right now — every open ticket is yours or already answered."})
    for r in rows[:10]:
        q = " ".join(str(r["question"]).split())
        q = q[:120] + ("…" if len(q) > 120 else "")
        md = (f"**{r['no']}** · {r['status']} · with **{r['holder']}** · {r['category'] or '-'}"
              f" · since {fmt(r['since'])}\n{q}")
        elements.append({"tag": "markdown", "content": md})
        elements.append(_row(_btn("✋ Take it", {"a": "take", "rid": r["rid"]}, "primary")))
    if len(rows) > 10:
        elements.append({"tag": "markdown", "content": f"<font color='grey'>and {len(rows) - 10} more</font>"})
    elements.append(_row(_btn("🔄 Refresh", {"a": "takelist"})))
    return _card("Trading Support · Take a ticket", "blue", elements)


# ---------------------------------------------------------------- hold / pending
def park_form(rid, name, remark=""):
    """Remark box with On hold / Pending other team, for one ticket."""
    box = {"tag": "input", "name": "remark", "required": False, "max_length": 200,
           "placeholder": _txt("Remark for On hold / Pending other team (optional)")}
    if remark:
        box["default_value"] = remark
    return {"tag": "form", "name": name, "elements": [
        box,
        {"tag": "column_set", "flex_mode": "flow", "horizontal_spacing": "8px", "columns": [
            {"tag": "column", "width": "auto", "elements": [
                {"tag": "button", "name": "hold", "text": _txt("⏸ On hold (internal check)"),
                 "type": "default", "form_action_type": "submit",
                 "behaviors": [{"type": "callback", "value": {"a": "park", "k": "hold", "rid": rid}}]}]},
            {"tag": "column", "width": "auto", "elements": [
                {"tag": "button", "name": "other", "text": _txt("⏳ Pending other team"),
                 "type": "default", "form_action_type": "submit",
                 "behaviors": [{"type": "callback", "value": {"a": "park", "k": "other", "rid": rid}}]}]},
        ]},
    ]}


def park_card(rows, kind, note=""):
    """Your open tickets, to put On hold or Pending other team with a remark."""
    title = "Put a ticket On hold" if kind == "hold" else "Pending other team"
    elements = [{"tag": "markdown", "content": PARK_HELP}]
    if note:
        elements.append({"tag": "markdown", "content": note})
    if not rows:
        elements.append({"tag": "markdown", "content": "You have no open tickets right now."})
    for i, r in enumerate(rows[:10]):
        q = " ".join(str(r["question"]).split())
        q = q[:120] + ("…" if len(q) > 120 else "")
        md = f"**{r['no']}** · {r['status']}" + (f" · Remark: {r['remark']}" if r["remark"] else "") + f"\n{q}"
        elements.append({"tag": "markdown", "content": md})
        elements.append(park_form(r["rid"], f"park_{i}", r["remark"]))
        if r["status"] in S.PARKED:
            elements.append(_row(_btn("▶️ Pick back up", {"a": "resume", "rid": r["rid"], "k": kind,
                                                          "from": "parklist"})))
    elements.append(_row(_btn("🔄 Refresh", {"a": "parklist", "k": kind})))
    return _card(f"Trading Support · {title}", "orange" if kind == "hold" else "purple", elements)
