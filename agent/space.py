from collections import deque; from heapq import heappop, heappush; from agent.observer import snap
DIRS = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}
_OPPOSITE = {"UP": "DOWN", "DOWN": "UP", "LEFT": "RIGHT", "RIGHT": "LEFT"}
UNKNOWN_COST = 3  # one constant; tune if detours over known floor grow too long.
ENCOUNTER_COST = 4  # fixed modal penalty; tune if routes still cross encounter-prone cells.
EXIT_COST = 20  # fixed exit penalty; tune if routes still cross doorways.
def _id(place, pos): return f"{place}@{pos[0]},{pos[1]}"
def _get(mem, place, pos): return mem.get("tiles", _id(place, pos))
def _new(place, pos, step): return {"id": _id(place, pos), "place": place, "x": pos[0], "y": pos[1], "floor": None, "blocked": [], "pushed": [], "exit": None, "step": step, "first": step}
def _save(mem, row, before): return mem.upsert("tiles", row) if {k: v for k, v in row.items() if k != "step"} != {k: v for k, v in before.items() if k != "step"} else None
def tile_of(at, player_at, pos, size, tile_px): a, p = snap(at, size, tile_px), snap(player_at, size, tile_px); return tuple(pos[i] + round((a[i] - p[i]) * size[i] / tile_px) for i in (0, 1))
def fold(mem, place, pos, moves, tile_px, step, actors: frozenset[tuple[int, int]] = frozenset()):
    here = pos
    for move in moves:
        if move is None: continue
        direction, shift = (move.get("dir"), move.get("shift")) if isinstance(move, dict) else move
        # two separate steps of no response at one tile/direction = wall; a scripted freeze spanning two steps on a world screen makes an unconfirmed wall that W3 re-tests.
        if isinstance(move, dict) and move.get("no_response") and direction in DIRS:  # a press that changed nothing at the player
            press = move.get("_press", move); origin = press.get("_tile", here)
            press.update(_resolved="blocked", _target=(origin[0] + DIRS[direction][0], origin[1] + DIRS[direction][1]))
            row = _get(mem, place, here) or _new(place, here, step); old = {**row, "silent": dict(row.get("silent", {}))}
            if step <= row.get("silent", {}).get(direction, step): row.setdefault("silent", {})[direction] = step; _save(mem, row, old); continue
            shift = (0, 0)  # silent on an earlier step too: a bump (unconfirmed until re-bumped, W3)
        if direction not in DIRS or shift is None: continue
        row = _get(mem, place, here) or _new(place, here, step); before = dict(row, blocked=list(row["blocked"]), pushed=list(row["pushed"]), **({"held": list(row["held"])} if "held" in row else {}), **({"firm": list(row["firm"])} if "firm" in row else {}), **({"walled": dict(row["walled"])} if "walled" in row else {}), **({"silent": dict(row["silent"])} if "silent" in row else {}))
        if (shift == (0, 0) or shift == 0) and (here[0] + DIRS[direction][0], here[1] + DIRS[direction][1]) in actors:
            press = move.get("_press", move) if isinstance(move, dict) else None; origin = press.get("_tile", here) if press else here
            if press is not None: press.update(_resolved="blocked", _target=(origin[0] + DIRS[direction][0], origin[1] + DIRS[direction][1]))
            if direction not in row.get("held", []): row.setdefault("held", []).append(direction); row["step"] = step
            _save(mem, row, before); continue
        if shift == (0, 0) or shift == 0:
            press = move.get("_press", move) if isinstance(move, dict) else None; origin = press.get("_tile", here) if press else here
            if press is not None: press.update(_resolved="blocked", _target=(origin[0] + DIRS[direction][0], origin[1] + DIRS[direction][1]))
            if row["floor"] is not True: row["floor"] = True; row["step"] = step
            mem.learn_look(place, here, "floor", step)
            if direction in row["blocked"] and step > row.get("walled", {}).get(direction, row["step"]) and direction not in row.get("firm", []): row.setdefault("firm", []).append(direction)
            if direction not in row["blocked"]: row["blocked"].append(direction); row["step"] = step; row.setdefault("walled", {})[direction] = step
            dx, dy = DIRS[direction]; mem.learn_look(place, (here[0] + dx, here[1] + dy), "wall", step)
            _save(mem, row, before); continue
        if direction in row["blocked"]: row["blocked"].remove(direction)
        row.get("walled", {}).pop(direction, None)
        row.get("silent", {}).pop(direction, None)
        if direction in row.get("firm", []): row["firm"].remove(direction)
        if direction in row.get("held", []): row["held"].remove(direction)
        sx, sy = DIRS[direction]; shift = (shift, 0) if isinstance(shift, int) and sx else (0, shift) if isinstance(shift, int) else shift
        dx, dy = (round(-v / tile_px) for v in shift); count = max(abs(dx), abs(dy)); sx = (dx > 0) - (dx < 0); sy = (dy > 0) - (dy < 0)
        carried = count > 1
        press = move.get("_press", move) if isinstance(move, dict) else None; origin = press.get("_tile", here) if press else here
        if press is not None: press.update(_resolved=f"carried:{count}" if carried else "moved" if count else "blocked", _target=(origin[0] + DIRS[direction][0], origin[1] + DIRS[direction][1]))
        if not carried:
            if row["floor"] is not True: row["floor"] = True; row["step"] = step
            mem.learn_look(place, here, "floor", step)
            if count == 0:
                row["walks"] = row.get("walks", int(before.get("floor") is True)) + 1; row["walked"] = step
        for i in range(count):
            here = (here[0] + sx, here[1] + sy); floor = _get(mem, place, here) or _new(place, here, step)
            old = dict(floor, blocked=list(floor["blocked"]), pushed=list(floor["pushed"]))
            if floor["floor"] is not True: floor["floor"] = True; floor["step"] = step
            mem.learn_look(place, here, "floor", step)
            floor["walks"] = floor.get("walks", int(old.get("floor") is True)) + 1; floor["walked"] = step
            _save(mem, floor, old)
        _save(mem, row, before)
    return here
