"""Offline A/B on the saved house decisions of two runs: rebuilt as room-view cards (the map, go / step / use and the known ways out), does a model head for the way on
(2F: the stairs, 1F: the door mat)? Scored with RAM (the position before each decision is the truth row of the one before).
  python scripts/cards_ab.py [arm ...]   ->  .tmp/cards_ab/room.json   (replies cached in .tmp/cards_ab/cache: a re-run is free)

The map of each decision is the run's final map.json with every edge pressed first at or after that decision dropped, so no way out is known before it was crossed,
and the cells stood on taken from RAM up to it.
cells and the look table are the final ones (a one-screen room is all seen by its first view); keep per-decision map snapshots if bigger places need this."""
import json
import re
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.model import open_client  # noqa: E402
from bench.executor import DELTA  # noqa: E402
from player import card, decide  # noqa: E402
from player.looks import LookTable  # noqa: E402
from player.map import Map  # noqa: E402

RUNS = ("ds_live_1", "docker_live_2")
TARGETS = {38: [(7, 1)], 37: [(2, 7), (3, 7), (2, 8), (3, 8)]}  # RAM (scripts/truth_pokered.world): the 2F stairs; the 1F door mat and the step off it
ARMS = {"gemma": "gemma4:e4b-it-q4_K_M", "deepseek": "deepseek-flash"}
OUT = Path(".tmp/cards_ab")
DROP = ("Where:", "What you know:", "Near you:", "Options:")  # old card lines replaced: the where-line (a caption), the caption lists, the old options


def dist(a, b): return abs(a[0] - b[0]) + abs(a[1] - b[1])


def heads_for(option, args, m, off):
    """The RAM cell a reply's action heads for, or None for anything that names no cell (use, explore, buttons)."""
    if option.kind == "go":
        x0, y0 = m.shown["origin"]; return (x0 + args["x"] + off[0], y0 + args["y"] + off[1])
    if option.kind == "step":
        dx, dy = DELTA[args["dir"]]; return (m.pos[0] + dx * args["n"] + off[0], m.pos[1] + dy * args["n"] + off[1])
    if option.kind == "exit":
        e = option.target; dx, dy = DELTA[e.dir]; return (e.pos[0] + dx + off[0], e.pos[1] + dy + off[1])
    return None


def score(at, xy, targets):
    """'on target' (the cell is the way on) / 'toward' (2 or more steps closer) / 'elsewhere' for an action that names a cell; 'other' for one that names none."""
    if at is None: return "other"
    before, after = min(dist(xy, t) for t in targets), min(dist(at, t) for t in targets)
    return "on target" if after == 0 else "toward" if after <= before - 2 else "elsewhere"


def room(run, step, place, tile, old, walked=()):
    """(map, options, card) of one saved decision, as the room view would have shown it. `walked`: the area cells stood on before it (from RAM; the saved map's are the final ones)."""
    rd = Path("runs") / run
    m = Map.load(rd / "memory", folder=OUT / "scratch", looks=LookTable(rd / "looks.jsonl", run))
    m.area, m.pos, m.facing, m.eyes = place, tuple(tile), "DOWN", None
    m.edges = {k: e for k, e in m.edges.items() if e.step < step}
    m.areas[place].walked = {*walked, tuple(tile)}
    s = SimpleNamespace(map=m, objectives=[], records=None)
    opts = [card.Option(n, *o) for n, o in enumerate([*card._actions(s), ("buttons", 'press buttons (only if you list "keys" to press, for example ["UP", "A"])', None, "measured")], 1)]
    head, skip = [], False
    for line in old.split("\n"):
        if line.startswith(DROP): skip = line.startswith(("What you know:", "Options:")); continue
        if skip and not line.startswith(("Last ", "#")): continue
        skip = False; head.append(line)
    head.insert(1, f"Where: {m.region() or m.areas[m.area].name or m.area}.")
    return m, opts, "\n".join([*head, m.ascii(), "Options:", *(f"{o.n}. {o.text}" for o in opts)])


def cases():
    for run in RUNS:
        rd = Path("runs") / run
        rows = lambda name: [json.loads(l) for l in (rd / name).read_text(encoding="utf-8").splitlines() if l.strip()]
        trace, truth, seen, offs = {r["step"]: r for r in rows("trace.jsonl")}, {r["step"]: r for r in rows("truth.jsonl")}, set(), Counter()
        for r in trace.values():  # the RAM offset of each area: where most of its decisions agree (an area merged across floors disagrees and is dropped)
            if r["screen"] == "world" and truth.get(r["step"] - 1): t = truth[r["step"] - 1]; offs[(r["place"], t["map"], t["x"] - r["tile"][0], t["y"] - r["tile"][1])] += 1
        best = {}
        for (place, mp, dx, dy), n in offs.most_common(): best.setdefault(place, (mp, (dx, dy)))
        for c in rows("calls.jsonl"):
            s, before = c["step"], truth.get(c["step"] - 1)
            if c["role"] != "decide" or s in seen or trace[s]["screen"] != "world" or not before or before["map"] not in TARGETS: continue
            place = trace[s]["place"]; mp, off = best[place]
            if mp != before["map"]: continue
            seen.add(s)
            walked = {(t["x"] - off[0], t["y"] - off[1]) for k, t in truth.items() if k < s and t["map"] == mp}
            yield {"run": run, "step": s, "map": before["map"], "xy": (before["x"], before["y"]), "place": place, "tile": trace[s]["tile"], "off": off, "old": c["user"], "walked": walked}


def main(arms):
    OUT.mkdir(parents=True, exist_ok=True); log = (OUT / "calls.jsonl").open("a", encoding="utf-8")
    todo, result = list(cases()), {"summary": {}}
    for name in arms:
        model = open_client(ARMS[name], cache_dir=OUT / "cache", log=lambda row: log.write(json.dumps(row, default=str) + "\n"))
        for i, c in enumerate(todo):
            m, opts, text = room(c["run"], c["step"], c["place"], c["tile"], c["old"], c["walked"])
            check = lambda data: card.args(SimpleNamespace(map=m, journal=SimpleNamespace(stuck=set)), opts[data["do"] - 1], data)  # a replayed card has no journal: nothing is stuck
            d = decide.decide(model, text, len(opts), check=check, acts=True)
            option = opts[d.do - 1] if d else None
            got = score(heads_for(option, d.args, m, c["off"]), c["xy"], TARGETS[c["map"]]) if d else "bad"
            c.setdefault("arms", {})[name] = {"score": got, "kind": option and option.kind, "args": d and d.args, "note": d and d.note, "ms": d and round(d.ms), "calls": d and d.calls}
            c["card"] = text
            print(f"{name} {i + 1}/{len(todo)} {c['run']} s{c['step']} map{c['map']}: {got} {option and card.act_text(option.kind, d.args) if option and option.kind in card.ACTS else option and option.kind}", flush=True)
        for floor in TARGETS: result["summary"][f"{name} map{floor}"] = dict(Counter(c["arms"][name]["score"] for c in todo if c["map"] == floor))
        result["summary"][f"{name} headed for the way on"] = f'{sum(c["arms"][name]["score"] in ("on target", "toward") for c in todo)} of {len(todo)}'
    result["cases"] = [{k: v for k, v in c.items() if k not in ("old", "walked")} for c in todo]
    (OUT / "room.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    print(json.dumps(result["summary"], indent=1))


if __name__ == "__main__": main(sys.argv[1:] or list(ARMS))
