"""Does a press during Oak's scripted scene freeze the game? No model, saved states only.

  python scripts/lab_freeze.py [--states s3_oak_choose s4_pick_starter] [--trials 40] [--debug]

A trial loads a copy of the state, then plays the way the player does on a text or world screen
(Act.press / Act.advance, and the same wait_settled), with the first press delayed by the trial
number of frames. On a text it presses A; in the world it walks north, toward the starter table.

A trial is frozen when the player sprite (RAM sprite slot 0) is gone and 5 presses in a row change
no pixel. RAM is read only for that verdict; player/ never reads it.

In the world it walks (DOWN by default) and presses A, one key of `--keys` per press: walking
toward the starter table and pressing A there only opens the starter card, a normal screen; the
recorded freeze came from a walk that was blocked by the scene and then an A press, so that is what
reproduces it here. A text box is always advanced with A by Act.advance.
"""
import argparse
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.env_pyboy import PyBoyEnv, find_rom
from bench.run import runs_dir
from player import act
from player.card import kind
from player.journal import Journal
from player.letters import Letters
from player.looks import LookTable
from player.map import Map
from player.run import Sensed
from player.senses import Senses
from scripts.truth_pokered import read

STATES = {"s3_oak_choose": "v3_ladder_v3all_s1/checkpoint/000065/pyboy.state",
          "s4_pick_starter": "m1_r39_boot/checkpoint/000100/pyboy.state"}
STILL, PRESSES, WALK = 5, 60, 3  # no-change presses that mean frozen, presses a trial makes, presses per world walk
KEYS = ("DOWN", "DOWN", "A")  # the recorded freeze's shape: two blocked steps, then A while the scene still runs


def sensed(env, folder):
    """The player's own state objects, as player.run.play builds them, minus the model."""
    looks = LookTable(folder / "looks.jsonl", folder.name)
    s = Sensed(env, Senses(), None, Map(folder / "memory", looks), looks, Letters(folder / "letters.jsonl"),
               Journal(folder / "memory" / "journal.jsonl"), {}, [], "freeze", 0)
    env.listen(s.senses.listen)
    frame = env.screenshot()
    s.senses.listen(frame, 0)
    s.frame, s.view = frame, s.senses.view(frame)
    if s.view.layout == "open":
        s.map.see(s.view, 0)
    return s


def observe(s):
    """What player.run._observe does between presses: settle, then sense the frame."""
    settle = act.wait_settled(s.env)
    s.frame, s.view = settle.frame, s.senses.view(settle.frame)
    if s.view.area_cut:
        s.map.moved("A", "cut", s.view, s.step)
    elif s.view.layout == "open":
        s.map.see(s.view, s.step)


def trial(env, folder, delay, presses=PRESSES, walk=WALK, keys=KEYS, debug=False):
    """One trial. Returns (frozen, presses, gone_at, still_at, rows). rows: [key, before, after, sprites]."""
    folder.mkdir(parents=True, exist_ok=True)
    s = sensed(env, folder)
    controls = act._Act(env, s)
    observe(s)
    if delay:
        env.tick(delay)
    rows, gone_at, at = [], None, 0
    real_wait, real_press = act.wait_settled, env.press

    def pressed(key, *args, **kwargs):
        rows.append([key, env.screenshot(), None, None])
        return real_press(key, *args, **kwargs)

    def settled(current, **kwargs):
        result = real_wait(current, **kwargs)
        rows[-1][2:4] = [result.frame, read(env)["sprites"]]
        return result

    env.press, act.wait_settled = pressed, settled
    try:
        while len(rows) < presses and gone_at is None:
            if kind(s) == "text":
                controls.advance()
            elif kind(s) == "world":
                for _ in range(walk):
                    controls.press(keys[at % len(keys)]); at += 1
                    if len(rows) >= presses:
                        break
                    if kind(s) != "world":
                        break
            else:
                controls.press("A")
    finally:
        env.press, act.wait_settled = real_press, real_wait
    # verdict: the sprite is gone for good, and STILL presses in a row left the frame byte-identical
    present = [i for i, row in enumerate(rows, 1) if any(p.get("slot") == 0 for p in row[3] or ())]
    gone_at = (present[-1] + 1) if present else 1
    still, first, frozen = 0, None, False
    for i, (key, before, after, sprites) in enumerate(rows, 1):
        gone = not any(p.get("slot") == 0 for p in sprites or ())
        same = after is not None and before.tobytes() == after.tobytes()
        still, first = (still + 1, first or i) if same else (0, None)
        if debug:
            print(f"    press {i:2} {key:5} still={same} sprite={'no' if gone else 'yes'}", flush=True)
        if still >= STILL and gone and i >= gone_at:
            frozen = True
    return frozen, len(rows), gone_at, first, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--states", nargs="+", default=list(STATES), choices=list(STATES))
    ap.add_argument("--trials", type=int, default=40)
    ap.add_argument("--keys", default=",".join(KEYS), help="world keys, cycled one per press (for example DOWN,DOWN,A)")
    ap.add_argument("--walk", type=int, default=WALK, help="world presses per decision")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    work = Path(tempfile.mkdtemp(prefix="lab_freeze_", dir=".tmp" if Path(".tmp").exists() else None))
    for name in a.states:
        source = runs_dir() / STATES[name]
        state = work / f"{name}.state"
        shutil.copy2(source, state)  # runs/ is read-only: load a copy
        frozen = 0
        for delay in range(a.trials):
            env = PyBoyEnv(find_rom(), state=str(state))
            try:
                is_frozen, presses, gone, first, _ = trial(env, work / name / f"t{delay}", delay, walk=a.walk,
                                                            keys=tuple(a.keys.split(",")), debug=a.debug)
            finally:
                env.close()
            if is_frozen:
                frozen += 1
                print(f"frozen trial {delay} (delay {delay} frames): sprite gone at press {gone}, no pixel change from press {first}; {presses} presses", flush=True)
        print(f"{name}: frozen {frozen}/{a.trials}", flush=True)
    shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