def mark_exit(mem, place, tile, direction, to, arrive, step):
    # the inferred way back's arrival is recorded as the pressed-from tile; a warp one tile further lands 1 off until re-anchored (view match or crossing)
    for src, at, way, dst, dest, source in ((place, tile, direction, to, arrive, "observed"), (to, arrive, _OPPOSITE[direction], place, tile, "inferred")):
        row = _get(mem, src, at) or _new(src, at, step)
        if source == "inferred" and (row.get("exit") or {}).get("src") == "observed": continue  # a guessed way back never replaces a crossed exit
        old = dict(row, blocked=list(row["blocked"]), pushed=list(row["pushed"]))
        if source == "observed" and way in row["pushed"]: row["pushed"].remove(way)
        row.update(exit={"dir": way, "to": dst, "arrive": list(dest), "src": source, "settled": source == "observed"}, floor=True, step=step); _save(mem, row, old)
def exit_to(mem, place, tile, direction): row = _get(mem, place, tile); edge = row.get("exit") if row else None; return edge if edge and edge.get("dir") == direction else None
def _route_context(mem, place, start, goal, strict):
    from agent.memory import ACTOR_KINDS, TRANSIENT, _is_exit, normalize_kind
    static = {tuple(r["tile"]) for r in mem.rows("entities") if r.get("src") != "map" and r.get("place") == place and r.get("tile") and r.get("state") != "merged" and r.get("status") != "gone" and normalize_kind(r.get("kind")) not in ACTOR_KINDS | TRANSIENT and not _is_exit(r.get("kind"), r.get("name"))} if strict else set()
    if strict:
        for look in mem.rows("looks"):
            at = (look["x"], look["y"]); tile = _get(mem, place, at) or {}; store = getattr(mem, "looks", None)
            if look.get("place") == place and at != goal and tile.get("floor") is not True and not tile.get("exit") and store and store.says(look["look"]) == "wall": static.add(at)
    rows = [r for r in mem.rows("tiles") if r.get("place") == place]; xs = [start[0], goal[0], *(r["x"] for r in rows)]; ys = [start[1], goal[1], *(r["y"] for r in rows)]
    return static, (min(xs) - 1, max(xs) + 1, min(ys) - 1, max(ys) + 1)

def _outcomes(mem, place, at, direction):
    # majority per look+direction; neighbour and state-dependent cells keep today's default.
    look = mem.get("looks", _id(place, at)); store = getattr(mem, "looks", None)
    return store.outcomes(look["look"], direction) if look and store and hasattr(store, "outcomes") else {}

def _carried(outcomes):
    outcome, count = max(((o, n) for o, n in outcomes.items()), key=lambda item: item[1], default=(None, 0))
    return int(outcome.split(":", 1)[1]) if outcome and outcome.startswith("carried:") and count * 2 > sum(outcomes.values()) else 0
def _refuses(mem, place, at, direction, nxt, goal, occupied, static, bounds, strict):
    row = _get(mem, place, at) or {}; cell = _get(mem, place, nxt); edge = row.get("exit") or {}
    outcomes = _outcomes(mem, place, nxt, direction); total = sum(outcomes.values())
    store = getattr(mem, "looks", None); look = mem.get("looks", _id(place, nxt))
    other_carry = bool(look and store and look.get("look") in getattr(store, "carry_looks", ()))
    own = cell and cell.get("floor") is True and cell.get("walks")
    return (direction in row.get("blocked", []) and (strict or direction in row.get("firm", [])) or
            (strict or edge.get("src") != "inferred") and direction == edge.get("dir") or
            cell and (cell.get("exit") or {}).get("src") == "observed" and nxt != goal or nxt in occupied or
        nxt in static and nxt != goal and not (total >= 2 and outcomes.get("blocked", 0) / total < .8) or cell and cell.get("floor") is False and nxt != goal and not _carried(outcomes) or
        not own and (total >= 2 and outcomes.get("blocked", 0) / total >= .8 or other_carry and not outcomes) or
            not (bounds[0] <= nxt[0] <= bounds[1] and bounds[2] <= nxt[1] <= bounds[3]))
