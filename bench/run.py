"""Scenario bench: run arms on saved game states, score each episode from RAM (evaluator only), write results.

  python -m bench.run --arms a4 a3 --reps 2 --max-calls 400 --tag b1
  python -m bench.run --arms o_q4 o_q9 --max-calls 0 --tag v2_s0_p1   (local models only: a cloud tag is refused)
  python -m bench.run --arms a0 --model qwen3.5:9b-q4_K_M --max-calls 0 --tag b1   (the current harness, local model)
  python -m bench.run --summary <AVATAR_RUNS>/m1_bench/<tag>/results.jsonl
Scenario states and the a0 source runs are read from AVATAR_RUNS (default runs/); output goes to <AVATAR_RUNS>/m1_bench/<tag>/.
Cloud requests count against the shared runs/e3_budget.json ledger and stop at --max-calls.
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
from bench.vision import ARMS, COLS, ROWS, Ledger, decide, decide_option  # noqa: E402

GAME = "Pokémon Red (Game Boy)"
ROUTE_1 = 12          # RAM map id of Route 1; best_y is the smallest y the episode reached there
PLAYER = (4, 4)       # the player's cell in the 10 x 9 screen grid (column, row)
RETRY_MARK = "Your last reply was not a JSON object"


def runs_dir() -> Path:
    return Path(os.getenv("AVATAR_RUNS", ROOT / "runs"))


def out_dir() -> Path:
    return runs_dir() / "m1_bench"   # "m1" puts bench requests in the ledger's m1 bucket


def _cloud(tag) -> bool:
    return tag is None or tag.endswith(("-cloud", ":cloud"))   # None: a0's default model, which is a cloud model


class Budget:
    """Counts cloud requests for the whole bench and books each one in the shared ledger before it is sent.
    With cap 0 (--max-calls 0) a cloud model is refused before any request is made: the bench is local-only."""
    def __init__(self, cap: int): self.cap, self.used = cap, 0
    def check(self, tag) -> None:
        from scripts.run_agent import CallCap
        if self.cap == 0 and _cloud(tag): raise CallCap(f"--max-calls 0 is local-only; {tag or 'the default model'} is a cloud model")
    def guard(self, model: Ollama) -> Ollama:
        if not model.model.endswith(("-cloud", ":cloud")): return model
        from scripts.run_agent import CallCap, _ledger
        self.check(model.model)
        post = model._post
        def guarded(payload):
            if self.used >= self.cap: raise CallCap("bench call cap")
            _ledger(out_dir(), None, self.cap); self.used += 1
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


def oracle_card(truth: dict, world: dict) -> str:
    """The RAM truth as short text for an oracle arm (scoring only): where the player is, what is on screen, and the
    cells around the player in the same columns and rows as the go cell. Symbols: @ player, # not passable, . passable,
    D warp, S sign, P other sprite. Sprites are placed by their pixels relative to the player's sprite (16 px a cell)."""
    from scripts.truth_pokered import MAP_NAMES
    name = lambda m: MAP_NAMES.get(m, f"map {m}")
    cell = lambda x, y: (PLAYER[0] + x - truth["x"], PLAYER[1] + y - truth["y"])
    grid = {(c, r): "." if ok else "#" for r, row in enumerate(world["passable"]) for c, ok in enumerate(row)}
    me = next((s for s in truth.get("sprites", []) if s["slot"] == 0), None)
    for s in truth.get("sprites", []):
        if me is not None and s["slot"] != 0:
            grid[(PLAYER[0] + round((s["x"] - me["x"]) / 16), PLAYER[1] + round((s["y"] - me["y"]) / 16))] = "P"
    for sign in world.get("signs", []): grid[cell(sign["x"], sign["y"])] = "S"
    warps = [(cell(w["x"], w["y"]), w) for w in world.get("warps", [])]
    for at, _ in warps: grid[at] = "D"
    grid[PLAYER] = "@"
    rows = ["   " + "".join(str(c) for c in range(COLS))]
    rows += [f"{r}  " + "".join(grid.get((c, r), "#") for c in range(COLS)) for r in range(ROWS)]
    kind = "battle" if truth.get("battle") else "dialogue" if truth.get("text_box") else "world"
    lines = [f"Map: {name(truth['map'])}. You are at column 4, row 4 of the cells below, facing {world['facing']} "
             f"(map coordinates x={truth['x']} y={truth['y']} are not go cells). Screen: {kind}."]
    if truth.get("text_box"): lines.append("Text on screen: " + " ".join(str(truth.get("screen_text") or "").split()))
    lines += ["Cells around you (columns 0-9 left to right, rows 0-8 top to bottom, @ = you):", *rows]
    def warp(c, r, w):
        near = (min(max(c, 0), COLS - 1), min(max(r, 0), ROWS - 1))
        where = "" if near == (c, r) else f" (off the screen; walk to the nearest cell, column {near[0]} row {near[1]}, then keep going)"
        return f"column {c}, row {r}{where} leads to {name(w['to_map'])}"
    lines.append("Warps (D; walking onto one takes it): " + ("; ".join(warp(c, r, w) for (c, r), w in warps) or "none"))
    links = [f"{d} {name(m)}" for d, m in world.get("connections", {}).items() if m is not None]
    lines.append("Connections: " + (", ".join(links) or "none"))
    lines.append(f"Party: {truth.get('party', 0)} Pokemon.")
    return "\n".join(lines)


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


