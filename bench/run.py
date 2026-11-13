"""Scenario bench: run arms on saved game states, score each episode from RAM (evaluator only), write results.

  python -m bench.run --arms os --reps 1 --tag b1                (scripted, no model)
  python -m bench.run --arms oo_g4 oof_g4 --tag b1               (RAM-option oracle with a local model)
  python -m bench.run --arms p1 --reps 5 --scenarios s1_bedroom --tag b1   (the player; --model replaces the tag)
  python -m bench.run --summary <AVATAR_RUNS>/m1_bench/<tag>/results.jsonl
Scenario states are read from AVATAR_RUNS (default runs/); output goes to <AVATAR_RUNS>/m1_bench/<tag>/. Local models only: a cloud tag is refused.
"""
import argparse
import contextlib
import dataclasses
import json
import os
import re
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
from bench.vision import ARMS, COLS, ROWS, Ledger, decide_option  # noqa: E402

ROUTE_1 = 12          # RAM map id of Route 1; best_y is the smallest y the episode reached there
PLAYER = (4, 4)       # the player's cell in the 10 x 9 screen grid (column, row)
RETRY_MARK = "Your last reply was not a JSON object"


def runs_dir() -> Path:
    return Path(os.getenv("AVATAR_RUNS", ROOT / "runs"))


def out_dir() -> Path:
    return runs_dir() / "m1_bench"   # "m1" puts bench requests in the ledger's m1 bucket


STATUS = {"cut": "went through an exit into another area", "event": "stopped: something appeared on screen (text, menu or battle)",
          "beside": "stopped beside the target, facing it", "blocked": "gave up after bumping into walls",
          "no_route": "no way around the walls bumped", "arrived": "arrived", "cap": "stopped after too many steps"}


DIRS = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}
COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}
EDGE = {"north": "UP", "south": "DOWN", "west": "LEFT", "east": "RIGHT"}   # RAM connection name -> direction
MAX_OPTIONS, ENOUGH = 9, 5


def _screen_text_lines(truth: dict) -> list[str]:
    return str(truth.get("screen_text") or "").splitlines()


def _cursor_row(truth: dict) -> int | None:
    """Index of the screen text line with the menu cursor: the ROM's arrow decodes as '?' right before a letter."""
    return next((i for i, l in enumerate(_screen_text_lines(truth)) if re.search(r"\?[A-Za-z]", l)), None)


def _screen_kind(truth: dict) -> str:
    return "battle" if truth.get("battle") else "dialogue" if truth.get("text_box") else "menu" if _cursor_row(truth) is not None else "world"


