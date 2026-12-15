"""Weekly management report: pure builder, no I/O.

Covers the previous 7 days (Mon 00:00 -> Mon 00:00, local time).
"""
from collections import Counter

from .config import F, S
from .timeutil import fmt


def _num(v):
    """Formula columns can come back as a list or a string; get a number or None."""
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def build_weekly_report(tickets, start_ms, end_ms, agent_name, frt_sla_min):
    """tickets: list of {"fields": {...}} as returned by the store.
    agent_name: callable(open_id) -> display name.
    Returns the report as plain text (Lark message body)."""
    # Our own follow-ups and repeat tags are closed as "Not an inquiry";
    # they are not requests, so they are not counted.
    rows = [t["fields"] for t in tickets
            if start_ms <= (t["fields"].get(F["created_at"]) or 0) < end_ms
            and t["fields"].get(F["status"]) != S.NOT_INQUIRY]
    total = len(rows)

    by_cat = Counter(f.get(F["category"]) or f.get(F["detected_category"])
                     or "Uncategorised" for f in rows)

    # Sales questions and Broker Back Office assists are different work, so
    # the report keeps them apart rather than burying one inside the other.
    by_type = Counter(f.get(F["inquiry_type"]) or "Sales Group" for f in rows)
    by_group = Counter(f.get(F["group_name"]) or "Unknown" for f in rows
                       if f.get(F["inquiry_type"]) == "Broker Back Office")

    frt_met = frt_breach = frt_open = 0
    for f in rows:
        mins = _num(f.get(F["first_reply_min"]))
        if mins is None:
            frt_open += 1
        elif mins <= frt_sla_min:
            frt_met += 1
        else:
            frt_breach += 1

    res_met = res_breach = res_open = 0
    for f in rows:
        sla = f.get(F["res_sla"])
        if sla == "Met":
            res_met += 1
        elif sla == "Breached":
            res_breach += 1
        else:
            res_open += 1

    requesters = Counter(f.get(F["requester_name"]) or "Unknown" for f in rows)

    per_agent = Counter()
    for f in rows:
        # "First support responder" already holds a display name.
        who = f.get(F["first_responder"])
        if not who:
            oid = f.get(F["assignee_id"])
            who = agent_name(oid) if oid else "Unassigned"
        per_agent[who] += 1

    def pct(n, d):
        return f"{round(100 * n / d)}%" if d else "n/a"

    answered = frt_met + frt_breach
    lines = [
        f"📊 Trading Support EN weekly report",
        f"Period: {fmt(start_ms, '%d %b')} to {fmt(end_ms - 1, '%d %b %Y')}",
        "",
        f"Total inquiries: {total}",
    ]
    lines += [f"  • {t}: {n}" for t, n in by_type.most_common()]
    if by_group:
        lines += ["", "Broker Back Office, by group:"]
        lines += [f"  • {g}: {n}" for g, n in by_group.most_common()]
    lines += [
        "",
        "By category:",
    ]
    lines += [f"  • {c}: {n}" for c, n in by_cat.most_common()] or ["  • none"]
    lines += [
        "",
        f"First response SLA ({frt_sla_min} min): {pct(frt_met, answered)} met "
        f"({frt_met} met, {frt_breach} breached, {frt_open} no reply yet)",
        f"Resolution SLA: {pct(res_met, res_met + res_breach)} met "
        f"({res_met} met, {res_breach} breached, {res_open} still open)",
        "",
        "Most frequent requesters:",
    ]
    lines += [f"  • {n} ({c})" for n, c in requesters.most_common(5)] or ["  • none"]
    lines += ["", "Inquiries handled per agent:"]
    lines += [f"  • {n}: {c}" for n, c in per_agent.most_common()] or ["  • none"]
    return "\n".join(lines)
