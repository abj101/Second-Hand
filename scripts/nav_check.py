"""No-model navigation check: a scripted policy plays player.run.play(free=True) from a checkpoint.

Each decision: take a known way out whose destination was never stood in; else walk to the untried edge
nearest the compass direction with the most untried edges. PASS when the player reaches Pallet's north edge
(map 0 with y <= 1) or Route 1 (map 12) within --decisions. Truth is read from RAM after each decision.
No model or network: the model is a stub whose decide replies come from pick().

Usage: python scripts/nav_check.py [--state PATH] [--decisions 15] [--run NAME]
"""
import argparse, json, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.model import Reply  # noqa: E402
from bench.executor import DELTA  # noqa: E402
from agent.env_pyboy import PyBoyEnv  # noqa: E402
from player import card as cardmod, run as prun  # noqa: E402
from scripts.truth_pokered import MAP_NAMES, read  # noqa: E402

DEFAULT_STATE = "runs/ds_audit_fix2/checkpoint/000010/pyboy.state"
PALLET, ROUTE_1 = 0, 12


def pick(map):
    """The scripted actions for this map: through an exit into an area never stood in, else to the nearest untried edge in the compass direction with the most of them, and press it."""
    x0, y0 = (map.shown or {}).get("origin", (0, 0))  # walk_to takes the drawn map's numbers: cell minus origin
    for e in map.exits(map.area):
        if e.to_area in map.areas and not map.areas[e.to_area].walked:
            return [{"do": "walk_to", "x": e.pos[0] + DELTA[e.dir][0] - x0, "y": e.pos[1] + DELTA[e.dir][1] - y0}]  # the way-out letter beyond the exit cell: walk_to goes through it
    front = map.frontier()
    if not front: return [{"do": "explore"}]
    steps, cell, press = front[max(front, key=lambda k: len(front[k]))][0]
    walk = [{"do": "walk_to", "x": cell[0] - x0, "y": cell[1] - y0}] if steps else []  # walk_to refuses the player's own cell
    return [*walk, {"do": "step", "dir": press, "n": 1}]  # then try the untried edge itself


class ScriptedModel:
    """Stands in for the model: decide asks are answered by pick() on the state the play loop built; other roles get an empty reply."""
    seq = 0
    step = 0

    def __init__(self): self.sensed = None

    def ask(self, system, user, images=(), schema=None, *, role="", **kw):
        if role != "decide": return Reply("", {}, 0.0, None, None)
        return Reply("", {"note": "scripted: nav_check", "actions": pick(self.sensed.map)}, 0.0, None, None)


def reached(truth):
    return truth["map"] == ROUTE_1 or (truth["map"] == PALLET and truth["y"] <= 1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--state", default=DEFAULT_STATE)
    ap.add_argument("--decisions", type=int, default=15)
    ap.add_argument("--run", default="", help="write runs/NAME like run_agent (viewer-readable); default: a temp folder")
    a = ap.parse_args(argv)
    folder = prun.runs_dir() / a.run if a.run else Path(tempfile.mkdtemp(prefix="nav_check_"))
    folder.mkdir(parents=True, exist_ok=True)
    model, env = ScriptedModel(), PyBoyEnv(state=a.state)
    real_state, log = cardmod.state, []

    def spy(s, **kw):  # the play loop builds the state the policy reads; keep a handle on it
        model.sensed = s
        return real_state(s, **kw)

    def on_decision(n, row):
        truth = read(env)
        acts = row.get("actions") or []
        said = "; ".join(f"{x['do']} {json.dumps({k: v for k, v in x.get('args', {}).items()})} -> {x.get('wake')}" for x in acts)
        name = MAP_NAMES.get(truth["map"], f"map {truth['map']}")
        print(f"decision {n}: {said or 'no action'} | truth map {truth['map']} ({name}) x={truth['x']} y={truth['y']}", flush=True)
        log.append(truth)
        return reached(truth)

    cardmod.state = spy
    try:
        out = prun.play(env, model, folder, goal="", decisions=a.decisions, on_decision=on_decision, free=True)
    finally:
        cardmod.state = real_state
        env.close()
    last = log[-1] if log else None
    if last and reached(last):
        print(f"PASS: reached map {last['map']} y={last['y']} in {out['decisions']} decisions (stop: {out['stop']})")
        return 0
    why = "no decision ran" if not last else f"not at Pallet's north edge or Route 1 after {out['decisions']} decisions (last truth map {last['map']} x={last['x']} y={last['y']}, stop: {out['stop']})"
    print(f"FAIL: {why}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