def oracle_options(truth: dict, world: dict) -> list[dict]:
    """Numbered intentions from RAM: [{n, kind, text, target}], at most 9, `buttons` last. Cells are screen cells
    (column, row) with the player at (4, 4). World order: exits, connections, talk, read; explores only pad the list to 5."""
    from scripts.truth_pokered import MAP_NAMES
    name = lambda m: "outside (the area you came from)" if m == 255 else MAP_NAMES.get(m, f"map {m}")
    kind, buttons = _screen_kind(truth), {"kind": "buttons", "text": "press buttons (give keys, up to 6)", "target": None}
    if kind != "world":
        cursor = _cursor_row(truth)
        out = [{"kind": "advance", "text": "advance the text (A)", "target": None}] if kind == "dialogue" else []
        lines = _screen_text_lines(truth)   # a yes/no box inside dialogue: only the lines next to the cursor
        rows = [" ".join(l.replace("?", " ").split()) if kind != "dialogue" or abs(i - cursor) <= 1 else "" for i, l in enumerate(lines)] if kind != "dialogue" or cursor is not None else []
        out += [{"kind": "pick", "text": f"pick menu row {k}: {r}", "target": {"row": i, "cursor": cursor or 0}}
                for k, (i, r) in enumerate(((i, r) for i, r in enumerate(rows) if r), 1)]
        return [{"n": n, **o} for n, o in enumerate([*out[:MAX_OPTIONS - 1], buttons], 1)]
    cell = lambda x, y: (PLAYER[0] + x - truth["x"], PLAYER[1] + y - truth["y"])
    onscreen = lambda c, r: 0 <= c < COLS and 0 <= r < ROWS
    passable = lambda c, r: onscreen(c, r) and world["passable"][r][c]
    line = lambda d: [c for c in ((PLAYER[0] + DIRS[d][0] * i, PLAYER[1] + DIRS[d][1] * i) for i in range(1, 10)) if passable(*c)]
    open_cells = [(c, r) for r in range(ROWS) for c in range(COLS) if passable(c, r)]
    # the warp's own cell when on screen, else the open cell nearest to it (the walker cannot see walls, we can)
    reach = lambda c, r: (c, r) if onscreen(c, r) else min(open_cells, key=lambda o: abs(o[0] - c) + abs(o[1] - r), default=PLAYER)
    out = [{"kind": "exit", "to": w["to_map"], "text": f"take the exit at ({cell(w['x'], w['y'])[0]}, {cell(w['x'], w['y'])[1]}) to {name(w['to_map'])}"
            + ("" if onscreen(*cell(w["x"], w["y"])) else " (off the screen: walk toward it)"),
            "target": {"cell": reach(*cell(w["x"], w["y"])), "to": cell(w["x"], w["y"])}} for w in world.get("warps", [])]
    for edge, to in world.get("connections", {}).items():
        if to is not None:
            out.append({"kind": "walk", "to": to, "text": f"walk {edge} toward {name(to)}", "target": {"cell": (line(EDGE[edge]) or [PLAYER])[-1], "press": EDGE[edge]}})
    me = next((s for s in truth.get("sprites", []) if s["slot"] == 0), None)
    things = [(f"talk to the person at ({c}, {r})", c, r) for s in truth.get("sprites", []) if me is not None and s["slot"] != 0
              for c, r in [(PLAYER[0] + round((s["x"] - me["x"]) / 16), PLAYER[1] + round((s["y"] - me["y"]) / 16))]]
    things += [(f"read the sign at ({c}, {r})", c, r) for sg in world.get("signs", []) for c, r in [cell(sg["x"], sg["y"])]]
    for text, c, r in things:
        beside = sorted(((c + dx, r + dy, d) for d, (dx, dy) in DIRS.items() if passable(c + dx, r + dy)),
                        key=lambda b: abs(b[0] - PLAYER[0]) + abs(b[1] - PLAYER[1]))
        if onscreen(c, r) and beside:
            bc, br, d = beside[0]   # stand there and face back toward the sprite or sign
            out.append({"kind": "talk", "text": text, "target": {"cell": (bc, br), "face": next(n for n, v in DIRS.items() if v == (-DIRS[d][0], -DIRS[d][1]))}})
    for d in DIRS:   # explores only when RAM offers too few options
        if len(out) < ENOUGH - 1 and line(d):
            out.append({"kind": "explore", "text": f"explore {COMPASS[d]}: walk to the far open cell ({line(d)[-1][0]}, {line(d)[-1][1]})", "target": {"cell": line(d)[-1]}})
    return [{"n": n, **o} for n, o in enumerate([*out[:MAX_OPTIONS - 1], buttons], 1)]


def options_card(truth: dict, world: dict, options: list[dict]) -> str:
    """The S0 card's header lines (map, position, facing, screen kind and text, party) and the numbered options. No grid."""
    from scripts.truth_pokered import MAP_NAMES
    kind = _screen_kind(truth)
    lines = [f"Map: {MAP_NAMES.get(truth['map'], 'map ' + str(truth['map']))}. You are at column 4, row 4 of the screen "
             f"(10 columns, 9 rows), facing {world['facing']}. Screen: {kind}."]
    if kind != "world": lines.append("Text on screen: " + " | ".join(l.strip() for l in _screen_text_lines(truth) if l.strip()))
    return "\n".join([*lines, f"Party: {truth.get('party', 0)} Pokemon.", "Options:", *[f"{o['n']}. {o['text']}" for o in options]])


