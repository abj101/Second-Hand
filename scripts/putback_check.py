"""The put-back (A0) measured live: load a saved state, carry out the first walk option that leads south, up to five times,
and print what the journal says happened beside where RAM says the player stands.

  python scripts/putback_check.py [--state runs/m1_r39_boot/checkpoint/000100/pyboy.state] [--tries 5] [--name RED]

A diagnostic: it reads RAM only to score (`scripts/truth_pokered.read`), calls no model (the watch readouts are off), and
copies the state under .tmp before PyBoy loads it, so the run folder is never written.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.env_pyboy import PyBoyEnv, find_rom  # noqa: E402
from player import act, card  # noqa: E402
from player import run as prun  # noqa: E402
from player.eyes import Eyes  # noqa: E402
from player.journal import Journal  # noqa: E402
from player.letters import Letters  # noqa: E402
from player.looks import LookTable  # noqa: E402
from player.map import Map  # noqa: E402
from player.records import Records  # noqa: E402
from player.review import Reviewer  # noqa: E402
from player.senses import Senses  # noqa: E402
from scripts.truth_pokered import read  # noqa: E402

STATE, SOUTH = "m1_r39_boot/checkpoint/000100/pyboy.state", "DOWN"


def stand(env, folder, name=""):
    """The part of `play`'s Sensed this needs, with no watch readouts: this check asks no model."""
    mem = folder / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    looks = LookTable(folder / "looks.jsonl", folder.name)
    rv = Reviewer(folder, folder.name)
    rv.records = Records(mem, looks)
    eye = Eyes(folder)
    s = prun.Sensed(env, Senses(), None, Map(mem, looks, eye), looks, Letters(folder / "letters.jsonl"), Journal(mem / "journal.jsonl"),
                    {}, [], "", 0, records=rv.records, eyes=eye)
    s.name = name
    return s


def south(o):
    """A destination the harness itself calls south of the player: its label is built from the map's own bearing, which is what the walk uses."""
    return getattr(o, "kind", "") in card.DEST and (" south" in o.text or getattr(o.target, "dir", None) == SOUTH)


def to_world(env, s, steps=12):
    """Advance whatever boxes and menus are open until the world is back, as a decision's reflex and the first option do (bounded, no model)."""
    for _ in range(steps):
        k = card.kind(s)
        if k == "world": return True
        if k == "text" and not act.settle_text(env, s): return False  # the presses change nothing: a screen this check cannot leave
        elif k != "text": act.carry_out(env, s, card.options(s)[0])  # a choice opens on a cutscene: the first row, as option 1 always is
        prun._observe(s)
    return card.kind(s) == "world"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=STATE)
    ap.add_argument("--tries", type=int, default=5)
    ap.add_argument("--name", default="RED")
    a = ap.parse_args()
    folder = Path(".tmp") / "q4" / "putback"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    state = folder / "state.pyboy"
    shutil.copy2(prun.runs_dir() / a.state, state)  # never load the run folder's own state: PyBoy may rewrite it
    prun.seed_stores(folder, prun.runs_dir())
    env, rows, last = PyBoyEnv(find_rom(), state=str(state)), [], None
    try:
        s = stand(env, folder, a.name)
        for i in range(1, a.tries + 1):
            s.step = i
            prun._observe(s)
            if not to_world(env, s):
                print(json.dumps({"try": i, "option": None, "why": "no world screen to walk on", "screen": card.kind(s),
                                  "rows": [r for r in card.rows(s) if r.strip()][-4:]}, ensure_ascii=False))
                break
            opts = card.options(s)
            o, reused = next((x for x in opts if south(x)), None), False
            if o is None and last is not None:  # the card hides the way the game stopped: the same walk again is the next attempt at it
                o, reused = last, True
            if o is None:
                print(json.dumps({"try": i, "option": None, "why": "no walk option leads south", "screen": card.kind(s),
                                  "options": [x.text[:70] for x in opts]}, ensure_ascii=False))
                break
            before, area0, pos0 = read(env), s.map.area, tuple(s.map.pos)
            read0, again0 = len(s.texts), len(s.reread)
            f0 = s.frame.copy()
            wake = act.carry_out(env, s, o)
            then = act.then(s, wake, area0)
            after = read(env)
            for tag, img in (("before", f0), ("after", s.frame)): (folder / "frames").mkdir(exist_ok=True); img.save(folder / "frames" / f"{i}_{tag}.png")
            row = {"try": i, "option": o.text[:90], "reused": reused, "then": then, "wake": wake.kind,
                   "ram_before": [before.get("map"), before.get("x"), before.get("y")], "ram_after": [after.get("map"), after.get("x"), after.get("y")],
                   "memory_before": [area0, list(pos0)], "memory_after": [s.map.area, list(s.map.pos)],
                   "texts": [t.replace("\n", " ")[:70] for t in s.texts[read0:]][:3],
                   "again": [t.replace("\n", " ")[:70] for _, t in s.reread[again0:]][:3],  # the game saying a text already read again
                   "detail": wake.detail[:140]}
            rows.append(row)
            last = o
            print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        env.close()
    got_text = lambda r: bool(r["texts"] or r["again"])
    good = [r for r in rows if r["then"] == act.THENS[1] and got_text(r) and r["ram_before"] == r["ram_after"]]
    ram_back = [r for r in rows if r["ram_before"] == r["ram_after"] and got_text(r)]
    print(json.dumps({"rows": len(rows), "text_and_ram_back": len(ram_back), "put_back_marked": len(good), "pass": bool(good)}))
    (folder / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


if __name__ == "__main__":
    main()
