"""Fix packet Z: Oak's lab (turned-back exits, no ask-A after a walk's own text, the goal, lead lines, a frozen screen, the softlock stop)."""
from types import SimpleNamespace

from player import act, card, know
from player.journal import Journal
from tests.agent.fakes import StubModel
from tests.player.screens import Script, glyph_rows, sensed, view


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
    assert env.pressed == ["DOWN", "A"] and not s.map.turned(s.map.area, (0, 0), "DOWN")  # a scene that began by itself looks the same: once is no proof
    s.map.turn_back(s.map.area, (0, 0), "DOWN", "OAK DONT GO")
    assert s.map.turned(s.map.area, (0, 0), "DOWN") and s.map.edges[(s.map.area, (0, 0), "DOWN")].back == "OAK DONT GO"
    assert all(u[1:] != ((0, 0), "DOWN") for u in s.map.untried()) and s.map.shut(s.map.area, (0, 0), "DOWN")


def test_a_text_that_leaves_the_player_further_along_the_way_is_not_a_turn_back(tmp_path, monkeypatch):
    s, env, a = bounce(tmp_path, monkeypatch, back_to=(0, 1))
    a.edge((0, 0), "DOWN"); a.advance(); a.turned()
    assert not s.map.turned(s.map.area, (0, 0), "DOWN")


def test_the_turned_back_edge_survives_a_save_and_load(tmp_path, monkeypatch):
    from player.map import Map
    s, env, a = bounce(tmp_path, monkeypatch)
    a.edge((0, 0), "DOWN"); a.advance(); a.turned(); s.map.turn_back(s.map.area, (0, 0), "DOWN", "OAK DONT GO"); s.map.epoch = 2; s.map.edges[(s.map.area, (0, 0), "DOWN")].frozen = 2; s.map.save()
    m = Map.load(s.map.folder, looks=s.looks)
    assert m.turned(s.map.area, (0, 0), "DOWN") and m.epoch == 2


def lead(q, target, sort="instruction", status="open", idx=0):
    return {"id": f"L{idx}", "quote": q, "target": target, "sort": sort, "status": status, "step": 1, "used": 0, "idx": 0, "born": 1, "where": None, "said": ""}


def test_a_buttons_option_presses_its_one_button(tmp_path, monkeypatch):
    s = sensed(tmp_path); env = Script(s, [view()] * 2).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, "buttons", "back", "B", "measured"), ("B",))
    assert env.pressed == ["B"]


def test_the_softlock_stop_counts_ten_decisions_without_a_player_sprite_and_ignores_boxes_and_battles():
    from scripts.run_agent import SOFTLOCK, lost_player
    gone, here = {"map_h": 5, "text_box": False, "battle": 0, "sprites": [{"slot": 1}]}, {"map_h": 5, "sprites": [{"slot": 0}]}
    n = 0
    for _ in range(SOFTLOCK): n = lost_player(gone, n)
    assert n == SOFTLOCK and lost_player(here, n) == 0 and lost_player({**gone, "text_box": True}, 4) == 0 and lost_player({**gone, "map_h": 0}, 4) == 0 and lost_player({**gone, "battle": 1}, 4) == 0
