from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageChops

from player import act, card
from player.menus import Menus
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
    act.carry_out(env, s, card.Option(1, "buttons", "confirm", "A", "measured"), ("A",))
    assert s.refused[(card.okey("buttons", "A", s), "a1")]["said"] == "DO NOT GO AWAY YET"


def test_a_walk_that_opens_a_text_and_moves_on_is_not_refused(tmp_path, monkeypatch):
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    s = sensed(tmp_path)
    env = Script(s, [view(), text, view(pos=(1, 0))]).patch(monkeypatch)
    act.carry_out(env, s, card.Option(1, "buttons", "confirm", "A", "measured"), ("A",))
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


def test_a_press_facing_a_cell_that_shows_nothing_empties_it_and_drops_its_sprite(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    s.map.see(view(), 2, tracks=[("t1", (4, 3))])
    env = Script(s, [view(), view(), view()]).patch(monkeypatch)
    assert act._Act(env, s).ask((0, 0), "UP") == "none"
    assert s.map.edge(s.map.area, (0, 0), "UP").none_at == s.step and "t1" not in s.map.tracked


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


def _cell_rel(s, cell):
    x0, y0 = s.map.shown["origin"]
    return cell[0] - x0, cell[1] - y0


def test_a_step_through_an_exit_names_the_letter_and_whether_the_place_is_new_or_back(tmp_path):
    class Mp:
        area, pos, anchor = "a2", (3, 4), {"a2": (0, 0)}
        shown = {"exits": {"B": SimpleNamespace(area="a1", to_area="a2")}}
        def describe(self, area, pos=None): return f"{area} (indoors, 1 way out known, no name read yet)"
        def at(self): return "(3,4)"
    s = SimpleNamespace(map=Mp())
    s.map.visits = [(1, "a1"), (5, "a2")]
    assert act._where(s, "a1", (3, 5), ["UP"]) == "went through B to a2 (indoors), new place"
    s.map.visits = [(1, "a2"), (3, "a1"), (5, "a2")]
    assert act._where(s, "a1", (3, 5), ["UP"]) == "went through B back to a2 (indoors)"
    s.map.shown = {"exits": {}}
    assert act._where(s, "a1", (3, 5), ["UP"]) == "went up through an exit back to a2 (indoors)"




def test_a_walk_that_opens_a_known_text_stops_pressing_and_says_the_text_came_again(tmp_path, monkeypatch):
    """LV screen_line2 decisions 22-27: a DOWN opened Oak's 'Don't go away' again; the walk pressed DOWN into the box and said 'nothing moved'."""
    text = view(layout="box", glyphs=glyph_rows(r14="DO NOT GO AWAY YET"))
    s = sensed(tmp_path)
    s.texts = ["DO NOT GO AWAY YET"]
    steps = [(view(), Image.new("RGB", (160, 144), "black")), (text, Image.new("RGB", (160, 144), "white")),
             (view(), Image.new("RGB", (160, 144), "black"))]
    env = Frames(s, steps).patch(monkeypatch)
    monkeypatch.setattr(act, "outcome", lambda b, a, k, blank: "moved")  # the live press read as a step, not an event
    pressed = []; real = env.press; env.press = lambda key, *a, **k: (pressed.append(key), real(key))
    wake = act.carry_out(env, s, card.Option(1, "place", "go south", card.Dest("place", "a1", (0, 3)), "measured"))
    assert pressed[:2] == ["DOWN", "A"]
    assert wake.game == "said again 'DO NOT GO AWAY YET' (2nd time); put you back where you started"
    assert "view_scrolled" not in wake.effects  # walked and walked back: nothing changed, so the plan that led here is not shown again (long_3: 5 times into the same refusal)
    assert s.map.turned(s.map.area, s.map.pos, "DOWN")  # the walk was turned back: its edge is closed, so explore stops picking edges behind it (gemma_ledger3_1211)


def test_a_grid_opening_is_not_a_typed_field(tmp_path, monkeypatch):
    """gemma_lab_1210: A on YES opened the nickname grid; the rows that changed (its prompt) were read as a typed name."""
    menu_ = view(layout="box", glyphs=glyph_rows(r12="give a nickname", r14="  YES", r4="A B C D E F G H I", r6="J K L M N O P Q R"))  # two letter rows: not yet a grid
    grid = view(layout="box", glyphs=glyph_rows(r12="to CHARMANDER", r14="  YES", r4="A B C D E F G H I", r6="J K L M N O P Q R", r8="S T U V W X Y Z"))
    s = sensed(tmp_path, menu_)
    env = Script(s, [menu_, grid]).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "buttons", "confirm", "A", "measured"), ("A",))
    assert wake.typed == ""


