from types import SimpleNamespace

from player import card
from player.records import Records
from player.senses import COLS, ROWS
from tests.player.screens import FLOOR, glyph_rows, sensed, set_kind, view



def add_exit(s, pos, d, to, n=1, tries=1):
    e = s.map.edge(s.map.area, pos, d); e.tally.update(cut=n, moved=tries - n); e.to_area, e.to_pos = to, (0, 0)


CURSOR_ROWS = dict(r14="         ▶FIGHT PKMN", r16="          ITEM  RUN")


def test_every_believed_door_is_an_option_of_its_own_and_buttons_come_last(tmp_path):
    s = sensed(tmp_path)
    a = s.map.areas[s.map.area]
    for i in range(5): a.cells[(i - 2, 3)] = f"g{i}"; set_kind(s.looks, f"g{i}", "door", "measured", step=1)  # five doors a cut named
    add_exit(s, (1, 0), "UP", s.map._mint())
    options = card.options(s); kinds = [o.kind for o in options]
    assert kinds[-1] == "buttons" and kinds.count("thing") == 5 and all(o.source == "measured" and "go through the door" in o.text and "(leads to: not known)" in o.text for o in options if o.kind == "thing")
    assert kinds.index("exit") < kinds.index("thing") and [o.n for o in options] == list(range(1, len(options) + 1)) and len(options) <= card.MAX_OPTIONS


def test_options_are_not_padded_when_only_a_few_facts_exist(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r14="HELLO")))
    assert [o.kind for o in card.options(s)] == ["buttons"]


def test_a_checked_person_stays_on_the_card_with_how_often_it_was_checked(tmp_path):
    s = sensed(tmp_path)
    a = s.map.areas[s.map.area]
    a.cells[(2, 0)] = "g"; set_kind(s.looks, "g", "person", "game", step=1)
    assert "talk to the person, 2 steps east (not checked yet)" in next(o.text for o in card.options(s) if o.kind == "thing")
    e = s.map.edge(s.map.area, (1, 0), "RIGHT"); e.tally["blocked"] += 1; e.asked["text"] += 1; e.said = "HELLO"
    assert 'checked 1 time; it said "HELLO"' in next(o.text for o in card.options(s) if o.kind == "thing")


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


def test_a_thing_that_answered_stays_on_the_card_with_what_it_showed(tmp_path):
    s = sensed(tmp_path)
    e = s.map.edge(s.map.area, (1, 0), "RIGHT"); e.tally["blocked"] += 1; e.asked["text"] += 1; e.said = "CHOOSE ONE"
    talk = [o.text for o in card.options(s) if o.kind == "talk"]
    assert len(talk) == 1 and 'pressing A there showed "CHOOSE ONE", 1 of 1' in talk[0]


def test_explore_is_one_option_that_says_what_it_does_and_how_many_untried_edges_are_left(tmp_path):
    s = sensed(tmp_path)
    explore = [o for o in card.options(s) if o.kind == "explore"]
    assert len(explore) == 1 and explore[0].target is None and "never presses A" in explore[0].text and "unknown cells left)" in explore[0].text


def test_a_cut_caused_by_a_non_direction_key_is_not_offered_as_an_exit(tmp_path):
    s = sensed(tmp_path)
    other = s.map._mint()
    add_exit(s, (0, 0), "A", other)
    assert "exit" not in [o.kind for o in card.options(s)]


def lead(i="L1", quote="PROF. OAK, next door, is looking for you", **kw):
    return {"id": i, "quote": quote, "target": "PROF. OAK", "sort": "instruction", "status": "open", "where": None, **kw}


def test_the_card_drops_leads_then_old_journal_but_never_the_last_three_decisions(tmp_path):
    s = sensed(tmp_path)
    s.objectives = [lead("L1", "Q" * 60), lead("L2", "R" * 60)]
    for i in range(6): s.journal.close(s.journal.open(i, "explore north: " + "x" * 120, "n"), wake="finished", effects=["view_scrolled"], outcome="o")
    text = card.card(s, [card.Option(n, "guess", "z" * 220, None, "guess") for n in range(1, 9)])
    assert "PROF. OAK:" not in text and text.count("#") == 3 and "Options:" in text
    assert card.card(s, card.options(s)[:1]).count("(not seen yet)") == 2  # roomy card: both leads, none matched a place


def test_a_reached_lead_says_so(tmp_path):
    s = sensed(tmp_path); s.objectives = [lead("L1", status="reached")]
    assert 'PROF. OAK: "next door, is looking for you" (reached)' in card.card(s, card.options(s))


def test_an_exit_option_says_its_tally_and_what_is_on_the_other_side(tmp_path):
    s = sensed(tmp_path)
    other = s.map._mint()
    add_exit(s, (1, 0), "UP", other, n=1, tries=71)
    line = next(o.text for o in card.options(s) if o.kind == "exit")
    assert "cut 1 of 71 presses" in line and "you left it" not in line
    s.map.left[other], s.map.step = 4, 9
    assert "you left it 5 decisions ago" in next(o.text for o in card.options(s) if o.kind == "exit")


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