def carry_out_option(env, option: dict, keys=(), avoid=None, statuses=None) -> tuple[str, bool, str | None]:
    """Run one option with the S0 walker and emulator step. Returns (outcome text, screen changed, direction of an exit just crossed)."""
    from agent.observer import wait_settled
    before, parts, crossed, t, kind = env.screenshot().tobytes(), [], None, option["target"] or {}, option["kind"]
    step = emulator_step(env)
    def press(*buttons):
        for b in buttons: env.press(b, 16); wait_settled(env)
    def go(cell):
        nonlocal crossed
        status, log = walk(step, cell, avoid=avoid)
        if statuses is not None: statuses.append(status)
        parts.append(f"walked to {list(cell)}: {STATUS[status]}")
        if status == "cut": crossed = OPPOSITE[log[-1][0]]
        return status, log
    if kind == "exit":
        status, log = go(t["cell"])
        if status == "arrived":   # keep going toward an off-screen warp; a door mat needs one more step the way we were heading
            dx, dy = t["to"][0] - t["cell"][0], t["to"][1] - t["cell"][1]
            # an off-screen warp: keep going toward it; standing on it: the door mat of a room is left by pressing down
            first = ("DOWN" if dy > 0 else "UP") if dy else ("RIGHT" if dx > 0 else "LEFT") if dx else "DOWN"
            for way in dict.fromkeys([first, *DIRS]):   # a blocked step tries the other directions
                for _ in range(max(abs(dx), abs(dy), 1)):
                    result = step(way)
                    if result == "cut": crossed = OPPOSITE[way]
                    if result != "moved": break
                if result in ("cut", "moved", "event"): break
            parts.append("stepped on: " + way)
    elif kind == "walk":
        status, _ = go(t["cell"])
        idle = 0
        while status not in ("cut", "event") and idle < 8:
            result = step(t["press"]); idle = 0 if result == "moved" else idle + 1
            if result == "cut": crossed, status = OPPOSITE[t["press"]], "cut"
            elif result == "event": status = "event"
        parts.append("kept pressing " + t["press"])
    elif kind == "talk":
        if go(t["cell"])[0] not in ("cut", "event"): press(t["face"], "A"); parts.append(f"faced {t['face']} and pressed A")
    elif kind == "explore": go(t["cell"])
    elif kind == "advance": press("A"); parts.append("pressed A")
    elif kind == "pick":
        press(*(["DOWN" if t["row"] > t["cursor"] else "UP"] * abs(t["row"] - t["cursor"])), "A"); parts.append(f"picked menu row {t['row']}")
    else: press(*keys); parts.append("pressed " + (" ".join(keys) or "nothing"))
    changed = env.screenshot().tobytes() != before
    return ("; ".join(parts) or "no action") + ("" if changed else "; nothing changed"), changed, crossed


# Scripted picker (arm `os`): per scenario the map ids to pass through in order and a final aim, from bench/scenarios.py only.
SCRIPTS = {"s1_bedroom": ([38, 37, 0], None), "s2_house_to_lab": ([38, 37, 0, 40], None), "s3_town_to_lab": ([0, 40], None),
           "s4_pick_starter": ([40], "YES"), "s5_leave_lab_north": ([40, 0, 12], None), "s6_route1_to_city": ([12, 1], None),
           "s7_route1_trees": ([12, 1], None), "s8_wild_battle": ([], "RUN"), "s9_city_shop": ([1, 42], None)}


def script_pick(options: list[dict], truth: dict, script) -> tuple[dict, list[str]]:
    """The first match: the exit (or walk toward a connection) to the next route map; on a text, menu or battle screen the
    menu row naming the aim, else advance; the nearest person for a "YES" aim; else buttons A. Returns (option, keys)."""
    maps, aim = script
    here = truth.get("map")
    nxt = maps[maps.index(here) + 1] if here in maps[:-1] else None
    hop = next((o for o in options if o["kind"] in ("exit", "walk") and nxt is not None and o.get("to") == nxt), None)         or next((o for o in options if o["kind"] == "exit" and nxt is not None and o.get("to") == 255), None)   # 255: back to the last outdoor map
    if hop: return hop, []
    row = next((o for o in options if o["kind"] == "pick" and aim and aim in o["text"].upper()), None)
    if row: return row, []
    advance = next((o for o in options if o["kind"] == "advance"), None)
    if advance: return advance, []
    if aim == "YES" and (talk := [o for o in options if o["kind"] == "talk"]):
        return min(talk, key=lambda o: abs(o["target"]["cell"][0] - PLAYER[0]) + abs(o["target"]["cell"][1] - PLAYER[1])), []
    return options[-1], ["A"]


def route1_best_y(truths) -> int | None:
    """The smallest RAM y the episode reached on Route 1, from its truth rows (evaluator only); None if it never got there."""
    ys = [t["y"] for t in truths if t.get("map") == ROUTE_1]
    return min(ys) if ys else None


def per_decision(seconds: float, decisions: int) -> float | None:
    return round(seconds / decisions, 2) if decisions else None


