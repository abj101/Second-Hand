"""Carrying out one chosen option. Reflexes, and only these: run the intention, advance a text box that offers no choice, stop on a wake."""
from dataclasses import dataclass, field

from agent.observer import wait_settled
from bench.executor import DELTA
from player.card import kind, menu
from player.senses import outcome

# calibration knobs, tuned on the bench: unknown looks that wake, presses without a new cell, texts remembered, text presses, walk presses.
UNKNOWN, NO_PROGRESS, SEEN_TEXTS, ADVANCE, WALK = 6, 8, 20, 30, 30
WAKES = ("finished", "blocked", "new_text", "screen_changed", "unknown", "expectation_failed", "no_progress")


@dataclass
class Wake:
    kind: str; effects: list = field(default_factory=list); presses: list = field(default_factory=list); detail: str = ""


class _Act:
    def __init__(self, env, s):
        self.env, self.s, self.keys, self.cells = env, s, [], {(s.map.area, tuple(s.map.pos))}
        self.layout, self.stall, self.moved, self.cut, self.new_text = s.view.layout, 0, False, False, False

    def press(self, key):
        """One press, then wait for the screen to settle. World presses go to the look table and the map; returns moved | blocked | event | cut."""
        s, env, world = self.s, self.env, self.s.view.layout == "open"
        before, ahead = s.frame, None
        if key in DELTA and world: ahead = s.view.cells[4 + DELTA[key][1]][4 + DELTA[key][0]]
        env.press(key, 16); settle = wait_settled(env); self.keys.append(key)
        s.frame, view = settle.frame, s.senses.view(settle.frame)
        out = outcome(before, s.frame, key, settle.blank_seen) if key in DELTA else ("cut" if settle.blank_seen else "event")
        if world or out == "cut":
            if ahead is not None: s.looks.record(ahead, key, out, place=s.map.area, cell=s.map.pos, step=s.step)
            s.map.moved(key, out, view, s.step)
        s.view = view
        self.cut |= out == "cut" or view.area_cut
        self.moved |= out == "moved"
        here = (s.map.area, tuple(s.map.pos))
        if here in self.cells and view.layout == self.layout and out != "event": self.stall += 1
        else: self.stall = 0
        self.cells.add(here)
        return out

    def stalled(self): return self.stall >= NO_PROGRESS

    def go(self, goal):
        """Walk to `goal` (an area cell) by Map.route, which avoids every wall bumped so far, in this walk and in earlier decisions. Re-routes after each bump."""
        mp = self.s.map
        for _ in range(WALK):
            if self.stalled(): return "stalled"
            if tuple(mp.pos) == tuple(goal): return "arrived"
            path = mp.route(goal)
            if not path: return "no_route"
            out = self.press(path[0])
            if out in ("event", "cut"): return out
            if out == "blocked" and len(path) == 1: return "beside"  # bumped into the target itself: now facing it
        return "cap"

    def advance(self):
        """Press A through a box with no choice until it closes, a choice appears, or the cap; every new page is read into s.texts."""
        s = self.s
        for _ in range(ADVANCE):
            if kind(s) != "text" or self.stalled(): return
            reading = s.letters.read(s.view.glyphs)
            if reading.text and reading.text not in s.texts[-SEEN_TEXTS:]:
                s.texts.append(reading.text); self.new_text = True; s.map.name_here(reading.text, s.step)
                if reading.unknown: s.unread.append((s.frame, s.view.glyphs))
            self.press("A")

    def pick(self, target):
        _, entries = menu(self.s)
        here = next((e for e in entries if e[3]), None)
        if here:
            dr, dc = target["row"] - here[0], target["col"] - here[1]
            for key in ["DOWN" if dr > 0 else "UP"] * abs(dr) + ["RIGHT" if dc > 0 else "LEFT"] * abs(dc): self.press(key)
        self.press("A")

    def run(self, option, keys):
        k, t = option.kind, option.target
        if k == "buttons":
            for key in keys: self.press(key)
            return "pressed"
        if k == "pick": self.pick(t); return "picked"
        if k in ("walk", "explore"): return self.go(t)
        if k == "exit":
            status = self.go(t.pos)
            if status == "arrived": self.press(t.dir)
            return status
        status = self.go(t.pos)  # talk, or a guess
        self.s.tried.add((self.s.map.area, tuple(t.pos)))
        if status in ("beside", "arrived") and t.kind != "door" and t.kind != "stairs": self.press("A")
        return status


def carry_out(env, sensed, option, keys=()):
    s, act = sensed, _Act(env, sensed)
    status = act.run(option, keys)
    act.advance()
    effects = [e for e, on in (("place_changes", act.cut), ("text_appears", act.new_text), ("screen_changes", s.view.layout != act.layout),
                               ("view_scrolled", act.moved)) if on] or ["no_change"]
    unknown = [l for l in s.looks.unknown([l for row in s.view.cells for l in row]) if l not in s.asked] if s.view.layout == "open" else []
    new_layout = s.view.layout != "open" and s.view.layout not in s.layouts
    detail = f"{status}; {len(act.keys)} presses"
    if len(unknown) >= UNKNOWN or new_layout: why = "unknown"
    elif status == "no_route" or (option.kind in ("walk", "explore", "exit") and not act.moved and not act.cut and not act.new_text and act.keys): why = "blocked"
    elif act.stalled(): why = "no_progress"
    elif act.new_text: why = "new_text"
    elif act.cut or s.view.layout != act.layout: why = "screen_changed"
    else: why = "finished"
    return Wake(why, effects, act.keys, detail)


def settle_text(env, sensed):
    """The reflex at the start of a decision: advance a choiceless text box (battle text included) before the decider is asked."""
    act = _Act(env, sensed); act.advance()
    return act.keys
