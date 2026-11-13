"""The v3 milestone ladder: long fresh-boot runs of the v2 agent, scored from RAM truth (truth.jsonl).

  python scripts/ladder.py run --tag T --seeds 1 2 3 --decisions 1000     (runs/v3_ladder_T_s<seed>/, one seed after another)
  python scripts/ladder.py score --tag T [--runs DIR ...]                  (.tmp/v3/ladder/T.json and a table)
"""
import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from player import run  # noqa: E402

# (name, test on a truth row); map ids from pokered constants/map_constants.asm
RUNGS = [("left the bedroom", lambda r: r["map"] == 37), ("outdoors in Pallet", lambda r: r["map"] == 0 and r.get("map_h", 1) > 0),  # before the game starts RAM is zero: map 0, no map loaded
         ("Oak's lab", lambda r: r["map"] == 40), ("party >= 1", lambda r: r["party"] >= 1),
         ("Route 1", lambda r: r["map"] == 12), ("Viridian City", lambda r: r["map"] == 1),
         ("Viridian Mart", lambda r: r["map"] == 42), ("Route 2", lambda r: r["map"] == 13),
         ("Viridian Forest", lambda r: r["map"] == 51), ("Pewter City", lambda r: r["map"] == 2),
         ("badges >= 1", lambda r: r.get("badges", 0) >= 1)]  # older truth files have no badges field


def folder_of(tag, seed): return run.runs_dir() / f"v3_ladder_{tag}_s{seed}"


def run_seed(tag, seed, decisions, model_tag, progress=""):
    from agent.env_pyboy import PyBoyEnv, find_rom
    from scripts.run_agent import on_decision
    folder = folder_of(tag, seed); run.seed_stores(folder)
    model = run.open_model(model_tag, folder); model.options["seed"] = seed
    env = PyBoyEnv(find_rom())
    try:
        run._boot(env)
        result = run.play(env, model, folder, goal="Make progress in the game.", decisions=decisions, on_decision=lambda n, row: on_decision(env, folder, n, row), progress=progress)
    finally: env.close()
    print(f"seed {seed}: {json.dumps(result)}", flush=True)


def first_steps(folder):
    """{rung index: first decision it was reached} from one run's truth.jsonl."""
    first, path = {}, Path(folder) / "truth.jsonl"
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        row = json.loads(line)
        for i, (_, reached) in enumerate(RUNGS):
            if i not in first and reached(row): first[i] = row["step"]
    return first


def score(folders):
    runs = [first_steps(f) for f in folders]
    rungs = [{"rung": name, "steps": [r.get(i) for r in runs], "k": sum(i in r for r in runs),
              "median": statistics.median(s) if (s := [r[i] for r in runs if i in r]) else None} for i, (name, _) in enumerate(RUNGS)]
    top = [max(r, default=-1) + 1 for r in runs]  # highest rung reached by list index, 0 = none
    return {"runs": [str(f) for f in folders], "rungs": rungs, "highest": top, "headline": statistics.median(top) if top else 0}


def table(result):
    n = len(result["runs"]); lines = [f"{'rung':22} " + " ".join(f"seed{i + 1:<4}" for i in range(n)) + "  k   median"]
    for r in result["rungs"]:
        lines.append(f"{r['rung']:22} " + " ".join(f"{s or '-':<8}" for s in r["steps"]) + f"  {r['k']}/{n} {r['median'] or '-'}")
    lines.append(f"headline: median highest rung {result['headline']} of {len(RUNGS)} (per seed {result['highest']})")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("--tag", required=True); r.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    r.add_argument("--decisions", type=int, default=1000); r.add_argument("--model", default=run.MODEL)
    s = sub.add_parser("score"); s.add_argument("--tag"); s.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3]); s.add_argument("--runs", type=Path, nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        used = run.gpu_used_mb()
        if used > run.GPU_LIMIT_MB: print(f"refusing to start: {used} MB of GPU memory in use", file=sys.stderr); return 2
        for i, seed in enumerate(a.seeds): run_seed(a.tag, seed, a.decisions, a.model, f"seed {seed} ({i + 1}/{len(a.seeds)}): ")
        return 0
    if not (a.runs or a.tag): ap.error("score needs --tag or --runs")
    result = score(a.runs or [folder_of(a.tag, seed) for seed in a.seeds])
    out = Path(".tmp/v3/ladder") / f"{a.tag or Path(a.runs[0]).name}.json"; out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=1), encoding="utf-8"); print(table(result))
    return 0


if __name__ == "__main__": raise SystemExit(main())
