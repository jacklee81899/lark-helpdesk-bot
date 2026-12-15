"""
Configuration for the Trading Support helpdesk bot.

Everything that is specific to your company lives here or in the .env file:
API keys, table IDs, SLA targets, capacity, and the column names in Lark Base.
If your existing "Untitled base" uses different column names, change the
values in FIELDS (left side = name used in code, right side = your column).
"""
import datetime
import json
import os
import re


def _env(name, default=None, cast=str):
    val = os.environ.get(name, default)
    if val is None:
        return None
    return cast(val)


def load_dotenv(path=".env"):
    """Tiny .env loader so the bot needs no third-party packages."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()

# ---------------------------------------------------------------- Lark app
LARK_DOMAIN = _env("LARK_DOMAIN", "https://open.larksuite.com")  # Feishu: https://open.feishu.cn
APP_ID = _env("LARK_APP_ID", "")
APP_SECRET = _env("LARK_APP_SECRET", "")
VERIFICATION_TOKEN = _env("LARK_VERIFICATION_TOKEN", "")

# ---------------------------------------------------------------- Lark Base
BASE_APP_TOKEN = _env("BASE_APP_TOKEN", "")          # the part after /base/ in the Base URL
TABLE_TICKETS = _env("TABLE_TICKETS", "")             # tblxxxx of "Inquiries"
TABLE_AGENTS = _env("TABLE_AGENTS", "")
TABLE_STATUS_LOG = _env("TABLE_STATUS_LOG", "")
TABLE_ROSTER = _env("TABLE_ROSTER", "")
TABLE_ATTENDANCE = _env("TABLE_ATTENDANCE", "")
# Staging table the Lark "Teams - Reply Email Receiver" workflow writes to.
# Blank = the feature is off and nothing is read.
TABLE_TEAMS_REPLIES = _env("TABLE_TEAMS_REPLIES", "")
# Default group for the testinquiry command. Blank = pass a chat id.
TEST_CHAT_ID = _env("TEST_CHAT_ID", "")

# ------------------------------------------------- manager's roster sheet
# The /wiki/<token> part of the shift-schedule link, and the ?sheet=<id> tab.
ROSTER_WIKI_TOKEN = _env("ROSTER_WIKI_TOKEN", "")
ROSTER_SHEET_ID = _env("ROSTER_SHEET_ID", "SHEET01")
# Names on the sheet that are never rostered agents.
# On the TS rota but not rostered agents, so their shifts are not tracked.
ROSTER_EXCLUDE = [n.strip().lower() for n in
                  _env("ROSTER_EXCLUDE", "Grace Ho,Ryan Koh").split(",")
                  if n.strip()]

# ---------------------------------------------------------------- Chats
# Group where agents see queue alerts, reopened tickets and SLA warnings
# The Trading Support EN group. The bot posts here (alerts, weekly report, MC
# notices) but never raises tickets from it - it is our own group, not Sales.
TEAM_CHAT_ID = _env("TEAM_CHAT_ID", "")

# ------------------------------------------------- Broker Back Office groups
# Lark groups from other departments asking Trading Support for assistance.
# These are not Sales inquiries, so they are tagged separately for reporting.
# Matched case-insensitively against the group name, so a rename that keeps
# the broker's name still works.
BROKER_GROUPS = [g.strip().lower() for g in
                 _env("BROKER_GROUPS",
                      "Broker Back Office Broker F,Broker Back Office Broker A,"
                      "Broker Back Office Broker E,Broker Back Office Broker D,"
                      "Broker Back Office Broker C").split(",") if g.strip()]

# Sales often type the team's name instead of @-mentioning the bot. These
# phrases count as addressing us, so those messages are not missed.
# The bot only sees non-mention messages if the app holds the scope to read
# group messages; without it this list has no effect.
ADDRESSED_PHRASES = [p.strip().lower() for p in
                     _env("ADDRESSED_PHRASES",
                          "trading support en,trading support,@trading support en"
                          ).split(",") if p.strip()]


def addressed_to_us(text):
    """Does this message name Trading Support, mention or not?"""
    t = (text or "").lower()
    return any(p in t for p in ADDRESSED_PHRASES)


# Broadcast announcements keep us in the loop without asking us anything:
# a long notice to several departments, with "cc @Trading Support EN" at the
# bottom. Those must not open a ticket.
CC_LINE = re.compile(r"^\s*(cc|fyi|\u6284\u9001)\b[\s:\uff1a@]*", re.IGNORECASE)
ANNOUNCE_MIN_MENTIONS = int(_env("ANNOUNCE_MIN_MENTIONS", "5"))
ANNOUNCE_MIN_CHARS = int(_env("ANNOUNCE_MIN_CHARS", "800"))
MENTION = re.compile(r"@([\w\u4e00-\u9fff]+(?:[ \-][A-Z\u4e00-\u9fff][\w\u4e00-\u9fff]*){0,3})")


def is_announcement(text):
    """A notice we were only copied on, rather than an inquiry for us."""
    t = text or ""
    if not t.strip():
        return False
    # 1. We are named on a cc / fyi line. Strongest signal: being copied in.
    for line in t.splitlines():
        if CC_LINE.match(line) and ("@" in line or addressed_to_us(line)):
            return True
    # 2. A long notice addressed to many different teams at once. Count
    # distinct handles: one team named ten times is still one audience.
    if len(t) >= ANNOUNCE_MIN_CHARS:
        handles = {h.strip().lower() for h in MENTION.findall(t)}
        if len(handles) >= ANNOUNCE_MIN_MENTIONS:
            return True
    return False


# Columns of the Teams reply staging table.
RF = {
    "thread_key": "Thread key",
    "responder": "Responder",
    "reply_at": "Reply at",
    "processed": "Processed",
}

# Teams message links carry the thread root as parentMessageId. Lark stores the
# launcher URL, where the query string is percent-encoded, so the separator is
# "%3D" rather than "=". Both spellings are accepted.
# The reply feed sends its thread id in the email subject, behind a keyword
# the Lark trigger filters on ("[Teams-Reply] 1795669594475"). Only the digits
# matter; an old-style subject naming the channel yields nothing and is skipped.
THREAD_IN_SUBJECT = re.compile(r"(\d{6,})")


def reply_thread_key(subject):
    """The thread id carried in a reply-notification subject, if any."""
    m = THREAD_IN_SUBJECT.search(subject or "")
    return m.group(1) if m else None


# The reply feed also stamps the moment Teams recorded the reply, so the SLA
# is measured against the reply itself rather than against the moment the
# notification email happened to arrive (the feed polls, so those differ by
# minutes). Dashes and colons keep these groups under six digits, so the
# thread id above is still the first long run in the subject.
ISO_IN_SUBJECT = re.compile(
    r"(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?")


def reply_time(subject):
    """Epoch ms of the Teams reply itself, when the subject carries it.

    Teams reports UTC. Returns None for a subject without a stamp, so the
    caller can fall back to the notification's arrival time.
    """
    m = ISO_IN_SUBJECT.search(subject or "")
    if not m:
        return None
    day, hh, mm, ss = m.group(1), m.group(2), m.group(3), m.group(4) or "0"
    try:
        dt = datetime.datetime.strptime(day, "%Y-%m-%d").replace(
            hour=int(hh), minute=int(mm), second=int(ss),
            tzinfo=datetime.timezone.utc)
    except ValueError:
        return None
    return int(dt.timestamp() * 1000)


PARENT_ID = re.compile(r"parentMessageId(?:=|%3D)(\d+)", re.I)


def thread_root(message_link, message_id=None):
    """The id of the thread a Teams message belongs to.

    A mention posted inside an existing thread has its own message id, but the
    replies under it point at the thread root, so the root is what identifies
    the conversation. A message that starts a thread is its own root.
    """
    m = PARENT_ID.search(message_link or "")
    if m and m.group(1) not in ("0", ""):
        return m.group(1)
    return (message_id or "").strip() or None


APPLINK = ("https://applink.feishu.cn" if "feishu" in (LARK_DOMAIN or "")
           else "https://applink.larksuite.com")


def chat_link(chat_id):
    """Deep link that opens the Lark group this inquiry came from."""
    return f"{APPLINK}/client/chat/open?openChatId={chat_id}" if chat_id else None


# The schedule sheet does not always spell a name the same way: November
# has "DanNy Goh", December has "Goh Dan Ny". Map the variants onto the
# name in the Agents table, or those shifts are silently dropped.
ROSTER_ALIASES = {}
for _pair in _env("ROSTER_ALIASES", "Goh Dan Ny=Danny Goh").split(","):
    if "=" in _pair:
        _from, _to = _pair.split("=", 1)
        ROSTER_ALIASES[_from.strip().lower()] = _to.strip().lower()

# How often the shift schedule is re-read, in hours. 0 = only on demand.
ROSTER_SYNC_HOURS = _env("ROSTER_SYNC_HOURS", "1", int)


# One person tagging us five times in a row is one inquiry, not five.
# A new message from the same requester in the same group within this many
# minutes of their last one is folded into that ticket as a follow-up.
DEDUPE_MINUTES = _env("DEDUPE_MINUTES", "30", int)


# ------------------------------------------------- auto-ticket groups
# In these groups every message from outside the team is an inquiry, tagged
# or not. Matched against the group name ignoring case, spaces and dashes,
# so "B-Broker D Global Trading Support" and "B-Broker D Global-Trading Support"
# are the same group.
AUTO_TICKET_GROUPS = [g.strip() for g in _env(
    "AUTO_TICKET_GROUPS",
    "B-Broker A Global-Trading Support,B-Broker D Global Trading Support,"
    "B-Broker C Global-Trading Support,B-Broker B Global-Trading Support").split(",") if g.strip()]
AUTO_TICKET_INQUIRY_TYPE = _env("AUTO_TICKET_INQUIRY_TYPE", "Broker Back Office")


def _squash(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def is_auto_ticket_group(group_name):
    g = _squash(group_name)
    return bool(g) and any(_squash(a) == g for a in AUTO_TICKET_GROUPS)


# Trading Support people who are not agents. Their messages in an
# auto-ticket group are never inquiries.
TEAM_MEMBER_NAMES = [n.strip().lower() for n in _env(
    "TEAM_MEMBER_NAMES", "Grace Ho,Sam Teo,Ryan Koh").split(",") if n.strip()]

# A bare thank-you or "ok" in an auto-ticket group is not a new inquiry.
_ACK_WORD = (r"(ok(ay)?|okk+|noted|well|thanks?|thank\s+you|thx|tq|ty|tks|a\s+lot|so\s+much|"
             r"got\s+it|received|sure|alright|\u597d\u7684|\u6536\u5230|\u8c22\u8c22|\u597d|\u55ef)")
ACK_ONLY = re.compile(r"^\s*" + _ACK_WORD + r"([\s,]+" + _ACK_WORD + r")*"
                      r"[\s!.,~\U0001F300-\U0001FAFF\u2600-\u27BF]*$", re.IGNORECASE)


def is_ack_only(text):
    t = (text or "").strip()
    return not t or bool(ACK_ONLY.match(t)) or t in ("[sticker]",)


# ------------------------------------------------- people who have left
# Name=last working day (YYYY-MM-DD). Kept in the Agents table so their old
# tickets still show their name, but never assigned, reminded, rostered or
# given attendance rows after that day.
RESIGNED = {}
for _pair in _env("RESIGNED", "Chris Wong=2026-12-02").split(","):
    if "=" in _pair:
        _n, _d = _pair.split("=", 1)
        RESIGNED[_n.strip().lower()] = _d.strip()
    elif _pair.strip():
        RESIGNED[_pair.strip().lower()] = ""


def resigned_since_ms(name):
    """Epoch ms of the first day this person no longer works, or None."""
    n = (name or "").strip().lower()
    if n not in RESIGNED:
        return None
    day = RESIGNED[n]
    try:
        d = datetime.datetime.strptime(day, "%Y-%m-%d") + datetime.timedelta(days=1)
    except ValueError:
        return 0
    from zoneinfo import ZoneInfo
    return int(d.replace(tzinfo=ZoneInfo(TIMEZONE)).timestamp() * 1000)


# Spelled exactly as the Inquiry type options in the Base.
SALES_GROUP = "Sales Group"
BROKER_BACK_OFFICE = "Broker Back Office"
INQUIRY_TYPES = [SALES_GROUP, BROKER_BACK_OFFICE]


def inquiry_type(group_name):
    """Which side of the house an inquiry came from.

    Any group whose name carries "broker back office" counts, so a new
    broker or a renamed group is picked up without a code change.
    """
    g = (group_name or "").strip().lower()
    if is_auto_ticket_group(group_name):
        return AUTO_TICKET_INQUIRY_TYPE
    if "broker back office" in g:
        return BROKER_BACK_OFFICE
    return BROKER_BACK_OFFICE if any(b in g for b in BROKER_GROUPS) else SALES_GROUP


# Chats the bot answers in but never opens a ticket from.
NO_TICKET_CHAT_IDS = {c.strip() for c in
                      _env("NO_TICKET_CHAT_IDS", TEAM_CHAT_ID).split(",") if c.strip()}

# Blank = alerts off. Put TEAM_CHAT_ID in .env when you are ready to launch.
AGENT_ALERT_CHAT_ID = _env("AGENT_ALERT_CHAT_ID", "")

# Each kind of automatic nag, switchable on its own. All off by default:
# the bot should be quiet until someone asks it to speak.
FRT_ALERTS = _env("FRT_ALERTS", "false").lower() in ("1", "true", "yes")
RESOLUTION_ALERTS = _env("RESOLUTION_ALERTS", "false").lower() in ("1", "true", "yes")
QUEUE_ALERTS = _env("QUEUE_ALERTS", "false").lower() in ("1", "true", "yes")

# ---------------------------------------------------------------- Teams
INGEST_API_KEY = _env("INGEST_API_KEY", "")           # shared secret for Power Automate
TEAMS_REPLY_WEBHOOK = _env("TEAMS_REPLY_WEBHOOK", "")  # fallback for every channel


def _load_webhooks(path="teams_webhooks.json"):
    """One Teams webhook only posts to one channel, so replies are routed by
    channel name. Keys are matched against the ticket's Channel / Group."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        return {str(k): str(v) for k, v in data.items() if v}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"! teams_webhooks.json could not be read: {e}")
        return {}


