"""Milestone scores per run, from truth.jsonl: the first decision each milestone was held, or '-'. Then what the decisions went to, from the run's own logs.

    python scripts/score_run.py RUN [RUN ...]     # RUN: a name under runs/ or a folder path
"""
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARCEL = 0x46  # Oak's Parcel item id
FOREST, PEWTER = 51, 2  # map ids: Viridian Forest, Pewter City
COLS = ["house", "town", "lab", "starter", "battle", "battle_end", "route1", "route1_min_y", "M2", "mart", "parcel", "M3",
        "forest", "pewter", "badges", "decisions", "in_battle", "whiteouts", "last_new_map", "last"]
BEHAVE = ["longest_repeat", "goal_set", "place_name", "reminders_open", "decide_tokens", "model_s"]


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
    seen = {}
    for r in rows: seen.setdefault(r["map"], r["step"])
    return {
        "house": first(lambda r: r["map"] == 37), "town": first(lambda r: r["map"] == 0), "lab": first(lambda r: r["map"] == 40),
        "starter": first(lambda r: r["party"] > 0), "battle": first(lambda r: r["battle"] != 0), "battle_end": battle_end,
        "route1": first(lambda r: r["map"] == 12), "route1_min_y": min(route1_y) if route1_y else "-",
        "M2": first(lambda r: (r["map"] == 12 and r["y"] <= 12) or r["map"] == 1), "mart": first(lambda r: r["map"] == 42),
        "parcel": (got := first(lambda r: PARCEL in r.get("bag", ()))),
        "M3": first(lambda r: got != "-" and r["step"] > got and r["map"] == 40 and PARCEL not in r.get("bag", ())),  # the parcel handed over in Oak's lab
        "forest": first(lambda r: r["map"] == FOREST), "pewter": first(lambda r: r["map"] == PEWTER),
        "badges": max((r.get("badges", 0) for r in raw), default=0),
        "decisions": len(raw), "in_battle": sum(1 for r in raw if r["battle"] != 0),
        # a battle that ends on another map at full health: the party fainted and the game sent the player to be healed
        "whiteouts": sum(1 for a, b in zip(raw, raw[1:]) if a["battle"] and not b["battle"] and a["map"] != b["map"] and b.get("max_hp") and b.get("hp") == b["max_hp"]),
        "last_new_map": max(seen.values()) if seen else "-",  # the first visit to the newest map: a late number means it kept finding new ground
        "last": f"{last['map']} ({last['x']},{last['y']})" if last else "-",
    }


def _rows(path): return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []


def behave(folder):
    """What the decisions went to, from the run's own logs (trace, calls, intents); '-' where a log is missing."""
    trace, calls = _rows(folder / "trace.jsonl"), _rows(folder / "calls.jsonl")
    best = (0, "-")
    run = 0
    for i, t in enumerate(trace):
        run = run + 1 if i and t["choice"]["text"] == trace[i - 1]["choice"]["text"] else 1
        if run > best[0]: best = (run, trace[i - run + 1]["step"])
    decide = [c for c in calls if c.get("role") == "decide"]
    replies = []
    for c in decide:
        try: r = json.loads(c["response"]) if isinstance(c.get("response"), str) else c.get("response")
        except ValueError: r = None
        replies.append(r if isinstance(r, dict) else {})
    intents = folder / "memory" / "intents.json"
    still = json.loads(intents.read_text(encoding="utf-8")).get("open", []) if intents.exists() else None
    tokens = [c["prompt_tokens"] for c in decide if c.get("prompt_tokens")]
    return {
        "longest_repeat": f"{best[0]}x@{best[1]}" if trace else "-",  # the same choice text in a row, and the decision it started
        "goal_set": sum(1 for r in replies if r.get("goal")) if decide else "-",
        "place_name": sum(1 for r in replies if r.get("place_name")) if decide else "-",
        "reminders_open": "-" if still is None else f"{len(still)} (shown {max((i.get('shown', 0) for i in still), default=0)})",
        "decide_tokens": int(statistics.median(tokens)) if tokens else "-",
        "model_s": round(sum(c.get("ms") or 0 for c in calls) / 1000) if calls else "-",
    }


def _table(cols, runs):
    table = [["run", *cols]] + [[name, *(str(s[c]) for c in cols)] for name, s in runs]
    widths = [max(len(row[i]) for row in table) for i in range(len(cols) + 1)]
    for row in table: print("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())


def main(argv=None):
    folders = [Path(a) if Path(a).is_dir() else ROOT / "runs" / a for a in (sys.argv[1:] if argv is None else argv)]
    _table(COLS, [(f.name, score(_rows(f / "truth.jsonl"))) for f in folders])
    print()
    _table(BEHAVE, [(f.name, behave(f)) for f in folders])


if __name__ == "__main__": raise SystemExit(main())