def route_refuses(mem, place, at, direction, *, occupied=frozenset()):
    dx, dy = DIRS[direction]; nxt = at[0] + dx, at[1] + dy
    static, bounds = _route_context(mem, place, at, (nxt[0] + dx, nxt[1] + dy), True)
    return _refuses(mem, place, at, direction, nxt, None, occupied, static, bounds, True)
def route(mem, place, start, goal, strict=True, *, occupied=frozenset()):  # strict: inferred exits avoided when possible; occupied: tiles held by actors
    if goal in occupied: return None
    static, bounds = _route_context(mem, place, start, goal, strict)
    # O(cells) look scan per call; cache per step if routing gets slow.
    queue = [(0, 0, 0, start, [])]; best = {start: (0, 0)}; serial = 0
    while queue:
        cost, unknown, _, at, path = heappop(queue)
        if (cost, unknown) != best[at]: continue
        if at == goal: return path
        for direction, (dx, dy) in DIRS.items():
            nxt = at[0] + dx, at[1] + dy
            if _refuses(mem, place, at, direction, nxt, goal, occupied, static, bounds, strict): continue
            outcomes = _outcomes(mem, place, nxt, direction); total = sum(outcomes.values()); carry = _carried(outcomes) if total >= 2 else 0
            if carry:
                landing = (at[0] + dx * carry, at[1] + dy * carry); cell = _get(mem, place, landing) or {}
                if landing in occupied or landing in static and landing != goal or cell.get("floor") is False and landing != goal: continue
                if not (bounds[0] <= landing[0] <= bounds[1] and bounds[2] <= landing[1] <= bounds[3]): continue
            else: landing = nxt; cell = _get(mem, place, landing) or {}
            next_unknown = unknown + (cell.get("floor") is not True); encounter = outcomes.get("encounter", 0) / total if total >= 2 else 0
            exit_cost = EXIT_COST if landing != goal and cell.get("exit") else 0
            score = (cost + (1 if carry or cell.get("floor") is True else UNKNOWN_COST) + encounter * ENCOUNTER_COST + exit_cost, next_unknown)
            if score >= best.get(landing, (float("inf"), float("inf"))): continue
            best[landing] = score; serial += 1; heappush(queue, (*score, serial, landing, path + [direction]))
    return route(mem, place, start, goal, False, occupied=occupied) if strict else None

def outward(mem, place, tile, placement=None):
    if placement in ("top wall", "bottom wall", "left wall", "right wall"): return {"top wall": "UP", "bottom wall": "DOWN", "left wall": "LEFT", "right wall": "RIGHT"}[placement]
    floors = [r for r in mem.rows("tiles") if r.get("place") == place and r.get("floor") is True]
    if not floors: return "UP"
    cx = sum(r["x"] for r in floors) / len(floors); cy = sum(r["y"] for r in floors) / len(floors); dx, dy = tile[0] - cx, tile[1] - cy
    return ("RIGHT" if dx > 0 else "LEFT") if abs(dx) > abs(dy) else ("DOWN" if dy > 0 else "UP")
def push_dirs(mem, place, tile, placement=None):
    order = list(dict.fromkeys([outward(mem, place, tile), *DIRS])); here = _get(mem, place, tile) or {}
    neighbours = {d: _get(mem, place, (tile[0]+dx, tile[1]+dy)) or {} for d, (dx, dy) in DIRS.items()}
    order.sort(key=lambda d: (not bool(neighbours[d].get("exit")), neighbours[d].get("floor") is True))
    wall = outward(mem, place, tile, placement) if placement in ("top wall", "bottom wall", "left wall", "right wall") else None
    return [d for d in dict.fromkeys(([wall] if wall else []) + order) if d not in here.get("pushed", []) and d not in here.get("blocked", []) and d not in here.get("held", [])]
def push_failed(mem, place, tile, direction, step):
    if direction not in DIRS: return
    row = _get(mem, place, tile) or _new(place, tile, step); before = dict(row, pushed=list(row["pushed"]))
    if direction not in row["pushed"]: row["pushed"].append(direction); row["step"] = step
    _save(mem, row, before)
def frontier(mem, place):
    result = []
    for row in mem.rows("tiles"):
        if row.get("place") != place or row.get("floor") is not True: continue
        for direction, (dx, dy) in DIRS.items():
            edge = row.get("exit") or {}
            if direction not in row.get("blocked", []) and direction not in row.get("pushed", []) and (edge.get("src") == "inferred" or direction != edge.get("dir")) and not _get(mem, place, (row["x"] + dx, row["y"] + dy)): result.append(((row["x"], row["y"]), direction))
    return result
def walls_written(mem, place, step): return sum(v == step for r in mem.rows("tiles") if r.get("place") == place for v in r.get("walled", {}).values())  # blocked edges in place first written at step