TEAMS_WEBHOOKS = _load_webhooks()


def teams_webhook_for(group_name):
    """Pick the webhook whose key appears in this ticket's channel name."""
    group = (group_name or "").lower()
    best = ""
    for key, url in TEAMS_WEBHOOKS.items():
        if key == "default":
            continue
        if key.lower() in group and len(key) > len(best):
            best, chosen = key, url
    if best:
        return chosen
    return TEAMS_WEBHOOKS.get("default") or TEAMS_REPLY_WEBHOOK

# ---------------------------------------------------------------- Rules
TIMEZONE = _env("TIMEZONE", "Asia/Kuala_Lumpur")
# Trading Support people who answer but are not in the assignment rota.
# When they mention the bot it is a follow-up, not a new inquiry, and when they
# write in a ticket thread it counts as a support reply, not a requester message.
# View-only users (the lead, Grace): they can use the bot's commands and see
# everything, but are never assigned tasks and nothing they send creates one.
# By name (SUPPORT_STAFF) and, where Lark does not give the bot their name,
# by open_id here.
VIEWER_IDS = {i.strip() for i in _env("VIEWER_IDS", "").split(",") if i.strip()}
SUPPORT_STAFF = [n.strip() for n in
                 _env("SUPPORT_STAFF", "Grace Ho,Sam Teo").split(",") if n.strip()]
