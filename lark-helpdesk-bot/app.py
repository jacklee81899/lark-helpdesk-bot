"""
Trading Support helpdesk bot – web server (Python 3.9+, standard library only).

Endpoints
  POST /lark/events   Lark event subscription + card callbacks (same URL for both)
  POST /ingest/teams  Microsoft Teams inquiries via Power Automate
  GET  /health        liveness check

Run:  python app.py      (reads settings from .env)
"""
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from helpdesk import cards, config, roster, timeutil
from helpdesk.config import AgentStatus, F, S
from helpdesk.engine import Engine
from helpdesk.lark import LarkClient, LarkError
from helpdesk.store import BaseStore

# Also keep the log in bot.log beside this file, so a problem can be looked
# up afterwards instead of only scrolling past in the console window. The
# file rolls over at 2 MB and keeps three old copies.
from logging.handlers import RotatingFileHandler
_handlers = [logging.StreamHandler()]
try:
    _handlers.append(RotatingFileHandler(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.log"),
        maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
except OSError:
    pass
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=_handlers)
log = logging.getLogger("app")

APPLINK = config.APPLINK


# ====================================================================== messenger
class LarkMessenger:
    def __init__(self, client):
        self.c = client

    def dm_card(self, open_id, card):
        return self.c.send_card(open_id, card, "open_id").get("message_id")

    def dm_text(self, open_id, text):
        return self.c.send_text(open_id, text, "open_id").get("message_id")

    def group_text(self, chat_id, text):
        return self.c.send_text(chat_id, text).get("message_id")

    def reply_thread(self, root_message_id, text):
        try:
            return self.c.reply_text(root_message_id, text, in_thread=True)
        except LarkError:      # e.g. 1:1 chats or groups without thread support
            return self.c.reply_text(root_message_id, text, in_thread=False)

    def update_card(self, message_id, card):
        return self.c.update_card(message_id, card)

    def delete_card(self, mid):
        self.c.delete_message(mid)

    def buzz(self, mid, open_id):
        out = self.c.urgent_app(mid, [open_id]) or {}
        bad = out.get("invalid_user_id_list") or []
        if bad:
            raise LarkError(f"Lark refused the buzz for {bad}")
        log.info("Buzzed %s for card %s", open_id, mid)
        return out

    def teams_reply(self, f, text):
        hook = config.teams_webhook_for(f.get(F["group_name"]))
        if not hook:
            raise RuntimeError(
                "this ticket came from Microsoft Teams, and no Teams reply channel is "
                "set up yet for this channel. Answer in Teams directly for now, "
                "or open the original chat from the card.")
        import html
        import urllib.parse
        import urllib.request
        team_id, channel_id, root = teams_target(f)
        # The "Teams - Bot reply in thread" flow posts this as a reply under
        # the original post. Its message box is HTML, so line breaks are
        # turned into <br> and anything else is escaped.
        body = json.dumps({
            "text": html.escape(text).replace("\n", "<br>"),
            "ticket_no": f.get(F["ticket_no"]),
            "team_id": team_id, "channel_id": channel_id, "message_id": root,
        }).encode()
        req = urllib.request.Request(hook, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()


def teams_target(f):
    """(team id, channel id, thread root id) for a Teams ticket.

    All three are in the "Open Teams message" link Lark keeps for the row:
    .../l/message/<channel id>/<message id>?groupId=<team id>&parentMessageId=<root>
    """
    import urllib.parse
    link = f.get(F["chat_link"])
    if isinstance(link, dict):
        link = link.get("link")
    link = urllib.parse.unquote(link or "")
    m = re.search(r"/message/(19:[^/]+?)/(\d+)", link)
    channel_id = m.group(1) if m else ""
    team = re.search(r"groupId=([0-9a-fA-F-]{36})", link)
    team_id = team.group(1) if team else ""
    root = config.thread_root(link, f.get(F["message_id"]))
    if not (team_id and channel_id and root):
        raise RuntimeError("the Teams link on this ticket does not say which post to "
                           "reply to. Answer in Teams directly for this one.")
    return team_id, channel_id, root


client = LarkClient()
store = BaseStore(client)


def _sync_roster():
    """Re-read the manager's schedule into the Roster table."""
    by_name = {engine.agent_name(oid): oid for oid in engine.agents_by_id()}
    return roster.sync(client, store, by_name)


messenger = LarkMessenger(client)
engine = Engine(store, messenger)
# Keep the Agents table for 30s instead of re-reading it on every step.
engine.agent_cache_seconds = 30
engine.roster_sync = _sync_roster     # the tick refreshes the schedule itself
from helpdesk.approvals import ApprovalSync   # noqa: E402
engine.approvals = ApprovalSync(engine, client)   # Lark Approval -> tickets
pool = ThreadPoolExecutor(max_workers=8)
BOT = {"open_id": None, "name": None}
_seen_events = {}
_seen_lock = threading.Lock()


def seen(event_id):
    if not event_id:
        return False
    with _seen_lock:
        now = time.time()
        for k in [k for k, t in _seen_events.items() if now - t > 3600]:
            del _seen_events[k]
        if event_id in _seen_events:
            return True
        _seen_events[event_id] = now
        return False


# ====================================================================== message parsing
def message_text(msg):
    try:
        content = json.loads(msg.get("content") or "{}")
    except ValueError:
        return ""
    if msg.get("message_type") == "text":
        text = content.get("text", "")
    elif msg.get("message_type") == "post":
        body = content if "content" in content else next(iter(content.values()), {})
        parts = [body.get("title") or ""]
        for line in body.get("content") or []:
            parts.append("".join(el.get("text", "") for el in line if el.get("tag") in ("text", "a")))
        text = "\n".join(p for p in parts if p)
    else:
        text = f"[{msg.get('message_type')}]"
    for m in msg.get("mentions") or []:
        text = text.replace(m.get("key", ""), "")
    return re.sub(r"[ \t]+", " ", text).strip()


def bot_mentioned(msg):
    for m in msg.get("mentions") or []:
        if BOT["open_id"] and (m.get("id") or {}).get("open_id") == BOT["open_id"]:
            return True
        if BOT["name"] and m.get("name") == BOT["name"]:
            return True
    return False


HELP = ("Trading Support bot commands:\n"
        "• online / break / offline – set your status (or use the buttons)\n"
        "• status – show your status card\n"
        "• tickets – resend cards for your open tickets\n"
        "• team – see who is online, on break or offline\n"
        "• queue – see who is waiting\n"
        "• board – every open ticket, who has it and what it is about\n"
        "• roster – read the shift schedule sheet\n"
        "• mc – post an MC / cover notice (asks you to confirm first)\n"
        "• took TS-00020 10:48 – record that you answered it in Teams\n"
        "    (several at once: took TS-00020 TS-00021 TS-00022)\n"
        "• backlog – close everything raised before now (asks first)\n"
        "• testinquiry – raise a test ticket in our own team group, so you "
        "can try the reply box without bothering Sales\n"
        "To answer a ticket: type into the reply box on its card, "
        "or reply in the group thread.")


_names = {}


def is_viewer(uid):
    """Grace / the lead: view-only. Never a requester, never assigned."""
    return uid in config.VIEWER_IDS or engine.is_support_staff(user_name(uid))


VIEWER_HELP = ("👀 You are set up as **view only** on the Trading Support bot.\n"
               "Nothing you send here or tag in a group creates a task, so test freely.\n"
               "• status / team – who is Online, on Break or Offline\n"
               "• board – every open ticket, who has it and what it is about\n"
               "• queue – who is waiting\n"
               "• take – the tickets that could be taken over (view only)")


def handle_viewer_dm(uid, cmd):
    if cmd in ("status", "team", "who", "agents", "menu", "start"):
        rows, qlen = engine.team_overview()
        return client.send_card(uid, cards.team_card(rows, qlen), "open_id")
    if cmd in ("board", "all", "all tickets", "everyone", "tickets", "my tickets"):
        return client.send_text(uid, engine.board_summary(), "open_id")
    if cmd == "queue":
        return client.send_text(uid, engine.queue_summary(), "open_id")
    if cmd in ("take", "take ticket", "take a ticket"):
        return client.send_card(uid, engine.take_card(uid), "open_id")
    log.info("View-only message from %s - no task created", user_name(uid) or uid)
    return client.send_text(uid, VIEWER_HELP, "open_id")


_chat_names = {}


def group_name_of(chat_id):
    """Group name, read from Lark at most once an hour per group."""
    hit = _chat_names.get(chat_id)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    name = client.chat_name(chat_id) or (hit[1] if hit else "")
    _chat_names[chat_id] = (time.time(), name)
    return name


def is_team_member(uid):
    """Anyone in Trading Support: agents, the lead, Grace, Ryan."""
    if engine.is_agent(uid) or is_viewer(uid):
        return True
    return (user_name(uid) or "").strip().lower() in config.TEAM_MEMBER_NAMES


def fill_requester_names():
    """Tickets whose requester the directory would not name: look them up in
    their group's member list and write the name in."""
    done = []
    for t in store.all_tickets():
        f = t["fields"]
        oid, chat = f.get(F["requester_id"]), f.get(F["chat_id"])
        if f.get(F["requester_name"]) or not oid or not chat or f.get(F["source"]) != "Lark":
            continue
        name = user_name(oid, chat)
        if not name:
            continue
        try:
            store.update_ticket(t["record_id"], {F["requester_name"]: name})
        except Exception as e:
            log.warning("requester name not written on %s (tried again within the hour): %s",
                        f.get(F["ticket_no"]), e)
            continue
        if f.get(F["card_msg_id"]):
            engine._refresh_card(t["record_id"])
        done.append(f.get(F["ticket_no"]))
    if done:
        log.info("Requester name filled in on %s", ", ".join(str(d) for d in done))
    return done


def auto_group_message(uid, text, chat_id, mid, msg):
    """An untagged message in one of the auto-ticket groups."""
    group = group_name_of(chat_id)
    # "#test ..." from one of us goes through exactly as if someone outside
    # the team had sent it, so the flow can be tried in the real group.
    test = re.match(r"^\s*#test\b[\s:：-]*", text or "", re.IGNORECASE)
    if test:
        text = "[TEST] " + (text[test.end():].strip() or "test inquiry")
    elif is_team_member(uid):
        return              # our own people talking in the group
    if config.is_ack_only(text) or text.lower() in ("hi", "hello", "hi there", "hey"):
        log.info("Not an inquiry in %s: %r", group, text[:40])
        return
    if config.is_announcement(text):
        log.info("Ignoring an announcement in %s - we were only copied in", group)
        return
    who = user_name(uid, chat_id)
    log.info("Auto-ticket group %s: new message from %s", group, who or uid)
    engine.new_inquiry(question=text, source="Lark", requester_id=uid,
                       requester_name=who, chat_id=chat_id,
                       group_name=group, message_id=mid,
                       chat_link=f"{APPLINK}/client/chat/open?openChatId={chat_id}",
                       created_ms=int(msg.get("create_time") or 0) or None,
                       allow_repeat=bool(test))   # each test is its own ticket


_members = {}


def user_name(open_id, chat_id=None):
    """A person's name. The company directory first; for people it will not
    show the app (broker staff, other companies) the group's member list,
    which names everyone in the group. An empty answer is not remembered,
    so a failed lookup is tried again next time."""
    if _names.get(open_id):
        return _names[open_id]
    name = client.user_name(open_id) or ""
    if not name and chat_id:
        hit = _members.get(chat_id)
        if not hit or open_id not in hit[1] and time.time() - hit[0] > 300:
            try:
                hit = (time.time(), client.chat_member_names(chat_id))
                _members[chat_id] = hit
            except Exception as e:
                log.warning("could not read the member list of %s: %s", chat_id, e)
                hit = hit or (time.time(), {})
        name = hit[1].get(open_id, "")
    if name:
        _names[open_id] = name
    return name


def handle_message(ev):
    msg, sender = ev["message"], ev["sender"]
    if sender.get("sender_type") != "user":
        return
    uid = sender["sender_id"]["open_id"]
    text = message_text(msg)
    chat_id, mid = msg["chat_id"], msg["message_id"]
    root = msg.get("root_id") or msg.get("parent_id")

    if msg.get("chat_type") == "p2p":
        return handle_dm(uid, text, chat_id, mid, root, msg)

    # ---- group chat
    ticket = store.find_ticket_by_message(root) if root else None
    if ticket:
        if engine.is_agent(uid):
            err = engine.agent_reply(ticket, uid, text, via_dm=False)
            if err:
                client.reply_text(mid, err)
            return
        sender_name = user_name(uid)
        if engine.is_support_staff(sender_name):
            # Someone from Trading Support answered: record it as the answer,
            # credited to them, rather than as another question from Sales.
            engine.agent_reply(ticket, uid, text, via_dm=False, responder_name=sender_name)
            return
        result, note = engine.requester_followup(ticket, uid, text)
        if result == "closed":
            client.reply_card(mid, cards.helpdesk_card(note))
        return
    # Sales sometimes type "Trading Support EN" without @-mentioning the bot.
    # Treat that as addressed to us too, so those inquiries are not missed.
    if not bot_mentioned(msg) and not config.addressed_to_us(text):
        # The broker Trading Support groups: every message from outside the
        # team is an inquiry, tagged or not.
        if config.is_auto_ticket_group(group_name_of(chat_id)):
            return auto_group_message(uid, text, chat_id, mid, msg)
        return
    asked = text.replace("@_user_1", "").replace("@Trading Support En", "").strip().lower()
    if asked in ("chatid", "chat id", "groupid", "group id"):
        client.reply_text(mid, f"Chat ID for this group:\n{chat_id}")
        log.info("Chat ID requested: %s", chat_id)
        return
    if is_viewer(uid):
        log.info("Ignoring a Trading Support mention from %s - not a new inquiry", user_name(uid) or uid)
        return
    if engine.is_agent(uid):
        # One of our own agents writing in a group. With the group-message
        # scope the bot now sees every message, and our own people say
        # "Trading Support EN" all day - never a new inquiry.
        log.info("Ignoring a group message from our own agent %s", user_name(uid))
        return
    if chat_id in config.NO_TICKET_CHAT_IDS:
        client.reply_text(mid, "This is the Trading Support group, so I won't raise a "
                               "ticket from it. Message me directly for commands.",
                          in_thread=False)
        return
    if config.is_announcement(text):
        # A department-wide notice that only copies us in. Stay silent.
        log.info("Ignoring an announcement in %s - we were only copied in",
                 client.chat_name(chat_id))
        return
    if not text or text.lower() in ("helpdesk", "help", "hi", "hello"):
        client.reply_card(mid, cards.helpdesk_card(), in_thread=False)
        return
    engine.new_inquiry(question=text, source="Lark", requester_id=uid,
                       requester_name=user_name(uid, chat_id), chat_id=chat_id,
                       group_name=client.chat_name(chat_id), message_id=mid,
                       chat_link=f"{APPLINK}/client/chat/open?openChatId={chat_id}",
                       created_ms=int(msg.get("create_time") or 0) or None)


def handle_dm(uid, text, chat_id, mid, root, msg):
    cmd = text.lower().strip()
    if engine.is_agent(uid):
        if msg.get("parent_id"):
            ticket = store.find_ticket_by_message(msg["parent_id"])
            if ticket:
                err = engine.agent_reply(ticket, uid, text, via_dm=True)
                client.reply_text(mid, err or "✅ Sent to the requester.", in_thread=False)
                return
        if cmd in ("online", "break", "offline"):
            card, err = engine.set_status(uid, cmd.capitalize())
            return client.send_card(uid, card, "open_id") if card else client.send_text(uid, err, "open_id")
        if cmd in ("status", "menu", "start"):
            agent = engine.agents_by_id()[uid]
            card, _ = engine.set_status(uid, agent["fields"].get(F["agent_status"]) or AgentStatus.OFFLINE)
            return client.send_card(uid, card, "open_id")
        if cmd in ("tickets", "my tickets"):
            n = engine.my_tickets(uid)
            return n or client.send_text(uid, "You have no open tickets.", "open_id")
        if cmd in ("team", "who", "agents"):
            rows, qlen = engine.team_overview()
            return client.send_card(uid, cards.team_card(rows, qlen), "open_id")
        if cmd == "queue":
            return client.send_text(uid, engine.queue_summary(), "open_id")
        if cmd in ("take", "take ticket", "take a ticket"):
            return client.send_card(uid, engine.take_card(uid), "open_id")
        if cmd in ("buzztest", "buzz test", "test buzz"):
            sent = client.send_text(uid, "🔔 Buzz test from the Trading Support bot.", "open_id") or {}
            try:
                out = messenger.buzz(sent.get("message_id"), uid)
                return client.send_text(uid, f"✅ Lark accepted the buzz ({out}). If you did not hear "
                                             "or see it, check Lark Settings > Notifications.", "open_id")
            except Exception as e:
                return client.send_text(uid, f"❌ Buzz failed: {str(e)[:400]}", "open_id")
        if cmd in ("hold", "on hold", "pending", "pending other team"):
            kind = "hold" if "hold" in cmd else "other"
            sent = client.send_card(uid, engine.park_card(uid, kind), "open_id") or {}
            if sent.get("message_id"):
                _PARK_LISTS[sent["message_id"]] = kind
            return sent
        if cmd.startswith("testinquiry"):
            # Raise a ticket as though Sales had asked, so an agent can try the
            # reply box without pulling a colleague in. The bot posts the
            # question into the group itself, so the ticket has a real thread
            # to reply into - that is the part worth testing.
            parts = text.strip().split(maxsplit=2)
            # No argument: use our own team group, so a test never lands in
            # a live Sales group and nobody has to look up a chat id.
            chat = (parts[1] if len(parts) > 1 and parts[1].startswith("oc_")
                    else config.TEST_CHAT_ID or config.TEAM_CHAT_ID)
            if not chat:
                return client.send_text(
                    uid, "No group to test in. Set TEST_CHAT_ID in .env, or "
                         "pass one: testinquiry oc_xxxx", "open_id")
            if len(parts) > 1 and not parts[1].startswith("oc_"):
                parts = [parts[0], chat, text.strip().split(maxsplit=1)[1]]
            question = (parts[2] if len(parts) > 2
                        else "Trading Support EN test inquiry - please ignore")
            posted = client.send_text(chat, f"[TEST] {question}") or {}
            mid = posted.get("message_id")
            if not mid:
                return client.send_text(
                    uid, "Could not post into that group - check the bot is a "
                         "member and the chat id is right.", "open_id")
            rec = engine.new_inquiry(
                question=question, source="Lark", requester_id=None,
                requester_name=f"Test Requester {time.strftime('%H:%M:%S')}",
                chat_id=chat, group_name=client.chat_name(chat), message_id=mid,
                chat_link=f"{APPLINK}/client/chat/open?openChatId={chat}",
                allow_repeat=True)
            tn = rec["fields"].get(F["ticket_no"]) if rec else "?"
            return client.send_text(
                uid, f"Raised {tn} as a test in {client.chat_name(chat)}. "
                     f"The card is in this chat - try the reply box, then "
                     f"check the group thread for your answer.", "open_id")
        if cmd in ("resetreplies", "reset replies"):
            cleared = engine.clear_teams_replies()
            if not cleared:
                return client.send_text(uid, "No Teams ticket had a reply recorded, "
                                             "so there was nothing to clear.", "open_id")
            return client.send_text(
                uid, f"Cleared the responder and reply time on {len(cleared)} Teams "
                     f"tickets: {', '.join(cleared[:20])}"
                     + (" ..." if len(cleared) > 20 else "")
                     + "\nThey will fill in again from the Teams threads.", "open_id")
        if cmd in ("board", "all", "all tickets", "everyone"):
            return client.send_text(uid, engine.board_summary(), "open_id")
        if cmd.startswith("took ") or cmd.startswith("took\t"):
            parts = text.strip().split()[1:]
            tickets = [p for p in parts if p.upper().startswith("TS-")]
            times = [p for p in parts if not p.upper().startswith("TS-")]
            if not tickets:
                return client.send_text(
                    uid, "Give me a ticket number, e.g. took TS-00020 10:48\n"
                         "Several at once is fine: took TS-00020 TS-00021 TS-00022",
                    "open_id")
            when = timeutil.parse_hhmm(times[0]) if times else None
            if times and when is None:
                return client.send_text(
                    uid, f"I could not read '{times[0]}' as a time. "
                         "Use 24-hour HH:MM, e.g. took TS-00020 10:48", "open_id")
            lines = [engine.claim_reply(t, uid, when) for t in tickets]
            return client.send_text(uid, "\n".join(lines), "open_id")
        if cmd in ("backlog", "clear backlog", "cleanup"):
            rows, unknown = engine.backlog_preview()
            if not rows:
                return client.send_text(uid, "Nothing open to clear.", "open_id")
            return client.send_card(uid, cards.backlog_confirm_card(
                len(rows), unknown, engine.BACKLOG_NOTE, engine.UNKNOWN), "open_id")
        if cmd == "mc" or cmd.startswith("mc "):
            custom = text.strip()[2:].strip()
            who = engine.agent_name(uid) or user_name(uid) or "A team member"
            covering = roster.on_duty_today(store, engine.agent_name, exclude_id=uid)
            msg = custom or roster.mc_message(who, covering)
            name = client.chat_name(config.TEAM_CHAT_ID) or ""
            return client.send_card(uid, cards.mc_confirm_card(msg, name), "open_id")
        if cmd in ("roster", "roster dump", "schedule", "roster sync"):
            client.send_text(uid, "Reading the shift schedule sheet…", "open_id")
            try:
                if cmd == "roster dump":
                    return client.send_text(uid, roster.summary(roster.dump(client)), "open_id")
                out = _sync_roster()
                return client.send_text(uid, roster.sync_summary(out), "open_id")
            except Exception as e:
                return client.send_text(
                    uid,
                    "Could not read the schedule sheet.\n\n" + str(e)[:600] +
                    "\n\nIf this says permission or 403: open the sheet, "
                    "click Share, and add 'Trading Support En' as a collaborator "
                    "with Can view.", "open_id")
        return client.send_text(uid, HELP, "open_id")

    if is_viewer(uid):
        return handle_viewer_dm(uid, cmd)

    # ---- not an agent: Sales or other teams writing to the bot directly
    ticket = store.find_ticket_by_message(root) if root else None
    if ticket:
        result, note = engine.requester_followup(ticket, uid, text)
        if result == "closed":
            client.send_card(uid, cards.helpdesk_card(note), "open_id")
        return
    if not text or cmd in ("helpdesk", "help", "hi", "hello"):
        return client.send_card(uid, cards.helpdesk_card(), "open_id")
    engine.new_inquiry(question=text, source="Lark", requester_id=uid,
                       requester_name=client.user_name(uid), chat_id=chat_id,
                       group_name="Direct message", message_id=mid)


# ====================================================================== card actions
def parse_card_action(body):
    if body.get("schema") == "2.0":
        ev = body.get("event", {})
        act, ctx = ev.get("action", {}), ev.get("context", {})
        return (ev.get("operator", {}).get("open_id"), act.get("value") or {}, act.get("form_value") or {},
                act.get("option"), ctx.get("open_message_id"), ctx.get("open_chat_id"))
    act = body.get("action", {})
    return (body.get("open_id"), act.get("value") or {}, act.get("form_value") or {},
            act.get("option"), body.get("open_message_id"), body.get("open_chat_id"))


# Which "On hold / Pending other team" list cards are open, so a button on one
# refreshes that list rather than the ticket card.
_PARK_LISTS = {}


def _is_park_list(card_mid):
    return _PARK_LISTS.get(card_mid)


def _redraw_if_stale(card_mid, rid):
    """A button pressed on an older copy of a ticket card (not the one the
    bot keeps up to date): once the action is done, redraw that copy too, so
    it shows the current status and buttons."""
    if not card_mid:
        return
    time.sleep(3)
    try:
        rec = store.get_ticket(rid)
        if rec["fields"].get(F["card_msg_id"]) == card_mid:
            return
        client.update_card(card_mid, cards.ticket_card(
            rec, "", engine.agent_name(rec["fields"].get(F["assignee_id"]))))
    except Exception as e:
        log.info("old card %s not redrawn: %s", card_mid, e)


def handle_card_action(body):
    uid, value, form, option, card_mid, chat_id = parse_card_action(body)
    a = value.get("a")
    log.info("Card button %r clicked by %s (ticket %s)", a, uid, value.get("rid"))

    if a == "helpdesk":
        q = (form.get("question") or "").strip()
        if not q:
            return toast("Please type your inquiry first.", "error")
        if is_viewer(uid):
            log.info("View-only helpdesk test from %s - no task created", user_name(uid) or uid)
            return toast("View only - test received, no task created.")
        pool.submit(_safe_card, card_mid, submit_helpdesk_form, uid, q, chat_id)
        return toast("Sent to Trading Support ✅ — watch the thread for the reply.")

    if not engine.is_agent(uid) and is_viewer(uid):
        if a == "takelist":
            pool.submit(_safe_card, card_mid, lambda: (
                client.update_card(card_mid, engine.take_card(uid)) if card_mid and value.get("from") != "status"
                else client.send_card(uid, engine.take_card(uid), "open_id")))
            return toast("Loading tickets…")
        return toast("View only - this button is for agents.", "error")
    if not engine.is_agent(uid):
        log.warning("Card button %r ignored: %s is not in the Agents table", a, uid)
        return toast("Only Trading Support agents can use this button.", "error")

    if value.get("rid") and a in ("hold", "park", "resume", "resolve", "reply", "category",
                                  "approval_open") \
            and value.get("from") != "parklist":
        pool.submit(_redraw_if_stale, card_mid, value["rid"])

    if a == "status":
        def run():
            if card_mid:
                try:
                    quick = engine.quick_status_card(uid, value["s"])
                    if quick:
                        client.update_card(card_mid, quick)
                except Exception as e:
                    log.info("quick status card not shown: %s", e)
            card, err = engine.set_status(uid, value["s"])
            if card and card_mid:
                client.update_card(card_mid, card)
        pool.submit(_safe_card, card_mid, run)
        return toast(f"Status: {value['s']}")
    if a == "reply":
        answer = (form.get("reply") or "").strip()
        if not answer:
            return toast("Type your reply first.", "error")

        def send():
            log.info("Sending card reply on ticket %s", value.get("rid"))
            try:
                t = store.get_ticket(value["rid"])
                tn = t["fields"].get(F["ticket_no"]) or "ticket"
                err = engine.agent_reply(t, uid, answer, via_dm=True)
            except Exception as e:
                # Never fail silently: tell the agent the reply did not go out.
                log.exception("card reply failed for %s", value.get("rid"))
                client.send_text(uid, "⚠️ Your reply was NOT sent to the requester "
                                 f"(error: {e}). Please answer in the original chat.\n\n{answer}",
                                 "open_id")
                return
            if err:
                client.send_text(uid, err, "open_id")
            else:
                client.send_text(uid, f"✅ Sent to the requester on {tn}:\n{answer}", "open_id")
        pool.submit(_safe_card, card_mid, send)
        return toast("Sending your reply… you'll get a confirmation here.")
    if a == "backlog_go":
        def run_backlog():
            n = engine.close_backlog()
            client.send_text(uid, f"✅ Closed {n} old ticket(s). The queue is clear.", "open_id")
            log.info("Backlog cleared by %s: %s tickets", user_name(uid), n)
        pool.submit(_safe_card, card_mid, run_backlog)
        return toast("Clearing the backlog…")
    if a == "backlog_cancel":
        return toast("Cancelled — nothing was changed.")
    if a == "mc_send":
        def post_mc():
            msg = value.get("m") or ""
            client.send_text(config.TEAM_CHAT_ID, msg)
            client.send_text(uid, "✅ Posted to the team group:\n" + msg, "open_id")
            log.info("MC notice posted by %s", user_name(uid))
        pool.submit(_safe_card, card_mid, post_mc)
        return toast("Posting to the team group…")
    if a == "mc_cancel":
        return toast("Cancelled — nothing was posted.")
    if a == "approval_open":
        if engine.approvals:
            pool.submit(_safe_card, card_mid, engine.approvals.opened, value["rid"], uid)
        return toast("Opening the approval…")
    if a == "resolve":
        pool.submit(_safe_card, card_mid, engine.resolve, value["rid"], uid)
        return toast("Resolving…")
    if a in ("hold", "park"):
        kind = value.get("k") or "hold"
        remark = (form.get("remark") or "").strip()
        on_list = card_mid and value.get("rid") and _is_park_list(card_mid)

        def run_park():
            fn = engine.pending_other if kind == "other" else engine.hold
            note = fn(value["rid"], uid, remark)
            if on_list:
                client.update_card(card_mid, engine.park_card(uid, _is_park_list(card_mid)))
            if note:
                client.send_text(uid, note, "open_id")
        pool.submit(_safe_card, card_mid, run_park)
        return toast("Pending other team ⏳" if kind == "other" else "On hold ⏸")
    if a == "parklist":
        kind = value.get("k") or "hold"

        def run_parklist():
            card = engine.park_card(uid, kind)
            if card_mid and value.get("from") != "status":
                client.update_card(card_mid, card)
                _PARK_LISTS[card_mid] = kind
            else:
                sent = client.send_card(uid, card, "open_id") or {}
                if sent.get("message_id"):
                    _PARK_LISTS[sent["message_id"]] = kind
        pool.submit(_safe_card, card_mid, run_parklist)
        return toast("Loading your tickets…")
    if a == "resume":
        def run_resume():
            note = engine.resume(value["rid"], uid)
            if card_mid and value.get("from") == "parklist":
                client.update_card(card_mid, engine.park_card(uid, value.get("k") or "hold"))
            if note:
                client.send_text(uid, note, "open_id")
        pool.submit(_safe_card, card_mid, run_resume)
        return toast("Picking it back up…")
    if a == "release":
        # Old cards still carry this button; it is no longer offered. Redraw
        # the card that was pressed so the button disappears from it too.
        def run_release_gone():
            rec = store.get_ticket(value["rid"])
            if card_mid:
                client.update_card(card_mid, cards.ticket_card(
                    rec, "", engine.agent_name(rec["fields"].get(F["assignee_id"]))))
            client.send_text(uid, "Release to queue has been removed. Use ⏳ Pending other team, "
                                  "or ask a colleague to ✋ Take it.", "open_id")
        pool.submit(_safe_card, card_mid, run_release_gone)
        return toast("Release to queue is no longer available")
    if a == "takelist":
        def run_list():
            card = engine.take_card(uid)
            # From the take card itself: refresh in place. From the status
            # card: send the list as a new card so the status card stays.
            if card_mid and value.get("from") != "status":
                client.update_card(card_mid, card)
            else:
                client.send_card(uid, card, "open_id")
        pool.submit(_safe_card, card_mid, run_list)
        return toast("Loading tickets…")
    if a == "take":
        def run_take():
            note = engine.take(value["rid"], uid)
            if card_mid:
                client.update_card(card_mid, engine.take_card(uid))
            client.send_text(uid, note, "open_id")
        pool.submit(_safe_card, card_mid, run_take)
        return toast("Taking it…")
    if a == "category" and option:
        pool.submit(_safe_card, card_mid, engine.change_category, value["rid"], option)
        return toast(f"Category → {option}")
    return toast("Unknown action", "error")


def submit_helpdesk_form(uid, question, chat_id):
    name = client.user_name(uid)
    is_dm = False
    try:
        root = client.send_text(chat_id, f'<at user_id="{uid}"></at> 🛎️ Helpdesk inquiry:\n{question}')
    except LarkError:          # card was clicked in a 1:1 chat with the bot
        root, is_dm = client.send_text(uid, f"🛎️ Your inquiry:\n{question}", "open_id"), True
    chat = root.get("chat_id") or chat_id
    engine.new_inquiry(question=question, source="Helpdesk Form", requester_id=uid, requester_name=name,
                       chat_id=chat, group_name="Direct message" if is_dm else client.chat_name(chat),
                       message_id=root["message_id"],
                       chat_link=None if is_dm else f"{APPLINK}/client/chat/open?openChatId={chat}")


def toast(text, kind="success"):
    return {"toast": {"type": kind, "content": text}}


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        log.exception("background job failed: %s", getattr(fn, "__name__", fn))


def _safe_card(card_mid, fn, *args):
    """Run a card button's job. If its ticket was deleted from the Base, the
    card can never be finished, so take the card itself out of the chat
    instead of failing on every click."""
    try:
        return fn(*args)
    except Exception as e:
        if "RecordIdNotFound" in str(e) and card_mid:
            try:
                messenger.delete_card(card_mid)
                log.info("Ticket for card %s was deleted from the Base - card removed", card_mid)
            except Exception:
                log.exception("could not remove the card of a deleted ticket")
            return None
        log.exception("background job failed: %s", getattr(fn, "__name__", fn))


# ====================================================================== Teams
def handle_teams(body):
    """
    Power Automate posts:
      {"type": "new",   "message_id": "...", "team_id": "...", "channel_id": "...",
       "requester_name": "...", "requester_email": "...", "channel_name": "...", "text": "...", "link": "..."}
      {"type": "reply", "root_message_id": "...", "requester_name": "...", "text": "..."}
    """
    if body.get("type") == "reply":
        t = store.find_ticket_by_message("teams:" + str(body.get("root_message_id")))
        if not t:
            return {"ok": False, "reason": "unknown thread"}
        result, note = engine.requester_followup(t, None, body.get("text", ""))
        return {"ok": True, "result": result, "message": note}
    rec = engine.new_inquiry(
        question=body.get("text", ""), source="Teams",
        requester_name=body.get("requester_name") or body.get("requester_email") or "",
        chat_id=f"{body.get('team_id', '')}|{body.get('channel_id', '')}",
        group_name=f"Teams · {body.get('channel_name', '')}",
        message_id="teams:" + str(body.get("message_id")), chat_link=body.get("link"))
    return {"ok": True, "ticket_no": rec["fields"].get(F["ticket_no"])}


# ====================================================================== http
class Handler(BaseHTTPRequestHandler):
    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/health"):
            return self._json(200, {"ok": True})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self._json(400, {"error": "bad json"})

        if self.path.startswith("/ingest/teams"):
            if not config.INGEST_API_KEY or self.headers.get("X-Api-Key") != config.INGEST_API_KEY:
                return self._json(401, {"error": "unauthorized"})
            try:
                return self._json(200, handle_teams(body))
            except Exception as e:
                log.exception("teams ingest failed")
                return self._json(500, {"error": str(e)})

        if not self.path.startswith("/lark/events"):
            return self._json(404, {"error": "not found"})
        if "encrypt" in body:
            log.error("Encrypted payload received. Leave 'Encrypt Key' empty in the Lark developer console.")
            return self._json(400, {"error": "encryption not supported"})
        token = (body.get("header") or {}).get("token") or body.get("token")
        if config.VERIFICATION_TOKEN and token != config.VERIFICATION_TOKEN:
            return self._json(401, {"error": "bad token"})
        if body.get("type") == "url_verification":
            return self._json(200, {"challenge": body.get("challenge")})

        header = body.get("header") or {}
        etype = header.get("event_type")
        if etype == "card.action.trigger" or ("action" in body and "open_id" in body):
            try:
                return self._json(200, handle_card_action(body))
            except Exception:
                log.exception("card action failed")
                return self._json(200, toast("Something went wrong, please try again.", "error"))
        if seen(header.get("event_id")):
            return self._json(200, {})
        if etype == "im.message.receive_v1":
            pool.submit(_safe, handle_message, body["event"])
        return self._json(200, {})

    def log_message(self, *args):
        pass


def dispatch_message(event, event_id=None):
    """Entry point shared by both connection modes: dedupe, then handle."""
    if seen(event_id):
        return
    pool.submit(_safe, handle_message, event)


def scheduler():
    last_tidy = time.time()
    while True:
        _safe(engine.tick)
        # Once an hour: names the directory would not give, week labels and
        # people who have left - anything a startup write missed.
        if time.time() - last_tidy >= 3600:
            last_tidy = time.time()
            _safe(fill_requester_names)
            _safe(engine.retire_leavers)
        time.sleep(config.TICK_SECONDS)


def main():
    try:
        info = client.bot_info()
        BOT["open_id"], BOT["name"] = info.get("open_id"), info.get("app_name")
        log.info("Bot: %s (%s)", BOT["name"], BOT["open_id"])
    except Exception:
        log.exception("Could not read bot info - check LARK_APP_ID / LARK_APP_SECRET")
    # Keep the Base in step with the statuses this build uses, so a new one
    # never breaks the ticket filter before setup_fields.py has been run.
    try:
        from helpdesk import schema
        made = schema.ensure_columns(client)
        if made:
            log.info("Added missing columns: %s", ", ".join(made))
    except Exception as e:
        log.warning("could not check the Base columns: %s", e)
    try:
        added = store.ensure_status_options(list(S.ALL))
        placeholders = [engine.AWAITING, engine.UNKNOWN, engine.NOT_APPLICABLE,
                        engine.OTHER_TEAM]
        store.ensure_select_options(F["frt_sla_work"], ["Met", "Breached"] + placeholders)
        store.ensure_select_options(F["res_sla"], ["Met", "Breached",
                                                   engine.AWAITING_RESOLUTION,
                                                   engine.UNKNOWN,
                                                   engine.NOT_APPLICABLE])
        store.ensure_select_options(F["inquiry_type"], list(config.INQUIRY_TYPES))
        store.ensure_select_options(F["category"], list(config.CATEGORIES))
        store.ensure_select_options(F["source"], [config.APPROVAL_SOURCE])
        if added:
            log.info("Added missing Ticket Status options: %s", ", ".join(added))
    except Exception as e:
        log.warning("could not check the Ticket Status options: %s", e)
    try:
        # One pass over every row, closed ones included, so no reply column is
        # left blank from before the bot existed.
        rows = store.all_tickets()
        engine.clear_repeat_replies(rows)
        engine.fill_blanks(rows)
        # Rows first answered outside Trading Support carry no response time.
        engine.sync_response_times(rows)
        log.info("Checked %s ticket(s) for empty reply columns", len(rows))
    except Exception as e:
        log.warning("could not fill the empty columns: %s", e)
    try:
        fill_requester_names()
    except Exception as e:
        log.warning("could not fill in missing requester names: %s", e)
    try:
        engine.retire_leavers()
    except Exception as e:
        log.warning("could not tidy up after people who have left: %s", e)
    try:
        log.info("Redrew %d open ticket card(s) in the current layout", engine.refresh_open_cards())
    except Exception as e:
        log.warning("could not redraw the open ticket cards: %s", e)

    threading.Thread(target=scheduler, daemon=True).start()

    if config.CONNECTION_MODE == "ws":
        from helpdesk import ws_client
        # Keep the local HTTP server for /health and the Teams endpoint.
        threading.Thread(
            target=ThreadingHTTPServer(("127.0.0.1", config.PORT), Handler).serve_forever,
            daemon=True).start()
        ws_client.start(dispatch_message, handle_card_action)
        return

    log.info("Listening on :%s", config.PORT)
    ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
