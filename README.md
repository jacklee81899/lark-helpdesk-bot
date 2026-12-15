# Lark Helpdesk Bot

A Zendesk-style helpdesk that lives inside **Lark (Feishu)**, built for a trading-support
team that answers inquiries from Sales and broker back-office teams across Lark and
Microsoft Teams. Every inquiry becomes a numbered ticket in **Lark Base**, is routed to an
available agent, and is timed against first-response and resolution SLAs, so weekly and
monthly management reports build themselves.

Created by **Jack Lee**.

> All people, groups and broker names in this repository (code comments, tests, examples)
> are fictional. No company data, credentials or IDs are included: every real value
> comes from your own `.env`.

## What it does

**Intake**
- Sales tag the bot in any Lark group, use the pinned 🛎️ Helpdesk form card, or message it directly.
- Designated "auto-ticket" groups: every message from outside the team is an inquiry, tagged or not
  (thank-yous and "ok"s are ignored).
- Microsoft Teams inquiries arrive through Power Automate.
- Lark **Approval** requests (configurable forms) become tickets too, CC'd ones included.
- Repeat tags from the same person within 30 minutes fold into one ticket; announcements that only
  cc the team are ignored.

**Routing**
- Agents set **Online / Break / Offline** with card buttons. Tickets go only to Online agents,
  max 3 each, balanced by load; the rest wait in a queue (reopened tickets first).
- Keyword **category detection** in English and Chinese (problem types beat product types);
  agents can correct it from the card.
- Agents answer from the ticket card's reply box (posted back to the original Lark thread or
  Teams thread) or directly in the thread.

**Timing and SLA**
- First response, resolution time and SLA (30 min / 2 h by default), counted in **working hours
  only** (configurable days and hours). "Pending other team" pauses the clocks.
- For approval tickets: first response = opening the approval from the card; resolution = the first
  agent comment on the approval. Resolve closes the card without touching the time.
- Requester follow-ups show on the card; replies after Resolve reopen the ticket; 24 h of silence
  closes it.

**Team operations**
- Shift roster read hourly from the manager's schedule sheet (changes and removals included),
  with reminders 10 minutes before each shift starts and ends.
- Daily attendance per agent (online hours, breaks, late start, early finish, adherence),
  labelled by week for the dashboard.
- Agents who have left keep their ticket history but get no tasks, reminders, roster or attendance.
- Weekly management report posted to Lark.

## How it is built
- **Python 3.9+, standard library only** (plus `lark-oapi` for the persistent connection).
- **Lark Base is the single source of truth**: the bot keeps no database of its own, so it can be
  restarted or moved to another machine at any time without losing anything.
- `helpdesk/engine.py` holds the rules, `helpdesk/store.py` the Base access (with an in-memory store
  for tests), `helpdesk/cards.py` the interactive cards, `helpdesk/approvals.py` the Approval sync,
  `helpdesk/roster.py` the schedule sheet, `app.py` the Lark events and card buttons.
- ~300 unit tests: `python -m pytest -q`.

## Configure
Copy `.env.example` to `.env` and fill it in. Everything specific to your organisation (app
credentials, Base and table IDs, chat IDs, group names, team member names, the schedule sheet)
is set there; the code carries no real values. Column names are mapped in `FIELDS` in
`helpdesk/config.py`, so an existing Base with different column names works without code changes.

## Requirements
- Python 3.9 or newer.
- One package, only for the default connection mode: `pip install lark-oapi`.
- **No server, domain or tunnel.** The bot dials out to Lark over a persistent
  connection, so any machine that is switched on and online can run it.

## Run
```bash
cp .env.example .env        # fill in the values
pip install -r requirements.txt
python app.py
python -m pytest -q         # optional
```

## Connection modes
`CONNECTION_MODE` in `.env` decides how Lark reaches the bot.

- `ws` (default) — **persistent connection**. In the Lark developer console, under
  *Events & Callbacks*, set both the event and the callback subscription mode to
  *persistent connection*. Nothing is exposed to the internet and no verification
  token is needed. This is the cheapest way to run it.
- `http` — the original webhook mode. Needs a public HTTPS address; set
  `https://<your-domain>/lark/events` as both the **Event request URL** and the
  **Callback request URL**, and fill in `LARK_VERIFICATION_TOKEN`.

In `ws` mode a local-only HTTP server still runs on `PORT` for `/health` and the
Teams endpoint.