class Grid:
    """A live name-entry grid: arrows move the cursor one letter (two glyphs across, two rows down), A types the letter under it, START finishes (the layout changes)."""
    LETTERS = ["ABCDEFGHI", "JKLMNOPQR", "STUVWXYZ"]

    def __init__(self, s): self.s, self.r, self.c, self.field, self.done, self.pressed = s, 0, 0, "", False, []

    def frame(self):
        rows = {f"r{4 + 2 * i}": " " + " ".join(letters) for i, letters in enumerate(self.LETTERS)}
        g = glyph_rows(r2=self.field, **rows)
        g[4 + 2 * self.r][2 * self.c] = "c_" + card.CURSOR
        return view(layout="done" if self.done else "box", glyphs=g)

    def press(self, key, frames=8, on_frame=None):
        self.pressed.append(key); n = len(self.LETTERS[self.r])
        if key == "RIGHT": self.c = min(self.c + 1, n - 1)
        elif key == "LEFT": self.c = max(self.c - 1, 0)
        elif key in ("UP", "DOWN"): self.r = max(0, min(2, self.r + (1 if key == "DOWN" else -1))); self.c = min(self.c, len(self.LETTERS[self.r]) - 1)
        elif key == "A": self.field += self.LETTERS[self.r][self.c]
        elif key == "START": self.done = True


def test_type_walks_the_cursor_to_each_letter_of_the_name_and_finishes(tmp_path, monkeypatch):
    """gemma_lab2_1210: type "RED" pressed A three times on the letter under the cursor and named the starter 'AAA'."""
    grid = Grid(None)
    s = sensed(tmp_path, grid.frame()); grid.s = s
    s.env, s.senses, s.frame = grid, SimpleNamespace(view=lambda frame: grid.frame()), 0
    monkeypatch.setattr(act, "wait_settled", lambda env: SimpleNamespace(frame=len(grid.pressed), blank_seen=False))
    monkeypatch.setattr(act, "outcome", lambda b, a, k, blank: "event")
    act.carry_out(grid, s, card.Option(1, "type", 'type "RED"', "RED", "measured"))
    assert grid.field == "RED" and grid.done


def test_a_press_on_a_menu_says_where_the_cursor_went_not_a_wall(tmp_path, monkeypatch):
    """gemma_lab3_1210: DOWN moved the battle cursor from SCRATCH to GROWL and the line said 'Bumped a wall at (4,8)'."""
    first = view(layout="box", glyphs=glyph_rows(r14=" ▶SCRATCH", r16="  GROWL"))
    second = view(layout="box", glyphs=glyph_rows(r14="  SCRATCH", r16=" ▶GROWL"))
    s = sensed(tmp_path, first)
    env = Script(s, [first, second]).patch(monkeypatch)
    wake = act.carry_out(env, s, card.Option(1, "buttons", "press DOWN", None, "measured"), ("DOWN",))
    assert wake.where == 'cursor moved from "SCRATCH" to "GROWL"'


