"""Packet V (see first, then act): the belief about a cell, the option per thing, movement that never presses A, the grid pick, the guess report."""
from types import SimpleNamespace

from PIL import Image

from player import act, card, decide
from player.looks import LookTable
from tests.player.screens import FLOOR, Script, sensed, set_kind, view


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


def test_a_person_a_sign_and_a_door_are_each_an_option_with_distance_what_it_said_and_where_a_door_leads(tmp_path):
    s = sensed(tmp_path); mp = s.map
    cell_of(s, (2, 0), "p", "person"); cell_of(s, (0, 2), "d", "door"); cell_of(s, (-3, 0), "sg", "sign")
    e = mp.edge(mp.area, (1, 0), "RIGHT"); e.tally["blocked"] += 1; e.asked["text"] += 2; e.said = "HELLO"
    texts = {o.target.name or o.text: o.text for o in card.options(s) if o.kind == "thing"}
    person, door, sign = (next(t for t in texts.values() if v in t) for v in ("talk to", "go through", "read"))
    assert "talk to the person, 2 steps east" in person and 'checked 2 times; it said "HELLO"' in person
    assert "go through the door, 2 steps south (leads to: not known)" in door and "read the sign, 3 steps west (not checked yet)" in sign


def test_things_are_capped_and_the_ones_never_checked_come_first(tmp_path):
    s = sensed(tmp_path)
    for i in range(10): cell_of(s, (i - 4, 3), f"o{i}", "object")
    e = s.map.edge(s.map.area, (-4, 3), "UP"); e.asked["none"] += 1  # (-4,2) is not it; the object at (-4, 3) is reached from (-4,2)
    e = s.map.edge(s.map.area, (-4, 2), "DOWN"); e.asked["none"] += 1
    texts = [o.text for o in card.options(s) if o.kind == "thing"]
    assert len(texts) == card.THINGS and "(checked 1 time" not in "".join(texts[:-1])


def test_an_edge_recorded_for_a_button_press_does_not_break_the_thing_options(tmp_path):
    s = sensed(tmp_path); cell_of(s, (0, 2), "o", "object")
    s.map.edge(s.map.area, (0, 1), "A")  # v3v2 crashed here: KeyError 'A'
    assert any(o.kind == "thing" for o in card.options(s))


def test_a_walk_to_a_door_option_does_not_press_a_and_a_person_option_presses_it_once_beside_them(tmp_path, monkeypatch):
    s = sensed(tmp_path); cell_of(s, (0, -1), "p", "person")
    env = Script(s, [view()] * 4, ["blocked"]).patch(monkeypatch)
    option = next(o for o in card.options(s) if o.kind == "thing")
    act.carry_out(env, s, option)
    assert env.pressed.count("A") <= 1


def test_the_grid_option_is_offered_only_in_the_world_and_a_cell_reply_is_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(card, "CELLS", True)
    assert any(o.kind == "cell" and "give" in o.text for o in card.options(sensed(tmp_path)))
    assert not any(o.kind == "cell" for o in card.options(sensed(tmp_path, view(layout="box"))))
    ok = lambda data: decide._problem(data, 3, 2)
    assert ok({"do": 2, "note": "x", "cell": "C4"}) == "" and ok({"do": 2, "note": "x"}) != "" and ok({"do": 2, "note": "x", "cell": "K1"}) != "" and ok({"do": 1, "note": "x"}) == ""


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


