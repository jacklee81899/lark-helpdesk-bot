import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import config

TZ = ZoneInfo(config.TIMEZONE)

# Tests can replace this to simulate time passing.
_clock = {"fn": lambda: int(time.time() * 1000)}


def now_ms():
    return _clock["fn"]()


def set_clock(fn):
    _clock["fn"] = fn


def to_dt(ms):
    return datetime.fromtimestamp(ms / 1000, TZ)


def fmt(ms, pattern="%m/%d %H:%M"):
    return to_dt(ms).strftime(pattern) if ms else "-"


def day_start(ms):
    d = to_dt(ms)
    return int(datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp() * 1000)


def next_day_start(ms):
    d = to_dt(day_start(ms)) + timedelta(days=1, hours=3)   # +3h survives DST, then floor
    return day_start(int(d.timestamp() * 1000))


def minutes(start_ms, end_ms):
    return round((end_ms - start_ms) / 60000, 1)


def human_duration(minutes):
    """2703.07 -> '1d 21h 3m'. Easier to read than four digits of minutes."""
    try:
        total = int(round(float(minutes)))
    except (TypeError, ValueError):
        return None
    if total < 0:
        return None
    if total < 1:
        return "under a minute"
    days, rem = divmod(total, 1440)
    hours, mins = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins and not days:          # minutes stop mattering past a day
        parts.append(f"{mins}m")
    return " ".join(parts)


def business_minutes(start_ms, end_ms):
    """Minutes between two times that fall inside working hours.

    Monday to Friday, WORK_START_HOUR to WORK_END_HOUR. A question asked on
    Saturday starts its clock on Monday morning, so weekends never count
    against the SLA.
    """
    if not start_ms or not end_ms or end_ms <= start_ms:
        return 0.0
    begin, finish = to_dt(start_ms), to_dt(end_ms)
    day = begin.replace(hour=0, minute=0, second=0, microsecond=0)
    total = 0.0
    while day <= finish:
        if day.weekday() in config.WORK_DAYS:
            opens = day.replace(hour=config.WORK_START_HOUR)
            closes = (day + timedelta(days=1)) if config.WORK_END_HOUR >= 24 \
                else day.replace(hour=config.WORK_END_HOUR)
            lo, hi = max(opens, begin), min(closes, finish)
            if hi > lo:
                total += (hi - lo).total_seconds() / 60
        day += timedelta(days=1)
    return round(total, 1)


def parse_hhmm(text, ref_ms=None):
    """'10:48' or '1048' -> that time today. None if it isn't a time.

    A time later than now is read as yesterday, so '23:50' typed at 09:00
    means last night rather than tonight.
    """
    t = (text or "").strip().replace(".", ":")
    if ":" not in t and t.isdigit() and len(t) == 4:
        t = t[:2] + ":" + t[2:]
    try:
        hh, mm = (int(x) for x in t.split(":", 1))
    except (ValueError, TypeError):
        return None
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    ref = ref_ms or now_ms()
    d = to_dt(day_start(ref))
    stamp = int(d.replace(hour=hh, minute=mm).timestamp() * 1000)
    return stamp - 86400000 if stamp > ref else stamp