MAX_TICKETS_PER_AGENT = _env("MAX_TICKETS_PER_AGENT", "3", int)
# Working hours. SLA clocks only run inside these, so an inquiry that arrives
# on Saturday is not counted as late when it is answered on Monday.
WORK_START_HOUR = _env("WORK_START_HOUR", "10", int)     # 10:00
WORK_END_HOUR = _env("WORK_END_HOUR", "24", int)         # midnight
WORK_DAYS = {int(d) for d in _env("WORK_DAYS", "0,1,2,3,4").split(",") if d.strip()}
FRT_SLA_MIN = _env("FRT_SLA_MIN", "30", int)              # first response target
RESOLUTION_SLA_MIN = _env("RESOLUTION_SLA_MIN", "120", int)  # resolution target
FRT_WARN_MIN = _env("FRT_WARN_MIN", "25", int)            # warn agents before breach
# A staged Teams reply older than this that still matches no ticket is given
# up on, so the older notification flows - whose subjects carry a channel name
# instead of a thread id - stop being rescanned every tick forever.
REPLY_STALE_HOURS = _env("REPLY_STALE_HOURS", "2", int)
# A second tag in the same Teams thread this soon after the last counted one
# is the same request chased again, not a new inquiry: it is closed as
# "Not an inquiry" and points at the ticket it repeats. 0 turns this off.
REPEAT_TAG_MIN = _env("REPEAT_TAG_MIN", "30", int)
# A ticket set to Resolved or Closed by hand in the Base gets its resolve
# time stamped when the bot sees the change. Only tickets created from this
# moment (30 Nov 2026 00:00 MYT): older ones were closed by hand long before,
# so "now" would be wrong for them and they are filled in by hand instead.
RESOLVE_STAMP_SINCE = _env("RESOLVE_STAMP_SINCE", "1795968000000", int)
RESOLUTION_WARN_MIN = _env("RESOLUTION_WARN_MIN", "105", int)
AUTO_CLOSE_HOURS = _env("AUTO_CLOSE_HOURS", "24", int)
# Buzz the agent (sound + pop-up, even if the bot chat is muted) for new
# and reopened task cards. Needs the im:message.urgent permission.
BUZZ_NEW_CARDS = _env("BUZZ_NEW_CARDS", "1") not in ("0", "false", "False", "")
# True  = a ticket keeps using one of the agent's 3 slots until Resolved/Closed
# False = a slot frees up as soon as the agent has answered (waiting for Sales)
ANSWERED_COUNTS_AS_ACTIVE = _env("ANSWERED_COUNTS_AS_ACTIVE", "true").lower() == "true"
# When an agent goes Offline, unanswered tickets go back to the queue
RELEASE_UNANSWERED_ON_OFFLINE = _env("RELEASE_UNANSWERED_ON_OFFLINE", "true").lower() == "true"
# Short status notes in the Sales thread ("received", "now handled by",
# "on hold", "worked on again", "closed"). Off: Sales only see the replies
# and the Resolved note.
THREAD_STATUS_NOTES = _env("THREAD_STATUS_NOTES", "false").lower() == "true"
# Remind each agent this many minutes before their rostered shift starts
# (if not Online yet) and before it ends (if still Online / on Break). 0 = off.
SHIFT_REMINDER_MIN = _env("SHIFT_REMINDER_MIN", "10", int)
TICK_SECONDS = _env("TICK_SECONDS", "60", int)
# How Lark reaches the bot.
#   ws   = persistent connection: the bot dials out, no public URL needed (default)
#   http = webhook: Lark posts to your HTTPS address, which must be reachable
CONNECTION_MODE = _env("CONNECTION_MODE", "ws").strip().lower()
# Weekly report: sent to these chats and/or users every Monday from REPORT_HOUR (local time).
REPORT_CHAT_IDS = [x.strip() for x in _env("REPORT_CHAT_IDS", "").split(",") if x.strip()]
REPORT_USER_OPEN_IDS = [x.strip() for x in _env("REPORT_USER_OPEN_IDS", "").split(",") if x.strip()]
REPORT_HOUR = _env("REPORT_HOUR", "16", int)
# 0 = Monday … 4 = Friday
REPORT_WEEKDAY = _env("REPORT_WEEKDAY", "4", int)
PORT = _env("PORT", "8080", int)

