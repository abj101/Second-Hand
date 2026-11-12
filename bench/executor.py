"""Tile executor: turns "go to screen cell (c, r)" into D-pad presses, learning walls by bumping.

Coordinates are screen cells at decision time; the camera follows the player, so the player starts at `start`
and every move shifts the remaining offset. Pure function of a `step(direction) -> outcome` callback, so the
search is testable without an emulator.
"""
from collections import deque

DELTA = {"UP": (0, -1), "DOWN": (0, 1), "LEFT": (-1, 0), "RIGHT": (1, 0)}
MOVED, BLOCKED, EVENT, CUT = "moved", "blocked", "event", "cut"  # cut: the screen went through black to another area
OPPOSITE = {"UP": "DOWN", "DOWN": "UP", "LEFT": "RIGHT", "RIGHT": "LEFT"}


def _route(pos, goal, walls, bounds):
    """Shortest path over unknown-is-open cells, avoiding bumped edges; returns the first direction or None."""
    (x0, y0), (x1, y1) = bounds
    seen, queue = {pos: None}, deque([pos])
    while queue:
        cell = queue.popleft()
        if cell == goal: break
        for d, (dx, dy) in DELTA.items():
            nxt = (cell[0] + dx, cell[1] + dy)
            if nxt in seen or (cell, d) in walls or not (x0 <= nxt[0] <= x1 and y0 <= nxt[1] <= y1): continue
            seen[nxt] = (cell, d); queue.append(nxt)
    if goal not in seen: return None
    first, cell = None, goal
    while seen[cell] is not None: cell, first = seen[cell]
    return first


def walk(step, target, start=(4, 4), size=(10, 9), max_presses=30, margin=3, max_bumps=4, avoid=None):
    """Walk to `target`; stops on arrival, bumping into the target itself (now beside it, facing it), an event
    (scene cut, text, battle), no route, too many bumps, or the press cap.
    Returns (status, log) with status in arrived / beside / event / cut / no_route / blocked / cap.
    `avoid`: a direction the first step must not take (back through the exit the player just came out of)."""
    pos, goal, log = tuple(start), tuple(target), []
    walls = {(pos, avoid)} if avoid else set()
    bounds = ((-margin, -margin), (size[0] - 1 + margin, size[1] - 1 + margin))
    # walls are remembered only within one walk; keep a per-screen bump map if re-bumping costs too much.
    while pos != goal and len(log) < max_presses:
        d = _route(pos, goal, walls, bounds)
        if d is None: return "no_route", log
        outcome = step(d); log.append((d, outcome))
        nxt = (pos[0] + DELTA[d][0], pos[1] + DELTA[d][1])
        if outcome == MOVED: pos = nxt
        elif outcome == BLOCKED:
            if nxt == goal: return "beside", log
            walls.add((pos, d))
            if len(walls) >= max_bumps: return "blocked", log
        else: return outcome, log
    return ("arrived" if pos == goal else "cap"), log


def classify(before, after, direction, blank_seen, tile_px=16):
    """Outcome of one press from the frames either side of it: BLOCKED (unchanged), CUT (went through black),
    MOVED (camera scrolled one tile against the press), else EVENT (big change) or BLOCKED (small change)."""
    import numpy as np
    from agent.observer import scroll

    a, b = np.asarray(before), np.asarray(after)
    if np.array_equal(a, b): return BLOCKED
    if blank_seen: return CUT
    shift = scroll(before, after, max_shift=tile_px)
    if shift and max(map(abs, shift)) == tile_px and shift[0] * DELTA[direction][0] <= 0 and shift[1] * DELTA[direction][1] <= 0: return MOVED
    # a turn-in-place or a sprite-only change reads as blocked; a scrolling cutscene would read as moved.
    return EVENT if np.mean(a != b) > 0.2 else BLOCKED


def emulator_step(env, tile_px=16, frames=16):
    """A `step` callback for a PyBoy-like env: press, wait until the screen settles, classify by scroll."""
    from agent.observer import wait_settled

    def step(direction):
        image = env.screenshot()
        env.press(direction, frames)
        settle = wait_settled(env)
        return classify(image, settle.frame, direction, settle.blank_seen, tile_px)
    return step