def _card(arm, env, read) -> str:
    if not arm.oracle: return ""
    from scripts.truth_pokered import world
    return oracle_card(read(env), world(env))


def episode(arm, scenario, rep, budget, out):
    from agent.env_pyboy import PyBoyEnv
    from scripts.truth_pokered import read
    folder = out / arm.name / f"{scenario.id}-r{rep}"
    (folder / "frames").mkdir(parents=True, exist_ok=True)
    def log(row):
        with (folder / "calls.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(row, default=str) + "\n")
    planner = budget.guard(Ollama(arm.model, log=log, image_dir=folder / "images")) if arm.model else None   # arm os: no model
    actor = budget.guard(Ollama(arm.actor, log=log, image_dir=folder / "images")) if arm.actor else None
    env = PyBoyEnv(state=str(runs_dir() / scenario.state))
    ledger, controls = Ledger(scenario.goal), load_brief("pokemon_red")
    seen, result = set(), {"arm": arm.name, "scenario": scenario.id, "rep": rep, "success": False, "decisions": 0, "error": None}
    started, avoid, kinds = time.perf_counter(), None, {}
    try:
        for n in range(1, scenario.max_decisions + 1):
            frame = env.screenshot(); frame.save(folder / "frames" / f"{n:03d}.png")
            if arm.options:
                from scripts.truth_pokered import world
                now = read(env); options = oracle_options(now, world(env))
                if planner is None:
                    option, keys = script_pick(options, now, SCRIPTS[scenario.id])
                    decision = {"option": option, "keys": keys, "reply": {"do": option["n"], "scripted": True}, "calls": 0}
                else: decision = decide_option(arm, planner, ledger, options, options_card(now, world(env), options), GAME, controls, frame)
                option, statuses = decision["option"], []
                if option is None: outcome, changed, crossed, label = "no valid reply", False, None, "(no valid reply)"
                else:
                    outcome, changed, crossed = carry_out_option(env, option, decision["keys"], avoid, statuses)
                    label = option["text"]; kinds[option["kind"]] = kinds.get(option["kind"], 0) + 1
                decision.update(go=None, press=decision["keys"], extra={"kind": option and option["kind"], "statuses": statuses, "offered": [o["text"] for o in options]})
            else:
                decision = decide(arm, planner, actor, ledger, frame, GAME, controls, _card(arm, env, read))
                outcome, changed, crossed = execute(env, decision, avoid)
                label = json.dumps({"go": decision["go"], "press": decision["press"]})
            avoid = crossed if crossed else (avoid if not changed else None)
            ledger.record(n, label, outcome, changed)
            truth = read(env)   # evaluator only: never shown to the agent
            key = (truth["map"], truth["x"], truth["y"]); repeat = key in seen; seen.add(key)
            with (folder / "trace.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"n": n, "reply": decision["reply"], "go": decision["go"], "press": decision["press"],
                                    "outcome": outcome, **decision.get("extra", {}), "plan": ledger.steps, "cursor": ledger.cursor,
                                    "truth": {k: truth[k] for k in ("map", "x", "y", "party", "battle")}, "repeat": repeat}, ensure_ascii=False) + "\n")
            result["decisions"] = n
            if succeeded(truth, scenario.success): result["success"] = True; break
    except Exception as error:   # a call cap or a dead model ends the episode, and is recorded
        result["error"] = f"{type(error).__name__}: {error}"
    finally:
        env.close()
    rows = _rows(folder / "calls.jsonl")
    planner_calls = sum(1 for r in rows if r.get("role") == "plan")   # only the planner can be a cloud model
    seconds = round(time.perf_counter() - started, 1)
    result.update(calls=len(rows), cloud=planner_calls if arm.model.endswith(("-cloud", ":cloud")) else 0, seconds=seconds,
                  seconds_per_decision=per_decision(seconds, result["decisions"]), loops=_loops(folder),
                  best_y=route1_best_y(r["truth"] for r in _rows(folder / "trace.jsonl")), **({"option_kinds": kinds} if arm.options else {}))
    return result


