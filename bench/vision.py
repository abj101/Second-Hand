"""Oracle arms for the scenario bench: a planner is shown numbered options built from RAM truth (scoring only, never the agent).

`oo_g4` sends text only, `oof_g4` also the screenshot, `os` is scripted with no model. All use player.decide.decide, the decider of `p1`.
"""
from dataclasses import dataclass, field

from player.decide import decide

COLS, ROWS = 10, 9


@dataclass(frozen=True)
class Arm:
    name: str
    model: str
    frame: bool = True           # False sends no screenshot, text only


ARMS = {a.name: a for a in [
    Arm("oo_g4", "gemma4:e4b-it-q4_K_M", frame=False),
    Arm("os", "", frame=False),   # no model: bench.run.script_pick
    Arm("oof_g4", "gemma4:e4b-it-q4_K_M"),
]}


def decide_option(arm: Arm, planner, ledger: "Ledger", options: list, card: str, controls: str, frame=None) -> dict:
    """One options decision through the player's decider (one retry inside); a failed decision has option None.
    Returns {"option", "keys", "reply", "calls"}."""
    user = "\n".join([f"Goal: {ledger.goal}", "Recent turns: " + ("; ".join(ledger.recent) or "none"),
                      *([f"Nothing has changed for {ledger.still} turns: change the approach."] if ledger.still >= 3 else []),
                      *(["Controls and notes: " + controls] if controls else []), card])
    d = decide(planner, user, len(options), [frame] if arm.frame and frame is not None else [])
    if d is None: return {"option": None, "keys": [], "reply": {}, "calls": 2}
    option = options[d.do - 1]
    return {"option": option, "keys": d.keys if option["kind"] == "buttons" else [], "reply": {"do": d.do, "note": d.note}, "calls": d.calls}


@dataclass
class Ledger:
    """The goal, the last outcomes, and how many decisions in a row changed nothing on screen."""
    goal: str
    recent: list = field(default_factory=list)
    still: int = 0

    def record(self, decision: int, action: str, outcome: str, changed: bool) -> None:
        self.still = 0 if changed else self.still + 1
        self.recent = (self.recent + [f"turn {decision}: {action} -> {outcome}"])[-6:]
