"""
Lark Approval requests as helpdesk tickets.

Showcase Account, MT Live Test Account, VIP Swap-Free and BlackArrow License
approvals that reach the team (to do, or CC'd) become rows in the same
Inquiries table, with the same ticket card, queue, working hours and On Hold
rule as any other inquiry. Only three things differ:

* First response   = the first press of "Open in Approval" on the card.
* Resolution time  = up to the first comment an agent leaves on the approval
                     (typed in the card, or straight in the Approval app).
* Resolve          = closes the card only. It never sets the resolution time.

Lark is read once a minute from the bot's background pass. Nothing here
approves or rejects anything.
"""
import json
import logging
import time

from . import config
from .config import F, S
from .lark import LarkError
from .store import person
from .timeutil import business_minutes, fmt, human_duration, minutes, now_ms

log = logging.getLogger("helpdesk.approvals")

TODO, DONE, CC_UNREAD, CC_READ = "1", "2", "17", "18"
TOPICS = (TODO, CC_UNREAD, CC_READ, DONE)

STATUS = {"PENDING": "Pending", "APPROVED": "Approved", "REJECTED": "Rejected",
          "CANCELED": "Withdrawn", "DELETED": "Withdrawn", "RECALL": "Withdrawn"}


def is_approval(f):
    return (f.get(F["source"]) or "") == config.APPROVAL_SOURCE