def test_explore_with_nothing_untried_here_travels_to_the_nearest_other_place_that_has_edges(tmp_path, monkeypatch):
    s = sensed(tmp_path); mp = s.map; travelled = []
    trips = {"near": (1, []), "mid": (4, []), "far": (9, [])}  # near has no edges; mid is the nearest that has some
    for a in trips: monkeypatch.setitem(mp.areas, a, None)
    monkeypatch.setattr(mp, "trip", lambda goal: trips.get(goal))
    monkeypatch.setattr(mp, "last_pos", lambda area: (0, 0)); monkeypatch.setattr(mp, "untried", lambda area=None, start=None: [(1, (0, 0), "UP")] if area in ("mid", "far") else [])
    a = act._Act(Script(s, [view()]), s)
    monkeypatch.setattr(a, "travel", lambda t: travelled.append(t.area) or "arrived")
    monkeypatch.setattr(a, "sweep", lambda pick, front=False: "swept")
    assert a.explore({}) == "swept" and travelled == ["mid"]
    assert s.lead == {"place": "mid", "side": None, "since": s.step, "name": None}


def test_explore_asked_for_a_finished_place_says_so_and_where_there_is_something_left(tmp_path, monkeypatch):
    s = sensed(tmp_path); mp = s.map
    trips = {"done": (0, []), "mid": (4, [])}
    for k in trips: monkeypatch.setitem(mp.areas, k, None)
    monkeypatch.setattr(mp, "trip", lambda goal: trips.get(goal))
    monkeypatch.setattr(mp, "last_pos", lambda area: (0, 0)); monkeypatch.setattr(mp, "untried", lambda area=None, start=None: [(1, (0, 0), "UP")] if area == "mid" else [])
    monkeypatch.setattr(mp, "leads", lambda area: {"edges": {}, "things": []})
    a = act._Act(Script(s, [view()]), s)
    assert a.explore({"place": "done"}) == "done" and a.info == "no untried edges left in done; places with untried edges: mid (about 4 steps)" and not a.keys


def test_explore_in_a_place_with_only_unchecked_things_left_names_their_marks(tmp_path, monkeypatch):
    s = sensed(tmp_path); mp = s.map
    monkeypatch.setattr(mp, "last_pos", lambda area: (0, 0)); monkeypatch.setattr(mp, "untried", lambda area=None, start=None: [])
    monkeypatch.setattr(mp, "leads", lambda area: {"edges": {}, "things": [(1, -8), (2, -8)]})
    monkeypatch.setattr(mp, "trip", lambda goal: None)
    mp.shown = {"marks": {"*1": (1, -8), "*2": (2, -8)}}
    a = act._Act(Script(s, [view()]), s)
    assert a.explore({"place": mp.area}) == "done"
    assert a.info == f"no untried edges left in {mp.area}; 2 things not checked there (*1 *2: check)"  # gemma_ledger4_1211: the starter balls, explored past 8 times


def test_a_bare_explore_with_nothing_left_anywhere_says_so(tmp_path, monkeypatch):
    s = sensed(tmp_path); mp = s.map
    monkeypatch.setattr(mp, "last_pos", lambda area: (0, 0)); monkeypatch.setattr(mp, "untried", lambda area=None, start=None: [])
    monkeypatch.setattr(mp, "leads", lambda area: {"edges": {}, "things": []})
    monkeypatch.setattr(mp, "rim", lambda area=None: [])
    a = act._Act(Script(s, [view()]), s)
    assert a.explore({}) == "done" and a.info == f"no untried edges left in {mp.area}" and not a.keys  # gemma_orient_1211 decisions 20-21: a bare "nothing new"


