"""
Persistent connection ("long connection") receiver for Lark events and card
callbacks.

With this mode the bot dials OUT to Lark over a WebSocket, so it needs no
public URL, no domain, no tunnel and no server. Any machine that is switched
on and has internet can run it.

This is the only part of the project that needs a third-party package:

    pip install lark-oapi

The SDK is used purely to receive events. Everything the bot SENDS still goes
through helpdesk/lark.py, so the rest of the code is unchanged.
"""
import logging

from . import config

log = logging.getLogger("helpdesk.ws")

INSTALL_HINT = (
    "The persistent connection needs Lark's official SDK.\n"
    "Install it with:   pip install lark-oapi\n"
    "Or switch back to the webhook mode by putting CONNECTION_MODE=http in .env "
    "(that mode needs a public HTTPS address)."
)


def to_dict(obj, _depth=0):
    """Turn an SDK model object into the plain dict shape the handlers expect.

    The SDK's models mirror the event JSON one-to-one, so a recursive walk of
    __dict__ gives back the original structure without naming every field.
    """
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if _depth > 12:                       # guard against cycles
        return None
    if isinstance(obj, (list, tuple)):
        return [to_dict(x, _depth + 1) for x in obj]
    if isinstance(obj, dict):
        return {k: to_dict(v, _depth + 1) for k, v in obj.items()}
    fields = getattr(obj, "__dict__", None)
    if not isinstance(fields, dict):
        return str(obj)
    return {k: to_dict(v, _depth + 1) for k, v in fields.items() if not k.startswith("_")}


def _split(data):
    """Return (event dict, event_id) for an SDK event object."""
    full = to_dict(data)
    if not isinstance(full, dict):
        return {}, None
    event = full.get("event")
    header = full.get("header") or {}
    if event is None:                     # some versions hand over the event itself
        event, header = full, full.get("header") or {}
    return (event or {}), (header or {}).get("event_id")


def _accepts(cls, name):
    """True when cls.__init__ takes a keyword argument called `name`."""
    try:
        import inspect
        return name in inspect.signature(cls.__init__).parameters
    except (TypeError, ValueError):
        return False


def _register_card(builder, fn):
    """Register the card-button callback. The method name varies by SDK version."""
    if hasattr(builder, "register_p2_card_action_trigger"):
        return builder.register_p2_card_action_trigger(fn), True
    for name in ("register_p2_customized_event", "register_p1_customized_event"):
        if hasattr(builder, name):
            return getattr(builder, name)("card.action.trigger", fn), True
    return builder, False


def start(on_message, on_card):
    """Open the connection and block, dispatching events until stopped.

    on_message(event_dict, event_id) and on_card(body_dict) are the app's own
    handlers, so the rules live in one place for both connection modes.
    """
    try:
        import lark_oapi as lark
    except ImportError:
        raise SystemExit(INSTALL_HINT)

    def _on_message(data):
        event, event_id = _split(data)
        try:
            on_message(event, event_id)
        except Exception:
            log.exception("message handling failed")

    def _on_card(data):
        event, _ = _split(data)
        try:
            # The handlers were written for the webhook payload, which wraps
            # the same event with a schema marker.
            on_card({"schema": "2.0", "event": event})
        except Exception:
            log.exception("card action failed")
        # Returning None leaves the little toast popup off; the button itself
        # has already done its work and the card is refreshed by the engine.
        return None

    builder = lark.EventDispatcherHandler.builder("", "")
    builder = builder.register_p2_im_message_receive_v1(_on_message)
    builder, card_ok = _register_card(builder, _on_card)
    if not card_ok:
        log.warning("This lark-oapi version exposes no card callback hook, so the "
                    "Online/Break/Offline and ticket buttons will not respond. "
                    "Try:  pip install -U lark-oapi")

    kwargs = {"event_handler": builder.build()}
    # The SDK defaults to the Feishu host, which rejects Lark credentials with
    # "Incorrect domain name". Send it to whichever host .env names.
    if _accepts(lark.ws.Client, "domain"):
        kwargs["domain"] = config.LARK_DOMAIN

    cli = lark.ws.Client(config.APP_ID, config.APP_SECRET, **kwargs)
    log.info("Opening persistent connection to Lark (no public URL needed)…")
    cli.start()        # blocks, reconnects on its own