def p1_episode(scenario, rep, out, model_tag):
    """Arm p1: player.run.play from the scenario's state; RAM is read only after each decision, to stop on success and record best_y."""
    from agent.env_pyboy import PyBoyEnv
    from player import run as prun
    from scripts.truth_pokered import read
    folder = out / "p1" / f"{scenario.id}-r{rep}"
    shutil.rmtree(folder, ignore_errors=True); folder.mkdir(parents=True)
    prun.seed_stores(folder, runs_dir())   # the episode's own copy: the shared v2 store is never written
    model, env = prun.open_model(model_tag, folder), PyBoyEnv(state=str(runs_dir() / scenario.state))
    result, ys, started = {"arm": "p1", "scenario": scenario.id, "rep": rep, "success": False, "decisions": 0, "error": None}, [], time.perf_counter()
    def on_decision(n, row):
        truth = read(env)
        if truth["map"] == ROUTE_1: ys.append(truth["y"])
        result["success"] = succeeded(truth, scenario.success)
        return result["success"]
    try: result["decisions"] = prun.play(env, model, folder, goal=scenario.goal, decisions=scenario.max_decisions, on_decision=on_decision)["decisions"]
    except Exception as error: result["error"] = f"{type(error).__name__}: {error}"
    finally: env.close()
    seconds = round(time.perf_counter() - started, 1)
    result.update(calls=len(_rows(folder / "calls.jsonl")), cloud=0, seconds=seconds, seconds_per_decision=per_decision(seconds, result["decisions"]), loops=None, best_y=min(ys, default=None))
    return result


def _loops(folder):
    rows = _rows(folder / "trace.jsonl")
    return round(sum(r["repeat"] for r in rows) / len(rows), 2) if rows else None


def baseline(scenario, rep, out, max_calls, model=None):
    """A0: the current harness resumed from the scenario's checkpoint in a copy of its run folder.
    It gets its own copy of the looks and lessons store, so a v2 bench never writes the shared files."""
    run_name, _, step = scenario.state.split("/")[:3]
    step = int(step)
    folder = out / "a0" / f"{scenario.id}-r{rep}"
    if folder.exists(): shutil.rmtree(folder)
    shutil.copytree(runs_dir() / run_name, folder)   # a real copy; the source run is never touched
    store = folder / "store"
    for sub in ("looks", "lessons"):
        source = runs_dir() / sub / "pokemon_red.jsonl"
        (store / sub).mkdir(parents=True, exist_ok=True)
        if source.exists(): shutil.copy2(source, store / sub / source.name)
    cmd = [sys.executable, "scripts/run_agent.py", "--run", str(folder), "--resume", "--from-step", str(step),
           "--steps", str(scenario.max_decisions), "--max-calls", str(max_calls), "--store", str(store)]
    if model: cmd += ["--model", model]
    started = time.perf_counter(); code = subprocess.run(cmd, cwd=ROOT).returncode
    after = [t for t in _rows(folder / "truth.jsonl") if t["step"] > step]
    hit = next((t["step"] for t in after if succeeded(t, scenario.success)), None)
    calls = _rows(folder / "calls.jsonl")
    decisions, seconds = (hit - step) if hit else len(after), round(time.perf_counter() - started, 1)
    return {"arm": "a0", "scenario": scenario.id, "rep": rep, "success": hit is not None,
            "decisions": decisions, "calls": sum(c.get("requests", 0) for c in calls if c.get("step", 0) > step),
            "cloud": sum(c.get("requests", 0) for c in calls if c.get("step", 0) > step), "seconds": seconds,
            "seconds_per_decision": per_decision(seconds, decisions), "loops": None, "best_y": route1_best_y(after),
            "error": None if code in (0, 3) else f"exit {code}"}


