import json
from itertools import takewhile
from types import SimpleNamespace

from player import card, notes
from player.map import Thing
from player.senses import COLS, PLAYER, ROWS
from tests.player.screens import FLOOR, glyph_rows, sensed, view


def add_exit(s, pos, d, to, n=1, tries=1):
    e = s.map.edge(s.map.area, pos, d); e.tally.update(cut=n, moved=tries - n); e.to_area, e.to_pos = to, (0, 0)


CURSOR_ROWS = dict(r14="         ▶FIGHT PKMN", r16="          ITEM  RUN")


def test_choiceless_text_is_not_a_menu(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r14="HELLO THERE", r16="WHAT NOW")))
    assert card.kind(s) == "text"


def pick(s, text, kind="pick", target=None, new=(), cont=False):
    """A decision on the journal: the option `text` of `kind` picked, and what it gave."""
    if target is None and '"' in text: target = next(o.target for o in card.options(s, wide=True) if o.kind == kind and o.target["text"] == text.split('"')[1])  # the row as the menu lists it
    n = s.journal.open(0, text, ""); s.journal.close(n, wake="finished", effects=[], outcome="", key=card.okey(kind, target, s), new=list(new), cont=cont)


def test_the_option_key_ignores_wording_and_counts_the_place_not_the_text(tmp_path):
    s = sensed(tmp_path)
    d = card.Dest("exit", "a1", (1, 0), "UP")
    assert card.okey("exit", d, s) == card.okey("exit", card.Dest("exit", "a1", (1, 0), "UP", name="the door"), s) != card.okey("exit", card.Dest("exit", "a1", (1, 0), "DOWN"), s)
    assert card.okey("frontier", card.Dest("frontier", "a1", (1, 0), "UP", "LEFT"), s) == card.okey("frontier", card.Dest("frontier", "a1", (5, 5), "DOWN", "LEFT"), s)


def lead(i="L1", quote="PROF. OAK, next door, is looking for you", **kw):
    return {"id": i, "quote": quote, "target": "PROF. OAK", "sort": "instruction", "status": "open", "where": None, **kw}


def spy_draw(monkeypatch):
    """ImageDraw spy for overlay tests: (texts, lines) of what the card drew."""
    from PIL import ImageDraw
    texts, lines, real = [], [], ImageDraw.Draw
    class Spy:
        def __init__(self, img): self.draw = real(img)
        def rectangle(self, *a, **k): return self.draw.rectangle(*a, **k)
        def textbbox(self, *a, **k): return self.draw.textbbox(*a, **k)
        def text(self, xy, label, **k): texts.append(label); return self.draw.text(xy, label, **k)
        def __getattr__(self, name): return getattr(self.draw, name)
        def line(self, xy, **k): lines.append(xy); return self.draw.line(xy, **k)
    monkeypatch.setattr(card, "ImageDraw", SimpleNamespace(Draw=Spy))
    return texts, lines


def test_state_on_a_world_screen_has_the_map_the_last_actions_and_the_action_reference_and_no_options(tmp_path):
    s = sensed(tmp_path)
    s.journal.close(s.journal.open(0, "explore north", "n"), wake="finished", effects=["view_scrolled"], outcome="o")
    text = card.state(s)
    assert "Map of this place" in text and "Last actions:" in text and "walk_to x y" not in text  # the action reference is in the system prompt
    assert "Options:" not in text and "Do something else" not in text and "(tried" not in text


def _close(s, text, wake="finished", key=None, outcome="o", note="n"):
    s.journal.close(s.journal.open(0, text, note), wake=wake, effects=["view_scrolled"], outcome=outcome, key=key)


def _recent_lines(text):
    block = text.split("Last actions:\n")[1].split("\n")
    return len(list(takewhile(lambda l: l.startswith("#"), block)))


