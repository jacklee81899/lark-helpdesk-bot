"""
Helpdesk rules: ticket intake, assignment with a per-agent cap, queue,
agent status, replies, reopen, resolve, 24h auto-close, SLA alerts and
attendance. All state is read from / written to the store (Lark Base).
"""
import time
import logging
import threading

from . import cards, config
from .approvals import is_approval
from .classifier import OTHER, classify
from .config import F, S, AgentStatus
from .store import person, person_id
from .report import build_weekly_report
from .timeutil import (business_minutes, day_start, fmt, human_duration,
                       minutes, next_day_start, now_ms, to_dt)

log = logging.getLogger("helpdesk")


ATTENDANCE_TIME_COLUMNS = ("att_online_min", "att_online_hours", "att_break_min",
                           "att_late_min", "att_early_min")


def hours_minutes(mins):
    """Attendance minutes as "7h 45m", "45m" or "0m" (never blank)."""
    try:
        total = int(round(float(mins or 0)))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return "0m"
    h, m = divmod(total, 60)
    return f"{h}h {m}m" if h else f"{m}m"

def week_label(day_ms):
    """The Monday that starts the week a day falls in, e.g. "2026-11-30",
    the same way the Inquiries table names its weeks. Sorts in date order."""
    import datetime as _dt
    d = to_dt(day_ms).date()
    return (d - _dt.timedelta(days=d.weekday())).isoformat()


# Base text columns are capped, so the answer log keeps the most recent part.
ANSWER_LIMIT = 8000


def split_teams_reply(body):
    """The Teams reply email body: "Name || message". Older emails carry the
    name only. HTML from Teams is reduced to plain text."""
    import html as _html
    import re as _re
    raw = str(body or "")
    raw = _re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", raw)
    raw = _html.unescape(_re.sub(r"<[^>]+>", "", raw)).replace("\xa0", " ")
    if "||" in raw:
        who, said = raw.split("||", 1)
    else:
        who, _, said = raw.strip().partition("\n")
    said = "\n".join(l.strip() for l in said.strip().splitlines() if l.strip())
    return who.strip(), said[:1000]


