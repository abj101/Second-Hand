import json
"""Map keeps one frame per area: exits only at measured cuts, sprites never overwrite tiles, names only from game text."""
from bench.executor import DELTA
from player.map import Map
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


def test_sign_text_names_cells_first_seen_afterwards_and_not_earlier_ones(tmp_path):
    m = Map(tmp_path, looks=Looks(signs=["A0,1"]))  # the cell below the player is a sign
    m.see(view_at((0, 0)), 0)  # x = -4..5 seen before the sign is read
    m.name_here("ROUTE 1", 1)
    m.moved("RIGHT", "moved", view_at((1, 0)), 2)  # x = 6 is first seen now
    assert m.region(pos=(6, 0)) == "ROUTE 1"
    assert m.region(pos=(5, 0)) is None
    assert m.region(pos=(-4, 0)) is None


def test_dialogue_from_a_person_does_not_name_the_area(tmp_path):
    person_below = {(4, 5): "PERSON"}  # the cell the player faces after stepping DOWN
    m = Map(tmp_path, looks=Looks(people=["PERSON"]))
    m.see(view_at((0, 0), override=person_below), 0)
    m.moved("DOWN", "event", view_at((0, 0), override=person_below), 1)
    m.name_here("OAK SAYS HI", 2)
    m.moved("RIGHT", "moved", view_at((1, 0)), 3)
    assert m.region(pos=(6, 0)) is None


def test_viewer_files_have_the_keys_watch_run_reads(tmp_path):
    import json
    from agent.memory import Memory
    from scripts.watch_run import RunState
    (tmp_path / "trace.jsonl").write_text(json.dumps({"step": 1}) + "\n", encoding="utf-8")
    m = Map(tmp_path / "memory", looks=Looks(signs=["A0,1"]))
    m.see(view_at((0, 0)), 0)
    m.name_here("ROUTE 1", 1)
    m.moved("RIGHT", "moved", view_at((1, 0)), 2)  # x = 6 is first seen after the name: it is in ROUTE 1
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


def test_text_read_facing_an_unlabelled_cell_or_a_second_line_never_names_the_area(tmp_path):
    m = Map(tmp_path, looks=Looks())  # nothing is a sign
    m.see(view_at((0, 0)), 0)
    m.name_here("ROUTE 1", 1)
    assert m.areas["a1"].name is None
    s = Map(tmp_path, looks=Looks(signs=["A0,1"]))
    s.see(view_at((0, 0)), 0)
    s.name_here("Shades of your journey\nPALLET TOWN\nROUTE 1", 1)  # the first qualifying line wins
    assert s.areas["a1"].name == "PALLET TOWN"


def rec(area, ram_map, pos=(0, 0), xy=(0, 0), region=None, named=False, step=0):
    return {"step": step, "area": area, "pos": pos, "map": ram_map, "xy": xy, "region": region, "named": named}


def test_cut_separated_purity_ignores_outdoor_map_joins():
    from player.map import purity
    recs = [rec("a1", 0), rec("a1", 12), rec("a1", 12), rec("a2", 37), rec("a2", 37), rec("a2", 38)]
    got = purity(recs, outdoor={0, 12})  # a1 holds two outdoor maps (a join, not scored); a2 mixes maps 37 and 38 across one cut-less area
    assert got == {"n": 3, "purity": round(2 / 3, 4), "split_maps": {}}
    assert purity([rec("a1", 37), rec("a2", 37)], outdoor=set())["split_maps"] == {37: 2}


def test_name_attachment_is_scored_only_on_steps_after_a_name():
    from player.map import name_attachment
    recs = [rec("a1", 12, region="ROUTE 1"), rec("a1", 12, region=None, named=True), rec("a1", 12, region="ROUTE 1", named=True), rec("a1", 12, region="PALLET TOWN", named=True)]
    got = name_attachment(recs, {12}, {12: "Route 1"})
    assert (got["n"], got["right"], got["attachment"]) == (2, 1, 0.5)  # the first step precedes any name; the unlabelled cell has no region
    assert got["coverage"] == round(2 / 3, 4)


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


def test_a_cut_into_a_box_that_ends_on_other_ground_was_an_exit_after_all(tmp_path):
    m = Map(tmp_path)
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", box_view("dialogue"), 1)
    m.moved("A", "cut", view_at((0, 0), tag="B", cut=True), 2)
    assert (m.area, set(m.areas)) == ("a1", {"a1"})  # held as boxed: the screen after a press made in a box is not a place yet
    m.moved("DOWN", "moved", view_at((0, 1), tag="B"), 3)  # a move press that moves the player settles it
    assert (m.area, set(m.areas)) == ("a2", {"a1", "a2"}) and [(e.area, e.dir, e.to_area) for e in m.exits()] == [("a1", "DOWN", "a2")]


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