def test_state_keeps_the_whole_map_and_at_least_three_recent_lines_on_a_big_outdoor_map(tmp_path, monkeypatch):
    s = sensed(tmp_path, goal="G" * 400)
    for i in range(10): _close(s, "explore north: " + "x" * 120, outcome="o" * 100)
    s.map.ascii(); big = "\n".join(["M" * 14] * 14)  # the drawn origin is set by the real call; the map is then 14x14
    monkeypatch.setattr(s.map, "ascii", lambda *a, **k: big)
    text = card.state(s)
    assert big in text and _recent_lines(text) >= 3 and len(text) <= card.STATE_CAP


def test_state_repeats_a_skipped_action_only_after_three_skips_in_a_row(tmp_path):
    s = sensed(tmp_path)
    skip = lambda: _close(s, "walk_to (2,1)", wake="skipped", key="walk_to 2 1", outcome="walk_to (2,1): not on known floor")
    skip(); skip()
    assert "was skipped" not in card.state(s)
    skip()
    assert "walk_to (2,1) was skipped 3 times: not on known floor" in card.state(s)


def test_state_counts_progress_only_after_three_decisions(tmp_path):
    s = sensed(tmp_path)
    _close(s, "explore north"); _close(s, "explore east")
    s.step = 3
    assert "Progress in the last" not in card.state(s)
    _close(s, "explore west"); s.step = 4
    assert "Progress in the last 10 decisions: 0 new places, 0 new texts" in card.state(s)


def test_state_shows_the_newest_plan_note_and_skips_continue(tmp_path):
    s = sensed(tmp_path)
    _close(s, "explore north", note="old plan"); _close(s, "explore east", note="walk to the lab door"); _close(s, "explore west", note="continue")
    text = card.state(s)
    assert "Your plan last turn: walk to the lab door" in text and "old plan" not in text


def test_state_lists_the_things_on_screen_in_map_numbers_and_leaves_out_a_guess(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    s.map.ascii(); ax, ay = s.map.shown["origin"]
    near = Thing("a", s.map.area, (1, 0), "look", "person", "measured", 1)
    guess = Thing("b", s.map.area, (2, 0), "look", "sign", "guess", 1)
    far = Thing("c", s.map.area, (40, 40), "look", None, "measured", 1)
    monkeypatch.setattr(s.map, "things", lambda area=None: [near, guess, far])
    text = card.state(s)
    assert "Things on screen:" in text and f"person at ({1 - ax},{-ay})" in text and "sign at" not in text
    assert "unknown" not in text


def test_state_on_a_menu_screen_shows_its_title_and_typed_field_above_the_rows(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r1="CHARMANDER", r2="  A", r3="NICKNAME", r12="  ▶YES", r14="   NO")))
    text = card.state(s)
    assert "Screen text:\n  CHARMANDER\n  A\n  NICKNAME\nMenu rows:" in text  # a name grid looks like any menu without its title (solo60_2 answered "NO" to it 9 times)