def test_a_menu_press_is_learned_passively_cursor_moves_keep_the_menu_and_an_opened_menu_is_recorded(tmp_path, monkeypatch):
    from player.menus import Menus
    on_item = view(layout="box", glyphs=glyph_rows(r12=" ▶ITEM", r14="  BAG"))
    on_bag = view(layout="box", glyphs=glyph_rows(r12="  ITEM", r14=" ▶BAG"))
    sub = view(layout="box", glyphs=glyph_rows(r12=" ▶POTION", r14="  ANTIDOTE"))
    s = sensed(tmp_path, on_item); s.menus = Menus()
    item_key = card.menu_key(s)
    a = act._Act(Script(s, [on_item, on_bag, sub]).patch(monkeypatch), s)
    a.press("DOWN"); a.press("A")
    assert s.menus.press[("menu", "DOWN")]["moved the cursor"] == 1  # the same menu: the cursor's place is not part of its identity
    assert s.menus.rec[(item_key, "BAG")][f"opened {card.menu_key(s)}"] == 1


def battle(cursor="FIGHT"):
    """The main battle menu, the cursor on `cursor`: FIGHT, ITEM and RUN, as the glyph rows read."""
    rows_ = {"FIGHT": (" ▶FIGHT", "  ITEM", "  RUN"), "ITEM": ("  FIGHT", " ▶ITEM", "  RUN")}[cursor]
    return view(layout="box", glyphs=glyph_rows(r12=rows_[0], r14=rows_[1], r16=rows_[2]))


MENU_LAYOUTS = {"box": "menu"}  # a box screen is a menu once it has rows: the layout is known, so no 'unknown' wake


def test_pick_a_row_on_the_bag_goes_back_to_the_battle_menu_and_picks_it(tmp_path, monkeypatch):
    """The main battle menu -> ITEM opened the bag; picking FIGHT from the bag presses B (back on the battle menu), then A on FIGHT."""
    bag = view(layout="box", glyphs=glyph_rows(r12=" ▶POTION", r14="  ANTIDOTE"))
    s = sensed(tmp_path, bag, MENU_LAYOUTS); s.menus = Menus()
    bag_key, battle_key = card.menu_key(s), card.menu_key(sensed(tmp_path, battle()))
    s.menus.note("menu", battle_key, "ITEM", "A", "menu", bag_key, "opened", 1, rows_after=["POTION", "ANTIDOTE"])
    s.menus.note("menu", bag_key, "POTION", "B", "menu", battle_key, "changed screen", 2, rows_after=["FIGHT", "ITEM", "RUN"])
    env = Script(s, [bag, battle(), battle()]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "pick", "row": "FIGHT"}])
    assert env.pressed == ["B", "A"] and out[0][1].typed == 'went to the menu with "FIGHT" first'


def test_pick_a_row_on_the_moves_goes_through_fight_when_the_cursor_is_elsewhere(tmp_path, monkeypatch):
    """On the battle menu with the cursor on ITEM, SCRATCH is on the moves that FIGHT opened: the cursor goes UP to FIGHT, A opens the moves, A on SCRATCH."""
    moves = view(layout="box", glyphs=glyph_rows(r12=" ▶SCRATCH", r14="  GROWL"))
    s = sensed(tmp_path, battle("ITEM"), MENU_LAYOUTS); s.menus = Menus()
    battle_key, moves_key = card.menu_key(s), card.menu_key(sensed(tmp_path, moves))
    s.menus.note("menu", battle_key, "FIGHT", "A", "menu", moves_key, "opened", 1, rows_after=["SCRATCH", "GROWL"])
    env = Script(s, [battle("ITEM"), battle("FIGHT"), moves, moves]).patch(monkeypatch)
    act.run_actions(env, s, [{"do": "pick", "row": "SCRATCH"}])
    assert env.pressed == ["UP", "A", "A"]


def test_a_learned_way_that_is_not_as_before_stops_without_pressing_a(tmp_path, monkeypatch):
    bag = view(layout="box", glyphs=glyph_rows(r12=" ▶POTION", r14="  ANTIDOTE"))
    yes_no = view(layout="box", glyphs=glyph_rows(r12=" ▶YES", r14="  NO"))
    s = sensed(tmp_path, bag, MENU_LAYOUTS); s.menus = Menus()
    bag_key, battle_key = card.menu_key(s), card.menu_key(sensed(tmp_path, battle()))
    s.menus.note("menu", battle_key, "ITEM", "A", "menu", bag_key, "opened", 1, rows_after=["POTION", "ANTIDOTE"])
    s.menus.note("menu", bag_key, "POTION", "B", "menu", battle_key, "changed screen", 2, rows_after=["FIGHT", "ITEM", "RUN"])
    env = Script(s, [bag, yes_no]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "pick", "row": "FIGHT"}])
    assert env.pressed == ["B"] and "was not as before" in out[0][1].detail and out[0][1].kind == "surprise"


