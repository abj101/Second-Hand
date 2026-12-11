from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageChops

from player import act, card
from player.senses import COLS, ROWS, cells
from tests.player.screens import FLOOR, Script, glyph_rows, sensed, view

FIXTURES = Path(__file__).with_name("fixtures")


def go(tmp_path, monkeypatch, option, views, outcomes, keys=()):
    s = sensed(tmp_path)
    env = Script(s, views, outcomes).patch(monkeypatch)
    return s, env, act.carry_out(env, s, option, keys)


def column(n, **kw): return [view(pos=(0, -i), **kw) for i in range(n)]


def test_walk_records_every_press_outcome_in_looks_and_map(tmp_path, monkeypatch):
    option = card.Option(1, "place", "go", card.Dest("place", "a1", (0, -2)), "measured")
    s, env, wake = go(tmp_path, monkeypatch, option, column(3), ["moved", "moved"])
    assert env.pressed == ["UP", "UP"] and tuple(s.map.pos) == (0, -2)
    assert sum(s.looks.counts(FLOOR, "UP").values()) == 5  # three recorded in the fixture, two by the walk
    assert wake.kind == "arrived" and "view_scrolled" in wake.effects


def test_a_bump_is_remembered_by_the_map_and_the_next_route_avoids_it(tmp_path, monkeypatch):
    option = card.Option(1, "place", "go", card.Dest("place", "a1", (0, -2)), "measured")
    s, env, _ = go(tmp_path, monkeypatch, option, [view()] * 4, ["blocked"] + ["moved"] * 3)
    assert s.map.shut(s.map.area, (0, 0), "UP")
    assert s.map.route((0, -2)) is None or s.map.route((0, -2))[0] != "UP"


def test_a_walk_that_ends_next_to_its_target_is_beside_and_says_it_is_not_on_it(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view()] * 3, ["blocked"]).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "place", "go", card.Dest("place", s.map.area, (0, -1)), "measured"))
    assert env.pressed == ["UP"] and wake.kind == "beside" and "beside (target is a wall)" in wake.detail


def test_a_step_that_a_bump_cuts_short_is_stopped_short_and_says_how_many_cells_it_moved(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view()] * 6, ["moved", "moved", "blocked"]).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "step", "step", None, "measured"), args={"dir": "UP", "n": 5})
    assert env.pressed == ["UP"] * 3 and wake.kind == "stopped_short" and wake.detail.startswith("stopped short after 2 cells")


def test_no_progress_wakes_after_eight_presses_without_a_new_cell(tmp_path, monkeypatch):
    option = card.Option(1, "buttons", "keys", None, "measured")
    _, _, few = go(tmp_path, monkeypatch, option, [view()] * 12, ["blocked"] * 12, ["UP"] * (act.NO_PROGRESS - 1))
    _, _, many = go(tmp_path, monkeypatch, option, [view()] * 12, ["blocked"] * 12, ["UP"] * act.NO_PROGRESS)
    assert few.kind != "no_progress" and many.kind == "no_progress"


def test_choiceless_text_is_advanced_until_the_box_closes_and_the_page_is_read(tmp_path, monkeypatch):
    page = view(layout="box", glyphs=glyph_rows(r14="HELLO", r16="THERE"))
    second = view(layout="box", glyphs=glyph_rows(r14="BYE"))
    s = sensed(tmp_path)
    env = Script(s, [page, second, view()]).patch(monkeypatch)
    s.view = page
    pressed = act.settle_text(env, s)
    assert pressed == ["A", "A"] and s.view.layout == "open" and s.texts == ["HELLO\nTHERE", "BYE"]


def test_a_fence_between_player_and_door_is_walked_around_after_bumps(tmp_path):
    from bench.executor import DELTA
    s = sensed(tmp_path); area = s.map.area
    for x in (-1, 0, 1): s.map.edge(area, (x, -1), "UP").tally["blocked"] += 1  # bumps recorded by earlier decisions: the map, not the walk, remembers them
    path, pos = s.map.route((0, -3)), (0, 0)
    for d in path:
        assert not s.map.shut(area, pos, d)
        pos = (pos[0] + DELTA[d][0], pos[1] + DELTA[d][1])
    assert pos == (0, -3) and len(path) > 3


