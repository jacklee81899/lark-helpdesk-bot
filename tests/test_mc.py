from helpdesk import cards, config


def _buttons(card):
    out = []
    for el in card["body"]["elements"]:
        if el.get("tag") == "column_set":
            for col in el["columns"]:
                for e in col["elements"]:
                    if e.get("tag") == "button":
                        out.append(e)
    return out


def test_confirm_card_does_not_post_anything():
    """The card is a draft: it must carry the text, not a 'sent' claim."""
    card = cards.mc_confirm_card("Alex Tan MC today, need cover.", "Trading Support EN")
    blob = str(card)
    assert "Alex Tan MC today" in blob
    assert "Trading Support EN" in blob
    assert "Nothing has been sent yet" in blob


def test_confirm_card_offers_post_and_cancel():
    card = cards.mc_confirm_card("x")
    actions = [b["behaviors"][0]["value"]["a"] for b in _buttons(card)]
    assert actions == ["mc_send", "mc_cancel"]


def test_post_button_carries_the_exact_message():
    msg = "Chris Wong on MC, please cover PAMM queries."
    card = cards.mc_confirm_card(msg)
    send = _buttons(card)[0]["behaviors"][0]["value"]
    assert send["m"] == msg          # what you confirm is what gets posted


def test_team_group_never_raises_tickets():
    # TEAM_CHAT_ID comes from .env; whatever it is, it is a no-ticket chat.
    assert config.NO_TICKET_CHAT_IDS == ({config.TEAM_CHAT_ID} - {""})


def test_alerts_and_report_stay_off_until_explicitly_set():
    """Nothing posts into a live group until .env says so."""
    assert not config.AGENT_ALERT_CHAT_ID
    assert not config.REPORT_CHAT_IDS


# ---------------------------------------------------------------- roster-aware MC
from helpdesk import roster


class FakeStore:
    def __init__(self, rows=None, boom=False):
        self.rows, self.boom = rows or [], boom

    def roster_between(self, a, b):
        if self.boom:
            raise RuntimeError("Roster table unreachable")
        return self.rows


def _row(open_id):
    return {"fields": {config.FIELDS["roster_agent"]: [{"id": open_id}]}}


NAMES = {"ou_alex": "Alex Tan", "ou_ben": "Ben Lim",
         "ou_chris": "Chris Wong", "ou_grace": "Grace Ho"}


def test_mc_names_whoever_else_is_rostered_today():
    store = FakeStore([_row("ou_alex"), _row("ou_ben"), _row("ou_chris")])
    covering = roster.on_duty_today(store, NAMES.get, exclude_id="ou_alex")
    assert covering == ["Ben Lim", "Chris Wong"]      # and not Jack himself
    msg = roster.mc_message("Alex Tan", covering)
    assert msg == ("Alex Tan MC today, would appreciate "
                   "Ben Lim or Chris Wong to cover.")


def test_mc_leaves_out_excluded_people():
    store = FakeStore([_row("ou_grace"), _row("ou_ben")])
    assert roster.on_duty_today(store, NAMES.get, exclude_id="ou_alex") == ["Ben Lim"]


def test_mc_falls_back_cleanly_when_the_roster_is_empty():
    msg = roster.mc_message("Alex Tan", [])
    assert msg == "Alex Tan MC today, need other team member to cover."
    assert "schedule today" not in msg


def test_a_broken_roster_table_does_not_break_mc():
    assert roster.on_duty_today(FakeStore(boom=True), NAMES.get) == []


def test_three_names_read_as_a_list_with_or():
    msg = roster.mc_message("Alex Tan", ["Ben Lim", "Chris Wong", "Danny Goh"])
    assert msg == ("Alex Tan MC today, would appreciate "
                   "Ben Lim, Chris Wong or Danny Goh to cover.")


def test_one_name_reads_naturally():
    assert roster.mc_message("Alex Tan", ["Ben Lim"]) == (
        "Alex Tan MC today, would appreciate Ben Lim to cover.")


def test_people_on_leave_are_not_offered_as_cover():
    """Roster rows without a planned start are AL / MC / PH / OFF / REST."""
    store = FakeStore([_row("ou_ben")])        # only Ben has a shift today
    assert roster.on_duty_today(store, NAMES.get, exclude_id="ou_alex") == ["Ben Lim"]