def _rows(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def episode(arm, scenario, rep, out):
    from agent.env_pyboy import PyBoyEnv
    from scripts.truth_pokered import read
    folder = out / arm.name / f"{scenario.id}-r{rep}"
    (folder / "frames").mkdir(parents=True, exist_ok=True)
    def log(row):
        with (folder / "calls.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(row, default=str) + "\n")
    planner = Ollama(arm.model, log=log, image_dir=folder / "images") if arm.model else None   # arm os: no model
    env = PyBoyEnv(state=str(runs_dir() / scenario.state))
    ledger, controls = Ledger(scenario.goal), load_brief("pokemon_red")
    seen, result = set(), {"arm": arm.name, "scenario": scenario.id, "rep": rep, "success": False, "decisions": 0, "error": None}
    started, avoid, kinds = time.perf_counter(), None, {}
    try:
        for n in range(1, scenario.max_decisions + 1):
            frame = env.screenshot(); frame.save(folder / "frames" / f"{n:03d}.png")
            from scripts.truth_pokered import world
            now = read(env); options = oracle_options(now, world(env))
            if planner is None:
                option, keys = script_pick(options, now, SCRIPTS[scenario.id])
                decision = {"option": option, "keys": keys, "reply": {"do": option["n"], "scripted": True}, "calls": 0}
            else: decision = decide_option(arm, planner, ledger, options, options_card(now, world(env), options), controls, frame)
            option, statuses = decision["option"], []
            if option is None: outcome, changed, crossed, label = "no valid reply", False, None, "(no valid reply)"
            else:
                outcome, changed, crossed = carry_out_option(env, option, decision["keys"], avoid, statuses)
                label = option["text"]; kinds[option["kind"]] = kinds.get(option["kind"], 0) + 1
            decision.update(go=None, press=decision["keys"], extra={"kind": option and option["kind"], "statuses": statuses, "offered": [o["text"] for o in options]})
            avoid = crossed if crossed else (avoid if not changed else None)
            ledger.record(n, label, outcome, changed)
            truth = read(env)   # evaluator only: never shown to the agent
            key = (truth["map"], truth["x"], truth["y"]); repeat = key in seen; seen.add(key)
            with (folder / "trace.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"n": n, "reply": decision["reply"], "go": decision["go"], "press": decision["press"],
                                    "outcome": outcome, **decision.get("extra", {}), "truth": {k: truth[k] for k in ("map", "x", "y", "party", "battle")}, "repeat": repeat}, ensure_ascii=False) + "\n")
            result["decisions"] = n
            if succeeded(truth, scenario.success): result["success"] = True; break
    except Exception as error:   # a dead model ends the episode, and is recorded
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        env.close()
    rows = _rows(folder / "calls.jsonl")
    seconds = round(time.perf_counter() - started, 1)
    result.update(calls=len(rows), seconds=seconds,
                  seconds_per_decision=per_decision(seconds, result["decisions"]), loops=_loops(folder),
                  best_y=route1_best_y(r["truth"] for r in _rows(folder / "trace.jsonl")), option_kinds=kinds)
    return result


def p1_episode(scenario, rep, out, model_tag, arm="p1", progress=""):
    """Arm p1 (arm p1c: the screen's cells as options, an experiment): player.run.play from the scenario's state; RAM is read only after each decision, to stop on success and record best_y."""
    from agent.env_pyboy import PyBoyEnv
    from player import run as prun
    from scripts.truth_pokered import read
    folder = out / arm / f"{scenario.id}-r{rep}"
    shutil.rmtree(folder, ignore_errors=True); folder.mkdir(parents=True)
    prun.seed_stores(folder, runs_dir())   # the episode's own copy: the shared v2 store is never written
    model, env = prun.open_model(model_tag, folder), PyBoyEnv(state=str(runs_dir() / scenario.state) if scenario.state else None)
    result, ys, started = {"arm": arm, "scenario": scenario.id, "rep": rep, "success": False, "decisions": 0, "error": None}, [], time.perf_counter()
    def on_decision(n, row):
        truth = read(env)
        if truth["map"] == ROUTE_1: ys.append(truth["y"])
        result["success"] = succeeded(truth, scenario.success)
        return result["success"]
    try:
        if not scenario.state: prun._boot(env)  # power-on scenarios start at the first text box, as the ladder does
        result["decisions"] = prun.play(env, model, folder, goal=scenario.goal, decisions=scenario.max_decisions, on_decision=on_decision, cells=arm == "p1c", progress=progress)["decisions"]
    except Exception as error: result["error"] = f"{type(error).__name__}: {error}"
    finally: env.close()
    seconds = round(time.perf_counter() - started, 1)
    result.update(calls=len(_rows(folder / "calls.jsonl")), seconds=seconds, seconds_per_decision=per_decision(seconds, result["decisions"]), loops=None, best_y=min(ys, default=None))
    return result