def test_explore_tries_the_nearest_untried_edges_in_order_and_stops_at_the_first_surprise(tmp_path, monkeypatch):
    s = sensed(tmp_path); want = [e[1:] for e in s.map.untried()[:3]]; got, outs = [], ["blocked", "moved", "cut"]
    def edge(self, at, d, ask=False):  # what a real press leaves behind: a tallied edge
        got.append((at, d)); self.s.map.edge(self.s.map.area, at, d).tally["moved"] += 1
        return outs[len(got) - 1]
    monkeypatch.setattr(act._Act, "edge", edge)
    act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "explore", "explore", None, "measured"))
    assert got == want


def _stub_edges(monkeypatch, s, outs, after=None):
    got = []
    def edge(self, at, d, ask=False):  # a tallied edge, and what the answer left on screen
        got.append((at, d)); self.s.map.edge(self.s.map.area, at, d).tally["blocked"] += 1
        if after and len(got) == len(outs): self.s.layouts["m"] = "menu"; self.s.view = after
        return outs[len(got) - 1]
    monkeypatch.setattr(act._Act, "edge", edge)
    return got


def test_explore_stops_at_a_text_box_and_never_presses_a_through_it(tmp_path, monkeypatch):
    s = sensed(tmp_path); got = _stub_edges(monkeypatch, s, ["text", "blocked", "cut"])
    wake = act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "explore", "explore", None, "measured"))
    assert len(got) == 1 and "text" in wake.detail


def test_explore_stops_when_the_answer_is_a_screen_that_asks_for_a_choice(tmp_path, monkeypatch):
    s = sensed(tmp_path); menu_view = view(layout="m", cells=[["x"] * 10] * 9)
    got = _stub_edges(monkeypatch, s, ["none"], after=menu_view)
    monkeypatch.setattr(act, "kind", lambda s: "menu" if s.view is menu_view else "world")
    wake = act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "explore", "explore", None, "measured"))
    assert len(got) == 1 and "choice" in wake.detail


def exit_to_other(s):
    other = s.map._mint(); e = s.map.edge(s.map.area, (0, 0), "UP"); e.tally["cut"] += 1; e.to_area, e.to_pos = other, (0, 0)
    return other, e


def test_a_trip_walks_its_legs_across_areas_and_arrives_in_the_last(tmp_path, monkeypatch):
    s = sensed(tmp_path); other, e = exit_to_other(s)
    option = card.Option(1, "place", "go", card.Dest("place", other), "measured")
    env = Script(s, [view(), view()], ["cut"]).patch(monkeypatch)
    monkeypatch.setattr(s.map, "moved", lambda *a, **k: setattr(s.map, "area", other))  # the cut lands in the other area
    wake = act.carry_out(env, s, option)
    assert env.pressed == ["UP"] and wake.kind == "arrived" and s.map.area == other


ASKED = []  # the `ask` flag of every edge the last _bearing_edges stub was called with


def _bearing_edges(monkeypatch, s, after=None):
    got = []; ASKED.clear()
    def edge(self, at, d, ask=False):  # a tallied edge; each press scrolls one more column of floor into view
        ASKED.append(ask); got.append((at, d, self.s.map.bearing(at, d))); self.s.map.edge(self.s.map.area, at, d).tally["moved"] += 1
        for y in range(-4, 5): self.s.map.areas[self.s.map.area].cells[(5 + len(got), y)] = FLOOR
        if after: after(self)
        return "moved"
    monkeypatch.setattr(act._Act, "edge", edge)
    return got


def test_a_frontier_trip_keeps_its_bearing_while_new_cells_keep_appearing(tmp_path, monkeypatch):
    s = sensed(tmp_path); got = _bearing_edges(monkeypatch, s)
    wake = act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "frontier", "f", card.Dest("frontier", s.map.area, bearing="RIGHT"), "measured"))
    assert len(got) > 9 and {b for *_, b in got} == {"RIGHT"} and wake.kind == "finished"  # more than the nine edges of the first screenful


def test_a_frontier_trip_ends_on_new_text(tmp_path, monkeypatch):
    s = sensed(tmp_path); got = _bearing_edges(monkeypatch, s, after=lambda a: setattr(a, "new_text", len(a.s.map.edges) >= 3))
    wake = act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "frontier", "f", card.Dest("frontier", s.map.area, bearing="RIGHT"), "measured"))
    assert len(got) == 3 and wake.kind == "arrived" and "text" in wake.detail