def stop_model(tag: str) -> None:
    """Unload a local model before the next arm loads another, so two never share the GPU."""
    with contextlib.suppress(OSError): subprocess.run(["ollama", "stop", tag], capture_output=True, check=False)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", nargs="+", choices=["a0", "p1", *ARMS])
    ap.add_argument("--scenarios", nargs="+", default=[s.id for s in SCENARIOS], choices=list(BY_ID))
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--max-calls", type=int, help="cloud requests for the whole bench; 0 = local models only")
    ap.add_argument("--tag")
    ap.add_argument("--model", help="Ollama tag that replaces every arm's model, a0 included")
    ap.add_argument("--summary", type=Path, help="print the summary table of an existing results.jsonl and exit")
    a = ap.parse_args(argv)
    if a.summary:
        print(summary(a.summary)); return 0
    if not (a.arms and a.max_calls is not None and a.tag): ap.error("--arms, --max-calls and --tag are required (or --summary PATH)")
    out, budget = out_dir() / a.tag, Budget(a.max_calls)
    models = [(name, a.model or ("gemma4:e4b-it-q4_K_M" if name == "p1" else None if name == "a0" else ARMS[name].model)) for name in a.arms]
    if "p1" in a.arms:
        from player.run import GPU_LIMIT_MB, gpu_used_mb
        if (used := gpu_used_mb()) > GPU_LIMIT_MB: ap.error(f"{used} MB of GPU memory is in use (limit {GPU_LIMIT_MB} MB): another model session may be running")
    from scripts.run_agent import CallCap
    try:
        for _, model in models: budget.check(model)
    except CallCap as error:   # refused before any request is made
        ap.error(str(error))
    out.mkdir(parents=True, exist_ok=True)
    previous = None
    for name, model in models:
        if previous and not _cloud(previous) and previous != model: stop_model(previous)
        previous = model
        arm = dataclasses.replace(ARMS[name], model=model) if name not in ("a0", "p1") else None
        for sid in a.scenarios:
            for rep in range(1, a.reps + 1):
                if name == "a0":
                    cap = max(1, min(a.max_calls - budget.used, 3 * BY_ID[sid].max_decisions)) if _cloud(model) else 0
                    result = baseline(BY_ID[sid], rep, out, cap, a.model)
                    budget.used += result["cloud"]
                elif name == "p1": result = p1_episode(BY_ID[sid], rep, out, model)
                else: result = episode(arm, BY_ID[sid], rep, budget, out)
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
    lines = ["arm   scenario              wins  decisions(avg)  cloud(avg)  loops  s/decision"]
    for key in sorted({(r["arm"], r["scenario"]) for r in rows}):
        group = [r for r in rows if (r["arm"], r["scenario"]) == key]
        wins = sum(r["success"] for r in group)
        lines.append(f"{key[0]:5} {key[1]:21} {wins}/{len(group):<3} {mean(group, 'decisions') or 0:>14} "
                     f"{mean(group, 'cloud') or 0:>11} {mean(group, 'loops') or 0:>6} {mean(group, 'seconds_per_decision') or 0:>11}")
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
