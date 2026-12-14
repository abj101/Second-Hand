"""Milestone scores per run, from truth.jsonl: the first decision each milestone was held, or '-'.

    python scripts/score_run.py RUN [RUN ...]     # RUN: a name under runs/ or a folder path
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARCEL = 0x46  # Oak's Parcel item id
COLS = ["house", "town", "lab", "starter", "battle", "battle_end", "route1", "route1_min_y", "M2", "mart", "parcel", "M3", "decisions", "in_battle", "last"]


def trim(rows):
    """Drop the title screen and intro of a fresh boot, where the RAM map is not meaningful. A run with a party from the start is not trimmed."""
    if rows and rows[0]["party"] > 0: return rows
    start = next((i for i, r in enumerate(rows) if r["map"] in (37, 38)), 0)
    return rows[start:]


def score(rows):
    rows, raw = trim(rows), rows
    first = lambda pred: next((r["step"] for r in rows if pred(r)), "-")
    battle = next((i for i, r in enumerate(rows) if r["battle"] != 0), None)
    battle_end = next((r["step"] for r in rows[battle + 1:] if r["battle"] == 0), "-") if battle is not None else "-"
    route1_y = [r["y"] for r in rows if r["map"] == 12]
    last = raw[-1] if raw else None
    return {
        "house": first(lambda r: r["map"] == 37), "town": first(lambda r: r["map"] == 0), "lab": first(lambda r: r["map"] == 40),
        "starter": first(lambda r: r["party"] > 0), "battle": first(lambda r: r["battle"] != 0), "battle_end": battle_end,
        "route1": first(lambda r: r["map"] == 12), "route1_min_y": min(route1_y) if route1_y else "-",
        "M2": first(lambda r: (r["map"] == 12 and r["y"] <= 12) or r["map"] == 1), "mart": first(lambda r: r["map"] == 42),
        "parcel": (got := first(lambda r: PARCEL in r.get("bag", ()))),
        "M3": first(lambda r: got != "-" and r["step"] > got and r["map"] == 40 and PARCEL not in r.get("bag", ())),  # the parcel handed over in Oak's lab
        "decisions": len(raw), "in_battle": sum(1 for r in raw if r["battle"] != 0),
        "last": f"{last['map']} ({last['x']},{last['y']})" if last else "-",
    }


def main(argv=None):
    runs = []
    for arg in (sys.argv[1:] if argv is None else argv):
        folder = Path(arg) if Path(arg).is_dir() else ROOT / "runs" / arg
        rows = [json.loads(line) for line in (folder / "truth.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        runs.append((folder.name, score(rows)))
    table = [["run", *COLS]] + [[name, *(str(s[c]) for c in COLS)] for name, s in runs]
    widths = [max(len(row[i]) for row in table) for i in range(len(COLS) + 1)]
    for row in table: print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())


if __name__ == "__main__": raise SystemExit(main())
