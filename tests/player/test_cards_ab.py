from types import SimpleNamespace

from player import card
from scripts.cards_ab import heads_for, score

STAIRS = [(7, 1)]


def test_an_action_is_scored_by_the_ram_cell_it_heads_for():
    assert score((7, 1), (5, 6), STAIRS) == "on target"
    assert score((6, 3), (5, 6), STAIRS) == "toward"  # 7 steps away before, 3 after
    assert score((5, 7), (5, 6), STAIRS) == "elsewhere" and score(None, (5, 6), STAIRS) == "other"


def test_go_and_step_head_for_ram_cells_through_the_map_origin_and_the_area_offset():
    m = SimpleNamespace(shown={"origin": (-4, -4)}, pos=(0, 0))
    go, step = card.Option(1, *card.GO), card.Option(2, *card.STEP)
    assert heads_for(go, {"x": 4, "y": 8}, m, (3, 3)) == (3, 7)  # map cell (0, 4) of the area, RAM (3, 7)
    assert heads_for(step, {"dir": "DOWN", "n": 4}, m, (3, 3)) == (3, 7) and heads_for(card.Option(3, *card.USE), {"dir": "UP"}, m, (0, 0)) is None


def test_the_replay_checks_a_go_reply_against_a_card_that_has_no_journal(tmp_path, monkeypatch):
    from scripts import cards_ab
    from tests.player.screens import sensed
    s = sensed(tmp_path); m = s.map; text = m.ascii(); opts = [card.Option(1, *card.GO)]
    case = {"run": "r", "step": 1, "map": 38, "xy": (5, 6), "place": m.area, "tile": (0, 0), "off": (5, 6), "old": "", "walked": set()}
    monkeypatch.setattr(cards_ab, "OUT", tmp_path / "out"); monkeypatch.setattr(cards_ab, "cases", lambda: [dict(case)])
    monkeypatch.setattr(cards_ab, "room", lambda *a: (m, opts, text))
    reply = SimpleNamespace(data={"do": 1, "note": "n", "x": 4, "y": 6, "dir": "UP", "n": 1}, ms=1)
    monkeypatch.setattr(cards_ab, "open_client", lambda *a, **k: SimpleNamespace(ask=lambda *a, **k: reply))
    cards_ab.main(["deepseek"])
    assert (tmp_path / "out" / "room.json").exists()  # the go reply was checked (args reads the journal's stuck set) and scored