# ---------------------------------------------------------------- Lark Approval
# Approvals from these forms become tickets in the same Inquiries table, with
# the same card, queue, working hours and On Hold rule as any other inquiry.
# Left: words looked for in the approval's form name. Right: Approval Type.
APPROVAL_SOURCE = "Lark Approval"
APPROVAL_FORMS = [
    ("showcase account", "Showcase Account"),
    ("live test account", "MT Live Test Account"),
    ("swap-free", "VIP Swap-Free"),
    ("swap free", "VIP Swap-Free"),
    ("blackarrow", "BlackArrow License"),
    ("black arrow", "BlackArrow License"),
]
APPROVAL_TYPES = ["Showcase Account", "MT Live Test Account", "VIP Swap-Free",
                  "BlackArrow License"]
# Category written on approval tickets. BlackArrow goes into the existing BA.
APPROVAL_CATEGORY = {"BlackArrow License": "BA"}
APPROVAL_INQUIRY_TYPE = _env("APPROVAL_INQUIRY_TYPE", "Broker Back Office")
APPROVAL_NOTICES = ["Awaiting attention", "CC'd"]
APPROVAL_STATUSES = ["Pending", "Approved", "Rejected", "Withdrawn"]
# Off: the bot never reads Approval. On: it checks every agent's approval
# to-do and CC lists each minute.
APPROVALS = _env("APPROVALS", "true").lower() in ("1", "true", "yes")
# Only approvals that reached the team at or after this moment (epoch ms)
# become tickets, so switching the feature on does not flood the queue with
# the old to-do list. 0 = from the moment the bot starts.
APPROVAL_SINCE = _env("APPROVAL_SINCE", "0", int)
# Whose approval lists are read. Blank = everyone in the Agents table.
APPROVAL_WATCH_IDS = [i.strip() for i in _env("APPROVAL_WATCH_IDS", "").split(",") if i.strip()]


