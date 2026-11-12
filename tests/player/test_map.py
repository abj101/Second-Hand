"""Map keeps one frame per area: exits only at measured cuts, sprites never overwrite tiles, names only from game text."""
from bench.executor import DELTA
from player.map import Map
from player.senses import COLS, PLAYER, ROWS, View


class Looks:
    """Stub look table: every look is passable ground; some looks are labelled person or sign."""
    def __init__(self, people=(), signs=()): self.people, self.signs = set(people), set(signs)
    def label(self, look): return ("person", "measured") if look in self.people else ("sign", "measured") if look in self.signs else None
    def expect(self, look, direction): return ("moved", 1.0, 10)


def view_at(at, tag="A", cut=False, override=None):
    """A 9x10 view of a synthetic world where every cell's look is unique: f"{tag}{x},{y}" of its world position."""
    cells = [[f"{tag}{at[0] + c - PLAYER[0]},{at[1] + r - PLAYER[1]}" for c in range(COLS)] for r in range(ROWS)]
    for (c, r), look in (override or {}).items(): cells[r][c] = look
    return View(cells, [], "open", tuple(at), cut)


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


def test_route_goes_around_a_bumped_edge_and_ends_on_a_frontier_cell(tmp_path):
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
    assert walked[-1][0] in m.frontier()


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
