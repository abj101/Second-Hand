"""Fix packet K: kind apart from passability, labels by kind, exits from the pair table, the rim, the honest grid pick, menu pictures, the frozen line."""
from player import card
from tests.player.screens import sensed, set_kind, view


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


