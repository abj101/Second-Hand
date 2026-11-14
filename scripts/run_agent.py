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


SOFTLOCK = 10  # decisions in a row with a map loaded, no text box, no battle and no player sprite (slot 0) in RAM: the known lab softlock; the run is stopped
_missing = {}  # folder -> decisions in a row the player sprite was missing


def lost_player(truth, count):
    """The new count of decisions in a row the player sprite was missing, given one truth row."""
    return count + 1 if truth.get("map_h", 0) > 0 and not truth.get("text_box") and not truth.get("battle") and not any(s["slot"] == 0 for s in truth.get("sprites", [])) else 0


def on_decision(env, folder, n, row):
    truth = read(env)
    with (folder / "truth.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": n, **truth}) + "\n")
    _missing[folder] = lost_player(truth, _missing.get(folder, 0))
    if _missing[folder] >= SOFTLOCK:  # evaluator only (player/ never sees RAM): saves about 100 dead decisions per hit
        (folder / "softlock.json").write_text(json.dumps({"softlock": n, "since": n - SOFTLOCK + 1}), encoding="utf-8"); print(f"softlock at decision {n}", flush=True)
        return True
    if n % 5 == 0:
        (folder / "checkpoint" / f"{n:06d}").mkdir(parents=True, exist_ok=True)
        env.save(str(folder / "checkpoint" / f"{n:06d}" / "pyboy.state"))


def main(argv=None): return run.main(argv, on_decision=on_decision)


if __name__ == "__main__": raise SystemExit(main())