def test_a_frontier_trip_never_presses_the_interact_button(tmp_path, monkeypatch):
    s = sensed(tmp_path); _bearing_edges(monkeypatch, s)
    act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "frontier", "f", card.Dest("frontier", s.map.area, bearing="RIGHT"), "measured"))
    assert ASKED and not any(ASKED)


def test_a_bumped_edge_is_neither_on_the_frontier_nor_untried(tmp_path):
    s = sensed(tmp_path); front = s.map.frontier(); assert front
    steps, at, d = next(iter(front.values()))[0]
    s.map.edge(s.map.area, at, d).tally["blocked"] += 1
    assert (steps, at, d) not in [u for g in s.map.frontier().values() for u in g] and (steps, at, d) not in s.map.untried()


def test_a_sweep_tests_an_edge_it_picked_once_and_stops_when_it_is_still_untried(tmp_path, monkeypatch):
    s = sensed(tmp_path); got = []
    monkeypatch.setattr(act._Act, "edge", lambda self, at, d, ask=False: got.append((at, d)) or "beside")  # the press leaves no tally: the edge is still untried
    wake = act.carry_out(Script(s, [view()] * 2), s, card.Option(1, "explore", "explore", None, "measured"))
    assert len(got) == 1 and "still untried" in wake.detail

class Stills:
    """An env whose screen never changes: every press leaves the same frame, and every move says it moved."""
    def __init__(self, s, v):
        self.s, self.pressed, self.frame = s, [], Image.new("RGB", (160, 144))
        s.env, s.senses = self, SimpleNamespace(view=lambda frame: v)
        s.view, s.frame = v, self.frame

    def press(self, key, frames=8, on_frame=None): self.pressed.append(key)

    def patch(self, monkeypatch):
        img = self.frame
        monkeypatch.setattr(act, "wait_settled", lambda env: SimpleNamespace(frame=img, blank_seen=False))
        monkeypatch.setattr(act, "outcome", lambda b, a, k, blank: "moved")
        return self


def test_a_walk_that_changes_no_pixel_ends_after_three_presses_and_says_nothing_moved(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Stills(s, view()).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "place", "go to the frontier south", card.Dest("place", "a1", (0, 2)), "measured"))
    assert env.pressed == ["DOWN"] * act.NOTHING and wake.kind == "blocked" and wake.typed == "nothing moved"


def test_an_explore_whose_presses_change_nothing_stops_after_three_not_at_the_batch_cap(tmp_path, monkeypatch):
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    cells[0] = ["MYST"] * COLS  # unknown cells above: an explore has somewhere to go
    v = view(cells=cells)
    s = sensed(tmp_path, v)
    env = Stills(s, v).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, "explore", "walk the unknown parts", None, "measured"))
    assert len(env.pressed) == act.NOTHING < act.BATCH


def test_a_walk_that_opens_a_text_and_ends_where_it_started_is_marked_refused(tmp_path, monkeypatch):
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    s = sensed(tmp_path)
    env = Script(s, [view(), text, view()]).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, "press", "press A", "A", "measured"))
    assert s.refused[("press A", "a1")]["said"] == "DO NOT GO AWAY YET"


def test_a_walk_that_opens_a_text_and_moves_on_is_not_refused(tmp_path, monkeypatch):
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    s = sensed(tmp_path)
    env = Script(s, [view(), text, view(pos=(1, 0))]).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, "press", "press A", "A", "measured"))
    assert s.refused == {}


class Frames:
    """An env whose presses step through (view, frame) pairs with real pictures, so a walk that ends on its own screen is measurable."""

    def __init__(self, s, steps):
        self.s, self.steps, self.at = s, steps, 0
        s.env, s.senses = self, SimpleNamespace(view=lambda frame: self.steps[self.at][0])

    def press(self, key, frames=8, on_frame=None): self.at = min(self.at + 1, len(self.steps) - 1)

    def patch(self, monkeypatch):
        monkeypatch.setattr(act, "wait_settled", lambda env: SimpleNamespace(frame=self.steps[self.at][1], blank_seen=False))
        monkeypatch.setattr(act, "outcome", lambda b, a, k, blank: "event" if self.steps[self.at][0].layout != "open" else "moved")
        self.s.view, self.s.frame = self.steps[0]
        return self


