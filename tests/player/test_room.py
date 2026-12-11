"""The room view: a text map of what was measured, and the world actions go / step / use read back against it."""
from types import SimpleNamespace

from bench.executor import DELTA
from player import act, card, decide
from player.looks import LookTable
from tests.player.screens import FLOOR, Script, sensed, set_kind, view


def test_a_cell_the_teacher_only_guessed_is_drawn_unchecked_with_a_star(tmp_path):
    from player.senses import COLS, PLAYER, ROWS
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    cells[PLAYER[1]][PLAYER[0] + 1] = "OBJ"
    s = sensed(tmp_path, view(cells=cells))
    s.looks.name_kind("OBJ", "object", place="a1", cell=(1, 0), step=1)
    s.map.ascii()
    assert s.map.shown["glyphs"][(1, 0)] == "*1"  # a guess is not a fact until A or a move confirms it


def wall(s, at, look="w"):
    s.map.areas[s.map.area].cells[at] = look
    for d in ("UP", "DOWN", "LEFT", "RIGHT"):
        for _ in range(3): s.looks.record(look, d, "blocked", place="p", cell=(0, 0), step=0)


def room(tmp_path):
    """A screen of floor with a wall just east, an unread person west, a way out south to PALLET and a bookcase north that was read."""
    s = sensed(tmp_path); mp = s.map
    for y in (-1, 0, 1): wall(s, (1, y))  # one look on three cells: a wall (a look on one or two cells is an object to check)
    mp.areas[mp.area].cells[(-2, 0)] = "p"; set_kind(s.looks, "p", "person", "game")
    out = mp._mint(); mp.areas[out].name = "PALLET"
    e = mp.edge(mp.area, (0, 3), "DOWN"); e.tally["cut"] += 1; e.to_area, e.to_pos = out, (0, 0)
    b = mp.edge(mp.area, (1, -1), "UP"); b.tally["blocked"] += 1; b.asked["text"] += 1; b.said = "Crammed full of\nbooks!"
    return s


def test_the_map_draws_walls_floor_the_player_exits_and_read_things_and_names_nothing_from_a_caption(tmp_path):
    s = room(tmp_path); text = s.map.ascii(); g = s.map.shown["glyphs"]
    assert (g[(0, 0)], g[(1, 0)], g[(-2, 0)], g[(0, 4)], g[(1, -2)], g[(-1, 1)]) == ("@", "#", "p1", "A", "!1", ".")  # the person a game label named: lowercase
    assert s.map.shown["origin"] == (-4, -4) and "@ = you at (4,4)" in text
    assert "A (4,8): way out to PALLET, walking DOWN from (4,7) crossed 1 of 1 times" in text and '! (5,2): pressing A facing it showed "Crammed full of books!"' in text
    s.map.areas[s.map.area].caption = "a cozy bedroom"
    text = card.card(s, card.options(s))
    assert "cozy" not in text and "Where: a1." in text


def test_a_cell_never_seen_inside_the_map_is_unknown_and_a_floor_cell_unlike_the_rest_is_marked(tmp_path):
    s = sensed(tmp_path); cells = s.map.areas[s.map.area].cells; del cells[(3, 3)]; cells[(0, 4)] = "mat"
    for at in ((-4, -4), (-4, -3), (-3, -4)): cells[at] = "rare" if at == (-4, -4) else "w"  # a rare look boxed in by walls: nothing reaches it
    for d in ("UP", "DOWN", "LEFT", "RIGHT"):
        for _ in range(3): s.looks.record("w", d, "blocked", place="p", cell=(0, 0), step=0)
    s.map.ascii(); g = s.map.shown["glyphs"]
    assert g[(3, 3)] == "?" and g[(0, 4)] == "+1" and g[(-4, -4)][:1] != "+"


def test_a_world_card_always_offers_go_step_and_use_even_after_they_gave_nothing_new(tmp_path):
    s = sensed(tmp_path)
    for k in ("go", "step", "use") * 3:
        n = s.journal.open(0, k, ""); s.journal.close(n, wake="finished", effects=["no_change"], outcome="", key=card.okey(k, None, s), new=[], nochange=True)
    opts = card.options(s)
    assert [o.kind for o in opts][:3] == ["go", "step", "use"] and "(tried" not in card.card(s, opts) and "Map of this place" in card.card(s, opts)
    assert card.untested(s) and {t[0] for t in card.untested(s)} <= {"exit", "explore"}  # a world screen's step back chooses among the moves code builds, never caption-named options


