from types import SimpleNamespace

import pytest

from agent.model import ModelCancelled
from player.keep import SCHEMA, SYSTEM, ask_keep


class ReplyModel:
    """Returns the queued reply dict and records each ask's arguments."""
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def ask(self, system, user, images, schema, **kwargs):
        self.calls.append({"system": system, "user": user, "images": images, "schema": schema, **kwargs})
        return SimpleNamespace(data=self.replies.pop(0))


def rec(text="The DOCTOR wants to see you at the clinic.", speaker="GRANDMA", opened_by="by itself", faced=""):
    return {"text": text, "speaker": speaker, "opened_by": opened_by, "faced": faced, "area": "HOME"}


ERRAND = {"thought": "a request for later", "kind": "errand for later", "when": "see", "on": "DOCTOR", "then": "go and talk to the doctor", "until_when": "see", "until_on": "DOCTOR"}


def test_prompt_carries_the_speaker_line_and_the_record_text():
    model = ReplyModel({"thought": "chatter", "kind": "chatter or greeting", "when": "none", "on": "", "then": "", "until_when": "none", "until_on": ""})
    assert ask_keep(model, rec(), "PALLET TOWN") is None

    call = model.calls[0]
    assert 'GRANDMA said (by itself, without you doing anything): "The DOCTOR wants to see you at the clinic."' in call["user"]
    assert "You are in: PALLET TOWN." in call["user"] and call["system"] == SYSTEM and call["schema"] is SCHEMA
    assert call["role"] == "keep" and call["temperature"] == 0.0


def test_a_faced_person_and_a_text_with_no_speaker_are_worded_for_the_model():
    model = ReplyModel({"kind": "chatter or greeting", "on": "x", "then": "y"}, {"kind": "chatter or greeting", "on": "x", "then": "y"})
    ask_keep(model, rec(speaker="SMITH", opened_by="facing", faced="person"), "")
    ask_keep(model, rec(speaker="", opened_by="facing", faced="thing"), "")

    assert 'SMITH said (when you faced them and pressed A): "The DOCTOR' in model.calls[0]["user"]
    assert 'A text came up (when you faced a thing and pressed A): "The DOCTOR' in model.calls[1]["user"]
    assert "You are in: unknown." in model.calls[1]["user"]


def test_an_errand_reply_maps_to_the_errand_with_its_until():
    assert ask_keep(ReplyModel(ERRAND), rec(), "PALLET TOWN") == {"kind": "errand", "when": "see", "on": "DOCTOR", "then": "go and talk to the doctor",
                                                               "until": {"when": "see", "on": "DOCTOR"}, "line": "The DOCTOR wants to see you at the clinic."}


def test_an_until_of_none_or_without_its_place_is_none_but_meter_ok_needs_no_place():
    assert ask_keep(ReplyModel({**ERRAND, "until_when": "none", "until_on": ""}), rec(), "")["until"] is None
    assert ask_keep(ReplyModel({**ERRAND, "until_on": ""}), rec(), "")["until"] is None
    got = ask_keep(ReplyModel({**ERRAND, "when": "meter_low", "until_when": "meter_ok", "until_on": ""}), rec(), "")
    assert got["until"] == {"when": "meter_ok", "on": ""}


def test_a_note_about_a_place_maps_to_the_note():
    reply = {"thought": "a shop", "kind": "note about a place", "on": "PORT GREY", "then": "has the BOAT SHOP", "when": "none", "until_when": "none", "until_on": ""}

    assert ask_keep(ReplyModel(reply), rec(text="My cousin runs the BOAT SHOP in PORT GREY."), "") == {"kind": "note", "on": "PORT GREY", "then": "has the BOAT SHOP",
                                                                                                   "line": "My cousin runs the BOAT SHOP in PORT GREY."}


def test_chatter_and_other_kinds_give_none():
    for kind in ("chatter or greeting", "advert", "do it now", "tip or advice", "information about this spot"):
        assert ask_keep(ReplyModel({**ERRAND, "kind": kind}), rec(), "") is None


def test_an_empty_on_or_then_gives_none():
    assert ask_keep(ReplyModel({**ERRAND, "on": ""}), rec(), "") is None
    assert ask_keep(ReplyModel({**ERRAND, "then": "  "}), rec(), "") is None


def test_a_model_error_gives_none_and_a_cancel_still_stops_the_run():
    class Broken:
        def ask(self, *args, **kwargs): raise RuntimeError("ollama 500")
    class Cancelled:
        def ask(self, *args, **kwargs): raise ModelCancelled("stop")

    assert ask_keep(Broken(), rec(), "") is None
    with pytest.raises(ModelCancelled): ask_keep(Cancelled(), rec(), "")