def test_a_walk_that_reads_a_text_and_ends_on_its_own_screen_is_marked_put_back(tmp_path, monkeypatch):
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    s = sensed(tmp_path)
    steps = [(view(), Image.new("RGB", (160, 144), "black")), (text, Image.new("RGB", (160, 144), "white")),
             (view(pos=(0, -1)), Image.new("RGB", (160, 144), "black"))]  # the odometer says it walked; the screen says it did not
    env = Frames(s, steps).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "place", "go north", card.Dest("place", "a1", (0, -1)), "measured"))
    assert tuple(s.view.pos) != (0, 0)  # the old position check cannot see it
    assert s.refused_now and act.then(s, wake, s.map.area) == "put back where you started"
    assert [r["said"] for r in s.refused.values()] == ["DO NOT GO AWAY YET"]


def test_the_live_put_back_of_s4_is_the_same_place_though_a_sprite_moved(tmp_path):
    """The pair from s4_pick_starter (2026-11-14, scripts/putback_check.py): the game said the line again and walked the player back; Oak's sprite moved
    2 of the 81 cells, the ground did not. The pixels alone say the screen changed, so the cells are what tell the two visits apart from a walk."""
    before, after = (Image.open(FIXTURES / n).convert("RGB") for n in ("putback_before.png", "putback_after.png"))
    s = sensed(tmp_path, view(cells=cells(after)))
    s.frame = after
    assert ImageChops.difference(before, after).getbbox() is not None
    assert act.put_back(before, cells(before), s)


def test_a_walk_that_reads_again_a_text_the_run_already_knew_is_still_marked_put_back(tmp_path, monkeypatch):
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    s = sensed(tmp_path)
    s.texts = ["DO NOT GO AWAY YET"]  # the same words, on the second attempt at the same edge
    steps = [(view(), Image.new("RGB", (160, 144), "black")), (text, Image.new("RGB", (160, 144), "white")),
             (view(), Image.new("RGB", (160, 144), "black"))]
    env = Frames(s, steps).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "place", "go south", card.Dest("place", "a1", (0, 1)), "measured"))
    assert s.texts == ["DO NOT GO AWAY YET"]  # a re-read adds no page
    assert s.refused_now and act.then(s, wake, s.map.area) == "put back where you started"
    assert [r["said"] for r in s.refused.values()] == ["DO NOT GO AWAY YET"]


def test_a_walk_that_moved_and_then_read_a_text_is_not_refused(tmp_path, monkeypatch):
    """The first walk south in s4 moved the player two cells and was stopped by the same line: the screen scrolled, so nothing was put back."""
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    cells_ = [[FLOOR] * COLS for _ in range(ROWS)]
    cells_[0] = ["OTHER"] * COLS
    s = sensed(tmp_path)
    steps = [(view(), Image.new("RGB", (160, 144), "black")), (text, Image.new("RGB", (160, 144), "white")),
             (view(pos=(0, 1), cells=cells_), Image.new("RGB", (160, 144), "grey"))]
    env = Frames(s, steps).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "place", "go south", card.Dest("place", "a1", (0, 1)), "measured"))
    assert not s.refused_now and s.refused == {} and act.then(s, wake, s.map.area) == "moved on"


def test_a_walk_that_reads_a_text_and_ends_on_another_screen_is_not_put_back(tmp_path, monkeypatch):
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    cells[0] = ["OTHER"] * COLS  # the screen scrolled: the player is somewhere new
    s = sensed(tmp_path)
    steps = [(view(), Image.new("RGB", (160, 144), "black")), (text, Image.new("RGB", (160, 144), "white")),
             (view(pos=(0, -1), cells=cells), Image.new("RGB", (160, 144), "grey"))]
    env = Frames(s, steps).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "place", "go north", card.Dest("place", "a1", (0, -1)), "measured"))
    assert not s.refused_now and s.refused == {} and act.then(s, wake, s.map.area) != "put back where you started"


def test_the_three_pages_of_one_box_stitch_into_the_sentence_they_spell():
    pages = ["raise your young", "raise your young POKéMON by making", "POKéMON by making it fight!"]
    assert act.stitch(pages) == "raise your young POKéMON by making it fight!"


