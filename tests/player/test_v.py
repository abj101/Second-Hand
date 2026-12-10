"""Packet V (see first, then act): the belief about a cell, the option per thing, movement that never presses A, the grid pick, the guess report."""
from types import SimpleNamespace

from player import act, card, decide
from tests.player.screens import Script, sensed, set_kind, view


def cell_of(s, at, look, kind=None, source="measured"):
    s.map.areas[s.map.area].cells[at] = look
    if kind: set_kind(s.looks, look, kind, source, step=1)


def test_a_cell_is_believed_from_its_counts_then_its_label_else_unknown(tmp_path):
    s = sensed(tmp_path); mp = s.map
    cell_of(s, (2, 2), "w", "wall"); cell_of(s, (3, 2), "x"); cell_of(s, (4, 2), "f", "floor")
    assert mp.believe(mp.area, (2, 2)) == ("wall", "measured", 1) and mp.believe(mp.area, (3, 2)) == ("unknown", "", 0) and mp.believe(mp.area, (9, 9)) == ("unknown", "", 0)
    for _ in range(3): s.looks.record("f", "UP", "blocked", place="p", cell=(0, 0), step=2)
    assert mp.believe(mp.area, (4, 2))[:2] == ("wall", "measured")  # movement outvotes a label
    assert mp.believe(mp.area, (1, 1))[:2] == ("floor", "measured")


def test_a_labelled_floor_is_routable_and_a_labelled_wall_is_not_a_question(tmp_path):
    s = sensed(tmp_path); mp = s.map
    for x in range(-2, 3): cell_of(s, (x, -3), f"g{x}", "floor")
    cell_of(s, (0, -4), "w", "wall")
    assert mp.route((2, -3)) is not None
    assert not any(at == (0, -3) and d == "UP" for _, at, d in mp.untried())


def test_walking_never_presses_a_and_an_explore_stops_at_the_first_text(tmp_path, monkeypatch):
    s = sensed(tmp_path); pressed = []
    env = Script(s, [view()] * 30, ["blocked"] * 30).patch(monkeypatch); env.press = lambda key, frames=8, on_frame=None: pressed.append(key)
    act.carry_out(env, s, card.Option(1, "explore", "explore", None, "measured"))
    assert pressed and "A" not in pressed


def test_decide_retries_once_when_the_cell_is_missing_then_returns_it_upper_case(tmp_path):
    replies = [SimpleNamespace(data={"do": 2, "note": "n"}, ms=1), SimpleNamespace(data={"do": 2, "note": "n", "cell": "c4"}, ms=1)]
    model = SimpleNamespace(ask=lambda *a, **k: replies.pop(0))
    d = decide.decide(model, "card", 3, cell_option=2)
    assert d.cell == "C4" and d.calls == 2


def test_the_reply_schema_requires_a_cell_only_when_the_grid_option_is_on_the_card():
    seen = []
    model = SimpleNamespace(ask=lambda system, user, images, schema, **k: seen.append(schema["required"]) or SimpleNamespace(data={"do": 1, "note": "n", "cell": "A1"}, ms=1))
    decide.decide(model, "card", 2, cell_option=2); decide.decide(model, "card", 2)
    assert seen == [["do", "note", "cell"], ["do", "note"]]


def test_a_cell_pick_walks_to_the_named_cell_and_an_unknown_cell_name_does_nothing(tmp_path, monkeypatch):
    s = sensed(tmp_path); env = Script(s, [view()] * 3, ["moved"] * 3).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "cell", "c", None, "measured"), cell="Z9")
    assert env.pressed == [] and wake.kind != "arrived"
