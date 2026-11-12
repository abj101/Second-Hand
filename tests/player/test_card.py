from player import card
from player.map import Exit
from tests.player.screens import FLOOR, glyph_rows, sensed, view

CURSOR_ROWS = dict(r14="         ▶FIGHT PKMN", r16="          ITEM  RUN")


def test_options_list_measured_and_game_facts_before_at_most_three_guesses_and_buttons_last(tmp_path):
    s = sensed(tmp_path)
    a = s.map.areas[s.map.area]
    a.cells[(0, 5)] = "door_look"
    for i in range(5):  # five guessed doors; only three may be shown
        a.cells[(i, 6)] = f"g{i}"; s.looks.set_label(f"g{i}", "door", "guess", step=1)
    other = s.map._mint()
    s.map.exit_list.append(Exit(s.map.area, (0, 0), "UP", other, (0, 0), 1))
    options = card.options(s)
    kinds = [o.kind for o in options]
    assert kinds[-1] == "buttons" and kinds.count("guess") == 3 and len(options) <= 9
    assert kinds.index("exit") < kinds.index("guess") and all(o.source != "guess" for o in options[:kinds.index("guess")])
    assert [o.n for o in options] == list(range(1, len(options) + 1))


def test_options_are_not_padded_when_only_a_few_facts_exist(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r14="HELLO")))
    assert [o.kind for o in card.options(s)] == ["buttons"]


def test_a_guess_walked_over_without_a_cut_is_not_offered_again(tmp_path):
    s = sensed(tmp_path)
    a = s.map.areas[s.map.area]
    a.cells[(2, 0)] = "g"; s.looks.set_label("g", "door", "guess", step=1)
    assert "guess" in [o.kind for o in card.options(s)]
    a.walked.add((2, 0))
    assert "guess" not in [o.kind for o in card.options(s)]


def test_choiceless_text_is_not_a_menu(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r14="HELLO THERE", r16="WHAT NOW")))
    assert card.kind(s) == "text"


def test_menu_rows_become_pick_options_with_their_exact_text(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO")))
    options = card.options(s)
    assert [(o.kind, o.text) for o in options] == [("pick", 'pick "YES"'), ("pick", 'pick "NO"'), ("buttons", options[-1].text)]


def test_run_in_a_two_column_battle_menu_is_one_pick_option(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(**CURSOR_ROWS)), layouts={"box": "battle"})
    picks = [o for o in card.options(s) if o.kind == "pick"]
    assert [o.text for o in picks] == ['pick "FIGHT"', 'pick "PKMN"', 'pick "ITEM"', 'pick "RUN"']
    assert picks[3].target == {"row": 1, "col": 1, "text": "RUN"}


def test_card_stays_under_1500_characters_with_a_long_journal(tmp_path):
    s = sensed(tmp_path, goal="G" * 400)
    for i in range(30): s.journal.close(s.journal.open(i, "explore north: " + "x" * 120, "n", "view_scrolled"), wake="finished", effects=["view_scrolled", "text_appears"], outcome="o" * 100)
    s.texts.append("T" * 600)
    text = card.card(s, card.options(s))
    assert len(text) <= 1500 and "Options:" in text and "Last text read" in text


def test_buttons_are_withdrawn_after_two_idle_button_presses_while_other_options_exist(tmp_path):
    s = sensed(tmp_path)
    s.map.areas[s.map.area].cells[(0, 5)] = "x"
    assert card.options(s)[-1].kind == "buttons"
    for i in range(2): s.journal.close(s.journal.open(i, "press buttons (list)", "", "no_change"), wake="expectation_failed", effects=["no_change"], outcome="")
    assert "buttons" not in [o.kind for o in card.options(s)] and card.options(s)


def test_talk_options_name_what_they_talk_to_by_its_label(tmp_path):
    s = sensed(tmp_path)
    a = s.map.areas[s.map.area]
    a.cells[(2, 0)], a.cells[(0, 3)] = "ball", "oak"
    s.looks.set_label("ball", "object", "measured", step=1); s.looks.set_label("oak", "person", "measured", step=1)
    talk = [o.text for o in card.options(s) if o.kind == "talk"]
    assert any("object" in t for t in talk) and any("person" in t for t in talk)


def test_explore_targets_are_cells_the_route_search_can_reach(tmp_path):
    s = sensed(tmp_path)
    a = s.map.areas[s.map.area]
    for x in range(-4, 6): a.blocked.add((x, -4, "UP"))  # no way north: the nearest northern edge cannot be reached
    for o in card.options(s):
        if o.kind == "explore": assert s.map.route(o.target) is not None and o.target[0] != s.map.pos[0] or o.target[1] != s.map.pos[1]


def test_a_cut_caused_by_a_non_direction_key_is_not_offered_as_an_exit(tmp_path):
    s = sensed(tmp_path)
    other = s.map._mint()
    s.map.exit_list.append(Exit(s.map.area, (0, 0), "A", other, (0, 0), 1))
    assert "exit" not in [o.kind for o in card.options(s)]