def test_a_line_repeated_on_purpose_is_kept_and_pages_with_no_overlap_are_joined_with_a_space():
    assert act.stitch(["No! No! I said no!"]) == "No! No! I said no!"  # a repeat inside one page is the page's own words
    assert act.stitch(["No! No!", "No! No!", "and then it was quiet"]) == "No! No! and then it was quiet"  # a page's repeated line is the same line, not a new one
    assert act.stitch(["first line", "second line"]) == "first line second line"
    assert act.stitch(["a page\nand its second line", "and its second line\nthen more"]) == "a page and its second line then more"


def test_an_a_press_through_three_overlapping_pages_is_one_conversation_record(tmp_path, monkeypatch):
    pages = [view(layout="box", glyphs=glyph_rows(r14="HELLO THERE")),
             view(layout="box", glyphs=glyph_rows(r14="HELLO THERE", r16="FRIEND OF MINE")),
             view(layout="box", glyphs=glyph_rows(r14="FRIEND OF MINE", r16="GOOD BYE"))]
    s = sensed(tmp_path)
    env = Script(s, [view(), *pages, view()]).patch(monkeypatch)
    act._Act(env, s).ask((0, 0), "UP")
    assert [(r["opened_by"], r["text"]) for r in s.said] == [("facing", "HELLO THERE FRIEND OF MINE GOOD BYE")]
    assert s.said[0]["speaker"] == "" and s.said[0]["area"] == s.map.area


def test_pressing_a_facing_a_tracked_sprite_that_shows_text_confirms_it_as_a_person(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    s.map.see(view(), 2, tracks=[("t1", (4, 3))])  # a sprite on the cell above the player: (0, -1) in the map's numbers
    env = Script(s, [view(), view(layout="box", glyphs=glyph_rows(r14="HELLO")), view()]).patch(monkeypatch)
    act._Act(env, s).ask((0, 0), "UP")
    assert s.map.track_kind["t1"] == ["person", "confirmed"] and s.map.tracked["t1"][0].kind == "person"


def test_a_box_already_up_when_the_decision_starts_extends_the_record_it_belongs_to(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    first = view(layout="box", glyphs=glyph_rows(r14="HELLO THERE"))
    env = Script(s, [first, view()]).patch(monkeypatch)
    s.view = first
    act.settle_text(env, s)
    assert [(r["opened_by"], r["text"]) for r in s.said] == [("by itself", "HELLO THERE")] and not s.said_tail
    s.said[-1]["opened_by"], s.said[-1]["at"], s.said_tail = "walking", 1, True  # its box was left up: the tail belongs to that record
    tail = view(layout="box", glyphs=glyph_rows(r14="HELLO THERE", r16="FRIEND OF MINE"))
    env = Script(s, [tail, view()]).patch(monkeypatch)
    s.texts.clear(); s.view = tail
    act.settle_text(env, s)
    assert [(r["opened_by"], r["text"]) for r in s.said] == [("walking", "HELLO THERE FRIEND OF MINE")]


def test_the_outcome_is_the_first_signal_that_holds(tmp_path):
    s = sensed(tmp_path); area = s.map.area
    assert act.then(s, act.Wake("finished", ["no_change"]), area) == "nothing changed"
    assert act.then(s, act.Wake("finished"), area) == "moved on"
    s.refused_now = True
    assert act.then(s, act.Wake("finished"), area) == "put back where you started"
    s.refused_now, s.map.area = False, "a2"
    assert act.then(s, act.Wake("finished"), area) == "the screen changed to a new place"


def test_an_action_list_stops_at_the_first_action_that_changes_the_situation(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view(pos=(0, 0)), view(pos=(0, -1)), view(layout="box", glyphs=glyph_rows(r14="HELLO")), view(), view()], ["moved", "event"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 3}, {"do": "press", "keys": ["DOWN"]}])
    assert env.pressed == ["UP", "UP", "A"] and [w.kind for _, w, _ in out] == ["new_text"] and len(out) == 1  # the text the step opened ends the list: the press after it never ran


def test_a_pick_moves_the_cursor_down_to_the_named_row_and_presses_A(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view(layout="m", glyphs=glyph_rows(r2="▶NEW GAME", r4=" CONTINUE"))] * 3).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "pick", "row": "continue"}])
    assert env.pressed == ["DOWN", "A"] and out[0][0] == 'pick "continue"' and out[0][1] is not None


