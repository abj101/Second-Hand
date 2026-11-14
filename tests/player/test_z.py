"""Fix packet Z: Oak's lab (turned-back exits, no ask-A after a walk's own text, the goal, lead lines, a frozen screen, the softlock stop)."""
from types import SimpleNamespace

from player import act, card, know
from player.journal import Journal
from player.review import Reviewer, propose
from tests.agent.fakes import StubModel
from tests.player.screens import Script, glyph_rows, sensed, view
from tests.player.test_review import reply, state


def bounce(tmp_path, monkeypatch, back_to=(0, 0)):
    """A DOWN press from the start cell opens a text box; one A closes it; the player stands at `back_to`. Returns (sensed, env, act)."""
    s = sensed(tmp_path)
    page = view(layout="box", pos=(0, 1), glyphs=glyph_rows(r14="OAK DONT GO"))
    env = Script(s, [view(), page, view(pos=back_to)], ["blocked"]).patch(monkeypatch)
    return s, env, act._Act(env, s)


def test_an_exit_whose_press_opened_a_text_and_left_the_player_back_at_the_start_is_turned_back(tmp_path, monkeypatch):
    s, env, a = bounce(tmp_path, monkeypatch)
    assert a.edge((0, 0), "DOWN", ask=True) == "text"
    assert env.pressed == ["DOWN"]  # no ask-A on top of the text the walk itself opened
    a.advance(); a.turned()
    assert env.pressed == ["DOWN", "A"] and s.map.turned(s.map.area, (0, 0), "DOWN") and s.map.edges[(s.map.area, (0, 0), "DOWN")].back == "OAK DONT GO"
    assert all(u[1:] != ((0, 0), "DOWN") for u in s.map.untried()) and s.map.shut(s.map.area, (0, 0), "DOWN")


def test_a_text_that_leaves_the_player_further_along_the_way_is_not_a_turn_back(tmp_path, monkeypatch):
    s, env, a = bounce(tmp_path, monkeypatch, back_to=(0, 1))
    a.edge((0, 0), "DOWN"); a.advance(); a.turned()
    assert not s.map.turned(s.map.area, (0, 0), "DOWN")


def test_a_turned_back_edge_is_on_the_card_once_last_and_testable_again_when_the_world_changes(tmp_path, monkeypatch):
    s, env, a = bounce(tmp_path, monkeypatch)
    a.edge((0, 0), "DOWN"); a.advance(); a.turned()
    text = card.card(s, card.options(s))
    assert text.count('south exit: turned back ("OAK DONT GO")') == 1 and text.index("turned back") > text.index("Where:") and text.index("turned back") < text.index("Options:")
    s.map.epoch += 1  # a lead closed or a readout changed
    assert not s.map.turned(s.map.area, (0, 0), "DOWN") and "turned back" not in card.card(s, card.options(s))


def test_the_turned_back_edge_survives_a_save_and_load(tmp_path, monkeypatch):
    from player.map import Map
    s, env, a = bounce(tmp_path, monkeypatch)
    a.edge((0, 0), "DOWN"); a.advance(); a.turned(); s.map.epoch = 2; s.map.edges[(s.map.area, (0, 0), "DOWN")].frozen = 2; s.map.save()
    m = Map.load(s.map.folder, looks=s.looks)
    assert m.turned(s.map.area, (0, 0), "DOWN") and m.epoch == 2


def test_an_empty_or_quote_only_goal_keeps_the_previous_goal_and_the_reviewer_sees_the_last_three_texts(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    s.step += 1; s.texts += ["You can have one!", "Choose!"]; rv.step(StubModel([reply(new=[], goal="Choose a POKéMON.")]), s)
    s.step += 1; s.texts += ["Hmm."]; rv.step(StubModel([reply(new=[], goal="''")]), s)
    assert rv.goal == "Choose a POKéMON." and "Goal: Choose a POKéMON." in card.card(s, card.options(s)) and "''" not in card.card(s, card.options(s))
    seen = []
    propose(SimpleNamespace(ask=lambda system, user, *a, **k: seen.append(user)), ["a", "b", "c", "d"], ["d"], [], [], None, (), {})
    assert all(f'- "{x}"' in seen[0] for x in "bcd") and seen[0].count('- "a"') == 0


def lead(q, target, sort="instruction", status="open", idx=0):
    return {"id": f"L{idx}", "quote": q, "target": target, "sort": sort, "status": status, "step": 1, "used": 0, "idx": 0, "born": 1, "where": None, "said": ""}


def test_lead_lines_follow_the_name_rule_the_typed_name_is_no_target_and_instructions_come_first(tmp_path):
    rv = Reviewer(tmp_path, "r")
    rv.leads = [lead("When they get strong enough", "they"), lead("AAA is a house for you", "AAA", idx=1), lead("OAK: you can have one", "OAK", "information", idx=2),
                lead("go see PROF.OAK next door", "PROF.OAK", idx=3), lead("? house", "HOUSE", idx=4)]
    assert [l["id"] for l in rv.live()] == ["L1", "L2", "L3"]  # lowercase target, a quote under 3 words
    assert [l["id"] for l in rv.live(typed={"AAA"})] == ["L2", "L3"]
    s = sensed(tmp_path); s.records = None
    s.objectives = rv.live(typed={"AAA"})
    from player.records import Records
    s.records = Records(tmp_path / "memory", s.looks)
    lines = know.lead_lines(s)
    assert lines[0].startswith("PROF.OAK") and lines[1].startswith("OAK")  # the instruction first although older, then the information


def test_a_frozen_screen_offers_the_buttons_not_pressed_in_the_last_ten_decisions(tmp_path):
    s = sensed(tmp_path); s.journal = Journal(tmp_path / "j.jsonl")
    s.map.untried = lambda *a, **k: []; s.map.exits = lambda *a, **k: []; s.map.frontier = lambda: {}
    for i in range(10):
        e = s.journal.open(i, "press buttons", ""); s.journal.close(e, wake="finished", effects=["no_change"], outcome="", key="buttons x", still=True, keys=["A", "UP"])
    opts = card.options(s)
    assert [o.kind for o in opts][-1] == "buttons" and {o.target for o in opts if o.kind == "press"} == {"B", "START", "SELECT", "DOWN", "LEFT", "RIGHT"}
    assert "The screen has not changed for 10 decisions. The game may be frozen." in card.card(s, opts)
    s.journal.entries[3]["still"] = False
    assert not [o for o in card.options(s) if o.kind == "press"] and "frozen" not in card.card(s, card.options(s))


def test_a_press_option_presses_its_one_button(tmp_path, monkeypatch):
    s = sensed(tmp_path); env = Script(s, [view()] * 2).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, "press", "press B", "B", "measured"))
    assert env.pressed == ["B"]


def test_the_softlock_stop_counts_ten_decisions_without_a_player_sprite_and_ignores_boxes_and_battles():
    from scripts.run_agent import SOFTLOCK, lost_player
    gone, here = {"map_h": 5, "text_box": False, "battle": 0, "sprites": [{"slot": 1}]}, {"map_h": 5, "sprites": [{"slot": 0}]}
    n = 0
    for _ in range(SOFTLOCK): n = lost_player(gone, n)
    assert n == SOFTLOCK and lost_player(here, n) == 0 and lost_player({**gone, "text_box": True}, 4) == 0 and lost_player({**gone, "map_h": 0}, 4) == 0 and lost_player({**gone, "battle": 1}, 4) == 0