## Lark app setup (developer console)
1. Create a **Custom App**, enable **Bot**, and give it the name your requesters will tag (e.g. *Trading Support*).
2. **Permissions** (names can vary slightly between console versions):
   - Send messages as the bot · Read and send messages in 1:1 and group chats
   - Receive group messages that @mention the bot
   - **Receive all group messages.** This lets the bot see agents answering inside the thread. Without it, agents must answer by quoting the card in the bot chat.
   - Read chat info (for group names) · Read basic user info (for requester names)
   - Base: view, edit and manage records (`bitable:app`)
3. **Events**: subscribe to `im.message.receive_v1`. **Callbacks**: subscribe to `card.action.trigger`. Leave **Encrypt Key empty**; the bot checks the Verification Token instead.
4. Publish the app version and get it approved by your Lark admin. Set availability to the Trading Support team and the Sales teams.
5. In the Base, use **… → Add document app** to add the app with **edit** permission.
6. Add the bot to every Sales and support group, and to the agents' alert group.

## How people use it
| Who | Action |
|---|---|
| Agent | Open the bot chat, type `status`, and press **🟢 Online**, **🟠 Break** or **⚪ Offline**. You can also type `tickets` or `queue`. |
| Agent | Answer by **quoting the ticket card** in the bot chat (the bot posts your answer in the original thread), or by replying in the group thread directly. |
| Agent | Card buttons: **Resolve**, **Release to queue**, **Change category**. |
| Sales | `@Trading Support <question>` in any group, or press the pinned **🛎️ Helpdesk** card. `@Trading Support helpdesk` posts the card. |
| Sales | Follow up by replying **in the ticket thread**. |

## Ticket lifecycle
`Pending` (queue) → `Assigned` → `Answered` (waiting for Sales) → `Resolved` → `Closed`

- A Sales reply on an Answered or Resolved ticket changes it to **Reopened**. If the agent is offline, it goes to the **front** of the queue.
- After 24 h on Answered or Resolved with no Sales reply, the ticket is **Closed**. It is locked, and further messages get a "raise a new inquiry" reply.
- When an agent goes Offline, their **unanswered** tickets go back to the queue. Answered ones stay with them.
- `ANSWERED_COUNTS_AS_ACTIVE=true` means a ticket uses one of the agent's 3 slots until it is resolved. Set it to `false` to free the slot as soon as the agent has answered.

## Microsoft Teams via Power Automate
**Flow 1: Teams to bot.** Trigger: *When someone is mentioned* in the Support channel (or *When a new channel message is added*). Action: **HTTP POST** to `https://<domain>/ingest/teams` with header `X-Api-Key: <INGEST_API_KEY>` and this body:
```json
{"type":"new","message_id":"@{triggerOutputs()?['body/id']}","team_id":"<team id>","channel_id":"<channel id>",
 "channel_name":"Sales","requester_name":"@{triggerOutputs()?['body/from/user/displayName']}",
 "text":"@{triggerOutputs()?['body/body/plainTextContent']}","link":"@{triggerOutputs()?['body/webUrl']}"}
```
For replies in the same Teams thread, send `{"type":"reply","root_message_id":"<parent id>","text":"..."}`.

**Flow 2: bot to Teams.** Trigger: *When an HTTP request is received*. Action: *Reply with a message in a channel*, using `team_id`, `channel_id`, `message_id` and `text` from the request. Put the flow's URL in `TEAMS_REPLY_WEBHOOK`.

The HTTP actions are **premium** Power Automate connectors, so check your Microsoft 365 licence.

## Tuning
- Category keywords: `helpdesk/classifier.py`, in `RULES`. Problem types beat product types, so "IB rebate shows negative balance" is filed as **Negative Balance**, with IB as a secondary tag.
- Column names: `helpdesk/config.py`, in `FIELDS`. Map these to the names in your existing Base.
- SLA, capacity and auto-close hours: set them in `.env`.

## Files
```
app.py                 web server: Lark events, card buttons, Teams ingest, scheduler
helpdesk/engine.py     rules: assignment, queue, status, replies, reopen, close, SLA, attendance
helpdesk/classifier.py category detection
helpdesk/cards.py      interactive cards: status, helpdesk form, ticket
helpdesk/store.py      Lark Base access, plus an in-memory store for tests
helpdesk/lark.py       Lark API client
helpdesk/config.py     settings and column names
tests/test_engine.py   scenario tests (routing, SLA, close)
tests/test_report.py   weekly report tests
tests/test_ws_client.py persistent connection adapter tests
helpdesk/ws_client.py  persistent connection (no public URL needed)
helpdesk/report.py     weekly management report
```
