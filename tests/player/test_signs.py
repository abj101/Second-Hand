"""Names from signs: what a sign names, which part of the map a name covers, and heading for a place only named on a sign."""
from types import SimpleNamespace

from player import card, teacher
from player.map import Map
from player.signs import heading, split
from tests.player.test_map import Looks, view_at


def test_a_sign_names_its_ground_only_when_it_opens_with_the_name_of_a_town_road_or_area():
    road = [("ROUTE 1", "road or route"), ("PALLET TOWN", "town or city"), ("VIRIDIAN CITY", "town or city")]
    assert heading("ROUTE 1 PALLET TOWN - VIRIDIAN CITY", road) == ("ROUTE 1", ["PALLET TOWN", "VIRIDIAN CITY"])
    assert heading("VIRIDIAN CITY The Eternally Green Paradise", [("VIRIDIAN CITY", "town or city"), ("The Eternally Green Paradise", "land area")]) == ("VIRIDIAN CITY", [])
    assert heading("Welcome to Mabe Village!", [("Mabe Village", "town or city")]) == ("Mabe Village", [])
    assert heading("OAK POKEMON RESEARCH LAB", [("OAK", "person"), ("VIRIDIAN CITY", "town or city")]) == ("", [])
    assert heading("Thieves at MT. MOON!", [("MT. MOON", "land area")]) == ("", []) and heading("Beware of the dog.", []) == ("", [])


def test_the_line_between_two_signs_runs_where_the_ground_changes_and_a_third_name_splits_again():
    look = lambda y: "GRASS" if y < 4 else "SAND" if y < 15 else "SNOW"
    cells = {(x, y): look(y) for x in range(6) for y in range(20)}
    two = split(cells, {(1, 1): "NORTH", (4, 12): "MIDDLE"})
    assert two[(5, 3)] == "NORTH" and two[(0, 4)] == "MIDDLE"  # not halfway (6): the grass ends at 3
    three = split(cells, {(1, 1): "NORTH", (4, 12): "MIDDLE", (2, 18): "SOUTH"})
    assert [three[(0, y)] for y in (3, 4, 14, 15)] == ["NORTH", "MIDDLE", "MIDDLE", "SOUTH"]
    assert set(split(cells, {(1, 1): "NORTH"}).values()) == {"NORTH"} and split(cells, {}) == {}


def test_names_no_straight_line_parts_go_to_the_nearest_sign():
    cells = {(x, y): "G" for x in range(9) for y in range(9)}
    got = split(cells, {(0, 0): "A", (8, 8): "A", (4, 4): "B"})
    assert got[(1, 1)] == "A" and got[(4, 5)] == "B"


def road(tmp_path):
    """A map 16 rows tall: a town's sign at the bottom, a road's sign above it."""
    m = Map(tmp_path, looks=Looks()); m.see(view_at((0, 0)), 0)
    for step, y in enumerate(range(-1, -8, -1), 1): m.moved("UP", "moved", view_at((0, y)), step)
    m.signed("a1", (1, 2), "PALLET TOWN", [], "PALLET TOWN")
    return m


def test_one_name_says_where_its_sign_is_and_two_names_split_the_place(tmp_path):
    m = road(tmp_path); assert m.region() is None and not m.unfound()
    assert "is not known until a sign with another name is read" in card.signposts(m, "a1")[0] and "9 south and 1 east of you" in card.signposts(m, "a1")[0]
    m.signed("a1", (1, -6), "ROUTE 1", ["PALLET TOWN", "VIRIDIAN CITY"], "ROUTE 1 PALLET TOWN - VIRIDIAN CITY")
    assert m.region() == "ROUTE 1" and m.region(pos=(0, 3)) == "PALLET TOWN" and m.describe("a1", m.pos) == "ROUTE 1 (part of a1)"


def test_a_place_only_named_on_a_sign_is_looked_for_away_from_the_known_end_of_its_road(tmp_path):
    m = road(tmp_path); m.signed("a1", (1, -6), "ROUTE 1", ["PALLET TOWN", "VIRIDIAN CITY"], "ROUTE 1 PALLET TOWN - VIRIDIAN CITY")
    assert m.unfound() == {"VIRIDIAN CITY": ("a1", "ROUTE 1", "PALLET TOWN", "north")} and m.target("VIRIDIAN CITY") == ("a1", "VIRIDIAN CITY") and m.target("OZ") is None
    assert "likely lies north" in card.signposts(m, "a1")[-1]
    edges = [(1, (0, 3), "DOWN"), (4, (0, -11), "UP"), (1, (0, -7), "LEFT")]
    assert m.toward(edges, "north") == [edges[1], edges[2], edges[0]]  # further that way first, and none is ruled out
    m.signed("a1", (1, -11), "VIRIDIAN CITY", [], "VIRIDIAN CITY"); assert not m.unfound()


def test_signs_survive_save_and_restore(tmp_path):
    m = road(tmp_path); m.save(); assert Map.load(tmp_path, looks=Looks()).signs == m.signs


def test_the_names_of_a_text_come_back_as_pairs_and_a_wrong_reply_is_none():
    ask = lambda data: teacher.names_in(SimpleNamespace(ask=lambda *a, **k: SimpleNamespace(data=data)), "ROUTE 1")
    assert ask({"names": [{"name": "ROUTE 1", "is": "road or route"}, {"name": "X", "is": "nonsense"}, "Y"]}) == [("ROUTE 1", "road or route")]
    assert ask(None) == [] and ask({"names": "ROUTE 1"}) == []
