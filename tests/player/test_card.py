import json
from itertools import takewhile
from types import SimpleNamespace

from player import card
from player.map import Thing
from player.senses import COLS, PLAYER, ROWS
from tests.player.screens import FLOOR, glyph_rows, letters, sensed, view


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
    assert "Your plan last turn" not in card.state(s)  # not while walking: it was repeated
    s.view = view("dialogue"); text = card.state(s)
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


def test_state_names_unexplored_edges_by_direction_and_the_places_it_went_round_in(tmp_path):
    s = sensed(tmp_path)
    last = card.state(s).split("Ways on from here:")[1].splitlines()[1:]  # the last thing in the state, every side that has some, one a line
    assert sorted(last) == sorted(f"  explore {side}: {len(us)} untried edges ahead" for side, us in s.map.leads(s.map.area)["edges"].items()) and last
    a1, a2, a3 = s.map.area, s.map._mint(), s.map._mint()
    s.map.visits = [(1, a1), (2, a2), (3, a1), (4, a2)]; s.step = 4
    text = card.state(s)
    circle = next(l for l in text.splitlines() if l.startswith("Going in circles:"))
    assert circle.startswith("Going in circles: 4 visits between") and f"{a1} (" in circle and f"{a2} (" in circle
    assert "visited 2 times" in next(l for l in text.splitlines() if l.startswith("Where:"))
    s.map.visits = [(1, a2), (2, a1), (3, a3)]; s.step = 3
    assert "Going in circles" not in card.state(s)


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
    assert 'Screen: a menu. The cursor ▶ is on "NEW GAME".' in text and '{"do":"pick","row":"<row text>"} moves the cursor to that row and chooses it' in text and "SELECT" not in text and "A chooses" not in text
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
    assert line == "Next to you: p1 LEFT (use LEFT), *7 RIGHT (use RIGHT)."
    s.map.shown["glyphs"][(x, y + 1)] = "<1"
    assert "<1 DOWN (a way out: walk_to <1 to go through)" in card.next_to(s.map)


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
    edges = [(1, (0, 0), "UP")] * 3
    mp = SimpleNamespace(areas={"a4": None}, last_pos=lambda a: (0, 0), pool=lambda a, name, start: edges)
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


def battle(tmp_path, **rows):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(**rows))); s.battle = True
    return s


def test_a_battle_menu_lists_all_four_choices_the_unreadable_pkmn_word_is_no_choice(tmp_path):
    """The battle box reads '?       ?▶FIGHT ?? ?' and '?       ? ITEM  RUN?': the '??' is PKMN, the '?' after RUN the border."""
    s = battle(tmp_path, r14="?       ?▶FIGHT ?? ?", r16="?       ? ITEM  RUN?")
    assert [e[2] for e in card.menu(s)[1]] == ["FIGHT", "ITEM", "RUN"]
    s.battle = False; assert [e[2] for e in card.menu(s)[1]] == ["FIGHT", "ITEM", "RUN"]  # the battle flag comes and goes between frames: one menu was stored as two
    assert card.entry(s, "run") == {"row": 1, "col": 1, "text": "RUN"} and card.entry(s, "NOPE") is None


def test_a_party_row_with_no_letters_takes_the_name_on_the_row_above(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r13=" ??ASH       ?7", r14="▶?? ????????? 10/ 22")))
    s.letters = letters("0123456789/")  # the level's digits and slash are read too
    assert [e[2] for e in card.menu(s)[1]] == ["ASH"] and card.entry(s, "ash")["text"] == "ASH"


def test_the_menu_key_is_the_same_with_another_enemy_name_on_screen_and_the_grid_has_its_own(tmp_path):
    a = battle(tmp_path, r1="RATTATA", r14="?       ?▶FIGHT ?? ?", r16="?       ? ITEM  RUN?")
    b = battle(tmp_path, r1="PIDGEY", r14="?       ?▶FIGHT ?? ?", r16="?       ? ITEM  RUN?")
    assert card.menu_key(a) == card.menu_key(b) and card.menu_key(a).startswith("box|")
    assert card.menu_key(sensed(tmp_path)) is None and card.screen_kind(a) == "menu"
    g = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r4=" ▶A B C D E F G H I", r6="  J K L M N O P Q R", r8="  S T U V W X Y Z")))
    assert card.screen_kind(g) == "grid" and card.menu_key(g) == "box|grid"


def test_the_offer_lists_the_menu_rows_on_screen_and_the_rows_learned_for_its_menu(tmp_path):
    from types import SimpleNamespace
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    seen = []
    s.menus = SimpleNamespace(reach=lambda key: seen.append(key) or ["SCRATCH", "YES"])
    o = card.offer(s)
    assert o == {"screen": "menu", "rows": ["YES", "NO", "SCRATCH"], "places": [], "marks": []} and seen == ["box|YES/NO"]
    del s.menus
    assert card.offer(s)["rows"] == ["YES", "NO"]


def test_the_offer_of_a_world_screen_names_its_places_and_marks_and_drops_a_place_with_nothing_left(tmp_path, monkeypatch):
    s = sensed(tmp_path); card.state(s)  # the state maps the screen (map.shown) before the decider is asked
    o = card.offer(s)
    assert o["screen"] == "world" and o["rows"] == [] and s.map.area in o["places"] and o["marks"] == list(s.map.shown["marks"])
    monkeypatch.setattr(card, "left", lambda mp, a: "Nothing untried left here.")
    assert card.offer(s)["places"] == []


def test_the_plan_line_is_left_out_after_a_decision_that_gave_nothing_and_kept_after_one_that_did(tmp_path):
    s = sensed(tmp_path)
    n = s.journal.open(0, "explore", "walk north"); s.journal.close(n, wake="finished", effects=["no_change"], outcome="", new=[])
    s.view = view("dialogue")
    assert "Your plan last turn" not in card.state(s)
    m = s.journal.open(1, "explore", "walk east"); s.journal.close(m, wake="finished", effects=["no_change"], outcome="", new=["text 'HI'"])
    assert "Your plan last turn: walk east" in card.state(s)


def test_menus_that_gave_nothing_new_say_how_to_leave_but_not_in_a_fight(tmp_path):
    s = sensed(tmp_path)
    for i in range(3): _close(s, f'pick "ROW {i}"'); assert bool(card.leave(s)) == (i == 2)
    s.battle = True; assert not card.leave(s)
    s.battle = False; _close(s, "explore"); assert not card.leave(s)


def test_due_reminders_stand_in_for_the_goal_line_and_the_steering_stays_above_them(tmp_path):
    s = sensed(tmp_path)
    s.steer = ["Walk to the lab first."]
    s.intents = SimpleNamespace(lines=lambda s: ["Reminder you set at decision 3 (when you arrive in GREEN HILL), now due: go into the SEED SHOP"])
    text = card.state(s)
    assert "Goal: Leave the house." not in text and "Reminder you set at decision 3" in text
    assert text.index("Walk to the lab first.") < text.index("Reminder you set at decision 3")


def test_with_no_reminder_lines_the_state_is_the_same_as_with_no_intents_at_all(tmp_path):
    s = sensed(tmp_path)
    before = card.state(s)
    s.intents = SimpleNamespace(lines=lambda s: [])
    assert "Goal: Leave the house." in card.state(s) and card.state(s) == before