def approval_type(form_name):
    """Which of the four approval forms this is, or None for any other form."""
    n = (form_name or "").lower()
    for words, kind in APPROVAL_FORMS:
        if words in n:
            return kind
    return None


# ---------------------------------------------------------------- Credit
# Shown at the foot of every bot card and the weekly report. Blank = hidden.
CREDIT_LINE = _env("CREDIT_LINE", "Created by Jack Lee")

# ---------------------------------------------------------------- Statuses
class S:
    PENDING = "Pending"        # in queue, nobody assigned
    ASSIGNED = "Assigned"      # assigned, no agent answer yet
    ANSWERED = "Answered"      # agent replied, waiting for Sales
    REOPENED = "Reopened"      # Sales came back after an answer
    ON_HOLD = "On Hold"        # internal check: still theirs, frees a slot, clocks keep running
    PENDING_OTHER = "Pending other team"   # waiting on another team: clocks stop
    RESOLVED = "Resolved"      # agent clicked Resolve (Sales can still reopen within 24h)
    CLOSED = "Closed"          # locked, cannot reopen
    NOT_INQUIRY = "Not an inquiry"   # our own CC / follow-up, never a question

    OPEN = (PENDING, ASSIGNED, ANSWERED, REOPENED, ON_HOLD, PENDING_OTHER, RESOLVED)
    PARKED = (ON_HOLD, PENDING_OTHER)
    # Both are finished and locked; they differ only in why.
    FINAL = (CLOSED, NOT_INQUIRY)
    ALL = OPEN + FINAL