def _ms(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def instance_code(task):
    """The approval's instance code in a to-do / CC list entry."""
    for key in ("instance_code", "process_code", "process_id", "process_external_id"):
        if task.get(key):
            return str(task[key])
    return None


def task_link(task):
    urls = task.get("urls") or {}
    return urls.get("pc") or urls.get("helpdesk") or urls.get("mobile") or task.get("url")


def form_name(task_or_instance):
    for key in ("definition_name", "approval_name", "title"):
        if task_or_instance.get(key):
            return str(task_or_instance[key])
    return ""


def _value(v):
    """One form widget's value as readable text."""
    if v is None or v == "" or v == []:
        return ""
    if isinstance(v, list):
        return ", ".join(x for x in (_value(i) for i in v) if x)
    if isinstance(v, dict):
        for key in ("text", "name", "value", "label"):
            if v.get(key):
                return _value(v[key])
        return ""
    s = str(v).strip()
    # Dates come as 2026-12-01T00:00:00+08:00: the day is what matters.
    if len(s) >= 19 and s[4] == "-" and s[10] == "T" and s.endswith(("+08:00", "Z")) \
            and s[11:19] == "00:00:00":
        return s[:10]
    return s


def form_rows(instance):
    """[(label, value)] from the approval form, empty answers left out."""
    raw = instance.get("form") or "[]"
    try:
        widgets = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    rows = []
    for w in widgets or []:
        if not isinstance(w, dict):
            continue
        label, val = (w.get("name") or "").strip(), _value(w.get("value"))
        if label and val:
            rows.append((label, val))
    return rows


def ba_request_type(rows):
    for label, val in rows:
        if "type" in label.lower():
            v = val.lower()
            if "deactivat" in v:
                return "Deactivation"
            if "reactivat" in v:
                return "Reactivation"
    return None


def comment_text(c):
    raw = c.get("comment") or c.get("content") or ""
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            return (json.loads(raw).get("text") or "").strip()
        except ValueError:
            pass
    return str(raw).strip()


class ApprovalSync:
    """Reads the team's approval lists into tickets and keeps them current."""

    def __init__(self, engine, client):
        self.e = engine
        self.c = client
        self.started = now_ms()
        self._known = None          # instance code -> record id
        self._ignored = set()       # codes looked at and not wanted
        self._names = {}
        self._quiet_until = 0

    # ------------------------------------------------------------ helpers
    @property
    def store(self):
        return self.e.store

    def since(self):
        return config.APPROVAL_SINCE or self.started

    def watch_ids(self):
        agents = self.e.agents_by_id()
        return list(config.APPROVAL_WATCH_IDS) or [o for o in agents if not self.e.has_left(o, agents)]

    def name_of(self, open_id):
        if not open_id:
            return ""
        if self.e.is_agent(open_id):
            return self.e.agent_name(open_id)
        if open_id not in self._names:
            try:
                self._names[open_id] = self.c.user_name(open_id) or ""
            except Exception:
                self._names[open_id] = ""
        return self._names[open_id] or open_id

    def known(self):
        if self._known is None:
            self._known = {}
            for t in self.store.all_tickets():
                f = t["fields"]
                if is_approval(f) and f.get(F["approval_code"]):
                    self._known[f[F["approval_code"]]] = t["record_id"]
        return self._known

    def _denied(self, e):
        """Lark refused for lack of permission: say so once an hour, not
        every minute, and try again later."""
        if "99991672" in str(e) or "Access denied" in str(e):
            if time.time() >= self._quiet_until:
                log.warning("Approval tickets are waiting for permission: add approval:approval:readonly "
                            "and approval:task:list_by_user to the Lark app and publish it. (%s)",
                            str(e)[:160])
                self._quiet_until = time.time() + 3600
            return True
        return False

    # ------------------------------------------------------------ the minute pass
    def poll(self):
        if not config.APPROVALS or time.time() < self._quiet_until:
            return
        try:
            found = self.discover()
        except LarkError as e:
            if not self._denied(e):
                log.warning("could not read the approval lists: %s", e)
            return
        for code, (task, kind) in found.items():
            try:
                self.create(code, task, kind)
            except Exception:
                log.exception("approval %s could not be turned into a ticket", code)
        self.refresh_open()

    def discover(self):
        """New approvals from the four forms in any watched person's lists."""
        found = {}
        known = self.known()
        for oid in self.watch_ids():
            for topic in TOPICS:
                for task in self.c.approval_tasks(oid, topic):
                    code = instance_code(task)
                    if not code or code in known or code in self._ignored or code in found:
                        continue
                    kind = config.approval_type(form_name(task))
                    if not kind:
                        self._ignored.add(code)
                        continue
                    found[code] = (task, kind)
        return found

    def arrival(self, instance, watch):
        """When the approval first reached the team: their own approval step,
        or the CC to them. The SLA clock starts here, not at submission,
        because earlier steps (a manager's approval) are not ours to time."""
        times = []
        for tk in instance.get("task_list") or []:
            if tk.get("open_id") in watch and _ms(tk.get("start_time")):
                times.append(_ms(tk["start_time"]))
        for ev in instance.get("timeline") or []:
            cc = {u.get("open_id") for u in ev.get("cc_user_list") or []}
            cc |= set(ev.get("open_id_list") or [])
            if (ev.get("type") or "").upper() == "CC" and cc & watch and _ms(ev.get("create_time")):
                times.append(_ms(ev["create_time"]))
        return min(times) if times else _ms(instance.get("start_time")) or now_ms()

    def create(self, code, task, kind):
        inst = self.c.approval_instance(code)
        watch = set(self.watch_ids())
        arrived = self.arrival(inst, watch)
        if arrived < self.since():
            self._ignored.add(code)      # from before go-live: not a ticket
            return None
        mine = any(tk.get("open_id") in watch for tk in inst.get("task_list") or [])
        notice = "Awaiting attention" if mine else "CC'd"
        requester = inst.get("open_id") or ""
        who = self.name_of(requester)
        name = form_name(inst) or form_name(task)
        rows = form_rows(inst)
        verb = "is awaiting your attention" if mine else "was CC'd to the team"
        question = "\n".join([f"📝 {name} — {verb}",
                              f"Requester: {who}"] +
                             [f"{label}: {val}" for label, val in rows])
        fields = {
            F["status"]: S.PENDING,
            F["category"]: config.APPROVAL_CATEGORY.get(kind, kind),
            F["all_categories"]: kind,
            F["text"]: f'"{name}" submitted by {who}'[:500],
            F["question"]: question,
            F["source"]: config.APPROVAL_SOURCE,
            F["requester"]: person(requester),
            F["requester_id"]: requester,
            F["requester_name"]: who,
            F["group_name"]: config.APPROVAL_SOURCE,
            F["inquiry_type"]: config.APPROVAL_INQUIRY_TYPE,
            F["created_at"]: arrived,
            F["reopen_count"]: 0,
            F["agent_reply_count"]: 0,
            F["approval_type"]: kind,
            F["ba_request_type"]: ba_request_type(rows) if kind == "BlackArrow License" else None,
            F["approval_notice"]: notice,
            F["approval_code"]: code,
            F["approval_status"]: STATUS.get((inst.get("status") or "").upper(), "Pending"),
            F["approval_link"]: task_link(task),
        }
        with self.e.lock:
            if code in self.known():
                return None
            rec = self.store.create_ticket(fields)
            self.known()[code] = rec["record_id"]
            log.info("Approval %s (%s, %s) from %s -> ticket %s", code, kind, notice, who,
                     rec["fields"].get(F["ticket_no"]) or rec["record_id"])
            self.e.dispatch(announce_ids={rec["record_id"]})
        # Comments already on it (made before the bot saw it) count too.
        self.sync(self.store.get_ticket(rec["record_id"]), inst)
        return rec

    def refresh_open(self):
        for t in self.store.open_tickets():
            f = t["fields"]
            if not is_approval(f) or not f.get(F["approval_code"]):
                continue
            try:
                inst = self.c.approval_instance(f[F["approval_code"]])
            except LarkError as e:
                if self._denied(e):
                    return
                log.warning("approval %s could not be read: %s", f.get(F["approval_code"]), e)
                continue
            try:
                self.sync(t, inst)
            except Exception:
                log.exception("approval ticket %s could not be updated", f.get(F["ticket_no"]))

    # ------------------------------------------------------------ one ticket
    def sync(self, t, inst):
        """Bring one ticket in line with its approval: status, new comments,
        and a withdrawn request closing the ticket."""
        with self.e.lock:
            t = self.store.get_ticket(t["record_id"])
            f = t["fields"]
            rid = t["record_id"]
            changed = False
            st = STATUS.get((inst.get("status") or "").upper())
            if st and f.get(F["approval_status"]) != st:
                self.store.update_ticket(rid, {F["approval_status"]: st})
                changed = True
            seen = {x for x in (f.get(F["approval_comment_ids"]) or "").split(",") if x}
            comments = sorted(inst.get("comment_list") or [],
                              key=lambda c: _ms(c.get("create_time")) or 0)
            for c in comments:
                cid = str(c.get("id") or c.get("comment_id") or "")
                if not cid or cid in seen:
                    continue
                text = comment_text(c)
                when = _ms(c.get("create_time")) or now_ms()
                author = c.get("open_id") or ""
                if self.e.is_agent(author):
                    self.record_comment(rid, author, text, when, cid)
                else:
                    self._follow_up(rid, self.name_of(author), text, when, cid)
                seen.add(cid)
                changed = True
            f = self.store.get_ticket(rid)["fields"]
            if st == "Withdrawn" and f.get(F["status"]) not in S.FINAL:
                self.store.update_ticket(rid, {
                    F["status"]: S.CLOSED, F["closed_at"]: now_ms(),
                    F["close_reason"]: "Approval withdrawn by the requester"})
                self.e._remove_card(rid)
                self.e.dispatch()
                log.info("%s closed: approval withdrawn", f.get(F["ticket_no"]))
                return
            if changed:
                self.e._refresh_card(rid)

    def _add_seen(self, f, cid):
        ids = [x for x in (f.get(F["approval_comment_ids"]) or "").split(",") if x]
        if cid and cid not in ids:
            ids.append(cid)
        return ",".join(ids)[-4000:]

    def _follow_up(self, rid, name, text, when, cid):
        """A comment from the requester or anyone outside the team: shown on
        the card, but it neither answers nor reopens the ticket."""
        f = self.store.get_ticket(rid)["fields"]
        line = f"[{fmt(when)}] {name}: {text}"
        have = f.get(F["follow_ups"]) or ""
        self.store.update_ticket(rid, {
            F["follow_ups"]: (have + "\n" + line).strip()[-8000:],
            F["approval_comment_ids"]: self._add_seen(f, cid)})

    def first_response(self, f, when, name):
        """The response-time columns, as an agent reply writes them."""
        created = f.get(F["created_at"]) or when
        frt = minutes(created, when)
        work = max(0.0, business_minutes(created, when) - self.e._held(f, when))
        return {F["first_reply_at"]: when, F["first_responder"]: name,
                F["first_reply_min"]: frt,
                F["frt_sla"]: "Met" if frt <= config.FRT_SLA_MIN else "Breached",
                F["response_time"]: human_duration(frt),
                F["work_response_time"]: human_duration(work),
                F["frt_sla_work"]: "Met" if work <= config.FRT_SLA_MIN else "Breached"}

    def resolution(self, f, when):
        res = self.e._resolution(f, when)
        return {F["first_comment_at"]: when, F["resolution_min"]: res,
                F["resolution_time"]: human_duration(res),
                F["res_sla"]: "Met" if res <= config.RESOLUTION_SLA_MIN else "Breached"}

    def record_comment(self, rid, agent_id, text, when, cid=None):
        """An agent commented on the approval. The first one stops the
        resolution clock; every one is kept in Answer for the record."""
        with self.e.lock:
            t = self.store.get_ticket(rid)
            f = t["fields"]
            agents = self.e.agents_by_id()
            name = self.e.agent_name(agent_id, agents)
            if (f.get(F["status"]) == S.PENDING or not f.get(F["assignee_id"])) \
                    and agent_id in agents:
                self.e._assign(t, agent_id, agents, by_reply=True)
                f = self.store.get_ticket(rid)["fields"]
            line = f"[{fmt(when)}] {name}: {text}"
            prev = f.get(F["answer"]) or ""
            if self.e._is_blank(prev):
                prev = ""
            upd = {F["answer"]: (prev + "\n" + line).strip()[-8000:],
                   F["last_agent_reply_at"]: max(when, f.get(F["last_agent_reply_at"]) or 0),
                   F["agent_reply_count"]: (_ms(f.get(F["agent_reply_count"])) or 0) + 1,
                   F["approval_comment_ids"]: self._add_seen(f, cid)}
            if not f.get(F["first_reply_at"]):
                # Commented straight in Approval without opening the card:
                # the comment is the first response as well.
                upd.update(self.first_response(f, when, name))
            if not f.get(F["first_comment_at"]):
                upd.update(self.resolution(f, when))
                if f.get(F["status"]) in (S.RESOLVED, S.CLOSED):
                    upd[F["resolved_at"]] = when
            if f.get(F["status"]) not in (S.RESOLVED,) + S.PARKED + S.FINAL:
                upd[F["status"]] = S.ANSWERED
            self.store.update_ticket(rid, upd)
            log.info("%s: comment by %s at %s%s", f.get(F["ticket_no"]), name, fmt(when),
                     " - resolution time recorded" if F["first_comment_at"] in upd else "")
            self.e._refresh_card(rid)
            self.e.dispatch()

    # ------------------------------------------------------------ card buttons
    def opened(self, rid, agent_id):
        """'Open in Approval' pressed: the first press is the first response."""
        with self.e.lock:
            t = self.store.get_ticket(rid)
            f = t["fields"]
            agents = self.e.agents_by_id()
            if agent_id not in agents or f.get(F["status"]) in S.FINAL:
                return
            if f.get(F["status"]) == S.PENDING or not f.get(F["assignee_id"]):
                self.e._assign(t, agent_id, agents, by_reply=True)
                f = self.store.get_ticket(rid)["fields"]
            now = now_ms()
            upd = {}
            if not f.get(F["card_opened_at"]):
                upd[F["card_opened_at"]] = now
            if not f.get(F["first_reply_at"]):
                upd.update(self.first_response(f, now, self.e.agent_name(agent_id, agents)))
            if upd:
                self.store.update_ticket(rid, upd)
                log.info("%s opened in Approval by %s", f.get(F["ticket_no"]),
                         self.e.agent_name(agent_id, agents))
                self.e._refresh_card(rid)

    def reply(self, t, agent_id, text):
        """A reply typed in the card goes onto the approval as a comment.
        Returns a message for the agent if it could not be posted."""
        f = self.store.get_ticket(t["record_id"])["fields"]
        code = f.get(F["approval_code"])
        try:
            cid = self.c.approval_comment(code, agent_id, text)
        except Exception as e:
            log.warning("comment on approval %s failed: %s", code, e)
            return (f"⚠️ {f.get(F['ticket_no'])}: your comment was NOT posted on the approval "
                    f"({e}). Please open the approval and comment there; the bot will pick it up.")
        self.record_comment(t["record_id"], agent_id, text, now_ms(), str(cid or ""))
        return None

    def resolve_note(self, f):
        if f.get(F["first_comment_at"]):
            return None
        return (f"⚠️ {f.get(F['ticket_no'])} is resolved, but nobody has commented on the "
                f"approval yet, so its resolution time is still empty. It is filled in "
                f"when you comment on the approval.")
