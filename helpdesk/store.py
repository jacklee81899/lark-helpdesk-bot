"""
Data access for the helpdesk. Lark Base is the single source of truth, so
the bot can restart at any time without losing state.

BaseStore   -> real Lark Base tables (production)
MemoryStore -> in-memory tables (tests / local dry runs)

Records are returned as {"record_id": str, "fields": {name: value}} with
values normalised: text -> str, person -> [{"id": open_id, "name": ..}],
date -> int (ms), number -> int/float.
"""
import itertools
import logging
import threading

from . import config
from .config import F, S
from .lark import LarkError

log = logging.getLogger("helpdesk.store")


def _seg_text(seg):
    """Text of one rich-text piece. @mentions and links can come back from
    Lark Base with "text": None, so fall back to the name or link."""
    for key in ("text", "name", "link"):
        val = seg.get(key)
        if val:
            return val if isinstance(val, str) else str(val)
    return ""


def _norm(v):
    if isinstance(v, list) and v and isinstance(v[0], dict) and "text" in v[0] and "id" not in v[0]:
        return "".join(_seg_text(seg) for seg in v)                # rich text
    if isinstance(v, dict) and "value" in v and isinstance(v["value"], list):
        return _norm(v["value"])                                    # lookup / formula
    return v


def _norm_rec(rec):
    return {"record_id": rec["record_id"],
            "fields": {k: _norm(v) for k, v in (rec.get("fields") or {}).items()}}


def person_id(value):
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return value[0].get("id")
    return None


def person(open_id):
    return [{"id": open_id}] if open_id else None


def roster_same(have, want):
    """Does the Roster row already hold these values? Person cells compare
    by id, and an empty cell equals None."""
    for k, v in want.items():
        h = have.get(k)
        if isinstance(v, list) or isinstance(h, list):
            if person_id(h) != person_id(v):
                return False
        elif (h in (None, "") and v in (None, "")):
            continue
        elif h != v:
            return False
    return True