def as_int(value):
    """A counter column read back from the Base, as a number.

    Lark hands some number-looking columns back as text, so arithmetic on the
    raw value raises TypeError and loses the whole write. Anything that is not
    a clean integer counts as zero.
    """
    try:
        return int(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0


def joined(categories):
    """"Matched Categories" is a text column, so a list has to be flattened."""
    if not categories:
        return None
    if isinstance(categories, str):
        return categories
    return ", ".join(str(c) for c in categories)


class Engine:
    def __init__(self, store, messenger):
        self.store = store
        self.msg = messenger
        self.lock = threading.RLock()
        self._last_att_run = 0
        self._last_att_day = None
        self._last_report_week = None
        self._last_roster_sync = 0
        self.roster_sync = None   # set by app.py once the client exists
        self.approvals = None     # ApprovalSync, set by app.py

    # ============================================================ helpers
    # The Agents table is read on almost every step (names, who is online,
    # is this person an agent). Reading it from Lark each time made a button
    # press wait on several round trips. app.py turns on a short cache; the
    # bot's own status changes update the cached rows directly.
    agent_cache_seconds = 0

    def agents_by_id(self, fresh=False):
        cached = getattr(self, "_agents_cache", None)
        if (not fresh and cached and self.agent_cache_seconds
                and time.monotonic() - cached[0] < self.agent_cache_seconds):
            return dict(cached[1])
        out = {}
        for a in self.store.agents():
            oid = person_id(a["fields"].get(F["agent"]))
            if oid:
                out[oid] = a
        self._agents_cache = (time.monotonic(), out)
        return dict(out)

    def agent_name(self, open_id, agents=None):
        agents = agents if agents is not None else self.agents_by_id()
        a = agents.get(open_id)
        if not a:
            return open_id or "-"
        p = a["fields"].get(F["agent"]) or [{}]
        return a["fields"].get(F["agent_name"]) or p[0].get("name") or open_id

    def is_agent(self, open_id):
        return open_id in self.agents_by_id()

    def has_left(self, open_id, agents=None, at=None):
        """True for an agent who has resigned (config.RESIGNED), from the
        day after their last working day."""
        agents = agents if agents is not None else self.agents_by_id()
        if open_id not in agents:
            return False
        since = config.resigned_since_ms(self.agent_name(open_id, agents))
        return since is not None and (at if at is not None else now_ms()) >= since

    def retire_leavers(self):
        """Once at startup: anyone who has left is set Offline, their
        unanswered tickets go back to the queue, and attendance rows dated
        after their last day are removed. Also labels every attendance row
        with its week."""
        agents = self.agents_by_id(fresh=True)
        for oid, a in agents.items():
            if not self.has_left(oid, agents):
                continue
            if (a["fields"].get(F["agent_status"]) or AgentStatus.OFFLINE) != AgentStatus.OFFLINE:
                now = now_ms()
                self._close_logs(oid, now)
                self.store.update_agent(a["record_id"], {F["agent_status"]: AgentStatus.OFFLINE,
                                                         F["status_since"]: now})
                a["fields"][F["agent_status"]] = AgentStatus.OFFLINE
                log.info("%s has left the team: set Offline", self.agent_name(oid, agents))
            n = self._release_agent_tickets(oid)
            if n:
                log.info("%s has left: %d unanswered ticket(s) back to the queue",
                         self.agent_name(oid, agents), n)
        removed = labelled = 0
        for r in self.store.attendance_rows():
            f = r["fields"]
            oid = person_id(f.get(F["att_agent"]))
            day = f.get(F["att_date"])
            try:
                if oid and day and self.has_left(oid, agents, at=day):
                    self.store.delete_attendance(r["record_id"])
                    removed += 1
                    continue
                if day and f.get(F["att_week"]) != week_label(day):
                    self.store.update_attendance(r["record_id"], {F["att_week"]: week_label(day)})
                    labelled += 1
            except Exception as e:
                log.warning("attendance row %s not updated (tried again within the hour): %s",
                            r["record_id"], e)
        if removed or labelled:
            log.info("Attendance: %d row(s) of people who have left removed, %d labelled by week",
                     removed, labelled)
        return removed, labelled

    @staticmethod
    def is_support_staff(name):
        """Trading Support people who answer but are never assigned tickets."""
        n = (name or "").strip().lower()
        return bool(n) and any(n == s.lower() for s in config.SUPPORT_STAFF)

    @staticmethod
    def active_statuses():
        # On hold (internal check) still takes one of the agent's slots, so no
        # new task comes in on top of it. Pending other team frees the slot.
        st = {S.ASSIGNED, S.REOPENED, S.ON_HOLD}
        if config.ANSWERED_COUNTS_AS_ACTIVE:
            st.add(S.ANSWERED)
        return st

    def loads(self, tickets):
        load = {}
        for t in tickets:
            f = t["fields"]
            if f.get(F["status"]) in self.active_statuses() and f.get(F["assignee_id"]):
                load[f[F["assignee_id"]]] = load.get(f[F["assignee_id"]], 0) + 1
        return load

    @staticmethod
    def queue_of(tickets):
        q = [t for t in tickets if t["fields"].get(F["status"]) == S.PENDING]
        # Reopened tickets jump the queue, then the NEWEST inquiry first, so
        # agents pick up what Sales just asked rather than last week's backlog.
        q.sort(key=lambda t: (not as_int(t["fields"].get(F["reopen_count"])),
                              -(t["fields"].get(F["created_at"]) or 0)))
        return q

    def _status_note(self, f, text):
        """A note about the ticket's progress, not an answer. Sales asked for
        replies and the Resolved note only, so these are off by default."""
        if config.THREAD_STATUS_NOTES:
            self._thread_note(f, text)

    def _thread_note(self, f, text):
        """Post a short note under the original inquiry (Lark thread or Teams)."""
        try:
            if f.get(F["source"]) == "Teams":
                self.msg.teams_reply(f, text)
            elif f.get(F["message_id"]):
                self.msg.reply_thread(f[F["message_id"]], text)
        except Exception as e:  # never let a notification break the flow
            log.warning("thread note failed: %s", e)

    def _alert(self, text):
        if config.AGENT_ALERT_CHAT_ID:
            try:
                self.msg.group_text(config.AGENT_ALERT_CHAT_ID, text)
            except Exception as e:
                log.warning("alert failed: %s", e)

    def refresh_open_cards(self):
        """Redraw every open ticket's card in the new layout (buttons change
        between versions; a card already in the chat keeps its old buttons
        until it is redrawn) and write repeated follow-up lines once."""
        n = 0
        for t in self.store.open_tickets():
            f = t["fields"]
            have = f.get(F["follow_ups"]) or ""
            lines = [x for x in have.split("\n") if x.strip()]
            once = list(dict.fromkeys(lines))
            if len(once) < len(lines):
                self.store.update_ticket(t["record_id"], {F["follow_ups"]: "\n".join(once)})
            if f.get(F["card_msg_id"]):
                self._refresh_card(t["record_id"])
                n += 1
        return n

    def _send_ticket_card(self, rec, open_id, note="", agents=None):
        # One card per ticket: take the previous one out of the chat first,
        # so an old copy with old buttons never lingers.
        if rec["fields"].get(F["card_msg_id"]):
            try:
                self.msg.delete_card(rec["fields"][F["card_msg_id"]])
            except Exception:
                pass
        try:
            card = cards.ticket_card(rec, note, self.agent_name(open_id, agents))
            mid = self.msg.dm_card(open_id, card)
            if mid:
                self.store.update_ticket(rec["record_id"], {F["card_msg_id"]: mid})
        except Exception as e:
            log.warning("ticket card failed: %s", e)
            return
        if mid and note and config.BUZZ_NEW_CARDS and hasattr(self.msg, "buzz"):
            try:
                self.msg.buzz(mid, open_id)
            except Exception as e:
                log.warning("buzz for %s failed (is im:message.urgent granted?): %s",
                            rec["fields"].get(F["ticket_no"]), e)

    def _remove_card(self, rid, rec=None):
        """Take a finished ticket's card out of the chat so it stays tidy."""
        rec = rec or self.store.get_ticket(rid)
        mid = rec["fields"].get(F["card_msg_id"])
        if not mid:
            return
        try:
            self.msg.delete_card(mid)
            self.store.update_ticket(rid, {F["card_msg_id"]: ""})
        except Exception as e:
            log.warning("could not remove the card for %s: %s", rid, e)
            self._refresh_card(rid)      # fall back to collapsing it

    def _refresh_card(self, rid):
        try:
            rec = self.store.get_ticket(rid)
            mid = rec["fields"].get(F["card_msg_id"])
            if mid:
                self.msg.update_card(mid, cards.ticket_card(
                    rec, "", self.agent_name(rec["fields"].get(F["assignee_id"]))))
        except Exception as e:
            log.warning("card refresh failed: %s", e)

    # ============================================================ intake
    def new_inquiry(self, *, question, source="Lark", requester_id=None, requester_name="",
                    chat_id=None, group_name="", message_id=None, chat_link=None,
                    created_ms=None, allow_repeat=False):
        with self.lock:
            repeat = (None if allow_repeat else
                      self._recent_ticket_from(requester_id, requester_name,
                                               chat_id, group_name))
            if repeat:
                tn = repeat["fields"].get(F["ticket_no"])
                log.info("Folding a repeat tag from %s into %s", requester_name, tn)
                self.requester_followup(repeat, requester_id, question)
                return self.store.get_ticket(repeat["record_id"])
            cat, cats = classify(question)
            rec = self.store.create_ticket({
                F["status"]: S.PENDING, F["category"]: cat, F["all_categories"]: joined(cats),
                F["text"]: question[:500], F["question"]: question, F["source"]: source,
                F["requester"]: person(requester_id) if source != "Teams" else None,
                F["requester_id"]: requester_id, F["requester_name"]: requester_name,
                F["chat_id"]: chat_id, F["group_name"]: group_name, F["message_id"]: message_id,
                F["inquiry_type"]: config.inquiry_type(group_name),
                F["chat_link"]: {"link": chat_link, "text": group_name or "chat"} if chat_link else None,
                F["created_at"]: created_ms or now_ms(), F["reopen_count"]: 0, F["agent_reply_count"]: 0,
            })
            assigned = self.dispatch(announce_ids={rec["record_id"]})
            rec = self.store.get_ticket(rec["record_id"])
            f = rec["fields"]
            if rec["record_id"] not in assigned:
                pos = [t["record_id"] for t in self.queue_of(self.store.open_tickets())].index(rec["record_id"]) + 1
                self._status_note(f, f"🎫 {f.get(F['ticket_no'])} received · Category: {cat}\n"
                                     f"All agents are busy — you are #{pos} in the queue.")
                if config.QUEUE_ALERTS:
                    self._alert(f"🕒 {f.get(F['ticket_no'])} queued (#{pos}) · {cat} · {group_name}")
            return rec

    def _recent_ticket_from(self, requester_id, requester_name, chat_id, group_name):
        """An open ticket this same person raised here a moment ago.

        Sales often tag us several times in a row - once with the question,
        then "Trading Support EN" on its own two or three times. Those are
        nudges on one inquiry, not new ones.
        """
        if not config.DEDUPE_MINUTES:
            return None
        cutoff = now_ms() - config.DEDUPE_MINUTES * 60000
        who = (requester_name or "").strip().lower()
        best = None
        for t in self.store.open_tickets():
            f = t["fields"]
            if (f.get(F["created_at"]) or 0) < cutoff:
                continue
            same_person = (requester_id and f.get(F["requester_id"]) == requester_id) or \
                          (who and (f.get(F["requester_name"]) or "").strip().lower() == who)
            # Prefer the chat id; fall back to the group name for Teams rows,
            # which have no chat id. Never match on one while the other differs.
            if chat_id and f.get(F["chat_id"]):
                same_place = f[F["chat_id"]] == chat_id
            elif group_name and f.get(F["group_name"]):
                same_place = f[F["group_name"]] == group_name
            else:
                same_place = False
            if same_person and same_place:
                if not best or (f.get(F["created_at"]) or 0) > (best["fields"].get(F["created_at"]) or 0):
                    best = t
        return best

    @staticmethod
    def _blank_row(f):
        """True for a row with no inquiry in it: no text, message or link."""
        def has(k):
            v = f.get(F[k])
            if isinstance(v, dict):
                v = v.get("link") or v.get("text")
            return bool(str(v or "").strip())
        return not any(has(k) for k in ("text", "question", "message_id", "chat_link"))

    def _ticket_thread_root(self, f):
        """Which Teams thread this ticket belongs to."""
        link = f.get(F["chat_link"])
        if isinstance(link, dict):
            link = link.get("link")
        return config.thread_root(link, f.get(F["message_id"]))

    @staticmethod
    def _held(f, end):
        """Working minutes the ticket spent on Hold up to `end`: the finished
        holds, plus the one still running if it was never picked back up."""
        try:
            held = float(f.get(F["hold_min"]) or 0)
        except (TypeError, ValueError):
            held = 0.0
        since = f.get(F["hold_started_at"])
        if since and end and end > since:
            held += business_minutes(since, end)
        return held

    def _resolution(self, f, end):
        """Resolution in working minutes, with time on Hold not counted."""
        created = f.get(F["created_at"]) or end
        return max(0.0, round(business_minutes(created, end) - self._held(f, end), 1))

    def stamp_manual_resolutions(self):
        """Give a resolve time to a ticket someone set to Resolved or Closed by
        hand in the Base. The Resolve button and the 24h auto-close record it
        themselves; a status changed in the Base records nothing, which left
        Resolution time empty. The bot checks every minute, so "now" is within
        a minute of when the status was changed."""
        now = now_ms()
        done = []
        agents = self.agents_by_id()
        members = {self.agent_name(oid, agents).strip().lower() for oid in agents}
        for t in self.store.all_tickets():
            f = t["fields"]
            if f.get(F["status"]) == S.ANSWERED:
                self._answered_resolution(t, members, done)
                continue
            if f.get(F["status"]) not in (S.RESOLVED, S.CLOSED):
                continue
            if is_approval(f):
                # Approvals: the resolve time is the first comment on the
                # approval, never the moment the status changed. No comment
                # yet means no resolution time yet.
                if f.get(F["first_comment_at"]) and not f.get(F["resolved_at"]):
                    self.store.update_ticket(t["record_id"],
                                             {F["resolved_at"]: f[F["first_comment_at"]]})
                    done.append(f.get(F["ticket_no"]))
                continue
            # Resolution time is counted for the team's agents only. Answered
            # by another team: say so. Answered by Trading Support staff who
            # are not agents (Grace, the lead): leave it empty. Neither counts
            # towards the team's resolution figures.
            who = (f.get(F["first_responder"]) or "").strip()
            if self._not_member_answer(f, members):
                other = who.endswith(f"({self.OTHER_TEAM})")
                want = {F["resolution_min"]: None,
                        F["resolution_time"]: "Other team replied" if other else None,
                        F["res_sla"]: "Not applicable"}
                if any((f.get(k) or None) != v for k, v in want.items()):
                    self.store.update_ticket(t["record_id"], want)
                    done.append(f.get(F["ticket_no"]))
                continue
            created = f.get(F["created_at"]) or 0
            typed_at = f.get(F["resolved_at"])
            if typed_at:
                # Resolved At is the source of truth: if someone typed or
                # corrected it in the Base, the minutes follow it, worked out
                # in working hours the same way as the Resolve button.
                if created and typed_at >= created:
                    res = self._resolution(f, typed_at)
                    try:
                        have = float(f.get(F["resolution_min"]))
                    except (TypeError, ValueError):
                        have = None
                    if have is None or abs(have - res) > 1:
                        self.store.update_ticket(t["record_id"], {
                            F["resolution_min"]: res, F["resolution_time"]: human_duration(res),
                            F["res_sla"]: "Met" if res <= config.RESOLUTION_SLA_MIN else "Breached"})
                        done.append(f.get(F["ticket_no"]))
                continue
            if created < config.RESOLVE_STAMP_SINCE:
                continue
            res = self._resolution(f, now)
            upd = {F["resolved_at"]: now, F["resolution_min"]: res,
                   F["resolution_time"]: human_duration(res),
                   F["res_sla"]: "Met" if res <= config.RESOLUTION_SLA_MIN else "Breached"}
            if f.get(F["assignee_id"]) and not f.get(F["resolved_by"]):
                upd[F["resolved_by"]] = person(f.get(F["assignee_id"]))
            self.store.update_ticket(t["record_id"], upd)
            done.append(f.get(F["ticket_no"]))
        if done:
            log.info("Resolve time recorded for tickets closed in the Base: %s", ", ".join(done))
        return done

    def _answered_resolution(self, t, members, done):
        """Answered but nobody pressed Resolve yet: show the resolution up to
        the agent's last reply, so the column is never left empty. Resolve,
        or the 24h auto-close, writes the final figure over it."""
        f = t["fields"]
        if is_approval(f):
            return          # set once, at the first comment on the approval
        last = f.get(F["last_agent_reply_at"]) or f.get(F["first_reply_at"])
        created = f.get(F["created_at"]) or 0
        if (not last or not created or last < created or f.get(F["resolved_at"])
                or created < config.RESOLVE_STAMP_SINCE or self._not_member_answer(f, members)):
            return
        res = self._resolution(f, last)
        try:
            have = float(f.get(F["resolution_min"]))
        except (TypeError, ValueError):
            have = None
        if have is not None and abs(have - res) <= 1 and f.get(F["resolution_time"]):
            return
        self.store.update_ticket(t["record_id"], {
            F["resolution_min"]: res, F["resolution_time"]: human_duration(res),
            F["res_sla"]: "Met" if res <= config.RESOLUTION_SLA_MIN else "Breached"})
        done.append(f.get(F["ticket_no"]))

    def mark_answered(self, tickets):
        """Move a ticket that already has its first reply out of the queue.

        Replies made outside the bot - a Teams thread, or a time typed into
        the Base by hand - fill the reply columns but never touched the
        status, so the ticket sat in Pending and was handed to the next agent
        who went Online, long after it had been answered. A reopened ticket
        is left alone: the requester has asked again and needs a new answer.
        """
        moved = []
        for t in tickets:
            f = t["fields"]
            if f.get(F["status"]) not in (S.PENDING, S.ASSIGNED):
                continue
            if is_approval(f):
                # Opening the card is the first response, but the ticket is
                # only answered once someone comments on the approval.
                continue
            replied = f.get(F["first_reply_at"])
            if not replied or self._is_blank(f.get(F["first_responder"])):
                continue
            upd = {F["status"]: S.ANSWERED}
            if (f.get(F["last_agent_reply_at"]) or 0) < replied:
                upd[F["last_agent_reply_at"]] = replied
            self.store.update_ticket(t["record_id"], upd)
            f.update(upd)
            if f.get(F["card_msg_id"]):
                self._refresh_card(t["record_id"])
            moved.append(f.get(F["ticket_no"]))
            log.info("%s: first reply by %s already recorded - marked Answered",
                     f.get(F["ticket_no"]), f.get(F["first_responder"]))
        return moved

    def merge_repeat_tags(self):
        """Close a re-tag that lands within REPEAT_TAG_MIN of the last counted
        tag in the same Teams thread.

        Sales often chase by tagging again a few minutes later. Counting each
        tag would split one request into several tickets, and the later ones
        would sit at "Awaiting reply" because the first answer only credits
        the oldest. The window runs from the last tag that was counted, so a
        tag after it has passed starts a new inquiry as usual. Only tickets
        that are new and still unanswered are touched; history is left alone.
        """
        window = config.REPEAT_TAG_MIN * 60000
        if window <= 0:
            return []
        now = now_ms()
        by_root = {}
        for t in self.store.all_tickets():
            f = t["fields"]
            if f.get(F["status"]) == S.NOT_INQUIRY:
                continue
            root = self._ticket_thread_root(f)
            if root:
                by_root.setdefault(root, []).append(t)
        merged = []
        for root, tickets in by_root.items():
            if len(tickets) < 2:
                continue
            tickets.sort(key=lambda t: t["fields"].get(F["created_at"]) or 0)
            anchor = None
            for t in tickets:
                f = t["fields"]
                created = f.get(F["created_at"]) or 0
                if anchor is not None:
                    af = anchor["fields"]
                    gap = created - (af.get(F["created_at"]) or 0)
                    fresh = (now - created <= config.REPLY_STALE_HOURS * 3600000
                             and not f.get(F["first_reply_at"]))
                    same_requester = (
                        (f.get(F["requester_name"]) or "").strip().lower()
                        and (f.get(F["requester_name"]) or "").strip().lower()
                        == (af.get(F["requester_name"]) or "").strip().lower())
                    if (gap >= 0 and fresh and same_requester
                            and af.get(F["status"]) not in S.FINAL
                            and f.get(F["status"]) in (S.PENDING, None, "")):
                        # The same person writing again in a thread whose
                        # ticket is still open (Resolved included, until the
                        # 24h close) is a follow-up, not a new inquiry: show it
                        # on that ticket's card and reopen it if answered.
                        tn, first = f.get(F["ticket_no"]), af.get(F["ticket_no"])
                        self.store.update_ticket(t["record_id"], {
                            F["status"]: S.NOT_INQUIRY, F["closed_at"]: now,
                            F["close_reason"]: f"Follow-up from requester on {first}"})
                        text = (f.get(F["question"]) or f.get(F["text"]) or "").strip()
                        self.requester_followup(anchor, None, text or "(wrote again in the Teams thread)",
                                                when_ms=created or None)
                        # The message now sits on the ticket it belongs to;
                        # a second row for it only looked like a duplicate.
                        self._drop_row(t)
                        log.info("%s: follow-up from %s in thread %s folded into %s (row removed)",
                                 tn, f.get(F["requester_name"]), root, first)
                        merged.append((tn, first))
                        continue
                    if 0 <= gap < window and fresh:
                        tn, first = f.get(F["ticket_no"]), af.get(F["ticket_no"])
                        self.store.update_ticket(t["record_id"], {
                            F["status"]: S.NOT_INQUIRY, F["closed_at"]: now,
                            F["close_reason"]:
                                f"Repeat tag within {config.REPEAT_TAG_MIN} min of {first}"})
                        self._note_on(anchor, f, created)
                        self._drop_row(t)
                        log.info("%s: repeat tag in thread %s, %d min after %s - folded in (row removed)",
                                 tn, root, int(gap / 60000), first)
                        merged.append((tn, first))
                        continue
                anchor = t
        return merged

    def _give_up_on_reply(self, row, why):
        """Stop rescanning a staged reply that will never find its ticket.

        A row is only abandoned once it is older than REPLY_STALE_HOURS, so a
        reply whose ticket is still a few seconds behind is left alone.
        """
        rf = row["fields"]
        when = (config.reply_time(rf.get(config.RF["thread_key"]))
                or rf.get(config.RF["reply_at"]))
        if not when or minutes(when, now_ms()) < config.REPLY_STALE_HOURS * 60:
            return False
        self.store.mark_teams_reply(row["record_id"])
        log.info("Gave up on staged reply %s: %s", row["record_id"], why)
        return True

    def drain_teams_replies(self):
        """Credit each staged Teams reply to the ticket in its own thread.

        The staging rows carry the thread root, so the match is exact - no
        guessing by channel or by who is oldest. A reply with no matching
        ticket is left unprocessed, in case its ticket arrives moments later.
        """
        rows = self.store.teams_replies()
        if not rows:
            return []
        # Earliest reply first, so the first answer in a thread is the one
        # credited - the order rows happen to arrive in must not decide it.
        rows.sort(key=lambda r: (
            config.reply_time(r["fields"].get(config.RF["thread_key"]))
            or r["fields"].get(config.RF["reply_at"]) or 0))
        by_root = {}
        for t in self.store.all_tickets():
            # A re-tag folded into an earlier ticket is not an inquiry, so it
            # must never be credited with a reply - the counted ticket is.
            if t["fields"].get(F["status"]) == S.NOT_INQUIRY:
                continue
            root = self._ticket_thread_root(t["fields"])
            if root:
                by_root.setdefault(root, []).append(t)
        agents = self.agents_by_id()
        support = {self.agent_name(oid, agents).strip().lower() for oid in agents}

        def is_support(name):
            n = (name or "").strip()
            suffix = f" ({self.OTHER_TEAM})"
            if n.endswith(suffix):
                return False
            return n.lower() in support or self.is_support_staff(n)

        matched = []
        for row in rows:
            rf = row["fields"]
            subject = rf.get(config.RF["thread_key"])
            root = config.reply_thread_key(subject)
            who, said = split_teams_reply(rf.get(config.RF["responder"]))
            # Prefer the moment Teams recorded the reply; the staged "Reply at"
            # is when the notification arrived, which the polling delays.
            when = config.reply_time(subject) or rf.get(config.RF["reply_at"])
            if not root or not who:
                self._give_up_on_reply(row, "no thread id in subject")
                continue
            tickets = by_root.get(root)
            if not tickets:
                log.info("Teams reply from %s: no ticket in thread %s yet", who, root)
                self._give_up_on_reply(row, "no ticket in thread " + root)
                continue
            # Oldest ticket in the thread still waiting for a Trading Support
            # reply. A Trading Support reply also replaces an earlier one from
            # outside the team (Sales chasing, a colleague cc'd), so the
            # responder is the person on our side who actually answered.
            from_support = is_support(who)
            if not from_support:
                mine = [t for t in tickets
                        if (t["fields"].get(F["requester_name"]) or "").strip().lower() == who.lower()
                        and t["fields"].get(F["status"]) not in S.FINAL]
                if mine:
                    # The requester writing in their own thread: a follow-up on
                    # the latest open ticket there, never a support reply.
                    own = max(mine, key=lambda t: t["fields"].get(F["created_at"]) or 0)
                    of = self.store.get_ticket(own["record_id"])["fields"]
                    last = of.get(F["last_requester_reply_at"]) or 0
                    # A re-tag already folded in this tick arrives here too.
                    if not when or last < when - 2 * 60000:
                        self.requester_followup(
                            own, None,
                            said or "(replied in the Teams thread - open the original chat to read it)",
                            when_ms=when)
                        log.info("%s: %s replied in thread %s - follow-up",
                                 of.get(F["ticket_no"]), who, root)
                    self.store.mark_teams_reply(row["record_id"])
                    continue

            def waiting_for(t):
                tf_ = t["fields"]
                if not tf_.get(F["first_reply_at"]):
                    return True
                return from_support and not is_support(tf_.get(F["first_responder"]))
            waiting = [t for t in tickets if waiting_for(t)]
            target = min(waiting or tickets,
                         key=lambda t: t["fields"].get(F["created_at"]) or 0)
            tf = target["fields"]
            if not waiting_for(target):
                # Already answered; the reply is a later one in the same thread.
                if said and from_support:
                    opens = [t for t in tickets if t["fields"].get(F["status"]) not in S.FINAL]
                    if opens:
                        latest = max(opens, key=lambda t: t["fields"].get(F["created_at"]) or 0)
                        self._append_answer(latest, who, when, said)
                self.store.mark_teams_reply(row["record_id"])
                continue
            upd = {F["first_responder"]: who}
            if when:
                upd[F["first_reply_at"]] = when
            self.store.update_ticket(target["record_id"], upd)
            # Keep this pass's copy current, so the next reply in the same
            # batch sees the answer and does not overwrite it.
            tf.update(upd)
            if said:
                self._append_answer(target, who, when, said)
            self.store.mark_teams_reply(row["record_id"])
            matched.append((tf.get(F["ticket_no"]), who))
            log.info("%s: first reply by %s (thread %s)",
                     tf.get(F["ticket_no"]), who, root)
        return matched

    def _append_answer(self, t, name, when, text):
        """Add a reply someone made directly in Teams to the ticket's
        "Replies so far", so the card shows the whole conversation."""
        f = self.store.get_ticket(t["record_id"])["fields"]
        line = f"[{fmt(when or now_ms())}] {name}: {text.strip()}"
        prev = f.get(F["answer"]) or ""
        if self._is_blank(prev):
            prev = ""
        if line in prev:
            return
        self.store.update_ticket(t["record_id"], {
            F["answer"]: (prev + "\n" + line).strip()[-ANSWER_LIMIT:]})
        self._refresh_card(t["record_id"])

    def clear_repeat_replies(self, tickets):
        """Empty the reply columns on re-tags that were folded into an earlier
        ticket but still picked up a reply. The answer belongs to the ticket
        that was counted."""
        cleared = []
        for t in tickets:
            f = t["fields"]
            if f.get(F["status"]) != S.NOT_INQUIRY:
                continue
            if not str(f.get(F["close_reason"]) or "").startswith(("Repeat tag", "Follow-up from requester")):
                continue
            if self._is_blank(f.get(F["first_responder"])) and not f.get(F["first_reply_at"]):
                continue
            cleared_cols = {F["first_responder"]: None, F["first_reply_at"]: None,
                            F["response_time"]: None, F["work_response_time"]: None,
                            F["frt_sla_work"]: None}
            self.store.update_ticket(t["record_id"], cleared_cols)
            for k in cleared_cols:
                f.pop(k, None)
            cleared.append(f.get(F["ticket_no"]))
        if cleared:
            log.info("Cleared replies wrongly credited to repeat tags: %s", ", ".join(cleared))
        return cleared

    def clear_teams_replies(self):
        """Blank the reply columns on Teams tickets.

        The Teams reply feed used to guess which ticket a reply belonged to,
        so the names it wrote cannot be trusted. Clearing them lets the
        corrected feed fill each ticket in again from its own thread.
        """
        cleared = []
        for t in self.store.all_tickets():
            f = t["fields"]
            if (f.get(F["source"]) or "") != "Teams":
                continue
            if not f.get(F["first_responder"]) and not f.get(F["first_reply_at"]):
                continue
            self.store.update_ticket(t["record_id"], {
                F["first_responder"]: None, F["first_reply_at"]: None,
                F["response_time"]: None, F["work_response_time"]: None,
                F["frt_sla_work"]: None})
            cleared.append(f.get(F["ticket_no"]) or t["record_id"])
        log.info("Cleared the reply columns on %d Teams tickets", len(cleared))
        return cleared

    def label_responders(self, tickets):
        """Keep the responder column honest.

        Teams now reports every thread reply, whoever sent it. Two things
        have to be corrected: the requester answering their own thread is
        not a support reply, and anyone outside Trading Support is marked
        so the workload figures are not credited to them.
        """
        agents = {self.agent_name(oid, self.agents_by_id()).strip().lower()
                  for oid in self.agents_by_id()}
        for t in tickets:
            f = t["fields"]
            who = (f.get(F["first_responder"]) or "").strip()
            if not who or self._is_blank(who) or who.endswith(f"({self.OTHER_TEAM})"):
                continue
            requester = (f.get(F["requester_name"]) or "").strip()
            # A ticket one of our own people raised (a #test in a broker
            # group) is answered by that same person: a real reply, keep it.
            ours = requester.lower() in agents or self.is_support_staff(requester) \
                or (f.get(F["question"]) or "").startswith("[TEST]")
            if requester and who.lower() == requester.lower() and not ours:
                # The requester chasing their own thread is not an answer.
                log.info("%s: clearing %s as responder - that is the requester",
                         f.get(F["ticket_no"]), who)
                cleared = {F["first_responder"]: None, F["first_reply_at"]: None,
                           F["response_time"]: None, F["work_response_time"]: None,
                           F["frt_sla_work"]: None}
                self.store.update_ticket(t["record_id"], cleared)
                # Clear the copy this tick is holding too. The later passes
                # read from it, and a stale first_reply_at makes them write a
                # response time back onto a ticket with no responder.
                for k in cleared:
                    f.pop(k, None)
                continue
            known = who.lower() in agents or self.is_support_staff(who)
            if not known:
                labelled = f"{who} ({self.OTHER_TEAM})"
                self.store.update_ticket(t["record_id"],
                                         {F["first_responder"]: labelled})
                f[F["first_responder"]] = labelled

    def sync_response_times(self, tickets):
        """Write the readable form of the reply time, including on rows the
        other workflows filled in."""
        from .report import _num
        for t in tickets:
            f = t["fields"]
            upd = {}
            # Resolution Minutes stays a number for the dashboard's sums;
            # Resolution time is the same figure people can read at a glance.
            res_text = human_duration(_num(f.get(F["resolution_min"])))
            if res_text and f.get(F["resolution_time"]) != res_text:
                upd[F["resolution_time"]] = res_text
            who = (f.get(F["first_responder"]) or "").strip()
            if who.endswith(f"({self.OTHER_TEAM})"):
                # Someone outside Trading Support answered first: the team's
                # response clock does not apply, so say so instead of a time.
                for key in ("response_time", "work_response_time", "frt_sla_work"):
                    if f.get(F[key]) != self.OTHER_TEAM:
                        upd[F[key]] = self.OTHER_TEAM
                if upd:
                    self.store.update_ticket(t["record_id"], upd)
                continue
            readable = human_duration(_num(f.get(F["first_reply_min"])))
            if readable and f.get(F["response_time"]) != readable:
                upd[F["response_time"]] = readable
            created, replied = f.get(F["created_at"]), f.get(F["first_reply_at"])
            if created and replied:
                work = max(0.0, business_minutes(created, replied) - self._held(f, replied))
                work_readable = human_duration(work)
                if work_readable and f.get(F["work_response_time"]) != work_readable:
                    upd[F["work_response_time"]] = work_readable
                    upd[F["frt_sla_work"]] = ("Met" if work <= config.FRT_SLA_MIN
                                              else "Breached")
            if upd:
                self.store.update_ticket(t["record_id"], upd)

    def _senior_answer_target(self, row, opens):
        """The ticket a senior's message is answering, when that is unambiguous.

        Grace and Sam both CC us and answer for us, and the sender alone
        cannot tell those apart. So the bot only attaches the message to a
        ticket when exactly one in the same group is still waiting for its
        first reply. Anything less clear-cut is left for a person to judge.
        """
        f = row["fields"]
        group = (f.get(F["group_name"]) or "").strip().lower()
        if not group:
            return None
        waiting = [t for t in opens
                   if t["record_id"] != row["record_id"]
                   and (t["fields"].get(F["group_name"]) or "").strip().lower() == group
                   and not t["fields"].get(F["first_reply_at"])
                   and not self.is_support_staff(t["fields"].get(F["requester_name"]))]
        return waiting[0] if len(waiting) == 1 else None

    def close_support_followups(self):
        """Handle rows raised by one of our own people.

        Two different things look identical from the sender alone: a CC for
        follow-up, and a senior actually answering. Where the target is
        obvious the answer is credited to them; otherwise the row is marked
        as a follow-up and says so, so nobody has to guess later.
        """
        opens = self.store.open_tickets()
        for t in opens:
            f = t["fields"]
            who = f.get(F["requester_name"])
            if not self.is_support_staff(who) or is_approval(f):
                continue
            target = self._senior_answer_target(t, opens)
            if target:
                text = (f.get(F["question"]) or f.get(F["text"]) or "").strip()
                tn = target["fields"].get(F["ticket_no"])
                log.info("%s looks like a senior answer by %s to %s",
                         f.get(F["ticket_no"]), who, tn)
                self.agent_reply(target, None, text, via_dm=False, responder_name=who)
                self.store.update_ticket(t["record_id"], {
                    F["status"]: S.NOT_INQUIRY, F["closed_at"]: now_ms(),
                    F["close_reason"]: f"Senior answer by {who}, recorded on {tn}"})
                self.fill_blanks([self.store.get_ticket(t["record_id"])])
                continue
            log.info("Closing %s: Trading Support follow-up by %s",
                     f.get(F["ticket_no"]), who)
            self.store.update_ticket(t["record_id"], {
                F["status"]: S.NOT_INQUIRY, F["closed_at"]: now_ms(),
                F["close_reason"]: "Trading Support follow-up, not a question"})
            self.fill_blanks([self.store.get_ticket(t["record_id"])])

    def adopt_unprocessed(self):
        """Pick up rows created by other workflows (e.g. your existing @mention workflow)."""
        with self.lock:
            seen = set()
            for t in self.store.unprocessed_tickets():
                f = t["fields"]
                if self._blank_row(f):
                    # A row someone added by hand in the Base with nothing in
                    # it yet. Not an inquiry: leave it alone until it has text.
                    continue
                mid = f.get(F["message_id"])
                if mid:
                    twins = [o for o in self.store.tickets_with_message(mid)
                             if o["record_id"] != t["record_id"] and o["fields"].get(F["status"])]
                    if twins or mid in seen:
                        # The workflow logged the same Teams/Lark message twice.
                        self.store.delete_ticket(t["record_id"])
                        log.info("Deleted %s: duplicate of message %s already logged",
                                 f.get(F["ticket_no"]), mid)
                        continue
                    seen.add(mid)
                if self.is_support_staff(f.get(F["requester_name"])):
                    # A Teams/Lark workflow logged one of our own follow-ups
                    # (a "we have escalated this" CC). Not a Sales inquiry.
                    self.store.update_ticket(t["record_id"], {
                        F["status"]: S.NOT_INQUIRY, F["closed_at"]: now_ms(),
                        F["close_reason"]: "Trading Support follow-up, not a question"})
                    continue
                cat, cats = classify(f.get(F["question"], ""))
                self.store.update_ticket(t["record_id"], {
                    F["status"]: S.PENDING,
                    F["category"]: f.get(F["category"]) or cat,
                    F["all_categories"]: f.get(F["all_categories"]) or joined(cats),
                    F["created_at"]: f.get(F["created_at"]) or now_ms(),
                    F["reopen_count"]: as_int(f.get(F["reopen_count"])),
                })

    # ============================================================ assignment
    def dispatch(self, announce_ids=(), exclude=()):
        """Fill free slots of Online agents from the queue. Returns assigned record ids."""
        with self.lock:
            agents = self.agents_by_id()
            online = [oid for oid, a in agents.items()
                      if a["fields"].get(F["agent_status"]) == AgentStatus.ONLINE and oid not in exclude
                      and not self.has_left(oid, agents)]
            if not online:
                return set()
            tickets = self.store.open_tickets()
            load = self.loads(tickets)
            done = set()
            for t in self.queue_of(tickets):
                free = [o for o in online if load.get(o, 0) < config.MAX_TICKETS_PER_AGENT]
                if not free:
                    break
                pick = min(free, key=lambda o: (load.get(o, 0),
                                                agents[o]["fields"].get(F["last_assigned_at"]) or 0))
                self._assign(t, pick, agents, announce=t["record_id"] in announce_ids)
                load[pick] = load.get(pick, 0) + 1
                done.add(t["record_id"])
            return done

    def _assign(self, t, open_id, agents, announce=False, by_reply=False):
        now = now_ms()
        f = t["fields"]
        reopened = as_int(f.get(F["reopen_count"])) > 0 and f.get(F["first_reply_at"])
        upd = {F["assignee"]: person(open_id), F["assignee_id"]: open_id,
               F["status"]: S.REOPENED if reopened else S.ASSIGNED}
        if not f.get(F["assigned_at"]):
            upd[F["assigned_at"]] = now
            upd[F["queue_min"]] = minutes(f.get(F["created_at"]) or now, now)
        rec = self.store.update_ticket(t["record_id"], upd)
        a = agents.get(open_id)
        if a:
            self.store.update_agent(a["record_id"], {F["last_assigned_at"]: now})
            a["fields"][F["last_assigned_at"]] = now
        rec = self.store.get_ticket(t["record_id"])
        name = self.agent_name(open_id, agents)
        if not by_reply:
            note = "🔁 **Reopened by requester — please follow up**" if reopened else "🆕 **New task assigned to you**"
            self._send_ticket_card(rec, open_id, note, agents)
        tn = rec["fields"].get(F["ticket_no"])
        if announce:
            self._status_note(rec["fields"], f"🎫 {tn} received · Category: {rec['fields'].get(F['category'])}\n"
                                             f"Assigned to {name}.")
        elif not by_reply:
            self._status_note(rec["fields"], f"👤 {tn} is now handled by {name}.")
        return rec

    # ============================================================ agent status
    def set_status(self, open_id, status):
        with self.lock:
            agents = self.agents_by_id(fresh=True)
            a = agents.get(open_id)
            if not a:
                return None, "You are not registered as a Trading Support agent. Ask your lead to add you to the Agents table."
            if self.has_left(open_id, agents) and status != AgentStatus.OFFLINE:
                return None, "You are no longer on the Trading Support rota, so tasks are not assigned to you."
            old = a["fields"].get(F["agent_status"]) or AgentStatus.OFFLINE
            now = now_ms()
            note = ""
            if old != status:
                self._close_logs(open_id, now)
                if status != AgentStatus.OFFLINE:
                    self.store.create_log({F["log_agent"]: person(open_id), F["log_agent_id"]: open_id,
                                           F["log_status"]: status, F["log_start"]: now,
                                           F["log_date"]: day_start(now)})
                self.store.update_agent(a["record_id"], {F["agent_status"]: status, F["status_since"]: now})
                a["fields"][F["agent_status"]] = status
                a["fields"][F["status_since"]] = now
                if status in (AgentStatus.OFFLINE, AgentStatus.BREAK) and config.RELEASE_UNANSWERED_ON_OFFLINE:
                    n = self._release_agent_tickets(open_id)
                    if n:
                        note = (f"↩️ {n} new task(s) you had not answered yet were passed to "
                                f"an Online agent (or back to the queue if nobody is Online).")
                if status == AgentStatus.ONLINE:
                    self.dispatch()
            tickets = self.store.open_tickets()
            active = self.loads(tickets).get(open_id, 0)
            card = cards.status_card(self.agent_name(open_id, agents), status, active,
                                     len(self.queue_of(tickets)), note)
            return card, None

    def quick_status_card(self, open_id, status):
        """The status card as it will look, from what the bot already knows,
        so the button responds at once. set_status sends the exact one after."""
        agents = self.agents_by_id()
        if open_id not in agents:
            return None
        loads, queue = getattr(self, "_last_counts", ({}, 0))
        return cards.status_card(self.agent_name(open_id, agents), status,
                                 loads.get(open_id, 0), queue)

    def _close_logs(self, open_id, end_ms):
        for lg in self.store.open_logs():
            if lg["fields"].get(F["log_agent_id"]) == open_id:
                st = lg["fields"].get(F["log_start"]) or end_ms
                self.store.update_log(lg["record_id"], {F["log_end"]: end_ms,
                                                        F["log_minutes"]: minutes(st, end_ms)})

    def _release_agent_tickets(self, open_id):
        n = 0
        for t in self.store.open_tickets():
            f = t["fields"]
            if f.get(F["assignee_id"]) == open_id and f.get(F["status"]) in (S.ASSIGNED, S.REOPENED) \
                    and (f.get(F["status"]) == S.REOPENED or not f.get(F["first_reply_at"])):
                self.store.update_ticket(t["record_id"], {F["status"]: S.PENDING})
                self._remove_card(t["record_id"])
                n += 1
        if n:
            self.dispatch(exclude={open_id})
        return n

    # ============================================================ replies
    def agent_reply(self, t, agent_id, text, via_dm, responder_name=None):
        """An agent answered (in the group thread, or by quoting the card in the bot chat)."""
        with self.lock:
            t = self.store.get_ticket(t["record_id"])
            f = t["fields"]
            if f.get(F["status"]) in S.FINAL:
                return f"{f.get(F['ticket_no'])} is closed and can no longer be updated."
            if is_approval(f):
                if not via_dm:
                    return None
                if not self.approvals:
                    return "Approval comments are not switched on in this bot."
                # Posted on the approval as a comment; that comment is the
                # answer and, the first time, the end of the resolution time.
                return self.approvals.reply(t, agent_id, text)
            agents = self.agents_by_id()
            name = responder_name or self.agent_name(agent_id, agents)
            now = now_ms()
            undelivered = None
            if via_dm:
                body = f"💬 {name} (Trading Support) · {f.get(F['ticket_no'])}\n{text}"
                try:
                    if f.get(F["source"]) == "Teams":
                        self.msg.teams_reply(f, body)
                    elif f.get(F["message_id"]):
                        self.msg.reply_thread(f[F["message_id"]], body)
                    elif f.get(F["chat_id"]):
                        # No thread to hang the reply on, so post it in the group.
                        self.msg.group_text(f[F["chat_id"]], body)
                    else:
                        raise RuntimeError(
                            "this ticket has no original message or chat recorded, so there "
                            "is nowhere to post the reply. Open the original chat from the "
                            "card and answer there. Tickets the bot creates itself do not "
                            "have this problem.")
                    log.info("Reply by %s on %s posted to %s", name, f.get(F["ticket_no"]),
                             f.get(F["source"]) or "Lark")
                except Exception as e:
                    # Keep the answer on the ticket, but never pretend it was sent.
                    log.warning("reply delivery failed for %s: %s", f.get(F["ticket_no"]), e)
                    undelivered = (f"⚠️ {f.get(F['ticket_no'])}: your reply was saved to the "
                                   f"ticket but was NOT delivered to the requester — {e}")
            # Only rota agents take ownership by replying; support staff just answer.
            if (f.get(F["status"]) == S.PENDING or not f.get(F["assignee_id"])) \
                    and agent_id in agents:
                self._assign(t, agent_id, agents, by_reply=True)
                f = self.store.get_ticket(t["record_id"])["fields"]
            upd = {F["last_agent_reply_at"]: now, F["agent_reply_count"]: as_int(f.get(F["agent_reply_count"])) + 1}
            # Keep the answer itself, so the Base shows how each inquiry was handled.
            if text and text.strip():
                line = f"[{fmt(now)}] {name}: {text.strip()}"
                # A placeholder must not survive in front of the real answer.
                prev = f.get(F["answer"]) or ""
                if self._is_blank(prev):
                    prev = ""
                upd[F["answer"]] = (prev + "\n" + line).strip()[-ANSWER_LIMIT:]
            # A reply while On hold / Pending other team keeps it parked.
            if f.get(F["status"]) not in (S.RESOLVED,) + S.PARKED:
                upd[F["status"]] = S.ANSWERED
            if not f.get(F["first_reply_at"]):
                frt = minutes(f.get(F["created_at"]) or now, now)
                # "First support responder" is a Text column and the minutes /
                # SLA columns are formulas, so only the name is written here.
                work = max(0.0, business_minutes(f.get(F["created_at"]) or now, now) - self._held(f, now))
                upd.update({F["first_reply_at"]: now, F["first_responder"]: name,
                            F["first_reply_min"]: frt,
                            F["frt_sla"]: "Met" if frt <= config.FRT_SLA_MIN else "Breached",
                            # written here too, so a placeholder never outlives
                            # the answer that replaced it
                            F["response_time"]: human_duration(frt),
                            F["work_response_time"]: human_duration(work),
                            F["frt_sla_work"]: "Met" if work <= config.FRT_SLA_MIN else "Breached"})
            self.store.update_ticket(t["record_id"], upd)
            log.info("Recorded reply on %s in Base (first reply: %s)", f.get(F["ticket_no"]),
                     "yes" if F["first_reply_at"] in upd else "already set")
            self._refresh_card(t["record_id"])
            self.dispatch()   # slot may have freed if Answered doesn't count as active
            return undelivered

    def claim_reply(self, ticket_no, agent_id, when_ms=None, responder_name=None):
        """Record a reply that happened outside the bot - in a Teams thread.

        The bot has no Teams event feed, so those replies are invisible to it.
        This lets the agent say "that one was me, at this time" afterwards.
        """
        with self.lock:
            t = self.store.find_ticket_by_no((ticket_no or "").strip().upper())
            if not t:
                return f"No ticket numbered {ticket_no}. Check the number in the Base."
            f = t["fields"]
            if f.get(F["status"]) in S.FINAL:
                return f"{ticket_no} is closed and can no longer be updated."
            name = responder_name or self.agent_name(agent_id)
            if f.get(F["first_reply_at"]):
                return (f"{ticket_no} already shows {f.get(F['first_responder']) or 'someone'} "
                        f"as first responder at {fmt(f[F['first_reply_at']])}. "
                        "Change it in the Base if that is wrong.")
            when = when_ms or now_ms()
            created = f.get(F["created_at"]) or when
            if when < created:
                return (f"{fmt(when)} is before {ticket_no} was raised "
                        f"({fmt(created)}). Check the time.")
            frt = minutes(created, when)
            work = max(0.0, business_minutes(created, when) - self._held(f, when))
            upd = {F["first_reply_at"]: when, F["first_responder"]: name,
                   F["first_reply_min"]: frt,
                   F["frt_sla"]: "Met" if frt <= config.FRT_SLA_MIN else "Breached",
                   F["response_time"]: human_duration(frt),
                   F["work_response_time"]: human_duration(work),
                   F["frt_sla_work"]: "Met" if work <= config.FRT_SLA_MIN else "Breached"}
            if f.get(F["status"]) in (S.PENDING, None, ""):
                upd[F["status"]] = S.ANSWERED
            self.store.update_ticket(t["record_id"], upd)
            return (f"✅ {ticket_no}: {name} recorded as first responder at {fmt(when)} "
                    f"({human_duration(work)} in working hours - "
                    f"{upd[F['frt_sla_work']]}).")

    def drop_folded_rows(self):
        """One-off tidy-up: rows already folded into an earlier ticket (repeat
        tags, requester follow-ups) are removed, their message kept under
        Follow-up Messages of that ticket, and lines written twice there are
        written once."""
        tickets = self.store.all_tickets()
        by_no = {t["fields"].get(F["ticket_no"]): t for t in tickets}
        gone = []
        with self.lock:
            for t in tickets:
                f = t["fields"]
                reason = str(f.get(F["close_reason"]) or "")
                if f.get(F["status"]) != S.NOT_INQUIRY or not reason.startswith(
                        ("Repeat tag", "Follow-up from requester")):
                    continue
                parent = by_no.get(reason.split()[-1])
                if parent and reason.startswith("Repeat tag"):
                    self._note_on(parent, f, f.get(F["created_at"]))
                self._drop_row(t)
                gone.append(f.get(F["ticket_no"]))
            for t in self.store.all_tickets():
                have = t["fields"].get(F["follow_ups"]) or ""
                lines = [x for x in have.split("\n") if x.strip()]
                once = list(dict.fromkeys(lines))
                if len(once) < len(lines):
                    self.store.update_ticket(t["record_id"], {F["follow_ups"]: "\n".join(once)})
                    self._refresh_card(t["record_id"])
        return gone

    def _drop_row(self, t):
        try:
            self.store.delete_ticket(t["record_id"])
        except Exception as e:
            log.warning("could not remove folded row %s: %s", t["fields"].get(F["ticket_no"]), e)

    def _note_on(self, anchor, f, when):
        """Keep a folded message under Follow-up Messages of the ticket it
        belongs to, once."""
        text = (f.get(F["question"]) or f.get(F["text"]) or "").strip()
        if not text:
            return
        cur = self.store.get_ticket(anchor["record_id"])["fields"]
        who = (f.get(F["requester_name"]) or "Requester").strip()
        line = f"[{fmt(when or now_ms())}] {who}: {text}"
        have = cur.get(F["follow_ups"]) or ""
        if line in have.split("\n"):
            return
        self.store.update_ticket(anchor["record_id"],
                                 {F["follow_ups"]: (have + "\n" + line).strip()})

    def requester_followup(self, t, sender_id, text, when_ms=None):
        """Sales (or anyone not an agent) wrote again in the ticket thread."""
        with self.lock:
            t = self.store.get_ticket(t["record_id"])
            f = t["fields"]
            tn = f.get(F["ticket_no"])
            if f.get(F["status"]) in S.FINAL:
                return ("closed", f"🔒 {tn} was closed after {config.AUTO_CLOSE_HOURS}h with no response and cannot be "
                                  f"reopened. Please raise a new inquiry (@ the bot or use the Helpdesk button).")
            now = now_ms()
            who = (f.get(F["requester_name"]) or "Requester").strip()
            log_line = f"[{fmt(when_ms or now)}] {who}: {text}"
            have = f.get(F["follow_ups"]) or ""
            upd = {F["last_requester_reply_at"]: now}
            if log_line not in have.split("\n"):
                upd[F["follow_ups"]] = (have + "\n" + log_line).strip()
            status = f.get(F["status"])
            agents = self.agents_by_id()
            assignee = f.get(F["assignee_id"])
            if status in (S.ANSWERED, S.RESOLVED):
                upd[F["reopen_count"]] = as_int(f.get(F["reopen_count"])) + 1
                online = assignee in agents and agents[assignee]["fields"].get(F["agent_status"]) == AgentStatus.ONLINE
                upd[F["status"]] = S.REOPENED if online else S.PENDING
                self.store.update_ticket(t["record_id"], upd)
                rec = self.store.get_ticket(t["record_id"])
                self._alert(f"🔁 {tn} REOPENED by requester ({f.get(F['group_name'])}) · "
                            f"{'with ' + self.agent_name(assignee, agents) if online else 'back in queue (priority)'}")
                if online:
                    self._send_ticket_card(rec, assignee, "🔁 **Reopened by requester — please follow up**", agents)
                else:
                    self.dispatch()
                return ("reopened", None)
            self.store.update_ticket(t["record_id"], upd)
            # Not solved yet (assigned, on hold, reopened): keep the status, show
            # the message under the replies on the card, and ping the agent so
            # it makes a sound - a card update alone is silent.
            if assignee and status in (S.ASSIGNED, S.REOPENED, S.ON_HOLD):
                try:
                    self.msg.dm_text(assignee, f"✉️ {who} wrote again on {tn} ({status}): {text}")
                except Exception:
                    pass
            self._refresh_card(t["record_id"])
            return ("updated", None)

    # ============================================================ card actions
    def resolve(self, rid, agent_id):
        with self.lock:
            t = self.store.get_ticket(rid)
            f = t["fields"]
            if f.get(F["status"]) in S.FINAL:
                # Closed or marked Not an inquiry in the Base: nothing left to
                # resolve, so take the card away instead of ignoring the press.
                self._remove_card(rid, t)
                return f"{f.get(F['ticket_no'])} is already {f.get(F['status'])} - card removed."
            now = now_ms()
            if is_approval(f):
                # Resolve only closes the card. The resolution time is the
                # first comment on the approval, recorded when it is made.
                upd = {F["status"]: S.RESOLVED, F["resolved_by"]: person(agent_id)}
                if f.get(F["first_comment_at"]):
                    upd[F["resolved_at"]] = f[F["first_comment_at"]]
                if not f.get(F["assignee_id"]):
                    upd.update({F["assignee"]: person(agent_id), F["assignee_id"]: agent_id})
                self.store.update_ticket(rid, upd)
                self._remove_card(rid)
                self.dispatch()
                note = self.approvals.resolve_note(f) if self.approvals else None
                if note:
                    try:
                        self.msg.dm_text(agent_id, note)
                    except Exception:
                        pass
                return f"{f.get(F['ticket_no'])} resolved."
            res = self._resolution(f, now)
            upd = {F["status"]: S.RESOLVED, F["resolved_at"]: now, F["resolved_by"]: person(agent_id),
                   F["resolution_min"]: res, F["resolution_time"]: human_duration(res),
                   F["res_sla"]: "Met" if res <= config.RESOLUTION_SLA_MIN else "Breached"}
            if not f.get(F["assignee_id"]):
                upd.update({F["assignee"]: person(agent_id), F["assignee_id"]: agent_id})
            self.store.update_ticket(rid, upd)
            self._thread_note(f, f"✅ {f.get(F['ticket_no'])} marked resolved by {self.agent_name(agent_id)}. "
                                 f"Reply in this thread within {config.AUTO_CLOSE_HOURS}h if you still need help; "
                                 f"after that it closes automatically.")
            self._remove_card(rid)
            self.dispatch()
            return f"{f.get(F['ticket_no'])} resolved."

    TAKEABLE = (S.PENDING, S.ASSIGNED, S.REOPENED, S.ON_HOLD, S.PENDING_OTHER)

    def takeable(self, open_id):
        """Open tickets another agent (or the queue) is holding that this
        agent could take over, oldest first."""
        rows = [t for t in self.store.open_tickets()
                if t["fields"].get(F["status"]) in self.TAKEABLE
                and t["fields"].get(F["assignee_id"]) != open_id]
        rows.sort(key=lambda t: t["fields"].get(F["created_at"]) or 0)
        return rows

    def take_card(self, open_id):
        agents = self.agents_by_id()
        rows = []
        for t in self.takeable(open_id):
            f = t["fields"]
            holder = (self.agent_name(f.get(F["assignee_id"]), agents)
                      if f.get(F["assignee_id"]) and f.get(F["status"]) != S.PENDING else "Queue")
            rows.append({"rid": t["record_id"], "no": f.get(F["ticket_no"]),
                         "status": f.get(F["status"]), "holder": holder,
                         "category": f.get(F["category"]), "since": f.get(F["created_at"]),
                         "question": f.get(F["question"]) or f.get(F["text"]) or ""})
        return cards.take_card(rows)

    def take(self, rid, open_id):
        """An agent takes a ticket over from a colleague (or the queue)."""
        with self.lock:
            agents = self.agents_by_id()
            if open_id not in agents:
                return "Only Trading Support agents can take tickets."
            if agents[open_id]["fields"].get(F["agent_status"]) != AgentStatus.ONLINE:
                return "Go Online first, then take the ticket."
            t = self.store.get_ticket(rid)
            f = t["fields"]
            tn = f.get(F["ticket_no"])
            if f.get(F["status"]) not in self.TAKEABLE:
                return f"{tn} can no longer be taken ({f.get(F['status'])})."
            old = f.get(F["assignee_id"])
            if old == open_id and f.get(F["status"]) != S.PENDING:
                return f"{tn} is already yours."
            self._remove_card(rid, t)
            upd = {F["assignee"]: person(open_id), F["assignee_id"]: open_id}
            if f.get(F["status"]) == S.PENDING:
                reopened = as_int(f.get(F["reopen_count"])) > 0 and f.get(F["first_reply_at"])
                upd[F["status"]] = S.REOPENED if reopened else S.ASSIGNED
            if not f.get(F["assigned_at"]):
                now = now_ms()
                upd[F["assigned_at"]] = now
                upd[F["queue_min"]] = minutes(f.get(F["created_at"]) or now, now)
            self.store.update_ticket(rid, upd)
            name = self.agent_name(open_id, agents)
            was = self.agent_name(old, agents) if old and old in agents else None
            rec = self.store.get_ticket(rid)
            self._send_ticket_card(rec, open_id, f"✋ **You took this task" +
                                   (f" from {was}**" if was and old != open_id else "**"), agents)
            if was and old != open_id:
                try:
                    self.msg.dm_text(old, f"✋ {name} took {tn} over from you. Nothing more needed from you on it.")
                except Exception:
                    pass
            log.info("%s taken by %s%s", tn, name, f" from {was}" if was else "")
            return f"{tn} is now yours."

    def release(self, rid, agent_id):
        with self.lock:
            f = self.store.get_ticket(rid)["fields"]
            if f.get(F["status"]) in S.FINAL + (S.RESOLVED,):
                return "This ticket is already resolved/closed."
            self.store.update_ticket(rid, {F["status"]: S.PENDING})
            self._alert(f"↩️ {f.get(F['ticket_no'])} released to the queue by {self.agent_name(agent_id)}")
            # skip the releasing agent so the ticket goes to someone else
            assigned = self.dispatch(exclude={agent_id})
            self._refresh_card(rid)
            return "Returned to queue." + ("" if rid in assigned else " It will be picked up when an agent is free.")

    def hold(self, rid, agent_id, remark=""):
        """On hold for an internal check: still the agent's, frees a slot, and
        the response and resolution clocks keep running."""
        return self._park(rid, agent_id, S.ON_HOLD, remark)

    def pending_other(self, rid, agent_id, remark=""):
        """Waiting on another team, beyond our control: the clocks stop until
        the agent picks it back up or resolves it."""
        return self._park(rid, agent_id, S.PENDING_OTHER, remark)

    def _park(self, rid, agent_id, kind, remark):
        with self.lock:
            f = self.store.get_ticket(rid)["fields"]
            tn = f.get(F["ticket_no"])
            if f.get(F["status"]) in S.FINAL + (S.RESOLVED,):
                return "This ticket is already resolved or closed."
            remark = (remark or "").strip()
            if f.get(F["status"]) == kind and not remark:
                return f"{tn} is already {kind}."
            now = now_ms()
            upd = {F["status"]: kind}
            if remark or f.get(F["status"]) != kind:
                upd[F["hold_remark"]] = remark or None
            if kind == S.PENDING_OTHER:
                if not f.get(F["hold_started_at"]):
                    upd[F["hold_started_at"]] = now
            elif f.get(F["hold_started_at"]):
                # Pending other team -> On hold: the paused time ends here.
                upd[F["hold_min"]] = round(self._held(f, now), 1)
                upd[F["hold_started_at"]] = None
            if not f.get(F["assignee_id"]):
                upd.update({F["assignee"]: person(agent_id), F["assignee_id"]: agent_id})
            self.store.update_ticket(rid, upd)
            self._refresh_card(rid)
            why = f" ({remark})" if remark else ""
            if kind == S.PENDING_OTHER:
                self.dispatch()      # the freed slot can take the next new task
                return (f"⏳ {tn} is Pending other team{why}. Response and resolution time are "
                        f"paused until you pick it back up or resolve it. You can take a new task meanwhile.")
            return (f"⏸ {tn} is On hold{why}. Response and resolution time keep counting, "
                    f"and it still takes one of your {config.MAX_TICKETS_PER_AGENT} slots, "
                    f"so no extra new task is assigned for it.")

    def resume(self, rid, agent_id):
        """Pick a parked ticket back up."""
        with self.lock:
            f = self.store.get_ticket(rid)["fields"]
            tn = f.get(F["ticket_no"])
            if f.get(F["status"]) not in S.PARKED:
                return f"{tn} is not on hold."
            load = self.loads(self.store.open_tickets()).get(agent_id, 0)
            if f.get(F["assignee_id"]) == agent_id and f.get(F["status"]) in self.active_statuses():
                load -= 1           # On hold already takes its slot
            if load >= config.MAX_TICKETS_PER_AGENT:
                return (f"You already have {load} open tickets. Resolve one or set it "
                        f"Pending other team before picking {tn} back up.")
            now = now_ms()
            self.store.update_ticket(rid, {
                F["status"]: S.ASSIGNED,
                F["assignee"]: person(agent_id), F["assignee_id"]: agent_id,
                F["hold_min"]: round(self._held(f, now), 1), F["hold_started_at"]: None})
            self._status_note(f, f"▶️ {tn} is being worked on again by {self.agent_name(agent_id)}.")
            self._refresh_card(rid)
            return f"{tn} resumed."

    def my_parkable(self, open_id):
        rows = [t for t in self.store.open_tickets()
                if t["fields"].get(F["assignee_id"]) == open_id
                and t["fields"].get(F["status"]) in (S.ASSIGNED, S.REOPENED, S.ANSWERED) + S.PARKED]
        rows.sort(key=lambda t: t["fields"].get(F["created_at"]) or 0)
        return rows

    def park_card(self, open_id, kind):
        rows = [{"rid": t["record_id"], "no": t["fields"].get(F["ticket_no"]),
                 "status": t["fields"].get(F["status"]),
                 "remark": t["fields"].get(F["hold_remark"]) or "",
                 "question": t["fields"].get(F["question"]) or t["fields"].get(F["text"]) or ""}
                for t in self.my_parkable(open_id)]
        return cards.park_card(rows, kind)

    def change_category(self, rid, category):
        with self.lock:
            self.store.update_ticket(rid, {F["category"]: category})
            self._refresh_card(rid)
            return f"Category set to {category}."

    def my_tickets(self, open_id):
        mine = [t for t in self.store.open_tickets() if t["fields"].get(F["assignee_id"]) == open_id
                and t["fields"].get(F["status"]) != S.PENDING]
        for t in mine:
            self._send_ticket_card(t, open_id)
        return len(mine)

    def team_overview(self):
        """Who is Online / Break / Offline right now, and how loaded they are."""
        agents = self.agents_by_id()
        tickets = self.store.open_tickets()
        load = self.loads(tickets)
        rows = []
        for oid, a in agents.items():
            if self.has_left(oid, agents):
                continue                    # no longer on the team
            f = a["fields"]
            rows.append({"name": self.agent_name(oid, agents),
                         "status": f.get(F["agent_status"]) or AgentStatus.OFFLINE,
                         "open": load.get(oid, 0),
                         "since": f.get(F["status_since"])})
        rank = {AgentStatus.ONLINE: 0, AgentStatus.BREAK: 1, AgentStatus.OFFLINE: 2}
        rows.sort(key=lambda r: (rank.get(r["status"], 3), -r["open"], r["name"]))
        return rows, len(self.queue_of(tickets))

    def queue_summary(self):
        q = self.queue_of(self.store.open_tickets())
        if not q:
            return "Queue is empty 🎉"
        now = now_ms()
        lines = [f"{i+1}. {t['fields'].get(F['ticket_no'])} · {t['fields'].get(F['category'])} · "
                 f"waiting {int(minutes(t['fields'].get(F['created_at']) or now, now))} min"
                 for i, t in enumerate(q[:15])]
        return "Waiting in queue:\n" + "\n".join(lines)

    def board_summary(self, limit=40):
        """What each agent is holding, one line per ticket.

        The queue is only counted, not listed: it can run to dozens of rows
        and the point of this view is who is carrying what.
        """
        tickets = self.store.open_tickets()
        agents = self.agents_by_id()
        queued = {t["record_id"] for t in self.queue_of(tickets)}
        mine = {}
        for t in tickets:
            if t["record_id"] in queued:
                continue
            f = t["fields"]
            oid = f.get(F["assignee_id"])
            if not oid:
                continue
            mine.setdefault(self.agent_name(oid, agents), []).append(f)
        lines, shown = [], 0
        for who in sorted(mine):
            rows = mine[who]
            lines.append(f"\n{who} ({len(rows)})")
            for f in rows:
                if shown >= limit:
                    continue
                text = " ".join((f.get(F["question"]) or f.get(F["text"]) or "").split())
                if len(text) > 45:
                    text = text[:45].rstrip() + "…"
                lines.append(f"  {f.get(F['ticket_no'])} · {text or '(no text)'}")
                shown += 1
        held = sum(len(v) for v in mine.values())
        if shown < held:
            lines.append(f"\n…and {held - shown} more.")
        if queued:
            lines.append(f"\nIn queue: {len(queued)} (type queue to see them)")
        if not lines:
            return "Nobody is holding a ticket right now 🎉"
        return "Open tickets:" + "\n".join(lines)

    # ============================================================ scheduler
    def tick(self):
        """One pass of the background work.

        Each step takes the lock on its own, so a button press (Online, Break,
        a reply) waits for one short step at most, not for the whole pass.
        The roster and attendance work never touches tickets and runs without
        the lock at all.
        """
        started = time.monotonic()
        now = now_ms()
        for step in (lambda: self._split_logs_at_midnight(now),
                     self.adopt_unprocessed,
                     self.close_support_followups,
                     # Before anything assigns or answers it, fold a quick
                     # re-tag into the ticket it repeats.
                     self.merge_repeat_tags,
                     # Credit staged Teams thread replies before anything reads
                     # the responder columns.
                     self.drain_teams_replies,
                     self._tick_open_tickets,
                     # Resolved/Closed by hand in the Base: record when.
                     self.stamp_manual_resolutions,
                     self.dispatch,
                     lambda: self._tick_alerts(now),
                     lambda: self.shift_reminders(now),
                     lambda: self._maybe_weekly_report(now)):
            with self.lock:
                step()
        # Lark Approval: reads Lark without the lock (it takes the lock
        # itself only to write), so a slow API never holds up a button press.
        self._poll_approvals()
        took = time.monotonic() - started
        if took > 20:
            log.info("Background pass took %.0fs", took)
        # shift schedule: re-read on its own so nobody has to type "roster"
        if self.roster_sync and config.ROSTER_SYNC_HOURS:
            due = config.ROSTER_SYNC_HOURS * 3600000
            if now - self._last_roster_sync >= due:
                self._last_roster_sync = now
                try:
                    out = self.roster_sync()
                    log.info("Roster refreshed: %s shift day(s), %s changed, %s removed",
                             out.get("written"), out.get("changed"), out.get("removed"))
                except Exception as e:
                    log.warning("could not refresh the roster: %s", e)

        # attendance: live every 15 min, final run for yesterday after midnight
        if now - self._last_att_run >= 15 * 60000:
            self._last_att_run = now
            today = day_start(now)
            if self._last_att_day and self._last_att_day != today:
                self.compute_attendance(self._last_att_day)
            self._last_att_day = today
            self.compute_attendance(today)

    def _poll_approvals(self):
        if not self.approvals:
            return
        try:
            self.approvals.poll()
        except Exception:
            log.exception("approval check failed")

    def _tick_open_tickets(self):
        opens = self.store.open_tickets()
        self.label_responders(opens)
        self.sync_response_times(opens)
        self.fill_blanks(opens)
        # Answered elsewhere (Teams thread, typed into the Base): out of the
        # queue before anyone can be assigned it.
        self.mark_answered(opens)

    def _tick_alerts(self, now):
        tickets = self.store.open_tickets()
        self._last_counts = (self.loads(tickets), len(self.queue_of(tickets)))
        for t in tickets:
            f, rid = t["fields"], t["record_id"]
            created = f.get(F["created_at"]) or now
            tn = f.get(F["ticket_no"])
            # first-response warning
            if config.FRT_ALERTS and not f.get(F["first_reply_at"]) \
                    and f.get(F["status"]) != S.PENDING_OTHER \
                    and not f.get(F["frt_alerted"]) \
                    and business_minutes(created, now) >= config.FRT_WARN_MIN:
                who = self.agent_name(f.get(F["assignee_id"])) if f.get(F["assignee_id"]) else "UNASSIGNED"
                self._alert(f"⏰ {tn} has no first reply after {int(minutes(created, now))} min "
                            f"(SLA {config.FRT_SLA_MIN}) · {who} · {f.get(F['category'])}")
                self.store.update_ticket(rid, {F["frt_alerted"]: True})
            # resolution warning
            if config.RESOLUTION_ALERTS \
                    and f.get(F["status"]) in (S.PENDING, S.ASSIGNED, S.REOPENED) \
                    and not f.get(F["res_alerted"]) \
                    and business_minutes(created, now) >= config.RESOLUTION_WARN_MIN:
                self._alert(f"⚠️ {tn} open for {int(minutes(created, now))} min "
                            f"(resolution SLA {config.RESOLUTION_SLA_MIN})")
                self.store.update_ticket(rid, {F["res_alerted"]: True})
            # 24h auto-close
            if f.get(F["status"]) in (S.ANSWERED, S.RESOLVED):
                last = max(f.get(F["last_agent_reply_at"]) or 0, f.get(F["resolved_at"]) or 0)
                if last and now - last >= config.AUTO_CLOSE_HOURS * 3600000:
                    self._auto_close(t, now)

    # ============================================================ weekly report
    def weekly_report(self, now=None):
        """Build last week's report (Mon 00:00 -> this Mon 00:00, local time) and send it."""
        now = now or now_ms()
        end = now
        start = day_start(now) - 4 * 24 * 3600000      # Monday 00:00 of this week
        tickets = self.store.tickets_since(start)
        text = build_weekly_report(tickets, start, end, self.agent_name, config.FRT_SLA_MIN)
        if config.CREDIT_LINE:
            text += f"\n\n— {config.CREDIT_LINE}"
        for cid in config.REPORT_CHAT_IDS:
            try:
                self.msg.group_text(cid, text)
            except Exception as e:
                log.warning("weekly report to chat %s failed: %s", cid, e)
        for oid in config.REPORT_USER_OPEN_IDS:
            try:
                self.msg.dm_text(oid, text)
            except Exception as e:
                log.warning("weekly report to user %s failed: %s", oid, e)
        log.info("Weekly report sent for week starting %s (%d tickets)", fmt(start, "%Y-%m-%d"), len(tickets))
        return text

    def _maybe_weekly_report(self, now):
        local = to_dt(now)
        if local.weekday() != config.REPORT_WEEKDAY or local.hour < config.REPORT_HOUR:
            return
        week_key = fmt(day_start(now), "%Y-%m-%d")
        if self._last_report_week == week_key:
            return
        self._last_report_week = week_key
        self.weekly_report(now)

    # ============================================================ blanks
    # An empty cell could mean three different things. Say which.
    AWAITING = "Awaiting reply"      # still open, a real answer may yet come
    UNKNOWN = "Not recorded"         # finished, but nobody told the bot who
    NOT_APPLICABLE = "Not applicable"  # never a question in the first place
    AWAITING_RESOLUTION = "Awaiting resolution"
    OTHER_TEAM = "Other team"        # answered by someone outside Trading Support

    BLANK_COLUMNS = ("first_responder", "response_time",
                     "work_response_time", "frt_sla_work")

    def _blank_label(self, status):
        if status == S.NOT_INQUIRY:
            return self.NOT_APPLICABLE
        if status in S.FINAL:
            return self.UNKNOWN
        return self.AWAITING

    def _not_member_answer(self, f, members=None):
        """True when someone other than the team's agents answered first:
        another team, or Trading Support staff who are not agents (Grace)."""
        who = (f.get(F["first_responder"]) or "").strip()
        if self._is_blank(who):
            return False
        if members is None:
            agents = self.agents_by_id()
            members = {self.agent_name(oid, agents).strip().lower() for oid in agents}
        return who.lower() not in members

    def _is_blank(self, value):
        """Empty, or one of our own placeholders - either way, fillable."""
        return not value or value in (self.AWAITING, self.UNKNOWN,
                                      self.NOT_APPLICABLE,
                                      self.AWAITING_RESOLUTION)

    def fill_blanks(self, tickets):
        """Give every row a category, a link back to its chat, and a reply
        column that says which kind of empty it is.

        Rows the other workflows create arrive with a status already set, so
        they never passed through adopt_unprocessed and have no category.
        This catches them, and re-labels placeholders when a status changes.
        """
        agents = self.agents_by_id()
        members = {self.agent_name(oid, agents).strip().lower() for oid in agents}
        for t in tickets:
            f = t["fields"]
            upd = {}

            # Blank, or stuck on the catch-all because the keyword list has
            # grown since the row was filed. Re-read it either way; a row that
            # already has a real category is never overwritten.
            current = f.get(F["category"])
            if not current or current == OTHER:
                text = f.get(F["question"]) or f.get(F["text"]) or ""
                cat, cats = classify(text)
                if cat != current:
                    upd[F["category"]] = cat
                if cats and not f.get(F["all_categories"]):
                    upd[F["all_categories"]] = joined(cats)

            link = config.chat_link(f.get(F["chat_id"]))
            if link and not f.get(F["chat_link"]):
                upd[F["chat_link"]] = {
                    "link": link,
                    "text": f.get(F["group_name"]) or "Open the chat"}

            # Only the two types the Base offers: an empty cell or an old
            # label (such as "Sales") is worked out again from the group.
            if f.get(F["inquiry_type"]) not in config.INQUIRY_TYPES:
                upd[F["inquiry_type"]] = config.inquiry_type(f.get(F["group_name"]))

            label = self._blank_label(f.get(F["status"]))
            if not f.get(F["first_reply_at"]):
                for key in self.BLANK_COLUMNS:
                    cur = f.get(F[key])
                    if self._is_blank(cur) and cur != label:
                        upd[F[key]] = label
                cur = f.get(F["answer"])
                if self._is_blank(cur) and cur != label:
                    upd[F["answer"]] = label
            # Resolution has its own clock, so it keeps its own label.
            if not f.get(F["resolved_at"]):
                cur = f.get(F["res_sla"])
                res_label = (self.UNKNOWN if f.get(F["status"]) in S.FINAL
                             else self.AWAITING_RESOLUTION)
                if f.get(F["status"]) == S.NOT_INQUIRY or self._not_member_answer(f, members):
                    res_label = self.NOT_APPLICABLE
                if self._is_blank(cur) and cur != res_label:
                    upd[F["res_sla"]] = res_label

            if upd:
                self.store.update_ticket(t["record_id"], upd)

    # ============================================================ backlog
    BACKLOG_NOTE = "Pre-launch backlog - handled outside the bot"

    def backlog_preview(self, before_ms=None):
        """How many old tickets would be cleared, without touching anything."""
        cutoff = before_ms or now_ms()
        rows = [t for t in self.store.open_tickets()
                if (t["fields"].get(F["created_at"]) or 0) <= cutoff]
        unknown = sum(1 for t in rows if not t["fields"].get(F["first_reply_at"]))
        return rows, unknown

    def close_backlog(self, before_ms=None):
        """Close everything raised before the bot went live.

        These were answered in Teams or Lark by hand, so the bot has no record
        of who replied or when. Rather than invent a responder, unknown ones
        are marked "Not recorded" - the column stops being blank without the
        Base claiming something that was never true.
        """
        with self.lock:
            rows, _ = self.backlog_preview(before_ms)
            # Rows that DO have a reply time get real figures, not placeholders.
            self.sync_response_times(rows)
            now = now_ms()
            closed = 0
            for t in rows:
                f = self.store.get_ticket(t["record_id"])["fields"]
                upd = {F["status"]: S.CLOSED, F["closed_at"]: now,
                       F["close_reason"]: self.BACKLOG_NOTE}
                if not f.get(F["first_reply_at"]):
                    # Genuinely unknown: say so rather than guess at a name.
                    for key in ("first_responder", "response_time", "work_response_time"):
                        if not f.get(F[key]):
                            upd[F[key]] = self.UNKNOWN
                if not f.get(F["resolved_at"]):
                    upd[F["resolved_at"]] = f.get(F["last_agent_reply_at"]) or now
                self.store.update_ticket(t["record_id"], upd)
                self._remove_card(t["record_id"])
                closed += 1
            if closed:
                self.dispatch()
            return closed

    def _auto_close(self, t, now):
        f = t["fields"]
        upd = {F["status"]: S.CLOSED, F["closed_at"]: now,
               F["close_reason"]: "Resolved by agent" if f.get(F["status"]) == S.RESOLVED
               else f"Auto-closed: no reply from requester in {config.AUTO_CLOSE_HOURS}h"}
        if is_approval(f):
            if f.get(F["first_comment_at"]) and not f.get(F["resolved_at"]):
                upd[F["resolved_at"]] = f[F["first_comment_at"]]
        elif not f.get(F["resolved_at"]):
            res_at = f.get(F["last_agent_reply_at"]) or now
            res = self._resolution(f, res_at)
            upd.update({F["resolved_at"]: res_at, F["resolution_min"]: res,
                        F["resolution_time"]: human_duration(res),
                        F["res_sla"]: "Met" if res <= config.RESOLUTION_SLA_MIN else "Breached",
                        F["resolved_by"]: person(f.get(F["assignee_id"]))})
        self.store.update_ticket(t["record_id"], upd)
        self.fill_blanks([self.store.get_ticket(t["record_id"])])
        self._status_note(f, f"🔒 {f.get(F['ticket_no'])} is now closed. For anything else, please raise a new inquiry.")
        self._remove_card(t["record_id"])
        self.dispatch()

    def _split_logs_at_midnight(self, now):
        today = day_start(now)
        for lg in self.store.open_logs():
            lf = lg["fields"]
            start = lf.get(F["log_start"]) or now
            while start < today:
                cut = next_day_start(start)
                self.store.update_log(lg["record_id"], {F["log_end"]: cut, F["log_minutes"]: minutes(start, cut)})
                lg = self.store.create_log({F["log_agent"]: lf.get(F["log_agent"]), F["log_agent_id"]: lf.get(F["log_agent_id"]),
                                            F["log_status"]: lf.get(F["log_status"]), F["log_start"]: cut,
                                            F["log_date"]: cut})
                start = cut

    # ============================================================ shift reminders
    def _shifts_around(self, now):
        """Rostered shifts starting from yesterday to tomorrow (a night shift
        can end the next day). Read again every 15 min, not every minute."""
        cached = getattr(self, "_shift_cache", None)
        if cached and now - cached[0] < 15 * 60000:
            return cached[1]
        rows = []
        try:
            rows = [r["fields"] for r in self.store.roster_between(now - 86400000, now + 86400000)]
        except Exception as e:
            log.warning("could not read the roster for shift reminders: %s", e)
        self._shift_cache = (now, rows)
        return rows

    def shift_reminders(self, now=None):
        """Nudge agents a few minutes before their shift starts (go Online) and
        ends (go Offline), from the Roster. Each reminder is sent once."""
        lead = config.SHIFT_REMINDER_MIN
        if not lead:
            return []
        now = now or now_ms()
        sent = getattr(self, "_shift_sent", None)
        if sent is None:
            sent = self._shift_sent = set()
        agents = self.agents_by_id()
        out = []
        for sh in self._shifts_around(now):
            oid = person_id(sh.get(F["roster_agent"]))
            start, end = sh.get(F["roster_start"]), sh.get(F["roster_end"])
            if not oid or oid not in agents or not start or not end or self.has_left(oid, agents):
                continue
            status = agents[oid]["fields"].get(F["agent_status"]) or AgentStatus.OFFLINE
            name = self.agent_name(oid, agents)
            # Before the start (up to 5 min after, in case the bot was busy).
            if start - lead * 60000 <= now < start + 5 * 60000 and status != AgentStatus.ONLINE:
                key = (oid, start, "start")
                if key not in sent:
                    sent.add(key)
                    self._shift_nudge(oid, name, status,
                                      f"⏰ **Your shift starts at {fmt(start, '%H:%M')}.** "
                                      f"Please press 🟢 Online below so tasks can come to you.")
                    out.append((name, "start"))
            # Before the end, while still Online or on Break.
            if end - lead * 60000 <= now < end + 5 * 60000 and status != AgentStatus.OFFLINE:
                key = (oid, end, "end")
                if key not in sent:
                    sent.add(key)
                    self._shift_nudge(oid, name, status,
                                      f"⏰ **Your shift ends at {fmt(end, '%H:%M')}.** "
                                      f"Remember to press ⚪ Offline when you finish, so no new "
                                      f"task is assigned to you.")
                    out.append((name, "end"))
        if len(sent) > 500:
            sent.clear()
        if out:
            log.info("Shift reminders sent: %s", ", ".join(f"{n} ({k})" for n, k in out))
        return out

    def _shift_nudge(self, oid, name, status, note):
        try:
            tickets = self.store.open_tickets()
            card = cards.status_card(name, status, self.loads(tickets).get(oid, 0),
                                     len(self.queue_of(tickets)), note)
            mid = self.msg.dm_card(oid, card)
            if mid and config.BUZZ_NEW_CARDS and hasattr(self.msg, "buzz"):
                try:
                    self.msg.buzz(mid, oid)
                except Exception as e:
                    log.info("shift reminder buzz failed: %s", e)
        except Exception as e:
            log.warning("shift reminder to %s failed: %s", name, e)

    # ============================================================ attendance
    def compute_attendance(self, day_ms):
        d0, d1 = day_start(day_ms), next_day_start(day_ms)
        now = now_ms()
        agents = self.agents_by_id()
        logs = self.store.logs_between(d0, d1)
        roster = {person_id(r["fields"].get(F["roster_agent"])): r["fields"] for r in self.store.roster_between(d0, d1)}
        tickets = [t for t in self.store.tickets_since(d0) if (t["fields"].get(F["created_at"]) or 0) < d1]
        rows = {}
        for oid in agents:
            if self.has_left(oid, agents, at=d0):
                continue                    # no attendance after the last working day
            mine = [lg["fields"] for lg in logs if lg["fields"].get(F["log_agent_id"]) == oid]
            shift = roster.get(oid)
            if not mine and not shift:
                continue
            online = [(max(l[F["log_start"]], d0), min(l.get(F["log_end"]) or now, d1))
                      for l in mine if l.get(F["log_status"]) == AgentStatus.ONLINE]
            brk = [(max(l[F["log_start"]], d0), min(l.get(F["log_end"]) or now, d1))
                   for l in mine if l.get(F["log_status"]) == AgentStatus.BREAK]
            online = [(a, b) for a, b in online if b > a]
            brk = [(a, b) for a, b in brk if b > a]
            on_min = sum(minutes(a, b) for a, b in online)
            first_on = min((a for a, _ in online), default=None)
            still_open = any(not l.get(F["log_end"]) for l in mine)
            last_off = None if still_open else max((min(l.get(F["log_end"]), d1) for l in mine), default=None)
            fields = {F["att_agent"]: person(oid), F["att_date"]: d0, F["att_week"]: week_label(d0),
                      F["att_first_online"]: first_on, F["att_last_offline"]: last_off,
                      F["att_online_min"]: round(on_min, 1), F["att_online_hours"]: round(on_min, 1),
                      F["att_break_min"]: round(sum(minutes(a, b) for a, b in brk), 1),
                      F["att_tickets"]: sum(1 for t in tickets if t["fields"].get(F["assignee_id"]) == oid)}
            if shift:
                ps, pe = shift.get(F["roster_start"]), shift.get(F["roster_end"])
                fields[F["att_planned_start"]], fields[F["att_planned_end"]] = ps, pe
                in_shift = sum(minutes(max(a, ps), min(b, pe)) for a, b in online if min(b, pe) > max(a, ps))
                shift_min = minutes(ps, pe) or 1
                late = max(0, minutes(ps, first_on)) if first_on else minutes(ps, min(pe, now)) if now > ps else 0
                early = max(0, minutes(last_off, pe)) if (last_off and now >= pe) else 0
                fields[F["att_late_min"]] = late
                fields[F["att_early_min"]] = early
                fields[F["att_adherence"]] = round(in_shift / shift_min * 100, 1)
                if not online and now > ps:
                    check = "Not online"
                elif late > 5:
                    check = "Late"
                elif early > 5:
                    check = "Left early"
                else:
                    check = "On time"
                fields[F["att_on_duty"]] = check
            else:
                fields[F["att_on_duty"]] = "No roster"
            key = f"{oid}|{to_dt(d0).strftime('%Y-%m-%d')}"
            # The time columns are written as "7h 45m" rather than a bare
            # number of minutes, so they read at a glance.
            for col in ATTENDANCE_TIME_COLUMNS:
                if F[col] in fields and fields[F[col]] is not None:
                    fields[F[col]] = hours_minutes(fields[F[col]])
            self.store.upsert_attendance(key, fields)
            rows[oid] = fields
        return rows
