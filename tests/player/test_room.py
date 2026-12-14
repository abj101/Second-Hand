"""The room view: a text map of what was measured, and the world actions go / step / use read back against it."""
from types import SimpleNamespace

from bench.executor import DELTA
from player import act, card, decide
from player.looks import LookTable
from tests.player.screens import FLOOR, Script, sensed, set_kind, view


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


def test_a_cell_never_seen_inside_the_map_is_unknown_and_a_floor_cell_unlike_the_rest_is_marked(tmp_path):
    s = sensed(tmp_path); cells = s.map.areas[s.map.area].cells; del cells[(3, 3)]; cells[(0, 4)] = "mat"
    for at in ((-4, -4), (-4, -3), (-3, -4)): cells[at] = "rare" if at == (-4, -4) else "w"  # a rare look boxed in by walls: nothing reaches it
    for d in ("UP", "DOWN", "LEFT", "RIGHT"):
        for _ in range(3): s.looks.record("w", d, "blocked", place="p", cell=(0, 0), step=0)
    s.map.ascii(); g = s.map.shown["glyphs"]
    assert g[(3, 3)] == "?" and g[(0, 4)] == "+1" and g[(-4, -4)][:1] != "+"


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


def test_map_numbers_stay_put_as_the_map_grows_and_journal_lines_say_where_the_player_ended(tmp_path):
    s = house(tmp_path); mp = s.map; mp.ascii()
    before = mp.shown["origin"]
    for x in range(6, 9): mp.areas[mp.area].cells[(x, 0)] = FLOOR  # a doorway east opens more floor
    del mp.areas[mp.area].cells[(5, 0)]
    mp.areas[mp.area].walked.update({(5, 0), (6, 0)}); text = mp.ascii()
    assert mp.shown["origin"] == before and "@ = you at (4,4)" in text and mp.at() == "(4,4)"
    n = s.journal.open(1, "go to (4,6)", "head for the mats"); s.journal.close(n, wake="arrived", effects=["view_scrolled"], outcome="", key="go a1 (0, 2)", new=[], at=f"now at {mp.at()}")
    assert s.journal.lines()[-1].endswith("Now at (4,4).")




def test_a_room_that_fits_is_drawn_whole_even_beyond_the_window_round_the_player(tmp_path):
    s = sensed(tmp_path); a = s.map.areas[s.map.area]
    a.walked |= {(0, y) for y in range(-9, 1)}; a.cells[(0, -10)] = "oak"  # walked up to the row below him, now back at the door 10 rows down
    s.map.ascii(); assert (0, -10) in s.map.shown["glyphs"]
    a.walked |= {(0, y) for y in range(-30, -9)}; s.map.ascii(); assert (0, -10) not in s.map.shown["glyphs"]  # too tall to fit: only the window round the player