def test_the_old_options_come_out_as_destinations_with_handles_and_their_bench_wording(tmp_path):
    s = sensed(tmp_path); a = s.map.areas[s.map.area]
    a.cells[(2, 0)] = "g"; set_kind(s.looks, "g", "person", "game", step=1)
    b = s.map._mint(); c = s.map._mint(); s.map.areas[c].name = "ROUTE 1"
    add_exit(s, (1, 0), "UP", b, n=1, tries=3)
    e = s.map.edge(b, (0, 0), "DOWN"); e.tally["cut"] += 1; e.to_area, e.to_pos = c, (0, 0)
    t = s.map.edge(s.map.area, (-1, 0), "LEFT"); t.tally["blocked"] += 1; t.asked["text"] += 1; t.said = "HI"
    options = card.options(s); dests = [o for o in options if o.kind in card.DEST]
    assert {"exit", "thing", "frontier", "place", "talk"} <= {o.kind for o in dests} and len(dests) <= card.DESTS + card.THINGS and all(isinstance(o.target, card.Dest) for o in dests)
    texts = {o.kind: o.text for o in dests}
    assert "cut 1 of 3 presses" in texts["exit"] and "talk to the person" in texts["thing"] and "unknown edge" in texts["frontier"]
    assert "ROUTE 1 (a3; 2 areas away" in texts["place"] and 'pressing A there showed "HI"' in texts["talk"]
    assert [o.text.split(":")[0] for o in dests] == [f"D{i}" for i in range(1, len(dests) + 1)]
    assert len(card.card(s, options)) <= card.CARD_CAP


def test_the_card_names_the_standing_order_and_the_trace_target_is_structured(tmp_path):
    s = sensed(tmp_path); other = s.map._mint()
    add_exit(s, (1, 0), "UP", other)
    o = next(o for o in card.options(s) if o.kind == "exit")
    s.order = card.Order(o, 1)
    assert "Standing order: to a2, 0 legs left" in card.card(s, [o])
    assert card.target(o, s) == ["a1", [1, 0], "UP"] and card.target(card.Option(2, "buttons", "b", None, "m"), s) is None


def test_a_lead_whose_target_a_record_has_seen_is_the_first_destination_and_an_unresolved_one_orders_the_frontier(tmp_path):
    s = sensed(tmp_path); mp = s.map
    other = mp._mint(); mp.areas[other].name = "OAK LAB"
    add_exit(s, (1, 0), "UP", other, n=1, tries=3)
    s.records = Records(tmp_path / "memory", s.looks); s.records.see(s)  # the area's name is the place record's name
    s.objectives = [lead(target="OAK LAB", where={"area": mp.area, "pos": [0, 0], "facing": "DOWN"})]
    opts = card.options(s); first = next(o for o in opts if o.kind in card.DEST)
    assert first.text.startswith("D1: go to OAK LAB (lead L1;") and first.target.lead == "L1" and first.target.area == other
    assert 'OAK LAB: "PROF. OAK' in card.card(s, opts) and "(not seen yet)" not in card.card(s, opts)
    s.objectives = [lead(quote="Go west along the road to find the lab", target="GARY")]  # named by no record: biases the frontier by its compass word
    fronts = [o for o in card.options(s) if o.kind == "frontier"]
    assert fronts and fronts[0].target.bearing == "LEFT"
    gary = s.records.new("person", 1); s.records.name(gary, "GARY", "mention")  # named but not seen yet: still no destination, and the card says so
    assert not any(o.target.lead for o in card.options(s) if isinstance(o.target, card.Dest)) and 'GARY: "Go west along the road to find the lab" (not seen yet)' in card.card(s, card.options(s))


def test_a_world_option_picked_three_times_with_nothing_new_is_left_off_and_a_step_backs_plan_comes_first(tmp_path):
    s = sensed(tmp_path); other = s.map._mint(); add_exit(s, (1, 0), "UP", other)
    first = next(o for o in card.options(s) if o.kind == "exit")
    assert first.n == 1
    for i in range(3): pick(s, first.text, "exit", first.target)
    assert "exit" not in [o.kind for o in card.options(s)]  # explore and buttons remain
    s.journal.entries.clear(); assert "exit" in [o.kind for o in card.options(s)]
    tests = card.untested(s)
    assert [t[0] for t in tests][:1] == ["exit"] and "buttons" not in [t[0] for t in tests]
    s.plan = SimpleNamespace(why="Nothing was tried east.", items=[tests[0]], where=(s.map.area, s.view.layout))
    options = card.options(s)
    assert options[0].kind == tests[0][0] and "Plan (stepped back): Nothing was tried east. Options 1-1 are the plan." in card.card(s, options)
    pick(s, options[0].text, options[0].kind, options[0].target)
    card.options(s); assert s.plan is None  # tried now: the plan is spent


def test_nothing_untested_here_widens_to_the_nearest_place_with_untested_edges_and_then_to_the_oldest_lead(tmp_path):
    s = sensed(tmp_path); mp = s.map; other = mp._mint(); mp.areas[other].name = "OAK LAB"
    add_exit(s, (1, 0), "UP", other, n=2, tries=2); mp.areas[other].cells[(0, 0)] = FLOOR; mp.areas[other].walked.add((0, 0))
    here = card.untested(s)
    assert [t[0] for t in here] == ["exit", "explore"]
    s.journal.entries.extend({"option": "x", "key": card.okey(t[0], t[2], s), "new": [], "wake": "w", "effects": []} for t in here)
    s.objectives = [{"id": "L1", "quote": "Go to the lab", "status": "open", "where": {"area": other, "pos": [3, 4], "facing": "UP"}}]
    again = card.untested(s)
    assert all(t[1].startswith("go to") or t[1].startswith("go back") for t in again) and len(again) <= 5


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
