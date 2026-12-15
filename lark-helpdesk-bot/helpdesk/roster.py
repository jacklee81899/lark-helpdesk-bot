"""
Read the manager's shift-schedule sheet and turn it into Roster rows.

The sheet lives outside the Base, in a wiki page, so the bot has to be a
collaborator on it (same as it is on the Base) before any of this works.

Two entry points:
  dump(client, path)  - write the raw grid to a file so its layout can be read
  sync(...)           - parse the grid and fill the Roster table
"""
import datetime as dt
import json
import logging
import re

from . import config
from .store import person_id
from .timeutil import TZ, day_start, next_day_start, now_ms

log = logging.getLogger("roster")


def _token(client):
    ss, kind = client.spreadsheet_token(config.ROSTER_WIKI_TOKEN)
    log.info("Roster sheet token %s (%s)", ss, kind or "direct")
    return ss


def dump(client, path="roster_dump.json"):
    """Save every tab's first 300 rows so the layout can be inspected offline."""
    ss = _token(client)
    sheets = client.sheets_of(ss)
    out = {"spreadsheet_token": ss, "fetched_at": dt.datetime.now().isoformat(timespec="seconds"),
           "sheets": [], "wanted_sheet_id": config.ROSTER_SHEET_ID}
    for sh in sheets:
        sid = sh.get("sheet_id")
        entry = {"sheet_id": sid, "title": sh.get("title"),
                 "rows": (sh.get("grid_properties") or {}).get("row_count"),
                 "cols": (sh.get("grid_properties") or {}).get("column_count")}
        try:
            entry["values"] = client.sheet_values(ss, sid)
        except Exception as e:                      # one bad tab must not kill the dump
            entry["error"] = str(e)
        out["sheets"].append(entry)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    return out


def summary(out):
    """One-line-per-tab description, short enough for a Lark message."""
    lines = [f"Sheet {out['spreadsheet_token']} - {len(out['sheets'])} tab(s):"]
    for sh in out["sheets"]:
        n = len(sh.get("values") or [])
        mark = "  <- the one in your link" if sh["sheet_id"] == out.get("wanted_sheet_id") else ""
        if sh.get("error"):
            lines.append(f"- {sh['title']} ({sh['sheet_id']}): {sh['error'][:80]}{mark}")
        else:
            lines.append(f"- {sh['title']} ({sh['sheet_id']}): {n} rows read{mark}")
    lines.append("\nSaved to roster_dump.json next to app.py.")
    return "\n\n".join(lines)


# --------------------------------------------------------------- parsing
# The sheet repeats a block per week:
#   row 0: Name/Date | Team | Monday | Tuesday | ... | Sunday
#   row 1:           |      | 2 November | 3 November | ...
#   rows: person | team | shift or code per day
MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], 1)}

SHIFT = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})")
DATE_CELL = re.compile(r"^\s*(\d{1,2})\s+([A-Za-z]+)")
TITLE_YEAR = re.compile(r"(\d{2})\s*$")


def _cell(row, i):
    """Sheet cells come back as strings, nulls, or lists of rich-text bits."""
    if i >= len(row):
        return ""
    c = row[i]
    if c is None:
        return ""
    if isinstance(c, str):
        return c.strip()
    if isinstance(c, dict):
        return str(c.get("text", "")).strip()
    if isinstance(c, list):
        out = []
        for part in c:
            out.append(str(part.get("text", "")) if isinstance(part, dict) else str(part))
        return " ".join(out).strip()
    return str(c).strip()


def _year_of(title):
    m = TITLE_YEAR.search(title or "")
    return 2000 + int(m.group(1)) if m else dt.date.today().year