def test_a_known_way_out_is_an_option_by_its_map_letter(tmp_path):
    s = room(tmp_path)
    exit_ = next(o for o in card.options(s) if o.kind == "exit")
    assert exit_.text == "take way out A on the map, to PALLET" and exit_.target.pos == (0, 3)
    s.map.left[exit_.target.name and next(iter(s.map.areas.keys() - {s.map.area}))] = 1  # the player came from there
    s.map.visits = [(0, next(iter(s.map.areas.keys() - {s.map.area}))), (1, s.map.area)]  # and the visits log says so
    assert "back to PALLET (been there)" in next(o.text for o in card.options(s) if o.kind == "exit") and "-> back to PALLET (you came in here this decision)" in s.map.ascii(now=1)


def test_only_what_cannot_run_is_refused_and_the_reason_is_given(tmp_path):
    s = room(tmp_path); opts = {o.kind: o for o in card.options(s)}
    check = lambda k, **a: card.args(s, opts[k], a)
    assert "off the map" in check("go", x=40, y=0) and "already at" in check("go", x=4, y=4) and check("go", x=5, y=4) == ""  # a wall by its look only: the walk tests it
    e = s.map.edge(s.map.area, (0, 0), "RIGHT"); e.tally["blocked"] += 2; s.map.ascii()
    assert check("go", x=5, y=4) == "" and check("step", dir="RIGHT", n=2) == ""  # a step is pressed: the press re-measures
    assert check("go", x=4, y=8) == "" and check("go", x=2, y=4) == ""  # the way out, and beside the person
    assert "1 to 9" in check("step", dir="DOWN", n=0) and check("step", dir="DOWN", n=3) == ""
    assert "dir must be" in check("use", dir="north") and check("use", dir="UP") == ""


def test_decide_sends_a_refused_action_back_once_with_the_reason(tmp_path):
    replies = [SimpleNamespace(data={"do": 1, "note": "n", "x": 99, "y": 0}, ms=1), SimpleNamespace(data={"do": 1, "note": "n", "x": 4, "y": 8}, ms=1)]
    seen = []
    model = SimpleNamespace(ask=lambda system, user, *a, **k: seen.append(user) or replies.pop(0))
    d = decide.decide(model, "card", 3, check=lambda data: "off the map" if data["x"] > 9 else "")
    assert d.args == {"x": 4, "y": 8} and d.calls == 2 and seen[1].endswith("off the map")


def test_a_step_stops_where_the_walk_crosses_into_a_new_place(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view(), view(pos=(0, 1)), view(pos=(0, 2)), view(pos=(0, 3))], ["moved", "cut", "moved"]).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(2, *card.STEP), args={"dir": "DOWN", "n": 5})
    assert env.pressed == ["DOWN", "DOWN"] and "place_changes" in wake.effects


def test_go_walks_to_the_map_cell_it_names(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    env = Script(s, [view(), view(pos=(0, 1)), view(pos=(0, 2))], ["moved", "moved"]).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, *card.GO), args={"x": 4, "y": 6})
    assert env.pressed == ["DOWN", "DOWN"] and tuple(s.map.pos) == (0, 2) and wake.kind == "arrived"