def _loops(folder):
    rows = _rows(folder / "trace.jsonl")
    return round(sum(r["repeat"] for r in rows) / len(rows), 2) if rows else None


def stop_model(tag: str) -> None:
    """Unload a local model before the next arm loads another, so two never share the GPU."""
    with contextlib.suppress(OSError): subprocess.run(["ollama", "stop", tag], capture_output=True, check=False)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", nargs="+", choices=["p1", "p1c", *ARMS])
    ap.add_argument("--scenarios", nargs="+", default=[s.id for s in SCENARIOS], choices=list(BY_ID))
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--tag")
    ap.add_argument("--model", help="Ollama tag that replaces every arm's model")
    ap.add_argument("--summary", type=Path, help="print the summary table of an existing results.jsonl and exit")
    a = ap.parse_args(argv)
    if a.summary:
        print(summary(a.summary)); return 0
    if not (a.arms and a.tag): ap.error("--arms and --tag are required (or --summary PATH)")
    out = out_dir() / a.tag
    models = [(name, a.model or ("gemma4:e4b-it-q4_K_M" if name in ("p1", "p1c") else ARMS[name].model)) for name in a.arms]
    if cloud := next((m for _, m in models if m.endswith(("-cloud", ":cloud"))), None): ap.error(f"{cloud} is a cloud model: the bench is local-only")
    if {"p1", "p1c"} & set(a.arms):
        from player.run import GPU_LIMIT_MB, gpu_used_mb
        if (used := gpu_used_mb()) > GPU_LIMIT_MB: ap.error(f"{used} MB of GPU memory is in use (limit {GPU_LIMIT_MB} MB): another model session may be running")
    out.mkdir(parents=True, exist_ok=True)
    previous, done, total = None, 0, len(models) * len(a.scenarios) * a.reps
    for name, model in models:
        if previous and previous != model: stop_model(previous)
        previous = model
        arm = dataclasses.replace(ARMS[name], model=model if ARMS[name].model else "") if name not in ("p1", "p1c") else None
        for sid in a.scenarios:
            for rep in range(1, a.reps + 1):
                tag = f"episode {done + 1}/{total} ({100 * done // total}% done) {name} {sid} r{rep}: "
                print(f"progress {tag}", file=sys.stderr, flush=True)
                result = p1_episode(BY_ID[sid], rep, out, model, name, tag) if name in ("p1", "p1c") else episode(arm, BY_ID[sid], rep, out)
                done += 1
                print(json.dumps(result), flush=True)
                with (out / "results.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(result) + "\n")
    print(summary(out / "results.jsonl"))
    return 0


def _valid(row: dict) -> bool:
    """The reply parses as a JSON object, has every required key, and each enum-valued field holds an allowed value."""
    try: data = json.loads(row.get("response") or "")
    except ValueError: return False
    shape = row.get("schema") or {}
    props = shape.get("properties", {})
    return isinstance(data, dict) and all(k in data for k in shape.get("required", [])) and all(
        data[k] in props[k]["enum"] for k in props if "enum" in props[k] and k in data)


def summary(path) -> str:
    path = Path(path)
    rows = _rows(path)
    def mean(group, key):
        values = [r[key] for r in group if r.get(key) is not None]
        return round(sum(values) / len(values), 1) if values else None
    lines = ["arm   scenario              wins  decisions(avg)  loops  s/decision"]
    for key in sorted({(r["arm"], r["scenario"]) for r in rows}):
        group = [r for r in rows if (r["arm"], r["scenario"]) == key]
        wins = sum(r["success"] for r in group)
        lines.append(f"{key[0]:5} {key[1]:21} {wins}/{len(group):<3} {mean(group, 'decisions') or 0:>14} "
                     f"{mean(group, 'loops') or 0:>6} {mean(group, 'seconds_per_decision') or 0:>11}")
    for arm in sorted({r["arm"] for r in rows}):
        first = [c for r in rows if r["arm"] == arm
                 for c in _rows(path.parent / arm / f"{r['scenario']}-r{r['rep']}" / "calls.jsonl") if RETRY_MARK not in c.get("user", "")]
        kinds = {}
        for r in (r for r in rows if r["arm"] == arm):
            for k, v in (r.get("option_kinds") or {}).items(): kinds[k] = kinds.get(k, 0) + v
        if kinds: lines.append(f"option kinds {arm}: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())))
        ok = sum(_valid(c) for c in first)
        lines.append(f"schema {arm}: {ok}/{len(first)} first replies parse and pass the schema" +
                     (f" ({ok / len(first):.0%})" if first else ": no calls recorded"))
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
