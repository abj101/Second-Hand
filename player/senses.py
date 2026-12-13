import hashlib
import json
import sys
from collections import Counter
from dataclasses import dataclass

import numpy as np

from agent.track import Odometer
from bench.executor import DELTA, classify

CELL, GLYPH, COLS, ROWS, PLAYER = 16, 8, 10, 9, (4, 4)


def look(tile):
    return hashlib.blake2b(tile.convert("L").tobytes(), digest_size=8).hexdigest()


def _grid(frame, size, cols, rows):
    return [[look(frame.crop((c * size, r * size, (c + 1) * size, (r + 1) * size))) for c in range(cols)] for r in range(rows)]


def cells(frame):
    return _grid(frame, CELL, COLS, ROWS)


def glyphs(frame):
    return _grid(frame, GLYPH, COLS * CELL // GLYPH, ROWS * CELL // GLYPH)


def outcome(before, after, direction, blank_seen, tile_px=16):
    """moved | blocked | event | cut of one press (bench.executor.classify). Moving water or flowers change too much of a walking screen for it to see the scroll, so it says event (or, over plain ground, blocked): there the
    cells that kept their picture decide, whether more of them lie where they were or one cell along. (In two areas with much water 23 to 31 of 70 presses read as events.)"""
    out = classify(before, after, direction, blank_seen, tile_px)
    if out not in ("event", "blocked") or np.array_equal(np.asarray(before), np.asarray(after)) or not layout(before) == layout(after) == "open": return out
    a, b, (dx, dy) = cells(before), cells(after), DELTA[direction]
    both = [(c, r) for r in range(ROWS) for c in range(COLS) if 0 <= r + dy < ROWS and 0 <= c + dx < COLS and (c, r) != PLAYER]  # the cells either answer can be read from
    same = lambda x, y: sum(a[r + y][c + x] == b[r][c] for c, r in both)
    still, went = same(0, 0), same(dx, dy)
    return "moved" if went > still else "blocked" if still > went else out


EDGE, SIDE = 6, 2  # a box edge: a run of >= 6 identical glyphs between two sides of >= 2 identical glyphs
PAPER = .2  # a box's inside is blank paper: 0.41 to 1.0 of its glyphs are uniform in 740 boxed frames; the Viridian Mart roof (ruled, so it passes the stripe test) has 0.0


def layout(frame):
    """Key of the box rectangles on screen (glyph coordinates), so the same dialogue box with other words gives the same key; 'open' if none."""
    g, t = glyphs(frame), np.asarray(frame.convert("L")).reshape(18, 8, 20, 8).swapaxes(1, 2)  # t[row][col] is one 8 x 8 glyph
    rows, cols = (t.min(3) == t.max(3)).all(2), (t.min(2) == t.max(2)).all(2)  # every pixel row / column constant: a ruled line, not texture
    uniform = (t.min((2, 3)) == t.max((2, 3)))
    edge, side = rows & ~uniform, cols & ~uniform  # blank paper and black are neither; fences and grass fail the stripe test, roofs can pass it (PAPER decides)

    def down(r, c):
        n = 0
        while r + 1 + n < 18 and side[r + 1 + n][c] and g[r + 1 + n][c] == g[r + 1][c]: n += 1
        return n
    boxes = set()
    for r in range(18):
        c = 1
        while c < 19:
            e = c
            while e + 1 < 20 and g[r][e + 1] == g[r][c]: e += 1
            if edge[r][c] and e - c + 1 >= EDGE and e < 19:
                depth = min(down(r, c - 1), down(r, e + 1))
                if depth >= SIDE and g[r + 1][c - 1] != g[r][c] and uniform[r + 1:r + depth + 1, c:e + 1].mean() >= PAPER: boxes.add((c - 1, r, e + 1, r + depth))
            c = e + 1
    return hashlib.blake2b(repr(sorted(boxes)).encode(), digest_size=4).hexdigest() if boxes else "open"


@dataclass
class View:
    cells: list; glyphs: list; layout: str
    pos: tuple; area_cut: bool  # area_cut: a blank screen was crossed since the last view
    walked: bool = False  # the screen scrolled before that blank: the world was walked into it (a door, or a scripted walk), not a menu opening a picture


class Senses:
    """Position from scrolling only: the odometer's moves, summed in cells; a blank screen starts a new area at (0, 0)."""
    def __init__(self, tile_px=16):
        self.tile_px, self.odometer, self.px = tile_px, Odometer(tile_px), [0, 0]

    def listen(self, frame, seq): self.odometer(frame, seq)

    def view(self, frame):
        cut = walked = scrolled = False
        for part in self.odometer.take():
            scrolled |= bool(part["moves"])  # a fade's half-lit frames close a "jump" part first: the walk can sit in an earlier part than the blank
            if part["cut"] == "blank": cut, walked, scrolled, self.px = True, scrolled, False, [0, 0]; continue  # moves before the black screen belong to the old area
            for move in part["moves"]: self.px[0] += move[1]; self.px[1] += move[2]
        pos = tuple(-round(v / self.tile_px) for v in self.px)  # the picture scrolls against the walk
        return View(cells(frame), glyphs(frame), layout(frame), pos, cut, cut and walked)


# ---- scoring against RAM (python -m player.senses score [--corpus | RUN ...]) ----
DIRS = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}


def ram_kind(ram): return "battle" if ram["battle"] else "dialogue" if ram["text_box"] else "world"


