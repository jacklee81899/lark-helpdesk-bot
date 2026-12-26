"""Tests for the persistent-connection adapter. Run with:  python -m pytest -q

The SDK is not installed here, so these use stand-in objects shaped like the
SDK's models (plain classes whose attributes mirror the event JSON).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helpdesk import ws_client


class Obj:
    """Stand-in for an SDK model object."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def sample_message_event():
    return Obj(
        header=Obj(event_id="evt_1", event_type="im.message.receive_v1"),
        event=Obj(
            sender=Obj(sender_type="user", sender_id=Obj(open_id="ou_alex")),
            message=Obj(message_id="om_1", chat_id="oc_test", chat_type="group",
                        message_type="text", content='{"text":"@bot check IB 123"}',
                        root_id=None, parent_id=None, create_time="1795512000000",
                        mentions=[Obj(key="@_user_1", id=Obj(open_id="ou_bot"), name="Trading Support En")]),
        ),
    )


def test_to_dict_rebuilds_the_event_json():
    event, event_id = ws_client._split(sample_message_event())
    assert event_id == "evt_1"
    assert event["sender"]["sender_id"]["open_id"] == "ou_alex"
    assert event["message"]["chat_id"] == "oc_test"
    assert event["message"]["mentions"][0]["id"]["open_id"] == "ou_bot"
    assert event["message"]["root_id"] is None


def test_to_dict_handles_plain_values_and_lists():
    assert ws_client.to_dict("x") == "x"
    assert ws_client.to_dict(None) is None
    assert ws_client.to_dict([Obj(a=1), Obj(a=2)]) == [{"a": 1}, {"a": 2}]
    assert ws_client.to_dict({"k": Obj(a=1)}) == {"k": {"a": 1}}


def test_to_dict_skips_private_attributes():
    o = Obj(a=1)
    o._internal = "hidden"
    assert ws_client.to_dict(o) == {"a": 1}


def test_split_accepts_an_event_without_a_wrapper():
    event, event_id = ws_client._split(Obj(sender=Obj(sender_type="user")))
    assert event["sender"]["sender_type"] == "user"
    assert event_id is None


def test_message_handler_gets_event_and_id():
    seen = []

    def on_message(event, event_id):
        seen.append((event["message"]["message_id"], event_id))

    event, event_id = ws_client._split(sample_message_event())
    on_message(event, event_id)
    assert seen == [("om_1", "evt_1")]


class FakeBuilder:
    """Mimics EventDispatcherHandler.builder() with only some methods present."""

    def __init__(self, *methods):
        self.calls = []
        for m in methods:
            setattr(self, m, self._make(m))

    def _make(self, name):
        def fn(*args):
            self.calls.append((name, args))
            return self
        return fn


def test_card_registration_prefers_the_dedicated_hook():
    b = FakeBuilder("register_p2_card_action_trigger", "register_p2_customized_event")
    out, ok = ws_client._register_card(b, print)
    assert ok and out is b
    assert b.calls == [("register_p2_card_action_trigger", (print,))]


def test_card_registration_falls_back_to_a_custom_event():
    b = FakeBuilder("register_p2_customized_event")
    out, ok = ws_client._register_card(b, print)
    assert ok
    assert b.calls == [("register_p2_customized_event", ("card.action.trigger", print))]


def test_card_registration_reports_when_no_hook_exists():
    b = FakeBuilder()
    out, ok = ws_client._register_card(b, print)
    assert ok is False and out is b


def test_start_explains_how_to_install_the_sdk(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_sdk(name, *a, **kw):
        if name == "lark_oapi":
            raise ImportError("no module")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_sdk)
    try:
        ws_client.start(lambda *_: None, lambda *_: None)
    except SystemExit as e:
        assert "pip install lark-oapi" in str(e)
    else:
        raise AssertionError("expected SystemExit")


class WithDomain:
    def __init__(self, app_id, app_secret, event_handler=None, domain="feishu", auto_reconnect=True):
        pass


class WithoutDomain:
    def __init__(self, app_id, app_secret, event_handler=None):
        pass


def test_domain_is_passed_when_the_sdk_accepts_it():
    assert ws_client._accepts(WithDomain, "domain") is True


def test_domain_is_skipped_on_sdk_versions_without_it():
    assert ws_client._accepts(WithoutDomain, "domain") is False


def test_accepts_survives_an_uninspectable_class():
    assert ws_client._accepts(object, "domain") is False


def test_read_only_columns_are_never_written():
    from helpdesk import config
    from helpdesk.store import _clean
    out = _clean({"Ticket Status": "Pending", "Ticket No.": "TS-1",
                  "Detected category": "IB", "SLA 30 min": "Met",
                  "First reply minutes": 5, "Assigned At": 123, "Empty": None})
    assert out == {"Ticket Status": "Pending", "Assigned At": 123}
    assert "Ticket No." in config.READ_ONLY_FIELDS