class BaseStore:
    def __init__(self, client):
        self.c = client

    # tickets
    def create_ticket(self, fields):
        rec = self.c.create_record(config.TABLE_TICKETS, _clean(fields))
        # re-read so the Auto Number "Ticket No." is populated
        return _norm_rec(self.c.get_record(config.TABLE_TICKETS, rec["record_id"]))

    def update_ticket(self, rid, fields):
        # keep_none: a None here means "empty this cell", not "skip it".
        return _norm_rec(self.c.update_record(
            config.TABLE_TICKETS, rid, _clean(fields, keep_none=True)))

    def get_ticket(self, rid):
        return _norm_rec(self.c.get_record(config.TABLE_TICKETS, rid))

    def all_tickets(self):
        return [_norm_rec(r) for r in self.c.search_records(config.TABLE_TICKETS)]

    def open_tickets(self):
        conds = [{"field_name": F["status"], "operator": "is", "value": [s]} for s in S.OPEN]
        try:
            return [_norm_rec(r) for r in self.c.search_records(config.TABLE_TICKETS, conds, "or")]
        except LarkError as e:
            log.warning("status filter rejected (%s); filtering locally instead", e)
            rows = [_norm_rec(r) for r in self.c.search_records(config.TABLE_TICKETS)]
            return [r for r in rows if r["fields"].get(F["status"]) in S.OPEN]

    def unprocessed_tickets(self):
        conds = [{"field_name": F["status"], "operator": "isEmpty", "value": []}]
        return [_norm_rec(r) for r in self.c.search_records(config.TABLE_TICKETS, conds)]

    def find_ticket_by_no(self, ticket_no):
        conds = [{"field_name": F["ticket_no"], "operator": "is", "value": [ticket_no]}]
        hits = self.c.search_records(config.TABLE_TICKETS, conds)
        return _norm_rec(hits[0]) if hits else None

    def find_ticket_by_message(self, message_id):
        conds = [{"field_name": F["message_id"], "operator": "is", "value": [message_id]},
                 {"field_name": F["card_msg_id"], "operator": "is", "value": [message_id]}]
        hits = self.c.search_records(config.TABLE_TICKETS, conds, "or")
        return _norm_rec(hits[0]) if hits else None

    def tickets_with_message(self, message_id):
        conds = [{"field_name": F["message_id"], "operator": "is", "value": [message_id]}]
        return [_norm_rec(r) for r in self.c.search_records(config.TABLE_TICKETS, conds)]

    def delete_ticket(self, rid):
        self.c._http("DELETE", f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}"
                               f"/tables/{config.TABLE_TICKETS}/records/{rid}")

    def tickets_since(self, since_ms):
        conds = [{"field_name": F["created_at"], "operator": "isGreater",
                  "value": ["ExactDate", str(since_ms - 86400000)]}]
        rows = [_norm_rec(r) for r in self.c.search_records(config.TABLE_TICKETS, conds)]
        return [r for r in rows if (r["fields"].get(F["created_at"]) or 0) >= since_ms]

    def ensure_select_options(self, field_name, wanted):
        """Add any option the bot writes that a single-select column lacks.

        Lark rejects the whole record if you write an option that does not
        exist, so this runs at startup rather than failing mid-ticket.
        """
        base = (f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}"
                f"/tables/{config.TABLE_TICKETS}/fields")
        data = self.c._http("GET", base, query={"page_size": 100})
        field = next((f for f in (data.get("items") or [])
                      if f.get("field_name") == field_name), None)
        if not field or field.get("type") not in (3, 4):   # single / multi select only
            return []
        options = (field.get("property") or {}).get("options") or []
        missing = [w for w in wanted if w not in {o.get("name") for o in options}]
        if missing:
            self.c._http("PUT", f"{base}/{field['field_id']}",
                         {"field_name": field_name, "type": field.get("type"),
                          "property": {"options": options + [{"name": m} for m in missing]}})
        return missing

    def ensure_status_options(self, wanted):
        """Add any status the bot uses that the Ticket Status column is missing."""
        return self.ensure_select_options(F["status"], wanted)

    # agents
    # ---- Teams reply staging -------------------------------------------
    # The Lark receiver workflow drops one row per thread reply here. The bot
    # matches each row to its ticket, then ticks Processed. Without the table
    # configured these are no-ops, so the rest of the bot is unaffected.
    def teams_replies(self):
        if not config.TABLE_TEAMS_REPLIES:
            return []
        rows = [_norm_rec(r)
                for r in self.c.search_records(config.TABLE_TEAMS_REPLIES)]
        return [r for r in rows
                if not r["fields"].get(config.RF["processed"])]

    def mark_teams_reply(self, rid):
        if not config.TABLE_TEAMS_REPLIES:
            return None
        return _norm_rec(self.c.update_record(
            config.TABLE_TEAMS_REPLIES, rid, {config.RF["processed"]: True}))

    def agents(self):
        return [_norm_rec(r) for r in self.c.search_records(config.TABLE_AGENTS)]

    def update_agent(self, rid, fields):
        return _norm_rec(self.c.update_record(config.TABLE_AGENTS, rid, _clean(fields)))

    # status log
    # Optional: without TABLE_STATUS_LOG the bot still works and still shows
    # Online/Break/Offline on the agent, it just cannot add up online hours.
    def create_log(self, fields):
        if not config.TABLE_STATUS_LOG:
            return None
        return _norm_rec(self.c.create_record(config.TABLE_STATUS_LOG, _clean(fields)))

    def update_log(self, rid, fields):
        if not config.TABLE_STATUS_LOG:
            return None
        return _norm_rec(self.c.update_record(config.TABLE_STATUS_LOG, rid, _clean(fields)))

    def open_logs(self):
        if not config.TABLE_STATUS_LOG:
            return []
        conds = [{"field_name": F["log_end"], "operator": "isEmpty", "value": []}]
        return [_norm_rec(r) for r in self.c.search_records(config.TABLE_STATUS_LOG, conds)]

    def logs_between(self, start_ms, end_ms):
        if not config.TABLE_STATUS_LOG:
            return []
        conds = [{"field_name": F["log_start"], "operator": "isGreater",
                  "value": ["ExactDate", str(start_ms - 2 * 86400000)]}]
        rows = [_norm_rec(r) for r in self.c.search_records(config.TABLE_STATUS_LOG, conds)]
        return [r for r in rows if (r["fields"].get(F["log_start"]) or 0) < end_ms]

    # roster / attendance
    def roster_between(self, start_ms, end_ms):
        if not config.TABLE_ROSTER:
            return []
        rows = [_norm_rec(r) for r in self.c.search_records(config.TABLE_ROSTER)]
        return [r for r in rows if start_ms <= (r["fields"].get(F["roster_start"]) or 0) < end_ms]

    def roster_index(self):
        """{key: record_id} for every Roster row, in one read.

        A sync writes ~100 days at a time; looking each one up separately
        meant two API calls per day and a sync that took minutes.
        """
        if not config.TABLE_ROSTER:
            return {}
        out = {}
        for r in self.c.search_records(config.TABLE_ROSTER):
            rec = _norm_rec(r)
            key = rec["fields"].get(F["roster_key"])
            if key:
                out[str(key)] = rec["record_id"]
        return out

    def roster_snapshot(self):
        """{key: (record_id, fields)} for every keyed Roster row, in one read."""
        if not config.TABLE_ROSTER:
            return {}
        out = {}
        for r in self.c.search_records(config.TABLE_ROSTER):
            rec = _norm_rec(r)
            key = rec["fields"].get(F["roster_key"])
            if key:
                out[str(key)] = (rec["record_id"], rec["fields"])
        return out

    def write_roster(self, key, fields, index, existing=None):
        """Create or update one roster day using a prefetched index.

        A None value empties the cell, so a day that changes from a shift to
        AL / OFF loses its old start and end. Returns None when the row
        already says exactly this (nothing is written)."""
        if not config.TABLE_ROSTER:
            return None
        rid = index.get(key)
        if rid:
            if existing is not None and roster_same(existing, fields):
                return None
            return self.c.update_record(config.TABLE_ROSTER, rid,
                                        _clean({**fields, F["roster_key"]: key}, keep_none=True))
        rec = self.c.create_record(config.TABLE_ROSTER, _clean({**fields, F["roster_key"]: key}))
        index[key] = rec.get("record_id")
        return rec

    def delete_roster(self, rid):
        self.c._http("DELETE", f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}"
                               f"/tables/{config.TABLE_ROSTER}/records/{rid}")

    # attendance rows (week labels, people who have left)
    def attendance_rows(self):
        if not config.TABLE_ATTENDANCE:
            return []
        return [_norm_rec(r) for r in self.c.search_records(config.TABLE_ATTENDANCE)]

    def update_attendance(self, rid, fields):
        return self.c.update_record(config.TABLE_ATTENDANCE, rid, _clean(fields))

    def delete_attendance(self, rid):
        self.c._http("DELETE", f"/open-apis/bitable/v1/apps/{config.BASE_APP_TOKEN}"
                               f"/tables/{config.TABLE_ATTENDANCE}/records/{rid}")

    def upsert_roster(self, key, fields):
        if not config.TABLE_ROSTER:
            return None
        conds = [{"field_name": F["roster_key"], "operator": "is", "value": [key]}]
        hits = self.c.search_records(config.TABLE_ROSTER, conds)
        fields = _clean({**fields, F["roster_key"]: key})
        if hits:
            return self.c.update_record(config.TABLE_ROSTER, hits[0]["record_id"], fields)
        return self.c.create_record(config.TABLE_ROSTER, fields)

    def upsert_attendance(self, key, fields):
        if not config.TABLE_ATTENDANCE:
            return None
        conds = [{"field_name": F["att_key"], "operator": "is", "value": [key]}]
        hits = self.c.search_records(config.TABLE_ATTENDANCE, conds)
        fields = _clean({**fields, F["att_key"]: key})
        if hits:
            return self.c.update_record(config.TABLE_ATTENDANCE, hits[0]["record_id"], fields)
        return self.c.create_record(config.TABLE_ATTENDANCE, fields)


