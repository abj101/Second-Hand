"""player.run with the evaluator's extras: RAM truth per decision (truth.jsonl) and a savestate every 5 decisions (checkpoint/NNNNNN/pyboy.state).

  python scripts/run_agent.py --boot --run NAME --decisions 100 [--live]     (same arguments as python -m player.run)
RAM is read here, never by player/, so the agent cannot see it.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from player import run  # noqa: E402
from scripts.truth_pokered import read  # noqa: E402


def on_decision(env, folder, n, row):
    with (folder / "truth.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": n, **read(env)}) + "\n")
    if n % 5 == 0:
        (folder / "checkpoint" / f"{n:06d}").mkdir(parents=True, exist_ok=True)
        env.save(str(folder / "checkpoint" / f"{n:06d}" / "pyboy.state"))


def main(argv=None): return run.main(argv, on_decision=on_decision)


if __name__ == "__main__": raise SystemExit(main())