class AgentStatus:
    ONLINE = "Online"
    BREAK = "Break"
    OFFLINE = "Offline"
    ALL = (ONLINE, BREAK, OFFLINE)


# Names must match the Category options in the Base exactly (case included),
# or Lark adds a second, differently spelled option.
CATEGORIES = ["Negative Balance", "Slippage", "Order Failed", "Maintenance",
              "password", "transfer wallet", "swap", "bonus",
              "PAMM", "BA", "IB", "MT5",
              "Showcase Account", "MT Live Test Account", "VIP Swap-Free",
              "Risk", "Other Trading Inquiry"]

# ---------------------------------------------------------------- Column names
FIELDS = {
    # ---------------- Inquiries table (names match the real Base columns)
    "text": "Text",                          # primary column
    "ticket_no": "Ticket No.",               # Auto number, read only
    "status": "Ticket Status",
    "category": "Category",                  # writable; their formula lives in "Detected category"
    "detected_category": "Detected category",  # Formula, read only
    "all_categories": "Matched Categories",
    "question": "inquiry context",
    "follow_ups": "Follow-up Messages",   # what the requester said after the answer
    "answer": "Answer",                   # what the agents replied
    "source": "source",
    "requester": "Requester User",           # Person
    "requester_name": "Requester",           # Text
    "requester_id": "Requester Open ID",
    "group_name": "Channel / Group",
    "inquiry_type": "Inquiry type",
    "chat_id": "Chat ID",
    "message_id": "Message ID",
    "thread_key": "Thread key",
    "chat_link": "original message link",
    "assignee": "Assignee",                  # Person
    "assignee_id": "Assignee Open ID",
    "created_at": "First mention at",
    "assigned_at": "Assigned At",
    "queue_min": "Queue Minutes",
    "first_reply_at": "First support reply at",
    "first_responder": "First support responder",   # Text: the agent's name
    "first_reply_min": "First reply minutes",       # Formula, read only
    "frt_sla": "SLA 30 min",
    "response_time": "Response time",      # the minutes, written so people can read them
    "work_response_time": "Response time (working hours)",
    "frt_sla_work": "First reply SLA",     # the bot's own, weekend-aware                        # Formula, read only
    "last_agent_reply_at": "Last Agent Reply At",
    "last_requester_reply_at": "Last Requester Reply At",
    "agent_reply_count": "Agent Replies",
    "resolved_at": "Resolved At",
    "resolved_by": "Resolved By",            # Person
    "resolution_min": "Resolution Minutes",
    "resolution_time": "Resolution time",          # the same, as "2h 15m"
    "hold_started_at": "On hold since",            # set by Pending other team, cleared on Pick back up
    "hold_remark": "Hold remark",                  # the agent's note when parking a ticket
    "hold_min": "On hold minutes",                 # working minutes spent on hold, in total
    "res_sla": "Resolution SLA",
    "closed_at": "Closed At",
    "close_reason": "Close Reason",
    "reopen_count": "Reopen Count",
    "card_msg_id": "Agent Card Message ID",
    # Lark Approval tickets
    "approval_type": "Approval Type",
    "ba_request_type": "BA Request Type",       # Reactivation / Deactivation
    "approval_notice": "Approval Notice",       # Awaiting attention / CC'd
    "approval_code": "Approval Instance Code",
    "approval_status": "Approval Status",
    "approval_link": "Approval Link",
    "card_opened_at": "Card Opened At",         # first "Open in Approval" press
    "first_comment_at": "First Comment At",     # resolution time stops here
    "approval_comment_ids": "Approval Comment IDs",   # comments already recorded
    "frt_alerted": "FRT Alert Sent",
    "res_alerted": "Resolution Alert Sent",

    # ---------------- Agents table
    "agent": "Agent",                        # Person
    "agent_name": "Name",
    "agent_status": "Status",
    "status_since": "Status Since",
    "last_assigned_at": "Last Assigned At",
    "team": "Team",

    # ---------------- Status Log table
    "log_agent": "Agent",
    "log_agent_id": "Agent Open ID",
    "log_status": "Status",
    "log_start": "Start",
    "log_end": "End",
    "log_minutes": "Minutes",
    "log_date": "Date",

    # ---------------- Roster table
    "roster_agent": "Agent",
    "roster_date": "Shift Date",
    "roster_start": "Planned Start",
    "roster_end": "Planned End",
    "roster_code": "Shift Code",             # AL / MC / PH / OFF / REST / RL / UPL
    "roster_key": "Key",                     # name + date, so a re-read updates

    # ---------------- Attendance table
    "att_key": "Key",
    "att_agent": "Agent",
    "att_date": "Date",
    "att_planned_start": "Planned Start",
    "att_planned_end": "Planned End",
    "att_first_online": "First Online",
    "att_last_offline": "Last Offline",
    "att_online_min": "Online Minutes",
    "att_online_hours": "Online Hours",
    "att_break_min": "Break Minutes",
    "att_late_min": "Late Minutes",
    "att_early_min": "Left Early Minutes",
    "att_adherence": "Adherence %",
    "att_tickets": "Tickets Handled",
    "att_on_duty": "On Duty Check",
    "att_week": "Week",                      # e.g. "2026-W49 (30 Nov - 6 Dec)"
}

# Columns the Base calculates itself (formula / auto number). The bot reads
# these but must never send them in a write, or Lark rejects the whole record.
READ_ONLY_FIELDS = {
    "Ticket No.", "Detected category", "First reply minutes", "SLA 30 min",
    "Include in report", "Reporting month", "Reporting week", "Open Tickets",
}

F = FIELDS