def _clean(fields, keep_none=False):
    """Strip any column the Base calculates for itself.

    Lark rejects the whole record if a write touches a formula or auto-number
    column, so those are filtered out here rather than at every call site.

    On a create, a None is just noise and is dropped. On an update a None is
    how a column is emptied, so keep_none must be set - dropping it there
    silently turns "clear this cell" into a write of nothing at all.
    """
    return {k: v for k, v in fields.items()
            if (keep_none or v is not None)
            and k not in config.READ_ONLY_FIELDS}


class MemoryStore:
    """Same interface as BaseStore, kept in memory. Used by the tests."""

    def __init__(self):
        self.tables = {"tickets": {}, "agents": {}, "logs": {}, "roster": {},
                       "att": {}, "replies": {}}
        self._ids = itertools.count(1)
        self._ticket_no = itertools.count(1)
        self._lock = threading.Lock()

    def _new(self, table, fields):
        rid = f"rec{next(self._ids)}"
        self.tables[table][rid] = dict(_clean(fields))
        return {"record_id": rid, "fields": self.tables[table][rid]}

    def _upd(self, table, rid, fields):
        for k, v in fields.items():
            if v is None:
                self.tables[table][rid].pop(k, None)
            else:
                self.tables[table][rid][k] = v
        return {"record_id": rid, "fields": self.tables[table][rid]}

    def _all(self, table):
        return [{"record_id": k, "fields": v} for k, v in self.tables[table].items()]

    def add_teams_reply(self, fields):
        return self._new("replies", fields)

    def teams_replies(self):
        return [r for r in self._all("replies")
                if not r["fields"].get(config.RF["processed"])]

    def mark_teams_reply(self, rid):
        return self._upd("replies", rid, {config.RF["processed"]: True})

    def create_ticket(self, fields):
        rec = self._new("tickets", fields)
        rec["fields"][F["ticket_no"]] = f"TS-{next(self._ticket_no):06d}"
        return rec

    def update_ticket(self, rid, fields): return self._upd("tickets", rid, fields)
    def get_ticket(self, rid): return {"record_id": rid, "fields": self.tables["tickets"][rid]}
    def all_tickets(self): return self._all("tickets")

    def open_tickets(self): return [r for r in self._all("tickets") if r["fields"].get(F["status"]) in S.OPEN]
    def unprocessed_tickets(self): return [r for r in self._all("tickets") if not r["fields"].get(F["status"])]

    def find_ticket_by_no(self, ticket_no):
        for rid, f in self.tables["tickets"].items():
            if f.get(F["ticket_no"]) == ticket_no:
                return {"record_id": rid, "fields": f}
        return None

    def find_ticket_by_message(self, mid):
        for r in self._all("tickets"):
            if mid and mid in (r["fields"].get(F["message_id"]), r["fields"].get(F["card_msg_id"])):
                return r
        return None

    def tickets_with_message(self, mid):
        return [r for r in self._all("tickets") if mid and r["fields"].get(F["message_id"]) == mid]

    def delete_ticket(self, rid):
        self.tables["tickets"].pop(rid, None)

    def tickets_since(self, since_ms):
        return [r for r in self._all("tickets") if (r["fields"].get(F["created_at"]) or 0) >= since_ms]

    def agents(self): return self._all("agents")
    def update_agent(self, rid, fields): return self._upd("agents", rid, fields)
    def add_agent(self, open_id, name, status=config.AgentStatus.OFFLINE):
        return self._new("agents", {F["agent"]: person(open_id), F["agent_name"]: name,
                                    F["agent_status"]: status})

    def create_log(self, fields): return self._new("logs", fields)
    def update_log(self, rid, fields): return self._upd("logs", rid, fields)
    def open_logs(self): return [r for r in self._all("logs") if not r["fields"].get(F["log_end"])]

    def logs_between(self, start_ms, end_ms):
        return [r for r in self._all("logs") if (r["fields"].get(F["log_start"]) or 0) < end_ms]

    def roster_index(self):
        return {f.get(F["roster_key"]): rid
                for rid, f in self.tables.get("roster", {}).items() if f.get(F["roster_key"])}

    def roster_snapshot(self):
        return {f.get(F["roster_key"]): (rid, dict(f))
                for rid, f in self.tables.get("roster", {}).items() if f.get(F["roster_key"])}

    def delete_roster(self, rid):
        self.tables["roster"].pop(rid, None)

    def attendance_rows(self):
        return [{"record_id": k, "fields": f} for k, f in self.tables["att"].items()]

    def update_attendance(self, rid, fields):
        self.tables["att"][rid].update(fields)

    def delete_attendance(self, rid):
        self.tables["att"].pop(rid, None)

    def write_roster(self, key, fields, index, existing=None):
        rid = index.get(key)
        fields = {**fields, F["roster_key"]: key}
        if rid:
            if existing is not None and roster_same(existing, fields):
                return None
            return self._upd("roster", rid, fields)
        rec = self._new("roster", fields)
        index[key] = rec["record_id"]
        return rec

    def roster_between(self, start_ms, end_ms):
        return [r for r in self._all("roster")
                if start_ms <= (r["fields"].get(F["roster_start"]) or 0) < end_ms]

    def add_roster(self, open_id, start_ms, end_ms):
        return self._new("roster", {F["roster_agent"]: person(open_id),
                                    F["roster_start"]: start_ms, F["roster_end"]: end_ms})

    def upsert_attendance(self, key, fields):
        self.tables["att"][key] = {**fields, F["att_key"]: key}
        return self.tables["att"][key]
