"""
Minimal Lark Open Platform client (standard library only).

Covers: tenant token, sending/replying to messages and cards, chat info,
user info, and Lark Base (Bitable) record CRUD/search.
"""
import json
import threading
import time
import urllib.error
import urllib.request

from . import config


class LarkError(Exception):
    pass


class LarkClient:
    def __init__(self, domain=None, app_id=None, app_secret=None):
        self.domain = (domain or config.LARK_DOMAIN).rstrip("/")
        self.app_id = app_id or config.APP_ID
        self.app_secret = app_secret or config.APP_SECRET
        self._token = None
        self._token_exp = 0
        self._lock = threading.Lock()

    # ------------------------------------------------------------ http
    def _http(self, method, path, body=None, auth=True, query=None):
        url = self.domain + path
        if query:
            url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in query.items())
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json; charset=utf-8")
        if auth:
            req.add_header("Authorization", "Bearer " + self.token())
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    out = json.loads(resp.read().decode() or "{}")
                # Lark Base turns some writes down with a bare "Fail" or a
                # write conflict when many arrive at once; a moment later
                # the same write goes through.
                if out.get("code") in (1254002, 1254291, 1254607) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except urllib.error.HTTPError as e:
                payload = e.read().decode(errors="replace")
                if e.code in (429, 500, 502, 503) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise LarkError(f"{method} {path} -> HTTP {e.code}: {payload}")
        if out.get("code", 0) != 0:
            raise LarkError(f"{method} {path} -> {out.get('code')}: {out.get('msg')}")
        return out.get("data", out)

    def token(self):
        with self._lock:
            if self._token and time.time() < self._token_exp - 120:
                return self._token
            out = self._http("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                             {"app_id": self.app_id, "app_secret": self.app_secret}, auth=False)
            self._token = out["tenant_access_token"]
            self._token_exp = time.time() + int(out.get("expire", 7200))
            return self._token

    # ------------------------------------------------------------ bot / im
    def bot_info(self):
        return self._http("GET", "/open-apis/bot/v3/info").get("bot", {})

    def send(self, receive_id, msg_type, content, id_type="chat_id"):
        return self._http("POST", "/open-apis/im/v1/messages",
                          {"receive_id": receive_id, "msg_type": msg_type,
                           "content": json.dumps(content, ensure_ascii=False)},
                          query={"receive_id_type": id_type})

    def send_text(self, receive_id, text, id_type="chat_id"):
        return self.send(receive_id, "text", {"text": text}, id_type)

    def send_card(self, receive_id, card, id_type="chat_id"):
        return self.send(receive_id, "interactive", card, id_type)

    def reply(self, message_id, msg_type, content, in_thread=True):
        return self._http("POST", f"/open-apis/im/v1/messages/{message_id}/reply",
                          {"msg_type": msg_type, "content": json.dumps(content, ensure_ascii=False),
                           "reply_in_thread": in_thread})

    def reply_text(self, message_id, text, in_thread=True):
        return self.reply(message_id, "text", {"text": text}, in_thread)

    def reply_card(self, message_id, card, in_thread=True):
        return self.reply(message_id, "interactive", card, in_thread)

    def update_card(self, message_id, card):
        return self._http("PATCH", f"/open-apis/im/v1/messages/{message_id}",
                          {"content": json.dumps(card, ensure_ascii=False)})

    def delete_message(self, message_id):
        return self._http("DELETE", f"/open-apis/im/v1/messages/{message_id}")

    def urgent_app(self, message_id, open_ids):
        """Buzz: rings and pops up for the people listed, even when the chat
        is muted. Needs the im:message.urgent permission on the app."""
        return self._http("PATCH", f"/open-apis/im/v1/messages/{message_id}/urgent_app",
                          {"user_id_list": list(open_ids)}, query={"user_id_type": "open_id"})

    def chat_name(self, chat_id):
        try:
            return self._http("GET", f"/open-apis/im/v1/chats/{chat_id}").get("name", "")
        except LarkError:
            return ""

    def user_name(self, open_id):
        try:
            u = self._http("GET", f"/open-apis/contact/v3/users/{open_id}",
                           query={"user_id_type": "open_id"}).get("user", {})
            return u.get("name") or u.get("en_name") or ""
        except LarkError:
            return ""


    def chat_member_names(self, chat_id):
        """{open_id: name} for everyone in the group. Works for people the
        company directory will not show the app (brokers, other tenants),
        as long as the bot is in the group. Needs im:chat.members:read."""
        out, token = {}, None
        while True:
            q = {"member_id_type": "open_id", "page_size": 100}
            if token:
                q["page_token"] = token
            data = self._http("GET", f"/open-apis/im/v1/chats/{chat_id}/members", query=q)
            for m in data.get("items") or []:
                if m.get("member_id") and m.get("name"):
                    out[m["member_id"]] = m["name"]
            if not data.get("has_more") or not data.get("page_token"):
                return out
            token = data["page_token"]

    # ------------------------------------------------------------ approval
    # Needs approval:task:list_by_user (to-do / CC lists), approval:approval:readonly
    # (details and comments) and approval:approval (to post a comment).
    def approval_tasks(self, open_id, topic, page_size=50):
        """One person's approval list. topic: 1 to do, 2 done, 17 CC unread,
        18 CC read. Only the newest page is read: older items are history."""
        data = self._http("GET", "/open-apis/approval/v4/tasks/query",
                          query={"page_size": page_size, "user_id": open_id,
                                 "topic": topic, "user_id_type": "open_id"})
        return data.get("tasks") or []

    def approval_instance(self, instance_code):
        return self._http("GET", f"/open-apis/approval/v4/instances/{instance_code}",
                          query={"user_id_type": "open_id"})

    def approval_comment(self, instance_code, open_id, text):
        """Post a comment on the approval as this person. Returns its id."""
        data = self._http("POST", f"/open-apis/approval/v4/instances/{instance_code}/comments",
                          {"content": json.dumps({"text": text, "files": []}, ensure_ascii=False)},
                          query={"user_id_type": "open_id", "user_id": open_id})
        return data.get("comment_id") or data.get("id")

    # ------------------------------------------------------------ docs / sheets
    def wiki_node(self, wiki_token):
        """Resolve a /wiki/<token> link to the real document it wraps."""
        out = self._http("GET", "/open-apis/wiki/v2/spaces/get_node",
                         query={"token": wiki_token, "obj_type": "wiki"})
        return out.get("node", {})

    def spreadsheet_token(self, token):
        """Accept either a wiki token or a real spreadsheet token."""
        try:
            node = self.wiki_node(token)
            if node.get("obj_token"):
                return node["obj_token"], node.get("obj_type", "")
        except LarkError:
            pass
        return token, ""

    def sheets_of(self, ss_token):
        out = self._http("GET", f"/open-apis/sheets/v3/spreadsheets/{ss_token}/sheets/query")
        return out.get("sheets") or []

    def sheet_values(self, ss_token, sheet_id, cell_range="A1:AZ300"):
        """Raw grid for one tab. Returns a list of rows (lists of cells)."""
        path = f"/open-apis/sheets/v2/spreadsheets/{ss_token}/values/{sheet_id}!{cell_range}"
        out = self._http("GET", path)
        return (out.get("valueRange") or {}).get("values") or []

    # ------------------------------------------------------------ base (bitable)
    def _tpath(self, table_id, suffix=""):
        return f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}/tables/{table_id}/records{suffix}"

    def create_record(self, table_id, fields):
        return self._http("POST", self._tpath(table_id), {"fields": fields})["record"]

    def update_record(self, table_id, record_id, fields):
        return self._http("PUT", self._tpath(table_id, f"/{record_id}"), {"fields": fields})["record"]

    def get_record(self, table_id, record_id):
        return self._http("GET", self._tpath(table_id, f"/{record_id}"))["record"]

    def search_records(self, table_id, conditions=None, conjunction="and", sort=None):
        """conditions: [{"field_name": .., "operator": "is", "value": [..]}]"""
        body = {"automatic_fields": False}
        if conditions:
            body["filter"] = {"conjunction": conjunction, "conditions": conditions}
        if sort:
            body["sort"] = sort
        items, page_token = [], None
        while True:
            q = {"page_size": 500}
            if page_token:
                q["page_token"] = page_token
            out = self._http("POST", self._tpath(table_id, "/search"), body, query=q)
            items.extend(out.get("items") or [])
            if not out.get("has_more"):
                return items
            page_token = out.get("page_token")


import urllib.parse  # noqa: E402  (used in _http)
