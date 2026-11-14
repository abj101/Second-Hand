"""Fix packet K: kind apart from passability, labels by kind, exits from the pair table, the rim, the honest grid pick, menu pictures, the frozen line."""
from types import SimpleNamespace

from player import act, card, run
from player.map import Map
from tests.player.screens import FLOOR, Script, sensed, set_kind, view


def put(s, cell, look): s.map.areas[s.map.area].cells[cell] = look


def rows(s, look, *labels, source="measured"):
    s.looks.kinds[look] = [{"label": l, "source": source} for l in labels]; s.looks.version += 1


def test_old_wall_fact_rows_do_not_hide_the_persons_label(tmp_path):
    s = sensed(tmp_path); put(s, (1, 0), "mom")
    set_kind(s.looks, "mom", "person", "game", step=1)
    for _ in range(3): s.looks.record("mom", "RIGHT", "blocked", place="p", cell=(0, 0), step=1)
    s.looks.kinds["mom"].append({"label": "wall", "source": "measured"})  # the bare fact row walking wrote
    assert s.map.believe(s.map.area, (1, 0))[0] == "wall" and s.map.kind(s.map.area, (1, 0))[0] == "person"
    assert [t.kind for t in s.map.things() if t.pos == (1, 0)] == ["person"]


def test_a_cut_makes_a_door_only_at_the_cell_it_was_measured_at_and_a_blocked_count_makes_no_kind(tmp_path):
    s = sensed(tmp_path); put(s, (1, 0), "mat"); put(s, (0, 1), "bump"); put(s, (6, 0), "mat")
    for _ in range(3): s.looks.record("mat", "RIGHT", "cut", place="p", cell=(0, 0), step=1); s.looks.record("bump", "DOWN", "blocked", place="p", cell=(0, 0), step=1)
    s.map.edge(s.map.area, (0, 0), "RIGHT").tally["cut"] += 3  # the press that cut went from (0,0) into (1,0)
    assert s.map.kind(s.map.area, (1, 0))[0] == "door"
    assert s.map.kind(s.map.area, (6, 0))[0] != "door"  # the same look with no cut measured at that cell
    assert s.map.kind(s.map.area, (0, 1))[0] == "unknown"


def test_a_pair_expected_to_cut_is_an_exit_option_from_its_look(tmp_path):
    s = sensed(tmp_path); a = s.map.areas[s.map.area]
    put(s, (0, 0), "mat"); put(s, (0, 1), "black")
    for _ in range(6): s.looks.record("black", "DOWN", "cut", place="p", cell=(0, 0), step=1, under="mat")
    assert s.map.ways() == [(0, (0, 0), "DOWN")]
    out = [o for o in card.options(s) if o.kind == "exit"]
    assert out and "go through the way out" in out[0].text and "from its look, not tried here" in out[0].text


def test_a_room_with_no_way_on_offers_the_rim_and_one_with_a_way_does_not(tmp_path):
    s = sensed(tmp_path)
    s.map.untried = lambda *a, **k: []; s.map.exits = lambda *a, **k: []; s.map.frontier = lambda: {}
    assert any(o.kind == "rim" and "no way out is known yet" in o.text for o in card.options(s))
    s.map.rim = lambda area=None: []
    assert not any(o.kind == "rim" for o in card.options(s))


def test_a_cell_that_cannot_be_reached_is_said_in_the_journal_and_on_the_option(tmp_path, monkeypatch):
    monkeypatch.setattr(card, "CELLS", True)
    s = sensed(tmp_path); del s.map.areas[s.map.area].cells[s.map._cell(0, 0)]  # the picked cell is not on the map
    a = act._Act(SimpleNamespace(), s); monkeypatch.setattr(a, "go", lambda cell: "no_route")
    assert a.to_cell("A1") == "no_route" and a.info == "cannot reach A1 (outside the room)"
    assert "(A1 cannot be reached)" in [o for o in card.options(s) if o.kind == "cell"][0].text
    assert "like C4" not in card.CELL[1] and card.options(s)[-1].kind == "cell"


def test_a_cut_after_a_menu_press_is_a_picture_not_a_place(tmp_path):
    s = sensed(tmp_path); m = s.map
    m.moved("A", "event", view(layout="menu"), 1)  # the press was made on a menu
    card_pic = view(cells=[["card"] * 10 for _ in range(9)])  # the trainer card: nothing the room's cells agree with
    m.moved("A", "cut", card_pic, 2)
    assert m.boxed and set(m.areas) == {"a1"}
    s.view = card_pic
    assert card.kind(s) == "picture" and [o.text for o in card.options(s)][:2] == ["press A", "press B (back)"]
    for i in range(4): m.moved("UP", "blocked", card_pic, 3 + i)
    assert not any(e.tries for e in m.edges.values())


def test_a_frozen_screen_says_so_first_with_the_untried_buttons(tmp_path):
    from player.journal import Journal
    s = sensed(tmp_path); s.journal = Journal(tmp_path / "j.jsonl")
    for i in range(10):
        e = s.journal.open(i, "x", ""); s.journal.close(e, wake="finished", effects=["no_change"], outcome="", key="x", still=True, keys=["A"])
    opts = card.options(s); text = card.card(s, opts)
    assert opts[0].kind == "press" and "has not changed for 10 decisions" in text.split("Where:")[0] + text[:200]
