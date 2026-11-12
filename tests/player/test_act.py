from player import act, card
from tests.player.screens import FLOOR, Script, glyph_rows, sensed, view


def go(tmp_path, monkeypatch, option, views, outcomes, keys=()):
    s = sensed(tmp_path)
    env = Script(s, views, outcomes).patch(monkeypatch)
    return s, env, act.carry_out(env, s, option, keys)


def column(n, **kw): return [view(pos=(0, -i), **kw) for i in range(n)]


def test_walk_records_every_press_outcome_in_looks_and_map(tmp_path, monkeypatch):
    option = card.Option(1, "explore", "go", (0, -2), "measured")
    s, env, wake = go(tmp_path, monkeypatch, option, column(3), ["moved", "moved"])
    assert env.pressed == ["UP", "UP"] and tuple(s.map.pos) == (0, -2)
    assert sum(s.looks.counts(FLOOR, "UP").values()) == 5  # three recorded in the fixture, two by the walk
    assert wake.kind == "finished" and "view_scrolled" in wake.effects


def test_a_bump_is_remembered_by_the_map_and_the_next_route_avoids_it(tmp_path, monkeypatch):
    option = card.Option(1, "explore", "go", (0, -2), "measured")
    s, env, _ = go(tmp_path, monkeypatch, option, [view()] * 4, ["blocked"] + ["moved"] * 3)
    assert (0, 0, "UP") in s.map.areas[s.map.area].blocked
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
    s = sensed(tmp_path); a = s.map.areas[s.map.area]
    for x in (-1, 0, 1): a.blocked.add((x, -1, "UP"))  # bumps recorded by earlier decisions: the map, not the walk, remembers them
    path, pos = s.map.route((0, -3)), (0, 0)
    for d in path:
        assert (*pos, d) not in a.blocked
        pos = (pos[0] + DELTA[d][0], pos[1] + DELTA[d][1])
    assert pos == (0, -3) and len(path) > 3
