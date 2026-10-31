"""Scenario bench: run arms on saved game states, score each episode from RAM (evaluator only), write results.

  python -m bench.run --arms a4 a3 --reps 2 --max-calls 400 --tag b1
  python -m bench.run --arms a0 --scenarios s6_route1_to_city --tag b1     (the current harness, resumed per scenario)
Cloud requests count against the shared runs/e3_budget.json ledger and stop at --max-calls.
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.brief import load_brief                      # noqa: E402
from agent.model import Ollama                          # noqa: E402
from bench.executor import OPPOSITE, emulator_step, walk  # noqa: E402
from bench.scenarios import BY_ID, SCENARIOS, succeeded  # noqa: E402
from bench.vision import ARMS, Ledger, decide           # noqa: E402

GAME = "Pokémon Red (Game Boy)"
OUT = ROOT / "runs" / "m1_bench"   # "m1" puts bench requests in the ledger's m1 bucket


class Budget:
    """Counts cloud requests for the whole bench and books each one in the shared ledger before it is sent."""
    def __init__(self, cap: int): self.cap, self.used = cap, 0
    def guard(self, model: Ollama) -> Ollama:
        if not model.model.endswith(("-cloud", ":cloud")): return model
        from scripts.run_agent import CallCap, _ledger
        post = model._post
        def guarded(payload):
            if self.used >= self.cap: raise CallCap("bench call cap")
            _ledger(OUT, None, self.cap); self.used += 1
            return post(payload)
        model._post = guarded
        return model


STATUS = {"cut": "went through an exit into another area", "event": "stopped: something appeared on screen (text, menu or battle)",
          "beside": "stopped beside the target, facing it", "blocked": "gave up after bumping into walls",
          "no_route": "no way around the walls bumped", "arrived": "arrived", "cap": "stopped after too many steps"}


def execute(env, decision, avoid=None) -> tuple[str, bool, str | None]:
    """Run the decision's walk and presses; returns (outcome text, whether the screen changed, the direction of
    an exit just crossed, which the next walk must not step straight back through)."""
    from agent.observer import wait_settled
    before, parts, crossed = env.screenshot().tobytes(), [], None
    if decision["go"]:
        status, log = walk(emulator_step(env), decision["go"], avoid=avoid)
        parts.append(f"walk to {decision['go']}: {STATUS[status]}, {sum(o == 'moved' for _, o in log)} cells moved, "
                     f"{sum(o == 'blocked' for _, o in log)} bumps")
        if status == "cut": crossed = OPPOSITE[log[-1][0]]
        if status in ("event", "cut"): decision = {**decision, "press": []}
    for key in decision["press"]:
        env.press(key, 16); wait_settled(env)
    if decision["press"]: parts.append("pressed " + " ".join(decision["press"]))
    changed = env.screenshot().tobytes() != before
    return ("; ".join(parts) or "no action") + ("" if changed else "; nothing changed"), changed, crossed


def episode(arm_name, scenario, rep, budget, out):
    from agent.env_pyboy import PyBoyEnv
    from scripts.truth_pokered import read
    arm, folder = ARMS[arm_name], out / arm_name / f"{scenario.id}-r{rep}"
    (folder / "frames").mkdir(parents=True, exist_ok=True)
    def log(row):
        with (folder / "calls.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(row, default=str) + "\n")
    planner = budget.guard(Ollama(arm.model, log=log, image_dir=folder / "images"))
    actor = budget.guard(Ollama(arm.actor, log=log, image_dir=folder / "images")) if arm.actor else None
    env = PyBoyEnv(state=str(ROOT / "runs" / scenario.state))
    ledger, controls = Ledger(scenario.goal), load_brief("pokemon_red")
    seen, result = set(), {"arm": arm_name, "scenario": scenario.id, "rep": rep, "success": False, "decisions": 0, "error": None}
    started, avoid = time.perf_counter(), None
    try:
        for n in range(1, scenario.max_decisions + 1):
            frame = env.screenshot(); frame.save(folder / "frames" / f"{n:03d}.png")
            decision = decide(arm, planner, actor, ledger, frame, GAME, controls)
            outcome, changed, crossed = execute(env, decision, avoid)
            avoid = crossed if crossed else (avoid if not changed else None)
            ledger.record(n, json.dumps({"go": decision["go"], "press": decision["press"]}), outcome, changed)
            truth = read(env)   # evaluator only: never shown to the agent
            key = (truth["map"], truth["x"], truth["y"]); repeat = key in seen; seen.add(key)
            with (folder / "trace.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"n": n, "reply": decision["reply"], "go": decision["go"], "press": decision["press"],
                                    "outcome": outcome, "plan": ledger.steps, "cursor": ledger.cursor,
                                    "truth": {k: truth[k] for k in ("map", "x", "y", "party", "battle")}, "repeat": repeat}, ensure_ascii=False) + "\n")
            result["decisions"] = n
            if succeeded(truth, scenario.success): result["success"] = True; break
    except Exception as error:   # a call cap or a dead model ends the episode, and is recorded
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        env.close()
    rows = [json.loads(l) for l in (folder / "calls.jsonl").read_text(encoding="utf-8").splitlines()] if (folder / "calls.jsonl").exists() else []
    planner_calls = sum(1 for r in rows if r.get("role") == "plan")   # only the planner can be a cloud model
    result.update(calls=len(rows), cloud=planner_calls if arm.model.endswith(("-cloud", ":cloud")) else 0,
                  seconds=round(time.perf_counter() - started, 1), loops=_loops(folder))
    return result


def _loops(folder):
    rows = [json.loads(l) for l in (folder / "trace.jsonl").read_text(encoding="utf-8").splitlines()] if (folder / "trace.jsonl").exists() else []
    return round(sum(r["repeat"] for r in rows) / len(rows), 2) if rows else None


def baseline(scenario, rep, out, max_calls):
    """A0: the current harness resumed from the scenario's checkpoint in a copy of its run folder."""
    run_name, _, step = scenario.state.split("/")[:3]
    step = int(step)
    folder = out / "a0" / f"{scenario.id}-r{rep}"
    if folder.exists(): shutil.rmtree(folder)
    shutil.copytree(ROOT / "runs" / run_name, folder)   # a real copy; the source run is never touched
    cmd = [sys.executable, "scripts/run_agent.py", "--run", str(folder), "--resume", "--from-step", str(step),
           "--steps", str(scenario.max_decisions), "--max-calls", str(max_calls)]
    started = time.perf_counter(); code = subprocess.run(cmd, cwd=ROOT).returncode
    truth = [json.loads(l) for l in (folder / "truth.jsonl").read_text(encoding="utf-8").splitlines()]
    after = [t for t in truth if t["step"] > step]
    hit = next((t["step"] for t in after if succeeded(t, scenario.success)), None)
    calls = [json.loads(l) for l in (folder / "calls.jsonl").read_text(encoding="utf-8").splitlines()]
    return {"arm": "a0", "scenario": scenario.id, "rep": rep, "success": hit is not None,
            "decisions": (hit - step) if hit else len(after), "calls": sum(c.get("requests", 0) for c in calls if c.get("step", 0) > step),
            "cloud": sum(c.get("requests", 0) for c in calls if c.get("step", 0) > step), "seconds": round(time.perf_counter() - started, 1),
            "loops": None, "error": None if code in (0, 3) else f"exit {code}"}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", nargs="+", required=True, choices=["a0", *ARMS])
    ap.add_argument("--scenarios", nargs="+", default=[s.id for s in SCENARIOS], choices=list(BY_ID))
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--max-calls", type=int, required=True, help="cloud requests for the whole bench")
    ap.add_argument("--tag", required=True)
    a = ap.parse_args(argv)
    out, budget = OUT / a.tag, Budget(a.max_calls)
    out.mkdir(parents=True, exist_ok=True)
    for arm in a.arms:
        for sid in a.scenarios:
            for rep in range(1, a.reps + 1):
                if arm == "a0": result = baseline(BY_ID[sid], rep, out, max(1, min(a.max_calls - budget.used, 3 * BY_ID[sid].max_decisions)))
                else: result = episode(arm, BY_ID[sid], rep, budget, out)
                if arm == "a0": budget.used += result["cloud"]
                print(json.dumps(result), flush=True)
                with (out / "results.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(result) + "\n")
    print(summary(out / "results.jsonl"))
    return 0


def summary(path) -> str:
    rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines()]
    lines = ["arm   scenario              wins  decisions(avg)  cloud(avg)  loops"]
    for key in sorted({(r["arm"], r["scenario"]) for r in rows}):
        group = [r for r in rows if (r["arm"], r["scenario"]) == key]
        wins = sum(r["success"] for r in group)
        avg = lambda k: round(sum(r.get(k) or 0 for r in group) / len(group), 1)
        lines.append(f"{key[0]:5} {key[1]:21} {wins}/{len(group):<3} {avg('decisions'):>14} {avg('cloud'):>11} {avg('loops'):>6}")
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
