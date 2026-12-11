"""The learned chance wired in: it ranks and costs cells nothing has tested, and never overrules a press."""
import numpy as np
import pytest
from PIL import Image

from player import act
from player.eyes import Eyes, patch
from player.map import Map
from player.senses import COLS, PLAYER, ROWS, View
from tests.player.screens import Script, sensed, view


class Fake:
    """A stand-in player.eyes.Eyes: a fixed or per-cell chance, and what it was asked, taught and told to score."""

    def __init__(self, chance=0.5): self.value, self.asked, self.labels, self.scores = chance, [], [], []

    def ready(self): return True

    def chance(self, frame, col, row):
        self.asked.append((col, row))
        return self.value(col, row) if callable(self.value) else self.value

    def label(self, *a): self.labels.append(a)

    def score(self, *a): self.scores.append(a)


class Ground:
    """Stub look table: nothing is labelled and nothing has been pressed."""

    def expect(self, look, direction, under=None, pair_only=False): return None

    def label(self, look, teacher=False): return None


class Wall(Ground):
    """One look bumped from every side: a tested wall."""

    def expect(self, look, direction, under=None, pair_only=False): return ("blocked", 1.0, 9) if look == "wall" else None


def view_at(at):
    """A 9 x 10 view of a synthetic world whose every cell's look is unique: f"{tag}{x},{y}" of its world position."""
    cells = [[f"A{at[0] + c - PLAYER[0]},{at[1] + r - PLAYER[1]}" for c in range(COLS)] for r in range(ROWS)]
    cells[PLAYER[1]][PLAYER[0] + 1] = "wall"
    return View(cells, [], "open", tuple(at), False)


def test_a_tested_wall_stands_against_the_net(tmp_path):
    m = Map(tmp_path, Wall(), Fake(1.0)); m.see(view_at((0, 0)), 0, frame=Image.new("RGB", (160, 144)))
    assert m.chance((1, 0)) == 1.0  # the net is sure it is walkable
    assert not m.passable("a1", (1, 0), "RIGHT") and (1, 0) not in m._search("a1", start=(0, 0))[1]  # a bump says otherwise


def test_a_low_chance_costs_a_route_but_never_blocks_it(tmp_path):
    v = View([[f"A{c},{r}" for c in range(COLS)] for r in range(ROWS)], [], "open", (0, 0), False)
    bare = Map(tmp_path / "a", Ground()); bare.see(v, 0)
    assert bare.route((2, 0)) is None  # unknown ground, no net: not walkable
    m = Map(tmp_path / "b", Ground(), Fake(0.0)); m.see(v, 0, frame=Image.new("RGB", (160, 144)))
    assert m.route((2, 0)) == ["RIGHT", "RIGHT"]  # a chance of 0 costs the step extra and still lets the route through


def test_untried_cells_come_in_the_order_the_net_likes_them(tmp_path):
    m = Map(tmp_path, Ground(), Fake(lambda col, row: col / 9)); m.see(View([[f"A{c},{r}" for c in range(COLS)] for r in range(ROWS)], [], "open", (0, 0), False), 0, frame=Image.new("RGB", (160, 144)))
    order = m.untried("a1"); likes = [(m.chance((at[0] + (d == "RIGHT") - (d == "LEFT"), at[1] + (d == "DOWN") - (d == "UP"))) or 0) for _, at, d in order]
    assert len(order) == 4 and likes == sorted(likes, reverse=True) and order[0][2] == "RIGHT"  # east is what the net likes best


def test_an_event_outcome_teaches_the_net_nothing(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.eyes = Fake()
    Script(s, [view()] * 3, ["event"]).patch(monkeypatch)
    act._Act(s.env, s).press("UP")
    assert s.eyes.labels == [] and s.eyes.scores == []


def test_the_self_score_skips_a_look_this_run_already_tested(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.eyes = Fake(0.75)  # sensed() already pressed UP on FLOOR three times in this run
    Script(s, [view()] * 4, ["moved"] * 4).patch(monkeypatch)
    act._Act(s.env, s).press("UP")
    assert len(s.eyes.labels) == 1 and s.eyes.scores == []  # the press teaches, but the look was tested already
    s.view.cells[PLAYER[1] - 1][PLAYER[0]] = "never-pressed"
    act._Act(s.env, s).press("UP")
    assert len(s.eyes.labels) == 2 and s.eyes.scores == [(1, "UP", "never-pressed", 0.75, "moved")]


def test_the_net_learns_from_press_outcomes_and_reloads(tmp_path):
    pytest.importorskip("torch")
    eye = Eyes(tmp_path)
    assert eye.chance(Image.new("L", (160, 144)), 4, 4) is None  # nothing trained: no opinion
    for i in range(8): eye.label(Image.fromarray(np.full((144, 160), i * 20, np.uint8)), 4, 4, "moved" if i % 2 else "blocked")
    assert eye.pending() == 8 and eye.relearn() is None  # fewer than EVERY new labels: no retrain yet
    eye.learn(seconds=0.2)
    shot = Image.new("L", (160, 144))
    assert eye.ready() and 0 < eye.chance(shot, 4, 4) < 1
    again = Eyes(tmp_path)
    assert again.ready() and again.chance(shot, 4, 4) == pytest.approx(eye.chance(shot, 4, 4))


def test_the_patch_is_the_cell_and_its_eight_neighbours_edge_padded():
    a = np.arange(144 * 160, dtype=np.uint16).reshape(144, 160) % 251
    assert patch(a, 4, 4).shape == (48, 48) and patch(a, 4, 0)[0, 0] == a[3 * 16, 0] and patch(a, 0, 0)[0, 0] == a[0, 0]
