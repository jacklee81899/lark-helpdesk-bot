"""The reply feed stamps the real Teams reply time in the subject."""
import datetime

from helpdesk import config


def _ms(y, mo, d, h, mi, s=0):
    return int(datetime.datetime(y, mo, d, h, mi, s,
                                 tzinfo=datetime.timezone.utc).timestamp() * 1000)


def test_no_stamp_returns_none():
    assert config.reply_time("[Teams-Reply] 1795669594475") is None
    assert config.reply_time("") is None
    assert config.reply_time(None) is None


def test_stamp_is_read_as_utc():
    subject = "[Teams-Reply] 1795669594475 2026-11-26T09:12:33Z"
    assert config.reply_time(subject) == _ms(2026, 11, 26, 9, 12, 33)


def test_seconds_are_optional():
    assert config.reply_time("[Teams-Reply] 1 2026-11-26T09:12Z") == \
        _ms(2026, 11, 26, 9, 12)


def test_thread_id_still_wins_over_the_date():
    # Every group in the date is shorter than six digits, so the thread id
    # remains the first long run in the subject.
    subject = "[Teams-Reply] 1795669594475 2026-11-26T09:12:33Z"
    assert config.reply_thread_key(subject) == "1795669594475"


def test_bad_date_is_ignored():
    assert config.reply_time("[Teams-Reply] 1 2026-13-45T09:12:33Z") is None