def test_state_on_a_menu_screen_lists_its_rows_with_the_cursor_marked(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    text = card.state(s)
    assert 'Menu rows:' in text and '"YES" (cursor)' in text and '  "NO"' in text and "Map of this place" not in text


def test_state_lists_a_sprite_named_wall_as_unknown_and_leaves_odd_looking_cells_to_the_map(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    s.map.ascii(); ax, ay = s.map.shown["origin"]
    wall = Thing("t1", s.map.area, (1, 0), "look", "wall", "guess", 1)
    rare = Thing("x", s.map.area, (2, 0), "look", "object", "rare", 1)
    monkeypatch.setattr(s.map, "things", lambda area=None: [wall, rare])
    text = card.state(s)
    assert f"unknown at ({1 - ax},{-ay})" in text and "wall at" not in text and f"({2 - ax},{-ay})" not in text.split("Things on screen:")[1]


def test_the_free_state_has_no_notes_section_even_when_notes_are_saved(tmp_path):
    s = sensed(tmp_path)
    notes.add(s, "OLD TOWN HINT", 1)  # written here, now
    text = card.state(s)
    assert "Notes:" not in text and "OLD TOWN HINT" not in text


def test_recalled_hits_show_once_on_the_next_state(tmp_path):
    s = sensed(tmp_path)
    s.recalled = ["text: PROF. OAK'S LAB is north"]
    first = card.state(s)
    assert "Recalled:\ntext: PROF. OAK'S LAB is north" in first and s.recalled == []
    assert "Recalled:" not in card.state(s)


def test_state_names_unexplored_edges_by_direction_and_the_places_it_went_round_in(tmp_path):
    s = sensed(tmp_path)
    front = s.map.frontier()
    line = next(l for l in card.state(s).splitlines() if l.startswith("Unexplored: "))
    assert all(f"{word} {len(front.get(d, []))}" in line for d, word in (("UP", "north"), ("RIGHT", "east"), ("DOWN", "south"), ("LEFT", "west")))
    a1, a2, a3 = s.map.area, s.map._mint(), s.map._mint()
    s.map.visits = [(1, a1), (2, a2), (3, a1), (4, a2)]; s.step = 4
    text = card.state(s)
    circle = next(l for l in text.splitlines() if l.startswith("Going in circles:"))
    assert circle.startswith("Going in circles: 4 visits between") and f"{a1} (" in circle and f"{a2} (" in circle
    assert "visited 2 times" in next(l for l in text.splitlines() if l.startswith("Where:"))
    s.map.visits = [(1, a2), (2, a1), (3, a3)]; s.step = 3
    assert "Going in circles" not in card.state(s)


def test_pressed_outward_lists_per_side_where_a_press_out_bumped_and_where_none_was_tried(tmp_path):
    s = sensed(tmp_path); m = s.map; card.state(s)
    reach = m._search(m.area, cross=False)[1]; low = max(c[1] for c in reach); bottom = sorted(c for c in reach if c[1] == low)
    m.edge(m.area, bottom[0], "DOWN").tally["blocked"] += 1
    line = card.outward(m); ax, ay = m.shown["origin"]
    south = line.split("south: ")[1].split(" |")[0]
    y = bottom[0][1] - ay
    assert f"bumped at ({bottom[0][0] - ax},{y})" in south and f"never at ({bottom[1][0] - ax}..{bottom[-1][0] - ax},{y})" in south  # every edge cell, neighbours as one range


def test_outward_ranges_join_neighbours_and_a_mark_breaks_a_range():
    assert card._runs([(1, 3, ""), (2, 3, ""), (3, 3, "+1"), (4, 3, ""), (6, 3, "")], False) == "(1..2,3),(3,3)+1,(4,3),(6,3)"
    assert card._runs([(0, 1, ""), (0, 2, ""), (0, 3, "")], True) == "(0,1..3)"


def test_places_lists_each_place_with_its_links_marked_back_or_forward(tmp_path):
    from tests.player.test_map import chain
    m = chain(tmp_path); text = "\n".join(card.places(m))
    assert '  a1 "no name" [you started here, you are here]: -> a2 forward' in text
    assert "-> a3 forward" in text and "-> a1 back, the way you first came in" in text
    assert "a3 \"no name\": -> a2 back, the way you first came in; only known way out leads back" in text




def _presses(s, moved=0, blocked=0):
    for i, d in enumerate(("UP", "LEFT")):
        s.map.edge(s.map.area, s.map.pos, d).tally.update({"moved": moved if i == 0 else 0, "blocked": blocked if i == 1 else 0})


def test_the_screen_line_says_a_place_once_a_press_moved_the_player_and_untested_before(tmp_path):
    s = sensed(tmp_path)
    assert "not yet known to be a place" in card.state(s) and "Map of this place" in card.state(s)
    s.map.came = SimpleNamespace(to_area=s.map.area, dir="UP")
    assert "Screen: a place seen from above" in card.state(s)  # walked in through a door
    s.map.came = None; _presses(s, moved=1, blocked=5)
    text = card.state(s)
    assert "Screen: a place seen from above that you walk in" in text and "Map of this place" in text


def test_an_open_screen_where_every_direction_press_bumped_is_a_still_screen_with_no_map(tmp_path):
    s = sensed(tmp_path)
    _presses(s, blocked=card.STILL)
    text = card.state(s)
    assert f"Screen: a still full screen. All {card.STILL} direction presses here moved nothing" in text and "Map of this place" not in text
    assert card.kind(s) == "world"  # information only: the actions it may take are unchanged


def test_the_screen_line_on_a_menu_names_the_cursor_row_and_how_a_menu_is_worked(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶NEW GAME", r14="   OPTION")))
    text = card.state(s)
    assert 'Screen: a menu. The cursor ▶ is on "NEW GAME".' in text and '{"do":"pick","row":"<row text>"} moves the cursor to that row and chooses it' in text and "SELECT does not choose" in text
    s.layouts["box"] = "battle"
    assert "Screen: a menu." in card.state(s)  # the teacher's label alone (it called a name choice a battle): no battle without its two health bars
    s.battle = True
    assert "Screen: a battle menu." in card.state(s)


def test_the_map_names_the_marks_next_to_the_player_and_how_to_face_them(tmp_path):
    s = sensed(tmp_path)
    card.state(s)
    x, y = s.map.pos
    s.map.shown["glyphs"].update({(x + 1, y): "*7", (x, y - 1): "#", (x - 1, y): "p1"})
    line = card.next_to(s.map)
    assert line == "Next to you: p1 LEFT (use LEFT faces it and presses A), *7 RIGHT (use RIGHT faces it and presses A)."
    s.map.shown["glyphs"][(x, y + 1)] = "<1"
    assert "<1 DOWN (a way out: step DOWN to go through)" in card.next_to(s.map)


def test_a_name_grid_is_described_as_a_field_to_type_into_not_rows_to_choose(tmp_path):
    """gemma_lab_1210: told 'A chooses the row', the model picked letter rows and typed 'AJRRRRRR'; told it is a field, it typed the name (6 of 6 offline)."""
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r1="NICKNAME", r4=" ▶A B C D E F G H I", r6="  J K L M N O P Q R", r8="  S T U V W X Y Z")))
    text = card.state(s)
    assert "Screen: a name-entry grid: a field to type a name into" in text and '{"do":"type"' in text
    assert "Grid rows (letters, not choices):" in text and "Menu rows:" not in text and "A chooses the row" not in text


