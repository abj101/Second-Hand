"""The scripted navigation policy: an unvisited exit first, else the frontier cell in the biggest direction."""
from player.map import Map
from player.senses import COLS, PLAYER, ROWS, View
from scripts.nav_check import pick


class Looks:
    """Stub look table: every look is passable ground unless it is a wall or a cut."""
    def __init__(self, cuts=()): self.cuts = set(cuts)
    def label(self, look, teacher=False): return None
    def expect(self, look, direction, under=None, pair_only=False): return ("cut", 1.0, 10) if look in self.cuts else ("moved", 1.0, 10)


def view_at(at, tag="A", cut=False):
    cells = [[f"{tag}{at[0] + c - PLAYER[0]},{at[1] + r - PLAYER[1]}" for c in range(COLS)] for r in range(ROWS)]
    return View(cells, [], "open", tuple(at), cut)


def test_pick_takes_the_exit_into_an_area_never_stood_in_before_any_frontier_walk(tmp_path):
    m = Map(tmp_path, looks=Looks())
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1)  # the cut makes a1 -> a2 an exit
    m.moved("UP", "cut", view_at((0, 0)), 2)  # back in a1
    m.areas["a2"].walked.clear()  # a2 was never stood in: its exit is unvisited
    e = next(x for x in m.exits("a1"))
    assert pick(m) == [{"do": "walk_to", "x": e.pos[0], "y": e.pos[1] + 1}]  # through the exit's way-out letter (DOWN), not a frontier cell


def test_pick_skips_an_exit_whose_area_was_already_visited_and_walks_the_biggest_frontier_direction(tmp_path):
    m = Map(tmp_path, looks=Looks())
    m.see(view_at((0, 0)), 0)
    m.moved("DOWN", "cut", view_at((0, 0), tag="B", cut=True), 1)
    m.moved("UP", "cut", view_at((0, 0)), 2)  # a2 was stood in: its exit is not chosen for being unvisited
    front = m.frontier()
    assert front, "a fresh view has untried edges"
    steps, cell, press = front[max(front, key=lambda d: len(front[d]))][0]
    expected = ([] if steps == 0 else [{"do": "walk_to", "x": cell[0], "y": cell[1]}]) + [{"do": "step", "dir": press, "n": 1}]
    assert pick(m) == expected


def test_pick_presses_the_untried_edge_under_the_player_instead_of_walking_to_its_own_cell(tmp_path):
    m = Map(tmp_path, looks=Looks())
    m.see(view_at((0, 0)), 0)
    front = m.frontier()
    assert any(steps == 0 for bucket in front.values() for steps, _, _ in bucket), "the player's own cell has an untried edge"
    assert [a["do"] for a in pick(m)] == ["step"]
