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


def test_options_are_not_padded_when_only_a_few_facts_exist(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r14="HELLO")))
    assert [o.kind for o in card.options(s)] == ["buttons"]


def test_choiceless_text_is_not_a_menu(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r14="HELLO THERE", r16="WHAT NOW")))
    assert card.kind(s) == "text"


def test_menu_rows_become_pick_options_with_their_exact_text(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    options = card.options(s)
    assert [(o.kind, o.text) for o in options] == [("pick", 'pick "YES"'), ("pick", 'pick "NO"'), ("leave", "leave this menu (B)"), ("buttons", options[-1].text)]


def pick(s, text, kind="pick", target=None, new=(), cont=False):
    """A decision on the journal: the option `text` of `kind` picked, and what it gave."""
    if target is None and '"' in text: target = next(o.target for o in card.options(s, wide=True) if o.kind == kind and o.target["text"] == text.split('"')[1])  # the row as the menu lists it
    n = s.journal.open(0, text, ""); s.journal.close(n, wake="finished", effects=[], outcome="", key=card.okey(kind, target, s), new=list(new), cont=cont)


def test_a_menu_row_picked_three_times_with_nothing_new_goes_last_and_is_left_off_while_two_others_remain(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO", r16="   MAYBE")))
    for i in range(3): pick(s, 'pick "YES"')
    assert [o.text for o in card.options(s) if o.kind == "pick"] == ['pick "NO"', 'pick "MAYBE"']
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    for i in range(3): pick(s, 'pick "YES"'); pick(s, "press buttons", "buttons", None)
    assert [o.kind for o in card.options(s)] == ["pick", "leave"]  # YES and the buttons are stuck and left off; NO and leaving the menu remain
    for i in range(3): pick(s, 'pick "NO"')
    assert len([o for o in card.options(s) if o.kind == "pick"]) == 2  # every row stuck: they all stay


def test_a_pick_that_gave_something_new_in_its_last_three_never_counts_and_ocr_variants_of_a_row_are_one_row(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO", r16="   MAYBE")))
    for i in range(3): pick(s, 'pick "YES"', new=["text 'x'"] if i == 1 else [])
    assert len([o for o in card.options(s) if o.kind == "pick"]) == 3
    for read in ("NO?", "?NO", "NO"): pick(s, f'pick "{read}"', target={"row": 1, "col": 0, "text": read})  # the same row, read differently each time
    assert [o.text for o in card.options(s) if o.kind == "pick"] == ['pick "MAYBE"', 'pick "YES"']


def test_a_pc_menu_loop_read_garbled_every_time_stays_one_loop_and_its_rows_go_last(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r10="  ▶YES", r12="   NO", r14="   MAYBE", r16="   LOG OFF")))
    for i, read in enumerate(("??DE? POTION", "DE? POTION", "TO?", "WITHDRAW ITEM?????", "TOSS")):
        for row in (0, 1, 2): pick(s, f'pick "{read}"', target={"row": row, "col": 0, "text": read})
    assert s.journal.dry() == 15 and len(s.journal.stuck()) == 3  # nothing new for 15 decisions; the three rows looped on are stuck
    assert [o.text for o in card.options(s) if o.kind == "pick"] == ['pick "LOG OFF"']


def test_untested_options_come_before_tried_ones_and_the_card_says_how_often_each_was_tried(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    pick(s, 'pick "YES"')
    options = card.options(s)
    assert [o.text for o in options][:3] == ['pick "NO"', "leave this menu (B)", 'pick "YES"'] and options[-1].kind == "buttons"
    pick(s, 'pick "YES"')
    assert 'pick "YES" (tried 2 times, nothing new the last 2)' in card.card(s, card.options(s))
    pick(s, 'pick "YES"', new=["area a2"])
    text = card.card(s, card.options(s))
    assert "(tried 3 times, gave something new last time)" in text and text.index('1. pick "YES"') < text.index('2. pick "NO"')  # productive: first again


def test_the_option_key_ignores_wording_and_counts_the_place_not_the_text(tmp_path):
    s = sensed(tmp_path)
    d = card.Dest("exit", "a1", (1, 0), "UP")
    assert card.okey("exit", d, s) == card.okey("exit", card.Dest("exit", "a1", (1, 0), "UP", name="the door"), s) != card.okey("exit", card.Dest("exit", "a1", (1, 0), "DOWN"), s)
    assert card.okey("frontier", card.Dest("frontier", "a1", (1, 0), "UP", "LEFT"), s) == card.okey("frontier", card.Dest("frontier", "a1", (5, 5), "DOWN", "LEFT"), s)


def test_run_in_a_two_column_battle_menu_is_one_pick_option(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(**CURSOR_ROWS)), layouts={"box": "battle"})
    picks = [o for o in card.options(s) if o.kind == "pick"]
    assert [o.text for o in picks] == ['pick "FIGHT"', 'pick "PKMN"', 'pick "ITEM"', 'pick "RUN"']
    assert picks[3].target == {"row": 1, "col": 1, "text": "RUN"}


def test_card_stays_under_its_cap_with_a_long_journal(tmp_path):
    s = sensed(tmp_path, goal="G" * 400)
    for i in range(30): s.journal.close(s.journal.open(i, "explore north: " + "x" * 120, "n"), wake="finished", effects=["view_scrolled", "text_appears"], outcome="o" * 100)
    s.texts.append("T" * 600)
    text = card.card(s, card.options(s))
    assert len(text) <= card.CARD_CAP and "Options:" in text and "Last text read" in text


def test_a_cut_caused_by_a_non_direction_key_is_not_offered_as_an_exit(tmp_path):
    s = sensed(tmp_path)
    other = s.map._mint()
    add_exit(s, (0, 0), "A", other)
    assert "exit" not in [o.kind for o in card.options(s)]


def lead(i="L1", quote="PROF. OAK, next door, is looking for you", **kw):
    return {"id": i, "quote": quote, "target": "PROF. OAK", "sort": "instruction", "status": "open", "where": None, **kw}


def test_the_card_drops_leads_then_old_journal_but_never_the_last_three_decisions(tmp_path, monkeypatch):
    monkeypatch.setattr(card, "CARD_CAP", 1800)  # sized for a card without the map
    s = sensed(tmp_path)
    s.objectives = [lead("L1", "Q" * 60), lead("L2", "R" * 60)]
    for i in range(6): s.journal.close(s.journal.open(i, "explore north: " + "x" * 120, "n"), wake="finished", effects=["view_scrolled"], outcome="o")
    text = card.card(s, [card.Option(n, "guess", "z" * 220, None, "guess") for n in range(1, 9)])
    assert "PROF. OAK:" not in text and text.count("#") == 3 and "Options:" in text
    assert card.card(s, card.options(s)[:1]).count("(not seen yet)") == 2  # roomy card: both leads, none matched a place


def test_a_reached_lead_says_so(tmp_path):
    s = sensed(tmp_path); s.objectives = [lead("L1", status="reached")]
    assert 'PROF. OAK: "next door, is looking for you" (reached)' in card.card(s, card.options(s))


def test_the_where_line_and_the_progress_line_are_measured(tmp_path):
    s = sensed(tmp_path); s.step, s.text_at = 12, 2; s.texts.append("HELLO")
    text = card.card(s, card.options(s))
    assert "Where: a1" in text and "Nothing new" not in text and "Last text read 10 decisions ago" in text


def test_two_edges_that_cut_to_the_same_place_are_one_exit_option(tmp_path):
    s = sensed(tmp_path)
    other = s.map._mint()
    add_exit(s, (1, 0), "DOWN", other, n=1, tries=3); add_exit(s, (1, 1), "DOWN", other, n=5, tries=5)  # the cell before the mat and the mat
    exits = [o for o in card.options(s) if o.kind == "exit"]
    assert len(exits) == 1 and exits[0].target.pos == (1, 1)


def test_the_card_names_the_standing_order_and_the_trace_target_is_structured(tmp_path):
    s = sensed(tmp_path); other = s.map._mint()
    add_exit(s, (1, 0), "UP", other)
    o = next(o for o in card.options(s) if o.kind == "exit")
    s.order = card.Order(o, 1)
    assert "Standing order: to a2, 0 legs left" in card.card(s, [o])
    assert card.target(o, s) == ["a1", [1, 0], "UP"] and card.target(card.Option(2, "buttons", "b", None, "m"), s) is None


def test_a_pc_menu_loop_with_every_row_stuck_and_only_buttons_picked_makes_the_step_back_list_leaving_the_menu(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    for row in (0, 1): [pick(s, "p", "pick", {"row": row, "col": 0, "text": "ROW"}) for _ in range(3)]
    [pick(s, "press buttons", "buttons", None) for _ in range(12)]  # nothing new for 15 decisions: every row and the buttons are stuck
    assert s.journal.dry() == 18 and card.okey("buttons", None, s) in s.journal.stuck()
    assert [o.kind for o in card.options(s)][:1] == ["leave"] and [i[0] for i in card.untested(s)] == ["leave"]


def test_a_refused_option_keeps_its_place_but_sorts_after_every_option_it_did_not_refuse(tmp_path):
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    cells[0] = ["MYST"] * COLS
    s = sensed(tmp_path, view(cells=cells))
    s.refused[("explore a1", "a1")] = {"said": "Don't go away yet!", "where": ("a1", (0, 0), "DOWN")}
    options = card.options(s)
    measured = [o for o in options if o.kind != "buttons"]
    assert measured[-1].kind == "explore" and measured[-1].text.endswith('(the game stopped this: "Don\'t go away yet!")')
    assert not any("the game stopped this" in o.text for o in measured[:-1])


def test_a_text_with_an_accent_reaches_the_card_and_leads_unchanged(tmp_path):
    from player.review import Reviewer
    from tests.player.fakes import StubModel
    s = sensed(tmp_path)
    s.texts.append("PROF. OAK: POKéMON on the table!")
    assert "POKéMON" in card.card(s, card.options(s))
    reply = SimpleNamespace(data={"new": [{"quote": "POKéMON on the table!", "target": "", "sort": "flavour"}], "goal": ""})
    Reviewer(tmp_path, "t").step(StubModel([reply]), s)
    saved = (tmp_path / "memory" / "leads.json").read_text(encoding="utf-8")
    assert "POKéMON" in saved and "Ã" not in saved


def test_map_grid_labels_each_screen_cell_with_its_map_coordinates_as_the_ascii_map_prints_them(tmp_path, monkeypatch):
    from PIL import ImageDraw
    texts, real = [], ImageDraw.Draw
    class Spy:
        def __init__(self, img): self.draw = real(img)
        def rectangle(self, *a, **k): return self.draw.rectangle(*a, **k)
        def textbbox(self, *a, **k): return self.draw.textbbox(*a, **k)
        def text(self, xy, label, **k): texts.append(label); return self.draw.text(xy, label, **k)
        def __getattr__(self, name): return getattr(self.draw, name)
    monkeypatch.setattr(card, "ImageDraw", SimpleNamespace(Draw=Spy))
    s = sensed(tmp_path)
    ascii_map = s.map.ascii(); ax, ay = s.map.shown["origin"]
    img = card.map_grid(s.frame, s.map)
    assert img.size == (s.frame.width * 3, s.frame.height * 3)
    assert texts[:COLS * ROWS] == [f"{s.map._cell(c, r)[0] - ax},{s.map._cell(c, r)[1] - ay}" for c in range(COLS) for r in range(ROWS)]
    px, py = s.map.pos
    assert f"@ = you at ({px - ax},{py - ay})" in ascii_map and texts[4 * ROWS + 4] == f"{px - ax},{py - ay}"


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


def test_a_known_way_out_is_tagged_with_the_area_it_led_to(tmp_path, monkeypatch):
    texts, _ = spy_draw(monkeypatch)
    s = sensed(tmp_path)
    add_exit(s, (1, 0), "UP", s.map._mint())
    s.map.ascii()
    card.map_grid(s.frame, s.map)
    assert "->a2" in texts


def test_a_bumped_cell_is_crossed_out(tmp_path, monkeypatch):
    _, lines = spy_draw(monkeypatch)
    s = sensed(tmp_path)
    s.map.edge(s.map.area, (1, 0), "UP").tally["blocked"] += 2  # bumped into (1,-1) from below
    s.map.ascii()
    card.map_grid(s.frame, s.map)
    assert (48 * 5, 48 * 3, 48 * 6, 48 * 4) in lines or (48 * 5, 48 * 4, 48 * 6, 48 * 3) in lines  # the X's two strokes across screen cell (5,3)


def test_a_named_object_beside_the_player_is_offered_as_a_talk_option_from_the_walkable_cell_facing_it(tmp_path):
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    cells[PLAYER[1]][PLAYER[0] + 1] = "OBJ"
    s = sensed(tmp_path, view(cells=cells))
    s.looks.name_kind("OBJ", "object", place="a1", cell=(1, 0), step=1)
    o = next(o for o in card.options(s) if o.kind == "talk")
    ax, ay = s.map.shown["origin"]
    assert o.text == f"check the object at ({1 - ax},{-ay}): walk next to it, face it, press A"
    assert (o.target.area, o.target.pos, o.target.dir) == (s.map.area, (0, 0), "RIGHT")


def test_the_picture_line_is_on_the_world_card_only_when_the_picture_is_sent(tmp_path):
    s = sensed(tmp_path)
    go = [card.Option(1, "go", "go UP 1", None, "measured")]
    assert card.world_card(s, go) and not card.world_card(s, [])
    assert card.PICTURE_LINE not in card.card(s, go) and card.PICTURE_LINE in card.card(s, go, seen=True)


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


def test_state_says_the_last_action_lists_gave_nothing_new_only_after_three_decisions(tmp_path):
    s = sensed(tmp_path)
    _close(s, "explore north"); _close(s, "explore east")
    assert "gave nothing new" not in card.state(s)
    _close(s, "explore west")
    assert "Your last 3 actions gave nothing new." in card.state(s)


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


def test_state_lists_a_named_track_by_its_name_and_a_bare_tracked_sprite_as_unnamed(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    s.map.ascii(); ax, ay = s.map.shown["origin"]
    named = Thing("t1", s.map.area, (1, 0), "look", "object", "guess", 1)
    bare = Thing("t2", s.map.area, (2, 0), "look", None, "measured", 1)
    s.map.tracked.update({"t1": [named, 0], "t2": [bare, 0]})
    s.names["track:t1"] = "poke ball on table"
    monkeypatch.setattr(s.map, "things", lambda area=None: [named, bare])
    text = card.state(s)
    assert "poke ball" not in text and f"unnamed sprite at ({2 - ax},{-ay}) mark *2" in text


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


def test_state_shows_the_actors_own_goal_and_the_games_last_words_verbatim(tmp_path):
    s = sensed(tmp_path)
    s.texts = [f"line {i}" for i in range(12)]; s.own_goal = ("Pick a ball", 7)
    text = card.state(s)
    assert "Your goal (you set it at decision 7): Pick a ball" in text and "Goal:" not in text
    assert '  "line 4"' in text and '  "line 11"' in text and '"line 3"' not in text  # the last SAID texts, oldest first