def parse_month(values, title):
    """Turn one month tab into [{name, team, date, start, end, code}].

    start/end are datetime.time or None. A shift ending 00:00 runs to
    midnight, so it is recorded as the end of that day.
    """
    year = _year_of(title)
    out, dates = [], {}
    for row in values:
        name, team = _cell(row, 0), _cell(row, 1)
        if name == "Name/Date":
            dates = {}
            continue
        if not name and not team:
            # the date row that follows each header
            found = {}
            for col in range(2, 9):
                m = DATE_CELL.match(_cell(row, col))
                if m and m.group(2).lower() in MONTHS:
                    month = MONTHS[m.group(2).lower()]
                    y = year + 1 if (month == 1 and title.lower().startswith("dec")) else year
                    found[col] = dt.date(y, month, int(m.group(1)))
            if found:
                dates = found
            continue
        if not dates or not team or team == "Team":
            continue
        for col, day in dates.items():
            raw = _cell(row, col)
            if not raw:
                continue
            m = SHIFT.match(raw)
            start = end = None
            code = ""
            if m:
                sh, sm, eh, em = (int(g) for g in m.groups())
                start = dt.time(sh % 24, sm)
                end = dt.time(eh % 24, em)
                extra = raw[m.end():].strip(" ()")
                code = extra or "Shift"
            else:
                code = raw
            out.append({"name": name, "team": team, "date": day,
                        "start": start, "end": end, "code": code,
                        "ends_midnight": bool(m) and int(m.group(3)) % 24 == 0})
    return out


def ms(day, t, next_day=False):
    """Local wall-clock time on that date, as epoch ms."""
    base = dt.datetime.combine(day, t or dt.time(0, 0), tzinfo=TZ)
    if next_day:
        base += dt.timedelta(days=1)
    return int(base.timestamp() * 1000)


def on_duty_today(store, agent_name_of, exclude_id=None):
    """Who the schedule says is working today, newest roster rows only.

    Returns [] when the Roster table is empty or unreachable, so callers
    degrade to a plain message rather than claiming nobody is on.
    """
    try:
        d0, d1 = day_start(now_ms()), next_day_start(now_ms())
        rows = store.roster_between(d0, d1)
    except Exception as e:
        log.warning("Could not read the Roster table: %s", e)
        return []
    names = []
    for r in rows:
        oid = person_id(r["fields"].get(config.FIELDS["roster_agent"]))
        if not oid or oid == exclude_id:
            continue
        name = agent_name_of(oid) or ""
        if name and name.lower() not in config.ROSTER_EXCLUDE and name not in names:
            names.append(name)
    return names


def mc_message(who, covering):
    """The MC notice, naming whoever the schedule says is on the same day."""
    if not covering:
        return f"{who} MC today, need other team member to cover."
    if len(covering) == 1:
        names = covering[0]
    else:
        names = ", ".join(covering[:-1]) + " or " + covering[-1]
    return f"{who} MC today, would appreciate {names} to cover."


def name_keys(name):
    """Every spelling of a name that means the same person.

    The sheet writes "DanNy Goh" one month and "Goh Dan Ny" the next:
    the same words, re-spaced and with the surname moved. Rotating the
    words covers that, while still refusing to match two different people.
    """
    words = re.findall(r"[a-z]+", (name or "").lower())
    if not words:
        return set()
    joined = "".join(words)
    keys = {joined}
    # one letter run, re-split: "dannygoh" also reads as "goh" + "danny"
    for i in range(1, len(joined)):
        keys.add(joined[i:] + joined[:i])
    return keys


def match_agent(name, lookup):
    """lookup: {name_key: open_id}. Exact spelling first, then a rotation."""
    direct = lookup.get("".join(re.findall(r"[a-z]+", (name or "").lower())))
    if direct:
        return direct
    hits = {lookup[k] for k in name_keys(name) if k in lookup}
    return hits.pop() if len(hits) == 1 else None