def test_use_faces_the_direction_and_presses_a_once(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.facing = "UP"
    env = Script(s, [view()] * 4, ["event"]).patch(monkeypatch)
    act.carry_out(env, s, card.Option(3, *card.USE), args={"dir": "UP"})
    assert env.pressed == ["A"]


def test_a_card_with_world_actions_requires_every_argument_so_constrained_decoding_fills_them():
    seen = []
    model = SimpleNamespace(ask=lambda system, user, images, schema, **k: seen.append(schema) or SimpleNamespace(data={"do": 2, "note": "n", "x": 0, "y": 0, "dir": "UP", "n": 2}, ms=1))
    d = decide.decide(model, "card", 3, acts=True)
    assert set(seen[0]["required"]) >= {"x", "y", "dir", "n"} and d.args == {"x": 0, "y": 0, "dir": "UP", "n": 2}


def house(tmp_path):
    """A room of floor walled on three sides; the south edge is a black look that bumped often but cut 3 times walking DOWN in another run (a house's door), with a mat pair on the floor's
    bottom row at (0,3) and (1,3)."""
    s = sensed(tmp_path); cells = s.map.areas[s.map.area].cells; other = LookTable(s.looks.path, "older")
    for x in range(-4, 6):
        for y in range(-4, 5):
            if x in (-4, 5) or y == -4: cells[(x, y)] = "w"
            elif y == 4: cells[(x, y)] = "black"
    cells[(0, 3)] = cells[(1, 3)] = "mat"
    for d in ("UP", "DOWN", "LEFT", "RIGHT"):
        for _ in range(3): s.looks.record("w", d, "blocked", place="p", cell=(0, 0), step=0); s.looks.record("mat", d, "moved", place="p", cell=(0, 0), step=0)
        for _ in range(5): s.looks.record("black", d, "blocked", place="p", cell=(0, 0), step=0)
    for _ in range(3): other.record("black", "DOWN", "cut", place="p", cell=(0, 0), step=0)
    s.looks = s.map.looks = LookTable(s.looks.path, "t")  # reloaded: the older run's cuts are in the pooled counts
    return s


def test_an_edge_never_pressed_into_a_look_that_cut_that_way_before_is_drawn_untested_not_wall(tmp_path):
    s = house(tmp_path); mp = s.map
    assert mp.believe(mp.area, (0, 4))[0] == "wall"  # the vote over every press still says wall ...
    e = mp.edge(mp.area, (3, 3), "DOWN"); e.tally["blocked"] += 1  # ... and one cell of the edge was bumped from where it stands
    mp.ascii(); g = mp.shown["glyphs"]
    assert g[(0, 4)] == "?" and g[(1, 4)] == "?" and g[(3, 4)] == "#" and g[(5, 0)] == "#"  # the black below the mats is untested; a measured bump and a plain wall stay '#'


def test_explore_tries_the_edges_below_the_mats_first_and_falls_back_to_the_rim_when_nothing_is_unknown(tmp_path, monkeypatch):
    s = house(tmp_path); mp = s.map
    first = mp.untried()[:2]
    assert {(at, d) for _, at, d in first} == {((0, 3), "DOWN"), ((1, 3), "DOWN")}  # the rarest cell stood on (the mats) first
    monkeypatch.setattr(mp, "untried", lambda *a, **k: [])
    assert [o for o in card._actions(s) if o[0] == "explore"][0][1].startswith("explore: walk the edge")
    assert {(at, d) for _, at, d in mp.rim()[:2]} == {((0, 3), "DOWN"), ((1, 3), "DOWN")}
    e = mp.edge("elsewhere", (0, 0), "UP"); e.to_area, e.to_pos = mp.area, (0, 3)  # the player came in on the mat at (0,3): that is the way back
    assert mp.rim()[0][1] == (1, 3) and mp.rim()[-1][1] == (0, 3)


def test_each_mat_at_the_rooms_edge_gets_a_concrete_option_that_walks_onto_it_and_on_past_the_edge(tmp_path, monkeypatch):
    s = house(tmp_path); opts = card.options(s)
    cross = [o for o in opts if o.kind == "exit"]
    assert [o.text for o in cross] == ["try the + at (4,7): walk onto it, then keep walking DOWN past the edge of the place (never tried from there; that look led out of a place when walked into this way before)",
                                       "try the + at (5,7): walk onto it, then keep walking DOWN past the edge of the place (never tried from there; that look led out of a place when walked into this way before)"]
    assert opts.index(cross[0]) < [o.kind for o in opts].index("go")
    e = s.map.edge(s.map.area, (0, 3), "DOWN"); e.tally["blocked"] += 1  # tried and bumped: that mat's option goes
    assert [o.target.pos for o in card.options(s) if o.kind == "exit"] == [(1, 3)]
    path, at, views = s.map.route((1, 3)), (0, 0), [view()]
    for d in path: at = (at[0] + DELTA[d][0], at[1] + DELTA[d][1]); views.append(view(pos=at))
    env = Script(s, [*views, view(pos=(1, 4))], ["moved"] * len(path) + ["cut"]).patch(monkeypatch)
    act.carry_out(env, s, next(o for o in card.options(s) if o.kind == "exit"))
    assert env.pressed == [*path, "DOWN"] and s.map.came.pos == (1, 3) and s.map.came.dir == "DOWN"  # walked onto the mat, then on past the edge: the cut is recorded there


def test_map_numbers_stay_put_as_the_map_grows_and_journal_lines_say_where_the_player_ended(tmp_path):
    s = house(tmp_path); mp = s.map; mp.ascii()
    before = mp.shown["origin"]
    for x in range(6, 9): mp.areas[mp.area].cells[(x, 0)] = FLOOR  # a doorway east opens more floor
    del mp.areas[mp.area].cells[(5, 0)]
    mp.areas[mp.area].walked.update({(5, 0), (6, 0)}); text = mp.ascii()
    assert mp.shown["origin"] == before and "@ = you at (4,4)" in text and mp.at() == "(4,4)"
    n = s.journal.open(1, "go to (4,6)", "head for the mats"); s.journal.close(n, wake="arrived", effects=["view_scrolled"], outcome="", key="go a1 (0, 2)", new=[], at=f"now at {mp.at()}")
    assert s.journal.lines()[-1].endswith("Now at (4,4).")


def test_a_go_target_tried_three_times_for_nothing_is_refused_and_listed_and_the_last_plan_is_on_the_card(tmp_path):
    s = house(tmp_path); mp = s.map; mp.ascii(); go = card.Option(1, *card.GO)
    assert card.act_key(s, "go", {"x": 4, "y": 6}) == f"go {mp.area} (0, 2)" != card.act_key(s, "go", {"x": 3, "y": 6})
    for _ in range(3):
        n = s.journal.open(1, "go to (4,6)", "the mats are south"); s.journal.close(n, wake="arrived", effects=["view_scrolled"], outcome="", key=card.act_key(s, "go", {"x": 4, "y": 6}), new=[])
    assert "tried 3 or more times" in card.args(s, go, {"x": 4, "y": 6}) and card.args(s, go, {"x": 3, "y": 6}) == ""
    text = card.card(s, card.options(s))
    assert "Tried with nothing new: go to (4,6) (3x)." in text and "Your last plan: the mats are south" in text


def test_an_instruction_with_no_name_in_it_is_still_on_the_card(tmp_path):
    s = house(tmp_path); s.told = ["It's time to go!"]
    assert 'The game said: "It\'s time to go!"' in card.card(s, card.options(s))


def test_go_to_a_way_out_letter_goes_through_it_even_where_its_cell_was_bumped_from_elsewhere(tmp_path, monkeypatch):
    s = room(tmp_path); s.map.ascii()
    b = s.map.edge(s.map.area, (1, 4), "LEFT"); b.tally["blocked"] += 3; s.map.ascii()  # the far side of exit A bumped from beside it
    assert card.args(s, card.Option(1, *card.GO), {"x": 4, "y": 8}) == ""
    path, at, views = s.map.route((0, 3)), (0, 0), [view()]
    for d in path: at = (at[0] + DELTA[d][0], at[1] + DELTA[d][1]); views.append(view(pos=at))
    env = Script(s, [*views, view(pos=(0, 4))], ["moved"] * len(path) + ["cut"]).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, *card.GO), args={"x": 4, "y": 8})
    assert env.pressed == [*path, "DOWN"]


def test_the_other_half_of_the_mat_the_player_came_in_on_is_no_crossing_option(tmp_path):
    s = house(tmp_path); mp = s.map
    e = mp.edge("elsewhere", (0, 0), "UP"); e.to_area, e.to_pos = mp.area, (0, 3)
    assert [o for o in card.options(s) if o.kind == "exit"] == []
    assert {at for _, at, _ in mp.untried()[-2:]} == {(0, 3), (1, 3)}  # explore tests every other edge before the way back


def test_a_crossing_never_becomes_a_standing_order():
    from player import run
    opt = card.Option(1, "exit", "try the +", card.Dest("exit", "a1", (0, 3), "DOWN"), "measured")
    assert run._order(SimpleNamespace(step=1, order=None, readings=[]), opt, SimpleNamespace(kind="finished"), None) is None
