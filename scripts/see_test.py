"""Does the decider play better when it sees the screen? Three arms on saved bench states, same player code (advisor, 2026-11-13).
  A: the player as it is (text card only).
  B: the same card plus the screenshot.
  C: the screenshot plus fixed moves on world screens (walk a direction until stopped, A, B); menus keep their rows.
  F, R: controls with no decide call: always option 1, or a random option (does the model add anything to the option list?).
  Q: the same as A, with the quests wired live (`play(quests=True)`); its two calls never think, like every call.
    python scripts/see_test.py --tag see1 [--arms A B C] [--reps 2] [--scenarios s1_bedroom ...]
Arms are patches applied here; player/ is not changed. RAM is read only to stop and score."""
import argparse, json, random, shutil, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PIL import Image

from agent.env_pyboy import PyBoyEnv
from bench.run import out_dir, runs_dir
from bench.scenarios import BY_ID, GENERIC, succeeded
from player import act, card, decide
from player import run as prun
from scripts.truth_pokered import read

CAPS = {"s1_bedroom": 30, "s2b_downstairs": 40, "s3_oak_choose": 25, "s4_pick_starter": 25, "s5_leave_lab_north": 30}
SEE = "\nThe picture is the game screen right now. Your character is in the middle of it."
MOVES = [("walk", f"walk {w} until something stops you", k, "measured") for k, w in (("UP", "up"), ("DOWN", "down"), ("LEFT", "left"), ("RIGHT", "right"))] + [
    ("press", "press A (talk to or check what you are facing)", "A", "measured"), ("press", "press B", "B", "measured")]
STOCK = {"decide": decide.decide, "options": card.options, "run": act._Act.run}


def arm(name, env):
    """Apply the arm's patches (A: none)."""
    decide.decide, card.options, act._Act.run = STOCK["decide"], STOCK["options"], STOCK["run"]
    if name in ("A", "Q"): return
    if name in "FR":
        rng = random.Random(0)
        decide.decide = lambda model, text, n, images=(), cell_option=None: decide.Decision(1 if name == "F" else rng.randint(1, n), name, ["A"], 0, 0.0, "E5")
        return
    def seeing(model, text, n, images=(), cell_option=None):
        shot = env.screenshot().convert("RGB")
        return STOCK["decide"](model, text + SEE, n, list(images) or [shot.resize((shot.width * 3, shot.height * 3), Image.NEAREST)], cell_option)
    decide.decide = seeing
    if name != "C": return
    def fixed(s, wide=False):
        if wide or card.kind(s) != "world": return STOCK["options"](s, wide)
        return [card.Option(n, *o) for n, o in enumerate(MOVES, 1)]
    def run(self, option, keys, cell=None):
        if option.kind != "walk": return STOCK["run"](self, option, keys, cell)
        for _ in range(8):
            if self.press(option.target) != "moved" or card.kind(self.s) != "world": break
        return "pressed"
    card.options, act._Act.run = fixed, run


def episode(name, sc, rep, out, model_tag):
    folder = out / name / f"{sc.id}-r{rep}"
    shutil.rmtree(folder, ignore_errors=True); folder.mkdir(parents=True)
    prun.seed_stores(folder, runs_dir())
    model, env = prun.open_model(model_tag, folder), PyBoyEnv(state=str(runs_dir() / sc.state))
    arm(name, env)
    res, t0 = {"arm": name, "scenario": sc.id, "rep": rep, "success": False, "decisions": 0, "error": None}, time.perf_counter()
    def on_decision(n, row):
        truth = read(env)
        with (folder / "truth.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": n + 1, **{k: truth.get(k) for k in ("map", "x", "y", "party", "sprites")}}) + "\n")
        res.update(success=succeeded(truth, sc.success), end=[truth.get("map"), truth.get("x"), truth.get("y")], player_sprite=any(p.get("slot") == 0 for p in truth.get("sprites") or []))
        return res["success"]
    goal = "" if name == "Q" and sc.goal == GENERIC else sc.goal  # a goal that names nothing to do starts no quest (Q4 B2)
    try: res["decisions"] = prun.play(env, model, folder, goal=goal, decisions=CAPS[sc.id], on_decision=on_decision, progress=f"{name} {sc.id} r{rep}: ", name=sc.name, **({"quests": True} if name == "Q" else {}))["decisions"]
    except Exception as e: res["error"] = f"{type(e).__name__}: {e}"
    finally: env.close(); arm("A", env)
    def lines(path): return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []
    rows, trace, qlog = lines(folder / "calls.jsonl"), lines(folder / "trace.jsonl"), lines(folder / "memory" / "quests.jsonl")
    said = lines(folder / "memory" / "said.jsonl")
    dec = [r for r in rows if r.get("role") == "decide"]
    first = sum(1 for r in dec if '"do": 1,' in (r.get("response") or "").replace('"do":1', '"do": 1')) / max(1, len(dec))
    picks = [r["choice"]["text"] for r in trace if r.get("choice")]
    longest = run = 0
    for i, text in enumerate(picks): run = run + 1 if i and text == picks[i - 1] else 1; longest = max(longest, run)
    ms = [r.get("ms") or 0 for r in trace]
    changed = next((r for r in qlog if r.get("added") or r.get("evidence") or r.get("closed")), None)  # the first quest change, for a failed run's report
    res.update(seconds=round(time.perf_counter() - t0, 1), calls=len(rows), first_option_share=round(first, 2), ms_per_decision=round(sum(ms) / max(1, len(ms))),
               adds=sum(len(r.get("added") or []) for r in qlog), evidence=sum(len(r.get("evidence") or []) for r in qlog),
               closes=sum(len(r.get("closed") or []) for r in qlog), quest_calls=len([r for r in rows if r.get("role") == "quest"]),
               quest_seconds=round(sum(float(r.get("seconds") or 0) for r in rows if r.get("role") == "quest"), 1),
               same_pick_run=longest, goal_picks=sum("(for your goal)" in t for t in picks),
               putbacks=sum(1 for r in said if r.get("then") == act.THENS[1]),
               first_change=changed and {"step": changed["step"], "event": changed["event"], "added": changed["added"], "evidence": changed["evidence"],
                                          "closed": changed["closed"], "packet": changed["packet"], "reply": [changed["wants"], changed["done"]]})
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True); ap.add_argument("--arms", nargs="+", default=["A", "B", "C"]); ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--scenarios", nargs="+", default=list(CAPS)); ap.add_argument("--model", default="gemma4:e4b-it-q4_K_M")
    a = ap.parse_args(); out = out_dir() / a.tag; out.mkdir(parents=True, exist_ok=True)
    for rep in range(1, a.reps + 1):  # reps outermost: a full table after the first pass
        for sid in a.scenarios:
            for name in a.arms:
                res = episode(name, BY_ID[sid], rep, out, a.model)
                print(json.dumps(res), flush=True)
                with (out / "results.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(res) + "\n")


if __name__ == "__main__": main()