def test_places_says_what_is_left_to_try_by_side_for_a_place_with_untried_edges(tmp_path):
    from player.map import Map
    from tests.player.test_map import view_at
    m = Map(tmp_path); m.see(view_at((0, 0)), 0)
    text = "\n".join(card.places(m))
    assert any(f"Left to try: {side} " in text for side in ("north", "east", "south", "west"))


def test_working_names_the_lead_until_it_has_nothing_untried_left():
    from types import SimpleNamespace
    edges = {"north": [(1, (0, 0), "UP")] * 3}
    mp = SimpleNamespace(areas={"a4": None}, leads=lambda a: {"edges": edges, "things": []})
    s = SimpleNamespace(map=mp, lead={"place": "a4", "side": "north", "since": 13})
    assert card.working(s) == ["Working on: exploring a4 north since decision 13; 3 edges left there."]
    edges.clear()
    assert card.working(s) == ["Finished: exploring a4 north has nothing untried left."] and s.lead is None


def test_an_explore_lead_has_its_own_option_key():
    from types import SimpleNamespace
    s = SimpleNamespace(view=SimpleNamespace(layout="open"), map=SimpleNamespace(area="a3"))
    assert card.okey("explore", {"place": "a4", "side": "north"}, s) == "explore a4 north" and card.okey("explore", {"side": None}, s) == "explore a3"  # gemma_ledger3_1211 crashed on a refused explore


def test_the_users_instructions_come_first_in_the_state(tmp_path):
    s = sensed(tmp_path); s.steer = ["Do not nickname your Pokémon."]
    text = card.state(s)
    assert "Your user's instructions (follow them; they come before your goal and plans):\n  - Do not nickname your Pokémon." in text
    assert text.index("Your user's instructions") < text.index("Goal:")