# --------------------------------------------------------------- syncing
def sync(client, store, agents_by_name, days_back=14, days_forward=45):
    """Read every tab and make the Roster table match the sheet.

    Only people who exist in the Agents table are written - the Roster's
    Agent column is a Person field, so an unmatched name has no id to put
    in it. Names are matched case-insensitively, because the sheet writes
    "DanNy Goh" where the Agents table has "Danny Goh".

    The sheet is the source of truth for the window it covers:
      * a changed day is updated (a shift that becomes AL loses its hours),
      * an unchanged day is not written again,
      * a day that is no longer on the sheet (a removed shift, someone who
        has left) is deleted from the Roster.
    """
    from .store import person

    ss = _token(client)
    today = dt.date.today()
    lo, hi = today - dt.timedelta(days=days_back), today + dt.timedelta(days=days_forward)
    lookup = {}
    left = {}                                # open_id -> first day no longer working
    for n, oid in agents_by_name.items():
        if n:
            lookup["".join(re.findall(r"[a-z]+", n.lower()))] = oid
            since = config.resigned_since_ms(n)
            if since is not None:
                left[oid] = since

    if hasattr(store, "roster_snapshot"):
        snap = store.roster_snapshot()       # one read: ids and current values
    else:
        snap = {k: (rid, None) for k, rid in store.roster_index().items()}
    index = {k: v[0] for k, v in snap.items()}
    written = changed = skipped = 0
    unmatched, seen, tab_errors = set(), set(), 0
    for sh in client.sheets_of(ss):
        title = sh.get("title") or ""
        if "public holiday" in title.lower():
            continue
        try:
            values = client.sheet_values(ss, sh.get("sheet_id"))
        except Exception as e:
            log.warning("could not read tab %s: %s", title, e)
            tab_errors += 1
            continue
        for row in parse_month(values, title):
            if not (lo <= row["date"] <= hi):
                continue
            name = row["name"]
            if config.ROSTER_ALIASES.get(name.strip().lower(),
                                         name.strip().lower()) in config.ROSTER_EXCLUDE:
                continue
            alias = config.ROSTER_ALIASES.get(name.strip().lower(), name)
            oid = match_agent(alias, lookup)
            if not oid:
                unmatched.add(f"{name} ({row['team']})")
                skipped += 1
                continue
            if oid in left and ms(row["date"], dt.time(0, 0)) >= left[oid]:
                continue                     # has left: no shifts from then on
            key = f"{oid}|{row['date'].isoformat()}"
            fields = {config.FIELDS["roster_agent"]: person(oid),
                      config.FIELDS["roster_date"]: ms(row["date"], dt.time(0, 0)),
                      config.FIELDS["roster_code"]: row["code"],
                      config.FIELDS["roster_start"]: None,
                      config.FIELDS["roster_end"]: None}
            if row["start"] and row["end"]:
                fields[config.FIELDS["roster_start"]] = ms(row["date"], row["start"])
                fields[config.FIELDS["roster_end"]] = ms(row["date"], row["end"],
                                                         next_day=row["ends_midnight"])
            existing = snap.get(key, (None, None))[1]
            if store.write_roster(key, fields, index, existing) is not None:
                changed += 1
            seen.add(key)
            written += 1

    # Days in the window the sheet no longer has: take them out.
    stale = []
    in_window = 0
    for key, (rid, _f) in snap.items():
        try:
            day = dt.date.fromisoformat(str(key).split("|", 1)[1])
        except (IndexError, ValueError):
            continue                         # a row typed by hand: leave it
        if lo <= day <= hi:
            in_window += 1
            if key not in seen:
                stale.append(rid)
    removed = 0
    if stale and (tab_errors or not written or len(stale) > max(10, in_window // 2)):
        # A tab failed to load, or half the schedule vanished at once: more
        # likely a read problem than a real change, so delete nothing.
        log.warning("Roster: %d day(s) no longer on the sheet were NOT removed "
                    "(tab errors: %d, days read: %d) - check the schedule file",
                    len(stale), tab_errors, written)
    else:
        for rid in stale:
            try:
                store.delete_roster(rid)
                removed += 1
            except Exception as e:
                log.warning("could not remove roster row %s: %s", rid, e)
    return {"written": written, "changed": changed, "removed": removed,
            "skipped": skipped, "unmatched": sorted(unmatched), "from": lo, "to": hi}


def sync_summary(out):
    lines = [f"Roster updated: {out['written']} shift day(s) on the sheet "
             f"({out['from']:%d %b} to {out['to']:%d %b}), "
             f"{out.get('changed', 0)} changed, {out.get('removed', 0)} removed."]
    if out["unmatched"]:
        lines.append("Not written, because these names are not in the Agents table:\n"
                     + "\n".join(f"  - {n}" for n in out["unmatched"]))
    return "\n\n".join(lines)
