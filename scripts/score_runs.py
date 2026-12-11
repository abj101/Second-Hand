"""Score run folders into one markdown row per run (the R0 regression columns).

  python scripts/score_runs.py runs/m4_free30 runs/m4_free_1

Reads trace.jsonl (one decision per row), truth.jsonl (RAM per decision), calls.jsonl and memory/plan.json.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.truth_pokered import MAP_NAMES  # noqa: E402

OAK_PICTURE = 3  # pokered SPRITE_OAK: Oak on screen, in his lab or on the escort
COLUMNS = ["arm", "run", "decisions", "maps", "oak", "party_at", "invalid", "skipped", "pingpongs", "repeated", "plan_closed", "reflects/dec", "tok/decide"]


def _rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def _pingpongs(areas):
    """A->B->A->B area changes (A != B) whose four entries fall within 6 consecutive decisions, non-overlapping."""
    entries = [(i, area) for i, area in enumerate(areas) if i == 0 or area != areas[i - 1]]
    count, j = 0, 0
    while j + 3 < len(entries):
        (i0, a), (_, b), (_, c), (i3, d) = entries[j:j + 4]
        if a != b and a == c and b == d and i3 - i0 <= 5:
            count += 1
            j += 4
        else:
            j += 1
    return count


def score(run_dir):
    run_dir = Path(run_dir)
    trace = _rows(run_dir / "trace.jsonl")
    truth = sorted(_rows(run_dir / "truth.jsonl"), key=lambda t: t["step"])
    calls = _rows(run_dir / "calls.jsonl")
    plan_path = run_dir / "memory" / "plan.json"
    steps = json.loads(plan_path.read_text(encoding="utf-8")).get("steps", []) if plan_path.exists() else []
    n = len(trace)

    maps = []
    for t in truth:
        name = MAP_NAMES.get(t["map"], str(t["map"]))
        if not maps or maps[-1] != name:
            maps.append(name)
    oak = any(sp.get("picture") == OAK_PICTURE for t in truth for sp in t.get("sprites") or [])  # met Oak, not just walked into his lab
    party_at = next((t["step"] for t in truth if t["party"]), None)

    # free path: an action row with wake "skipped"; old path rows carry no actions, so their share is 0
    lists = [[(a["do"], a.get("args")) for a in t["actions"]] if t.get("actions") else None for t in trace]
    skipped = sum(any(a.get("wake") == "skipped" for a in t.get("actions") or []) for t in trace)
    decides = [c for c in calls if c["role"] == "decide"]
    tokens = [c.get("prompt_tokens") or 0 for c in decides]

    return {
        "run": run_dir.name,
        "decisions": n,
        "maps": maps,
        "oak": oak,
        "party_at": party_at,
        "invalid": sum(t["choice"]["verb"] == "none" for t in trace),
        "skipped_share": skipped / n if n else 0.0,
        "pingpongs": _pingpongs([t["map"] for t in truth]),
        "repeated": sum(1 for prev, cur in zip(lists, lists[1:]) if cur and cur == prev),
        "plan_closed": max(sum(s.get("status") == "done" for s in steps), len({m for c in decides for m in re.findall(r"Done: (g\d+ \([^)]*\))", c.get("user") or "")})),  # reflect rewrites the plan without its done steps: the closures announced on the states count too
        "reflects_per_decision": sum(c["role"] == "reflect" for c in calls) / n if n else 0.0,
        "tokens_per_decide": sum(tokens) / len(tokens) if tokens else None,
    }


def markdown_table(pairs):
    """pairs: [(arm, score_row)] -> markdown table, one row per run."""
    lines = ["| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
    for arm, r in pairs:
        cells = [arm, r["run"], r["decisions"], " > ".join(r["maps"]) or "-", "yes" if r["oak"] else "no",
                 "-" if r["party_at"] is None else r["party_at"], r["invalid"], f"{r['skipped_share']:.2f}",
                 r["pingpongs"], r["repeated"], r["plan_closed"], f"{r['reflects_per_decision']:.2f}",
                 "-" if r["tokens_per_decide"] is None else round(r["tokens_per_decide"])]
        lines.append("| " + " | ".join(str(c) for c in cells) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(markdown_table([("", score(p)) for p in sys.argv[1:]]))
