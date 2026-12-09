"""The frozen eyes test set: 60 world states with RAM truth, 5400 screen cells (.tmp/eyes, git-ignored).
Sampling only: no model calls. Fit run m1_r39_boot; held out m1_r35_heading and m1_r38_boot. States are copied out of the
read-only runs/ before loading, and the image comes from the loaded state, so image and truth are the same moment.
  python scripts/eyes_set.py  ->  .tmp/eyes/set.jsonl, frames/*.png, check_*.png, counts.json
"""
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image, ImageDraw  # noqa: E402

from agent.env_pyboy import PyBoyEnv, find_rom  # noqa: E402
from player import corpus  # noqa: E402
from player.senses import CELL, COLS, PLAYER, ROWS, look  # noqa: E402
from scripts.truth_pokered import read, world  # noqa: E402

OUT = Path(".tmp/eyes")
RUNS = corpus.RUNS
FIT, HELD = "m1_r39_boot", ("m1_r35_heading", "m1_r38_boot")
PER_RUN = 20
SPRITE_DY = 4  # a sprite's y is drawn this many pixels above its cell


def warp_cell(wx, wy, px, py):
    """Screen cell (col, row) of the map warp at (wx, wy) while the player stands at map (px, py) on screen cell PLAYER."""
    return wx - px + PLAYER[0], wy - py + PLAYER[1]


def sprite_cell(x, y):
    """Screen cell (col, row) of a sprite at screen pixel (x, y)."""
    return x // CELL, (y + SPRITE_DY) // CELL


def spread(items, k):
    """`k` of `items`, evenly spaced and in order."""
    if k >= len(items): return list(items)
    if k == 1: return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (k - 1))] for i in range(k)]


def quotas(counts, n):
    """`n` picks split over the maps by how many usable states each has, at least one per map."""
    out = {m: max(1, int(c * n / sum(counts.values()))) for m, c in counts.items()}
    while sum(out.values()) < min(n, sum(counts.values())):
        out[max((m for m in counts if out[m] < counts[m]), key=lambda m: (counts[m] / (out[m] + 1), counts[m]))] += 1
    while sum(out.values()) > n:
        out[max((m for m in counts if out[m] > 1), key=lambda m: out[m] / counts[m])] -= 1
    return out


def sample(run, step):
    """(frame, passable, warps, ram) of one saved state, or None for a frame that is not the world."""
    state = OUT / "states" / f"{run}_{step:06d}.state"
    state.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(RUNS / run / "checkpoint" / f"{step:06d}" / "pyboy.state", state)
    env = PyBoyEnv(find_rom(), state=str(state))
    try:
        ram, seen = read(env), world(env)
        if ram["text_box"] or ram["battle"] or not any(s["slot"] == 0 for s in ram["sprites"]): return None  # the second pair: title and boot screens pass the RAM filter but show no player
        return step, env.screenshot(), seen["passable"], seen["warps"], ram
    finally: env.close()


def rows_of(run, step, frame, passable, warps, ram):
    """One row per screen cell of one world frame."""
    sprites = {sprite_cell(s["x"], s["y"]) for s in ram["sprites"]}
    doors = {warp_cell(w["x"], w["y"], ram["x"], ram["y"]) for w in warps}
    out = []
    for r in range(ROWS):
        for c in range(COLS):
            tile = frame.crop((c * CELL, r * CELL, (c + 1) * CELL, (r + 1) * CELL))
            out.append({"run": run, "state": step, "row": r, "col": c, "look": look(tile), "walkable": bool(passable[r][c]),
                        "sprite": (c, r) in sprites, "door": (c, r) in doors})
    return out


def check(path, frame, passable, warps, ram):
    """The frame with walkable cells tinted green, warp cells boxed red, sprites blue and the player cell yellow (4x)."""
    img = frame.convert("RGBA")
    tint = Image.new("RGBA", img.size, (0, 0, 0, 0)); pen = ImageDraw.Draw(tint)
    for r in range(ROWS):
        for c in range(COLS):
            if passable[r][c]: pen.rectangle([c * CELL, r * CELL, c * CELL + CELL - 1, r * CELL + CELL - 1], fill=(0, 255, 0, 90))
    img.alpha_composite(tint); pen = ImageDraw.Draw(img)
    for w in warps:
        c, r = warp_cell(w["x"], w["y"], ram["x"], ram["y"])
        pen.rectangle([c * CELL, r * CELL, c * CELL + CELL - 1, r * CELL + CELL - 1], outline=(255, 0, 0, 255), width=2)
    for s in ram["sprites"]:
        c, r = sprite_cell(s["x"], s["y"])
        pen.rectangle([c * CELL, r * CELL, c * CELL + CELL - 1, r * CELL + CELL - 1], outline=(0, 0, 255, 255), width=2)
    pen.rectangle([PLAYER[0] * CELL, PLAYER[1] * CELL, PLAYER[0] * CELL + CELL - 1, PLAYER[1] * CELL + CELL - 1], outline=(255, 255, 0, 255), width=2)
    img.convert("RGB").resize((img.width * 4, img.height * 4), Image.NEAREST).save(OUT / path)


def main():
    (OUT / "frames").mkdir(parents=True, exist_ok=True)
    rows, show = [], []
    for run in (FIT,) + HELD:
        steps = sorted(int(p.name) for p in (RUNS / run / "checkpoint").iterdir() if p.name.isdigit())
        usable = [got for got in map(lambda s: sample(run, s), steps) if got]
        by_map = {}
        for got in usable: by_map.setdefault(got[4]["map"], []).append(got)
        print(f"{run}: {len(steps)} states, {len(usable)} world frames, maps {dict(Counter(g[4]['map'] for g in usable))}", flush=True)
        picked = [got for m in by_map for got in spread(by_map[m], quotas({k: len(v) for k, v in by_map.items()}, PER_RUN)[m])]
        for step, frame, passable, warps, ram in picked:
            frame.save(OUT / "frames" / f"{run}_{step:06d}.png")
            rows += rows_of(run, step, frame, passable, warps, ram)
            show.append((run, step, frame, passable, warps, ram))
    fit_looks = {r["look"] for r in rows if r["run"] == FIT}
    for r in rows: r["seen_in_fit"] = r["look"] in fit_looks
    rows.sort(key=lambda r: (r["run"], r["state"], r["row"], r["col"]))
    (OUT / "set.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    for run, step, frame, passable, warps, ram in [show[len(show) // 6], show[len(show) // 2], show[-len(show) // 6]]:
        check(f"check_{run}_{step:06d}.png", frame, passable, warps, ram)
    held = [r for r in rows if r["run"] in HELD]
    counts = {"frames": len(show), "cells": len(rows), "distinct_looks": len({r["look"] for r in rows}),
              "fit_cells": sum(r["run"] == FIT for r in rows), "fit_distinct_looks": len(fit_looks),
              "heldout_cells": len(held), "heldout_distinct_looks": len({r["look"] for r in held}),
              "heldout_unseen_cells": sum(not r["seen_in_fit"] for r in held),
              "heldout_unseen_looks": len({r["look"] for r in held if not r["seen_in_fit"]}),
              "walkable_cells": sum(r["walkable"] for r in rows), "sprite_cells": sum(r["sprite"] for r in rows),
              "door_cells": sum(r["door"] for r in rows)}
    (OUT / "counts.json").write_text(json.dumps(counts, indent=1), encoding="utf-8")
    print(json.dumps(counts, indent=1))


if __name__ == "__main__": main()
