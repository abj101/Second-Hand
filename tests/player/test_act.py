from types import SimpleNamespace

from PIL import Image

from player import act, card
from player.senses import COLS, ROWS
from tests.player.screens import FLOOR, Script, glyph_rows, sensed, view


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


def test_an_exit_that_does_not_cut_ends_the_trip_with_route_failed_and_is_tallied(tmp_path, monkeypatch):
    s = sensed(tmp_path); other, e = exit_to_other(s)
    option = card.Option(1, "place", "go", card.Dest("place", other), "measured")
    wake = act.carry_out(Script(s, [view()] * 2, ["moved"]).patch(monkeypatch), s, option)
    assert wake.kind == "route_failed" and e.failed == 1 and e.tally["moved"] == 1
    assert "failed 1 times" in next(o.text for o in card.options(s) if o.kind == "exit")


def test_a_trip_walks_its_legs_across_areas_and_arrives_in_the_last(tmp_path, monkeypatch):
    s = sensed(tmp_path); other, e = exit_to_other(s)
    option = card.Option(1, "place", "go", card.Dest("place", other), "measured")
    env = Script(s, [view(), view()], ["cut"]).patch(monkeypatch)
    monkeypatch.setattr(s.map, "moved", lambda *a: setattr(s.map, "area", other))  # the cut lands in the other area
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
