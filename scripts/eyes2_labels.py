"""Own-outcome labels: what the harness's own presses taught it. No RAM, no model, no new presses.
  python scripts/eyes2_labels.py [RUN ...]  ->  .tmp/eyes2/labels.jsonl, frames/*.png, meta.json
Each press is replayed from its checkpoint by player.corpus.presses; the outcome is bench.executor.classify on the frames
either side (blank_seen from the in-between frames, as player/act.py does); the labelled cell is the cell in front of the
player (4 + dx, 4 + dy) in the before frame. `frames/` holds every world before frame, saved for the look spread.
"""
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.observer import _blank  # noqa: E402
from bench.executor import BLOCKED, CUT, DELTA, EVENT, MOVED, classify  # noqa: E402
from player import corpus  # noqa: E402
from player.senses import CELL, PLAYER, layout, look  # noqa: E402

OUT = Path(".tmp/eyes2")
FITS = ("m1_r39_boot", "m1_r14_boot", "m1_r16_boot", "m1_r13_boot", "m1_r15_boot",
        "m1_r28b_route", "m1_r34_route", "m1_r29_memory")
LABEL = {MOVED: (True, False), BLOCKED: (False, False), CUT: (True, True)}  # outcome -> (walkable, door)


def front(key):
    """The screen cell (col, row) in front of the player for a direction press."""
    dx, dy = DELTA[key]
    return PLAYER[0] + dx, PLAYER[1] + dy


def label(outcome):
    """(walkable, door) a press outcome implies; None for an outcome that teaches nothing (event)."""
    return LABEL.get(outcome)


def rows_of(press, path):
    """The label row of one replay press, or None when it teaches nothing: not a direction, a text/menu screen, an event."""
    if press.key not in DELTA or layout(press.before) != "open": return None
    outcome = classify(press.before, press.after, press.key, any(_blank(f) for f in press.frames))
    got = label(outcome)
    if got is None: return None
    col, row = front(press.key)
    tile = press.before.crop((col * CELL, row * CELL, (col + 1) * CELL, (row + 1) * CELL))
    return {"run": press.run, "step": press.step, "dir": press.key, "outcome": outcome, "look": look(tile),
            "frame": path, "walkable": got[0], "door": got[1], "map": press.ram_before.get("map")}


def main(argv):
    """Labels written as they are made, so an interrupted replay keeps the runs it finished."""
    frames = OUT / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    rows, stats, maps = [], Counter(), set()
    with (OUT / "labels.jsonl").open("w", encoding="utf-8") as sink:
        for run in argv or FITS:
            started, n = time.perf_counter(), 0
            for press in corpus.presses(run):
                stats["presses"] += 1
                if press.window == "diverged": stats["diverged"] += 1; continue
                if layout(press.before) != "open": stats["not_world"] += 1; continue
                n += 1
                path = f"frames/{run}_{press.step:06d}_{n:03d}.png"
                press.before.save(OUT / path)
                row = rows_of(press, path)
                if row is None: stats["event" if press.key in DELTA else "not_direction"] += 1; continue
                rows.append(row); maps.add(row["map"])
                sink.write(json.dumps(row) + "\n"); sink.flush()
            print(f"{run}: {n} world frames, {time.perf_counter() - started:.0f}s", flush=True)
            meta(rows, stats, maps, list(argv or FITS))
    print(json.dumps(meta(rows, stats, maps, list(argv or FITS)), indent=1))


def meta(rows, stats, maps, runs):
    out = {"runs": runs, "presses": stats["presses"], "diverged": stats["diverged"],
           "not_world": stats["not_world"], "events": stats["event"], "not_direction": stats["not_direction"],
           "labels": len(rows), "by_outcome": dict(Counter(r["outcome"] for r in rows)),
           "walkable": sum(r["walkable"] for r in rows), "door": sum(r["door"] for r in rows),
           "distinct_looks": len({r["look"] for r in rows}), "maps": sorted(m for m in maps if m is not None),
           "blocked_looks": len({r["look"] for r in rows if r["outcome"] != MOVED})}
    (OUT / "meta.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


if __name__ == "__main__": main(sys.argv[1:])
