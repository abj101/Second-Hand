"""Scripted screens for card, act and run tests: a Sensed whose views are written by hand, and an env that steps through a list of views."""
from types import SimpleNamespace

from PIL import Image

from player import act
from player.journal import Journal
from player.letters import Letters
from player.looks import LookTable
from player.map import Map
from player.run import Sensed
from player.senses import COLS, ROWS, View

FLOOR = "floor0"


def letters(extra=""):
    table = Letters()
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ ▶" + extra:
        for _ in range(2): table.vote("c_" + ch, ch, source="game", step=0)
    return table


def glyph_rows(**rows):
    """An 18 x 20 glyph grid, blank except the rows given as {"r14": "text"}; one hash per character."""
    grid = [["c_ "] * 20 for _ in range(18)]
    for key, text in rows.items():
        for c, ch in enumerate(text): grid[int(key[1:])][c] = "c_" + ch
    return grid


def set_kind(looks, look, kind, source="measured", *, step=1):
    """A kind row as an old store holds one; the player writes none any more (no eye names a tile)."""
    return looks._append({"id": f"{look}|{looks.run}|kind:{kind}|{source}", "look": look, "label": f"kind:{kind}", "source": source, "run": looks.run, "step": step})


def view(layout="open", pos=(0, 0), glyphs=None, cells=None):
    return View(cells or [[FLOOR] * COLS for _ in range(ROWS)], glyphs or glyph_rows(), layout, pos, False)


def sensed(tmp_path, v=None, layouts=None, goal="Leave the house."):
    looks = LookTable(tmp_path / "looks.jsonl", "t")
    for d in ("UP", "DOWN", "LEFT", "RIGHT"):
        for _ in range(3): looks.record(FLOOR, d, "moved", place="p", cell=(0, 0), step=0)
    s = Sensed(SimpleNamespace(), SimpleNamespace(), v or view(), Map(tmp_path / "memory", looks), looks, letters(), Journal(tmp_path / "memory" / "journal.jsonl"),
               layouts or {}, [], goal, 1, frame=Image.new("RGB", (160, 144)))
    if s.view.layout == "open":
        s.map.see(s.view, 1)
        a = s.map._here(); a.cells.setdefault((0, -1), s.view.cells[3][4])  # the cell above the start, as if seen from elsewhere: the player's head hides it from the first view
    return s


class Script:
    """An env whose every press moves to the next scripted view; wait_settled and Senses.view are patched to read it."""
    def __init__(self, s, views, outcomes=None):
        self.s, self.views, self.outcomes, self.at, self.pressed = s, views, list(outcomes or []), 0, []
        s.env, s.senses = self, SimpleNamespace(view=lambda frame: self.views[frame])
        s.frame = self.at

    def press(self, key, frames=8, on_frame=None):
        self.pressed.append(key); self.at = min(self.at + 1, len(self.views) - 1)

    def patch(self, monkeypatch):
        monkeypatch.setattr(act, "wait_settled", lambda env: SimpleNamespace(frame=self.at, blank_seen=False))
        monkeypatch.setattr(act, "outcome", lambda b, a, k, blank: self.outcomes.pop(0) if self.outcomes else "event")
        self.s.view, self.s.frame = self.views[0], 0
        return self
