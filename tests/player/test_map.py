import json
"""Map keeps one frame per area: exits only at measured cuts, sprites never overwrite tiles, names only from game text."""
from collections import Counter

from bench.executor import DELTA
from PIL import Image

from player.looks import LookTable
from player.map import Edge, Map
from player.senses import COLS, PLAYER, ROWS, View


class Looks:
    """Stub look table: every look is passable ground except `walls` and `cuts`; some looks are labelled person or sign."""
    def __init__(self, people=(), signs=(), walls=(), cuts=()): self.people, self.signs, self.walls, self.cuts = set(people), set(signs), set(walls), set(cuts)
    def label(self, look, teacher=False): return ("person", "measured") if look in self.people else ("sign", "measured") if look in self.signs else None
    def expect(self, look, direction, under=None, pair_only=False): return ("cut", 1.0, 10) if look in self.cuts else ("blocked", 1.0, 10) if look in self.walls else ("moved", 1.0, 10)


def view_at(at, tag="A", cut=False, override=None):
    """A 9x10 view of a synthetic world where every cell's look is unique: f"{tag}{x},{y}" of its world position."""
    cells = [[f"{tag}{at[0] + c - PLAYER[0]},{at[1] + r - PLAYER[1]}" for c in range(COLS)] for r in range(ROWS)]
    for (c, r), look in (override or {}).items(): cells[r][c] = look
    return View(cells, [], "open", tuple(at), cut)


def room(cells, at=(0, 0)):
    """The 9 x 10 view around `at`, its looks read from {(x, y): look} (default floor)."""
    return View([[cells.get((at[0] + c - PLAYER[0], at[1] + r - PLAYER[1]), "FL") for c in range(COLS)] for r in range(ROWS)], [], "open", tuple(at), False)


def test_the_three_single_look_cells_on_a_table_are_the_odd_ones_out_not_the_shelves(tmp_path):
    shelf, balls = "SHELF", ("BALL1", "BALL2", "BALL3")
    cells = {(x, 0): "FL" for x in range(-4, 5)}
    cells.update({(x, 1): shelf for x in (-4, -3, -2, 2, 3, 4)})  # six shelves: a repeated look, never a thing
    cells.update({(-1, 1): balls[0], (0, 1): balls[1], (1, 1): balls[2]})  # three single-look cells, each on the table next to the floor
    m = Map(tmp_path, looks=Looks(walls=[shelf, *balls]))
    m.see(room(cells), 0)
    odd = m.things()
    assert [(t.kind, t.source, t.pos) for t in odd] == [("object", "rare", (0, 1)), ("object", "rare", (-1, 1)), ("object", "rare", (1, 1))]  # nearest first
    assert all(t.look != shelf for t in odd)



def test_a_ball_bumped_into_stays_an_unchecked_thing_on_the_map(tmp_path):
    shelf, balls = "SHELF", ("BALL1", "BALL2", "BALL3")
    cells = {(x, 0): "FL" for x in range(-4, 5)}
    cells.update({(x, 1): shelf for x in (-4, -3, -2, 2, 3, 4)})
    cells.update({(-1, 1): balls[0], (0, 1): balls[1], (1, 1): balls[2]})
    m = Map(tmp_path, looks=Looks(walls=[shelf, *balls]))
    m.see(room(cells), 0)
    m.moved("DOWN", "blocked", room(cells), 1)  # walked into the middle ball: a solid cell now
    m.ascii()
    assert m.shown["glyphs"][(0, 1)][:1] == "*" and m.shown["glyphs"][(2, 1)] == "#"  # gemma_hist_1211: the balls turned into '#' once bumped and the actor lost them

def test_one_cut_on_a_common_look_makes_a_door_at_that_cell_only(tmp_path):
    void = "VOID"
    cells = {(x, 0): "FL" for x in range(-4, 5)}
    cells.update({(x, 1): void for x in range(-4, 5)})  # 9 cells of one look, one of them the cut
    m = Map(tmp_path, looks=Looks(cuts=[void]))
    m.see(room(cells), 0)
    e = m.edge("a1", (2, 1), "DOWN"); e.tally["cut"] += 1  # a cut from (2,1) into the floor below
    kinds = {at: m.kind("a1", at)[0] for at, look in m.areas["a1"].cells.items() if look == void}
    assert [at for at, kind in kinds.items() if kind == "door"] == [(2, 1)]


def test_cut_records_one_exit_and_a_return_trip_reidentifies_the_area(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1)
    assert (m.area, m.pos) == ("a2", (0, 0))

    m.moved("UP", "cut", view_at((0, 0)), 2)  # back through the same door: identified as a1, nothing minted
    assert (m.area, m.pos) == ("a1", (0, 0))
    assert set(m.areas) == {"a1", "a2"}

    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 3)  # the same door again: counted, not a second exit
    assert [(e.area, e.pos, e.dir, e.to_area, e.to_pos, e.n) for e in m.exits("a1")] == [("a1", (0, 0), "DOWN", "a2", (0, 0), 2)]
    assert [(e.area, e.dir, e.to_area) for e in m.exits("a2")] == [("a2", "UP", "a1")]


