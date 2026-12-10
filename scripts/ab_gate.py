"""A/B gate: the FREE arm against the OLD arm, scored by scripts/score_runs.py.

  python scripts/ab_gate.py --old runs/ab_old_1 runs/ab_old_2 --free runs/m4_free_1 runs/m4_free_2
  python scripts/ab_gate.py --run 3 --decisions 30 --state runs/m4_free30/checkpoint/000025 [--prefix gate] [--model deepseek-flash]

--run launches N runs per arm sequentially (gate_old_i, gate_free_i), then scores and gates them. Not run live by the tests.
"""
import argparse
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.score_runs import markdown_table, score  # noqa: E402


def gate(old_rows, free_rows):
    """(passed, checks) with checks = [(name, ok, detail)] for the R0 gate."""
    if not old_rows or not free_rows:
        return False, [("runs present", False, f"old={len(old_rows)} free={len(free_rows)}")]
    oak_old = sum(r["oak"] for r in old_rows)
    oak_free = sum(r["oak"] for r in free_rows)
    inv_old = sum(r["invalid"] for r in old_rows)
    inv_free = sum(r["invalid"] for r in free_rows)
    bad_pp = [r["run"] for r in free_rows if r["pingpongs"] * 10 > r["decisions"]]
    skip = statistics.median(r["skipped_share"] for r in free_rows)
    closed = statistics.median(r["plan_closed"] for r in free_rows)
    checks = [
        ("oak", oak_free >= oak_old, f"FREE {oak_free} vs OLD {oak_old} runs reached Oak"),
        ("invalid", inv_free <= inv_old, f"FREE {inv_free} vs OLD {inv_old} invalid replies"),
        ("pingpong", not bad_pp, f"over 1 per 10 decisions: {', '.join(bad_pp) or 'none'}"),
        ("skipped", skip < 0.20, f"FREE median skipped share {skip:.2f} (limit 0.20)"),
        ("plan_closed", closed >= 1, f"FREE median plan steps closed {closed}"),
    ]
    return all(ok for _, ok, _ in checks), checks


def run_arm(arm, i, args):
    name = f"{args.prefix}_{arm}_{i}"
    cmd = ["docker", "compose", "run", "--rm", "agent", "python", "scripts/run_agent.py", "--state", args.state,
           "--run", name, "--decisions", str(args.decisions), "--model", args.model, "--see", "--game", "Pokémon Red"]
    if arm == "free":
        cmd.append("--free")
    print(" ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=False)
    return ROOT / "runs" / name


def main(argv=None):
    ap = argparse.ArgumentParser(description="Score OLD and FREE run folders and print the R0 gate.")
    ap.add_argument("--old", nargs="+", type=Path, default=[])
    ap.add_argument("--free", nargs="+", type=Path, default=[])
    ap.add_argument("--run", type=int, help="launch N runs per arm first (needs --decisions and --state)")
    ap.add_argument("--decisions", type=int)
    ap.add_argument("--state")
    ap.add_argument("--prefix", default="gate")
    ap.add_argument("--model", default="deepseek-flash")
    args = ap.parse_args(argv)
    if args.run:
        if not (args.decisions and args.state):
            ap.error("--run needs --decisions and --state")
        old_dirs, free_dirs = [], []
        for i in range(1, args.run + 1):
            old_dirs.append(run_arm("old", i, args))
            free_dirs.append(run_arm("free", i, args))
    else:
        old_dirs, free_dirs = args.old, args.free
    if not old_dirs or not free_dirs:
        ap.error("need runs for both arms (--old/--free or --run)")
    old_rows = [score(p) for p in old_dirs]
    free_rows = [score(p) for p in free_dirs]
    print(markdown_table([("OLD", r) for r in old_rows] + [("FREE", r) for r in free_rows]))
    passed, checks = gate(old_rows, free_rows)
    for name, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    print("GATE PASS" if passed else "GATE FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