def test_named_actions_press_the_buttons_their_screen_offers(tmp_path, monkeypatch):
    menu_ = view(layout="box", glyphs=glyph_rows(r12=" ▶FIGHT", r14="  ITEM"))
    s = sensed(tmp_path, menu_, MENU_LAYOUTS); s.menus = Menus()
    env = Script(s, [menu_] * 4).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "scroll", "dir": "DOWN"}, {"do": "swap"}, {"do": "back"}])
    assert env.pressed == ["DOWN", "SELECT", "B"] and len(out) == 3


def test_an_action_the_screen_does_not_offer_is_skipped_not_on_this_screen(tmp_path, monkeypatch):
    menu_ = view(layout="box", glyphs=glyph_rows(r12=" ▶FIGHT", r14="  ITEM"))
    s = sensed(tmp_path, menu_, MENU_LAYOUTS); s.menus = Menus()
    env = Script(s, [menu_]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "walk_to", "x": 1, "y": 1}, {"do": "open_menu"}])
    assert env.pressed == [] and out == [("walk_to (1,1)", None, "walk_to (1,1): not on this screen")]


def test_a_menu_that_closes_with_a_blank_leaves_the_player_where_it_stood(tmp_path, monkeypatch):
    s = sensed(tmp_path, view(pos=(3, 0))); assert s.map.pos == (3, 0)
    after = view(); after.area_cut = True  # the scroll tracker counts from 0 again
    env = Script(s, [view("dialogue", pos=(3, 0)), after], ["event"]).patch(monkeypatch); act._Act(env, s).press("A"); s.map.see(after, 2)
    assert (s.map.area, s.map.pos, len(s.map.areas)) == ("a1", (3, 0), 1)


def test_a_door_that_does_not_cut_is_remembered_and_a_door_that_cuts_is_gone_into(tmp_path, monkeypatch):
    s = sensed(tmp_path); mp = s.map; door = (mp.pos[0] + 1, mp.pos[1]); mp.shown = {"marks": {"+1": door}}
    a = act._Act(Script(s, [view()]), s)
    monkeypatch.setattr(a, "go", lambda cell: "arrived"); monkeypatch.setattr(a, "step", lambda d, n: "blocked")
    assert a.enter(door) == "done" and a.info == "door +1 did not open" and (mp.area, door) in mp.no_door
    b = act._Act(Script(s, [view()]), s)
    def cut(d, n): mp.area = "a9"; return "cut"  # the step went through the door: another place
    monkeypatch.setattr(b, "go", lambda cell: "arrived"); monkeypatch.setattr(b, "step", cut)
    assert b.enter(door) == "done" and b.info == "went in at +1"


def test_explore_with_no_place_asked_goes_for_a_door_before_an_edge(tmp_path, monkeypatch):
    s = sensed(tmp_path); mp = s.map; did = []
    monkeypatch.setattr(mp, "unentered", lambda area=None: [(2, (1, 1))])
    a = act._Act(Script(s, [view()]), s)
    monkeypatch.setattr(a, "passing", lambda: None)
    monkeypatch.setattr(a, "enter", lambda cell: did.append(("door", cell)) or "done")
    monkeypatch.setattr(a, "sweep", lambda pick, front=False: did.append(("sweep", None)) or "done")
    a.explore({})
    assert did == [("door", (1, 1)), ("sweep", None)]  # the door did not take it anywhere: the edges in the same decision