def test_walking_without_a_cut_never_creates_an_exit(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    for step, x in enumerate(range(1, 6), 1): m.moved("RIGHT", "moved", view_at((x, 0)), step)
    m.moved("RIGHT", "blocked", view_at((5, 0)), 6)
    m.moved("UP", "event", view_at((5, 0)), 7)
    assert m.exits() == []
    assert list(m.areas) == ["a1"]
    assert m.pos == (5, 0)


def test_sprite_cells_do_not_overwrite_the_tile_look(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    npc = (6, 4)  # two cells right of the player
    m.see(view_at((0, 0), override={npc: "SPRITE"}), 1, tracks=[("npc", npc)])
    assert m.areas["a1"].cells[(2, 0)] == "A2,0"
    assert [(t.id, t.pos) for t in m.things()] == [("npc", (2, 0))]


def test_route_goes_around_a_bumped_edge_and_may_end_on_an_unseen_cell(tmp_path):
    m = Map(tmp_path, looks=Looks())
    m.see(view_at((0, 0)), 0)
    for step, x in enumerate(range(1, 7), 1): m.moved("RIGHT", "moved", view_at((x, 0)), step)
    m.moved("RIGHT", "blocked", view_at((6, 0)), 7)  # the edge (6,0) -> (7,0) is a wall

    route = m.route((12, 0))  # (12,0) is unseen: the route may enter it only as the last step
    assert route is not None
    at, walked = m.pos, []
    for d in route:
        walked.append((at, d))
        at = (at[0] + DELTA[d][0], at[1] + DELTA[d][1])
    assert at == (12, 0)
    assert ((6, 0), "RIGHT") not in walked


def test_viewer_files_have_the_keys_watch_run_reads(tmp_path):
    import json
    from agent.memory import Memory
    from scripts.watch_run import RunState
    (tmp_path / "trace.jsonl").write_text(json.dumps({"step": 1}) + "\n", encoding="utf-8")
    m = Map(tmp_path / "memory", looks=Looks(signs=["A0,1"]))
    m.see(view_at((0, 0)), 0)
    m.signed("a1", (0, 1), "ROUTE 1", [], "ROUTE 1")
    m.moved("RIGHT", "moved", view_at((1, 0)), 2)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 3)
    m.save()
    state = RunState(tmp_path).state(0)
    tile = next(t for t in state["tiles"] if t["place"] == "a1")
    assert {"id", "place", "x", "y", "floor", "blocked"} <= tile.keys() and tile["floor"] is True
    place = next(p for p in state["places"] if p["id"] == "a1")
    assert place["name"] == "ROUTE 1" and place["state"] == "live"
    assert place["edges"] == [{"to": "a2", "via": "DOWN", "ok": 1}]
    memory = Memory(tmp_path / "memory")
    assert {r["id"] for r in memory.rows("tiles")} == {r["id"] for r in state["tiles"]}
    assert {r["id"] for r in memory.rows("places")} == {"a1", "a2"}


def rec(area, ram_map, pos=(0, 0), xy=(0, 0), step=0):
    return {"step": step, "area": area, "pos": pos, "map": ram_map, "xy": xy}


def test_cut_separated_purity_ignores_outdoor_map_joins():
    from player.map import purity
    recs = [rec("a1", 0), rec("a1", 12), rec("a1", 12), rec("a2", 37), rec("a2", 37), rec("a2", 38)]
    got = purity(recs, outdoor={0, 12})  # a1 holds two outdoor maps (a join, not scored); a2 mixes maps 37 and 38 across one cut-less area
    assert got == {"n": 3, "purity": round(2 / 3, 4), "split_maps": {}}
    assert purity([rec("a1", 37), rec("a2", 37)], outdoor=set())["split_maps"] == {37: 2}


def test_offset_change_inside_one_ram_map_is_a_drift_event():
    from player.map import drift
    same = [rec("a1", 12, pos=(i, 0), xy=(i + 5, 3)) for i in range(3)]
    assert drift(same)["events"] == 0
    assert drift(same + [rec("a1", 12, pos=(3, 0), xy=(9, 3))])["events"] == 1  # offset 5 -> 6
    assert drift(same + [rec("a1", 0, pos=(3, 0), xy=(40, 3))])["events"] == 0  # another RAM map in the same area: an outdoor join


def test_a_cut_never_lands_in_the_area_it_left_even_when_the_rooms_look_alike(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("UP", "cut", view_at((0, 0), cut=True), 1)  # stairs to a room that looks exactly the same (shared floor looks)
    assert m.area == "a2" and set(m.areas) == {"a1", "a2"}


def test_a_new_door_into_a_room_that_looks_like_a_known_one_mints_a_new_area_unless_that_room_has_an_exit_back(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)  # a1: the bedroom
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1)  # its stairs to a2
    m.moved("RIGHT", "cut", view_at((0, 0), tag="T", cut=True), 2)  # a2's door to the town, a3
    m.moved("UP", "cut", view_at((0, 0), cut=True), 3)  # another house built from the bedroom's tiles: a1 has no exit to the town, so it is a new area
    assert (m.area, set(m.areas)) == ("a4", {"a1", "a2", "a3", "a4"})
    m.moved("DOWN", "cut", view_at((0, 0), tag="T", cut=True), 4)  # back out to the town (its known exit): then in again by the same door
    m.moved("UP", "cut", view_at((0, 0), cut=True), 5)
    assert m.area == "a4" and len(m.areas) == 4


def test_every_press_tallies_its_own_edge_and_an_exit_is_an_edge_that_cut(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    for step, y in enumerate(range(1, 4), 1): m.moved("DOWN", "moved", view_at((0, y)), step)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 4)  # the press from (0,3) cut: that edge is the exit
    m.moved("UP", "cut", view_at((0, 4)), 5)  # back at the mat, a cell further on
    m.moved("DOWN", "moved", view_at((0, 5)), 6)  # pressed down on the mat and nothing cut: its own edge, not the exit's
    assert [(e.pos, e.dir, e.n, e.tries) for e in m.exits("a1")] == [((0, 3), "DOWN", 1, 1)]
    assert m.edges[("a1", (0, 4), "DOWN")].tally == {"moved": 1}


class WallLooks(Looks):
    """Every cell south of the player is a wall look seen blocked `south` of the time; every other cell is a wall blocked for certain."""
    def __init__(self, south): super().__init__(); self.south = south
    def expect(self, look, direction, under=None, pair_only=False): return ("blocked", self.south if look.endswith(",1") else 1.0, 20)


def test_untried_edges_lead_only_to_cells_nothing_is_known_about(tmp_path):
    m = Map(tmp_path / "a", Looks()); m.see(view_at((0, 0)), 0)
    ups = m.untried("a1"); cells = m.areas["a1"].cells
    assert ups and all((at[0] + DELTA[d][0], at[1] + DELTA[d][1]) not in cells for _, at, d in ups)  # the stub says every seen cell is ground: only the unseen ones are questions


def test_a_labelled_floor_is_walkable_and_a_labelled_wall_is_not_a_question(tmp_path):
    class Guess(Looks):
        def label(self, look, teacher=False): return ("floor", "guess") if look == "A0,1" else ("wall", "guess") if look == "A1,0" else None
        def expect(self, look, direction, under=None, pair_only=False): return None
    m = Map(tmp_path / "g", Guess()); m.see(view_at((0, 0)), 0)
    assert m.believe("a1", (0, 1)) == ("floor", "measured", 1) and m.passable("a1", (0, 1), "DOWN") and m.believe("a1", (1, 0))[0] == "wall" and not m.passable("a1", (1, 0), "RIGHT")
    assert not any(at == (0, 0) and d == "RIGHT" for _, at, d in m.untried("a1"))  # a believed wall is not pressed to find out


def test_an_edge_beside_a_wall_blocked_every_time_is_not_untried(tmp_path):
    m = Map(tmp_path / "b", WallLooks(1.0)); m.see(view_at((0, 0)), 0)
    assert not any(at == (0, 0) and d == "DOWN" for _, at, d in m.untried("a1"))


def test_an_edge_is_settled_by_its_own_pair_not_by_the_look_ahead_alone(tmp_path):
    from player.looks import LookTable
    looks = LookTable(tmp_path / "l.jsonl", "r", min_trials=1)
    for _ in range(3): looks.record("wall", "DOWN", "blocked", place="p", cell=(0, 0), step=0, under="floor")  # wall bumps from floor everywhere
    assert looks.expect("wall", "DOWN", under="mat")[:2] == ("blocked", 1.0)  # ahead-only: all it knows
    assert looks.expect("wall", "DOWN", under="mat", pair_only=True) is None  # but nothing says a press from a mat bumps
    assert looks.expect("wall", "DOWN", under="floor", pair_only=True)[:2] == ("blocked", 1.0)


def test_a_route_may_end_on_a_goal_whose_edges_were_all_bumped(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    m.areas["a1"].walked.update({(0, 0), (0, 1)}); m.moved("DOWN", "moved", view_at((0, 1)), 1)
    m.moved("DOWN", "blocked", view_at((0, 1)), 2)  # bumped into the thing at (0,2) from (0,1)
    assert m.route((0, 2)) == ["DOWN"]


def box_view(layout="battle"): return View(view_at((0, 0)).cells, [], layout, (0, 0), True)


def test_a_cut_into_a_box_keeps_the_area_and_a_return_to_the_same_cells_mints_nothing(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", box_view(), 1)
    assert (m.area, m.pos, set(m.areas), m.exits()) == ("a1", (0, 0), {"a1"}, [])
    m.moved("A", "cut", view_at((0, 0), cut=True), 2)  # the battle ends on the same ground
    assert (m.area, set(m.areas), m.exits()) == ("a1", {"a1"}, [])


def test_a_battle_that_ends_where_it_began_is_the_same_place_though_people_moved(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0); m.moved("DOWN", "cut", box_view(), 1)
    gone = {(c, r): "MOVED" for c in range(10) for r in range(2)}  # 20 of 90 cells differ: 78% agree, under what a place is recognised by anywhere else
    m.moved("A", "cut", view_at((0, 0), cut=True, override=gone), 2)
    assert (m.area, m.pos, set(m.areas), m.exits()) == ("a1", (0, 0), {"a1"}, [])


def test_a_cut_into_a_box_that_ends_on_other_ground_was_an_exit_after_all(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", box_view("dialogue"), 1)
    m.moved("A", "cut", view_at((0, 0), tag="B", cut=True), 2)  # the cut landed on a box: the first open view on other ground settles it at once
    assert (m.area, set(m.areas)) == ("a2", {"a1", "a2"}) and [(e.area, e.dir, e.to_area) for e in m.exits()] == [("a1", "DOWN", "a2")]


def test_a_box_closing_on_an_unknown_room_without_a_move_is_a_new_area_at_once(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", box_view("dialogue"), 1)
    m.see(view_at((0, 0), tag="B"), 2)  # the box closes on other ground; the player never moved
    assert (m.area, set(m.areas), m.boxed) == ("a2", {"a1", "a2"}, None)
    assert [(e.area, e.dir, e.to_area) for e in m.exits()] == [("a1", "DOWN", "a2")]


def test_a_box_closing_on_the_same_room_without_a_move_restores_the_area(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", box_view("dialogue"), 1)
    m.see(view_at((0, 0)), 2)
    assert (m.area, set(m.areas), m.exits(), m.boxed) == ("a1", {"a1"}, [], None)


def chain(tmp_path):
    """a1 -DOWN-> a2 -DOWN-> a3, walked and then walked back to a1."""
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1); m.moved("DOWN", "cut", view_at((0, 0), tag="C", cut=True), 2)
    m.moved("UP", "cut", view_at((0, 0), tag="B"), 3); m.moved("UP", "cut", view_at((0, 0)), 4)
    return m


def test_the_frontier_groups_untried_edges_by_compass_direction_from_the_player(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    for step, x in enumerate(range(1, 4), 1): m.moved("RIGHT", "moved", view_at((x, 0)), step)
    front = m.frontier()
    assert sum(len(g) for g in front.values()) == len(m.untried()) and set(front) == {"UP", "DOWN", "LEFT", "RIGHT"}
    assert [(at, d) for _, at, d in front["RIGHT"]] == [((3, 0), "RIGHT")] and all(g[0][0] <= g[-1][0] for g in front.values())  # nearest first


def test_a_trip_crosses_two_areas_by_recorded_exits_and_returns_its_legs(tmp_path):
    m = chain(tmp_path)
    assert (m.area, m.trip("a1")) == ("a1", (0, [])) and m.trip("a3") == (0, [("a1", (0, 0), "DOWN"), ("a2", (0, 0), "DOWN")])
    m.fail("a2", (0, 0), "DOWN"); m.fail("a2", (0, 0), "DOWN")  # failed more often than it cut: not a way any more
    assert m.trip("a3") is None and m.trip("a2") == (0, [("a1", (0, 0), "DOWN")])


def test_save_keeps_every_edge_with_its_tally_and_the_area_extras(tmp_path):
    m = chain(tmp_path)
    m.edge("a1", (0, 0), "UP").asked["text"] += 1; m.fail("a2", (0, 0), "DOWN"); m.areas["a1"].caption = "a small room"; m.save()
    doc = json.loads((tmp_path / "map.json").read_text(encoding="utf-8"))
    edges = {(e["area"], e["dir"]): e for e in doc["edges"]}
    assert edges[("a1", "DOWN")]["tally"] == {"cut": 1} and edges[("a2", "DOWN")]["failed"] == 1 and edges[("a1", "UP")]["asked"] == {"text": 1}
    assert doc["areas"][0]["caption"] == "a small room" and doc["areas"][0]["votes"] and doc["left"]["a1"] == 1


def saved_chain(tmp_path):
    m = chain(tmp_path); m.edge("a1", (0, 0), "UP").asked["text"] += 1; m.edge("a1", (0, 0), "UP").said = "hello"; m.areas["a1"].name = "ROOM"; m.save(); return m


def test_restore_gives_back_the_exact_state_and_the_first_view_only_sets_the_origin(tmp_path):
    a = saved_chain(tmp_path); b = Map.load(tmp_path, "restore", folder=tmp_path / "again")
    assert (b.area, b.pos, b.left) == (a.area, a.pos, a.left) and {k: (e.to_area, e.to_pos, e.asked, e.said) for k, e in b.edges.items()} == {k: (e.to_area, e.to_pos, e.asked, e.said) for k, e in a.edges.items()}
    assert {i: (x.cells, x.walked, x.name) for i, x in b.areas.items()} == {i: (x.cells, x.walked, x.name) for i, x in a.areas.items()}
    here = b.area; box = View([["x"] * COLS for _ in range(ROWS)], [], "box", (0, 0), False)  # a box on the first screen must not make it forget where it is
    b.see(box, 5); assert (b.area, b.pos) == (here, a.pos)


def test_atlas_mode_keeps_geometry_and_exits_and_leaves_asked_and_said_out(tmp_path):
    saved_chain(tmp_path); doc = json.loads((tmp_path / "map.json").read_text(encoding="utf-8"))
    doc["exits"] = [{"area": "a1", "pos": [0, 0], "dir": "DOWN", "to_area": "a2", "to_pos": [0, 0], "n": 2}]  # an atlas file lists only its routable exits
    (tmp_path / "map.json").write_text(json.dumps(doc), encoding="utf-8")
    m = Map.load(tmp_path, "atlas", folder=tmp_path / "mem")
    assert m.area is None and set(m.areas) == {"a1", "a2", "a3"} and all(a.atlas for a in m.areas.values()) and m.areas["a1"].name == "ROOM"
    assert [(e.dir, e.source, bool(e.asked), bool(e.said)) for e in m.edges.values()] == [("DOWN", "atlas", False, False)]
    m.see(view_at((0, 0)), 1); assert (m.area, m.pos) == ("a1", (0, 0))


def test_stray_moves_and_bumps_do_not_outvote_the_majority_of_presses(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    e = m.edge(m.area, (0, 0), "UP"); e.tally.update(blocked=800, moved=1)
    f = m.edge(m.area, (0, 0), "DOWN"); f.tally.update(moved=800, blocked=1)
    assert m.shut(m.area, (0, 0), "UP") and not m.shut(m.area, (0, 0), "DOWN")
    assert (0, 0) not in [u[1:] for u in m.untried() if u[2] == "DOWN"]  # many moves, one bump: tried, not waiting for A


def test_a_cell_stood_on_once_does_not_outvote_a_look_table_that_says_wall(tmp_path):
    class Wall(Looks):
        def expect(self, look, direction, under=None, pair_only=False): return ("blocked", 1.0, 20)
    m = Map(tmp_path, Wall()); m.see(view_at((0, 0)), 0); a = m.areas[m.area]
    a.walked.add((3, 3)); a.stood[(3, 3)] = 1; a.walked.add((4, 3)); a.stood[(4, 3)] = 5
    assert not m.passable(m.area, (3, 3), "UP") and m.passable(m.area, (4, 3), "UP")


def test_a_walk_into_a_cut_after_a_box_press_is_an_exit_not_a_picture(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.see(View(view_at((0, 0)).cells, [], "dialogue", (0, 0), False), 1)  # Oak's text is up
    walked_in = View(view_at((0, 0), tag="B").cells, [], "open", (0, 0), True, True)  # A closed it, the game walked the player, then the fade
    m.moved("A", "cut", walked_in, 2)
    assert (m.area, set(m.areas), m.boxed) == ("a2", {"a1", "a2"}, None)


def test_the_player_cell_and_the_one_above_are_never_voted_even_when_their_looks_change(tmp_path):
    m = Map(tmp_path)
    for step in range(6): m.see(view_at((0, 0), override={PLAYER: f"P{step}", (PLAYER[0], PLAYER[1] - 1): f"H{step}"}), step)
    assert (0, 0) not in m.areas["a1"].votes and (0, -1) not in m.areas["a1"].votes
    m.ascii()
    assert {m.shown["glyphs"].get((0, 0)), m.shown["glyphs"].get((0, -1))} & {"*", "+"} == set()


def test_a_cell_showing_another_look_after_stable_views_is_a_masked_track(tmp_path):
    m = Map(tmp_path)
    for step in range(3): m.see(view_at((0, 0)), step)
    npc = (6, 4)  # two cells right of the player; its head is the cell above it
    m.see(view_at((0, 0), override={npc: "SPRITE"}), 3)
    assert m.areas["a1"].cells[(2, 0)] == "A2,0" and dict(m.areas["a1"].votes[(2, 0)]) == {"A2,0": 3}  # the sprite and its head were not voted
    assert dict(m.areas["a1"].votes[(2, -1)]) == {"A2,-1": 3}
    assert {(6, 4), (6, 3)} <= m.masked  # screen cells: the sprite and its head
    assert [(t.id, t.pos, t.look) for t in m.things()] == [("t1", (2, 0), "SPRITE")]
    assert m.tracked["t1"][0].pos == (2, 0)


def test_a_sprite_that_moves_one_cell_keeps_its_track_id(tmp_path):
    m = Map(tmp_path)
    for step in range(3): m.see(view_at((0, 0)), step)
    m.see(view_at((0, 0), override={(6, 4): "SPRITE"}), 3)
    m.see(view_at((0, 0), override={(7, 4): "SPRITE"}), 4)
    assert [(t.id, t.pos) for t in m.things()] == [("t1", (3, 0))]


def test_a_tracked_sprite_that_moves_on_its_own_becomes_a_confirmed_person(tmp_path):
    m = Map(tmp_path)
    for step in range(3): m.see(view_at((0, 0)), step)
    m.see(view_at((0, 0), override={(6, 4): "SPRITE"}), 3)
    m.see(view_at((0, 0), override={(7, 4): "SPRITE"}), 4)
    assert m.track_kind["t1"] == ["person", "confirmed"]
    assert [(t.id, t.kind, t.source) for t in m.things()] == [("t1", "person", "confirmed")]


def test_a_track_the_player_walks_onto_loses_its_label_and_its_track(tmp_path):
    m = Map(tmp_path)
    for step in range(3): m.see(view_at((0, 0)), step)
    m.see(view_at((0, 0), override={(6, 4): "SPRITE"}), 3)
    m.track_kind["t1"] = ["object", "guess"]
    m.see(view_at((0, 0)), 4)  # the sprite is gone from its cell
    for step, x in enumerate((1, 2), 5): m.moved("RIGHT", "moved", view_at((x, 0)), step)
    assert m.pos == (2, 0) and "t1" not in m.tracked and "t1" not in m.track_kind


def test_a_tracked_guessed_person_is_drawn_unchecked_and_a_p_once_confirmed(tmp_path):
    m = Map(tmp_path)
    for step in range(3): m.see(view_at((0, 0)), step)
    m.see(view_at((0, 0), override={(6, 4): "SPRITE"}), 3)
    m.track_kind["t1"] = ["person", "guess"]
    m.ascii(); assert m.shown["glyphs"][(2, 0)] == "*1"
    m.confirm("a1", (2, 0)); m.ascii(); assert m.shown["glyphs"][(2, 0)] == "p1"


def test_a_sprite_standing_on_a_labelled_cell_is_listed_once_as_the_sprite(tmp_path):
    m = Map(tmp_path, looks=Looks(signs=["A2,0"], walls=["A2,0"]))
    for step in range(3): m.see(view_at((0, 0)), step)
    assert [(t.kind, t.pos) for t in m.things() if t.pos == (2, 0)] == [("sign", (2, 0))]
    m.see(view_at((0, 0), override={(6, 4): "SPRITE"}), 3)
    assert [(t.id, t.pos) for t in m.things() if t.pos == (2, 0)] == [("t1", (2, 0))]


def test_a_cell_where_A_showed_text_is_marked_bang_not_with_a_way_out_letter(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    e = m.edge(m.area, (0, 0), "UP"); e.asked["text"] += 1; e.said = "door, is looking for you."
    text = m.ascii()
    assert m.shown["glyphs"][(0, -1)] == "!1" and not m.shown["exits"] and 'pressing A facing it showed "door, is looking for you."' in text


def test_a_cell_that_showed_text_then_nothing_is_empty_until_a_later_text_brings_its_mark_back(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    e = m.edge(m.area, (0, 0), "UP"); e.asked["text"] += 1; e.said = "door, is looking for you."; e.read_at = 1
    m.ascii(); assert m.shown["glyphs"][(0, -1)] == "!1"
    m.nothing(m.area, (0, 0), "UP", 2); e.asked["none"] += 1
    text = m.ascii()
    assert (0, -1) in m.emptied(m.area) and (0, -1) not in {at for _, at, _ in m.odd()} and "pressing A facing it" not in text and m.shown["glyphs"][(0, -1)] not in ("!1", "*1")
    e.asked["text"] += 1; e.said = "again"; e.read_at = 5; e.none_at = 0
    m.ascii(); assert m.shown["glyphs"][(0, -1)] == "!1" and (0, -1) not in m.emptied(m.area)


def test_a_tracked_sprite_on_a_cell_that_showed_nothing_is_gone_and_its_new_look_is_not_a_sprite(tmp_path):
    m = Map(tmp_path)
    for step in range(20): m.see(view_at((0, 0)), step)  # a table spot seen as one look for long
    m.see(view_at((0, 0), override={(5, 4): "SPRITE"}), 20)  # a sprite on the cell right of the player (the cell above is the player's head, never a sprite)
    assert [t.pos for t, _ in m.tracked.values()] == [(1, 0)]
    m.nothing(m.area, (0, 0), "RIGHT", 21)
    assert not m.tracked and "t1" not in m.track_kind
    for step in range(22, 26): m.see(view_at((0, 0), override={(5, 4): "EMPTY"}), step)  # the ball is gone: the spot shows an empty table
    assert not m.tracked


def test_none_at_survives_save_and_restore(tmp_path):
    m = saved_chain(tmp_path); m.edge("a1", (0, 0), "UP").none_at = 7; m.save()
    b = Map.load(tmp_path, "restore", folder=tmp_path / "again")
    assert b.edge("a1", (0, 0), "UP").none_at == 7


def test_each_arrival_is_logged_with_its_decision_and_the_log_survives_save_and_restore(tmp_path):
    m = chain(tmp_path)
    assert m.visits == [(0, "a1"), (1, "a2"), (2, "a3"), (3, "a2"), (4, "a1")]  # a box return into the same area is not an arrival
    m.save(); assert Map.load(tmp_path, "restore").visits == m.visits
    doc = json.loads((tmp_path / "map.json").read_text(encoding="utf-8")); del doc["visits"]; (tmp_path / "map.json").write_text(json.dumps(doc), encoding="utf-8")
    assert Map.load(tmp_path, "restore").visits == []  # a file saved before visits existed


def test_circling_is_two_areas_alternating_for_four_arrivals_and_never_a_third(tmp_path):
    m = Map(tmp_path)
    m.visits = [(0, "a1"), (1, "a2"), (2, "a1"), (3, "a2")]
    assert m.circling() == ("a1", "a2", 4)
    m.visits = [(0, "a3"), (1, "a1"), (2, "a2"), (3, "a1"), (4, "a2")]
    assert m.circling() == ("a1", "a2", 4)  # the tail alternates; the earlier a3 is not part of it
    m.visits = [(0, "a1"), (1, "a2"), (2, "a3")]
    assert m.circling() is None
    m.visits = [(0, "a1"), (1, "a2"), (2, "a1")]
    assert m.circling() is None  # three arrivals are not yet a circle


def test_a_place_is_named_by_the_game_or_described_by_its_ways_out_and_whether_the_run_started_there(tmp_path):
    m = chain(tmp_path)
    assert m.describe("a1").startswith("a1 (") and "no name read yet" in m.describe("a1")
    assert "2 ways out known" in m.describe("a2") and "the place you started in" in m.describe("a1")  # a1 was the first area of the run
    assert "doors" not in m.describe("a2")  # no indoors/outdoors guess
    m.signed("a1", (0, 0), "PALLET TOWN", [], "PALLET TOWN")
    assert m.describe("a1") == 'a1 (a sign here reads "PALLET TOWN")'  # how far the name reaches is not known yet


def test_each_way_out_names_where_it_led_and_marks_the_one_the_player_came_in_by(tmp_path):
    m = chain(tmp_path)  # now in a1, which the player came back to two decisions ago
    line = next(l for l in m.ascii(now=6).splitlines() if "back to" in l)
    assert "-> back to " + m.describe("a2") in line and "you came in here 2 decisions ago" in line and "crossed 1 of 1 times" in line


def test_frontier_offers_only_stand_cells_reachable_on_known_ground(tmp_path):
    cells = {(1, y): "WALL" for y in range(-5, 5)}  # a wall across the whole view: the ground beyond it is known but not reachable
    m = Map(tmp_path, Looks(walls=["WALL"]))
    m.see(room(cells), 0)
    stands = [at for group in m.frontier().values() for _, at, _ in group]
    assert stands and all(at[0] <= 0 for at in stands)  # nothing beyond the wall is offered
    assert {at for at in stands} <= set(m._search(m.area, cross=False)[1])


def test_a_look_the_player_stood_on_is_believed_ground_elsewhere_before_any_press_toward_it(tmp_path):
    from tests.player.screens import sensed
    s = sensed(tmp_path); mp = s.map; a = mp.areas[mp.area]
    a.cells[(3, 3)] = a.cells[(7, 7)] = "grassy"
    assert mp.believe(mp.area, (7, 7))[0] == "unknown"
    a.walked.add((3, 3))
    assert mp.believe(mp.area, (7, 7)) == ("floor", "measured", 1)


def test_an_edge_into_a_cell_bumped_from_another_side_is_not_untried(tmp_path):
    from tests.player.screens import sensed
    s = sensed(tmp_path); mp = s.map; a = mp.areas[mp.area]
    a.cells[(1, 0)] = "unseen-look"  # nothing believed about it: untried from (0,0) going RIGHT
    assert any(at == (0, 0) and d == "RIGHT" for _, at, d in mp.untried())
    e = mp.edge(mp.area, (1, 1), "UP"); e.tally["blocked"] += 2  # bumped into from below
    assert not any(at == (0, 0) and d == "RIGHT" for _, at, d in mp.untried())


def test_describe_says_what_the_teacher_saw_and_counts_a_cut_arrival_as_a_way_out(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1)  # first arrival into a2 by a cut: its only known way out
    m.areas["a2"].kind, m.areas["a2"].caption = "indoors", "a tiled room with a bed and TV"
    assert m.describe("a2") == "a2 (indoors, looks like a tiled room with a bed and TV, 1 way out known, no name read yet)"
    assert m.describe("a1") == "a1 (1 way out known, the place you started in, no name read yet)"  # a1's only way out is the cut it made


def test_an_old_map_file_with_seen_exits_and_without_kind_loads(tmp_path):
    m = chain(tmp_path); m.areas["a2"].kind = "outdoors"; m.save()
    assert Map.load(tmp_path, "restore").areas["a2"].kind == "outdoors"
    doc = json.loads((tmp_path / "map.json").read_text(encoding="utf-8"))
    for a in doc["areas"]: a.pop("kind"); a["seen_exits"] = [{"x": 0, "y": 1, "what": "a door"}]  # an older map: the eyes' guesses are ignored
    (tmp_path / "map.json").write_text(json.dumps(doc), encoding="utf-8")
    assert Map.load(tmp_path, "restore").areas["a2"].kind is None


def test_the_way_back_to_the_place_a_cut_came_from_is_a_legend_line_when_no_letter_marks_it(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1)  # in a2 now, with no way out known
    text = m.ascii(now=1); ax, ay = m.shown["origin"]
    line = next(l for l in text.splitlines() if "the way back to" in l)
    assert line == f"({0 - ax},{0 - ay}): the way back to {m.describe('a1')} (you came in here; you came out walking DOWN, so going back is likely walking UP from here)"


def test_the_frontier_files_an_untried_edge_under_the_side_its_unknown_lies_on_when_that_side_is_away_from_the_player(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.pos = (0, 0)
    m.untried = lambda: [(6, (5, -1), "UP"), (6, (5, 0), "RIGHT"), (2, (0, 2), "UP")]  # a fence gap up and to the right; the east edge; a hole behind the player
    front = m.frontier()
    assert front["UP"] == [(6, (5, -1), "UP")] and front["RIGHT"] == [(6, (5, 0), "RIGHT")] and front["DOWN"] == [(2, (0, 2), "UP")]


def test_a_way_back_from_a_place_never_drawn_is_not_listed(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    ghost = m._mint()  # an area with no cells
    e = m.edge(ghost, (0, 0), "DOWN"); e.tally["cut"] += 1; e.to_area, e.to_pos = "a1", (0, 0)
    assert m.back_edges("a1") == []


def test_a_planner_label_shows_in_the_description_and_survives_a_reload(tmp_path):
    m = chain(tmp_path); m.areas["a2"].label = "Mom's house"; m.save()
    assert 'you called it "Mom\'s house"' in Map.load(tmp_path, "restore").describe("a2")


def test_map_numbers_start_at_zero_and_every_odd_cell_kind_and_exit_is_a_named_mark(tmp_path):
    m = chain(tmp_path); text = m.ascii()
    (lx, _), (ly, _) = m.shown["range"]
    assert lx >= 0 and ly >= 0 and "-" not in text.split("\n")[1]  # the column numbers
    assert all(m.shown["glyphs"][c].startswith(k[:1]) for k, c in m.shown["marks"].items())


def test_the_cells_that_lead_elsewhere_are_the_exits_way_in_and_landing(tmp_path):
    m = chain(tmp_path)
    e = next(e for e in m.exits("a1") if e.dir == "DOWN")
    assert (e.pos[0], e.pos[1] + 1) in m.danger("a1")
    assert m.arrivals("a2") <= m.danger("a2")


def test_the_trail_keeps_the_cells_stood_on_in_order_once_each(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0); m.see(view_at((0, 0)), 1)
    m.moved("RIGHT", "moved", view_at((1, 0)), 2)
    assert [c for _, c in m.trail][-2:] == [m.trail[-2][1], m.pos] and len(m.trail) == 2


def test_the_door_walked_out_of_is_drawn_lt_and_walks_route_round_it(tmp_path):
    m = chain(tmp_path)
    m.edges[("a1", (0, 0), "DOWN")].to_pos = (2, 1)  # walked DOWN out of a1's door, landed on (2,1) in a2: the door is (2,0)
    m.area = "a2"; m.areas["a2"].cells.setdefault((2, 0), "door")
    m.ascii(); assert m.shown["glyphs"][(2, 0)][:1] == "<" and (2, 0) in m.danger("a2")  # a way back, not a thing to walk to


def test_relocate_follows_a_walk_the_game_made_that_the_odometer_missed(tmp_path):
    m = Map(tmp_path)
    for y in range(4): m.moved("DOWN", "moved", view_at((0, y)), y)
    m.pos = (0, 3)  # the odometer says one row further than the screen shows
    m.origin = (0, 1)
    assert m.relocate(view_at((0, 2))) == ((0, 3), (0, 2)) and m.pos == (0, 2)
    assert m.relocate(view_at((0, 2))) is None  # already where the screen fits


def test_a_walk_the_game_made_is_on_the_map_from_the_scroll_tracker_alone(tmp_path):
    m = Map(tmp_path)
    m.moved("DOWN", "moved", view_at((0, 0)), 0)
    m.moved("UP", "cut", view_at((0, -3), tag="B", cut=True), 1)  # walked in through a door, then the game walked the player 3 rows up before the first open view
    a = m._here()
    assert a.id != "a1" and m.pos == (0, -3) and {(0, 0), (0, -1), (0, -2), (0, -3)} <= a.walked and a.carried == 3
    m.see(view_at((2, -3), tag="B"), 2)  # the screen scrolled with no press: the game moved the player again
    assert m.pos == (2, -3) and (1, -3) in a.walked and a.carried == 5 and m.facing == "RIGHT"  # the game's walk turned the player


def test_leads_groups_the_untried_edges_of_the_current_area_by_compass_side(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    got = m.leads(m.area); want = {"UP": "north", "RIGHT": "east", "DOWN": "south", "LEFT": "west"}
    assert set(got["edges"]) == set(want.values()) and sum(len(us) for us in got["edges"].values()) == len(m.untried())
    assert all(want[d] == side for side, us in got["edges"].items() for _, _, d in us)


def test_leads_of_an_area_the_player_has_left_still_lists_its_untried_edges_from_where_it_stood(tmp_path):
    m = chain(tmp_path); assert m.area == "a1"
    got = m.leads("a2"); want = {"UP": "north", "RIGHT": "east", "DOWN": "south", "LEFT": "west"}
    assert got["edges"] and set(got["edges"]) == {want[d] for _, _, d in m.untried("a2", start=m.last_pos("a2"))}
    assert m.last_pos("a2") is not None


def test_the_door_the_player_came_out_of_is_not_an_untried_edge(tmp_path):
    class Door(Looks):
        def label(self, look, teacher=False): return None if look == "DOOR" else super().label(look, teacher)
        def expect(self, look, direction, under=None, pair_only=False): return None if look == "DOOR" else super().expect(look, direction, under, pair_only)
    m = Map(tmp_path / "d", Door()); m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True, override={(PLAYER[0], PLAYER[1] - 1): "DOOR"}), 1)  # out of a house door: it is right behind the landing
    assert m.area == "a2" and (0, -1) in m.way_in("a2") and m.believe("a2", (0, -1))[0] == "unknown"
    assert not any(at == (0, 0) and d == "UP" for _, at, d in m.untried("a2"))  # explore walked straight back in through it (gemma_ledger_1211 decision 28)


def test_what_is_left_to_try_never_lies_through_a_door(tmp_path, monkeypatch):
    walls = {f"A{x},{y}" for x in (-1, 1) for y in range(-6, 7)}  # a corridor one cell wide at x = 0
    m = Map(tmp_path / "c", Looks(walls=walls)); m.see(view_at((0, 0)), 0)
    assert (0, 3) in m.reach("a1")
    monkeypatch.setattr(m, "danger", lambda area=None: {(0, 2)})  # a door across the corridor
    assert (0, 3) not in m.reach("a1") and (0, 1) in m.reach("a1")
    assert not any(at[1] > 1 for _, at, _ in m.untried("a1"))  # gemma_ledger2_1211: explore walked through the house door to reach the edge behind it


def test_a_tracked_sprite_that_walks_one_cell_keeps_the_direction_it_moved(tmp_path):
    m = Map(tmp_path, Looks()); v = view_at((0, 0))
    m.see(v, 0, tracks=[(7, (6, 4))])
    m.see(v, 1, tracks=[(7, (5, 4))])  # one cell left, on its own
    assert m.heading["7"] == "LEFT" and m.track_kind[7] == ["person", "confirmed"]


def test_a_lost_battle_that_ends_in_a_known_place_lands_there_and_a_place_stored_twice_is_not_stored_again(tmp_path):
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1); assert m.area == "a2"  # a door
    m.moved("UP", "cut", box_view(), 2); m.moved("A", "cut", view_at((0, 0), cut=True), 3)  # a battle, lost: home again, through no door
    assert (m.area, m.pos, set(m.areas)) == ("a1", (0, 0), {"a1", "a2"})
    m.areas["a3"] = __import__("copy").deepcopy(m.areas["a1"]); m.areas["a3"].id = "a3"; m.area = "a3"  # the same ground kept twice
    m.moved("UP", "cut", box_view(), 4); m.moved("A", "cut", view_at((0, 0), cut=True), 5)
    assert (m.area, set(m.areas)) == ("a3", {"a1", "a2", "a3"})


def test_a_labelled_cell_is_named_nearest_first_and_drawn_as_an_n_mark(tmp_path):
    m = Map(tmp_path, looks=Looks(walls=["PLATE", "WALL"])); m.see(room({(1, 1): "PLATE", (3, 1): "PLATE", (0, 1): "WALL"}), 0)
    m.known.name("PLATE", "sign or notice", "v", "MART")
    assert m.labelled() == [((1, 1), "MART", "PLATE"), ((3, 1), "MART", "PLATE")]
    m.ascii(); assert m.shown["glyphs"][(1, 1)] == "n1" and m.shown["marks"]["n1"] == (1, 1) and m.shown["glyphs"][(3, 1)] == "n2" and "n a written name on the map" in m.ascii()


def test_unentered_doors_skip_the_one_in_the_way_in_the_doored_one_and_the_one_that_did_not_open(tmp_path, monkeypatch):
    m = Map(tmp_path, looks=Looks()); m.known.name("DOOR", "door or entrance")
    m.see(room({(-3, 1): "DOOR", (-1, 1): "DOOR", (1, 1): "DOOR", (3, 1): "DOOR"}), 0)
    e = m.edge("a1", (3, 0), "DOWN"); e.tally["cut"] += 1  # a cut measured into (3, 1): a door already gone through
    monkeypatch.setattr(m, "way_in", lambda area=None: {(-3, 1): "a0"})  # the door the player came out of
    m.no_door.add(("a1", (1, 1)))  # a walk into it found it shut
    assert [c for _, c in m.unentered()] == [(-1, 1)] and m.unentered()[0][0] == m.steps_to(m.reach("a1"), (-1, 1))


def test_labelled_names_and_doors_show_their_marks_and_a_door_beside_a_name_says_so(tmp_path):
    from player import card
    m = Map(tmp_path, looks=Looks(walls=["PLATE"])); m.known.name("PLATE", "sign or notice", "v", "MART")
    m.known.name("DOOR", "door or entrance")
    m.see(room({(1, 1): "PLATE", (3, 1): "DOOR", (-3, 1): "DOOR"}), 0); m.ascii()
    mark = {c: k for k, c in m.shown["marks"].items()}
    assert m.shown["glyphs"][(1, 1)] == mark[(1, 1)] and mark[(1, 1)].startswith("n")
    lines = card.written_lines(m)
    assert lines == [f"Written on the map here: MART ({mark[(1, 1)]}, 2 steps away).",
                     f"Doors not gone through here: {mark[(3, 1)]} (4 steps away, beside {mark[(1, 1)]} MART), {mark[(-3, 1)]} (4 steps away). walk_to the mark to go in."]


def test_ways_on_names_the_nearest_door_first_with_its_mark(tmp_path):
    from player import card
    m = Map(tmp_path, looks=Looks()); m.known.name("DOOR", "door or entrance")
    m.see(room({(1, 1): "DOOR"}), 0); m.ascii()
    assert card.ways(m)[:2] == ["Ways on from here:", "  explore: goes through the nearest door not gone through (+1), then untried edges."]


def test_a_door_is_what_walking_measured_not_how_it_looks(tmp_path):
    m = Map(tmp_path, looks=Looks(walls=["SHUT"], cuts=["MAT"]))
    m.known.name("SHUT", "door or entrance"); m.known.name("GUESS", "door or entrance"); m.known.name("PLATE", "door or entrance", "v", "MART")
    m.see(room({(-3, 1): "SHUT", (-1, 1): "GUESS", (1, 1): "PLATE", (3, 1): "MAT", (5, 1): "ODD"}), 0)
    assert sorted(c for _, c in m.unentered()) == [(-1, 1), (3, 1)]  # bumped without a cut, a plate and a merely rare look are no doors; a look that led out is one, named or not


def test_the_places_list_says_what_was_heard_in_each_part_and_how_long_was_spent_there(tmp_path):
    from player import card
    m = Map(tmp_path, looks=Looks()); m.see(room({}), 0)
    m.signed("a1", (0, -3), "NORTH TOWN", [], "NORTH TOWN"); m.signed("a1", (0, 3), "SOUTH ROAD", [], "SOUTH ROAD"); m.spent["NORTH TOWN"] = 4
    said = [{"area": "a1", "pos": [0, -2], "faced_cell": [], "text": "The shop is up here."}, {"area": "a1", "pos": [0, 2], "faced_cell": [], "text": "Wild RAT appeared! 10/ 12"},
            {"area": "a1", "pos": [0, 2], "faced_cell": [0, 3], "text": "Watch the ledges."}]
    lines = card.signposts(m, "a1", said)
    north = lines.index(next(l for l in lines if l.startswith('    "NORTH TOWN"'))); south = lines.index(next(l for l in lines if l.startswith('    "SOUTH ROAD"')))
    assert "4 decisions spent here" in lines[north] and "no decision made here yet" in lines[south]
    assert lines[north + 1] == '      heard: "The shop is up here."' and lines[south + 1] == '      heard: "Watch the ledges."' and not any("RAT" in l for l in lines)  # battles are no fact about a place


def test_a_room_is_left_back_to_the_place_whose_door_led_in_from_a_few_cells_off(tmp_path):
    m = Map(tmp_path, looks=Looks())
    m.edges[("a1", (8, -5), "UP")] = Edge("a1", (8, -5), "UP", 1, "measured", Counter(cut=1), "a2", (0, 0))
    assert m._linked("a1", Edge("a2", (1, -1), "DOWN", 2)) and m._linked("a1", Edge("a2", (3, -1), "DOWN", 2)) and not m._linked("a1", Edge("a3", (1, -1), "DOWN", 2))
    assert not m._linked("a1", Edge("a2", (9, 0), "DOWN", 2))  # far from where the door led in: another building with the same rooms


def test_a_room_only_ever_left_is_reached_by_walking_back_in_where_it_let_out(tmp_path):
    m = Map(tmp_path, looks=Looks()); m.see(room({}), 0)
    m.edges[("a1", (0, 0), "A")] = Edge("a1", (0, 0), "A", 1, "measured", Counter(cut=1), "a2", (0, 0))  # entered on a scripted walk: no walkable door
    m.edges[("a2", (0, 3), "DOWN")] = Edge("a2", (0, 3), "DOWN", 2, "measured", Counter(cut=1), "a1", (2, 2))
    assert m.trip("a2")[1] == [("a1", (2, 2), "UP")]


def test_a_route_goes_round_a_person_standing_on_screen(tmp_path):
    from types import SimpleNamespace
    m = Map(tmp_path, looks=Looks()); m.see(room({}), 0)
    m.tracked["t1"] = (SimpleNamespace(area="a1", pos=(0, 1)), None)
    assert (0, 1) not in m._search("a1")[1] and (0, 1) in m._search("a1", goal=(0, 1))[1]


def test_one_silent_press_leaves_a_rare_thing_to_try_again_and_a_second_settles_it(tmp_path):
    shelf, balls = "SHELF", ("BALL1", "BALL2", "BALL3")
    cells = {(x, 0): "FL" for x in range(-4, 5)}
    cells.update({(x, 1): shelf for x in (-4, -3, -2, 2, 3, 4)})
    cells.update({(-1, 1): balls[0], (0, 1): balls[1], (1, 1): balls[2]})
    m = Map(tmp_path, looks=Looks(walls=[shelf, *balls])); m.see(room(cells), 0)
    tried = lambda: [at for _, _, at, _, _ in m.to_try("a1")]
    assert (0, 1) in tried()
    m.edge("a1", (0, 0), "DOWN").asked["none"] += 1; assert (0, 1) in tried()  # pressed once mid-scene: no answer yet (vb17_1: Oak)
    m.edge("a1", (0, 0), "DOWN").asked["none"] += 1; assert (0, 1) not in tried()


def test_a_cell_walked_once_that_now_shows_a_one_off_look_is_left_to_check(tmp_path):
    cells = {(x, y): "FL" for x in range(-4, 5) for y in range(-4, 2)}
    m = Map(tmp_path, looks=Looks()); m.see(room(cells), 0)
    m.areas["a1"].walked.add((0, -1)); m.areas["a1"].cells[(0, -1)] = "OAK"  # crossed in the opening walk; somebody stands there now
    assert (0, -1) in [at for _, _, at, _, _ in m.to_try("a1")]


def test_leaving_a_room_entered_on_a_scripted_walk_lands_back_in_the_place_it_was_walked_from(tmp_path):
    m = Map(tmp_path, looks=Looks()); m.see(room({}), 0)
    m.edges[("a1", (9, 9), "UP")] = Edge("a1", (9, 9), "UP", 1, "measured", Counter(cut=1), "a3", (0, 0))  # a door used once: the town has a walked exit
    m.edges[("a1", (5, -4), "A")] = Edge("a1", (5, -4), "A", 2, "measured", Counter(cut=1), "a2", (0, -8))  # walked into the lab by the game
    assert m._linked("a1", Edge("a2", (0, 0), "DOWN"))
