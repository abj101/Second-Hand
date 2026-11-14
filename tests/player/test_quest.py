"""Quests: one op per event, every quote checked against the event's own text, the focus on the card."""
from types import SimpleNamespace

from player import card
from player.quest import Quests
from tests.player.screens import sensed, view


def qs(tmp_path, goal="Leave the lab."):
    return Quests(tmp_path / "memory", goal=goal)


def texts(s, *lines):
    s.texts.extend(lines)


def reply(kind="none", objective="", quote="", qid="", focus="", do=1):
    return {"understood": "something happened", "op": {"kind": kind, "id": qid, "objective": objective, "quote": quote}, "focus": focus, "do": do, "note": "x"}


def test_the_bench_goal_is_quest_zero_and_can_be_closed_like_any_other(tmp_path):
    q = qs(tmp_path, goal="Choose one of the POKéMON on the table.")
    assert [(x["id"], x["status"], x["quote"]) for x in q.quests] == [("Q0", "active", "told at start")]
    _, why, _ = q.apply(reply("close", qid="Q0", quote="told at start"), {"texts": ["told at start"]}, sensed(tmp_path), [])
    assert q.quests[0]["status"] == "done" and q.focus() is None


def test_an_add_needs_a_quote_from_this_event_and_a_close_can_use_the_place_name(tmp_path):
    s = sensed(tmp_path)
    q = qs(tmp_path)
    q.apply(reply("add", objective="choose one of the balls", quote="choose one of them"), {"texts": ["OAK: choose one of them!"]}, s, [])
    assert [x["objective"] for x in q.active()] == ["Leave the lab.", "choose one of the balls"]
    q.apply(reply("add", objective="go shopping", quote="buy a potion"), {"texts": ["OAK: choose one of them!"]}, s, [])
    assert len(q.active()) == 2  # rejected: the quote is not in what the event showed
    s.map.areas[s.map.area].name = "OAK'S LAB"
    q.apply(reply("close", qid="Q1", quote="OAK'S LAB"), {"texts": []}, s, [])
    assert next(x for x in q.quests if x["id"] == "Q1")["status"] == "done"


def test_no_op_changes_nothing_and_the_focus_moves_the_named_quest_first(tmp_path):
    s = sensed(tmp_path)
    q = qs(tmp_path)
    before = list(q.quests)
    assert q.apply(reply("none"), {"texts": ["Push START to open the MENU!"]}, s, [])[0] == "none"
    assert q.quests == before
    q.apply(reply("add", objective="find OAK", quote="look for me"), {"texts": ["MOM: look for me"]}, s, [])
    q.apply(reply("none", focus="Q1"), {"texts": []}, s, [])
    assert q.focus()["id"] == "Q1"


def test_a_sixth_active_quest_drops_the_oldest_one_that_is_not_the_focus(tmp_path):
    s = sensed(tmp_path)
    q = qs(tmp_path)
    for i in range(5):
        q.apply(reply("add", objective=f"goal {i}", quote="look for me"), {"texts": ["MOM: look for me"]}, s, [])
    assert len(q.active()) == 5
    q.apply(reply("add", objective="the sixth", quote="look for me"), {"texts": ["MOM: look for me"]}, s, [])
    assert len(q.active()) == 5 and "the sixth" in [x["objective"] for x in q.active()]


def test_the_card_shows_the_focus_quest_and_one_line_for_the_rest(tmp_path):
    s = sensed(tmp_path)
    q = qs(tmp_path, goal="Leave the lab.")
    q.quests.append({"id": "Q1", "objective": "find OAK", "quote": "look for me", "status": "active", "born": 1})
    s.story, s.quest_line = q.focus_line(), q.others_line()
    text = card.card(s, card.options(s))
    assert 'Goal: Leave the lab. — because "told at start"' in text
    assert "Other quests: find OAK (Q1)" in text


def test_the_packet_names_the_event_the_quest_log_and_the_options(tmp_path):
    s = sensed(tmp_path)
    q = qs(tmp_path)
    packet = q.packet(s, {"kind": "text"}, card.options(s), did="press A", keys=["A"],
                      shown=[("OAK: choose one of them!", "a person you faced")], then="moved on")
    assert 'You did: press A (keys: A)' in packet and "a person you faced" in packet
    assert "Then: moved on" in packet and "Where:" in packet and "Quests:" in packet and "Options:" in packet


def test_the_event_is_one_of_the_five_kinds_and_prefers_the_last_thing_that_happened(tmp_path):
    s = sensed(tmp_path)
    q = qs(tmp_path)
    assert q.event(s, heard=["a new line"], area="a1")["kind"] == "text"
    assert q.event(s, heard=[], area="a1", refused=["explore a1"])["kind"] == "refused"
    assert q.event(s, heard=[], area="a1", dead=2)["kind"] == "dead"
    assert q.event(s, heard=[], area="a1", stuck=True)["kind"] == "stuck"
    assert q.event(s, heard=[], area="a1") is None


class Thinky:
    """A model that accepts `think` and records it."""

    def __init__(self): self.seen = []

    def ask(self, system, user, tools, schema, role=None, think=None):
        self.seen.append(think)
        return SimpleNamespace(data=reply("none"))


def test_the_offline_set_turns_thinking_off_on_the_same_call(tmp_path):
    m, q = Thinky(), qs(tmp_path)
    q.ask(m, "packet", think=False)
    q.ask(m, "packet")
    assert m.seen == [False, True]  # the live call thinks; the think-off arm spends nothing on it