def ram_outcome(press):
    """(label, step): the press outcome RAM implies; label adds 'jump' (two cells) and 'turn' (same cell, sprite changed) to the four."""
    a, b, d = press.ram_before, press.ram_after, DIRS[press.key]
    step = (b["x"] - a["x"], b["y"] - a["y"])
    if a["map"] != b["map"]: return ("cut" if press.blank_seen else "moved"), step
    if step == d: return "moved", step
    if step == (2 * d[0], 2 * d[1]): return "jump", step
    if (b["text_box"] and not a["text_box"]) or (b["battle"] and not a["battle"]): return "event", step
    return ("blocked" if np.array_equal(np.asarray(press.before), np.asarray(press.after)) else "turn"), step


ROWS_OF = ("all", "faithful", "diverged", "outdoor")  # outdoor: RAM map 0 (Pallet Town) or 12 (Route 1) before the press
OUTDOOR_MAPS = (0, 12)


def score_run(run, corpus):
    """Every direction press, scored against the RAM of its own emulation. A fresh Senses per press: nothing carries between presses or checkpoint loads."""
    rows, out, counts = {r: Counter() for r in ROWS_OF}, Counter(), Counter()
    for press in corpus.presses(run):
        if press.key not in DIRS: continue
        label, step = ram_outcome(press)
        got = outcome(press.before, press.after, press.key, press.blank_seen)
        out[(label, got)] += 1
        a, b = press.ram_before, press.ram_after
        names = ("all", press.window) + (("outdoor",) if a["map"] in OUTDOOR_MAPS else ())
        if label != "jump":  # ledge jumps have no four-way label; they are reported in the confusion rows only
            for name in names: rows[name]["outcome_n"] += 1; rows[name]["outcome_ok"] += got == ("blocked" if label == "turn" else label)
        if a["map"] != b["map"]: counts["map_join" if label == "moved" else "map_cut"] += 1  # no scroll to compare across a map change
        elif ram_kind(a) == ram_kind(b) == "world":
            senses = Senses(); senses.listen(press.before, 0)
            for seq, frame in enumerate(press.frames, 1): senses.listen(frame, seq)
            view = senses.view(press.after)
            for name in names: rows[name]["position_n"] += 1; rows[name]["position_ok"] += view.pos == step
            if view.pos != step: counts["position_miss_" + label] += 1
    return {"rows": {r: dict(c) for r, c in rows.items()}, "map_joins": counts["map_join"], "map_cuts": counts["map_cut"],
            "misses": {k: v for k, v in counts.items() if k.startswith("position_miss")},
            "confusion": {f"{r}>{g}": v for (r, g), v in sorted(out.items())}, "divergence": corpus.divergence(run)}


def score_layout(run, corpus):
    keys = {"world": Counter(), "dialogue": Counter(), "battle": Counter()}
    for _, frame, truth in corpus.steps(run): keys[ram_kind(truth)][layout(frame)] += 1
    return keys


def _score(run):
    from player import corpus
    return run, score_run(run, corpus), score_layout(run, corpus)


def _ratio(a, b): return round(a / b, 4) if b else None


def _agree(c):
    return {**{k: c.get(k, 0) for k in ("position_n", "position_ok", "outcome_n", "outcome_ok")},
            "position_agreement": _ratio(c.get("position_ok", 0), c.get("position_n", 0)), "outcome_agreement": _ratio(c.get("outcome_ok", 0), c.get("outcome_n", 0))}


def main(argv):
    from concurrent.futures import ProcessPoolExecutor
    from pathlib import Path
    from player import corpus
    if argv[:1] != ["score"]: sys.exit("usage: python -m player.senses score [--corpus | RUN ...]")
    runs = list(corpus.CORPUS) if "--corpus" in argv else [a for a in argv[1:] if not a.startswith("-")]
    with ProcessPoolExecutor() as pool: done = list(pool.map(_score, runs))
    per_run, rows, total, layouts = {}, {r: Counter() for r in ROWS_OF}, Counter(), {k: Counter() for k in ("world", "dialogue", "battle")}
    for run, result, keys in done:
        per_run[run] = {**result, "rows": {r: _agree(c) for r, c in result["rows"].items()}}
        for r, c in result["rows"].items(): rows[r].update(c)
        for k in ("map_joins", "map_cuts"): total[k] += result[k]
        for k in ("windows", "dropped", "steps_kept"): total[k] += result["divergence"][k]
        for kind, c in keys.items(): layouts[kind].update(c)
    table = {kind: {"frames": sum(c.values()), "distinct_keys": len(c), "top_share": _ratio(max(c.values(), default=0), sum(c.values()))} for kind, c in layouts.items()}
    confusion = Counter()
    for result in per_run.values(): confusion.update(result["confusion"])
    summary = {"rows": {r: _agree(c) for r, c in rows.items()}, "diverged_share": _ratio(total["dropped"], total["windows"]),  # information, not gated (D5)
               **{k: total[k] for k in ("map_joins", "map_cuts", "windows", "dropped", "steps_kept")}}
    gate = [summary["rows"][r][k] for r in ("all", "outdoor") for k in ("position_agreement", "outcome_agreement")]
    summary["pass"] = all(v is not None and v >= .99 for v in gate)
    out = Path(".tmp/v2/s1"); out.mkdir(parents=True, exist_ok=True)
    result = {"corpus": summary, "confusion": dict(sorted(confusion.items())), "layout": table, "runs": per_run}
    (out / "senses.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps({"corpus": summary, "layout": table}, indent=1))


if __name__ == "__main__": main(sys.argv[1:])