def test_a_pick_of_a_row_that_is_not_on_the_menu_is_skipped_unpressed(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view(layout="m", glyphs=glyph_rows(r2="▶NEW GAME"))] * 3).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "pick", "row": "OPTIONS"}, {"do": "press", "keys": ["A"]}])
    assert env.pressed == [] and out == [('pick "OPTIONS"', None, 'pick "OPTIONS": no such row')]


def test_a_pick_on_a_world_screen_and_a_walk_with_no_drawn_map_are_skipped_unpressed(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    env = Script(s, [view()] * 3).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "pick", "row": "NEW GAME"}])
    assert env.pressed == [] and out == [('pick "NEW GAME"', None, 'pick "NEW GAME": not on this screen')]
    out = act.run_actions(env, s, [{"do": "walk_to", "x": 8, "y": -1}])
    assert env.pressed == [] and out == [("walk_to (8,-1)", None, "walk_to (8,-1): no known path")]


def _cell_rel(s, cell):
    x0, y0 = s.map.shown["origin"]
    return cell[0] - x0, cell[1] - y0


def test_a_walk_to_a_wall_with_no_reachable_neighbour_is_skipped_with_that_reason(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    target = (s.map.pos[0] + 3, s.map.pos[1]); s.map.shown["bumped"] = {target}
    monkeypatch.setattr(s.map, "_search", lambda *a, **k: ({}, {tuple(s.map.pos): 0.0}))  # nothing reachable but the player's own cell, which is not beside the target
    env = Script(s, [view()] * 3).patch(monkeypatch)
    x, y = _cell_rel(s, target)
    out = act.run_actions(env, s, [{"do": "walk_to", "x": x, "y": y}])
    assert env.pressed == [] and out == [(f"walk_to ({x},{y})", None, f"walk_to ({x},{y}): nothing beside ({x},{y}) is reachable yet")]


def test_a_walk_to_a_solid_cell_already_beside_turns_to_face_it_and_the_use_after_it_still_runs(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii(); s.map.facing = "DOWN"
    target = (s.map.pos[0], s.map.pos[1] - 1); s.map.shown["bumped"] = {target}
    env = Script(s, [view()] * 6).patch(monkeypatch)
    x, y = _cell_rel(s, target)
    out = act.run_actions(env, s, [{"do": "walk_to", "x": x, "y": y}, {"do": "use", "dir": "UP"}])
    assert env.pressed[0] == "UP" and out[0][1].kind == "beside" and "facing UP toward it" in out[0][2]  # a press into a solid cell only turns the player
    assert [t for t, _, _ in out] == [f"walk_to ({x},{y})", "use UP"] and env.pressed[-1] == "A"  # beside is where a sign or person is used from: the list goes on


def test_a_use_facing_nothing_that_opens_no_text_says_nothing_there_to_use(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.facing = "UP"
    env = Script(s, [view()] * 3).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "use", "dir": "UP"}])
    assert env.pressed == ["A"] and out[0][2].startswith("nothing there to use")


def test_a_step_that_the_first_press_bumps_says_it_was_blocked_at_once_by_a_wall(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    env = Script(s, [view()] * 3, ["blocked"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 3}])
    x, y = _cell_rel(s, (s.map.pos[0], s.map.pos[1] - 1))
    assert env.pressed == ["UP"] and out[0][2] == f"blocked at once by a wall at ({x},{y}); 1 presses"


def test_a_new_look_wake_does_not_end_a_movement_list(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    wakes = iter([act.Wake("unknown"), act.Wake("finished")])
    monkeypatch.setattr(act, "carry_out", lambda *a, **k: next(wakes))
    out = act.run_actions(None, s, [{"do": "walk_to", "x": 0, "y": -1}, {"do": "step", "dir": "UP", "n": 1}])
    assert [w.kind for _, w, _ in out] == ["unknown", "finished"]


def test_a_step_that_moves_says_where_it_left_the_player(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    env = Script(s, [view(pos=(0, 0)), view(pos=(0, -1)), view(pos=(0, -1))], ["moved"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 1}])
    assert out[0][1].where == f"now at {s.map.at()} in {act._short(s.map, s.map.area)}"


def test_a_step_that_the_first_press_bumps_says_where_the_wall_was(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    env = Script(s, [view()] * 3, ["blocked"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 3}])
    x, y = _cell_rel(s, (s.map.pos[0], s.map.pos[1] - 1))
    assert out[0][1].where == f"bumped a wall at ({x},{y})"


def test_a_step_through_an_exit_names_the_letter_and_whether_the_place_is_new_or_back(tmp_path):
    class Mp:
        area, pos, anchor = "a2", (3, 4), {"a2": (0, 0)}
        shown = {"exits": {"B": SimpleNamespace(area="a1", to_area="a2")}}
        def describe(self, area): return f"{area} (indoors, 1 way out known, no name read yet)"
        def at(self): return "(3,4)"
    s = SimpleNamespace(map=Mp())
    s.map.visits = [(1, "a1"), (5, "a2")]
    assert act._where(s, "a1", (3, 5), ["UP"]) == "went through B to a2 (indoors), new place"
    s.map.visits = [(1, "a2"), (3, "a1"), (5, "a2")]
    assert act._where(s, "a1", (3, 5), ["UP"]) == "went through B back to a2 (indoors)"
    s.map.shown = {"exits": {}}
    assert act._where(s, "a1", (3, 5), ["UP"]) == "went up through an exit back to a2 (indoors)"


def test_a_use_after_a_walk_presses_A_facing_the_way_the_walk_went(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    x0, y0 = s.map.shown["origin"]
    env = Script(s, [view(pos=(0, 0)), view(pos=(0, -1)), view(pos=(0, -1)), view(pos=(0, -1))], ["moved"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "walk_to", "x": -x0, "y": -1 - y0}, {"do": "use", "dir": "UP"}])
    assert env.pressed == ["UP", "A"] and [w.kind for _, w, _ in out] == ["arrived", "finished"]


def test_a_step_tried_three_times_with_nothing_new_still_runs_on_the_list(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    monkeypatch.setattr(s.journal, "stuck", lambda: {card.act_key(s, "step", {"dir": "UP", "n": 1})})  # the old path's loop breaker would refuse it
    env = Script(s, [view(pos=(0, 0)), view(pos=(0, -1))], ["moved"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 1}])
    assert env.pressed == ["UP"] and out[0][1].kind == "arrived"


def test_a_step_into_a_cell_bumped_before_still_presses_a_person_may_have_moved(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii(); s.map.shown["bumped"] = {(s.map.pos[0], s.map.pos[1] - 1)}
    env = Script(s, [view()] * 3).patch(monkeypatch)
    act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 1}])
    assert env.pressed == ["UP"]


def test_a_step_stops_before_a_known_way_out_and_says_to_walk_to_it(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    door = (s.map.pos[0], s.map.pos[1] - 1)
    monkeypatch.setattr(s.map, "danger", lambda area=None: {door})
    env = Script(s, [view()] * 3).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "step", "dir": "UP", "n": 3}])
    assert env.pressed == [] and "stopped before a way out" in out[0][2] and "walk_to it to go through" in out[0][2]  # one60_3 stepped through a house door 9 times


def test_recall_finds_a_game_text_by_a_word_presses_nothing_and_ends_the_list(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    s.texts.append("PROF. OAK'S LAB is north")
    env = Script(s, [view()] * 3).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "recall", "query": "where is the oak lab"}, {"do": "press", "keys": ["UP"]}])
    assert env.pressed == [] and len(out) == 1 and out[0][1].kind == "recalled" and out[0][2] == "1 hits"
    assert s.recalled == ["text: PROF. OAK'S LAB is north"]


def test_a_walk_to_a_mark_walks_to_its_cell_and_an_unknown_mark_or_place_is_skipped_unpressed(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.ascii()
    s.map.shown["marks"]["+1"] = (s.map.pos[0], s.map.pos[1] - 1)  # the cell above the player
    env = Script(s, [view(pos=(0, -1))] * 3, ["moved"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "walk_to", "mark": "+1"}])
    assert env.pressed == ["UP"] and out[0][0].startswith("walk_to +1 (")
    env.pressed.clear()
    assert act.run_actions(env, s, [{"do": "walk_to", "mark": "+9"}]) == [("walk_to +9", None, "walk_to +9: no mark +9 on the map")]
    assert act.run_actions(env, s, [{"do": "go", "place": "a7"}]) == [("go a7", None, "go a7: no such place")] and env.pressed == []
